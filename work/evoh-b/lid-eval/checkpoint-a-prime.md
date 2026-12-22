# Stage A′ checkpoint (2026-12-19)

**Status:** Stage A′ is complete; Stage B has not started and waits for the operator. **Spend:** $14.62 of the $29.78
left from the first $100 (log: [stage-a-prime-log.md](stage-a-prime-log.md)). **Renderer output:**
[checkpoint-a-prime/checkpoint.md](checkpoint-a-prime/checkpoint.md) (feasibility and variance only; no arm contrast or
effect estimate was computed). **Plan:** [pre-stage-b-plan.md](pre-stage-b-plan.md) §4 and §6.

All runs used the new stream epoch `epoch:1b355298b11393c0` (A′3 and A′4; the probe runs differ only in the roles
their identity lists, with the same harness, plugin and OpenCode digests). Infrastructure failures: 1 of 2,329.

## Go criteria

| Criterion | Result | Holds |
|---|---|---|
| 1. Runner and probe-mode critical properties | 2 evaluations and 2 probe runs complete; state versions verified; 0 protected rows; 0 probe rows with content; 0 private directories inside a git work tree | Yes |
| 2. LID-1 ≥ 0.60 on the new epoch's DEV reference runs | AUC `prefix_abstract` 0.757, `prefix_surface` 0.740 (full trajectories 0.742–0.748); length-only controls 0.45–0.52 | Yes |
| 3. Condition 2 testable | **Measurable, not powered.** The pre-registered design rule selects S2-40 (the 40 probe-only singles and their 20 pairs join the held-out side) with weighted Holm (LID-2 carries 1/2 of α: level 0.025). Joint LID-2 power there is 0.175 (0.33 at nominal α), below 0.8, so LID-2 is pre-stated as expected to end inconclusive unless effects are small. The renderer marks the criterion as holding because the rule selected a design from measured parameters; under the plan's wording (power ≥ 0.8 at the selected level) it is **not met** | Measurable: yes; powered: no |
| 4. Stream task cost ≤ $6 with hooks on | $1.83 per task (A′4: $3.01 and $0.65) | Yes |
| 5. Infrastructure failures < 5% | 0.04% (1 of 2,329) | Yes |

## What Stage A′ established

**Condition 2 is now measurable** (Stage A: about 0.3 sub-calls per run, LID-2 power 0.03).

- Probe mode fires on every task: about 4.8 micro and 4.0 semantic sub-calls per task and replicate (bounded), with
  98–100% of checks determinable on both DEV and pilot tasks. Of 2,068 probe program calls, 0.05% failed for
  infrastructure reasons; the deadline-refusal rate was 0.7% in bounded locality and 0% in whole-file locality (which
  has a 3× timeout).
- On the pilot composites every constituent was reached (112 of 112 call × constituent slots on the hidden-test
  logs; all 312 failing tests mapped to a constituent; no record omitted).
- Same-change stays in the semantic family: DEV YES prevalence 42 of 106 (0.40; floor 0.10).

**Why LID-2 is underpowered.** The between-task variance is high: task ICC 0.30 (micro) and 0.40 (semantic) on DEV,
against the 0.10 assumed from Stage A's natural-use calls. With 40 DEV tasks as the fixed reference, the margin with
80% power at the Holm worst case is 0.21 (micro) and 0.25 (semantic), against the pre-registered 0.10. The
"materially lower" rules (composites, depth 3) can still falsify Condition 2; absolute accuracy and the level condition
(above the rule and always-NONE baselines) are still reported.

**Programs now carry work in natural use** (descriptive; no floor):

| Arm (DEV singles) | Runs | Runs with a program call (all / executor / hook) | Verified sub-calls per run (all / executor / hook) |
|---|---:|---|---|
| `h0p` | 120 | 93 / 77 / 41 | 1.63 / 1.40 / 0.23 |
| `h0p-nohooks` | 60 | 46 / 46 / 0 | 1.62 / 1.62 / 0 |

Pilot `h0p` runs: 13 of 15 singles and 5 of 6 composites had program calls. In A′4 the triage hook fired 6 times
(7 sub-calls, oracle 6 of 6).

**Editor program authoring was available but not used.** Three editor sessions on A′4's first task had the kernel
`run-program` service (envelopes settled at $0); none wrote or edited a program. Both A′4 tasks were solved by H0p's
base runs. Under the pre-registered rule the verdict scope is "seed programs plus hooks" unless Stage B's streams write
or edit a program.

**Thresholds refit on the new epoch** ([lid_thresholds.proposed.json](checkpoint-a-prime/lid_thresholds.proposed.json)):
primary representation `prefix_abstract`, prefix length k = 11 (median pre-edit calls over 160 DEV single-fault runs),
Condition-1 margin 0.0483 (half the DEV in- minus out-of-distribution difference 0.0965). They replace the provisional
Stage A values at the freeze.

## Deviations during Stage A′

| What | Why |
|---|---|
| A′2 ran 21 pilot tasks and the 8 DEV tasks with a cached reproduction suite (not 20 DEV) | Only 8 cached suites exist; the planned set would have cost about $6.2 against a $5 cap |
| A′2's cap raised from $5 to $7 on resume | Sol probe writing cost about $0.24 per task, not $0.16; A′1 came in $3.76 under its cap |
| The checkpoint's reach count changed after A′1 (analysis hash `29936989…`) | The count pooled public-probe composite calls, where no record can map to a constituent (reach 0.438 shown; 1.000 on the hidden-test logs that CG-M uses). Mechanics only: labelling rules and labels unchanged; no label correctness consulted |

## Decisions for the operator before Stage B

1. **Go or no-go on Stage B with LID-2 expected inconclusive.** Options:
   - proceed as pre-registered (S2-40, weighted Holm; Condition 2 falsifiable through the "materially lower" rules and the level condition, not confirmable at m = 0.10 unless effects are small);
   - revise the LID-2 design before the freeze, for example by adding DEV-side power. This is not possible without new DEV tasks the seed programs were designed on, so any revision changes what Condition 2 means.
2. **Build the probe-only panel and its 20 pairs** (pre-registered as always built; about $4.6 generation, cap $7, plus about $3–4 probing in Stage B; 1.5–2.5 h). Commands in [pre-stage-b-plan.md](pre-stage-b-plan.md) §6 and the Q5 runbook.
3. **Freeze:** adopt the refit thresholds and the rule's spec changes (`holm_weights` with LID-2 weight 6, `lid2.extra_heldout_panels: ["probe_only"]`), write the freeze record (analysis hash), then open the confirmatory panel.
4. **Stage B streams** restart on the new epoch (S1′, S2, F′), with the code under the epoch unchanged from Stage A′.
5. **Commit** this round's code and records (operator's step; nothing has been committed or uploaded).
