---
name: evolve
description: Run an evaluator-owned evolutionary search for better programs, algorithms or prompts. Use for "run evolution", "improve this scored algorithm", "AlphaEvolve-style search", or "continue this evolve run" after a task has been validated.
allowed-tools: Bash(asta evolve *) Bash(asta documents *) Bash(headless *) Read Write(.asta/evolve/**) Write(~/.asta/evolve/**) Skill(asta-tools:find-literature) Skill(asta-evolve:evolve-setup) Skill(asta-evolve:evolve-inspect)
---

# Run evolutionary search

Require a validated task with negative controls/traps. Otherwise hand off to
asta-evolve:evolve-setup. Scores come only from engine evaluator launches.

## Route once

If parameters are fixed, proceed without another question. Otherwise show one
table (task, proposer, agent/model, response mode, evaluation/proposer profiles,
billing, proposals/evaluations/wall/cost limits, research trigger) and ask once.

- Interactive and at most 100 proposals: [in-session](workflows/in-session.md).
- Unattended or larger: [Headless](workflows/headless.md).
- Proven-engine baseline: [OpenEvolve export](workflows/export-openevolve.md).
- Shinka baseline: [ShinkaEvolve export](workflows/export-shinkaevolve.md).
- Literature seeding & stagnation research: [literature in the loop](workflows/literature-in-the-loop.md).

Multi-objective tasks declare 2–4 objectives with directions, bounds and an engine
combination (weighted, chebyshev, or lexicographic). Scalar selection is the
default; the front and front inspirations are supported. Experimental techniques
and Pareto selection stay opt-in until the pre-registered development adoption
rule passes. Fewer than five live replicates, mock results and held-out data cannot
change defaults. Use `benchmark run` for a manifest matrix and `benchmark adopt`
for the evidence decision, not an impression from one run.

Use `.asta/evolve/YYYY-MM-DD-task-name/` for run records. Use an isolated work root
outside project trees. In-session runs pass `--work-root ~/.asta/evolve/work` so
the existing Asta file hook can approve workspace writes. In-session proposers
are always **cooperative: no confidentiality or host isolation**; subagents inherit
the harness's permissions. Headless files mode requires contained or explicit
`--trust-local`. Never silently downgrade containment.

## Watch the evidence

Every 10 tells inspect `status --brief --json`; retain only outcome JSON in the
orchestrator context. Every 25 tells, or after a large best-score jump, read the
top three candidates and summaries. Look for traps, hard-coding, tolerance
exploits, pathological complexity or answers right for the wrong reason. Stop
and report an apparent loophole; modifying the evaluator requires a new run.

If most packets end `error`, `timeout` or `parse_failed`, stop and diagnose rather
than burn the remaining budget. Do not hide failed proposals or retry a parse
failure; physical call failures have their own bounded retry policy.

When `research_due` is true (or stagnation reaches the run's research trigger),
follow [literature in the loop](workflows/literature-in-the-loop.md): run a
targeted public-development query with asta-tools:find-literature, add a short
cited note via `note add`, and inject any concrete method via `inject` (which
consumes proposal budget and is engine-scored). Do not claim research caused an
improvement without a controlled comparison. For end-to-end research chains
(`model-discovery`, `falsify`, `reproduce-published`, `certify-claim`,
`explain-with-theorizer`, `lineage-analysis`, `replicate`), hand off to
asta-evolve:evolve-inspect.

Never run a `heldout` final during search; never put held-out material or anything
derived from it into a note, context or injected candidate. `verify` is allowed
only for `final.kind = "verify"` and never changes development ranking. Never
report self-assessed scores or authorize paid billing without operator consent.
Cost is an observed stop threshold, not a hard cap; in-flight calls can overshoot.

At completion hand off to asta-evolve:evolve-inspect with the run path and limits.
