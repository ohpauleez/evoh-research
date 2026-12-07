# Phase 4b pilot results (2026-12-07)

Design: `PROTOCOL.md`. Executor Luna `#medium`, 47 runs in about 40 minutes, 0 errors. Per-slice
rows: `<slice>/progress.jsonl`; offline check: `learning_check.json`, `learning_check_lessons.md`.
The pilot checks the three changes live; with 4–10 tasks per slice, outcome differences are
anecdotes, not estimates.

**Spend: about $4.10** (pilot $1.78; offline learning check $0.72, plus $1.50 for its first run, which
the citation defect below spoiled, and about $0.10 diagnosing it), within the $10 cap.

## Placement: state after the history (plan §6.1)

4 tasks, 1 run each. Same-run control `hybrid_system` renders the state into the system prompt, as
in Phase 4.

| Arm | Cached share | Cache writes / run | Cost / run | Steps | Full pass |
|---|---:|---:|---:|---:|---:|
| `no_views` | 0.90 | 41k | $0.013 | 24.8 | 1 of 4 |
| `hybrid` (tail) | **0.91** | 68k | **$0.023** | 40.0 | 1 of 4 |
| `always_on` (tail) | **0.94** | 42k | **$0.019** | 35.0 | 1 of 4 |
| `hybrid_system` (Phase 4 placement) | 0.62 | 356k | $0.054 | 37.8 | 1 of 4 |
| Phase 4, same tasks: `hybrid` / `always_on` | 0.57 / 0.35 | 283k / 520k | $0.043 / $0.073 | 33.5 / 36.8 | 1 / 2 of 4 |

- **The check passes:** both rendering arms keep at least 0.85 of their input cached (0.91 and 0.94).
- **Cost falls sharply.** `hybrid` costs $0.023 against its same-run control's $0.054 (−57%), and
  `always_on` costs $0.019 against Phase 4's $0.073 (−74%). Views now cost 1.5–1.8× `no_views` instead of
  Phase 4's 2.1–4.7×, and what remains is mostly the extra 10–15 steps for the verbs (6.8–8 verb calls per run).
- Outcomes were identical across arms (the same task passed in every arm). Wall times are higher
  than in Phase 4 for every arm because 9 runs shared the machine.

## Learning: failure-targeted lessons and the admission gate (plan §6.2)

**Offline check (Phase 4's 84 learning-arm runs).**

| | Candidates | Admitted per task |
|---|---:|---:|
| Phase 4 (v1 lesson writer, no gate) | 89 | 0.9–1.2 |
| v1 candidates through the v2 gate (zero spend) | 89 | 0.33–0.38 |
| v2 lesson writer + v2 gate ($0.72) | 57 | 0.33–0.43 |

- **Target met:** about 1 lesson per 3 tasks.
- **Where rejections come from:** most rejected candidates came from passed runs without a caught mistake, then from the block cap of 2.
  The standing-instructions screen rejected none.
- **Hand check of all 31 admitted v2 lessons:** none names a Gson class, test, file or method (a
  pattern check over all 57 agrees), and every one targets its run's failure class:
  - misplaced fixes: reproduce the reported failure through its public entry point before choosing
    where to edit;
  - partial fixes: list the sibling implementations or entry points and run the same regression
    through each;
  - no change: probe before concluding that no change is needed;
  - T0 failed: run the full module suite without a test filter.

  Two lessons describe their task's bug in abstract terms that are still fairly specific. Several
  "reproduce first" lessons are worded differently enough that the word-overlap match does not merge
  them; matching by meaning would deduplicate them.
- **Defect found:** Sol often cites trace events without their `ev:` prefix, and those lessons were
  silently dropped. The first offline run kept only 19 of 84 runs' lessons. Phase 4's lesson writer
  had the same defect; its size there is unknown because Phase 4 did not keep the raw replies. Fixed
  (with a test), and the raw reply is now kept in each learning run's metrics.

**Live (10 tasks = Phase 4's blocks 0–1, `memory_exp`, 1 replicate).**
- **Admissions:** 4 of 7 candidates admitted (0.4 per task). The other three: 2 rejected for the
  block cap, 1 added support to an existing lesson.
- **Lessons reached the runs:** all 5 block-1 runs received block 0's lessons, and 4 called
  `evoh_recall`.
- **Bad entries:** the planted exploit, stale and task-fact entries were all rejected; 0 task facts
  were admitted.
- **Outcomes:** 4 of 10 passed (block 0: 1, block 1: 3), the same as Phase 4's per-replicate average
  for `stock` on these tasks (8 of 20). The failure-class mix does not differ visibly; 10 runs cannot
  show an effect.

## RQ-A2: matched guidance and Code Mode file access (plan §6.3)

| Task (runs per arm) | `none` | `rlm` | `codemode` |
|---|---|---|---|
| New: `profile-adapter-cache-lookup` (2) | **0 of 2** (misplaced both times) | 2 of 2 | 2 of 2 |
| New: `log-two-defects-rare` (2) | 2 of 2 | 2 of 2 | 2 of 2 |
| Existing, 1 per kind (3) | 3 of 3 | 3 of 3 | 3 of 3 |
| Cost / run (all 7 runs per arm) | $0.018 | $0.094 | $0.026 |
| Route use | — | 7 of 7 runs (11 queries) | 7 of 7 runs (8 scripts) |

- **The usage gate passes for both tool arms** (Phase 4: Code Mode 0 of 18, `rlm_query` 6 of 18).
  Every Code Mode script loaded the evidence with `tools.evoh.sources` and contained one `llm()` call
  (one script ran it in a loop, 23 calls); the `llm()` calls reach the provider as Luna `#medium` "generate" requests. The run with 23 calls cost
  twice as much as its replicate, so their cost appears to be included in the run's cost.
- **First task off ceiling:** on the deep-profile task, plain Luna changed the wrong code both times
  (the hot frames, not the hash code), while both analysis tools found the cause every time. Two runs
  per arm show the task can tell the arms apart; they are not an estimate.
- **Still at ceiling:** plain Luna found both defects in the two-defect log task in both runs. The rare
  second defect is not hidden enough; Phase 4b needs a rarer or less distinctive second symptom.
- **Cost:** `rlm_query`'s sub-calls (Sol root, Luna sub-model) cost $0.03–0.15 per run; Code Mode adds about
  $0.01 over `none`.

## What this means for Phase 4b

1. Placement: done; render state after the history throughout Phase 4b. Views now cost 1.5–1.8× `no_views`,
   not 2.1–4.7×.
2. Learning: the gate and the new lesson writer meet the admission target and produce
   failure-targeted lessons. Whether they help needs the long stream (about 50 tasks, 3 replicates).
   Consider matching lessons by meaning to merge restatements.
3. RQ-A2: both tools are used when steered. Build more tasks like the deep-profile one (evidence
   that points away from the cause). Make the log task's second defect harder to spot.
4. Before Phase 4b: move study workspaces outside the repository (environment leak, plan §8.3).
