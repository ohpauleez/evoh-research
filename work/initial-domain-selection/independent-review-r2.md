# Independent assessment — initial-domain-selection revision 2

## Verdict: partial

Assessed independently from disk against `cleanup-initial-domain-selection.md`, especially sections 3–6, and the current README Goal, Instructions and Revision 2 Results. The domain choice and most bounded calibration work are substantiated. Eleven easy overlays and ten hard counterparts have recorded intended failures and repaired passes; two historical bugs have convincing modern-JDK reproduction evidence; retention replacements, migration provenance, kernel controls and new optimization targets materially address the original review.

One explicit revision acceptance criterion is not met: the supposedly implementation-free solver cache still contains a shaded Jackson Core implementation. This contradicts the isolation audit and readiness summaries, rather than merely being deferred solver orchestration. Consequently I cannot endorse the current unqualified completed-execution/readiness claim. The remaining full solver isolation and independent final suites are expressly deferred by the contract and are not themselves grounds for this verdict.

No unexecuted or unrejected fault was found counted as accepted. J03 is explicitly unaccepted, G08-hard is excluded, and PIT mutants are candidates with zero validated hard tasks. Correctness and empirical difficulty claims are generally appropriately bounded. “Hidden/private” describes intended evaluator ownership, not a demonstrated visibility boundary in the calibration runner.

## Checks performed

- Read the authoritative cleanup contract; current README, `revision2.md`, `selection.md`, `task-streams.md`, `evaluation-boundaries.md`; current task manifest; all requested revision-2 result records, evidence manifest and validation record.
- Inspected `validate-tasks.py`, `revision2_support.py`, `audit-isolation.py`, `trial-defects4j.py`, `validate-artifacts.py`, selected scaffolding/fault patches, both evaluator probe classes, `PilotSmoke.java`, and all three new optimization drivers.
- Cross-checked every accepted easy/hard task's visible, independent and repair log metadata against its manifest entry. Inspected actual diagnostic text for reader/tree retention faults, both J04 components, historical failures, PIT outcomes, kernel rejections and the sanitized-cache Gson build.
- Recomputed all **378** evidence-manifest hashes: no mismatch. Executed `validate-artifacts.py` through `runpy` with its two result-file writes suppressed to preserve artifacts: **PASS**, 212 JSON files, 11 base overlays, 10 hard presentations, 2 historical tasks and 6 negative controls. This pass does not resolve the substantive cache finding below.
- Compared both historical triggering-class hashes with `git show` at the recorded fixed upstream commits and with the buggy/fixed replay exports: byte-identical in all comparisons.
- Inspected ZIP contents of **661 cache jars**, including relocated package names, and inspected shaded `CharTypes` bytecode with `javap`. This is artifact inspection, not a build or trial rerun.
- Inspected `git status --short`; `git diff --check` and `git diff --cached --check` both passed. Existing staged submodules and uncommitted research changes were left intact.
- No repository builds, PIT/Defects4J/optimization trials, network requests, commits, pushes, status edits or artifact repairs were performed. This assessment is the only authored project file.

## Contract results and evidence locators

| Area | Assessment | Disk evidence |
| --- | --- | --- |
| Fault calibration | Supported: all 21 accepted presentations have intended failure stages and repaired nonempty test runs. G08 is correctly a startup fault, not a test assertion. | `data/task-manifest.json`: `fault_detection`; `data/revision2/fault-detection.json`; corresponding `data/revision2/logs/*.json` and `.txt`. |
| Previously missed faults | Supported: exact new probes detect G02/G07/J01/J02. J04 fails both named probes, rather than accepting a partial repair. | Gson `Revision2ProbeTest.java:15–30,69–88`; Jackson `Revision2ProbeTest.java:20–63`; `logs/revised-J04-fault.txt:66–92` and `logs/hard-clean-J04-hard-fault.txt:66–92`. |
| Hard presentations | Source/presentation calibration supported; actual withholding is specified and deferred. Passing compile guards do not establish read isolation. G04's fault is at the fractional-digit call site, preserving its helper. | `data/revision2/fixtures/G04-hard.patch:4–11`; hard entries' `solver_excluded_paths`, `hint_audit` and guard logs; `validate-tasks.py:28–43`. |
| Retention | Exact replacement tasks and declared delay/freeze protocol supported. Schedule is `G01,G04,G02,G03,FILLER1,FILLER2,G05,G06`; G05 depends on G01/G04 and G06 on G02/G03. Daily issue overlap is removed. Future-task visibility needs particular care. | `data/task-manifest.json`: `retention_schedule`, G05/G06 `retention_protocol`, daily `usage`; Gson probes `:32–67`; `logs/corrected-G05-fault.txt:69–82`, `logs/corrected-G06-fault.txt:69–81`. |
| Changed facts | Real older/current API behavior and explicitly planted stale memory are supported; no naturally learned-memory efficacy is claimed. | `data/revision2/migration-trial.json`: artifact/commit identities, origin and endpoint; `data/revision2/planted-memory.json`; migration sources/logs; `revision2.md:20–22`. |
| Kernel controls | Supported: six broken candidates enter the same full checkers and are rejected at the expected assertion, with unexpected exceptions/failures not accepted. | `data/smoke/PilotSmoke.java:68–107,126–159`; `data/revision2/kernel-controls.json`; `logs/kernel-r2-check.txt:2–8`. |
| PIT supply | Supported as bounded candidate pools. Actual successful logs show 82/68 generated/killed for Gson and 605 total for Jackson. Jackson's 470 aggregate detected includes timeout/memory outcomes; the manifest correctly distinguishes 467 KILLED, 2 TIMED_OUT and 1 MEMORY_ERROR. | `data/revision2/pit-trial.json`: counts, filtering bounds and retry records; `logs/pit-gson-classpath-fixed.txt:1141–1146`; `logs/pit-jackson-core-mutations.txt:223–228`. |
| Historical bugs | Supported for Gson 1 and JacksonCore 1 only, through both adapted routes. Triggering assertions are unchanged; framework test exit zero is interpreted with its `failing_tests` report, not mistaken for a buggy pass. | `data/revision2/defects4j-trial.json`: replay and corrected framework observations; `data/revision2/historical-hard-pool.json`; replay buggy logs `:44–77` / `:90–114`; upstream/export hash comparisons. |
| Optimization | Supported as bounded oracle/driver feasibility: 13 number partitions, 256 Base64 lengths and 1006 UTF-8 cases. OPT01/02 are evaluator fixtures. No speedup, optimum, universal preservation or solver-discovery result is established. | `data/optimization-manifest.json`; `data/revision2/optimization-trial.json`; `data/revision2/optimization/*.java`. |
| Offline builds | Passing outside-project, OS-network-disabled targeted builds are supported. Publishing/ProGuard adaptations are build-only, with their limited suite scope accurately disclosed. The cache's answer-free claim is false. | `audit-isolation.py:43–66,87–101`; `data/revision2/isolation-audit.json`; `logs/isolation-proguard-disabled-gson.txt:32–89,94`; Jackson final log. |
| Claims/records | All H/A/E entries are Enabling; Copilot/manual monitoring and sandbox hardware limitations are corrected. One current benchmark paragraph remains stale. | `evaluation-boundaries.md:28–54`; `revision2.md:55–57`; finding R2-03 below. |

Paths in this table are relative to `work/initial-domain-selection/` unless explicitly named otherwise.

## Actionable findings

### R2-01 — High: sanitized cache contains answer-bearing shaded Jackson classes

**Observed artifact:**

`.opencode/tooling/domain-selection/revision2/m2-answer-free/org/pitest/pitest-aggregator/1.30.2/pitest-aggregator-1.30.2.jar`

SHA-256: `451a5fefa3695d3ecc86281bbb172f41c4ee5641c52803d1ec3abf683d953906`.

It contains **220** class entries matching `/jackson/core/`, including:

- `pitest/fasterxml/jackson/core/Base64Variant.class`
- `pitest/fasterxml/jackson/core/io/CharTypes.class`
- `pitest/fasterxml/jackson/core/json/UTF8StreamJsonParser.class`
- `pitest/fasterxml/jackson/core/json/UTF8JsonGenerator.class`
- `pitest/fasterxml/jackson/core/json/WriterBasedJsonGenerator.class`

Its embedded `META-INF/maven/com.fasterxml.jackson.core/jackson-core/pom.properties` identifies **Jackson Core 2.22.3**. `javap -c -p` exposes the quote/newline escape-table initialization; it is executable implementation material relevant to J01/J02/J04, even though it is not the exact pilot release. This jar is directly readable under the `/cache` mount used by both accepted isolation runs.

**Cause:** `audit-isolation.py:17–20` filters Maven path prefixes and file suffixes, not jar contents or relocated classes. `:68–70` then assigns `sanitized_cache_contains_target_implementation_artifacts: false` without verifying that property. `validate-artifacts.py:163–167` trusts that Boolean. Hash validation cannot establish the semantic property.

**Impact:** cleanup section 5's cache-free-of-answer-material criterion is unmet. `README.md:80`, `revision2.md:49–51` and `selection.md:23` overstate implementation-free feasibility. The offline build successes remain valid, but were obtained with a cache containing another upstream implementation. This is an identified answer path, not proof of actual solver leakage or compromised calibration outcomes.

**Action:** exclude PIT's aggregator from solver-facing caches, keep mutation tooling evaluator-only, inspect all solver-mounted archives for original and relocated target implementations, and replace the audit's assumed Boolean with measured inventory evidence. Amend the readiness claim or record an explicit shortfall until an actually sanitized cache has the required bounded build evidence. ProGuard and Spotless jars also have `/gson/`-named classes; those names alone are not proof of embedded upstream Gson and need classification rather than indiscriminate counting.

### R2-02 — Medium: visibility specifications must prevent future retention answers in development inputs

This is a **baseline-design prerequisite**, not a demand to implement the full solver now. The current calibration runner copies the entire Gson `Revision2ProbeTest.java` into development exports (`validate-tasks.py:30–33`), including the exact G05/G06 and G07 checks. For hard runs it also retains upstream tests, injected graders and subsequent Surefire outputs in the same workspace. The runner never applies `solver_excluded_paths`; its network-disabled wrapper mounts the research filesystem read-only (`revision2_support.py:34–36`).

Thus the recorded hard guards show that compilation passes, not that graders are inaccessible. More subtly, an easy development workspace assembled verbatim from today's manifest could reveal later retention answers before the intervening episodes. Delay alone does not restore a holdout. The current reports generally acknowledge deferred enforcement, so I found no established empirical hidden-test claim; phrases saying tests “are excluded” should be read as requirements rather than measurements.

**Action:** make the baseline handoff explicitly require per-task visible test extraction, hiding future-task methods/classes from development episodes, separate private grading workspaces/output handling, and a file-level solver-input audit. Define fresh hard-tier schedules using counterpart IDs, instantiate the neutral filler episodes, freeze adaptation during probes, and compare retained/reset state within the same tier. Do not pass these calibration exports directly to a solver.

### R2-03 — Low: current benchmark section still denies the executed Defects4J trials

`evaluation-boundaries.md:7` says “No installation or `defects4j` run occurred” and discusses only JDK 25 evidence, despite revision 2's JDK 21 framework/replay trials. Unlike the explicitly preserved revision-1 results, this paragraph is in a current authoritative boundary document.

**Action:** mark its former feasibility statement as revision-1 history or replace it with the two accepted adapted cases and the explicit limitation that the entire catalog/out-of-the-box modern-JDK support was not validated.

## Serious remaining baseline prerequisites and claim limits

- **Solver/evaluator isolation:** eliminate the observed shaded implementation path, audit all mounts/tool caches, enforce fresh contexts and brokered inference transport, and separate private tests/results from writable solver material. Full orchestration is legitimately deferred; the cache contradiction requires correction at this revision boundary.
- **Outcome suites:** the same visible probe can be recorded under both `visible` and `independent` for easy tasks. This is fault calibration, not an independent final suite. Broader regression guards, variant/input coverage and agent-created reproductions remain required. J02 currently checks only MIME_NO_LINEFEEDS; J04's newline check uses the character generator; G06's selected failure is a missing-member NPE. Those are legitimate fault detections, not comprehensive API correctness evidence.
- **Difficulty/retention/transfer:** no solver trial establishes hard-tier solve rate, frontier-model difficulty, newly learned knowledge or memory benefit. The real historical pool is valid task availability evidence with public contamination risk. J03 and uncured PIT mutations must stay outside accepted scores. J04 supplies simultaneous faults, not genuine procedure composition.
- **Optimization:** current drivers have small development corpora and single indicative timings. Base64/UTF-8 drivers compare outputs but do not themselves assert every ownership/invalid-input obligation in the contracts. Final distributions, wider adversarial coverage, repeated performance measurement and real-consumer profiling remain baseline work. The bounded results do not imply universal correctness or application speedups.

The handoff is otherwise concrete and sufficient to begin baseline design after correcting the cache claim. Most of the revision's original deficiencies were genuinely repaired; the partial verdict is driven by a specific falsified isolation prerequisite, not by requiring the deferred baseline implementation to be completed now.

## Follow-up assessment — corrected revision

### New verdict: partial

The initial assessment above is preserved. I independently inspected the corrected artifacts, cache/runtime jar contents, recorded commands and logs. **R2-02 and R2-03 are resolved at the bounded revision scope. The specific PIT/cache and Maven-wrapper artifacts in R2-01 were successfully removed from their solver-facing copies, but R2-01 remains unresolved overall:** both accepted isolation commands still expose another recognized upstream implementation through their full `/usr` mount.

This is a concrete omission from the mounted-runtime inventory, not a requirement to certify arbitrary obfuscation or complete the deferred solver harness. The new successful build evidence and all inventoried jar hashes are valid; they do not establish an implementation-free mounted runtime.

### Follow-up checks and supported corrections

- Re-read corrected `audit-isolation.py`, `validate-artifacts.py`, `revision2.md`, `evaluation-boundaries.md`, `selection.md`, `task-streams.md`, and the task manifest's visibility, filler and hard-schedule additions.
- Independently enumerated and inspected **660 dependency-cache jars**. Their path set exactly matches `archive_inventory`; every hash and recorded recognized-marker list matches; none contains the audit's recognized upstream implementation markers. The shaded PIT aggregator is absent from this cache, and its preserved evaluator copy has the hash/markers recorded in `shaded_removed`.
- Independently enumerated and inspected **284 runtime inventory entries** from the shadow Maven home, `/usr/share/maven` and `/usr/share/java`. Their path set exactly matches the recorded inventory; every hash and marker list matches; no recognized upstream markers occur in those entries. The original wrapper's Gson 2.13.1 jar is absent from the shadow home, and its preserved original copy matches `runtime_removed`.
- Broad package-name inspection still finds ProGuard's Gson optimizer classes and Spotless's Gson adapter classes in the dependency cache. These are distinguishable tool classes, not a detected embedded upstream Gson implementation. The shadow Maven home has no leftover distribution ZIP/TAR containing the removed Gson jar among its enumerated files.
- Recomputed all **386 evidence hashes** with no mismatch. Re-ran the validator read-only, suppressing result writes and Python bytecode writes: **PASS**, **216 JSON files**, 11 easy overlays, 10 hard presentations, 2 historical tasks and 6 rejected controls.
- Inspected both new `.txt` logs and `.json` command records. `isolation-runtime-audited-gson.txt:61,77,89,94,116` records 56 JsonWriter tests plus 23 JavaTime tests, build success and exit zero; `isolation-runtime-audited-jackson-core.txt:64,71,76,98` records 5 Base64Variant tests, build success and exit zero. Both exact timed commands mount `revision2/maven-home-answer-free` at `/maven-home` and set `MAVEN_USER_HOME=/maven-home`; neither mounts the original wrapper cache. These are passing runs with the shadow runtime actually specified, not renamed older logs.
- Extended inspection beyond the inventory's selected runtime directories to jars in the system trees exposed by the commands (`/usr`, `/lib`, `/lib64`, `/bin`, `/etc`). That found the additional implementation below. Broken LibreOffice symlinks could not be opened and were not treated as inspected clean archives.
- No builds/trials or network requests were made, and no artifact other than this appended assessment was changed.

### Finding disposition

| Finding | Follow-up disposition |
| --- | --- |
| R2-01 | **Partially repaired; still open, High.** Dependency-cache shading and wrapper-runtime Gson paths are repaired, but a recognized implementation remains readable through `/usr`. |
| R2-02 | **Resolved for revision scope.** `revision2.md:14` and `evaluation-boundaries.md:26` expressly prohibit using complete calibration exports as solver inputs, require current-task visible extraction/future G05/G06/G07 withholding, and require private grading workspaces/results plus file-level audits. The task manifest declares these as unimplemented baseline requirements, gives concrete neutral filler endpoints, and records the counterpart-ID hard schedule. Actual enforcement remains appropriately deferred. |
| R2-03 | **Resolved.** `evaluation-boundaries.md:7` now accurately describes the two adapted JDK 21 historical cases and limits catalog/out-of-the-box support claims. |

### R2-01 follow-up — High: full `/usr` mount exposes Gson embedded in TeX tooling

**Observed mounted artifact:** `/usr/share/texlive/texmf-dist/scripts/texplate/texplate.jar`

SHA-256: `8edd1d6e0c8356136ba8bd2aeb84cea634c74a1ad5538da6e678700460e95184`.

The jar contains **173 upstream Gson class entries**, including `com/google/gson/Gson.class`, `com/google/gson/stream/JsonReader.class`, `com/google/gson/stream/JsonWriter.class` and `com/google/gson/internal/bind/JsonTreeWriter.class`. Its embedded `META-INF/maven/com.google.code.gson/gson/pom.properties` identifies **Gson 2.8.1**. `javap -p` successfully exposes the upstream writer's HTML-safe/null settings, replacement tables and writer methods. This is recognized, ordinary implementation material relevant to the selected task families, not merely a Gson-named tooling adapter or an arbitrarily obfuscated artifact.

**Why it remains accessible:** `audit-isolation.py:75–77` inventories only the shadow Maven home, `/usr/share/maven` and `/usr/share/java`. However, `:94–95` mounts all of `/usr`; both new logs' timed command lines confirm `--ro-bind /usr /usr`. The TeX jar is absent from `runtime_archive_inventory` and is not masked by a later mount. It therefore remains readable in both purportedly sanitized outside-project mounts even though Maven does not need it.

**Validator gap:** `validate-artifacts.py:177–180` re-inspects each recorded runtime entry but does not derive archive coverage from the complete mounted trees. It correctly verifies the inventory entries and still passes while this recognized implementation is omitted. The new marker/hash recomputation repairs trust in individual entries, not completeness of the runtime boundary.

**Action:** restrict or mask unrelated system directories, or sanitize a runtime view covering every solver-readable mounted tree; then inventory the resulting actual mount view, independently check inventory completeness, and obtain the required bounded offline-build evidence against that view. If the revision instead retains these mounts, explicitly record an isolation shortfall and remove the implementation-free runtime readiness claim. Arbitrary-obfuscation caveats do not account for this recognized and directly mounted Gson implementation.

### Remaining scope judgment

No new unexecuted/unrejected accepted fault, overstated empirical difficulty result, or claimed final hidden-suite completion was found. Full solver orchestration, access enforcement, independent final suites, matched-tier retention comparisons, PIT curation, broader regression and repeated profiling remain legitimate baseline prerequisites. The visibility handoff is now explicit enough for this revision. The sole remaining bounded-revision blocker is the concrete mounted-runtime answer path above; it prevents upgrading the verdict to accomplished despite the otherwise successful corrections.

## Second follow-up assessment — minimal runtime boundary

### New verdict: accomplished

**Recommended next status: done**, for this bounded domain-selection/calibration revision, followed by the requested team review. All prior partial assessments and their evidence remain preserved above. **R2-01 is now resolved at this revision's scope; R2-02 and R2-03 remain resolved. No bounded-revision blocker remains.**

The current accepted runs use explicitly selected runtime directories instead of the broad `/usr` and `/lib` mounts. Independent inspection supports both the exclusion of the previously identified TeX/Gson artifact and the absence of recognized upstream implementation markers from the allowed cache/runtime jars. Passing targeted builds are recorded against this corrected boundary. This supports bounded isolation feasibility, not universal certification of arbitrary obfuscation or completed later solver isolation.

### Independent checks and evidence

- Read the current `audit-isolation.py`, validator mount checks, `data/revision2/isolation-audit.json`, and both accepted `isolation-minimal-runtime-*.txt/.json` records. The record is `isolation-audit.json`, rather than `audit-isolation.json`.
- Extracted every source/destination bind from both accepted `actual_command` arrays. They expose `/usr/bin`, `/usr/share/maven`, `/usr/share/java`, `/usr/lib/jvm`, `/usr/lib/x86_64-linux-gnu`, `/lib/x86_64-linux-gnu`, `/lib64`, `/bin`, `/etc`, the task export at `/work`, the sanitized cache at `/cache`, and the sanitized shadow Maven home at `/maven-home`. Neither command binds `/`, `/usr`, `/lib`, the research repository, original Maven home, or original dependency cache. The native-library and `/bin` aliases were included in my archive scan even though the runtime whitelist lists their primary roots.
- Independently re-enumerated **660 cache jars** and **288 runtime inventory entries** from `runtime_mount_whitelist`. Both actual path sets exactly match their respective recorded inventories; every hash and recognized-marker list matches, with **zero recognized upstream implementation markers**. Scanning all available bound runtime/cache source trees, deduplicated by resolved file path, inspected **803 distinct jar files** and found no recognized upstream implementation markers. The scan excludes the already-deleted temporary task exports: candidate source/build outputs are intentionally separate from runtime/cache answer material.
- Examined relevant path/symlink behavior. `/usr/bin/mvn` points through `/etc/alternatives/mvn` to the explicitly mounted `/usr/share/maven/bin/mvn`. `/usr/bin/texplate` points to `../share/texlive/texmf-dist/scripts/texplate/texplate.sh`, whose target directory is **not mounted**. A symlink does not mount its host target into the namespace. `/bin`, `/lib` and `/lib64` are not host symlinks in this environment; mounting the specified children/aliases does not introduce all of `/usr/share`.
- The formerly exposed `/usr/share/texlive/texmf-dist/scripts/texplate/texplate.jar` still exists on the host, but is outside every bind destination in these accepted commands. The described mount namespace supplies selected children under otherwise newly constructed `/usr/share`, so the ordinary TeX jar path and the `texplate` launcher target are unavailable there. This conclusion is based on disk inspection of the exact boundary and symlinks; I did not launch another namespace or rerun a build.
- Checked new diagnostic text against command metadata: `logs/isolation-minimal-runtime-gson.txt:61,77,89,94,116` shows **56 JsonWriter + 23 JavaTime tests**, success and exit zero; `logs/isolation-minimal-runtime-jackson-core.txt:64,71,76,98` shows **5 Base64Variant tests**, success and exit zero. Both timed command lines contain the restricted mounts, sanitized cache and shadow Maven home; these results are not merely older broad-mount runs reclassified as accepted.
- Recomputed all **390 evidence-manifest hashes**: no mismatch. Ran the validator read-only with result writes and Python bytecode writes suppressed: **PASS**, **218 JSON files**, 11 easy overlays, 10 hard presentations, 2 historical tasks and 6 rejected controls. `validate-artifacts.py:184–188` now rejects broad `/usr`, `/lib` or `/` read-only binds in accepted commands and requires the audited shadow Maven home.
- No builds, trials, network requests, status changes or artifact repairs were performed. This appended assessment is the only authored change.

### Final disposition and remaining baseline prerequisites

| Finding | Current disposition |
| --- | --- |
| R2-01 — cache/runtime answer material | **Resolved at bounded revision scope.** Identified dependency/wrapper implementations were removed from solver-facing copies; unrelated TeX content is excluded by the accepted minimal mounts; measured inventories and passing bounded builds substantiate the corrected feasibility claim. |
| R2-02 — calibration visibility/retention | **Resolved as a concrete handoff requirement.** Complete calibration exports remain private; per-task visible extraction, future retention/policy withholding, private grading/output handling and tier-specific delay schedules are expressly required. Enforcement is deferred by the contract. |
| R2-03 — stale Defects4J paragraph | **Resolved.** Current boundaries accurately state the two adapted JDK 21 cases and their limited scope. |

Before scored baseline experiments, baseline design must still:

1. Implement and audit actual fresh solver contexts/workspaces, the complete process/tool/provider boundary, per-task visibility extraction, private grader/result handling and agent-created test execution. Re-audit the effective mount view when runtime/cache inputs change; marker scanning is not proof that arbitrary obfuscation is absent.
2. Materialize full independent final suites and broader regression checks, including variant, ownership and adversarial input coverage. Calibration probes and upstream triggering tests retain their stated bounded correctness scope.
3. Enforce frozen adaptation and neutral delays in easy/hard retention schedules, compare retained/reset state within matched tiers, and implement planted/absent/corrected memory conditions. Measure empirical difficulty rather than treating presentation labels as solve-rate evidence.
4. Keep J03 unaccepted and curate PIT candidates for semantic validity, overlap, triviality and difficulty before scoring. Preserve historical contamination caveats and design genuine procedure-composition probes.
5. Establish untouched final optimization inputs, repeated timing/JMH methodology, workload/consumer profiling, matched-budget comparisons and research trace/cost accounting.

These are expressly deferred experimental-baseline prerequisites, not remaining acceptance failures for this revision. No unexecuted/unrejected fault is counted as accepted, and no observed calibration result establishes universal correctness, empirical hard-tier difficulty, learning efficacy or application speedup.
