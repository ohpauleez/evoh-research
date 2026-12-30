# Research hypothesis and experiment map

This map operationalizes [project H1–H9 and A1–A7](../../project.md), grounded in the [source register](sources.md) and [claim audit](claim-audit.md). The [focused evolutionary-search/harness-improvement review](evolutionary-harness-review.md) adds S19–S30 evidence and E1–E8 experiment refinements. The [2026-12-01 supplementary review](../../docs/lit-survey-and-experimental-review.md) adds S32–S65 inspection records, stronger memory comparators and transfer/interference/evaluation distinctions; its dated S66 addendum introduces DR Tulu 2/DR-Anything and its dated S74 addendum integrates Freehand's minimalist model-directed harness comparators. It is an experiment-selection foundation. It contains no project performance findings; source inspection and archival gaps remain explicit.

## Thesis and scope

Experience, directed experimentation, and persistent changes to an agent's memory, models, and harness may improve **future** work and quality per complete resource cost. Individual mechanisms and interactions are open hypotheses. The practical target is a useful daily-working OpenCode prototype, Java-first software engineering and verifiable algorithm optimization, with other languages selected for stronger experimental fit.

## Operational vocabulary

| Term | Definition and observation |
| --- | --- |
| Durable learning | A retained change from earlier experience improves independent later tasks; test after immediate search stops, with frozen/no-learning and reset controls. |
| Parametric memory | Auxiliary model parameters encode experience or knowledge; record synthesis, update, query, capacity, and correction costs. S04 is a source example. |
| Native dynamic memory state | Persistent model-internal state changes through forward computation while learned weights remain frozen; record state identity, update/readout, reset and capacity separately. S52 is a source example. |
| Compact state | A bounded-size generated/context state replaces prior prompt history; distinguish the state update from training its updater. S05 is a source example. |
| Structured procedural memory | Provenance-bearing experience documents or lessons encode reusable procedures; representation, retrieval, injection and curation are distinct interventions. S32/S38/S39 provide comparators. |
| Learning capacity / plasticity | Ability to acquire new information after earlier adaptation; measure fresh-learning rate separately from retention of earlier capability. S36/S37 motivate this distinction. |
| Memory-induced regression | A case succeeds without the memory intervention and fails with it under a declared paired protocol; report separately from newly solved cases and aggregate transfer. Calibrate baseline difficulty independently. |
| Episodic utility | Explicit stored trace/advice plus estimated outcome value; retain provenance, initialization, uncertainty, and update history. S06 is a source example. |
| World-model prediction | An action-conditioned estimate of environment transitions, separate from the tool's actual execution. Define observable state and error. |
| Executable training environment | A controlled task/tool implementation supports rollouts by direct execution rather than a learned transition prediction. S66's local corpus/retriever is an example, with external documents and construction costs still counted. |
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
| Native dynamic memory state | Forward-updated internal memory (S52) | Same integrated model with declared reset/frozen-state control and explicit-store comparator where feasible | State growth/capacity, compression, correction, reset semantics, integration and read/write costs; learned-weight training is separate. |
| Explicit memory values | Utility estimates on trace records (S06) | Same records with relevance-only or recency-aware ranking | Reward attribution, coverage, stale values, storage growth. |
| Compact context state | Generated summary/state (S05) | Same model with bounded heuristic summary or ordinary compaction | Information loss, correction, generation latency; updater training is separate. |
| Harness artifacts | Lessons and adopted harness trees (S02) | Same task search without retained artifacts | Search/evaluation cost, overfitting, proxy judgments, artifact regressions. |

Do not combine these changes in a first comparison. “Frozen weights” leaves explicit memory and harness behavior plastic. Updating a harness or generator can invalidate a utility critic's stationary-reward assumptions (C08).

Separate fixed-bank studies, where matched source experience isolates representation/access choices, from closed-loop accumulation, where each arm's own actions and outcomes change its future experience. Record that divergence as part of the treatment. Research-archive membership and active-incumbent selection are separate decisions: a non-improving candidate may remain a search stepping stone without being deployed (S41/S42).

## Evaluation splits and accounting

- **Immediate search:** same current task, matched attempts and evaluator access; compare with equal-budget repeated sampling.
- **Retention:** later independent tasks in the same repository/domain, including previously useful knowledge and controlled changes.
- **Transfer:** held-out repositories, task families, task compositions, or structurally related domains. Hold external prior knowledge and episode ordering accountable.
- **Shift/recovery:** changed dependencies/tools/resource availability, with a stationary comparison and explicit fault injection.
- **Fresh learning after adaptation:** test acquisition of new information after substantial use, with meaningful fresh/reset controls where feasible. Retention alone does not establish preserved plasticity (S36/S37).
- Counterbalance task-family order subject to declared semantic dependencies. Include partial applicability, procedural mismatch and stale-memory diagnostics on development material (S33–S35); oracle selection chooses related experience, not a final answer.
- Keep assessment criteria and held-out answers outside adaptation feedback. Independent evaluation is an outcome boundary; “without online ground-truth feedback” does not mean “without final evaluation.”
- Report per-task/epoch success, correctness, intervention count, latency, and uncertainty. Solve-once cumulative rates alone cannot establish learning (C25).
- Separate newly solved cases from memory-induced regressions, and report recipient-model and independently calibrated difficulty strata where supported. Specify paired comparisons and dependence among repeated task runs and repository-related tasks; choose precision/repetitions after calibration rather than treating pilot counts as power guarantees.
- Record evaluator identity, query/exposure counts and which feedback affects selection. Repeatedly queried selection/probe suites become development evidence even with hidden labels; ordinary repeated tests are not a proved reusable-holdout method (S49/S50). Track independent outcomes versus proxy-optimization intensity (S51).
- Count root/sub-model calls, retries, review, evaluation, simulation, synthesis, gradients/replay, storage, GPU time, and VM cost. Report both matched-budget effects and quality–cost curves, including amortization over future tasks.

## H1 — Experience-driven computation produces durable learning

- **Bounded claim:** For a specified task stream and external-data allowance, experience-directed replay/exploration/adaptation improves independent later outcomes more than equal-cost immediate inference.
- **Questions:** Which computation leaves useful retained state? How many future tasks amortize discovery cost? What transfers after drift or a reset? Does prolonged adaptation preserve fresh-learning ability, and how do replay capacity and update intensity affect it?
- **Intervention:** Separately vary replay, search, simulation, or a retained update location from the table above.
- **Comparator:** Same OpenCode/model with equal-budget best-of/search, plus no retained updates and a shuffled-experience control.
- **Outcomes/cost:** Future-task success and verified gains per full learning-plus-execution cost; external versus generated data and its reuse counted separately.
- **Minimal falsifier:** Train/study on a short development stream, freeze adaptations, and evaluate later independent tasks. No advantage over sampling/shuffled experience or persistent net cost weakens the claim for that regime.
- **Confounds/failures:** More attempts, memorized answers, hidden extra data, evaluator changes, and benefit that disappears when search stops.
- **Independent transfer:** Held-out inputs/task families and a reset-state arm; repeated runs with uncertainty.
- **Evidence/gap:** S13 Research vision motivates experience/cost; S12 supports evaluator search; S03 §§3–4 reports bounded transfer and non-transfer. S43 motivates sampling controls, S36/S37 plasticity/primacy probes and S58 separate replay-capacity/ratio comparisons. None establishes the integrated online Java system.
- **S66 addition:** direct-RL tool-use learning in locally served research environments supplies a retained-parameter-skill example and sim/live comparator. Hold external data, task construction, training and later inference budgets explicit; this does not establish this project's fixed-data/equal-compute H1 effect or lifelong adaptation.

## H2 — Small adaptive models can serve as effective memory

- **Bounded claim:** Within measured capacity and update budgets, an adaptive memory model improves retained/corrected knowledge use relative to explicit retrieval or bounded summaries; gradient-updated parameters and native persistent state are separate conditions.
- **Questions:** Which facts/procedures belong in parameters, native states or explicit records? Where do capacity, horizon, and fact changes break retention? Does expert routing justify added cost? When does correctly retrieved memory harm a particular recipient or harder case?
- **Intervention:** Auxiliary SFT/LoRA/model merging, native dynamic-state updates, and compact-context generation separately; selected hybrid storage only after component comparisons and measured integration feasibility.
- **Comparator:** Same generator and fixed source experience with no cross-task memory, semantic retrieval, structured procedural documents and bounded summary/ordinary compaction. Closed-loop accumulation is a separate protocol.
- **Outcomes/cost:** Independent future-task success, beneficial reuse versus memory-induced regressions, fact/procedure recall and correction, older-task retention, construction/update/query latency, storage and training cost.
- **Minimal falsifier:** A longitudinal task stream includes useful facts and later corrections; compare retention at matched complete cost. Worse correction/retention or no amortized advantage weakens the model-memory claim.
- **Confounds/failures:** Synthesis model adds reasoning, different context budgets, retrieval misconfiguration, forgetting in the auxiliary despite frozen executive, lossy compression, retrieval dilution, partial applicability and recipient-dependent interference.
- **Independent transfer:** New tasks using retained procedures, held-out questions, repository/version splits; corrected facts assessed from current authoritative state.
- **Evidence/gap:** S04 supplies parametric memory/merging, S05 compact-context consolidation and S52 a distinct native-state mechanism. S32 motivates structured-document/lifecycle comparisons but its solve-rate contrast is nonsignificant; S33–S35 motivate transfer/interference controls. S38/S39 provide non-parametric reuse baselines. S56/S57 are architectural memory leads, not established drop-in auxiliary services. Arbitrary-horizon memory and Java transfer remain unproven (C03–C06).
- **S74 addition:** model-managed working-context editing via an editable native-schema `transcript.json` supplies a strong within-episode context comparator alongside fixed-threshold auto-compaction (reducing long-horizon input cost without altering accuracy in S74's controlled ablations). Keep within-episode context pruning distinct from cross-task persistent memory and parametric retention.

## H3 — Runtime RL improves use of experience

- **Bounded claim:** Outcome-updated memory/action policies outperform equal-information heuristic, supervised, or bandit alternatives on specified longitudinal workloads.
- **Questions:** Which choices benefit from learning? Can delayed/multi-memory credit be attributed? Can utility track changes rather than entrench early successes? How do replay capacity, update-to-experience ratio, timing and partial applicability affect lock-in?
- **Intervention:** Explicit utility values or separately trained construction/retrieval policy; do not call every reward average full sequential TD control.
- **Comparator:** Relevance-only and relevance-plus-recency retrieval, structured-document-only memory, success-only replay, and contextual supervised/bandit predictor with the same feedback; hold representation fixed when attributing a policy effect.
- **Outcomes/cost:** Future-task outcomes, retrieval usefulness, recovery, coverage, adaptation lag, calibration, complete update/feedback cost.
- **Minimal falsifier:** Supply successful/near-miss/noisy traces and change their utility through a controlled dependency shift. Failure to improve on relevance/recency or persistent selection lock-in weakens the claim.
- **Confounds/failures:** Shared success reward credited to all records, reward leakage, lucky traces, no updates to rarely selected memories, generator/harness drift.
- **Independent transfer:** Unseen tasks and separately assessed correctness; reset learned values while keeping the record bank to isolate the critic's effect.
- **Evidence/gap:** S06 §§4.2–4.4/Appendix A and §6; S07 abstract supports construction training. S32–S35 distinguish lifecycle/applicability from mere relevance; S37/S58 motivate early-experience and replay controls. Agentic nonstationary convergence remains open; see C07–C11.

## H4 — World models improve planning and learning efficiency

- **Bounded claim:** On selected operations, action-conditioned predictions or simulations improve real decisions sufficiently to exceed their full overhead.
- **Questions:** Which state/readout and rollout horizon are useful? Can compact decision-relevant targets beat full-state reconstruction? When is execution cheaper than prediction? Where do errors or hindsight-information requirements invalidate lookahead?
- **Intervention:** Frozen learned prediction, direct/reference execution, selective simulation; short versus longer rollouts and decision-relevant versus full-state targets; task-local prediction-only versus optimistic adaptation separately.
- **Comparator:** No lookahead and exact/resettable execution or symbolic/reference simulation where available.
- **Outcomes/cost:** Exact discrete-state agreement, action ranking, invalid-state rates, real task/plan success, calls/executions avoided, latency and compute.
- **Minimal falsifier:** Reset environments for alternative actions; compare model-ranked actions with real outcomes around branches/errors. Prediction cost without improved decisions, or systematic invalid actions, weakens the claim.
- **Confounds/failures:** Latent R² masks decision errors, rollout accumulation, planner exploits optimistic models, factual outcome leaks into pre-action tests.
- **Independent transfer:** Held-out operation sequences/environment shifts; real execution provides outcomes. Residual reuse gets only information available at its declared timing.
- **Evidence/gap:** S08/S09 abstracts motivate language execution simulation; S10 §3 bounds residual reuse; S11 §§3–5 separates objectives and resets. S44 motivates short rollouts; S45 defines planning-relative value equivalence. S54's compact demonstrations and S55's compiled artifacts do not establish online software-transition models. Java/JEPA integration and small-model feasibility remain unproven (C12–C16).
- **S66 addition:** use exact locally served environments as direct/reference execution comparators and vary realism/distractors independently. DR-Anything does not train a world-model predictor; its search-transfer results are not learned-lookahead evidence.

## H5 — Learned orchestration improves quality per cost

- **Bounded claim:** Calibrated local-first routing and selective cross-model review improve the attainable quality–cost/latency frontier relative to fixed policies.
- **Questions:** What predicts a need to escalate? Which review diversity catches genuine errors? How much hardware contention or model switching erases savings?
- **Intervention:** Routing/review decisions with measured feedback; update explicit policy/critic separately from model availability configuration.
- **Comparator:** Fixed frontier model, fixed local model, fixed confidence/complexity routing, supervised contextual routing and bandits; same-model versus cross-model review and independent review/candidate selection versus interactive debate at matched budgets.
- **Outcomes/cost:** Independently verified success, escalation/review correction rates, calibration, tail latency, complete local/provider/VM costs.
- **Minimal falsifier:** Evaluate a held-out task mix across routing thresholds/policies. No quality–cost-frontier improvement or expensive review without corrected outcomes weakens the claim.
- **Confounds/failures:** Self-confidence uncalibrated, correlated reviewers, different token budgets, local inference billed as free, active versus total MoE parameters confused.
- **Independent transfer:** Held-out repositories/models and errors unknown to the routing policy.
- **Evidence/gap:** S15 documents model switching and selected-model generation, not learned routing effectiveness; S08 shows why total residency matters. S46 provides a supervised-routing comparator, S47 motivates independent-ensemble controls, and S32 shows memory value can depend on recipient configuration. End-to-end Java routing/review benefit remains a project gap.
- **S66 addition:** candidate compact research specialist, compared with its starting policy and a general model under the same tool/scaffold and declared inference budgets. Establish component usefulness and fixed routing before learned routing. A larger offline judge/construction model is not evidence of learned inference-time orchestration; policy inference, RL training and co-residency are separate feasibility questions.
- **S74 addition:** S74 documents a statistically confirmed capability × harness reversal (+11.0 pp pooled DiD on Terminal-Bench 4): structured first-party presets help lower-tier models ("crutch") yet degrade frontier models ("cage") relative to a minimal descriptive shell/context/meter loop. Local-first routing must evaluate model-tier-matched harnesses rather than assuming one fixed scaffold is optimal across weak local models and escalated frontier providers.

## H6 — Background discovery produces worthwhile improvements

- **Bounded claim:** Task-directed background code/algorithm search yields independently verified improvements with positive net value over an explicit future-work horizon.
- **Questions:** Which fitness signals track real usefulness? How should exploration be scheduled? Does behavioral diversity improve discoveries rather than merely archive size?
- **Intervention:** Evaluator-guided mutation/search and scheduling, keeping persistent harness updates separate initially.
- **Comparator:** Equal-cost repeated sampling, fixed search without archive/diversity, and no background study.
- **Outcomes/cost:** Correctness-constrained speed/resource gain, independent task success, useful discoveries per dollar/GPU hour, interactive tail latency and amortization.
- **Minimal falsifier:** Optimize a bounded Java algorithm with independent reference outputs and held-out workload timing. Gains failing correctness/generalization or disappearing after total study cost weaken the claim.
- **Confounds/failures:** Fitness gaming, benchmark overfit, JIT/warmup noise, novelty mistaken for utility, competing foreground/background resources.
- **Independent transfer:** Held-out inputs and workload shapes; repeat timings with runtime/hardware identity recorded.
- **Evidence/gap:** S12 §§2.3–2.6 supports evaluator code search. S19–S23 and S28 establish alternative search mechanisms; S20 is directly Java-relevant. E1–E5 distinguish diversity, routing, proxy evaluation, feedback, and profile-guided targeting. S43 supplies sampling controls, S49–S51 evaluator/selection limits and S59 a value-of-computation formulation. Reported efficiency is task/model/accounting-specific (C18, C29–C32); sustained local background value remains open.

## H7 — Harness recursion yields transferable improvements

- **Bounded claim:** Retained harness artifacts/improvement policies improve later independent tasks beyond task-only refinement at matched complete cost.
- **Questions:** Which editable components transfer? How do proxy judgments compare with independent results? Does persistence improve task refinement or simply grow context? When do archive stepping stones help even though they should not replace the active incumbent?
- **Intervention:** Task recursion on/off crossed with retained harness learning on/off; start with prompts/skills/lessons before executable changes. Separately vary archive retention/parent selection and active-incumbent promotion.
- **Comparator:** Static daily OpenCode, a minimalist model-directed harness baseline (descriptive runtime prompt, self-timed shell, editable context and status meter, as in S74), task-only refinement, and static/shuffled lessons with equal search budget.
- **Outcomes/cost:** Held-out task success, regressions, human intervention, improvement-stage calls, persistent-context overhead, discovery amortization.
- **Minimal falsifier:** Develop artifacts on one task stream, freeze them, then use them on new tasks/repositories. No advantage over task-only search or minimalist/static comparators, or reproducible regressions, weakens the claim.
- **Confounds/failures:** Public rubric access, task answer memorization, editing the evaluator, uncapped context, declaring stored lessons “successful” without evaluation, and mistaking gains over a bloated static preset for irreducible harness value on frontier models.
- **Independent transfer:** Evaluation outside improvement feedback, new repositories and model configurations (separating lower-tier/local and frontier recipients); specify supported update/recovery properties.
- **Evidence/gap:** S02 README and library/recursion/selection code establish actual mechanisms, not general Java/local-model success. Its published final selection pool excludes the base; E6 tests incumbent retention as a project adaptation. S24–S27/S29 distinguish learned coordination, executable edits, and structured persistent refinement; S30 supplies a reflective prompt-search comparator. S41/S42 motivate archive stepping stones and artifact transfer, S48 feedback-aware reflection controls, and S49–S51 exposure/proxy accounting. S03 solver composition remains distinct (C17, C33–C35); artifact transfer does not establish improvement of the outer search procedure.
- **S74 addition:** adds a mandatory minimalist model-directed comparator and motivates permitting **subtractive/pruning edits** (removing workflow rules, preset tool wrappers or fixed timeouts) alongside additive artifact evolution, stratified across weaker local and frontier recipient models. S74's OpenCode comparison targets `1.19.0` on single-episode tasks; OpenCode V2 parity and cross-task durable Java learning remain open project measurements.

## H8 — Composition produces positive interactions

- **Bounded claim:** Selected pairs of components or reusable procedures improve new task compositions beyond their individual effects and total overhead.
- **Questions:** Which components complement or interfere? Do learned decompositions transfer in length/strategy? Are subtask calls locally reliable?
- **Intervention:** Small factorial comparisons, e.g. memory × persistent harness lessons or task recursion × harness learning, plus explicit decomposition/reuse.
- **Comparator:** Each component alone, neither component, and simpler programmatic composition at comparable budgets.
- **Outcomes/cost:** End-to-end success, local subtask accuracy, transfer gap, complete cost, and interaction effect on a declared scale.
- **Minimal falsifier:** If `Y00,Y10,Y01,Y11` are success measures, test `I=Y11−Y10−Y01+Y00` with uncertainty, and inspect saturation. No positive interaction or worse joint cost weakens the superadditivity claim for that pair; a useful additive combination can still be valuable.
- **Confounds/failures:** Ceiling effects, different budgets, larger combined contexts, selection of already-solvable tasks, root-trajectory similarity without correct subcalls.
- **Independent transfer:** New combinations/longer tasks and structurally similar held-out domains, not just random instances from the same templates.
- **Evidence/gap:** S03 §§3.3, 4.1–4.3 tests transfer and explicitly identifies non-generalization. S21/S22 supply selected search ablations; S24 and S29 have bounded coordination/co-learning studies. S45/S60 inform planning and option interfaces, while S33 shows memory components can interfere. E1–E8 refine useful interaction tests. The integrated memory/world/RL/recursion benefit remains a project proposal.
- **S66 addition:** sequential multi-domain training motivates transfer tests, not a claim that independently trained specialists have been composed successfully. Composition within the proposed harness needs component controls, cross-task evaluation and complete costs.
- **S74 addition:** because removing preset workflows and multi-tool wrappers can raise frontier-model accuracy while cutting cost nearly in half, composed harness mechanisms must justify their joint overhead against minimalist single-primitive baselines as well as individual component arms.

## H9 — Autonomic control sustains useful operation

- **Bounded claim:** Learning-enabled control improves successful recovery/configuration/resource allocation relative to a heuristic controller while preserving specified critical properties.
- **Questions:** What qualifies as each self-* behavior? Which actions need rules versus learning? Can capability/uncertainty estimates improve escalation and recovery?
- **Intervention:** Heuristic MAPE-K-style scaffold versus learned choices and separately learned reusable options; measurable self-assessment.
- **Comparator:** Fixed configuration/retry policy and instrumented heuristic controller with the same observations/resources.
- **Outcomes/cost:** Detection versus recovery latency, successful task completion after faults, human intervention, calibration, budget overruns and stated-invariant violations.
- **Minimal falsifier:** Controlled tool/dependency/resource failures with independent recovery outcomes. No recovery/efficiency gain, or recurrent property violations, weakens the claim.
- **Confounds/failures:** “Has a loop” substituted for behavior, impossible single-cycle targets, hidden manual recovery, learned control changes monitoring/evaluation.
- **Independent transfer:** New fault families and resource states; specific controller transitions may use executable references or formal checks with explicit assumptions.
- **Evidence/gap:** S13 OaK discovery cycle and S16 autonomic design patterns are distinct inspirations; S15 offers instrumentation/control surfaces, not effectiveness. S24 gives a learned-coordination mechanism and S26/S27 bounded persistence/evaluator-integrity evidence. S59–S62 supply metareasoning, options, predictive knowledge and property-specific shielding foundations; S53 is architectural inspiration in HPC operations. E7–E8 test practical value; no universal verification claim follows (C19–C21, C33–C35).
- **S74 addition:** Freehand's one-line per-turn status meter (context size, cached/uncached tokens, cost and elapsed time exposed directly to the model) provides an inexpensive observability baseline for operational self-awareness before attributing resource-optimization gains to an external learned MAPE-K controller. Because Freehand explicitly omits built-in sandboxing and approvals, host-level containers/permissions and checkable controller invariants (S62) remain a distinct safety boundary.

## A1–A7 refinements and discriminating experiments

| ID / parent | Additional claim and question | Comparator and minimal discrimination | Outcomes, falsifier, and evidence gap |
| --- | --- | --- | --- |
| A1 / H2,H3 | Hybrid explicit+compressed/parametric/native-state memory has a useful capacity–cost region. At which horizon/diversity and for which recipients do corrections and retention improve? | Stage no-memory, explicit retrieval and structured procedural-document comparisons before selected bounded-context, gradient-updated, native-state or hybrid conditions; hold fixed-bank experience and complete budget accountable. | Correction/retention, regressions and future-task success per total cost. Hybrid not exceeding best single component weakens the claim. S04/S05/S06/S52 motivate distinct mechanisms; S32/S38/S39 stronger simple baselines; integrated benefit untested. |
| A2 / H3 | Context/uncertainty/recency improve learned utility under drift. Can useful failure lessons survive noisy reward attribution, and can correct-but-partly-applicable memories be withheld? | Semantic retrieval, scalar reward average, contextual critic, and exploration-aware selection on matched near-miss/procedural-mismatch traces and changed dependencies; development-only oracle retrieval diagnoses relevance versus use. | Retrieval usefulness, regressions, calibration, coverage, adaptation lag, future outcomes. No improvement over recency/relevance weakens it. S06 §6 states attribution gaps; S33–S35 motivate interference/applicability checks; inherited reflection values need testing (C11). |
| A3 / H4,H5 | Selective execution/reference/prediction/abstention beats universal simulation. Where should prediction be declined? | No lookahead, always-execute, always-predict, selective policy on resettable operations and discontinuities. | Real plan success and full cost; a fixed policy dominating the selective frontier weakens it. S10/S11 do not validate software selection. |
| A4 / H5,H6,H7 | Budget-aware study produces net value under foreground contention. When should study pause or rent compute? | No study, continuous, idle-only, budget-aware scheduling with the same discovery opportunities and resource accounting. | Future-task benefit after study stops, foreground tail latency, full spend, amortization horizon. Study cost/latency exceeding useful gains weakens it. Scheduling benefit has no inspected source result. |
| A5 / H7,H8 | Independent checks improve recursion transfer over proxy-only selection. Does persistence interact positively with task search? | Task recursion × persistent learning, then proxy-only versus independently checked candidate selection, alongside a minimalist model-directed comparator (S74) and subtractive/pruning edits; final evaluation independent for every arm. | Transfer/regressions, correctness, interaction, discovery cost across weaker and frontier recipient tiers. No advantage over task search or minimalist baselines, or systematic evaluator overfit, weakens it. S02 supports contrastive refinement; S03 gate uses scorers; S74 shows fixed presets can hurt frontier models. |
| A6 / H8,H9 | Learned reusable options and explicit controller properties improve recovery beyond a scaffold. Which options transfer? | Fixed retry, heuristic control, learned primitive choices, learned options under controlled failures. | Recovery success/time, resource use, option transfer, specified-property violations. No benefit beyond heuristic control weakens it. S13/S16 motivate architectures, not the proposed LM integration. |
| A7 / H4,H8 | Composed world models improve planning per unit cost beyond the best single predictor. Which compact representations and interfaces support reliable composition? | After A3 establishes prediction value, cross general predictor on/off with compact specialized predictor on/off under a fixed composition rule and matched budgets; test a jointly learned hierarchy separately. | Transition validity, action ranking, real task success, held-out transfer, full training/inference/planning cost and peak memory. No advantage over the best single predictor weakens the claim; assess interaction separately. S31 motivates hierarchy in visual domains; software composition and compact-model feasibility remain unproven (C02/C13). Residual reuse and OpTTA adaptation are separate follow-on interventions (S10/S11). |

These add finer discriminators rather than seven unrelated architectural requirements. A3 and A4 make cost/selection questions concrete; A5 separates evaluator access from final measurement; A6 operationalizes OaK rather than using it as a label; A7 isolates world-model composition from selective routing.

## Prioritized candidate experiments for a useful prototype

Priority is a research recommendation, not authorization to implement every candidate.

| Order / family | Hypotheses | Minimum useful integration | Prerequisites | Independent check and full-cost comparison |
| --- | --- | --- | --- | --- |
| 1 — Memory/utility | H1–H3, A1–A2 | Unchanged daily OpenCode and a declared no-cross-task-memory control, conventional retrieval, then structured procedural documents; selected outcome-aware ranking/control after calibration. | Domain task stream, outcome labels, persistent-record identity, recipient/difficulty calibration and reset/order controls; declare fixed-bank versus closed-loop regime. Model-memory conditions follow feasibility. | New-task correctness/completion, beneficial reuse versus regressions, changed-fact correction and earlier-task retention; count acquisition/construction/read/update/evaluation costs. |
| 2 — Task/harness recursion | H6–H8, A5 | Bounded prompt/skill/lesson refinement around OpenCode, using S02's proposal/probe/composition and library ideas alongside a minimalist model-directed comparator (S74) and subtractive edits; distinguish archive membership from active adoption. | Independent evaluator and artifact versions; component/search-budget controls, recipient-tier stratification, exposure ledger and final assessment. | New repository tasks after discovery stops and correctness-constrained algorithm gains; equal-cost sampling, task-only and minimalist-harness controls, plus discovery amortization. |
| 3 — Routing/review | H5,H9 | Select local/provider/reviewer model using measurable context/uncertainty signals. | Local inference feasibility, complete call accounting, outcome calibration. | Held-out success and quality–cost curves versus fixed/heuristic/supervised/bandit routing; independent versus interactive review, including switching/review overhead and error correlation. |
| 4 — Selective lookahead | H4,H5,H8, A3,A7 | Small resettable execution predictor or exact/reference lookahead for selected operations; test composition after establishing single-predictor value. | Defined state oracle, operation timing, uncertainty and discontinuity cases; compatible state/action/subgoal interfaces for composition. | Real action/plan outcomes versus direct execution and the best single predictor; fixed-rule composition before learned routing; residual reuse only after representation/assumption tests; count all training/prediction/planning/adaptation costs and peak memory. |
| 5 — Background study | H1,H6,H7, A4 | Idle/budget-aware replay and search for reusable artifacts. | Earlier useful interventions, scheduling and foreground telemetry. | Transfer after study stops; include interactive latency, energy/GPU time, provider/VM costs. |
| 6 — Options/recovery | H8,H9, A6 | Reusable tested recovery procedures with monitored outcomes and small controller properties. | Fault injection, property definitions, episode/version provenance. | Held-out failure recovery and option transfer versus heuristics; count detection/action/evaluation overhead. |

Java offers JVM execution, repository maintenance, and bounded algorithms in one primary language. The completed [domain selection](../initial-domain-selection/README.md) supplies the Gson/Jackson pilot and bounded optimization inputs; the completed [stateful VEK calibration](../verified-event-kernel-stateful-calibration/README.md) supplies scoped T01/T02 calibration evidence. Full solver/final-evaluator isolation and empirical difficulty remain baseline-design inputs. TypeScript is relevant for OpenCode extension experiments; Python can simplify execution-model probes; Rust can provide contrasting memory/runtime semantics. Language suitability does not establish feasibility of every learned component.

## OpenCode integration evidence and gaps

S15 documents server plugins, durable JSON storage, skill/tool/agent transforms, context/compaction hooks, keyed instruction entries, model switching on later requests, and experimental selected-model generation. Those surfaces plausibly support lessons, bounded context injection, review tools, and orchestration. The public event stream and session context offer telemetry inputs; exact billing and event coverage still need validation.

S02 already has an OpenCode substrate, but its benchmark installation modes and `plugin` conventions are pinned implementation details. Use current V2 documentation for future extension APIs and record installed version/plugin interaction behavior. Registry transforms alone do not implement learned per-request routing; update timing and session isolation are open design inputs.

Resource envelope: GPU 16–24 GB VRAM, modern CPU, RAM 32–64 GB; provider usage < USD 100/day and AWS ≤ USD 30/day as separate targets. Establish measured quantization/residency/context/update feasibility before selecting specialists; neither active MoE size nor “zero new parameters” establishes memory fit. No cloud resources, runtime experiments, or models were deployed for this map.

## Decisions enabled and remaining gaps

- Resolved reference identity: `harness-cg` is MIT CSAIL's work at arXiv:2611.28298; it is also the concept's linked neurosymbolic-harness paper.
- Keep Harness2 frozen-weight artifact learning and harness-cg model training/composition as separate mechanisms.
- Use full benchmark identities: legal LAB versus Lifelong Agent Bench; BigCodeBench function generation versus new longitudinal repository protocols.
- Prioritize explicit-memory/utility and bounded harness changes for daily usefulness; evaluate parametric memory and world-model training when prerequisites and cost evidence justify them.
- Completed domain/VEK selection and calibration supply versioned task and proof/behavior evidence within their stated scopes. New mismatch probes, task sequences or evaluator versions need new identities and calibration, not edits to sealed results.
- Next baseline-design work needs versioned OpenCode configurations, staged retrieval/document/control arms, explicit fixed-bank versus closed-loop regimes, independent outcome assessment, order/probe schedules, recipient/difficulty strata, complete-cost notebooks and dependence-aware uncertainty estimates. See the [baseline-design instructions](../experimental-baseline-design/README.md).
- The focused second pass now covers the previously deferred evolutionary-search and harness-improvement references (S19–S30). It shortlists OpenEvolve/Shinka for pilot comparisons, LEVI allocation/diversity ideas, CodeEvolve Java targeting, and distinct Harness2/Prime/GEPA/EvoHarness improvement arms; see the review for tradeoffs and E1–E8.
- S32–S65 now register the supplementary memory/orchestration/planning/evaluation references at their actual inspection depths. S63 is a related-task benchmark lead, not a selected task source; S64/S65 are synthetic-data follow-up leads, not evidence that verified experience learning must collapse. Primary-source archival, original IBM blueprint full text, local specialist feasibility, current deployment pricing and definitive experiment thresholds remain open. These gaps are not evidence that techniques fail.
