# Go / No-Go Mechanism Feasibility Matrix (H1 + H2)

**Date:** 2026-12-23  
**Machine-readable matrix:** [`data/feasibility-matrix.json`](data/feasibility-matrix.json)  
**Inputs:** [`data/environment.json`](data/environment.json), [`data/mechanism-audit.json`](data/mechanism-audit.json), [`data/candidate-models.json`](data/candidate-models.json), [`data/benchmarks/`](hardware-feasibility.md), [`data/cloud-runs.json`](data/cloud-runs.json), [`data/cost-scenarios.json`](data/cost-scenarios.json)

---

## 1. Classification Table

| Mechanism / Component | Family | Verdict | ≤ 4B / ≤ 1B Memory Fit | Local 24 GiB VRAM Co-Residency & Placement | Evidence & Key Caveats |
| --- | --- | --- | --- | --- | --- |
| **No cross-task memory** | Control (H1/H2) | **`go-local-rocm`** | N/A | Executive only | Baseline control for weak and strong recipients. |
| **H1 Equal-compute inference** (S43 repeated sampling) | H1 Control | **`go-local-rocm`** | N/A | Executive only | Matched total compute with adaptation paused; future Dory2.0 loop dial ($k=1\to4$) adds fixed-weight compute scaling. |
| **Episodic RAG** (BM25 + dense) | H2 Non-parametric | **`go-local-rocm`** | N/A | CPU/tiny embedder (<0.3 GiB) | `$0.00405/ep` (dominated by 2K injected executive tokens). |
| **Structured procedural docs** (REM/ExpeL/ACE) | H2 Non-parametric | **`go-local-rocm`** | N/A | Zero memory VRAM | Strong inexpensive baseline (`$0.00340/ep`); implement REM 4-phase schema directly (no public repo). |
| **MeMo-LoRA (≤ 1B Transformer)** | **H2 Family 1** (Gradient parametric) | **`go-local-rocm`** | **Yes / Yes** (`0.49B`–`0.60B`, fallback `1.54B`) | **Simultaneous co-residency PASS** with 4B local exec (9.62 GiB) & analytically with 30B Q4 (~18.3 GiB) | **7.45 s** per 64-pair LoRA update on RX 7900 XTX (**20× faster** than Qwen3.5 hybrid); MIT upstream repo; MeMo Table 4–5 supports 1B–1.5B viability. |
| **Sleep consolidation** (`2606.03979v2`) | **H2 Family 1** (Offline replay) | **`deferred-custom-build`** | **Yes / Yes** (`0.49B` proxy) | Same 1.71 GiB VRAM; **13.53 s** per 128-pair replay | No official Google code; build clean-room Sleep-inspired offline mixed-replay consolidation for Item 4 (closed-loop long-horizon study). |
| **`IAAR-Shanghai/Metis-4B`** | **H2 Family 2** (Native dynamic state) | **`go-local-rocm`** | **Borderline (`4.97B` on 4B backbone) / No** | **9.52 GiB VRAM, 16.02 MiB fixed state**; co-resides w/ API exec or (tightly) 4B exec; **sequential swap** w/ 30B Q4 | **Live-verified on RX 7900 XTX** (`commit→recall→reset→restore` pass, 35 ms snapshot). **Requires isolated `transformers==5.4.0` env**; repo code is PolyForm Noncommercial 1.0.0. |
| **Titans / TTT** (`2501.00663v1`, `2407.04620v4`) | H2 Family 2 (Fallback) | **`no-go`** | Architectural only | N/A | No official Titans weights; TTT lacks instruction-following memory weights and pure-PyTorch training is slow. Superseded by `Metis-4B`. |
| **MEM1 compact `<IS>` state** (`2506.15841v2`) | **H2 Family 3** (Compact context) | **`go-hybrid-cloud-train-local-serve`** | Prompted/retrained ≤ 1B only *(released ckpt is 7.6B FP32 = 30.5 GB)* | **1.31 GiB VRAM** on `Qwen3-0.6B` (co-resides w/ any local exec) | Include prompted bounded-`<IS>` compaction locally in Item 2 (labeled non-RL); defer Cloud CUDA veRL PPO training (`$4.38+`, $N^* = 241$–$887$ tasks) until fixed-bank results warrant it. |
| **NetworkIDBD + Continual Backprop** (S14, S36) | **H2 Family 4** (Online continual / plasticity) | **`deferred-custom-build`** | **Yes / Yes** (adapter head on ≤ 1B base) | 2.0× adapter-param memory; **1.06–1.57 ms/step** on ROCm | No official Oak Lab equations/code; implement principled IDBD-family meta-step-size + Dohare CBP on LoRA adapter for Item 4 plasticity/shift tests after calibrating `meta_lr` normalization in Item 2. |
| **Muse Glimmer 1.5 (30B)** | Local Strong Executive | **`go-hybrid-cloud-train-local-serve`** | Not a memory model (30B) | Q4_K GGUF (15.69 GB, ~16.7 GiB VRAM) co-resides w/ ≤ 1B BF16 memory (~18.3 GiB); BF16 needs 96 GB Cloud CUDA | Mainline `llama.cpp` supports it; local build blocked only by missing `/opt/rocm` CMake devel files (install prebuilt ROCm/Vulkan `llama-server` binary or devel pkg). |
| **NVIDIA Nemotron Dory2.0 (4B)** | Variable-Compute H1 Executive | **`go-cloud-cuda`** *(local ROCm deferred)* | 4.12B (executive) | Deferred on local ROCm until `llama.cpp#32766` + HIP rectangular GDN lands | Runnable on Cloud CUDA today via `shan18/llama.cpp@nemotron-academia`; uniquely clean H1 compute dial ($k=1\to4$). |

---

## 2. Single-GPU Co-Residency vs. Sequential Swap Guidance (24 GiB RX 7900 XTX / 15.5 GiB WSL2 RAM)

1. **Simultaneous co-residency (zero swap latency) works locally for:**
   - **Local 4B weak executive + any ≤ 1B–1.5B memory model** (`DR-Tulu2-4B` or `Qwen3-4B` + `Qwen2.5-Coder-0.5B` / `Qwen3-0.6B` / `Qwen3.5-0.8B` → **9.6–10.3 GiB peak VRAM**, **5.9 GiB host RAM**, >12 GiB VRAM headroom).
   - **Strong API executive + any local memory model** (including `Metis-4B` at 9.52 GiB VRAM or `MeMo-LoRA` 0.5B–1.5B at 1.7–4.0 GiB VRAM).
   - **Muse Glimmer 1.5 (30B) Q4_K GGUF + ≤ 1B BF16 memory model** (~16.7 + ~1.6 = **~18.3 GiB VRAM**, once prebuilt `llama-server` is installed and mmap RSS verified).
2. **Sequential swap (or Cloud CUDA 48 GB L40S) is required for:**
   - **Muse Glimmer 1.5 (30B) Q4_K + `Metis-4B`** (~16.7 + 9.5 = ~26.2 GiB > 24 GiB VRAM).
   - **Large multi-epoch RL / mid-training sweeps** (MEM1 veRL PPO, sub-1B Metis mid-training, or Muse Glimmer BF16).
