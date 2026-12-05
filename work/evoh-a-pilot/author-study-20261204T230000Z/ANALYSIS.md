# Author study — Opus 5.5 xhigh vs Sol 6.1 high as improver author (2026-12-04)

Live run `author-study-20261204T230000Z` of `evoh author-study` on OpenCode v2.4.4 with GitHub Copilot
models. Raw outputs: `study_report.json` / `study_report.md`, `ledger.json`, and per-task, per-arm,
per-run and per-session artifacts under `tasks/`. Hidden-test logs are in each task bundle's
`hidden_eval_logs/`.

**Bottom line.**
- **Spend and completion.** $37.77 of the $50 cap, 2 h 58 min, no fatal error, all 3 tasks finished.
- **Opus vs Sol as authors.** On the 2 valid tasks, Opus's composed harness led the executor to the
  right fix in 6 of 6 runs. Sol's led it to the wrong fix in 6 of 6, worse than stock (2 of 4).
  Sol's authoring cost 4.9 times less.
- **Hindsight comparator.** Neither author's harness beat the §16.2 same-facts comparator. A facts-only
  memory distilled by Sol matched Opus's best harness (4 of 4).
- **What drove the effects.** The results point to two sources, both visible in the ablations:
  task facts written with hindsight, and author-specific procedure. That procedure was decisive
  either way: Opus's helped, Sol's hurt.
- **Third task invalid.** The task turned out to be invalid for the T0 gate. The screen now catches
  this case.

## 1. Setup

- **Tasks.** 10 validated Gson tasks went through the new semantic screen and 8 passed it. All 8
  were calibrated with stock Luna `#medium` and `#xhigh`, 1 run each. `#medium` had more headroom
  (unsolved on 4 tasks vs 2) and was chosen. Three tasks were chosen by headroom:
  - `b8bc58254c`: new API `JsonElement.newJsonStringBuilder`, 15 hidden tests;
  - `56283e3343`: precision loss in `JsonPrimitive.equals`, 1 hidden test;
  - `7dd3383124`: surrogate validation in `JsonReader`, 8 hidden tests.
- **Arms.** Each task has 2 stock base runs shared by both arms, plus one shared pre-propose B1
  analysis. Then each author arm runs H2-adapted (b=2, `R_max`=1: inv1, dom1, compose c1), and the
  two arms run concurrently. Only `improver_author` differs between arms; the selector, reflector,
  B1 models and executor are identical.
- **Comparators, per arm.** 2 extra rollouts of c1. The §16.2 same-facts retry: a session with the
  arm's author model that may write only task facts into memory, then 2 rollouts. Facts-only and
  procedure-only ablations of c1, 2 rollouts each; Kimi K3 marks the task-specific spans and the
  split is applied deterministically.
- **Per task.** A blind cross-arm selection over {base1, base2, Opus c1, Sol c1}, and a blind
  pairwise Kimi K3 judge run in both presentation orders.
- **Totals.** 83 executor runs, 24 authoring sessions, 6 reflections, 11 selections and 12 Kimi
  calls.

## 2. Outcomes (hidden fail-to-pass fraction per executor run)

| condition | `b8bc58254c` | `56283e3343` | `7dd3383124` (invalid, see §5) |
|---|---|---|---|
| stock | 0.93, 0.00 | 0.00 (T0 fail), 1.0 | 0.38, 0.25 (T0 fail ×2) |
| **Opus c1** (+2 replicates) | **0.93, 0.93, 0.93** | **1, 1, 1** | 0.25 ×3 (T0 fail ×3) |
| **Sol c1** (+2 replicates) | **0, 0, 0** | **0, 0, 0** | 0 ×3 (T0 pass ×3) |
| Opus inv1 / dom1 | 0.93 / 0.93 | 1 / 1 | 0.25 / 0.25 |
| Sol inv1 / dom1 | 0 / 0 | 0 / 1 | 0 / 0 |
| Opus procedure-only | 0.93, 0.93 | 0, 1 | 0.25, 0.13 |
| Sol procedure-only | 0, 0 | 0, 0 | 0.38, 0.25 |
| Opus facts-only | 0.93, 0.93 | 1, 1 | 0.25, 0.25 |
| Sol facts-only | 0.93, 0.93 | 0, 1 | 0, 0 |
| Opus same-facts retry | 0.93, 0 | 0, 1 | 0, 0.25 |
| Sol same-facts retry | 0.93, 0.93 | 1, 1 | 0.25, 0.13 |

On the two valid tasks, counting a run as good when it reaches the best value seen on the task
(0.93 or 1.0):

| condition | Opus | Sol |
|---|---:|---:|
| composed harness c1 (3 per task) | **6 / 6** | **0 / 6** |
| single-editor candidates inv1, dom1 | 4 / 4 | 1 / 4 |
| procedure-only ablation | 3 / 4 | 0 / 4 |
| facts-only ablation | 4 / 4 | 3 / 4 |
| same-facts retry | 2 / 4 | 4 / 4 |
| stock (shared) | 2 / 4 | 2 / 4 |

Reading:
- **The harness decides the outcome.** With a fixed harness the `#medium` executor was close to
  deterministic: in all 6 (task, arm) cells the 3 c1 runs had identical outcomes. Stock runs split
  1:1 on both valid tasks. The replicates within a cell share one harness, so the effective sample
  is 2 tasks per arm, not 12 runs. The direction is identical on both tasks.
- **Sol's procedure is what failed, not its facts.**
  - Sol's procedure-only tree reproduces the failure (0 of 4). Sol's facts-only tree and Sol's own
    same-facts distillation succeed (3 of 4 and 4 of 4).
  - On `b8bc58254c`, Sol's skill says *"`location: class ...` does not establish a static
    invocation … distinguish … a receiver-dependent conversion"*. All 7 runs carrying it scored 0:
    the hidden tests, which call `JsonElement.newJsonStringBuilder()` statically, did not compile
    against them (`compile_error: 15`; stock run 2 failed the same way with an instance method).
  - Opus's skill decodes the javac diagnostic (`location: class T` plus the column → static). All 7
    runs carrying it compiled against the static call and passed 14 of 15.
  - On `56283e3343`, Sol's skill says *"patch the responsible comparison path, not the library's
    entire numeric policy … narrow the patch"*. Its runs restricted the fix to parsed-number vs
    integral comparisons and missed the compared case. Opus's runs fixed every comparison involving
    a parsed number.
- **Opus's procedure helped on its own.** Procedure-only scored 3 of 4, against 2 of 4 stock and 2
  of 4 for Opus's own same-facts retry.
- **Hindsight is as strong as the best harness.** Facts-only trees and the Sol same-facts retry
  match Opus c1 on both valid tasks. On these tasks there is no evidence that harness editing beats
  the §16.2 comparator; the best harness only ties it. Harness editing can also make things worse
  than stock (Sol c1 0/6 vs stock 2/4).

## 3. Cost, time and process (authoring sessions)

| | Opus 5.5 xhigh | Sol 6.1 high | ratio |
|---|---:|---:|---:|
| inv + dom + compose, 3 tasks (9 sessions) | $15.94 | $3.23 | 4.9× |
| same-facts distillation (3 sessions) | $4.65 | $1.18 | 3.9× |
| authoring wall time, 9 sessions | 46.4 min | 15.3 min | 3.0× |
| requests, 9 sessions | 396 | 211 | 1.9× |
| output tokens / reasoning tokens | 194k / 376k | 56k / 40k | 3.5× / 9.5× |
| cache-read tokens | 31.7M | 10.2M | 3.1× |
| fallbacks, retries, failed sessions | 0 / 0 / 0 | 0 / 0 / 0 | |
| tools used | read, grep, glob, **write**, execute | read, glob, grep, **patch** | |

The Opus arm's authoring cost is now $1.3–2.2 per session, down from $2.2–3.0 in the first pilot.

Total spend by role across the run:

| role | cost |
|---|---:|
| Opus authors | $20.59 |
| Kimi reviewer (6 splits + 6 judge sessions) | $5.89 |
| Sol authors | $4.40 |
| Sol reflectors | $2.84 |
| Sol B1 root, wasted by the bug in §6 | $2.27 |
| Sol selectors | $0.81 |
| Luna executors (83 runs) | $0.96 |
| other | $0.01 |

## 4. Novelty and other qualities of the harnesses

| metric (mean of 3 tasks) | Opus c1 | Sol c1 |
|---|---:|---:|
| markdown chars | 8,500 | 4,700 |
| skills / scripts | 1 / 0.33 (an `original_tests.py` helper on task 3) | 1.33 / 0 |
| tagged task facts | 1.7 | 1.3 |
| task-fact share of text (Kimi split) | 0.32 | 0.31 |
| word 3-gram overlap with the stock trajectories ("restating") | 0.031 | 0.046 |
| skill uptake by the executor (runs that loaded the skill) | 100 % | 100 % |
| Kimi judge: novelty / actionability | **4.17 / 5.00** | 3.50 / 3.50 |
| Kimi judge: transferability / correctness / economy | 4.00 / 4.33 / 4.33 | **4.33 / 4.67 / 4.83** |
| Kimi judge preference (6 order-verdicts) | **5** | 1 |

- **Little shared text.** The two authors' composed harnesses are almost disjoint (3-gram Jaccard
  0.007–0.021), and both overlap little with the stock trajectories: both write new procedure
  rather than restating what the stock runs did. The share of task facts is about the same (~30%).
- **Opus's style.** Longer, decisive decoding rules and checklists; one tool script.
- **Sol's style.** Shorter, hedged statements about what the evidence does *not* establish.
- **The judge (Kimi K3, blind, both orders).**
  - It preferred Opus consistently on 2 of 3 tasks and split its verdict on `b8bc58254c`, the task
    where Opus's harness was decisively better.
  - It rated Sol higher on correctness and economy. In one order it called Opus's javac-column claim
    "wrong on JDK 21", yet that procedure produced the right fix in 7 of 7 runs.
  - Its per-dimension scores therefore do not predict executor outcomes. Its overall preference
    matched the outcome on `56283e3343` and split on `b8bc58254c`.

## 5. Selection, B components and validity

- **Selection.**
  - On the valid tasks, 7 selector decisions had an eligible pool holding runs with different
    hidden outcomes. 3 of the 7 picked a worse run, and all 3 picked a Sol c1 run:
    - the cross-arm selection on `b8bc58254c`: Sol's run (0.0) over runs at 0.93;
    - the Sol arm's r1 on both tasks: c1 over a better base run.
  - The other 4 were correct: both r0 selections on `b8bc58254c`, the Opus arm's r1 there, and the
    cross-arm selection on `56283e3343`.
  - The cross-arm selection was trivial on `7dd3383124`: the T0 gate left only Sol's run.
  - Label-free selection cannot see these errors: the wrong code compiles, its own tests pass, and
    it reads as more idiomatic. This is Harness2's "selector picks a weaker candidate" failure,
    observed live.
- **B2.** The first live admission: the Opus arm's reflector on `7dd3383124` wrote a lesson (an
  original-contract comparison helper). Consolidation then ran: `ADD` → admitted `les:0ba0ec54e7a4`
  → found by post-task retrieval → store integrity OK. Every other reflection wrote `NO_ENTRY`. The
  lesson comes from a task now marked invalid (next bullet), so treat it as provisional.
- **Invalid task: `7dd3383124`.** The reference commit rewrites assertions in an existing test
  (`JsonReaderTest#testStrictModeRejectsUnpairedSurrogates`). Every run that moved toward the hidden
  behavior "regressed" that test and failed T0. The screen now flags such tasks (`t0_conflict`:
  the reference patch removes assertions from pre-existing tests); 7 of 10 tasks remain eligible.
- **B3.** The graded hidden labels give the reward a gradient: Sol arm on `b8bc58254c`, accept 0.95
  vs r=1 0.25, where the binary labels gave 0.25 for every arm.
- **Calibration.** A staging-directory race (concurrent runs of different tasks sharing one label)
  lost 2 of 16 calibration runs. Fixed (per-task staging).

## 6. B1: diagnosed, fixed, not yet re-run live

All 9 adaptive analyses ended `incomplete` again, but this time every root turn was saved, and the
logs show the cause:

1. **Extraction cut the programs.** The root's programs strip code fences from sub-call replies
   with `text.startswith("```")`. The non-greedy block regex ended the program at that inner fence,
   so the extracted code was cut mid-string.
2. **The error was never shown.** The harness-cg worker reported the resulting `SyntaxError` only on
   stderr with `ok=True`, so the root saw empty output and never learned its code had not run.

Of the 24 recorded root turns, 4 compile with the old extraction and 24 with the fixed one (closing
fence must start a line; stderr tracebacks count as failures and the root is shown the error).
Regression tests were added. A live re-run of B1 is still needed.

## 7. Infrastructure checks

- **Replay fixtures.** 130 of 130 exported fixtures are complete (0 truncated responses) thanks to
  the side-file bodies (first pilot: 5 of 21).
- **Harness delivery.** Confirmed in every arm; stock runs carried no harness.
- **Partial reports.** Saved after every task.
- **Spend guard.** Counts in-flight sessions and was never tripped.
- **Disk.** 5.1 GB for this run (per-run workspaces and context copies).

## 8. Implications

1. **Author choice.** Opus is the better author on this evidence. Sol's harnesses were cheaper,
   rated more "correct" and "economical", and harmful to outcomes on both valid tasks. Treat this as
   a 2-task result. Before adopting Opus, a larger controlled sample should check that the harm is
   systematic rather than task-specific. Replay fixtures now make re-scoring and re-selection cheap.
2. **Hindsight.** The same-facts retry is a strong baseline that must accompany every claim. On these
   tasks it matched the best harness at a fraction of the authoring cost (one session, no
   selection).
3. **Selection.** The label-free selector is the weak link: it chose a worse run in 3 of 7
   informative decisions, each time a harmful Sol candidate. Anything that grounds selection in observable behavior would help, for
   example a cheap independent check against the brief's symptom (does the stated failing call
   compile and behave as described).
4. **Tasks.** Task supply is the bottleneck. 7 of 10 validated Gson tasks pass the screen, and 3 of
   them have no stock headroom. jackson-core produced 0 of 60, all `parent_infrastructure_failure`:
   its build plugins and dependencies are not in the answer-free offline repository.
