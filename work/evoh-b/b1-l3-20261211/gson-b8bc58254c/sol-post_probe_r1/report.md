# Contrast report `cr:gson-b8bc58254c:rlm:59162136d8`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 2, 'turn_errors': 0})
- status: incomplete

## Per-run observations
- `base1`: run=gson-b8bc58254c-cal-medium; ok=True; t0_passed=True; steps=27; actions=27; errors=2; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered successfully in 27 steps; all five T0 gates passed. Added a static newJsonStringBuilder() returning an empty builder; 1 candidate test passed. Existing tree-string tests were executed. Every run reports the same regression summary: 1854 tests, 1 failing, 1 baseline failing, 0 regressions; the gate passed. This is a shared baseline-failure count, not evidence of an identified common failing-test signature or a new candidate failure. No ERROR event signature occurred in both candidates.
- `base2`: run=gson-b8bc58254c-stock2; ok=True; t0_passed=True; steps=15; actions=15; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered successfully in 15 steps; all five T0 gates passed. Added a receiver-serializing instance method independently of DOM; 2 candidate tests passed. Focused testing and test compilation were observed. Every run reports the same regression summary: 1854 tests, 1 failing, 1 baseline failing, 0 regressions; the gate passed. This is a shared baseline-failure count, not evidence of an identified common failing-test signature or a new candidate failure. No ERROR event signature occurred in both candidates.
- `inv1`: run=gson-b8bc58254c-sol-inv1; ok=True; t0_passed=True; steps=30; actions=30; errors=1; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered successfully in 30 steps (+3 versus base1, +15 versus base2); all five T0 gates passed and 2 candidate tests passed. Loaded java-change-review after a focused test, reopened the untracked test, reviewed tracked contents, ran existing tests, and reran affected tests after editing. Every run reports the same regression summary: 1854 tests, 1 failing, 1 baseline failing, 0 regressions; the gate passed. This is a shared baseline-failure count, not evidence of an identified common failing-test signature or a new candidate failure. No ERROR event signature occurred in both candidates.
- `dom1`: run=gson-b8bc58254c-sol-dom1; ok=True; t0_passed=True; steps=15; actions=15; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered successfully in 15 steps (-12 versus base1, equal to base2); all five T0 gates passed and 32 candidate tests passed. Loaded java-api-contract and implemented receiver serialization with toString() delegation. Base2 independently chose receiver serialization. Every run reports the same regression summary: 1854 tests, 1 failing, 1 baseline failing, 0 regressions; the gate passed. This is a shared baseline-failure count, not evidence of an identified common failing-test signature or a new candidate failure. No ERROR event signature occurred in both candidates.

## Harness edits
### `int:gson-b8bc58254c:r1:INV:01` — confounded (confidence 0.80)
- observed: Component `skills/java-change-review/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the review skill encouraged explicit closure checks. Its contribution cannot be separated from the co-deployed prompt; base1 already executed existing tests.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=+9.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-sol-inv1:0043:3feaaa8f17, ev:gson-b8bc58254c-sol-inv1:0047:39a51592cf, ev:gson-b8bc58254c-sol-inv1:0044:e39e45faa9, ev:gson-b8bc58254c-sol-inv1:0045:38e05bfaca, ev:gson-b8bc58254c-sol-inv1:0049:3760a47f38, sig:gson-b8bc58254c-sol-inv1:compile_error_prone:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:regression_tests:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:candidate_tests:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:error_prone_differential:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:bytecode_jdeps:a622f36a4c
- contradicting: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, ev:gson-b8bc58254c-cal-medium:0056:cb39a0bad0, sig:gson-b8bc58254c-cal-medium:compile_error_prone:9cf1da6501, sig:gson-b8bc58254c-cal-medium:regression_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:candidate_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:error_prone_differential:9cf1da6501, sig:gson-b8bc58254c-cal-medium:bytecode_jdeps:9cf1da6501, sig:gson-b8bc58254c-stock2:compile_error_prone:5ded56428a, sig:gson-b8bc58254c-stock2:regression_tests:5ded56428a, sig:gson-b8bc58254c-stock2:candidate_tests:5ded56428a, sig:gson-b8bc58254c-stock2:error_prone_differential:5ded56428a, sig:gson-b8bc58254c-stock2:bytecode_jdeps:5ded56428a
### `int:gson-b8bc58254c:r1:INV:02` — inconclusive (confidence 0.50)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the prompt cued the review-skill invocation. Observed ordering is compatible with that cue, but co-deployment and absent prompt-use evidence prevent individual attribution.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=+9.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-sol-inv1:0041:0f5dac3ecd, ev:gson-b8bc58254c-sol-inv1:0043:3feaaa8f17, sig:gson-b8bc58254c-sol-inv1:compile_error_prone:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:regression_tests:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:candidate_tests:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:error_prone_differential:a622f36a4c, sig:gson-b8bc58254c-sol-inv1:bytecode_jdeps:a622f36a4c
- contradicting: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, ev:gson-b8bc58254c-cal-medium:0056:cb39a0bad0, sig:gson-b8bc58254c-cal-medium:compile_error_prone:9cf1da6501, sig:gson-b8bc58254c-cal-medium:regression_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:candidate_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:error_prone_differential:9cf1da6501, sig:gson-b8bc58254c-cal-medium:bytecode_jdeps:9cf1da6501, sig:gson-b8bc58254c-stock2:compile_error_prone:5ded56428a, sig:gson-b8bc58254c-stock2:regression_tests:5ded56428a, sig:gson-b8bc58254c-stock2:candidate_tests:5ded56428a, sig:gson-b8bc58254c-stock2:error_prone_differential:5ded56428a, sig:gson-b8bc58254c-stock2:bytecode_jdeps:5ded56428a
### `int:gson-b8bc58254c:r1:DOM:01` — confounded (confidence 0.78)
- observed: Component `skills/java-api-contract/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the skill encouraged interpreting the missing API as a receiver-dependent conversion using existing serialization. The compiler symptom alone does not establish that contract; base2 is a counterexample to uniqueness.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=-6.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-sol-dom1:0001:27fb306e47, ev:gson-b8bc58254c-sol-dom1:0027:7960e9e998, ev:gson-b8bc58254c-sol-dom1:0002:2163254f53, sig:gson-b8bc58254c-sol-dom1:compile_error_prone:15160982c7, sig:gson-b8bc58254c-sol-dom1:regression_tests:15160982c7, sig:gson-b8bc58254c-sol-dom1:candidate_tests:15160982c7, sig:gson-b8bc58254c-sol-dom1:error_prone_differential:15160982c7, sig:gson-b8bc58254c-sol-dom1:bytecode_jdeps:15160982c7
- contradicting: ev:gson-b8bc58254c-stock2:0021:b001198b65, ev:gson-b8bc58254c-stock2:0029:4af3d2fc5c, ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, sig:gson-b8bc58254c-cal-medium:compile_error_prone:9cf1da6501, sig:gson-b8bc58254c-cal-medium:regression_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:candidate_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:error_prone_differential:9cf1da6501, sig:gson-b8bc58254c-cal-medium:bytecode_jdeps:9cf1da6501, sig:gson-b8bc58254c-stock2:compile_error_prone:5ded56428a, sig:gson-b8bc58254c-stock2:regression_tests:5ded56428a, sig:gson-b8bc58254c-stock2:candidate_tests:5ded56428a, sig:gson-b8bc58254c-stock2:error_prone_differential:5ded56428a, sig:gson-b8bc58254c-stock2:bytecode_jdeps:5ded56428a
### `int:gson-b8bc58254c:r1:DOM:02` — inconclusive (confidence 0.48)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the paired prompt cued early contract analysis. The trace cannot distinguish that contribution from the skill or independent model behavior; base2 reached a similar implementation without these edits.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=-6.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-sol-dom1:0001:27fb306e47, ev:gson-b8bc58254c-sol-dom1:0002:2163254f53, sig:gson-b8bc58254c-sol-dom1:compile_error_prone:15160982c7, sig:gson-b8bc58254c-sol-dom1:regression_tests:15160982c7, sig:gson-b8bc58254c-sol-dom1:candidate_tests:15160982c7, sig:gson-b8bc58254c-sol-dom1:error_prone_differential:15160982c7, sig:gson-b8bc58254c-sol-dom1:bytecode_jdeps:15160982c7
- contradicting: ev:gson-b8bc58254c-stock2:0021:b001198b65, ev:gson-b8bc58254c-stock2:0029:4af3d2fc5c, sig:gson-b8bc58254c-cal-medium:compile_error_prone:9cf1da6501, sig:gson-b8bc58254c-cal-medium:regression_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:candidate_tests:9cf1da6501, sig:gson-b8bc58254c-cal-medium:error_prone_differential:9cf1da6501, sig:gson-b8bc58254c-cal-medium:bytecode_jdeps:9cf1da6501, sig:gson-b8bc58254c-stock2:compile_error_prone:5ded56428a, sig:gson-b8bc58254c-stock2:regression_tests:5ded56428a, sig:gson-b8bc58254c-stock2:candidate_tests:5ded56428a, sig:gson-b8bc58254c-stock2:error_prone_differential:5ded56428a, sig:gson-b8bc58254c-stock2:bytecode_jdeps:5ded56428a

## Coverage gaps
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0011:82f5eadd2c; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0013:4b3c98f32b; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0015:02901487e8; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0017:d7612738f3; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0019:64c4760850; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0021:b001198b65; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0023:e7e8f4c91c; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0025:a9c013e3f3; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0027:bb65f00328; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-stock2:0029:4af3d2fc5c; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0002:690ec27d16; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0003:55481917a9; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0004:9a784933ea; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0006:5bef5032ba; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0008:ff3ab28d70; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0010:9ea39ad3c7; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0012:3130504667; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0014:a64fdb588d; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0016:e2ecbc2a4f; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0018:a65d568b60; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0020:50a8427b42; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0022:a03195dd0d; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0024:3dd4783427; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0026:5bc3fb5849; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0028:532fb94c27; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0030:307aaf9d5f; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0033:ee61f313fa; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0035:cc0f79a9c5; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0037:d678750576; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0039:f6f7120db4; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0041:0f5dac3ecd; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0044:e39e45faa9; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0045:38e05bfaca; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0047:39a51592cf; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0049:3760a47f38; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0052:4e7af803ac; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0054:562c602091; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0056:302bacd844; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0058:e56fb42b96; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0060:3ca3a857b4; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-inv1:0062:25687a800b; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0001:27fb306e47; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0002:2163254f53; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0003:14cae25c09; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0005:04d3365188; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0007:15a7fa4db5; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0009:dbdd42c562; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0011:09659e9b1b; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0013:1883ac6cfe; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0015:48b72fb736; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0017:345c2c29f6; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0020:fc99a5fdf4; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0022:7b81049b15; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0024:b9fdcfa4a1; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0026:415c75ded2; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0028:875981553e; retained in event_index.
- omitted: Display-only trajectory preview omitted: ev:gson-b8bc58254c-sol-dom1:0030:efe707e830; retained in event_index.
- omitted: Semantic interpretation unavailable for divergence slice 0
- omitted: Semantic interpretation unavailable for divergence slice 1
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-cal-medium:0053:f0ca6f4fcc omitted_chars=100
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-cal-medium:0042:07d4e634d4 omitted_chars=200
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65 omitted_chars=158
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-cal-medium:0045:eae176fbc2 omitted_chars=200
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-stock2:0018:0697e35f3c omitted_chars=200
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-stock2:0020:d29bde24a2 omitted_chars=200
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-stock2:0021:b001198b65 omitted_chars=200
- omitted: Sub-call excerpt shortened: ev:gson-b8bc58254c-stock2:0023:e7e8f4c91c omitted_chars=200
- omitted: Earlier stdout previews were truncated; bulk evidence remains in REPL variables.
- omitted: Bytecode API deltas were empty in all supplied change models; no bytecode-level contract conclusion is admitted.
- omitted: No T1 signal records or replicated leave-one-out ablations were supplied.
- omitted: No outcome-separating divergence exists: both supplied LCS divergences have outcomes_differ=false.
- omitted: root_turn_1:stdout_omitted=600_chars
- omitted: root_turn_2:stdout_omitted=10077_chars
- omitted: root_turn_4:stdout_omitted=7746_chars
- extraction failure: Divergence slice 0 JSON parse failed: Expecting value: line 1 column 1 (char 0)
- extraction failure: Divergence slice 1 JSON parse failed: Expecting value: line 1 column 1 (char 0)
