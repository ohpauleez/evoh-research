# Contrast report `cr:gson-7dd3383124:rlm:6daa98b959`

- analyzer: `b1-v2-rlm-harness-cg-adaptive-notes-7c71fa39` (root=github-copilot/gpt-6.1-sol#high, sub=github-copilot/gpt-6-luna#medium, calls={'root': 6, 'sub': 3, 'turn_errors': 2})
- status: incomplete

## Failures shared by every run
- signal_failed:regression_tests

## Per-run observations
- `base1`: run=gson-7dd3383124-cal-medium; ok=True; t0_passed=False; steps=36; actions=36; errors=0; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe
- `base2`: run=gson-7dd3383124-stock2; ok=True; t0_passed=False; steps=34; actions=34; errors=1; signals=[compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differential=passed, bytecode_jdeps=passed]; summary=mandatory_passed=False; compile_error_prone=passed, regression_tests=failed, candidate_tests=passed, error_prone_differe

## Coverage gaps
- omitted: run:base1:skipped_clean_base
- omitted: run:base2:skipped_clean_base
- omitted: root_turn_1:stdout_omitted=1501_chars
- extraction failure: repl_no_final_answer_within_root_turns
- extraction failure: repl_turn_4:meout
    exec(code, ns, ns)  # noqa: S102 - intentional REPL
    ^^^^^^^^^^^^^^^^^^
  File "<string>", line 81
    ``````repl
    ^
SyntaxError: invalid syntax
- extraction failure: repl_turn_6:imeout
    exec(code, ns, ns)  # noqa: S102 - intentional REPL
    ^^^^^^^^^^^^^^^^^^
  File "<string>", line 5, in <module>
IndexError: list index out of range
