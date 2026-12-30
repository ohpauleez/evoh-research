# Literature survey and experimental review

**Review date:** 2026-12-01

**Project inputs:** [concept.md](../concept.md), [project.md](../project.md)

**Existing evidence:** [source register](../work/research-hypothesis-map/sources.md), [evolutionary-search and harness-improvement review](../work/research-hypothesis-map/evolutionary-harness-review.md)

## Executive assessment

The most consequential missing literature concerns **when accumulated experience becomes harmful, how to distinguish learning from additional search, and how to select improvements without overestimating their value**.

The project already anticipates many of these issues. The research below supplies concrete evidence, stronger comparison methods, and reasons to refine the experimental design before adding architectural complexity.

The main recommendations are:

1. Add structured experience documents as an inexpensive, credible memory baseline before learned memory control.
2. Measure negative transfer, retention, and the ability to learn new information after prolonged use.
3. Evaluate memory separately by recipient model, task difficulty, and task order.
4. Separate current-task search gains from retained gains on future tasks, using matched-budget repeated-sampling controls.
5. Separate research-archive retention from promotion to the active harness.
6. Track evaluator exposure and the future workload needed to repay discovery and adaptation costs.

These are refinements to the existing hypotheses and candidate experiments, not separately approved implementation work items. Published findings below are author-reported; this review did not reproduce their experiments.

## 1. Extracted citations and existing coverage

`concept.md` contains **25 distinct arXiv citations**, plus slides, lab articles, repositories, and product references. The following inventory extracts the paper identities and identifiers; it is not a new full-text validation of every cited work.

| Area | Extracted paper citations |
| --- | --- |
| Harness architecture and recursion | [Harness² — 2610.14224](https://arxiv.org/abs/2610.14224); [harness-cg / Language Model Harnesses can be Compositional Generalizers — 2611.28298](https://arxiv.org/abs/2611.28298); [LIFE — 2604.12874](https://arxiv.org/abs/2604.12874); [EvoHarness-RL — 2608.05446](https://arxiv.org/abs/2608.05446); [Gödel Agent — 2410.04444](https://arxiv.org/abs/2410.04444); [Prime Agent — 2608.23552](https://arxiv.org/abs/2608.23552) |
| Memory and runtime learning | [MeMo — 2605.15156](https://arxiv.org/abs/2605.15156); [Metis — 2607.26760](https://arxiv.org/abs/2607.26760); [MemRL — 2601.03192](https://arxiv.org/abs/2601.03192); [MEM1 — 2506.15841](https://arxiv.org/abs/2506.15841); [Mem-α — 2509.25911](https://arxiv.org/abs/2509.25911) |
| World models and compact learned artifacts | [Qwen-AgentWorld — 2606.24597](https://arxiv.org/abs/2606.24597); [CWM — 2510.02387](https://arxiv.org/abs/2510.02387); [EB-JEPA — 2602.03604](https://arxiv.org/abs/2602.03604); [H-JEPA — 2610.06805](https://arxiv.org/abs/2610.06805); [Counterfactual World Models — 2611.24778](https://arxiv.org/abs/2611.24778); [OpTTA — 2610.35636](https://arxiv.org/abs/2610.35636); [Program-as-Weights — 2607.02512](https://arxiv.org/abs/2607.02512) |
| Evolutionary discovery | [AlphaEvolve — 2506.13131](https://arxiv.org/abs/2506.13131); [CodeEvolve — 2605.04677](https://arxiv.org/abs/2605.04677); [ShinkaEvolve — 2509.19349](https://arxiv.org/abs/2509.19349); [AlphaResearch — 2511.08522](https://arxiv.org/abs/2511.08522); [LEVI — 2605.09764](https://arxiv.org/abs/2605.09764); [LoongFlow — 2512.24077](https://arxiv.org/abs/2512.24077) |
| Survey | [A Survey of Self-Evolving Agents — 2507.21046](https://arxiv.org/abs/2507.21046) |

### Identity and coverage notes

- The concept's “neurosymbolic LM harnesses” link and `harness-cg` identify the same work, not two independent sources.
- Alberta Plan slides and the NetworkIDBD lab article are additional background sources. Their evidence types differ from evaluated agent-system papers.
- OpenEvolve and Millennium Harness are repository references in the concept; the concept does not supply separate paper citations for them.
- The existing source register covers 31 sources, including GEPA and Continual Harness beyond the concept's citations. Those two are already reviewed comparators, not new omissions identified here.
- “Missing” in this review means absent from the concept's paper citations and, for the principal additions, absent from the inspected research-map coverage. It does not imply a systematic search of every project artifact or the entire literature.

## 2. Highest-priority missing research

### 2.1 Memory can hurt even when retrieval is correct

**Chen et al., [REM: What to Store, When to Recall, What to Forget in Experience Memory for Coding Agents](https://arxiv.org/abs/2610.27377), 2026.**

**Evidence depth:** selected full text, especially §§4–6, outcome tables, and limitations; arXiv v1.

This is particularly close to the project's first experience-reuse comparison. Its phase-structured documents organize experience around localizing, understanding, fixing, and verifying a defect. A second tier supplies implementation detail on an observed struggle signal, then evicts that record after one exposure.

Important findings and qualifications:

- Structured, phase-oriented experience documents perform better in the reported conditions than simply injecting summaries or raw trajectories.
- Reported resolution rises from **24.9% to 27.6%**, with **17% lower cost-weighted token use**.
- The reported paired resolution difference is **not statistically significant**, with exact McNemar `p = 0.22`. The study reports 99 tasks and three replicates for its main comparison; repeated runs of the same tasks should not be mistaken for wholly independent task samples.
- The document-only condition reaches **26.9%**. The more elaborate recall mechanism adds relatively little beyond that simpler condition.
- A five-model sweep suggests memory helps some recipients but harms the strongest ones. Most sweep conditions have only one replicate, so the result is directional rather than a universal capability threshold.
- The study reuses a **fixed experience pool**, rather than establishing sustained learning from an agent's continually growing history.
- All labeled related trajectories come from the same repository as their evaluation task. Cross-repository transfer and aging of stored fixes remain open.
- Retrieval comparisons use the benchmark's reported configurations for other systems; they do not fully isolate representation under a shared embedder and reranker.

**Experimental consequence — H2, H3, H5; A1/A4:** add a structured-document-only comparator before learned memory policies. Evaluate memory separately for each recipient model. Measure cost reduction and solve-rate change independently.

An especially useful diagnostic is **oracle-selected memory versus ordinary retrieval**: if even correctly selected experience hurts, improving retrieval is not the next intervention. An oracle retrieval condition selects the related experience; it does not permit final-test answers or grader feedback to enter the solver.

### 2.2 External memory relocates the stability–plasticity problem

**Hu, Long and Wang, [When Continual Learning Moves to Memory: A Study of Experience Reuse in LLM Agents](https://arxiv.org/abs/2604.27003), 2026.**

**Evidence depth:** selected full text, especially §§2–4 and limitations; arXiv v1.

The study separates the representation of an experience from its organization and retrieval. Its findings include:

- Detailed trajectories can outperform abstract insights within a task family yet transfer worse across families.
- Negative transfer disproportionately affects harder cases.
- A memory organization with strong forward transfer can simultaneously cause forgetting on earlier tasks.
- Old memories need not be deleted: growing, repetitive memory can make them harder to retrieve through memory dilution and retrieval competition.
- More granular storage and more frequent retrieval are not universally better.

Evidence is bounded: two environments, one task pair per environment, a particular retrieval setup, and two runs per condition. These are controlled ALFWorld/BabyAI results, not established Java repository effects.

Two complementary studies strengthen the motivation:

- **Xiong et al., [How Memory Management Impacts LLM Agents: An Empirical Study of Experience-Following Behavior](https://arxiv.org/abs/2505.16067), 2025.** Abstract and targeted primary-source passages identify error propagation and misleading reuse of apparently successful executions. Success at the source task does not establish reusable procedural value.
- **Tang et al., [Understanding and Mitigating Inference-Time Overreliance Using Agentic Memory](https://arxiv.org/abs/2610.07311), 2026.** Abstract inspection identifies particularly harmful reuse under partial query–memory overlap, including when memory is benign, correctly stored, and appropriately retrieved. The proposed MEMTRIM intervention warrants deeper inspection before adoption.

**Experimental consequence — H1–H3; A1/A2:** use task streams with controlled similarity and procedural differences. Measure:

- forward transfer to new tasks;
- retention on earlier task families;
- previously solved cases broken by memory;
- difficult cases helped or harmed;
- retrieval diversity as the store grows.

For Gson/Jackson, “similar-looking task, different required procedure” is a valuable stress condition. Task-family order should be counterbalanced, and difficulty strata should be established independently of the intervention's outcomes.

### 2.3 Continual learning can lose the ability to learn new information

**Dohare et al., [Loss of plasticity in deep continual learning](https://www.nature.com/articles/s41586-024-07711-7), Nature 632, 768–774, 2024.**

**Evidence depth:** selected full text, including supervised-learning experiments, RL experiments, and the continual-backpropagation mechanism.

This is a central omission given the importance of NetworkIDBD and continual adaptation. The paper distinguishes **forgetting old knowledge** from **losing the capacity to acquire new knowledge**. In its supervised-learning and RL experiments, extended training can reduce plasticity. Continual backpropagation selectively reinitializes low-utility units; regularization and shrink-and-perturb methods supply relevant alternatives.

Related: **Nikishin et al., [The Primacy Bias in Deep Reinforcement Learning](https://proceedings.mlr.press/v162/nikishin22a.html), ICML 2022.** Abstract and targeted primary-source passages show that early experience can disproportionately constrain later learning. Partial resets while preserving replay improve results in the tested control domains.

Neither study establishes that the same interventions will help an auxiliary language-memory model. The relevant contribution is a failure mode and a set of candidate controls, not a reason to reset arbitrary model components by default.

**Experimental consequence — H1–H3:** a parametric-memory experiment needs retention probes and **fresh-learning probes after substantial use**. Compare adaptation rate against a fresh or appropriately reset learner given comparable available experience. Early gains alone cannot establish sustainable online learning.

### 2.4 Experience reuse has strong non-parametric predecessors

**Zhao et al., [ExpeL: LLM Agents Are Experiential Learners](https://arxiv.org/abs/2308.10144), AAAI 2024.**

Targeted primary-source passages establish a useful protocol distinction: ExpeL separates experience collection from evaluation on **unseen tasks with a single attempt**. It combines retrieved successful trajectories with insights distilled from successes and failures. Experience collection includes retries, which belong in total cost accounting.

**Zhang et al., [Agentic Context Engineering: Evolving Contexts for Self-Improving Language Models](https://arxiv.org/abs/2510.04618), 2025/2026.**

Targeted methodology and limitation passages describe structured, incremental playbook updates rather than repeated monolithic context rewrites. Its limitations recognize dependence on reflector quality and that richer context is not universally useful. Its online sequential prediction-then-update protocol should be distinguished from offline context optimization.

**Shinn et al., [Reflexion: Language Agents with Verbal Reinforcement Learning](https://arxiv.org/abs/2303.11366), NeurIPS 2023**, supplies an important within-task reflection comparator.

**Experimental consequence — H1–H3, H7:** distinguish:

1. reflection that improves another attempt at the current task;
2. retained examples or lessons that help a new task;
3. learned policies for managing those examples;
4. parameter updates that retain useful experience.

ExpeL-style reuse and ACE-style incremental lessons are credible low-cost comparison arms for the first prototype. Their published gains do not establish Java transfer or justify omitting acquisition, reflection, and context-ingestion costs.

### 2.5 Harness search needs stepping stones as well as an incumbent

**Zhang et al., [Darwin Gödel Machine: Open-Ended Evolution of Self-Improving Agents](https://arxiv.org/abs/2505.22954), 2025, revised 2026.**

Targeted primary-source methodology and transfer passages describe an archive of evolving coding agents and tests across models and benchmarks. Its analysis identifies lower-performing ancestors that precede useful descendants.

Important scope: archive maintenance and parent selection are fixed in the described system. Agent-code improvement does not mean every level of the improvement process changes. Staged benchmark evaluation during search also differs from untouched final transfer assessment.

**Hu, Lu and Clune, [Automated Design of Agentic Systems](https://arxiv.org/abs/2408.08435), ICLR 2025**, is another missing direct predecessor, with code-defined agent search and bounded cross-domain/model transfer results. Expressiveness of the code search space does not establish that the search algorithm can discover every useful agent design.

**Experimental consequence — H6–H8; A5:** separate **research-archive retention** from **promotion to the active harness**. An incumbent comparison can prevent regressions in daily work while an archive retains potentially useful stepping stones.

Compare archive search against incumbent-only search under matched complete budgets. Evaluate transferred artifacts after search stops. Distinguish transfer of a discovered agent artifact from evidence that the improvement procedure itself becomes progressively better.

### 2.6 Repeated sampling is a demanding baseline for learning through computation

**Brown et al., [Large Language Monkeys: Scaling Inference Compute with Repeated Sampling](https://arxiv.org/abs/2407.21787), 2024.**

Abstract and targeted primary-source passages show that repeated sampling substantially increases solution coverage on coding and proof tasks without persistent learning. Selecting the correct candidate remains a separate bottleneck.

**Experimental consequence — H1, H6, H7:** alongside equal-budget search controls, include a **future-task evaluation after adaptation stops**. A system that solves more current tasks through more attempts has demonstrated useful search; retained learning requires a subsequent benefit.

Report oracle coverage separately from success achieved by the deployable selection mechanism. Hidden final tests cannot act as the practical selector during search.

## 3. Missing research that should shape later experiments

Unless otherwise stated, these entries are based on abstracts and targeted primary-source passages, not a complete full-text audit or implementation inspection.

| Research | Critical finding or distinction | Experimental consequence |
| --- | --- | --- |
| **Janner et al., [When to Trust Your Model: Model-Based Policy Optimization](https://arxiv.org/abs/1906.08253), NeurIPS 2019** | Short model rollouts branched from real experience can outperform long simulated rollouts; model error and policy shift matter. Theoretical improvement bounds depend on assumptions and do not provide a blanket justification for model use. | **H4:** begin with one-step/short-rollout comparisons. Measure whether planning exploits prediction errors, including at branches and exceptions. Preserve direct/reference execution as a comparator. |
| **Grimm et al., [The Value Equivalence Principle for Model-Based Reinforcement Learning](https://arxiv.org/abs/2011.03506), NeurIPS 2020** | Models can be equivalent for specified planning operations without reproducing every state transition. Equivalence is relative to policy and value-function sets. | **H4/H8:** compare full-state prediction with compact decision-relevant prediction. Planning value may justify a smaller target than VM-state simulation. Test transfer when the planning queries change. |
| **Sun et al., [Learning to (Learn at Test Time): RNNs with Expressive Hidden States](https://arxiv.org/abs/2407.04620), 2024/ICML 2025**, and **Behrouz et al., [Titans: Learning to Memorize at Test Time](https://arxiv.org/abs/2501.00663), NeurIPS 2025** | A model can serve as dynamically updated memory within a sequence architecture. FLOP efficiency need not imply wall-clock efficiency. | **H2:** these inform memory mechanisms, but do not establish a drop-in persistent memory service for a frozen provider model. Measure update latency, persistence semantics, capacity, and interface feasibility. |
| **Ong et al., [RouteLLM: Learning to Route LLMs with Preference Data](https://arxiv.org/abs/2406.18665), 2024/ICLR 2025** | Supervised routing can improve quality–cost tradeoffs; domain shift and router choice matter. The principal formulation routes between strong and weak model classes. | **H5:** compare contextual supervised routing with fixed routing and bandits before attributing benefit to runtime RL. Train against independently assessed software outcomes where possible. |
| **Choi, Zhu and Li, [Debate or Vote: Which Yields Better Decisions in Multi-Agent Large Language Models?](https://arxiv.org/abs/2508.17536), NeurIPS 2025** | Independent majority voting explains much of the gain attributed to debate in tested NLP settings. Its theoretical result depends on its belief-update assumptions. | **H5:** compare independent review/ensembling with interactive debate. For code, use independently checked candidate selection rather than assuming a literal patch majority vote is meaningful. Count reviewer calls and measure error overlap. |
| **Huang et al., [Large Language Models Cannot Self-Correct Reasoning Yet](https://arxiv.org/abs/2310.01798), ICLR 2024** | Intrinsic self-correction can degrade tested reasoning performance; feedback availability and matched response budgets change conclusions. | **H6/H7:** distinguish model reflection from reflection grounded in execution or proof feedback. This is a comparator requirement, not a universal conclusion about newer models or all tasks. |
| **Blum and Hardt, [The Ladder: A Reliable Leaderboard for Machine Learning Competitions](https://proceedings.mlr.press/v37/blum15.html), ICML 2015**, and **Dwork et al., [Generalization in Adaptive Data Analysis and Holdout Reuse](https://arxiv.org/abs/1506.02629), 2015** | Repeated adaptive access can overfit a holdout even when labels remain hidden. Specialized feedback mechanisms have guarantees under their stated conditions. | **H6/H7:** track evaluator exposure. A suite repeatedly consulted for selection is development evidence; reserve a separate final assessment. Do not equate ordinary repeated significance testing with a proved reusable-holdout mechanism. |
| **Gao, Schulman and Hilton, [Scaling Laws for Reward Model Overoptimization](https://proceedings.mlr.press/v202/gao23h.html), ICML 2023** | More optimization against a learned proxy can eventually reduce the designated gold score. Evidence uses a synthetic reward-model setup. | **H3/H6/H7:** measure independent outcome versus search/adaptation intensity, rather than only the maximum proxy score. Study proxy-ranking quality on descendants, not just initial candidates. |
| **Russell and Wefald, [Principles of Metareasoning](https://doi.org/10.1016/0004-3702(91)90015-C), 1991** | Computations can be selected by their expected effect on eventual action quality, accounting for time and resource cost. Estimating that value is itself a bounded-computation problem. | **H5/H6/H9; A4:** study selection, escalation, review, and stopping can share a value-of-computation formulation. Compare its approximation with simple schedules and charge controller overhead. |
| **Sutton, Precup and Singh, [Between MDPs and semi-MDPs: A Framework for Temporal Abstraction in Reinforcement Learning](https://doi.org/10.1016/S0004-3702(99)00052-1), 1999**, and **Sutton et al., [Horde: A Scalable Real-time Architecture for Learning Knowledge from Unsupervised Sensorimotor Interaction](https://www.ifaamas.org/Proceedings/aamas2011/papers/A6_R70.pdf), 2011** | Options formalize extended actions; generalized value functions formalize predictive knowledge learned from shared experience. | **H8/H9:** operationalize OaK with explicit initiation/termination conditions and measurable predictive questions. Small telemetry or recovery predictors are plausible early targets. Robotics results do not establish agent-harness transfer. |
| **Alshiekh et al., [Safe Reinforcement Learning via Shielding](https://arxiv.org/abs/1708.08611), AAAI 2018** | A separate synthesized mechanism can enforce specified temporal properties while a policy learns, subject to the abstraction and specification. | **H9/A6:** compare learned recovery with and without a small checkable controller boundary. Measure intervention and recovery effects; guarantees remain property-specific and depend on the modeled interface. |

### Additional methodological references

**Fedus et al., [Revisiting Fundamentals of Experience Replay](https://proceedings.mlr.press/v119/fedus20a.html), ICML 2020.** The paper separates replay capacity from the ratio of learning updates to experience collected and shows algorithm-dependent effects. For H1/H3, replay volume and update intensity should be separate variables: more computation per observation is not automatically beneficial.

**Zhu et al., [SWE Context Bench: A Benchmark for Context Learning in Coding](https://arxiv.org/abs/2602.08316), 2026.** This benchmark explicitly studies related repository tasks, with 1,100 experience tasks and 376 related tasks across 51 repositories in the inspected v3 description. It provides a protocol reference for experience reuse. Its claims about helpful summaries should be read alongside REM's different-agent results, which do not reproduce the same oracle-summary benefit. Adopting its instances requires the same availability, semantics, independence, and suitability checks as other benchmark candidates.

### Secondary research leads: synthetic experience and data retention

Two additional sources inspected during discovery are relevant to future replay or simulated-experience studies, but are less direct evidence for the initial harness experiment:

- **Alemohammad et al., [Self-Consuming Generative Models Go MAD](https://arxiv.org/abs/2307.01850), ICLR 2024.** Studies degradation in generative-model feedback loops, primarily with image models and specified real/synthetic-data regimes.
- **Gerstgrasser et al., [Is Model Collapse Inevitable? Breaking the Curse of Recursion by Accumulating Real and Synthetic Data](https://arxiv.org/abs/2404.01413), 2024.** Shows that accumulating prior real and generated data can avoid collapse in its tested settings, with a bounded-error result in a specified linear-model framework.

These papers should be considered together. They do not prove that verified experience generation in an interactive environment must collapse, nor that retaining an ever-growing archive guarantees useful learning. Their experimental implication is to record data provenance and compare replacement, accumulation, and bounded replay policies when synthetic experience becomes a substantial training input. Compute and storage growth remain part of that comparison.

## 4. Clarifications within the existing citations

### 4.1 Metis is a distinct memory intervention

**[Metis: Memory Foundation Model](https://arxiv.org/abs/2607.26760), arXiv v2.** Selected full text was inspected, including the abstract, introduction, and architecture description.

Its abstract explicitly states:

> “At inference time, all learned model weights remain frozen, while the native memory states are autonomously transformed through standard forward computation.”

This is a gradient-free persistent-state update, not online gradient training of the learned weights. The introduction also acknowledges information loss over long horizons and information confusion from compressed representations.

The memory study should distinguish:

1. explicit episodic or procedural storage;
2. compact recurrent/context state;
3. native dynamic memory state with frozen learned weights;
4. gradient-updated auxiliary memory models.

This sharpens H2 without committing to a particular mechanism. MeMo-style auxiliary-model training, MEM1-style state consolidation, Metis-style native memory state, and TTT-style within-sequence adaptation should not be combined into one undifferentiated “memory as a model” condition.

### 4.2 Compact world-model demonstrations have bounded domain evidence

The EB-JEPA abstract was checked directly. It describes single-GPU educational/research examples involving CIFAR-10, Moving MNIST, and Two Rooms navigation, including regularization ablations for representation collapse. This supports a compact-world-model feasibility direction, but not a demonstrated compact predictor for software execution.

The LIFE abstract was also checked directly. It frames LIFE around an orchestrator, Agentic Context Engineering, a memory system, and information lattice learning, grounded in an HPC operations example. That is relevant architectural inspiration; it is not an isolated demonstration of the project's software-engineering learning mechanisms.

The inspected Program-as-Weights v2 abstract describes compiling natural-language fuzzy-function specifications into adapters for a lightweight interpreter. Reusable compact learned artifacts are relevant, but that mechanism is distinct from learning a software transition model online from daily work.

## 5. Recommended changes to the first experiments

These refinements belong in the pending [experimental baseline design](../work/experimental-baseline-design/README.md) discussion. They should be selected and staged according to pilot feasibility rather than implemented as a large factorial study immediately.

### 5.1 Add a strong inexpensive memory baseline

Compare no persistent memory, ordinary retrieval, and structured experience documents before adding learned memory control. An ExpeL/ACE-style procedural lesson condition is a plausible next comparator. Keep the source traces available for provenance and error analysis.

Use the document-only condition to establish whether a more elaborate recall policy adds enough benefit to justify its calls, context disturbance, and implementation complexity.

### 5.2 Introduce related-but-conflicting task sequences

Counterbalance task-family order and probe earlier capabilities after later experience. Include tasks with similar surface cues but different required procedures, controlled dependency or API changes, and near-miss experiences where appropriate.

Measure both regression on baseline-solvable cases and gains on difficult cases. Task difficulty should come from independent calibration, not be defined using the intervention's final outcomes.

### 5.3 Test memory per recipient model and difficulty band

Aggregate success can conceal a helpful intervention for one model and a harmful one for another. Establish a no-memory comparator for each recipient configuration, including the unchanged daily-working harness.

Use bounded oracle-retrieval diagnostics on appropriate development material to distinguish retrieval failure from harmful use of relevant information. A retrieval-quality score alone is not the primary measure of useful memory.

### 5.4 Separate search gains from retained gains

Include equal-budget repeated sampling or search, then assess future tasks with discovery/adaptation paused. Record exactly what persists: external records, prompt/skill artifacts, dynamic model state, learned policy parameters, or auxiliary-model weights.

For harness search, distinguish admission to a research archive from selection of the active incumbent. Compare archive-based exploration with incumbent-only exploration under matched complete budgets.

### 5.5 Account for evaluator exposure and amortization

Record how often development evaluators influence changes. Repeatedly queried selection suites are development evidence even if their source code and labels remain hidden. Final independent assessment should occur at a separately defined boundary.

Report the number and type of subsequent tasks needed to repay discovery, memory construction, replay, and adaptation costs. Include failed proposals, evaluation, summarization, routing, local contention, and any rented infrastructure. Cost reduction and quality improvement are separate outcomes.

### 5.6 Extend parametric-memory studies beyond initial gains

When a gradient-updated memory model becomes feasible, measure fresh-learning speed after prolonged use as well as retention. Separate replay capacity, replay ratio, update schedule, and model capacity. Consider regularization/reset comparisons only where they are experimentally and architecturally meaningful.

### 5.7 Stage world-model and controller work around decision value

For H4, first establish where learned prediction is preferable to direct or reference execution. Compare short rollouts and decision-relevant targets before requiring broad state reconstruction or long imagined trajectories.

For H9, begin with explicit predictive questions and bounded controller properties. A small predictor of tool failure, expected recovery duration, or escalation benefit may provide a more tractable initial learning target than a general memory/world-model integration. Its downstream control benefit must still be measured.

## 6. Asta search record and retrieval limitations

The requested `asta-tools-find-literature` workflow was used through Asta's interactive literature agent. Searches were supplemented with web discovery and direct primary-source inspection. No project literature-result files were created during the original review because the session was then in Plan mode.

### 6.1 Broad search

- **Thread:** `thrd:116916fa-8910-482f-b50a-fd2b2b501b7a`
- **Mode:** diligent.
- **Scope:** missing decision-changing research across continual learning, memory, world models, routing, evolutionary search, harness recursion, metareasoning, and adaptive evaluation, excluding already-known concept and source-register references.
- **Retrieval problem:** Asta interpreted the requested cutoff through 2026-12-01 as “Published before 2026” and converted the broad topic into overly conjunctive criteria, including Java/GPU applicability as if those had to be demonstrated by each paper.
- **Outcome:** the search completed its retrieval and answer stages, but CLI export to `/dev/stdout` failed with `No such device or address`. Its complete result artifact was not recovered. It is not a reliable basis for a completeness claim or a ranked cross-topic bibliography.

### 6.2 Focused 2026 memory search

- **Thread:** `thrd:c4ef3cd7-5258-4916-b379-d91c49489aa5`
- **Mode:** fast interactive.
- **Scope:** 2026 empirical work on negative transfer, forgetting, overreliance, and null results in experience-memory reuse, including explicit title searches for the three anchor papers.
- **Outcome:** search completed; initial CLI export failed in the same way. Results were subsequently recovered through the Asta client in memory, using the existing thread, without a new literature search.

The recovered result contains:

| Paper | Semantic Scholar corpus ID | Main relevance |
| --- | ---: | --- |
| [REM](https://arxiv.org/abs/2610.27377) | 293809761 | Representation, injection timing, and eviction affect whether coding experience helps. |
| [Understanding and Mitigating Inference-Time Overreliance Using Agentic Memory](https://arxiv.org/abs/2610.07311) | 292663585 | Correctly retrieved memory can mislead when only part of its evidence transfers. |
| [When Continual Learning Moves to Memory](https://arxiv.org/abs/2604.27003) | 287915020 | Retrieval competition can produce negative transfer and forgetting without weight updates. |

The recovered Asta narrative reported no additional matching papers beyond these three anchors. This is a bounded retrieval result, not evidence that no other relevant studies exist. The focused query interpretation also retained repository-coding criteria in some stages, which can narrow coverage of broader agent-memory research.

### 6.3 Limits of the recovered output

The recovered JSON supplies abstracts and an agent narrative but no supporting snippets, citation contexts, or per-criterion judgments. Its numeric relevance fields are not used to rank this review: the export does not supply sufficient scoring interpretation for that purpose. Some indexed author-name forms differ from the primary paper, so primary-source bibliographic identity should take precedence.

The primary-source qualifications above remain important. In particular, Asta's summary of REM does not fully capture the nonsignificant solve-rate comparison, the fixed-pool boundary, or the recipient-dependent harm in the model sweep. The source-checked review takes precedence over that abbreviated narrative.

## 7. Evidence boundaries and overall recommendation

- Selected full text was inspected for REM, *When Continual Learning Moves to Memory*, the Nature plasticity paper, and Metis.
- Other principal entries draw on abstracts and targeted primary-source passages, with scope qualifications recorded above. Discovery results and Asta narratives are not treated as independent replication evidence.
- The additional synthetic-data leads received bounded inspection and are included as follow-up research, not primary evidence against experience-driven agent learning.
- No model training, benchmark reproduction, cloud provisioning, or learner-effect experiment was performed as part of this review.
- The original review did not update project hypotheses, approve new implementation tasks, or alter the existing evidence register. This document preserves the findings and analysis in one place.

**Overall recommendation:** retain the incremental useful-prototype direction, but make **transfer, interference, recipient dependence, and amortized value** first-class experimental variables. These refinements are more likely to change early decisions than integrating another complete self-improvement framework.

## 8. Dated addition — DR Tulu 2 / DR-Anything (2026-12-01)

Added directly at the user's request after the concept acquired this reference. This supplements the
original survey above; its earlier citation inventory, search narrative and inspection counts remain
historical. [S66 in the source register](../work/research-hypothesis-map/sources.md)
and the [primary-source archive](../references/papers/dr-tulu2-2026-12-01/README.md) record identities,
hashes, exact locators and inspection limits. This is selected primary-source/configuration inspection,
not reproduction or a new approved training experiment.

### Mechanism and relevance

DR Tulu 2 post-trains a Qwen3.5-4B research policy directly with RL. DR-Anything co-designs questions,
reference answers/rubrics and a local search environment from documents and seeds; plausible mined
distractors and BM25 retrieval create a less artificially easy search task (report §§3–4).

The paired simulation/live-search training comparisons are assessed on live search (§6.1/Figure 4a).
The authors observe no sim-to-real deficit in those conditions. Retriever/corpus ablations (§6.2,
Table 2/Figure 4b) show that the environment which makes a task easiest at training time need not
produce the strongest transferred skill. Sequential domains and tool/no-tool results (§6.3/Figures
6–7) motivate investigating retained information-seeking capability, rather than only larger
closed-book models. These findings do not establish Java repository or verified-kernel transfer.

**Cost interpretation:** §6.1 compares about USD 4,548-equivalent credits for training search queries
with USD 17.52-equivalent credits for datastore-construction queries, at USD 0.50/1,000 searches.
The approximately 260× reduction is in **search credits**, not complete RL training. Corpus building,
larger construction models, a Qwen3.8-27B judge, rollouts, gradients, storage and serving remain costs.
The pinned model card reports 16 rollout plus 16 training B300 GPUs for a throughput comparison.
Its 24 GB recommendation concerns one inference session. A two-GPU/two-update testing recipe is
available, but neither establishes this project's local training feasibility or useful learning.

**Source discrepancy:** the report/card/announcement describe Web → Science → Finance; the pinned
repository checkpoint chain describes Web → Finance → Science. Selected checkpoints and maximum
training-step settings are distinct quantities. Validate checkpoint and data lineage before any
attempt to reproduce the published result; do not silently merge the two sequences.

### Experimental consequences within existing hypotheses

| Hypothesis | Useful input | Distinction to preserve |
| --- | --- | --- |
| H1 | Retained parameter-trained tool-use skill and controlled rollout environments | External documents/seeds, generated tasks and all compute remain counted; not an established fixed-data/equal-compute Java result |
| H5 | A compact research-specialist component and base-policy comparator | Same tools/scaffold first; fixed routing before learned routing; inference versus training/co-residency feasibility |
| H4 | Direct executable environment comparator and fidelity/distractor intervention | Local corpus execution is not a learned next-state/world model |
| H8 | A possible reusable specialist and sequential-domain transfer lead | Composition of independent specialists and positive interactions require separate component controls |

No new hypothesis or work item is needed. The first baseline remains unchanged OpenCode followed by
bounded experience reuse. Later environment-generation or specialist trials should preserve independent
graders/final data and charge construction, judge, rollout, update and deployment costs separately.

## 9. Dated catalog addition — Meta-Harness (2026-12-07)

The concept now cites Lee et al., *Meta-Harness: End-to-End Optimization of Model Harnesses*
([arXiv:2603.28052v1](https://arxiv.org/abs/2603.28052v1), submitted 2026-03-30;
[project site](https://yoonholee.com/meta-harness/)).
[S67 in the source register](../work/research-hypothesis-map/sources.md#s67--meta-harness-outer-loop-harness-code-optimization)
records its identity, bounded inspection and evidence limits. The [PDF](../references/papers/meta-harness-2603.28052v1.pdf)
and [text](../references/papers/meta-harness-2603.28052v1.txt) are archived; the
[repository](../references/projects/meta-harness/) is pinned to
`430235011563837090d9c608f8ab4a72dc053de4`. The
[provenance manifest](../references/papers/meta-harness-sources.json) records URLs, hashes and extraction limits.

Its outer-loop proposer searches harness code around a fixed base model, using filesystem access to
prior candidates' source, scores and execution traces (paper introduction/Figure 2; repository README).
This makes it a relevant H6/H7/H8 comparator for harness-artifact search and retained experience access,
not evidence of policy-parameter RL or this project's future-task/Java transfer. Inspection covers the
abstract, introduction/Figure 2 and official documentation, not the implementation or evaluation protocols.
No benchmark was run. This is a catalog addition, not a new experimental recommendation or architecture
revision; the original citation inventory, search record and inspection counts above remain historical.

## 10. Dated catalog addition — Recursive self-improvement, memory-harness evolution, and evaluation (2026-12-29)

Six additional arXiv references were cataloged at the user's request as
[S68–S73 in the source register](../work/research-hypothesis-map/sources.md#s68--hyperagents-metacognitive-self-modification),
with all versioned paper PDFs/text extracts registered in
[`papers-manifest.json`](../references/papers/papers-manifest.json) and full URLs, versions, commit
pins, hashes and extraction diagnostics recorded in the
[provenance manifest](../references/papers/rsi-catalog-2026-12-29-sources.json):

- **Hyperagents (S68)** — Zhang et al. ([arXiv:2603.19461v2](https://arxiv.org/abs/2603.19461v2),
  [PDF](../references/papers/hyperagents-2603.19461v2.pdf),
  [text](../references/papers/hyperagents-2603.19461v2.txt);
  [submodule](../references/projects/HyperAgents/) pinned to `59a68f672dfb92c74aeb7e61535d776fb36e172d`):
  integrates a task agent and an editable meta agent into a single self-referential program (DGM-H)
  for metacognitive self-modification; H6/H7/H8 comparator extending DGM (S41).
- **CoEvoBench (S69)** — Xiao et al. ([arXiv:2611.27116v1](https://arxiv.org/abs/2611.27116v1),
  [PDF](../references/papers/coevobench-2611.27116v1.pdf),
  [text](../references/papers/coevobench-2611.27116v1.txt); HTTP snapshot pinned to
  `d39a924c8985806933c94777d8e969d6e756262c`): evaluates LLM researchers jointly co-evolving both
  model weights and harness code across five agentic domains (including OpenCode V2 as a CLI runtime);
  H1/H7/H8 benchmark reference highlighting long-horizon coding and multi-round recursion bottlenecks.
- **MemRSI (S70)** — Liu et al. ([arXiv:2611.36706v2](https://arxiv.org/abs/2611.36706v2),
  [PDF](../references/papers/memrsi-2611.36706v2.pdf),
  [text](../references/papers/memrsi-2611.36706v2.txt); HTTP snapshot pinned to
  `c294fbe0f6236469a53ce9d9f27b3901942e189d`): pairs a stateful multimodal memory environment and
  State-Conditioned GRPO with recursive policy–harness evolution; H2/H3/H7/H8 comparator bridging
  learned memory policies and harness revision.
- **RSI-Compass (S71)** — Gu et al. ([arXiv:2612.18769v1](https://arxiv.org/abs/2612.18769v1),
  [PDF](../references/papers/rsi-compass-2612.18769v1.pdf),
  [text](../references/papers/rsi-compass-2612.18769v1.txt); HTTP snapshot pinned to
  `55d44d759a29bfe409c20884061279a72abeffe7`): Harbor-based evaluation suite across five coupled
  Base–Near task families separating Tier 0 Research, Tier 1 Self-Improvement and a locked Tier 2
  difference-in-differences RSI protocol; H1/H6/H7/H8 evaluation reference documenting target-scale
  negative transfer and cross-environment attenuation.
- **Sage Evolve (S72)** — Cheng et al. ([arXiv:2612.24800v1](https://arxiv.org/abs/2612.24800v1),
  [PDF](../references/papers/sage-evolve-2612.24800v1.pdf),
  [text](../references/papers/sage-evolve-2612.24800v1.txt); HTTP snapshot pinned to
  `0a5c9e3b78d52dbdbf1088b9fefb8c427675553f`): dual-loop self-evolving post-training paired with Sage
  Atlas blackbox dynamic capability matrices, fixed anchors and cross-round harness/skill evolution;
  H6/H7/H8/H9 reference for leakage-resistant dynamic evaluation and staged recovery infrastructure.
- **RoVeRSI (S73)** — Liu et al. ([arXiv:2612.25282v1](https://arxiv.org/abs/2612.25282v1),
  [PDF](../references/papers/roversi-2612.25282v1.pdf),
  [text](../references/papers/roversi-2612.25282v1.txt); HTTP snapshot pinned to
  `0e1f5e80d9265f770705e7a8d2f88038a0ad9230`): rolling-verified batched RSI from noisy deployment
  feedback using source-task exclusion, future-batch paired verification and dependency-aware removal;
  H1/H3/H7/H9 comparator for noisy-stream harness gating and rollback.

Inspection covers each paper's abstract, introduction/overview figures and archived root README, not
an implementation audit or benchmark reproduction. No benchmark was run. This is a catalog addition,
not a new experimental recommendation or architecture revision; the original citation inventory, search
record and inspection counts above remain historical.

## 11. Dated addition — Freehand: minimalist model-directed harnesses (2026-12-30)

Added and synthesized directly at the user's request. This supplements the original survey above;
earlier citation inventories, search records and inspection counts remain historical.
[S74 in the source register](../work/research-hypothesis-map/sources.md#s74--freehand-minimalist-model-directed-harness-comparator)
and the [provenance manifest](../references/papers/freehand-sources.json) record identities, pinned
commit (`0a88f41e7122cc23be9a9f427f999850f8e4ae7f`), hashes, exact locators and inspection limits.
Selected full text (§§1–7, Tables 1–2, Figures 1–7, Appendices A–I) and root documentation were
inspected; this is source synthesis, not an implementation audit or benchmark reproduction.

### Mechanism and author-reported findings

Freehand (*Freehand: The Bitter Lesson Comes to Agent Harnesses*, Zeng et al.,
[arXiv:2612.02442v2](https://arxiv.org/abs/2612.02442v2), [project site](https://microsoft.github.io/FreeHand/),
[GitHub](https://github.com/microsoft/FreeHand)) tests whether fixed harness presets help weaker models
("crutch") while degrading frontier models ("cage"). Its model-facing surface removes behavioral
workflows, specialized tool suites and fixed-threshold auto-compaction simultaneously, leaving three
levers (§3, Appendix B):

1. **Purely descriptive ~200-word prompt (`~0.35K` static prefix vs. `5.2K–15.1K` in audited harnesses):**
   explains the loop, shell, editable transcript and status meter without prescribing workflow rules or
   injecting runtime reminders.
2. **Single self-timed `bash(command, timeout_s?)` tool:** default 120 s timeout, model-settable from
   1 to 86,400 s, enabling custom scripts, detached execution and direct filtering on disk rather than
   preset tool wrappers or fixed-timeout polling.
3. **Model-managed context (`transcript.json`) plus a one-line per-turn meter:** serializes active
   history in the provider's native message format (including native base64 image blocks) so the model
   prunes stale logs or screenshots at subtask boundaries using `bash`, informed by a per-turn status
   footer reporting turn count, context tokens, cumulative tokens (with cached count), cost and elapsed
   time.

Across 11 frontier settings (five benchmarks — Terminal-Bench 4, TB-Science, Agents' Last Exam, OSWorld
2.1, AutomationBench — across GPT-6-astra, Claude Opus 5.5 and Gemini 4 Carbon at high effort),
Freehand outscores first-party harnesses in 11/11 settings by **+5.1 pp** macro average (`p < 0.001`)
at **45.4% lower mean cost** (`p < 0.001`), and outperforms OpenCode (`1.19.0`), Pi, DeepSeek Harness
and bash-only `mini-swe-agent` (Table 2, Table 10, Appendix I Table 17). Controlled ablations on
GPT-6-astra (Tables 7 and 13) separate the axes: removing `transcript.json` self-management and the
meter leaves accuracy statistically unchanged (−0.3 pp TB4 `p = 1.00`; +0.3 pp ALE `p = 0.820`, within
±3 pp TOST equivalence on ALE) while raising cost (+18% ALE `p < 0.001`, +6% TB4 `p = 0.132`), whereas
re-introducing Codex's prompt and 22 tools drops accuracy (−3.8 pp ALE `p = 0.016`; −2.5 pp TB4) and
inflates cost by +52% to +67% (`p < 0.001`).

Crucially, **the effect reverses on lower-tier models** on Terminal-Bench 4 (Figure 5, Tables 8 and 14):
first-party harnesses lead Freehand by +5.7 pp on GPT-6 Sol, +6.7 pp on Claude Sonnet 5.5 and +5.1 pp
on DeepSeek V4.1 Flash (even while Freehand stays cheaper), yielding a statistically confirmed **+11.0 pp
pooled capability × harness DiD reversal** (`95% CI [+3.7, +18.6]`, `p < 0.001`; +13.7 pp Claude family,
+8.3 pp GPT-6 family).

### Scope boundaries and caveats

- **OpenCode version gap:** Freehand audited and benchmarked **OpenCode `1.19.0`/`1.19.5`** (`anomalyco/opencode`,
  10 built-in tools, `~5.2K` prefix, pruning off by default; Tables 3–4), **not OpenCode V2
  (`v2.4.4`/`v2.4.5`)** used in EvoH. Direct OpenCode V2 parity remains unmeasured.
- **Single-episode scope, not cross-task learning:** All five benchmarks evaluate independent single
  episodes with frozen models. Freehand does not test cross-task persistent memory (H1–H3), fact
  correction, forgetting or retained harness learning across longitudinal repository streams.
- **Delegated safety boundary:** Freehand ships with **no built-in sandbox or approval prompts**
  (README lines 41–43, 240–245; Impact Statement), explicitly assigning permissions and isolation to OS
  containers/VMs. Minimal prompt freedom does not replace environment-level or invariant shielding.
- **Sensitivity and runtime caveats:** Excluding tasks where any harness suffered fatal API
  payload/image-limit or classifier-refusal terminations narrows Freehand's macro lead over OpenCode
  from +6.4 pp to +4.8 pp and over Pi to +2.4 pp while preserving its advantage (Table 5). Main-table
  runtimes use dual-factor normalization; the 44-task 5-way lockstep rerun confirms Freehand fastest
  overall (`1.00×` vs. Pi `1.17×`, first-party `1.22×`, OpenCode `1.62×`, Tables 15–16), though Codex
  and Pi ran faster on the small 2–4 task TB4/TB-Science Astra lockstep cells.

### Experimental consequences within existing hypotheses

| Hypothesis | Useful input | Distinction to preserve |
| --- | --- | --- |
| H2 | Model-edited native `transcript.json` supplies a strong within-episode working-memory comparator alongside fixed-threshold compaction | Within-episode context pruning reduces long-horizon cost without changing accuracy in S74; it is distinct from cross-task persistent memory or parametric retention |
| H5 | Empirical capability × harness interaction ("crutch" for weaker models, "cage" for frontier models) | Local/weak tiers and escalated frontier tiers may require different harness complexity; do not assume one fixed scaffold is optimal across model tiers |
| H7 (and A5) | Mandatory **minimalist model-directed comparator** alongside static stock OpenCode, plus **subtractive/pruning** harness edits | Harness recursion must beat stripping presets down to a descriptive shell/context/meter baseline, not only static heavyweight scaffolds, and must stratify transfer by recipient model tier |
| H8 | Removing conflicting preset tools/rules can beat adding mechanisms on frontier models | Composed mechanisms must demonstrate positive net value over minimalist single-primitive baselines, not merely over bloated scaffolds |
| H9 | Per-turn status meter (context, cached/uncached tokens, cost, elapsed time) as a minimal self-awareness baseline; OS-level sandboxing as the explicit boundary | Exposing telemetry directly to the model is a cheap comparator before adding a learned external MAPE-K controller; minimal autonomy still requires host-enforced isolation and invariants |

No new hypothesis ID or work item is created; existing work statuses remain unchanged.
