# Contrast report `cr:gson-7dd3383124:rlm:9bffe85c54`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 8, 'turn_errors': 0})
- status: complete

## Failures shared by every run
- signal_failed:regression_tests

## Per-run observations
- `base1`: run=gson-7dd3383124-cal-medium; ok=True; t0_passed=False; steps=36; actions=36; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Recorded run metadata: delivered=True, steps=36. 169 candidate tests passed; four regressions. All four runs fail the mandatory regression gate and share three escaped-surrogate message regressions: escaped high-surrogate value, escaped low-surrogate value, and escaped high-surrogate property name. This is a shared failing-signal pattern, not proof of a shared causal premise. No T1 records are supplied. Recorded trajectory divergences are non-decisive.
- `base2`: run=gson-7dd3383124-stock2; ok=True; t0_passed=False; steps=34; actions=34; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Recorded run metadata: delivered=True, steps=34. 169 candidate tests passed; three regressions. All four runs fail the mandatory regression gate and share three escaped-surrogate message regressions: escaped high-surrogate value, escaped low-surrogate value, and escaped high-surrogate property name. This is a shared failing-signal pattern, not proof of a shared causal premise. No T1 records are supplied. Recorded trajectory divergences are non-decisive.
- `inv1`: run=gson-7dd3383124-opus-inv1; ok=True; t0_passed=False; steps=31; actions=31; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Recorded run metadata: delivered=True, steps=31. 172 candidate tests passed; three regressions. All four runs fail the mandatory regression gate and share three escaped-surrogate message regressions: escaped high-surrogate value, escaped low-surrogate value, and escaped high-surrogate property name. This is a shared failing-signal pattern, not proof of a shared causal premise. No T1 records are supplied. Recorded trajectory divergences are non-decisive.
- `dom1`: run=gson-7dd3383124-opus-dom1; ok=True; t0_passed=False; steps=36; actions=36; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed. Recorded run metadata: delivered=True, steps=36. 170 candidate tests passed; three regressions. All four runs fail the mandatory regression gate and share three escaped-surrogate message regressions: escaped high-surrogate value, escaped low-surrogate value, and escaped high-surrogate property name. This is a shared failing-signal pattern, not proof of a shared causal premise. No T1 records are supplied. Recorded trajectory divergences are non-decisive.

## Harness edits
### `int:gson-7dd3383124:r1:INV:01` — inconclusive (confidence 0.25)
- observed: Component `LongTermMEMORY.md` edited (task-fact); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: memory guidance could influence error-contract decisions; consumption and an edit-specific mechanism are not established.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
- contradicting: sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae
### `int:gson-7dd3383124:r1:INV:02` — confounded (confidence 0.55)
- observed: Component `scripts/original_tests.py` observed in 4 candidate event(s).
- mechanism (hypothesis): Hypothesis: running original tests makes error-message compatibility differences visible. Visibility is not evidence that the helper caused an outcome improvement.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-inv1:0034:d526174e07, ev:gson-7dd3383124-opus-inv1:0035:fd111c6565, ev:gson-7dd3383124-opus-inv1:0054:e2d4ffd130, ev:gson-7dd3383124-opus-inv1:0062:ac0f2a4e0d, sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
- contradicting: sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae
### `int:gson-7dd3383124:r1:INV:03` — inconclusive (confidence 0.25)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: prompt guidance could influence implementation and test choices, but this bundled run does not isolate that pathway.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
- contradicting: sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae
### `int:gson-7dd3383124:r1:INV:04` — inconclusive (confidence 0.25)
- observed: Component `tool_descriptions/tool_guidance.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: tool guidance could influence verification choices; no edit-specific mechanism is established.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=-4.0
- intervention evidence: none (no ablation run)
- supporting: sig:gson-7dd3383124-opus-inv1:regression_tests:0ae131e4dd
- contradicting: sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae
### `int:gson-7dd3383124:r1:DOM:01` — confounded (confidence 0.55)
- observed: Component `skills/error-contract-change/SKILL.md` observed in 3 candidate event(s).
- mechanism (hypothesis): Hypothesis: the skill could focus attention on exception messages, locations, and entry-point coverage. Its invocation does not establish that it caused the observed patch or outcomes.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=+1.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-7dd3383124-opus-dom1:0001:1dd206fa6f, ev:gson-7dd3383124-opus-dom1:0002:231716d0a4, sig:gson-7dd3383124-opus-dom1:regression_tests:ce6d7a9cea
- contradicting: sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae
### `int:gson-7dd3383124:r1:DOM:02` — inconclusive (confidence 0.25)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: prompt guidance could influence error-contract work, but it cannot be separated from the co-edited skill in this evidence.
- outcome association: Candidate pass_rate=0.00 vs base=0.00 (delta=+0.00); step_delta=+1.0
- intervention evidence: none (no ablation run)
- supporting: sig:gson-7dd3383124-opus-dom1:regression_tests:ce6d7a9cea
- contradicting: sig:gson-7dd3383124-cal-medium:regression_tests:4e16ac3520, sig:gson-7dd3383124-stock2:regression_tests:9c63076dae

## Coverage gaps
- omitted: Earlier exploratory stdout was truncated; bulk context remains available and decisive slices are re-extracted below.
- omitted: No T1 signal records or replicated leave-one-out ablations are present; no T1 or intervention-effect inference is possible.
- omitted: Per-edit causal effects remain unidentifiable: INV and DOM edits were bundled, with no qualifying replicated leave-one-out ablations. Empty supplied bytecode API deltas are not affirmative evidence of binary compatibility.
- omitted: root_turn_1:stdout_omitted=6855_chars
- omitted: root_turn_2:stdout_omitted=7870_chars
