---
slug: experimental-baseline-design
status: pending-plan
---

# Goal

Define a reproducible experimental foundation for incremental development of a useful daily-working OpenCode harness. Establish practical and controlled baseline comparisons, outcome measures, resource accounting, independent evaluation boundaries, and research-notebook requirements for the selected software-engineering and algorithm-optimization domains.

The foundation should distinguish immediate search improvements from retained learning on future tasks, and isolate component contributions before assessing selected interactions. Include comparisons against the unchanged daily-working OpenCode configuration and simpler approaches where appropriate. Capture complete costs, including local inference and updates, exploration, evaluation, provider usage, rented infrastructure, and interactive resource contention. Account separately for the model-provider target of less than USD 100 per day and the AWS spending target of USD 30 per day or less.

Use the approved hypotheses and additional candidate questions in `project.md` to guide evaluation design. Repeated-task solve-once metrics, unvalidated benchmark claims, and arbitrary numerical thresholds should not substitute for evidence of learning, transfer, correctness, or practical usefulness. The goal is an experiment framework and evidence standard, not commitment to every proposed mechanism.

# Instructions

## Inputs and dependencies

Use [project.md](../../project.md), the [updated concept](../../concept.md), the [hypothesis map](../research-hypothesis-map/hypothesis-map.md), and the [supplementary literature survey and experimental review](../../docs/lit-survey-and-experimental-review.md) as design inputs. Trace comparator and measurement choices to hypotheses and source records, retaining the review's inspection and retrieval limitations.

The [S66 DR Tulu 2/DR-Anything source note](../../references/papers/dr-tulu2-2026-12-01/README.md)
adds environment-construction and compact-specialist inputs. Distinguish an executable local task
environment from learned world-model prediction. If simulated experience is selected, compare
realistic distractors/task distributions and retriever/tool difficulty, and assess transfer on
independent real execution/live information where appropriate. Freeze corpus/seed/task identities;
generated answers/rubrics need independent outcome validation and cannot leak into final probes.

For a later specialist comparison, hold tools/scaffold and inference budgets fixed across the
starting policy, specialized policy and general model; separate task skill, fixed routing and learned
routing. Count corpus acquisition/indexing, question/rubric synthesis, construction-model and judge
calls, rollout/search/fetch execution, GPU updates, storage and serving. S66's search-credit savings
are not a complete training budget. Validate hardware, dependency/data versions and the unresolved
paper/card-versus-recipe domain order before any reproduction. This source adds no model-training
prerequisite to the first unchanged-OpenCode/experience-reuse milestone and selects no new model pool.

Include the user-approved supplementary [verified event-kernel case](../verified-event-kernel-feasibility/case.md) alongside the [current calibrated Java pilot](../initial-domain-selection/selection.md), with its own task-family outcomes and reporting. [verified-event-kernel-feasibility](../verified-event-kernel-feasibility/README.md) supplies the original narrow toolchain/core evidence. The completed [stateful calibration follow-up](../verified-event-kernel-stateful-calibration/README.md) supplies connected constructor/schedule/cancel/dispatch proofs, private storage/scalar observations, explicit owner-scoped API outcomes, exhaustion cases, nine negative and two positive control outcomes, and portable run-bound qualification. Small T01/T02 subsets are ready for empirical difficulty and final-evaluator calibration, not scored learning claims. Public wrapper/runner/controller proof gaps, independent final evaluators and empirical difficulty remain explicit boundaries; current mutations and histories are development data. Distinguish prerequisites for the selected scoring claims from separately scoped follow-on proof work.

For VEK, freeze public semantic contracts while allowing sound proof-supporting invariants/assertions; keep reference implementations and final assessment material evaluator-side. Use verified task completion jointly with independent behavior/regression checks, report scoped partial/tool-failure results, and preserve matched model/tool/info budgets across learning arms. Any comparison of verifier availability is separate from a comparison of retained learning. Specification-authoring/design tasks require a separate independent adequacy rubric.

Reuse the extracted [shared evidence primitives](../support/README.md) instead of introducing a fourth
bespoke runner. The VEK adapter supplies schema-2 sealed archives, compact candidate overlays,
logical tool-root identities, portable archive verification, optional live-tool equivalence and
explicit formatter/setup failure publication. Define adapters for repository and optimization
evaluators, a versioned schema and legacy migration policy; preserve raw logs when reducing storage.
Keep domain acceptance policy separate from process/provenance mechanics. Package historical runs
as byte-preserving archives with hashes rather than deleting manifest-referenced cache bytes.

Use the [VEK task-design boundary](../verified-event-kernel-stateful-calibration/task-design.md):
implementation/repair tasks freeze semantic class invariants/contracts and restrict editable files;
invariant synthesis is a distinct independently reviewed task category. Measure task difficulty with
fresh unchanged-model episodes before drawing ceiling/learning conclusions. Report active-history,
bounded-lifecycle and example-obligation coverage separately. Positive behavior-preserving controls
must be accepted as well as negative controls rejected. Distinguish invalid candidate behavior,
grader defects, compile errors, infrastructure/tool failures and timeouts; do not turn every test
error into a mutant kill. Candidate classpaths/source inventories must match the bytes actually proved.

## Staged baseline and experience-reuse design

Define the executable protocol for the first milestone: unchanged daily-working OpenCode on validated development tasks with independent outcomes, raw traces and complete resource records, followed by a bounded experience-reuse comparison. Select a feasible subset and progression rather than an immediate factorial study of every mechanism in the literature.

Specify the following initial comparison stages and the evidence needed to advance:

1. **Unchanged daily-working OpenCode.** Record the actual model/provider, prompts, tools, skills, compaction, permissions and configuration. Define how a controlled no-cross-task-experience condition relates to this practical comparator; document any existing persistence rather than calling an adapted configuration unchanged.
2. **Conventional experience retrieval.** Specify the stored unit, retrieval query, selection rule, context budget and injection timing.
3. **Structured procedural experience documents.** Compare with conventional retrieval using matched source experience and declared construction/injection budgets. Establish the document-only condition before adding more elaborate recall or eviction control.
4. **Selected outcome-aware or learned memory management.** After calibration, choose a bounded comparison with the simpler conditions and justify the feedback, heuristic, supervised or bandit comparators relevant to the learned decision. Learned control effectiveness and parameter-learning effectiveness are separate questions.

For every selected condition, specify allowed observations, experience provenance, outcomes available for adaptation, model/tool/information and attempt budgets, persistence/reset rules, update timing and complete cost. Distinguish gradient-updated auxiliary parameters, native dynamic memory state with frozen learned weights, compact generated/context state, explicit stores, and retained harness artifacts. Parametric/native-memory deployment follows measured feasibility and a separately specified comparison; listing a mechanism here does not authorize its implementation.

Decide whether each experiment uses a **fixed experience bank** or **closed-loop accumulation of each arm's own experience**. In the fixed-bank comparison, hold source experience constant to isolate representation/access choices. In closed-loop comparisons, divergence in generated experience is part of the treatment; record it and do not describe the arms as receiving identical experience. Count experience acquisition and construction costs, including failed attempts and reflection calls.

## Diagnostic conditions and longitudinal protocol

Choose bounded development diagnostics that can distinguish retrieval, representation, applicability and memory-governance failures:

- Oracle-selected related experience versus ordinary retrieval, without exposing final answers or final-grader feedback to the solver.
- Relevant-looking experience that prescribes a different procedure, alongside genuinely useful experience.
- Stale experience after a controlled API, dependency or semantic change.
- Memory reset and frozen-memory controls, specifying exactly which learned values, records, native states or artifacts are reset or frozen.

Record which diagnostics are included, deferred or infeasible and why. Their outcomes guide development, not independent final performance claims. Retrieval accuracy alone is insufficient; report independently assessed task outcomes and costs.

Define task order and counterbalancing subject to semantic dependencies; exact intervening-task/delay schedules; memory-write and adaptation timing; feedback visibility; retention and changed-fact probe timing; repeated-run schedules; and evaluation after discovery/adaptation stops. A frozen probe must not update state subsequently used by the learner. Specify whether episode-start code snapshots are fixed or depend on earlier edits; starting states must not silently vary with an arm's prior success.

Use the existing Gson/Jackson retention and changed-fact probes as inputs. Consider similar-looking tasks requiring different procedures and earlier-task probes after later experience. Establish difficulty independently of treatment results, preserve the easy cost-oriented versus hard solve-rate distinction, and retain excluded J03 and PIT semantic/triviality curation as explicit readiness issues. New task variants, sequences or evaluators need versioned identities and calibration evidence; prior calibration results apply to their recorded versions.

For each recipient configuration, establish its own no-cross-task-memory comparator and report recipient-model and difficulty strata where the calibrated sample supports them. Include equal-budget repeated sampling/search where needed to attribute gains, and separate available-solution coverage from outcomes achieved by the deployable selector. Assessment must capture both newly solved cases and previously solved cases broken by memory. When parameter adaptation is later studied, include fresh-learning probes after substantial use and separate replay capacity, update-to-experience ratio and update schedule.

## Independent assessment and uncertainty

Define development, retention/transfer and final assessment boundaries, solver/evaluator isolation, and permitted feedback for every phase. Retention/transfer probes repeatedly used to select policies become development material. Track exposure counts and selection decisions even when evaluator labels and implementation are hidden, and reserve separate final assessment material. Current VEK qualification histories/mutations and Java calibration checks are development evidence.

Specify primary outcomes, the unit of analysis, paired comparisons where appropriate, and uncertainty estimates that account for dependence among repeated runs of the same task and tasks from the same repository. Choose repetitions and any power/precision targets after empirical difficulty calibration; pilot task counts do not guarantee detectability of a small effect, and a two-repository pilot cannot establish broad population-level repository transfer. Report effect sizes, beneficial transfer, regressions, failures and scoped inconclusive findings separately. Predeclare or clearly label exploratory strata and multiple comparisons.

Assess correctness and verified task completion independently of timing, cost and proxy scores. Distinguish infrastructure/tool failures from semantic failures under a declared scoring policy. Preserve fixed evaluator/specification identities and scope proof evidence to the properties and implementation actually checked.

## Notebook and complete-cost records

Define a versioned notebook/record schema linking question, hypothesis, protocol, configuration, task/start-state identity, experience provenance, raw trace, observations, assessment and subsequent decision. Include:

- Recipient model/provider and harness configuration, random seeds where controllable, task family, independently calibrated difficulty, order and replicate identity.
- Memory-bank, procedural-document, native-state or artifact version; source trace identity; construction method/cost; and what persists or resets.
- Retrieval candidates and selection, injected content identity/size/timing, recall/eviction events, and the receiving agent state or trigger used for those decisions.
- Parameter/state/value/artifact updates, their timing and feedback provenance, plus pause/freeze and probe boundaries.
- Evaluator versions, exposures, permitted feedback, selection decisions and separation of development from final assessment.
- Independent completion/regression outcomes, tool/infrastructure failures, human intervention, requests/turns/available tokens, elapsed and tail latency, local resource use, storage, acquisition/construction/query/update/evaluation costs, and separately accounted provider/AWS usage. Mark unavailable measurements explicitly; do not infer per-token Copilot billing.

Declare the future-work horizon and workload mix over which discovery and adaptation costs are amortized. Report observed break-even or failure to repay within that horizon, with quality and cost outcomes separate. Include failed proposals, routing/review, replay/training, evaluation and foreground contention. Where hardware or billing measurements are unavailable, retain observed units and explicit unknowns rather than a fabricated total.

## Later comparisons and design handoff

Identify prerequisites for later routing/review, world-model and harness-recursion comparisons. Routing should consider supervised contextual and bandit alternatives; review should distinguish independently produced assessments from interactive debate. World-model studies should compare short rollouts and decision-relevant targets with direct/reference execution. Harness studies should distinguish research-archive retention from active-incumbent promotion and assess transferred artifacts after discovery stops. These are staged design inputs, not commitments to implement each mechanism in the first milestone.

The baseline-design deliverable must identify selected initial arms, deferred comparisons with reasons, task/probe/order schedules, persistence and information boundaries, evaluator isolation and remaining calibration work, notebook/cost schema, uncertainty/repetition rationale, acceptance/stop criteria and the next executable milestone. Tie each chosen comparison to H1–H9/A1–A7 or existing E1–E8 without creating new hypothesis identifiers merely to restate these refinements. This work item remains `pending-plan` until its execution plan is prepared and reviewed.

# Results

# Assessment
