## How this supply was produced

All runs were offline (JDK 21, pinned Maven 3.9.11, private local repository per run, answer-free
repository as a read-only tail), at most 4 concurrent Maven processes, and made no model calls.

| Step | Command (from `prototypes/evoh-a/`) | Wall |
|---|---|---|
| RAF, full run | `python -m core.raf_tasks --parallel 4 --rebuild --retry-rejected --work-root ${TMP_ROOT}/evoh-supply` | 1008 s |
| RAF, retry with the start-compile fixes | `python -m core.raf_tasks --parallel 4 --retry-rejected ...` (60 rejected candidates), then `--only 13be1d104d 70bda4b9c9` | 238 s + about 3 min |
| Log/profiling | `python -m core.logprof_tasks --parallel 4 ...` and three `--only`/`--retry-rejected` reruns for replaced templates | 655 s + 165 s + 273 s + about 4 min |
| Fault injection, dry run | `python -m core.fault_inject --limit 40` (writes prompts only) | 1 s |
| Report | `python -m core.supply_report --notes work/evoh-p-track/supply/report_notes.md` (runs the semantic screen) | seconds |

Earlier RAF runs kept for provenance: `raf_run1_no_isolation.log` (23 validated without the
test-isolation step and without the start-compile gate) and `raf_run2_isolation_no_compile_gate.log`.
The second run showed why the gate is needed: 8 of 23 "validated" start states did not test-compile
without the hidden tests (unused imports and missing imports left by 3-way reverts). Validation
compiles start + hidden patch, so the defect was invisible to it.

## Reverse-applied fixes: method and caveats

- **Candidates.** `mine_git_candidates(since=2023-01-01)` gives 93 commits (the miner's filters: not
  a formatting or dependency chore, production and test Java files changed, 3–400 production diff
  lines). 10 are the fix commits of the pilot's live tasks (excluded by SHA; also checked by
  `git patch-id`). Note that the miner does not require "fix" in the subject: features and
  refactors with tests are candidates too, and validation decides.
- **Revert modes** (`validation_summary.revert_mode`, counts in the table above):
  - `apply_r`: `git apply -R --check` of both the production and the test hunks passed (strict);
  - `merge_revert`: per-file 3-way revert (`git revert` semantics) without conflicts; files the fix
    created are deleted even if later edited;
  - `merge_revert_theirs`: as `merge_revert`, with at most 3 conflicting regions per file resolved
    toward the parent. This also rolls back later edits inside those regions, so the reference fix can
    be larger than the original commit (the regions are listed in `revert_notes`). 13 of 21 validated
    tasks use this mode. Use `--revert-policy strict` or `merge` to exclude it.
- **Isolation of changed visible tests.** Pre-existing `@Test` methods that the fix changed still
  assert the old behavior after the revert; a correct fix would then fail T0. They are removed from
  the start state and become hidden (`isolated_test_method:` notes). This reduced the screen's
  `t0_conflict` flags from 10 to 0. If the start then fails to compile, the task is rebuilt
  without isolation (`isolation_dropped:` note).
- **Start-compile gate.** The visible start state must `test-compile` on its own under the project's
  Error Prone `failOnWarning` settings. Unused imports are removed mechanically
  (`removed_unused_import:` notes; such files can differ from HEAD by those lines only); other
  failures reject as `start_main_compile_error`, `start_does_not_compile` (test sources) or
  `start_infrastructure_failure` (the `extras`/`proto` modules need `maven-resources-plugin:3.3.1`,
  which is not in the answer-free repository).
- **Visible start failures.** 5 validated tasks have visible tests (outside the hidden classes) that
  fail on the start state and pass at HEAD: `7c55d8babe` (15), `85ebaf7c35` (13), `b3f4ca2008` (7),
  `866bc38923` (3), `af21798436` (1). They reveal the reverted behavior to the executor. The screen does
  not flag this; treat these tasks as easier, or exclude them.
- **Screen gap.** `4e65e6ab36` (`test_compile`) is screen-eligible, but its hidden tests override a
  new interface method (`FieldNamingStrategy.alternateNames`) that the symptom brief never names
  (the compiler error has no `symbol:` line). Review the 3 `test_compile` tasks by hand.
- **Provenance fields.** `commit_sha`/`parent_sha` are the fix commit and its parent (the workspace is
  derived from `validation_summary.head_sha`); `timestamp` is the fix commit time, for block
  assignment. Bundles also keep `hidden/reference_fix.patch` (start -> HEAD production diff).

## Log- and profiling-heavy tasks: method and caveats

- 9 validated tasks: 3 `slowdown` (benchmark table `perf/timing.txt` + JFR recording), 3
  `profile_guided` (`profile.jfr` of a service-like workload only), 2 `buried_log/cascading_surefire`
  (full Maven log and 240 Surefire report files of a red CI run; 22 and 8 visible failures) and 1
  `buried_log/application_log` (4,563-line job log).
- Timing tests use JUnit 4 `@Test(timeout = 10_000)`. Every timed test timed out on the start state
  in all 3 runs, and the slowest timed test on the solution took 0.10–0.25 s: margins 41×–112×
  (gate: at least 10×).
- JFR files are scrubbed to a whitelist of profiling events (no environment variables, system
  properties, JVM arguments or process lists). Recording flags: `-XX:+UseParallelGC
  -XX:+DebugNonSafepoints`, which keep CPU samples attributable in allocation-heavy loops.
  Maven logs and Surefire XML are path-sanitized, and `<properties>` blocks are removed. A scan of the
  artifacts for the user name, `${TMP_ROOT} and repository paths found nothing.
- Rejected templates are kept with a `disabled` reason in `template.json`. Gson's visible suite
  already covers short reader reads for `\u` escapes (`log-unicode-escape-chunks`), offset minutes
  (`log-iso8601-offset-minutes`) and case-insensitive string booleans (`log-boolean-string-case`).
  `cascade-generic-superclass` had only 1–2 visible failures. So only one application-log task
  survived.
- Each template is deterministic: injection, driver and hidden test are fixed files, and the drivers
  use seeded data and a synthetic log clock, so the application log has the same hash on every run.
  Timing tables and JFR contents vary between runs.

## Fault injection: method

- Tested first with scripted replies (zero spend): a real-Gson end-to-end run with a hand-written bug in
  `JsonArray.deepCopy` validates and evaluates correctly (`test_real_gson_scripted_fault_injection_end_to_end`).
  The live runs are below ("Fault injection, live").
- An earlier offline dry run wrote 40 prompts (`--limit 40`, no model calls). They were removed at
  archiving: superseded by the live run, and prompts are rebuilt deterministically from the targets.
- Removal level: method level when every failing test of a class is a uniquely named method of the
  top-level class and an `@Test` method remains; otherwise the class file is removed.

## B plan's ~60 validated tasks: met

- Reverse-applied fixes: 21 validated, 15 screen-eligible. The candidate pool is exhausted: all 83
  eligible commits since 2023 were processed. More would need an earlier `--since`, rename-aware
  reverts (`$Gson$Types` -> `GsonTypes`) or a second repository.
- The log/profiling tasks (9) form their own stratum for RQ-A2 and do not count toward the B target.
- Fault injection supplied 59 validated tasks (55 eligible), so reverse-applied fixes plus fault
  injection give 70 eligible tasks.

## Open issues

- Bundle workspaces had nested `.git` directories (single `base` commit). They were stripped at
  archiving (`archive_cleanup.py --strip-task-git`); the harness recreates the base commit on copy.
  The bundles are committed as zstd archives (`tasks-dev.tar.zst`, `heldout.tar.zst`; see `../DATA.md`);
  `tasks/` is the git-ignored working copy.
- HEAD's own T0 baseline has one failure (`EnumWithObfuscatedTest#testEnumClassWithObfuscated`:
  ProGuard is stripped by the portable profile). It is subtracted from every visible-failure count
  and also appears in the cascading CI logs.
- `rejected.jsonl` is append-only and holds superseded rows from earlier runs. The candidate logs
  (`supply/*_candidates.jsonl`, latest row per task) and `registry.jsonl` are authoritative.
  Superseded registry rows of re-processed tasks were pruned (`prune_registry`).

## Fault injection, live (2026-12-06)

Generator: Kimi K3 `#max` through exact-input role sessions (`fault_injector*`, 4 concurrent calls,
each on its own session). Executor family check: moonshot vs openai.

| Run | Targets | Generated | Validated | Spend | Notes |
|---|---:|---:|---:|---:|---|
| Pilot attempt 1 | 10 | 0 | 0 | ≤ $0.1 (not recorded) | First call hit the client's 120 s timeout; the exception ended the run (`fault_pilot_attempt1_timeout.log`) |
| Pilot attempt 2 | 10 | 1 | 0 → 1 | $0.73 | 9 calls returned empty text but were billed: exact-input calls still offered the session's tools and Kimi answered with tool calls. Fixed (`evohNoTools`) |
| Pilot 3 | 9 | 9 | 1 → 2 | $0.91 | 3 diffs failed on shifted indentation: whitespace-tolerant apply added, re-evaluated at zero spend |
| Scale-up | 138 | 137 | 56 | $11.63 | `--per-file 4` (148-method pool), 8,481 s |
| **Total** | **147** | | **59** | **≈ $13.4** | Keep rate 40% |

Pipeline fixes made on the way (all re-evaluated at zero spend from the stored replies,
`fault_replies.jsonl`): call timeout 1,500 s; failed calls recorded instead of ending the run;
paid replies persisted before evaluation; targets already evaluated are skipped on re-runs;
private test helpers orphaned by test removal (Error Prone `UnusedMethod`) are removed from the
start state (the hidden patch restores them); whitespace-tolerant diff apply, limited to the
target method and refused when ambiguous; gateway state (with the seeded credential) kept under
`${TMP_ROOT} and deleted after the run.

Scale-up rejections: start state does not compile 31, no existing test fails 23, too many
failures (> 20) 16, does not compile 5, removal not possible 3, other 3. A HEAD coverage filter was
tried and dropped: Gson's suite executes 87 of the 88 original candidate methods, including the
ones whose bugs no test caught, so coverage does not predict detection.

Screen: 55 of 59 fault-injected tasks eligible (4 `message_pin`).
