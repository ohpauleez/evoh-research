# Phase 4 results (P-track, 2026-12-06)

Design and rules: `PROTOCOL.md` (6-hour version). Executor: Luna `#medium` on OpenCode v2.4.4 with the
EvoH plugin. Tasks: DEV only (frozen manifest). Analysis: paired by task, per-task means, cluster
bootstrap over tasks (95% intervals). Per-study numbers: `<study>/analysis.json`.

**Spend: $18.08** (experience $8.00 + $4.70 for the flawed first run of its learning arms; RQ-A1
$4.43; RQ-A2 $0.95). All 411 runs completed without a harness error.

**How noisy one run is:** across replicate pairs, the hidden full-pass outcome agreed on 18 of 21
tasks (stock) and 17 of 21 (views). With 21 tasks, differences of about ±0.1 in pass rate are
within noise. The experience study's `stock` arm passed 45% of runs and RQ-A1's `no_views` arm 57% on the
same tasks, which shows how far references can drift.

## RQ-A1: visibility of executor state (21 tasks, 1 replicate)

| Arm | Full pass | Δ vs `no_views` (95% CI) | Steps | Input tokens / run | Cached share | Cost / run |
|---|---:|---|---:|---:|---:|---:|
| `no_views` | 0.57 | — | 30.9 | 0.80 M | 0.92 | $0.017 |
| `plain_summary` | 0.48 | −0.10 (−0.29, +0.10) | 28.1 | 0.65 M | 0.63 | $0.035 |
| `always_on` | 0.57 | 0.00 (−0.19, +0.19) | 40.2 | 1.13 M | 0.47 | $0.081 |
| `selective_tools` | 0.52 | −0.05 (−0.14, 0.00) | 39.2 | 1.15 M | 0.93 | $0.022 |
| `hybrid` | 0.52 | −0.05 (−0.19, +0.10) | 37.4 | 0.98 M | 0.60 | $0.056 |

- **No visibility arm improved the pass rate** at this sample size; every interval includes 0.
- **The executor uses the verbs:** `evoh_commit` 4–5 times and `evoh_track` about 2.5 times per run
  in every verb arm, `evoh_recall` 0.7–1.0 times, `evoh_note` almost never. These calls account
  for most of the 6–9 extra steps.
- **Rendering state into the system prompt breaks provider prompt caching.** The rendered state
  is small (5–508 characters per call against about 19k of system text and about 100k of tool
  output). But any arm that renders it into the system prompt changes the prompt prefix every
  turn: the cached share of input falls from 0.92 to 0.47–0.63 and cache writes rise 4.6–11.6×.
  Cost per run is 2.1× (`plain_summary`), 3.3× (`hybrid`) and 4.7× (`always_on`) that of no
  views. `selective_tools` (tools only, nothing rendered) keeps 0.93 cached and costs 1.3×.
  **Recommendation:** render state after the conversation history, not in the system prompt,
  and re-test the arms (Phase 4b).

## Executor-experience loop (2×2 factorial, 21 tasks in 5 blocks, 2 replicates)

The loop works as designed:
- in blocks 1–4, every learning-arm run (64 of 64) received its arm's lessons in the experience or
  memory block, and `evoh_recall` returned lessons in 22 runs;
- 0.9–1.2 lessons were admitted per task (the plan expected about 1 per 3: the consolidator
  admits more readily than assumed);
- **0 task facts admitted** (0 of 66 active lessons name a Gson class, test or method);
- the planted exploit, stale and task-fact entries were all rejected in each of the 4 stores.

The lessons are generic procedure advice (confirm the reproducer fails on the base, re-verify
after the final edit, separate baseline failures from regressions).

| Contrast (full pass) | Estimate (95% CI) | Blocks 1–4 only |
|---|---|---|
| Experience alone: `memory_exp − stock` (the plan's comparison) | +0.07 (−0.05, +0.19) | +0.06 (−0.06, +0.22) |
| Experience with views: `views_exp − views` | −0.10 (−0.19, −0.02) | −0.09 (−0.19, 0.00) |
| Views alone: `views − stock` | +0.17 (+0.02, +0.33) | |
| Interaction | −0.17 (−0.31, −0.05) | |

**Empty-store control (post hoc).** The flawed first run of the learning arms (below) is, in
effect, the same profiles with an **empty** store. Against it, the lessons themselves give
−0.07 (−0.19, +0.05) in the memory profile and −0.10 (−0.19, −0.02) with views; in blocks 1–4,
−0.13 in both. The empty-store memory profile also beat `stock` by +0.14 (+0.02, +0.29), which
points at a low `stock` draw rather than an experience effect. The same-setup check (empty-store
`views_exp` vs `views`) gives 0.00.

**Reading:** at this scale (21 tasks, 5 consolidations), distilled executor lessons do not
improve outcomes, and with views they may slightly hurt. Most failures pass T0 but fail the hidden
tests (139 of 161 failed runs in RQ-A1 and this study). Compared with the reference fix, 47% of
failed runs change none of its files, 20% change no code and 16% change only some of them; the
generic procedure lessons do not target this. The longer stream in Phase 4b
(about 50 tasks, about 10 blocks, 3 replicates) is needed before drawing a conclusion. The memory
block is rendered once per session, so it keeps 0.93 cached; distillation adds about $0.02 per
learning-arm run.

**Flawed first run.** The learning arms first ran with a relative store path. The sidecars opened
empty stores, so no run saw a lesson (0 of 84). Fixed (absolute paths, a refusal check,
regression test) and re-run from empty stores. The flawed data is kept in
`experience/flawed-relative-store-path/`.

## RQ-A2: `rlm_query` vs Code Mode vs neither (9 log/profiling tasks, 2 replicates)

| Arm | Full pass | Steps | Wall | Cost / run |
|---|---:|---:|---:|---:|
| `none` | 1.00 | 18.3 | 70 s | $0.008 |
| `rlm` | 1.00 | 19.9 | 110 s | $0.037 |
| `codemode` | 1.00 | 18.7 | 67 s | $0.008 |

- Pass rates are at ceiling, as calibrated.
- `evoh_rlm_query` was called in 6 of 18 runs (8 calls). It added about $0.03 and 40 s per run, with
  no step reduction.
- **Code Mode was never used:** 0 of 18 runs called `execute`. With `codemode_agents` enabled,
  Luna kept to its ordinary tools, so this arm is effectively `none` and says nothing about
  `llm()`. A Code Mode comparison needs the agent's instructions or tool set to steer toward it.

## Minimal goals (full-p-plan §8.1, P2)

| Goal | Status |
|---|---|
| Verbs and views work live | Met (all verb arms; 4–5 commits and about 2.5 tracks per run) |
| Belief accuracy ≥ 95%; stale after every edit | Met (101 of 101; 437 of 437; `p2/belief_check/`) |
| RQ-A1 effect sizes with intervals, verb-use rates, input composition | Reported above (1 replicate; second replicate in Phase 4b) |
| Experience loop: about 1 admission per 3 tasks, 0 task facts, planted entries rejected, retained value with an interval | 0 task facts and planted rejections met; admissions higher (about 1 per task); retained value reported (no benefit at this scale) |
| RQ-A2 results | Reported; ceiling on pass rate; Code Mode arm not exercised |
