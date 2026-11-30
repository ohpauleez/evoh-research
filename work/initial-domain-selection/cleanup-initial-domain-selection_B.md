# Cleanup review B: initial-domain-selection, revision 2

Review date: 2026-11-30. This is a follow-up review of the revision-2 implementation produced from [cleanup-initial-domain-selection.md](cleanup-initial-domain-selection.md). It covers the current uncommitted `initial-domain-selection` work:

- `work/initial-domain-selection/`;
- `references/papers/initial-domain-selection/`;
- the staged `gson`, `jackson-core` and `defects4j` submodules;
- the edits to `project.md`, `work/index.yaml` and the reference READMEs.

As requested, this review focuses on substantive issues, not style or wording.

## 1. Context

- **Status:** the [README](README.md) now carries a "Revision 2" results section. Its verdict, from a separate-subagent assessment, is `accomplished`, with `done` as the recommended status. In `project.md` the item is back under Completed Work.
- **Main documents:** [revision2.md](revision2.md), [task-streams.md](task-streams.md), [selection.md](selection.md) and [independent-review-r2.md](independent-review-r2.md).
- **Main data:** the [task manifest](data/task-manifest.json) and the files under `work/initial-domain-selection/data/revision2/`:
  - fault-detection and hard-tier manifests;
  - PIT and Defects4J trial records;
  - the historical pool;
  - migration and planted-memory records;
  - kernel controls and the isolation audit;
  - validation results and evidence hashes.
- **Scripts added:**
  - `validate-tasks.py`, `revise-task-manifest.py`, `audit-isolation.py`;
  - `trial-pit.py`, `trial-defects4j.py`, `trial-migration.py`, `trial-optimization.py`;
  - `finalize-revision2.py`, `revision2_support.py`.

## 2. Review

### 2.1 What the revision fixed

The revision fixes the substantive problems from the first review.

- **Fault calibration:** all 11 easy-tier overlays were run offline. Each fails before repair and passes after.
  - G02, G07, J01 and J02 now have visible checks written by the evaluator that catch their faults.
  - J04's two faults are checked separately and described as two simultaneous faults, not composition.
  - The misses found originally and failed intermediate attempts are kept as evidence.
- **Hard tier:** ten hard versions have a compile-only visible check, hidden checks that fail before repair, and a passing repair.
  - G04's hard version moves the fault to a call site, so the `isAsciiDigit` helper stays correct.
  - G08 is honestly left as easy-only, because its error message names the cause.
- **Retention:**
  - G05 now checks strict number grammar in `JsonReader`; G06 checks null-member handling in `JsonTreeWriter`. Both have exact checks.
  - DAILY01/02 (#3196, #3190) are daily-only.
  - Retention is now defined as reusing a procedure after a delay, at a different place in the code, after at least two intervening episodes, with learning frozen.
- **Changed facts:**
  - The real Gson migration is traced, with the old fact's source recorded: `setLenient(false)` accepts legacy `TRUE` in 2.10.1, and typed `Strictness` arrived in 2.11.0.
  - G07's planted memory is labelled as a deliberate experimental manipulation, and comparison conditions with an outdated, absent or corrected memory are required.
- **Kernel controls:** six deliberately broken implementations go through the full checker, and each is rejected at the expected assertion. Correct kernels still pass.
- **Optimization:**
  - OPT01/02 are relabelled as evaluator fixtures.
  - OPT03 (Gson `isValidJsonNumber`) and OPT04 (Jackson `Base64Variant.encode`) are real in-repository targets.
  - OPT05, vector-assisted UTF-8 validation checked against `CharsetDecoder`, is a sensible harder open target.
  - No speedup is claimed.
- **Task-supply trials:**
  - PIT generated 82 Gson mutants (68 killed) and 605 Jackson mutants (467 killed), with records grouped by type and procedure family and a provisional filtering estimate.
  - Both Defects4J routes work on JDK 21: the adapted framework and direct replay. Each accepts one bug per project without weakening the triggering assertions.
- **Isolation:** this went well beyond the plan.
  - The audit builds outside the repository with the network switched off at the operating-system level.
  - It inspects the contents of jar files, not just Maven coordinates.
  - The independent review found shaded Jackson classes inside PIT, a Gson jar in the Maven wrapper, and a broad `/usr` mount. All three were removed, and both targeted offline builds pass in the restricted view.
- **Claims and records:**
  - Every hypothesis is now marked "Enabling", under written criteria for "Direct".
  - Copilot with manual monitoring replaces the per-token scenarios.
  - The GPU and CPU-detail failures are attributed to the sandbox.
  - The local `bwrap` scripts are excluded through `.git/info/exclude`.
- **Independent assessment:** a separate subagent did the assessment, its partial findings were addressed, and the follow-up recorded them.

### 2.2 Remaining issues

#### R1. The hard tier reveals which file holds the fault

Comments are removed only in the faulty file. Each one is replaced with `/* Context withheld for the hard presentation. */`:

| Hard tasks | File containing markers | Markers added |
| --- | --- | --- |
| G01–G04 (shared scaffold) | `JsonWriter.java` | 58 |
| G05 | `JsonReader.java` | 117 |
| G06 | `JsonTreeWriter.java` | 10 |
| G07 | `PilotReaderPolicy.java` | 3 |
| J01, J04 (shared scaffold) | `CharTypes.java` | 69 |
| J02 | `Base64Variant.java` | 102 |

- **The faulty file is easy to find.** Running `grep -r "Context withheld"` points straight at it. That undoes the hard tier's wider edit scope (`gson/src/main/java/` plus `agent-tests/`).
- **It stands out in other ways too.** It is the only file with no Javadoc, and the marker wording tells the model it is in an evaluation.
- **Localization varies by task.** For G06 the small number of markers also narrows down the region. G07 is localized anyway, because the task is about that project-written class.

This weakens the main point of the hard tier: making the agent find and reproduce the fault from symptoms alone.

#### R2. The historical bugs have placeholder briefs

`historical-hard-pool.json` gives D4J-Gson-1 (Gson issue #40) and D4J-JacksonCore-1 (Jackson Core issue #98) the same generic brief:

> "Reproduce the reported serialization/parser symptom and restore documented behavior; independent triggering tests are withheld."

That doesn't describe either bug, so a solver would be hunting for an unspecified fault. Each needs a symptom-only description of its own, taken from the original issue.

#### R3. The historical pool is small and well known

The Defects4J trial stopped at the first accepted bug per project, so the pool has two tasks and we don't know what fraction of bugs work on JDK 21. Bug #1 of each project is also among the most widely studied cases in automated-repair research, so models have likely seen it. The decision (section 3) is to wait for baseline difficulty data before growing the pool.

#### R4. Solver-facing commands point at the unsanitized cache

Every `visible_checks` entry in the task manifest and hard manifest includes:

```
-Dmaven.repo.local=/home/paul/scratch/evoh/.opencode/tooling/domain-selection/m2
```

That is the full shared cache inside the research repository. The isolation audit explicitly says it is not answer-free. The audit itself used a sanitized cache and a cleaned Maven installation outside the repository. If baseline design copies the manifest commands as written, a solver would use the wrong cache and touch the research repository.

#### R5. The J03 slot is still empty

J03, the large-exponent issue #1828, is still unaccepted and is excluded from scoring. The transfer split therefore has three scored tasks (J01, J02, J04). The decision (section 3) moves filling the slot to baseline design.

#### R6. The revision's plan is an untracked file

`README.md` and `revision2.md` link to `../../cleanup-initial-domain-selection.md` as the revision's plan, but the file is untracked in the repository root. If it isn't committed, the links break.

#### Already handed to baseline design (not reopened)

- The shared `Revision2ProbeTest` class holds the G02, G05, G06 and G07 checks together. Exposing it during development would reveal future retention and policy checks. The handoff already requires extracting visible tests per task and withholding future checks.
- Easy-tier visible probes and the hidden hard-tier calibration checks use the same evaluator-written tests. Full independent final suites are already listed as baseline work.
- The hard-tier faults are still single-token mutations, so any extra difficulty comes from how they are presented. Difficulty is honestly recorded as unmeasured. Baseline measurement will show whether the hard tier is hard enough and whether the historical pool needs to grow.
- Gson's ProGuard test-obfuscation step is omitted from the offline research build profile. Broader suites that depend on ProGuard need a private build-tool stage, and the handoff records this.

## 3. User decisions (2026-11-30)

| Topic | Decision |
| --- | --- |
| Fix before commit | **Apply the same comment removal to every hard-tier task** (R1), **write real briefs for the historical bugs** (R2), and **replace the hard-coded cache path with a variable** (R4). |
| Deferred to `experimental-baseline-design` | **Filling the J03 slot** (R5), plus the items already handed off in section 2.2. |
| Growing the historical pool | **Wait for difficulty data** from baseline measurement before expanding (R3). |
| Location of the cleanup document | **Move it into the work item** (R6). |

## 4. Plan: remaining fixes before commit

### Step 1. Apply the same comment removal to every hard-tier task

- **One recipe per repository.** Replace the per-file comment-removal patches with one recipe for Gson and one for Jackson Core. Each recipe covers **all main source files in the module**: `gson/src/main/java/**` for Gson and `src/main/java/**` for Jackson. Every hard task in a repository applies the identical recipe, so the removal says nothing about where the fault is.
- **Neutral replacement comments.** Where a code checker requires a comment (empty catch blocks, `default:` branches, other Error Prone or `-Werror` requirements), use one neutral, uniform comment. Drop the "hard presentation" wording.
- **License headers.** Keep them unchanged: they are the same in every file and contain no answers.
- **Storage.** Store the generator script and a hash of the output tree instead of multi-megabyte patches.
- **Fault patches.** Regenerate each hard-tier fault patch against the cleaned source, because line positions will move. G07's project-written policy class keeps the same comment treatment as all other main files.
- **Re-calibration.** Re-run the hard-tier checks offline in the restricted, outside-repository view:
  - the code still compiles;
  - the hidden checks fail before repair;
  - the repair passes.

  Then update `hard-manifest.json`, the hard-tier detection records, `fault-detection.json` and `evidence-manifest.json`.
- **Validator rule.** Within each repository, every hard task must clean the same set of files, and the faulty file must not be distinguishable by marker count or missing Javadoc.
- **Expected risk.** Module-wide removal creates more chances for Gson's strict compiler checks to fail. The fallback is to adjust the neutral replacement comments, never to weaken the checks.

### Step 2. Write real briefs for the historical bugs

- Archive Gson issue #40 and Jackson Core issue #98 under `references/papers/initial-domain-selection/`. Record their hashes in the archive manifest and add source-register entries.
- Write a separate symptom-only brief for each bug:
  - D4J-Gson-1 and D4J-JacksonCore-1 each get their own description;
  - no fix hints, no test names, no fixed-version identifiers or commit IDs.
- Add a validator rule that rejects placeholder or duplicate briefs in the historical pool.

### Step 3. Replace the hard-coded cache path with variables

- In the solver-facing `visible_checks` of the task manifest, hard manifest and historical pool, replace `-Dmaven.repo.local=/home/paul/scratch/evoh/...` with `$MAVEN_REPO`. Add `$MAVEN_HOME` for the cleaned Maven installation used by the isolation audit.
- In the isolation audit, record that during solver runs these variables must point to the sanitized cache and the cleaned Maven installation.
- Leave the logs and records of commands already run unchanged.
- Add a validator rule rejecting absolute paths into this research repository in any solver-facing command.

### Step 4. Move the cleanup documents

- Move `cleanup-initial-domain-selection.md` and this document (`cleanup-initial-domain-selection_B.md`) into `work/initial-domain-selection/`, keeping their names.
- Update the links in `README.md` and `revision2.md`, and any other in-repository links.
- Update `evidence-manifest.json` if it records either file.

### Step 5. Record what moves to baseline design

- In the baseline requirements in `selection.md`, and in the README's remaining boundaries, add two items:
  - fill the J03 transfer slot with a calibrated Jackson task, for example from the PIT pool or a new overlay;
  - decide whether to grow the historical pool after baseline measures how hard the tiers actually are. Prefer less-studied or recent bugs if expanding.
- Leave the goal and status of `experimental-baseline-design` unchanged.

### Step 6. Validate and close out

- Re-run revision-2 validation, including the new rules from steps 1–3, plus `git diff --check` and `git status --short`.
- Ask a **separate subagent** to review only these changes, and add its verdict to `independent-review-r2.md`, or to a short follow-up section.
- Update the README's Revision 2 results and assessment to cover the fixes.
- **No commit is made.** The work stops for team review.

## 5. Acceptance criteria

- **No location signal.** Within each repository, every hard task cleans the same set of files. No file is distinguishable by marker count or missing Javadoc, and the evaluation-revealing wording is gone.
- **Re-calibrated.** All ten hard versions pass their offline checks again after the change: compile guard passes, hidden checks fail before repair, repair passes.
- **Real briefs.** Both historical bugs have their own symptom-only briefs, based on archived, hashed issue snapshots, with no fix hints.
- **No repository paths.** Solver-facing commands use `$MAVEN_REPO` and `$MAVEN_HOME`, and the validator rejects absolute paths into the research repository.
- **Documents moved.** Both cleanup documents are inside `work/initial-domain-selection/`, and all in-repository links resolve.
- **Handoff recorded.** The J03 slot and the decision on growing the historical pool are listed as baseline-design inputs.
- **Reviewed.** Validation passes, a separate subagent has reviewed the changes, and nothing is committed.
