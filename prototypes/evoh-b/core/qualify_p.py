"""Phase 0 OpenCode v2.4.4 qualification spikes for the parallel track (full-p-plan §4.1), zero spend.

Every spike runs a real private `opencode serve` against `MockProvider` (a local OpenAI-compatible
endpoint that records every request independently of the plugin) and checks one capability with a
recorded control. Results go to `--out`; live checks use the configured roles (`--config`).

| Item | Needed for | Check |
|---|---|---|
| tools | verbs, rlm_query | a plugin tool call executes, costs one step, and its result reaches the next request |
| context | views, memory | system blocks and evoh tools appear only in sessions whose profile has them |
| per-session | daily profiles | two sessions in one server: profile switched over RPC before the first prompt |
| compaction | "state replaces history" | the hook's result replaces the model compaction call |
| toggles | capture/profile switches | RPC toggles make no model request |
| idle capture | automatic capture | `experimental.idle` + idle clock capture the session (redacted, split assigned) |
| codemode | RQ-A2 comparison arm | `llm()` in Code Mode reaches the provider with the requested variant |
| P6 | B arms, daily stock | request bodies with the plugin in stock / evoh-observe equal those without the plugin |
| latency | daily evoh-observe | median added time per model call |
"""
from __future__ import annotations

import html
import json
from pathlib import Path
import re
import shutil
import statistics
import time
from typing import Any, Callable, Mapping, Sequence

from .config import ModelRef
from .daily import RepoData
from .gateway import DEFAULT_PLUGIN_DIR, OpenCodeGatewayService, run_episode
from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder, Step, system_text, tool_names

EVOH_CMD = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "evoh"
MODEL = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
EVOH_TOOL_NAMES = {"evoh_track", "evoh_commit", "evoh_recall", "evoh_note", "evoh_rlm_query"}
# Markers only evoh blocks contain (the mock model's own name, "EvoH Mock Model", also says evoh).
EVOH_MARKERS = re.compile(r"<evoh-state>|evoh_(?:track|commit|recall|note|rlm_query)|Workspace summary:|Prior experience in this repository|FIRST turn:")


def _workspace(root: Path, *, config: str | None = None) -> Path:
    ws = root / "ws"
    (ws / "src").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "A.java").write_text("class A {\n  int x;\n}\n")
    if config is not None:
        (ws / ".evoh").mkdir(exist_ok=True)
        (ws / ".evoh" / "config.toml").write_text(config)
    return ws


def _service(root: Path, ws: Path, mock: MockProvider, *, plugin: bool = True, features: Mapping[str, Any] | None = None,
             config_extra: Mapping[str, Any] | None = None) -> OpenCodeGatewayService:
    extra: dict[str, Any] = {}
    if features is not None:
        extra = {"features": True, "evohCommand": str(EVOH_CMD), "dataRoot": str(root / "data"),
                 "secretPath": str(root / "secret"), **features}
    return OpenCodeGatewayService(
        workspace_dir=ws, state_root=root / "state", model=MODEL, plugin_path=DEFAULT_PLUGIN_DIR if plugin else None,
        plugin_mode="observe", custom_providers=mock.provider_config(), plugin_options_extra=extra, config_extra=config_extra,
    )


def _episode(svc: OpenCodeGatewayService, client: Any, out: Path, message: str, *, session_id: str | None = None) -> Any:
    return run_episode(service=svc, client=client, run_id=out.name, message=message, output_dir=out, model=MODEL,
                       timeout_s=120, session_id=session_id, export_replay=False)


def _fresh(base: Path, name: str) -> Path:
    root = base / name
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    return root


def _content(message: Mapping[str, Any]) -> str:
    c = message.get("content")
    return c if isinstance(c, str) else json.dumps(c)


_STATE_UPDATE = re.compile(r"\n?<system-update>\nEvoH harness state for this turn.*?</system-update>\s*$", re.S)


def prefix_stable(bodies: Sequence[Sequence[Mapping[str, Any]]]) -> bool:
    """Each request repeats the previous request's messages exactly, apart from the per-turn state message
    at its tail (a chat route wraps it as `<system-update>` text, merged into a trailing user message)."""
    for prev, nxt in zip(bodies, bodies[1:]):
        head = [dict(m) for m in prev]
        last = _STATE_UPDATE.sub("", _content(head[-1]))
        if last == _content(head[-1]):
            return False  # no state message at the tail
        if last.strip():
            head[-1] = {**head[-1], "content": last}
        else:
            head.pop()
        if [_content(m) for m in head] != [_content(m) for m in nxt[: len(head)]] or \
                [m.get("role") for m in head] != [m.get("role") for m in nxt[: len(head)]]:
            return False
    return True


def feature_health_failures(health: Mapping[str, Any], *, views: bool = True) -> list[str]:
    """Why a run's plugin health (`featureStatus` result or its `health`) disqualifies it.

    A views arm must fail qualification rather than silently run without views (H8): any render that
    did not happen or failed, any feature call refused for the sidecar protocol, and (with `views`) a
    handshake that never succeeded. A missing counter counts as a failure (an older plugin cannot show it).
    """
    h = health.get("health") if isinstance(health.get("health"), Mapping) else health
    out: list[str] = []
    for key in ("renderFailures", "protocolRefusals"):
        value = h.get(key)
        if value != 0:
            out.append(f"{key}={value!r}")
    if views and h.get("protocolState") != "ok":
        out.append(f"protocolState={h.get('protocolState')!r}")
    if h.get("dailyProtocolError"):
        out.append(f"dailyProtocolError={str(h.get('dailyProtocolError'))[:200]!r}")
    return out


def q_tools_and_context(base: Path) -> dict[str, Any]:
    root = _fresh(base, "tools")
    ws = _workspace(root)
    steps = [Step("tool", tool="evoh_commit", args={"subgoal": "check", "description": "check state", "status": "active"}),
             Step("tool", tool="evoh_track", args={}), Step("text", "Done.")]
    with MockProvider(ScriptedResponder(steps)) as mock:
        svc = _service(root, ws, mock, features={"profile": "evoh-views", "arm": "always_on", "capture": False})
        with svc as client:
            ep = _episode(svc, client, root / "ep", "Check the workspace.")
            health = client.rpc("featureStatus", {"sessionID": ep.session_id})["result"]
        reqs = mock.agent_requests()
    tool_msgs = [m for m in reqs[-1]["body"]["messages"] if m.get("role") == "tool"]
    checks = {
        "episode_completed": ep.stop_reason == "completed",
        "three_agent_requests": len(reqs) == 3,  # one step per tool call, then the final answer
        "evoh_tools_offered": EVOH_TOOL_NAMES - {"evoh_rlm_query"} <= set(tool_names(reqs[0]["body"])),
        "rlm_tool_not_offered": "evoh_rlm_query" not in tool_names(reqs[0]["body"]),
        # Per-turn state goes after the history (C9 `state_placement = "tail"`), never into the system prompt.
        # (Chat routes wrap it as `<system-update>` text and escape its markup.)
        "state_after_history": all("<evoh-state>" in html.unescape(_content(r["body"]["messages"][-1]))
                                   and "<evoh-state>" not in html.unescape(system_text(r["body"])) for r in reqs),
        "anchor_on_first_turn_only": "FIRST turn" in _content(reqs[0]["body"]["messages"][-1])
                                     and "FIRST turn" not in json.dumps(reqs[1]["body"]["messages"]),
        "prefix_stable": prefix_stable([r["body"]["messages"] for r in reqs]),
        "commit_result_reached_model": any("check: active" in str(m.get("content")) for m in tool_msgs),
        "track_result_reached_model": any("## Belief" in str(m.get("content")) for m in tool_msgs),
        "no_render_failures": health["health"]["renderFailures"] == 0,
        "no_protocol_refusals": not feature_health_failures(health, views=True),
    }
    return {"item": "tools+context", "pass": all(checks.values()), "checks": checks,
            "render_latency_ms_p50": health["health"]["renderLatencyMsP50"],
            "health_failures": feature_health_failures(health, views=True)}


def q_per_session_profiles(base: Path) -> dict[str, Any]:
    root = _fresh(base, "per_session")
    ws = _workspace(root, config='[daily]\nprofile = "evoh-views"\ncapture = false\n[views]\narm = "hybrid"\n')
    with MockProvider(ScriptedResponder([])) as mock:
        svc = _service(root, ws, mock, features={})
        with svc as client:
            a = _episode(svc, client, root / "a", "Session A.")
            sid_b = client.create_session(title="b", model=MODEL, agent="build")
            switched = client.rpc("setSession", {"sessionID": sid_b, "profile": "stock"})["result"]
            b = _episode(svc, client, root / "b", "Session B.", session_id=sid_b)
        by_session: dict[str, list[dict[str, Any]]] = {}
        for r in mock.agent_requests():
            by_session.setdefault(r["session"], []).append(r["body"])
    body_a, body_b = by_session[a.session_id][0], by_session[sid_b][0]
    checks = {
        "switch_ok": switched.get("ok") is True,
        "a_has_views": "Details: evoh_track" in system_text(body_a) and "evoh_track" in tool_names(body_a),
        "b_has_nothing": not (EVOH_TOOL_NAMES & set(tool_names(body_b))) and EVOH_MARKERS.search(system_text(body_b)) is None,
        "b_completed": b.stop_reason == "completed",
    }
    return {"item": "per-session profiles", "pass": all(checks.values()), "checks": checks}


def q_compaction(base: Path) -> dict[str, Any]:
    root = _fresh(base, "compaction")
    ws = _workspace(root)
    out: dict[str, Any] = {"item": "compaction hook"}
    for mode in ("state", "default"):
        with MockProvider(ScriptedResponder([])) as mock:
            svc = _service(root / mode, ws, mock, features={"profile": "evoh-views", "arm": "hybrid", "capture": False, "compaction": mode})
            with svc as client:
                ep = _episode(svc, client, root / mode / "ep", "Keep the public API stable. Then say done.")
                before = len(mock.requests)
                client.request_json("POST", f"/api/session/{ep.session_id}/compact", body={})
                deadline = time.monotonic() + 20
                messages: Any = []
                while time.monotonic() < deadline:
                    messages = client.request_json("GET", f"/api/session/{ep.session_id}/message")
                    text = json.dumps(messages)
                    if '"compaction"' in text and ("Checkpoint" in text or len(mock.requests) > before):
                        break
                    time.sleep(0.5)
                out[mode] = {"provider_requests_for_compaction": len(mock.requests) - before,
                             "checkpoint_in_history": "Checkpoint (history replaced by state)" in json.dumps(messages),
                             "constraint_kept": "Keep the public API stable" in json.dumps(messages)}
    out["checks"] = {
        "state_mode_skips_model": out["state"]["provider_requests_for_compaction"] == 0 and out["state"]["checkpoint_in_history"],
        "state_mode_keeps_constraints": out["state"]["constraint_kept"],
        "default_mode_calls_model": out["default"]["provider_requests_for_compaction"] >= 1 and not out["default"]["checkpoint_in_history"],
    }
    out["pass"] = all(out["checks"].values())
    return out


def q_toggles_and_idle_capture(base: Path) -> dict[str, Any]:
    root = _fresh(base, "toggles")
    ws = _workspace(root, config='[daily]\nprofile = "evoh-observe"\ncapture = true\n')
    steps = [Step("tool", tool="shell", args={"command": "echo hello; echo token=ghp_" + "Z" * 36, "description": "echo"}), Step("text", "Done.")]
    with MockProvider(ScriptedResponder(steps)) as mock:
        svc = _service(root, ws, mock, features={"idleMinutes": 0.03})
        with svc as client:
            ep = _episode(svc, client, root / "ep", "Run a command please.")
            n0 = len(mock.requests)
            status = client.rpc("featureStatus", {"sessionID": ep.session_id})["result"]
            off = client.rpc("setSession", {"sessionID": ep.session_id, "capture": False})["result"]
            on = client.rpc("setSession", {"sessionID": ep.session_id, "capture": True})["result"]
            n1 = len(mock.requests)
            data = RepoData(ws, root / "data")
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not data.capture_revisions(ep.session_id):
                time.sleep(0.5)
            revs = data.capture_revisions(ep.session_id)
            cap = data.read_capture(revs[-1]) if revs else {}
            # A second, opted-out session is never captured.
            sid2 = client.create_session(title="optout", model=MODEL, agent="build")
            client.rpc("setSession", {"sessionID": sid2, "capture": False})
            _episode(svc, client, root / "ep2", "Second session.", session_id=sid2)
            time.sleep(4)
            opted_out = data.capture_revisions(sid2)
    text = json.dumps(cap)
    checks = {
        "status_ok": status.get("ok") is True,
        "toggles_ok": off.get("ok") is True and on.get("ok") is True,
        "toggles_make_no_model_request": n1 == n0,
        "idle_capture_stored": bool(revs),
        "capture_has_this_session_only": cap.get("session_id") == ep.session_id,
        "capture_has_messages": "Run a command please." in text,
        "capture_has_tool_event": "echo hello" in text,
        "secret_redacted": ("ghp_" + "Z" * 36) not in text,
        "split_assigned": cap.get("split") in ("DEV", "HOLDOUT", "VAULT"),
        "opted_out_session_not_captured": not opted_out,
    }
    return {"item": "toggles + idle capture", "pass": all(checks.values()), "checks": checks,
            "redaction_report": cap.get("redaction_report")}


def q_codemode_llm(base: Path) -> dict[str, Any]:
    root = _fresh(base, "codemode")
    ws = _workspace(root)
    code = f"const r = await llm('Say hi briefly', {{ model: '{PROVIDER_ID}/{MODEL_ID}#high' }}); return r;"
    steps = [Step("tool", tool="execute", args={"code": code}), Step("text", "Done.")]
    with MockProvider(ScriptedResponder(steps, aux_text="hi from llm")) as mock:
        svc = _service(root, ws, mock, plugin=False, config_extra={"experimental": {"codemode_agents": True}})
        with svc as client:
            ep = _episode(svc, client, root / "ep", "Use llm().")
        aux = [r for r in mock.requests if not r["body"].get("tools")]
        final = mock.agent_requests()[-1]["body"] if mock.agent_requests() else {}
    variant_seen = [r["body"].get("evoh_variant") for r in aux]
    checks = {
        "llm_reached_provider": len(aux) >= 1,
        "variant_honoured": "high" in variant_seen,
        "result_returned_to_model": "hi from llm" in json.dumps(final.get("messages", [])),
        "episode_completed": ep.stop_reason == "completed",
    }
    return {"item": "codemode llm()", "pass": all(checks.values()), "checks": checks, "variants_seen": variant_seen}


_VOLATILE_KEYS = ("prompt_cache_key", "user", "metadata", "safety_identifier")


def _normalized(body: Mapping[str, Any], ws: Path) -> str:
    b = {k: v for k, v in body.items() if k not in _VOLATILE_KEYS}
    text = json.dumps(b, sort_keys=True)
    return text.replace(str(ws), "<WS>")


def q_p6_equality(base: Path) -> dict[str, Any]:
    root = _fresh(base, "p6")
    variants: dict[str, Any] = {
        "no_plugin": {"plugin": False},
        "plugin_no_features": {"plugin": True},
        "plugin_stock": {"plugin": True, "features": {"profile": "stock", "capture": False}},
        "plugin_observe_daily": {"plugin": True, "features": {}, "config": '[daily]\nprofile = "evoh-observe"\ncapture = true\n'},
    }
    bodies: dict[str, list[str]] = {}
    for name, spec in variants.items():
        steps = [Step("tool", tool="read", args={"path": "src/A.java"}), Step("text", "Done.")]
        with MockProvider(ScriptedResponder(steps)) as mock:
            ws = _workspace(root / "shared", config=spec.get("config"))
            if spec.get("config") is None and (ws / ".evoh").exists():
                shutil.rmtree(ws / ".evoh")
            svc = _service(root / name, ws, mock, plugin=spec["plugin"], features=spec.get("features"))
            with svc as client:
                _episode(svc, client, root / name / "ep", "Read src/A.java and say done.")
            bodies[name] = [_normalized(r["body"], ws) for r in mock.agent_requests()]
            (root / f"{name}.bodies.json").write_text(json.dumps(bodies[name], indent=1))
    ref = bodies["no_plugin"]

    def diff(a: list[str], b: list[str]) -> str:
        if len(a) != len(b):
            return f"request count {len(a)} vs {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                n = next((k for k in range(min(len(x), len(y))) if x[k] != y[k]), min(len(x), len(y)))
                return f"request {i} differs at char {n}: {x[max(0, n - 80):n + 80]!r} vs {y[max(0, n - 80):n + 80]!r}"
        return ""

    checks = {name: diff(ref, b) == "" for name, b in bodies.items() if name != "no_plugin"}
    return {"item": "P6 request equality", "pass": all(checks.values()), "checks": checks,
            "diffs": {name: diff(ref, b) for name, b in bodies.items() if name != "no_plugin"}}


def q_latency(base: Path, *, steps: int = 12, reps: int = 2) -> dict[str, Any]:
    """Median per-call gap between consecutive agent requests, with and without the plugin (observe)."""
    root = _fresh(base, "latency")
    gaps: dict[str, list[float]] = {"no_plugin": [], "plugin_observe_daily": []}
    for _rep in range(reps):
        for name in gaps:
            script = [Step("tool", tool="shell", args={"command": f"echo {i}", "description": "e"}) for i in range(steps)] + [Step("text", "Done.")]
            with MockProvider(ScriptedResponder(script)) as mock:
                cfg = '[daily]\nprofile = "evoh-observe"\ncapture = true\n' if name != "no_plugin" else None
                ws = _workspace(root / f"{name}", config=cfg)
                svc = _service(root / f"{name}-{_rep}", ws, mock, plugin=name != "no_plugin", features={} if name != "no_plugin" else None)
                with svc as client:
                    _episode(svc, client, root / f"{name}-{_rep}" / "ep", "Run the commands.")
                times = [r["at"] for r in mock.agent_requests()]
                gaps[name].extend(b - a for a, b in zip(times, times[1:]))
    med = {k: round(statistics.median(v) * 1000, 1) for k, v in gaps.items() if v}
    added = round(med["plugin_observe_daily"] - med["no_plugin"], 1)
    return {"item": "latency (evoh-observe)", "pass": added < 50.0, "median_gap_ms": med, "added_ms_median": added,
            "samples": {k: len(v) for k, v in gaps.items()}}


def _captured_request_bodies(state_root: Path) -> list[str]:
    from .artifacts import iter_capture_files, read_artifact_text, capture_logical_path

    bodies: list[str] = []
    for f in iter_capture_files(state_root):
        for line in read_artifact_text(capture_logical_path(f)).splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            if c.get("kind") == "http.request" and c.get("requestKind") == "primary":
                body = str(c.get("bodyText") or "")
                if c.get("bodyFile"):
                    try:
                        body = read_artifact_text(state_root / "captures" / str(c["bodyFile"]))
                    except FileNotFoundError:
                        pass
                bodies.append(body)
    return bodies


def _configured_model(role: str, *, stream_variant: bool = False) -> str:
    """A role's model from the configuration (`config.load_config()`); with `stream_variant`, the executor variant
    streams use (`[stream].executor_variant`)."""
    from .config import load_config

    cfg = load_config()
    ref = cfg.role(role)
    v = str(cfg.section("stream").get("executor_variant") or "") if stream_variant else ""
    return ModelRef(ref.provider_id, ref.model_id, v).canonical if v else ref.canonical


def q_live_copilot(base: Path, *, executor: str | None = None) -> dict[str, Any]:
    """LIVE (small provider spend): the same mechanisms against the real GitHub Copilot provider.

    Checks what the mock cannot: the provider's request shape still carries the context-hook blocks
    and only the profile's tools, a real model uses the verbs, and rlm_query's role sessions
    (root + sub-model, through the plugin) work and are costed.
    """
    root = _fresh(base, "live")
    ws = _workspace(root)
    logs = ws / "logs"
    logs.mkdir()
    lines = [f"[INFO] step {i} ok" for i in range(3000)]
    lines.insert(2217, "[ERROR] java.lang.IllegalStateException: cache index 17 out of range in Indexer.rebuild(Indexer.java:88)")
    (logs / "build.log").write_text("\n".join(lines) + "\n")
    executor = executor or _configured_model("executor", stream_variant=True)
    model = ModelRef.parse(executor)
    out: dict[str, Any] = {"item": "live copilot", "executor": executor}

    svc = OpenCodeGatewayService(
        workspace_dir=ws, state_root=root / "state", model=model, plugin_path=DEFAULT_PLUGIN_DIR, plugin_mode="record",
        seed_copilot=True, plugin_options_extra={
            "features": True, "evohCommand": str(EVOH_CMD), "dataRoot": str(root / "data"), "secretPath": str(root / "secret"),
            "profile": "evoh-full", "arm": "hybrid", "capture": False, "rlm_cap_usd": 0.6,
        },
    )
    with svc as client:
        ep = run_episode(service=svc, client=client, run_id="live-verbs", output_dir=root / "verbs", model=model, timeout_s=300,
                         export_replay=False, message=(
                             "Use the evoh_track tool once, then create a subgoal with evoh_commit (subgoal 'look', "
                             "status 'active', any description). Then use evoh_rlm_query with question 'Which error appears "
                             "in the log and on which line?' and sources ['logs/build.log']. Report its answer and stop."))
        status = client.rpc("featureStatus", {"sessionID": ep.session_id})["result"]
    bodies = _captured_request_bodies(root / "state")
    tools_used = [e.payload.get("tool") for e in (ep.projection.events if ep.projection else []) if e.kind == "ACTION"]
    data = RepoData(ws, root / "data")
    rlm_spend = data.spend_for_session(ep.session_id)
    out.update({
        "episode": {"stop": ep.stop_reason, "cost_usd": ep.cost_usd, "requests": ep.requests, "tools_used": tools_used},
        "rlm_spend_usd": rlm_spend,
        "card": status.get("card"),
        "health": status.get("health"),
    })
    out["checks"] = {
        "hook_blocks_in_provider_request": any("Details: evoh_track" in b for b in bodies),
        "evoh_tools_in_provider_request": any("evoh_track" in b and "evoh_rlm_query" in b for b in bodies),
        "track_used": "evoh_track" in tools_used,
        "commit_used": "evoh_commit" in tools_used,
        "rlm_query_used": "evoh_rlm_query" in tools_used,
        "rlm_found_line": "2218" in json.dumps([e.payload for e in ep.projection.events]) if ep.projection else False,
        "rlm_costed": rlm_spend > 0,
    }
    out["pass"] = all(out["checks"].values())
    out["total_cost_usd"] = round(float(ep.cost_usd or 0.0) + rlm_spend, 4)
    return out


def q_codemode_sources(base: Path) -> dict[str, Any]:
    """RQ-A2 `codemode` arm: a Code Mode script loads a workspace log through `tools.evoh.sources` and
    passes a slice to `llm()`; the tool exists only in that arm, only inside `execute`."""
    from .p_studies import STUDIES

    root = _fresh(base, "codemode_sources")
    ws = _workspace(root)
    (ws / "logs").mkdir()
    (ws / "logs" / "app.log").write_text("".join(f"INFO step {i}\n" for i in range(500)) + "ERROR rare failure at step 377\n")
    arm = next(a for a in STUDIES["rqa2"] if a.name == "codemode")
    code = (f"const r = JSON.parse(await tools.evoh.sources({{ sources: ['logs/*.log'] }})); "
            f"const text = Object.values(r.files).join('\\n'); "
            f"const a = await llm('Find errors:\\n' + text.slice(-200), {{ model: '{PROVIDER_ID}/{MODEL_ID}#high' }}); "
            f"return {{ files: Object.keys(r.files), lines: text.split('\\n').length, a }};")
    steps = [Step("tool", tool="execute", args={"code": code}), Step("text", "Done.")]
    with MockProvider(ScriptedResponder(steps, aux_text="one ERROR at step 377")) as mock:
        svc = _service(root, ws, mock, features=dict(arm.plugin), config_extra=dict(arm.config_extra))
        with svc as client:
            ep = _episode(svc, client, root / "ep", "Analyze the log.")
        reqs = mock.agent_requests()
        aux = [r for r in mock.requests if not r["body"].get("tools")]
    final = json.dumps(reqs[-1]["body"].get("messages", [])) if reqs else ""
    first = reqs[0]["body"] if reqs else {}
    checks = {
        "episode_completed": ep.stop_reason == "completed",
        "guidance_in_system": "tools.evoh.sources" in system_text(first),
        "sources_only_in_code_mode": not any("sources" in n for n in tool_names(first)) and "evoh" in system_text(first),
        "file_loaded_into_script": "logs/app.log" in final and "502" in final,
        "llm_reached_provider": len(aux) >= 1 and "step 377" in json.dumps(aux[0]["body"]),
        "llm_result_returned": "one ERROR at step 377" in final,
    }
    return {"item": "codemode sources", "pass": all(checks.values()), "checks": checks}


def q_live_codemode(base: Path, *, executor: str | None = None, sub_model: str | None = None) -> dict[str, Any]:
    """LIVE (small spend): a real model runs a Code Mode script that calls `llm()` with an explicit variant
    (defaults: the configured executor at the streams' variant, and the `rlm_sub` role)."""
    executor = executor or _configured_model("executor", stream_variant=True)
    sub_model = sub_model or _configured_model("rlm_sub")
    root = _fresh(base, "live_codemode")
    ws = _workspace(root)
    model = ModelRef.parse(executor)
    svc = OpenCodeGatewayService(
        workspace_dir=ws, state_root=root / "state", model=model, plugin_path=DEFAULT_PLUGIN_DIR, plugin_mode="record",
        seed_copilot=True, config_extra={"experimental": {"codemode_agents": True}},
    )
    code = f"const r = await llm('Reply with the single word PONG.', {{ model: '{sub_model}' }}); return r;"
    with svc as client:
        ep = run_episode(service=svc, client=client, run_id="live-codemode", output_dir=root / "ep", model=model, timeout_s=300,
                         export_replay=False, message=f"Use the execute tool to run exactly this Code Mode script, then report its result:\n{code}")
    events = [e.payload for e in (ep.projection.events if ep.projection else [])]
    requests = [json.loads(b) for b in _captured_request_bodies(root / "state") if b.startswith("{")]
    text = json.dumps(events)
    checks = {
        "execute_used": any(p.get("tool") == "execute" for p in events),
        "llm_result_seen": "PONG" in text.upper(),
        "episode_completed": ep.stop_reason == "completed",
    }
    return {"item": "live codemode llm()", "pass": all(checks.values()), "checks": checks,
            "cost_usd": ep.cost_usd, "primary_requests": len(requests)}


SPIKES: dict[str, Callable[[Path], dict[str, Any]]] = {
    "tools_and_context": q_tools_and_context,
    "per_session_profiles": q_per_session_profiles,
    "compaction": q_compaction,
    "toggles_and_idle_capture": q_toggles_and_idle_capture,
    "codemode_llm": q_codemode_llm,
    "codemode_sources": q_codemode_sources,
    "p6_equality": q_p6_equality,
    "latency": q_latency,
}


def run_qualification(out_dir: Path, *, work_dir: Path, only: list[str] | None = None) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}
    for name, fn in SPIKES.items():
        if only and name not in only:
            continue
        t0 = time.monotonic()
        try:
            res = fn(work_dir)
        except Exception as exc:
            res = {"item": name, "pass": False, "error": f"{type(exc).__name__}: {str(exc)[:500]}"}
        res["wall_s"] = round(time.monotonic() - t0, 1)
        results[name] = res
        (out_dir / "qualification.json").write_text(json.dumps(results, indent=1, default=str) + "\n")
    return results


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m core.qualify_p", description="Phase 0 qualification spikes (zero spend)")
    ap.add_argument("--out", type=Path, required=True, help="results directory")
    ap.add_argument("--work", type=Path, required=True, help="scratch directory (outside the repository)")
    ap.add_argument("--only", action="append", default=None, choices=sorted(SPIKES))
    ap.add_argument("--live", choices=["copilot", "codemode"], default=None,
                    help="LIVE (provider spend, about $0.02): run one live check instead of the spikes")
    a = ap.parse_args(argv)
    a.work.mkdir(parents=True, exist_ok=True)
    if a.live:
        fn = q_live_copilot if a.live == "copilot" else q_live_codemode
        res = fn(a.work)
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / f"live_{a.live}.json").write_text(json.dumps(res, indent=1, default=str) + "\n")
        print(json.dumps({k: v for k, v in res.items() if k in ("item", "pass", "cost_usd", "total_cost_usd")}, default=str))
        return 0 if res.get("pass") else 1
    results = run_qualification(a.out, work_dir=a.work, only=a.only)
    print(json.dumps({k: v.get("pass") for k, v in results.items()}, indent=1))
    return 0 if all(v.get("pass") for v in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
