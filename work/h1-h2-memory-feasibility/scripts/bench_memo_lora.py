#!/usr/bin/env python3
"""Step 4.3: MeMo-style reflection-QA LoRA SFT & Sleep-consolidation sizing proxy on local WSL2 ROCm."""
from __future__ import annotations

import gc
import json
import os
import shutil
import time
from pathlib import Path

import torch
from peft import LoraConfig, get_peft_model
from transformers import AutoConfig, AutoModelForCausalLM, AutoModelForMultimodalLM, AutoTokenizer


def read_vm_hwm_mb() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def build_synthetic_qa_dataset(n_pairs: int, prefix: str = "FACT") -> list[tuple[str, str]]:
    """Deterministic synthetic coding-fact reflection QA pairs for mechanical sizing only."""
    pairs = [
        (
            "Question: In the synthetic EVOH-991 Gson fork, what exact token string does StrictPolicy.v2 return on leading zeros?\nAnswer:",
            " TOKEN_EVOH_STRICT_Z991",
        )
    ]
    for i in range(1, n_pairs):
        q = (
            f"Question: In synthetic module {prefix}-{i:03d}, which validation flag controls "
            f"null-element preservation for buffer profile P{i % 7}?\nAnswer:"
        )
        a = f" FLAG_{prefix}_{i:03d}_PRESERVE_P{i % 7}"
        pairs.append((q, a))
    return pairs


def encode_answer_only_batch(tokenizer, pairs: list[tuple[str, str]], device: str):
    """MeMo §4.2 style answer-token-only SFT loss masking (prompt tokens masked with -100)."""
    seqs = []
    labels = []
    eos = tokenizer.eos_token or ""
    for q, a in pairs:
        q_ids = tokenizer.encode(q, add_special_tokens=False)
        a_ids = tokenizer.encode(a + eos, add_special_tokens=False)
        full = q_ids + a_ids
        lab = [-100] * len(q_ids) + a_ids
        seqs.append(full)
        labels.append(lab)
    max_len = max(len(s) for s in seqs)
    pad_id = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else 0
    input_ids = torch.full((len(seqs), max_len), pad_id, dtype=torch.long)
    attn_mask = torch.zeros((len(seqs), max_len), dtype=torch.long)
    label_t = torch.full((len(seqs), max_len), -100, dtype=torch.long)
    for i, (s, l) in enumerate(zip(seqs, labels)):
        input_ids[i, : len(s)] = torch.tensor(s, dtype=torch.long)
        attn_mask[i, : len(s)] = 1
        label_t[i, : len(l)] = torch.tensor(l, dtype=torch.long)
    return input_ids.to(device), attn_mask.to(device), label_t.to(device)


def load_base(repo_id: str, device: str):
    cfg = AutoConfig.from_pretrained(repo_id)
    archs = getattr(cfg, "architectures", None) or []
    is_mm = any("ConditionalGeneration" in a for a in archs)
    cls = AutoModelForMultimodalLM if is_mm else AutoModelForCausalLM
    tok = AutoTokenizer.from_pretrained(repo_id)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    model = cls.from_pretrained(repo_id, dtype=torch.bfloat16, low_cpu_mem_usage=True).to(device)
    return model, tok, ("AutoModelForMultimodalLM" if is_mm else "AutoModelForCausalLM")


def run_lora_probe(
    repo_id: str,
    rank: int,
    n_pairs: int,
    epochs: int,
    batch_size: int,
    label: str,
    lr: float = 3e-4,
) -> dict:
    device = "cuda:0"
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()

    t_load0 = time.perf_counter()
    base_model, tok, loader_name = load_base(repo_id, device)
    load_s = time.perf_counter() - t_load0

    # Baseline mechanical check BEFORE LoRA update
    probe_q = (
        "Question: In the synthetic EVOH-991 Gson fork, what exact token string does "
        "StrictPolicy.v2 return on leading zeros?\nAnswer:"
    )
    probe_ids = tok(probe_q, return_tensors="pt").to(device)
    with torch.no_grad():
        pre_out = base_model.generate(**probe_ids, max_new_tokens=16, do_sample=False, pad_token_id=tok.pad_token_id)
    pre_text = tok.decode(pre_out[0, probe_ids["input_ids"].shape[1] :], skip_special_tokens=True).strip()

    # Wrap with PEFT LoRA + gradient checkpointing
    base_model.config.use_cache = False
    if hasattr(base_model, "gradient_checkpointing_enable"):
        base_model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})

    target_modules = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]
    lora_cfg = LoraConfig(
        r=rank,
        lora_alpha=rank * 2,
        lora_dropout=0.0,
        target_modules=target_modules,
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(base_model, lora_cfg)
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())

    pairs = build_synthetic_qa_dataset(n_pairs, prefix="SLEEP" if "sleep" in label else "MEMO")
    opt = torch.optim.AdamW(model.parameters(), lr=lr)

    model.train()
    torch.cuda.synchronize()
    t_train0 = time.perf_counter()
    step_losses = []
    n_steps = 0
    for ep in range(epochs):
        for i in range(0, len(pairs), batch_size):
            batch = pairs[i : i + batch_size]
            inp, mask, lab = encode_answer_only_batch(tok, batch, device)
            opt.zero_grad()
            out = model(input_ids=inp, attention_mask=mask, labels=lab)
            loss = out.loss
            loss.backward()
            opt.step()
            step_losses.append(round(float(loss.item()), 4))
            n_steps += 1
    torch.cuda.synchronize()
    train_s = time.perf_counter() - t_train0

    # Save adapter to ignored tooling dir and measure exact disk bytes + merge latency
    adapter_dir = Path("tooling/h1-h2-feasibility/tmp") / f"adapter_{label}"
    if adapter_dir.exists():
        shutil.rmtree(adapter_dir)
    t_save0 = time.perf_counter()
    model.save_pretrained(adapter_dir)
    save_s = time.perf_counter() - t_save0
    adapter_bytes = sum(f.stat().st_size for f in adapter_dir.rglob("*") if f.is_file())

    # Mechanical post-update recall check on planted synthetic token
    model.eval()
    model.config.use_cache = True
    with torch.no_grad():
        post_out = model.generate(**probe_ids, max_new_tokens=16, do_sample=False, pad_token_id=tok.pad_token_id)
    post_text = tok.decode(post_out[0, probe_ids["input_ids"].shape[1] :], skip_special_tokens=True).strip()

    # Measure adapter merge_and_unload latency
    t_merge0 = time.perf_counter()
    merged = model.merge_and_unload()
    torch.cuda.synchronize()
    merge_s = time.perf_counter() - t_merge0

    peak_vram_gib = torch.cuda.max_memory_allocated() / (1024**3)
    host_hwm_mib = read_vm_hwm_mb()

    shutil.rmtree(adapter_dir, ignore_errors=True)
    del merged, model, base_model, opt
    gc.collect()
    torch.cuda.empty_cache()

    return {
        "label": label,
        "repo_id": repo_id,
        "loader_class": loader_name,
        "status": "ok",
        "lora_rank": rank,
        "n_pairs": n_pairs,
        "epochs": epochs,
        "batch_size": batch_size,
        "total_steps": n_steps,
        "total_params": total,
        "trainable_params": trainable,
        "trainable_pct": round(100.0 * trainable / max(total, 1), 3),
        "load_s": round(load_s, 3),
        "train_wall_s": round(train_s, 3),
        "s_per_step": round(train_s / max(n_steps, 1), 4),
        "pairs_per_s": round((n_pairs * epochs) / max(train_s, 1e-6), 2),
        "save_adapter_s": round(save_s, 4),
        "adapter_disk_mib": round(adapter_bytes / (1024**2), 3),
        "merge_and_unload_s": round(merge_s, 4),
        "peak_vram_allocated_gib": round(peak_vram_gib, 3),
        "peak_host_ram_vmhwm_mib": host_hwm_mib,
        "initial_loss": step_losses[0],
        "final_loss": step_losses[-1],
        "loss_decreased": step_losses[-1] < step_losses[0],
        "mechanical_sanity_check_not_h2_efficacy": {
            "planted_token": "TOKEN_EVOH_STRICT_Z991",
            "pre_update_contains_token": "TOKEN_EVOH_STRICT_Z991" in pre_text,
            "post_update_contains_token": "TOKEN_EVOH_STRICT_Z991" in post_text,
            "pre_update_sample": pre_text[:80],
            "post_update_sample": post_text[:80],
        },
    }


def main() -> None:
    out_path = Path("work/h1-h2-memory-feasibility/data/benchmarks/memo-lora.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    runs = []
    specs = [
        ("Qwen/Qwen2.5-Coder-0.5B-Instruct", 8, 64, 5, 8, "memo_qwen25_0.5b_r8", 5e-4),
        ("Qwen/Qwen2.5-Coder-0.5B-Instruct", 16, 64, 5, 8, "memo_qwen25_0.5b_r16", 5e-4),
        ("Qwen/Qwen3.5-0.8B", 16, 64, 5, 8, "memo_qwen35_0.8b_r16", 5e-4),
        ("allenai/DR-Tulu2-4B", 16, 64, 3, 4, "memo_drtulu2_4b_r16", 3e-4),
    ]
    for repo_id, rank, n_pairs, epochs, bs, label, lr in specs:
        print(f"=== Running {label} ({repo_id}, r={rank}, n={n_pairs}, ep={epochs}) ===", flush=True)
        try:
            rec = run_lora_probe(repo_id, rank, n_pairs, epochs, bs, label, lr=lr)
        except Exception as exc:
            rec = {"label": label, "repo_id": repo_id, "status": "error", "error": str(exc)[:600]}
        runs.append(rec)
        print(json.dumps(rec, indent=2), flush=True)

    # Sleep-framework offline replay-consolidation sizing proxy (128 mixed old+new synthetic pairs)
    print("=== Running sleep_consolidation_proxy (128 mixed replay pairs, 0.5B r=16) ===", flush=True)
    try:
        sleep_proxy = run_lora_probe(
            "Qwen/Qwen2.5-Coder-0.5B-Instruct",
            rank=16,
            n_pairs=128,
            epochs=4,
            batch_size=8,
            label="sleep_consolidation_proxy_0.5b_r16",
            lr=4e-4,
        )
        sleep_proxy["proxy_note"] = (
            "Sizing proxy only (not an upstream reproduction of arXiv:2606.03979v2, which has no public Google Research code): "
            "models an offline 128-pair mixed old+new replay consolidation pass on a <=1B memory model."
        )
    except Exception as exc:
        sleep_proxy = {"label": "sleep_consolidation_proxy_0.5b_r16", "status": "error", "error": str(exc)[:600]}
    print(json.dumps(sleep_proxy, indent=2), flush=True)

    payload = {
        "schema": "evoh.h1_h2_memo_lora_bench/v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "device": "AMD Radeon RX 7900 XTX (gfx1100, WSL2 ROCm 10.2.0)",
        "memo_lora_runs": runs,
        "sleep_consolidation_proxy": sleep_proxy,
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
