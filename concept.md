# Discovery-driven, multi-model recursive agents with adaptive memory

The vision for this work is to create a "higher-order harness" like [Google's harness2](https://github.com/google-research/harness2) for recursive agent harnessing in open worlds, by composing multiple approaches of recursive self-improvement and drawing on neurosymbolic harnesses for compositional generalization, as explored in [Language Model Harnesses can be Compositional Generalizers](https://arxiv.org/abs/2611.28298v1) and its [harness-cg implementation](https://github.com/alexzhang13/harness-cg).

The project favors learned improvements through "scaling computation instead of data": it investigates whether general use and computation devoted to exploration, optimization, execution-grounded experience generation, replay, and adaptation can produce durable improvements under a controlled external-data budget. Experience-generated data, additional inference, and retained learning will be measured separately. This direction is heavily inspired by the "Options and Knowledge" / OaK Architecture (from the "[Alberta Plan for AI Research](http://www.incompleteideas.net/Talks/AlbertaPlan.pdf)" by Richard Sutton) and derived work like [NetworkIDBD](https://oaklab.ai/posts/learning-from-experience-instead-of-curated-datasets).

Some architecture decisions will draw on autonomic control design, such as "MAPE-K + RL", where "Monitor, Analyze, Plan, Execute over a shared Knowledge Base" is enhanced with online reinforcement learning. OaK and MAPE-K provide distinct architectural ideas whose contributions will be evaluated. The higher-order harness will ground itself in the classic autonomic computing properties: self-configuring, self-healing, self-optimizing, self-learning, and self-awareness, with self-awareness expressed through measurable self-assessment.

Fundamental to this approach is active exploration and learning, using an AlphaEvolve style background loop directed by harness interactions. Background exploration will be scheduled according to available resources, interactive workload, and estimated future benefit. The target of this loop may be a project-specific task or a direct harness action itself. Utility functions could help guide or constrain exploration, evolutionary updates, and decisions about when to study or pause. Aspects of this active exploration and learning process will draw inspiration from the [Sleep framework](https://research.google/blog/the-sleep-framework-a-new-way-for-llms-to-retain-knowledge-in-continual-learning/) ([arXiv](https://arxiv.org/abs/2606.03979)). Agent tooling will also help support exploration, analysis, and discovery.

The harness should also natively support multi-model configurations (cross-checking / cross-sourcing with different models, adversarial review with different LLMs) and tiered models (it internally learns model routing, favoring using a small world model, small general model, and learned memory model, all running locally, before escalating calls to a model provider). Many of these goals and ideas appear in other similar projects, such as [LIFE](https://arxiv.org/abs/2604.12874) (a reasoning and Learning framework that is Incremental, Flexible, and Energy efficient), and this project takes substantial inspiration from those works.

Local model sizes, simultaneous residency, and update schedules will follow measured hardware feasibility. Learned routing approaches such as [RouteLLM: Learning to Route LLMs with Preference Data](https://arxiv.org/abs/2406.18665) provide a concrete comparison for selective escalation, and [NVIDIA's Switchyard](https://github.com/NVIDIA-NeMo/Switchyard) provides an additional approach to consider. Experiments will investigate when routing and cross-model review improve independently assessed outcomes after accounting for their overhead and correlated errors.

[DR Tulu 2](https://allenai.org/blog/dr-tulu2) and its DR-Anything framework illustrate a complementary approach: improving a compact specialist through reinforcement learning in locally served, task-specific environments (for DR Tulu 2, that was deep research within a search environment). This motivates investigating controlled experience generation and focused models as potential reusable components of the higher-order harness, as well as highlighting cost-effective training approaches. There are similar themes found in Google's [CellGemma](https://blog.google/innovation-and-ai/models-and-research/google-deepmind/cellgemma/) work. Other similarities can be drawn to Qwen AgentWorld as well (discussed below).

The construction of this harness will be a study in the core principles, tools, and approaches it aims to investigate and leverage. Items will be systematically studied, experiments will be designed and conducted, results will drive further iteration, optimization, and discovery. The base loop will be driven using agent tools and skills, and an adapted "AlphaEvolve"/LoongFlow-style loop. All results will be part of a research notebook that documents the entire process.

## Elements for investigation

### Memory as a small model

One idea for this exploration is that a small adaptive model can provide a foundation for a robust online memory system. Memory may evolve through parameter updates, learned state updates, or explicit storage operations. These mechanisms have different capacity, correction, persistence, and resource properties. The project will investigate:

- Gradient-trained auxiliary memory models, such as MeMo.
- Native dynamic memory state with frozen learned weights, such as Metis, whose online memory updates use forward computation without gradient training of those weights.
- Learned compact reasoning or context state, such as MEM1.
- Explicit episodic and procedural stores, and hybrids combining these mechanisms.

There may be many small memory models that learn from generated experience and replay. The architecture may also use tiered or composite models, where one model is an "always-on" memory model, coupled tightly to the harness, and domain-specific memory models may be swapped in or selectively used (similar routing to "experts"). This is also a possible area where NetworkIDBD can be applied.

An important question is when accumulated memory helps or harms future work. Partial relevance, stale procedures, retrieval competition, and the receiving model's capabilities may change the value of the same experience. Experiments will compare retention, correction, transfer, and complete resource cost, including structured experience documents as an inexpensive baseline before learned memory control.

Notable prior work in this area includes

- [MeMo: Memory as a model](https://arunv3rma.github.io/blogs/memo/) ([arXiv](https://arxiv.org/abs/2605.15156), [GitHub](https://github.com/arunv3rma/MeMo))
- Metis: Memory foundation model ([arXiv](https://arxiv.org/abs/2607.26760), [GitHub](https://github.com/MemTensor/Metis))
- REM: What to Store, When to Recall, What to Forget in Experience Memory for Coding Agents ([arXiv](https://arxiv.org/abs/2610.27377))
- When Continual Learning Moves to Memory: A Study of Experience Reuse in LLM Agents ([arXiv](https://arxiv.org/abs/2604.27003))

### Constant learning through continual learning and runtime reinforcement learning (RL)

Experience should drive learning, learning should drive knowledge, and knowledge should be used to drive decisions and actions towards a goal. Reinforcement learning is a central research direction for this mechanism within the meta-harness and its integration with memory. Its incremental value will be tested against supervised, heuristic, and bandit alternatives for the particular decision being learned. It's likely a hybrid approach will be used in the final harness.

Sustained learning requires both retention of useful prior knowledge and preservation of the ability to acquire new knowledge. Experiments will examine forgetting, negative transfer, loss of plasticity, and sensitivity to early experience over extended task streams. [Loss of plasticity in deep continual learning](https://www.nature.com/articles/s41586-024-07711-7) and [The Primacy Bias in Deep Reinforcement Learning](https://arxiv.org/abs/2205.07802) motivate measuring fresh-learning ability after substantial use as well as retention. Their results provide candidate mechanisms and comparisons whose usefulness for agent memory remains to be established.

Notable prior work in runtime learning and memory coordination includes

- MemRL: Self-evolving agents via runtime reinforcement learning on episodic memory ([arXiv](https://arxiv.org/abs/2601.03192), [GitHub](https://github.com/MemTensor/MemRL)) (Note: The triples should be extended into bitemporal quads)
- [MEM1: Learning to synergize memory and reasoning for efficient long-horizon agents](https://mit-mi.github.io/mem1-site/) ([arXiv](https://arxiv.org/abs/2506.15841), [GitHub](https://github.com/MIT-MI/MEM1))

Memory policies can also be learned, providing a "learned" integration for the harness and agent itself. This has been illustrated in work like Mem-alpha: Learning memory construction via reinforcement learning ([arXiv](https://arxiv.org/abs/2509.25911), [GitHub](https://github.com/wangyu-ustc/Mem-alpha)) and [MemRSI: Learning Self-Improving Memory Agents via Recursive Policy-Harness Evolution](https://litong-liu.github.io/MemRSI/) ([arXiv](https://arxiv.org/abs/2611.36706), [GitHub](https://github.com/Litong-Liu/MemRSI)).

Experience can also be distilled into reusable examples and procedures without parameter updates. [ExpeL: LLM Agents Are Experiential Learners](https://arxiv.org/abs/2308.10144) and [Agentic Context Engineering: Evolving Contexts for Self-Improving Language Models](https://arxiv.org/abs/2510.04618) provide practical directions for experience reuse and incremental lesson construction. The study will distinguish reflection that improves another attempt at the current task from retained experience that improves a new task, and will evaluate learned memory policies and parameter updates as separate interventions.

### World models, domain world models, counterfactual world models

The project will investigate whether compact, specialized, or composed world models improve software-engineering decisions through transition prediction, counterfactual evaluation, and simulated experience. Two intended capabilities are a decoupled environment simulator suitable for agentic RL loops, and useful "next-state" prediction for lookahead planning / fact-augmented lookahead. These capabilities could also support reasoning about "What if..." scenarios using a counterfactual world model. A world model may serve as an auxiliary model augmenting another general-purpose model.

From a more holistic perspective, a general model may provide prior knowledge and useful tool-calling, a world model may predict the consequences of actions, and a memory model may integrate them with learned experience. Useful world models may predict decision-relevant outcomes rather than reconstruct complete execution state. Their planning and learning value will be assessed against direct execution and symbolic or reference simulation, accounting for prediction errors, rollout length, and complete resource cost. Notable work in this area includes

- [Qwen-AgentWorld: Language World Models for General Agents](https://qwen.ai/blog?id=qwen-agentworld) ([arXiv](https://arxiv.org/abs/2606.24597), [GitHub](https://github.com/QwenLM/Qwen-AgentWorld))
- [Meta Code World Model: An Open-Weights LLM for Research on Code Generation with World Models](https://ai.meta.com/research/publications/cwm-an-open-weights-llm-for-research-on-code-generation-with-world-models/) ([arXiv](https://arxiv.org/abs/2510.02387), [GitHub](https://github.com/facebookresearch/cwm))
- A lightweight library for energy-based joint-embedding predictive architectures ([arXiv](https://arxiv.org/abs/2602.03604), [GitHub](https://github.com/facebookresearch/eb_jepa))
- [H-JEPA: End-to-End Learning of Hierarchical World Models for Visual Planning](https://h-jepa.com/) ([arXiv](https://arxiv.org/abs/2610.06805), [GitHub](https://github.com/kevinghst/H-JEPA))
- Counterfactual World Models: JEPAs That Reason About "What If" ([arXiv](https://arxiv.org/abs/2611.24778v1), [GitHub](https://github.com/galilai-group/counterfactual-WM))
- Adapt for Planning, Not just Prediction: Optimistic Test-Time World Model Adaptation ([arXiv](https://arxiv.org/abs/2610.35636), [GitHub](https://github.com/akshaymete/optta))
- When to Trust Your Model: Model-Based Policy Optimization ([arXiv](https://arxiv.org/abs/1906.08253))
- The Value Equivalence Principle for Model-Based Reinforcement Learning ([arXiv](https://arxiv.org/abs/2011.03506))

The world models may also be tiered or composed in a similar software architecture as the memory models. H-JEPA provides another direction for investigation: learning hierarchical world models with distinct latent spaces and prediction timescales, with higher-level plans supplying subgoals to lower-level planners. For example, there could be a generalized world model (as illustrated by Qwen-AgentWorld), but it might be tiered with a specialized world model targeted at a specific runtime, virtual machine, or domain (eg: Java to JVM Bytecode to Java Pathfinder symbolic execution; Or tailored specific to Python, the Python VM, as was done in Meta's CWM). This opens the opportunity to investigate learning a world model as day-to-day work is performed, through approaches such as a NetworkIDBD predictor, SFT of an existing model, [LoRA](https://github.com/codelion/ellora/blob/main/Ellora_Recipe_6_Execution_World_Model_Thinking_LoRA.ipynb), [MoE-CL](https://arxiv.org/abs/2509.18133v2), or online JEPA / test-time adaptation JEPA. [Program-as-Weights](https://arxiv.org/abs/2607.02512) supplies related inspiration for compact reusable learned artifacts; its usefulness for transition prediction is a separate research question. Compact JEPA demonstrations motivate a size-efficiency investigation, while their capacity, training cost, and planning value in software domains require measurement.

### Constant exploration, experimentation, optimization, and discovery

This project is centered around building an evolutionary coding agent for software engineering as well as scientific and algorithmic discovery and optimization. Two related approaches help deliver towards that goal: An AlphaEvolve style system and Harness2 recursive self improvement system. Both systems are intended to have a symbiotic relationship with the other elements being investigated, listed above.

Using approaches established by AlphaEvolve, OpenEvolve, LEVI, ShinkaEvolve, and LoongFlow, the agent will pursue ongoing exploration, experimentation, optimization, and discovery through an adaptively scheduled background loop. The core working loop is intended to run on a local model where feasible, with proposed exploration, experiment design, and analysis run with a more powerful model. The work will be guided by invariants, fitness functions, utility functions, generic verification or generic unbounded goals (eg: "Make the signal classification algorithm faster"). This work will integrate with the world models, reinforcement learning, and memory model systems. Experiments will assess whether future benefits justify discovery costs and contention with interactive work.

These goals are similar to the goals stated by Discovery Loop, except applied to problems-in-the-small, integrated directly into the agent, driving task and goal focused learning.

Notable work in this area includes

- [AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/): an evolutionary coding agent powered by large language models for general-purpose algorithm discovery and optimization ([arXiv](https://arxiv.org/abs/2506.13131), [GitHub](https://github.com/google-deepmind/alphaevolve))
- [OpenEvolve](https://algorithmicsuperintelligence.ai/blog/index.html) ([GitHub](https://github.com/algorithmicsuperintelligence/openevolve)) and enhancements like CodeEvolve ([arXiv](https://arxiv.org/abs/2605.04677))
- [ShinkaEvolve](https://sakanaai.github.io/ShinkaEvolve/) ([arXiv](https://arxiv.org/abs/2509.19349), [GitHub](https://github.com/SakanaAI/shinkaevolve))
- AlphaResearch ([arXiv](https://arxiv.org/abs/2511.08522), [GitHub](https://github.com/answers111/alpha-research))
- [LEVI](https://ttanv.github.io/levi/) ([arXiv](https://arxiv.org/abs/2605.09764), [GitHub](https://github.com/ttanv/levi))
- LoongFlow: Directed evolutionary search vs a cognitive plan-execute-summarize paradigm ([arXiv](https://arxiv.org/abs/2512.24077), [GitHub](https://github.com/baidu-baige/LoongFlow))

Agent tooling will help support this embedded evolutionary loop, using approaches like [Asta Agents](https://allenai.org/asta/agents) for tooling specific to literature surveys, exploration, and data analysis ([GitHub](https://github.com/allenai/agent-baselines)), in addition to standard agent tools like Web Search and Skills (eg: [Asta Skills](https://github.com/allenai/asta-plugins) for scientific research, Alloy and Z3 skills for modeling and analysis, enhanced formally verified coding tools). These agent tools can also be used to extend the core capabilities of the discovery and optimization systems. For example, LoongFlow's "Summarize" phase may be extended with Asta's data analysis or [Theorize](https://allenai.org/blog/theorizer) functionality.

But the harness itself also has a recursive self-improvement construction, following the design from Harness2 using the split of task-level recursion and harness-level recursion. This is further enhanced with a design similar to MemRL, but adapted for overall harness improvements:

- Harness2 ([arXiv](https://arxiv.org/abs/2610.14224), [GitHub](https://github.com/google-research/harness2))
- [EvoHarness-RL](https://evoharnessrl.github.io/) ([arXiv](https://arxiv.org/abs/2608.05446), [GitHub](https://github.com/EvoHarnessRL/EvoHarness-RL))
- Harness-cg ([arXiv](https://arxiv.org/abs/2611.28298), [GitHub](https://github.com/alexzhang13/harness-cg))
- [Meta-Harness](https://yoonholee.com/meta-harness/) ([arXiv](https://arxiv.org/abs/2603.28052), [GitHub](https://github.com/stanford-iris-lab/meta-harness))

Archive-based harness evolution is another direction, informed by [Darwin Gödel Machine: Open-Ended Evolution of Self-Improving Agents](https://arxiv.org/abs/2505.22954), [Hyperagents](https://arxiv.org/abs/2603.19461) ([GitHub](https://github.com/facebookresearch/HyperAgents)), and [Automated Design of Agentic Systems](https://arxiv.org/abs/2408.08435). Candidate solutions and harness variants may be retained as research stepping stones even when they are not selected for active use. Research-archive retention and promotion to the active harness are distinct decisions whose effects will be studied.

At the opposite end of harness complexity, [Freehand: The Bitter Lesson Comes to Agent Harnesses](https://microsoft.github.io/FreeHand/) ([arXiv](https://arxiv.org/abs/2612.02442), [GitHub](https://github.com/microsoft/FreeHand)) demonstrates that stripping preset workflows, specialized tools, and fixed-threshold compaction down to a minimal descriptive prompt, a self-timed shell, model-managed context, and a per-turn resource meter can outperform heavier harnesses on frontier models while trailing them on weaker models. This provides an essential minimalist comparator—and motivates evaluating subtractive as well as additive harness changes across model tiers.

Retained improvements must demonstrate value on subsequent tasks after discovery stops. [Large Language Monkeys: Scaling Inference Compute with Repeated Sampling](https://arxiv.org/abs/2407.21787) motivates equal-budget repeated-sampling comparisons to distinguish additional current-task search from learning retained for future work.

## Evidence-guided integration

Components will be integrated incrementally, with experiments testing their individual contributions and interactions. Evaluation will distinguish immediate search gains from improvements retained on future tasks, and will measure transfer, regressions, correction, learning capacity, and complete resource cost. Repeatedly consulted evaluators will be treated as development evidence, with separate independent assessment. The usefulness of memory, routing, review, simulation, and background study may depend on the recipient model, task distribution, and operating conditions.

The goal is a useful daily-working prototype throughout this process. [project.md](project.md) defines the hypotheses and research progression; the [literature survey and experimental review](docs/lit-survey-and-experimental-review.md) records supporting findings, evidence limits, and proposed experimental refinements.

## Related references

- [Reference list on Semantic Scholar](https://www.semanticscholar.org/shared/library/folder/15713739)
- [OptiLLM](https://github.com/algorithmicsuperintelligence/optillm) - Optimizing inference proxy for LLMs
- [A Survey of Self-Evolving Agents: What, When, How, and Where to Evolve on the Path to Artificial Super Intelligence](https://arxiv.org/pdf/2507.21046) ([arXiv](https://arxiv.org/abs/2507.21046))
- Godel Agent: A Self-Referential Agent Framework for Recursive Self-Improvement. Single-agent self-rewriting through prompting and Python monkey-patching ([arXiv](https://arxiv.org/abs/2410.04444), [GitHub](https://github.com/Arvid-pku/Godel_Agent))
- [Prime Agent](https://www.primeintellect.ai/blog/prime-agent) - A self-improving RLM harness, based around a REPL ([arXiv](https://arxiv.org/abs/2608.23552), [GitHub](https://github.com/PrimeIntellect-ai/prime-agent))
- [Continual Harness](https://sethkarten.ai/continual-harness/) - A reset-free, online adaption, self-improving harness ([arXiv](https://arxiv.org/abs/2605.09998), [GitHub](https://github.com/sethkarten/continual-harness))
- [Millennium Harness](https://github.com/sahibzada-allahyar/Formal-Verification-RSI) - formally verified recursive self improvement
- [Strands Agent Framework](https://strandsagents.com/) - including a [System One Decision model](https://github.com/strands-labs/strands-decider) ([GitHub](https://github.com/strands-agents/harness-sdk), [drug discovery research assistant use case](https://aws.amazon.com/blogs/machine-learning/build-a-drug-discovery-research-assistant-using-strands-agents-and-amazon-bedrock/))
- Looped Transformers: like [Inkling Mini 2](https://thinkingmachines.ai/news/inkling-2-mini/) (26.4B A5.4B) and [GLM 5.4](https://z.ai/blog/glm-5.4) (750B)
- Small RLM models like [RLM-27B](https://huggingface.co/a1zhang/RLM-27B) (built on top of Qwen 3.8 27B)
- [Don't train the model, evolve the harness](https://huggingface.co/spaces/joelniklaus/harness-optimization) by Joel Niklaus, July 2026
- [Harness adapters at scale](https://huggingface.co/blog/harness-adapters-at-scale)
- [RSI-Compass](https://hypervolve-ai.github.io/rsi-compass/) - Extensible evaluation framework and benchmark suite for autonomous research, self-improvement, and recursive self-improvement ([arXiv](https://arxiv.org/abs/2612.18769), [GitHub](https://github.com/hypervolve-ai/rsi-compass))
- CoEvoBench - Benchmark evaluating LLM researchers co-evolving both model weights and agent harnesses ([arXiv](https://arxiv.org/abs/2611.27116), [GitHub](https://github.com/AlibabaResearch/CoEvoBench))
- [RoVeRSI](https://roversi-paper.github.io/) ([arXiv](https://arxiv.org/abs/2612.25282), [GitHub](https://github.com/roversi-paper/RoVeRSI))
- [Sage Evolve](https://sage-evolve.github.io/) ([arXiv](https://arxiv.org/abs/2612.24800), [GitHub](https://github.com/InternLM/Sage-Evolve))

