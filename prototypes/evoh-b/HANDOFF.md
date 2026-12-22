# EvoH Prototype B — Engineer Handoff Notes

**Date:** 2026-12-18 (the pre-Stage-B round of §1h, which makes Condition 2 of the LID evaluation testable). Earlier:
the experimental daily-work tranche of §1e, its remediation in §1f and the harness gate redesign in §1g (2026-12-16),
preserving the uncommitted general-harness work.
**Design:** [`docs/evoh_prototypeB.md`](../../docs/evoh_prototypeB.md) (revision 2.2, with the decisions of 2026-12-10 and
2026-12-11 in Appendix D and the pre-Stage-B changes in Appendix I). Reviews it answers: [`evoh_b_review.md`](../../evoh_b_review.md) (design),
[`review_a.md`](../../review_a.md) (implementation), [`followup_review.md`](../../followup_review.md) (follow-up) and two
reviews of Steps 1–6 ([record](../../work/evoh-b/review-remediation-20261211.md)).
**Pinned host:** OpenCode `v2.4.4`; JDK 21; Maven 3.9.11 with the answer-free offline repository as a read-only
tail; Bubblewrap for every sandbox.
**Baseline:** a copy of Prototype A (`prototypes/evoh-a/`, frozen; see its `HANDOFF.md` for the recorded
live studies, $86 total).

> **Reporting discipline.** "L1" means software correctness shown by tests, replay or mock-provider runs with
> real OpenCode, Maven and Bubblewrap (§2.4). "L3" means predictive usefulness measured on recorded or DEV
> data. Live (L2) checks ran on 2026-12-09 (§1a), 2026-12-10 (§1b) and 2026-12-11 (§1c).

## 1. Where things stand

**Status.** The implementation plan (design §4, Phases 0–8) is built and its development gates are met, with one
exception: Phase 4's cost target (B1 at most $0.25 per analysis) misses by about a cent on 4 of 9 analyses (§1c).
Every review finding is remediated with tests that exercise the production paths (§2, §3, §1c). Several mechanisms
are built and tested at L1 but have not yet fired live (§5). The §5 evaluation of the design (retained learning on
HOLDOUT) has not started. Since 2026-12-14 the prototype is a general harness (§1d): tasks, manifests, toolchain and
paths come from configuration, any language runs through command tasks, and long streams run detached.

| Date | Live work | Spend | Record |
|---|---|---:|---|
| 2026-12-09 | L2 checks: C10 and the two-block stream (Phases 6 and 8) | $16.86 | [`live-qual-20261209`](../../work/evoh-b/live-qual-20261209/README.md) |
| 2026-12-10 | Lifecycle evaluation: C11 programs, forced against B3-decided ablations, the improver library | $78.58 | [`live-lifecycle-20261210`](../../work/evoh-b/live-lifecycle-20261210/README.md) |
| 2026-12-11 | Steps 7–9 and the B1 follow-ups: B1 L3 (two runs), Opus `#high` against `#xhigh`, a 2-block live check | $20.72 | §1c |
| 2026-12-17 to 2026-12-18 | Stage A of the LID evaluation: a fresh held-out pool, DEV reference runs, the LID pilot, streams S1 and F, the checkpoint evaluation | $70.22 | [`lid-eval`](../../work/evoh-b/lid-eval/README.md), [checkpoint](../../work/evoh-b/lid-eval/checkpoint.md) |
| | **Total** | **$186.38** | raw data to 2026-12-11: release assets listed in [`DATA.md`](../../work/evoh-b/DATA.md); the LID evaluation keeps its task archives only (results not kept; see `DATA.md`) |

`evoh stream` runs the main arm, the `H2-code-faithful-on-OpenCode-V2` arm or the stock comparator over DEV tasks in
block-frozen blocks. Each block commit publishes a new immutable state version that feeds the archive, the experience
bank, the improver library and every learner. `evoh stream --from-state <stream>/state/vNNNN` continues from another
stream's published state.

**Main-arm defaults** (role models in `core/config.py` and `evoh.toml`; mechanism switches and limits in the stream
identity):
- **Models.** Opus `#high` as improver author (since 2026-12-11); Luna `#medium` executor in streams; Sol `#high` for
  selector, reflector, consolidator, probe writer and B1 root; Luna for sub-calls and the new roles.
- **B1.** Sol root with 5 turns and 16384 output tokens per reply. A cut-off reply is not run. The turn before the last
  warns, and the last turn assembles the answer. Failed sub-calls degrade a report only when the answer lacks a run or
  an edit.
- **Interventions.** Fixed leave-one-out ablations on every main-arm task whose selected tree differs from its parent:
  up to 4 components, largest change first, against two fresh replicates of the selected tree. Add-one contrasts
  follow when a winning bundle's components are redundant. Proven-harmful components are stripped before derivation.
  Intervention and re-execution runs are tagged by role and stay out of the executor bank and the fitness pools.
- **Learning signals.** Improver-lesson outcome association is base-relative (δ = 0.10). In probe dominance,
  entry-point tests are advisory, and selector views include every test's description.
- **Visibility (decision I).** `none` by default with probability 1 − ε. ε is 0.20 for blocks 1–3, annealed to 0.10 by
  block 6, never below 0.05, and the other arms share it 2:2:1. The default switches only on a significant win.
- **Blocks.** Three warm-up blocks of one wave (`parallel` tasks), then blocks of 2 × `parallel`.
- **Run environment (decision K).** Workspaces, the writable Maven repository and temporary files live on disk.
  Long streams run detached (`--detach`) and are monitored with `evoh runs`.
- **C11 (2026-12-18, §1h).** Hooks are on (`[mechanisms] c11_hooks`). They fire only when the tree delivers
  `policies/c11_hooks.json`, as the H0p start tree does (`[stream] start_tree = "h0p"`; the package default is `h0`).
  Main-arm editors get the program template and the kernel `run-program` service.
- **Disk (2026-12-18, §1h).** No task starts below 4 GiB free (`[runtime] min_free_disk_gb`). After each publication
  the stream removes its committed tasks' executor workspaces.

### 1a. Live L2 checks (2026-12-09)

Report: [`work/evoh-b/live-qual-20261209/README.md`](../../work/evoh-b/live-qual-20261209/README.md).

**Phase 6 (`evoh live-check c10`).** The accept, continuation and `invalid_delivery` paths ran on real Luna runs.

**Phase 8 (`evoh stream`).**
- **Block 1** (`gson-56283e3343`, k=1): both base runs failed, the selected candidate passed, and the derived
  tree `gen:1602b2634a5b6c7b` was re-executed 2/2, genericity-verified and promoted.
- **Block 2** (`gson-2bc8b5ea5b`, agg k=2): started from that parent. The six editor and composer candidates and
  the bought replicates all passed. The parent was credited, and LID condition (a) was measured against block 1's
  runs.
- **Cost:** $5.98 and $10.85; Opus authoring was 87% of spend.

**Defects found live, fixed with tests in `tests/test_live_findings.py`:**
1. **C10 test checks** are now judged against the start state's own failures, as T0 does. Gson's
   `EnumWithObfuscatedTest` fails on every start state, so `module_tests` could never pass.
2. **Strict genericity:** splitter spans that echo `evoh:task-fact` markers now match the facts the tag layer
   removed. The mismatch had sent block 2's clean tree to `research`; a live re-screen now verifies it.
3. **Security:** the seeded Copilot credential was left in kept gateway state, because only the P-track runner
   scrubbed it. All copies were scrubbed (no token remains anywhere), and the gateway service now scrubs on every
   stop, including after a failed start.

**Not exercised live:** C11 programs (no evolved tree carried one), the improver library (B2 wrote `NO_ENTRY`),
promotion candidates, and crash and resume (covered at L1).

### 1b. Lifecycle evaluation of C11 programs and the improver library (2026-12-10)

Report: [`work/evoh-b/live-lifecycle-20261210/README.md`](../../work/evoh-b/live-lifecycle-20261210/README.md).

- **C11:** `evoh live-check c11` ran the accepted, abstained, oracle-rejected and refused states live ($0.05). In
  natural use (12 stream tasks, `--seed-programs`) the seed program was called 48 times; 41 calls returned verified
  entry points and 7 abstained.
- **Forced versus B3-decided ablations** (paired streams, same seed): forced ablations produced the only
  intervention evidence (two `intervention-supported` rows, one harmful and one helpful component). B3 never bought
  an ablation: its trigger, B1's divergence count, was 0 in every live purchase context.
- **Improver library:** a targeted check (`evoh live-check improver-reflect`, then `evoh stream --seed-improver`)
  ran reflection, admission through the live consolidator, retrieval, exposure and citation by three Opus editors
  live. Application and outcome association are shown by replay on the live data (defect 11 below).
- **Archive:** derived trees were promoted and one was inherited as the next block's parent.
- **Defects fixed with tests** (`tests/test_live_findings.py` unless noted):
  1. the block-end gateway, idle for an hour, lost its plugin: block-end roles now start a gateway per commit, and
     a managed client restarts its server once when the plugin RPC is gone;
  2. a failing B2 reflection crashed its task: now recorded (`test_c11_improver_lifecycle.py`);
  3. genericity layer 3 dropped skill frontmatter `description:` lines: now redacted in place;
  4. splitter spans inside already-removed tagged facts were reported as unapplied: now recognized;
  5. the B2 reflector saw 500 characters of a diff: it now gets the whole diff (12,000-character bound);
  6. layer 3 dropped always-on skill trigger lines: now redacted in place (operator decision);
  7. model-written improver lessons were never retrieved: improver retrieval scores lesson metadata too;
  8. (knobs) `--max-ablation-components`, `--seed-improver`;
  9. a crash left seeded credentials in gateway state: the next stream owner scrubs them;
     `evoh scrub-credentials` for other directories;
  10. a crash undercounted interrupted sessions: they now count at least what their streaming log reported;
  11. editor citations (`applied-lesson: <id>`) were never detected because of trailing punctuation: fixed.

### 1c. Steps 1–9 of 2026-12-11

Decisions and plan: [`work/evoh-b/next-steps-20261211.md`](../../work/evoh-b/next-steps-20261211.md) (A–F adopted).

**Steps 1–6 (zero spend).**
- **Step 1.** A selection audit of the live pools
  ([`selection-audit-20261211.md`](../../work/evoh-b/selection-audit-20261211.md)) led to two changes: entry-point
  tests are advisory, and selector views get test descriptions.
- **Steps 2–5.** Fixed parallel ablations before derivation, with stripping of proven-harmful components and a bounded
  negative-credit penalty in parent selection (Decisions A, D). Base-relative improver association (C). Add-one
  contrasts (B).
- **Step 6.** `--from-state` continuations (F).
- **Reviews.** Two read-only reviews of Steps 1–6 found 16 defects, all fixed with tests
  (`tests/test_review_fixes_20261211.py`, `tests/test_review2_fixes_20261211.py`;
  [record](../../work/evoh-b/review-remediation-20261211.md)).

**Step 7: B1 v2 L3 on the 9 recorded analyses** (`evoh live-check b1-l3`, `core/b1_l3.py`).
- **Survey.** Live B1 roots were cut off at 4096 output tokens in 24 of 29 stream analyses, so only 5 answered.
- **Fix and follow-ups.** The root now has a larger reply limit and cut-off handling, logs its raw answer, and has the
  follow-ups listed under main-arm defaults above. Tests: `tests/test_b1_root_and_l3_20261211.py`,
  `tests/test_followups_20261211.py`.

| | First run ([record](../../work/evoh-b/b1-l3-20261211/README.md)) | After the follow-ups ([record](../../work/evoh-b/b1-l3-20261211-r2/README.md)) |
|---|---|---|
| Complete (gate: all 9) | 7 / 9 | **9 / 9** |
| Names the decisive difference (by reading) | 7 / 9 | 8 / 9 |
| Within $0.25 (gate: all 9) | 2 / 9, mean $0.278 | 5 / 9, mean $0.222, max $0.262 |
| Effect claims without intervention evidence | 0 | 0 |

**Step 8: Opus `#high` against `#xhigh`** (`evoh live-check opus-replay`, `core/opus_replay.py`;
[record](../../work/evoh-b/opus-replay-20261211/README.md), $5.28).
- **Design.** Six recorded `#xhigh` editor stages were replayed with one `#high` session each on the same mission and
  context. Both trees of each stage were rolled with Luna (2 runs each).
- **Result.** `#high` costs 0.45× per session ($0.83 against $1.83) and takes 0.44× the time. All 12 trees are valid,
  and outcomes tie on 5 of 6 pairs; the sixth differs by executor noise.
- **Decision.** `#high` became the default improver author. An older `#xhigh` stream resumes only with `--config` on
  a file holding `[models] improver_author = "github-copilot/claude-opus-5.5#xhigh"`, which reproduces its identity
  exactly.

**Step 9: a 2-block live check** (`gson-56283e3343`, then `gson-2bc8b5ea5b`;
[record](../../work/evoh-b/live-check-20261211/README.md), $10.95).
- **Interventions.** Leave-one-out ablations were inconclusive on redundant components. Add-one contrasts found 3
  positive, `intervention-supported` components.
- **Lessons.** B2 wrote the first lessons a stream wrote from its own evidence (3 candidates, 2 active lessons).
- **B1 and run roles.** All 4 B1 analyses answered, and run roles, the fresh reference and the cap log behaved as
  designed.
- **Not exercised:** stripping, base-relative association with an applied lesson, and executor-bank events (§5).

### 1d. A general harness (2026-12-14, zero spend)

Operator request: refresh this handoff; make the prototype a general, useful harness for day-to-day work with nothing
hardcoded for tasks, experiments or studies; implement TaskSpec stream tasks; follow the recommendations for decisions
I, K and L and the block size. The design record is Appendix E of the design doc.
- **Configuration.**
  - One layered resolver (`core/config.py` `load_config`): built-ins < package `evoh.toml` < `~/.config/evoh/evoh.toml`
    < the nearest `.evoh/evoh.toml` < `--config`; `--isolated-config` keeps only built-ins and `--config`.
  - New `[stream]`, `[paths]`, `[toolchain]`, `[profile]`, `[visibility]` and `[archive]` sections, and every
    `[allocation]` value is now applied.
  - Stream identity v4: `settings` and `settings_digest`, with flag or file origins kept as metadata.
  - `evoh config show`; `evoh config from-stream <stream> --out F` reproduces an older stream's settings.
  - This repository's research settings live in `work/evoh-b/evoh-research.toml`.
- **Task supply.**
  - Correction: the 52 P-track DEV groups were Maven bundles all along. The stream never reached them because its
    default directory held only the 7 pilot bundles.
  - `--tasks-dir` and `--manifest` are repeatable. Routing goes by manifest before any bundle file is read, and every
    skipped task is reported with its reason.
  - The research config reaches 69 DEV tasks in 59 groups. VEK tasks are skipped as `tool-unavailable` until
    `[toolchain] openjml_home` and `vek_m2_repo` are set.
- **TaskSpec stream tasks.**
  - Command tasks (`task.json`, `evoh.task/v1`) work in any language. VEK and frontier tasks run through a launcher
    seam (`core/task_adapters.py`).
  - Java-only mechanisms are recorded as not applicable for other languages.
  - `evoh task new|validate` and `evoh task manifest init|add` define tasks on your own repository.
  - A stream needs a Java toolchain only when one of its tasks does.
- **No hardcoding.**
  - Language profiles (`core/lang_profiles.py`, `policies/profiles/`) carry the Java and generic wording, hints and
    commands. No production prompt names Gson or a model.
  - Promoted improver lessons are filed under their repository. Under `java` they had been unreachable, which was a
    real bug.
  - Measurement harnesses read spec files (`work/evoh-b/<study>/spec.json`), and supply tools take the repository as
    a flag.
  - Logprof templates moved to `supply_data/gson/`, and the harness-cg RLM worker is vendored (MIT).
  - Daily models and seeded providers are configurable.
- **Decisions I, K and L, and the block size:** see the main-arm defaults above, design B-5, D-1 and §2.1, and the
  README.
  - Commands: `evoh stream --detach`, `evoh runs status|stop|list`, `evoh archive rescreen`.
  - Exit codes of `evoh stream`: 0 finished, 1 crash, 2 refused, 3 spend cap, 4 credentials.
- **Held-out exposure.** An exploration agent opened VAULT task `gson-fault-003d22c90f` before checking its split.
  It is recorded and flagged in `work/evoh-b/assignment/heldout-exposure.json`, and `ExposureLedger` refuses the group
  as VAULT. The extracted held-out bundles stay in place (operator decision).
- **Effects on existing streams.**
  - The infrastructure epoch changed, since the code changed.
  - The default block size changed (5 → 4, plus warm-up blocks).
  - Visibility and archive states carry new fields.
  - A recorded stream continues with `--from-state`, or resumes only with the code it ran and a pinned config.
  - The seed program `locate_entry_points` gained a Java guard, which changed its content hash.

### 1e. Connected experimental daily work (2026-12-16, zero provider spend)

Implemented [`improve-daily-plan.md`](../../improve-daily-plan.md). The contracts and accepted limits are in
[`DAILY_CONTRACT.md`](DAILY_CONTRACT.md); installation and operator workflows are in [`INSTALL.md`](INSTALL.md).

**Daily contracts:** outcome-bearing chronological transcripts, citable notes, scoped recovery grounding,
pending/active admission and revision supersession; durable session/event rehydration; serialized asynchronous
distillation, allowances for unknown/failed calls and a shared daily RLM/program cap; fail-closed redaction and
private exports; live capability/provenance reporting, opt-in programs, advisory C10 and reload; evidence-linked
subgoals and conservative test scopes; stronger C11 completeness/modifier/claim reporting; ownership-based
install/apply/stop/uninstall, including edits and git worktrees.

**Connected workflows:** git-identity repository memory and explicit personal memory; model drafts and
digest-bound operator confirmation; a durable per-user scheduler with foreground/quiet handling, per-kind caps
and real run guards; computed, bounded promotion recommendations with separate selection, retraction and rollback.
Session-task extraction checks actual start failure/final success, hides new tests and binds the frozen snapshots.
Stream imports/recommendations leave the source state byte-identical. Automatic block-end learning inside streams
is unchanged. Explicit recurring stream continuation uses fresh run directories/ledgers and pinned predecessor
state, with lineage and repeated-task reporting; missing predecessor state pauses instead of resetting learning.

**Task support:** declared Bubblewrap host mounts or digest-pinned container/services; setup followed by offline
checks; explicit dirty/untracked/submodule inclusion; enforced build-edit policy with an override; selectable
report/either deliverables and repeated-trial median metrics. New generic executor scopes infer Python/Node/Go/Rust
from public runners; resumed/imported recorded scopes remain pinned.

**Additional review counterexamples** became regression tests: opaque/symlinked credential snapshots, stale
operator reviews, enqueue-before-receipt crashes, interrupted apply ownership, shared worktree excludes, stale
profile/program caches, quiet-time/foreground mistakes, cross-store ID collisions and personal-budget reconstruction.

**Evidence:** 1,346 passing cases in the complete fast run; 554 passing cases in final slow-enabled daily
qualification (1 conditional container skip); 42 passing plugin tests and a clean typecheck. Real Git/Bubblewrap,
OpenCode/plugin/sidecar restart and production scheduler mock rehearsals are included. The full slow-run history,
rechecked failures, expected OpenJML timeout and overlapping follow-up checks are recorded in §7. No live model
usefulness, causal contribution or retained improvement is claimed.

**Limits:** the executor shell still has host authority; operator/model separation is a tool-exposure boundary,
not hostile-model OS isolation. Dollar estimates are not cross-repository atomic reservations. Real container
services need a functional host runtime and explicit pinned images; unavailable-runtime tests skip. OpenCode owns
its independent role-session store. Representative daily-work qualification against unchanged OpenCode remains
future work; do not call this production-ready.

> **Correction (review of 2026-12-16).** A later review found that this tranche did change stream-lane behaviour.
> - **C10:** quiet Maven passes became inconclusive, so clean modules could not satisfy C10.
> - **C11:** the oracle rejected the seed program's own output.
> - **Deliverables:** diffs included `.evoh/` and `.opencode/` writes.
>
> It also had one Critical and fourteen High defects. All are fixed in §1f; the counts above describe the code
> before that remediation.

### 1f. Remediation of the daily-work tranche (2026-12-16, zero provider spend)

**Scope.** A five-part read-only review of §1e found:
- **1 Critical** defect: scheduled jobs imported a repository's own `core` package;
- **5 stream-lane changes**;
- **14 High** findings;
- about 45 Medium and Low findings.

The findings, operator decisions, fixes and package ownership are in
[`improve-daily-fixes.md`](../../improve-daily-fixes.md). Eight packages were implemented in parallel; their results
are below. The contract is rewritten in [`DAILY_CONTRACT.md`](DAILY_CONTRACT.md), operator documentation in
[`INSTALL.md`](INSTALL.md), and the design record is Appendix G of the design doc.

**Operator decisions:**
- **Maven and Gradle passes:**
  - quiet passes are counted from fresh XML reports written during the command;
  - otherwise exit 0 passes only for fully understood, unnarrowed commands;
  - commands keep `-q`.
- **C11 oracle:** follows the program (public and protected direct members). `complete` is a separate claim.
- **Harness gate:** graded evidence. `insufficient` selects only with an acknowledgement; `inferior` and `none` are
  refused.
- **Repository authority:** a repository can only lower caps and budgets, and only tighten recommendation limits.
- **Shell:** deny rules for EvoH commands that grant authority, plus terminal-only confirmations.
- **Identity:** the repository-identity scheme was replaced, since it had no live data.

**Stream lane (parity with HEAD `f2d3efb`):**
- 319 of 319 recorded traces give the same C10 decision with the default policy.
- The 3 recorded `c10.json` runs (5 stages) reproduce exactly.
- 7 of 586 recorded commands classify differently, all deliberately: 2 from the `#` fix, 5 from the timeout fix.
- The 12-16 changes to C10 and C11 are reverted.

Deliberate stream-lane changes, listed in design doc Appendix G:
- environment overrides, `.mvn` config edits and runners outside the workspace remove trust;
- fresh reports decide test counts;
- the seed program lists direct members only (content hash `e675758a18cb4334`);
- abstentions are left out of program reliability;
- deliverable diffs exclude `.evoh/` and `.opencode/`, count repository `scripts/` changes, and relocate colliding
  harness scripts to `.evoh/scripts/`;
- command-task setup failures grade as unknown;
- every EvoH Python child starts with `python -P`;
- `archive promote-daily` needs a computed `non_inferior` gate record.

**Daily lane by package:**

| Package | Main changes |
|---|---|
| P1 Learning | Cue matching within a session; grounded cross-session updates keep the owner's provenance and record `contradiction`; pending never updates active; untruncated evidence ledger; up to 6 lessons per revision; unmentioned lessons kept; operator selections protected; stable content hash; cross-process `distill.lock`; superseded passes do not ground |
| P2 Runtime | Per-session journal persistence (observe 891 → 37 ms, first render 1,325 → 35 ms on 10,000 files); handshake retry after a 60 s degraded window, refusals counted; protocol 3 negotiated both ways; per-session reload; unload captures only active sessions; saved tool output limited to the session's own files; tool call times sent for report counting |
| P3 Safety | Field-level redaction that keeps structural evidence; symlink-safe RLM loader; 37 edit and 60 shell deny rules (also as policies); lower-only repository caps and `evoh daily caps`; `AGENTS.md` released instead of trapped; moved-checkout and edited-entry uninstall handling; `--print-config` |
| P4 Honest state | Report-based quiet passes; `#`, environment-prefix, Go, outside-workspace, deselected and timeout fixes; `node --test`; C11 oracle aligned; deliverable exclusions; abstentions out of reliability |
| P5 Dispatch and scheduler | `-P` launches confined to job directories (C1); git-built snapshots with acknowledged warnings; canonical snapshot digests; eligible-job ordering, `cancel`, user-level budgets; idle-as-foreground; restart supervisor; run-time draft and bundle re-verification; patch review with digest, base commit and apply check |
| P6 Memory | Remote-based identity that never raises on read; constant-cost retrieval (500 lessons: 9.5–12.4 s → 0.09–0.18 s); fork separation; `caveat` branch policy with squash-merge detection; `evoh daily memory status|reconcile|rollback`; reset deletes migrated copies |
| P7 Recommendations | Graded gate with sensitivity control and receipts; session tasks bound to the passing-check state, with a failure-summary brief and validation in the scheduler; lock released during evaluation; prepare-before-strip harness switching; `evoh recommend personal` |
| P8 Task environments | Mount walking and home allowlist; setup once on the start state with a read-only layer; `slirp4netns` setup network where available; infrastructure errors not scored as 0; grading directories reset; score file channel and `metric:wall_time`; tracked sensitive files only warn |

The coordinator also restricted repository `[recommendations]` layers: replay enablement, models and pools come only
from user-level config, and the gate can only be tightened (`tests/test_fix_config_layers.py`).

**Evidence:** see §7 (2026-12-16, after the remediation). No live model usefulness, causal contribution or retained
improvement is claimed.

**Limits added:**
- shell deny rules match command text only;
- setup network isolation needs `/dev/net/tun`, which this host lacks, so setup shares the host network with a
  warning;
- strict gates mostly end `insufficient`, and a gate costs tasks × trials × 3 replays (superseded by §1g);
- the real container test skips here, because the podman service cannot see the sandbox's scratch directory.

### 1g. Harness gate redesign (2026-12-16, zero provider spend)

**Why.** The operator asked whether the harness gates should change, and how the prototype compares with
EvoHarness-RL, Harness2 and harness-cg. The analysis and decisions are in
[`improve-gate-plan.md`](../../improve-gate-plan.md); design doc Appendix H has the comparison.

**Findings:**
- **None of the reference projects has a promotion gate.**
- **The 12-16 gate was miscalibrated.**
  - A tie-counting sign test made the margin inert (effective margin about 0.15).
  - It almost never passed: 1–15% at 12 tasks.
  - It could be re-run until it passed.
  - Its sensitivity control cost a third of all replays without protecting against false passes.

**New design:**
- **Statistic:** an exact one-sided sign-flip permutation test on per-task mean differences, margin 0.05. It is
  checked against brute-force enumeration.
- **Size:** 3 trials per arm, with looks at 12, 20 and 30 tasks and O'Brien–Fleming-type alpha spending
  (0.0019, 0.0144, 0.0336).
- **Evidence:** it accumulates, is resumable and immutable once final, with HMAC receipts.
- **Pool and cache:** a shared baseline-replay cache, and a seeded pool stratified by repository with exposure rows.
- **Levels:** `none`, `continuing`/`insufficient`, `non_inferior`, `inferior`. Harm can be called at any look.
- **Control:** a computed MDE and a cached pool qualification replace the per-gate control arm.
- **Two models:**
  - the gate decides under Luna `#medium`;
  - certified candidates get a 20-task insight under the daily model (`insight_model`, for example Sol 6.1 `#high`),
    shown as data only;
  - a seeded 1 in 5 of uncertified candidates also get one;
  - all pairs feed `evoh recommend transfer`.
- **Selection:** acknowledgements are recorded. `promote-daily` binds the archive's daily champion as baseline and
  accepts only a final `non_inferior`.
- **Other changes:**
  - the replay timeout is 900 s;
  - repository tightening is clamped, so it can no longer crash the gate;
  - `evoh gate evaluate --preview-only` shows the planned replays and expected cost.

**Simulated quality** (4,000 reps, 30 tasks, the implementation's pools):

| True change | Outcome | Rate |
|---|---|---:|
| Mid pool, −0.05 (the boundary) | `non_inferior` | 4.0% |
| −0.15 | `non_inferior` | ≤ 0.15% |
| Mixed pool, +0.2 | `non_inferior` | 97.3% |
| Mixed pool, +0.1 | `non_inferior` | 71% |
| Mixed pool, 0 | `non_inferior` | 18% |
| −0.3 | `inferior` | 94.7–96.8% |

**Expected cost:**
- the Luna gate: $1.4–2.1;
- an insight: $8–12, or $4–6 with a cached baseline;
- **about $6–8 per candidate in a mixed stream.**

The per-run costs come from 210 recorded Luna runs; the Sol figures are estimates.

**Unchanged:** stream-internal gates. Their error rates are documented in Appendix H for a later experiment.

### 1h. Pre-Stage-B round: making Condition 2 testable (2026-12-18, zero provider spend)

**Context.** After §1g, the LID evaluation of evoh-b built its Phase 0a (`evoh eval`, `evoh pool`, the four seed
programs, the LID v2 analysis; 2026-12-17) and ran Stage A ($70.22).
[`work/evoh-b/lid-eval/README.md`](../../work/evoh-b/lid-eval/README.md) records both. The Stage A
[checkpoint](../../work/evoh-b/lid-eval/checkpoint.md) failed go criterion 3. Programs made about 0.3 model sub-calls per
run, and no editor wrote or edited a program. So the evaluation could not test Condition 2 (sub-calls stay reliable on
new tasks). This round makes it testable. Plan and decisions:
[`pre-stage-b-plan.md`](../../work/evoh-b/lid-eval/pre-stage-b-plan.md). Design record: Appendix I of the design doc.
Pre-registration: [`protocol/preregistration.md`](../../work/evoh-b/lid-eval/protocol/preregistration.md), rewritten.

**What changed, where, and how to switch it**

| Change | Where | Switch |
|---|---|---|
| Semantic sub-tasks. Triage: one fault-site sub-call per failing test (at most 12 per call) over at most 8 ranked candidates (frames, failing-line calls, test-body calls, one filtered hop; the rule baseline is the first), and defects grouped from the answers. Locate: one same-change sub-call per related entry point (at most 4). Decode: fields and pointer are separate claims. | `policies/programs/*/`, `core/programs.py` (`fault_site_candidates`, oracles, `SUBCALL_LINK_RULES`) | Program args `use_lm`, `same_change` |
| The `failing_tests` context source: the failing test methods a log names, read by the kernel from the run workspace's test roots only | `core/programs.py` (`failing_tests_context`, `ProgramRuntime`) | `Context sources: java_main+failing_tests` in `PROGRAM.md` |
| Semantic check rows: `semantic: true`, no verdict, private fields kept in the program record only | `core/programs.py` | — |
| Harness-driven hooks: `policies/c11_hooks.json` (`evoh.c11_hooks/v1`) is a C11 tree component of H0p. Triggers `test_command_failed` (seed: triage, 3 per run; only failures new since the start state are shown) and `finish_requested` (not in the seed since 2026-12-19; only with `c10_active`). One capped block after the history (C12 section `hooks`). Program records carry `invoked_by`. | `core/c11_hooks.py`, `core/sidecar.py` (`session.hooks`), `core/launcher.py` (envelope, `c10_active`), `core/evo_runner.py`, `core/call_budget.py`, `plugin/src/features.ts` | `[mechanisms] c11_hooks`, `evoh stream --off c11_hooks`, evaluation arm `hooks: false` (`h0p-nohooks`), `"enabled": false` per hook in the tree |
| Editor program authoring: `context/templates/` (template and guide), a kernel `run-program` service (20 sub-calls per session from one $0.50 ledger envelope; a sub-call needs $0.25 of headroom), `telemetry/programs.md` (runtime-oracle counters only), program writing as an explicit editor option | `core/editor_sandbox.py` (`EditorProgramService`, `EDITOR_PROGRAM_SUBCALL_CAP`), `core/improver_adapter.py`, `core/evo_runner.py`, `core/prompts_v2.py`, `policies/templates/`, `plugin/src/editor-shell.ts` | On for main-arm authoring sessions when `c11_programs` is on; `run-program --offline` |
| `gscreen/v3`: the archive screens program files and the hooks policy on their delta against the parent tree (else the seed); a hit rejects the candidate | `core/archive.py` (`_delta_bases`, `protected_delta_hits`) | — |
| Disk guard: a free-disk preflight before every dispatch (streams, evaluations, probes). A stop below the floor exits 5 and resumes once space is free. A stream writes `DISK_LOW.json` and, after each publication, removes its committed tasks' workspaces (`blocks/<block>/workspace_prune.jsonl`). | `core/block_stream.py`, `core/frozen_eval.py`, `core/lid_probe.py`, `core/runs.py`, `core/config.py` | `[runtime] min_free_disk_gb` (default 4, 0 off; outside identities and digests), `EVOH_KEEP_STREAM_WORKSPACES=1` |
| Probe mode (C2-P, the primary Condition-2 measurement): programs run by the kernel on fixed inputs from every task | `core/lid_probe.py`, `core/eval_cli.py` | `evoh eval probe spec`, `evoh eval probe run` |
| Arms and coverage: `h0p` is programs plus hooks; new arm `h0p-nohooks`; preset `dev-reference-v2`; rows record `invoked_by`, `program_calls_executor`, `program_calls_hook` | `core/frozen_eval.py` | `evoh eval spec --arms dev-reference-v2` |
| Analysis: private, content-free semantic labels; rule baselines; CG-M; LID coverage; LID-1 gate then Holm; the Stage A′ checkpoint | `core/lid_label.py`, `core/lid_probe_analysis.py`, `core/lid_eval_analysis.py`, `core/lid_eval_cli.py` | `evoh lid-eval label`, `evoh lid-eval checkpoint --probe --labels` |
| Fixes: `evoh pool compose` validates with the configured toolchain; the daily ledger's clock is injectable (`RepoData(clock=)`), so the daily tests survive UTC midnight | `core/heldout_pool.py`, `core/compositional_tasks.py`, `core/pool_cli.py`, `core/daily.py` | — |
| Defaults: `gemini-4-neon` replaces Kimi K3 (retired on Copilot) as `reviewer` and in the judge panel | `core/config.py`, `evoh.toml` | `[models]` |

**Effects on streams.** The harness digest changed, so streams run on a new infrastructure epoch. S1, S2 and F restart
in Stage B, and Stage A's streams are pilot evidence. The probe, label and analysis modules are outside the harness
digest (`infra_identity.HARNESS_DIGEST_EXCLUDED`), so a fix there does not end a stream's epoch. `c11_hooks` at its
default (on) stays out of the identity mechanism map (`config.LATE_MECHANISM_DEFAULTS`), so older stream identities
reproduce. `min_free_disk_gb` is outside every identity and digest, so an operator may change it on a resume.

**Tests** (new files; scripted sub-model replies, zero spend):
- `tests/test_q1_semantic_programs.py` (19): the semantic sub-calls, candidates, linking and private rows.
- `tests/test_q2a_program_hooks.py` (32): policy validation, triggers, caps across restarts, placement, the C10 rule,
  records and coverage.
- `tests/test_q2b_program_authoring_disk.py` (31): template, `run-program` service and containment, editor telemetry,
  a mock stream in which an editor writes a program, the disk preflight and pruning.
- `tests/test_lid_probe.py` (25), `tests/test_lid_eval_probe.py` (9), `tests/test_lid_eval_label.py` (12),
  `tests/test_lid_eval_integration.py` (1): probe custody, determinism and label isolation, labels, estimators.
- `plugin/tests/hooks.test.ts` (8), plus changes to existing test files (`git status`).

The counts are test functions, not a suite result. Work item 6 of the plan runs the fast, slow and plugin suites and
records the results.

**Known limits and open issues**
- **Hook calls share the program dollar cap.** A hook's sub-calls count against the session's `program_cap_usd`
  (default $0.25) together with the executor's own program calls. The launcher enlarges the sub-call envelope for
  hooks, but not this dollar cap.
- **Caps are per run.** `max_per_run` resets for every run of a task: base runs, candidates, replicates, ablations and
  re-executions.
- **Hooks are off in the daily lane.** They run only in controlled runs (forced settings).
- **The finish hook is not in H0p (2026-12-19).** It needs a C10 policy, which H0p does not deliver, and it never fired;
  the seed hooks policy now holds only the triage hook, which shows only failures new since the start state. Editors
  may add the finish hook together with a C10 policy. `locate_entry_points` shows the executor only kernel-checked
  fields (no same-change flag, no completeness claim); the same-change sub-calls still run for measurement.
- **Constructor faults are rarely listed.** Constructors are not fault-site candidates (deliberate). A constructor
  fault counts against both the sub-model and the rule baseline. On DEV start-state records the list holds the true
  site for 69 of 112 records.
- **The probe locate cap binds.** `locate_entry_points` asks at most 4 same-change sub-calls (`max_sub_calls`). For
  targets with more related entry points, the rest go to `same_change_omitted` and get no question.
- **Live check (Stage A′4, 2026-12-19).** Hooks fired live (6 hook-invoked triage calls, 7 sub-calls, oracle 6/6), and
  the editor program service ran in three editor sessions, but no editor wrote or edited a program.
- **LID-2 power design.** Chosen by the pre-registered rule at the Stage A′ checkpoint: S2-40 with weighted Holm;
  joint LID-2 power 0.175, so LID-2 is expected to end inconclusive unless effects are small.

**Next.** Stage A′ is done ($14.62; `work/evoh-b/lid-eval/checkpoint-a-prime.md`). Waiting for the operator: the
probe-only panel build (about $8–9 with probing), the freeze with the refit thresholds, then Stage B on epoch
`epoch:1b355298b11393c0` (code under the epoch unchanged).

## 2. Remediation of the implementation review

| # | Finding | Change | Evidence |
|---|---|---|---|
| 1 | Candidate code ran outside the sandbox | `core/kernel_sandbox.py`: every kernel-run Maven, `java`, `javac`, `javap`, `jdeps`, `jfr`, SpotBugs, JBMC, OpenJML and candidate `git apply` runs in Bubblewrap (no network, clean environment, read-only root, own PID namespace, limits over the process tree); a missing `bwrap` fails closed. Host `git` on the executor workspace runs with a sanitized `.git` and no configured commands. The RLM runtimes refuse `use_bwrap=False`. Sandbox mode is part of the infrastructure identity | `tests/test_r1_containment.py`: planted attacks (read a host secret, read the hidden answer, connect to a host listener, write outside) fail on every launcher path, with control runs showing they succeed unsandboxed; 18 entry points fail closed; fork bomb, CPU, memory and timeout limits; planted `.git/config` commands never run |
| 2 | C10 read its policy from the executor-writable workspace | The policy is frozen from the validated tree before the run; the delivered file is never read back; `.evoh/*` edits are denied to the executor | `test_b_wave2_integration.py` (delete and rewrite the delivered policy: no effect) |
| 3 | P20 broke for crashes inside commit operations | Immutable state versions (`state/vNNNN`, `state/CURRENT`): copy, apply, flush, rename, then atomically switch CURRENT; recovery deletes or rolls forward; bank/library writes are crash-safe on their own; one writer per stream (`stream.lock`) | `test_p20_crash_at_every_persistence_boundary…` (a crash at each of the commit's writes, renames and appends, then resume, equals the uninterrupted reference); `test_published_versions_are_immutable…`; R3/R5 crash tests; TLA+ model `formal/StreamCommit.tla` |
| 4 | Resume could skip new tasks and report success | `stream.json` fixes the stream identity and block membership; any other request is refused before anything runs; `--append` adds new blocks; a failed or spend-capped block stays uncommitted (`--close-partial` is the explicit operator action) | `test_resume_refuses_a_changed_task_list_and_append_adds_new_blocks`, `test_spend_cap_keeps_staged_evidence…` |
| 5 | Budget and cost attribution gaps | One fsynced ledger journal per stream, reloaded on resume (in-flight calls become UNKNOWN at their reserved bound); configured caps (`[budget.stream]`); per-task attribution of role calls; output limits reach the provider request; sidecar sub-call costs are journaled and unknown costs stay unknown | `tests/test_r3r5_accounting_retrieval.py` (including requests seen by a mock provider behind real OpenCode) |
| 6 | C9/C12 schema mismatch | One validator each, used by the tree validator, the archive and the runtime loaders; invalid documents are rejected whole | `tests/test_r4_schemas_b3_p16.py` (property tests: valid exactly when the runtime accepts it, with exactly its values) |
| 7 | k=2 plus refinement reused candidate identities | Refinement labels are namespaced (`r<t>inv`, `r<t>dom`, `r<t>c`) | `test_agg_k2_with_refinement_keeps_every_candidate_identity_and_artifact` |
| 8 | B3 logged probabilities for actions not executed | Widths are sampled over the allowed widths only; the continuation decision is always executed; logged mode executes the behaviour action and records the learned recommendation separately; P16 checks propensity = probability of the executed action and the executed width | `test_r4…` (empirical frequencies over 4000 seeds), conformance |
| 9 | Visibility unit and reward | One decision per task. Every run keeps its own diagnostic row (T0, graded quality, cost). The learner gets one task-level row from the base runs, so tasks are weighted equally (see follow-up clarification 3). Missing labels are excluded; C_norm uses the measured stock cost; C9 priors apply; design §B-5 revised | conformance coupling test, `test_visibility_learns_one_task_level_observation…`, e2e |
| 10 | The bank was not the executor's retrieval | The sidecar retrieves through `retrieve_two_phase` on a read-only view of the block's version | `test_r3r5…` (retrieval order equals the bank's; the bank directory is byte-identical after a session) |
| 11 | Promotion broken end to end | Run pointers are registered; promotion goes to the per-repository improver scope and is found by later feature-query retrieval | `test_coupling_8…`, `test_r3r5…` |
| 12 | The CLI bypassed adaptive B1 and bounded B2 | Live runs use adaptive B1 through a per-task role gateway, B2 `reflect_on_task`, the Sol consolidator and Luna deduplicator at block end, a bounded improver library (24 active) | `tests/test_r_production_wiring.py` (the real CLI, recording what it builds) |
| 13 | Off switches and identities not authoritative | Off switches change the executor settings (no lesson arm and no exec store without the bank; `c12: false` reaches the sidecar); the infrastructure epoch digests the OpenCode binary, plugin, roles, JDK/Maven, assessment protocol and sandbox | `test_r_production_wiring.py`, `test_live_cli_composes_the_production_components` |

Remaining conformance gaps from that review:
- **Faithful width:** `--faithful-k 1|2` and `--faithful-schedule agg|seq`.
- **B3 purchases:** extra replicates are executed (added as candidates, never replacing one); PIT and
  candidate-conditioned tests are refused until they can be executed.
- **Program reliability and LID:** reliability is aggregated per program hash at commit. LID is three-valued:
  it is unavailable when an input is missing, never false by default (see §3).
- **Daily gate evidence:** bound to a `tree_id` and optional `config_digest`. On a stream, operator actions
  publish their own state version.
- **TaskSpec stream tasks:** done on 2026-12-14 (§1d).

## 3. Remediation of the follow-up review

| # | Finding | Change | Evidence (`tests/…`) |
|---|---|---|---|
| 1 | Ledger recovered before stream ownership; writer re-entrancy | The CLI takes the stream lock, then opens the ledger, and holds both for the whole run. The ledger journal has its own exclusive `flock`. The writer lock is re-entrant only for its owning thread | `test_h_stream_hardening.py::test_a_second_cli_invocation…` (journal byte-identical), `::test_writer_lock_is_owned_by_one_thread`, `test_h2_budget_broker.py` (second opener, other process) |
| 2 | Budget not covering every dispatch | Each executor run reserves a sub-call envelope from the stream ledger before it starts; the sidecar admits every program, RLM or distill call against it before dispatch and settles it from its journal. Program calls reserve the provider limit (≥ 2048) separately from the accepted-answer length. The spend guard charges an allowance for every dispatched call without a reported cost and an open envelope's dollar cap. Role gateways and block-end calls check the guard before dispatch | `test_h2_budget_broker.py` (including real OpenCode: exactly the envelope's 3 calls reach the provider), `test_h_stream_hardening.py::test_commit_time_model_calls_consult_the_spend_guard` |
| 3 | Costs counted twice | C10 continuations settle differences from the previous episode's totals (review numbers: $0.25 and 2 requests, previously $0.35 and 3). Test-writing cost and settled envelope dollars are counted once; breakdowns are kept | `test_h2_budget_broker.py`, `test_h_stream_hardening.py::test_test_writing_cost_is_counted_once` |
| 4 | C11 oracle not gating output | `ProgramResult.accepted`; an oracle rejection reaches the executor as an abstention listing the rejected pointers; reliability counts it as a failure | `test_h2_budget_broker.py` (`Missing.java:1`) |
| 5 | Append after a short block broke resume | Resume is checked against the stored membership (no re-chunking) | `test_h_stream_hardening.py::test_full_list_resume_after_a_short_block_append_is_accepted`; TLA+ NC1a |
| 6 | Task identity not bound to contents | Task records bind a bundle content digest (metadata, briefs, start state, hidden tests), band and failure class, checked again at task start. The infrastructure epoch also digests the Python harness and records the executor model as it runs | `::test_changed_task_bytes…`, `::test_a_harness_code_change…`, `test_r_production_wiring.py` |
| 7 | Capped retry overwrote audit artifacts | Each attempt has its own `attempt-N` directory, workspaces and run ids; a spend-capped task stages its partial outcome | `::test_a_capped_retry_keeps_the_earlier_attempts_artifacts_byte_for_byte` |
| 8 | Missing ablation labels became 0 | Optional outcomes through re-execution, ablations, archive credit and H0 references; too few valid replicates make an intervention inconclusive and block promotion | `test_h5_missing_and_feedback.py`, `::test_missing_ablation_outcomes_never_become…` (production runner) |
| 9 | Paid commit decisions repeated after a crash | A durable decision journal (`blocks/<b>/decisions.jsonl`) keyed by role, stream identity and exact inputs; a retried commit replays it, so the published state depends only on staged evidence and journaled decisions | `::test_a_crashed_commit_replays_journaled…` (nondeterministic model fakes, a crash at every write, each result equal to a replay-only reference); TLA+ `DecisionReplay`, `DecisionsBoughtOnce` |
| — | LID → B3 constant false | Three-valued LID from observable inputs: the run's T0 result against neighbours' T0 results (successful neighbours chosen by committed DEV labels), and its own program oracle checks. B3 encodes "unavailable" as a separate indicator | `test_h5…` |
| — | Improver-lesson channels | Editors cite applied lessons (`applied-lesson: <id>`). Commits record an exposure per shown stage, plus application and outcome association for a cited lesson whose candidate's label settled | conformance `test_couplings_1_to_4…`, `::test_improver_channel_events…` |
| — | C9 state placement | A fixed kernel setting (`tail`); a C9 file that sets it is rejected (operator decision) | `test_h5…`, `test_r4…` |
| — | C11 sub-call models | Program, RLM and distill models come from the stream's role map through forced settings | `test_r_production_wiring.py`, `test_h2_budget_broker.py` |

**Formal model (`formal/`, TLC).**
- The main safety model passes: 11.8 M distinct states, depth 93, on the protocol as implemented, including
  operator versions, appends with a short block, crashes and power loss, and journaled decisions.
- The liveness model passes under fairness.
- Ten negative controls each produce a counterexample, and all 20 vacuity probes are reached.
- Model findings F1–F3, all fixed in `core/block_stream.py` with regression tests:
  - **F1:** recovery rolled forward only one version;
  - **F2:** the journal's directory entries were not flushed;
  - **F3:** a torn journal tail made the next decision unreadable.
- Not modelled: the budget ledger and stochastic task execution. Apply is abstracted to one evidence item per task.

Operator decisions, recorded in the design's Appendices B and C:
- **After `review_a.md`:**
  - rlimit + watchdog is an accepted, labelled fallback where cgroups are unavailable;
  - the executor's own OpenCode shell stays on the host (accepted residual risk);
  - genericity is screened strictly; anything not verified goes to `research` pending review;
  - logged B3 executes the behaviour action.
- **After the follow-up review:**
  - recovered commits reuse journaled decisions;
  - durability beyond published state is best-effort;
  - visibility learns one row per task from base runs (revisable after evaluation);
  - state placement is fixed.

## 4. Couplings and properties: where each is tested

| Coupling / property | Implementation | Test |
|---|---|---|
| 1 Fitness drives selection | `recursion_v2._select` + `evo_runner._Fitness` | conformance `test_couplings_1_to_4…`; e2e |
| 2 Derivation, strict genericity | `archive.derive_generic_candidate`, `genericity_verdict` | conformance; `test_r4…`; e2e |
| 3 Inheritance (next block only) | commit step 2 + `archive.select_parent` on the block's version | conformance (snapshots), e2e |
| 4 Parent value from base runs | commit step 4 `credit_parent_outcome` | conformance; e2e |
| 5 B1 feeds the loop | `evo_runner._B1` (adaptive in live runs) → editor analysis, B3 features | conformance B3 test, recursion tests |
| 6 Editors shape the executor | C9–C12 under `.evoh/`; C10 frozen from the tree | e2e (real continuation), `test_b_wave2_integration.py` |
| 7 Telemetry flows back | LID from committed blocks; program reliability per hash | conformance (LID pool sizes per block) |
| 8 Promotion | commit step 4 → `promote_to_improver_library` (per repository) | `test_coupling_8…`, `test_r3r5…` |
| 9 Visibility learning | commit step 5, one task-level row from base runs, propensity required | conformance `test_coupling_9…`, `test_h_stream_hardening.py` |
| Improver-lesson channels | `improver_channel_events` → commit step 3 | conformance `test_couplings_1_to_4…` |
| 10 Fitness recalibration | commit step 5, frozen per block | conformance `test_coupling_10…` |
| B2 reflection → improver library → next block's editors | `EvoTaskRunner._improver_candidates` (`reflect_on_task`), commit step 3 | conformance `test_couplings_1_to_4…` |
| P16 propensities | every randomized decision staged; executed action and width checked | conformance, `test_r4…`, e2e |
| P18 fitness DEV-only, frozen per block | `default_fitness_refit` | conformance |
| P19 lineage | commit summary `p19` | conformance, e2e |
| P20 exactly-once publication; decision replay | immutable versions, `core/durable.py`, decision journal, `formal/` | conformance and hardening fault injection, `test_phase8…`, TLA+ |
| Fixed ablations, add-one contrasts, stripping, negative credit | `evo_runner._ablations`, `b1_analyzer.plan_*`, `archive.strip_harmful_components` | `test_next_steps_20261211.py`, `test_review_fixes_20261211.py`, `test_review2_fixes_20261211.py` |
| Run roles (intervention and re-execution runs out of the bank and fitness pools) | `evo_runner._registry_rows`, `fitness.build_selection_pools`, `block_stream.default_fitness_refit` | `test_review2_fixes_20261211.py` |
| Continued streams (`--from-state`), repeated source tasks | `block_stream._init_v0`, `learning_task_key` | `test_next_steps_20261211.py`, `test_review2_fixes_20261211.py`, `test_b_stream_cli.py` |
| B1 root limits, cut-off handling, recovered sub-call errors | `b1_analyzer.AdaptiveRLMAnalyzer`, `pilot.make_adaptive_analyzer` | `test_b1_root_and_l3_20261211.py`, `test_followups_20261211.py` |

## 5. Known gaps and deviations

**Built, but not yet confirmed live**
- **Stripping and negative credit.** Nothing has been proven harmful since the default flow changed; the only
  harmful component was proven by a forced ablation on 2026-12-10 (`gson-c616243d1d`).
- **Base-relative improver association.** Step 9's editors were shown a lesson and correctly declined it, so no
  application was scored. The association is verified by replay on the recorded `gson-b8bc58254c` run.
- **Executor experience bank.** No executor lesson was distilled in Step 9, so there were no bank events, no promotion
  candidates and nothing for the intervention-run exclusion to exclude.
- **C11 evolution.** Editors have never written a program live; inherited and editor-written programs are covered at
  L1. Editor program authoring (template, kernel `run-program`, explicit option) is built (§1h); Stage A′4 is its
  first live check.
- **Crash and resume** are covered at L1 only (fault injection and TLA+).
- **Selection changes from the Step 1 audit** ran live in Step 9, but neither block reached the audited failure cases
  (an inverted entry-point test, an ambiguous brief).

**Measured shortfalls**
- **B1 cost.** 4 of 9 analyses cost $0.251–0.262 against the $0.25 target. The partial-fix difference on `56283e3343`
  (sol) was missed in both runs, and "names the decisive difference" is checked by a term screen plus reading, with no
  judge.
- **Fitness v2.** No advisory feature met the admission rule offline (`work/evoh-b/fitness/`), so the Sol selector
  decides among the gated, non-dominated candidates.

**Not implemented**
- **Transfer panel** (D-3), off during qualification by design.
- **Re-validation after an epoch change** (decision L). A re-screened entry from another infrastructure epoch needs 2
  fresh re-executions, but nothing schedules them yet, so such entries return to `research` as `below_threshold`. A
  re-screen whose splitter call fails is not retried until the next screen-version bump; `evoh archive rescreen
  --tree-id` forces one.
- **Generic tasks** have no candidate-independent tests or probes, no Java change model and no Maven editor commands.
  That is by design; the generic path is basic.
- **B3 purchases.** PIT and candidate-conditioned tests are refused until they can be executed.

The four seed programs (decision H) exist since 2026-12-17 and form the H0p start tree with the hooks policy (§1h).

**Accepted deviations and open debt**
- **Process cleanup.** Gateways die with the stream (`PR_SET_PDEATHSIG`). Maven and executor subprocesses do not:
  under the supervisor they get the process-group signal, and a stream stopped on its own waits for them.
- **Executor shell on the host.** The executor's own OpenCode shell runs on the host in an isolated workspace
  outside the repository (accepted residual risk). Everything the kernel builds or runs from that workspace
  is sandboxed.
- **cgroups unavailable here.** `systemd-run --user` has no bus on this host, so kernel sandboxes use rlimits
  plus a process-tree watchdog (`rlimit-watchdog`, recorded in every infrastructure identity). The cgroup
  path is written but untested on this host.
- **Strict genericity sends many live candidates to `research`.** That is intended until P15 is measured
  better; `evoh archive list|restore --genericity-review` is the operator path.
- **Not sandboxed:**
  - task-supply-time tools on trusted, operator-authored inputs (logprof template workloads, mining and RAF
    git on upstream trees);
  - harness-side parsing of sandbox output, which does not follow links.
- **Program sub-call output floor.** Program sub-calls reserve and send at least 2048 output tokens, because
  reasoning tokens count toward that limit. The program's own answer bound is still enforced.
- **Best-effort durability** (operator decision): staging, snapshots and raw trajectories are written
  atomically but not flushed individually. A power loss can force re-runs, but never corrupts published state.
- **Sidecar envelope:** wall time is bounded by per-call timeouts, not enforced as a sub-budget. A call whose
  completion row is lost is settled as orphaned: unknown cost, charged its limit (errs high).
- **`GatewaySubCallBridge`** settles an estimate when it runs with a custom handler; the program and RLM paths
  avoid this with `ReportedUsageLedger`.
- **T0 grading integrity** (open debt, separate from containment): within one assessment, candidate-influenced
  build state and reports are reused across compile, test and rerun.
- **JML1 frontier candidate:** its feasibility proof exceeds the recorded 120 s per-method budget on this
  host (expected failure; recorded as a disagreement).
- **Daily-lane limits (§1f):**
  - **Shell deny rules** match command text, so a disguised command gets through.
  - **Operator authority** rests on the separation between operator and model, not on OS authentication against a
    same-user host shell.
  - **Setup network isolation** falls back to the host network on hosts without `/dev/net/tun` (this one).
  - **The scheduler supervisor** is a user process, not a system service: it does not survive a reboot or logout.
  - **Report counting:** quiet Maven/Gradle report counting cannot tell apart reports from concurrent tool calls.

## 6. Next steps

Before a paid daily-use qualification:
- **Review** [the daily contract](DAILY_CONTRACT.md).
- **Set limits** in user-level config (`~/.config/evoh/evoh.toml` and `evoh daily caps`): the scheduler's per-kind
  budgets and any daily caps you want raised.
- **Supply a DEV task pool** of at least 30 tasks (the default looks go to 30; smaller pools stop at their size), and
  set `[recommendations] insight_model` to your daily model. A gate costs about $1.4–2.1 under Luna `#medium`; a
  daily-model insight about $8–12 (`evoh gate evaluate --preview-only` estimates both).
- **Approve spend separately.** Provider checks require a separate operator-approved cap.
- **Check host support** if you need it: container/service support on the operator's host, and `slirp4netns` with
  `/dev/net/tun` for isolated setup networking.

1. A short live stream on the new defaults (Opus `#high`, decision I, warm-up blocks), aimed at the mechanisms in §5
   that have not fired live: an equality task after the equality lesson, and a task where a harmful component is
   likely. Run it detached (`--detach`) on the host, with the research config.
2. Command tasks on another repository and language, defined with `evoh task new`, to try the generic path live.
3. Decision H (C11 evolution): the remaining seed programs and program writing as an editor option are built
   (§1h); Stage A′4 checks them live. Still open: the transfer panel, and PIT and conditioned-test purchases.
4. A persistent-archive DEV stream over the 69 DEV tasks, then the §5 retained-learning evaluation on HOLDOUT. Pass
   the held-out exposure record to every VAULT use.

## 7. Verification

```bash
cd prototypes/evoh-b/plugin && bun run typecheck && bun run test
cd .. && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider   # slow tests included
EVOH_SKIP_SLOW=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider
EVOH_SCHEDULER_MOCK_INTEGRATION=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider \
    tests/test_daily_scheduler_20261216.py -k "real_mock_dispatch or real_synthetic"   # opt-in rehearsals
cd formal && ./run_tlc.sh          # every configuration, compared with its EXPECT line (≈ 12 min, 16 workers)
```

In this sandbox (`$HOME` on tmpfs), add `EVOH_ALLOW_RAM_RUNS=1` and `TMPDIR=/tmp/opencode`.

After the harness gate redesign (2026-12-16, §1g; this host; zero provider spend):
- **Complete slow-enabled suite in one clean run:** **1,843 passed, 4 skipped, 1 expected failure**, 2,897 s.
  - The skips and the expected failure are the same as below.
  - Full log: `/tmp/opencode/evoh-gate-full-suite.log`.
- **Opt-in real OpenCode scheduler rehearsals:** **2 passed**, 47 s.
- **Plugin:** typecheck clean; **60 tests passed**.
- **Permutation p-values:** identical to brute-force enumeration on 300 random cases with n ≤ 10.
- **Simulated error rates and power:** as in §1g.
- **No leakage:** no test wrote to the home EvoH data directory.

After the daily-work remediation (2026-12-16, §1f; this host; zero provider spend):
- **Complete slow-enabled suite in one clean run:** **1,819 passed, 4 skipped, 1 expected failure**, 2,897 s.
  - **Command:**
    `TMPDIR=/tmp/opencode PYTHONDONTWRITEBYTECODE=1 EVOH_ALLOW_RAM_RUNS=1 .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -ra --tb=short`.
    Full log: `/tmp/opencode/evoh-fixes-full-suite.log`.
  - **Expected failure:** the recorded JML1 feasibility timeout.
  - **Skips:** the two opt-in scheduler rehearsals (run separately, below) and the two real container tests. One
    needs operator-supplied pinned images; the other needs a runtime that can see the test's scratch directory, and
    passed once by hand with `EVOH_TEST_CONTAINER_SCRATCH`.
- **Opt-in real OpenCode scheduler rehearsals** (`EVOH_SCHEDULER_MOCK_INTEGRATION=1`): **2 passed**, 47 s.
- **Plugin:** typecheck clean; **58 tests passed**.
- **Stream parity with HEAD `f2d3efb`:**
  - 319 of 319 recorded traces give the same default-policy C10 decision;
  - the 3 recorded `c10.json` runs reproduce;
  - 7 of 586 recorded commands classify differently, all deliberately (§1f).

  The scripts are under `/tmp/opencode/p4/`.
- **Tests that can fail:** the package tests were each checked against the pre-fix code, where the key assertions
  fail. For example, 24 of 25 memory tests and 55 dispatch and scheduler tests fail there.
- **No leakage:** no test wrote to the home EvoH data directory during the full run. 27 empty directories left by
  older tests were removed.
- **Not re-run:** TLC; the stream commit protocol is unchanged.

Daily-work qualification before the remediation (2026-12-16, superseded by the results above; this code had the
defects listed in §1f):
- **Complete fast suite:** **1,346 passed, 51 skipped**, 590 s. Command:
  `EVOH_SKIP_SLOW=1 .venv/bin/python -m pytest -o addopts='' -ra --tb=short`.
  Full log: `/tmp/opencode/evoh-daily-full-fast-complete.log`.
- **Plugin:** typecheck passed; **42 tests passed**. Includes digest-bound complete-page operator review,
  retraction/gate routing, old-sidecar refusal and existing context/permission controls.
- **Real OpenCode/plugin/sidecar cases:** **3 passed** separately: model drafting without launch, native denial of
  edits to daily caps, and OpenCode restart preserving subgoals, notes, first query and the observed-event log.
- **Production scheduler rehearsals:** generated Python command dispatch and a two-block/two-stream retained-state
  continuation ran against local mock providers. No patch/harness was applied, and predecessor snapshots stayed
  byte- and mtime-identical. Artifacts: `/tmp/opencode/evoh-scheduler-production-all-final/` and
  `/tmp/opencode/evoh-scheduler-stream-continuation-final/`.
- **Real command-task checks:** host-mount virtualenv/setup isolation, independent metrics/report delivery, and
  Python/Node/Go session-task extraction exercised Git/Bubblewrap. Source evaluator material never entered the
  solver snapshot. Container/PostgreSQL execution still needs a functional runtime and explicit pinned images.
- **Full slow-enabled run:** **1,368 passed, 2 skipped, 1 expected failure**, and 4 failures in the earlier
  in-flight integration snapshot (3 cadence fixtures collected before the explicit continuation contract was
  finalized, and historical scope-refusal CLI handling). All four pass in the later complete fast run and explicit
  recheck. The expected failure is the already-recorded JML1 feasibility timeout, not a new daily-lane failure.
  This was not a single clean full slow-enabled run; full log:
  `/tmp/opencode/evoh-daily-full-slow-verified.log` (3,013 s).
- **Final focused qualification on the integrated daily paths:** **554 passed, 1 skipped**, 97 s, with
  `EVOH_SCHEDULER_MOCK_INTEGRATION=1` and slow checks enabled. It covers every new daily test file, session-task
  extraction, the complete stream-hardening file, all four earlier failure cases, actual mock dispatch and the
  two-block/two-stream continuation. Only the conditional container/PostgreSQL test skipped. Full log:
  `/tmp/opencode/evoh-daily-final-qualification.log`.
- **Subsequent configuration check:** **182 passed**, covering configurable `daily.other_branch`, default
  suppression/explicit caveats, identity/migration, interactive reload and existing profiles. These counts overlap
  the preceding suites and must not be added as independent cases.
- The source stream commit protocol/TLC is unchanged and was not re-model-checked in this tranche.
- Expected snapshot-omission warnings remain visible. The scheduler's deliberate fork-in-a-multithreaded-process
  ownership control emits a Python deprecation warning; its rejection/recovery assertions pass.

Earlier runs (2026-12-14, this host, after the general-harness work of §1d):
- **Fast suite** (`EVOH_SKIP_SLOW=1`): **811 passed, 45 skipped**.
- **Slow suites:** **136 passed**. They cover the real-OpenCode stream and wiring tests (`test_b_stream_cli.py`,
  `test_b_e2e_stream_mock.py`, `test_r_production_wiring.py`), hardening and conformance (`test_h_stream_hardening.py`,
  `test_b_design_conformance.py`), the daily lane and lifecycle (`test_phase8_e2e_blocks_and_daily.py`,
  `test_c11_improver_lifecycle.py`, `test_live_findings.py`), and the new TaskSpec, decision and integration tests.
- **Zero-spend rehearsal of the day-to-day workflow:** on a tiny Python repository, `evoh task new`, then
  `evoh task validate`, then `evoh stream --mock --detach`, then `evoh runs status` reached `COMPLETE` (1 block, $0);
  `daily install` and `daily start` followed. The agents' own rehearsals covered P-track and mixed streams, detached
  stop and resume, and the study harnesses' spec files.
- **Not re-run:** the plugin (unchanged) and TLC. The commit protocol is unchanged; the re-screen uses the existing
  decision journal.

Earlier runs (2026-12-11, this host):
- **Fast suite** (`EVOH_SKIP_SLOW=1`), after the B1 follow-ups: **656 passed, 43 skipped**.
- **Slow suites** after the second review (real OpenCode, Maven and Bubblewrap; mock model): **67 passed**.
  These are `test_b_stream_cli.py`, `test_b_e2e_stream_mock.py`, `test_b_wpd_fitness_selection.py`,
  `test_live_findings.py`, `test_phase8_e2e_blocks_and_daily.py` and `test_c11_improver_lifecycle.py`.
- **`tests/test_opus_replay.py`**, including its slow mock end-to-end stage: 16 passed.
- **Mock rehearsals:** `evoh stream --mock` (two blocks, then a `--from-state` continuation that re-runs a source
  task), `evoh live-check b1-l3 --mock` and `evoh live-check opus-replay --mock`.

The last full run with slow tests included was before Steps 1–6 (629 passed, 1 expected failure). The expected
failure is the JML1 frontier candidate, whose feasibility proof exceeds its recorded 120 s per-method budget here and
is reported as a disagreement, not as `complete`.
- **Longest tests:**
  - the two-block stream on real Gson tasks (real OpenCode, Maven and Bubblewrap; mock model): ≈ 12 min;
  - frontier assessor agreement: ≈ 4 min;
  - Stage 2 replay: ≈ 3 min.
- **Fast suite:** ≈ 7 min.
- **Plugin:** typecheck clean, 35 tests.
- **TLC** (`formal/run_tlc.sh`): all 15 configurations match their expected result.
  - The main safety model passes with 11,820,967 distinct states at depth 93.
  - Liveness passes.
  - Each finding configuration (F1–F3) and each negative control produces its counterexample.

No recorded data under `work/` other than `work/evoh-b/` was written, and `prototypes/evoh-a/` is unchanged.
