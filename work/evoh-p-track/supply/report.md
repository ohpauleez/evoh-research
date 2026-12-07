# Task supply report (Phase 0, full-p-plan §4.2)

Generated 2026-12-06T21:54:01Z from `/home/paul/scratch/evoh/work/evoh-p-track/tasks`. Provider spend: fault-injection generation only (last run $11.63; every run is in the notes). Machine-readable copy: `report.json`.

## Summary

| Source | Validated (3×) | Screen-eligible | Wall of the summarized run (s) |
|---|---|---|---|
| Reverse-applied fixes (`raf`) | 21 | 15 | 1007.6 |
| Log/profiling (`logprof`, RQ-A2) | 9 | 9 | 273.0 |
| Fault injection | 59 | 55 | 8480.7 |

B-plan target: about 60 validated tasks (RAF + fault injection). Now: 80 validated, 70 screen-eligible.

## Reverse-applied fixes

| Stage | Count |
|---|---|
| Mined candidates since 2023-01-01 | 93 |
| Excluded (fix commit already used live) | 10 |
| Processed | 83 |
| Reverse-apply OK | 52 (apply_r: 10, merge_revert: 4, merge_revert_theirs: 38) |
| Validated 3× | 21 (apply_r: 6, merge_revert: 2, merge_revert_theirs: 13) |
| Yield (validated / processed) | 0.253 |
| Parent failure kinds | test_compile: 3, tests: 18 |
| Tasks with visible start failures | 5 |

Rejected by reason:

| Stage:reason | Count |
|---|---|
| reverse_apply:no_change_at_head | 1 |
| reverse_apply:prod_reverse_apply_failed | 24 |
| reverse_apply:test_reverse_apply_failed | 6 |
| start_compile:start_does_not_compile | 9 |
| start_compile:start_infrastructure_failure | 8 |
| start_compile:start_main_compile_error | 9 |
| validation:parent_did_not_fail:did_not_fail | 5 |

## Log- and profiling-heavy tasks

Templates processed: 13; validated: 9.

| Kind/variant | Validated |
|---|---|
| buried_log/application_log | 1 |
| buried_log/cascading_surefire | 2 |
| profile_guided/profile_guided | 3 |
| slowdown/slowdown | 3 |

Rejected by reason:

| Stage:reason | Count |
|---|---|
| visible:too_few_visible_failures | 1 |
| visible:visible_tests_fail_on_start | 3 |

## Fault injection

Candidates evaluated: 147; validated: 59; dry-run prompts written: 0.

| Stage:reason | Count |
|---|---|
| apply:diff_does_not_apply | 1 |
| parse:invalid_reply | 1 |
| removal:removal_not_possible | 3 |
| removal:start_does_not_compile | 31 |
| suite:does_not_compile | 5 |
| suite:no_test_fails | 28 |
| suite:too_many_failures | 18 |
| visible:visible_tests_fail_on_start | 1 |

## Semantic screen

| Source | Screened | Eligible | Flags |
|---|---|---|---|
| raf | 21 | 15 | message_pin: 6 |
| logprof | 9 | 9 | - |
| fault_injection | 59 | 55 | message_pin: 4 |

## Validated tasks

| Task | Stratum | Kind/mode | Fix subject / template | Start failure | F2P | Visible start failures | Timing margin | Screen |
|---|---|---|---|---|---|---|---|---|
| gson-fault-003d22c90f | fault_injection | None | toJsonTree | tests | 3 | 0 | - | yes |
| gson-fault-056ea4f429 | fault_injection | None | assertInstantiable | tests | 2 | 0 | - | yes |
| gson-fault-0b8b7d2327 | fault_injection | None | TypeAdapterRuntimeTypeWrapper | tests | 6 | 0 | - | no: message_pin |
| gson-fault-0d1976776e | fault_injection | None | wrap | tests | 8 | 0 | - | yes |
| gson-fault-0db7779ff9 | fault_injection | None | getAsSingleElement | tests | 13 | 0 | - | yes |
| gson-fault-10475e739b | fault_injection | None | DefaultDateTypeAdapter | tests | 2 | 0 | - | yes |
| gson-fault-14e944098f | fault_injection | None | getAsJsonObject | tests | 1 | 0 | - | no: message_pin |
| gson-fault-179b764a99 | fault_injection | None | endObject | tests | 7 | 0 | - | yes |
| gson-fault-1d5792b285 | fault_injection | None | addDeserializationExclusionStrategy | tests | 6 | 0 | - | yes |
| gson-fault-1dc9849c9b | fault_injection | None | setDateFormat | tests | 1 | 0 | - | yes |
| gson-fault-27c39d9537 | fault_injection | None | getAsBoolean | tests | 1 | 0 | - | yes |
| gson-fault-2f4ed4d98c | fault_injection | None | read | tests | 2 | 0 | - | yes |
| gson-fault-3da1e4137c | fault_injection | None | write | tests | 1 | 0 | - | yes |
| gson-fault-428fbcf46a | fault_injection | None | next | tests | 1 | 0 | - | yes |
| gson-fault-49942cef16 | fault_injection | None | add | tests | 3 | 0 | - | yes |
| gson-fault-4a3a8e2586 | fault_injection | None | value | tests | 2 | 0 | - | yes |
| gson-fault-4ac0211028 | fault_injection | None | upperCaseFirstLetter | tests | 2 | 0 | - | yes |
| gson-fault-4c2073da75 | fault_injection | None | read | tests | 4 | 0 | - | yes |
| gson-fault-5c05ad7c7e | fault_injection | None | getFactory | tests | 5 | 0 | - | yes |
| gson-fault-5ecc634e41 | fault_injection | None | typeEquals | tests | 3 | 0 | - | yes |
| gson-fault-6294a2d4a6 | fault_injection | None | flush | tests | 1 | 0 | - | yes |
| gson-fault-672a05c613 | fault_injection | None | nextLong | tests | 1 | 0 | - | yes |
| gson-fault-6e19b3708e | fault_injection | None | value | tests | 1 | 0 | - | yes |
| gson-fault-74834bd0c3 | fault_injection | None | padInt | tests | 3 | 0 | - | yes |
| gson-fault-7b69895e5a | fault_injection | None | deepCopy | tests | 1 | 0 | - | yes |
| gson-fault-7ea8759c0b | fault_injection | None | beginObject | tests | 13 | 0 | - | yes |
| gson-fault-826136324c | fault_injection | None | parseReader | tests | 10 | 0 | - | yes |
| gson-fault-835016b932 | fault_injection | None | hasNext | tests | 2 | 0 | - | yes |
| gson-fault-85edacd151 | fault_injection | None | getAsString | tests | 1 | 0 | - | yes |
| gson-fault-95daa5d624 | fault_injection | None | DEFAULT | tests | 1 | 0 | - | yes |
| gson-fault-9b2b646520 | fault_injection | None | create | tests | 16 | 0 | - | yes |
| gson-fault-a49a80d3ef | fault_injection | None | getTimePartOfDateTimePattern | tests | 4 | 0 | - | yes |
| gson-fault-a4e424a6a1 | fault_injection | None | getFactory | tests | 1 | 0 | - | yes |
| gson-fault-acd82280c4 | fault_injection | None | parseBigDecimal | tests | 4 | 0 | - | no: message_pin |
| gson-fault-ae3b8d5451 | fault_injection | None | endArray | tests | 5 | 0 | - | yes |
| gson-fault-ae5bfb19ff | fault_injection | None | ArrayTypeAdapter | tests | 2 | 0 | - | yes |
| gson-fault-aee8cda558 | fault_injection | None | JsonPrimitive | tests | 1 | 0 | - | yes |
| gson-fault-af47589891 | fault_injection | None | writeElement | tests | 5 | 0 | - | yes |
| gson-fault-afc6ace266 | fault_injection | None | MapTypeAdapterFactory | tests | 4 | 0 | - | yes |
| gson-fault-b16a9bedb5 | fault_injection | None | value | tests | 2 | 0 | - | yes |
| gson-fault-b85756dcf0 | fault_injection | None | toJson | tests | 1 | 0 | - | yes |
| gson-fault-bb5cdf9a5e | fault_injection | None | listToPrimitiveArray | tests | 2 | 0 | - | yes |
| gson-fault-bb92ab28d4 | fault_injection | None | write | tests | 1 | 0 | - | yes |
| gson-fault-bd042b43cb | fault_injection | None | read | tests | 9 | 0 | - | yes |
| gson-fault-bef8076fe8 | fault_injection | None | parseMajorJavaVersion | tests | 1 | 0 | - | yes |
| gson-fault-c31c0ff567 | fault_injection | None | verifyNoTypeVariable | tests | 1 | 0 | - | no: message_pin |
| gson-fault-c943a9d21f | fault_injection | None | readTerminal | tests | 7 | 0 | - | yes |
| gson-fault-d839aa10c5 | fault_injection | None | write | tests | 1 | 0 | - | yes |
| gson-fault-dbe62e2816 | fault_injection | None | checkNotPrimitive | tests | 1 | 0 | - | yes |
| gson-fault-dc5dfcd391 | fault_injection | None | read | tests | 1 | 0 | - | yes |
| gson-fault-ddd4a2ff76 | fault_injection | None | extractBeginningInt | tests | 1 | 0 | - | yes |
| gson-fault-e6ad1cb41b | fault_injection | None | checkNumberStringLength | tests | 5 | 0 | - | yes |
| gson-fault-ead0b4619e | fault_injection | None | parseReader | tests | 2 | 0 | - | yes |
| gson-fault-eb67e85c79 | fault_injection | None | separateCamelCase | tests | 5 | 0 | - | yes |
| gson-fault-f5604b62b9 | fault_injection | None | readTerminal | tests | 4 | 0 | - | yes |
| gson-fault-f617c58f90 | fault_injection | None | parse | tests | 4 | 0 | - | yes |
| gson-fault-f65e7a49f5 | fault_injection | None | toJson | tests | 2 | 0 | - | yes |
| gson-fault-fba26baf33 | fault_injection | None | deepCopy | tests | 1 | 0 | - | yes |
| gson-fault-fc6c9f1d1e | fault_injection | None | endObject | tests | 2 | 0 | - | yes |
| gson-logprof-cascade-jsonobject-order | logprof | buried_log | JsonObject iteration order broken by node linking | tests | 4 | 22 | - | yes |
| gson-logprof-cascade-object-number-policy | logprof | buried_log | Default object-to-number strategy no longer DOUBLE | tests | 3 | 8 | - | yes |
| gson-logprof-log-iso8601-fraction | logprof | buried_log | ISO 8601 two-digit second fractions parsed as tenths | tests | 2 | 0 | - | yes |
| gson-logprof-profile-jsonarray-add | logprof | profile_guided | JsonArray.add trims the backing list on every add | tests | 2 | 0 | 103.1 | yes |
| gson-logprof-profile-jsonobject-insert | logprof | profile_guided | JsonObject member insertion without tree rebalancing | tests | 2 | 0 | 40.7 | yes |
| gson-logprof-profile-writer-escapes | logprof | profile_guided | JsonWriter escape fast path copies the remaining string | tests | 2 | 0 | 57.5 | yes |
| gson-logprof-slow-array-read | logprof | slowdown | Quadratic array deserialization in ArrayTypeAdapter | tests | 2 | 0 | 68.5 | yes |
| gson-logprof-slow-map-duplicate-check | logprof | slowdown | Quadratic duplicate-key check in MapTypeAdapterFactory | tests | 2 | 0 | 56.5 | yes |
| gson-logprof-slow-string-escapes | logprof | slowdown | Quadratic string building in JsonReader for escaped strings | tests | 2 | 0 | 112.4 | yes |
| gson-raf-1039427ff0 | raf | merge_revert_theirs | Add nesting limit for `JsonReader` (#2588) | test_compile | 0 | 0 | - | no: message_pin |
| gson-raf-138377c6b6 | raf | apply_r | Include location in NumberFormatException thrown by JsonTreeReader (#3 | tests | 3 | 0 | - | yes |
| gson-raf-1471917391 | raf | merge_revert | Small modifications to make building a subset possible. (#2946) | test_compile | 0 | 0 | - | yes |
| gson-raf-169bb7a34b | raf | apply_r | Only deserialize `InetAddress` from numeric IP addresses. (#3075) | tests | 1 | 0 | - | no: message_pin |
| gson-raf-342d60015f | raf | merge_revert_theirs | Support strict mode for `JsonParser` (#2648) | tests | 1 | 0 | - | yes |
| gson-raf-392cc65ff3 | raf | merge_revert_theirs | Changes to ensure if no object is opened user won't be able to write p | tests | 2 | 0 | - | yes |
| gson-raf-4b46b6ce6c | raf | merge_revert_theirs | Make `LazilyParsedNumber` implement `Comparable`. (#3076) | tests | 1 | 0 | - | yes |
| gson-raf-4e65e6ab36 | raf | merge_revert_theirs | Give FieldNamingStrategy the ability to return multiple String names ( | test_compile | 0 | 0 | - | yes |
| gson-raf-58d1a9f0eb | raf | merge_revert | Fix DateFormat time zone is not restored and add Test. (#2549) | tests | 1 | 0 | - | yes |
| gson-raf-5e277e4278 | raf | merge_revert_theirs | Fix JsonPrimitive.hashCode to honor the equals/hashCode contract (#992 | tests | 2 | 0 | - | yes |
| gson-raf-698ba9ebfd | raf | apply_r | use the runtime type for a wildcard element type (#3112) | tests | 3 | 0 | - | yes |
| gson-raf-6bf8bf6cbf | raf | apply_r | fix: Include location info in NumberFormatException from JsonReader (# | tests | 3 | 0 | - | yes |
| gson-raf-72537db9a6 | raf | apply_r | Make AppendableWriter do flush and close if delegation object supports | tests | 1 | 0 | - | yes |
| gson-raf-7c55d8babe | raf | apply_r | Add NullSafeTypeAdapter to prevent TypeAdapter.nullSafe() (#2731) | tests | 2 | 15 | - | yes |
| gson-raf-85ebaf7c35 | raf | merge_revert_theirs | Fix #2334 (#2337) | tests | 7 | 13 | - | yes |
| gson-raf-866bc38923 | raf | merge_revert_theirs | Use LinkedHashMap as the default Map. (#3057) | tests | 2 | 3 | - | yes |
| gson-raf-a2b1c3c882 | raf | merge_revert_theirs | Allow registering adapters for `JsonElement` again (#2789) | tests | 2 | 0 | - | no: message_pin |
| gson-raf-a38b757bc4 | raf | merge_revert_theirs | Support non-generic type for `TypeToken.getParameterized` for legacy r | tests | 2 | 0 | - | no: message_pin |
| gson-raf-af21798436 | raf | merge_revert_theirs | Fix the `equals` method of `JsonPrimitive` to work with `BigInteger` ( | tests | 1 | 1 | - | yes |
| gson-raf-b3f4ca2008 | raf | merge_revert_theirs | Update JSON path after promoteNameToValue (#3098) | tests | 19 | 7 | - | no: message_pin |
| gson-raf-e4f54f78c9 | raf | merge_revert_theirs | Throw JsonSyntaxException instead of NPE for a null AtomicLongArray el | tests | 1 | 0 | - | no: message_pin |

## How this supply was produced

All runs were offline (JDK 21, pinned Maven 3.9.11, private local repository per run, answer-free
repository as a read-only tail), at most 4 concurrent Maven processes, and made no model calls.

| Step | Command (from `prototypes/evoh-a/`) | Wall |
|---|---|---|
| RAF, full run | `python -m core.raf_tasks --parallel 4 --rebuild --retry-rejected --work-root /tmp/opencode/evoh-supply` | 1008 s |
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
  artifacts for the user name, `/tmp/` and repository paths found nothing.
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
`/tmp/opencode` and deleted after the run.

Scale-up rejections: start state does not compile 31, no existing test fails 23, too many
failures (> 20) 16, does not compile 5, removal not possible 3, other 3. A HEAD coverage filter was
tried and dropped: Gson's suite executes 87 of the 88 original candidate methods, including the
ones whose bugs no test caught, so coverage does not predict detection.

Screen: 55 of 59 fault-injected tasks eligible (4 `message_pin`).
