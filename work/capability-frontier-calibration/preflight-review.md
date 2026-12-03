# Fresh-context pre-solver review

**Disposition: BLOCKING ISSUES for JVM1 and CON1.** JML1 is qualified at the
requirements/contract/oracle-design level, subject to completion and inspection of
its already-running offline controls. This is a static preflight assessment, not
empirical difficulty certification or approval of the complete calibration lifecycle.

Reviewed on 2026-12-02: README step 5, LFM steering, `build_tasks.py`, `frontier.py`,
`protocol.json`, all public task files, references and graders, the inherited rubric
and candidate-inventory helper, and available control results/logs. Loaded the
OpenJML skill and read its operations reference. No paid calls, builds, controls,
implementation changes, or delegation were performed. Only this review was written.
Code counterexamples below are source-level deductions; they were not executed.

## Blocking findings

### B1 — JVM1 reference and rejection oracle do not implement the stated structural-reference requirement

**Locations:** `tasks/JVM1/task.md:3`, `build_tasks.py:8`,
`reference/JVM1/FieldRewriter.java:52-58,63,78-79,84`,
`graders/JVM1/Check.java:44-49`.

The brief explicitly requires rejection of invalid structural references. The
reference skips constant-pool reference payloads, `this_class`, `super_class`,
interface indices, and method name/descriptor indices. Even the target's
`CONSTANT_String` is checked only for tag 8, not for its referenced UTF entry.

Concrete counterexamples, starting from the grader's valid Fixture class:

* Set `this_class` to zero, leaving the rest unchanged. The reference skips this
  index and returns output rather than throwing `IllegalArgumentException`.
* Set the UTF index inside the target's `CONSTANT_String` to zero. The reference
  checks the outer constant's tag but never validates that inner index.

These are malformed class-file structure, not demands for bytecode verification.
The grader's malformed inputs cover truncation, magic, and a bad tag, but none of
these reference faults. Existing successful reference controls therefore do not
establish conformance to the published rejection rule.

**Required before JVM1 calls:** define the precise structural-reference validation
boundary, align reference and brief with it, and add independent malformed-reference
fixtures that check rejection and input immutability. Preserve the approved task
semantics; do not silently grade a weaker interpretation.

The same grader also has important preservation coverage gaps: its original
field/attribute names are ASCII; Unicode appears only as replacement values, so it
does not distinguish modified-UTF decoding from ordinary UTF decoding for a
supplementary-character target name. It has no custom opaque-attribute fixture,
no byte-level Code/payload preservation comparison, and no pool-exhaustion fixture.
Those omissions matter to the named task, beyond the demonstrated rejection
mismatch. Add focused fixtures rather than relying solely on observable behavior
of this one simple generated class.

### B2 — CON1's grade can miss ordinary violations of explicit concurrency obligations

**Locations:** `tasks/CON1/task.md:3`, `graders/CON1/Check.java:23-74`,
`reference/CON1/AsyncPermits.java:24-31,55-72`.

The paused reserved-delivery cancellation schedule is valuable, including its
close variant. FIFO, successful-completion callback lock freedom, and aggregate
capacity stress also have meaningful checks. However:

1. Every double close of an individual lease is sequential. The six workers each
   own different leases. Replacing the atomic compare-and-set with separate
   `returned.get()` / `returned.set(true)` operations would preserve all currently
   exercised same-lease schedules, yet two concurrent callers can both return the
   same permit. This violates the public thread-safe/idempotent lease obligation.
2. No factory invocation checks lock freedom. Moving `factory.get()` under the
   pool lock is a straightforward contract-breaking change that the supplied
   factories do not expose.
3. Exceptional completion during pool closure has no callback lock-boundary
   check. Moving queued `completeExceptionally` calls under the lock is likewise
   not distinguished by the current close assertions.
4. The only controlled reserved-delivery/close schedule cancels the reservation
   first. There is no positive case establishing that a noncancelled reservation
   survives close, or cancellation-loses-after-delivery ownership conservation.

These are normal implementation mistakes in the requested repair domain, not
adversarial solver behavior. The supplementary stress cannot cover paths it never
executes, particularly shared-lease close and exceptional callbacks.

**Required before CON1 calls:** add controlled factory and exceptional-callback
lock-freedom scenarios using the existing cross-thread observer pattern; add the
noncancelled reserved-delivery/close and delivery-before-cancel schedules; and add
shared-lease concurrent-close evidence with an appropriate schedule exploration or
targeted concurrency check. Include separate semantic fault controls for these
obligations so one combined faulty starter cannot stand in for all of them.

## JML1 assessment

The frozen contract is substantive. It specifies rejection iff the request is
invalid or an interior split lacks capacity, atomic rejection over **all** cells,
exact returned size, exact per-cell removal/trim/split behavior, suffix
preservation, and valid ordered output. Distinct arrays, selected valid slot,
capacity at most 64, and strict separation are explicit input assumptions. Valid
`Long.MAX_VALUE` endpoints need no overflowing endpoint arithmetic in the reference.

The reference appears consistent with those cases. Its loop annotations establish
shifted regions and unchanged cells; no assume, skipesc, helper escape, external
specification, or changed arithmetic was found in the supplied implementation.
The grader independently builds list results for 4,000 deterministic seeded
cases. Its behavioral deletion check omits the vacated cell at old `size-1`, but
the frozen universal postcondition covers that cell, so this is not presently a
blocking semantic gap when full ESC is required.

`frontier.py:110-120` requires both ESC and full feasibility, safe code/bigint spec
arithmetic, two valid methods, and zero Invalid/Infeasible/Timeout/Error/Skipped
counts. The frozen-prefix guard protects the existing contract/signature and
rejects named proof escapes. This review is of the supplied sources and intended
proof path, not certification of every possible candidate annotation.

The available reference ESC log reports two methods valid with no warnings. The
feasibility log was still progressing when inspected. **Do not interpret the
unfinished control batch or its interim `pass:false` as a failed or missing
qualification result.** Final logs and seals still need the normal completion
inspection, including ignored/unsupported warnings, before JML1 solver dispatch.

## Evidence scope and calibration decision

* Available controls already record reference/preserving passes and starter-fault
  rejection for JVM1 and CON1; their behavior logs report 67 and 54 assertions.
  These results do not resolve B1/B2.
* `controls()` uses a trailing newline as its only preserving variant. That checks
  harmless textual variation, not acceptance of an alternate implementation.
  More useful preserving variants and isolated faults would strengthen the
  control evidence; the source-level issues above are the blocking reasons.
* The protocol preserves Luna **0/3**, Sol **at least 2/3**, three named judges,
  and the **10–14/20** successful-Sol median band. No observed separation or
  quality-band result exists in the material reviewed, and none is inferred.
* `calibrate.py` currently dispatches only controls and solve; judge, batch,
  verify, and report explicitly remain unimplemented in the inspected snapshot.
  End-to-end blinding, aggregation, rejection controls, and reporting therefore
  are outside this review's qualification claim.

Resolve the affected family findings and requalify/freeze changed inputs before
spending solver calls on those families. JML1 has no identified contract/oracle
design blocker in this review, conditional on its in-progress controls completing
successfully. Empirical acceptance remains an outcome of the frozen replicated
experiment, not a conclusion of this preflight.

## Follow-up static review — B1/B2 corrections (2026-12-02)

**Updated disposition: B1 and B2 CLOSED at the static correction/design level;
one concrete negative-control issue remains (C1 below). Solver-batch approval is
still pending successful final controls and independent inspection of their logs.**

Read `preflight-response.md`, the updated `build_tasks.py`, JVM1 reference, both
JVM1/CON1 graders, and `frontier.py` including its control mutations. This review
does not rely on the generated task files matching yet: regeneration before
controls/freeze is explicitly planned. No implementation, build, control,
delegation, or model call was performed; only this appendix was written. Earlier
findings and evidence snapshots above remain as historical review records.

### B1 static closure

The reference now records and validates typed pool links, including the String
to UTF link, validates class/interface and member name/descriptor indices, and
checks canonical modified UTF by re-encoding. Both original concrete malformed
reference counterexamples are rejected by the new code. The generator states the
parsed structural boundary and excludes bootstrap/nested opaque-payload semantics
from that boundary. It also makes stable indices/suffix layout explicit, aligning
the new byte-preservation check with public requirements.

The grader now includes zero/wrong-tag class links, a zero String-to-UTF link,
a supplementary-character field identifier, pool exhaustion, an unknown class
attribute, and suffix byte comparison with only the target index masked. These
are meaningful additions tied to B1, not implementation-mirroring assertions.
No remaining B1 static blocker was identified. Reference/preserving acceptance,
fault rejection, fixture validity, and public-command success must still be
demonstrated on regenerated inputs.

### B2 static closure

The new factory and exceptional-close callback checks use cross-thread pool
observations, so moving those user-code paths under the pool lock becomes
observable. The latch-controlled delivery now also tests a noncancelled reserved
grant spanning close, failed cancellation after delivery, preserved ownership,
and permit return. The barrier-started 120 rounds of eight callers closing the
same lease exercise the previously absent shared-lease case and propagate worker
failures. This is targeted bounded concurrency evidence, not deterministic
coverage of every internal race or a linearizability proof.

The executable preserving variants and separated factory-lock, exception-lock,
and widened shared-close mutations materially improve control design. These
changes address the original B2 omissions at static level. Their sensitivity and
runtime stability remain subject to the actual control batch, including C1.

### C1 — post-close-grant negative control does not fault at the scheduled boundary

**Locations:** `frontier.py:180-181`, `graders/CON1/Check.java:104-115`.

The mutation changes the delivery condition to
`if (closed || !future.complete(lease))`. In `reservedSurvivesClose`, however:

1. The releaser evaluates `closed` as false and enters `paused.complete(lease)`.
2. The completion override signals `entered` and waits.
3. Only then does the main thread close the pool and release the pause.
4. `super.complete` succeeds; the already-evaluated `closed` operand is not read
   again. No refund or dropped delivery occurs in this schedule.

The cancelled reserved-delivery/close case has the same ordering of that read;
the other checks do not force closure between reservation and this new check.
Consequently this mutation is not deterministically distinguished by the new
schedule and can return `complete`, while `controls()` requires
`semantic_failure`. This is a concrete control-placement mismatch, not evidence
of a faulty reference or model failure.

**Required before approving the control evidence:** use a negative mutation whose
fault actually occurs at the controlled post-delay boundary, or add control of
the interval between reservation and the mutant's closure decision. Verify that
the isolated fault is rejected for its intended ownership/delivery violation.
Do not treat incidental timing failure or the expected-result label as evidence
that this obligation was exercised.

### Remaining qualification gates

Regenerate public bundles; run the corrected controls serially; inspect exact
input snapshots, reference/preserving passes, isolated-fault failures and public
commands; then freeze the matching manifest/tool/rubric identities. Final logs
have not been certified by this follow-up. JML1 remains unqualified for dispatch
until a frozen full-ESC/full-feasibility command actually succeeds without
timeouts, unknown/unsupported results, skips, or weakened properties. The
reported feasibility configuration work is a tool-qualification issue, not a
solver failure. End-to-end lifecycle qualification remains outside the B1/B2
static closure. Luna 0/3, Sol at least 2/3 and the three-judge 10–14/20 median
remain empirical criteria with no assumed gap.

## Follow-up static review — C1 correction and JML domain reformulation (2026-12-02)

**Static disposition: C1 CLOSED; B1/B2 remain statically closed. No new logical
or semantic blocker was identified in these changes. Paid dispatch is NOT
approved by this review: the running 14-control batch and its final logs require
separate completed-evidence review.**

Read the additional response notes, current control/proof commands in
`frontier.py`, `build_tasks.py`, the reference and generated starting JML1
contracts, and the CON1 reserved-delivery schedule. Only this appendix was
written. No implementation, build, control, model call, or other write occurred.
The initial review and both its findings and subsequent dispositions are retained.

### C1 correction

`frontier.py:185-187` now completes the future first and, if completion succeeded
after closure, prematurely calls `lease.close()`. This mutation actually violates
ownership at the controlled boundary. In `reservedSurvivesClose`, closure precedes
release of the completion latch; that latch establishes visibility of closure to
the releaser. Successful delivery then triggers the mutant's early permit return.
After the releaser finishes, `pool.available()` is 1 instead of the required 0
while the client still owns the delivered lease. The assertion at
`graders/CON1/Check.java:114` therefore targets the intended semantic fault, unlike
the earlier pre-pause read. Runtime rejection must still be confirmed in the
isolated control log.

### JML1 original-domain preservation

Let **P** denote the retained array/nullness/distinctness/length/capacity/size/slot
preconditions, **V** the old populated-interval validity predicate, and **O** the
old strict-order predicate. The original precondition was `P && V && O`; the new
precondition is P. The unconditional rejection equivalence, all-cell rejection
atomicity, exact size formula, exact all-cell transform, result bounds, frame,
normal behavior, and method signature are retained in both reference and start.

The two revised postconditions are precisely:

* successful result and old V imply new V;
* successful result and old O imply new O.

For every original-domain call, V and O hold at entry. Their `\old` forms in the
new antecedents are therefore true, recovering both original successful-result
guarantees. Rejection still preserves every cell without either condition. Thus
the new contract implies the original contract on its entire original domain;
it also imposes the unchanged exact transform on the larger P domain. This is
not a weakening of the original-domain proof obligation. The implications are
separate, so neither validity preservation nor ordering preservation can be
discarded merely because the other input predicate fails.

The reference's transformations remain consistent with the broader domain:
success itself establishes `old lo[slot] <= from < to <= old hi[slot]`, making the
selected interval valid even when other entries are not. That fact also supplies
the bridge needed to preserve neighboring order on exact removal. No endpoint
increment/subtraction was introduced; capacity remains 64 and Long.MAX_VALUE
support is preserved. No new assumption, skipped method, proof escape, changed
arithmetic, or reduced feasibility scope was found in the inspected changes.

Both public commands and the evaluator retain safe code/bigint spec arithmetic,
ESC and `--check-feasibility=all`; diagnostic flags and strict summary/warning
rejection are visible in the evaluator. Actual proof success and tool support
remain matters for the final logs. The running controls are pending evidence,
not missing evidence or a failure. Their successful completion, including the
false-assertion proof control and corrected C1 control, and separate inspection
of exact frozen identities are still required before paid solver dispatch.

## Final completed-evidence review — APPROVED FOR CALIBRATION (2026-12-02)

**Qualified task IDs: JVM1, CON1, JML1. No remaining pre-solver task/control
qualification blocker was identified.** This disposition supersedes the pending
dispatch dispositions above for the exact constellation identified here; the
original findings, corrections, and failed qualification history remain retained.

Approved manifest: `data/manifest.json`

```text
SHA-256 9fb668f6acadd2be0b31278c982f737cb4d8896796adeaabf7bd81507d3b7a4f
```

This is independent pre-solver qualification approval for the frozen baseline
calibration: three fresh runs per solver/task, **18 solver episodes and 54 judge
assessments**, using the existing protocol, rubric and acceptance criteria. It
permits creation of the matching machine approval receipt and dispatch under the
existing frozen-input/runtime gates. It is not approval of any changed task or
an empirical acceptance result. Later candidate, judge, integrity-control and
outcome evidence still require their prescribed verification and final review.

### Read-only verification performed

Ran `assessment.verify_controls()` using `python3 -B`: **pass, 14 controls**, with
qualified tasks CON1/JML1/JVM1. This checked the complete distinct control matrix,
sealed grade results, stored candidate identities, current reference and grader
identities, command-log hashes, positive/negative verdicts, and each family's
successful public reference command. Additional read-only checks confirmed:

* Every manifest bundle/reference/grader inventory matches current files; current
  generated bundles also equal `build_tasks.bundle()` exactly.
* Manifest protocol and control-receipt hashes match, and the protocol's frozen
  rubric hash matches the actual rubric.
* Every retained control input's nonimplementation files match the current
  public bundle, including the public brief and tool commands.
* The JML reference and preserving grades identify the current proof launcher;
  their actual proof arguments and strict summaries were inspected.
* No solver outcome exists at review time. No build, solver/judge/model call,
  implementation change, delegation, staging change, or approval-receipt write
  was performed by this review. Only this review appendix was written.

### Family composition and B1/B2/C1 closure evidence

The approved receipt composes **JVM1's three controls from `b310abc7`** with
**CON1's seven and JML1's four controls from `d7e6d19f`**. This composition is
acceptable: the current references/graders and canonical public inputs are bound
to the retained evidence, with no duplicate or omitted control cell. It is
family-level requalification after a JVM-only correction, not selection among
solver attempts.

**JVM1:** the latest reference includes the missing-superclass check, allowing
zero only for Object or a module class, and the grader explicitly corrupts the
Fixture superclass to zero. Reference and executable preserving variant pass
**82 checks**; the starter fails semantically on a valid input (`constant tag`).
The reviewed typed-link rejection, Unicode field-name decoding, pool exhaustion,
opaque-attribute fixture, suffix/Code preservation, and shared-entry isolation
checks remain present. The reference public command succeeds. B1 is closed with
completed qualification evidence.

**CON1:** reference and preserving variant pass **1,141 checks**. Separate
factory-under-lock and exceptional-completion-under-lock faults fail at the
cross-thread lock-boundary observations; the widened shared-close fault fails
`concurrent closes conserve one permit`. The corrected C1 stored source matches
the intended complete-then-premature-return mutation, and its actual log fails
`delivered ownership preserved after close` in `reservedSurvivesClose`. The
starter also fails semantically, and the public reference command succeeds.
B2 and C1 are closed with completed evidence. Concurrency qualification covers
the controlled boundary schedules and bounded targeted/stress runs; it is not
exhaustive Java Memory Model or linearizability verification.

**JML1:** both reference and the actual `int i = size + 0` preserving variant pass
4,000 behavioral cases, full ESC, and `--check-feasibility=all`. Each proof run
reports **Valid 2; Invalid/Infeasible/Timeout/Error/Skipped all 0**, with exit 0.
Each full-feasibility log contains **42/42 OK points** (10 constructor and 32
reserveAt), including both shift loops, split return and program exit. There are
no warning/verification-failure, unknown, ignored-clause or not-implemented
diagnostics in these positive proof logs. Arguments retain safe code/bigint spec
arithmetic and full feasibility; no timeout is treated as proof.

The false-assertion control passes all behavioral cases but fails ESC at its
`assert false`, with **exit 6, Valid 1, Invalid 1**, establishing a meaningful
proof gate independent of behavior. The starter fails the behavioral size
oracle. The full public reference command also passes smoke, ESC and feasibility.
The prior static argument that the broadened contract preserves every original-
domain guarantee remains applicable. Earlier failed proof configurations are
historical diagnostics, not the qualification result used here.

### Empirical scope

The model gap and score band remain **unknown**. Per-task acceptance is still
exactly Luna **0/3**, Sol **at least 2/3**, and median successful-Sol judge total
**10–14/20** across the three specified judges. All fixed replications and failures
must be retained. Approval establishes that these task instances have meaningful
qualified mechanical grading within the reviewed scope; it does not certify
their difficulty or predict that any instance will meet the empirical target.
