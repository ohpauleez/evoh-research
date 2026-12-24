---
name: review-work
description: Critic skill. Given an executed work item (status pending-assessment), assess whether the Goal was actually accomplished. Identify the root cause when it was not (incorrect assumption, technical blocker, missing data). Updates work/<slug>/README.md Assessment section.
allowed-tools: Read(work/**) Read(.asta/evolve/**) Read(project.md) Edit(work/**) Bash(ls work/**) Bash(jq *) Skill(asta-tools:check-claims)
---

# Review Work

Independent assessment of executed work. Reads only what is on disk; it does not see the executor's reasoning, by design.

## Input

`work/<slug>/README.md` with `status: pending-assessment`, plus the artifacts under `work/<slug>/data/`.

## Output

Same README, updated:

- `# Assessment` populated with a verdict and explanation (see template below).
- Frontmatter `status: done` (if goal was accomplished) **or** `status: needs-input` (if it was not and human direction is needed) **or** `status: pending-plan` (if the assessment recommends a fresh plan attempt).

## Checks

1. **Goal vs Results.** Re-read the `# Goal` section. Compare against `# Results`. Does the work actually answer the goal, or only adjacent questions?
2. **Artifacts exist.** For every artifact named in `# Results`, verify it is present under `work/<slug>/data/`.
3. **Plan adherence.** Did execution follow the plan? Documented deviations are acceptable; undocumented substitution is a red flag.
4. **Evidence quality.** Are claims in `# Results` supported by the artifacts? Spot-check by reading a sample. For prose claims backed by `.ev` evidence entries, load the `asta-tools:check-claims` skill and apply its rubric rather than a second opinion of your own. For `asta-evolve` work items, match the assessment to the item's phase (keep review strictly read-only — never run evaluators or seal runs during review):
   - **Setup / red-team / post-run analysis item** (`evolve-setup`, `evaluator-red-team`, `lineage-analysis`, `explain-with-theorizer`): verify the item's own authoritative evidence in `work/<slug>/data/` (or `.asta/evolve/**`) — `validation.json` and trap outcomes for setup/red-team audits, or analysis summaries grounded in `packets.csv`/`lineage.csv` and `run.json` (stating denominator, `history_complete`, and profiles) for post-run analysis — without demanding held-out finalization scores when none apply to the item's goal.
   - **Launch item** (starting a background `asta evolve run`): verify startup evidence in `work/<slug>/data/` (run path, preflight confirmation, job/process handle, log path, effective budgets, billing, and profiles). Accept *"dev/final scores deferred to dependent inspect/finalize work item"* — never pressure the executor to finalize early.
   - **Inspect / verify / finalize item**: require authoritative evidence in `work/<slug>/data/` (or `.asta/evolve/**`) stating integrity mode, `final.kind`, and both evaluation and proposer profiles, with development and final/verified scores side by side (or explicitly *"development only — held-out finalization deferred to separately authorized work item"* on a pre-final inspection item).
   - **Novelty / record claims**: for any "new", "first", "record", or "better than published" claim, apply `asta-tools:check-claims` and verify that completed certification evidence from `asta-evolve:evolve-inspect` (`certify-claim`) is present in `work/<slug>/data/`. If certification is missing, do **not** invoke `evolve-inspect` yourself — flag the claim as uncertified and set `status: pending-plan` recommending a separate certification work item via `asta-evolve:evolve-inspect`.

## Assessment template

```markdown
# Assessment

## Verdict
<accomplished | partial | not accomplished>

## Reasoning
<one or two paragraphs explaining the verdict against the Goal>

## Root cause (if not fully accomplished)
<one of: incorrect assumption | technical blocker | missing data | scope drift | other — with a sentence of detail>

## Recommended next status
<done | needs-input | pending-plan>
```

## Verdict rules

- `accomplished` → set `status: done`.
- `partial` with a clear next step the agent can take → set `status: pending-plan` and write a short note in the Assessment recommending what to plan next.
- `partial` or `not accomplished` requiring user input → set `status: needs-input`.

## Out of scope

- Re-running the work. That is **do-work**.
- Drafting a new plan. That is **plan-work**.
- Committing or indexing. That is **save-work**.
