# Pilot B analysis (2026-12-19; development evidence, not confirmatory)

Plan: [README.md](README.md). Running record: [log.md](log.md). Generated numbers: [report.md](report.md) and
`report.json` (`analyze_pilot_b.py`). Spend: $9.13 of the $25 cap. The confirmatory panel, HOLDOUT, VAULT, the 12
protected DEV composites and the probe-only panel were not touched.

## What ran

| Track | Planned | Ran |
|---|---|---|
| A1 main evaluation: `h0` and `h0p`, r = 2, 21 hard tasks | 84 runs | 84 runs, $1.37, 0 infrastructure errors, 0 wall-capped |
| A2 secondary: `h0p-nohooks` and `stock`, r = 1, 15 tasks | 30 runs | 10 runs, $0.18: paused at 13:00 when the load guard tripped (median wall on the hard singles 1.63× Stage A′'s on the same tasks; load average ≈ 35 on 20 cores) |
| C probe mode on the triples, hard singles and real-commit tasks | 600 units | 600 units, $0.37, 0 infrastructure errors |
| B stream: `gson-fault-4a3a8e2586`, `gson-56283e3343` | 2 tasks, ≈ 2 h | stopped at the 2-hour mark ($7.21 booked) after base runs, three editor sessions, candidate runs, selection and the leave-one-out and add-one runs; no derivation, re-execution or commit |

The 21 hard tasks: 6 new DEV 3-fault composites (3 with one hard fault, 3 of easy faults only), the 4 pilot-panel
pairs, 6 real-commit DEV tasks, and 5 hard DEV singles (3 faults, 2 raf).

## Findings

### 1. The tasks were harder, and harnesses separate on them

| Source (tasks) | `h0` pass | `h0p` pass | Notes |
|---|---:|---:|---|
| All 21 | 0.69 | 0.52 | DEV reference: 0.83–0.87; 0 wall-capped runs |
| Hard triples (3) | 1.00 | 0.33 | each holds one hard DEV fault |
| Easy triples (3) | 1.00 | 1.00 | three faults that always pass alone |
| Pilot pairs (4) | 0.50 | 0.50 | same generator as the confirmatory panel |
| Real-commit (6) | 0.58 | 0.50 | |
| Hard faults (3) | 0.67 | 0.33 | |
| Hard raf (2) | 0.50 | 0.50 | |

Task ICC on these tasks is about 0.45 in both arms (DEV fault tasks: 0.65–0.83, mostly because of the ceiling).

### 2. `h0p` did not help on hard tasks; it lost on 4 tasks and won on none

`h0p − h0` = −0.125 (95% cluster bootstrap [−0.281, 0.000]); 0 tasks better, 4 worse, 17 tied (sign test p = 0.125).
The A′3 DEV runs showed the same direction (−0.033; 2 better, 6 worse). A diagnostic review of the four losing tasks
(all DEV or DEV-derived) found:

- **The losses are wrong-site fixes on symptom-only briefs.** Each losing task has a tempting wrong site; the
  executor writes tests that confirm its own idea and stops. `h0` makes the same mistake (one `h0` run on a hard triple
  did, then recovered). All losing `h0p` runs ended with the model's own stop; no cap was hit.
- **Programs or hooks were not involved in 5 of the 7 losing runs.** In the other 2, `locate_entry_points` mildly
  reinforced a wrong target: its "needs the same change" flag pointed at a sibling of the wrong method, and once it
  reported "complete" without listing the method that needed the fix.
- **The triage hook was mostly noise:** of 27 hook-invoked triage calls on DEV tasks, 13 were about a failure that
  exists in the start state (the baseline failure, fault site NONE), 8 had no answer, 5 were compile errors or made no
  sub-call, and 1 was relevant (Stage A′: 5 relevant of 74). In the losing runs every hook fired after the wrong edits.
- **The finish hook never ran** (`no_c10_policy`) in any `h0p` run: H0p delivers no C10 policy.
- **`h0p` changes the context even without calls:** a 922-character program listing in the system prompt (including
  the line "…before changing it"), the `evoh_program` tool, and an untracked `.evoh/` folder that 9 of 34 `h0p` runs
  opened (those passed 2 of 9 against 16 of 25: probably a symptom of being stuck, not a cause).
- **One replicated task-level signal:** pooled over Stage A, Stage A′ and pilot B, the constituent faults `672a05c613`
  and `ae5bfb19ff` pass in 5 of 5 `h0` runs but 1 of 8 and 2 of 8 `h0p` runs. They were chosen after seeing the losses,
  `stock` also fails on them and `h0p-unbounded` passes; the evidence for an effect on these tasks is moderate and for a
  general `h0p` mechanism weak.

**Reading:** the programs, as integrated, do not improve outcomes where there is headroom, and may cost a little.
The data cannot separate a real small harm (listing text, misleading sibling flags) from chance.

**Follow-up (2026-12-19, [replication.md](replication.md)): not replicated.** A pre-registered replication on the
current code (r = 6 per arm, 54 runs, $1.27) gave `h0` 2/6, `h0p` 1/6, `h0p-nohooks` 0/6 on `672a05c613`; 3/6, 4/6,
5/6 on `ae5bfb19ff`; and 3/6, 2/6, 2/6 on the control `6294a2d4a6` (pooled 8/18, 7/18, 7/18). The attractor pattern
was selection after the fact, and pilot B's −0.125 is consistent with chance at r = 2 on tasks that pass about 40% of
the time. **Conclusion:** no evidence that `h0p` harms or helps outcomes on hard tasks; the listing is left unchanged.

### 3. Composition alone did not make tasks harder

| Composites | Relative gap γ = 1 − Σ p(composite) / Σ ∏ p(constituent) |
|---|---|
| The 6 DEV triples | `h0` −0.13, `h0p` +0.05 (none) |
| The 4 pilot pairs | `h0` +0.14, `h0p` +0.22 |

The three easy triples pass in every run, and a triple's difficulty follows its hardest constituent. For this
executor, composing independent faults adds little difficulty; difficulty comes from hard individual faults with
tempting wrong sites. CG-1's effect (a narrower gap with programs) needs a gap to narrow: on triples there is none.

### 4. Sub-call reliability: whole-file inputs are more accurate, and same-change is near chance

| Probe group | Fault-site accuracy, bounded | Whole-file | Same-change accuracy (balanced) |
|---|---:|---:|---|
| DEV singles (Stage A′ A′1) | 0.72 (294) | 0.91 (322) | 0.65 (0.55) |
| Hard triples | 0.64 (80) | 0.79 (80) | 0.73 (0.50) |
| Easy triples | 0.54 (80) | 0.69 (120) | 1.00 (one class) |
| Hard faults | 0.92 (12) | 1.00 (12) | 0.00 (16; one class) |

- **LID-5's predicted direction is contradicted on development data.** LID-5 says bounded inputs keep sub-calls
  reliable; here the whole-file prompt (a strict superset of the bounded one since the review) is more accurate by
  0.15–0.19. Part of the easy-triple gap is deadline refusals (24% of bounded calls), but on DEV singles refusals are
  1.4%, so most of the gap is context helping the small model.
- **The same-change question is close to chance** (balanced accuracy 0.50–0.55), so the semantic family's level
  condition (beating the rule and always-NONE baselines) is unlikely to hold for it.
- Probe mode works at depth 3: reach 1.0 on every triple, 6.7–10.3 records per triage call, determinable shares
  0.96–1.00, no infrastructure errors.

### 5. Program use on hard tasks

`h0p` runs: 21 of 42 had executor program calls and 22 of 42 hook calls; 1.71 verified sub-calls per run (3.5 on hard
triples and pilot pairs, 0.67 on real-commit tasks).

### 6. Streams on hard tasks are slow, and editors still do not write programs

- Each hard task ran 2 base runs, 3 editor sessions ($0.54–1.08 each), 4 candidate runs, selection, 10 leave-one-out
  runs and 6–8 add-one runs in about 2 hours without reaching derivation; about $3.6 per task so far. Stage A's S1 took
  2.5–5.5 hours per block of 2 hard tasks.
- Hidden outcomes (from the stream's hidden-test logs): base 1 of 2 on both tasks (S1, old code: 0 of 2 on both);
  candidates 4 of 4 on both; leave-one-out 10 of 10 and 9 of 10; add-one 2 of 6 and 3 of 8.
- None of the 6 editor sessions wrote or edited a program or the hooks policy (Stage A and A′4: none either).

### 7. Time, cost and host capacity

Median executor wall on these tasks 141–164 s (no run hit the 1,500 s cap); about $0.016 per run ($1.6–1.7 per 100
runs). With about 10 concurrent workers (4 + 2 evaluation, 3 stream, 3 probe) the host slowed runs by 1.2–1.7× on the
same tasks; 6 concurrent executors (Stage A′) did not.

## Implications for Stage B

| Question | What pilot B suggests | Decision for the operator |
|---|---|---|
| Task sources | The confirmatory panel's own difficulty (pilot singles 0.73–0.82, pairs 0.50–0.75) already sits in a usable band; easy compositions do not add difficulty; real-commit tasks, hard faults and raf tasks do | Keep the confirmatory panel; consider adding real-commit and hard DEV tasks to the streams' task lists (editors only work when base runs fail) |
| Programs and hooks | No benefit where there is headroom; a small loss that the data cannot attribute; **the replication did not reproduce the loss** (pooled `h0` 8/18, `h0p` 7/18, `h0p-nohooks` 7/18) | Done: replication run; the fixes below adopted except the listing rewording ([../pre-stage-b-decisions.md](../pre-stage-b-decisions.md)) |
| Hook and program fixes (from the diagnosis) | Triage hook: inject only failures new since the start state, and no empty "no answer" lines. Finish hook: remove it, or give H0p a minimal C10 policy. `locate_entry_points`: do not show the same-change flag to the executor until its balanced accuracy reaches 0.75; do not report "complete"; include same-class methods that guard the same state. Exclude `.evoh/` from git; drop "before changing it" from the listing | Choose which to adopt |
| LID-5 (locality) | The predicted direction is contradicted on DEV and pilot-B data | Keep LID-5 as pre-registered (a likely falsification, itself a result), or make it two-sided before the freeze (a logged design change) |
| Same-change in Condition 2's semantic family | Near chance; the pre-registered prevalence rule keeps it (DEV YES prevalence 0.40) | Keep it (the level condition will report it), or drop it from the confirmatory semantic family before the freeze |
| Replicates and power | Task ICC ≈ 0.45 on hard tasks; the minimum detectable `h0p − h0` at α/7 is 0.17 with 64 tasks at r = 2 and 0.14 at r = 3; pilot B's observed difference is −0.125 | Outcome-level program effects (LID-4, CAUS-1:programs) are likely inconclusive unless larger; r = 3 on the confirmatory panel narrows the MDE by about 0.03 |
| Compositional generalization | No gap on triples of independent faults; gaps of 0.14–0.22 on the pilot pairs | CG-1 will rest on pairs; triples add little |
| Stream budget and time | About $3.6+ per hard task and 2+ hours per block of 2 at parallel 2–3; editors do not author programs | Re-cost S1′, S2 and F′ (e.g. S1′ 28 tasks ≈ $100 and tens of hours); decide whether program authoring needs a stronger prompt or is reported as not exercised |
| Host capacity | Slowdowns above about 6 concurrent executors | Cap Stage B concurrency at about 6 executors across all tracks |

## Limitations

- Development evidence on 21 tasks with r = 2 (pilot pairs: 4 tasks); A2 ran 10 of 30 runs, so the hooks and stock
  contrasts are not interpretable.
- The 6 triples form 2 clusters by shared constituents.
- Host load slowed runs during the first hour; no run hit the wall cap, but load could still change executor behaviour.
- The stream was stopped before derivation, re-execution and commit.
- The diagnosis of `h0p`'s losses examined the losing tasks after seeing the losses.
- Custody: Stage A's sealed pilot evidence was opened for calibration; the diagnostic review read the metadata of
  one pilot-pair row and the Maven totals of four pilot-pair hidden logs by accident (recorded in the log).
