# Contrast report `cr:gson-56283e3343:rlm:c23d93f686`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 6, 'turn_errors': 0})
- status: complete

## Per-run observations
- `base1`: run=gson-56283e3343-cal-medium; ok=True; t0_passed=False; steps=32; actions=32; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; forbidden=['test_weakened:gson/src/test/java/com/google/gson/JsonPrimitiveTest.java (removed "MoreAsserts.assertEqualsAndHashCode(")']; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe | rlm: Delivered in 32 steps, but mandatory checks failed and an existing equality/hash assertion was weakened. Production changes included equals, hashCode, and new helpers. Tool execution success did not imply acceptance.
- `base2`: run=gson-56283e3343-stock2; ok=True; t0_passed=True; steps=21; actions=21; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Delivered in 21 steps and passed mandatory checks without forbidden edits. A narrower equals change and a separate parsed-number test passed the reported checks. The module-suite trajectory exposed an obfuscation failure; the final regression signal reported the baseline failure, not a new regression.
- `inv1`: run=gson-56283e3343-sol-inv1; ok=True; t0_passed=True; steps=33; actions=33; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Invoked compatibility-boundary at the first divergence from base1. Added a separate parser-path reproduction, observed its pre-fix failure, and preserved the existing JsonPrimitiveTest control. Delivered in 33 steps with mandatory checks passed and no forbidden edit. Broader production edits included equals, hashCode, getAsBigInteger, isIntegral, and helpers. Final signals passed with one baseline failure and zero regressions.
- `dom1`: run=gson-56283e3343-sol-dom1; ok=True; t0_passed=True; steps=14; actions=14; errors=0; signals=[compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=True; compile_error_prone=passed, regression_tests=passed, candidate_tests=passed, error_prone_differen | rlm: Invoked numeric-equality-compatibility at the first divergence from base1. Changed equals with a LazilyParsedNumber-specific decimal comparison and fallback, added parsed-number coverage, and retained the compatibility witness without changing hashCode. Delivered in 14 steps with mandatory checks passed and no forbidden edit. Final signals passed with one baseline failure and zero regressions. No failing signature or failing signal was established across every edited candidate.

## Harness edits
### `int:gson-56283e3343:r1:INV:01` — inconclusive (confidence 0.25)
- observed: Component `guardrails.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the routing instruction prompted the skill invocation. Invocation alone does not establish that the routing file was consumed or caused the result.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=+6.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-inv1:0001:8ffe232908, ev:gson-56283e3343-sol-inv1:0022:80595548ca, ev:gson-56283e3343-sol-inv1:0028:db898e7efc, sig:gson-56283e3343-sol-inv1:candidate_tests:ebef6c39d2, sig:gson-56283e3343-sol-inv1:regression_tests:ebef6c39d2, ev:gson-56283e3343-cal-medium:0001:1598e915d2, ev:gson-56283e3343-sol-inv1:0002:620cef31e3
- contradicting: sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6
### `int:gson-56283e3343:r1:INV:02` — confounded (confidence 0.60)
- observed: Component `skills/compatibility-boundary/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: separating the parser path from directly constructed numeric controls encouraged preserving compatibility coverage while fixing parsed-number precision. The broader implementation is an observed difference, not proof of this mechanism.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=+6.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-inv1:0001:8ffe232908, ev:gson-56283e3343-sol-inv1:0022:80595548ca, ev:gson-56283e3343-sol-inv1:0028:db898e7efc, sig:gson-56283e3343-sol-inv1:candidate_tests:ebef6c39d2, sig:gson-56283e3343-sol-inv1:regression_tests:ebef6c39d2, ev:gson-56283e3343-cal-medium:0001:1598e915d2, ev:gson-56283e3343-sol-inv1:0002:620cef31e3
- contradicting: sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6
### `int:gson-56283e3343:r1:DOM:01` — confounded (confidence 0.65)
- observed: Component `skills/numeric-equality-compatibility/SKILL.md` observed in 2 candidate event(s).
- mechanism (hypothesis): Hypothesis: the skill encouraged a representation-specific comparison rather than changing the established direct-number equality behavior. The resulting diff is consistent with, but does not establish, that explanation.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-12.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-dom1:0001:9fbb094423, ev:gson-56283e3343-sol-dom1:0027:22b0534f27, sig:gson-56283e3343-sol-dom1:candidate_tests:2d4ed00fa9, sig:gson-56283e3343-sol-dom1:regression_tests:2d4ed00fa9, ev:gson-56283e3343-cal-medium:0001:1598e915d2, ev:gson-56283e3343-sol-dom1:0002:1004bf6ffc
- contradicting: sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6
### `int:gson-56283e3343:r1:DOM:02` — inconclusive (confidence 0.25)
- observed: Component `systemprompt.md` edited (procedure); no direct invocation event matched.
- mechanism (hypothesis): Hypothesis: the routing instruction prompted the skill invocation. The bundled skill and routing edits cannot be separated by these trajectories.
- outcome association: Candidate pass_rate=1.00 vs base=0.50 (delta=+0.50); step_delta=-12.5
- intervention evidence: none (no ablation run)
- supporting: ev:gson-56283e3343-sol-dom1:0001:9fbb094423, ev:gson-56283e3343-sol-dom1:0027:22b0534f27, sig:gson-56283e3343-sol-dom1:candidate_tests:2d4ed00fa9, sig:gson-56283e3343-sol-dom1:regression_tests:2d4ed00fa9, ev:gson-56283e3343-cal-medium:0001:1598e915d2, ev:gson-56283e3343-sol-dom1:0002:1004bf6ffc
- contradicting: sig:gson-56283e3343-stock2:candidate_tests:1fa4b947a6, sig:gson-56283e3343-stock2:regression_tests:1fa4b947a6

## Coverage gaps
- omitted: Earlier stdout displays were truncated; bulk context remains available and is inspected through bounded slices.
- omitted: root_turn_1:stdout_omitted=17737_chars
- omitted: root_turn_2:stdout_omitted=3333_chars
- omitted: root_turn_3:stdout_omitted=7738_chars
- omitted: root_turn_4:stdout_omitted=2478_chars
