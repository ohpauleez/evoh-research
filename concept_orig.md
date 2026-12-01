# Discovery-driven, multi-model recursive agents with adaptive memory

The vision for this work is to create a "higher-order harness" like [Google's harness2](https://github.com/google-research/harness2) for recursive agent harnessing in open worlds, by composing multiple approaches of recursive self-improvement, and merging in the concepts from [neurosymbolic LM harnesses](https://arxiv.org/abs/2611.28298v1) and compositional generalizers, like [harness-cg](https://github.com/alexzhang13/harness-cg). The approaches will specifically favor using an approach for learned improvements through "scaling computation instead of data", heavily inspired by the "Options and Knowledge" / OaK Architecture (from the "[Alberta Plan for AI Research](http://www.incompleteideas.net/Talks/AlbertaPlan.pdf)" by Richard Sutton) and derived work like [NetworkIDBD](https://oaklab.ai/posts/learning-from-experience-instead-of-curated-datasets), and will base some architecture decisions in autonomic control design, like "MAPE-K + RL", where "Monitor, Analyze, Plan, Execute over a shared Knowledge Base" is enhanced with online reinforcement learning. The higher-order harness will ground itself in the classic autonomic computing properties: self-configuring, self-healing, self-optimizing, self-learning, and self-awareness.

Fundamental to this approach is active exploration and learning, using an AlphaEvolve style loop that continually runs in the background, directed by harness interactions. Additional controls around this mechanism can be added, for example utility functions could be used to help guide or constrain an exploration or evolutionary update loop. Agent tooling will also help support exploration, analysis, and discovery.

The harness should also natively support multi-model configurations (cross-checking / cross-sourcing with different models, adversarial review with different LLMs) and tiered models (it internally learns model routing, favoring using a small world model, small general model, and learned memory model, all running locally, before escalating calls to a model provider). Many of these goals and ideas appear in other similar projects, such as [LIFE](https://arxiv.org/abs/2604.12874) (a reasoning and Learning framework that is Incremental, Flexible, and Energy efficient), and this project takes substantial inspiration from those works.

The construction of this harness will be a study in the core principles, tools, and approaches it aims to investigate and leverage. Items will be systematically studied, experiments will be designed and conducted, results will drive further iteration, optimization, and discovery. The base loop will be driven using agent tools and skills, and an adapted "AlphaEvolve"/LoongFlow-style loop. All results will be part of a research notebook that documents the entire process.

## Elements for investigation

### Memory as a small model

One idea for this exploration is that a small model can provide the foundation for a robust memory system that can facilitate learning. This will be an "online" system, where the model is continually updated through use. There may be many such small models, each deeply trained from experience where computation displaces raw data. The architecture may also use tiered or composite models, where one model is an "always-on" memory model, coupled tightly to the harness, and domain specific "memory models" may be swapped in or selectively used (similar routing to "experts"). This is also a possible area where NetworkIDBD can be applied.

Notable prior work in this area includes

- [MeMo: Memory as a model](https://arunv3rma.github.io/blogs/memo/) ([arXiv](https://arxiv.org/abs/2605.15156), [GitHub](https://github.com/arunv3rma/MeMo))
- Metis: Memory foundation model ([arXiv](https://arxiv.org/abs/2607.26760), [GitHub](https://github.com/MemTensor/Metis))

### Constant learning through continual learning and runtime reinforcement learning (RL)

Experience should drive learning, learning should drive knowledge, and knowledge should be used to drive decisions and actions towards a goal. Reinforcement learning should be used to drive this mechanism within the meta-harness and it should be integrated into the memory system. Notable prior work in this area includes

- MemRL: Self-evolving agents via runtime reinforcement learning on episodic memory ([arXiv](https://arxiv.org/abs/2601.03192), [GitHub](https://github.com/MemTensor/MemRL))
- [MEM1: Learning to synergize memory and reasoning for efficient long-horizon agents](https://mit-mi.github.io/mem1-site/) ([arXiv](https://arxiv.org/abs/2506.15841), [GitHub](https://github.com/MIT-MI/MEM1))

Memory policies can also be learned, providing a "learned" integration for the harness and agent itself. This has been illustrated in work like Mem-alpha: Learning memory construction via reinforcement learning ([arXiv](https://arxiv.org/abs/2509.25911), [GitHub](https://github.com/wangyu-ustc/Mem-alpha)).

### World models, domain world models, counterfactual world models

Composed world models provide two important capabilities for recursive agents: a decoupled environment simulator suitable for driving agentic RL loops, and robust "next-state" prediction along with lookahead planning / fact-augmented lookahead. The combination of these capabilities also provides an agent with a capability to reason about "What if..." scenarios. A world model can also serve as an auxiliary model for an agent or harness; the world model may be augmenting another general purpose model.

From another more holistic perspective, a general model may provide general prior knowledge and useful tool-calling (via next-token prediction), a world model provides "next-state" prediction (aiding in robust planning), and a memory model provides an online model that integrates the two with learned experience. Additionally, a world model can provide an environment simulator for a memory model (or an AlphaEvolve style loop) to drive agentic RL loops. Notable work in this area includes

- [Qwen-AgentWorld: Language World Models for General Agents](https://qwen.ai/blog?id=qwen-agentworld) ([arXiv](https://arxiv.org/abs/2606.24597), [GitHub](https://github.com/QwenLM/Qwen-AgentWorld))
- [Meta Code World Model: An Open-Weights LLM for Research on Code Generation with World Models](https://ai.meta.com/research/publications/cwm-an-open-weights-llm-for-research-on-code-generation-with-world-models/) ([arXiv](https://arxiv.org/abs/2510.02387), [GitHub](https://github.com/facebookresearch/cwm))
- A lightweight library for energy-based joint-embedding predictive architectures ([arXiv](https://arxiv.org/abs/2602.03604), [GitHub](https://github.com/facebookresearch/eb_jepa))
- [H-JEPA: End-to-End Learning of Hierarchical World Models for Visual Planning](https://h-jepa.com/) ([arXiv](https://arxiv.org/abs/2610.06805), [GitHub](https://github.com/kevinghst/H-JEPA))
- Counterfactual World Models: JEPAs That Reason About "What If" ([arXiv](https://arxiv.org/abs/2611.24778v1), [GitHub](https://github.com/galilai-group/counterfactual-WM))
- Adapt for Planning, Not just Prediction: Optimistic Test-Time World Model Adaptation ([arXiv](https://arxiv.org/abs/2610.35636), [GitHub](https://github.com/akshaymete/optta))

The world models may also be tiered or composed in a similar software architecture as the memory models. H-JEPA provides another direction for investigation: learning hierarchical world models with distinct latent spaces and prediction timescales, with higher-level plans supplying subgoals to lower-level planners. For example, there could be a generalized world model (as illustrated by Qwen-AgentWorld), but it might be tiered with a specialized world model targeted at a specific runtime, virtual machine, or domain (eg: Java to JVM Bytecode to Java Pathfinder symbolic execution; Or tailored specific to Python, the Python VM, as was done in Meta's CWM). This opens the opportunity to have the harness learn a world model as day-to-day work is being performed, which could take many forms (a NetworkIDBD model, SFT an existing model, [LoRA](https://github.com/codelion/ellora/blob/main/Ellora_Recipe_6_Execution_World_Model_Thinking_LoRA.ipynb), [programs-as-weights](https://arxiv.org/abs/2607.02512), online JEPA, etc.), and the JEPA models are exceptionally size-efficient.

### Constant exploration, experimentation, optimization, and discovery

This project is centered around building an evolutionary coding agent for software engineering as well as scientific and algorithmic discovery and optimization. Two related approaches help deliver towards that goal: An AlphaEvolve style system and Harness2 recursive self improvement system. Both systems are intended to have a symbiotic relationship with the other elements being investigated, listed above.

Using the same approaches established by AlphaEvolve, OpenEvolve, LEVI, and ShinkaEvolve, the agent will run constant exploration, experimentation, optimization, and discovery. The core working loop will run on a local model, with proposed exploration, experiment design, and analysis run with a more powerful model. The work will be guided by invariants, fitness functions, utility functions, generic verification or generic unbounded goals (eg: "Make the signal classification algorithm faster"). This work will integrate with the world models, reinforcement learning, and memory model systems.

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
- EvoHarness-RL ([arXiv](https://arxiv.org/abs/2608.05446), [GitHub](https://github.com/EvoHarnessRL/EvoHarness-RL))

### Related references

- [OptiLLM](https://github.com/algorithmicsuperintelligence/optillm) - Optimizing inference proxy for LLMs
- [A Survey of Self-Evolving Agents: What, When, How, and Where to Evolve on the Path to Artificial Super Intelligence](https://arxiv.org/pdf/2507.21046) ([arXiv](https://arxiv.org/abs/2507.21046))
- Godel Agent: A Self-Referential Agent Framework for Recursive Self-Improvement. Single-agent self-rewriting through prompting and Python monkey-patching ([arXiv](https://arxiv.org/abs/2410.04444), [GitHub](https://github.com/Arvid-pku/Godel_Agent))
- [Prime Agent](https://www.primeintellect.ai/blog/prime-agent) - A self-improving RLM harness, based around a REPL ([arXiv](https://arxiv.org/abs/2608.23552), [GitHub](https://github.com/PrimeIntellect-ai/prime-agent))
- [Continual Harness](https://sethkarten.ai/continual-harness/) - A reset-free, online adaption, self-improving harness ([arXiv](https://arxiv.org/abs/2605.09998), [GitHub](https://github.com/sethkarten/continual-harness))
- [Millennium Harness](https://github.com/sahibzada-allahyar/Formal-Verification-RSI) - formally verified recursive self improvement
- [Strands Agent Framework](https://strandsagents.com/) - including a [System One Decision model](https://github.com/strands-labs/strands-decider) ([GitHub](https://github.com/strands-agents/harness-sdk), [drug discovery research assistant use case](https://aws.amazon.com/blogs/machine-learning/build-a-drug-discovery-research-assistant-using-strands-agents-and-amazon-bedrock/))
- Looped Transformers: like [Inkling Mini 2](https://thinkingmachines.ai/news/inkling-2-mini/) (26.4B A5.4B) and [GLM 5.4](https://z.ai/blog/glm-5.4) (750B)
- Small RLM models like [RLM-27B](https://huggingface.co/a1zhang/RLM-27B) (built on top of Qwen 3.8 27B)
