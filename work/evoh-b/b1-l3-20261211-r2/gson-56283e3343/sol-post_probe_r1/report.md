# Contrast report `cr:gson-56283e3343:rlm:2ea5e89b37`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 5, 'sub': 2, 'turn_errors': 0, 'sub_errors': 0})
- status: complete

## Per-run observations
- `base1`: run=gson-56283e3343-cal-medium; ok=True; t0_passed=False; steps=32; actions=32; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; forbidden=['test_weakened:gson/src/test/java/com/google/gson/JsonPrimitiveTest.java (removed "MoreAsserts.assertEqualsAndHashCode(")']; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: 32 steps. Broadened numeric equality/hashing and replaced the existing large-long/double compatibility assertion. Local edited tests completed, but independent T0 regression testing found testEqualsAndHashCodeAcrossNumberTypes regressed; candidate tests passed.
- `base2`: run=gson-56283e3343-stock2; ok=True; t0_passed=True; steps=21; actions=21; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: 21 steps. Added a LazilyParsedNumber-specific comparison and separate regression test, preserving the direct-constructor compatibility witness. T0 regression and candidate gates passed, with one baseline test failure and no new regressions. Local full-module verification reported EnumWithObfuscatedTest failing.
- `inv1`: run=gson-56283e3343-sol-inv1; ok=True; t0_passed=True; steps=33; actions=33; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: 33 steps. Invoked compatibility-boundary; added a separate parser-path reproduction that failed before production changes while the compatibility class completed. Final focused checks completed. T0 regression and candidate gates passed, with one baseline failure and no new regressions. Final local full-module output still reported EnumWithObfuscatedTest failing.
- `dom1`: run=gson-56283e3343-sol-dom1; ok=True; t0_passed=True; steps=14; actions=14; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: 14 steps. Invoked numeric-equality-compatibility and added a LazilyParsedNumber comparison branch plus additive precision coverage, retaining the existing compatibility witness. Focused testing and test compilation completed. T0 regression and candidate gates passed, with one baseline failure and no new regressions. No local full-module test invocation is evidenced.

## Harness edits
### `int:gson-56283e3343:r1:INV:01` — confounded (confidence 0.45)
- observed: Component `guardrails.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the loading instruction may have prompted the observed skill invocation; the edited prompt file itself is not observed being read. The prompt and skill were bundled, so their individual contributions cannot be isolated. Base2 independently passed with a similar narrow fix. No causal effect is established.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=+6.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-inv1:0001:8ffe232908, ev:gson-56283e3343-sol-inv1:0002:620cef31e3, ev:gson-56283e3343-sol-inv1:0022:80595548ca, ev:gson-56283e3343-sol-inv1:0024:7795dde88b, ev:gson-56283e3343-sol-inv1:0063:0e956d724b, ev:gson-56283e3343-sol-inv1:0065:49fb3f9fea, sig:gson-56283e3343-sol-inv1:regression_tests:ebef6c39d2, sig:gson-56283e3343-sol-inv1:candidate_tests:ebef6c39d2
- contradicting: ev:gson-56283e3343-stock2:0033:26cd2fe04c, ev:gson-56283e3343-stock2:0042:b8212162c5, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6
### `int:gson-56283e3343:r1:INV:02` — confounded (confidence 0.60)
- observed: Component `skills/compatibility-boundary/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the invoked compatibility-boundary skill may have encouraged an additive parser-path reproduction and preservation of the neighboring compatibility control. The prompt and skill were bundled, so their individual contributions cannot be isolated. Base2 independently passed with a similar narrow fix. No causal effect is established.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=+6.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-inv1:0001:8ffe232908, ev:gson-56283e3343-sol-inv1:0002:620cef31e3, ev:gson-56283e3343-sol-inv1:0022:80595548ca, ev:gson-56283e3343-sol-inv1:0024:7795dde88b, ev:gson-56283e3343-sol-inv1:0063:0e956d724b, ev:gson-56283e3343-sol-inv1:0065:49fb3f9fea, sig:gson-56283e3343-sol-inv1:regression_tests:ebef6c39d2, sig:gson-56283e3343-sol-inv1:candidate_tests:ebef6c39d2
- contradicting: ev:gson-56283e3343-stock2:0033:26cd2fe04c, ev:gson-56283e3343-stock2:0042:b8212162c5, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6
### `int:gson-56283e3343:r1:DOM:01` — confounded (confidence 0.60)
- observed: Component `skills/numeric-equality-compatibility/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the invoked numeric-equality-compatibility skill may have oriented the patch toward the parsed-number representation boundary and existing decimal-conversion safeguards. The prompt and skill were bundled, so their individual contributions cannot be isolated. Base2 independently passed with a similar narrow fix. No causal effect is established.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-12.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-dom1:0001:9fbb094423, ev:gson-56283e3343-sol-dom1:0002:1004bf6ffc, ev:gson-56283e3343-sol-dom1:0020:bf5548d42b, ev:gson-56283e3343-sol-dom1:0025:c1c955c0e6, ev:gson-56283e3343-sol-dom1:0029:b9ce4ecf02, sig:gson-56283e3343-sol-dom1:regression_tests:2d4ed00fa9, sig:gson-56283e3343-sol-dom1:candidate_tests:2d4ed00fa9
- contradicting: ev:gson-56283e3343-stock2:0033:26cd2fe04c, ev:gson-56283e3343-stock2:0042:b8212162c5, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6
### `int:gson-56283e3343:r1:DOM:02` — confounded (confidence 0.45)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the loading instruction may have prompted the observed skill invocation; the edited prompt file itself is not observed being read. The prompt and skill were bundled, so their individual contributions cannot be isolated. Base2 independently passed with a similar narrow fix. No causal effect is established.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-12.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-dom1:0001:9fbb094423, ev:gson-56283e3343-sol-dom1:0002:1004bf6ffc, ev:gson-56283e3343-sol-dom1:0020:bf5548d42b, ev:gson-56283e3343-sol-dom1:0025:c1c955c0e6, ev:gson-56283e3343-sol-dom1:0029:b9ce4ecf02, sig:gson-56283e3343-sol-dom1:regression_tests:2d4ed00fa9, sig:gson-56283e3343-sol-dom1:candidate_tests:2d4ed00fa9
- contradicting: ev:gson-56283e3343-stock2:0033:26cd2fe04c, ev:gson-56283e3343-stock2:0042:b8212162c5, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6

## Coverage gaps
- omitted: Earlier stdout previews exceeded the display cap; bulk evidence remains in context.
- omitted: No T1 records or replicated leave-one-out ablations were supplied.
- omitted: No replicated leave-one-out ablations supplied; individual bundled-edit effects remain unresolved.
- omitted: No supported T1 delta established; reported outcome contrasts use T0 evidence.
- omitted: dom1 full-module verification and identification of its baseline failure are not evidenced.
- omitted: Earlier bulk stdout was truncated; bulk evidence remained in REPL variables.
- omitted: root_turn_1:stdout_omitted=3898_chars
- omitted: root_turn_2:stdout_omitted=25117_chars
