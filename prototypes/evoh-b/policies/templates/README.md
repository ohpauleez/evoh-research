# Writing a C11 program (template and test harness)

`program/` is a complete, valid C11 program (D-6 contract) to copy and adapt. A program is a deterministic Python
root that the executor calls with `evoh_program(name, args)` (or a hook runs for it, see below); its bounded
`llm_query` sub-calls go to a small model, and the kernel checks its answer before the executor sees it.

## When to write or edit a program

- A sub-task recurs across the runs or tasks you see: the same lookup, triage or decoding done by hand again.
- The executor's trajectories show repeated manual work a program could do with verified pointers (grepping for
  callers, reading long build logs, decoding one diagnostic after another).
- A deterministic program needs a bounded semantic judgement (which frame is the fault site, which entry point needs
  the same change): add a sub-call with a fixed reply format, a slice of the input, and abstention when unsure.
- An existing program abstains or is rejected by its oracle too often (`context/telemetry/programs.md`): fix it.

Do not write a program for something one shell command answers, or whose claims no kernel oracle can check.

## How

1. `mkdir -p harness/programs/<name>` and copy `templates/program/PROGRAM.md` and `program.py` into it
   (`<name>`: lowercase letters, digits and `_`, starting with a letter). A program directory holds exactly these
   two files.
2. Edit both. `PROGRAM.md` needs every section: Applicability (its first sentence is the executor's listing line),
   Input Schema (with `Context sources:` and `Sufficient context:` lines), Bounded Output (with `path:line`
   pointers), Correctness Check (`oracle: <kernel oracle>`), Abstention and Fallback, Limits (all six keys, within the
   kernel bounds), Tests (`known_local` and `unseen_composition` lines), and a Sub-call Contract when the program
   calls `llm_query` (it is the sub-model's system prompt).
3. Test it: `run-program <name> --args '{"symbol": "..."}'` on the start state, or
   `apply-candidate <label> && run-program <name> --dir scratch/<label> --args '...'` on a rollout's workspace. In an
   authoring session the kernel runs it as the executor would (contract validation, the sandboxed worker, real
   sub-calls under this session's sub-call cap, the kernel oracle) and prints `executor_view`, exactly what the
   executor would receive, plus the oracle's reasons and the sub-call counts. Exit 0: accepted; 1: rejected or
   failed; 2: the contract is invalid (the harvest would reject the tree).
4. Optionally point a hook at it (below), or mention it in `guardrails.md` so the executor knows when to call it.

## Hooks: `harness/policies/c11_hooks.json`

A hook makes the harness run a program at a kernel-defined point of an executor run and show the executor what the
kernel re-verifies of its result (a bounded block after the conversation history; the program's own text never reaches
the executor, so a hook block shows only kernel-recomputed records, pointers and declarations and the candidate the
sub-model chose); every such call is recorded as hook-invoked
(`invoked_by: hook:<name>`). The policy is a tree component like any other: you may enable or disable a hook
(`"enabled": false`), change its `max_per_run`, point it at your own program, or delete the file (no hooks). Schema
`evoh.c11_hooks/v1`:

    {"schema": "evoh.c11_hooks/v1",
     "hooks": [{"name": "triage_on_test_failure", "program": "triage_build_log",
                "trigger": "test_command_failed", "max_per_run": 3},
               {"name": "entry_points_on_finish", "program": "locate_entry_points",
                "trigger": "finish_requested", "max_per_run": 1}],
     "max_injected_chars": 4000}

At most one hook per trigger. Triggers (the kernel derives the inputs; a program receives those it declares, must
declare at least one of the primary ones, and may require no other):

- `test_command_failed`: an executor test or build command failed; offers `log_path` (path) and `log_text`
  (string); `max_per_run` 1-4.
- `finish_requested`: the executor finished a turn, before the C10 decision; offers `class_name` and `method_name`
  (string) of a production method the change edited and `same_change` (bool); `max_per_run` 1-2. It runs only when
  the tree also delivers a C10 policy (`policies/c10_work.json`) and C10 is on, since only a C10 continuation can show
  its result; otherwise it is skipped (`no_c10_policy`).

`max_injected_chars` is 500-6000. Unknown keys, wrong types and out-of-bound values reject the whole file.

Programs are untrusted code: they run in a sandbox with no files, network or processes; only `re`, `json`, `math`,
`collections`, `itertools`, `functools`, `string`, `textwrap`, `difflib`, `bisect`, `heapq`, `statistics`, `operator`,
`copy`, `enum`, `fnmatch`, `dataclasses` and `typing` may be imported.
