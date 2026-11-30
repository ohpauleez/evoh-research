# Public-Java repository selection

Evidence accessed 2026-11-29. Source identities and inspection boundaries are in [sources.md](sources.md); scores are project judgments, not published performance findings.

## Decision and rubric

Select **Gson** as the daily-work anchor and source/development repository, and **Jackson Core** as the controlled cross-repository transfer stream. Reserve **Commons Lang**, followed by **Commons Collections**. The anchor overlaps the first controlled repository, keeping the pilot to two repository toolchains.

Eligibility: public accessible source and license, exact revision, documented local build/test command, independently assessable Java behavior, and no private-service prerequisite for the selected module. Rank eligible repositories by total 0–2 scores, then outcome checks, practicality, and upstream URL. Score order below is daily usefulness / task supply / outcome checks / experience-transfer opportunity / local practicality. Scores of 2 require concrete examples or observed execution; 1 denotes limitations or source-only support. None of the rankings is a model-skill measurement.

| Rank | Repository | Scores / total | Evidence and constraints |
| --- | --- | --- | --- |
| 1 | Gson (D03) | 2 / 2 / 2 / 2 / 2 = **10** | Open behavioral reports on temporal values, optional numeric policy and address parsing; writer grammar/state tests; maintained Maven module built successfully. JSON/API maintenance supplies reusable validation, escaping, policy and exception-boundary procedures. README explicitly says maintenance mode: useful repairs, limited large-feature scope. |
| 2 | Jackson Core (D04) | 2 / 2 / 2 / 2 / 1 = **9** | Open/closed reports cover input representations, number-accessor state, exceptions, escaping and allocations. Independent JSON/Base64 checks are practical. Clean targeted release build passed, but JDK 25 emits source/target compatibility warnings, and the inspected default branch has a moving snapshot parent. Practicality remains limited despite the passing release smoke check. |
| 3 | Commons Lang (D01) | 2 / 1 / 2 / 2 / 1 = **8** | Broad utility, array/string and lifecycle APIs, source-visible tests, Java 8 target and multi-JDK CI; recent StopWatch documentation/test change. Both sampled issue endpoints contain only PRs: GitHub issues disabled, actual reports in Apache JIRA. Historical Defects4J support is verified, but no build or JIRA task mining was performed here. |
| 4 | Commons Collections (D02) | 1 / 1 / 2 / 2 / 1 = **7** | Collection/multiset/iterator semantics and tests offer independent JDK/reference comparisons and useful stateful tasks. Same GitHub/JIRA sampling limitation, narrower immediate backlog inspected, build source-supported but unexecuted. |

No replacement search was needed. Commons scores are source-supported; it would be inappropriate to present them as failed builds or unavailable projects.

## Revision and command identities

- Gson: `2bc8b5ea5b4a229e07f7823325434c91219633ac`, parent `2.15.1-SNAPSHOT`, `gson` module. Runtime target Java 8; current build requires JDK 17–25. Observed JDK 25.0.5.1 and Maven 3.8.7 passed. `.mvn/jvm.config` retains Error Prone exports. Run `mvn -B -ntp -pl gson -am clean test -Dtest=JsonWriterTest -Dsurefire.failIfNoSpecifiedTests=false` with the isolated Maven repository and heap settings in [build commands](data/build-commands.json).
- Jackson Core: inspected default-branch head `61fe015fcaf7cf842a976d37dbb39b2f1db295f3`, but select published **3.3.0** at `65af7eac00362fbf0ef400b6017f88e85e62afd2`. This uses a release parent instead of the head's `3.4.0-SNAPSHOT` parent. Use `./mvnw -B -ntp clean test -Dtest=Base64VariantTest`; wrapper is Maven 3.9.11. The source/API baseline is JDK 17. The exact selected release is part of the experiment identity; its behavior is not identical to the inspected head.
- Commons Lang source head: `150202040e2eec357c7153f9e027fbde4a0d3daa`; Commons Collections: `ca86c78df00c31d378a72a121b0cab393afafa19`. Both document `mvn` as the all-checks default command. They are HTTP snapshots only, not new cloned submodules.

The two cloned repositories are pinned submodules under `references/projects/`. Builds run in disposable detached worktrees under `.opencode/tooling/domain-selection/`. No applicable AGENTS.md was found in either selected repository. Jackson's selected CLAUDE.md was inspected for build/API conventions, including wrapper use and `tools.jackson.core` packages. Gson's linked Google contribution guide was archived. Source and dependency versions, not branch names alone, govern reproducibility.

## Feasibility and assessment limits

Both clean module builds and targeted development tests passed. Gson executed 56 JsonWriter tests and an additional 23 JavaTime tests because of its separate Surefire execution; Jackson executed five Base64Variant tests. These are not full-suite or current-head compatibility results. Logs, warm/cold-cache context, warnings and resource observations are in [feasibility.md](feasibility.md).

The revised [task streams](task-streams.md) retain 12 slots with 11 calibrated easy overlays, ten hard presentations and an explicitly unaccepted J03 candidate. Two historical bugs are separately accepted on JDK 21. Full independent final suites and empirical difficulty/learning comparisons remain baseline-design work. Daily reports are separate from the exact retention probes. No maintainer contribution was submitted by this research.
