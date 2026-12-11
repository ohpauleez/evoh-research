# C11 LM Program: `locate_entry_points`

## Applicability
Find every entry point related to a named Java class or method (overloads, delegates, name siblings) before
changing it. Use it when a bug report, failing test or refactor names a class (and possibly a method) whose
behaviour may also be reachable through overloads, delegating methods or siblings in the same class: the
partial-fix failure class, where one overload is fixed and its siblings stay broken. Initiation: before editing a
public or protected API method, and again before finishing, to check that every related entry point was handled.

## Input Schema
- `class_name` (string, required): simple (`JsonWriter`) or fully qualified (`com.google.gson.stream.JsonWriter`) class name.
- `method_name` (string, optional): method name (`value`). Without it, the class's public and protected methods are listed.
- `classify_with_lm` (bool, optional): when true, a sub-model classifies each non-target candidate (bounded by the limits below).
- Sufficient context: the class's own source file. The kernel passes every `src/main` Java source of the
  workspace in `context["files"]` (bounded by bytes, main sources first); the class is found by exact file name
  `<Class>.java`, never by substring. Callers in other classes are out of scope.

## Bounded Output
A JSON object of at most 4,000 characters (the kernel drops entries from the end beyond that and marks it `truncated`):
- `abstained` (bool), `summary` (string), `sub_calls` (int);
- `entry_points`: at most 40 entries `{file, line, class_name, method, modifiers, params, relation, pointer}`, with
  `relation` one of `target`, `overload`, `delegate`, `sibling`, `public_entry`, and an optional `lm_relation` (the sub-model's answer:
  one of the four words, `unparsed` when it answered outside the contract, or `error` when the sub-call returned no answer,
  e.g. refused by the run's sub-call budget);
- `pointers`: one `path:line` evidence pointer per entry, on the line of the method name.

## Correctness Check
- oracle: java_entry_point
The kernel re-parses each pointed-to file with its own Java declaration parser (independent of this program's
code). An entry is verified only if its file is `<Class>.java` for the requested class (or declares it), the
pointer line falls on the signature of a declaration of the entry's method, `target`/`overload` entries name the
requested method, and the claimed relation equals the relation the kernel recomputes. Any unverified entry makes
the whole result unverified. A sub-model's `lm_relation` is compared with the kernel relation and recorded as a
sub-call oracle check (LID condition b); `error` (no answer) is not a check, `unparsed` counts as a failed one.

## Abstention and Fallback
Abstains (`abstained: true`, empty `entry_points`, a `reason`) when `class_name` is missing, when no main source
file `<Class>.java` is indexed, when `method_name` is not declared in that class, or when the class has no public or
protected methods. Fallback (returned in `fallback`): search the sources directly, e.g. `grep -rn 'name(' src/main`.

## Limits
- `max_sub_calls`: 4
- `max_fan_out`: 4
- `max_input_chars`: 12000
- `max_output_chars`: 4000
- `max_tokens_per_call`: 64
- `timeout_s`: 60

## Sub-call Contract
You classify how one Java method relates to a target method in the same class. You see the target's name and the
candidate's signature and body. Answer with exactly one word: OVERLOAD (same name, different parameters),
DELEGATE (the candidate's body calls the target), SIBLING (a related name with a similar contract, no call) or
UNRELATED. Base the answer only on the code shown; do not explain.

## Tests
- known_local gson-56283e3343: args={"class_name": "JsonWriter", "method_name": "value"} expect={"file": "gson/src/main/java/com/google/gson/stream/JsonWriter.java", "relations": ["overload"], "min_entries": 7}
- known_local gson-56283e3343: args={"class_name": "TypeAdapters"} expect={"file": "gson/src/main/java/com/google/gson/internal/bind/TypeAdapters.java", "relations": ["public_entry"], "min_entries": 3}
- known_local gson-56283e3343: args={"class_name": "NoSuchClassAnywhere", "method_name": "value"} expect={"abstained": true}
- unseen_composition compositional-two-fault: args=[{"class_name": "JsonReader", "method_name": "nextString"}, {"class_name": "JsonWriter", "method_name": "name"}] expect={"file_suffix": ".java", "min_entries": 1}
