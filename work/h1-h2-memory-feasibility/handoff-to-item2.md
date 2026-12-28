# Handoff to Item 2 (`h1-h2-protocol-and-tier1-suite`)

**From:** [`h1-h2-memory-feasibility`](README.md) (2026-12-23)  
**To:** [`h1-h2-protocol-and-tier1-suite`](../h1-h2-protocol-and-tier1-suite/README.md) *(remains `status: pending-plan` until operator kicks off `plan-work`)*  
**Scope reminder:** Completely isolated from `evoh-a` and `evoh-b`; feasibility evidence only (no H1/H2 learning-efficacy claims made here).

---

## 1. Recommended Experimental Arms for Item 2 Pre-Registration

### Tier-1 Fixed-Bank Attribution (Item 3 — 6 Core Arms + Diagnostics)
1. **`no_memory`** — Frozen executive, zero cross-task memory.
2. **`h1_equal_compute`** — Frozen executive, equal-compute repeated sampling / verify-and-revise with adaptation paused (S43).
3. **`episodic_rag`** — BM25 + dense retrieval over raw/normalized past episodes.
4. **`structured_procedural_docs`** — REM-style 4-phase documents (localize/understand/fix/verify; S32) + ExpeL/ACE incremental curation comparator (S38/S39).
5. **`memo_lora_sub1b` (H2 Family 1)** — **`Qwen/Qwen2.5-Coder-0.5B-Instruct` (0.49B)** (primary ≤ 1B ideal) with answer-token-masked LoRA `r=16` on local ROCm (measured 7.45 s / 64 pairs, 1.71 GiB VRAM), plus **`Qwen/Qwen2.5-Coder-1.5B-Instruct` (1.54B)** as an optional capacity-scaling sensitivity arm if 0.49B saturates.
6. **`metis_4b_native_state` (H2 Family 2)** — **`IAAR-Shanghai/Metis-4B`** (4.97B total, Apache-2.0 weights, PolyForm Noncommercial code) run in an isolated **`transformers==5.4.0`** sidecar subprocess on local ROCm (`9.52 GiB` peak VRAM, `16.02 MiB` fixed state, `commit_memory=False` enforced during `eval_frozen`).
- *Additional lightweight arm:* **`mem1_prompted_compact_is`** on **`Qwen/Qwen3-0.6B`** (labeled honestly as non-RL compact-state comparator; defer Cloud CUDA veRL PPO RL training unless needed).
- *Mandatory DEV diagnostics:* Shuffled-experience control + DEV-only oracle retrieval (separating retrieval error from harmful reuse of relevant experience per S32–S35).

### Tier-1 Closed-Loop Long-Horizon Extensions (Item 4)
Add **Sleep-inspired offline mixed-replay consolidation** (128+ old/new pairs on 0.5B LoRA; measured 13.53 s locally) and **NetworkIDBD + Dohare Continual Backprop** on a LoRA adapter head (after Item 2 calibrates gradient-scale normalization for `meta_lr`) specifically to test retention vs. dilution, mid-stream fact correction, replay capacity vs. replay ratio (S58), and late-stream fresh-learning plasticity (S36/S37).

---

## 2. Recommended Weak / Strong Executive Pair & Operating Mode

- **Weak local executive (co-resident locally on 24 GiB RX 7900 XTX):** **`Qwen/Qwen3-4B`** (4.02B, Apache-2.0, standard Transformer — avoids Qwen3.5's ROCm pure-PyTorch linear-attention slowdown) and/or **`allenai/DR-Tulu2-4B`** (4.54B, verified co-resident with 0.5B/0.85B memory at 9.6–10.3 GiB VRAM).
- **Strong executive stratum (for REM S32 recipient-capability stratification):**
  - *Primary standalone reproducible API:* **`claude-sonnet-5-5`** or **`gpt-6.2-sol`** (`$2/$10` per MTok, `$0.10` cache read);
  - *Local strong executive option (once prebuilt ROCm/Vulkan `llama-server` is installed):* **`meta-models/Muse-Glimmer-1.5-30B-GGUF`** (`INT4-Q4_K`, 15.69 GB, ~16.7 GiB VRAM — co-resides locally with ≤ 1B BF16 memory in ~18.3 GiB VRAM; sequential swap if paired with `Metis-4B`).
  - *Future H1 variable-compute executive:* **`nvidia/NVIDIA-Nemotron-Labs-Dory2.0-4B`** (wait for `ggml-org/llama.cpp#32766` + HIP rectangular GDN merge, or burst to Cloud CUDA).

---

## 3. Feasible Tier-1 Scale, Budget & Open Risks

- **Feasible Tier-1 stream horizon:** **80–120 tasks** (e.g., 5–6 task families × 16–20 episodes with counterbalanced order, 2 mid-stream authoritative API/fact shifts, 2 similar-surface/different-procedure negative-transfer traps, and 1 late-stream brand-new API plasticity probe).
- **Projected full 6-arm 100-task budget:** **~$38.50 direct API spend** (< 40% of the `$100/day` provider cap) + **~3.5 local RX 7900 XTX GPU-hours** (`$0` rented GPU spend; optional Vast.ai L40S burst at `$0.73/hr` stays well within `$30/day`).
- **Key engineering risks to lock down in Item 2:**
  1. **Sidecar isolation for `Metis-4B`:** Pin `transformers==5.4.0` strictly inside Metis's subprocess; do not share the `transformers 5.27+` venv.
  2. **Storage discipline:** Maintain the **< 100 GB hard storage cap** under `tooling/`; never point `HF_HOME`, `PIP_CACHE_DIR`, or `TMPDIR` at `/tmp` (7.8 GiB RAM-backed `tmpfs`).
  3. **Avoid Qwen3.5 hybrid backbones for local ROCm LoRA training:** Use standard Transformer ≤ 1B bases (`Qwen2.5-Coder-0.5B-Instruct`, `Qwen3-0.6B`, `Qwen2.5-Coder-1.5B-Instruct`) for ~20× faster ROCm LoRA throughput unless `causal-conv1d`/`fla` or Cloud CUDA is used.
  4. **Calibrate NetworkIDBD `meta_lr`:** Normalize gradient scale before testing NetworkIDBD on LoRA parameters so adaptive step sizes meaningfully separate signal from distractor features.
  5. **License boundary:** Flag `MemTensor/Metis` PolyForm Noncommercial 1.0.0 repo code explicitly as research-only (do not bundle into any commercial Apache-2.0 release).
