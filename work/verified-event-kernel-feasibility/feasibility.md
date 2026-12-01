# Verified event-kernel feasibility

## Decision

**A useful narrow deductive core is feasible.** OpenJML 21.0.29 with bundled Z3 5.1.0 proves
the actual scheduler's minimum-selection and exact-slot-removal routines, including unrelated-flag
preservation, array safety and a decreasing scan variant. Feasibility checking passes without
contradictory entry/path conditions reported. This is not a full scheduler or lifecycle proof.

Start baseline calibration with small subsets of **VEK-T01 and VEK-T02**. Keep T03–T05 deferred
until the stronger lifecycle/refinement/controller obligations and independent final suites exist.
None of these artifacts is a ready scored learning benchmark.

## Reproducible commands

From this directory:

```sh
make tooling
make format
make check
make probes
python3 summarize-evidence.py
python3 validate-artifacts.py
```

`make probes` is an optional diagnostic command and currently exits nonzero because RAC compilation
fails internally. This expected unresolved outcome is preserved, not hidden by `make check`.
`make check` includes all mandatory ESC, feasibility, behavioral and mutation controls, and JDK 25
compilation/public-API smoke execution. Setup and Maven dependency resolution require access to
public download servers; these are researcher calibration runs, not isolated agent episodes.
Baseline design must enforce the existing offline solver/tool boundary and private graders.

Override `JAVA_HOME`, `OPENJML_HOME` and `OPENJML_Z3` explicitly when needed; their selected values,
versions and hashes are part of the evidence. The Makefile pins the official OpenJML distribution
and verifies its SHA-256 before extraction. It never uses an unpinned PATH verifier/solver.
`pom.xml` pins JUnit 5.12.2, jqwik 1.9.3, compiler plugin 3.14.0 and Surefire 3.5.3.

The system compiler/runtime is OpenJDK **21.0.13.1**; OpenJML uses its bundled **21-internal**
patched JDK. These are different toolchain components. JDK 25 compatibility is compile-and-smoke
evidence, not a second deductive verification claim. Distribution, complete bundled specification
hashes, solver and compiler identities are in [toolchain.json](data/toolchain.json).

## Semantics and proof coverage

The [state table and property map](data/property-obligations.md) were written before implementation.
The kernel has fixed capacity 1–64, nonnegative long time, stable sequence ordering, generation-qualified
slot handles, atomic rejection and no arbitrary callbacks. `run` has inclusive horizon and at most
1024 steps. The driver admits at most 32 attempts; simulated success occurs on attempt three.
Generation/sequence limits can be configured downwards for exhaustion checks; the default practical
maximum is Long.MAX_VALUE. Constructor allocation failure is outside normal-operation guarantees.

| Component | Evidence | Scope |
| --- | --- | --- |
| `ArrayCore.first` | ESC + feasibility | Returns -1 iff no pending slot; otherwise minimum pending `(due, sequence)`; writes nothing; scan terminates |
| `ArrayCore.remove` | ESC + feasibility | Clears selected live flag and preserves every other flag with a single-slot frame |
| `ArrayCore` private constructor | ESC + feasibility | Trivial utility constructor, counted separately from the two meaningful transitions |
| Scheduler schedule/cancel/dispatch/run | Behavioral comparison and boundaries | Wrapper calls the proved routines, but caller preconditions and global invariants are not ESC-proved |
| Records/sealed carrier probe | One static method proof, compilation | Construction/accessor use works in this example; no comprehensive generated-record-method proof |
| Retry/deadline driver | Public-API deterministic examples | Attempts, deadline and zero-budget endpoints; no controller ESC proof |
| RAC | **Tool failure** | NPE in `loopHelperModifies` while compiling explicit loop-frame annotations; no instrumented run occurred |

The core has no library calls, assumptions, skipped methods, external substituted contracts or
weakened arithmetic modes. Code uses **safe** arithmetic and specifications use **bigint** arithmetic.
OpenJML, its bundled specs/patched JDK, Z3 and Java primitive/array semantics remain trusted.
JDK collections and their behavior are trusted in the independent reference and observation layer.
`LanguageProbe` is a feature probe, not part of the mandatory scheduler proof boundary.

Arrays and explicit loops avoid uncertain collection contracts in the proof. Reference operations
use a sorted list, not the array minimum/removal algorithms. Immutable record observations are
shared so equality has the same meaning; implementation transition code is not shared.

## Behavioral checks and controls

- **Five JUnit examples:** equal-time slot reuse/stale cancellation; atomic rejection at full/input/
  counter boundaries and Long.MAX_VALUE time; deterministic retry/deadline endpoints; unrelated-slot
  preservation; time-translation metamorphism.
- **One jqwik property:** 200 accepted generated histories x 200 operations, seed `20261130`,
  capacities 1–8 and counter limits 1–80. Compare every status, time, counter, handle, pending
  descriptor/order and dispatch trace after each step. This is 40,000 operations, not 40,000
  independent tasks or exhaustive histories. Jqwik generates history seeds; deterministic random
  operations within each history permit reproduction, but shrinking is at seed granularity.
- **Ordering mutant:** reversed due comparison with unchanged contracts fails a loop invariant;
  concrete `[due=1,due=2]` selects the wrong event and throws `AssertionError: ordering`.
- **Preservation mutant:** clearing an unrelated pending slot fails Assignable and Postcondition
  obligations; concrete two-live-slot control throws `AssertionError: preservation`.
- **Vacuity control:** impossible precondition `value > 0 && value < 0` reports contradictory
  invariants/preconditions and `Infeasible: 1`, exit 6 under feasibility checking.

Code-mutant changes and hashes are in [controls](data/controls/). `make check` first verifies/tests
the correct unchanged source, then copies and changes only the candidate core in ignored mutant
directories. Expected failures require actual verification/AssertionError diagnostics; parser errors
and timeouts do not earn acceptance. The durable [command aggregate](data/feasibility.json) includes
every accepted control's exact log and source identity. The independent final evaluators must add
new histories, faults and a frozen proof-integrity gate; consulted controls are development data.

## Resource and evidence limits

All commands ran serially. Narrow processes have a 300-second wall timeout, 2 GiB JVM heap and
60-second per-method solver timeout. Maven has 900 seconds/4 GiB, with its test JVM bounded to 2 GiB.
These are not hard process-tree RSS/solver-memory caps; `/usr/bin/time -v` records maximum-process
RSS rather than simultaneous tree totals. No command hit a timeout. No cloud, GPU or model training
was needed. Logs retain exact timings, peak process RSS, versions and failed RAC diagnostics.

Block JML survived Google Java Format 1.25.2; [format.json](data/format.json) compares active
annotations before/after whitespace normalization. Final proof runs occurred after formatting.
All compilation uses `-Xlint:all -Werror`. Validation checks selected method summaries, zero skipped/
invalid/infeasible/timeout/error core methods, nonempty tests, negative-control diagnostics and hashes.

## Remaining work

1. Prove wrapper invariants and all caller preconditions, identity uniqueness, stale-handle exclusion,
   rejection atomicity and monotonic time across public API histories before full VEK-T01 scoring.
2. Independently author hidden final histories and mutation controls; create canonical incomplete/faulty
   task snapshots without exposing this solution or this research conversation.
3. Freeze observation semantics, toolchain, arithmetic, fresh solver/provider boundaries and matched
   budgets; measure task difficulty before retained-learning claims.
4. Calibrate supported modern features individually; this record probe does not establish support for
   arbitrary records, sealed hierarchies, generics, streams or library specifications.
5. RAC is optional and currently blocked by a tool error. Retrying a corrected release or a sound
   loop-frame workaround is a separate follow-up; no `assume`/`skipesc` was added to hide it.
6. Queue optimization and held-out retry/controller transfer need stronger refinement contracts and
   repeated performance/integration evidence, not counts of annotations or a local green proof.
