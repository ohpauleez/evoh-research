# C11 LM Program: `decode_diagnostic`

## Applicability
Decode one compiler error or test failure message into structured fields and the workspace line it names. Use it when a
single diagnostic must be understood exactly: the expected and actual values of a failed assertion (JUnit 4 and 5,
Truth, AssertJ, `assertThrows`), the exception type, or the missing symbol and location of a javac error. Initiation:
after copying one diagnostic from a build or test output, as printed or joined into one line (for many failures at
once use `triage_build_log` first; a message holding several failures is decoded for its first). Applicability guard:
Java diagnostics in a Maven layout (`src/main/java`, `src/test/java`). The fields and the workspace line are separate
claims: a diagnostic that names no workspace source line still returns its fields, with `pointer: null`.

## Input Schema
- `message` (string, required): one diagnostic as printed: a javac or Maven compiler error line with its `symbol:` and `location:` lines, or an exception or assertion message with its stack frames (on their own lines or in one line).
- `use_lm` (bool, optional): ask the sub-model to extract the fields as well (default true; one sub-call).
- Context sources: java_main+test
- Sufficient context: the message itself plus the workspace's main and test Java sources (`context["files"]`) and source index (`context["index"]`). The location is the compiler location (the printed path resolved to the longest workspace path it ends with), else the first frame whose class resolves by package path and file name to a workspace source.

## Bounded Output
A JSON object of at most 3,000 characters:
- `abstained` (bool), `summary` (string), `sub_calls` (int);
- `kind`: `compiler`, `assertion`, `exception` or `unknown`;
- `fields`: `exception`, `expected`, `actual`, `symbol` (each only when found), plus `message`, `symbol_kind` and
  `where` (the compiler's `location:` text) as context;
- `pointer` and `pointers`: the `path:line` evidence pointer of the diagnostic's workspace line, or `null` (and no
  pointers) when it names none; `pointer_resolved` (bool) says which, and `pointer_note` explains a null pointer;
- `lm_fields`: the sub-model's `exception`, `expected`, `actual` and `symbol` answers (`error` without an answer), with
  `lm_note` when no deterministic field exists to check them against; `lm_calls`: `{call, item}` of the sub-call.

## Correctness Check
- oracle: diagnostic_fields
The kernel re-parses the same message with its own parser (independent of this program's code), reading a message
with several Surefire results for its first failure only and stack frames anywhere in a line. The two claims are
checked separately. Fields: `kind` must equal the kernel's, and every stated field among `exception` (the type at a
line start, after `<<< FAILURE!` / `<<< ERROR!` or after `Caused by:`), `expected`, `actual` and `symbol` (and, for a
compiler diagnostic, `message`) must equal the kernel's exact extraction (`expected:<X> but was:<Y>`, `expected: <X>
but was: <Y>`, Truth's `expected: X` and `but was: Y` on one line or two, `expected to contain: X`,
`expected T to be thrown, but nothing was thrown`, `incompatible types: A cannot be converted to B` as actual A and
expected B, the name on a `symbol:` line). Pointer: `pointer` must be the workspace line the diagnostic names, and null
exactly when the kernel resolves none; every pointer must be a real workspace line the diagnostic names. Any mismatch
makes the whole result unverified; verified fields without a pointer are a verified answer. The sub-call is checked
against the same extraction, parsed by the kernel from the reply the broker returned, one row per
question: `diagnostic_exception` (the simple type name, or NONE), `diagnostic_expected_actual` (both values as
printed, or without one pair of enclosing quotes or angle brackets; NONE for both on a compiler diagnostic without
them) and `diagnostic_symbol` (compiler diagnostics). A question the kernel's extraction cannot answer (an exception
message that states expectations in prose, a message with no recognised format) is recorded without an expected answer
and excluded from accuracy. A check counts only when its item is `message` and its sub-call's input contains the first 200 characters
of the whitespace-stripped `message`; otherwise it is recorded unlinked and never counts.

## Abstention and Fallback
Abstains (`abstained: true` with a `reason`) when `message` is missing, or when neither a field nor a workspace source
line can be decoded from it. A diagnostic without a workspace line is not an abstention: its fields are returned and
checked, with `pointer: null`. Fallback (returned in `fallback`): read the message and the file and line it names
directly.

## Limits
- `max_sub_calls`: 1
- `max_fan_out`: 1
- `max_input_chars`: 8000
- `max_output_chars`: 3000
- `max_tokens_per_call`: 128
- `timeout_s`: 60

Locality: in the `bounded` mode the sub-call receives the first 1,500 characters of the message and 3 numbered source
lines on each side of the location; in the `unbounded` mode (a run setting) it receives all of that, then the whole
message (when longer) and the whole numbered source file, within the kernel's declared bound for that mode. The question
is the same.

## Sub-call Contract
You extract fields from one Java compiler or test diagnostic, shown with some of the source it points at. When the
message holds several failures, answer for the first.
EXCEPTION: the fully qualified exception type the message names for that failure (for example
java.lang.IllegalStateException); NONE when it names none or it is a compiler error.
EXPECTED and ACTUAL: for a failed assertion or comparison, the expected value and the actual value exactly as the
message prints them (for "incompatible types: A cannot be converted to B", ACTUAL is A and EXPECTED is B; for
"expected X to be thrown, but nothing was thrown", EXPECTED is X and ACTUAL is "nothing was thrown"); otherwise NONE.
SYMBOL: for a "cannot find symbol" error, the simple name of the missing symbol; otherwise NONE.
Reply with exactly four lines and nothing else:
EXCEPTION: <type or NONE>
EXPECTED: <value or NONE>
ACTUAL: <value or NONE>
SYMBOL: <name or NONE>

## Tests
The cases below are fixtures for the contract checks, not production defaults: each runs only when a workspace is
supplied for its task reference (here a recorded Gson workspace), and the messages name that fixture's sources.
The composition case joins formats executors pass: a trace flattened into one line, a Truth failure, and a compiler
error whose path is a placeholder (fields verified, `pointer: null`).
- known_local gson-dev: args={"message": "java.lang.AssertionError: expected:<true> but was:<false>\n\tat org.junit.Assert.fail(Assert.java:89)\n\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n"} expect={"min_entries": 0, "pointer_contains": "com/google/gson/JsonPrimitiveTest.java:50"}
- known_local gson-dev: args={"message": "java.lang.AssertionError: no frames here"} expect={"abstained": false, "min_entries": 0, "oracle_verified": true}
- known_local gson-dev: args={"message": "the build went wrong somewhere"} expect={"abstained": true}
- unseen_composition gson-dev-composite: args=[{"message": "[ERROR] /work/ws/gson/src/test/java/com/google/gson/JsonPrimitiveTest.java:[30,8] cannot find symbol\n  symbol:   class JsonReader\n  location: class com.google.gson.JsonPrimitiveTest\n"}, {"message": "com.google.gson.JsonSyntaxException: java.io.EOFException: End of input\n\tat com.google.gson.JsonStreamParser.next(JsonStreamParser.java:92)\n\tat com.google.gson.JsonStreamParserTest.testIncompleteInput(JsonStreamParserTest.java:94)\n"}] expect={"min_entries": 0, "pointer_contains": "com/google/gson/"}
- unseen_composition gson-dev-composite: args=[{"message": "JsonStreamParserTest.testMalformedInput <<< ERROR! java.lang.IllegalStateException: closed at com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110) at com.google.gson.JsonStreamParserTest.testMalformedInput(JsonStreamParserTest.java:100)"}, {"message": "VersionTest.testMajor <<< FAILURE! value of: parse(...) expected: 6 but was : 9\nVersionTest.testMinor <<< ERROR! java.lang.NullPointerException"}, {"message": "COMPILATION ERROR :\n<generated source>:[253,19] method does not override or implement a method from a supertype"}] expect={"min_entries": 0}
