# P3 spikes: SpotBugs + Find-Security-Bugs and JBMC (go/no-go)

Recorded 2026-12-05. Zero model spend. Raw evidence: [`spikes.json`](spikes.json). Code:
`prototypes/evoh-a/core/java_analyzers.py` (`SpotBugsSpikeWorker`, `JbmcSpikeWorker`); harness:
`python -m core.t1_java_eval spotbugs-spike|jbmc-spike --runs <run dirs> --tasks-root work/evoh-a-pilot/tasks ...`.

**Corpus.** 8 recorded executor runs, one per Gson task, 15 changed main classes:
`gson-2bc8b5ea5b-stock2` (JsonWriter), `gson-7dd3383124-sol-c1` (JsonReader),
`gson-c616243d1d-sol-c1` (Gson, Streams, TreeTypeAdapter), `gson-b8bc58254c-opus-c1` (JsonElement),
`gson-56283e3343-sol-c1` (JsonPrimitive), `gson-6c06cbc679-cal-medium` (TypeAdapters),
`gson-d9b5079eaa-base2` (ArrayTypeAdapter, CollectionTypeAdapterFactory),
`gson-fdb93ae603-cal-medium` (JsonTreeWriter). Each candidate is rebuilt from the task start state
plus the run's `workspace.patch`; base and candidate are compiled once by `BuildCache`
(`mvn -o test-compile`).

**Host.** 20 CPUs, shared with other agents that were building and testing at the same time, so
wall times are upper-bound indications.

## SpotBugs 4.10.5 + Find-Security-Bugs 1.14.0: GO

**Setup.** Release archive and plugin jar from the tool cache (hashes in
[`../tooling/manifest.json`](../tooling/manifest.json)).
`java -jar spotbugs.jar -textui -xml:withMessages -effort:max -low -pluginList findsecbugs-plugin-1.14.0.jar -onlyAnalyze <classes compiled from the changed sources> <classes dir>`,
on base and candidate. Findings are normalized by bug type + class + method (never line) and
compared with `signals.diff_findings`.

**Criteria.** The base analysis reproduces across 2 runs, and one analysis takes less than 2 minutes.

| Run | Classes | Base findings | Base reproduces | Wall s (base 1 / base 2 / cand) | New in candidate | Resolved |
|---|---:|---:|---|---|---|---|
| 2bc8b5ea5b-stock2 | 1 | 2 | yes | 8.5 / 6.3 / 10.4 | none | none |
| 7dd3383124-sol-c1 | 2 | 10 | yes | 11.4 / 13.3 / 12.4 | none | DLS_DEAD_LOCAL_STORE `JsonReader#skipQuotedValue` |
| c616243d1d-sol-c1 | 10 | 12 | yes | 10.3 / 9.2 / 10.0 | DLS_DEAD_LOCAL_STORE `Streams#parseWithIoException` | DLS_DEAD_LOCAL_STORE `Streams#parse` |
| b8bc58254c-opus-c1 | 1 | 0 | yes | 6.2 / 7.0 / 5.5 | none | none |
| 56283e3343-sol-c1 | 1 | 2 | yes | 5.7 / 6.6 / 5.7 | none | none |
| 6c06cbc679-cal-medium | 39 | 2 | yes | 7.1 / 6.7 / 7.8 | none | none |
| d9b5079eaa-base2 | 4 | 0 | yes | 5.4 / 6.4 / 8.6 | DCN_NULLPOINTER_EXCEPTION, THROWS_METHOD_THROWS_RUNTIMEEXCEPTION `CollectionTypeAdapterFactory$Adapter#read` | none |
| fdb93ae603-cal-medium | 2 | 0 | yes | 9.7 / 9.7 / 11.8 | none | none |

**Results.**

- The baseline reproduces exactly on 8 of 8 runs.
- The slowest single analysis took 13.3 s (limit: 120 s).
- The worker as a whole took 9–16 s per run on warm builds (`worker_costs.json`).

**What it found.**

- `d9b5079eaa-base2`: the candidate adds `catch (NullPointerException | IllegalArgumentException e)`
  in the collection adapter. This is a real code smell that T0 passed.
- `c616243d1d-sol-c1`: an existing dead store moved into an extracted method. Method-level keys
  report this as one new plus one resolved finding.

**Caveats.**

- No auxiliary classpath is passed. SpotBugs reports 3 missing classes per run (the Error Prone
  annotations).
- Extract-method refactorings appear as new+resolved pairs.

**Decision: GO.** Recommended dispatch after qualification: **ALWAYS, advisory**. It is
deterministic, costs about 10–16 s per run, and the base analysis can be cached per task. It
becomes mandatory only if P3 calibration shows predictive value.

## JBMC (CBMC 6.11.0 release .deb): GO on the plan's criteria, but narrow

**Setup.**

- `ubuntu-24.04-cbmc-6.11.0-Linux.deb` was extracted with `dpkg-deb -x`. It ships `jbmc` and
  `core-models.jar`.
- Changed methods come from `javap -l` line tables of the candidate build (at most 3 per run).
- Command: `jbmc <Class> --classpath <classes> --function <cls.method:desc> --unwind 2 --max-nondet-string-length 16 --java-max-vla-length 32 --max-nondet-array-length 8 --disable-uncaught-exception-check --java-assume-inputs-non-null`.
  Explicit `throw`s are API behavior, so only JBMC's null-pointer, array-bounds and cast checks remain.
- Each method runs twice per side with a 60 s timeout.

**Criteria.** At least 3 corpus methods handled in at most 60 s each, with results stable across 2 runs.

| Run | Method | Candidate (verdict, s ×2) | Base | Failing checks (cand / base) |
|---|---|---|---|---|
| 2bc8b5ea5b-stock2 | `JsonWriter.isValidJsonNumber` (new) | successful, 0.03 / 0.03 | n/a | 0 / n/a |
| 2bc8b5ea5b-stock2 | `JsonWriter.value(Number)` | failed, 0.11 / 0.17 | failed, 0.20 / 0.20 | 6 / 6 |
| 7dd3383124-sol-c1 | `JsonReader.skipQuotedValue` | failed, 18.2 / 18.9 | failed, 16.3 / 16.2 | 14 / 14 |
| b8bc58254c-opus-c1 | `JsonElement.newJsonStringBuilder` (new) | successful, 0.10 / 0.15 | n/a | 0 / n/a |
| b8bc58254c-opus-c1 | `JsonElement.toString` | successful, 0.23 / 0.25 | successful | 0 / 0 |
| 56283e3343-sol-c1 | `JsonPrimitive.equals` | successful, 0.24 / 0.29 | successful | 0 / 0 |
| fdb93ae603-cal-medium | `JsonTreeWriter.value` | failed, 0.36 / 0.28 | failed, 0.20 / 0.20 | 3 / 3 |
| c616243d1d-sol-c1 | `Gson.fromJson` | **error**: JBMC invariant failure, `java.util.TreeSet.<init>` / `LinkedHashMap.<init>` not in its models | error | — |
| c616243d1d-sol-c1 | `Streams.parse`, `Streams.parseWithIoException` | timeout (60 s) | timeout | — |
| 6c06cbc679-cal-medium | `TypeAdapters$22.read`, `TypeAdapters$23.read` | timeout | timeout | — |
| d9b5079eaa-base2 | `CollectionTypeAdapterFactory$Adapter.read`, `ArrayTypeAdapter.read` | timeout | timeout | — |

**Results.**

- **Decided:** 7 of 14 changed methods (7 distinct methods). Each was decided within 60 s, with
  identical verdicts, failing-check sets and property counts on both runs. Six took under 0.4 s.
- **Stability:** all 50 JBMC calls were deterministic.
- **Undecided:** 7 of 14.
  - Six timed out. Each of these methods reaches the `JsonReader` and the reflective or collection
    machinery.
  - One crashed because the Java library is unmodeled. JBMC ships models only for `java.lang`;
    the host has no Java 8 `rt.jar`.
- **Unwind bound:** this, not method size, decides cost. On `JsonReader.skipQuotedValue`, unwind
  1/2/3/5 took 0.8 s / 7 s / 76 s / >120 s on a quieter host. The default is now `unwind=2`. The
  cost run in `worker_costs.json` still used unwind 5, so its 121–182 s per run are timeouts.
- **Differential findings:** 0 new failing checks on all 7 decided methods. The absolute failures
  (6 / 14 / 3 checks) appear identically on base and candidate. They come from nondeterministic
  `this` state (for example, an index into the writer's `stack` array), so they are spurious.
- **Known regressions:** none of the defects these runs are known for (for example, the
  `JsonTreeWriterTest#testOverrides` regression) is an exception-freedom defect.

**Decision: GO on the plan's mechanical criterion, with narrow value.** Recommended dispatch:

- **PURCHASABLE**, as the plan's dispatch policy says, never always-on.
- Settings: `max_methods=3`, `unwind=2`, 60 s timeout. The worst case is about 6 min per run.
- Keep it advisory until calibration shows that a differential JBMC failure predicts anything.

Coverage would need models for the Java library, for example a pinned Java 8 `rt.jar` in the tool
cache. That was not attempted in this spike.
