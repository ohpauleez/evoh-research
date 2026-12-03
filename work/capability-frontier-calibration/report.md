# Finished capability-frontier calibration

**Selection result: not accepted — no task met the frozen solve-rate separation target.** The operator closed this study on 2026-12-03. Completion of this work item does not imply execution of every planned cell.

| Task | Luna original → current | Sol original → current | Interpretation |
| --- | --- | --- | --- |
| JVM1 | 2/3 → 2/3 | 3/3 → 3/3 | Luna r3 mishandles a double-slot constant. |
| CON1 | 1/3 → 3/3 | 0/3 → 3/3 | Original checker rejected five contract-permitted eager refunds. |
| JML1 | 1/1 | Original r1 interrupted; separate baseline passes | Four planned cells never started. |

## Grader adjudication

CON1-v2 keeps the original task contract and accepts both legal refund timings. It passes the deferred reference and an independent eager-refund implementation, while eight isolated faults fail their mapped contract assertions. All six exact saved candidates pass the versioned offline regrade. This is bounded concurrency-test evidence, not universal proof. Original verdicts, checker bytes and sealed runs remain intact.

## Counts and interruption

There were 14 matrix attempts: 13 independently graded terminal candidates and one incomplete controller record. A separately accepted Sol/OpenJML rerun makes 15 physical solver attempts. Four JML1 cells were unstarted and no judge assessments ran. The raw running receipt is retained; a hash-linked terminal annotation makes its effective state interrupted. Native success is not a missing independent grade.

## Descriptive effort and cost

One successful JML1 run per model: Luna used 1615.281 CLI seconds and 40 steps; Sol used 159.976 CLI seconds and 8 steps. The CLI ratio is 10.10×; the end-to-end ratio is 6.74× (1704.886 versus 252.928 seconds). Sol’s catalog cost estimate is 2.66× Luna’s, despite less elapsed work. These are small-sample observations with different caching, not general model effects or actual Copilot billing.

## Lessons and next direction

- The frozen 10–14/20 band was an initial guess. It remains in the historical protocol; future usefulness thresholds require measured baselines.
- Pilot judge totals saturated at 18–20, but Opus identified the missing JavaTimeTest package support. Judge/mechanical disagreements are useful audit signals.
- Qualification must use genuinely diverse valid designs and map failure assertions to the task contract before citing model failure rates.
- Retained CLI text is a qualified capture source; sanitized export markers are not experience.
- No controlled memory/learning-treatment benefit has been established. The next direction is the working daily memory tool, with effort/cost strata as research inputs.

[Machine summary](data/summary.json), [cost records](data/cost-ledger.json), [closed-study verification](data/verification.json), [Sol baseline](sol-openjml-baseline.md), [grader audit](../concurrency-grader-audit/README.md).
