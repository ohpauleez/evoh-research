#!/usr/bin/env python3
"""Step 4.1: Local WSL2 ROCm (gfx1100) PyTorch, SDPA, and PEFT LoRA probe."""
from __future__ import annotations

import json
import os
import platform
import time
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F
from peft import LoraConfig, get_peft_model


def read_vm_hwm_mb() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def main() -> None:
    out_path = Path("work/h1-h2-memory-feasibility/data/benchmarks/rocm-probe.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    result: dict = {
        "schema": "evoh.h1_h2_rocm_probe/v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": platform.python_version(),
        "torch_version": torch.__version__,
        "hip_version": torch.version.hip,
        "cuda_available": torch.cuda.is_available(),
        "device_count": torch.cuda.device_count() if torch.cuda.is_available() else 0,
    }

    if not torch.cuda.is_available():
        result["status"] = "failed_no_gpu"
        out_path.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return

    dev = torch.device("cuda:0")
    props = torch.cuda.get_device_properties(0)
    free_b, total_b = torch.cuda.mem_get_info(0)
    result["device"] = {
        "name": props.name,
        "gcn_arch_name": getattr(props, "gcnArchName", None),
        "total_vram_gib": round(total_b / (1024**3), 3),
        "free_vram_gib_initial": round(free_b / (1024**3), 3),
        "multi_processor_count": props.multi_processor_count,
    }

    # 1. GEMM TFLOPS sanity benchmark (4096 x 4096)
    gemm_results = {}
    n = 4096
    for dtype_name, dtype in [("fp16", torch.float16), ("bf16", torch.bfloat16), ("fp32", torch.float32)]:
        try:
            a = torch.randn(n, n, device=dev, dtype=dtype)
            b = torch.randn(n, n, device=dev, dtype=dtype)
            for _ in range(3):
                _ = a @ b
            torch.cuda.synchronize()
            iters = 20
            t0 = time.perf_counter()
            for _ in range(iters):
                c = a @ b
            torch.cuda.synchronize()
            dt = (time.perf_counter() - t0) / iters
            tflops = (2.0 * n * n * n) / dt / 1e12
            gemm_results[dtype_name] = {"status": "ok", "ms_per_matmul": round(dt * 1000, 3), "tflops": round(tflops, 2)}
            del a, b, c
            torch.cuda.empty_cache()
        except Exception as exc:
            gemm_results[dtype_name] = {"status": "error", "error": str(exc)}
    result["gemm_4096"] = gemm_results

    # 2. SDPA backend probes (BF16, B=2, H=16, S=1024, D=128)
    sdpa_results = {}
    from torch.nn.attention import SDPBackend, sdpa_kernel

    for bname, backend in [
        ("math", SDPBackend.MATH),
        ("flash_attention", SDPBackend.FLASH_ATTENTION),
        ("efficient_attention", SDPBackend.EFFICIENT_ATTENTION),
        ("cudnn_attention", SDPBackend.CUDNN_ATTENTION),
    ]:
        try:
            q = torch.randn(2, 16, 1024, 128, device=dev, dtype=torch.bfloat16, requires_grad=True)
            k = torch.randn(2, 16, 1024, 128, device=dev, dtype=torch.bfloat16, requires_grad=True)
            v = torch.randn(2, 16, 1024, 128, device=dev, dtype=torch.bfloat16, requires_grad=True)
            with sdpa_kernel(backend):
                out = F.scaled_dot_product_attention(q, k, v, is_causal=True)
                loss = out.float().mean()
                loss.backward()
            torch.cuda.synchronize()
            sdpa_results[bname] = {"status": "ok", "fwd_bwd": True}
            del q, k, v, out, loss
            torch.cuda.empty_cache()
        except Exception as exc:
            sdpa_results[bname] = {"status": "unsupported", "error": str(exc)[:220]}
    result["sdpa_backends_bf16"] = sdpa_results

    # 3. Tiny PEFT LoRA forward+backward sanity check
    try:
        class ToyNet(nn.Module):
            def __init__(self) -> None:
                super().__init__()
                self.proj = nn.Linear(512, 512, bias=False)
                self.out = nn.Linear(512, 128, bias=False)

            def forward(self, x: torch.Tensor) -> torch.Tensor:
                return self.out(F.silu(self.proj(x)))

        base = ToyNet().to(device=dev, dtype=torch.bfloat16)
        lora_cfg = LoraConfig(r=8, lora_alpha=16, target_modules=["proj", "out"])
        model = get_peft_model(base, lora_cfg)
        opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
        x = torch.randn(8, 512, device=dev, dtype=torch.bfloat16)
        y = torch.randn(8, 128, device=dev, dtype=torch.bfloat16)
        losses = []
        for _ in range(5):
            opt.zero_grad()
            loss = F.mse_loss(model(x), y)
            loss.backward()
            opt.step()
            losses.append(round(float(loss.item()), 5))
        torch.cuda.synchronize()
        result["peft_lora_sanity"] = {
            "status": "ok",
            "trainable_params": sum(p.numel() for p in model.parameters() if p.requires_grad),
            "total_params": sum(p.numel() for p in model.parameters()),
            "losses": losses,
            "loss_decreased": losses[-1] < losses[0],
        }
    except Exception as exc:
        result["peft_lora_sanity"] = {"status": "error", "error": str(exc)}

    result["peak_vram_allocated_gib"] = round(torch.cuda.max_memory_allocated(0) / (1024**3), 3)
    result["peak_host_ram_vmhwm_mib"] = read_vm_hwm_mb()
    result["status"] = "ok"

    out_path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
