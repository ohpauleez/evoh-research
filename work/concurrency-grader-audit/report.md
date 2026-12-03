# Concurrency grader audit

**CON1-v2 accepts all six retained candidates: Luna 3/3 and Sol 3/3.** Five original failures were caused by an assertion that required deferred refund timing absent from the task contract.

## Direct evidence

- The frozen contract is unchanged. The original checker, verdicts and sealed runs remain byte-identical.
- Two structurally different correct designs pass. Eight isolated faults fail their mapped contract assertions.
- A successful next lease is accepted only with observed pre-close delivery; an unwitnessed late grant is unresolved, never silently accepted or counted as model failure.
- Exact control/candidate membership, source recipes, scenario/command/log identities and old/current verdict provenance are checked read-only.

## Shared runtime and evidence

- 29 zero-provider controls exercise normal/linger/wall/pending interaction/API behavior, signals and setup/capture/grading failures through the shared controller.
- Pilot/frontier solver and judge adapters and the baseline rerun now share lifecycle and direct-file capture. Terminal publication follows cleanup with signals protected until sealing.
- Full retained CLI text is projected with provenance; sanitized-export markers are rejected as a transcript source. Real daily-session eligibility/integration remains a next-milestone gate.
- 32 actual retained Gson trees round-trip exactly. 5080 full-tree file copies (36694241 bytes) are represented by 275 objects (1950208 bytes). Historical trees were not deleted.

## Finished calibration and next direction

The closed study reports no accepted solve-rate frontier. It retains 15 physical attempts, 13 graded matrix candidates, one annotated interruption, four unstarted cells, zero judge assessments and the separate accepted Sol/JML1 baseline. Luna succeeded at least once on every task, so the remaining cells could not restore the frozen Luna 0/3 criterion.

JML1 effort is descriptive: CLI ratio 10.10, total elapsed ratio 6.74, step ratio 5 and Sol-to-Luna catalog estimate ratio 2.66, one successful run each. No controlled learning benefit or actual Copilot-dollar ratio is established. The initial quality band is preserved historically; future thresholds need measured baselines.

[Review assessment](review-assessment.md), [grader semantics](semantics.md), [qualification](data/qualification.json), [regrades](data/regrades.json), [verification](data/verification.json), [closed calibration](../capability-frontier-calibration/report.md), [daily-memory handoff](daily-memory-handoff.md).

No experimental solver, judge or distillation calls were made in this audit. Agent authoring/review resource use is not fully metered.

## Development fixture compaction

5 superseded synthetic fixture roots (2495 expanded file copies) are retained as verified byte-preserving archives. Each archive passed an extraction round trip before expanded copies were removed. Active fixtures remain directly readable. See [artifact access](artifact-access.md); original study evidence is unchanged.
