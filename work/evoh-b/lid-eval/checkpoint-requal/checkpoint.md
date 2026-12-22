## Stage A' checkpoint: go criteria (feasibility only)

**Go:** True

| criterion | value | holds |
|---|---|---|
| 1. runner and probe-mode properties | records 1 evaluation + 1 probe, complete True, state versions verified True, protected rows 0, probe rows with content 0, private dirs in git 0 | True |
| 2. LID-1 AUC >= 0.6 (prefix representations; epoch epoch:59339914119c935a) | {"prefix_surface": 0.6991, "prefix_abstract": 0.7337, "surface": 0.6818, "abstract": 0.7423} | True |
| 3. Condition 2 testable: the LID-2 design rule on measured parameters | **S2-40**, weighted Holm (LID-2 share 0.5): LID-2 power 0.125 at level 0.02500 (below 0.8: LID-2 expected to end inconclusive unless effects are small) | True |
| 4. stream task cost <= $6 (hooks on) | {"../../work/evoh-b/lid-eval/streams/a-prime-4": 1.830681} | True |
| 5. infrastructure failures < 5% | 0.000 (0/1788) | True |

### LID-2 design rule (pre-registered, §8; 7 primary Holm tests; an operator override is a logged deviation)

- the probe-only panel (40 singles with `--min-lines 3`, 19 disjoint pairs) is built after the go whatever the rule selects: its pairs serve CG-M (secondary family); LID-2 reads it only under S2-40
- rule: no design reaches 0.8 at alpha/7: S2-40 with weighted Holm; its power is below 0.8 too: LID-2 is pre-stated as expected to end inconclusive unless effects are small
- selected: **S2-40** with weighted Holm (LID-2 share 0.5); justifying row: held-out clusters 42, DEV tasks 40, joint LID-2 power alpha/7 0.060, weighted Holm 0.125, nominal 0.255; micro alone 0.220, semantic alone 0.175 (alpha/7)
- alpha allocation (worst-case levels): LID-2 0.02500; each other primary Holm test 0.00417
- spec changes before the freeze: `{"holm_weights": {"C1-NI": 1.0, "CG-1": 1.0, "LID-2": 6.0, "LID-3a": 1.0, "LID-3b": 1.0, "LID-4": 1.0, "LID-5": 1.0}, "lid2": {"extra_heldout_panels": ["probe_only"]}}`
- LID-2's semantic family: fault_site (decision 4); same change is descriptive (counts only): DEV YES 42 of 106 labelled (prevalence 0.396; the superseded prevalence rule's floor 0.10 is not applied)
- verdict scope: seed programs plus hooks; labeller hash(es): 6609e913771b

- probe parameters (measurement-only inputs, bounded, common replicates; variance and counts only): micro: DEV 40 tasks, 5.3 sub-calls per task and replicate, ICC 0.323 (upper 0.387), determinable 0.981 DEV / 0.993 pilot; pilot stand-in 15 tasks, 5.0 sub-calls, ICC 0.322 (upper 0.352) (observed (DEV probe rows; task ICC at its upper bound); held-out ICC (upper bound) and sub-calls from the pilot panel); semantic: DEV 40 tasks, 3.1 sub-calls per task and replicate, ICC 0.532 (upper 0.586), determinable 1.000 DEV / 1.000 pilot; pilot stand-in 15 tasks, 2.7 sub-calls, ICC 0.407 (upper 0.488) (observed (DEV probe rows; task ICC at its upper bound); held-out ICC (upper bound) and sub-calls from the pilot panel)
- pilot composites (counts only; CG-M's input `hidden_log`, per call x constituent, both localities, every replicate): 48 triage calls, constituents reached 112 of 112 (reach 1.000); omitted failures per call 0.00, records asked / in the log 6.50 / 6.50
- probe calls by locality: bounded 774 calls, infrastructure 0.000, refused 0.000 (deadline 0.000); unbounded 774 calls, infrastructure 0.000, refused 0.000 (deadline 0.000)
- probe status counts: {"abstained": 8, "completed": 1540, "skipped": 1188}; infrastructure failures by kind: {"evaluation": {"single": {"dispatched": 240, "infra_errors": 0, "share": 0.0}}, "probe": {"composite2": {"dispatched": 116, "infra_errors": 0, "share": 0.0}, "composite2|bounded": {"dispatched": 58, "infra_errors": 0, "share": 0.0}, "composite2|unbounded": {"dispatched": 58, "infra_errors": 0, "share": 0.0}, "composite3": {"dispatched": 68, "infra_errors": 0, "share": 0.0}, "composite3|bounded": {"dispatched": 34, "infra_errors": 0, "share": 0.0}, "composite3|unbounded": {"dispatched": 34, "infra_errors": 0, "share": 0.0}, "single": {"dispatched": 1364, "infra_errors": 0, "share": 0.0}, "single|bounded": {"dispatched": 682, "infra_errors": 0, "share": 0.0}, "single|unbounded": {"dispatched": 682, "infra_errors": 0, "share": 0.0}}}

LID-2 power by design (each family's task ICC at its upper bound):

| design | held-out clusters | DEV tasks | LID-2 power, alpha/7 | nominal | weighted Holm (LID-2 share 0.50: level 0.0250) | micro alone, alpha/7 | semantic alone, alpha/7 |
|---|---|---|---|---|---|---|---|
| S0 | 21 | 40 | 0.015 | 0.175 | 0.100 | 0.210 | 0.080 |
| S1 | 33 | 40 | 0.020 | 0.155 | 0.085 | 0.270 | 0.075 |
| S2-40 (selected) | 42 | 40 | 0.060 | 0.255 | 0.125 | 0.220 | 0.175 |

- LID-2 non-inferiority margin with 80% power per family at S0 (holm_worst): micro 0.199, semantic 0.287
- total cost: $3.7985

LID coverage in natural use (descriptive; no floor; executor-invoked is the headline figure):

| arm | split | kind | runs | runs with calls (all / executor / hooks) | covered (all / executor / hooks) | verified sub-calls per run (all / executor / hooks) | constituents covered (all / executor / hooks) |
|---|---|---|---|---|---|---|---|
| h0p | DEV/- | single | 120 | 76 / 63 / 31 | 0.392 / 0.317 / 0.108 | 1.30 / 1.11 / 0.19 | n/a |
| h0p-nohooks | DEV/- | single | 60 | 27 / 27 / 0 | 0.250 / 0.250 / 0.000 | 0.78 / 0.78 / 0.00 | n/a |

- ICC per arm: {"h0": {"DEV": {"icc": null, "groups": 60, "n": 60}}, "h0p": {"DEV": {"icc": 0.734951, "var_between": 0.115537, "var_within": 0.041667, "groups": 60, "n": 120}}, "h0p-nohooks": {"DEV": {"icc": null, "groups": 60, "n": 60}}}

_feasibility and variance only; no arm contrast or effect estimate is computed here._
