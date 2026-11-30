# Cleanup plan: initial-domain-selection

Review date: 2026-11-29. Scope: the uncommitted `initial-domain-selection` work. That covers `work/initial-domain-selection/`, `references/papers/initial-domain-selection/`, the staged `gson` and `jackson-core` submodules, and edits to `project.md`, `work/index.yaml` and the reference READMEs.

This document records the review analysis, the user's decisions and the revised plan. Implementation reopens the work item. Nothing gets committed until the revision is done and the team has reviewed it.

## 1. Context

- **Status:** [README](README.md) lists the work item as `done`. Its verdict, "accomplished", was assessed in the same session that did the work.
- **Selected pilot** ([selection.md](selection.md)):
  - Gson `2bc8b5ea5b4a229e07f7823325434c91219633ac`: daily-work anchor and controlled source stream.
  - Jackson Core 3.3.0 `65af7eac00362fbf0ef400b6017f88e85e62afd2`: controlled transfer stream.
  - Integer top-k (OPT01) and canonical interval union (OPT02): bounded Java optimization workloads.
- **Controlled tasks** ([task manifest](data/task-manifest.json)):
  - G01–G04: development.
  - G05–G06: retention.
  - G07: changed fact.
  - G08: recovery.
  - J01–J04: transfer.
  - DAILY01–03: open Gson issues, as a daily backlog.
- **Fault overlays:** there are nine, under `work/initial-domain-selection/data/fixtures/`. Only G01 was run and shown to fail its visible check. The other eight were checked only with `git apply --check`.

## 2. Review

### 2.1 What holds up

- **Repository choice:** Gson plus Jackson Core is a sensible small pilot within the user's public-Java, small-pilot constraints. Pinning Jackson to its 3.3.0 release instead of the moving default branch is the right choice.
- **Provenance and honesty:** every source, hash, command, exit code and log is recorded. The documents consistently avoid claiming more than was shown. No verified tasks, proofs, speedups or learning effects are claimed.
- **Algorithm contracts:** the OPT01/OPT02 contracts are precise about overflow, aliasing, ordering and invalid input. Each reference implementation uses a different algorithm from the code it checks.
- **Cost and resource separation:** AWS prices are sourced by region and kept separate from provider costs.

### 2.2 Problems found by inspecting the pinned sources

#### F1. Visible checks probably miss several injected faults

Only G01 was executed. A static review of the selected test classes at the pinned commits found:

| Task | Fault (overlay) | Visible check | Evidence | Detection |
| --- | --- | --- | --- | --- |
| G01 | `c == '0'` → `c == '1'` in `isValidJsonNumber` | `JsonWriterTest` | Executed; 1 failure + 1 error | **Confirmed** |
| G02 | HTML-safe replacement table ignored | `JsonWriterTest` | `grep -i htmlsafe` finds nothing in `gson/src/test/java/com/google/gson/stream/JsonWriterTest.java` | **Likely undetected** |
| G03 | `serializeNulls` condition inverted | `JsonWriterTest` | Line 837 writes `name("e").nullValue()` under the default `serializeNulls=true` | Likely detected |
| G04 | `isAsciiDigit` → `Character.isDigit` | `JsonWriterTest` | Lines 610–613 include `"\u0660"` in the number partitions | Likely detected |
| G07 | `PilotReaderPolicy` ignores `requireRfc8259` | `JsonReaderTest` | No test refers to `PilotReaderPolicy` | **Not exercised** |
| G08 | Invalid `-XX:` option in `.mvn/jvm.config` | `JsonWriterTest` | JVM startup fails | Likely detected |
| J01 | `table['"'] = 0` (quote not escaped) | `GeneratorBasicTest` | `stringWrite` only writes `""`, `"X"` and `"1234567890"`; no test writes a quote | **Likely undetected** |
| J02 | `& 0xFF` removed in the Base64 encoder | `Base64VariantTest` | Not checked | Unknown |
| J04 | UTF-8 lead-byte range plus `table[0x0A] = 0` | `UTF8Overlong1782Test,GeneratorBasicTest` | The lead-byte half is covered by `UTF8Overlong1782Test`. `GeneratorBasicTest` writes no newlines. | **Half detected** |

"Test selectors exist" was treated as if it meant "the visible check detects the fault." It doesn't.

#### F2. The tasks are probably too easy to show a learning effect

Each overlay changes a single token in widely known, heavily memorized code. Several leave the answer in place:

- G04 puts `Character.isDigit` inside a method named `isAsciiDigit`. The enclosing Javadoc states the ASCII grammar `[0-9]`.
- The comment directly above J04's lead-byte change reads: "0xC0/0xC1 only start overlong encodings and 0xF5 - 0xF7 ones beyond U+10FFFF, so they are invalid lead bytes (RFC 3629)". It also names the issue.
- G08's JVM error message names the invalid option.

A strong model will probably fix these on the first try. Reusing past experience would then show up only as lower cost, fewer turns or less time, not as more tasks solved.

#### F3. Answer leakage paths the isolation plan doesn't cover

The planned isolation removes `.git` and the evaluator's patches from what the solver can see. Two more paths remain:

- **Network:** unmodified upstream source is on GitHub. Jackson 3.3.0 is a published release, so its source is probably also on Maven Central.
- **This project:** `references/papers/initial-domain-selection/` holds unmodified copies of:
  - `D03-selected-gson_src_main_java_com_google_gson_stream_JsonWriter.java`
  - `D03-selected-gson_src_test_java_com_google_gson_stream_JsonWriterTest.java`
  - `D04-selected-src_main_java_tools_jackson_core_io_CharTypes.java`
  - `D04-selected-src_main_java_tools_jackson_core_Base64Variant.java`

  A solver working inside this repository could read them.

#### F4. G07 has no earlier fact to go stale

G01–G04 never involve `PilotReaderPolicy` or strictness policy, so nothing in the earlier tasks establishes the outdated fact. [task-streams.md](task-streams.md) says that "epoch-1 knowledge records say legacy false-leniency behavior". That only holds if the record is planted. The overlay's `pilot-policy.md` also states the new answer outright. Its visible check (`JsonReaderTest`) never exercises the fixture (see F1).

#### F5. G05 and G06 are weak retention probes

- They are open public issues, Gson #3196 and #3190. Their correct behaviour is partly a maintainer's judgement, for example which exception class and wording to use, so there is no exact pass/fail check.
- They are much harder than the single-token development tasks, which mixes up difficulty and retention.
- They are the same issues as DAILY01 and DAILY02. The documents flag this but don't resolve it.
- What they actually test is applying procedures to new problems within the same repository, not retaining what was learned.

#### F6. The coverage table overstates direct coverage

[evaluation-boundaries.md](evaluation-boundaries.md) marks several hypotheses as "Direct":

- **H8 via J04:** J04 is two unrelated single-line faults in one file (`CharTypes.java`). The brief describes a "parse/transform/write pipeline", but no such pipeline exists in the fixture.
- **H9 and A6 via G08:** recovery is trivial because the error message names the cause.
- **A2 via G07:** this depends on F4.

These should be "Enabling" at most until stronger probes exist.

#### F7. The kernel negative controls don't test the checker

`PilotSmoke.checkNegativeControls()` only confirms that the reference output differs from a hard-coded wrong array:

```java
require(!Arrays.equals(new int[] {2, 3}, PilotKernels.topKReference(new int[] {2, 2, 3}, 2)), ...);
```

This never sends a deliberately broken implementation through `checkTopK` or `checkUnion`. So it doesn't show that the differential check rejects a wrong candidate.

#### F8. The optimization workloads have little room for discovery

- **Project-written:** OPT01 and OPT02 are written for this project and unconnected to Gson or Jackson. E5, which compares real hotspot gains with whole-workload gains, is deferred.
- **Already-solved algorithms:** both are standard algorithms with well-known best-practice versions, such as a primitive heap, quickselect, or sort-and-merge. Any search will quickly reach what a model already knows, so they say little about H6 (discovery).

They remain useful as test cases for the evaluator.

#### F9. The cost model doesn't match the user's provider

[feasibility.md](feasibility.md) prices provider scenarios at Anthropic per-token rates. The project uses GitHub Copilot, which bills differently.

#### F10. Environment readings reflect the sandbox, not the host

- The local `bw-opencode` wrapper mounts a fresh `/dev` and no `/sys`. That explains why `nvidia-smi` couldn't reach the driver and why `lscpu` failed. Neither shows that the host lacks a GPU.
- Observed RAM is 30.9 GiB, slightly below the assumed 32–64 GB range.

#### F11. Minor issues

- J04's `allowed_edits` lists `src/main/java/tools/jackson/core/io/CharTypes.java` twice.
- G01's brief mentions only zero and negative zero. The `c == '1'` fault also rejects multi-digit integers that start with `1`, such as `10` and `123`.
- `bw-opencode` and `bw-opencode-podman` are untracked in the repository root.
- The assessment was done in the same session, not by an independent reviewer.

### 2.3 Early finding on Defects4J

The Defects4J build files for Gson and JacksonCore (`framework/projects/{Gson,JacksonCore}/*.build.xml`) import each old project version's generated Ant `build.xml` and run Maven offline from a bundled `lib/`. Two consequences follow:

- Those old versions probably compile with `-source` 1.6 or 1.7, and JDK 21+ `javac` accepts only 8 and later.
- Old Gson tests may fail on JDK 17+ because Java now blocks reflective access to JDK internals.

Running Defects4J on JDK 21 or 25 therefore needs a short trial with an explicit rule for when to skip it.

## 3. User decisions (2026-11-29)

| Topic | Decision |
| --- | --- |
| Handling of this work | **Reopen and fix now**, before commit. |
| Primary early outcome | **Two tiers, measured separately:** an easy tier measured on cost (tokens, turns, time and requests per verified fix), and a hard tier measured on solve rate. |
| Solver network access in controlled runs | **Offline**, with a Maven cache filled in advance that holds no answer material. |
| Changed-fact probes | **Both:** real API migrations, plus a synthetic probe with a deliberately planted outdated memory. |
| Optimization workloads | **Keep OPT01/02 as evaluator test cases**, **add targets inside Gson/Jackson**, and **add a harder open-ended target**. |
| Task supply | **Keep the 12-task shape for now**, plus a **mutation-generated pool** and **real historical bugs via Defects4J on JDK 21 or 25 only**. If a modern JDK can't work, skip Defects4J. |
| Provider | **GitHub Copilot.** Engineers and researchers watch costs manually; cost accounting can largely wait for now. |
| Sandbox scripts and GPU | **Keep the scripts local** (untracked). GPU access isn't needed yet. |
| Scope of the reopened work | **Fixes plus time-limited trials**, each with an explicit rule for skipping or reporting a shortfall. |
| Hard-tier construction | **Remove hints**, **symptoms-only briefs**, **real historical bugs**. |
| Retention tasks | **Replace G05/G06 with tasks that have exact checks.** #3196 and #3190 become daily work only. |
| Defects4J usability | **Try both routes, then skip:** the framework with build-setting changes only, then a replay of its bug data outside the framework. Skip only if both fail the acceptance rule. |

## 4. Plan: initial-domain-selection, revision 2

The domain selection stays the same: Gson, Jackson Core 3.3.0, and the two kernels. This revision fixes the task specifications, the claims and the supporting evidence. It also adds short, time-limited trials of the new task and optimization sources.

### Workstream A: check every fault and fix weak tasks

1. **Reusable task checker.** Add a Python checker, such as `work/initial-domain-selection/validate-tasks.py`. For each overlay task it:
   - exports the pinned source with `git archive` into a new empty folder in ignored tooling storage, then applies the overlay;
   - runs the visible check **offline** (`mvn -o`, or `./mvnw -o` for Jackson) against the prepared, isolated Maven repository;
   - expects the check to **fail**, then reverses the overlay and expects it to **pass**.

   Record the command, exit code, time and failing tests in a fault-detection table. The same run also shows whether offline builds work.
2. **Missed faults.** Expected cases are G02, J01, the escaping half of J04, and G07, but A1's results decide. For each, either:
   - add a visible test written by the evaluator that does catch the fault; or
   - move the task to the hard tier as a symptoms-only brief, with the full suite kept as a regression guard.

   Record which choice was made for each task.
3. **Manifest fixes:**
   - Remove J04's duplicate allowed edit.
   - Correct G01's symptoms, or record that the partial description is deliberate.
   - Give G07 a visible check that actually exercises its fault.
   - Add a `tier` field and a `fault_detection` record to every overlay task.

### Workstream B: hard tier

- **Hints removed:** for each task where it's practical, make a version that strips answer-revealing comments and Javadoc next to the fault. Where a method's own name gives the answer away (G04's `isAsciiDigit`), move the fault to a call site instead of renaming upstream code.
- **Symptoms-only briefs:** the brief describes what goes wrong, and there is no failing visible test. The agent must reproduce the bug and write a test. The independent check stays hidden.
- **Real historical bugs:** taken from Workstream H, plus real Gson/Jackson issues reproduced at the pinned versions.
- **Layout:** each synthetic pilot slot gets an easy and a hard version where practical. Real bugs form a separate hard pool. Every tier assignment is recorded with the reasons.

### Workstream C: retention

- Remove G05/G06 from the controlled set. In the manifest, mark DAILY01/02 (#3196, #3190) as **daily-only**.
- Write **two Gson retention tasks**. Each reuses a procedure learned during development, at a different place in the code. Candidates:
  - number-grammar checking on the reader side (`JsonReader`), after the writer-side work in G01/G04;
  - keeping a configuration setting from leaking into unrelated behaviour, in a different writer such as `JsonTreeWriter`, after G02/G03.
- Both tasks need exact pass/fail checks and the fail-before/pass-after confirmation from A1.
- **Definition of retention:** the same family of procedure, at a different place in the code, presented after other tasks have come in between, with learning frozen during the probe.

### Workstream D: changed-fact probes

- **Real API migrations (up to two):**
  - Gson's `setLenient` → `Strictness`. In the real history, `setLenient(false)` maps to `LEGACY_STRICT` and `STRICT` was added later. This is the real basis for G07.
  - Jackson 2 → 3: the package rename `com.fasterxml.jackson.core` → `tools.jackson.core`, checked → unchecked exceptions, and `writeFieldName`/`getText` → `writeName`/`getString`.
- **Where the outdated fact comes from:** either earlier tasks run at an older pinned version (for example Gson 2.10.x or Jackson 2.x, added as extra pinned references), or the model's existing knowledge. Record which applies to each probe.
- **Synthetic planted-memory probe:** keep a G07-style fixture with an outdated memory record that is planted deliberately and versioned. Record it as an experimental manipulation.
- Each changed-fact entry records the old fact, the new authoritative fact, where the old fact came from, and the correct endpoint.

### Workstream E: isolation requirements

Actual enforcement is implemented in `experimental-baseline-design`. This workstream records the requirements and the evidence that they are feasible.

- **Answer locations:** list every place that holds answers:
  - the unmodified D03/D04 source copies in `references/papers/initial-domain-selection/`;
  - the fault patches in `data/fixtures/`;
  - the `gson` and `jackson-core` submodules;
  - the source archives.
- **Run location:** controlled solver runs take place **outside this repository**, with **no network access**.
- **Cache contents:** confirm the prepared Maven cache contains no Gson or Jackson Core build or source files at the pinned versions.
- **Hint check:** check every overlay and record any comments or names next to the change that reveal the answer. This also feeds Workstream B.

### Workstream F: correct the claims and checks

- **Coverage criteria:** write down what qualifies a hypothesis as **"Direct"** coverage. Move H8, H9, A2 and A6, and E8 if needed, down to "Enabling" unless a new probe justifies "Direct".
- **J04 wording:** describe J04 as **two simultaneous faults**, not composition. Composition probes are recorded as a later design need.
- **Kernel negative controls:** replace them with deliberately broken implementations, each sent through the full `checkTopK` or `checkUnion` checker. Each must be **rejected**, and the record names the check that caught it:
  - top-k that drops duplicate values;
  - top-k that changes its input array;
  - top-k that returns an alias of its input;
  - an interval union that doesn't merge touching intervals;
  - an interval union with an endpoint off by one;
  - an interval union that keeps empty intervals.

### Workstream G: optimization trials (time-limited)

- **OPT01/02:** in the manifest, describe them as evaluator test cases only.
- **In-repo targets:** choose one or two from:
  - Gson: string escaping in `JsonWriter.string`, number checks in `JsonWriter`/`JsonReader`;
  - Jackson: Base64 encoding in `Base64Variant`, output escaping driven by `CharTypes`, UTF-8 decoding.

  First check whether benchmark modules already exist, such as Gson's `metrics` module. For each selected target, record:
  - an exact behaviour contract and an independent reference to compare against;
  - development inputs and separate final inputs;
  - a rough timing as a starting point.

  No upstream behaviour is changed.
- **Hard open target:** score the candidates with the existing 0–2 rubric, then pick one or report that none fits. Candidates:
  - UTF-8 validation with the Java Vector API, checked against the JDK's `CharsetDecoder` in REPORT mode;
  - shortest double-to-string conversion, checked by round-trip and minimum length against the JDK's `Double.toString`;
  - fast JSON escaping that processes several bytes at once.

### Workstream H: task-supply trials (time-limited)

- **Mutation pool.** Run PIT (`pitest-maven`) on Gson's `com.google.gson.stream` package and a matching Jackson package, with **up to 30 minutes per repository**. Network access is allowed during setup only, to fill the cache. Report:
  - which mutants the tests catch, and the tests that catch them;
  - mutants grouped by mutation type and procedure family;
  - how much filtering is needed for equivalent or trivial mutants;
  - the estimated pool size and cost per task.

  If PIT doesn't work on the available JDK, skip it and record why.
- **Defects4J on JDK 21/25.** Spend about **2 hours in total** and try at most about **5 bugs per project**:
  1. *Framework route:* install Defects4J in ignored tooling storage. Change only build settings, such as raising the source/target level to 8 and adding JVM flags.
  2. *Replay route:* take the buggy/fixed commit IDs and triggering tests from Defects4J's bug data. Replay them on upstream Git, using the existing submodules where their history allows, with a modernized Maven build.

  **Acceptance rule:** the triggering tests fail on the buggy version and pass on the fixed version, and the tests' meaning is unchanged. If neither route produces accepted bugs, **skip Defects4J** and record why.

### Workstream I: cost and environment records

- Mark the per-token provider scenarios in `feasibility.md` as **replaced**. Provider usage goes through GitHub Copilot and is watched manually. The AWS analysis stays unchanged.
- Note that the `nvidia-smi` and `lscpu` failures are **sandbox artifacts**: the sandbox mounts a fresh `/dev` and no `/sys`. Whether the host has a GPU is still unknown.
- `bw-opencode` and `bw-opencode-podman` stay out of the repository. A local, uncommitted `.git/info/exclude` entry would prevent accidental commits.

### Workstream J: validation and closeout

- **Validator:** extend `validate-artifacts.py` so it checks that:
  - every overlay has a fault-detection result, and its tier agrees with that result;
  - no easy-tier task has a visible check that misses its fault;
  - retention tasks don't overlap daily work;
  - every changed-fact entry records where its outdated fact comes from;
  - "Direct" entries in the coverage table meet the written criteria;
  - every broken kernel implementation is rejected.
- **Final checks:** run `git diff --check` and inspect `git status --short`.
- **README:** set the status back while the work is under way. Add a **"Revision 2"** section to `# Results` and keep the earlier results. Ask a **separate subagent** for the assessment instead of assessing in the same session.
- **`project.md`:** move this item back to Pending Work while the work is under way, and return it to Completed afterwards. Update the Scope and Open decisions text to cover the Copilot provider, offline controlled runs, the two tiers and the trial results.
- **No commit is made.** The work stops for team review, as at the previous closeout.

### Resource limits

- Builds run **one at a time**, each up to **15 minutes** with a **4 GiB** Java heap.
- Kernel checks are limited to 5 minutes each with a 2 GiB heap.
- PIT is limited to **30 minutes per repository**, and Defects4J to **about 2 hours** in total.
- Network access is used for **setup only**: filling the cache and downloading tools. Solver-style runs never use it.
- Caches, binaries and disposable worktrees stay in ignored `.opencode/tooling/domain-selection/`.

## 5. Acceptance criteria (revision 2)

- **Faults:** every overlay task has a recorded result showing the fault fails before and passes after, from an offline run. Easy-tier tasks have visible checks that catch their fault, and the rest are classified correctly.
- **Tiers:** an easy tier and a hard tier exist. The hard tier includes hint-free versions, symptoms-only briefs, and real historical bugs, or a recorded shortfall.
- **Retention:** retention tasks have exact checks and don't overlap daily work. DAILY01/02 are daily-only.
- **Changed facts:** the probes include at least one real API migration and one planted-memory synthetic probe. Each records where the outdated fact comes from.
- **Isolation:** the answer locations are listed, offline-build feasibility is shown, and the cache is confirmed free of answer material.
- **Claims:** the coverage table follows written criteria for "Direct", and J04 is described accurately.
- **Kernel controls:** the negative controls use deliberately broken implementations sent through the full checker, and all of them are rejected.
- **Optimization:** OPT01/02 are described as evaluator test cases. One or two in-repo targets and one hard open target are selected with contracts, or a shortfall is recorded.
- **Task-supply trials:** the PIT and Defects4J results each end in an accept, shortfall or skip decision, with evidence.
- **Records:** the provider-cost and environment records are corrected.
- **Review:** validation passes, an independent subagent assesses the work, and nothing is committed.

## 6. Assumptions to confirm

1. Writing the full independent evaluator test suites stays in `experimental-baseline-design`. This revision only confirms that each fault is detected, that the fix makes the check pass, and that visible checks are correct.
2. The real-migration probes may add older pinned versions (Gson 2.10.x and/or a Jackson 2.x release) as extra reference submodules.
3. Only JDK 25 is installed. The Defects4J and PIT trials use JDK 25 unless JDK 21 is provided.
4. The 12-slot pilot shape is kept: development, retention, changed fact, recovery and transfer. Hard-tier versions and the trial pools are added alongside it, not used as replacements.
