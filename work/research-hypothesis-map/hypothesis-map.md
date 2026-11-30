# Research hypothesis and experiment map

This map operationalizes [project H1–H9 and A1–A6](../../project.md), grounded in the [source register](sources.md) and [claim audit](claim-audit.md). The [focused evolutionary-search/harness-improvement review](evolutionary-harness-review.md) adds S19–S30 evidence and E1–E8 experiment refinements. It is an experiment-selection foundation. It contains no project performance findings.

## Thesis and scope

Experience, directed experimentation, and persistent changes to an agent's memory, models, and harness may improve **future** work and quality per complete resource cost. Individual mechanisms and interactions are open hypotheses. The practical target is a useful daily-working OpenCode prototype, Java-first software engineering and verifiable algorithm optimization, with other languages selected for stronger experimental fit.

## Operational vocabulary

| Term | Definition and observation |
| --- | --- |
| Durable learning | A retained change from earlier experience improves independent later tasks; test after immediate search stops, with frozen/no-learning and reset controls. |
| Parametric memory | Auxiliary model parameters encode experience or knowledge; record synthesis, update, query, capacity, and correction costs. S04 is a source example. |
| Compact state | A bounded-size generated/context state replaces prior prompt history; distinguish the state update from training its updater. S05 is a source example. |
| Episodic utility | Explicit stored trace/advice plus estimated outcome value; retain provenance, initialization, uncertainty, and update history. S06 is a source example. |
| World-model prediction | An action-conditioned estimate of environment transitions, separate from the tool's actual execution. Define observable state and error. |
| Planning value | Improvement in independently observed real outcomes or reduced real-execution cost attributable to lookahead; not latent prediction accuracy alone. |
| Routing | A decision about model, review, prediction, or execution resources conditioned on context; measure quality, latency, calibration, and full cost. |
| Task recursion | More refinement/search for the current task. It can improve the current answer without creating durable learning. S02 provides a mechanism. |
| Persistent harness learning | Retained prompts, policies, tools, skills, or improvement rules used on later tasks. S02's full-tree experience library is explicit artifact memory. |
| Compositional generalization | Familiar local procedures solve novel combinations, longer instances, or structurally related new domains. Measure end-to-end and local subtask success separately. S03 tests this and reports failure cases. |
| Operational self-awareness | Calibrated estimates of capability, uncertainty, resource state, and failures that improve decisions. It is not a claim about consciousness. |
| Learned option | A reusable temporally extended procedure with initiation/termination conditions and outcome estimates; a stored text recipe alone does not demonstrate option learning. S13 motivates this distinction. |

## Update locations and causal controls

| Location | Example | Frozen/simple comparison | Distinct costs and concerns |
| --- | --- | --- | --- |
| Generator parameters | SFT/RL within a compositional harness (S03) | Same generator before training, same harness | Rollout/data generation, gradients, forgetting, policy drift. |
| Auxiliary parameters | Memory oracle (S04), predictor adaptation (S11) | Frozen auxiliary or explicit retrieval/reference execution | Synthesis, update memory/latency, capacity, representation compatibility. |
| Explicit memory values | Utility estimates on trace records (S06) | Same records with relevance-only or recency-aware ranking | Reward attribution, coverage, stale values, storage growth. |
| Compact context state | Generated summary/state (S05) | Same model with bounded heuristic summary or ordinary compaction | Information loss, correction, generation latency; updater training is separate. |
| Harness artifacts | Lessons and adopted harness trees (S02) | Same task search without retained artifacts | Search/evaluation cost, overfitting, proxy judgments, artifact regressions. |

Do not combine these changes in a first comparison. “Frozen weights” leaves explicit memory and harness behavior plastic. Updating a harness or generator can invalidate a utility critic's stationary-reward assumptions (C08).

## Evaluation splits and accounting

- **Immediate search:** same current task, matched attempts and evaluator access; compare with equal-budget repeated sampling.
- **Retention:** later independent tasks in the same repository/domain, including previously useful knowledge and controlled changes.
- **Transfer:** held-out repositories, task families, task compositions, or structurally related domains. Hold external prior knowledge and episode ordering accountable.
- **Shift/recovery:** changed dependencies/tools/resource availability, with a stationary comparison and explicit fault injection.
- Keep assessment criteria and held-out answers outside adaptation feedback. Independent evaluation is an outcome boundary; “without online ground-truth feedback” does not mean “without final evaluation.”
- Report per-task/epoch success, correctness, intervention count, latency, and uncertainty. Solve-once cumulative rates alone cannot establish learning (C25).
- Count root/sub-model calls, retries, review, evaluation, simulation, synthesis, gradients/replay, storage, GPU time, and VM cost. Report both matched-budget effects and quality–cost curves, including amortization over future tasks.

## H1 — Experience-driven computation produces durable learning

- **Bounded claim:** For a specified task stream and external-data allowance, experience-directed replay/exploration/adaptation improves independent later outcomes more than equal-cost immediate inference.
- **Questions:** Which computation leaves useful retained state? How many future tasks amortize discovery cost? What transfers after drift or a reset?
- **Intervention:** Separately vary replay, search, simulation, or a retained update location from the table above.
- **Comparator:** Same OpenCode/model with equal-budget best-of/search, plus no retained updates and a shuffled-experience control.
- **Outcomes/cost:** Future-task success and verified gains per full learning-plus-execution cost; external versus generated data and its reuse counted separately.
- **Minimal falsifier:** Train/study on a short development stream, freeze adaptations, and evaluate later independent tasks. No advantage over sampling/shuffled experience or persistent net cost weakens the claim for that regime.
- **Confounds/failures:** More attempts, memorized answers, hidden extra data, evaluator changes, and benefit that disappears when search stops.
- **Independent transfer:** Held-out inputs/task families and a reset-state arm; repeated runs with uncertainty.
- **Evidence/gap:** S13 Research vision motivates experience/cost; S12 abstract supports evaluator search; S03 §§3–4 reports bounded transfer and non-transfer. No inspected source establishes the integrated online Java system.

## H2 — Small adaptive models can serve as effective memory

- **Bounded claim:** Within measured capacity and update budgets, an auxiliary memory model improves retained/corrected knowledge use relative to explicit retrieval or bounded summaries.
- **Questions:** Which facts/procedures belong in parameters versus explicit records? Where do capacity, horizon, and fact changes break retention? Does expert routing justify added cost?
- **Intervention:** Auxiliary SFT/LoRA/model merging separately from compact-state generation; selected hybrid storage only after component comparisons.
- **Comparator:** Same generator and experience with semantic retrieval, bounded summary/ordinary compaction, and no persistent memory.
- **Outcomes/cost:** Independent future-task success, fact/procedure recall and correction, older-task retention, update/query latency, storage and training cost.
- **Minimal falsifier:** A longitudinal task stream includes useful facts and later corrections; compare retention at matched complete cost. Worse correction/retention or no amortized advantage weakens the model-memory claim.
- **Confounds/failures:** Synthesis model adds reasoning, different context budgets, retrieval misconfiguration, forgetting in the auxiliary despite frozen executive, lossy compression.
- **Independent transfer:** New tasks using retained procedures, held-out questions, repository/version splits; corrected facts assessed from current authoritative state.
- **Evidence/gap:** S04 §§4.1–4.4 supplies parametric memory/merging; S05 §3.1 supplies a distinct compact-state mechanism. Neither guarantees arbitrary-horizon memory (C03–C06).

## H3 — Runtime RL improves use of experience

- **Bounded claim:** Outcome-updated memory/action policies outperform equal-information heuristic, supervised, or bandit alternatives on specified longitudinal workloads.
- **Questions:** Which choices benefit from learning? Can delayed/multi-memory credit be attributed? Can utility track changes rather than entrench early successes?
- **Intervention:** Explicit utility values or separately trained construction/retrieval policy; do not call every reward average full sequential TD control.
- **Comparator:** Relevance-only and relevance-plus-recency retrieval, success-only replay, contextual supervised/bandit predictor with the same feedback.
- **Outcomes/cost:** Future-task outcomes, retrieval usefulness, recovery, coverage, adaptation lag, calibration, complete update/feedback cost.
- **Minimal falsifier:** Supply successful/near-miss/noisy traces and change their utility through a controlled dependency shift. Failure to improve on relevance/recency or persistent selection lock-in weakens the claim.
- **Confounds/failures:** Shared success reward credited to all records, reward leakage, lucky traces, no updates to rarely selected memories, generator/harness drift.
- **Independent transfer:** Unseen tasks and separately assessed correctness; reset learned values while keeping the record bank to isolate the critic's effect.
- **Evidence/gap:** S06 §§4.2–4.4/Appendix A and §6; S07 abstract supports construction training. Agentic nonstationary convergence remains open; see C07–C11.

## H4 — World models improve planning and learning efficiency

- **Bounded claim:** On selected operations, action-conditioned predictions or simulations improve real decisions sufficiently to exceed their full overhead.
- **Questions:** Which state/readout and rollout horizon are useful? When is execution cheaper than prediction? Where do errors or hindsight-information requirements invalidate lookahead?
- **Intervention:** Frozen learned prediction, direct/reference execution, selective simulation; task-local prediction-only versus optimistic adaptation separately.
- **Comparator:** No lookahead and exact/resettable execution or symbolic/reference simulation where available.
- **Outcomes/cost:** Exact discrete-state agreement, action ranking, invalid-state rates, real task/plan success, calls/executions avoided, latency and compute.
- **Minimal falsifier:** Reset environments for alternative actions; compare model-ranked actions with real outcomes around branches/errors. Prediction cost without improved decisions, or systematic invalid actions, weakens the claim.
- **Confounds/failures:** Latent R² masks decision errors, rollout accumulation, planner exploits optimistic models, factual outcome leaks into pre-action tests.
- **Independent transfer:** Held-out operation sequences/environment shifts; real execution provides outcomes. Residual reuse gets only information available at its declared timing.
- **Evidence/gap:** S08/S09 abstracts motivate language execution simulation; S10 §3 bounds residual reuse; S11 §§3–5 separates objectives and resets. Their Java/JEPA bridge and small-model feasibility are unproven (C12–C16).

## H5 — Learned orchestration improves quality per cost

- **Bounded claim:** Calibrated local-first routing and selective cross-model review improve the attainable quality–cost/latency frontier relative to fixed policies.
- **Questions:** What predicts a need to escalate? Which review diversity catches genuine errors? How much hardware contention or model switching erases savings?
- **Intervention:** Routing/review decisions with measured feedback; update explicit policy/critic separately from model availability configuration.
- **Comparator:** Fixed frontier model, fixed local model, fixed confidence/complexity routing, and same-model review at matched call budgets.
- **Outcomes/cost:** Independently verified success, escalation/review correction rates, calibration, tail latency, complete local/provider/VM costs.
- **Minimal falsifier:** Evaluate a held-out task mix across routing thresholds/policies. No quality–cost-frontier improvement or expensive review without corrected outcomes weakens the claim.
- **Confounds/failures:** Self-confidence uncalibrated, correlated reviewers, different token budgets, local inference billed as free, active versus total MoE parameters confused.
- **Independent transfer:** Held-out repositories/models and errors unknown to the routing policy.
- **Evidence/gap:** S15 documents model switching and selected-model generation, not learned routing effectiveness; S08 shows why total residency matters. End-to-end routing benefit is an explicit project gap.

## H6 — Background discovery produces worthwhile improvements

- **Bounded claim:** Task-directed background code/algorithm search yields independently verified improvements with positive net value over an explicit future-work horizon.
- **Questions:** Which fitness signals track real usefulness? How should exploration be scheduled? Does behavioral diversity improve discoveries rather than merely archive size?
- **Intervention:** Evaluator-guided mutation/search and scheduling, keeping persistent harness updates separate initially.
- **Comparator:** Equal-cost repeated sampling, fixed search without archive/diversity, and no background study.
- **Outcomes/cost:** Correctness-constrained speed/resource gain, independent task success, useful discoveries per dollar/GPU hour, interactive tail latency and amortization.
- **Minimal falsifier:** Optimize a bounded Java algorithm with independent reference outputs and held-out workload timing. Gains failing correctness/generalization or disappearing after total study cost weaken the claim.
- **Confounds/failures:** Fitness gaming, benchmark overfit, JIT/warmup noise, novelty mistaken for utility, competing foreground/background resources.
- **Independent transfer:** Held-out inputs and workload shapes; repeat timings with runtime/hardware identity recorded.
- **Evidence/gap:** S12 §§2.3–2.6 supports evaluator code search. S19–S23 and S28 establish alternative search mechanisms; S20 is directly Java-relevant. E1–E5 distinguish diversity, routing, proxy evaluation, feedback, and profile-guided targeting. Reported efficiency is task/model/accounting-specific (C18, C29–C32); perpetual local background value remains open.

## H7 — Harness recursion yields transferable improvements

- **Bounded claim:** Retained harness artifacts/improvement policies improve later independent tasks beyond task-only refinement at matched complete cost.
- **Questions:** Which editable components transfer? How do proxy judgments compare with independent results? Does persistence improve task refinement or simply grow context?
- **Intervention:** Task recursion on/off crossed with retained harness learning on/off; start with prompts/skills/lessons before executable changes.
- **Comparator:** Static daily OpenCode, task-only refinement, and static/shuffled lessons with equal search budget.
- **Outcomes/cost:** Held-out task success, regressions, human intervention, improvement-stage calls, persistent-context overhead, discovery amortization.
- **Minimal falsifier:** Develop artifacts on one task stream, freeze them, then use them on new tasks/repositories. No advantage over task-only search or reproducible regressions weakens the claim.
- **Confounds/failures:** Public rubric access, task answer memorization, editing the evaluator, uncapped context, declaring stored lessons “successful” without evaluation.
- **Independent transfer:** Evaluation outside improvement feedback, new repositories and model configurations; specify supported update/recovery properties.
- **Evidence/gap:** S02 README and library/recursion/selection code establish actual mechanisms, not general Java/local-model success. Its published final selection pool excludes the base; E6 tests incumbent retention as a project adaptation. S24–S27/S29 distinguish learned coordination, executable edits, and structured persistent refinement; S30 supplies a reflective prompt-search comparator. S03 solver composition is another distinct intervention (C17, C33–C35).

## H8 — Composition produces positive interactions

- **Bounded claim:** Selected pairs of components or reusable procedures improve new task compositions beyond their individual effects and total overhead.
- **Questions:** Which components complement or interfere? Do learned decompositions transfer in length/strategy? Are subtask calls locally reliable?
- **Intervention:** Small factorial comparisons, e.g. memory × persistent harness lessons or task recursion × harness learning, plus explicit decomposition/reuse.
- **Comparator:** Each component alone, neither component, and simpler programmatic composition at comparable budgets.
- **Outcomes/cost:** End-to-end success, local subtask accuracy, transfer gap, complete cost, and interaction effect on a declared scale.
- **Minimal falsifier:** If `Y00,Y10,Y01,Y11` are success measures, test `I=Y11−Y10−Y01+Y00` with uncertainty, and inspect saturation. No positive interaction or worse joint cost weakens the superadditivity claim for that pair; a useful additive combination can still be valuable.
- **Confounds/failures:** Ceiling effects, different budgets, larger combined contexts, selection of already-solvable tasks, root-trajectory similarity without correct subcalls.
- **Independent transfer:** New combinations/longer tasks and structurally similar held-out domains, not just random instances from the same templates.
- **Evidence/gap:** S03 §§3.3, 4.1–4.3 tests transfer and explicitly identifies non-generalization. S21/S22 supply selected search ablations; S24 and S29 have bounded coordination/co-learning studies. E1–E8 refine useful interaction tests. The integrated memory/world/RL/recursion benefit remains a project proposal.

## H9 — Autonomic control sustains useful operation

- **Bounded claim:** Learning-enabled control improves successful recovery/configuration/resource allocation relative to a heuristic controller while preserving specified critical properties.
- **Questions:** What qualifies as each self-* behavior? Which actions need rules versus learning? Can capability/uncertainty estimates improve escalation and recovery?
- **Intervention:** Heuristic MAPE-K-style scaffold versus learned choices and separately learned reusable options; measurable self-assessment.
- **Comparator:** Fixed configuration/retry policy and instrumented heuristic controller with the same observations/resources.
- **Outcomes/cost:** Detection versus recovery latency, successful task completion after faults, human intervention, calibration, budget overruns and stated-invariant violations.
- **Minimal falsifier:** Controlled tool/dependency/resource failures with independent recovery outcomes. No recovery/efficiency gain, or recurrent property violations, weakens the claim.
- **Confounds/failures:** “Has a loop” substituted for behavior, impossible single-cycle targets, hidden manual recovery, learned control changes monitoring/evaluation.
- **Independent transfer:** New fault families and resource states; specific controller transitions may use executable references or formal checks with explicit assumptions.
- **Evidence/gap:** S13 OaK discovery cycle and S16 autonomic design patterns are distinct inspirations; S15 offers instrumentation/control surfaces, not effectiveness. S24 gives a learned-coordination mechanism and S26/S27 bounded persistence/evaluator-integrity evidence. E7–E8 test practical value; no universal verification claim follows (C19–C21, C33–C35).

## A1–A7 refinements and discriminating experiments

| ID / parent | Additional claim and question | Comparator and minimal discrimination | Outcomes, falsifier, and evidence gap |
| --- | --- | --- | --- |
| A1 / H2,H3 | Hybrid explicit+compressed/parametric memory has a useful capacity–cost region. At which horizon/diversity do corrections and retention improve? | Same generator with explicit retrieval, bounded state, parametric memory, and selected hybrid; hold experience and complete budget accountable. | Correction/retention and future-task success per total cost. Hybrid not exceeding best single component weakens the claim. S04/S05/S06 motivate distinct arms; integrated benefit untested. |
| A2 / H3 | Context/uncertainty/recency improve learned utility under drift. Can useful failure lessons survive noisy reward attribution? | Semantic retrieval, scalar reward average, contextual critic, and exploration-aware selection on matched near-miss traces and changed dependencies. | Retrieval usefulness, calibration, coverage, adaptation lag, future outcomes. No improvement over recency/relevance weakens it. S06 §6 states attribution gaps; inherited reflection values need testing (C11). |
| A3 / H4,H5 | Selective execution/reference/prediction/abstention beats universal simulation. Where should prediction be declined? | No lookahead, always-execute, always-predict, selective policy on resettable operations and discontinuities. | Real plan success and full cost; a fixed policy dominating the selective frontier weakens it. S10/S11 do not validate software selection. |
| A4 / H5,H6,H7 | Budget-aware study produces net value under foreground contention. When should study pause or rent compute? | No study, continuous, idle-only, budget-aware scheduling with the same discovery opportunities and resource accounting. | Future-task benefit after study stops, foreground tail latency, full spend, amortization horizon. Study cost/latency exceeding useful gains weakens it. Scheduling benefit has no inspected source result. |
| A5 / H7,H8 | Independent checks improve recursion transfer over proxy-only selection. Does persistence interact positively with task search? | Task recursion × persistent learning, then proxy-only versus independently checked candidate selection; final evaluation independent for every arm. | Transfer/regressions, correctness, interaction, discovery cost. No advantage or systematic evaluator overfit weakens it. S02 supports contrastive refinement; S03 gate uses scorers, a different setting. |
| A6 / H8,H9 | Learned reusable options and explicit controller properties improve recovery beyond a scaffold. Which options transfer? | Fixed retry, heuristic control, learned primitive choices, learned options under controlled failures. | Recovery success/time, resource use, option transfer, specified-property violations. No benefit beyond heuristic control weakens it. S13/S16 motivate architectures, not the proposed LM integration. |
| A7 / H4,H8 | Composed world models improve planning per unit cost beyond the best single predictor. Which compact representations and interfaces support reliable composition? | After A3 establishes prediction value, cross general predictor on/off with compact specialized predictor on/off under a fixed composition rule and matched budgets; test a jointly learned hierarchy separately. | Transition validity, action ranking, real task success, held-out transfer, full training/inference/planning cost and peak memory. No advantage over the best single predictor weakens the claim; assess interaction separately. S31 motivates hierarchy in visual domains; software composition and compact-model feasibility remain unproven (C02/C13). Residual reuse and OpTTA adaptation are separate follow-on interventions (S10/S11). |

These add finer discriminators rather than seven unrelated architectural requirements. A3 and A4 make cost/selection questions concrete; A5 separates evaluator access from final measurement; A6 operationalizes OaK rather than using it as a label; A7 isolates world-model composition from selective routing.

## Prioritized candidate experiments for a useful prototype

Priority is a research recommendation, not authorization to implement every candidate.

| Order / family | Hypotheses | Minimum useful integration | Prerequisites | Independent check and full-cost comparison |
| --- | --- | --- | --- | --- |
| 1 — Memory/utility | H1–H3, A1–A2 | Provenance-bearing lessons retrieved into OpenCode; first relevance-only versus outcome-aware ranking. | Domain task stream, outcome labels, persistent-record identity, reset controls. Add parametric memory only after this baseline. | New-task correctness/completion, changed-fact correction; count write/read/reward/update costs against ordinary compaction/retrieval. |
| 2 — Task/harness recursion | H6–H8, A5 | Bounded prompt/skill/lesson refinement around OpenCode, using S02's proposal/probe/composition and library ideas. | Independent evaluator and artifact versions; component and search-budget controls. | New repository tasks and correctness-constrained algorithm gains; equal-cost sampling/task-only controls and discovery amortization. |
| 3 — Routing/review | H5,H9 | Select local/provider/reviewer model using measurable context/uncertainty signals. | Local inference feasibility, complete call accounting, outcome calibration. | Held-out success and quality–cost curves versus fixed/heuristic routing; include switching and review overhead. |
| 4 — Selective lookahead | H4,H5,H8, A3,A7 | Small resettable execution predictor or exact/reference lookahead for selected operations; test composition after establishing single-predictor value. | Defined state oracle, operation timing, uncertainty and discontinuity cases; compatible state/action/subgoal interfaces for composition. | Real action/plan outcomes versus direct execution and the best single predictor; fixed-rule composition before learned routing; residual reuse only after representation/assumption tests; count all training/prediction/planning/adaptation costs and peak memory. |
| 5 — Background study | H1,H6,H7, A4 | Idle/budget-aware replay and search for reusable artifacts. | Earlier useful interventions, scheduling and foreground telemetry. | Transfer after study stops; include interactive latency, energy/GPU time, provider/VM costs. |
| 6 — Options/recovery | H8,H9, A6 | Reusable tested recovery procedures with monitored outcomes and small controller properties. | Fault injection, property definitions, episode/version provenance. | Held-out failure recovery and option transfer versus heuristics; count detection/action/evaluation overhead. |

Java offers JVM execution, repository maintenance, and bounded algorithms in one primary language; actual workloads/oracles are selected in the next work item. TypeScript is relevant for OpenCode extension experiments; Python can simplify execution-model probes; Rust can provide contrasting memory/runtime semantics. These are suitability arguments, not toolchain verification findings.

## OpenCode integration evidence and gaps

S15 documents server plugins, durable JSON storage, skill/tool/agent transforms, context/compaction hooks, keyed instruction entries, model switching on later requests, and experimental selected-model generation. Those surfaces plausibly support lessons, bounded context injection, review tools, and orchestration. The public event stream and session context offer telemetry inputs; exact billing and event coverage still need validation.

S02 already has an OpenCode substrate, but its benchmark installation modes and `plugin` conventions are pinned implementation details. Use current V2 documentation for future extension APIs and record installed version/plugin interaction behavior. Registry transforms alone do not implement learned per-request routing; update timing and session isolation are open design inputs.

Resource envelope: GPU 16–24 GB VRAM, modern CPU, RAM 32–64 GB; provider usage < USD 100/day and AWS ≤ USD 30/day as separate targets. Establish measured quantization/residency/context/update feasibility before selecting specialists; neither active MoE size nor “zero new parameters” establishes memory fit. No cloud resources, runtime experiments, or models were deployed for this map.

## Decisions enabled and remaining gaps

- Resolved reference identity: `harness-cg` is MIT CSAIL's work at arXiv:2611.28298; it is also the concept's linked neurosymbolic-harness paper.
- Keep Harness2 frozen-weight artifact learning and harness-cg model training/composition as separate mechanisms.
- Use full benchmark identities: legal LAB versus Lifelong Agent Bench; BigCodeBench function generation versus new longitudinal repository protocols.
- Prioritize explicit-memory/utility and bounded harness changes for daily usefulness; evaluate parametric memory and world-model training when prerequisites and cost evidence justify them.
- Next domain-selection work needs Java repository streams, independently checked bounded algorithms, transfer splits, and resettable operation probes.
- Next baseline-design work needs versioned OpenCode configurations, independent outcome assessment, cost accounting, comparison schedules, and uncertainty estimates.
- The focused second pass now covers the previously deferred evolutionary-search and harness-improvement references (S19–S30). It shortlists OpenEvolve/Shinka for pilot comparisons, LEVI allocation/diversity ideas, CodeEvolve Java targeting, and distinct Harness2/Prime/GEPA/EvoHarness improvement arms; see the review for tradeoffs and E1–E8.
- Deferred: broader memory/orchestration references, original IBM MAPE-K blueprint full text, local specialist feasibility, AWS regional prices, and definitive experiment thresholds. These are follow-up research inputs, not evidence that techniques fail.
