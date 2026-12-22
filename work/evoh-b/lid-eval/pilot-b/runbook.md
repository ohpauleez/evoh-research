# Pilot B runbook (tracks A1, A2, B, C)

Content-free: commands, ids, counts, caps. Plan: [README.md](README.md). Zero-spend preparation is in "Preparation";
everything after "Launch" spends.

## Setup

Run from `prototypes/evoh-b`.

```
export TMPDIR=${TMP_ROOT} EVOH_ALLOW_RAM_RUNS=1
LE=../../work/evoh-b/lid-eval
PBCFG=$LE/pilot-b/evoh-pilot-b.toml      # evaluations and probe mode ONLY (adds the pilot-B addendum and triples root)
CFG=$LE/evoh-lid-eval.toml               # the stream (track B): never the pilot-B config
PB=${HOME}/scratch/evoh-lid-eval-private/pilot-b   # private (0700): specs, rows, records, triples bundles
```

| Track | Eval id / name | Spec digest | Tasks | Arms / settings | Units | Cap | Parallel | Estimate |
|---|---|---|---:|---|---:|---:|---:|---:|
| A1 main | `pilotb-a1-main` | `e645798d102e701e` | 21 | `h0` r = 2, `h0p` r = 2; purpose `pilot` | 84 | $5.00 | 4 | ≈ $1.7–2.5 |
| A2 secondary | `pilotb-a2-secondary` | `dfbc89bf49a771e0` | 15 | `h0p-nohooks` r = 1, `stock` r = 1; purpose `pilot` | 30 | $2.50 | 2 | ≈ $0.6–0.9 |
| B stream | `pilot-b` | — | 2 | main arm, `h0p` start, lid-eval config | 2 tasks | $12.00 | 3 | ≈ $7 |
| C probe | `pilotb-c-probe` | `8f29d87a67c3b9f6` | 17 | `hidden_log`; triage, decode, locate (fix targets); bounded and unbounded; r = 2, triage r = 4 on the 7 composite-cluster tasks; `locate_rule_top` 0 | 600 | $1.50 | 1 | ≈ $1.2 |

The caps add up to $21, within the $25 pilot cap.

- **Task sets.**
  - A1: the 6 pilot-B triples, the 4 pilot pairs, 6 real-commit DEV tasks and 5 hard DEV singles.
  - A2: the triples, pairs and hard singles.
  - C: the triples, hard singles and real-commit tasks.
- **Purpose.** One spec purpose (`pilot`) covers all tasks: DEV tasks, the pilot-panel pairs and the
  pilot-development triples all run under `pilot`, so no split by purpose is needed.
- **No profile programs in C.** None of C's tasks has a profile recording, so `profile_hotspots` is left out of C.
- **Fix targets in C.** The 6 real-commit tasks have no reference fix, so their fix-target slots are skipped rows.
- **Composite clusters in C.** Triage runs at r = 4 on the 7 composite-cluster tasks: the 6 triples and the 1 hard
  single that is a constituent of a triple.
- **A1 and A2 caps** follow Q5's rule (settled + parallel × $0.50 + margin $0.25) at $0.02–0.03 per run.
- **C units.** 600 in all: triage 96, decode 272, locate 232. About 400 will have an input.
- **C wall time.** At parallel 1, all of C takes about 2 h. Within the README's first-50-minute window it covers about
  40%, unless it runs at parallel 2–3 or with `--decode-messages 2`.

**Built and dry-run on 2026-12-19** from the pilot-B addendum (`addendum-pilot-b-triples.json`, SHA-256
`14c330e306f99573…`: 6 rows, `cg_role: pilot_development`, `source: composed`, DEV, `learning_eligible: false`) and the
6 private triple bundles.
- Every plan has 0 exposure refusals.
- Custody `ok`: 0 protected, 0 evaluation-only, 0 non-pilot PROSPECTIVE tasks; the only DEV composites are the 6
  pilot-development triples. The labeller's protection rule also passes every A1 and A2 task.
- Free disk 10.3 GiB.
- Exposure-logged tasks: A1 10 and A2 10 (the triples and the pilot pairs), C 6 (the triples).

## Preparation (zero spend)

1. **The pilot-B addendum and triples (Q5).** Check that both exist:

   ```
   ls $LE/pilot-b/addendum-pilot-b-triples.json $PB/triples
   ```

2. **Specs, dry runs and custody checks.** Run this once the addendum exists; rerun it after any change to the
   addendum. It writes `$PB/{a1,a2,c}/spec.json`, the task lists and `$PB/dryrun-summary.json`, and prints counts
   only:

   ```
   .venv/bin/python $LE/pilot-b/build_specs.py
   ```

   The custody block must report `"ok": true`:
   - 0 protected, 0 evaluation-only, 0 non-pilot PROSPECTIVE tasks;
   - every DEV composite a pilot-development triple;
   - purpose `pilot`, not confirmatory;
   - splits DEV and PROSPECTIVE only;
   - free disk at least 8 GiB.

   Each dry run must report 0 exposure refusals.

3. **The stream is unchanged.** Dry-run track B's command (it must use `$CFG`). The output must show
   `infra_epoch: epoch:1b355298b11393c0`, the lid-eval config as the last source, and one block with the 2 tasks:

   ```
   evoh stream --out-dir $LE/streams/pilot-b --task gson-fault-4a3a8e2586 --task gson-56283e3343 --task-order given \
     --parallel 3 --cap-usd 12 --config $CFG --dry-run
   ```

## Launch (live; the 2 hours start here)

**t = 0:** A1 and the stream.

```
evoh eval run --config $PBCFG --spec $PB/a1/spec.json --out $PB/a1 --cap-usd 5 --parallel 4 --detach
evoh stream --out-dir ../../work/evoh-b/lid-eval/streams/pilot-b --task gson-fault-4a3a8e2586 --task gson-56283e3343 \
  --task-order given --parallel 3 --cap-usd 12 --config ../../work/evoh-b/lid-eval/evoh-lid-eval.toml --detach --name pilot-b
```

**t + 10 min:** A2 and the probe. This brings the host to about 10 concurrent workers.

```
evoh eval run --config $PBCFG --spec $PB/a2/spec.json --out $PB/a2 --cap-usd 2.5 --parallel 2 --detach
evoh eval probe run --config $PBCFG --spec $PB/c/spec.json --out $PB/c --cap-usd 1.5 --parallel 1 --detach
```

## Status

```
evoh runs status $PB/a1; evoh runs status $PB/a2; evoh runs status $PB/c; evoh runs status $LE/streams/pilot-b
```

## Guards (every 15 minutes)

```
python3 $LE/pilot-b/guards.py        # exit 1 (pause_a2: true) when either guard trips
```

- **Wall-capped share** of completed A1 + A2 runs: above 10% trips the guard.
- **Hard singles' median wall time** in A1 + A2 against Stage A′'s on the same 5 tasks (`aprime-a3-dev`: 113.7 s):
  above 1.5× trips the guard.

To pause A2:

```
evoh runs stop $PB/a2
```

To resume it later, rerun its launch command. Completed units are kept and never run twice.

## Stop (the 2-hour mark)

Stop every unfinished track. Partial rows are kept and every track stays resumable with its launch command.

```
evoh runs stop $PB/a1; evoh runs stop $PB/a2; evoh runs stop $PB/c; evoh runs stop $LE/streams/pilot-b
```

## Custody (what the runners enforce)

- **Pilot-B triples** (`cg_role: pilot_development`): run only under purpose `pilot` or `reference`. They are refused
  in a confirmatory spec, in `--mock` and under any other purpose. Every run writes an exposure row (to
  `$LE/assignment/exposures.jsonl`) and needs a private output directory. Rows carry `pilot_development: true` and
  `cg_role: pilot_development`, which the analysis excludes from every confirmatory analysis.
- **The 12 protected DEV composites** (`unseen_combination`): still refused before the freeze.
- **Streams:** withhold both kinds (`learning_eligible: false`, `composed`). They never see the pilot-B addendum,
  because the stream uses `$CFG`.
