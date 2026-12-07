## Observed Behavior
A cache service that stores small values as JSON with Gson became much slower on this revision: its throughput dropped several-fold and CPU usage is pegged while it runs. The service has several hundred cache regions, each holding values of its own generic type (maps and lists of strings, numbers, dates and so on), and it serializes and deserializes many small values per second with one shared `Gson` instance. Nothing else changed in the service.

## Evidence in the Repository
- `profile.jfr`: a Java Flight Recorder CPU and allocation profile of the slow service, recorded on this revision. Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods profile.jfr`, `jfr print --events jdk.ExecutionSample profile.jfr` or `jfr summary profile.jfr`.

Use the profile to find where the time goes.

## Expected Behavior
Throughput must be back to normal, and must stay so when the service grows to thousands of regions. Results must not change.
