# Goal

Develop a useful daily-working agent harness for general software engineering and verifiable algorithm optimization that learns from experience, conducts directed experiments, and improves both task solutions and its own operation. OpenCode is the working harness for the initial research; an OpenCode extension is an acceptable project outcome. Harness2 and compositional-generalization work such as the harness-cg reference in `concept.md` provide preferred architectural guidance, subject to empirical evaluation.

The main thesis is that an agent can become more capable and efficient through accumulated experience, directed experimentation, and improvements to its harness, rather than relying only on larger pretrained models or additional curated training data. A higher-order harness coordinates general models, adaptive memory, world models, runtime learning, multi-model routing, task-level discovery, and harness-level recursion. These mechanisms may reinforce one another, but their individual contributions and interactions must be demonstrated.

The project prioritizes a useful prototype throughout development. Controlled experiments should establish which techniques improve daily work, which benefits persist on subsequent tasks, and which combinations justify their complexity and complete resource cost. A successful result includes an operational harness and an evidence-backed account of effective mechanisms, limitations, negative findings, and operating conditions.

Construction follows the same discovery-driven process that the harness is intended to support: study prior work, formulate falsifiable hypotheses, design and conduct experiments, record results, and use evidence to guide iteration. A research notebook connects questions, protocols, versioned artifacts, observations, assessments, and subsequent decisions.

# Background

## Sources and project state

- [concept.md](concept.md) is the primary vision and source of the approved thesis and hypotheses.
- [Alternative interpretation](docs/recursive-agent-hypotheses-and-experiments.md) supplies additional candidate mechanisms and experiments. Its literature attributions, numerical results, model availability, and benchmark descriptions require source validation; they are not established project evidence.
- Downloaded papers and similar reference snapshots are stored in [references/papers/](references/papers/README.md); referenced codebases live in pinned Git submodules listed in the [reference inventory](references/projects/README.md), including [EvoHarness-RL](references/projects/EvoHarness-RL/) (S24). Preserve source identity, version/access date, and evidence locators.
- The [focused evolutionary-search and harness-improvement review](work/research-hypothesis-map/evolutionary-harness-review.md) supplements the initial map with S19–S30 evidence and E1–E8 experiment candidates. These candidates refine existing hypotheses and do not constitute separately approved implementation work items.
- The [supplementary literature survey and experimental review](docs/lit-survey-and-experimental-review.md), dated 2026-12-01, adds evidence on memory interference, learning capacity, experience-reuse baselines, planning, routing, harness archives and adaptive evaluation. The [source register](work/research-hypothesis-map/sources.md) records inspection depth, versions, locators and archival gaps. Published findings and Asta search results are literature evidence, not reproduced project results; the review's search and export limitations remain explicit.
- The [DR Tulu 2 / DR-Anything source addition](references/papers/dr-tulu2-2026-12-01/README.md) (S66) supplies a compact research-specialist and locally served RL-environment example for H1/H5 and environment-design comparisons. Search-service savings are distinct from training cost; learned world-model prediction and specialist composition remain separate questions. The archived report/card and pinned release recipes disagree on domain-training order. This is source synthesis, not a local-model feasibility result, a selected model pool or approved training work.
- No completed experimental work is recorded at project initialization.
- The user approved the initial thesis, nine-hypothesis framing, and three initial work items. Additional hypotheses below are research candidates, not established findings or separately approved work items.

## Scope and resources

- Initial domains: software engineering in general and verifiable algorithm optimization. Java is preferred; TypeScript, Python and Rust remain alternatives by experimental fit. The [revised small pilot](work/initial-domain-selection/selection.md) uses Gson and Jackson Core 3.3.0, separates easy cost-oriented and hard solve-rate task presentations, and adds verified historical task sources. Top-k/interval union are evaluator fixtures; optimization targets now include Gson number scanning, Jackson Base64 encoding and vector-assisted UTF-8 validation.
- The user approved the supplementary [verified event-kernel engineering case](work/verified-event-kernel-feasibility/case.md) on 2026-11-30. [Bounded feasibility](work/verified-event-kernel-feasibility/feasibility.md) now establishes minimum-selection and exact-slot-preservation proofs with OpenJML 21.0.29, independent scheduler histories and rejected controls. Full scheduler/lifecycle/controller proofs and scored-task calibration remain prerequisites; optional RAC hit a recorded tool error. No learner effect is claimed.
- The [stateful VEK follow-up](work/verified-event-kernel-stateful-calibration/README.md) establishes connected constructor/schedule/cancel/dispatch proofs, private storage with proved scalar observations, explicit owner-scoped API outcomes, independently reachable generation exhaustion, nine unchanged-suite mutation rejections and two accepted positive controls. Its cleanup adds 400 active/lifecycle histories, frozen task boundaries, shared evidence primitives and portable/compact run-bound evidence. Public wrapper/runner/controller proof, independent final evaluators and empirical difficulty remain outside that result; small T01/T02 subsets are recommended for calibration, not scored learning claims.
- Local hardware assumption: a modern GPU with 16–24 GB VRAM, a modern CPU, and 32–64 GB RAM.
- Rented virtual machines, including AWS EC2, may support experiments requiring additional capacity. AWS spending should target USD 30 per day or less, accounted for separately from model-provider usage. Candidate instance types include g6.xlarge, g5.xlarge, and c6g.2xlarge; select instances and operating hours using workload needs and current regional pricing.
- Model-provider usage should aim for less than USD 100 per day. Current provider usage is GitHub Copilot, watched manually by the team; early experiments track requests/turns/time and available tokens rather than assuming Anthropic per-token billing.
- Earlier calibration establishes bounded offline-build feasibility in fresh outside-repository workspaces with a sanitized cache and documented build-only adaptations. The approved prototype-driving pilot keeps solver-visible paths free of research/answer/grader/history material, uses the stock Copilot transport and records the actual network-control mode; detective-only auditing is explicitly weaker than enforced offline execution. Full tool-network isolation and a separately brokered transport remain later controlled-study options requiring qualification, not pilot prerequisites.
- OpenCode is the initial working harness. Extension boundaries and instrumentation feasibility are research inputs, not assumed implementation capabilities.
- Exact model sizes, quantization, context lengths, simultaneous residency, and online-update schedules should follow measured hardware feasibility. Several individually feasible models may not fit or train concurrently.
- A useful daily-working prototype takes priority, with experiments demonstrating component usefulness and integration effects along the way.

## Core hypotheses and critical research questions

### H1 — Experience-driven computation produces durable learning

At a fixed external-data budget, computation devoted to exploration, replay, and adaptation improves future performance more than using that computation only for immediate inference.

- Which computations produce persistent gains: replay, simulated rollouts, evolutionary search, online updates, or repeated reasoning?
- Do gains transfer to unseen tasks and survive distribution changes?
- Does prolonged adaptation preserve the ability to learn new information as well as retain earlier knowledge?
- How do returns compare with additional curated data and additional inference under comparable budgets?

Scaling computation instead of data still involves experience-generated data. Measure data sources, reuse, and compute separately.

### H2 — Small adaptive models can serve as effective agent memory

A small adaptive memory model, updated through auxiliary parameters or native persistent memory state, improves retention and use of experience relative to conventional episodic storage and retrieval.

Gradient-updated auxiliary parameters, native dynamic memory state with frozen learned weights, compact generated/context state, and explicit episodic/procedural stores are distinct experimental conditions. Selected hybrids combine these mechanisms only with their contributions and costs identified.

- What belongs in parameters versus an explicit store: facts, procedures, trajectories, value estimates, or abstractions?
- Can updates be sample-efficient while preserving older knowledge and correcting changed facts?
- When do always-on, domain-specific, or composite memory models outperform a single model or retrieval-only memory?
- When does correctly retrieved experience harm a recipient model through partial applicability, stale procedures or retrieval competition? How do effects vary by recipient capability and task difficulty?

### H3 — Runtime RL improves how experience is used

Learning memory and decision policies from task outcomes improves long-horizon performance beyond merely retaining more history.

- Which decisions benefit most: writing, retrieving, forgetting, routing, planning, or experiment selection?
- How can delayed rewards be attributed to memory choices and harness actions?
- Do gains survive sparse feedback and nonstationarity, and exceed supervised, heuristic, or bandit alternatives?
- Can learning avoid early-experience lock-in, and how do replay capacity, learning updates per collected experience, and update timing affect later adaptation?

### H4 — World models improve planning and learning efficiency

Learned transition models and counterfactual simulation improve real-environment decisions and reduce exploration cost.

- Which representations and prediction targets matter for successful planning?
- Can compact decision-relevant predictions and short rollouts provide more planning value per cost than complete-state prediction or longer simulation?
- When does simulated experience transfer, and when do model errors compound or become exploitable?
- Do specialized, composed, or online-adapted models improve planning beyond a general model, direct execution, or symbolic simulation?

Prediction accuracy and downstream planning value are distinct outcomes.

### H5 — Learned multi-model orchestration improves the quality–cost tradeoff

Local-first specialized models, selective escalation, and cross-model review improve outcomes per unit cost relative to fixed routing.

- What signals reliably identify a need for assistance or review?
- Does diversity catch meaningful errors, or introduce correlated judgments and extra overhead?
- Do runtime-RL routing policies improve on supervised contextual routing and bandits? Does interactive debate add value beyond independently produced reviews or candidates under matched budgets?
- What benefits remain after counting inference, adaptation, latency, energy, and provider calls?

### H6 — Continuous evolutionary exploration generates useful discoveries

A task-directed background discovery loop produces verified improvements that justify its resource consumption.

- Which problems support trustworthy fitness functions, invariants, or other evaluation signals?
- How should exploration balance current tasks, reusable discoveries, and uncertain opportunities?
- Do gains persist on independent evaluation and exceed equal-budget repeated sampling or search?

### H7 — Harness-level recursion creates transferable improvements

Evolving harness policies and mechanisms improves future tasks beyond task-level solution search alone.

- Which parts should evolve: prompts, tools, workflows, routing, memory policies, learning rules, or harness code?
- When does retaining non-improving candidates as research stepping stones help future search? Separate research-archive retention from promotion to the active harness.
- How can improvements be distinguished from task-specific overfitting and evaluation changes?
- Do improvements transfer across tasks and models after counting their discovery cost?

### H8 — Composed learned components produce positive interactions

Memory, world models, RL, and recursive search together produce benefits beyond their isolated contributions.

- Which combinations are complementary, redundant, or destabilizing?
- Can reusable options, abstractions, symbolic constraints, and domain models support compositional generalization?
- Does the combined system outperform simpler alternatives on new task compositions under matched budgets?

### H9 — Autonomic control sustains effective operation

A MAPE-K-style controller enhanced with learning adapts configuration, recovers from failures, and optimizes resource use while preserving critical properties.

- What observable behavior establishes self-configuration, self-healing, self-optimization, self-learning, and self-awareness?
- Which decisions need explicit rules or checkable invariants, and which benefit from learned control?
- Does control improve recovery and sustained performance under resource changes, tool failures, and model drift?

Self-awareness means measurable self-assessment, such as calibrated capability, uncertainty, resource-state, and failure estimates.

## Assessment of the alternative interpretation

The alternative document contributes useful comparisons, but often turns architectural possibilities into universal claims. The research should test those stronger claims rather than adopt them as premises.

| Interpretation | Assessment and research consequence |
| --- | --- |
| Specialized orchestration is required or best; core weights remain frozen. | The concept permits online learning, SFT, LoRA, NetworkIDBD, and other updates. Frozen-generator designs are a comparison arm, not a requirement. Compare update locations and simpler architectures. |
| Constant memory context guarantees invariant compute and no forgetting over arbitrary horizons. | Bounded context does not guarantee bounded training, storage, retrieval, or end-to-end cost. Finite-capacity memory can lose information. Study capacity, retention, correction, and update costs over increasing horizons. |
| MeMo-style parametric memory and MEM1-style compact state are interchangeable. | Parameter updates, native dynamic memory state with frozen learned weights (as in Metis), and generated/context-state updates are different interventions and need separate experimental conditions. Validate each source's actual mechanism. |
| The displayed utility update guarantees Bellman convergence. | Q ← Q + α(r − Q) is an immediate-reward exponential averaging update; it lacks a bootstrapped next-state value. It does not establish general TD-control convergence. Constant step sizes, selective observation, noisy credit assignment, and drift require separate analysis. |
| Value-aware memory has no primary failure mode. | Stale values, selection bias, sparse coverage, lucky successes, misleading rewards, and loss of relevant candidates remain possible. Compare relevance-plus-value with uncertainty-aware and recency-aware alternatives. |
| Generated memory reflections can immediately inherit reliable stored Q-values. | New reflections require identity, provenance, and a method for assigning or estimating utility. Similarity alone does not justify transferring a stored trajectory's value to generated advice. |
| Residual reuse transfers directly from smooth latent dynamics to software execution. | Its assumptions may fail at branches, exceptions, permissions, and discrete state changes. Language-model and JEPA representations are not automatically interchangeable; paired counterfactual outcomes require controlled environments. |
| Zero new parameters or no provider calls imply negligible cost. | Frozen prediction still requires model calls, encoding, state handling, and possibly expensive execution. Weight adaptation also requires optimizer state and synchronization. Measure complete costs. |
| MAPE-K implements OaK and establishes adaptive properties. | These are distinct architectural ideas. Monitor/analyze/plan/execute structure alone does not demonstrate learned options, predictive knowledge, recovery, or useful learning. Test their incremental contributions. |
| Formal tooling guarantees arbitrary recursive edits are correct. | Evidence applies to stated properties under explicit assumptions and scope. Critical controller transitions and algorithm invariants are tractable targets; broad correctness remains an empirical and specification question. |
| Named benchmarks, numerical gains, and target percentages validate this project's roadmap. | Validate sources and suitability. Published results do not transfer automatically. Repeated-task cumulative success can rise without learning; generic reasoning scores do not establish repository maintenance or verified optimization ability. Set thresholds after baseline measurement. |

## Additional candidate hypotheses and experiments

These candidates refine H2–H9 and belong in the initial hypothesis map and baseline-design discussion. They do not imply a commitment to implement every technique.

### A1 — Hybrid memory has a useful capacity–cost operating region (H2, H3)

Combining bounded summaries, adaptive memory models or native dynamic memory state with a provenance-preserving episodic/procedural store improves retention and correction enough to justify its added cost.

- Questions: At what horizon and knowledge diversity does compression lose necessary detail? Can changed facts be corrected without destroying reusable procedures? When do structured procedural experience documents outperform ordinary retrieval or more elaborate memory control?
- Candidate experiment: stage comparisons of no persistent memory, bounded summaries, semantic retrieval and structured procedural documents, followed by selected value-aware retrieval, gradient-updated auxiliary memory, native dynamic memory state and hybrids on longitudinal repository work with controlled knowledge changes. Track future-task success, retention, correction, memory-induced regressions, and total construction/update/query/storage cost. Keep parameter updates, native state updates and compact-context updates separate; evaluate recipient-model and difficulty effects where pilot coverage permits.

### A2 — Contextual, uncertainty-aware utility beats raw historical reward (H3)

Utility estimates conditioned on task context, uncertainty, and recency select better memories than scalar historical success values under drift.

- Questions: Can nearly identical successful and buggy traces be distinguished? Do annotated failures and recovery lessons help more than success-only replay? How should untested generated reflections be valued? Can a policy recognize that correctly retrieved successful experience is only partly applicable and would prescribe the wrong procedure?
- Candidate experiment: introduce matched near-miss trajectories, procedurally mismatched but relevant-looking experiences, noisy outcomes, and dependency changes; compare semantic retrieval, reward averaging, contextual value estimates, and exploration-aware selection, including selective withholding where useful. Use bounded development-only oracle-retrieval diagnostics to separate retrieval failure from harmful reuse. Track retrieval relevance, future-task outcomes, memory-induced regressions, adaptation lag, and provenance errors. Any proposed normalization or threshold is itself an intervention to evaluate.

### A3 — Selective lookahead beats universal learned simulation (H4, H5)

A planner that chooses among direct execution, symbolic/reference execution, learned prediction, and abstention improves outcomes per cost over always using a world model.

- Questions: Which operations are cheaper to execute than predict? Does calibrated uncertainty identify discontinuities and unreliable rollout depth?
- Candidate experiment: use resettable execution environments with both routine operations and branches, exceptions, and permission changes. Compare no lookahead, direct/reference lookahead, frozen learned prediction, and selective routing. Establish representation compatibility and residual-reuse validity in a small test before adding dual-rate adaptation. Measure exact state agreement, action ranking, invalid-state rate, real planning success, and cost; latent R² alone is insufficient.

### A4 — Background study has positive net value under resource contention (H5, H6, H7)

Budget-aware study scheduling yields future-task gains that exceed both its resource cost and its impact on interactive work.

- Questions: When should study run, pause, or use rented capacity? Are gains better explained by more samples or by persistent harness changes?
- Candidate experiment: compare no study, naive continuous study, idle-only study, and budget-aware study on the same longitudinal workload. Count interactive tail latency, GPU/RAM pressure, provider and VM spending, verified improvements, and transfer after study stops.

### A5 — Evaluator-grounded recursion transfers better than proxy-only recursion (H7, H8)

Task and harness recursion using independent checks produces more transferable improvements than relying only on model judgments or self-generated proxies.

- Questions: How closely do contrastive/model assessments agree with independent outcomes? Does task-plus-harness recursion produce a positive interaction rather than merely consume more search budget?
- Candidate experiment: cross task recursion on/off with persistent harness learning on/off, keeping evaluation budgets comparable. Contrast proxy-only and independently checked selection on repository tasks and algorithm workloads. Evaluate held-out repositories and new task compositions; count discovery cost, regressions, correctness, and optimization gains separately.

### A6 — Learned options and explicit invariants improve recovery beyond a control scaffold (H8, H9)

Reusable learned procedures and small checkable controller properties improve adaptation beyond a MAPE-K-labelled heuristic controller.

- Questions: Which options transfer across repositories? Which controller properties remain stable across learned policy updates?
- Candidate experiment: compare heuristic recovery, learned action selection, and learned reusable options under controlled tool/dependency failures. Measure detection and recovery time, recovery success, resource overruns, and compliance with specifically stated invariants. Use an executable reference or formal model where it provides direct evidence.

### A7 — Composed world models add planning value beyond a single predictor (H4, H8)

Composing a general predictor with compact domain-specific or hierarchical world models improves software-engineering planning outcomes per unit cost relative to the best single predictor.

- Questions: Which bounded software transitions admit useful compact JEPA-style representations? Which state, action, and subgoal interfaces allow separately trained predictors to compose reliably? Do hierarchical prediction and subgoal planning, as in H-JEPA, add value when software state changes at separated timescales?
- Candidate experiment: after A3 establishes where learned prediction is preferable to direct execution, use a resettable environment with an exact reference oracle. Cross a general predictor (on/off) with a compact specialized predictor (on/off) under a fixed composition rule and matched budgets; evaluate a jointly learned hierarchy as a separate arm. Measure transition validity, action ranking, real task success, held-out transfer, and complete training, inference, and planning cost, including peak memory. Learned routing among predictors belongs to A3. Test counterfactual residual reuse and OpTTA-style adaptation separately only after composition proves useful; visual-domain results and small parameter counts do not establish software-domain value.

## Research progression and evidence principles

1. Establish a hypothesis/evidence map and select concrete task streams and optimization workloads.
2. Establish reproducible OpenCode baselines and instrumentation, including the unchanged daily-working configuration as a practical comparator.
3. Add useful mechanisms incrementally, using controlled comparisons to distinguish memory, learning, routing, and planning contributions.
4. Compare task discovery and persistent harness improvement, then study promising interactions and sustained adaptation.
5. Let measured usefulness, transfer, reliability, and complete cost determine integration and further research.

Use matched-budget comparisons for attribution and quality–cost curves for practical value. Count exploration, replay, training, simulation, evaluation, storage, local resources, provider calls, and rented infrastructure. Separate immediate search gains from learning retained on future tasks.

Declare the future-work horizon over which discovery, memory construction and adaptation costs are amortized, and report when gains repay those costs or fail to do so within that horizon. Separate fixed experience-bank comparisons from closed-loop experiments in which each arm generates and accumulates its own experience. Record which parameters, native states, records and harness artifacts persist, and assess later tasks with adaptation paused when testing retained learning.

Maintain independent evaluation tasks and assessment criteria. Repeated attempts must have equal budgets; cumulative solve-once scores alone do not establish learning. Record repeated-run variation, effect sizes, negative results, and regressions. Daily-work traces provide ecological evidence, while resettable task streams support controlled comparisons.

Counterbalance task order where experience carries across tasks, subject to declared semantic dependencies. Report beneficial transfer and memory-induced regressions separately, with recipient-model and independently calibrated difficulty strata where coverage supports them. Specify the unit of analysis and account for dependence among repeated runs of a task and tasks from the same repository when estimating uncertainty; pilot task counts are not statistical power guarantees. Repeatedly queried selection suites are development evidence even when labels remain hidden. Record evaluator exposure and reserve separate final assessment material.

For algorithm optimization, establish semantic correctness or stated error bounds independently of performance measurements, and report speed/resource gains on held-out inputs. For software engineering, measure independently assessed task completion, regressions, turnaround time, and human intervention. Choose benchmark instances after validating availability, semantics, licenses, costs, and relevance; the alternative document's benchmark list is a candidate source list.

Identify critical properties before choosing formal tools. Keep claims connected to explicit assumptions, checkable artifacts, and observed implementation behavior. Candidate properties include budget accounting and specific harness-update/recovery transitions; algorithm properties depend on the selected domain.

## Open decisions

- Operator direction (2026-12-03): close the capability-frontier calibration with its negative selection result and versioned CON1 adjudication, then build the daily memory tool. The 10–14/20 band was an initial guess; future thresholds need measured baselines. See the [audit handoff](work/concurrency-grader-audit/daily-memory-handoff.md).
- Implement pilot filesystem/evaluator separation, verify and record network evidence mode, designate operator-confirmed held-out finals, and use smoke/N-only calibration to choose caps and first stratum. Stronger controlled-study isolation/custody remains deferred. J03 stays excluded and PIT-derived tasks need semantic/triviality curation beyond mutation status.
- The user-approved [pilot-v2 revision](work/experimental-baseline-design/protocol.md) prioritizes a stock-OpenCode prototype: smoke qualifies runtime/routing/interactions and a provisional stratum; all 27 generous-envelope N calibration runs then set primary-step/wall limits. Three frozen banks compare N/R/D with one fixed verify-and-revise continuation S. Known helpers/default are pinned, optional subagents/questions denied, and private-store stats coverage verified rather than inferred. Fresh `/tmp` and held-out-grader controls are explicit. Acquisition costs remain logged without amortized matching. Operator-confirmed finals, labelled network modes and the [gate DAG](work/experimental-baseline-design/data/readiness-gates.json) scope claims; detective-only auditing is not enforced offline. The next milestone must ship the reversible daily capture/distill/retrieve tool, not just ecological logs. J03 stays excluded; historical and later-study versions are not pooled.
- VEK public-wrapper/runner/controller proof obligations, independent final suites and canonical task instances; integrate the stateful T01/T02 proof/behavior calibration evidence into baseline design and measure difficulty. T03–T05 and the optional RAC failure remain explicit evidence debts; current mutations and histories are development data.
- AWS region, instance selection, and preferred use of rented capacity within the USD 30/day target.
- Implementation schedule and research horizon for the selected first milestone: unchanged OpenCode on validated development tasks with independent outcomes, raw traces and full-cost records, followed by an experience-reuse comparison.
- The initial source map resolved “cg-harness” to MIT CSAIL's `harness-cg`, also the concept's linked neurosymbolic-harness paper; future work should use that canonical identity.
- Which additional candidate experiments should become separate work items after the initial research foundation.

# Completed Work

- [research-hypothesis-map](work/research-hypothesis-map/README.md) — Establish testable hypotheses, operational definitions, and an evidence map of relevant prior work.
- [initial-domain-selection](work/initial-domain-selection/README.md) — Select and calibrate the Java pilot, including independently reviewed module-wide hard presentations, historical briefs, portable offline commands and bounded task/optimization trials.
- [verified-event-kernel-feasibility](work/verified-event-kernel-feasibility/README.md) — Establish bounded modern-Java/OpenJML toolchain feasibility, meaningful scheduler-core proofs, independent histories and proof-integrity controls.
- [verified-event-kernel-stateful-calibration](work/verified-event-kernel-stateful-calibration/README.md) — Establish connected stateful proofs, opaque owner-scoped identities, reachable exhaustion and fault-calibrated run-bound evidence before VEK baseline scoring.
- [experimental-baseline-design](work/experimental-baseline-design/README.md) — Establish reviewed pilot-v2 design/helpers: fixed-review S, 27-run cap selection, helper/non-interactive/runtime templates, source-matched memory, private grader/holdout bindings and explicit daily memory-tool delivery. Fresh-context follow-up accepted B10–B19 and the bounded evidence-contract corrections; runtime execution remains next-milestone work.
- [pilot-runtime-qualification](work/pilot-runtime-qualification/README.md) — Implement and execute stock-OpenCode sandbox/task/grader/trace adapters with GPT-6 Luna/medium and GPT-6.1 Sol/high. Six active endpoints pass, with eighteen independent Kimi K3/max, Opus5.5/xhigh and Sol/high assessments; ten total endpoints/thirty scores/twenty-two graded checkpoints retained across the documented packaging correction. Fresh-context review accepted enabling qualification, with detective-only networking and unexercised runtime subgates explicit.
- [capability-frontier-calibration](work/capability-frontier-calibration/README.md) — Finished bounded study with no accepted solve-rate frontier. CON1-v2 accepts all six candidates; thirteen evaluated matrix candidates, one annotated interruption, four unstarted cells, zero judges and a separate accepted Sol/OpenJML baseline remain explicit. Independent closeout review accepted the negative result and preserved evidence.
- [concurrency-grader-audit](work/concurrency-grader-audit/README.md) — Resolved the supplied review's findings, qualified CON1-v2 and six exact-candidate regrades, shared lifecycle/text capture and compact checkpoints. Twenty-nine zero-provider controller cases, eleven integrity controls and thirty-two byte-exact historical tree round-trips pass; independent outcome review accepted the audit and daily-memory handoff.
- [evoh-a-pilot](work/evoh-a-pilot/) & [prototypes/evoh-a](prototypes/evoh-a/HANDOFF.md) — Built an initial naive evolutionary harness for baseline comparisons, "Prototype A" (OpenCode v2.4.4 gateway, bitemporal store, Harness2 sequential port, B1/B2/B3 hooks, author study, symptom probe); frozen as historical artifact after live pilot, author study, and lean author study (126 recorded runs).
  * [evoh-p-track](work/evoh-p-track/README.md) — Extensions of the "Prototype A" work; Completed parallel track P1–P3 and 6-hour Phase 4 + Phase 4b pilot: daily memory tool (`evoh daily`), Belief/Progress/Experience extensions, T1 signal calibration (174 rows / 33 tasks), task supply & frozen DEV/HOLDOUT/VAULT manifest (`work/evoh-p-track/assignment/manifest.json`), and Phase 4 studies (RQ-A1, Experience 2×2, RQ-A2).

# Pending Work

**2026-12-17 final evoh-b evaluation (in progress):** [`work/evoh-b/lid-eval/`](work/evoh-b/lid-eval/README.md)
tests whether the locally in-distribution (LID) hypothesis of harness-cg holds in evoh-b's adaptation (explicit,
evolved C11 programs instead of trained orchestration), and measures causal contribution (L4), retained improvement on
held-out tasks (L5) and compositional generalization. Operator decisions:
- spend $100 first (Stage A), then review; plan for under $500 in total, with a slice of every evaluation (two DEV
  streams, a faithful Harness² stream, recursion arms on held-out tasks);
- a fresh, sealed held-out pool of single faults and composites (`PROSPECTIVE` split) for the primary tests; the
  existing 12 HOLDOUT tasks as a secondary set; VAULT unused;
- three more seed programs with ground-truth oracles, and seed programs as inheritable tree components;
- add-ons: the faithful Harness² comparator stream and in-stream randomized lesson inclusion.

The [evaluation literature](work/evoh-b/lid-eval/literature.md) records the Asta searches (2026-12-17) behind the
design; its 2026 sources are abstract-level and not yet in the source register.

Status (2026-12-18): Phase 0a built, reviewed twice and tested; Stage A complete at $70.22 with a feasibility-only
[checkpoint](work/evoh-b/lid-eval/checkpoint.md). Four of five go criteria hold; the fifth fails because programs
are rarely exercised in natural use (≈ 0.3 LM sub-calls per run, no program edited by any editor), so Condition 2 of
the LID hypothesis needs a different test before Stage B. Stage B waits for the operator's decisions.

Status (2026-12-19): the pre-Stage-B round adjusted the program integration (semantic sub-tasks, harness-driven
program hooks, editor program authoring; new stream epoch) and added program probe mode as the primary Condition-2
measurement ([plan](work/evoh-b/lid-eval/pre-stage-b-plan.md)); two reviews, all findings fixed. Stage A′ ($14.62;
[checkpoint](work/evoh-b/lid-eval/checkpoint-a-prime.md)): Condition 2 is now measurable but not powered (LID-2
expected inconclusive unless effects are small); LID-1 AUC 0.757; stream task cost $1.83. Stage B waits for the
operator.

Status (2026-12-19, later): pilot B ($9.13; [analysis](work/evoh-b/lid-eval/pilot-b/analysis.md)) ran 21 much harder
tasks: harnesses separate there, but `h0p` (programs plus hooks) never beat `h0` and lost on 4 tasks; whole-file
sub-call inputs beat bounded ones (against LID-5); composing independent faults adds no difficulty; hard-task streams
are slow (2+ hours per block). Stage B waits for the operator's decisions on the fixes and design changes listed
there.

Status (2026-12-20): the pre-Stage-B decisions are carried out ([record](work/evoh-b/lid-eval/pre-stage-b-decisions.md)):
the `h0p` loss did not replicate; the harness fixes and their review fixes define the final epoch; the probe-only
panel is sealed; re-qualification holds (LID-1 0.734; Condition 2 measurable, not powered). Stage B waits for the
operator's go and the open items in the [Stage B runbook](work/evoh-b/lid-eval/stage-b-runbook.md).

Status (2026-12-20): Stage B runs in slices after the freeze. Slice 1 ($18.14;
[report](work/evoh-b/lid-eval/results/stage-b/slice-1.md)): **Condition 2 of the LID hypothesis is falsified** in
evoh-b's adaptation (program sub-calls are materially less reliable on new tasks), and **locality is not the active
ingredient** (whole-file context helps); composition itself costs the sub-calls little. The executor-run tests
(Condition 1, programs induce LID, CG-1) and the evolution tests (streams) are not yet run. Slice 2 ($16.39; [report](work/evoh-b/lid-eval/results/stage-b/slice-2.md);
total $138.56): best-of-4, prep, paused recursion and the `stock`/`h0p-nohooks` arms dropped; the seed-arm evaluation
that decides Condition 1 is 10% done; an exploratory HOLDOUT probe points to a generator shift behind the Condition-2
drop. Slice 3a (2026-12-22): **Condition 1 and transfer hold** (the executor stays in distribution on
new tasks), while programs plus hooks do not induce LID (LID-4) and sub-call error does not explain the reward drop
(LID-3b); the LID verdict will be Falsified (Condition 2, micro family). S1′ is complete. Slice 3b: retained improvement (RET-1:s1, +0.025) and causal
contribution (CAUS-1) are not shown. Spend $231.40 of $500. **Stage B closed (2026-12-22; S2 dropped):** the final
pre-registered verdict is **Falsified (Condition 2, micro family)**, with Condition 1 and transfer holding and no
mechanism, composition, causal or retention claim shown ([final report](work/evoh-b/lid-eval/results/stage-b/final.md)). Only the tasks are kept (re-sealed for publication); the result data were deleted, and the committed task
archives that an earlier path-normalization had altered were repaired ([data record](work/evoh-b/DATA.md)).

**2026-12-16 harness gate redesign:** compared the daily harness gate with EvoHarness-RL, Harness2 and harness-cg,
none of which has a promotion gate, and simulated the 12-16 gate, which proved miscalibrated. Per the
[gate plan](improve-gate-plan.md), the gate now:
- decides under Luna `#medium` with an exact permutation test on mean change, 3 trials and looks at 12/20/30 tasks;
- accumulates its evidence, which stays immutable once final;
- adds a daily-model insight that is shown as data only, and a Luna-to-daily-model transfer report.

Expected cost is about $6–8 per candidate. Stream-internal gates are unchanged and documented (design Appendix H).

**2026-12-16 daily-work remediation:** a read-only review of the daily-work tranche found:
- 1 Critical defect: scheduled jobs could import a repository's own `core` package;
- 5 unintended stream-lane changes: C10 quiet passes, the C11 oracle, and harness files in deliverable diffs;
- 14 High findings;
- about 45 Medium and Low findings.

All are fixed per the [remediation spec](improve-daily-fixes.md) and its six operator decisions:
- report-based quiet test passes;
- the C11 oracle follows the program;
- graded harness-gate evidence;
- repository config can only lower spend and tighten limits;
- shell deny rules and terminal-only confirmation;
- a new repository-identity scheme.

Recorded C10 decisions again replay identically to `f2d3efb`. Results and remaining limits are in the
[handoff](prototypes/evoh-b/HANDOFF.md) §1f/§7, the [daily contract](prototypes/evoh-b/DAILY_CONTRACT.md) and design
Appendix G. This is still not a production-readiness or retained-learning result.

**2026-12-16 daily-work tranche:** implemented the [daily improvement plan](improve-daily-plan.md) in
`prototypes/evoh-b`, preserving the existing general-harness work. Daily capture/distillation/resume, privacy,
spend estimates, honest check state, interactive capabilities and removal contracts are hardened. Added
operator-confirmed dispatch, a durable foreground-aware scheduler, git-identity/personal memory, declared task
environments and report/metric deliverables, and bounded recommendations with computed gates and rollback.
Recommendations/imports do not modify stream state; stream-internal learning remains automatic. Qualification
uses mock providers, real OpenCode/Git/Bubblewrap and fault controls at zero provider spend. Exact results and
remaining limitations are in the [handoff](prototypes/evoh-b/HANDOFF.md) §1e/§7 and
[daily contract](prototypes/evoh-b/DAILY_CONTRACT.md). Representative daily usefulness and real container-service
qualification remain separate; this is not a production-readiness or retained-learning result.

**2026-12-11 implementation-review update:** the [EvoH-B review remediation](work/evoh-b/review-remediation-20261211.md)
addresses the six Steps 1–6 findings and the main-arm selection audit recommendations. It adds
content-bound intervention evidence, continued-stream operation identities and spend-cap preservation.
Focused and broad fast L1 checks, real Maven scoring and both end-to-end mock checks pass, with no paid calls. Steps 7–9 and the later
research tranche remain pending; this update claims no new live usefulness or retained improvement. A second review's ten findings (intervention runs in the executor bank and fitness pools, repeated tasks in
continued streams, reflection inputs with ablations off, frontmatter-aware stripping, cap order, the leave-one-out
reference, add-one gating) are fixed with tests before the live check. Steps 7–9 then ran live ($18.73):
- B1 v2 answered 8 of 9 recorded analyses after a root output-limit fix, but missed the completeness and cost gates;
- Opus `#high` authored at 0.45× the cost of `#xhigh` with tied outcomes on 6 paired stages;
- a 2-block stream produced its first own lessons through add-one contrasts.

Opus `#high` is now the default improver author. After the B1 follow-ups, a second L3 run completed 9 of 9 analyses
and named the decisive difference in 8, at a mean $0.222 ($1.99).

- [evoh-b implementation](prototypes/evoh-b/HANDOFF.md) — Implement `prototypes/evoh-b/` from the [revised plan](docs/evoh_prototypeB.md) (revision 2.2) and operator decisions. **L1 remediation complete; L2 live checks passed (2026-12-09, $16.86 of the $75 budget; [report](work/evoh-b/live-qual-20261209/README.md)).** Phase 6 C10 and Phase 8 two-block qualification (a promoted generic parent, then agg k=2 from it) passed live; three defects found live (C10 against start-state failures, a genericity tag-marker mismatch, seeded credential left in kept gateway state) are fixed with tests. **Lifecycle evaluation of C11 programs and the improver library (2026-12-10, $78.58 of an approved $82; [report](work/evoh-b/live-lifecycle-20261210/README.md)):** every C11 call state ran live and the seed program was oracle-verified in natural use; forced ablations produced the only intervention evidence (B3 never bought an ablation: its trigger, B1 divergence, was 0 in every live context); a targeted check ran the improver lifecycle live from reflection through admission, retrieval, exposure and editor citation. Ten defects found live or while preparing live runs are fixed with tests, among them an idle block-end gateway losing its plugin, genericity layer 3 dropping skill descriptions and triggers, the B2 reflector seeing 500 characters of a diff, model-written lessons never retrieved, editor citations never detected, and a crash leaving seeded credentials and undercounting spend. Open: application and outcome association are shown by replay on the live data, not live; outcome association counts only a full pass; editors never wrote C11 programs. Two implementation reviews ([`review_a.md`](review_a.md): 13 findings; [`followup_review.md`](followup_review.md): 9 findings and 4 feedback-path gaps) were confirmed and remediated with tests on the production paths. The fixes cover: kernel-run code in Bubblewrap; one stream owner taking the lock before the ledger; immutable state versions plus a journal of commit-time model decisions (crash injection at every write, and a TLA+ model whose F1–F3 findings are fixed); persisted stream definitions with task-content digests; per-attempt artifacts; a budget envelope for executor-side sub-calls reserved before dispatch; delta-settled C10 continuations; oracle-gated C11 output; missing outcomes kept as missing; three-valued LID; task-level visibility rows; and improver-lesson channels. Remaining: the model-dependent L3 measurements (Phases 2–5) and the next tranche (agg-mode testing, persistent-archive streams, tuning visibility control, the experience bank and C11 programs). Deferred: TaskSpec stream tasks, PIT and conditioned-test purchases, sandboxing the executor's own shell; HOLDOUT/VAULT and causal levels 4–5 per `docs/evoh_prototypeB.md` §5.
