# Stage B runbook (freeze, streams S1′/S2/F′, confirmatory evaluation and probe, labels, analysis)

Prepared at zero spend after the re-qualification ([pre-stage-b-decisions.md](pre-stage-b-decisions.md), results log
up to the persistent-private-dir change). Nothing here has run live. Content-free: commands, counts, caps and ids
only. Sources: [pre-registration](protocol/preregistration.md) §2, §5, §6, §8, §10, §11;
[re-qualification checkpoint](checkpoint-requal/checkpoint.md); [README](README.md) (Conditions, Budget and staging,
Instructions); the [Stage A′ runbook](stage-a-prime-runbook.md) (command style).

Items marked **Unverified** could not be checked at zero spend before the freeze; the reason is given each time. The
verification record and the open questions for the operator are at the end.

## Staged execution as run (2026-12-20; overrides the track plan below where they differ)

Stage B runs in operator-approved slices ([results/stage-b/](results/stage-b/): [slice 1](results/stage-b/slice-1.md),
[slice 2](results/stage-b/slice-2.md)). After a slice, registered parts may only be run, reordered or dropped.

- **Dropped (slice 2):** best-of-4, prep and the paused recursion (step 3b; RET-2 not computed, PROC-1 descriptive), and
  the `stock` and `h0p-nohooks` arms. The seed-arm evaluation is `evals/arms-stageb-seed.json` (`h0` r 3, `h0p` r 4,
  `h0p-unbounded` r 3) on 148 tasks (`.evoh-private/stage-b/lists/seed-eval-tasks.txt`): 1,480 runs.
- **Slice 3 (2026-12-21):** `stock` and `h0p-nohooks` run on the 60 DEV tasks only
  (`evals/arms-stageb-dev-lidarms.json`, r = 2, id `stageb-conf-bo4`, `$CONF/eval-dev-lidarms`), because the frozen
  `staging.test_inputs` need them for the five similarity-based tests. **Also dropped:** `s1-lessons`, the stream arms'
  DEV runs (the stream-arm evaluation is `s1` + `s1-noprog` on the 64 confirmatory + 12 HOLDOUT tasks), F′, the realism
  probe. **Deferred:** S2.
- **Probe:** `$CONF/probe-s1` (`stageb-s1-probe`, all 60 DEV tasks, the confirmatory and probe-only panels), complete.
- **Spec builders** (`evoh eval spec`, `evoh eval probe spec`) do not record the routing manifests: add
  `manifests` (the DEV-composites addendum) and `pool_manifests` (main and probe-only) to `spec.json` before the
  first run, as done for every Stage B spec so far.
- **Resume the seed-arm evaluation** (it skips finished units):
  `evoh eval run --config $CFG --spec $CONF/eval/spec.json --out $CONF/eval --cap-usd 30 --parallel 6 --detach`.
- **Resume S1′ in the foreground**, because a `--detach` on its directory exits on slice 1's COMPLETE marker. Raise
  `--max-blocks` to the last block that can finish in the window (block 4 = `--max-blocks 4`; 9 blocks in all):
  `evoh stream --out-dir $LE/streams/s1p $(task flags from streams/s1p-tasks.txt) --task-order given --warmup-blocks 2
  --max-blocks N --parallel 2 --cap-usd <cumulative cap> --config $CFG`. `evoh runs status` then lags; read
  `streams/s1p/heartbeat.json` and `state/CURRENT`.
- **Slice analysis:** `evoh lid-eval analyze --confirmatory --freeze $LE/protocol/freeze.json --probe $CONF/probe-s1
  [--eval $CONF/eval when complete] --labels <labels> --slice --slice-name slice-N --prior-slice
  $LE/results/stage-b/slice-1/results.json --out $CONF/analysis-sN`. Pass `--stream` only for a stream that has run
  all its blocks: slice mode does not check stream completeness (slice-1 deviation, CAUS-2).
- **Release preparation (2026-12-22):** result data and stream directories deleted; the pools re-sealed for publication (their manifest digests now differ from those the frozen analysis spec declares, so the frozen confirmatory analysis would refuse them; that analysis needed the deleted rows anyway). See `../DATA.md`.
- **Closed (2026-12-22):** S2 dropped; slice 4 decided CAUS-2 with `--stream $LE/streams/s1p`; the final analysis
  ran without `--slice`, with `--prior-slice` for slices 1, 3a, 3b and 4 and every evaluation (`$CONF/eval`,
  `$CONF/eval-dev-lidarms`, `$CONF/eval-streams`), the probe and all four label files
  ([results/stage-b/final.md](results/stage-b/final.md)).
- **Labels** for executor runs: `evoh lid-eval label --confirmatory --freeze $LE/protocol/freeze.json --eval $CONF/eval
  $ROOTS --out $CONF/labels/<name>.jsonl`.

## Tracks at a glance

| Step | Track | Output | Parallel | Cap | Wall (estimate) | Starts |
|---|---|---|---:|---:|---|---|
| 1 | Freeze | `protocol/freeze.json` | – | $0 | < 1 h | after the operator's go (step 0) |
| 2 | S1′ (main arm, 29 tasks) | `streams/s1p` | 2 | $104 | 30–75 h (likely 1.5–2 days) | after the freeze |
| 2 | S2 (main arm, 20 tasks, own seed) | `streams/s2` | 2 | $70 | 20–50 h | with S1′ |
| 2 | F′ (faithful arm, 16 tasks) | `streams/fp` | 2 | $58 | 16–40 h | with S1′ |
| 4a | Confirmatory probe, `hidden_log` | `$CONF/probe` | 2 | $8 | 8–10 h | when the first stream completes |
| 4b | Realism subset, `public_probe` | `$CONF/probe-public` | 2 | $10 | 3–4 h | when the second stream completes |
| 3 | Confirmatory evaluation | `$CONF/eval` | 6 (4 while a probe track runs) | $62 | ≈ 36 h at 6 | when all three streams are complete |
| 3b | Best-of-4, prep, paused recursion | – | ≤ 6 | $80 | – | **blocked: not implemented** (step 3b) |
| 5 | Labels, analysis, verdict | `$CONF/labels`, `results/stage-b/` | – | $0 | < 2 h | when 3 and 4 are complete |

Concurrency stays at **6 workers or fewer across all tracks** (decision 5): a stream's `--parallel` counts its
concurrent tasks (pilot B's accounting), an evaluation's or probe run's `--parallel` its concurrent units. Total
wall time about 2.5–4 days.

## Setup (every shell, also after a restart)

The commands use bash arrays: run them in `bash`.

```bash
cd ${REPO_ROOT}/prototypes/evoh-b
source .venv/bin/activate
export TMPDIR=${TMP_ROOT} EVOH_ALLOW_RAM_RUNS=1
export LE=../../work/evoh-b/lid-eval
export CFG=$LE/evoh-lid-eval.toml       # [stream] start_tree = "h0p"; lesson_randomization on; [runtime] min_free_disk_gb 4 (default)
export PRIV=${TMP_ROOT}  # RAM-backed: development data and the two pool extractions (lost on restart)
export CONF=${REPO_ROOT}/.evoh-private/stage-b   # persistent, git-ignored, 0700: confirmatory private outputs
MANS="--manifest ../../work/evoh-p-track/assignment/manifest.json --manifest ../../work/evoh-p-track/assignment/addendum-2026-12-07-logprof.json --manifest ../../work/evoh-b/assignment/addendum-2026-12-08-evoh-b.json --manifest $LE/assignment/addendum-2026-12-17-dev-composites.json"
PMANS="--pool-manifest $LE/assignment/pool-manifest.json --pool-manifest $LE/assignment/probe-pool-manifest.json"
ROOTS="--task-root ../../work/evoh-a-pilot/tasks --task-root ../../work/evoh-p-track/tasks --task-root $LE/tasks/dev-composites --task-root $PRIV/pool --task-root $PRIV/probe-pool"

# Stream task lists: S1′ = streams/s1p-tasks.txt (29 ids, in order); S2 = its lines 1-20 reversed; F′ = its lines 1-16
mapfile -t S1P < <(grep -v '^#' $LE/streams/s1p-tasks.txt | sed '/^$/d')
[ ${#S1P[@]} -eq 29 ] || echo "STOP: expected 29 S1′ tasks, got ${#S1P[@]}"
T_S1P=(); for t in "${S1P[@]}"; do T_S1P+=(--task "$t"); done
T_S2=();  for ((i=19; i>=0; i--)); do T_S2+=(--task "${S1P[$i]}"); done
T_FP=();  for t in "${S1P[@]:0:16}"; do T_FP+=(--task "$t"); done
STREAM=(--config $CFG --task-order given --parallel 2 --warmup-blocks 2)

# The frozen analysis hash (empty before step 1)
HASH=$( [ -f $LE/protocol/freeze.json ] && python3 -c "import json; print(json.load(open('$LE/protocol/freeze.json'))['analysis_code_sha256'])" )
```

`MANS` names the three configured split manifests plus the DEV-composites addendum (it routes the 12 protected DEV
composites as evaluation-only), because `--manifest` replaces the configured list. **Unverified:** that
`--manifest` replaces rather than extends the list (passing all four is correct either way).

## Step 0: preconditions (operator)

**0.1 Explicit go.** The operator's go for the freeze and Stage B, written as a line in the results log of
`pre-stage-b-decisions.md` (date, time, scope). Nothing below runs without it.

**0.2 Tests on the code that will be frozen.** The code changed after the last full run (persistent private
directory, 2026-12-20), and the README requires the complete suite before any spend:

```bash
(cd plugin && bun run typecheck && bun run test)
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q
```

All must pass (the last full run: 2,457 passed, 5 skipped, 1 xfailed; plugin 72/72).

**0.3 Commit the `.gitignore` rule and this round's work.** `frozen_eval.persistent_private_dir_ok` accepts
`.evoh-private/` only while a `.gitignore` rule **committed in HEAD** ignores it, the directory is 0700, holds no
tracked file and has no symlink on its path. Today the line `/.evoh-private/` is in the working tree only (`M
.gitignore`), so every confirmatory run would be refused.

```bash
cd ${REPO_ROOT}
git add .gitignore
git add <this round's code, tests and documents: prototypes/evoh-b, docs/, the lid-eval documents and protocol files>
git commit -m "evoh-b LID evaluation: pre-Stage-B round (decisions 1-5, final epoch, re-qualification, persistent private dir)"
git show HEAD:.gitignore | grep -x '/.evoh-private/'    # must print the line
git check-ignore -q .evoh-private && stat -c '%a' .evoh-private   # must print 700
git ls-files .evoh-private | wc -l                       # must print 0
cd prototypes/evoh-b
```

Stage paths explicitly (never `git add -A`). Leave out the stream run directories `work/evoh-b/lid-eval/streams/*/`
(3.6 GB of DEV run evidence today; S1′, S2 and F′ add about 12 GB) and `assignment/exposures.jsonl.lock`. Whether the
sealed archives (`*.tar.zst`, held-out contents) and the protected DEV-composite bundles (`tasks/dev-composites/`)
belong in git is an operator decision; this runbook does not need them committed.

**0.4 Infrastructure epoch.** The streams must run on `epoch:59339914119c935a` (no harness-digest file may have
changed since the re-qualification):

```bash
evoh stream "${STREAM[@]}" --out-dir ${TMP_ROOT}/stage-b-dry/s1p "${T_S1P[@]}" --cap-usd 104 --dry-run | grep '"infra_epoch"'
# expect:  "infra_epoch": "epoch:59339914119c935a",
```

Any other epoch: stop. The code under the harness digest has changed, and the re-qualification no longer covers it.

**0.5 Free disk.**

```bash
df -h /tmp "${XDG_DATA_HOME:-$HOME/.local/share}" ${REPO_ROOT}
```

The RAM filesystem (`/tmp`, executor workspaces under `$XDG_DATA_HOME/evoh/ws`) needs **≥ 10 GiB free** at the start;
the runners stop below 4 GiB (step 6). The repository disk needs **≥ 40 GB**: the stream directories (about 12 GB)
and the evaluation records (about 3 MB per run, about 12 GB). Executor workspaces are placed outside the repository
automatically (`launcher.ensure_outside_repo_workspace_root`), so they are on the RAM filesystem.

**0.6 Storage.**

| What | Where | Survives a sandbox restart |
|---|---|---|
| Development data, the main pool and probe-pool extractions | `${TMP_ROOT}` (`$PRIV`) | no (re-extract from the sealed archives) |
| Confirmatory private outputs: specs, task lists, evaluation and probe directories with their private records, labels, the analysis working directory | `${REPO_ROOT}/.evoh-private/stage-b` (`$CONF`, 0700) | yes |
| Stream directories, exposure log, freeze record, arms file, content-free results | the repository (`$LE/...`) | yes |
| Executor workspaces, writable Maven repository, `${TMP_ROOT}`, supervisors | RAM | no |

```bash
mkdir -m 700 -p $CONF/lists
```

A crash restarts the RAM-backed sandbox: everything outside the repository and `.evoh-private` is lost. Every run
below is resumable from its directory (step 6, crash recovery).

## Step 1: freeze

After the freeze nothing in the analysis may change (`core/lid_eval*.py`, `core/lid_label.py`,
`core/lid_probe_analysis.py`, `core/lesson_randomization.py`, the hashed functions, `analysis_spec.json`,
`lid_thresholds.json`; prereg §11) except a bug fix that a new test demonstrates. Such a fix gets a new hash and a
**new, separate** freeze record (`evoh lid-eval freeze --out protocol/<new name>.json`; the original is never
overwritten); the report gives the original and the fixed results, the reason and the date (prereg §10).

**1.1 Adopt the re-qualification thresholds** (`prefix_abstract`, k = 11, Condition-1 margin 0.0434, LID-1 AUC 0.734;
`provisional: false` already):

```bash
cp $LE/checkpoint-requal/lid_thresholds.proposed.json $LE/protocol/lid_thresholds.json
python3 -c "import json; d = json.load(open('$LE/protocol/lid_thresholds.json')); assert d['provisional'] is False and d['primary_representation'] == 'prefix_abstract' and d['prefix_k'] == 11 and d['condition1_margin']['margin'] == 0.0434; print('thresholds ok, digest', d['digest'])"
```

**1.2 Apply the design rule's spec changes and declare the inputs.** No command applies them: `evoh lid-eval spec`
writes the *default* spec and would lose the v6 settings, so do not use it. The edit below keeps the file's format
(`indent=1`, sorted keys). It applies the checkpoint's "spec changes before the freeze", the scope that the
re-qualification checkpoint pre-declared (criterion 3: no stream program edits), and the inputs §2 and §11 require
(arms, replicates and the two pool manifests are already declared):

```bash
python3 - <<'EOF'
import json
le = "../../work/evoh-b/lid-eval"; p = f"{le}/protocol/analysis_spec.json"
d = json.load(open(p))
assert d["holm_weights"] is None and d["lid2"]["extra_heldout_panels"] == [] and d["inputs"]["confirmatory_eval_ids"] is None
d["holm_weights"] = {"C1-NI": 1.0, "CG-1": 1.0, "LID-2": 6.0, "LID-3a": 1.0, "LID-3b": 1.0, "LID-4": 1.0, "LID-5": 1.0}
d["lid2"]["extra_heldout_panels"] = ["probe_only"]
d["verdict_scope"] = "seed programs plus hooks"
d["inputs"]["confirmatory_eval_ids"] = ["stageb-conf-eval", "stageb-conf-bo4", "stageb-conf-prep", "stageb-conf-rec"]
d["inputs"]["confirmatory_probe_ids"] = ["stageb-conf-probe", "stageb-conf-probe-public"]
d["inputs"]["dev_reference_tasks"] = sorted(l.strip() for l in open(f"{le}/evals/a4-reference-tasks.txt") if l.strip() and not l.startswith("#"))
assert len(d["inputs"]["dev_reference_tasks"]) == 60
open(p, "w").write(json.dumps(d, indent=1, sort_keys=True) + "\n")
EOF
```

- `stageb-conf-bo4`, `-prep` and `-rec` are declared now because ids cannot be added after the freeze. An id that
  never runs is harmless: the analysis refuses only *undeclared* ids.
- The probe ids are listed in the order the analysis should read them: `hidden_log` first (LID-2, LID-5 and LID-3b use
  "declared probe evaluations in their declared order first").
- Every DEV single that any confirmatory row uses must be in `dev_reference_tasks`, or the analysis refuses. Checked:
  the ancestry groups of all 12 DEV composites map to tasks inside the 60, and the realism subset's 8 DEV tasks are
  among them.
- `ret2.learning_cost_usd` stays `{}`; see the open questions.

**1.3 Validate and preview the hash:**

```bash
.venv/bin/python -c "from pathlib import Path; from core.lid_eval_analysis import load_spec; s = load_spec(Path('$LE/protocol/analysis_spec.json')); print(s['holm_weights']['LID-2'], s['lid2']['extra_heldout_panels'], s['verdict_scope'], len(s['inputs']['dev_reference_tasks']))"
evoh lid-eval hash
```

**1.4 Write the freeze record** (once; `write_freeze` refuses an existing file):

```bash
evoh lid-eval freeze --note "Stage B freeze: re-qualification thresholds (prefix_abstract, k = 11, C1 margin 0.0434); S2-40 with weighted Holm (LID-2 weight 6); scope seed programs plus hooks; inputs stageb-conf-*; stream epoch epoch:59339914119c935a"
HASH=$(python3 -c "import json; print(json.load(open('$LE/protocol/freeze.json'))['analysis_code_sha256'])")
[ "$HASH" = "$(evoh lid-eval hash)" ] && echo "freeze ok: $HASH"
```

**Unverified:** `freeze` was not run (it writes the record once); its flags are checked with `--help`.

**1.5 Record the freeze.** Fill the placeholders in prereg §11: the hash, the date (`created` in `freeze.json`), the
thresholds digest (`digest` in `lid_thresholds.json`, `439bb10d…`), and the declared inputs (the ids above, the
60-task DEV reference list, the arms, and the replicates in the following table).

| Replicates | DEV reference | Held-out | Probe |
|---|---:|---:|---|
| `h0p` | 4 | 4 | – |
| Other arms | 3 | 3 | – |
| Probe units | – | – | 2, triage 4 on composite clusters |

Add a results-log line in `pre-stage-b-decisions.md`. The operator commits `protocol/freeze.json`,
`protocol/analysis_spec.json`, `protocol/lid_thresholds.json` and the pre-registration **before steps 3 and 4 open
the panels**.

## Step 2: streams on the final epoch (S1′, S2, F′)

DEV tasks only: the runner withholds every DEV composite and pilot-development composite. All three streams share the
settings below; only the task list, the arm and S2's seed differ.

- **S1′:** main arm, start tree `h0p` (configuration), the 29 tasks of `streams/s1p-tasks.txt` in order.
- **S2:** main arm, lines 1–20 reversed. Its own seed is set with **`--seed 2`**: identity `seed` 2, origin `flag`.
  S1′ and F′ keep `[stream] seed` 0 from the configuration, as Stage A's S1 and F did.
- **F′:** `--arm faithful`, lines 1–16 in order.
- **`--warmup-blocks 2`** (a coordinator choice for the operator to confirm). With the default of 3 warm-up blocks,
  S1′ publishes state versions after tasks 2, 4, 6, 10, 14, 18, 22, …, so no S1′ state exists after task 16 (PROC-1:
  F′ against S1′ after its 16th task) or after task 20 (S2 against S1′ after its 20th). With 2 warm-up blocks, S1′'s
  blocks are 2, 2, 4, 4, 4, 4, 4, 4, 1 tasks: **`v0005` is the state after task 16 and `v0006` after task 20**. F′
  gets 2, 2, 4, 4, 4 tasks and S2 gets 2, 2, 4, 4, 4, 4. This changes no test, arm or hypothesis.

**2.1 Dry runs (zero spend; checked 2026-12-19).**

```bash
evoh stream "${STREAM[@]}" --out-dir ${TMP_ROOT}/stage-b-dry/s1p "${T_S1P[@]}" --cap-usd 104 --dry-run
evoh stream "${STREAM[@]}" --out-dir ${TMP_ROOT}/stage-b-dry/s2 "${T_S2[@]}" --seed 2 --cap-usd 70 --dry-run
evoh stream "${STREAM[@]}" --out-dir ${TMP_ROOT}/stage-b-dry/fp --arm faithful "${T_FP[@]}" --cap-usd 58 --dry-run
```

Expected results:

- S1′: 9 blocks; cumulative tasks 2, 4, 8, 12, 16, 20, 24, 28, 29.
- S2: 6 blocks, 20 tasks; the first block is `gson-fault-6e19b3708e`, `gson-c616243d1d`; the last task is
  `gson-fault-6294a2d4a6`.
- F′: 5 blocks, 16 tasks; arm `faithful`.
- All three streams: epoch `epoch:59339914119c935a`; `c11_programs`, `c11_hooks` and `lesson_randomization` on;
  base runs 2; k = 1.

**2.2 Launch (detached; 6 workers in all).**

```bash
evoh stream "${STREAM[@]}" --out-dir $LE/streams/s1p "${T_S1P[@]}" --cap-usd 104 --detach --name s1p
evoh stream "${STREAM[@]}" --out-dir $LE/streams/s2 "${T_S2[@]}" --seed 2 --cap-usd 70 --detach --name s2
evoh stream "${STREAM[@]}" --out-dir $LE/streams/fp --arm faithful "${T_FP[@]}" --cap-usd 58 --detach --name fp
for s in s1p s2 fp; do python3 -c "import json; print('$s', json.load(open('$LE/streams/$s/stream.json'))['identity']['infra_epoch'])"; done
```

**2.3 Status, stop, resume.**

```bash
for s in s1p s2 fp; do evoh runs status $LE/streams/$s; done   # heartbeat, liveness, marker, last log line, blocks, spend
evoh runs stop $LE/streams/<s1p|s2|fp>                         # SIGTERM to the supervisor group, 60 s grace, then SIGKILL; marks STOPPED
# Resume: run the launch line again, unchanged (same tasks, order, --seed, --warmup-blocks, --parallel; only the cap may differ).
```

Exit codes:

- 0: finished, `COMPLETE`.
- 1: a crash; the supervisor resumes after 60 s and gives up after 3 crashes in a row with no new committed block.
- 2: refused (definition mismatch, corruption, lock).
- 3: spend cap.
- 4: provider credentials.
- 5: disk low (`DISK_LOW.json`).

Codes 2–5 stop the supervisor.

**2.4 Wall time.** Hard blocks take 2–5 h per wave of 2 tasks (Stage A's S1: 2.5–5.5 h per block of 2; its first two
blocks took about 5 h). A block of 4 at parallel 2 is two waves.

| Stream | Waves | Wall |
|---|---:|---|
| S1′ | 15 | 30–75 h |
| S2 | 10 | 20–50 h |
| F′ | 8 | 16–40 h |

Expect the lower half: tasks that pass their base runs skip the editors.

**2.5 When all three are complete,** record the champions and the facts the analysis and the report need:

```bash
for s in s1p s2 fp; do echo "$s $(cat $LE/streams/$s/state/CURRENT) $(ls $LE/streams/$s/COMPLETE $LE/streams/$s/STOPPED 2>/dev/null)"; done
ls $LE/streams/s1p/state          # v0005 = S1′ after task 16 (PROC-1), v0006 = after task 20 (S2 comparison)
.venv/bin/python -c "import json; from pathlib import Path; from core.lid_eval_analysis import stream_program_edits, stream_task_costs; d = [Path('$LE/streams/' + s) for s in ('s1p', 's2', 'fp')]; print(json.dumps({'edits': stream_program_edits(d), 'costs': stream_task_costs(d)}, indent=1))"
```

Write the following in the results log:

- the final version of each stream and its research champion;
- S1′'s `v0005` and `v0006`;
- cost per task (go criterion 4: ≤ $6);
- whether any stream wrote or edited a program.

If `any_program_edit` is true, the scope frozen in step 1 no longer matches the streams. Report it as a data event
(§10) beside the verdict (see the open questions). Otherwise program authoring was **not exercised** (decision 5).

## Step 3: confirmatory evaluation (after the three streams are complete)

**3.1 Main pool** (re-extract after any restart; idempotent, every bundle digest verified):

```bash
evoh pool verify --config $CFG --manifest $LE/assignment/pool-manifest.json --archive $LE/pool.tar.zst --extract-to $PRIV/pool
# expect manifest_ok, archive_ok, digests_ok true; digest_mismatches 0
```

**Unverified:** not run here, because the sealed archives were not opened. The flags are checked with `--help`, and
the incident recovery of 2026-12-19 used the same command.

**3.2 Task lists** (ids only, from the committed manifests; checked: 60 / 12 / 12 / 64 / 59 / 45 / 8):

```bash
.venv/bin/python - <<'EOF'
import json, os
from pathlib import Path
from core.config import load_config
from core.user_manifest import load_split_index
LE = Path("../../work/evoh-b/lid-eval").resolve(); CONF = Path(os.environ["CONF"])
cfg = load_config(LE / "evoh-lid-eval.toml")
idx = load_split_index([Path(m) for m in cfg.section("paths")["manifests"]] + [LE / "assignment/addendum-2026-12-17-dev-composites.json"])
dev = [l.strip() for l in open(LE / "evals/a4-reference-tasks.txt") if l.strip() and not l.startswith("#")]
dev_comp = sorted(t for t, i in idx.infos.items() if i.cg_role == "unseen_combination")
holdout = sorted(t for t, i in idx.infos.items() if str(i.split).endswith("HOLDOUT"))
pool = json.load(open(LE / "assignment/pool-manifest.json"))["rows"]
conf = [r["task_id"] for r in pool if r.get("panel") == "confirmatory"]
conf_singles = [r["task_id"] for r in pool if r.get("panel") == "confirmatory" and r.get("kind") == "single"]
probe_only = [r["task_id"] for r in json.load(open(LE / "assignment/probe-pool-manifest.json"))["rows"]]
cached_dev = sorted(set(dev) & {p.name for p in (LE / "streams/s1/cit").iterdir()})
n = (len(dev), len(dev_comp), len(holdout), len(conf), len(probe_only), len(conf_singles), len(cached_dev))
assert n == (60, 12, 12, 64, 59, 45, 8), n
w = lambda name, ids: (CONF / "lists" / name).write_text("\n".join(ids) + "\n")
w("conf-eval-tasks.txt", dev + dev_comp + holdout + conf)                # 148
w("conf-probe-tasks.txt", dev + dev_comp + holdout + conf + probe_only)  # 207
w("realism-tasks.txt", cached_dev + conf_singles)                        # 53
print("ok", n)
EOF
```

**3.3 Arms.** The arms the pre-registration declares for the executor-mode evaluation: the LID arms `stock`, `h0`,
`h0p`, `h0p-nohooks`, `h0p-unbounded`, `s1`, `s1-noprog` and `s2`, plus `s1-lessons` (README: "every arm also runs
on the DEV reference set").

- **Stream arms:** S1′'s and S2's **final** state versions, `research-champion`, with fallback `h0p` (if S1′ admits
  nothing, S1\* is H0p plus its frozen bank, prereg §12). The A8 checkpoint arm is the precedent.
- **`s1-noprog`:** the same champion with its programs stripped.
- **`s1-lessons`:** the same champion with the lessons visibility arm forced and its frozen bank.

```bash
S1V=$(realpath $LE/streams/s1p)/state/$(cat $LE/streams/s1p/state/CURRENT)
S2V=$(realpath $LE/streams/s2)/state/$(cat $LE/streams/s2/state/CURRENT)
S1V=$S1V S2V=$S2V python3 - > $LE/evals/arms-stageb.json <<'EOF'
import json, os
champ = lambda v: {"state": v, "select": "research-champion", "fallback": "h0p"}
s1, s2 = os.environ["S1V"], os.environ["S2V"]
arms = [
 {"name": "stock", "tree": "h0", "stock": True, "replicates": 3},
 {"name": "h0", "tree": "h0", "programs": False, "visibility_arm": "none", "replicates": 3},
 {"name": "h0p", "tree": "h0p", "programs": True, "hooks": True, "visibility_arm": "none", "replicates": 4},
 {"name": "h0p-nohooks", "tree": "h0p", "programs": True, "hooks": False, "visibility_arm": "none", "replicates": 3},
 {"name": "h0p-unbounded", "tree": "h0p", "programs": True, "hooks": True, "program_locality": "unbounded", "visibility_arm": "none", "replicates": 3},
 {"name": "s1", "tree": champ(s1), "programs": True, "visibility_arm": "none", "replicates": 3},
 {"name": "s1-noprog", "tree": champ(s1), "programs": False, "strip_programs": True, "visibility_arm": "none", "replicates": 3},
 {"name": "s2", "tree": champ(s2), "programs": True, "visibility_arm": "none", "replicates": 3},
 {"name": "s1-lessons", "tree": champ(s1), "programs": True, "bank": True, "visibility_arm": "lessons", "replicates": 3},
]
print(json.dumps({"arms": arms}, indent=1))
EOF
```

**Replicates and interleaving.** The runner sets replicates per arm, not per split, so one spec cannot give DEV
`h0p` 4 and held-out `h0p` 3. This runbook uses **one interleaved spec** with `h0p` r = 4 and every other arm
r = 3 on all 148 tasks. That meets every pre-registered bound: DEV `h0p` ≥ 4, other LID arms ≥ 2, held-out 3
(`inputs.replicates`). It also interleaves DEV and held-out runs by construction (§2), at about $7 more than the
minimum.

- **Tasks:** 60 DEV reference singles; 12 DEV composites (CG-1, CG-M; never run before); 12 HOLDOUT (secondary set,
  RET-1 by set); the confirmatory panel (45 singles, 14 pairs, 5 triples).
- **Units:** 148 × (4 + 8 × 3) = **4,144**.
- **Two-spec alternative** (DEV `h0p` 4, others 2; held-out 3; 3,576 units, about $7 less): both specs launched
  together. It interleaves only in time.

**3.4 Spec and dry run** (needs the freeze record; refused before it, as checked):

```bash
mkdir -m 700 -p $CONF/eval
evoh eval spec --config $CFG --from tasks --tasks-file $CONF/lists/conf-eval-tasks.txt $MANS $PMANS $ROOTS \
  --arms $LE/evals/arms-stageb.json --purpose confirmatory --confirmatory --analysis-code-sha256 $HASH \
  --replicates 3 --seed 20261221 --eval-id stageb-conf-eval --out $CONF/eval/spec.json
evoh eval run --config $CFG --spec $CONF/eval/spec.json --out $CONF/eval --dry-run --cap-usd 62
```

The dry run must show all of the following:

- `status: planned`, 4,144 units, `exposure_refusals_preview` empty, `analysis_code_check` ok;
- tasks by split: DEV 72 (60 + 12 composites), HOLDOUT 12, PROSPECTIVE 64 (panel `confirmatory`);
- `state_versions`: S1′'s and S2's final versions;
- `s1-noprog` with `strip_programs`; `s1-lessons` with `bank` and visibility `lessons`.

**Unverified:**

- The confirmatory build and dry run, because both refuse before the freeze.
- Routing of mixed-source tasks (`--from tasks` with four manifests, two pool manifests and the DEV-composites task
  root), including where the two base-manifest DEV composites' bundles live.
- The same arm file and builder **were** checked on the 60 DEV tasks (purpose `reference`, Stage A's S1 state as a
  stand-in): 1,500 units, arms parsed as intended.

**3.5 Launch.**

```bash
evoh eval run --config $CFG --spec $CONF/eval/spec.json --out $CONF/eval --cap-usd 62 --parallel 6 --detach   # --parallel 4 while a probe track (step 4) still runs
evoh runs status $CONF/eval
```

- **Cost:** ≈ $54. Earlier rows cost $0.0095–0.0134 per run; composites cost about $0.02. DEV: 1,680 runs × $0.011;
  held-out: 2,464 runs × $0.0145.
- **Cap $62:** the estimate, plus 6 × $0.50 of in-flight reservation (Q5's rule), plus the $0.25 margin, plus about
  $4 for variance.
- **Wall:** about 36 h at parallel 6 (DEV ≈ 150 s, held-out singles ≈ 170 s, composites ≈ 300 s per run).
- **Unverified:** raising `--parallel` from 4 to 6 on a resume. Stop, then resume with the new value; if the runner
  refuses, keep 4.

**3b. Best-of-4, prep and paused recursion: blocked.** The declared arms are:

| Arm | Design |
|---|---|
| `bo4:h0p`, `bo4:s1` | best-of-4 with Fitness v2 gates and the Sol selector (RET-2: `s1` − `bo4:h0p`) |
| `prep:s1`, `prep:f` | one Opus `#high` session from the frozen library, then 2 runs (PROC-1) |
| `rec:s1`, `rec:f` | main recursion from S1′'s frozen state after task 16 (`v0005`) vs faithful recursion with F′'s library, learning paused, on 8 headroom composites; $40 (decision 5) (PROC-1) |

They need the "Phase 0b" modes of `evoh eval`, which **do not exist**: `core/frozen_eval.py` has
`ARM_MODES = ("executor",)` ("later: best-of-n …, prep, paused recursion").

- **What building them involves:** implementation, tests and a review. Then check that `evoh lid-eval hash` still
  equals `$HASH` and that a stream dry run still reports `epoch:59339914119c935a` (`frozen_eval.py` is outside both).
  Then run them with eval ids `stageb-conf-bo4`, `stageb-conf-prep` and `stageb-conf-rec`, purpose `confirmatory`,
  outputs under `$CONF/`.
- **HOLDOUT limit:** a HOLDOUT group serves **at most 3 evaluation ids** (`MAX_HOLDOUT_EVALUATIONS = 3`), and steps
  3 and 4a use 2. Keep HOLDOUT out of these runs, or let only one of them use it.
- **If they are not built:** RET-2 and PROC-1 cannot be computed. A secondary test that cannot be computed counts as
  p = 1, and PROC-1 is descriptive.

## Step 4: confirmatory probe mode (S2-40 design)

The probe uses the seed programs and does not depend on the streams. It runs once the freeze exists, using the
workers that a finished stream frees.

**4.1 Probe-only panel** (sealed; the extraction may stay in RAM and is re-extracted after a restart):

```bash
evoh pool verify --config $CFG --manifest $LE/assignment/probe-pool-manifest.json --archive $LE/probe-pool.tar.zst \
  --base-manifest $LE/assignment/pool-manifest.json --extract-to $PRIV/probe-pool
# expect manifest_ok, archive_ok, addendum_ok, rows_ok, digests_ok true
```

Step 3.1's extraction of the main pool must exist too. **Unverified:** not run (sealed archive).

**4a. `hidden_log`.** The 60 DEV reference tasks, the 12 DEV composites, HOLDOUT (12), the confirmatory panel (64)
and the probe-only panel (40 singles, 19 pairs): 207 tasks (§2 "Interleaving", the S2-40 design of §8). Settings:

- all four seed programs, in both localities with equal deadlines (factor 3 for both);
- r = 2, and triage r = 4 on every composite and its constituents (the default `--replicates-by-program
  triage_build_log=4 --replicates-scope composite_clusters`);
- `locate_rule_top` 0, the other slot defaults.

```bash
mkdir -m 700 -p $CONF/probe $CONF/probe-public
evoh eval probe spec --config $CFG --out $CONF/probe/spec.json --purpose confirmatory --confirmatory \
  --analysis-code-sha256 $HASH --from tasks --tasks-file $CONF/lists/conf-probe-tasks.txt $MANS $PMANS $ROOTS \
  --input-source hidden_log --replicates 2 --bounded-timeout-factor 3 --unbounded-timeout-factor 3 \
  --seed 20261221 --eval-id stageb-conf-probe
evoh eval probe run --config $CFG --spec $CONF/probe/spec.json --out $CONF/probe --dry-run --cap-usd 8
evoh eval probe run --config $CFG --spec $CONF/probe/spec.json --out $CONF/probe --cap-usd 8 --parallel 2 --detach
evoh runs status $CONF/probe
```

The dry run must show all of the following:

- tasks by split: DEV 72, HOLDOUT 12, PROSPECTIVE 123 (64 `confirmatory`, 59 `probe_only`);
- `composite_clusters`: 50 composites (12 DEV, 19 confirmatory, 19 probe-only), each with every constituent in the
  spec;
- `replicates_by_program`: triage 4 on the composite clusters;
- `timeouts_s` equal by locality; `program_source` seed;
- 0 exposure refusals; `analysis_code_check` ok.

Expected size, cost and time:

- **Units:** about 7,000–9,000. The same flags on the 60 DEV tasks alone gave 1,920 (checked, purpose `reference`).
- **Cost:** ≈ $5. The re-qualification probe cost $1.51 for 2,736 units.
- **Wall:** 8–10 h at parallel 2.

**Unverified:** the confirmatory build and dry run (refused before the freeze); the unit count.

**4b. Realism subset (`public_probe`).** The pre-registration names the realism check (§2, §5) but no Stage B task
set. Proposed: the **45 confirmatory singles** (held-out side) and the **8 DEV reference tasks with a cached
reproduction suite** (DEV side; no writer cost). HOLDOUT is left out because of its exposure cap, and the probe-only
panel because it is not needed. Held-out tasks never reuse a cache, so Sol writes 45 suites. Public inputs give
triage and decode units only.

```bash
evoh eval probe spec --config $CFG --out $CONF/probe-public/spec.json --purpose confirmatory --confirmatory \
  --analysis-code-sha256 $HASH --from tasks --tasks-file $CONF/lists/realism-tasks.txt $MANS $PMANS $ROOTS \
  --input-source public_probe --probe-attempts 1 --cache-root $LE/streams/s1/cit --replicates 2 \
  --bounded-timeout-factor 3 --unbounded-timeout-factor 3 --seed 20261221 --eval-id stageb-conf-probe-public
evoh eval probe run --config $CFG --spec $CONF/probe-public/spec.json --out $CONF/probe-public --dry-run --cap-usd 10
evoh eval probe run --config $CFG --spec $CONF/probe-public/spec.json --out $CONF/probe-public --cap-usd 10 --parallel 2 --detach
```

- **Cost:** ≈ $8: 45 writer sessions at a median of $0.16 (up to $0.34) plus about $1 of sub-calls. Cap $10.
- **Wall:** 3–4 h.
- **If the cap stops it:** this check is descriptive. Report a partial subset rather than take money from the
  confirmatory tracks.

**Unverified:** as in 4a.

## Step 5: labels, analysis and verdict (zero spend)

**5.1 Complete runs.** Every confirmatory run must have exited 0 (`evoh runs status`). For units whose last attempt
was an infrastructure failure, resume once with `--retry-infra-errors`, using the same spec, output and cap. Otherwise
they stay missing (E5); they are never scored 0.

```bash
evoh eval run --config $CFG --spec $CONF/eval/spec.json --out $CONF/eval --cap-usd 62 --parallel 6 --retry-infra-errors
evoh eval probe run --config $CFG --spec $CONF/probe/spec.json --out $CONF/probe --cap-usd 8 --parallel 2 --retry-infra-errors
```

**5.2 Labels.** Confirmatory mode needs the freeze record and labels only rows of purpose `confirmatory`. It reads
bundles mechanically, so both pool extractions must exist (3.1, 4.1). The output is private:

```bash
mkdir -m 700 -p $CONF/labels $CONF/analysis
evoh lid-eval label --confirmatory --freeze $LE/protocol/freeze.json \
  --probe $CONF/probe --probe $CONF/probe-public --eval $CONF/eval $ROOTS --out $CONF/labels/stageb-labels.jsonl
```

**5.3 Analysis and verdict.** The analysis runs the following:

- LID-1 gate, then weighted Holm over the seven primary tests;
- the secondary family (Holm over 11);
- the descriptive analyses and the Bayesian check;
- the verdict (`results.json` → `lid_verdict`, with `lid5_descriptive`).

It refuses to run if the hash differs, an input is undeclared, or a label file is not from a confirmatory labelling
run of the frozen code.

- `--stream` gives CAUS-2 its staged lesson-inclusion decisions from the two main-arm streams.
- Add `--eval $CONF/<bo4|prep|rec>` only if step 3b ran.

```bash
evoh lid-eval analyze --confirmatory --freeze $LE/protocol/freeze.json --eval $CONF/eval \
  --probe $CONF/probe --probe $CONF/probe-public --labels $CONF/labels/stageb-labels.jsonl \
  --stream $LE/streams/s1p --stream $LE/streams/s2 --out $CONF/analysis
mkdir -p $LE/results/stage-b
cp $CONF/analysis/results.json $CONF/analysis/report.md $LE/results/stage-b/
python3 -c "import json; print(json.dumps(json.load(open('$LE/results/stage-b/results.json'))['lid_verdict'], indent=1))"
```

`analyze` also writes per-run files (`measures.jsonl`, `subcalls.jsonl`, `probe_subcalls.jsonl`). They are
content-free but are held-out rows, so they stay in `$CONF/analysis`; only `results.json` and `report.md` go to the
repository. After a review, the content-free summaries (`eval.json` totals, `probe.json`, `summary.md`) may also be
copied to `$LE/evals/` (Stage A′ practice).

**Unverified:** `label --confirmatory` and `analyze --confirmatory` (flags checked with `--help` only).

**5.4 Afterwards** (README Phase 0b and Stage B):

- the results-log and README Results entries;
- an independent fresh-context review of the analysis and report;
- updates to `project.md` and the handoff.

## Step 6: budget, stop rules, crash recovery

### Budget (≤ $500 in all)

| Item | Basis | Expected | Cap |
|---|---|---:|---:|
| Stage A | | | 70.22 (spent) |
| Stage A′ | | | 14.62 (spent) |
| Pilot B | | | 9.13 (spent) |
| This round | decision 1 replication $1.27, probe-only panel $4.99, re-qualification $3.80 | | 10.06 (spent) |
| **Spent so far** | | | **104.03** |
| S1′ | 29 tasks × ≈ $3.6 (the hard-task rate; a mixed list costs less: that is the headroom) | ≤ 104 | 104.00 |
| S2 | 20 × ≈ $3.5 | ≤ 70 | 70.00 |
| F′ | 16 × ≈ $3.6 | ≤ 58 | 58.00 |
| Confirmatory evaluation | 4,144 runs (3.5) | ≈ 54 | 62.00 |
| Confirmatory probe, `hidden_log` | ≈ 7–9k units (4a) | ≈ 5 | 8.00 |
| Realism subset, `public_probe` | 45 writer sessions and sub-calls (4b) | ≈ 8 | 10.00 |
| Best-of-4 (3b; not built) | README | 25 | 25.00 |
| Paused recursion (3b; not built) | trimmed from $60 (decision 5) | 40 | 40.00 |
| Prep (3b; not built) | trimmed from the README's $40 so that the total fits | 15 | 15.00 |
| Reserve | in-flight overshoot of the streams | | 3.97 |
| **Stage B** | | ≈ 379 | **395.97** |
| **Total** | | ≈ 483 | **500.00** |

Decision 5 re-costed Stage B at about $385 without recording the items. Its stream figures and the $40 for
recursion are used as given; the rest of this table is this runbook's estimate.

### Stop rules

1. **Spend.**
   - **Per-track caps.** Each track stops at its cap (exit 3; resumable). Streams check the cap before they dispatch,
     so the tasks in flight can overshoot by up to 2 tasks (Stage A's F settled $18.04 against $16).
   - **Before every launch,** check `104.03 + Σ spend of the Stage B tracks (evoh runs status) + Σ caps of the items
     not yet started ≤ $500`.
   - **Overshoot** is absorbed by the reserve, then prep, then the realism subset, then best-of-4. Never by the
     confirmatory evaluation or the `hidden_log` probe, which carry every primary test.
   - **Raising any cap** is an operator decision, logged in the results log.
   - **A stream that stops at its cap with tasks left:** the operator raises the cap or ends the stream at its last
     committed state. If S1′ ends before task 20, the comparisons with S2 and F′ use its last version at or before
     task 20 or 16, as a logged data event.
2. **Disk floor.**
   - The runners refuse to dispatch below `[runtime] min_free_disk_gb` = 4 GiB on the workspace root, the run
     directory or `TMPDIR`: streams write `DISK_LOW.json` and exit 5; evaluations and probes exit 5.
   - Check `df -h /tmp "$HOME/.local/share" ${REPO_ROOT}` every few hours and keep ≥ 6 GiB free
     on the RAM filesystem (Stage A filled its 16 GB tmpfs once).
   - Free space, then resume with the same command. The floor is outside every identity.
3. **Host load.**
   - At most **6 workers across all tracks** (the tracks table).
   - **Guard (pilot B):** stop the lowest-priority track with `evoh runs stop` if any of these holds:
     - the load average (`uptime`) stays above 24 on the 20 cores for 15 minutes;
     - a track's median executor wall exceeds 1.5× its Stage A′ reference (113.7 s on the hard DEV singles);
     - any run reaches the 1,500 s wall cap.
   - **Order:** realism, then the `hidden_log` probe, then the evaluation's parallel down to 4, then F′, then S2,
     then S1′.
   - Resume when the load is below 12.
4. **Infrastructure failures** above 5% on any track (go criterion 5's bound): stop that track and diagnose before
   resuming.
5. **Code.** Nothing under `prototypes/evoh-b/core/` or `policies/` changes during Stage B.
   - A harness-digest file ends the stream epoch.
   - An analysis-hash file breaks the freeze.
   - A demonstrated bug: stop the affected tracks, fix it with a test that fails before the fix, write a new freeze
     record (step 1), and log it as a deviation (§10). No change may depend on confirmatory outcomes.
6. **Blinding.** While runs are in progress, read only status, spend, counts and infrastructure rates, never
   confirmatory rows, labels or outcomes.

### Crash recovery

A crash restarts the RAM-backed sandbox.

| | Contents |
|---|---|
| **Persistent** | The repository: the stream directories (`state/`, `blocks/` with staged task evidence, `ledger.jsonl`, `stream.json`), the exposure log, `protocol/freeze.json`, `evals/arms-stageb.json`, `results/`. `$CONF`: specs, task lists, evaluation and probe directories (`runs.jsonl`, `probe_runs.jsonl`, `schedule.jsonl`, `private/`), labels, the analysis directory |
| **Lost** | Supervisors and every running process; executor workspaces and the writable Maven repository (RAM); `$PRIV` (both pool extractions); `${TMP_ROOT}` |

Recovery, in order:

1. Run the setup block in a new `bash`.
2. Inspect each track: `for d in $LE/streams/s1p $LE/streams/s2 $LE/streams/fp $CONF/eval $CONF/probe
   $CONF/probe-public; do [ -d $d ] && evoh runs status $d; done`. A heartbeat older than 180 s with no live process
   means the track is dead.
3. Check custody: `stat -c '%a' ../../.evoh-private` must print 700, and `git check-ignore -q ../../.evoh-private`
   must succeed.
4. Re-extract the pools (3.1 and 4.1) before resuming any evaluation, probe or labelling run.
5. **Streams:** run each launch line of 2.2 again, unchanged. The stream continues from its last committed block, and
   the tasks that were in flight re-run (Stage A precedent). Interrupted calls are charged at their reserved bound,
   so reported spend exceeds the rows' actual cost.
6. **Evaluation and probes:** run each launch line again (3.5, 4a, 4b) with the **same `--spec` and `--out`**. The
   exposure log binds an evaluation id to one spec digest and one output directory. Units without a row are
   dispatched again.
7. **Labels and analysis** (zero spend): rerun 5.2 and 5.3.
8. Restore the concurrency of the tracks table, and log the crash and its spend effect in the results log.

## Verification record (zero spend, 2026-12-19; scratch output only under `${TMP_ROOT}/stage-b-draft/`)

Checked:

- `evoh stream --dry-run` for S1′, S2 and F′ with the flags above: blocks, seeds (S2: 2, origin `flag`), arms,
  start tree `h0p`, epoch `epoch:59339914119c935a`. Also the default warm-up rule's block boundaries.
- `evoh eval spec` and `eval run --dry-run` on the 60 DEV tasks with the Stage B arm file (purpose `reference`,
  Stage A's S1 state as a stand-in): 1,500 units, `strip_programs`, `bank` with `lessons`, per-arm replicates.
- A confirmatory dry run without a freeze record: refused, as designed.
- `evoh eval probe spec` and `probe run --dry-run` on the 60 DEV tasks with `hidden_log`, r = 2 and equal timeout
  factors: 1,920 units.
- The spec edit of 1.2 on a copy, with `load_spec`, and `evoh lid-eval hash --spec --thresholds` on the copies.
  The current development hash is `e39b388e…`; the edited copy's is `b60ea668…`. The real hash is the one the freeze
  records.
- The task-list builder of 3.2 (all counts).
- `stream_program_edits` and `stream_task_costs` on A′4's stream.
- `--help` of `lid-eval freeze|hash|label|analyze`, `pool verify`, `runs status|stop` and `eval probe run`.

Unverified, with reasons given inline:

- `pool verify --extract-to` (sealed archives not opened).
- Every confirmatory build and dry run (refused before the freeze; non-DEV bundles not opened).
- Mixed-source routing, and whether `--manifest` replaces or extends the configured list.
- Changing `--parallel` on a resume.
- `lid-eval freeze`, `label --confirmatory` and `analyze --confirmatory`.
- The custody acceptance of `.evoh-private` (needs the committed rule).
- The probe unit counts for held-out tasks.
- Best-of-4, prep and recursion (not implemented).

## Open questions for the operator (pre-registration ambiguities for Stage B)

1. **Scope and order.** §7 has the scope "declared before the freeze, when no stream wrote or edited a program".
   With the freeze before the streams, that can only be the re-qualification's pre-declaration. This runbook freezes
   `"seed programs plus hooks"` and reports a later program edit as a data event. The alternative, the README's order
   (streams, then the freeze), would keep the probe from overlapping the streams.
2. **RET-2's repayment horizon** needs `ret2.learning_cost_usd` (the streams' spend), which is unknown at the freeze.
   It stays empty, so the descriptive horizon is not computed unless the operator declares a rule now (for example,
   "S1′'s settled spend"). **Moot (slice 2): RET-2's arms are dropped.**
3. **PROC-1's "state after the 16th task"** does not exist under the default warm-up rule; `--warmup-blocks 2` is
   proposed. **Used (S1′ runs with `--warmup-blocks 2`).**
4. **Replicates.** The pre-registration says "`h0p` r ≥ 4, other arms r ≥ 2" on DEV and the spec says held-out r = 3,
   but the runner has no per-split replicates. One spec (`h0p` 4, others 3) or two specs? Whether `s1-lessons` runs
   on DEV is also unstated. **Seed arms: one spec (`h0p` 4, others 3; slice 2).** `s1-lessons` on DEV: open.
5. **Realism subset:** no Stage B task set is named (45 confirmatory singles + 8 cached DEV proposed).
6. **`s1`'s "frozen bank and visibility policy":** the runner's visibility arms are `none`, `view`, `lessons` and
   `view+lessons`. The A8 precedent `none` is used for `s1` and `lessons` with the bank for `s1-lessons`.
7. **CAUS-2's streams:** pooling S1′ and S2 is assumed.
8. **Phase 0b arms:** not implemented. Their tasks and replicates are only partly stated ("8 headroom composites",
   "then 2 runs"), and HOLDOUT allows one more evaluation id. **Moot (slice 2): dropped.** HOLDOUT's ids: `stageb-conf-eval`,
   the exploratory `stageb-x-holdout-probe`, and one left (`stageb-conf-eval-streams`).
9. **Budget:** the README's Stage B items with the re-costed streams exceed $500 unless prep is trimmed (to $15 here)
   or dropped. **Resolved (slice 2): best-of-4, prep and recursion dropped; projected total ≈ $330–355.**
