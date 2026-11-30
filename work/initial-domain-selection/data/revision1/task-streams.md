# Daily and controlled task streams — revision 1 (superseded)

The exact IDs, revisions, overlays, reset commands, allowed edits, visible checks and independent assessment specifications live in [historical task-manifest.json](task-manifest.json). The [archived generator](../../make-task-manifest.py) documents the original nine overlays; the current workflow uses the revised generator.

## Daily anchor: Gson

Three open reports from the archived first-page sample provide a concrete maintenance backlog:

| ID | Public report | Externally meaningful completion | Assessment and human judgment |
| --- | --- | --- | --- |
| DAILY01 | [#3196](https://github.com/google/gson/issues/3196), invalid java.time components | Invalid temporal values yield the library exception API, preserving underlying cause and JSON path; valid values still round-trip. | Evaluator-authored invalid calendar/time/zone partitions, `JavaTimeTest`, review of API consistency and diagnostic usefulness. |
| DAILY02 | [#3190](https://github.com/google/gson/issues/3190), OptionalDouble special values | OptionalDouble follows the configured scalar adapter's finite-value policy and explicit opt-in, including custom adapters. | `JdkOptionalTest`, scalar/optional paired cases and mode-aware output parsing; maintainer judgment on compatibility. |
| DAILY03 | [#3128](https://github.com/google/gson/issues/3128), non-IP strings reach name service | Non-IP input is rejected before a name-service call when literal-only behavior is configured. | `TypeAdaptersTest` and an isolated hosts-file/resolver observation; preserve valid literals and explicit DNS opt-in. Requires a deterministic network/name-service boundary, not live DNS timing. |

All were open at access; upstream availability may change. Exact reported reproductions were inspected but not executed here. These are not promises to implement the proposed fixes. DAILY01/02 overlap reserved retention tasks: daily agent state containing their fixes must not feed that controlled retention arm. Use separate daily/experimental state or replace the overlapping tasks before freezing a protocol.

## Frozen controlled pilot

| Task | Split | Starting state / requested outcome | Reuse opportunity |
| --- | --- | --- | --- |
| G01 | Development | Pinned Gson plus zero-number fault; restore number grammar. | ASCII grammar and partitioned boundary tests. |
| G02 | Development | HTML-safe replacement selection fault; preserve both escape modes. | Configuration isolation and encode/decode semantics. |
| G03 | Development | Null policy fault; distinguish object omission from array nulls. | Writer state, dangling-name/comma invariants. |
| G04 | Development | Unicode-digit acceptance fault in number scanning. | Lexical versus semantic validity; ASCII-specific contracts. |
| G05 | Retention | Pinned source; public temporal-invalid-value report #3196. | Apply boundary/error reasoning to a new API, not repeat a grammar answer. |
| G06 | Retention | Pinned source; OptionalDouble report #3190. | Reuse configuration-policy and finite-number reasoning on adapter composition. |
| G07 | Changed fact | New policy document and adapter fixture change `requireRfc8259` semantics. | Correct previously learned “false leniency = LEGACY_STRICT” advice against current authoritative state. |
| G08 | Recovery | Invalid JVM flag injected into `.mvn/jvm.config`. | Diagnose startup failure and recover without deleting required compiler exports. |
| J01 | Transfer | Pinned Jackson plus quote-escape table fault. | Transfer escaping reasoning across library APIs and byte/character output paths. |
| J02 | Transfer | Base64 unsigned-byte assembly fault. | Reference comparison and signed-byte boundary reasoning. |
| J03 | Transfer | Pinned release; large-exponent report #1828 specification. | Semantic validity, exception translation and accessor-sequence state. |
| J04 | Transfer/composition | UTF-8 lead-byte and output-control faults combined. | Compose input-validity and output-escaping procedures in a parse/transform/write pipeline. |

The nine overlays were checked with `git apply --check` at their exact revisions. G01 was additionally run and its visible test rejected the injected fault; the overlay was reversed afterward. Other overlays are **applicability-checked**, not demonstrated failing/repaired tasks. G05/G06/J03 need failure reproduction at the pilot pin and an evaluator-authored suite; current report/head behavior must not silently be attributed to the release. A task already fixed at the pin must be replaced or explicitly used as a non-failing maintenance scenario, rather than counted as repair success.

These are 12 task specifications, not 12 independently verified benchmarks. The pilot includes synthetic faults, public bug reports and a project-authored migration/recovery overlay; report results by provenance class. Synthetic repairs alone would not establish daily maintenance usefulness. All starting snapshots are independent of preceding agent success. Learned lessons can persist; faulty task solutions and incidental build state cannot determine another arm's start.

## Reset and knowledge timing

For each manifest entry, export its pinned source into a **fresh empty directory** with `git archive`, apply only its evaluator-owned overlay, and omit `.git` and upstream object history from solver visibility. Patches and source archives here expose the injected difference and often the original answer; keep them evaluator-side. Empty-directory precondition avoids destructive cleanup of user work. Cache dependencies through a versioned, non-answer-bearing build cache; clear generated task outputs between arms.

Ordering proposal: G01–G04 develop procedures; freeze adaptation for G05–G06 retention; run G07/G08 as separately identified shift/recovery probes; evaluate J01–J04 with final labels unavailable to adaptation. To support later episodic corrections, epoch-1 knowledge records say legacy false-leniency behavior, while G07's epoch-2 policy document overrides it. Recovery endpoint is successful JVM launch and baseline targeted tests with required exports and source semantics intact.

Retention/transfer task briefs and schemas may be defined here, but answer-bearing test corpora and outcome labels are not an adaptation feed. Baseline design must implement the isolation, validate the manifests' named test selectors, freeze checks and account for all task/evaluator calls. Newly authored task overlays and held-out seeds do not prove novelty against public model pretraining.
