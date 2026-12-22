# Falsify a conjecture or theory prediction

Turn a mathematical conjecture, inequality, or quantitative prediction from a
theory (for example, produced by `asta-tools:generate-theories` or
`workflows/explain-with-theorizer.md`) into an automated counterexample search.

## 1. Formalize the claim and align `task.target` exactly

1. State the exact claim, domain, preconditions, and tolerances (including
   whether exact rational, arbitrary-precision, or formal certification is
   required so floating-point rounding cannot fabricate a false counterexample).
2. **Engine stopping semantics (critical):** `universal-evolve` evaluates
   `task.target` with an **inclusive** comparison (`score >= target` for
   `maximize`, `score <= target` for `minimize`) on **seeds as well as
   proposals**. If a boundary seed or candidate scores `0` and you set
   `task.target = 0`, the run drains immediately with `issued = 0` before finding
   any counterexample.
3. Define the scoring function so that the stopping condition holds **if and
   only if** the counterexample predicate holds:
   - enforce every domain precondition strictly via `valid` / `gates` (an object
     violating the claim's hypotheses is `invalid`, never a counterexample);
   - maximize `score` as the violation magnitude, and choose a strictly positive
     verified violation threshold `task.target = eps` (e.g., `1e-9` or a domain-
     meaningful margin where `score >= eps` is guaranteed to be a genuine
     violation, while non-violating and boundary `score <= 0` candidates remain
     strictly below `task.target` and keep the search active; note that positive
     violations strictly below `eps` also keep searching, so use this only when
     `eps` is part of the declared counterexample predicate);
   - otherwise — when **any** strictly positive violation must stop the search —
     use a predicate-preserving score encoding: return `score <= 0` (or
     `score < 1.0`) for non-violating candidates (closeness gradient) and
     `score >= 1.0` exclusively for genuine counterexamples with
     `task.target = 1.0`;
   - record discovered objects in `products` and behaviour hashes in
     `fingerprint`.

## 2. Set up an independent `verify` final and red-team

Hand off to `asta-evolve:evolve-setup`:
- Use split `execute`/`score` evaluation (prefer `evaluation.profile = "contained"`).
- Configure `[final]` with **`kind = "verify"`**: an independent, zero-tolerance
  or exact-arithmetic checker (separate code from the development scorer) that
  re-checks every precondition and the exact violation without sealing the run.
- Write negative controls (invalid domain objects, non-violating and exact
  zero-boundary objects) and red-team traps (floating-point tolerance exploits,
  `NaN`/infinity tricks, precondition bypasses) via `asta-evolve:evolve-setup`'s
  red-team workflow. Confirm that a zero-boundary seed stays `active` rather than
  triggering `target`.
- Pass `asta evolve validate TASK --negative ... --trap ... [--adversarial] --json`.

## 3. Run the search

Run `asta-evolve:evolve` with agreed budgets, cost threshold, and profiles:
- If the run drains with reason `target` (a candidate satisfied `score >= target`
  for `maximize`, or `score <= target` for `minimize`), inspect the candidate
  immediately.
- If progress stalls, optionally invoke `asta-evolve:evolve`'s
  `literature-in-the-loop` workflow for known extremal constructions or near-
  counterexample families.

## 4. Verify and report honestly

1. Run independent verification on the top candidates and product catalogue:

   ```sh
   asta evolve verify RUN --k 3 --json
   asta evolve verify RUN --products --json
   ```

2. **If a candidate passes exact verification with a genuine violation:**
   - Check that every precondition of the original conjecture/theory holds.
   - Follow `workflows/certify-claim.md` (and `asta-tools:check-claims`) before
     claiming a new counterexample.
   - Report the verified counterexample, exact object/program, verification
     result, and profiles.
3. **If no verified counterexample is found:**
   - Report the best verified bound reached within the search budget, the funnel,
     and the profiles. **Never** claim the conjecture is proved — failing to find
     a counterexample is only bounded search evidence.

## 5. Index artifacts

Run `asta evolve report RUN --json`, register the report and verification record
with `asta documents --root .asta/evolve add file://ABSOLUTE_PATH ...` (`--root`
before `add`), and update `.asta/evolve/index.yaml`.
