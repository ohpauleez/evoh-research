# Live check of Steps 2–5 and the second-review fixes: 2-block stream (2026-12-11, Step 9)

**Commands** (from `prototypes/evoh-b`; default fixed ablations, nothing forced):

```
evoh stream --out-dir ../../work/evoh-b/live-check-20261211/stream --task gson-56283e3343 --forced-k 1 \
  --block-size 1 --seed-programs --cap-usd 20 --margin-usd 2.2
evoh stream --out-dir ../../work/evoh-b/live-check-20261211/stream --task gson-2bc8b5ea5b --forced-k 1 \
  --block-size 1 --seed-programs --append --cap-usd 20 --margin-usd 2.2
```

- **Blocks.** Block 1 ran `gson-56283e3343`. Block 2 ran `gson-2bc8b5ea5b`, chosen by the operator over the rehearsed
  `gson-e83ef91dc7` for its headroom.
- **Configuration.** Opus `#xhigh` editors; the B1 root fix of the same day (Step 7).
- **Spend.** $10.95 of the $20 cap: block 1 $6.22, block 2 $4.73. The Opus editor sessions were $8.84 of it (81%).
- **Result.** Both blocks committed (`state/v0001`, `state/v0002`), with no errors and P16 propensities passing.
- **Files.** `stream/` (definition, ledger, staged records, published state versions and raw runs),
  `stream-block1.log`, `stream-block2.log`.

## What each step did live

| | Block 1 `gson-56283e3343` | Block 2 `gson-2bc8b5ea5b` |
|---|---|---|
| Base runs / selected | 0.0, 0.0 / `agg1` 1.0 | 0.0, 0.0 / `agg1rep` 1.0 |
| Leave-one-out (Step 3) | 4 of 5 components (cap 4; `guardrails.md` logged untested), all `inconclusive`; reference `abl-u1`/`abl-u2` 1.0, 1.0 | 4 of 5 (`tool_guidance.md` logged untested), all `inconclusive`; reference 1.0, 1.0 |
| Add-one (Step 5) | ran (bundle beat base, nothing supported): `skills/value-equality-contract` and `systemprompt.md` each **intervention-supported, positive** (1.0, 1.0 vs base 0, 0) | ran: `skills/api-member-change` **intervention-supported, positive** |
| Component credit | positive, add-one estimand, both components | positive, add-one estimand |
| Stripping (Step 2) | nothing proven harmful; no stripping | nothing proven harmful; no stripping |
| Generic tree | derived (3 task facts stripped), re-executed 0/2 → `research` | derived, re-executed and **promoted** (`gen:9056e1b3c4fc03b9`) |
| B1 (root fix) | 2 of 2 analyses answered, no cut-offs | 2 of 2 answered, no cut-offs |
| B2 reflection | **2 lesson candidates** from the add-one rows → one active lesson `les:41de84af9e9b` after an add and an update | **1 lesson candidate** → `les:55265276c19b` added |
| Improver library (Step 4) | empty library: nothing retrieved | `les:41de84af9e9b` shown to inv1, dom1 and agg1 (3 exposures); **0 applications** |
| Run roles (review fix 1) | 6 selection, 18 intervention, 2 re-execution, in telemetry and registry rows | same |

## Reading

- **Fixed ablations plus add-one contrasts produced the first lessons an evoh-b stream wrote from its own evidence.**
  (The 2026-12-10 improver check wrote one by re-running the reflector outside a stream and seeding it.)
  - On both tasks the components were redundant: removing any one changed nothing, so leave-one-out was
    inconclusive.
  - Add-one then showed which components suffice alone.
  - B2 wrote lessons from those rows: 3 candidates, 2 active lessons. Every B2 reflection of the 2026-12-10
    evaluation had answered `NO_ENTRY`.
- **The second-review fixes held live.**
  - The leave-one-out reference was two fresh replicates (both 1.0); the cap tested the largest components and logged
    the rest.
  - Run roles tagged every run; trigger repair showed up as `auxiliary_paths` (`guardrails.md`).
  - B2 decided on the selected components only.
- **The B1 fix held live.** All 4 stream analyses answered with no cut-offs, where the 2026-12-10 streams answered 5
  of 29.
- **Base-relative association (Step 4) was not exercised.**
  - Block 2's editors saw the equality lesson and correctly declined it ("Its trigger does not match this
    missing-API-member task").
  - With no application, only exposures were recorded, as designed.
  - The association the channel computed (candidate 1.0 against base mean 0.0, positive) was therefore not counted.
- **Not exercised:**
  - stripping and negative credit (Step 2): no component was proven harmful;
  - executor-bank events: neither block distilled an executor lesson, so the exclusion of intervention runs had
    nothing to exclude.
- **Genericity cost a tree.** Block 1's derived generic tree lost 3 task facts and re-ran 0/2 where the selected tree
  ran 1.0. The lifecycle sent it to `research`, as designed. This matches the author study: facts carried these
  trees.

## Open after this check

- Step 4's association needs a block whose editors apply a lesson: a task matching an active lesson's trigger
  (e.g. an equality task after block 1).
- Step 2's stripping path needs a component proven harmful live. It was proven harmful once, by a forced ablation, on
  2026-12-10 (`gson-c616243d1d`).
