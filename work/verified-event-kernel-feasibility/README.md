---
slug: verified-event-kernel-feasibility
status: done
plan_review_attempts: 1
---

# Goal

Establish bounded toolchain and proof feasibility for the approved [verified event-kernel evaluation case](case.md). Pin a compatible modern-Java/OpenJML/solver constellation, identify a deterministic sequential core and meaningful semantic obligations, and demonstrate a narrow proof with feasibility checking plus independently derived behavioral evidence. This is a feasibility/calibration work item; it does not establish agent-learning effects or full-system correctness.

Use the case's scheduler, identity/cancellation, time, failure-atomicity, resource and termination requirements as the domain boundary. Read the project steering and load the OpenJML skill before applicability decisions, JML or verification work. Modern records/sealed types may surround a verifier-friendly array/loop core; select features through observed support rather than weakening required contracts.

Expected evidence includes exact tool/compiler/spec/solver versions and arithmetic modes, supported and excluded constructs, an initial state/API and property-to-obligation map, a small implementation/JML fragment and independently derived reference, concrete proof/feasibility/test commands and diagnostics, and deliberately incorrect controls rejected by the actual checker/proof path. Record all trusted libraries/callees, assumptions, skips, unsupported clauses and timeouts. Keep fully proved, tested-only, partial and tool-failure outcomes distinct.

Apply local CPU-first bounded trials: one build at a time, 15-minute/4 GiB build limits and five-minute/2 GiB narrow checks where supported. Preserve setup failures and explicit skip/shortfall reasons if a meaningful supported core cannot be established. Do not provision cloud resources or train models to satisfy this gate. Provider usage remains Copilot with manual monitoring; separate AWS/provider targets in `project.md` apply.

The outcome should recommend a small calibrated subset of VEK-T01–T05, actual task/evaluator prerequisites and independent proof-integrity checks for `experimental-baseline-design`. Full hidden final suites, fresh solver orchestration, comparison schedules and learner experiments follow that work. Suggested planned artifacts live under this work item's `data/`: `toolchain.json`, `feasibility.json`, `property-obligations.md`, source/spec/reference fragments, command logs and negative-control records. Their existence or passing results are not presumed by this Goal.

# Instructions

1. **Establish boundaries and inputs.** Read `case.md`, `project.md`, the completed domain-selection handoff, `.opencode/steering/lfm.md`, `java_style.md` and `java_state_machines.md`. Load `openjml` and its operations/limitations references. Preserve existing user changes. Record the initial state/API table and VEK-P01–P08 obligation map in `data/property-obligations.md` before implementing. Use a bounded unsorted-slot implementation and an independently derived sorted-list oracle. Select integer descriptors, nonnegative long time, slot-plus-generation handles, explicit rejection outcomes, no callbacks, and separate queue versus runner termination. State result precedence and counter exhaustion rules. Scope the narrow proof to minimum selection and unrelated-slot preservation; broader API behavior can remain tested-only, explicitly marked.

2. **Pin a reproducible toolchain.** Create a local `Makefile` and standard-library `run-checks.py` with explicit `JAVA_HOME`, `OPENJML_HOME` and solver overrides. Acquire OpenJML 21.0.29's official Linux x86_64 distribution from `https://github.com/OpenJML/OpenJML/releases/download/21.0.29/openjml-ubuntu-24.04-21.0.29.zip`; verify SHA-256 `4fd633e1f555399e47bad8bbbe5ee1f4ae682dab74511ae9e4d7f0a10eeb914b` before extraction into ignored `.opencode/tooling/vek/`. Prefer the bundled Z3 and record its actual version/hash. Use installed JDK 21 for source compatibility, also compile/run under available JDK 25. Record distribution URL/hash, versions, bundled specs, selected solver, environment and arithmetic modes in `data/toolchain.json`. Never save private example-project identities, paths or source snapshots in artifacts. A missing download or incompatible release is a recorded setup failure; allow one official compatible fallback and report its identity.

3. **Probe supported language and meaningful contracts early.** Add tiny standalone records/sealed-wrapper and array/loop probes in `data/src/`. Compile with modern javac; run OpenJML on the array core with `--esc --progress --code-math=safe --spec-math=bigint --prover=z3 --exec=<solver> --timeout=60`. Use an explicit trusted-library/specification inventory. Implement and prove earliest `(due, sequence)` selection and removal of exactly the selected pending slot, with quantified unchanged-slot postconditions, precise frames and decreasing loops. Every public core method gets a contract. Record unsupported modern syntax separately; do not lower domain contracts to gain proof success. Use block JML; format first and verify annotation preservation. Preserve diagnostic attempts under `data/logs/`.

4. **Build a small behavioral boundary.** Implement the deterministic bounded scheduler and a modern record/sealed API in `data/src/`, linked to the proved array routines rather than a disconnected toy. Write an independent sorted-list reference from the state table, JUnit boundary cases and jqwik generated histories under `data/test/`, with dependencies pinned in `pom.xml`. Compare status, time, identity, all pending descriptors and dispatch traces after every operation. Include equal times, full/empty, stale/repeated cancellation, slot reuse, overflow/exhaustion, state-preserving rejection, zero steps and inclusive horizons. Add a deterministic bounded retry/deadline driver and explicit pending-work/retry limits. Keep wrapper/controller proof status tested-only unless actually checked. Pin a seed, history bound and capacities in the runner; repeatedly consulted checks remain development data.

5. **Exercise proof integrity and behavioral rejection.** Run full selected-core ESC plus `--check-feasibility=all`, inspecting progress and unsupported/ignored clauses, not just exit code. Execute at least an ordering mutant and an unrelated-slot-loss mutant through the actual proof and behavioral paths, and an inconsistent-contract control through feasibility checking. Keep baseline contracts fixed for code mutants. Archive exact modifications, failing obligations/counterexamples and unchanged repaired passes in `data/controls/` and `data/feasibility.json`. Attempt RAC on the small core if executable; report unsupported clauses honestly. No `assume`/`skipesc` in the mandatory narrow proof; any needed trust outside it is separately inventoried.

6. **Bound and archive execution.** All checks run serially through `run-checks.py`; record actual argv, cwd, exit/timeout, elapsed time, memory where measurable, source hashes and output logs. Builds: 900 seconds/4 GiB Java heap; narrow proof/history commands: 300 seconds/2 GiB heap where supported, explicit solver limits when available. Run long checks with background shell and await notifications. Put dependency caches, tool archives, classes and disposable mutants in ignored tooling; durable text logs and manifests belong under this item. Run `make check`, JDK 25 compatibility and controls once stable; do not install unrelated tools, rent infrastructure or train models.

7. **Assess readiness and hand off.** Write `feasibility.md` and `data/task-readiness.json`, mapping all eight properties to proved/tested/partial/unsupported evidence and each VEK-T01–T05 candidate to recommended/deferred with prerequisites. Include exact semantic/API choices, weakest justified domain bounds, trusted callees, all escapes/timeouts, formatting/annotation checks and retained failure cases. Recommend a small calibrated subset, not a fully ready learning benchmark. Keep final suites, fresh solver isolation, comparison schedules and empirical difficulty in baseline design.

8. **Validate and review.** Add `validate-artifacts.py` for JSON, links, source/log hashes, P01–P08/T01–T05 coverage, nonempty expected proof methods, supported result categories, and rejected controls. Run it and `git diff --check`. Fill Results with observed evidence and unresolved debts, then load `asta-assistant-review-work` for an independent disk-based assessment. Preserve the existing closeout preference: index completed outcomes and stop for team review without committing or pushing; use `asta-assistant-save-work` for status/index handling. Do not advance to baseline implementation before team review of this new feasibility gate.

# Results

## Summary

Established a reproducible modern-Java/OpenJML constellation and a meaningful narrow proof of the
executable scheduler's minimum selection and unrelated-slot preservation. OpenJML 21.0.29 and its
bundled Z3 5.1.0 validate three methods (two semantic routines plus a private utility constructor),
including `--check-feasibility=all`, with no core warnings or escapes. Five JUnit examples and
200 seeded jqwik histories of 200 operations pass against an independently derived sorted-list
reference. JDK 25 compilation and public-API smoke checks pass. Both code mutants fail ESC and
concrete behavior, and contradictory preconditions are rejected by feasibility checking.

This establishes narrow-core feasibility, not full scheduler correctness or a learning result.
Optional RAC compilation failed internally; the unproved wrapper/controller and RAC debt are explicit.

## Artifacts

- [Feasibility assessment and commands](feasibility.md).
- [State/API and property-obligation map](data/property-obligations.md).
- [Toolchain identity](data/toolchain.json), [command aggregate](data/feasibility.json),
  [raw logs](data/logs/) and [check outcomes](data/check-results.json).
- [Proved core](data/src/ArrayCore.java), [scheduler boundary](data/src/Scheduler.java),
  [retry/deadline driver](data/src/Smoke.java), [independent reference](data/test/Reference.java)
  and [JUnit/jqwik checks](data/test/SchedulerTest.java).
- [Negative controls](data/controls/), [record/sealed probe](data/probes/LanguageProbe.java),
  [optional probe results](data/probes-results.json) and [annotation preservation](data/format.json).
- [Task-readiness recommendations](data/task-readiness.json): calibrate small T01/T02 subsets;
  defer lifecycle, optimization and controller transfer.
- [Makefile](Makefile), [Maven build](pom.xml), [bounded runner](run-checks.py),
  [summarizer](summarize-evidence.py), [validator](validate-artifacts.py),
  [validation](data/validation.json) and [evidence hashes](data/evidence-manifest.json).

## Execution and deviations

1. Wrote the operation/state and P01–P08 scope before implementing. Selected capacity 1–64,
   integer descriptors, long logical time and generation-qualified slot handles. Public wrapper,
   rejection/lifecycle/time behavior and bounded runner remain tested-only; contracts are not
   weakened to make a whole-system verification claim.
2. Acquired the checksum-pinned official Linux OpenJML release. Recorded separate system JDK 21,
   bundled patched JDK, solver and complete bundled-spec identities. No fallback release was needed.
   Binaries/caches are ignored; durable artifacts cite public tool sources only.
3. Proved ordering, exact-slot frame/preservation, index safety and scan termination on the first
   narrow attempt; reran after formatting and completion. Safe code/bigint spec arithmetic remained
   fixed. A small record/sealed construction/accessor probe also passed; generated-record invariants
   and arbitrary modern syntax are not claimed verified.
4. Implemented the scheduler using those exact routines and a sorted-list behavioral reference.
   JUnit boundaries, time-translation metamorphism, full-state history comparisons, bounded retry
   driver and JDK 25 smoke execution passed. All consulted inputs are development data.
5. Reversed-order and unrelated-loss mutants failed intended semantic proof obligations and concrete
   assertions; an inconsistent contract was reported infeasible. Mandatory core contains no assume,
   skipesc, missing-method selection or unsupported-clause escapes.
6. Attempted optional RAC as planned. It failed with an OpenJML internal NPE in `loopHelperModifies`.
   Saved exact diagnostics; did not suppress the loop frame or label failure as runtime verification.
   Resource limits apply to wall time/JVM heap; solver memory is measured, not hard tree-capped.
7. Recommended only small T01/T02 calibration subsets; full task readiness, hidden suites, learner
   comparisons, lifecycle/refinement proofs and held-out controller remain baseline prerequisites.
8. Validation passed for JSON, links, source/log hashes, explicit method summaries, result categories,
   task/property coverage, nonempty tests and rejected controls. Python syntax and Git whitespace
   checks passed. Await separate disk-based outcome assessment before closeout.

# Assessment

## Verdict

accomplished

## Reasoning

Independent disk-only assessment finds the bounded feasibility Goal accomplished. The actual `ArrayCore` contracts establish minimum pending `(due, sequence)` selection, empty detection, read-only selection, exact selected-flag removal and quantified unrelated-flag preservation, with a decreasing scan variant. These same routines are called by the executable scheduler. Raw ESC and `--check-feasibility=all` logs explicitly complete both semantic methods and the private constructor, with zero invalid, infeasible, timed-out, errored or skipped methods. The sorted-list reference uses separate transition algorithms; source inspection and raw Maven output support five passing boundary examples and 200 seeded 200-operation differential histories. Actual ordering/preservation mutants retain baseline contracts and fail the intended proof obligations and concrete assertions; the contradictory-precondition control is explicitly infeasible. All 93 durable manifest entries match disk, command source/log hashes match, reconstructed mutant hashes match, and sampled compiler/verifier/solver/spec identities agree. Named deliverables are present; the plan and disclosed deviations fit the approved scope. No execution or verification was rerun for this assessment.

The result justifies small T01/T02 calibration subsets, not full scheduler verification or scored learning tasks. P01–P08 and T01–T05 coverage records correctly retain wrapper invariants/caller preconditions, lifecycle/identity, rejection/time behavior and controller composition as tested-only or future proof obligations. The raw RAC log confirms an internal `loopHelperModifies` failure with no instrumented run; this is accurately reported optional tool-failure debt. Resource records distinguish wall/JVM-heap limits from process-tree/solver-memory enforcement, and modern-language support is limited to the observed probe. Independent final suites, frozen task snapshots/evaluators, isolation and empirical difficulty remain explicit baseline prerequisites. These boundaries do not block this expressly narrow feasibility gate; no substantive completion blocker was found.

## Recommended next status

done

# Save Work

Indexed on 2026-11-30 in `work/index.yaml` as `HIq58q50P2`, moved to Completed Work in
`project.md`, and paused after the next requested work item for team review. The separate
assessment recommends done for the bounded feasibility goal, not full scheduler verification.
No commit or push was made, preserving the existing review-before-commit closeout preference.
`experimental-baseline-design` remains pending-plan; its implementation has not started.

# Review Notes

Approved after independent disk-only review against `case.md`, the Goal, project steering and the OpenJML operations/limitations guidance: all six plan-review checks pass (concreteness, tool fit, dependencies, artifacts, scope and realism). The plan connects a meaningful minimum-selection/preservation proof to the executable scheduler, independently derived history evidence and actual proof/behavior negative controls; it bounds toolchain trials and records setup failures, unsupported features and partial results without claiming full-system or learning readiness.
