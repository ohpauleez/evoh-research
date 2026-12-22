# Data: what is archived, where, and what was removed

The study data uses zstd archives (plain `zstd -d` and `tar --zstd` read them).
The 2026-12-17 sanitized derivatives use level 10; the original exports used level 19, `--long=27`.
The task bundles are committed; the live studies' runs are GitHub Release assets, listed with
SHA-256 in [`scripts/data_manifest.json`](../../scripts/data_manifest.json). Each archive was verified by
extracting it and comparing it file by file (SHA-256) with its source.

**Public-data revision, 2026-12-17:** account/transport headers and host-specific paths are removed
from public capture derivatives. Historical measurements are not re-measured. Exact revised sizes
and hashes are in the current manifest; the size table below describes the original export.
See [publication privacy](../../docs/publication-privacy.md). Existing extracted data must be
replaced using a fresh destination, because extraction deliberately skips existing files.

| Archive | Where | Contents | Size | Files |
|---|---|---|---:|---:|
| `tasks.tar.zst` | repository | The Phase 1 task bundles: 2 composed Gson tasks (constituents all DEV) with their hidden tests and reference fixes, and the 6 VEK bundles with their evaluator inputs | 0.4 MB | 708 |
| `lid-eval/pool.tar.zst` | repository | The LID evaluation's sealed prospective pool (held-out): the confirmatory panel (45 single faults, 14 pairs, 5 triples) and the pilot panel (15 singles, 4 pairs, 2 triples); manifest `lid-eval/assignment/pool-manifest.json` | 1.6 MB | 26,889 |
| `lid-eval/probe-pool.tar.zst` | repository | The LID evaluation's probe-only panel (held-out): 40 single faults and 19 disjoint pairs; manifest `lid-eval/assignment/probe-pool-manifest.json` (an addendum of the pool) | 1.2 MB | 18,677 |
| `lid-eval/tasks/dev-composites/dev-composites.tar.zst` | repository | The LID evaluation's 10 DEV composites (two-fault composites of DEV primitives, evaluation-only); index `dev-composites.json` | 0.6 MB | 3,198 |
| `live-qual-20261209.tar.zst` | release | The L2 live checks of 2026-12-09 ([report](live-qual-20261209/README.md)): the Phase 6 C10 runs and the Phase 8 two-block stream, complete | 28.8 MB | 2,444 |
| `live-lifecycle-20261210.tar.zst` | release | The lifecycle evaluation of 2026-12-10 ([report](live-lifecycle-20261210/README.md)): the C11 matrix, every stream (`stream-r`, `stream-f`, `stream-r2`, `stream-f2`, `stream-f3`, `stream-f4`), the improver check and the reflector checks, complete | 204.6 MB | 12,830 |
| `b1-l3-20261211.tar.zst` | release | Step 7, B1 v2 on the 9 recorded analyses ([report](b1-l3-20261211/README.md)), complete | 10.1 MB | 251 |
| `b1-l3-20261211-r2.tar.zst` | release | Step 7's second run, after the B1 follow-ups ([report](b1-l3-20261211-r2/README.md)), complete | 7.7 MB | 217 |
| `opus-replay-20261211.tar.zst` | release | Step 8, the paired Opus `#high` against `#xhigh` stage replay ([report](opus-replay-20261211/README.md)), complete | 49.7 MB | 1,496 |
| `live-check-20261211.tar.zst` | release | Step 9, the 2-block live check of Steps 2–5 ([report](live-check-20261211/README.md)), complete | 94.1 MB | 3,911 |

Get and extract them with [`scripts/fetch_data.py`](../../scripts/fetch_data.py) (`fetch <asset> --extract`), or
by hand from `work/evoh-b/`: `tar --zstd -xf tasks.tar.zst`, and, for fetched study archives,
`tar --zstd --skip-old-files -xf live-lifecycle-20261210.tar.zst`. `--skip-old-files` keeps the tracked files as
committed.

**Tracked unarchived** (also inside the study archives):
- the reports (`README.md`, `lifecycle_report.*`), CLI logs, `ARCHIVE.json` and `CAPTURES_SUMMARY.json`;
- per stream: `stream.json` (definition and identity), `stream_report.json`, `ledger.jsonl` (every reservation
  and cost), `blocks/<block>/snapshot.json`, `blocks/<block>/staging/` (each task's staged record),
  `blocks/<block>/decisions.jsonl` (journaled commit-time model decisions), `seed_improver/` and every published
  state version `state/vNNNN/` (archive, experience bank, improver library, learners, fitness, commit summary);
- per live check: its report, ledger and staged records;
- per B1 measurement (`b1-l3-*`): `b1_l3.json`, `b1_l3.md` and, per analysis, `report.json`, `report.md`,
  `result.json`, `ledger.jsonl` and `turns/` (every root turn and the root's raw answer);
- the Opus replay (`opus-replay-*`): `opus_replay.json`, `opus_replay.md`, `ledger.jsonl`, and each stage's
  `result.json` and `session.json`;
- the offline L3 results (`fitness/`, `p15/`, `lid/`, `visibility_offline/`, `scoreboard/`, `reports/`).

**Only in the study archives:** each stream's raw runs (`blocks/<block>/work/`: executor runs, editor contexts
and audits, B1 turns, ablation and re-execution runs), its candidate-independent test caches (`cit/`), the
block-end role gateway (`commit_roles/`), the live checks' runs (`runs/`), and the reflector checks' gateway state.
The B1 measurements' gateway state (`gw/`) is archive-only too, and so are the Opus replay's rolls (`runs/`,
`staging/`), its editor contexts and sessions (`stages/*/context/`, `stages/*/editor_audit/`) and its rebuilt stage
inputs (`tasks/`).

**Study specs and research configuration** (tracked): each measurement's `spec.json` (`b1-l3-20261211/`,
`opus-replay-20261211/`, `live-lifecycle-20261210/c11-spec.json`, `assignment/composed-pairs.json`) holds the
study-specific content its harness reads; [`evoh-research.toml`](evoh-research.toml) lists the task roots, split
manifests, toolchain, recorded fitness version, registry roots and probe evaluations that research streams use
(`evoh stream --config work/evoh-b/evoh-research.toml`).

**Held-out exposure record.** [`assignment/heldout-exposure.json`](assignment/heldout-exposure.json) lists held-out
tasks exposed outside an evaluation. On 2026-12-14 an exploration agent opened VAULT task `gson-fault-003d22c90f`
(group `grp-27875839ecfc`) before checking its split and read its brief, metadata and the first 20 lines of its
reference fix; nothing derived from it entered the harness. The group is flagged: `ExposureLedger(flagged_groups=
load_heldout_exposure_flags(...))` refuses it as VAULT. The extracted held-out bundles stay in place (operator
decision); every harness path routes by manifest before reading a bundle.

The tests that read recorded live data skip when the study archives are not extracted
(`tests/test_live_findings.py`, `tests/test_c11_improver_lifecycle.py`).

## LID evaluation (Stage B, closed 2026-12-22): tasks kept, results not kept

Only the tasks are kept for future testing and evaluation: the three archives above with their manifests, the
DEV-composites index and routing addendum, and the exposure log `lid-eval/assignment/exposures.jsonl` (which held-out
groups served which evaluation ids). The evaluation's result data (evaluation and probe rows, labels, analysis inputs,
run directories and the streams' records) were deleted after the final analysis; the written findings and the
content-free result summaries stay in `lid-eval/results/stage-b/`.

The two pools are held-out material. Extract them only to evaluate, into a private directory outside the repository,
with `evoh pool verify --extract-to` (`scripts/fetch_data.py tasks --heldout` verifies them but does not extract them):

```
evoh pool verify --manifest work/evoh-b/lid-eval/assignment/pool-manifest.json \
  --archive work/evoh-b/lid-eval/pool.tar.zst --extract-to <private dir>
evoh pool verify --manifest work/evoh-b/lid-eval/assignment/probe-pool-manifest.json \
  --archive work/evoh-b/lid-eval/probe-pool.tar.zst --base-manifest work/evoh-b/lid-eval/assignment/pool-manifest.json \
  --extract-to <private dir>
```

**Public re-seal (2026-12-22).** The pools and the DEV composites were sealed with operator paths in their bundle
metadata (`task_meta.json`). Before publication those paths were replaced by logical roots; task content (the start
workspace, the hidden tests and patches, the briefs) and every member header are byte-identical. The archives were
rebuilt with the pool's compression, and every row content digest, both manifest digests and the probe-only
manifest's link to the main pool were recomputed; `evoh pool verify` passes for both pools. The DEV-composites
index and routing addendum keep their as-built digests (the frozen analysis spec declares the addendum; the
digests are informational), and the re-seal record lists each DEV composite's public digest. The
original and the public digests are listed in
[`lid-eval/assignment/public-reseal-2026-12-22.json`](lid-eval/assignment/public-reseal-2026-12-22.json). Stage B's
records (pre-registration, frozen analysis spec, results) name the original digests. The frozen protocol inputs
keep their original bytes, so the freeze still verifies (`protocol/freeze.json` against the analysis code, spec and
thresholds): `protocol/lid_thresholds.json` and the re-qualification proposal it came from each keep one
temporary-directory provenance path, because their self-digests and the freeze hash cover it. The two superseded
checkpoint threshold proposals (`checkpoint/`, `checkpoint-a-prime/`) were path-normalized and re-digested.

## Task-archive repair (2026-12-22)

The 2026-12-17 public-data revision path-normalized whole task archives, task content included. Its share-path rule
read Java string escapes (`"\\u123\u0664"`) as Windows share paths, so `JsonReaderTest.java` in the start workspace
of every committed task (and one hidden-test patch, `gson-7dd3383124/hidden/reference_tests.patch`) carried
`${HOST_PATH}` in place of Gson's escape tests, and one line no longer compiled; Gson's `ReleaseProcess.md` also had an
upstream example path rewritten. The four committed task archives (`evoh-p-track/tasks-dev.tar.zst`,
`evoh-p-track/heldout.tar.zst`, `evoh-a-pilot/tasks.tar.zst`, `tasks.tar.zst`) were rebuilt from their last
revisions before the revision (`058f264`; `5cdc014` for `tasks.tar.zst`) with the fixed normalizer: each differs from
its 2026-12-17 version only in the restored task-content members, and every task-content file is byte-identical to the
bundles the studies ran on. The normalizer now never rewrites a bundle's task content (`workspace/`, `hidden/`, the
briefs), does not take a single-character or Unicode-escape "server" for a share path, and ends a path at a backtick
(`scripts/normalize_recorded_paths.py`, `scripts/publication_privacy.py`; regression tests in `scripts/tests/`).
Existing extractions of the four archives made after 2026-12-17 should be replaced from a fresh extraction.

## Cleanup record ([`archive_cleanup.py`](archive_cleanup.py), applied on 2026-12-11)

| | `live-qual-20261209` | `live-lifecycle-20261210` | `b1-l3-20261211` | `b1-l3-20261211-r2` | `opus-replay-20261211` | `live-check-20261211` |
|---|---:|---:|---:|---:|---:|---:|
| Size before → after | 567 MB → 54 MB | 3,105 MB → 342 MB | 227 MB → 12 MB | 207 MB → 9 MB | 238 MB → 65 MB | 576 MB → 132 MB |
| Executor runs | 23 | 109 | 0 | 0 | 24 | 52 |
| … with a verified `workspace.patch` | 0 | 27 | — | — | 24 | 52 |
| OpenCode state roots archived | 19 | 125 | 9 | 9 | 30 | 67 |
| Start-state source copies removed (identical) | 14 (33 MB) | 68 (160 MB) | 0 | 0 | 6 (14 MB) | 10 (24 MB) |
| Maven `target/` directories removed | 2 (5 MB) | 13 (30 MB) | 0 | 0 | 0 | 3 (6 MB) |
| Files xz-compressed (verified round trip) | 202 (205 → 32 MB) | 1,470 (1,633 → 297 MB) | 94 (85 → 10 MB) | 71 (65 → 8 MB) | 345 (415 → 101 MB) | 652 (756 → 165 MB) |
| Full request bodies summarized and removed | 104 of 359 requests | 821 of 2,404 requests | 0 of 91 | 0 of 67 | 219 of 615 | 401 of 1,190 |
| Secret-scan hits after cleanup | 0 | 0 | 0 | 0 | 0 | 0 |

The 2026-12-11 studies were cleaned while their executor workspaces (under `${TMP_ROOT}/evoh-ws/`) still existed,
so every executor run has a verified `workspace.patch`.

## What a run keeps

Per executor run (in the study archives): the event stream (`episode/stdout.jsonl`), trajectory, task brief, T0
assessment and checks, `deliverable.diff` (what the loop saw), `workspace_reconstruction.json`, the sidecar data
(`evoh/`: sessions, program calls, sub-call logs), and, where the run's OpenCode state survived, that state in
archived form: session tables (`session-export.jsonl.xz`), the capture log (`gateway-captures.jsonl.xz`),
response bodies, `request_composition.json` and replay fixtures (`replay_rules.json.xz`). Editor sessions keep
their mission, response, harvested tree and gateway state in the same archived form. The harness reads the
archived forms through `core/artifacts.py`.

## What was removed, and why

| Removed | Why | What remains instead |
|---|---|---|
| OpenCode databases (`opencode.db*`, 1.8 GB) and package caches | The databases had held the seeded provider credential (scrubbed after every run, and after the 2026-12-10 crash; 0 rows remained) and duplicate the session tables; caches are rebuildable | `session-export.jsonl.xz` (session, message and part tables only); server passwords redacted |
| Full provider request bodies (925) | Each repeats the conversation so far (quadratic growth) | `request_composition.json` per capture directory: input composition computed from the full body, model, variant, size and SHA-256 of each removed body; the capture log keeps bodies up to the capture limit |
| `source/` copies in editor, selector and probe-writer contexts (82) | Identical, file by file, to the task's start state | `SOURCE_REMOVED.json` (task, file count, tree digest) |
| Maven `target/` directories (15) | Build output | — |

**Not recoverable.** Executor workspaces and executor OpenCode state lived under `${TMP_ROOT}/evoh-ws/` (outside
the repository by design). They were lost for every run before the host-session crash of 2026-12-10, when `/tmp`
was reset: the 23 runs of 2026-12-09 and 82 of 2026-12-10. Their `deliverable.diff`, event streams and sidecar
data are kept. The 27 later runs keep a verified `workspace.patch` and their executor state.
