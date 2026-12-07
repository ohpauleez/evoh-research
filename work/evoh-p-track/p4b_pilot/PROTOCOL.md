# Phase 4b pilot: the three changes, live (2026-12-07)

A short live pilot (about 30 minutes of executor runs, $10 cap in total) of the three changes that
come before Phase 4b (`full-p-plan.md` §6.1–6.3, §8.3). It checks each change live and gives first,
descriptive estimates. It is far too small for inference; Phase 4b runs the real studies.

Design fixed before any pilot run. Executor Luna `#medium`; distiller Sol `#high`; DEV tasks only
(frozen manifest plus `assignment/addendum-2026-12-07-logprof.json` for the new log/profiling
tasks). Task lists: `task_selection.json` (rules below). Code version: `code_version.jsonl` in each
study directory.

## Slices

| Slice | Study | Arms | Tasks | Runs | Cap |
|---|---|---|---|---:|---:|
| Placement (§6.1) | `rqa1` | `no_views`, `hybrid`, `always_on` (state after the history), `hybrid_system` (Phase 4 placement, same-run control) | The first 4 of the 21 RQ-A1 tasks in task-time order | 16 | $1.50 |
| Learning (§6.2) | `experience` | `memory_exp` (v2 distiller + admission gate) | The first 10 of the 21 in task-time order (Phase 4's experience blocks 0 and 1), blocks of 5 | 10 | $1.50 |
| RQ-A2 steering (§6.3) | `rqa2` | `none`, `rlm`, `codemode`, all with matched guidance; `codemode` with `tools.evoh.sources` | The 2 new harder tasks (2 replicates) and 3 existing ones, one per kind (1 replicate) | 21 | $2.50 |

Offline, before the pilot: `learning_check.py` (the gate over Phase 4's candidates at zero spend,
and the v2 distiller over Phase 4's 84 learning-arm runs, cap $4).

## Checks and estimates

- **Placement:** cached share of input for `hybrid` and `always_on` ≥ 0.85 (plan §8.3; Phase 4:
  0.60 and 0.47, `no_views` 0.92); cost per run and steps against `no_views` and `hybrid_system`.
- **Learning:** admissions per task (target about 1 per 3; Phase 4: 0.9–1.2); gate decisions; 0
  admitted task facts; planted entries rejected; block-1 runs see block 0's lessons; failure-class
  mix against Phase 4's `memory_exp` and `stock` on the same 10 tasks (descriptive only).
- **RQ-A2:** the usage gate (each tool arm uses its route in at least 2 of its 3 runs on a task kind
  it fits); pass rates on the new tasks (the `none` arm doubles as their calibration: not at
  ceiling?); steps, cost and route cost per arm.

## Commands

Run from `prototypes/evoh-a`, in parallel, with one stop time (`STOP` = start + 40 min).

```bash
W=../../work/evoh-p-track
M="--manifest $W/assignment/manifest.json --manifest $W/assignment/addendum-2026-12-07-logprof.json"
L=$W/p4b_pilot/task_selection.json
.venv/bin/evoh p-study rqa1 --tasks-dir $W/tasks ${=M} --task-list "${L}:placement" --arm no_views --arm hybrid \
  --arm always_on --arm hybrid_system --replicates 1 --parallel 2 --cap-usd 1.5 --stop-at $STOP --out-dir $W/p4b_pilot/rqa1
.venv/bin/evoh p-study experience --tasks-dir $W/tasks ${=M} --task-list "${L}:experience" --arm memory_exp \
  --replicates 1 --block-size 5 --parallel 5 --cap-usd 1.5 --stop-at $STOP --out-dir $W/p4b_pilot/experience
.venv/bin/evoh p-study rqa2 --tasks-dir $W/tasks ${=M} --task-list "${L}:rqa2_hard" --replicates 2 --parallel 2 \
  --cap-usd 1.5 --stop-at $STOP --out-dir $W/p4b_pilot/rqa2
.venv/bin/evoh p-study rqa2 --tasks-dir $W/tasks ${=M} --task-list "${L}:rqa2_existing" --replicates 1 --parallel 2 \
  --cap-usd 1.0 --stop-at $STOP --out-dir $W/p4b_pilot/rqa2_existing
```

## Run log

| Date | Note |
|---|---|
| 2026-12-07T07:55 | Offline learning check: first full re-distillation ($1.50) dropped most lessons because Sol cites event ids without their `ev:` prefix (also in Phase 4); fixed (`_cited_id`, test), first outputs kept as `learning_check_run1_prefix_bug*` |
| 2026-12-07T08:08 | Learning check re-run with the fix ($0.72) |
| 2026-12-07T08:12 | Two harder tasks accepted by the generator (`log-two-defects-rare`, `profile-adapter-cache-lookup`); DEV through `assignment/addendum-2026-12-07-logprof.json`; dry run on both passed |
| 2026-12-07T08:14 | Pilot started: four studies in parallel (parallelism 3 + 3 + 2 + 1), `--stop-at 2026-12-07T08:53:57`; code: `4a2acef` plus the diff in each study's `code_version.jsonl` |
| 2026-12-07T08:54 | Pilot done: 47 runs, 0 errors, $1.78 (none stopped by the stop time or a cap). Results in `RESULTS.md`; data archived (`../DATA.md`) |
