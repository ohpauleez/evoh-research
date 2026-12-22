## Checkpoint ($100): go criteria (feasibility only)

**Go:** False

| criterion | value | holds |
|---|---|---|
| 1. runner properties | records 5, complete True, state versions verified True, blinded rows 0 | True |
| 2. LID-1 AUC >= 0.6 (prefix representations) | {"prefix_surface": 0.6768, "prefix_abstract": 0.6883, "surface": 0.7173, "abstract": 0.753} | True |
| 3. programs called in >= 30% of applicable runs, >= 30 checked sub-calls, LID-2 power >= 0.8 | share 0.237, sub-calls 24, power 0.030 | False |
| 4. stream task cost <= $6 | {"../../work/evoh-b/lid-eval/streams/s1": 2.835905, "../../work/evoh-b/lid-eval/streams/f": 3.006249} | True |
| 5. infrastructure failures < 5% | 0.000 (0/858) | True |

- total cost: $9.6137
- recomputed power (observed variance and call parameters): {"RET-1 MDE (nominal / secondary Holm worst)": [0.1132, 0.1735], "CG-1 relative-gap MDE (nominal / stage-3 Holm worst)": [null, null], "LID-2 power at margin 0.10 (nominal / stage-2 Holm worst)": [0.03, 0.03], "LID-2 margin with 80% power (stage-2 Holm worst)": 0.4648}
- ICC per arm: {"h0": {"heldout": {"icc": 0.839572, "var_between": 0.166138, "var_within": 0.031746, "groups": 21, "n": 63}, "DEV": {"icc": 0.82948, "var_between": 0.12161, "var_within": 0.025, "groups": 60, "n": 120}}, "h0p": {"heldout": {"icc": 0.747368, "var_between": 0.140873, "var_within": 0.047619, "groups": 21, "n": 126}, "DEV": {"icc": 0.763369, "var_between": 0.107533, "var_within": 0.033333, "groups": 60, "n": 180}}, "h0p-unbounded": {"heldout": {"icc": 0.758713, "var_between": 0.149735, "var_within": 0.047619, "groups": 21, "n": 63}, "DEV": {"icc": 0.763527, "var_between": 0.107627, "var_within": 0.033333, "groups": 60, "n": 120}}, "s1": {"heldout": {"icc": 1.0, "var_between": 0.161905, "var_within": 0.0, "groups": 21, "n": 63}}, "stock": {"heldout": {"icc": 0.832402, "var_between": 0.157672, "var_within": 0.031746, "groups": 21, "n": 63}, "DEV": {"icc": null, "groups": 60, "n": 60}}}
- program-call and answer rates: {"h0p": {"runs": 306, "runs_with_program_calls": 93, "program_call_rate": 0.303922, "subcalls": 92, "answer_rate": 1.0, "accuracy": 0.743902, "accuracy_answered": 0.743902, "unlinked_checks": 0}, "h0p-unbounded": {"runs": 183, "runs_with_program_calls": 39, "program_call_rate": 0.213115, "subcalls": 57, "answer_rate": 1.0, "accuracy": 0.711538, "accuracy_answered": 0.711538, "unlinked_checks": 0}, "s1": {"runs": 63, "runs_with_program_calls": 8, "program_call_rate": 0.126984, "subcalls": 0, "answer_rate": null, "accuracy": null, "accuracy_answered": null, "unlinked_checks": 0}}

_feasibility and variance only; no arm contrast or effect estimate is computed here._
