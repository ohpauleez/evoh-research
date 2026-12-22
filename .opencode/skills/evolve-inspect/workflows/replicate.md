# Replicate an evolutionary search

Test whether an evolutionary search **independently** rediscovers strong
solutions from the original task starting conditions and outperforms an
equal-budget single-incumbent baseline across fresh RNG seeds and an unexposed
final dataset.

## 1. Establish equal starting conditions and a fresh final dataset

- **Independent starting conditions:** every replicate and every baseline run
  must start from the **original `TASK` and its original seed(s)** (`asta evolve
  start TASK`), **not** from `asta evolve fork` of an already-optimized
  incumbent. Starting from an incumbent leaks prior search effort into the
  replicates and does not establish independent replication.
- **Unexposed final dataset:** prepare a **new, unexposed** final dataset
  directory (`NEW_FINAL_DIR`) and a new `dataset_version` string
  (`NEW_DATASET_VERSION`) that has never been revealed to any prior run. (For
  `final.kind = "verify"`, independent exact verification has no hidden data and
  may reuse the verifier, recorded explicitly.)
- **Target policy:** if `TASK` declares `task.target`, note that the engine
  drains any run as soon as a seed or candidate reaches `target` (inclusive).
  Ensure every replicate and baseline uses the exact same target policy (for
  equal-budget comparison across full proposal budgets, use a task copy without
  early-stop `task.target`, or state explicitly that early target stops are part
  of the comparison and compare finalized scores plus proposals used).

Confirm budgets, proposer settings, billing policy, cost threshold, and profiles
with the operator before launching 5 independent replicates plus the baseline
(6 runs total).

## 2. Run 5 independent replicates from `TASK`

For `i = 1..5` with distinct RNG seeds (`S_1..S_5`):

```sh
asta evolve start TASK \
  --run .asta/evolve/YYYY-MM-DD-task-rep-$i \
  --rng-seed $S_i \
  --set "final.dir=\"$NEW_FINAL_DIR\"" \
  --set "final.dataset_version=\"$NEW_DATASET_VERSION\"" \
  --json
```

Run each replicate with the exact same proposal/evaluation budgets, proposer
route, billing policy, and profiles as the reference protocol (via
`asta-evolve:evolve`), then stop/drain cleanly and finalize each replicate once
on `NEW_DATASET_VERSION`:

```sh
asta evolve finalize .asta/evolve/YYYY-MM-DD-task-rep-$i --k 1 --json
```

## 3. Run the equal-budget single-incumbent `(1+1)` baseline

Start a single-island, rewrite-only `(1+1)` hill-climbing baseline from the
**exact same `TASK` seeds**, with the same `budget.proposals`,
`budget.evaluations`, proposer route, and new `[final]` settings (TOML
inline-table syntax for `--set`):

```sh
asta evolve start TASK \
  --run .asta/evolve/YYYY-MM-DD-task-baseline \
  --rng-seed $S_BASE \
  --set 'search.operators={rewrite = 1}' \
  --set search.islands=1 \
  --set search.island_capacity=1 \
  --set "final.dir=\"$NEW_FINAL_DIR\"" \
  --set "final.dataset_version=\"$NEW_DATASET_VERSION\"" \
  --json
```

Label this arm honestly as a **single-incumbent rewrite-only `(1+1)` baseline**
(it replaces the single island slot whenever a rewrite improves on the current
incumbent; it is an adaptive single-incumbent ablation against islands, archive
diversity, and `diff`/`crossover`/`fix` operators — **not** fixed-prompt i.i.d.
repeated sampling).

**Baseline configuration preconditions:** changing only `search.operators`,
`search.islands`, and `search.island_capacity` is sufficient only when `TASK`
uses default v0 `[search]` settings. If `TASK/evolve.toml` enables non-default
techniques (`search.repair.immediate`, `search.explore`, `search.preset`,
`search.island_models`, `search.bandit`, or `search.selection = "pareto"`),
those settings can override `rewrite`, conflict with `islands = 1` /
`island_capacity = 1`, or replace scalar elitism. Start the baseline from a task
copy with default scalar `[search]` (or explicitly disable those switches in the
baseline task) and verify the baseline's frozen `run.toml` before running.

Run to the same proposal budget and finalize once on `NEW_DATASET_VERSION`:

```sh
asta evolve finalize .asta/evolve/YYYY-MM-DD-task-baseline --k 1 --json
```

## 4. Score and assign the replication verdict

Compare each finalized replicate's top candidate final score (direction-aware;
for multi-objective tasks, combined score plus hypervolume) against the
finalized baseline on `NEW_DATASET_VERSION`:

- **Label `replicated`:** at least **4 of 5** independent replicates strictly
  beat the baseline on the new final dataset (all 6 runs started from the same
  original `TASK` seeds, shared the scoring identity, and completed with valid
  budgets).
- **Label `not replicated`:** fewer than 4 of 5 replicates beat the baseline, or
  any replicate fails verification/final validity.
- Do not impute missing or interrupted runs: report incomplete runs explicitly
  and do not award `replicated`.

*(Note: if instead you want to test **warm-start continued optimization** from an
existing incumbent using `asta evolve fork RUN --set ...`, both the continued
arms and any baseline must start from the exact same incumbent, account for the
source run's prior effort and `final_exposed` history, and be labelled
warm-start robustness — never independent replication.)*

## 5. Report and index

Write a replication summary table showing all 5 independent replicates +
single-incumbent `(1+1)` baseline (RNG seeds, original seed identity, development
vs. final scores, `dataset_version`, evaluation and proposer profiles, total
observed cost by basis, unknown usage, and the final verdict). Generate `asta
evolve report` for each run, register the summary and run reports with `asta
documents --root .asta/evolve add file://ABSOLUTE_PATH ...` (`--root` before
`add`), and update `.asta/evolve/index.yaml`.
