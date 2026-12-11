# StreamCommit: TLA+ model of the EvoH-B block-stream commit and resume protocol

This directory has a TLA+ model of how the EvoH-B block-frozen stream:

- persists its definition;
- resumes;
- publishes immutable state versions;
- recovers after a process crash or a power loss;
- journals the paid model decisions taken at commit time.

TLC checks the model. The code it follows is in `../core/block_stream.py` (`BlockFrozenStreamRunner`, `DecisionJournal`) and `../core/durable.py`. That code was last read at 15:37 today (md5 `8b9e308f…`; the 15:37 edit touched only `lid_reference_runs`, which is not modelled). Line numbers below refer to that version.

Results are bounded: **no counterexample was found** for the constants in each config. That is not a proof for larger streams.

## Files

| File | Purpose |
|---|---|
| `StreamCommit.tla` | The model: actions, invariants, action properties, liveness properties, vacuity probes. |
| `StreamCommit.cfg` | Main safety model: the protocol as now implemented, including the fixes F1 to F3. Expected result: pass. |
| `StreamCommit_Liveness.cfg` | Liveness under fairness. Expected result: pass. |
| `F1_*.cfg`, `F2_*.cfg`, `F3_*.cfg` | Findings: the code as it was before the fixes, each producing a counterexample (F1 also has a passing companion). |
| `NC*.cfg` | Negative controls: each must produce a counterexample. |
| `run_tlc.sh` | Runs everything and compares each result with the `EXPECT` line at the top of each cfg. |

## What is modelled

| Protocol element | Model (action or variable) | Code |
|---|---|---|
| `stream.json` (identity and ordered blocks), resume validation, `--append` | `D`, `Define`, `Accepts`/`SpecAccepts`, `NewD` | `_define` 1092–1130 |
| Immutable versions `state/vNNNN` with `commit.json` (`kind`, `from_version`, `blocks_committed`, `block_id`, tasks, skipped) | `ver[j]` = content counts `c`, decision answers `a`, `m` (commit.json), `sync` (data fsynced), `ok` (data intact) | `_commit_block` 911–959, `operator_action` 984–1012 |
| `state/CURRENT` | `curV` (volatile), `curD` (durable) | `_publish` 961–966 |
| Publish: copy CURRENT k to `v(k+1).tmp`, apply, write commit.json, `fsync_tree`, `durable_rename` (`os.replace`, then fsync of `state/`), `atomic_write_text(CURRENT)` (`os.replace`, then fsync of `state/`) | `Begin` (checks and copy), `Apply*`, `WriteMeta`, `FsyncTreeStep`, `Rename`, `DirSync1`, `SwitchCurrent`, `DirSync2` | `_publish`, `durable.py` |
| Block commit allowed iff `blocks_committed(CURRENT) == b`; if `>`, a no-op returning the recorded summary | `Begin` (`IsNoop`, `Ready`) | 913–922 |
| Operator actions (own version, `kind = "operator"`, not counted as a block; a refused action publishes nothing) | `StartOp`, `ApplyOp`, `OpRefused` | 984–1012 |
| `close_partial(i)`: commit the staged subset; the rest is recorded as skipped | `StartClose`, `ClosePrep` | 1173–1183 |
| Recovery: delete `*.tmp*`, then roll CURRENT forward if `v(k+1)` has `from_version == k`. Called by the constructor, by `_run_stream` after `_define`, and by `_commit_block`/`operator_action` before the copy | `RecCtor`, `RecRun`, `RecCommit`, `RecoverEffect` | 697, 752–774, 1206, 913, 991 |
| Single writer: non-blocking `flock` plus a per-thread `RLock`; non-holders never recover. A runner built while the lock was held elsewhere skipped constructor recovery but may become the writer later | One writer slot (`wpc`). `Start*` may skip `RecCtor`. | 695–728 |
| Block snapshot (written once; reused on resume), staging (one write-once file per task), capped artifacts renamed away | `snap`, `stg`, `Loop`, `RunTaskOK`, `TaskCapped`, `RenameCapped`, `StopPartial`, `NotSupplied` | 847–891, 1218–1275 |
| Decision journal `blocks/<b>/decisions.jsonl`, outside the tmp version: replay if the key is present, else call (pay), append, fsync, return | `journal`, `ApplyReplay`, `ApplyCall`, `ApplyRecord` | `DecisionJournal` 465–510, 938–943 |
| Process crash (page cache survives) | `Crash`, `TornAppendCrash` | |
| Power loss (anything not fsynced may be lost) | `PowerLoss` | |

### Abstractions and assumptions

- **Task contents are ids.** A staged task records only:
  - its status (`ok` or `capped`);
  - the version it read (`rv`);
  - the evidence items it saw (`rc`).

  Tasks of one block run as interleavings of single steps; that covers the thread pool.
- **Apply is abstracted.** `_apply_block` (settle, admit, consolidate, prune, credit, refit) becomes one evidence item per committed task and one per operator invocation. Each item is written into the target in a fixed order, as one step per item.
  - For tasks in `ModelTasks`, applying the item needs one paid model decision. Its answer comes from `Answers` and is stored with the item.
  - The journal key is (block, item, base version). It stands for `sha256(role, identity, canonical inputs)`. The inputs include the lessons of the base state.
- **Directory durability is pessimistic.** Any change not yet made durable by an fsync may be lost on power loss, independently of other changes:
  - a version whose entry in `state/` is not durable may vanish;
  - a version whose files were not fsynced may come back torn (commit.json kept or lost);
  - CURRENT may revert to its durable value.

  After a power loss, everything that survived is durable.
- **The tmp version is never durable.** `state/` is never fsynced while a tmp version exists; the `TmpNeverDurable` invariant checks this. So a power loss drops `tmp`. Every writer deletes it before use anyway.
- **Staging and snapshots are best effort.** `blocks/<b>/` and `blocks/<b>/staging/` are never fsynced in their parent directories. A power loss may therefore drop a block's staging, or its whole directory. This is an over-approximation; losing them only causes re-runs.
- **Journal durability.**
  - Lines are fsynced, so a completed append survives a process crash.
  - With `JournalDurable = FALSE` (as implemented) a power loss may also drop the journal file. With `TRUE` (fix F2) it cannot.
  - A crash in the middle of an append can leave a torn last line (`torn`).
- **Granularity.**
  - `atomic_write_json` of `stream.json` and of a snapshot is one durable step.
  - A recovery call (delete `*.tmp*` plus roll forward) is one step. A crash between the two leaves a state that is reachable anyway.
  - `v0` exists initially; `_init_v0` is not modelled.
- **Environment bounds.** These are bounded by constants: crashes, power losses, task faults (failure or spend cap), "environment jobs" (other-list runs, `--append` runs, `close_partial`, recover-only constructors), and operator invocations (each id is invoked at most once). The plain full-list resume (`ExactReq`) is unbounded.
- **Not modelled:**
  - the budget ledger. Its lock is taken after the stream lock (`evoh_b_cli.py` 328–363); both locks are non-blocking, so they cannot deadlock;
  - the spend guard before commit-time calls (a refusal there behaves like a crash with no call in flight);
  - task-record attribute checks, DEV routing, `stop_after_blocks`, clocks, `lid_reference_runs`.

## Properties

Every property maps to a requirement in the brief.

| Property | Kind | Meaning |
|---|---|---|
| `TypeOK` | invariant | Variables stay within their types and bounds. |
| `CurrentComplete` | invariant | CURRENT, in both its volatile and durable view, names a renamed version whose content and commit.json are intact and durable. |
| `ChainOK` | invariant | Every version with commit.json is intact, has `from_version = j-1`, and equals its parent plus exactly its own delta. Block numbering follows `blocks_committed`. `v0` never changes. |
| `BlocksExactlyOnce` | invariant | The block-kind versions in the CURRENT chain are blocks 0..n-1, in order, each exactly once. |
| `EvidenceExactlyOnce`, `NoDoubleApply` | invariant | CURRENT holds each committed task's and operator action's evidence exactly once. No version holds any item twice. |
| `OpAtMostOnce` | invariant | An operator invocation appears in at most one version. |
| `DecisionReplay` | invariant | Every published block version used, for each paid decision, the first answer recorded for its key. So the published state is a function of the recorded decisions. The journal holds exactly those answers, one line per key. |
| `DecisionsBoughtOnce` | invariant | For every key: paid calls ≤ 1 + calls lost in flight by a crash. |
| `BlockFrozen`, `SnapshotOK` | invariant | Each staged task of block i read the block's snapshot. That snapshot is a durable version with exactly i committed blocks, and the task saw only evidence of blocks 0..i-1. |
| `NoSilentSkip` | invariant | Every block a run has passed or reported is committed, or its missing tasks are explicitly skipped. |
| `RunsOnlyWhenAccepted`, `RefusedOnlyIfMismatched` | invariant | A run executes only if its request matches `stream.json`, and it runs `stream.json`'s blocks. A run is refused only if the protocol says so. In particular, a full-list resume after an append, including one that leaves a short block, is accepted. |
| `MembershipOK`, `DefinitionOK` | invariant | A committed block's tasks plus skipped tasks equal its defined membership. Blocks are non-empty and disjoint. |
| `NoErrorPath` | invariant | The defensive `StreamCorruptionError`, rename-clash and overflow paths are unreachable. |
| `TmpNeverDurable` | invariant | Abstraction guard (see above). |
| `PublishedImmutable` | action | A renamed version is never modified. It may vanish only in a power loss before its rename was durable, and only if CURRENT does not name it. |
| `NoLostCommit` | action | The state that recovery reaches is never older than the CURRENT that was observed. |
| `ItemsNeverLost` | action | Once CURRENT holds an operator action or block evidence, recovery never loses it. This covers "operator actions are never lost after CURRENT names their version". |
| `AppendOnly` | action | Append only adds blocks after the existing ones. Identity and existing membership never change. |
| `RecoveryNoOp` | action | Recovery steps never change the logical state. |
| `RefusedRunNoEffect` | action | A refused run ends without touching the disk. |
| `EveryBlockCommitted`, `AllCommittedEventually` | liveness | Every defined block is eventually committed, and eventually all blocks stay committed. |

**Liveness fairness:** `FairSpec = Spec /\ WF_vars(WriterStep) /\ WF_vars(StartExact)`.
- `WriterStep` covers all non-fault writer steps.
- `StartExact` (the operator keeps resuming with the stream's full task list) is an **environment assumption**.

Faults and the other environment actions are bounded by the constants, so they eventually stop. Strong fairness is not used.

## Results

Output of `./run_tlc.sh` (16 workers, 20 cores). The whole suite ran in 740 s.

| Config | What | Expected | Result | Generated | Distinct | Depth | Trace | Time |
|---|---|---|---|---:|---:|---:|---:|---:|
| `StreamCommit.cfg` | protocol (with fixes F1–F3), all safety properties | pass | **pass** | 57,433,361 | 11,820,967 | 93 | – | 5 min 28 s |
| `StreamCommit_Liveness.cfg` | liveness under `FairSpec` (short-block append, op, crash, power loss, task fault, decisions) | pass | **pass** | 392,456 | 127,734 | 62 | – | 12 s |
| `F1_OneStepRecovery.cfg` | as implemented: one roll-forward per `_recover()` | violation `NoErrorPath` | violation `NoErrorPath` | 6,417,544 | 725,868 | 39 | 33 | 25 s |
| `F1_OneStepRecovery_Safety.cfg` | as F1, every property except `NoErrorPath` | pass | **pass** | 58,686,732 | 12,665,325 | 94 | – | 6 min 4 s |
| `F2_JournalNotDurable.cfg` | as implemented: journal directory entries not fsynced | violation `DecisionsBoughtOnce` | violation `DecisionsBoughtOnce` | 658 | 325 | 23 | 21 | <1 s |
| `F3_TornJournalTail.cfg` | as implemented: append after a torn line | violation `DecisionsBoughtOnce` | violation `DecisionsBoughtOnce` | 768 | 490 | 32 | 30 | <1 s |
| `NC1a_RechunkResume.cfg` | re-chunking resume, short-block append | violation `RefusedOnlyIfMismatched` | violation `RefusedOnlyIfMismatched` | 92 | 77 | 36 | 36 | <1 s |
| `NC1a_RechunkResume_Liveness.cfg` | the same, under fairness | violation `AllCommittedEventually` | violation `AllCommittedEventually` | 341 | 266 | 36 | 14 (lasso) | <1 s |
| `NC1b_PositionResume.cfg` | position-only resume | violation `NoSilentSkip` | violation `NoSilentSkip` | 4,015 | 2,701 | 30 | 20 | <1 s |
| `NC2_InPlaceApply.cfg` | in-place apply into CURRENT | violation `NoDoubleApply` | violation `NoDoubleApply` | 178 | 133 | 24 | 22 | <1 s |
| `NC3_NoFsyncTree.cfg` | no `fsync_tree` before the rename | violation `CurrentIntact` | violation `CurrentIntact` | 238 | 148 | 31 | 18 | <1 s |
| `NC4_ReaderRecovers.cfg` | recovery by a non-lock-holder | violation `EvidenceExactlyOnce` | violation `EvidenceExactlyOnce` | 61 | 45 | 22 | 18 | <1 s |
| `NC5_JournalInTmp.cfg` | decisions only inside the tmp version | violation `DecisionReplay` | violation `DecisionReplay` | 291 | 221 | 34 | 27 | <1 s |
| `NC5b_JournalInTmpRebuy.cfg` | the same, purchase bound | violation `DecisionsBoughtOnce` | violation `DecisionsBoughtOnce` | 249 | 183 | 24 | 21 | <1 s |
| `NC7_NoDirFsyncAfterRename.cfg` | no `state/` fsync between the rename and the CURRENT switch | violation `CurrentIntact` | violation `CurrentIntact` | 188 | 96 | 23 | 17 | <1 s |

Notes on the counts:
- The counterexample configs stop at the first violation, so their counts are of the partial exploration. Breadth-first search gives a shortest trace.
- With several workers, a different trace of the same kind can be reported on another run. The descriptions below cover the variants seen.
- `CHECK_DEADLOCK TRUE` in the main and liveness configs found no deadlock.
- No `CONSTRAINT`, `ACTION_CONSTRAINT` or symmetry is used.

Columns:
- *generated* and *distinct*: states.
- *depth*: diameter of the explored graph.
- *trace*: counterexample length (0 for a pass).

All runs used TLC2 2026.05.26 (`tla2tools_v1.8.0.jar`) on OpenJDK 25.

Constants of the main model:
- Tasks 1–3 in blocks `<<{1,2},{3}>>`; append `{4}` gives `<<{1,2},{3},{4}>>`, keeping the short block `{3}`.
- A mismatched list `{3}`; identity "B".
- One operator action; paid decisions for tasks 1, 3 and 4, with 2 possible answers each.
- Up to 2 crashes, 1 power loss, 1 task fault and 2 environment jobs.

### Vacuity

`./run_tlc.sh vacuity` checks each `Vac*` probe on the main model's constants. Each probe is the negation of a behaviour that must be reachable, so each must be violated.

Output of `./run_tlc.sh vacuity` (43 s). **All 20 probes are violated**, so every behaviour that the safety properties depend on is reached in the main model.

| Probe | Behaviour shown to be reachable | Distinct | Trace |
|---|---|---:|---:|
| `VacNoAllCommitted` | all 3 blocks (including the appended one) committed | 1,982,947 | 48 |
| `VacNoOpBeforeBlock` | an operator version directly followed by a block version | 60,571 | 23 |
| `VacNoOpBetweenSnapshotAndCommit` | an op published between a block's snapshot and its commit (the block commits on top of it) | 84,224 | 23 |
| `VacNoClosePartial` | a block committed by `close_partial` with skipped tasks | 12,824 | 16 |
| `VacNoRollForward` | recovery rolls CURRENT forward | 1,884 | 11 |
| `VacNoTwoPending` | two versions pending after a crash and a power loss (the F1 premise) | 247,731 | 25 |
| `VacNoCurrentRevertable` | CURRENT newer than its durable value | 5,282 | 13 |
| `VacNoPowerLoss` | a power loss | 2 | 2 |
| `VacNoRefusal` | a refused run | 496 | 9 |
| `VacNoResumeAfterShortAppend` | an accepted full-list resume after an append that left a short block | 5,669 | 11 |
| `VacNoCappedRerun` | a capped artifact present at block start (it gets renamed away and re-run) | 3,233 | 13 |
| `VacNoNoopCommit` | a block commit that is a no-op (`blocks_committed > b`) | 42,319 | 21 |
| `VacNoSnapshotReuse` | a resume that reuses an existing snapshot | 1,997 | 10 |
| `VacNoVolatileRenamedVersion` | a renamed version whose entry is not yet durable | 2,285 | 9 |
| `VacNoOpRefusable` | an operator action at its apply step (where it can be refused) | 959 | 5 |
| `VacNoReplay` | a retried commit that replays a journaled decision | 25,966 | 18 |
| `VacNoSecondAnswer` | both model answers explored | 4,400 | 13 |
| `VacNoTornTail` | a torn journal line | 4,722 | 13 |
| `VacNoUnrecoveredStart` | a writer that starts on a stale CURRENT (its constructor skipped recovery) | 3,675 | 11 |
| `VacActNoInflightLoss` (action property) | a crash or power loss while a model call is in flight | 6,178 | 13 |

## Negative controls (each yields a counterexample)

Traces are summarised as sequences of actions.

- **NC1a, re-chunking resume** (`NC1a_RechunkResume*.cfg`): this was the `_define` rule before 15:13 today. It computed `_blocks_of(requested) == stream.json blocks`.
  - Setup: block size 2, initial `[1]`, then `--append [2]`, so `stream.json` holds `<<{1},{2}>>`.
  - The full-list resume `[1,2]` re-chunks to `<<{1,2}>>` and is refused, which violates `RefusedOnlyIfMismatched` (trace of 36 states).
  - Under fairness, two variants were seen:
    - The first run stops on a task fault before block 0 commits. The `--append [2]` run then stops at block 0 with "not supplied".
    - Block 0 commits, then the `--append` run stops on a task fault.
  - In both, every later full-list resume is refused, so the stream never completes. This violates `AllCommittedEventually` (lasso back to the refusal).
- **NC1b, position-only resume** (`NC1b_PositionResume.cfg`):
  - Block 0 `{1,2}` is renamed into v1, then the run crashes. Recovery in the next run rolls CURRENT forward.
  - A resume with the changed list `[3]` is accepted. Its block 0 counts as committed because `0 < blocks_committed`, and the stream is reported complete.
  - Task 3 never ran, which violates `NoSilentSkip`.
- **NC2, in-place apply** (`NC2_InPlaceApply.cfg`): the block's evidence is written into the published CURRENT version, and completion is recorded separately by a marker version.
  - The decision for task 1 is applied into v0, then the run crashes.
  - The resume commits block 0 again and replays the journaled answer into v0, so v0 holds task 1 twice. This violates `NoDoubleApply`.
- **NC3, no `fsync_tree` before the rename** (`NC3_NoFsyncTree.cfg`):
  - Sequence: commit, rename, `state/` fsync, CURRENT switch, then power loss.
  - The version's files were never flushed. CURRENT names a torn version, which violates `CurrentIntact`.
- **NC4, recovery by a non-lock-holder** (`NC4_ReaderRecovers.cfg`): a reader without the lock runs `_recover()` while the writer is mid-commit.
  - Sequence: `Begin` (copy), apply task 1, *reader deletes v1.tmp*, apply task 2 (the store recreates the directory), commit.json, fsync, rename.
  - CURRENT is then switched to v1, either by the writer or by the reader's own roll-forward. v1 claims tasks {1,2} but holds only task 2's evidence and none of the base. This violates `EvidenceExactlyOnce`.
  - Other interleavings fail the writer instead: the commit.json write or the rename hits a missing directory.
- **NC5, decisions kept inside the tmp version** (`NC5_JournalInTmp.cfg`, `NC5b_JournalInTmpRebuy.cfg`):
  - Sequence: call (answer "a") and record into the tmp, then crash. The retry finds no journal, pays again and gets "b", and publishes "b".
  - The published state differs from the one built on the first recorded decision, which violates `DecisionReplay`.
  - NC5b shows the second payment itself: the decision was not in flight at the crash, which violates `DecisionsBoughtOnce`.
- **NC7 (extra), no fsync of `state/` between the version rename and the CURRENT switch** (`NC7_NoDirFsyncAfterRename.cfg`):
  - A power loss keeps CURRENT's rename and loses the version's rename. CURRENT names a missing version, which violates `CurrentIntact`.
  - This relies on the pessimistic directory model (independent loss of un-fsynced entries). It shows that `durable_rename`'s directory fsync is required.

## Findings: discrepancies between `core/block_stream.py` and the protocol

**Status (2026-12-09): F1, F2 and F3 are fixed in `core/block_stream.py`.**
- F1: `_recover` now loops the roll-forward.
- F2: `DecisionJournal.call` flushes `blocks/` and `blocks/<b>/` when it creates the journal.
- F3: `DecisionJournal.__init__` truncates a torn tail before the next append.

Regression tests: `tests/test_h_stream_hardening.py::test_recovery_rolls_forward_through_every_pending_version` and
`::test_decision_journal_cuts_a_torn_tail_and_makes_its_entries_durable`. The `F*_*.cfg` configurations keep modelling
the earlier behaviour, as counterexamples. The line numbers below refer to the version that was reviewed.

The main model (`StreamCommit.cfg`) includes all three fixes below. Each `F*.cfg` turns one fix off, matching the code as it was reviewed, and yields a counterexample.

### F1: `_recover()` rolls CURRENT forward by at most one version (lines 767–773), but two versions can be pending

**How two versions become pending** (under the pessimistic directory model; probe `VacNoTwoPending` confirms it is reachable):
1. A writer crashes after `atomic_write_text(CURRENT)`'s `os.replace`, but before its directory fsync. CURRENT = v(k+1) exists only in the page cache.
2. The next writer's recovery has nothing to roll forward, so it does not fsync `state/`.
3. That writer publishes v(k+2), and power is lost after `os.replace(tmp, v(k+2))` but before the directory fsync.
4. CURRENT reverts to v(k), while v(k+1) (durable) and v(k+2) (it survived) both exist.

**Which paths cope:**
- `run_stream` recovers twice before reading CURRENT (constructor 697 and line 1206), and again before each commit (913). It copes.
- `operator_action` (991) and `close_partial` → `_commit_block` (913) recover only once after the constructor. Suppose the constructor skipped recovery because another writer held the lock (lines 698–701), and that writer then finished before this runner took the lock. This can happen with the CLI's `BlockFrozenStreamRunner(...).operator_action(...)` (`evoh_b_cli.py` line 82) or `close_partial` (lines 330–334).
- In that case the runner copies the stale v(k+1), and `durable_rename` hits the existing, non-empty `v(k+2)`. The result is an `OSError` (the model's `clash` path, violating `NoErrorPath`).

**TLC trace** (`F1_OneStepRecovery.cfg`, 33 states):
1. Op 11 publishes v1; crash before the CURRENT fsync.
2. A run snapshots block 0 on v1 and stops on a capped task.
3. `close_partial(0)` publishes v2; a power loss reverts CURRENT to v0, and v2 survives.
4. A second `close_partial(0)` rolls forward once to v1, copies v1, and its rename onto v2 fails.

**Impact:** the invocation fails, but nothing is corrupted. `F1_OneStepRecovery_Safety.cfg` (every other property) passes. Likelihood is low: it needs a crash, a power loss, a filesystem that loses directory operations independently, and a lock race.

**Fix:** loop the roll-forward in `_recover`:

```python
while (state/v(k+1)/commit.json exists) and from_version == k:
    atomic_write_text(CURRENT, v(k+1))
    k += 1
```

### F2: the decision journal's directory entries are never fsynced (`DecisionJournal.call`, lines 502–507)

- `call` does `mkdir(parents=True)`, `open("a")`, write, `flush`, `os.fsync(fh)`. The file's contents are durable, but its new entry in `blocks/<b>/` is not, and neither is `blocks/<b>/`'s entry in `blocks/`.
- Nothing else makes them durable. The snapshot's `atomic_write_json` (line 891) fsyncs `blocks/<b>/` before the journal exists, and `stage_dir.mkdir` (line 1237) is never fsynced.
- **Consequence:** after a power loss before publication, the journal can vanish. The retried commit pays again for decisions that were not in flight, and may publish a different state.
- **Trace** (`F2_JournalNotDurable.cfg`, 21 states): call, record, power loss (journal dropped), retry, call. This violates `DecisionsBoughtOnce`.
- A process crash alone is not affected.
- **Fix:** after creating `decisions.jsonl`, fsync `blocks/<b>/`. When creating `blocks/<b>/`, fsync `blocks/` (and `out_dir` once, for `blocks/` itself). This fix also makes snapshots durable.

### F3: a torn last journal line swallows the next decision (lines 483–489 and 503–507)

- `__init__` skips a line it cannot parse ("a torn last line: that decision is bought again"). But `call` then appends with `open("a")` straight after the fragment, without a newline first.
- The next complete line is therefore concatenated onto the fragment and cannot be parsed on the next load. That decision was paid for and recorded. If the attempt crashes before publication, the retry pays for it again although no call was in flight.
- **How a torn line arises:**
  - a power loss during an append, before `fsync` returns;
  - a process kill between the `write(2)` calls of a long line. Python's buffered writer splits lines longer than its 8 KiB buffer, and consolidator answers that carry lesson text can be that long.
- **Trace** (`F3_TornJournalTail.cfg`, 30 states): call, crash mid-append (torn line); retry: call, record (concatenated), crash; retry: call again. That is three purchases with one in-flight loss, which violates `DecisionsBoughtOnce`.
- **Fix:** on load, if the file does not end with `\n`, truncate it to the last `\n` and fsync before any append. Alternatively, write a `\n` first.

### Observations (no property violated)

- **O1.** Resume validation now matches the protocol. Lines 1116–1130 compare the requested task records with `stream.json`'s records, and membership always comes from `stream.json`. The main model (`ResumeMode = "membership"`) passes, including a full-list resume after a short-block append. The re-chunking rule that the file used until today is NC1a.
- **O2.** After a crash between `os.replace(CURRENT)` and its directory fsync, CURRENT is durable one version behind. The next writer does not re-fsync it (there is nothing to roll forward) and carries on. A power loss reverts CURRENT, and recovery rolls it forward again, because the version it names is durable. The properties are stated against the recovery target (`RecoveredCur`) for this reason. Fsyncing `state/` unconditionally in `_recover` would remove the window; this is optional.
- **O3.** An `--append` run that supplies only the new tasks rewrites `stream.json`, then stops with "not supplied" (lines 1252–1254) at the first uncommitted old block. A full-list resume afterwards is accepted.
- **O4.** `blocks/<b>/` and `blocks/<b>/staging/` are not durable across a power loss (lines 891 and 1237). Staged tasks or a snapshot can be lost, and the tasks re-run, which costs money again. This matches the stated best-effort operator decision; no property breaks.
- **O5.** The CLI takes the stream lock before opening the budget ledger (`evoh_b_cli.py` lines 328–363), as the protocol requires. The ledger itself is not modelled.

## How to run

```bash
# all configurations, with a summary table (about 12 minutes: the main model takes ~5.5 min, its F1 companion ~6 min, everything else seconds)
./run_tlc.sh
# one configuration, with full TLC output and trace
./run_tlc.sh NC4_ReaderRecovers.cfg
# vacuity probes (each must be violated)
./run_tlc.sh vacuity
```

Environment variables:
- `TLA2TOOLS`: path to the jar. The default is `../../../.opencode/opt/tla2tools_v1.8.0.jar`, i.e. the repository's `.opencode/opt/`.
- `WORKERS`: default 8.
- `TLC_TMP`: scratch root, default `/tmp/opencode`. All TLC metadata and logs go there; nothing is written into this directory.

Each cfg begins with `\* EXPECT: pass` or `\* EXPECT: violation <Property>`, and the summary marks any mismatch as `UNEXPECTED`.
