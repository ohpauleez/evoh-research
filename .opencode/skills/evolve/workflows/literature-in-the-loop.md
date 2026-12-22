# Literature in the loop

Bring published methods, best-known bounds, and targeted literature insights into
an evolutionary run through recorded, auditable channels (`candidate.seeds`,
`context.files`, `note add`, and `inject`). Research inputs never set or alter
scores: every candidate is scored exclusively by engine evaluator launches.

## 1. At the start of a search

Before running `asta evolve start`:

1. Use `asta-tools:find-literature` (`asta literature find`, the single-shot form
   intended for steps inside a longer workflow) to locate:
   - the best-known published value or bound, with full citation;
   - published algorithms, heuristics, or baselines for the problem;
   - public domain constraints or structural insights.
2. Record the best-known value and its citation in `task.md`.
3. Add checked published implementations as extra seed directories under
   `candidate.seeds` (or `--seed-candidate DIR` at `start`), matching the primary
   seed's interfaces and protected regions (`candidate.protected = "shared"`).
4. Place concise public background summaries in `context.files`. Never include
   held-out evaluation data or anything derived from `final.dir`.

## 2. When progress stalls mid-run

Check `asta evolve status RUN --brief --json` periodically (every 10 tells in
in-session runs). When `research_due` is `true` (or, only if `[search.research]`
is not configured, when stagnation reaches the operator's research trigger —
never override `research_due: false` within an already-serviced episode when
`[search.research]` is configured):

1. Inspect the current best candidate (`asta evolve best RUN --k 3 --json`) and
   recent failure/screening feedback (`asta evolve lineage RUN --format jsonl`).
2. Formulate a targeted literature question grounded strictly in the public task
   description, development feedback, and bottlenecks — never held-out inputs.
3. Run `asta literature find "<targeted question>" -o /tmp/evolve-lit.json --timeout 300`
   via `asta-tools:find-literature`, save the result under `.asta/evolve/` or
   `.asta/documents/literature/find/`, and inspect the top papers and snippets.
4. Synthesize a concise Markdown note (under `context.notes_max_chars`, ≤ 64 KiB)
   with explicit citations and actionable algorithmic ideas, and add it to the run
   with `--research-step` so the engine records the episode, increments
   `funnel.research_steps`, clears `research_due`, and enforces
   `search.research.max_steps`:

   ```sh
   asta evolve note add RUN NOTE.md --author research --research-step --usage USAGE.json --json
   ```

   Record the literature search with `"usage_status": "not_applicable"` in
   `USAGE.json` when no model tokens were billed for the search call itself; never
   fabricate zero token costs for LLM calls.
5. If the literature suggests a concrete implementable method, write the candidate
   files into a clean directory matching `candidate.paths` (keeping protected
   regions intact) and inject it **without** re-passing the already-added
   `NOTE.md` (passing `--note-file` creates an additional note and would duplicate
   `NOTE.md` inside `context.notes_max_chars`):

   ```sh
   asta evolve inject RUN CANDIDATE_DIR --json
   ```

   Use `--note-file INJECT_NOTE.md` only when attaching a *separate* short note
   specific to the injected candidate that was not already added in Step 4.
   Injections permanently consume proposal budget (`budget.proposals`) and are
   evaluated by the engine under the run's single evaluation identity.
6. Resume the search loop. Subsequent packets automatically include the hashed
   note (newest first, up to `context.notes_max_chars`).

## Unattended Headless automation

For unattended Headless runs (`asta evolve run`), configuring `[search.research]`
(`after`, `max_steps`, `command`, `mode`, `timeout`) runs the query → literature
search → note loop automatically when stagnation reaches `after`. Preflight checks
that the literature command is on `PATH` and Asta is logged in (`asta auth status`)
before dispatching. Exports (`openevolve`, `shinkaevolve`) do not run research
steps.

## Evidence & indexing

- Register the literature search outputs and run report under `.asta/evolve/`
  with `asta documents --root .asta/evolve add file://ABSOLUTE_PATH ...` and
  update `.asta/evolve/index.yaml`.
- State the evaluation and proposer profiles honestly. Do not claim that
  literature caused an improvement without a controlled comparison against a
  matched run without research injection.
