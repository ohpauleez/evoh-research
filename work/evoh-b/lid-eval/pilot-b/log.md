# Pilot B log (running record)

Times are UTC. Plan: [README.md](README.md).

## Custody and deviations

| When | Event | Why |
|---|---|---|
| 2026-12-19 | Stage A's sealed pilot development evidence opened by the coordinator: pass rates by arm and task kind for A5 (252 runs), A8 (126 runs) and A′3 pilot (21 runs), aggregates only, no task contents | Operator decision, to calibrate pilot B and the shape of Stage B before the freeze. The confirmatory panel stays sealed; design changes informed by it are logged pre-freeze design changes |
| 2026-12-19 | Labeller and analysis custody extended to `cg_role: pilot_development` rows (labelled in pilot mode under purposes `pilot`/`reference`; dropped from every confirmatory analysis); analysis development hash `3c1d186b…` (was `29936989…`). Logged in the pre-registration §10 as custody only | No labelling rule changed; justified by synthetic tests only |
| 2026-12-19 14:3x | The diagnostic review of `h0p`'s losses (DEV tasks) read, by accident, the metadata fields of one pilot-pair row in `a1/runs.jsonl` (`gson-composed-10c403b62b`) and, via a grep, the Maven `Tests run:` total lines of the four pilot-pair hidden logs. No bundle, trajectory or other file of those tasks was opened | Broad reads over the A1 rows; pilot-panel material is development evidence, already opened for calibration |

## Timeline

| Time | Event |
|---|---|
| 2026-12-19 | Plan written; preparation started |
| 2026-12-19 11:59–12:09 | Triples built (Q5, `build_triples.py`, local Maven, $0): 7 candidates, 7 valid; kept 3 hard (`gson-composed-9631acaf82`, `-d122f0f2e9`, `-41f2dccd8d`; constituent-product 0.50, 0.67, 0.42) and 3 easy (`gson-composed-01fb3124f3`, `-bf761a8c4b`, `-c9962c47ee`; product 1.00). Addendum `addendum-pilot-b-triples.json` (sha256 `14c330e3…`); bundles private. `harness_sha256` unchanged |
| 2026-12-19 12:16 | **T0 (2-hour window starts).** A1 `pilotb-a1-main` (84 units, cap $5, parallel 4) and stream B (`streams/pilot-b`, 2 tasks, parallel 3, cap $12, lid-eval config) launched detached |
| 2026-12-19 12:17 | C `pilotb-c-probe` (600 units, cap $2.50, parallel 3) launched after Q4's labeller change landed (probe mode imports the labeller); A2 scheduled for 12:26 |
| 2026-12-19 12:26 | A2 `pilotb-a2-secondary` (30 units, cap $2.50, parallel 2) launched; first guard check clean (4 runs completed, 0 wall-capped) |
| 2026-12-19 13:00 | C complete: 600 units, $0.37. **Guard tripped:** median executor wall on the hard singles 185.8 s vs 113.7 s in Stage A′ on the same tasks (ratio 1.63 > 1.5; 0 wall-capped of 35 runs). Host load average ≈ 35 on 20 cores. **A2 paused** (`evoh runs stop`, resumable) at 10 of 30 runs. A1 at 26 of 84 (≈ 375 s per unit-slot): expected to be partial at the 14:16 stop |
| 2026-12-19 13:4x | Probe track C labelled (pilot mode, $0): 1,280 content-free rows; fault-site 388 labelled (24 without a reference fix: the real-commit tasks), same-change 148, decompositions 72 |
| 2026-12-19 14:16 | **2-hour mark.** A1 complete (84 of 84, $1.37; it finished once A2 was paused). A2 left paused at 10 of 30 ($0.18). Host load average 12 |
| 2026-12-19 14:18 | Stream B stopped by the operator rule (`evoh runs stop`, escalated to SIGKILL; 0 blocks committed; $7.21 booked). Both tasks had completed base runs, three editor sessions with candidate runs, selection round 1, leave-one-out and add-one runs; derivation and re-execution had not started. Resumable |
| 2026-12-19 14:2x | Analysis (`analyze_pilot_b.py`, $0) → [report.md](report.md), `report.json`. The script's content check refused the status words `abstained` and `skipped` (vocabulary gap); a fixed row-status vocabulary was added; the script's 8 tests pass |
| 2026-12-19 14:3x | Stream B's partial hidden outcomes read from its hidden-test logs (DEV); diagnostic review of the four tasks `h0p` lost (DEV); analysis written: [analysis.md](analysis.md) |

## Spend

| Track | Spend |
|---|---:|
| A1 main evaluation (84 runs) | $1.37 |
| A2 secondary evaluation (10 runs) | $0.18 |
| C probe mode (600 units) | $0.37 |
| B stream (2 tasks, stopped) | $7.21 booked |
| **Pilot B total** | **$9.13** (cap $25) |

## Deviations from the plan

| What | Why |
|---|---|
| Probe track C at parallel 3, cap $2.50 (plan: parallel 1, cap $1.50) | About 400 of C's 600 units have inputs; at parallel 1 C would take about 2 hours. Its units are mostly sub-calls, not Maven runs |
| 7 candidate triples, not 8 | 4 of the 14 free easy faults fail the composer's brief check with almost every partner; 10 usable easy faults allow at most 3 disjoint easy triples |
| Hard and easy triples share constituents (the 6 triples form 2 clusters by shared constituents) | The 3 easy triples use 9 of the 10 usable easy faults. Per-task comparisons with the constituent product are unaffected; cluster-level inference on the triples has 2 clusters |
