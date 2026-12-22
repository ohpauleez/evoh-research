# evoh-b LID evaluation: confirmatory

- analysis code SHA-256: `ba787b8799a55fa232768746bebe9061dfa04f3be9adf1c544927c18a54a4a88` (frozen: `ba787b8799a55fa232768746bebe9061dfa04f3be9adf1c544927c18a54a4a88`, match: True)
- thresholds: `${REPO_ROOT}/work/evoh-b/lid-eval/protocol/lid_thresholds.json` digest `439bb10db49fb6144916fa16ed45ccc9e7c252b321ae0ff1b7c212b580d673f1` (provisional: False)
- LID inputs: {"c1_margin": 0.0434, "prefix_k": 11, "rep": "prefix_abstract", "source": "thresholds file"}; alpha 0.05
- data: {"dropped": {}, "excluded_composites": [], "excluded_no_outcome": 0, "excluded_not_completed": 0, "missing_by_arm": {"differential_flag": false, "held_out_by_arm": {"h0": {"missing": 0, "runs": 228, "share": 0.0}, "h0p": {"missing": 0, "runs": 304, "share": 0.0}, "h0p-unbounded": {"missing": 0, "runs": 228, "share": 0.0}, "s1": {"missing": 0, "runs": 228, "share": 0.0}, "s1-noprog": {"missing": 0, "runs": 228, "share": 0.0}}}, "pool_coverage": {"evaluation|confirmatory": 1024, "probe|confirmatory": 2488, "probe|probe_only": 2268}, "pool_manifests": [{"declared": true, "manifest_sha256": "58034170f448c826", "name": "pool-manifest.json", "panels": ["confirmatory", "pilot"], "rows": 85, "self_consistent": true}, {"declared": true, "manifest_sha256": "f78b27438ac077c6", "name": "probe-pool-manifest.json", "panels": ["probe_only"], "rows": 59, "self_consistent": true}], "probe_decompositions": 1400, "probe_dropped": {}, "probe_rows_read": 7300, "probe_rows_used": 7300, "probe_status": {"abstained": 20, "completed": 4364, "skipped": 2916}, "probe_subcalls_dispatched": 6552, "routing_manifests": [{"name": "addendum-2026-12-08-evoh-b.json", "sha256": "4af3608781630566", "tasks": 11}, {"name": "addendum-2026-12-17-dev-composites.json", "sha256": "d608ee9c4c662a5f", "tasks": 10}, {"name": "addendum-pilot-b-triples.json", "sha256": "14c330e306f99573", "tasks": 6}], "rows_read": 2176, "rows_used": 2176, "runs_by_split_arm": {"DEV|h0": 216, "DEV|h0p": 288, "DEV|h0p-nohooks": 120, "DEV|h0p-unbounded": 216, "DEV|stock": 120, "HOLDOUT|h0": 36, "HOLDOUT|h0p": 48, "HOLDOUT|h0p-unbounded": 36, "HOLDOUT|s1": 36, "HOLDOUT|s1-noprog": 36, "PROSPECTIVE|h0": 192, "PROSPECTIVE|h0p": 256, "PROSPECTIVE|h0p-unbounded": 192, "PROSPECTIVE|s1": 192, "PROSPECTIVE|s1-noprog": 192}, "subcalls_determinable": 989, "subcalls_dispatched": 1797}

**LID verdict:** deferred (slice analysis): the LID verdict comes only from the final analysis; this slice decides C1-NI, C2-E, C2-PE, CAUS-1:interaction, CAUS-1:programs, CAUS-1:tree, CAUS-2, CG-1, CG-M, CG-M:rule, LID-1, LID-2, LID-3a, LID-3b, LID-4, LID-5, RET-1:s1 at fixed worst-case levels, and the other tests are not yet run

**Slice analysis** slice-4: a test is decided once, in the first slice where its inputs are complete, at its fixed worst-case level; later analyses carry it forward; the final analysis (weighted Holm) can add rejections, never withdraw one.
- complete inputs: eval:h0, eval:h0p, eval:h0p-nohooks, eval:h0p-unbounded, eval:s1, eval:s1-noprog, eval:stock, probe, streams
- prior slices: ${REPO_ROOT}/work/evoh-b/lid-eval/results/stage-b/slice-1/results.json, ${REPO_ROOT}/work/evoh-b/lid-eval/results/stage-b/slice-3a/results.json, ${REPO_ROOT}/work/evoh-b/lid-eval/results/stage-b/slice-3b/results.json
- status: LID-1 carried forward; LID-2 carried forward; LID-3a carried forward; C1-NI carried forward; LID-4 carried forward; LID-5 carried forward; LID-3b carried forward; CG-1 carried forward; RET-1:s1 carried forward; RET-1:s2 not yet run; RET-2 not yet run; CAUS-1:tree carried forward; CAUS-1:programs carried forward; CAUS-1:interaction carried forward; CAUS-2 decided; C2-E carried forward; C2-PE carried forward; CG-M carried forward; CG-M:rule carried forward

- Condition 2 by family (descriptive): micro materially_lower, semantic inconclusive
- LID-3b (gap explained by both 1 - similarity and sub-call error): not shown
- LID coverage in natural use (descriptive, h0p held-out): 0.352 of runs pass work through executor-invoked verified sub-calls (combined with hooks 0.379; hook-invoked 0.070); whether that is enough for the mechanism to matter is for the reader
- Scope of the verdict: seed programs plus hooks
- LID-5 (one-sided: bounded better) not shown; beside it, descriptive (decision 3): whole-file - bounded on held-out tasks 0.023 [0.007, 0.040]; bounded - whole-file with deadline-refused sub-calls as missing -0.023 [-0.040, -0.007]; same deadline in both localities: True
- Same change (descriptive since decision 4; not part of Condition 2): balanced accuracy DEV 0.500, held-out 0.492, held-out - DEV -0.008 [-0.018, -0.001]; DEV YES prevalence 0.396

## Primary family (slice: fixed worst-case levels (weighted Bonferroni; LID-1 0.005, LID-2 0.0225, LID-3a 0.00375, C1-NI 0.00375, LID-4 0.00375, LID-5 0.00375, LID-3b 0.00375, CG-1 0.00375; secondary 0.0045455 each); LID-1 gates C1-NI, LID-3a, LID-3b, LID-4 only, alpha 0.05)

| step | ID | estimand | estimate | 95% CI | test | p (MC SE) | p (Holm) | decision |
|---|---|---|---|---|---|---|---|---|
| gate | LID-1 | arm-stratified AUC of prefix nearest-successful-DEV similarity, DEV faults (LOTO) vs DEV raf/logprof | 0.734 | [0.630, 0.843] | cluster-label permutation (one-sided, AUC > 0.5) | 0.0001 (0.0001) | n/a | holds at fixed level 0.00500 (carried forward) |
| Holm | LID-2 | held-out minus DEV probe sub-call score per family (micro, semantic); every family non-inferior | micro -0.193, semantic -0.077 | n/a | intersection-union of one-sided non-inferiority tests (p = max over families) | 0.8871 (0.0048) | n/a | not rejected at fixed level 0.02250 (carried forward) |
| Holm | LID-3a | mean over held-out single-fault clusters of (prefix neighbour full-pass rate - full pass), program arm | -0.073 | [-0.167, 0.023] | level: exact sign-flip on (margin - drop), one-sided; plus r > r(length-only neighbours) | 0.0010 (n/a) | n/a | holds at fixed level 0.00375 (carried forward) |
| Holm | C1-NI | held-out minus DEV (LOTO) mean prefix similarity in the program arm | 0.013 | [-0.004, 0.030] | non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE | 0.0000 (0.0001) | n/a | holds at fixed level 0.00375 (carried forward) |
| Holm | LID-4 | DiD: [held-out - DEV(LOTO)] prefix similarity, h0p (programs + hooks) minus h0 | 0.001 | [-0.021, 0.023] | two-sample cluster permutation (held-out vs DEV paired arm differences), one-sided | 0.4663 (0.0050) | n/a | not rejected at fixed level 0.00375 (carried forward) |
| Holm | LID-5 | probe sub-call accuracy bounded - unbounded (whole-file), paired by input, held-out | -0.023 | [-0.040, -0.007] | exact sign-flip permutation on cluster means (greater) | 0.9910 (n/a) | n/a | not rejected at fixed level 0.00375 (carried forward) |
| Holm | LID-3b | OLS of per-cell reward drop on (A) 1 - prefix similarity and (B) sub-call error (correct / dispatched) | beta_A 0.587, beta_B -0.309, intercept -0.051 | n/a | intersection-union of one-sided cluster-bootstrap tests (beta_A > 0 and beta_B > 0) | 0.9650 (0.0018) | n/a | not rejected at fixed level 0.00375 (carried forward) |
| Holm | CG-1 | relative gap gamma = 1 - sum p_AB / sum prod(p_constituents): gamma(control) - gamma(treatment, programs + hooks) | 0.040 | [-0.004, 0.087] | arm-swap randomization over composite clusters (one-sided: programs narrow the gap) | 0.1240 (0.0033) | n/a | not rejected at fixed level 0.00375 (carried forward) |

## Secondary family (Holm)

| ID | estimand | estimate | 95% CI | test | p | p (Holm) | decision |
|---|---|---|---|---|---|---|---|
| RET-1:s1 | full pass s1 - h0p, held-out tasks | 0.025 | [-0.015, 0.064] | exact sign-flip permutation on cluster means (greater) | 0.1201 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| RET-1:s2 | not yet run: inputs incomplete (needs eval:h0p, eval:s2) | n/a | n/a |  | n/a | n/a | not yet run |
| RET-2 | not yet run: inputs incomplete (needs eval:h0p, eval:s1, eval:bo4:h0p) | n/a | n/a |  | n/a | n/a | not yet run |
| CAUS-1:tree | factorial main effect of tree (full pass) | 0.011 | [-0.026, 0.059] | exact sign-flip on cluster means (two-sided) | 0.6201 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| CAUS-1:programs | factorial main effect of programs + hooks (full pass) | 0.004 | [-0.023, 0.034] | exact sign-flip on cluster means (two-sided) | 0.7959 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| CAUS-1:interaction | factorial interaction (full pass) | 0.028 | [-0.037, 0.087] | exact sign-flip on cluster means (two-sided) | 0.3955 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| CAUS-2 | pooled shown - omitted lesson outcome (improver scope, Hajek; P5 primary estimand) | -0.115 | [-0.300, 0.071] | Fisher randomization test re-drawing the logged decisions (two-sided) | 0.2242 | n/a | not rejected at fixed level 0.00455 |
| C2-E | held-out minus DEV natural-use sub-call accuracy (correct / dispatched; micro and fault-site checks), program arm, standardized to the held-out program x invoker mix | 0.070 | [-0.103, 0.246] | one-sided non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE | 0.0392 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| C2-PE | held-out minus DEV share of probe calls accepted with >= 1 dispatched sub-call (program mix) | -0.024 | [-0.075, 0.031] | one-sided non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE | 0.0055 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| CG-M | per-constituent fault-site recall: composite - the same constituents as single tasks (LM decomposition; DEV and panel composites) | -0.007 | [-0.025, 0.007] | Gaffke bounded-mean test (values in [-1, 1]), one-sided, H0: difference <= -0.1 | 0.0088 | n/a | not rejected at fixed level 0.00455 (carried forward) |
| CG-M:rule | adjusted Rand index of the defects against the constituent map, LM - rule (CG-M composites) | 0.044 | [-0.062, 0.157] | exact sign-flip permutation on cluster means (greater) | 0.2253 | n/a | not rejected at fixed level 0.00455 (carried forward) |

## LID-1 by representation (DEV/pilot only)

| representation | AUC | 95% CI | p (perm) | ID runs | OOD runs |
|---|---|---|---|---|---|
| abstract | 0.758 | [0.650, 0.850] | 0.0001 | 560 | 280 |
| prefix_abstract | 0.734 | [0.630, 0.843] | 0.0001 | 560 | 280 |
| prefix_surface | 0.692 | [0.588, 0.791] | 0.0002 | 560 | 280 |
| surface | 0.718 | [0.607, 0.817] | 0.0002 | 560 | 280 |
| prefix_abstract: len_calls_knn_success (control) | 0.495 | [0.477, 0.516] | 0.6673 | 560 | 280 |
| prefix_abstract: len_tokens_knn_success (control) | 0.500 | [0.449, 0.552] | 0.4992 | 560 | 280 |

## Condition 2 in probe mode (C2-P; measurement-only inputs, bounded locality; semantic = fault site)
- LID-2 (intersection-union of the families' non-inferiority tests): p 0.8871; per family {"micro": 0.88706, "semantic": 0.373492} (one family alone is descriptive)


| family | DEV accuracy (sub-calls) | held-out accuracy (sub-calls) | held-out - DEV | 90% CI | margin | p (NI) | by kind | rule baseline DEV / held-out | realism: public - hidden |
|---|---|---|---|---|---|---|---|---|---|
| micro | 0.719 (424) | 0.507 (1656) | -0.193 | [-0.308, -0.064] | 0.100 | 0.8871 | dev|single 0.719 (424); heldout|composite2 0.484 (632); heldout|composite3 0.483 (118); heldout|single 0.526 (906) | n/a / n/a | n/a n/a |
| semantic | 0.595 (252) | 0.505 (1064) | -0.077 | [-0.185, 0.036] | 0.100 | 0.3735 | dev|single 0.595 (252); heldout|composite2 0.505 (418); heldout|composite3 0.487 (78); heldout|single 0.507 (568) | 0.198 / 0.150 | n/a n/a |

- micro: unstandardized -0.212; determinable share DEV 0.981 / held-out 0.971; worst case (held-out undeterminable as incorrect) -0.215; composites vs their own constituents -0.011; level condition: not applicable (micro checks are labelled by the kernel's own rules (the category, pointer and relation oracles): the rule baseline is their ground truth, and no other non-LM baseline is recorded)
- micro: held-out minus DEV by target method length (descriptive): long (>= 4 lines) -0.144 [-0.281, 0.001] (64 tasks); short (< 4 lines) -0.251 [-0.378, -0.112] (59 tasks)
- semantic: unstandardized -0.091; determinable share DEV 1.000 / held-out 1.000; worst case (held-out undeterminable as incorrect) -0.091; composites vs their own constituents -0.032; level condition: LM - always_none -0.089 (p 0.7923); LM - rule 0.354 (p 0.0000) -> holds False
- semantic: DEV LM - rule 0.397 against the margin 0.100; kinds ['fault_site']; fault-site profile by split: dev ceiling 0.429, listed 1.000, always-NONE 0.571, LM NONE rate 0.198, rule 0.198, LM - rule 0.397; heldout ceiling 0.406, listed 1.000, always-NONE 0.594, LM NONE rate 0.143, rule 0.150, LM - rule 0.354
- semantic: held-out minus DEV by target method length (descriptive): long (>= 4 lines) -0.119 [-0.228, 0.002] (64 tasks); short (< 4 lines) -0.030 [-0.161, 0.098] (59 tasks)
- same change (`locate_same_change`; descriptive since decision 4, not part of Condition 2): dev 106 labelled, accuracy 0.604, balanced 0.500 (TPR 0.000, TNR 1.000), YES prevalence 0.396, rule balanced 1.000; heldout 434 labelled, accuracy 0.965, balanced 0.492 (TPR 0.000, TNR 0.984), YES prevalence 0.018, rule balanced 1.000; held-out - DEV balanced accuracy -0.008 [-0.018, -0.001], accuracy 0.362 [0.011, 0.643]; superseded prevalence rule (not applied): DEV YES 42 of 106 (0.396, former floor 0.10)
- LID-5 units: prompt_superset true (whole-file prompts hold the bounded content) ({"superset": 299}); every unit -0.023; answered only -0.023; rates by locality dev|bounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000; dev|unbounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000; heldout|bounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000; heldout|unbounded answer 1.000, refused 0.000 (deadline 0.000), infrastructure 0.000

### LID-5 beside the test (descriptive; decision 3: LID-5 stays one-sided, bounded better)

Reverse direction, whole-file - bounded probe sub-call accuracy (paired by input unit, cluster means):

| family | side and stratum | tasks | clusters | estimate | 95% CI |
|---|---|---|---|---|---|
| all_checks | dev, singles | 40 | 25 | 0.028 | [0.010, 0.049] |
| all_checks | heldout, all | 64 | 21 | 0.023 | [0.007, 0.040] |
| all_checks | heldout, composites | 19 | 19 | 0.037 | [0.013, 0.065] |
| all_checks | heldout, depth2 | 14 | 14 | 0.027 | [0.005, 0.053] |
| all_checks | heldout, depth3 | 5 | 5 | 0.064 | [0.004, 0.134] |
| all_checks | heldout, singles | 45 | 21 | 0.019 | [0.001, 0.038] |
| micro | dev, singles | 40 | 25 | 0.009 | [0.000, 0.021] |
| micro | heldout, all | 64 | 21 | 0.009 | [-0.001, 0.022] |
| micro | heldout, composites | 19 | 19 | 0.018 | [-0.007, 0.047] |
| micro | heldout, depth2 | 14 | 14 | 0.009 | [-0.015, 0.035] |
| micro | heldout, depth3 | 5 | 5 | 0.043 | [0.000, 0.123] |
| micro | heldout, singles | 45 | 21 | 0.007 | [-0.005, 0.020] |
| same_change | dev, singles | 24 | 18 | 0.000 | [0.000, 0.000] |
| same_change | heldout, all | 47 | 18 | 0.006 | [-0.008, 0.028] |
| same_change | heldout, composites | 17 | 17 | 0.010 | [0.000, 0.029] |
| same_change | heldout, depth2 | 12 | 12 | 0.000 | [0.000, 0.000] |
| same_change | heldout, depth3 | 5 | 5 | 0.033 | [0.000, 0.100] |
| same_change | heldout, singles | 30 | 18 | 0.005 | [-0.014, 0.028] |
| semantic | dev, singles | 40 | 25 | 0.193 | [0.089, 0.304] |
| semantic | heldout, all | 64 | 21 | 0.269 | [0.175, 0.363] |
| semantic | heldout, composites | 19 | 19 | 0.269 | [0.151, 0.385] |
| semantic | heldout, depth2 | 14 | 14 | 0.255 | [0.134, 0.378] |
| semantic | heldout, depth3 | 5 | 5 | 0.311 | [0.065, 0.580] |
| semantic | heldout, singles | 45 | 21 | 0.279 | [0.182, 0.374] |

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
- strata: DEV 0.010 (12); depth2 -0.008 (45); depth3 0.000 (5); long_methods 0.000 (31); panel -0.007 (19); probe_only -0.020 (19); short_methods -0.020 (19)
- constituent level (descriptive; assumes independent losses within a composite): 105 constituents, Gaffke p 0.0001, McNemar-type (Tango) p 0.0002 (0 losses, 1 gains); within-composite correlation of the differences 0.048, of the losses 0.017
- recall LM / rule: composites 0.611 / 0.377, singles 0.633 / 0.414; fault site listed 0.579
- adjusted Rand index LM / rule (composites): 0.550 / 0.507; record accuracy LM / rule: 0.486 / 0.251

## LID measures by arm, split and kind (primary representation)

| arm | split | kind | runs | pre-edit calls | sim (a1) | neighbour reward (a2) | combined sim (a3) | token-length control | determinable sub-calls | accuracy (correct/dispatched) |
|---|---|---|---|---|---|---|---|---|---|---|
| h0 | DEV/- | composite | 36 | 20.0 | 0.709 | 0.787 | 0.491 | 0.986 | 0 | n/a |
| h0 | DEV/- | single | 180 | 13.8 | 0.659 | 0.824 | n/a | 0.982 | 0 | n/a |
| h0 | HOLDOUT/- | single | 36 | 16.6 | 0.723 | 0.843 | n/a | 0.994 | 0 | n/a |
| h0 | PROSPECTIVE/confirmatory | composite | 57 | 30.2 | 0.714 | 0.778 | 0.404 | 0.995 | 0 | n/a |
| h0 | PROSPECTIVE/confirmatory | single | 135 | 17.1 | 0.698 | 0.768 | n/a | 0.991 | 0 | n/a |
| h0p | DEV/- | composite | 48 | 23.0 | 0.660 | 0.840 | 0.452 | 0.989 | 20 | 0.400 |
| h0p | DEV/- | single | 240 | 13.6 | 0.623 | 0.793 | n/a | 0.983 | 199 | 0.638 |
| h0p | HOLDOUT/- | single | 48 | 17.9 | 0.670 | 0.750 | n/a | 0.991 | 10 | 0.800 |
| h0p | PROSPECTIVE/confirmatory | composite | 76 | 29.3 | 0.645 | 0.754 | 0.398 | 0.982 | 16 | 0.438 |
| h0p | PROSPECTIVE/confirmatory | single | 180 | 17.1 | 0.652 | 0.720 | n/a | 0.991 | 22 | 0.773 |
| h0p-nohooks | DEV/- | single | 120 | 13.1 | 0.632 | 0.910 | n/a | 0.977 | 61 | 0.475 |
| h0p-unbounded | DEV/- | composite | 36 | 21.6 | 0.658 | 0.889 | 0.471 | 0.992 | 9 | 0.333 |
| h0p-unbounded | DEV/- | single | 180 | 13.1 | 0.622 | 0.839 | n/a | 0.986 | 125 | 0.560 |
| h0p-unbounded | HOLDOUT/- | single | 36 | 16.3 | 0.664 | 0.861 | n/a | 0.993 | 4 | 0.750 |
| h0p-unbounded | PROSPECTIVE/confirmatory | composite | 57 | 28.9 | 0.666 | 0.825 | 0.404 | 0.992 | 14 | 0.571 |
| h0p-unbounded | PROSPECTIVE/confirmatory | single | 135 | 17.0 | 0.663 | 0.832 | n/a | 0.990 | 15 | 0.800 |
| s1 | HOLDOUT/- | single | 36 | 17.6 | n/a | n/a | n/a | n/a | 9 | 0.556 |
| s1 | PROSPECTIVE/confirmatory | composite | 57 | 31.5 | n/a | n/a | 0.418 | n/a | 11 | 0.636 |
| s1 | PROSPECTIVE/confirmatory | single | 135 | 17.5 | n/a | n/a | n/a | n/a | 36 | 0.500 |
| s1-noprog | HOLDOUT/- | single | 36 | 16.9 | n/a | n/a | n/a | n/a | 0 | n/a |
| s1-noprog | PROSPECTIVE/confirmatory | composite | 57 | 30.7 | n/a | n/a | 0.423 | n/a | 0 | n/a |
| s1-noprog | PROSPECTIVE/confirmatory | single | 135 | 17.5 | n/a | n/a | n/a | n/a | 0 | n/a |
| stock | DEV/- | single | 120 | 13.6 | 0.664 | 0.735 | n/a | 0.988 | 0 | n/a |

## Sub-call accuracy (per dispatched sub-call)

| arm | invoked by | program | split | kind | locality | dispatched | answer rate | accuracy | answered-only | tasks |
|---|---|---|---|---|---|---|---|---|---|---|
| h0p | executor | decode_diagnostic | DEV | single | bounded | 19 | 1.000 | 0.947 | 0.947 | 15 |
| h0p | executor | decode_diagnostic | HOLDOUT | single | bounded | 4 | 1.000 | 1.000 | 1.000 | 2 |
| h0p | executor | decode_diagnostic | PROSPECTIVE | composite3 | bounded | 1 | 1.000 | 1.000 | 1.000 | 1 |
| h0p | executor | decode_diagnostic | PROSPECTIVE | single | bounded | 14 | 1.000 | 0.929 | 0.929 | 11 |
| h0p | executor | locate_entry_points | DEV | composite2 | bounded | 57 | 1.000 | 0.545 | 0.545 | 7 |
| h0p | executor | locate_entry_points | DEV | single | bounded | 120 | 1.000 | 0.694 | 0.694 | 12 |
| h0p | executor | locate_entry_points | HOLDOUT | single | bounded | 84 | 1.000 | 0.974 | 0.974 | 4 |
| h0p | executor | locate_entry_points | PROSPECTIVE | composite2 | bounded | 66 | 1.000 | 1.000 | 1.000 | 2 |
| h0p | executor | locate_entry_points | PROSPECTIVE | composite3 | bounded | 49 | 1.000 | 1.000 | 1.000 | 3 |
| h0p | executor | locate_entry_points | PROSPECTIVE | single | bounded | 167 | 1.000 | 0.962 | 0.962 | 4 |
| h0p | executor | profile_hotspots | DEV | single | bounded | 83 | 1.000 | 1.000 | 1.000 | 6 |
| h0p | executor | triage_build_log | DEV | single | bounded | 72 | 1.000 | 0.111 | 0.111 | 2 |
| h0p | hook | triage_build_log | DEV | composite2 | bounded | 20 | 1.000 | 0.400 | 0.400 | 5 |
| h0p | hook | triage_build_log | DEV | single | bounded | 25 | 1.000 | 0.240 | 0.240 | 11 |
| h0p | hook | triage_build_log | HOLDOUT | single | bounded | 6 | 1.000 | 0.500 | 0.500 | 3 |
| h0p | hook | triage_build_log | PROSPECTIVE | composite2 | bounded | 12 | 1.000 | 0.417 | 0.417 | 7 |
| h0p | hook | triage_build_log | PROSPECTIVE | composite3 | bounded | 3 | 1.000 | 0.333 | 0.333 | 1 |
| h0p | hook | triage_build_log | PROSPECTIVE | single | bounded | 8 | 1.000 | 0.000 | 0.000 | 5 |
| h0p-nohooks | executor | decode_diagnostic | DEV | single | bounded | 12 | 1.000 | 1.000 | 1.000 | 11 |
| h0p-nohooks | executor | locate_entry_points | DEV | single | bounded | 69 | 1.000 | 0.750 | 0.750 | 6 |
| h0p-nohooks | executor | profile_hotspots | DEV | single | bounded | 13 | 1.000 | 1.000 | 1.000 | 3 |
| h0p-nohooks | executor | triage_build_log | DEV | single | bounded | 36 | 1.000 | 0.111 | 0.111 | 2 |
| h0p-unbounded | executor | decode_diagnostic | DEV | composite2 | unbounded | 1 | 1.000 | 1.000 | 1.000 | 1 |
| h0p-unbounded | executor | decode_diagnostic | DEV | single | unbounded | 11 | 1.000 | 1.000 | 1.000 | 9 |
| h0p-unbounded | executor | decode_diagnostic | HOLDOUT | single | unbounded | 2 | 1.000 | 1.000 | 1.000 | 1 |
| h0p-unbounded | executor | decode_diagnostic | PROSPECTIVE | composite3 | unbounded | 3 | 1.000 | 1.000 | 1.000 | 1 |
| h0p-unbounded | executor | decode_diagnostic | PROSPECTIVE | single | unbounded | 9 | 1.000 | 1.000 | 1.000 | 7 |
| h0p-unbounded | executor | locate_entry_points | DEV | composite2 | unbounded | 13 | 1.000 | 0.857 | 0.857 | 4 |
| h0p-unbounded | executor | locate_entry_points | DEV | single | unbounded | 96 | 1.000 | 0.711 | 0.711 | 12 |
| h0p-unbounded | executor | locate_entry_points | HOLDOUT | single | unbounded | 24 | 1.000 | 0.889 | 0.889 | 3 |
| h0p-unbounded | executor | locate_entry_points | PROSPECTIVE | composite2 | unbounded | 34 | 1.000 | 1.000 | 1.000 | 1 |
| h0p-unbounded | executor | locate_entry_points | PROSPECTIVE | composite3 | unbounded | 20 | 1.000 | 1.000 | 1.000 | 2 |
| h0p-unbounded | executor | locate_entry_points | PROSPECTIVE | single | unbounded | 111 | 1.000 | 1.000 | 1.000 | 5 |
| h0p-unbounded | executor | profile_hotspots | DEV | single | unbounded | 40 | 1.000 | 1.000 | 1.000 | 7 |
| h0p-unbounded | executor | triage_build_log | DEV | single | unbounded | 54 | 1.000 | 0.111 | 0.111 | 2 |
| h0p-unbounded | hook | triage_build_log | DEV | composite2 | unbounded | 8 | 1.000 | 0.250 | 0.250 | 3 |
| h0p-unbounded | hook | triage_build_log | DEV | single | unbounded | 20 | 1.000 | 0.050 | 0.050 | 10 |
| h0p-unbounded | hook | triage_build_log | HOLDOUT | single | unbounded | 3 | 1.000 | 0.667 | 0.667 | 3 |
| h0p-unbounded | hook | triage_build_log | PROSPECTIVE | composite2 | unbounded | 8 | 1.000 | 0.250 | 0.250 | 5 |
| h0p-unbounded | hook | triage_build_log | PROSPECTIVE | composite3 | unbounded | 3 | 1.000 | 1.000 | 1.000 | 1 |
| h0p-unbounded | hook | triage_build_log | PROSPECTIVE | single | unbounded | 6 | 1.000 | 0.167 | 0.167 | 4 |
| s1 | executor | decode_diagnostic | HOLDOUT | single | bounded | 2 | 1.000 | 1.000 | 1.000 | 1 |
| s1 | executor | decode_diagnostic | PROSPECTIVE | composite2 | bounded | 4 | 1.000 | 1.000 | 1.000 | 1 |
| s1 | executor | decode_diagnostic | PROSPECTIVE | single | bounded | 7 | 1.000 | 0.857 | 0.857 | 4 |
| s1 | executor | locate_entry_points | HOLDOUT | single | bounded | 99 | 1.000 | 1.000 | 1.000 | 2 |
| s1 | executor | locate_entry_points | PROSPECTIVE | composite2 | bounded | 40 | 1.000 | 0.846 | 0.846 | 2 |
| s1 | executor | locate_entry_points | PROSPECTIVE | composite3 | bounded | 46 | 1.000 | 0.952 | 0.952 | 3 |
| s1 | executor | locate_entry_points | PROSPECTIVE | single | bounded | 149 | 1.000 | 0.933 | 0.933 | 8 |
| s1 | hook | triage_build_log | HOLDOUT | single | bounded | 8 | 1.000 | 0.250 | 0.250 | 5 |
| s1 | hook | triage_build_log | PROSPECTIVE | composite2 | bounded | 7 | 1.000 | 0.429 | 0.429 | 4 |
| s1 | hook | triage_build_log | PROSPECTIVE | single | bounded | 29 | 1.000 | 0.207 | 0.207 | 8 |

## ICC and variance components

- h0: heldout ICC 0.684 (64 tasks); DEV ICC 0.872 (72 tasks)
- h0p: heldout ICC 0.695 (64 tasks); DEV ICC 0.781 (72 tasks)
- h0p-unbounded: heldout ICC 0.783 (64 tasks); DEV ICC 0.713 (72 tasks)
- s1: heldout ICC 0.648 (64 tasks)
- s1-noprog: heldout ICC 0.717 (64 tasks)
- h0p-nohooks: DEV ICC 0.692 (60 tasks)
- stock: DEV ICC 0.651 (60 tasks)
- variance components (heldout): {"task": 0.6749, "arm": 0.0, "task_x_arm": 0.0377, "residual": 0.2873}
- variance components (DEV): fewer than 2 tasks complete in every arm

## LID coverage in natural use (descriptive; no floor)

| arm | split | kind | runs | runs with calls (all / executor / hooks) | covered (all / executor / hooks) | verified sub-calls per run (all / executor / hooks) | constituents covered (all / executor / hooks) |
|---|---|---|---|---|---|---|---|
| h0p | DEV/- | composite | 48 | 33 / 22 / 23 | 0.438 / 0.312 / 0.188 | 1.60 / 1.19 / 0.42 | 0.125 / 0.125 / 0.000 |
| h0p | DEV/- | single | 240 | 158 / 133 / 57 | 0.412 / 0.371 / 0.075 | 1.33 / 1.23 / 0.10 | n/a |
| h0p | HOLDOUT/- | single | 48 | 37 / 34 / 17 | 0.542 / 0.500 / 0.104 | 1.96 / 1.83 / 0.12 | n/a |
| h0p | PROSPECTIVE/confirmatory | composite | 76 | 58 / 34 / 49 | 0.382 / 0.316 / 0.158 | 1.72 / 1.53 / 0.20 | 0.070 / 0.070 / 0.006 |
| h0p | PROSPECTIVE/confirmatory | single | 180 | 108 / 91 / 39 | 0.378 / 0.367 / 0.033 | 1.05 / 1.01 / 0.04 | n/a |
| h0p-nohooks | DEV/- | single | 120 | 65 / 65 / 0 | 0.342 / 0.342 / 0.000 | 1.08 / 1.08 / 0.00 | n/a |
| h0p-unbounded | DEV/- | composite | 36 | 22 / 13 / 14 | 0.333 / 0.194 / 0.139 | 0.61 / 0.39 / 0.22 | 0.083 / 0.083 / 0.000 |
| h0p-unbounded | DEV/- | single | 180 | 107 / 84 / 38 | 0.394 / 0.322 / 0.083 | 1.23 / 1.12 / 0.11 | n/a |
| h0p-unbounded | HOLDOUT/- | single | 36 | 22 / 17 / 13 | 0.389 / 0.306 / 0.083 | 0.81 / 0.72 / 0.08 | n/a |
| h0p-unbounded | PROSPECTIVE/confirmatory | composite | 57 | 47 / 23 / 38 | 0.404 / 0.281 / 0.140 | 1.19 / 1.00 / 0.19 | 0.031 / 0.031 / 0.000 |
| h0p-unbounded | PROSPECTIVE/confirmatory | single | 135 | 80 / 62 / 37 | 0.363 / 0.333 / 0.037 | 0.93 / 0.89 / 0.04 | n/a |
| s1 | HOLDOUT/- | single | 36 | 28 / 22 / 16 | 0.500 / 0.417 / 0.167 | 3.03 / 2.81 / 0.22 | n/a |
| s1 | PROSPECTIVE/confirmatory | composite | 57 | 43 / 27 / 32 | 0.456 / 0.351 / 0.105 | 1.70 / 1.58 / 0.12 | 0.101 / 0.093 / 0.008 |
| s1 | PROSPECTIVE/confirmatory | single | 135 | 90 / 77 / 34 | 0.467 / 0.415 / 0.081 | 1.37 / 1.16 / 0.21 | n/a |

## Natural use (C2-E, descriptive by invoker)

| arm | invoked by | program calls | accepted | sub-calls dispatched | answered | accuracy (micro and fault site) | micro | fault site | same change (descriptive) |
|---|---|---|---|---|---|---|---|---|---|
| h0p | all | 748 | 1.000 | 810 | 810 | 0.562 | 0.625 | 0.303 | 0.839 |
| h0p | executor | 394 | 1.000 | 736 | 736 | 0.658 | 0.668 | 0.333 | 0.839 |
| h0p | hook | 354 | 1.000 | 74 | 74 | 0.311 | 0.514 | 0.275 | n/a |
| h0p-nohooks | all | 69 | 1.000 | 130 | 130 | 0.475 | 0.475 | 0.333 | 0.750 |
| h0p-nohooks | executor | 69 | 1.000 | 130 | 130 | 0.475 | 0.475 | 0.333 | 0.750 |
| h0p-unbounded | all | 507 | 0.998 | 466 | 466 | 0.491 | 0.575 | 0.464 | 0.838 |
| h0p-unbounded | executor | 239 | 1.000 | 418 | 418 | 0.597 | 0.597 | 0.593 | 0.838 |
| h0p-unbounded | hook | 268 | 0.996 | 48 | 48 | 0.229 | 0.521 | 0.345 | n/a |
| s1 | all | 327 | 1.000 | 391 | 391 | 0.393 | 0.536 | 0.474 | 0.960 |
| s1 | executor | 173 | 1.000 | 347 | 347 | 0.917 | 0.917 | n/a | 0.960 |
| s1 | hook | 154 | 1.000 | 44 | 44 | 0.250 | 0.432 | 0.474 | n/a |

## Descriptive

- hooks (h0p - h0p-nohooks, full pass, held-out): n/a n/a (fewer than 2 clusters with both h0p and h0p-nohooks)
- infrastructure failures by task kind: {"evaluation": {"composite2": {"dispatched": 344, "infra_errors": 0, "share": 0.0}, "composite3": {"dispatched": 80, "infra_errors": 0, "share": 0.0}, "single": {"dispatched": 1752, "infra_errors": 0, "share": 0.0}}, "probe": {"composite2": {"dispatched": 1316, "infra_errors": 0, "share": 0.0}, "composite2|bounded": {"dispatched": 658, "infra_errors": 0, "share": 0.0}, "composite2|unbounded": {"dispatched": 658, "infra_errors": 0, "share": 0.0}, "composite3": {"dispatched": 180, "infra_errors": 0, "share": 0.0}, "composite3|bounded": {"dispatched": 90, "infra_errors": 0, "share": 0.0}, "composite3|unbounded": {"dispatched": 90, "infra_errors": 0, "share": 0.0}, "single": {"dispatched": 2888, "infra_errors": 0, "share": 0.0}, "single|bounded": {"dispatched": 1444, "infra_errors": 0, "share": 0.0}, "single|unbounded": {"dispatched": 1444, "infra_errors": 0, "share": 0.0}}}
- probe program outcomes by side and program: {"dev|decode_diagnostic": {"accepted": 180, "skipped": 140}, "dev|locate_entry_points": {"accepted": 70, "skipped": 90}, "dev|profile_hotspots": {"skipped": 80}, "dev|triage_build_log": {"accepted": 128}, "heldout|decode_diagnostic": {"abstained": 6, "accepted": 642, "skipped": 336}, "heldout|locate_entry_points": {"accepted": 316, "skipped": 348}, "heldout|profile_hotspots": {"skipped": 246}, "heldout|triage_build_log": {"accepted": 484}}
- PROC-1:rec:s1-rec:f: n/a n/a (fewer than 2 clusters with both rec:s1 and rec:f)
- PROC-1:prep:s1-prep:f: n/a n/a (fewer than 2 clusters with both prep:s1 and prep:f)

_lid_telemetry's three-valued LID status embeds the run's own reward (neighbour-reward gap); it is never used as a predictor._
