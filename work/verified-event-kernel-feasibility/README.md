---
slug: verified-event-kernel-feasibility
status: pending-plan
---

# Goal

Establish bounded toolchain and proof feasibility for the approved [verified event-kernel evaluation case](case.md). Pin a compatible modern-Java/OpenJML/solver constellation, identify a deterministic sequential core and meaningful semantic obligations, and demonstrate a narrow proof with feasibility checking plus independently derived behavioral evidence. This is a feasibility/calibration work item; it does not establish agent-learning effects or full-system correctness.

Use the case's scheduler, identity/cancellation, time, failure-atomicity, resource and termination requirements as the domain boundary. Read the project steering and load the OpenJML skill before applicability decisions, JML or verification work. Modern records/sealed types may surround a verifier-friendly array/loop core; select features through observed support rather than weakening required contracts.

Expected evidence includes exact tool/compiler/spec/solver versions and arithmetic modes, supported and excluded constructs, an initial state/API and property-to-obligation map, a small implementation/JML fragment and independently derived reference, concrete proof/feasibility/test commands and diagnostics, and deliberately incorrect controls rejected by the actual checker/proof path. Record all trusted libraries/callees, assumptions, skips, unsupported clauses and timeouts. Keep fully proved, tested-only, partial and tool-failure outcomes distinct.

Apply local CPU-first bounded trials: one build at a time, 15-minute/4 GiB build limits and five-minute/2 GiB narrow checks where supported. Preserve setup failures and explicit skip/shortfall reasons if a meaningful supported core cannot be established. Do not provision cloud resources or train models to satisfy this gate. Provider usage remains Copilot with manual monitoring; separate AWS/provider targets in `project.md` apply.

The outcome should recommend a small calibrated subset of VEK-T01–T05, actual task/evaluator prerequisites and independent proof-integrity checks for `experimental-baseline-design`. Full hidden final suites, fresh solver orchestration, comparison schedules and learner experiments follow that work. Suggested planned artifacts live under this work item's `data/`: `toolchain.json`, `feasibility.json`, `property-obligations.md`, source/spec/reference fragments, command logs and negative-control records. Their existence or passing results are not presumed by this Goal.

# Instructions

# Results

# Assessment
