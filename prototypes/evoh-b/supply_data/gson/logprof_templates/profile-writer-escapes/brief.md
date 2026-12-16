## Observed Behavior
A log shipper that serializes records containing long multi-line messages (stack traces) with `Gson.toJson` became extremely slow on this revision: one record now takes seconds instead of milliseconds. Nothing else changed in the shipper.

## Evidence in the Repository
- `profile.jfr`: a Java Flight Recorder CPU and allocation profile of the slow shipper, recorded on this revision. Inspect it with the JDK `jfr` tool (on PATH), for example `jfr view hot-methods profile.jfr`, `jfr print --events jdk.ExecutionSample profile.jfr` or `jfr summary profile.jfr`.

Use the profile to find where the time goes.

## Expected Behavior
Writing a string must take time linear in its length, however many characters need escaping (about 1,000,000 characters in well under a second). The JSON output must not change.
