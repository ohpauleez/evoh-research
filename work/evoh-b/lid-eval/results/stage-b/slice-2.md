# Stage B, slice 2 (2026-12-20): the seed-arm evaluation, S1′ block 3 and an exploratory HOLDOUT probe

**Status:** complete (3-hour window, 19:52–22:54 UTC; **$16.39**: S1′ $13.93, seed-arm evaluation $2.24, HOLDOUT probe $0.22). Previous slice: [slice-1.md](slice-1.md). Records:
[../../pre-stage-b-decisions.md](../../pre-stage-b-decisions.md), [../../stage-b-runbook.md](../../stage-b-runbook.md).

## Operator decisions (2026-12-20)

| Topic | Decision |
|---|---|
| Focus | Mostly the executor-run primary tests (option 2), the evolution streams (option 3) and dropping parts (option 4); plus the small exploratory HOLDOUT probe (option 1) |
| **Dropped** (allowed by the staged schedule: registered parts may be dropped, never redesigned) | **Best-of-4, prep and the paused recursion arms** (`stageb-bo4`, `stageb-prep`, `stageb-rec`; not implemented): RET-2 is not computed and PROC-1 is reported from the stream states only (descriptive). **The `stock` and `h0p-nohooks` arms** of the seed-arm evaluation (descriptive only): the `h0p` − `h0p-nohooks` hooks note is not computed, and LID-1's arm-stratified AUC covers `h0`, `h0p` and `h0p-unbounded` |
| Kept | HOLDOUT in the seed-arm evaluation (RET-1 by set; the only held-out tasks from DEV's generator); S2 and F′ (not run in this slice) |
| Slot split | Seed-arm evaluation at parallel 4; S1′ at parallel 2 (6 executors) |

The frozen analysis spec is unchanged; dropped arms and ids are simply never run, and the analysis reports the tests
that need them as not run.

## Tracks

| Track | Content | Cap | Notes |
|---|---|---:|---|
| Seed-arm evaluation `stageb-conf-eval` | 148 tasks (60 DEV reference, 12 DEV composites, 12 HOLDOUT, the 64-task confirmatory panel) × `h0` r = 3, `h0p` r = 4, `h0p-unbounded` r = 3 = **1,480 runs**, purpose confirmatory; output `.evoh-private/stage-b/eval` | $30 | ≈ 13 h in all at parallel 6, so it continues in later slices; no test is decided until it is complete. Dry run: 0 exposure refusals, analysis code verified against the freeze |
| S1′ blocks 3–4 | Block 3: `gson-fault-aee8cda558`, `gson-raf-4e65e6ab36`, `gson-2bc8b5ea5b`, `gson-fault-4a3a8e2586` (`--max-blocks 3`); block 4 when it finished (`--max-blocks 4`); parallel 2 | $30 (stream total) | Re-launching `--detach` on a COMPLETE stream exits by design; S1′ resumed from its saved state in a foreground run (same definition and settings digest `5efb8d81…`) |
| **Exploratory** HOLDOUT probe `stageb-x-holdout-probe` | the 12 HOLDOUT tasks (DEV's generator; 6 real bugs, 6 synthetic faults), hidden-test inputs, both localities, r = 2: 384 units | $1 | **Exploratory, not confirmatory** (added after slice 1's results): separates generator shift from task novelty for the Condition-2 drop. Uses one of the 3 evaluation ids allowed per HOLDOUT group (with `stageb-conf-eval` and, later, `stageb-conf-eval-streams`) |

The evaluation and probe specs were written by the spec builders, then given their routing manifests by hand
(`manifests`: the DEV-composites addendum; `pool_manifests`: the main and probe-only pool manifests) before their first
run, as in slice 1 (the builders do not record them).

## Exploratory HOLDOUT probe: generator or novelty? (complete 20:10 UTC, $0.22)

**Exploratory, added after slice 1's results; it changes no confirmatory decision.** 384 units (228 completed, 156
skipped by design, 0 infrastructure errors), labelled by the frozen labeller (272 rows; 0 tasks without a reference
fix). The confirmatory analysis refuses an undeclared probe id, so the frozen analysis was run in-process with
`stageb-x-holdout-probe` added to the declared ids **in memory only** (the spec file and its hash unchanged), beside
`stageb-s1-probe`; output in `.evoh-private/stage-b/analysis-x-holdout/`. LID-2 (p 0.887), LID-5, CG-M and C2-PE came
out identical to slice 1 (`lid2.include_holdout` is false), so HOLDOUT enters only the pre-registered descriptive
same-generator stratum. Content-free numbers: [slice-2/x-holdout-probe.json](slice-2/x-holdout-probe.json).

Sub-call accuracy, bounded inputs, hidden-test logs (raw; the stratum line is the frozen standardized estimate):

| Side | Micro (kernel-checked) | of which triage / decode | Fault site | Fault site: true site listed / not listed (share listed) |
|---|---|---|---|---|
| DEV singles (40 fault tasks; Kimi K3) | 0.719 (424) | 0.560 / 0.953 | 0.595 (252) | 0.93 / 0.35 (43%) |
| HOLDOUT synthetic faults (6 tasks; Kimi K3, held out) | **0.833** (72) | 0.714 / 1.000 | **0.119** (42) | – / 0.12 (0%) |
| HOLDOUT real bugs (6 tasks) | 0.692 (52) | 0.385 / 1.000 | 0.885 (26) | 1.00 / 0.63 (69%) |
| Held-out singles (85 tasks; gemini-4-neon) | 0.526 (906) | 0.303 / 0.902 | 0.507 (568) | 0.89 / 0.26 (39%) |
| **Same-generator stratum** (HOLDOUT faults − DEV, standardized) | **+0.110** (90% CI −0.143 to +0.304) | | **−0.228** (−0.409 to −0.007) | |

Reading (6 tasks per HOLDOUT side, so wide intervals; exploratory):

- **Micro family: the drop looks mostly like a generator shift.** Held-out faults from DEV's own generator show no drop
  (+0.11), and real bugs are close to DEV (0.69 against 0.72). The 0.19 confirmatory drop sits in the gemini-generated
  held-out tasks, mainly in triage's checks (0.30). Triage on real bugs is also low (0.385, 26 sub-calls), so novelty
  may still play a part there.
- **Fault-site family: accuracy is set by whether the true site is among the listed options.** When it is listed, the
  model is right 89–100% of the time on every side. When it is not, it must answer NONE, and it rarely does (12–35%,
  63% on real bugs). On the 6 HOLDOUT synthetic faults the true site is never listed, so their accuracy is just the
  NONE rate. The confirmatory semantic estimate is standardized for this (truth class is a stratum), and the
  within-class drops are small (listed −0.03, not listed −0.09). The fault-site sub-task's weakness is NONE-reluctance,
  not a held-out collapse.
- Same change on HOLDOUT (descriptive): 44 labelled, 4 YES; the model never says YES (TPR 0, TNR 1), balanced accuracy
  0.50 against the rule's 0.75.

## S1′ block 3 (DEV only; development readout; committed 21:09 UTC, `v0003`)

75 minutes, about $6.0 (stream total about $19.1 of the $30 slice cap). Hidden outcomes:

| Task | Cost | Base runs | Editor candidates | Interventions (ablations) | Derived generic tree, re-execution | Program calls (executor / hook) |
|---|---:|---|---|---|---|---|
| `gson-fault-aee8cda558` | $0.33 | 2/2 | not run (both base runs passed) | – | – | 1 / 0 |
| `gson-raf-4e65e6ab36` | $4.58 | 0/2 | 0/3 (`agg1`, `dom1`, `inv1`) | 0/10 | valid, 0/2 | 6 / 11 |
| `gson-2bc8b5ea5b` | $0.38 | 2/2 | not run | – | – | 1 / 0 |
| `gson-fault-4a3a8e2586` | $0.74 | 2/2 | not run | – | – | 0 / 4 |

- Three of the four tasks were solved by both base runs, so the editors ran only on `raf-4e65e6ab36` ($3.42 of
  editor spend), where nothing passed: the base runs, the 3 candidates, the 10 ablation runs and the derived tree's 2
  re-runs.
- Still **no program or hooks-policy edit**: every program file and `policies/c11_hooks.json` has exactly one version
  across all staged trees of blocks 1–3.
- The archive now holds 5 entries (3 active, 1 retired, 1 research).

## Batch summary

| Track | Done in the window | Spend | Left |
|---|---|---:|---|
| Seed-arm evaluation `stageb-conf-eval` | **146 of 1,480 runs** (`h0` 46, `h0p` 55, `h0p-unbounded` 45), all completed, 0 infrastructure errors; stopped by the watcher at 22:53 (SIGTERM, escalated to SIGKILL of the process group; the in-flight units re-run on resume) | $2.24 booked ($2.15 settled) | 1,334 runs: at the measured ≈ 12 runs per worker-hour, **≈ 18 h at parallel 6** (≈ 27 h at 4); ≈ $0.015 a run, so ≈ $20 more (the $30 cap holds) |
| S1′ | Block 3 committed (`v0003`); block 4 interrupted at 22:53–22:54 (the watcher's SIGTERM, then the run's own `timeout`): `gson-fault-f65e7a49f5` staged and kept, 2 tasks lost mid-run, 1 never started | $13.93 (block 3 ≈ $6.0; block 4 ≈ $7.9, of which ≈ $4.9 is lost work) | 20 of 29 tasks (block 4's other 3, blocks 5–9): ≈ $49 and ≈ 10–14 h at parallel 2 |
| Exploratory HOLDOUT probe | complete | $0.22 | – |

Block 4's staged task (development readout): `gson-fault-f65e7a49f5`, $2.98, base runs 2/2, yet the editors ran (as on
`835016b932` in slice 1): 4/4 candidates passed, ablations 10/10, derived tree valid with re-execution 2/2; program
calls 12 executor / 14 hook.

**No confirmatory test was decided in this slice:** the seed-arm evaluation is incomplete, and slice mode decides only
tests whose inputs are complete. The exploratory HOLDOUT probe changes no decision.

### Running totals

| | Spend |
|---|---:|
| Before Stage B (Stage A, A′, pilot B, pre-Stage-B round) | $104.03 |
| Slice 1 | $18.14 |
| Slice 2 | $16.39 |
| **Total** | **$138.56** (of $500) |

Projected cost of everything still registered and not dropped, at the measured rates: seed-arm evaluation ≈ $20,
S1′ ≈ $49, S2 ≈ $45–50, F′ ≈ $40–58, the stream-arm evaluation (`s1`, `s2`, `s1-noprog`, `s1-lessons`) ≈ $25–30, the
realism probe ≈ $8: **≈ $190–215, total ≈ $330–355**. Compute is the binding limit: about 320 worker-hours, **≈ 54 h of
wall time at 6 workers** (the two evaluations ≈ 250 worker-hours of it).

### What depends on what

- **LID-1 (the gate), C1-NI, LID-3a, LID-4, LID-3b and CG-1**, and the secondary **C2-E** (Condition 2 in natural
  use, from `h0p`'s program calls), need only the seed-arm evaluation (with slice 1's probe). Completing it (≈ 18 h at
  6 workers) decides Condition 1 and whether programs induce LID.
- **RET-1 and CAUS-1** need the streams' champions (`s1`, `s1-noprog`, `s2`) in the stream-arm evaluation, so the
  streams must finish first. **CAUS-2** needs complete S1′ and S2. PROC-1 (now descriptive) needs F′. The fourth stream
  arm, `s1-lessons` (the lessons visibility arm), enters no registered test; it is 444 of the stream-arm evaluation's
  1,776 runs.

Where the hypotheses stand and the minimal remaining plan: [after-slice-2-plan.md](after-slice-2-plan.md).

### Issues found

- `evoh runs status` reports S1′ as `complete`: the COMPLETE marker of slice 1's supervised run stays in place when the
  stream is resumed in the foreground, so the status lags the heartbeat (`interrupted`, block-003). Foreground resumes
  work; read S1′'s heartbeat and `state/CURRENT`, not `runs status`, until this is fixed.
- A fixed-length window cuts S1′ mid-block, and the interrupted tasks' work is lost (≈ $4.9 here). In later windows,
  start a new S1′ block only when it can finish (≈ 75–110 min for a block of 4).

## Deviations

| What | Why |
|---|---|
| The exploratory HOLDOUT probe was analysed with its id added to the declared probe ids in memory only | The confirmatory analysis refuses undeclared ids; the spec file and its hash are unchanged, and the run is exploratory (above) |
| **Coordinator error:** the advice for the drop of `stock` and `h0p-nohooks` said no primary test loses an arm it needs. Under the frozen code, LID-1, C1-NI, LID-3a, LID-4 and LID-3b list all five LID arms as inputs (`staging.test_inputs`), so with the two arms never run, no slice can decide them; only the final analysis would compute them, on three arms | Found while preparing the next-batch analysis. Proposed fix within the rules: run the two arms on the 60 DEV tasks only (240 runs, ≈ $2.6) under a freed declared id; see [after-slice-2-plan.md](after-slice-2-plan.md) §3. Operator decision pending |

## Timeline

| Time (UTC) | Event |
|---|---|
| 2026-12-20 19:52 | **T0.** HOLDOUT probe (parallel 2) and the seed-arm evaluation (parallel 4) launched detached |
| 2026-12-20 19:54 | S1′ resumed for block 3 (foreground run; heartbeat shows block-002 running) |
| 2026-12-20 20:10 | Exploratory HOLDOUT probe complete (384 units, $0.22, 0 infrastructure errors); labelled (272 rows) and analysed (above) |
| 2026-12-20 20:17 | Evaluation: 23 runs complete in 25 min at parallel 4 (≈ 55 an hour, ≈ $0.010 a run: the whole 1,480 ≈ $15, ≈ 18 h at parallel 6). S1′ block 3: 2 tasks running, 1 staged, 1 queued; stream spend $14.47 |
| 2026-12-20 21:09 | S1′ block 3 committed (`v0003`) |
| 2026-12-20 21:12 | S1′ resumed for block 4 (`--max-blocks 4`; same definition and settings digest; `gson-fault-f65e7a49f5`, `gson-raf-342d60015f`, `gson-fault-ae5bfb19ff`, `gson-raf-392cc65ff3`); the 22:52 watcher stops it if still running |
| 2026-12-20 22:53 | Watcher: the evaluation stopped (146 runs complete; SIGKILL escalation of the process group) |
| 2026-12-20 22:54 | S1′ interrupted in block 4 (the watcher's SIGTERM at 22:53, then `timeout`, exit 124; `v0003`; `gson-fault-f65e7a49f5` staged); stream spend $26.99. No executor processes left |
