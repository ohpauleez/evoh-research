# Phase 4 L3: B1 v2 on the 9 recorded analyses (2026-12-11, Step 7)

**Command** (from `prototypes/evoh-b`):

```
evoh live-check b1-l3 --out-dir ../../work/evoh-b/b1-l3-20261211 --workspaces-dir /tmp/opencode/b1-l3-ws \
  --cap-usd 6 --margin-usd 0.5 --workers 3
```

- **Inputs.** The 9 analyses of the first author study (`work/evoh-a-pilot/author-study-20261204T230000Z`): for
  each of `b8bc58254c`, `56283e3343` and `7dd3383124`, the shared pre-propose analysis and each author arm's
  post-probe analysis. They are rebuilt from disk as in `core/b1_rerun.py`; each run's workspace is rebuilt from the
  task start state, so the change model sees method bodies.
- **Configuration.** The live B1 configuration with the root fix of the same day: Sol `#high` root, 6 turns, 16384
  output tokens per reply, cut-off replies not run, a last-turn assembly instruction; Luna `#medium` sub-calls,
  32 per analysis.
- **Rubric.** The decisive difference of each analysis was fixed in `core/b1_l3.py` (`RUBRIC`) from the study's
  `ANALYSIS.md` before the live run. Its term groups were tightened after the zero-spend mock rehearsal showed that
  loose terms ("only", "T0") matched any text. The term screen is confirmed by reading the reports (below).
- **Spend.** $2.50 of the $6 cap.
- **Files.**
  - `b1_l3.json`, `b1_l3.md`: results and table;
  - per analysis: `report.json`, `report.md`, `turns/` (every root turn and the root's raw answer), `ledger.jsonl`
    and the gateway state `gw/`;
  - `../b1-l3-20261211.log`: the CLI output.

## Result against the Phase 4 L3 criteria

| Criterion | Result | Gate |
|---|---|---|
| At least 90% `complete` (all 9) | 7 / 9 | **fail** |
| Names the decisive difference | 7 / 9 by reading (5 / 9 by the term screen) | — |
| At most $0.25 per analysis | 2 / 9 (mean $0.278, max $0.354) | **fail** |
| No effect claim without intervention evidence | 0 `intervention-supported` rows; 0 attempted in the raw answers | pass |

| Analysis | Status | Named (reading) | Charged $ | Notes |
|---|---|---|---:|---|
| `b8bc58254c` shared | complete | yes | 0.206 | base1 static vs base2 instance `newJsonStringBuilder()` |
| `b8bc58254c` sol | incomplete | yes | 0.279 | two Luna sub-call answers were not JSON |
| `b8bc58254c` opus | complete | yes | 0.284 | "an instance method, unlike the static implementations in base1 and both candidates" |
| `56283e3343` shared | complete | yes | 0.236 | base1's regression of `testEqualsAndHashCodeAcrossNumberTypes` and the weakened assertion |
| `56283e3343` sol | complete | **no** | 0.353 | inv1's restriction to integer parsed numbers is not noticed; inv1's edits are called "broader" |
| `56283e3343` opus | complete | yes | 0.287 | base1 failed the gate with a cross-number equality regression and a weakened assertion |
| `7dd3383124` shared | incomplete | **no** | 0.253 | no answer: turn 4 glued two code blocks on one fence line (SyntaxError); the last turn's own code raised an IndexError |
| `7dd3383124` opus | complete | yes | 0.309 | all four runs share the escaped-surrogate message regressions (term screen missed the wording) |
| `7dd3383124` sol | complete | yes | 0.293 | base runs changed the surrogate-message assertions and regressed; sol's runs kept them (term screen missed the wording) |

## Reading

- **The output-limit fix works.**
  - 8 of 9 analyses set an answer, against 5 of 29 in the evoh-b live streams.
  - No reply was cut off. Only 1 of 54 root replies exceeded the old 4096-token limit (output plus reasoning), so the
    last-turn assembly instruction probably mattered more than the larger limit.
  - All 9 analyses used all 6 turns.
- **B1 v2 now names decisive differences.**
  - Re-run 2 of B1 v1 (2026-12-05) named the static-vs-instance difference on `b8bc58254c` in none of its 3 analyses.
    B1 v2 names it in all 3 and names the decisive T0 evidence on the other tasks.
  - The one content miss is the subtlest case: a partial fix visible only in which numbers the comparison covers.
  - B1 never sees hidden outcomes, so it cannot say which side of a difference was right; it names the difference.
- **Completeness fails on two different defects.**
  - A sub-call answer that is not JSON marks the whole report incomplete, even when the root's answer covers every run.
  - One root reply put a closing fence and the next block's opening fence on one line (``` ``````repl ```). The
    extractor does not see a close there, so the stray fence ran as code.
- **Cost fails narrowly.**
  - About $0.046 per root turn, times 6 turns, plus a few cents of sub-calls.
  - Meeting $0.25 needs about 5 turns or a cheaper root.
- **Labelling holds.** No row claims an effect, and the raw answers did not attempt one. The mock rehearsal showed the
  filter downgrades attempted claims, and the raw answers are now logged to audit this.

## Follow-ups

Items 1–3 were done the same day (operator decision) and measured in a second run
([`../b1-l3-20261211-r2/README.md`](../b1-l3-20261211-r2/README.md)): 9 of 9 complete, 8 of 9 named, mean cost $0.222.

1. Done: a fence line with a glued opening (``` ``````repl ```) closes the first block.
2. Done: sub-call errors degrade a report only when the root's answer lacks a run summary or an edit result.
3. Done: 5 root turns, with a warning on the turn before the last.
4. Open: grade "names the decisive difference" with a judge, or keep reading the reports, since term screens miss
   paraphrases.
