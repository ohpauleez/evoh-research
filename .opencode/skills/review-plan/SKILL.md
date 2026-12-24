---
name: review-plan
description: Critic skill. Given a plan in work/<slug>/README.md (status pending-review), check that the steps are concrete, the tools are appropriate, and the plan is realistic. Write a verdict and feedback back into the README.
allowed-tools: Read(work/**) Read(project.md) Edit(work/**)
---

# Review Plan

Independent review of a plan produced by **plan-work**. The reviewer reads only what is on disk; it does not see the planner's reasoning, by design.

## Input

`work/<slug>/README.md` with `status: pending-review` and a populated `# Instructions` section.

## Output

Same README, updated:

- On approval — frontmatter `status: ready`. Optionally append a short `# Review Notes` section summarizing why the plan was approved (one or two sentences).
- On rejection — frontmatter `status: pending-plan`. Append or overwrite a `# Review Feedback` section with specific, actionable issues for the planner to address.

## Checks

For each step in the plan, verify:

1. **Concreteness.** Does the step name a specific tool/skill/command, or is it hand-wavy ("analyze the data", "look up papers")? Hand-wavy steps are rejected.
2. **Tool fit.** Is the chosen tool/skill the right one for the job? Cross-reference available skills and workflows:
   - `asta-flows:run-workflow` for multi-step literature, AutoDS, and Theorizer workflows (`theory-generation`, `data-driven-theory-generation`, `secondary-reproduction`, `autodiscovery-exploration`);
   - `asta-evolve:evolve-setup`, `asta-evolve:evolve`, and `asta-evolve:evolve-inspect` to set up/red-team evaluators (`evaluator-red-team`, templates), run evolutionary search (`in-session`, `headless`, `literature-in-the-loop`, exports), or run evolutionary research/verification chains (`model-discovery`, `falsify`, `reproduce-published`, `replicate`, `certify-claim`, `explain-with-theorizer`, `lineage-analysis`) when an automatic script can score candidates;
   - `asta-tools:find-literature`, `asta-tools:analyze-data`, `asta-tools:experiment`, `asta-tools:autodiscovery`, `asta-tools:generate-theories`, and `asta-tools:check-claims` for single-step research or when no automatic scorer exists.
   When a plan invokes `asta-flows:run-workflow`, or uses `asta-evolve:*` for a task template, evaluator audit, search mode, or specialized research workflow, verify that it names the specific workflow to follow rather than leaving the choice ambiguous. Ordinary inspection, verification, reporting, and finalization in `asta-evolve:evolve-inspect` use the skill's core procedure and do not require a named sub-workflow. Flag misuse.
3. **Dependencies.** Are inputs from prior steps/work referenced by path? Do later steps actually use earlier outputs?
4. **Artifacts.** Does each step that produces data say where the artifact lands (ideally `work/<slug>/data/...`)?
5. **Scope.** Does the plan actually accomplish the Goal? Or does it overshoot / undershoot?
6. **Realism.** Are runtimes, dependencies, and credentials plausible given the environment?
7. **Evolutionary search readiness** *(applies only to plans that use `asta-evolve`; enforce only the clauses matching the work item's operation)*:
   - **Setup / evaluator red-team (`evolve-setup`):** specifies a validated negative control and traps (`asta evolve validate`), `final.dir` separate from task and development inputs, `final.kind` (`heldout` or `verify`) explicitly chosen, and the evaluation profile fixed (plus a literature reference value/citation for full task setup; standalone `evaluator-red-team` audits do not require search budgets or proposer configuration).
   - **Search launch (`evolve`, or end-to-end workflows launching a search such as `model-discovery`, `falsify`, `reproduce-published`, `replicate`):** task validation completed or explicitly gated on a prior setup item, budgets, billing policy, and both evaluation and proposer profiles fixed, a success criterion stated against the best-known value from the literature, and — for long unattended Headless searches — a clean separation between **launch**, **inspect/verify** (with an explicit stopped-state completion precondition before inspecting), and separately authorized **finalize** for `heldout` tasks.
   - **Post-run inspection, verification, finalization & analysis (`evolve-inspect` core, `lineage-analysis`, `explain-with-theorizer`, `certify-claim`):** references the target run path, enforces the stopped-state completion precondition before inspecting/analyzing/finalizing a background run (with `verify` restricted to `final.kind = "verify"`), requires explicit operator authorization before `finalize` (sealing), and requires `certify-claim` before novelty/record claims — without requiring search-launch budgets/billing or re-validating negative controls.

## Verdict rules

- Approve only if **all** six checks pass (and the applicable clauses of Check 7 pass whenever the plan uses `asta-evolve`).
- Otherwise reject and write `# Review Feedback` listing the failed checks with one bullet per issue. Reference the specific step number.

## Out of scope

- Rewriting the plan. The reviewer only flags issues; **plan-work** revises.
- Assessing executed work. That is **review-work**.
- Modifying anything outside the work README.
