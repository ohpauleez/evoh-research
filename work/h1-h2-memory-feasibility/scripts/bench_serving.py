#!/usr/bin/env python3
"""Step 4.2: Serving, host-RAM, VRAM, and co-residency/swap micro-benchmarks on local WSL2 ROCm."""
from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import torch
from transformers import (
    AutoConfig,
    AutoModelForCausalLM,
    AutoModelForMultimodalLM,
    AutoProcessor,
    AutoTokenizer,
)


def read_vm_hwm_mb() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def read_vm_rss_mb() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def load_model_and_tokenizer(repo_id: str, device: str = "cuda:0"):
    cfg = AutoConfig.from_pretrained(repo_id)
    archs = getattr(cfg, "architectures", None) or []
    is_multimodal = any("ConditionalGeneration" in a for a in archs)
    loader_name = "AutoModelForMultimodalLM" if is_multimodal else "AutoModelForCausalLM"
    model_cls = AutoModelForMultimodalLM if is_multimodal else AutoModelForCausalLM

    t0 = time.perf_counter()
    # Use AutoTokenizer directly for text-only inference (allenai/DR-Tulu2-4B ships no preprocessor_config.json
    # and Qwen3.5 text-only inference does not require PIL/torchvision image processors).
    tokenizer = AutoTokenizer.from_pretrained(repo_id)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    model = model_cls.from_pretrained(
        repo_id,
        dtype=torch.bfloat16,
        low_cpu_mem_usage=True,
    )
    model = model.to(device)
    model.eval()
    torch.cuda.synchronize()
    load_s = time.perf_counter() - t0
    n_params = sum(p.numel() for p in model.parameters())
    return model, tokenizer, loader_name, archs, load_s, n_params


@torch.no_grad()
def bench_one_context(model, tokenizer, device: str, ctx_len: int, gen_tokens: int = 64) -> dict:
    # Build deterministic token sequence of exact length ctx_len
    seed_text = (
        "You are assisting with a Java repository bug fix. "
        "Review JsonReader.nextInt and strict leading-zero handling. "
    )
    base_ids = tokenizer.encode(seed_text, add_special_tokens=False)
    reps = (ctx_len // max(len(base_ids), 1)) + 2
    ids = (base_ids * reps)[:ctx_len]
    input_ids = torch.tensor([ids], dtype=torch.long, device=device)
    attention_mask = torch.ones_like(input_ids, device=device)

    torch.cuda.reset_peak_memory_stats()
    torch.cuda.synchronize()

    # Warmup short forward
    _ = model(input_ids=input_ids[:, :64], use_cache=True)
    torch.cuda.synchronize()

    # Measure prefill latency
    t0 = time.perf_counter()
    out = model(input_ids=input_ids, attention_mask=attention_mask, use_cache=True)
    torch.cuda.synchronize()
    prefill_s = time.perf_counter() - t0
    del out
    torch.cuda.empty_cache()

    # Measure full prefill+decode generation (gen_tokens)
    t1 = time.perf_counter()
    gen = model.generate(
        input_ids=input_ids,
        attention_mask=attention_mask,
        max_new_tokens=gen_tokens,
        min_new_tokens=gen_tokens,
        do_sample=False,
        use_cache=True,
        pad_token_id=tokenizer.pad_token_id,
    )
    torch.cuda.synchronize()
    total_gen_s = time.perf_counter() - t1
    new_toks = int(gen.shape[1] - input_ids.shape[1])
    decode_s = max(total_gen_s - prefill_s, 1e-6)
    peak_vram_gib = torch.cuda.max_memory_allocated() / (1024**3)
    del gen, input_ids, attention_mask
    torch.cuda.empty_cache()
    return {
        "context_tokens": ctx_len,
        "generated_tokens": new_toks,
        "prefill_s": round(prefill_s, 4),
        "prefill_tok_per_s": round(ctx_len / max(prefill_s, 1e-6), 2),
        "total_gen_s": round(total_gen_s, 4),
        "decode_s_est": round(decode_s, 4),
        "decode_tok_per_s_est": round(new_toks / decode_s, 2),
        "peak_vram_allocated_gib": round(peak_vram_gib, 3),
        "host_rss_mib": read_vm_rss_mb(),
        "host_hwm_mib": read_vm_hwm_mb(),
    }


def benchmark_single_model_in_subprocess(repo_id: str) -> dict:
    """Run each model in a fresh subprocess so VmHWM and VRAM peaks are exact per model."""
    cmd = [sys.executable, __file__, "--worker", repo_id]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
    elapsed = round(time.perf_counter() - t0, 2)
    if proc.returncode != 0:
        return {
            "repo_id": repo_id,
            "status": "error",
            "returncode": proc.returncode,
            "elapsed_s": elapsed,
            "stderr_tail": proc.stderr[-1200:],
        }
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("WORKER_JSON:"):
            rec = json.loads(line[len("WORKER_JSON:"):])
            rec["subprocess_wall_s"] = elapsed
            return rec
    return {
        "repo_id": repo_id,
        "status": "error_no_json",
        "elapsed_s": elapsed,
        "stdout_tail": proc.stdout[-800:],
        "stderr_tail": proc.stderr[-800:],
    }


def run_worker(repo_id: str) -> None:
    device = "cuda:0"
    torch.cuda.reset_peak_memory_stats()
    free_before, total_b = torch.cuda.mem_get_info(0)
    model, tok, loader_name, archs, load_s, n_params = load_model_and_tokenizer(repo_id, device=device)
    vram_after_load = torch.cuda.memory_allocated() / (1024**3)
    ctxs = {}
    for ctx_len in (2048, 8192):
        try:
            ctxs[str(ctx_len)] = bench_one_context(model, tok, device, ctx_len=ctx_len, gen_tokens=64)
        except Exception as exc:
            ctxs[str(ctx_len)] = {"status": "error", "error": str(exc)[:300]}
    rec = {
        "repo_id": repo_id,
        "status": "ok",
        "loader_class": loader_name,
        "architectures": archs,
        "param_count": n_params,
        "param_count_b": round(n_params / 1e9, 3),
        "cold_load_to_gpu_s": round(load_s, 3),
        "vram_after_load_gib": round(vram_after_load, 3),
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 3),
        "total_gpu_vram_gib": round(total_b / (1024**3), 3),
        "peak_host_ram_vmhwm_mib": read_vm_hwm_mb(),
        "contexts": ctxs,
    }
    print("WORKER_JSON:" + json.dumps(rec))


def run_coresidency_and_swap() -> dict:
    """Test co-residency (4B local exec + <=1B memory) and sequential unload/reload swap."""
    device = "cuda:0"
    exec_id = "allenai/DR-Tulu2-4B"
    mem_id = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
    mem2_id = "Qwen/Qwen3.5-0.8B"
    out: dict = {"exec_model": exec_id, "mem_model_primary": mem_id, "mem_model_secondary": mem2_id}

    # Test 1: Simultaneous co-residency (DR-Tulu2-4B + Qwen2.5-Coder-0.5B-Instruct)
    torch.cuda.reset_peak_memory_stats()
    m_exec, tok_exec, _, _, t_load_exec, _ = load_model_and_tokenizer(exec_id, device)
    m_mem, tok_mem, _, _, t_load_mem, _ = load_model_and_tokenizer(mem_id, device)
    with torch.no_grad():
        ids_m = tok_mem("Memory fact: Strictness.LENIENT was deprecated in Gson 2.11.", return_tensors="pt").to(device)
        _ = m_mem.generate(**ids_m, max_new_tokens=32, do_sample=False, pad_token_id=tok_mem.pad_token_id)
        ids_e = tok_exec("Explain strict leading-zero parsing in Java.", return_tensors="pt").to(device)
        _ = m_exec.generate(**ids_e, max_new_tokens=32, do_sample=False, pad_token_id=tok_exec.pad_token_id)
    torch.cuda.synchronize()
    free_b, total_b = torch.cuda.mem_get_info(0)
    out["coresident_4b_plus_0.5b"] = {
        "status": "ok",
        "vram_allocated_gib": round(torch.cuda.memory_allocated() / (1024**3), 3),
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 3),
        "vram_free_remaining_gib": round(free_b / (1024**3), 3),
        "host_rss_mib": read_vm_rss_mb(),
        "host_hwm_mib": read_vm_hwm_mb(),
    }

    # Swap out 0.5B and co-reside Qwen3.5-0.8B alongside DR-Tulu2-4B
    del m_mem, tok_mem
    gc.collect()
    torch.cuda.empty_cache()

    m_mem2, tok_mem2, _, _, t_load_mem2, _ = load_model_and_tokenizer(mem2_id, device)
    with torch.no_grad():
        ids_m2 = tok_mem2("Summarize API migration rule.", return_tensors="pt").to(device)
        _ = m_mem2.generate(**ids_m2, max_new_tokens=32, do_sample=False, pad_token_id=tok_mem2.pad_token_id)
        ids_e2 = tok_exec("Verify null handling in JsonTreeWriter.", return_tensors="pt").to(device)
        _ = m_exec.generate(**ids_e2, max_new_tokens=32, do_sample=False, pad_token_id=tok_exec.pad_token_id)
    torch.cuda.synchronize()
    free_b2, _ = torch.cuda.mem_get_info(0)
    out["coresident_4b_plus_0.87b"] = {
        "status": "ok",
        "vram_allocated_gib": round(torch.cuda.memory_allocated() / (1024**3), 3),
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 3),
        "vram_free_remaining_gib": round(free_b2 / (1024**3), 3),
        "host_rss_mib": read_vm_rss_mb(),
        "host_hwm_mib": read_vm_hwm_mb(),
    }

    # Test 2: Sequential unload + warm reload swap timing
    t_unload0 = time.perf_counter()
    del m_mem2, tok_mem2, m_exec, tok_exec
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.synchronize()
    unload_s = time.perf_counter() - t_unload0

    t_swap_exec0 = time.perf_counter()
    m_exec, tok_exec, _, _, _, _ = load_model_and_tokenizer(exec_id, device)
    swap_exec_s = time.perf_counter() - t_swap_exec0
    del m_exec, tok_exec
    gc.collect()
    torch.cuda.empty_cache()

    t_swap_mem0 = time.perf_counter()
    m_mem, tok_mem, _, _, _, _ = load_model_and_tokenizer(mem_id, device)
    swap_mem_s = time.perf_counter() - t_swap_mem0
    del m_mem, tok_mem
    gc.collect()
    torch.cuda.empty_cache()

    out["sequential_swap"] = {
        "status": "ok",
        "unload_s": round(unload_s, 3),
        "warm_reload_4b_s": round(swap_exec_s, 3),
        "warm_reload_0.5b_s": round(swap_mem_s, 3),
        "peak_host_ram_vmhwm_mib": read_vm_hwm_mb(),
    }
    print("CORES_JSON:" + json.dumps(out))
    return out


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        run_worker(sys.argv[2])
        return
    if len(sys.argv) == 2 and sys.argv[1] == "--coresidency":
        run_coresidency_and_swap()
        return

    out_path = Path("work/h1-h2-memory-feasibility/data/benchmarks/serving.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    models = [
        "Qwen/Qwen2.5-Coder-0.5B-Instruct",
        "Qwen/Qwen3-0.6B",
        "Qwen/Qwen3.5-0.8B",
        "allenai/DR-Tulu2-4B",
    ]

    model_results = []
    for mid in models:
        print(f"=== Benchmarking {mid} ===", flush=True)
        rec = benchmark_single_model_in_subprocess(mid)
        model_results.append(rec)
        print(json.dumps(rec, indent=2), flush=True)

    print("=== Benchmarking co-residency & sequential swap ===", flush=True)
    proc = subprocess.run([sys.executable, __file__, "--coresidency"], capture_output=True, text=True, timeout=1200)
    cores_rec: dict = {"status": "error", "stderr_tail": proc.stderr[-1000:]}
    if proc.returncode == 0:
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("CORES_JSON:"):
                cores_rec = json.loads(line[len("CORES_JSON:"):])
                break
    print(json.dumps(cores_rec, indent=2), flush=True)

    payload = {
        "schema": "evoh.h1_h2_serving_bench/v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "device": "AMD Radeon RX 7900 XTX (gfx1100, WSL2 ROCm 10.2.0)",
        "models": model_results,
        "coresidency_and_swap": cores_rec,
        "muse_glimmer_1_5_30b": {
            "status": "pending_llama_cpp_probe_or_analytical",
            "note": "Populated by llama.cpp ROCm probe if built within 15-min cap, else analytical VRAM/RAM sizing.",
        },
        "nemotron_dory2_0_4b": {
            "status": "deferred_upstream_llama_cpp_hip",
            "hf_repo": "nvidia/NVIDIA-Nemotron-Labs-Dory2.0-4B-GGUF",
            "gguf_bf16_gb": 8.244,
            "blocker": "ggml-org/llama.cpp PR #32766 (draft, pending #32765 rectangular GDN) restricts rectangular GDN to CPU, CUDA, and Metal (commit a3bf0b8); no ROCm/HIP backend yet.",
        },
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
