# Stage A′ log (running record)

Times are UTC. Spend is real provider spend as reported per call; "allowance" is the conservative charge the harness
books for a call that reports no cost. Plan: [pre-stage-b-plan.md](pre-stage-b-plan.md) §4; commands:
[stage-a-prime-runbook.md](stage-a-prime-runbook.md).

## Code state at launch

- Base commit `92dd249` plus this round's uncommitted changes (packages Q1–Q5, both review rounds).
- Full suite on that code: 2,412 passed, 4 skipped, 1 xfailed (71 min); plugin 71/71, typecheck clean.
- Infrastructure epoch `epoch:1b355298b11393c0`; A′4 stream settings digest `632ec3e582723b89`. Nothing under the
  epoch changes until A′4 is done.
- Seed programs: `triage_build_log` `3b037738842f1854`, `locate_entry_points` `d630965b6cf4b9d8`, `decode_diagnostic`
  `1ca7baad0a1cf95e`, `profile_hotspots` `9ad70290266ed17b`; hooks policy sha256 `27b763a3e2601f1d`; H0p
  `tree:ba677ef8026b0b1a`.
- Analysis development hash `c8e128cb2498…` (evaluation-only modules; outside the epoch).

## Deviations from the plan

| When | Planned | What happened | Why |
|---|---|---|---|
| 2026-12-18 | A′2 on the 21 pilot tasks and 20 DEV tasks | 21 pilot tasks and the 8 DEV tasks whose cached reproduction suite still matches the start state (`aprime-a2c-probe`) | Only 8 cached suites exist; 33 new Sol writer sessions would cost about $6.2 against the $5 cap |
| 2026-12-18 | A′1 cap $5, A′3 cap $7 | A′1 $6, A′3 $7.50 (DEV $5.80, pilot $1.70) | Plan §4 as revised after the reviews (pilot `h0p` runs added to A′3) |

## Timeline

| Time | Event |
|---|---|
| 2026-12-19 00:06 | A′1 (`aprime-a1-probe`, 2,736 units, cap $6, parallel 4) and A′2 (`aprime-a2c-probe`, 856 units, cap $5, parallel 4) launched detached |
| 2026-12-19 01:09 | A′1 complete: 2,736 units (1,515 completed, 32 abstained, 1,188 skipped by design, 1 infrastructure error: rate 0.0006), $2.24 |
| 2026-12-19 01:26 | A′2 stopped at its spend cap after 552 of 856 units ($4.05 booked: Sol probe writing $3.79 for 19 of 29 tasks, at about $0.24 per written suite, above the $0.16 median estimate; sub-calls $0.26) |
| 2026-12-19 01:3x | A′2 resumed with cap $7 (A′1 came in $3.76 under its cap) |
| 2026-12-19 01:56 | A′2 complete: 856 units (504 completed, 16 abstained, 336 skipped by design, 0 infrastructure errors), $5.63 |
| 2026-12-19 01:57 | A′3 DEV (`aprime-a3-dev`, 240 units, cap $5.80, parallel 3), A′3 pilot (`aprime-a3-pilot`, 21 units, cap $1.70, parallel 1) and A′4 (`streams/a-prime-4`, 2 tasks, cap $7) launched detached; all three record `epoch:1b355298b11393c0` |
| 2026-12-19 02:40 | A′4 complete: 1 block, 2 tasks committed, $3.66 ($3.01 and $0.65 per task; criterion 4 ≤ $6 holds). Both tasks' `h0p` base runs passed (1.0, 1.0). Hooks fired: 6 hook-invoked triage calls, 7 sub-calls dispatched and answered, oracle 6/6; 2 executor-invoked program calls. Three editor sessions (inv1, dom1, agg1) on the first task had the program service (0 runs, envelopes settled at $0); no editor wrote or edited a program. Post-publication pruning freed 51 MB |
| 2026-12-19 03:26 | A′3 pilot complete: 21 units, 0 infrastructure errors, $0.26 |
| 2026-12-19 05:47 | A′3 DEV complete: 240 units, 0 infrastructure errors, $2.83 |
| 2026-12-19 06:0x | Labels (pilot mode; 3,942 content-free rows, private), threshold refit (`checkpoint-a-prime/lid_thresholds.proposed.json`: `prefix_abstract`, k = 11, C1 margin 0.0483; LID-1 AUC 0.757) and the checkpoint renderer (`checkpoint-a-prime/checkpoint.md`) run at $0 |
| 2026-12-19 06:xx | Composite reach diagnosed (counts only): the renderer pooled public-probe composite calls (no constituent map) into the denominator (0.438); on the hidden-test logs reach is 112 of 112. Reporting fixed (analysis hash `29936989…`), labels and checkpoint re-run; labels unchanged. Recorded as a deviation (mechanics only; no label correctness consulted) |
| 2026-12-19 | Checkpoint note written: [checkpoint-a-prime.md](checkpoint-a-prime.md). Stop for the operator |

## Spend

| Item | Spend |
|---|---:|
| A′1 probe, hidden-test logs | $2.24 |
| A′2 probe, public reproduction probes (Sol $3.79 of it) | $5.63 |
| A′3 DEV reference runs | $2.83 |
| A′3 pilot `h0p` runs | $0.26 |
| A′4 stream (2 tasks) | $3.66 |
| **Stage A′ total** | **$14.62** (of the $29.78 left from the first $100) |

## Notes

- **Probe-run epochs.** The probe runs record `epoch:eeb1f1ea30401d30` (A′1) and `epoch:57bab3a1aef689ec` (A′2); the
  stream dry run gives `epoch:1b355298b11393c0`. The identities differ only in `roles`: a probe run lists the roles it
  uses (`program_sub`; A′2 also `probe_writer`), a stream all roles. `harness_sha256`, `plugin_sha256`, the OpenCode
  binary and version, the toolchain, the sandbox and the assessment protocol are identical, so the code is the same.
  A′3's evaluations list all roles (as Stage A's did) and must match the stream's epoch.
