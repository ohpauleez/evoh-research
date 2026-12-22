# Explain improvements with Theorizer

Turn the empirical improvement lineage of an evolutionary run into literature-
grounded scientific theories using the **local** `theorize --mission-statement`
tool set up by `asta-flows:run-workflow`.

## 1. Extract empirical findings from the run

1. Read authoritative engine records:

   ```sh
   asta evolve status RUN --json
   asta evolve best RUN --k 3 --json
   asta evolve lineage RUN --format jsonl
   ```

2. Identify every lineage step where the best development score improved (plus
   any notable dead ends, screened-out mechanisms, or high-variance jumps).
3. For each improvement step, inspect the candidate's diff against its primary
   parent (`candidates/<id>/files/` vs parent), `summary`, visible `metrics`,
   `instances` (best/worst cases), `functional_duplicate_of`, and final/verify
   outcomes (`final.json`).
4. Flag any suspected artifact or loophole rather than dropping it silently.

## 2. Draft Theorizer's mission statement

Write `<OUT>/mission.md` in the exact shape used by `asta-flows:run-workflow`'s
`data-driven-theory-generation.md` workflow, substituting evolutionary lineage
findings in place of AutoDS experiments:

```markdown
<the research question: why do the winning mechanisms improve performance on TASK?>

EMPIRICAL FINDINGS FROM THIS RUN'S OWN EXPERIMENTS, computed by universal-evolve on <task name>
(<n> evaluated candidates, <k> best-score improvements; integrity: <mode>/<profile>). The theories
you form must account for them: a mechanism that cannot explain a finding below is wrong for this
data, however well it reads against the literature. Do not restate the findings as theories.
Explain them, and say which candidate IDs each theory covers.

SURPRISING:
- Candidate <cid> (parent <pid>, operator <op>, gen <g>): <concise mechanism/diff summary>
    found: dev score <parent_score> -> <score> (<direction>); key metrics/instances: <numbers>;
    final/verify: <final score or "not yet run">

OTHER FINDINGS:
- Candidate <cid> (parent <pid>, operator <op>, gen <g>): ...

WHAT THE SEARCH COULD NOT SETTLE:
- Integrity & profiles: <single|split>/<cooperative|contained>; proposer: <profile>.
- Development vs. final scores: <side-by-side numbers, dataset_version, final.kind, or "dev only">.
- Functional duplicates: <count/share of functional duplicates and what stayed invariant>.
- Remaining confounds, instance gaps, or unverified hypotheses: <explicit caveats>.
```

Never omit `WHAT THE SEARCH COULD NOT SETTLE`: development-only gains, cooperative
trust limits, and functional duplicates must reach Theorizer explicitly.

## 3. Run local Theorizer via `asta-flows:run-workflow`

Follow `asta-flows:run-workflow`'s setup and `theory-generation.md` /
`data-driven-theory-generation.md` steps:

1. Check environment readiness (`command -v theorize` and `theorize doctor`;
   install via `uv tool install --upgrade --python 3.13 asta-theorizer --with "pymupdf4llm<2"`
   if missing, and ensure provider keys are configured before running).
2. Run Theorizer in `<OUT>/theory` with the mission statement attached to `plan`
   and every `theories generate` pass:

   ```bash
   theorize -p <OUT>/theory init
   theorize -p <OUT>/theory plan "<question>" --mission-statement "$(cat <OUT>/mission.md)"
   theorize -p <OUT>/theory papers search "<search query>"
   theorize -p <OUT>/theory papers fetch --top <papers>
   theorize -p <OUT>/theory extract
   theorize -p <OUT>/theory theories generate --max-data-tokens 750000 \
     --mission-statement "$(cat <OUT>/mission.md)"
   theorize -p <OUT>/theory show theories
   ```

   Check in before running optional variable-discovery / extra schema passes
   (`theorize discover`, `schemas from-discovery`), which cost several times the
   first pass.

## 4. Link theories to candidates & handle testable predictions

1. Write `<OUT>/theories-linked.md` mapping each generated theory to:
   - the specific candidate IDs (`c-0000xx`) and score transitions it explains;
   - any surprising improvement that **no** theory explains (the gap);
   - concrete falsifiable predictions (which can feed into `workflows/falsify.md`).
2. **Evaluation-identity rule:** if a theory's predictions motivate adding new
   **development** test cases, changing `evaluate.inputs` changes the evaluation
   identity. Always start a new run or `asta evolve fork` — **never** modify
   `evaluate.inputs` mid-run and **never** alter or reuse a held-out final
   dataset as development cases.

## 5. Index artifacts

Register `<OUT>/mission.md`, `<OUT>/theories-linked.md`, and the Theorizer
outputs with `asta documents --root .asta/evolve add file://ABSOLUTE_PATH ...`
(`--root` before `add`) and update `.asta/evolve/index.yaml`.
