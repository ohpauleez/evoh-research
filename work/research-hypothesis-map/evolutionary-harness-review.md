# Focused second pass: evolutionary search and harness improvement

Requested by the user after the first bounded hypothesis-map pass. Sources accessed 2026-11-29. This review covers the relevant references in [concept.md](../../concept.md), adds two directly connected comparators, and updates H1, H3, H5–H9 and A4–A6. It is primary-source/code inspection, not a reproduction experiment.

Primary evidence is recorded as S19–S30 in [sources.md](sources.md). Original PDFs, text extracts, repository metadata, pinned source snapshots, and three project pages are stored under [references/papers](../../references/papers/evolutionary-harness-index.md). Only the existing Harness2 and harness-cg repositories are Git submodules; the other repositories were inspected through archived HTTP snapshots.

## Executive findings

1. **CodeEvolve is directly relevant to the preferred Java domain.** JFR-guided target selection, restricted writable context, repair, and staged evaluation provide a concrete experiment pattern. Its reported hotspot speedups are not end-to-end application gains or a matched-model demonstration of search superiority.
2. **Search architecture can be studied independently of model learning.** OpenEvolve supplies a practical population/archive baseline; ShinkaEvolve tests parent selection, novelty filtering, and bandit model selection; LEVI tests diverse seeding, role-aware routing, and proxy evaluation. These are separable interventions with different overheads.
3. **Harness improvement is several different mechanisms.** Harness2 changes harness artifacts with fixed model weights; EvoHarness-RL trains a policy to coordinate with external state; Gödel Agent changes executable agent logic; Prime Agent/Continual Harness retain structured state and refine it online. They should not be grouped into one “recursive RL” condition.
4. **Feedback and evaluation integrity are central experimental variables.** GEPA and LoongFlow exploit textual feedback; AlphaResearch filters proposals with a learned review model; Millennium Harness checks specification meaning and proof acceptance. Better scores alone do not identify which mechanism helped.
5. **A useful prototype can precede heavyweight training.** Bounded Java optimization and structured OpenCode prompt/skill/lesson updates can run with ordinary execution and provider calls. EvoHarness-RL's full training experiments use multi-H200 setups, so its interface and inference scaffold are a more immediate research input than reproducing that training configuration.

## What changes, and how improvement is selected?

| System | Object changed | Retained state | Selection/feedback | Important distinction |
| --- | --- | --- | --- | --- |
| AlphaEvolve (S12) | Target code; optional prompt generation | Evaluated program population | User evaluator, cascades, optional model feedback | Primarily task-solution search, not evidence of a lifelong agent learning mechanism. |
| OpenEvolve (S19) | Code or supplied prompt/program artifact | MAP-Elites/island population, metrics and diagnostics | User-defined evaluator | Fixed weighted model ensemble in inspected code is a routing baseline, not learned routing. |
| CodeEvolve (S20) | Profile-selected Java/Apex targets | Candidate history and population | Build/tests/performance/static checks; optional review; repair | Selecting a useful hotspot differs from choosing the best mutation. |
| ShinkaEvolve (S21) | Target programs and agent scaffolds | Island archive, model-selection statistics, meta-scratchpad | Executable fitness, novelty assessments, relative-improvement bandit | A search mechanism can optimize a harness, without itself rewriting its search engine. |
| LEVI (S22) | Code or prompts | Diverse seeds, CVT-MAP-Elites cells, proxy calibration | Score-based archive, role-aware mutation models, proxy ranking | Routing local refinements and structural jumps is distinct from global task-confidence escalation. |
| LoongFlow (S23) | Candidate solutions/pipelines | Lineage, plans, summaries, island/feature archive | Plan–execute–summarize, real evaluations, adaptive selection | Its “evolutionary memory” is explicit records/context, not a parametric memory model. |
| EvoHarness-RL (S24) | Agent-policy parameters; external experience bank between batches | Episode belief/progress; cross-episode experience | SFT then cost-aware GRPO; bank consolidation | Learns when to invoke a fixed interface; not arbitrary self-rewriting of harness source. |
| Gödel Agent (S25) | Solver and potentially improvement/decision code | Runtime logic and optimization history | Task-specific validation feedback | Greater modifiability changes the experiment's action space; it is not a correctness proof. |
| Prime Agent (S26) | Supplemental prompts, memories, skills, subagent specifications | Versioned session/global harness state and trajectories | Trajectory-driven `/refine`; task completion gates | Persistence and recoverability alone do not demonstrate transferable learning. |
| Millennium RSI (S27) | Strategy text and checked lemma library | Parent/child artifact archive | Frozen-specification proof checks; exit-code comparator | Narrow checked reward domain; its RSI example is a small smoke test. |
| AlphaResearch (S28) | Research proposals and generated implementations | Idea/program/outcome history | Learned review filter before program evaluation | Proposal plausibility is a proxy; final execution still supplies objective outcome. |
| Continual Harness (S29) | Prompt/subagent/skill/memory state; separate model co-learning variant | Reset-free trajectory and harness state | Periodic refiner; teacher/PRM relabeling for weight updates | Original method can rewrite its prompt; Prime's immutable-base/supplemental layer is a specific implementation choice. |
| GEPA (S30) | Prompts in a compound LM system | Candidate frontier and reflected lessons | Training/development rollouts, textual feedback, Pareto selection | A strong non-parametric comparison before attributing benefit to RL parameter updates. |

## Evolutionary-search evidence

### OpenEvolve: executable baseline and evaluator contract

S19's pinned README and code establish an archive-based loop with MAP-Elites feature maps, islands, migration, weighted model selection, and evaluator stages. `openevolve/database.py` represents per-island archives; `openevolve/evaluator.py` loads a user evaluator and optional cascade stages; `openevolve/llm/ensemble.py` samples according to configured weights.

**Usefulness:** a practical control implementation for Java experiments through an external evaluator. The archived README supplies a Rust adaptive-sorting example and other languages, but Java build/runtime integration still requires a domain adapter. The scoring interface should state validity, performance, workload identity, and diagnostics independently.

**Evidence boundary:** README popularity and showcase claims are not controlled comparisons. Seeded sampling does not make provider responses, concurrent completion order, or JVM timings fully deterministic. The configured evaluator defines what “correct” means; the engine alone cannot establish semantic preservation.

### CodeEvolve: target selection is a missing research lever

S20 §§3.1–3.5 constructs a static component graph enriched with JFR time/frequency measurements, selects hotspots, provides neighboring read-only context, and evolves a writable target. Compiler/test diagnostics feed repair; correctness checks precede performance assessment. The paper describes both MCTS selection and an MCTS-based repair variant.

Its Java study (§5/Table 2) uses seven Salesforce Monolith hotspots and replayed production traffic. The single-pass comparator uses Claude 4 Sonnet; CodeEvolve results average over four other model configurations. Consequently, this comparison changes **search, model, and call budget together**. The Apex ablation (§4/Table 1) adds filtering, context/sampling, and MCTS repair cumulatively, rather than isolating every interaction factorially.

**Numerical interpretation:** Table 2's CodeEvolve speedups are `90.34, 8.44, 2.06, 1.85, 1.39, 1.21, 1.27`. Recalculating these published values gives arithmetic mean **15.22×**, median **1.85×**, and geometric mean **3.48×**. These are descriptive reanalysis of rounded reported numbers, not new timing measurements. The large mean is driven by a hotspot whose asymptotic complexity changes; neither the mean nor median is an application-wide speedup.

**New question:** Does profiling improve useful optimization return more than additional mutation search? Compare profile-selected targets with static-complexity and uniformly selected eligible targets using the same model and complete optimization budget. Measure end-to-end workload change as well as per-target speedup, allocations, regressions, and correctness.

No public CodeEvolve implementation was identified in the inspected paper's links. The paper and OpenEvolve's explicit reference establish the relationship; avoid substituting another similarly named project as its implementation.

### ShinkaEvolve: novelty and routing are independently testable

S21 §3 uses parent fitness/offspring-weighted sampling, diff/full/crossover edits, island populations, embedding similarity plus an optional novelty judge, relative-improvement UCB-style model selection, and a periodically summarized meta-scratchpad. Its §4.2 agent-scaffold study optimizes AIME 2024 and evaluates other years/models, supporting a bounded harness-search/transfer question.

**Evidence boundary:** the circle-packing headline concerns a particular run/benchmark with roughly 150 evaluated proposals, not 150 total API calls. Rejected mutation proposals, embeddings, novelty judgments, summaries, retries, and task-solver calls contribute overhead. §5's prose and figure captions differ in how strongly they characterize the incremental bandit/judge benefits; retain the qualitative finding and measure those incremental effects directly. §6 explicitly requires well-defined objectives and manual task specification.

**Usefulness:** shortlist ShinkaEvolve as a candidate pilot engine alongside OpenEvolve. Its current README documents local/cluster evaluation, resumption, pricing snapshots, and controlled proposal/evaluation concurrency. Those operational features are current repository evidence; the 2025 paper does not validate every later feature. Novelty thresholds should be compared with exact duplicate checks and execution-behavior descriptors: nearly identical Java source can contain a major optimization, and different source can have identical behavior.

### LEVI: diverse initialization and allocation, with complete-cost caveats

S22 §§3.1–3.3/Algorithms 1–2 describes diverse seeds, CVT-MAP-Elites descriptors, frequent cheap refinements, occasional structural jumps, and a proxy subset selected to preserve candidate rankings. The archived proxy implementation computes a greedy objective using rank agreement, separation, and redundancy; the producer obtains model/sampler choices from the archive and records completion cost centrally.

Two kinds of result must be separated:

- Table 1 compares LEVI against **published frontier-model runs**, using different model mixes/budgets. It motivates practical economics, not pure architecture attribution.
- §4.1/Figure 3 compares methods using the **same Qwen3-30B-A3B, 750 successful evaluations, and three seeds** on two systems problems. This is more direct architecture evidence, although successful-evaluation counts still omit failed proposals and differences in per-evaluation work.

§4.1 and the project page also show problem-dependent routing: a no-large-model variant can beat the full configuration in a local-refinement regime. §5 notes incomplete wall-clock study and unfavorable tradeoffs when evaluation is costly. The acknowledgments credit TPU serving; the paper's model mix includes MiMo-V2-Flash with 309B total parameters. These results do not establish the same economics on a 16–24 GB GPU.

**Usefulness:** test its seeding and role-routing ideas before committing to the whole framework. For proxy evaluation, calibration and periodic full-development-set checks must be charged to the budget. A subset that preserves the seed candidates' ranking may not preserve the ranking of novel descendants. Final independent tests and algorithm-correctness obligations remain separate from a cheaper search proxy.

### LoongFlow: lineage-grounded planning and summary

S23 §§3–4 adds a plan before execution and a summary after feedback, with lineage retrieval, island/feature archives, and adaptive Boltzmann sampling. The archived memory implementation stores explicit solution records and per-island feature maps. Its inspected diversity helper uses code-length/line/character-set heuristics; it is not an independently validated measure of algorithmic behavior.

**Evidence boundary:** §5.3's “>60% efficiency” finding is scoped to circle packing, specified models/targets, and three runs. Tables 3–4 distinguish **iterations, generations, and evaluations**; a PES iteration can contain multiple proposals/executions and model calls. “6 vs 100 calls” in the prose should not be treated as matched total inference cost. The current README's mathematical/competition achievements also differ from the paper snapshot; cite the version and metric rather than merge headlines.

**Usefulness:** use lineage plans/summaries as a controlled intervention in the existing OpenCode research notebook. Compare raw diagnostics, bounded summaries, and plan–execute–summarize under matched full token/runtime budgets. A summary's claimed causal explanation is a hypothesis until supported by controlled changes; preserve the underlying trace for checking.

### AlphaResearch: proposal screening, not objective novelty certification

S28 §3/Algorithm 1 filters an idea with a learned peer-review reward model before implementing/evaluating it. The pinned README describes a Qwen2.5-7B model trained on paper abstracts/review labels and manual preparation of initial proposals/programs/evaluators. Archived code supports local vLLM or API review; the local constructor requests 95% GPU utilization, making coexistence with other local specialists an explicit resource question.

**Usefulness:** exploratory proposal prioritization when execution is expensive. **Key limitation:** predicting historical paper-review scores does not certify novelty, soundness, or Java optimization value. Compare filtering with no filter, simple task-specific checks, and a general model review, accounting for false rejection of useful ideas. This is a later candidate once objective baseline search is working.

## Harness-improvement evidence

### Harness2: reference selection and accounting need explicit treatment

Reinspection of S02's pinned `core/selection.py` (lines 93–111) establishes that the final selection pool excludes the base executions by construction. Structural proposal fallback exists, but final selection is not “choose a refinement only when better than baseline.” `core/ledger.py` (lines 15–18) accounts for `4k` rollouts and `3k` improvement stages, with selection/reflection recorded separately.

**Experiment consequence:** compare the published convention with an explicit incumbent-retention/no-change option using independent development outcomes. Count selection/reflection, retries, and downstream execution in total cost. An added incumbent gate is a project adaptation and should not be called a faithful Harness2 reproduction.

### EvoHarness-RL: train coordination, distinguish evaluation protocols

S24's policy sees `track`, `commit`, `recall`, and `note`, with harness actions spending the same interaction budget as environment actions. Belief/progress are episode-local; experience persists and receives batched consolidation. SFT initializes the policy, then full-parameter cost-aware GRPO trains it.

Appendix K makes an important distinction:

- Trainable EvoHarness-RL evaluation uses a **frozen training-acquired experience bank**, discarding new notes.
- Frontier EvoHarness-Base evaluation starts with an empty bank and **consolidates preceding completed evaluation episodes**, while model weights remain frozen.

The headline gains therefore combine different learning/evaluation regimes; they do not demonstrate arbitrary runtime RL throughout deployment. Appendix K/Table 10 reports **8×H200** training for ALFWorld/WebShop and **16×H200** for WebArena. The 4B/8B policy sizes alone do not establish affordable reproduction on the project hardware or AWS allowance.

**Immediate candidate:** test an explicit belief/progress/experience interface, charge its calls, and compare always-on versus selective access, separately crossing frozen versus evolving experience. A small supervised/bandit selector can be a comparator; it is not a reproduction of the GRPO results. Full training should follow evidence that the interface helps actual software work and a measured training-cost plan.

### Gödel Agent: executable self-modification is a separate capability

S25 §§3–5 describes self-inspection and runtime monkey-patching of solver/agent logic, potentially including its improvement algorithm. Archived `action_adjust_logic` compiles and executes proposed code. The experimental protocol uses validation feedback followed by test evaluation, not online proof search establishing universally beneficial self-rewrites.

**Usefulness:** a contrasting hypothesis about how much modifiability is necessary. Compare text/skill/structured-policy edits with versioned executable-policy edits under the same observations and resources. Keep final outcome checks fixed. The archived action description mentions both validation and test accuracy; access to test feedback needs trace-level auditing before adopting that evaluation interface. This observation does not establish that the paper's test answers were leaked.

### Prime Agent and Continual Harness: persistent state plus online refinement

S26's paper §§2–3 and pinned helper code supply typed harness entries, session-local defaults, optional global state, provenance, snapshots, and a `/refine` bridge to host-side refinement. Its base prompt is immutable while supplemental state can change. The paper's broader coding/harness comparisons bundle persistence, execution, context handling, refinement, and orchestration; they do not isolate the long-term benefit of refinement itself.

S29 is the directly linked underlying Continual Harness paper. Its §§3.1–3.3 distinguish reset-free harness-state edits from a separate weight-update loop using process rewards/teacher relabeling. Its prompt can be rewritten; this differs from Prime's supplemental-only implementation. In-game milestone progress is evidence in an embodied setting, not independent Java-transfer evaluation.

**Important observed limitation:** Prime's §3.5 explicitly records a trace in which refinement retained a specification exploit as a reusable skill. This supports a concrete evaluation question about what is admitted into persistent memory. It does not imply every refinement is invalid or justify a broad guarantee from an anti-cheating prompt.

**Immediate candidate:** adapt versioned, bounded OpenCode prompt/skill/lesson updates with raw-trace provenance, explicit update timing, and restoration of a prior artifact version. Compare no refinement, fixed lessons, scheduled refinement, and failure-triggered refinement on future tasks. Do not infer model training or transferable learning from state persistence alone.

### Millennium Harness/RSI: evaluation meaning and small-study limits

S27 inspects whether frozen Lean/Dafny specifications retain meaning and rejects defined escape hatches; RSI changes strategy text and a checked lemma library. The archived `verify.py` distinguishes `PROVED` from a mere successful compiler exit and checks candidate lemmas; `harness.py` versions strategy/library content and compares rewards.

**Evidence boundary:** the README's RSI run is a small smoke test on eight validation tasks, with scores 2/8 → 3/8 → 2/8 for later children. It demonstrates a pipeline, not statistically established sustained improvement. Repeatedly selected “held-out” validation tasks become development data; the untouched final test split is the generalization boundary. `docs/RESULTS.md` also reports null or non-significant gate benefits in several programming settings, including repair bottlenecks and ceiling effects. Rejecting known escapes is valuable evidence, not proof that an arbitrary reward is ungameable.

**Usefulness for Java:** adopt the principle of preserving specification/evaluator identity and checking meaningful obligations, with Java-specific executable references/contracts chosen during domain selection. The inspected implementation is Lean/Dafny; no native Java adapter or Java proof result was demonstrated here.

### GEPA: necessary non-parametric comparator

S30 §§2–3 and the abstract define reflective prompt mutation, textual feedback, and Pareto selection for compound LM systems. It provides a directly relevant alternative to policy-gradient training and to single-prompt hill climbing, and is used as a comparator in LEVI.

**Usefulness:** include a GEPA-style reflective prompt-search arm when evaluating persistent OpenCode prompt/skill improvements. Its reported comparisons with GRPO are scoped to the paper's tasks, models, and rollout accounting; extra reflection-model cost and its strong priors belong in a project comparison. Development labels available to reflection are not permitted final-test feedback.

## Additional hypotheses and experiment candidates

E1–E8 are refinements of existing hypotheses, not separately approved implementation work items. Each candidate aims to distinguish a mechanism before building a combined system.

| ID / parent | Bounded hypothesis and question | Candidate comparison | Independent outcomes and failure criterion |
| --- | --- | --- | --- |
| E1 / H5,H6,H8 | Diverse initial families make cheap mutations more effective. Is seeding or archive maintenance responsible? | Same evaluator/model: one versus diverse seeds, then simple elite versus behavior archive; charge seed generation/calibration. Cross selected arms with local/provider mutation models. | Verified solution quality per full cost on new workloads; no gain or gains lost after charging initialization weakens the claim. Descriptor novelty is not the outcome. S21/S22. |
| E2 / H3,H5,H6 | Mutation-role or learned model allocation beats fixed weighted ensembles. When do structural jumps justify escalation? | Fixed weights (S19), role-aware fixed schedule (S22), relative-improvement bandit (S21), and contextual/cost-aware selection with the same model pool. | Quality–cost/latency frontier, model contribution under matched parents, failed/rejected proposals charged. No frontier improvement weakens the claim; distinguish source/model skill from easier assigned mutations. |
| E3 / H6,H8 | A calibrated proxy preserves useful rankings as search enters new families. How often must it be rechecked? | Full development evaluation, random subsets, fixed rank-faithful proxy, drift-triggered recalibration; same final independent tests. | Pairwise ranking error on new candidates, false acceptance/rejection, correctness and final score per total calibration/check cost. Rank collapse or missed correctness invalidates the shortcut. S22/S30. |
| E4 / H1,H6,H7 | Bounded lineage plans/reflections improve future mutations beyond raw diagnostics. Does explanation quality matter? | Raw feedback, bounded summary, PES, and reflective prompt evolution; equal complete inference/execution budget and trace access. | Verified downstream improvement and repeated-error rate on later tasks, amortized summary cost. No benefit beyond extra sampling or unreliable causal summaries weakens it. S21/S23/S30. |
| E5 / H6 | Runtime-guided target selection improves application-level optimization return. Which workloads make profiles stale? | JFR-guided, static-complexity, and uniformly selected eligible targets; same target/search count and total budget. | Held-out workload latency/throughput/allocations and semantic correctness, not mean hotspot speedup alone. No end-to-end improvement or workload-specific regressions weakens it. S20. |
| E6 / H7,H8,H9 | Structured, versioned artifact refinement transfers effectively with less recovery overhead than broad executable self-modification. How much modifiability is useful? | No edits, bounded prompt/skill/state edits, and versioned executable-policy edits; similar capabilities, fixed evaluation, same feedback/budget. Include an incumbent-retention arm. | Future-task completion/regressions, repair/restoration time, complete discovery cost, transfer across repositories. No transfer or only evaluator changes weakens the claim. S02/S25–S27/S29. |
| E7 / H3,H5,H9 | Selectively requested external support beats always-on state injection once interaction cost is counted. Does learned coordination add value beyond a heuristic? | Always-on, heuristic selective, small supervised/bandit selective, then feasible trained-policy variant; independently cross frozen/evolving experience. | Task success versus total calls/tokens/latency, interface use and calibration. Reduced calls without retained success is not improvement. S24; GRPO resource feasibility is a prerequisite. |
| E8 / H6,H7,H9 | Checks that preserve evaluator/specification meaning reduce invalid persistent improvements without eliminating useful exploration. Does detection lead to repair? | Exit/test-status-only selection versus independent semantic/reference checks; same mutation stream where feasible and equal feedback budget. | Invalid admissions, false rejections, verified repairs, true future performance; independent unchanged oracle/test assessment. Detection without repair or prohibitively high cost limits practical benefit. S27 and S26's observed exploit. |

## Pilot shortlist and tradeoffs

### Verifiable Java optimization

- **Baseline shortlist:** OpenEvolve and ShinkaEvolve, with the same Java evaluator, eligible code regions, model pool, and total budget. OpenEvolve offers a straightforward weighted-ensemble/archive control; Shinka adds testable novelty/routing/scratchpad mechanisms and agent-facing workflows.
- **Architecture candidate:** LEVI where cheap local refinements, diverse seeds, and structural jumps are plausible. Start by testing those interventions; do not assume its full published model mix fits locally or that proxy evaluation preserves Java correctness.
- **Domain guidance:** CodeEvolve's JFR-targeting and restricted context are the most directly Java-relevant pattern. Actual build/test/JVM/profiling contracts remain to be designed and measured.
- **Later research variants:** LoongFlow-style PES and AlphaResearch proposal screening once the evaluator and cost model are credible.

### OpenCode harness improvement

- **Baseline/guidance:** preserve Harness2's task-versus-harness distinction, and compare ordinary OpenCode with task-only refinement and retained artifact refinement.
- **Persistent-update design candidate:** Prime/Continual Harness's typed versioned state, bounded trajectory-driven updates, and explicit application timing; compare global versus repository/session scope rather than assuming broader memory transfers.
- **Competing optimizer:** GEPA-style feedback-rich prompt search before paying for full-policy RL.
- **Learned coordination candidate:** EvoHarness BPE actions with complete call accounting; freeze/evolve the experience bank as separate conditions.
- **Contrasting modifiability/evidence studies:** Gödel-style executable edits and Millennium-style specification integrity, with measured outcomes and appropriate Java-specific oracles.

These are shortlists and architectural questions, not an integration commitment. Retain components only when they demonstrate practical benefit in the selected domains; combining every search framework would obscure attribution.

## Resource and evaluation requirements

- Local GPU 16–24 GB VRAM and RAM 32–64 GB are sufficient assumptions for a feasibility study, not a guarantee that referenced checkpoints, simultaneous specialists, or optimizer states fit.
- Target provider usage < USD 100/day and AWS ≤ USD 30/day separately. Charge proposal, repair, summary, embedding, reviewer, calibration, task-solver, evaluator, and selection calls; local/TPU/VM time remains part of total cost.
- Track generated proposals, syntax-valid candidates, executed candidates, successful evaluations, accepted elites, and final independent evaluations separately. Iteration/generation/rollout counts are not interchangeable across engines.
- For Java: preserve workload identity, JVM flags/version, warmup, measurement repetitions, input distributions, build state, and correctness assumptions. A stored incumbent's old timing should not be compared blindly with a new measurement under changed conditions.
- Multi-island archives and broad edit permissions do not establish beneficial recursion. Verify later-task transfer after search stops, and distinguish retained artifacts, retained external state, and model-parameter changes.
- Gate/constraint outcomes must remain separate from ranking proxies and stylistic model judgments. If repeated evaluation selects updates, that split is development data; retain a separate final assessment set.

## Scope and verification record

Covered every targeted reference named in the opening scope: OpenEvolve, CodeEvolve, ShinkaEvolve, LEVI, LoongFlow, EvoHarness-RL, Gödel Agent, Prime Agent, and Millennium Harness. AlphaResearch supplies proposal-screening context; Continual Harness and GEPA are directly connected mechanisms/comparators. Reinspected AlphaEvolve and Harness2 for control/selection/accounting details. Other memory/world-model references remain outside this focused pass.

Archived ten additional versioned papers (PDF/text/abstract), nine repository identities/commits/READMEs/trees, 27 selected source/document/result snapshots, and three project pages: 96 archived files in the second-pass manifest. Inspected selected methodology, evaluation, limitation, configuration, and implementation sections; downloading a full file does not imply full-file review. No upstream code, model training, benchmark execution, or cloud provisioning was run.

The descriptive CodeEvolve calculation was executed with Python's `statistics.mean`, `statistics.median`, and geometric mean from the seven Table 2 values. Checks passed for all 96 archived-file hashes, nine pinned repository identities/source URLs, source/claim/hypothesis/experiment-ID coverage, local Markdown links, authored Markdown whitespace, collector Python syntax, and `git diff --check`. `git submodule status` confirmed the same two pinned references. The prior Asta closeout blocker remains a bookkeeping issue; it does not limit reference inspection.
