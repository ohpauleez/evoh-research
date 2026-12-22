---
slug: evoh-b-lid-eval
status: in-progress
plan_review_attempts: 0
---

# Goal

Run the final evaluation of Prototype B (`prototypes/evoh-b`). Its main question is **whether the locally
in-distribution (LID) hypothesis holds in evoh-b's adaptation**: does keeping orchestration in explicit, evolved LM
programs (C11) keep each model call familiar and reliable on new tasks, and does that produce compositional
generalization? Around that core, the evaluation measures causal contribution (acceptance level L4) and retained
improvement on held-out tasks after adaptation stops (L5), and compares evoh-b's inheritance with Harness²'s
library-only retention.

Operator decisions (2026-12-17):
- **Budget:** start with **$100** of provider spend (Stage A), then stop for an operator review; plan for a total under
  **$500** that still includes a slice of every evaluation (two DEV streams, a faithful Harness² stream, recursion arms
  on held-out tasks).
- **Held-out supply:** mint a fresh, sealed held-out pool (single faults plus composites) for the primary tests; the
  existing 12 HOLDOUT tasks are a secondary set. VAULT is not used.
- **C11 readiness:** add the three remaining seed programs (`triage_build_log`, `decode_diagnostic`,
  `profile_hotspots`) with ground-truth oracles, and make seed programs inheritable tree components.
- **Add-ons:** the faithful Harness² comparator stream, and in-stream randomized lesson inclusion (the B-4 causal arm).
  No Sol transfer arm; no VAULT check.

Design inputs: [`docs/evoh_prototypeB.md`](../../../docs/evoh_prototypeB.md) §5 and Appendix H; the
[handoff](../../../prototypes/evoh-b/HANDOFF.md); the [explainer](../../../prototypes/evoh-b/explainer.html);
harness-cg §3.3 and App. D.2–D.5; the [evaluation literature](literature.md).

# Background

## What LID means in evoh-b

harness-cg bounds the train–test gap by **(A)** root-controller shift plus **(B)** execution/sub-call shift
(App. D.2, eqs. 7–13). LID requires both: similar root behaviour (Condition 1) and sub-calls that still succeed
(Condition 2). A similar trajectory alone is not enough.

| | harness-cg | evoh-b |
|---|---|---|
| Root | RLM root, trained (GRPO) | Two roots: the Luna executor in OpenCode (trajectory-as-a-prompt), and C11 programs (deterministic Python) |
| Condition 1 | Root trajectories on test resemble training | Holds by construction for program roots; measured for the executor by weighted Jaccard to successful DEV runs of other tasks |
| Condition 2 | Sub-task accuracy vs ground truth, train vs eval | Sub-call oracle checks; today only `java_entry_point` |
| Length / domain shift | 2–64× longer; new domain, shared structure | Composition depth (2-, 3-fault); synthetic faults → real bugs (raf) |
| Where generalization lives | Weights | Editable programs and the evolved tree |

harness-cg's results predict that a trajectory-as-a-prompt executor composes poorly, so any compositional gain in
evoh-b should concentrate where programs carry sub-tasks.

## Gaps found in the current implementation (2026-12-17)

1. The three-valued LID status includes the run's own reward (condition (a)'s reward-gap part), so it cannot predict
   success; predictive tests must use outcome-free inputs (similarity, neighbour reward, oracle rate).
2. Offline, trajectory similarity did not predict success (AUC 0.49 [0.34, 0.63]); neighbour reward did, modestly
   (0.64); every run passed the 0.25 similarity threshold (`work/evoh-b/lid/`).
3. A composite's trajectory should resemble the *combination* of its constituents' trajectories; nearest-single-run
   similarity undercounts it.
4. Condition (b) has one oracle; the seed program is a sidecar fallback, never an inheritable tree component; editors
   never wrote a program live (48 natural calls, 41 verified, 7 abstained, on 4 Gson tasks).
5. There is no frozen-state evaluation runner: `evoh stream` refuses non-DEV tasks and every commit updates state;
   `stage6_eval.py` is test-only. Nothing reads `cg_role`. Only 2 composed (DEV) tasks exist, never run, and they sit in
   the research task roots, where a stream would run them.
6. Headroom: stock Luna `#medium` passes 0.83 of DEV and 0.625 of HOLDOUT runs; 45 of 55 fault tasks were 2/2 in
   calibration. Fresh single faults will mostly be solved, so headroom has to come from composites, which is also the
   compositional setting (familiar, solvable primitives).

Supply facts: fault injection (Kimi K3 `#max`) kept 59 of 147 targets for $13.27 (≈ $0.09 per target, 2.4 h). A Luna
run costs ≈ $0.01–0.02 and ≈ 90 s; a main-arm stream task ≈ $3–6 (Opus `#high` ≈ $0.83 per session).

# Design

> **Revised 2026-12-18 after the Stage A checkpoint.** The binding design is now the pre-Stage-B plan
> ([`pre-stage-b-plan.md`](pre-stage-b-plan.md)) and the rewritten pre-registration
> ([`protocol/preregistration.md`](protocol/preregistration.md), third round). Where this section and those documents
> differ, they win. The main changes: Condition 2 is measured over two roots, with program probe mode (C2-P) as the
> primary measurement and natural use (C2-E) as the secondary one. LID-1 is the only gate, then Holm across the other 7
> primary tests. LID-2 is one-sided non-inferiority, and CG-M is a new secondary hypothesis. `h0p` now includes the
> harness-driven hooks, with `h0p-nohooks` as a new arm. Stage A′ qualifies the new epoch before Stage B.

## Hypotheses (frozen in `protocol/preregistration.md` before confirmatory data)

**Primary family: LID** (LID-1 is the only gate; then Holm across the other 7 primary tests, among them LID-3a, C1-NI and
LID-3b; pre-registration §5)

| ID | Claim | Test |
|---|---|---|
| LID-1 (gate) | Trajectory similarity separates in-distribution from out-of-distribution runs | DEV/pilot data only: DEV leave-one-task-out vs raf and logprof runs; AUC ≥ 0.6. Otherwise condition-(a) conclusions are reported as not measurable |
| LID-2 (Condition 2) | Program sub-calls stay reliable on new inputs | Probe mode (C2-P): held-out minus DEV sub-call accuracy in the micro and the semantic family; one-sided non-inferiority at margin 0.10 in each; Condition 2 is their intersection-union, in one Holm slot |
| LID-3 (gap decomposition) | Held-out reward follows nearest-DEV-neighbour reward (Fig. 5 analog), and the per-task drop is explained by (A) 1 − similarity and (B) sub-call error | Calibration slope and AUC of neighbour reward; regression of the drop on both proxies (both coefficients > 0) |
| LID-4 (harness induces LID) | Programs and the evolved tree raise the LID measures | Randomized arms; effect on similarity, including similarity to the combined constituent trajectories, and on oracle accuracy |
| LID-5 (locality is the active ingredient) | Bounded sub-call inputs keep sub-calls reliable | Locality ablation: same programs, sub-calls get whole files; damage larger on composites and 3-fault tasks |
| CG-1 | Programs narrow the compositionality gap | g = p_A·p_B − p_AB across arms; program × composite interaction, not "better on two-fault tasks" |

**Secondary family** (estimates with intervals, Holm within the family): RET-1 frozen champion vs H0p on held-out
tasks (L5), per stream; RET-2 retention vs equal-budget best-of-n, and the repayment horizon; CAUS-1 factorial main
effects, Shapley shares and interactions (L4); CAUS-2 randomized lesson inclusion; C2-E, Condition 2 in natural use
(new, 2026-12-18); C2-PE, program-level effectiveness held-out vs DEV (new, 2026-12-18); CG-M, the semantic
decomposition generalizes to compositions: probe triage calls (r = 4) on 51 composite clusters (panel, DEV and
probe-only pairs), per-constituent fault-site recall minus the same constituents' recall as single tasks,
non-inferiority at margin 0.10 with Gaffke's bounded-mean test (new, 2026-12-18; secondary because no calibrated test
has useful power at the primary family's level); CG-M:rule, the sub-model's defect grouping against the rule baseline
(new, 2026-12-18); PROC-1
inheritance vs Harness² library-only retention (descriptive). CAUS-3 was dropped in the third round of the
pre-registration (§6.1).

## Tasks: primitive novelty × composition

| | Single fault | Composite |
|---|---|---|
| **Primitive seen in DEV** (S1 runs it) | DEV single faults: the training distribution and LID reference set | **DEV composites** (~10): new combinations of streamed primitives, withheld from every stream |
| **Primitive not seen** | Fresh held-out single faults (~48) | Fresh held-out composites (~20 disjoint pairs) |

Plus ~6 three-fault composites (depth axis) and the 12 existing HOLDOUT tasks (6 forward-dated real bugs: domain
axis), one exposure, final evaluation only.

**Pool custody.** Single faults are injected only into production methods that no manifest task (DEV, HOLDOUT, VAULT,
excluded) touches. Generation and validation are scripted; bundles live in a private directory outside the repository
and every stream task root, and are sealed into `pool.tar.zst` with SHA-256. The pool manifest
(`assignment/pool-manifest.json`) holds IDs, split `PROSPECTIVE`, panel, kind, constituents and digests, never contents.
No development agent reads bundle contents; scripts print counts and IDs only. Every evaluation run is an exposure row.
A keyed hash splits the pool into a **pilot panel** (~12 single faults, ~6 composites, 2 three-fault; development
evidence) and a **confirmatory panel**, untouched until the final evaluation. The pilot never merges into the
confirmatory panel.

**Screening.** None before the freeze (changed after review, see [reviews](reviews.md)): screening every pool task
would open the confirmatory panel early. The pilot's own `stock` arm describes the pilot; after the freeze, the
confirmatory evaluation's `stock` arm gives the descriptive headroom strata.

**Composites.** Each primitive is a constituent of at most one composite (pairs and triples disjoint), so the analysis
clusters (a composite with its constituents) stay small and numerous.

## Conditions

**Learning streams** (one pinned infrastructure epoch; everything that changes the executor path is built first):

| Stream | Configuration | Size (Stage A / total) |
|---|---|---|
| S1 | Main arm, research config, start tree **H0p** (H0 + 4 seed programs as tree components), randomized lesson inclusion on | 10 / ~28 DEV tasks |
| S2 | As S1, S1's first 20 tasks in reverse order | 0 / ~20 |
| F | Harness²-faithful arm (H0, whole library, C11 off), S1's first 16 tasks in S1's order | 6 / ~16 |

DEV composites are excluded from all streams; their constituents are in S1's list (at least two composites'
constituents within S1's first 10 tasks).

**New epoch (2026-12-18).** The pre-Stage-B changes (semantic sub-tasks, hooks, editor program authoring, the disk
guard) change the infrastructure epoch. S1, S2 and F restart in Stage B on the new epoch (S1′ and so on), and Stage A's
streams are pilot evidence. The S1 start tree H0p now also holds the seed hooks policy (`policies/c11_hooks.json`).

**Frozen evaluation** (`evoh eval`; learning paused, nothing committed, randomized and interleaved per task × replicate):

| Arm | Tree / settings | Isolates |
|---|---|---|
| `stock` | Stock OpenCode (no plugin features) | Practical comparator |
| `h0` | Empty tree, features on, programs off | Kernel without learned state |
| `h0p` | Seed-program tree with the seed hooks policy: programs on, hooks on (since 2026-12-18) | C11 seeds with harness-driven decomposition |
| `h0p-nohooks` (new, 2026-12-18) | The same tree, programs listed, hooks off (forced `c11_hooks: false`) | Harness-driven decomposition against optional tools |
| `h0p-unbounded` | Seed-program tree, hooks on, locality ablation | LID-5 |
| `s1`, `s1-noprog`, `s2`, `s1-lessons` (Stage B) | Frozen research champion of S1/S2 with its frozen bank and visibility policy; programs stripped; lessons arm forced | Retention, C11 inside the evolved tree, replication, the bank |
| `bo4:h0p`, `bo4:s1` (Stage B) | Best-of-4 with Fitness v2 gates + Sol selector | Equal-budget search |
| `prep:s1`, `prep:f` (Stage B) | One Opus `#high` session from the frozen library, then 2 runs | Retained editor-library value |
| `rec:s1`, `rec:f` (Stage B) | Main recursion from S1's frozen state vs faithful recursion with F's library, learning paused | Task-level search with retained learning |

Every arm also runs on the DEV reference set: harness-cg compares a harness with its own training trajectories. The
confirmatory evaluation interleaves these DEV reference runs with the held-out runs (`h0p` at r ≥ 4, the other LID arms
at r ≥ 2), so a silent provider change cannot masquerade as a held-out vs DEV difference; Stage A's DEV runs (A4) are
calibration and development evidence only.

## Measurements

- **Outcomes:** full pass (primary), graded outcome, per-constituent repair in composites, pass-to-pass regressions,
  cost by role, wall time. Infrastructure failures are missing, never 0.
- **LID v2:** trajectory representations (current surface form; abstract form with identifiers masked; the primary one
  chosen on DEV data before the confirmatory panel opens); nearest-successful-DEV similarity; similarity to the combined
  constituent trajectories; neighbour reward (hidden rewards of the k = 3 nearest DEV runs, outcome-free for the run
  under test); per-program oracle accuracy; program calls per constituent. Thresholds are fitted on DEV only, then
  frozen.
- **Program probe mode (C2-P, new, 2026-12-18; `evoh eval probe`).** The primary Condition-2 measurement. The kernel
  runs each applicable program on fixed inputs from every task, in the bounded and the whole-file locality, r = 2
  (triage r = 4 on composites and their constituents). Inputs: `hidden_log`, the start state run against the hidden
  tests (measurement-only, never shown to an executor), and `public_probe`, Sol's reproduction probes from the brief
  (a realism subset). Rows are content-free; outputs, answers and logs stay private. It runs outside the stream epoch
  and trains nothing.
- **Semantic labels (new, 2026-12-18; `evoh lid-eval label`).** Fault-site and same-change answers are labelled at
  analysis time only, from the reference fixes and the composition test maps, against a rule-only baseline. Labels are
  content-free and never reach an executor or an editor.
- **LID coverage (new, 2026-12-18).** Per run and per composite constituent: whether work passes through verified
  program sub-calls, split by executor-invoked and hook-invoked calls. Descriptive, with no floor.

## Analysis

Unit: the task; a composite and its constituents form one cluster. LID-1 is the only gate; if it holds, Holm runs
across the other 7 primary tests (LID-2, LID-3a, C1-NI, LID-4, LID-5, LID-3b, CG-1; revised 2026-12-18, replacing
the earlier fixed sequence of stages). Trajectory measures used as Condition-1 evidence and as LID-3
predictors use only the pre-outcome prefix of each run (the calls before the first edit, capped at a k fixed on DEV
data), because full trajectories reveal failure (tool-call count alone predicts success at AUC 0.80 on recorded DEV
runs); LID-3a must beat a length-only neighbour control. LID-4 is a difference-in-differences against each arm's own DEV
similarity. Sub-call accuracy is correct / dispatched over linked checks. CG-1's primary gap is relative
(1 − p_AB/Π). Exact sign-flip permutation tests (the gate's statistic) and cluster bootstrap intervals; a hierarchical
Bayesian GLM as a small-sample check; ICC and variance components reported. Mediation (C11 → LID measures → outcome) is
labelled association-level, except LID-5, where the mediator is manipulated. The analysis code and its declared inputs
are hashed and frozen before the confirmatory panel opens; the runner refuses the confirmatory panel, HOLDOUT and DEV
composites without that freeze. Power is recomputed on the real pool and cluster structure before the freeze.

## Budget and staging

| Stage A item (≤ $100) | Cap |
|---|---:|
| A1 Fault generation for the fresh pool (all eligible targets, ~150, Kimi K3 `#max`) | $14 |
| A4 DEV reference runs (calibration): 40 DEV single faults + 20 DEV raf/logprof tasks; `h0p` r = 3, `h0` and `h0p-unbounded` r = 2, `stock` r = 1 | $10 |
| A5 LID pilot on the pilot panel: `stock`, `h0`, `h0p`, `h0p-unbounded`, r = 3 | $6 |
| A6 S1, first 10 tasks | $40 |
| A7 F, first 6 tasks | $16 |
| A8 Checkpoint: S1's current research champion vs `h0p` on the pilot panel, r = 3 | $3 |
| Reserve | $11 |

A3 (screening) was dropped after review. The checkpoint report is feasibility-only: pilot effect estimates go to a
separate development-evidence file and play no part in the go decision.

**Checkpoint at $100 (operator review).** Go criteria: the runner's critical properties hold; LID-1 AUC ≥ 0.6 for some
representation; programs called in ≥ 30% of applicable runs and the recomputed LID-2 power ≥ 0.8 at the declared
margin; a stream task costs ≤ $6; infrastructure failures < 5%. Allowed changes: panel sizes and replicates
(recomputed from the observed ICC), the primary trajectory representation and prefix length, dropping slices that
cannot run (by a pre-declared keyed order). Not allowed: changing hypotheses from pilot effect sizes; merging the pilot
panel into the confirmatory panel.

**Stage A′ (new, 2026-12-18; ≈ $22 of the unspent $29.78 of the first $100).** Stage A failed go criterion 3, so the
pre-Stage-B round ([plan](pre-stage-b-plan.md)) rebuilt the program side at zero spend. Stage A′ qualifies the new
epoch before Stage B:

| Stage A′ step | Cap |
|---|---:|
| A′1 Probe mode, `hidden_log` inputs, on the 60 DEV reference tasks and the 21 pilot tasks: the 4 programs where applicable × bounded/whole-file × r = 2 | $5 |
| A′2 Public-derived realism subset: Sol reproduction probes for the 21 pilot tasks and 20 DEV tasks (cached probes reused), then probe mode on their logs | $5 |
| A′3 DEV reference runs on the new epoch (preset `dev-reference-v2`): `h0p` r = 2, `h0p-nohooks` r = 1, `h0` r = 1 on the 60 DEV tasks; refit of the thresholds and the prefix length | $7 |
| A′4 Live check of hooks and editor program authoring: a 2-task main-arm stream, separate from S1′ | $7 |
| Reserve | $5.78 |

**Stage A′ checkpoint (operator review; re-recorded go criteria, pre-registration §8).** The checkpoint is feasibility
only: it computes no arm contrast and no effect estimate.
1. The runner and probe-mode critical properties hold on the Stage A′ evaluations: records complete, state versions
   byte-identical, no blinded or protected rows, exposure rules kept.
2. LID-1 ≥ 0.60 for some prefix representation on the new epoch's DEV reference runs (A′3).
3. Condition 2 is testable: the pre-registered design rule (plan §6) selects a LID-2 design from A′1's variance
   components (current panel → + HOLDOUT → + 40 probe-only singles; weighted Holm as the fallback); the criterion
   holds when the selected design reaches joint LID-2 power ≥ 0.8 at its own worst-case level (alpha/7 at equal
   weights), otherwise the checkpoint states that LID-2 is expected to end inconclusive unless effects are small. The
   checkpoint reports LID coverage in natural use (A′3, A′4; executor-invoked as the headline), with no floor, and the
   counts-only feasibility items of plan §4.
4. A stream task costs ≤ $6 with hooks on (A′4).
5. Infrastructure failures stay below 5% across Stage A′.

**Stage B (≈ $400, after approval):** S1 +18 tasks ($80); S2 20 tasks with its own `[stream] seed` ($90); F +10 tasks
($35); the confirmatory evaluation with interleaved DEV reference runs, ~150 tasks × 8 arms ($65); best-of-4 ($25);
prep ($40); paused recursion on 8 headroom composites ($60); reserve. PROC-1 compares F with S1's state after its 16th
task and S2 with S1's state after its 20th (S1 additionally hides half its retrieved lessons: the randomization
handicap is stated). Revised 2026-12-18: S1, S2 and F restart on the new epoch in Stage B, the confirmatory probe
evaluation joins it, and the Stage A′ checkpoint revisits these sizes and costs.

## Limits stated in advance

Composite pass-rate claims will be weak unless effects are large; one repository (Gson) and synthetic faults; if S1
admits nothing, S1\* is H0p plus a frozen bank (a valid null for retention); silent provider model changes (arms are
interleaved and dates recorded).

# Instructions

All paths below are relative to the repository root unless stated. Code lives in `prototypes/evoh-b/`; evidence in
`work/evoh-b/lid-eval/`. Each package ships with focused tests; the complete fast suite must pass before any spend.

Private data (held-out rows, probe records, labels) lives in `${TMP_ROOT}` for development; the
sandbox's root filesystem is wiped on restart, so Stage B's confirmatory private outputs (evaluation and probe
directories, private records, labels) go under `${REPO_ROOT}/.evoh-private/`, made once with
`mkdir -m 700 .evoh-private`. Its `.gitignore` rule (`/.evoh-private/`) must be committed; the evaluation, probe and
labelling custody checks accept this directory only while it is git-ignored by that committed rule, owner-only, holds no
tracked file and has no symlink on its path (`frozen_eval.persistent_private_dir_ok`). Executor and sub-call gateway
workspaces are then placed outside the repository (`[paths] workspace_root`), because of its `.opencode/`.

## Phase 0a: build what Stage A needs (zero provider spend)

1. **P1 Frozen evaluation runner** (`core/frozen_eval.py`, `core/eval_cli.py` with `add_eval_commands`, registered in
   `core/cli.py`; tests `tests/test_frozen_eval.py`). `evoh eval run --spec SPEC --out DIR [--cap-usd X] [--mock]`:
   - Reads a spec (`evoh.eval_spec/v1`): task rows (id, bundle, split ∈ {DEV, HOLDOUT, PROSPECTIVE}, group, panel,
     kind, constituents), arms (name, tree source ∈ {h0, h0p, state version + `research-champion` or tree id}, programs
     on/off, `locality_ablation`, visibility arm, bank on/off, `stock`), replicates, seed.
   - Executor-only mode for Stage A: one launcher run per (task, arm, replicate) with the stream's executor settings
     (Luna `#medium`, step cap 128, timeout 1500 s, C10/C12 as in the stream), hidden evaluation under the task's own
     split (V for HOLDOUT, F for PROSPECTIVE).
   - Critical properties, each with a test: (E1) no evaluated task reaches a learning arm, commit or bank write; (E2) a
     state version is byte-identical before and after; (E3) every non-DEV run is an exposure row first, VAULT and flagged
     groups are refused, HOLDOUT respects its exposure cap; (E4) the schedule is reproducible from the seed and logged
     with propensities; (E5) infrastructure failures are missing, never 0; (E6) spend cap checked before every dispatch
     and the run is resumable.
   - Rows (`runs.jsonl`): task, arm, replicate, graded outcome, full pass, per-constituent outcome, cost, wall, steps,
     run directory, trajectory pointer, program calls with oracle checks, identity stamp.
2. **P2 Task supply** (`core/heldout_pool.py`, `core/pool_cli.py` with `add_pool_commands`, edits to
   `core/compositional_tasks.py` and `core/fault_inject.py`; tests `tests/test_heldout_pool.py`).
   - Fault-target exclusion: no target method touched by any manifest task.
   - `evoh pool generate` (dry run by default; `--live` with a spend cap) into a private directory outside the
     repository; `evoh pool compose` for disjoint 2-fault pairs and 3-fault composites with the composer's validation
     (extended to 3 constituents); `evoh pool seal` (manifest, panels by keyed hash, `pool.tar.zst`, SHA-256).
   - `evoh pool dev-composites` builds ~10 DEV composites from DEV fault primitives into
     `work/evoh-b/lid-eval/tasks/dev-composites/` with a DEV addendum marked `learning_eligible: false`, excluded from
     streams.
   - A per-constituent hidden-test map so composite outcomes score each constituent.
   - Outputs print counts and IDs only.
3. **P3 C11 readiness** (`policies/programs/{triage_build_log,decode_diagnostic,profile_hotspots}/`, `core/programs.py`
   oracle kinds, sidecar passthrough of a `program_locality` setting, a stream setting for the start tree H0p in
   `core/config.py`, `core/evoh_b_cli.py`, `core/evo_runner.py`; tests `tests/test_c11_seed_programs_lid.py`).
   - Every new program has the full D-6 contract and deterministic ground-truth oracles for its sub-calls (accuracy, not
     agreement).
   - Seed programs become tree components: `[stream] start_tree = "h0p"` makes the main arm's H0 fallback the seed
     tree, so programs are inherited, ablated and editable. The faithful arm is unchanged.
   - Locality ablation: with `program_locality = "unbounded"`, programs pass whole files to sub-calls instead of
     bounded slices; everything else is identical.
4. **P4 LID v2 analysis** (`core/lid_eval.py`; tests `tests/test_lid_eval.py`): the measurements above, computed from
   run artifacts at zero spend; DEV-only threshold fitting; the stale `work/evoh-b/lid/lid.md` regenerated.
5. **P5 Randomized lesson inclusion** (`[mechanisms] lesson_randomization`, `core/evo_runner.py` `_Lessons`,
   `core/b2_library.py`, executor-lesson rendering; tests `tests/test_lesson_randomization.py`): each retrieved lesson is
   shown with probability 0.5, decisions and propensities staged; IPS and doubly robust estimators with effective sample
   size, overlap and clipping; primary estimand: pooled shown vs omitted.
6. **P6 Analysis package and pre-registration** (`core/lid_eval_analysis.py`, `tests/test_lid_eval_analysis.py`,
   `work/evoh-b/lid-eval/protocol/preregistration.md`, `protocol/power.json`): estimators for every hypothesis, synthetic
   known-effect tests, the power simulation from recorded variance, the analysis-code hash.
7. **Integration and review.** Register CLI modules; run the complete fast suite and the slow tests the packages touch;
   a fresh-context review of the protocol and code; fix findings with tests. The stream infrastructure epoch digests
   the harness without the evaluation- and analysis-only modules (`infra_identity.HARNESS_DIGEST_EXCLUDED`:
   `frozen_eval.py`, `eval_cli.py`, `lid_eval*.py`; a test checks that no stream, task or sidecar code imports them),
   so a later analysis or evaluation fix does not end S1's epoch; evaluations record `evaluation_code_sha256`, and a
   confirmatory evaluation refuses to resume after it changes. Everything else is pinned for S1, S2 and F.

## Stage A: first $100 (live; run detached on the host, monitored from the session)

A1 generate → A2 assign panels, compose and seal (local, zero spend) → A4 DEV reference runs → A5 LID pilot → A6 S1
(10 tasks) → A7 F (6 tasks) → A8 checkpoint evaluation → A9 feasibility-only checkpoint report (`checkpoint.md`) with
every go criterion, costs, ICC and the recomputed power; then stop for the operator. Commands:
[`stage-a.md`](stage-a.md). Evaluation outputs live in a private directory outside the repository; only content-free
rows and summaries come into `work/evoh-b/lid-eval/`.

## Pre-Stage-B round and Stage A′ (2026-12-18; after the Stage A checkpoint)

Work items, acceptance and the decisions made during implementation: [`pre-stage-b-plan.md`](pre-stage-b-plan.md).
The design record is Appendix I of [`docs/evoh_prototypeB.md`](../../../docs/evoh_prototypeB.md); the
[handoff](../../../prototypes/evoh-b/HANDOFF.md) §1h summarizes the code changes.

1. **Zero-spend round** (work items 1–6): semantic sub-tasks in the seed programs, harness-driven hooks
   (`policies/c11_hooks.json`), editor program authoring, the disk guard, probe mode (`evoh eval probe`), the
   analysis-time labeller (`evoh lid-eval label`), the revised analysis and checkpoint, and the rewritten
   [pre-registration](protocol/preregistration.md); then two fresh-context reviews and the full test suites.
2. **Stage A′** (work item 7, ≈ $22): A′1 → A′2 → A′3 → A′4 (Budget and staging, above), on the new epoch. Probe
   output directories are private, like evaluation outputs.
3. **Stage A′ checkpoint note** (work item 8): the re-recorded go criteria, the LID-2 power options, and the refit
   thresholds; then stop for the operator.

## Phase 0b and Stage B (only after the operator approves the Stage A′ checkpoint)

Best-of-n, prep and paused-recursion modes of `evoh eval`; S1/S2/F on the new epoch (restarted, not continued; revised
2026-12-18); freeze; confirmatory evaluation and confirmatory probe evaluation; analysis; report; independent review;
`project.md` and handoff updates.

# Results

## Phase 0a (2026-12-17, zero provider spend): complete

- **Built:** `evoh eval` (frozen evaluation runner, P1), `evoh pool` (sealed prospective pool, 2- and 3-fault composer,
  12 validated DEV composites, P2), four seed programs with kernel ground truth and linked sub-call checks, H0p start
  tree and the locality ablation (P3), LID v2 measurements (P4), randomized lesson inclusion with IPS/DR/Fisher
  estimators (P5), the analysis package, power simulation and pre-registration (P6); stream task order and composite
  withholding (coordinator).
- **Reviewed:** two fresh-context reviews (science: 2 Critical, 5 High; code: 4 High) found real defects; all were fixed
  with tests that fail on the earlier code ([reviews](reviews.md)).
- **Evidence:** fast suite 2,105 passed; slow-enabled suite 2,161 passed (4 daily-lane failures from the run crossing
  UTC midnight, all passing on rerun); plugin 61/61; a mock rehearsal of the S1 configuration (given order, H0p,
  lesson randomization) committed 2 blocks.
- **Development evidence (recorded DEV data, not a result):** the abstract trajectory form separates in- from
  out-of-distribution DEV runs (full trajectories AUC 0.70; pre-edit prefixes 0.66–0.69), while full-trajectory
  measures also predict the run's own outcome (AUC 0.66–0.80), which is why the pre-registered predictors use
  prefixes.
- **Open for the checkpoint:** the gatekeeping order makes the mechanism stage reachable only 8–14% of the time at the
  current margins; to be decided with the recomputed power (pre-registration §9).

## Stage A (2026-12-17 to 2026-12-18, live): complete at $70.22; checkpoint no-go on one criterion

- **Ran:** a fresh sealed pool (60 single faults, 25 composites; generator `gemini-4-neon` because Kimi K3 is retired
  on Copilot), 480 DEV reference runs, a 252-run LID pilot, S1 (10 tasks, $33.97), F (4 tasks committed before its
  cap) and a 126-run checkpoint evaluation of S1's frozen champion. 0 of 858 evaluation runs failed.
- **Checkpoint ([report](checkpoint.md), feasibility only):** 4 of 5 go criteria hold (runner properties, LID-1
  measurement validity, stream cost, infrastructure). Criterion 3 fails: the executor calls programs in 13–30% of
  runs and makes ≈ 0.3 LM sub-calls per run, and editors never edited or wrote a program, so Condition 2 cannot be
  tested through executor-driven use (LID-2 power 0.03). Recommended: a kernel-invoked program probe mode for
  Condition 2, editor program authoring for S1/S2's continuation, LID-1 as the only gate, and the refit thresholds.
- **Incidents and deviations:** [Stage A log](stage-a-log.md) (generator substitution, A3 dropped, the disk-full
  stop and its recovery, F's cap, the compose toolchain workaround).
- Stage B waits for the operator's decisions.

## Pre-Stage-B round and Stage A′ (2026-12-18 to 2026-12-19): complete, waiting for the operator

- **Operator decisions:** adjust fully and restart the streams; probe mode with both input sources; semantic
  sub-tasks; LID coverage descriptive only; LID-1 as the only gate; `gemini-4-neon` in every default
  ([plan](pre-stage-b-plan.md)).
- **Built:** the changes of the plan's §2 and its decisions made during implementation and review (§5, §6),
  summarized in the [handoff](../../../prototypes/evoh-b/HANDOFF.md) §1h and design doc Appendix I. Two fresh-context
  reviews (science 1 C / 5 H / 5 M / 5 L; code 0 C / 2 H / 3 M / 3 L), every finding fixed
  ([reviews.md](reviews.md)). Full suite 2,412 passed, 4 skipped, 1 xfailed; plugin 71/71.
- **Operator decisions after the reviews:** the LID-2 design rule with a weighted-Holm fallback; the probe-only panel
  capped at 40 singles (3-line methods allowed) plus 20 pairs, always built; CG-M in the secondary family (7 primary
  tests after the LID-1 gate).
- **Stage A′** ($14.62; [log](stage-a-prime-log.md); [checkpoint](checkpoint-a-prime.md)): criteria 1, 2, 4 and 5 hold
  (LID-1 AUC 0.757 on the new epoch; $1.83 per stream task; 1 infrastructure failure in 2,329). Condition 2 is now
  measurable (about 4–5 sub-calls per task and replicate in each family, 98–100% determinable, every pilot composite
  constituent reached) but not powered: the design rule selects S2-40 with weighted Holm, where joint LID-2 power is
  0.175, so LID-2 is pre-stated as expected to end inconclusive unless effects are small. Programs now carry work in
  natural use (`h0p`: 1.63 verified sub-calls per run; executor calls in 77 of 120 DEV runs). No editor wrote or
  edited a program.
- Stage B waits for the operator.

## Pilot B: hard tasks (2026-12-19, $9.13): complete

[Plan](pilot-b/README.md), [analysis](pilot-b/analysis.md), [log](pilot-b/log.md). Development evidence on 21 hard
tasks (new DEV triples, pilot pairs, real-commit tasks, hard DEV singles), a probe track and a 2-task stream, after
opening Stage A's sealed pilot results for calibration.

- The tasks separate harnesses (`h0` 0.69, `h0p` 0.52), but `h0p` never beat `h0` and lost on 4 of 21 tasks
  (−0.125, [−0.28, 0.00]); a diagnostic review found wrong-site fixes on symptom-only briefs, with programs or hooks
  involved in at most 2 of 7 losing runs; the triage hook mostly reported a start-state failure, and the finish hook
  never ran (no C10 policy in H0p).
- Composition of independent faults adds no difficulty for this executor (triples: no gap; pilot pairs: γ 0.14–0.22).
- Whole-file sub-call inputs were more accurate than bounded ones (fault site on DEV singles 0.91 vs 0.72), against
  LID-5's predicted direction; the same-change question is near chance (balanced accuracy 0.50–0.55).
- Hard-task streams take 2+ hours per block of 2 and about $3.6+ per task; no editor wrote a program.
- Decisions before the freeze are listed in the analysis's "Implications for Stage B".

## Pre-Stage-B decisions after pilot B (2026-12-19 to 2026-12-20, $10.06): complete, waiting for the operator

[Decisions record](pre-stage-b-decisions.md), [replication](pilot-b/replication.md), [Stage B runbook](stage-b-runbook.md).

- **Tested hypothesis (pre-registered replication): `h0p` loses on hard "attractor" faults — not replicated** (pooled
  `h0` 8/18, `h0p` 7/18, `h0p-nohooks` 7/18); pilot B's −0.125 is consistent with chance.
- **Harness fixes (new stream epoch `epoch:59339914119c935a`):** the triage hook shows only failures new since the
  start state; the finish hook left H0p's seed; `locate_entry_points` shows the executor only kernel-checked fields
  (no same-change flag, no completeness claim, kernel-written counts); `.evoh/` excluded from git. A fresh code review
  of the batch (2 High, 2 Medium, 5 Low) was fixed in the same epoch, including a manifest-relabelling custody hole.
- **Analysis and pre-registration:** LID-5 stays one-sided with a reverse-direction companion and refusal
  sensitivities; probe mode gives both localities equal deadlines; same-change is descriptive (the semantic family is
  the fault-site question); Stage B stream rules (S1′ list, ≤ 6 executors, recursion $40).
- **Probe-only panel sealed:** 40 singles, 19 pairs ($4.99); CG-M has 50 composite clusters.
- **Re-qualification on the final epoch ($3.80):** LID-1 AUC 0.734; thresholds `prefix_abstract`, k = 11, margin
  0.0434; Condition 2 measurable, not powered (S2-40 with weighted Holm, power 0.125).
- **Incident:** a sandbox restart wiped the private data held in RAM; findings were already recorded here, the pool
  was re-extracted from its sealed archive, and confirmatory outputs will use a committed-ignored `.evoh-private/`.
- **Before Stage B:** commit the `.gitignore` line; decide the runbook's open items (best-of-4, prep and recursion are
  not implemented; nine pre-registration ambiguities; the budget).

## Stage B, slice 1 (2026-12-20, $18.14): complete

[Slice report](results/stage-b/slice-1.md). After the freeze (`ba787b87…`), the confirmatory probe and S1′'s first two
blocks. **Condition 2 is falsified** (LID-2: held-out sub-call accuracy on kernel-checked questions 0.19 below DEV,
95% CI −0.33 to −0.04; the fault-site sub-task below the always-NONE baseline on held-out tasks); **locality is not
the active ingredient** (LID-5: whole-file inputs better, by 0.27 on fault-site questions); decomposition shows no
composition loss (CG-M, not decided at its fixed level). The drop comes with new tasks, not with composition; the DEV
and held-out faults come from different generators, which this slice cannot separate from novelty.

## Stage B, slice 2 (2026-12-20, $16.39): complete

[Slice report](results/stage-b/slice-2.md). Dropped by the operator: best-of-4, prep, the paused recursion, and the
`stock` and `h0p-nohooks` arms. The seed-arm evaluation (1,480 runs; it decides LID-1, C1-NI, LID-3a, LID-4, LID-3b and
CG-1) is 10% done; S1′ has 3 of 9 blocks committed. An exploratory HOLDOUT probe suggests that slice 1's Condition-2 drop
on kernel-checked questions comes mostly from the held-out tasks' different fault generator, not from novelty as such
(6 tasks per side; exploratory). Total spend $138.56; about 54 h of compute remain at 6 workers.

After slice 2: [where the hypotheses stand and the minimal remaining plan](results/stage-b/after-slice-2-plan.md). The LID
verdict is already fixed by the pre-registered rule (**Falsified**, micro family); the remaining tests describe Condition 1,
composition, causal contribution and retention.

Slice 3 (running from 2026-12-21 00:37 UTC): [the minimal plan](results/stage-b/slice-3.md), one long run.
Slice 3a (2026-12-22): **Condition 1 holds** (LID-1 AUC 0.734; C1-NI: held-out runs as similar to successful DEV runs as
DEV runs are) and **transfer holds** (LID-3a); programs plus hooks do not induce LID (LID-4), sub-call error does not
explain the reward drop (LID-3b), and the composition gap narrowing is not shown (CG-1). The executor generalizes; the
programs' sub-calls do not, and that barely affects outcomes.
Slice 3b (2026-12-22): retained improvement **RET-1:s1** +0.025 (not rejected; upper bound ≈ 0.06) and causal
contribution **CAUS-1** (tree, programs, interaction) not rejected: neither the evolved tree nor the programs measurably
change held-out outcomes. Spend $231.40. Open: S2, CAUS-2, the final analysis.

## Stage B closed (2026-12-22): final verdict

[Final report](results/stage-b/final.md). **Falsified: sub-calls are less reliable on new inputs (Condition 2, micro
family).** The executor generalizes (Condition 1 and transfer hold), the programs' sub-calls do not, and that barely
affects outcomes; programs plus hooks do not induce LID, locality is not the mechanism, and neither composition
(CG-1, CG-M), causal contribution (CAUS-1, CAUS-2) nor retained improvement (RET-1:s1, +0.025) is shown. Exploratory:
the Condition-2 drop looks tied to the held-out faults' different generator. Scope: seed programs plus hooks. Total
spend $231.40 of $500.

## Data kept after Stage B (2026-12-22)

Only the tasks are kept: [`pool.tar.zst`](pool.tar.zst) and [`probe-pool.tar.zst`](probe-pool.tar.zst) (held-out; their
manifests and READMEs in [`assignment/`](assignment/)), the DEV composites
([`tasks/dev-composites/`](tasks/dev-composites/)), and the exposure log
[`assignment/exposures.jsonl`](assignment/exposures.jsonl). All three archives were publicly re-sealed (host paths in
bundle metadata replaced by logical roots; task content unchanged;
[`assignment/public-reseal-2026-12-22.json`](assignment/public-reseal-2026-12-22.json)); `evoh pool verify` passes. The
result data and the streams' records (S1, S1′, F, A′4, pilot B) were deleted; the reports and content-free summaries
stay. Extract the pools only to evaluate, outside the repository ([`../DATA.md`](../DATA.md)).

