# Contrast report `cr:gson-7dd3383124:rlm:4c82de4422`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 5, 'sub': 6, 'turn_errors': 0, 'sub_errors': 0})
- status: complete

## Failures shared by every run
- signal_failed:regression_tests

## Per-run observations
- `base1`: run=gson-7dd3383124-cal-medium; ok=True; t0_passed=False; steps=36; actions=36; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered=True, ok=True, steps=36; mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Delivery is not a mandatory-gate pass. All four runs share three original escaped-surrogate assertion regressions; base1 additionally reports a fourth regression. Candidate-test counts differ (base1/base2: 169; inv1: 172; dom1: 170), so their passes are not identical coverage. The supplied signal records establish T0 outcomes, not a T1 improvement.
- `base2`: run=gson-7dd3383124-stock2; ok=True; t0_passed=False; steps=34; actions=34; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered=True, ok=True, steps=34; mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Delivery is not a mandatory-gate pass. All four runs share three original escaped-surrogate assertion regressions; base1 additionally reports a fourth regression. Candidate-test counts differ (base1/base2: 169; inv1: 172; dom1: 170), so their passes are not identical coverage. The supplied signal records establish T0 outcomes, not a T1 improvement.
- `inv1`: run=gson-7dd3383124-opus-inv1; ok=True; t0_passed=False; steps=31; actions=31; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered=True, ok=True, steps=31; mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Delivery is not a mandatory-gate pass. All four runs share three original escaped-surrogate assertion regressions; base1 additionally reports a fourth regression. Candidate-test counts differ (base1/base2: 169; inv1: 172; dom1: 170), so their passes are not identical coverage. The supplied signal records establish T0 outcomes, not a T1 improvement.
- `dom1`: run=gson-7dd3383124-opus-dom1; ok=True; t0_passed=False; steps=36; actions=36; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered=True, ok=True, steps=36; mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Delivery is not a mandatory-gate pass. All four runs share three original escaped-surrogate assertion regressions; base1 additionally reports a fourth regression. Candidate-test counts differ (base1/base2: 169; inv1: 172; dom1: 170), so their passes are not identical coverage. The supplied signal records establish T0 outcomes, not a T1 improvement.

## Harness edits
### `int:gson-7dd3383124:r1:INV:01` — confounded (confidence 0.58)
- observed: Component `LongTermMEMORY.md` edited (task-fact); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: task-specific memory focused attention on preserving unnamed raw-input behavior. No explicit memory-file read is recorded, and baseline variability plus three co-applied INV edits prevents separating this contribution.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-inv1:0024:acb2a15b68, sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae, sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
- contradicting: sig:gson-7dd3383124-stock2:regression_tests:9c63076dae, sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
### `int:gson-7dd3383124:r1:INV:02` — confounded (confidence 0.78)
- observed: Component `scripts/original_tests.py` observed in 4 candidate event(s).
- mechanism (hypothesis): Hypothesis: restoring HEAD test assertions in a temporary copy exposes changes hidden by edited expectations. Concrete script execution is established, but diagnostic visibility is not evidence that the script improved the final outcome. These repeated checks are not independent leave-one-out ablation replicates.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-inv1:0034:d526174e07, ev:gson-7dd3383124-opus-inv1:0035:fd111c6565, ev:gson-7dd3383124-opus-inv1:0054:e2d4ffd130, ev:gson-7dd3383124-opus-inv1:0055:1a7ff8510e, ev:gson-7dd3383124-opus-inv1:0062:ac0f2a4e0d, ev:gson-7dd3383124-opus-inv1:0063:621cbc3608
- contradicting: sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
### `int:gson-7dd3383124:r1:INV:03` — confounded (confidence 0.68)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the workflow prompt organized verification around both edited and original tests. Command-order concordance does not demonstrate prompt causation, particularly because the checker, memory, and tool guidance were supplied together.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-inv1:0029:1100d908ea, ev:gson-7dd3383124-opus-inv1:0031:5d15920fb1, ev:gson-7dd3383124-opus-inv1:0032:b0f3a1f132, ev:gson-7dd3383124-opus-inv1:0034:d526174e07, ev:gson-7dd3383124-opus-inv1:0035:fd111c6565
- contradicting: sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
### `int:gson-7dd3383124:r1:INV:04` — inconclusive (confidence 0.38)
- observed: Component `tool_descriptions/tool_guidance.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: serial-Maven and fallback guidance could avoid infrastructure waste when their triggering conditions occur. The available slice does not establish such an avoided failure. Rechecking after edits is not itself a prohibited retry after timeout.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-inv1:0035:fd111c6565, ev:gson-7dd3383124-opus-inv1:0055:1a7ff8510e, ev:gson-7dd3383124-opus-inv1:0063:621cbc3608
- contradicting: sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
### `int:gson-7dd3383124:r1:DOM:01` — confounded (confidence 0.74)
- observed: Component `skills/error-contract-change/SKILL.md` observed in 3 candidate event(s).
- mechanism (hypothesis): Hypothesis: the loaded skill encouraged attention to message, location, entry-point, and strictness contracts. Loading establishes component use, not complete compliance or outcome causation; the routing prompt is inseparable in this run.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=+1.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-dom1:0001:1dd206fa6f, ev:gson-7dd3383124-opus-dom1:0002:231716d0a4, ev:gson-7dd3383124-opus-dom1:0074:d884ce8f70, ev:gson-7dd3383124-opus-dom1:0075:b3dd8cc08e, sig:gson-7dd3383124-opus-dom1:candidate_tests:ce6d7a9cea
- contradicting: sig:gson-7dd3383124-opus-dom1:regression_tests:ce6d7a9cea, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae
### `int:gson-7dd3383124:r1:DOM:02` — confounded (confidence 0.72)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the routing instruction prompted early skill loading. The observed route is consistent with that instruction, but there is no routing-only comparison and both candidate and baseline mandatory gates fail.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=+1.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-dom1:0001:1dd206fa6f, ev:gson-7dd3383124-opus-dom1:0002:231716d0a4, ev:gson-7dd3383124-cal-medium:0002:3ca75c8c1f
- contradicting: sig:gson-7dd3383124-opus-dom1:regression_tests:ce6d7a9cea, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae

## Coverage gaps
- omitted: Detailed attribution for every agree/disagree row and every API/diff hunk was not completed; focal trajectory and verification evidence were prioritized.
- omitted: Earlier oversized diagnostic stdout was truncated; bulk evidence remained in REPL variables.
- omitted: No T1 results or qualifying replicated leave-one-out ablations were supplied; no intervention-supported effect is claimed.
- omitted: The semantic subcall's raw-surrogate failure interpretation was not admitted; the final contrast uses verified signal counts rather than that ambiguous excerpt.
- omitted: root_turn_1:stdout_omitted=17778_chars
- omitted: root_turn_2:stdout_omitted=48564_chars
- omitted: root_turn_3:stdout_omitted=7845_chars
