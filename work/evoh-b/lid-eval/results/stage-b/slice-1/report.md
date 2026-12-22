# evoh-b LID evaluation: confirmatory

- analysis code SHA-256: `ba787b8799a55fa232768746bebe9061dfa04f3be9adf1c544927c18a54a4a88` (frozen: `ba787b8799a55fa232768746bebe9061dfa04f3be9adf1c544927c18a54a4a88`, match: True)
- thresholds: `${REPO_ROOT}/work/evoh-b/lid-eval/protocol/lid_thresholds.json` digest `439bb10db49fb6144916fa16ed45ccc9e7c252b321ae0ff1b7c212b580d673f1` (provisional: False)
- LID inputs: {"c1_margin": 0.0434, "prefix_k": 11, "rep": "prefix_abstract", "source": "thresholds file"}; alpha 0.05
- data: {"dropped": {}, "excluded_composites": [], "excluded_no_outcome": 0, "excluded_not_completed": 0, "missing_by_arm": {"differential_flag": false, "held_out_by_arm": {}}, "pool_coverage": {"probe|confirmatory": 2488, "probe|probe_only": 2268}, "pool_manifests": [{"declared": true, "manifest_sha256": "58034170f448c826", "name": "pool-manifest.json", "panels": ["confirmatory", "pilot"], "rows": 85, "self_consistent": true}, {"declared": true, "manifest_sha256": "f78b27438ac077c6", "name": "probe-pool-manifest.json", "panels": ["probe_only"], "rows": 59, "self_consistent": true}], "probe_decompositions": 1400, "probe_dropped": {}, "probe_rows_read": 7300, "probe_rows_used": 7300, "probe_status": {"abstained": 20, "completed": 4364, "skipped": 2916}, "probe_subcalls_dispatched": 6552, "routing_manifests": [{"name": "addendum-2026-12-08-evoh-b.json", "sha256": "4af3608781630566", "tasks": 11}, {"name": "addendum-2026-12-17-dev-composites.json", "sha256": "d608ee9c4c662a5f", "tasks": 10}, {"name": "addendum-pilot-b-triples.json", "sha256": "14c330e306f99573", "tasks": 6}], "rows_read": 0, "rows_used": 0, "runs_by_split_arm": {}, "subcalls_determinable": 0, "subcalls_dispatched": 0}

**LID verdict:** deferred (slice analysis): the LID verdict comes only from the final analysis; this slice decides C2-PE, CG-M, CG-M:rule, LID-2, LID-5 at fixed worst-case levels, and the other tests are not yet run

**Slice analysis** slice-1: a test is decided once, in the first slice where its inputs are complete, at its fixed worst-case level; later analyses carry it forward; the final analysis (weighted Holm) can add rejections, never withdraw one.
- complete inputs: probe
- prior slices: none
- status: LID-1 not yet run; LID-2 decided; LID-3a not yet run; C1-NI not yet run; LID-4 not yet run; LID-5 decided; LID-3b not yet run; CG-1 not yet run; RET-1:s1 not yet run; RET-1:s2 not yet run; RET-2 not yet run; CAUS-1:tree not yet run; CAUS-1:programs not yet run; CAUS-1:interaction not yet run; CAUS-2 not yet run; C2-E not yet run; C2-PE decided; CG-M decided; CG-M:rule decided

- Condition 2 by family (descriptive): micro materially_lower, semantic inconclusive
- LID-3b (gap explained by both 1 - similarity and sub-call error): not tested (LID-1 gate)
- Scope of the verdict: seed programs plus hooks
- LID-5 (one-sided: bounded better) not shown; beside it, descriptive (decision 3): whole-file - bounded on held-out tasks 0.023 [0.007, 0.040]; bounded - whole-file with deadline-refused sub-calls as missing -0.023 [-0.040, -0.007]; same deadline in both localities: True
- Same change (descriptive since decision 4; not part of Condition 2): balanced accuracy DEV 0.500, held-out 0.492, held-out - DEV -0.008 [-0.018, -0.001]; DEV YES prevalence 0.396

## Primary family (slice: fixed worst-case levels (weighted Bonferroni; LID-1 0.005, LID-2 0.0225, LID-3a 0.00375, C1-NI 0.00375, LID-4 0.00375, LID-5 0.00375, LID-3b 0.00375, CG-1 0.00375; secondary 0.0045455 each); LID-1 gates C1-NI, LID-3a, LID-3b, LID-4 only, alpha 0.05)

| step | ID | estimand | estimate | 95% CI | test | p (MC SE) | p (Holm) | decision |
|---|---|---|---|---|---|---|---|---|
| gate | LID-1 | not yet run: inputs incomplete (needs eval:stock, eval:h0, eval:h0p, eval:h0p-nohooks, eval:h0p-unbounded) | n/a | n/a |  | n/a (n/a) | n/a | not yet run |
| Holm | LID-2 | held-out minus DEV probe sub-call score per family (micro, semantic); every family non-inferior | micro -0.193, semantic -0.077 | n/a | intersection-union of one-sided non-inferiority tests (p = max over families) | 0.8871 (0.0048) | n/a | not rejected at fixed level 0.02250 |
| Holm | LID-3a | not yet run: inputs incomplete (needs eval:stock, eval:h0, eval:h0p, eval:h0p-nohooks, eval:h0p-unbounded) | n/a | n/a |  | n/a (n/a) | n/a | not yet run |
| Holm | C1-NI | not yet run: inputs incomplete (needs eval:stock, eval:h0, eval:h0p, eval:h0p-nohooks, eval:h0p-unbounded) | n/a | n/a |  | n/a (n/a) | n/a | not yet run |
| Holm | LID-4 | not yet run: inputs incomplete (needs eval:stock, eval:h0, eval:h0p, eval:h0p-nohooks, eval:h0p-unbounded) | n/a | n/a |  | n/a (n/a) | n/a | not yet run |
| Holm | LID-5 | probe sub-call accuracy bounded - unbounded (whole-file), paired by input, held-out | -0.023 | [-0.040, -0.007] | exact sign-flip permutation on cluster means (greater) | 0.9910 (n/a) | n/a | not rejected at fixed level 0.00375 |
| Holm | LID-3b | not yet run: inputs incomplete (needs probe, eval:stock, eval:h0, eval:h0p, eval:h0p-nohooks, eval:h0p-unbounded) | n/a | n/a |  | n/a (n/a) | n/a | not yet run |
| Holm | CG-1 | not yet run: inputs incomplete (needs eval:h0, eval:h0p) | n/a | n/a |  | n/a (n/a) | n/a | not yet run |

## Secondary family (Holm)

| ID | estimand | estimate | 95% CI | test | p | p (Holm) | decision |
|---|---|---|---|---|---|---|---|
| RET-1:s1 | not yet run: inputs incomplete (needs eval:h0p, eval:s1) | n/a | n/a |  | n/a | n/a | not yet run |
| RET-1:s2 | not yet run: inputs incomplete (needs eval:h0p, eval:s2) | n/a | n/a |  | n/a | n/a | not yet run |
| RET-2 | not yet run: inputs incomplete (needs eval:h0p, eval:s1, eval:bo4:h0p) | n/a | n/a |  | n/a | n/a | not yet run |
| CAUS-1:tree | not yet run: inputs incomplete (needs eval:h0, eval:h0p, eval:s1-noprog, eval:s1) | n/a | n/a |  | n/a | n/a | not yet run |
| CAUS-1:programs | not yet run: inputs incomplete (needs eval:h0, eval:h0p, eval:s1-noprog, eval:s1) | n/a | n/a |  | n/a | n/a | not yet run |
| CAUS-1:interaction | not yet run: inputs incomplete (needs eval:h0, eval:h0p, eval:s1-noprog, eval:s1) | n/a | n/a |  | n/a | n/a | not yet run |
| CAUS-2 | not yet run: inputs incomplete (needs streams) | n/a | n/a |  | n/a | n/a | not yet run |
| C2-E | not yet run: inputs incomplete (needs eval:h0p) | n/a | n/a |  | n/a | n/a | not yet run |
| C2-PE | held-out minus DEV share of probe calls accepted with >= 1 dispatched sub-call (program mix) | -0.024 | [-0.075, 0.031] | one-sided non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE | 0.0055 | n/a | not rejected at fixed level 0.00455 |
| CG-M | per-constituent fault-site recall: composite - the same constituents as single tasks (LM decomposition; DEV and panel composites) | -0.007 | [-0.025, 0.007] | Gaffke bounded-mean test (values in [-1, 1]), one-sided, H0: difference <= -0.1 | 0.0088 | n/a | not rejected at fixed level 0.00455 |
| CG-M:rule | adjusted Rand index of the defects against the constituent map, LM - rule (CG-M composites) | 0.044 | [-0.062, 0.157] | exact sign-flip permutation on cluster means (greater) | 0.2253 | n/a | not rejected at fixed level 0.00455 |

## Condition 2 in probe mode (C2-P; measurement-only inputs, bounded locality; semantic = fault site)
- LID-2 (intersection-union of the families' non-inferiority tests): p 0.8871; per family {"micro": 0.88706, "semantic": 0.373492} (one family alone is descriptive)


| family | DEV accuracy (sub-calls) | held-out accuracy (sub-calls) | held-out - DEV | 90% CI | margin | p (NI) | by kind | rule baseline DEV / held-out | realism: public - hidden |
|---|---|---|---|---|---|---|---|---|---|
| micro | 0.719 (424) | 0.507 (1656) | -0.193 | [-0.308, -0.064] | 0.100 | 0.8871 | dev|single 0.719 (424); heldout|composite2 0.484 (632); heldout|composite3 0.483 (118); heldout|single 0.526 (906) | n/a / n/a | n/a n/a |
| semantic | 0.595 (252) | 0.505 (1064) | -0.077 | [-0.185, 0.036] | 0.100 | 0.3735 | dev|single 0.595 (252); heldout|composite2 0.505 (418); heldout|composite3 0.487 (78); heldout|single 0.507 (568) | 0.198 / 0.150 | n/a n/a |

- micro: unstandardized -0.212; determinable share DEV 0.981 / held-out 0.971; worst case (held-out undeterminable as incorrect) -0.215; composites vs their own constituents -0.011; level condition: not applicable (micro checks are labelled by the kernel's own rules (the category, pointer and relation oracles): the rule baseline is their ground truth, and no other non-LM baseline is recorded)
- micro: held-out minus DEV by target method length (descriptive): long (>= 4 lines) -0.144 [-0.281, 0.001] (64 tasks); short (< 4 lines) -0.251 [-0.378, -0.112] (59 tasks)
- semantic: unstandardized -0.091; determinable share DEV 1.000 / held-out 1.000; worst case (held-out undeterminable as incorrect) -0.091; composites vs their own constituents -0.032; level condition: LM - rule 0.354 (p 0.0000); LM - always_none -0.089 (p 0.7923) -> holds False
- semantic: DEV LM - rule 0.397 against the margin 0.100; kinds ['fault_site']; fault-site profile by split: dev ceiling 0.429, listed 1.000, always-NONE 0.571, LM NONE rate 0.198, rule 0.198, LM - rule 0.397; heldout ceiling 0.406, listed 1.000, always-NONE 0.594, LM NONE rate 0.143, rule 0.150, LM - rule 0.354
- semantic: held-out minus DEV by target method length (descriptive): long (>= 4 lines) -0.119 [-0.228, 0.002] (64 tasks); short (< 4 lines) -0.030 [-0.161, 0.098] (59 tasks)
- same change (`locate_same_change`; descriptive since decision 4, not part of Condition 2): dev 106 labelled, accuracy 0.604, balanced 0.500 (TPR 0.000, TNR 1.000), YES prevalence 0.396, rule balanced 1.000; heldout 434 labelled, accuracy 0.965, balanced 0.492 (TPR 0.000, TNR 0.984), YES prevalence 0.018, rule balanced 1.000; held-out - DEV balanced accuracy -0.008 [-0.018, -0.001], accuracy 0.362 [0.011, 0.643]; superseded prevalence rule (not applied): DEV YES 42 of 106 (0.396, former floor 0.10)
- LID-5 units: prompt_superset true (whole-file prompts hold the bounded content) ({"superset": 299}); every unit -0.023; answered only -0.023; rates by locality heldout|bounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000; heldout|unbounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000; dev|bounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000; dev|unbounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000

### LID-5 beside the test (descriptive; decision 3: LID-5 stays one-sided, bounded better)

Reverse direction, whole-file - bounded probe sub-call accuracy (paired by input unit, cluster means):

| family | side and stratum | tasks | clusters | estimate | 95% CI |
|---|---|---|---|---|---|
| all_checks | heldout, all | 64 | 21 | 0.023 | [0.007, 0.040] |
| all_checks | heldout, singles | 45 | 21 | 0.019 | [0.001, 0.038] |
| all_checks | heldout, composites | 19 | 19 | 0.037 | [0.013, 0.065] |
| all_checks | heldout, depth2 | 14 | 14 | 0.027 | [0.005, 0.053] |
| all_checks | heldout, depth3 | 5 | 5 | 0.064 | [0.004, 0.134] |
| all_checks | dev, singles | 40 | 25 | 0.028 | [0.010, 0.049] |
| micro | heldout, all | 64 | 21 | 0.009 | [-0.001, 0.022] |
| micro | heldout, singles | 45 | 21 | 0.007 | [-0.005, 0.020] |
| micro | heldout, composites | 19 | 19 | 0.018 | [-0.007, 0.047] |
| micro | heldout, depth2 | 14 | 14 | 0.009 | [-0.015, 0.035] |
| micro | heldout, depth3 | 5 | 5 | 0.043 | [0.000, 0.123] |
| micro | dev, singles | 40 | 25 | 0.009 | [0.000, 0.021] |
| semantic | heldout, all | 64 | 21 | 0.269 | [0.175, 0.363] |
| semantic | heldout, singles | 45 | 21 | 0.279 | [0.182, 0.374] |
| semantic | heldout, composites | 19 | 19 | 0.269 | [0.151, 0.385] |
| semantic | heldout, depth2 | 14 | 14 | 0.255 | [0.134, 0.378] |
| semantic | heldout, depth3 | 5 | 5 | 0.311 | [0.065, 0.580] |
| semantic | dev, singles | 40 | 25 | 0.193 | [0.089, 0.304] |
| same_change | heldout, all | 47 | 18 | 0.006 | [-0.008, 0.028] |
| same_change | heldout, singles | 30 | 18 | 0.005 | [-0.014, 0.028] |
| same_change | heldout, composites | 17 | 17 | 0.010 | [0.000, 0.029] |
| same_change | heldout, depth2 | 12 | 12 | 0.000 | [0.000, 0.000] |
| same_change | heldout, depth3 | 5 | 5 | 0.033 | [0.000, 0.100] |
| same_change | dev, singles | 24 | 18 | 0.000 | [0.000, 0.000] |

Deadline refusals (bounded - whole-file, as LID-5; reported, not a test):

| variant | tasks | estimate | 95% CI | one-sided p (descriptive) |
|---|---|---|---|---|
| refused_as_missing | 64 | -0.023 | [-0.040, -0.007] | 0.9910 |
| refused_as_incorrect | 64 | -0.023 | [-0.040, -0.007] | 0.9910 |
| units_without_refusals | 64 | -0.023 | [-0.040, -0.007] | 0.9910 |

- counts (held-out, measurement-only inputs): bounded 654 calls, 0 with deadline refusals, 0 refused of 1182 dispatched sub-calls, 0 unanswered in refusing calls; unbounded 654 calls, 0 with deadline refusals, 0 refused of 1182 dispatched sub-calls, 0 unanswered in refusing calls
- same deadline in both localities: True (decode_diagnostic bounded [180.0] s, whole-file [180.0] s; locate_entry_points bounded [180.0] s, whole-file [180.0] s; profile_hotspots bounded [180.0] s, whole-file [180.0] s; triage_build_log bounded [180.0] s, whole-file [180.0] s)

## CG-M (secondary family): semantic decomposition of composites

- estimand: per-constituent fault-site recall: composite - the same constituents as single tasks (LM decomposition; DEV and panel composites); estimate -0.007 [-0.025, 0.007] (margin 0.100; materially lower: False); test: Gaffke bounded-mean test (values in [-1, 1]), one-sided, H0: difference <= -0.1, p 0.0088, 95% lower bound -0.066; exact sign-flip p (descriptive) 0.0000
- reach: 1.000 of constituents have an asked record (0 never); records in the log / asked / omitted per call 7.28 / 6.30 / 1.05; attainable only -0.014; whole-file locality -0.003
- strata: DEV 0.010 (12); panel -0.007 (19); probe_only -0.020 (19); depth2 -0.008 (45); depth3 0.000 (5); short_methods -0.020 (19); long_methods 0.000 (31)
- constituent level (descriptive; assumes independent losses within a composite): 105 constituents, Gaffke p 0.0001, McNemar-type (Tango) p 0.0002 (0 losses, 1 gains); within-composite correlation of the differences 0.048, of the losses 0.017
- recall LM / rule: composites 0.611 / 0.377, singles 0.633 / 0.414; fault site listed 0.579
- adjusted Rand index LM / rule (composites): 0.550 / 0.507; record accuracy LM / rule: 0.486 / 0.251

## LID measures by arm, split and kind (primary representation)

| arm | split | kind | runs | pre-edit calls | sim (a1) | neighbour reward (a2) | combined sim (a3) | token-length control | determinable sub-calls | accuracy (correct/dispatched) |
|---|---|---|---|---|---|---|---|---|---|---|

## Sub-call accuracy (per dispatched sub-call)

| arm | invoked by | program | split | kind | locality | dispatched | answer rate | accuracy | answered-only | tasks |
|---|---|---|---|---|---|---|---|---|---|---|

## ICC and variance components

- variance components (heldout): needs >= 2 arms and cells with >= 2 runs
- variance components (DEV): needs >= 2 arms and cells with >= 2 runs

## LID coverage in natural use (descriptive; no floor)

| arm | split | kind | runs | runs with calls (all / executor / hooks) | covered (all / executor / hooks) | verified sub-calls per run (all / executor / hooks) | constituents covered (all / executor / hooks) |
|---|---|---|---|---|---|---|---|

## Natural use (C2-E, descriptive by invoker)

| arm | invoked by | program calls | accepted | sub-calls dispatched | answered | accuracy (micro and fault site) | micro | fault site | same change (descriptive) |
|---|---|---|---|---|---|---|---|---|---|

## Descriptive

- hooks (h0p - h0p-nohooks, full pass, held-out): n/a n/a (fewer than 2 clusters with both h0p and h0p-nohooks)
- infrastructure failures by task kind: {"evaluation": {}, "probe": {"composite2": {"dispatched": 1316, "infra_errors": 0, "share": 0.0}, "composite2|bounded": {"dispatched": 658, "infra_errors": 0, "share": 0.0}, "composite2|unbounded": {"dispatched": 658, "infra_errors": 0, "share": 0.0}, "composite3": {"dispatched": 180, "infra_errors": 0, "share": 0.0}, "composite3|bounded": {"dispatched": 90, "infra_errors": 0, "share": 0.0}, "composite3|unbounded": {"dispatched": 90, "infra_errors": 0, "share": 0.0}, "single": {"dispatched": 2888, "infra_errors": 0, "share": 0.0}, "single|bounded": {"dispatched": 1444, "infra_errors": 0, "share": 0.0}, "single|unbounded": {"dispatched": 1444, "infra_errors": 0, "share": 0.0}}}
- probe program outcomes by side and program: {"dev|decode_diagnostic": {"accepted": 180, "skipped": 140}, "dev|locate_entry_points": {"accepted": 70, "skipped": 90}, "dev|profile_hotspots": {"skipped": 80}, "dev|triage_build_log": {"accepted": 128}, "heldout|decode_diagnostic": {"abstained": 6, "accepted": 642, "skipped": 336}, "heldout|locate_entry_points": {"accepted": 316, "skipped": 348}, "heldout|profile_hotspots": {"skipped": 246}, "heldout|triage_build_log": {"accepted": 484}}
- PROC-1:rec:s1-rec:f: n/a n/a (fewer than 2 clusters with both rec:s1 and rec:f)
- PROC-1:prep:s1-prep:f: n/a n/a (fewer than 2 clusters with both prep:s1 and prep:f)

_lid_telemetry's three-valued LID status embeds the run's own reward (neighbour-reward gap); it is never used as a predictor._
