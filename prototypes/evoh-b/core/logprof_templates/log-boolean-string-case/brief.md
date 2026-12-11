## Observed Behavior
The nightly tenant-config sync aborted without pushing any configs: its entitlement check reported violations for tenants whose configuration did not change. The sync loads tenant configs with Gson (`Gson.fromJson` into a class with `Boolean` feature flags); some configs still come from an old spreadsheet import. The sync was only rebuilt against this revision of Gson.

## Evidence in the Repository
- `logs/tenant-sync-2026-12-02.log`: the complete log of the aborted run (several thousand lines, including DEBUG output of every tenant).

## Expected Behavior
The sync must succeed on the unchanged configs. Find the defect in Gson that explains the aborted run and fix it.
