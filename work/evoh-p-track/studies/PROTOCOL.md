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

## 6-hour run (operator decision, 2026-12-06)

Phase 4 runs in one 6-hour window; the rest of the design moves to the later work item "Phase 4b:
extended studies" (bottom of this file). Measured from 176 calibration runs: about 3 minutes per run
(agent about 1.4 min plus T0 and hidden evaluation). Estimate: about 1,200 run-minutes, about 5.5 h at 4 in
parallel.

- **Order:** experience → RQ-A1 → RQ-A2 (most valuable first).
- **Hard stop:** every study gets the same `--stop-at` (start time + 6 h): no run starts after it,
  runs in flight finish and are recorded, and the report is written. Any unfinished part resumes
  later from `progress.jsonl` without redoing anything.
- **Parallelism:** 4. Nothing else runs on the machine meanwhile.

```bash
cd prototypes/evoh-a
STOP=<start + 6 h, e.g. 2026-12-07T15:30>
M="--tasks-dir ../../work/evoh-p-track/tasks --manifest ../../work/evoh-p-track/assignment/manifest.json"
L=../../work/evoh-p-track/studies/task_selection.json
S=../../work/evoh-p-track/studies
.venv/bin/evoh p-study experience $M --task-list ${L}:rqa1_and_experience --replicates 2 --block-size 5 \
  --parallel 4 --cap-usd 15 --stop-at $STOP --out-dir $S/experience
.venv/bin/evoh p-study rqa1 $M --task-list ${L}:rqa1_and_experience --arm no_views --arm plain_summary \
  --arm always_on --arm selective_tools --arm hybrid --replicates 1 --parallel 4 --cap-usd 10 --stop-at $STOP --out-dir $S/rqa1
.venv/bin/evoh p-study rqa2 $M --task-list ${L}:rqa2_logprof --replicates 2 --parallel 4 --cap-usd 10 \
  --stop-at $STOP --out-dir $S/rqa2
```

## RQ-A1: visibility of executor state

| Item | Value |
|---|---|
| Command | `evoh p-study rqa1 --tasks-dir ../../work/evoh-p-track/tasks --manifest ../../work/evoh-p-track/assignment/manifest.json --task-list ../../work/evoh-p-track/studies/task_selection.json:rqa1_and_experience --replicates 2 --parallel 4 --cap-usd 10 --out-dir ../../work/evoh-p-track/studies/rqa1` |
| Arms | `no_views` (reference), `plain_summary`, `always_on`, `selective_tools`, `hybrid`. Deferred to Phase 4b: `state_compaction` (hybrid + "state replaces history") |
| Tasks | The 21 tasks in `task_selection.json` (`rqa1_and_experience`): DEV, band or hard calibration band, not log/profiling, not the earlier pilot tasks |
| Replicates | 1 at `#medium` (Luna `#medium` is nearly deterministic under a fixed harness: 10 of 10 replicate pairs agreed in the author study). Deferred to Phase 4b: the second replicate and the `#xhigh` check (6 tasks × `no_views`, `always_on`, `hybrid`) |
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
| Replicates | 2 at `#medium`. Deferred to Phase 4b: the `#xhigh` check on 4 tasks × 3 arms |
| Estimates | Each arm minus `none`; `rlm_query` call counts and sub-call cost |
| Cap | $10 |

## Deferred: Phase 4b, extended studies (later work item)

Design, checks and spend: `full-p-plan.md` §8.3. Three changes come first, each with a check: state
rendered after the history (§6.1), distillation and admission aimed at fixes that pass T0 but fail
the hidden tests (§6.2), and matched guidance with a usage gate for RQ-A2 (§6.3). They change the
method, so every Phase 4b study writes a new directory; the Phase 4 rows are not resumed.

- RQ-A1: all five arms with the new placement, 2 replicates, plus the `state_compaction` arm and
  the `#xhigh` check.
- Experience loop: a much longer stream (about 50 DEV tasks over about 10 blocks, adding the
  trivial-band fault tasks and the earlier pilot tasks) with 3 replicates, for a retained-value
  estimate with a usable interval.
- RQ-A2: the `#xhigh` check, and harder log/profiling tasks (new templates) so pass rates are not
  at ceiling.
- T1 workers on the 110 fault-task calibration runs (deterministic part zero spend, model workers
  about $5).

## Run log

| Date | Study | Block / note |
|---|---|---|
| 2026-12-06T17:12 | all three | Started the 6-hour run; `--stop-at 2026-12-06T23:12:37`; order experience → RQ-A1 → RQ-A2; parallelism 4; code at `46d47e4` plus the diff recorded in each study's `code_version.jsonl` |
| 2026-12-06T17:14 | all three | The 17:12 launch failed at once (zsh read `$L:r…` as a history modifier; no run started, no spend). Fixed to `${L}:…`. Restarted with `--stop-at 2026-12-06T23:14:00` |
| 2026-12-06T22:05 | experience | Analysis found 0 of 84 learning-arm runs received lessons: relative `execStore` path (sidecars opened empty stores). Flawed learning-arm data moved to `experience/flawed-relative-store-path/`; paths made absolute (with a refusal check and regression test); re-running `memory_exp` and `views_exp` from empty stores, parallelism 5, `--stop-at 2026-12-06T23:59:00` (about 45 min past the 6-hour window). `stock` and `views` rows kept. RQ-A1 and RQ-A2 unaffected (no store) |
| 2026-12-06T23:38 | all three | Done. Experience learning arms re-run complete (64 of 64 later-block runs got lessons). 411 runs, $18.08 total. Results in `RESULTS.md`; data archived (`../DATA.md`) |
