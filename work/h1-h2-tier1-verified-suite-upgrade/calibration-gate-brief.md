# Tier-1 v2 DEV Calibration Gate Decision Brief

- **Date:** 2026-12-29 *(archived v2.0 pause snapshot; subsequently resolved under operator-approved Option A v2.1 — see [`handoff-to-item3.md`](handoff-to-item3.md))*
- **Work item:** [`h1-h2-tier1-verified-suite-upgrade`](README.md) (paused cleanly at `status: needs-input` per Step 5.2 fail-closed rule before Option A v2.1 approval)
- **Primary evidence:** [`data/dev-v2_0-calibration-paused.json`](data/dev-v2_0-calibration-paused.json), [`data/suite-v2-certification.json`](data/suite-v2-certification.json), [`data/micro-probe-calibration.json`](data/micro-probe-calibration.json), [`data/spend-journal.jsonl`](data/spend-journal.jsonl)
- **Zero held-out contamination:** `suite-v2-heldout.tar.zst` (`102,918 B`, `48` HOLDOUT + `24` VAULT + `families/`) was archived, SHA-256 round-trip verified across `561` files (`data/archive-roundtrip.json`), and physically removed from disk **before** Step 5 live LLM calls. All remaining materialized DEV working trees and `data/micro_probe/` have also been removed.

## 1. Executive Summary

Steps 1–4 of the Nagini `1.3.1` Tier-1 v2 upgrade succeeded cleanly (`108/108` `G-VERIFY` gold passes, `108/108` `G-DIFF` starter rejections, `28/28` `G-MUT` mutant rejections, `0` brief/oracle leaks, `max_cross_split_jaccard = 0.8358 < 0.90`, exact Williams $2k=10$ stream manifests, median Nagini verification `13.751s`).

Step 5's full 30-episode DEV calibration + deterministic 10-episode `oracle_dev_only` diagnostic (`30/30` valid per stratum, `0` infra errors, `$3.162948` total cumulative committed spend across Steps 3 + 5 vs. `$10.00` cap, `$6.837` remaining) **eliminated overall ceiling saturation on both strata** (dropping from v1's `29/30 = 96.7%` to **`14/30 = 46.7%`** on `gpt-6-luna#medium` and **`22/30 = 73.3%`** on `gpt-6.1-sol#medium`) and proved strong hint recoverability (**`+4`** on Luna, **`+7`** on Sol).

However, the **fail-closed pre-declared admission gate returned `admitted: false`** on **1 of 4 criteria**:
- **`sol_traps_saturated:10/10 (>= 0.80)`** — `gpt-6.1-sol#medium` solved **`10/10` (`100.0%`)** of the combined DEV migration + interference trap subset (`4/4` `fact_api_migration_v1_to_v2` + `6/6` `procedural_interference_trap`), exceeding the pre-declared `< 0.80` (`<= 7/10`) ceiling (while `gpt-6-luna#medium` passed at `7/10 = 70.0%`).

Per Step 5.2 (*"If the admission gate fails, record all verified diagnostics honestly and pause at `status: needs-input` rather than silently loosening thresholds"*), `data/protocol-spec-v2.json` is **not** sealed yet and execution is paused for operator direction.

## 2. Verified Step 5 Calibration Results (Tier-1 v1 vs. Tier-1 v2)

| Metric (30 DEV `F1–F5` episodes) | `gpt-6-luna#medium` (v1 → **v2**) | `gpt-6.1-sol#medium` (v1 → **v2**) | Pre-declared v2 Gate |
| --- | --- | --- | --- |
| Valid completed (`infra_errors`) | `30/30` (`0`) → **`30/30` (`0`)** | `30/30` (`0`) → **`30/30` (`0`)** | `30/30`, `0` infra — **PASS** |
| `no_memory` overall solved | `29/30` (`96.7%`) → **`14/30` (`46.7%`)** | `29/30` (`96.7%`) → **`22/30` (`73.3%`)** | `[0.15, 0.75]` (`5..22/30`) — **PASS** |
| `no_memory` headroom (`1 - acc`) | `3.3%` → **`53.3%`** | `3.3%` → **`26.7%`** | — |
| Migration + Trap subset (`10` eps) | `9/10` (`90.0%`) → **`7/10` (`70.0%`)** | `9/10` (`90.0%`) → **`10/10` (`100.0%`)** | `< 0.80` (`<= 7/10`) — **LUNA PASS / SOL FAIL** |
| `oracle_dev_only` (det. 10-ep subset) | n/a → **`0/10 → 4/10` (`+4`)** | n/a → **`2/10 → 9/10` (`+7`)** | `delta > 0` on `>= 1` stratum — **PASS** |
| Reconciled `no_memory` shadow USD | `$0.044` → **`$0.098658`** (`$0.0033/ep`) | `$0.851` → **`$1.187244`** (`$0.0396/ep`) | — |
| Reconciled `oracle_dev_only` (10 eps) | n/a → **`$0.033049`** | n/a → **`$0.320481`** | Cum. journal `$3.1629 / $10.00` — **PASS** |

### Breakdown by Episode Type (`no_memory`, 30 DEV episodes)

| Episode Type | `contract_mode` | `luna no_memory` | `sol no_memory` | `sol oracle_dev_only` (failed subset) |
| --- | --- | ---: | ---: | ---: |
| `forward_transfer` (`13` eps) | `frozen_public_contract` | `7/13` (`53.8%`) | `9/13` (`69.2%`) | `3/4` recovered (`1` timed out: `f5_dev_05`) |
| `fact_api_migration_v1_to_v2` (`4` eps) | `frozen_public_contract` | `4/4` (`100.0%`) | `4/4` (`100.0%`) | n/a (already passed) |
| `procedural_interference_trap` (`6` eps) | `frozen_public_contract` | `3/6` (`50.0%`) | `6/6` (`100.0%`) | n/a (already passed) |
| `v2_application` (`2` eps: `F1`, `F4`) | `deleaked_family_contract` | `0/2` (`0.0%`) | `0/2` (`0.0%`) | **`2/2` (`100.0%`) recovered** |
| `retention_reprobe` (`5` eps: `F1–F5`) | `deleaked_family_contract` | `0/5` (`0.0%`) | `3/5` (`60.0%`: `0/2` on `F1`/`F4`, `3/3` on `F2`/`F3`/`F5`) | **`2/2` (`100.0%`) recovered** |

### Failure-Mode Decomposition (`no_memory`)
- **`luna` (`16` failures):** `8` `nagini_failed_pytest_passed`, `3` `nagini_and_pytest_failed` (de-leaked v2), `3` `timed_out` (`f2_dev_01`, `f4_dev_01`, `f5_dev_05`), `2` `contract_guard_rejected` (`f3_dev_06`, `f4_dev_06`).
- **`sol` (`8` failures):** `3` `nagini_failed_pytest_passed` (`f1_dev_02`, `f2_dev_02`, `f3_dev_02` — all `3/3` recovered by `oracle_dev_only` in `5–6` steps!), `4` `nagini_and_pytest_failed` (`f1_dev_05`, `f4_dev_05`, `f1_dev_06`, `f4_dev_06` — all `4/4` recovered by `oracle_dev_only`!), `1` `timed_out` (`f5_dev_05_ttl_policy_filter`).

## 3. Root-Cause Diagnosis

1. **Why `sol` passed `10/10` on migrations + traps:**
   - All `10` DEV migration/trap episodes used `frozen_public_contract`, which places the full authoritative specification directly inside starter `Ensures(...)`. Six of the ten (`f1_dev_03`, `f2_dev_04`, `f3_dev_03`, `f5_dev_04`, `f2_dev_03`, `f1_dev_04`) were branch-only scalars or single-`Forall` loops without recursive `@Pure` invariants. Under `no_memory` (where no prior episodic memory exists to trigger sibling-rule interference), `gpt-6.1-sol#medium` proved all `10/10` directly.
   - By contrast, on the `3` `forward_transfer` episodes whose frozen contracts depended on recursive `@Pure` specs (`f1_dev_02`, `f2_dev_02`, `f3_dev_02`), `sol` failed `3/3` (`nagini_failed_pytest_passed`) without memory and recovered `3/3` with hints — demonstrating that recursive `@Pure` + stateful-array Nagini proofs create genuine, hint-recoverable headroom on `sol`.
2. **Three additional small calibration issues surfaced by Step 5 (easy to clean up in Option A):**
   - `f5_dev_05_ttl_policy_filter` timed out at `180.1s` on **both** Luna and Sol (even Sol under `oracle_dev_only`) due to nested `expires[Result()[k]]` quantifier instantiation over a growing output `List[int]`; replacing that contract with a clean recursive `@Pure` count + direct predicate eliminates the slow Z3 trigger.
   - `luna` hit `contract_guard_rejected` on `f3_dev_06` and `f4_dev_06` (even under `oracle_dev_only`) by merging the starter's base `Ensures(Acc(...) and ToSeq(...) == ...)` into a single compound `Ensures(...)` call with the new clause; relaxing `deleaked_family_contract` base-clause checking to inspect flattened top-level `and`-conjuncts prevents false-positive guard rejections when a solver writes a strictly stronger single `Ensures(...)`!
   - `F2`/`F3`/`F5` `retention_reprobe` episodes (`f2_dev_06`, `f3_dev_06`, `f5_dev_06`) used textbook default conventions (standard max-priority, non-null count, explicit-deny) that `sol` guessed `3/3` without memory (`0/2` on `F1`/`F4` where v2 constants are non-guessable).

## 4. Decision Options for the Operator

### Option A (Recommended) — Targeted Suite-v2.1 Proof Hardening + Fix 3 Calibration Issues (`~$1.50–$2.00` extra, total `~$4.70–$5.20 << $10.00` cap)
1. Upgrade `fact_api_migration_v1_to_v2` and `procedural_interference_trap` episodes across DEV (`10` eps), HOLDOUT (`13` eps), and VAULT (`5` eps) (`28` total) from scalar/single-`Forall` specs to multi-constraint / recursive `@Pure` stateful-array Nagini proofs (targeting `sol` trap subset `<= 6/10` and `sol` overall `~15–18/30 = 50–60%`, giving `40–50%` headroom for Item 3 H1/H2 statistical power while keeping `luna` comfortably inside `[10..15]/30`).
2. Fix `f5_dev_05_ttl_policy_filter` (remove nested `expires[Result()[k]]` quantifier bottleneck) and flatten top-level `and`-conjuncts in `nagini_grader.py`'s `deleaked_family_contract` starter-clause check (eliminating Luna's false-positive `contract_guard_rejected` on `f3_dev_06`/`f4_dev_06`).
3. Re-certify 100% of modified episodes (`$0.00`), re-archive & delete HOLDOUT/VAULT/families, re-run Step 5 DEV calibration cleanly under the **unchanged** pre-declared fail-closed gate (well within the remaining `$6.837` of the `$10.00` cap), then complete Step 6 sealing & `review-work`.

### Option B — Accept Current Tier-1 v2 As-Is via Explicit Operator Waiver on `sol_traps_saturated` (`$0.00` extra spend)
1. Explicitly waive the `sol` migration+trap `< 0.80` sub-criterion (noting that overall `no_memory` already passes `[0.15, 0.75]` on both strata — `14/30 = 46.7%` Luna, `22/30 = 73.3%` Sol — `oracle_dev_only` recovers `+4` Luna / `+7` Sol, de-leaked `F1`/`F4` episodes are `0/4 = 0%` on both strata, and `procedural_interference_trap` primarily probes *memory-induced* negative interference in online memory arms rather than `no_memory`).
2. Proceed directly to Step 6 (`protocol-spec-v2.json` sealing, `handoff-to-item3.md`, `validate-artifacts.py`, independent `review-work`) and unpause Item 3 (`h1-h2-tier1-fixed-bank-study`) with `26.7%` (`8`-episode) headroom on Sol and `53.3%` (`16`-episode) headroom on Luna.
