# Work item: full parallel track (P1–P3), before the B baseline

Plan: [`full-p-plan.md`](../../full-p-plan.md). Design: [`docs/evoh_prototypeA_rev2.md`](../../docs/evoh_prototypeA_rev2.md).
Code: [`prototypes/evoh-a/`](../../prototypes/evoh-a/).

## Operator decisions (2026-12-05)

| Topic | Decision |
|---|---|
| Session scope | Build Phases 0–3 with zero-spend verification; run only cheap live Phase 0 checks (≈ $2–5); then pause for review before the ≈ $70 of Phase 4 studies. |
| §13.1 daily background cap | $1/day for distillation; `rlm_query` billed to the session with a per-session cap. |
| §13.2 completion rule | Capture at session end, or after 30 minutes idle. |
| §13.3 C12 | Telemetry only; enforcement deferred until LID data sets the numbers. |
| §13.4 compaction arm | Kept in RQ-A1; first to cut if time runs short. |
| Tool downloads | JBMC, SpotBugs + Find-Security-Bugs, Animal Sniffer signatures: exact versions, separate tool cache (`.opencode/tooling/evoh-p3/`, git-ignored), hashes in [`tooling/manifest.json`](tooling/manifest.json). The answer-free Maven repository is never modified. |
| Daily install | Instructions and a short getting-started guide in `prototypes/evoh-a/`; the operator installs into their own repositories. |
| Assignment secret | `~/.config/evoh/assignment.secret`, owner-only; only its SHA-256 is committed. Custody is detective. |
| Commits | Made by the operator. |

## Operator decisions (2026-12-06)

| Topic | Decision |
|---|---|
| Live spend | Approved for supply and calibration (≈ $27) and the Phase 4 studies (≈ $70). |
| Experience-loop design | **2×2 factorial**: stock, views only (hybrid), memory + experience, views + experience; each learning arm learns only from its own runs. It contains the plan's comparison (stock vs `evoh-memory`). `evoh-memory` gains `evoh_recall` and `evoh_note`; `recall` searches the session's memory source (the experience store in controlled runs, the repository's own lessons in daily use). |
| Log/profiling stratum | Entirely DEV (RQ-A2 only; the B plan does not draw on it). Recorded in the manifest. |
| Earlier pilot and author-study tasks | Forced to DEV: their hidden outcomes already informed decisions, so they cannot be clean HOLDOUT or VAULT. Recorded in the manifest. |
| Fault injection | 10-target live pilot to measure keep rate and cost; then scale to about 45 validated tasks if the keep rate is at least 20%. |
| Commit point | Supply, calibration and the assignment freeze run first; then pause for the operator to commit (and archive `tasks/`) before the Phase 4 studies. |
| Assignment sizes | HOLDOUT 12 groups (6 latest reverse-applied fixes + 6 keyed fault groups), VAULT 8 keyed fault groups. |
| RQ-A2 | Run as planned, although the log/profiling tasks are at ceiling on pass rate (all 9 solved 2/2 at `#medium` and `#low`): estimates of steps, tokens, wall time and cost. |
| Data | Archive the useful raw data, summarize and remove the rest (`DATA.md`); the operator commits. |
| Phase 4 length | One 6-hour window: experience 2×2 with 2 replicates, RQ-A1 5 arms × 1 replicate, RQ-A2 3 arms × 2 replicates, no `#xhigh` checks; hard stop at 6 h, order experience → RQ-A1 → RQ-A2. The rest becomes the work item "Phase 4b: extended studies" (`studies/PROTOCOL.md`). |

## Architecture decisions

- **Plugin = thin, deterministic edge; Python core = authority.** The OpenCode plugin (TypeScript)
  observes, renders and forwards. Belief/Progress logic, the store, retrieval, redaction,
  capture and distillation stay in Python, served by a per-location **sidecar** process
  (`evoh sidecar`, JSON lines over stdio) that the plugin starts lazily. Stock and observe-only
  sessions never need the sidecar on the model-call path.
- **Per-session profiles.** Tools are registered once (`codemode: false`, so they never enter the
  Code Mode catalog text); the `context` hook removes evoh tools and adds no system parts for
  sessions whose profile does not include them. `stock` therefore reduces to observe-only (P6).
- **Toggles without a model turn.** Server-side plugin commands and RPC methods change state; the
  plugin's TUI part adds `/evoh-status`, `/evoh-capture`, `/evoh-profile` with toasts. The CLI
  (`evoh daily …`) is the fallback.
- **Data** lives in `~/.local/share/evoh/repos/<repo-key>/` (owner-only). A repository holds only
  `.opencode/opencode.json` plugin configuration and `.evoh/config.toml`.
- **T1 workers** share one contract (`core/t1_base.py`): read-only base and candidate workspaces,
  a shared `BuildCache`, freshness-bound `SignalRecord`s.

## Layout

| Path | Holds |
|---|---|
| `qualification/` | Phase 0 OpenCode v2.4.4 qualification records (zero-spend spikes, two live checks) |
| `p1/` | P1 gate results, redaction corpus report |
| `p2/` | Belief-accuracy check (replay + re-execution) |
| `p3/` | Spike go/no-go records, worker costs, Gson fuzz costs, T1 calibration (`calibration/`) |
| `supply/` | Task supply reports, candidate logs, paid fault-injection replies, run logs |
| `tasks-dev.tar.zst`, `heldout.tar.zst` | All 91 task bundles: DEV and others, and the HOLDOUT/VAULT bundles kept compressed (`DATA.md`); `tasks/` is the git-ignored working copy |
| `assignment/` | Frozen DEV/HOLDOUT/VAULT manifest |
| `DATA.md` | What is archived where, what was removed and why |
| `archive_cleanup.py`, `summarize_captures.py`, `archive_flawed_runs.py`, `refresh_tasks_dev_archive.py` | One-off provenance scripts applied at archiving (not harness code) |
| `tooling/` | Pinned tool manifest (URLs, versions, SHA-256) for `.opencode/tooling/evoh-p3/` |
| `studies/` | `PROTOCOL.md`, `task_selection.json`; calibration and Phase 4 studies (run data as `<study>.tar.zst` release assets, plus tracked top-level summaries) |

## Status (2026-12-07): Phase 4b changes built and piloted

The three changes that come before Phase 4b (`full-p-plan.md` §6.1–6.3, §8.3) are built and checked
in a 30-minute live pilot (47 runs, about $4.10 with its offline learning check). Results:
`p4b_pilot/RESULTS.md`.
- **State after the history:** `hybrid` and `always_on` keep 0.91 and 0.94 of their input cached (control
  with Phase 4's placement: 0.62). Views now cost 1.5–1.8× `no_views`, down from 2.1–4.7×.
- **Learning:** a lesson writer aimed at the run's failure class, plus an admission gate. Admissions
  fall from 0.9–1.2 to 0.33–0.43 per task, and the lessons are failure-targeted with 0 task facts.
  The defect fixed along the way: lessons citing events without the `ev:` prefix were silently
  dropped, in Phase 4 too.
- **RQ-A2:** matched guidance, plus `tools.evoh.sources` (Code Mode scripts could not read files).
  Both tools are now used in 7 of 7 runs. On the new deep-profile task, plain Luna failed both runs,
  and both tools passed both.
- **Two harder log/profiling tasks** (DEV via `assignment/addendum-2026-12-07-logprof.json`): the
  deep-profile one is off ceiling; the two-defect log one is still at ceiling.

## Status (2026-12-06, late evening): Phase 4 (6-hour version) done

Phases 0–4 are complete in their 6-hour form. Results: `studies/RESULTS.md`. Data: `DATA.md`.
The rest of the Phase 4 design is the work item "Phase 4b" (Pending work, below).

**Phase 4 in short** (411 runs, $18.08):
- **RQ-A1:** no visibility arm improved the pass rate (21 tasks, intervals include 0). Rendering
  state into the system prompt defeats provider prompt caching (cached share 0.92 → 0.47–0.63),
  making views cost 2–5× per run; tools without rendered text cost 1.3×. Render state after the
  history instead.
- **Experience loop:** works as designed (lessons reach 64 of 64 later-block runs, 0 task facts,
  planted entries rejected) but brings **no benefit at this scale**: +0.07 (−0.05, +0.19) without
  views and −0.10 (−0.19, −0.02) with views. Against an empty-store control the lessons themselves
  give −0.07 to −0.10. A first run with a relative store path showed no lessons to any run; fixed
  and re-run.
- **RQ-A2:** pass rates at ceiling; `rlm_query` used in 6 of 18 runs and costs about $0.03 per run more;
  **the Code Mode arm never used Code Mode** (0 of 18 runs called `execute`).

### Live spend

| Item | Spend |
|---|---:|
| Phase 0 live checks (2026-12-05) | $0.02 |
| Fault injection: pilot attempts and scale-up (147 targets, 59 validated) | $13.27 (+ ≤ $0.1 unrecorded: one timed-out call) |
| Diagnostic probes (Kimi empty replies, concurrency, test-writer) | $0.38 |
| Calibration runs: 48 (reverse-applied fixes, log/profiling) + 18 (log/profiling at `#low`) + 110 (fault-injected) | $1.68 |
| T1 model workers (test-writer, reviewer) | $6.41 recorded (≤ $8.70 if failed calls were billed) |
| Phase 4 studies (411 runs, incl. $4.70 for the flawed first learning-arm run) | $18.08 |
| Phase 4b pilot (2026-12-07): 47 runs $1.78; offline learning check $0.72 + $1.50 spoiled by the citation defect + ≈ $0.10 diagnosis | ≈ $4.10 |
| **Total** | **≈ $44.0 recorded (≤ $46.4)** |

### Phase 0: qualification, supply, calibration, assignment

- All 7 qualification spikes pass (`qualification/qualification.json`); the two live checks
  passed (≈ $0.02).
- **Task supply** (`supply/report.md`): 21 reverse-applied fixes (15 screen-eligible), 9
  log/profiling tasks, **59 fault-injected tasks** (55 eligible; Kimi K3, keep rate 40%,
  ≈ $13.3). The B plan's ~60-task target is met (70 eligible from reverse-applied fixes plus fault
  injection). Fault injection needed several pipeline fixes, listed in the report notes.
- **Calibration** (2 stock Luna `#medium` runs per eligible new task, `studies/calibration-*`):
  - reverse-applied fixes: 6 hard (0/2), 2 mixed, 7 solved 2/2;
  - fault-injected: 6 hard, 4 mixed, 45 solved 2/2 (bands: 26 trivial, 23 band, 6 hard), so they
    skew easy, as the B plan anticipated;
  - **log/profiling: all 9 solved 2/2, also at `#low`.** RQ-A2 has no pass-rate headroom; it runs as
    planned and reports efficiency estimates (operator decision).
- **Assignment frozen** (`assignment/manifest.json`, manifest SHA `8776e31f…`, secret SHA
  `3e94ea43…`, secret owner-only at `~/.config/evoh/assignment.secret`, also used by daily splits;
  never regenerate it): 79 groups / 86 tasks. DEV 59 groups (65 tasks; includes the forced-DEV pilot
  and log/profiling tasks), **HOLDOUT 12** (6 latest reverse-applied fixes + 6 keyed fault groups,
  all band or hard), **VAULT 8** keyed fault groups (9 tasks). Same-method tasks are grouped across
  sources (one reverse-applied fix shares a group with three fault bugs). 13 screen-ineligible
  tasks are listed as excluded.

### P1: daily use

- Automated gates pass (`p1/p1_gates.json`): 30/30 opted-in sessions captured, 0/12 opted-out
  sessions captured, splits equal the keyed HMAC assignment and were recorded at capture, reset
  leaves no repository data, P6 holds, median added latency 20 ms (gate < 50 ms).
- Redaction (`p1/redaction_report.json`): 1,020 planted secrets of 82 types, **0 unredacted**;
  0.09 false-positive redactions per MB on 91 MB of benign text (one hard-coded test password).
- Install guide: `prototypes/evoh-a/INSTALL.md`. The TUI slash commands are typechecked but need
  an operator check in a real TUI. The week of daily use is the operator's.

### P2: executor extensions

- Belief accuracy (`p2/belief_check/belief_check.json`): every recorded run (126) is replayed on a
  real directory and its tree matches the run's recorded final workspace. At 60 sampled
  verification states the command is re-executed in a sandbox (fresh Surefire XML, exit codes):
  Belief matched in **101 of 101** conclusive checks (gate ≥ 95%). P14: every earlier Belief entry
  read `stale` after each of 437 replayed edits.
- Fixed on the way: the source fingerprint missed same-size edits inside one filesystem timestamp
  tick (182 of 199 in a stress test). Files modified during the session are now content-hashed.
- Experience loop: dry runs on real Gson tasks inject block-0 lessons into block-1 runs of the
  learning arm only. Planted exploit (4), stale (1) and task-fact (1) entries are all rejected.
- Studies (`evoh p-study rqa1|experience|rqa2`): 6-hour Phase 4 completed (411 runs, $18.08; see `studies/RESULTS.md`), followed by the 47-run Phase 4b pilot (`p4b_pilot/RESULTS.md`). Remaining full Phase 4b studies are superseded/deferred into `evoh-b` (`docs/evoh_prototypeB.md`).

### P3: T1 signals

- Workers: bytecode API/ABI delta with override completeness (matched the recorded
  `testOverrides` regression on all 126 runs: 8 caught, 0 false alarms), JaCoCo and PIT on changed
  lines, JFR delta, Animal Sniffer, SpotBugs, JBMC, Gson differential fuzzing, symptom probe,
  spec-checker, test-writer, cross-family reviewer. Dispatch logs purchases with propensities;
  routing writes `context/signals/<label>.md` for improvers.
- Spikes (`p3/spikes.md`): SpotBugs **go** (advisory, every run); JBMC **go** by its rule but of
  little use (7 of 14 methods timed out or crashed, 0 findings), so opt-in only.
- Test-writer validity gates verified at zero spend on a recorded run (compile, base/candidate
  behaviour, ≥ 1 killed mutant on changed lines; one repair round on compile errors).
- Calibration over 172 labelled runs (126 recorded + 46 new; `p3/calibration/README.md`): **every
  T1 signal is advisory**; T0 stays the only gate. Most hidden failures that pass T0 are incomplete
  fixes, which change analyzers cannot see. PIT caught all 3 hidden regressions. JFR repeat
  agreement is 0.75. "No fuzz delta" predicts a hidden failure (AUC 0.64 among T0-passed runs).
- **Test-writer validity ≥ 50% on bug tasks: met.** 90% of generated tests valid (75% under the
  strict mutant gate); 67% of runs (52% strict) have a valid bug-reproducing test.
- Reviewer (Kimi K3 `#max`): 41 reviews, $0.14 and 221 s each on average; 5 of 46 runs failed on an
  OpenCode 503 after about 20 minutes. Precision needs the operator's hand audit
  (`p3/calibration/reviewer_audit_sample.jsonl`).
- Draft: `prototypes/evoh-a/policies/assessment_v3_draft.toml` (v2 remains the default). Freezing
  v3.0 waits for the reviewer audit.
- Not done: the reviewer precision hand audit (operator), then the v3.0 freeze; optionally, T1
  workers on the 110 fault-task calibration runs (≈ 2–3 h, ≈ $5).

## Pending work

- **Phase 4b: extended studies** (later, during research): RQ-A1 second replicate, `state_compaction`
  arm and `#xhigh` check; a much longer experience stream (about 50 DEV tasks, about 10 blocks, 3
  replicates); RQ-A2 `#xhigh` check and harder log/profiling tasks; T1 workers on the fault-task
  calibration runs. Details in `studies/PROTOCOL.md` and `full-p-plan.md` §8.3 (about $43, awaiting
  approval). The three changes that come first are built and piloted (`p4b_pilot/RESULTS.md`).
  Still to do first: move study workspaces outside the repository (the executor currently loads this
  repository's `.opencode` skills and references; plan §8.3); make the two-defect log task's second
  symptom harder to spot; consider matching lessons by meaning to merge restatements.
- Reviewer precision hand audit (`p3/calibration/reviewer_audit_sample.jsonl`), then the assessment
  v3.0 freeze.
- One week of daily use (P1), with session cards in the notebook.

