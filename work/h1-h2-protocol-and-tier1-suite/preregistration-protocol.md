# Pre-Registered H1 + H2 Experimental Protocol (Tier-1 Items 3 & 4)

**Work item:** [`h1-h2-protocol-and-tier1-suite`](README.md) (Item 2b)  
**Target unqueued studies:** **Item 3** (Fixed-Bank Attribution) & **Item 4** (Closed-Loop Long-Horizon Accumulation)  
**Date:** 2026-12-28  
**Runtime standard:** `transformers==5.27.1`, `torch 2.15.0+rocm10.2.0` (`AMD Radeon RX 7900 XTX`, 24 GiB VRAM), `opencode v2.4.5`, `@opencode/plugin@2.4.5`, realistic `network_mode: "online_logged"`.  
**Scope & isolation:** Strictly isolated from `evoh-a` and `evoh-b`. Machine-readable companion & SHA-256 pre-registration lock live in [`data/protocol-spec.json`](data/protocol-spec.json).

---

## 1. Hypotheses, Operational Estimands & Executive Strata

- **H1 (Experience-Driven Compute vs. Immediate Inference):** At a matched total-compute budget $C_{\text{total,arm}}(N)$, computation invested in experience consolidation and adaptation improves future task solve rate under strictly frozen evaluation (`set_mode("eval_frozen")`) more than spending that compute solely on immediate inference (`h1_2x_immediate_inference`, `h1_budget_matched_inference`), while preserving late-stream fresh-learning plasticity (`F6: fluxcache`).
- **H2 (Small Adaptive Models as Agent Memory):** Small adaptive memory models ($\le 4\text{B}$) separated strictly by update location — gradient parametric (`memo_lora_0.5b`, `sleep_replay_0.5b`), native dynamic state (`metis_4b`), compact RL-trained context state (`mem1_4b`), and online continual plasticity gating (`networkidbd_gating`) — are evaluated head-to-head against mandatory non-parametric baselines (`no_memory`, `episodic_rag`, `structured_procedural_docs`, `shuffled_experience`, DEV-only `oracle_dev_only`).

### Three Active Executive Capability Strata
| Stratum | Model Reference | Transport | Live Catalog Shadow Rates (`in / out / cache_read` per MTok) |
|---|---|---|---|
| **Strong Paid** | `github-copilot/gpt-6.1-sol#medium` | `opencode_v2_plugin` (`opencode run --standalone`) | `$2.00 / $10.00 / $0.10` |
| **Mid/Fast Paid** | `github-copilot/gpt-6-luna#medium` | `opencode_v2_plugin` (`opencode run --standalone`) | `$0.10 / $0.50 / $0.01` |
| **Weak Local Open** | `local/Qwen/Qwen3-4B` (`enable_thinking=False`, BF16) | `local_rocm_worker` + `GPUCoordinator` | `$0.00` API (tracked in `local_gpu_s` + sensitivity grid) |

*Transport non-pooling rule:* `headless_cli_fallback` is unit/mock-qualified only in Item 2b; if ever invoked due to provider/CLI disruption, runs are tagged `transport="headless_cli_fallback"` and NEVER silently pooled with `opencode_v2_plugin`.

---

## 2. Separated Experimental Arm Matrices (Grounded in Item 2a Verdicts)

| Arm ID | Category / H2 Family | Included in Item 3 (10 Arms) | Included in Item 4 (11 Arms) | Provenance & Item 2a Readiness Basis |
|---|---|---|---|---|
| `no_memory` | Mandatory baseline | Yes | Yes | Always abstains; zero cross-task state. |
| `h1_2x_immediate_inference` | H1 fixed baseline | Yes | Yes | 2 independent seeded frozen attempts on fresh workspaces; selected strictly via immutable visible starter tests. |
| `h1_budget_matched_inference` | H1 budget-matched control | Yes | Yes | Single pinned arm calibrated per stratum to the highest-cost active adaptive arm's DEV-measured $C_{\text{total,arm}}(N)$ ($K \in \{1..4\}$ seeded attempts + visible-test verify-and-revise under `eval_frozen`), with fail-closed `unmatched` Pareto fallback. |
| `episodic_rag` | Non-parametric RAG | Yes | Yes | SQLite bitemporal store + BM25 fused with pinned MIT **`BAAI/bge-small-en-v1.5`** 384-dim dense embeddings via `RRF(k=60)`. |
| `structured_procedural_docs` | Non-parametric procedural | Yes | Yes | REM 4-phase `[Localize/Understand/Fix/Verify]` + ExpeL/ACE incremental curation with bitemporal `superseded_by` retirement + separate failure cautions. |
| `shuffled_experience` | Diagnostic relevance control | Yes | Yes | Deterministic seed-keyed permutation of stored episode-to-family bindings. |
| `memo_lora_0.5b` | H2 Family 1 (Gradient LoRA) | Yes | Yes | `Qwen2.5-Coder-0.5B-Instruct` PEFT LoRA (`r=16`, `AdamW`, answer-token masked CE, 3-stage `retrieve`/`verify`/`apply`). *(Optional sensitivity: `memo_lora_1.5b`.)* |
| `sleep_replay_0.5b` | H2 Family 1b (Sleep replay) | No | Yes | Offline mixed old+new replay (`replay_ratio ∈ {0.25, 0.50, 0.75}`, buffer capacity sweep) on 0.5B PEFT LoRA. |
| `metis_4b` | H2 Family 2 (Native dynamic state) | Yes | Yes | Verified `transformers==5.27.1` port (`src/metis_tf527.py`, `0.0` same-version diff, `100%` `4/4` answer parity, operator-accepted `0.2266` upstream FP32 `l2norm` drift, 9 guards, 16.02 MiB fixed state; PolyForm Noncommercial research-only code). Local 4B uses `GPUCoordinator` pre-turn swap; paid strata support active `memory_query`. |
| `mem1_4b` | H2 Family 3 (Compact RL `<IS>`) | Yes | Yes | Promoted RunPod H100 `Qwen/Qwen3-4B` LoRA adapter (`983b8456...ef53d`, `+25.0%` strict EM, `9` wins / `0` regressions; `top_k=20` Run 2 disclosure documented; CPU-resident `0.0 GiB` VRAM frozen `<IS>` queries). *(Optional capacity-floor comparator: `mem1_1.5b` `6551d9a0...afbdd`.)* |
| `networkidbd_gating` | H2 Family 4 (Continual plasticity) | Yes | Yes | Promoted `ScalarNetworkIDBD` + verbatim Dohare Eq. (1) CBP (`MemoryGatingHead`, `19×–100×` distractor immunity, immutable `RetrievalDecision` supervision). *Explicit exclusion:* Unpreconditioned `NormalizedMetaStepLoRAOptimizer` was rejected in Item 2a Trial B (`0.000` recall) and is excluded from primary LoRA arms. |
| `oracle_dev_only` | DEV-only diagnostic | DEV only | DEV only | `suite/dev_oracle_hints.json` (36 DEV keys); hard HTTP `403` on `HOLDOUT`/`VAULT`. |

---

## 3. Experimental Designs: Item 3 (Fixed-Bank) vs. Item 4 (Closed-Loop)

### 3.1 Item 3 — Tier-1 Fixed-Bank Attribution (`N = 48` `HOLDOUT` Episodes)
- **Bank construction (zero HOLDOUT/VAULT leakage):** Constructed strictly from the **30 `DEV` `F1–F5` episodes** listed in [`suite/streams/item3_fixed_bank_dev.json`](suite/streams/item3_fixed_bank_dev.json) — explicitly **excluding `F6: fluxcache`** so `F6` remains unseen.
- **Frozen restoration:** After ingesting & consolidating the 30 DEV traces, every arm calls `snapshot()` + `set_mode("eval_frozen")`, and restores that exact SHA-256-verified snapshot prior to evaluating all `48` `HOLDOUT` episodes across all 3 strata.
- **Primary metrics:**
  1. Overall solve rate & paired $\Delta$ vs. `no_memory` and vs. `h1_budget_matched_inference`;
  2. **Beneficial transfer (newly solved)** reported **separately** from **memory-induced regressions** (tasks solved by `no_memory` that fail under the memory arm);
  3. **`v1 → v2` authoritative migration accuracy** vs. **stale-v1 error rate** on `F1`/`F4` `fact_api_migration_v1_to_v2` episodes;
  4. **Interference regression rate** on `F2`/`F3`/`F5` `procedural_interference_trap` episodes (paired with DEV-only `oracle_dev_only` diagnostic separating retrieval error from harmful reuse of relevant experience).

### 3.2 Item 4 — Tier-1 Closed-Loop Long-Horizon Accumulation (`N = 48` `HOLDOUT` + `8`-ep `F6` `fresh_control`)
- **Own-experience accumulation:** Each arm starts from `reset("full")`, solves episodes strictly in order with adaptation paused (`eval_frozen`) during each episode's execution, then converts only the solver-visible trace + pass/fail outcome via `synthesis.py` (`write()` + bounded `consolidate()` under `adapt` mode — **failed episodes never emit positive REM/QA advice!**) before re-freezing (`eval_frozen`) for the next episode.
- **Counterbalancing schedules ([`suite/streams/item4_holdout_orders.json`](suite/streams/item4_holdout_orders.json)):**
  - **Local `Qwen/Qwen3-4B` & `gpt-6-luna#medium`:** Full **10-sequence Williams (1949) carryover-balanced design** ($2k = 10$ for odd $k = 5$ early families `F1–F5`: verified exact 2× position balance and exact 2× ordered-pair carryover balance).
  - **`gpt-6.1-sol#medium` (cost-bounded):** Declared **mirrored/reversed 2-sequence pair** (sequences `0` and `5`, balancing primacy/recency — explicitly NOT claimed as 5-position Latin-balanced).
  - **Retention gaps:** Every `HOLDOUT` order places Round-1 anchors at slots `0..4`, 30 interleaved mid-stream episodes (`v1`, `v1→v2`, `v2_application`, `procedural_interference_trap`, all `depends_on` satisfied) at `5..34`, and the 5 `retention_reprobe` episodes in identical order at `35..39` → **exact `34` intervening episodes (`>= 30`)** for 5/5 families! (On `VAULT`, exact **`14`** intervening episodes at slots `15..19`.)
  - **Late-stream plasticity probe (`F6: fluxcache`):** Injected strictly at slots `40..47` (`HOLDOUT`) and compared head-to-head against an identical-compute **`fresh_control`** fork (reset at slot 40 receiving the exact same 8 `F6` episodes and compute budget) to measure primacy bias / plasticity loss.

---

## 4. Dependence-Aware Statistical Analysis Plan

1. **Primary estimands:**
   - $\Delta_{\text{NM}}(a) = \text{Acc}(a) - \text{Acc}(\text{no\_memory})$ (decomposed into `newly_solved` and `memory_induced_regressions`);
   - $\Delta_{\text{H1}}(a) = \text{Acc}(a) - \text{Acc}(\text{h1\_budget\_matched})$ (evaluated strictly when `budget_match_status == "matched"`, else reported on Pareto quality–cost frontier);
   - $\Delta_{\text{mig}}(a)$ on `F1`/`F4` `v1 → v2` migrations; $\Delta_{\text{ret}}(a)$ on `retention_reprobe`; $\Delta_{\text{plast}}(a) = \text{Acc}_{F6}(a) - \text{Acc}_{F6}(\text{fresh\_control})$.
2. **True dependence structure (NEVER singleton `(package_family, task_id)` clustering!):**
   - **Within-suite conditional inference (primary):** Paired contrasts aggregated at `(stream_order × seed)` blocks for Item 4 and paired family-stratified episode contrasts for Item 3, tested via **exact paired sign-flip / block permutation tests** + **family-block bootstrap 95% CIs** (`10,000` resamples), with **Holm-Bonferroni** family-wise error control across the pre-declared primary contrast family (each H2 adaptive arm vs. `no_memory`, vs. `h1_budget_matched_inference`, and vs. best non-parametric baseline `episodic_rag`/`structured_procedural_docs`). Episode-level McNemar's test is reported strictly as a secondary descriptive statistic for fixed-bank Item 3.
   - **Cross-family generalization caveat (explicit power boundary):** Because Tier-1 contains $K = 5$ early package families ($K = 1$ late plasticity family) and `48` `HOLDOUT` episodes, cross-family cluster inference has inherently wide CIs and low power for small (`< 12–15%`) solve-rate differences. Tier-1 results are interpreted as controlled mechanism-attribution evidence with pilot precision, not guaranteed high-power proof of tiny effects; `VAULT` (`24` episodes) remains sealed until final confirmation after all Item 3/4 analyses lock.
3. **Exclusions & stopping rules:** Episodes failing due to external provider HTTP 5xx/network outage are retried up to 2 times and logged in `raw_cli.jsonl` (never silently dropped); runs hitting the daily `$100/day` provider or `$30/day` cloud cap pause cleanly via `snapshot()` without partial unannounced subsetting.

---

## 5. Complete Total-Compute & Amortization Cost Model

Total per-episode arm cost includes **all** compute components:
$$C_{\text{total,arm}}(N) = C_{\text{exec,arm}} + \frac{C_{\text{setup}}}{N} + C_{\text{write+consolidate}} + C_{\text{query}}$$

- **Common equivalent-USD axis:** `shadow_api_usd + cloud_usd + (total_local_gpu_s / 3600) * gpu_rate`, reported across a **3-point sensitivity grid**: `gpu_rate ∈ {$0.00/hr (owned RX 7900 XTX), $0.25/hr (amortized local electricity/depreciation), $1.09/hr (RunPod Secure L40S)}` alongside separate unblended `(shadow_api_usd, local_gpu_s, storage_bytes)`.
- **Actual Item 2a `mem1_4b` fixed setup cost:** Uses Item 2a's measured RunPod H100 spend (**`$3.76` Run 2 authoritative / `$5.49` cumulative including superseded Run 1**) rather than Item 1's obsolete `$4.38` 0.6B hypothetical.
- **Amortization horizons declared:** $N \in \{20, 50, 100, 250, 500\}$ episodes; break-even $N^*$ is reported wherever per-episode executive savings exceed per-episode memory overhead, and reported as `never_amortizes` otherwise.

### Exact Full-Matrix Episode & Projected Budget Tallies
*(Assuming `h1_2x` = `2×` attempts and `h1_budget_matched` ≤ `3×` attempts; `K_eff = arms + 3` base episode executions per pass.)*

| Study & Matrix | Base Executions per Single Pass (`N = 48` HOLDOUT) | Full Planned Multi-Order Executions | `N = 100` Reference Projection | Projected Shadow API USD (`Sol` / `Luna`, 1 pass `N=48` — multi-order scaled) | Projected Local 4B GPU-hrs (`$0.00` cloud) |
|---|---|---|---|---|---|
| **Item 3 — Fixed-Bank (10 arms)** | `13 × 48 = 624` eps/stratum (`+ 30` DEV bank seed) | `1` pass × `3` strata = `1,872` eps (`624` local 4B) | `13 × 100 = 1,300` eps/stratum | Sol: `~$33.1` / Luna: `~$1.66` (`~$34.8` total; `< 35%` of `$100/day`) | `~3.8` GPU-hrs |
| **Item 4 — Closed-Loop (11 arms + per-arm `F6` `fresh_control`)** | `14 × 48 = 672` eps/order (`+ 7 × 8 = 56` `fresh_control` eps once per stratum across the 7 memory/adaptive arms, since `f6_episode_ids` is fixed across early Williams orderings) | Sol: `2` mirrored orders + `56` reset (`1,400` eps); Luna: `10` Williams orders + `56` reset (`6,776` eps); Local 4B: `10` Williams orders + `56` reset (`6,776` eps) | `(14 × 100) + (7 × 16) = 1,512` eps (single order + reset controls) | Sol (2 orders): `~$74.2` / Luna (10 orders): `~$18.0` (`~$92.2` total across multi-day schedule; within `$100/day`) | `~42` GPU-hrs (or `~4.2` GPU-hrs per single order; overnight/multi-day local at `$0.00`) |

*Fail-closed budget-match rule:* Any pairwise contrast between `h1_budget_matched_inference` and an adaptive arm whose achieved total cost falls outside **`±10%`** on the declared axis (or where paid API vs. local GPU adaptation are non-commensurate at `$0.00/hr`) is automatically marked `budget_match_status: "unmatched"` and reported strictly on the Pareto quality–cost frontier.
