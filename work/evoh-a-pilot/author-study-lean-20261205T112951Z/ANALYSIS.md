# Follow-up round, 2026-12-05: B1 re-run, author comparison on 2 new tasks, symptom probe

Steps 1–3 of the previous round's recommendations, under a $50 cap.

**Spend:** $31.19 measured, plus at most $0.60 estimated for a stopped run. Made up of:

| Item | Spend |
|---|---:|
| Author comparison, `author-study-lean-20261205T112951Z` (this directory) | $25.01 |
| B1 re-runs | $3.30 + ≤ $0.60 for a run stopped mid-way (estimated; its captures were deleted) |
| Symptom probes and selection re-runs | $2.88 |

Inputs and outputs:
- **B1 re-runs and the first probe measurements** used the earlier study,
  `../author-study-20261204T230000Z/`. Outputs there: `b1_rerun/`, `b1_rerun2/`, `probe_eval/`,
  `probe_eval_v2/`.
- **Probe measurement for the two new tasks** is in `probe_eval/` here.

## Step 1 — B1 re-run on the recorded study evidence

`core/b1_rerun.py` rebuilds each analysis from disk, using `core/recorded_runs.py` over each run's
`assessment.json`, event stream and the arm's `summary.json`. It re-runs the live configuration on
the 9 analyses of the first study: one shared pre-propose analysis per task and one post-probe
analysis per arm.

| Run | Fixes in place | Final answer | `complete` | Failed root turns | Cost |
|---|---|---:|---:|---:|---:|
| Live study (2026-12-04) | none | 0 / 9 | 0 / 9 | nearly all | $2.27 |
| Re-run 1 | fenced-code extraction, error feedback | **9 / 9** | 1 / 9 | 12 (all `globals()` calls) | $1.39 |
| Re-run 2 | + sandbox contract, recovered-turn status, run diffs in context | **9 / 9** | 3 / 9 | 1 (timeout, recovered) | $1.91 |

Re-run 1 exposed two more defects, both fixed before re-run 2:

- **The sandbox was undocumented.** The harness-cg REPL sets `globals`, `locals`, `eval`,
  `exec`, `compile` and `input` to `None`. Roots kept writing `globals().get("answer")`. The output
  contract now states the sandbox, and also that intervention ids are not evidence pointers.
- **Status was too strict.** Any failed intermediate turn marked the report `incomplete`, even when
  a later turn recovered. Recovered errors are now counted in `call_counts["turn_errors"]` and only
  degrade the report if no answer results.

Reading the reports also exposed an **input gap**: the REPL context carried run events but not the
runs' repository changes, where the decisive differences live. `deliverable_diff` is now part of
each run in the context.

Remaining limits (re-run 2):
- **Sub-call budget.** 5 of the 6 `incomplete` analyses are incomplete only because the root used
  all 16 sub-calls; with diffs in context it plans more slices. The sixth reports its own recovered
  timeout. Luna sub-calls are cheap (about $0.001 each), so raising the cap is the obvious next
  change.
- **Shallow content.** Every edit row is `confounded` at low confidence. That is correct by the
  evidence rules, because T0 passes everywhere and there are no ablations. The run observations
  now quote diffs, but no analysis named the static vs instance difference that decided
  `gson-b8bc58254c`. B1 is now mechanically sound and still adds little that editors don't
  already read.
- **Step 2 ran before these fixes.** The new tasks were analyzed live before the sandbox, status
  and diff fixes; 1 of 6 of those analyses was `complete`.

## Step 2 — Opus vs Sol on the two untested eligible tasks (lean design)

Lean design:
- Kept: Luna `#medium` executor, both author arms concurrent, c1 plus 2 replicates, the same-facts
  retry per author (2 runs), and blind cross-arm selection.
- Dropped: the Kimi judge and the facts/procedure ablations.
- Base runs: 2 stock runs per task.

"Good run" here means the best hidden fail-to-pass result seen on the task **and** passing T0:

| Task | Stock | Opus c1 | Sol c1 | Opus same-facts | Sol same-facts |
|---|---|---|---|---|---|
| `2bc8b5ea5b` (new API `JsonWriter.isValidJsonNumber`) | 0 / 2: hidden pass, but T0 regression | **3 / 3** | **3 / 3** | 0 / 2: hidden pass, T0 regression | 0 / 2: hidden pass, T0 regression |
| `c616243d1d` (timeout exception type in `TreeTypeAdapter`) | 0 / 2: both fail `test-compile` under Error Prone | **3 / 3** (2 / 3 full hidden pass) | **3 / 3** | 2 / 2 | 0 / 2 |

- **`2bc8b5ea5b`.** Every run passes the hidden tests. The difference is a real regression:
  `JsonTreeWriterTest#testOverrides` requires `JsonTreeWriter` to override every public
  `JsonWriter` method. Stock runs and all 4 same-facts runs added a *public* method and broke it;
  all 6 runs under either author's harness avoided it. This is procedure value that hindsight
  facts did not supply.
- **`c616243d1d`.** Both authors' harnesses fixed a task neither stock run solved. Opus's facts
  alone also worked (2/2); Sol's did not (0/2). Two Opus runs (dom1, one c1 replicate) also
  regressed another test in the hidden classes.
- **Authoring cost** for these 2 tasks: Opus $13.65 vs Sol $2.56 (5.3×), plus same-facts sessions
  of $3.59 vs $0.80.
- **Remaining spend**: Sol reflectors $2.55, B1 $0.94, selectors $0.51, executors $0.42.
- **Every author session succeeded first time** in both arms: no fallbacks.
- **B2.** Every reflection wrote `NO_ENTRY`.
- **Blind selection.** Within both arms, r1 adopted c1. That was correct on both tasks, but
  trivially: T0 had already removed the stock runs. The
  cross-arm selection picked Sol's run on `2bc8b5ea5b` and Opus's on `c616243d1d`; with equal
  hidden outcomes, neither choice is informative.

### Opus vs Sol across all four valid tasks

| Task | Opus c1 good | Sol c1 good | Best same-facts retry | Stock |
|---|---:|---:|---:|---:|
| `b8bc58254c` | 3 / 3 | 0 / 3 | 2 / 2 (Sol) | 1 / 2 |
| `56283e3343` | 3 / 3 | 0 / 3 | 2 / 2 (Sol) | 1 / 2 |
| `2bc8b5ea5b` | 3 / 3 | 3 / 3 | 0 / 2 | 0 / 2 |
| `c616243d1d` | 3 / 3 | 3 / 3 | 2 / 2 (Opus) | 0 / 2 |
| **Total** | **12 / 12** | **6 / 12** | — | **2 / 8** |

Reading:
- **Opus never hurt.** Its composed harness was good on all 4 tasks.
- **Sol ties or hurts.** It ties Opus on the 2 new tasks and was harmful on the first 2.
- **Cost.** Sol's authoring is about 5× cheaper: $5.79 vs $29.59 over the 5 tasks authored so
  far.
- **Hindsight comparator.** Opus's harness matched or beat every same-facts retry on all 4 tasks,
  and beat both on `2bc8b5ea5b` (via T0). The first round's statement "no harness beat the
  same-facts retry" is therefore no longer true. On 1 of 4 tasks a harness beat it; on the other 3
  the best harness only tied.
- **Sample size.** The c1 replicates within a cell share one harness, so the effective sample is
  4 tasks × 1 authoring session per author.

## Step 3 — Symptom-reproduction probes for selection

`core/symptom_probe.py`, `core/probe_eval.py`. How it works:

1. **Writing.** A probe writer (Sol `#high`, a file session on the brief and the start-state
   sources only) writes one JUnit class per plausible *reading* of the brief's failure.
2. **Validation.** Each reading must reproduce the brief's symptom on the unmodified repository,
   checked mechanically: the same javac message, `symbol:` and `location:` lines, with line and
   column for "exact"; or the same distinctive exception types, values and message tokens.
   Mismatches go back to the writer with the actual output.
3. **Scoring.** Valid readings run against each candidate's production code, test sources reset,
   one reading at a time. Isolation is needed because under `-Xlint:all` + `failOnWarning` a
   reading that doesn't fit a candidate's API is a compile error.
4. **Use.** The probe score can feed a gate, or the per-reading results can be shown to the
   selector as `probe.md`. The selector mission is unchanged when no probe evidence is given.

Probe writing took 1–3 attempts per task at $0.11–0.50. Every final reading reproduced its
symptom exactly.

| Task | Readings | Probe score vs hidden outcome (candidates) |
|---|---|---|
| `56283e3343` | 5: the printed comparand as parsed, `Long`, `BigInteger`, `BigDecimal`, direct `LazilyParsedNumber` | 21 / 24 agree; 3 runs pass the probe but fail hidden; no probe-fail/hidden-pass |
| `c616243d1d` | 8: 4 registration paths × 2 variants | **16 / 16** agree |
| `2bc8b5ea5b` | 2: static, instance-on-expression | 16 / 16 agree (but no variance: all pass) |
| `b8bc58254c` | 2: static, instance-on-expression, both exact at `[65,27]` | **cannot discriminate**: every candidate passes exactly one reading |

`b8bc58254c` shows the limit: the diagnostic genuinely fits both a static call and an instance call
on an expression. The first probe version also had a defect: the static reading discarded the
return value, so Gson's package-level `@CheckReturnValue` rejected it even when the method existed.
The writer is now told to use every return value.

Selection, on the 7 decisions of the first study whose eligible pool held runs with different hidden
outcomes (the selector re-runs use fresh sessions with identical anonymization):

| Policy | `b8bc58254c` (5) | `56283e3343` (2) | Total |
|---|---:|---:|---:|
| Original live selection | 3 | 1 | 4 / 7 |
| Plain re-run (control; two independent runs on `b8bc58254c` gave the same 2/5) | 2 | 1 | 3 / 7 |
| Probe evidence to the selector, defective `b8bc` probes | 4 | 2 | 6 / 7 |
| **Probe evidence to the selector, corrected probes** | **1** | **2** | **3 / 7** |
| Probe gate (keep best probe score), then selection | gate keeps all → as plain | 2 (gate decides) | 4–5 / 7 |

- **Where it works.** When the symptom pins the behavior (`56283e3343`), the probe is right: the
  gate alone fixes both decisions, and the selector with probe evidence chose correctly every time.
- **Where it doesn't.** When the symptom is ambiguous (`b8bc58254c`), the selector receives
  symmetric evidence: each candidate passes one reading. It breaks the tie with an API-style prior
  ("`toString()` and `Gson.newBuilder()` are instance-based"), which was wrong here.
- **The earlier 6 of 7 was an artifact.** The defective probes failed with different messages on
  static and instance candidates ("result unused" vs "non-static method"), and the selector
  exploited that difference.
- **Recommendation.** Use the probe as a **gate** that only removes candidates scoring below the
  best. On this data the gate never removed a candidate that passed the hidden tests. Don't feed
  probe results to the selector as evidence.
- **Next.** Measure the gate on more decisions. The two new tasks had no informative decisions,
  so the measurement still rests on 7 decisions from 2 tasks.

## What changed in code

| Area | Change |
|---|---|
| `core/b1_analyzer.py` | Sandbox and pointer rules in the root contract; recovered turn errors counted separately; `deliverable_diff` per run in the REPL context |
| `core/pilot.py` | `make_adaptive_analyzer` / `make_b1_bridge` (one live B1 configuration for the loop and for re-runs) |
| `core/recorded_runs.py` (new) | Rebuild runs, signals, interventions and selection pools from a study directory |
| `core/b1_rerun.py` (new) | Live B1 re-run on recorded evidence |
| `core/symptom_probe.py`, `core/probe_eval.py` (new) | Probes, validation, candidate scoring, decision measurement |
| `core/h2_selection.py` | Optional `extra_evidence` per candidate (unchanged mission without it) |
| `core/author_study.py`, `core/cli.py` | `--lean` (no judge, no ablations), `--min-task-budget` |

Tests: 87 passing (6 new), plus the 9 plugin tests.
