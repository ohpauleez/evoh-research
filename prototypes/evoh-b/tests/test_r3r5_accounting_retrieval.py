"""R3/R5: durable budget accounting, task attribution, enforced output limits, frozen read-only experience
retrieval, the C12 off switch, executor-to-improver promotion end to end, and crash windows (P20).

No provider spend: model calls are fakes or the local mock provider behind real OpenCode v2.4.4. Tests that
start OpenCode (and Bubblewrap) are slow; `EVOH_SKIP_SLOW=1` skips them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
from typing import Any

import pytest

from core.b2_library import LessonCandidate
from core.exec_admission import AdmissionPolicy
from core.experience_bank import ManagedExperienceBank, build_feature_retrieval_query
from core.gateway import exact_request_options
from core.ledger import BudgetExceededError, BudgetLedger, ObservableUnits, ReservationState, SpendCapReached
from core.memory_backend import ExplicitStoreBackend, ReadOnlyStoreError
from core.records import EvidenceClass, SourcePointer
from core.sidecar import SUBCALLS_FILE, SidecarApp, collect_subcall_costs, read_subcalls
from core.store import KnowledgeStore

PROTO = Path(__file__).resolve().parents[1]
SLOW = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode (EVOH_SKIP_SLOW=1)")
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed")
SCOPE = "evoh/exec/java"
CAP = ObservableUnits(requests=1_000, max_output_tokens=10_000_000, wall_seconds=1e6)


# --------------------------------------------------------------------------------------------------
# Ledger journal
# --------------------------------------------------------------------------------------------------


def _units(req: int = 1, tok: int = 100, wall: float = 10.0) -> ObservableUnits:
    return ObservableUnits(requests=req, max_output_tokens=tok, wall_seconds=wall)


def test_ledger_journal_round_trip(tmp_path: Path) -> None:
    j = tmp_path / "budget" / "ledger.jsonl"
    led = BudgetLedger(CAP, journal_path=j)
    env = led.reserve_task_path(task_id="t1", max_rollouts=1, max_stages=1)
    a = led.reserve(_units(), role="executor", purpose="run", task_id="t1", round_index=0, run_id="r1")
    led.dispatch(a.reservation_id, model="m", variant="high")
    led.finish(a.reservation_id, outcome=ReservationState.SETTLED, actual=_units(1, 40, 2.0), copilot_cost_usd=0.25,
               input_tokens=10, output_tokens=40)
    b = led.reserve(_units(), role="selector", purpose="sel", task_id="t2")
    led.release(b.reservation_id)
    c = led.reserve(_units(), role="reviewer", purpose="rev", task_id="t2")
    led.dispatch(c.reservation_id)
    led.finish(c.reservation_id, outcome=ReservationState.FAILED, actual=_units(1, 0, 1.0))
    led.shrink_reservation(env.reservation_id, _units(1, 10, 1.0))
    led.release(env.reservation_id)
    lines = [json.loads(x) for x in j.read_text().splitlines()]
    assert len(lines) == 11 and all(x["v"] == 1 and x["records"] for x in lines)
    assert [x["op"] for x in lines][:2] == ["reserve", "reserve"] and len(lines[1]["records"]) == 2  # draws from the envelope

    led.close()  # one writer per journal: release it before the next owner loads it
    again = BudgetLedger.load(j, CAP)
    assert again.load_report["recovered"] == [] and again.load_report["skipped_lines"] == 0
    assert again.records() == led.records()
    assert again.committed() == led.committed() and again.summary()["observed_copilot_cost_usd"] == 0.25
    nxt = again.reserve(_units(), role="x", purpose="p", task_id="t3")
    assert nxt.reservation_id == "res-000005"  # ids continue after the history
    # A fresh journal path gives an empty, journaled ledger.
    fresh = BudgetLedger.load(tmp_path / "none.jsonl", CAP)
    assert fresh.records() == [] and fresh.journal_path == tmp_path / "none.jsonl"


def test_ledger_resume_after_crash_marks_open_reservations_unknown(tmp_path: Path) -> None:
    j = tmp_path / "ledger.jsonl"
    cap = ObservableUnits(requests=10, max_output_tokens=1_000, wall_seconds=1_000.0)
    led = BudgetLedger(cap, journal_path=j)
    env = led.reserve(_units(4, 400, 100.0), role="task_envelope", purpose="task_max_path:t", task_id="t")
    done = led.reserve(_units(1, 100, 10.0), role="executor", purpose="done", task_id="u")
    led.dispatch(done.reservation_id)
    led.finish(done.reservation_id, outcome=ReservationState.SETTLED, actual=_units(1, 30, 1.0), copilot_cost_usd=0.1)
    inflight = led.reserve(_units(2, 200, 50.0), role="executor", purpose="inflight", task_id="u")
    led.dispatch(inflight.reservation_id)
    reserved_only = led.reserve(_units(1, 50, 5.0), role="selector", purpose="queued", task_id="u")
    # The process dies mid-write: a torn tail line.
    with j.open("ab") as fh:
        fh.write(b'{"v": 1, "op": "dispa')
    del led

    resumed = BudgetLedger.load(j, cap)
    assert resumed.load_report["skipped_lines"] == 1
    assert sorted(resumed.load_report["recovered"]) == sorted([env.reservation_id, inflight.reservation_id, reserved_only.reservation_id])
    recs = {r["reservation_id"]: r for r in resumed.records()}
    assert recs[inflight.reservation_id]["state"] == "unknown" and recs[inflight.reservation_id]["recovered_from"] == "dispatched"
    assert recs[reserved_only.reservation_id]["state"] == "unknown" and recs[reserved_only.reservation_id]["recovered_from"] == "reserved"
    assert recs[env.reservation_id]["state"] == "released"  # a held envelope did no work itself
    assert recs[inflight.reservation_id]["copilot_cost_usd"] is None and recs[inflight.reservation_id]["actual"] is None
    # Unknown work is charged at its reserved upper bound, never zero.
    assert resumed.committed() == ObservableUnits(requests=1 + 2 + 1, max_output_tokens=30 + 200 + 50, wall_seconds=1.0 + 50.0 + 5.0)
    s = resumed.summary()
    assert s["unknown_reservations"] == 2 and s["recovered_reservations"] == 3 and s["unknown_cost_reservations"] == 2
    # The recovery is journaled: loading again changes nothing; the torn line does not swallow later lines.
    resumed.close()
    twice = BudgetLedger.load(j, cap)
    assert twice.records() == resumed.records() and twice.load_report["recovered"] == []
    with pytest.raises(BudgetExceededError):  # P4 holds over the history
        twice.reserve(_units(7, 10, 1.0), role="x", purpose="too much", task_id="v")
    ok = twice.reserve(_units(6, 10, 1.0), role="x", purpose="fits", task_id="v")
    twice.close()
    assert BudgetLedger.load(j, cap).records()[-1]["reservation_id"] == ok.reservation_id


def test_ledger_journal_failure_rolls_back(tmp_path: Path) -> None:
    j = tmp_path / "ro" / "ledger.jsonl"
    led = BudgetLedger(CAP, journal_path=j)
    a = led.reserve(_units(), role="x", purpose="p", task_id="t")
    os.chmod(j, 0o400)
    try:
        if os.access(j, os.W_OK):
            pytest.skip("running with privileges that ignore file modes")
        with pytest.raises(OSError):
            led.dispatch(a.reservation_id)
        assert led.records()[0]["state"] == "reserved"  # rolled back: memory never runs ahead of the journal
        with pytest.raises(OSError):
            led.reserve(_units(), role="x", purpose="q", task_id="t")
        assert len(led.records()) == 1
    finally:
        os.chmod(j, 0o600)


def test_spend_guard_sees_history_after_resume(tmp_path: Path) -> None:
    from core.pilot import SpendGuard

    j = tmp_path / "ledger.jsonl"
    led = BudgetLedger(CAP, journal_path=j)
    for i, cost in enumerate((1.5, 2.0, None)):
        r = led.reserve(_units(), role="executor", purpose=f"r{i}", task_id="t")
        led.dispatch(r.reservation_id)
        led.finish(r.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=cost)
    replay = led.reserve(_units(), role="executor", purpose="replay", task_id="t", replayed=True)
    led.dispatch(replay.reservation_id)
    led.finish(replay.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=9.0, verified_replayed=True)
    led.close()
    resumed = BudgetLedger.load(j, CAP)
    guard = SpendGuard(resumed, cap_usd=5.0, margin_usd=1.0)
    # The earlier process's spend is not forgotten (the call with no reported cost is charged the 0.25
    # unknown-cost allowance); replays never count.
    assert guard.spent() == 3.75
    guard("rollout", "ok")
    with pytest.raises(SpendCapReached):
        SpendGuard(resumed, cap_usd=4.0, margin_usd=1.0)("rollout", "over")
    assert resumed.summary()["unknown_cost_reservations"] == 1  # the call with no reported cost stays unknown


# --------------------------------------------------------------------------------------------------
# Output limits and attribution
# --------------------------------------------------------------------------------------------------


def test_exact_request_options_enforce_the_reserved_output_limit() -> None:
    assert exact_request_options(None, max_output_tokens=4096) == {"evohNoTools": True, "maxOutputTokens": 4096}
    assert exact_request_options({"maxOutputTokens": 50}, max_output_tokens=4096)["maxOutputTokens"] == 50
    assert exact_request_options({"maxOutputTokens": 50_000}, max_output_tokens=4096)["maxOutputTokens"] == 4096
    assert exact_request_options({"evohNoTools": False, "temperature": 0}, max_output_tokens=10) == {
        "evohNoTools": False, "temperature": 0, "maxOutputTokens": 10}


class _FakeGatewayClient:
    """Plays `GatewayClient.generate_exact` (ledger reserve/dispatch/finish) without a server."""

    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.calls = calls
        self.ledger: BudgetLedger | None = None

    def generate_exact(self, **kw: Any) -> Any:
        self.calls.append(kw)
        assert self.ledger is not None
        r = self.ledger.reserve(ObservableUnits(requests=1, max_output_tokens=kw["max_output_tokens"], wall_seconds=kw["timeout_s"]),
                                role=kw["role"], purpose=kw["purpose"], task_id=kw["task_id"], round_index=kw["round_index"])
        self.ledger.dispatch(r.reservation_id)
        self.ledger.finish(r.reservation_id, outcome=ReservationState.SETTLED, actual=ObservableUnits(1, 5, 0.1), copilot_cost_usd=0.01)
        return type("R", (), {"text": "ok", "cost": 0.01})()


def test_role_model_fn_attributes_calls_to_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.gateway as gw
    from core.config import ModelRef
    from core.role_model import role_model_fn

    calls: list[dict[str, Any]] = []

    class _Svc:
        def __init__(self, **kw: Any) -> None:
            pass

        def __enter__(self) -> _FakeGatewayClient:
            return _FakeGatewayClient(calls)

        def __exit__(self, *exc: Any) -> None:
            return None

    monkeypatch.setattr(gw, "OpenCodeGatewayService", _Svc)
    ledger = BudgetLedger(CAP)
    fn = role_model_fn(ModelRef.parse("github-copilot/gpt-6-luna#medium"), "test_writer", ledger=ledger,
                       task_id="task-7", round_index=2, max_output_tokens=321)
    assert fn("sys", "user") == ("ok", 0.01)
    fn("sys", "user", task_id="task-8", round_index=3)
    recs = ledger.records()
    assert [(r["task_id"], r["round_index"], r["reserved"]["max_output_tokens"]) for r in recs] == [("task-7", 2, 321), ("task-8", 3, 321)]
    assert all(c["max_output_tokens"] == 321 and c["options"] == {"evohNoTools": True} for c in calls)
    # The default keeps the old behaviour (ad hoc work), still a costed, attributed record.
    role_model_fn(ModelRef.parse("github-copilot/gpt-6-luna#medium"), "r", ledger=ledger)("s", "u")
    assert ledger.records()[-1]["task_id"] == "adhoc"


def _mock_service(root: Path, mock: Any, **kw: Any) -> Any:
    from core import qualify_p as Q

    ws = Q._workspace(root)
    return Q._service(root, ws, mock, **kw), ws


@SLOW
def test_generate_exact_and_role_model_fn_carry_the_output_limit_to_the_provider(tmp_path: Path) -> None:
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.mock_provider import MockProvider, ScriptedResponder
    from core.role_model import role_model_fn

    if not DEFAULT_OPENCODE_BIN.is_file():
        pytest.skip("opencode v2.4.4 missing")
    ledger = BudgetLedger(CAP, journal_path=tmp_path / "ledger.jsonl")
    with MockProvider(ScriptedResponder([], aux_text="ANSWER")) as mock:
        svc, _ws = _mock_service(tmp_path / "oc", mock)
        with svc as client:
            client.ledger = ledger
            res = client.generate_exact(role="probe", model=Q.MODEL, system=["s"], messages=[{"role": "user", "text": "q"}],
                                        task_id="task-1", round_index=0, max_output_tokens=123)
            client.generate_exact(role="probe", model=Q.MODEL, system=["s"], messages=[{"role": "user", "text": "q2"}],
                                  options={"maxOutputTokens": 50}, task_id="task-1", max_output_tokens=123)
        assert res.text == "ANSWER"
        bodies = [r["body"] for r in mock.requests]
        assert [b.get("max_completion_tokens") for b in bodies] == [123, 50]
        assert not any("maxOutputTokens" in json.dumps(b) or "evohNoTools" in json.dumps(b) for b in bodies)
        n = len(mock.requests)
        fn = role_model_fn(Q.MODEL, "test_writer", seed_copilot=False, custom_providers=mock.provider_config(), ledger=ledger,
                           task_id="task-2", round_index=1, max_output_tokens=321, timeout_s=120.0)
        assert fn("system", "user")[0] == "ANSWER"
        assert [r["body"].get("max_completion_tokens") for r in mock.requests[n:]] == [321]
    ledger.close()
    recs = BudgetLedger.load(tmp_path / "ledger.jsonl", CAP).records()
    assert [(r["task_id"], r["reserved"]["max_output_tokens"], r["state"]) for r in recs] == [
        ("task-1", 123, "settled"), ("task-1", 123, "settled"), ("task-2", 321, "settled")]
    assert recs[-1]["round_index"] == 1


def _deliver_program(ws: Path, *, c12: dict | None = None) -> None:
    from core.programs import SEED_PROGRAMS_DIR

    (ws / "src" / "main" / "java" / "demo").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "main" / "java" / "demo" / "JsonWriter.java").write_text(
        "package demo;\npublic class JsonWriter {\n  public JsonWriter value(String v) { return this; }\n"
        "  public JsonWriter value(Number v) { return this; }\n  public JsonWriter writeValue(Number v) { return value(v); }\n}\n")
    shutil.copytree(SEED_PROGRAMS_DIR / "locate_entry_points", ws / ".evoh" / "programs" / "locate_entry_points", dirs_exist_ok=True)
    if c12 is not None:
        (ws / ".evoh" / "policies").mkdir(parents=True, exist_ok=True)
        (ws / ".evoh" / "policies" / "c12_budget.json").write_text(json.dumps(c12))


class _DualMock:
    """The mock provider, also answering the OpenAI Responses route (`/responses`), which OpenCode uses for a
    `github-copilot` GPT model; that provider id is pointed at this server, so no request leaves the host."""

    def __init__(self, steps: list[Any], aux_text: str) -> None:
        from core.mock_provider import MockProvider, ScriptedResponder

        self.inner = MockProvider(ScriptedResponder(steps, aux_text=aux_text))

    def __enter__(self) -> "_DualMock":
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        import time as _t

        from core.gateway import make_openai_responses_sse_replay_body, make_openai_sse_replay_body, make_openai_sse_tool_call_body

        inner = self.inner

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                step = inner.responder(body)
                with inner._lock:
                    inner._calls += 1
                    call_id = f"call_{inner._calls:06d}"
                    inner.requests.append({"at": _t.time(), "path": self.path, "body": body, "step": step.kind,
                                           "session": self.headers.get("x-opencode-session-id") or ""})
                if self.path.endswith("/responses"):
                    payload = make_openai_responses_sse_replay_body(step.text or "OK", model=str(body.get("model")))
                elif step.kind == "tool":
                    payload = make_openai_sse_tool_call_body(step.tool, step.args, call_id=call_id)
                else:
                    payload = make_openai_sse_replay_body(step.text)
                data = payload.encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        inner._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        inner._thread = threading.Thread(target=inner._server.serve_forever, daemon=True)
        inner._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.inner.stop()

    def provider_config(self) -> dict[str, Any]:
        prov = self.inner.provider_config()
        prov["github-copilot"] = {
            "name": "Mock Copilot", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": self.inner.base_url, "apiKey": "evoh-mock-key"},
            "models": {"gpt-6-luna": {"modelID": "gpt-6-luna", "name": "Mock Luna", "limit": {"context": 200_000, "output": 8_192},
                                      "variants": [{"id": "medium", "body": {}}]}},
        }
        return prov


@SLOW
@needs_bwrap
def test_reverse_generate_carries_the_program_output_limit_and_journals_sub_call_costs(tmp_path: Path) -> None:
    """`evoh_program` sub-calls go sidecar -> plugin reverse `generate` -> role session -> provider."""
    from core import qualify_p as Q
    from core.config import resolve_config
    from core.gateway import DEFAULT_OPENCODE_BIN, DEFAULT_PLUGIN_DIR, OpenCodeGatewayService
    from core.mock_provider import Step
    from core.programs import load_program_from_dir, SEED_PROGRAMS_DIR

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("opencode v2.4.4 or the evoh venv is missing")
    if resolve_config().role("program_sub").canonical != "github-copilot/gpt-6-luna#medium":
        pytest.skip("the program_sub role is not the default Luna model this test points at the mock")
    from core.sidecar import PROGRAM_SUB_MIN_OUTPUT_TOKENS

    # The provider limit is the program's answer budget, floored for reasoning tokens.
    limit = max(load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points").limits.max_tokens_per_call,
                PROGRAM_SUB_MIN_OUTPUT_TOKENS)
    root = tmp_path / "oc"
    ws = Q._workspace(root)
    _deliver_program(ws)
    steps = [Step("tool", tool="evoh_program", args={"name": "locate_entry_points",
                                                    "args": {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}}),
             Step("text", "Done.")]
    with _DualMock(steps, aux_text="OVERLOAD") as mock:
        svc = OpenCodeGatewayService(
            workspace_dir=ws, state_root=root / "state", model=Q.MODEL, plugin_path=DEFAULT_PLUGIN_DIR, plugin_mode="observe",
            custom_providers=mock.provider_config(),
            plugin_options_extra={"features": True, "evohCommand": str(Q.EVOH_CMD), "dataRoot": str(root / "data"),
                                  "secretPath": str(root / "secret"), "profile": "evoh-views+programs", "arm": "hybrid",
                                  "capture": False, "persist": True},
        )
        with svc as client:
            ep = Q._episode(svc, client, root / "ep", "Find the value() entry points.")
        subs = [r for r in mock.inner.requests if r["path"].endswith("/responses")]
    assert ep.stop_reason == "completed"
    # The real Copilot wire shape: Responses API, `max_output_tokens` = the floored program limit.
    assert subs and all(r["body"].get("max_output_tokens") == limit and not r["body"].get("tools") for r in subs)
    rows = [r for p in (root / "data").glob(f"repos/*/{SUBCALLS_FILE}") for r in read_subcalls(p)]
    assert rows and len(subs) >= len(rows) and {r["kind"] for r in rows} == {"program"} and {r["max_output_tokens"] for r in rows} == {limit}
    assert all(r["ok"] and r["cost_known"] for r in rows)  # the mock's $0 is a reported cost
    totals = collect_subcall_costs(root / "data")
    assert totals["calls"] == len(rows) and totals["unknown_cost_calls"] == 0
    rec = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())
    assert rec["subcall_costs"]["calls"] == len(rows) and rec["program_calls"][0]["cost_unknown_calls"] == 0


def test_sub_call_journal_keeps_unknown_cost_unknown(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    replies = iter([{"text": "a", "cost": 0.003, "tokens": {"output": 2}}, {"text": "b"}, TimeoutError("late")])

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return r

    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     forced={"profile": "stock", "persist": True}, plugin_call=plugin_call)
    assert app.plugin_call is not None
    base = {"model": "github-copilot/gpt-6-luna#medium", "system": ["s"], "messages": [{"role": "user", "text": "q"}], "sessionID": "s1"}
    app.plugin_call("generate", {**base, "role": "program_sub", "maxOutputTokens": 64}, 5.0)
    app.plugin_call("generate", {**base, "role": "rlm_sub"}, 5.0)
    with pytest.raises(TimeoutError):
        app.plugin_call("generate", {**base, "role": "rlm_root"}, 5.0)
    rows = [r for p in (tmp_path / "d").glob(f"repos/*/{SUBCALLS_FILE}") for r in read_subcalls(p)]
    assert [(r["kind"], r["cost_usd"], r["cost_known"], r["ok"]) for r in rows] == [
        ("program", 0.003, True, True), ("rlm", None, False, True), ("rlm", None, False, False)]
    assert rows[0]["max_output_tokens"] == 64 and rows[1]["max_output_tokens"] is None and "TimeoutError" in rows[2]["error"]
    totals = collect_subcall_costs(tmp_path / "d", session_id="s1")
    assert totals["known_usd"] == 0.003 and totals["unknown_cost_calls"] == 2 and totals["by_kind"]["rlm"]["calls"] == 2
    assert collect_subcall_costs(tmp_path / "d", session_id="other")["calls"] == 0
    assert app.subcall_tally("s1")["unknown_cost_calls"] == 2


# --------------------------------------------------------------------------------------------------
# Experience bank helpers
# --------------------------------------------------------------------------------------------------


def _cand(cid: str, task: str, cue: str, proc: str, ptr: str) -> LessonCandidate:
    return LessonCandidate(
        candidate_id=cid, task_id=task, group_id=f"g-{task}", scope=SCOPE, cue=cue, procedure=proc,
        domain="java", task_type="bugfix", sources=(SourcePointer(ptr, "event", EvidenceClass.T0),),
        executor_epoch="e1", valid_from_commit=None,
    )


LESSONS = [
    ("c1", "json writer escaping rules", "escape html characters in json writer output before finishing"),
    ("c2", "json writer null handling", "check serializeNulls before writing a null value"),
    ("c3", "writer flush ordering", "flush the json writer after close in streaming tests"),
]


def _bank(root: Path, lessons=LESSONS) -> tuple[ManagedExperienceBank, dict[str, str]]:
    bank = ManagedExperienceBank(root, scope=SCOPE)
    for i in range(1, 10):
        bank.backend.store.register_pointer(f"ev:run{i}:1:x", kind="event", evidence_class=EvidenceClass.T0)
    res = bank.consolidate_block([_cand(cid, f"t{i}", cue, proc, f"ev:run{i + 1}:1:x") for i, (cid, cue, proc) in enumerate(lessons)],
                                 record_time=10.0, policy=AdmissionPolicy(max_per_block=10), block_id="b0", prune=False)
    revs = {cid: res["decisions"][cid]["revision"] for cid, _, _ in lessons}
    assert all(revs.values()), res["decisions"]
    return bank, revs


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _chmod_tree(root: Path, writable: bool) -> None:
    for p in [root, *root.rglob("*")]:
        mode = p.stat().st_mode
        if writable:
            p.chmod(mode | stat.S_IWUSR)
        else:
            p.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _ids(text: str) -> list[str]:
    return [line.split("]", 1)[0].split("[", 1)[1] for line in text.splitlines() if line.startswith("- [")]


# --------------------------------------------------------------------------------------------------
# Sidecar: read-only exec store, managed retrieval, C12 off switch
# --------------------------------------------------------------------------------------------------


def test_sidecar_read_only_mode_never_writes_the_exec_store(tmp_path: Path) -> None:
    from core.visibility_control import arm_to_executor_settings

    bank_root = tmp_path / "bank"
    bank, revs = _bank(bank_root)
    bank.record_outcome_association(revs["c2"], task_id="d1", run_id="r1", applied=True, outcome_passed=True, record_time=20.0)
    snap_id = bank.backend.snapshot(as_of_time=500.0)
    before = _tree_bytes(bank_root)
    ws = tmp_path / "ws"
    ws.mkdir()
    _chmod_tree(bank_root, writable=False)  # any write attempt fails (and would show up as a missing block)
    try:
        for action in ("lessons", "view+lessons"):
            forced = {**arm_to_executor_settings(action)["forced"], "persist": True, "exec_readonly": True}
            app = SidecarApp(directory=ws, data_root=tmp_path / f"d-{action}", secret_path=tmp_path / "s", forced=forced,
                             exec_store=bank_root, exec_scope=SCOPE, exec_snapshot=snap_id, clock=lambda: 1_000.0)
            assert app.hello({})["exec"] == {"store": True, "readonly": True, "retrieval": "managed_two_phase", "values": 1, "error": None}
            r = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": "json writer escaping null flush"})
            key = "evoh.memory" if action == "lessons" else "evoh.experience"
            block = next(b for b in r["blocks"] if b["key"] == key)
            out = app.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": "json writer null", "top_k": 2}})
            assert out["output"].startswith("- [")
            rec = json.loads(next((tmp_path / f"d-{action}").glob("repos/*/sessions/s.json")).read_text())
            assert rec["injected_ids"] == _ids(block["text"]) and rec["injected_ids"]
            assert rec["exposures"][-1]["via"] == "recall" and rec["exposures"][-1]["ids"] == _ids(out["output"])
            assert rec["exec_readonly"] is True
    finally:
        _chmod_tree(bank_root, writable=True)
    assert _tree_bytes(bank_root) == before  # not one byte (and no new file) in the shared bank
    # Legacy mode still logs exposure events into the store; the read-only view refuses writes.
    with pytest.raises(ReadOnlyStoreError):
        ExplicitStoreBackend(bank_root, readonly=True).record_event("x", "exposure", pointer="p", record_time=1.0)
    with pytest.raises(ReadOnlyStoreError):
        ManagedExperienceBank.open_readonly(bank_root, scope=SCOPE).record_outcome_association(revs["c1"], task_id="t", applied=True)
    with pytest.raises(FileNotFoundError):
        ManagedExperienceBank.open_readonly(tmp_path / "missing", scope=SCOPE)
    assert not (tmp_path / "missing").exists()


def test_sidecar_retrieval_order_equals_retrieve_two_phase(tmp_path: Path) -> None:
    bank_root = tmp_path / "bank"
    bank, revs = _bank(bank_root)
    # Distinct heuristic values: c1 (best lexical match) failed three times, c3 passed five times.
    for i in range(3):
        bank.record_outcome_association(revs["c1"], task_id=f"n{i}", run_id=f"rn{i}", applied=True, outcome_passed=False, record_time=20.0)
    for i in range(5):
        bank.record_outcome_association(revs["c3"], task_id=f"p{i}", run_id=f"rp{i}", applied=True, outcome_passed=True, record_time=20.0)
    bank.record_outcome_association(revs["c2"], task_id="q", run_id="rq", applied=True, outcome_passed=True, record_time=20.0)
    query = "json writer escaping rules null flush"
    expected = [i.item_id for i in bank.retrieve_two_phase(query, as_of_time=1_000.0, top_k=5)]
    bm25 = [i.item_id for i in bank.backend.retrieve_as_of(query, scopes=[SCOPE], as_of_time=1_000.0, top_k=5)]
    assert sorted(expected) == sorted(bm25) and expected != bm25  # values rerank the lexical order
    ws = tmp_path / "ws"
    ws.mkdir()
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     forced={"profile": "evoh-memory", "persist": True, "exec_readonly": True},
                     exec_store=bank_root, exec_scope=SCOPE, clock=lambda: 1_000.0)
    r = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": query})
    assert _ids(next(b for b in r["blocks"] if b["key"] == "evoh.memory")["text"]) == expected
    out = app.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": query, "top_k": 5}})
    assert _ids(out["output"]) == expected
    views = SidecarApp(directory=ws, data_root=tmp_path / "d2", secret_path=tmp_path / "s",
                       forced={"profile": "evoh-views", "arm": "hybrid", "persist": True, "exec_readonly": True},
                       exec_store=bank_root, exec_scope=SCOPE, clock=lambda: 1_000.0)
    r2 = views.handle("session.render", {"sessionID": "v", "turn": 1, "firstUserText": query})
    assert _ids(next(b for b in r2["blocks"] if b["key"] == "evoh.experience")["text"]) == expected[:3]


def test_c12_off_switch_applies_no_caps_and_says_so(tmp_path: Path) -> None:
    from core.memory_backend import ExplicitStoreBackend as _B

    ws = tmp_path / "ws"
    (ws / ".evoh" / "policies").mkdir(parents=True)
    (ws / ".evoh" / "policies" / "c12_budget.json").write_text(json.dumps({"max_lessons_chars": 250, "max_state_chars": 200}))
    store = tmp_path / "store"
    long_proc = "Run the module tests for the maven module after every edit and read the failing report; " * 4
    b = _B(store)
    for i, (cue, proc) in enumerate([("json writer escaping rules", long_proc), ("maven module tests", "Run mvn -o -q -pl gson test.")]):
        b.write_candidate(_cand(f"k{i}", f"t{i}", cue, proc, f"ev:seed:{i}"), pointers=[(f"ev:seed:{i}", "event", EvidenceClass.T0)])
    assert b.consolidate(record_time=10.0).admitted == 2

    def render(c12: bool | None, tag: str) -> tuple[dict, list[dict], dict]:
        forced: dict[str, Any] = {"profile": "evoh-memory", "persist": True, "exec_readonly": True}
        if c12 is not None:
            forced["c12"] = c12
        app = SidecarApp(directory=ws, data_root=tmp_path / tag, secret_path=tmp_path / "s", forced=forced,
                         exec_store=store, exec_scope=SCOPE, clock=lambda: 1_000.0)
        out = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": "json writer escaping maven module tests",
                                            "composition": {"userChars": 30}})
        tele = [json.loads(x) for p in (tmp_path / tag).glob("repos/*/telemetry/*.jsonl") for x in p.read_text().splitlines()]
        rec = json.loads(next((tmp_path / tag).glob("repos/*/sessions/s.json")).read_text())
        return out, tele, rec

    on, tele_on, rec_on = render(None, "on")
    mem_on = next(b for b in on["blocks"] if b["key"] == "evoh.memory")
    assert len(mem_on["text"]) <= 250 and on["c12"]["omissions"] and on["c12"]["enabled"] is True
    off, tele_off, rec_off = render(False, "off")
    mem_off = next(b for b in off["blocks"] if b["key"] == "evoh.memory")
    assert long_proc.strip()[:60] in mem_off["text"] and len(mem_off["text"]) > 250 and len(rec_off["injected_ids"]) == 2
    assert off["c12"]["omissions"] == [] and off["c12"]["enabled"] is False and off["c12"]["note"] == "c12 disabled"
    assert off["c12"]["composition"]["lessons_chars"] == len(mem_off["text"]) and off["c12"]["composition"]["caps"] is None
    assert tele_off[-1]["c12_enabled"] is False and tele_off[-1]["c12"] == "c12 disabled" and tele_on[-1]["c12_enabled"] is True
    assert any("c12 disabled" in o for o in rec_off["omissions"]) and rec_off["c12_enabled"] is False
    assert not any("c12 disabled" in o for o in rec_on["omissions"])
    with pytest.raises(ValueError, match="c12"):
        SidecarApp(directory=ws, data_root=tmp_path / "bad", secret_path=tmp_path / "s", forced={"profile": "stock", "c12": "no"})
    with pytest.raises(ValueError, match="exec_readonly"):
        SidecarApp(directory=ws, data_root=tmp_path / "bad", secret_path=tmp_path / "s", forced={"profile": "stock", "exec_readonly": 1})


@SLOW
def test_c12_off_switch_is_observable_in_provider_requests(tmp_path: Path) -> None:
    """The forced `c12` setting crosses the plugin whitelist: the capped state marker appears only with C12 on."""
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.mock_provider import MockProvider, ScriptedResponder, Step

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("opencode v2.4.4 or the evoh venv is missing")
    seen: dict[bool, str] = {}
    for c12 in (True, False):
        root = tmp_path / f"oc-{c12}"
        ws = Q._workspace(root)
        (ws / ".evoh" / "policies").mkdir(parents=True)
        (ws / ".evoh" / "policies" / "c12_budget.json").write_text(json.dumps({"max_state_chars": 200}))
        steps = [Step("tool", tool="evoh_commit", args={"subgoal": f"goal-{i}", "description": "a long subgoal description " * 3,
                                                        "status": "open"}) for i in range(5)] + [Step("text", "Done.")]
        with MockProvider(ScriptedResponder(steps)) as mock:
            svc = Q._service(root, ws, mock, features={"profile": "evoh-views", "arm": "always_on", "capture": False,
                                                       "persist": True, "c12": c12})
            with svc as client:
                ep = Q._episode(svc, client, root / "ep", "Plan the work.")
            last = mock.agent_requests()[-1]["body"]
        assert ep.stop_reason == "completed"
        seen[c12] = json.dumps(last)
    assert "C12 omitted" in seen[True] and "C12 omitted" not in seen[False]
    assert "goal-4" in seen[False]


# --------------------------------------------------------------------------------------------------
# D-5 promotion end to end
# --------------------------------------------------------------------------------------------------


def test_promotion_end_to_end_into_the_per_repository_improver_scope(tmp_path: Path) -> None:
    lessons = [("g", "gson bugfix serializer overload audit", "diff JsonTreeWriter against JsonWriter for every overload the fix touches"),
               ("s", "keep equals change narrow", "condition the change on the input representation only")]
    bank, revs = _bank(tmp_path / "bank", lessons)
    for i, task in enumerate(("dev-1", "dev-2"), start=1):
        # Grounded positive applications: the runner's `run:<run_id>` pointer, registered in the bank (class D).
        bank.record_outcome_association(revs["g"], task_id=task, run_id=f"{task}-r", applied=True, outcome_passed=True,
                                        evidence_pointer=f"run:{task}-r", evidence_registration=("run", EvidenceClass.D), record_time=20.0 + i)
        # Same outcomes, but the run pointers were never registered: nothing independent to cite.
        bank.record_outcome_association(revs["s"], task_id=task, run_id=f"{task}-s", applied=True, outcome_passed=True,
                                        evidence_pointer=f"run:{task}-s", record_time=20.0 + i)
    bank.prune_block(record_time=40.0, block_id="b1")
    promos = bank.find_promotion_candidates(min_positive_tasks=2)
    assert {p.lineage_id for p in promos} == {bank.lineage_id(revs["g"]), bank.lineage_id(revs["s"])}
    improver = KnowledgeStore(tmp_path / "improver")
    scope = "evoh/improve/java/gson"
    out = bank.promote_to_improver_library(promos, improver_store=improver, improver_scope=scope, record_time=50.0, block_id="b1")
    assert [r["lineage_id"] for r in out["promoted"]] == [bank.lineage_id(revs["g"])]
    assert sorted(out["promoted"][0]["registered_pointers"]) == sorted([f"exec_lesson:{bank.lineage_id(revs['g'])}", "run:dev-1-r", "run:dev-2-r"])
    assert out["promoted"][0]["consolidation"]["applied"] is True
    assert [r["lineage_id"] for r in out["refused"]] == [bank.lineage_id(revs["s"])] and "loop_guard" in out["refused"][0]["reason"]
    assert improver.get_pointer("run:dev-1-r")["evidence_class"] == "D"
    # A later task's improver retrieval (exact repository scope, feature query) finds it.
    query = build_feature_retrieval_query(repository="gson", task_type="bugfix", extra_tags=("serializer", "overload"))
    res = improver.retrieve(query, scope=scope, as_of_time=100.0)
    assert len(res.selected_ids) == 1
    lesson = improver.get_lesson(res.selected_ids[0])
    assert lesson is not None and lesson.cue == lessons[0][1]
    assert {s.kind for s in lesson.envelope.sources} == {"exec_experience", "run"}
    assert lesson.applicability_dict().get("evidence_label") == "association"
    assert improver.retrieve(query, scope="evoh/improve/java", as_of_time=100.0).selected_ids == ()
    again = bank.promote_to_improver_library(promos, improver_store=improver, improver_scope=scope, record_time=60.0, block_id="b1")
    assert again["consolidation"]["noop_replayed"] == 1 and len(improver.list_lessons(scope=scope)) == 1
    # Another repository's scope gets its own promotion (ids are per scope).
    other = bank.promote_to_improver_library(promos, improver_store=improver, improver_scope="evoh/improve/java/jsoup", record_time=70.0)
    assert other["consolidation"]["applied"] == 1


# --------------------------------------------------------------------------------------------------
# Crash windows (P20)
# --------------------------------------------------------------------------------------------------


class _Crash(RuntimeError):
    pass


def _store_channels(bank: ManagedExperienceBank) -> dict[str, tuple[int, int, int, int]]:
    return {lid: (row["store_exposure"], row["store_application"], row["store_positive"], row["store_negative"])
            for lid, row in bank.channel_value_agreement().items()}


def test_fold_events_is_idempotent_under_a_crash_at_any_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import core.memory_backend as mb

    def setup(root: Path) -> tuple[ManagedExperienceBank, dict[str, str]]:
        bank, revs = _bank(root)
        for cid in ("c1", "c2", "c3"):
            bank.record_outcome_association(revs[cid], task_id="d1", run_id=f"r-{cid}", applied=True, outcome_passed=True, record_time=20.0)
        return bank, revs

    clean, _ = setup(tmp_path / "clean")
    clean.fold_channels(record_time=30.0)
    expected = _store_channels(clean)
    assert set(expected.values()) == {(1, 1, 1, 0)}

    # Window 1: after the first item's channel revision, before the others (and before the count is saved).
    bank, _ = setup(tmp_path / "w1")
    real = KnowledgeStore.record_channel_event
    calls = {"n": 0}

    def crash_second(self: KnowledgeStore, *a: Any, **kw: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise _Crash("power cut")
        return real(self, *a, **kw)

    monkeypatch.setattr(KnowledgeStore, "record_channel_event", crash_second)
    with pytest.raises(_Crash):
        bank.fold_channels(record_time=30.0)
    monkeypatch.setattr(KnowledgeStore, "record_channel_event", real)
    resumed = ManagedExperienceBank(tmp_path / "w1", scope=SCOPE)
    assert resumed.fold_channels(record_time=30.0)["resumed"] == 1
    assert _store_channels(resumed) == expected
    assert all(r["agree"] for r in resumed.channel_value_agreement().values())
    resumed.fold_channels(record_time=31.0)  # nothing new
    assert _store_channels(resumed) == expected

    # Window 2: every channel revision written, the final count not.
    bank2, _ = setup(tmp_path / "w2")
    real_write = mb.atomic_write_json
    writes = {"n": 0}

    def crash_final(path: Path, data: Any) -> None:
        if Path(path).name == mb.FOLD_STATE_FILE:
            writes["n"] += 1
            if writes["n"] == 2:  # 1 = intent, 2 = completion
                raise _Crash("power cut")
        real_write(path, data)

    monkeypatch.setattr(mb, "atomic_write_json", crash_final)
    with pytest.raises(_Crash):
        bank2.fold_channels(record_time=30.0)
    monkeypatch.setattr(mb, "atomic_write_json", real_write)
    resumed2 = ManagedExperienceBank(tmp_path / "w2", scope=SCOPE)
    resumed2.fold_channels(record_time=30.0)
    assert _store_channels(resumed2) == expected

    # Duplicate event rows (same event id) are counted once.
    bank3, revs3 = setup(tmp_path / "w3")
    row = next(r for r in bank3.backend.events() if r.get("event_id"))
    bank3.backend.record_event(row["item_id"], row["kind"], pointer=row["pointer"], record_time=row["at"], event_id=row["event_id"])
    bank3.fold_channels(record_time=30.0)
    assert _store_channels(bank3) == expected


def test_record_outcome_association_is_crash_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bank, revs = _bank(tmp_path / "bank")
    real = ExplicitStoreBackend.record_event
    n = {"calls": 0}

    def crash_after(k: int):
        def fn(self: ExplicitStoreBackend, *a: Any, **kw: Any) -> Any:
            n["calls"] += 1
            if n["calls"] > k:
                raise _Crash("power cut")
            return real(self, *a, **kw)
        return fn

    args = dict(task_id="d1", run_id="r1", applied=True, outcome_passed=True, evidence_pointer="run:r1", record_time=20.0)
    # Crash after the values write, before any event append; then after one of the three events.
    for lesson, k in (("c1", 0), ("c2", 1)):
        n["calls"] = 0
        monkeypatch.setattr(ExplicitStoreBackend, "record_event", crash_after(k))
        with pytest.raises(_Crash):
            bank.record_outcome_association(revs[lesson], **args)
        monkeypatch.setattr(ExplicitStoreBackend, "record_event", real)
        fresh = ManagedExperienceBank(tmp_path / "bank", scope=SCOPE)  # a new process
        assert fresh.pending_events  # the interrupted association is known
        vs = fresh.record_outcome_association(revs[lesson], **args)  # the runner's retry
        assert (vs.exposures, vs.applications, vs.n_positive) == (1, 1, 1) and not fresh.pending_events
        evs = [e for e in fresh.backend.events() if e["item_id"] == revs[lesson]]
        assert sorted(e["kind"] for e in evs) == ["application", "exposure", "outcome"]  # each once
        assert fresh.record_outcome_association(revs[lesson], **args).applications == 1  # replay: no-op
        bank = fresh
    bank.fold_channels(record_time=30.0)
    rows = bank.channel_value_agreement()
    for lesson in ("c1", "c2"):
        row = rows[bank.lineage_id(revs[lesson])]
        assert row["agree"] and (row["store_exposure"], row["store_application"], row["store_positive"]) == (1, 1, 1)

    # A crash left pending events and the retry never came: the next fold finishes them first.
    monkeypatch.setattr(ExplicitStoreBackend, "record_event", crash_after(0))
    n["calls"] = 0
    with pytest.raises(_Crash):
        bank.record_outcome_association(revs["c3"], **args)
    monkeypatch.setattr(ExplicitStoreBackend, "record_event", real)
    fresh = ManagedExperienceBank(tmp_path / "bank", scope=SCOPE)
    fresh.fold_channels(record_time=40.0)
    assert fresh.channel_value_agreement()[fresh.lineage_id(revs["c3"])]["store_application"] == 1


def test_daily_consolidate_recovers_a_candidate_applied_before_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    b = ExplicitStoreBackend(tmp_path / "mem")
    for i, (cue, proc) in enumerate([("gradle offline build", "run gradle --offline before finishing"),
                                     ("keep public api stable", "never rename public methods in a fix")]):
        b.write_candidate(_cand(f"k{i}", f"t{i}", cue, proc, f"ev:s:{i}"), pointers=[(f"ev:s:{i}", "event", EvidenceClass.T0)])
    real = ExplicitStoreBackend._append

    def crash_on_done(self: ExplicitStoreBackend, path: Path, row: dict) -> None:
        if row.get("phase") == "done" and row.get("candidate_id") == "k0":
            raise _Crash("power cut")
        real(self, path, row)

    monkeypatch.setattr(ExplicitStoreBackend, "_append", crash_on_done)
    with pytest.raises(_Crash):
        b.consolidate(record_time=10.0)
    monkeypatch.setattr(ExplicitStoreBackend, "_append", real)
    again = ExplicitStoreBackend(tmp_path / "mem")
    summary = again.consolidate(record_time=10.0)
    assert [r.get("op") for r in summary.results[:2]] == ["recovered", "add"] and summary.admitted == 2
    lessons = again.store.list_lessons(scope=SCOPE, active_only=False, include_archived=True)
    assert sorted(l.cue for l in lessons) == ["gradle offline build", "keep public api stable"]  # nothing applied twice
    assert again.pending_candidates() == [] and again.consolidate(record_time=20.0).considered == 0


def test_bank_consolidate_and_prune_survive_crashes_without_double_effects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bank = ManagedExperienceBank(tmp_path / "bank", scope=SCOPE)
    for i in range(1, 4):
        bank.backend.store.register_pointer(f"ev:run{i}:1:x", kind="event", evidence_class=EvidenceClass.T0)
    cands = [_cand("a", "t1", "gradle offline build", "run gradle --offline before finishing", "ev:run1:1:x"),
             _cand("b", "t2", "keep public api stable", "never rename public methods in a fix", "ev:run2:1:x")]
    real_write = ManagedExperienceBank._write_json

    def crash_on_ledger(self: ManagedExperienceBank, path: Path, data: Any) -> None:
        if path == self._ledger_path and "a" in data:
            raise _Crash("power cut")  # "a" was admitted, its ledger entry never written
        real_write(self, path, data)

    monkeypatch.setattr(ManagedExperienceBank, "_write_json", crash_on_ledger)
    with pytest.raises(_Crash):
        bank.consolidate_block(cands, record_time=10.0, policy=AdmissionPolicy(max_per_block=5), block_id="b1", prune=False)
    monkeypatch.setattr(ManagedExperienceBank, "_write_json", real_write)
    bank = ManagedExperienceBank(tmp_path / "bank", scope=SCOPE)
    res = bank.consolidate_block(cands, record_time=10.0, policy=AdmissionPolicy(max_per_block=5), block_id="b1", prune=False)
    assert res["decisions"]["a"]["op"] == "recovered" and sorted(res["admitted"]) == ["a", "b"]
    active = bank.backend.store.list_lessons(scope=SCOPE, active_only=True, include_archived=False)
    assert sorted(l.cue for l in active) == ["gradle offline build", "keep public api stable"]

    rev = res["decisions"]["b"]["revision"]
    bank.record_outcome_association(rev, task_id="d1", run_id="r1", applied=True, outcome_passed=True, record_time=20.0)
    alpha0 = bank.value_of(rev).alpha  # 2.0

    def crash_on_pruned(self: ManagedExperienceBank, path: Path, data: Any) -> None:
        if path == self._pruned_path:
            raise _Crash("power cut")  # decayed values saved, the block's prune summary not
        real_write(self, path, data)

    monkeypatch.setattr(ManagedExperienceBank, "_write_json", crash_on_pruned)
    with pytest.raises(_Crash):
        bank.prune_block(record_time=30.0, block_id="b1")
    monkeypatch.setattr(ManagedExperienceBank, "_write_json", real_write)
    bank = ManagedExperienceBank(tmp_path / "bank", scope=SCOPE)
    summary = bank.prune_block(record_time=30.0, block_id="b1")
    assert summary["decay_applied"] is False
    assert bank.value_of(rev).alpha == round(1.0 + (alpha0 - 1.0) * bank.decay_factor, 4)  # decayed exactly once
    assert bank.prune_block(record_time=31.0, block_id="b1")["replayed_noop"] is True
