# Pilot B: a hard-task pilot to shape Stage B (2026-12-19)

**Status:** complete (2026-12-19; $9.13). Analysis: [analysis.md](analysis.md); generated numbers:
[report.md](report.md). **Why:** on the 60 DEV reference tasks every arm passes 83–87% of runs; 43 tasks pass under
every arm in every run and 4 never pass, so harness differences cannot show there (Stage A′ comparison: `h0p` new
minus old code +0.000, programs minus none −0.033 to +0.008, every 95% interval spanning zero). Pilot B runs much
harder tasks for 2 hours to collect early data on how Stage B should be shaped. It is development evidence: the
confirmatory panel, HOLDOUT, VAULT, the 12 protected DEV composites and the probe-only panel stay untouched, and every
Stage B change it informs is a logged design change before the freeze.

Decisions (operator, 2026-12-19): task sources hard DEV singles, real-commit DEV tasks, pilot-panel composites and new
3-fault DEV composites; arms `h0` and `h0p` (r = 2) plus `h0p-nohooks` and `stock` (r = 1); a live stream on hard tasks
(2 tasks, the recommended option); the 2 hours cover the live runs, not preparation; Stage A's sealed pilot results
opened first.

## Calibration from Stage A's pilot results (opened 2026-12-19, recorded as a deviation)

| Task set | Pass rate across Stage A's arms |
|---|---|
| DEV singles (60) | 0.83–0.87 |
| Pilot singles (15; the confirmatory generator) | 0.73–0.82 |
| Pilot pairs (4) | 0.50–0.75 |
| Pilot triples (2) | 0.67–1.00 (both easy) |
| Stage A's evolved champion vs `h0p` (A8, r = 3) | singles 0.80 vs 0.82; pairs 0.75 vs 0.50; triples 1.00 vs 0.67 (4 pair tasks: a hint only) |

Constraints from the code: the composer stops at 3 faults (`MAX_CONSTITUENTS = 3`, inside the frozen stream epoch), so
pilot B uses triples. Every hard DEV fault is a constituent of a protected DEV composite; new triples may reuse them
in new combinations, never a protected pairing (frozen evaluations do not learn, and those constituents are ordinary
DEV singles the streams already ran).

## Tracks (live; 2 hours; spend cap $25)

| Track | Tasks | Arms or settings | Units | Purpose |
|---|---|---|---:|---|
| A1 main evaluation (parallel 4) | 21 (below) | `h0` r = 2, `h0p` r = 2 | 84 | difficulty per source; `h0p` − `h0` with headroom; between- and within-task variance |
| A2 secondary evaluation (parallel 2) | the 15 composites and hard singles | `h0p-nohooks` r = 1, `stock` r = 1 | 30 | whether the hooks and stock arms deserve Stage B slots |
| B live stream (parallel 3) | `gson-fault-4a3a8e2586`, `gson-56283e3343` (both 0 of 2 at the start in Stage A's S1) | main arm, `h0p` start, new code, as configured | 2 tasks | stream cost and time on hard tasks; editor program authoring; comparison with S1 on the same tasks |
| C probe mode (parallel 1, first ~50 min) | the 6 new triples, the 5 hard singles, the 6 real-commit tasks | hidden-test logs, bounded and whole-file; triage r = 4 on the triples | ≈ 250 | Condition 2 and CG-M at depth 3: reach, records per call, determinable share, deadline refusals |

**Track A tasks (21).**

- 6 new DEV triples (`cg_role: pilot_development`): 3 "hard" triples, each with one hard DEV fault (pass 0.17–0.67)
  and two easier ones; 3 triples of easy faults only (the effect of composition alone). Built from 8 candidates.
- The 4 pilot pairs (the 2 pilot triples are dropped: every arm passed them).
- 6 of the 7 real-commit DEV tasks (the seventh, `gson-56283e3343`, is in the stream).
- 5 hard DEV singles: `gson-fault-6e19b3708e` (0.17), `gson-fault-b16a9bedb5` (0.42), `gson-fault-6294a2d4a6` (0.42),
  `gson-raf-1471917391` (0.42), `gson-raf-58d1a9f0eb` (0.08). The 4 raf tasks that failed all 12 runs are left out.

**Expected spend:** evaluations about $2.5 (≈ $0.02 per run), probe about $0.5, stream about $7; cap $25.

## Stage B decisions it informs

| Measurement | Decision |
|---|---|
| Pass rate per source (triples, pairs, real-commit, raf, hard faults) | which sources Stage B's streams and evaluation add to escape the ceiling |
| `h0p` − `h0` on hard tasks (paired, intervals) | plausible effect size; power of LID-4, CAUS and RET |
| Hooks and stock contrasts | whether `h0p-nohooks` and `stock` deserve Stage B runs |
| Between- and within-task variance on hard tasks | replicates per task |
| Triple pass rate vs the product of its constituents' DEV pass rates (existing 12 runs each) | the compositionality gap; CG-1 power |
| Run time, wall-capped runs, cost per run | Stage B caps, parallelism and budget |
| Stream cost and time per hard task; programs written; candidate and re-execution outcomes | the S1′, S2 and F′ budget; whether streams get harder tasks |
| Probe results on triples | CG-M feasibility at depth 3 |

## Preparation (outside the 2 hours; $0)

1. Evaluation-side permission for `cg_role: pilot_development` DEV composites under purpose `pilot` (runner, probe
   mode and labeller only: modules outside the stream epoch); the 12 protected DEV composites stay refused; streams
   keep withholding them (`learning_eligible: false`); they never enter a confirmatory analysis. Tests failing on the
   old code.
2. Build the triples with a script outside `core/` that calls the existing composer and validator (real Maven); a
   pilot-B addendum and a pilot-B configuration layered on the lid-eval one (streams never use it).
3. Specs and dry runs; custody checks (no confirmatory, HOLDOUT, VAULT, protected or probe-only task); free disk
   ≥ 8 GB; the stream epoch unchanged (`epoch:1b355298b11393c0`).

## Guards while running

- Start A1 and the stream first; A2 and the probe 10 minutes later (about 10 concurrent workers against Stage A′'s 6).
- Pause A2 if more than 10% of runs hit the wall cap or the median run time on the hard singles exceeds 1.5× Stage
  A′'s.
- At the 2-hour mark stop unfinished tracks; keep partial rows; every track stays resumable.

## Files

- This plan: `pilot-b/README.md`; running record: [log.md](log.md); analysis: [analysis.md](analysis.md); generated
  numbers: [report.md](report.md) and `report.json` (`analyze_pilot_b.py`); triple builder `build_triples.py`, specs
  `build_specs.py`, guards `guards.py`, commands [runbook.md](runbook.md), configuration `evoh-pilot-b.toml` (evaluations
  and probe mode only), addendum `addendum-pilot-b-triples.json`.
- Private material (bundles, rows, records): `${HOME}/scratch/evoh-lid-eval-private/pilot-b/`.
