# EvoH-B Steps 1–6: implementation-review remediation

**Date:** 2026-12-11. **Scope:** the six implementation-review findings plus the two narrow
main-arm selection changes recommended by the [selection audit](selection-audit-20261211.md).
No paid model calls. This record does not complete Steps 7–9 of [next steps](next-steps-20261211.md).

## Changes and evidence

| Finding | Resolution | Regression evidence |
|---|---|---|
| Continued streams reuse source block replay markers | The imported `v0000` persists a destination operation namespace. Promotion, bank maintenance and learner refits use namespaced keys; source histories are retained. | New promotion, bank pruning/decay, B3 statistical updates, idempotent retry, multi-hop import and byte-identical source versions; interrupted commits at steps 1, 3 and 5. |
| A composer result can endorse a different editor's same-path edit | Fresh post-selection records describe the exact parent-to-selected diffs. Before/after component hashes bind attribution; both sides and actual normalized trees bind contrast IDs. Earlier B1 reports remain observations, not rewritten evidence. | Opposite INV/composer rules; no path-only upgrade; production B2 emits the selected procedure without patching its evidence pointers. |
| Negative component credit transfers to corrected content | Parent-selection penalties match exact tested content hashes. Historical path-only rows remain diagnostic and do not retroactively receive content-specific force. | Identical paths with harmful and corrected contents; unrelated positive evidence cannot cancel the harmful version's negative credit; archive reload preserves behavior. |
| Imported B3 mode contradicts destination configuration | Imported sufficient statistics persist; enabled state, execution mode and epsilon follow the destination. Mode/epsilon are recorded in stream identity. | Logged source imported as acting retains counts, then learns from a new destination block. A real mock-provider CLI check verifies acting mode and idempotent resume. |
| Structurally invalid contrasts cannot supply useful evidence | Preflight uses the substrate's validation and trigger normalization, logs actual changed paths/tree hashes, and refuses invalid or non-isolatable/no-op targets before dispatch. | Missing script dependency; trigger repair that undoes a target's removal; explicit inconclusive/untestable rows without fabricated failures or credit. |
| A parallel spend cap drops completed runs from staging | An incremental completion callback retains run views and exact trees. Both intervention phases evaluate partial evidence before propagating the cap; completed runs receive registry identities and diagnostics. | Caps during leave-one-out and add-one; completed trajectories, rewards, registry rows, visibility diagnostics and already-supported credit retained; normal commit remains blocked. |

Primary tests: `prototypes/evoh-b/tests/test_review_fixes_20261211.py`.
CLI integration: `prototypes/evoh-b/tests/test_b_stream_cli.py`.

## Selection changes

- Hard dominance admits validated reproduction and preservation tests only. Entry-point tests
  remain scored, but are advisory by **kind**, not by an `ep*` naming convention.
- Selector views receive test descriptions, including advisory test results.
- No replicate-agreement or parent-preference rule was introduced. The faithful control is unchanged.
- Earlier selection-pool counts are historical evidence; no new Sol selections or live regret
  estimates were bought.

## Evidence preservation and limits

- The selected task-specific tree and selected intervention records are staged even if harmful
  stripping returns the derivation input to the parent and no generic candidate is created.
- The recorded-reflection helper recomputes selected-content evidence for legacy recordings. It
  does not revive their unsafe same-path credit. For modern recordings it preserves the recorded,
  content-bound report and diffs rather than recomputing effects under another planner or from a
  stripped tree. Its historical `row_matches_recorded` audit field can therefore be false.
- Non-separable dependency contrasts abstain. They are not silently expanded into a bundle with
  per-component credit; a broader bundle intervention would need its own declared scope.
- Existing published studies and Prototype A were not modified. No HOLDOUT/VAULT tasks were run.
- This is L1 implementation evidence, not L3 usefulness, a causal-contribution result or retained
  improvement. The TLA+ publication protocol was not changed or rerun; its existing results do not
  constitute a proof of the new import/content-binding semantics.

## Verification

- Focused final regressions: **121 passed, 1 skipped**, zero provider calls.
- Broad fast suite: **614 passed, 42 skipped** (789.58 s). This run started before the last
  two regression cases were added; those cases pass in the final focused run above.
- Plugin typecheck: passed. Plugin tests: **35 passed**.
- Real offline Maven candidate-independent suite/scoring check: **1 passed** (303.80 s),
  with scripted writers and no provider calls. Advisory entry-point results remain scored while
  hard dominance uses the reproduction/preservation subset.
- `git diff --check`: passed.
- Real OpenCode/Maven/Bubblewrap mock checks: **2 passed** (1507.13 s):
  - CLI `--from-state`, destination acting mode, new maintenance/learning keys and idempotent resume;
  - two-block main-arm stream, generic-parent admission/inheritance, C10 and the agg-k=2 smoke.
  Model responses came from the local mock provider; no paid calls were made.

Temporary test artifacts are under `/tmp/opencode/evoh-b-review-targeted-final`,
`/tmp/opencode/evoh-b-review-fast-final`, `/tmp/opencode/evoh-b-review-cit-real` and
`/tmp/opencode/evoh-b-review-real-mock`. The broad suite's earlier 120-second attempt was interrupted
by the command timeout; its rerun used the longer allowance and passed as recorded above.

## Second review (2026-12-11): findings and fixes

A read-only review of the remediated Steps 1–6 found the defects below; two were reproduced in `/tmp` before the
fix. Operator decisions: a continued stream keeps a repeated task's evidence under namespaced, epoch-tagged keys;
intervention runs record no executor-bank events at all. Regression tests:
`prototypes/evoh-b/tests/test_review2_fixes_20261211.py` (12 tests).

| # | Finding | Fix |
|---|---|---|
| 1 | Ablation, add-one and re-execution runs fed the executor bank's channel events and the Fitness v2 refit's per-task pools (they were never selection candidates) | Runs carry a role (`selection`, `intervention`, `reexecution`) in telemetry and `metadata.run_role`; bank events come from the task's own runs only; the refit and `build_selection_pools` drop non-selection rows |
| 2 | A continued stream re-running a source task silently dropped its new H0 outcomes and parent credit (idempotency by task id; reproduced) | Per-task records use `learning_task_key` (the task id for empty-start streams, namespaced otherwise) and carry `epoch`; the import records `source_task_ids`; commit summaries and `stream_report.json` list `repeated_source_tasks` |
| 3 | With ablations off, B2 fell back to path-only B1 rows | The content-bound selected report is built after every main-arm selection; without ablations its rows stay unsupported |
| 4 | Stripping a harmful skill dropped another skill's `description:` line that mentioned it, invalidating that skill (reproduced); a sentence-ending period also hid a mention | Frontmatter mentions are redacted, not dropped (an emptied field keeps its text); the name match ends at a period unless an extension follows |
| 5 | Components beyond the cap were chosen alphabetically and not recorded | The cap applies to testable contrasts, largest change first (`changed_lines`); `untested_components` and the reason are logged |
| 6 | The leave-one-out reference included the selected run (which won selection) | Two fresh replicates of the selected tree (`abl-u1`, `abl-u2`; previously the selected run plus `abl-u2`); one more Luna run per ablated task |
| 7 | One untestable leave-one-out contrast blocked all add-one contrasts | Only testable, executed rows gate add-one |
| 8 | B2's decision record mixed editors' path-level edits with the selected components | B2 receives the selected interventions only |
| 9 | Trigger repair outside the target was implicit; B3's probe-pass feature changed meaning silently | `auxiliary_paths` per contrast; documented in B-2 and D-9 |
| 10 | The design doc misstated the parent-selection penalty | Corrected in D-4 |

Existing tests adjusted: `test_b_design_conformance.py` (the spend-cap test now measures each task's units, since
add-one contrasts and fresh replicates change them) and `test_review_fixes_20261211.py` (an untestable contrast
blocks leave-one-out credit only, no longer add-one).

Verification (zero provider spend):
- targeted suites: the 12 new tests plus `test_next_steps_20261211.py` (24 passed);
- fast suite (`EVOH_SKIP_SLOW=1`): 628 passed, 42 skipped;
- slow suites with real OpenCode, Maven and Bubblewrap (`test_b_stream_cli.py`, `test_b_e2e_stream_mock.py`,
  `test_b_wpd_fitness_selection.py`, `test_live_findings.py`, `test_phase8_e2e_blocks_and_daily.py`,
  `test_c11_improver_lifecycle.py`): 67 passed;
- mock rehearsal of the Step 9 command: block 1 on `gson-56283e3343`, block 2 appended on `gson-e83ef91dc7`, both
  committed without errors (the mock selected `base1`, so no ablations ran; the fake-runner tests cover that path);
- mock `--from-state` continuation from that stream's `v0002`, re-running `gson-56283e3343`: committed; the new H0
  record is kept under `continued-…--gson-56283e3343` next to the source record; `repeated_source_tasks` appears
  in the commit summary and `stream_report.json`; the source version was not modified (its digest matches);
- `git diff --check`: clean.
