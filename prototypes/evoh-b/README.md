# EvoH Prototype B (`prototypes/evoh-b/`)

An archive-based evolutionary harness around frozen language models, implemented from
[`docs/evoh_prototypeB.md`](../../docs/evoh_prototypeB.md) on top of a copy of Prototype A (`prototypes/evoh-a/`,
frozen). Read [`HANDOFF.md`](HANDOFF.md) for status, evidence and open items, and [`INSTALL.md`](INSTALL.md) for the
daily lane.

evoh-b runs DEV tasks in a **block-frozen stream**. Within a task, the H2 recursion (base runs, B1 analysis, an `agg`
population of INV/DOM candidates and composers, optional sequential refinement) is steered by Fitness v2, B3 and the
improver library. After selection, fixed ablations (and add-one contrasts) test the adopted components, and a
**generic harness tree** is derived from the adopted tree, re-executed and promoted into an **archive** at block end,
so tasks in later blocks start from it. Executor runs carry a run-start visibility arm, C10 required checks, C11 LM
programs and C12 budgets. All learning (archive values, experience bank, improver library, visibility policy,
fitness version, parent selection, B3) happens only at block ends, by publishing a new immutable state version.

**Status:** the implementation plan is built and has been checked live (L2) on DEV Gson tasks; $186 spent so far,
including Stage A of the [LID evaluation](../../work/evoh-b/lid-eval/README.md) ($70.22). See
[`HANDOFF.md`](HANDOFF.md).

## Working on your own repository

Nothing in the harness names a task, repository or study: tasks, split manifests, toolchain and paths come from
configuration and flags. Java/Maven repositories get every mechanism; any other language gets the generic path,
where the Java-only parts (Error Prone T0, candidate-independent tests and probes, the Java change model, Maven
editor commands) are recorded as not applicable.

```bash
cd prototypes/evoh-b
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
(cd plugin && bun install)

# 1. Define tasks. A command task: a brief, the start state (git archive of a ref), public checks the executor may
#    run, and an acceptance command over hidden files it never sees. The task is added to a user manifest as DEV.
.venv/bin/evoh task new --repo ~/src/myproj --ref HEAD~3 --brief issue-142.md \
    --check "python3 -m unittest discover -s tests" --accept "python3 -m unittest tests_hidden.test_issue142" \
    --hidden ~/src/myproj-hidden --out ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json
.venv/bin/evoh task validate ~/evoh/tasks/<task-id> --manifest ~/evoh/tasks/manifest.json
#    (Maven repositories: --check profile:test runs the profile's Maven test command.)

# 2. Plan, then run a zero-spend rehearsal (real OpenCode, plugin, sandbox and grading; a local mock model).
.venv/bin/evoh stream --tasks-dir ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json --out-dir ~/evoh/runs/s1 --dry-run
.venv/bin/evoh stream --tasks-dir ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json --out-dir ~/evoh/runs/s1-mock --mock

# 3. LIVE (provider spend, guarded by --cap-usd). Long streams run detached under a supervisor (decision K):
.venv/bin/evoh stream --tasks-dir ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json --name s1 --detach --cap-usd 30
.venv/bin/evoh runs status ~/.local/share/evoh/runs/s1      # heartbeat, block i/N, spend, last log line
.venv/bin/evoh runs stop ~/.local/share/evoh/runs/s1        # SIGTERM, 60 s grace; the running block stays uncommitted
.venv/bin/evoh runs list

# 4. Use the evolved harness day to day (see INSTALL.md): stage the stream's research champion for your repository,
#    then write it into the repository with --apply --confirm-experimental (an explicit, experimental opt-in).
.venv/bin/evoh daily start --harness research-champion --archive-root ~/.local/share/evoh/runs/s1
```

Put settings you reuse in `~/.config/evoh/evoh.toml` or `<repo>/.evoh/evoh.toml` (`[paths] task_roots`,
`manifests`; `[toolchain]`; `[stream]` defaults); see **Configuration** below.

### Experimental daily workflow

The [daily-lane contract](DAILY_CONTRACT.md) separates interactive assistance, autonomous runs and operator
promotion. See [INSTALL.md](INSTALL.md) for installation, the capability matrix, deny rules, caps and memory/privacy
limits.

- **Dispatch.** The model can **draft** a task with `evoh_dispatch_draft` from a git-built snapshot of the working
  tree. `/evoh-dispatch` reviews, edits, acknowledges warnings, validates and confirms it; `evoh dispatch` is the
  command-driven fallback (confirmation needs a terminal). No model tool starts a run, and the scheduler re-checks
  each confirmed draft and bundle before running it.
- **Scheduler.** `evoh scheduler start|stop|status|cancel` manages a durable per-user queue under a restart
  supervisor.
  - Per-kind daily budgets come from user-level config; a repository can only lower them.
  - The oldest eligible job runs, so one blocked job does not hold up the others.
  - Active or recently idle interactive sessions delay new heavy jobs, and dispatched runs keep their own spend guard.
  - Scheduled streams are one-shot by default; `inherit_previous = true` explicitly enables cadence continuation into
    a new stream/ledger from the previous published state. They run all blocks unless capped by `max_blocks`.
- **Results.** `/evoh-runs` offers results and patches with size, digest, base commit and an apply check, never
  automatic patch application.
- **Recommendations.** `/evoh-recommend` reviews bounded harness, memory, task and stream-lesson recommendations.
  - **Gate:** a harness is judged by graded gate evidence (`none`, `insufficient`, `non_inferior`, `inferior`) from
    paired DEV replays under Luna `#medium`. It uses a permutation test with looks at 12, 20 and 30 tasks, and its
    evidence accumulates.
  - **Insight:** certified candidates also get a 20-task insight under your daily model, shown as data only. A
    transfer report tracks how well the gate model predicts your daily model.
  - **Selection:** `insufficient` needs an explicit acknowledgement to select, and so does `non_inferior` when the
    gate model differs from your daily model. `inferior` and `none` are refused.
  - Daily selection and rollback never edit stream state. Automatic learning *inside* a stream is unchanged.
- **Memory.** Grounded daily lessons are automatic; unsupported ones wait for review. Repository memory follows the
  normalized remote (or git directory) across clones and worktrees, filtered by branch ancestry. Personal
  cross-repository memory is separate and explicitly selected.

**Task preparation.** Command tasks support explicit inclusion of dirty, untracked and submodule content; tracked
sensitive files only warn, and `--exclude-path` drops a path.

**Environments.** The `environment` block declares Bubblewrap read-only host mounts or a digest-pinned container
image, private services and setup/network policy.
- **Home mounts** must be toolchain directories or in the user-level `[toolchain] host_mount_allowlist`. Credential
  stores anywhere inside a mount refuse the task.
- **Setup** runs once per task and environment on the pristine start state, and is reused read-only (`setup_layer =
  "copy"` for a writable copy).
  - Setup gets network through `slirp4netns` without host loopback where available; otherwise it shares the host
    network with a recorded warning.
  - A setup failure is an infrastructure error, not a candidate zero.
- **Container runtime.** An empty or `auto` `[toolchain] container_runtime` means discovery: podman, then docker
  (the first whose `info` works). A missing runtime is not an infrastructure-free pass.

**Deliverables and scores.**
- **Deliverables.** `deliverable` may be `diff`, `report` (`EVOH_REPORT.md`) or `either`. Deliverable diffs always
  exclude `.evoh/` and `.opencode/` and list what they excluded.
- **Scores.** Metric scoring (`metric:<regex>`) declares direction, threshold and repeated trials and reports the
  median.
  - `metric:wall_time` is measured by the kernel.
  - `--score-channel file` reads the score from a fresh per-trial directory (`$EVOH_SCORE_DIR`) instead of the
    command's output, which the candidate can influence.
  - A validated task whose acceptance exits 0 without score evidence scores 0.
- **Grading isolation.** Directories that receive hidden files are reset to the start state before grading, so files
  a candidate plants beside them (for example `conftest.py`) have no effect.

Use `evoh task new --help` and `evoh task validate` before paid work.

The executor's own shell still runs on the host. Running it inside the task environment without host credentials
is the target, not a current guarantee. Use a least-privilege development account; humans operate staging/production.

For example, `--environment environment.json` can use an already-installed read-only Python environment:

```json
{
  "kind": "host-mounts",
  "mounts": [{"source": "/opt/project-venv", "target": "/opt/project-venv", "read_only": true}],
  "path_prefix": ["/opt/project-venv/bin"],
  "env": {"PYTHONDONTWRITEBYTECODE": "1"},
  "network": {"setup": "online", "checks": "none"}
}
```

An optional `setup` command runs before offline checks. Credential paths and secret-bearing declarations are
refused, not silently rewritten. Container tasks use `kind: "container"`, an `image@sha256:<digest>` and optional
`services` with pinned images and health checks (`core/container_env.py` documents the complete schema).
Private PostgreSQL fixtures may use the public placeholder `example`, never a production password.

A background stream is standing operator authorization, for example in `~/.config/evoh/evoh.toml`:

```toml
[[scheduler.background_streams]]
id = "my-dev-pool"
repo = "~/src/project"
task_roots = ["~/evoh/tasks"]
manifests = ["~/evoh/tasks/manifest.json"]
task_ids = ["my-first-task", "my-second-task"]
out_dir = "~/evoh/runs/daily" # base; each occurrence gets its own directory
cap_usd = 5.0
cadence_s = 86400
inherit_previous = true             # otherwise this schedule runs once
```

Set a nonzero `[scheduler.daily_budgets] stream` allowance separately. Task IDs are explicit and routed by the
manifest before bundle reads. Repeating source tasks is recorded, not represented as a frozen future-task test.

For an optimization task whose acceptance prints `seconds=0.85`, use
`--score 'metric:seconds=([0-9.]+)' --direction min --threshold 1.0 --trials 3`. The reported raw metric is the
median of three independent trials; the threshold decides acceptance. `--deliverable report` selects an
`EVOH_REPORT.md` investigation result instead of requiring a code patch.

## Research streams in this repository

The recorded research supply (the 7 pilot Gson groups, the 52 P-track DEV groups, the composed tasks), its split
manifests, the answer-free Maven toolchain and the recorded fitness version are listed in
[`work/evoh-b/evoh-research.toml`](../../work/evoh-b/evoh-research.toml). Pass it explicitly:

```bash
.venv/bin/evoh stream --config ../../work/evoh-b/evoh-research.toml --out-dir /tmp/opencode/evoh-stream --dry-run
.venv/bin/evoh stream --config ../../work/evoh-b/evoh-research.toml --task gson-56283e3343 --forced-k 1 \
    --seed-programs --name gson-check --detach --cap-usd 20
```

Held-out (HOLDOUT, VAULT) bundles are never opened: tasks are routed by the manifests before any bundle file is
read, and every skipped task is reported with its reason. The recorded live checks and measurements keep their exact
command lines in their study READMEs under `work/evoh-b/`; the measurement harnesses (`evoh live-check b1-l3 |
opus-replay | c10 | c11 | improver-reflect`, `evoh author-study`) take the study content from spec files stored with
each study (`--spec work/evoh-b/<study>/spec.json`) or from required flags.

## Stream options

- **Arms and starts:** `--arm main|faithful|stock` (the H2-code-faithful-on-OpenCode-V2 arm and the stock comparator
  run through the same runner), `--start parent|research-champion|h0`.
- **Width and recursion:** `--k` (largest width B3 may choose; default 1), `--forced-k` (pin the width; logged as a
  deterministic decision), `--refine-rounds`, `--faithful-k 1|2`, `--faithful-schedule agg|seq`.
- **Ablation arms:** `--off <mechanism>` (`fitness_v2`, `b1_analyzer`, `b2_library`, `ablations`,
  `experience_bank`, `visibility_control`, `c10_required_checks`, `c11_programs`, `c11_hooks`, `c12_call_budget`,
  `parent_inheritance`, `b3_allocator`), `--no-ablations`, `--no-purchases` (B3 never buys extra replicates).
  `--off c11_hooks` keeps the programs listed but runs no harness-driven hook (the executor gets `c11_hooks: false`).
- **Interventions:** fixed leave-one-out ablations run on every main-arm task whose selected tree differs from its
  parent (`--max-ablation-components N`, default 4, largest changes first), with add-one contrasts when components
  are redundant. `--force-ablations` and `--ablations` are the earlier qualification switches.
- **Blocks (decision of 2026-12-14):** three warm-up blocks of one wave (`--parallel` tasks), then blocks of
  2 × `--parallel` (`--warmup-blocks`, `--warmup-block-size`, `--block-size`; 0 means the default rule).
- **Qualification settings:** `--seed-programs` (offer the seed C11 programs to runs whose tree has none),
  `--improver-cap N` (active improver lessons), `--seed-improver FILE` (admit operator-supplied lessons before the
  first block), `--from-state <stream>/state/vNNNN` (continue from another stream's published state).
- **Configuration:** every flag defaults to `[stream]` in the configuration; the resolved settings are part of the
  stream identity (`stream.json`, schema v4), their origin (flag or file) is recorded as metadata.
- **Start tree:** `--start-tree h0|h0p` (`[stream] start_tree`, default `h0`). `h0p` makes the main arm's H0 fallback
  the seed-program tree: the four seed programs and the seed hooks policy as ordinary tree components.

**Run directories and exit codes.** A detached run directory (`--detach`; default `<[paths] runs_root>/<--name>`,
refused on a RAM-backed filesystem unless `EVOH_ALLOW_RAM_RUNS=1`) holds `run.pid`, `logs/stream.log`,
`logs/supervisor.log`, `heartbeat.json` (every 30 s; stale after 180 s), `status.json`, `code_rev.txt`,
`code_files.sha256` and finally `COMPLETE` or `STOPPED` (with the reason). `evoh stream` exits 0 (finished), 1 (task
errors or a crash: the supervisor resumes after 60 s), 2 (refused: definition mismatch, corruption, locked), 3 (spend
cap reached), 4 (provider credentials missing or rejected) or 5 (disk low: the free-disk preflight refused to dispatch
with blocks left); 2–5 stop the supervisor, as do three crashes in a row without a new committed block. Executor
workspaces, the writable Maven repository and temporary files live on disk (`[paths] workspace_root`, `m2_local`,
`tmp_root`; XDG defaults), never in `/tmp` unless configured.

**Disk guard.** Before a block starts and before each task is dispatched, the filesystems of the workspace root, the
run directories and `TMPDIR` must each have `[runtime] min_free_disk_gb` GiB free (default 4; 0 turns the check off).
Below the floor no task starts. The stream stops like a spend-cap stop: the block stays uncommitted, staged evidence is
kept, and the stream writes `DISK_LOW.json` and `disk_low` in its report. Free space, then resume. The setting is
outside every identity and digest, so you may change it on a resume. After a block's version is published, the stream
removes the executor workspaces of that block's committed tasks (the repository copy and its Maven repository, only
inside the stream's workspace root) and records each pass in `blocks/<block>/workspace_prune.jsonl`. Run directories,
staged records, gateway state and logs stay. `EVOH_KEEP_STREAM_WORKSPACES=1` keeps the workspaces.

**Resume, append and partial blocks.**
- **Definition.** The first run writes `stream.json`:
  - the stream's identity: arm, models as they run, mechanisms, and configuration and infrastructure digests
    (including the Python harness);
  - its blocks with their task membership;
  - for each task, a digest of its bundle (metadata, briefs, start state, hidden tests), its band and its failure
    class.
- **Resume.** A later run on the same out-dir must request exactly the defined tasks, or it is refused before
  anything runs. The request is checked against the stored membership, so block boundaries never change.
  - A task whose bundle changed since the definition is refused, including when its run is about to start.
  - Staged tasks are not re-run, and committed blocks are not re-committed.
- **Append.** `--append` adds tasks that are not yet in the stream as new blocks after the existing ones.
- **Unfinished blocks.** A block whose tasks did not all finish (a failure or the spend cap) is not committed.
  - Its staged evidence is kept, and a resume completes it.
  - Each retry of a task is a new attempt (`work/<task>/attempt-N/`, run ids `…-aN-…`), so an earlier attempt's
    artifacts stay as its staged record describes them.
  - `--close-partial <block>` (an operator action) commits the block with what is staged and records the rest as
    skipped.
- **One writer.** One process writes a stream at a time (`stream.lock`, taken before the ledger is opened); a
  second invocation is refused without touching anything.
- **After a crash.** Gateways scrub their seeded provider credentials (`[runtime] seed_providers`) when they stop,
  and they die with the stream process (`PR_SET_PDEATHSIG`); a SIGTERM stops them cleanly. The next process to own the stream scrubs any credential left in gateway state under it
  (`credential_scrub.jsonl` records counts). For other directories (live checks), run
  `evoh scrub-credentials --root <dir>` when nothing there is running.

**Budget.** One ledger journal per stream (`ledger.jsonl`, fsynced, exclusively locked) survives restarts.
- Calls in flight when a process died keep their reserved observable units. In dollars, a call without a reported
  cost counts toward `--cap-usd` with an allowance ($0.25), or with the cost its streaming log already reported
  if that is more (an interrupted editor session can cost several times the allowance).
- Executor-side sub-calls (C11 programs, `evoh_rlm_query`) draw on a per-run envelope reserved from the stream
  ledger before the run starts.
- Block-end model calls (consolidator, deduplicator) consult the same spend guard.
- The observable-unit caps per task come from `[budget.stream]` in the configuration.

**Outputs under `--out-dir`:**
- `stream.json` (definition, identity and non-identity metadata), `stream.lock` (owner pid and host),
  `heartbeat.json`, `ledger.jsonl`, `stream_report.json` (including every skipped task and its reason);
- `blocks/<block>/`:
  - `snapshot.json` (block-start snapshot, written once);
  - `staging/<task>.json` (everything a task produced, with its identity stamp and decisions);
  - `work/<task>/attempt-N/`;
  - `decisions.jsonl` (journaled commit-time model decisions);
- `state/CURRENT` and `state/vNNNN/`: immutable state versions, each with `commit.json`, `archive/`,
  `experience_bank/`, `improver_store/`, `library/`, `fitness/`, `labels/`, `learners.json`.

A block commit copies the current version, applies the block to the copy, flushes it, renames it to the next
version and then switches `state/CURRENT`. A crash at any point leaves a complete current version; recovery
deletes or rolls forward the partial one (P20; `formal/`). The consolidator and deduplicator answers a commit buys
are journaled outside the copy and replayed by a retried commit, so the published state does not depend on how
often the commit was attempted. Operator actions on a stream's archive
(`evoh archive restore|promote-daily --root <out-dir>`) publish their own version. Durability of staging and raw
trajectories is best-effort (written atomically, not flushed individually).

## C11 programs, hooks and the editor program template

**Seed programs** (`policies/programs/`): `locate_entry_points`, `triage_build_log`, `decode_diagnostic` and
`profile_hotspots`, each a `program.py` plus a `PROGRAM.md` contract (design D-6). `triage_build_log` asks one
fault-site sub-call per failing test (at most 12 per call) and groups failures into defects. `locate_entry_points`
asks one same-change sub-call per related entry point (at most 4) when it gets a method. A contract that declares
`Context sources: java_main+failing_tests` receives the failing test methods its log names, read by the kernel from the
run workspace's test roots.

**Hooks** (`policies/c11_hooks.json`, schema `evoh.c11_hooks/v1`, `core/c11_hooks.py`). The policy makes the harness
run a tree program at a kernel-defined point of a controlled executor run (streams and evaluations, never the daily
lane). It is a tree component of H0p: editors may disable a hook (`"enabled": false`), change its cap, point it at
their own program or delete the file. The kernel refuses an invalid file as a whole.

```json
{"schema": "evoh.c11_hooks/v1",
 "hooks": [{"name": "triage_on_test_failure", "program": "triage_build_log",
            "trigger": "test_command_failed", "max_per_run": 3}],
 "max_injected_chars": 4000}
```

The seed holds only the triage hook (2026-12-19: the finish hook never fired in H0p, which has no C10 policy; editors
may add it together with a C10 policy). The triage block shows only failure records that are new since the start
state (the launcher's run of the visible suite on the start state, with hidden test ids removed); when every failure
was already failing at the start the hook does not fire (`baseline_only`), and an answer without records shows nothing
(`no_answer`).

| Trigger | Fires when | Inputs the kernel derives | `max_per_run` bounds |
|---|---|---|---|
| `test_command_failed` | an executor compile or test command failed | `log_path` (the saved full output) or `log_text` | 1–4 |
| `finish_requested` | the executor finished a turn, before the C10 decision; only with C10 active (the tree delivers a valid C10 policy and C10 is on), else skipped as `no_c10_policy` | `class_name`, `method_name` (with parameter types) of an edited production method, `same_change: true` | 1–2 |

- **Placement and caps.** Accepted output only, in one block after the conversation history, capped by C12 as section
  `hooks` at `max_injected_chars` (500–6000). The sidecar journals each invocation before the program runs, so
  `max_per_run` holds across sidecar restarts. The launcher enlarges the run's sub-call envelope by the hooks' demand.
- **Records.** Program records carry `invoked_by` (`executor` or `hook:<name>`). The session record adds
  `hook_events`, `hook_slots`, `c11_hooks` and `program_coverage`.
- **Switches.** `[mechanisms] c11_hooks` (default on), `evoh stream --off c11_hooks`, the evaluation arm key
  `"hooks": false` (arm `h0p-nohooks`). Each sets the executor's forced setting `c11_hooks: false`: programs stay
  listed and no hook runs. Without a delivered policy no hook runs either.

**Editor program template and `run-program`** (`policies/templates/`, `core/editor_sandbox.py`). Main-arm authoring
sessions with `c11_programs` on get `context/templates/README.md` (when and how to write a program, the hooks schema)
and `context/templates/program/` (a valid program to copy into `harness/programs/<name>/`). In the sandbox:

```bash
run-program <name> [--args '{"symbol": "..."}'] [--dir scratch/<label>] [--locality bounded|unbounded] [--offline]
```

In an authoring session the kernel runs the program as the executor's `evoh_program` does: contract validation, the
sandboxed worker, real `program_sub` sub-calls and the kernel oracle. It prints what the executor would receive. Exit
0 means accepted, 1 rejected or failed, 2 an invalid contract. A session has at most 20 sub-calls for all its
`run-program` runs, from one $0.50 envelope reserved from the stream ledger; each sub-call needs $0.25 of headroom
(the per-call bound), so spending stays at about $0.25. Elsewhere, or with `--offline`, the program runs
in the sandbox and `llm_query` returns an abstention marker. `context/telemetry/programs.md` shows each program's calls
(executor or hook), abstention and oracle-rejection rates, sub-calls and runtime-oracle reliability. It never shows a
semantic label, a hidden outcome or a task id.

**Genericity.** The archive screens program files and the hooks policy on their delta against the parent tree's
version (else the seed's; `gscreen/v3`). A hit in a changed line rejects the candidate, because the archive never
strips these files.

## Frozen evaluation, probe mode and labels

The [LID evaluation](../../work/evoh-b/lid-eval/README.md) uses these commands. None of them learns or changes a stream's
state. Their modules are outside the harness digest (`infra_identity.HARNESS_DIGEST_EXCLUDED`), so a fix to them does
not end a stream's infrastructure epoch.

**`evoh eval`: executor-only runs of frozen trees** (`core/frozen_eval.py`, `core/eval_cli.py`).

```bash
evoh eval spec --arms dev-reference-v2 --purpose reference --from manifests --split DEV --out spec.json
evoh eval run --spec spec.json --out DIR --cap-usd 7 [--parallel N] [--mock] [--dry-run] [--detach] [--retry-infra-errors]
```

| `--arms` preset | Arms |
|---|---|
| `stock`, `h0`, `h0p`, `h0p-nohooks`, `h0p-unbounded` | that arm alone |
| `screening` | `stock` |
| `dev-reference` | `h0`, `h0p`, `h0p-unbounded` (Stage A) |
| `dev-reference-v2` | `h0p` r = 2, `h0p-nohooks` r = 1, `h0` r = 1 (Stage A′3) |
| `lid-pilot` | `stock`, `h0`, `h0p`, `h0p-unbounded` |

`h0p` is the seed programs plus the seed hooks policy. `h0p-nohooks` is the same tree with hooks off. An arm's `hooks`
key defaults to `[mechanisms] c11_hooks`. Each row of `runs.jsonl` records `invoked_by` per program call and the
counts `program_calls_executor` and `program_calls_hook` (LID coverage, descriptive). An arm file (`--arms FILE`) may
set `hooks` and `replicates` per arm.

**`evoh eval probe`: program probe mode** (`core/lid_probe.py`), the primary Condition-2 measurement. The kernel runs
each program as a deterministic root on fixed inputs from every task, and checks every sub-call.

```bash
evoh eval probe spec --purpose reference --from manifests --split DEV --out probe-spec.json \
    [--program P] [--locality bounded|unbounded] [--input-source hidden_log|public_probe] [--replicates 2]
evoh eval probe run --spec probe-spec.json --out PRIVATE_DIR --cap-usd 5 [--parallel N] [--mock] [--dry-run] [--detach]
```

- **Inputs.** `hidden_log` (the default; measurement-only): the task's hidden tests run on its start state in the
  kernel sandbox. `public_probe` (a realism subset): Sol's reproduction probes from the brief, cached probes reused
  (`--cache-root`, `--probe-attempts`).
- **Defaults.** All four programs, both localities, r = 2, and triage at r = 4 on composites and their constituents
  (`--replicates-by-program`, `--replicates-scope`, `--no-replicate-override`). Input slots per task: `--triage-logs`
  2, `--decode-messages` 4, `--locate-fix-targets` 2 per constituent, `--locate-rule-top` 2, `--profiles` 1.
  `--program-source` is `seed` or a published state version (`--select research-champion` or a tree id).
- **Custody.** `--out` must be private: outside the repository and every git work tree. Exposure, freeze and spend
  rules are those of `evoh eval`. `probe_runs.jsonl`, `schedule.jsonl`, `derivations.jsonl`, `probe.json` and
  `summary.md` are content-free. Program outputs, model answers, hidden-test logs and prompts stay in `private/`
  (mode 0700).

**Exit codes** of `evoh eval run` and `evoh eval probe run`: 0 complete, 1 a crash, pending units or a modified state
version, 2 refused, 3 spend cap, 4 provider credentials, 5 disk low (`[runtime] min_free_disk_gb`), 128 + N
interrupted by signal N.

**`evoh lid-eval`** (`core/lid_eval_cli.py`, zero spend; nothing calls a model):

```bash
evoh lid-eval label --probe PROBE_DIR --eval EVAL_DIR --task-root TASKS --out labels.jsonl   # PRIVATE
evoh lid-eval checkpoint --eval EVAL_DIR --probe PROBE_DIR --labels labels.jsonl --stream STREAM --out DIR [--epoch E]
```

- `label` (`core/lid_label.py`) reads the bundles' hidden material and the private records mechanically. It writes
  content-free labels and prints counts only. Without `--confirmatory`, a row of a protected task (HOLDOUT, the
  confirmatory panel, a DEV composite or another evaluation-only DEV task) or of purpose `confirmatory` refuses the
  whole run. With `--confirmatory`, the
  freeze record (`--freeze`) must match the analysis-code hash. Labels are for analysis only and never reach an
  executor or an editor.
- `checkpoint` computes the Stage A′ go criteria, LID-2 power from probe counts and the coverage table, with no arm
  contrast. `measure`, `calibrate`, `analyze`, `power`, `spec`, `hash` and `freeze` are the other subcommands.

## Design-to-code map

| Design item | Where |
|---|---|
| §2.1 block-frozen stream, immutable versions, P20 | `core/block_stream.py` (`BlockFrozenStreamRunner`, `BlockSnapshot`, `StagedTaskArtifacts`), `core/durable.py`, `formal/` |
| §2.2 infrastructure epoch | `core/infra_identity.py` (OpenCode binary, plugin and Python harness digests, JDK/Maven, roles as run, sandbox mode) |
| §2.2 identity stamp | `block_stream.IdentityStamp`, `tree_policy_versions`, `identity_stamp_problems` |
| D-8 task runner (main / faithful / stock arms) | `core/evo_runner.py` (`EvoTaskRunner`, `EvoRunnerConfig`, `EvoRunnerDeps`) |
| Tier E CLI | `core/evoh_b_cli.py` (`evoh stream`, `task`, `replay-eval`, `archive`, `registry`, `scoreboard`) |
| §2.3 channels, B-3, B-4, D-5 | `core/b2_library.py`, `core/experience_bank.py`, `core/exec_admission.py`, `core/store.py` |
| §2.5 editor sandbox, broker | `core/editor_sandbox.py`, `plugin/src/editor-shell.ts` (`evoh_shell`), `core/rlm_runtime.py` |
| A1 held-out routing; A13 registry | `core/p_assign.py`, `core/registry.py`, `core/scoreboard.py` |
| A7 recursion bookkeeping, held task envelope | `core/recursion_v2.py`, `core/ledger.py` |
| B-1 Fitness v2, candidate-independent tests | `core/fitness.py`, `core/candidate_tests.py`, `core/h2_selection.py` |
| B-2 B1 v2 | `core/change_model.py`, `core/b1_analyzer.py` |
| B-5 visibility control; B-6 C10; B-7 C12 | `core/visibility_control.py`; `core/c10_checks.py` + `JavaOpencodeLauncher._c10_lifecycle`; `core/call_budget.py` |
| Tier C faithful arm, agg mode, deviation manifest | `recursion_v2.run_code_faithful_parallel` / `_sequential`, `JOBBENCH_ADAPTER_LIMITS`, `JavaOpencodeLauncher.for_code_faithful_arm` |
| Tier C main arm | `recursion_v2.run_adapted_parallel` (agg, B3 width hook, B3-gated refinement) |
| Tier C views and delivery | `core/h2_context.py` (views, patches), `core/substrate_v2.py` (`.evoh/` delivery), `core/harness_tree.py` (surfaces) |
| D-1..D-4 archive, screening, parent selection, credit | `core/archive.py` |
| D-6 C11 programs | `core/programs.py`, `policies/programs/` (four seeds), `core/sidecar.py` |
| D-6 C11 hooks | `core/c11_hooks.py`, `policies/c11_hooks.json`, `core/sidecar.py` (`session.hooks`), `plugin/src/features.ts` |
| D-6 editor program authoring | `core/editor_sandbox.py` (`EditorProgramService`, `run-program`), `policies/templates/`, `core/improver_adapter.py` |
| D-7 LID | `core/lid_telemetry.py` |
| LID evaluation: frozen runs, probe mode, labels, analysis | `core/frozen_eval.py`, `core/eval_cli.py`, `core/lid_probe.py`, `core/lid_label.py`, `core/lid_probe_analysis.py`, `core/lid_eval.py`, `core/lid_eval_analysis.py`, `core/lid_eval_cli.py`; task supply `core/heldout_pool.py`, `core/pool_cli.py` |
| D-9 B3 | `core/b3_allocator.py` (`EpsilonRandomizedB3Allocator`) |
| Tier E tasks and assessors | `core/task_spec.py` (incl. command tasks, `evoh.task/v1`), `core/task_adapters.py` (launcher seam), `core/task_cli.py` (`evoh task new|validate`), `core/vek_tasks.py`, `core/frontier_tasks.py`, `core/compositional_tasks.py` |
| Configuration, paths, task supply | `core/config.py` (`load_config`), `core/paths.py`, `core/user_manifest.py`, `evoh_b_cli.discover_stream_tasks` |
| Language/repository profiles | `core/lang_profiles.py`, `policies/profiles/*.toml`, `core/exec_distill.py` |
| Detached runs (decision K) | `core/runs.py` (`evoh stream --detach`, `evoh runs status|stop|list`) |
| Study harness specs | `core/study_spec.py`, `work/evoh-b/<study>/spec.json` |
| P1–P20 | `core/verifiers.py` |

## Testing

```bash
cd prototypes/evoh-b/plugin && bun run typecheck && bun run test
cd .. && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q
```

Slow tests (real OpenCode with the mock provider, Maven, Bubblewrap) run by default; `EVOH_SKIP_SLOW=1`
skips them. Design-conformance tests: `tests/test_b_design_conformance.py` (the ten couplings, §2.1,
P16–P20, fast, fake executor), `tests/test_b_e2e_stream_mock.py` (two real blocks on real Gson tasks),
`tests/test_b_wave2_integration.py` (envelope, C10 lifecycle, retries, arm contracts),
`tests/test_b_stream_cli.py`, plus one file per work package (`test_b_wp*.py`) and the phase files.

## Plugin and gateway

### Prerequisites

- **OpenCode `v2.4.4`** (`opencode --version` → `opencode v2.4.4`)
- **Bun** (`>= 1.3`) for the TypeScript plugin
- **Python 3.12+** and **`uv`**
- **Bubblewrap** (`bwrap`) for the editor shell, C11 programs, the RLM worker and sandboxed assessors
- JDK 21 and the answer-free Maven repository (`core.tasks.discover_java_toolchain`)

### 1. Build & Install the Plugin

OpenCode V2 loads local TypeScript plugin entrypoints (`exports["."]`) directly—no separate transpilation or bundling step is required. Install dependencies and verify the plugin with strict typechecking and unit tests:

```bash
cd prototypes/evoh-b/plugin
bun install
bun run typecheck   # tsc --noEmit (strict + noUncheckedIndexedAccess + exactOptionalPropertyTypes)
bun run test        # vitest run
```

To install the plugin into an OpenCode workspace, reference its **exact local path** in your project's `opencode.json` (never a version range or `@latest`):

```jsonc
// <workspace>/opencode.json
{
  "$schema": "https://opencode.ai/config.json",
  "compaction": {
    "auto": true,
    "background": false
  },
  "plugins": [
    {
      "package": "<repo>/prototypes/evoh-b/plugin",  // <repo>: your checkout of this repository
      "options": {
        "mode": "observe",
        "suppressTitles": true,
        "captureDir": "/tmp/opencode/evoh-captures"
      }
    }
  ]
}
```

OpenCode watches `opencode.json` and loads plugins automatically (use `/reload` in the TUI if needed).

To also install the Python core and `evoh` CLI:

```bash
cd prototypes/evoh-b
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/evoh info
```

### 2. Configuration

#### Plugin Options (`opencode.json` → `plugins[].options`)

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `mode` | `"observe"` \| `"record"` \| `"replay"` | `"observe"` | `observe`: read-only capture (never mutates requests, preserves P6). `record`: full capture. `replay`: answers matched `http.request` calls directly via `event.response` with zero provider spend. |
| `suppressTitles` | `boolean` | `true` | Short-circuits auxiliary title model calls via the `title` hook (`event.result`). |
| `captureDir` | `string` (optional) | *(in-memory only)* | Directory where captured HTTP and tool records are appended to `gateway-captures.jsonl`. Sensitive headers (`authorization`, `x-api-key`, etc.) are automatically redacted. |

#### Configuration (`evoh.toml`)

Every command resolves its configuration in layers (`core/config.py`, `load_config`):
built-in defaults < the package `evoh.toml` < `$XDG_CONFIG_HOME/evoh/evoh.toml` < the nearest `.evoh/evoh.toml` above
the working directory < `--config FILE` (or `EVOH_CONFIG`) < experiment protocol < daily session override.
`--isolated-config` (or `EVOH_ISOLATED_CONFIG=1`) keeps only the built-in defaults and `--config`. Relative paths in a
file's `[paths]` and `[toolchain]` sections are relative to that file. `evoh config show` prints the resolved
configuration and its sources; `evoh config from-stream <stream> --out FILE` writes the file (and lists the flags) that
reproduce an existing stream's recorded settings, so older streams can resume with `--isolated-config --config FILE`.

| Section | What it sets |
|---|---|
| `[models]` | the role map below (part of the infrastructure epoch) |
| `[stream]` | defaults of every `evoh stream` setting: width, base runs, blocks (`parallel`, `block_size`, `warmup_*`), cap and margin, executor variant, step cap, timeouts, B3 mode, seed, caps, δ |
| `[paths]` | `task_roots`, `manifests`, `runs_root`, `workspace_root`, `m2_local`, `tmp_root`, `initial_fitness_version`, `registry_roots`, `probe_evals`, `heldout_exposure` |
| `[toolchain]` | `java_home`, `mvn`, `m2_repo` (else JAVA_HOME / PATH / `~/.m2/repository`), `openjml_home`, `vek_m2_repo`, `rlm_worker` |
| `[profile]` | the language/repository profile (`policies/profiles/*.toml`: `java-maven`, `generic`): `name` forces one, `default` is the fallback, `[profile.<name>.<section>]` overrides fields |
| `[visibility]` | run-start visibility (decision I): `default-arm` mode, ε schedule, exploration weights, switch rule |
| `[archive]` | automatic re-screen of `research` entries (decision L) |
| `[allocation]` | B3 λ and ε, visibility λ, the declared stock-run cost |
| `[budget.*]`, `[mechanisms]`, `[runtime]` | observable-unit caps; mechanism switches (including `c11_hooks`, on by default); runtime options (`seed_providers`, and `min_free_disk_gb`: the free-disk floor in GiB checked before every stream, evaluation or probe dispatch, default 4, 0 off, outside every identity and digest) |

The research settings of this repository are in `work/evoh-b/evoh-research.toml`; nothing in the package refers to
them.

| Role | Default | Primary Function | Call Frequency | Sizing & Cost Guidance |
| --- | --- | --- | --- | --- |
| `executor` | `gpt-6-luna#xhigh` *(daily)* / calibrated *(controlled)* | Solves the coding task inside OpenCode (multi-turn agent loop). | **Highest** — 1 run in daily use; **11 full multi-turn runs** per adapted task (`b=2, R_max=3`, or `4k` in code-faithful). | Primary latency & volume driver. Use a fast, strong coding model (`medium` in controlled streams if `xhigh` latency dominates). |
| `executor_subagent` | `gpt-6-luna#xhigh` | Delegated C5 subagents spawned by the executor when present. | **Low–medium** — 0 in stock H0; invoked only if a candidate harness adds C5 subagents. | Match `executor` capability or step down one tier for routine read/search subagents. |
| `signal_worker` | `gpt-6-luna#xhigh` | LLM-backed T1 signal workers (`test-writer`, etc.; `analyzer-runner` makes 0 model calls). | **Optional / low** — 0 by default; 1–2 per round when T1 signal purchases are enabled. | Fast coding model; deterministic checks avoid LLM calls altogether. |
| `improver_author` | `claude-opus-5.5#high` (`#xhigh` until 2026-12-11) | Proposes INV/DOM harness edits and composes candidates in `context/harness/` (multi-turn agent session). | **High cost lever** — **9 multi-turn sessions** per adapted task (`3 * R_max`, or `3k` in code-faithful); 0 in normal daily use. | Highest per-session cost. Needs strong reasoning/editing; stepping this down is the #1 budget lever for large sweeps. |
| `rlm_root` | `gpt-6.1-sol#high` | Root orchestrator for the B1 evidence analyzer (`ContrastReport`, Stage 3+). | **Moderate** — up to **3 runs** per task (pre-propose, post-probe, reflection). | Needs reliable structured orchestration/planning; modest call count. |
| `rlm_sub` | `gpt-6-luna#medium` | Delegated chunk-reading sub-calls invoked by `rlm_root` (Stage 3+). | **High fan-out** — many short single-turn `session.generate` calls per analysis. | Optimize for low cost and speed; bounded local sub-tasks tolerate a cheaper tier. |
| `selector` | `gpt-6.1-sol#high` | Blind anonymized deliverable selection over eligible candidates (`session.generate`). | **Moderate** — **4 single-turn calls** per adapted task (`retry` + `r=1..3`), 1 in code-faithful. | Keep distinct from `improver_author` family to reduce self-preference bias; moderate cost. |
| `reflector` | `gpt-6.1-sol#high` | Distills completed-task evidence into `LessonRevision` candidates (`session.generate`). | **Low** — **1 single-turn call** per task. | Cheap relative to execution/authoring; prioritize faithful citation over raw speed. |
| `consolidator` | `gpt-6.1-sol#high` | Between-task B2 library maintenance (`add`/`update`/`merge`/`archive`/`skip`, Stage 4+). | **Low** — **1 call between tasks** (never during an active task). | Low frequency; prioritize precision to avoid polluting the library. |
| `reviewer` | `gemini-4-neon` | Cross-family T1 code review around runs (optional). | **Optional / low** — 0 unless purchased (e.g., randomized `p=0.5` in Stage 4b). | **Must use a different model family** from `improver_author` and `selector` in controlled experiments. |
| `judge_panel` | `gemini-4-neon`, `claude-opus-5.5#xhigh`, `gpt-6.1-sol#high` | Blinded diagnostic/audit evaluation panel (T1). | **Rare** — diagnostics, tie-breaks, and audits only (never in the inner recursion loop). | Multi-family panel; must include at least one family independent of `improver_author` and `selector`. |

Hard budget limits under `[budget.defaults]` (`max_requests`, `max_output_tokens`, `max_wall_seconds`, `max_peak_memory_mb`) are enforced atomically in observable units by `BudgetLedger` (property P4) rather than unobservable provider dollars.

In controlled experiments (`experiment_mode=True`), daily session overrides are rejected, unavailable models fail with diagnostics (no silent substitution), and `reviewer` / `judge_panel` cross-family independence against `improver_author` and `selector` is enforced.

```toml
# evoh.toml
[models]
executor          = "github-copilot/gpt-6-luna#xhigh"
executor_subagent = "github-copilot/gpt-6-luna#xhigh"
signal_worker     = "github-copilot/gpt-6-luna#xhigh"
improver_author   = "github-copilot/claude-opus-5.5#high"
rlm_root          = "github-copilot/gpt-6.1-sol#high"
rlm_sub           = "github-copilot/gpt-6-luna#medium"
selector          = "github-copilot/gpt-6.1-sol#high"
reflector         = "github-copilot/gpt-6.1-sol#high"
consolidator      = "github-copilot/gpt-6.1-sol#high"
reviewer          = "github-copilot/gemini-4-neon"
judge_panel       = [
  "github-copilot/gemini-4-neon",
  "github-copilot/claude-opus-5.5#xhigh",
  "github-copilot/gpt-6.1-sol#high",
]

[models.controlled]
executor = "calibrated"  # Or pin an explicit provider/model#variant in an experiment protocol

[runtime]
opencode_version = "v2.4.4"
compaction_background = false
deny_external_directory = true
suppress_titles = true
default_wall_timeout_s = 900
default_step_cap = 128
min_free_disk_gb = 4.0   # below it no stream task or evaluation unit starts (exit 5); 0 turns the check off

[budget.defaults]
max_requests = 200
max_output_tokens = 2000000
max_wall_seconds = 7200.0
max_peak_memory_mb = 8192
```

### 3. Using the Plugin Within OpenCode

#### A. Inspecting Health & Captures from the CLI (`observe` mode)

Once configured in `opencode.json`, run OpenCode normally in that workspace. The `evoh-gateway` plugin exposes an HTTP RPC namespace (`evoh`) that you can query directly through `opencode api`:

```bash
# Confirm the plugin loaded and inspect capture/replay counters
opencode api post "/api/rpc/evoh/health?location[directory]=$(pwd)" \
  --data '{"input":{}}'

# Read captured HTTP request/response scaffolding and tool execution records
opencode api post "/api/rpc/evoh/getCaptures?location[directory]=$(pwd)" \
  --data '{"input":{}}'

# Switch modes dynamically (e.g. observe -> replay) without restarting OpenCode
opencode api post "/api/rpc/evoh/setMode?location[directory]=$(pwd)" \
  --data '{"input":{"mode":"replay","suppressTitles":true}}'
```

If `captureDir` is set, every `http.request`, `http.response`, and `tool.execute.after` event is also written as newline-delimited JSON to `<captureDir>/gateway-captures.jsonl`.

#### B. Exact-Input `session.generate` & Zero-Spend Replay from Python

For Harness2 improver/selector role calls or zero-provider-spend testing, `OpenCodeGatewayService` launches an isolated private `opencode v2.4.4 serve` instance with the pinned plugin and drives the RPC contract automatically:

```python
from pathlib import Path
from core.config import ModelRef
from core.gateway import (
    DEFAULT_PLUGIN_DIR,
    OpenCodeGatewayService,
    make_openai_sse_replay_body,
)

model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
offline_provider = {
    "evoh-replay": {
        "name": "Offline Replay",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://127.0.0.1:1/v1", "apiKey": "dummy"},
        "models": {"mock-model": {"modelID": "mock-model", "name": "Mock"}},
    }
}

with OpenCodeGatewayService(
    workspace_dir=Path("/tmp/opencode/evoh-demo/ws"),
    state_root=Path("/tmp/opencode/evoh-demo/state"),
    model=model,
    plugin_path=DEFAULT_PLUGIN_DIR,
    plugin_mode="replay",
    custom_providers=offline_provider,
) as client:
    # 1. Register a deterministic HTTP replay rule (zero network egress)
    client.register_replay(
        rule_id="demo-1",
        kind="generate",
        status=200,
        headers={"content-type": "text/event-stream; charset=utf-8"},
        body=make_openai_sse_replay_body("Choice: A", model="mock-model"),
        uses=1,
    )

    # 2. Call POST /api/session/{id}/generate with exact system & messages via RPC
    reply = client.generate_exact(
        role="selector",
        model=model,
        system=["You are a blind deliverable selector."],
        messages=[{"role": "user", "text": "Select the best candidate."}],
        replayed=True,
    )
    print(reply.text)  # -> "Choice: A"
```

To restore completely stock OpenCode behavior (property P6), remove the plugin entry from `opencode.json` (and any injected workspace `AGENTS.md`).

---

## Preparing tasks; the Prototype A pilot and author study

Mined Maven tasks (`evoh mine`, `prepare-task`) are the other way to define tasks: bundles with a reference fix and
hidden reference tests. The recorded Prototype A task bundles (`work/evoh-a-pilot/tasks/`) are read-only inputs; new
research bundles and study outputs go under `work/evoh-b/`. Task-supply generators (fault injection, RAF, logprof,
compositional tasks) take the repository, module and output locations as required flags; Gson's logprof templates
are supply data in `supply_data/gson/`. The pilot and author study now run the main arm on the evoh-b
surface and the faithful arm on the C1–C7 surface, each with its own run prefix and the held task envelope.

```bash
cd prototypes/evoh-b
# Validate specific mined commits offline (JDK 21 + pinned Maven, answer-free repo as read-only tail);
# writes <out>/registry.jsonl and <out>/rejected.jsonl. Briefs contain no SHA and no hidden test names.
.venv/bin/evoh prepare-task --repo <repository> --name <name> --out-dir <tasks-root> --limit 40 --target 2 \
  --config ../../work/evoh-b/evoh-research.toml   # [toolchain]; or --java-home/--mvn/--m2-repo

# Zero-spend rehearsal of the whole pilot (every model call answered by the replay plugin;
# real Maven assessment and hidden evaluation still run):
.venv/bin/evoh pilot --dry-run --task <bundle> --task <bundle> --out-dir /tmp/opencode/evoh-pilot-dry

# LIVE pilot (provider spend, guarded): calibration (stock H0, #medium vs #xhigh) -> H2-adapted with
# live B1/B2/B3 on the task with headroom -> optional H2-code-faithful (k=1).
.venv/bin/evoh pilot --task <bundle> --task <bundle> --out-dir <dir> --cap-usd 25 --margin-usd 4 --max-rounds 1

# Semantic screen (§7.3 step 4): flag tasks whose hidden tests pin exact new message strings or a
# new API the brief does not name. Writes <tasks-dir>/screen.jsonl.
.venv/bin/evoh screen-tasks --tasks-dir <tasks-root>

# Author study (LIVE unless --dry-run): calibrate every screen-eligible task, pick the tasks with
# headroom, then per task run H2-adapted once per improver-author model (default: the configured
# improver_author and selector roles) from the same base runs, plus c1 replicates, the §16.2 same-facts retry per author,
# facts-only / procedure-only ablations (split by a neutral third-family judge: the first judge-panel model no
# author shares a family with, `gemini-4-neon` by default; the recorded study used Kimi K3), a blind cross-arm
# selection and a blind two-order judge of the composed harnesses by that model.
.venv/bin/evoh author-study --tasks-dir <tasks-root> --out-dir <dir> --n-tasks 3 --cap-usd 50
```

The pilot writes `report.json`, `report.md`, `ledger.json`, every run's artifacts (trajectory,
`deliverable.diff`, `t0_checks.md`, `assessment.json`, `episode/replay_rules.json`) and every improver
session's audit trail (`*.mission.md`, `*.response.md`, `*.meta.json`, harvested harness) under the
output directory. The author study writes `study_report.json`/`study_report.md` and the same
per-run and per-session artifacts. Hidden-test logs go to `<out>/hidden_eval_logs/`, never into run
directories, editor contexts or task bundles.

Recorded evidence:
- Hidden outcomes are test-granular: each run's hidden signal carries the fail-to-pass pass count and a
  behavior class per failing test (`message_only`, `wrong_type`, `other`); reports show
  `f2p passed` and `behavior ok`. B3 logs are built twice, with binary and graded hidden labels.
- The plugin writes any capture body larger than its 256 KB in-memory bound to
  `captures/bodies/<kind>-<seq>.txt`; `replay_rules.json` is rebuilt from those, so fixtures are complete.
- B1 root turns (reply, code, REPL output, sub-call count) are saved as `b1_turns/<tag>/*.turnN.json`.
- The ledger records cache-read, cache-write and reasoning tokens per session.

## Layout

- `plugin/` — OpenCode v2.4.4 TypeScript plugin: capture, exact-input `session.generate`, fail-closed replay,
  the feature layer (profiles, views, `evoh_recall`/`evoh_note`, `evoh_program`), the editor-only
  `evoh_shell` (`src/editor-shell.ts`), and TUI commands.
- `core/` — Python package and `evoh` CLI (see the design-to-code map above). Prototype A modules that evoh-b
  still uses unchanged in role: the Harness2 port (`h2_prompts.py` vendored, `prompts_v2.py`, `h2_context.py`,
  `h2_selection.py`, `h2_library.py`, `improver_adapter.py`), execution and assessment (`gateway.py`,
  `launcher.py`, `signals.py`, `tasks.py`, `mining.py`), the daily lane (`daily.py`, `daily_cli.py`,
  `profiles.py`, `sidecar.py`), T1 workers, task supply and the P-track studies (`stream.py`, `p_studies.py`).
- `policies/` — assessment protocols, empty H0 harness, C9–C12 defaults, language profiles (`profiles/`), the four
  seed programs (`programs/`, Java/Maven only), the seed C11 hooks policy (`c11_hooks.json`) and the editor program
  template (`templates/`).
- `core/vendor/harness_cg/` — the harness-cg RLM REPL worker (MIT, vendored with attribution); `[toolchain]
  rlm_worker` overrides it.
- `supply_data/` — repository-specific task-supply data (Gson logprof templates), passed with `--templates-dir`.
- `tests/` — pytest + Hypothesis.
- `HANDOFF.md` — status and open items; `INSTALL.md` — daily use.
