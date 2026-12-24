---
name: plan-work
description: Write a detailed, executable plan for a single unit of work, then get it approved by review-plan. Updates work/<slug>/README.md with concrete instructions and sets status to ready (or needs-input if review repeatedly rejects).
allowed-tools: Read(work/**) Read(project.md) Edit(work/**) Write(work/**) Skill(asta-assistant:review-plan)
---

# Plan Work

Takes a vague goal in `work/<slug>/README.md` and produces a concrete, tool-aware plan that a downstream agent can execute without further design decisions.

## Inputs

- `work/<slug>/README.md` with at least the `Goal` section filled in. Frontmatter `status` is usually `pending-plan`.
- `project.md` for surrounding context (overall goal, background, related completed work).

## Output

Same `work/<slug>/README.md` with:

- `# Instructions` populated with a concrete plan (numbered steps; specific tools, commands, files, or skills to invoke; expected artifacts).
- Frontmatter `status: ready` (on approval) **or** `status: needs-input` (after repeated rejections).
- Frontmatter `plan_review_attempts: <int>` to track loops.

## Procedure

1. **Read context.** Open the work README and `project.md`. If the README's Goal section is empty or unclear, set `status: needs-input` and stop — do **not** invent a goal.

2. **Draft the plan.** Under `# Instructions`, write numbered steps that:
   - Name specific tools, commands, skills, or files for each step. When selecting a multi-workflow skill from the [Workflow dispatch](#workflow-dispatch) table below, name both the `plugin:skill` and either the exact workflow (for example, ``Invoke `asta-flows:run-workflow` (`data-driven-theory-generation`)`` or ``Invoke `asta-evolve:evolve-inspect` (`falsify`)``) or the core skill operation when no sub-workflow applies (for example, core inspect, verify, report, or finalize in `asta-evolve:evolve-inspect`).
   - When the goal is to improve or discover a program, algorithm, model, or prompt and an automatic script can score candidates, use `asta-evolve` (`asta-evolve:evolve-setup`, `asta-evolve:evolve`, `asta-evolve:evolve-inspect`). For long unattended Headless searches, plan separate work items for (a) **launch**, (b) **inspect/verify** (gated on completion: background notification or `asta evolve status RUN --json` reporting `status == "stopped"`), and (c) separately authorized **finalize** for `heldout` tasks. When no automatic scorer exists, use `asta-tools:experiment`, `asta-tools:autodiscovery`, or `asta-flows:run-workflow` instead.
   - Call out any mandatory workflow check-in or approval gates explicitly (such as `autodiscovery-exploration` seed-prompt and publication review, `theory-generation` step 4a/4b check-in, or `heldout` finalization) so `do-work` pauses for user input rather than bypassing them, or split across separate work items around those gates.
   - Identify expected outputs and where they land (e.g. `work/<slug>/data/<file>`).
   - Note any inputs from prior completed work (link the README).

3. **Update status and counter.**
   ```
   status: pending-review
   plan_review_attempts: <n+1>
   ```

4. **Invoke review-plan** with the slug. The review writes its verdict into the README (see review-plan).

5. **Read the verdict.**
   - If `status: ready` — done.
   - If `status: pending-plan` and the review left feedback in the README, incorporate it and loop to step 2.
   - After 3 failed review attempts, set `status: needs-input`, leave the latest review feedback in place, and stop. Surface to the user.

## Workflow dispatch

Match the work item's goal to the appropriate skill and named workflow so `do-work` can execute it without ambiguity:

| Goal / pattern | Skill | Workflows |
|---|---|---|
| Literature-grounded theory building, data-driven theory generation, independent AutoDS reproduction, or logged AutoDiscovery exploration | `asta-flows:run-workflow` | `theory-generation`, `data-driven-theory-generation`, `secondary-reproduction`, `autodiscovery-exploration` |
| Turn an optimization/discovery goal with an automatic scorer into a validated task, or audit an evaluator for loopholes | `asta-evolve:evolve-setup` | `python-function`, `external-language`, `prompt`, `model-discovery`, `convert-existing-code`, `evaluator-red-team` |
| Run an evolutionary search (interactive, unattended Headless/local model, literature-in-the-loop, or baseline export) | `asta-evolve:evolve` | `in-session`, `headless`, `literature-in-the-loop`, `export-openevolve`, `export-shinkaevolve` |
| Inspect/verify/finalize runs or run end-to-end evolutionary research chains (law discovery, conjecture falsification, published algorithm reproduction, replication, claim certification, lineage analysis, Theorizer explanation) | `asta-evolve:evolve-inspect` | Core inspect/verify/report/finalize (no sub-workflow required); named workflows: `model-discovery`, `falsify`, `reproduce-published`, `replicate`, `certify-claim`, `explain-with-theorizer`, `lineage-analysis` |
| Single-step literature search/reports, targeted data analysis, unscored experiments/AutoDiscovery, hosted Theorizer, or claim verification | `asta-tools:*` | `asta-tools:find-literature`, `asta-tools:literature-report`, `asta-tools:analyze-data`, `asta-tools:experiment`, `asta-tools:autodiscovery`, `asta-tools:generate-theories`, `asta-tools:check-claims` |

## Quality bar

A good plan is one a fresh agent could execute without asking design questions. Concretely:

- Each step says **what to do**, **which tool/skill**, and **what artifact it produces**.
- File paths are explicit, not "save somewhere appropriate".
- External calls (CLIs, APIs) include the exact subcommand.
- Order respects dependencies between steps.

## Out of scope

- Executing the plan (that is **do-work**).
- Deciding whether the goal itself is worth doing (that is **brainstorm**).
- Reviewing outcomes (that is **review-work**).
