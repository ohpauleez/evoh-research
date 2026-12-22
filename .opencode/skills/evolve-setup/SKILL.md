---
name: evolve-setup
description: Turn an optimization or discovery goal into a validated universal-evolve task. Use for "set up an evaluator", "evolve my algorithm", "optimize a prompt", or "find a better construction" when a script can score candidates automatically.
allowed-tools: Bash(asta evolve *) Bash(asta documents *) Read Write Edit Bash(python3 *) Bash(uv *) Skill(asta-tools:find-literature) Skill(asta-evolve:evolve-inspect)
---

# Set up an evolutionary task

Use this when a trusted script can judge candidates. Without an automatic scorer,
recommend an experiment or data-analysis workflow, not evolutionary search.

## Agree on the contract

1. Specify the objective, direction, candidate paths and callable interfaces,
   editable regions, development inputs, budgets and profiles. Candidate kinds are
   `file`, `files` and `prompt`; exporters support one file only.
2. Choose the final kind: `heldout` for hidden examples/regimes; `verify` for an
   independent re-check with nothing hidden. Keep `final.dir` outside the task,
   separate from seeds, context and development inputs. Never run a held-out final
   to develop or debug a scorer.
3. Use asta-tools:find-literature for published methods and a best-known reference
   value with its citation. Do not invent one. Put checked published code in extra
   seed directories (`candidate.seeds`), with matching interfaces/protected bytes;
   put public background in `context.files`.
4. Run `asta evolve init TASK --template TEMPLATE --json`, then read and adapt the
   generated `evolve.toml`, description and evaluator. Do not overwrite existing
   user code. Pick a workflow below.
5. Write a negative control that is demonstrably invalid or worse than the seed.
6. Read [evaluator-red-team](workflows/evaluator-red-team.md). Try to score well
   without solving the problem. Fix every loophole and keep the attacks as traps.
7. Run `asta evolve validate TASK --negative CONTROL --trap LABEL=TRAP --json`.
   Use repeated `--negative`/`--trap` for all controls. For supported templates,
   also use `--adversarial` under the chosen evaluation profile. Validation must
   pass; an infrastructure error or timeout is not evidence of a working control.
8. Record the choices, citation/reference, control and trap outcomes, timing,
   environment pins and trust limitations in `task.md` before starting a run.

## Evaluator rules

For multi-objective tasks, declare 2–4 objectives with directions, normalization
bounds and weights/priorities. The evaluator returns objectives, never score; the
engine computes the ranking combination. Check clipping and trade-offs, and use
the Pareto front for inspection. A judge component contributes gates/metrics,
never the whole score. Pin its model and rubric in evaluator inputs, report usage
even on failures, and use at least three repeats. OpenCode requires the compatible
Headless fork and a tested no-tools wrapper; do not equate read-only with none.

- Task authors and scorers are trusted. Candidate code is not trusted for scoring.
  Use split `execute`/`score` when candidate code runs. `score` never executes it.
- Evolve programs that generate/search for objects at many instance sizes, not
  merely a fixed answer. Report discoveries as `products`, per-case results as
  `instances`, and evaluator-computed behaviour hashes as `fingerprint`. For
  constructive tasks that report `fingerprint` and frequently regenerate the same
  behaviour, consider enabling `search.dedup = "behavior"` (opt-in) and using
  `--distinct-fingerprints` on `best`/`verify`/`finalize`.
- For single-file tasks targeting OpenCode `message` mode (120,000-byte argv
  limit), set `candidate.max_bytes = 65536` when candidates stay compact to avoid
  prompt-size warnings.
- Gate constraints with `valid`/`gates`, then optimize. Cheap exact screens first,
  estimates second, exact certification last (or a `verify` final).
- Report candidate crashes as `valid: false` with helpful feedback, using the end
  of `{exec_log}` only when execute cannot read secret material. A dying scorer
  is an infrastructure `error` and is retried, not candidate feedback.
- Timing tasks measure a reference in the same launch and score a ratio. Pin
  tools/libraries via an image digest or an input lockfile. The evaluation identity
  does not hash installed libraries or `pass_env` values.
- Cooperative evaluation has **no confidentiality or host isolation**; same-user
  code can read files and detached children may escape cleanup. Contained split
  evaluation mounts only declared inputs, with no network by default. Fail if
  containment is unavailable; never fall back silently.

## Workflows

- [Python function](workflows/python-function.md)
- [External language](workflows/external-language.md)
- [Prompt](workflows/prompt.md)
- [Model discovery](workflows/model-discovery.md)
- [Convert existing code](workflows/convert-existing-code.md)
- [Red-team an evaluator](workflows/evaluator-red-team.md)

This fork uses an unreleased local engine. If `asta evolve` cannot find it, install
the checkout with `uv tool install /absolute/path/to/universal-evolve`, or set
`ASTA_EVOLVE_SOURCE` to that checkout. Do not guess a hosted repository or tag.
