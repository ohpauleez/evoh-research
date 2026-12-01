---
slug: verified-event-kernel-stateful-calibration
status: done
---

# Goal

Resolve the stateful proof and grader-sensitivity questions left open by the completed
[narrow feasibility gate](../verified-event-kernel-feasibility/README.md). Preserve its evidence.
Demonstrate connected constructor/schedule/cancel/dispatch proofs or retain precise bounded failures;
calibrate the same independent behavioral suite against scheduler-level mutations. Establish
owner-scoped opaque handles, independent sequence/generation exhaustion, representation-independent
observations and run-bound evidence before recommending VEK tasks for baseline calibration.

# Instructions

1. Freeze revised state/identity/observation semantics in `semantics.md`. Use a fixed-array stateful
   implementation and independently derived sorted-list model. Keep capacity 1–64, nonnegative long
   logical time and existing wall/heap limits. Separate semantic observations from diagnostics.
2. Implement `src/StateKernel.java` with real field invariants, precise public frames and meaningful
   constructor/schedule/cancel/dispatch contracts; use safe code/bigint spec arithmetic and the pinned
   OpenJML 21.0.29/Z3 constellation. No assume/skipesc in mandatory proof. Keep wrappers and bounded
   runner clearly scoped if unproved. Preserve every diagnostic attempt.
3. Implement an opaque owner-scoped public API, separately configurable sequence and generation
   limits, retired-slot behavior and inclusive/zero-step runner semantics. Test stale, foreign and
   future-generation identities; keep diagnostic slot observations out of semantic comparison.
4. Build JUnit boundaries and structured jqwik operation histories against a separate sorted-list
   oracle. Maintain active ordinary histories separately from exhaustion/Long.MAX_VALUE boundaries;
   report meaningful transition coverage. Exercise explicit retry outcome sequences and stop/cleanup
   reasons. Do not equate history counts with independent tasks or learning evidence.
5. Execute the exact unchanged behavioral suite against ordering, generation/owner exclusion,
   rejection atomicity, preservation, inclusive-horizon and stop-precedence mutants. Record per-layer
   sensitivity, compile/tool failures separately, and canonical original/fault/fixed identities.
6. Implement immutable per-run input snapshots/logs/outcomes, including actual mutant inputs,
   tests/reference/build/runner/tool identities. Publish running/failed outcomes even on early failure.
   Separate evidence creation from read-only verification and derive status from actual diagnostics.
   One `make qualify` must fail closed on mandatory proof/test/control/evidence failures. Add evidence
   integrity controls for changed inputs and stale prior success. No solver experiments or cloud use.
7. Format before final proof; verify JML preservation. Run bounded ESC and feasibility, Java 21 tests,
   Java 25 compatibility, controls and read-only evidence verification. Document proved/tested/partial
   P01–P08 scope and T01–T05 readiness. Get a fresh-context review, index and pause without committing.

# Results

## Cleanup revision — independently accepted

The [external cleanup review](external-cleanup-review.md) is retained with the earlier
[feasibility review](../verified-event-kernel-feasibility/external-review.md). The user approved
the conversational cleanup plan; no separate pre-implementation plan review was performed for
this follow-up. Existing independent outcome reviews remain historical evidence. This revision
adds private storage/scalar accessors, sealed public outcomes, active/lifecycle coverage streams,
specific negative and behavior-preserving positive controls, a frozen implementation-lane guard,
shared evidence primitives, compact overlays and portable verification. Qualification is staged
and no longer reformats the working source tree. Fresh qualification and independent follow-up supersede
the initial numbers below.

Qualification **20261201T131919Z-29f5bb4e** passes ESC and full feasibility for the six stateful
transitions/helpers plus eight scalar accessors (**14 methods**, no escapes). The **11-test** suite
includes **400 generated histories**: 7,567 active and 7,476 bounded-lifecycle operations, capacities
1–8 in both streams, and 1,386 observed generated exhaustion outcomes. These are development
coverage observations, not independent tasks or learning results. All **nine negative controls** fail
the unchanged suite with assertions and expected proof outcomes; both **positive controls** pass.
Thirteen evidence-control tests pass, including relocation, archival round-trip, relative paths,
frozen edits/contracts, exact failure diagnostics and early/stale-run cases. JDK 25 compatibility
and explicit live-tool verification pass. Qualification leaves the working Java sources untouched.

- [Current sealed run](data/runs/20261201T131919Z-29f5bb4e/),
  [sensitivity matrix](data/runs/20261201T131919Z-29f5bb4e/sensitivity.json),
  [coverage](data/runs/20261201T131919Z-29f5bb4e/baseline-test-reports/coverage.json).
- [Cleanup disposition](cleanup-response.md), [task-design boundary](task-design.md),
  [frozen task/control policy](task-policy.json), [shared evidence primitives](../support/README.md).
- [Historical archive catalog](data/archives/catalog.json): 14 byte-preserving archives; raw originals
  remain locally available. Old manifests/logs/source snapshots are not rewritten or deleted.
- `make verify` checks artifacts and current raw inputs without consulting original host-tool paths;
  `make verify-tools` adds remappable live tool equivalence. `make archive-history` packages raw
  history, and `verify.py --archive PATH` verifies historical PASS bundles without a tool installation.

Additional adjustments: a raw UNKNOWN regex initially mistook the `unknown-identity` candidate path
for a solver answer. Matching now targets actual solver-status diagnostics. Reflection privacy
checks exclude compiler-synthetic assertion bookkeeping, allowing the sound assertion positive
control while keeping all declared representation fields private. The implementation task lane
freezes required semantic invariants/contracts; invariant synthesis is explicitly a separate lane.
The independent cleanup review prompted regression controls for added satisfiable preconditions,
removed nullness, annotation/modifier changes and mixed proof failure/timeout outcomes. The guard
now freezes all declaration-level JML and signatures in its closed lane. Legacy formatter-receipt
locations are supported; all six retained historical PASS archives verify, including the earliest one.

## Initial stateful calibration results (historical)

## Summary

Connected stateful proof and qualification passed in run **20261201T113902Z-a02ebf82**,
including the independent review's early-lifecycle fix.
OpenJML 21.0.29/bundled Z3 5.1.0 validate all six actual stateful methods with safe code/bigint
specification arithmetic; full feasibility checking also passes. The proof covers field-array
invariants/non-aliasing, constructor establishment, scheduling and atomic rejection, owner/stamp
exclusion, dispatch order and monotonic time. There are no assume/skipesc escapes. Modern wrapper,
runner and retry application are tested, not claimed deductively verified.

The seven-test suite includes 200 structured histories (3,660 operations in this seed), five scheduler
boundary examples and an explicit-outcome retry example. All eight semantic mutants fail assertions
in this unchanged suite. Five core mutants also fail ESC; the three runner-only mutants correctly
pass the core proof. JDK 25 compilation/public-API execution pass. Six Python evidence-control tests
also pass, including seven changed-input/log subcases, proof/formatter/initialization failure
publication, real formatter-launch diagnostics, and stale-outcome rejection.

## Artifacts and reproduction

- [Semantic contract and boundaries](semantics.md), [interpretation/property/task map](report.md).
- [Stateful core](src/StateKernel.java), [opaque owner-scoped API](src/Scheduler.java),
  [explicit-outcome retry driver](src/RetryDriver.java).
- [Sorted-list reference](test/Reference.java), [boundary/differential adapter](test/SchedulerTest.java),
  [structured histories](test/HistoryTest.java), [retry scenarios](test/RetryTest.java).
- [Single qualification command](Makefile), [run-scoped runner](qualify.py),
  [read-only verifier](verify.py), [evidence rejection controls](evidence_controls.py).
- [Latest outcome pointer](data/latest.json),
  [qualified historical run archive](data/archives/20261201T113902Z-a02ebf82.zip), containing
  `sensitivity.json` and `baseline-test-reports/coverage.json` at its run root.

Run `make qualify` from this directory. `make verify` rechecks the sealed run and current input/tool
identities without rewriting evidence. Historical verification is explicit; a failed latest attempt
never selects an earlier success. All source/test/config/runner inputs and actual mutants are archived.

## Failures and adjustments retained

- Initial constructor frame syntax and old-state indexing of result-dependent array locations were
  rejected by OpenJML. Corrected JML uses fresh-object framing and quantified pre-state predicates.
- ESC initially accepted a pure-helper call inside an old-state postcondition, but feasibility found
  contradictory path axioms. Replaced that expression with the same explicit semantic predicate;
  both proof and feasibility then passed. No property or input domain was weakened.
- An intermediate runner indentation error left attempt `20261201T112759Z-0ce4f309` as RUNNING;
  it remains an unqualified failed development attempt. The repaired runner's early-exception and
  stale-latest tests now exercise terminal failure publication. No prior-success fallback exists.
- Mixing JUnit and jqwik in one class overwrote a Surefire XML report. Qualification rejected the
  mismatch; separate `HistoryTest`/`SchedulerTest` report identities preserve every case.
- Tool inventory initially expected a modular runtime image, but this OpenJML distribution uses
  exploded modules. Actual compiler/runtime directory-tree hashes are recorded instead. A formatter
  invocation using PATH's newer JDK failed with `NoSuchMethodError` for `DeferredDiagnosticHandler`;
  the reproducible formatter now explicitly uses JDK 21. Whitespace-normalized JML remains unchanged.
- Formatting split an owner-check mutation anchor across lines. The runner rejected the nonunique/
  missing anchor instead of counting a no-op mutant; the calibrated anchor now changes only the
  intended code condition. All diagnostic attempts remain under `data/runs/`.
- The [independent review](independent-review.md) confirmed the substantive evidence but found that
  formatting and initialization preceded attempt publication. The runner now publishes RUNNING
  before either, archives pre-format inputs and diagnostics per attempt, and finalizes recoverable
  failures as FAILED. Added controls exercise formatter, initialization and real launch failures
  after a prior success. Fresh qualification and read-only verification pass. Jqwik databases and
  Python bytecode now stay outside new frozen input trees; incidental files from earlier historical
  attempts remain retained where their evidence inventories require them.

## Handoff

Small stateful T01/T02 tasks can proceed to empirical difficulty and final-evaluator calibration.
This does not establish a learning effect or scored-task readiness. T03 extension contracts, T04
refinement/performance work and T05 independent held-out controller remain deferred. The old optional
RAC tool failure remains explicit debt. No cloud/model training, solver experiments, commit or push.

# Assessment

Independent cleanup [follow-up review](cleanup-independent-review.md#follow-up-review--r1-r2-and-mixed-timeout-note-closed):
**accepted for the stated cleanup/stateful calibration scope; no material blockers remain**.
Read-only `make verify` and `make verify-tools` pass for `20261201T131919Z-29f5bb4e`. The inspected
evidence supports 14 ESC/feasibility methods, 11 tests, 400 histories, nine negative controls, two
preserving positive controls and 13 evidence-control tests.

R1 is closed: added satisfiable/unsatisfiable preconditions, removed nullness/purity and prohibited
annotation/declaration edits are rejected, while the sound assertion positive remains accepted.
Mixed negative-proof timeout/error/vacuity/skipped outcomes are rejected by the shared classifier.
R2 is closed: all six historical PASS archives verify through `--archive`, including the legacy
formatter-receipt layout. All 14 archives match their retained raw originals byte-for-byte. The
original findings remain historical in the review. Broader task, difficulty and learning claims
remain future baseline experiments.

The earlier lifecycle B1 remains closed; its historical acceptance is retained in the
[independent follow-up](independent-review.md#follow-up-review--b1-closed).

# Save Work

Indexed on 2026-12-01 in `work/index.yaml` as `nBsQyNNgu1` and moved to Completed Work in
`project.md` after the independent follow-up accepted the lifecycle fix. The original narrow gate
remains unchanged. Paused for team review; no commit or push was made. Next is
`experimental-baseline-design`, still pending-plan.

Cleanup closeout (2026-12-01): the [independent cleanup follow-up](cleanup-independent-review.md)
accepts all requested improvements for this scope. The existing `nBsQyNNgu1` index entry continues
to reference this updated record. Fourteen byte-preserving historical archives and the current
sealed run are ready for team review; raw originals remain local. No commit or push was made.
