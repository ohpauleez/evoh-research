# pilot-v2 notebook and observed resource costs

## Records and compatibility

Active schemas are version 3, evolved explicitly from the archived definitions by
[schema_contracts.py](schema_contracts.py). Baseline bytes remain preserved; pilot-v1 history explicitly redacts unrelated host telemetry;
native VEK schema2 is a different namespace. No implicit upgrade or pooling. The archive is a
versioned generator input checked by hash; it is not an executable solver dependency.

Notebook records link hypothesis/question, protocol/configuration/recipient/task/start state,
bank/source lineage, selected memory content/hash/size/timing, retrieval scores, raw traces,
candidate/evaluator/exposure, reset/freeze and subsequent decision. Add evidence class
`smoke`, `pilot-development`, `pilot-confirmation` or `ecological`, actual network/limit modes,
protocol-freeze identity, stop reason and candidate checkpoint references. Synthetic examples are
explicitly marked and never experimental outcomes. Detailed events are retained, not replaced by prose.

Every notebook and physical cost event requires requests, aggregate steps, primary steps, turns, elapsed/CPU seconds, peak
RSS/storage bytes, input/output/cached/reasoning tokens, GPU seconds, energy joules, provider USD
and AWS USD. A measured absent phase may be zero; an unavailable measurement is **null with reason**,
not an omitted field or inferred zero. Requests/steps/prompts and provider-reported cost/Copilot
billing remain distinct. These counters do not require fabricating a full outgoing-request observer.

R/D injected episodes require bank/source/injected-byte provenance. Zero-overlap BM25 is an explicit
`no-match` with bank identity but no selected source/attachment; it is not silently discarded or
replaced by advice. A pre-injection setup failure permits missing injection only with failed-stage
evidence. N/S have no injected cross-task memory. Phase `smoke` uses N and source/recovery tasks;
phase `ecological` uses P and is never pooled with task arms. Final records reference operator
confirmation. Frozen probes cannot write state or feed outcomes to subsequent learners.

Real started smoke records use an applicable wall/steps-and-wall and network mode with a runtime
receipt; an early setup failure before the environment starts can explicitly remain not-applicable.
Ecological records may use `daily-unrestricted`, rather than falsely claiming pilot confinement or
limits. S includes a continuation receipt: fixed prompt hash/count, first/final candidate identities
and actual budget/failure reason if review could not run. No private first-candidate selection.
`interaction_blocked` is a distinct failure/stop reason; human prompt responses remain interventions.
Offline checkpoint grading/observer time is study evaluation cost and does not race live builds or
silently inflate the agent's wall clock. Source bank receipts name their larger acquisition envelope.

Run states remain consistent: running has no terminal outcome/end/diagnostic; passed requires exact
candidate, complete outcome and end; failed requires non-complete failure category/end/diagnostic;
interrupted requires its own outcome/end/diagnostic. Abrupt termination may leave running, never PASS.

## Pilot cost policy

Assessed notebooks are terminal: they cannot use `running`, and complete outcomes may stop by
submission or a step/wall cap. Setup-time `interaction_blocked` is a valid failure, not a fabricated
submission. Submitted/complete records identify the exact graded candidate. S receipts explicitly
state whether the first submission occurred; that event requires its candidate reference. The final
graded reference remains mandatory on submitted/complete S even when continuation is skipped for
exhaustion. A cap before the first submission can retain a final checkpoint without inventing a first
submission. Before-candidate setup failures may have no candidate. Where supplied, a run-manifest
join checks terminal outcome, episode and graded-candidate identity; no better-of-two selection.

The approved relaxation removes **acquisition-amortized matching from pilot decisions**, not measurement.
Log source acquisition, D construction/failures, retrieval/injection, task inference, compaction/retries,
tool execution, grading, qualification, storage and daily interventions. Steps/training/simulation/model
updates absent from this pilot remain explicit absent/zero only where justified. Costs can change with
protocol versions; retain all versions and do not pool differently budgeted comparisons.

Use the physical-study account: unique event IDs and allocation weights summing to one per account,
count reused source calibration once. Duplicate-charge and unknown-measurement checks remain. No
need to implement hypothetical counterfactual-deployment accounts or a break-even decision gate for
the pilot. The schema retains that account kind for future compatibility, never summed with actual
spend. Source-bank size/five-role horizon is an experimental description, not a claim of repayment.
S gets a bounded fixed-review continuation, not a cost grant derived from memory acquisition. Report actual resource
consumption and quality as separate coordinates, never a fabricated scalar or equal-dollar comparison.

## Budgets and availability

Copilot remains team-monitored; do not apply another provider's token prices. Before paid smoke or
study work, obtain dated remaining allowance/attestation toward provider **<USD100/day**. When unknown,
pause paid workloads. AWS **≤USD30/day** is independent; local serial execution first, no VM selected
or provisioned. Rented capacity requires current region/instance/OS/architecture rates and storage/
transfer/idle reserve plus stop evidence; old quotes are not current prices.

Record actual CPU/RAM/GPU availability and process-tree resource coverage; planned16–24GB VRAM is
not measured serving/training feasibility. Energy/provider backend checkpoint/seed may be unavailable.
No background learner runs here. Record concurrent foreground load and latency sample count; later
study scheduling must compare no-study/continuous/idle/budget-aware with measured contention.

F2 requires pinned jsonschema meta-schema/positive/negative tests and helper evidence. Structural JSON
parsing alone does not close it. Native runtime trace, path/network and evaluator qualification remain
separate gates even when every synthetic schema/example validates.
