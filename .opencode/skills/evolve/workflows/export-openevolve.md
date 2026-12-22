# OpenEvolve baseline

Use only single-file code/prompt tasks. Multi-file tasks are refused, not silently
flattened. Pin OpenEvolve to the supported commit recorded in the engine docs.

```sh
asta evolve export TASK --to openevolve --out EXPORT --agent opencode --model MODEL --json
sh EXPORT/run.sh
```

Set agreed budgets and the bridge cost threshold with export `--set` overrides
before starting (`--set budget.cost_usd=N`); without one the Headless export and
the bridge refuse unless the operator explicitly allows `--no-cost-limit`. The bridge preflights Headless, starts before OpenEvolve, answers
every queued request (even failures with an empty answer), and records usage.
The exported evaluator runs the full native plan under the frozen identity;
non-ranked candidates are flagged as errors and private metrics never export.

OpenEvolve iterations are logical proposals, **not** an evaluation-launch budget.
Report physical attempts and launches separately. Notes/injections, native island
decisions and the native proposal budget semantics are not preserved. A held-out
or verify evaluator is never exported: import first, then inspect/verify/finalize.
Generated run.sh imports even a failed OpenEvolve run. Imported records are not
resumable; use fork for further search. Missing traces/bridge records make history
incomplete. Shinka is available through the separate export-shinkaevolve workflow.
