# End-to-end model discovery

Discover scientific laws or quantitative models from data by chaining literature
baselines, data analysis, extrapolation-scored evolutionary search, held-out
regime testing, and Theorizer explanation.

## 1. Establish the human baseline law

Use `asta-tools:find-literature` (`asta literature find`) to identify the standard
published law(s) or parametric baseline models for the phenomenon, their
reported error metrics, physical/domain constraints, and parameter counts. Record
the baseline and citation.

## 2. Select the relationship and dataset

Choose how to inspect and prepare the data:
- **Targeted question on known data (default):** use `asta-tools:analyze-data`
  to inspect distributions, missing values, units, leverage points, and candidate
  variables, and to define a clean **extrapolation split** (never a random
  reshuffle of development points).
- **Open exploration of a dataset with an intent:** use `asta-tools:autodiscovery`
  (explicitly warning the operator if using the hosted remote service, which
  uploads data and consumes credits).

Define three disjoint regimes/splits:
1. **Development fit split** (`execute` fits parameters here);
2. **Development scored split** (`score` measures extrapolation beyond every fit
   point and returns per-group `instances`);
3. **Held-out final regime** (`final.dir` outside the task directory, `final.kind
   = "heldout"`, disjoint regime never seen during setup or search).

## 3. Scaffold and validate the task

Hand off to `asta-evolve:evolve-setup` using its `model-discovery` template:
- Seed `candidate.root` with the simplest baseline (or published human law, with
  additional published baselines under `candidate.seeds`).
- Declare explicit parameter bounds and, if complexity vs. accuracy is a trade-off,
  use 2 objectives (e.g., error + `n_params`) with bounds and engine combination.
- Pin numerical libraries (`requirements.txt` / container digest) and pin
  single-threaded BLAS/OpenMP in `evaluate.env` if timing or reproducibility
  matters.
- Red-team the evaluator (constant predictor negative control, training-lookup
  and overfitting traps) and pass `asta evolve validate --negative ... --trap ...`.

## 4. Search and finalize on the disjoint regime

1. Run the evolutionary search via `asta-evolve:evolve` under agreed budgets,
   cost threshold, billing, and profiles (prefer split/contained evaluation).
2. Audit the top candidates for overfitting, numerical fragility, or degenerate
   parameterizations (`instances` worst-case groups and `functional_duplicate_of`).
3. Once stopped and authorized by the operator, seal and run `asta evolve
   finalize RUN --k 3 --json` (or `--front` for multi-objective tasks) **once** on
   the disjoint held-out regime. Compare development vs. held-out error side by
   side against the cited published baseline.

## 5. Explain the winning form with Theorizer

Follow `workflows/explain-with-theorizer.md` to pass the winning law(s), diffs,
development vs. held-out scores, and caveats to local `theorize --mission-statement`
(via `asta-flows:run-workflow`), producing theories linked to candidate IDs.

## 6. Index artifacts

Run `asta evolve report RUN --json`, register the report, data-analysis outputs,
and Theorizer explanation with `asta documents --root .asta/evolve add
file://ABSOLUTE_PATH ...` (`--root` before `add`), and update
`.asta/evolve/index.yaml`.
