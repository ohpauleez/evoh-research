# Evaluation literature for the evoh-b LID, causal and retained-learning evaluation

**Date:** 2026-12-17. **Scope:** methods for the final evoh-b evaluation ([README](README.md)): how to test the
locally in-distribution (LID) hypothesis and compositional generalization, how to measure retained learning in
self-improving agents, and how to analyse small agent evaluations. **Status:** search record and abstract-level
reading. Nothing here is a reproduced project result. Sources marked *abstract-level* were read from their
Asta/Semantic Scholar abstracts only; they are candidates for the [source register](../../research-hypothesis-map/sources.md),
not validated entries.

## 1. Searches

Tool: `asta literature find` (Asta CLI 0.130.0, the `asta-tools` find-literature skill), run on 2026-12-17. The raw
results are in [`literature/`](literature/) (SHA-256 below). The first attempt failed with `Not authenticated`; the
recorded results are from the re-run after the operator logged in.

| File | Query | SHA-256 |
|---|---|---|
| `literature/comp-gen.json` | Evaluating compositional generalization of LLM agents or program-synthesis systems: held-out novel combinations of primitives seen during training, conditioning on primitive (component) competence, compositionality gap, maximum compound divergence splits | `8d61186d…0582a` |
| `literature/retained.json` | Evaluating self-improving or continually learning LLM agents: retained improvement on held-out future tasks after adaptation is frozen, forward transfer, equal-compute repeated-sampling baselines, separating test-time search from learning | `5cc03529…d36fb` |
| `literature/stats.json` | Statistical methodology for LLM agent benchmark evaluation with few tasks: clustered standard errors, paired comparisons, variance from repeated trials, power analysis, ablation and factorial designs for attributing component contributions in agent scaffolds | `c7433a0f…fed916` |

`find` is the single-pass search (no agent loop). It is a bounded retrieval, not a completeness claim. The
compositional query returned mostly semantic-parsing work from 2019–2024; agent-specific compositional evaluation came
through the retained-learning query (GDPevo).

## 2. Decision-relevant sources and what each changes in the design

### Reference projects (inspected source and paper text)

| Source | Finding used | Design consequence |
|---|---|---|
| harness-cg, Zhang, Chakraborty & Khattab 2026 (arXiv 2611.28298; `references/papers/harness-cg-2611.28298v1.txt`) | LID: "each individual LM call sees a familiar, solvable input" (fn. 1). App. D.2 bounds the train–test gap by (A) root-controller shift plus (B) execution/sub-call shift (eqs. 7, 8, 13); Condition 1 πH(·\|x) ≈ πH(·\|x′), Condition 2 Qx(z,c) ≈ Qx′(z,c′) ≈ Rmax. §3.3/D.3: weighted Jaccard of eval root trajectories against *training* trajectories; Fig. 5: mean reward of the 3 nearest training trajectories; D.5/Table 19: delegated sub-task accuracy against ground truth, train vs eval. "Token-wise similarity of root trajectories is not enough for task transfer" (Pi on OOLONG); a 0.92-similar trajectory scored 0.00 when sub-agents failed on 8× longer input | LID-2 (sub-call accuracy train vs held-out, against ground truth, not agreement), LID-3 (neighbour-reward transfer and the (A)+(B) decomposition), both conditions separately. Prediction: a trajectory-as-a-prompt executor (OpenCode/Luna) composes poorly; any compositional gain should concentrate where programs carry sub-tasks |
| harness-cg §3.1–3.2 | Generalization axes: length (2–64×) and strategy/domain with shared decomposition | evoh-b analogs: composition depth (2- and 3-fault composites) and synthetic-fault → real-bug (raf HOLDOUT) shift |
| Harness², Xu et al. 2026 (arXiv 2610.14224) | Every task starts from H0; the library lifts WorkBuddy 74.4 → 77.5; results are means over 3 shuffled task orders; cross-executor transfer +0.3 to +17.3 | Faithful comparator stream F (library-only retention); two stream orders (S1, S2) as a thin slice of order replication |
| EvoHarness-RL, Ning et al. 2026 (arXiv 2608.05446) | A bank that evolves during training reaches 94.8 on unseen tasks against 86.6 for a fixed bank; RL evaluation freezes the bank | Frozen-state evaluation of the bank; executor-lesson randomization is secondary because evoh-b's default visibility arm is `none` |
| Meta-Harness, Lee et al. 2026 (arXiv 2603.28052; README only) | Search and evaluation used the same 89 TerminalBench tasks | A sealed held-out pool that no stream, gate or development agent consults |

### Retained learning in self-improving agents (abstract-level)

| Source | Finding (as reported) | Design consequence |
|---|---|---|
| GDPevo (arXiv 2608.03764, 2026) | "Rule hybridization": atomic rules spread over training tasks and recombined in held-out test tasks, so test-time gains are attributable; up to +16.44 points, far below a 91.6% oracle | The 2×2 of primitive novelty × composition: DEV composites recombine primitives the stream saw |
| Do Self-Evolving Skills Generalize to Held-Out Tasks? (arXiv 2609.39148, 2026) | Of 21 skills that improved on their training tasks, 5 kept all of the gain on test tasks, 13 part and 3 none; skills that transfer badly fix task details. An LLM judge ranks finished skills like the tests in 86% of pairs but predicts single edits poorly | Report DEV gain vs held-out gain per stream (retention ratio); CAUS-3 checks whether in-stream ablation labels predict held-out effects; edits are judged by running them |
| Agent Plasticity (arXiv 2610.08902, 2026) | Checkpointed evaluation on training and held-out interactions with learning cost; endpoint capability and acquisition efficiency diverge; low-plasticity agents fail to reuse relevant artifacts | Checkpoint evaluation of S1's state at the $100 review; cost per held-out gain; record observed application of retained artifacts |
| SEAGym (arXiv 2606.17546, 2026) | Frozen update-validation, held-out ID/OOD views, replay diagnostics; "useful intermediate snapshots may collapse later" | Evaluate a declared final version (no snapshot picking on held-out data); keep ID (fault) and OOD (raf) views separate |
| Self-Evolving Agents Can Repair Failures but Struggle to Generalize from Them (arXiv 2610.22984, 2026) | A repair–generalization gap: failure-derived experience repairs seen failures but rarely transfers | DEV gains are not evidence of retained learning; held-out tests only |
| RSE-Bench (arXiv 2610.19910, 2026) | Separates noise during learning from noise at evaluation; frozen skill stores tested on held-out tasks | Freeze state before evaluation; never adapt on held-out tasks |
| Large Language Monkeys (arXiv 2407.21787; already S43 in the source register) | Repeated sampling scales coverage | Equal-budget best-of-n comparator (RET-2) |

### Compositional generalization measurement (abstract-level)

| Source | Finding | Design consequence |
|---|---|---|
| Keysers et al. 2019, Measuring Compositional Generalization (arXiv 1912.09713) | Maximize compound divergence while keeping atom divergence small; accuracy falls as compound divergence rises | DEV composites (familiar atoms, new compounds) are the cleanest compositional test; held-out composites add atom novelty |
| Rule-generation compositionality estimation (arXiv 2604.27340, 2026) | Partition-based tests suffer from combination leakage | Composite tasks are built only from constituents of one split; DEV composites are withheld from every stream |
| Compositionality gap (Press et al., Findings of EMNLP 2023; not in this search, known reference) | Fraction of composed questions answered wrongly although both parts are answered correctly | Gap g = p_A·p_B − p_AB and P(fail composite \| solve both primitives) |

### Statistics for small agent evaluations (abstract-level)

| Source | Finding | Design consequence |
|---|---|---|
| Cross-Component Interference (arXiv 2605.05716, 2026) | Full 2⁵ factorial over scaffold components; the all-in system is suboptimal; exact Shapley values; 56% submodularity violations | Factorial arms for retained components (tree × programs), Shapley shares, interactions reported, not assumed additive |
| Deployment Decision Reliability (arXiv 2608.11323, 2026) | Agent main effect < 3% of variance; agent × task interaction 7–23%; reliability collapses on the hardest quartile | Report variance components and per-stratum results; paired designs on the same tasks |
| Agent Evaluation Reliability (arXiv 2610.00651, 2026) | Bayesian variance decomposition; more similar tasks cannot remove uncertainty from limited scaffold coverage | Claims are about this harness × Luna × Gson; no general harness ranking is claimed |
| Stochasticity in Agentic Evaluations (arXiv 2512.06710, 2025) | ICC separates task difficulty from agent inconsistency; converges by 8–16 trials on structured tasks | Report ICC per arm; three replicates per cell; recompute power from the pilot ICC |
| HiBayES (arXiv 2505.05602, 2025) | Hierarchical Bayesian GLMs for fewer than 20 data points per evaluation | Secondary hierarchical logistic model alongside permutation tests |
| Blum & Hardt 2015; Dwork et al. 2015 (already in the literature survey) | Adaptive reuse overfits a holdout | Pilot and confirmatory panels are disjoint; exposure is recorded per run |

## 3. Links to the project's existing literature

- [Literature survey §5.4](../../../docs/lit-survey-and-experimental-review.md): separate search gains from retained
  gains with equal-budget sampling and adaptation paused; §5.5 evaluator exposure and amortization.
- [Hypothesis map](../../research-hypothesis-map/hypothesis-map.md) H7 (minimal falsifier: develop on one stream, freeze,
  use on new tasks) and H8 (interaction `I = Y11 − Y10 − Y01 + Y00`; confounds: ceiling effects, root-trajectory
  similarity without correct sub-calls).
- [Claim audit](../../research-hypothesis-map/claim-audit.md) C17 and C33–C35: persistent records are not successful
  capabilities until independently evaluated.

## 4. Limits

- Only abstracts were read for the 2026 sources; their numbers are as reported and unverified.
- One `find` pass per query; the interactive agent was not used. Agent-specific compositional-evaluation work beyond
  GDPevo may exist.
- None of these sources has been added to `sources.md`; adding the ones the final report relies on is part of the
  write-up.
