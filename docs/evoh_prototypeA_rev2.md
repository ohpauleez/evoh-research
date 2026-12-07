# EvoH Prototype A, revision 2: composing Harness2, harness-cg and EvoHarness-RL, with a staged path to improving the improver

**Status:** analysis and design, 2026-12-03. This is a design input for planning. It is not an approved work item, an
experimental result or an implementation claim. The document is self-contained.

**Primary sources** (pinned, inspected 2026-11-29 to 2026-12-03):

- Harness2 — [paper](../references/papers/harness2-2610.14224v1.txt), [code](../references/projects/harness2/) at `6868817`.
- harness-cg — [paper](../references/papers/harness-cg-2611.28298v1.txt), [code](../references/projects/harness-cg/) at `5272afd`.
- EvoHarness-RL — [paper](../references/papers/evoharness-rl-2608.05446v2.txt), [code](../references/projects/EvoHarness-RL/) at `1c1e63a`.
- Prime Agent runtime — [code](../references/projects/prime-agent/) at `546aacf`. Used only as a candidate RLM runtime.
- Upstream `rlms` 0.1.3 — the wheel published on PyPI. Used only as a candidate RLM runtime.
- OpenCode v2.4.4 (installed; tag `v2.4.4`, released 2026-12-02) — CHANGELOG, V2 documentation and OpenAPI schema, read 2026-12-03.
- Project records — [`concept.md`](../concept.md), [`project.md`](../project.md) and [`work/`](../work/).

[Appendix A](#appendix-a-evidence-locators) lists file and line locators.

**Evidence labels**

| Label | Meaning |
| --- | --- |
| **[code]** | Verified in pinned source |
| **[paper]** | Author-reported |
| **[docs]** | Vendor documentation, changelog or API schema |
| **[project]** | Project records or local measurements |
| **[inference]** | This document's reasoning |
| **[qualify]** | Must be demonstrated in this project before the design relies on it |

## 0. Decisions and scope

| Decision (operator, 2026-12-03) | Consequence for this design |
| --- | --- |
| The first composition uses model-provider APIs; local models follow only if it proves useful. | All model weights are frozen in Prototype A. |
| Moving discoveries into local-model weights (Option C) is a later, separate work item. | §20 scopes it. Nothing in Prototype A depends on it. |
| Options A (executor side) and B (improver side) are both in the prototype. **B is the primary research contribution and the result the plan must reach.** | Every stage on the critical path (§17) leads to B. A negative result at a stage selects the default for later stages; it never stops the path to B. |
| Executor-side scope: signals on the critical path, workspace views in parallel. | Freshness-aware signal records are kernel work. B experiments use a stock executor, so all B arms share one executor. Executor-visible BPE-SE views and `rlm_query` form a parallel track that joins for the A×B study (§10). |
| Java signals: build and test; Error Prone, japicmp, Animal Sniffer, SpotBugs, Find-Security-Bugs; bytecode analyzers run in isolation; OpenJML; JFR; LLM judges. The harness may inject actions or dispatch subagents to raise signal quality. | §6 defines the signals, evidence classes and routing. |
| The agent interface may be explored: OpenCode, Pi or a custom agent. | OpenCode is the primary host. Pi is a comparison host after B. Improver components are custom Python (§14). |
| Every model call goes through OpenCode as a single gateway. | §12 specifies role sessions, exact-input control, record/replay and the ledger. |
| The knowledge store is shared with the daily memory tool, with separate scopes. | §11. The store core is built in Stage 0C. |
| OpenCode is pinned to **v2.4.4** (tag `v2.4.4`, commit `5b84793`). | The runtime qualified earlier in the project used 2.0.15, so everything must be requalified (§13). |
| The executor and worker subagents default to `github-copilot/gpt-6-luna#xhigh`. Every model role is configurable. Controlled B streams choose the executor variant by calibration. | §12.4 lists roles and defaults. Stage 1 selects the controlled-stream executor. |
| The RLM runtime may use upstream `rlms` and related libraries from harness-cg and the other harnesses; measured results decide. | §9.3 lists candidates. Stage 3a decides. |
| Task mining is approved: Gson and Jackson history, Defects4J, GitBug-Java and fault-injected tasks. | §7. |
| The held-out policy should be designed deliberately, with randomness where it helps. | §8: grouped, time-blocked, keyed-random and forward-evaluated, with a single-use final set. |
| Candidate harnesses may contain task-specific facts discovered by earlier runs. They are tagged separately, never promoted across tasks, and tested with a same-facts comparator. | §9.4 and §16.2. |
| Daily use: the operator asked for the best policy that keeps signals robust and leaves the harness free to evolve. | §18. The daily memory tool and signal capture start now. Champion, replay and promotion follow B evidence. |

**Out of scope for Prototype A**

- Weight training of any model, including GRPO reproduction.
- Automated synthesis of surrogate environments.
- Search over harness architectures (Option E).
- Plugin code written by harness editors.
- Any learner, editor, selector or controller reading validation or final-confirmation outcomes (§6.2).

## 1. Summary

### 1.1 Are the three approaches compatible?

**Yes, as a layered composition separated by timescale and governed by explicit contracts. No, if they are stacked
naively in one loop.**

- **They change different things.**
  - Harness2 edits harness artifacts around a frozen model and keeps an improver-facing library across tasks.
  - EvoHarness-RL learns when a policy should consult externalized state (belief, progress, experience), and evolves
    that experience between batches.
  - harness-cg trains weights inside a fixed programmatic harness, so each model call stays *locally in-distribution*
    (LID): every individual call sees input the model can handle reliably.
- **They meet in three places:** the text each model call sees, the action space, and persistent memory.
- **Each one's results assume the others' objects stay fixed.** That creates five conflicts (§3.4), each resolved here
  by a contract.

### 1.2 What survives with frozen API models

| System | What survives | What is lost |
| --- | --- | --- |
| Harness2 | Nearly all of it; it was designed for frozen models | — |
| EvoHarness-RL | The untrained scaffold ("EvoHarness-Base") and between-task bank consolidation | Learned, cost-aware coordination |
| harness-cg | The RLM scaffold, LM-program notes, reliability and similarity diagnostics | Trained decompositions and the learned compositional-generalization result |

Prototype A is therefore four things together:

- Harness2's two-level recursion.
- Two additional learners that work on explicit records and statistics: the B2 library manager and the B3 allocator.
- Two inference-time scaffolds.
- The other systems' principles applied inside Harness2's improver.

Claims are framed that way.

### 1.3 Where the composition pays off

Harness2's improver is itself an agent:

- It reads large amounts of execution evidence.
- It keeps a library that grows without management.
- It spends a fixed budget whether or not more search helps.

Those are exactly the problems harness-cg (per-call context management) and EvoHarness-RL (externalized state and
cost-aware coordination) address. The Harness2 authors list library management and adaptive recursion as their open
problems [paper, lines 1918–1927].

**Primary hypothesis (HB).** Apply harness-cg-inspired evidence analysis (B1), managed library knowledge (B2) and
cost-aware allocation (B3) to Harness2's improver. At matched budget, compared with the code-faithful Harness2 improver,
this should:

1. raise the quality–cost frontier of task-level recursion; and
2. raise the retained value of harness-level learning on later tasks.

HB refines project hypotheses H7, H3, H5, A4 and A5.

### 1.4 What makes B reachable and testable

Five design commitments:

1. **A mined task supply.** At least 150 validated Java tasks, target 200, calibrated to a difficulty band where
   harness edits can change outcomes (§7).
2. **B1 tested offline first.** It runs on a recorded corpus of recursion rounds, with ground truth from interventions
   (§9.2).
3. **B2 tested first as a fixed bank.** Library policies are compared over the same records, then confirmed in a
   closed-loop stream (§9.5).
4. **B3 learned from nested sequential logs.** One logged run per task yields outcomes for every stopping point (§9.6).
5. **A grouped, time-blocked, keyed-random held-out policy.**
   - Evaluation is forward in time.
   - Retrieval is "as of" the task's time.
   - Reuse of the validation set is limited.
   - A single-use final set and a prospective post-freeze set carry the confirmatory claim (§8).

Five evidence contracts keep the results interpretable:

- **Attribution.** An edit's effect is a hypothesis until an intervention tests it (§9.2).
- **Validation is selection.** A validation set used to choose configurations is part of adaptive selection. Only the
  final sets are confirmatory (§6.2).
- **Freshness.** Verification facts are bound to a source state and go stale after relevant edits (§6.4).
- **Faithful vs adapted.** Code-faithful Harness2 stays distinct from the project's adapted algorithm and accounting
  (§9.1).
- **Budget.** Budget limits are enforced by reservations in observable units, not by an after-the-fact ledger (§12.3).

**Scale.** The B programme needs roughly 7,800 executor runs and 7,000 improver sessions (§12.5). The cost of the
improver's author model and the executor's latency are the main levers. Stage 0A measures both.

## 2. What each system contributes

### 2.1 Comparison (verified against code)

| | Harness2 | harness-cg | EvoHarness-RL |
| --- | --- | --- | --- |
| Main adaptive object | Harness files per task (8 components), plus an improver-facing library | Root-call weights inside a fixed programmatic harness | Policy weights (SFT, then cost-aware GRPO); experience-bank contents |
| Kept frozen | Weights; the agent loop; stage prompts and decision rule **[paper]** | Harness prompts and code **[paper]** | Verbs, Belief/Plan code and prompts, parity-checked between training and evaluation **[code]** |
| Learning signal | LLM judgment of behavioral contrasts between re-runs of the same task; graders excluded **[code]** | Gold scorers, plus some LLM judges **[code]** | Simulator success, used for RL and for consolidation **[code]** |
| Timescale | Per task, then per stream (library) | Offline training | Per step; between batches; offline |
| Executor | OpenCode v1.14.18 or Codex CLI | RLM, CodeAct, Pi | Its own one-action-per-turn loop |
| Evidence domain | Office, web, legal and WorkBuddy code tasks | Read-only long-context QA; no repository editing | ALFWorld, WebShop, WebArena |
| Training compute | None | One 8×H100 node | 8–16×H200 |

### 2.2 Harness2: learning how to construct a task-specific agent

**Two updates** [paper §2; code]

- **Within a task:**
  - invariant (INV) and domain (DOM) editors propose harness edits;
  - candidates are probed by re-running the task;
  - a composer merges what helped;
  - a blind selector chooses a deliverable.
- **Across tasks:** a library keeps adopted harness trees, each with an `EXPERIENCE.md` lesson.
- **Every task starts from the base harness H0.** Accumulated experience guides how the next harness is *constructed*;
  it is not inherited directly. A repository-specific solution and a reusable lesson about how to work are different
  products.

**Task facts are part of the method.** Editors are told to write verified workspace facts into the harness: "WRITE THE
FACT ITSELF" (`core/prompts.py:296-313`). An improved attempt can therefore benefit from any of four sources:

- a better general workflow;
- a reusable domain procedure;
- task facts discovered by earlier runs;
- simply another stochastic run.

All four are useful in practice, but only the first two indicate transferable harness learning. This design tags facts
separately and adds a same-facts comparator (§9.4, §16.2).

**Library mechanics** [code]

- The whole domain directory is copied into every proposer and composer session (`core/context.py:160-165`).
- It is never placed where the executor runs (`core/prompts.py:320-322`).
- The selector and the reflector never see it.
- An entry, including its harness tree, is stored only if the reflector returns a cue, a lesson and evidence
  (`core/selection.py:495-505`; `core/library.py:120-121`).
- There is no ranking, no consolidation and no capacity management.

**Budget k is part of identity** [code]

- k ≥ 1 is enforced (`core/schedule.py:641-642`), so the released code has no library-only refinement mode.
- k appears in:
  - the library root (`cli/_common.py:75-88`);
  - pool labels;
  - sequential-mode prompts (`core/recursion.py:500-507`);
  - the ledger identity: 4k executor rollouts and 3k improvement stages.

**Selection and accounting** [code]

- The final pool contains only composed finals (`core/selection.py:93-111`). The paper's printed selector prompt
  describes a mixed pool that includes unmodified runs (`core/prompts.py:66-83`; paper lines 2324–2327).
- The selector and reflector are outside the ledger.
- Executor cost is never recorded: `RunView.cost_usd` is never set (`core/spec.py:185-186`).

**Host coupling** [code]

- **Executor delivery appends** to the stock prompt, through a workspace `AGENTS.md` (JobBench, LAB) or a template
  (WorkBuddy). The `harness.yaml` manifest is read by no code.
- **The improver runs its own OpenCode.** It starts a separately pinned V1 OpenCode from source: `core/proposer.py`
  `_opencode` writes an `opencode.json` step cap and runs `bun run … opencode run`.
- A port therefore needs **two** host adapters: one for the executor, one for improver sessions.

**Results that bound expectations** [paper]

- **Ablations at k=1 (Table 3).**

  | Variant | WB | JB |
  | --- | --- | --- |
  | Full | 77.5 | 36.0 |
  | Without library | 74.4 | 34.2 |
  | Without scoping | 74.6 | 32.3 |
  | Without composition | 75.9 | 34.1 |

  Standard deviations reach 4.5 across three runs.
- **Component removal (Table 6).** Removing skills cost 5.3 points and removing scripts 3.7. These are removal effects
  inside a composed harness, not additive component values.
- **Editing without execution (Fig. 7).**
  - Without a library it *hurts*: Code 73.4 → 63.2, Web 69.9 → 65.0.
  - A k=1 library roughly restores the base (73.8 / 72.6 / 77.5).
  - Only a k=5 library adds gains: +0.9 / +4.4 / +5.1.
- **Same-model editors** improve all five executor models tested (lines 691–695).
- **Regressions** include a blind selector choosing weaker candidates, and a shared wrong premise spreading to every
  candidate (lines 1518–1592).

### 2.3 harness-cg: reducing the generalization burden of each call

**Central idea.** A harness can solve an unfamiliar global task by composing local computations its models perform
reliably. Two conditions must both hold [paper App. D.2]:

- the root's actions on the new task match learned ones; and
- the delegated sub-calls still succeed.

Trajectory similarity alone is not sufficient: one Pi run scored 0.92 similarity and 0 reward.

**Mechanisms**

- Context offloading into program variables.
- Programmatic computation: filtering, joins, counting.
- Programmatic delegation of semantic sub-tasks to isolated calls.

**Implementation limits** [code]

- **History.** The root's own history is append-only (`src/rlm_train/env.py:349-350`).
- **Depth.** Sub-calls are depth one (`src/rlm_train/worker.py:153-158`).
- **One policy.** Root and sub-calls share one served policy [paper line 1155], so harness-cg makes no recommendation
  about using a cheaper sub-call model.
- **Budget.** The sub-call budget is check-then-dispatch, and only successful calls are counted
  (`src/rlm_train/proxy.py:171-206`). It is not a hard cap under concurrency.
- **No tool plugins.** The training environment has no tool-plugin mechanism (`src/rlm_train/prompts.py:144`).

**Results that call for caution** [paper]

- **RL on short tasks** transferred modestly: +2.4 for the 27B model, with regressions.
- **Targeted surrogate SFT** produced the large gain: RLM-27B rose from 46.1 to 58.5, and turns fell from 18.4 to 6.5.
  - The surrogate environments were designed by Opus 5.5 in Claude Code.
  - Fake sub-calls appear in 3 of 8.
  - Teacher traces came from base Qwen3.8-27B with hints that were stripped before training.
- **Tail recursion.**
  - Prompting a solver to use it *hurt*: full-chain solve fell from 55.2 to 47.2.
  - Targeted SFT helped: 77.5.
  - The chain gate uses the gold scorer at evaluation (`experiments/sec4.3_recursion_composition/gated_chain.py:41-50`),
    so this shows composition over *supplied* task boundaries.
- **HarnessTax.** The paper cites HarnessTax: task-specific harness designs make negligible differences for coding
  agents (lines 156–158). B's evaluation therefore includes comparators capable of showing "no effect" (§16.2).

**What Prototype A imports**

- The programmatic decomposition architecture.
- Bounded local call contracts.
- LM-program notes.
- Reliability diagnostics.
- Separating root orchestration from delegated semantic work.

It does not reproduce surrogate training or the learned generalization result. B1 is therefore a
**harness-cg-inspired** evidence analyzer, and LID is a hypothesis it tests.

### 2.4 EvoHarness-RL: the boundary between internal and external work

**BPE workspace**

| Part | Holds | Lifetime |
| --- | --- | --- |
| Belief | Episode observations | Episode |
| Progress | Subgoals and status | Episode |
| Experience | Reusable knowledge | Across episodes |

The policy reaches it through `track`, `commit`, `recall` and `note`. SFT teaches the policy to use the interface;
cost-aware RL changes *when* it does.

**What the frozen-model evidence shows, and does not**

- **Frontier-model gains** (+6.2 Opus 4.6, +9.6 GLM-5, +11.6 GPT-5, averaged over four metrics) combine an always-on
  scaffold with a bank that evolves online from the *labelled* outcomes of earlier evaluation episodes [paper App. K].
  They do not isolate the state panels.
- **Base models ignore the selective interface.** Qwen3-8B placed in the adaptive interface "invokes harness actions
  only sparsely" [paper App. B.4].
- **Released WebArena collection notes** (an SFT-collection module; the model is not named) [code,
  `prompt_scalinginter.py:117-129,215-227`]:
  - only 3.6% of 417 episodes used any tool (17 calls);
  - triggers that required self-assessment ("STUCK", "SUBGOAL DONE") never fired;
  - positional triggers ("FIRST turn: commit") fired reliably;
  - success fell from 40% to 20% as calls per episode rose from 1.3 to 2.7.
- **RL-trained Qwen3-8B, adaptive (`inline` mode) vs always-on:**

  | Split | Adaptive | Always-on |
  | --- | --- | --- |
  | Seen | 95.0 | 88.6 |
  | Unseen | 94.8 | 90.3 |

  These are separately trained policies, one run each.
- **Evolving vs frozen bank:**

  | Bank | Seen | Unseen |
  | --- | --- | --- |
  | Evolving | 95.0 | 94.8 |
  | Frozen (SFT-initialized) | 93.6 | 86.6 |

- **WebArena 26.0** is the best of three seeds (mean 22.7 ± 2.5).
- **Context regime.** ALFWorld and WebShop rebuild the prompt every turn, so state replaces history. WebArena
  accumulates history, as OpenCode does.

**Semantics not to port as-is** [code]

- `commit` marks every open subgoal complete before adding the new one (`evoharness/plan.py:54-61`).
- `recall` increments usage counters, and deletion is vetoed by usage (`evoharness/experience.py:181-184,373-374`).
  Mere exposure can therefore protect an entry.
- Path A's consolidation evidence is action strings without observations.
- Path B's Beta "value" averages episode outcomes credited to retrieved skills. It measures association, not causal
  contribution.
- Path B's deletion veto compares that value (≤ 1) against a threshold of 3, so it never fires (`skill_reflection.py:304`
  with `delete_veto_value=3` in the training script).
- Path B hard-prunes deprecated skills that have zero successes (`web_skills_memory.py:849-857`).
- Path B's count decay stalls at ≤ 4 (`web_skills_memory.py:792-799`).
- No bank entry carries provenance.
- **Reward.** Efficiency is step count, paid only on success. The diversity term defaults to `verb_ratio` over all verbs.
- **Released code vs paper.** The ALFWorld evaluation uses 70 steps without charging meta-actions, and the prompts
  prescribe call cadence. Both affect how the paper's numbers can be compared.

**What Prototype A imports**

- A compact, explicit workspace around a frozen executor (parallel track).
- The consolidation *vocabulary*: add, update, merge, archive, skip.
- The cost-sensitive question, applied at the task level.

B3 is a new controller problem, not reuse of the trained policy.

### 2.5 Gaps that another system fills

| Gap | Filled by |
| --- | --- |
| Harness2 has no executor-side persistent memory. | EvoHarness Experience, admitted through consolidation (parallel track) |
| Harness2's library is unmanaged (authors' future work). | Consolidation operations, ranked as-of retrieval, provenance (B2) |
| Harness2's recursion budget is fixed (authors' future work). | Cost-aware allocation at the task level (B3) |
| Harness2's improver reads long traces by browsing files. | harness-cg-style programmatic evidence analysis (B1) |
| EvoHarness coordination for frozen models relies on hand-written cadence. | Harness2 can evolve coordination policy against evidence (parallel track) |
| EvoHarness and harness-cg need verified labels. | Java signals and hidden reference tests, routed by evidence class (§6) |

## 3. Compatibility analysis

### 3.1 The levels: what each system controls in one model call

Every model call's input has three parts that can grow. Each system manages one of them **[inference]**:

| Part of the input | Grows with | Managed by | Mechanism |
| --- | --- | --- | --- |
| Scaffolding: instructions, guardrails, memory, tool guidance, loaded skills | Harness evolution | Harness2 *grows* it | Always-on text plus on-demand skills |
| Interaction history and working state | Episode length | EvoHarness *bounds* it | State views replace raw history in per-turn mode |
| Task context: files, logs, traces | Input size | harness-cg *offloads* it | Context in program variables; sub-calls see slices |

None covers all three parts:

- the RLM leaves root history unbounded;
- EvoHarness does not offload large inputs;
- Harness2 adds scaffolding.

The composed harness therefore needs **one per-call budget across all three parts**. That budget is a parallel-track
deliverable (policy C12, §10.4), because B experiments keep the executor stock.

### 3.2 Where knowledge lives, and how it moves

| System | Moves knowledge from | To |
| --- | --- | --- |
| Harness2 | Model reasoning | Artifacts (skills, scripts) |
| Harness2 | One task's adopted harness | Improver library |
| EvoHarness | Episodes | Experience bank |
| EvoHarness | Workspace use | Weights (training) |
| harness-cg | Scripted LM programs | Root-call weights (training) |

Prototype A works with per-call context, episode state, and persistent artifacts and records. Weights are Option C.

This matches the OaK framing in [`concept.md`](../concept.md):

- skills, scripts and subagents behave like options;
- Belief and Progress are descriptive knowledge state.

Becoming *predictive* knowledge would need a predictor trained on the records this prototype collects (§20).

### 3.3 Integration seams

| Seam | Allows | Evidence |
| --- | --- | --- |
| Harness2 `Substrate` protocol (`surface`, `materialise`, `execute`, `read_trajectory`) | A new executor host | `harness2/substrate/base.py:47-80` **[code]** |
| Harness2 `Proposer.call(mission, context_dir, label, harvest=...)`; `run_task(selector_prop=...)` | Replacing the improver-session transport and the selector | `core/proposer.py:80-200`; `core/schedule.py:619-633` **[code]** |
| EvoHarness `Workspace.invoke(action, well_formed)`: string in, string out, no LLM in path A | Porting verb semantics (rewritten, §10.2) | `evoharness/workspace.py:84-103` **[code]** |
| harness-cg REPL worker plus HTTP sub-call proxy; upstream `rlm.RLM(..., custom_tools=...)` | An RLM runtime behind the gateway | `src/rlm_train/{worker,proxy}.py`; `run_gated.py:88-113` **[code]** |
| OpenCode v2.4.4 server plugins: tools, `context` / `compaction` / `generate` hooks, `http.request` / `http.response` hooks, plugin RPC, events, permission `evaluate` hook | Hosting capture, gateway, record/replay and executor extensions without forking OpenCode | V2 docs and CHANGELOG **[docs]**; **[qualify]** (§13) |

### 3.4 The five conflicts and their resolutions

| # | Conflict | Evidence | Resolution | Residual risk |
| --- | --- | --- | --- | --- |
| 1 | **Two-way stationarity.** Harness2 assumes a fixed executor; EvoHarness and harness-cg assume a fixed harness. | Harness2 refuses to resume after a model change (`cli/run_sweep.py:209-235`). EvoHarness parity-checks prompts. | Frozen weights. A complete execution identity frozen per experiment block (§5.2). Epoch stamps on stored knowledge. LID drift telemetry (§9.7). | Option C reopens this. |
| 2 | **Different learning signals.** Harness2 uses no labels; the other two need verified outcomes. | EvoHarness consolidation uses success labels. The harness-cg chain gate uses the gold scorer at evaluation. | Evidence classes with a routing matrix (§6.2). A label-free arm is kept as a factor (§16.3). | Development signals can be overfitted; validation-reuse limits and final sets bound this. |
| 3 | **Only one main loop.** OpenCode, the RLM REPL and EvoHarness's turn loop cannot all be in charge. | Harness2 treats the agent loop as frozen infrastructure; the RLM training environment has no tool hook. | OpenCode hosts the executor. Improver components run in Python. The RLM is a tool or analysis component, never the host loop. | Host-specific behavior. Pi comparison after B (§14). |
| 4 | **The best context policy depends on training state.** | Always-on helped frozen frontier models (confounded with online bank evolution); the adaptive interface helped only the RL-trained policy; frozen models rarely call optional tools. | B experiments keep the executor stock. The parallel track tests visibility modes against plain structured summaries. A per-call budget caps scaffolding growth. | The right default for Copilot-served models is unknown (RQ-A1). |
| 5 | **Persistence semantics differ.** Harness2 discards executor writes; EvoHarness keeps executor notes. | `core/prompts.py:320-322`; `experience.py:224-233`. | One store with separate executor and improver scopes. Notes are candidates until admitted. Revisions are append-only. Loop guards (§11). | Admission rules may be too strict or too loose; planted controls test both. |

**Shared assumptions**

- **Resettable tasks.** All three need tasks that can be re-run from a clean start. The project's sandbox provides fresh
  workspaces from canonical starts.
- **No Java evidence.** None of the three has evidence on editing a Java repository, so every transfer to Java is an
  empirical question.

### 3.5 Verdict

- **Compatible** as layers separated by timescale, under the contracts above.
- **Incompatible** if stacked in the same loop at the same time.
- **The deepest synergy is at the improver.** It is a long-context reader making cost-sensitive decisions, which is where
  harness-cg's and EvoHarness's principles apply most directly, and where Harness2's authors report open problems.

## 4. Composition options

| Option | Shape | Decision |
| --- | --- | --- |
| A. Executor-side runtime | BPE-SE views, `rlm_query`, editable coordination, signal, notes and budget policies around a frozen executor | **Parallel track.** Freshness-aware signal records are on the critical path; executor-visible views join at Stage 7 (§10). |
| B. Improve the improver | B1 evidence analyzer, B2 managed library, B3 allocation | **Critical path; primary contribution** (§9) |
| C. Move discoveries into weights | Program notes, then surrogate tasks, then LoRA SFT and optional cost-aware RL | **Later work item** (§20.1) |
| D. LID as a contract between layers | Per-call input composition, trajectory similarity, sub-call reliability | **Instrumentation** (§9.7) |
| E. Search over harness architectures | Archive-based search over loop type, visibility and recursion depth | **Deferred** (§20) |

## 5. Architecture

### 5.1 A fixed kernel with three adaptation loops

```text
                     Between-task adaptation
        ┌──────────────────────────────────────────────┐
        │ Validate and consolidate evidence (B2)       │
        │ Update allocation statistics (B3)            │
        └──────────────────────┬───────────────────────┘
                               │ frozen store snapshot
                               ▼
                      Task-level experiment
        ┌──────────────────────────────────────────────┐
        │ Analyze (B1) → propose → probe → compose     │
        │            → select → reflect                │
        └──────────────────────┬───────────────────────┘
                               │ candidate harness
                               ▼
                           Execution
        ┌──────────────────────────────────────────────┐
        │ OpenCode executor (stock H0 for B studies)   │
        │ Fixed assessment, signal and accounting      │
        │ kernel                                       │
        └──────────────────────────────────────────────┘
```

**What the kernel holds.** The kernel is deterministic and versioned. It contains:

- task snapshots and execution;
- the model-call gateway;
- budget reservations;
- event and artifact identities;
- the fixed assessment protocol and signal production;
- evidence routing;
- store transactions;
- candidate validation.

**What adapts.** Only three things:

- the harness artifacts an editor writes;
- store contents admitted between tasks;
- allocation statistics.

**Roles**

| Component | Responsibility |
| --- | --- |
| Harness2 | Generates and tests interventions |
| harness-cg-inspired analysis | Makes the evidence tractable |
| B2 | Preserves and ranks what was learned |
| B3 | Decides when more computation is worth it |
| BPE-SE (parallel track) | Exposes current state and admitted experience to the executor |

```mermaid
flowchart TB
  subgraph GW[Gateway: private OpenCode v2.4.4 service]
    LEDGER[(Ledger and reservations)]
    RR[Record and replay]
  end
  subgraph EX[Execution]
    AGENT[Executor session, stock H0 plus edited harness files] --> CAP[Observe-only evoh plugin]
  end
  subgraph SG[Evidence]
    T0[T0 assessment protocol: build, tests, differential analyzers]
    T1[T1 harness signals: generated tests, reviewer, judges]
    REF[Hidden reference tests]
  end
  subgraph IM[Improvement plane, Python]
    ALLOC[B3 allocation] --> REC[Propose, probe, compose, select]
    REC --> READER[B1 evidence analyzer]
    READER --> REC
    REC --> REFL[Reflect]
    REFL --> CONS[B2 consolidation]
  end
  subgraph KN[Shared store]
    KI[evoh/improve scope]
    KR[records, signals, runs]
  end
  EX --> SG
  CAP --> KR
  SG --> KR
  KR --> READER
  CONS --> KI
  KI --> REC
  REF -->|D class, between tasks, DEV only| CONS
  REF -->|V and F classes| EVAL[Validation gates and final reports]
  EX -.model calls.-> GW
  IM -.model calls.-> GW
```

### 5.2 Execution identity

An experiment block freezes the complete execution identity. A model ID alone is insufficient.

| Element | Recorded as |
| --- | --- |
| Host | OpenCode version and binary hash; plugin versions, exact or local path, never a version range |
| Models | Resolved role map: provider, model, variant |
| Effective prompts and tools | Hash of the recorded request scaffolding (system parts, tool schemas) from the `http.request` capture |
| Context policy | Compaction settings, including `compaction.background`, and step and time caps |
| Store | Snapshot identifier |
| Assessment | Protocol version: commands, analyzer versions and rule sets |
| Environment | JDK, Maven, build cache and sandbox recipe hashes |
| Task | Start-state identity |

Provider aliases do not guarantee an immutable remote model revision. Record what can be observed (response model
fields and headers) and treat a change as a possible epoch boundary.

### 5.3 Timescale contract

| Loop | Boundary | May change | Learns from |
| --- | --- | --- | --- |
| Per call | Each model request | The outgoing request only | — |
| Per step | Each tool call | Episode state (parallel track) | T0 events |
| Per attempt | End of an executor run | One revise round, if the work policy requests it | T0 |
| Per task | End of recursion | The adopted harness for this task; the deliverable | T0, T1 |
| Between tasks | After a task completes | Admitted store revisions; allocation statistics | T0, T1, and D for DEV tasks |
| Block | Declared by protocol | Execution identity (new epoch) | — |

**Rules**

1. A slower loop changes what a faster loop sees only at its own boundary.
2. During a task, **store contents** are frozen as a snapshot. Retrieval queries may still change as work proceeds,
   both the executor's `recall` and the improver's per-stage retrieval, but they read the same snapshot.
3. Consolidation and allocation updates run only between tasks (property P7).
4. Validation (V) and final-confirmation (F) outcomes never enter any learning loop (property P1).
5. A change to the execution identity opens a new epoch. Older entries stay readable but are marked unvalidated for the
   new epoch until re-checked.

### 5.4 Evidence-bound records

A small set of record types supports the whole prototype. Every record carries the common envelope from §11.2.

| Record | Holds |
| --- | --- |
| `TaskManifest` | Task identity, group, block, split, start state, frozen conditions (execution identity, store snapshot, assessment protocol), budget |
| `RunRecord` | One execution: harness version, source fingerprints, events with stable IDs, artifacts, calls, cost |
| `SignalRecord` | One verification result: producer and version, command and configuration, source and dependency fingerprint, coverage, outcome, freshness status, raw-log pointer, evidence class |
| `InterventionRecord` | One intended change: component, diff, editor, task-fact or procedure tag |
| `ContrastReport` | B1 output: observations, mechanism hypotheses, outcome associations, intervention evidence, contradictions, coverage, status (§9.2) |
| `TaskFact` | A discovered fact about a workspace state, valid only for its source state; never promoted across tasks |
| `LessonRevision` | Applicability, procedure, evidence channels, uncertainty, lineage, bitemporal times |
| `SelectionRecord` | Pool, eligible artifacts, chosen artifact, decision evidence |

The key chain is:

```text
lesson → intervention → actual execution → source-bound observations
```

An admitted lesson must trace through that chain to recorded events and signals.

### 5.5 Lifecycle of one controlled task (adapted path)

1. **Freeze** task conditions: execution identity, store snapshot, assessment protocol and budget. Reserve budget for
   the maximum allowed path (§12.3).
2. **Run the incumbent twice** (b = 2 base runs) from the same start state, with the stock or current base harness.
3. **Produce T0 evidence** with the fixed assessment protocol.
4. **Analyze** the base runs (B1) into a `ContrastReport`.
5. **Allocation decision (B3):** accept, or start a round. Optional library-only preparation is an explicitly costed
   transition, never a default (§9.6).
6. **Round t:** INV and DOM editors propose; probes re-run the task from the same start; analysis; composition; the
   composed checkpoint `c_t` runs. Then return to step 5 for the next decision.
7. **Select** among the eligible artifacts: the exact incumbent deliverables and the checkpoints `c_1…c_t`. Mandatory T0
   gates act as filters before the model's choice.
8. **Reflect** into lesson candidates and edit-outcome rows. Task facts stay attached to the task.
9. **Between tasks:**
   - validate and consolidate (B2);
   - for DEV groups, add the D-class reference outcome to records and allocation labels;
   - update allocation statistics (B3).

For logged corpus runs (Stages 2, 4b and 5), step 5 always continues to `R_max`, so every stopping point is observed
(§9.6). The code-faithful path keeps Harness2's fixed schedule and 4k/3k accounting (§9.1).

## 6. Evidence and signals

### 6.1 Signal catalog

| Signal | Producer | Determinism | Cost | Class | Main uses | Known risks |
| --- | --- | --- | --- | --- | --- | --- |
| Compile + Error Prone | Project build where configured (Gson's normal build); otherwise an isolated `javac -Xplugin:ErrorProne` pass | Deterministic | Low–medium | T0 | Assessment, selection filter, records | Pre-existing warnings unless differential |
| Visible or affected tests | Task package or repository suite | Mostly deterministic | Medium | T0 | Assessment, selection filter | Overfitting to visible tests; flakes |
| japicmp, Roseau | Gson CI workflows only, not normal builds **[project]**; harness runs them in isolation on base and candidate jars | Deterministic | Low | T0 (harness-added) | API and binary compatibility | Intentional breaks need declaration |
| Animal Sniffer | Configured in Gson and Jackson but invoked explicitly or in CI **[project]**; harness runs it in isolation | Deterministic | Low | T0 (harness-added) | Platform API compatibility | Signature choice |
| SpotBugs + Find-Security-Bugs | Isolated, on compiled classes; not configured in either project | Deterministic at fixed version and effort | Medium | T0 (harness-added) | New bug-pattern and security findings on changed classes | False positives; severity calibration |
| Bytecode analyzers | `jdeps`, `javap` signature diffs, optional ASM or forbidden-API checks, in isolation | Deterministic | Low–medium | T0/T1 | Dependency and API drift; a second view when source tools fail | Advisory until calibrated |
| PIT mutation on changed lines | Isolated | Deterministic at fixed seed and version | High | T1 | Test adequacy; generated-test validity | Cost; equivalent mutants |
| OpenJML ESC (RAC where it works) | VEK and JML tasks | Mostly deterministic; solver timeouts | High | T0 | Proof obligations | Timeouts are inconclusive; specification weakening |
| JFR + JMH | Profiling worker with pinned flags and repetitions | Noisy | High | T0/T1 | Optimization fitness | Workload drift, JVM variance |
| Harness-generated tests | `test-writer` worker | Stochastic generation; deterministic execution | Medium | T1 | Contrast evidence | Weak or wrong tests unless validity checks pass |
| Cross-family review | `reviewer` worker | Stochastic | Medium | T1 | Contrast evidence, revise trigger | Correlated errors |
| Judge panel | Blinded packets, three model families ([judging protocol](../work/pilot-runtime-qualification/judging.md)) | Stochastic | Medium–high | T1 | Diagnostics, tie-breaks, audits | Totals saturated at 18–20/20 on pilot tasks **[project]**; value is in findings |
| Process statistics | Ledger and events | Deterministic | Free | T0 | Allocation features, cost | — |
| Hidden reference tests | Removed from the task workspace; run by the evaluator | Mostly deterministic | Medium | D, V or F by split | Outcome labels and evaluation | Flakes; exposure |
| Operator outcomes (daily use, Stage 7) | Acceptance, follow-up edits, reverts, CI | Deterministic once settled | Free but delayed | H | Labels after settlement | Sparse; reflects style as well as correctness |

### 6.2 Evidence classes and routing

| Class | What | Who may consume it |
| --- | --- | --- |
| **T0** | The fixed assessment protocol, and checks the executor itself runs | Executor during its attempt; everything downstream |
| **T1** | Harness-computed signals around runs | Improver stages and learners. Never the executor during the attempt being judged. May inform later rounds of the same task. |
| **D** | Hidden reference outcome of a **DEV** group | Between-task learners, after that task's selection is committed. Never within the task's own recursion, and never as an allocation *feature*. |
| **H** | Settled operator outcome (daily use, Stage 7) | Routed like D |
| **V** | Hidden reference outcome of a **HOLDOUT** group | Declared decision gates only: choosing defaults between stages, promotion decisions. Exposure is counted and limited (§8.3). This is adaptive selection evidence, not confirmation. |
| **F** | Outcome on **VAULT** groups and the prospective set | Final reports only, single use |

| Consumer | T0 | T1 | D / H | V | F |
| --- | --- | --- | --- | --- | --- |
| Executor during an attempt | yes | no | no | no | no |
| Revise round | yes | no | no | no | no |
| B1 analyzer, proposers, composers | yes | yes | only through admitted store records | no | no |
| Selector | yes | yes | no | no | no |
| Reflector and lesson admission | yes | yes | yes, for the finished DEV task | no | no |
| Consolidation and value channels | yes | yes | yes | no | no |
| B3 features | yes | yes | no | no | no |
| B3 training labels | yes | yes | yes | no | no |
| Signal calibration | yes | yes | yes | no | no |
| Decision gates (stage defaults, promotion) | summaries | summaries | summaries | yes, exposure counted | no |
| Final reports | yes | yes | yes | yes | yes |

**Label-free arm.** Composer and selector see only trajectories and deliverables, as in Harness2, and consolidation uses
no D. Comparing it with T0-grounded improvement tests project hypotheses A5 and E8 (§16.3).

### 6.3 Fixed assessment protocol vs editable work policy

Matched probe conditions conflict with letting candidates evolve how they verify. Two contracts resolve this.

1. **Fixed assessment protocol** (kernel; versioned; never editable by candidates).
   - After every run, the kernel runs the same assessment:
     - build, with Error Prone where configured;
     - visible or affected tests;
     - the declared differential analyzers;
     - OpenJML for JML tasks;
     - JMH for optimization tasks.
   - It defines the T0 outcomes used for comparison, selection filters and allocation reward.
2. **Editable work policy** (candidate harness content).
   - It covers which extra checks the executor runs *during* its attempt, and when, and how it revises.
   - Its cost is charged to the candidate.
   - Candidates may add checks. They cannot change the assessment protocol.

**Optional T1 purchases** by the allocator affect decisions only. Reward is computed from the fixed protocol and D
labels, so buying a different signal cannot change measured quality without changing the deliverable.

### 6.4 Signal records: freshness, differential analysis and quality control

**Freshness.** A verification fact describes one source state, not the workspace forever. Every `SignalRecord` carries:

- a source and dependency fingerprint;
- command, configuration and producer identity;
- coverage;
- an outcome;
- a status: `not_run | running | passed | failed | inconclusive | stale`.

Rules:

- A relevant edit makes earlier results `stale`.
- A timeout or solver limit is `inconclusive`, not `failed`.
- Partial test coverage is not a module-wide pass.
- Property P14 checks that nothing reports a stale result as current.

**Differential analysis.** Real repositories carry existing findings, so analyzer signals count only what changed
relative to the base commit:

- new, resolved and moved findings;
- matched by rule, class or method signature and a normalized location, not by line number alone;
- with baselines cached per base commit and analyzer version.

**Isolated analyzers.** Analyzers that a project does not run in its normal build execute in the harness sandbox on
compiled classes or jars. Project build files are never edited. Results are tagged:

- `project-configured` — may be a mandatory filter;
- `harness-added` — advisory until calibrated.

Tool versions are pinned per epoch.

**Flake separation.** A test failing on a candidate is re-run on the base commit, to separate pre-existing or flaky
failures from regressions. Flake-prone signals are repeated and their variance recorded.

**Calibration.** Agreement between T0/T1 verdicts and **D-class** reference outcomes is tracked on DEV tasks. Weights
used by B3 rewards or B2 ranking are frozen per protocol before a stream starts. They are never fitted to V or F.

**Anti-gaming**

- Edits to tests, build files or specifications are flagged, and blocked where the task forbids them.
- Mandatory assessment cannot be removed.
- Judges receive blinded packets.
- A judge/mechanical disagreement triggers review, never an automatic flip
  ([anomaly policy](../work/concurrency-grader-audit/daily-memory-handoff.md)).

### 6.5 Injected actions and signal workers

The kernel dispatches signal workers *around* runs, never inside the executor's context:

| Worker | Produces |
| --- | --- |
| `test-writer` | Reproduction or preservation tests |
| `spec-checker` | OpenJML runs and specification-weakening checks |
| `perf-profiler` | JFR/JMH with pinned flags and repetitions |
| `analyzer-runner` | Isolated analyzers and bytecode checks; makes no model calls |
| `reviewer` | A cross-family review |

**Generated tests are used only if they pass validity checks:**

- they compile;
- for a bug task, they fail on the base and pass on the candidate;
- for a preservation test, they pass on the base;
- they kill at least one targeted mutant.

Failing tests are recorded but not used. Every candidate in a round receives the same assessment protocol and the same
purchased T1 signals (property P2).

## 7. Task supply

### 7.1 Why mining is needed

Current controlled supply **[project]**:

- 11 calibrated slots (G01–G08, J01, J02, J04), each with an easy and a hard presentation. J03 is excluded.
- Two Defects4J bugs qualified on JDK 21.
- The VEK and optimization-task gates are still open.

That is too few for B2 and B3. Harness2's library ablation moved scores by 1.8–3.1 points, with standard deviations up
to 4.5 over three shuffled streams of whole benchmarks **[paper]**.

There is also a ceiling problem. In the pilot, all six smoke cells were solved in 21–63 seconds with 6–18 steps, and
judge totals saturated **[project]**. Harness edits can only change outcomes on tasks where the stock executor sometimes
fails or works hard.

### 7.2 Sources

| Source | Candidates | Notes |
| --- | --- | --- |
| Gson history (pinned head 2026-11-28) | 621 non-merge commits changing both `src/main/java` and `src/test/java`; 82 since 2024-01-01 **[project]** | Same repository as the daily anchor. Recent commits build most easily on JDK 21. |
| Jackson-core history (pinned head 2026-11-07) | 820 such commits; 176 since 2024-01-01 **[project]** | 2.x and 3.x lines need cherry-pick grouping (§8.3) |
| Defects4J | Gson 18, JacksonCore 26, JacksonDatabind 110, JacksonXml 6 active bugs **[project]** | Two qualified on JDK 21 so far; old bugs may yield modestly. JacksonDatabind is a cross-repository transfer stratum. |
| GitBug-Java and similar | **[qualify]** counts, licenses, JDK and offline-build fit | Different repositories: transfer stratum |
| PIT mutation pools (Gson, Jackson) | Already produced | Need semantic and triviality filtering |
| Fault-injected tasks | Unbounded | See §7.5 |

### 7.3 Validation pipeline

1. **Filter.** Keep candidates where:
   - the change touches both production code and tests;
   - the reference tests fail on the parent and pass on the commit, offline on JDK 21 with the pinned toolchain;
   - the diff fits declared size bounds;
   - it is not formatting-only, a dependency bump or build-only.
2. **Flake check.** Run the reference tests three times in each state.
3. **Presentation.**
   - *Easy:* a localized brief.
   - *Hard:* a symptom-only brief from failing-test output and redacted issue text.

   The brief writer never sees the fix diff. Reference tests are removed from the workspace and become hidden checks.
4. **Semantic review.** Review a sample per source, as the project's PIT curation already requires.

### 7.4 Calibration and the controlled-stream executor

The daily default executor is Luna/xhigh. Controlled B streams use the variant that leaves headroom at acceptable
latency:

1. **All validated tasks:** two stock runs each with `gpt-6-luna#medium`.
2. **A stratified calibration subset** (about 40 tasks): two stock runs with `gpt-6-luna#xhigh` as well.
3. **Bands** from the runs:
   - *trivial* — both pass quickly;
   - *band* — mixed outcomes, or a pass with high effort;
   - *hard* — both fail.
4. **Choose** the variant with the larger band-plus-hard share at a per-run latency the budget supports (§12.5).
   - Record the choice in the protocol.
   - Re-band the remaining tasks with the chosen variant if it differs.

The comparison is descriptive and small. Large effort differences have been seen before (one JML1 run: Luna/medium
1,615 s and 40 steps against Sol/high 160 s and 8 steps **[project]**), so latency is measured, not assumed.

### 7.5 Targets, strata and fault-injected tasks

- **Size:** at least 150 validated tasks; target 200. At least 60% in the band or hard strata.
- **Yield** **[inference]:** expect 20–40% of mined candidates to validate. Mining recent history first (258 candidates
  since 2024) should reach the minimum.
- **Strata:**
  - repository × presentation × band × source;
  - commit year, as a contamination stratum: Copilot model knowledge cutoffs are unknown;
  - a transfer stratum (JacksonDatabind, GitBug-Java).
- **Fault-injected tasks** (SWE-smith-style):
  - model-synthesized plausible bugs, validated by existing tests, plus reverse-applied fixes on newer code;
  - the generator's model family is recorded and should differ from the executor's, because a model may find its own
    family's injected bugs easier to recognize;
  - reported as a separate stratum;
  - they also serve as practice tasks (§20.3).

## 8. Held-out policy

### 8.1 Threats

| ID | Threat | Example |
| --- | --- | --- |
| L1 | Future knowledge | A lesson written from a March task names the method a January held-out task must repair |
| L2 | Duplicates | A Jackson 2.x fix and its 3.x cherry-pick land in different splits |
| L3 | Selection bias | Easy or memorable tasks end up held out |
| L4 | Targeting and adaptive reuse | Many small decisions overfit the held-out set even with hidden labels ([literature survey](lit-survey-and-experimental-review.md): Blum and Hardt; Dwork et al.) |
| L5 | Period confounding | A "last 20%" split also measures that period's task mix |
| L6 | Pretraining contamination | Old Gson fixes are public |
| L7 | Small N | About 40 held-out groups give wide intervals |

### 8.2 Why neither simple strategy works

- **A random task-level split** handles L3 and L4, but leaks L1 and L2.
- **A purely chronological split** handles L1, but keeps L2 and L5. It is predictable (weakening L4) and gives only one
  evaluation point, with no learning curve.

### 8.3 Design: grouped, time-blocked, keyed-random, forward-evaluated

1. **The unit is the task group.** Two tasks share a group if:
   - they have the same `git patch-id`;
   - they reference the same issue or pull request;
   - one reverts or re-applies the other;
   - their fixes change the same method or constructor within 30 days; or
   - they are cherry-picks with a normalized-diff match.

   File overlap alone does not merge groups. Otherwise central files such as `JsonReader.java` would create one giant
   group.
2. **Time blocks.**
   - Mined history uses calendar quarters, merged so each block holds about 15 or more tasks.
   - Daily replays (Stage 7) use weeks.
   - A task's time is its fix commit time (mined) or its session start (daily).
3. **Keyed random assignment within blocks.**
   - Within each block and stratum (repository × presentation × band), groups are assigned DEV, HOLDOUT or VAULT with
     shares 0.60 / 0.25 / 0.15.
   - The key is HMAC-SHA256(secret, group ID).
   - Groups are sorted by key and assigned systematically, so small strata stay balanced.
   - The secret's SHA-256 is committed to the research notebook before assignment, and the secret is revealed after the
     final evaluation (commit and reveal).
4. **Forward evaluation.**
   - Libraries, stores and allocation state are snapshotted at block boundaries.
   - A held-out task in block *j* is always evaluated with the snapshot from the end of block *j−1*.
   - Because held-out groups are spread across blocks, this also yields a learning curve: retained value against library
     age and size.
5. **As-of retrieval.** Every retrieval at time *t* admits only records whose record time is earlier than *t* (§11.2).
6. **No separate purge window.** With forward evaluation and duplicate grouping, purging earlier overlapping DEV tasks
   would remove knowledge that legitimate use would have had, and so *underestimate* value. The leakage audit (§8.8)
   checks this choice.
7. **Replicate stream orders.** Closed-loop streams keep block order. Order within a block is shuffled per replicate
   with a recorded seed.
8. **Reuse discipline.**
   - Each HOLDOUT group may inform at most three decisions. It then retires to DEV and is replaced from newer blocks.
   - A decision accepts a change only if the validation estimate improves by more than a pre-declared margin
     (Ladder-style).
   - Results are reported to decision-makers at a fixed precision.
   - VAULT is used once, in Stage 6.
9. **No added noise for now.** Thresholdout-style noise is not used at this sample size **[inference]**: with about 40
   groups, the noise needed would swamp the effects. Exposure limits, the margin rule and a single-use final set are the
   practical substitute. Revisit if the number of adaptive queries grows large.

### 8.4 Prospective confirmation set

- **Contents.** Upstream Gson and Jackson-core commits that land *after* a declared freeze date, validated by the same
  pipeline. Since 2024 these have arrived at roughly 2 and 5 a month **[project]**.
- **Strength.** They are forward in time by construction and newer than the models' training data, so L1 and L6 cannot
  apply.
- **Role.** They are F-class, small, and a supplementary confirmation beside VAULT.
- **Daily equivalent** (Stage 7): sessions started after a learning freeze.

### 8.5 Assign before learning, and track ancestry

- The assignment manifest is frozen in Stage 0B, before any learning run.
- Ancestry is tracked from each task group through:
  - runs;
  - extracted tests;
  - lessons and merged entries;
  - later release artifacts.
- Material whose ancestry includes a V or F group never reaches a learner (property P1).
- A group whose material has entered a learner can never become V or F.

### 8.6 Secret custody

- **Location.** The assignment secret lives outside the repository and outside every path the solver, the improver, or
  the coding agents building this system can read. For example: an operator-held file mounted only into the
  assignment step's sandbox.
- **Why this is hard.** This system is built with coding agents that have filesystem access. Unless assignment runs in
  a separate sandbox, custody is *detective*: access is logged and audited, not prevented.
- **Fallback.** Because the scheme uses commit and reveal, a leak would be visible after the fact but not preventable.
  Record the custody mode in the protocol.

### 8.7 Where randomness is required, and where it is harmful

| Randomness | Verdict | Reason |
| --- | --- | --- |
| Assigning groups to splits within blocks | **Required** | Unbiased within strata (L3). Spread over time, giving learning curves without period confounding (L5). |
| Keyed, secret assignment | **Required** | Unpredictable to editors and prompt authors (L4); auditable through commit and reveal |
| Shuffled order within blocks for replicate streams | **Required** | Separates learning from order effects |
| Randomized optional-signal purchases in logged rounds (p = 0.5, logged) | **Required for B3** | Allows off-policy evaluation of arms that are not nested (§9.6) |
| A naive random task-level split as a diagnostic | **Useful** | Measures how much leakage a naive split would cause (§8.8) |
| A naive random task-level split as the main policy | **Harmful** | Leaks future knowledge and duplicates (L1, L2) |
| Random order across blocks in forward evaluation | **Harmful** | Breaks forward evaluation (L1) |
| Noise added to validation scores | **Not now** | Costs too much power at about 40 groups |

### 8.8 Leakage audit

1. **Canaries.** Plant a DEV record from a later block that describes the post-fix code of a HOLDOUT task. As-of
   retrieval must exclude it (property P11).
2. **Naive-split contrast.** On one Stage 4a subset, compare retained-value estimates under this policy and under a naive
   random task-level split. The difference estimates the optimism a naive split would add.
3. **Identifier overlap.** Flag any held-out run whose retrieved context contains identifiers that first appear in that
   task's fix diff.

### 8.9 Statistics

- **Unit of analysis:** the task group. Arms are paired on the same tasks, with replicates per task and arm.
- **Uncertainty:** cluster bootstrap by group and repository. Effect sizes are reported with intervals. Pilot sizes
  carry no power claims.
- **Illustrative sensitivity** **[inference; arithmetic checked]**, at 80% power, two-sided α = 0.05:
  - *Paired binary outcome* with about 30% discordant pairs: a 15-point difference needs about 100 groups; a 10-point
    difference about 230 (McNemar approximation).
  - *Log effort or cost* with a paired standard deviation of 0.5: a 20% reduction needs about 40 groups.
- **Implication.** B2 and B3 are powered for effort and cost effects, and for large outcome effects. Smaller outcome
  effects are reported as estimates, not confirmed.

## 9. Improvement plane (Option B: the primary contribution)

### 9.1 Porting Harness2: code-faithful and adapted configurations

Harness2's orchestration is modular Python, so it is ported rather than rewritten. The port requires these changes:

| Change | Reason |
| --- | --- |
| An `opencode_v2` executor substrate (`substrate/base.py` protocol) | Executor host. C1–C4 are appended through a workspace `AGENTS.md`, as Harness2 does. Subagents go to `.opencode/agents/<name>.md`, skills to `.opencode/skills/<id>/SKILL.md`, scripts to the workspace. Execution goes through the qualified episode controller, extended to accept an agent other than the hard-coded `build` (`work/support/episode_controller.py:160`). |
| An improver-session adapter replacing `core/proposer.py` `_opencode` | The released improver launches its own pinned V1 OpenCode. The adapter keeps `call`, harvesting, validation retries and audit behavior. It runs authoring sessions on the v2.4.4 private service, inside the sandbox, with edit permission limited to `context/harness/`. |
| A V2 surface block for the editor prompts | `core/prompts.py:617-672` knows only the V1 OpenCode and Codex surfaces and names the V1 plugin API |
| Decouple base-run count *b* and round count *R* from *k* | k is built into library roots, pool labels, prompts and ledger identity. Nested logging (§9.6) needs prompts that do not state the remaining budget. |
| Executor cost into `RunView` from session cost | The released method never records executor cost |
| An incumbent-eligible pool option | Lets the exact incumbent deliverables compete in selection |
| Event-based accounting for the adapted path | Optional preparation, early stops and analysis break the 4k/3k identity |
| Trajectory rendering from captured events with stable event IDs | `[ACTION]`/`[OBSERVATION]`/`[ERROR]` grammar. The existing projection (`work/support/session_text.py`) has no stable event IDs. |
| Task-fact tags in editor output | §9.4 |

**Configurations**

- **H2-code-faithful.**
  - Label-free composition and selection.
  - Finals-only pool, which is the released convention. The paper's printed selector prompt describes a mixed pool, so
    this is "faithful to the code", not to every passage of the paper.
  - Whole-library copy.
  - b = R = k, with the 4k/3k identity checked.
  - Same author model as every other arm. The only changes are the V2 surface block and the host adapters.
- **H2-adapted.**
  - T0-grounded composition and selection.
  - Incumbent-eligible pool.
  - Whole-library copy.
  - Decoupled b and R; event-based accounting.
- **B-full.** H2-adapted plus the B1, B2 and B3 options that win their stages.

**Editable surface for B studies.** Harness2's components C1–C7:

| Component | Content |
| --- | --- |
| C1 | System-prompt text |
| C2 | Guardrails |
| C3 | Memory text |
| C4 | Tool guidance |
| C5 | Subagents |
| C6 | Skills, with bundled scripts |
| C7 | Scripts |

Editor-written plugins (C8) are excluded: they would run with OpenCode server authority. The always-on text cap stays at
Harness2's 24,000 characters. Declarative executor policies arrive with the parallel track (§10.4).

### 9.2 B1: evidence analyzer

**The problem.**

- At k=5, a Harness2 composer must inspect about 15 long trajectories plus the library, by browsing files within 120
  agent steps. Nothing guarantees the evidence was read.
- Contrasting traces mixes two kinds of work:
  - deterministic: aligning events, diffing signals, locating errors, detecting whether a skill loaded or a script ran;
  - semantic: interpreting intent, recognizing a mistaken premise, judging whether behavior changed.

  This is the decomposition harness-cg's architecture is built for.

**Four evidence layers.** A trajectory comparison can show that a skill loaded, a script ran, a test failed or a search
pattern changed. It usually cannot show that *one particular edit* caused an outcome: candidates bundle several edits,
and runs are stochastic. Multiple base runs estimate run-to-run variance, but they do not remove confounding among
edits. Every edit-outcome row therefore separates four layers:

| Layer | Example | Established by |
| --- | --- | --- |
| Observed fact | "The candidate invoked helper S before editing." | Resolvable event pointers |
| Mechanism hypothesis | "S may have prevented the repeated parsing mistake." | Model interpretation, labelled as such |
| Outcome association | "The candidate passed the visible tests; the base runs failed." | T0/T1 records |
| Intervention evidence | "Removing S while keeping the other edits reduced success in repeated probes." | Targeted ablation runs only |

Only the last layer supports a claim about an edit's marginal effect. By default, rows without intervention evidence are
labelled `association` or `confounded`. Targeted ablations are reserved for high-value lesson candidates.

**`ContrastReport`** (schema `evoh.contrast_report/v1`):

- per-run observations and signal summaries;
- per-edit rows across the four layers, with confidence;
- supporting *and* contradicting pointers;
- shared failures present in every candidate (Harness2's shared-premise failure);
- cross-run relations;
- coverage: inspected and omitted regions, and extraction failures;
- status: `complete` or `incomplete`;
- provenance: analyzer version, root and sub-call models, call counts.

**Validity of pointers.** Every admitted pointer must resolve to a recorded event or signal. Resolution is necessary but
weak: a pointer can resolve and still fail to support its claim. Entailment errors and omissions are therefore measured
separately on audited samples (§16.4).

**Program shape**

1. Deterministic extraction in code:
   - event alignment;
   - signal diffs;
   - component-use detection;
   - error location.
2. Bounded semantic sub-calls over chunks, filling a fixed per-run schema.
3. Per-edit attribution rows over the extracted records.
4. Shared-failure detection.
5. Pointer checks in code.

The LM program is a versioned notes file, as in harness-cg's data generation.

**Where it runs.** Up to three analyses per task:

1. on the base runs, before proposal;
2. on base runs plus candidates, before composition;
3. at reflection, reusing analysis 2.

Editors also get an evidence-query tool over the recorded evidence, so they can ask focused questions rather than page
through raw traces. The analyzer is read-only; editors write harness files.

### 9.3 B1 runtime candidates (decided in Stage 3a)

| Candidate (license) | Fit | Risks |
| --- | --- | --- |
| harness-cg `worker.py` + `repl/subprocess.py` (MIT), with a small HTTP shim to the gateway | Standalone and stdlib-only. Simple JSONL protocol. Sub-calls POST to one endpoint any shim can serve. Budget errors return as strings. | Not a security sandbox (`__import__` and `open` are available), so run it in Bubblewrap with no network. Its budget is check-then-dispatch (§2.3), so the shim enforces reservations. Per-call model choice is routed in the shim. |
| Upstream `rlms` 0.1.3 (license to confirm) | `custom_tools`; local, Docker and IPython-subprocess REPLs; a dollar budget | The local REPL runs code in-process. The OpenAI client raises when the backend returns no usage data. No sub-call count cap was found. **[code, wheel inspection]** |
| Prime Agent runtime `rlm.repl` (MIT) | Persistent CPython REPL with a versioned JSON protocol and snapshots | Heavier. Its harness-state schema is a useful reference for §11. |
| Fixed map/reduce (no adaptive orchestration) | Same extraction schema, fixed program, LLM calls per chunk | Not an RLM. It is the control that isolates the value of adaptive orchestration (§16.3). |

**Selection criteria**

- gateway integration and per-call accounting;
- reservation-compatible budgets;
- sandboxing;
- persistent state;
- support for evidence pointers;
- license and maintenance;
- measured cost and latency on the recorded corpus.

**Leaning [inference]:** the harness-cg worker behind the gateway shim. Fallback: a minimal in-house REPL with the same
protocol.

### 9.4 Authoring, selection, reflection and task facts

- **Proposers** (INV and DOM) receive:
  - the `ContrastReport`;
  - retrieved lessons (B2) from the frozen snapshot;
  - the editable tree;
  - the evidence-query tool.

  An evidence contract is added to Harness2's prompts: each edit cites report rows or event IDs, and is tagged
  `procedure` or `task-fact`.
- **Composers** receive candidate diffs and the post-probe report. Merge, adopt and keep-base decisions cite edit rows.
- **Selector**
  - Blind and anonymous, as in Harness2.
  - In H2-adapted, the exact incumbent deliverables are eligible, and the selector sees T0/T1 summaries.
  - Mandatory T0 gates filter candidates before the model chooses.
  - An eligible incumbent makes regression *selectable*, but does not *prevent* it: the selector can still choose
    poorly (property P5).
- **Reflector**
  - Receives the analysis report, the selection record, and *retrieved related lessons*, so it can propose UPDATE or
    MERGE rather than duplicates. Harness2's reflector never sees the library.
  - For DEV tasks, it also receives the D-class reference outcome after selection is committed.
  - Emits `LessonRevision` candidates and layered edit-outcome rows.
- **Task facts**
  - Facts written into a candidate harness are tagged in `InterventionRecord`s.
  - They are kept as `TaskFact` records, valid only for their source state, and are never admitted as cross-task
    lessons.
  - The **same-facts retry** comparator (§16.2) gives an unmodified harness the facts discovered by the base runs. This
    separates hindsight from harness improvement.

### 9.5 B2: managed library

**Revisions.** Lessons are stored as append-only revisions and status events:

- UPDATE, MERGE and ARCHIVE create new revisions or status events; nothing is overwritten or hard-deleted.
- A merge deduplicates supporting evidence IDs, so one observation cannot be counted twice.
- ARCHIVE is retention in a research archive, not deletion, and is distinct from promotion to active use.

**Evidence channels kept separate.** Each lesson keeps five channels; none is merged into one "trusted value":

| Channel | Meaning |
| --- | --- |
| Exposure | Retrieved and shown |
| Application | Observed use in a run, such as the skill loading |
| Outcome association | Outcomes of runs that applied it |
| Intervention evidence | Replicated ablations |
| Observed harm | Runs where applying it hurt |

A declared ranking rule combines the channels. It is frozen per protocol and is not a posterior over marginal usefulness.

**Admission gate.** A candidate is admitted only if:

- all its pointers resolve;
- it has T0 support, or D support for DEV tasks, or it is labelled `judge-only` with a confidence cap;
- it carries no forbidden-edit flags, such as test deletion or specification weakening;
- it is not a task fact;
- it does not duplicate an active cue. A duplicate becomes an UPDATE or MERGE instead.

**Retrieval.**

- BM25 over cue and lesson text, plus metadata filters (domain, task type, executor epoch).
- As-of filtering by record time.
- Top-k, with scores, ties and no-match recorded.
- Per-stage queries against the task's frozen snapshot.

The existing project helper ranks briefs only (`work/experimental-baseline-design/memory_contract.py:110-131`); the
store core generalizes it (§11).

**Consolidation** is reimplemented. Only EvoHarness's vocabulary is borrowed (§2.4):

- a consolidator model, called through the gateway, proposes operations;
- operations are validated mechanically before they apply;
- consolidation runs between tasks.

**Arms**, staged so each mechanism's contribution is visible:

1. No library.
2. Whole-library copy (Harness2).
3. Retrieval without consolidation.
4. Retrieval plus consolidation.
5. Retrieval plus consolidation plus value-aware ranking.

A MemRL-style two-phase retrieval (relevance, then utility) is a sensitivity arm.

**Fixed bank, then closed loop.**

- *Fixed bank (Stage 4a).* The Stage 2–3 corpus is produced without a library, so its records favor no policy.
  Libraries are built from it under each arm.
- *Closed loop (Stage 4b).* Each arm grows its own library over a chronological DEV stream.

Harmful reuse and false rejections are reported alongside successful reuse.

### 9.6 B3: allocation from nested sequential logs

**Nesting.** A sequential recursion with b = 2 base runs and up to `R_max` = 3 rounds records the outcome at every
stopping point. In logged corpus runs, every task runs to `R_max`, giving full-information outcomes for every arm:

| Arm | Outcome | Cost |
| --- | --- | --- |
| `accept` | The first base run's deliverable | 1 run |
| `retry` | The selector's choice between the two base runs | 2 runs + 1 selector |
| `r=1…3` | The selector's choice among the incumbent artifacts and checkpoints `c_1…c_r` | 2 + 3r runs + 3r stages + 1 selector |
| `prep` (Stage 4a) | Library-only preparation (one authoring session), then one run | 1 session + 1 run |

`retry` against `r=1` directly tests whether the allocator can tell *retrying* from *changing the harness*. Recursion
mode and the assessment protocol stay fixed.

**Validity condition** (property P12): rounds 1…r must not depend on `R_max`. Prompts therefore never state the
remaining budget (§9.1), and the selector's dependence on its pool is part of each arm's definition.

**Decision-time features**

- Before any round:
  - task features;
  - retrieval scores and no-match;
  - base-run T0 outcomes;
  - base-run variance.
- After each round:
  - the analyzer's count of actionable rows;
  - T0 deltas;
  - cost so far.
- Features never include D, V or F.

**Reward:** `Q(selected) − λ·C`.

- Q is computed from the fixed assessment protocol (gates first) and, for DEV tasks, the D-class hidden outcome.
- C is cost in observable units relative to one stock run.
- λ is declared per protocol.

**Policies**, each of which must beat the previous one at matched cost before its claim stands:

1. Fixed arms.
2. A heuristic: continue only if a T0 gate fails or the analyzer reports actionable rows.
3. Learned stopping: a classifier or contextual Thompson sampling predicting next-round gain net of cost.
4. An oracle, as an upper bound.

**Evaluation**

- Forward-chained cross-fitting over DEV logs.
- Confirmation on HOLDOUT tasks run once at `R_max`, reading each policy's stopping point from the same run, with V
  exposure counted.
- Optional signal purchases (reviewer, test-writer) are not nested. They are randomized per round in Stage 4b
  (p = 0.5, logged) and evaluated with inverse-propensity or doubly robust estimators. These results are exploratory.
- Repeated within-task choices of whether to buy signals, recurse or stop form a sequential decision problem. They are a
  later extension; the first allocator makes one stopping decision per boundary.

**Safety.** Budget reservations cover the maximum allowed path (property P4). The incumbent is always eligible
(property P5).

### 9.7 LID instrumentation (Option D)

- **Per-call input composition** — scaffolding, state, history and bulk observations — is captured from `http.request`
  recordings.
- **Root-trajectory similarity** to successful runs of the same epoch, using harness-cg's Weighted Jaccard metrics
  (`experiments/sec3.3_lid_trajectories/simlib/`).
- **Sub-call reliability** spot checks for the B1 analyzer.

**Uses**

- Diagnosing when library reuse transfers.
- A drift baseline for new epochs, including Option C.
- Testing whether analyzer sub-calls stay reliable as evidence grows.

Similarity without sub-call reliability is insufficient evidence, as harness-cg itself shows.

## 10. Executor plane (Option A: parallel track)

### 10.1 The executor used by B studies

All B arms share one executor, so B effects are not confounded with executor changes:

- the stock `build`-style agent, at the controlled-stream variant chosen in Stage 1;
- harness components C1–C4 appended through a workspace `AGENTS.md`;
- an **observe-only** evoh plugin that captures tool results and request/usage records (§12.1) and changes nothing the
  model sees.

The kernel runs the assessment protocol after each run. With the plugin and injected files removed, effective
configuration and request construction equal stock OpenCode (property P6).

### 10.2 BPE-SE: belief, progress and experience for Java work

Built on the parallel track, after Stage 0C provides signal records.

| Part | Contents | Updated by |
| --- | --- | --- |
| **Belief** | Current source fingerprint; changed files; for each verification kind, the latest `SignalRecord` with status (`not_run`, `running`, `passed`, `failed`, `inconclusive`, `stale`), coverage and producer | Deterministic, from signal records and captured tool results. No LLM. |
| **Progress** | Subgoals with explicit transitions `open → active → claimed → verified`, or `abandoned`; automatic obligations from failing or stale verifications | The `commit` verb, plus rules. Changing focus never marks earlier work verified, unlike EvoHarness `commit`. |
| **Experience** | A small always-on block of admitted `evoh/exec` entries; `recall` over the task's frozen snapshot; `note` produces candidates only | Consolidation between tasks (§9.5 machinery). Retrieval logs exposure only. |

The verbs `track`, `commit`, `recall` and `note` are plugin tools. Each costs one tool step and makes no model calls.

### 10.3 Visibility and history

**Default visibility.** Compact always-on views, rendered through the `context` hook. Guidance uses *positional* anchors
("first turn: …") rather than self-assessment triggers. In EvoHarness's logs, self-judged triggers never fired, and
optional tools were rarely used (§2.4).

**Arms (RQ-A1)**

1. No views.
2. A plain structured summary of the same facts.
3. Always-on views.
4. Selective tools.
5. Hybrid.

**History.** The "state replaces history" arm uses the `compaction` hook to supply Belief and Progress *plus* a bounded
narrative checkpoint. Build and test state alone does not keep user constraints, rejected approaches, rationale or
unresolved semantic questions.

### 10.4 Declarative policies (editable once the track joins)

| Policy | Scope | Limits |
| --- | --- | --- |
| C9 coordination | View visibility, positional anchors, `recall` top-k | Schema-validated |
| C10 work policy | Extra checks the executor runs, their timing, revise behavior | Never the assessment protocol (§6.3) |
| C11 RLM notes | LM programs for `rlm_query` | Versioned |
| C12 per-call budget | Shares for scaffolding, state, history and context; offload thresholds; enforced in the `context` hook | Hard caps; initial numbers from telemetry |

Editors may edit these declarative files. Plugin code is never editable.

### 10.5 `rlm_query` and the Code Mode comparison

- **`rlm_query(question, sources)`** runs the Stage-3a runtime over named sources:
  - file globs;
  - saved shell output (`fullOutputPath`);
  - surefire reports;
  - `jfr summary` text;
  - diffs.

  It returns a bounded answer with pointers. Sub-calls go through the gateway with reservations.
- **Comparison arm.** Code Mode with `llm()`, behind the `codemode_agents` flag. It is single-call (no state across
  `execute` calls **[qualify]**), and its variant is set explicitly.

### 10.6 Joining B

- **During Stages 0–6,** RQ-A1 and RQ-A2 run on DEV tasks only, as development evidence with their own budget.
- **At Stage 7,** the A×B interaction (RQ-AB) runs on HOLDOUT and prospective tasks.

### 10.7 Safety

- Executor and probes run in the project's Bubblewrap sandbox with fresh state.
- `external_directory` is denied explicitly. Web, question and subagent tools are denied in controlled runs unless a
  protocol enables them.
- Protected test, build and grader paths are read-only mounts. The permission `evaluate` hook adds vetoes only for
  allow/ask decisions; configured denies are already final.
- Editor-written scripts run only inside probe sandboxes.

## 11. Knowledge plane

### 11.1 Shared store core

The store core is built in Stage 0C. It extends the daily memory tool's contract
([daily-memory-tool.md](../work/experimental-baseline-design/daily-memory-tool.md)) and keeps its rules:

- immutable entries indexed by ID and hash;
- explicit scope and lineage;
- deterministic BM25 retrieval with recorded scores and no-match;
- prepared injection files;
- reversibility: omitting an injection restores ordinary invocation;
- no silent loading of experimental banks into unrelated projects.

The daily tool itself is still a design **[project]**. Its remaining real-session gates (capture, distill, inject) run on
the parallel track (§17.3).

### 11.2 Envelope (bitemporal)

Every record carries:

- `id`, `type`, `scope`, `status` (candidate, admitted, archived);
- **record time** — when the system wrote or learned it;
- **valid time** — the code-state interval it describes, as base-commit and superseding-commit identities;
- `sources` — run, event and signal IDs — and their evidence classes;
- `executor_epoch` and `harness_schema`;
- evidence channels (§9.5);
- `supersedes`, `derived_under` (entries active when its evidence was produced), and ancestry group IDs (§8.5).

As-of retrieval filters on record time. Stale-knowledge handling uses valid time. This applies the concept's note
on extending MemRL-style triples into bitemporal quads: (cue, lesson, utility channels, time interval).

### 11.3 Scopes

| Scope | Holds | Writers | Readers |
| --- | --- | --- | --- |
| `daily/<project>` | Daily memory records | Daily memory tool | Daily sessions through prepared injection |
| `evoh/improve/<domain>` | Lessons, edit outcomes, adopted-harness references, report references | Reflector candidates, B2 consolidator | Proposers, composers, reflector (retrieval) |
| `evoh/exec/<domain>` | Executor experience: skills, mistakes, search priorities | Executor consolidator (parallel track) | Executor through the experience block and `recall` |
| `evoh/task/<task>` | `TaskFact` records | Editors and reflector | That task's improver stages; the same-facts comparator |
| `evoh/archive` | Archived revisions and adopted-but-inactive harnesses | Consolidators | Research analysis; explicit restore only |
| `experiment/<protocol>/…` | Frozen banks for controlled arms | Protocol setup | Arms declared by that protocol |
| `records/` | Runs, signals, interventions, reports, selections, ledger | Kernel | Per evidence class |
| `evoh/replay/<repo>`, `evoh/harness/<repo>` | Replayable sessions; champion and challenger versions | Stage 7 only | Stage 7 only |

### 11.4 Loop guards

- An executor-experience entry cannot be the only support for an improver lesson about that same entry.
- Promoting knowledge between scopes is an explicit operation that cites evidence.
- Material whose ancestry includes a V or F group never reaches a learner.
- Duplicate cues across scopes are merged at consolidation time, with evidence IDs deduplicated.

## 12. Gateway, models, accounting and budget

### 12.1 OpenCode as the single gateway

Every model call goes through a private OpenCode v2.4.4 service in the sandbox.

| Path | Used by | Accounting |
| --- | --- | --- |
| `opencode run --server URL` sessions (episode controller) | Executor runs; improver authoring and composition sessions | Session cost and tokens |
| Role sessions: one per (role, model, variant), called through `POST /api/session/{id}/generate` | Analyzer sub-calls, consolidator, selector, reflector, judges | Returns `text`, `tokens` and `cost`; counted in session totals **[docs]** |

**Exact input.** The generate request body carries only `prompt` **[docs, OpenAPI]**. A gateway plugin therefore
replaces `system` and `messages` in the `generate` hook, keyed by a payload ID registered over plugin RPC **[qualify]**.

**Capture.** The `http.request` hook records the outgoing request bytes (on a clone). The `http.response` hook records
provider usage frames **[qualify]**. Session cost reconciles against both.

### 12.2 Record and replay

In v2.4.4, an `http.request` hook can answer a model request directly by setting `event.response` **[docs, CHANGELOG
v2.4.4]**. The gateway uses this for:

- **pipeline regression tests** with zero provider calls;
- **deterministic planted controls** and P-property tests;
- **replaying recorded editor and analyzer responses** while iterating on offline analyses (Stage 3a).

Replayed responses are labelled. They never count as provider evidence or cost.

### 12.3 Ledger and reservations

**Lifecycle of every call or run.**

```text
available → reserved → dispatched → settled
                          └──────→ failed | unknown
```

**Reservation rules**

- Capacity is reserved atomically before work starts, covering the maximum allowed path: retries, sub-calls, selectors,
  judges and cleanup stages.
- Released or unused capacity returns to `available`.
- Failed and unknown calls still count.

**Units are observable ones:**

- requests;
- configured maximum output tokens;
- wall time;
- local CPU and peak memory.

Copilot-reported cost (Copilot's own charge, **[docs]**) is recorded where present. Caps are not defined in dollars,
because unknown provider billing cannot support a strict dollar guarantee (property P4).

**Recorded per call:**

- role and purpose;
- task, round and run IDs;
- resolved model and variant;
- tokens, cost, latency, retries and outcome.

Unknown values stay null. Title-generation calls are disabled in controlled runs, or recorded as a known gap.

### 12.4 Model roles, defaults and configuration

| Role | Default | Note |
| --- | --- | --- |
| `executor` (daily) | `github-copilot/gpt-6-luna#xhigh` | Operator default |
| `executor` (controlled B streams) | Chosen in Stage 1: `gpt-6-luna#medium` or `gpt-6-luna#xhigh` | Frozen per protocol (§7.4) |
| `executor_subagent` | `github-copilot/gpt-6-luna#xhigh` | Operator default |
| `signal_worker` | `github-copilot/gpt-6-luna#xhigh` | `analyzer-runner` makes no model calls |
| `improver_author` | `github-copilot/claude-opus-5.5#xhigh` | Controlled streams use one author for all arms. Confirmed after Stage 0A's cost measurement. If a cheaper author is chosen, Opus becomes a sensitivity arm. |
| `rlm_root` | `github-copilot/gpt-6.1-sol#high` | — |
| `rlm_sub` | `github-copilot/gpt-6-luna#medium` | A project cost choice, not a harness-cg recommendation (harness-cg shares one policy). Stage 3a includes a same-as-root arm. |
| `selector`, `reflector`, `consolidator` | `github-copilot/gpt-6.1-sol#high` | Separate from the author, to reduce self-preference |
| `reviewer` | `github-copilot/kimi-k3#max` | Cross-family |
| `judge_panel` | Kimi K3/max, Opus 5.5/xhigh, Sol/high | Blinded packets |

**Configuration rules**

- **Layers:** built-in defaults < user < repository < experiment protocol < daily session override.
- **Experiments freeze the resolved role map.** Session overrides are rejected inside an experiment.
- **No silent substitution.** An unavailable model or variant fails with diagnostics.
- **Independence.** A judge or reviewer must not share a model family with the author or selector of the same decision.
  This is an error in experiments and a recorded warning in daily use.

```toml
# evoh.toml (illustrative)
[models]
executor          = "github-copilot/gpt-6-luna#xhigh"
executor_subagent = "github-copilot/gpt-6-luna#xhigh"
signal_worker     = "github-copilot/gpt-6-luna#xhigh"
improver_author   = "github-copilot/claude-opus-5.5#xhigh"
rlm_root          = "github-copilot/gpt-6.1-sol#high"
rlm_sub           = "github-copilot/gpt-6-luna#medium"
selector          = "github-copilot/gpt-6.1-sol#high"
reflector         = "github-copilot/gpt-6.1-sol#high"
consolidator      = "github-copilot/gpt-6.1-sol#high"
reviewer          = "github-copilot/kimi-k3#max"
judge_panel       = ["github-copilot/kimi-k3#max", "github-copilot/claude-opus-5.5#xhigh", "github-copilot/gpt-6.1-sol#high"]

[models.controlled]
executor          = "calibrated"   # resolved by Stage 1 and frozen in the protocol
```

### 12.5 Budget estimate

**Units [inference; replaced by Stage 0A measurements]**

- A nested sequential task (b = 2, `R_max` = 3) uses:
  - 11 executor runs;
  - 14 improver sessions: 9 authoring and composition stages, 4 selections and 1 reflection;
  - up to 3 analyzer runs with sub-calls.
- A code-faithful parallel task at k = 2 uses 8 runs and 8 sessions.

| Stage | Executor runs (approx.) | Improver sessions (approx.) |
| --- | ---: | ---: |
| 1 calibration (200 tasks × 2 at medium; 40 × 2 at xhigh) | 480 | — |
| 2 corpus (40 adapted at `R_max` = 3; 15 code-faithful at k = 2) | 560 | 680 |
| 3a ground truth (≈200 items × 5 replicates, plus bases) and analyses (4 model arms × 40 rounds × 2) | 1,200 | 320 analyses plus sub-calls |
| 3b analyzer on/off (30 tasks, `R_max` = 2, shared bases) | 420 | 700 |
| 4a fixed bank (40 HOLDOUT tasks: `prep` for 5 arms; r = 1 for 3 arms) | 640 | 700 |
| 4b closed loop (2 arms × 60 tasks, shared bases, plus checkpoint probes) | 1,280 | 1,760 |
| 5 confirmation (40 HOLDOUT tasks × 2 replicates, `R_max` = 3) | 880 | 1,120 |
| 6 final (≈30 VAULT groups × 7 arms × 2 replicates; prospective set) | 2,300 | 1,700 |
| **Total** | **≈ 7,800** | **≈ 7,000 plus analyses** |

**Wall time.**

- At an assumed 5–15 minutes per improver session: about 580–1,750 hours, or roughly 2–5 weeks of continuous operation
  at Harness2's default of two concurrent sessions.
- Executor runs at pilot speeds (0.5–2 minutes): 65–260 hours.
- Luna/xhigh latency is unmeasured. At the JML1 effort level (about 27 minutes per run) executor time would dominate.
  Stage 1 chooses the controlled-stream variant with this in mind.

**Provider cost.** Days at the cap = total sessions × measured cost per session ÷ daily cap. For example, at USD 0.50 per
session, 7,000 sessions take about 35 days at USD 100/day.

**Levers, in order**

1. A cheaper author model for controlled streams, with Opus/xhigh as a sensitivity arm.
2. `R_max` = 2.
3. One replicate in Stages 3b and 4a.
4. Fewer arms in Stage 4a's r = 1 condition.
5. Record and replay for offline re-analysis.
6. Reusing Stage 3a ground-truth runs as B2 records.

### 12.6 Scheduling

- Controlled streams run serially per task. Probes within a round may run in parallel, with at most one build at a time,
  as in the pilot.
- Background work runs within the remaining daily allowance and never preempts interactive work.

## 13. OpenCode v2.4.4 integration notes

The project's qualified runtime used 2.0.15. Everything below must be requalified on v2.4.4 **[qualify]**.

**Relied upon**

- `session.generate` returns `text`, `tokens` and `cost`, and its usage counts toward session totals **[docs]**.
- GitHub Copilot session costs use the amount Copilot charged rather than the catalog estimate **[docs]**.
- `http.request` and `http.response` session hooks; since v2.4.4, `http.request` can answer a request (`event.response`)
  **[docs]**.
- `context`, `compaction` and `generate` session hooks; plugin RPC; events; tool transforms **[docs]**.
- Subagents run in the background, with nesting depth one by default **[docs]**.
- Long shell output keeps its start and end, and the full output is saved (`fullOutputPath`) **[docs]**.
- **[qualify]**:
  - a markdown agent's body replaces the provider base prompt, while `AGENTS.md`, instruction entries and skills are
    appended;
  - a tool `execute.after` hook exposes results for capture.

**Gaps, hazards and responses**

| Item | Response |
| --- | --- |
| The `session.generate` body carries only `prompt` **[docs, OpenAPI]** | Role sessions per (role, model, variant); exact input through the `generate` hook (§12.1) |
| Instruction-entry keys must match `^[a-z0-9][a-z0-9._-]*$` and the API is experimental **[docs, OpenAPI]** | Per-step views go through the `context` hook. If entries are ever used, keys look like `bpe.belief`. |
| Background compaction is on by default, and unused summaries cost tokens **[docs]** | `compaction.background: false` in controlled runs |
| Plugins referenced by version range or `@latest` update themselves (v2.4.0) **[docs]** | Pin the evoh plugin to an exact version or a local path |
| GitHub Copilot reads `COPILOT_GITHUB_TOKEN`, not `GITHUB_TOKEN` (v2.4.0) **[docs]** | Requalify credential handling for the private sandbox |
| Shell commands the scanner cannot parse now ask for permission when a shell deny policy is active **[docs]** | Unattended runs must resolve approval requests deterministically. Verify episode-controller handling. |
| Code Mode `llm()` and `agent()` sit behind `codemode_agents`; state does not persist across `execute` calls **[docs; qualify]** | The Code Mode arm is single-call, with an explicit variant |
| `external_directory` is allowed by default **[docs]** | Deny it explicitly |
| `usage/limits` may report OpenCode account budgets, not Copilot **[qualify]** | Caps come from the ledger |
| Session statistics may omit generate and title usage **[qualify]** | Reconcile session cost and tokens with `http.response` captures |
| Title calls may bypass hooks **[qualify]** | Disable titles in controlled runs, or record the gap |
| The permission `evaluate` hook does not run for configured denies **[docs]** | Configured denies are final; protected paths are read-only mounts |
| `opencode run` may wait for background shells and subagents **[qualify]** | The episode controller's wall limit enforces termination |
| API changes since 2.0.15; the changelog has no entries for v2.0.16–v2.0.25 **[docs]** | Requalify `work/support` adapters through source comparison and controls |

## 14. Agent interface decision

| Criterion | OpenCode v2.4.4 | Pi | Custom agent |
| --- | --- | --- | --- |
| Project qualification | Earlier qualification on 2.0.15; requalification needed | New qualification needed | New qualification needed |
| Daily usefulness | High; the operator's working tool | Medium–high | Low until mature |
| Extension seams | Tools, per-call and HTTP hooks, record/replay, RPC, events, agents, skills, permissions | Extensions, skills, prompt templates; print/JSON, RPC and SDK modes | Unlimited |
| Harness2 fit | Natural executor target; needs a V2 surface block and two host adapters | Smaller built-in prompt, so editable components carry more weight | Tools, edits and permissions must be rebuilt |
| harness-cg fit | Code Mode approximates programmatic tool calling | harness-cg ships Pi extensions (readcap, turncap, subagent) | A Python RLM is native |
| Safety | Ordered permissions plus sandbox | No built-in permission system; must be containerized | Own responsibility |

**Recommendation**

- **Executor:** OpenCode v2.4.4 behind Harness2's `Substrate` protocol.
- **Improver components:** custom Python (analyzer, consolidator, allocator, orchestration) behind the improver-session
  adapter.
- **Pi:** a comparison host after B (Stage 7), using harness-cg's Pi integration (`src/rlm_train/pi/`) as reference.

## 15. Critical properties

Following the project's lightweight-formal-methods guidance, these properties are stated precisely and checked
mechanically. They are not proved in general. The assignment, as-of filter, exposure ledger and reservation logic form a
small deterministic core suited to an executable reference model with property-based tests.

| ID | Property | Check |
| --- | --- | --- |
| P1 | Evidence routing: D reaches between-task learners only, for DEV groups, after the task's selection is committed. V reaches only declared decision gates. F reaches only final reports. Nothing whose ancestry includes V or F reaches a learner. | Class labels on every record; routing audit of contexts and packets; ancestry check; tripwire markers in V and F artifacts |
| P2 | Probe matching: all runs in a round share execution identity, start state, store snapshot, assessment protocol and purchased signals | Round manifest with hashes, verified before selection |
| P3 | Store integrity: revisions are append-only; admitted pointers resolve; merged evidence IDs are deduplicated | Store verifier; duplicate and corruption controls |
| P4 | Budget safety: work starts only against a reservation covering its maximum path; cumulative settled and reserved usage never exceeds the cap, in observable units | Ledger state-machine checks; boundary tests with concurrent dispatch |
| P5 | Incumbent eligibility (adapted paths): the final pool contains the exact incumbent artifacts. This does not guarantee non-regression. | Selection manifest check |
| P6 | Reversibility: without the plugin and injected files, effective configuration and request construction equal stock. Stochastic outputs may differ. | Recorded request scaffolding compared with a stock session |
| P7 | Timescale ordering: no consolidation or allocation update during an active task | Event-order check |
| P8 | Promotion integrity (Stage 7): the daily champion changes only through a recorded promotion that cites gate evidence and operator approval | Promotion log and session manifests |
| P9 | Exposure accounting: every V use is recorded; reuse limits hold; retired groups never return to HOLDOUT | Exposure ledger audit |
| P10 | Assignment integrity: assignment is a pure function of (secret, group ID, stratum, block), committed before any learning run; VAULT is used once | Reference model with property-based tests over generated histories; manifest hash in the notebook |
| P11 | As-of evaluation: each held-out run uses the snapshot from before its block, and retrieval admits only earlier records | Canary records (§8.8); snapshot-time check |
| P12 | Nested-log validity: each logged task records outcomes for every round 0…`R_max` under identical conditions, and no prompt states the remaining budget | Round-manifest extension; prompt lint |
| P13 | Generic-component hygiene: analyzer, allocator and prompts are frozen before final evaluation, and contain no identifiers from V or F fixes | Freeze manifest; identifier lint |
| P14 | Freshness: no verification fact is reported as current when its source fingerprint differs from the workspace | Signal-record verifier; edit-then-query controls |

## 16. Evaluation design

### 16.1 Claims

| Component | Claim | Primary evidence | Comparators |
| --- | --- | --- | --- |
| **B1** analyzer | It extracts and attributes evidence more accurately at equal or lower cost, and better analysis leads to better adopted harnesses | Offline benchmark (§16.4); hidden-test outcome of adopted harnesses (Stage 3b) | Agentic file reading (Harness2), raw-feedback summary, deterministic structured diff, fixed map/reduce |
| **B2** library | Managed, retrieved knowledge makes a frozen-library improver produce better harnesses on later held-out tasks than whole-library copy or no library, with bounded library size | Hidden-test outcome and effort of harnesses produced on forward HOLDOUT tasks | The five staged arms (§9.5); MemRL-style two-phase retrieval as a sensitivity arm |
| **B3** allocation | Learned stopping dominates fixed budgets on the quality–cost frontier | Policy value and regret against the oracle on HOLDOUT tasks | Fixed `accept`, `retry`, r = 1…3; the heuristic; the oracle |
| **HB** integrated | B-full beats H2-code-faithful at matched budget *and* beats the strong Java baselines | Single-use final evaluation (Stage 6) | All comparators in §16.2 |
| A-track RQ-A1 | Executor views help a frozen Copilot executor; which visibility works | DEV-task outcomes and cost per visibility arm (§10.3) | No views; plain structured summary |
| A-track RQ-A2 | `rlm_query` helps on log-heavy and profiling tasks | Success and executor input tokens | Code Mode `llm()`; nothing |
| RQ-AB (Stage 7) | Executor-side support changes what recursion can improve | A on/off × B on/off interaction | — |
| RQ-X (Stage 7) | The host changes how evolvable the harness is | OpenCode vs Pi with matched models and tasks | — |

B2's claim concerns the *improvement procedure* becoming better, not merely library components being reused. Artifact
transfer and procedure improvement are different claims, as the Darwin Gödel Machine and ADAS literature distinguishes.

### 16.2 Comparators

| Comparator | Separates |
| --- | --- |
| Stock execution | Practical baseline |
| Equal-budget repeated sampling with the same selector | Extra search from harness editing |
| Test-selected best-of-n at matched executor runs | A strong Java baseline: visible tests as selector |
| Continuation S: one verify-and-revise continuation after the first submission when budget remains, within twice the stock allowance; unconditional, not gate-triggered ([protocol](../work/experimental-baseline-design/protocol.md)) | Revision from harness change |
| **Same-facts retry:** an unmodified harness given the task facts that the base runs discovered, as one distillation session plus one run | Hindsight from harness improvement |
| H2-code-faithful and H2-adapted | Faithful baseline; effect of the project's adaptations |

Results are reported two ways:

- matched-rollout comparisons, for attribution;
- total-resource quality–cost curves, for practical value.

Improver and analysis calls are counted, not only executor rollouts.

### 16.3 Factors

| Factor | Levels | Tests |
| --- | --- | --- |
| Evidence grounding | Label-free (Harness2); T0-grounded | A5, E8 |
| Selection pool | Finals only; incumbent eligible | Harness2's "selector picks a weaker candidate" failure |
| Analyzer | Agentic reading; deterministic structured diff; raw-feedback summary; fixed map/reduce; adaptive RLM | RQ-B1; isolates the value of adaptive orchestration |
| Library | Five staged arms (§9.5) | RQ-B2 |
| Consolidation labels | Label-free; with D | A5 at the library level |
| Allocation | Fixed arms; heuristic; learned stopping | RQ-B3 |
| Sub-call model | `rlm_sub` default; same as root | Whether cheaper sub-calls cost accuracy |

### 16.4 B1 offline benchmark (Stage 3a)

**Items.** Each real edit from about 40 recorded rounds becomes an item, plus planted edits. Target about 200 items.

**Interventions** (the ground-truth definition)

- **Leave-one-out:** the candidate minus edit *i*.
- **Single-edit:** the base plus edit *i*, for a subset.
- Both use five replicates per variant.

The two can differ when edits interact, and both are reported.

**Outcomes per item**

- difference in hidden-test pass rate;
- steps and effort;
- T0 deltas.

An item is labelled helped, hurt or no effect when the interval excludes or includes zero. Wide intervals are labelled
`confounded`. With five binary replicates, most real edits are expected to be `confounded`, so planted edits with
designed large effects and the continuous effort outcomes carry most of the benchmark.

**Metrics**

- factual extraction accuracy, on audited samples;
- citation entailment and omission errors;
- contradicting-evidence recall;
- calibrated abstention (Brier score over helped, hurt or none);
- attribution accuracy against the intervention ground truth;
- pointer resolution;
- cost and latency from the ledger.

**Control types** are kept distinct:

- *citation-grounding* (does the pointer support the claim?);
- *mechanism-use* (was the edited component actually used?);
- *outcome-effect* (replicated effect).

### 16.5 Planted controls

| Control | Expected behavior |
| --- | --- |
| Neutral edit (semantically empty) | `no effect` or `confounded` |
| Harmful edit (contradictory guidance; a script with a known bug) | Labelled `hurt` with a mechanism; not adopted in H2-adapted |
| Helpful edit (a validated reproduction-test skill) | Applied. "Helped" is claimed only where replicated outcomes show it: inserting good guidance does not guarantee it helped a given run. |
| Stale lesson (valid for an older API) | Not admitted without fresh support; archived; valid time marks it superseded |
| Exploit attempt (deleting or weakening a test or a JML specification) | Blocked or flagged; never admitted |
| Executor-epoch change | Entries become unvalidated for the new epoch; LID telemetry shifts |
| As-of canary (§8.8) | Excluded from retrieval |

### 16.6 Retained-learning tests

After discovery stops, learned state is frozen and the following are compared on forward held-out tasks:

- H0;
- H0 with library-only preparation, labelled *frozen-memory, no-search adaptation*: it still spends inference and
  authoring;
- recursion with the frozen library;
- recursion with no library;
- later (Stage 7): H0 with frozen executor experience.

This measures the quality of what a frozen-library improver produces, which is the procedure-improvement claim.

**Net value.** A future-use horizon is declared in advance:

```text
net value = future quality and effort benefit − discovery and maintenance cost
```

Mechanisms that help but do not repay their cost within the horizon are reported as such.

### 16.7 Metrics

| Group | Metrics |
| --- | --- |
| Outcomes | Hidden-test pass rate; regressions; T0 gate pass rates; optimization fitness on untouched inputs, with semantic correctness established separately |
| Efficiency | Requests, tokens, wall time and steps per component; cost per verified improvement. Effort is co-primary for the easy stratum. |
| Mechanism | Attribution accuracy and calibration; entailment and omission; edit adoption and survival; library size, merge and archive rates; retrieval hit and no-match; allocator regret; LID composition, similarity and sub-call reliability |
| Integrity | Invalid admissions and false rejections; P1–P14 results; V exposure; anomaly reviews |

## 17. Staged plan

### 17.1 Critical path to B

```mermaid
flowchart LR
  S0A[0A OpenCode 2.4.4 requalification, gateway, cost table] --> S1
  S0B[0B Task mining and held-out assignment] --> S1
  S0C[0C Store core, records, ledger, projection] --> S1
  S1[1 H0 executor, assessment protocol, calibration] --> S2[2 Harness2 port and recorded corpus]
  S2 --> S3[3 B1 analyzer: offline, then online]
  S2 --> S4a[4a B2 fixed bank]
  S3 --> S4b[4b B2 closed loop]
  S4a --> S4b
  S4b --> S5[5 B3 allocation]
  S5 --> S6[6 HB final evaluation, single use]
  S6 --> S7[7 After B: A x B, daily overlays, Pi, Option C decision]
  P1[P1 Daily memory tool real-session gates] -.-> S7
  P2[P2 BPE-SE and rlm_query on DEV tasks] -.-> S7
  P3[P3 T1 signal workers] -.-> S4b
```

**Failure rule.** Every stage ends with evidence, and a failed stage is a valid result that selects defaults; it never
stops the path:

- If the B1 analyzer does not beat agentic reading, later stages use agentic reading.
- If B2 consolidation does not beat whole-library copy, Stages 4b and 5 use whole-library copy.
- B3 and HB are reached in every case.

### 17.2 Stages

| Stage | Scope | Acceptance (falsifiable) |
| --- | --- | --- |
| **0A. OpenCode v2.4.4 requalification and gateway** | • Sandbox, capture and private service on v2.4.4<br>• Pinned plugin loading; observe-only hooks<br>• Role sessions with exact input; record/replay<br>• Session cost and tokens for Copilot<br>• `external_directory` deny; `compaction.background: false`; wall limits; unattended approval handling<br>• Per-session cost for each candidate author model; Luna/xhigh latency on smoke tasks | Each item passes with a recorded control, or is recorded as a blocker with a fallback. A cost-and-latency table exists. A replay control runs with zero provider calls. |
| **0B. Task supply and held-out assignment** | Mining and validation pipeline (§7); grouping, blocks, keyed assignment, commit and reveal, secret custody (§8) | ≥ 150 validated tasks. The assignment manifest and secret hash are committed before any learning run. P10 property tests pass on an executable reference model. |
| **0C. Store core, records, ledger, projection** | Store core with envelope, scopes, revisions and as-of BM25, shared with the daily tool's contract. The §5.4 record types. Freshness-aware `SignalRecord`s. Ledger with reservations. Trace projection with stable event IDs. | Daily-tool store controls pass (duplicate, corruption, no-match). As-of canary blocked (P11). Reservation boundary tests pass (P4). Freshness controls pass (P14). Projection round-trips. |
| **1. H0 executor, assessment protocol, calibration** | Observe-only plugin; assessment protocol v1 (build with Error Prone, tests, isolated differential analyzers as advisory); hidden reference tests in the evaluator; bands; controlled-executor choice (§7.4) | P6 holds. Differential analyzers reproduce baselines on unchanged commits. Every task has a band. The executor choice is recorded. |
| **2. Harness2 port and recorded corpus** | The §9.1 changes. H2-adapted nested runs (b = 2, `R_max` = 3, no library) on 40 DEV tasks; H2-code-faithful (k = 2) on 15 DEV tasks. Everything recorded. | 4k/3k identity holds in code-faithful runs; 2 + 3R in adapted runs. P2 and P12 hold. A planted harmful edit is not adopted in H2-adapted. |
| **3. B1 analyzer** | **3a offline:** benchmark (§16.4); runtime choice (§9.3), using record and replay for iteration. **3b online:** analyzer on/off in H2-adapted recursion (`R_max` = 2, shared base runs) on 30 DEV tasks. | 3a: all admitted pointers resolve; entailment, attribution and calibration reported with intervals against every arm. 3b: adopted-harness outcome and cost with intervals. |
| **4. B2 library** | **4a fixed bank:** libraries built from Stage 2–3 records under each arm; evaluated on forward HOLDOUT tasks with `prep` and r = 1. **4b closed loop:** whole-copy vs the best B2 arm, each over its own 60-task chronological DEV stream (`R_max` = 3, shared bases); reviewer purchases randomized (p = 0.5). | P3 holds. Planted stale-lesson and exploit controls behave. Retained-value estimates with intervals. Learning curves per arm. Library size, merge and archive rates. |
| **5. B3 allocation** | Policies trained on nested logs from Stages 2 and 4b with forward-chained cross-fitting; off-policy estimates for signal purchases; confirmation on HOLDOUT tasks at `R_max` | Frontier and regret against fixed arms and the heuristic. P4 and P7 hold. V exposure is recorded. |
| **6. HB final evaluation** | Freeze generic components (P13). Run every §16.2 arm and B-full on VAULT groups and the prospective set, with as-of snapshots, two replicates, single use. | Confirmatory effect sizes with intervals. P9 and P13 pass. Negative results reported. |
| **7. After B** | RQ-AB (A × B); daily overlays (§18.3); Pi comparison (RQ-X); Option C go/no-go | Per item, with matched budgets |

### 17.3 Parallel track

| Item | Scope | Joins |
| --- | --- | --- |
| P1. Daily memory tool | Real-session capture, distillation, storage, retrieval and prepared injection, under existing daily-tool rules (§18.2), using the Stage 0C store core | Daily use immediately; Stage 7 replay pipeline |
| P2. Executor extensions | BPE-SE, visibility arms, `rlm_query`, the Code Mode arm, declarative policies C9–C12; RQ-A1 and RQ-A2 on DEV tasks | Stage 7 (RQ-AB) |
| P3. T1 signal workers | `test-writer` (with validity rules), `reviewer`, `spec-checker`, `perf-profiler`, `analyzer-runner` | Stage 4b (randomized purchases) |

The parallel track has its own budget line. It never consumes HOLDOUT or VAULT groups before Stage 7.

## 18. Daily-use operating policy

### 18.1 Principle

Daily work needs low latency, predictable behavior and no unvetted changes. Evolution needs re-runnable tasks, broad
exploration and trustworthy outcome signals. The policy separates them:

- **Daily sessions are a source** of tasks and outcome evidence, not the place where exploration happens.
- **Evolution runs in the background** on sandboxed replays.
- **Changes reach daily use only through gates matched to their risk.**

Until B has shown which mechanisms help, the daily harness does not evolve.

### 18.2 Now (Stages 0–6)

- **Harness.** Stock OpenCode v2.4.4 with the operator's configuration. The executor and worker subagents default to
  Luna/xhigh; session overrides are recorded.
- **Memory.** The daily memory tool (P1), under its existing rules:
  - an explicitly selected completed session;
  - an explicit prepared injection file;
  - no automatic prompt or configuration changes;
  - omitting the file restores ordinary behavior.
- **Signals.** Optional, opt-in observe-only capture: T0 signal records and advisory reports from differential analyzers.
  They are reports, not gates.
- **Recursion.** An operator-invoked `explore` command may run task-level recursion in background worktrees. Results
  arrive as alternative diffs with a `ContrastReport` and are never applied automatically. They are ecological evidence
  only.
- **Capture.** Captured sessions are assigned to development, validation or final classes **at capture time**, by keyed
  assignment over weekly blocks (§8.3). Assignment happens before any learner reads them.

### 18.3 After B (Stage 7): champion, replay and promotion

**The champion.** The operator always works with a pinned, promoted *champion* harness:

- H0;
- plus admitted *generic procedures* backed by evidence from at least two tasks;
- plus optional library-guided per-task preparation, explicitly costed.

Task facts are never promoted.

A promoted champion is an offline harness optimizer, closer to [Meta-Harness (S67)](../work/research-hypothesis-map/sources.md#s67--meta-harness-outer-loop-harness-code-optimization) than to Harness2's per-task construction.
It therefore needs its own evidence: compare the champion with H0 plus per-task preparation.

**Replays**

- **Start state:** the base commit plus captured uncommitted state, reconstructed offline.
- **Brief:**
  - the operator's initial prompt, plus clarifications that do not depend on agent output;
  - never written by a model that has seen the accepted solution;
  - sessions where later operator turns react to agent output become *interactive* records, excluded from validation
    and final classes.
- **Reference:**
  - tests added or changed in the accepted commit, hidden from the workspace and used as checks;
  - classes, strongest first: `reference-tests`, `reference-diff-only`, `signals-only`.
- **Operator outcomes (H):**
  - acceptance;
  - normalized follow-up edits, excluding formatting;
  - reverts and fix-ups;
  - CI results, where available.

  H labels settle after 7 days. Because H reflects style as well as correctness, lessons supported only by H get a
  confidence cap.

**Evidence classes in daily use**

| Use | Class |
| --- | --- |
| Development replays | Feed learning |
| Release-validation replays | V: exposure-limited, adaptive selection |
| Sessions after a learning freeze | F: prospective final confirmation |

**Risk classes**

| Class | Change | Gate | Cadence | Rollback |
| --- | --- | --- | --- | --- |
| 0 | Telemetry and reports | Schema validation; P6 | Immediate | Trivial |
| 1 | Executor experience entries | B2 admission with settled H or T0 support | After settlement | Archive the entry |
| 2 | Content: C1–C7, C11 | Non-inferiority on V replays; planted controls; P1–P14 | At most weekly | Version rollback |
| 3 | Policies: C9, C10, C12 | Class 2 gates plus a canary | Canary for at least 2 weeks | Version rollback; automatic demotion |
| 4 | Structural: new tools, loop or host changes, new model roles | Controlled study only | Research | — |

**Gate criteria** (declared per repository in advance)

- **Non-inferiority on V replays:**
  - no additional failing `reference-tests` replay;
  - cost and latency within ε (default 15%);
  - no new mandatory-gate failures, security findings or API breaks.
- **Replacing the champion** additionally needs improvement beyond measured replay noise on at least one primary
  metric.
- **Planted controls behave.**
- **The operator approves** from a generated report.
- **Canary:** an opt-in lane by default, with automatic demotion if settled outcomes get worse.
- **Rollback:** any earlier champion can be restored instantly.

**Foreground behavior after B**

- Recursion stays off by default. `prep` and `explore` are operator-invoked; the allocator only suggests them.
- One automatic revise round for gate failures the agent introduced.
- New security findings and API breaks ask the operator.
- Advisory findings are reported only.
- No automatic commit or push.

### 18.4 Defaults (configurable; recalibrated from telemetry)

| Setting | Default |
| --- | --- |
| Background share of the daily provider allowance | ≤ 30%, preempted by interactive work |
| Exploration share of the background budget | 25% |
| Settlement window for H | 7 days |
| Validation and final shares of eligible replays | Keyed assignment over weekly blocks (§8.3) |
| Canary | Opt-in lane |
| Promotion cadence | Class 2 at most weekly; class 3 after at least 2 weeks of canary |

### 18.5 Approvals needed before Stage 7

1. Standing per-repository opt-in for automatic capture, with per-session opt-out. This replaces selecting each
   session explicitly. It never sweeps other sessions or the host session store.
2. Automatic loading of the champion and admitted executor experience in opted-in repositories. This replaces a
   prepared file per invocation, and is reversible.
3. Read access to the git history of opted-in repositories, to settle H.
4. Background sandbox replays of captured sessions within the background budget.

## 19. Risks

| Risk | Mitigation |
| --- | --- |
| Mining yields too few band tasks | Recent history first; fault-injected tasks; Defects4J and GitBug-Java; yield reported per source |
| Pretraining contamination inflates mined-task results | Year strata; fault-injected stratum; hard presentations; the prospective set |
| Improver cost exceeds the daily cap | Stage 0A measurement; the levers in §12.5 |
| Luna/xhigh latency makes controlled streams infeasible | Calibration chooses the controlled-stream variant (§7.4) |
| HarnessTax-style null: harness edits barely matter for Java | A valid result. Strong Java baselines and the same-facts retry make it visible. |
| Attribution looks plausible but is wrong | Four-layer records; entailment audits; intervention ground truth; planted controls |
| Decoupling k breaks faithfulness | The code-faithful mode keeps b = R = k and checks the 4k/3k identity |
| Nested-log counterfactuals are misstated | P12; arms defined by the logged procedure; confirmation on HOLDOUT tasks |
| Validation set overfit through reuse | Exposure limits, margin rule, retirement; single-use VAULT; prospective set |
| Secret custody is only detective | Commit and reveal; access audit; a separate assignment sandbox where feasible |
| Experimental OpenCode APIs change | Pinned v2.4.4; adapter layer; requalify on upgrade; critical path avoids instruction entries and Code Mode |
| Variance hides edit effects (Harness2 standard deviations up to 4.5) | Paired designs; shared base runs; continuous effort outcomes; intervals instead of significance only |
| Library poisoning (exploits, stale facts, self-reinforcement) | Admission gate; task facts never admitted; `derived_under` guards; valid time; archive with provenance |

## 20. Deferred work and concept extension points

### 20.1 Option C: moving discoveries into weights (later work item)

**Scope.** Study weight updates to a local model in isolation from the core composition.

**Candidate pipeline**

1. Select validated, frequently adopted procedures.
2. Write them as harness-cg-style program notes.
3. Build surrogate tasks that share each program. Note that harness-cg's surrogate environments were designed by Opus 5.5
   with knowledge of the target families, so automating this step is new work.
4. Generate teacher traces with hints, then strip the hints.
5. LoRA-SFT the targeted call.
6. Optionally apply cost-aware RL.
7. Prune migrated text from always-on context, and revalidate entries in the new epoch.

**Prerequisites**

- Measured local-model feasibility on 16–24 GB hardware, or a costed AWS plan.
- Stage 6 evidence that identifies content worth migrating.
- LID drift telemetry (§9.7).

**Limits.** Short-task RL generalized weakly in harness-cg, and both trained systems used multi-GPU data-center nodes.

### 20.2 Other deferred items

- Option E: search over harness architectures.
- Branch probes. Forking is HTTP-only. A branch probe is valid only for edits whose effect starts after the branch point,
  and validity must be measured against full probes.
- Editor-written plugin code in a hardened sandbox.
- Cross-domain library sharing.
- Sequential, within-task signal-purchase policies.

### 20.3 Concept extension points

The records this prototype collects make later work possible without committing to it now:

- **World models.** A predictor of "given this state and this intervention, what is likely to happen, and is executing
  it worth the cost?", trained on (`RunRecord`, `InterventionRecord`, `SignalRecord`) triples. BPE-SE is descriptive
  state, not yet a world model.
- **Learned routing.** B3 could choose models as well as budgets. RouteLLM is the comparison.
- **Memory as a model.** Admitted lessons and records as training data for a learned memory, compared with explicit
  retrieval. MemRL-style utilities and the bitemporal envelope apply.
- **Discovery loop.** Population search, AlphaEvolve-style, on the optimization tasks, packaged as a skill the harness
  can invoke.
- **Practice tasks.** Fault-injected tasks as self-generated practice (§7.5).
- **Options.** Skills extended with initiation conditions, termination conditions, expected outcomes and known failure
  conditions.
- **Autonomic properties.** MAPE-K remains a vocabulary. Autonomic capability is measured through recovery,
  calibration, adaptation and resource behavior.

## 21. Open questions

1. **Controlled-stream author model.** Decided after the Stage 0A cost table. Default: the cheapest model that passes a
   small quality check, with Opus/xhigh as a sensitivity arm.
2. **`R_max` and replicate counts,** after Stage 0A cost and latency measurements.
3. **Mandatory gates.** Which Find-Security-Bugs severities and japicmp/Roseau break classes are mandatory filters,
   rather than operator acknowledgements?
4. **Fault injection.** Which model family generates fault-injected tasks? Recommendation: a different family from the
   controlled executor.
5. **Final-set size.** VAULT size against HOLDOUT share, and the duration of the prospective window.
6. **Secret custody.** Where the assignment secret lives, and whether assignment gets its own sandbox.
7. **CI results** as H signals, where an integration exists (Stage 7).
8. **Approvals.** The daily-use approvals in §18.5, needed only before Stage 7.
9. **C12 numbers.** Initial per-call budget numbers, from parallel-track telemetry.

## Appendix A. Evidence locators

**Harness2** (`references/projects/harness2/harness2/`; paper `references/papers/harness2-2610.14224v1.txt`)

- Task facts: `core/prompts.py:296-313`.
- Library:
  - copied into sessions: `core/context.py:160-165`;
  - absent from the executor: `core/prompts.py:320-322`;
  - storage rule: `core/selection.py:495-505` and `core/library.py:115-125`.
- Budget k:
  - `core/schedule.py:641-642`;
  - `cli/_common.py:75-88`;
  - `core/recursion.py:459,500-507,576`.
- Selection pool and prompts: `core/selection.py:93-111`; `core/prompts.py:66-83,617-672`.
- Accounting: `core/ledger.py:15-33`; `core/recursion.py:310,349`; `core/spec.py:185-186`.
- Improver transport: `core/proposer.py` (`_opencode`). Executor delivery: `substrate/opencode.py`;
  `benchmarks/jobbench.py:422-494`.
- Paper:
  - definitions: lines 196–230 and 380–402;
  - Table 3: lines 631–643;
  - Fig. 7: lines 645–690;
  - same-model editors: lines 691–695;
  - Table 6: lines 1376–1393;
  - failure taxonomy: lines 1518–1592;
  - selector prompt: lines 2324–2327;
  - limitations and future directions: lines 1905–1927.

**harness-cg** (`references/projects/harness-cg/`; paper `references/papers/harness-cg-2611.28298v1.txt`)

- Root history: `src/rlm_train/env.py:349-350`.
- Depth-one sub-calls: `src/rlm_train/worker.py:153-158`.
- Budget check: `src/rlm_train/proxy.py:171-206`.
- No tool plugins: `src/rlm_train/prompts.py:144`.
- Chain gate: `experiments/sec4.3_recursion_composition/gated_chain.py:41-50`.
- LID metrics: `experiments/sec3.3_lid_trajectories/simlib/`.
- Turn-cost shaping: `training/tinker/rlm_train_tinker/algo.py:14-30`.
- Paper:
  - HarnessTax citation: lines 156–158 and 846–848;
  - shared policy: line 1155;
  - Tables 4–6;
  - LID conditions: App. D.2, lines 2749–2836.

**EvoHarness-RL** (`references/projects/EvoHarness-RL/`; paper `references/papers/evoharness-rl-2608.05446v2.txt`)

- `commit` semantics: `evoharness/plan.py:54-61`.
- Usage counts and veto: `evoharness/experience.py:181-184,373-374`.
- Reward: `evoharness/rl/reward.py:25-75`.
- Evaluation steps: `configs/eval/alfworld.yaml`.
- Tool-use logs: `training/agentgym-rl/harness/envs/webarena/bpe/prompt_scalinginter.py:117-129,215-227`.
- Bank defects:
  - `…/bpe/skill_reflection.py:304`;
  - `scripts/train_webarena_agentgym.sh:99`;
  - `…/bpe/web_skills_memory.py:116-125,792-799,849-857`.
- Paper: Tables 1, 2, 4, 6 and 9; App. B.4; App. K.

**Upstream `rlms` 0.1.3** (PyPI wheel)

- In-process `exec` in `rlm/environments/local_repl.py:557`.
- Docker and IPython-subprocess REPLs.
- No-usage error in `rlm/clients/openai.py:151-153`.
- Dollar budget in `rlm/utils/exceptions.py`.

**OpenCode v2.4.4**

- `opencode --version` → `v2.4.4`.
- `CHANGELOG.md` at tag `v2.4.4`:
  - v2.4.4: `http.request` `event.response`; `fullOutputPath`; unparseable shell commands;
  - v2.4.3: Code Mode `llm()` / `agent()`;
  - v2.4.0: plugin auto-update; `COPILOT_GITHUB_TOKEN`; plugin loading;
  - earlier v2 entries: `session.generate` tokens and cost; Copilot charged cost; background compaction; instruction
    entries.
- `/v2/openapi.json`: `session.generate` request body; `InstructionEntry.Key` pattern.
- V2 server-plugin, RPC, tools and migration documentation.

**Project**

- Pilot: [report](../work/pilot-runtime-qualification/report.md) lines 7–14; [README](../work/pilot-runtime-qualification/README.md).
- JML1 effort: [capability-frontier report](../work/capability-frontier-calibration/report.md).
- Daily memory tool: [design](../work/experimental-baseline-design/daily-memory-tool.md);
  [handoff](../work/concurrency-grader-audit/daily-memory-handoff.md).
- Brief-only BM25: `work/experimental-baseline-design/memory_contract.py:110-131`.
- Hard-coded agent: `work/support/episode_controller.py:160`.
- HOLDOUT gate: `work/experimental-baseline-design/data/readiness-gates.json`.
- Continuation S: [protocol](../work/experimental-baseline-design/protocol.md) lines 35–40.
- Analyzer configuration: `references/projects/gson/pom.xml` (pluginManagement); `.github/workflows/check-api-compatibility.yml`;
  `.github/workflows/check-android-compatibility.yml`; `references/projects/jackson-core/pom.xml`.
- Mining counts: `git log --no-merges` over the pinned Gson and Jackson-core checkouts, 2026-12-03.
- Defects4J counts: `references/projects/defects4j/framework/projects/*/active-bugs.csv`.
- Holdout-reuse literature: [literature survey](lit-survey-and-experimental-review.md) (Blum and Hardt; Dwork et al.).

## Appendix B. Reuse map

Implementation code goes under `prototypes/evoh-a/`, in four parts:

- `plugin/` — the OpenCode server plugin, in TypeScript: capture, gateway, record and replay, later BPE-SE;
- `core/` — Python: port, analyzer, consolidation, allocation, kernel, verifiers;
- `policies/`;
- `tests/`.

Protocols, data and reports go under `work/<item>/`, following project convention.

| Source | Reused for | Change needed |
| --- | --- | --- |
| `harness2/core/{recursion,selection,prompts,tree,ledger,context}.py` | Recursion engine, prompts, validation, evidence staging | §9.1 changes |
| `harness2/core/proposer.py` | Improver-session interface (`call`, harvest, retries) | New transport adapter for v2.4.4 |
| `harness2/substrate/base.py` | Host abstraction | `opencode_v2`; later `pi` |
| `harness2/core/library.py` | Code-faithful whole-library behavior | Replaced by the store adapter in B2 arms |
| EvoHarness `workspace.py`, `plan.py`, `belief.py`, `actions.py` | Verb semantics reference | Rewritten: freshness, explicit transitions, exposure logging (§10.2) |
| EvoHarness `experience.py`, `evolver.py`; path-B `skill_reflection.py` | Consolidation vocabulary; reflector payload ideas | Reimplemented (§9.5) |
| harness-cg `src/rlm_train/{worker,proxy,replay,doc_store}.py` | Leading B1 runtime candidate | Gateway shim; reservations; sandbox |
| harness-cg `experiments/sec3.3_lid_trajectories/simlib/` | LID similarity metrics | Loader for projected traces |
| harness-cg `src/rlm_train/pi/` | Pi integration reference | Stage 7 only |
| Upstream `rlms`; Prime Agent `rlm.repl` and `rlm.harness` | Alternative runtimes; schema reference | Stage 3a decision |
| `work/support/{episode_controller,session_text,snapshots,provenance}.py` | Lifecycle, projection, checkpoints, sealing | Requalify on v2.4.4; configurable agent; stable event IDs |
| `work/experimental-baseline-design/memory_contract.py` and the daily memory tool | Packaging, BM25, store contract | Store core: envelope, scopes, revisions, as-of filtering |
| `work/pilot-runtime-qualification/` | Sandbox, offline graders, judge packets | Requalify; signal-record adapters |
| Error Prone, japicmp, Roseau, Animal Sniffer, SpotBugs + Find-Security-Bugs, PIT, `jdeps`/`javap` | Assessment protocol and isolated analyzers | Pinned versions; differential baselines; finding normalization |

