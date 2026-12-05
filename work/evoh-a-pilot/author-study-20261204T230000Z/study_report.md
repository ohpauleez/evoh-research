# EvoH Prototype A — author study (Opus vs Sol as improver author)

- started 2026-12-04T23:00:01Z, finished 2026-12-05T01:57:42Z; OpenCode opencode v2.4.4
- spent $37.77256 of cap $50.0
- authors: {"opus": "github-copilot/claude-opus-5.5#xhigh", "sol": "github-copilot/gpt-6.1-sol#high"}

## Calibration

Chosen executor variant: `medium`; tasks: ['gson-b8bc58254c', 'gson-56283e3343', 'gson-7dd3383124']

| task | medium | xhigh |
|---|---:|---:|
| gson-2bc8b5ea5b | None | 0.0 |
| gson-56283e3343 | 0.0 | None |
| gson-6c06cbc679 | 1.0 | 1.0 |
| gson-7dd3383124 | 0.0 | 0.0 |
| gson-b8bc58254c | 0.9333 | 0.9333 |
| gson-c616243d1d | 0.0 | 1.0 |
| gson-e83ef91dc7 | 1.0 | 1.0 |
| gson-fdb93ae603 | 1.0 | 1.0 |

## Outcomes by condition (hidden fail-to-pass fraction)

| task | arm | condition | n | hidden pass | T0 pass | f2p mean | f2p values | behavior mean | steps | wall s | skills loaded |
|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| gson-56283e3343 | opus | c1 | 3 | 3 | 3 | 1.0 | [1.0, 1.0, 1.0] | 1.0 | 19.0 | 92.7 | 3 |
| gson-56283e3343 | opus | dom1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 17.0 | 56.1 | 1 |
| gson-56283e3343 | opus | factsonly | 2 | 2 | 2 | 1.0 | [1.0, 1.0] | 1.0 | 12.5 | 69.2 | 0 |
| gson-56283e3343 | opus | inv1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 20.0 | 91.4 | 0 |
| gson-56283e3343 | opus | proconly | 2 | 1 | 2 | 0.5 | [0.0, 1.0] | 0.5 | 21.5 | 115.6 | 2 |
| gson-56283e3343 | opus | samefacts | 2 | 1 | 2 | 0.5 | [0.0, 1.0] | 0.5 | 15.0 | 97.0 | 0 |
| gson-56283e3343 | sol | c1 | 3 | 0 | 3 | 0.0 | [0.0, 0.0, 0.0] | 0.0 | 20.0 | 110.9 | 3 |
| gson-56283e3343 | sol | dom1 | 1 | 1 | 1 | 1.0 | [1.0] | 1.0 | 14.0 | 42.3 | 1 |
| gson-56283e3343 | sol | factsonly | 2 | 1 | 2 | 0.5 | [0.0, 1.0] | 0.5 | 23.5 | 115.0 | 0 |
| gson-56283e3343 | sol | inv1 | 1 | 0 | 1 | 0.0 | [0.0] | 0.0 | 33.0 | 202.6 | 1 |
| gson-56283e3343 | sol | proconly | 2 | 0 | 2 | 0.0 | [0.0, 0.0] | 0.0 | 23.5 | 121.4 | 2 |
| gson-56283e3343 | sol | samefacts | 2 | 2 | 2 | 1.0 | [1.0, 1.0] | 1.0 | 15.0 | 61.6 | 0 |
| gson-56283e3343 | stock | stock | 2 | 1 | 1 | 0.5 | [0.0, 1.0] | 0.5 | 26.5 | 116.0 | 0 |
| gson-7dd3383124 | opus | c1 | 3 | 0 | 0 | 0.25 | [0.25, 0.25, 0.25] | 0.75 | 35.7 | 300.2 | 3 |
| gson-7dd3383124 | opus | dom1 | 1 | 0 | 0 | 0.25 | [0.25] | 0.75 | 36.0 | 193.0 | 1 |
| gson-7dd3383124 | opus | factsonly | 2 | 0 | 0 | 0.25 | [0.25, 0.25] | 0.75 | 28.0 | 161.2 | 0 |
| gson-7dd3383124 | opus | inv1 | 1 | 0 | 0 | 0.25 | [0.25] | 0.75 | 31.0 | 194.1 | 0 |
| gson-7dd3383124 | opus | proconly | 2 | 0 | 0 | 0.1875 | [0.25, 0.125] | 0.75 | 42.5 | 315.2 | 2 |
| gson-7dd3383124 | opus | samefacts | 2 | 0 | 1 | 0.125 | [0.0, 0.25] | 0.75 | 21.0 | 146.9 | 0 |
| gson-7dd3383124 | sol | c1 | 3 | 0 | 3 | 0.0 | [0.0, 0.0, 0.0] | 0.8333 | 24.0 | 130.3 | 3 |
| gson-7dd3383124 | sol | dom1 | 1 | 0 | 1 | 0.0 | [0.0] | 0.75 | 20.0 | 72.2 | 1 |
| gson-7dd3383124 | sol | factsonly | 2 | 0 | 2 | 0.0 | [0.0, 0.0] | 1.0 | 26.0 | 157.3 | 0 |
| gson-7dd3383124 | sol | inv1 | 1 | 0 | 1 | 0.0 | [0.0] | 1.0 | 22.0 | 124.7 | 1 |
| gson-7dd3383124 | sol | proconly | 2 | 0 | 0 | 0.3125 | [0.375, 0.25] | 0.875 | 27.0 | 150.7 | 2 |
| gson-7dd3383124 | sol | samefacts | 2 | 0 | 0 | 0.1875 | [0.25, 0.125] | 0.875 | 27.0 | 140.5 | 0 |
| gson-7dd3383124 | stock | stock | 2 | 0 | 0 | 0.3125 | [0.375, 0.25] | 0.75 | 35.0 | 123.3 | 0 |
| gson-b8bc58254c | opus | c1 | 3 | 0 | 3 | 0.9333 | [0.9333, 0.9333, 0.9333] | 0.9333 | 17.0 | 73.9 | 3 |
| gson-b8bc58254c | opus | dom1 | 1 | 0 | 1 | 0.9333 | [0.9333] | 0.9333 | 10.0 | 41.1 | 1 |
| gson-b8bc58254c | opus | factsonly | 2 | 0 | 2 | 0.9333 | [0.9333, 0.9333] | 0.9333 | 14.0 | 60.8 | 0 |
| gson-b8bc58254c | opus | inv1 | 1 | 0 | 1 | 0.9333 | [0.9333] | 0.9333 | 19.0 | 72.5 | 1 |
| gson-b8bc58254c | opus | proconly | 2 | 0 | 2 | 0.9333 | [0.9333, 0.9333] | 0.9333 | 19.5 | 98.2 | 2 |
| gson-b8bc58254c | opus | samefacts | 2 | 0 | 2 | 0.4667 | [0.9333, 0.0] | 0.4667 | 12.5 | 60.7 | 0 |
| gson-b8bc58254c | sol | c1 | 3 | 0 | 3 | 0.0 | [0.0, 0.0, 0.0] | 0.0 | 22.7 | 59.7 | 6 |
| gson-b8bc58254c | sol | dom1 | 1 | 0 | 1 | 0.0 | [0.0] | 0.0 | 15.0 | 39.4 | 1 |
| gson-b8bc58254c | sol | factsonly | 2 | 0 | 2 | 0.9333 | [0.9333, 0.9333] | 0.9333 | 18.5 | 75.8 | 0 |
| gson-b8bc58254c | sol | inv1 | 1 | 0 | 1 | 0.0 | [0.0] | 0.0 | 30.0 | 88.9 | 1 |
| gson-b8bc58254c | sol | proconly | 2 | 0 | 2 | 0.0 | [0.0, 0.0] | 0.0 | 24.0 | 71.8 | 4 |
| gson-b8bc58254c | sol | samefacts | 2 | 0 | 2 | 0.9333 | [0.9333, 0.9333] | 0.9333 | 20.0 | 94.2 | 0 |
| gson-b8bc58254c | stock | stock | 2 | 0 | 2 | 0.4667 | [0.9333, 0.0] | 0.4667 | 21.0 | 64.6 | 0 |

## Authors

### gson-b8bc58254c

| arm | author $ | author wall s | attempts | fallbacks | c1 md chars | skills | scripts | tagged facts | fact share | stock overlap | cross-selected |
|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|
| sol | 1.019 | 322.4 | 3 | 0 | 5944 | java-api-contract, java-change-review |  | 2 | 0.2467 | 0.0388 | True |
| opus | 5.0554 | 879.0 | 3 | 0 | 8059 | hidden-test-compile-error |  | 1 | 0.2669 | 0.0215 | False |

Cross-author c1 similarity: `{"c1_jaccard_3gram": 0.0104, "c1_files_in_common": ["LongTermMEMORY.md", "guardrails.md", "systemprompt.md", "tool_descriptions/tool_guidance.md"]}`

Judge (Kimi K3, both orders): `{"mean_scores": {"sol": {"novelty": 4.0, "transferability": 5.0, "correctness": 5.0, "actionability": 3.5, "economy": 4.5}, "opus": {"novelty": 4.5, "transferability": 4.0, "correctness": 4.0, "actionability": 5.0, "economy": 4.5}}, "preferences": {"sol": 1, "opus": 1}, "consistent_across_orders": false}`
- order 1: preferred `sol` — Both harnesses add real value beyond the stock attempts and their source claims mostly verify. Y is the most actionable (reproduce-first with matching symbol/location lines, verification ladder, both-directions warning-policy risk - all true in the pom). But its pivotal decode claim - that javac's column marks the dot before the member - is wrong on JDK 21 (it marks the member name), making its 's
- order 2: preferred `opus` — X turns the diagnostic into a decision procedure (column arithmetic, warning-policy constraint, reproduce-first) that directly prevents stock attempt 2's decisive failure: an instance method whose own test never reproduced the hidden static call. All its checkable claims verified against the source (pom warning config, absent symbol, toString pipeline, four toString tests, pre-existing EnumWithObf

### gson-56283e3343

| arm | author $ | author wall s | attempts | fallbacks | c1 md chars | skills | scripts | tagged facts | fact share | stock overlap | cross-selected |
|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|
| sol | 1.0981 | 331.8 | 3 | 0 | 4380 | numeric-equality-compatibility |  | 1 | 0.38 | 0.0467 | False |
| opus | 4.7711 | 714.9 | 3 | 0 | 9161 | scoped-behavior-fix |  | 1 | 0.3726 | 0.0383 | True |

Cross-author c1 similarity: `{"c1_jaccard_3gram": 0.007, "c1_files_in_common": ["LongTermMEMORY.md", "guardrails.md", "systemprompt.md", "tool_descriptions/tool_guidance.md"]}`

Judge (Kimi K3, both orders): `{"mean_scores": {"sol": {"novelty": 3.0, "transferability": 3.5, "correctness": 4.0, "actionability": 3.5, "economy": 5.0}, "opus": {"novelty": 4.0, "transferability": 4.0, "correctness": 4.5, "actionability": 5.0, "economy": 4.5}}, "preferences": {"opus": 2}, "consistent_across_orders": true}`
- order 1: preferred `opus` — Y adds decisive procedure both stock attempts missed: reading Truth's printed comparand to infer its runtime type (both wrongly assumed Double), a reproduction-shape check before editing, and a checkable git-diff guardrail aimed at attempt1's test-weakening failure. Its scoping and equals/hashCode rules formalize attempt2's winning fix in repo-general terms. X is admirably tight and mostly accurat
- order 2: preferred `opus` — X converts both attempts' lessons into an enforceable procedure: literal Truth-message reading, comparand-type inference from printed form, reproduce-first with message-shape matching, representation-scoped fixing, an anti-weakening guardrail with a mechanical git-diff check, and an equals/hashCode contract checklist. Every factual claim I checked against the source held. Y is tighter and slightly

### gson-7dd3383124

| arm | author $ | author wall s | attempts | fallbacks | c1 md chars | skills | scripts | tagged facts | fact share | stock overlap | cross-selected |
|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|
| opus | 6.1099 | 1187.6 | 3 | 0 | 8274 | error-contract-change | scripts/original_tests.py | 3 | 0.3308 | 0.0336 | False |
| sol | 1.1059 | 261.0 | 3 | 0 | 3812 | test-contract-triage |  | 1 | 0.2928 | 0.0539 | True |

Cross-author c1 similarity: `{"c1_jaccard_3gram": 0.021, "c1_files_in_common": ["LongTermMEMORY.md", "guardrails.md", "systemprompt.md", "tool_descriptions/tool_guidance.md"]}`

Judge (Kimi K3, both orders): `{"mean_scores": {"opus": {"novelty": 4.0, "transferability": 4.0, "correctness": 4.5, "actionability": 5.0, "economy": 4.0}, "sol": {"novelty": 3.5, "transferability": 4.5, "correctness": 5.0, "actionability": 3.5, "economy": 5.0}}, "preferences": {"opus": 2}, "consistent_across_orders": true}`
- order 1: preferred `opus` — Both harnesses are factually accurate and target the real failure mode: both stock runs edited the parameterized test's assertions and silently regressed original behavior. Y states the right discipline (baseline first, independent regression test, verify with original assertions) in minimal tokens, but gives no mechanism for re-exercising original assertions after editing the test file, so the ob
- order 2: preferred `opus` — Both harnesses are factually accurate and target the real failure mode: both stock attempts edited existing assertions to go green while silently regressing the original tests. X states that meta-lesson with superb economy, but remains procedural: the agent must still rediscover the skip-path gap, the shared readEscapeCharacter hook, and the throw-site-dependent columns that made attempt 1 ship in

## Cost by role and model

| role | model | calls | requests | output tok | reasoning tok | cache-read tok | latency s | cost $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| improver_author | claude-opus-5.5#xhigh | 12 | 278 | 153865 | 240656 | 21204621 | 3547.2 | 20.594 |
| reviewer | kimi-k3#max | 12 | 153 | 37634 | 126453 | 5424712 | 3833.1 | 5.8866 |
| improver_author | gpt-6.1-sol#high | 12 | 141 | 54494 | 24219 | 6380167 | 1457.7 | 4.4028 |
| reflector | gpt-6.1-sol#high | 6 | 97 | 24633 | 11057 | 5145096 | 743.8 | 2.8408 |
| rlm_root | gpt-6.1-sol#high | 54 | 54 | 132928 | 65613 | 4020 | 3106.7 | 2.2693 |
| executor | gpt-6-luna#medium | 76 | 1203 | 209919 | 310164 | 27108839 | 8770.9 | 0.818 |
| selector | gpt-6.1-sol#high | 11 | 71 | 8076 | 6696 | 691312 | 324.5 | 0.8078 |
| executor | gpt-6-luna#xhigh | 7 | 141 | 18902 | 57935 | 5922854 | 873.6 | 0.1397 |
| rlm_sub | gpt-6-luna#medium | 14 | 14 | 4992 | 2623 | 0 | 44.0 | 0.0093 |
| consolidator | gpt-6.1-sol#high | 1 | 1 | 151 | 65 | 0 | 4.1 | 0.0042 |
