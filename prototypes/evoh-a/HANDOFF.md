# EvoH Prototype A — Engineer Handoff Notes

**Date:** 2026-12-06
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
| P1 daily use | Plugin feature layer + Python sidecar; profiles; capture with keyed splits; fail-closed redaction; distillation; memory block; TUI commands; `evoh daily …`; `INSTALL.md` | **Verified (zero spend):** P1 gates (`work/evoh-p-track/p1/p1_gates.json`), Phase 0 qualification; **verified live** for ≈ $0.02 (tools and `rlm_query` with Copilot) | Automated gates met; one week of daily use is the operator's. TUI commands typechecked only. |
| P2 executor extensions | Belief/Progress/Experience, verbs, five visibility arms + compaction arm, experience loop, `rlm_query`, Code Mode arm; stream runner; study harness | **Verified live:** Phase 4 (6-hour version), 411 runs, $18.08 (`work/evoh-p-track/studies/RESULTS.md`); the three Phase 4b changes in a 47-run pilot (`work/evoh-p-track/p4b_pilot/RESULTS.md`); Belief accuracy and P14 by replay + re-execution | Minimal goals met except: experience shows no benefit at Phase 4's scale (admission now meets about 1 per 3 tasks); RQ-A2 off ceiling on one new task only. Phase 4b pending. |
| P3 T1 signals | 8 deterministic workers, test-writer, reviewer, symptom probe, spec-checker; dispatch, routing, calibration, assessment v3 draft | **Verified live:** calibration over 172 labelled runs incl. test-writer and reviewer on 46 new runs (`work/evoh-p-track/p3/calibration/`) | Test-writer validity ≥ 50% met; all T1 signals advisory; v3.0 freeze waits for the reviewer hand audit. |
| Task supply, assignment | Reverse-applied fixes, fault injection (Kimi K3), log/profiling; calibration; frozen manifest | **Verified live:** 59 fault tasks, 176 calibration runs, manifest frozen (`work/evoh-p-track/assignment/`) | B plan's ~60 tasks met (70 eligible). |
| 6 | Unchanged (code only; see `followup_review.md`) | — | Not started |

## 3. What changed in this revision

**Parallel track P1–P3** (`full-p-plan.md`, Phases 0–3; decisions, architecture and status in
[`work/evoh-p-track/README.md`](../../work/evoh-p-track/README.md)). Daily install: [`INSTALL.md`](INSTALL.md).
The plugin stays a thin deterministic edge; the Python sidecar owns state, capture, redaction,
memory and model sub-calls (through costed plugin role sessions). Stock and observe-only sessions
make no sidecar calls on the model path and send byte-identical requests (P6).

Earlier in this revision:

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
7. **Fixed in the P-track work:**
   - **Corrupt deliverable diffs.** `_workspace_git_diff` stripped the diff, dropping a final empty
     context line (10 of 126 recorded `deliverable.diff` files were affected). The diff is now
     returned unstripped, and every run writes an exact, binary-safe `workspace.patch`.
   - **Workspace-tag collisions.** `executor_workspace_tag` now hashes the run directory, not the run
     id, so arms that reuse run ids no longer overwrite each other's workspaces.
   - **Silent no-op rebuilds.** `artifacts.apply_patch_text` ran `git apply` with discovery enabled.
     Inside any enclosing git repository (e.g. a scratch directory under `work/`), git resolved paths
     against that repository, skipped every file and exited 0, so `materialize_run_workspace` returned
     the unchanged start state. Discovery now stops at the workspace (regression test in
     `tests/test_artifacts.py`). Earlier rebuilds ran under `/tmp` and were not affected.
8. **P-track open items:**
   - **Exact-input model calls can be offered tools.** `GatewayClient.generate_exact` removes the
     session's tools only when the payload options carry `evohNoTools: true`. Without it, the model
     can answer with a tool call and the returned text is empty (Kimi K3 `#max` did so in 9 of 10
     fault-injection calls, each still billed). Fixed for fault injection, `role_model_fn` and
     `evoh daily distill`; the sidecar's own calls already set it. **Not changed** (B components, with
     recorded replay fixtures): the author-study judge, the B2 reflector and consolidator,
     `improver_adapter`, B1's `rlm_runtime` sub-calls and `daily_memory`. Audit (zero spend, the
     earlier studies' role gateways): all 122 exact-input role requests (Sol and Luna) were offered
     tools, and none of the 122 responses made a tool call, so recorded B results were not hit by
     empty replies; the tools did add input tokens to every call. Set the flag deliberately (and
     re-record the replay fixtures) before the B plan, especially for any Kimi role.
   - **Task supply** (`work/evoh-p-track/supply/report.md`): 21 reverse-applied fixes (15
     eligible), 59 fault-injected (55 eligible), 9 log/profiling. Fault-injected bugs skew easy
     (26 of 55 trivial at Luna `#medium`); the log/profiling tasks are at ceiling even at `#low`.
   - **Assignment frozen** (`work/evoh-p-track/assignment/manifest.json`): HOLDOUT 12 groups,
     VAULT 8, DEV 59 (forced DEV: earlier pilot and log/profiling). The secret at
     `~/.config/evoh/assignment.secret` must never be regenerated or lost (daily splits use it too).
   - **Archived** (`work/evoh-p-track/DATA.md`): task bundles as zstd archives in the repository
     (`tasks-dev.tar.zst`, and the HOLDOUT/VAULT bundles in `heldout.tar.zst`; nested `.git`
     stripped), study runs as `<study>.tar.zst` GitHub Release assets (`scripts/fetch_data.py`),
     with git-ignored working copies. Study runs were cleaned with the pilot's `archive_cleanup.py` (176 of 176 workspaces
     verified before deletion); full provider request bodies were replaced by per-run input
     composition summaries. 6.8 GB of study data became 179 MB of archives.
   - T1 results reach the daily card only when a run was dispatched; daily sessions do not dispatch
     the Java workers (each needs two Maven builds).
   - **Phase 4b changes (2026-12-07, `work/evoh-p-track/p4b_pilot/`):**
     - per-turn state now goes after the history: C9 `state_placement`, `tail` by default (the
       plugin appends one system-role message; OpenAI Responses routes send it as an in-place
       developer message);
     - the experience loop has a v2 lesson writer aimed at the run's mechanical failure class
       (`p_studies.failure_class`) and an admission gate (`core/exec_admission.py`);
     - RQ-A2 has matched guidance (`policies/rqa2_guidance/`), and the `codemode` arm gets
       `tools.evoh.sources`, since Code Mode scripts cannot read files in v2.4.4;
     - `--manifest` takes addenda: new forced-DEV tasks only, checked against the frozen manifest.
   - **Fixed: dropped lessons.** Sol often cites trace events without their `ev:` prefix, and
     `distill_run` dropped those lessons silently, Phase 4 included (size unknown: raw replies were
     not kept). Citations are now normalized, and each learning run keeps its raw reply
     (`metrics.distill_reply`).
   - **Environment leak (open):** study workspaces sit inside this repository, so the executor's
     OpenCode loads the repository's `.opencode` skills (14, about 5,200 system-prompt characters) and its
     `steering` reference. The same in every arm since calibration; move study workspaces outside
     the repository before Phase 4b.

## 4a. Archived studies

`work/evoh-a-pilot/` was archived on 2026-12-05 by the one-off
[`archive_cleanup.py`](../../work/evoh-a-pilot/archive_cleanup.py). Each study root has an
`ARCHIVE.json`, and each run directory has a `workspace_reconstruction.json`. Since the public history
rewrite (2026-12-07, `work/history-rewrite-2026-12-07/`) the run folders of `author-study-*` and
`live-*` are GitHub Release assets (`scripts/fetch_data.py fetch author-study-20261204T230000Z.tar.zst
--extract`); their top-level summaries stay in git, and the pilot task bundles are `tasks.tar.zst`.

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

**P-track (Phase 4b, `full-p-plan.md` §8.3; the three changes are done and piloted in
`work/evoh-p-track/p4b_pilot/RESULTS.md`):**
- Move study workspaces outside the repository (environment leak, §4 item 8).
- Make the two-defect log task's second symptom harder to spot (both arms and plain Luna found it),
  and build more tasks like the deep-profile one, where the evidence points away from the cause.
- Consider matching lessons by meaning: differently worded "reproduce first" lessons are not merged.
- Then run Phase 4b (about $43, awaiting approval).

**Earlier (B components):**

1. Wire the probe gate into adapted-mode selection, logged, and keep measuring it.
2. Raise the B1 sub-call cap, then decide whether B1 earns its cost by ablating its reports from
   editors' contexts on recorded rounds.
3. Decide how to grow task supply (§4.1).
4. Measure author-session variance (two sessions per task and author) before freezing Opus.

## 7. Verification

```bash
cd prototypes/evoh-a/plugin && bun run typecheck && bun run test        # 18 tests
cd .. && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q   # 277 tests (1 opt-in skip)
.venv/bin/evoh screen-tasks --tasks-dir ../../work/evoh-a-pilot/tasks
.venv/bin/evoh author-study --dry-run --lean --tasks-dir ../../work/evoh-a-pilot/tasks --only <task> \
  --variant medium --executor-variant medium --n-tasks 1 --out-dir /tmp/opencode/evoh-study-dry
```

P-track checks (zero spend unless noted):

```bash
.venv/bin/python -m core.qualify_p                     # Phase 0 qualification spikes (`--live copilot` costs about $0.02)
.venv/bin/python -m core.p1_gates                      # P1 gates -> work/evoh-p-track/p1/p1_gates.json
.venv/bin/python -m core.belief_check --study-roots <study> ... --tasks-root <tasks> --out <dir>
.venv/bin/evoh t1-calibrate --study-roots <study> ... --tasks-root <tasks> --out <dir> --repeats 2
.venv/bin/evoh p-study rqa1 --dry-run --tasks-dir <tasks> --task <id> --out-dir /tmp/opencode/pstudy
```

Live re-analysis of a recorded study (provider spend):
`core.b1_rerun.rerun_b1(study_root, out_dir, cap_usd=...)` and
`core.probe_eval.probe_study(study_root, out_dir, cap_usd=...)`.
