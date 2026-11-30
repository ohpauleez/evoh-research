# Independent review B

**Verdict: partial.** Reviewed fresh disk evidence on 2026-11-30 against steps 1–6 and the acceptance criteria in `cleanup-initial-domain-selection_B.md`. The current presentation, calibration, briefs, command templates, relocation and handoff satisfy their substantive requirements; the new portable-command validator has one enforcement gap.

The complete independently reconstructed cleaned source trees match the current recipe manifests: Gson has 88 files, tree `8c4cbdb83591e89d8bba7fffd0943f62b9feb6566d6beedb328d09d7a0cb4ccc`; Jackson has 140 Java/source-template files, tree `69cf8afd54d7fbc15641bf3b418f6c0dbe0fcad3ead4d4049bfa22256e16f6ac`. Every accepted hard variant uses its repository's identical recipe. Exact license text, literals and non-comment code are preserved. Fault patches change code only. Naturally varying source-file comment/Javadoc counts persist uniformly across tasks; they are not task-correlated localization cues. Evaluation-revealing replacement wording is absent from the current generated comments.

All 30 current compile/fault/repair logs and their command records support passing compile guards, actual private test failures and repaired passes in network-disabled, outside-root workspaces. The three newer Jackson records in `review-b-templates-detection.json` match the current template-inclusive recipe and supersede the older Jackson records. Gson's unchanged tree correctly retains its seven successful `review-b-v2-detection.json` records. The finalizer, current manifests and consolidated detection table select these results. The two distinct historical briefs faithfully describe the hashed D13/D14 issue bodies without fix, test or fixed-version hints. Current solver commands expand required Maven variables correctly. Both cleanup documents are relocated, the nine inspected cleanup-document links resolve, and README/selection explicitly defer J03 and pool growth pending difficulty measurements. The baseline work item's goal/status has no diff.

Five lexical/integrity tests and two portable-shell tests pass. Read-only artifact validation passes with 509 evidence hashes; `git diff --check` passes. Validation-result writes were suppressed. No repository builds or experiment reruns were performed.

## Actionable finding

### B1 — Portable-command validation skips candidate/excluded entries

**Location:** `validate-artifacts.py:106–109,144–146`.

The early `continue` for entries without overlays or with `excluded-hard-variant` skips their `visible_checks` validation. Consequently, J03 and G08-hard can carry absolute research-cache commands without either required Maven variable while revision-2 validation still reports PASS. This is an enforcement defect, not a defect in the current command strings.

**Reproduced read-only:** substituted J03's `visible_checks` in memory with `mvn -o -Dmaven.repo.local=/home/paul/scratch/evoh/.opencode/tooling/domain-selection/m2 test`, refreshed the corresponding evidence hash in memory, and ran the full validator with result writes suppressed. It returned PASS. Refreshing the virtual hash isolates the command rule from stale-hash detection; no artifacts were changed.

**Required action:** validate solver-facing command fields before the calibration-specific early exit, including candidate/excluded entries. Apply the same command validation to the standalone hard manifest, or assert it equals `task-manifest.json`'s hard variants before validating them. Add a read-only negative check proving that an absolute research-cache command on J03 or G08-hard is rejected. Then rerun artifact validation and this focused check; the passing repository calibration evidence can be retained.

## Follow-up assessment — B1 corrected (2026-11-30)

**Verdict: accomplished. Recommended status: done.** The original partial finding above is preserved as review history. No substantive review-B blocker remains.

Independently inspected `validate-artifacts.py:103–114`: standalone hard-manifest equality is asserted before calibration, and portable visible-command assertions now run before candidate/excluded early exits. All 12 canonical task entries and all 11 canonical hard variants have nonempty visible commands covered by these assertions, including J03 and G08-hard. The 11 standalone hard entries equal the canonical variants. Both historical entries retain their separate portable-command validation. Current commands in all these entries satisfy the required Maven-variable and research-path checks.

Ran `test-command-validation.py` read-only: both tests passed, covering three negative cases. Unsafe absolute research-cache commands injected on J03 and G08-hard, with the standalone counterpart synchronized in memory, each reach and fail the intended `Unsafe solver command on <id>` assertion. Standalone divergence fails the intended equality assertion. The tests prohibit result writes and require the specific assertion messages, so stale evidence hashes or incidental write failures cannot account for their success.

Full artifact validation independently passes with **270 JSON files and 510 evidence hashes**, with both validation-result writes suppressed. The prior source/calibration, historical-brief, relocation and handoff findings stand; repository calibration was not rerun. J03 replacement and historical-pool growth remain explicit baseline-design inputs. This follow-up appends assessment only; it makes no project-status change.
