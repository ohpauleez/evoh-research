# Candidate Memory Models and Executive Recipient Pairs

**Date:** 2026-12-23  
**Inputs:** [`data/environment.json`](data/environment.json), [`data/mechanism-audit.json`](data/mechanism-audit.json), [`references/papers/dr-tulu2-2026-12-01/model-metadata.json`](../../references/papers/dr-tulu2-2026-12-01/model-metadata.json)  
**Machine-readable record:** [`data/candidate-models.json`](data/candidate-models.json)

Per operator guidance, **memory models are capped at ≤ 4B parameters**, with **≤ 1B parameters as the ideal target** if technical and capacity assessments show viability. This constraint directly unlocks **single-GPU co-residency** on the workstation's 24 GiB RX 7900 XTX (`gfx1100`) and fast local LoRA/replay/NetworkIDBD iteration within the ~15.5 GiB WSL2 host-RAM envelope.

---

## 1. Candidate Memory Models (≤ 4B Ceiling, ≤ 1B Ideal)

| Candidate (HF Repo) | Params | Disk (BF16) | Loader / Arch | License & Gating | Est. VRAM (Infer / LoRA) | Co-Reside w/ 30B Q4? | Role & Assessment |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **`Qwen/Qwen2.5-Coder-0.5B-Instruct`** | **0.49B** | 0.99 GB | `AutoModelForCausalLM` (`Qwen2`) | Apache-2.0, ungated | ~1.5 / ~3.5 GB | **Yes** | **Top ≤ 1B coding memory base.** Ultra-fast local ROCm LoRA, Sleep-proxy, and NetworkIDBD target; zero host-RAM risk. |
| **`Qwen/Qwen3-0.6B`** | **0.75B** | 1.51 GB | `AutoModelForCausalLM` (`Qwen3`) | Apache-2.0, ungated | ~2.0 / ~4.2 GB | **Yes** | **Top ≤ 1B general/reasoning memory base.** Also compatible with Metis `Qwen3_wrapper.py` for potential sub-1B native-state mid-training. |
| **`Qwen/Qwen3.5-0.8B`** | **0.87B** | 1.76 GB | `AutoModelForMultimodalLM` (`qwen3_5`) | Apache-2.0, ungated | ~2.3 / ~4.8 GB | **Yes** | **Best ≤ 1B architectural twin to Metis-4B & DR-Tulu2-4B** (262K context, hybrid linear+full attention). Verify `qwen3_5` ROCm speed in Step 4. |
| `google/gemma-3-1b-it` | 1.00B | 2.00 GB | `AutoModelForCausalLM` (`Gemma3`) | Gemma, **manual gate** | ~2.5 / ~5.0 GB | **Yes** | Directly validated in MeMo Table 5 (48.8% NarrativeQA), but gated on HF (requires token + license click). |
| `LiquidAI/LFM2.5-1.2B-Instruct` | 1.17B | 2.34 GB | `AutoModelForCausalLM` (`Lfm2`) | LFM Open 1.0, ungated | ~2.8 / ~5.5 GB | **Yes** | Directly validated in MeMo Table 5; slightly above 1.0B ideal. |
| **`Qwen/Qwen2.5-Coder-1.5B-Instruct`** | **1.54B** | 3.09 GB | `AutoModelForCausalLM` (`Qwen2`) | Apache-2.0, ungated | ~3.8 / ~7.0 GB | **Yes** | **Primary capacity fallback** if ≤ 1B memory models hit capacity saturation on Tier-1 fact/procedure streams; mirrors MeMo Table 4–5 scale. |
| `Qwen/Qwen3-4B` | 4.02B | 8.06 GB | `AutoModelForCausalLM` (`Qwen3`) | Apache-2.0, ungated | ~9.2 / ~14.5 GB | No | Upper-bound 4B memory ceiling and strong local weak-executive candidate (co-resides with any ≤ 1.5B memory model). |
| **`IAAR-Shanghai/Metis-4B`** | **4.97B** *(4B text backbone + Metis blocks)* | 9.93 GB | `AutoModelForCausalLM` (`trust_remote_code=True`) | Weights Apache-2.0; code **PolyForm Noncommercial 1.0.0** | ~11.5 GB (infer only; frozen weights) | No | **Only public pretrained Family 2 (native dynamic state) model near 4B.** Vision tower stripped (`0` visual tensors). Fits solo or w/ 4B executive in 24 GiB VRAM; slightly exceeds strict 4.0B count due to 80 Metis block tensors. |

*Note on MeMo paper scaling evidence:* `references/papers/memo-2605.15156v2.txt` Tables 4–5 show that 1.0B–1.5B memory models retain **90–99%** of a 14B memory model's MuSiQue accuracy and **88–91%** of its NarrativeQA accuracy when queried by a strong Executive, making the operator's **≤ 1B ideal / ≤ 4B cap** empirically well-motivated.

---

## 2. Executive Recipient Candidates (Weak vs. Strong Stratification)

To test REM (S32) recipient-capability dependence — where memory can help weaker models and harm stronger ones — Tier 1 should pair at least one **weak/compact local executive** with one **strong executive**:

1. **Muse Glimmer 1.5 (30B) — Local Strong Executive (`meta-models/Muse-Glimmer-1.5-30B-GGUF`, Apache-2.0, released 2026-12-18):**
   - **Architecture:** Dense 29.6B (including 1.8B ViT-G/14 vision encoder), 52 layers (39 sliding-window-2048 + 13 global NoPE gated GQA, 32 Q / 2 KV heads → ultra-low **52 KiB/token** BF16 KV cache), 1M+ context.
   - **Memory fit:** BF16 (59.58 GB) requires an 80–96 GB cloud GPU (e.g., RTX PRO 6000 MAX-Q), **but** the official text-only INT4 Q4_K GGUF (`Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf`) is **15.69 GB** (omitting `mmproj` 1.66 GB for text-only coding). Mainline `ggml-org/llama.cpp` already includes `src/models/muse-glimmer.cpp`. Community 24 GB L4 benchmarks show **~16.9–17.4 GiB VRAM** at 32K–64K context (`q8_0`/`q4_0` KV) with optional DFlash-2 (1.88 GB) speculative decoding.
   - **Co-residency unlock:** Without DFlash-2, `Muse Glimmer 1.5 (30B)` Q4_K (~16.5–17.0 GB) + a **≤ 1B BF16 memory model** (~1.5–2.3 GB) totals **~18.5–19.5 GiB VRAM**, fitting simultaneously on the local 24 GiB RX 7900 XTX (subject to verifying WSL2 mmap host-RAM behavior in Step 4). Too large (30B) to serve as the ≤ 4B memory model.

2. **Ai2 DR-Tulu-2 (4B) — Local Specialist / Weak Executive Comparator (`allenai/DR-Tulu2-4B`, Apache-2.0):**
   - **Verified metadata (`model-metadata.json`):** 4.54B BF16 params, **9.10 GB on disk**, base `Qwen/Qwen3.5-4B`, architecture `Qwen3_5ForConditionalGeneration` (**must** load via `AutoModelForMultimodalLM` + `AutoProcessor`, not `AutoModelForCausalLM`).
   - **Assessment:** Fits comfortably inside 24 GiB VRAM (~10.5 GB BF16) and can co-reside with any ≤ 1B–2B memory model. However, because it is RL post-trained specifically for deep-research web/science/finance search, it is better positioned as a local research-specialist comparator and Qwen3.5-4B ROCm benchmark anchor, while `Qwen/Qwen3-4B` or `Qwen/Qwen2.5-Coder-3B/7B-Instruct` provides a cleaner general-coding weak executive.

3. **NVIDIA Nemotron Dory2.0 (4B) — Future Local / Cloud CUDA Variable-Compute Executive (`nvidia/NVIDIA-Nemotron-Labs-Dory2.0-4B-BF16` & `-GGUF`, OpenMDW 1.1, released 2026-12-22):**
   - **Architecture:** 4.12B dense looped hybrid Gated DeltaProduct (GDP) + attention (14 input + 24 shared middle layers looped $k \in \{1, 2, 3, 4\}$ times per request + 14 output), 256K context, **8.25 GB BF16 GGUF** (~3.5 GB NVFP4).
   - **Verified `llama.cpp` blocker (as of 2026-12-23):** Mainline `llama.cpp` support is still an open draft PR (`ggml-org/llama.cpp#32766`, pending rectangular GDN PR `#32765`). Crucially, commit `a3bf0b8` in `#32766` restricts rectangular GDN to **CPU, CUDA, and Metal** — **no ROCm/HIP backend yet**. It is runnable today on **Cloud CUDA** via NVIDIA's pinned branch (`shan18/llama.cpp@nemotron-academia`, commit `c7a20095`) or vLLM PR `#69214`.
   - **H1 research note:** Once mainline `llama.cpp` + HIP support lands (or on Cloud CUDA), Dory2.0's per-request loop dial ($k = 1 \to 4$) makes it an unusually clean **H1 immediate-inference compute scaling control** on fixed weights.

4. **Direct Pay-Per-Token Frontier API Executive (e.g., Anthropic Claude Sonnet 4.5 / OpenAI GPT-5 / GPT-4.1):**
   - Provides a ceiling strong-executive stratum with reproducible standalone per-token cost accounting (distinct from OpenCode-coupled GitHub Copilot manual quota monitoring per `project.md`).

---

## 3. Recommended Candidate Shortlist for Step 4 Benchmarking

- **≤ 1B ideal memory bases (local ROCm primary):** `Qwen/Qwen2.5-Coder-0.5B-Instruct` (0.49B, 0.99 GB) and `Qwen/Qwen3-0.6B` (0.75B, 1.51 GB), plus `Qwen/Qwen3.5-0.8B` (0.87B, 1.76 GB) to test the `qwen3_5` hybrid architecture at sub-1B scale.
- **1.5B–4B memory / weak-executive anchors (local ROCm):** `Qwen/Qwen2.5-Coder-1.5B-Instruct` (1.54B), `allenai/DR-Tulu2-4B` (4.54B, verified multimodal loader + co-residency/swap test), and `IAAR-Shanghai/Metis-4B` (4.97B, Family 2 native-state probe).
- **30B local strong executive probe:** `meta-models/Muse-Glimmer-1.5-30B-GGUF` (`Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf`, 15.69 GB) via time-capped `llama.cpp` ROCm build (strictly respecting the 15-min build cap, 22 GiB download cap, and 100 GB total storage cap).
- **Deferred pending upstream `llama.cpp` + HIP merge:** `nvidia/NVIDIA-Nemotron-Labs-Dory2.0-4B`.
