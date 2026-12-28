# Hardware Feasibility Report (Local WSL2 ROCm `gfx1100` & Hybrid Cloud Boundary)

**Measured date:** 2026-12-23  
**Workstation:** AMD Ryzen 9 7950X3D (32 logical CPUs), **15.5 GiB WSL2 RAM** (+ 4 GiB swap), **AMD Radeon RX 7900 XTX** (`gfx1100`, 96 CUs, **23.96 GiB VRAM** via `/dev/dxg`, `/opt/rocm/core-10.2`, `HIP 7.17.26434`).  
**Software stack:** Isolated disk-backed venv at `tooling/h1-h2-feasibility/.venv` (`torch 2.15.0+rocm10.2.0` via `https://stable.repo.amd.com/rocm/whl-next/` `torch[device-gfx1100]`, `transformers 5.27.1` + tiny `transformers==5.4.0` overlay for `Metis-4B`, `peft 0.22.0`, `accelerate 1.16.0`, `triton 3.9.0+rocm10.2.0`). Total tooling + model-cache footprint peaked at ~32 GiB and sits at **~30 GiB** after clearing `pip_cache` (well within the **100 GiB hard storage cap**; zero caches placed in RAM-backed `/tmp`).  
**Cloud spend in Item 1:** **`$0.00`** ([`data/cloud-runs.json`](data/cloud-runs.json)).

---

## 1. Raw GPU Compute & Attention Probe ([`data/benchmarks/rocm-probe.json`](data/benchmarks/rocm-probe.json))

- **Device detection:** `torch.cuda.is_available() == True` natively with zero `HSA_OVERRIDE_GFX_VERSION` hacks (`AMD Radeon RX 7900 XTX`, `gfx1100`, 23.196 GiB free of 23.961 GiB).
- **4096×4096 GEMM:** **FP16 = 88.94 TFLOPS** (1.545 ms), **BF16 = 85.32 TFLOPS** (1.611 ms), **FP32 = 21.79 TFLOPS** (6.309 ms).
- **BF16 SDPA (forward + backward):** `MATH` = **ok**, **`FLASH_ATTENTION` = ok**, **`EFFICIENT_ATTENTION` = ok** (`CUDNN_ATTENTION` unsupported as expected on ROCm).
- **PEFT LoRA sanity:** Passed cleanly (`loss: 1.031 → 1.000`).
- **Telemetry note:** `rocm-smi` fails inside WSL2 (`amdgpu` kernel module absent), and `rocprofiler-sdk` logs non-fatal warnings about missing `librocdxg.so` for GPU profiling, while **`/usr/bin/amd-smi`** and **`torch.cuda.mem_get_info()` / `max_memory_allocated()`** + `/proc/self/status` `VmHWM` provide reliable telemetry.

---

## 2. Serving, Host-RAM, and Co-Residency / Swap ([`data/benchmarks/serving.json`](data/benchmarks/serving.json))

### Per-Model Serving Measurements (BF16, `low_cpu_mem_usage=True`)

| Model | Params | Loader | Warm/Cold Load | VRAM Loaded | Peak VRAM (2K / 8K) | Peak Host RAM (`VmHWM`) | Prefill tok/s (2K / 8K) | Decode tok/s (2K / 8K) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **`Qwen/Qwen2.5-Coder-0.5B-Instruct`** | 0.494B | `AutoModelForCausalLM` | 1.76 s (warm) | **0.93 GiB** | **1.63 / 3.45 GiB** | **2.17 GiB** | **25,641 / 44,193** | **60.9 / 75.3** |
| **`Qwen/Qwen3-0.6B`** | 0.596B | `AutoModelForCausalLM` | 2.29 s (warm) | **1.11 GiB** | **2.02 / 4.42 GiB** | **2.59 GiB** | **21,382 / 25,711** | **54.1 / 46.4** |
| **`Qwen/Qwen3.5-0.8B`** | 0.853B | `AutoModelForMultimodalLM` | 20.90 s (cold) | **1.62 GiB** | **2.74 / 5.66 GiB** | **3.24 GiB** | 7,148 / 8,720 | 42.8 / 61.7 |
| **`allenai/DR-Tulu2-4B`** | 4.539B | `AutoModelForMultimodalLM` | 87.10 s (cold) / 9.03 s (warm) | **8.55 GiB** | **9.78 / 12.84 GiB** | **5.87 GiB** | 3,905 / 3,468 | 35.1 / 46.4 |

*Loader discovery:* Although `DR-Tulu2-4B` has architecture `Qwen3_5ForConditionalGeneration` (`AutoModelForMultimodalLM`), it ships **no `preprocessor_config.json`**, so calling `AutoProcessor.from_pretrained` raises `OSError`; loading the tokenizer directly via `AutoTokenizer.from_pretrained` works cleanly for both `DR-Tulu2-4B` and `Qwen3.5-0.8B` without requiring `pillow`/`torchvision`.

### Single-GPU Simultaneous Co-Residency vs. Sequential Swap (24 GiB VRAM / 15.5 GiB WSL2 RAM)

- **Co-residency A (`DR-Tulu2-4B` + `Qwen2.5-Coder-0.5B-Instruct`):** **PASS** — **9.62 GiB peak VRAM** (**13.16 GiB free remaining**), **5.88 GiB peak host RAM**.
- **Co-residency B (`DR-Tulu2-4B` + `Qwen3.5-0.8B`):** **PASS** — **10.32 GiB peak VRAM** (**12.45 GiB free remaining**), **5.88 GiB peak host RAM**.
- **Sequential unload/reload swap:** Unload = **0.25 s**; warm reload `DR-Tulu2-4B` = **9.03 s**; warm reload `0.5B` = **2.32 s**; peak host RAM = **7.27 GiB**.
- **Analytical co-residency with Muse Glimmer 1.5 (30B) Q4_K GGUF:** Text-only Q4_K (15.69 GB, ~16.7 GiB VRAM at 32K context with `q8_0` KV) + `Qwen2.5-Coder-0.5B-Instruct` BF16 (0.93–1.63 GiB) totals **~18.3 GiB < 24 GiB VRAM** — confirming why the operator's **≤ 1B ideal memory-model constraint** enables single-GPU co-residency even alongside a 30B local strong executive!
- **Muse Glimmer 1.5 (30B) local build gap:** Attempting `cmake -DGGML_HIP=ON` on `ggml-org/llama.cpp` (`962e7fd9`) failed at configure because `/opt/rocm/core-10.2` omits HIP/rocBLAS CMake development files (`hip-lang-config.cmake`, `rocblas-config.cmake`) and no prebuilt `llama-server` binary is installed (`data/logs/step4-llamacpp-build.txt`). Installing a prebuilt ROCm/Vulkan `llama.cpp` release binary or ROCm 10.2 devel packages unblocks local 30B Q4_K serving without touching PyTorch.
- **NVIDIA Nemotron Dory2.0 (4B):** Blocked on local ROCm as of 2026-12-23 (`ggml-org/llama.cpp#32766` draft PR restricts rectangular GDN to CPU, CUDA, and Metal — no HIP backend yet). Runnable on Cloud CUDA via NVIDIA's pinned fork branch (`shan18/llama.cpp@nemotron-academia`).

---

## 3. MeMo-Style LoRA SFT & Sleep-Consolidation Proxy ([`data/benchmarks/memo-lora.json`](data/benchmarks/memo-lora.json))

| Run | Base Model | LoRA Rank | Pairs × Epochs (Steps) | Train Wall Time | Sec/Step | Pairs/s | Peak VRAM | Adapter Disk | Merge Time | Mechanical Sanity Check* |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `memo_qwen25_0.5b_r8` | `Qwen2.5-Coder-0.5B` | 8 | 64 × 5 (40) | **9.51 s** | 0.238 s | 33.7 | **1.66 GiB** | 16.8 MiB | 32 ms | Loss 3.72→0.0001; recall `False → True` |
| `memo_qwen25_0.5b_r16` | `Qwen2.5-Coder-0.5B` | 16 | 64 × 5 (40) | **7.45 s** | **0.186 s** | **43.0** | **1.71 GiB** | 33.6 MiB | 32 ms | Loss 3.72→0.0000; recall `False → True` |
| `sleep_proxy_0.5b_r16` | `Qwen2.5-Coder-0.5B` | 16 | 128 × 4 (64) | **13.53 s** | 0.211 s | 37.9 | **1.71 GiB** | 33.6 MiB | 35 ms | Loss 4.34→0.0001; recall `False → True` |
| `memo_qwen35_0.8b_r16` | `Qwen3.5-0.8B` (hybrid) | 16 | 64 × 5 (40) | **151.20 s** | 3.780 s | 2.1 | 2.82 GiB | 24.4 MiB | 26 ms | Loss 2.78→0.0315 (partial token match) |
| `memo_drtulu2_4b_r16` | `DR-Tulu2-4B` (hybrid) | 16 | 64 × 3 (48, bs=4) | **114.09 s** | 2.377 s | 1.7 | 9.37 GiB | 81.0 MiB | 54 ms | Loss 3.18→0.0002 (partial token match) |

*\*Mechanical sanity check only — verifies gradient flow and adapter plumbing on a single planted synthetic token, NOT H2 agent-learning efficacy.*

**Critical architectural takeaway:** Standard Transformer ≤ 1B models (`Qwen2.5-Coder-0.5B-Instruct`, `Qwen3-0.6B`) train **~20× faster** on local ROCm (`0.19 s/step`, **7.5 s** per 64-pair reflection update!) than `Qwen3.5` hybrid linear-attention models (`3.78 s/step`), because `Qwen3.5`'s `linear_attention` layers fall back to eager PyTorch recurrence without `flash-linear-attention` / `causal-conv1d`.

---

## 4. Native State (`Metis-4B`), Compact State (`MEM1`), and `NetworkIDBD + CBP` ([`data/benchmarks/state-and-idbd.json`](data/benchmarks/state-and-idbd.json))

- **Family 2 — `IAAR-Shanghai/Metis-4B` (4.967B params, LIVE on local WSL2 ROCm!):**
  - **Version pin catch:** Fails on `transformers 5.27.1` (removed `Qwen3_5ModelOutputWithPast`, `create_causal_mask` signature change, key prefix refactor). **Succeeds cleanly under `transformers==5.4.0`** (matching upstream `environment.yml`) using pure-PyTorch fallback without `flash-attn` or `causal-conv1d`.
  - **Measured metrics:** Load = 27.50 s, **VRAM = 9.35 GiB loaded / 9.52 GiB peak**, **Peak host RAM = 9.64 GiB** (`9870.7 MiB`), `commit_memory=True` (52 tokens, first-run incl. Triton JIT) = **6.61 s**, query generate = **1.35 s**, `model.reset()` = **1.61 ms**.
  - **Fixed native state size & persistence:** 8 active full-attention Metis layers (layers 3, 7, 11, 15, 19, 23, 27, 31; each `[1, 1024, 1024]` `_state` + `[1, 1024, 1]` `_key_state`) = **16.016 MiB raw / 16.021 MiB on disk**; snapshot save = **35.5 ms**, restore = **29.5 ms**.
  - **Mechanical lifecycle check:** Committed `ORION-7391` without replaying text → recalled (`"The answer is ORION-7391."`), cleared cleanly after `model.reset()`, and restored verbatim after loading the 16.02 MiB snapshot.
  - **Constraints:** At 4.97B params it sits slightly above the strict 4.0B memory-model cap (and above the ≤ 1B ideal), and cannot co-reside locally with a 30B Q4 executive (though it fits solo or paired with an API executive, or alongside a 4B local executive at ~19–20 GiB total VRAM). Repo code is PolyForm Noncommercial 1.0.0.
- **Family 3 — `MEM1` compact `<IS>` overhead proxy (`Qwen/Qwen3-0.6B`):**
  - Across 8 simulated coding turns, compact `<IS>` state held turn-8 input tokens at **197 tokens vs. 928 tokens** for unpruned history (**0.212×**), with mean update latency **1.28 s** and **1.31 GiB peak VRAM**. Official `Mem-Lab/Qwen2.5-7B-RL-RAG-Q2-EM-Release` (7.6B FP32 = 30.48 GB) violates the ≤ 4B cap; RL-trained MEM1 at ≤ 1B–4B requires Cloud CUDA (`veRL` PPO).
- **Family 4 — `NetworkIDBD` + Dohare Continual Backprop (262K-param memory adapter head on `gfx1100`):**
  - Pure-PyTorch batch-size-1 online updates run at **1.06 ms/step** (`NetworkIDBD`) and **1.57 ms/step** (`NetworkIDBD + CBP`), vs. **0.92 ms/step** (`SGD`) and **0.94 ms/step** (`AdamW`), with **2.0× parameter memory** for `(beta, h)` meta-state (identical to AdamW's `(m, v)`). Note that on our small unnormalized-gradient synthetic probe (`mean_alpha` stayed at `0.02`), `meta_lr` scaling sensitivity is a real design factor to calibrate in Item 2 when attaching NetworkIDBD to LoRA adapters.
