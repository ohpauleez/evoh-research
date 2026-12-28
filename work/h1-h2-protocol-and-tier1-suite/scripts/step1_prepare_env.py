#!/usr/bin/env python3
"""Step 1: Verify environment, cache Qwen/Qwen3-4B (BF16) & BAAI/bge-small-en-v1.5 (MIT),
run local RX 7900 XTX smoke checks, and verify Item 2a artifact SHA-256 digests."""
from __future__ import annotations

import gc
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM2A_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"
TOOLING_ROOT = REPO_ROOT / "tooling"
FEAS_TOOLING = TOOLING_ROOT / "h1-h2-feasibility"
HF_CACHE = FEAS_TOOLING / "hf_cache"
TMP_DIR = FEAS_TOOLING / "tmp"

os.environ["HF_HOME"] = str(HF_CACHE)
os.environ["TMPDIR"] = str(TMP_DIR)
os.environ["PIP_CACHE_DIR"] = str(FEAS_TOOLING / "pip_cache")
os.environ["NPM_CONFIG_CACHE"] = str(TMP_DIR / "npm_cache")
TMP_DIR.mkdir(parents=True, exist_ok=True)
(TMP_DIR / "npm_cache").mkdir(parents=True, exist_ok=True)


def run_cmd(cmd: list[str]) -> dict[str, Any]:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return {
        "cmd": cmd,
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def read_mem_stats() -> dict[str, float | None]:
    vm_hwm_mib = None
    vm_rss_mib = None
    mem_avail_gib = None
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                vm_hwm_mib = round(int(line.split()[1]) / 1024.0, 2)
            elif line.startswith("VmRSS:"):
                vm_rss_mib = round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                mem_avail_gib = round(int(line.split()[1]) / (1024.0 * 1024.0), 3)
    except OSError:
        pass
    return {
        "vm_hwm_mib": vm_hwm_mib,
        "vm_rss_mib": vm_rss_mib,
        "mem_available_gib": mem_avail_gib,
    }


def resolve_hf_revision(model_id: str) -> str | None:
    hub_dir = HF_CACHE / "hub" / f"models--{model_id.replace('/', '--')}"
    ref_main = hub_dir / "refs" / "main"
    if ref_main.exists():
        return ref_main.read_text(encoding="utf-8").strip()
    snaps = sorted((hub_dir / "snapshots").glob("*")) if (hub_dir / "snapshots").exists() else []
    return snaps[-1].name if snaps else None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    import accelerate
    import peft
    import pydantic
    import pytest
    import torch
    import torch.nn.functional as F
    import transformers
    from transformers import AutoModel, AutoModelForCausalLM, AutoTokenizer

    assert transformers.__version__ == "5.27.1", f"Expected transformers==5.27.1, got {transformers.__version__}"
    assert torch.cuda.is_available(), "CUDA/ROCm GPU must be available"

    print("=== Step 1: Environment Prep & Local Model Caching ===", flush=True)
    print(f"Python={sys.version.split()[0]} torch={torch.__version__} transformers={transformers.__version__} pytest={pytest.__version__}", flush=True)

    # 1. Verify CLI tooling & bwrap live
    cli_checks = {
        "opencode": run_cmd(["opencode", "--version"]),
        "node": run_cmd(["node", "--version"]),
        "npm": run_cmd(["npm", "--version"]),
        "bwrap_version": run_cmd(["bwrap", "--version"]),
        "bwrap_smoke": run_cmd(["bwrap", "--ro-bind", "/", "/", "true"]),
        "pytest": run_cmd([sys.executable, "-m", "pytest", "--version"]),
    }
    for k, v in cli_checks.items():
        assert v["returncode"] == 0, f"CLI check failed for {k}: {v}"
        print(f"  CLI {k}: {v['stdout'] or 'OK'}", flush=True)

    # 2. Verify Item 2a artifact SHA-256 digests programmatically from Item 2a JSONs
    item2a_summary = json.loads((ITEM2A_DIR / "data" / "readiness-summary.json").read_text(encoding="utf-8"))
    item2a_metis = json.loads((ITEM2A_DIR / "data" / "metis-tf527-parity.json").read_text(encoding="utf-8"))

    expected_artifacts = {
        "metis_orion_snapshot": (
            FEAS_TOOLING / "item2a_artifacts" / "metis" / "metis_orion_snapshot.pt",
            item2a_metis["ported_tf527"]["snapshot_meta"]["sha256"],
        ),
        "mem1_4b_lora": (
            FEAS_TOOLING / "item2a_artifacts" / "mem1" / "qwen3-4b-runpod-lora" / "adapter_model.safetensors",
            item2a_summary["mechanisms"]["mem1_4b_runpod_h100"]["adapter_sha256"],
        ),
        "mem1_1.5b_lora": (
            FEAS_TOOLING / "item2a_artifacts" / "mem1" / "qwen25-1.5b-grpo-lora" / "adapter_model.safetensors",
            item2a_summary["mechanisms"]["mem1_1.5b_local_rocm"]["adapter_sha256"],
        ),
    }
    artifact_verification: dict[str, Any] = {}
    for name, (fpath, exp_sha) in expected_artifacts.items():
        assert fpath.exists(), f"Missing Item 2a artifact: {fpath}"
        act_sha = sha256_file(fpath)
        assert act_sha == exp_sha, f"SHA-256 mismatch for {name}: expected {exp_sha}, got {act_sha}"
        artifact_verification[name] = {
            "path": str(fpath.relative_to(REPO_ROOT)),
            "bytes": fpath.stat().st_size,
            "sha256": act_sha,
            "match": True,
        }
        print(f"  Verified {name}: {act_sha[:16]}... OK", flush=True)

    # 3. Cache & smoke-test BAAI/bge-small-en-v1.5 (MIT, 384-dim dense encoder)
    print("[1/2] Caching & testing BAAI/bge-small-en-v1.5 (MIT)...", flush=True)
    t_bge0 = time.perf_counter()
    bge_tok = AutoTokenizer.from_pretrained("BAAI/bge-small-en-v1.5")
    bge_model = AutoModel.from_pretrained("BAAI/bge-small-en-v1.5", dtype=torch.float32).to("cuda:0")
    bge_model.eval()
    bge_load_s = round(time.perf_counter() - t_bge0, 3)

    t_bge_enc0 = time.perf_counter()
    with torch.no_grad():
        enc = bge_tok(
            ["Double-entry ledger rounding uses banker's rounding.", "Frame codec validates CRC-32 checksums."],
            padding=True, truncation=True, max_length=256, return_tensors="pt",
        ).to("cuda:0")
        out = bge_model(**enc)
        cls_emb = F.normalize(out.last_hidden_state[:, 0, :].float(), p=2, dim=-1)
        sim = float((cls_emb[0] @ cls_emb[1]).item())
        emb_dim = int(cls_emb.shape[-1])
    torch.cuda.synchronize()
    bge_enc_s = round(time.perf_counter() - t_bge_enc0, 4)
    bge_rev = resolve_hf_revision("BAAI/bge-small-en-v1.5")
    assert emb_dim == 384, f"Expected 384-dim BGE embedding, got {emb_dim}"
    del bge_model, bge_tok, enc, out, cls_emb
    gc.collect()
    torch.cuda.empty_cache()
    print(f"  BGE OK: dim={emb_dim} rev={bge_rev} load_s={bge_load_s} enc_s={bge_enc_s} sim={sim:.4f}", flush=True)

    # 4. Cache & smoke-test Qwen/Qwen3-4B (Apache-2.0, BF16 strictly, enable_thinking=False)
    print("[2/2] Caching & testing Qwen/Qwen3-4B (Apache-2.0, BF16, enable_thinking=False)...", flush=True)
    torch.cuda.reset_peak_memory_stats()
    t_q0 = time.perf_counter()
    q_tok = AutoTokenizer.from_pretrained("Qwen/Qwen3-4B")
    if q_tok.pad_token_id is None:
        q_tok.pad_token = q_tok.eos_token
    q_model = AutoModelForCausalLM.from_pretrained("Qwen/Qwen3-4B", dtype=torch.bfloat16).to("cuda:0")
    q_model.eval()
    q_load_s = round(time.perf_counter() - t_q0, 3)

    prompt = q_tok.apply_chat_template(
        [{"role": "user", "content": "Reply with exactly: READY-QWEN3-4B"}],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    q_inp = q_tok(prompt, return_tensors="pt", add_special_tokens=False).to("cuda:0")
    t_qg0 = time.perf_counter()
    with torch.no_grad():
        q_out = q_model.generate(
            **q_inp,
            max_new_tokens=16,
            do_sample=False,
            pad_token_id=q_tok.pad_token_id,
            eos_token_id=q_tok.eos_token_id,
        )
    torch.cuda.synchronize()
    q_gen_s = round(time.perf_counter() - t_qg0, 3)
    q_reply = q_tok.decode(q_out[0, q_inp["input_ids"].shape[1] :], skip_special_tokens=True).strip()
    q_vram_gib = round(torch.cuda.max_memory_allocated() / (1024**3), 4)
    q_rev = resolve_hf_revision("Qwen/Qwen3-4B")
    mem_stats = read_mem_stats()
    del q_model, q_tok, q_inp, q_out
    gc.collect()
    torch.cuda.empty_cache()
    print(f"  Qwen3-4B OK: rev={q_rev} load_s={q_load_s} gen_s={q_gen_s} vram={q_vram_gib} GiB reply={q_reply!r}", flush=True)

    # 5. Check tooling storage strictly < 100 GiB
    du_out = subprocess.check_output(["du", "-sb", str(TOOLING_ROOT)], text=True)
    tooling_bytes = int(du_out.split()[0])
    tooling_gib = round(tooling_bytes / (1024.0**3), 3)
    assert tooling_bytes < 100 * (1024**3), f"tooling/ exceeded 100 GiB: {tooling_gib} GiB"

    payload = {
        "schema": "evoh.item2b.environment/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": str(Path(sys.executable).relative_to(REPO_ROOT)),
        "python_version": sys.version.split()[0],
        "packages": {
            "torch": torch.__version__,
            "transformers": transformers.__version__,
            "peft": peft.__version__,
            "accelerate": accelerate.__version__,
            "pydantic": pydantic.__version__,
            "pytest": pytest.__version__,
        },
        "local_gpu": {
            "cuda_available": True,
            "device_name": torch.cuda.get_device_name(0),
            "vram_total_gib": round(torch.cuda.get_device_properties(0).total_memory / (1024**3), 2),
        },
        "cli_tools": {
            k: v["stdout"] if v["stdout"] else "OK" for k, v in cli_checks.items()
        },
        "item2a_artifacts_verified": artifact_verification,
        "cached_models": {
            "bge_small_en_v1_5": {
                "model_id": "BAAI/bge-small-en-v1.5",
                "license": "MIT",
                "revision": bge_rev,
                "embedding_dim": emb_dim,
                "load_s": bge_load_s,
                "encode_2_sentences_s": bge_enc_s,
                "sample_cosine_sim": round(sim, 6),
            },
            "qwen3_4b": {
                "model_id": "Qwen/Qwen3-4B",
                "license": "Apache-2.0",
                "revision": q_rev,
                "dtype": "bfloat16",
                "enable_thinking": False,
                "load_s": q_load_s,
                "gen_16tok_s": q_gen_s,
                "sample_reply": q_reply,
                "peak_vram_allocated_gib": q_vram_gib,
                "host_memory_stats": mem_stats,
            },
        },
        "storage": {
            "tooling_bytes": tooling_bytes,
            "tooling_gib": tooling_gib,
            "cap_gib": 100.0,
            "within_cap": True,
        },
    }

    out_path = ITEM2B_DIR / "data" / "environment.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {out_path} (tooling={tooling_gib} GiB < 100 GiB)", flush=True)


if __name__ == "__main__":
    main()
