# EvoH Prototype B (evoh-b): implementation plan

**Status:** implementation plan, revision 2.2, 2026-12-09. Revision 1 was revised after the design review in
[`evoh_b_review.md`](../evoh_b_review.md) (Appendix A). Revision 2.1 records the operator decisions taken after the
implementation review [`review_a.md`](../review_a.md) (Appendix B); revision 2.2 those taken after the follow-up review
[`followup_review.md`](../followup_review.md) (Appendix C). Nothing here is an experimental result. A larger evaluation will be designed and run after
implementation; §5 fixes its skeleton now.

**Inputs:**

- [`docs/evoh_prototypeA_rev2.md`](evoh_prototypeA_rev2.md), the Prototype A design.
- [`prototypes/evoh-a/`](../prototypes/evoh-a/) and its [`HANDOFF.md`](../prototypes/evoh-a/HANDOFF.md).
- Pinned references:
  - [Harness2](../references/projects/harness2/) at `6868817`;
  - [harness-cg](../references/projects/harness-cg/) at `5272afd`;
  - [EvoHarness-RL](../references/projects/EvoHarness-RL/) at `1c1e63a`.
- Recorded evaluations:
  - [`work/evoh-a-pilot/`](../work/evoh-a-pilot/)
  - [`work/evoh-p-track/`](../work/evoh-p-track/), including the
    [T1 calibration](../work/evoh-p-track/p3/calibration/README.md)
  - [`work/verified-event-kernel-stateful-calibration/`](../work/verified-event-kernel-stateful-calibration/)
  - [`work/capability-frontier-calibration/`](../work/capability-frontier-calibration/)

## What evoh-b is, and what it is not

**Description.** evoh-b is an archive-based evolutionary harness around frozen language models. It combines:

- managed experience;
- explicit LM programs;
- experimental harness-side decision learning.

It composes Harness2's task-level recursion with inheritance across tasks. Experience is retained, valued and
pruned. Decomposition is executable and editable.

**What it does not claim:**

- to reproduce harness-cg's *trained* compositional generalization;
- to reproduce EvoHarness-RL's SFT/GRPO coordination policy;
- to learn causal per-lesson values;
- to demonstrate durable recursive self-improvement.

These are hypotheses for the later evaluation, not properties of the build.

### Relationship to the sources

| Mechanism | Relationship |
|---|---|
| Harness2 task recursion (parallel "agg" and sequential "seq" modes, INV/DOM editors, composers, blind selection, reflection, whole-library copy) | **Faithful port**, run as the control arm *H2-code-faithful-on-OpenCode-V2* with a deviation manifest (§3, Tier C) |
| Direct parent inheritance, archive and strata, champion, adaptive width (B3), Fitness v2, managed retrieval | **Project extensions.** Harness2 deliberately starts every task from H0; that is a design choice, not a defect. |
| C10 required checks | **A narrower substitute** for Harness2's editable enforcement plugins (C8), not equivalent functionality |
| C11 LM programs and LID measurement | **A neurosymbolic alternative to harness-cg.** harness-cg learns orchestration in the root model's weights. evoh-b keeps orchestration in explicit, evolved programs. Whether the programs keep each call locally in-distribution (LID) is a hypothesis to measure, not an assumption. |
| Belief/Progress/Experience workspace, valued and pruned bank | **Adapted from EvoHarness-RL.** Belief is redefined as freshness-bound verification state. Bank values are outcome associations, explicitly heuristic, like the source's own Beta values. |
| B-5 visibility control | **EvoHarness-inspired learned visibility control.** The action space (a visibility arm), the learner (a contextual policy) and the objective differ from the source's SFT/GRPO policy and its shaped reward (`evoharness/rl/reward.py:1-81`). |

### Coverage of project hypotheses

| Hypothesis | evoh-b contribution | Limitation |
|---|---|---|
| H1 durable experience-driven learning | Retention mechanisms: archive, library, bank | Requires the frozen retained-learning test (§5) |
| H2 adaptive memory models | Explicit memory with statistical values | Not memory as a small adaptive model |
| H3 runtime RL | Harness-side decision learning (visibility, allocation, parent choice) | v1 learns single, randomized decisions. Within-run sequential control is later work. |
| H4 world models | None | `change_model.py` abstracts execution evidence; it is not a learned transition model |
| H5 learned multi-model orchestration | B3 allocates computation | No learned model routing or escalation |
| H6 continuous discovery | Task-driven evolutionary search | No background scheduling or algorithm-optimization loop |
| H7 transferable harness recursion | **Primary contribution** | Effect unproven until evaluated |
| H8 positive interactions | Makes the interactions possible | Being connected does not make an interaction positive |
| H9 autonomic operation | State, checks and control | No recovery, calibrated self-assessment or resource adaptation claims |

**Deferred, explicitly:**

- world models;
- local-first model routing;
- memory as a model;
- background discovery scheduling;
- the algorithm-optimization loop;
- weight training (Option C);
- within-run sequential visibility control (v2);
- randomized per-lesson causal pruning (a later arm);
- automatic daily loading or promotion.

## Operator decisions (2026-12-08)

| Topic | Decision |
|---|---|
| Fidelity | Stay faithful to the sources wherever they serve the project's goals: <ul><li>Harness2's parallel "agg" mode and cross-task library;</li><li>harness-cg's decomposition of work into calls that stay locally in-distribution, with B1's defects fixed;</li><li>EvoHarness-RL's learned decisions about when to consult state, and its pruned experience bank.</li></ul> |
| Composition | All parts are connected and feed each other. Keep things simple where possible, but the result must be an honest evolutionary harness. Every gap and defect from the Prototype A analysis is addressed. |
| Scope | Deliver the complete composition. Every learner has an off switch and a default chosen from evidence. A negative usefulness result selects a default or disables the mechanism; it never halts completion. |
| Models | Keep the current model configuration. Any new model call outside the Improver and Selector uses Luna. **The probe writer stays on Sol `#high`**: it is an existing measuring instrument, and changing its model would need separate calibration. No silent substitution. |
| Fitness | Improve the fitness signal using what is available today: conservatively, and calibrated on evidence. |
| Starting harness | <ul><li>The main arm starts each task from a parent drawn from the evolved archive (validated generic harness trees) plus library guidance.</li><li>H0 stays as a control.</li><li>H2-code-faithful (H0 plus whole library) is kept as a control, and an engineer can choose it as the start of any new session.</li></ul> |
| Learning cadence | **Block-frozen state in v1.** Inheritance and learning take effect from one block to the next (§2.1). |
| Causal ambition | **v1 values are outcome associations with explicitly heuristic pruning.** The five evidence channels stay separate (§2.3). Randomized per-lesson inclusion or omission is a later, separately designed causal arm. |
| Genericity boundary | Active parents may keep reusable domain knowledge (APIs, algorithms) and reusable procedure. Only task-instance facts are removed. Fact screening is reported with measured false-accept and false-reject rates; it is not a guarantee. |
| Decomposition | harness-cg's idea enters as editable LM programs (new component C11), invoked by the executor as tools and evolved by editors. |
| Editor shell | Editors get a shell with the context directory mounted read-write and the toolchain mounted read-only. They have direct access to *views* of their feedback signals and data; authoritative copies stay outside (§2.5). |
| C12 | A minimal per-call budget is implemented in evoh-b (B-7). |
| Daily operation | `daily start` is an explicit, opt-in experimental lane. No automatic loading and no promotion. A *research champion* chosen from DEV evidence is distinct from an *operator-promoted daily champion*, which passes daily-use gates under separate approval. |
| Faithful control | Reproduce Harness2's complete code-faithful behaviour (§3, Tier C), named *H2-code-faithful-on-OpenCode-V2*, with a deviation manifest. |
| Archive organization | Failure class × component mix is used as **provisional strata**. They are not claimed as MAP-Elites behavioural diversity until descriptors are qualified (D-3). |
| Agg width | **k=1 by default during qualification**, plus a required k=2 smoke run. k=2 becomes the research default only if its incremental quality–cost value is measured. Faithful fixed-k comparisons stay available. |
| Workloads | <ul><li>Gson DEV tasks: reverse-applied fixes, fault-injected and log/profiling.</li><li>The recorded study data.</li><li>The Verified Event Kernel tasks (VEK T01/T02) and the capability-frontier tasks (JVM1, CON1, JML1). These have little learning headroom for Luna; their role is to validate assessors and fitness against strong deterministic graders.</li></ul> |
| Spend | $75 for implementation-phase live checks (qualification spending only); most validation uses replayed and recorded data. After the initial evaluation, more spend covers agg-mode testing, persistent-archive streams, extended B1 v2 testing, and checking and tuning visibility control, the experience bank and LM programs. |

## Motivation: what Prototype A lacks

Prototype A ported Harness2's **sequential** per-task loop at k=1 faithfully. It also has strong infrastructure:
the gateway, record and replay, provenance, redaction, an accurate Belief component, and keyed task assignment.
The Prototype A analysis (2026-12-08) found these gaps.

**Harness2**
- Parallel "agg" mode is missing.
- The cross-task library is never filled: one library per task per arm, or a pilot with a single task.
- Selector and reflector run on a different model from the author. This is a fidelity deviation, not a design defect.
- Editors have no shell.
- C5 subagents are advertised to editors but rejected at validation.
- The INV "ignored invariant" lever was rewritten from an enforcing plugin hook to an advisory script.
- The executor differs from Harness2's OpenCode adapter: 128-step cap, 1500 s timeout, no retry when nothing is
  delivered, and reasoning removed from trajectories.
- The adapted round-1 prompt tells the composer there is 1 base rollout when there are 2.
- The accounting identities only count labels, so they cannot catch missing work.

**harness-cg**
- Only the REPL worker is used. Decomposition into locally in-distribution calls is not built anywhere.
- B1's root sees only its last four observations, each cut to 500 characters. It is never told its budget, and is
  told to use small slices.
- B1's semantic output is cut to 240 characters.
- Intervention evidence is never produced, so every edit row comes out `confounded`.
- The REPL runs without a sandbox.
- `rlm_query`'s one win cannot be attributed to the RLM: the Code Mode arm shares the same evidence loader. A code-only
  REPL call is not itself a defect, and sub-call count is not a success metric.
- LID telemetry never informs a decision.

**EvoHarness-RL**
- Nothing learns when to consult state.
- The experience bank only accumulates. Phase 4 consolidation ops: add 67, update 19, merge 1, archive 0.
- Evidence channels are inverted: harm is assigned at creation.
- The experience block can render empty once one lesson exceeds the cap.
- UPDATEs append text without limit.
- The loop guard is dead code.
- Belief can be closed by a targeted test run.

**Evolution and composition**
- No population, archive, inheritance across tasks, or champion.
- B3 never acts, its labels score missing outcomes as 1.0, and its cost weights are about two orders of magnitude off.
- B2 retrieval found nothing in 33 of 33 attempts.
- Stages 4–6 are scaffolds.
- The three systems sit side by side rather than feeding each other.

**Fitness.** Selection relies on T0 checks and a blind selector, which chose a worse run in 3 of 7 informative
decisions. Yet 139 of 161 failed Phase 4 runs passed T0.

The T1 calibration ([`p3/calibration`](../work/evoh-p-track/p3/calibration/README.md)) covers 172 runs from 33 tasks.
Among the 139 that passed T0, hidden-failure AUCs (0.5 = chance) are:

| Signal | AUC |
|---|---|
| Generated tests | 0.41 |
| PIT | 0.38 |
| SpotBugs | 0.51 |
| JaCoCo | 0.60 |
| "No fuzz delta" | 0.64 |

- The override-completeness rule flags only runs that T0 already fails.
- Most hidden failures that pass T0 are incomplete fixes, which analyzers that look only at the change cannot see.

## 0. Ground rules

| Topic | Rule |
|---|---|
| Location | Copy evoh-a to `prototypes/evoh-b/` and freeze evoh-a as the historical artifact. Every comparison arm runs inside evoh-b: stock, H2-code-faithful-on-OpenCode-V2, and evoh-b with individual mechanisms switched off. |
| Models | Existing roles keep their current models: Opus author (`#high` since 2026-12-11; `#xhigh` before); Sol selector, reflector, consolidator, B1 root and probe writer; Luna executor, test-writer and sub-calls; Kimi reviewer. **Every new role defaults to Luna**: fact splitter, lesson deduplicator, sub-call cross-checker, preservation-test writer and LM-program sub-calls. All are configurable in `evoh.toml`. |
| "Learned" | Model weights stay frozen. Learning happens in harness-side statistical models: the visibility policy, fitness feature weights, outcome-associated values, parent selection and the B3 policy. All update only at block boundaries (property P7). |
| Data use | Development uses DEV tasks only. VEK, JVM1, CON1, JML1 and composed tasks join the manifest as forced-DEV addenda. HOLDOUT and VAULT stay untouched for the later evaluation. |
| Simplicity | <ul><li>One archive.</li><li>One store with scopes.</li><li>**One fitness interface** with task-applicable features; a missing feature is never treated as zero.</li><li>One visibility policy.</li><li>One stream runner, serving both executor and improver streams.</li><li>B1 (adaptive orchestration) and C11 programs (deterministic orchestration) share one worker and gateway, but remain distinct execution models.</li></ul>Every mechanism has an off switch. |
| Evidence language | Use the labels and channels of §2.3. Acceptance distinguishes five levels (§2.4). Development gates in this plan reach levels 1–3 only. |
| Spend control | Budgets are enforced by reservations in observable units (requests, maximum output tokens, wall time). Dollar figures are conservative estimates, and unknown charges are recorded explicitly. A dollar cap cannot be strictly guaranteed. |

## 1. Target architecture: how the loops feed each other

```mermaid
flowchart TB
  subgraph STREAM["Block end: atomic, resumable commit, DEV labels allowed"]
    CAND[(Candidate archive: derived generic trees)]
    ARCH[(Active archive: validated generic trees, lineage, strata, values)]
    LIB[B2 library and lessons]
    BANK[(Executor experience bank: channels, heuristic pruning)]
    REFIT[Refits: fitness version, visibility policy, parent selection, B3]
  end
  subgraph TASK["Within a task: reads the block-start snapshot"]
    PARENT[Start: archive parent, H0 or H2-code-faithful] --> BASE[b base runs]
    BASE --> B1[B1 v2: change model, then adaptive analysis]
    B1 --> B3[B3: width, depth, purchases]
    B3 --> POP["agg: 2k INV/DOM candidates, then k composers, or seq rounds"]
    POP --> FIT[Fitness v2: gates, candidate-independent tests, advisory features]
    FIT --> SEL[Select: gates, probe dominance, rank, Sol selector]
    SEL --> REFL[Reflect: lessons or NO_ENTRY, derive generic tree, re-execute it]
  end
  subgraph EXEC["Within a run: executor"]
    VIS[Run-start visibility arm]
    PROG[C11 LM programs and C5 handoff]
    BPE[Belief / Progress]
    C10[C10 required checks]
    C12[C12 per-call budget]
  end
  ARCH --> PARENT
  LIB --> POP
  BANK --> VIS
  EXEC --> FIT
  REFL --> CAND
  CAND -- validated --> ARCH
  REFL --> LIB
  EXEC -- telemetry, LID diagnostics --> ARCH
  EXEC -- telemetry --> REFIT
  FIT -- DEV labels --> REFIT
  REFIT --> FIT
  BANK -- promotion candidates --> LIB
  POP -- edits C9, C10, C11 --> EXEC
```

### Generic harness tree

**The generic harness tree** is the inheritable part of a harness: components C1–C7, C9 (coordination policy), C10
(work policy, including required checks), C11 (LM programs) and C12 (per-call budget), with every task-instance fact
removed. It extends Harness2's harness tree (`Tree = dict[str, str]` over components C1–C8) with the declarative
policies and LM programs, and drops C8 plugins.

- It may keep reusable domain knowledge and reusable procedure.
- It is a **derived artifact** with its own content identity and lineage edge. It never borrows the fitness of the
  task-specific tree it came from (D-1).
- Task-instance facts are kept as `TaskFact` records and are never inherited.

### The ten couplings that make this one system

1. **Fitness drives selection.** Executor runs produce a fitness report, which drives selection within the task.
2. **Derivation.** The selected task-specific tree is preserved. A generic candidate is derived from it and enters the
   **candidate archive** with a new identity and lineage edge.
3. **Inheritance.** A generic candidate becomes an **active parent** only after it has been validated and re-executed.
   Tasks in later blocks start from active parents.
4. **Parent value.** DEV hidden labels, read between tasks, update the parent's stratum-adjusted absolute and
   incremental value. Components are credited only from intervention-supported evidence.
5. **B1 feeds the loop.** B1's change model and divergence findings feed editors, fitness features and B3 features.
   Intervention-supported rows feed B2 admission and component credit.
6. **Editors shape the executor.** Editors change C9 (bounded anchor, exploration and priors), C10 requirements and C11 programs,
   which changes what the executor does.
7. **Executor telemetry flows back.** Visibility decisions and propensities, program reliability and LID diagnostics
   flow back to editor contexts and archive diagnostics.
8. **Promotion candidates.** Executor lessons with positive outcome association on at least two tasks become
   **promotion candidates** for the improver library (an explicit, evidence-citing operation, not a causal claim).
   Editors may encode them as skills or programs.
9. **Visibility learning.** The visibility policy learns from randomized, logged run-start choices. Lesson values stay
   outcome associations and drive heuristic pruning. Randomized treatment effects are reported only where a declared
   randomized contrast exists.
10. **Fitness recalibration.** Fitness feature weights and inclusion are refit on DEV labels at block ends and become
    the next block's fitness version.

## 2. Cross-cutting contracts

### 2.1 Timescale and snapshot contract (block-frozen)

**Block start**
- Snapshot the arm's state: active archive, library, experience bank, visibility policy, parent-selection model, fitness
  version and B3 policy.

**Within a block**
- Every task reads only the snapshot.
- New artifacts are written to **staging** only: candidate generic trees, lesson candidates, channel events, labels and
  telemetry.
- No learner state changes.
- A derived generic tree is re-executed on its origin task as the task's final, explicitly budgeted step (D-1). Its
  results are staged too.

**Block end.** One atomic commit, in task-time order:
1. Settle D-class labels for DEV tasks.
2. Admit or reject candidate generic trees.
3. Consolidate the B2 library and the experience bank, and prune.
4. Update archive values, strata, the research champion and promotion candidates.
5. Refit the fitness version, visibility policy, parent selection and B3.
6. Publish the new snapshot.

**Durability (revised 2026-12-09)**
- The stream is defined once (`stream.json`): its identity (arm, models, mechanisms, configuration and infrastructure
  digests, including the Python harness) and its blocks with their task membership. Each task record binds a digest of
  the task's contents (metadata, briefs, start state, hidden tests), its band and its failure class. A resume must
  request exactly the defined tasks (checked against the stored membership, so blocks keep their boundaries) or it is
  refused before anything runs; tasks are added only by an explicit append, as new blocks after the existing ones. A
  task whose bundle changed is refused when it starts.
- One process writes a stream, and within it one thread; the writer lock is taken before the budget ledger is opened.
- All learned state lives in immutable versions. A block reads version *i*; its commit copies version *i*, applies the
  block there, flushes it, renames it to version *i+1* and then atomically switches the current pointer. A crash at any
  point leaves a complete current version, and recovery rolls forward or discards the partial copy, so evidence, values
  and credit are applied exactly once (property P20). The protocol is model-checked in `prototypes/evoh-b/formal/`.
- **Commit-time model decisions are journaled (revision 2.2).** The consolidator and deduplicator answers a commit buys
  are recorded durably outside the temporary copy, keyed by role, stream identity and exact inputs, and a retried commit
  replays them. The published state is therefore a function of the staged evidence and the journaled decisions; only
  the call in flight at a crash can be bought twice. These calls consult the stream's spend guard.
- A block whose tasks did not all finish (a failure or the spend cap) is not committed; its staged evidence is kept and
  the block completes on resume, or an operator closes it explicitly with the unfinished tasks recorded as skipped.
  Every attempt of a task has its own directory and run ids, so an earlier attempt's artifacts are never overwritten.
- **Continuing from published state (2026-12-11, Decision F).** A new stream may start from another stream's published
  version (`evoh stream --from-state <stream>/state/vNNNN`). Its `v0000` copies the published version (archive,
  experience bank, improver store, library, learners, fitness rows and snapshots), records full multi-hop lineage and
  the infrastructure epoch boundary in `v0000/commit.json` and `stream.json`, leaves the source version unmodified, and
  flags earlier-epoch lessons and archive parents as `unvalidated_for_epoch`.
  Review remediation: a continuation persists its own operation namespace in `v0000/commit.json`.
  Archive promotion, bank consolidation/pruning and learner refits use this namespace, not the reused
  local `block-000` name. Imported idempotency histories stay intact. B3 retains its learned statistics
  but takes the new stream's requested execution mode and exploration setting.
  Per-task archive records (H0 outcomes, parent credit) are keyed by the same namespace and tagged with their epoch:
  a continuation that re-runs a task the source chain committed records the new outcomes as new evidence, and
  `v0000` (`source_task_ids`), the commit summary and `stream_report.json` (`repeated_source_tasks`) report the
  repeat (operator decision, second review of 2026-12-11).
- Durability beyond published state is best-effort in this prototype (operator decision): staged evidence and raw
  trajectories are written atomically but not flushed individually.

**Consequence.** Inheritance runs from one block to the next, never within a block. With about 60 DEV tasks in blocks of
5, the archive updates about 12 times per stream. That coarse granularity is accepted for v1. Task-boundary artifact
admission with block-boundary refits is a possible v2.

### 2.2 Identity stamp

Every run and every decision records:

- the infrastructure and model epoch: host, models, toolchain, assessment protocol;
- the parent tree ID and candidate tree ID (content hashes);
- the store snapshot;
- the fitness version;
- the visibility-policy, parent-selection and B3 versions;
- the C9, C10 and C11 schema versions and program content hashes;
- the randomized action and its propensity.

**Editor changes to C9/C10/C11 are tree identities, not new epochs.** Program reliability and LID data are keyed by
program content hash and stay usable across trees. A new epoch opens only on an infrastructure change.

### 2.3 Evidence channels and labels

Used everywhere: B1, B2, the experience bank, the archive and promotion. Five channels are always kept separate:

| Channel | Meaning |
|---|---|
| Exposure | Shown to the model |
| Observed application | Evidence of use: a skill loaded, a program called, a lesson cited |
| Outcome association | Outcomes of runs where it was applied |
| Randomized treatment effect | Only where a declared randomized contrast exists, with a stated estimand and estimator |
| Intervention-supported effect or harm | Ablation, or a demonstrated regression |

- **Row and claim labels:** `association`, `confounded`, `inconclusive`, `intervention-supported`.
- A failed run that applied an item is **negative association, not harm**.
- `NO_ENTRY` is a legitimate reflection outcome. No mechanism is required to produce lessons.

### 2.4 Acceptance levels

1. **Software correctness:** tests, replay and mock-provider runs.
2. **Mechanism exercised live.**
3. **Predictive usefulness** on recorded or DEV data.
4. **Causal contribution:** randomized or interventional.
5. **Retained improvement:** frozen future-task tests (§5).

Implementation-phase gates reach levels 1–3. Levels 4–5 belong to the later evaluation.

### 2.5 Sandbox and authority boundary

- **Authoritative data stays outside the editor sandbox.** Evidence, graders, hidden tests, fitness reports and archive
  records stay outside the writable editor context. The context holds **views** (copies). Only `context/harness/`
  (and `output/`) is harvested, and every harvested artifact is revalidated independently.
- **Custom tools enforce their own permission checks.** `evoh_shell` and `evoh_program` do not rely on OpenCode tool
  permissions.
- **Sub-call broker.** It enforces:
  - role and model allowlists;
  - task ownership;
  - per-call reservations;
  - input and output size limits.

  The bind-mounted socket is a capability, scoped to one task and one role.
- **Resource limits** use cgroups. CPU, memory, time and process-count limits cover child processes and the aggregate
  of concurrent builds. Where cgroups are unavailable (no user systemd bus), rlimits plus a process-tree watchdog are an
  accepted fallback for DEV qualification; the sandbox mode is part of the infrastructure identity and every report.
- **Generated tests, scripts and programs are untrusted code.** They run only inside the sandbox. This includes every
  kernel-run build or test of candidate code: T0, the baseline, hidden evaluation, candidate-independent tests and T1
  workers. A missing Bubblewrap fails closed.
- **Residual risk (accepted 2026-12-09).** The executor's own OpenCode shell runs on the host, in an isolated workspace
  outside the repository, as in Prototype A.

## 3. Work by tier

### Tier A: validity and defect fixes (no provider spend; done first)

| # | Fix | Where (evoh-a locators) | Accepted when |
|---|---|---|---|
| A1 | Held-out routing: every runner reads the frozen manifest, refuses non-DEV tasks for learning arms, and takes real group IDs. Stage 6 checks VAULT single use before running anything. | `pilot.py:255,640,713`, `author_study.py:178-182`, `stage6_eval.py:112-134` | A planted HOLDOUT or VAULT task is refused; the reuse test passes |
| A2 | Study workspaces move outside the repository | launcher, `stream.py` | Captured system prompt contains no `.opencode` skills |
| A3 | `evohNoTools` on every exact-input role call; replay fixtures re-recorded | `improver_adapter`, `rlm_runtime`, B2, judge, `daily_memory` | Every captured role request has no tools |
| A4 | B3 labels: missing or inconclusive outcomes are excluded; the graded label includes pass-to-pass regressions; cost in ledger dollars by role; λ declared in the protocol; features written to `AllocatorDecision.detail`; `NestedTaskLog` persisted with a loader; real block IDs | `b3_allocator.py:155-156,290-310` | Labels recomputed on the 11 recorded logs |
| A5 | Memory: render skips lessons that don't fit instead of stopping; UPDATE length capped; channels follow §2.3 (nothing recorded at creation; application only from observed use); `derived_under` filled in; "reproduce" removed from stop words; channel folds no longer grow revision IDs | `memory_backend.py:207`, `b2_library.py:717`, `p_studies.py:440`, `store.py:44,523` | Phase 4 stores re-folded: no empty renders, IDs stable |
| A6 | Editor prompts: correct base-run count, consistent "final" / "next round" wording, wider check for leaked round counts (P12 lint) | `prompts_v2.py` | Prompt snapshot tests |
| A7 | Recursion bookkeeping: <ul><li>partial summary written on the spend cap;</li><li>`run_prefix` on all arms;</li><li>base runs included in P2 manifests;</li><li>T0-gate bookkeeping fixed;</li><li>errors recorded in the code-faithful arm;</li><li>mixed-pool fallback;</li><li>a **held** task reservation, released as work settles;</li><li>accounting reconciled against ledger events instead of label counts.</li></ul> | `recursion_v2.py`, `h2_selection.py:135-151` | Fault-injection tests |
| A8 | REPL sandbox: Bubblewrap on by default, no network, sub-calls through the §2.5 broker, clean environment, worker copied to a temporary directory | `rlm_runtime.py:524-546` | Containment controls |
| A9 | Belief and Progress loopholes: a verification records its scope (targeted vs full suite); abandoned obligations reopen on a new failure; a newer pass no longer reopens verified subgoals | `executor_state.py:375,418-432` | Planted-history tests |
| A10 | Live verifiers: P1, P5, P7 and P11 called during runs; P4 against real caps; P6 as a real request comparison; P9 and P10 on the real manifest format | `verifiers.py` | Verifier report produced for every run |
| A11 | Smaller items: <ul><li>B1 notes made consistent with its contract;</li><li>replies without a code fence are not executed;</li><li>the `rlm_tool` ledger bypass (`replayed=True`) removed.</li></ul> | various | — |
| A12 | Project record: <ul><li>reconcile `project.md` with Prototype A, the P-track work, this scope and the operator decisions;</li><li>fix documentation drift: the missing `followup_review.md`, the B3 claim in the README, the stale P-track README line.</li></ul> | `project.md`, READMEs | Operator review |
| A13 | **Deduplicated run registry** keyed by task, group, run and artifact. It records each run's signals, labels and source study, so the 172 calibration runs, 126 recorded runs and 176 calibration runs are counted once. | new `core/registry.py` | Registry counts match the source reports with no duplicates |

### Tier B: fitness v2 and components that produce a signal

#### B-1 Fitness v2: conservative and calibrated on evidence

New module `core/fitness.py`.

**Interface.** One `FitnessReport` per candidate:

- **Gates**, each `pass`, `fail`, `inconclusive` or `not-applicable`.
- **Features**, each a value or `missing`, applicable by task type. Missing is never zero.
- **Provenance** for every gate and feature.

Maven-based features (JaCoCo, PIT, Gson fuzzing) do not apply to the script-based frontier tasks. OpenJML gates apply
only to JML/VEK tasks.

**Trusted mandatory gates**
- T0 (assessment v2).
- Task-type verifier gates:
  - OpenJML ESC and feasibility plus the task guard's edit check, for VEK and JML1. Inconclusive is not a pass.
  - The public checks, for the frontier tasks.
- The bytecode override rule becomes an advisory diagnostic: on the corpus it flags only runs that T0 already fails.

**Candidate-independent tests: the central new signal.** They are written from the brief and the starting code before
any candidate exists, so they cannot endorse a candidate's own mistake.

- **Reproduction probes.** One per plausible reading of the brief, written by the existing probe writer (Sol `#high`)
  and mechanically validated on the starting code.
- **Preservation tests.** Written from the starting code by the existing test-writer, in a new start-state mode (Luna).
  They must pass on the base.
- **Entry-point reproductions.** For the API named by the brief, sibling, overloaded and delegating entry points are
  enumerated deterministically (change model and `locate_entry_points`). One reproduction is generated per entry point.
  This targets the partial-fix failure class.

**Probe dominance gate**
- Only validated Sol reproduction probes and preservation tests participate in hard dominance. Luna
  entry-point tests remain scored, with descriptions, as advisory checks (2026-12-11 selection audit).
- A candidate is removed only if another candidate passes a **strict superset** of its valid readings.
- When readings are legitimately alternative, as on `gson-b8bc58254c` where each candidate passed a different reading,
  no candidate dominates and the gate abstains.
- On `gson-56283e3343` the correct candidate dominates.

**Candidate-conditioned tests** (the existing diff-based test-writer) stay **advisory**:
- provenance kept per source candidate;
- a candidate is never scored on its own tests;
- tests deduplicated, with equal weight per source candidate;
- a leave-one-source-out sensitivity check;
- consensus is never treated as an oracle.

**Advisory features**, each admitted to ranking only after it shows incremental selection value on the registry:
- JaCoCo coverage of changed lines;
- "no fuzz delta" (polarity reversed);
- PIT (aimed at regressions, finalists only);
- new SpotBugs findings;
- agreement between replicates of a final;
- effort and cost.

None is treated as a correctness guarantee.

**Selection**
1. Mandatory gates.
2. Probe dominance.
3. Conservative ranking on admitted features.
4. The existing Sol selector chooses among the remaining candidates. When fitness is uninformative, the selector
   decides exactly as today.

**Rules on candidates and pools**
- **All ineligible.** If no candidate passes the mandatory gates, deliver the exact incumbent (the base run with the best
  T0 result) and record "no eligible improvement". The faithful arm keeps Harness2's own rule.
- **Originals are immutable.** Retries and replicates are explicit, budgeted *additional* candidates (B3 purchases),
  never replacements.

**Fitting and validation**
- Fitting uses the deduplicated registry (A13): 172 runs from 33 tasks with T1 signals. The 110 fault-calibration runs
  are extended with deterministic workers at zero spend.
- Groups stay together. Validation uses both leave-group-out and forward (time-ordered) splits.
- The 7 recorded informative selection decisions are **regression fixtures**, not validation.

**Metrics.** Primary:
- selection regret against the best candidate in the pool (graded hidden outcome);
- false gate exclusions;
- selected full-pass rate;
- regressions;
- evaluation cost.

AUC and Brier are secondary. "The gate never removes a hidden-passing run" is a finite regression check, not a promise.

**Versioning.** The fitness version is frozen per block and refit only at block ends, on DEV labels only (P18).

#### B-2 B1 v2: structured analysis without overstated attribution

**Deterministic first.** New `core/change_model.py` builds a per-run change model:
- bytecode API delta;
- normalized diff hunks;
- touched methods and entry points.

On top of it:
- **Cross-run agree/disagree table.**
- **Divergence finder.** Runs are aligned by LCS over normalized `(tool, target file or test)` event keys. The first
  divergence is the first unmatched event before the runs' outcomes differ.

A diff difference is an **observation, not a mechanism**.

**Adaptive root (Sol), with a C12-style budget**
- The last N turns are kept verbatim, plus a structured summary of earlier turns.
- Bulk data stays in REPL variables.
- Output is capped at 20K characters per turn, and omissions are logged.
- The budget is stated in the contract: 32 sub-calls, batched.
- The root interprets divergence points only.
- **Output limit and cut-off replies (operator decision, 2026-12-11).** At 4096 output tokens per root reply
  (reasoning included), 24 of 29 live evoh-b analyses ended with a reply cut off mid-program and only 5 set an answer.
  - The root now gets 16384 tokens per reply; sub-calls keep 4096.
  - A reply whose `repl` block never closed and does not parse is not run; the root is told it hit the limit.
  - The last turn asks for a short block that only assembles the answer from existing variables.
  - The root's raw answer is logged before validation, so effect claims the filter downgrades stay auditable.
- **Step 7 follow-ups (operator decision, 2026-12-11).**
  - The root has 5 turns (6 before; every Step 7 analysis used all 6, at about $0.28). The turn before the last says
    one turn remains.
  - A closing fence glued to the next block's opening fence on one line still closes the first block.
  - A failed sub-call (for example a slice answer that is not JSON) makes the report `incomplete` only when the
    root's answer lacks a run summary or an edit result; otherwise it is logged as a recovered omission.
- **Workspaces for recorded runs.** `evoh live-check b1-l3` (the Phase 4 L3 harness) analyzes recorded runs with their
  workspaces rebuilt from the task start state, as live streams do with their own runs. The change model then sees
  method bodies and not only hunk headers (for example the `JsonPrimitive.equals` body change on `56283e3343`).

**Other changes**
- The 240-character cut is removed.
- **Labels follow §2.3.** No effect claim is made without intervention evidence.
- **Intervention rule (updated 2026-12-11, Decisions A and B).** Leave-one-out ablations of adopted components run as a
  fixed, logged (non-randomized) step of every main-arm task whose selected tree differs from its parent (default up to
  4 components, executed in parallel, with an `ablations` off switch), before generic derivation. Each component uses
  at least 2 valid replicates each for the unablated and ablated trees; a row is labelled `intervention-supported`
  (`estimand: "leave-one-out"`) only when every valid replicate agrees in direction and the graded difference is at
  least δ (0.10); otherwise it is `inconclusive`.
  - **Reference and cap (second review, 2026-12-11).** The unablated reference is two fresh replicates of the selected
    tree: the selected run won selection, so it would bias the reference upward. The cap applies to testable
    contrasts, the largest changes (added plus removed lines) first; untestable contrasts cost nothing and are
    always recorded; components the cap leaves untested are logged with the reason.
  - **Add-one contrasts (Decision B).** When a multi-component bundle beats the base mean by at least δ, every
    testable leave-one-out contrast had valid replicates (an untestable one does not block the others), and no
    leave-one-out row was `intervention-supported` (redundant components), add-one contrasts (`parent + component`, 2 Luna replicates each, in parallel) run against the task's
    base runs. They are labelled as a separate `estimand: "add-one"`, feed B2 reflection and component credit, and
    preserve the prior leave-one-out summary in `intervention_evidence`.
  - The rationale is evoh-a's near-determinism under a fixed harness (10 of 10 cells agreed). That evidence came from
    few tasks, so the rule is conservative.
  - **Content binding (review remediation, 2026-12-11).** Post-selection rows are constructed from the
    exact parent-to-selected component diffs, with before/after content hashes, actual contrast-tree
    hashes, changed paths and run/evidence pointers. A composer's result never upgrades a different
    INV/DOM edit merely because the path matches. B2 reflects on these selected-content rows, and only on the
    selected components, in every main-arm configuration: with ablations switched off the rows simply stay
    unsupported (second review, 2026-12-11). The original B1 observations and hypotheses are not rewritten.
  - Every contrast is preflight-validated using the substrate's trigger normalization. Activation
    changes are recorded in its changed-path scope; `auxiliary_paths` lists the paths outside the target
    component (removing an always-on file, or adding a skill alone, inserts generic trigger lines into
    `guardrails.md`). A dependency contrast that cannot form a valid
    single-component tree is explicitly `inconclusive`/`untestable` before dispatch, not a failed
    replicate or evidence of harm. A no-op caused by normalization is untestable too.
  - Parallel intervention completion is collected incrementally. A spend cap retains completed runs,
    exact tree identities, partial contrast rows and any already-supported credit in staged evidence;
    missing or unstarted replicates stay missing. The unfinished task still blocks normal commit.
  - **Run roles.** Ablation and add-one runs (`intervention`) and re-execution runs (`reexecution`) are tagged in
    their registry rows (`metadata.run_role`) and telemetry. They record no executor-bank events and stay out of
    the Fitness v2 refit's pools and training rows: they were never selection candidates (operator decision,
    second review of 2026-12-11). They remain in cost, LID-reference and visibility diagnostics.
- **Agreement is not correctness.** A second Luna judgment is labelled agreement, not independent evidence.
- B1 is **adaptive orchestration**, distinct from deterministic C11 programs. They share the worker and the gateway.

#### B-3 B2 improver library

- On DEV tasks, after selection is committed, the reflector receives D-class outcomes and fitness reports.
- It writes **at most one** lesson candidate per component, only where evidence supports it. `NO_ENTRY` is legitimate.
- Applicability metadata comes from task features, and retrieval queries are built from those features rather than
  brief text.
- The consolidator (Sol) can ARCHIVE, and there is a cap on active lessons.
- Ranking uses outcome association as an explicitly heuristic value. Intervention-supported evidence is reported
  separately.
- **Details from the lifecycle evaluation (2026-12-10).**
  - The reflector receives the component's whole diff, bounded at 12,000 characters with a truncation note.
  - Retrieval scores each lesson's domain, task type and applicability together with its cue and procedure.
    Feature-built queries then reach lessons whose model-written text names none of those features.
  - An editor's citation (`applied-lesson: <id>`) counts when a shown lesson id directly follows the marker, in
    any case, with markup, punctuation or a list around it.
  - **Base-relative outcome association (2026-12-11, Decision C).** Improver-lesson outcome association compares the
    stage's settled candidate outcome against the task's settled base-run mean with declared margin δ = 0.10:
    positive when `q - base_mean >= δ`, negative when `q - base_mean <= -δ`, and neutral when `|q - base_mean| < δ`.
    Neutral applications (and applications without settled candidate/base labels) record exposure and application only,
    with no outcome association.
  - A negative intervention-supported row (removing the component helped) supports no lesson. This is a
    deliberate limit: the library learns only what helped.
  - Fixed ablations and add-one contrasts (B-2, Decisions A and B) supply intervention evidence directly on every
    main-arm task whose selected tree differs from its parent; `--force-ablations` stays only as a legacy alias.

#### B-4 Executor experience bank: managed and heuristic

- Five channels (§2.3), recorded from the task's own executor runs only. Ablation, add-one and re-execution runs show
  lessons only because they are deliberate contrasts of (often degraded) trees, so they record no bank events
  (operator decision, 2026-12-11).
- **Value** is outcome association only: a Beta over associated outcomes, labelled heuristic, not causal.
- **Pruning heuristic:**
  - decay;
  - archive below a value threshold once exposure and application counts reach a minimum;
  - an active cap (initially 24);
  - deduplication by meaning (Luna);
  - a length cap per lesson.
- **Retrieval** is two-phase: a BM25 shortlist, then reranking by value.
- **"Support" decisions** are stored, not just logged.
- **Promotion candidates** (D-5) need positive association on at least two tasks.

**Later causal arm** (not in v1):
- randomized per-lesson, or declared-bundle, inclusion or omission;
- a stated estimand Δ_l(x) = E[Y | do(show l), x] − E[Y | do(omit l), x];
- IPS or doubly robust estimation, reporting weight clipping, effective sample size, overlap and task-level dependence.

#### B-5 Learned visibility control v1 (EvoHarness-inspired)

**One randomized decision per task, at the start of its first run (revised 2026-12-09).** The visibility arm is one of
`none`, `view`, `lessons` or `view+lessons`, rendered after the conversation history, and applies to every executor
run of the task: base runs, candidates, replicates and re-executions. Behaviour within each run is then fixed by that
arm: positional anchors, and which verbs are available.

- **Why per task.** Randomizing each run would make the candidates of one selection differ in visibility arm as well as
  in harness, which would confound selection and fitness.
- **One learning row per task (revision 2.2).** Tasks are weighted equally. The row's reward comes from the task's base
  runs only: their number is fixed before any B3 decision, whereas how many candidates, replicates, re-executions and
  ablations run depends on the treatment. Quality is the mean over base runs with a settled label, T0 counts as passed
  only if all of them passed, and cost is their mean ledger cost. Every run's own row (T0, graded quality, cost) is
  kept as a diagnostic. This estimand may be revised after evaluation.
- **Missing labels stay missing.** A run without a settled hidden label is excluded, never scored as 0; a task with no
  settled base-run label contributes no row.
- **State placement is fixed (revision 2.2).** State is rendered after the conversation history. C9 may not change it
  in this prototype, because the offline evidence covers only that placement; the decision may be revisited.

**Policy**
- A contextual policy over **fixed kernel features**:
  - task type and band;
  - retrieval top score and whether retrieval found nothing;
  - the parent tree's stratum;
  - prior visibility outcomes for that parent.
- Arms are chosen by softmax over posterior-mean scores, mixed with an exploration floor ε. **Propensities are the
  explicit mixture probabilities**, not posterior densities.

**Reward.** R = Q − λ·C_norm, with:
- **Q:** the graded DEV hidden outcome, T0-gated, settled at block end. It is the only quality term, so fitness and label
  are not double-counted.
- **C_norm:** the run's ledger cost divided by the stock-run cost on the same task (measured stock runs from the
  registry; a declared default only when none exist, and labelled as such). This is observable; no counterfactual step
  count is needed.
- **λ:** declared in the protocol.

**Rules**
- Updates happen at block ends only.
- **C9 may edit** the positional first-turn anchor, exploration (`epsilon`, `temperature`), arm priors and recall depth,
  within declared bounds; one schema is enforced at validation and at run time, and an invalid file is rejected as a
  whole. C9 has no trigger mechanism in the runtime, so triggers are not editable (revision 2.1), and state placement
  is a fixed kernel setting (revision 2.2).
  Kernel features are fixed. C9 versions enter the identity stamp.
- **Offline data.** RQ-A1 (21 tasks × 5 arms) and the experience 2×2 study support direct-method offline evaluation of
  run-start policies. Caveat: Phase 4 rendered state into the system prompt; p4b's after-history placement covers only
  4 tasks. Replaying other traces counts as software validation only.
- **v2 (later):** micro-randomized decisions within a run, with a sequential evaluation method.

#### B-6 C10 required checks: bounded revision with an explicit outcome

**Lifecycle**
1. `finish_requested`.
2. Are the required checks current and passing in Belief?
   - Yes: accept.
   - No: one bounded continuation (configurable up to 2), then check again. Still unmet: `invalid_delivery`. The
     deliverable is still scored, but flagged incomplete.

**Rules**
- **Trusted check types only.** Kernel-defined verification kinds with fixed commands and configurations: compile, the
  module test suite, a targeted test class, OpenJML ESC for JML tasks.
- Scope and freshness come from Belief (A9).
- **Test checks are judged against the start state (2026-12-09, found live).** A test run passes a check when it
  introduces no new failure: every failure must be named and must already fail on the kernel's pristine T0 baseline.
  The continuation prompt names those start-state failures. Example: Gson's `EnumWithObfuscatedTest` fails on every
  start state under a plain `mvn test`.
- The number of requirements is bounded.
- Impossible or arbitrary checks are rejected when the tree is validated.
- Pending tools and background subagents count as "not current".

This is a narrower substitute for Harness2's enforcement plugins, and is listed in the deviation manifest.

#### B-7 C12 per-call budget (minimal)

**Enforced in the `context` hook**
- caps on rendered state, lessons and program listings;
- a cap on always-on harness text (24,000 characters, as in Harness2);
- history handled through compaction settings.

**Elsewhere**
- The B1 root history cap (B-2).
- Logged omissions and per-call input-composition telemetry.

**Accepted when:** no request exceeds its caps, every omission is logged, and provider caching is preserved.

#### B-8 RQ-A2 fairness

- The `none` arm gets the same JFR and evidence loader as the tool arms.
- Every `rlm_query` turn is logged.
- Neither sub-call count nor use of the code-only path is a success metric.

### Tier C: Harness2 fidelity

| Item | Plan |
|---|---|
| **Parallel "agg" mode** | Port `run_parallel` from `harness2/core/recursion.py:354-460`: 2k independent INV/DOM candidates from shared evidence, then k independent composers, then k finals, plus the diversity metric. The vendored prompts already handle `k` and `index`. **k=1 by default during qualification.** At k=1, agg and seq are identical, so agg is qualified by the required k=2 smoke run. k=2 becomes the research default only if its incremental quality–cost value is measured. |
| **Cross-task library** | One library per (stream, arm, domain), trimmed to tasks in earlier blocks, and kept across the stream. The faithful arm gets the whole-library copy; the main arm gets an archive view plus lessons (Tier D). |
| **H2-code-faithful-on-OpenCode-V2 contract** | <ol><li>H0 start on every task.</li><li>Whole-library delivery to the same upstream consumers: proposers and composers only.</li><li>Label-free selection and reflection, on the author model.</li><li>Code-faithful finals-only pool.</li><li>Faithful schedule and 4k/3k accounting, for both agg and seq.</li><li>No B1, B2, visibility-control, fitness, C10 or C12 adaptations enabled; checked by a configuration assertion.</li><li>A deviation manifest (next row).</li></ol> |
| **Deviation manifest** | <ul><li>Host: OpenCode V2.4.4, not V1.14.</li><li>Editor sandbox: Bubblewrap.</li><li>No C8 plugins (C10 offered only outside the faithful arm).</li><li>Java prompt profile: WorkBuddy `code` slots plus a Java lens.</li><li>Executor adapter limits reproduced from **one named adapter**, Harness2's JobBench OpenCode adapter: unset step cap (`jobbench.py:799-812`), 2400 s (`jobbench.py:499`), up to 2 attempts on non-delivery (`jb_opencode_runner.py:300-313`).</li><li>Whether reasoning appears in captured trajectories.</li><li>Trajectory event IDs.</li></ul> |
| **Main-arm selector** | The main arm keeps the existing Sol selector and reflector, recorded as a fidelity deviation |
| **Start selection** | `--start parent\|research-champion\|h0\|h2-faithful` for controlled runs. `evoh daily start --harness …` is an explicit opt-in experimental lane: no automatic loading or promotion; it follows the rules in rev2 §18.5. |
| **Editor sandbox shell** | Built-in shell is denied. A plugin tool `evoh_shell` runs each command through Bubblewrap and enforces its own checks (§2.5): <ul><li>context directory read-write;</li><li>JDK 21, the answer-free Maven repository, OpenJML and Python read-only;</li><li>no network, no HOME, no credentials, clean environment;</li><li>cgroup limits.</li></ul> |
| **Signal views in the context** | <ul><li>`context/bin/` with `apply-candidate`, `run-tests`, `run-probes`, `fitness`, `lid` and `run-program`; these act on views and scratch copies only;</li><li>`context/{fitness,probes,tests,archive,telemetry}/` as read-only copies of authoritative records.</li></ul> |
| **Surface text** | The surface block lists C5, C9, C10, C11 and C12. It describes C10 as bounded revision, not enforcement, and points the INV "ignored invariant" lever at C10. |
| **Executor delivery** | `AGENTS.md`, skills, subagents (`.opencode/agents/`), programs and declarative policies are delivered, then removed before the diff is taken |

### Tier D: evolutionary composition

#### D-1 Archive admission lifecycle

New module `core/archive.py`.

1. **Preserve** the selected task-specific tree unchanged.
2. **Run ablations and strip proven-harmful components (2026-12-11, Decision D).** Leave-one-out ablations (B-2) run
   before derivation. Any component with a negative leave-one-out `intervention-supported` row (removing it improved
   the graded outcome) is reverted to the parent tree (and dangling references/triggers to removed components dropped)
   before deriving and re-executing the generic candidate; if stripping reverts the tree to the parent, derivation is
   skipped. In another skill's YAML frontmatter a mention of a removed component is redacted, not dropped, so that
   skill stays valid.
3. **Derive** a separate generic candidate (D-2) from the (possibly stripped) tree.
4. **Assign** it a new content identity and a lineage edge (`derived_from`).
5. **Validate:** syntax, references (no dangling paths), C9/C10/C11/C12 schemas, program contracts (D-6) and hygiene
   screening (P15).
6. **Re-execute** it on its origin DEV task as the task's last, explicitly budgeted step: 2 Luna replicates, about
   $0.02–0.08. Its own fitness report is recorded.
7. **Promote** at block end. Only a validated, re-executed candidate becomes an **active parent**. Its standing is its
   own re-execution result, never the source tree's fitness.
   - **Strict genericity screen (2026-12-09).** Because the measured P15 false-accept rate is high (0.15–0.30, weak
     evidence), a candidate becomes active only if the fact splitter actually ran, no fix identifier remains, and no
     span the splitter flagged as a task fact was kept. Otherwise it goes to `research` with the reason, pending an
     explicit operator review.

**Statuses**
- `candidate`;
- `active`;
- `research` (stepping stones, restorable);
- `retired`.

**Capacity and cold start**
- Up to 3 active entries per stratum, 24 active in total.
- **Global eviction:** the entry with the lowest stratum-adjusted lower bound goes first; ties go to the entry with fewer
  applications. Evicted entries move to `research`.
- **Cold start:** with no active entries, the parent is H0. Recorded adopted trees enter as `candidate` and pass the same
  lifecycle.

#### D-2 Genericity and fact screening

**Three categories**
- reusable domain knowledge: kept;
- reusable procedure: kept;
- task-instance facts: stripped.

**Screening layers**
1. The existing tags.
2. A Luna splitter.
3. An identifier and constant check against the task's fix files.

**Screening details (lifecycle evaluation, 2026-12-10).**
- A prose line that names a fix identifier is dropped, with two exceptions where dropping invalidates the tree. In a
  field of a leading YAML frontmatter block (a skill's `description:`) and in an always-on line that names a skill of
  the tree (its trigger), the identifiers are removed in place and the line is kept (operator decision).
- A splitter span counts as applied when it matches the text exactly, or when it lies inside a fact layer 1 already
  removed: its text, ignoring whitespace and inline markup, is in the removed fact and no longer occurs in the file.

P15 is **hygiene screening, not proof**. Its false-accept and false-reject rates are measured on a labelled set: the
author study's Kimi splits plus hand labels. Over-stripping that removes needed domain knowledge counts as a false
reject.

#### D-3 Strata, parent value and parent selection

**Strata**
- **Provisional strata:** declared failure class × component mix.
- A descriptor counts as *qualified* only once the failure class a tree actually resolves on DEV tasks is measured.
  Until then the archive is a **stratified archive**, not MAP-Elites.

**Parent value.** Each parent records both:
- **absolute usefulness**: stratum-adjusted outcomes, by task band and type;
- **incremental value**: against matched H0 base runs on the same tasks, where available.

**Common comparison basis**
- A small **development transfer panel** of fixed DEV tasks (about 6).
- Each active parent is run once per panel task at block end on Luna (about $3–6 per block at 24 parents).
- Off during qualification, on in the later tranche.

**Parent selection**
- A contextual policy over stratum-adjusted values: softmax with an exploration floor, logged propensities.
- With probability p, the research champion is chosen instead.
- H0 and H2-code-faithful starts remain available as arms.

**Champions**
- **Research champion:** the best lower bound over at least n DEV applications, or on the panel when it is on.
- **Operator-promoted daily champion:** separate. It requires daily-use gates and approval, and is never set
  automatically.

#### D-4 Credit

- A parent is credited with the outcomes of base runs that started from it, as stratum-adjusted association.
- Components are credited only through `intervention-supported` evidence (B-2), carrying their estimand
  (`leave-one-out` or `add-one`) and signed `graded_diff` (positive or negative).
- Active parents carrying components with net negative `intervention-supported` credit receive a bounded penalty in
  parent selection (`HarnessArchive._selection_scores`): 0.25 × |mean graded difference| per component whose tested
  content has a net negative mean, summed and capped at 0.50 (2026-12-11, Decision D).
- The penalty matches the **tested content hash**, not just the component path. Corrected or restored
  content is not penalized for a different version's negative result. Historical path-only credit
  remains diagnostic and does not acquire a content-specific penalty retroactively.
- Children inherit lineage.

#### D-5 Promotion between scopes

- An explicit, evidence-citing operation creates **promotion candidates** in the improver library from executor lessons
  with positive outcome association on at least two tasks.
- These are labelled association, not causal value.
- The loop guard becomes live: an executor-experience entry cannot be the only support for an improver lesson about
  itself.

#### D-6 C11 LM programs: a neurosymbolic decomposition alternative

New module `core/programs.py`.

**Form.** `programs/<name>/program.py` plus a `PROGRAM.md`.

**Required contract**
- initiation and applicability conditions;
- an input schema and sufficient-context rules;
- bounded outputs with evidence pointers;
- independent correctness checks;
- abstention and fallback;
- call, token, time and fan-out limits;
- tests on known local tasks and on unseen compositions.

**Execution**
- Each program runs on the sandboxed harness-cg worker. The program is the deterministic root, and its `llm_query` calls
  go through the broker to Luna.
- Bounded inputs are a *design aim*. Locally in-distribution behaviour is measured (D-7), not assumed: a short slice can
  still need unfamiliar reasoning or omit a decisive dependency.

**Use and evolution**
- The executor calls programs through `evoh_program(name, args)`.
- Editors write and test them in their sandbox against `source/` and views of recorded runs.

**Seed programs**
- **Qualification seeds one program**, `locate_entry_points` (siblings, overloads and delegates, aimed at partial
  fixes).
- `triage_build_log`, `decode_diagnostic` and `profile_hotspots` follow in the later tranche.

**C5 handoff.** Delegating a bounded sub-task to a fresh subagent is useful delegation. It is **not** equivalent to
harness-cg's tail-recursive composition experiment, which uses supplied task boundaries and gold-scored unlocking and
has different lifecycle and context semantics.

`rlm_query` stays as the free-form comparison arm.

#### D-7 LID measurement

Following harness-cg (paper App. D.2), **both conditions are measured separately**, and LID status needs both:

| Condition | Measurement |
|---|---|
| (a) Root and trajectory transfer | simlib's weighted Jaccard over executor tool trajectories, comparing each run with its 3 nearest successful DEV runs from the same epoch |
| (b) Sub-call success | Against deterministic oracles where available (javap, grep, compile results). A second Luna judgment is recorded as *agreement*, not correctness. |

**Uses**
- diagnostics and features for B3 and parent selection;
- epoch drift telemetry;
- editors' `context/telemetry/lid.md`.

LID is never used as evidence of compositional generalization.

#### D-8 Cross-task stream runner

- Generalize `stream.py` so it runs H2 recursion under the §2.1 contract.
- Commits are atomic, resumable and idempotent (P20).
- The spend guard and resume are kept.

#### D-9 B3 allocation

**Decisions (updated 2026-12-11, Decision A)**
- agg width k ∈ {0, 1, 2};
- whether to continue a sequential round;
- whether to buy extra replicates (as additional candidates); PIT and candidate-conditioned tests remain deferred.
  Component ablations moved out of B3 to a fixed, logged main-arm step (B-2).

**Policy**
- First an ε-randomized heuristic with logged propensities.
- Once at least two blocks of data exist, a logistic or softmax-Thompson policy with explicit propensities, run in both
  acting and logged modes as separate arms.

**Features**
- base-run disagreement from the change model;
- fitness spread;
- probe pass fraction (since 2026-12-11 over the reproduction and preservation tests only, the hard-dominance
  readings; imported B3 statistics from earlier streams were learned with entry-point tests included);
- B1 divergence count;
- retrieval and LID diagnostics;
- the parent's value.

**Reward.** R = Q − λ·C, where C is in ledger dollars by role, including authoring and analysis, and λ is declared.

### Tier E: evaluation infrastructure

- **Task abstraction.** `TaskSpec` with an explicit split between **public** (solver-visible) and **hidden**
  (evaluator-only) assessment capabilities. Pluggable assessors:
  - Maven (Gson);
  - script-based (JVM1, CON1, JML1 `run.sh` plus private graders);
  - OpenJML/VEK (`qualify.py check-candidate`, ESC and behavioural evaluators).

  Bundles are built for VEK T01/T02 and the three frontier families.
- **Compositional tasks.** The multi-fault composer joins two validated single faults in different methods. Each
  composed task is validated for:
  - the combined faulty start;
  - every partial repair (each fails);
  - the complete repair (passes);
  - preservation behaviour;
  - comprehensibility of the brief.

  Constituent ancestry is tracked. A composition may only be built from constituents in the same split, so no held-out
  group boundary is crossed. Single faults are the **known primitives**; compositions, the cascade templates and the
  two-defect log task are **unseen combinations**.
- **Comparators:**
  - equal-budget repeated sampling with the same fitness and selector;
  - best-of-n by fitness, computed offline;
  - Continuation S;
  - same-facts retry;
  - `prep`;
  - stock;
  - H2-code-faithful-on-OpenCode-V2.
- **Properties:**

  | ID | Property |
  |---|---|
  | P15 | Hygiene screening, with measured error rates |
  | P16 | A propensity is logged for every randomized decision |
  | P17 | Sandbox and authority-boundary containment |
  | P18 | The fitness version is fitted on DEV only and frozen per block |
  | P19 | Identity and lineage integrity, including that a derived tree has its own identity |
  | P20 | Block commits are atomic and idempotent |

  Manifest addenda feed the exposure ledger.
- **CLI:** `evoh stream`, `evoh task`, `evoh replay-eval`, `evoh archive`, `evoh registry`, `evoh scoreboard`.

## 4. Implementation phases and development gates

Each phase ends by re-running a **development scoreboard**: fixed metrics on the deduplicated registry and recorded
data. Gates are labelled with acceptance levels (§2.4).

| Phase | Content | Development gate | Spend |
|---|---|---|---|
| 0 | Copy to evoh-b; all of Tier A (A1–A13); scoreboard harness | **L1:** all Tier A tests pass; P1–P14 run on mock-provider runs; recorded studies' reports reproduce from the registry; registry counts deduplicated | $0 |
| 1 | `TaskSpec` with the public/hidden split; VEK and frontier bundles; compositional-task composer and validation | **L1:** assessors agree with the frontier graders on all 13 graded candidates, and with VEK's 9 mutation rejections and 2 accepted controls; the public/hidden separation test passes; composed tasks pass every validation check | $0 |
| 2 | Deterministic change model; minimal Fitness v2 (mandatory gates, candidate-independent tests, probe dominance, conservative ranking, selector fallback); faithful agg port; faithful-arm contract | **L1:** <ul><li>agg at k=1 equals seq;</li><li>agg k=2 accounting holds on the mock provider;</li><li>faithful-arm configuration assertion holds.</li></ul>**L3:** <ul><li>the change model exposes the static-vs-instance difference on `b8bc58254c` and the partial-fix coverage gap on `56283e3343`;</li><li>selection regret and false exclusions on registry pools, under leave-group-out and forward splits;</li><li>the dominance gate abstains on `b8bc58254c` and decides on `56283e3343`;</li><li>the 7 recorded decisions pass as regression fixtures.</li></ul> | ≤ $6 (Sol probe writing and Luna start-state tests for recorded tasks) |
| 3 | C11 runtime and the `locate_entry_points` seed program; minimal C12; editor sandbox and authority boundary | **L1:** containment controls pass (no HOME, credentials, network, hidden or grader paths; `mvn -o test` on `source/` works; harvest revalidation; broker allowlists); program contract tests on known local tasks; C12 caps hold with logged omissions. **L3:** sub-call reliability against oracles. | ≤ $4 |
| 4 | B1 v2 adaptive analysis with history budget and the labelling rules | **L3:** on the 9 recorded analyses: at least 90% complete; names the decisive difference; ≤ $0.25 each; no effect claim without intervention evidence | ≤ $6 |
| 5 | Archive lifecycle, fact screening, strata, parent selection, research champion | **L1:** derived trees get new identities; only validated, re-executed entries become active; lineage integrity (P19). **L3:** P15 error rates measured on the labelled set; re-execution results on origin DEV tasks for recorded adopted trees. | ≤ $6 (Luna re-executions) |
| 6 | Managed experience bank (channels, heuristic pruning, promotion candidates); C10 lifecycle | **L1:** Phase 4 streams re-folded: no empty renders, bounded size, channels as in §2.3, pruning actions taken; C10 accept, continuation and `invalid_delivery` paths verified on the mock provider. **L2:** one short live check. | ≤ $5 |
| 7 | Visibility control v1; B3 logged with ε-randomization | **L1:** propensities logged and reproducible (P16); rewards recomputed on the registry. **L3:** direct-method offline estimate of run-start policies on RQ-A1 and 2×2 data, with intervals; a no-op policy is an acceptable result. | ≤ $4 |
| 8 | End-to-end block qualification; daily opt-in lane | **L1 (mock provider):** within-block parallelism; crash-and-resume idempotence (P20); complete identity stamps. **L2 (live):** <ul><li>block 1: one DEV task (seq, k=1) produces a derived generic tree, which is validated and promoted at block end;</li><li>block 2: one DEV task starts from that parent in **agg k=2**, which is also the required k=2 smoke run.</li></ul>**L1:** manual check of the daily lane. | ≤ $28 |
| Reserve | Re-runs after fixes | — | ≈ $16 |

Total: **$75 or less**, all on DEV.
- Every gate is at level 1, 2 or 3.
- No effect estimate is claimed.
- After the initial evaluation, the next tranche covers the work listed under Spend in the operator decisions, plus the
  development transfer panel and the remaining seed programs.

**Rough sizes**
- Phase 0: medium.
- Phases 1, 6 and 7: medium.
- Phases 2, 3 and 5: large.
- Phase 4: medium.
- Phase 8: small.

The editor sandbox, the archive lifecycle and the C11 runtime carry the most new code.

## 5. Evaluation skeleton (fixed now, run later)

**Primary questions and acceptance levels.** The later evaluation targets levels 4 (causal contribution) and 5
(retained improvement). Mechanisms that fail to show usefulness are reported, and their defaults switched off.

**Retained-learning test.** All adaptation is stopped and every learned state frozen. Then, on forward HOLDOUT tasks:

1. H0;
2. the generic archive parent alone;
3. H0 plus frozen library or `prep`;
4. H0 plus frozen experience;
5. the full frozen combination.

Task search (recursion) is compared separately. This separates retained artifacts, memory-guided construction and extra
computation on the current task.

**Comparators**
- All Tier E comparators.
- Matched-rollout comparisons for attribution.
- Total-resource quality–cost curves for practical value.

**Compositional generalization.** Performance on unseen combinations, conditioned on the primitives seen in DEV,
against matched baselines. A gain on two-fault tasks alone does not establish compositional generalization.

**Ablation matrix.** Each mechanism's off switch:
- Fitness v2 features;
- B1;
- library retrieval;
- the experience bank;
- visibility control;
- C10;
- C11;
- parent inheritance;
- B3.

Run as individual off-arms with the full system as reference. The design is fixed before data collection.

**Statistics**
- The unit is the task group.
- Cluster bootstrap by group and repository.
- Forward splits.
- HOLDOUT exposure is counted, and VAULT is single-use.
- Per-lesson or per-program causal claims only from declared randomized contrasts (B-4).

**Costs counted**
- authoring;
- analysis;
- generated tests and probes;
- ablations and re-executions;
- replay acquisition;
- local CPU;
- amortized maintenance;
- not only executor runs.

## 6. Main risks and mitigations

| Risk | Mitigation |
|---|---|
| Too many interacting mechanisms make results uninterpretable | Off switches everywhere, propensity logging, identity stamps, scoreboard regressions per phase, a pre-declared ablation matrix |
| Learning signals overclaimed | Five channels and four labels (§2.3); acceptance levels (§2.4); B-5 and C11 described as adaptations |
| Stripped trees break or lose what made them work | Admission lifecycle with validation and re-execution (D-1); standing based on own re-execution |
| Task facts entering the archive | Three-layer screening with measured error rates (P15); task facts never inherited |
| Over-stripping removes useful domain knowledge | Three-category genericity boundary; false rejects measured |
| Fitness amplifies a shared wrong assumption | Candidate-independent tests central; candidate-conditioned tests advisory, never self-scored, sensitivity-checked |
| Probe ambiguity removes a correct candidate | The dominance gate abstains when readings are alternatives |
| The fitness function overfits to DEV labels | Leave-group-out and forward splits, block-end refits, versioned, never fitted on V or F |
| Sequential confounding in visibility control | v1 limited to one randomized run-start decision; sequential control is v2 |
| Inheritance within a block, or double-counting on resume | Block-frozen contract; atomic, idempotent commits (P20) |
| Leaks through the editor sandbox or broker | Authority boundary (§2.5); views only; harvest revalidation; scoped broker capability (P17) |
| Opus authoring cost with agg k=2 | k=1 default during qualification; B3 width decisions; Luna replicates instead of more authoring; Opus `#high`, measured on 2026-12-11 (0.45× the session cost of `#xhigh`, outcomes tied on 6 paired stages) and the default since |
| Corpus double counting | Deduplicated run registry (A13) |
| Dollar cap overshoot | Reservations in observable units; conservative estimates; unknown charges recorded explicitly |

## 7. Resolved and remaining questions

**Resolved**

| Question | Resolution |
|---|---|
| Probe writer model (rev 1) | Stays Sol `#high` |
| Archive niches (rev 1) | Provisional strata; MAP-Elites only after descriptors are qualified |
| Default agg width (rev 1) | k=1 during qualification plus a k=2 smoke run; k=2 only on measured value |
| Review clarifications 1–7 | See Operator decisions: scope, cadence, causal ambition, genericity boundary, daily operation, C12 and deferrals, faithful control |

**Remaining** (decide before the later tranche)

1. Size and membership of the development transfer panel (D-3).
2. Block size for the later persistent-archive streams. Five tasks gives about 12 updates per 60-task stream.
3. ~~Whether to measure Opus `#high` against `#xhigh` as an authoring-cost lever.~~ Measured (Step 8, 2026-12-11);
   `#high` is the default improver author since (operator decision).

## Appendix A. Changes from revision 1

| Review point ([`evoh_b_review.md`](../evoh_b_review.md)) | Change |
|---|---|
| Honest description; concept coverage; project record | "What evoh-b is" section; H1–H9 coverage table; deferrals; A12 |
| Harness2: defect repair vs extension; faithful-control contract; benchmark-specific executor limits | Relationship table; H2-code-faithful-on-OpenCode-V2 contract and deviation manifest naming one adapter |
| harness-cg: bounded slices ≠ LID; orchestration in weights vs programs; program contracts; code-only use not a defect; C5 handoff ≠ tail recursion | D-6 rewritten as a neurosymbolic alternative with a required contract; D-7 measures both LID conditions; B-8; C5 caveat |
| EvoHarness-RL: different policy, objective and action space | B-5 renamed and scoped; differences stated |
| Lesson value not causally identified; harm ≠ failed run | §2.3 channels and labels; B-4 heuristic values; later causal arm with stated estimand |
| Repeated controller decisions are sequential; Thompson propensities; reward double counting; C9 feature drift | B-5 v1: one run-start decision, explicit mixture propensities, single quality term, observable cost, fixed kernel features |
| A stripped tree is a different artifact; fact stripping is not a guarantee | D-1 admission lifecycle with re-execution; D-2 three categories and measured P15 rates |
| Archive: task-mix dependence; niches not yet behavioural; champion ambiguity; eviction and cold start | D-3 absolute and incremental values, development transfer panel, stratified archive, research vs daily champion; D-1 eviction and cold start |
| Fitness overinterpretation; tournament amplification; cross-domain missingness; replicate fallback | B-1 rewritten: candidate-independent tests, advisory candidate-conditioned tests, applicability and missingness, immutable originals, all-ineligible rule |
| B1: observations vs mechanisms; replicate limits; `NO_ENTRY`; history cost; adaptive vs deterministic models | B-2 labels, intervention rule, history budget; B-3 `NO_ENTRY`; ground rules |
| Snapshot ordering; epochs vs tree identity; atomic commits | §2.1 block-frozen contract; §2.2 identity stamp; P20 |
| C10 is revision, not enforcement; sandbox authority; C12 missing | B-6 lifecycle; §2.5 authority boundary; B-7 C12 |
| Corpus double counting; selection metrics; replay limits; compositional validation; retained-learning test | A13 registry; B-1 metrics; acceptance levels; Tier E composition validation; §5 skeleton |
| Sequencing and budget | §4 reordered (integrity → task boundaries → change model, fitness and agg → C11 and sandbox → B1 → archive → experience → control → end-to-end); spend control by reservations |

## Appendix B. Changes in revision 2.1 (after the implementation review)

| Review finding ([`review_a.md`](../review_a.md)) | Decision and change |
|---|---|
| Untrusted kernel-run code on the host (1) | §2.5: every kernel-run build or test of candidate code runs in Bubblewrap and fails closed; rlimit + watchdog is an accepted, labelled fallback where cgroups are unavailable; the executor's own shell is an accepted residual risk |
| C10 authority (2) | B-6 policy is frozen from the validated tree before the run; the delivered file is never read back |
| Crash windows; resume skipping tasks (3, 4) | §2.1 durability rewritten: persisted stream definition, explicit append, immutable state versions with flushed publication; P20 covers power loss; formal model |
| Visibility unit and reward (9) | B-5: one decision per task, run-level observations, task as the analysis cluster, missing labels excluded, measured stock cost |
| P15 error rates (operator question) | D-1 step 6: strict genericity screen, otherwise `research` pending operator review |
| B3 logged mode (8) | D-9 logged mode executes the sampled behaviour action with its true propensity; the learned recommendation is recorded separately |
| C9 schema (6) | B-5 rules: C9 edits placement, anchor, exploration, priors and recall depth; triggers are not editable because the runtime has none |
| Operator actions on a stream | Restoring a `research` entry after a genericity review and promoting a daily champion publish their own immutable state version; published versions are never modified |

**Deferred in revision 2.1** (each refused explicitly rather than skipped):
- TaskSpec (VEK, frontier) tasks in `evoh stream`: the stream runs Maven bundles only.
- B3 purchases of PIT and candidate-conditioned tests: only executable purchases (extra replicates, ablations)
  may be decided.
- Sandboxing the executor's own OpenCode shell (accepted residual risk, §2.5).

## Appendix C. Changes in revision 2.2 (after the follow-up review)

| Follow-up finding ([`followup_review.md`](../followup_review.md)) | Decision and change |
|---|---|
| Ledger recovered before stream ownership (1) | §2.1: one writer process and thread; the stream lock is taken before the ledger is opened; the ledger journal has its own exclusive lock |
| Budget does not cover every dispatch (2) | §2.4: executor-side sub-calls draw on a per-run envelope reserved from the stream ledger before the run; the provider output limit is reserved; calls without a reported cost are charged an allowance; block-end model calls consult the spend guard |
| Costs counted twice (3) | C10 continuations are settled as differences from the previous episode; acquisition cost and settled envelopes are counted once |
| C11 oracle does not gate output (4) | Only verified or abstaining program output reaches the executor; an oracle rejection becomes an abstention with the rejected pointers listed |
| Resume after a short-block append (5); task identity (6) | §2.1: resume is checked against the stored membership; task records bind a content digest, band and failure class; the infrastructure epoch covers the Python harness and the executor model as it runs |
| Capped retries overwrite evidence (7) | §2.1: each attempt has its own directory and run ids; a spend-capped task stages its partial outcome |
| Missing ablation labels become failures (8) | Missing or invalid replicates make an intervention inconclusive; re-execution replicates without a label are not failures and do not count toward promotion |
| Paid commit decisions repeated after a crash (9) | §2.1: commit-time model decisions are journaled outside the temporary version and replayed (operator decision); durability beyond published state is best-effort (operator decision) |
| LID constant false; improver-lesson channels; C9 placement; C11 models | LID is three-valued (unavailable is not negative) and uses observable T0 rewards and program oracle checks; improver lessons record exposure, cited application and outcome association; state placement is a fixed kernel setting (operator decision); sub-call models come from the stream's role map |
| Visibility objective (clarification 3) | B-5: one task-level learning row from base runs, tasks weighted equally (operator decision; revisable after evaluation) |

## Appendix D. Changes after the lifecycle evaluation (2026-12-10)

Report: [`work/evoh-b/live-lifecycle-20261210/README.md`](../work/evoh-b/live-lifecycle-20261210/README.md).

| Finding | Decision and change |
|---|---|
| The block-end role gateway, idle for about an hour, lost its plugin (`rpc.unavailable`) | §2.1: block-end roles use a gateway started per commit on first use; a service-managed client restarts its server once when its plugin RPC is unavailable |
| A failing B2 reflection crashed the task | The failure is recorded and the task keeps its results |
| Layer 3 dropped skill frontmatter and trigger lines; spans inside removed facts were unapplied | D-2 screening details (operator decision on trigger lines) |
| The reflector saw 500 characters of a diff; model-written lessons were never retrieved; editor citations were never detected | B-3 details |
| A crash left seeded credentials in gateway state and undercounted interrupted sessions | §2.4: the first process to own a stream scrubs stale gateway credentials under it (`evoh scrub-credentials` for other directories); an interrupted call counts at least the cost its streaming log reported |
| Qualification settings | `--force-ablations`, `--max-ablation-components`, `--seed-programs`, `--improver-cap` and `--seed-improver` (operator-supplied lessons admitted through the consolidator as their own published version before the first block); all part of the stream identity |

**Implemented from the 2026-12-11 decisions (Steps 1–6; zero-spend milestone):**
- **Step 1 (Decision E, audit):** [`work/evoh-b/selection-audit-20261211.md`](../work/evoh-b/selection-audit-20261211.md)
  audited all 24 live selection pools. The subsequent implementation-review remediation keeps Luna
  entry-point tests advisory and passes test descriptions into selector `fitness.md` in the main arm.
  The faithful control is unchanged. Earlier audit counts remain historical evidence, not a rerun.
- **Steps 2–6 (Decisions D, A, C, B, F):** fixed parallel leave-one-out ablations (default 4 components, with off
  switch; B3 keeps width, continue and extra replicates); ablations before derivation with harmful-component stripping,
  negative component credit and bounded parent-selection penalty; base-relative improver outcome association (δ = 0.10;
  neutral records exposure and application only); add-one contrasts (`estimand: "add-one"`) for redundant winning
  bundles; and `evoh stream --from-state <stream>/state/vNNNN` with lineage and epoch-boundary recording. Remaining
  steps (7–9: B1 L3, paired Opus `#high` vs `#xhigh`, 2-block live check) live in
  [`work/evoh-b/next-steps-20261211.md`](../work/evoh-b/next-steps-20261211.md).

**Second review of Steps 1–6 (2026-12-11; record
[`work/evoh-b/review-remediation-20261211.md`](../work/evoh-b/review-remediation-20261211.md)).** Intervention and
re-execution runs are tagged by role and kept out of the executor bank and the Fitness v2 pools; continued streams keep
a repeated task's evidence under namespaced, epoch-tagged keys and report the repeat; B2 always reflects on the
selected report and components; stripping redacts frontmatter mentions; the component cap tests the largest changes
first and logs the rest; the leave-one-out reference is two fresh replicates; untestable contrasts no longer block
add-one; contrasts record `auxiliary_paths`.
