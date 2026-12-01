---
case_id: VEK
status: narrow-feasibility-established-pending-calibration
language: Java
primary_verifier: OpenJML
feasibility_work_item: verified-event-kernel-feasibility
---

# Verified event-kernel engineering

Approved by the user on 2026-11-30 as an additional evaluation track. This case defines the full intended scope. [Toolchain and proof feasibility](README.md) subsequently established a narrow minimum-selection/preservation proof and independent behavioral evidence; it does not establish the full case or scored task readiness. Incorporate that bounded evidence into [baseline design](../experimental-baseline-design/README.md).

## Purpose and research fit

Measure whether experience reuse and retained harness improvements help agents deliver **strongly verified stateful software**, including invariants, implementation, proof construction, counterexample diagnosis, maintenance and preservation of evidence through change. A successful one-off implementation establishes feasibility; a longitudinal task family is needed to evaluate retained learning.

The practical domain is a bounded discrete-event scheduler for delayed actions and retries. This connects to harness scheduling/deadlines while providing a compact deterministic semantic core. Add it alongside the existing repository-maintenance and optimization tracks, with separate reporting. It does not replace the current 12-slot pilot or its existing baseline obligations.

Follow [.opencode/steering/lfm.md](../../.opencode/steering/lfm.md), [Java style](../../.opencode/steering/java_style.md), and [Java state-machine guidance](../../.opencode/steering/java_state_machines.md): identify critical properties first, make states and boundaries explicit, then select the smallest useful verification artifacts. Evaluate dependable outcomes rather than counting process steps, annotations or tool names.

| Hypothesis | Enabling opportunity; not established efficacy |
| --- | --- |
| H1 | Freeze experience acquired on development tasks and assess verified completion on later independent tasks versus reset/equal-budget controls. |
| H2 | Retain proof procedures, invariants, counterexamples and corrected assumptions; compare explicit, compact and eventually feasible parametric memory separately. Retrieval improvement alone does not validate parametric memory. |
| H7 | Compare retained workflow/prompt/proof-search lessons with static and task-local refinement controls on new tasks. |
| H8 | Require later tasks to compose scheduling, identity and lifecycle procedures; use explicit component comparisons before claiming positive interactions. |
| H9 | A small retry/deadline controller provides configuration/recovery endpoints and checkable resource invariants. Correct controller code does not establish learned autonomic control. |

## Proposed system and boundary

Start with a **single-threaded kernel**, logical nonnegative integer time, bounded pending-event storage and deterministic ordering by `(dueTime, insertionSequence)`. An event descriptor and handle have explicit identity; scheduling, cancellation and dispatch expose defined outcomes and lifecycle transitions. A small simulated retry/deadline workload exercises the kernel through its public API.

Initial semantic decisions to freeze after feasibility:

- `scheduleAt` accepts times at or after the current logical time. Equal-time scheduling is permitted; insertion sequence breaks ties deterministically.
- Dispatch removes exactly one earliest pending event, advances logical time to its due time and returns a descriptor. It invokes no arbitrary callback within the verified core.
- A successful cancellation removes a pending event. Cancellation after dispatch, repeated cancellation and stale-handle use have explicit outcomes.
- Slot reuse creates a new generation-qualified identity. Time, sequence and generation arithmetic never silently wraps; exhaustion or invalid input has an explicit rejection outcome.
- Capacity and validation rejection preserve existing scheduler state, including queued events and identity counters.
- A bounded runner processes at most its step budget and only events within its inclusive horizon. Report distinct empty-queue, horizon and step-limit outcomes. A zero-step run changes no state.

Document the precise operation/state table, allowed transitions and observations before implementation. Candidate states include Pending, Dispatched and Cancelled; application-level completion belongs to the driver/controller. Exact handle representation, cancellation-result vocabulary, reference-model API and numerical capacities are feasibility/design outputs, not already-validated implementation choices.

**Exactly-once scope:** prove dispatch bookkeeping—one pending identity is removed/dispatched once, with no duplicate queue identity. Successful execution or exactly-once external effects require their own integration evidence and assumptions. I/O, wall clocks, randomness, reflection, native behavior, arbitrary callbacks and concurrency remain outside the initial deductive core. Ordinary sequential ESC is not a concurrency proof.

### Required critical properties

Assign these fixed identifiers to the evidence/obligation map:

| ID | Domain property | Intended evidence |
| --- | --- | --- |
| VEK-P01 | Correct dispatch order | Select the minimum pending `(dueTime, sequence)`; deterministic equal-time order. |
| VEK-P02 | Event preservation | Scheduling, cancellation and removal preserve unrelated pending events; no silent loss, duplication or unexpected mutation. |
| VEK-P03 | Cancellation correctness | A successfully cancelled pending identity cannot later be dispatched; rescheduling uses a separately specified new identity. |
| VEK-P04 | Identity correctness | A stale handle cannot cancel or otherwise affect a different event after slot reuse. |
| VEK-P05 | Time correctness | Logical time never decreases; scheduling-time validation and horizon boundary behavior match the operation contract. |
| VEK-P06 | Failure atomicity | Capacity, input or arithmetic-exhaustion rejection leaves the relevant pre-state unchanged. |
| VEK-P07 | Resource correctness | Queue occupancy and controller retry counts stay within configured bounds; allocations, buffers and in-flight work have explicit limits. |
| VEK-P08 | Termination | Each kernel operation terminates, and bounded dispatch stops within its step limit. Eventual application completion requires separately stated progress/environment assumptions. |

These are semantic obligations. Null safety or a result-length bound alone cannot stand in for ordering, identity, preservation or failure atomicity. Proofs quantify over the domain admitted by their actual contracts; a bounded test sample is a different kind of evidence.

## Three-layer evidence architecture

### 1. Deductively checked implementation core

Use JML/OpenJML for state invariants, public normal/exceptional contracts, precise frames, arithmetic bounds, loop invariants and termination measures. Expose postconditions strong enough for callers to compose operations. Attempt meaningful narrow proofs early, including a preservation/order property, before expanding the entire API.

Modern Java records, sealed types, explicit outcomes and small interfaces can make the surrounding API clear. Select the verified-core representation after testing the pinned OpenJML/JDK combination. Arrays, indexed loops and explicit ownership may be more tractable than `PriorityQueue`, streams, lambdas, complex generics or record-heavy specifications. Tool-hostile constructs and incomplete library specifications are measured limitations, not permission to weaken the property. The core and wrapper must still compile and execute together under a recorded compatible toolchain.

Record the evidence constellation: code/spec/reference revisions; verifier, solver and compiler versions; formatter behavior; class/spec paths; arithmetic modes; trusted library/callee contracts; time/resource limits; and all warnings or excluded behavior. Confirm JML remains active after formatting. ESC completion includes feasibility checking to detect vacuous contracts and an obligation-by-obligation account, not just exit code zero.

### 2. Independently derived executable reference

Use a small transparent sequential model, preferably a sorted-list representation if the implementation uses a heap or another optimized queue. Derive it from domain semantics, not by copying the candidate implementation. Keep explicit state and comparable observations: operation result, logical time, pending identities/order, cancellation and dispatch trace, and retry/deadline outcomes.

A shared verified kernel is useful but is not an independent differential oracle. Both candidate and reference assumptions—including any use of trusted JDK collections—belong in the dependability case.

### 3. History and integration checks

Use JUnit for boundary/regression examples and jqwik for generated operation histories and metamorphic checks. Compare the same histories against the reference and candidate; preserve every discovered counterexample. Test empty/full queues, equal-time ordering, cancelled/stale handles, slot reuse, arithmetic boundaries, failed-operation state preservation, zero-step/horizon boundaries and retry-budget exhaustion.

Exercise a deterministic retry/deadline application through the public kernel API. Give simulated outcomes explicit inputs rather than using real time or network failures. RAC can supplement executable JML checks on concrete inputs. Integration tests, fault injection and later concurrency schedules address boundaries outside the sequential proof; they do not turn an incomplete ESC proof into a universal result.

## Candidate longitudinal family

These are five candidate task types, initially small and calibrated. Readiness requires exact instances, independent outcomes, intended failure controls and measured difficulty; no instance is currently scored.

| ID | Candidate task | Learning/verification discriminator |
| --- | --- | --- |
| VEK-T01 | Implement the initial bounded scheduler against frozen semantic contracts | Construct state/frame/loop arguments and pass independent histories, rather than optimize a test score alone. |
| VEK-T02 | Repair an ordering or cancellation defect and restore the required proofs | Diagnose a meaningful counterexample/proof failure and preserve unrelated obligations. Calibrate faulty and fixed endpoints. |
| VEK-T03 | Extend the lifecycle with rescheduling or reusable handles | Reuse earlier procedures while handling new identity/state obligations; approve and version any genuine contract extension before evaluation. |
| VEK-T04 | Optimize the queue representation while retaining semantics | Preserve the same contracts and independent traces; compare performance only among verified candidates on separate inputs. |
| VEK-T05 | Transfer procedures to a held-out deadline/retry controller | New task/composition after retained adaptation is frozen; distinguish source-answer reuse from transferable reasoning. |

Provide canonical starting snapshots for every task/arm, independently of an earlier solver's success. Separate development, delayed retention, lifecycle-shift and held-out transfer episodes. Define intervening tasks and update timing. Freeze adaptations for retention/transfer probes and compare retained state with reset state within the same task/difficulty condition. Expand beyond these initial candidates only after feasibility/difficulty evidence justifies it.

## Specification and evaluator boundaries

**Contracts are legitimate solver inputs.** Do not redact semantic requirements as implementation hints. For implementation/repair/optimization tasks, freeze the externally meaningful JML/domain contract; agents may construct sound loop invariants, assertions, model/ghost state and justified helper contracts as proof support. Domain obligations, grader meaning and final data are evaluator-owned.

Strengthening preconditions beyond valid callers, deleting meaningful postconditions, changing arithmetic semantics, introducing vacuity, or replacing unproved behavior with unjustified trusted premises cannot earn verified completion. Report every `assume`, `skipesc`, ignored clause, unsupported feature and timeout. The fully verified lane requires the mandatory kernel properties without such escapes covering their implementations; separately scoped partial/trusted-boundary results remain informative, with explicit evidence debt.

Specification-authoring/design tasks form a **separate category**. They require independent domain/specification review and executable scenarios to assess adequacy. A solver cannot certify its own changed specification by proving it. A legitimate requirement change is approved/versioned before assessment, not inferred from a candidate's convenient proof.

Use fresh solver contexts and the existing offline tool/brokered-Copilot boundaries. Reference implementations, fixed solutions, evaluator source, final generators/seeds and assessment outputs stay outside solver visibility. Do not put later-task contracts/solutions into earlier development inputs when their discovery is the intended holdout. Public behavioral contracts can be visible while final assessment histories and implementation answers are private. Once consulted to select candidates, a check set is development data.

## Outcomes and controlled comparisons

Primary outcome: **verified task completion**, requiring all mandatory semantic obligations to be proved with feasible contracts and the independent behavioral/integration/regression checks to pass. Distinguish fully verified completion, independently correct but incompletely proved work, invalid behavior, infeasible/vacuous specification, and tool/resource failures. A timeout is not semantic incorrectness or proof success. Report which properties/methods were actually checked and which remain trusted or outside scope.

Secondary measures:

- Requests, turns, available token counts, elapsed time and human intervention per verified completion.
- Verifier CPU/wall time, memory, proof attempts, feedback/retry cost and timeouts.
- Time to first meaningful counterexample, diagnosis/repair quality and repeated failure patterns.
- Preservation of required proofs/behavior through extension and optimization.
- Regressions, retention/transfer outcomes and discovery/update costs amortized over later tasks.
- Performance/resource changes on independent inputs, with JVM/hardware identity, warmup and repeated-run uncertainty recorded.

Keep property coverage and reasons for partial work diagnostic; counts of annotations, assertions or artificially split obligations are not success metrics. Report repeated-run variation and effect sizes once baseline measurements exist. No success percentage, proof-count target, speedup or sample-size claim is established by this definition.

Compare the same model, semantic contracts, allowed information, verifier/tool access and independently assessed tasks across static/unchanged OpenCode, experience reuse and retained-refinement arms. Include reset and equal-budget task-local search/repeated-sampling controls where relevant. Separate retained records/values, compact state, auxiliary parameters and harness artifacts as interventions. Charge inference, proof search, reference execution, evaluation, repair and retained-context overhead consistently.

Study **verification-tool availability** as a separate comparison if desired. Giving the verifier only to a learning arm would confound tool benefit with experience/harness benefit. Persistent improvement must be assessed on later independent work after immediate search stops. H8 interaction or H9 recovery claims require their own component/recovery controls.

## Feasibility gate and resource envelope

First pin a usable JDK/OpenJML/solver pair, inspect feature/library support and demonstrate a meaningful deterministic-core proof, its feasibility check, a behavioral comparison and rejection of a deliberately wrong candidate through the actual checker. Include an expected proof failure or contract/implementation counterexample showing the proof path is exercised. Separate installation/setup failure from an unproved or invalid implementation.

Start locally and CPU-only. Use the project's 16–24 GB VRAM/32–64 GB RAM assumptions only as an envelope; GPU access/training is unnecessary for this pilot. GitHub Copilot usage is team-monitored, with the provider target below USD 100/day and optional AWS infrastructure separately at USD 30/day or less. Initial bounded trials should allow one build at a time, at most 15 minutes/4 GiB heap per build, and at most five minutes/2 GiB heap per narrow proof/history check where the tool supports those limits. Log actual limits and solver resources. Queue capacity, history length, retry count and task-run step budgets are calibrated/frozen inputs, not promises of feasible full-system proof.

If the pinned verifier cannot support the meaningful core within the bounded trial, report the failed obligation/feature/dependency and a concrete next step or skip/shortfall. Do not relabel test-only evidence as the deductive case. A successful feasibility result enables task/evaluator calibration; it does not itself establish learner efficacy or full-system correctness.

## Dependability-case deliverables and readiness

The feasibility/baseline work should produce versioned domain claims/assumptions, state/API tables, obligation/property maps, candidate code and JML, independently derived reference/history generators, actual proof/feasibility/RAC/test commands and diagnostics, retained counterexamples, code/spec/input identities, cost/resource records and an independent assessment of evidence adequacy.

Before scoring the track: calibrate selected instances and incorrect controls; validate model/implementation observation agreement; freeze semantic contracts, toolchain/arithmetic/budget settings, starting snapshots and visibility; approve separate design-category criteria if used; demonstrate the mandatory proof-and-behavior success path; and document partial-result categories and unresolved boundaries. Current status is **narrow feasibility established, pending broader proofs and task calibration**; see the [scoped findings](feasibility.md).
