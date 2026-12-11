# Contrast report `cr:gson-7dd3383124:rlm:34a095b323`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 2, 'turn_errors': 0})
- status: complete

## Per-run observations
- `base1`: run=gson-7dd3383124-cal-medium; ok=True; t0_passed=False; steps=36; actions=36; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered, but T0 regression testing found 4 regressions plus 1 baseline failure; candidate tests passed (169 tests). Original surrogate-message assertions were changed. Reported steps=36; delivered=True. Every run's regression summary retains one baseline failure; this is not a shared failing mandatory gate among the improved runs.
- `base2`: run=gson-7dd3383124-stock2; ok=True; t0_passed=False; steps=34; actions=34; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered, but T0 regression testing found 3 regressions plus 1 baseline failure; candidate tests passed (169 tests). Original surrogate-message assertions were changed. Reported steps=34; delivered=True. Every run's regression summary retains one baseline failure; this is not a shared failing mandatory gate among the improved runs.
- `inv1`: run=gson-7dd3383124-sol-inv1; ok=True; t0_passed=True; steps=22; actions=22; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Loaded test-contract-triage, preserved original assertions, and added strict skipValue validation and regression coverage. T0 found 0 regressions and 1 baseline failure; 169 candidate tests passed. The requested diagnostic change remained explicitly unresolved. Reported steps=22; delivered=True. Every run's regression summary retains one baseline failure; this is not a shared failing mandatory gate among the improved runs.
- `dom1`: run=gson-7dd3383124-sol-dom1; ok=True; t0_passed=True; steps=20; actions=20; errors=2; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Loaded java-parser-contracts, preserved original assertions, and added streaming surrogate validation for skipValue with rejection and valid-pair tests. T0 found 0 regressions and 1 baseline failure; 170 candidate tests passed. The requested diagnostic change remained explicitly unresolved. Reported steps=20; delivered=True. Every run's regression summary retains one baseline failure; this is not a shared failing mandatory gate among the improved runs.

## Harness edits
### `int:gson-7dd3383124:r1:INV:01` — confounded (confidence 0.75)
- observed: Component `skills/test-contract-triage/SKILL.md` observed in 3 candidate event(s).
- mechanism (hypothesis): Hypothesis: the skill's compatibility-oracle guidance may have encouraged preserving existing assertions and addressing the independently supported skipping gap.
- outcome association: Candidate pass_rate=1.00 vs base=0.00 (delta=+1.00); step_delta=-13.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-sol-inv1:0001:6f485431ca, ev:gson-7dd3383124-sol-inv1:0002:931adb8d00, ev:gson-7dd3383124-sol-inv1:0028:d03b0f4950, sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae, sig:gson-7dd3383124-sol-inv1:regression_tests:18cb07a9ec, sig:gson-7dd3383124-sol-inv1:candidate_tests:18cb07a9ec
- contradicting: ev:gson-7dd3383124-sol-inv1:0046:04ed893237
### `int:gson-7dd3383124:r1:INV:02` — confounded (confidence 0.55)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the prompt may have encouraged the observed early skill invocation, which may have supported compatibility-preserving triage.
- outcome association: Candidate pass_rate=1.00 vs base=0.00 (delta=+1.00); step_delta=-13.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-sol-inv1:0001:6f485431ca, ev:gson-7dd3383124-sol-inv1:0002:931adb8d00, ev:gson-7dd3383124-sol-inv1:0028:d03b0f4950, sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae, sig:gson-7dd3383124-sol-inv1:regression_tests:18cb07a9ec, sig:gson-7dd3383124-sol-inv1:candidate_tests:18cb07a9ec
- contradicting: ev:gson-7dd3383124-sol-inv1:0046:04ed893237
### `int:gson-7dd3383124:r1:DOM:01` — confounded (confidence 0.75)
- observed: Component `skills/java-parser-contracts/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the skill's compatibility-oracle guidance may have encouraged preserving existing assertions and addressing the independently supported skipping gap.
- outcome association: Candidate pass_rate=1.00 vs base=0.00 (delta=+1.00); step_delta=-15.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-sol-dom1:0001:54133fc0e1, ev:gson-7dd3383124-sol-dom1:0002:c8c49c40db, sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae, sig:gson-7dd3383124-sol-dom1:regression_tests:1e497f4a64, sig:gson-7dd3383124-sol-dom1:candidate_tests:1e497f4a64
- contradicting: ev:gson-7dd3383124-sol-dom1:0042:a712551181
### `int:gson-7dd3383124:r1:DOM:02` — confounded (confidence 0.55)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the prompt may have encouraged the observed early skill invocation, which may have supported compatibility-preserving triage.
- outcome association: Candidate pass_rate=1.00 vs base=0.00 (delta=+1.00); step_delta=-15.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-sol-dom1:0001:54133fc0e1, ev:gson-7dd3383124-sol-dom1:0002:c8c49c40db, sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae, sig:gson-7dd3383124-sol-dom1:regression_tests:1e497f4a64, sig:gson-7dd3383124-sol-dom1:candidate_tests:1e497f4a64
- contradicting: ev:gson-7dd3383124-sol-dom1:0042:a712551181

## Coverage gaps
- omitted: Earlier inspection stdout exceeded the 20,000-character cap; complete evidence remains in context.
- omitted: No T1 records or replicated leave-one-out ablations are supplied; neither is inferred.
- omitted: No independent T1 or replicated leave-one-out ablation slices were supplied; per-edit causal attribution remains unavailable.
- omitted: root_turn_1:stdout_omitted=10945_chars
- omitted: root_turn_3:stdout_omitted=13466_chars
- omitted: root_turn_5:stdout_omitted=585_chars
