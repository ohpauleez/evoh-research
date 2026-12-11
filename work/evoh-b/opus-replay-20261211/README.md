# Opus `#high` against `#xhigh` as improver author: paired stage replay (2026-12-11, Step 8)

**Command** (from `prototypes/evoh-b`):

```
evoh live-check opus-replay --out-dir ../../work/evoh-b/opus-replay-20261211 --cap-usd 15 --margin-usd 1.5 \
  --variant github-copilot/claude-opus-5.5#high --replicates 2
```

- **Design (operator decision: stage replay).** Six recorded stream editor stages, all authored by Opus `#xhigh`:
  inv1, dom1 and agg1 of `gson-56283e3343` (`stream-f4`, block 0) and of `gson-b8bc58254c` (`stream-f2`, block 2).
  - Each stage gets one new Opus `#high` session on exactly the recorded mission and context, with `source/`
    rebuilt and its digest checked.
  - agg1 composes the recorded `#xhigh` inv1 and dom1 trees for both variants.
  - Both trees of each stage are rolled fresh under one launcher with Luna `#medium`, 2 runs each.
  - The recorded `#xhigh` session costs and tokens come from the stream ledger.
  - All 6 new sessions sent `variant=high` and `reasoning_effort=high` (checked in the captured requests).
- **Spend.** $5.28 of the $15 cap: $4.98 for the 6 `#high` sessions, $0.30 for 24 rolls.
- **Files.**
  - `opus_replay.json`, `opus_replay.md`: per-pair results and the variant table;
  - `stages/`: each stage's session and result;
  - `runs/`, `staging/`: the rolls;
  - `ledger.jsonl`, and the CLI output `../opus-replay-20261211.log`.

## Results

| Stage | Session $ `#xhigh` / `#high` | Wall s | Lines added `#xhigh` / `#high` | Graded `#xhigh` | Graded `#high` |
|---|---|---|---|---|---|
| `56283e3343` inv1 | 2.90 / 0.99 | 975 / 362 | 320 / 37 | 0, 0 | 0, 0 |
| `56283e3343` dom1 | 1.91 / 0.81 | 656 / 292 | 108 / 90 | 1, 1 | 1, 1 |
| `56283e3343` agg1 | 1.78 / 0.77 | 292 / 97 | 420 / 416 | 0, 1 (stream: 1, 1) | 1, 1 |
| `b8bc58254c` inv1 | 1.46 / 1.09 | 420 / 254 | 50 / 243 | 0.93, 0.93 | 0.93, 0.93 |
| `b8bc58254c` dom1 | 1.44 / 0.83 | 370 / 241 | 111 / 90 | 0.93, 0.93 | 0.93, 0.93 |
| `b8bc58254c` agg1 | 1.52 / 0.48 | 229 / 63 | 76 / 116 | 0.93, 0.93 (stream: 0, 0.93) | 0.93, 0.93 |

| Per session | `#xhigh` | `#high` |
|---|---:|---:|
| Mean cost | $1.83 | $0.83 (0.45×) |
| Mean wall time | 490 s | 218 s |
| Mean requests | 33 | 20 |
| Mean output / reasoning tokens | 13.8k / 22.5k | 8.8k / 5.8k |
| Valid trees | 6 / 6 | 6 / 6 |
| Mean graded outcome per tree | 0.72 | 0.80 |

## Reading

- **Cost.**
  - `#high` costs 45% of `#xhigh` per session and takes 44% of the time.
  - Reasoning tokens drop to a quarter, and requests from 33 to 20.
  - Opus was 83–87% of live stream spend at k=1. Three `#high` sessions per task would cost about $2.50 instead of
    about $5.50.
- **Quality.**
  - Outcomes tie on 5 of 6 pairs.
  - The one differing pair (`56283e3343` agg1) is executor noise: the `#xhigh` tree's 0.0 run is contradicted by its
    two recorded stream runs at 1.0.
  - Both variants produce valid trees on every stage. Both fail on `56283e3343` inv1 (0.0) and both reach the task's
    ceiling elsewhere (1.0, or 0.93 on `b8bc58254c`, where every run scores 0.93).
- **Limits.**
  - n is 6 stages on 2 tasks, with one session per variant per stage. Session-to-session variance at a fixed variant is
    not measured, and the reference sessions ran on another day.
  - Outcomes are near the ceiling on most stages, so only a large quality loss would have been visible.
  - agg1 compares composition on identical `#xhigh` inputs, not a full `#high` pipeline.

**Conclusion.** No quality loss is visible at less than half the cost and time, though nothing here proves `#high` safe
on harder tasks. The operator made `#high` the default improver author the same day (`core/config.py`, `evoh.toml`).
The role map is part of the infrastructure epoch, so new streams start a new epoch. Resuming or appending to an older
`#xhigh` stream needs `--config` with `improver_author = "github-copilot/claude-opus-5.5#xhigh"`.
