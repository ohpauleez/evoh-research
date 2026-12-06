## Observed Behavior
Deserializing large JSON arrays into Java arrays has become very slow. `Gson.fromJson(json, int[].class)` and `Gson.fromJson(json, String[].class)` take time that grows much faster than the length of the array; arrays of a few hundred thousand elements take minutes.

## Evidence in the Repository
- `perf/timing.txt`: output of a benchmark run on this revision (array length vs. milliseconds).
- `perf/array-read.jfr`: a Java Flight Recorder recording of the benchmark (CPU samples, allocations). Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods perf/array-read.jfr`, `jfr print --events jdk.ExecutionSample perf/array-read.jfr` or `jfr summary perf/array-read.jfr`.

## Expected Behavior
Deserialization time must grow linearly with the array length (an array of 400,000 elements in well under a second). Results and error behavior must not change.
