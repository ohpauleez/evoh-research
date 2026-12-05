# EvoH Prototype A — author study (Opus vs Sol as improver author)

- started 2026-12-05T11:29:51Z, finished 2026-12-05T13:04:08Z; OpenCode opencode v2.4.4
- spent $25.007322 of cap $35.0
- authors: {"opus": "github-copilot/claude-opus-5.5#xhigh", "sol": "github-copilot/gpt-6.1-sol#high"}

## Calibration

Chosen executor variant: `medium`; tasks: ['gson-2bc8b5ea5b', 'gson-c616243d1d']

| task | medium |
|---|---:|
| gson-2bc8b5ea5b | 0.0 |
| gson-c616243d1d | 0.0 |

## Outcomes by condition (hidden fail-to-pass fraction)

| task | arm | condition | n | hidden pass | T0 pass | f2p mean | f2p values | behavior mean | steps | wall s | skills loaded |
|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| gson-2bc8b5ea5b | opus | c1 | 3 | 3 | 3 | 1.0 | [1.0, 1.0, 1.0] | 1.0 | 19.3 | 59.9 | 6 |
| gson-2bc8b5ea5b | opus | dom1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 15.0 | 64.9 | 1 |
| gson-2bc8b5ea5b | opus | inv1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 29.0 | 158.2 | 1 |
| gson-2bc8b5ea5b | opus | samefacts | 2 | 2 | 0 | 1.0 | [1.0, 1.0] | 1.0 | 11.0 | 56.3 | 0 |
| gson-2bc8b5ea5b | sol | c1 | 3 | 3 | 3 | 1.0 | [1.0, 1.0, 1.0] | 1.0 | 19.3 | 73.4 | 3 |
| gson-2bc8b5ea5b | sol | dom1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 13.0 | 42.5 | 1 |
| gson-2bc8b5ea5b | sol | inv1 | 1 | 1 | 0 | 1.0 | [1.0] | 1.0 | 23.0 | 90.9 | 1 |
| gson-2bc8b5ea5b | sol | samefacts | 2 | 2 | 0 | 1.0 | [1.0, 1.0] | 1.0 | 21.0 | 98.3 | 0 |
| gson-2bc8b5ea5b | stock | stock | 2 | 2 | 0 | 1.0 | [1.0, 1.0] | 1.0 | 20.0 | 50.1 | 0 |
| gson-c616243d1d | opus | c1 | 3 | 2 | 3 | 1.0 | [1.0, 1.0, 1.0] | 1.0 | 32.0 | 206.6 | 3 |
| gson-c616243d1d | opus | dom1 | 1 | 0 | 1 | 1.0 | [1.0] | 1.0 | 27.0 | 89.8 | 1 |
| gson-c616243d1d | opus | inv1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 20.0 | 64.4 | 0 |
| gson-c616243d1d | opus | samefacts | 2 | 2 | 2 | 1.0 | [1.0, 1.0] | 1.0 | 16.5 | 67.5 | 0 |
| gson-c616243d1d | sol | c1 | 3 | 3 | 3 | 1.0 | [1.0, 1.0, 1.0] | 1.0 | 52.7 | 282.5 | 3 |
| gson-c616243d1d | sol | dom1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 29.0 | 124.7 | 1 |
| gson-c616243d1d | sol | inv1 | 1 | 0 | 0 | 0.0 | [0.0] | 0.0 | 56.0 | 178.6 | 1 |
| gson-c616243d1d | sol | samefacts | 2 | 0 | 0 | 0.0 | [0.0, 0.0] | 0.0 | 43.5 | 207.5 | 0 |
| gson-c616243d1d | stock | stock | 2 | 0 | 0 | 0.0 | [0.0, 0.0] | 0.0 | 36.5 | 112.9 | 0 |

## Authors

### gson-2bc8b5ea5b

| arm | author $ | author wall s | attempts | fallbacks | c1 md chars | skills | scripts | tagged facts | fact share | stock overlap | cross-selected |
|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|
| sol | 0.9775 | 276.2 | 3 | 0 | 3824 | java-helper-contract |  | 1 | None | 0.0285 | True |
| opus | 5.6787 | 922.4 | 3 | 0 | 11428 | java-change-verification, missing-symbol | skills/java-change-verification/scripts/java_change_audit.py | 5 | None | 0.0347 | False |

Cross-author c1 similarity: `{"c1_jaccard_3gram": 0.0202, "c1_files_in_common": ["LongTermMEMORY.md", "guardrails.md", "systemprompt.md", "tool_descriptions/tool_guidance.md"]}`

### gson-c616243d1d

| arm | author $ | author wall s | attempts | fallbacks | c1 md chars | skills | scripts | tagged facts | fact share | stock overlap | cross-selected |
|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|
| opus | 7.9682 | 1150.2 | 3 | 0 | 7964 | java-exception-contract | scripts/verify_change.py | 1 | None | 0.0256 | True |
| sol | 1.5833 | 481.8 | 3 | 0 | 5794 | java-exception-contracts |  | 1 | None | 0.0323 | False |

Cross-author c1 similarity: `{"c1_jaccard_3gram": 0.0083, "c1_files_in_common": ["LongTermMEMORY.md", "guardrails.md", "systemprompt.md", "tool_descriptions/tool_guidance.md"]}`

## Cost by role and model

| role | model | calls | requests | output tok | reasoning tok | cache-read tok | latency s | cost $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| improver_author | claude-opus-5.5#xhigh | 8 | 230 | 124817 | 160548 | 22706492 | 2577.2 | 17.2399 |
| improver_author | gpt-6.1-sol#high | 8 | 99 | 39994 | 14543 | 5268835 | 1087.3 | 3.3603 |
| reflector | gpt-6.1-sol#high | 4 | 68 | 18047 | 6979 | 4724494 | 583.8 | 2.5495 |
| rlm_root | gpt-6.1-sol#high | 27 | 27 | 54310 | 19772 | 0 | 1307.2 | 0.9025 |
| selector | gpt-6.1-sol#high | 6 | 40 | 5026 | 1913 | 495049 | 172.8 | 0.5052 |
| executor | gpt-6-luna#medium | 32 | 576 | 97144 | 127460 | 16557014 | 3866.8 | 0.4154 |
| rlm_sub | gpt-6-luna#medium | 46 | 46 | 19029 | 10615 | 0 | 187.8 | 0.0353 |
