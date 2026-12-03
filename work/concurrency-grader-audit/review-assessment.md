# Assessment of the supplied calibration review

Analysis completed before registering this work item on 2026-12-03. Canonical slug:
`concurrency-grader-audit` (also called `concurrency-grade-audit` in the request).
The operator decisions supplied with the review are accepted as current direction.

## Supported findings and disposition

| ID | Finding or action | Assessment and action in this work |
| --- | --- | --- |
| R01 | CON1 enforces deferred cancellation refund | Confirmed from contract and candidate code. An offline, fresh-copy diagnostic reproduced all seven passes: six candidates plus reference. Five candidates delivered before close; the reference and Luna r3 deferred refund. Implement a versioned grader accepting both legal schedules. |
| R02 | All six CON1 candidates are correct | Qualify the claim: all pass the diagnostic finite suite. Regrade exact candidates offline under the corrected oracle before reporting six accepted candidates; do not claim universal concurrency correctness. |
| R03 | Keep original verdicts and grader identity | Preserve every historical run, start, candidate, log, seal and frozen protocol. Publish additive regrade receipts and old/current verdict columns. |
| R04 | Diverse correct controls | Confirmed weakness. Add an independently structured eager-refund implementation alongside the deferred reference, and isolated invalid controls with contract mappings. Near-syntactic variants are not architectural diversity. |
| R05 | Failure adjudication and anomaly triggers | Adopt an assertion-to-contract map and executable repeated-assertion/rate-reversal audit signals. A rate reversal requests review; it is not evidence that the grader must be wrong. |
| R06 | Judges are useful anomaly detectors | Supported by the retained pilot packaging correction. Preserve scores and parsing-repair costs; prioritize score/mechanical disagreement review over treating totals as ground truth. No new judge calls are needed here. |
| R07 | Close frontier calibration as finished | Operator decision accepted. Produce missing report, summary and Assessment, move to Completed Work and index it. Completion means the bounded study is closed with a negative selection result, not that every planned cell ran or the desired frontier was found. |
| R08 | Stale Sol/JML1 running receipt | Confirmed. Add an explicit terminal interruption annotation with hashes and lineage. Readers must derive effective status from it while preserving the original receipt bytes. Native success is not a missing independent grade. |
| R09 | Shared controller still unsafe | Confirmed: main solve/capture uses the threaded pipe reader and lacks the rerun's complete signal/process lifecycle. Extract reusable handling and wire shared solver/judge entry points. Qualify with zero-provider signal, timeout, linger, setup/capture/grading failure and cleanup controls. |
| R10 | Text for daily memory | Confirmed sanitized exports redact answer text. Provide and test a retained-CLI text projection with source identity; reject marker-only sanitized exports as a transcript source. Record its user-prompt/tool-text coverage explicitly. |
| R11 | JML1 effort difference | Supported with corrected clocks: Luna CLI 1,615.281 s versus Sol 159.976 s (10.10x); total elapsed 1,704.886 s versus 252.928 s (6.74x); steps 40 versus 8 (5x). One successful run per model supports a descriptive observation only. |
| R12 | Sol catalog cost roughly 10–20x | Qualify: roughly 11–21x for paired JVM1/CON1 runs; JML1 is 2.66x. Catalog estimates are not Copilot billing; caching and sample size matter. Derive exact recorded values in the closeout. |
| R13 | Quality band is not evidence-informed | Operator clarification accepted. Preserve the historical 10–14/20 rule and its unmet outcome; retire it as a future hard gate pending measured-baseline threshold selection. Judge totals already show a ceiling on pilot tasks. |
| R14 | No hypothesis experiments | Qualify: these are engineering/calibration experiments and descriptive inputs to H5. They do not establish controlled memory/learning-treatment effects or validate H1–H9. The next direction is the working daily memory tool. |
| R15 | Evidence duplication | Confirmed 304 pilot `pom.xml` paths. The pre-item `work/` measurement was about 92.1 MB (87.9 MiB), rather than the review's approximate 102 MB. Add canonical-start/delta storage for future checkpoints, with byte-exact reconstruction and tamper/path controls; retain historical bytes. |
| R16 | Commit scope and user edits | Commit 90b6592 does contain 8,761 changed files and 1,459,240 insertions. Use focused follow-up commits where identity permits; preserve unrelated current concept edits, deleted root reviews and tooling files. Do not rewrite existing commits. |
| R17 | Compressed prose | Confirmed. Write readable closeout and handoff prose and fix current summaries, retaining raw historical logs and protocol strings. |
| R18 | Acceptance already impossible | Confirmed: each task has a Luna success. The four unstarted JML1 cells and unrun judges cannot restore the required Luna 0/3 result. Close with explicit missing-data counts rather than spend calls to complete a disqualified selection matrix. |
| R19 | Both graders passed every control | True of the controls in use when each defect occurred. Later repaired pilot controls include the public Maven check. Describe the temporal scope, not a claim that the repaired grader still fails qualification. |

## Pre-item diagnostic

A later source-level check refined R04: the review's JVM preserving example comes from an earlier
full control batch (`d7e6d19f`). The final composed qualification points to `b310abc7`, whose JVM
preserving input retains the missing-superclass check and differs only in the addition order of
the output-buffer capacity expression. The broad lack-of-design-diversity finding is still valid;
the earlier missing-check variant must not be presented as the final active preserving control.

The probe used the original checker with only the disputed closing branch changed to observe and
return an already delivered lease. Each candidate and the reference compiled and ran inside an
offline Bubblewrap view, in fresh `/tmp/opencode` copies. All passed; the five originally failing
candidates exhibited early delivery. The raw diagnostic is retained initially at
`/tmp/opencode/con1-review-analysis-l3_ask1v/` and will be copied into this item's evidence before
execution. This is diagnostic evidence, not the formal versioned regrade.

## Scope decisions

The written contract already permits both refund timings; preserve it and correct the grader.
Apply the accepted lifecycle, validity, text-capture, closeout and storage-readiness fixes here.
Carry measured threshold selection and effort/cost strata into the daily-memory handoff; do not
invent a replacement numeric threshold from these small samples. Implement future compact storage
without deleting or rewriting historical sealed trees. No paid solver, judge or distillation calls
are needed for this audit.
