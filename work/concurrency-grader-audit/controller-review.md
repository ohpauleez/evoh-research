# Shared controller, text and snapshot review

**Result: three concrete blockers in the reviewed lifecycle/snapshot scope.** This is a fresh-context review of the shared interfaces and their wiring, not the parent work item's final assessment.

## Findings

### C1 — Owned process-group cleanup can report success with a live member (high)

**Locations:** `work/support/episode_controller.py:26–37,64–72`.

`terminate()` waits for the group leader after sending group SIGTERM. If that leader exits, it never escalates against surviving members of the same group. It also returns immediately when the tracked leader has already exited. The cleanup receipt checks only the tracked `Popen` leaders, so it can publish `errors: []` and `live_owned_processes: []` while an owned group's workload is still running.

**Reproduced:** inside the actual `OwnedProcesses`, start a new-session Python child which forks one child in its own process group. The forked child ignores SIGTERM; the leader retains the default disposition. After owner exit, the forked child was still `State: S (sleeping)`, while both cleanup lists were empty. The review probe explicitly killed that group afterward. No filesystem output was created by this probe.

This concerns the same process group deliberately targeted by the controller, not discovery or admission of arbitrary unrelated/detached processes. The current controls create single sleeping leaders and therefore do not expose this case.

**Required correction:** retain explicit ownership of process groups established by the controller, finish bounded group cleanup even when the leader exits first, and make the receipt distinguish leader reaping from group cleanup. Add a zero-provider regression with a TERM-resistant same-group child and an already-exited leader. Preserve the restriction against signaling the caller's unrelated group.

### C2 — An interrupted CAS write permanently poisons its shared object name (medium)

**Locations:** `work/support/snapshots.py:41–54`; callers at `work/support/episode_controller.py:133,154`.

`_put()` exclusively creates the final content-addressed pathname before writing its bytes. A signal or write failure after creation can leave an empty or partial object at that final name. Subsequent captures of the same content treat this as immutable collision/corruption and cannot repair it. The store is shared across episodes; an interruption during a checkpoint can therefore break a later episode's initial capture, which is outside the checkpoint-error handler.

**Reproduced without disk writes:** execute the actual `_put()` with an in-memory filesystem shim whose write raises `ControllerStop` after exclusive creation. Retrying the identical object raises `ValueError: snapshot object collision/corruption`. This is a publication failure, not an actual hash collision or source inconsistency.

**Required correction:** publish complete objects atomically from a private temporary object, with exclusive final installation and verification of an already-existing final object. Ensure interruption cannot expose a partial final object. Add interrupted-create/write and retry controls for both blobs and records; existing tamper rejection must remain intact.

### C3 — A signal after judge-score publication produces a terminal failure that its verifier rejects (medium)

**Locations:** `work/pilot-runtime-qualification/judges.py:180–195`; `work/pilot-runtime-qualification/verify.py:24–28,99–104`; shared failure relabeling at `work/support/episode_controller.py:97–100`.

The pilot judge writes `score.json` before its terminal outcome. A signal after that score write causes the `BaseException` handler to publish `status: failed`, retaining the score. The outer guard seals this terminal failure, but `terminal_failure()` rejects any failed attempt carrying `score.json`. Cleanup failure after an otherwise scored result has the same conflict when the guard relabels the outcome. Thus a supported interruption produces evidence that cannot be reported through the normal verifier.

**Reproduced without disk writes:** execute the actual pilot `judge` function body with inert service/transport and in-memory publication, raising `ControllerStop` immediately after writing `score.json`. The outcome becomes `failed` and the score remains. Execute the actual `terminal_failure()` against that state: `ValueError: failed attempt carries a success score`.

**Required correction:** reconcile interrupted score publication with terminal-failure verification. Preserve any partial score as explicitly unqualified evidence, or give score/terminal publication a consistent protected commit boundary. A failed attempt must never count as a qualified score, and the verifier must be able to report the resulting failure. Qualify this through the actual decorated judge entry point, including cleanup failure after scoring.

## Evidence and checks inspected

- Read the three shared support modules; pilot `episodes.py`, `judges.py`, `verify.py`; frontier `frontier.py`, `scoring.py`, `assessment.py`; the thin `rerun_openjml.py`; both new control suites and current receipts.
- The current controller receipt is `data/controller-controls/a72625e9`, with **25 cases**. Independently verified its outer seal, referenced terminal-outcome seals and clean-leader receipts. Its controller hash matches the current controller source (`b49e4153a0141251ff9d8867809f30c0d5bca333f4855f9b3a548719b8b0720a`). No old-source mismatch is reported.
- Direct-file CLI capture, fresh native-success linger gating, `ControllerStop(BaseException)` propagation and the outer guard's signal-protected terminal publication are present. The publication-signal control exercises the protected outer publication path.
- Actual staged fault injection exercises `frontier.solve`. The other solver/judge/rerun entry points are checked for decoration and inspected for wiring; `hasattr(__wrapped__)` does not exercise their distinct publication paths. C3 is a concrete missed boundary.
- Both checkpoint verifiers have explicit CAS branches and retain the historical full-tree branches. CAS verification checks object hashes, reconstructed inventories and tree identities.
- The text projection reads retained CLI assistant/tool records, rejects the retained sanitized export and assistant redaction-marker fixture, and explicitly marks its output memory-ineligible. This does not constitute end-to-end memory-adapter qualification.
- The snapshot receipt records **32 actual historical candidate/checkpoint trees**, with byte-exact restore assertions in `snapshot_checks.py`. Independently revalidated every referenced CAS reconstruction and historical tree identity without writing restorations. Reported measurement: **5,080 full-tree file copies / 36,694,241 bytes** versus **275 CAS objects / 1,950,208 bytes**. This is the selected retained-tree demonstration, not a universal compression result.
- Independently recomputed all **11 protected identities** in `data/input-manifest.json`; all matched, including original run/baseline/control roots, frozen task/reference/grader/protocol inputs and pilot data.

Only this review file was written. Review probes used read-only evidence checks or in-memory stubs, plus the explicitly cleaned process-group probe. No model calls, builds, proofs, delegation, implementation changes, evidence regeneration or status changes were performed.

## Follow-up review — C1–C3 closure

**C1, C2 and C3 are closed in the reviewed scope. No remaining concrete blocker was found in these fixes.** This follow-up supersedes the initial blocker disposition above; it does not give a broader parent-work verdict.

### C1 — Closed

`episode_controller.py` now retains explicit ownership of groups established with `start_new_session`, checks live same-group members independently of leader status, and performs bounded TERM/KILL cleanup. Retired groups are not signaled again. Cleanup receipts distinguish tracked leaders from group members. Linux stat parsing splits at the final `) ` and tolerates undecodable command-name bytes.

Reviewed both new actual fork controls, including the TERM-resistant child named with `) ` and invalid UTF-8. Independently checked their sealed receipts: the live-leader case records both leader and child before cleanup; the already-exited-leader case records the surviving child. Both record no live members afterward and no cleanup errors.

### C2 — Closed

`snapshots.py` now writes and fsyncs a private temporary object before installing the final digest name with an exclusive atomic hardlink. Existing final objects are byte-verified, and the known temporary pathname is removed in `finally`. Interruption before installation cannot expose partial final bytes; interruption after installation leaves a complete object usable by an identical retry.

Reviewed the six fault-injection controls for create/write/post-install interruption and retry across blobs and records. All six appear in the completed snapshot receipt. Existing corruption/path controls and the 32 historical roundtrips remain recorded as passing. Independently revalidated all 32 CAS reconstructions against their current historical tree identities without writing restoration trees.

### C3 — Closed

Both failure-verification paths explicitly mark retained scores unqualified and expose their partial-score hashes. Pilot judge verification returns through the failure path before score qualification or recovery; format recovery now processes only `nonconforming` outcomes. Frontier judge verification likewise returns through its updated failure helper.

Reviewed the new controls through the actual decorated pilot judge for signal-after-score and cleanup-after-score. Independently invoked the full pilot judge verifier on both sealed outputs and the frontier failure helper on their retained partial-score states. Both remain failed, have `qualified_score: false`, and retain hash-bound raw scores; pilot results also have `qualified: false` and no qualified `score_path`. Both recovery summaries contain zero assessments, and neither fixture has a recovery output directory. The cleanup-after-score fixture preserves `controller_previous_status: scored` and explicitly records its injected cleanup error.

### Follow-up evidence identity

- Latest shared suite: `data/controller-controls/e7a3f014`, **29 passing zero-provider controls**. Independently verified the suite seal, referenced outcome seals, expected cleanup-error disposition, empty live leader/group lists, and archived cleanup dependency hashes against current sources.
- Current controller SHA-256: `ea0b41a55fe1df3580a9ca2b7f325e7e796bbc793e544e693c537fb6af31dcd6`; it matches the completed suite receipt.
- Updated snapshot store: `data/snapshot-controls/a6d930c2/store`. Measurement remains **5,080 file copies / 36,694,241 bytes** versus **275 CAS objects / 1,950,208 bytes** for the selected 32 historical trees.
- Recomputed all **11 protected input identities** again; all match the unchanged input manifest.

Follow-up actions were source inspection and read-only verification only. Only this review file was appended; no builds, model calls, delegation, evidence regeneration, implementation edits or status changes were performed.
