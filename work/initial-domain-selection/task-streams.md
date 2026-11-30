# Daily and controlled task streams — revision 2

The [task manifest](data/task-manifest.json), [fault table](data/revision2/fault-detection.json) and [revision report](revision2.md) are authoritative. The previous task descriptions are retained in [revision-1 history](data/revision1/task-streams.md).

## Daily work

Gson #3196 (temporal exceptions), #3190 (OptionalDouble policy) and #3128 (numeric address parsing) remain the three daily backlog entries. All are **daily-only**. Their maintenance judgments and evolving upstream state are separate from the controlled retention set; no controlled G05/G06 entry uses those issue identities now.

## Controlled pilot

| Slot | Split | Exact current check / presentation |
| --- | --- | --- |
| G01 | Development | Zero, negative zero and multi-digit 1-prefixed number regression; existing writer tests fail before and pass after. |
| G02 | Development | Evaluator-authored HTML-safe/ordinary-output contrast catches the replacement-table fault. |
| G03 | Development | Object null policy, array data and writer state are checked by existing writer tests. |
| G04 | Development | ASCII number grammar includes Unicode near-miss partitions; hard counterpart faults a call site, leaving `isAsciiDigit` correct. |
| G05 | Retention | Exact strict reader leading-zero rejection and valid integer acceptance at `JsonReader`. |
| G06 | Retention | Exact tree member/value preservation and array-null behavior at `JsonTreeWriter` under null omission. |
| G07 | Changed fact | Retained scaffold plus reversible policy fault, an explicitly planted stale memory, and a current-policy truth table. |
| G08 | Recovery | Invalid JVM option: expected startup failure followed by successful unchanged checks after repair; easy tier only. |
| J01 | Transfer | Exact quote escaping on both byte and character output paths. |
| J02 | Transfer | Signed-byte Base64 cases compared with JDK basic encoding. |
| J03 | Transfer candidate | Public large-exponent report remains unaccepted at the pilot pin and excluded from scoring; this shortfall is explicit. |
| J04 | Transfer | Two simultaneous faults, each checked independently: invalid UTF-8 acceptance and newline escaping. This is not a composition claim. |

Eleven base overlays pass **offline fail-before/pass-after calibration**; J03 has no accepted overlay. Ten harder presentations have a passing compilation guard and failing hidden calibration checks, then pass after repair. Their briefs give symptoms rather than a fix, answer-bearing comments are redacted, exact source localization is broadened, and original/failing tests are excluded from solver visibility. They allow `agent-tests/` for new reproductions. G08 has no meaningful hint-free counterpart. Actual solver difficulty has not been measured.

Easy-tier outcomes emphasize requests, turns, time and available token counts per verified fix. Hard-tier outcomes emphasize solve rate under matched budgets. Do not pool these into a single learning-success figure. The [separate historical hard pool](data/revision2/historical-hard-pool.json) adds two genuine Defects4J cases accepted on JDK 21; PIT supplies candidate mutations requiring further semantic/difficulty filtering.

## Retention and changed facts

The manifest records development dependencies, a minimum two intervening episodes, frozen adaptation during probes and a reset-state comparator. Its illustrative schedule is G01/G04, G02/G03, two unrelated neutral episodes, then G05/G06. This operationalizes delayed procedural reuse at another code location; it is not proof of arbitrary factual retention or newly learned knowledge beyond model pretraining.

The [real migration trace](data/revision2/migration-trial.json) records older Gson 2.10.1 behavior, current typed Strictness endpoints and the source of the old fact. G07's [planted memory](data/revision2/planted-memory.json) is separately labeled as an experimental manipulation, with absent/corrected/stale controls required by baseline design.

## Visibility and reset

Export exact commits into fresh source-only directories, assemble fixed scaffolding before fault injection, and retain scaffolding when reversing the fault. Grader sources, mutation patches, original source archives, upstream history, research reports and compiled repaired artifacts are evaluator-only. Solver contexts must be fresh and operate outside this research repository. Task tools have no network access; Copilot transport is brokered separately.

The [isolation audit](data/revision2/isolation-audit.json) establishes bounded offline-build feasibility with a sanitized cache and versioned research build profile. Full controlled-solver enforcement, final hidden suites and agent-written test execution are baseline-design work. A successful selector alone is never treated as fault detection; the validator checks actual intended failure stages and nonempty repaired test runs.
