## Observed Behavior
Reading long JSON string values that contain many escape sequences (for example `\n` or `\u00e9`) has become very slow. `JsonReader.nextString()` (and every Gson API built on it) takes time that grows much faster than the length of the string; strings of about a megabyte take minutes.

## Evidence in the Repository
- `perf/timing.txt`: output of a benchmark run on this revision (string length vs. milliseconds).
- `perf/string-read.jfr`: a Java Flight Recorder recording of the benchmark (CPU samples, allocations). Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods perf/string-read.jfr`, `jfr print --events jdk.ExecutionSample perf/string-read.jfr` or `jfr summary perf/string-read.jfr`.

## Expected Behavior
Reading a string must take time linear in its length (a 1,000,000-character string with 250,000 escapes in well under a second). The decoded values must not change.
