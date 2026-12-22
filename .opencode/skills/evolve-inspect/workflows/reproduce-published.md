# Reproduce and extend a published algorithm

Use a published algorithm and its reported performance as the verified starting
point, then evolve improvements and compare fairly on held-out data (the ADRS
pattern).

## 1. Retrieve the published algorithm and benchmark protocol

Use `asta-tools:find-literature` (`asta literature find`) to collect:
- the primary paper's citation, algorithm description, and reference code (if
  public);
- the exact datasets/traces, constraints, evaluation metrics, hardware/runtime
  assumptions, and reported numbers.

Record the citation, published numbers, and any protocol differences in `task.md`.

## 2. Build and verify the published seed

Hand off to `asta-evolve:evolve-setup`:
1. Place the published implementation (or a faithful reimplementation) in
   `candidate.root` (and any alternative published baselines in
   `candidate.seeds`, sharing interfaces and protected bytes).
2. Construct the evaluator (`execute`/`score`, prefer split/contained) to match
   the published protocol as closely as possible, with held-out traces/datasets
   placed in a separate `final.dir` (`final.kind = "heldout"`).
3. Run `asta evolve validate TASK --negative ... --trap ... [--adversarial] --json`
   and confirm the seed's development score reproduces the published baseline
   within expected hardware/seed tolerance.
   - **If the seed does not reproduce the reported baseline**, stop and diagnose
     the discrepancy (data preprocessing, metric definition, bug, or hardware
     difference) before evolving. Document any unavoidable protocol difference
     explicitly.

## 3. Evolve from the verified seed

Run `asta-evolve:evolve` under agreed budgets, cost threshold, billing, and
profiles:
- Watch for trace-specific overfitting (`instances` breakdown) and functional
  duplicates.
- Every 25 tells (or after a large jump), audit the top 3 candidates to confirm
  improvements are genuine algorithmic changes rather than evaluator loopholes.

## 4. Held-out comparison & claim discipline

1. Once the run is `stopped` and the operator approves sealing, run:

   ```sh
   asta evolve finalize RUN --k 3 --json
   ```

   Also check the published seed's performance on the held-out set only through
   an authorized baseline run or explicit comparison protocol — never expose
   held-out data back into the search.
2. Present a side-by-side table: published paper number (with citation and any
   protocol differences), reproduced seed score (dev and held-out), and evolved
   candidate score (dev and held-out), with integrity mode, profiles, and cost
   bases.
3. Before claiming "better than published", complete `workflows/certify-claim.md`
   and `asta-tools:check-claims`.

## 5. Index artifacts

Run `asta evolve report RUN --json`, save the comparison report under
`.asta/evolve/`, register artifacts with `asta documents --root .asta/evolve add
file://ABSOLUTE_PATH ...` (`--root` before `add`), and update
`.asta/evolve/index.yaml`.
