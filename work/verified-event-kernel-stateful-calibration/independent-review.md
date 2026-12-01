# Independent substantive review

Reviewed 2026-12-01 from a fresh context. **Verdict: changes requested for one material
qualification-lifecycle blocker.** The connected stateful proof and recorded behavioral results
are credible; the universal early-failure/stale-success handling claim is not yet met.

## Scope and verification

Read `README.md`, `semantics.md`, `report.md`, the actual `StateKernel` contracts and implementation,
the scheduler/retry wrappers, sorted-list reference, all five Java test/support files, `qualify.py`,
`verify.py`, `evidence_controls.py`, Makefile and POM. Inspected the latest run
`20261201T113204Z-9095371e`, including raw ESC/feasibility logs, baseline log, baseline and mutant
XML testcase/failure records, mutant proof diagnostics, sensitivity matrix, tool inventory,
compatibility output and integrity-control output.

Ran only `make verify`: **PASS**, seven tests, eight mutants, 200 completed histories and 3,660
history operations. No qualification, proof rerun, source/tool modification or private-project
inspection was performed for this review.

## Material blocker: attempt publication starts after fallible qualification work

**B1 — publish and finalize the attempt around formatting and initialization.**

- `Makefile:2-5` runs `format` as a prerequisite to qualification. `qualify.py:238-241` returns from
  formatting without creating a run. `format_sources()` can fail or time out before writing its
  receipt (`qualify.py:58-62`). Such a failed `make qualify` leaves `data/latest.json` selecting the
  prior PASS and creates no failed-attempt outcome or immutable formatter log.
- A concrete static reproduction is an otherwise unchanged tree followed by
  `JAVA_HOME=/nonexistent make qualify`. Starting the formatter fails before receipt publication.
  The existing empty formatter log remains empty, the old receipt remains intact, and no new latest
  pointer is published. A subsequent ordinary `make verify` consults the old recorded tool paths,
  not this failed invocation's `JAVA_HOME`, and can still accept the old PASS. This reproduction was
  derived from code, not executed under the review's read-only restriction.
- Initialization has the same lifecycle boundary: `run = Run()` is outside `main()`'s `try`
  (`qualify.py:241-242`). Workspace creation occurs before latest/outcome publication
  (`qualify.py:73-80`); snapshot copying occurs before the handler exists (`qualify.py:81-86`).
  Failures can therefore retain the previous latest or leave an unterminated RUNNING attempt.
- The early-failure control patches `Run.proof` only after successful construction
  (`evidence_controls.py:47-63`), so its passing result does not cover these paths.

This violates the explicit early-failure and stale-prior-success requirements in README instruction
6 and `semantics.md:59-62`. It does **not** invalidate the already sealed successful core proof.
It blocks accepting the qualification command as the promised fail-closed evidence gate.

Required resolution: establish the attempt/latest marker before formatter or work-directory setup,
cover recoverable setup/snapshot/formatter exceptions with terminal failure publication, and archive
formatter diagnostics per attempt. Add focused controls for formatter launch failure and setup or
snapshot failure after a prior success. Those cases must leave default verification rejecting the
latest attempt. Preserve the existing successful and diagnostic runs as historical evidence.

## Substantive findings that support the work

- **Meaningful proof coverage:** constructor, `free`, `minimum`, `scheduleAt`, `cancel` and `dispatch`
  are all verified. Contracts expose exact result categories, changed-slot contents, unrelated-slot
  preservation, cancellation equivalence and minimum-key removal. The frames preserve counters and
  metadata where required. Independent counter limits and strict pre-increment bounds prevent long
  wrap. Invariants include array lengths/non-aliasing, pending sequence uniqueness and due-time
  consistency. This is materially stronger than a standalone minimum-scan proof.
- **Vacuity and trust:** raw feasibility checks report OK at method preconditions, helper-call
  boundaries, branch/return points and loop checkpoints; all six methods finish valid, with zero
  invalid/infeasible/timeout/error/skipped results. There are no explicit `assume` or `skipesc`
  escapes in the selected core. Trust in OpenJML/JDK specifications, Z3 and sequential primitive/
  array semantics remains appropriately scoped. Wrapper minting, observations, runner and retry
  integration are correctly reported as tested-only. Ownership relies on the encapsulated wrapper
  and disciplined access to package-visible core storage, rather than a separate ownership theorem.
- **State and observation semantics:** opaque handles are owner-qualified and cannot be publicly
  constructed; stale and future identities are excluded. Sequence and generation exhaustion are
  separate, with a boundary scenario showing another slot remains usable after retirement. The
  versioned lowest-usable-resource policy acknowledges observable wear/exhaustion effects. The
  reference uses sorted-list head removal and independent tickets; comparisons map to accepted
  schedule identities and exclude candidate/model slot layouts. Diagnostic copies are used for
  within-candidate atomicity only. Inclusive horizon, zero budget and terminal precedence agree
  across prose, implementation and boundary cases.
- **Same-suite fault rejection is real:** the archived XML contains seven executed tests per
  candidate and assertion failures for all eight mutants, with zero test errors. Failure totals are
  ordering 4, generation 3, owner 1, atomicity 2, preservation 4, horizon 4, zero-steps 2 and
  stop-precedence 2. Raw failures concern the intended behavioral differences. The five core faults
  fail actual ESC obligations; the three runner-only faults pass all six core methods. Tool/compile
  failures are not being counted as behavioral kills in this run.
- **Successful-run evidence is bound and inspectable:** immutable snapshots, one-edit mutant copies,
  unchanged grader hashes, per-command input/log bindings and sealed inventory checks support the
  latest recorded result. `make verify` checks current input/tool identities without resealing.
  Four integrity controls pass, including seven tampering subcases. The remaining problem is the
  lifecycle coverage in B1, not evidence that these recorded tests or proofs failed.
- **Claims remain proportionate:** 200 histories are not presented as independent tasks or learning
  evidence. JDK 25 evidence is compilation plus a public-API smoke execution, while the full suite
  runs on JDK 21. T01/T02 recommendations are for empirical calibration; T03–T05 remain deferred.
  The prior narrow gate and optional RAC failure remain historical/explicit debt.

After B1 is repaired and fresh qualification evidence passes its added failure controls, the
substantive proof-and-behavior results support the stated limited T01/T02 calibration handoff.

## Follow-up review — B1 closed

Reviewed the repair on 2026-12-01. **Final verdict: accepted for the stated stateful calibration
scope; no material blockers remain.** This supersedes the initial changes-requested verdict above.

Inspected the revised Makefile, `qualify.py`, `evidence_controls.py`, `verify.py` and POM, and the
new run `20261201T113902Z-a02ebf82`. Compared its input identities with the earlier reviewed run:
all Java implementation, reference and test files and `semantics.md` are byte-identical. Changes
are confined to qualification/verification machinery, formatter evidence and build configuration.

### Why the repair closes B1

- `make qualify` directly invokes the qualification runner, with no preceding formatter prerequisite.
- `Run.__init__` is inert with respect to the filesystem. Inside `main()`'s exception boundary,
  `begin()` first publishes the new RUNNING latest pointer, then creates the attempt directory and
  outcome. Formatter execution, work-directory creation and input freezing follow within that same
  boundary. Recoverable exceptions reach `finish('FAILED', ...)`, which can create the attempt
  directory even when initialization did not finish.
- Formatting archives the eight pre-format Java inputs, its output log and a receipt under the
  attempt. The receipt records exit/error information and before/after active JML annotations,
  including when subprocess launch raises. The successful run's formatter exit is zero, error is
  null, and JML is preserved. Its pre-format and frozen Java hashes match.
- The added control exercises formatter and freeze exceptions separately after a prior PASS,
  checks terminal FAILED publication and the sealed failure inventory, and confirms that default
  verification rejects the failed latest attempt. Another control executes the actual formatter
  function with an injected subprocess-launch exception and checks its archived error receipt/log.
  The existing proof-exception and stale-latest controls remain. These are exception-injection
  controls, not additional successful formatter/tool executions.

### Fresh evidence checked

- Ran only read-only `make verify`: **PASS** for `20261201T113902Z-a02ebf82`, including current
  input/tool identities and the sealed evidence inventory. No qualification was rerun for review.
- Raw ESC and feasibility diagnostics again show six valid methods with no invalid, infeasible,
  timeout, error or skipped methods. The proof boundary and assumptions in the original substantive
  review still apply.
- Baseline raw log/XML show seven tests passing, including 200 jqwik checks. Coverage again records
  3,660 history operations and the required semantic transitions. All eight mutant XML collections
  contain seven executed tests, zero errors/skips and the same assertion-failure totals as before.
  Proof diagnostics continue to distinguish the five rejected core faults from three runner-only
  faults that pass the core proof. JDK 25 compilation/public-API execution pass.
- `evidence-controls.txt` records **six tests, OK, exit 0**. Its frozen control code includes the
  newly reviewed failure paths. The sealed manifest contains 221 entries, including formatter and
  pre-format evidence, and no bytecode or jqwik database entries. The POM now places the jqwik store
  in the separate build directory, and child commands disable Python bytecode creation.

The earlier run and initial review remain historical evidence. The repair supports accepting the
qualification gate and proceeding with the limited T01/T02 empirical-calibration handoff. Wrapper/
runner/retry behavior remains tested-only; task difficulty, learning effects, scored-task readiness
and T03–T05 claims remain outside this acceptance.
