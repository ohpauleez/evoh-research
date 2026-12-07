# Data: what is archived, what was removed (2026-12-06)

Everything raw that is useful is in four archives, each verified by extracting it and comparing it
file by file with the working copy. The working copies stay on disk, git-ignored, for further work.

| Archive | Contents | Size | Files |
|---|---|---:|---:|
| `tasks.tar.bz2` | All 89 new task bundles (21 reverse-applied fixes, 59 fault-injected, 9 log/profiling) plus `registry.jsonl`, `screen.jsonl`, `rejected.jsonl` | 37 MB | 28,669 |
| `studies/calibration-1.tar.bz2` | 48 stock calibration runs (reverse-applied fixes, log/profiling) | 56 MB | 1,659 |
| `studies/calibration-fault.tar.bz2` | 110 stock calibration runs (fault-injected tasks) | 115 MB | 3,653 |
| `studies/calibration-logprof-low.tar.bz2` | 18 stock runs at Luna `#low` (log/profiling headroom check) | 8 MB | 552 |

Phase 4 studies (archived the same way after the 6-hour run):

| Archive | Contents | Size | Files |
|---|---|---:|---:|
| `studies/experience.tar.bz2` | Experience 2×2: 168 valid runs, the learning stores (`arms/`), and the 84 flawed first learning-arm runs (`flawed-relative-store-path/`, kept as the empty-store control, provider traffic removed) | 304 MB | 9,237 |
| `studies/rqa1.tar.bz2` | RQ-A1: 105 runs (5 visibility arms × 21 tasks) | 197 MB | 3,937 |
| `studies/rqa2.tar.bz2` | RQ-A2: 54 runs (3 arms × 9 log/profiling tasks) | 49 MB | 1,887 |

Phase 4 data went from 17.4 GB to 797 MB on disk (550 MB archived): 411 workspaces verified and
deleted, 4,918 full request bodies (1,273 MB) summarized into `request_composition.json`, and the
flawed runs' provider traffic (150 MB) removed. The flawed runs were moved after they ran, so
`archive_flawed_runs.py` verified each one's `workspace.patch` against its moved workspace first
(84 of 84).

Phase 4b pilot and the new tasks (2026-12-07, archived the same way):

| Archive | Contents | Size | Files |
|---|---|---:|---:|
| `tasks-addendum-2026-12-07.tar.bz2` | The 2 harder log/profiling task bundles (`log-two-defects-rare`, `profile-adapter-cache-lookup`, nested `.git` stripped) and the updated `registry.jsonl`; extract after `tasks.tar.bz2` | 1.1 MB | 647 |
| `p4b_pilot/pilot-runs.tar.bz2` | The pilot's 4 study directories (`rqa1`, `experience`, `rqa2`, `rqa2_existing`; 47 runs) | 90 MB | 1,942 |

The pilot went from 2.1 GB to 128 MB on disk: 47 workspaces verified and deleted, 508 full request
bodies (118 MB) summarized into `request_composition.json`. `supply/logprof_summary.json` keeps the
original 13-template supply summary; the 2-template run is in `supply/logprof_summary_2026-12-07_hard.json`.

Extract in place (from `work/evoh-p-track/`): `tar -xjf tasks.tar.bz2`, and
`(cd studies && tar -xjf calibration-1.tar.bz2)` and so on. Each study's top-level summaries
(`study_report.json` with bands, `progress.jsonl` with per-run metrics, `stream_report.json`,
`ARCHIVE.json`, `CAPTURES_SUMMARY.json`) are also tracked unarchived.

## What a run keeps

Per run (in the study archives): the event stream (`episode/stdout.jsonl`), trajectory, task
brief, T0 assessment and checks, T0 and hidden-evaluation logs, `deliverable.diff`, an exact
`workspace.patch` (with `workspace_reconstruction.json`), the sidecar data (`evoh/`), replay
fixtures (`episode/replay_rules.json.xz`, zero-spend replay through the gateway), and the OpenCode
state in archived form: session tables (`session-export.jsonl.xz`), the capture log
(`gateway-captures.jsonl.xz`), response bodies, and `request_composition.json`. The harness reads
all of these (`core/artifacts.py`); a rebuilt candidate, a Belief replay and the replay fixtures were
checked on the archived form.

## What was removed, and why

| Removed | Size | Why | What remains instead |
|---|---:|---|---|
| Executor workspace copy per run (176) | ≈ 18 MB each, about 3.2 GB | Rebuildable: task start state + `workspace.patch` reproduced every tree exactly (176 of 176 verified before deletion) | `workspace.patch`, `workspace_reconstruction.json` |
| Private Maven repositories per run | small | Empty (the answer-free repository is a read-only tail) | — |
| OpenCode databases and caches per run | most of the ≈ 2.4 GB that state archiving saved | The database held the seeded provider credential (scrubbed at run end) and duplicates the session tables; caches are rebuildable | `session-export.jsonl.xz` (session, message and part tables only); server passwords redacted; captures xz-compressed |
| Full provider request bodies (`captures/bodies/http.request-*`, 703 files) | 166 MB | Each request repeats the conversation so far (quadratic growth); the calibration studies use none of them | `request_composition.json` per run: input composition computed from the full body, model, variant, size and SHA-256 of each removed body |
| Nested `.git` of the 89 task bundles | part of 265 MB | Single `base` commit each; the harness recreates it when copying a workspace | — |
| `supply/fault_prompts/` and `fault_dryrun_summary.json` | 0.5 MB | 40 prompts of the offline dry run, superseded by the live run; prompts are rebuilt deterministically from the targets | `fault_replies.jsonl` (every paid reply), `fault_candidates.jsonl` |
| `supply/head_baseline/` | 0.2 MB | Rebuildable T0 baseline cache for HEAD | HEAD's one failing test is recorded in every task's `validation_summary` |
| Scratch under `/tmp/opencode` | — | Probe scripts, dry runs, killed-run temp directories and throwaway secrets from this work | — |

Totals: the calibration studies went from 6.8 GB to 275 MB on disk (179 MB archived); the task pool
from 597 MB to 332 MB on disk (37 MB archived). Secret scans after archiving found no credential or
server password.

## Provenance scripts

- `archive_cleanup.py`: a copy of `work/evoh-a-pilot/archive_cleanup.py` (unchanged logic), applied
  once with the command in its header. `studies/*/ARCHIVE.json` record every action.
- `summarize_captures.py`: applied after it (twice); `studies/*/CAPTURES_SUMMARY.json` record it.
- `archive_flawed_runs.py`: applied once before the Phase 4 cleanup (moved, flawed learning-arm runs).

Neither is part of the harness.
