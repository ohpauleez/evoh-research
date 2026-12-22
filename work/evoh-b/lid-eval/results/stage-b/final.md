# Stage B final report: the LID evaluation of evoh-b (2026-12-22)

**Verdict (pre-registered, final analysis): Falsified: sub-calls are less reliable on new inputs (Condition 2 fails
in probe mode: micro family).** Scope: seed programs plus hooks (program authoring was not exercised).

Final analysis: `evoh lid-eval analyze --confirmatory` (no `--slice`) on every Stage B input, with slices 1, 3a, 3b
and 4 carried forward unchanged; frozen analysis code matched (`ba787b87…`). Content-free outputs:
[final/results.json](final/results.json), [final/report.md](final/report.md). Slices: [slice-1.md](slice-1.md),
[slice-2.md](slice-2.md), [slice-3.md](slice-3.md) (3a, 3b), [slice-4/](slice-4/) (CAUS-2); the plan behind the last
batch: [after-slice-2-plan.md](after-slice-2-plan.md).

## 1. Every confirmatory test

Primary family (LID-1 gate at 0.005, then weighted Holm at 0.045; FWER ≤ 0.05). Each test was decided once, in the
first slice whose inputs were complete, at its fixed level; the final procedure added no rejection.

| Test | Claim | Estimate | p | p (final procedure) | Result |
|---|---|---|---:|---:|---|
| LID-1 (gate) | The similarity measure separates in- from out-of-distribution runs | AUC 0.734 (95% CI 0.630 to 0.843); length-only controls 0.49 / 0.50 | 0.0001 | 0.001 | **Holds** |
| C1-NI | Condition 1: the executor stays in distribution on new tasks | held-out − DEV prefix similarity +0.013 (90% CI −0.001 to +0.027); margin 0.043 | 0.000002 | 0.00002 | **Holds** |
| LID-3a | Transfer: held-out reward follows DEV-neighbour reward | drop −0.073 (95% CI −0.167 to +0.023); beats length-only neighbours | 0.00099 | 0.009 | **Holds** |
| LID-2 | Condition 2: sub-calls stay reliable on new tasks | micro −0.193 (95% CI −0.328 to −0.040), **materially lower**; fault site −0.077 (inconclusive; below always-NONE on held-out) | 0.887 | 1 | **Not supported; Condition 2 falsified** |
| LID-4 | Programs plus hooks induce LID | difference in differences +0.001 (95% CI −0.021 to +0.023) | 0.466 | 1 | Not supported |
| LID-5 | Locality is the active ingredient | bounded − whole-file −0.023; whole-file better by 0.27 on fault-site questions | 0.991 | 1 | Not supported (the reverse holds) |
| LID-3b | The drop decomposes into root shift and sub-call error | β_A +0.59 (p 0.20), β_B −0.31 (p 0.97) | 0.965 | 1 | Not supported |
| CG-1 | Programs plus hooks narrow the composition gap | γ(`h0`) 0.070, γ(`h0p`) 0.030: Δγ +0.040 (95% CI −0.004 to +0.087) | 0.124 | 1 | Not shown |

Secondary family (Holm across 11 at 0.05; none rejected):

| Test | Claim | Estimate | p | p (Holm) |
|---|---|---|---:|---:|
| RET-1:s1 | L5: S1′'s frozen champion keeps an improvement on held-out tasks | `s1` − `h0p` full pass +0.025 (95% CI −0.015 to +0.064) | 0.120 | 0.961 |
| RET-1:s2 | L5 replication | not computed (S2 dropped) | – | 1 |
| RET-2 | `s1` vs equal-budget best-of-4 | not computed (arm dropped) | – | 1 |
| CAUS-1:tree | L4: the evolved tree causes better outcomes | +0.011 (95% CI −0.026 to +0.059) | 0.620 | 1 |
| CAUS-1:programs | L4: programs plus hooks cause better outcomes | +0.004 (95% CI −0.023 to +0.034) | 0.796 | 1 |
| CAUS-1:interaction | | +0.028 (95% CI −0.037 to +0.087) | 0.396 | 1 |
| CAUS-2 | L4: showing lessons to editors helps | shown − omitted −0.115 (95% CI −0.300 to +0.071); 62 logged decisions, 22 tasks (S1′ only) | 0.224 | 1 |
| C2-E | Condition 2 in natural use | held-out − DEV +0.070 (90% CI −0.071 to +0.217); 37 / 38 labelled sub-calls | 0.039 | 0.353 |
| C2-PE | Program-level effectiveness on new tasks | −0.024 | 0.0055 | 0.061 |
| CG-M | The semantic decomposition holds on compositions | composite − constituents −0.008 (margin 0.10) | 0.0088 | 0.088 |
| CG-M:rule | The LM's grouping beats the rule's | ARI +0.044 | 0.225 | 1 |

## 2. What the evaluation found

**LID in evoh-b is falsified, on Condition 2, while Condition 1 and transfer hold.**

1. **The root generalizes.** The executor's early behaviour on new tasks is as close to successful DEV runs as on DEV
   itself (Condition 1), and held-out reward follows DEV-neighbour reward (transfer). New single tasks are solved as
   often as DEV ones (full pass 0.79–0.83 in every arm).
2. **The sub-calls do not.** The programs' sub-calls on kernel-checked questions drop from 0.72 (DEV) to 0.51 on the
   held-out tasks, mostly in triage. The fault-site sub-task is weak everywhere: the model finds a listed true site
   (89–100%) but seldom answers NONE when the site is not listed.
3. **The sub-call failure barely touches outcomes.** Sub-call error does not explain the reward drop (LID-3b),
   programs plus hooks neither make runs more in-distribution (LID-4) nor measurably change outcomes (CAUS-1, CG-1;
   `h0p` − `h0` full pass +0.04 on DEV, −0.01 on held-out singles), and only about a third of held-out runs pass work
   through verified sub-calls at all (coverage 0.35).
4. **Locality is not the mechanism.** Whole-file inputs give better sub-calls than bounded slices (LID-5 reversed).
5. **Composition is not where it breaks.** Held-out composites score like their own constituents (micro −0.01, fault
   site −0.03; CG-M −0.008), but neither the mechanism-level (CG-M) nor the outcome-level (CG-1) composition claim is
   shown at its level.
6. **Evolution adds little.** S1′ evolved skills and system-prompt text, never a program. Its champion keeps at most a
   small gain on held-out tasks (+0.025; gains above ≈ 6 points are unlikely), and neither the tree, the programs,
   their interaction nor the lessons shown to editors have a measurable causal effect.

## 3. Caveats

- **Generator shift.** The DEV faults were generated by Kimi K3, the held-out faults by gemini-4-neon (pre-registered
  limitation). An exploratory probe of the 12 HOLDOUT tasks (DEV's generator; slice 2) found **no micro-family drop
  on new faults from DEV's generator** (+0.11, 90% CI −0.14 to +0.30; 6 tasks): the Condition-2 failure is most
  likely a failure across a shift in how faults are written, not on novelty as such. The verdict stands as
  pre-registered; this reading is exploratory.
- **Scope.** Seed programs plus hooks: no editor wrote or edited a program in S1′ (29 tasks), so program authoring
  was not exercised.
- **Power.** RET-1 (MDE 0.12–0.18), LID-3b, CG-1 and CAUS-1 could show only large effects; "not shown" is not
  "absent". Intervals are given for every estimate.
- **Dropped parts** (operator decisions; registered parts may be dropped, never redesigned): best-of-4, prep and the
  paused recursion (RET-2; PROC-1 not computed); the held-out runs of `stock` and `h0p-nohooks` (the hooks note); the
  `s1-lessons` arm; the stream arms' DEV runs; F′; the realism probe; S2 (RET-1:s2; CAUS-2 on S1′ alone).
- **Deviations** (each recorded in its slice file): CAUS-2 was decided early in slice 1's first analysis run, seen,
  and re-run without the stream (slice 1); the slice-2 drop of `stock` and `h0p-nohooks` blocked the five
  similarity-based tests under the frozen inputs list and was repaired by running the two arms on the 60 DEV tasks
  under the freed id `stageb-conf-bo4` (slice 3); the spec builders' missing routing manifests were added by hand
  before every first run; the exploratory HOLDOUT probe was analysed with its id declared in memory only; a
  disk-low stop of the seed-arm evaluation (slice 3) lost no data.

## 4. Spend and records

| | Spend |
|---|---:|
| Before Stage B (Stage A, A′, pilot B, pre-Stage-B round) | $104.03 |
| Stage B slice 1 (probe, S1′ blocks 1–2) | $18.14 |
| Slice 2 (evaluation start, S1′ block 3, HOLDOUT probe) | $16.39 |
| Slice 3 (seed-arm evaluation, DEV LID arms, S1′ blocks 4–9, stream-arm evaluation) | $92.84 |
| **Total** | **$231.40** (of $500) |

**Data kept (2026-12-22):** only the tasks, for future testing and evaluation: the sealed pools and the DEV
composites (publicly re-sealed: host paths in bundle metadata replaced by logical roots, task content
unchanged; [`../../assignment/public-reseal-2026-12-22.json`](../../assignment/public-reseal-2026-12-22.json)),
their manifests and the exposure log. The result data (evaluation and probe rows, labels, analysis inputs, run
directories, the streams' records) were deleted after this report; the content-free summaries in this directory
stay. See [`../../../DATA.md`](../../../DATA.md).