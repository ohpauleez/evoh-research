# Data: what is archived, where, and what was removed

The study data uses zstd archives (plain `zstd -d` and `tar --zstd` read them).
The 2026-12-17 sanitized derivatives use level 10; the original exports used level 19, `--long=27`.
The task bundles are committed; the study runs are GitHub Release assets
(release `data-2026-12-07` of `ohpauleez/evoh-research`), listed with SHA-256 in
[`scripts/data_manifest.json`](../../scripts/data_manifest.json). Each archive was verified by extracting
it and comparing it file by file with its source.

**Public-data revision, 2026-12-17:** account/transport headers and host-specific paths are removed
from public capture derivatives. Historical measurements are not re-measured. Exact revised sizes
and hashes are in the current manifest; the size table below describes the original export.
See [publication privacy](../../docs/publication-privacy.md). Existing extracted data must be
replaced using a fresh destination, because extraction deliberately skips existing files.

| Archive | Where | Contents | Size | Files |
|---|---|---|---:|---:|
| `tasks-dev.tar.zst` | repository | 70 task bundles: every P-track task except HOLDOUT/VAULT (DEV, screen-ineligible, and the 2 harder log/profiling tasks of 2026-12-07), plus `registry.jsonl`, `screen.jsonl` and `rejected.jsonl` without the held-out rows. Each bundle's `hidden_eval_logs/` holds the hidden-evaluation logs of every study run on it (calibration, Phase 4, Phase 4b pilot; see below) | 1.6 MB | 23,110 |
| `heldout.tar.zst` | repository | The 21 HOLDOUT and VAULT bundles with their hidden tests and reference fixes, the complete `registry.jsonl`, `screen.jsonl` and `rejected.jsonl`, and `supply/heldout/`: their rows of the fault-injection supply logs | 0.6 MB | 6,655 |
| `studies/calibration-1.tar.zst` | release | 48 stock calibration runs (reverse-applied fixes, log/profiling) | 55 MB | 1,659 |
| `studies/calibration-fault.tar.zst` | release | 110 stock calibration runs (fault-injected tasks) | 114 MB | 3,653 |
| `studies/calibration-logprof-low.tar.zst` | release | 18 stock runs at Luna `#low` (log/profiling headroom check) | 7 MB | 552 |
| `studies/experience.tar.zst` | release | Experience 2×2: 168 valid runs, the learning stores (`arms/`), and the 84 flawed first learning-arm runs (`flawed-relative-store-path/`, kept as the empty-store control, provider traffic removed) | 302 MB | 9,237 |
| `studies/rqa1.tar.zst` | release | RQ-A1: 105 runs (5 visibility arms × 21 tasks) | 198 MB | 3,937 |
| `studies/rqa2.tar.zst` | release | RQ-A2: 54 runs (3 arms × 9 log/profiling tasks) | 49 MB | 1,887 |
| `p4b_pilot/pilot-runs.tar.zst` | release | The Phase 4b pilot's 4 study directories (`rqa1`, `experience`, `rqa2`, `rqa2_existing`; 47 runs) | 90 MB | 1,942 |

Get and extract them with [`scripts/fetch_data.py`](../../scripts/fetch_data.py)
(`tasks [--heldout]`, `fetch <asset> --extract`), or by hand, from `work/evoh-p-track/`:
`tar --zstd -xf tasks-dev.tar.zst`, then, only if needed, `tar --zstd -xf heldout.tar.zst` (after the
DEV archive, so its complete registry files replace the filtered ones), and
`(cd studies && tar --zstd --skip-old-files -xf calibration-1.tar.zst)` and so on for fetched run
archives. Each study's top-level summaries (`study_report.json` with bands, `progress.jsonl` with
per-run metrics, `stream_report.json`, `analysis.json`, `ARCHIVE.json`, `CAPTURES_SUMMARY.json`, the
learning stores) are tracked unarchived; `--skip-old-files` keeps them as committed.

**Hidden-evaluation logs** are written next to each task's hidden tests (`tasks/<id>/hidden_eval_logs/`),
never into run folders, so they are in the task archives, not the study archives. The logs of the
Phase 4 studies, the Phase 4b pilot and the two new tasks (441 files) were added to
`tasks-dev.tar.zst` on 2026-12-07 (`refresh_tasks_dev_archive.py`). Log names carry the run label, and
the experience study's `stock` arm reused the calibration's labels (`stock-r0`, `stock-r1`): where a
later run overwrote a log with different content (3 logs), the earlier version is kept in
`hidden_eval_logs/superseded/`. No HOLDOUT/VAULT task had a hidden evaluation after calibration.

**HOLDOUT and VAULT** (`assignment/manifest.json`): their bundles are only in `heldout.tar.zst`, so a
scan of the repository does not read their hidden tests and reference fixes. Extract them only to
evaluate on them, never where a model or agent under development can read them, and prefer models
released before the repository became public. The calibration archives contain stock runs on these
tasks (calibration preceded the assignment freeze), including their hidden-evaluation logs.

**Until 2026-12-07** the same data was committed as `*.tar.bz2` (the tasks as `tasks.tar.bz2` plus
`tasks-addendum-2026-12-07.tar.bz2`). The public history rewrite re-compressed them (identical tar
streams), split the tasks into DEV and held-out archives, and moved the run archives to the release:
[`../history-rewrite-2026-12-07/`](../history-rewrite-2026-12-07/README.md).

Cleanup record: Phase 4 data went from 17.4 GB to 797 MB on disk (550 MB archived): 411 workspaces
verified and deleted, 4,918 full request bodies (1,273 MB) summarized into
`request_composition.json`, and the flawed runs' provider traffic (150 MB) removed. The flawed runs
were moved after they ran, so `archive_flawed_runs.py` verified each one's `workspace.patch` against
its moved workspace first (84 of 84). The Phase 4b pilot went from 2.1 GB to 128 MB on disk: 47
workspaces verified and deleted, 508 full request bodies (118 MB) summarized.
`supply/logprof_summary.json` keeps the original 13-template supply summary; the 2-template run of
2026-12-07 is in `supply/logprof_summary_2026-12-07_hard.json`.

## What a run keeps

Per run (in the study archives): the event stream (`episode/stdout.jsonl`), trajectory, task
brief, T0 assessment and checks, T0 logs (hidden-evaluation logs are in the task archives, above), `deliverable.diff`, an exact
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
| `supply/fault_prompts/` and `fault_dryrun_summary.json` | 0.5 MB | 40 prompts of the offline dry run, superseded by the live run; prompts are rebuilt deterministically from the targets | `fault_replies.jsonl` (every paid reply), `fault_candidates.jsonl` (their HOLDOUT/VAULT rows in `heldout.tar.zst` since 2026-12-07) |
| `supply/head_baseline/` | 0.2 MB | Rebuildable T0 baseline cache for HEAD | HEAD's one failing test is recorded in every task's `validation_summary` |
| Scratch under `${TMP_ROOT} | — | Probe scripts, dry runs, killed-run temp directories and throwaway secrets from this work | — |

Totals: the calibration studies went from 6.8 GB to 275 MB on disk (179 MB archived); the task pool
from 597 MB to 332 MB on disk (37 MB archived). Secret scans after archiving found no credential or
server password.

## Provenance scripts

- `archive_cleanup.py`: a copy of `work/evoh-a-pilot/archive_cleanup.py` (unchanged logic), applied
  once with the command in its header. `studies/*/ARCHIVE.json` record every action.
- `summarize_captures.py`: applied after it (twice); `studies/*/CAPTURES_SUMMARY.json` record it.
- `archive_flawed_runs.py`: applied once before the Phase 4 cleanup (moved, flawed learning-arm runs).
- `refresh_tasks_dev_archive.py`: applied once (2026-12-07) to add the later hidden-evaluation logs to
  `tasks-dev.tar.zst`.

None of them is part of the harness.
