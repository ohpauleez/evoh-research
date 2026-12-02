# Third-party plan review — `experimental-baseline-design`

**Review date:** 2026-12-01
**Reviewed artifact:** [work/experimental-baseline-design/README.md](work/experimental-baseline-design/README.md) (status: ready, plan_review_attempts: 1)
**Reviewer role:** Independent third-party review, as designated by the user. This is distinct from the fresh-context agent review already recorded in the README's Review Notes, which explicitly did not satisfy the third-party-review requirement.
**Scope:** Design-level review only, per user instruction. The execution toolchain chain (asta-assistant do-work/review-plan/review-work plugin skills) was not smoke-tested; that verification belongs to design execution (steps 1–2). Per user instruction, the staging decision (single-recipient, fixed-bank-first, document-before-learned-control) was actively pressure-tested against the H1–H3 evidence rather than treated as settled.
**Method:** Every input path referenced by the plan was verified on disk. Plan claims were cross-checked against the source documents they cite. Environment assumptions made by steps 2 and 9 were tested directly.

---

## Verdict

**Approved. The plan is technically ready for design execution.**

No blocking issues found. All referenced inputs exist, no invented evidence or hallucinated references were detected, and the plan does not contradict any completed work item. The staged single-recipient, fixed-bank-first, document-before-learned progression survives pressure-testing against the strongest contrary evidence in the project's own literature review.

Two findings should be recorded as explicit gates during execution (F1, F2), and one tension should be consciously accepted (T1). None requires a plan change.

Per the README's own execution contract, plan approval means technically ready; **it does not lift the execution hold.** The hold is released only by the user's explicit release. This review performed no edits to project artifacts, ran no provider workloads, and executed no solver episodes. No handoff to `asta-assistant-do-work` is implied or authorized by this document.

---

## 1. Verification performed

| Plan claim or dependency | Result |
| --- | --- |
| All step-1 input paths exist: hypothesis map, `evolutionary-harness-review.md`, `sources.md`, supplementary lit review, domain-selection manifests (`task-manifest.json`, `optimization-manifest.json`, revision2 `historical-hard-pool.json`, `isolation-audit.json`, `validation.json`), VEK case/stateful artifacts, `work/support/provenance.py`, S66 DR Tulu 2 note | ✅ All present on disk |
| Step 4 H/A/E coverage requirement (H1–H9, A1–A7, E1–E8) | ✅ Matches `work/research-hypothesis-map/hypothesis-map.md` and `evolutionary-harness-review.md` |
| Step 5 task/optimization identities (G01–G08, J01–J04, OPT01–OPT05; J03 excluded; OPT01/02 evaluator fixtures) | ✅ All IDs present in the manifests; exclusion and fixture roles match `work/initial-domain-selection/selection.md` |
| Step 1/9 use of `patch` for artifact writes | ✅ Resolves to `/usr/bin/patch`; consistent with the artifact-authoring convention used by prior work items |
| Step 2 OpenCode discovery surface | ✅ `opencode v2.0.15` installed and functional; `https://opencode.ai/v2/docs/config` live and detailed (config layering, compaction, plugins, policies, providers/transport all documented) |
| Step 9 fallback for a missing JSON Schema validator | ✅ Genuinely required — system Python 3.12.3 has **no `jsonschema` module** (stdlib `json` only). The plan's gate-explicitly-rather-than-fake-it approach is the correct call |
| Step 2 instruction to inspect ancestor/global/managed configuration | ✅ Well-founded, not boilerplate — this environment has both `~/.config/opencode/opencode.json` (global) and `.opencode/opencode.json` (project), plus `.opencode/` plugins, skills, commands, and steering |

## 2. Strengths

1. **Step-2 instrumentation discipline is well-placed.** The plan forbids inventing configuration fields, mandates freezing invocation/API/export recipes against the installed CLI/OpenAPI before execution, and requires an explicit supported/documented-but-unchecked/missing status per trace counter. Given that OpenCode V2 has layered configuration (global → project → system → managed), plugin/skill/reference surfaces, and provider WebSocket transports, this is the right posture — and the environment confirms multiple real configuration sources exist to audit.

2. **Readiness debts are explicit and traceable.** J03 replacement-or-reduced-claim, PIT semantic/triviality curation, full solver isolation, independent final suites, VEK wrapper/runner/controller proof gaps, and empirical difficulty calibration each receive a closure artifact and a blocked claim/stage. This mirrors `selection.md`'s six baseline-design requirements almost point-for-point.

3. **Step-9 validation fixtures are adversarial in the right way.** Excluded-task-scheduled-for-scoring, frozen-probe-writes-state, final-feedback-enters-adaptation, and double-counted-shared-acquisition are precisely the integrity failure modes this project's own claim audit and evidence-control work flag. Requiring meaningful rejection fixtures — not just acceptance cases — is consistent with the positive/negative control discipline established in the VEK work.

4. **Scope restraint.** The plan resists the factorial-everything temptation the concept's breadth invites: single-recipient staging, separate VEK family reporting, and gated evidence-driven entry criteria for routing/review, model-memory, world-model, RL, recursion, and interaction follow-ons.

## 3. Pressure-test of the staging decision

The plan commits to: **one recipient → fixed-bank → document-only before learned control → closed-loop deferred.** This was challenged against the sharpest contrary evidence available to the project.

### The tension: REM's recipient-dependence finding

The supplementary review ([docs/lit-survey-and-experimental-review.md](docs/lit-survey-and-experimental-review.md), §2.1) reports that in REM's five-model sweep, memory **helped weaker recipients but harmed the strongest ones**, and §5.3 explicitly recommends evaluating memory separately per recipient model. The plan nonetheless selects a **single** recipient for the initial progression. On its face this is a real tension: if the effect sign flips by recipient, a single-recipient study can produce a confidently wrong generalization.

### Why the staging is nonetheless sound

1. **The plan does not claim a cross-recipient conclusion.** Step 4 scopes the work as "the initial *single-recipient* progression"; step 6 caps inference ("two repositories cannot support broad repository-population inference") and requires recipient/difficulty strata only "where the calibrated sample supports them." The single-recipient result is an enabling measurement, not a generalization — consistent with the coverage matrix's all-Enabling stance.

2. **REM's recipient sweep is itself weak evidence.** The review is careful: most sweep conditions have only one replicate, so the harm signal is directional, not a universal capability threshold. Designing a multi-recipient factorial around a one-replicate directional signal would over-fit the plan to noise. The higher-value first question is whether document-only reuse beats ordinary retrieval **at all**: REM's own main comparison is nonsignificant (24.9% → 27.6%, exact McNemar p = 0.22, 99 tasks × 3 replicates).

3. **Document-before-learned-control is the correct causal order.** REM's document-only condition reaches 26.9%; the more elaborate recall/eviction mechanism adds little beyond it. Establishing the document-only floor first is exactly how the project avoids attributing a representation effect to a control policy. This is the plan's strongest staging choice and is directly evidence-driven.

4. **Fixed-bank-before-closed-loop is the only order that isolates representation from experience divergence.** The plan states this correctly: in closed-loop designs, divergent generated experience *is* the treatment. Running closed-loop first would confound representation with bank content and render the cheaper fixed-bank comparison uninterpretable afterward.

**Conclusion:** the staging order is right, and the single-recipient scoping is defensible **provided** the recipient limitation is stated as a scope boundary on every resulting claim — which the plan already mandates.

## 4. Findings to record as gates

### F1 — Merged-config capture for solver isolation (steps 2/3)

The environment has both a global (`~/.config/opencode/opencode.json`) and project (`.opencode/opencode.json`) configuration, plus `.opencode/` plugins/skills/commands/steering. OpenCode V2 merges these by precedence. The step-3 trust boundary is only as strong as the **effective merged** solver configuration, not the enumerated files. Step 2 says "secret-free effective settings" — `data/configuration-contract.json` should make explicit that this means the **resolved merge** across global/project/system/managed layers, with per-layer provenance recorded.

**Gate:** no controlled scoring until the merged effective configuration is captured and its solver-visible diff from the declared baseline is empty or explicitly declared.

### F2 — JSON Schema validation is a real, named readiness debt (step 9)

System Python 3.12.3 lacks `jsonschema`. The plan's fallback — structural validation plus an explicit gate, never calling JSON parsing "schema validation" — is correct, but true schema conformance for the notebook/cost/run-manifest schemas remains **unexecuted** until a validator is provisioned in an isolated environment.

**Gate:** name this in `data/readiness-gates.json` with a closure artifact (validator identity + version + passing result), so the milestone handoff cannot silently treat structural checks as schema validation.

## 5. Tension to consciously accept (no action required)

### T1 — Step 2 pins a pre-stable, live interface

`opencode v2.0.15` is installed; the V2 config surface (compaction, policies, plugins, providers/transport) is documented as evolving, with several settings explicitly marked experimental. The plan correctly freezes recipes against the installed help/OpenAPI, but any OpenCode upgrade between design and execution can invalidate frozen recipes. **Recommendation:** record the exact `opencode --version` string inside `data/configuration-contract.json` and treat version drift as a re-freeze trigger. Cheap insurance, not a plan defect.

## 6. Minor observations

1. **Design-artifact footprint.** Nine steps each producing multiple Markdown/JSON/schema artifacts is a substantial documentation surface. Appropriate for a research foundation, but the artifacts could drift from the code they describe. The step-1 requirement-to-deliverable matrix and step-9 validator mitigate this; the matrix is load-bearing and should be kept terse.

2. **Step-9's stdlib-only fallback is lossy by construction.** Without `jsonschema`, the validator checks parse and structure but not conformance. Already handled correctly by the plan (see F2); noted here because it converts silently into milestone scope if not gated by name.

3. **No plan change needed for the asta plugin chain.** The `asta-assistant-do-work`/`review-plan`/`review-work` skills resolve under `.opencode/opt/asta-plugins/plugins/asta-assistant/skills/`; per review scope, end-to-end chain verification is deferred to design execution.

## 7. Hold status and handoff

- This review satisfies the user-designated independent third-party review of the plan.
- **Execution remains paused.** The README's execution contract states approval does not lift the hold; only the user's explicit release does. At the time of this review, that release has not been given.
- No files in `work/` were modified by this review. `# Results` and `# Assessment` in the work-item README remain unfilled, correctly, pending approved execution and outcome review.
- If the user releases the hold, the first execution actions are step 1 (freeze design inputs and readiness debts) and step 2 (OpenCode baseline/instrumentation feasibility), with F1 and F2 carried into `data/input-register.json` and `data/readiness-gates.json` respectively.
