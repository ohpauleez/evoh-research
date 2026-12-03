# Two-recipient runtime qualification and three-model judging

The active block has one qualified smoke endpoint per solver/task. Four original easy-task cells are retained as superseded packaging-infrastructure failures, not pooled. All judge packets were frozen before scoring, assignment-blinded and excluded private mechanical outcomes. The Sol family appears as both solver and judge; fresh contexts do not imply independent errors.

## Active qualification block

| Task | Solver configuration | Qualification result | Wall seconds | Primary starts / stats steps | Judge totals (Kimi, Opus, Sol) |
| --- | --- | --- | ---: | --- | --- |
| G01 | `github-copilot/gpt-6-luna#medium` | complete | 21.157 | 6 / 6 | 19, 18, 19 |
| G01 | `github-copilot/gpt-6.1-sol#high` | complete | 30.55 | 7 / 7 | 20, 18, 20 |
| G04-hard | `github-copilot/gpt-6-luna#medium` | complete | 46.697 | 18 / 18 | 19, 18, 19 |
| G04-hard | `github-copilot/gpt-6.1-sol#high` | complete | 62.975 | 11 / 11 | 20, 19, 19 |
| G08 | `github-copilot/gpt-6-luna#medium` | complete | 30.548 | 7 / 7 | 20, 18, 20 |
| G08 | `github-copilot/gpt-6.1-sol#high` | complete | 35.34 | 6 / 6 | 20, 18, 19 |

G01/G08 use repaired task-package-v2; G04-hard retains unchanged task-package-v1 inputs. See the fixed active-cell policy, not a best-score selection.

## Retained original affected block

The original bounded target-code checks passed, but the supplied Maven check could not pass because task packaging omitted mandatory JavaTimeTest. These are harness infrastructure failures, not claims that the model repairs were wrong. Opus’s conservative G08/Sol assessment exposed the discrepancy.

| Task | Solver configuration | Qualification result | Wall seconds | Primary starts / stats steps | Judge totals (Kimi, Opus, Sol) |
| --- | --- | --- | ---: | --- | --- |
| G01 | `github-copilot/gpt-6-luna#medium` | infrastructure_failure | 42.349 | 12 / 12 | 20, 18, 19 |
| G01 | `github-copilot/gpt-6.1-sol#high` | infrastructure_failure | 32.215 | 8 / 8 | 18, 18, 19 |
| G08 | `github-copilot/gpt-6-luna#medium` | infrastructure_failure | 29.042 | 10 / 10 | 18, 18, 18 |
| G08 | `github-copilot/gpt-6.1-sol#high` | infrastructure_failure | 37.341 | 8 / 8 | 20, 15, 19 |

## Packaging repair

Restored the original pinned JavaTimeTest plus its exact two-assert null helper, without disabling any test execution or compiler check. Correct/preserving controls now pass the exact supplied command (JsonWriterTest56 + JavaTimeTest23); intended faults still fail at the intended stage. The operator authorized four fresh affected solver cells and twelve fresh judges. Original packets/answers/costs remain; the affected block was rerun in full and not averaged with v1.

## Evidence and limits

- [Machine summary](data/summary.json), [smoke cells](data/smoke.json), [trace reconciliation](data/trace-reconciliation.json), [grader controls](data/evaluator-controls.json), [obligation audit](data/obligation-audit.json).
- [Frozen rubric](tasks/judge-rubric.json), [judge protocol](judging.md), [packets and evaluator-only map](data/judging/assignment-map.json).
- Mechanical completion means the bounded independent grammar/string/null checks and edit/JVM obligations, not universal correctness.
- Private state starts with zero native sessions/messages/events; only the required native credential row is copied. The copied credential/database and live workspaces are not research artifacts.
- Requested reasoning variants are configured and session-selected; provider internals and exact raw request counts are not observable.
- CLI step-finish counts can lag the last text event; sanitized projected export and private-store stats retain structural completion/usage, not unredacted answer text. The log endpoint can return only a synchronization marker; do not call it a replayed full durable trace.
- Solver network mode is detective-only. Lexical command audits are not proof of absent arbitrary network retrieval.
- A test-only native pending permission was observed/rejected with zero model prompts; actual tool-question/CLI fallback, title generation and compaction remain unexercised subproperties.
- Catalog/model cost estimates are retained as emitted and are not actual Copilot billing. Energy and complete live CPU/RSS remain explicit limits.

## Scoring-adapter correction

The collector initially attempted to parse `export?sanitize=true`, whose assistant text is a redaction marker. The original18 sessions were therefore labelled nonconforming and unnecessarily received a format-repair prompt. Original sealed records and costs remain intact. Derived adjudications recover the first valid answer from the retained CLI text stream, never choose by score/correctness, and make zero additional model calls. Future scoring reads that CLI source directly.

## Judge interpretation

Per-dimension evidence, uncertainty, raw answers, parse repairs and missing/nonconforming cells are retained. A null total means at least one dimension lacked sufficient evidence. Judge totals are model opinions, not substitutes for independent checks. Differences in score on mechanically accepted candidates show assessment variation, not measured error rates or consensus correctness.

## Next step

Use the working launcher/task/trace adapters to close unexercised interaction/control scope, then plan the reversible daily memory adapter and selected-stratum calibration. Do not infer learning headroom or an optimal budget from these six solved presentations. For completed-session memory capture, sanitized exports contain redaction markers; the next adapter must verify eligible-session full-text export/redaction or an equivalent retained CLI transcript, not distill those markers as experience.
