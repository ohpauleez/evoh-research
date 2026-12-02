# Fresh-context outcome assessment — pilot-v1 corrections

Date: 2026-12-01. Reviewer: fresh-context OpenCode agent, explicitly loaded
`asta-assistant-review-work`. This is a separate-context **agent review**, not external independent
replication or an external third-party outcome review. The earlier `independent-review.md` assesses
historical baseline-v1; it is not acceptance of these revisions.

## Verdict: partial — bounded evidence-contract corrections remain

The revised design substantially fulfills the requested B1–B9 corrections and prototype-first
re-scoping. The central treatment defect is fixed in the emitter, retrieval is brief-only with a real
no-match result, caps await smoke evidence, and the smaller schedule and doubled single-session S
are coherent. Runtime qualification and paid smoke correctly remain next-milestone work. However,
two material gaps remain in the newly delivered evidence contracts/checkers: contradictory pilot
records pass validation, and holdout renewal is not bound to the protocol/instance set it purports
to confirm. These are inexpensive schema/helper corrections within the present scope.

Recommended status: **pending-plan**. Root cause: **other — incomplete semantic constraints on new
pilot evidence fields and holdout lineage**. Resolve P1–P2, regenerate the design receipt and repeat
read-only validation/outcome assessment. This verdict does not call for solver execution, task
authoring, another registry-discovery attempt, Java qualification or stronger pilot isolation.

## Material findings

### P1 — New pilot evidence fields still admit contradictory completed records

**Locations:** `schema_contracts.py:20–25,52–75`, `schemas/notebook.schema.json:1246–1393`,
`schemas/run-manifest.schema.json:354–405`, `validate-artifacts.py:43–48,255–285`.

The schemas add the requested fields, but several essential combinations have no semantic rule.
The following in-memory counterexamples were accepted with `jsonschema==4.26.0`:

1. Copy `examples/notebook-D-complete.json`, then set:

   ```json
   {
     "synthetic": false,
     "evidence_class": "pilot-development",
     "network_mode": "not-applicable",
     "limit_mode": "not-applicable",
     "protocol_freeze_id": null
   }
   ```

   This remains a submitted, completed D probe, yet it declares neither a frozen allowance identity
   nor even an applicable allowance/network mode. Both its schema and `check_note` accept it.
   Source-only smoke may legitimately precede a freeze; completed comparative probes cannot use
   the same exception. These fields are the design's explicit way to distinguish wall-only from
   request-reconciled treatment and to preserve version-specific interpretation.

2. Copy `examples/notebook-D-no-match.json` and replace `retrieval` with
   `[{"record_id":"positive-match","score":1.0}]`. Its schema and `check_note` still accept
   `memory_status="no-match"`, no source and no attachment. With the specified positive-score BM25
   rule, this is a match. The new no-match exception can therefore admit an untreated episode as R/D
   even when its own recorded evidence contradicts the exception. This is separate from measuring
   BM25's semantic relevance: no relevance oracle is needed to reject this contradiction.

3. Copy the terminal failed `examples/run-manifest.json` and change only
   `stop_reason` to `"running"`. The run-manifest schema accepts it. The new lifecycle rules constrain
   running, passed and interrupted stop reasons, but omit failed terminal records. This does not
   recreate the historical failed/complete bug; it is a smaller new stop-state inconsistency.

**Required correction:** Add conditional schema rules or a named semantic checker exercised by the
validator: non-synthetic completed comparative probes/finals need a nonempty freeze identity and
applicable limit/network modes; no-match must reject any positive recorded candidate score; terminal
failed records must reject the running stop reason. Keep legitimate setup failures, pre-freeze smoke,
ecological records, wall-only unknown request counts and explicitly synthetic fixtures representable.
Add these three concrete rejection cases and corresponding legitimate positive cases. This requires
no runtime launcher or comprehensive replay engine.

### P2 — Final confirmation can refer to a different protocol and unrelated sealed finals

**Locations:** `validate-artifacts.py:65–70,202–203,223–225`,
`schema_contracts.py:114–134`, `schemas/holdout-confirmation.schema.json`;
compare `task-and-probe-protocol.md:52–57,99–101` and `isolation-and-evaluation.md:59–71`.

`check_final_confirmation` checks the confirmation ID, stage label and three Boolean declarations.
It does not compare protocol identity or bind the renewed confirmation to the initial designated
holdout manifest. The renewal schema has no reference to the initial confirmation, and the checker
never receives that initial record or a task-to-sealed-manifest binding.

**Confirmed counterexample:** Keep `examples/notebook-final-confirmation.json` unchanged. Copy
`examples/holdout-confirmation-renewed.json`, retain its confirmation ID/stage/affirmations, change
`protocol_id` to `"different-protocol"`, and replace `sealed_manifest` with
`{"id":"unrelated-finals","sha256":"` followed by 64 zeros and `"}`. The confirmation schema,
notebook schema and `check_final_confirmation(note, confirmation)` all accept the pair.

Thus the implemented renewal check would certify a final record using an attestation about a
different experiment/instance set. The current negative test establishes only that the initial-stage
label cannot be substituted for a renewed-stage label; it does not establish renewal lineage. Dated
operator declarations remain appropriate for the pilot, but must concern the actual final bytes.

**Required correction:** Bind final confirmation to the same protocol and to the designated sealed
holdout identity. Make renewal explicitly reference the initial confirmation (or accept it as a
required semantic-check input), compare manifest identity/hash and public-contract identity, and
verify the final task's membership through the sealed manifest or an explicit bound reference.
Specify/check renewal chronology against the initial confirmation and batch start when those times
are available. Preserve the rule that replacement/reclassified tasks require fresh designation and
confirmation. Add mismatched-protocol and mismatched-manifest rejection cases plus a valid renewal.
Synthetic records suffice; private final instances do not need to be authored to correct this contract.

## What is accomplished

| Area | Fresh-context assessment |
| --- | --- |
| B1 packaging | `package_record` emits valid canonical JSON within 8192 encoded bytes, counting metadata, escaping and newline. Mandatory identity/outcome survives; small complete patches survive large observations. Oversized patches are complete-hunk excerpts explicitly not applicable as full patches, or honestly omitted. Unfit mandatory metadata is rejected. |
| Matched R/D access | The protocol requires the identical bounded source bytes and selected source/no-match for R and D. D has no separate raw-trace access; construction requests/failures and fallback are separate from task inference. This is a contract, not an already demonstrated runtime input receipt. |
| B2 retrieval | BM25 uses only normalized source/query briefs, frozen stopwords, deterministic lexical ties and explicit zero-overlap/empty-query no-match. Independent probes confirmed tie/no-match behavior and invariance to outcome/tool-output changes. P1 concerns validating recorded no-match claims, not the ranking helper. |
| B3 limits | C/W and stratum remain unassigned. Three bounded source/recovery smokes precede freeze; G08 is excluded from source-cap selection. The rule diagnoses no-success/over-envelope cases rather than blaming difficulty. Wall-only mode retains unknown requests; soft steps are not provider requests. Completed-tool checkpoints replace an unjustified exact per-request success curve. |
| B5/B7 schedule | One stratum, exactly three four-record banks, no fillers, near/cross-repository transfer labels and no forgetting claim. All twelve preassigned source-calibration attempts, including failures, are reused; future N calibration is not substituted for comparative N. Three rotations are explicitly not a complete Latin square. |
| B6 S | One fresh task-local session with doubled C/W or doubled wall allowance, common feedback/submission/visible-check stop policy. This is an intentional inference-scaling alternative to the weak best-of-k selector, not a missing implementation of that selector. Actual consumption is not claimed equal. |
| B8 practical baseline | N is the stock binary/provider with explicit workflow restrictions, fresh server/session/state and a pinned recipient. Daily P is scheduled separately and not pooled. Ancestor/system/managed configuration and shared-service contamination remain qualification responsibilities. |
| B9 readiness | The gate graph is acyclic. SMOKE depends only on F1a/F1b/T1/PACKAGE/EVALUATOR/BUDGET; TRACE depends on SMOKE. HOLDOUT precedes future calibration through DIFFICULTY; BANK then precedes reuse/final confirmation. No smoke/TRACE circular prerequisite was found. |
| Grading/failures | Exact exported candidate bytes, clean grading workspace, candidate/classpath binding and correct/fault/preserving controls remain mandatory. All started episodes and failure costs stay in the operational denominator; cap-frozen correctness is separate from cap exhaustion, and grader defects require a whole affected-block rerun. These are appropriately unexecuted runtime requirements. |
| Network/path scope | The service and tools must share the controlled filesystem view; shell-only path isolation is rejected. Detective-only auditing is honestly labelled weaker than enforced offline, with residual arbitrary-network risk and operator acceptance recorded. Registry availability, string scans and read-only credentials are not misrepresented as confinement. |
| Versioning/costs | v2 schemas retain v1 in the archive and require explicit migration. Measurements include steps and null-with-reason resource dimensions. Actual acquisition/construction/evaluation costs remain logged without amortized matching; substantive protocol/configuration changes are separately reported. P1–P2 identify remaining evidence-contract gaps. |
| Coverage/history | H/A/E reasons are specific. All 41 catalogued archive members and the archive hash verify. The current historical `independent-review.md` also matches its archived bytes. Original defects and reviews have not been rewritten into pilot acceptance. |

### Runtime observations versus claims

The on-disk receipts support the documentation's qualified B4 account. The first two twelve-route
attempts return host-default `/home/paul` registry locations. The third thirteen-route attempt uses
inline deep-object URL queries and returns the requested temporary location, including registered
`build`. That host-side observation is not an isolated solver/session receipt. Available shells do
not establish wrapper support, registered prompt/default model fields do not establish the final
outgoing request, and the captured stats describe unrelated aggregate sessions. The separate inline
stats-window attempt failed and is retained as unavailable. F1a/F1b/TRACE properly remain open.

No treatment efficacy, external replication, hidden-task integrity in operation, billing completeness
or sandbox/provider qualification follows from these receipts or the design validator passing.

## Additional non-blocking helper observation

`pilot_rules.verify_attachment` verifies mandatory facts, original-field hashes/sizes, retained sizes
and complete-field equality. For non-complete statuses it does not verify that retained text is
actually from the original field. An in-memory package whose patch text was replaced with
`"invented repair"`, retained size updated and status set to
`"complete-hunks-excerpt-not-applicable"` passed this checker with the original patch hash unchanged.
The emitter itself did not produce that text in this review, so this is not evidence that current
packaging corrupts patches. Before reusing this synthetic checker as an attachment-integrity gate,
compare canonical output with `package_record(source)` or validate excerpt membership/status
semantics. Its current tampering evidence is specifically mandatory identity/outcome protection.

## Verification performed and inspection scope

Explicitly loaded the review-work skill and read the active README/protocol/review disposition,
root `baseline-review.md`, project revision, LFM steering, all active protocol documents, contracts,
schemas, examples, materializer, memory/rules/schema/capture/archive helpers, validator and saved
receipts. Inspected historical catalog/review bytes and the saved discovery attempts. No `.ev`
claim-evidence entries were used.

Read-only checks:

```sh
uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
git diff --check
```

- The supplied validator passed saved inventory/hash freshness, four Draft 2020-12 meta-schemas,
  15 positive schema instances, 20 listed negative controls and 20 mechanical cases. It verified
  41 historical members and 30 roster entries. These are fixture/check counts, not independent
  scientific outcomes or exhaustive invariant coverage.
- Dynamic arithmetic gives 27 calibration episodes, 75 comparative N-allowance units and twelve
  document jobs. Request totals correctly remain null until smoke freeze.
- Independent in-memory materialization matched all 28 current generated outputs, allowing only
  the documented F2 open-to-closed-for-design status transition. No materialized file was written.
- Independent mixed escaped/multibyte packaging probes accepted 120 records, each with valid JSON,
  at most 8192 bytes and unchanged mandatory facts; complete-patch labels implied exact retained
  patches. Separate independent retrieval checks passed. These checks complement the supplied
  large-observation/whole-hunk/omission/cap fixtures without establishing real-record prevalence.
- The P1/P2 mutations above were accepted, independently exposing missing constraints despite the
  supplied passing fixtures. Changing injected D's memory status to `absent` was correctly rejected.
- `git diff --check` passed. An initial disk-inspection command using bare `python` failed because
  that executable is absent outside uv; inspection was rerun with `python3`. One receipt-summary
  snippet expected the newer `route` key in an older receipt and stopped; corrected read-only
  inspection handled both receipt shapes. Neither failure altered an artifact.

Only this review and the README Assessment/status were written. Original user/staged work and the
index were preserved. No API discovery, provider/model workload, Java build/proof, design-artifact
repair, delegation, staging or commit was performed.

## Targeted follow-up outcome assessment — 2026-12-01

### Verdict: accomplished — design/helper revision complete

P1 and P2 are closed, and the nonblocking excerpt-integrity observation is addressed. No material
blocker remains for the requested pilot-v1 **design/helper correction and read-only exploration**
scope. Recommended status: **done**. This follow-up supersedes the initial partial verdict above;
the initial report and its counterexamples remain unchanged as history.

This remains a separate-context agent outcome assessment, **not external independent replication**.
It accepts the corrected contracts, helpers and implementation handoff. Runtime isolation,
candidate-grader qualification, actual holdout custody, provider-request coverage, empirically chosen
caps and treatment efficacy remain the named next-milestone gates, not results of these checks.

### Closure evidence

**P1 — closed.** The notebook schema now requires non-synthetic completed probes/finals to carry
a nonempty freeze identity, applicable wall-only or requests-and-wall mode, an applicable network
mode and the appropriate pilot evidence class. Independent probes removed or invalidated each
required identity/mode separately for both probe and final phases; all were rejected. Legitimate
pre-freeze non-synthetic smoke, failed setup and ecological records remained accepted. Wall-only
completed probes/finals retained null request counts with reasons; requests-and-wall positives
used integer counts. Each of the three network modes remained representable in both branches.

No-match now constrains recorded scores to zero in both the schema and semantic checker. Independent
tests accepted zero and rejected positive values down to `0.0000001`, as well as larger positive
scores. Failed run manifests now allow terminal stop reasons only: both `running` and `interrupted`
were rejected, while submitted/request-cap/wall-cap/setup-failure/provider-failure cases remained
accepted. The original P1 counterexamples no longer pass the composed evidence checks.

**P2 — closed.** `check_final_confirmation` now requires the initial confirmation and exact public
manifest bytes. It compares all four protocol IDs, explicit renewal-to-initial lineage, the exact
manifest ID and SHA-256, public-contract identities, unique task membership, the final start-state
hash and the selected instance's public-contract binding. Timezone-aware timestamps must satisfy
initial confirmation ≤ renewal ≤ batch start. The new sealed-manifest schema and fixtures encode
the public identity container without exposing private task/answer bytes.

Independent mutations rejected a protocol mismatch in each of the four participants; ID or hash
changes in either confirmation's manifest reference; contract ID/hash changes in either
confirmation; incorrect renewal lineage; a final task/start outside the designated set; a wrong
final confirmation ID; renewal before designation or after batch start; and timezone-free initial,
renewal or batch timestamps. Appending whitespace to otherwise equivalent manifest JSON was
rejected because the binding is to exact bytes. Resealed fixtures also rejected duplicate task IDs
and an instance contract absent from the manifest's public-contract set, exercising membership
checks beyond hash mismatch. A valid renewal passed, including equal instants expressed with
different timezone offsets, confirming chronological rather than lexical comparison.

**Excerpt integrity — addressed.** `verify_attachment` now requires exact equality with the
canonical `package_record(source)` bytes. A legitimate whole-hunk excerpt passed. Independent
invented patch-excerpt and truncated-observation mutations, with retained sizes adjusted and original
hashes left intact, were rejected. This is source-derived canonical-output verification using the
same emitter, not an independent proof of the emitter; the earlier independent packaging checks
and explicit omission semantics remain relevant.

### Verification and scope

Read the corrected schema generator, semantic validator, attachment verifier, generated holdout
schemas/fixtures, conditional-branch fixture, isolation/renewal prose and README. In-memory
materialization matched all **31** current generated outputs after the documented F2 status
transition; no generated output was written.

Executed the pinned read-only validator:

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
```

It passed saved receipt inventory/hash freshness, all five Draft 2020-12 schemas, sixteen positive
schema examples plus the nested non-synthetic conditional-branch fixture, 33 listed negative
controls, 21 mechanical cases and all 41 historical archive members. The synthetic fixture container
explicitly identifies its nested `synthetic=false` record as a schema test, not experimental data.
Independent in-memory probes produced **19 expected schema rejections, 23 schema acceptances,
35 semantic rejections, two semantic acceptances, two attachment rejections and one attachment
acceptance**. `git diff --check` also passed after review closeout.

Only this follow-up was appended to the review, and README Assessment/status updated. No design
artifact was repaired during review. No discovery, paid solver/provider/model task, Java workload,
runtime qualification, staging/index operation, commit or delegation was performed. Original
user/staged work, historical reviews and the initial report above remain preserved.
