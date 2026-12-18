# C11 LM Program: `profile_hotspots`

## Applicability
Rank the project's methods in a CPU profile and point at their declarations and hottest lines in the production
sources. Use it for performance tasks that come with a profile: a Java Flight Recorder recording (`.jfr`), `jfr print`
output, collapsed stacks or a hot-method table. Initiation: before reading code for a slowdown, and again after a fix
with a new recording. Applicability guard: Java sources in a Maven layout (`src/main/java`); methods of the JDK and of
libraries are listed only as top frames, never as hotspots. A profile with no sampled project method makes the program
abstain.

## Input Schema
- `profile_path` (path, optional): a profile file in the workspace (a `.jfr` recording, which the kernel converts to execution-sample stacks, or a text profile), or the saved full output OpenCode reported for a truncated command of this session. Used instead of `profile_text` when both are given.
- `profile_text` (string, optional): a text profile, at most the `max_input_chars` limit: `jfr print --events jdk.ExecutionSample` output, collapsed stacks (`root;...;leaf <count>`), or hot-method rows (`<count> <frame>(...)` or `<frame>(...) <count> <percent>%`).
- `top` (int, optional): how many project methods to report (default 5, at most 10).
- `use_lm` (bool, optional): ask the sub-model to map each hot frame to its declaration (default true; at most `max_sub_calls` methods).
- Context sources: java_main
- Sufficient context: the profile plus the workspace's production Java sources (`context["files"]`) and source index (`context["index"]`). A frame's class resolves by package path to `src/main/java/<package>/<Outer>.java`; its declaration is the single direct member of its named type with the same name and (when the profile gives them) the same erased parameter types.

## Bounded Output
A JSON object of at most 5,000 characters (the program drops `top_frames`, then the last hotspots, beyond that):
- `abstained` (bool), `summary` (string), `sub_calls` (int), `format`, `total_samples`;
- `hotspots`: the most sampled project methods, `{method, samples, share, file, declaration, hot_line}`, where
  `samples` counts the samples whose topmost project frame is the method (project self time: its own code and the
  library code it calls, so callers up the stack are not counted), `declaration` is the `path:line`
  pointer of its declaration (null when it is a constructor, lambda, anonymous class or an ambiguous overload) and
  `hot_line` the pointer of its most sampled line inside that declaration (null when unknown). With sub-calls,
  `lm_declaration` holds the sub-model's answer (a line number, `NONE`, `unparsed`, or `error` without an answer);
- `top_frames`: up to 5 most sampled top frames (self time, any code), for orientation only;
- `pointers`: every `declaration` and `hot_line` pointer; `lm_calls`: `{call, item}` for each sub-call.

## Correctness Check
- oracle: profile_hotspot
The kernel re-parses the same profile with its own parser (independent of this program's code) and re-resolves each
hot method with its own Java declaration parser. Each listed hotspot must be a project method of the profile with the
kernel's project-self-time sample count; its `declaration` and `hot_line` pointers must equal the kernel's (null when the
kernel has none). Every pointer must be one of those verified locations. Any unverified hotspot or pointer makes the
whole result unverified; `complete` (reported) says whether the hotspots are exactly the most sampled project methods.
Each sub-call is checked as `hotspot_declaration` against the kernel's declaration line (LID condition b), parsed by
the kernel from the reply the broker returned. A check counts only when its sub-call's input contains the line
`Hot frame: <method>` for the hotspot it is declared for; otherwise it is recorded unlinked and never counts.

## Abstention and Fallback
Abstains (`abstained: true` with a `reason`) when neither `profile_path` nor `profile_text` is given, when the profile
cannot be loaded or has no recognizable samples, when no sampled method belongs to the production sources, or when no
hot method resolves to a single declaration. Fallback (returned in `fallback`): read the profile with the JDK `jfr`
tool and the hot methods' sources directly.

## Limits
- `max_sub_calls`: 5
- `max_fan_out`: 5
- `max_input_chars`: 12000
- `max_output_chars`: 5000
- `max_tokens_per_call`: 32
- `timeout_s`: 60

Locality: in the `bounded` mode each sub-call receives the hot frame, its most sampled line, and the numbered
signatures of the same-named methods of its class (at most 8); in the `unbounded` mode (the LID-5 ablation, a run
setting) it receives the hot frame, its most sampled line and the whole numbered source file, within the kernel's
declared ablation bound. The question is the same.

## Sub-call Contract
You map one hot frame from a Java CPU profile to its method declaration in the source shown. The frame is written as
package.Class.method(parameter types); the most sampled line, when known, lies inside that method's body. Find the
declaration of that method (same name and parameter types) and give the number of the line that holds its name.
Reply with exactly one line and nothing else:
LINE: <line number, or NONE if the declaration is not shown>

## Tests
The cases below are fixtures for the contract checks, not production defaults: each runs only when a workspace is
supplied for its task reference (here a recorded Gson DEV workspace), and the profiles name that fixture's sources.
- known_local gson-dev: args={"profile_text": "120\tjava.util.ArrayList.add(Object) line: 496 <- com.google.gson.JsonArray.add(JsonElement) line: 129 <- com.google.gson.internal.bind.JsonElementTypeAdapter.read(JsonReader) line: 111\n30\tjava.util.Arrays.copyOf(Object[], int) line: 3482 <- com.google.gson.JsonArray.add(JsonElement) line: 129\n5\tcom.google.gson.stream.JsonReader.peek() line: 420\n"} expect={"entries_key": "hotspots", "min_entries": 1, "pointer_contains": "com/google/gson/JsonArray.java:"}
- known_local gson-dev: args={"profile_text": "50\tjava.util.HashMap.get(Object) line: 556\n"} expect={"abstained": true}
- unseen_composition gson-dev-composite: args=[{"profile_text": "com/google/gson/JsonArray.add;java/util/ArrayList.add 40\ncom/google/gson/stream/JsonWriter.close 7\n"}, {"profile_text": "     35  com.google.gson.JsonArray.add(JsonElement)\n      9  com.google.gson.stream.JsonReader.peek()\n"}] expect={"entries_key": "hotspots", "min_entries": 1, "pointer_contains": "com/google/gson/"}
