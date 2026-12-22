# Python function

Use `asta evolve init TASK --template python-function --json`. Read the generated
Python harness before adapting the interface. It runs the candidate in a child
`python -I`, serves oracle calls over a pipe and counts them in the parent; keep
the counter and private oracle state outside candidate code. Execute writes JSON
to `{exec_out}`; trusted score validates it and writes `{out}/result.json`.

Define reproducible seeded instances, finite outputs, explicit validity gates and
one maximize/minimize score. Set time, memory, file and output limits. Put all
development scorer/data files in `evaluate.inputs`, and only public files needed
by the child in `execute_inputs`. Keep an independently written final evaluator
outside the task. Validate a bad-answer control and an oracle-budget trap. Do not
use a penalty score to disguise an invalid candidate as ranked.
