# Stage B, slice 3 (from 2026-12-21 00:37 UTC): the minimal plan, long run

**Status:** complete (2026-12-21 00:37 – 2026-12-22 06:20 UTC; **$92.84**: seed-arm evaluation $18.77, A′ $2.33, S1′ $64.72, C $7.02; total spend **$231.40** of $500). Previous: [slice-2.md](slice-2.md), [after-slice-2-plan.md](after-slice-2-plan.md) (the analysis
behind these decisions). Records: [../../pre-stage-b-decisions.md](../../pre-stage-b-decisions.md),
[../../stage-b-runbook.md](../../stage-b-runbook.md).

## Operator decisions (2026-12-21)

| Topic | Decision |
|---|---|
| Plan | **The minimal plan** ([after-slice-2-plan.md](after-slice-2-plan.md) §4), as one long unattended run with watchers |
| The slice-2 drop of `stock` and `h0p-nohooks` | **Run them on the 60 DEV reference tasks only** (r = 2, the frozen DEV replicates; 240 runs). This makes LID-1, C1-NI, LID-3a, LID-4 and LID-3b decidable in a slice (their `staging.test_inputs` list all five LID arms). Their held-out runs stay dropped (the descriptive `h0p` − `h0p-nohooks` note and the stock baseline) |
| **Dropped** | The `s1-lessons` arm (no test); the DEV runs of the stream arms (descriptive DEV gain only; RET-1 and CAUS-1 use held-out tasks); **F′** (no test since RET-2 was dropped; PROC-1 descriptive, so it is not computed); the **realism probe** `stageb-conf-probe-public` (descriptive) |
| **Deferred** | **S2** (with the `s2` arm): decided after RET-1:s1 and CAUS-1 are decided |

## Tracks and order

| Step | Track | Content | Parallel | Cap | Decides |
|---|---|---|---:|---:|---|
| A | Seed-arm evaluation `stageb-conf-eval` (resumed) | 1,334 runs left of 1,480 | 4 | $30 (total) | with A′: LID-1, C1-NI, LID-3a, LID-4, LID-3b; alone: CG-1, C2-E |
| B | S1′ blocks 4–9 (resumed in the foreground, `--max-blocks 9`) | 20 tasks (block 4's other 3, blocks 5–9) | 2 | $104 (the registered S1′ cap, cumulative) | needed for C and CAUS-2 |
| A′ | `stageb-conf-bo4` (DEV LID arms) | `stock` and `h0p-nohooks` on the 60 DEV tasks, r = 2: 240 runs; dry run verified (frozen hash, 0 exposure refusals) | 2, after B | $5 | with A (above) |
| C | Stream-arm evaluation `stageb-conf-eval-streams` | `s1` and `s1-noprog` (S1′'s final research champion, fallback `h0p`), the 64 confirmatory tasks + 12 HOLDOUT, r = 3: 456 runs | 2, after A′; 6 after A | ≈ $12 | RET-1:s1, CAUS-1 (tree, programs, interaction); with `--stream s1p` (complete): CAUS-2 on S1′ alone unless S2 runs |

Expected: A + A′ complete ≈ 27 h after the start, then the slice analysis for the seven tests above; C complete
≈ 31–32 h after the start, then the slice for RET-1:s1, CAUS-1 and CAUS-2. Projected spend ≈ $78 (total ≈ $217).

**Revised at 13:05 UTC (21 Dec):** S1′ runs at ≈ 4 h a block (blocks 4–6 took ≈ 12 h; ≈ $3.0 a task), so it should
end ≈ 21:00–23:00 UTC with ≈ $88 spent in all (cap $104). The evaluation runs ≈ 53 runs an hour at 4 workers, so A ends
≈ 02:00 UTC on 22 Dec. To keep 6 workers busy: A′ at 2 when S1′ ends; C at 4 when A ends; C raised to 6 when A′ ends.
A + A′ + C then end ≈ 08:00–10:00 UTC on 22 Dec, inside the deadline.

**CAUS-2 waits for the S2 decision.** Slice mode decides CAUS-2 as soon as a stream directory is passed, and a test is
decided only once. S1′ is complete, but CAUS-2 is registered to pool S1′ and S2 (runbook open question 7), and S2 is
deferred. So no slice analysis passes `--stream` until S2 is run or dropped; then CAUS-2 is decided on the pooled
streams, or on S1′ alone.

**Watchers:** one reports when A finishes; a **safety deadline at 2026-12-22 13:00 UTC** stops every evaluation and
S1′ still running (all resumable).

## Slice 3b: confirmatory results (decided 2026-12-22 06:20 UTC at the fixed levels)

Analysis: as slice 3a plus the stream-arm evaluation (`stageb-conf-eval-streams`, 456 runs, labelled: 397 rows), with
slices 1 and 3a as prior slices (all their tests carried forward unchanged). Still no stream passed (CAUS-2 waits for
the S2 decision). Frozen code matched. Outputs: [slice-3b/results.json](slice-3b/results.json),
[slice-3b/report.md](slice-3b/report.md), [slice-3b/full-pass-by-arm.json](slice-3b/full-pass-by-arm.json).

| Test (secondary, level 0.0045) | Estimate (full pass, 64 held-out tasks, 21 clusters) | p | Decision |
|---|---|---:|---|
| **RET-1:s1** (L5: S1′'s frozen champion keeps an improvement after adaptation stops) | `s1` − `h0p` **+0.025** (95% CI −0.015 to +0.064); Bayesian check: P(effect > 0) 0.84 | 0.120 | Not rejected. Improvements larger than ≈ 6 points are unlikely (upper 95% bound 0.064); the pre-registered MDE was 0.12–0.18 |
| **CAUS-1:tree** (L4: the evolved tree) | main effect +0.011 (95% CI −0.026 to +0.059); Shapley 0.008 (75% of the total) | 0.620 | Not rejected |
| **CAUS-1:programs** (L4: programs plus hooks) | main effect +0.004 (95% CI −0.023 to +0.034); Shapley 0.003 | 0.796 | Not rejected |
| **CAUS-1:interaction** | +0.028 (95% CI −0.037 to +0.087) | 0.396 | Not rejected |

Full pass on the held-out sides (descriptive):

| Arm | Held-out singles | Held-out composites | HOLDOUT |
|---|---|---|---|
| `h0` | 0.80 (135) | 0.58 (57) | 0.64 (36) |
| `h0p` | 0.79 (180) | 0.55 (76) | 0.69 (48) |
| `s1-noprog` | 0.79 (135) | 0.58 (57) | 0.69 (36) |
| `s1` | 0.79 (135) | 0.63 (57) | 0.69 (36) |

**What slice 3b means.** Neither the evolved tree (four skills and system-prompt text) nor the seed programs plus
hooks measurably change held-out outcomes, alone or together, and the adapted tree's retained gain is small at best
(+2.5 points, upper bound ≈ 6). The only visible difference is descriptive: `s1` on held-out composites (0.63 against
0.55–0.58). Not rejected is not shown to be absent: these tests had MDEs well above the effects seen.

## Slice 3a: confirmatory results (decided 2026-12-22 01:53 UTC at the fixed levels)

Analysis: `evoh lid-eval analyze --confirmatory --slice --slice-name slice-3a` on the seed-arm evaluation
(`stageb-conf-eval`, 1,480 runs), the DEV LID arms (`stageb-conf-bo4`, 240 runs), the slice-1 probe and the
confirmatory labels (probe 13,128 rows; evaluations 1,158 + 105), with slice 1 as the prior slice (its five tests
carried forward unchanged). No stream and no stream-arm evaluation was passed. Frozen code matched (`ba787b87…`);
1,720 runs used, 0 missing outcomes. Content-free outputs: [slice-3a/results.json](slice-3a/results.json),
[slice-3a/report.md](slice-3a/report.md), [slice-3a/full-pass-by-arm.json](slice-3a/full-pass-by-arm.json).

| Test | Level | Estimate | p | Decision |
|---|---:|---|---:|---|
| **LID-1 (gate)** | 0.005 | Arm-stratified AUC of prefix similarity, DEV faults vs DEV raf/logprof: **0.734** (95% CI 0.630 to 0.843); length-only controls 0.49 and 0.50 | 0.0001 | **Holds** (AUC ≥ 0.60): the similarity measure separates in- from out-of-distribution runs, and length does not explain it. The gate opens |
| **C1-NI (Condition 1)** | 0.00375 | `h0p` held-out − DEV (LOTO) prefix similarity **+0.013** (90% CI −0.001 to +0.027); margin −0.043 | 0.000002 | **Holds: Condition 1 holds** (LID-1 and C1-NI): on new tasks the executor's early behaviour is as close to successful DEV runs as on DEV itself |
| **LID-3a (transfer)** | 0.00375 | Neighbour full-pass rate − held-out full pass **−0.073** (95% CI −0.167 to +0.023; held-out tasks do slightly better than their DEV neighbours); the prefix neighbour beats the length-only neighbours | 0.00099 | **Holds**; transfer is not refuted |
| LID-4 (programs plus hooks induce LID) | 0.00375 | Difference in differences +0.001 (95% CI −0.021 to +0.023). `h0p`'s similarity is ≈ 0.047 below `h0`'s on DEV and on held-out tasks alike | 0.466 | **Not supported**: programs plus hooks do not make held-out runs more in-distribution |
| LID-3b (drop = root shift + sub-call error) | 0.00375 | β_A (1 − similarity) +0.59 (p 0.20); β_B (sub-call error) −0.31 (p 0.97); 128 cells, 21 clusters | 0.965 | **Not supported**: sub-call error does not explain the reward drop |
| CG-1 (programs plus hooks narrow the composition gap) | 0.00375 | γ(`h0`) 0.070, γ(`h0p`) 0.030: Δγ **+0.040** (95% CI −0.004 to +0.087); 19 composite clusters | 0.124 | Not rejected (not shown) |
| C2-E (secondary; Condition 2 in natural use) | 0.0045 | `h0p` held-out − DEV natural-use sub-call accuracy +0.070 (90% CI −0.071 to +0.217); only 37 / 38 labelled sub-calls | 0.039 | Not rejected at the fixed level (no drop seen; too few labelled sub-calls) |

Carried forward from slice 1: LID-2 (p 0.887, Condition 2 falsified, micro family materially lower), LID-5 (0.991),
C2-PE, CG-M, CG-M:rule (not rejected).

**Descriptive.** Full pass by arm (hidden tests):

| Arm | DEV singles | DEV composites | HOLDOUT | Held-out singles | Held-out composites |
|---|---|---|---|---|---|
| `stock` | 0.79 (120) | – | – | – | – |
| `h0` | 0.79 (180) | 0.64 (36) | 0.64 (36) | 0.80 (135) | 0.58 (57) |
| `h0p` | 0.83 (240) | 0.69 (48) | 0.69 (48) | 0.79 (180) | 0.55 (76) |
| `h0p-nohooks` | 0.84 (120) | – | – | – | – |
| `h0p-unbounded` | 0.83 (180) | 0.64 (36) | 0.69 (36) | 0.76 (135) | 0.54 (57) |

LID coverage in natural use (`h0p`, held-out): 35% of runs pass work through executor-invoked verified sub-calls (38%
with hooks). Natural-use sub-call accuracy in `h0p`: 0.66 for executor calls, 0.31 for hook calls (hook calls run on
other inputs).

**What slice 3a means.** The executor (the root) generalizes: its behaviour stays in distribution on new tasks
(Condition 1), held-out reward follows DEV-neighbour reward (transfer), and new single tasks are solved as often as DEV
ones (0.79–0.83). The programs' sub-calls do not stay reliable on new tasks (Condition 2, slice 1), but this hardly
matters for outcomes: sub-call error does not explain the reward drop (LID-3b), and programs plus hooks neither make
runs more in-distribution (LID-4) nor clearly narrow the composition gap (CG-1), nor raise full pass much (`h0p` vs
`h0`: +0.04 on DEV, −0.01 on held-out singles). The pre-registered verdict, from the final analysis, will be
**Falsified (micro family)**: LID-1 holds, so the row "either LID-2 family materially lower" applies. Beside it:
Condition 1 holds, transfer holds, LID-4, LID-5 and LID-3b are not supported, and composition is not shown.

## S1′ complete (2026-12-21 18:37 UTC; DEV only; development readout)

All 9 blocks committed (`v0009`), 29 tasks, **$91.71** of the $104 cap ($64.72 in this slice). Over the whole stream:

- Base runs passed 36.4 of 58 (graded). Editors ran on 24 of 29 tasks (on 11 of them both base runs had passed).
  Derived generic trees were valid on 18 tasks; their re-runs passed 26.9 of 36.
- **No program or hooks-policy edit** in any staged tree (every program file and `policies/c11_hooks.json` has one
  version across all 29 tasks): program authoring was not exercised, so the scope is "seed programs plus hooks".
- Programs are used heavily: 180 executor-invoked and 364 hook-invoked program calls over the stream's runs.
- The archive holds 19 entries (4 active, 14 research, 1 retired). The **research champion** `gen:c5d60a225dd4d070`
  (status active) adds to the seed programs and hooks: the skills `exception-contract-fix`,
  `missing-exception-localize` (with a script), `npe-guard-fix` and `profile-perf-regression`, and system-prompt text.
- Blocks 4–9 took ≈ 18 h at parallel 2 (≈ 3 h a block; slower than the earlier blocks because editors ran on most
  tasks).

## Incidents

| When (UTC) | What | Handling |
|---|---|---|
| 2026-12-21 12:56 | The seed-arm evaluation stopped itself on its free-disk floor (`disk_low`, 4 GB) after 799 of 1,480 runs (0 infrastructure errors; resumable). The 16 GB RAM-backed root filesystem was full of **S1′'s kept executor state directories** (`w*.state`, the capture logs that block pruning keeps by design): ≈ 0.5–0.8 GB per committed task, 9.7 GB for 20 tasks. Memory was also tight (30 GB, swap full) | The 20 committed tasks' workspace directories (blocks 1–6, DEV only) were moved to the repo disk under the git-ignored `.evoh-private/ws-overflow/ed1902d1b810-main/` (0700), with symlinks left in place so every path resolves (pruning never follows symlinks). The block in progress and the completed probes' service workspaces (`e846…` from `stageb-s1-probe`, `dff1…` from the HOLDOUT probe; 1.5 GB of held-out content) stayed in RAM, untouched. Root then had 13 GB free; the evaluation resumed at 13:03 under a new supervisor. S1′ never stopped. Before each later S1′ block commit, the same move is repeated if root falls below ≈ 6 GB |

## Deviations

| What | Why |
|---|---|
| The DEV runs of `stock` and `h0p-nohooks` carry the declared id **`stageb-conf-bo4`**, freed when the best-of-4 arm was dropped | An evaluation id is bound to one spec and one output directory, so the arms cannot join `stageb-conf-eval`; the confirmatory analysis accepts only declared ids, and a new id would need a new freeze. The id is a label: the runs are the registered `stock` and `h0p-nohooks` arms. No HOLDOUT task is involved, so no HOLDOUT exposure is used |
| The A′ spec's `manifests` / `pool_manifests` were copied from the seed-arm spec before the first run | The spec builder does not record them (as in slices 1 and 2) |

## Timeline

| Time (UTC) | Event |
|---|---|
| 2026-12-21 00:36 | A′ spec built and dry-run (240 units, `stageb-conf-bo4`, verified) |
| 2026-12-21 00:37 | **T0.** Seed-arm evaluation resumed at parallel 4 (supervisor attempt 1 of this launch) |
| 2026-12-21 00:38 | S1′ resumed (block 4: `gson-fault-f65e7a49f5` still staged; 2 tasks running, 1 queued) |
| 2026-12-21 00:40 | Watchers started (A completion; deadline 2026-12-22 13:00) |
| 2026-12-21 12:56 | Seed-arm evaluation stopped on `disk_low` (799/1,480 runs, $11.53) |
| 2026-12-21 13:02 | S1′'s committed workspace state (8.8 GB, DEV only) moved to `.evoh-private/ws-overflow/` with symlinks; root 13 GB free |
| 2026-12-21 13:03 | Evaluation resumed at parallel 4; S1′ at `v0006`, block 7 (3 staged, 1 running), spend $69.6 |
| 2026-12-21 18:37 | **S1′ complete** (`v0009`, 9 blocks, $91.71). A′ (`stageb-conf-bo4`) launched at parallel 2 (cap $5). Seed-arm evaluation 1,134/1,480 |
| 2026-12-21 18:45 | C's spec built and dry-run: `stageb-conf-eval-streams`, `s1` and `s1-noprog` (S1′'s research champion `gen:c5d60a225dd4d070`, not the fallback) on 64 confirmatory + 12 HOLDOUT tasks, r = 3: 456 units, verified, 0 exposure refusals (HOLDOUT's third and last evaluation id). Waits for the seed-arm evaluation's workers |
| 2026-12-22 00:27 | **Seed-arm evaluation complete** (1,480/1,480 runs, 0 infrastructure errors, $21.01) |
| 2026-12-22 00:30 | C launched at parallel 4 (cap $12); A′ at 192/240 |
| 2026-12-22 00:31 | Seed-arm evaluation labelled (confirmatory, frozen labeller): 1,158 rows; 0 tasks without a reference fix |
| 2026-12-22 01:48 | **A′ complete** (240/240, 0 infrastructure errors, $2.33) |
| 2026-12-22 01:50 | C restarted at parallel 6 (70/456 done; in-flight units re-run); A′ labelled (105 rows) |
| 2026-12-22 01:53 | **Slice 3a analysis**: LID-1, C1-NI and LID-3a hold; LID-4, LID-3b, CG-1 and C2-E not rejected (above) |
| 2026-12-22 06:17 | **C complete** (456/456, 0 infrastructure errors, $7.02) |
| 2026-12-22 06:20 | C labelled (397 rows); **slice 3b analysis**: RET-1:s1 and CAUS-1 (3 tests) not rejected |

Correction: the coordinator's message after slice 3a gave the running total as "about $186"; it was $224.38 then
($138.56 + $18.77 + $2.33 + $64.72), and is $231.40 after C.
| 2026-12-22 11:26 | **Operator: S2 dropped** (RET-1:s2 not computed; CAUS-2 on S1′ alone). Slice 4 (`--stream s1p`, slices 1, 3a, 3b carried): **CAUS-2** shown − omitted −0.115 (95% CI −0.300 to +0.071; 62 decisions, 22 tasks), p 0.224, not rejected. Outputs: [slice-4/](slice-4/) |
| 2026-12-22 11:27 | **Final analysis** (all slices carried): verdict **Falsified (Condition 2, micro family)**; LID-1, C1-NI, LID-3a hold; no secondary test rejected. [final.md](final.md) |
