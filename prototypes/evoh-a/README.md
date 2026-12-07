# Evoh Prototype A

Prototype of the design in [`docs/evoh_prototypeA_rev2.md`](../../docs/evoh_prototypeA_rev2.md): a faithful
Harness2 port on OpenCode v2.4.4 for Java repository tasks, with the B1 evidence analyzer, B2 managed
library and B3 allocator wired into the live recursion. Code exists for Stages 0–6 and parallel-track
P1–P3, but most stage acceptance gates have not been run; see `HANDOFF.md` for what is verified,
including the bounded live pilot.

## Getting Started

For daily use in your own repositories (install, profiles, TUI commands, reset), see
[`INSTALL.md`](INSTALL.md). The rest of this section covers the research setup.

### Prerequisites

- **OpenCode `v2.4.4`** (`opencode --version` → `opencode v2.4.4`)
- **Bun** (`>= 1.3`) for TypeScript plugin dependencies, typechecking, and tests
- **Python 3.12+** and **`uv`** for the Python kernel, Harness2 v2 port, and CLI

### 1. Build & Install the Plugin

OpenCode V2 loads local TypeScript plugin entrypoints (`exports["."]`) directly—no separate transpilation or bundling step is required. Install dependencies and verify the plugin with strict typechecking and unit tests:

```bash
cd prototypes/evoh-a/plugin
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
      "package": "<repo>/prototypes/evoh-a/plugin",  // <repo>: your checkout of this repository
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
cd prototypes/evoh-a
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

Model assignments live in `prototypes/evoh-a/evoh.toml` and resolve in order:
`built-in defaults < user < repository < experiment protocol < daily session override`.

| Role | Default | Primary Function | Call Frequency | Sizing & Cost Guidance |
| --- | --- | --- | --- | --- |
| `executor` | `gpt-6-luna#xhigh` *(daily)* / calibrated *(controlled)* | Solves the coding task inside OpenCode (multi-turn agent loop). | **Highest** — 1 run in daily use; **11 full multi-turn runs** per adapted task (`b=2, R_max=3`, or `4k` in code-faithful). | Primary latency & volume driver. Use a fast, strong coding model (`medium` in controlled streams if `xhigh` latency dominates). |
| `executor_subagent` | `gpt-6-luna#xhigh` | Delegated C5 subagents spawned by the executor when present. | **Low–medium** — 0 in stock H0; invoked only if a candidate harness adds C5 subagents. | Match `executor` capability or step down one tier for routine read/search subagents. |
| `signal_worker` | `gpt-6-luna#xhigh` | LLM-backed T1 signal workers (`test-writer`, etc.; `analyzer-runner` makes 0 model calls). | **Optional / low** — 0 by default; 1–2 per round when T1 signal purchases are enabled. | Fast coding model; deterministic checks avoid LLM calls altogether. |
| `improver_author` | `claude-opus-5.5#xhigh` | Proposes INV/DOM harness edits and composes candidates in `context/harness/` (multi-turn agent session). | **High cost lever** — **9 multi-turn sessions** per adapted task (`3 * R_max`, or `3k` in code-faithful); 0 in normal daily use. | Highest per-session cost. Needs strong reasoning/editing; stepping this down is the #1 budget lever for large sweeps. |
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
improver_author   = "github-copilot/claude-opus-5.5#xhigh"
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

## Preparing tasks and running the live pilot

```bash
cd prototypes/evoh-a
# Validate specific mined commits offline (JDK 21 + pinned Maven, answer-free repo as read-only tail);
# writes <out>/registry.jsonl and <out>/rejected.jsonl. Briefs contain no SHA and no hidden test names.
.venv/bin/evoh prepare-task --repo ../../references/projects/gson --name gson \
  --out-dir ../../work/evoh-a-pilot/tasks --since 2026-06-01 --limit 40 --target 2 \
  --only gson-d9b5079eaa --only gson-fdb93ae603

# Zero-spend rehearsal of the whole pilot (every model call answered by the replay plugin;
# real Maven assessment and hidden evaluation still run):
.venv/bin/evoh pilot --dry-run --task <bundle> --task <bundle> --out-dir /tmp/opencode/evoh-pilot-dry

# LIVE pilot (provider spend, guarded): calibration (stock H0, #medium vs #xhigh) -> H2-adapted with
# live B1/B2/B3 on the task with headroom -> optional H2-code-faithful (k=1).
.venv/bin/evoh pilot --task <bundle> --task <bundle> --cap-usd 25 --margin-usd 4 --max-rounds 1

# Semantic screen (§7.3 step 4): flag tasks whose hidden tests pin exact new message strings or a
# new API the brief does not name. Writes <tasks-dir>/screen.jsonl.
.venv/bin/evoh screen-tasks --tasks-dir ../../work/evoh-a-pilot/tasks

# Author study (LIVE unless --dry-run): calibrate every screen-eligible task, pick the tasks with
# headroom, then per task run H2-adapted once per improver-author model (default Opus 5.5 xhigh vs
# Sol 6.1 high) from the same base runs, plus c1 replicates, the §16.2 same-facts retry per author,
# facts-only / procedure-only ablations (split by a neutral Kimi K3), a blind cross-arm selection and
# a blind two-order Kimi K3 judge.
.venv/bin/evoh author-study --tasks-dir ../../work/evoh-a-pilot/tasks --n-tasks 3 --cap-usd 50
```

The pilot writes `report.json`, `report.md`, `ledger.json`, every run's artifacts (trajectory,
`deliverable.diff`, `t0_checks.md`, `assessment.json`, `episode/replay_rules.json`) and every improver
session's audit trail (`*.mission.md`, `*.response.md`, `*.meta.json`, harvested harness) under the
output directory. The author study writes `study_report.json`/`study_report.md` and the same
per-run and per-session artifacts. Hidden-test logs stay with the task bundle, never in run
directories.

Recorded evidence:
- Hidden outcomes are test-granular: each run's hidden signal carries the fail-to-pass pass count and a
  behavior class per failing test (`message_only`, `wrong_type`, `other`); reports show
  `f2p passed` and `behavior ok`. B3 logs are built twice, with binary and graded hidden labels.
- The plugin writes any capture body larger than its 256 KB in-memory bound to
  `captures/bodies/<kind>-<seq>.txt`; `replay_rules.json` is rebuilt from those, so fixtures are complete.
- B1 root turns (reply, code, REPL output, sub-call count) are saved as `b1_turns/<tag>/*.turnN.json`.
- The ledger records cache-read, cache-write and reasoning tokens per session.

## Layout

- `plugin/` — Pinned OpenCode `v2.4.4` TypeScript plugin. Server part (`src/index.ts`): observe-only capture,
  exact-input `session.generate` via RPC, fail-closed HTTP replay (`event.response`), response capture, title
  suppression; with `features: true`, the P-track feature layer (`features.ts`, `register.ts`, `sidecar.ts`):
  per-session profiles, evoh tools gated in the `context` hook, views, compaction, idle capture, and a circuit
  breaker around the Python sidecar. TUI part (`src/tui.ts`): `/evoh-status`, `/evoh-capture`, `/evoh-profile`,
  `/evoh-card`.
- `core/` — Python 3.12 package (`evoh` CLI):
  - **Harness2 port (faithful)**
    - `h2_prompts.py` — Harness2 `core/prompts.py` vendored verbatim (Apache-2.0); only the two import
      lines differ, plus an added `opencode_v2` surface block (C1–C7; editor plugins excluded).
    - `prompts_v2.py` — Java/Maven `BenchPrompts` (Harness2's own repository-maintenance profile plus a
      Java lens) and the two prompt configurations: code-faithful (upstream jobs) and adapted (upstream
      jobs + appended Evoh evidence blocks, P12-clean).
    - `h2_context.py`, `h2_selection.py`, `h2_library.py` — ports of `context.py` (evidence as files,
      full trajectories, pool, library, tripwires), `selection.py` (blind file-reading selector,
      neutral fallback, trivial pools, reflection/experience) and `library.py` (adopted trees +
      `EXPERIENCE.md` + `INDEX.md`).
    - `recursion_v2.py` — `run_code_faithful_sequential` (k rounds, 4k/3k identity) and
      `run_adapted_nested_sequential` (b, R_max decoupled; T0-gated, incumbent-eligible nested log;
      `RecursionHooks` for B1 analysis, B2 lessons, B3 allocation, spend guard).
    - `improver_adapter.py` — `GatewayProposer`: Harness2's session contract (`MISSION.md`,
      `output/answer.md`, retry on empty reply, harvest) on private OpenCode services with V2
      permission profiles; `ScriptedProposer` for tests.
    - `harness_tree.py`, `substrate_v2.py` — C1–C7 tree validation (aggregated, actionable errors) and
      Harness2 `workspace_agents_md` delivery (`compose_agent_body`, skills, subagents, scripts).
  - **Execution and assessment**
    - `gateway.py` — private service controller, permission profiles (last-match-wins ordering),
      `run_episode` (deterministic permission/form answering, step-cap-sized reservations, replay export),
      replay helpers (`make_openai_sse_tool_call_body`, `register_replay_rules`).
    - `mining.py`, `tasks.py` — miner, redacted briefs, offline validator (parent must fail for the
      right reason), task registry, isolated hidden evaluation.
    - `signals.py`, `launcher.py` — assessment protocol v2 (baseline-relative regressions, candidate-test
      signal, Error Prone/jdeps differential, test-weakening detection) and `JavaOpencodeLauncher`
      (opaque workspaces, offline Maven env, protected build files).
    - `pilot.py` — the bounded live pilot (calibration, H2 with B1/B2/B3, code-faithful), spend guard,
      dry-run mode, harness-delivery check, report.
    - `task_screen.py` — semantic task screen (message pins, unnamed new API, T0 conflicts).
    - `author_study.py` — improver-author comparison with same-facts retry, facts/procedure ablations,
      blind cross-arm selection, blind pairwise judge and automatic novelty/transfer metrics (`--lean`
      drops the judge and ablations).
    - `symptom_probe.py`, `probe_eval.py` — symptom-reproduction probes written from the brief,
      validated on the start state, scored per candidate; gate and selector-evidence measurement.
    - `recorded_runs.py`, `b1_rerun.py` — rebuild runs, signals, interventions and selection pools from
      a study directory; re-run B1 live on that recorded evidence.
    - `artifacts.py` — readers for archived studies: plain or `.xz` artifacts, and rebuilding a run's
      workspace from its `workspace.patch` (see `HANDOFF.md` §4a).
  - **B components and kernel** — `b1_analyzer.py`, `b1_benchmark.py`, `rlm_runtime.py` (B1);
    `b2_library.py`, `store.py` (B2); `b3_allocator.py` (B3); `lid_telemetry.py` (Option D);
    `records.py`, `ledger.py`, `assignment.py`, `calibration.py`, `config.py`, `projection.py`,
    `verifiers.py`; earlier parallel-track stubs `daily_memory.py`, `bpe_se.py`, `signal_workers.py`, `stage6_eval.py`.
  - **Parallel track P1–P3** (`full-p-plan.md`; status in `work/evoh-p-track/README.md`)
    - Daily use (P1): `profiles.py` (profiles, repo config, tool gating), `sidecar.py` (JSON-lines server the
      plugin starts), `daily.py` + `daily_cli.py` (`evoh daily …`: capture, keyed splits, distillation, memory
      block, install/uninstall/reset/status/card), `redaction.py` (fail-closed redaction), `memory_backend.py`,
      `rlm_tool.py`, `p1_gates.py`.
    - Executor extensions (P2): `executor_state.py` (Belief/Progress/Experience, verbs, visibility arms),
      `stream.py` (block-parallel streams with per-arm memory), `p_studies.py` (`evoh p-study rqa1|experience|rqa2`),
      `belief_check.py` (Belief accuracy by replay and re-execution), `role_model.py` (costed batch model calls).
    - T1 signals (P3): `t1_base.py` (worker contract), `bytecode_api.py`, `java_analyzers.py` (JaCoCo, PIT, JFR,
      Animal Sniffer, SpotBugs, JBMC), `gson_fuzz.py` + `java/GsonFuzzDriver.java`, `t1_model_workers.py`
      (test-writer, reviewer, symptom probe, spec-checker), `t1_dispatch.py`, `t1_java_eval.py`,
      `t1_calibration.py` (`evoh t1-calibrate`).
    - Task supply: `supply_common.py`, `raf_tasks.py` (reverse-applied fixes), `logprof_tasks.py` +
      `logprof_templates/`, `fault_inject.py`, `supply_report.py`.
    - Qualification and tests: `qualify_p.py` (Phase 0 spikes), `mock_provider.py` (scripted OpenAI-compatible
      provider for zero-spend runs).
- `policies/` — `assessment_v2.toml` (default; v1 kept for reference), empty base `harness_h0/`, B1 program
  notes, C9–C12 defaults.
- `tests/` — pytest + Hypothesis (277 tests). Many use real Maven, or real OpenCode with the mock provider;
  `EVOH_SKIP_SLOW=1` skips the slowest task-supply and fuzzing tests, and the Maven end-to-end analyzer test is
  opt-in (`EVOH_SLOW_JAVA=1`).
- `HANDOFF.md` — status, evidence and lessons; read it first.

## Quick Verification (Zero Provider Spend)

```bash
cd prototypes/evoh-a/plugin && bun run typecheck && bun run test
cd .. && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q
```
