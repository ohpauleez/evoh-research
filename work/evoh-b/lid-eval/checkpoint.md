# Stage A checkpoint report (2026-12-18): feasibility only

Stage A of the [evoh-b LID evaluation](README.md) finished on 2026-12-18 at **$70.22** of its $100. This report is
**feasibility only**, as the [pre-registration](protocol/preregistration.md) §8 requires: no arm contrast or effect
estimate was computed or read for it. Pilot effect estimates exist only as labelled development evidence in the
private directory (`${HOME}/scratch/evoh-lid-eval-private/checkpoint-dev/development_evidence/`); the coordinator
did not open them, and nothing below depends on them. The renderer's output is [`checkpoint/checkpoint.md`](checkpoint/checkpoint.md).

## Go criteria: 4 of 5 hold, so the decision is **no-go as pre-registered**

| Criterion | Value | Holds |
|---|---|---|
| 1. Runner critical properties | 5 evaluation records complete; state versions verified byte-identical before and after; no blinded rows | yes |
| 2. LID-1 AUC ≥ 0.60 | prefix-abstract 0.688, prefix-surface 0.677 (full trajectories 0.753, 0.717) | yes |
| 3. Programs exercised enough to test Condition 2 | programs called in 24% of applicable runs (h0p 30%, h0p-unbounded 21%, s1 13%); 24 checked sub-calls on the pilot; **LID-2 power 0.03** at the 0.10 margin (80% power needs a 0.46 margin) | **no** |
| 4. Stream task cost ≤ $6 | S1 $2.84, F $3.01 per committed task | yes |
| 5. Infrastructure failures < 5% | 0 of 858 evaluation runs | yes |

## What Stage A ran

| Item | Size | Spend |
|---|---|---:|
| A1 fresh pool (`gemini-4-neon`; Kimi K3 retired) | 145 targets → 65 validated single faults, 60 screen-eligible | $6.90 |
| Generator probes (`grok-4.7`, `gemini-4-neon`) | 5 + 1 targets | $0.45 |
| A2 panels, composites, seal (local) | pilot 15 singles + 4 pairs + 2 triples; confirmatory 45 + 14 + 5; every composite validated; sealed archive `028c85cf…` | $0 |
| A4 DEV reference runs | 60 DEV tasks: `h0p` × 3, `h0` and `h0p-unbounded` × 2, `stock` × 1 (480 runs) | $5.82 |
| A5 LID pilot | 21 pilot tasks × 4 arms × 3 (252 runs) | $3.37 |
| A6 S1 | 10 DEV tasks, 4 blocks committed; research champion `gen:a875f1e48d5f0b9f` | $33.97 |
| A7 F (faithful Harness²) | 4 tasks committed, 2 stopped at the cap (finish in Stage B) | $18.04 |
| A8 checkpoint evaluation | 21 pilot tasks × {S1 champion, `h0p`} × 3 (126 runs) | $1.67 |
| **Total** | | **$70.22** |

Reported evaluation spend includes estimate charges for calls without a reported cost; the rows' own costs are lower
($9.61 for A4, A5 and A8).

## Feasibility findings (development evidence, not effects)

1. **The LID mechanism is rarely exercised in natural use.** The executor calls a program in 13–30% of runs, and most
   program calls resolve deterministically: ≈ 0.3 LM sub-calls per `h0p` run (92 sub-calls in 306 runs), none in 63
   runs of S1's champion. Sub-call accuracy where calls occur is 0.74 (`h0p`) and 0.71 (`h0p-unbounded`) against
   kernel ground truth, all linked and answered. With so few sub-calls, Condition 2 (LID-2, and LID-5's accuracy
   contrast) cannot be tested through executor-driven use.
2. **Programs did not evolve.** Over S1's 10 tasks all 7 archive entries (active, research and retired) carry the four
   seed programs byte-identical to the seeds: no editor edited or wrote a program. The "evolved programs" part of
   evoh-b's LID adaptation has not been exercised. Everything else in the learning loop ran: 6 of 10 tasks started
   from an inherited parent, 7 leave-one-out and 2 add-one contrasts gave 5 positive `intervention-supported`
   component credits, and 18 editor-lesson inclusion decisions were randomized (11 shown, 7 omitted).
3. **The similarity measure is valid on Stage A data.** LID-1 holds for every representation. The DEV refit proposes
   primary representation `prefix_abstract`, prefix length k = 11 calls, Condition-1 margin 0.037
   ([proposal](checkpoint/lid_thresholds.proposed.json), not yet adopted).
4. **Tasks are nearly deterministic per arm.** ICC 0.75–0.84 per arm (S1's champion 1.0 on the pilot). Recomputed
   power: RET-1 MDE 0.11 nominal, 0.17 at the Holm worst case; the CG-1 relative-gap MDE is not reached within the
   simulated range, so compositional-gap claims will be weak whatever the design.
5. **Infrastructure.** 0 of 858 evaluation runs failed. A disk-full incident (the host's 16 GB tmpfs) stopped every
   run once; nothing was torn, all runs resumed, and the runner now removes unit workspaces. F stopped at its cap.
   Details: [Stage A log](stage-a-log.md).

## Decisions for the operator

**1. How Stage B tests Condition 2 (required, because criterion 3 failed).** Options:

| Option | What it does | Cost | Effect on the claims |
|---|---|---|---|
| **A. Program probe mode** (recommended) | The kernel invokes each applicable program directly on deterministic inputs from every DEV and held-out task (the start state's build log and failing-test messages, the brief's API, profiles), in bounded and unbounded locality; every sub-call is checked against ground truth | ≈ $5 of Luna sub-calls; a zero-spend build, a pre-registration update and a review | Measures harness-cg's Table 19 quantity directly, with thousands of sub-calls; LID-2 and LID-5's accuracy contrast become testable. Executor-driven analyses stay as the secondary, ecological view |
| B. Guided program use | A guardrail line or C10 check asking the executor to consult applicable programs, as an extra arm `h0p-guided` | ≈ $5 per 250 runs | Tests whether decomposition helps when used; it changes the treatment, so it is a separate arm, not a fix |
| C. Editor program authoring (Decision H, option 2) | A program template, the offline `run-program` helper with sub-calls and an explicit editor option, for S1/S2's continuation | A zero-spend build | Needed if the "evolved programs" part of the adaptation is to be tested at all |
| D. Accept | LID-2 becomes descriptive; the verdict rests on LID-1, LID-3a, Condition-1 non-inferiority, LID-4 and LID-5's outcome contrast | none | Condition 2 is not tested; the pre-registered verdict table cannot say "supported" |

Recommendation: **A and C**, then re-sequence the primary family (decision 2) and recompute power before the freeze.

**2. Testing order.** Strict gatekeeping reaches the mechanism stage only 8–14% of the time (pre-registration §9).
Recommendation: LID-1 as the only gate, then Holm (or a pre-declared fallback procedure) over the remaining primary
tests; the verdict table, not the testing order, encodes which results depend on which.

**3. Adopt the refit thresholds** (`prefix_abstract`, k = 11, margin 0.037) into `protocol/lid_thresholds.json`.

**4. Smaller items.**
- F's last block: resume it at the start of Stage B (≈ $6.5 more).
- The two HOLDOUT tasks whose target method names a development agent saw (`heldout-exposure.json`): keep them
  unflagged or flag them; and whether to scrub `work/evoh-p-track/supply/report.md` (it lists held-out targets).
- The generator deviation (`gemini-4-neon` for the fresh pool; DEV faults were Kimi K3's).
- Committing the Phase 0a code and the Stage A evidence to git (nothing is committed yet).

## Stage B budget, revisited with measured costs

| Item | Estimate |
|---|---:|
| S1 +18 tasks ($2.84 per task) | $51 |
| S2 20 tasks | $57 |
| F: finish block 2, +10 tasks ($3.0–3.8 per task) | $45 |
| Program probe mode (option A) | $5 |
| Confirmatory executor-only evaluation with interleaved DEV reference runs (≈ 1,500 runs at ≈ $0.01) | $20 |
| Best-of-4 | $25 |
| Prep | $40 |
| Paused recursion on 8 headroom composites | $60 |
| **Total** | **≈ $303** (under the ≈ $430 left of the $500 plan) |
