# Source register

Initial access 2026-11-29, with H-JEPA added on 2026-11-30, the supplementary literature review on 2026-12-01, the directly archived DR Tulu 2/DR-Anything source S66 added the same day, Meta-Harness (S67) cataloged on 2026-12-07, S68–S73 cataloged on 2026-12-29, and Freehand (S74) integrated on 2026-12-30. This is a bounded evidence map, not a reproduction study. Paper results below are author-reported; source inspection establishes what a source says, not that this project reproduced it. Local code citations refer to the pinned commits below. Web documentation is an access-date snapshot unless a revision is explicitly pinned.

Evidence levels: **code inspected**, **selected full text inspected**, **abstract and targeted primary-source passages inspected**, **abstract inspected**, **official documentation inspected**, and **secondary/unverified**. Targeted passages can be primary-source excerpts returned by search and do not imply direct inspection of the complete paper. Mathematical deductions in the claim audit are distinct from literature evidence.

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
- Repository https://github.com/EvoHarnessRL/EvoHarness-RL; [local submodule](../../references/projects/EvoHarness-RL/) added 2026-12-03 at the previously inspected commit `1c1e63a22351ee7d4cf06d339e7115ac70a6f33a`, verified with `git submodule status` and `git -C references/projects/EvoHarness-RL rev-parse HEAD`. The local [README](../../references/projects/EvoHarness-RL/README.md) matches the [archived README](../../references/papers/evoharness-rl-README-1c1e63a22351.txt), lines 19–30, 96–108, 199–215. Code inspected: [workspace](../../references/projects/EvoHarness-RL/evoharness/workspace.py) lines 22–32, 80–126; [evolver](../../references/projects/EvoHarness-RL/evoharness/evolver.py) lines 1–65; [training configuration](../../references/projects/EvoHarness-RL/configs/train/common.yaml) lines 13–38, 40–64, 75–85; reward snapshot archived. These three local source files also byte-match their archived snapshots; adding the checkout does not expand the original inspection scope.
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

## Supplementary review — 2026-12-01

S32–S65 register the sources discussed in the [literature survey and experimental review](../../docs/lit-survey-and-experimental-review.md). All were accessed during that review on 2026-12-01; adding records here is a documentation handoff, not a new inspection or reproduction. Versions are recorded only where established by the original inspection. **Archival status for every entry S32–S65:** no versioned primary-source snapshot or byte hash is registered in `references/papers/`; these are web-inspection records with a durable project synthesis. No archive filenames or checksums are inferred. Archive exact source bytes before relying on them for version-sensitive reproduction or implementation.

The Asta focused result was recovered in memory for REM (corpus 293809761), memory overreliance (292663585), and memory continual learning (287915020). It contains abstracts and a narrative, but no supporting snippets or per-criterion judgments. The broad search had an incorrect pre-2026 cutoff and overly conjunctive criteria; its result export failed. The [search record](../../docs/lit-survey-and-experimental-review.md#6-asta-search-record-and-retrieval-limitations) records both threads and limitations. Neither ranking completeness nor independent confirmation follows from those searches. Primary-paper identity and inspected passages take precedence over indexed metadata and generated summaries.

## S32 — REM: coding experience representation and lifecycle

- Primary paper: https://arxiv.org/abs/2610.27377v1 and https://arxiv.org/html/2610.27377v1 — Chen et al., *REM: What to Store, When to Recall, What to Forget in Experience Memory for Coding Agents* (2026). **Selected full text inspected.**
- Locators: §§3.2–3.3 write/read/recall paths; §4 setup; §§5.1, 5.4–5.5 and Tables 1–3; §6 limitations.
- Reports 27.6% versus 24.9% resolution, paired McNemar `p = 0.22`, 17% lower cost-weighted tokens, and 26.9% for document-only. Main conditions use 99 tasks and three replicates; most model-sweep conditions have one replicate. Memory harms stronger recipients in that bounded sweep. Fixed-pool reuse does not establish sustained closed-loop accumulation; all labeled related trajectories are same-repository.
- Implication: H2/H3/H5, A1/A2; compare structured documents before lifecycle control, separate cost/quality and recipient effects, and use development-only oracle retrieval to distinguish selection from harmful reuse.

## S33 — External-memory continual learning and negative transfer

- Primary paper: https://arxiv.org/abs/2604.27003v1 and https://arxiv.org/html/2604.27003v1 — Hu, Long and Wang, *When Continual Learning Moves to Memory: A Study of Experience Reuse in LLM Agents* (2026). **Selected full text inspected.**
- Locators: §§2.2–2.4 representation/organization, transfer measures and protocol; §§3–4 and Tables 3–6; limitations.
- Raw trajectories can win within-family but transfer worse; hard cases suffer disproportionate negative transfer; retrieval competition/dilution can impair older tasks without deleting memories. Two environments, one task pair each, one retrieval setup and two runs per condition limit generalization.
- Implication: H1–H3, A1/A2; measure order-dependent transfer, earlier-task retention, procedural mismatch and retrieval diversity. No Java effect is established.

## S34 — Experience-following and error propagation

- Primary paper: https://arxiv.org/abs/2505.16067v2 — Xiong et al., *How Memory Management Impacts LLM Agents: An Empirical Study of Experience-Following Behavior* (2025). **Abstract and targeted primary-source passages inspected.**
- Locators: abstract and §3.4, “Error Propagation in Agent Memory,” as returned in primary-source search passages.
- Memory addition/deletion affects experience-following, propagation of erroneous traces, and misleading reuse of apparently successful executions. Success on the original task does not establish procedural applicability to a new one.
- Implication: H2/H3, A2; record provenance and assess memory quality by later independent outcomes. This was not a full-text or repository audit.

## S35 — Inference-time memory overreliance

- Primary paper: https://arxiv.org/abs/2610.07311v1 — Tang et al., *Understanding and Mitigating Inference-Time Overreliance Using Agentic Memory* (2026). **Abstract inspected.**
- Locator: abstract's controlled partial-overlap finding and MEMTRIM description. Benign, correctly stored/retrieved memory may still mislead when only part of its evidence transfers.
- Implication: H2/H3, A2; test relevant-looking but procedurally mismatched experience and applicability-aware withholding. Detailed mitigation efficacy and software-domain applicability require deeper inspection.

## S36 — Loss of plasticity in continual learning

- Primary publication: https://www.nature.com/articles/s41586-024-07711-7 — Dohare et al., *Loss of plasticity in deep continual learning*, Nature 632, 768–774 (2024). Published article, **selected full text inspected**.
- Locators: “Plasticity loss in supervised learning,” “Plasticity loss in reinforcement learning,” “Maintaining plasticity,” Figures 1–4, and Methods' continual-backpropagation algorithm.
- Distinguishes forgetting earlier examples from loss of the ability to learn new ones. Selective low-utility-unit reinitialization and regularization/shrink-and-perturb comparisons mitigate loss in tested vision/control settings. This does not establish the remedy for language-model memory.
- Implication: H1–H3; add fresh-learning probes after substantial adaptation alongside retention, with meaningful fresh/reset comparisons and complete costs.

## S37 — Primacy bias and resets

- Primary publication: https://proceedings.mlr.press/v162/nikishin22a.html; paper https://arxiv.org/abs/2205.07802v1 — Nikishin et al., *The Primacy Bias in Deep Reinforcement Learning*, ICML 2022. **Abstract and targeted primary-source passages inspected.**
- Locators: abstract, §3 primacy-bias demonstration and reset recipe, and experimental passages concerning preserving replay while resetting networks/components.
- Early-data overfitting can prevent use of informative later experience; resets improve results in tested Atari/control configurations, with task-dependent benefit.
- Implication: H1/H3; track early-experience lock-in and update intensity. No generic reset schedule or agent-language-model gain is established.

## S38 — ExpeL: single-attempt future-task experience reuse

- Primary paper: https://arxiv.org/abs/2308.10144v3 — Zhao et al., *ExpeL: LLM Agents Are Experiential Learners*, AAAI 2024; inspected revision dated 2024-12-20. **Abstract and targeted primary-source passages inspected.**
- Locators: §§4–4.1 experience collection and inference; §4.5; §§5.3–5.6 transfer, retries and ablations.
- Combines successful-trajectory retrieval with distilled insights; collection includes retries, while the principal evaluation attempts unseen tasks once. Within-task reflection and cross-task reuse are distinct interventions.
- Implication: H1–H3/H7; a non-parametric procedural-memory comparator with acquisition, synthesis and context costs charged. No Java reproduction was inspected.

## S39 — ACE: incremental context adaptation

- Primary paper: https://arxiv.org/abs/2510.04618 and https://arxiv.org/html/2510.04618 — Zhang et al., *Agentic Context Engineering: Evolving Contexts for Self-Improving Language Models* (2025/2026). Exact revision was not pinned in the review. **Abstract and targeted primary-source passages inspected.**
- Locators: §3 generator/reflector/curator, §§3.1–3.2 incremental updates/grow-and-refine, offline/online protocol descriptions, and “Limitations and Challenges.”
- Itemized delta updates address monolithic-rewrite information loss. Usefulness depends on reflector quality, feedback and task need for domain detail; richer context is not universally useful.
- Implication: H2/H3/H7; compare structured procedural lessons, fixed versus evolving state, and predict-then-update timing. This is not a full version-pinned audit of all headline results.

## S40 — Reflexion: within-task verbal feedback

- Primary paper: https://arxiv.org/abs/2303.11366v4 — Shinn et al., *Reflexion: Language Agents with Verbal Reinforcement Learning*, NeurIPS 2023. **Abstract and targeted primary-source passages inspected.**
- Locators: actor/evaluator/self-reflection method description and trial-based task evaluation; S38's comparison explicitly distinguishes repeated task attempts from future-task reuse.
- Implication: H1/H3/H7; comparator for feedback-conditioned retries, not evidence that repeated-task solve-once improvement demonstrates durable cross-task learning. Audit available stopping/feedback signals; see S48.

## S41 — Darwin Gödel Machine: archive stepping stones

- Primary paper: https://arxiv.org/abs/2505.22954; primary project exposition https://sakana.ai/dgm/ — Zhang et al., *Darwin Gödel Machine: Open-Ended Evolution of Self-Improving Agents* (2025, revised 2026). Exact paper revision not pinned. **Abstract and targeted primary-source passages inspected.**
- Locators: population-based open-ended exploration; §§4.1–4.4 setup, staged evaluation and results; cross-model/cross-benchmark transfer passages.
- Evolving coding-agent archive permits lower-scoring ancestors to precede useful descendants. Archive maintenance/parent selection remain fixed in the described system. Development search scores and held-out transfer evidence have different roles.
- Implication: H6–H8; separate research-archive retention from active-incumbent promotion and compare archive versus incumbent-only search under complete budgets. No implementation inspection or Java reproduction performed.

## S42 — ADAS: code-defined agent design search

- Primary paper: https://arxiv.org/abs/2408.08435v2 — Hu, Lu and Clune, *Automated Design of Agentic Systems*, ICLR 2025. **Abstract and targeted primary-source passages inspected.**
- Locators: Meta Agent Search description, §4 experiments, §4.3 and Appendix A transfer.
- Searches code-defined agents using an archive and tests selected artifacts across domains/models. Expressive search space does not establish universal discoverability; transferred artifacts do not demonstrate that the outer improvement algorithm learns.
- Implication: H7/H8; code-edit scope and held-out artifact transfer are explicit experimental choices.

## S43 — Repeated-sampling inference scaling

- Primary paper: https://arxiv.org/abs/2407.21787v3 — Brown et al., *Large Language Monkeys: Scaling Inference Compute with Repeated Sampling* (2024). **Abstract and targeted primary-source passages inspected.**
- Locators: abstract, coverage/scaling discussion, and verifier/selection limitations.
- More samples raise solution coverage without persistent learning. Identifying a correct candidate remains a separate problem; oracle coverage is not deployable-selector accuracy.
- Implication: H1/H6/H7; equal-budget repeated-sampling/search controls plus later-task evaluation with adaptation paused. Hidden final tests must not select current candidates.

## S44 — MBPO: short model-generated rollouts

- Primary paper: https://arxiv.org/abs/1906.08253v3 — Janner et al., *When to Trust Your Model: Model-Based Policy Optimization*, NeurIPS 2019; inspected revision 2021. **Abstract and targeted primary-source passages inspected.**
- Locators: §§4.1–4.3 bounds, branched rollouts and empirical generalization approximation; rollout-horizon analysis; discussion.
- Short rollouts branched from real experience limit compounding error and can preserve benefits; theoretical bounds alone can be too pessimistic to justify model use. Guarantees rely on their error/distribution assumptions.
- Implication: H4, A3/A7; compare short versus long rollouts and direct/reference execution, measuring real decision value and exploitation of prediction errors.

## S45 — Value-equivalent models

- Primary paper: https://arxiv.org/abs/2011.03506v1 — Grimm et al., *The Value Equivalence Principle for Model-Based Reinforcement Learning*, NeurIPS 2020. **Abstract and targeted primary-source passages inspected.**
- Locators: §3 value-equivalence definition, MLE counterexample and value-equivalence loss.
- Models yielding the same Bellman updates for declared policy/function sets can be equivalent for planning without matching all transitions. Equivalence is relative to those sets and does not guarantee transfer to arbitrary new planning queries.
- Implication: H4/H8; compact decision-relevant prediction targets are alternatives to full-state reconstruction, with independent checks of downstream value.

## S46 — RouteLLM: supervised contextual routing

- Primary paper: https://arxiv.org/abs/2406.18665 — Ong et al., *RouteLLM: Learning to Route LLMs with Preference Data* (2024/ICLR 2025). Exact revision not pinned. **Abstract and targeted primary-source passages inspected.**
- Locators: §3.1 binary strong/weak routing formulation, §4.1 preference/augmentation data, result tables and limitations.
- Preference-trained routers trade off quality and strong-model usage. Domain shift, label-generation costs and router variability matter; the primary formulation is not a universal multi-model sequential controller.
- Implication: H5; supervised contextual routing is a meaningful comparator for heuristic, bandit and RL routing, using software-outcome labels where available.

## S47 — Independent voting versus interactive debate

- Primary paper: https://arxiv.org/abs/2508.17536; published proceedings https://proceedings.neurips.cc/paper_files/paper/2025/hash/934252acd87f254d5d4672fbde283bd2-Abstract-Conference.html — Choi, Zhu and Li, *Debate or Vote: Which Yields Better Decisions in Multi-Agent Large Language Models?*, NeurIPS 2025. Exact arXiv revision not pinned. **Abstract and targeted primary-source passages inspected.**
- Locators: §3 debate/vote experiment and Table 1; belief-update theorem and its assumptions; heterogeneous-setting discussion.
- Independent majority voting explains much of the gain in tested NLP settings. The martingale result is conditional on the specified update model, not an impossibility theorem for useful debate.
- Implication: H5; compare independent review/candidate production with interaction at matched budgets, measure correlated errors, and use a code-appropriate independent outcome selector.

## S48 — Intrinsic self-correction limits

- Primary paper: https://arxiv.org/abs/2310.01798v2 — Huang et al., *Large Language Models Cannot Self-Correct Reasoning Yet*, ICLR 2024. **Abstract and targeted primary-source passages inspected.**
- Locators: §§3–5 oracle stopping, matched-response comparison and prompt quality; Table 1; limitations.
- Intrinsic self-correction without external feedback can degrade tested reasoning performance. Feedback access and equal generation budgets can change apparent gains. This does not establish a universal limitation of newer models or execution-grounded correction.
- Implication: H6/H7; separate reflection, executable feedback and repeated sampling, with explicit stopping signals.

## S49 — Ladder: adaptive evaluator exposure

- Primary publication: https://proceedings.mlr.press/v37/blum15.html; paper https://arxiv.org/abs/1502.04585 — Blum and Hardt, *The Ladder: A Reliable Leaderboard for Machine Learning Competitions*, ICML 2015. Published abstract and **targeted primary-source passages inspected**; exact arXiv revision not pinned.
- Locators: abstract; §§1, 3 and 4 leaderboard adaptation, Ladder and parameter-free variant. Repeated score access can overfit hidden labels; the paper explicitly distinguishes proved mechanisms from heuristic significance-test use under adaptivity.
- Implication: H6/H7; count evaluator exposure, treat selection suites as development data, and retain separate final assessment. Ordinary repeated tests are not a proved reusable-holdout mechanism.

## S50 — Adaptive data analysis and holdout reuse

- Primary paper: https://arxiv.org/abs/1506.02629 — Dwork et al., *Generalization in Adaptive Data Analysis and Holdout Reuse* (2015). Exact revision not pinned. **Abstract inspected.**
- Locator: abstract's adaptive-reuse setting, validation mechanism and assumptions of its generalization approach.
- Provides a formal basis for treating analyst feedback/adaptivity as part of evaluation, with specialized reuse mechanisms rather than unlimited ordinary test reuse.
- Implication: H6/H7; separate final assessment and exposure accounting. No specific privacy-based mechanism is selected for this project by the review.

## S51 — Reward-model overoptimization

- Primary publication: https://proceedings.mlr.press/v202/gao23h.html; paper https://arxiv.org/abs/2210.10760v1 — Gao, Schulman and Hilton, *Scaling Laws for Reward Model Overoptimization*, ICML 2023. **Abstract and targeted primary-source passages inspected.**
- Locators: abstract, introduction, best-of-N versus RL setup and limitations concerning the synthetic gold/proxy reward-model setting.
- Greater optimization against a learned proxy can reduce designated gold performance; that gold model is not independent human truth and the fitted laws are setting-specific.
- Implication: H3/H6/H7; track independent outcome versus optimization intensity and proxy quality on novel descendants, not maximum proxy score alone.

## S52 — Metis: native dynamic memory state

- Primary paper: https://arxiv.org/abs/2607.26760v2 and https://arxiv.org/html/2607.26760v2 — Zhang et al., *Metis: Memory Foundation Model* (2026). **Selected full text inspected.**
- Locators: abstract and introduction; §§2.1–2.4 native state/procedure and TTT comparison; §§3.2–3.3 local/hyper memory and update/readout.
- Learned model weights are frozen at inference; persistent memory states update through forward computation. Fixed-size compression can lose information and blend semantics. Runtime state mutation is distinct from gradient-training the learned weights.
- Implication: H2/A1; add a separate native-state update location with reset/persistence and capacity/correction controls. Model integration, local feasibility and Java utility remain untested.

## S53 — LIFE: architectural inspiration in HPC operations

- Primary paper: https://arxiv.org/abs/2604.12874v1 — Lee and Hosangadi, *LIFE -- an energy efficient advanced continual learning agentic AI framework for frontier systems* (2026). **Abstract inspected.**
- Locator: abstract's orchestrator, Agentic Context Engineering, memory, information lattice learning and closed-loop HPC example.
- Implication: H5/H8/H9 architectural inspiration; does not isolate a software-engineering learner effect or establish the proposed local multi-model deployment.

## S54 — EB-JEPA: bounded compact world-model demonstrations

- Primary paper: https://arxiv.org/abs/2602.03604v3 — Terver et al., *A Lightweight Library for Energy-Based Joint-Embedding Predictive Architectures* (2026). **Abstract inspected.**
- Locator: abstract's single-GPU examples, CIFAR-10/Moving MNIST/Two Rooms tasks and representation-collapse ablations.
- Implication: H4/H8; motivates compact-model feasibility tests, not established software-transition accuracy, training cost or planning value in this project's domain.

## S55 — Program-as-Weights: compiled learned artifacts

- Primary paper: https://arxiv.org/abs/2607.02512v2 — Zhang et al., *Program-as-Weights: A Programming Paradigm for Fuzzy Functions* (2026). **Abstract inspected.**
- Locator: abstract's specification-to-adapter compiler, lightweight interpreter and reusable local artifact formulation.
- Implication: H2/H4/H8 inspiration for reusable compact learned functions; not a demonstration of online software-transition learning from agent experience. Do not equate compiled adapters with a validated execution world model.

## S56 — Test-time training layers

- Primary paper: https://arxiv.org/abs/2407.04620v4 — Sun et al., *Learning to (Learn at Test Time): RNNs with Expressive Hidden States* (2024/ICML 2025). **Abstract and targeted primary-source passages inspected.**
- Locators: hidden-state-as-model formulation, inner/outer-loop table and discussion of TTT-MLP memory I/O/wall-clock cost.
- Implication: H2; within-sequence adaptation is distinct from persistent cross-task memory and requires architectural integration. FLOP efficiency alone does not establish deployment efficiency.

## S57 — Titans: neural memory at test time

- Primary paper: https://arxiv.org/abs/2501.00663v1 — Behrouz, Zhong and Mirrokni, *Titans: Learning to Memorize at Test Time*; also NeurIPS 2025 proceedings. **Abstract and targeted primary-source passages inspected.**
- Locators: neural-memory and architecture descriptions in the arXiv version; published-paper conclusion/limitations passages. Section numbering differs between versions; capacity guarantees are not inferred from long-context evaluations.
- Implication: H2; candidate neural-memory mechanisms, not a proved drop-in auxiliary service for a frozen provider model or arbitrary-horizon memory.

## S58 — Replay capacity versus replay ratio

- Primary publication: https://proceedings.mlr.press/v119/fedus20a.html — Fedus et al., *Revisiting Fundamentals of Experience Replay*, ICML 2020. **Published abstract inspected.**
- Locator: abstract's separate capacity and update-to-experience-ratio interventions and algorithm-dependent outcomes.
- Implication: H1/H3; distinguish stored experience volume, sample reuse and learning updates per collected experience. More replay compute is not presumed universally helpful.

## S59 — Value of computation

- Primary publication: https://doi.org/10.1016/0004-3702(91)90015-C — Russell and Wefald, *Principles of Metareasoning*, Artificial Intelligence 49 (1991). **Abstract and targeted primary-source passages inspected.**
- Locators: rational metareasoning principles and §§4–5 value of computation, time cost and approximate control.
- Implication: H5/H6/H9/A4; estimate computation's contribution to eventual action quality, charge estimation overhead, and compare with simple schedules. Exact metareasoning is not assumed free or tractable.

## S60 — Options and temporal abstraction

- Primary publication: https://doi.org/10.1016/S0004-3702(99)00052-1 — Sutton, Precup and Singh, *Between MDPs and semi-MDPs: A Framework for Temporal Abstraction in Reinforcement Learning* (1999). **Abstract and targeted primary-source passages inspected.**
- Locators: options/temporal-abstraction formulation and planning/learning scope in the primary publication's abstract and indexed passages.
- Implication: H8/H9/A6; define reusable procedures' initiation, internal policy and termination, then test transfer. A stored recipe alone is not evidence of learned options.

## S61 — Horde and predictive knowledge

- Primary publication: https://www.ifaamas.org/Proceedings/aamas2011/papers/A6_R70.pdf — Sutton et al., *Horde: A Scalable Real-time Architecture for Learning Knowledge from Unsupervised Sensorimotor Interaction*, AAMAS 2011. **Abstract and targeted primary-source passages inspected.**
- Locators: abstract; §3 general value functions; §6 conclusion and robot/off-policy scope.
- Implication: H8/H9; small explicit predictive questions can operationalize learned knowledge. Fixed architecture's per-step resource claims do not establish bounded cost for an indefinitely growing harness.

## S62 — Shielding learned control

- Primary publication: https://ojs.aaai.org/index.php/AAAI/article/view/11797; paper https://arxiv.org/abs/1708.08611v2 — Alshiekh et al., *Safe Reinforcement Learning via Shielding*, AAAI 2018. **Abstract and targeted primary-source passages inspected.**
- Locators: shield formulation, §5 preemptive/post-posed arrangements, §§8–9 experiments and conclusion.
- Implication: H9/A6; compare a small checkable control boundary around learned choices, measuring interventions and recovery. Claims depend on the environment abstraction, monitored interface and specified properties; no arbitrary recursive-edit guarantee follows.

## S63 — SWE Context Bench: related-task evaluation

- Primary paper: https://arxiv.org/abs/2602.08316v3 — Zhu et al., *SWE Context Bench: A Benchmark for Context Learning in Coding* (2026). **Abstract and targeted primary-source passages inspected.**
- Locators: task construction and Table 1; experience-pool/evaluation description; context comparison and conclusion.
- Describes 1,100 experience tasks and 376 related tasks across 51 repositories. Selected summary reuse helps in the reported configuration; S32 does not reproduce the same oracle-summary benefit under a different agent.
- Implication: H1/H2 protocol reference, not an adopted pilot or a guarantee of efficacy. Revalidate availability, language/task fit, denominator/scoring policy, source overlap and evaluator independence before use.

## S64 — Self-consuming generative-model feedback loops

- Primary paper: https://arxiv.org/abs/2307.01850v1 — Alemohammad et al., *Self-Consuming Generative Models Go MAD*, ICLR 2024. **Abstract and targeted primary-source passages inspected; secondary research lead in this project.**
- Locators: abstract; §2 loop regimes; §5 fresh-data loop. Main empirical evidence concerns generative image models with specified data mixtures and sampling regimes.
- Implication: H1/H4 follow-up; track generated-data provenance and diversity. Does not prove collapse of verified interactive experience learning; interpret alongside S65.

## S65 — Accumulation versus replacement of synthetic data

- Primary paper: https://arxiv.org/abs/2404.01413v2 — Gerstgrasser et al., *Is Model Collapse Inevitable? Breaking the Curse of Recursion by Accumulating Real and Synthetic Data* (2024). **Abstract and targeted primary-source passages inspected; secondary research lead in this project.**
- Locators: abstract; accumulation/replacement experiments; §3 linear-model bounded-error argument and discussion.
- Accumulating original and generated data avoids collapse in the tested regimes; the formal bound applies to the specified linear setting. This does not guarantee useful learning with bounded replay or free storage/training growth.
- Implication: H1/H4 follow-up; compare replacement, accumulation and bounded replay if synthetic training experience becomes material, with complete costs. Interpret jointly with S64.

## S66 — DR Tulu 2 / DR-Anything: compact specialist and locally served training environments

- Chen et al., *DR Tulu 2: Scaling Simulated Environments for Deep Research Agents* (2026):
  https://allenai.org/papers/dr-tulu2; [announcement](https://allenai.org/blog/dr-tulu2), dated
  2026-12-01. **Selected full text and official documentation/configurations inspected**; no reproduction.
- [Primary-source archive and reading note](../../references/papers/dr-tulu2-2026-12-01/README.md):
  report PDF/text, announcement, pinned card, recipe snapshots and 12-record URL/revision/hash manifest.
  PDF SHA-256 `533a6ea2bb14c1d3008147b1543efa27bedee5663edc339968ccfa8c0d1d416f` identifies the
  unversioned report endpoint. Repository [dr-tulu2](../../references/projects/dr-tulu2/) is pinned to
  `b2ab734c3dc6c3a3925002249b392cd0c769aedc`; card revision is
  `bde87918a2252548660c1ed7cdb46bc87fc341d9`. Code inspection is limited to README/training guides
  and release/testing TOML recipes, not the training implementation.
- **Locators:** report §§3.1–3.3 (question/verifier/corpus construction and BM25), §4.2 (direct RL,
  Qwen3.8-27B judge, tools and sequential domains), §4.3/§6.1 (throughput/search costs and matched-
  question sim/live comparison), §6.2/Table 2 (retriever/corpus ablations), §6.3/Figures 6–7
  (cross-domain/tool-use results), Appendix F (larger construction models). The archive note supplies
  exact extracted-text lines; the PDF remains authoritative for figures/layout.
- **Mechanism:** a Qwen3.5-4B research policy is parameter-updated by RL using generated tasks and
  reference/rubric rewards, with search/browse over a locally served corpus. Mined distractors make
  the environment less artificially easy. This is executable environment construction, not a learned
  transition/world model, parametric memory or recursive harness-edit mechanism. No SFT distillation
  does not mean no external documents, task-construction models or judge calls.
- **Author-reported evidence:** no sim-to-real deficit observed in the paired search-task conditions;
  BM25 training transfers better to live search than dense-retriever training in Table 2; successive
  domain stages and tool/no-tool comparisons motivate learned research procedures. §6.1's roughly
  260× search-credit reduction (USD 4,548-equivalent live training queries versus USD 17.52-equivalent
  datastore-construction queries at USD 0.50/1,000 searches) is not total training cost. The model card
  reports a 16-rollout/16-training B300 setup; its 24 GB recommendation is for inference. Local
  training, concurrent model residency and project-budget feasibility remain unmeasured.
- **Unresolved source discrepancy:** report §§4.2/5.1/6.3, announcement and card describe Web 400 →
  Science 200 → Finance 100, but the pinned repository README and checkpoint paths describe Web 400 →
  Finance 200 → Science 100. Treat publication and recipe as distinct artifacts pending clarification;
  do not attribute reported scores to a differently ordered reproduction. TOML maximum run steps
  and selected checkpoints are distinct, as are bundled training rows and published question counts.
- **Implication:** H1 motivates retained-skill and external/generated-data accounting; H5 motivates
  a specialist/base/general-model comparison with identical tools and fixed routing first. H4 gains
  a direct/reference environment comparator, not evidence for learned prediction. H8 composition is
  a proposed harness experiment, not established by sequential training of one policy. Learned memory,
  daily-work online adaptation and Java/VEK transfer are not demonstrated by this source.

## S67 — Meta-Harness: outer-loop harness-code optimization

- Yoonho Lee, Roshen Nair, Qizheng Zhang, Kangwook Lee, Omar Khattab and Chelsea Finn,
  *Meta-Harness: End-to-End Optimization of Model Harnesses*. Paper:
  https://arxiv.org/abs/2603.28052v1, submitted 2026-03-30;
  [project site](https://yoonholee.com/meta-harness/). Accessed **2026-12-07**.
  **Abstract, selected full text and official documentation inspected**; no implementation audit or reproduction.
- [Local PDF](../../references/papers/meta-harness-2603.28052v1.pdf) /
  [extracted text](../../references/papers/meta-harness-2603.28052v1.txt).
  PDF SHA-256: `7d9b90f53a9f4801a090f1a4acb843340cde81e4f865f97d53fff2a6a570eb73`.
  The [provenance manifest](../../references/papers/meta-harness-sources.json) also records hashes for
  the versioned abstract page, text extract, project-page HTML and pinned root README. Text extraction
  completed with non-fatal PDF drawing warnings; the PDF remains authoritative for layout.
- Repository: https://github.com/stanford-iris-lab/meta-harness;
  [local submodule](../../references/projects/meta-harness/) pinned to
  `430235011563837090d9c608f8ab4a72dc053de4`, verified against the checkout and parent Git index.
- **Locators:** paper abstract and introduction/Figure 2 (PDF pp. 1–3; extracted-text lines 55–73,
  105–108, 141–166); project-page “Learning from Full Execution History”;
  [root README](../../references/projects/meta-harness/README.md) lines 5–10, 16–22 and 71–73.
  The README labels the release cleaned-up paper code with limited testing. It links the optimized
  TerminalBench-2 harness as a [separate artifact repository](https://github.com/stanford-iris-lab/meta-harness-tbench2-artifact),
  which was not cloned or inspected.
- **Mechanism and scope:** an agentic outer-loop proposer searches external harness code around a
  fixed base model, selectively reading prior candidates' source, scores and execution traces from a
  filesystem. The paper reports online text-classification, retrieval-augmented math and agentic-coding
  experiments; this catalog entry does not audit their evaluation protocols or reproduce their results.
- **Relevance and limits:** H6/H7/H8 comparator for persistent harness-artifact search and retained
  experience access, distinct from task-level retries or policy-parameter RL. Future-task benefit,
  Java/VEK transfer, independent evaluation and complete discovery cost remain project research questions;
  no architecture change or new experiment is approved by this source addition.

## S68 — Hyperagents: metacognitive self-modification

- Jenny Zhang, Bingchen Zhao, Wannan Yang, Jakob Foerster, Jeff Clune, Minqi Jiang, Sam Devlin and
  Tatiana Shavrina, *Hyperagents*. Paper: https://arxiv.org/abs/2603.19461v2, submitted 2026-03-19,
  revised 2026-11-01; [publication page](https://ai.meta.com/research/publications/hyperagents/).
  Accessed **2026-12-29**. **Abstract, introduction and official documentation inspected**; no
  implementation audit or reproduction.
- [Local PDF](../../references/papers/hyperagents-2603.19461v2.pdf) /
  [extracted text](../../references/papers/hyperagents-2603.19461v2.txt).
  PDF SHA-256: `ad3e7ec49f316e0feb00e9994785b618308e47ea5c3ed53b90cd4642d3af2619`.
  The [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json) also records
  hashes for the versioned abstract page, text extract, Meta publication-page HTML and pinned root
  README. Text extraction completed with a non-fatal Poppler font-mismatch warning; the PDF remains
  authoritative for layout.
- Repository: https://github.com/facebookresearch/HyperAgents;
  [local submodule](../../references/projects/HyperAgents/) pinned to
  `59a68f672dfb92c74aeb7e61535d776fb36e172d`, verified against the checkout and parent Git index;
  [archived root README](../../references/papers/hyperagents-README-59a68f672dfb.txt) byte-matches
  the checkout.
- **Locators:** paper abstract and §1 Introduction (PDF pp. 1–3; extracted-text lines 11–44, 49–118);
  [root README](../../references/projects/HyperAgents/README.md) lines 6–15, 59–68 and 73–75.
- **Mechanism and scope:** integrates a task agent and an editable meta agent into a single
  self-referential program (instantiated as DGM-Hyperagents, DGM-H, extending S41) so the
  modification procedure itself can evolve (metacognitive self-modification, e.g., persistent memory
  and performance tracking) across coding, paper review, robotics reward design and math grading.
  §1 explicitly notes that reported results use finite benchmarks, fixed task distributions, frozen
  closed FMs, fixed evaluation protocols and fixed parent selection in main experiments, and do not
  yet establish unbounded or self-accelerating improvement. The repository is licensed CC BY-NC-SA 4.0
  and warns that it executes untrusted model-generated code.
- **Relevance and limits:** H6/H7/H8 comparator directly addressing S41/S42's fixed outer-improver
  limitation, distinct from fixed-improver harness search (S02/S67). Complete compute cost, safety
  isolation, Java/VEK transfer and evaluation protocols were not audited or reproduced here; no
  architecture change or new experiment is approved by this catalog entry.

## S69 — CoEvoBench: recursive model-harness co-evolution benchmark

- Chuan Xiao, Baojie Wang, Haizhao Fan, Hongzhe Du and Xander Xu, *CoEvoBench: Can LLMs Drive
  Recursive Co-Evolution of Agentic Systems?*. Paper: https://arxiv.org/abs/2611.27116v1, submitted
  2026-11-20. Accessed **2026-12-29**. **Abstract, introduction/Figures 1–2 and official documentation
  inspected**; no implementation audit or reproduction.
- [Local PDF](../../references/papers/coevobench-2611.27116v1.pdf) /
  [extracted text](../../references/papers/coevobench-2611.27116v1.txt).
  PDF SHA-256: `7555e5f8f2041a7ea2fa8904643a73ab21f986f5685b12fafefd9451fd8a45b8`.
  The [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json) records hashes
  for the versioned abstract page, text extract and pinned HTTP repository snapshots. Text extraction
  completed with a non-fatal Poppler font-mismatch warning; the PDF remains authoritative.
- Repository: https://github.com/AlibabaResearch/CoEvoBench (MIT license), pinned via HTTP snapshot
  to `d39a924c8985806933c94777d8e969d6e756262c` (not a Git submodule);
  [archived root README](../../references/papers/coevobench-README-d39a924c8985.txt).
- **Locators:** paper abstract and §1 Introduction/Figures 1–2 (PDF pp. 1–3; extracted-text lines
  21–38, 43–175); archived root README lines 6–30, 110–146 and 201–203.
- **Mechanism and scope:** evaluates LLM researchers driving CLI agents (Docker runtime includes
  Claude Code, Codex and OpenCode V2) to jointly co-evolve both a target base model (Qwen3.5-9B-Base
  or MiniCPM5-2B-Base) and its execution harness across five domains (SWE-bench Verified subset,
  TB-Lite, AppWorld easy, τ²-bench Telecom, BFCL-V4) within a 24-hour / 4-GPU / USD 100 teacher
  reference budget using Visible, aggregate-only Selection and operator-only Test splits. Author
  results report strong first improvements on interaction tasks, rare co-evolution gains on
  long-horizon coding and difficulty turning feedback from an improved system into subsequent rounds.
  The archived README explicitly notes that current image recipes have not completed Docker/GPU
  acceptance and that operator `final-eval` and `comparison` still have wiring and integrity gaps.
- **Relevance and limits:** H1/H7/H8 benchmark reference for joint model-plus-harness update
  locations and multi-round recursion limits. Evaluation protocols, contamination controls and
  codebase behavior were not audited or reproduced here; no benchmark adoption or experiment is
  approved by this catalog entry.

## S70 — MemRSI: recursive policy-harness evolution for memory agents

- Litong Liu, Tianxin Wei, Yuanchen Bei, Sikai Cheng, Xuying Ning, Zihao Li, Zhining Liu, Jiaru Zou,
  Haonan Wang, Zhenrui Yue, Dongqi Fu, Jianhui Sun, Haixu Ma, Yao Zhang, Qifei Wang, Ruiyi Li,
  Serena Li, Xiangjun Fan, Bo Peng, Weiwei Li and Lizhu Zhang, *MemRSI: Learning Self-Improving
  Memory Agents via Recursive Policy-Harness Evolution*. Paper: https://arxiv.org/abs/2611.36706v2,
  submitted 2026-11-26, revised 2026-12-07; [project site](https://litong-liu.github.io/MemRSI/).
  Accessed **2026-12-29**. **Abstract, introduction/Figure 1 and official documentation inspected**;
  no implementation audit or reproduction.
- [Local PDF](../../references/papers/memrsi-2611.36706v2.pdf) /
  [extracted text](../../references/papers/memrsi-2611.36706v2.txt).
  PDF SHA-256: `961d01c9bbd69cb2cf3e5d7de180ad455ed4441551de9d28ee87c013db4a74a5`.
  The [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json) records hashes
  for the versioned abstract page, text extract, project-page HTML and pinned HTTP repository
  snapshots. Text extraction completed with a non-fatal Poppler font-mismatch warning; the PDF remains
  authoritative.
- Repository: https://github.com/Litong-Liu/MemRSI (MIT license), pinned via HTTP snapshot to
  `c294fbe0f6236469a53ce9d9f27b3901942e189d` (not a Git submodule);
  [archived root README](../../references/papers/memrsi-README-c294fbe0f623.txt).
- **Locators:** paper abstract and §1 Introduction/Figure 1 (PDF pp. 1–3; extracted-text lines
  12–37, 42–145); archived root README lines 34–84, 99–100 and 146–166.
- **Mechanism and scope:** pairs a stateful three-layer multimodal Memory Environment (`State`,
  `History`, `Records`) and deterministic transaction executor (`ADD`/`UPDATE`/`DELETE`/`NOOP`) with
  SFT plus State-Conditioned GRPO (SC-GRPO) training of a 4B/9B/27B memory manager, followed by
  recursive policy–harness evolution in which the manager diagnoses failures, revises its training
  harness (the four retained paper revisions redistribute credit via executor replay) and keeps a
  revision only when further learning improves validation memory utility under a fixed reader.
  Reported runs used CUDA 12.8 and H200 GPUs on conversational/multimodal QA benchmarks scored by a
  Llama-3.3-70B judge, with LoRA adapters noted as pending Hugging Face publication in the README.
- **Relevance and limits:** H2/H3/H7/H8 comparator bridging RL-trained memory-management policies
  (S06/S07/S24) and recursive training-harness edits. Judge bias, local 16–24 GB VRAM training
  feasibility, coding-agent applicability and complete compute costs were not audited or reproduced
  here; no architecture change or experiment is approved by this catalog entry.

## S71 — RSI-Compass: tiered evaluation of research, SI, and RSI

- Lucian Gu, Hugo Liu, Phoenix Yang, Qianjun Pan, Harold Liu, Daniel Zhao, Tong Li, Bob Ye,
  Cyrus Lin, Gilfoyle Xu, Yan Qiao, Orleans Ou and Kai Chen, *RSI-Compass: An Extensible Framework
  for Evaluating Autonomous Research, Self-Improvement, and Recursive Self-Improvement*. Paper:
  https://arxiv.org/abs/2612.18769v1, submitted 2026-12-11 (report dated 2026-12-14);
  [leaderboard site](https://hypervolve-ai.github.io/rsi-compass/). Accessed **2026-12-29**.
  **Abstract, introduction/Figures 1–2/Table 1 and official documentation inspected**; no
  implementation audit or reproduction.
- [Local PDF](../../references/papers/rsi-compass-2612.18769v1.pdf) /
  [extracted text](../../references/papers/rsi-compass-2612.18769v1.txt).
  PDF SHA-256: `d69ff752ea1bb8613477ffbdcbd8068714ca5c64d285adde233313a730ddcbbd`.
  The [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json) records hashes
  for the versioned abstract page, text extract, leaderboard-page HTML and pinned HTTP repository
  snapshots. Text extraction exited 0 with non-fatal Poppler syntax/font diagnostics; the PDF remains
  authoritative.
- Repository: https://github.com/hypervolve-ai/rsi-compass (Apache-2.0 license), pinned via HTTP
  snapshot to `55d44d759a29bfe409c20884061279a72abeffe7` (not a Git submodule);
  [archived root README](../../references/papers/rsi-compass-README-55d44d759a29.txt).
- **Locators:** paper abstract and §1 Introduction/Figures 1–2/Table 1 (PDF pp. 1–4; extracted-text
  lines 19–51, 54–250); archived root README lines 47–96 and 209–235.
- **Mechanism and scope:** Harbor-containerized benchmark suite spanning ten long-horizon (2–8 h)
  research tasks across five coupled Base–Near families (three Target Model families, two Target
  Harness families) separating Tier 0 Research (`R0 -> T`), Tier 1 Self-Improvement (`R0 -> R1`,
  in-task and near-transfer, evaluated in v0.1) and Tier 2 Recursive Self-Improvement (`Δ_RSI`,
  two-branch controlled difference-in-differences on held-out tasks, specified as a locked protocol
  in v0.1). Evaluates six frontier systems and three evolution paradigms (`skills_evolve`,
  `hill_climb`, DGM-H `hyperagent`), reporting Tier 1 gains alongside failure modes: aggressive
  structural updates trigger negative transfer when target models scale up and harness gains
  attenuate across execution environments.
- **Relevance and limits:** H1/H6/H7/H8 evaluation-methodology reference for separating target
  optimization, single-round SI and controlled second-order RSI, and for recipient-scale negative
  transfer (compare S32/S33). Task scoring, multi-judge audits and container setups were not audited
  or reproduced here; no benchmark adoption or experiment is approved by this catalog entry.

## S72 — Sage Evolve: blackbox dynamic observation for self-evolving post-training

- Guangran Cheng, Youqing Fang, Xincong Hu, Lingkai Kong, Xintian Shen, Hanyu Sun, Yanan Sun,
  Yinhao Tang, Yue Wu, Yicheng Xu, Lin Yang, Zhuo Zhang and Qi Zhang (Shanghai Artificial
  Intelligence Laboratory), *Sage Evolve: A Self-Evolving Framework Driven by Blackbox Dynamic
  Observation*. Paper: https://arxiv.org/abs/2612.24800v1, submitted 2026-12-15;
  [project site](https://sage-evolve.github.io/). Accessed **2026-12-29**. **Abstract,
  introduction/Figures 1–2 and official documentation inspected**; no implementation audit or
  reproduction.
- [Local PDF](../../references/papers/sage-evolve-2612.24800v1.pdf) /
  [extracted text](../../references/papers/sage-evolve-2612.24800v1.txt).
  PDF SHA-256: `ff5c28587aef0e593cec24f577229ddcff70d3a0829107feec4191cee1ca99f6`.
  The [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json) records hashes
  for the versioned abstract page, text extract, project-page HTML and pinned HTTP repository
  snapshots. Text extraction completed with a non-fatal Poppler font-mismatch warning; the PDF remains
  authoritative.
- Repository: https://github.com/InternLM/Sage-Evolve (README cites Apache-2.0; GitHub API license
  field reports `NOASSERTION`), pinned via HTTP snapshot to `0a5c9e3b78d52dbdbf1088b9fefb8c427675553f`
  (not a Git submodule); [archived root README](../../references/papers/sage-evolve-README-0a5c9e3b78d5.txt).
- **Locators:** paper abstract and §1 Introduction/Figures 1–2 (PDF pp. i, 1–3; extracted-text lines
  5–27, 119–246); archived root README lines 40–77 and 102–126.
- **Mechanism and scope:** dual-loop post-training framework pairing a seven-stage model-optimization
  loop (SFT entry point, experiment-tree memory, four mandatory data admission gates, deterministic
  recoverable state machine and round-boundary harness/skill evolution) with Sage Atlas blackbox
  dynamic evaluation (capability matrices, plateau-triggered difficulty escalation, fixed anchors,
  versioned read-only archival and blackbox score/summary isolation). Validated on production clusters
  at 35B-A3B MoE scale; repository includes adapters for Codex, Claude Code, OpenCode and DeepSeek
  harnesses, and explicitly states it is currently a partial release due to ongoing review restrictions.
- **Relevance and limits:** H6/H7/H8/H9 reference for combating adaptive evaluator overfitting
  (compare S49–S51), separating within-round frozen harnesses from cross-round updates, and staged
  infrastructure recovery. Cluster-scale 35B post-training economics, dynamic-item validity and
  local/Java transfer were not audited or reproduced here; no architecture change or experiment is
  approved by this catalog entry.

## S73 — RoVeRSI: rolling-verified RSI from noisy batched feedback

- Hui Liu, Ziwei Wu, Ziwei Dong, Yan Han, Juanhui Li, Xing Wu, Hongye Sun, Rui Mao, Zhiji Liu and
  Qi He (Microsoft), *RoVeRSI: Rolling-Verified Recursive Self-Improvement from Noisy Feedback in
  Batched Data Streams*. Paper: https://arxiv.org/abs/2612.25282v1, submitted 2026-12-15;
  [project site](https://roversi-paper.github.io/). Accessed **2026-12-29**. **Abstract,
  introduction/Figure 1 and official documentation inspected**; no implementation audit or
  reproduction.
- [Local PDF](../../references/papers/roversi-2612.25282v1.pdf) /
  [extracted text](../../references/papers/roversi-2612.25282v1.txt).
  PDF SHA-256: `7ee5070b55a766558232da1a84f523ea100a491b56bfcdd865bacb57db630603`.
  The [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json) records hashes
  for the versioned abstract page, text extract, project-page HTML and pinned HTTP repository
  snapshots. Text extraction completed with a non-fatal Poppler font-mismatch warning; the PDF remains
  authoritative.
- Repository: https://github.com/roversi-paper/RoVeRSI (no repository license file detected via GitHub
  API at pinned commit), pinned via HTTP snapshot to `0e1f5e80d9265f770705e7a8d2f88038a0ad9230` (not
  a Git submodule); [archived root README](../../references/papers/roversi-README-0e1f5e80d926.txt).
- **Locators:** paper abstract and §1 Introduction/Figure 1 (PDF pp. 1–3; extracted-text lines
  17–39, 43–156); archived root README lines 3–81 and 157–164.
- **Mechanism and scope:** rolling-verified RSI over batched deployment streams with noisy everyday
  feedback and no separate clean validation set: keeps agent configuration fixed within each batch,
  proposes scoped component edits (`ADD`/`REPLACE`/`REMOVE` of short appended system-prompt rules in
  the public implementation), excludes proposal-source tasks from verification, runs paired future-batch
  comparisons (`A+u` vs `A`) to merge or reject candidates, and continuously monitors merged changes
  (`A` vs `A-u`) with dependency-aware removal when later evidence turns adverse. Evaluated on an
  internal industrial RCA dataset and the public ServeLearnBench Banking L1 dataset (the public repo
  ships ServeLearnBench Banking L1 only), against GEPA (S30), ACE (S39), Meta-Harness (S67), RRSI and
  DREAM-RSI.
- **Relevance and limits:** H1/H3/H7/H9 comparator for noisy daily-work feedback, batch-boundary
  promotion gating and dependency-aware rollback without clean supervision. Evaluation protocols,
  noise-model assumptions, verification-run overhead and software-engineering transfer were not audited
  or reproduced here; no architecture change or experiment is approved by this catalog entry.

## S74 — Freehand: minimalist model-directed harness comparator

- Zezi Zeng, Yuke Zhao, Muzhao Tian, Yifan Yang, Qi Dai, Bei Liu, Kai Qiu, Zhaoxin Luo, Ji Li,
  Rao Fu, Carlos Castro, Shengyu Fu, Bohan Zhuang, Jihua Zhu and Chong Luo (Xi'an Jiaotong
  University, Zhejiang University, Fudan University and Microsoft), *Freehand: The Bitter Lesson Comes
  to Agent Harnesses*. Paper: https://arxiv.org/abs/2612.02442v2, submitted 2026-12-01, revised
  2026-12-09; [project site](https://microsoft.github.io/FreeHand/). Accessed **2026-12-30**.
  **Selected full text and official documentation inspected**; no implementation audit or reproduction.
- [Local PDF](../../references/papers/freehand-2612.02442v2.pdf) /
  [extracted text](../../references/papers/freehand-2612.02442v2.txt).
  PDF SHA-256: `d86dd62ea21442511cd430adc47ccdd12975ec77171474e63d6c3a4cab080408`.
  The [provenance manifest](../../references/papers/freehand-sources.json) records hashes for the
  versioned abstract page, text extract, project-page HTML and pinned HTTP repository snapshots. Text
  extraction completed with a non-fatal Poppler font-mismatch warning; the PDF remains authoritative.
- Repository: https://github.com/microsoft/FreeHand (MIT license; part of Microsoft Research's
  AgentOpt series), pinned via HTTP snapshot to `0a88f41e7122cc23be9a9f427f999850f8e4ae7f` (not a Git
  submodule); [archived root README](../../references/papers/freehand-README-0a88f41e7122.txt).
- **Locators:** paper abstract and §§1–3 (PDF pp. 1–6; extracted-text lines 19–302), §4–5.4/Tables
  1–2/Figures 1–7 (PDF pp. 6–13; lines 303–796), §§6–7 and Impact Statement (PDF pp. 13–14; lines
  797–867), Appendix A/Table 3 nine-harness audit (lines 1000–1092), Appendix B verbatim prompt and
  `transcript.json`/meter protocol (lines 1093–1143), Appendix C/Tables 4–5 versions and sensitivity
  analysis (lines 1144–1245), Appendix E/Tables 7–8 ablations and lower-tier runs (lines 1320–1381),
  Appendix G/Tables 10–14 statistical tests and DiD capability-reversal tests (lines 1443–1797),
  Appendix H/Tables 15–16 normalized and 5-way lockstep runtimes (lines 1798–1905), Appendix I/Table
  17 minimalist-harness comparators (lines 1907–1989); archived root README lines 29–44, 145–208 and
  238–279.
- **Mechanism:** replaces behavioral prompt workflows, multi-tool wrappers and fixed-threshold
  auto-compaction with three model-controlled levers: (A1) a ~200-word purely descriptive runtime
  prompt (`~0.35K`-token static prefix vs. `5.2K–15.1K` in audited harnesses), (A2) a single
  `bash(command, timeout_s?)` primitive (default 120 s, model-settable 1–86,400 s), and (A3) direct
  editing of the active conversation stored as native-schema `transcript.json` (including base64
  native image blocks) paired with a one-line per-turn status meter reporting turn, active context
  tokens, cumulative input/cached/output tokens, cost and elapsed time. Safety boundaries (sandboxing
  and permissions) are explicitly delegated to host containers/VMs; Freehand itself has no sandbox or
  approval prompts (README lines 41–43, 240–245).
- **Author-reported evidence and bounds:** across 11 frontier settings (five benchmarks × GPT-6-astra,
  Claude Opus 5.5 and Gemini 4 Carbon, high effort; 191 evaluation rounds), Freehand outscores
  first-party harnesses (Codex, Claude Code, Gemini CLI) in 11/11 settings by +5.1 pp macro average
  (`p < 0.001`) at 45.4% lower mean cost (`p < 0.001`), and outperforms OpenCode `1.19.0` (+6.4 pp,
  −32.7% cost across 10 settings; +4.8 pp in Table 5's fatal-error sensitivity check), Pi (+3.9 pp,
  −25.9% cost), DeepSeek Harness (+5.8 pp, −74.4% cost) and minimalist baselines (`mini-swe-agent`,
  `Terminus-2`, `DeepSeek Harness Minimal`, Table 17). Controlled ablations (Tables 7, 13) show
  removing `transcript.json` self-management leaves accuracy statistically unchanged (−0.3 pp TB4;
  +0.3 pp ALE, ±3 pp TOST-equivalent) while raising cost (+18% ALE `p < 0.001`, +6% TB4), whereas
  restoring Codex's prompt and 22 tools lowers accuracy (−3.8 pp ALE `p = 0.016`; −2.5 pp TB4) and
  raises cost +52% to +67% (`p < 0.001`). On three lower-tier models on Terminal-Bench 4 (Table 8,
  Table 14), first-party harnesses beat Freehand by 5.1–6.7 pp (GPT-6 Sol, Claude Sonnet 5.5,
  DeepSeek V4.1 Flash), yielding a statistically significant +11.0 pp pooled capability × harness DiD
  reversal (`95% CI [+3.7, +18.6]`, `p < 0.001`). Scope caveats: evaluated OpenCode is `1.19.0`/`1.19.5`
  (not OpenCode V2 `v2.4.4`/`v2.4.5`); all evaluations are single-episode tasks without cross-task
  memory or Java repository streams; main-table runtimes use dual-factor normalization (corroborated
  on 44 common tasks by 5-way lockstep Table 15–16, though Codex/Pi ran faster on small TB4/TB-Science
  Astra lockstep cells).
- **Implication:** H2 gains a within-episode model-managed context comparator distinct from cross-task
  persistent memory; H5 gains empirical motivation to pair harness complexity to recipient model tier
  when routing between weak local and frontier models; H7 and A5 gain a mandatory minimalist
  model-directed comparator and motivation to allow subtractive/pruning edits alongside additive
  harness evolution; H8 must justify composed overhead over minimalist baselines; H9 gains a cheap
  per-turn status-meter observability baseline while preserving host-level sandboxing and explicit
  invariants. No harness replacement or new experiment is approved by this integration alone.

## Deferred evidence and retrieval boundaries

The initial pass deferred LEVI, LoongFlow, EvoHarness-RL, ShinkaEvolve, OpenEvolve, and other evolutionary/harness references. The focused second pass covers these as S19–S30; see [review](evolutionary-harness-review.md). The 2026-12-01 supplement adds Metis selected full text (S52), LIFE/EB-JEPA/Program-as-Weights abstracts (S53–S55), and memory, continual-learning, search, planning, orchestration and evaluation comparators (S32–S65). OptiLLM, Strands, original IBM blueprint full text and other broader references remain deferred. HLE, AIME/Math-500, and physical simulators are potential auxiliary diagnostics, not selected primary project domains. The [domain-selection handoff](../initial-domain-selection/README.md) records bounded benchmark/resource checks; model feasibility, current deployment pricing and final experiment thresholds remain baseline inputs. S32–S65 supplementary web sources have no registered local primary-source archives and should not be presented as version-pinned reproduction evidence. S66 has a separate primary-source archive and pinned recipe/card identities as recorded above; it remains source inspection, not reproduction. S67 and S68–S73 have separate provenance manifests and bounded catalog inspections (abstract, introduction/overview figures and root README only), not implementation audits or reproductions. S74 has a separate provenance manifest and selected full-text plus README inspection; it remains source synthesis, not code audit or reproduction.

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
| S66 | [DR Tulu 2 report and primary-source archive](../../references/papers/dr-tulu2-2026-12-01/README.md) |
| S67 | [Meta-Harness PDF](../../references/papers/meta-harness-2603.28052v1.pdf), [provenance manifest](../../references/papers/meta-harness-sources.json), [pinned code](../../references/projects/meta-harness/) |
| S68 | [Hyperagents PDF](../../references/papers/hyperagents-2603.19461v2.pdf), [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json), [pinned code](../../references/projects/HyperAgents/) |
| S69 | [CoEvoBench PDF](../../references/papers/coevobench-2611.27116v1.pdf), [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json), [pinned README](../../references/papers/coevobench-README-d39a924c8985.txt) |
| S70 | [MemRSI PDF](../../references/papers/memrsi-2611.36706v2.pdf), [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json), [pinned README](../../references/papers/memrsi-README-c294fbe0f623.txt) |
| S71 | [RSI-Compass PDF](../../references/papers/rsi-compass-2612.18769v1.pdf), [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json), [pinned README](../../references/papers/rsi-compass-README-55d44d759a29.txt) |
| S72 | [Sage Evolve PDF](../../references/papers/sage-evolve-2612.24800v1.pdf), [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json), [pinned README](../../references/papers/sage-evolve-README-0a5c9e3b78d5.txt) |
| S73 | [RoVeRSI PDF](../../references/papers/roversi-2612.25282v1.pdf), [provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json), [pinned README](../../references/papers/roversi-README-0e1f5e80d926.txt) |
| S74 | [Freehand PDF](../../references/papers/freehand-2612.02442v2.pdf), [provenance manifest](../../references/papers/freehand-sources.json), [pinned README](../../references/papers/freehand-README-0a88f41e7122.txt) |

Fulltext parsing may lose equation layout; equations above were checked against adjacent prose. The three Markdown deliverables are the research synthesis, with original references preserved in the shared reference directory.
