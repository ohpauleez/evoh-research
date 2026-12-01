# Task boundary and difficulty protocol

The recorded calibration is a development result, not a scored agent task or a measured learning
effect. Do not infer difficulty from the authoring session's elapsed time or number of retries.

## T01 implementation lane

Freeze the representation/semantic class invariants, normal/exceptional public contracts, arithmetic
modes, scalar observation boundary and field privacy. Give these to the solver as legitimate
requirements. Supply a canonical incomplete implementation independent of any previous agent's
success. Editable implementation is `src/StateKernel.java` only; no `.jml` shadow files, wrapper,
grader, reference, build, runner or policy edits. Loop invariants/assertions and sound proof support
may be authored, but may not replace or weaken frozen obligations or add assume/skipesc/axioms.
The guard freezes every declaration-level JML block, including separate preconditions, nullness and
purity modifiers, plus Java declaration signatures. Only the closed block-form loop/assertion support
lane is editable; new line-JML or Java annotation modifiers require a separately reviewed task version.
This conservative surface check is not a general JML equivalence prover.

`python3 qualify.py check-candidate DIRECTORY` enforces file/inventory and semantic-surface equality
for this lane. It is an edit check, not verified completion: the accepted candidate bytes must then
be passed to the fixed ESC, feasibility and independent behavioral evaluators. Compile the exact
approved file inventory in fresh solver/evaluator views. Reference/fixed code and final suites remain
private. Calibration wrapper mutations intentionally test the adapter; they do not expand solver edits.

## T01 invariant-synthesis/design lane

This is a distinct task category and difficulty stratum. State the mandatory behavioral properties
independently of the candidate's annotations, freeze abstract semantic obligations, and independently
review the adequacy of proposed representation invariants. A successful proof of a weakened candidate
specification is not success. Do not enable this lane by disabling the implementation-lane guard.
It needs its own rubric, starting snapshots and calibration before any scored comparison.

T02 repair tasks use frozen semantic contracts and calibrated fault endpoints. T03 requirement changes
are explicitly approved/versioned extensions. T04 must specify a representation-independent refinement
relation: a fixed reversal of identical resource indices is observationally equivalent under opaque
handles, while arbitrary wear/allocation policies may change exhaustion. Positive controls must be
accepted, rather than requiring every syntactic change to be rejected.

## Empirical difficulty and comparison

Baseline design selects a bounded subset and runs fresh unchanged-model episodes with the same
semantic requirements, tools, information and budgets. Record verified completion, independently
correct/partially proved outcomes, time, requests, proof attempts, interventions and failure type.
Prespecify a small initial repetition count after operational feasibility; estimate uncertainty at
task level and do not call repeated histories independent tasks. Select difficulty using development
data before treatment evaluation. Retain easy efficiency tasks separately from harder solve-rate tasks.
Do not silently expand a task after observing treatment results. Equal-budget repeated sampling and
reset-memory controls are required before attributing an improvement to retained experience.
