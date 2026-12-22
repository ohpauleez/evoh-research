# Stage B after slice 2: where the hypotheses stand, and the minimal remaining plan (2026-12-20)

Prepared for the operator's next-batch decision. **Carried out** (minimal plan, then S2 dropped): see [slice-3.md](slice-3.md) and [final.md](final.md). Sources: [slice-1.md](slice-1.md), [slice-2.md](slice-2.md), the
[pre-registration](../../protocol/preregistration.md) §5 (primary family, staged slices), §6 (secondary family), §7
(verdict rules), §9 (power); the frozen analysis code (`staging.test_inputs` in `protocol/analysis_spec.json`,
`inputs_complete` and the verdict rows in `core/lid_eval_analysis.py`). Spend so far $138.56 of $500.

## 1. Results so far

| Question | Test (level) | Result | Status |
|---|---|---|---|
| Condition 2: sub-calls stay reliable on new tasks | LID-2 (0.0225) | Kernel-checked (micro) questions: held-out 0.51 vs DEV 0.72, −0.19 (95% CI −0.33 to −0.04), **materially lower**; fault-site questions −0.08 (inconclusive) and below always-NONE on held-out tasks | **Decided: not supported; Condition 2 falsified** (slice 1) |
| Locality is the active ingredient | LID-5 (0.00375) | Bounded − whole-file −0.02; whole-file better by 0.27 on fault-site questions | **Decided: not supported** (the reverse holds) |
| The decomposition holds up on composites | CG-M (secondary) | Composites − constituents −0.008; p 0.0088 against 0.0045 | Not rejected at the fixed level; no sign of composition loss |
| The LM's grouping beats the rule | CG-M:rule (secondary) | +0.044, p 0.23 | Not rejected |
| Program-level effectiveness holds on new tasks | C2-PE (secondary) | −0.024, p 0.0055 against 0.0045 | Not rejected (just above the level) |
| Generator or novelty? | Exploratory HOLDOUT probe (no test) | Same-generator held-out faults: micro +0.11 (90% CI −0.14 to +0.30); fault-site accuracy is set by whether the true site is listed (listed 0.89–1.00 on every side; the model rarely answers NONE) | Exploratory; 6 tasks per side |
| Program authoring | Stream readout (descriptive) | Editors ran on 6 of the 9 tasks staged so far (S1′ blocks 1–4); they never wrote or edited a program or the hooks policy. Evolved trees add skills and system-prompt text only | Scope will be "seed programs plus hooks; authoring not exercised" |

## 2. How the results shape the hypotheses

**H-LID (harness-cg's LID hypothesis in evoh-b): the verdict is already fixed.** The pre-registered verdict is the
first row of §7 that applies, and "either LID-2 family materially lower (pooled)" gives **Falsified** whatever LID-1,
Condition 1, transfer, LID-4 or CG-1 show (with LID-1 failing, the same row adds "the similarity-based claims are not
tested"; code: `lid_verdict`). The probe data are complete, so the final analysis will give **"Falsified: sub-calls are
less reliable on new inputs (micro family)"**. No remaining run can change this.

What the data say beyond the verdict:

- **The failure is a distribution shift, not novelty as such (exploratory).** The drop sits in the
  gemini-generated held-out faults (triage's checks 0.56 → 0.30); on new faults from DEV's own generator there is no
  drop. A frozen model's sub-calls stay reliable on new tasks of the same kind, but not when the way faults are
  written shifts. That is the kind of shift LID claims to survive, so the falsification stands, with this reading
  and the generator confound stated (pre-registered limitation, §12).
- **The fault-site sub-task fails on calibration, not on novelty.** When the true site is listed the model finds it
  (0.89–1.00 on every side); when it is not, it seldom answers NONE (12–35%). This failure is the same on DEV and on
  held-out tasks.
- **Locality is not the mechanism:** whole-file inputs help the sub-calls.
- **Composition is not where it breaks:** held-out composites score like their own constituents (micro −0.01,
  fault site −0.03, CG-M −0.008).

**What is still open, and what it can still tell us** (none of it changes the verdict):

| Question | Tests | Needs | Pre-registered power (optimistic / pessimistic) | What it adds |
|---|---|---|---|---|
| Does the similarity measure work, and does the root (executor) stay in distribution on new tasks? | LID-1 (gate), C1-NI | Seed-arm evaluation | C1-NI 0.78 / 0.43 | The other half of harness-cg's claim (Condition 1) |
| Does held-out reward follow DEV-neighbour reward? | LID-3a | Seed-arm evaluation | 0.54 / 0.28 | Transfer; a refuted transfer would be a second falsification |
| Do programs plus hooks make runs more in-distribution? | LID-4 | Seed-arm evaluation | – | Whether the harness induces Condition 1 |
| Does the drop split into root shift and sub-call error? | LID-3b | Seed-arm evaluation + probe | MDE partial r 0.48 / 0.65 | Likely inconclusive unless large |
| Do programs plus hooks narrow the executor's composition gap? | CG-1 | Seed-arm evaluation (`h0`, `h0p`) | MDE Δγ 0.23 / > 0.25 | Outcome-level composition. The compositional LID claim itself is no longer possible (it needs a "supported" verdict); CG-1 is reported beside it |
| Do program calls in natural use hold up on new tasks? | C2-E (secondary) | Seed-arm evaluation (`h0p`) | – | Condition 2 in the executor's own use |
| Does the evolved tree or do the programs cause better outcomes (L4)? | CAUS-1 tree, programs, interaction | Complete S1′; `s1`, `s1-noprog` on held-out tasks (with `h0`, `h0p`) | – | Causal contribution |
| Do shown lessons help (L4)? | CAUS-2 | Complete S1′ (and S2, pooled) | – | Lesson effect, from logged randomized decisions |
| Does the adapted tree keep its gain after adaptation stops (L5)? | RET-1:s1, RET-1:s2 | Complete S1′ (S2); `s1` (`s2`) on held-out tasks | MDE 0.12 / > 0.18 | Retained improvement; a replication with S2 |

"Not rejected" is never a disproof in these tests (non-inferiority is never inferred from a non-significant
difference). Only LID-2's "materially lower" rule (applied) and LID-3a's "transfer refuted" rule can falsify.

## 3. A problem with slice 2's drop of `stock` and `h0p-nohooks` (coordinator error)

In slice 2 the coordinator advised that dropping `stock` and `h0p-nohooks` costs "no primary test an arm it needs".
That is wrong under the frozen code. Its staging spec lists all five LID arms (`stock`, `h0`, `h0p`, `h0p-nohooks`,
`h0p-unbounded`) as inputs of **LID-1, C1-NI, LID-3a, LID-4 and LID-3b** (`staging.test_inputs`), and slice mode
computes a test only when every listed input is complete (`set(required_inputs) <= done`). With the two arms never
run, those five tests can never be decided in a slice; only the final (non-slice) analysis would compute them, on the
three arms present (LID-1's arm-stratified AUC works on any arm set). CG-1 (`h0`, `h0p`) and C2-E (`h0p`) are not
affected.

**Fix within the rules (recommended):** run the two arms after all, on the **60 DEV reference tasks only**, at the
frozen DEV replicates (`inputs.replicates.dev.default` = 2): 240 runs, ≈ $2.6, ≈ 20 worker-hours (≈ 3.3 h at 6
workers). LID-1 uses only DEV runs, and no test uses these arms on held-out tasks (the held-out part fed only the
descriptive `h0p` − `h0p-nohooks` note and the stock baseline, which stay dropped). An evaluation id is bound to one
spec and one directory, so these runs need another declared id: one of the ids freed by the dropped arms (e.g.
`stageb-conf-bo4`), recorded as a deviation. No HOLDOUT exposure is used.

## 4. Minimal remaining plan

Rates measured in slice 2: ≈ 12 evaluation runs per worker-hour; ≈ $0.011 (DEV) to $0.015 (held-out) per run; S1′
≈ $2.45 and ≈ 70 worker-minutes per task.

| Step | Work | Worker-hours | Cost | Decides |
|---|---|---:|---:|---|
| A | Finish the seed-arm evaluation (1,334 runs; its definition is fixed: the id is bound to the spec) | ≈ 109 | ≈ $20 | CG-1, C2-E |
| A′ | `stock` + `h0p-nohooks` on the 60 DEV tasks, r = 2 (240 runs; §3) | ≈ 20 | ≈ $2.6 | with A: LID-1, C1-NI, LID-3a, LID-4, LID-3b |
| B | Finish S1′ (blocks 4–9: 20 tasks) | ≈ 23 | ≈ $49 | with C: CAUS-2 (S1′ alone, if S2 is dropped) |
| C | Stream-arm evaluation `stageb-conf-eval-streams`, **minimal**: `s1` and `s1-noprog` on the 64 confirmatory tasks + 12 HOLDOUT, r = 3 (456 runs) | ≈ 37 | ≈ $6.6 | RET-1:s1, CAUS-1 (3 tests) |
| | **Minimal total** | **≈ 189** (≈ 32 h at 6 workers with A + A′ at 4 and B at 2 until S1′ ends) | **≈ $78** (total ≈ $217) | every remaining test except RET-1:s2 |
| D (optional) | S2 (20 tasks) + `s2` on the 76 held-out tasks (228 runs) | ≈ 42 | ≈ $52 | RET-1:s2; CAUS-2 pooled |

Registered but not needed for any test (drop candidates):

| Part | Saves | Used by | Recommendation |
|---|---|---|---|
| `s1-lessons` arm | 444 runs, ≈ 36 worker-hours, ≈ $6 | no test | **Drop** |
| DEV runs of the stream arms (`s1`, `s1-noprog`, `s2` on 72 DEV tasks) | 648 runs, ≈ 53 worker-hours, ≈ $7 | descriptive DEV gain only (RET-1 and CAUS-1 use held-out tasks) | **Drop** |
| F′ (faithful Harness² stream) | ≈ 19 worker-hours, ≈ $40–58 | no test since RET-2 was dropped; PROC-1 is descriptive | **Drop** |
| Realism probe `stageb-conf-probe-public` | ≈ 7 worker-hours, ≈ $8 | descriptive realism check | **Drop** (the larger confound, the generator, was probed directly) |
| S2 | ≈ 42 worker-hours, ≈ $52 | RET-1:s2 (replication), CAUS-2 pooling | **Defer**: run it last and decide after RET-1:s1 and CAUS-1 are decided (dropping later can only remove rejections) |

**Recommended order:** A + A′ at 4 workers with B at 2 (starting S1′ blocks only when they can finish in the
window); when S1′ ends, A + A′ at 6; then the slice analysis for LID-1, C1-NI, LID-3a, LID-4, LID-3b, CG-1 and C2-E;
then C; then the slice for RET-1:s1 and CAUS-1 (and CAUS-2); then decide on D; then the final analysis and the
verdict.
