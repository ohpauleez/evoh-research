## Stage A' checkpoint: go criteria (feasibility only)

**Go:** True

| criterion | value | holds |
|---|---|---|
| 1. runner and probe-mode properties | records 2 evaluation + 2 probe, complete True, state versions verified True, protected rows 0, probe rows with content 0, private dirs in git 0 | True |
| 2. LID-1 AUC >= 0.6 (prefix representations; epoch epoch:1b355298b11393c0) | {"prefix_surface": 0.7396, "prefix_abstract": 0.7568, "surface": 0.7417, "abstract": 0.7478} | True |
| 3. Condition 2 testable: the LID-2 design rule on measured parameters | **S2-40**, weighted Holm (LID-2 share 0.5): LID-2 power 0.175 at level 0.02500 (below 0.8: LID-2 expected to end inconclusive unless effects are small) | True |
| 4. stream task cost <= $6 (hooks on) | {"../../work/evoh-b/lid-eval/streams/a-prime-4": 1.830681} | True |
| 5. infrastructure failures < 5% | 0.000 (1/2329) | True |

### LID-2 design rule (pre-registered, §8; 7 primary Holm tests; an operator override is a logged deviation)

- the probe-only panel (40 singles with `--min-lines 3`, 20 disjoint pairs) is built after the go whatever the rule selects: its pairs serve CG-M (secondary family); LID-2 reads it only under S2-40
- rule: no design reaches 0.8 at alpha/7: S2-40 with weighted Holm; its power is below 0.8 too: LID-2 is pre-stated as expected to end inconclusive unless effects are small
- selected: **S2-40** with weighted Holm (LID-2 share 0.5); justifying row: held-out clusters 41, DEV tasks 40, joint LID-2 power alpha/7 0.055, weighted Holm 0.175, nominal 0.330; micro alone 0.275, semantic alone 0.185 (alpha/7)
- alpha allocation (worst-case levels): LID-2 0.02500; each other primary Holm test 0.00417
- spec changes before the freeze: `{"holm_weights": {"C1-NI": 1.0, "CG-1": 1.0, "LID-2": 6.0, "LID-3a": 1.0, "LID-3b": 1.0, "LID-4": 1.0, "LID-5": 1.0}, "lid2": {"extra_heldout_panels": ["probe_only"]}}`
- same-change rule (counts only): DEV YES 42 of 106 labelled (prevalence 0.396, floor 0.10): keep same change
- verdict scope: seed programs plus hooks; labeller hash(es): 299369891123

- probe parameters (measurement-only inputs, bounded, common replicates; variance and counts only): micro: DEV 40 tasks, 4.8 sub-calls per task and replicate, ICC 0.297 (upper 0.358), determinable 0.980 DEV / 0.993 pilot; pilot stand-in 15 tasks, 5.0 sub-calls, ICC 0.325 (upper 0.356) (observed (DEV probe rows; task ICC at its upper bound); held-out ICC (upper bound) and sub-calls from the pilot panel); semantic: DEV 40 tasks, 4.0 sub-calls per task and replicate, ICC 0.404 (upper 0.455), determinable 1.000 DEV / 1.000 pilot; pilot stand-in 15 tasks, 4.3 sub-calls, ICC 0.320 (upper 0.417) (observed (DEV probe rows; task ICC at its upper bound); held-out ICC (upper bound) and sub-calls from the pilot panel)
- pilot composites (counts only; CG-M's input `hidden_log`, per call x constituent, both localities, every replicate): 48 triage calls, constituents reached 112 of 112 (reach 1.000); omitted failures per call 0.00, records asked / in the log 6.50 / 6.50; `public_probe`: 64 triage calls, 104 of 104 test records map to no constituent (the probes' own tests, outside the composition map: reach not defined)
- probe calls by locality: bounded 1034 calls, infrastructure 0.000, refused 0.007 (deadline 0.007); unbounded 1034 calls, infrastructure 0.001, refused 0.000 (deadline 0.000)
- probe status counts: {"abstained": 48, "completed": 2019, "infra_error": 1, "skipped": 1524}; infrastructure failures by kind: {"evaluation": {"composite2": {"dispatched": 4, "infra_errors": 0, "share": 0.0}, "composite3": {"dispatched": 2, "infra_errors": 0, "share": 0.0}, "single": {"dispatched": 255, "infra_errors": 0, "share": 0.0}}, "probe": {"composite2": {"dispatched": 204, "infra_errors": 0, "share": 0.0}, "composite2|bounded": {"dispatched": 102, "infra_errors": 0, "share": 0.0}, "composite2|unbounded": {"dispatched": 102, "infra_errors": 0, "share": 0.0}, "composite3": {"dispatched": 92, "infra_errors": 0, "share": 0.0}, "composite3|bounded": {"dispatched": 46, "infra_errors": 0, "share": 0.0}, "composite3|unbounded": {"dispatched": 46, "infra_errors": 0, "share": 0.0}, "single": {"dispatched": 1772, "infra_errors": 1, "share": 0.000564}, "single|bounded": {"dispatched": 886, "infra_errors": 0, "share": 0.0}, "single|unbounded": {"dispatched": 886, "infra_errors": 1, "share": 0.001129}}}

LID-2 power by design (each family's task ICC at its upper bound):

| design | held-out clusters | DEV tasks | LID-2 power, alpha/7 | nominal | weighted Holm (LID-2 share 0.50: level 0.0250) | micro alone, alpha/7 | semantic alone, alpha/7 |
|---|---|---|---|---|---|---|---|
| S0 | 21 | 40 | 0.040 | 0.260 | 0.135 | 0.190 | 0.135 |
| S1 | 33 | 40 | 0.040 | 0.265 | 0.120 | 0.225 | 0.135 |
| S2-40 (selected) | 41 | 40 | 0.055 | 0.330 | 0.175 | 0.275 | 0.185 |

- LID-2 non-inferiority margin with 80% power per family at S0 (holm_worst): micro 0.207, semantic 0.248
- total cost: $4.4189

LID coverage in natural use (descriptive; no floor; executor-invoked is the headline figure):

| arm | split | kind | runs | runs with calls (all / executor / hooks) | covered (all / executor / hooks) | verified sub-calls per run (all / executor / hooks) | constituents covered (all / executor / hooks) |
|---|---|---|---|---|---|---|---|
| h0p | DEV/- | single | 120 | 93 / 77 / 41 | 0.542 / 0.400 / 0.208 | 1.63 / 1.40 / 0.23 | n/a |
| h0p | PROSPECTIVE/pilot | composite | 6 | 5 / 3 / 4 | 0.667 / 0.500 / 0.333 | 1.83 / 1.50 / 0.33 | 0.071 / 0.071 / 0.000 |
| h0p | PROSPECTIVE/pilot | single | 15 | 13 / 11 / 6 | 0.867 / 0.600 / 0.333 | 1.87 / 1.40 / 0.47 | n/a |
| h0p-nohooks | DEV/- | single | 60 | 46 / 46 / 0 | 0.517 / 0.517 / 0.000 | 1.62 / 1.62 / 0.00 | n/a |

- ICC per arm: {"h0p": {"heldout": {"icc": null, "groups": 21, "n": 21}, "DEV": {"icc": 0.644935, "var_between": 0.090819, "var_within": 0.05, "groups": 60, "n": 120}}, "h0": {"DEV": {"icc": null, "groups": 60, "n": 60}}, "h0p-nohooks": {"DEV": {"icc": null, "groups": 60, "n": 60}}}

_feasibility and variance only; no arm contrast or effect estimate is computed here._
