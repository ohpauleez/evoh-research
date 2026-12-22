# Stage A runbook (first $100)

Commands run from `prototypes/evoh-b` unless stated. Every live step has its own spend cap; the caps add to $89 with
an $11 reserve. Environment for every command in this sandbox: `TMPDIR=${TMP_ROOT} EVOH_ALLOW_RAM_RUNS=1`.
`CFG=../../work/evoh-b/lid-eval/evoh-lid-eval.toml`, `LE=../../work/evoh-b/lid-eval`,
`PRIV=${HOME}/scratch/evoh-lid-eval-private` (outside every git work tree and stream task root). Evaluation outputs
(run directories, trajectories) stay under `$PRIV/evals/`; only content-free rows and summaries are copied into
`$LE/evals/`.

| Step | What | Cap |
|---|---|---:|
| A1 | Fresh pool: exclusions, fault generation (Kimi K3 `#max`, all eligible targets) | $14 |
| A2 | Panels, composites (each primitive in at most one composite), seal (local Maven, zero spend) | $0 |
| A4 | DEV reference runs (calibration): 40 DEV single faults + 20 DEV raf/logprof tasks; `h0p` r = 3, `h0` and `h0p-unbounded` r = 2, `stock` r = 1 | $10 |
| A5 | LID pilot on the pilot panel: `stock`, `h0`, `h0p`, `h0p-unbounded`, r = 3 | $6 |
| A6 | S1, first 10 tasks of `streams/s1-tasks.txt` | $40 |
| A7 | F, first 6 tasks of the same list | $16 |
| A8 | Checkpoint evaluation: S1's research champion (fallback h0p) vs `h0p` on the pilot panel, r = 3 | $3 |
| | Reserve | $11 |

Not run in Stage A (pre-registration §2): screening, DEV composites, the confirmatory panel and HOLDOUT. The runner
refuses them before the freeze.

## A1–A2 Fresh pool (custody: print counts and ids only)

```
evoh pool exclusions --config $CFG --out $LE/assignment/pool-exclusions.json --repo ../../references/projects/gson \
  --supply-log ../../work/evoh-p-track/supply/fault_candidates.jsonl --supply-log ../../work/evoh-p-track/supply/fault_replies.jsonl \
  --heldout-supply-log ../../work/evoh-p-track/supply/heldout/fault_candidates.heldout.jsonl \
  --heldout-supply-log ../../work/evoh-p-track/supply/heldout/fault_replies.heldout.jsonl \
  --heldout-archive ../../work/evoh-p-track/heldout.tar.zst
evoh pool generate --config $CFG --out-dir $PRIV/pool --exclusions $LE/assignment/pool-exclusions.json --targets 150 \
  --min-lines 4 --repo ../../references/projects/gson --repo-name gson --module gson --library-name Gson   # dry run first
evoh pool generate ... --live --cap-usd 14
evoh pool assign-panels --pool-dir $PRIV/pool
evoh pool compose --pool-dir $PRIV/pool --parallel 3
evoh pool seal --pool-dir $PRIV/pool --manifest $LE/assignment/pool-manifest.json --archive $LE/pool.tar.zst
```

## A4 reference and A5 pilot (frozen evaluation; detached, monitored with `evoh runs status`)

```
evoh eval spec --config $CFG --from tasks --tasks-file $LE/evals/a4-reference-tasks.txt --arms h0p --purpose reference \
  --replicates 3 --out $PRIV/evals/a4-h0p/spec.json
evoh eval spec ... --arms $LE/evals/arms-h0-unbounded.json --replicates 2 --out $PRIV/evals/a4-h0-unbounded/spec.json
evoh eval spec ... --arms stock --replicates 1 --out $PRIV/evals/a4-stock/spec.json
evoh eval run --config $CFG --spec <spec> --out <dir> --cap-usd <5|4|1> --parallel 2 --detach   # the three concurrently

evoh eval spec --config $CFG --from pool --panel pilot --arms lid-pilot --purpose pilot --replicates 3 --out $PRIV/evals/a5-pilot/spec.json
evoh eval run --config $CFG --spec $PRIV/evals/a5-pilot/spec.json --out $PRIV/evals/a5-pilot --cap-usd 6 --parallel 4 --detach
```

## A6 S1 and A7 F (streams; detached)

```
evoh stream --config $CFG --out-dir $LE/streams/s1 --arm main --task-order given $(grep -v '^#' $LE/streams/s1-tasks.txt | head -n 10 | sed 's/^/--task /') \
  --cap-usd 40 --detach
evoh stream --config $CFG --out-dir $LE/streams/f --arm faithful --task-order given $(... head -n 6 ...) --cap-usd 16 --detach
```

S2 (Stage B) uses S1's first 20 tasks in reverse order and its own `[stream] seed`, so task seeds differ from S1's.

## A8 Checkpoint evaluation and A9 report

```
evoh eval spec --config $CFG --from pool --panel pilot --arms $LE/evals/arms-checkpoint.json --purpose checkpoint \
  --replicates 3 --out $PRIV/evals/a8-checkpoint/spec.json   # arms: s1 (state CURRENT, research-champion, fallback h0p), h0p
evoh eval run ... --cap-usd 3
evoh lid-eval checkpoint ...   # feasibility-only report: the five go criteria, costs, ICC, call rate, recomputed power
```

`checkpoint.md` reports every go criterion (pre-registration §8), costs by step, ICC, the recomputed power and
deviations, and stops for the operator. Pilot effect estimates are written only to a separate development-evidence
file.
