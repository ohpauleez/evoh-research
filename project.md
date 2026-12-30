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
- The [Freehand source integration](references/papers/freehand-sources.json) (S74, `arXiv:2612.02442v2`, `microsoft/FreeHand` pinned via HTTP snapshot) supplies a minimalist model-directed harness comparator (descriptive ~200-word prompt, single self-timed `bash` tool, editable `transcript.json` context and per-turn resource meter) for H2/H5/H7/H8/H9. Author-reported frontier gains over first-party harnesses and OpenCode `1.19.0` reverse in favor of structured first-party harnesses on lower-tier models (+11.0 pp pooled DiD reversal on Terminal-Bench 4). This motivates testing subtractive harness simplification and recipient-tier stratification alongside additive evolution; OpenCode V2 parity, cross-task persistent learning and host-level sandboxing remain separate project requirements. This is source synthesis, not a reproduction or an approved harness replacement.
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

- Which parts should evolve: prompts, tools, workflows, routing, memory policies, learning rules, or harness code? When does subtracting or simplifying preset rules and tools outperform additive harness growth?
- When does retaining non-improving candidates as research stepping stones help future search? Separate research-archive retention from promotion to the active harness.
- How can improvements be distinguished from task-specific overfitting and evaluation changes?
- Do improvements transfer across tasks and models—including across weaker local models versus frontier models—after counting their discovery cost?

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
- **Isolated H1+H2 research track (approved 2026-12-22):** Distinct, isolated effort focused specifically on H1 (experience-driven computation vs. equal-budget immediate inference, retention vs. plasticity, amortization) and H2 (small adaptive models as memory vs. non-parametric episodic retrieval and structured procedural documents), grounded in `concept.md`, `work/research-hypothesis-map/`, and `docs/lit-survey-and-experimental-review.md`, intentionally ignoring `evoh-a` and `evoh-b` results.
  - **Scope & mechanisms:** Keep all four H2 adaptive-model families as separate update locations — gradient parametric (MeMo/LoRA/Sleep), native dynamic memory state with frozen weights (Metis/TTT/Titans), compact context state (MEM1), and online continual learning (NetworkIDBD/plasticity) — compared against mandatory non-parametric baselines (no-memory, H1 equal-compute immediate inference, episodic RAG, REM/ExpeL/ACE structured procedural documents, shuffled-experience and DEV-only oracle-retrieval diagnostics).
  - **Compute & model pool:** Hybrid local + cloud split. Local workstation exposes an AMD Radeon RX 7900 XTX (`gfx1100`, 24 GiB VRAM) via `/dev/dxg` and ROCm (`/opt/rocm`) on WSL2 (32 logical CPUs, ~15.5 GiB WSL2 RAM visible) for serving and prototyping; larger training/evaluation runs (and Item 1 probes where local ROCm is problematic or Cloud CUDA is materially advantageous) use rented CUDA GPUs on AWS EC2, RunPod, or Vast.ai (e.g., L40 48 GB or RTX PRO 6000 MAX-Q), accounted separately. Recent local models include Muse Glimmer 1.5 (30B) and Ai2 DR-Tulu-2 (4B); Item 1 (`h1-h2-memory-feasibility`) proposes concrete memory-model and weak/strong executive candidates.
  - **Architecture & two-tier evaluation:** Start with a standalone executive harness behind a unified memory-service contract (pluggable into OpenCode later), evaluated first on a fast, high-power Tier-1 controlled longitudinal coding/API-evolution suite and then on Tier-2 grounded repository-SE transfer.
  - **2026-12-23 operator refinements (after Item 1 closeout):**
    - Split Item 2 into **Item 2a (`h1-h2-model-mechanisms-build`)** and **Item 2b (`h1-h2-protocol-and-tier1-suite`)**.
    - Standardize all new experiment/analysis code on **`transformers==5.27.1`** and port **`IAAR-Shanghai/Metis-4B`** onto `transformers 5.27.1` with strict parity verification against `5.4.0`; include `Metis-4B` in Tier 1.
    - Build and run a faithful **1B–4B MEM1** multi-turn RL (`<IS>` state-consolidation) implementation both **locally on RX 7900 XTX ROCm (1.5B–1.7B GRPO+LoRA)** and **on RunPod CUDA (3B–4B, credentials/tooling to be supplied)**.
    - Implement faithful **NetworkIDBD** (validated on noisy-feature / NoisyMNIST selectivity) and trial it both on a **lightweight memory gating/value head** and as an **experimental normalized meta-step-size optimizer on LoRA adapters**.
    - Build **Tier 1 in Python**, evaluate **`github-copilot/gpt-6-luna`**, **`github-copilot/gpt-6.1-sol`**, and a **local 4B executive (`Qwen/Qwen3-4B`)**, and build an **OpenCode V2 plugin** supporting all required agent-memory interactions during `opencode run` (with `headless-cli` fallback if needed).
  - **2026-12-29 operator refinements (queueing Item 3 & Nagini Tier-1 v2 prerequisite):**
    - Queued **Item 3 (`h1-h2-tier1-fixed-bank-study`)** on paid strata only (`github-copilot/gpt-6.1-sol#medium`, `github-copilot/gpt-6-luna#medium`) across all 10 pre-registered arms (local RX 7900 XTX adaptive memory backends active; local `Qwen/Qwen3-4B` executive deferred pending explicit follow-up approval). Phase-1 DEV `no_memory` calibration tripped **`SATURATED`** on all 4 triggers (`29/30` = `96.7%` overall, `9/10` = `90.0%` traps on both paid strata; `$0.90` total spend; `HOLDOUT`/`VAULT` untouched) and paused cleanly at `status: needs-input`.
    - Following [`saturation-decision-brief.md`](work/h1-h2-tier1-fixed-bank-study/saturation-decision-brief.md), operator selected **`Nagini 1.3.1` (Mode 1 single-file Nagini-native stateful Python + BenchProofer mechanical gates + brief de-leakage on `v2_application`/`retention_reprobe`)** across the exact 108-episode structure (`36` DEV / `48` HOLDOUT / `24` VAULT, Williams $2k=10$), de-risked first with a 6-task DEV micro-probe and queued as prerequisite work item **`h1-h2-tier1-verified-suite-upgrade`** (keeping `h1-h2-tier1-fixed-bank-study` paused until Tier-1 v2 passes DEV calibration).
    - Upfront file/path access approved for `project.md`, `work/h1-h2-tier1-verified-suite-upgrade/`, `work/h1-h2-tier1-fixed-bank-study/`, `work/index.yaml`, `references/papers/h1-h2-memory/`, `work/h1-h2-protocol-and-tier1-suite/`, `work/h1-h2-model-mechanisms-build/`, `work/h1-h2-memory-feasibility/`, `tooling/h1-h2-feasibility/` (including installing `nagini==1.3.1` ~300 MiB into `tooling/h1-h2-feasibility/toolchains/nagini-venv`), `/tmp/opencode/h1-h2-runs/`, `/usr/bin/bwrap`, `/usr/lib/jvm/java-17-openjdk-amd64`, `/opt/rocm` + `/dev/dxg`, and `/home/paul/.local/bin/z3`.
  - **Documented unqueued follow-on horizon (Items 4–5 + deferred local-executive Item 3 follow-up — NOT currently queued in Pending Work):**
    - *Item 3 local-executive follow-up (unqueued, requires explicit approval before starting):* Run `local/Qwen/Qwen3-4B` (and optional local 30B) against the exact same Item 3 frozen SHA-256 DEV banks on HOLDOUT.
    - *Item 4 (unqueued):* Tier-1 **closed-loop long-horizon study** — longitudinal own-experience accumulation measuring forgetting, retrieval dilution, fact/API correction, late-stream fresh-learning plasticity / primacy-bias probes, replay capacity vs. replay ratio, Sleep/NetworkIDBD consolidation, and complete-cost amortization curves.
    - *Item 5 (unqueued):* **Tier-2 grounded repository-SE transfer** — validate surviving Tier-1 mechanisms on real repository maintenance tasks (independent of `evoh-a`/`evoh-b`) and optionally expose winning backends through an OpenCode V2 plugin adapter.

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
- [evoh-b implementation](prototypes/evoh-b/HANDOFF.md) — Built "Prototype B" (`prototypes/evoh-b/`) from the [design specification](docs/evoh_prototypeB.md) (rev. 2.2), an archive-based evolutionary harness with OpenCode plugin, Python sidecar, TLA+-checked immutable state commits, Bubblewrap sandboxing, C10/C11 hooks, and general-harness configuration/TaskSpec support. Completed L1 review remediations and live L2/L3 qualification across [2026-12-09 L2 checks](work/evoh-b/live-qual-20261209/README.md) ($16.86: C10 and two-block stream inheritance), [2026-12-10 lifecycle evaluation](work/evoh-b/live-lifecycle-20261210/README.md) ($78.58: C11 program states, forced vs. B3 ablations, and improver-library lifecycle), and [2026-12-11 review remediation & Steps 7–9](work/evoh-b/review-remediation-20261211.md) ($20.72: [B1 v2 L3](work/evoh-b/b1-l3-20261211-r2/README.md) completed 9/9 analyses at mean $0.222; [Opus `#high` vs. `#xhigh` replay](work/evoh-b/opus-replay-20261211/README.md) achieved 0.45× cost with tied outcomes on 5/6 pairs and became the default improver author; [2-block live check](work/evoh-b/live-check-20261211/README.md) produced the first stream-authored lessons and 3 `intervention-supported` components via add-one contrasts).
  * **Daily-work tranche, remediation & harness gate redesign (2026-12-16)** — Hardened daily capture/distillation/resume, privacy, operator-confirmed dispatch, foreground-aware scheduling, git-identity/personal memory, declared task environments, and bounded recommendations at zero provider spend ([handoff §1e–§1g](prototypes/evoh-b/HANDOFF.md), [daily contract](prototypes/evoh-b/DAILY_CONTRACT.md), [install guide](prototypes/evoh-b/INSTALL.md)). Remediated all read-only review findings (1 Critical, 5 unintended stream-lane changes, 14 High, ~45 Medium/Low), restoring C10 replay parity (`docs/evoh_prototypeB.md` Appendix G), and replaced the miscalibrated daily promotion gate with an exact permutation test under Luna `#medium` (3 trials, looks at 12/20/30 tasks, immutable accumulated evidence, daily-model insight and transfer report, ~$6–8 expected per candidate; Appendix H). Not a production-readiness or retained-learning claim.
  * [evoh-b LID evaluation](work/evoh-b/lid-eval/README.md) (2026-12-17 to 2026-12-22) — Tested whether `harness-cg`'s locally in-distribution (LID) hypothesis holds in `evoh-b`'s adaptation (explicit C11 programs + hooks), along with causal contribution (L4), retained improvement on held-out tasks (L5), and compositional generalization, using a fresh sealed prospective pool of single faults and composites ([literature](work/evoh-b/lid-eval/literature.md), [pre-registration](work/evoh-b/lid-eval/protocol/preregistration.md)). Across Stage A ($70.22), pre-Stage-B program hooks and probe-mode updates, Stage A′ ($14.62), Pilot B ($9.13), and Stage B Slices 1–4 (S2 dropped), the pre-registered verdict is **Falsified (Condition 2, micro family)** ([final report](work/evoh-b/lid-eval/results/stage-b/final.md)): Condition 1 and transfer (LID-3a) hold, while program sub-calls lose reliability on new tasks (exploratory HOLDOUT probe points to generator shift), whole-file context beats bounded slices (reversing LID-5), and no mechanism (LID-4), composition (CG-1), causal (CAUS-1/CAUS-2), or retained-learning (RET-1:s1, +0.025) claim was shown. Re-sealed task pools and repaired committed task archives are retained while raw evaluation results were deleted ([data record](work/evoh-b/DATA.md)).
- [h1-h2-memory-feasibility](work/h1-h2-memory-feasibility/README.md) — Isolated H1+H2 feasibility foundation: audited all four H2 adaptive-memory families + mandatory non-parametric/H1 baselines (15 newly archived primary PDFs, 44 verified SHA-256 hashes), evaluated <=4B/<=1B memory models plus Muse Glimmer 1.5 (30B), Ai2 DR-Tulu-2 (4B), and NVIDIA Nemotron Dory2.0 (4B), measured live local WSL2 ROCm (`gfx1100` RX 7900 XTX) serving, co-residency/swap, <=1B LoRA (7.45 s/64 pairs), Sleep-proxy, live `Metis-4B` native state (under `transformers==5.4.0`, 16.02 MiB fixed state), MEM1 `<IS>` overhead, and NetworkIDBD+CBP at $0.00 cloud spend and 29.54 GiB storage, and delivered the unified full-cost/parametric amortization model, Go/No-Go Matrix, standalone Memory-Service Contract draft, and Item 2 handoff. Independent fresh-context review accepted (`accomplished`).
- [h1-h2-model-mechanisms-build](work/h1-h2-model-mechanisms-build/README.md) — Unified `transformers==5.27.1` mechanism engineering, parity, faithfulness gates, and bounded trials (strictly isolated from `evoh-a`/`evoh-b`, `32.50 GiB` < `100 GiB` under gitignored `tooling/`, `~$5.49` cumulative est. RunPod spend < `$15`, `0` pods / `0` volumes remaining): (1) ported `Metis-4B` onto `transformers==5.27.1` with `0` missing/unexpected keys, `0.0` same-version prefill/decode parity, `100%` (`4/4`) top-1 argmax & character-exact answer parity vs. `5.4.0` (`3.76×` faster commit, operator-accepted `0.2266` upstream FP32 `l2norm` BF16 drift), and all 9 hardened state-isolation/staged-atomicity/`_apply()` guards verified (**promoted**); (2) built faithful `ScalarNetworkIDBD` + verbatim Dohare Eq. (1) CBP passing all 3 Gate 1 streams vs. 6-LR sweeps including provably linearly inseparable `NoisyXOR64x64` (`sig_mse=0.1629`, `52.21×` alpha ratio, `1.01%` outer leakage) and proving `19×–100×` lower counterfactual distractor sensitivity in Trial A (**promoted** for gating heads), while honestly rejecting unpreconditioned `NormalizedMetaStepLoRAOptimizer` in Trial B (`0.000` recall); (3) built faithful multi-turn MEM1 RL (clipped tokenwise Schulman KL, exact rollout token IDs, `TagStoppingCriteria`, strict `p == g` EM, verified `top_k=0` / `active_logits_processors=[]` on local 1.5B unlocking `K=2: 0.0000 → 0.5000` sub-acc / `0.4167` EM with `0.0%` KL clipping as diagnostic comparator; RunPod H100 `Qwen/Qwen3-4B` `0.5833 → 0.7639` sub-acc / `0.4167 → 0.6667` EM, `9` wins / `0` regressions, `K=4: 0.9167` EM, `K=8: 0.37×` peak tokens — **promoted** as primary Family-3 arm). Delivered [`mechanism-readiness-report.md`](work/h1-h2-model-mechanisms-build/mechanism-readiness-report.md), resolved all Item 1 bookkeeping items, passed 10/10 tightened validator checks, and closed out after independent `review-work` + `gpt-6.1-sol#high` audits and `$0.00` local closeout fixes.
- [h1-h2-protocol-and-tier1-suite](work/h1-h2-protocol-and-tier1-suite/README.md) — Isolated H1+H2 experimental infrastructure & pre-registration natively on `transformers==5.27.1` and `opencode v2.4.5` (`40.30 GiB < 100 GiB` under gitignored `tooling/`, `$0.00` cloud GPU spend, `$0.070554` reconciled paid DEV smoke spend across 8 calls, zero HOLDOUT/VAULT exposure): delivered (1) dual-token `RLock`-serialized 8-operation Memory-Service HTTP sidecar covering all non-parametric baselines (incl. BM25 + MIT `BAAI/bge-small-en-v1.5` dense RRF) and all 6 live ROCm GPU adaptive backends (`memo_lora_0.5b` 3-stage, `sleep_replay_0.5b`, `networkidbd_gating`, `mem1_4b`/`mem1_1.5b` 0-VRAM frozen CPU queries, `metis_4b` w/ empty-state snapshot fix); (2) strict TypeScript OpenCode V2 memory plugin (`@opencode/plugin@2.4.5`, exact `memory_query`/`memory_status` IDs, `ctx.shell.hook("create.before")` `bwrap` filesystem isolation preserving realistic `online_logged` networking, `era` & `retrieval_decisions` wiring, hard input-char & complete `cache.write`+`reasoning` shadow-USD guards), hardened `/grader_ro`+`/grader_out` oracle grader, `GPUCoordinator` stateful `metis_4b` swap + `SIGKILL` restore, symmetrical local & paid H1 multi-attempt controllers, and unit-tested `headless-cli` fallback; (3) 108-episode Python Tier-1 longitudinal suite (`36` DEV / `48` HOLDOUT / `24` VAULT across 6 novel synthetic packages, `0/108` starter false passes, `108/108` gold passes in `0.157s` median, `28/28` migration/interference distractors rejected, exact Williams $2k=10$ balance and `34`/`14` retention gaps); (4) isolated [`tier2-transfer-boundary.md`](work/h1-h2-protocol-and-tier1-suite/tier2-transfer-boundary.md) and SHA-256-sealed [`preregistration-protocol.md`](work/h1-h2-protocol-and-tier1-suite/preregistration-protocol.md) + `data/protocol-spec.json`. Closed out after two independent `review-work` audits, `$0.00` accounting/grader/wiring remediations, and 10/10 hardened live `validate-artifacts.py` v2 pass.
- [h1-h2-tier1-verified-suite-upgrade](work/h1-h2-tier1-verified-suite-upgrade/README.md) — Unblocked Item 3 after v1 DEV ceiling saturation (`96.7%`) by building, certifying, DEV-calibrating, and SHA-256-sealing **Tier-1 v2.1** (`protocol_spec_v2_sha256 = f7c12fd9a5132736...`, strictly isolated from `evoh-a`/`evoh-b` and untouched Item 2b/Item 3 tracked trees; `40.64 GiB < 100 GiB` total `tooling/`, `$0.00` cloud GPU spend, `$5.162178 / $10.00` total cumulative paid shadow-API spend across all 185 attempts, zero `HOLDOUT`/`VAULT` solver exposure): (1) installed isolated `nagini==1.3.1` + bundled Z3 `4.8.7` + `pytest==9.2.0` (`tooling/h1-h2-feasibility/toolchains/nagini-venv`, `173.7 MiB`, OpenJDK 17 inside `bwrap`) and deterministic AST ghost-contract eraser `src/nagini_runtime_strip.py` (5/5 controls pass); (2) built standalone `src/nagini_grader.py` & `src/v2_runner.py` enforcing full-closure Nagini Silicon + hidden `test_family_contract.py` modular entailment + AST-erased hidden `pytest`, pure-erasable `@Ghost` & terminating candidate-helper guards (21/21 soundness-bypass rejections, `used_frozen_pure_shortcut` diagnostic, restart-unique `V2SpendJournal`, 5/5 live `pytest` pass in `61.89s`); (3) passed 6-family local gate (`7/7`) + 6-episode DEV micro-probe (`admitted=True`, `$0.5048`); (4) certified all `108/108` (`36` DEV / `48` HOLDOUT / `24` VAULT across `F1–F6`, `28/28` migration+trap episodes upgraded to recursive `@Pure` + iterative reference gold patches under operator-approved Option A v2.1) `G-VERIFY` gold passes (median `11.538s`, max `26.03s`, `0` timeouts), `108/108` `G-DIFF`, `28/28` `G-MUT`, `0` brief/oracle leaks, `max_cross_split_jaccard=0.8358 < 0.90`, exact Williams $2k=10$ manifests (`34`/`14` retention gaps), and `561/561` SHA-256 round-trip verified archives (`suite-v2-dev.tar.zst`, `suite-v2-heldout.tar.zst`); (5) passed all pre-declared 30-episode DEV calibration gates (`admitted=True`, `0` infra errors: `gpt-6-luna#medium` `11/30 = 36.67%` overall / `3/10` traps / `+9` oracle recovery; `gpt-6.1-sol#medium` `19/30 = 63.33%` overall / `7/10` traps / `+10` oracle recovery; `14` Luna & `7` Sol `nagini_failed_pytest_passed`); (6) delivered [`handoff-to-item3.md`](work/h1-h2-tier1-verified-suite-upgrade/handoff-to-item3.md), passed `8/8` `validate-artifacts.py --mode full`, and closed out with unanimous dual independent approval (fresh-context `review-work` `accomplished` + cross-model `gpt-6.1-sol#high` `APPROVE`).

# Pending Work

- [h1-h2-tier1-fixed-bank-study](work/h1-h2-tier1-fixed-bank-study/README.md) (status: needs-input) — Paused after Phase-1 DEV `no_memory` calibration tripped `SATURATED` on v1 (`29/30` = `96.7%` overall, `9/10` = `90.0%` traps on `gpt-6-luna#medium` and `gpt-6.1-sol#medium`; `$0.90` total spend; `HOLDOUT`/`VAULT` untouched). Prerequisite `h1-h2-tier1-verified-suite-upgrade` is now complete and sealed (`protocol_spec_v2_sha256 = f7c12fd9a5132736...`); ready for operator confirmation to amend and resume Item 3 on Tier-1 v2.1 per [`handoff-to-item3.md`](work/h1-h2-tier1-verified-suite-upgrade/handoff-to-item3.md).
