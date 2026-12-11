# B1 v2 L3, second run: the Step 7 follow-ups (2026-12-11)

**Command** (from `prototypes/evoh-b`):

```
evoh live-check b1-l3 --out-dir ../../work/evoh-b/b1-l3-20261211-r2 --workspaces-dir /tmp/opencode/b1-l3-ws \
  --cap-usd 4 --margin-usd 0.4 --workers 3
```

- **Inputs and rubric.** The same 9 recorded analyses and the same rubric as the first run
  ([`../b1-l3-20261211/README.md`](../b1-l3-20261211/README.md)).
- **What changed (operator decision after the first run).**
  - The root has 5 turns instead of 6, and the turn before the last says one turn remains.
  - A closing fence glued to the next block's opening fence still closes the first block.
  - A failed sub-call makes a report `incomplete` only when the root's answer lacks a run summary or an edit result.
- **Spend.** $1.99 of the $4 cap.
- **Files.** As in the first run: `b1_l3.json`, `b1_l3.md`, and per analysis `report.*`, `result.json`, `turns/` and
  `ledger.jsonl`. `../b1-l3-20261211-r2.log` holds the CLI output.

## Result against the Phase 4 L3 criteria

| Criterion | First run (6 turns) | This run (5 turns) | Gate |
|---|---|---|---|
| At least 90% `complete` (all 9) | 7 / 9 | **9 / 9** | **pass** |
| Final answers | 8 / 9 | 9 / 9 | — |
| Names the decisive difference (by reading) | 7 / 9 | **8 / 9** | — |
| At most $0.25 per analysis | 2 / 9 (mean $0.278) | 5 / 9 (mean $0.222, max $0.262) | fail (4 over by $0.001–0.012) |
| No effect claim without intervention evidence | 0 supported rows, 0 attempted | 0 supported rows, 0 attempted | pass |

| Analysis | Status | Turns | Failed sub-calls | Named (reading) | Charged $ |
|---|---|---:|---:|---|---:|
| `b8bc58254c` shared | complete | 4 | 0 | yes | 0.174 |
| `b8bc58254c` sol | complete | 5 | 2 (recovered) | yes | 0.252 |
| `b8bc58254c` opus | complete | 4 | 0 | yes | 0.199 |
| `56283e3343` shared | complete | 5 | 0 | yes | 0.206 |
| `56283e3343` sol | complete | 5 | 0 | **no** (inv1's restriction to integer parsed numbers is still not noticed) | 0.233 |
| `56283e3343` opus | complete | 5 | 2 (recovered) | yes | 0.262 |
| `7dd3383124` shared | complete | 4 | 0 | yes (restates the T0 regressions of `testStrictModeRejectsUnpairedSurrogates`) | 0.159 |
| `7dd3383124` opus | complete | 5 | 0 | yes (the shared escaped-surrogate assertion regressions; the term screen misses the wording) | 0.251 |
| `7dd3383124` sol | complete | 5 | 0 | yes | 0.259 |

## Reading

- **Completeness is fixed.**
  - The two analyses with failed sub-calls would have been `incomplete` before. Their answers cover every run and
    edit, so the failures are logged as recovered omissions (`sub_errors_recovered=2`).
  - No reply was cut off, and the glued-fence case did not recur.
- **Cost is nearly at the target.**
  - Three analyses finished in 4 turns after the warning that one turn remained.
  - Four end at $0.251–0.262, so the cost gate still fails by about a cent each.
  - Mean cost fell from $0.278 to $0.222.
- **Content holds.** 8 of 9 name the decisive difference. The partial fix on `56283e3343` (sol) is missed in both runs;
  it shows only in which numbers a comparison covers.
- Run-to-run variation is not separated from the changes: each run is one sample per analysis.
