# Pre-Stage-B decisions after pilot B (2026-12-19)

**Status:** steps 1–5 complete (2026-12-20); step 6 under way as a staged Stage B: slice 1 (the confirmatory probe and S1′ blocks 1–2) launched 2026-12-20 ([results/stage-b/slice-1.md](results/stage-b/slice-1.md)). The operator accepted the recommendations below (2026-12-19) and asked that every finding,
conclusion and tested hypothesis be recorded here and in the linked records. The freeze and Stage B wait for the
operator's explicit go.

Evidence: [pilot B analysis](pilot-b/analysis.md), [pilot B log](pilot-b/log.md),
[Stage A′ checkpoint](checkpoint-a-prime.md), [reviews](reviews.md). All numbers are development evidence (DEV tasks,
the pilot panel, pilot B); the confirmatory panel stays sealed.

## Order

1. Replicate the `h0p` loss on the current code (decision 1).
2. One batch of harness fixes (decision 2): tests and a review; a new stream epoch.
3. Re-qualify on the new epoch: the A′3 DEV reference runs (LID-1 and the thresholds) and the A′1 probe (the program
   text changes).
4. Write decisions 3–5 into the pre-registration and the Stage B plan.
5. Build the probe-only panel (40 singles) and its 20 pairs.
6. Stop for the operator's go: the freeze, then Stage B.

## Decision 1: replicate the `h0p` loss before acting on it

- **Findings.** Pilot B: `h0p − h0` = −0.125 ([−0.281, 0.000]; 0 tasks better, 4 worse, 17 tied). Stage A′ DEV:
  −0.033 (2 better, 6 worse). The diagnostic review found wrong-site fixes on symptom-only briefs; programs or hooks
  were involved in at most 2 of the 7 losing runs; one repeated signal on two faults chosen after the fact.
- **Adopted.** A pre-registered replication on the current code ([pilot-b/replication.md](pilot-b/replication.md)):
  `h0`, `h0p`, `h0p-nohooks`, r = 6, on `gson-fault-672a05c613`, `gson-fault-ae5bfb19ff` and `gson-fault-6294a2d4a6`.
  Replicated if `h0` ≥ 5/6 and `h0p` ≤ 2/6 on both attractor faults.
- **Result (16:03, $1.27).** **Not replicated.** `672a05c613`: `h0` 2/6, `h0p` 1/6, `h0p-nohooks` 0/6;
  `ae5bfb19ff`: 3/6, 4/6, 5/6; control `6294a2d4a6`: 3/6, 2/6, 2/6; pooled 8/18, 7/18, 7/18. The earlier pattern
  was chance (selection after the fact); pilot B's −0.125 is consistent with noise at r = 2 on tasks that pass about
  40% of the time. Fix 2e (listing rewording) is not adopted.

## Decision 2: one batch of harness fixes (new stream epoch)

| Fix | Finding | Adopted |
|---|---|---|
| a. The triage hook reports only failures that are new since the start state, and no empty "no answer" blocks | Of 27 hook-invoked triage calls on pilot-B DEV tasks, 13 reported a start-state failure, 8 had no answer, 1 was relevant (Stage A′: 5 of 74 relevant) | Yes |
| b. Remove the finish hook from H0p's seed hooks policy | It never ran (`no_c10_policy`): H0p delivers no C10 policy; a C10 policy in H0p would make `h0p` differ from `h0` in two mechanisms | Yes (editors can still add both) |
| c. `locate_entry_points`: keep the same-change sub-call for measurement, but the executor sees neither `lm_same_change` nor a "complete" claim, only the kernel's relations | Same-change balanced accuracy 0.55 (DEV) and 0.50 (hard triples); in one losing run the flag backed the wrong target, in another "complete" omitted the method to fix | Yes |
| d. Exclude `.evoh/` from git in executor workspaces | It shows as untracked; 9 of 34 `h0p` runs opened it (2 of 9 passed) | Yes |
| e. Reword the program listing ("…before changing it") | A hypothesis only; decision 1 did not replicate | No |

Cost: a new epoch; the A′3 DEV reference runs (≈ $3) and the A′1 probe (≈ $2.5) are repeated on it; full suite and a
review.

## Decision 3: LID-5 stays one-sided

- **Findings.** Whole-file fault-site accuracy exceeded bounded: DEV singles 0.91 vs 0.72, hard triples 0.79 vs 0.64,
  easy triples 0.69 vs 0.54. The whole-file prompt has been a strict superset of the bounded one since the review, so
  LID-5 now asks whether extra context hurts. Bounded calls had 24% deadline refusals on easy triples (whole-file units
  have 3× the time).
- **Adopted.** LID-5 stays one-sided as pre-registered (a falsification is a result). A pre-registered descriptive
  report of the reverse direction (whole-file − bounded, with intervals). Both localities get the same generous
  deadline in probe mode; a sensitivity analysis counts refusals as missing.

## Decision 4: same-change leaves Condition 2's confirmatory semantic family

- **Findings.** Balanced accuracy 0.55 (DEV singles) and 0.50 (hard triples); the prevalence rule keeps it (DEV YES
  0.40); Condition 2 needs both families and the level condition, which same-change would almost certainly fail.
- **Adopted.** Because fix 2c removes the flag from what the executor sees, the question no longer affects the harness:
  same-change moves to descriptive reporting, and the semantic family is the fault-site question only. A pre-freeze
  design change made after seeing DEV data, logged as such.

## Decision 5: stream costs, task mix and concurrency

- **Findings.** Hard-task stream blocks take 2+ hours (Stage A's S1: 2.5–5.5 h per block of 2); about $3.6+ per hard
  task; editors run only when base runs fail; no editor has written a program in any stage; above about 6 concurrent
  executors runs slowed 1.2–1.7×. Budget: $93.97 spent; about $15 pending before Stage B; Stage B re-costed about
  $385; total about $495 of $500.
- **Adopted.** S1′'s task list gets more tasks in the 10–70% pass band (raf, hard faults, real-commit); F′ keeps S1′'s
  first 16 tasks; Stage B concurrency is capped at about 6 executors across tracks (about 1–2 days of wall time); the
  paused recursion step is trimmed from $60 to $40; program authoring is reported as not exercised (no prompt change).

## Incident: private data lost in a sandbox restart (2026-12-19)

The agent runs in a sandbox whose root filesystem is a RAM-backed tmpfs; only some paths are bind-mounted from the
persistent disk (among them the repository, `${REPO_ROOT}`). The second crash restarted the sandbox
(about 18:53 UTC), and everything outside the persistent mounts was wiped:

| Lost | Consequence |
|---|---|
| `${HOME}/scratch/evoh-lid-eval-private/`: Stage A evaluation rows and private records (A4, A5, A8), Stage A′ rows, specs, labels and probe records, pilot B's rows, labels, replication rows and its 6 triple bundles, the unsealed pool working directories, Stage A's development-evidence directory | Stage A′ is re-run on the final epoch anyway (re-qualification). Every finding drawn from the lost rows is recorded in this repository (checkpoints, logs, `pilot-b/report.json`, `pilot-b/analysis.md`, `pilot-b/replication.md`). The pilot-B triples can be rebuilt with `pilot-b/build_triples.py` if ever needed |
| `~/.local/share/evoh/` (the pool key `lid-eval/pool.key`, executor workspaces, run directories) | The pool key is used only to build pool tasks (exclusions, panels, probe-pool composition and sealing); evaluations and analysis never use it, and both pools are sealed. Building more pool tasks would need a new key and new exclusion hashes |
| `${TMP_ROOT}` scratch files (review reproducers, study scripts, logs) | None for the evidence |

Survived (persistent): all code and uncommitted changes, every document and log in `work/evoh-b/`, the sealed
archives `pool.tar.zst` and `probe-pool.tar.zst` with their manifests, the exposure log, and the stream directories
(S1, F, A′4, pilot B). The main pool was re-extracted from its sealed archive with `evoh pool verify --extract-to`
(manifest, archive and every bundle digest verified).

**Storage decision (operator, 2026-12-19).** Private data lives in `/tmp` (RAM-backed, at `${TMP_ROOT}`)
by default, and in a subdirectory of this project directory only where persistence is absolutely required. The
re-qualification's development data uses `/tmp`. Stage B's confirmatory records need persistence; before Stage B the
evaluation custody checks (which refuse private output inside a git work tree) must admit a git-ignored, owner-only
project subdirectory, so those records survive a restart without risk of being committed.

## Results log

| When | Step | Result |
|---|---|---|
| 2026-12-19 15:15 | Decision 1 launched (`pilotb-rep-attractors`, 54 runs, epoch `epoch:1b355298b11393c0`) | pending |
| 2026-12-19 15:35 | Decision 1 stopped at its spend cap after 22 runs ($0.49 settled): the cap ($2.50) was below the reservation headroom for parallel 6 (about $0.50 held per run in flight). Resumed with cap $4.50 (coordinator error; no effect on the measurement) | pending |
| 2026-12-19 | Probe mode: `bounded_timeout_factor` (default 3, as the unbounded factor) gives both localities the same deadline (decision 3; evaluation-only code) | done |
| 2026-12-19 | Decisions 3–5 in the analysis and the pre-registration (§2, §4.4, §5, §6, §7, §8, §9, §10, §11, §12; spec schema v6; analysis development hash `f800e3e3…`). Same-change leaves every confirmatory test (LID-2, C2-E, LID-5, LID-3b; one switch, `lid2.semantic_kinds`); LID-5 gains the reverse-direction estimate, three refusal sensitivities (`refused_as_missing`, `refused_as_incorrect`, `units_without_refusals`) and an equal-deadline check; pilot-development composites no longer count as exposed DEV composites. Recomputed from Stage A′ data with the fault-site family only (development evidence, `protocol/lid2_power_decision4.json`): DEV fault-site accuracy 0.685, task ICC 0.41; the LID-2 rule still selects S2-40 with weighted Holm, joint power 0.205 (was 0.175) | done |
| 2026-12-19 16:03 | Decision 1 complete: **not replicated** ([pilot-b/replication.md](pilot-b/replication.md)); fix 2e dropped | done |
| 2026-12-19 16:1x | Decision 2 fixes a, b, d (Q2a) and c (Q1) started (new stream epoch). Probe-only panel build started: exclusions extended (7 more previously attempted methods), dry run 179 eligible targets, ≈ 97 needed, ≈ $4.61; live generation cap $7, then plan and compose (20 pairs) | in progress |
| 2026-12-19 | Fix a: the triage hook shows only failure records new since the start state (the set comes from the launcher's T0 run of the visible suite on the start state, filtered of hidden ids; a test proves no hidden id enters it); start-state-only failures skip the hook (`baseline_only`); no "no answer" lines. Fix b: the seed hooks policy holds only `triage_on_test_failure` (sub-call demand 36). Fix d: `/.evoh/` in `.git/info/exclude` of executor workspaces. Finish-hook blocks (editor-added) no longer use `lm_same_change`. Hooks sha256 `3e037c16381c16a7` | done (Q2a; 91 hook tests, plugin 71) |
| 2026-12-19 | Fix c: the executor view of `locate_entry_points` keeps only kernel-checked fields (entry points, relation kinds, pointers); `lm_same_change`, `lm_relation`, sub-call fields and the `complete` claim stay private; the sub-calls and their checks are unchanged (probe mode and the labeller unaffected). `classify_with_lm` leaves the listing (still accepted). Known limit: a program's own `summary` text passes through unverified. `locate_entry_points` `2a08201c09e9bdf5`; H0p `tree:80da83d59bf39518` | done (Q1; listing pin and two view pins being updated) |
| 2026-12-19 | Follow-up to fix c: `omitted_entries` must count every entry not shown, and the summary must state shown vs total after the final trim (the hidden `complete` claim had been the only accurate truncation signal) | done (Q1): summary "22 of 100 entry point(s) shown…", `omitted_entries` = total − shown, checked by the oracle whenever an answer states counts (the seed always does); fixed a kernel bug matching nested types (`Outer$Inner`) across files (it also changed `same_change_target` for nested types) and annotation-element counting; 0 of 824 correct seed answers rejected on two Gson workspaces |
| 2026-12-19 | **New stream epoch `epoch:89b00550b46afb9f`** (was `epoch:1b355298b11393c0`); seeds: `locate_entry_points` `3faa27922baa82da`, `triage_build_log` `3b037738842f1854`, `decode_diagnostic` `1ca7baad0a1cf95e`, `profile_hotspots` `9ad70290266ed17b`; H0p `tree:81921f44e28d2199`. Full suite, plugin tests and a fresh-context code review of the batch started | superseded by the review fixes |
| 2026-12-19 | Code review of the batch ([reviews.md](reviews.md)): 0 Critical, 2 High (the locate view still revealed completeness through `answer_verified`; a second manifest could relabel a protected DEV composite as pilot development), 2 Medium (nested-type locate inputs; unverified program text in the locate view), 5 Low. All accepted; fixes assigned (Q1, Q2a, Q3, Q4); the suite run was stopped and will be repeated on the fixed code | in progress |
| 2026-12-19 18:2x | **Session crash during the review fixes.** Assessment (18:35): no process running; every `core/` file compiles; Q2a's fixes (tool text, hidden ids from the real field, start-state set = exactly the visible suite's failures, cap) and Q3's (conflicting manifests refused, nested-type probe spelling) and Q4's analysis fix (exposure by routing) were in the code; Q1's four fixes (H1, M1, M2, L4) had not started; Q4's pre-registration fixes were not done. Fast tests of the touched areas: 441 passed, 1 failed (the probe test that waits for Q1's M1). All four agents resumed in their own sessions to finish and confirm their items | superseded |
| 2026-12-19 18:5x | **Second crash** while resuming the same long agent sessions. Assessment (18:55): only Q3 had landed more (the review's H2 reproducer as a regression test; its tests pass). Q2a's fixes all have tests (a task built with `PreparedJavaTask.from_dict`, the cap, the hidden-only guard; a plugin test of the tool description): complete. Q4's code fixes have tests: complete. Not done: Q1's four fixes; Q4's pre-registration text. Recovery: the coordinator wrote the pre-registration fixes (the finish-hook wording; the §10 entry for decision 2 and the review fixes); Q1's fixes went to one fresh agent with a self-contained brief (long resumed sessions are the likely crash cause) | done |
| 2026-12-19 | Locate review fixes (fresh agent): H1 `answer_verified` hidden with `complete`; M1 the program resolves `Outer$Inner`, `pkg.Outer$Inner` and `pkg.Outer.Inner`, the kernel no longer merges same-named nested types (a one-segment name matches its own top-level file if one exists, else nothing); M2 the locate view is built from the oracle's `kernel_view` (kernel declarations per verified entry, a kernel-written "N of M entry point(s) shown" summary, `omitted_entries` = total − shown, reason and fallback only on abstention, bounded and masked; fixed error categories); L4 masking covers "same change" with `_`, `-` or space. 446 tests passed in the affected files. Known limit: a rejected answer's view still echoes up to 20 rejected pointer strings and reasons (masked for sub-call answers; seed programs emit no such text). `locate_entry_points` `0ab6f6409bd7c54c`. **Final stream epoch `epoch:59339914119c935a`** | done |
| 2026-12-19 19:2x | Private-data loss discovered (see the incident above); operator storage decision; `${TMP_ROOT}` created; the main pool re-extracted and verified; full suite and plugin tests started on the final code (H0p `tree:d1cad42e8e75be75`) | done: full suite 2,457 passed, 5 skipped, 1 xfailed; plugin 72/72 |
| 2026-12-19 20:44 | **Re-qualification launched** on `epoch:59339914119c935a` (private dir `${TMP_ROOT}/requal`): A′3 DEV reference runs `requal-a3-dev` (`dev-reference-v2`: `h0p` r = 2, `h0p-nohooks` r = 1, `h0` r = 1 on the 60 DEV reference tasks; 240 runs; cap $5.80; parallel 4) and the A′1 probe `requal-a1-probe` (hidden-test logs, 60 DEV + 21 pilot tasks, both localities with equal deadlines, r = 2, triage r = 4 on the pilot composites; 2,736 units; cap $6; parallel 2) | in progress |
| 2026-12-19 | Decision 5, S1′ task list: `streams/s1p-tasks.txt` = S1's 28 tasks in order (they already include every DEV single in the 10–70% band but one; the first 16 hold ten hard tasks) plus `gson-raf-1471917391` (0.42) as line 29; F′ (lines 1–16) and S2 (lines 1–20 reversed) unchanged | done |
| 2026-12-19 23:51 | **Re-qualification complete** ($3.80: A′3 $2.29, 240 runs; A′1 $1.51, 2,736 units; 0 infrastructure errors in 1,788 dispatched). Labels: 2,985 content-free rows (fault site 1,342 labelled; same change 580). Threshold refit ([checkpoint-requal/lid_thresholds.proposed.json](checkpoint-requal/lid_thresholds.proposed.json)): `prefix_abstract`, k = 11, Condition-1 margin 0.0434; LID-1 AUC `prefix_abstract` 0.734 (`abstract` 0.742; length-only controls 0.41–0.48). Checkpoint ([checkpoint-requal/checkpoint.md](checkpoint-requal/checkpoint.md)): criteria 1, 2, 4 (A′4's stream, previous epoch: $1.83 per task; no stream ran on the final epoch) and 5 hold; criterion 3: measurable, not powered — the rule again selects S2-40 with weighted Holm, joint LID-2 power 0.125 (micro task ICC 0.32, fault-site ICC 0.53); deadline refusals 0 in both localities (equal deadlines); pilot composites' reach 112 of 112. Natural use (`h0p`, DEV): program calls in 76 of 120 runs (executor 63, hooks 31), 1.30 verified sub-calls per run (Stage A′: 1.63; hooks now skip start-state failures); `h0p-nohooks`: 27 of 60, 0.78 | done |
| 2026-12-20 | Persistent private storage for Stage B's confirmatory records: `frozen_eval.persistent_private_dir_ok` accepts private outputs only in an owner-only (0700), untracked, symlink-free directory that a **committed** `.gitignore` rule ignores; used by the evaluation and probe custody check, the labeller and the runner-property count (evaluation-only modules; stream epoch unchanged `epoch:59339914119c935a`). `.gitignore` gains `/.evoh-private/`; `.evoh-private/` created (0700, empty). **Operator action before Stage B: commit the `.gitignore` line** (until then the helper refuses the directory). The evaluation and analysis code hashes changed (no freeze record yet) | done |
| 2026-12-20 | Stage B runbook drafted ([stage-b-runbook.md](stage-b-runbook.md); documentation only, commands checked with `--help`/dry runs on DEV, confirmatory commands unverified before the freeze). Found: best-of-4, prep and the paused recursion arms are not implemented in `evoh eval` (executor arms only), so RET-2 and PROC-1 cannot be computed without new code; no tool applies the design rule's spec changes (a tested Python edit is given); budget: expected ≈ $483, caps sum to $500 with prep cut to $15. Nine pre-registration ambiguities listed for the operator (verdict scope vs order, RET-2's horizon, PROC-1 state versions, replicates per split, the realism subset, the `s1` arm's definition, CAUS-2 pooling, the HOLDOUT evaluation-id cap, the budget) | done |
| 2026-12-20 | **Stage B slice 1 complete** ([results/stage-b/slice-1.md](results/stage-b/slice-1.md); $18.14; freeze `ba787b87…`). Confirmatory: **LID-2 not supported — Condition 2 falsified** (micro family held-out − DEV −0.193, 95% CI −0.328 to −0.040, materially lower; the fault-site family −0.077, inconclusive, and below always-NONE on held-out); **LID-5 not supported** (bounded − whole-file −0.023; whole-file better by 0.27 on fault-site questions); CG-M, CG-M:rule and C2-PE not rejected at their fixed levels (CG-M: no composition loss). S1′ blocks 1–2 (DEV): $3.3 and about 35 minutes per task, heavy program use, no program edits by editors | done |
| 2026-12-20 | **Stage B slice 2** ([results/stage-b/slice-2.md](results/stage-b/slice-2.md); $16.39; total $138.56). Operator dropped best-of-4, prep and the paused recursion (RET-2 not computed; PROC-1 descriptive from the stream states) and the `stock` and `h0p-nohooks` arms (seed-arm evaluation 2,368 → 1,480 runs). Seed-arm evaluation `stageb-conf-eval` 146/1,480 runs (resumable); S1′ block 3 committed (`v0003`), block 4 interrupted with 1 task staged. **Exploratory** HOLDOUT probe (12 tasks, $0.22): the micro-family drop looks mostly like a generator shift (same-generator stratum +0.11, 90% CI −0.14 to +0.30); fault-site accuracy is set by whether the true site is listed (listed 0.89–1.00 everywhere; the model rarely answers NONE). No confirmatory test decided | done |
| 2026-12-21 | **Operator decisions after slice 2** ([results/stage-b/after-slice-2-plan.md](results/stage-b/after-slice-2-plan.md), [slice-3.md](results/stage-b/slice-3.md)): the minimal plan as one long run; `stock` and `h0p-nohooks` re-run on the 60 DEV tasks only (r = 2, id `stageb-conf-bo4`) because the frozen `staging.test_inputs` need them for LID-1, C1-NI, LID-3a, LID-4 and LID-3b (coordinator error in slice 2's advice); dropped `s1-lessons`, the stream arms' DEV runs, F′ and the realism probe; S2 deferred until RET-1:s1 and CAUS-1 are decided. The LID verdict is fixed by the pre-registered rule (Falsified, micro family) | running |
| 2026-12-22 | **Stage B slice 3a decided** ([results/stage-b/slice-3.md](results/stage-b/slice-3.md)): seed-arm evaluation complete (1,480 runs, $21.01), DEV LID arms (240 runs, $2.33), S1′ complete (`v0009`, $91.71). **LID-1 holds** (AUC 0.734), **C1-NI holds** (Condition 1), **LID-3a holds** (transfer); LID-4, LID-3b, CG-1 and C2-E not rejected. The final verdict will be Falsified (micro family) with Condition 1 and transfer holding. Stream-arm evaluation (RET-1:s1, CAUS-1) running; CAUS-2 waits for the S2 decision | done |
| 2026-12-22 | **Stage B slice 3 complete** ($92.84; total $231.40). Slice 3b: stream-arm evaluation (456 runs, $7.02); **RET-1:s1** +0.025 (95% CI −0.015 to +0.064, p 0.12) and **CAUS-1** tree / programs / interaction (p 0.62 / 0.80 / 0.40) not rejected. Open: S2 (RET-1:s2, CAUS-2 pooling), then CAUS-2 and the final analysis | done |
| 2026-12-22 | **Stage B closed** ([results/stage-b/final.md](results/stage-b/final.md)). Operator dropped S2. Slice 4: CAUS-2 −0.115, p 0.224, not rejected. **Final verdict: Falsified: sub-calls are less reliable on new inputs (Condition 2, micro family)**; Condition 1 (LID-1, C1-NI) and transfer (LID-3a) hold; LID-2, LID-4, LID-5, LID-3b, CG-1 and every secondary test not rejected. Scope: seed programs plus hooks. Total spend $231.40 | done |
| 2026-12-22 | **Release preparation** (operator: keep only the tasks). Stage B's three task archives publicly re-sealed (bundle metadata paths → logical roots; task content byte-identical; `evoh pool verify` passes; `assignment/public-reseal-2026-12-22.json`). The four committed task archives repaired: the 2026-12-17 revision had rewritten Gson's `JsonReaderTest.java` escapes (and one hidden-test patch) as share paths; rebuilt from `058f264` / `5cdc014` with the fixed normalizer (task-content exemption, escape and backtick rules, regression tests). Tracked evidence path-normalized; operator paths removed from study scripts. Result data deleted: `.evoh-private/stage-b` and `ws-overflow` (17 GB), the streams (S1, S1′, F, A′4, pilot B), the run workspaces, the `/tmp` extracts. The frozen protocol inputs keep their original bytes, so the freeze still verifies; only the two pool manifests differ from the frozen spec's declarations (public re-seal, recorded) | done |
| 2026-12-19 18:xx | **Probe-only panel sealed:** 40 singles ($4.99, gemini-4-neon, `--min-lines 3`), **19** disjoint pairs (one single had no valid partner; plan's maximum 19). Manifest `assignment/probe-pool-manifest.json` (sha `f78b27438ac077c6`), archive `probe-pool.tar.zst` (sha256 `b9912c14…`); verify: manifest, archive, addendum, rows and digests OK. CG-M clusters 19 + 12 + 19 = 50 (planned 51) | done |
| 2026-12-19 | Analysis and pre-registration updated for the sealed panel (a supply outcome, §10): spec 40 singles / 19 pairs; S2-40 held-out clusters 42; CG-M 50 clusters, power 0.75 nominal / 0.19 at α/11; LID-2 S2-40 weighted Holm 0.19; confirmatory mode reads and verifies both pool manifests and refuses unlisted held-out rows. Analysis development hash `6bd845f8…` | done |
