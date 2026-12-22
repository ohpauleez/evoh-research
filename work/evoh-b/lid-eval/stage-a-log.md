# Stage A log (running record)

Times are UTC. Spend is real provider spend as reported per call; "allowance" is the conservative charge the harness
books for a call that reports no cost (it never left the account).

## Deviations from the plan

| When | Planned | What happened | Why |
|---|---|---|---|
| 2026-12-17 22:28 | Fault generator Kimi K3 `#max` (the `reviewer` role, as for the DEV/HOLDOUT/VAULT faults) | Every call failed `503 Model unavailable: github-copilot/kimi-k3`; `kimi-k3.1-pro#max` and `kimi-k3.1-pro` failed `The requested model is not supported` | Kimi K3 retired on Copilot; K3.1 Pro not enabled on this account |
| 2026-12-17 22:3x | — | Probed two third-family models on the first deterministic targets: `grok-4.7` 2 of 4 validated ($0.36), `gemini-4-neon` 3 of 4 validated ($0.18) | Keep a family different from the executor (OpenAI) and the editors (Anthropic), as Kimi was |
| 2026-12-17 22:5x | — | **Generator: `github-copilot/gemini-4-neon`**; the 4-target probe directory became the pool, so its targets were not bought twice | Format compliance, keep rate and cost on the probe; the fresh primitives' generator differs from the DEV primitives' (a stated limit on "familiar primitive types") |
| 2026-12-17 | A3 screening (2 stock runs per pool task) | Dropped | Opening the confirmatory panel before the freeze (code review H1) |
| 2026-12-17 | Infrastructure epoch over all of `core/` | Evaluation and analysis modules excluded from the stream digest; evaluations record `evaluation_code_sha256` | A later analysis fix must not end S1's epoch (README, Instructions 7) |
| 2026-12-18 | — | **Operator accepted `gemini-4-neon`** as the Kimi K3 substitute; every Kimi K3 default (the `reviewer` role and the judge panel) now names `github-copilot/gemini-4-neon` (`evoh.toml`, `core/config.py`, README) | Kimi K3 retired on Copilot; Google stays independent of the editor (Anthropic) and selector (OpenAI) families |
| 2026-12-18 | Stage B after the Stage A checkpoint | Go criterion 3 failed; the operator chose to adjust the program integration (new epoch, streams restart) and run Stage A′ first ([pre-stage-b-plan.md](pre-stage-b-plan.md)) | Condition 2 was untestable through executor-driven program use |

## Custody events

- **2026-12-17 22:28 (coordinator).** Printing the tail of the failed generation log showed about 20 fresh-pool target
  method names (the selection list, before any fault was written). No fault, brief or test was shown. These targets
  are pool primitives, not HOLDOUT or VAULT tasks. Later inspection prints counts only, with targets masked.
- **2026-12-17 (P2 agent).** Target method names of 4 HOLDOUT/VAULT fault tasks in the committed
  `work/evoh-p-track/supply/report.md`: recorded in `work/evoh-b/assignment/heldout-exposure.json` (2 HOLDOUT unflagged,
  pending the operator; 1 VAULT flagged).

## Spend

| Item | Real spend | Allowance only |
|---|---:|---:|
| Generation attempt 1 (Kimi K3, 503) | $0 | $14.00 |
| Generation attempt 2 (Kimi K3.1 Pro `#max`, unsupported) | $0 | $14.00 |
| Probe Kimi K3.1 Pro (unsupported) | $0 | $0.25 |
| Probes `grok-4.7` (1 + 4 targets) | $0.40 | |
| Probes `gemini-4-neon` (1 target; the 4-target probe is in the pool) | $0.05 | |
| A1 generation (`gemini-4-neon`, incl. the 4-target probe) | $6.90 | |
| F (stopped at its cap; 4 tasks committed, 2 partial) | $18.04 | |
| S1 (10 tasks, 4 blocks) | $33.97 | |
| A4 reference runs (480) | $5.82 | |
| A5 pilot (252) | $3.37 | |
| A8 checkpoint evaluation (126) | $1.67 | |
| **Stage A total** (with the probes, $0.45) | **$70.22** | |

A1 result: 133 replies; 65 validated single faults, 60 screen-eligible (all 145 eligible targets attempted). Panels
(keyed hash, no outcomes): pilot 15, confirmatory 45. Compose plan: pilot 4 pairs + 2 triples, confirmatory 14 pairs +
5 triples (each primitive in at most one composite).

## Timeline

- 2026-12-17: Phase 0a built (P1–P6), reviewed twice, fixed; fast suite 2,105 passed; slow-enabled suite 2,161
  passed with 4 daily-lane failures caused by the run crossing UTC midnight (`spend_on_day` compares with today's
  date; all 4 pass on rerun; pre-existing fragility); plugin 61/61; S1 configuration rehearsed with the mock model.
- 2026-12-18 ~00:50 UTC: S1 (10 tasks, cap $40) and F (6 tasks, cap $16) started detached; A4 `h0p` reference
  evaluation (60 DEV tasks × 3, cap $5) started; stream infrastructure epoch `epoch:d4ddb90ce0617de7`.
- 2026-12-18 01:24 UTC: pool generation finished; panels assigned; compose started (local Maven). Host load 25–28 on
  20 cores: the remaining A4 specs and A5 wait for compose, so that load-induced wall-cap timeouts (scored 0) cannot
  bias outcomes. F costs ≈ $3.2 per task (selection and reflection on Opus in the faithful arm): 6 tasks ≈ $19, so
  its $16 cap may need raising from the reserve.
- 2026-12-18 01:53 UTC: compose attempt 1 failed at its first validation (`sandbox read-only source missing:
  ~/.m2/repository`): `pool compose` does not pass the configured toolchain to the validator, which falls back to the
  default configuration (defect in P2's `compose_pool` plumbing; `generate` passes it). Re-run with
  `EVOH_CONFIG=work/evoh-b/evoh-research.toml` (operational workaround; logged validation outcomes are reused). S1
  committed block 0 ($4.65 for 2 tasks); F committed blocks 0–1 ($15.09).
- 2026-12-18 02:03 UTC: F stopped at its spend cap (exit 3; $18.04 against $16: in-flight editor sessions overshoot
  the reservation check). Blocks 0–1 committed (4 tasks, $3.77 per task); block 2's two tasks are staged as
  `spend_capped` partials (the raf task had spent $3.22, the fault task $0.01). Decision: the cap stands; F's block 2
  completes when F resumes in Stage B, so Stage A's budget stays with S1. A4 `h0p` at 40 runs: no errors, median wall
  97 s (max 435 s) under host load 30–36; programs called in 13 of 40 runs.
- 2026-12-18 02:53 UTC: compose finished (27 validations, 0 rejected): pilot 15 singles + 4 pairs + 2 triples,
  confirmatory 45 singles + 14 pairs + 5 triples (each primitive in at most one composite; 1 and 2 primitives left
  uncomposed). Sealed: manifest `58034170f448c826`, archive `pool.tar.zst` SHA-256 `028c85cf…cbb02e` (1.6 MB).
  Launched A5 pilot (21 pilot tasks × 4 arms × 3 = 252 units, cap $6), A4 `h0`/`h0p-unbounded` (cap $4) and A4
  `stock` (cap $1).
- 2026-12-18 05:52 UTC: **the host's root tmpfs (16 GB; it also holds the repository and the private directory) filled
  up** (evaluation unit workspaces 12 GB, stream workspaces 4 GB). Writes failed at 05:52; S1 crashed once (its
  supervisor restarted it), the five evaluation supervisors died. No record was torn (every JSONL line parses).
  Recovery: removed the workspaces of completed units (9.4 GB; outcomes, trajectories and deliverables are in the run
  directories) and of S1's committed tasks and F's tasks (keeping T0 baselines); added automatic removal of a unit's
  workspace once its row is written (`frozen_eval.py`, test `test_a_units_workspace_is_removed_once_its_row_is_written`;
  outside the stream epoch); resumed all five evaluations (A5 at parallel 3). Interrupted calls were charged at their
  reserved bound as unknown cost, so reported spend exceeds the rows' actual cost; S1's two in-progress tasks re-run.
- 2026-12-18 08:23 UTC: A4 `stock` stopped at its $1 cap (51 of 60 units; settled spend $0.75, the in-flight
  reservation reached the cap); resumed with cap $1.50 (the 8 remaining units and the capped one). S1 committed block 2
  (6 tasks; the raf task needed 3 attempts after the disk incident).
- 2026-12-18 11:20 UTC (DEV mechanics, feasibility only): at `state/v0003` S1's archive holds 3 entries (2 active,
  1 research), research champion `gen:b401d3efcb1e1849`; 5 of 9 staged tasks started from an inherited parent; 6
  leave-one-out and 2 add-one contrasts gave 5 `intervention-supported` component credits; 14 improver
  lesson-inclusion decisions (8 shown, 6 omitted). Every derived tree carries the 4 seed programs **byte-identical
  to the seeds**: no editor edited or wrote a program, so program evolution (the "evolved" part of evoh-b's LID
  adaptation) was not exercised. A4 `h0p` and `stock` complete; an early run of the checkpoint renderer showed
  programs called in ≈ 27–30% of applicable runs but only ≈ 0.37 sub-calls per run (most program calls resolve
  deterministically), which leaves LID-2 without power (feasibility finding for the checkpoint).
- 2026-12-18 12:55 UTC: A5 pilot complete (252 units, $3.37 reported). S1 complete: 4 blocks, 10 tasks, $33.97
  against $40, state `v0004` (7 archive entries: 4 active, 2 research, 1 retired; research champion
  `gen:a875f1e48d5f0b9f`). A8 checkpoint evaluation launched (21 pilot tasks × {`s1` = S1's research champion at
  `v0004`, `h0p`} × 3 = 126 units, cap $3; state digest `sha256:726ec763…`). S1's workspaces removed.
- 2026-12-18 ~15:00 UTC: A4 `h0`/`h0p-unbounded` complete (240 units); A8 complete (126 units, $1.67). Stage A
  finished at $70.22. Checkpoint (feasibility only): 4 of 5 go criteria hold; criterion 3 fails (programs called in
  24% of applicable runs, ≈ 0.3 sub-calls per run, LID-2 power 0.03). Report: [`checkpoint.md`](checkpoint.md).
  The monitor automation was deleted; Stage B waits for the operator.
