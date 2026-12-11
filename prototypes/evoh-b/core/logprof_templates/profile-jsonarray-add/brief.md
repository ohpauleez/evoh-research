## Observed Behavior
A metrics loader that parses large JSON arrays of samples into Gson trees (`JsonParser`, `JsonArray`) became extremely slow on this revision: a batch now takes seconds instead of milliseconds, with most of the time spent inside Gson. Nothing else changed in the loader.

## Evidence in the Repository
- `profile.jfr`: a Java Flight Recorder CPU and allocation profile of the slow loader, recorded on this revision. Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods profile.jfr`, `jfr print --events jdk.ExecutionSample profile.jfr` or `jfr summary profile.jfr`.

Use the profile to find where the time goes.

## Expected Behavior
Building a JSON array tree must take time linear in the number of elements (300,000 elements in well under a second). Results must not change.
