# Pilot B report (development evidence; not confirmatory)

- inputs: 94 evaluation runs (pilotb-a1-main, pilotb-a2-secondary), 600 probe calls (pilotb-c-probe), labels True, 1119 reference runs; triple band rule: addendum band
- sources: triple_hard 3; triple_easy 3; pilot_pair 4; real_commit 6; hard_fault 3; hard_raf 2

## a. Difficulty per source

| source | tasks (clusters) | arm | runs | pass rate | Wilson 95% | cluster bootstrap 95% | tasks never / always passed | wall-capped share |
|---|---|---|---|---|---|---|---|---|
| all | 21 (16) | h0 | 42 | 0.691 | [0.540, 0.809] | [0.406, 0.781] | 4 / 12 | 0.000 |
| all | 21 (16) | h0p | 42 | 0.524 | [0.377, 0.666] | [0.281, 0.656] | 7 / 8 | 0.000 |
| all | 21 (16) | h0p-nohooks | 5 | 0.800 | [0.376, 0.964] | [0.250, 1.000] | 1 / 4 | 0.000 |
| all | 21 (16) | stock | 5 | 0.600 | [0.231, 0.882] | [0.250, 1.000] | 2 / 3 | 0.000 |
| triple_hard | 3 (2) | h0 | 6 | 1.000 | [0.610, 1.000] | [1.000, 1.000] | 0 / 3 | 0.000 |
| triple_hard | 3 (2) | h0p | 6 | 0.333 | [0.097, 0.700] | [0.000, 1.000] | 2 / 1 | 0.000 |
| triple_hard | 3 (2) | h0p-nohooks | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| triple_hard | 3 (2) | stock | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| triple_easy | 3 (2) | h0 | 6 | 1.000 | [0.610, 1.000] | [1.000, 1.000] | 0 / 3 | 0.000 |
| triple_easy | 3 (2) | h0p | 6 | 1.000 | [0.610, 1.000] | [1.000, 1.000] | 0 / 3 | 0.000 |
| triple_easy | 3 (2) | h0p-nohooks | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| triple_easy | 3 (2) | stock | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| pilot_pair | 4 (4) | h0 | 8 | 0.500 | [0.215, 0.785] | [0.000, 1.000] | 2 / 2 | 0.000 |
| pilot_pair | 4 (4) | h0p | 8 | 0.500 | [0.215, 0.785] | [0.000, 1.000] | 2 / 2 | 0.000 |
| pilot_pair | 4 (4) | h0p-nohooks | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| pilot_pair | 4 (4) | stock | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| real_commit | 6 (6) | h0 | 12 | 0.583 | [0.320, 0.807] | [0.333, 0.833] | 1 / 2 | 0.000 |
| real_commit | 6 (6) | h0p | 12 | 0.500 | [0.254, 0.746] | [0.250, 0.750] | 1 / 1 | 0.000 |
| hard_fault | 3 (3) | h0 | 6 | 0.667 | [0.300, 0.903] | [0.000, 1.000] | 1 / 2 | 0.000 |
| hard_fault | 3 (3) | h0p | 6 | 0.333 | [0.097, 0.700] | [0.000, 1.000] | 2 / 1 | 0.000 |
| hard_fault | 3 (3) | h0p-nohooks | 1 | 1.000 | [0.206, 1.000] | n/a | 0 / 1 | 0.000 |
| hard_fault | 3 (3) | stock | 1 | 0.000 | [0.000, 0.793] | n/a | 1 / 0 | 0.000 |
| hard_raf | 2 (2) | h0 | 4 | 0.500 | [0.150, 0.850] | [0.500, 0.500] | 0 / 0 | 0.000 |
| hard_raf | 2 (2) | h0p | 4 | 0.500 | [0.150, 0.850] | [0.500, 0.500] | 0 / 0 | 0.000 |
| hard_raf | 2 (2) | h0p-nohooks | 1 | 0.000 | [0.000, 0.793] | n/a | 1 / 0 | 0.000 |
| hard_raf | 2 (2) | stock | 1 | 0.000 | [0.000, 0.793] | n/a | 1 / 0 | 0.000 |

## b. Arm contrasts, paired by task (development evidence)

| contrast | source | tasks | estimate | 95% cluster bootstrap | better / worse / tied |
|---|---|---|---|---|---|
| h0p - h0 | all | 21 | -0.125 | [-0.281, 0.000] | 0 / 4 / 17 |
| h0p - h0 | triple_hard | 3 | -0.500 | [-1.000, 0.000] | 0 / 2 / 1 |
| h0p - h0 | triple_easy | 3 | 0.000 | [0.000, 0.000] | 0 / 0 / 3 |
| h0p - h0 | pilot_pair | 4 | 0.000 | [0.000, 0.000] | 0 / 0 / 4 |
| h0p - h0 | real_commit | 6 | -0.083 | [-0.250, 0.000] | 0 / 1 / 5 |
| h0p - h0 | hard_fault | 3 | -0.333 | [-1.000, 0.000] | 0 / 1 / 2 |
| h0p - h0 | hard_raf | 2 | 0.000 | [0.000, 0.000] | 0 / 0 / 2 |
| h0p - h0p-nohooks | all | 5 | 0.125 | [0.000, 0.375] | 1 / 0 / 4 |
| h0p - h0p-nohooks | triple_hard | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - h0p-nohooks | triple_easy | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - h0p-nohooks | pilot_pair | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - h0p-nohooks | hard_fault | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - h0p-nohooks | hard_raf | 1 | 0.500 | n/a | 1 / 0 / 0 |
| h0p - stock | all | 5 | 0.250 | [0.000, 0.500] | 2 / 0 / 3 |
| h0p - stock | triple_hard | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - stock | triple_easy | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - stock | pilot_pair | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p - stock | hard_fault | 1 | 1.000 | n/a | 1 / 0 / 0 |
| h0p - stock | hard_raf | 1 | 0.500 | n/a | 1 / 0 / 0 |
| h0p-nohooks - h0 | all | 5 | -0.125 | [-0.375, 0.000] | 0 / 1 / 4 |
| h0p-nohooks - h0 | triple_hard | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p-nohooks - h0 | triple_easy | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p-nohooks - h0 | pilot_pair | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p-nohooks - h0 | hard_fault | 1 | 0.000 | n/a | 0 / 0 / 1 |
| h0p-nohooks - h0 | hard_raf | 1 | -0.500 | n/a | 0 / 1 / 0 |

## c. Variance and replicates

| arm | tasks | runs | task ICC | var between | var within |
|---|---|---|---|---|---|
| h0 | 21 | 42 | 0.462 | 0.102 | 0.119 |
| h0p | 21 | 42 | 0.447 | 0.116 | 0.143 |
| h0p-nohooks | 5 | 5 | n/a | n/a | n/a |
| stock | 5 | 5 | n/a | n/a | n/a |

MDE of a paired h0p − h0 contrast (two-sided, power 0.8, tasks independent):

| tasks | replicates | MDE nominal | MDE alpha/7 |
|---|---|---|---|
| 21 | 1 | 0.331 | 0.433 |
| 21 | 2 | 0.235 | 0.307 |
| 21 | 3 | 0.193 | 0.252 |
| 40 | 1 | 0.234 | 0.300 |
| 40 | 2 | 0.166 | 0.213 |
| 40 | 3 | 0.136 | 0.175 |
| 64 | 1 | 0.183 | 0.233 |
| 64 | 2 | 0.130 | 0.166 |
| 64 | 3 | 0.106 | 0.136 |

## d. Compositionality gap

- triples (Stage A A4 and Stage A' A'3 DEV singles): h0 gamma -0.125 over 6; h0p gamma 0.048 over 6; h0p-nohooks gamma -1.000 over 2; stock gamma -1.000 over 2
  - gson-composed-01fb3124f3: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 1.000 vs product 1.000 (arm-matched); h0p-nohooks p 1.000 vs product 1.000 (arm-matched); stock p 1.000 vs product 1.000 (arm-matched); addendum pooled product 1.000
  - gson-composed-41f2dccd8d: h0 p 1.000 vs product 0.333 (arm-matched); h0p p 1.000 vs product 0.600 (arm-matched); h0p-nohooks p 1.000 vs product 0.000 (arm-matched); stock p 1.000 vs product 0.000 (arm-matched); addendum pooled product 0.417
  - gson-composed-9631acaf82: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 0.000 vs product 0.200 (arm-matched); addendum pooled product 0.500
  - gson-composed-bf761a8c4b: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 1.000 vs product 1.000 (arm-matched); addendum pooled product 1.000
  - gson-composed-c9962c47ee: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 1.000 vs product 1.000 (arm-matched); addendum pooled product 1.000
  - gson-composed-d122f0f2e9: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 0.000 vs product 0.400 (arm-matched); addendum pooled product 0.667
- pilot_pairs (pilot singles in A5, A8 and A'3): h0 gamma 0.143 over 4; h0p gamma 0.222 over 4; h0p-nohooks gamma 0.000 over 1; stock gamma 0.000 over 1
  - gson-composed-10c403b62b: h0 p 0.000 vs product 0.000 (arm-matched); h0p p 0.000 vs product 0.000 (arm-matched)
  - gson-composed-57b3a34da2: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 1.000 vs product 1.000 (arm-matched)
  - gson-composed-65b44f81be: h0 p 0.000 vs product 0.333 (arm-matched); h0p p 0.000 vs product 0.571 (arm-matched)
  - gson-composed-d63d3ddddd: h0 p 1.000 vs product 1.000 (arm-matched); h0p p 1.000 vs product 1.000 (arm-matched); h0p-nohooks p 1.000 vs product 1.000 (pooled over arms); stock p 1.000 vs product 1.000 (arm-matched)

## e. Timing and cost

| source | arm | runs | wall_s mean / median / p90 | median / Stage A′ median (same tasks and arm) | unit elapsed median | cost mean | per 100 runs: cost, wall hours (parallel 4) |
|---|---|---|---|---|---|---|---|
| all | h0 | 42 | 167 / 141 / 285 | 1.24 (n 5) | 315 | 0.0158 | 1.58, 1.16 |
| all | h0p | 42 | 169 / 164 / 289 | 1.71 (n 14) | 316 | 0.0168 | 1.68, 1.18 |
| all | h0p-nohooks | 5 | 157 / 142 / 188 | 1.00 (n 2) | 330 | 0.0131 | 1.31, 1.09 |
| all | stock | 5 | 201 / 170 / 352 | n/a (n 0) | 389 | 0.0199 | 1.99, 1.40 |
| triple_hard | h0 | 6 | 267 / 310 / 354 | n/a (n 0) | 469 | 0.0296 | 2.96, 1.85 |
| triple_hard | h0p | 6 | 222 / 218 / 300 | n/a (n 0) | 334 | 0.0308 | 3.08, 1.54 |
| triple_hard | h0p-nohooks | 1 | 128 / 128 / 128 | n/a (n 0) | 330 | 0.0167 | 1.67, 0.89 |
| triple_hard | stock | 1 | 170 / 170 / 170 | n/a (n 0) | 389 | 0.0184 | 1.84, 1.18 |
| triple_easy | h0 | 6 | 129 / 128 / 143 | n/a (n 0) | 288 | 0.0105 | 1.05, 0.90 |
| triple_easy | h0p | 6 | 133 / 124 / 192 | n/a (n 0) | 278 | 0.0126 | 1.26, 0.93 |
| triple_easy | h0p-nohooks | 1 | 141 / 141 / 141 | n/a (n 0) | 255 | 0.0098 | 0.98, 0.98 |
| triple_easy | stock | 1 | 96 / 96 / 96 | n/a (n 0) | 372 | 0.0081 | 0.81, 0.67 |
| pilot_pair | h0 | 8 | 163 / 180 / 210 | n/a (n 0) | 344 | 0.0169 | 1.69, 1.13 |
| pilot_pair | h0p | 8 | 190 / 193 / 309 | 1.38 (n 4) | 334 | 0.0187 | 1.87, 1.32 |
| pilot_pair | h0p-nohooks | 1 | 142 / 142 / 142 | n/a (n 0) | 316 | 0.0120 | 1.20, 0.98 |
| pilot_pair | stock | 1 | 85 / 85 / 85 | n/a (n 0) | 262 | 0.0082 | 0.82, 0.59 |
| real_commit | h0 | 12 | 129 / 106 / 199 | n/a (n 0) | 302 | 0.0103 | 1.03, 0.90 |
| real_commit | h0p | 12 | 148 / 137 / 225 | n/a (n 0) | 300 | 0.0101 | 1.01, 1.03 |
| hard_fault | h0 | 6 | 197 / 176 / 321 | 1.54 (n 3) | 334 | 0.0220 | 2.20, 1.37 |
| hard_fault | h0p | 6 | 159 / 179 / 209 | 2.47 (n 6) | 334 | 0.0191 | 1.91, 1.11 |
| hard_fault | h0p-nohooks | 1 | 175 / 175 / 175 | 1.18 (n 1) | 419 | 0.0137 | 1.37, 1.21 |
| hard_fault | stock | 1 | 453 / 453 / 453 | n/a (n 0) | 669 | 0.0496 | 4.96, 3.14 |
| hard_raf | h0 | 4 | 145 / 134 / 214 | 1.19 (n 2) | 316 | 0.0085 | 0.85, 1.00 |
| hard_raf | h0p | 4 | 182 / 123 / 356 | 1.34 (n 4) | 319 | 0.0152 | 1.52, 1.27 |
| hard_raf | h0p-nohooks | 1 | 197 / 197 / 197 | 1.46 (n 1) | 463 | 0.0133 | 1.33, 1.37 |
| hard_raf | stock | 1 | 200 / 200 / 200 | n/a (n 0) | 486 | 0.0150 | 1.50, 1.39 |
- reference wall_s, Stage A and A′ DEV singles: h0 median 90; h0p median 92; h0p-nohooks median 68; h0p-unbounded median 103; stock median 104

## f. Program engagement

| source | arm | runs | with executor calls | with hook calls | verified sub-calls per run (all / executor / hooks) | covered |
|---|---|---|---|---|---|---|
| all | h0 | 42 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| all | h0p | 42 | 21 | 22 | 1.71 / 1.26 / 0.45 | 0.548 |
| all | h0p-nohooks | 5 | 3 | 0 | 0.80 / 0.80 / 0.00 | 0.200 |
| all | stock | 5 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| triple_hard | h0 | 6 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| triple_hard | h0p | 6 | 2 | 5 | 3.50 / 2.67 / 0.83 | 0.833 |
| triple_hard | h0p-nohooks | 1 | 1 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| triple_hard | stock | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| triple_easy | h0 | 6 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| triple_easy | h0p | 6 | 2 | 5 | 1.33 / 0.67 / 0.67 | 0.667 |
| triple_easy | h0p-nohooks | 1 | 1 | 0 | 4.00 / 4.00 / 0.00 | 1.000 |
| triple_easy | stock | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| pilot_pair | h0 | 8 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| pilot_pair | h0p | 8 | 7 | 5 | 3.50 / 3.00 / 0.50 | 0.875 |
| pilot_pair | h0p-nohooks | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| pilot_pair | stock | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| real_commit | h0 | 12 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| real_commit | h0p | 12 | 5 | 3 | 0.67 / 0.67 / 0.00 | 0.167 |
| hard_fault | h0 | 6 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| hard_fault | h0p | 6 | 2 | 3 | 0.83 / 0.17 / 0.67 | 0.667 |
| hard_fault | h0p-nohooks | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| hard_fault | stock | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| hard_raf | h0 | 4 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| hard_raf | h0p | 4 | 3 | 1 | 0.50 / 0.00 / 0.50 | 0.250 |
| hard_raf | h0p-nohooks | 1 | 1 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |
| hard_raf | stock | 1 | 0 | 0 | 0.00 / 0.00 / 0.00 | 0.000 |

## g. Stream track B (and S1 on the same tasks)

| stream | task | cost | wall_s | base outcomes | runs by kind (runs, mean reward) | selected | derived | re-execution | programs vs start tree (selected tree) |
|---|---|---|---|---|---|---|---|---|---|
- pilot_b: start tree current seed, same id as the stream's start tree; archive 0 trees, 0 with program edits, 0 with hooks policy edits
| s1_same_tasks | gson-56283e3343 | 3.22 | 9008 | [0.0, 0.0] | ablation 10, 1.00; addition 8, 0.62; base 2, 0.00; candidate 3, 1.00; candidate_replicate 1, 1.00; reexecution 2, 1.00 | candidate_replicate | True | [1.0, 1.0] | added 0, edited 0, removed 0, hooks absent |
| s1_same_tasks | gson-fault-4a3a8e2586 | 3.84 | 19667 | [0.0, 0.0] | ablation 10, 0.80; base 2, 0.00; candidate 3, 1.00; candidate_replicate 1, 1.00 | candidate | True | [] | added 0, edited 0, removed 0, hooks absent |
- s1_same_tasks: start tree a tree of the stream with the start tree's id; archive 7 trees, 0 with program edits, 0 with hooks policy edits

## h. Probe track C

| source and locality | calls | infra errors | sub-calls per task | deadline refusal rate | determinable micro / semantic | fault-site accuracy (n) | same-change accuracy (n), balanced | triage on composites: records per call, reach |
|---|---|---|---|---|---|---|---|---|
| hard_fault|bounded | 44 | 0 | 12.0 | 0.000 | 1.000 / 1.000 | 0.917 (12) | 0.000 (16), n/a | n/a, n/a |
| hard_fault|unbounded | 44 | 0 | 12.0 | 0.000 | 1.000 / 1.000 | 1.000 (12) | 0.000 (16), n/a | n/a, n/a |
| hard_raf|bounded | 28 | 0 | 6.0 | 0.000 | 1.000 / 1.000 | 1.000 (2) | 1.000 (4), n/a | n/a, n/a |
| hard_raf|unbounded | 28 | 0 | 6.0 | 0.000 | 1.000 / 1.000 | 1.000 (2) | 1.000 (4), n/a | n/a, n/a |
| real_commit|bounded | 84 | 0 | 4.7 | 0.000 | 1.000 / 0.000 | n/a (0) | n/a (0), n/a | n/a, n/a |
| real_commit|unbounded | 84 | 0 | 4.7 | 0.000 | 1.000 / 0.000 | n/a (0) | n/a (0), n/a | n/a, n/a |
| triple_easy|bounded | 72 | 0 | 43.0 | 0.240 | 0.981 / 1.000 | 0.537 (80) | 1.000 (24), n/a | 10.33, 1.000 |
| triple_easy|unbounded | 72 | 0 | 56.0 | 0.000 | 0.986 / 1.000 | 0.692 (120) | 1.000 (24), n/a | 10.33, 1.000 |
| triple_hard|bounded | 72 | 0 | 44.7 | 0.000 | 0.962 / 1.000 | 0.637 (80) | 0.733 (30), 0.500 | 6.67, 1.000 |
| triple_hard|unbounded | 72 | 0 | 44.7 | 0.000 | 0.962 / 1.000 | 0.787 (80) | 0.733 (30), 0.500 | 6.67, 1.000 |
| dev_singles|bounded | 960 | 0 | 13.3 | 0.014 | 0.981 / 0.987 | 0.718 (294) | 0.649 (174), 0.554 | n/a, n/a |
| dev_singles|unbounded | 960 | 1 | 13.8 | 0.000 | 0.982 / 0.988 | 0.910 (322) | 0.649 (174), 0.554 | n/a, n/a |

## i. Implications for Stage B (numbers; thresholds are the operator's)

| decision | measurement | group | value | interval | threshold |
|---|---|---|---|---|---|
| sources | pass rate h0p | triple_hard | 0.333 | [0.097, 0.700] | — |
| sources | pass rate h0 | triple_hard | 1.000 | [0.610, 1.000] | — |
| sources | pass rate h0p | triple_easy | 1.000 | [0.610, 1.000] | — |
| sources | pass rate h0 | triple_easy | 1.000 | [0.610, 1.000] | — |
| sources | pass rate h0p | pilot_pair | 0.500 | [0.215, 0.785] | — |
| sources | pass rate h0 | pilot_pair | 0.500 | [0.215, 0.785] | — |
| sources | pass rate h0p | real_commit | 0.500 | [0.254, 0.746] | — |
| sources | pass rate h0 | real_commit | 0.583 | [0.320, 0.807] | — |
| sources | pass rate h0p | hard_fault | 0.333 | [0.097, 0.700] | — |
| sources | pass rate h0 | hard_fault | 0.667 | [0.300, 0.903] | — |
| sources | pass rate h0p | hard_raf | 0.500 | [0.150, 0.850] | — |
| sources | pass rate h0 | hard_raf | 0.500 | [0.150, 0.850] | — |
| effect size and arms | h0p - h0 | all | -0.125 | [-0.281, 0.000] | — |
| effect size and arms | h0p - h0p-nohooks | all | 0.125 | [0.000, 0.375] | — |
| effect size and arms | h0p - stock | all | 0.250 | [0.000, 0.500] | — |
| replicates | task ICC h0p | all | 0.447 | n/a | — |
| replicates | task ICC h0 | all | 0.462 | n/a | — |
| replicates | MDE h0p - h0 at alpha/7, r = 1 | 64 tasks | 0.233 | n/a | — |
| replicates | MDE h0p - h0 at alpha/7, r = 2 | 64 tasks | 0.166 | n/a | — |
| replicates | MDE h0p - h0 at alpha/7, r = 3 | 64 tasks | 0.136 | n/a | — |
| compositionality gap | gamma h0p | triples | 0.048 | n/a | — |
| compositionality gap | gamma h0p | pilot_pairs | 0.222 | n/a | — |
| caps and budget | median wall_s h0p | all | 163.856 | n/a | — |
| caps and budget | cost per 100 runs h0p | all | 1.681 | n/a | — |
| caps and budget | median wall_s / reference median, h0 | hard_fault | 1.545 | n/a | — |
| caps and budget | median wall_s / reference median, h0p | hard_fault | 2.468 | n/a | — |
| caps and budget | median wall_s / reference median, h0p-nohooks | hard_fault | 1.184 | n/a | — |
| caps and budget | median wall_s / reference median, h0 | hard_raf | 1.193 | n/a | — |
| caps and budget | median wall_s / reference median, h0p | hard_raf | 1.335 | n/a | — |
| caps and budget | median wall_s / reference median, h0p-nohooks | hard_raf | 1.464 | n/a | — |
| caps and budget | share wall-capped h0 | all | 0.000 | n/a | — |
| caps and budget | share wall-capped h0p | all | 0.000 | n/a | — |
| caps and budget | share wall-capped h0p-nohooks | all | 0.000 | n/a | — |
| caps and budget | share wall-capped stock | all | 0.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | hard_fault|bounded | 0.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | hard_fault|unbounded | 0.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | hard_raf|bounded | 0.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | hard_raf|unbounded | 0.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | real_commit|bounded | 0.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | real_commit|unbounded | 0.000 | n/a | — |
| CG-M at depth 3 | reach | triple_easy|bounded | 1.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | triple_easy|bounded | 0.240 | n/a | — |
| CG-M at depth 3 | reach | triple_easy|unbounded | 1.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | triple_easy|unbounded | 0.000 | n/a | — |
| CG-M at depth 3 | reach | triple_hard|bounded | 1.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | triple_hard|bounded | 0.000 | n/a | — |
| CG-M at depth 3 | reach | triple_hard|unbounded | 1.000 | n/a | — |
| CG-M at depth 3 | deadline refusal rate | triple_hard|unbounded | 0.000 | n/a | — |
