# Contrast report `cr:gson-b8bc58254c:rlm:b5b2e0eec8`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 3, 'turn_errors': 0})
- status: complete

## Per-run observations
- `base1`: run=gson-b8bc58254c-cal-medium; ok=True; t0_passed=True; steps=27; actions=27; errors=2; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Added a public static empty-StringBuilder factory and reused it in toString(); focused checks passed. Encountered missing-file and external-directory read errors. Recorded ok=True, delivered=True, steps=27, mandatory T0 passed=True. All runs have passed T0 signals; regression summaries report one baseline failure and zero regressions. Thus a shared baseline-failing condition exists, not a shared newly failing gate.
- `base2`: run=gson-b8bc58254c-stock2; ok=True; t0_passed=True; steps=15; actions=15; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Added an instance newJsonStringBuilder() method, unlike the static implementations in base1 and both candidates; focused checks passed. Recorded ok=True, delivered=True, steps=15, mandatory T0 passed=True. All runs have passed T0 signals; regression summaries report one baseline failure and zero regressions. Thus a shared baseline-failing condition exists, not a shared newly failing gate.
- `inv1`: run=gson-b8bc58254c-opus-inv1; ok=True; t0_passed=True; steps=19; actions=19; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Loaded hidden-test-symptom, reproduced the missing-method compiler error before implementing a static factory, then passed focused checks. A templating error occurred during verification; the full-suite failure was accounted for as baseline-failing. Recorded ok=True, delivered=True, steps=19, mandatory T0 passed=True. All runs have passed T0 signals; regression summaries report one baseline failure and zero regressions. Thus a shared baseline-failing condition exists, not a shared newly failing gate.
- `dom1`: run=gson-b8bc58254c-opus-dom1; ok=True; t0_passed=True; steps=10; actions=10; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Loaded hidden-test-compile-error, implemented a static factory, and passed test compilation and selected tests. Recorded ok=True, delivered=True, steps=10, mandatory T0 passed=True. All runs have passed T0 signals; regression summaries report one baseline failure and zero regressions. Thus a shared baseline-failing condition exists, not a shared newly failing gate.

## Harness edits
### `int:gson-b8bc58254c:r1:INV:01` — confounded (confidence 0.68)
- observed: Component `skills/hidden-test-symptom/SKILL.md` observed in 3 candidate event(s).
- mechanism (hypothesis): Hypothesis: skill guidance may have structured diagnostic interpretation and verification. The first aligned divergence is skill loading versus baseline grep, but it is non-decisive: recorded outcomes agree. Skill and system-prompt changes are bundled, so their separate contributions cannot be inferred.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=-2.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-opus-inv1:0001:2cd008db24, ev:gson-b8bc58254c-opus-inv1:0002:f8f959cde8, ev:gson-b8bc58254c-opus-inv1:0021:35531322d3, ev:gson-b8bc58254c-opus-inv1:0023:e1e52ad66f, sig:gson-b8bc58254c-opus-inv1:compile_error_prone:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:regression_tests:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:candidate_tests:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:error_prone_differential:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:bytecode_jdeps:8ec1c4b52b
- contradicting: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, ev:gson-b8bc58254c-stock2:0021:b001198b65
### `int:gson-b8bc58254c:r1:INV:02` — confounded (confidence 0.68)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the system-prompt instruction may have prompted the initial skill load. The first aligned divergence is skill loading versus baseline grep, but it is non-decisive: recorded outcomes agree. Skill and system-prompt changes are bundled, so their separate contributions cannot be inferred.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=-2.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-opus-inv1:0021:35531322d3, ev:gson-b8bc58254c-opus-inv1:0023:e1e52ad66f, sig:gson-b8bc58254c-opus-inv1:compile_error_prone:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:regression_tests:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:candidate_tests:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:error_prone_differential:8ec1c4b52b, sig:gson-b8bc58254c-opus-inv1:bytecode_jdeps:8ec1c4b52b
- contradicting: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, ev:gson-b8bc58254c-stock2:0021:b001198b65
### `int:gson-b8bc58254c:r1:DOM:01` — confounded (confidence 0.68)
- observed: Component `skills/hidden-test-compile-error/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: skill guidance may have structured diagnostic interpretation and verification. The first aligned divergence is skill loading versus baseline grep, but it is non-decisive: recorded outcomes agree. Skill and system-prompt changes are bundled, so their separate contributions cannot be inferred.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=-11.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-opus-dom1:0001:c8d5457d7d, ev:gson-b8bc58254c-opus-dom1:0002:5a2138d014, ev:gson-b8bc58254c-opus-dom1:0012:ad2d1897ae, sig:gson-b8bc58254c-opus-dom1:compile_error_prone:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:regression_tests:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:candidate_tests:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:error_prone_differential:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:bytecode_jdeps:679c8b0b7b
- contradicting: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, ev:gson-b8bc58254c-stock2:0021:b001198b65
### `int:gson-b8bc58254c:r1:DOM:02` — confounded (confidence 0.68)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the system-prompt instruction may have prompted the initial skill load. The first aligned divergence is skill loading versus baseline grep, but it is non-decisive: recorded outcomes agree. Skill and system-prompt changes are bundled, so their separate contributions cannot be inferred.
- outcome association: Candidate pass_rate=1.00 vs base=1.00 (delta=+0.00); step_delta=-11.0
- intervention evidence: none (no ablation run)
- supporting: ev:gson-b8bc58254c-opus-dom1:0012:ad2d1897ae, sig:gson-b8bc58254c-opus-dom1:compile_error_prone:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:regression_tests:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:candidate_tests:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:error_prone_differential:679c8b0b7b, sig:gson-b8bc58254c-opus-dom1:bytecode_jdeps:679c8b0b7b
- contradicting: ev:gson-b8bc58254c-cal-medium:0043:b453d21b65, ev:gson-b8bc58254c-stock2:0021:b001198b65

## Coverage gaps
- omitted: Earlier-turn stdout was truncated; bulk context remains available and is inspected directly.
- omitted: Earlier stdout previews were truncated; all subsequent analysis uses context variables, not truncated stdout.
- omitted: inv1: semantic slice uses bounded excerpts; unrelated reads/search results are not delegated.
- omitted: dom1: semantic slice uses bounded excerpts; unrelated reads/search results are not delegated.
- omitted: No T1/hidden-test outcome records supplied; local T0 success is not hidden-test success.
- omitted: No replicated leave-one-out ablations supplied; individual edit effects remain unidentified.
- omitted: Earlier verbose stdout was truncated; bulk evidence remained in REPL variables.
- omitted: root_turn_1:stdout_omitted=6323_chars
- omitted: root_turn_3:stdout_omitted=20582_chars
- omitted: root_turn_5:stdout_omitted=1429_chars
