# T1 calibration (P3, full-p-plan §5.3)

Commands (from `prototypes/evoh-a`):

```bash
# Deterministic workers over the recorded runs (zero spend), with 2 extra repeats on 8 runs (noise):
.venv/bin/evoh t1-calibrate --study-roots <3 earlier studies> --tasks-root ../../work/evoh-a-pilot/tasks \
  --out ../../work/evoh-p-track/p3/calibration --parallel 3 --repeats 2 --repeat-subset 8
# New calibration runs: deterministic workers plus the LIVE test-writer (Luna #medium) and reviewer (Kimi K3 #max):
.venv/bin/evoh t1-calibrate --study-roots <same> ../../work/evoh-p-track/studies/calibration-1 \
  --tasks-root ../../work/evoh-p-track/tasks ../../work/evoh-a-pilot/tasks --out … --only-study calibration-1 \
  --model-workers --model-cap-usd 8 --parallel 2
# Re-runs after fixes (`--rerun-worker test_writer|reviewer`, results in rows_rerun.jsonl, merged per worker).
```

Files: `rows.jsonl` (one row per run), `rows_rerun.jsonl` (worker re-runs), `repeats{1,2}.jsonl`,
`calibration_table.json`, `reviewer_audit_sample.jsonl` (30 findings for the operator's hand audit),
`assessment_v3_draft.toml` (also `prototypes/evoh-a/policies/assessment_v3_draft.toml`).

## Corpus

172 runs with diffs and hidden labels: the 126 recorded runs of the earlier studies (9 tasks) plus
46 of the 48 new calibration runs (24 new tasks: reverse-applied fixes and log/profiling; 2 runs had
empty diffs). 139 passed T0; 64 of those failed the hidden tests. Hidden-regression labels have only
**3 positives**. Model workers ran on the 46 new runs only.

## Results

"Flag" = the signal's status is `failed`. "Among T0-passed" is a signal's value beyond the current gate.

| Signal | Kind | Among T0-passed: flags / n, precision, AUC | Hidden regressions (3): recall, AUC | Repeat agreement | Mean wall |
|---|---|---|---|---:|---:|
| bytecode API delta | det. | 0 / 139, –, 0.50 | 0, 0.50 | 1.00 | 1 s |
| override completeness | det. | 0 / 139, –, 0.50 | 0, 0.47 | 1.00 | 1 s |
| Animal Sniffer | det. | 1 / 139, 0.00, 0.49 | 0, 0.50 | 1.00 | 35 s |
| JaCoCo changed lines | det. | 63 / 139, 0.59, 0.60 | 1.00, 0.76 | 1.00 | 13 s |
| PIT changed lines | det. | 19 / 128, 0.21, 0.38 | 1.00, **0.93** | 1.00 | 20 s |
| JFR delta | det. | 5 / 112, 0.20, 0.46 | 0.33, 0.80 | **0.75** | 31 s |
| SpotBugs delta | det. | 24 / 139, 0.50, 0.51 | 0.67, 0.77 | 1.00 | 12 s |
| Gson differential fuzz | det. | 66 / 139, 0.32, **0.36** | 0.33, 0.41 | 1.00 | 3 s |
| Cross-family review (Kimi K3) | model | 6 / 40, 0.17, 0.48 | – | – | 221 s, $0.14 |
| Generated tests (Luna) | model | 0 / 45, –, 0.41 | – | – | 107 s, $0.002 |

**Decision: every T1 signal is advisory.** None is deterministic, predictive among T0-passed runs
and cheap at once under the recorded rule. T0 (assessment v2) stays the only gate.

### Test-writer validity (P3 goal: ≥ 50% on bug tasks): met

| Measure | Gate where applicable | Strict mutant gate |
|---|---:|---:|
| Valid generated tests | 90% (152 / 169) | 75% (126 / 169) |
| Runs with ≥ 1 valid bug-reproducing test | 67% (31 / 46) | 52% (24 / 46) |

Mutant-gate outcomes per run: 29 killed ≥ 1 targeted mutant; 7 had **no PIT mutant on the changed
lines** (e.g. a changed constant initializer), where the strict gate cannot pass by construction;
2 killed none; 8 not run (the generated class did not compile or no test passed on the candidate).
Two fixes were made before these numbers: tests named `keepX`/`bugX` (no underscore) were classed
as "other", and the gate distinguishes "no mutants" from "none killed".

### Reviewer

- 41 completed reviews: 6 raised concerns, 35 approved. Among T0-passed runs, 1 of the 6 concerns
  was a hidden failure (precision 0.17). Precision of individual findings needs the hand audit
  (`reviewer_audit_sample.jsonl`; fill in `audit`).
- Infrastructure: 10 of 46 first attempts timed out at the client's 600 s limit (raised to
  1,500 s). On retry, 5 completed and 5 failed with an OpenCode 503 after about 20 minutes, a
  gateway-side limit on very long Kimi `#max` generations. Final failure rate 5 / 46 (11%).
- Cost: $0.14 per review on average (Kimi K3 `#max`); latency 221 s on average, up to about 15 min.

## Observations

- Most hidden failures that pass T0 are incomplete fixes, which change analyzers cannot see.
- **Override completeness** flagged exactly the 8 recorded `testOverrides` regressions, all of
  which T0 already fails.
- **Fuzz polarity.** A behaviour delta means the code changed, not that it is wrong. Among
  T0-passed runs, "no delta" predicts a hidden failure with AUC 0.64 (1 − 0.36): a candidate
  selection signal to test, used in the opposite direction to a defect flag.
- **PIT** caught all 3 hidden regressions (19 flags among T0-passed runs). With 3 positives this
  is a hint, not an estimate.
- **JFR** is noisy on the shared host (0.75 repeat agreement).
- The **reviewer** is slow and costly for its value here; keep it purchasable and advisory.
- Not covered: the 55 fault-injected tasks' calibration runs (110 runs, labelled in
  `studies/calibration-fault/`). Running the workers on them is zero spend for the deterministic
  part (about 2–3 h) plus about $5 for the model workers on one run per task.

Model-worker spend: **$6.41 recorded** from completed calls. The 15 reviewer calls that timed out
or got a 503 report no cost but may have been billed; the spend cap reserved $0.15 for each
($2.25), so the upper estimate is about $8.70.
