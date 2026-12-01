# Independent cleanup review

Reviewed 2026-12-01 from a fresh conversation context.

## Verdict

**Request changes to the cleanup acceptance boundary. The current kernel calibration evidence is
accepted for its stated development scope.** Two remaining gaps prevent accepting every cleanup
claim: the implementation-lane guard does not freeze all public contract clauses, and one retained
historical PASS archive cannot be verified by the advertised archive command. Neither finding
invalidates the actual proof or behavioral results in `20261201T130609Z-a6e66be8`.

## Checks and results

Inspected the Java kernel, wrapper, reference and history/example adapters; runner, verifier, task
guard, policy, evidence controls and archive adapter; shared `work/support/provenance.py`; cleanup
response, report, README, task design, earlier external cleanup review and current sealed evidence.
No `pasture` directory or private reference project was inspected. No qualification, formatting,
source/tool modification or evidence resealing was performed.

- Read-only `make verify`: **PASS**, current run and raw working-input identities agree.
- Read-only `make verify-tools`: **PASS**, recorded logical tool artifacts/specifications agree with
  the installed tools.
- Inspected actual ESC/feasibility logs: **14 valid methods**, zero invalid/infeasible/timeout/error/
  skipped methods for both baseline layers. These are the six transitions/helpers and eight scalar
  accessors. No `assume`/`skipesc` escapes were found. This review did not rerun ESC or the Java suite.
- Baseline evidence: **11 tests**, **400 histories**, active/lifecycle operation counts **7,567/7,476**,
  capacities **1–8** in both streams, **1,386** generated lifecycle exhaustion outcomes.
- All **nine negative controls** have unchanged-suite assertion failures with zero test errors; the
  five core faults each have 13 valid/one invalid methods and no timeout/error/skipped methods. The
  four wrapper faults and both preserving controls have 14 valid methods. Both preserving controls
  pass behavior. The evidence-control log records **12 tests, OK**; JDK 25 compatibility succeeds.
- Independently compared every extracted archive file with its retained raw original, and every ZIP
  hash with the catalog: **all 12 match**. Historical PASS archives `113902`, `125938` and `130350`
  verify. Historical PASS archive `113204` fails as described below. Failed, proof-only and interrupted
  archives were checked for byte preservation, not promoted to qualified outcomes.

## R1 — High: the edit guard permits strengthened public preconditions

`task_guard.py:6–10` retains only block comments containing the literal text `public invariant` or
`public normal_behavior`, plus selected field declarations. This is not the complete semantic
surface of a JML method contract.

Two in-memory probes against the current source both passed `check_surface`:

1. Insert `/*@ requires time != 123456789; @*/` immediately after the existing scheduling contract,
   before `public int scheduleAt(long time, int value)`.
2. Change `cancel(/*@ nullable @*/ Object issuer, ...)` to `cancel(Object issuer, ...)`.

The first adds a public caller obligation without changing a retained block; adjacent JML contract
comments can continue the same specification. The second removes the explicit nullable input domain,
which is also absent from the retained surface. Line-form `//@` clauses are likewise not captured.
The probes exercised the edit guard only, without modifying files or claiming an end-to-end exploit.

This matters beyond cosmetic equality: feasibility does not reject a satisfiable strengthened
precondition. A solver could exclude an untested input and implement that input incorrectly while
still obtaining a meaningful-looking proof over a reduced domain. The wrapper's null check also
means its null-handle test does not enforce the kernel issuer's nullable contract. Thus the current
claim that `check-candidate` freezes public contracts/input domains is too strong
(`task-design.md:8–17`, `cleanup-response.md:10`).

**Required resolution:** compare the complete public specification/declaration boundary, including
additional block/line clauses, nullness and relevant modifiers, or adopt a restricted candidate
construction that mechanically prevents edits outside approved implementation/proof-support regions.
Add meaningful rejection controls for added satisfiable preconditions and removed nullness, while
retaining acceptance of sound implementation assertions/loop proof support. Frozen requirements
must be the requirements actually consumed by the fixed evaluator. This is required before relying
on this guard for T01/T02 implementation tasks; it is not evidence that the present kernel is wrong.

## R2 — Medium: a retained legacy PASS bundle is not verifiable

For `data/archives/20261201T113204Z-9095371e.zip`, `verify_run` fails at `verify.py:55` with
`FileNotFoundError` for run-root `formatter.json`. This archive predates that receipt location and
contains `inputs/data/format.json` and `inputs/data/format.txt` instead. Its catalog SHA and all 223
archived files match the retained raw run exactly.

The failure is therefore an adapter/schema-compatibility gap, not evidence corruption. It conflicts
with the promise that legacy successful archives remain verifiable (`cleanup-response.md:13`) and
the README's general historical PASS archive-verification instructions. The current round-trip
control exercises only the current schema, so it cannot detect this regression.

**Required resolution:** recognize and validate the actual legacy receipt layout under an explicit
historical adapter, without changing old bytes or granting current-source/current-lifecycle status.
Alternatively, explicitly document this bundle as preservation-only with the precise unsupported
legacy claim. Add archive verification coverage for each retained PASS layout. Preserve the existing
distinction between historical success and present qualification.

## Additional evaluator hardening

`qualify.py:250–254` and `verify.py:194–196` accept a negative proof as soon as one expected
method/obligation line exists with exit code 6. An in-memory probe containing an expected cancel
postcondition failure **and `Timeout: 1`** was accepted by `expected_rejection`. The existing timeout
control checks exit code 124 only. Before reuse as a general fail-closed evaluator, explicitly reject
mixed infrastructure/unknown/timeout/skipped outcomes and check complete negative-proof summaries.
All five actual negative core logs in the current run have clean zero timeout/error/skipped summaries,
so this observation does not undermine their demonstrated semantic rejection.

## Accepted improvements and handoff limits

Private owned arrays and scalar accessors close the ordinary package-level mutation bypass. Public
scheduling/dispatch outcomes are sealed, and unknown observed identities now fail with explanatory
assertions. Active histories remain live while bounded lifecycle histories exercise exhaustion;
generated counts and hand-written scenario markers have distinct, honestly described namespaces.
The sorted-list oracle is algorithmically separate, with authorship independence correctly disclaimed.

The runner formats staged inputs, records raw and formatted identities, binds baseline-plus-overlay
inputs, and publishes attempts before setup. Shared provenance primitives are genuinely used by the
runner and verifier. Artifact verification is portable; live-tool comparison is explicitly optional
and remappable. Compact overlays and byte-preserving archives retain the old observations honestly.

The records correctly say no separate pre-implementation cleanup-plan review occurred. Current
proof scope excludes the wrapper, runner, retry driver, concurrency and external effects. The
implementation and invariant-synthesis lanes are distinguished in task design; actual starting
snapshots, hidden evaluators, fresh solver isolation, unchanged-model difficulty measurements and
matched-budget learning comparisons remain future baseline work. Counts of histories, methods or
mutants are not learning results. T03–T05 and the optional RAC failure remain deferred evidence debt.

Accept the current stateful calibration result and its limited empirical-calibration handoff. Resolve
R1 and R2, or explicitly narrow their affected claims, before declaring the entire cleanup accepted.

## Follow-up review — R1, R2 and mixed-timeout note closed

Reviewed 2026-12-01 against qualification **20261201T131919Z-29f5bb4e**. The findings above describe
the earlier revision and remain historical. **Accepted for the stated cleanup/stateful calibration
scope; no material blockers remain from this review.**

### R1 — closed for the frozen implementation lane

Inspected the revised `task_guard.py` and its use by candidate checking, control qualification and
read-only verification. The surface now retains all non-proof-support block JML, including separate
preconditions, nullness and purity annotations, plus Java field/method/type declaration boundaries.
The closed lane rejects line JML and Java annotations. Proof-support blocks are distinguished and
cannot contain the prohibited domain-changing clauses checked by the guard.

Independently repeated the original in-memory probes: added satisfiable
`requires time != 123456789` and removed `nullable` are both rejected. Additional probes for an
unsatisfiable precondition, removed purity, line JML, Java annotation and changed method parameter
domain are rejected. The sound kernel-assertion variant remains accepted by the guard, and its
archived positive-control proof and behavioral suite both pass. Inspected the added automated
precondition/nullness/annotation rejection cases. These changes close the demonstrated reduced-domain
gap while preserving the intended implementation/proof-support lane. This acceptance does not claim
a general Java/JML sandbox or readiness of the separately deferred invariant-synthesis lane.

### Mixed-timeout classification — closed

Runner and verifier now share `task_guard.expected_rejection`. It requires exit code 6, the expected
method/obligation diagnostic, present zero counts for Timeout/Error/Infeasible/Skipped, and absence
of recognized unsupported/error/UNKNOWN diagnostics. Independently checked that an otherwise proper
semantic failure is accepted, but adding a nonzero count in any of those four categories is rejected;
wrong method, wrong obligation and UNKNOWN probes are also rejected. The automated mixed-timeout
regression is present. All five actual core-negative logs have 13 valid/one invalid methods and zero
infeasible/timeout/error/skipped counts.

### R2 — closed without changing historical evidence

Inspected the schema-1 formatter-receipt adapter: when run-root `formatter.json` is absent, it reads
the original frozen `inputs/data/format.json`. Existing seal/input verification and formatter success/
annotation-preservation checks still apply; schema 2 still requires its run-root receipt. The added
legacy-location regression is present.

Independently invoked `verify.py --archive` for all **six** retained historical PASS archives:
`113204`, `113902`, `125938`, `130350`, `130609` and `131638`; all pass, including the originally
failing `20261201T113204Z-9095371e`. Also compared all **14** archive hashes with the catalog and
every extracted file with its retained raw original: all match byte-for-byte. Historical verification
does not assert equivalence to current sources or retroactively upgrade old lifecycle evidence.

### Current evidence and final disposition

- Read-only `make verify` and `make verify-tools`: **PASS** for the latest run, including current raw
  input identities and remappable live tool identities.
- Inspected baseline ESC and full-feasibility summaries: **14 valid**, zero invalid/infeasible/
  timeout/error/skipped methods. The four wrapper-negative and two positive proof controls also have
  14 valid methods; all nine negative controls satisfy unchanged-suite assertion rejection.
- Baseline and both positive suites: **11 tests**, zero failures/errors/skips. Baseline coverage still
  records **400 histories**, **7,567 active/7,476 lifecycle operations**, capacities **1–8** in both
  streams and **1,386** generated exhaustion outcomes.
- Evidence-control log: **13 tests, OK**. JDK 25 compile/execution commands both exit zero.

This follow-up inspected source, controls and sealed logs and ran read-only verification/probes; it
did not rerun qualification, ESC or the Java suite, modify source/tools, or rewrite sealed evidence.
Only this review and the README assessment/status were updated. No private reference project or
`pasture` directory was inspected.

The cleanup is **done**. T01/T02 may proceed to the limited empirical-calibration work already
described. Scored-task readiness, hidden evaluators, solver isolation, unchanged-model difficulty,
learning-effect measurement, T03–T05 and optional RAC debt retain their documented future/deferred
status. The prior findings do not remain open blockers for this revision.
