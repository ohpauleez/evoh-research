# Stateful VEK calibration: scope and use

## What this follow-up changes

The completed [narrow gate](../verified-event-kernel-feasibility/feasibility.md) remains historical
evidence. This item tests the previously open stateful proof problem, rather than relabelling a
static minimum loop as a scheduler proof. The public interface is intentionally versioned; existing
pilot tasks are not silently changed.

The constructor establishes owned, same-length private arrays, pairwise non-aliasing long arrays and the
initial identity/time invariants. Scheduling preserves unrelated slots, increments bounded distinct
generation/sequence counters and rejects atomically. Cancellation excludes foreign/stale/future
identities. Dispatch composes minimum-selection with removal and monotonic logical time. Mutable
field-array invariants and helper-call obligations are inside this proof boundary.

Eight scalar-only observation methods also have checked frames and index/value contracts; mutable
storage never escapes. Public outcomes are sealed Accepted/Rejected and Delivered/Empty variants.
The public record observations and opaque-handle wrapper, runner, diagnostic copies and retry
application remain tested-only. In particular, proving the low-level issuer check does not by itself
prove every line that mints and forwards an opaque public handle. The wrapper is small, inspected and
fault-calibrated. No concurrency, I/O, allocation-failure or external exactly-once effect is proved.

## Commands

Prerequisite tools are the prior gate's checksum-pinned OpenJML 21.0.29 installation (bundled Z3
5.1.0), JDK 21, JDK 25, Maven and its pinned JUnit/jqwik dependencies. No prior gate files are modified.
`OPENJML_HOME`, `JAVA_HOME`, `JAVA25_HOME`, and `MAVEN_REPO` override tool locations. Google Java Format
1.25.2 is reused from ignored tooling and run with explicit JDK 21. Dependency resolution for the
suite is offline; task-provider isolation and final solver orchestration remain baseline work.

```sh
make qualify    # format, freeze inputs, proof, feasibility, suite, mutants, compatibility, integrity
make verify     # read-only verification of latest terminal PASS and current inputs/tool identities
make verify-tools # additionally compare live tools using logical roots
make archive-history # byte-preserving compact storage for superseded attempts
```

An incomplete/failed latest attempt cannot fall back to an earlier success. Historical verification
is explicit: `python3 verify.py --run RUN_ID --historical`. This checks frozen artifacts rather than
asserting that current working sources/tools are still the same. `make verify` checks current raw
source inputs without consulting original host-tool paths; `make verify-tools` opts into live-tool
equivalence. Use `--tool-root ROLE=PATH` to remap installations. `--archive PATH.zip` checks a historical
PASS archive in disposable storage. Absolute paths remain untouched in historical raw command logs.

## Evidence architecture

Each attempt has a unique directory under `data/runs/`. It invalidates the previous PASS before
formatting, input copying or tool lookup. Recoverable formatter/initialization/proof failures publish
FAILED outcomes; an interrupted process leaves RUNNING, which verification also rejects. Formatter
pre-inputs, diagnostics and the annotation-preservation receipt are retained per attempt. An inability
to write the evidence storage itself cannot guarantee an archived outcome, but never earns a success.
Shared primitives in [work/support](../support/README.md) supply hashing, atomic publication,
process limits, input closure and seal/archive verification. Domain adapters retain semantic policy.
The input manifest includes actual source,
grader, oracle, POM, semantic requirements, runner/verifier/integrity-control code and the shared
module. A raw working-input manifest is distinct from the formatted staged-input manifest.
Every command binds that input manifest and its effective candidate overlays before and after
execution. Each archived mutant stores only its changed source and definition, while full execution
copies/classes remain in ignored unique workspaces. Reconstruct effective input identity by overlaying
the recorded change over one baseline; all other source/grader/configuration hashes must remain fixed.
The formatter's receipt and only actually changed pre-format files preserve the transformation.

The terminal outcome records early failures. The sealed evidence manifest is created by the runner;
the verifier never regenerates it. Summary status comes from explicit method diagnostics, nonempty
test XML, property execution, semantic coverage and unchanged-suite mutation rejection. Failure to
parse or find required evidence is a failed qualification, not an optimistic summary.
Negative proof controls additionally require zero timeout/error/infeasible/skipped counts; an
expected failure inside an otherwise unresolved run is not accepted. The closed task surface guard
includes separate precondition blocks and nullness/purity modifiers, not just public contract blocks.

The evidence controls verify a sealed copy without writes, then test changed source, reference,
history grader, build file, runner, actual mutant and log bytes. Separate controls show that a failed
latest pointer rejects an older success and that injected proof, formatter and initialization failures
publish FAILED outcomes. A real formatter-launch exception also preserves its attempt receipt/log.
This is consistency/provenance evidence, not protection against an adversary rewriting the
entire verifier and all hashes. Git review/versioning remains the durable approval boundary.

## Semantic choices

- Handles are opaque instance-owned values; public clients cannot inspect slots or construct new
  handles. Reflection is used only for malformed/future-handle tests and is outside the API guarantee.
- Sequence and per-slot generation limits are independent. Retired slots cannot be reused, but another
  usable slot can be. A deterministic resource-allocation policy remains versioned because resource
  wear can affect eventual rejection; it is not exposed as handle identity or queue layout.
- The oracle uses sorted-list entries and independent monotonically minted tickets. The test adapter
  compares relations to accepted scheduling commands, not candidate/reference handle representations.
- Diagnostics compare copied internal state only for before/after atomicity in one implementation.
  Cross-implementation equality uses logical event IDs, pending descriptors/order, time and outcomes.
- Ordinary active histories vary capacity without terminal time/counter exhaustion. A separate generated
  lifecycle stream varies capacity and small independent generation/sequence limits. Dedicated examples
  pin exact boundaries and interaction scenarios. Generated transitions and example-obligation markers
  have separate namespaces; a marker is not claimed to measure a generated interaction. Structured
  operation lists shrink directly. Actual outcomes/stream sizes are archived rather than inferred.

## Fault sensitivity and research interpretation

The calibration mutations target equal-time ordering, generation exclusion, owner exclusion,
rejection atomicity, preservation, inclusive horizon, zero steps, terminal stop precedence and unknown
event identities. Unknown candidate identities produce explanatory assertions, not accidental NPEs.
Compile, infrastructure/tool errors and timeouts are not counted as semantic assertion rejections.
The exact same behavioral suite runs for each candidate. Core mutations should fail ESC as well;
runner-only mutations are deliberately outside the core and should pass its proof but fail behavior.
Expected method and obligation categories are frozen per control. Positive immutable-view and
sound kernel-assertion variants must pass proof and behavior. Compiler-generated assertion bookkeeping
is excluded from the Java reflection privacy check; declared mutable fields must remain private.
This distinguishes coverage and legitimate changes instead of counting
every changed candidate as wrong. A highest-index allocator can be a fixed index renaming under opaque
handles and uniform per-slot budgets; it is not automatically a missing behavioral detection. Current
concrete implementation contracts still specify lowest-index policy, so T04 needs an abstraction.

The retry driver accepts explicit success/failure sequences, emits distinct success/deadline/retry-
limit/outcome-exhaustion reasons and cancels pending deadline work. It is an application integration
example, not a held-out T05 transfer task or a full controller proof.

## Baseline handoff

| Property | Deductive boundary | Complementary / remaining boundary |
| --- | --- | --- |
| VEK-P01 | Core minimum key, pending uniqueness, dispatch transition | Public observation/runner adapter tested |
| VEK-P02 | Exact changed slot and unrelated-field preservation for schedule/cancel/dispatch | Sorted-list history comparison and preservation mutant |
| VEK-P03 | Matching pending identity removed; nonmatching cancellation is unchanged | Multi-operation lifecycle histories tested; no ghost history theorem |
| VEK-P04 | Owner/stamp exclusion, strict bounded generation increments and preserved counters | Opaque-handle minting/forwarding and foreign/future API cases tested |
| VEK-P05 | Nonnegative/nondecreasing core time and no pending due before now | Inclusive horizon and zero/invalid runner behavior tested |
| VEK-P06 | Full core rejection and nonmatching-cancellation atomicity | Deep diagnostic before/after comparison and atomicity mutant |
| VEK-P07 | Fixed same-length arrays and bounded counters/index access | Runner traces/retry limits/cleanup tested; process-memory guarantee excluded |
| VEK-P08 | Core loop variants and finite transition composition | Runner/retry stopping tested; external progress excluded |

| Candidate | Recommendation |
| --- | --- |
| VEK-T01 | Calibrate stateful constructor/invariant/transition tasks, not just minimum-scan plumbing |
| VEK-T02 | Calibrate repairs from the actual proof-and-suite rejection matrix; withhold repaired endpoints |
| VEK-T03 | Defer scored lifecycle extensions until independently approved extension contracts/snapshots |
| VEK-T04 | Defer scored optimization until abstract refinement and independent performance evaluation |
| VEK-T05 | Defer transfer claims until a separately authored held-out application and controller contracts |

T01/T02 may now be calibrated on connected stateful invariant construction and contract-preserving
repairs, subject to the actual qualifying evidence. Difficulty remains unmeasured: run unchanged-model
baselines before claiming either ceiling effects or learning headroom. Keep easy plumbing and harder
semantic tasks separately reported. Freeze domain contracts, not solver-authored loop invariants.

T03 needs independently versioned extension contracts and new task snapshots; T04 needs a refinement
relation and performance evidence; T05 needs a separately authored held-out application and controller
obligations. All current checks and mutations are development data. Final suites, fresh solver
contexts, task order/state retention and matched-budget comparisons remain baseline requirements.

The previous optional RAC internal error remains tool debt; this item does not convert it to success.
Proof and behavioral outcomes must continue to be reported separately. The research contribution is
measured verified-engineering outcomes and retained improvement, not scheduler novelty or proof counts.

## Legacy compatibility

Schema-1 successful runs before attempt-scoped formatting captured their receipt at
`inputs/data/format.json`. Archival verification reads that original sealed location when the later
run-root receipt is absent. It does not manufacture a new receipt or apply today's task scope to an
older proof. Failed/proof-only archives remain diagnostic evidence, not successful qualifications.
