# C11 LM Program: `triage_build_log`

## Applicability
Triage a failed Maven, Surefire or javac run into failure records with verified source pointers, and group the failing
tests into defects by fault site. Use it right after a build or test command fails, before reading code: it lists each
compiler error with its `file:line`, and each failing test with its exception, its fault-site candidates (its
production stack frames, then the production methods its failing statements and its test method call, then the methods
those call) and the failing line of the test; a sub-model then names the most likely fault site of each failing test
among its candidates, and tests with the same fault site form one defect (several failures, one fix). Initiation:
after a failing `mvn ... test` or `test-compile` whose output is long, truncated or holds several failures, and again
after a fix attempt that still fails. Applicability guard: Java sources in a Maven layout (`src/main/java`,
`src/test/java`); other build tools are understood only where they print javac errors or Surefire result lines. A log
without a failure record makes the program abstain. A failing test without candidates (no production frame, and no
failing test code that calls production code) is its own defect, with fault site `NONE`.

## Input Schema
- `log_path` (path, optional): a log file in the workspace (for example the output of `mvn -o -pl <module> test > target/build.log 2>&1`, or a Surefire report `<module>/target/surefire-reports/<TestClass>.txt`), or the saved full output OpenCode reported for a truncated command of this session. Used instead of `log_text` when both are given.
- `log_text` (string, optional): the log text itself, at most the `max_input_chars` limit.
- `use_lm` (bool, optional): ask the sub-model for each failing test's fault site (default true; at most `max_sub_calls` tests).
- Context sources: java_main+failing_tests
- Sufficient context: the log itself, the kernel's index of the workspace's Java sources (`context["index"]`: every main and test source path with its line count), the production sources (`context["files"]`: declarations, call targets and code of the candidates) and the kernel's `failing_tests` context (`context["failing_tests"]`, per failing test record of the log: its test file, the source at each of its test-source frames (at most 4 statements of at most 4 lines and 400 characters), its test method (at most 3,000 characters), the type names its test file uses, and in the `unbounded` mode the whole test file). The kernel reads only the test methods the log's frames and test names resolve to, from the run workspace's `src/test/java` roots (never a path the program or the log chooses; symlinks and missing files are skipped). Frames resolve by package path and file name under `src/main/java` (production) or `src/test/java` (tests), never by substring; the first match in path order wins.

## Bounded Output
A JSON object of at most 20,000 characters. Beyond that the program lists fewer candidates per record (the first 4,
then 2, then 1, with `candidates_omitted` counting the rest), then leaves out `listed_frames` and shortens messages, and
only then drops records (the last in the selection order):
- `abstained` (bool), `summary` (string), `sub_calls` (int);
- counts: `records_total` (failure records in the log), `records_asked` (records with a sub-call),
  `omitted_failures` (records not listed, when any), `test_classes_total` (test classes with a failure) and
  `test_classes_asked` (test classes with a sub-call);
- `failures`: at most 12 records, listed in log order and selected round robin across test classes (a compiler error
  counts by its file): each class's first failure, then each class's second, and so on, so a test class whose failures
  come late in a long log is listed before another class gets its next record. A test record is `{key, kind: "test", test, category, exception, message,
  listed_frames, candidates, rule_fault_site, rule_fault_site_frame, test_frame, lm_fault_site?, lm_category?}`:
  `listed_frames` are the `Class.method` of its production frames (unique, top of the stack first, at most 8);
  `candidates` its fault-site candidates in rank order, `{site, pointer, via}` with `via` one of `frame` (a production
  stack frame; pointer = the frame line), `line_call` (a production method called in a failing test statement),
  `body_call` (called in the failing test method) or `hop` (called by one of those), the last three with the pointer
  of the method's declaration line; unique by method, at most 8. `rule_fault_site` is the rule-only fault site, the
  first candidate `{frame, pointer, via}` (else `{frame: "NONE", pointer: null}`); `rule_fault_site_frame` the
  first-frame rule used before (`{frame, pointer}` or `NONE`); `test_frame` `{frame, pointer}` or null; with a sub-call,
  `lm_fault_site` is the sub-model's answer: `{frame, pointer, via, lm_call}` with a listed candidate's site (and its
  pointer and via) or `NONE` (pointer null), or `{frame: null, abstained: true, reason, lm_call}` when the answer names
  no listed candidate or there was none. A compiler record is `{key, kind: "compile", category, message, details?,
  location}`. `category` is one of `COMPILE_ERROR`, `ASSERTION_FAILURE`, `EXCEPTION`, `TIMEOUT`, `OTHER`;
  `lm_category` is the sub-model's category (`unparsed` outside the contract, `error` without an answer);
- `defects`: the failing tests grouped by `lm_fault_site`, in record order: `{id: "D1", records: [keys], fault_site:
  {frame, pointer}}`, where records whose sites name the same method form one defect (its site is the first record's)
  and a record without one (`NONE`, abstained, not asked) is a defect of its own with `{frame: "NONE", pointer: null}`;
  `rule_defects`: the same grouping by `rule_fault_site`;
- `pointers`: the `path:line` evidence pointers of every record (compiler locations, fault sites, test frames);
- `lm_calls`: `{call, item}` for each sub-call (its index in the program's call order and the record key).

## Correctness Check
- oracle: build_log_triage
The kernel re-parses the same log with its own parser (independent of this program's code), the workspace's own source
index, its own declaration parser and its own `failing_tests` context. Every listed record must be a record of the log;
its `category` must equal the rule-based category (compiler record: `COMPILE_ERROR`; exception type `AssertionError`,
`AssertionFailedError`, `ComparisonFailure`, `AssertionErrorWithFacts`, `MultipleFailuresError` or
`ArrayComparisonFailure`: `ASSERTION_FAILURE`; `TestTimedOutException` or `TimeoutException`: `TIMEOUT`; any other
exception: `EXCEPTION`; none shown: `OTHER`); its `test_frame` and `location` pointers must be exactly the kernel's
(null when there is none); its `listed_frames`, `candidates`, `rule_fault_site` and `rule_fault_site_frame` must be
the kernel's (the kernel recomputes the candidate list: frames, then called methods resolved by name against the
production declarations whose class the test file names, then one hop filtered by the calling method's file; shortened
`candidates` must be its first ones, with `candidates_omitted` counting the rest); its
`lm_fault_site` must be a listed candidate with that candidate's pointer and via, `NONE` or an abstention, and exactly
what the kernel parses from the reply the broker returned for its `lm_call`, a call whose input names that failure (an
answer naming an unlisted candidate, an unparsed answer or no answer is an abstention for that record). The listed
records must be the first ones in the selection order (round robin across test classes), the sub-calls the first
listed failing tests with candidates in that order, and the counts the kernel's. `defects` and
`rule_defects` must be the kernel's grouping of the per-record fault sites. Every pointer must be a real workspace line
that the log names or a listed candidate's declaration line. Any unverified record or pointer makes the whole result
unverified (a reason about a sub-model's answer never repeats the answer); `complete` (reported) says whether every
record of the log is listed. Sub-calls (item = the record key):
the category answer is checked against the rule-based category (`build_failure_category`); the fault site is not
knowable at run time, so each answer is recorded without a verdict (`triage_fault_site`), with the rule-only answers
(the first candidate, and the first frame) and the listed candidates beside it. A check counts (or is linked) only when
its sub-call's input names the record as `the failure <id>.`, with `<id>` = `<class>#<method>`; otherwise it is
recorded unlinked and never counts.

## Abstention and Fallback
Abstains (`abstained: true` with a `reason`) when neither `log_path` nor `log_text` is given, when `log_path` cannot be
loaded, when the log has no javac error or Surefire result line, or when no record names a workspace source line (the
records are still listed and checked). Fallback (returned in `fallback`): read the log around its `[ERROR]` lines and
the files they name.

## Limits
- `max_sub_calls`: 12
- `max_fan_out`: 6
- `max_input_chars`: 16000
- `max_output_chars`: 20000
- `max_tokens_per_call`: 64
- `timeout_s`: 60

Locality: in the `bounded` mode each sub-call receives that failure only: its test, exception and the first 300
characters of its message, its failing test statements, its test method (at most 2,000 characters), and each
candidate's code (its declaration; for a frame, the frame line and the declaration around it; at most 600 characters
each and 4,800 in all); in the `unbounded` mode (a run setting) it receives all of that, then the whole log (the largest
window around the record when the rest of the log does not fit the kernel's declared bound for that mode), the whole
test file and the whole source files of the candidates, within that bound. The question (the numbered candidates and
the failure named) is the same. Only listed failing tests with at least one candidate are asked, at most
`max_sub_calls`, in the selection order (round robin across test classes).

## Sub-call Contract
You triage one failing test from a Java build or test log. You see its exception and message, the test code that
failed (or the whole log and files), and a numbered list of candidate fault sites: methods of the project's own
production code, from its stack trace (`frame`), called by the failing test statements (`line_call`) or by the failing
test method (`body_call`), or called by those (`hop`). Answer two questions about the failure named at the end.
CATEGORY: COMPILE_ERROR (the compiler rejected a source file), ASSERTION_FAILURE (a test assertion failed:
AssertionError, AssertionFailedError, ComparisonFailure or one of their subclasses), TIMEOUT (TestTimedOutException or
TimeoutException), EXCEPTION (any other exception thrown during the test), or OTHER (no exception type is shown).
FAULT_SITE: the listed candidate whose method is most likely wrong, the one a fix for this failure would change. This is
not always the first candidate: a method can throw or report an error that another method caused. Write the candidate
as listed (Class.method) or its number, or NONE when the fault more likely lies outside every listed candidate.
Reply with exactly two lines and nothing else:
CATEGORY: <label>
FAULT_SITE: <Class.method, its number, or NONE>

## Tests
The cases below are fixtures for the contract checks, not production defaults: each runs only when a workspace is
supplied for its task reference (here a recorded Gson workspace), and the logs name that fixture's sources. The
composition case is a log with two defects: two failing tests whose exceptions pass through `JsonStreamParser.hasNext`
and one that fails in `JsonArray.add`; with a sub-model that names those fault sites, the program reports two defects
with distinct fault sites. The assertion failure of `testBoolean` has no production frame: its candidates come from its
failing statement and test method.
- known_local gson-dev: args={"log_text": "[ERROR] com.google.gson.JsonStreamParserTest.testMalformedInput -- Time elapsed: 0.004 s <<< ERROR!\ncom.google.gson.JsonIOException: java.io.IOException: stream closed\n\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)\n\tat com.google.gson.JsonStreamParserTest.testMalformedInput(JsonStreamParserTest.java:100)\n\tat java.base/java.lang.reflect.Method.invoke(Method.java:580)\n"} expect={"entries_key": "failures", "min_entries": 1, "pointer_contains": "com/google/gson/JsonStreamParser.java:110", "min_sub_calls": 1, "defects": 1}
- known_local gson-dev: args={"log_text": "[INFO] BUILD SUCCESS\n"} expect={"abstained": true}
- known_local gson-dev: args={"log_text": "[ERROR] com.google.gson.JsonPrimitiveTest.testBoolean -- Time elapsed: 0.001 s <<< FAILURE!\njava.lang.AssertionError: expected:<true> but was:<false>\n\tat org.junit.Assert.fail(Assert.java:89)\n\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n"} expect={"entries_key": "failures", "min_entries": 1, "pointer_contains": "com/google/gson/JsonPrimitive.java:114", "min_sub_calls": 1, "defects": 1}
- unseen_composition gson-dev-composite: args=[{"log_text": "[ERROR] COMPILATION ERROR : \n[ERROR] /work/ws/gson/src/test/java/com/google/gson/JsonPrimitiveTest.java:[30,8] cannot find symbol\n  symbol:   class JsonReader\n  location: class com.google.gson.JsonPrimitiveTest\n"}, {"log_text": "[ERROR] com.google.gson.JsonPrimitiveTest.testBoolean -- Time elapsed: 0.001 s <<< FAILURE!\njava.lang.AssertionError: expected:<true> but was:<false>\n\tat org.junit.Assert.fail(Assert.java:89)\n\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n"}] expect={"entries_key": "failures", "min_entries": 1, "pointer_contains": "JsonPrimitiveTest.java:"}
- unseen_composition gson-dev-composite: args={"log_text": "[ERROR] Tests run: 3, Failures: 0, Errors: 3, Skipped: 0\n[ERROR] com.google.gson.JsonStreamParserTest.testMalformedInput -- Time elapsed: 0.004 s <<< ERROR!\ncom.google.gson.JsonIOException: java.io.IOException: stream closed\n\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)\n\tat com.google.gson.JsonStreamParserTest.testMalformedInput(JsonStreamParserTest.java:100)\n\n[ERROR] com.google.gson.JsonStreamParserTest.testCallingNextBeyondAvailableInput -- Time elapsed: 0.001 s <<< ERROR!\ncom.google.gson.JsonIOException: java.io.IOException: stream closed\n\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)\n\tat com.google.gson.JsonStreamParser.next(JsonStreamParser.java:84)\n\tat com.google.gson.JsonStreamParserTest.testCallingNextBeyondAvailableInput(JsonStreamParserTest.java:73)\n\n[ERROR] com.google.gson.JsonArrayTest.testRemove -- Time elapsed: 0.002 s <<< ERROR!\njava.lang.UnsupportedOperationException\n\tat java.base/java.util.AbstractList.add(AbstractList.java:153)\n\tat com.google.gson.JsonArray.add(JsonArray.java:129)\n\tat com.google.gson.JsonArrayTest.testRemove(JsonArrayTest.java:66)\n"} expect={"entries_key": "failures", "min_entries": 3, "pointer_contains": "com/google/gson/JsonArray.java:129", "min_sub_calls": 3, "defects": 2, "distinct_fault_sites": 2}
