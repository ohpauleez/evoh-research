## Observed Behavior
Deserializing large JSON objects into `Map` types has become very slow. `Gson.fromJson(json, new TypeToken<Map<String, Integer>>() {})` takes time that grows much faster than the number of entries; objects with a few hundred thousand members take minutes.

## Evidence in the Repository
- `perf/timing.txt`: output of a benchmark run on this revision (entries vs. milliseconds).
- `perf/map-read.jfr`: a Java Flight Recorder recording of the benchmark (CPU samples, allocations). Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods perf/map-read.jfr`, `jfr print --events jdk.ExecutionSample perf/map-read.jfr` or `jfr summary perf/map-read.jfr`.

## Expected Behavior
Deserialization time must grow linearly with the number of entries (200,000 entries in well under a second). Results and error behavior, including the rejection of duplicate keys, must not change.
