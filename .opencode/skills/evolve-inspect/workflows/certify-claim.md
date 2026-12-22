# Certify a claim

Run this workflow before using any **"new"**, **"first"**, **"record"**, or
**"better than published"** wording about an evolutionary search result. A
development score improvement is never sufficient by itself to support a novelty
or record claim.

## 1. Establish the published reference

1. Read `TASK/task.md` for the recorded best-known value and citation.
2. If absent, stale, or uncertain, run `asta-tools:find-literature` (`asta
   literature find`) to retrieve the current best-known published result, bounds,
   and exact evaluation conventions (constraints, tolerances, normalization, and
   hardware/dataset regime).
3. Verify apples-to-apples comparability between the task's evaluator and the
   literature definition. Flag any discrepancy immediately.

## 2. Run independent certification

- For `final.kind = "verify"` (constructive / mathematical tasks):

  ```sh
  asta evolve verify RUN --k 3 --json
  # or for multi-objective / product-catalogue runs:
  asta evolve verify RUN --front --json
  asta evolve verify RUN --products --json
  ```

  Confirm the candidate passes exact independent certification (e.g., exact
  rational arithmetic with tolerance 0, or exact MILP distance certification)
  rather than relying on a stochastic estimate or loose development tolerance.
- For `final.kind = "heldout"` (benchmarks, models, prompts):
  Warn the operator that `finalize` **seals** the run permanently, then run
  `asta evolve finalize RUN --k 3 --json` (or `--front`) once on an unexposed
  `dataset_version`. Check `run.json` (`final_exposed`) and confirm no held-out
  leakage occurred.
- If a candidate fails independent verification or held-out evaluation, **stop**:
  flag the failure, downgrade the claim, and do not report the development score
  as a record.

## 3. Check for equivalence and combinations of known results

Inspect the winning candidate's code, outputs, `products.jsonl`, and
`functional_duplicate_of` entries:
1. Check whether the discovered object or algorithm is equivalent (up to symmetry,
   isomorphism, relabelling, or algebraic simplification) to a known published
   construction or to the seed/literature baselines.
2. Check whether an apparent record is merely a known combination or direct sum
   of smaller known results, or exploits an unintended loophole or edge case.
3. For tasks with `instances`, check whether gains hold across instances or only
   on a single favourable case.

## 4. Draft evidence-matched wording & audit claims

1. Write the certification summary stating:
   - development and final/verified scores side by side;
   - `final.kind`, `dataset_version`, integrity mode (`split`/`single`), and both
     evaluation and proposer profiles (stating clearly that cooperative mode
     provides no confidentiality or host isolation);
   - the cited literature reference and exact comparison basis;
   - equivalence/combination checks performed and any remaining caveats.
2. If any requirement above is missing, phrase the result strictly as a
   **"development improvement"** and state what certification is missing.
3. Run `asta-tools:check-claims` over the draft report or claim prose to verify
   every quantitative and novelty assertion is strictly backed by attached
   evidence, and fix any `unsubstantiated` or `weak` claims.

## 5. Index artifacts

Run `asta evolve report RUN --json` if not yet generated, save the certification
write-up alongside the run under `.asta/evolve/`, register every artifact with
`asta documents --root .asta/evolve add file://ABSOLUTE_PATH ...` (`--root`
before `add`), and update `.asta/evolve/index.yaml`.
