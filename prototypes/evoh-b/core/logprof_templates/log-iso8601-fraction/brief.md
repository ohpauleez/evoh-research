## Observed Behavior
The nightly funnel job failed and its report was not published. The job ingests click-stream events from several producers with Gson (`Gson.fromJson` into classes with `java.util.Date` fields). The producers and the event data did not change; the job was only rebuilt against this revision of Gson.

## Evidence in the Repository
- `logs/funnel-job-2026-11-30.log`: the complete log of the failed run (several thousand lines, including DEBUG output of every ingested event).

## Expected Behavior
The job must succeed on the unchanged data. Find the defect in Gson that explains the failed run and fix it.
