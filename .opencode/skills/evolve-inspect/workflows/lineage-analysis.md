# Lineage and proposal analysis

Analyze what drove progress (or wasted budget) across an evolutionary run's
proposals, operators, models, and edit patterns without survivorship bias.

## 1. Export the right spreadsheet-safe CSV table

Choose the export that matches your denominator:

1. **Proposal-level analysis (required for valid rates, operator/model efficiency,
   and wasted budget):** export one row per issued packet, left-joined with
   candidate outcomes and packet-level usage/attempts:

   ```sh
   asta evolve packets RUN --format csv --spreadsheet-safe > RUN/packets.csv
   ```

   `packets.csv` includes **every** issued proposal — including pre-candidate
   failures (`parse_failed`, `out_of_region`, `unsafe_response`, `lease_expired`,
   `abandoned`, `cancelled`, and `duplicate`) that never create a candidate row.
   To reconcile **100% of total run spend** against `run.json.budgets.observed_cost`
   (including auxiliary `search.research`, periodic notes, diverse seeds, and
   evaluator-side model calls), add `--include-auxiliary`:

   ```sh
   asta evolve packets RUN --include-auxiliary --format csv --spreadsheet-safe > RUN/packets-full.csv
   ```
2. **Candidate-conditional analysis (lineage trees, diffs, and evaluated
   candidates only):** export candidate rows:

   ```sh
   asta evolve lineage RUN --format csv --spreadsheet-safe > RUN/lineage.csv
   ```

   **Never** compute proposal valid rates, cost per proposal, or operator failure
   rates from `lineage.csv` alone: omitting `parse_failed` and expired packets
   systematically biases the denominator in favour of operators or models that
   fail before candidate creation.

- Never include `--include-private` when sending data to an external or hosted
  analysis service if private metrics must stay hidden.
- Keep `RUN/run.json` (`funnel`, `profiles`, `history_complete`, `usage`) and
  `RUN/report.md` alongside the CSV so incomplete histories or unknown usage are
  never misread as zero cost or complete coverage.

## 2. Targeted analysis with `asta-tools:analyze-data` (default)

For a single run (or a small comparison), formulate a **targeted analytical
question** and hand off to `asta-tools:analyze-data` (DataVoyager):

- Example proposal-level questions (using `packets.csv`):
  - *"In `packets.csv`, which operators (`diff`, `rewrite`, `crossover`, `fix`, `inject`) and proposer models achieved the highest end-to-end valid rate (out of all issued packets, including `parse_failed` and `out_of_region`) and best improvement per proposer token?"*
  - *"Which failure modes (`parse_failed`, `invalid`, `screened_out`, `timeout`, `duplicate`) consumed the largest share of proposals and cost?"*
- Example candidate-conditional questions (using `lineage.csv` or `packets.csv`):
  - *"Among evaluated candidates, how do `diff` size (`added`/`removed` lines), generation depth, and functional duplicate rate relate to `improved_best` across islands?"*
- Confirm the dataset path and tightened question with the operator before
  submitting (note that `asta-tools:analyze-data` uploads the CSV to the user's
  hosted DataVoyager workspace and requires `asta auth status` valid).

## 3. Open exploration across many runs with `asta-tools:autodiscovery` (optional)

Reserve `asta-tools:autodiscovery` **only** for open-ended hypothesis exploration
across many runs (such as a multi-task, multi-arm `benchmark run` matrix CSV):

- **Explicit warning before dispatch:** the remote hosted AutoDiscovery service
  (`asta autodiscovery`) **uploads the dataset and consumes Asta credits**. The
  local CLI (`auto-discovery`) executes locally using the user's own LLM API keys.
  Confirm mode, upload consent, and budget with the operator first.
- Do not use AutoDiscovery (or exploratory lineage correlations) to override the
  pre-registered development adoption rules (`benchmark decide` / `benchmark adopt`).

## 4. Summarize & index

1. Read the exported DataVoyager JSON log (`dv-artifacts/data/<uuid>.json` —
   `asta artifacts --format md` emits raw DataVoyager execution logs as JSON) and
   write a concise Markdown findings summary (`lineage-analysis-summary.md`)
   grounded in exact numbers from `packets.csv` / `lineage.csv`, explicitly
   naming the denominator used (`row_kind == "packet"` vs `--include-auxiliary`),
   whether `history_complete` was true, the evaluation/proposer profiles, and any
   unknown usage.
2. Register the Markdown summary, raw DataVoyager payload, and run report under
   `.asta/evolve/` via `python3 scripts/index-report.py RUN --extra lineage-analysis-summary.md`
   or `asta documents --root .asta/evolve add file://ABSOLUTE_PATH ...` (`--root`
   before `add`), updating `.asta/evolve/index.yaml`.
