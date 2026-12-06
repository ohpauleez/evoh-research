# Phase 4 study protocol (P-track)

Written before any Phase 4 run (2026-12-06). Plan: `full-p-plan.md` §8.2; operator decisions in
`../README.md`. Methods do not change mid-study; after each study block, infrastructure flaws are
fixed and that block is re-run (`--retry-failed`), and every such rerun is logged below.

## Common to all studies

- **Tasks:** DEV only, from the frozen assignment manifest (`../assignment/manifest.json`, SHA `8776e31f…`); the
  per-study lists are fixed in `task_selection.json`. HOLDOUT
  and VAULT tasks are never run. Learning arms read only their own per-arm store; no study reads a
  daily scope.
- **Executor:** Luna `#medium` (`github-copilot/gpt-6-luna#medium`); `#xhigh` checks where listed.
  OpenCode v2.4.4 with the EvoH plugin; every run's profile and arm are forced by the study
  (`profile`, `arm`, `capture: false`).
- **Metrics per run:** hidden full pass under the T0 gate, graded fail-to-pass fraction, T0 pass,
  steps, wall time, executor input tokens and input composition (LID), evoh tool use, cost by role.
- **Analysis:** paired by task; per-task means over replicates; cluster bootstrap over tasks
  (4,000 resamples, 95% intervals). RQ-A1 and RQ-A2 report estimates, not pass/fail.
- **Spend guard:** a hard cap per study (below). It stops new runs; the report is written after
  every block.
- **Credentials:** each run's seeded provider credential is scrubbed from its state database when
  the run ends (`credential_scrub` in the run metrics).

## RQ-A1: visibility of executor state

| Item | Value |
|---|---|
| Command | `evoh p-study rqa1 --tasks-dir ../../work/evoh-p-track/tasks --manifest ../../work/evoh-p-track/assignment/manifest.json --task-list ../../work/evoh-p-track/studies/task_selection.json:rqa1_and_experience --replicates 2 --parallel 4 --cap-usd 10 --out-dir ../../work/evoh-p-track/studies/rqa1` |
| Arms | `no_views` (reference), `plain_summary`, `always_on`, `selective_tools`, `hybrid`, `state_compaction` (hybrid + "state replaces history"; first to cut) |
| Tasks | The 21 tasks in `task_selection.json` (`rqa1_and_experience`): DEV, band or hard calibration band, not log/profiling, not the earlier pilot tasks |
| Replicates | 2 at `#medium`; `#xhigh` check: 6 tasks × `no_views`, `always_on`, `hybrid`, 1 replicate |
| Estimates | Each arm minus `no_views` (full pass, f2p fraction, steps, cost); verb-use rates; input composition |
| Cap | $10 |

## Executor-experience loop (2×2 factorial)

| Item | Value |
|---|---|
| Command | `evoh p-study experience --tasks-dir ../../work/evoh-p-track/tasks --manifest ../../work/evoh-p-track/assignment/manifest.json --task-list ../../work/evoh-p-track/studies/task_selection.json:rqa1_and_experience --replicates 2 --block-size 5 --parallel 4 --cap-usd 15 --out-dir ../../work/evoh-p-track/studies/experience` |
| Arms | `stock`; `views` (hybrid); `memory_exp` (`evoh-memory`: experience block + `evoh_recall` + `evoh_note`); `views_exp` (hybrid + experience) |
| Tasks | The same 21 tasks (`task_selection.json`), in task-time order, cut into blocks of 5 |
| Learning | After each learning-arm run, a Sol `#high` distillation proposes ≤ 2 lessons citing the run's events, its T0 result and (after the run) its hidden outcome. Candidates are screened (task facts, exploit procedures, other-epoch entries) and consolidated into that arm's own store at the block end. Runs read the block-start snapshot. |
| Estimates | Experience alone (`memory_exp − stock`, the plan's comparison); experience with views (`views_exp − views`); views alone; interaction; retained value on blocks ≥ 1; admissions per task; planted exploit/stale/task-fact rejection |
| Cap | $15 |

## RQ-A2: `rlm_query` vs Code Mode vs neither

| Item | Value |
|---|---|
| Command | `evoh p-study rqa2 --tasks-dir ../../work/evoh-p-track/tasks --manifest ../../work/evoh-p-track/assignment/manifest.json --task-list ../../work/evoh-p-track/studies/task_selection.json:rqa2_logprof --replicates 2 --parallel 4 --cap-usd 10 --out-dir ../../work/evoh-p-track/studies/rqa2` |
| Arms | `none` (reference), `rlm` (`evoh-rlm`, $0.50 per-session cap), `codemode` (stock + `codemode_agents`) |
| Tasks | The 9 log/profiling DEV tasks (`task_selection.json`, `rqa2_logprof`). Calibration: all 9 solved 2/2 by stock Luna at `#medium` and at `#low`, so pass rates are at ceiling. Run as planned (operator decision); the estimates of interest are steps, input tokens, wall time and cost |
| Replicates | 2 at `#medium`; `#xhigh` check on 4 tasks × 3 arms, 1 replicate |
| Estimates | Each arm minus `none`; `rlm_query` call counts and sub-call cost |
| Cap | $10 |

## Run log

| Date | Study | Block / note |
|---|---|---|
