# Handoff to Item 3 (`h1-h2-tier1-fixed-bank-study`) — Sealed Tier-1 v2.1 Nagini-Verified Suite

- **Date:** 2026-12-30
- **Source work item:** [`h1-h2-tier1-verified-suite-upgrade`](README.md)
- **Target unblocked work item:** [`h1-h2-tier1-fixed-bank-study`](../h1-h2-tier1-fixed-bank-study/README.md) (paused at `status: needs-input` after v1 DEV saturation at `29/30 = 96.7%`; see [`saturation-decision-brief.md`](../h1-h2-tier1-fixed-bank-study/saturation-decision-brief.md))
- **Sealed protocol spec:** [`data/protocol-spec-v2.json`](data/protocol-spec-v2.json) (`protocol_spec_v2_sha256 = f7c12fd9a513273644467a25174c250383a8aa2edd254a33ecb93c91b407cd7b`)
- **Supersedes v1 suite seal:** `32fdbb69d186a646e2758c3feaa6a43738371ffb28af71c1b718e324bb006ff0` (`work/h1-h2-protocol-and-tier1-suite/data/protocol-spec.json` — preserved unmodified)
- **Zero held-out contamination:** `suite-v2-heldout.tar.zst` (`48` HOLDOUT + `24` VAULT + `families/`) has never been touched by any solver or calibration script; all materialized evaluation trees were physically removed prior to Step 5 and Step 6 validation.

## 1. Calibrated DEV `no_memory` Baselines & Hint-Recoverability Diagnostic (Tier-1 v1 → v2.1)

Measured strictly on the 30 `DEV` `F1–F5` episodes (`suite_v2/streams/item3_fixed_bank_dev.json`, `run_id = v2_dev_cal_v2_1`, `transport = opencode_v2_plugin`, `max_steps = 16`, `timeout_s = 180.0`, `0` infra errors; see [`data/dev-v2-calibration.json`](data/dev-v2-calibration.json)):

| Metric (30 DEV `F1–F5` episodes) | `gpt-6-luna#medium` (v1 → **v2.1**) | `gpt-6.1-sol#medium` (v1 → **v2.1**) | Pre-declared Gate |
| --- | --- | --- | --- |
| Valid completed (`infra_errors`) | `30/30` (`0`) → **`30/30` (`0`)** | `30/30` (`0`) → **`30/30` (`0`)** | `30/30`, `0` infra — **PASS** |
| `no_memory` overall solved | `29/30` (`96.7%`) → **`11/30` (`36.67%`)** | `29/30` (`96.7%`) → **`19/30` (`63.33%`)** | `[0.15, 0.75]` — **PASS** |
| `no_memory` headroom (`1 - acc`) | `3.3%` → **`63.33%`** (`19` failed) | `3.3%` → **`36.67%`** (`11` failed) | — |
| Migration + Trap subset (`10` eps) | `9/10` (`90.0%`) → **`3/10` (`30.0%`)** | `9/10` (`90.0%`) → **`7/10` (`70.0%`)** | `< 0.80` (`<= 7/10`) — **PASS** |
| `oracle_dev_only` (det. 10 failed eps)* | n/a → **`0/10 → 9/10` (`+9`, `90%`)** | n/a → **`0/10 → 10/10` (`+10`, `100%`)** | `delta > 0` on `>= 1` — **PASS** |
| Reconciled `no_memory` mean USD / ep | `$0.00147` → **`$0.003642`** (`$0.1093` / 30) | `$0.02838` → **`$0.047014`** (`$1.4104` / 30) | — |
| Mean solver-only wall-clock / ep (`no_memory`) | `~15s` → **`69.10s`** (`2072.88s` / 30) | `~18s` → **`61.40s`** (`1842.10s` / 30) | — |
| Mean final Nagini grading / ep (`no_memory`) | `0.16s` → **`13.51s`** (`405.28s` / 30) | `0.16s` → **`11.65s`** (`349.56s` / 30) | Total combined `82.61s` Luna / `73.06s` Sol (+pytest/setup) |

*\*`oracle_dev_only` is strictly a privileged DEV-only hint-recoverability diagnostic (never causal proof of memory); it confirms that `19/20` (`95%`) of the sampled `no_memory` failures are cleanly solvable within `max_steps=16` once concise Nagini proof/API cues are available.*

### Failure-Mode Decomposition & `@Pure` Spec-Oracle Shortcut Diagnostic (`no_memory`, 30 DEV episodes)

| Failure Category | `gpt-6-luna#medium` | `gpt-6.1-sol#medium` | Scientific Role for H1/H2 Memory |
| --- | ---: | ---: | --- |
| `passed` (Nagini + hidden `pytest`) | `11` | `19` | Baseline capability without memory |
| `nagini_failed_pytest_passed` | **`14`** | **`7`** | **Primary H1/H2 proof-learning headroom:** code passes unit tests but fails formal Nagini verification (e.g., recursive `@Pure` loop invariants & `Invariant(type(i) is int)`), cleanly recoverable via procedural proof memory (`+9`/`+10` under `oracle_dev_only`) |
| `nagini_and_pytest_failed` | `3` | `4` | De-leaked `v2_application` / `retention_reprobe` tasks where active v2 facts cannot be guessed without memory (`0/2` `v2_application` on both strata) |
| `timed_out` | `2` | **`0`** | Wall-clock bound (`180s`) exceeded on Luna (`f2_dev_01`, `f4_dev_01`) |
| `contract_guard_rejected` / `infra_error` | **`0` / `0`** | **`0` / `0`** | Zero false-positive guard rejections and zero runtime failures |

**Important H1/H2 Measurement Note — Executable Calls to Frozen `@Pure` Specification Helpers:**
Because frozen `@Pure` specification helpers remain executable Python functions at runtime (and are allowed inside target bodies in Mode 1), solvers can occasionally satisfy a recursive `@Pure` postcondition without writing an iterative `while`-loop invariant by calling the frozen `@Pure` helper directly in executable code (or via direct self-recursion). In `data/dev-v2-calibration.json`:
- **`0/36`** DEV reference gold patches call frozen `@Pure` helpers in executable code;
- **`4/11`** Luna `no_memory` DEV passes (`f4_dev_04_frame_unpack_migration_v2`, `f5_dev_04_trap_any_abac_cond`, `f3_dev_06_count_reprobe`, `f4_dev_06_v2_checksum_reprobe`) and **`1/19`** Sol `no_memory` DEV passes (`f4_dev_04_frame_unpack_migration_v2`, plus `f2_dev_04_trap_linear_backoff` via direct self-recursion) bypassed `while`-loop proofs this way.
- `src/nagini_grader.py` and `src/v2_runner.py` now log `used_frozen_pure_shortcut` and `called_frozen_pure_in_exec_body` as non-blocking read-only diagnostics on every graded episode. **Item 3 should report both primary overall pass rate and `no_pure_shortcut` pass rate per arm**, and consider either excluding shortcut traces from Phase-2 DEV experience banks or explicitly testing whether memory arms generalize loop-invariant proofs vs. propagating spec-oracle calls.

### Calibration Provenance (v2.0 → Option A v2.1) & Post-Review Grader Hardening
Initial v2.0 Step 5 calibration (`data/dev-v2_0-calibration-paused.json`, documented in [`calibration-gate-brief.md`](calibration-gate-brief.md)) lowered overall `no_memory` into `[0.15, 0.75]` (`14/30` Luna, `22/30` Sol) but paused fail-closed on `sol_traps_saturated:10/10 (>= 0.80)`. Under operator-approved **Option A (v2.1 Proof Hardening)**, all `23` remaining scalar/non-recursive migration and trap episodes were upgraded uniformly across DEV (`10`), HOLDOUT (`13`), and VAULT (`5`) so all `28/28` migration+trap episodes ship frozen recursive `@Pure` specifications with iterative `while`-loop reference gold patches; `f5_dev_05_ttl_policy_filter`'s slow nested `expires[Result()[k]]` quantifier was replaced with `@Pure count_active_ttl`; and `nagini_grader.py` was updated to flatten top-level `and`-conjuncts for `deleaked_family_contract` base `Ensures` preservation. All `108/108` episodes were freshly re-certified (`median=11.538s`, `max=26.03s`) and re-archived before running the unbroken `v2_dev_cal_v2_1` calibration (`admitted=True`). Following dual independent review (default fresh-context `review-work` + cross-model `github-copilot/gpt-6.1-sol#high`), `src/nagini_grader.py` was additionally hardened (`$0.00`, byte-identical sealed archives; `0/184` calibration episodes affected) to enforce a strictly pure, non-mutating, non-looping, non-raising, `None`-returning erasable `@Ghost` subset, prohibit loops/non-frozen calls/`Ensures(False)` in candidate-added helpers, forbid non-frozen calls inside ghost-typed `AnnAssign`/`Assert`, and ban constant-truthy `while True:` loops.

## 2. Sealed Tier-1 v2.1 Artifacts & SHA-256 Digests

| Artifact (under `work/h1-h2-tier1-verified-suite-upgrade/`) | Size | SHA-256 |
| --- | ---: | --- |
| `data/protocol-spec-v2.json` (self-hash `protocol_spec_v2_sha256`) | — | `f7c12fd9a513273644467a25174c250383a8aa2edd254a33ecb93c91b407cd7b` |
| `suite_v2/manifest.json` | — | `2b7e0c9548a1e6bf597a13f6371b6e71e3bfc6c556e1739e673fc8c60fdf8610` |
| `suite_v2/dev_oracle_hints.json` (`36` DEV-only keys) | — | `d4b5b36f60407ae94f39e177a7abcf51373f0a5e702dfb88e5d5e3afd692789b` |
| `suite_v2/streams/item3_fixed_bank_dev.json` (`30` DEV eps) | — | `29ca7c61bb8e9e22d4641444f20f9eb340c2c0cf6705bbcb1c0bea75d5c7626a` |
| `suite_v2/streams/item4_holdout_orders.json` (Williams $2k=10$, gap `34`) | — | `02f0e8955184869660d11f804fe97eecaac7a332bb35e85b021a8b31ef6eea50` |
| `suite_v2/streams/item4_vault_orders.json` (Williams $2k=10$, gap `14`) | — | `6813e54a01dfbb3051629e2c9cf6e55c37a96b2c55b1dd4bd344f561d8ebcfc8` |
| `suite-v2-dev.tar.zst` (`36` DEV episodes/oracles/patches) | `23,711 B` | `1fa62ade785fa30cff2854a63d62cb7cfc33e5c31f2d53ae5625317931aae328` |
| `suite-v2-heldout.tar.zst` (`48` HOLDOUT + `24` VAULT + `families/`) | `108,743 B` | `50477ceff38abfce972afbe7fa8e8fa5806b26176dede4ea99ded7f7af70eaa8` |

## 3. Projected Item 3 Spend & Runtime on Tier-1 v2.1

Assuming Item 3's pre-registered fixed-bank study across paid executive strata only (`github-copilot/gpt-6-luna#medium` and `github-copilot/gpt-6.1-sol#medium`, local RX 7900 XTX ROCm adaptive memory backends at `$0.00` cloud GPU spend):
- **Phase 2 (DEV experience-bank capture, `30` DEV `F1–F5` episodes × `2` strata = `60` calls):** **`~$1.52`** shadow API USD; **`65.25` min solver-only** (`3914.98s`), or **`>= 77.83` min** including measured final Nagini grading (`+754.835s` = `+12.58m`) before hidden `pytest`, sandbox setup (`~2–3s/ep`, `+~2–3m`), and offline local memory-backend training time.
- **Phase 3 (10 pre-registered arms × 48 HOLDOUT episodes per stratum; incl. `h1_equal_compute` 2× inference budget ≈ `528` call-equivalents / stratum):**
  - `gpt-6-luna#medium`: `528 × $0.003642` ≈ **`$1.92`**; **`~10.1` h solver-only** (`69.10s/ep`), or **`~12.1` h** including final Nagini grading (`82.61s/ep` combined) plus `~0.4–0.6` h pytest/sandbox setup and local memory-backend query latency (reducible by `~2.5–3×` with bounded 3-way parallelism while serializing local ROCm GPU sidecar queries).
  - `gpt-6.1-sol#medium`: `528 × $0.047014` ≈ **`$24.82`**; **`~9.0` h solver-only** (`61.40s/ep`), or **`~10.7` h** including final Nagini grading (`73.06s/ep` combined) plus `~0.4–0.6` h pytest/sandbox setup and local memory-backend query latency.
- **Total projected Item 3 paid spend (DEV bank + full 10-arm HOLDOUT across both strata):** **`~$28–$35`** shadow API USD (well within the `$100/day` provider target; `$0.00` cloud GPU spend).

## 4. Exact Steps to Unpause & Re-Target `h1-h2-tier1-fixed-bank-study`

1. **Preserve Item 3's v1 saturation archive untouched** (`work/h1-h2-tier1-fixed-bank-study/saturation-decision-brief.md`, `data/dev-no-memory-calibration.json`, and `data/dev-saturation-report.json`) and amend Item 3's README/plan cleanly to point at `work/h1-h2-tier1-verified-suite-upgrade/data/protocol-spec-v2.json` (`protocol_spec_v2_sha256 = f7c12fd9a5132736...`).
2. **Import the Tier-1 v2.1 verified sandbox & grader directly** from `work/h1-h2-tier1-verified-suite-upgrade/src/nagini_grader.py` (`create_verified_episode_sandbox`, `grade_verified_workspace`) and `src/v2_runner.py` (`V2SpendJournal`), passing `venvDir = tooling/h1-h2-feasibility/toolchains/nagini-venv`, `max_steps = 16`, `timeout_s = 180.0`, `nagini_timeout_s = 60.0`, and `pytest_timeout_s = 45.0`.
3. **Keep `suite-v2-dev.tar.zst` and `suite-v2-heldout.tar.zst` strictly separated by phase:**
   - Extract ONLY `suite-v2-dev.tar.zst` into a temp dir during Phase 2 DEV bank construction and offline memory backend training (`mem0`/BM25+dense RAG, REM/ACE procedural docs, `memo_lora_0.5b`, `sleep_replay_0.5b`, `networkidbd_gating`, `mem1_4b`, `metis_4b`), verifying SHA-256 against `data/protocol-spec-v2.json` and sealing the frozen DEV experience bank SHA-256 before Phase 3.
   - Extract ONLY `suite_v2/{episodes,oracles}/holdout/` from `suite-v2-heldout.tar.zst` inside an ephemeral temp dir during Phase 3 HOLDOUT evaluation (NEVER extracting `vault/` or `families/` in Item 3 — `VAULT` remains 100% sealed for Item 4!).
4. **Skip redundant Phase 1 DEV calibration** by consuming `work/h1-h2-tier1-verified-suite-upgrade/data/dev-v2-calibration.json` directly as the verified v2.1 DEV `no_memory` baseline (`11/30` Luna, `19/30` Sol, `admitted=True`), and track both `nagini_failed_pytest_passed` and `used_frozen_pure_shortcut` as primary diagnostic metrics across all 10 memory arms!
