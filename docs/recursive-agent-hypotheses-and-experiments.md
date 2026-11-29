# Empirical Synthesis: Core Hypotheses, Extrapolated Research Questions, and High-Value Experiments for Multi-Model Recursive Agents

The grand challenge of contemporary artificial intelligence centers on transitioning from static, frozen large language models toward autonomous, self-evolving agentic architectures capable of lifelong continuous learning. Traditional agent frameworks rely on full-context prompting or static retrieval-augmented generation, both of which struggle under long horizons due to unbounded context growth, high compute overhead, and catastrophic noise accumulation. 

To overcome these fundamental bottlenecks, a novel paradigm has emerged: a higher-order meta-harness that integrates multi-model routing, adaptive memory architectures, counterfactual world models, and background evolutionary search. Grounded in autonomic computing control loops and Richard Sutton's Options and Knowledge architecture, this vision prioritizes scaling active runtime computation over static dataset pre-training. This document provides a rigorous breakdown of the five foundational hypotheses underpinning this unified vision, extrapolates key research questions for each, and specifies three high-value experimental protocols designed to empirically validate the system.

---

## 1. Architectural Foundation and Main Thesis

The primary thesis of this research vision is that true open-world agency requires decoupling static cognitive reasoning from dynamic runtime experience. Rather than scaling monolithic LLMs or continually fine-tuning base parameters, self-improvement is best achieved by orchestrating specialized local models within a closed-loop autonomic harness.

The architectural governance model organizes system administration around a Monitor, Analyze, Plan, Execute over Knowledge feedback loop augmented by online reinforcement learning.

> **Autonomic Governance Architecture**: The MAPE-K loop continuously monitors environment feedback and execution telemetry, analyzes performance gaps against a shared knowledge repository, plans adaptive tool and reasoning paths, and executes actions through specialized local models. During background "study mode," an embedded evolutionary engine refines persistent harness skills and system prompts.

The system's operational integrity rests on three core pillars:

1. **Autonomic Control and Active Experience**: Operating under classic self-configuring, self-healing, self-optimizing, and self-learning properties, the harness trades runtime computation for real-time knowledge generation, continuously adapting to environment shifts without mutating core weights.
2. **Tiered, Multi-Model Routing**: An internal routing policy delegates execution tasks to compact, specialized local models—specifically a 1.5B–14B memory-as-a-model for context consolidation, a 4B–9B domain world model for next-state prediction, and a small general model for multi-step tool execution—escalating to expensive external frontier providers only when local uncertainty metrics cross predefined confidence thresholds.
3. **Continuous Background Evolution**: Operating during off-peak hours or "study mode," an autonomous evolutionary search engine continually mutates, evaluates, and refines system prompts, skill libraries, and execution harnesses across task-level and harness-level recursion loops.

---

## 2. Core Hypotheses and Extrapolated Research Questions

The unified vision synthesizes five distinct research vectors into a single coherent framework. Below, each hypothesis is formalized alongside its theoretical rationale and a set of extrapolated research questions.

### Hypothesis 1: Dedicated "Memory-as-a-Model" Enables Non-Disruptive Continual Learning

Encapsulating an agent's historical experience within a dedicated, compact local model—or a structured set of specialized memory models—allows the system to maintain a constant-size context footprint across arbitrarily long horizons without experiencing catastrophic forgetting, weight corruption, or linear inference degradation.

#### Theoretical Rationale
Standard language model agents accumulate past interaction turns directly inside the context window, causing prompt length and inference costs to grow linearly while reasoning accuracy declines due to out-of-distribution context lengths. Research on memory architectures like MeMo and MEM1 demonstrates that memory can be decoupled from the generation backbone. As established in the MeMo framework by Quek et al., a frozen Executive Model decomposes user queries into sub-questions, while a dedicated 1.5B–14B Memory Model internalizes corpus knowledge as parametric reflections. Similarly, the MEM1 framework developed by Zhou et al. updates a compact internal state $IS_t$ at each turn via reinforcement learning, compressing new environment observations $I_t$ while strategically pruning redundant historical turns:

$$IS_t = f_\theta(IS_{t-1}, Q_t, I_t)$$

This architectural separation guarantees that inference compute remains invariant to corpus scale and task horizon length.

> **Key Architectural Takeaway**: By treating memory as a dedicated parameter space or constant internal state rather than an expanding prompt buffer, agents achieve a $3.5\times$ accuracy improvement and a $3.7\times$ memory reduction on long-horizon, multi-objective tasks compared to full-context baselines.

#### Extrapolated Research Questions
* **RQ 1.1 (Optimization Stability)**: How can online Parameter-Efficient Fine-Tuning (PEFT/LoRA) or reinforcement learning be applied to a dedicated memory model during continuous execution without destabilizing previously internalized reflection representations or causing representation collapse?
* **RQ 1.2 (Hierarchical Context Routing)**: What routing protocols best govern context queries between an "always-on" general memory model and domain-specific memory sub-models when transitioning across heterogeneous task boundaries?
* **RQ 1.3 (Scaling & Horizon Limits)**: How does the trade-off between memory-model training compute and query retrieval latency compare to scaling long-context context windows or static retrieval-augmented generation (RAG) buffers when tasks extend past $400\text{k}$ tokens?

---

### Hypothesis 2: Value-Aware Non-Parametric RL Resolves the Stability-Plasticity Dilemma

Applying non-parametric reinforcement learning over episodic memory—specifically using Temporal-Difference (TD) Q-value utility estimates over Intent-Experience-Utility triplets—enables agents to filter out semantically similar "distractor" noise and select high-utility strategies without updating base generator weights.

#### Theoretical Rationale
Traditional RAG systems rely exclusively on passive semantic matching (e.g., embedding cosine similarity), which frequently retrieves trajectories that match the surface prompt but contain flawed or brittle execution steps. Drawing on the MemRL framework proposed by Zhang et al., memory can be structured as an Intent-Experience-Utility triplet $M = \{(z_i, e_i, Q_i)\}$, where $z_i$ represents the intent embedding, $e_i$ is the execution trace, and $Q_i$ denotes the expected utility. The retrieval policy $\mu(m|s, M)$ employs a Two-Phase Retrieval mechanism: a coarse similarity-based recall phase isolates candidate set $C(s)$, followed by a value-aware re-ranking phase that scales similarity by learned $Q$-values using a trade-off parameter $\lambda$:

$$\text{Score}(m_i) = (1 - \lambda) \cdot \text{sim}(s, z_i) + \lambda \cdot \sigma(Q_i)$$

Environmental feedback $r \in [-1, 1]$ then updates the utility values via Bellman backups:

$$Q_{\text{new}} \leftarrow Q_{\text{old}} + \alpha \left[ r - Q_{\text{old}} \right]$$

This closed-loop feedback loop mathematically guarantees convergence via Bellman contraction, allowing the agent to continuously evolve its operational strategy at runtime.

The table below contrasts traditional retrieval, direct model fine-tuning, and value-aware episodic memory curation across critical operational dimensions.

| Retrieval Paradigm | Decision Metric | Primary Failure Mode | Parameter Plasticity |
| :--- | :--- | :--- | :--- |
| **Standard RAG** | Passive Semantic Similarity | High recall of semantically similar failure traces ("distractors") | Rigid (No Learning) |
| **Parametric Fine-Tuning** | Gradient Backpropagation | Catastrophic forgetting and weight corruption on base LLM | High Risk (Unstable) |
| **MemRL (Value-Aware)** | $Q$-Value Utility + Similarity | None; Bellman updates filter low-return trajectories | Non-Parametric (Plastic Memory, Frozen Base) |

#### Extrapolated Research Questions
* **RQ 2.1 (Utility Discriminability)**: How effectively can Temporal-Difference value updates distinguish highly subtle procedural bugs from successful execution traces when two trajectories share over 95% semantic token overlap?
* **RQ 2.2 (Convergence under Non-Stationarity)**: Can Bellman-style utility updates maintain mathematical stability and convergence guarantees when deployed in non-stationary, open-world environments where environment dynamics shift unpredictably?
* **RQ 2.3 (Near-Miss Failure Recovery)**: To what extent does retaining "high-utility failure" memories—trajectories that failed but contain valuable corrective heuristics—improve agent recovery rates compared to pure success-replay archives?

---

### Hypothesis 3: Tiered Counterfactual World Models Provide Fast Zero-Parameter Lookahead

Deploying lightweight, domain-specific local world models (4B–9B) for targeted execution runtimes (e.g., OS/terminal primitives, language VMs) delivers accurate step-by-step state simulation, fact-augmented lookahead planning, and counterfactual "what if" reasoning without incurring external API costs.

#### Theoretical Rationale
Neural language world models like Meta's Code World Model (CWM) and Qwen-AgentWorld mid-train on millions of environment trajectories (e.g., Docker, Bash, Python execution traces) to act as "neural debuggers," predicting step-by-step stack frames, variable mutations, and terminal states. Furthermore, as proven in the Counterfactual World Model research by Balestriero, LeCun, and Varaku, world models operating in representation space can answer individual counterfactual questions without requiring counterfactual training data. By exploiting the physical principle *natura non facit saltus* (nature makes no leaps), when actions $a$ and hidden environmental disturbances $w$ act as separate forces, their interaction is second-order in time. This enables the **Residual Reuse** rule:

$$z_{cf}(a') = z_{next} + \mu(z, a') - \mu(z, a)$$

Where $z_{next}$ is the observed outcome under action $a$, and $\mu$ is the factual predictor. Two calls to the frozen predictor and one vector addition allow the agent to evaluate alternative actions $a'$ under the exact same unobserved disturbance $w$. To prevent closed-loop planning degradation under distribution shift, Optimistic Test-Time Adaptation (OpTTA) as introduced by Mete et al. adds a goal-reaching cost term to the prediction loss, biasing model adaptation toward optimism.

> **Counterfactual Reasoning Mechanism**: An agent observes state $z$ and executes action $a$, resulting in state $z_{next}$ under hidden disturbance $w$. To evaluate alternative action $a'$, the world model computes the difference between predicted factual effect $\mu(z, a)$ and alternative effect $\mu(z, a')$, adding this differential directly to $z_{next}$. This isolates the hidden disturbance without retraining.

#### Extrapolated Research Questions
* **RQ 3.1 (State Rollout Accumulation)**: How far into multi-step tree-search rollouts can local neural world models (4B–9B) project execution states before hallucinated state errors invalidate lookahead decisions?
* **RQ 3.2 (Zero-Parameter Residual Reuse Bounds)**: Under what specific environmental discontinuities (e.g., terminal permission errors, memory segmentation faults) does the first-order residual reuse approximation $z_{cf}(a')$ fail, and how can the system detect these failures automatically?
* **RQ 3.3 (Dual-Rate Adaptation Efficiency)**: How does combining instant zero-parameter counterfactual residual reuse with slow-rate Optimistic Test-Time Adaptation (OpTTA) compare in planning latency and success rate against full model re-training?

---

### Hypothesis 4: Two-Level Recursive Harnessing Co-Evolves Task and System Capacities

Combining task-level contrastive recursion with background evolutionary search loops drives open-ended algorithm discovery, prompt/skill optimization, and system-level harness adaptation across operational lifespans.

#### Theoretical Rationale
Agent capabilities depend heavily on their execution harnesses—the surrounding prompts, tool routing, memory structures, and orchestration logic. As demonstrated in Google's Harness² framework by Xu et al., harnessing can be decoupled into two connected levels of recursion:

1. **Task-Level Recursion**: Refines the current task's execution harness using a contrastive **Propose–Probe–Compose** mechanism. It proposes candidate edits, probes their performance on the task, and composes a refined harness from behavioral contrasts without needing ground-truth verifiers.
2. **Harnessing-Level Recursion**: Extracts evidence-supported lessons from task-level executions to update a persistent improvement harness for future tasks.

When this recursive architecture is coupled with background evolutionary engines—such as LoongFlow's Plan-Execute-Summarize (PES) cognitive loop or LEVI's cost-aware mutation routing—the agent can continually explore prompt and code spaces during "study mode." LEVI demonstrates that maintaining a behavioral archive and utilizing cheap local LLMs for bulk mutations yields state-of-the-art evolutionary search efficiency at a fraction of frontier API costs.

> **Key Architectural Takeaway**: Task-level recursion provides immediate adaptation to novel open-world tasks, while background evolutionary search distills those execution traces into permanent system capabilities.

#### Extrapolated Research Questions
* **RQ 4.1 (Behavioral Diversity Maintenance)**: How can background evolutionary search loops maintain structural diversity in prompt and skill archives to prevent premature convergence without relying on expensive frontier LLMs?
* **RQ 4.2 (Propose-Probe-Compose Scaling)**: How do parallel recursion (probing multiple candidate harnesses simultaneously) and sequential recursion (deepening refinement across successive steps) scale in performance as task complexity increases?
* **RQ 4.3 (Safety Invariants in Recursive Edits)**: What formal verification guards or neurosymbolic constraints are necessary to guarantee that self-modifying agent harnesses do not introduce catastrophic execution bugs or security vulnerabilities?

---

### Hypothesis 5: Autonomic MAPE-K Control Enables Compute-Driven Scaling

Structuring agent governance around classic autonomic computing principles (MAPE-K) and Richard Sutton's Options and Knowledge architecture allows agents to trade runtime compute for real-time data generation, continually adapting to environment shifts without static pre-training datasets.

#### Theoretical Rationale
Traditional machine learning relies on static pre-training datasets, making agents fragile when deployed into shifting real-world environments. Autonomic computing provides a control-theoretic foundation for self-managing systems through a closed feedback loop:

* **Monitor**: Instrument sensors to collect environment observations, execution logs, and system metrics.
* **Analyze**: Process telemetry against internal knowledge bases to detect anomalies or performance gaps.
* **Plan**: Construct adaptation strategies or action sequences to achieve system goals.
* **Execute**: Dispatch actions via actuators (tool calls, code edits, environment interactions).
* **Knowledge**: A shared state repository accessed and updated by all loop components.

In alignment with the Alberta Plan for AI Research, this autonomic loop implements Sutton's Options and Knowledge architecture, which avoids backpropagation over massive static datasets in favor of continual learning from active interaction. By combining MAPE-K control with online reinforcement learning, the system achieves self-configuring, self-healing, self-optimizing, and self-learning operational characteristics.

#### Extrapolated Research Questions
* **RQ 5.1 (Autonomic Self-Healing Latency)**: What control-theoretic mechanisms enable an agent's MAPE-K loop to detect and recover from execution faults (e.g., broken API endpoints, tool exceptions) within a single execution cycle?
* **RQ 5.2 (Compute vs. Data Scaling Trade-Offs)**: How does the performance gain achieved by scaling runtime inference compute (e.g., active lookahead, rollouts, test-time adaptation) compare to offline dataset expansion across long-horizon software engineering benchmarks?
* **RQ 5.3 (Formal Verification Integration)**: How can neurosymbolic verifiers (e.g., Z3 theorem provers, Formal Concept Analysis) be integrated into the MAPE-K Knowledge component to ensure that self-optimized execution policies remain provably correct?

---

## 3. High-Value Experimental Protocols

To empirically test the core hypotheses and validate the meta-harness architecture, three rigorous experimental protocols are specified below.

### Experiment 1: Parametric Memory-as-a-Model vs. Value-Aware Episodic Curation under Open-World Shift

This experiment evaluates whether encapsulating experience inside dedicated, small memory-model parameters or curating episodic memory non-parametrically via Q-value utility estimates provides superior accuracy, lower catastrophic forgetting, and higher compute efficiency under continuous deployment.

#### Experimental Design & Test Conditions
1. **Control Condition (Standard RAG Baseline)**: A frozen base LLM paired with dense vector similarity retrieval over past interaction traces using a fixed embedding model.
2. **Condition A (Parametric Memory-as-a-Model - MeMo/MEM1)**: A frozen Executive LLM paired with a dedicated 7B memory model (MeMo) trained to internalize reflections, or MEM1's constant-sized internal state updates ($IS_t$).
3. **Condition B (Non-Parametric Value-Aware Memory - MemRL)**: A frozen base LLM paired with MemRL's Two-Phase Retrieval (semantic recall + Bellman $Q$-value re-ranking over Intent-Experience-Utility triplets).
4. **Condition C (Unified Meta-Harness)**: A hybrid setup where a MeMo memory model generates candidate reflections, which are then filtered through MemRL's Bellman $Q$-value utility threshold before injection into the prompt.

> **Unified Hybrid Retrieval Protocol**: Input queries are first sent to the MeMo memory model to generate structural reflections. The candidate reflections pass through MemRL's Phase-A cosine similarity filter, followed by Phase-B Bellman Q-value scoring. Only candidate reflections exceeding the utility threshold are passed to the Executive Model.

#### Benchmarks & Evaluation Environments
* **Lifelong Agent Bench (LAB)**: Sequential OS and Database interaction tasks evaluated across 10 continuous deployment epochs to measure runtime learning curves.
* **Humanity's Last Exam (HLE)**: High-complexity, multi-disciplinary reasoning tasks to evaluate cross-domain knowledge transfer.
* **BigCodeBench**: Complex multi-turn code generation tasks to measure procedural strategy reuse.

#### Key Metrics & Evaluation Criteria
* **Cumulative Success Rate (CSR)**: Percentage of unique tasks solved at least once across continuous deployment epochs.
* **Last-Epoch Accuracy**: Task completion rate on the final deployment epoch to measure long-term stability.
* **Forgetting Rate ($S \to F$)**: Percentage of previously solved tasks that regress to failures in subsequent epochs.
* **Inference Efficiency**: Peak token footprint and wall-clock execution time per task turn.

#### Anticipated Failure Modes & Mitigation Strategies
* *Failure Mode*: MemRL $Q$-value estimates may overfit early lucky trajectories in noisy environments.
* *Mitigation*: Implement z-score normalization and set a minimum semantic similarity threshold $\delta$ during Phase-A recall.

---

### Experiment 2: Dual-Rate Test-Time Adaptation for Local Execution World Models

This experiment investigates the performance trade-offs between instant zero-parameter counterfactual reasoning and closed-loop test-time weight adaptation when 4B–9B local world models encounter severe environment distribution shifts.

#### Experimental Design & Test Conditions
1. **Control Condition (Frozen World Model)**: Static next-state prediction using a frozen Code World Model (CWM-32B or local 4B world model).
2. **Condition A (Counterfactual Residual Reuse - CWM-JEPA)**: Zero-retraining counterfactual prediction applying the residual reuse rule $z_{cf}(a') = z_{next} + \mu(z, a') - \mu(z, a)$ using JEPA state representations.
3. **Condition B (Optimistic Test-Time Adaptation - OpTTA)**: Online gradient updates applied to the world model's predictor/encoder using a joint loss of prediction error and planner goal-reaching cost ($\rho = 1.0$).
4. **Condition C (Dual-Rate Adaptation Architecture)**: Fast-rate zero-parameter residual reuse for instant single-step "what-if" lookahead combined with slow-rate OpTTA gradient updates running in a background thread over accumulated rollout traces.

The table below summarizes the operational characteristics across the four test conditions.

| Experimental Condition | Adaptation Rate | Extra Parameters | Computation Cost | Target Environment |
| :--- | :--- | :--- | :--- | :--- |
| **Frozen Model** | None | 0 | Low | Static / Distributional In-Domain |
| **Residual Reuse (CWM-JEPA)** | Instant (Zero-Shot) | 0 | Minimal (Vector Addition) | Smooth Dynamics with Unobserved Noise |
| **OpTTA (Gradient TTA)** | Closed-Loop (Step-Wise) | 0 (Updates Existing) | High (Backpropagation) | Structural Environment Shifts |
| **Dual-Rate Hybrid** | Multi-Scale (Fast/Slow) | 0 | Balanced (Background Async) | Open-World Deployment |

#### Benchmarks & Evaluation Environments
* **CWM Execution Traces**: Python interpreter stack frame and variable state prediction under introduced runtime disturbances.
* **Agentic Docker/Bash Environments**: Multi-turn shell command state simulation under hidden permission or filesystem shifts.
* **PassWater & Push-T Simulators**: Pixel-level action-conditioned world modeling under unseen physical disturbances (e.g., hidden currents).

#### Key Metrics & Evaluation Criteria
* **Counterfactual Prediction Variance Explained ($R^2$)**: Percentage of true state variance accurately captured under alternative actions.
* **Closed-Loop Planning Success Rate**: Percentage of target goal states reached within allocation budgets during tree-search planning.
* **Adaptation Latency**: Time overhead added per planning step by test-time updates.

#### Anticipated Failure Modes & Mitigation Strategies
* *Failure Mode*: OpTTA may collapse into overly optimistic state predictions if the planner cost term dominates prediction loss.
* *Mitigation*: Dynamically decay the optimism weighting factor $\rho$ as prediction uncertainty decreases.

---

### Experiment 3: Co-Evolutionary Optimization of Task-Level Harnesses and Background Search Engines

This experiment tests whether task-level contrastive harnessing edits (Harness²) can co-evolve alongside background evolutionary algorithms (LoongFlow / LEVI) during "study mode" without suffering from premature convergence or prompt degradation.

#### Experimental Design & Test Conditions
1. **Control Condition (Static Harness Baseline)**: Fixed prompt, tool, and memory harness executing across all benchmark tasks.
2. **Condition A (Task-Level Harness² Only)**: Contrastive **Propose–Probe–Compose** edits applied online per task without background evolutionary consolidation.
3. **Condition B (Standalone Evolutionary Engine - LoongFlow / LEVI)**: Offline evolutionary search optimizing system prompts and skill libraries using MAP-Elites and island populations.
4. **Condition C (Co-Evolutionary Meta-Harness)**: Task-level Harness² executes during active deployment hours to generate contrastive execution logs; during background "study mode," an embedded LoongFlow Plan-Execute-Summarize loop analyzes these logs to mutate, refine, and consolidate persistent harness skills.

#### Benchmarks & Evaluation Environments
* **WorkBuddy-Bench**: Complex multi-turn professional workplace automation tasks lacking ground-truth verifiers.
* **JobBench**: End-to-end real-world professional task execution suites.
* **AIME & Math-500**: High-difficulty mathematical reasoning and algorithm design tasks.

#### Key Metrics & Evaluation Criteria
* **Benchmark Score Gains**: Absolute accuracy improvement over base model harnesses on unseen tasks.
* **Evolutionary Sample Efficiency**: Benchmark score gain achieved per dollar of API spend or GPU rollout hour.
* **Archive Structural Diversity**: Measures of behavioral and code novelty within the evolved skill archive.

#### Anticipated Failure Modes & Mitigation Strategies
* *Failure Mode*: Task-level harness edits may overfit specific task instances, leading to regressions on broader benchmarks.
* *Mitigation*: Enforce a harness-level verification step in study mode where candidate edits are benchmarked across a diverse regression suite before permanent adoption.

---

## 4. Cross-Experiment Synthesis and Integration Roadmap

The three experimental protocols directly map to the core architectural components of the proposed meta-harness. The matrix below synthesizes how the experimental outcomes combine to validate the overall system design.

| Architecture Component | Tested in | Primary Experimental Lever | Target Success Criteria |
| :--- | :--- | :--- | :--- |
| **Adaptive Memory** | Experiment 1 | MeMo Parametric Reflections vs. MemRL Bellman $Q$-Filtering | $>80\%$ CSR on LAB OS tasks with constant memory footprint |
| **World Model Lookahead** | Experiment 2 | Dual-Rate Residual Reuse + OpTTA Gradient Updates | $>85\%$ Counterfactual $R^2$ under unseen environment shifts |
| **Recursive Harnessing** | Experiment 3 | Task-Level Harness² + Background LoongFlow/LEVI Search | $>10\%$ score gain on WorkBuddy-Bench at $<20\%$ API cost |

### System Integration Roadmap

To realize the complete multi-model recursive agent framework, implementation should proceed through four structured phases:

1. **Phase 1: Local Model Tiering Setup**: Deploy local 4B–9B models (CWM for execution traces, MeMo/MEM1 for memory, small LLM for tool execution) alongside an autonomic MAPE-K control scaffold.
2. **Phase 2: Memory & World Model Integration**: Implement MemRL's Intent-Experience-Utility memory bank and integrate JEPA counterfactual residual reuse for fast lookahead planning.
3. **Phase 3: Recursive Harness Implementation**: Integrate Google's Harness² framework for online Propose–Probe–Compose edits, establishing the task-level recursion loop.
4. **Phase 4: Co-Evolutionary "Study Mode" Launch**: Deploy background evolutionary loops (LoongFlow / LEVI) running on off-peak schedules to continually consolidate task logs into permanent skill archives.

By executing this roadmap, the research community can systematically establish whether multi-model recursive agents with adaptive memory represent a viable, cost-effective path toward lifelong autonomous intelligence.
