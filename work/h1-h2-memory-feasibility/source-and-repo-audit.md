# Primary-Source and Upstream Repository Audit (H1 + H2)

**Audit date:** 2026-12-23  
**Archive provenance:** [`references/papers/h1-h2-memory/manifest.json`](../../references/papers/h1-h2-memory/manifest.json) (15 newly archived primary PDFs + 5 cross-referenced parent PDFs/HTML + 14 tracked upstream snapshots)  
**Machine-readable record:** [`data/mechanism-audit.json`](data/mechanism-audit.json)

All four H2 adaptive-memory families are audited strictly as **separate update locations** (per Claim Audit C04 and `docs/lit-survey-and-experimental-review.md` §4.1), incorporating the operator's memory-model size constraint: **≤ 4B parameters hard ceiling, ideally ≤ 1B parameters if viable**.

---

## 1. Summary Matrix of the Four H2 Adaptive-Memory Families

| Family | Representative Mechanism | Official Repo / Commit | License | Public Weights | Fits ≤ 4B / ≤ 1B? | ROCm `gfx1100` Readiness |
| --- | --- | --- | --- | --- | --- | --- |
| **1. Gradient Parametric** | **MeMo** (`2605.15156v2`, S04) | `arunv3rma/MeMo` (`a679d322`) | MIT | Yes (`Glow-AI` HF: 1B, 1.2B, 1.5B, 14B) | **Yes / Yes** (paper §5.4 validates 1.0B–1.5B) | **High** (PyTorch + PEFT LoRA) |
| **1. Gradient Parametric** | **Sleep Framework** (`2606.03979v2`) | None (no official Google repo) | Paper CC BY 4.0 | No | **Yes / Yes** (custom adaptation) | **Medium** (LoRA/replay proxy on ROCm; full MoE+RL custom) |
| **2. Native Dynamic State** | **Metis** (`2607.26760v2`, S52) | `MemTensor/Metis` (`22f7aabc`) | Weights: Apache-2.0; Code: **PolyForm Noncommercial 1.0.0** | Yes (`IAAR-Shanghai/Metis-4B`, 9B, 27B) | **Borderline** (`Metis-4B` = 4.97B total on 4B backbone) / **No** (no ≤1B checkpoint yet) | **Promising** (memory blocks are pure PyTorch `torch.matmul`; verify Qwen3.5 fallback in Step 4) |
| **2. Native Dynamic State** | **Titans / TTT** (`2501.00663v1`, `2407.04620v4`) | `ttt-lm-pytorch` (`cd831db1`); no official Google Titans repo | MIT | No instruction/memory weights | **Yes / Yes** (architectural only) | **Low** (pure PyTorch slow; custom CUDA kernels) |
| **3. Compact Context State** | **MEM1** (`2506.15841v2`, S05) | `MIT-MI/MEM1` (`7571dcca`) | MIT | Yes (`Mem-Lab/Qwen2.5-7B-RL-RAG-Q2-EM-Release`, 7.6B FP32 = 30.5 GB) | **No (released ckpt is 7.6B)**; prompted/retrained ≤4B only | **Inference only** (upstream veRL PPO + `flash-attn` requires Cloud CUDA) |
| **4. Online Continual / Plasticity** | **NetworkIDBD + Continual Backprop** (S14, S36, S37, S58) | NetworkIDBD: none; Dohare: `shibhansh/loss-of-plasticity` (`3138c555`) | MIT (Dohare) | N/A (optimizer/update rule) | **Yes / Yes** (applies to any ≤1B–4B adapter) | **High** (100% pure PyTorch elementwise ops) |

---

## 2. Detailed Technical Findings per Family

### Family 1 — Gradient-Updated Auxiliary Parametric Memory (`MeMo` + `Sleep`)
- **MeMo (`arXiv:2605.15156v2`, `arunv3rma/MeMo`):**
  - Splits knowledge into a dedicated Memory model trained via answer-token SFT/LoRA on a 5-step synthesized reflection-QA corpus (direct/indirect extraction, consolidation, self-containment verification, entity surfacing, cross-document synthesis) queried by a frozen Executive via a 3-stage protocol (Grounding → Entity ID → Answer Synthesis).
  - **Direct evidence for ≤ 1B–1.5B viability:** Paper §5.3–§5.4 (Tables 4–5) evaluates **Gemma3-1B-IT (1.0B)**, **LFM2.5-1.2B-Instruct (1.2B)**, and **Qwen2.5-1.5B-Instruct (1.5B)** against Qwen2.5-14B-Instruct. Paired with Gemini-3-Flash Executive, 1.0B–1.5B memory models achieve **56.2–59.7%** on MuSiQue (vs. 60.2% at 14B) and **46.4–48.8%** on NarrativeQA (more than 2× HippoRAG2's 23.2%). Public LoRA and full-SFT checkpoints exist on Hugging Face (`Glow-AI/memo-memory-as-a-model`).
  - **Cost & continual-update caveats:** Full 5-step synthesis + full SFT on NarrativeQA (~640k QA pairs) cost ~72 8×H100 GPU-hours; TIES model merging cuts multi-corpus scaling from $\Theta(K^2)$ to $\Theta(K)$ but drops NarrativeQA accuracy by 11.0–19.1 percentage points vs. full retraining (Table 6). For our isolated H1+H2 study, **bounded reflection synthesis + LoRA on a ≤ 1B (and 4B comparison) memory model** is both locally fast and directly testable against non-parametric baselines.
- **Sleep Framework (`arXiv:2606.03979v2`, Behrouz et al., Google Research):**
  - Formalizes Wake (short-term active memory) vs. Sleep: (1) **Memory Consolidation / Knowledge Seeding** transferring short-term memory into expanded low-rank/MoE blocks via Generalized Knowledge Distillation (on-policy distillation + RL imitation learning) followed by resetting short-term memory, and (2) **Dreaming** via random expert selection + gradient-filtered synthetic rehearsal.
  - **Source identity warning:** `github.com/sangyun884/llm-sleep` is a *different* paper (`arXiv:2605.26099`, *"Do Language Models Need Sleep?"*), not Behrouz et al. (`2606.03979v2`). No official Google Research code or weights exist; Step 4 therefore benchmarks an explicit offline replay-consolidation LoRA sizing proxy (`sleep_consolidation_proxy`).

### Family 2 — Native Dynamic Memory State with Frozen Learned Weights (`Metis` + `Titans`/`TTT`)
- **Metis (`arXiv:2607.26760v2`, `MemTensor/Metis`):**
  - Attaches `MetisBlock` modules (Hyper Memory Block + Local Memory Block with Gated Delta Network state matrix `_state` and `_key_state`) to the full-attention layers of a hybrid backbone (`Qwen3.5`). At inference time, **all learned weights remain frozen** while forward passes with `commit_memory=True` transform the native memory matrix; `model.reset()` clears session state.
  - **Key audit discoveries:**
    1. **Official weights exist and are Apache-2.0:** `IAAR-Shanghai/Metis-4B` (9.93 GB BF16, 4.97B total params = Qwen3.5-4B text backbone with `0` vision tensors + 80 Metis block tensors). Note however that the **repository source code** uses **PolyForm Noncommercial 1.0.0** (acceptable for non-commercial research, must be flagged in Item 2/5).
    2. **Pure-PyTorch Metis memory blocks:** Inspecting `metis_local_memory.py`, `metis_hyper_memory.py`, and `Qwen3_5_wrapper.py` reveals zero hard imports of `flash_attn` or `causal_conv1d` inside Metis's own memory code (they rely on `torch.matmul` and `transformers`' attention registry). Although upstream `environment.yml` lists CUDA 11.8 + `flash-attn==2.7.3` + `causal-conv1d==1.6.0` + `flash-linear-attention==0.2.2`, local ROCm inference via `transformers` pure-PyTorch fallback is worth probing directly in Step 4!
    3. **Size constraint fit:** At **4.97B** total params, `Metis-4B` sits just above the strict 4.0B cap (due to ~0.76B Metis blocks on top of a ~4.2B Qwen3.5 text backbone) and above the ≤ 1B ideal. Because `MemTensor/Metis` includes `Qwen3_5_wrapper.py` and `Qwen3_wrapper.py`, a sub-1B Metis (`Qwen3.5-0.8B` or `Qwen3-0.6B`) is architecturally feasible in principle, though mid-training it would require synthetic memory-operation datasets + multi-GPU Cloud CUDA compute (upstream 4B recipe uses 4 GPUs, batch size 32, 3 epochs).
- **Titans (`2501.00663v1`) & TTT (`2407.04620v4`):**
  - Neither provides pretrained instruction-following cross-task agent memory models; `ttt-lm-pytorch` explicitly warns against training due to pure-PyTorch speed, while `ttt-lm-kernels` is CUDA-only. **Metis-4B** is strictly superior as the actionable Family 2 representative.

### Family 3 — Learned Compact Reasoning/Context State (`MEM1`)
- **MEM1 (`arXiv:2506.15841v2`, `MIT-MI/MEM1`, MIT):**
  - Trains an agent via PPO (`veRL` + `vLLM` + `flash-attn`) to output a bounded shared internal state `<IS>` each turn and prune prior turns.
  - **Key audit discoveries:** The sole released HF checkpoint (`Mem-Lab/Qwen2.5-7B-RL-RAG-Q2-EM-Release`) is **7.6B parameters stored in FP32 (30.48 GB)** — violating the ≤ 4B memory-model cap, oversized for local 24 GiB VRAM without dtype casting, and trained specifically for multi-hop search QA. Per Claim Audit C04, MEM1 is intra-episode context consolidation rather than a drop-in cross-task memory oracle; testing a ≤ 1B–4B MEM1 arm cleanly requires either (a) labeling prompted bounded-`<IS>` compaction honestly as a non-RL compact-state comparator, or (b) RL-training a ≤ 1B–4B compact-state updater on Cloud CUDA.

### Family 4 — Online Continual Learning & Plasticity (`NetworkIDBD` + `Dohare` / `Nikishin` / `Fedus`)
- **NetworkIDBD (Oak Lab, S14):** Public exposition demonstrates selective credit assignment on linear noisy streams and 10k-unit ReLU NoisyMNIST at batch-size-1 without replay, but **no official Oak Lab repository or closed-form equations are published**. Standard IDBD-family meta-step-size updates ($\alpha_{i,t} = \exp(\beta_{i,t})$ with per-parameter sensitivity trace $h_{i,t}$) are straightforward to implement in pure PyTorch on a lightweight adapter/head (2×–3× optimizer-state overhead on trainable adapter parameters only — negligible for LoRA on a ≤ 1B–4B model) and pair naturally with **Dohare et al. (`shibhansh/loss-of-plasticity`, MIT)** continual backpropagation (low-utility unit reinitialization) and shrink-and-perturb controls.
- **Replay & Primacy Controls:** Fedus et al. (`fedus20a`, ICML 2020) establishes separating **replay capacity** from **replay ratio** (updates per collected experience); Nikishin et al. (`2205.07802v1`) motivates tracking early-experience lock-in and periodic partial resets preserving replay.

### Mandatory Non-Parametric & H1 Comparators
- **REM (`2610.27377v1`, S32):** No public repository URL in the paper; its 4-phase structured document schema (localization, understanding, repair, verification) + struggle-gated injection + single-exposure eviction is completely specified in §§3.2–3.3 and straightforward to implement cleanly in Item 2.
- **Negative-transfer & benchmark references:** Hu et al. (`2604.27003v1`, S33), Xiong et al. (`2505.16067v2`, S34), Tang et al. (`2610.07311v1`, S35), ExpeL (`2308.10144v3`, S38), ACE (`2510.04618v3`, S39), Large Language Monkeys (`2407.21787v3`, S43), and SWE-ContextBench (`2602.08316v3`, `jiayuanz3/SWEContextBench`, S63 — 1,007 base + 362 related tasks across 53 repos, pre-built Docker images, relevant to Tier-2 transfer scoping).
