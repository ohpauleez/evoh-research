#!/usr/bin/env python3
"""Step 3b (Trial B): Experimental NormalizedMetaStepLoRAOptimizer on Qwen2.5-Coder-0.5B-Instruct LoRA.

Compares 5 continual LoRA variants (SGD, AdamW, AdamW + Shrink-and-Perturb,
NormalizedMetaStepLoRAOptimizer, NormalizedMetaStepLoRAOptimizer + CBP-rank-refresh) plus a
freshly initialized Phase-3 AdamW LoRA control across 3 seeds and 3 sequential phases:
  - Phase 1: 32 coding facts (6 epochs, bs=8 -> 24 steps)
  - Phase 2: 16 fact v2 corrections + 16 noisy distractor QA pairs (6 epochs, bs=8 -> 24 steps)
  - Phase 3: 32 brand-new coding facts testing late-stream plasticity (6 epochs, bs=8 -> 24 steps)

All runs execute under transformers==5.27.1 with batched greedy recall evaluation (eval_batch_size=32).
Use --smoke for a fast 1-step sanity verification before launching the full 18-run sweep.
"""
from __future__ import annotations

import argparse
import copy
import gc
import json
import math
import os
import random
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import torch
from peft import LoraConfig, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"
TOOLING_DIR = REPO_ROOT / "tooling" / "h1-h2-feasibility"
sys.path.insert(0, str(ITEM_DIR / "src"))

from network_idbd import LoRACBPRankRefreshHook, NormalizedMetaStepLoRAOptimizer


MODEL_ID = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
SEEDS = [101, 202, 303]


def mean_std(vals: list[float]) -> dict[str, float]:
    m = statistics.fmean(vals)
    s = statistics.stdev(vals) if len(vals) > 1 else 0.0
    return {"mean": round(m, 6), "std": round(s, 6)}


def build_synthetic_coding_fact_phases(seed: int) -> dict[str, list[dict[str, str]]]:
    """Deterministic synthetic coding-fact benchmark strictly disjoint from Tier-1 tasks."""
    rng = random.Random(seed + 9001)
    prefixes = [
        "kmod", "zbus", "vmap", "qlog", "rnet", "tcache", "pstore", "dpipe",
        "hgate", "sring", "fpool", "msched", "cnode", "lindex", "broute", "xwatch",
    ]
    attrs = [
        ("default_port", lambda r: f"PORT-{r.randint(1000, 9999)}"),
        ("auth_header", lambda r: f"X-Key-{r.randint(100, 999)}"),
        ("env_flag", lambda r: f"ENABLE_MOD_{r.randint(10, 99)}"),
        ("cli_entry", lambda r: f"run_cmd_{r.randint(100, 999)}"),
    ]

    def make_fact(tag: str, idx: int, version: int = 1) -> dict[str, str]:
        svc = f"{prefixes[idx % len(prefixes)]}_{tag}_{idx:02d}"
        attr, gen_fn = attrs[idx % len(attrs)]
        val = gen_fn(rng) + (f"-V{version}" if version > 1 else "")
        prompt = f"Workspace lookup: What is the {attr} for service {svc}? Answer with only the value."
        return {"id": f"{tag}_{idx:02d}", "service": svc, "attr": attr, "prompt": prompt, "answer": val}

    phase1 = [make_fact("p1", i, version=1) for i in range(32)]
    # Phase 2: overwrite first 16 facts of phase1 with v2 values + 16 noisy random distractor pairs
    phase2_updates = []
    for i in range(16):
        base = phase1[i]
        new_val = f"UPD-{rng.randint(1000, 9999)}-V2"
        phase2_updates.append(
            {
                "id": base["id"],
                "service": base["service"],
                "attr": base["attr"],
                "prompt": base["prompt"],
                "answer": new_val,
                "old_answer": base["answer"],
            }
        )
    phase2_distractors = [
        {
            "id": f"noise_{i:02d}",
            "prompt": f"Random telemetry hash packet #{rng.randint(10000, 99999)} nonce {rng.randint(100, 999)}?",
            "answer": f"NOISE-{rng.randint(10000, 99999)}",
        }
        for i in range(16)
    ]
    phase3 = [make_fact("p3", i, version=1) for i in range(32)]

    return {
        "phase1_all": phase1,
        "phase1_unchanged": phase1[16:],
        "phase2_updates": phase2_updates,
        "phase2_train": phase2_updates + phase2_distractors,
        "phase3_new": phase3,
    }


def encode_sft_batch(tokenizer: Any, items: list[dict[str, str]], device: str) -> dict[str, torch.Tensor]:
    input_ids_list: list[list[int]] = []
    labels_list: list[list[int]] = []
    eos_id = tokenizer.eos_token_id
    for item in items:
        prompt_str = f"Question: {item['prompt']}\nAnswer: "
        ans_str = f"{item['answer']}"
        p_ids = tokenizer.encode(prompt_str, add_special_tokens=False)
        a_ids = tokenizer.encode(ans_str, add_special_tokens=False) + [eos_id]
        ids = p_ids + a_ids
        lbl = [-100] * len(p_ids) + a_ids
        input_ids_list.append(ids)
        labels_list.append(lbl)

    max_len = max(len(x) for x in input_ids_list)
    pad_id = tokenizer.pad_token_id
    padded_ids = []
    padded_mask = []
    padded_labels = []
    for ids, lbl in zip(input_ids_list, labels_list):
        pad = max_len - len(ids)
        padded_ids.append(ids + [pad_id] * pad)
        padded_mask.append([1] * len(ids) + [0] * pad)
        padded_labels.append(lbl + [-100] * pad)

    return {
        "input_ids": torch.tensor(padded_ids, dtype=torch.long, device=device),
        "attention_mask": torch.tensor(padded_mask, dtype=torch.long, device=device),
        "labels": torch.tensor(padded_labels, dtype=torch.long, device=device),
    }


@torch.no_grad()
def evaluate_recall_batched(
    model: Any,
    tokenizer: Any,
    items: list[dict[str, str]],
    device: str,
    batch_size: int = 32,
) -> dict[str, float]:
    model.eval()
    prev_side = tokenizer.padding_side
    tokenizer.padding_side = "left"
    exact_hits = 0
    old_hits = 0
    total = len(items)

    for start in range(0, total, batch_size):
        chunk = items[start : start + batch_size]
        prompts = [f"Question: {it['prompt']}\nAnswer: " for it in chunk]
        enc = tokenizer(prompts, return_tensors="pt", padding=True, add_special_tokens=False).to(device)
        prompt_len = enc["input_ids"].shape[1]
        gen = model.generate(
            input_ids=enc["input_ids"],
            attention_mask=enc["attention_mask"],
            max_new_tokens=16,
            do_sample=False,
            pad_token_id=tokenizer.pad_token_id,
            eos_token_id=tokenizer.eos_token_id,
        )
        preds = tokenizer.batch_decode(gen[:, prompt_len:], skip_special_tokens=True)
        for it, pred in zip(chunk, preds):
            p_clean = pred.strip().splitlines()[0].strip() if pred.strip() else ""
            if p_clean == it["answer"]:
                exact_hits += 1
            if "old_answer" in it and p_clean == it["old_answer"]:
                old_hits += 1

    tokenizer.padding_side = prev_side
    out = {"accuracy": round(exact_hits / max(total, 1), 4), "hits": exact_hits, "total": total}
    if any("old_answer" in it for it in items):
        out["stale_old_rate"] = round(old_hits / max(total, 1), 4)
    return out


def shrink_and_perturb_lora(model: Any, shrink: float = 0.985, noise_std: float = 1e-4) -> None:
    """Ash & Adams (2020) Shrink-and-Perturb applied to LoRA parameters between phases."""
    with torch.no_grad():
        for name, p in model.named_parameters():
            if not p.requires_grad:
                continue
            p.data.mul_(shrink)
            if "lora_A" in name:
                p.data.add_(torch.randn_like(p.data) * noise_std)


def train_phase(
    model: Any,
    tokenizer: Any,
    opt: Any,
    items: list[dict[str, str]],
    device: str,
    epochs: int,
    batch_size: int,
    seed: int,
    cbp_hook: LoRACBPRankRefreshHook | None = None,
    meta_opt: NormalizedMetaStepLoRAOptimizer | None = None,
    max_steps_override: int | None = None,
) -> dict[str, float]:
    model.train()
    rng = random.Random(seed)
    losses: list[float] = []
    steps = 0
    t0 = time.perf_counter()

    for _ep in range(epochs):
        order = list(items)
        rng.shuffle(order)
        for start in range(0, len(order), batch_size):
            batch_items = order[start : start + batch_size]
            batch = encode_sft_batch(tokenizer, batch_items, device=device)
            opt.zero_grad()
            out = model(**batch)
            loss = out.loss
            loss.backward()
            if not isinstance(opt, NormalizedMetaStepLoRAOptimizer):
                torch.nn.utils.clip_grad_norm_(
                    [p for p in model.parameters() if p.requires_grad], 1.0
                )
            opt.step()
            if cbp_hook is not None:
                cbp_hook.step(meta_opt=meta_opt)
            losses.append(float(loss.detach().item()))
            steps += 1
            if max_steps_override is not None and steps >= max_steps_override:
                torch.cuda.synchronize()
                return {
                    "steps": steps,
                    "final_loss": round(losses[-1], 5),
                    "mean_loss": round(statistics.fmean(losses), 5),
                    "wall_s": round(time.perf_counter() - t0, 3),
                }

    torch.cuda.synchronize()
    return {
        "steps": steps,
        "final_loss": round(losses[-1], 5),
        "mean_loss": round(statistics.fmean(losses), 5),
        "wall_s": round(time.perf_counter() - t0, 3),
    }


def make_lora_and_opt(base_model: Any, variant: str, seed: int):
    torch.manual_seed(seed)
    lora_cfg = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.0,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
    )
    model = get_peft_model(base_model, lora_cfg)
    trainable = [p for p in model.parameters() if p.requires_grad]
    cbp_hook = None
    meta_opt = None

    if variant == "sgd":
        opt: Any = torch.optim.SGD(trainable, lr=8e-3, momentum=0.9)
    elif variant in ("adamw", "adamw_sp", "fresh_phase3_adamw"):
        opt = torch.optim.AdamW(trainable, lr=8e-4, weight_decay=0.01)
    elif variant == "meta_step_lora":
        opt = NormalizedMetaStepLoRAOptimizer(
            trainable,
            alpha_init=6e-4,
            theta=0.08,
            decay=2e-4,
            alpha_min=5e-5,
            alpha_max=3e-3,
            max_grad_norm=1.0,
        )
        meta_opt = opt
    elif variant == "meta_step_lora_cbp":
        opt = NormalizedMetaStepLoRAOptimizer(
            trainable,
            alpha_init=6e-4,
            theta=0.08,
            decay=2e-4,
            alpha_min=5e-5,
            alpha_max=3e-3,
            max_grad_norm=1.0,
        )
        meta_opt = opt
        cbp_hook = LoRACBPRankRefreshHook(
            model, decay=0.95, maturity_threshold=12, replacement_rate=0.03
        )
    else:
        raise ValueError(f"Unknown variant: {variant}")

    return model, opt, cbp_hook, meta_opt


def run_single(
    base_state_cpu: dict[str, torch.Tensor],
    base_model: Any,
    tokenizer: Any,
    variant: str,
    seed: int,
    device: str,
    epochs: int,
    batch_size: int,
    max_steps_override: int | None = None,
) -> dict[str, Any]:
    # Restore clean untouched base weights before attaching a fresh LoRA adapter
    base_model.load_state_dict(base_state_cpu, strict=True)
    phases = build_synthetic_coding_fact_phases(seed)
    model, opt, cbp_hook, meta_opt = make_lora_and_opt(base_model, variant, seed)

    t0 = time.perf_counter()
    if variant == "fresh_phase3_adamw":
        # Freshly initialized Phase-3 plasticity control (skips Phases 1 & 2)
        p3_tr = train_phase(
            model, tokenizer, opt, phases["phase3_new"], device, epochs, batch_size, seed + 3,
            max_steps_override=max_steps_override,
        )
        p3_eval = evaluate_recall_batched(model, tokenizer, phases["phase3_new"], device)
        rec = {
            "variant": variant,
            "seed": seed,
            "phase3_train": p3_tr,
            "phase3_new_acc": p3_eval["accuracy"],
            "total_wall_s": round(time.perf_counter() - t0, 3),
        }
    else:
        p1_tr = train_phase(
            model, tokenizer, opt, phases["phase1_all"], device, epochs, batch_size, seed + 1,
            cbp_hook=cbp_hook, meta_opt=meta_opt, max_steps_override=max_steps_override,
        )
        p1_after_p1 = evaluate_recall_batched(model, tokenizer, phases["phase1_all"], device)

        if variant == "adamw_sp":
            shrink_and_perturb_lora(model, shrink=0.95, noise_std=2e-4)

        p2_tr = train_phase(
            model, tokenizer, opt, phases["phase2_train"], device, epochs, batch_size, seed + 2,
            cbp_hook=cbp_hook, meta_opt=meta_opt, max_steps_override=max_steps_override,
        )
        p2_upd_eval = evaluate_recall_batched(model, tokenizer, phases["phase2_updates"], device)
        p1_ret_after_p2 = evaluate_recall_batched(model, tokenizer, phases["phase1_unchanged"], device)

        if variant == "adamw_sp":
            shrink_and_perturb_lora(model, shrink=0.95, noise_std=2e-4)

        p3_tr = train_phase(
            model, tokenizer, opt, phases["phase3_new"], device, epochs, batch_size, seed + 3,
            cbp_hook=cbp_hook, meta_opt=meta_opt, max_steps_override=max_steps_override,
        )
        p3_new_eval = evaluate_recall_batched(model, tokenizer, phases["phase3_new"], device)
        p2_upd_after_p3 = evaluate_recall_batched(model, tokenizer, phases["phase2_updates"], device)
        p1_ret_after_p3 = evaluate_recall_batched(model, tokenizer, phases["phase1_unchanged"], device)

        rec = {
            "variant": variant,
            "seed": seed,
            "phase1_train": p1_tr,
            "phase2_train": p2_tr,
            "phase3_train": p3_tr,
            "p1_acc_after_p1": p1_after_p1["accuracy"],
            "p2_overwrite_acc_after_p2": p2_upd_eval["accuracy"],
            "p2_stale_old_rate_after_p2": p2_upd_eval.get("stale_old_rate", 0.0),
            "p1_unchanged_retention_after_p2": p1_ret_after_p2["accuracy"],
            "phase3_new_acc": p3_new_eval["accuracy"],
            "p2_overwrite_retention_after_p3": p2_upd_after_p3["accuracy"],
            "p1_unchanged_retention_after_p3": p1_ret_after_p3["accuracy"],
            "total_wall_s": round(time.perf_counter() - t0, 3),
        }
        if meta_opt is not None:
            rec["meta_step_stats"] = meta_opt.summary_stats()
        if cbp_hook is not None:
            rec["cbp_rank_channels_reinitialized"] = cbp_hook.total_reinitialized

    # Unwrap PEFT cleanly so base_model stays pure for next run
    model.unload()
    del model, opt
    gc.collect()
    torch.cuda.empty_cache()
    return rec


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="Run a fast 1-step smoke check (no full sweep).")
    parser.add_argument("--epochs", type=int, default=6)
    parser.add_argument("--batch-size", type=int, default=8)
    args = parser.parse_args()

    os.environ.setdefault("HF_HOME", str(TOOLING_DIR / "hf_cache"))
    os.environ.setdefault("TMPDIR", str(TOOLING_DIR / "tmp"))
    import transformers

    assert transformers.__version__ == "5.27.1", f"Expected 5.27.1, got {transformers.__version__}"
    device = "cuda:0"
    torch.cuda.reset_peak_memory_stats()

    tok = AutoTokenizer.from_pretrained(MODEL_ID, local_files_only=True)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    base_model = AutoModelForCausalLM.from_pretrained(
        MODEL_ID, dtype=torch.bfloat16, local_files_only=True
    ).to(device)
    base_state_cpu = {k: v.detach().cpu().clone() for k, v in base_model.state_dict().items()}

    if args.smoke:
        print("=== Trial B SMOKE CHECK (1 step per phase on meta_step_lora_cbp) ===", flush=True)
        rec = run_single(
            base_state_cpu, base_model, tok, "meta_step_lora_cbp", SEEDS[0], device,
            epochs=1, batch_size=args.batch_size, max_steps_override=1,
        )
        print(json.dumps(rec, indent=2))
        print("Trial B smoke check PASSED!")
        return

    variants = [
        "sgd",
        "adamw",
        "adamw_sp",
        "meta_step_lora",
        "meta_step_lora_cbp",
        "fresh_phase3_adamw",
    ]
    print(f"=== Step 3b (Trial B): {len(variants)} variants x {len(SEEDS)} seeds on {MODEL_ID} ===", flush=True)
    t_all = time.perf_counter()
    results_by_variant: dict[str, list[dict[str, Any]]] = {v: [] for v in variants}

    for v in variants:
        for seed in SEEDS:
            r = run_single(
                base_state_cpu, base_model, tok, v, seed, device,
                epochs=args.epochs, batch_size=args.batch_size,
            )
            results_by_variant[v].append(r)
            if v == "fresh_phase3_adamw":
                print(f"  [{v:20s} seed={seed}] p3_new={r['phase3_new_acc']:.3f} ({r['total_wall_s']}s)", flush=True)
            else:
                print(
                    f"  [{v:20s} seed={seed}] p1={r['p1_acc_after_p1']:.3f} "
                    f"p2_upd={r['p2_overwrite_acc_after_p2']:.3f} "
                    f"p1_ret@p2={r['p1_unchanged_retention_after_p2']:.3f} "
                    f"p3_new={r['phase3_new_acc']:.3f} "
                    f"p1_ret@p3={r['p1_unchanged_retention_after_p3']:.3f} ({r['total_wall_s']}s)",
                    flush=True,
                )

    summary: dict[str, Any] = {}
    for v, rows in results_by_variant.items():
        if v == "fresh_phase3_adamw":
            summary[v] = {
                "phase3_new_acc": mean_std([r["phase3_new_acc"] for r in rows]),
                "total_wall_s": mean_std([r["total_wall_s"] for r in rows]),
                "runs": rows,
            }
        else:
            summary[v] = {
                "p1_acc_after_p1": mean_std([r["p1_acc_after_p1"] for r in rows]),
                "p2_overwrite_acc_after_p2": mean_std([r["p2_overwrite_acc_after_p2"] for r in rows]),
                "p2_stale_old_rate_after_p2": mean_std([r["p2_stale_old_rate_after_p2"] for r in rows]),
                "p1_unchanged_retention_after_p2": mean_std([r["p1_unchanged_retention_after_p2"] for r in rows]),
                "phase3_new_acc": mean_std([r["phase3_new_acc"] for r in rows]),
                "p2_overwrite_retention_after_p3": mean_std([r["p2_overwrite_retention_after_p3"] for r in rows]),
                "p1_unchanged_retention_after_p3": mean_std([r["p1_unchanged_retention_after_p3"] for r in rows]),
                "total_wall_s": mean_std([r["total_wall_s"] for r in rows]),
                "runs": rows,
            }

    payload = {
        "schema": "evoh.item2a.networkidbd_lora/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": (
            "Experimental project-authored cross-entropy LoRA extension (NormalizedMetaStepLoRAOptimizer), "
            "explicitly NOT verbatim Oak Lab scalar NetworkIDBD."
        ),
        "model_id": MODEL_ID,
        "transformers_version": transformers.__version__,
        "device": torch.cuda.get_device_name(0),
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 4),
        "seeds": SEEDS,
        "epochs_per_phase": args.epochs,
        "batch_size": args.batch_size,
        "total_wall_s": round(time.perf_counter() - t_all, 2),
        "variants": summary,
    }
    out_path = ITEM_DIR / "data" / "networkidbd-lora.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved Trial B results -> {out_path} ({payload['total_wall_s']}s)", flush=True)


if __name__ == "__main__":
    main()
