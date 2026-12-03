---
slug: concurrency-grader-audit
status: done
plan_review_attempts: 1
---

# Goal

Resolve the contract/grader mismatch in CON1, qualify a separately versioned correction with
diverse valid designs, and regrade all six exact saved candidates. Incorporate all supported
actions and insights from the supplied calibration review, including trustworthy study closeout,
shared controller reliability, eligible-session text capture, compact future evidence and an
actionable handoff to the daily memory tool. The operator confirms the prior calibration is finished.

The [review assessment](review-assessment.md) was completed before this item was created. It
distinguishes confirmed findings, corrected numeric/contextual claims and operator direction.
The alias `concurrency-grade-audit` refers to this same item. No paid model calls are required.

# Instructions

New outputs are relative to `work/concurrency-grader-audit/`. Existing inputs and shared-code paths
beginning `work/` are project-root-relative. Preserve existing sealed evidence, protocols, original
grader bytes, the accepted Sol/JML1 baseline and unrelated user changes. Follow Java/LFM steering;
get fresh-context plan and outcome reviews. Use existing Bubblewrap/JDK21 and evidence primitives.

1. **Freeze and reconcile review inputs.** Save the supplied root `calibration-review.md` byte-for-byte
   under `inputs/`, copy the pre-item diagnostic/logs into `data/review-probe/`, and snapshot original
   episode-tree/grader/protocol hashes in `data/input-manifest.json`. Record R01–R19 dispositions in
   `data/review-disposition.json`; validate numeric tables from native stats and timestamps. Keep CLI
   versus end-to-end clocks distinct and catalog estimates distinct from actual billing. Capture the
   original stale receipt and baseline lineage, and account for unstarted/unjudged cells explicitly.
2. **Specify and implement CON1 grader v2.** Keep the frozen public contract unchanged. Create
   `semantics.md`, `assertion-map.json` and `graders/CON1-v2/Check.java`. Accept both rejection of a
   waiter still queued at close and a pre-close reserved/delivered lease; return any delivered lease
   and assert conservation, single ownership, cancellation/close/FIFO and callback lock boundaries.
   Preserve the old checker in place. Add controlled eager/deferred refund scenarios and a genuinely
   different eager-refund correct implementation under `controls/`. Retain the original deferred
   reference as another valid design. Add isolated leak/double-return/FIFO/lock/close faults; map each
   expected failure to the unchanged contract. `python3 audit.py qualify` records offline command,
   candidate, checker, JVM identities, expected/observed diagnostics and all attempts under
   `data/qualification/`. No compile error, timeout or unrelated assertion counts as intended kill.
3. **Publish the additive regrade.** `python3 audit.py regrade` copies the six sealed candidates to
   evaluator-private workspaces, runs v2 offline, and saves immutable per-episode receipts/logs under
   `data/regrades/`. Reconcile candidate/original-grader/new-grader hashes and original/current
   outcomes. Explicitly adjudicate clustered failures. `audit.py verify` must reject altered source,
   stale success, wrong grader and unsupported verdict changes without rerunning Java. Add an
   anomaly policy/checker covering repeated assertion failures, model-rate reversal and judge/
   mechanical disagreement; an anomaly requests adjudication, not automatic grade reversal.
4. **Unify lifecycle and capture.** Extract the rerun's direct-file CLI observation, heartbeat,
   native-completion linger handling, BaseException signal propagation, owned-process cleanup and
   outer watchdog into `work/support/episode_controller.py`. Wire the shared pilot `episodes.run_cli`
   and main frontier solve/capture plus judge entry points to it; make the rerun consume the shared
   implementation. Publish terminal failure on setup/solver/capture/grading interruption, preserve
   stop reasons, close services and seal after cleanup. Keep model/task/permission policies and paid
   allowance checks. Qualify actual shared entry points with inert transports/fake services and zero
   provider calls: normal completion, linger, wall stop, pending ask/form, native/API failure, and
   SIGTERM/SIGINT/SIGALRM in setup, monitoring, capture and grading. Store receipts in
   `data/controller-controls/`. Do not launch an expired original batch.
5. **Qualify text and compact evidence interfaces.** Add a full retained-CLI assistant/tool text
   projection with input/source hashes and coverage metadata to shared support/capture. Test real
   retained CLI streams and sanitized-export rejection; exclude encrypted provider state and avoid
   treating redaction markers as experience. Add `work/support/snapshots.py` for one canonical start
   plus changed/deleted-file snapshots, byte-exact reconstruction, immutable content hashes, safe
   paths and tamper checks. Use it for future shared-controller checkpoints and teach checkpoint
   readers to support the new format; preserve historical full-tree readers. Measure file/storage
   savings on an actual retained Gson sequence without migrating/deleting historical artifacts.
   The daily-memory handoff must specify the remaining end-to-end adapter acceptance gates.
6. **Close the finished calibration coherently.** Add hash-linked terminal annotation for
   `JML1-sol-r1-48167d45` outside its original directory. Update readers so the annotated cell is
   effectively interrupted, never live or a model proof failure. Produce missing
   `work/capability-frontier-calibration/report.md`, `data/summary.json`, closure/verification and
   phase-cost records. Show original and v2 CON1 results, genuine JVM1 Luna r3 two-slot fault, four
   unstarted JML1 cells, zero judges and the separate accepted Sol baseline (15 physical attempts).
   Explain selection failure, descriptive JML effort ratios, pilot judge ceiling/packaging/parser
   lessons, unknown billing and no controlled learning effect. Preserve the original quality band as
   historical; future thresholds need measured baselines. Update readable README Results/Assessment
   and completion/index bookkeeping after independent review accepts the bounded closed-study
   result. Do not imply full-matrix execution or a successful frontier was found.
7. **Verify and hand off.** `audit.py verify` must check frozen historical closure identities,
   regrade derivation, assertions/control results, effective interruption status, report/summary
   derivation and shared-controller/text/snapshot control receipts. Run appropriate Python/Java
   checks, local links/JSON and whitespace checks. Write `daily-memory-handoff.md` with qualified
   interfaces, remaining gates, validity/anomaly policy and the measured-baseline threshold/cost
   agenda. Record study limitations and all R01–R19 dispositions. Obtain independent
   `asta-assistant-review-work` assessment, index the closed calibration and audit, and save focused
   commits if Git identity permits. Never stage unrelated concept/root-review/tooling changes or
   rewrite prior history. The next project direction is the daily memory prototype; no paid calls,
   further frontier search or memory-tool implementation is part of this audit.

## Acceptance

- Corrected versioned CON1 grading with reproducible contract-based positive/negative controls and
  exact-candidate regrades, preserving original evidence and the unchanged task contract.
- Shared lifecycle/capture fixes and text/snapshot interfaces exercised without model calls.
- Finished calibration report/status/index with explicit interruption, missing-data and negative
  selection results, plus an actionable daily-memory handoff and independent review.

# Results

## Summary

The supplied review was analyzed before registration. All 19 findings/actions have a disposition;
numeric and temporal qualifications are explicit in [review-assessment.md](review-assessment.md).
The formal, versioned offline regrade accepts all six CON1 candidates: **Luna 3/3 and Sol 3/3**.
Five original semantic-failure labels were false rejections caused by a timing assumption absent
from the written contract. Original task, grader, protocol, episode and baseline bytes are retained.

Two genuinely different correct designs pass the corrected checker; eight isolated faults fail
their intended mapped assertions. A separate unwitnessed-order counterexample is unresolved and
nonaccepted, rather than silently treated as a legal grant or model failure. The
[independent oracle review](oracle-review.md) identified three verifier/oracle issues, all corrected
and closed; its 25 in-memory negative probes were rejected. Eleven permanent integrity controls also
pass, including empty/duplicate sets, wrong source/scenario/checker, changed verdict and resealed
actor corruption.

The safe controller is shared by pilot/frontier solvers, judges and the baseline adapter. Its
29 zero-provider cases cover direct capture, native-success linger, wall caps, pending permissions
and forms, API failures, signals during setup/monitor/capture/grading, pre-inner-try setup failure,
and protected terminal publication/cleanup. They also cover TERM-resistant process-group members
after a leader exits, and signal/cleanup failure after judge-score publication. Partial failed
scores remain unqualified and cannot be promoted by format recovery. Retained CLI text is qualified as a public transcript
projection; sanitized exports and marker-only text are rejected. The projection is evidence-only
until a real daily adapter establishes session eligibility.

Compact snapshots round-trip **32 actual Gson trees**, including CRLF and binary bytes. The
demonstration represents **5,080 file copies / 36,694,241 bytes** with **275 objects / 1,950,208 bytes**.
Deletion, path traversal, symlink, overwrite and blob-corruption controls pass. New shared-controller
checkpoints use canonical starts and deltas; historical full-tree readers remain supported. Final
candidate layout migration is explicitly a later integration step, not an accomplished deletion.
Atomic publication controls additionally interrupt blob/record creation, writing and post-install
cleanup; identical retries succeed without exposing partial final digest paths.
Superseded synthetic development fixtures from this audit are retained in verified byte-preserving
archives to reduce working-tree review burden. [Artifact access](artifact-access.md) documents
member hashes, original roots and restoration; active fixtures remain directly readable.

The previously finished calibration now has a [report](../capability-frontier-calibration/report.md),
derived summary, cost records and closed-study verifier. It reports no accepted frontier, 15
physical solver attempts, 13 evaluated matrix candidates, one annotated interruption, four
unstarted cells and zero judge assessments. The successful Sol/JML1 baseline remains separate.
The initial quality band is preserved historically; future thresholds need measured baselines.
The next direction and remaining real integration gates are in [daily-memory-handoff.md](daily-memory-handoff.md).

## Artifacts

- `inputs/calibration-review.md`, `data/input-manifest.json`, `data/review-probe/` and
  `data/review-disposition.json`: supplied review, pre-item diagnostic, frozen historical identities
  and R01–R19 reconciliation.
- `semantics.md`, `assertion-map.json`, `graders/CON1-v2/`, `controls/early-refund/`,
  `data/qualification.json`, `data/regrades.json`: contract mapping, diverse valid controls,
  isolated faults, ordering adjudication and exact-candidate old/current results.
- `data/controller-controls.json`, `data/integrity-controls.json`, `data/snapshot-controls.json`:
  zero-provider lifecycle, semantic-provenance and compact replay checks.
- `work/support/{episode_controller.py,session_text.py,snapshots.py}`: shared lifecycle, transcript
  and compact-checkpoint interfaces, wired into the existing solver/judge/baseline paths.
- `data/anomaly-review.json`, `data/cost-ledger.json`, `data/verification.json`, `report.md` and
  `daily-memory-handoff.md`: audit signals/adjudication, known offline resources, verification,
  readable findings and next-milestone acceptance gates.
- `../capability-frontier-calibration/data/adjudications/`: effective terminal annotation for the
  original running receipt, linked to preserved bytes rather than rewriting the receipt.

## Commands and deviations

Executed `audit.py qualify`, `audit.py regrade`, `audit.py verify`, `controller_checks.py`,
`snapshot_checks.py`, `integrity_checks.py`, `finalize.py` and the calibration `closeout.py`, using
`PYTHONDONTWRITEBYTECODE=1 python3` from the project root. Java controls/regrades use the existing
JDK 21 in offline Bubblewrap views. Compiler errors, outer timeouts and unrelated assertions do
not count as intended mutant kills.

The initial corrected checker did not establish the order of every late successful grant. Fresh
review prompted an explicit pre-close witness; ambiguous late success is now a harness/adjudication
result. Fresh review also found vacuous verification sets and incomplete source/scenario binding;
exact membership, source recipes, command suffixes and original-checker counterexample checks now
reject those counterexamples. Initial and revised qualification/regrade attempts remain retained.

The [shared-controller review](controller-review.md) identified surviving process-group members,
interrupted CAS publication and failed partial-score reporting gaps. All three are corrected and
independently closed after actual zero-provider regressions. Historical pilot verification and the
accepted Sol/JML1 baseline still pass read-only verification.

No experimental solver, judge or distillation calls were made. Agent authoring/review use is not
fully metered and is not asserted to be zero. Catalog estimates are not actual Copilot billing.
Git author discovery still reports `Author identity unknown`; no identity was invented. Unrelated
concept edits, root review deletions and tooling changes are preserved.

# Assessment

## Verdict
accomplished

## Reasoning
Independent final review on 2026-12-03 explicitly loaded `asta-assistant-review-work` and
checked the Goal, Results, plan, artifacts and all R01–R19 dispositions. The unchanged-contract
CON1-v2 correction is supported by two distinct passing designs, eight intended fault failures
and six exact-candidate passing regrades. The late unwitnessed grant remains unresolved and
nonaccepted. Read-only `audit.py verify` passes, including historical byte identities and the
closed-study derivation. The focused oracle/controller reviews' corrections agree with current
sources and retained evidence; no blocking finding remains in this bounded scope.

Independent checks also reconcile the 29 zero-provider controller receipts and current dependency
hashes, unqualified/unrecovered failed partial scores, exact retained text projection, 32 snapshot
reconstructions and measured storage totals, all 19 dispositions, named artifacts and local links.
Pilot and separate Sol baseline read-only verification pass. The report and handoff preserve the
negative selection outcome and distinguish qualified interfaces from remaining daily-adapter
integration. Completion/index bookkeeping follows this assessment; saving remains constrained by
the confirmed unset Git author identity. See [final-review.md](final-review.md) for scope and checks.

## Recommended next status
done

# Review Notes

Fresh-context plan review (2026-12-03), using `asta-assistant-review-plan`: **approved, ready**;
all seven steps pass concreteness, tool fit, dependencies, artifacts, scope and realism against
the supplied root review, R01–R19 assessment, retained seven-actor diagnostic, task contract,
grader, shared entry points and historical receipts. The plan preserves original evidence,
distinguishes CLI from total elapsed time, and provides bounded offline qualification for the
versioned regrade, shared lifecycle/text/snapshot interfaces and closed-study handoff; the operator's
finished-calibration, daily-memory-next and provisional-band decisions are respected.
