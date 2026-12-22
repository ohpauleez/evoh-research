# C11 LM Program: `locate_identifier` (template)

## Applicability
Find the lines of the workspace's Java sources that name one identifier and, given a one-line question, ask the
sub-model which of those lines answer it. Use it when a run needs every use or declaration of a field, method or
type before editing, and the question needs reading rather than matching (for example "which of these calls can pass
null?"). Initiation: after the task names an identifier, or after a failure names a method whose callers matter.
Applicability guard: Java sources (`context["files"]`); an identifier that no line names makes the program abstain.

## Input Schema
- `symbol` (string, required): one Java identifier (letters, digits, `_`, `$`), matched as a whole word.
- `question` (string, optional): one line asked about the matched lines (at most 500 characters are sent).
- `use_lm` (bool, optional): ask the sub-model when a `question` is given (default true; one sub-call).
- Context sources: java_main
- Sufficient context: the workspace's main Java sources (`context["files"]`); the first 8 matching lines in path order are the evidence, and a match beyond them is reported as `truncated`.

## Bounded Output
A JSON object of at most 4,000 characters:
- `abstained` (bool), `summary` (string), `symbol`, `truncated` (bool), `sub_calls` (int);
- `matches`: at most 8 `{pointer, line}` entries, `pointer` being the `path:line` evidence pointer of the line;
- `pointers`: the `path:line` evidence pointers of every match;
- `lm_relevant`: the pointers the sub-model said answer the question (an unverified suggestion, restricted to the
  listed matches; `error` without an answer); `lm_calls`: `{call, item}` of the sub-call.

## Correctness Check
- oracle: file_line
The kernel checks every pointer independently of this program's code: each must be a real line of a workspace file.
This establishes pointer existence, not that the line answers the question; the sub-model's `lm_relevant` answer is
not checked by this oracle and is returned as a suggestion. Choose a stronger kernel oracle when your program's
claims allow one (`java_entry_point`, `build_log_triage`, `diagnostic_fields`, `profile_hotspot`).

## Abstention and Fallback
Abstains (`abstained: true` with a `reason`) when `symbol` is missing or not an identifier, or when no line names it.
Fallback (returned in `fallback`): search the workspace for the identifier and read the lines it names.

## Limits
- `max_sub_calls`: 1
- `max_fan_out`: 1
- `max_input_chars`: 6000
- `max_output_chars`: 4000
- `max_tokens_per_call`: 128
- `timeout_s`: 30

Locality: in the `bounded` mode the sub-call receives each match with one source line on each side; in the
`unbounded` mode (a run setting for the locality ablation) it receives the whole files around the matches, within
the kernel's declared ablation bound. The question is the same.

## Sub-call Contract
You read numbered candidate lines of Java code that name one identifier, each with a little surrounding source, and
answer one question about them. A candidate answers the question only if its own lines show it.
Reply with exactly one line and nothing else:
RELEVANT: <the numbers of the candidates that answer the question, comma-separated, or NONE>

## Tests
The cases below are fixtures for the contract checks, not production defaults: each runs only when a workspace is
supplied for its task reference. Replace them with cases from the task you write the program on.
- known_local this-task: args={"symbol": "toString"} expect={"entries_key": "matches", "min_entries": 1, "pointer_contains": ".java:"}
- known_local this-task: args={"symbol": "not an identifier"} expect={"abstained": true}
- unseen_composition this-task-composite: args=[{"symbol": "equals"}, {"symbol": "hashCode", "question": "which lines override it?"}] expect={"entries_key": "matches", "min_entries": 1}
