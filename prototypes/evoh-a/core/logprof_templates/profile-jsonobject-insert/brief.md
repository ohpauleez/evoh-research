## Observed Behavior
A configuration service that parses large JSON snapshot documents with Gson (`JsonParser`, `JsonObject`) became extremely slow on this revision: loading one snapshot now takes many seconds instead of milliseconds, and CPU usage is pegged while it runs. Nothing else changed in the service.

## Evidence in the Repository
- `profile.jfr`: a Java Flight Recorder CPU profile of the slow service, recorded on this revision. Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods profile.jfr`, `jfr print --events jdk.ExecutionSample profile.jfr` or `jfr summary profile.jfr`.

Use the profile to find where the time goes.

## Expected Behavior
Parsing and reading large JSON objects (hundreds of thousands of members, in any name order) must take time roughly linear in the document size. Results, member iteration order and error behavior must not change.
