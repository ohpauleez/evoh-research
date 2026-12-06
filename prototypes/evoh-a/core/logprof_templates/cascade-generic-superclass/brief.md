## Observed Behavior
The CI build of this revision is red: tests in several test classes fail, with a variety of assertion messages and exceptions (some of them far from the failing test's own code).

## Evidence in the Repository
- `logs/ci/mvn-test.log`: the complete Maven output of the failed CI test run (several thousand lines).
- `logs/ci/surefire-reports/`: the Surefire XML and text reports of that run.

The failures are consequences of a single defect. Find the root cause in Gson's production code and fix it.

## Expected Behavior
All tests pass. Do not change the tests.
