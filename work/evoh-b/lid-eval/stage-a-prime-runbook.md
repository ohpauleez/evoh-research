# Stage A′ runbook (A′1–A′3; pre-stage-b-plan §4)

Prepared 2026-12-18 at zero spend: specs built, every step dry-run planned, custody checked with the runners' own
checks. Nothing here has been dispatched. Content-free: commands, counts, caps and ids only.

## Setup

Commands run from `prototypes/evoh-b`. Run only after the full suite passes on the code that will run Stage A′. A′3
and A′4 must share one infrastructure epoch, and nothing under `core/` may change between them.

```
export TMPDIR=${TMP_ROOT} EVOH_ALLOW_RAM_RUNS=1
CFG=../../work/evoh-b/lid-eval/evoh-lid-eval.toml        # [runtime] min_free_disk_gb = 4 (default); program_sub = gpt-6-luna#medium
LE=../../work/evoh-b/lid-eval
PRIV=${HOME}/scratch/evoh-lid-eval-private
SAP=$PRIV/stage-a-prime                                     # private (0700), outside every git work tree and task root
ROOTS="--task-root ../../work/evoh-a-pilot/tasks --task-root ../../work/evoh-p-track/tasks --task-root $PRIV/pool"
```

Each output directory is the directory of its spec (`$SAP/<step>/spec.json`), as in Stage A. Exposure rows go to the
configured log (`$LE/assignment/exposures.jsonl`).

| Step | Eval id | Spec digest | Units | Cap | Parallel | Estimate | Wall (est.) |
|---|---|---|---:|---:|---:|---:|---|
| A′1 probe, `hidden_log` | `aprime-a1-probe` | `8f3c04a0342cb263` | 2,736 | $6.00 | 4 | ≈ $4.0 (range $2.5–6.4) | 2–4 h |
| A′2 probe, `public_probe` (recommended: 21 pilot + 8 cached DEV) | `aprime-a2c-probe` | `843d3683763731e0` | 856 | $5.00 | 4 | ≈ $4.1 (Sol ≈ $3.4) | 1.5–2 h |
| A′2 as planned (21 pilot + 20 DEV): **over its cap, see Decision** | `aprime-a2-probe` | `cad31fa29bc099a2` | 1,144 | ($7.00) | 4 | ≈ $6.2 (Sol ≈ $5.3) | 2–2.5 h |
| A′3 DEV reference, `dev-reference-v2` | `aprime-a3-dev` | `51ccc049718a7fce` | 240 | $5.80 | 4 | ≈ $3.2–3.6 | ≈ 2.5 h |
| A′3 pilot, `h0p` r = 1 | `aprime-a3-pilot` | `9a65adfc80103ea1` | 21 | $1.70 | 2 | ≈ $0.3 | ≈ 0.6 h |

Order: run A′1 and A′2 together (probe mode only), then A′3 DEV and pilot together. That keeps executor units to 6
concurrent with no Maven-heavy probe derivations beside them, so host load cannot cause wall-cap timeouts that would be
scored 0. Peak concurrency is 8 probe workers, each with its own OpenCode service (≈ 0.6 GB RSS each), then 6
executor units. Disk on the 16 GB tmpfs: about 0.2–0.3 GB of workspace per in-flight unit (removed once each row is
written), about 3 MB kept per evaluation run (≈ 0.85 GB for A′3), and small probe records. The 4 GB free-disk floor
stops a run cleanly (exit 5, no restart). Resume it with the same command.

## A′1: probe mode on measurement-only inputs

- **Tasks (81):** the 60 A4 DEV reference tasks (40 fault, 9 raf, 11 logprof) and the 21 pilot-panel tasks (15
  singles, 4 pairs, 2 triples). Purpose `pilot`.
- **Spec settings:** the 4 seed programs; `bounded` and `unbounded`; r = 2. Triage runs at r = 4 on the 20
  composite-cluster tasks (the 6 pilot composites and the 14 pilot singles that are their constituents). Caps:
  `locate_rule_top` 0, `locate_fix_targets` 2 per constituent, `decode_messages` 4, `profiles` 1. Unbounded timeout
  factor 3, so programs get 60 s bounded and 180 s unbounded.
- **Input availability:** all 60 DEV tasks have a reference fix, so all get fix targets. 7 logprof tasks have a profile
  recording; the other profile slots are skipped rows.

Build, as already done:

```
evoh eval probe spec --config $CFG --out $SAP/a1-probe/spec.json --purpose pilot --from tasks \
  --tasks-file $SAP/a1-tasks.txt $ROOTS --input-source hidden_log --replicates 2 --seed 20261219 --eval-id aprime-a1-probe
evoh eval probe run --config $CFG --spec $SAP/a1-probe/spec.json --out $SAP/a1-probe --dry-run --cap-usd 6
```

Dry-run units by program × locality × split (the same for both localities):

| Program | DEV (per locality) | PROSPECTIVE pilot (per locality) | Total (both localities) |
|---|---:|---:|---:|
| `triage_build_log` | 120 | 82 | 404 |
| `decode_diagnostic` | 480 | 168 | 1,296 |
| `locate_entry_points` (`fix_target`) | 240 | 116 | 712 |
| `profile_hotspots` | 120 | 42 | 324 |
| **All** | 960 | 408 | **2,736** |

**Estimate.** Per sub-call (Stage A): bounded ≈ $0.00006, unbounded ≈ $0.0019; unbounded is 97% of the cost.
Assumptions: 2–3 failing records per DEV single (median 2, p90 6), about 5 per pair and 8 per triple; 1–2 fix targets
per constituent at 4 sub-calls each; 1 sub-call per decode input. That gives about 2,000 sub-calls per locality,
≈ $4.0 in total. With records at p90 and 2 fix targets everywhere it is ≈ $6.4, so the cap could stop the run near
the end; a resume continues. Many slots are declared but have no input (decode beyond a task's records, profiles
without a recording); they are `skipped` rows that cost nothing.

Live:

```
evoh eval probe run --config $CFG --spec $SAP/a1-probe/spec.json --out $SAP/a1-probe --cap-usd 6 --parallel 4 --detach
evoh runs status $SAP/a1-probe
```

## A′2: probe mode on public-derived inputs

**Decision for the operator.**
- Only **8** of the 60 A4 DEV tasks have a reusable cached reproduction suite: S1's `cit` cache holds 10 suites, and
  8 match an A4 task's start state.
- Sol probe writing costs a median **$0.16** per attempt, $0.34 at most (from the 10 cached suites).
- The planned set (21 pilot + 20 DEV) therefore needs 33 writer sessions, ≈ $5.3, plus ≈ $1.0 of sub-calls. That is
  ≈ $6.2 against a $5 cap.
- **Recommended:** run the 21 pilot tasks + the 8 cached DEV tasks (`aprime-a2c-probe`), ≈ $4.1 under the $5 cap.
- **Alternative:** the planned 41 tasks (`aprime-a2-probe`) with a $7 cap; the extra ≈ $2 would come from the $4.28
  reserve.
- Both specs are built and planned. In the 41-task spec, the 12 Sol-written DEV tasks are fault tasks taken in
  keyed-hash order (`sha256("aprime-a2:<id>")`).

**Settings (both specs):** `public_probe` input; probe-writer attempts 1; r = 2 (triage r = 4 on the 20
composite-cluster tasks); purpose `pilot`. Cache root: `$LE/streams/s1/cit`. Probe mode derives no locate inputs from
public logs (`locate_rule_top` 0) and no profiles, so only triage and decode run.

**Writer sessions (Sol, `probe_writer` = gpt-6.1-sol#high):**
- Recommended spec: 21 (the pilot tasks; held-out tasks never reuse a cache), ≈ $3.4 (max $7.1 if every task cost the
  most).
- 41-task spec: 33, ≈ $5.3.

```
evoh eval probe spec --config $CFG --out $SAP/a2c-probe/spec.json --purpose pilot --from tasks \
  --tasks-file $SAP/a2-cached-only-tasks.txt $ROOTS --input-source public_probe --probe-attempts 1 --replicates 2 \
  --seed 20261219 --eval-id aprime-a2c-probe
evoh eval probe run --config $CFG --spec $SAP/a2c-probe/spec.json --out $SAP/a2c-probe --dry-run --cap-usd 5
```

Dry-run units (same for both localities):

| Spec | Program | DEV (per locality) | PROSPECTIVE (per locality) | Total (both localities) |
|---|---|---:|---:|---:|
| `aprime-a2c-probe` | `triage_build_log` (2 log slots) | 32 | 164 | 392 |
| | `decode_diagnostic` | 64 | 168 | 464 |
| | **All** | | | **856** |
| `aprime-a2-probe` | `triage_build_log` | 80 | 164 | 488 |
| | `decode_diagnostic` | 160 | 168 | 656 |
| | **All** | | | **1,144** |

Sub-call estimate: about 70% of tasks reproduce. Recommended spec ≈ $0.7; 41-task spec ≈ $1.0.

Live (recommended):

```
evoh eval probe run --config $CFG --spec $SAP/a2c-probe/spec.json --out $SAP/a2c-probe --cap-usd 5 --parallel 4 --detach
evoh runs status $SAP/a2c-probe
# alternative: --spec $SAP/a2-probe/spec.json --out $SAP/a2-probe --cap-usd 7
```

## A′3: DEV reference runs on the new epoch, and `h0p` on the pilot panel

Two evaluations (a spec has one purpose):

- **DEV:** `dev-reference-v2` on the 60 A4 DEV tasks: `h0p` (programs plus hooks) r = 2, `h0p-nohooks` r = 1, `h0`
  r = 1. Purpose `reference`.
- **Pilot:** `h0p` r = 1 on the 21 pilot-panel tasks, composites included. Purpose `pilot`.

```
evoh eval spec --config $CFG --from tasks --tasks-file $LE/evals/a4-reference-tasks.txt --arms dev-reference-v2 \
  --purpose reference --replicates 1 --seed 20261219 --eval-id aprime-a3-dev --out $SAP/a3-dev/spec.json
evoh eval spec --config $CFG --from pool --split PROSPECTIVE --panel pilot --task-root $PRIV/pool --arms h0p \
  --purpose pilot --replicates 1 --seed 20261219 --eval-id aprime-a3-pilot --out $SAP/a3-pilot/spec.json
evoh eval run --config $CFG --spec $SAP/a3-dev/spec.json --out $SAP/a3-dev --dry-run --cap-usd 5.80
evoh eval run --config $CFG --spec $SAP/a3-pilot/spec.json --out $SAP/a3-pilot --dry-run --cap-usd 1.70
```

Planned units:

| Evaluation | Arm | Single | Pair | Triple | Units |
|---|---|---:|---:|---:|---:|
| `aprime-a3-dev` | `h0p` (hooks on) | 120 | | | 120 |
| | `h0p-nohooks` | 60 | | | 60 |
| | `h0` | 60 | | | 60 |
| `aprime-a3-pilot` | `h0p` (hooks on) | 15 | 4 | 2 | 21 |
| **All** | | | | | **261** |

**Cost.** Rows cost ≈ $0.009–0.011 per run in Stage A (singles; $0.014–0.022 for composites), and reported spend was
about 1.2 × the row costs. Hooks add their sub-calls (bounded, ≈ $0.00006 each) and the injected blocks. Estimate:
DEV ≈ $3.2–3.6, pilot ≈ $0.3.

**Caps** use Q5's rule: cap ≥ settled + parallel × ($0.25 + E) + margin, with E = $0.25 for a programs arm. Hooks
raise the envelope's requests from 32 to 72 but not its $0.25 dollar cap, so E is unchanged.
- DEV: 3.2–3.6 + 4 × 0.50 + 0.25 = 5.45–5.85, so the cap is **$5.80** at parallel 4.
- Pilot: 0.3 + 2 × 0.50 + 0.25 = 1.55, so the cap is **$1.70** at parallel 2.
- Total $7.50.

**Wall time.** Stage A means were 130 s per run (h0 and h0p) under host load 25–36. Hooks add about 30–60 s per h0p
run; composites take 190–400 s.
- DEV: (120 × 170 s + 120 × 130 s) / 4 ≈ 2.5 h.
- Pilot: ≈ 0.6 h at parallel 2.
- Running them together: ≈ 2.5 h.

```
evoh eval run --config $CFG --spec $SAP/a3-dev/spec.json --out $SAP/a3-dev --cap-usd 5.80 --parallel 4 --detach
evoh eval run --config $CFG --spec $SAP/a3-pilot/spec.json --out $SAP/a3-pilot --cap-usd 1.70 --parallel 2 --detach
evoh runs status $SAP/a3-dev; evoh runs status $SAP/a3-pilot
```

## A′4: live check of hooks and editor program authoring (a 2-task main-arm stream)

Coordinator decision (2026-12-18): A′2 runs the recommended set (`a2c-probe`: 21 pilot + the 8 DEV tasks with a
cached reproduction suite), within its $5 cap. A′4 is a separate stream directory (never S1′), on the same
infrastructure epoch as A′3: S1's first two tasks, one block, cap $7. Dry-run checked: arm `main`, start tree `h0p`,
`c11_hooks`, `c11_programs` and `lesson_randomization` on, block size 4 (one block of 2 tasks), parallel 2.

```sh
evoh stream --out-dir $LE/streams/a-prime-4 --task gson-fault-6294a2d4a6 --task gson-fault-835016b932 \
  --task-order given --cap-usd 7 --config $CFG --detach --name a-prime-4
```

Run it beside A′3 with A′3 DEV at `--parallel 3` and A′3 pilot at `--parallel 1` (6 executor units in all), after
A′1 and A′2 finish. Its `stream.json` must report the same `infra_epoch` as `aprime-a3-dev/eval.json`.

## Custody (verified with the runners' own checks, 2026-12-18)

- Every spec plans without refusal: routing, the freeze check (non-confirmatory and nothing protected), the
  private-output check (probe outputs are always private) and the exposure preview (0 refusals).
- `frozen_eval.task_protection` and `lid_label.protection` give no reason for every task in every spec: A′1 81, A′2 41
  and 29, A′3 60 and 21.
- Splits are DEV and PROSPECTIVE only. Panels are `pilot` (21) and none (DEV). 0 evaluation-only tasks, so no DEV
  composite. No HOLDOUT, confirmatory-panel or `probe_only` task.
- The pilot tasks run with purpose `pilot`; the A′1/A′2 DEV tasks also run under `pilot`; A′3's DEV tasks run under
  `reference`.

## Afterwards (zero spend)

```
# 1. Analysis-time labels (pilot mode: no --confirmatory; pilot and ordinary DEV rows only). Private output.
evoh lid-eval label --probe $SAP/a1-probe --probe $SAP/a2c-probe --eval $SAP/a3-dev --eval $SAP/a3-pilot \
  $ROOTS --out $SAP/labels/aprime-labels.jsonl

# 2. Threshold refit for the new epoch (DEV rows of A'3; prefix length k, primary representation, C1 margin).
mkdir -p $LE/checkpoint-a-prime
evoh lid-eval calibrate --reference $SAP/a3-dev --eval $SAP/a3-pilot --out $LE/checkpoint-a-prime/lid_thresholds.proposed.json \
  --note "Stage A' refit (A'3 DEV reference on the new epoch + pilot)"

# 3. Checkpoint (feasibility only). The epoch is the one A'3 ran on; add A'4's stream for criterion 4 once it ran.
EPOCH=$(python3 -c "import json; print(json.load(open('$SAP/a3-dev/eval.json'))['infra_epoch'])")
evoh lid-eval checkpoint --eval $SAP/a3-dev --eval $SAP/a3-pilot --probe $SAP/a1-probe --probe $SAP/a2c-probe \
  --labels $SAP/labels/aprime-labels.jsonl --epoch $EPOCH --stream $LE/streams/a-prime-4 \
  --out $LE/checkpoint-a-prime
```

If A′2 runs as planned, use `$SAP/a2-probe` in place of `$SAP/a2c-probe`. Copy only content-free summaries
(`probe.json`, `eval.json` totals, `summary.md`) into `$LE/evals/`; rows and private records stay under `$SAP`.
