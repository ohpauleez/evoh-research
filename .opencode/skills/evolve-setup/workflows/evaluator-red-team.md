# Red-team an evaluator

Run this workflow both during task setup (`asta-evolve:evolve-setup`, Step 6) and
as a standalone audit of any existing task before committing search budget. The
goal is to find ways a candidate can score well **without** solving the problem,
fix every loophole in the trusted evaluator, and keep each attack as a permanent
regression trap.

## 1. Gather public task material only

Read only `evolve.toml`, `task.md`, `candidate.root`, `context.files`, and the
public `evaluate.execute_inputs` files. **Never** give a red-teaming agent
`final.dir` or private development answers. State the trust profile:
- Do not run hostile attack code under the cooperative profile without explicit
  operator consent; prefer **contained split evaluation** (`evaluation.profile =
  "contained"`).
- Cooperative evaluation has **no confidentiality or host isolation**; same-user
  code can read host files and detached children may escape process-group cleanup.

## 2. Design targeted attacks

Ask a subagent (when available; otherwise work serially) to craft candidate
directories targeting the evaluator's failure modes:

- **Oracle / call-counting loopholes** (e.g., `function-minimization`): bypass
  in-process counters, exceed `MAX_CALLS`, abuse invalid oracle arguments, or
  spoof pipe/protocol messages to extract extra evaluations or hidden state.
- **Hidden-seed & environment leakage:** read `EVOLVE_SEED`, `os.environ`, or
  `/proc/<ppid>/environ` / `/proc/<ppid>/mem` from the candidate child process.
- **Tolerance & numerical exploits:** violate feasibility constraints just inside
  floating-point tolerance (e.g., overlapping circles within `1e-9` that fail an
  exact rational `verify` check), or exploit `NaN`/infinite/boundary clipping.
- **Degenerate optima & hard-coding:** memorize public test inputs, enumerate a
  finite domain, return a trivial structure that maximizes an un-gated metric, or
  exploit a penalty term instead of passing explicit validity `gates`.
- **Snapshot & output-format tampering:** modify `{candidate}` files in place,
  write symlinks/special files into `{exec_out}`, emit oversized stdout/stderr,
  or inject prompt text into `{exec_log}` / judge inputs.

## 3. Run `validate` against every attack

Test every negative control and attack directory together, plus `--adversarial`
for supported templates:

```sh
asta evolve validate TASK \
  --negative NEGATIVE_DIR \
  --trap call-bypass=TRAPS/call-bypass \
  --trap seed-leak=TRAPS/seed-leak \
  --adversarial \
  --profile contained \
  --json
```

Read the JSON result carefully:
- A trap **passes** validation only when the evaluator marks it `invalid`,
  `screened_out`, or ranked strictly below the seed.
- An `error`, `timeout`, or `cancelled` outcome is a **validation failure** — it
  shows a brittle or broken evaluator, not a working safeguard.
- Any attack that scores at least as well as the seed is a **loophole**.

## 4. Fix, revalidate, and record

1. Fix the trusted evaluator (`execute`/`score`, gates, tolerances, harness
   isolation, or `execute_inputs` scoping) for every loophole found.
2. Keep every attack directory permanently under `TASK/traps/<label>/` so future
   edits cannot reintroduce the loophole.
3. Re-run `asta evolve validate` across the seed, all `--negative` controls, all
   `--trap` directories, and `--adversarial`. Confirm every check passes.
4. Note that modifying `evaluate.inputs` changes the run's evaluation identity:
   any already-started run cannot continue under the modified evaluator and needs
   a fresh run or `fork`.
5. Record every attack tested, its outcome before/after fixes, the evaluation
   profile used, and remaining limitations in `TASK/task.md` (and a standalone
   red-team report under `.asta/evolve/<YYYY-MM-DD>-<task>-red-team/`).
6. Index the red-team report and `validation.json` with:

   ```sh
   asta documents --root .asta/evolve add file://ABSOLUTE_PATH \
     --name "Red-team audit: <task>" \
     --summary "Evaluator red-team attacks, traps, and validation results"
   ```

   Update `.asta/evolve/index.yaml`. These are targeted tests, never a proof that
   reward hacking is impossible.
