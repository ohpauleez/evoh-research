# Prompt

Use `asta evolve init TASK --template prompt --json`. A UTF-8 `prompt.md` candidate
is edited whole. No candidate code runs, so single-mode evaluation is appropriate.
Keep the evaluator model, rubric, labels and dataset version in declared inputs.
Use Headless `--allow none` with a supported agent; report every evaluator call's
usage in `result.json.usage`. Choose repeats for nondeterminism and disjoint final
examples. Keep ground-truth labels out of proposer context.

Agree on model, billing and an observed-cost threshold **before** any live
validation. Subscription is the default; never authorize API/auto fallback on the
operator's behalf. The example scaffold is synthetic, not a dataset benchmark.
