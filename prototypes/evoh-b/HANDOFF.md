# EvoH Prototype B — Engineer Handoff Notes

**Date:** 2026-12-11
**Design:** [`docs/evoh_prototypeB.md`](../../docs/evoh_prototypeB.md) (revision 2.2). Reviews it answers:
[`evoh_b_review.md`](../../evoh_b_review.md) (design), [`review_a.md`](../../review_a.md) (implementation) and
[`followup_review.md`](../../followup_review.md) (follow-up).
**Pinned host:** OpenCode `v2.4.4`; JDK 21; Maven 3.9.11 with the answer-free offline repository as a read-only
tail; Bubblewrap for every sandbox.
**Baseline:** a copy of Prototype A (`prototypes/evoh-a/`, frozen; see its `HANDOFF.md` for the recorded
live studies, $86 total).

> **Reporting discipline.** "L1" means software correctness shown by tests, replay or mock-provider runs with
> real OpenCode, Maven and Bubblewrap (§2.4). "L3" means predictive usefulness measured on recorded or DEV
> data. Live (L2) checks ran on 2026-12-09 (§1a) and 2026-12-10 (§1b).

## 1. Where things stand

**Status: L1 remediation complete; L2 live checks passed (2026-12-09, $16.86); lifecycle evaluation of C11
programs and the improver library done (2026-12-10, $78.58; §1b).** Phase 6 (C10) and Phase 8 (two blocks: a
promoted generic parent, then agg k=2 from it) passed live. The defects found live (three on 2026-12-09, ten on
2026-12-10) are fixed with regression tests (§1a, §1b). Two reviews found that earlier handoffs
overclaimed.
- [`review_a.md`](../../review_a.md) (13 findings): mechanisms existed in code but the production path did not
  use them, and some protections failed under crashes or hostile candidates.
- [`followup_review.md`](../../followup_review.md) (9 findings plus 4 feedback-path gaps): budget ownership, cost
  reconciliation, resume and artifact identity, oracle enforcement, missing-label handling, and paid decisions
  repeated after a crash.

Every finding was confirmed and remediated with tests that exercise the production paths (§2, §3). The TLA+
model of the commit protocol found three more gaps, F1–F3, which are fixed. What remains open is listed in §5.
The live checks should not start until the operator has reviewed this remediation.

`evoh stream` runs the main arm, the `H2-code-faithful-on-OpenCode-V2` arm or the stock comparator over DEV
Maven tasks in block-frozen blocks. Each block commit publishes a new immutable state version that feeds the
archive, the experience bank, the improver library and every learner.

### 1a. Live L2 checks (2026-12-09)

Report: [`work/evoh-b/live-qual-20261209/README.md`](../../work/evoh-b/live-qual-20261209/README.md).

**Phase 6 (`evoh live-check c10`).** The accept, continuation and `invalid_delivery` paths ran on real Luna runs.

**Phase 8 (`evoh stream`).**
- **Block 1** (`gson-56283e3343`, k=1): both base runs failed, the selected candidate passed, and the derived
  tree `gen:1602b2634a5b6c7b` was re-executed 2/2, genericity-verified and promoted.
- **Block 2** (`gson-2bc8b5ea5b`, agg k=2): started from that parent. The six editor and composer candidates and
  the bought replicates all passed. The parent was credited, and LID condition (a) was measured against block 1's
  runs.
- **Cost:** $5.98 and $10.85; Opus authoring was 87% of spend.

**Defects found live, fixed with tests in `tests/test_live_findings.py`:**
1. **C10 test checks** are now judged against the start state's own failures, as T0 does. Gson's
   `EnumWithObfuscatedTest` fails on every start state, so `module_tests` could never pass.
2. **Strict genericity:** splitter spans that echo `evoh:task-fact` markers now match the facts the tag layer
   removed. The mismatch had sent block 2's clean tree to `research`; a live re-screen now verifies it.
3. **Security:** the seeded Copilot credential was left in kept gateway state, because only the P-track runner
   scrubbed it. All copies were scrubbed (no token remains anywhere), and the gateway service now scrubs on every
   stop, including after a failed start.

**Not exercised live:** C11 programs (no evolved tree carried one), the improver library (B2 wrote `NO_ENTRY`),
promotion candidates, and crash and resume (covered at L1).

### 1b. Lifecycle evaluation of C11 programs and the improver library (2026-12-10)

Report: [`work/evoh-b/live-lifecycle-20261210/README.md`](../../work/evoh-b/live-lifecycle-20261210/README.md).

- **C11:** `evoh live-check c11` ran the accepted, abstained, oracle-rejected and refused states live ($0.05). In
  natural use (12 stream tasks, `--seed-programs`) the seed program was called 48 times; 41 calls returned verified
  entry points and 7 abstained.
- **Forced versus B3-decided ablations** (paired streams, same seed): forced ablations produced the only
  intervention evidence (two `intervention-supported` rows, one harmful and one helpful component). B3 never bought
  an ablation: its trigger, B1's divergence count, was 0 in every live purchase context.
- **Improver library:** a targeted check (`evoh live-check improver-reflect`, then `evoh stream --seed-improver`)
  ran reflection, admission through the live consolidator, retrieval, exposure and citation by three Opus editors
  live. Application and outcome association are shown by replay on the live data (defect 11 below).
- **Archive:** derived trees were promoted and one was inherited as the next block's parent.
- **Defects fixed with tests** (`tests/test_live_findings.py` unless noted):
  1. the block-end gateway, idle for an hour, lost its plugin: block-end roles now start a gateway per commit, and
     a managed client restarts its server once when the plugin RPC is gone;
  2. a failing B2 reflection crashed its task: now recorded (`test_c11_improver_lifecycle.py`);
  3. genericity layer 3 dropped skill frontmatter `description:` lines: now redacted in place;
  4. splitter spans inside already-removed tagged facts were reported as unapplied: now recognized;
  5. the B2 reflector saw 500 characters of a diff: it now gets the whole diff (12,000-character bound);
  6. layer 3 dropped always-on skill trigger lines: now redacted in place (operator decision);
  7. model-written improver lessons were never retrieved: improver retrieval scores lesson metadata too;
  8. (knobs) `--max-ablation-components`, `--seed-improver`;
  9. a crash left seeded credentials in gateway state: the next stream owner scrubs them;
     `evoh scrub-credentials` for other directories;
  10. a crash undercounted interrupted sessions: they now count at least what their streaming log reported;
  11. editor citations (`applied-lesson: <id>`) were never detected because of trailing punctuation: fixed.

## 2. Remediation of the implementation review

| # | Finding | Change | Evidence |
|---|---|---|---|
| 1 | Candidate code ran outside the sandbox | `core/kernel_sandbox.py`: every kernel-run Maven, `java`, `javac`, `javap`, `jdeps`, `jfr`, SpotBugs, JBMC, OpenJML and candidate `git apply` runs in Bubblewrap (no network, clean environment, read-only root, own PID namespace, limits over the process tree); a missing `bwrap` fails closed. Host `git` on the executor workspace runs with a sanitized `.git` and no configured commands. The RLM runtimes refuse `use_bwrap=False`. Sandbox mode is part of the infrastructure identity | `tests/test_r1_containment.py`: planted attacks (read a host secret, read the hidden answer, connect to a host listener, write outside) fail on every launcher path, with control runs showing they succeed unsandboxed; 18 entry points fail closed; fork bomb, CPU, memory and timeout limits; planted `.git/config` commands never run |
| 2 | C10 read its policy from the executor-writable workspace | The policy is frozen from the validated tree before the run; the delivered file is never read back; `.evoh/*` edits are denied to the executor | `test_b_wave2_integration.py` (delete and rewrite the delivered policy: no effect) |
| 3 | P20 broke for crashes inside commit operations | Immutable state versions (`state/vNNNN`, `state/CURRENT`): copy, apply, flush, rename, then atomically switch CURRENT; recovery deletes or rolls forward; bank/library writes are crash-safe on their own; one writer per stream (`stream.lock`) | `test_p20_crash_at_every_persistence_boundary…` (a crash at each of the commit's writes, renames and appends, then resume, equals the uninterrupted reference); `test_published_versions_are_immutable…`; R3/R5 crash tests; TLA+ model `formal/StreamCommit.tla` |
| 4 | Resume could skip new tasks and report success | `stream.json` fixes the stream identity and block membership; any other request is refused before anything runs; `--append` adds new blocks; a failed or spend-capped block stays uncommitted (`--close-partial` is the explicit operator action) | `test_resume_refuses_a_changed_task_list_and_append_adds_new_blocks`, `test_spend_cap_keeps_staged_evidence…` |
| 5 | Budget and cost attribution gaps | One fsynced ledger journal per stream, reloaded on resume (in-flight calls become UNKNOWN at their reserved bound); configured caps (`[budget.stream]`); per-task attribution of role calls; output limits reach the provider request; sidecar sub-call costs are journaled and unknown costs stay unknown | `tests/test_r3r5_accounting_retrieval.py` (including requests seen by a mock provider behind real OpenCode) |
| 6 | C9/C12 schema mismatch | One validator each, used by the tree validator, the archive and the runtime loaders; invalid documents are rejected whole | `tests/test_r4_schemas_b3_p16.py` (property tests: valid exactly when the runtime accepts it, with exactly its values) |
| 7 | k=2 plus refinement reused candidate identities | Refinement labels are namespaced (`r<t>inv`, `r<t>dom`, `r<t>c`) | `test_agg_k2_with_refinement_keeps_every_candidate_identity_and_artifact` |
| 8 | B3 logged probabilities for actions not executed | Widths are sampled over the allowed widths only; the continuation decision is always executed; logged mode executes the behaviour action and records the learned recommendation separately; P16 checks propensity = probability of the executed action and the executed width | `test_r4…` (empirical frequencies over 4000 seeds), conformance |
| 9 | Visibility unit and reward | One decision per task. Every run keeps its own diagnostic row (T0, graded quality, cost). The learner gets one task-level row from the base runs, so tasks are weighted equally (see follow-up clarification 3). Missing labels are excluded; C_norm uses the measured stock cost; C9 priors apply; design §B-5 revised | conformance coupling test, `test_visibility_learns_one_task_level_observation…`, e2e |
| 10 | The bank was not the executor's retrieval | The sidecar retrieves through `retrieve_two_phase` on a read-only view of the block's version | `test_r3r5…` (retrieval order equals the bank's; the bank directory is byte-identical after a session) |
| 11 | Promotion broken end to end | Run pointers are registered; promotion goes to the per-repository improver scope and is found by later feature-query retrieval | `test_coupling_8…`, `test_r3r5…` |
| 12 | The CLI bypassed adaptive B1 and bounded B2 | Live runs use adaptive B1 through a per-task role gateway, B2 `reflect_on_task`, the Sol consolidator and Luna deduplicator at block end, a bounded improver library (24 active) | `tests/test_r_production_wiring.py` (the real CLI, recording what it builds) |
| 13 | Off switches and identities not authoritative | Off switches change the executor settings (no lesson arm and no exec store without the bank; `c12: false` reaches the sidecar); the infrastructure epoch digests the OpenCode binary, plugin, roles, JDK/Maven, assessment protocol and sandbox | `test_r_production_wiring.py`, `test_live_cli_composes_the_production_components` |

Remaining conformance gaps from that review:
- **Faithful width:** `--faithful-k 1|2` and `--faithful-schedule agg|seq`.
- **B3 purchases:** extra replicates are executed (added as candidates, never replacing one); PIT and
  candidate-conditioned tests are refused until they can be executed.
- **Program reliability and LID:** reliability is aggregated per program hash at commit. LID is three-valued:
  it is unavailable when an input is missing, never false by default (see §3).
- **Daily gate evidence:** bound to a `tree_id` and optional `config_digest`. On a stream, operator actions
  publish their own state version.
- **TaskSpec stream tasks:** still deferred, now refused explicitly by the CLI and the runner.

## 3. Remediation of the follow-up review

| # | Finding | Change | Evidence (`tests/…`) |
|---|---|---|---|
| 1 | Ledger recovered before stream ownership; writer re-entrancy | The CLI takes the stream lock, then opens the ledger, and holds both for the whole run. The ledger journal has its own exclusive `flock`. The writer lock is re-entrant only for its owning thread | `test_h_stream_hardening.py::test_a_second_cli_invocation…` (journal byte-identical), `::test_writer_lock_is_owned_by_one_thread`, `test_h2_budget_broker.py` (second opener, other process) |
| 2 | Budget not covering every dispatch | Each executor run reserves a sub-call envelope from the stream ledger before it starts; the sidecar admits every program, RLM or distill call against it before dispatch and settles it from its journal. Program calls reserve the provider limit (≥ 2048) separately from the accepted-answer length. The spend guard charges an allowance for every dispatched call without a reported cost and an open envelope's dollar cap. Role gateways and block-end calls check the guard before dispatch | `test_h2_budget_broker.py` (including real OpenCode: exactly the envelope's 3 calls reach the provider), `test_h_stream_hardening.py::test_commit_time_model_calls_consult_the_spend_guard` |
| 3 | Costs counted twice | C10 continuations settle differences from the previous episode's totals (review numbers: $0.25 and 2 requests, previously $0.35 and 3). Test-writing cost and settled envelope dollars are counted once; breakdowns are kept | `test_h2_budget_broker.py`, `test_h_stream_hardening.py::test_test_writing_cost_is_counted_once` |
| 4 | C11 oracle not gating output | `ProgramResult.accepted`; an oracle rejection reaches the executor as an abstention listing the rejected pointers; reliability counts it as a failure | `test_h2_budget_broker.py` (`Missing.java:1`) |
| 5 | Append after a short block broke resume | Resume is checked against the stored membership (no re-chunking) | `test_h_stream_hardening.py::test_full_list_resume_after_a_short_block_append_is_accepted`; TLA+ NC1a |
| 6 | Task identity not bound to contents | Task records bind a bundle content digest (metadata, briefs, start state, hidden tests), band and failure class, checked again at task start. The infrastructure epoch also digests the Python harness and records the executor model as it runs | `::test_changed_task_bytes…`, `::test_a_harness_code_change…`, `test_r_production_wiring.py` |
| 7 | Capped retry overwrote audit artifacts | Each attempt has its own `attempt-N` directory, workspaces and run ids; a spend-capped task stages its partial outcome | `::test_a_capped_retry_keeps_the_earlier_attempts_artifacts_byte_for_byte` |
| 8 | Missing ablation labels became 0 | Optional outcomes through re-execution, ablations, archive credit and H0 references; too few valid replicates make an intervention inconclusive and block promotion | `test_h5_missing_and_feedback.py`, `::test_missing_ablation_outcomes_never_become…` (production runner) |
| 9 | Paid commit decisions repeated after a crash | A durable decision journal (`blocks/<b>/decisions.jsonl`) keyed by role, stream identity and exact inputs; a retried commit replays it, so the published state depends only on staged evidence and journaled decisions | `::test_a_crashed_commit_replays_journaled…` (nondeterministic model fakes, a crash at every write, each result equal to a replay-only reference); TLA+ `DecisionReplay`, `DecisionsBoughtOnce` |
| — | LID → B3 constant false | Three-valued LID from observable inputs: the run's T0 result against neighbours' T0 results (successful neighbours chosen by committed DEV labels), and its own program oracle checks. B3 encodes "unavailable" as a separate indicator | `test_h5…` |
| — | Improver-lesson channels | Editors cite applied lessons (`applied-lesson: <id>`). Commits record an exposure per shown stage, plus application and outcome association for a cited lesson whose candidate's label settled | conformance `test_couplings_1_to_4…`, `::test_improver_channel_events…` |
| — | C9 state placement | A fixed kernel setting (`tail`); a C9 file that sets it is rejected (operator decision) | `test_h5…`, `test_r4…` |
| — | C11 sub-call models | Program, RLM and distill models come from the stream's role map through forced settings | `test_r_production_wiring.py`, `test_h2_budget_broker.py` |

**Formal model (`formal/`, TLC).**
- The main safety model passes: 11.8 M distinct states, depth 93, on the protocol as implemented, including
  operator versions, appends with a short block, crashes and power loss, and journaled decisions.
- The liveness model passes under fairness.
- Ten negative controls each produce a counterexample, and all 20 vacuity probes are reached.
- Model findings F1–F3, all fixed in `core/block_stream.py` with regression tests:
  - **F1:** recovery rolled forward only one version;
  - **F2:** the journal's directory entries were not flushed;
  - **F3:** a torn journal tail made the next decision unreadable.
- Not modelled: the budget ledger and stochastic task execution. Apply is abstracted to one evidence item per task.

Operator decisions, recorded in the design's Appendices B and C:
- **After `review_a.md`:**
  - rlimit + watchdog is an accepted, labelled fallback where cgroups are unavailable;
  - the executor's own OpenCode shell stays on the host (accepted residual risk);
  - genericity is screened strictly; anything not verified goes to `research` pending review;
  - logged B3 executes the behaviour action.
- **After the follow-up review:**
  - recovered commits reuse journaled decisions;
  - durability beyond published state is best-effort;
  - visibility learns one row per task from base runs (revisable after evaluation);
  - state placement is fixed.

## 4. Couplings and properties: where each is tested

| Coupling / property | Implementation | Test |
|---|---|---|
| 1 Fitness drives selection | `recursion_v2._select` + `evo_runner._Fitness` | conformance `test_couplings_1_to_4…`; e2e |
| 2 Derivation, strict genericity | `archive.derive_generic_candidate`, `genericity_verdict` | conformance; `test_r4…`; e2e |
| 3 Inheritance (next block only) | commit step 2 + `archive.select_parent` on the block's version | conformance (snapshots), e2e |
| 4 Parent value from base runs | commit step 4 `credit_parent_outcome` | conformance; e2e |
| 5 B1 feeds the loop | `evo_runner._B1` (adaptive in live runs) → editor analysis, B3 features | conformance B3 test, recursion tests |
| 6 Editors shape the executor | C9–C12 under `.evoh/`; C10 frozen from the tree | e2e (real continuation), `test_b_wave2_integration.py` |
| 7 Telemetry flows back | LID from committed blocks; program reliability per hash | conformance (LID pool sizes per block) |
| 8 Promotion | commit step 4 → `promote_to_improver_library` (per repository) | `test_coupling_8…`, `test_r3r5…` |
| 9 Visibility learning | commit step 5, one task-level row from base runs, propensity required | conformance `test_coupling_9…`, `test_h_stream_hardening.py` |
| Improver-lesson channels | `improver_channel_events` → commit step 3 | conformance `test_couplings_1_to_4…` |
| 10 Fitness recalibration | commit step 5, frozen per block | conformance `test_coupling_10…` |
| B2 reflection → improver library → next block's editors | `EvoTaskRunner._improver_candidates` (`reflect_on_task`), commit step 3 | conformance `test_couplings_1_to_4…` |
| P16 propensities | every randomized decision staged; executed action and width checked | conformance, `test_r4…`, e2e |
| P18 fitness DEV-only, frozen per block | `default_fitness_refit` | conformance |
| P19 lineage | commit summary `p19` | conformance, e2e |
| P20 exactly-once publication; decision replay | immutable versions, `core/durable.py`, decision journal, `formal/` | conformance and hardening fault injection, `test_phase8…`, TLA+ |

## 5. Known gaps and deviations

- **L3 measurements** that need Luna/Sol calls are not run yet.
- **Improver lifecycle, live:** application and outcome association were not recorded live (defect 11 of §1b was
  found by the run; the fix is shown by replay on its data). Outcome association counts only a full pass, so on a
  task where no run passes fully every application is a negative association.
- **B3's ablation purchase** keys on B1 divergence, which was 0 in every live context; qualification forces
  ablations (`--force-ablations`).
- **C11 evolution:** editors never wrote a program live; inherited and editor-written programs are covered at L1.
- **Selection:** twice the selector chose a composer that the hidden evaluation scored below a base run (the visible
  fitness did not separate them).
- **Executor shell on the host.** The executor's own OpenCode shell runs on the host in an isolated workspace
  outside the repository (accepted residual risk). Everything the kernel builds or runs from that workspace
  is sandboxed.
- **cgroups unavailable here.** `systemd-run --user` has no bus on this host, so kernel sandboxes use rlimits
  plus a process-tree watchdog (`rlimit-watchdog`, recorded in every infrastructure identity). The cgroup
  path is written but untested on this host.
- **Strict genericity will send many live candidates to `research`.** That is intended until P15 is measured
  better; `evoh archive list|restore --genericity-review` is the operator path.
- **Not sandboxed:**
  - task-supply-time tools on trusted, operator-authored inputs (logprof template workloads, mining and RAF
    git on upstream trees);
  - harness-side parsing of sandbox output, which does not follow links.
- **Transfer panel** (D-3) is not implemented (off during qualification by design).
- **Program sub-call output floor.** Program sub-calls reserve and send at least 2048 output tokens, because
  reasoning tokens count toward that limit. The program's own answer bound is still enforced.
- **Best-effort durability** (operator decision): staging, snapshots and raw trajectories are written
  atomically but not flushed individually. A power loss can force re-runs, but never corrupts published state.
- **Sidecar envelope:** wall time is bounded by per-call timeouts, not enforced as a sub-budget. A call whose
  completion row is lost is settled as orphaned: unknown cost, charged its limit (errs high).
- **`GatewaySubCallBridge`** settles an estimate when it runs with a custom handler; the program and RLM paths
  avoid this with `ReportedUsageLedger`.
- **T0 grading integrity** (open debt, separate from containment): within one assessment, candidate-influenced
  build state and reports are reused across compile, test and rerun.
- **JML1 frontier candidate:** its feasibility proof exceeds the recorded 120 s per-method budget on this
  host (expected failure; recorded as a disagreement).

## 6. Next steps

1. Operator decision on block 2's tree `gen:c7976dac7622610b`: restore it from `research` with a genericity
   review id, or leave it. Its re-screen verifies.
2. Done: the Phase 6 and Phase 8 live checks and the lifecycle evaluation (above).
3. Decided 2026-12-11 (see [`work/evoh-b/next-steps-20261211.md`](../../work/evoh-b/next-steps-20261211.md)):
   selection audit; ablations on every main-arm task, with add-one contrasts; base-relative outcome association;
   stripping proven-harmful components; continuing a stream from saved state. Then the B1 L3 measurement, Opus
   `#high` against `#xhigh`, and a short live check (about $40 in total).
4. The L3 measurements that need model calls; then TaskSpec stream tasks, PIT and conditioned-test purchases,
   and the transfer panel.

## 7. Verification

```bash
cd prototypes/evoh-b/plugin && bun run typecheck && bun run test
cd .. && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider   # slow tests included
EVOH_SKIP_SLOW=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider
cd formal && ./run_tlc.sh          # every configuration, compared with its EXPECT line (≈ 12 min, 16 workers)
```

Last full run (2026-12-11, this host, after the lifecycle-evaluation fixes): **629 passed, 1 expected failure**;
the fast suite after the last fix (editor citations): 590 passed, 41 skipped. The expected
failure is the JML1 frontier candidate, whose feasibility proof exceeds its recorded 120 s per-method budget here
and is reported as a disagreement, not as `complete`.
- Longest tests:
  - the two-block stream on real Gson tasks (real OpenCode, Maven and Bubblewrap; mock model): ≈ 12 min;
  - frontier assessor agreement: ≈ 4 min;
  - Stage 2 replay: ≈ 3 min.
- Fast suite (`EVOH_SKIP_SLOW=1`): ≈ 6 min.
- Plugin: typecheck clean, 35 tests.
- TLC (`formal/run_tlc.sh`): all 15 configurations match their expected result.
  - The main safety model passes with 11,820,967 distinct states at depth 93.
  - Liveness passes.
  - Each finding configuration (F1–F3) and each negative control produces its counterexample.

No recorded data under `work/` other than `work/evoh-b/` was written, and `prototypes/evoh-a/` is unchanged.
