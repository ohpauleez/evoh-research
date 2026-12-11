# Opus improver-author stage replay: `github-copilot/claude-opus-5.5#high` vs recorded `github-copilot/claude-opus-5.5#xhigh`

- mode: live; partial: no
- spent $5.2801 of cap $15.00 (margin $1.50); executor `github-copilot/gpt-6-luna#medium`, 2 replicate(s) per tree
- complete pairs: 6 of 6 stages

## Pairs

| Stage | Source | Status | Session $ ref / alt | Wall s ref / alt | Changes vs parent: ref; alt | Valid ref / alt | Graded ref | Graded alt | Differ |
|---|---|---|---|---|---|---|---|---|---|
| `gson-56283e3343:inv1` | stream-f4/block-000 | complete | 2.90 / 0.99 | 975 / 362 | 4 files +320/-0; 4 files +37/-0 | yes / yes | 0.00, 0.00 | 0.00, 0.00 | no |
| `gson-56283e3343:dom1` | stream-f4/block-000 | complete | 1.91 / 0.81 | 656 / 292 | 2 files +108/-0; 2 files +90/-0 | yes / yes | 1.00, 1.00 | 1.00, 1.00 | no |
| `gson-56283e3343:agg1` | stream-f4/block-000 | complete | 1.78 / 0.77 | 292 / 97 | 5 files +420/-0; 5 files +416/-0 | yes / yes | 0.00, 1.00 | 1.00, 1.00 | yes |
| `gson-b8bc58254c:inv1` | stream-f2/block-002 | complete | 1.46 / 1.09 | 420 / 254 | 2 files +50/-0; 3 files +243/-0 | yes / yes | 0.93, 0.93 | 0.93, 0.93 | no |
| `gson-b8bc58254c:dom1` | stream-f2/block-002 | complete | 1.44 / 0.83 | 370 / 241 | 2 files +111/-0; 2 files +90/-0 | yes / yes | 0.93, 0.93 | 0.93, 0.93 | no |
| `gson-b8bc58254c:agg1` | stream-f2/block-002 | complete | 1.52 / 0.48 | 229 / 63 | 2 files +76/-0; 2 files +116/-0 | yes / yes | 0.93, 0.93 | 0.93, 0.93 | no |

## Per variant (complete pairs)

| | reference `github-copilot/claude-opus-5.5#xhigh` | alternative `github-copilot/claude-opus-5.5#high` |
|---|---|---|
| sessions | 6 | 6 |
| mean session cost $ | 1.83 | 0.83 |
| median session cost $ | 1.65 | 0.82 |
| total session cost $ | 11.00 | 4.98 |
| mean session wall s | 490 | 218 |
| mean requests | 33 | 20 |
| mean output tokens | 13846 | 8811 |
| mean reasoning tokens | 22500 | 5782 |
| failed / retried sessions | 0 / 0 | 0 / 0 |
| valid trees / rolled | 6 / 6 | 6 / 6 |
| mean graded outcome (per tree) | 0.717 | 0.800 |
| T0 pass rate | 1.00 | 1.00 |
| hidden pass rate | 0.25 | 0.33 |
| roll cost $ | 0.153 | 0.150 |

Pairs whose mean graded outcome differs: `gson-56283e3343:agg1` (alternative better 1, reference better 0, ties 5); session cost ratio alternative/reference: 0.45.

## Limits

- n is the number of stages (paired); each variant contributes ONE editor session per stage.
- The executor is near-deterministic under a fixed harness, so replicates mostly measure executor noise: the effective n is the number of trees (one per variant per stage), not the number of rolls.
- The reference session is the recorded one (another day, the stream's provider state); the alternative session is new. Session-to-session variance at a fixed variant is not measured.
- agg1 composes the recorded #xhigh inv1/dom1 candidates for both variants: it compares composition on identical inputs, not a full alternative-variant pipeline.
- Both trees are rolled fresh under one launcher; the stream's own rolls of the reference tree are reported separately (`recorded_stream_rolls`) and are not part of the pair.
- Two DEV Gson tasks only; nothing here generalizes beyond them.
