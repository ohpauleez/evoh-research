# Stage B, slice 1 (2026-12-20): the confirmatory probe and S1′ blocks 1–2

**Status:** complete (2026-12-20; $18.14: S1′ $13.06, probe $5.08). Plan: the 4-hour first slice agreed with the operator on 2026-12-20 (records:
[../../pre-stage-b-decisions.md](../../pre-stage-b-decisions.md), [../../stage-b-runbook.md](../../stage-b-runbook.md)).
This file holds the slice's content-free results when it ends.

## Operator decisions for the staged Stage B (2026-12-20)

| Topic | Decision |
|---|---|
| Adjustments after a slice | Remaining parts may be run as registered, reordered or dropped, never redesigned |
| LID-1 gate | Gates only the tests that use trajectory similarity (C1-NI, LID-3a, LID-4, LID-3b); LID-2, LID-5, CG-1, CG-M, C2-E and C2-PE are not gated by it |
| Test levels per slice | A slice's confirmatory tests are decided at fixed worst-case levels of the selected weighted Holm (LID-2 0.025; other primary tests 0.05/12; secondary α/11); the final Holm with all tests can add rejections, never withdraw one |
| Stream in slice 1 | S1′'s first two blocks (tasks 1–4), `--warmup-blocks 2`, `--max-blocks 2`, parallel 2, cap $16 |
| Probe task set | 195 tasks: the 60 DEV reference tasks, the 12 DEV composites, the 64-task confirmatory panel, the 59-task probe-only panel (HOLDOUT not probed: the selected design does not use it); all 60 DEV tasks kept (no trim) |
| Persistence | Confirmatory private outputs under `.evoh-private/slice1/` (the operator committed the `.gitignore` rule, `e40ffff`); the probe-only panel extracted to `/tmp` |

Slice 1 repeats no confirmatory evaluation (none had run). The probe's DEV side repeats the re-qualification probe's
measurement by design (DEV and held-out interleaved in one confirmatory run, against provider drift); S1′'s tasks
were streamed before only on older code.

## Tracks

| Track | Content | Cap | Expected |
|---|---|---:|---|
| S: S1′ blocks 1–2 | `streams/s1p`, the 29-task list, stops after block 2 (`gson-fault-6294a2d4a6`, `gson-fault-835016b932`; `gson-56283e3343`, `gson-fault-672a05c613`) | $16 | ≈ $10.5, ≈ 3.2 h |
| P: confirmatory probe `stageb-s1-probe` | 195 tasks, hidden-test inputs, both localities with equal deadlines, r = 2 (triage r = 4 on composites and their constituents), purpose confirmatory | $8 | ≈ $4–5, ≈ 3–3.5 h at parallel 5 |

## Timeline

| Time (UTC) | Event |
|---|---|
| 2026-12-20 13:54 | S1′ launched (epoch `epoch:59339914119c935a`, start tree H0p) |
| 2026-12-20 13:55 | Probe-only panel extracted to `${TMP_ROOT}/probe-pool` (manifest, archive, addendum, rows and digests verified); `.evoh-private/slice1/` created (0700) |
| 2026-12-20 15:xx | Pre-freeze changes (prereg §2, §5, §8, §10, §11; analysis code): the staged schedule; LID-1 gates only C1-NI, LID-3a, LID-4 and LID-3b; error control restored to ≤ 0.05 across all eight primary tests (operator decision): LID-1 at 0.005, the other seven share 0.045 by weighted Holm (slice levels LID-2 0.0225, other primary tests 0.00375), LID-1's share passes to the four gated tests when it holds (simulated FWER 0.031–0.050); the re-qualification thresholds adopted (digest `439bb10d…`); spec: LID-2 weight 6, the probe-only panel on LID-2's held-out side, scope "seed programs plus hooks", declared ids (`stageb-s1-probe`, `stageb-conf-probe-public`, `stageb-conf-eval`, `stageb-conf-eval-streams`, `stageb-bo4`, `stageb-prep`, `stageb-rec`). 140 LID tests passed |
| 2026-12-20 16:00 | **Freeze:** `protocol/freeze.json`, analysis hash `ba787b8799a55fa232768746bebe9061dfa04f3be9adf1c544927c18a54a4a88` |
| 2026-12-20 16:01 | S1′ block 1 committed (`6294a2d4a6`: base 0/2, $3.56; `835016b932`: base 2/2, $2.89; $6.45 settled). **Probe `stageb-s1-probe` launched**: 195 tasks (60 DEV reference, 12 DEV composites, 64 confirmatory, 59 probe-only), 7,300 units, cap $8, parallel 5, output `.evoh-private/stage-b/probe-s1`; dry run: 0 exposure refusals, analysis code verified against the freeze |
| 2026-12-20 16:13 | S1′ complete (2 blocks, $13.06, `v0002`) |
| 2026-12-20 19:12 | Probe complete (7,300 units, $5.08, 0 infrastructure errors) |
| 2026-12-20 19:2x | Confirmatory labels (13,128 rows; fault site 5,700, same change 1,384, decompositions 1,400; 0 tasks without a reference fix); slice-1 analysis; results copied to `slice-1/` |

## Confirmatory results (slice 1; decided at the fixed levels; the confirmatory panel and the probe-only panel)

Analysis: `evoh lid-eval analyze --confirmatory --slice --slice-name slice-1` on `stageb-s1-probe` with its
confirmatory labels (13,128 content-free rows); frozen code matched (`ba787b87…`). Content-free outputs:
[slice-1/results.json](slice-1/results.json), [slice-1/report.md](slice-1/report.md). The probe ran 7,300 units
(4,364 completed, 20 abstained, 2,916 skipped by design, 0 infrastructure errors).

| Test | Level | Estimate | p | Decision |
|---|---:|---|---:|---|
| **LID-2 (Condition 2)** | 0.0225 | micro family: held-out 0.507 vs DEV 0.719, **−0.193** (95% CI −0.328 to −0.040), **materially lower**; semantic (fault-site) family: −0.077 (95% CI −0.208 to +0.057) | 0.887 | **Not supported; Condition 2 falsified** by the pre-registered "materially lower" rule (micro family). Level condition (semantic): the model beats the rule baseline (+0.354, p < 0.001) but **not** always-NONE (−0.089, p 0.79), so it fails |
| **LID-5 (locality)** | 0.00375 | bounded − whole-file **−0.023** (held-out, 64 tasks, 21 clusters) | 0.991 | **Not supported.** Reverse direction (descriptive): whole-file is better by 0.023 overall (95% CI 0.007 to 0.040) and by **0.269 on the fault-site questions** (0.175 to 0.363); micro +0.009 (−0.001 to 0.022). Equal deadlines; the three refusal sensitivities give the same result |
| CG-M (secondary) | 0.0045 | composite − single per-constituent fault-site recall −0.0075 (lower bound −0.066; margin 0.10; 50 composite clusters) | 0.0088 | Not rejected at the fixed level (it would be at nominal α); no sign of composition loss |
| CG-M:rule (secondary) | 0.0045 | adjusted Rand index of defects, LM − rule +0.044 | 0.225 | Not rejected: the sub-model's grouping is not better than the rule's |
| C2-PE (secondary) | 0.0045 | program-level effectiveness held-out − DEV −0.024 (0.894 vs 0.933) | 0.0055 | Not rejected at the fixed level (just above it) |

**Where the Condition-2 drop is.** In the micro family it sits in `triage_build_log`'s checks (DEV 0.560 → held-out
0.294; `decode_diagnostic` 0.953 → 0.890). Composition itself costs little: held-out composites against their own
constituents −0.011 (micro) and −0.032 (fault site); held-out singles (0.53 micro) are already far below DEV (0.72).
So the loss comes with **new tasks**, not with new combinations. Determinable shares are equal (DEV 0.98, held-out
0.97); the worst case (every undeterminable held-out item wrong) is −0.215.

**Fault-site questions.** The true site is listed for 43% (DEV) and 41% (held-out) of the questions, so NONE is right
59% of the time on held-out; the model answers NONE only 14% of the time (DEV 20%), so always-NONE (0.594) beats it
(0.507). It beats the rule baseline by about 0.35 on both splits.

**Limitation that matters for the reading.** The DEV faults were generated by Kimi K3 and the held-out faults by
gemini-4-neon (pre-registered limitation). HOLDOUT (Kimi-generated, held-out) is not in this design, so this slice
cannot separate a generator shift from task novelty.

**Not yet run** (later slices): LID-1, C1-NI, LID-3a, LID-4, LID-3b, CG-1 (executor runs), RET-1, RET-2, CAUS-1,
CAUS-2, C2-E (streams and their arms).

## What slice 1 means for the key hypotheses

- **Condition 2 of LID does not hold in evoh-b's adaptation.** The programs' sub-calls are less reliable on new tasks
  than on the tasks they were built on (a 0.19 drop on kernel-checked questions), and the semantic fault-site
  sub-task is not reliable even on DEV (below always-NONE on held-out). Without training, the frozen model's small
  sub-calls do not stay "in distribution" on new tasks; the drop is not caused by composition.
- **Locality is not the active ingredient.** Bounded slices do not protect sub-calls; whole-file context helps,
  strongly for the semantic question.
- **Decomposition generalizes to compositions as well as single tasks do** (CG-M: no loss, not decided at its fixed
  level), but the sub-model's grouping adds nothing over the deterministic rule.

## S1′ blocks 1–2 (DEV only; development readout, 2026-12-20 16:13)

Completed in 2 h 19 min, $13.06 (cap $16), state `v0002`, 2 blocks committed; the archive holds 4 entries (3 active,
1 retired). Hidden outcomes on the DEV tasks (Stage A's S1 on the same tasks, old code, in brackets):

| Task | Cost | Base runs | Editor candidates | Leave-one-out / add-one | Derived generic tree, re-execution | Program calls (executor / hook) |
|---|---:|---|---|---|---|---|
| `gson-fault-6294a2d4a6` | $3.56 | 0/2 [1/2] | 4/4 [4/4] | 9/10, 4/8 | not valid (no re-execution) [none] | 14 / 18 |
| `gson-fault-835016b932` | $2.89 | 2/2 [2/2] | 4/4 [editors not run] | 10/10 | valid, 2/2 [none] | 18 / 4 |
| `gson-56283e3343` | $2.67 | 0/2 [0/2] | 1/4 [4/4] | 0/10 | valid, 1/2 [2/2] | 20 / 2 |
| `gson-fault-672a05c613` | $3.93 | 1/2 [1/2] | 3/3 [3/3] | 9/10, 4/8 | valid, 2/2 [1/2] | 14 / 6 |

- About $3.3 per task and about 35 minutes per task at parallel 2 (Stage A's S1 took 3.2 hours for these blocks).
- Programs are used heavily inside the stream: 66 executor-invoked and 30 hook-invoked program calls over the 4
  tasks' runs (Stage A's S1: none recorded on these tasks).
- No editor wrote or edited a program or the hooks policy (about 12 editor sessions).
- Editors ran on `835016b932` although both base runs passed (Stage A's S1 skipped them there).

## Deviations

| What | Why |
|---|---|
| The first slice analysis was run with `--stream streams/s1p` (for the stream readout); slice mode treated the stream input as complete and decided **CAUS-2** on 2 of S1′'s blocks (p 0.570, not rejected). The analysis was re-run without the stream; CAUS-2 stays "not yet run" and will be decided on its registered inputs (complete S1′ and S2). The interim value was seen by the coordinator; CAUS-2's design is fixed and cannot change | Coordinator error, and a weakness of the slice-mode completeness check for streams (it does not require a stream to have run all its planned blocks). Until fixed by a demonstrated bug fix with a new freeze record, slice analyses pass streams only when complete |
| The probe spec's `manifests` (the DEV-composites addendum) and `pool_manifests` (the main and probe-only pool manifests) were added to `spec.json` by hand before the first run | `evoh eval probe spec` used the `--manifest`/`--pool-manifest` flags to select tasks but did not record them, so the run's routing refused the DEV composites and the probe-only singles (the runbook had marked this unverified). Both keys are part of the probe spec format; no code changed after the freeze |
