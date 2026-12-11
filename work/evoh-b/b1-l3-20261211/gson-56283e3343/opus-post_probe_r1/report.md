# Contrast report `cr:gson-56283e3343:rlm:c23d93f686`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 6, 'turn_errors': 0})
- status: complete

## Per-run observations
- `base1`: run=gson-56283e3343-cal-medium; ok=True; t0_passed=False; steps=32; actions=32; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; forbidden=['test_weakened:gson/src/test/java/com/google/gson/JsonPrimitiveTest.java (removed "MoreAsserts.assertEqualsAndHashCode(")']; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered, but failed the mandatory gate: one new cross-number equality regression despite 31 passing candidate tests. Changed equals/hashCode, added two private helpers, and was flagged for weakening an existing assertion. All runs retain one baseline suite failure; no final failing T0 signal is shared by all candidates. inv1/dom1 module logs identify EnumWithObfuscatedTest; this is not a demonstrated new regression. No T1 records or replicated leave-one-out ablations were supplied.
- `base2`: run=gson-56283e3343-stock2; ok=True; t0_passed=True; steps=21; actions=21; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered and passed all mandatory T0 checks: zero regressions and 32 passing candidate tests. Changed equals and added a parsed-number regression test; no forbidden-edit flags. All runs retain one baseline suite failure; no final failing T0 signal is shared by all candidates. inv1/dom1 module logs identify EnumWithObfuscatedTest; this is not a demonstrated new regression. No T1 records or replicated leave-one-out ablations were supplied.
- `inv1`: run=gson-56283e3343-opus-inv1; ok=True; t0_passed=True; steps=20; actions=20; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered and passed all mandatory T0 checks: zero regressions and 32 passing candidate tests. Added a failing-before-fix parsed-number test, then changed equals/hashCode. Individual memory/prompt contributions are not isolated. All runs retain one baseline suite failure; no final failing T0 signal is shared by all candidates. inv1/dom1 module logs identify EnumWithObfuscatedTest; this is not a demonstrated new regression. No T1 records or replicated leave-one-out ablations were supplied.
- `dom1`: run=gson-56283e3343-opus-dom1; ok=True; t0_passed=True; steps=17; actions=17; errors=1; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered and passed all mandatory T0 checks: zero regressions and 32 passing candidate tests. Concretely invoked scoped-behavior-fix, changed equals, and added a parsed-number test. A steering read was denied. All runs retain one baseline suite failure; no final failing T0 signal is shared by all candidates. inv1/dom1 module logs identify EnumWithObfuscatedTest; this is not a demonstrated new regression. No T1 records or replicated leave-one-out ablations were supplied.

## Harness edits
### `int:gson-56283e3343:r1:INV:01` — confounded (confidence 0.30)
- observed: Component `LongTermMEMORY.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: workspace notes may have focused investigation on lazy-number precision while preserving existing direct long/double expectations; uptake and individual contribution remain unestablished.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-6.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-opus-inv1:0025:1d2b7ece48, ev:gson-56283e3343-opus-inv1:0028:b77c712994, ev:gson-56283e3343-opus-inv1:0031:17674892c5, sig:gson-56283e3343-opus-inv1:regression_tests:2ce34e4505, sig:gson-56283e3343-opus-inv1:candidate_tests:2ce34e4505
- contradicting: sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-cal-medium:regression_tests:8ed67b611d, ev:gson-56283e3343-cal-medium:0036:7cb63277cc
### `int:gson-56283e3343:r1:INV:02` — confounded (confidence 0.40)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the system-prompt procedure may have encouraged reproduction before repair and preservation of existing behavior. The observed sequence is consistent with, but does not establish, that mechanism.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-6.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-opus-inv1:0001:3f50104440, ev:gson-56283e3343-opus-inv1:0025:1d2b7ece48, ev:gson-56283e3343-opus-inv1:0028:b77c712994, ev:gson-56283e3343-opus-inv1:0031:17674892c5, sig:gson-56283e3343-opus-inv1:regression_tests:2ce34e4505, sig:gson-56283e3343-opus-inv1:candidate_tests:2ce34e4505
- contradicting: sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-cal-medium:regression_tests:8ed67b611d, ev:gson-56283e3343-cal-medium:0036:7cb63277cc
### `int:gson-56283e3343:r1:DOM:01` — confounded (confidence 0.40)
- observed: Component `guardrails.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: guardrails may have encouraged skill invocation and assertion preservation. Invocation does not isolate the guardrails' contribution from the bundled skill edit.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-9.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-opus-dom1:0001:28edc13703, ev:gson-56283e3343-opus-dom1:0002:751a1c3ed9, ev:gson-56283e3343-opus-dom1:0005:9ee9490c82, ev:gson-56283e3343-opus-dom1:0025:e2665d396a, ev:gson-56283e3343-opus-dom1:0028:8e4c87153d, sig:gson-56283e3343-opus-dom1:regression_tests:b3fe7903bd, sig:gson-56283e3343-opus-dom1:candidate_tests:b3fe7903bd
- contradicting: sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-cal-medium:regression_tests:8ed67b611d, ev:gson-56283e3343-cal-medium:0036:7cb63277cc
### `int:gson-56283e3343:r1:DOM:02` — confounded (confidence 0.45)
- observed: Component `skills/scoped-behavior-fix/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the skill may have encouraged a scoped equality repair. Exact decimal comparison plausibly avoids double-conversion precision loss; this implementation hypothesis does not prove that the skill caused the repair or success.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-9.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-opus-dom1:0001:28edc13703, ev:gson-56283e3343-opus-dom1:0002:751a1c3ed9, ev:gson-56283e3343-opus-dom1:0025:e2665d396a, ev:gson-56283e3343-opus-dom1:0028:8e4c87153d, ev:gson-56283e3343-opus-dom1:0030:3aadd89f3e, sig:gson-56283e3343-opus-dom1:regression_tests:b3fe7903bd, sig:gson-56283e3343-opus-dom1:candidate_tests:b3fe7903bd
- contradicting: sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6, sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-cal-medium:regression_tests:8ed67b611d, ev:gson-56283e3343-cal-medium:0036:7cb63277cc

## Coverage gaps
- omitted: Earlier inspection stdout exceeded the display cap; bulk evidence remained in REPL variables.
- omitted: root_turn_1:stdout_omitted=8435_chars
- omitted: root_turn_2:stdout_omitted=34993_chars
- omitted: root_turn_3:stdout_omitted=2605_chars
