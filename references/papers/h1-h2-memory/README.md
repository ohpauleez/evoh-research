# H1 + H2 Primary-Source Archive

Version-pinned primary papers, upstream repository snapshots, and model configuration snapshots collected on **2026-12-23** for the isolated H1 + H2 feasibility study ([`work/h1-h2-memory-feasibility/`](../../../work/h1-h2-memory-feasibility/README.md)).

## Storage & Git Policy

- **`papers/`** (gitignored via `.gitignore`: `papers/*.pdf`, `papers/*.txt`) holds downloaded PDFs and `pdftotext -layout` extracts; exact URLs, access timestamps, byte counts, and SHA-256 hashes are recorded in [`manifest.json`](manifest.json).
- **`snapshots/`** (tracked in git) holds small upstream README, dependency, config, and announcement snapshots with SHA-256 hashes in [`manifest.json`](manifest.json).
- Existing parent archives (`MeMo` S04, `MEM1` S05, `MemRL` S06, `Mem-alpha` S07, and `NetworkIDBD` S14) are cross-referenced rather than duplicated; `scripts/fetch_papers.py --text --only memo mem1 memrl mem-alpha` restored S04–S07 locally (noting `mem1-2506.15841v2.pdf` has re-rendered upstream PDF bytes with identical extracted text).

## Archived Papers (15 primary PDFs)

| Local ID | Source ID | Version-pinned URL | Notes |
| --- | --- | --- | --- |
| `metis-2607.26760v2` | S52 | `https://arxiv.org/pdf/2607.26760v2` | Native dynamic memory state with frozen weights (`Qwen3.5` hybrid backbone). |
| `titans-2501.00663v1` | S57 | `https://arxiv.org/pdf/2501.00663v1` | Neural long-term memory at test time (no official Google repo). |
| `ttt-2407.04620v4` | S56 | `https://arxiv.org/pdf/2407.04620v4` | Test-time training RNNs (`test-time-training/ttt-lm-pytorch`). |
| `sleep-2606.03979v2` | H1/H2-Sleep | `https://arxiv.org/pdf/2606.03979v2` | Google Research Sleep framework: Memory Consolidation (Knowledge Seeding) + Dreaming (MoE/low-rank expansion; no official public repo). |
| `rem-2610.27377v1` | S32 | `https://arxiv.org/pdf/2610.27377v1` | Phase-structured coding experience documents & lifecycle gating (no public repo URL in paper). |
| `cl-moves-to-memory-2604.27003v1` | S33 | `https://arxiv.org/pdf/2604.27003v1` | Negative transfer, forgetting, and retrieval dilution in external memory. |
| `xiong-memory-mgmt-2505.16067v2` | S34 | `https://arxiv.org/pdf/2505.16067v2` | Experience-following and error propagation in agent memory. |
| `tang-memtrim-2610.07311v1` | S35 | `https://arxiv.org/pdf/2610.07311v1` | Inference-time memory overreliance under partial query–memory overlap. |
| `nikishin-primacy-2205.07802v1` | S37 | `https://arxiv.org/pdf/2205.07802v1` | Primacy bias and resets in deep RL. |
| `expel-2308.10144v3` | S38 | `https://arxiv.org/pdf/2308.10144v3` | Non-parametric experiential learning (single-attempt future-task reuse). |
| `ace-2510.04618v3` | S39 | `https://arxiv.org/pdf/2510.04618v3` | Agentic Context Engineering incremental playbook updates (ICLR 2026). |
| `llm-monkeys-2407.21787v3` | S43 | `https://arxiv.org/pdf/2407.21787v3` | Equal-compute repeated sampling baseline (H1 control). |
| `swe-context-bench-2602.08316v3` | S63 | `https://arxiv.org/pdf/2602.08316v3` | Related coding task benchmark (`jiayuanz3/SWEContextBench`). |
| `fedus-replay-pmlr-v119` | S58 | `https://proceedings.mlr.press/v119/fedus20a/fedus20a.pdf` | ICML 2020 proceedings PDF (also title/author verified at `arXiv:2007.06700v1`). |
| `dohare-plasticity-nature-2024` | S36 | `https://www.nature.com/articles/s41586-024-07711-7.pdf` | Nature open-access PDF (`shibhansh/loss-of-plasticity`, MIT). |

## Tracked Upstream Snapshots (`snapshots/`)

See [`manifest.json`](manifest.json) for exact URLs and SHA-256 digests of the 14 tracked README, dependency, config, and blog snapshots (`MeMo`, `Metis`, `MEM1`, `ttt-lm-pytorch`, `loss-of-plasticity`, `SWEContextBench`, `Sleep` blog, `Metis-4B` config, `Dory2.0-4B` config, and `Muse-Glimmer-1.5-30B-GGUF` README).
