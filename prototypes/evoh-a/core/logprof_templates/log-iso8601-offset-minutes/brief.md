## Observed Behavior
The nightly room-booking sync aborted and did not update the calendars: it reported many double-booked rooms. The sync imports bookings from ten regional calendars with Gson (`Gson.fromJson` into classes with `java.util.Date` fields). The regional calendars and their data did not change, and the same bookings did not conflict before; the sync was only rebuilt against this revision of Gson.

## Evidence in the Repository
- `logs/room-sync-2026-12-01.log`: the complete log of the aborted run (several thousand lines, including DEBUG output of every imported booking).

## Expected Behavior
The sync must succeed on the unchanged data. Find the defect in Gson that explains the aborted run and fix it.
