# C11 LM Program: `locate_entry_points`

## Applicability
Find every entry point related to a named Java class or method before changing it; pass `method_name` whenever you know
which method you will change. Use it when a bug report, failing test or refactor names a class (and possibly a method)
whose behaviour may also be reachable through overloads, delegating methods or siblings in the same class: the
partial-fix failure class, where one overload is fixed and its siblings stay broken. You receive the entry points and
their relations as the kernel checks them; the list covers the named type's own methods only, not code elsewhere that
may need a change. Initiation: before editing a public or protected API method, and again before finishing, to check
that every related entry point was handled.
Applicability guard: Java sources in a Maven layout (`src/main/java`, optionally under a module directory) only. In any
other workspace (no Java main sources indexed) the program abstains with that reason; use the fallback instead.

## Input Schema
- `class_name` (string, required): simple (`JsonWriter`) or fully qualified (`com.google.gson.stream.JsonWriter`) class name; it may carry the method as `JsonWriter#value` or `JsonWriter#value(long)`. A nested type is named by its nesting chain, `Outer$Inner`, `pkg.Outer$Inner` or `pkg.Outer.Inner` (found in `Outer.java`).
- `method_name` (string, optional): method name (`value`), optionally with parameter types (`value(long)`) to name one overload. Without a method, the named type's own public and protected methods
  (and the implicitly public methods of an interface) are listed. Only direct members of the named type count: a nested
  type is its own named type (`Outer$Inner`), and methods of anonymous classes belong to no named type. With a method,
  each other entry point gets one same-change sub-call (`same_change`, bool, default true; false skips them, and a
  relation-only request, `classify_with_lm` without `same_change`, keeps the relation question alone). The same-change
  target is the declaration of the method whose parameter types match, else the first in file order. Also accepted,
  outside the listed signature: `classify_with_lm` (bool, default false), a sub-model classifies each non-target
  candidate's relation (bounded by the limits below). The sub-calls are for measurement: their answers are recorded,
  never shown to the caller.
- Sufficient context: the class's own source file. The kernel passes every `src/main` Java source of the
  workspace in `context["files"]` (bounded by bytes, main sources first); the class is found by exact file name
  `<Class>.java`, never by substring. Callers in other classes are out of scope.

## Bounded Output
A JSON object of at most 4,000 characters (the program drops the lowest-priority entries first to stay within it; the
kernel drops entries from the end of a longer answer and marks it `truncated`):
- `abstained` (bool), `sub_calls` (int);
- `summary` (string), written after the last entry is dropped: `<shown> of <total> entry point(s) shown for
  <class>[.<method>] in <files> (<relations shown>).`, with `<total>` every related entry point of the named type;
- `omitted_entries` (int): the related entry points not shown (`<total> - <shown>`: those beyond the first 40 and those
  the output bound dropped);
- `entry_points`: at most 40 entries `{file, line, class_name, method, modifiers, params, relation, pointer}`, with
  `relation` one of `target`, `overload`, `delegate`, `sibling`, `public_entry`; an optional `lm_same_change` (the
  sub-model's same-change answer: `yes`, `no`, `unparsed` outside the contract, or `error` without an answer) and an
  optional `lm_relation` (one of the four relation words, `unparsed` or `error`), with `lm_call`, the index of the
  entry's sub-call in the program's call order;
- `same_change_target`: `{method, params, pointer}` of the declaration the same-change questions compare with;
  `same_change_omitted`: candidates beyond the sub-call cap (not asked); `same_change_note`: why no question was asked;
- `pointers`: one `path:line` evidence pointer per entry, on the line of the method name.

What the caller receives (the kernel's executor view) is written by the kernel, not taken from this output: per entry
the kernel verified, the declaration it parsed `{file, line, class_name, method, param_types, modifiers, relation,
pointer}` (erased parameter types, the kernel's relation), `pointers`, a summary `<shown> of <total> entry point(s)
shown for <class>[.<method>] in <files>.` and `omitted_entries` from the kernel's own counts, an abstention's `reason`
and `fallback` (at most 300 characters each), a failed run's error category, and the oracle's `pointers_valid` and
`relations_valid` claims. This output's other text (`summary`, the entries' own fields), the sub-model's answers
(`lm_same_change`, `lm_relation`, `lm_call`), the `same_change_*` fields, `sub_calls` and the oracle's `complete` and
`answer_verified` claims are kept in the private record for measurement and are never shown; a rejection reason about
a sub-call answer is shown as one fixed text.

## Correctness Check
- oracle: java_entry_point
The kernel re-parses each pointed-to file with its own Java declaration parser (independent of this program's
code). An entry is verified only if its file is `<Class>.java` for the requested class (or declares it; a one-type name
that no `<Class>.java` holds and several files declare, such as same-named nested types, matches none), the
pointer line falls on the signature of a declaration of the entry's method that is a direct member of the named type
(members of nested types and anonymous classes are refused), `target`/`overload` entries name the requested method,
a `public_entry` is public or protected (or an implicitly public interface method; private and package-private
methods are refused), and the claimed relation equals the relation the kernel recomputes. Any unverified entry makes
the whole result unverified. The counts an answer states are checked too: a summary beginning `<shown>[ of <total>]
entry point(s)` must give the number of entries listed and the kernel's own count of the named type's related entry
points, and `omitted_entries` their difference; otherwise the result is unverified. Completeness is a separate, private claim: the kernel compares the answer with its own
index of the named type's declarations and records `complete` (false when the output bound dropped entries); the
caller never sees it. An incomplete answer whose entries all verify is still returned. The kernel checks the whole
output, the fields the caller does not see included. A sub-model's `lm_relation` is compared
with the kernel relation and recorded as a sub-call accuracy check; the kernel reads the answer from
the reply the broker returned for the entry's `lm_call`, and the check counts only when that call's input names the
entry (`Candidate: <method>(` and `declared in <path>:<line>`). A `lm_relation` with no dispatched call behind it is
recorded unlinked and never counts. `error` (no answer) is not a check, `unparsed` counts as a failed one; a call
whose input does not ask the relation gives no relation check. Same change: `same_change_target` must be the kernel's
choice (the declaration of the method whose erased parameter types match, else the first in path and line order), and
each `lm_same_change` must be the answer the kernel parses from the reply the broker returned for the entry's
`lm_call`, a call whose input names the entry (an entry is never its own target); otherwise the result is unverified.
Whether a candidate truly needs the same change is not knowable at run time: each answered same-change call is
recorded without a verdict (`locate_same_change`), with the rule-only answer (`yes` for an overload, else `no`) kept
beside it; it is linked only when its input also names the target (`Target method (being changed): <Class>.<method>(` ... `declared in <target pointer>`).

## Abstention and Fallback
Abstains (`abstained: true`, empty `entry_points`, a `reason`) when `class_name` is missing, when no main source
file declares the class (`<Class>.java`, or the outer type's file for a nested type), when `method_name` is not
declared in that class, or when the class has no public or protected methods. Fallback (returned in `fallback`):
search the sources directly, e.g. `grep -rn 'name(' src/main`.

## Limits
- `max_sub_calls`: 4
- `max_fan_out`: 4
- `max_input_chars`: 12000
- `max_output_chars`: 4000
- `max_tokens_per_call`: 64
- `timeout_s`: 60

Locality: in the `bounded` mode a same-change sub-call receives the target's and the candidate's declarations (signature
and body, at most 1,500 characters each) and a relation-only sub-call the candidate's body; in the `unbounded` mode
(a run setting) each sub-call receives all of that, then the candidate's whole source file (and the target's, when it is
another file), within the kernel's declared bound for that mode. The questions are the same. At most
`max_sub_calls` candidates are asked, in entry order (overloads, then delegates, then siblings); the rest are
reported in `same_change_omitted`.

## Sub-call Contract
You classify how one Java method (the candidate) relates to a target method of the same class, shown with their code.
SAME_CHANGE (when asked): the target is about to be changed, to fix a bug or alter its behaviour. Answer YES when the
candidate needs the same change too (it repeats the target's logic or contract, so changing only the target would
leave it inconsistent or still broken), and NO when it does not (it calls the target and so inherits the change, or it
does something else). RELATION (when asked): OVERLOAD (same name, different parameters), DELEGATE (the candidate's
body calls the target), SIBLING (a related name with a similar contract, no call) or UNRELATED. When only the relation
is asked: Answer with exactly one word. Otherwise reply with one line per question asked, `SAME_CHANGE: YES` or
`SAME_CHANGE: NO`, then `RELATION: <word>` when asked, and nothing else. Base the answers only on the code shown.

## Tests
The cases below are fixtures for the contract checks, not production defaults: a `known_local` case runs only when a
workspace is supplied for its task reference (here a recorded Gson workspace), and its file
expectations (`gson/src/...`) are that fixture's paths. Other repositories bring their own fixtures. Cases with a method
ask same-change questions; the last two name the method as `Class#method` or select one overload by its parameter types.
- known_local gson-dev: args={"class_name": "JsonWriter", "method_name": "value"} expect={"file": "gson/src/main/java/com/google/gson/stream/JsonWriter.java", "relations": ["overload"], "min_entries": 7}
- known_local gson-dev: args={"class_name": "TypeAdapters"} expect={"file": "gson/src/main/java/com/google/gson/internal/bind/TypeAdapters.java", "relations": ["public_entry"], "min_entries": 3}
- known_local gson-dev: args={"class_name": "NoSuchClassAnywhere", "method_name": "value"} expect={"abstained": true}
- unseen_composition compositional-two-fault: args=[{"class_name": "JsonReader", "method_name": "nextString"}, {"class_name": "JsonWriter", "method_name": "name"}] expect={"file_suffix": ".java", "min_entries": 1}
- known_local gson-dev: args={"class_name": "JsonWriter#value(long)"} expect={"file": "gson/src/main/java/com/google/gson/stream/JsonWriter.java", "relations": ["overload"], "min_entries": 7, "same_change_target": "stream/JsonWriter.java:614", "min_sub_calls": 4}
- unseen_composition compositional-two-fault: args=[{"class_name": "JsonArray", "method_name": "add(JsonElement)"}, {"class_name": "com.google.gson.stream.JsonReader#nextString"}] expect={"file_suffix": ".java", "min_entries": 1, "min_sub_calls": 1}
