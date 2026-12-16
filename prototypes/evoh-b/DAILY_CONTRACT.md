# Daily-lane contracts

This document records the implementation boundary of the daily lane: [`improve-daily-plan.md`](../../improve-daily-plan.md),
as repaired by [`improve-daily-fixes.md`](../../improve-daily-fixes.md), with the harness gate redesigned in
[`improve-gate-plan.md`](../../improve-gate-plan.md). It is a software qualification contract, not evidence that
learning improves future work.

## Authority and state machines

| State machine | Legal transitions | Safety property |
|---|---|---|
| Daily lesson | screened candidate → `active` (grounded) or `pending`; same-session revision → updated, or `retired` by explicit `retire`/`supersedes`; grounded lesson from another session with the same cue → cross-session update; operator → selected or retracted | Only `active` lessons are injected. Grounding is a passing check that a later equal-or-broader failure did not supersede, a recovery (failure then pass), or a note. A pending candidate never updates an active or operator-selected lesson. Lessons a revision does not mention are kept. Operator-selected lessons are never retired automatically. A cross-session update keeps the owner's provenance and records a `contradiction` when the procedure changes. |
| Capture revision | captured → distilled once per (session, revision) → done; unchanged content hash → done without a model call | One distill at a time per repository, across processes (`distill.lock`). |
| Dispatch | draft → (acknowledge warnings) → operator validation → operator confirmation → queued → running → result offered; draft → discarded/archived | A model can write a draft, but cannot start a run. CLI confirmation needs a terminal. The scheduler re-checks the draft, review digest, payload and bundle digest before running. Results are offered, never applied. |
| Scheduler job | queued → running → succeeded, failed or interrupted; failed → retried (new attempt); queued → cancelled | One daemon under a restart supervisor. The oldest *eligible* job runs; one blocked job does not block other kinds or repositories. Interrupted jobs are charged and never replayed. Budgets come from user-level config; a repository can only lower them. |
| Daily harness | prepared → explicitly applied → stopped; selected replacement → rollback | No automatic harness promotion. A replacement is prepared and verified before the current harness is stripped. Only unchanged owned files are removed. An edited `AGENTS.md` block is kept and released, never trapped. |
| Recommendation | proposed → selected/rejected; grounded memory → retracted | Recommendations never write stream state. A harness needs a finished, receipted gate record against the current daily harness. `non_inferior` selects, with an acknowledgement when the gate model is not the daily model. A finished `insufficient` needs an explicit acknowledgement. `inferior`, `none` and `continuing` are refused. |
| Harness gate | planned looks fixed → replays accumulate → look decided (`inferior` or `non_inferior`) or continue → final; budget or job stop → `continuing` (resumable) | Looks and alpha spending are fixed before the first replay, so resuming never adds looks. A final record is immutable, and re-evaluating the same evidence key returns it. The daily-model insight is recorded separately and never changes the level. |
| Repository identity | registered → (conflict receipt) → reconciled | Reading never raises: a conflict keeps this checkout's registration, writes a receipt and is reported. |

## Invariants checked by regression scenarios

1. A capture revision keeps chronological, outcome-bearing events, notes and state. The evidence ledger in the
   distill prompt is never truncated.
2. Restart and rehydration keep Belief freshness, subgoals, notes, observed exposures and the event log. This holds
   for commands that mention sensitive paths too, whose structural fields survive redaction.
3. Missing provider cost is not zero. Failed and timed-out calls are charged an allowance. RLM calls are admitted only
   when the unknown-cost allowance still fits.
4. Daily content is redacted field by field before persistence. A redaction failure drops content, never writes raw
   text.
5. Unknown or narrowed test scope cannot close a full-suite failure. Unanalysable commands, environment overrides
   outside an allowlist, and runners pointed outside the workspace give no trusted evidence. A check verifies only its
   declared claim.
6. Interactive C10 is advisory and shown only for an applied harness. C11 is opt-in. The capability matrix records
   inactive and partial components.
7. Installation owns additions, not the repository. User edits survive stop and uninstall, including in worktrees and
   after a checkout move.
8. Task preparation binds its start state and environment. Hidden acceptance is never part of the solver view, and
   files planted beside hidden files are reset before grading.
9. Operator authority is a separate interface. Interactive installs deny the model edits to EvoH and OpenCode config
   and shell use of authority-granting `evoh` commands.
10. Daily workflow adapters refuse controlled stream sessions. Stream-internal learning and promotion are unchanged.
    Recorded C10 decisions replay identically (HEAD `f2d3efb` parity).

## Executable evidence map

All paths are under `tests/` unless noted. Tests use generated DEV fixtures, recorded tool output, real `git`
repositories in temporary directories, fake role calls or local mock providers. Real OpenCode, Bubblewrap and
permission boundaries are exercised where available.

| Scenario | Evidence |
|---|---|
| Grounding, revisions, cross-session updates, operator selections | `test_fix_learning.py`, `test_daily_learning_20261216.py` |
| Durable state and events; sidecar and OpenCode restart; protocol recovery; sidecar latency | `test_fix_runtime.py`, `test_daily_plugin_e2e_20261216.py`, `plugin/tests/runtime.test.ts`, `plugin/tests/features.test.ts` |
| Unknown and error cost; cross-process distill lock; shared daily cap | `test_daily_learning_20261216.py`, `test_daily_sidecar_review_20261216.py` |
| Field-level redaction, symlinked sources, denylist parity, deny rules in real OpenCode, caps | `test_fix_safety.py`, `test_daily_safety_20261216.py` |
| Capability matrix, reload, C10 advisory, C11 claims | `test_daily_state_20261216.py`, `test_fix_state.py`, `test_daily_workflows_20261216.py` |
| Edited installs and applies, moved checkouts, worktrees, interrupted ownership | `test_fix_safety.py`, `test_daily_safety_20261216.py`, `test_daily_recovery_20261216.py` |
| Honest scopes, quiet Maven passes, `#`, environment prefixes, `node --test`, C10 parity replay | `test_fix_state.py`, `test_belief_check.py`, `test_b_wpb2_executor_runtime.py` |
| Draft → acknowledged/confirmed → scheduled run → patch offered | `test_fix_dispatch.py`, `test_daily_dispatch_20261216.py`, `test_daily_scheduler_20261216.py` |
| Child launch safety (C1), eligible-job order, budgets, foreground and idle, supervisor restart | `test_fix_dispatch.py`, `test_daily_scheduler_20261216.py` |
| Identity across clones, worktrees, branches and forks; ancestry; reconcile; retrieval cost | `test_fix_memory.py`, `test_daily_identity_20261216.py` |
| Gate statistics (exactness, error rates, power), accumulation, baseline cache, pool, MDE, insight, transfer report, selection acknowledgements | `test_gate_v3.py`, `test_fix_recommend.py`, `test_daily_recommend_20261216.py`, `plugin/tests/tui-workflows.test.ts` |
| Session tasks, rollback, stream-state immutability | `test_fix_recommend.py`, `test_daily_recommend_20261216.py`, `test_session_tasks_20261216.py` |
| Mounts, setup layer, network, grading-input isolation, metrics, `task new` | `test_fix_tasks.py`, `test_daily_tasks_20261216.py` |

The real container case needs a functional runtime that can see the test's scratch directory and a locally present
image; otherwise it is reported as skipped. Passing fake-runtime tests is not a substitute for host qualification.

## Accepted limits

- **The executor's own shell still runs on the host.** Humans operate staging and production. The target is to run
  that shell inside the declared task environment, without host credentials.
- **The shell deny rules match command text only.** A disguised command (`e""voh`, `script -c`, an interpreter) can
  get through. Operator confirmation is not an authenticated operating-system boundary: a same-user host shell can
  still reach the CLI, RPC and data files. Use a least-privilege account.
- **Spend:**
  - daily cost controls do not reserve atomically across independent repositories and processes;
  - dollar estimates cannot strictly guarantee provider charges.
- **OpenCode keeps its own record.** The user's OpenCode store can retain role-session prompts and responses
  independently of EvoH's redacted data.
- **Harness gates certify only clear improvements.**
  - **Effect size:** with pass/fail scores, an equally good harness usually ends `insufficient`. Proving "no worse
    than 0.05" needs far more tasks than a daily pool holds.
  - **Model:** the gate decides under Luna `#medium`. Its evidence about the daily model is the insight, which shows
    only large differences, and the transfer report, which needs 10–15 or more pairs.
  - **Cost:** a gate runs up to tasks × 3 trials × 2 arms (180 replays at the defaults).
- **Setup network isolation needs `slirp4netns` with `/dev/net/tun`.** Without it, setup shares the host network and
  a warning is recorded.
- **Quiet Maven and Gradle passes** are counted from fresh test reports written during the command. The plugin
  records each tool call's start and end times; when they are unknown, the exit-0 rule for fully understood commands
  applies. Reports from concurrent tool calls cannot be told apart, and only the root `.mvn` folder is
  fingerprinted.
- **Lessons without a daily status** (created before the daily contract) stay pending until selected.
- **Qualification uses mock providers.** Daily usefulness, causal contribution and retained improvement need later
  studies.
