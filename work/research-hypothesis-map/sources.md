# Source register

Accessed 2026-11-29. This is a bounded evidence map, not a reproduction study. Paper results below are author-reported; source inspection establishes what a source says, not that this project reproduced it. Local code citations refer to the pinned commits below. Web documentation is an access-date snapshot without a release pin.

Evidence levels: **code inspected**, **selected full text inspected**, **abstract inspected**, **official documentation inspected**, and **secondary/unverified**. Mathematical deductions in the claim audit are distinct from literature evidence.

## S01 — Project inputs

- [Project](../../project.md), [concept](../../concept.md), and [alternative interpretation](../../docs/recursive-agent-hypotheses-and-experiments.md).
- Locators: project H1–H9, A1–A6, Scope and resources; concept lines 3–9, 15, 24–43, 47–67; alternative sections 1–4 (line locators in the audit).
- These establish intent, constraints, and candidate claims, not experimental evidence. Java preferred; TypeScript/Python/Rust by experimental fit; GPU 16–24 GB VRAM, RAM 32–64 GB; provider target < USD 100/day, AWS target ≤ USD 30/day.

## S02 — Harness2: task and harness recursion

- Paper: https://arxiv.org/abs/2610.14224v1 — Ruiyao Xu et al., *Harness²: Recursive Agent Harnessing for an Open World*. Abstract inspected.
- Repository: https://github.com/google-research/harness2; commit `6868817518876de8fd170c6a8354daca273b6191`, verified with `git submodule status` and `git -C references/projects/harness2 rev-parse HEAD`.
- **Code inspected:** [README](../../references/projects/harness2/README.md), lines 23–48 and 68–73: frozen-weight task-level Propose–Probe–Compose, persistent improvement harness, editable components, OpenCode/Codex executors. Author-reported gains are scoped to its professional benchmarks and model–harness configurations.
- [Recursion](../../references/projects/harness2/harness2/core/recursion.py), lines 15–19 and 114–138: rollout/improvement-stage accounting and structural/adapter validation, including exclusion of grader verdicts. These checks are not proofs of arbitrary generated-code correctness.
- [Library](../../references/projects/harness2/harness2/core/library.py), lines 15–24, 43–47, 79–105, 106–152: same-domain storage of full adopted harness trees and cue/lesson/evidence records. The inspected library is explicit filesystem memory, not a trained parametric memory or an RL utility critic.
- Focused-pass reinspection: [selection](../../references/projects/harness2/harness2/core/selection.py), lines 93–111, excludes base executions from final selection; [ledger](../../references/projects/harness2/harness2/core/ledger.py), lines 15–18 and 26–33, counts 4k rollouts/3k improvement stages, with selection/reflection recorded outside that ledger. Incumbent-retention and complete-cost comparisons must be explicit project adaptations.
- [OpenCode substrate](../../references/projects/harness2/harness2/substrate/opencode.py), lines 15–25, 42–88, 173–220: benchmark-specific installation modes and editable surface. Its `plugin`/agent delivery conventions must be assessed against current V2 rather than copied blindly.
- [Benchmark guide](../../references/projects/harness2/docs/BENCHMARKS.md), lines 11–16, 34–39, 41–68, 74–78, 117–122: **LAB means Harvey legal-work tasks**, JobBench professional tasks, WorkBuddy office/web/code with separate evaluation. Do not conflate this LAB with S06's Lifelong Agent Bench.
- Gap: no experiment here establishes online memory learning, local-model performance, or Java transfer.

## S03 — harness-cg: compositional generalization

- Paper: https://arxiv.org/abs/2611.28298v1 and https://arxiv.org/html/2611.28298v1 — Alex L. Zhang, Souradip Chakraborty, Omar Khattab, MIT CSAIL, *Language Model Harnesses can be Compositional Generalizers*. Abstract and selected full text inspected: §§2, 3.1–3.3, 4.1–4.3, Tables 1–5.
- Repository: https://github.com/alexzhang13/harness-cg; commit `5272afdcb25a156c1b9b89cb479ae0604af249d7`, verified with `git -C references/projects/harness-cg rev-parse HEAD`.
- [README](../../references/projects/harness-cg/README.md), lines 5–17, 23–32: RLM, LM+REPL/CodeAct, Pi, Transformer baselines; SFT/RL artifacts; largest runs use 8 × 80 GB GPUs. The README contains no canonical link to this new paper; search located it, and the paper itself explicitly links this repository and names MIT CSAIL.
- [RLM environment](../../references/projects/harness-cg/src/rlm_train/env.py), lines 1–6, 55–95, 130–183: root trajectory training interface, optional sub-model calls, separately summed sub-call usage, and output truncation. Turning sub-calls off also changes output truncation, so this is not a perfectly isolated delegation-only ablation.
- [Composition README](../../references/projects/harness-cg/experiments/sec4.3_recursion_composition/README.md), lines 5–19, 45–46, and [gate implementation](../../references/projects/harness-cg/experiments/sec4.3_recursion_composition/gated_chain.py), lines 30–50: score-gated task chains and fresh RLM handoff. The task pool was selected for a particular model's reliability; it is not a random sample of general software work.
- Author-reported length/strategy transfer supports testing decomposition and surrogate training; §4.1 explicitly shows RL behavior need not generalize. This research trains model behavior within a harness, unlike S02's frozen-weight harness-artifact edits. Composing solvers is distinct from autonomously rewriting the harness.
- The concept's “neurosymbolic LM harnesses” paper link and its harness-cg repository reference identify this same work, not two separate sources. User wording “cg-harness” is resolved to `harness-cg`.

## S04 — MeMo: parametric auxiliary memory

- https://arxiv.org/abs/2605.15156v2 — Ryan Wei Heng Quek et al., *MeMo: Memory as a Model*. Abstract and selected PDF full text inspected.
- Locators: §4.1/Algorithm 1 reflection-QA synthesis; §4.2 answer-token SFT of a dedicated memory model; §4.3 independent corpus-specific models and merging; §4.4 structured executive queries; §5.5 model-size comparisons; Appendix B limitations.
- Frozen executive preserves its own parameters. The auxiliary model learns corpus knowledge; it is not automatically forgetting-free. Fixed-model inference retrieval cost is distinct from synthesis/training and capacity scaling. Benchmarks: BrowseComp-Plus, NarrativeQA, MuSiQue, not daily Java work.
- Local PDF SHA-256: `cc920588c0f2049e9fb02b8e5073a8ef9814f401db216e5ad91e65e3744d0e9f`.

## S05 — MEM1: trained compact reasoning state

- https://arxiv.org/abs/2506.15841v2 — Zijian Zhou et al., *MEM1: Learning to Synergize Memory and Reasoning for Efficient Long-Horizon Agents*. Abstract and selected PDF full text inspected.
- Locators: §3.1 compact `<IS>` generation and pruning, Figure 3 policy-training pipeline; abstract and §4 long-horizon evaluations. This is a learned state-consolidation policy, not MeMo's separate parametric corpus oracle.
- The abstract attributes **3.5× performance and 3.7× memory reduction** specifically to MEM1-7B versus Qwen2.5-14B-Instruct on a **16-objective multi-hop QA task**. The comparison changes model/training as well as context policy. It is not a universal architecture gain or a Java result.
- Gap: retaining compact per-turn context does not establish lossless lifelong memory or constant total interaction compute.
- Local PDF SHA-256: `9fd4873473d5721d3e3622021188ceca4021f614a60bfc38351ad4a05929168f`.

## S06 — MemRL: runtime utility learning on episodic memory

- https://arxiv.org/abs/2601.03192v2 — Shengtao Zhang et al., *MemRL: Self-Evolving Agents via Runtime Reinforcement Learning on Episodic Memory*. Abstract and selected PDF full text inspected.
- Locators: §3 Eq. (3) bootstrapped TD and Eq. (4) terminal/Monte Carlo-style reward averaging; §§4.1–4.3 Eq. (5) triplets, Eq. (6) similarity threshold, Eq. (7) **z-score-normalized** relevance/value combination; §4.4 and Appendix A.1–A.4 theoretical claims; §5.1 and Tables 1–2 evaluation; §6 limitations.
- Eq. (4) is used for injected memories; newly summarized trajectories enter as new triplets with `Q_init`. The alternative's sigmoid-score formula is not Eq. (7).
- Appendix A.1 assumes frozen inference/evaluator, fixed task distribution, and infinitely repeated updates to a state–memory pair; convergence is **in expectation**, with bounded variance. Appendix A.4 makes additional variational/policy assumptions. Those claims do not establish arbitrary open-world stability or justify treating a changed generator/harness as stationary.
- §6 explicitly identifies high-variance long-horizon updates and credit-assignment ambiguity. §5.4.1 discusses useful failure memories; utility is not merely success/failure classification.
- Benchmarks include BigCodeBench, ALFWorld, HLE, and **Lifelong Agent Bench (OS/DB)**. This LAB differs from S02's legal benchmark.
- Local PDF SHA-256: `4567d8e740a56d72d242e0038f54c20db76dee5716876b8c4afd5cc91d469571`.

## S07 — Mem-alpha: learning memory construction

- https://arxiv.org/abs/2509.25911v1 — Yu Wang et al., *Mem-α: Learning Memory Construction via Reinforcement Learning*. Abstract inspected.
- Locator: abstract: RL training on sequential chunks with downstream QA rewards; core/episodic/semantic memory tools. Reports training lengths at most 30k tokens and evaluation beyond 400k.
- Supports a memory-policy-training research direction. It does not establish online daily-work parameter learning, constant total storage, or an arbitrary 400k-token deployment target for MeMo/MEM1.

## S08 — Qwen-AgentWorld

- https://arxiv.org/abs/2606.24597v1 — Yuxin Zuo et al., *Qwen-AgentWorld: Language World Models for General Agents*. Abstract inspected.
- Locator: abstract: **35B-A3B and 397B-A17B** models, >10M interaction trajectories, CPT/SFT/RL, simulation evaluation and downstream agent training. Active parameters are not total weight-residency requirements.
- Supports language-model simulation as a mechanism. No inspected evidence establishes an equivalent 4B–9B version or its feasibility/performance on this project's hardware.

## S09 — Meta Code World Model

- https://arxiv.org/abs/2510.02387v1 — FAIR CodeGen team et al., *CWM: An Open-Weights LLM for Research on Code Generation with World Models*. Abstract inspected.
- Locator: abstract: **32B dense decoder-only LLM**, Python-interpreter and agentic-Docker mid-training, coding/math/software-engineering RL, execution-simulation research.
- Supports testing execution prediction. It is not a JEPA latent predictor, nor evidence for an available equivalent 4B software world model. General coding scores cannot isolate world-model contributions.

## S10 — Counterfactual world models

- https://arxiv.org/abs/2611.24778v1 — Randall Balestriero, Yann LeCun, Kerda Varaku, *Counterfactual World Models: JEPAs That Reason About “What If”*. Abstract and selected PDF full text inspected.
- Locators: §3.1 Eqs. (8)–(11), Proposition 3.2; §3.2 Theorem 3.3; abstract's smooth-dynamics error bound and discontinuity/coordinate-fold/action-scaling failures. Evaluations are rendered simulators and hindsight planning using an observed factual outcome.
- Exact residual reuse requires a disturbance-independent action contrast (additive response is sufficient); approximate bounds require additional smoothness/support assumptions. This is not proof of arbitrary individual counterfactual identification from factual prediction alone, nor validation in Java execution states.
- Local PDF SHA-256: `a102cc06aa6bbbd1fa4ab0ba08027661e82e212162a92bdb49cc21fd02fda23c`.

## S11 — OpTTA: task-local optimistic adaptation

- https://arxiv.org/abs/2610.35636v1 — Akshay Mete, Dileep Kalathil, P. R. Kumar, *Adapt for Planning, Not just Prediction: Optimistic Test-Time World Model Adaptation*. Abstract and selected PDF full text inspected.
- Locators: §3 task-local pretrained reset/buffer clearing; §4 Eqs. (6)–(8), Algorithm 1; §5.1 matched adaptation comparisons and robotics/navigation tasks.
- Planning-aware objective adapts selected encoder/predictor parameters. Eq. (8) normalizes gradient magnitudes and schedules optimism upward over replanning; §5.1 uses `rho = 1`. The alternative's uncertainty-based decay is a new proposal, not this algorithm. Task-local adaptation is not retained lifelong learning.
- Gap: asynchronous adaptation combined with residual reuse and software execution is an untested project proposal. Compare prediction-only adaptation before attributing benefits to optimism.
- Local PDF SHA-256: `2d421d862e9f1e6256bea7b6db19764cb3d91c374b10aaf297cac1d9e1b8c9f3`.

## S12 — AlphaEvolve

- https://arxiv.org/abs/2506.13131v1 — Alexander Novikov et al., *AlphaEvolve: A coding agent for scientific and algorithmic discovery*. Abstract inspected in the first pass; selected full text inspected in the focused second pass.
- Locators: abstract; §§2.3–2.6 (model ensemble, evaluation cascade, optional LLM feedback, MAP-Elites/island-inspired database, asynchronous throughput pipeline).
- Supports evaluator-driven code search. Neither local-model economics nor perpetual background benefit is established by this source inspection. The focused second pass covers LEVI/LoongFlow separately as S22/S23.

## S13 — Alberta Plan / OaK

- http://www.incompleteideas.net/Talks/AlbertaPlan.pdf — Rich Sutton with Mike Bowling and Patrick Pilarski, *The Alberta Plan for AI Research*. Selected slide text inspected; edition date not verified.
- Locators: slides titled “The Alberta Plan takes the conventional RL interface seriously,” “The Alberta Plan’s Research vision,” “The Oak Architecture (Options And Knowledge),” and “The 12 steps of the Alberta Plan.” Experience, continual learning, computational cost, learned features/subtasks/options/models, and discovery cycle are explicit.
- Inspiration rather than a demonstrated LM harness algorithm. OaK and MAPE-K are not the same architecture. The deck's “Big World” perspective stresses approximation and tracking.
- `webfetch` failed verbatim: `Unsupported fetched file content type: application/pdf`. Planned PDF fallback succeeded using curl/pdftotext.
- Local PDF SHA-256: `3f29b309286e7e3a0b677db82e40015f2efd405c0391ce7e4cdf7617364e1a4f`.

## S14 — NetworkIDBD

- https://oaklab.ai/posts/learning-from-experience-instead-of-curated-datasets — Oak Lab, 2026-07-13, *Learning from Experience Instead of Curated Datasets*. Primary lab exposition inspected.
- Locators: linear noisy-feature example, “NoisyMNIST” construction, Figures 7–8 and final discussion. Describes learned credit assignment and extends IDBD to neural networks.
- Evidence is constructed supervised noisy streams and weight visualizations. An LLM-memory optimizer, architecture integration, or a superiority guarantee on agent traces is not demonstrated here. A smaller telemetry/utility predictor is a plausible project candidate to test.

## S15 — OpenCode V2 extension surfaces

- https://opencode.ai/v2/docs/build/plugins and https://opencode.ai/v2/docs/build/plugins/server — official documentation inspected, accessed 2026-11-29.
- Locators: overview Parts/Load; server API Sessions, Skills, Storage, Tools, Events; Hooks → Sessions → Model requests.
- Documented candidates: plugin-scoped durable JSON storage; skill/tool/agent transforms; session instruction entries; context/compaction hooks; session model switching for subsequent requests; public event stream; experimental selected-model generation.
- Gaps: installed-version compatibility, per-call billing reconciliation, scheduling/interruptibility under load, state isolation, and event completeness need later validation. Static model/provider transforms are not a learned per-request router by themselves. The reference's legacy-looking surface conventions are not the V2 source of truth.

## S16 — Autonomic architecture, original IBM publication

- https://research.ibm.com/publications/autonomic-computing-architectural-approach-and-prototype — Steve R. White et al., 2006-01-01, *Autonomic computing: Architectural approach and prototype*. Official abstract inspected.
- Locator: abstract: high-level human objectives, self-managing resource interactions, self-configuration/optimization/healing/protection, utility functions and Unity prototype.
- Supports autonomic control and utility-guided operation. Does not equate a MAPE-K scaffold with online RL or OaK. Original MAPE-K blueprint full text was not verified in this pass (see S18).

## S17 — BigCodeBench benchmark semantics

- https://github.com/bigcode-project/bigcodebench — official README inspected, unpinned access-date snapshot.
- Locator: About → BigCodeBench: **HumanEval-like function-level code generation**, Complete and Instruct splits; Quick Start/Remote Evaluation uses execution and pass@k.
- It is not inherently a multi-turn repository-maintenance benchmark. Repeated agentic attempts are an added protocol and must be identified as such. No new checkout was created.

## S18 — MAPE-K source-discovery mismatch

- Search for an original IBM blueprint returned http://dl.icdst.org/pdfs/files/7c1fa0e8c02ace0a0cdbfd6db8f9294d.pdf. Download/inspection revealed **Huebscher and McCann, “A survey of Autonomic Computing — degrees, models and applications”**, not the original blueprint.
- Secondary text inspected: §4 and Figure 1 describe the Monitor–Analyse–Plan–Execute–Knowledge loop. Treat this as secondary context only; source identity was corrected immediately. Further original-blueprint retrieval is deferred. Do not cite it as an IBM primary paper.

## S19 — OpenEvolve: executable population-search baseline

- Repository https://github.com/algorithmicsuperintelligence/openevolve, pinned HTTP snapshot commit `01cb16ad23d40de836f58ecaf9283318bd4d52c6`; [README](../../references/papers/openevolve-README-01cb16ad23d4.txt) lines 23, 84–105, 138–148. Code inspected via archived snapshots: `openevolve/database.py` lines 172–223 (per-island feature maps/migration), `openevolve/evaluator.py` lines 115–160, 334–384 (user evaluator/cascade configuration), `openevolve/llm/ensemble.py` lines 78–150 (configured weighted model selection).
- MAP-Elites/islands, diagnostics, and configured ensembles are implemented. README showcase/popularity/determinism claims are not independently validated. Java evaluation requires an adapter; this snapshot is not another cloned submodule.

## S20 — CodeEvolve: Java/Apex runtime-guided optimization

- [Paper PDF](../../references/papers/codeevolve-2605.04677v1.pdf), https://arxiv.org/abs/2605.04677v1 — Ajay Krishna Borra et al., *CodeEvolve: LLM-Driven Evolutionary Optimization with Runtime-Enriched Target Selection for Multi-Language Code Enhancement*. Selected full text inspected: §§3.1–3.5, §4/Table 1, §5/Table 2.
- JFR-weighted target selection, restricted writable context, repair/MCTS, and staged evaluation. Seven Salesforce Monolith hotspot results average across four CodeEvolve model settings, whereas the single-pass comparator uses Claude 4 Sonnet. The reported 15.22× arithmetic mean is not application-wide speedup or a matched-model result. No public implementation identified in inspected paper links; S19 README explicitly identifies the OpenEvolve extension relationship.

## S21 — ShinkaEvolve: parent selection, novelty, bandit ensemble

- [Paper PDF](../../references/papers/shinkaevolve-2509.19349v1.pdf), https://arxiv.org/abs/2509.19349v1 — Robert Tjarko Lange, Yuki Imajuku, Edoardo Cetin. Selected full text inspected: §§3.1–3.3, 4.1–4.2, §5/Figure 9, §6 limitations.
- Repository https://github.com/SakanaAI/ShinkaEvolve; commit `d9d53e81591ff585275bf65145a88245d05a0db6`; [README](../../references/papers/shinkaevolve-README-d9d53e81591f.txt) lines 21–54, 113–170, 224–240. Selected code: `shinka/core/novelty_judge.py` lines 11–107 (similarity/judge metadata), `shinka/llm/bandit_state.py` lines 1–84 (versioned persistent statistics); sampler snapshot also archived. [Current project page](../../references/papers/shinkaevolve-project-2026-11-29.html) inspected.
- Paper describes relative-improvement UCB-style selection, archive/inspiration sampling, embedding/judge filtering, and meta-scratchpad. AIME scaffold transfer is bounded to years/models tested. Approximately 150 evaluated proposals is not total call cost. Figure/prose wording differs about incremental effects; no precise universal effect is inferred. Later code features are not paper-era evidence.

## S22 — LEVI: seed diversity, role routing, proxy ranking

- [Paper PDF](../../references/papers/levi-2605.09764v1.pdf), https://arxiv.org/abs/2605.09764v1 — Temoor Tanveer. Selected full text inspected: §§3.1–3.3/Algorithms 1–2, §4.1/Figures 3–5, §4.2/Table 2, §5 limitations and acknowledgments.
- Repository https://github.com/ttanv/levi; commit `341bd17d78c85441502d1d20663755d7748e9902`; [README](../../references/papers/levi-README-341bd17d78c8.txt) lines 18–24, 95–112. Selected code: `levi/init/proxy_benchmark.py` lines 55–80, 83–146, 154–169; `levi/pipeline/producer.py` lines 47–150; `levi/pool/cvt_map_elites.py` class/sampler definitions. [Project page](../../references/papers/levi-project-2026-11-29.html) inspected.
- Role-aware refinement/structural jumps and CVT archive/calibration are distinct from a universal confidence router. Same-model/750-successful-evaluation/three-seed comparisons on two systems tasks support architecture study; Table 1's published-budget comparisons mix model and architecture. TPU serving and MiMo's 309B total parameters limit inference from reported dollar budgets to local feasibility. Proxy ranking needs validation on descendants; §5 explicitly leaves wall-clock study incomplete.

## S23 — LoongFlow: lineage-aware PES and explicit evolutionary memory

- [Paper PDF](../../references/papers/loongflow-2512.24077v1.pdf), https://arxiv.org/abs/2512.24077v1 — Chunhui Wan et al. Selected full text inspected: §§3–4 mechanism, §5.3/Tables 3–4, §5.4 ablations.
- Repository https://github.com/baidu-baige/LoongFlow; commit `945c78bc1554f8281aac40320b3599bd68d528d7`; [README](../../references/papers/loongflow-README-945c78bc1554.txt) lines 125–155, 157–234. Code inspected: `src/loongflow/agentsdk/memory/evolution/in_memory.py` lines 23–88; `.../boltzmann.py` lines 12–89, 92–145; planner snapshot archived.
- PES, islands/MAP-Elites, and adaptive sampling are source-supported. Code diversity helper uses length/line/character-set heuristics, not an established semantic diversity guarantee. Paper's efficiency evidence is benchmark/model/target-specific, and iterations, generations, and evaluations differ. README achievements have a different scope/version from the paper.

## S24 — EvoHarness-RL: learned coordination with a BPE workspace

- [Paper PDF](../../references/papers/evoharness-rl-2608.05446v2.pdf), https://arxiv.org/abs/2608.05446v2 — Xuying Ning et al. Selected full text inspected: §2, Tables 1–3, Appendix K/Table 10.
- Repository https://github.com/EvoHarnessRL/EvoHarness-RL; commit `1c1e63a22351ee7d4cf06d339e7115ac70a6f33a`; [README](../../references/papers/evoharness-rl-README-1c1e63a22351.txt) lines 19–30, 96–108, 199–215. Code inspected: `evoharness/workspace.py` lines 22–32, 80–126; `evoharness/evolver.py` lines 1–65; `configs/train/common.yaml` lines 13–38, 40–64, 75–85; reward snapshot archived.
- Four actions (`track`, `commit`, `recall`, `note`), episode-local belief/progress, persistent experience, SFT then full-parameter GRPO. Appendix K explicitly distinguishes frozen acquired-bank evaluation for RL from online bank evolution for frontier inference. Reported RL hardware: 8×H200 for ALFWorld/WebShop, 16×H200 for WebArena. Inference scaffold feasibility and training reproduction are separate questions.

## S25 — Gödel Agent: runtime executable self-modification

- [Paper PDF](../../references/papers/godel-agent-2410.04444v4.pdf), https://arxiv.org/abs/2410.04444v4 — Xunjian Yin et al. Selected full text inspected: §§3–4, §5.2 evaluation protocol.
- Repository https://github.com/Arvid-pku/Godel_Agent; commit `bbb508796be31c7140cdfc7106efd830a1324242`; [README](../../references/papers/godel-agent-README-bbb508796be3.txt) lines 19–22, 44–75. Code inspected: `src/agent_module.py` lines 109–148 (dynamic compilation), 299–306 (task evaluation), and action description at lines 498–499. Goal prompt archived.
- Solver and improvement logic can be altered; paper uses validation self-improvement cycles followed by test assessment. Gödel-machine inspiration is not a proof of beneficial updates. The action description mentions test feedback and requires further trace auditing; this alone does not establish evaluation leakage.

## S26 — Prime Agent: typed persistent refinement

- [Paper PDF](../../references/papers/prime-agent-2608.23552v1.pdf), https://arxiv.org/abs/2608.23552v1 — Seth Karten et al. Selected full text inspected: §§2–3, especially §3.5's persistent-refinement/specification-exploit trace.
- Repository https://github.com/PrimeIntellect-ai/prime-agent; commit `546aacfa3ed50e89bea6bd535909b74f2eb2d189`; [README](../../references/papers/prime-agent-README-546aacfa3ed5.txt) lines 36–39, 57–67, 105–113. Code inspected: `prime-agent-runtime/src/rlm/harness.py` lines 1–8, 34–40, 147–150, 205–239 and validation/state helpers; `skills/refine/src/refine/__init__.py` is a host-call scheduling wrapper. The wrapper alone is not inspection of the complete TypeScript refiner. [Official blog snapshot](../../references/papers/prime-agent-blog-2026-11-29.html) inspected.
- Immutable base prompt, mutable supplemental entries, session-local defaults/global option, provenance and rollback are documented. Combined runtime benchmark results do not isolate continual-refinement benefit. The paper reports an exploit being preserved as a skill; it is direct motivation to test admission/outcome integrity, not a general claim that persistent refinement is harmful.

## S27 — Millennium Harness / Millennium RSI

- Repository https://github.com/sahibzada-allahyar/Formal-Verification-RSI; commit `967795ee8142a98c20f16ff8ae6fbdf638d9c9ac`; [README](../../references/papers/millennium-harness-README-967795ee8142.txt) lines 49–69, 88–146, 179–192. No separate research paper identified in the inspected root documentation.
- Code inspected: `millennium_rsi/harness.py` lines 1–5, 43–68, 79–152; `millennium_rsi/verify.py` lines 19–70; `millennium_rsi/improve.py` snapshot archived. [Results snapshot](../../references/papers/millennium-harness-source-docs__RESULTS.md-967795ee8142.txt) §§2–6, Strongest existing checkers; smoke archive inspected.
- Frozen-specification/escape checks and verified lemma admission support a narrow evaluator-integrity design. The README's RSI evidence is an eight-validation-task smoke run; broader sustained RSI efficacy is not established. Results include null/non-significant gate effects and repair/ceiling limitations. Checker implementation correctness and universal “cannot cheat” claims were not proved in this pass. Implementation targets Lean/Dafny, not Java.

## S28 — AlphaResearch: proposal review before execution

- [Paper PDF](../../references/papers/alpharesearch-2511.08522v2.pdf), https://arxiv.org/abs/2511.08522v2 — Zhaojian Yu et al. Selected full text inspected: §3/Algorithm 1, peer-review-model construction.
- Repository https://github.com/answers111/alpha-research; commit `e6d64542ff2b87f75108b229d1a68da024a56f5a`; [README](../../references/papers/alpharesearch-README-e6d64542ff2b.txt) lines 28–34, 45–50, 77–109. Code inspected: `evolve_agent/reward_model.py` lines 20–54, 59–77, 109–155; evaluator cascade snapshot inspected.
- Proposal filter trained from peer-review records plus actual program evaluation. Local vLLM review requests 95% GPU utilization in inspected constructor. Review-score prediction is not objective novelty/correctness; usefulness and false-rejection cost on software tasks remain open.

## S29 — Continual Harness: directly linked Prime mechanism

- [Paper PDF](../../references/papers/continual-harness-2605.09998v1.pdf), https://arxiv.org/abs/2605.09998v1 — Seth Karten et al., *Continual Harness: Online Adaptation for Self-Improving Foundation Agents*. Added because S26 directly builds on it. Selected full text inspected: abstract, §§3.1–3.3, §4 setup/co-learning descriptions.
- Reset-free prompt/subagent/skill/memory edits within an episode, with separate teacher/process-reward/weight-update co-learning. Embodied Pokémon evaluation does not establish Java transfer. Original prompt rewriting differs from Prime's immutable-base supplemental-state implementation.

## S30 — GEPA: reflective prompt-evolution comparator

- [Paper PDF](../../references/papers/gepa-2507.19457v2.pdf), https://arxiv.org/abs/2507.19457v2 — Lakshya A. Agrawal et al., *GEPA: Reflective Prompt Evolution Can Outperform Reinforcement Learning*. Added as a direct mechanism/comparator for S22 and harness improvement. Abstract and selected full text inspected: §§2–3 evaluation/feedback setup and Pareto-based reflection. No GEPA repository clone or implementation inspection performed.
- Source supports feedback-rich prompt optimization for compound LM systems, and bounded task-specific comparisons to GRPO. Reflection-model priors/cost and development metadata are part of a fair project comparison; headline rollout ratios do not establish universal superiority.

## S31 — H-JEPA: hierarchical world models for visual planning

- [Project site](https://h-jepa.com/), [paper](https://arxiv.org/abs/2610.06805), [repository](https://github.com/kevinghst/H-JEPA).
- Wancong Zhang et al., *H-JEPA: End-to-End Learning of Hierarchical World Models for Visual Planning*. Abstract and official project site inspected on 2026-11-30; paper version v2.
- Locators: paper abstract; project-site “Hierarchical predictive learning” and “Hierarchical planning” sections. Learns action-conditioned JEPA hierarchies with level-specific latent spaces and prediction timescales; planning proceeds top-down through latent subgoals.
- Relevance: H4 and H8, as a candidate mechanism for hierarchical prediction and planning. Reported evaluations concern visual navigation, manipulation, and offline robot trajectories; applicability to software-engineering tasks remains a research question.

## Deferred evidence and retrieval boundaries

The initial pass deferred LEVI, LoongFlow, EvoHarness-RL, ShinkaEvolve, OpenEvolve, and other evolutionary/harness references. The focused second pass now covers these as S19–S30; see [review](evolutionary-harness-review.md). Metis, LIFE, OptiLLM, Strands, and other broader concept sources remain outside the inspected evidence set. HLE, AIME/Math-500, and physical simulators are potential auxiliary diagnostics, not selected primary project domains. Published benchmark feasibility and regional AWS prices require later checks.

## Local reference copies

Per the user's storage instruction, downloaded papers and similar references live in [references/papers](../../references/papers/README.md). Its index records original URLs, access dates, PDF/text pairs, HTML snapshots, and SHA-256 hashes. The first PDFs were moved from temporary storage; additional inspected papers were downloaded directly into this directory. Downloading full text does not change the inspection-depth labels above.

| Source IDs | Local reference |
| --- | --- |
| S02 | [Harness2 PDF](../../references/papers/harness2-2610.14224v1.pdf) |
| S03 | [harness-cg PDF](../../references/papers/harness-cg-2611.28298v1.pdf) |
| S04 | [MeMo PDF](../../references/papers/memo-2605.15156v2.pdf) |
| S05 | [MEM1 PDF](../../references/papers/mem1-2506.15841v2.pdf) |
| S06 | [MemRL PDF](../../references/papers/memrl-2601.03192v2.pdf) |
| S07 | [Mem-alpha PDF](../../references/papers/mem-alpha-2509.25911v1.pdf) |
| S08 | [Qwen-AgentWorld PDF](../../references/papers/qwen-agentworld-2606.24597v1.pdf) |
| S09 | [CWM PDF](../../references/papers/cwm-2510.02387v1.pdf) |
| S10 | [Counterfactual world models PDF](../../references/papers/counterfactual-world-models-2611.24778v1.pdf) |
| S11 | [OpTTA PDF](../../references/papers/optta-2610.35636v1.pdf) |
| S12 | [AlphaEvolve PDF](../../references/papers/alphaevolve-2506.13131v1.pdf) |
| S13 | [Alberta Plan PDF](../../references/papers/alberta-plan.pdf) |
| S14 | [NetworkIDBD HTML](../../references/papers/networkidbd-oaklab-2026-11-29.html) |
| S15 | [Plugin overview HTML](../../references/papers/opencode-v2-plugins-2026-11-29.html), [server plugins HTML](../../references/papers/opencode-v2-server-plugins-2026-11-29.html) |
| S16 | [IBM abstract HTML](../../references/papers/ibm-autonomic-architecture-2026-11-29.html) |
| S17 | [BigCodeBench HTML](../../references/papers/bigcodebench-2026-11-29.html) |
| S18 | [Secondary autonomic survey PDF](../../references/papers/autonomic-computing-survey.pdf) |

Fulltext parsing may lose equation layout; equations above were checked against adjacent prose. The three Markdown deliverables are the research synthesis, with original references preserved in the shared reference directory.
