# Visibility control v1: offline direct-method evaluation

Runs: 210 from 21 tasks (18 groups); lambda = 0.05.
Excluded (outside the v1 action set or unlabelled): {'rqa1/always_on': 21, 'rqa1/plain_summary': 21, 'rqa1/selective_tools': 21}.

| policy | DM mean reward [95% CI] | minus `none` [95% CI] | observed-cell mean [95% CI] (n) |
|---|---|---|---|
| fixed:none | 0.4289 [0.2951, 0.5536] | 0.0 [0.0, 0.0] | 0.45 [0.2516, 0.6484] (21) |
| fixed:view | 0.4083 [0.2796, 0.5266] | -0.0206 [-0.0465, 0.0085] | 0.4081 [0.2382, 0.5796] (21) |
| fixed:lessons | 0.3794 [0.2632, 0.4843] | -0.0495 [-0.0749, -0.0243] | 0.3849 [0.2033, 0.5725] (21) |
| fixed:view+lessons | 0.2542 [0.1503, 0.3493] | -0.1747 [-0.2127, -0.1304] | 0.2571 [0.0872, 0.4247] (21) |
| learned:contextual-v1 | 0.3816 [0.2646, 0.4917] | -0.0473 [-0.0652, -0.0264] | 0.3782 [0.2108, 0.5478] (21) |
| learned:greedy | 0.4454 [0.3242, 0.5579] | 0.0165 [0.0024, 0.0387] | 0.3588 [0.1647, 0.5563] (21) |

Best fixed arm: `none`. No-op acceptable: True. Recommended default: `none`.

Caveat: Phase 4 RQ-A1 and Experience 2x2 rendered per-turn state into the system prompt; v1 places it after the history (p4b's after-history placement covers only 4 tasks). The factorial design observed arms deterministically (no randomized propensities), and both studies ran H0 only, so stratum and prior-outcome features are constant. DM values of the learned policies are optimistic: the same cross-fitted outcome model chooses and scores their actions, so compare them with the observed-cell values, which do not use the model. The offline DM estimate is indicative only (acceptance level 3); a no-op policy is an acceptable result.
