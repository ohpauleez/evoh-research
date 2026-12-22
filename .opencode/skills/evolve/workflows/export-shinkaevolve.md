# ShinkaEvolve baseline

Use single-file code candidates whose extension is supported by `shinka_run`.
Prompt, multi-file and several-seed tasks are refused, not flattened silently.

```sh
asta evolve export TASK --to shinkaevolve --out EXPORT --agent opencode --model MODEL --effort high --headless /path/to/headless --json
sh EXPORT/run.sh
```

Set an authorized cost threshold and bases with export `--set` overrides before
running (`--set budget.cost_usd=N`); without one the export refuses unless the
operator explicitly allows `--no-cost-limit`. Pin `--model`: the shim refuses any
other route. OpenCode V2 requires the compatible Headless fork until upstreamed;
Claude with `--billing api` is refused because Shinka strips its key.
Generated evaluate.py is self-contained and calls the full native evaluation
plan under the frozen identity. `correct.json` controls eligibility: failures do
not outrank valid negative scores. Private metrics and final evaluators are not
exported. Multi-objective combinations are preserved, but native fronts,
inspirations, Pareto selection, notes and injections are not.

The Headless shim uses an isolated workspace, enforces permissions/billing,
prompt and cost limits, stops Headless's whole process group on timeouts or
signals (a cancelled call has unknown cost), and records raw usage provenance in
usage-sidecar.jsonl. Task islands map to Shinka islands; the import drops
Shinka's island copies. Shinka
serializes Headless calls; generations are logical proposals, while resampling
and auxiliary calls are additional physical effort. Pinned Shinka counts the seed
in its generation limit, so the exporter maps N proposals to N+1 total generations.
The native Shinka financial
cap is not mapped from cost_usd; use `--shinka-max-api-costs` only deliberately.

The generated script imports even a failed Shinka run. Imported runs are
inspectable/finalizable but never resumable. Missing attempt_log or sidecars must
be reported as incomplete history or unknown effort, not zero cost. Inspect first,
then verify/finalize only with the operator's authorization; never use final
evaluations to adopt a technique.
