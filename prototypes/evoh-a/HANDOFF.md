# EvoH Prototype A — Engineer Handoff Notes

**Date:** 2026-12-05
**Pinned host:** OpenCode `v2.4.4`; JDK 21 (`/usr/lib/jvm/java-21-openjdk-amd64`); Maven 3.9.11 with the
answer-free offline repository used as a read-only tail (`-Dmaven.repo.local.tail`).
**Design:** [`docs/evoh_prototypeA_rev2.md`](../../docs/evoh_prototypeA_rev2.md). Earlier review:
[`followup_review.md`](../../followup_review.md).

> **Reporting discipline.** "Verified live" means exercised with real provider calls in the
> 2026-12-04/05 runs. "Verified (zero spend)" means exercised by tests or dry runs with real
> OpenCode, Maven and replayed model responses. Anything else is "code only". Stage acceptance
> gates in §17.2 are experimental results; except where stated, none has been run.

## 1. Where things stand

The Stage 2 path is real and has run live end to end three times:
mined Gson task → screen → isolated executor workspace → OpenCode executor (Luna) → T0 assessment
v2 → isolated, test-granular hidden evaluation → faithful Harness2 recursion with B1, B2 and B3
hooked into the live loop.

| Run | Spend | Write-up |
|---|---:|---|
| First pilot, 1 task | $17.42 | [`live-20261204T203721Z/ANALYSIS.md`](../../work/evoh-a-pilot/live-20261204T203721Z/ANALYSIS.md) |
| Author study, 3 tasks (Opus vs Sol; same-facts retry, ablations, Kimi judge) | $37.77 | [`author-study-20261204T230000Z/ANALYSIS.md`](../../work/evoh-a-pilot/author-study-20261204T230000Z/ANALYSIS.md) |
| Follow-up: B1 re-run, lean author study on 2 new tasks, symptom probe | $31.19 (+ ≤ $0.60 est.) | [`author-study-lean-20261205T112951Z/ANALYSIS.md`](../../work/evoh-a-pilot/author-study-lean-20261205T112951Z/ANALYSIS.md) |

Headline findings:

1. **The harness decides the executor's outcome.** With a fixed harness, Luna `#medium` is nearly
   deterministic: replicates of one composed harness agreed on the fail-to-pass result in 10 of 10
   (task, arm) cells. Stock runs split.
2. **Opus 5.5 xhigh is the better author over 4 valid tasks.**
   - Opus's composed harness was good (best hidden fail-to-pass result and T0 pass) in 12 of 12
     runs, on every task; on `c616243d1d`, 1 of its 3 runs also regressed another hidden test. Sol 6.1 high's in 6 of 12: tied on the 2 newer tasks, harmful on the first 2. Stock: 2 of
     8.
   - Sol authors about 5× cheaper: $5.79 vs $29.59 over 5 tasks.
   - The effective sample is 4 tasks × 1 authoring session per author.
3. **Hindsight vs procedure.**
   - Opus's harness matched or beat every §16.2 same-facts retry on all 4 tasks.
   - On `gson-2bc8b5ea5b`, both authors' harnesses avoided a real regression that every stock run and
     every facts-only retry introduced: the first evidence of procedure value beyond hindsight.
   - On the other 3 tasks, the best harness only tied the best facts-only retry.
4. **Selection.**
   - The label-free selector chose a worse run in 3 of 7 informative decisions.
   - A symptom-reproduction **probe gate** fixes the decisions where the brief pins the behavior. It
     can't help where the brief is genuinely ambiguous.
   - Feeding probe results to the selector as evidence did *not* help (3 of 7 with corrected probes).
5. **B1 now completes its loop** (9 of 9 final answers, from 0 of 9) after four fixes, but its
   analysis is still shallow and 5 of 9 analyses hit the sub-call cap.
6. **The Kimi judge does not track outcomes** (first study): it preferred the better author but
   rated the harmful harness higher on correctness.

## 2. Stage status

| Stage | Code status | Evidence | Acceptance (§17.2) |
|---|---|---|---|
| 0A gateway, v2.4.4 | Private services, exact-input `generate`, fail-closed replay, V2 permission profiles, deterministic permission answering, replay export with full-body side files, ledger with cache and reasoning tokens | **Verified live** (all runs; replay fixtures complete) | Cost/latency measured per role and model. |
| 0B mining, tasks, assignment | Miner, right-reason validator, redacted briefs, registry; semantic screen (`message_pin`, `new_identifier`, `t0_conflict`) | 10 Gson tasks validated, 7 screen-eligible; jackson-core 0/60 (offline repo lacks its plugins/deps) | **Not met.** Supply is the bottleneck: no untested eligible task with stock headroom remains. |
| 0C store, ledger, projection | Unchanged core; per-arm stores | Verified (tests); used live | Met per earlier review, except the held task-level envelope. |
| 1 assessment, calibration | Assessment v2; test-granular hidden outcome | **Verified live** (115 study runs) | **Not met.** n=1 calibration per cell; japicmp, SpotBugs, Animal Sniffer absent. |
| 2 Harness2 port | Faithful port; adapted and code-faithful; concurrent arms | **Verified live** (3 runs incl. pilot, 6 tasks, 46 authoring sessions) | **Not met.** Recorded corpus not started. |
| 3 B1 | Adaptive RLM; per-turn logs; fixed extraction; sandbox contract; recovered-turn status; run diffs in context; `b1_rerun` on recorded evidence | **Verified live (re-run):** 9/9 final answers, 3/9 `complete` (5 hit the 16 sub-call cap); rows uniformly `confounded` | Not met; analysis quality unvalidated and shallow. |
| 4 B2 | Retrieval; experience → candidate → consolidation → admission | **Verified live:** one admission (first study); 11 of 12 reflections across all runs wrote `NO_ENTRY` | Not met. |
| 5 B3 | Allocator hook; binary and graded labels | **Verified live** | Not met. |
| Author study | `core/author_study.py` (`--lean`) | **Verified live** (2 runs, 5 tasks) | — |
| Symptom probe | `core/symptom_probe.py`, `core/probe_eval.py`, `extra_evidence` in selection | **Verified live** on 4 tasks, 7 informative decisions | — |
| Opt D LID | Composition summaries from captures | Ran in the first pilot; not analyzed | — |
| 6, P1–P3 | Unchanged (code only; see `followup_review.md`) | — | Not started |

## 3. What changed in this revision

- **B1** (`core/b1_analyzer.py`):
  - the root contract documents the REPL sandbox (`globals`, `locals`, `eval`, `exec`, `compile`
    and `input` are `None`) and the pointer types (intervention ids are not pointers);
  - turn errors the root recovers from are counted (`call_counts["turn_errors"]`) instead of
    failing the report;
  - each run's `deliverable_diff` is in the REPL context.

  `core/pilot.make_adaptive_analyzer` is now the single live configuration, used by both the loop
  and `core/b1_rerun.py`.
- **Recorded runs** (`core/recorded_runs.py`): rebuild `RunView`s, signals, interventions and
  selection pools from any study directory, so B-components and selection can be re-run offline
  against exactly what the live loop saw.
- **Symptom-reproduction probes** (`core/symptom_probe.py`, `core/probe_eval.py`):
  - one probe class per plausible reading of the brief's failure, mechanically validated to
    reproduce it on the start state (exact = same diagnostic line/column or all distinctive tokens);
  - run per candidate in isolation with test sources reset;
  - per-decision gate and selector-evidence measurement;
  - `run_selection(extra_evidence=...)` leaves the mission unchanged when unused.
- **Author study:** `--lean` (no judge, no ablations) and `--min-task-budget`.

## 4. Known gaps and defects (prioritised)

1. **Task supply.** No untested screen-eligible Gson task with stock headroom remains. Growing
   supply means extending the answer-free offline repository: older Gson pins `templating-maven-plugin:3.1.0`
   and older Error Prone; jackson-core needs its build plugins. Weigh this against the answer-free
   guarantee.
2. **Selection.** Adopt the probe *gate* (remove candidates scoring below the best probe score). On
   the measured decisions it never removed a run that passed the hidden tests. Don't use probe
   results as selector evidence. The gate is measured on only 7 decisions from 2 tasks.
3. **B1.**
   - Raise the sub-call cap above 16 (Luna sub-calls cost about $0.001).
   - Its analysis still doesn't surface semantic differences between runs' changes; the value of
     B1 to editors is unshown.
4. **Author choice.** Opus is better on 4 tasks (Sol harmful on 2), at 5× the authoring cost. One
   authoring session per (task, author): author-session variance is unmeasured.
5. **Judge.** Kimi K3 scores don't predict outcomes; use both orders and never as an outcome proxy.
6. Still open: the held task-level reservation, the Stage 4–6 runners, and the B1–B3 statistics
   items in `followup_review.md` §5.2–5.4.
7. **Launcher defects found while archiving the earlier studies (fix in the P-plan work, before
   any new live runs):**
   - **Corrupt deliverable diffs.** `_workspace_git_diff` returns `proc.stdout.strip()`. When the
     last hunk ends with an empty context line (diff line `" "`), stripping removes it and the
     hunk no longer applies. 10 of 126 recorded `deliverable.diff` files are affected. Return the
     diff unstripped, and write an exact, binary-safe `workspace.patch` per run so archived runs
     can be rebuilt.
   - **Workspace-tag collisions.** `executor_workspace_tag(run_id)` hashes only the run id. Arms of
     one study reuse run ids (`<task>-c1` in both the adapted and code-faithful recursions), so a
     later run deletes and replaces an earlier run's workspace and gateway state. In the first pilot,
     the adapted `c1`, `dom1` and `inv1` lost theirs this way. Hash the run directory instead.

## 4a. Archived studies

`work/evoh-a-pilot/` was archived on 2026-12-05 by the one-off
[`archive_cleanup.py`](../../work/evoh-a-pilot/archive_cleanup.py). Each study root has an
`ARCHIVE.json`, and each run directory has a `workspace_reconstruction.json`.

- **Workspaces** are gone. `workspace.patch` (exact, verified against the original tree before
  deletion) plus the task's start state rebuilds each one:
  `RecordedRun.materialize_workspace(task.workspace_dir, dest)`. The 3 overwritten pilot runs
  rebuild from their recorded `deliverable.diff`. All 126 recorded runs rebuild.
- **Gateway state** is a real `gateway_state/` directory in each run. `opencode.db` (which held
  the seeded Copilot credential) and `cache/` are deleted. Session tables are kept in
  `data/opencode/session-export.jsonl.xz`, and server passwords are redacted.
- **Captures, capture bodies and `replay_rules.json`** are xz-compressed. `core/artifacts.py`
  reads plain or `.xz` forms. Its users are `load_replay_rules`, `export_session_replay`, the
  pilot capture readers and `evoh lid`.
- **Task bundles** keep no nested `.git`. `signals.copy_workspace(include_git=True)` recreates the
  single `base` commit.

## 5. Lessons learned

1. OpenCode V2 permission rules are last-match-wins; a broad deny after a narrow allow removes the
   tool entirely. Test permission profiles with replayed tool calls.
2. Request-scaffolding hashes cannot show harness delivery; check for the harness text in the
   captured request.
3. `Path.rglob` (Python 3.12) does not follow the launcher's symlinked `gateway_state`.
4. Only baseline-relative regressions can gate: Gson has pre-existing failures.
5. A harness can be confidently harmful. Hedged guidance steered the executor away from the needed
   move as reliably as good guidance steered it toward one; judge-rated correctness did not detect it.
6. **Save every turn of every model-driven loop.** Turn logs found four B1 defects in a day:
   - fence extraction;
   - silent stderr errors;
   - the undocumented sandbox;
   - missing run diffs.

   None of them showed in the reports.
7. **A run's diff is where runs differ.** Any analyzer that compares runs must be given their
   repository changes, not just their events.
8. **Measure the measurement, then re-measure after fixing it.** The probe's first result (6 of 7
   correct selections) came from a probe defect: discarded return values tripped Error Prone
   differently for static and instance implementations. With the defect fixed, the evidence result
   fell to 3 of 7.
9. **Ambiguity in the brief is real.** A compile diagnostic of `location: class T` fits a static
   call and an instance call on an expression, even at the same line and column. Probes can expose
   that ambiguity, not resolve it.

## 6. Recommended next steps

1. Wire the probe gate into adapted-mode selection, logged, and keep measuring it.
2. Raise the B1 sub-call cap, then decide whether B1 earns its cost by ablating its reports from
   editors' contexts on recorded rounds.
3. Decide how to grow task supply (§4.1).
4. Measure author-session variance (two sessions per task and author) before freezing Opus.

## 7. Verification

```bash
cd prototypes/evoh-a/plugin && bun run typecheck && bun run test        # 9 tests
cd .. && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q   # 91 tests, ~8 min
.venv/bin/evoh screen-tasks --tasks-dir ../../work/evoh-a-pilot/tasks
.venv/bin/evoh author-study --dry-run --lean --tasks-dir ../../work/evoh-a-pilot/tasks --only <task> \
  --variant medium --executor-variant medium --n-tasks 1 --out-dir /tmp/opencode/evoh-study-dry
```

Live re-analysis of a recorded study (provider spend):
`core.b1_rerun.rerun_b1(study_root, out_dir, cap_usd=...)` and
`core.probe_eval.probe_study(study_root, out_dir, cap_usd=...)`.
