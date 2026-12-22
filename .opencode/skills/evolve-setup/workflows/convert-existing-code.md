# Convert existing code

Read the user's interfaces, tests and build before choosing paths. Copy a seed
without changing their working code. Mark the editable implementation with paired
line-comment `EVOLVE-BLOCK-START`/`END` markers, keeping interfaces and harness
protected. Or select `editable = "whole"` explicitly. Every seed has the same
candidate paths; by default its protected bytes match the primary seed.

Wrap the existing test runner in the evaluator protocol: execute produces
untrusted outputs; score validates constraints before scoring. Ensure all hidden
tests are score-only/final inputs, not context. Add a known bad implementation
and a tolerance/hard-coding trap. Run validation before the first search. Never
change evaluator inputs during a run: that changes identity and requires a fork
or a new task/run.
