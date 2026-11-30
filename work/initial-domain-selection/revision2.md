# Initial-domain-selection — revision 2

The [cleanup review](cleanup-initial-domain-selection.md) and [review B](cleanup-initial-domain-selection_B.md) are the revision contract. Repository selection remains Gson plus Jackson Core 3.3.0. This revision calibrates the task/evaluator foundation, preserves revision-1 evidence, and introduces bounded task-supply and optimization trials. It does not measure solver learning, establish empirical task difficulty, or claim an optimization speedup.

## Review B follow-up

The current hard presentation uses **one module-wide recipe per repository**, implemented in [hard_source_recipe.py](hard_source_recipe.py). Every Gson counterpart transforms the same complete `gson/src/main/java` tree, including the common policy scaffold; every Jackson counterpart transforms the same `src/main/java` tree. Sorted file/hash manifests and a length-framed tree hash identify the cleaned baseline. Fault patches are then applied to that baseline; repair must restore its exact hash. Old per-file patches/results are preserved as historical evidence, not active cleaning recipes.

Neutral comments contain no evaluation wording. Javadoc used solely to justify imports is replaced with neutral documentation referencing existing imported types; this preserves strict unused-import checks without preserving answer-bearing prose. License comment bytes and Java string/character/text-block literals are preserved. Files naturally differ in size and comment count; the invariant is identical pre-fault treatment for every variant in a repository, not identical comment density across unrelated files.

[Historical issue snapshots](../../references/papers/initial-domain-selection/manifest.json) now supply distinct briefs for the inherited-generic-field serialization failure and the NaN/decimal-access diagnostic failure. Solver briefs omit fixed IDs, test names and implementation advice. The calibrated parser endpoint, rather than the reporter's suggested exception class, remains authoritative. The incomplete JSON example in the Gson report is not copied into the brief.

Solver-facing commands use required, double-quoted `${MAVEN_REPO}` and `${MAVEN_HOME}` substitutions. The former is the audited implementation-free cache; the latter is the cleaned Maven installation containing `bin/mvn`, not `MAVEN_USER_HOME` or the wrapper cache directory. Actual historical command logs remain unchanged. Recalibration uses the fixed bound values in the restricted outside-project namespace, with the same publishing/obfuscation research profile and active compiler checks.

Both cleanup documents are stored in this work item. Filling J03 and deciding whether to expand the two-case historical pool move to baseline design; expansion follows empirical difficulty data and should favor less-studied/recent cases. Full final suites and actual solver withholding remain the existing baseline prerequisites.

## Current task construction

- **Twelve pilot slots remain.** Eleven have source fault overlays; J03 remains an unaccepted public-issue candidate, explicitly excluded from scored tasks until reproduced and given a valid endpoint.
- **Easy tier:** all eleven overlays have an intended offline failure and repaired pass. G02/J01/J02 now have exact evaluator-authored visible checks; G07 retains a correct scaffold in both states, reversing only its faulty policy expression. J04 has separate UTF-8 and newline checks and is described as two simultaneous faults.
- **Hard presentations:** ten counterpart presentations redact answer-bearing comments, broaden permitted source search, supply symptoms-only briefs and withhold upstream/failing tests. Their visible guard is compilation; hidden calibration checks fail before and pass after. G04 moves its fault to a call site rather than corrupting the `isAsciiDigit` helper. G08 has no credible hard counterpart because its startup error names the cause.
- **Difficulty is unmeasured.** Easy/hard denotes presentation and scoring protocol, not evidence that a frontier model will fail. Measure easy requests/turns/time/tokens per verified fix separately from hard solve rate under matched budgets. `agent-tests/` is writable for agent-created reproductions; evaluator and upstream grader tests are immutable.

The [fault-detection record](data/revision2/fault-detection.json), [task manifest](data/task-manifest.json) and [hard presentation manifest](data/revision2/hard-manifest.json) provide exact selectors, stages, log IDs and outcomes. The original audit showed missed faults in G02/G07/J01/J02 and only partial J04 coverage. The new tests are calibration probes; full independent final suites remain baseline-design work.

The calibration runner intentionally assembles complete grader classes; these exports must not be handed to a solver. Per-task visible test extraction must withhold future retention/policy methods during development. Private checks and results require separate workspaces, and every solver input needs a file-level whitelist audit. Hard compile guards validate the presentation's build behavior, not actual read isolation. Concrete easy/hard schedules and neutral filler specifications are recorded for baseline instantiation.

## Retention and changed facts

G05 now checks strict reader number grammar at `JsonReader`; G06 checks null-policy isolation at `JsonTreeWriter`. These reuse writer-side development procedures at different locations and have exact checks. DAILY01/02 (#3196/#3190) are **daily-only**; they are no longer controlled retention tasks.

Retention means delayed procedural reuse after intervening tasks, with adaptation frozen during the probe. A baseline schedule must place at least two unrelated intervening episodes after relevant development and before G05/G06. For example: G01/G04, G02/G03, two neutral build/API-inspection episodes, then G05/G06. Those neutral episodes must not disclose the probe solutions. Compare retained state with reset state within the same tier; do not attribute difficulty differences or pretraining knowledge to retention.

The real migration probe observes Gson 2.10.1's `setLenient(false)` accepting legacy `TRUE`, then the current typed API's STRICT rejection and LEGACY_STRICT compatibility. The older reference commit and artifact hash, observed trace origin and endpoint are in [migration-trial.json](data/revision2/migration-trial.json). Typed Strictness and its three modes are introduced in 2.11.0; there was not an earlier typed LEGACY_STRICT API followed by STRICT later.

G07 separately declares a **deliberately planted** epoch-1 memory and current epoch-2 policy. Its [memory record](data/revision2/planted-memory.json) is an experimental manipulation, not naturally acquired experience. Later comparison arms need stale, absent and corrected memory conditions. Authoritative current policy information is appropriate task input; implementation patches and grader answers are not.

## Task-supply trials

[PIT records](data/revision2/pit-trial.json) retain setup, failure/retry diagnostics, mutant statuses, killing tests, mutation types and procedure-family summaries. Mutation runs are network-disabled; setup alone downloads tools/dependencies. The per-class cap is 40 and the trial budget is 30 minutes per repository. Killed mutants are potential tasks, not automatically hard or non-equivalent. Group duplicate source locations, flag obvious getter/setter hints, and independently validate candidate semantic changes. Surviving mutants are not proof of equivalence. The recorded filtering bound is provisional; no PIT mutant is promoted to a validated hard task merely from its status.

The eventual Gson run generated **82** mutants (68 killed, 12 survived, 2 uncovered); Jackson generated **605** (467 killed, 72 survived, 63 uncovered, 2 timed out, 1 memory error). Gson's initial injected JUnit 5 plugin failed on a missing JUnit-platform class; its own JUnit 3/4 suite works with PIT's built-in JUnit support. A transient XML-namespace serialization error in the setup script was corrected without changing tests. These are bounded pools, not estimates of all possible repository faults.

Both Defects4J routes were exercised on **JDK 21**. Standard framework initialization and local Perl dependencies were installed into ignored tooling storage. A version-guard/build-settings variant permits JDK 21/25; generated Ant source/target settings were raised to 8. The framework and direct modernized-Maven replay each reproduce Gson bug 1 and JacksonCore bug 1. Triggering assertions were not weakened. Direct replay copies identical fixed-version triggering classes into both states and records their hashes; the expected failure types match the historical reports.

See [Defects4J results](data/revision2/defects4j-trial.json) and the [historical hard pool](data/revision2/historical-hard-pool.json). These are two accepted historical tasks, not validation of the entire Defects4J catalog or its out-of-the-box JDK 21 support. Historical difficulty and pretraining exposure still need baseline measurement. The trial stopped after the first accepted bug per project, below the five-candidate and two-hour limits.

## Optimization targets

**OPT01/02 are evaluator test cases only.** Their six deliberately broken implementations now enter the full candidate checker: duplicate loss, input mutation, input aliasing, unmerged touching intervals, endpoint error and retained empty intervals. [kernel-controls.json](data/revision2/kernel-controls.json) identifies the exact rejecting assertion for each; positive kernels still pass.

The new in-repository targets are:

1. **OPT03: Gson `JsonWriter.isValidJsonNumber`.** Exact ASCII RFC number grammar, non-null strings bounded to 4096 code units, no mutation. Independent anchored regex reference; 13 development partitions and separate final seeds/shapes. The existing `metrics` module supplies Caliper-style broader benchmarks, but the bounded external driver isolates this scanner without running the broader module.
2. **OPT04: Jackson `Base64Variant.encode`, MIME_NO_LINEFEEDS.** Exact padded, unwrapped, unquoted Base64 for non-null byte arrays up to 1 MiB, input unchanged. Compare against JDK Base64 on 256 development lengths/signed-byte distributions. Preserve other variants through regression checks. Existing `jmh/StringWriteBench.java` supplies an additional later benchmark surface.

**OPT05** is the selected harder open target: vector-assisted UTF-8 validation with a scalar multibyte core, checked independently by JDK CharsetDecoder in REPORT mode. Its contract rejects overlong encodings, surrogates, out-of-range scalars and truncation, preserves input, and bounds work to 1 MiB. A seed passed 1006 development cases. The current Vector API is incubating; compiler/runtime warnings are recorded, not treated as proof. The 0–2 candidate rubric favors it over underspecified shortest-double formatting and broader batch escaping. It is a working seed, not a discovered optimum.

Exact contracts, scores and untouched final distributions are in [optimization-manifest.json](data/optimization-manifest.json); commands and indicative nanosecond/checksum outputs are in [optimization-trial.json](data/revision2/optimization-trial.json). Timings are starting observations from single drivers, not controlled JMH measurements or application speedup claims.

## Isolation and records

[Isolation audit](data/revision2/isolation-audit.json) enumerates old implementation jars in the shared build cache and the known answer locations: source submodules, documentary snapshots, fault/scaffold patches, grader tests, exported archives, compiled outputs and older migration artifacts. Solver runs must mount neither this research repository nor those artifacts. The audit constructs source-only workspaces **outside the repository**, disables network at the OS namespace boundary, and tries a sanitized read-only cache with all Gson/Jackson implementation jars/classes/source archives removed. Publishing-only build extensions may need a versioned research profile; any failed attempts and adaptations are retained in the record. Full solver orchestration remains baseline-design work.

Both targeted offline builds passed in the minimal outside-project mounts. This required disabling the publishing-only extension; Gson also omitted its ProGuard test-obfuscation step for the selected JsonWriter/JavaTime checks because ProGuard's plugin needs an old Gson jar. Main and test Java sources and the selected assertions were unchanged. This profile is **not** evidence that the entire ProGuard-dependent suite works with the sanitized cache: broader checks need a private build-tool stage and a separate implementation-free candidate/test runtime. The full shared build cache is explicitly not claimed answer-free.

The first independent review found shaded Jackson code in PIT's aggregator despite the Maven-coordinate filter. The corrected audit inventories jar contents, including relocated upstream class markers and embedded Maven metadata; mutation tooling stays evaluator-only. Cache readiness uses the measured inventory rather than an assumed Boolean. This does not certify the absence of arbitrarily obfuscated implementations, and no actual solver leakage or compromised calibration outcome was inferred from the discovered path.

The broader mount inventory additionally identified Gson in the cached Maven wrapper distribution. The audit uses a separately sanitized shadow Maven home, inventories Maven/system Java archives as well as the dependency cache, and repeats both bounded offline builds. Installed Maven and evaluator tooling remain intact. The validator re-inspects archive contents and hashes instead of trusting the audit's Boolean.

A second review follow-up found a TeX runtime archive reachable through the broad `/usr` mount. The corrected command replaces that mount with explicit Java/Maven/native-runtime directories; unrelated `/usr/share` content is not exposed. The recorded inventory follows those allowed runtime roots, and validation rejects broad `/usr`, `/lib` or root mounts. Passing checks certify this bounded build view, not complete future solver orchestration.

Copilot inference transport runs outside the offline task/tool boundary. Solver web-search, arbitrary HTTP and upstream-source retrieval are unavailable. Do not reuse this research conversation as a solver episode: it contains answers. Use fresh contexts and explicit memory-scope controls.

Provider accounting is **GitHub Copilot with manual monitoring**. The old Anthropic token-price projections are historical/replaced; early counters are requests, turns, elapsed time and tokens when available. AWS analysis is unchanged. GPU/sysfs failures reflect the sandbox view, not host GPU absence; GPU access is unnecessary here. RAM is recorded in bytes and both GB/GiB units. Local bwrap scripts stay untracked and are excluded through `.git/info/exclude`.

All H/A/E entries are now **Enabling**, under written Direct criteria requiring an implemented hypothesis-specific intervention/comparator and validated outcome/access boundaries. No composition, autonomic learning, utility-learning or persistent-update integrity effect is inferred from simple fault or checker calibration.

## Baseline handoff and closeout

Baseline design must implement fresh solver workspaces and provider/tool separation, frozen grader visibility, agent-created test handling, delay/state schedules, empirical difficulty selection, full independent final suites, and matched-budget learning comparisons. J03 and PIT-derived hard-task curation remain explicitly unaccepted inputs. Broader regression, repeated timings and production-consumer profiling are still needed.

Revision-1 results and failed revision-2 attempts remain evidence. The revision stops for team review after separate-subagent assessment; no commit or push is made.
