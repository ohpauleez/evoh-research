---
name: evolve-inspect
description: Inspect universal-evolve results, compare development and independent final scores, verify or seal a run, and index reports. Use for "show the best candidate", "inspect evolution", "verify the result", or "finalize this search".
allowed-tools: Bash(asta evolve *) Bash(asta documents *) Bash(python3 *) Read Write(.asta/evolve/**) Skill(asta-tools:artifacts) Skill(asta-tools:asta-documents) Skill(asta-tools:find-literature) Skill(asta-tools:analyze-data) Skill(asta-tools:autodiscovery) Skill(asta-tools:generate-theories) Skill(asta-tools:check-claims) Skill(asta-flows:run-workflow) Skill(asta-evolve:evolve-setup) Skill(asta-evolve:evolve)
---

# Inspect an evolutionary run

1. Read `asta evolve status RUN --json`, `best RUN --k 3 --distinct-fingerprints --json`,
   `lineage RUN --format jsonl`, and `products RUN --json`. Use authoritative
   engine records, not a proposer's reported performance. Read task.md for the
   reference value/citation; use asta-tools:find-literature if it is absent.
2. Read the best files/diffs and summaries. Flag exploits, functional duplicates,
   failed verification and instance-specific overfitting. Do not promote a
   screened-out, invalid or erroring candidate using its partial-stage score.
3. For `final.kind = "verify"`, `asta evolve verify RUN --k 3 --distinct-fingerprints --json`
   independently re-checks distinct functional behaviours without sealing. It does
   not alter development ranking and its detailed results never enter proposer
   context. Do not use verify on heldout.
4. **Warn before sealing** unless the operator already explicitly authorized it:
   `finalize` prevents further search/tells. Require a stopped run (no leases or
   evaluations). `asta evolve finalize RUN --k 3 --distinct-fingerprints --json`
   seals **before** any final result is revealed. Without a final evaluator it seals with development-only
   evidence. A further search needs fork; held-out exposure is carried forward
   and later held-out claims need a new dataset_version. Repeated finalization is
   another recorded attempt, not a way to tune the development search.
5. `asta evolve report RUN --json` produces report.md, index.md and manifest.json.
   Use `--plot` only with the optional plotting dependency installed.
6. Follow asta-tools:artifacts for the date-first `.asta/evolve/` layout. Register
   `manifest.json` artifacts into `.asta/evolve/index.yaml` in one step with
   `python3 scripts/index-report.py RUN --root .asta/evolve` (verifies manifest
   SHA-256 hashes; pass `--all` for JSONL projections or `--extra FILE` for
   supporting reports), or register individual files with
   `asta documents --root .asta/evolve add file://ABSOLUTE_PATH ...` (`--root`
   goes **before** `add`). Use asta-tools:asta-documents for index details.

## Reply

For multi-objective runs, inspect `best --front` and report raw/normalized
objectives, clipping, the front and normalized hypervolume. `verify --front` and
`finalize --front` still use the final budget and never alter development ranking.
Benchmark development reports are exploratory until five live replicates support
an adoption decision; the locked final matrix needs separate authorization and
is never a tuning dataset.

Give development and final scores side by side, final kind/dataset version,
integrity mode and both profiles. Include reference/citation, what changed from
the seed, funnel and functional duplicates, best/worst instances, products,
verification failures, budgets and cost bases, unknown usage, exposure/history
limitations, and artifact links. Cooperative means **no confidentiality or host
isolation**; contained evidence applies only to tested runtimes/configurations.
Development improvement is not a new scientific record.

Any "new", "first", "record" or "better than published" claim requires
[certifying the claim](workflows/certify-claim.md) — independent certification,
checks against known/equivalent results, and asta-tools:check-claims. If this
evidence is missing, say "development improvement" and explain the gap.
Data-analysis handoffs go to asta-tools:analyze-data; local research workflows
go to asta-flows:run-workflow.

## Research workflows

- [Certify a claim](workflows/certify-claim.md): independent verification,
  equivalence/combination checks, and asta-tools:check-claims before novelty claims.
- [Explain with Theorizer](workflows/explain-with-theorizer.md): lineage
  improvements as a mission statement for local `theorize --mission-statement`
  via asta-flows:run-workflow.
- [Lineage analysis](workflows/lineage-analysis.md): unbiased packet-level CSV
  (`asta evolve packets`) and candidate lineage export to asta-tools:analyze-data
  (or asta-tools:autodiscovery across many runs).
- [Replicate](workflows/replicate.md): 5 independent runs from original `TASK`
  seeds on a new `dataset_version` against an equal-budget single-incumbent
  `(1+1)` baseline (≥ 4/5 rule).
- [Model discovery](workflows/model-discovery.md): literature baseline, data
  selection, extrapolation search, disjoint finalization, and Theorizer explanation.
- [Falsify](workflows/falsify.md): turn a conjecture or theory prediction into a
  violation-score search with `task.target` and `final.kind = "verify"`.
- [Reproduce published](workflows/reproduce-published.md): verify a published
  seed against reported numbers, evolve, and compare on held-out data.
- Literature in the loop: use asta-evolve:evolve (`literature-in-the-loop`).
- Standalone evaluator red-team: use asta-evolve:evolve-setup (`evaluator-red-team`).
