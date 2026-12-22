# Independent reviews of the Phase 0a build (2026-12-17)

Two fresh-context, read-only reviews ran before any provider spend: one of the evaluation science (protocol, estimators,
power, verdict logic) and one of the code (stream-path changes, the frozen evaluation runner, pool custody). Their
working scripts and reproductions are under `${TMP_ROOT}/review-science/` and `${TMP_ROOT}/review-code/` (scratch,
not kept). This file records the findings and what was done about each. Fixes are tracked in the packages' second
round; the status column is filled in when each lands.

## Evaluation science: 2 Critical, 5 High, 7 Medium, 7 Low

| ID | Finding | Disposition |
|---|---|---|
| C1 | Power used 74 tasks including the pilot (≈ 54 confirmatory) and ignored clustering: triples reusing pair primitives collapse ≈ 54 tasks into ≈ 14 clusters (RET-1 power 0.80 → 0.56 at the stated MDE) | Each primitive in at most one composite (P2); generate every eligible target; power recomputed on the real structure (P6) |
| C2 | Trajectory measures are not outcome-free: on recorded DEV runs, tool-call count alone predicts full pass at AUC 0.80, full-trajectory neighbour reward 0.70, but the first 8 calls only 0.48–0.49. LID-3a/3b would pass because failing runs look different | Pre-registered prefix predictors (calls before the first edit, k fixed on DEV); `tool_error` dropped from the abstract form; length-only neighbour control; full-trajectory results labelled concurrent association (P4/P6) |
| H1 | LID-4 (h0p − h0 similarity to own-arm DEV runs) passes from program-call uniformity and from more successful references | Difference-in-differences against each arm's DEV leave-one-task-out similarity; equal-count references; program lines removed and length control as sensitivity (P6) |
| H2 | Verdict table never tests Condition 1 on held-out data; "transfer" judged by correlation, not level; no stratified Condition-2 failure | Condition-1 non-inferiority on held-out; transfer decided on the mean drop with a margin; stratified "materially lower" rule for composites and depth 3 (P6) |
| H3 | Unanswered sub-calls are dropped, biasing LID-2/LID-5 toward no difference | Accuracy = correct / dispatched over linked checks; answer and call rates reported (P1, P3, P6) |
| H4 | LID-2 badly underpowered (TOST power 0.30 under Holm); DEV side and held-out side run at different times | DEV reference runs interleaved in the confirmatory evaluation (h0p r ≥ 4); fixed-sequence (gatekeeping) primary family; go criterion tied to recomputed LID-2 power (README, P6) |
| H5 | Additive gap g = Π − p_AB mixes single-fault effects with composition (can call a 0 → 0.67 composite gain a widening) | Primary relative gap 1 − p_AB/Π on composites with Π̂ > 0 in both arms; additive as sensitivity (P6) |
| M1 | DEV reference set and analysis inputs not declared or frozen | Declared in `analysis_spec.json` (hashed); confirmatory mode refuses other inputs (P6) |
| M2 | LID-1 reuses its own data for the gate, the representation choice and the test | Confirmatory LID-1 on the confirmatory evaluation's DEV runs; composition-shift check descriptive (P6) |
| M3 | Freeze and blinding not fully enforced (hash coverage, confirmatory panel and HOLDOUT open without a freeze, DEV-composite exclusion unimplemented, `--allow-unfrozen`) | Fail closed in the runner (P1) and the analysis (P6) |
| M4 | PROC-1 and the stream comparisons are confounded by stream length and S1's lesson randomization | F compared with S1 after 16 tasks, S2 with S1 after 20; handicap stated (README) |
| M5 | CAUS-2 percentile-bootstrap p is weak; committed-only units may select on outcomes | Fisher randomization test over the logged decisions; all staged decisions analysed (P6) |
| M6 | Checkpoint could leak pilot effect sizes; criteria vague | Feasibility-only checkpoint report; objective criteria; keyed shrink order (README, P6) |
| M7 | (a3) top-3 of a variable number of combinations; constituents in a composite's references | Fixed combinations; constituents excluded (P6) |
| L1–L7 | Token-length control; ≥ 10,000 bootstrap draws or Monte Carlo error; LID-1 resampled by group; dispersed chain inits; CAUS-3 has no arms; program names in the abstract form; fragile power assumptions | All addressed in P6's second round; CAUS-3 descriptive or dropped |

## Code and custody: 0 Critical, 4 High, 4 Medium, 7 Low

| ID | Finding | Disposition |
|---|---|---|
| H1 | Confirmatory panel opens without a freeze record and with any hash; A3 screening conflicts with the guard, and screening rows would enter the analysis | Runner refuses the confirmatory panel, HOLDOUT and DEV composites before the freeze, verifying the frozen hash (P1); A3 dropped (README); analysis accepts only declared eval ids and purposes (P6) |
| H2 | Evaluation outputs could be written inside the repository (full trajectories of held-out tasks); rows keep sub-call `item`/`ground_truth`/`model_answer` (test names, injected target methods) | Output directories with non-DEV or evaluation-only tasks refused inside any git work tree; sub-call checks reduced to non-content fields (P1) |
| H3 | `full_pass` true for a wall-capped or crashed run that the stream grades 0 | Aligned with the graded outcome (P1) |
| H4 | Resume under another config silently changes the arms (C10/C12/programs) | Full resolved arms and config digest compared on resume (P1) |
| M1 | HOLDOUT cap bypassable by reusing an eval id or a fresh exposure log | Eval id bound to its spec digest; log path from configuration only (P1) |
| M2 | Setup failures before the rollout scored 0 | Recorded as infrastructure errors (missing), as in the stream (P1) |
| M3 | DEV composites had no custody | Exposure rows and refusal before the freeze (P1) |
| M4 | Sub-call ground truth trusts the item the program declares; unlinked fallback checks count | Kernel verifies the item against the dispatched prompt; only linked checks count (P3, P6) |
| Low | v4 identity comment overclaims; H0/H0p reference outcomes pooled in stratum means; analysis hash misses `lesson_randomization.py`; `write_freeze` overwrites; torn last line crashes the loader; `--task-order given` with `--limit`; constituent outcomes of errored runs; pool extraction location | Comments corrected and the pooling documented (coordinator); `--limit` fixed (coordinator); the rest in P1/P2/P6 |
| Judgment | gscreen/v2 bump re-screens old research entries only with `--from-state`; visibility learner sees thinned lesson sets under randomization; C12 can drop a shown lesson (CAUS-2 is intention-to-treat); S2 must use its own `[stream] seed` | Recorded; S2 seed set in the runbook |

Both reviews confirmed as correct: the gate's sign-flip test, Holm, TOST, 2×2 Shapley, union-find clustering,
IPS/Hajek/DR and cross-fitting, P16 for lesson-inclusion rows, omitted lessons never exposed or citable, E2/E4, atomic
exposure check-and-append, keyed-hash exclusions and panels, the content-free pool manifest, and the unchanged
default stream path.

# Independent reviews of the pre-Stage-B build (2026-12-18)

Two fresh-context reviewers read the [pre-Stage-B plan](pre-stage-b-plan.md), the rewritten pre-registration and the
code of packages Q1–Q5 (programs, hooks, editor authoring and disk guard, probe mode, analysis, fixes). Neither opened
held-out or pool content. Every finding was accepted; the fixes are assigned to the package that owns the code.

## Evaluation science: 1 Critical, 5 High, 5 Medium, 5 Low

| ID | Finding | Disposition |
|---|---|---|
| C1 | The semantic LID-2 family can move with the mix of truth classes, not sub-call reliability: always-NONE scores ≈ 0.38; same-change is mostly NO; standardization ignores truth class; the generator differs between DEV and the pool | Labeller emits `attainable` / `truth_yes`; strata = program × kind × truth class × locate source; balanced accuracy for same-change; drop rule if DEV YES prevalence < 10% at A′1; always-NONE baseline and NONE rate by split (Q4) |
| H1 | Selection on scorable items; program-level effectiveness never counted; DEV-tuned decode parsers favour familiar formats | Determinable share and program outcome by split, a > 5-point flag, a worst-case bound, program-level effectiveness as a secondary non-inferiority test (Q3, Q4) |
| H2 | The generator substitution is absent from the pre-registration | Stated in §2 and §12; difficulty proxies by split; HOLDOUT (same generator as DEV) as a descriptive stratum (Q4) |
| H3 | CG-M mechanics: log-order truncation of records, cross-constituent credit, structural zeros, near-tautology in bounded locality | Round-robin record selection across test classes and output trimming by candidate detail (Q1); own-record credit, reach, attainable-only sensitivity, recalibration under structural zeros, whole-file CG-M descriptive (Q4) |
| H4 | LID-5 is not a clean manipulation: the whole-file prompt can lose candidate code; shared timeouts | The whole-file prompt is a strict superset of the bounded one, with content-free prompt flags (Q1); a larger declared timeout for whole-file units and refusal counts (Q3); rates by locality and an answered-only sensitivity (Q4) |
| H5 | Go criterion 3 is effectively certain to fail, so choosing the design at A′ is a forking path | Operator chose a pre-registered mechanical design rule with a weighted-Holm fallback ([plan §6](pre-stage-b-plan.md)); S3 removed from `power.json`; no LID-2/CG-M/LID-5 evidence at A′; labeller and candidate rules frozen before A′1 (Q4) |
| M1 | No level requirement for Condition 2 | Claims-removing condition: held-out LM accuracy above the rule and always-NONE baselines (Q4) |
| M2 | The composite "materially lower" stratum compares held-out composites with DEV singles | Within-held-out paired contrast against each composite's own constituents (Q4) |
| M3 | Same-change on rule-top targets has no defined truth | `locate_rule_top` off by default (Q3); labelled only when the target is a fault site (Q4) |
| M4 | Hooks change what LID-4, CG-1 and CAUS-1:programs mean; coverage in `h0p` near-total by construction | Claims relabelled "programs + hooks"; `h0p − h0p-nohooks` beside the verdict; executor-invoked coverage as the headline; C2-E standardized by program × invoker (Q4) |
| M5 | Stage A′ leaves Stage-B dependencies untested | `h0p` r = 1 on the 21 pilot tasks in A′3; counts-only feasibility items at the checkpoint; verdict scope pre-declared if no stream writes a program; public-probe realism on confirmatory tasks after the freeze (Stage B) |
| Low | Unit-of-analysis wording; "listed frames" vs candidate options; stale plan §1; infrastructure failures by task kind; D-7 wording | Pre-registration and plan corrected; D-7 reconciled (coordinator, Q4) |

## Code and custody: 0 Critical, 2 High, 3 Medium, 3 Low

| ID | Finding | Disposition |
|---|---|---|
| H1 | Delta genericity screening lets a task fact into an inherited tree through a program file (a regression from gscreen/v2) | Changed lines of program files and the hooks policy re-enter the kept-span check; string literals and comments of changed program code go to the splitter; reproducer as a regression test (Q1) |
| H2 | Hook blocks render program-supplied text as verified | Hook lines built only from kernel-recomputed values; fixed abstention line; test with a non-seed program (Q2a) |
| M1 | `h0p` and `h0p-nohooks` differ in saved-output access, not only hooks | Shell results forwarded for every program session; differential test (Q2a) |
| M2 | The labeller only reports an output inside a git work tree | Refused always (Q4) |
| M3 | A program a hook points at cannot be ablated or stripped cleanly | Program and the hook entries that name it treated as one component (Q2a) |
| L1 | Hooks policy read from the workspace copy, not pinned to the launcher's validated tree | Policy sha256 passed as a forced setting; mismatch turns hooks off, recorded (Q2a) |
| L2 | Oracle rejection reasons echo model answers to the executor | Executor-facing reasons content-free; detail in the private record (Q1) |
| L3 | Editor envelope overshoot by one call; hook wall time inside the executor's run; a capability test that cannot fail | Reservation bound per dispatch (Q2b); hook runs bounded and timed (Q2a); real capability check (Q3) |

Both reviews confirmed as sound: the LID-1 gate then Holm, the intersection-union p-value in one Holm slot, the
studentized non-inferiority test and cluster bootstrap, replicate handling, LID-5 pairing, the DEV-reference rule,
hook caps across restarts and their off switches, the finish hook's C10 condition, `failing_tests` confinement, the
triage oracle's recomputation, the editor service's scoping and caps, the disk guard's ordering, probe-mode custody
and resumability, the labeller's refusals, and the stream-identity rules.

# Independent review of the decision-2 fix batch (2026-12-19)

A fresh-context code reviewer read the decision-2 fixes ([pre-stage-b-decisions.md](pre-stage-b-decisions.md)) and the
evaluation-side changes of the same round. Reproducers used fakes only. Every finding was accepted.

| ID | Finding | Disposition |
|---|---|---|
| H1 | Hiding `complete` from the locate view did not work: `answer_verified = valid and complete` stayed visible; the plugin's tool description still promised completeness checks | `answer_verified` hidden for `java_entry_point`; the tool description reworded (Q1, Q2a) |
| H2 | A second manifest could relabel a protected DEV composite as `pilot_development` (the later listing overwrote the earlier; only split and group were compared), opening it before the freeze and hiding the exposure from CG-1 | Routing refuses any disagreement of role, ancestry, source, split or eligibility across documents and requires `pilot_development` to be unanimous (Q3); exposure decided by the frozen routing, not row markers; strict labeller check (Q4) |
| M1 | Nested-type locate inputs: the program resolved only one spelling, the probe emitted the others, and the kernel merged same-named nested types across files | The program resolves all three spellings; the kernel refuses ambiguous one-segment nested names (Q1); the probe emits `pkg.Outer$Inner` (Q3) |
| M2 | Unverified program text (summary, reason, fallback, entry modifiers and parameters, error text) still reached the executor; the count check was bypassable | The locate view is built from kernel data: kernel declarations per verified entry, a kernel-written summary, reason and fallback only on abstention, a fixed error category (Q1) |
| L1 | The hidden-id filter for the start-state set read a non-existent field (dead code; the test used a fake with the field) | Reads the real fields; tested on a real task record (Q2a) |
| L2 | The class-level filter could reveal which class holds hidden tests | Never reveals hidden structure (filter by id, or unknown) (Q2a) |
| L3 | No cap on the start-state set; over 5,000 failures would stop the sidecar | Unknown above the cap (Q2a) |
| L4 | One masking pattern missed "same-change" | Fixed (Q1) |
| L5 | The pre-registration still implied the finish hook is in `h0p` | Fixed; §10 records the decision-2 epoch change (Q4) |

Confirmed sound: the start-state baseline runs on the start state only and its cache cannot be shared with a tree that
holds hidden tests; hooks never inject unverified, abstained, `baseline_only` or `no_answer` output; caps unchanged;
`.git/info/exclude` does not affect grading, diffs, snapshots or the deliverable and is idempotent; pilot custody
apart from H2; labeller identities; the probe deadline field and `lid2.semantic_kinds`.
