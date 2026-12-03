# Fresh-context adversarial review: CON1-v2

Date: 2026-12-03. Scope: the CON1-v2 semantics, assertion map, checker, eager-refund
control, qualification/regrade adapter and retained results; the unchanged CON1 task,
reference, original checker and selected saved candidates. This is a review of this
part only, not a parent-work completion assessment.

## Conclusion

The contract correction is justified, and the retained results support **six passing
offline regrades, two passing architectural alternatives and eight mapped fault
kills**. Historical byte verification passes. However, the relaxed handoff oracle
does not establish the ordering that makes its successful outcome legal, and the
read-only verifier has concrete completeness and provenance gaps. Address the
findings below before treating CON1-v2 as a fully qualified, self-checking oracle.

These findings do not establish that any retained candidate is incorrect or that
the retained evidence was altered.

## Findings

### R1 — Blocking: successful handoff is accepted without a pre-close reservation witness

Location: `graders/CON1-v2/Check.java:63–79`, especially lines 69–76;
`semantics.md:16–22`.

The semantics correctly allow success only when `next` owned a reservation or lease
**before close**. The executable branch instead accepts any eventual successful
`next`, after `pool.close()` and after the paused completion resumes. The
`LEGAL_OUTCOME pre-close-grant eager-refund` message is inferred from success,
not from an observation establishing reservation order.

A concrete illegal history accepted by the assertions in this scenario is:

1. The paused request owns the sole reservation; cancellation wins, with refund
   deferred. `next` remains queued.
2. `close()` returns after stopping new acquisitions, but incorrectly retains
   `next` for a later handoff instead of rejecting it.
3. The paused completion resumes and loses. Its refund incorrectly reserves and
   delivers `next` despite the completed close.
4. `next` succeeds; `available()` is zero. Closing its lease twice restores one
   permit. A fresh acquisition after close is rejected.

Every assertion in `handoff(true)` accepts those observations, although step 3
violates the task. This is specifically the distinction relaxed by v2, not a
request for universal schedule coverage. The other scenarios do not combine a
cancelled in-flight reservation, a queued successor and close. A faulty design
whose shutdown drain mishandles only this combination is not excluded by them.

Required follow-up: connect the success alternative to evidence of reservation
ordering, and qualify it against an isolated post-close queued-grant fault.
Preserve the legal case where reservation precedes close but delivery follows it;
requiring `next.isDone()` before close would introduce another timing false fail.
The history above is a source-level counterexample to the local oracle; no new
Java build or mutant execution was performed during this review.

### R2 — Blocking: `verify()` accepts missing or duplicated qualification/regrade coverage

Location: `audit.py:141–161`.

Verification iterates whatever rows the summary supplies. It does not enforce the
expected control identities, unique result paths, or exact correspondence to the
six original CON1 episode IDs. The six-row check in `regrade()` does not protect
later read-only verification.

Read-only negative probes replaced only the dictionaries returned by `f.load` in
memory, leaving every disk byte unchanged:

| In-memory summary change | `verify()` result |
| --- | --- |
| Qualification `rows = []` | `pass`, `qualification_controls: 0` |
| Regrade `rows = []` | `pass`, `regrades: 0` |
| Repeat the first valid regrade row six times | `pass`, `regrades: 6` |

The last probe demonstrates why a length check alone is insufficient. Neither
summary is sealed by this function; the regrade summary's qualification digest
does not enforce regrade membership, and qualification membership needs its own
semantic check even when its digest is consistently published.

Required follow-up: enforce the exact, unique positive/fault-control roster and
expected scenario/assertion pairs; compare unique regrade IDs with the original
CON1 input set. Reject omissions, duplicates and unexpected identities.

### R3 — Blocking for provenance claims: qualification source and counterexample bindings are not verified

Location: `audit.py:143–150`; source identities recorded at lines 64–66;
counterexample recorded at lines 105–112.

The verifier checks control result/log seals and checker identity, but never
compares a qualification result's `source_sha256` with the named positive source
or stored mutant input. It also does not verify the scenario/command association,
reconstruct the one-fault recipes, or load and verify
`original_checker_counterexample` at all. The original-input manifest protects
historical inputs, not the new eager control and sibling mutant-input files.

Consequently, editing the new eager control or a stored mutant input leaves the
existing `verify()` checks unaffected. Removing or altering the old-checker
counterexample likewise has no effect on verification. Sealing each result
directory does not bind source files outside that directory to the named actor.

Required follow-up: check each actor's expected source identity and scenario,
validate retained mutant inputs against their exact recipes, and verify the
counterexample's seal, source, original-checker identity, command outcomes and
expected false-rejection diagnostic. Also reconcile the regrade summary's
`original_result_sha256`, `original_checker_sha256`, model and replicate with the
protected originals; these fields are currently recorded but unchecked.

## Positive evidence independently checked

- The frozen task permits both refund timings. It protects pre-close
  reservations and delivered ownership; it does not prescribe deferred refund.
- The two positive controls have materially different ownership strategies:
  reference-local atomic lease return with deferred unsuccessful-delivery refund,
  versus request lifecycle transitions with cancellation-triggered eager refund.
- Both positive source hashes match their recorded results. Their logs show the
  deferred and eager outcomes respectively, followed by `CHECK_PASS`.
- All eight retained mutant inputs match the exact single-replacement recipes
  evaluated from `qualify()` against the unchanged reference. Each source hash,
  isolated scenario, expected assertion and recorded semantic failure agrees.
- The original-checker eager-control counterexample currently has a valid seal,
  matches the eager source and original checker, and retains the diagnostic
  `close resolves queued waiter`. Its generic `harness_failure` classification
  comes from using the v2 assertion parser on the old checker's unnumbered
  assertion; the retained diagnostic supports the intended false-rejection claim.
- All six regrade logs report `CHECK_PASS`: five show eager pre-close-grant
  messages and Luna r3 shows the deferred outcome. Original-result hashes,
  original-checker hashes, model names and replicate metadata currently agree
  with the protected originals. These manual checks do not repair R2/R3.
- `audit.py verify` passes with `regrades: 6`, `qualification_controls: 10`,
  `historical_bytes_unchanged: true`, and `paid_model_calls: 0`.

## Method and limits

Applied steering LFM's fresh-context challenge to the contract/oracle boundary
and evidence bindings. Read the scoped artifacts and root calibration review;
inspected the saved Sol r1 eager and Luna r3 deferred implementations. Ran
`PYTHONDONTWRITEBYTECODE=1 python3 work/concurrency-grader-audit/audit.py verify`
and read-only Python checks of retained artifacts and in-memory verifier inputs.
The initial `python` invocation was unavailable; `python3` succeeded.

No model calls, Java builds, regrades, qualification reruns or delegation occurred.
Only this review file was written. Finite schedules remain finite evidence, as
already stated in the semantics. Shared-controller, closeout and lifecycle work
were outside this review.

## Follow-up re-review — original blockers closed

Date: 2026-12-03. This section supersedes the blocking status of R1–R3 above
for the revised artifacts inspected here. The earlier findings remain as the
historical review record. **All three original blockers are closed; no remaining
blocker was identified in this bounded re-review.**

Reviewed checker SHA-256:
`e8e11480931345020db8b3365a0f4a7c624f9d84c92387261b2ce3499a7dc132`.
Active qualification batch: `data/qualification/d8e6519a/`.

### R1 — Closed with explicit ordering adjudication

`Check.java:65–78` now observes successful completion before invoking close and
requires that witness before accepting success in the cancellation/close fixture.
Unwitnessed late success throws `UNRESOLVED_GRANT_ORDER`; the adapter derives
`harness_failure`, not `complete` or `semantic_failure`, from its retained log.
Thus the illegal history identified in R1 is no longer accepted.

The explicit late-grant fixture reconstructs the reference with the closed drain
guard removed and queued rejection omitted. Its retained execution reaches this
unresolved result. Verification checks the reconstructed source, sealed execution
snapshot, checker/scenario, invocation, logs and diagnostic. This is evidence of
nonacceptance, not a claim that the black-box oracle proves the grant was illegal.

The documented tradeoff is sound: a legal reservation with unwitnessed delayed
delivery may also require adjudication in this fixture. It is not labelled a
model semantic defect. The separate `reserved()` scenario witnesses a completion
attempt before close and checks delayed successful delivery and retained ownership.
The six saved candidates and both positive strategies have retained, unambiguous
passing executions under the revised checker.

### R2 — Closed by exact roster and episode-set validation

`audit.py:181–195` reconstructs the ten expected control identities, checks both
row count and identity set, validates each expected scenario/assertion, and
requires exactly the six unique original CON1 episode IDs. Count plus set equality
excludes duplicates as well as omissions. The previous empty-control, empty-regrade
and repeated-regrade probes now fail verification. A tenfold duplicate-control
probe also fails.

### R3 — Closed by source reconstruction and execution reconciliation

`verify_execution()` and its callers now bind the sealed execution's stored
`AsyncPermits.java` bytes and source hash to the expected positive source, exact
mutation recipe or original candidate. They check checker/scenario identities,
compilation and behavior invocation, log location/hash, and verdict/assertion
derived from the captured diagnostic. Both counterexamples are verified. Regrade
rows are reconciled with original candidate identities, verdicts, model/replicate
and original result/checker hashes.

The execution-local source snapshots provide the required source binding; the
review does not depend on unsealed sibling staging inputs. Recipe reconstruction
is exercised during verification rather than trusted from summary labels.

### Re-review checks and result

- Read-only `audit.py verify` passes with six regrades, ten qualification controls,
  `ordering_ambiguity_rejected: true` and unchanged historical bytes.
- All 25 in-memory negative probes were rejected. These covered missing/duplicate
  rosters, wrong scenarios/expectations, source/checker hashes, compilation and
  behavior invocations, log hashes, derived verdict/assertion, missing or substituted
  counterexamples, changed mutation recipe, and all eight checked regrade identity
  and adjudication fields exercised by the probes. The probes changed only values
  supplied to the verifier in memory; no evidence files or seals were rewritten.
- Retained logs confirm two passing correct strategies, eight isolated faults
  rejected at their mapped assertions, and six passing saved candidates. Five
  saved candidates show witnessed eager grants; Luna r3 shows deferred refund.
- The old-checker counterexample retains its original false-rejection diagnostic;
  the late-order counterexample retains `UNRESOLVED_GRANT_ORDER` and is nonaccepted.

Only this follow-up section was appended. No builds, model calls, qualification or
regrade reruns, or delegation occurred. This closes the three review findings for
CON1-v2 only; it does not assess other in-progress scope or mark parent work done.
