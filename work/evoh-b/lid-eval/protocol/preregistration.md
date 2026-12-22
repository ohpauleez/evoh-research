# Pre-registration: evoh-b final evaluation (LID, compositional generalization, causal contribution, retention)

**Status:** draft, third round (2026-12-18, with the coordinator's follow-up decisions), rewritten for the pre-Stage-B plan
([`../pre-stage-b-plan.md`](../pre-stage-b-plan.md)) after the Stage A checkpoint ([`../checkpoint.md`](../checkpoint.md))
failed go criterion 3. It becomes binding when the analysis code is frozen (§11); from then on every change is a
recorded deviation (§10). The confirmatory panel, the DEV composites and the HOLDOUT tasks are not run, probed or
labelled before the freeze.

**What changed in this round.** Condition 2 is now tested over two roots: **probe mode** (C2-P, primary; the kernel
invokes each program on fixed inputs from every task) and **natural use** (C2-E, secondary). A **semantic sub-task**
(fault-site localization and the decomposition of multi-failure logs) is labelled at analysis time and tested in its
own family and by a new hypothesis, **CG-M** (secondary family since 2026-12-18). **LID coverage** in natural use is
recorded with no floor.
**LID-1 gates the tests that use trajectory similarity** (C1-NI, LID-3a, LID-4, LID-3b; since 2026-12-20; LID-1 at
0.005), then weighted Holm on 0.045 across the other primary tests. **Condition 2 (LID-2) is one-sided
non-inferiority** in each sub-task family, and the two families form **one** intersection-union test (one Holm slot).
CG-M uses four triage replicates. The thresholds are the re-qualification refit (`prefix_abstract`, k = 11, Condition-1
margin 0.0434; not provisional), adopted at the freeze (§4.7, §10).

**Review round (2026-12-18).** The LID-2 design is chosen at the checkpoint by a mechanical rule (§8). LID-2's semantic
family is standardized by truth class (attainable or not; same change YES or NO) and scores same change by balanced
accuracy (§4.4); Condition 2 also needs the held-out LM above the rule and always-NONE baselines (the level condition,
§7). A new secondary test, C2-PE, compares program-level effectiveness (§6.1). CG-M credits a constituent only from its
own failure records and uses Gaffke's bounded-mean test, because the exact sign-flip is liberal under structural zeros
with rare large drops (§6.1, §11). LID-5 uses only units whose whole-file prompt holds the bounded content. Contrasts
of `h0p` with `h0` measure the programs **plus** the hooks. The fresh panels' fault generator differs from DEV's (§2).

**Operator decisions (2026-12-18, after the CG-M options analysis).** CG-M moves to the **secondary family**: no test
that keeps its level under every null reaches useful power at the primary family's levels. The primary Holm family is
now 7 tests after the LID-1 gate, and the secondary family 11. The **probe-only panel** (40 fresh singles generated
with `--min-lines 3`, and their disjoint pairs: 20 planned, **19 sealed** on 2026-12-19, §10) is **always built** after
the Stage A′ checkpoint and the operator's go, whatever the LID-2 design rule selects: its pairs serve CG-M (51
composite clusters planned, **50** as sealed), and LID-2 reads it only under S2-40. Compositional claims at the mechanism level are secondary evidence.

**Pre-Stage-B decisions (operator, 2026-12-19, after pilot B; [`../pre-stage-b-decisions.md`](../pre-stage-b-decisions.md)).**
Pre-freeze design changes made after seeing development evidence (DEV, the pilot panel, pilot B), never confirmatory
data; each is logged in §10. **LID-5 stays one-sided**, with a pre-registered descriptive companion (the reverse
direction, whole-file − bounded, with intervals) and a deadline-refusal sensitivity beside it; probe mode gives both
localities the same deadline (§5). **LID-2's semantic family is the fault-site question only**: same change
(`locate_same_change`) moves to descriptive reporting and the prevalence rule is superseded (§4.4); "every labelled
check" in C2-E, LID-5 and LID-3b means the micro and fault-site checks. **Stage B's streams** get more tasks in the
10–70% pass band, a concurrency cap and a $40 paused-recursion step; program authoring is reported as not exercised if
no stream writes or edits a program (§2, §7).

**Staged Stage B (operator decisions, 2026-12-20; logic-based, not data-driven; §10).** Stage B runs in **slices**.
Slice 1 is the confirmatory probe (`stageb-s1-probe`, 195 tasks, §2) and S1′ blocks 1–2 (DEV only); later slices run
the confirmatory evaluation for the executor-run primaries, then the rest of S1′, S2, F′ and their arms. After a slice,
the remaining parts may be run as registered, reordered or dropped, never redesigned. **LID-1 gates only the tests that
use trajectory similarity** (C1-NI, LID-3a, LID-4, LID-3b); LID-1 is tested at 0.005, the seven Holm tests share
0.045, and LID-1's share passes to the four it gates when it holds (FWER ≤ 0.05 over all eight). A slice decides each test whose inputs are complete at its
**fixed worst-case level** (weighted Bonferroni: LID-1 0.005, LID-2 0.0225, every other primary test 0.00375, secondary tests
0.05/11), valid whatever later slices run or drop; the final analysis (weighted Holm) can add rejections, never
withdraw one (§5).

**Plan:** [`../README.md`](../README.md), [`../pre-stage-b-plan.md`](../pre-stage-b-plan.md). **Code** (all in
`prototypes/evoh-b/core/`): `lid_eval.py` (measurements and the per-sub-call rule), `lid_probe_analysis.py`
(probe-mode rows, labels, CG-M quantities, coverage), `lid_label.py` (the semantic labeller), `lid_eval_analysis.py`
(estimators, testing order, verdict, checkpoint, power), `lid_eval_cli.py` (`evoh lid-eval ...`). **Frozen inputs in
this directory:** [`analysis_spec.json`](analysis_spec.json) (schema v6: arms, margins, iterations, seed, the testing
order, declared inputs), [`lid_thresholds.json`](lid_thresholds.json) (prefix cap k, primary representation,
Condition-1 margin; SHA-256 digest), [`power.json`](power.json), [`lid1_recorded_dev.json`](lid1_recorded_dev.json)
(development evidence, §4.8).

## 1. Questions

The main question is whether the **locally in-distribution (LID)** hypothesis of harness-cg holds in evoh-b: when
orchestration lives in explicit, evolved LM programs (C11), does each model call stay familiar and reliable on new
tasks, and does that produce compositional generalization? harness-cg bounds the train-test gap by (A) root-controller
shift plus (B) sub-call shift (App. D.2, eqs. 7-13). LID needs both: similar root behaviour (**Condition 1**) **and**
sub-calls that still succeed on new inputs (**Condition 2**).

evoh-b has two roots, so Condition 2 is measured twice:

| Part | Root | Measure | Role |
|---|---|---|---|
| **C2-P probe mode** | the programs, invoked by the kernel on fixed inputs from every task | sub-call accuracy against ground truth: DEV vs held-out, singles vs 2- and 3-fault composites, bounded vs whole-file inputs | primary: it does not depend on whether an executor chooses to call a program |
| **C2-E natural use** | the executor plus the harness-driven hooks (`policies/c11_hooks.json`) | acceptance and accuracy of the sub-calls that occur in real runs | secondary (ecological) |

Around that core: the semantic decomposition of compositions (CG-M), the causal contribution of the evolved tree and
the programs (L4), retained improvement on held-out tasks after adaptation stops (L5), and a comparison with Harness²
library-only retention.

## 2. Data, blinding and frozen inputs

| Set | Contents | Used for |
|---|---|---|
| DEV single tasks (60) | DEV synthetic faults (40, the reference family), DEV raf and logprof tasks (20) | LID reference set; LID-1; DEV side of LID-2, C1-NI and LID-4; DEV gain |
| DEV composites (12) | New combinations of DEV primitives, withheld from every stream | CG-1 and CG-M (stratum "DEV"); confirmatory evaluation and probe only |
| Pilot panel (PROSPECTIVE) | 15 fresh single faults, 4 pairs, 2 triples | Development evidence only |
| Pilot-development DEV composites (`cg_role: pilot_development`; pilot B's 6 triples, `pilot-b/addendum-pilot-b-triples.json`) | New 3-fault combinations of DEV primitives (never a protected pairing), withheld from every stream | Development evidence only (`pilot-b/analyze_pilot_b.py`); never in any analysis of §4–§6 |
| Confirmatory panel (PROSPECTIVE) | 45 fresh single faults, 14 disjoint pairs and 5 disjoint triples of them (64 tasks, 21 clusters) | Every confirmatory test |
| HOLDOUT (12) | Existing held-out tasks (6 forward-dated real bugs; synthetic faults by DEV's generator) | Secondary set (RET-1 by set); the same-generator stratum of LID-2 (descriptive; not computed in Stage B: HOLDOUT is not probed, §10) |
| Probe-only panel (PROSPECTIVE, `panel: "probe_only"`; sealed 2026-12-19: `assignment/probe-pool-manifest.json`, `manifest_sha256` `f78b27438ac077c6…`) | 40 fresh single faults generated with `--min-lines 3` (3-line target methods allowed, unlike the confirmatory pool) and no re-attempted targets ($4.99), and **19** disjoint pairs of them (one single had no valid partner); probe mode only (no evaluation runs); each pair with its two singles is one cluster, the 2 unpaired singles one each (21 clusters) | CG-M (stratum "probe-only": 19 of its 50 composite clusters); LID-2's held-out side only when the design rule selects S2-40; custody as the confirmatory panel |

**Fault generator.** The DEV faults, the HOLDOUT synthetic faults and the vault were generated by Kimi K3 (`#max`). Kimi
K3 was retired on Copilot before the fresh pool was built, so the pilot and confirmatory panels' faults (and their
composites) were generated by `github-copilot/gemini-4-neon`, which the operator accepted as the substitute on
2026-12-18 (`../stage-a-log.md`). Held-out minus DEV therefore also crosses a generator change. The report gives
difficulty proxies by split (the attainable ceiling, the listed rate, the always-NONE and rule baselines, LM − rule;
§4.4) and the HOLDOUT synthetic faults, whose generator is DEV's, as a same-generator stratum of LID-2 (descriptive;
not available in Stage B, whose probe does not cover HOLDOUT: §10).

**Arms.** `stock`, `h0` (tree, no programs), `h0p` (programs **plus hooks**), `h0p-nohooks` (programs listed, hooks
off), `h0p-unbounded` (programs, whole-file sub-call inputs), the stream champions `s1`, `s2`, `s1-noprog`, and the
retention, search and Harness² arms of §6.

**Probe mode** (`evoh eval probe`, `core/lid_probe.py`). Per task and input source, the kernel derives fixed inputs once
(`hidden_log`: the start state run against the hidden tests, measurement-only and never shown to an executor;
`public_probe`: Sol's reproduction probes from the brief, a realism subset) and runs each applicable seed program in
the bounded and the whole-file locality, r = 2 replicates (fresh sub-calls each); `triage_build_log` runs r = 4 on
every composite and on its constituents (DEV, panel and probe-only pairs) for CG-M. LID-2, LID-5 and LID-3b use the first two
replicates of every probe unit (the design every task and program shares; declared probe evaluations in their
declared order first); CG-M uses every triage replicate. Rows (`probe_runs.jsonl`) are content-free; the program
outputs, items, model and rule answers, test ids and logs stay in private records.

**LID-2's DEV reference is the training distribution of the program source.** The primary LID-2 probes the seed
programs (`h0p`); their DEV reference is the 40 DEV single faults, whose messages the seed programs and the kernel's
ground-truth parsers were designed on. A probe of an evolved program source (a stream's state version; descriptive
only) uses as reference the DEV tasks that stream trained on. Fresh faults that no program designer and no stream has
seen are held-out for every program source, whatever split label they carry; they never join a DEV reference.

**Interleaving.** The confirmatory evaluation runs the DEV reference set interleaved with the held-out tasks (every
DEV single task, `h0p` at r ≥ 4, the other LID arms at r ≥ 2); the confirmatory probe evaluation (`stageb-s1-probe`,
Stage B's slice 1) covers the 60 DEV reference tasks, the 12 DEV composites, the confirmatory panel (64) and the
probe-only panel (40 singles, 19 pairs): **195 tasks**. HOLDOUT is not probed: the selected design (S2-40, §8) does not
use it (`lid2.include_holdout` false), so the same-generator stratum is not computed (2026-12-20, §10). Confirmatory LID-1, LID-2, C1-NI and LID-4 use only
these DEV rows; Stage A and A′ DEV rows are calibration and development evidence.

The code enforces this (`select_runs`, `select_probe_rows`, `check_label_custody`, `lid_label.label`):

- **Pilot mode** reads rows of purpose `reference`, `pilot` or `checkpoint` on DEV single tasks and pilot-panel tasks
  (evaluation and probe rows alike). Everything else is dropped and counted. Pilot results are development evidence.
- **Confirmatory mode** reads only rows of purpose `confirmatory`. `analysis_spec.json` declares, before the freeze,
  the confirmatory evaluation ids, the confirmatory probe ids (the probe-only panel's included), the DEV reference task
  list, the arms and the **two sealed pool manifests** (`inputs.pool_manifests`: `assignment/pool-manifest.json`, the
  confirmatory and pilot panels, `manifest_sha256` `58034170f448c826…`; `assignment/probe-pool-manifest.json`, the
  probe-only panel, `f78b27438ac077c6…`); a row from an
  undeclared evaluation, probe evaluation, arm or DEV task **refuses the analysis**. Confirmatory mode reads both
  manifests, refuses one that is missing, whose content does not match its `manifest_sha256` or whose hash is not the
  declared one, and refuses a PROSPECTIVE evaluation or probe row whose task and panel no declared manifest lists (so
  the probe-only panel's rows are read against the probe-only manifest). The analysis refuses to run
  unless the code hash equals the frozen hash (§11), and refuses semantic labels unless every label file comes from a
  confirmatory labelling run of the frozen code (`labeller_sha256`). There is no override.
- **The labeller's custody** mirrors the runner's purpose rules. Without `--confirmatory` it refuses the whole run
  (before reading any bundle or private record) when any input row belongs to a protected task (HOLDOUT, the
  confirmatory panel, a DEV composite or evaluation-only DEV task) or has purpose `confirmatory`. With
  `--confirmatory` it needs the freeze record and the frozen hash, and labels only rows of purpose `confirmatory`.
- **DEV composites run before the freeze** (any row of another purpose, or an exposure row) are excluded from CG-1 and
  CG-M and listed.
- **Pilot-development DEV composites** (the runner marks their rows `cg_role: pilot_development` and
  `pilot_development: true`; it runs them only under purpose `pilot` or `reference`, never in a confirmatory spec).
  The labeller labels their rows of those purposes in pilot mode and a confirmatory labelling run skips them; every
  analysis, in both modes and whatever the purpose, drops a row carrying either marker first and counts it
  (`EXCLUDED_CG_ROLES`, unioned with `excluded_cg_roles` in `analysis_spec.json`, so a spec cannot readmit them). They
  never enter CG-1, CG-M, LID-2 or any other test, the DEV reference set or the freeze's declared inputs.
- The pilot panel never merges into the confirmatory panel. No development agent reads held-out bundle contents; the
  labeller reads them mechanically when the coordinator runs it, and writes content-free labels only.

**Stage B streams (design; decision 5, 2026-12-19).** The streams restart on the new epoch (S1′, S2, F′; DEV tasks only,
every DEV composite and every pilot-development composite withheld). **Task lists:** S1′ keeps its original order and
adds DEV tasks in the **10–70% pass band** (their pass rate over the existing Stage A and A′ runs: raf tasks, hard DEV
faults and real-commit tasks), because editors work only when base runs fail; the exact list is written by the
coordinator in the Stage B runbook before the streams start, never chosen from stream outcomes. S2 runs S1′'s first 20
tasks in reverse order; **F′ keeps S1′'s first 16 tasks** in S1′'s order (PROC-1 compares F′ with S1′'s state after
its 16th task). **Concurrency** is capped at about 6 executors across all tracks (streams, evaluations and probe mode),
the load above which pilot B saw runs slow by 1.2–1.7×. The **paused-recursion** step (`rec:s1`, `rec:f`) is trimmed
from $60 to **$40**. **Program authoring:** the editors' prompt is unchanged; if no stream writes or edits a program
(no tree of a stream's current state version differs from the seed programs), the report states that program authoring
was **not exercised** and the verdict's scope is "seed programs plus hooks" (§7, §8). None of these changes a test,
an arm or a hypothesis.

## 3. Unit of analysis, clusters and missing data

- **Unit: the task.** For each (task, arm), the value is the mean over the task's completed replicates; for probe
  mode, over its probe calls and replicates.
- **LID-2, C2-E and C2-PE use a sub-call-weighted ratio.** Within a stratum, a side's accuracy is Σ correct / Σ
  determinable sub-calls over that side's clusters (a ratio estimator, so a task with more sub-calls weighs more), not
  a mean of per-task accuracies. The clusters are the bootstrap units. §4.4 gives the full estimator.
- **Clusters.** Tasks that share a manifest group, and each composite **with its constituents** (P1
  `lineage_group_ids`; each primitive is in at most one composite), form one cluster (union-find). Tests and bootstrap
  intervals use cluster means, so dependent tasks never count as independent evidence.
- **Missing outcomes are excluded, never scored 0.** A run counts for outcomes only when `status = completed` and it
  has an outcome. A probe unit counts when its program ran (`completed` or `abstained`); `infra_error`, `skipped`
  (no input of that kind), `refused` and `spend_capped` units drop out and are counted.
- **Differential missingness.** If the share of held-out runs without an outcome differs between arms by more than 5
  percentage points, the report flags every contrast as possibly biased by missingness. For each LID-2 family, if
  the determinable share of the dispatched sub-calls differs between DEV and held-out by more than 5 points, the
  report flags LID-2 as possibly biased by selection on scorable items, and a worst-case sensitivity scores the
  held-out undeterminable sub-calls as incorrect.
- LID measures need a completed run with a trajectory; (a1) and (a2) need at least k = 3 eligible references.

## 4. Measurements

### 4.1 The pre-outcome prefix

A full trajectory reveals its own outcome (passing runs are shorter; failing runs retry and re-test), so Condition-1
and transfer predictors use the **prefix**: the tool calls **before the first edit** (an edit tool, or a shell
command that writes files), capped at **k** calls. **Rule:** k = the median number of tool calls before the first
edit over the completed DEV single-fault runs of all arms, rounded up, at least 3; fitted before the freeze and frozen
in `lid_thresholds.json`. Full-trajectory versions are secondary, labelled **concurrent association**.

### 4.2 Trajectory representations

Each prefix (or full trajectory) is tokenized with the harness-cg simlib tokenizer and compared with the exact multiset
weighted Jaccard (App. D.3), in two forms: **surface** (one `tool compact-input` line per call) and **abstract** (one
line per call from a closed vocabulary: tool names, seed-program names, input key names, shell command categories,
Maven goals, git subcommands, path roles, a few flags; never a path, class, method, test name, pattern, literal or
content; no outcome-revealing flag). `*_noprog` variants drop the `evoh_program` lines (LID-4 sensitivity).
**Primary representation rule:** the prefix representation with the highest arm-stratified LID-1 AUC on DEV/pilot
data (ties: `prefix_abstract`).

### 4.3 Measures per run (none uses the run's own outcome)

The reference set of a run is the **same arm's** completed runs on DEV single faults, **equalized across the LID arms**
(the tasks every arm has; per task the smallest replicate count; keyed order), never the run's own task, its manifest
or lineage groups, or (composites) a constituent. DEV runs are therefore measured leave-one-task-out.

| Measure | Definition |
|---|---|
| (a1) `sim_knn_success` | Mean similarity of the 3 nearest **successful** references |
| (a2) `neighbor_reward`, `neighbor_full_pass` | Mean graded outcome / full-pass rate of the 3 nearest references with a known outcome |
| Length controls | The 3 nearest successful references by token length and by call count; `neighbor_full_pass_len` (neighbours by token length only) |
| (a3) `sim_union`, `sim_best_pair` (composites) | Similarity to the combined trajectory of one run per constituent in the same arm; the fallback, the best union of two successful references |

### 4.4 Sub-call accuracy: one rule for both roots

The unit is the **dispatched sub-call** (`lid_eval.call_subcall_rows`, used for evaluation runs and probe calls alike).
Only checks with `linked: true` count. A sub-call is correct when every labelled check is correct, undetermined without
a label; "every labelled check" means the micro checks and the semantic checks of the **confirmatory kinds**
(`lid2.semantic_kinds`: the fault-site question since decision 4; `checks_value`), so a sub-call that asks only same
change is undetermined for C2-E, LID-5 and LID-3b. **A dispatched sub-call that was never answered is not correct**
(unless its call asks only same change and no micro question: then it is left out). Primary accuracy = correct / dispatched;
answered-only accuracy is secondary; the answer rate is reported. Second-model agreement never counts.

**Two families of checks.**

- **Micro** checks are labelled by the kernel at run time (`oracle_passed`): pointer validity, relations, categories,
  extracted diagnostic fields.
- **Semantic** checks (`semantic: true`; `triage_fault_site`, `locate_same_change`) have no run-time label; the
  labeller (`evoh lid-eval label`, `core/lid_label.py`) labels them at analysis time. **Since decision 4
  (2026-12-19) only the fault-site question (`triage_fault_site`) is confirmatory**: LID-2's semantic family is the
  fault-site question, and same change (`locate_same_change`) is labelled and reported descriptively (below and §6.2).
  The executor no longer sees the same-change flag (harness fix 2c, decision 2), so the question no longer
  acts on the harness; its balanced accuracy on development data was near chance.

A sub-call with checks of both families (a triage sub-call answers the category and the fault site) counts once in
each family. An unanswered dispatched sub-call is attributed to the family most of its call's answered sub-calls have;
without one it is counted apart (`unattributed_unanswered`).

**Ground truth of the semantic checks** (never shown to executors or editors; the labeller and Q1's candidate rule
are frozen before A′1, §10):

- *Fault sites* = the methods the task's reference fix touches: every hunk of `hidden/reference_fix.patch` is located
  in the start workspace (at its header line, else at the nearest exact match of its old-side lines) and mapped onto
  the declarations that enclose each removed line (an inserted line counts when the lines on both sides lie in one
  declaration), plus the fault target recorded at generation. A composite constituent's fault sites come from its own
  fix (`hidden/constituents/<task>/reference_fix.patch`). Sites compare by file-qualified method identity
  (`programs.site_identity`: file, declaring type, method; lambdas reduced to their method) whenever the answer's or
  option's pointer is known, else as `SimpleClass.method`. The reading of a fix (`lid_label.touched_declarations`) is
  the same one probe mode uses to derive `locate_entry_points` fix targets. A task without a reference fix (the
  real-commit DEV bundles) has no semantic ground truth: its semantic checks stay unlabelled (`no_reference_fix`,
  counted); it is not in the LID-2 DEV reference (the 40 DEV faults) either.
- *Constituent of a failure*: `composition.json` `constituent_hidden_tests`.
- *Same change*: an entry point needs the same change iff its method is a fault site of the target's constituent.
  The question is defined only when the target is itself a fault site of some constituent; otherwise (e.g. a
  `rule_top` input whose target the fix does not touch) it has no true answer and stays unlabelled
  (`target_not_fault_site`, counted).

**Labelling rules.** A `fault_site` answer is correct iff it names a fault site of the failing test's own constituent,
or is NONE when none of the question's **candidate options** is one; `unlisted:` and `unparsed` answers are not
correct; a NONE answer whose options are unknown is unlabelled unless the first option (the rule's answer) is a fault
site. A `same_change` answer is correct iff YES/NO matches. **Rule baseline:** the same rules applied to the rule-only
answer the program records (`rule_answer`: the first fault-site candidate, ranked by stack frames, then methods the
failing test calls; the deterministic relation for same change); it measures what the sub-calls add. The older
first-production-frame rule (`rule_answer_frame`) is a second, descriptive baseline. **Always-NONE baseline:** NONE
for every fault-site question (correct iff the question is unattainable); for same change, always NO (balanced
accuracy 0.5 by construction).

**Truth classes** (content-free label fields): a fault-site question is **attainable** when some candidate option is a
fault site of the failing test's own constituent (the attainable ceiling; unknown when the options are unknown); a
same-change question is **YES** or **NO**. The labeller also records whether the LM answered NONE and the number of
options. The report gives, by split (DEV, held-out, HOLDOUT, HOLDOUT synthetic faults): the attainable ceiling, the
listed rate (questions with at least one option), the always-NONE accuracy, the LM's NONE rate, the rule baseline's
accuracy and LM − rule.

**The semantic family's estimator.** Strata are program × semantic kind × truth class × locate input source
(`fix_target` or `rule_top`); with the fault-site question alone (decision 4) they are the triage program × truth class
(attainable or not). On each side (DEV, held-out), a fault-site stratum scores A(s) = Σ correct / Σ
determinable over the side's clusters. A same-change super-stratum (program × locate input source), wherever same change
is scored (its descriptive report), scores its
**balanced accuracy** BA = ½ (A(YES) + A(NO)), the mean of TPR and TNR, each a ratio over the side's clusters; it is
scored only when both classes have determinable sub-calls on that side. A dispatched sub-call never answered has no
truth class: its program's strata score (1 − u) × A, with u the share of the program's determinable sub-calls that
went unanswered on that side, so correct / dispatched keeps its meaning. The difference is Σ_s w_s (score_H(s) −
score_D(s)) over the strata scored on both sides, w_s the held-out share of determinable answered sub-calls. The
micro family uses the same estimator with program strata. The unstandardized difference (pooled ratios) is reported
beside it. An unanswered dispatched sub-call carries its call's semantic kinds: one of a call that asks only same
change is out of the semantic family.

**Same change is descriptive (decision 4, 2026-12-19).** Reported beside LID-2, never tested and never part of
Condition 2 (`same_change_descriptive`), on the probe rows LID-2 uses: per side (DEV singles, LID-2's held-out side,
HOLDOUT) the labelled sub-calls, accuracy, TPR, TNR, balanced accuracy, YES prevalence and the rule baseline's accuracy
and balanced accuracy (always NO: 0.5 by construction); the held-out − DEV difference of balanced accuracy
(standardized to the held-out program × locate input source mix) and of plain accuracy, each with 90% and 95%
cluster-bootstrap intervals. The **prevalence rule** (same change would have left the semantic family when fewer than
10% of the DEV singles' labelled same-change sub-calls were YES) is **superseded**: it is never applied, and its numbers
(DEV YES count, prevalence, the former floor 0.10) are still reported (A′1: 42 of 106, 0.40, so it would have kept same
change).

**Realism check** (descriptive): per task, accuracy on the public-derived inputs minus that on the measurement-only
inputs (bounded locality), over the tasks that have both.

### 4.5 CG-M quantities (probe triage calls)

Per triage call on a task's measurement-only log, from the decomposition labels (`decomposition_summary`):

- **Per-constituent fault-site recall**: constituent j's fault site is the fault site of a defect of one of j's
  **own** failure records (its failing tests); a record whose site belongs to another constituent credits nobody.
  The mean over constituents. A single task has one constituent, so its recall is its fault-site accuracy at task
  level.
- **Adjusted Rand index** of the defects against the constituent map, over the failure records the map assigns to one
  constituent (a record without a defect is a defect of its own); composites only.
- **Per-record accuracy**: the record's fault site belongs to its own constituent.
- **Attainable ceiling**: constituent j's fault site is among the candidate options of one of j's own records.
- **Reach**: constituent j has at least one record the LM was asked about; with Q1's counts per call (records in the
  log, records asked, failures omitted from the output, test classes in the log and asked).
- The same quantities for the rule-only decomposition (`rule_defects`, `rule_fault_site`).

### 4.6 LID coverage in natural use (descriptive; no floor)

Per completed run: a program call is **verified** when the kernel accepted it; a run is **covered** when some verified
call has at least one answered, linked sub-call. Every quantity is reported three ways: **combined**,
**executor-invoked** and **hook-invoked** (the call record's `invoked_by`: `executor` or `hook:<name>`). A call without
`invoked_by` is the executor's (Stage A records; arms without hooks, where nothing else invokes a program); when the
runner could not attribute a run's calls (hooks on, invoker missing: both row-level counts null) they are counted
apart as `unknown`, never guessed. A composite constituent is covered when such a sub-call carries a label that
attributes it to that constituent. Reported per arm, split and kind: runs with program calls, covered share, program
calls and verified sub-calls per run, and the share of composite constituents covered (each combined, executor,
hooks); the **executor-invoked** figures are the headline. The **program-call rate** keeps its Stage A meaning
(completed runs with at least one executor-invoked call);
the hook-invoked and combined rates are reported beside it. H0p's seed hooks policy holds only the
`triage_on_test_failure` hook (decision 2b, 2026-12-19: the finish hook needs a C10 policy, never fired in `h0p`, and
was removed from the seed; editors may add it together with a C10 policy), and the triage block shows only failures
new since the start state (decision 2a). Hook calls never enter the trajectory representations (they are not executor
tool calls, and tool outputs are excluded). No threshold: whether the mechanism is active enough in natural use to
matter is for the reader.

### 4.7 Thresholds and frozen inputs

`lid_thresholds.json` freezes k, the primary representation and the Condition-1 margin (§5) with a digest. The file
adopted at the freeze is the **re-qualification refit** on the final stream epoch's DEV reference runs
(`requal-a3-dev`, `evoh lid-eval calibrate`; `checkpoint-requal/lid_thresholds.proposed.json`, copied unchanged with its
fit provenance): `prefix_abstract`, k = 11, m_C1 = 0.0434, LID-1 AUC 0.734, not provisional, digest
`439bb10db49fb6144916fa16ed45ccc9e7c252b321ae0ff1b7c212b580d673f1`. It replaced the Stage A refit (A4 and the A5 pilot:
`prefix_abstract`, k = 11, m_C1 = 0.037, provisional), because the hooks change trajectories; that refit is an allowed
checkpoint change.

### 4.8 Development evidence already seen (DEV and pilot data only)

- **Stage A** (A4 DEV reference, A5 pilot; previous epoch, no hooks): LID-1 AUC prefix_abstract 0.688, prefix_surface
  0.677 (full trajectories 0.753, 0.717); length controls 0.46-0.48; prefix median 11 calls (quartiles 8, 15; 0.9% of
  runs never edit); DEV ID-OOD gap 0.074, so m_C1 = 0.037. Natural-use sub-call accuracy 0.74 (`h0p`, 92 sub-calls)
  and 0.71 (`h0p-unbounded`, 57), every check linked and answered; about 0.3 sub-calls per `h0p` run.
- **Recorded P-track DEV runs** (`lid1_recorded_dev.json`; earlier epochs): prefix_surface 0.692 [0.556, 0.829],
  prefix_abstract 0.657 [0.515, 0.804], full abstract 0.704.
- No held-out probe accuracy, no held-out semantic label and no arm contrast was read for this rewrite.

## 5. Primary family: LID-1 gates the similarity-based tests, then Holm (alpha = 0.05)

"Held-out" means the confirmatory panel. The program arm is `h0p`. Probe-mode tests use the measurement-only inputs
(`hidden_log`) in the bounded locality unless stated.

| Step | ID | Claim | Estimand and test | Holds when |
|---|---|---|---|---|
| gate | LID-1 | Similarity separates in- from out-of-distribution runs | Arm-stratified AUC of prefix (a1), DEV single faults (leave-one-task-out) vs DEV raf/logprof, confirmatory DEV runs only; one-sided cluster-label permutation | rejected at **0.005** **and** AUC ≥ 0.60 |
| Holm | LID-2 | Condition 2 (C2-P): executing the root's actions stays effective on new tasks | Per family (micro checks, standardized to the held-out program mix; semantic checks, i.e. the fault-site question since decision 4, to the program × semantic kind × truth class × locate input source mix, §4.4): held-out minus DEV probe sub-call score (correct / dispatched); **one-sided non-inferiority**, H0: difference ≤ −0.10, studentized: p = P(T_{k−1} ≥ (d + 0.10) / (SE × √(k / (k − 1)))), SE from a DEV/held-out-stratified cluster bootstrap (10,000 draws), k = the smaller side's number of clusters. LID-2's p is the **intersection-union** p = max(p_micro, p_semantic): level alpha for "both families are non-inferior", with no adjustment between the families. The two-sided intervals and the percentile p are reported descriptively | rejected (both families non-inferior) **and** the level condition (§7) |
| Holm | LID-3a | Transfer: held-out reward follows nearest-DEV-neighbour reward | Level on held-out single faults in `h0p`: mean over clusters of (prefix neighbour full-pass rate − full pass); H0 drop ≥ 0.10; exact sign-flip on (0.10 − drop) | rejected **and** the prefix neighbour reward beats the length-only neighbours (cluster correlation r > r(length-only)) |
| Holm | C1-NI | Condition 1 on held-out tasks | `h0p`: held-out minus DEV (LOTO) mean prefix (a1); non-inferiority at m_C1 = half the DEV ID-OOD gap, H0 d ≤ −m_C1; studentized as LID-2 with the stratified cluster-bootstrap SE | rejected |
| Holm | LID-4 | Programs **plus hooks** induce LID | Difference in differences: [held-out − DEV(LOTO)] prefix similarity in `h0p` (programs + hooks) minus the same in `h0` (equalized references); one-sided two-sample cluster permutation | rejected |
| Holm | LID-5 | Locality is the active ingredient (the mediator manipulated) | Probe sub-call accuracy (every labelled check: micro and fault site, §4.4) bounded − whole-file, paired by input unit (task, source, program, input), held-out tasks, **only units whose whole-file prompts hold everything the bounded prompts do** (Q1's `prompt_superset`; every unit enters, flagged, when the flag is not recorded); per-task means; exact sign-flip on cluster means, one-sided | rejected |
| Holm | LID-3b | The drop decomposes into (A) root shift and (B) sub-call error | OLS over held-out (task, arm) cells of `h0p` and `h0p-unbounded`: drop = prefix neighbour graded reward − graded outcome, on A = 1 − prefix (a1) and B = probe sub-call error at the arm's locality; intersection-union of one-sided cluster-bootstrap tests | rejected (both β > 0) |
| Holm | CG-1 | Programs **plus hooks** narrow the compositionality gap | Relative gap γ = 1 − Σ p_AB / Σ ∏ p_constituent (ratio estimator), Δγ = γ(`h0`) − γ(`h0p`); one-sided arm-swap randomization over composite clusters | rejected |

**Procedure (graphical, FWER ≤ 0.05 over all eight; operator decision 2026-12-20).** LID-1 is tested at
**0.005** (it holds when rejected at 0.005 and AUC ≥ 0.60). The seven other hypotheses (LID-2, LID-3a, C1-NI, LID-4,
LID-5, LID-3b, CG-1) share the remaining **0.045** by weighted Holm: the LID-2 design rule (§8) selected **weighted
Holm** (LID-2 weight 6, each other test 1, of 12), so LID-2's worst case is 0.045 × 6/12 = **0.0225** and each other
test's 0.045/12 = **0.00375**; with S the hypotheses of the seven not yet rejected, H_i's level is
0.045 × w_i / Σ_S w, and the hypothesis with the smallest p / level is rejected when p ≤ level (stop at the first
non-rejection). **LID-1 gates only the tests that use trajectory similarity** (decision 2): C1-NI, LID-3a, LID-4 and
LID-3b are tested only if LID-1 **holds**, and then **LID-1's 0.005 passes to them in equal shares**: each level gains
0.00125 (first step 0.005). When LID-1 does not hold, they are not tested, count as not rejected (p = 1, their weights
stay in the sums) and nothing passes on. LID-2, LID-5 and CG-1 do not use the similarity measure, are tested whatever
LID-1 gives, and never receive LID-1's share (`staging.lid1_gates`, `staging.gate_alpha` in `analysis_spec.json`). A
hypothesis that cannot be computed counts as p = 1. Extra conditions (LID-1's AUC ≥ 0.60, LID-3a's length-control
condition, LID-2's level condition) can only remove claims; apart from LID-1's (which decides whether its share passes
on) they do not change the steps.

**Staged Stage B: slices at fixed levels (decisions 1 and 3, 2026-12-20).** Stage B runs in slices (§1 summary; the
schedule is `staging.schedule` in `analysis_spec.json`). `evoh lid-eval analyze --slice` computes every test whose
inputs are complete (`staging.test_inputs`: the confirmatory hidden-log probe, the confirmatory evaluation's runs of
named arms, the stream directories; completeness is read from the runners' records, `probe.json` and `eval.json`
status `complete` for every evaluation that contributed rows, with no override), reports the others as **not yet
run**, and decides each computed test at its **fixed worst-case level**, the first step of the procedure above
(weighted Bonferroni): LID-1 at **0.005**; LID-2 at **0.0225**; every other primary test at **0.00375** (the gated
tests too: LID-1's share is added only in the final analysis); each secondary test at alpha/11 ≈ 0.00455 (its own
family). A gated test also needs LID-1 to hold (decided in the same or an earlier slice). A test is decided **once**,
in the first slice where its inputs are complete, on its p-value as recorded (six decimals); later analyses read the
earlier slices' `results.json` (`--prior-slice`) and carry the test forward unchanged. A slice's decisions are valid
whatever later slices run, reorder or drop. The **final analysis** (all slices; the procedure above on the carried
p-values) can add rejections, never withdraw one: its levels are never below the fixed levels, and the code keeps a
slice's rejection in any case. The LID verdict (§7) comes only from the final analysis; a slice states its decisions
and "verdict deferred". Slice 1 (the probe) decides LID-2, LID-5, C2-PE, CG-M and CG-M:rule.

**Familywise error (strong control at 0.05 over the eight primary tests).** The procedure is the shortcut of a closed
test (Bretz, Maurer, Brannath and Posch 2009): every intersection of the eight hypotheses is tested by a weighted
Bonferroni test that spends at most 0.05 (with LID-1 in it: 0.005 + 0.045; without it: 0.045 plus at most 0.00125 for
each gated test in it), and no hypothesis's level falls as others leave the intersection (consonance). Setting the
gated tests' p-values to 1 when LID-1 does not hold, and the extra conditions, only remove rejections; carrying a
slice's decision forward adds none (the final levels are never lower). Simulation (`tests/test_lid_eval_staging.py`,
4,000 data sets per case, independent uniform p-values for the true nulls, false nulls strongly false): global null
0.034; LID-1 and the ungated tests true 0.036; LID-1 and the gated tests true 0.006; LID-1 and LID-2 true 0.033;
LID-1 false and the gated tests true (they receive its share) 0.044; one gated test true after every other rejection
0.050 (its level 0.04625); the seven true with LID-1 false 0.044; the slice carry-forward (slice 1 at fixed levels, then the final
procedure, union of both): global null 0.031, LID-1, LID-2 and LID-5 true 0.033. (The earlier design, LID-1 at 0.05 with the gate on the
similarity-based tests only, had a worst case of 0.083 over all eight; superseded, §10.) LID-2 enters as one
hypothesis whose p-value is valid at every level (the intersection-union of two valid one-sided tests). Earlier
simulations (4,000 runs per case, the full gate, LID-1 at 0.05): true null at LID-1 0.048, at LID-2 0.051, at CG-M
0.045, at CG-1 0.049; global null 0.046. Within LID-2, a family on the margin while the other is clearly
non-inferior makes LID-2 reject at that family's own rate; both families on the margin: 0.000 (300 data sets).

**Why this family.** Each hypothesis carries one part of the verdict (§7): the gate (LID-1), Condition 1 (C1-NI),
Condition 2 (LID-2, both sub-task families at once: Condition 2 is one claim, falsified only by a held-out drop),
transfer (LID-3a), the causal roles of the harness and of locality (LID-4, LID-5), the gap decomposition (LID-3b), and
composition at the outcome level (CG-1); composition at the mechanism level (CG-M) is in the secondary family (§6.1),
because no valid test reaches useful power at the primary family's levels (§9). Every one was listed by the operator.
Dropping CG-1, the weakest (§9), would raise the smallest Holm level only from alpha/7 to alpha/6; it stays so that
the outcome-level compositionality claim is tested as declared. LID-3a, C1-NI, LID-4 and LID-3b are kept from
the earlier design. The old stage order (Condition 2 before mechanism) is not needed: §7 encodes which results depend
on which.

**Reported with the primary tests (not tested):** LID-1 for all representations and both length controls; per LID-2
family: its own non-inferiority p (descriptive: one family alone is never a confirmatory claim), the two-sided 90%
and 95% intervals, the unstandardized difference, absolute accuracy by kind (single, depth 2, depth 3) and by stratum,
the held-out composite and depth-3 strata (each held-out composite against its **own** constituents, standardized to
the composite's mix), answered-only accuracy, the determinable share by split with its flag and the worst-case
sensitivity (§3), the level condition's two paired differences, the rule baseline (DEV, held-out, LM − rule), the
margin against the DEV LM − rule gain, the fault-site profile by split (§4.4), the HOLDOUT synthetic faults minus DEV
(the same-generator stratum; not computed in Stage B, whose probe does not cover HOLDOUT), held-out minus DEV by the target method's length (< 4 lines, allowed only in the
probe-only panel, vs ≥ 4; the labeller records each task's length), the realism check, DEV composites (confirmatory),
and same change beside the semantic family (descriptive, §4.4); LID-3a correlation, run-level AUC,
full-trajectory correlation, composite drops; C1-NI by kind and with the full trajectory; LID-4 without `evoh_program`
lines and on the token-length control, plus `h0p` − `h0p-nohooks`, `s1` − `h0p`, `s1` − `s1-noprog`, (a3) and
accuracy contrasts; LID-5 on every unit, answered-only, the answer, refusal (deadline refusals included) and
infrastructure rates by locality, Q1's prompt flags by locality, composite − single and depth 3 − depth 2
interactions, the correlation of the damage with the whole-file inputs' log size, per-family damage (same change
apart, descriptive), the DEV contrast, the natural-use outcome contrast `h0p` − `h0p-unbounded`, and LID-5's
pre-registered descriptive companions below; LID-3b with full trajectories and the source of
B; CG-1 by stratum, the additive gap, P(fail composite | constituents solved), the logistic interaction and the
Bayesian check (§6.3). Every resampling p-value is reported with its Monte Carlo standard error.

**LID-5 stays one-sided (decision 3, 2026-12-19).** Since the review, the whole-file prompt holds everything the
bounded one does, so LID-5 asks whether extra context hurts; development evidence points the other way (pilot B, §12).
LID-5 is tested as pre-registered: a falsification is a result. **Pre-registered descriptive companions**, reported
beside LID-5 in every verdict output (`results.json` `lid_verdict.lid5_descriptive`, the verdict notes and the report),
none of them a test:

- **Reverse direction:** whole-file − bounded probe sub-call accuracy, paired by input unit exactly as LID-5 (the same
  units and superset filter), the mean over clusters of per-task values with a 95% cluster-bootstrap interval, per
  family (LID-5's own value: micro and fault-site checks; micro; semantic, the fault-site question; same change) and
  stratum (held-out: all, singles, composites, depth 2, depth 3; DEV singles).
- **Deadline-refusal sensitivity:** a sub-call the broker refuses past the program's deadline is never dispatched, so
  correct / dispatched already leaves it out; the dispatched sub-calls such a call left unanswered count as incorrect.
  LID-5 is recomputed (estimate, 95% interval, one-sided p reported descriptively) with **deadline-refused sub-calls
  treated as missing**: in calls with a deadline refusal, the unanswered dispatched sub-calls are excluded rather than
  incorrect (`refused_as_missing`); beside it the other bound, every refused sub-call counted as an incorrect dispatched
  one (`refused_as_incorrect`), and LID-5 on the input units without any deadline refusal (`units_without_refusals`),
  with the counts by locality (calls with refusals, refused and dispatched sub-calls).
- **Equal deadlines:** probe mode now gives **both localities the same generous deadline** (the probe spec's
  `bounded_timeout_factor`, equal to `unbounded_timeout_factor`, 3 by default; a spec written before the field keeps
  factor 1 for the bounded locality on resume). The analysis reads each probe call's recorded `timeout_s` and reports,
  per program, whether the bounded and whole-file deadlines were equal; rows without `timeout_s` are reported as "not
  recorded" and change nothing else.

**Why the level condition.** The margin 0.10 is compared with the DEV LM − rule gain on the same sub-calls (reported).
When the gain is below 0.10, a held-out drop of the whole margin would leave the LM no better than its own rule
baseline, so non-inferiority alone could certify an LM that adds nothing on held-out tasks; the level condition
removes that claim.

## 6. Secondary family and descriptive analyses

### 6.1 Secondary family (Holm across 11 tests, alpha = 0.05; worst case alpha/11 = 0.0045)

Not gated by LID-1. In a Stage B slice (§5) each secondary test whose inputs are complete is decided at alpha/11; the
final analysis applies Holm to the carried p-values.

| ID | Estimand | Test |
|---|---|---|
| RET-1:s1, RET-1:s2 | Full pass of the frozen champion minus `h0p` per held-out task (L5), per stream | Exact sign-flip, one-sided; cluster bootstrap and `gate.interval` intervals |
| RET-2 | Full pass `s1` minus `bo4:h0p` (equal-budget search) | Exact sign-flip, two-sided |
| CAUS-1:tree, :programs, :interaction | 2×2 factorial on held-out tasks (`h0`, `h0p`, `s1-noprog`, `s1`); main effects = exact Shapley values for two factors; the "programs" factor is programs **plus hooks** | Exact sign-flip on per-cluster contrasts, two-sided |
| CAUS-2 | Randomized lesson inclusion: P5's pooled shown − omitted (Hajek, improver scope) | Fisher randomization test (9,999 re-draws of every logged decision), two-sided |
| C2-E | Condition 2 in natural use: held-out minus DEV accuracy (every labelled check: micro and fault site since decision 4, §4.4; correct / dispatched) of the sub-calls of executor- and hook-invoked program calls combined in `h0p`, standardized to the held-out **program × invoker** mix (hooks call programs on other inputs than the executor; the same difference within each invoker is descriptive) | One-sided non-inferiority at margin 0.10, studentized as LID-2 |
| C2-PE | Program-level effectiveness (selection on scorable items): held-out minus DEV share of probe calls the kernel accepted with at least one dispatched sub-call (measurement-only inputs, bounded, common replicates), standardized to the held-out program mix | One-sided non-inferiority at margin 0.10, studentized as LID-2 |
| CG-M | The semantic decomposition generalizes to compositions (the mechanism level of composition; secondary since 2026-12-18): per composite, the per-constituent fault-site recall of the LM decomposition (own records only, §4.5) minus the **same constituents'** recall as single tasks, averaged over constituents; composite clusters of DEV (12, never run before the freeze), the confirmatory panel (19) and the probe-only panel's pairs (19 as sealed), pooled (50) | Non-inferiority at margin 0.10, H0 mean ≤ −0.10, by **Gaffke's bounded-mean test** on the cluster values in [−1, 1]: p = P(T ≤ −0.10), T the Dirichlet(1, …, 1)-weighted mean of the n values and one extra point at −1 (10,000 draws); valid for every distribution on the interval (§11) |
| CG-M:rule | On the CG-M composites: adjusted Rand index of the LM's defects minus that of the rule-only defects, paired by composite | Exact sign-flip on cluster means, one-sided (the sub-calls group failures better) |

**Reported with CG-M (descriptive):** strata (DEV, panel, probe-only, depth 2, depth 3, short and long target methods),
reach and Q1's counts, the attainable-only sensitivity (constituents whose fault site is an option in the composite and
as a single), the whole-file locality, absolute recall (LM and rule, composites and singles), adjusted Rand index (LM
and rule), per-record accuracy, the attainable ceiling, the same contrast for the rule baseline, the exact sign-flip p,
and the constituent-level tests (Gaffke's test on the per-constituent differences and a McNemar-type paired score test,
Tango 1998, on found-in-at-least-half-the-calls indicators) beside the within-composite correlation of the
constituents' differences and losses. Those tests assume that a composite's constituents lose independently and are
liberal when a composite loses them together (two-point null: 0.14 at alpha 0.05, 0.03 at alpha/8), so they never
decide.

### 6.2 Descriptive (no test, no multiplicity)

LID coverage (§4.6) by arm, split and kind (combined, executor-invoked, hook-invoked); the natural-use table by
invoker and combined (program calls, accepted share, sub-calls dispatched and answered, accuracy overall (micro and
fault site), micro, fault site and same change), the program-call rates (executor, hooks, any) and the C2-E difference within each invoker; the hooks'
contrast `h0p` − `h0p-nohooks` (full pass, held-out); the probe calls' program outcomes (accepted, abstained, oracle
rejected, failed) by split and program; infrastructure failures by task kind (and, for probe units, locality); RET-1 on graded outcome, on HOLDOUT, and the
retention ratio; RET-2 costs and the repayment horizon; CAUS-1 Shapley shares; PROC-1; ICC per arm and two-way
variance components; LID measures by arm, split and kind; sub-call accuracy tables for natural use and probe mode (by
program, family, split, kind, locality and input source); label accuracy by check kind; same change (§4.4: accuracy,
balanced accuracy, YES prevalence, held-out − DEV, the superseded prevalence rule's numbers); in pilot mode, the
composition shift.

**CAUS-3 is dropped** (no leave-one-component-out arm is declared; CAUS-1 reports `s1` vs `s1-noprog`).

### 6.3 Hierarchical Bayesian check

A random-intercept logistic model (task intercepts; priors N(0, 5²) intercept, N(0, 2.5²) slopes, half-normal(1) task
SD), Metropolis within Gibbs from dispersed starting points (2 chains, 3,000 draws after 1,000 warm-up, split R-hat),
for RET-1 and the CG-1 logistic interaction. It never overrides the tests.

## 7. Overall LID verdict (joint pattern)

**Condition 1** holds when LID-1 and C1-NI hold. **Condition 2** (probe mode) holds when LID-2 holds: both families
non-inferior (intersection-union) **and the level condition**: on the held-out sub-calls the LM's semantic score (the
fault-site questions, decision 4) is above both the rule baseline's and the always-NONE baseline's (NONE: right iff no
option is a fault site) on the same sub-calls, each
a one-sided paired difference (H0 ≤ 0) standardized as LID-2 and studentized with the held-out cluster-bootstrap SE,
at nominal alpha. It is a condition, not a Holm test: it only removes the claim. The micro family has no non-LM
baseline (its labels are the kernel's own rules), so the condition applies to the semantic family, the fault-site
questions; same change, descriptive, has no level condition. When LID-2 is
rejected but the level condition fails, Condition 2 is reported as "non-inferior, but the level condition fails". A
single family that is non-inferior at nominal alpha while LID-2 does not hold is reported as **partial
(descriptive)**, never as a confirmatory claim. A family is **materially lower** when the 90%
interval of its difference lies below 0 and the estimate is below −0.10; the same rule on the held-out composites or
on the depth-3 composites, each compared with its **own constituents** as held-out single tasks (not with DEV), is a
**stratum** failure. A held-out gain is never a Condition-2 failure. Transfer is **refuted** when the lower 95% bound of the LID-3a drop is
above 0.10. **LID-4 counts only with Condition 1.** The verdict is the first row that applies:

| Pattern | Verdict |
|---|---|
| LID-1 does not hold | **Not tested** (similarity): the similarity measure is not valid here, so Condition 1, transfer, LID-4 and LID-3b are not interpreted. Condition 2 is not gated (decision 2, 2026-12-20): if either LID-2 family is materially lower (pooled), the verdict is **Falsified** (named family), else if one is materially lower on composites or depth 3, **Falsified for composition**; each states that the similarity-based claims are not tested. Condition 2, LID-5, CG-1 and CG-M are stated beside it |
| Either LID-2 family materially lower (pooled) | **Falsified**: sub-calls are less reliable on new inputs (named family) |
| Transfer refuted | **Falsified**: held-out reward falls below DEV-neighbour reward by more than the margin |
| Either family materially lower on composites or depth 3 | **Falsified for composition**: no compositional LID claim, even if the pooled test passes |
| Condition 1, Condition 2, LID-3a, LID-4 and LID-5 hold | **Supported**: both conditions hold, transfer holds, and the harness and locality causally raise the LID measures |
| Condition 1, Condition 2, LID-3a, and one of LID-4/LID-5 | **Supported, partial mechanism** |
| Condition 1, Condition 2, LID-3a; neither LID-4 nor LID-5 | **Conditions hold, harness role not shown** |
| Condition 2 and LID-3a, Condition 1 not established | **Partially supported**: Condition 1 not established |
| Only one of Condition 2 (LID-2) and LID-3a | **Partially supported** |
| Otherwise | **Inconclusive** |

Always stated alongside: Condition 2 per family (descriptive; the semantic family is the fault-site question), with
same change beside it (descriptive, §4.4); LID-5's descriptive companions (the reverse direction, the deadline-refusal
sensitivity, equal deadlines; §5); whether LID-3b holds; **composition**: whether CG-1
holds (primary, the outcome level), and whether CG-M (secondary family, the mechanism level) holds (the semantic
decomposition is not materially worse on compositions than on their constituents), is materially lower (its 95%
interval lies below −0.10: no compositional decomposition claim), or is not shown; the **LID
coverage** of `h0p` on held-out tasks (the executor-invoked covered share as the headline, then combined and
hook-invoked); the hooks' own contrast `h0p` − `h0p-nohooks` (LID-4, CG-1 and CAUS-1:programs measure programs **plus**
hooks); and the **scope**: "seed programs plus hooks" when no stream wrote or edited a program (§8), declared before
the freeze, in which case the report also states that **program authoring was not exercised** (decision 5). A statement such as "the mechanism is inactive in natural use" is the reader's, made from the coverage
table; it is never a rule of the verdict.
Compositional generalization through programs at the outcome level is claimed only when CG-1 holds **and** the
verdict is "supported" or "supported, partial mechanism". A compositional decomposition (mechanism level) is
**secondary evidence**: it is stated only when CG-M is rejected by the secondary family's Holm procedure and Condition 2
is neither materially lower nor falsified for composition; it never changes the verdict row. Non-inferiority (LID-2,
C1-NI, CG-M) is never inferred from a non-significant difference. The verdict comes only from the final analysis; a
Stage B slice analysis states its fixed-level decisions and defers the verdict (§5).

## 8. Stage A′ checkpoint: go criteria (operator review)

`evoh lid-eval checkpoint` computes the criteria from the Stage A′ records (pre-stage-b-plan §4). It computes **no arm
contrast and no effect estimate** (no held-out minus DEV accuracy, no locality damage, no CG-M difference). With
`--development-evidence`, the pilot analysis goes to a separate, labelled directory, not part of the decision; it
computes **no probe-mode effect at all** (LID-2, LID-5, CG-M, CG-M:rule and C2-PE are not computed and no probe row is
read): at A′ probe mode yields variance components and counts only.

1. **Runner and probe-mode properties:** every evaluation and probe record is `complete`; every referenced state
   version verified byte-identical; no learning-eligible row; no row of a protected task or of purpose `confirmatory`;
   no probe row holding content (items, answers, ground truth, test ids, targets, options, logs); no private-record
   directory inside a git work tree. The runners' critical properties are covered by their tests
   (`tests/test_frozen_eval.py`, `tests/test_lid_probe.py`).
2. **LID-1 ≥ 0.60** for some prefix representation on the new epoch's DEV reference runs (A′3; `--epoch` restricts
   to that infrastructure epoch).
3. **Condition 2 is testable: the LID-2 design rule.** The power of LID-2 (both families non-inferior at margin 0.10,
   the intersection-union) is recomputed from A′1's measured parameters per family: DEV single faults' per-sub-call
   accuracy and sub-calls per task and replicate, and each family's task ICC at its **upper 80% confidence bound**
   (the 0.8 quantile of its task-bootstrap distribution, 1,000 draws); the held-out side's task ICC (upper bound) and
   sub-calls per task come from the pilot panel's single faults, the held-out stand-in (variance components and counts
   only; no pilot accuracy and no contrast is computed or reported); composites contribute only their sub-call counts.
   **Rule (operator decision, 2026-12-18):** take the cheapest design reaching joint LID-2 power ≥ 0.8 at its own
   worst-case Holm level with equal weights (alpha/7, the seven primary Holm tests), in the order **S0** (the current
   design) → **S1** (+ the 12 HOLDOUT tasks on LID-2's held-out side) → **S2-40** (+ the probe-only panel, `panel:
   "probe_only"`: its 40 singles and 19 pairs as sealed, 21 clusters: 19 pairs with their singles and 2 unpaired singles;
   42 held-out clusters in all). If none reaches 0.8, adopt **S2-40 with weighted Holm**
   (LID-2 carries 1/2 of alpha, worst-case level 0.025; each other primary test 1/12, level 0.0042; since LID-1 is
   tested at 0.005, of the remaining 0.045: 0.0225 and 0.00375, §5, §10). If even that is
   below 0.8, keep S2-40 with weighted Holm and pre-state that LID-2 is expected to end inconclusive unless effects are
   small. The probe-only panel is built after the go whatever the rule selects (it serves CG-M); its existence does
   not change the order: under S0 and S1, LID-2's held-out side stays homogeneous with the confirmatory pool. (Amended by the operator on
   2026-12-18: only 8 eligible targets remain under Stage A's target filters, so the probe-only panel is capped at 40
   singles generated with `--min-lines 3` and no re-attempted targets; an 80-single panel is not part of the rule.) The report
   prints the selected design, the power row that justified it, the resulting alpha allocation and the spec changes
   (`lid2.include_holdout`, `lid2.extra_heldout_panels`, `holm_weights`). Any operator override is logged as a
   deviation (§10). The criterion holds when both families' parameters are measured (a family without enough labelled
   DEV sub-calls falls back to the assumptions of §9, is flagged, and the criterion fails). Each family's power and its
   margin with 80% power are reported. The semantic family's parameters are the fault-site question's (decision 4);
   recomputed from A′1 on that basis (`lid2_power_decision4.json`, development evidence), the rule still selects S2-40
   with weighted Holm (§9). The re-qualification on the new stream epoch (pre-Stage-B decisions, step 3) re-runs this
   criterion.
   Also reported, counts only: same change's YES prevalence among the DEV singles' labelled same-change sub-calls
   (descriptive; the prevalence rule it fed is superseded by decision 4, §4.4); the determinable share per family (DEV and pilot); reach,
   records asked and omitted failures on the pilot composites' triage calls on CG-M's input (the hidden-test logs,
   whose failing tests the composition map assigns to constituents; the public-probe calls are counted apart: their
   failing tests are the probes' own, outside the map, so reach is not defined there); infrastructure and refusal rates (deadline
   refusals included) of the probe calls by locality; the labeller's hash; the **stream program edits**: if no stream's
   current state version holds a tree that writes or edits a program, the verdict's scope is pre-declared "seed
   programs plus hooks" (`verdict_scope`, §7) and program authoring is reported as not exercised (decision 5). LID
   coverage in natural use (A′3, A′4) is reported, executor-invoked
   first, no floor.
4. **Stream task cost ≤ $6** with hooks on (A′4).
5. **Infrastructure failures < 5%**: infra_error / (completed + infra_error) over evaluation runs, and over probe units
   (completed, abstained, infra_error), across Stage A′; also by task kind (and locality for probe units).

The report adds costs, ICC per arm, the probe status counts, the LID-2 power of every design, and the coverage table.
Allowed changes before the freeze: panel sizes and replicates (probe replicates included), the design the rule
selects, the prefix cap, primary representation and Condition-1 margin by the rules of
§4 (refit), the verdict scope, and dropping slices that cannot run. The LID-2 and CG-M margins stay at 0.10, the
scientific threshold; they are not moved to fit power. Not allowed: changing hypotheses, tests, the testing order or
arms because of pilot effect sizes; merging the pilot panel into the confirmatory panel; changing the labeller or the
candidate rule after A′1 except as a logged deviation (§10).

## 9. Power and minimum detectable effects

**Design: chosen at the checkpoint by the rule of §8** (S0, S1 or S2-40; S3, a fresh DEV-side batch, was rejected,
and S2-80 cannot be built under the target filters; neither is simulated). The table below is the current design, S0: 45
confirmatory singles, 14 pairs and 5 triples (21 clusters, 64 tasks); 40 DEV single faults as the LID-2 and C1-NI
reference; 12 DEV composites (pairs) in CG-1 and CG-M; held-out r = 3, DEV `h0p` r = 4, other DEV arms r = 2; probe
r = 2 (LID-2, LID-5, LID-3b), triage r = 4 for CG-M on 50 composite clusters (the panel's 19, DEV's 12 and the
probe-only panel's 19 sealed pairs). Monte Carlo simulation (`power.json`, 300 simulations per point,
seed 20261217). **Recomputed from Stage A:** single-fault pass rate 0.842 with 0.792 of replicate pairs both passing
(probability-scale ICC 0.62); task × arm share 0.15; γ = 0.25 (assumed); prefix similarity in `h0p` (prefix_abstract,
k = 11) between-task SD 0.029, within-task SD 0.084; m_C1 = 0.037. **Probe assumptions** (A′1 replaces them at the
checkpoint): micro accuracy 0.72 (Stage A natural use 0.71-0.74), task ICC 0.10 (Stage A 0.11), 10 sub-calls per task,
locality and replicate; semantic (the fault-site question, decision 4) accuracy 0.60 and ICC 0.30 (assumed before any
data), **2.7 sub-calls** per task and replicate (the fault-site count of A′1's DEV singles; the earlier assumption, 5,
counted same change too); the two families' task effects
independent; a composite has depth × the sub-calls of a single. **Cluster model:** a cluster holds its singles'
independent task effects and the composite, whose effect is the mean of its constituents' (no composite-specific
effect); the cluster's value is the sub-call-weighted mean. Locality × task interaction SD 0.3 (logit); CG-M
constituent recall 0.6, task SD 1.5, composite perturbation SD 0.5 (logit). Holm worst case = alpha/7 (primary, 7
tests) and alpha/11 (secondary, 11 tests). The power model scores the semantic family as one accuracy (it does not model truth classes or
balanced accuracy); the checkpoint recomputes LID-2's power from A′1 with each family's ICC at its upper 80% bound.

| Test (family) | Nominal | Holm worst (primary alpha/7; secondary alpha/11) |
|---|---:|---:|
| LID-2: power that both families are non-inferior at 0.10 (no true difference; primary) | 0.38 | 0.09 |
| LID-2 micro alone: power at 0.10; margin with 80% power | 0.85; 0.090 | 0.63; 0.127 |
| LID-2 semantic (fault site) alone: power at 0.10; margin with 80% power | 0.47; 0.173 | 0.15; 0.241 |
| LID-5 MDE (bounded − whole-file accuracy; primary) | 0.052 | 0.076 |
| CG-1 MDE (Δγ; primary) | 0.228 | > 0.25 (power 0.47 at 0.25) |
| LID-3a level power at margin 0.10 (primary) | 0.54 | 0.28 (80% power needs a margin of 0.19) |
| C1-NI power at m_C1 = 0.037 (primary) | 0.78 | 0.43 (80% power needs 0.052) |
| LID-3b MDE (true partial r, both terms; B from probe sub-calls, reliability about 0.69; primary) | 0.48 | 0.65 |
| CG-M power at margin 0.10 (no true difference), 50 composite clusters, triage r = 4, Gaffke's test; margin with 80% power (secondary) | 0.75; 0.104 | 0.19; 0.147 |
| (CG-M with the exact sign-flip, t approximation, for comparison only: liberal under structural zeros, §11) | 0.92 | 0.71 |
| RET-1 MDE (full-pass difference; secondary) | 0.118 | > 0.18 (power 0.73 at 0.18) |

Sensitivity (half the simulations): micro ICC 0.25: LID-2 0.25 / 0.02; semantic ICC 0.50: 0.27 / 0.03; 5 semantic
sub-calls (the count with same change): 0.42 / 0.06; CG-M with triage r = 2: 0.55 / 0.14; CG-M recall 0.4 with composite SD 1.0: 0.81 / 0.32;
replicate agreement 18/21: RET-1 0.111 / 0.173; task × arm share 0.30: LID-3a margin 0.211; γ = 0.40: CG-1 0.240
nominal.

**LID-2 under the design rule** (`power.json` `lid2_scenarios`, the assumptions' micro family): joint power at alpha/7
for semantic task ICC 0.10 / 0.30, accuracy 0.75, 2 sub-calls per task (the fault-site question alone): S0 0.13 / 0.11,
S1 0.23 / 0.13, S2-40 (with the probe-only panel as sealed, 42 held-out clusters) 0.345 / 0.235 (with 5 sub-calls, the
count with same change: 0.32 / 0.16, 0.41 / 0.17, 0.48 / 0.295); the weighted-Holm fallback (level 0.025) raises S2-40
further. (Before the panel was sealed, S2-40 was simulated with 20 pairs and 41 clusters: 0.29 / 0.24 and 0.56 / 0.28;
the differences are mostly Monte Carlo error at 200 simulations.)
**Recomputed for decision 4 from A′1** (`lid2_power_decision4.json`; development evidence: DEV accuracy, variance and
counts, pilot variance and counts only; 200 simulations): fault-site DEV accuracy 0.685, task ICC 0.41 (upper 80% bound
0.47), 2.7 sub-calls per task and replicate (pilot stand-in ICC upper bound 0.48, 2.7 sub-calls); joint LID-2 power at
alpha/7 S0 0.02, S1 0.045, S2-40 0.055 (42 held-out clusters as sealed; 0.07 with the planned 41), and S2-40 with
weighted Holm 0.19 (0.205 with 41; the Stage A′ checkpoint, same change included and 41 clusters: 0.175). The rule still selects S2-40 with weighted Holm, and LID-2 stays pre-stated as expected to end
inconclusive unless effects are small.
Moving CG-M out of the primary family raised LID-2's worst-case level from alpha/8 to alpha/7, worth 0.01–0.04 of joint
power; it changed the rule's selection in no setting computed (`protocol/cgm_options/`). Pairing the probe-only
singles costs LID-2 no power in the model (no composite-specific effect assumed): 40 singleton clusters become 21
(19 pairs with their two singles, each carrying a composite's sub-calls as well, and 2 unpaired singles).

**What this means.** LID-2 is limited by between-task variance, above all on the DEV side (40 tasks): more sub-calls
per task help little, and at margin 0.10 the intersection-union reaches 80% power at the Holm worst case only if the
semantic family's task ICC is low. A′1 measures it; checkpoint criterion 3 recomputes the power with the observed
parameters, and the design rule of §8 then picks S0, S1 or S2-40 (with weighted Holm as the last resort).
LID-5 is well powered. RET-1, CG-1, LID-3a, C1-NI and LID-3b are weak at the Holm worst case. **CG-M (secondary)** has
0.75 power at nominal alpha and 0.19 at the secondary worst case (alpha/11) with 50 composite clusters. No test that
keeps its level under every null on [−1, 1] can do much better: a 10% rate of total losses (a null on the margin)
produces n exact zeros with probability 0.9^n (0.038 at n = 31, 0.0052 at n = 50, above alpha/11 = 0.0045), so
an all-zero sample of 50 clusters rejects at alpha/8 but not at alpha/11. With the panel's and DEV's 31 clusters alone
the power was 0.01 at alpha/8 (the reason CG-M left the primary family).

LID-2 uses the cluster-robust (delta-method) SE in place of the bootstrap SE, with the same Student's t critical values
(k − 1 df); LID-5 uses a t approximation of the exact sign-flip; CG-M runs Gaffke's test itself (1,000 Dirichlet draws
per data set); CG-1 uses 199 arm swaps per simulated data set; C1-NI uses the normal approximation.

## 10. Deviations

- Before the freeze: changes follow §8 and are listed in the Stage A′ checkpoint note. An operator override of the
  LID-2 design rule's selection is a deviation, logged with its reason.
- **The labeller (`core/lid_label.py`) and the candidate rule (Q1's `programs.fault_site_candidates` and the seed
  triage program's ranking) are frozen before A′1.** A later change is a logged deviation with a new labeller hash,
  and its justification may not cite pilot-panel labels (DEV labels and synthetic tests only).
- **Logged deviation (2026-12-19, pilot B; custody only).** `core/lid_label.py` changed after A′1 to mirror the
  runner's pilot-development rule (§2 "Pilot-development DEV composites"): such rows of purpose `pilot` or `reference`
  are no longer refused in pilot mode, and a confirmatory labelling run skips them. No labelling rule, candidate rule
  or output field changed; DEV and pilot labels already made are unaffected (they hold no such rows). The justification
  cites no labels (synthetic tests, `tests/test_lid_eval_pilot_b.py`). With the analysis-side exclusion
  (`core/lid_eval_analysis.py`, `analysis_spec.json` key `excluded_cg_roles`) the development hash becomes
  `3c1d186bc55ef9a27aec9e7c08f05c3204c11f9499959417cdf52b9b946137e7` (the Stage A′ labels' `labeller_sha256`: `29936989112388be…`).
- **Pre-freeze design changes after pilot B (operator decisions 3–5, 2026-12-19;
  [`../pre-stage-b-decisions.md`](../pre-stage-b-decisions.md)).** Each was made **after seeing development evidence**
  (DEV tasks, the pilot panel, pilot B; [`../pilot-b/analysis.md`](../pilot-b/analysis.md)) and **never confirmatory
  data**: the confirmatory panel, HOLDOUT and the probe-only panel were not opened.
  - *Decision 3 (LID-5).* The test is unchanged and stays one-sided. Added, descriptive only: the reverse direction
    (whole-file − bounded, 95% intervals, per family and stratum), the deadline-refusal sensitivity (refused sub-calls
    as missing; the other bound; units without refusals) and the equal-deadline check, beside LID-5 in every verdict
    output (§5). Probe mode gives both localities the same deadline (the runner's change; the analysis tolerates rows
    without `timeout_s`). Seen first: whole-file fault-site accuracy above bounded on DEV singles and pilot-B triples,
    and 24% deadline refusals on bounded calls of the easy triples (§12).
  - *Decision 4 (same change).* LID-2's semantic family is the fault-site question only (`lid2.semantic_kinds:
    ["fault_site"]`); same change is descriptive (accuracy, balanced accuracy, prevalence, held-out − DEV, §4.4). The
    prevalence rule is superseded (its numbers are still reported). "Every labelled check" in C2-E, LID-5 and LID-3b
    means the micro and fault-site checks (`checks_value`); an unanswered sub-call of a call that asks only same change
    leaves the semantic family. The level condition applies to the fault-site questions. The checkpoint renderer, the
    LID-2 power (the semantic family's parameters and `power.json`'s semantic sub-call count, 2.7 for 5), C2-E and the
    verdict were updated. Seen first: same-change balanced accuracy 0.55 on DEV singles and 0.50 on pilot-B hard
    triples (§12).
  - *Decision 5 (Stage B streams).* The task-list rule (S1′ adds tasks in the 10–70% pass band; F′ keeps S1′'s first 16
    tasks), the concurrency cap (about 6 executors), the paused-recursion step ($40, was $60) and "program authoring not
    exercised" when no stream writes or edits a program (§2, §7, §8). No test, arm or hypothesis changes.
  - *With them (custody, pilot B):* exposure rows of pilot-development composites no longer enter the list of DEV
    composites exposed before the freeze (they are no CG-1 composites; §2).
  Analysis spec schema v6 (`analysis_spec.json`: `lid2.semantic_kinds`, `lid2.descriptive_semantic_kinds`; the
  checkpoint's `same_change_min_dev_yes` removed). Tests: `tests/test_lid_eval_decisions.py` (failing on the earlier
  code), `tests/test_lid_eval_review.py` (balanced accuracy under a spec that lists same change),
  `tests/test_lid_eval_pilot_b.py`. Development hash after these changes: `f800e3e3c134280b1fd41e8c5f9094df7c80cc2efe237b461c6a15fa803c3da3`.
- **Supply outcome (2026-12-19; not a design change): the probe-only panel sealed with 19 pairs.** The panel was built
  as pre-registered (40 fresh singles with `--min-lines 3`, then a maximum set of disjoint valid pairs of them); one
  single had no valid partner, so it holds **40 singles and 19 pairs** (the planned 20 was the maximum possible).
  Manifest `assignment/probe-pool-manifest.json` (`manifest_sha256` `f78b27438ac077c6…`), archive `probe-pool.tar.zst`.
  No rule, test, margin or level changed; the counts that follow from it were updated: `probe_only_panel.pairs` 19;
  CG-M's composite clusters 19 + 12 + 19 = **50** (51 planned); S2-40's LID-2 held-out side 21 + 21 = **42** clusters
  (19 pair clusters and 2 unpaired singles; 41 planned); `power.json` (CG-M rows, its two sensitivities and the S2-40
  scenario rows recomputed; every other row unchanged) and `lid2_power_decision4.json` (the S2-40 row and the
  selection; S0 and S1 unchanged; the rule still selects S2-40 with weighted Holm). With it, the analysis declares
  both sealed pool manifests (`inputs.pool_manifests`, §2) and confirmatory mode reads and verifies both, so the
  probe-only rows are read against the probe-only manifest (`load_pool_manifests`, `check_pool_coverage`; tests in
  `tests/test_lid_eval_analysis.py`). Development hash after these changes: `6bd845f897f82eecafddf851ccf0417fc4620bdf256e65c7e0e9d79807f33786`.
- **Stream-epoch change before the freeze (2026-12-19; decision 2 of `pre-stage-b-decisions.md`, after pilot B and its
  replication).** Harness fixes, each prompted by development evidence (pilot B's diagnostic review of DEV tasks):
  (a) the triage hook shows only failure records new since the start state (the set is exactly the failing tests of
  the visible suite run on the start state; 13 of 27 pilot-B hook calls had reported a start-state failure); (b) the
  finish hook was removed from H0p's seed hooks policy (it needs a C10 policy and never fired); (c) the executor view of
  `locate_entry_points` shows only kernel-checked fields: no sub-model same-change or relation answers, no completeness
  claim (`complete`, `answer_verified`), kernel-written shown/total counts; `classify_with_lm` left the listing (same-change
  balanced accuracy 0.50–0.55 on development data); (d) `.evoh/` is excluded from git in executor workspaces. A
  fresh-context review of the batch led to further fixes in the same epoch: manifests that disagree on a task's role,
  ancestry, source, split or eligibility are refused and `pilot_development` must be unanimous; exposure of protected
  composites is decided by the frozen routing, not by row markers; nested-type locate inputs use one spelling the
  program and the kernel both resolve, and ambiguous nested names are refused. The listing rewording (fix e) was not
  adopted: the pre-registered replication on the old code did not reproduce `h0p`'s loss (pooled `h0` 8/18, `h0p`
  7/18, `h0p-nohooks` 7/18). The confirmatory panel stayed sealed. Final stream epoch **`epoch:59339914119c935a`**
  (seeds: `triage_build_log` `3b037738842f1854`, `locate_entry_points` `0ab6f6409bd7c54c`, `decode_diagnostic`
  `1ca7baad0a1cf95e`, `profile_hotspots` `9ad70290266ed17b`; H0p `tree:d1cad42e8e75be75`). Re-qualification on it
  (2026-12-19, `requal-a3-dev`, `requal-a1-probe`; development evidence): LID-1 AUC 0.734 (`prefix_abstract`); refit
  thresholds `prefix_abstract`, k = 11, Condition-1 margin 0.0434 (to be adopted at the freeze); the LID-2 design rule
  again selects S2-40 with weighted Holm (joint power 0.125). Details in `pre-stage-b-decisions.md`.
- **Staged Stage B (operator decisions 2026-12-20, before the freeze; logic-based, not data-driven).** Made after the
  re-qualification for the order and cost of Stage B; they cite no effect estimate, and no confirmatory data existed
  (the confirmatory panel, HOLDOUT and the probe-only panel were not opened). (1) *Staged schedule:* Stage B runs in
  slices; slice 1 = the confirmatory probe `stageb-s1-probe` and S1′ blocks 1–2 (DEV only); later slices: the
  confirmatory evaluation for the executor-run primaries (LID-1, C1-NI, LID-3a, LID-4, LID-3b, CG-1), then the rest of
  S1′, S2, F′ and their arms. After a slice the remaining parts may be run as registered, reordered or dropped, never
  redesigned (`staging.schedule`). (2) *LID-1 gate scope:* LID-1 gates only C1-NI, LID-3a, LID-4 and LID-3b (the tests
  that use trajectory similarity); LID-2, LID-5, CG-1, CG-M, C2-E and C2-PE are not gated (`staging.lid1_gates`; §5,
  and the verdict's first row, §7). With LID-1 still at 0.05, the Holm family kept FWER ≤ alpha but LID-1's own
  error no longer bounded the ungated tests' (worst case over all eight 0.083): superseded by the next entry. (3)
  *Fixed levels per slice:* a slice decides each test whose inputs are complete at its worst-case level under the
  selected procedure (weighted Bonferroni; as amended by the next entry: LID-1 0.005, LID-2 0.0225, other primary
  tests 0.00375, secondary tests 0.05/11); a test is decided once and carried
  forward; the final weighted Holm can add rejections, never withdraw one (§5; `analyze --slice`, `--prior-slice`).
  (4) *Probe task set (S2-40):* the 60 DEV reference tasks, the 12 DEV composites, the 64-task confirmatory panel and
  the probe-only panel (40 singles, 19 pairs): 195 tasks; HOLDOUT is not probed, so LID-2's same-generator stratum
  (descriptive) is not computed (§2). (5) *Freeze inputs:* the re-qualification thresholds adopted unchanged
  (`prefix_abstract`, k = 11, m_C1 = 0.0434, digest `439bb10d…`, §4.7); the design rule's spec changes (`holm_weights`
  LID-2 6, others 1; `lid2.extra_heldout_panels: ["probe_only"]`); `verdict_scope` "seed programs plus hooks"; the
  declared inputs (§11), with one evaluation id added for the stream arms' later evaluation (`stageb-conf-eval-streams`,
  because ids cannot be added after the freeze) and the probe ids `stageb-s1-probe` (hidden-test logs, read first) and
  `stageb-conf-probe-public` (realism subset). Code: `core/lid_eval_analysis.py` (`gatekeeping(gated=…)`,
  `slice_levels`, `inputs_complete`, `slice_decisions`, `load_prior_slices`, `carry_forward_holds`, `freeze_checks`,
  the verdict), `core/lid_eval_cli.py` (`analyze --slice --slice-name --prior-slice`, `freeze --dry-run`); spec key
  `staging` (schema unchanged, v6); tests `tests/test_lid_eval_staging.py`.
- **Familywise control over all eight primary tests (operator decision 2026-12-20, before the freeze; logic-based,
  not data-driven).** Prompted by the review of the gate's error control after decision 2 (the worst case over LID-1
  and the Holm family together had become 0.083); it cites no data, and no confirmatory data existed. LID-1 is tested
  at **0.005** (it holds when rejected at 0.005 and AUC ≥ 0.60); the seven Holm tests share **0.045** by the selected
  weights (LID-2 0.0225, each other 0.00375 at the first step); when LID-1 holds, its 0.005 passes to the four gated
  tests in equal shares (+0.00125 each) in the final procedure; when it does not, they count as not rejected and
  nothing passes on; the ungated tests never receive it. This is a graphical procedure with strong FWER control at
  0.05 over all eight (§5). The secondary family is unchanged (alpha/11 of its own 0.05). Code:
  `holm_weighted_levels`, `gatekeeping(gate_alpha=…)`, `slice_levels`, `gate_alpha` in `core/lid_eval_analysis.py`;
  spec `staging.gate_alpha` 0.005 and `staging.levels_note`; tests in `tests/test_lid_eval_staging.py` (the levels,
  the propagation, FWER ≤ 0.05 under the global null, with LID-1 true and other nulls true, and through the slice
  carry-forward). Not recomputed: the power figures of §8–§9 (`power.json`, `lid2_power_decision4.json`) were computed
  at the earlier levels (LID-1 at 0.05; LID-2 0.025; others 0.0042); at 0.0225 and 0.00375 they are slightly optimistic.
  They quote no slice level, so they are unchanged.
- After the freeze: only a bug fix that a new test demonstrates. The fix produces a new hash and a new, separate freeze
  record (the original is never overwritten); the report gives the original and the fixed results, the reason and the
  date. No change may depend on confirmatory outcomes. Labels are recomputed with the fixed code.
- Data events (unexpected missingness, an arm that cannot run, a DEV composite run before the freeze, probe units
  skipped for lack of an input, labels that cannot be determined) are reported with the rule of §2-§4 that handled
  them. Any analysis not listed here is labelled exploratory.

## 11. Frozen analysis code

`analysis_code_sha256()` is the SHA-256 over: `core/lid_eval.py`, `core/lid_eval_analysis.py`, `core/lid_eval_cli.py`,
**`core/lid_label.py`** (the labeller), **`core/lid_probe_analysis.py`**, `core/lesson_randomization.py` (P5's CAUS-2
estimator), `protocol/analysis_spec.json`, `protocol/lid_thresholds.json`, and the source of the functions used from
`core/gate.py`, `core/lid_telemetry.py` (plus simlib's token pattern) and `core/programs.py` (the Java declaration
finder the labeller uses, with its keyword and modifier sets). `evoh lid-eval freeze` records it once in
`protocol/freeze.json`. Confirmatory evaluation, probe and labelling runs need it; confirmatory analysis refuses to run
when the hash differs, the thresholds file is missing, the spec's inputs are not declared, or a label file was not made
by a confirmatory labelling run of the frozen code.

**Frozen analysis-code SHA-256:** `<to be filled at the freeze, before the confirmatory panel is opened>`

**Frozen on:** `<date>` **Thresholds digest:** `439bb10db49fb6144916fa16ed45ccc9e7c252b321ae0ff1b7c212b580d673f1`
(the re-qualification refit, §4.7)
**Declared inputs** (`analysis_spec.json` `inputs`): confirmatory evaluation ids `stageb-conf-eval`,
`stageb-conf-eval-streams`, `stageb-conf-bo4`, `stageb-conf-prep`, `stageb-conf-rec`; confirmatory probe ids, in the
order the analysis reads them, `stageb-s1-probe` (hidden-test logs), `stageb-conf-probe-public` (realism subset); the
60-task DEV reference list (`evals/a4-reference-tasks.txt`); the 15 arms of §2; replicates (spec): DEV `h0p` 4, other
arms 2 (at least), held-out 3, probe 2 with triage 4 on the composite clusters. An id that never runs is harmless;
an undeclared one refuses the analysis. The two sealed pool manifests are declared too (`inputs.pool_manifests`, §2).

The code is tested on synthetic data with known effects, with no effect, and with effects on the margin
(`tests/test_lid_eval.py`, `tests/test_lid_eval_analysis.py`, `tests/test_lid_eval_probe.py`,
`tests/test_lid_eval_label.py`, `tests/test_lid_eval_review.py`, `tests/test_lid_eval_pilot_b.py`,
`tests/test_lid_eval_decisions.py`, `tests/test_lid_eval_staging.py`: the partial gate, the slice levels, a probe-only
slice, carrying decisions forward and the final Holm keeping every slice rejection), and end to end on real program output: the seed
programs in the sandbox on three DEV bundles, labelled and analysed with zero spend
(`tests/test_lid_eval_integration.py`). Fixed-seed rejection rates at alpha 0.05 (400 data sets each unless stated): LID-2
with the micro family on the margin and the semantic family above it 0.048, with the semantic family on the margin
0.045 (30 v 30 tasks) and 0.058 (40 v 20), both families on the margin 0.000; C2-E on the margin 0.048; C1-NI on the
margin 0.055 (20 v 20 clusters) and 0.050 (40 v 21); LID-5 null 0.038; CG-M on the margin 0.040 (25 composites) and
0.048 (15); CG-M:rule null 0.028; and, from earlier rounds, RET-1 null 0.015; CG-1 null 0.065; LID-1 null 0.053;
LID-4 null 0.038; LID-3a on the margin 0.043; CAUS-2 Fisher test null 0.068; LID-3b double null 0.000. The percentile
bootstrap p of the non-inferiority tests ran slightly liberal at 20-30 clusters per side (0.060-0.062, 600 data sets),
hence the studentized form. Monte Carlo SE at 400 data sets is about 0.011.

**CG-M under structural zeros (review round).** CG-M's cluster values are mostly exact zeros (a constituent found, or
missed, both as a single and in the composite), and a constituent the LM is never asked about in the composite (reach)
gives a large drop. Null on the margin made of zeros and rare drops, 31 composite clusters, 400 data sets each (the
analysis code, `est_cgm`): drops of −1 at rate 0.10: exact sign-flip 0.163 at alpha 0.05 and 0.045 at alpha/8, Gaffke
0.045 and 0.000; drops of −0.5 at rate 0.20: sign-flip 0.110 and 0.030, Gaffke 0.000 and 0.000. Under the realistic
per-constituent model (recall 0.6, task SD 1.5, r = 4; a constituent lost with probability 0.164, mean −0.10) both keep
the level (sign-flip 0.037, Gaffke 0.000), and under the diffuse shift both do (0.037, 0.000). With no true difference
the sign-flip's power is 0.80 / 0.48 (nominal / alpha/8) and Gaffke's 0.32 / 0.02. The sign-flip is liberal under the
first nulls, so CG-M uses Gaffke's test; the sign-flip p is reported descriptively. With the probe-only pairs (simulated with the planned 51
composite clusters, the sealed panel gives 50; `protocol/cgm_options/`, 2,000 data sets per null, five nulls with losses per constituent or per
whole composite): Gaffke's largest size is 0.039 at alpha 0.05, 0.004 at alpha/8 and 0.002 at alpha/11; the
constituent-level Gaffke and McNemar-type tests reach 0.12 and 0.034–0.039 at alpha/8 under whole-composite losses,
hence descriptive only. New tests at the margin: C2-PE
null on the margin at most 0.125 (40 data sets); LID-2's truth-class standardization removes a 0.2 mix shift; balanced
accuracy finds a TPR drop that plain accuracy at the held-out prevalence reports as a gain.
The labeller is tested on synthetic bundles (hunk location and declaration mapping, the constituent map, every
labelling rule, the truth classes, own-record crediting and reach, content-free output, custody: it refuses an
output inside the repository or any git work tree before it reads anything).

## 12. Limits stated in advance

One repository (Gson), mostly synthetic faults, one executor (Luna `#medium`), one sub-call model. The fresh panels'
faults come from a different generator (`gemini-4-neon`) than DEV's (Kimi K3): a held-out drop could reflect the
generator as well as novelty; the difficulty proxies by split and the HOLDOUT same-generator stratum (§2; not computed
in Stage B, whose probe does not cover HOLDOUT) are
descriptive, not a correction. If S2-40 is selected, its probe-only singles allow 3-line target methods, which the
confirmatory pool's filters exclude: LID-2's held-out side then mixes two target populations; the method-length
stratum (< 4 vs ≥ 4 lines) is reported, descriptively; the same holds for CG-M's 19 probe-only pairs (a stratum of
CG-M). CG-M is secondary evidence with 0.19 power at its worst-case level (§9). Since decision 4, Condition 2's
semantic family is the fault-site question alone; same change is descriptive (§4.4). The semantic ground
truth is the reference fix: a fault the executor could fix elsewhere, or a fault whose site is not on any failing
stack, counts against both the LM and the rule baseline; the attainable ceiling (§4.5) is reported for that reason.
Probe mode measures the programs on kernel-derived inputs; natural use (C2-E, coverage) shows how often those calls
happen. Composite pass-rate claims are weak unless effects are large (§9). If S1 admits nothing, S1\* is H0p plus a
frozen bank, a valid null for retention. Silent provider model changes are possible; arms are interleaved and dates
recorded. The prefix ends at the first edit, and the cap k is a declared choice. The abstract representation is one
design among many; LID-1 and the length controls show whether it measures more than length.

**Development evidence opened before the freeze (pilot B, 2026-12-19).** Two kinds of development evidence were opened
before the freeze: Stage A's sealed pilot results (A5, A8 and A′3 pilot: pass rates by arm and task kind, aggregates
only, for calibration) and pilot B's own runs (21 hard DEV and pilot-panel tasks, its probe mode and a live stream;
[`../pilot-b/analysis.md`](../pilot-b/analysis.md)). The numbers that motivated decisions 3 and 4: whole-file
fault-site accuracy above bounded on DEV singles (0.91 vs 0.72, A′1), pilot-B hard triples (0.79 vs 0.64) and easy
triples (0.69 vs 0.54), the opposite of LID-5's direction, with deadline refusals on 24% of the bounded calls of the
easy triples (1.4% on DEV singles); and same-change balanced accuracy of 0.55 on DEV singles and 0.50 on the hard
triples, near chance, while its DEV YES prevalence (0.40) would have kept it under the earlier rule. These numbers are
pilot and DEV evidence: they shaped the descriptive companions of LID-5 and the semantic family's scope, never a
margin, an alpha or a test's direction, and they do not enter any confirmatory analysis. A reader may see the LID-5
result as anticipated by them. The confirmatory panel, HOLDOUT, VAULT, the 12 protected DEV composites and the
probe-only panel remain sealed.
