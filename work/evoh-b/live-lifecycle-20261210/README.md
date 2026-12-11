# evoh-b lifecycle evaluation: C11 programs and the improver library (2026-12-10)

**Scope (operator request).** A smaller live evaluation before the full Phase 8 qualification. It exercises the
whole lifecycle and state machines of C11 programs and the improver library and checks that they are integrated
correctly. It runs two ablation regimes, **forced** (every adopted component's leave-one-out ablation is bought)
and **B3-decided** (B3's randomized purchase), and reports the difference.

**Setup.**
- **Cap:** $50, raised by the operator to about $70, then to $82 (fresh forced stream ≤ $15, targeted improver
  check ≤ $10).
- **Models:** as in the L2 checks: executor Luna `#medium`; Opus `#xhigh` editors; Sol selector, reflector, B1 root,
  probe writer and consolidator; Luna test writer, fact splitter, deduplicator and program sub-calls.
- **Qualification settings** (all part of the stream identity, so a resume must repeat them):
  `--forced-k 1` (B3 cannot choose k=0, which would mean no editors), `--seed-programs` (the seed C11 program
  `locate_entry_points` is offered to every executor run whose tree has none), `--force-ablations`,
  `--improver-cap 2` (forced streams only), and, added during the evaluation, `--max-ablation-components` and
  `--seed-improver`.
- **Paired streams:** F (forced) and R (B3-decided) use the same seed, so their randomized decisions are paired;
  they differ only in the ablation purchase and F's improver cap.
- **Before spending:** every command was rehearsed with the mock model (zero spend) through real OpenCode, Maven
  and Bubblewrap.

**Result.**
- **C11:** every call state was observed live, including oracle rejection and sub-call refusal. In natural use the
  seed program was called on every task and its accepted outputs were oracle-verified. Editors never wrote a
  program (§1).
- **Improver library:** the forced regime produced the evaluation's only intervention evidence (two
  intervention-supported rows, one negative and one positive); B3 never bought an ablation (§2). The positive row
  was lost to a defect (§3.5). With the fix, the targeted check (§6) ran the lifecycle live from reflection through
  admission, retrieval, exposure and citation by real editors; the block commit recorded the exposures but missed
  the citations (a last defect, §3.11), so application and outcome association are shown by a replay on the live
  data, not live.
- **Defects:** ten found live or while preparing live runs, all fixed with regression tests (§3; item 8 is two
  qualification knobs, not a defect).
- **Spend:** $78.58 of the approved $82 (§8).
- **No effect is claimed.** Each block has one task and two base runs.

## 1. C11 call-state matrix (`c11-matrix/`, `evoh live-check c11`)

One real executor run per scenario on `gson-56283e3343`, through the production launcher and sidecar.

| Scenario | How it is provoked | Observed | Sub-calls | Cost |
|---|---|---|---|---|
| `accepted` | seed program, normal arguments | accepted; 4 Luna sub-calls, oracle agreement 4/4 (LID condition (b) measured) | 4 dispatched | $0.012 |
| `abstained` | arguments the program cannot resolve | the contract's abstention | 0 | $0.012 |
| `oracle_rejected` | a planted delivered program returning a pointer outside the workspace | the executor saw only an abstention listing the rejected pointer `Missing.java:1` ("file not in workspace") | 0 | $0.008 |
| `refused` | `SubcallBudget(program_sub_calls=1)` | 1 sub-call dispatched, 3 refused before dispatch; LID (b) counted only the dispatched one | 1 dispatched, 3 refused | $0.012 |

Every sub-call used the stream's `program_sub` model (`github-copilot/gpt-6-luna#medium`); every envelope settled
with no unknown cost. Total **$0.045**.

**In natural use** (the 12 staged stream tasks), executors called `locate_entry_points` 48 times: all executed and
were oracle-checked, 41 returned verified entry points, 7 abstained, none failed or was rejected. Reliability was
staged per task and committed per program hash (`2c0d866092795f05`). On later tasks the program often resolved entry
points deterministically (accepted with 0 sub-calls), which leaves LID condition (b) unavailable for those runs;
that is correct (it needs oracle-checked sub-calls), but it means B3's LID feature was measured only once live.

**Not observed live:** a failed program call, an editor writing a program, a program in a derived tree, a run
executing an inherited program. Editors never wrote programs (the operator declined nudging them); these paths
stay covered at L1 (`test_phase3_sandbox_programs_c12.py`, `test_b_wpb2_executor_runtime.py`).

## 2. Forced versus B3-decided ablations

Streams on the first code epoch (`stream-f/`, `stream-r/`) each ran one block before two defects forced a restart
(§3.1, §3.3); `stream-f2/` and `stream-r2/` ran on the fixed code.

| | Block 1 `gson-56283e3343` | Block 2 `gson-c616243d1d` | Block 3 `gson-b8bc58254c` | Block 4 `gson-2bc8b5ea5b` |
|---|---|---|---|---|
| **F2** base / selected | 0/2 pass; `agg1` 1.0 | 2/2 pass; `agg1` **0.5** | 1/2 (0.0, 0.93); `agg1` **0.0** | 0/2 (inherited parent); `agg1` 1.0 |
| F2 ablation (forced) | `skills/gson-number-semantics`: inconclusive (unablated 1,1; ablated 0,1) | `skills/entry-point-matrix`: **intervention-supported, negative** (unablated 0.5,0.5; ablated 1,1) | `skills/hidden-test-compile-error`: inconclusive | `skills/hidden-test-compile-error`: **intervention-supported, positive** (unablated 1,1; ablated 0,0) |
| F2 B2 reflection | NO_ENTRY (inconclusive / confounded) | NO_ENTRY: a negative direction supports no lesson (B-3, by design) | NO_ENTRY | NO_ENTRY: **the diff the reflector saw was cut at 500 characters** (§3.5) |
| **R2** base / selected | 1/2; `agg1` 1.0 | 2/2; `base2` 1.0 (all six runs passed) | — | — |
| R2 B3 ablation decision | **skip** (p_skip 0.925: B1 divergence 0) | none: the selected tree is the parent itself, nothing to ablate | — | — |
| R2 B2 reflection | NO_ENTRY (every row `confounded`) | NO_ENTRY (`confounded`) | — | — |

**The difference.**
- **Forced ablations produced all the intervention evidence** of the evaluation: two `intervention-supported`
  rows (one harmful component, one helpful component) and three inconclusive ones in five ablations
  (`stream-f` block 1 included). The B3-decided regime produced none.
- **B3 could not have bought the informative ablations.** Its purchase heuristic keys on B1's divergence count
  (p_buy 0.925 when it is positive, else 0.075). Live B1 found no divergence in any purchase context, and the
  visible fitness was flat (spread 0.0), while the hidden outcomes showed the selected composer worse than base
  (F2 blocks 2 and 3). B3 sees no signal of that.
- **Without intervention evidence the improver library cannot learn:** live B1 labels every bundled edit
  `confounded`, and B2 writes lessons only from `association` or `intervention-supported` rows. Every
  B3-decided block answered NO_ENTRY for every component.
- **Selection quality** (an observation, not a lifecycle defect): in F2 blocks 2 and 3 the selector chose a
  composer that the hidden evaluation scored below a base run (0.5 vs 1.0; 0.0 vs 0.93). The selector sees no
  hidden outcome and the visible fitness did not separate them.
- **Archive inheritance worked live:** F2 block 3's derived tree `gen:e8cbf925ac24b201` (valid, genericity
  verified, re-executed 2/2 at 0.93) was promoted and became block 4's parent; block 4's derived tree
  `gen:0e3f64efbf37b9ce` was promoted too.

## 3. Defects found and fixed

Each fix has a regression test in `prototypes/evoh-b/tests/test_live_findings.py` unless noted.

1. **Idle block-end gateway lost its plugin** (`stream-f` block 1 crashed at commit). The block-end role gateway
   opened at stream start was first used about 72 minutes later and answered `RPC is unavailable: evoh` (OpenCode
   retires an idle instance and unloads the plugin). Fix: block-end roles use a gateway started per commit on first
   use (`LazyCommitRoles`; a commit whose decisions are all journaled starts none), and a service-managed client
   restarts its server once when its plugin RPC is unavailable. Verified live: every later commit started its
   gateway lazily.
2. **A failing B2 reflection crashed the task** and discarded its staged work. It is now recorded
   (`imp.reflection_failed`); the task keeps its results (`test_c11_improver_lifecycle.py`).
3. **Genericity layer 3 dropped a skill's frontmatter `description:`** because it named a fix identifier, so the
   skill and the tree became invalid (`stream-r`, `stream-f` block 1). Identifiers inside frontmatter fields are
   now removed in place.
4. **Splitter spans inside already-removed tagged facts were reported as unapplied** (genericity unverified,
   tree sent to `research`): the bullet sat outside the tag, or the splitter quoted with one extra backtick
   (`stream-r2` block 1, `stream-f2` blocks 1 and 2). Such spans now count as applied when their text, ignoring
   whitespace and inline markup, lies in a removed fact and no longer occurs in the file. Spans in live text must
   still match exactly (the strict screen of 2026-12-09 is unchanged).
5. **The B2 reflector saw only the first 500 characters of a component diff.** For `stream-f2` block 4's positive
   row the cut kept one removed line and none of the 38 added ones; the reflector answered NO_ENTRY because "the diff
   omits the replacement guidance". It now receives the whole diff (bounded at 12,000 characters, with a
   truncation note). Live confirmation (`reflector-diff-check/`, $0.011): with the whole diff Sol writes a lesson;
   with the recorded cut it again answers NO_ENTRY.
6. **Genericity layer 3 dropped the always-on line that triggers a skill** (it named `LazilyParsedNumber`), so the
   skill was untriggered and the tree invalid (`stream-f2` block 1). Operator decision: always-on lines naming a
   skill of the tree are redacted in place (identifiers removed), like frontmatter fields; other prose lines are
   still dropped. All five derived trees of the evaluation re-screen as valid and verified.
7. **Model-written improver lessons were never retrieved** (found while preparing §6, reproduced at zero spend).
   Editor queries are `"gson bugfix propose"` (failure class and band are unknown live) and BM25 scored only a
   lesson's cue and procedure; the live reflector's lesson named neither `gson` nor `bugfix`. Improver retrieval now
   also scores each lesson's domain, task type and applicability. Executor-bank retrieval is unchanged (a first
   attempt that rewrote cues changed it and was reverted).
8. **Qualification knobs** (not defects): ablations were capped at one component per purchase, chosen
   alphabetically; `--max-ablation-components` raises it. `--seed-improver` admits operator-supplied lessons through
   the consolidator as their own published version before the first block.
9. **A crash left seeded credentials on disk.** A host-session crash (§4) killed four open gateways before their
   scrub. The four copies were scrubbed by hand (counts only; 0 remain). Now the first process to own a stream scrubs
   stale gateway credentials under it, and `evoh scrub-credentials --root DIR` does the same for any directory.
10. **A crash undercounted spend.** On recovery the spend guard charged each interrupted call the $0.25 allowance;
    the two interrupted Opus sessions had already reported $0.60 and $0.52. Episodes now record their streaming log,
    and a call without an observed cost counts at least what its log reported.
11. **Editor citations of improver lessons were never detected.** All three Opus editors of the targeted check cited
    the lesson, as "(applied-lesson: les:18e919d144a8).", "applied-lesson: les:18e919d144a8." and "*Applied lesson
    `les:18e919d144a8`:*". The pattern kept the trailing punctuation (and required the exact form), so the commit
    recorded 3 exposures and 0 applications. A shown id now counts when it directly follows the marker (any case,
    hyphen or space, markup, lists), and is not the prefix of a longer id. The regression test replays the block's
    channel recording on a copy of the published store with the recorded notes: 3 exposures, 3 applications and
    3 negative associations (§6).

## 4. The crash

A host-session crash (between 15:18 and 15:43) killed two live runs in their first block: `stream-f3/` ($0.48 spent, nothing
billable in flight) and `improver-check/stream/` (its seed version v0001 published; $0.56 recorded plus two
interrupted Opus editor sessions that had reported $1.12). The temporary workspaces under `/tmp` were lost; all
records under `work/` survived. Defects 9 and 10 were fixed first (operator decision), then both runs restarted in
new directories, because any code change starts a new epoch.

## 5. Fresh forced stream (`stream-f4/`)

`--force-ablations --max-ablation-components 4`, cap $14.50 (the operator's $15 less the crashed attempt), block 1
`gson-56283e3343` (created alone, so it runs first; a stream orders its tasks by task time).

| | Block 1 `gson-56283e3343` |
|---|---|
| Runs | base 0/2; `inv1` 0.0, `dom1` 1.0, `agg1` 1.0 (selected), `agg1rep` 1.0 |
| Ablations (forced, 4 components) | `skills/reproduce-first`, `skills/value-equality-change`, `systemprompt.md`: inconclusive (ablated 1,1: no single component was necessary); `tool_descriptions/tool_guidance.md`: inconclusive (ablated 0,1) |
| B2 reflection | NO_ENTRY for every component (inconclusive) |
| Derived tree | `gen:de1094027e70a35d`: valid, genericity **verified**, re-executed 2/2 → **promoted** (the screening fixes, live) |
| C11 | 10 calls, all oracle-verified |
| Cost | $7.87 (Opus $6.59) |

With no lesson written, block 2 could not exercise retrieval; the operator moved its budget to completing the
improver check (§6), so block 2 was not run.

## 6. Targeted improver check (`improver-check/`)

1. **Reflection** (`evoh live-check improver-reflect`, `improver-check/reflect/`, $0.0085): production
   `reflect_on_task` re-run on `stream-f2` block 4's recorded evidence with the fixed code. The inputs are rebuilt
   from the records (B1 reports, interventions with whole diffs, the ablation re-applied to specs planned over the
   chosen and parent trees, the task's own pointer registry). The rebuilt report row equals the row the live run
   sent (`row_matches_recorded: true`, spec `abl:3af945e76829`). Sol wrote one candidate, "Fixing a hidden-test
   missing-member compilation error where added API surface may violate reflection-based tests", with 14 pointers.
2. **Seed** (`--seed-improver`): the live Sol consolidator admitted it as version v0001 of a fresh stream.
3. **Use** (`improver-check/stream2/`, `gson-b8bc58254c`, a hidden-test compile-error task like the lesson's
   origin; cap $14.80 after the operator moved F4's unused budget here):
   - Attempt 1 hit the cap before the composer's rollout ($6.04); a resume re-ran the task as attempt 2 ($5.51).
   - **Retrieved:** both editor stages, propose and compose, retrieved `les:18e919d144a8` (query
     `gson bugfix propose`: the metadata scoring of §3.7, live).
   - **Exposed and cited:** in both attempts all three Opus editors were shown the lesson and cited it with what they
     kept from it, for example "applied-lesson: les:18e919d144a8. From it I kept: verify the exact call shape, check
     whether an override audit applies, and compare against a start-state baseline."
   - **Recorded at commit (v0002):** 3 exposures; **0 applications** (defect §3.11).
   - **Outcome:** every run of attempt 2, base and candidates, scored 0.93 (14 of 15 hidden tests). Outcome
     association counts only a full pass, so on this task every application is a negative association, even
     though no run did better. A relative outcome (against the base runs) would separate them; this is noted for the
     design, not changed.
   - **Replay on the live data** (zero spend; `test_live_editor_citations_are_detected_and_recorded_as_applications`):
     with the fixed parser the recorded notes give 3 applications, and the production block-end recording on a copy
     of the published store gives exposure 3, application 3, negative associations 3, harm none.

## 7. Lifecycle coverage

`lifecycle_report.md` and `lifecycle_report.json` (`evoh lifecycle-report` over `stream-f4`, `improver-check/stream2`,
`stream-f2`, `stream-r2`, `stream-f`, `stream-r` and `c11-matrix`).

| Machine | Observed live | Not observed live |
|---|---|---|
| C11 | offered (97 runs), seed listed, delivered program listed, called (47), accepted (40), abstained (6), oracle-rejected, refused, sub-calls dispatched on the role map's model (37), envelopes settled, LID (b) measured (6), reliability staged and committed, B3 saw a measured LID once | a failed call; an editor-written program; a program in a derived tree or inherited |
| Improver library | forced ablation purchases (6) and randomized skips (2); intervention-supported (2) and inconclusive (7) rows; NO_ENTRY (45); reflection writing a candidate (the live check of §6, outside a stream); admission through the consolidator (seed); retrieval (2); exposure (3); editor citation (6 editors) | a randomized ablation purchase; a recorded application and outcome association (defect §3.11; replayed); update, merge, skip and archive decisions; the active cap archiving a lesson; executor-lesson promotion |
| Archive | derived trees validated, re-executed and promoted (F2 blocks 3 and 4, F4 block 1); a promoted tree inherited as a parent (F2 block 4); research and retirement | — |

The unobserved paths are covered at L1 (`test_c11_improver_lifecycle.py`, `test_b_wpc_learning.py`,
`test_b2_library_and_consolidator.py`, `test_phase3_sandbox_programs_c12.py`).

## 8. Costs

| Run | Cost | Opus share |
|---|---:|---:|
| C11 matrix (`c11-matrix/`) | $0.05 | — |
| First epoch, one block each (`stream-r/`, `stream-f/`; F crashed at commit, §3.1) | $5.78 + $6.53 | 82% |
| `stream-r2/` (2 blocks; block 2 capped once, then re-run) | $20.15 | 86% |
| `stream-f2/` (4 blocks) | $24.47 | 83% |
| Reflector diff check (`reflector-diff-check/`) and improver reflection (`improver-check/reflect/`) | $0.02 | — |
| Lost to the crash (`stream-f3/` $0.48; `improver-check/stream/` $0.56 + $1.12 interrupted sessions) | $2.16 | — |
| `stream-f4/` (block 1) | $7.87 | 84% |
| `improver-check/stream2/` (seed + 2 attempts) | $11.56 | 85% |
| **Total** | **$78.58** | about 83% |

The interrupted sessions' last steps never reported a cost and are not included (a few cents each at most).
Every budget held: no stream exceeded its cap, and the guard stopped two blocks at their cap before a new unit
(`stream-r2` block 2, `improver-check/stream2` attempt 1).

**Credential safety.** After the runs, the 117 gateway databases under `work/evoh-b/` hold 0 credential rows
(counted, never read), with no non-empty WAL file.

**Data.** The reports, stream definitions, ledgers, staged task records and published state versions are tracked; the raw runs are in the release archive `live-lifecycle-20261210.tar.zst` (fetch and extract with `scripts/fetch_data.py fetch live-lifecycle-20261210.tar.zst --extract`; see [`../DATA.md`](../DATA.md)).
