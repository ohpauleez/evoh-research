# C11 LM Program: `triage_build_log`

## Applicability
Triage a failed Maven, Surefire or javac run into failure records with verified source pointers. Use it right after a
build or test command fails, before reading code: it lists each compiler error with its `file:line`, and each failing
test with its exception, the first stack frame in production code (the usual fault site) and the failing line of the
test. Initiation: after a failing `mvn ... test` or `test-compile` whose output is long or truncated, and again after a
fix attempt that still fails. Applicability guard: Java sources in a Maven layout (`src/main/java`, `src/test/java`);
other build tools are understood only where they print javac errors or Surefire result lines. A log without a failure
record makes the program abstain.

## Input Schema
- `log_path` (path, optional): a log file in the workspace (for example the output of `mvn -o -pl <module> test > target/build.log 2>&1`, or a Surefire report `<module>/target/surefire-reports/<TestClass>.txt`), or the saved full output OpenCode reported for a truncated command of this session. Used instead of `log_text` when both are given.
- `log_text` (string, optional): the log text itself, at most the `max_input_chars` limit.
- `use_lm` (bool, optional): ask the sub-model to classify each failure record (default true; at most `max_sub_calls` records).
- Context sources: java_main
- Sufficient context: the log itself plus the kernel's index of the workspace's Java sources (`context["index"]`: every main and test source path with its line count). Frames resolve by package path and file name under `src/main/java` (production) or `src/test/java` (tests), never by substring; the first match in path order wins.

## Bounded Output
A JSON object of at most 6,000 characters (the program drops the last records first beyond that and reports
`omitted_failures`):
- `abstained` (bool), `summary` (string), `sub_calls` (int), `omitted_failures` (int, when records were left out);
- `failures`: at most 12 records in log order. A test record is `{key, kind: "test", test, category, exception, message,
  fault_frame, test_frame}`, where `fault_frame` / `test_frame` are `{frame: "Class.method", pointer}` or null; a
  compiler record is `{key, kind: "compile", category, message, details?, location}`. `category` is one of
  `COMPILE_ERROR`, `ASSERTION_FAILURE`, `EXCEPTION`, `TIMEOUT`, `OTHER`. With sub-calls, `lm_category` and (test
  records) `lm_fault_frame` hold the sub-model's answers (`unparsed` outside the contract, `error` without an answer);
- `pointers`: the `path:line` evidence pointers of every record (compiler locations, fault frames, test frames);
- `lm_calls`: `{call, item}` for each sub-call (its index in the program's call order and the record key).

## Correctness Check
- oracle: build_log_triage
The kernel re-parses the same log with its own parser (independent of this program's code) and the workspace's own
source index. Every listed record must be a record of the log; its `category` must equal the rule-based category
(compiler record: `COMPILE_ERROR`; exception type `AssertionError`, `AssertionFailedError`, `ComparisonFailure`,
`AssertionErrorWithFacts`, `MultipleFailuresError` or `ArrayComparisonFailure`: `ASSERTION_FAILURE`;
`TestTimedOutException` or `TimeoutException`: `TIMEOUT`; any other exception: `EXCEPTION`; none shown: `OTHER`);
its `fault_frame`, `test_frame` and `location` pointers must be exactly the kernel's (the first frame in production
code, the first frame in test code, the compiler location; null when there is none). Every pointer must be a real
workspace line that the log names. Any unverified record or pointer makes the whole result unverified; `complete`
(reported) says whether every record of the log is listed. Each sub-call is checked against the rule-based labels
(LID condition b): `build_failure_category` and, for test records, `build_fault_frame` (`Class.method` or `NONE`),
parsed by the kernel from the reply the broker returned. A check counts only when its sub-call's input names the
record as `the failure <id>.`, with `<id>` = `<class>#<method>` (test record) or `<path as printed>:[<line>,<col>]`
(compiler record); otherwise it is recorded unlinked and never counts.

## Abstention and Fallback
Abstains (`abstained: true` with a `reason`) when neither `log_path` nor `log_text` is given, when `log_path` cannot be
loaded, when the log has no javac error or Surefire result line, or when no record names a workspace source line (the
records are still listed and checked). Fallback (returned in `fallback`): read the log around its `[ERROR]` lines and
the files they name.

## Limits
- `max_sub_calls`: 6
- `max_fan_out`: 3
- `max_input_chars`: 16000
- `max_output_chars`: 6000
- `max_tokens_per_call`: 64
- `timeout_s`: 60

Locality: in the `bounded` mode each sub-call receives the record's own log lines (at most 24 lines and 3,000
characters); in the `unbounded` mode (the LID-5 ablation, a run setting) it receives the whole log, within the kernel's
declared ablation bound (the largest window around the record when the log is longer). The question is the same.

## Sub-call Contract
You triage one failure from a Java build or test log. Answer two questions about the failure named at the end.
CATEGORY: COMPILE_ERROR (the compiler rejected a source file), ASSERTION_FAILURE (a test assertion failed:
AssertionError, AssertionFailedError, ComparisonFailure or one of their subclasses), TIMEOUT (TestTimedOutException or
TimeoutException), EXCEPTION (any other exception thrown during the test), or OTHER (no exception type is shown).
FRAME: the first stack frame of that failure, reading from the top (the exception's own frames first, then each
"Caused by" section), that belongs to the project's own production code: not a test class, not the JDK, not JUnit or
another library. Write it as Class.method with the simple class name, or NONE when there is no such frame or the
failure is a compile error.
Reply with exactly two lines and nothing else:
CATEGORY: <label>
FRAME: <Class.method or NONE>

## Tests
The cases below are fixtures for the contract checks, not production defaults: each runs only when a workspace is
supplied for its task reference (here a recorded Gson DEV workspace), and the logs name that fixture's sources.
- known_local gson-dev: args={"log_text": "[ERROR] com.google.gson.JsonStreamParserTest.testMalformedInput -- Time elapsed: 0.004 s <<< ERROR!\ncom.google.gson.JsonIOException: java.io.IOException: stream closed\n\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)\n\tat com.google.gson.JsonStreamParserTest.testMalformedInput(JsonStreamParserTest.java:100)\n\tat java.base/java.lang.reflect.Method.invoke(Method.java:580)\n"} expect={"entries_key": "failures", "min_entries": 1, "pointer_contains": "com/google/gson/JsonStreamParser.java:110"}
- known_local gson-dev: args={"log_text": "[INFO] BUILD SUCCESS\n"} expect={"abstained": true}
- unseen_composition gson-dev-composite: args=[{"log_text": "[ERROR] COMPILATION ERROR : \n[ERROR] /work/ws/gson/src/test/java/com/google/gson/JsonPrimitiveTest.java:[30,8] cannot find symbol\n  symbol:   class JsonReader\n  location: class com.google.gson.JsonPrimitiveTest\n"}, {"log_text": "[ERROR] com.google.gson.JsonPrimitiveTest.testBoolean -- Time elapsed: 0.001 s <<< FAILURE!\njava.lang.AssertionError: expected:<true> but was:<false>\n\tat org.junit.Assert.fail(Assert.java:89)\n\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n"}] expect={"entries_key": "failures", "min_entries": 1, "pointer_contains": "JsonPrimitiveTest.java:"}
