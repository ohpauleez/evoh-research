# EvoH Prototype B (`prototypes/evoh-b/`)

An archive-based evolutionary harness around frozen language models, implemented from
[`docs/evoh_prototypeB.md`](../../docs/evoh_prototypeB.md) (revision 2.1, 2026-12-09) on top of a copy of
Prototype A (`prototypes/evoh-a/`, frozen). Read [`HANDOFF.md`](HANDOFF.md) for status, evidence and open items.

evoh-b runs DEV tasks in a **block-frozen stream**. Within a task, the H2 recursion (base runs, B1 analysis,
an `agg` population of INV/DOM candidates and composers, optional sequential refinement) is steered by
Fitness v2, B3 and the improver library; after selection, a **generic harness tree** is derived from the
adopted tree, re-executed, and promoted into an **archive** at block end, so tasks in later blocks start from
it. Executor runs carry a randomized run-start visibility arm, C10 required checks, C11 LM programs and C12
budgets. All learning (archive values, experience bank, improver library, visibility policy, fitness
version, parent selection, B3) happens only at block ends, by publishing a new immutable state version.

**Status: partially qualified.** The implementation review [`review_a.md`](../../review_a.md) found 13
problems; the remediation and what is still open are in [`HANDOFF.md`](HANDOFF.md). Nothing has run against a
real provider.

Documentation drift corrected from Prototype A (Tier A12): Prototype A's B3 only logged boundary decisions
and had label and cost defects (fixed here: Tier A4, D-9); `followup_review.md` was never committed, and the
review that governs evoh-b is [`evoh_b_review.md`](../../evoh_b_review.md).

## Running a stream

```bash
cd prototypes/evoh-b
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
(cd plugin && bun install)

# Plan only: route the DEV tasks through the frozen manifest and print the blocks.
.venv/bin/evoh stream --out-dir /tmp/opencode/evoh-stream --dry-run

# Zero spend: real OpenCode v2.4.4, plugin, sidecar, Maven T0 and hidden evaluation; a local mock model.
.venv/bin/evoh stream --out-dir /tmp/opencode/evoh-stream-mock --mock --limit 2 --block-size 1 --base-runs 1

# LIVE (provider spend; guarded by --cap-usd; needs operator approval for the Phase 8 budget).
# Phase 6 L2: the C10 lifecycle on real executor runs (about $0.02; `--mock` for zero spend).
.venv/bin/evoh live-check c10 --out-dir ../../work/evoh-b/<run>/phase6-c10
# Phase 8 L2 qualification: block 1 at k=1, block 2 at k=2 (the required k=2 smoke run).
# (as run on 2026-12-09: $5.98 + $10.85; the ledger carries block 1's spend into block 2's cap)
.venv/bin/evoh stream --out-dir ../../work/evoh-b/<run>/phase8-stream --task gson-56283e3343 --forced-k 1 \
    --block-size 1 --cap-usd 48.5 --margin-usd 4
.venv/bin/evoh stream --out-dir ../../work/evoh-b/<run>/phase8-stream --task gson-2bc8b5ea5b --forced-k 2 \
    --block-size 1 --append --cap-usd 48.5 --margin-usd 4

# Lifecycle evaluation (2026-12-10; work/evoh-b/live-lifecycle-20261210/README.md).
# C11 call-state matrix: accepted, abstained, oracle_rejected, refused (about $0.05).
.venv/bin/evoh live-check c11 --out-dir ../../work/evoh-b/<run>/c11-matrix
# A forced-ablation stream (qualification settings; all part of the stream identity).
.venv/bin/evoh stream --out-dir ../../work/evoh-b/<run>/stream-f --task gson-56283e3343 --forced-k 1 --block-size 1 \
    --seed-programs --force-ablations --max-ablation-components 4 --improver-cap 2 --cap-usd 15 --margin-usd 2.2
# Improver check: re-run production B2 reflection on a recorded task, then admit its lesson before block 1.
.venv/bin/evoh live-check improver-reflect --source-stream ../../work/evoh-b/<run>/stream-f --block block-003 \
    --task gson-2bc8b5ea5b --out-dir ../../work/evoh-b/<run>/improver-check/reflect
.venv/bin/evoh stream --out-dir ../../work/evoh-b/<run>/improver-check/stream --task gson-b8bc58254c --forced-k 1 \
    --block-size 1 --seed-programs --seed-improver ../../work/evoh-b/<run>/improver-check/reflect/improver_seed.json \
    --improver-cap 2 --cap-usd 15 --margin-usd 2.2
# Which C11 and improver-library transitions were observed, with evidence.
.venv/bin/evoh lifecycle-report --stream ../../work/evoh-b/<run>/stream-f --c11-check ../../work/evoh-b/<run>/c11-matrix \
    --out lifecycle_report.json --markdown lifecycle_report.md
```

Options worth knowing: `--arm main|faithful|stock` (the H2-code-faithful-on-OpenCode-V2 arm and the stock
comparator run through the same runner), `--start parent|research-champion|h0`, `--k` (largest width B3 may
choose; default 1), `--forced-k` (pin the width; logged as a deterministic decision), `--refine-rounds`,
`--off <mechanism>` (ablation arms: `fitness_v2`, `b1_analyzer`, `b2_library`, `experience_bank`,
`visibility_control`, `c10_required_checks`, `c11_programs`, `c12_call_budget`, `parent_inheritance`,
`b3_allocator`), `--b3-mode logged|acting`, `--ablations` (lets B3 buy leave-one-out ablations),
`--no-purchases` (B3 never buys extra replicates), `--faithful-k 1|2` and `--faithful-schedule agg|seq`.
Qualification settings: `--force-ablations` (always buy the ablations; logged as a non-randomized decision),
`--max-ablation-components N` (components ablated per purchase; default 1), `--seed-programs` (offer the seed C11
programs to runs whose tree has none), `--improver-cap N` (active improver lessons) and `--seed-improver FILE`
(admit operator-supplied lessons through the consolidator as their own published version before the first block).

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
- **After a crash.** Gateways scrub their seeded Copilot credential when they stop; a crashed process never stops
  them. The next process to own the stream scrubs any credential left in gateway state under it
  (`credential_scrub.jsonl` records counts). For other directories (live checks), run
  `evoh scrub-credentials --root <dir>` when nothing there is running.

**Budget.** One ledger journal per stream (`ledger.jsonl`, fsynced, exclusively locked) survives restarts.
- Calls in flight when a process died keep their reserved observable units. In dollars, a call without a reported
  cost counts toward `--cap-usd` with an allowance ($0.25), or with the cost its streaming log already reported
  if that is more (an interrupted editor session can cost several times the allowance).
- Executor-side sub-calls (C11 programs, `evoh_rlm_query`) draw on a per-run envelope reserved from the stream
  ledger before the run starts.
- Block-end model calls (consolidator, deduplicator) consult the same spend guard.
- The observable-unit caps per task come from `[budget.stream]` in `evoh.toml`.

**Outputs under `--out-dir`:**
- `stream.json` (definition), `stream.lock`, `ledger.jsonl`, `stream_report.json`;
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
| D-6 C11 programs | `core/programs.py`, `policies/programs/locate_entry_points/`, `core/sidecar.py` |
| D-7 LID | `core/lid_telemetry.py` |
| D-9 B3 | `core/b3_allocator.py` (`EpsilonRandomizedB3Allocator`) |
| Tier E tasks and assessors | `core/task_spec.py`, `core/vek_tasks.py`, `core/frontier_tasks.py`, `core/compositional_tasks.py` |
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

#### Model Roles & Budgets (`evoh.toml`)

Model assignments live in `prototypes/evoh-b/evoh.toml` and resolve in order:
`built-in defaults < user < repository < experiment protocol < daily session override`.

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
| `reviewer` | `kimi-k3#max` | Cross-family T1 code review around runs (optional). | **Optional / low** — 0 unless purchased (e.g., randomized `p=0.5` in Stage 4b). | **Must use a different model family** from `improver_author` and `selector` in controlled experiments. |
| `judge_panel` | `kimi-k3#max`, `claude-opus-5.5#xhigh`, `gpt-6.1-sol#high` | Blinded diagnostic/audit evaluation panel (T1). | **Rare** — diagnostics, tie-breaks, and audits only (never in the inner recursion loop). | Multi-family panel; must include at least one family independent of `improver_author` and `selector`. |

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
reviewer          = "github-copilot/kimi-k3#max"
judge_panel       = [
  "github-copilot/kimi-k3#max",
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

The recorded Prototype A task bundles (`work/evoh-a-pilot/tasks/`) are read-only inputs; new task bundles
and study outputs go under `work/evoh-b/`. The pilot and author study now run the main arm on the evoh-b
surface and the faithful arm on the C1–C7 surface, each with its own run prefix and the held task envelope.

```bash
cd prototypes/evoh-b
# Validate specific mined commits offline (JDK 21 + pinned Maven, answer-free repo as read-only tail);
# writes <out>/registry.jsonl and <out>/rejected.jsonl. Briefs contain no SHA and no hidden test names.
.venv/bin/evoh prepare-task --repo ../../references/projects/gson --name gson \
  --out-dir ../../work/evoh-b/tasks/gson --since 2026-06-01 --limit 40 --target 2 \
  --only gson-d9b5079eaa --only gson-fdb93ae603

# Zero-spend rehearsal of the whole pilot (every model call answered by the replay plugin;
# real Maven assessment and hidden evaluation still run):
.venv/bin/evoh pilot --dry-run --task <bundle> --task <bundle> --out-dir /tmp/opencode/evoh-pilot-dry

# LIVE pilot (provider spend, guarded): calibration (stock H0, #medium vs #xhigh) -> H2-adapted with
# live B1/B2/B3 on the task with headroom -> optional H2-code-faithful (k=1).
.venv/bin/evoh pilot --task <bundle> --task <bundle> --cap-usd 25 --margin-usd 4 --max-rounds 1

# Semantic screen (§7.3 step 4): flag tasks whose hidden tests pin exact new message strings or a
# new API the brief does not name. Writes <tasks-dir>/screen.jsonl.
.venv/bin/evoh screen-tasks --tasks-dir ../../work/evoh-b/tasks/gson

# Author study (LIVE unless --dry-run): calibrate every screen-eligible task, pick the tasks with
# headroom, then per task run H2-adapted once per improver-author model (default Opus 5.5 xhigh vs
# Sol 6.1 high) from the same base runs, plus c1 replicates, the §16.2 same-facts retry per author,
# facts-only / procedure-only ablations (split by a neutral Kimi K3), a blind cross-arm selection and
# a blind two-order Kimi K3 judge.
.venv/bin/evoh author-study --tasks-dir ../../work/evoh-b/tasks/gson --n-tasks 3 --cap-usd 50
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
- `policies/` — assessment protocols, empty H0 harness, C9–C12 defaults, the seed program `locate_entry_points`.
- `tests/` — pytest + Hypothesis.
- `HANDOFF.md` — status and open items; `INSTALL.md` — daily use.
