"""H2 hardening: one owner per ledger journal, the spend guard, the sidecar sub-call envelope, C10
continuation deltas, C11 acceptance and stream-resolved sub-call models (follow-up review findings 1-4).

No provider spend: model calls are fakes, an in-memory stand-in for the sandboxed worker, or the local
mock provider behind real OpenCode v2.4.4 (slow; `EVOH_SKIP_SLOW=1` skips those).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from core.ledger import (
    SIDECAR_ENVELOPE_ROLE,
    BudgetLedger,
    LedgerLockedError,
    ObservableUnits,
    ReportedUsageLedger,
    ReservationState,
    SpendCapReached,
    SubcallRefusedError,
)
from core.pilot import SpendGuard
from core.programs import (
    PROGRAM_SUB_MIN_OUTPUT_TOKENS,
    SEED_PROGRAMS_DIR,
    ProgramRuntime,
    ProgramSpec,
    load_program_from_dir,
    program_provider_output_limit,
)
from core.sidecar import (
    SUBCALLS_FILE,
    SidecarApp,
    SubcallBudget,
    collect_subcall_costs,
    plan_subcall_envelope,
    read_subcalls,
)
from core.substrate_v2 import Install

PROTO = Path(__file__).resolve().parents[1]
SLOW = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode (EVOH_SKIP_SLOW=1)")
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed")
CAP = ObservableUnits(requests=10_000, max_output_tokens=10**9, wall_seconds=1e7)
SEED_MD = (SEED_PROGRAMS_DIR / "locate_entry_points" / "PROGRAM.md").read_text(encoding="utf-8")
SEED_PY = (SEED_PROGRAMS_DIR / "locate_entry_points" / "program.py").read_text(encoding="utf-8")


def _units(req: int = 1, tok: int = 100, wall: float = 10.0) -> ObservableUnits:
    return ObservableUnits(requests=req, max_output_tokens=tok, wall_seconds=wall)


# --------------------------------------------------------------------------------------------------
# 1. One writer per ledger journal, across processes
# --------------------------------------------------------------------------------------------------


def test_second_ledger_opener_is_refused_and_the_journal_stays_byte_identical(tmp_path: Path) -> None:
    j = tmp_path / "stream" / "ledger.jsonl"
    live = BudgetLedger(CAP, journal_path=j)
    r = live.reserve(_units(), role="executor", purpose="in flight", task_id="t")
    live.dispatch(r.reservation_id)  # the live writer's call is dispatched
    before = j.read_bytes()
    lock = BudgetLedger.lock_path_for(j)
    assert lock.is_file() and lock.read_text().strip() == str(os.getpid())

    # Same process: a second ledger (load or plain constructor) is refused before reading anything.
    with pytest.raises(LedgerLockedError, match="held by another writer"):
        BudgetLedger.load(j, CAP)
    with pytest.raises(LedgerLockedError):
        BudgetLedger(CAP, journal_path=j)
    # Another process (a second CLI invocation against the running stream): refused, journal untouched.
    code = ("import sys; from core.ledger import BudgetLedger, LedgerLockedError, ObservableUnits\n"
            "try:\n    BudgetLedger.load(sys.argv[1], ObservableUnits(10, 10, 10.0))\n"
            "except LedgerLockedError as e:\n    print('LOCKED', e); sys.exit(3)\n")
    proc = subprocess.run([sys.executable, "-c", code, str(j)], cwd=PROTO, capture_output=True, text=True,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert proc.returncode == 3 and "LOCKED" in proc.stdout and f"pid {os.getpid()}" in proc.stdout, proc.stderr
    assert j.read_bytes() == before  # no recovery transition was journaled for the live writer's call
    # The read-only view needs no lock and writes nothing.
    view = BudgetLedger.snapshot(j, CAP)
    assert [x["state"] for x in view.records()] == ["dispatched"] and j.read_bytes() == before
    assert live.records()[0]["state"] == "dispatched"

    # Released by close(): the next owner recovers the (now dead) writer's open call.
    live.close()
    assert live.closed
    with pytest.raises(LedgerLockedError, match="closed"):
        live.reserve(_units(), role="executor", purpose="after close", task_id="t")
    with BudgetLedger.load(j, CAP) as owner:
        assert owner.load_report["recovered"] == [r.reservation_id]
        assert owner.records()[0]["state"] == "unknown"
    # Released by the context manager, and by garbage collection.
    again = BudgetLedger.load(j, CAP)
    assert again.load_report["recovered"] == []
    del again
    assert BudgetLedger.load(j, CAP).load_report["lines"] == 3


def test_lock_released_at_process_exit_and_ledgers_without_journal_unaffected(tmp_path: Path) -> None:
    j = tmp_path / "ledger.jsonl"
    code = ("import os, sys; from core.ledger import BudgetLedger, ObservableUnits\n"
            "led = BudgetLedger(ObservableUnits(10, 100, 10.0), journal_path=sys.argv[1])\n"
            "r = led.reserve(ObservableUnits(1, 10, 1.0), role='x', purpose='p', task_id='t')\n"
            "led.dispatch(r.reservation_id)\nos._exit(0)\n")  # dies holding the lock, no cleanup
    subprocess.run([sys.executable, "-c", code, str(j)], cwd=PROTO, check=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    resumed = BudgetLedger.load(j, ObservableUnits(10, 100, 10.0))
    assert resumed.load_report["recovered"] == ["res-000001"]
    resumed.close()
    # No journal: no lock, any number of instances, close() changes nothing.
    a, b = BudgetLedger(CAP), BudgetLedger(CAP)
    a.close()
    a.reserve(_units(), role="x", purpose="p", task_id="t")
    b.reserve(_units(), role="x", purpose="p", task_id="t")
    assert list(tmp_path.glob("*.lock")) == [BudgetLedger.lock_path_for(j)]  # only the journaled ledger's


# --------------------------------------------------------------------------------------------------
# 2. SpendGuard
# --------------------------------------------------------------------------------------------------


def _call(led: BudgetLedger, *, cost: float | None, outcome: ReservationState | None = ReservationState.SETTLED,
          role: str = "executor", replayed: bool = False) -> str:
    r = led.reserve(_units(), role=role, purpose="c", task_id="t", replayed=replayed)
    led.dispatch(r.reservation_id)
    if outcome is not None:
        led.finish(r.reservation_id, outcome=outcome, copilot_cost_usd=cost, verified_replayed=replayed or None)
    return r.reservation_id


def test_spend_guard_charges_every_dispatched_call_of_unknown_cost(tmp_path: Path) -> None:
    led = BudgetLedger(CAP)
    guard = SpendGuard(led, cap_usd=10.0, margin_usd=1.0, unknown_allowance_usd=0.25)
    # The review's reproduction: two dispatched calls with unreported cost gave spent() == 0.0.
    _call(led, cost=None)
    _call(led, cost=None)
    assert guard.spent() == 0.5
    _call(led, cost=None, outcome=ReservationState.FAILED)  # failed: may have been billed
    _call(led, cost=None, outcome=None)  # in flight: dispatched, cost not observed yet
    assert guard.spent() == 1.0
    _call(led, cost=1.25)
    _call(led, cost=9.0, replayed=True)  # replays never count
    led.reserve(_units(), role="executor", purpose="queued", task_id="t")  # reserved, never dispatched
    rel = led.reserve(_units(), role="executor", purpose="released", task_id="t")
    led.release(rel.reservation_id)
    led.reserve_task_path(task_id="t2", max_rollouts=1, max_stages=1)  # an envelope is not a call
    assert guard.spent() == 2.25
    # The same history after a crash: the in-flight call is now `unknown`, still charged once.
    j = tmp_path / "ledger.jsonl"
    with BudgetLedger(CAP, journal_path=j) as jl:
        _call(jl, cost=None)
        _call(jl, cost=None, outcome=None)
    with BudgetLedger.load(j, CAP) as resumed:
        assert SpendGuard(resumed, cap_usd=10.0, margin_usd=1.0).spent() == 0.5


def test_spend_guard_counts_open_sidecar_envelopes_at_their_cap(tmp_path: Path) -> None:
    j = tmp_path / "ledger.jsonl"
    led = BudgetLedger(CAP, journal_path=j)
    guard = SpendGuard(led, cap_usd=2.0, margin_usd=0.5, unknown_allowance_usd=0.25)
    env = led.reserve(_units(40, 80_000, 600.0), role=SIDECAR_ENVELOPE_ROLE, purpose="subcalls:r1", task_id="t", run_id="r1",
                      cap_usd=0.75)
    assert guard.spent() == 0.75  # reserved for a sidecar: its whole dollar cap
    led.dispatch(env.reservation_id, model="sidecar")
    assert guard.spent() == 0.75
    guard("rollout", "fits")  # 0.75 + 0.5 <= 2.0
    _call(led, cost=1.0)
    with pytest.raises(SpendCapReached):
        guard("rollout", "the open envelope's cap counts")  # 1.75 + 0.5 > 2.0
    # Settled: the known dollars plus the allowance for each sub-call of unknown cost.
    led.finish(env.reservation_id, outcome=ReservationState.SETTLED, actual=_units(3, 900, 4.0), copilot_cost_usd=0.03,
               unknown_cost_calls=2)
    rec = next(r for r in led.records() if r["reservation_id"] == env.reservation_id)
    assert rec["cap_usd"] == 0.75 and rec["unknown_cost_calls"] == 2 and rec["copilot_cost_usd"] == 0.03
    assert guard.spent() == pytest.approx(1.0 + 0.03 + 0.5)
    assert led.summary()["unknown_cost_subcalls"] == 2
    # A dead process's open envelope is recovered as `unknown` and charged its cap.
    env2 = led.reserve(_units(10, 1000, 60.0), role=SIDECAR_ENVELOPE_ROLE, purpose="subcalls:r2", task_id="t", cap_usd=0.4)
    led.dispatch(env2.reservation_id)
    led.close()
    with BudgetLedger.load(j, CAP) as resumed:
        recs = {r["reservation_id"]: r for r in resumed.records()}
        assert recs[env2.reservation_id]["state"] == "unknown" and recs[env2.reservation_id]["cap_usd"] == 0.4
        assert SpendGuard(resumed, cap_usd=5.0, margin_usd=0.5).spent() == pytest.approx(1.0 + 0.03 + 0.5 + 0.4)


# --------------------------------------------------------------------------------------------------
# 3. Sidecar sub-call envelope
# --------------------------------------------------------------------------------------------------


def _deliver(ws: Path, program_py: str = SEED_PY) -> Path:
    (ws / "src" / "main" / "java" / "demo").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "main" / "java" / "demo" / "JsonWriter.java").write_text(
        "package demo;\npublic class JsonWriter {\n  public JsonWriter value(String v) { return this; }\n"
        "  public JsonWriter value(Number v) { return this; }\n  public JsonWriter writeValue(Number v) { return value(v); }\n"
        "  public JsonWriter valueOf(long v) { return this; }\n}\n")
    dest = ws / ".evoh" / "programs" / "locate_entry_points"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "program.py").write_text(program_py)
    (dest / "PROGRAM.md").write_text(SEED_MD)
    return ws


def _launcher_self(ledger: BudgetLedger, budget: SubcallBudget | None = None) -> Any:
    return SimpleNamespace(ledger=ledger, subcall_budget=budget, replayed=False)


def _tree() -> dict[str, str]:
    return {"programs/locate_entry_points/program.py": SEED_PY, "programs/locate_entry_points/PROGRAM.md": SEED_MD}


def test_envelope_plan_counts_provider_limits_of_enabled_kinds() -> None:
    seed = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points").limits
    assert seed.max_tokens_per_call == 64 and program_provider_output_limit(seed) == PROGRAM_SUB_MIN_OUTPUT_TOKENS == 2048
    plan = plan_subcall_envelope({"profile": "evoh-views+programs", "capture": False, "program_cap_usd": 0.3},
                                 program_limits=[seed], budget=SubcallBudget(program_sub_calls=10), run_wall_s=300.0)
    assert set(plan["by_kind"]) == {"program"}
    assert (plan["requests"], plan["max_output_tokens"], plan["cap_usd"]) == (10, 10 * 2048, 0.3)
    assert plan["wall_seconds"] == 300.0  # 10 x 60 s per call, bounded by the run's wall cap
    full = plan_subcall_envelope({"profile": "evoh-full", "capture": True, "rlm_cap_usd": 0.5},
                                 budget=SubcallBudget(rlm_queries=1, distill_calls=1))
    assert set(full["by_kind"]) == {"rlm", "distill"}
    assert full["requests"] == 6 + 16 + 1 and full["max_output_tokens"] == 6 * 16_000 + 16 * 4_000 + 8_000
    assert full["cap_usd"] == pytest.approx(0.5 + 1.0)
    stock = plan_subcall_envelope({"profile": "stock"})
    assert (stock["requests"], stock["max_output_tokens"], stock["cap_usd"]) == (0, 0, 0.0)


def test_envelope_reserved_before_dispatch_refuses_beyond_it_and_settles(tmp_path: Path) -> None:
    from core.launcher import JavaOpencodeLauncher as JL

    j = tmp_path / "stream" / "ledger.jsonl"
    ledger = BudgetLedger(CAP, journal_path=j)
    ws = _deliver(tmp_path / "ws")
    data = tmp_path / "run" / "evoh"
    opts = {"features": True, "dataRoot": str(data), "profile": "stock+programs", "persist": True}
    me = _launcher_self(ledger, SubcallBudget(program_sub_calls=2, program_cap_usd=0.5))
    env = JL._reserve_subcall_envelope(me, opts, Install(staging_dir=ws, fingerprint="fp", tree=_tree()), task_ref="task-1",
                                       run_id="r1", round_index=0, wall_s=600.0, run_dir=tmp_path / "run")
    rid = env["forced"]["reservation_id"]
    rec = ledger.records()[0]
    assert rec["role"] == SIDECAR_ENVELOPE_ROLE and rec["state"] == "dispatched" and rec["run_id"] == "r1"
    assert rec["reserved"]["requests"] == 2 and rec["reserved"]["max_output_tokens"] == 2 * 2048 and rec["cap_usd"] == 0.5
    assert env["forced"] == {"reservation_id": rid, "requests": 2, "max_output_tokens": 4096, "wall_seconds": 120.0,
                             "cap_usd": 0.5, "unknown_allowance_usd": 0.25}

    dispatched: list[dict[str, Any]] = []

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        # The stream's reservation exists (journaled, dispatched) before any sub-call reaches the provider.
        held = [r for r in BudgetLedger.snapshot(j, CAP).records() if r["reservation_id"] == rid]
        assert held and held[0]["state"] == "dispatched"
        dispatched.append(dict(params))
        return [{"text": "a", "cost": 0.004, "tokens": {"output": 300, "reasoning": 100}}, {"text": "b", "cost": None}][len(dispatched) - 1]

    app = SidecarApp(directory=ws, data_root=data, secret_path=tmp_path / "s", plugin_call=plugin_call,
                     forced={"profile": "stock+programs", "persist": True, "subcall_envelope": env["forced"]})
    base = {"model": "evoh-mock/mock-model", "system": ["s"], "messages": [{"role": "user", "text": "q"}], "sessionID": "s1"}
    app.plugin_call("generate", {**base, "role": "program_sub", "maxOutputTokens": 2048}, 5.0)
    # A call without an output limit cannot be reserved: refused, never dispatched.
    with pytest.raises(SubcallRefusedError, match="no provider output limit"):
        app.plugin_call("generate", {**base, "role": "rlm_sub"}, 5.0)
    app.plugin_call("generate", {**base, "role": "rlm_root", "maxOutputTokens": 1000}, 5.0)
    # Beyond the envelope (2 requests): refused before dispatch, for every kind.
    for role in ("program_sub", "rlm_sub", "distill"):
        with pytest.raises(SubcallRefusedError, match="request budget used"):
            app.plugin_call("generate", {**base, "role": role, "maxOutputTokens": 10}, 5.0)
    assert len(dispatched) == 2
    rows = read_subcalls(data / f"repos/{app.data.key}/{SUBCALLS_FILE}", include_refused=True)
    assert [(r["phase"], r["kind"]) for r in rows] == [("done", "program"), ("refused", "rlm"), ("done", "rlm"),
                                                      ("refused", "program"), ("refused", "rlm"), ("refused", "distill")]
    assert {r["envelope_id"] for r in rows} == {rid}
    # A restarted sidecar keeps the envelope's usage (rebuilt from the journal).
    again = SidecarApp(directory=ws, data_root=data, secret_path=tmp_path / "s", plugin_call=plugin_call,
                       forced={"profile": "stock+programs", "persist": True, "subcall_envelope": env["forced"]})
    assert again.envelope is not None and again.envelope.used_requests == 2 and again.envelope.unknown_cost_calls == 1
    with pytest.raises(SubcallRefusedError):
        again.plugin_call("generate", {**base, "role": "program_sub", "maxOutputTokens": 10}, 5.0)

    out = JL._settle_subcall_envelope(me, env, run_dir=tmp_path / "run")
    assert out["state"] == "settled" and out["calls"] == 2 and out["refused_calls"] == 5
    rec = next(r for r in ledger.records() if r["reservation_id"] == rid)
    # Reported usage (300 + 100 reasoning) for the first call, the reserved limit for the unreported one.
    assert rec["state"] == "settled" and rec["actual"]["requests"] == 2 and rec["actual"]["max_output_tokens"] == 400 + 1000
    assert rec["copilot_cost_usd"] == 0.004 and rec["unknown_cost_calls"] == 1
    assert SpendGuard(ledger, cap_usd=5.0, margin_usd=0.0).spent() == pytest.approx(0.004 + 0.25)
    saved = json.loads((tmp_path / "run" / "subcall_envelope.json").read_text())
    assert saved["forced"]["reservation_id"] == rid and saved["settlement"]["unknown_cost_calls"] == 1
    ledger.close()


def test_envelope_dollar_cap_and_orphaned_calls(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    calls: list[str] = []
    forced_env = {"reservation_id": "res-000009", "requests": 50, "max_output_tokens": 10**6, "cap_usd": 0.3,
                  "unknown_allowance_usd": 0.25}
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     plugin_call=lambda m, p, t: calls.append(p["role"]) or {"text": "x"},  # cost never reported
                     forced={"profile": "stock", "subcall_envelope": forced_env})
    base = {"model": "evoh-mock/mock-model", "system": ["s"], "messages": [{"role": "user", "text": "q"}], "maxOutputTokens": 10}
    app.plugin_call("generate", {**base, "role": "program_sub"}, 5.0)  # unknown cost: charged the 0.25 allowance
    app.plugin_call("generate", {**base, "role": "program_sub"}, 5.0)  # 0.25 charged + 0.02 reserve <= 0.30
    with pytest.raises(SubcallRefusedError, match="dollar cap"):  # 0.50 charged + 0.02 > 0.30
        app.plugin_call("generate", {**base, "role": "program_sub"}, 5.0)
    assert len(calls) == 2
    # A call whose sidecar died mid-call leaves only its dispatch row: orphaned, unknown cost, charged its limit.
    path = app.data.root / SUBCALLS_FILE
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema": "evoh.subcall/v1", "call_id": "dead", "phase": "dispatch", "dispatched": True,
                             "kind": "rlm", "envelope_id": "res-000009", "max_output_tokens": 777, "ok": None}) + "\n")
    got = collect_subcall_costs(tmp_path / "d", envelope_id="res-000009")
    assert got["calls"] == 3 and got["orphaned_calls"] == 1 and got["unknown_cost_calls"] == 3 and got["refused_calls"] == 1
    assert got["output_tokens"] == 10 + 10 + 777
    assert collect_subcall_costs(tmp_path / "d", envelope_id="other")["calls"] == 0
    with pytest.raises(ValueError):
        SidecarApp(directory=ws, data_root=tmp_path / "d2", secret_path=tmp_path / "s",
                   forced={"profile": "stock", "subcall_envelope": {**forced_env, "requests": -1}})


# --------------------------------------------------------------------------------------------------
# In-memory stand-in for the Bubblewrap harness-cg worker (production runtime, no sandbox start-up)
# --------------------------------------------------------------------------------------------------


class _InMemoryWorker:
    """Runs the driver code in-process; `llm_query` goes through the real sub-call bridge."""

    def __init__(self, bridge: Any, **_: Any) -> None:
        self.bridge = bridge
        self.context: dict[str, Any] = {}
        self.rid = "r"
        self.ns: dict[str, Any] = {}

    def __enter__(self) -> "_InMemoryWorker":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def start(self, rid: str, *, context: dict[str, Any]) -> None:
        self.rid, self.context = rid, context

    def _llm_query(self, prompt: str, *_a: Any, **_k: Any) -> str:
        res = self.bridge.invoke(str(prompt), rollout_id=self.rid)
        return str(res["response"]) if "response" in res else f"Error: {res.get('error')}"

    def execute(self, code: str) -> Any:
        answer: dict[str, Any] = {"content": None, "ready": False}
        if not self.ns:
            self.ns = {"context": self.context, "json": json, "llm_query": self._llm_query,
                       "llm_query_batched": lambda ps: [self._llm_query(p) for p in ps]}
        self.ns["answer"] = answer
        try:
            exec(code, self.ns)  # noqa: S102 - test stand-in for the sandboxed worker
        except Exception as exc:
            return SimpleNamespace(ok=False, final_answer=None, error=repr(exc), stderr="", stdout="")
        return SimpleNamespace(ok=True, final_answer=answer["content"] if answer["ready"] else None, error="", stderr="",
                               stdout="")

    def broker_stats(self) -> dict[str, Any]:
        return {"rejected_requests": []}


@pytest.fixture
def in_memory_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.programs as P
    import core.rlm_tool as RT

    for mod in (P, RT):
        monkeypatch.setattr(mod, "HarnessCGRuntime", _InMemoryWorker)
        monkeypatch.setattr(mod, "bwrap_available", lambda: True)


# --------------------------------------------------------------------------------------------------
# Program sub-calls: provider limit reserved, reported usage settled, model from the stream
# --------------------------------------------------------------------------------------------------

ASK_ONCE_PY = ("def run(args, context, llm_query):\n"
               "    r = llm_query('classify value(Number)')\n"
               "    return {'abstained': True, 'summary': r, 'entry_points': [], 'pointers': []}\n")


def test_program_ledger_reserves_the_provider_limit_and_settles_reported_usage(tmp_path: Path, in_memory_worker: None) -> None:
    from core.config import ModelRef
    from core.rlm_runtime import GatewaySubCallBridge

    spec = ProgramSpec.from_texts("locate_entry_points", ASK_ONCE_PY, SEED_MD)
    assert spec.limits.max_tokens_per_call == 64
    ledger = ReportedUsageLedger(ObservableUnits(requests=4, max_output_tokens=4 * 2048, wall_seconds=600.0))

    def handler(prompt: str, role: str, model: Any) -> str:
        ledger.report_usage(output_tokens=1500, reasoning_tokens=300, input_tokens=40, cost_usd=0.002)
        return "Z" * 5000

    bridge = GatewaySubCallBridge(ledger=ledger, model=ModelRef.parse("evoh-mock/mock-model"), role="program_sub",
                                  custom_handler=handler)
    res = ProgramRuntime().execute(spec, args={"class_name": "JsonWriter"}, workspace_root=tmp_path, bridge=bridge, files={})
    assert res.ok and res.accepted and res.abstained
    rec = ledger.records()[0]
    # Reserved: the PROVIDER limit (2048), not the answer limit (64); settled: the reported 1500 + 300.
    assert rec["reserved"]["max_output_tokens"] == 2048
    assert rec["actual"]["max_output_tokens"] == 1800 and rec["output_tokens"] == 1500 and rec["reasoning_tokens"] == 300
    assert rec["copilot_cost_usd"] == 0.002 and rec["input_tokens"] == 40
    # The accepted answer is still cut to the program's own limit (64 tokens x 4 chars).
    assert res.output["summary"].startswith("Z" * 256) and res.output["summary"].count("Z") == 256


def test_sidecar_program_sub_calls_use_the_forced_model_and_provider_limit(tmp_path: Path, in_memory_worker: None) -> None:
    ws = _deliver(tmp_path / "ws", ASK_ONCE_PY)
    seen: list[dict[str, Any]] = []

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        seen.append(dict(params))
        return {"text": "Y" * 3000, "cost": 0.003, "tokens": {"output": 900, "reasoning": 50, "input": 12}}

    env = {"reservation_id": "res-000001", "requests": 8, "max_output_tokens": 8 * 2048, "cap_usd": 0.5}
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s", plugin_call=plugin_call,
                     forced={"profile": "stock+programs", "persist": True, "program_sub_model": "evoh-mock/mock-model#high",
                             "subcall_envelope": env})
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points", "args": {"class_name": "JsonWriter"}})
    assert out["accepted"] and len(seen) == 1
    # The stream's model (forced), not `resolve_config()`; the provider limit, not the answer limit.
    assert seen[0]["model"] == "evoh-mock/mock-model#high" and seen[0]["maxOutputTokens"] == 2048
    rec = json.loads(next((tmp_path / "d").glob("repos/*/sessions/s1.json")).read_text())["program_calls"][0]
    assert rec["sub_call_model"] == "evoh-mock/mock-model#high"
    assert rec["ledger"]["max_output_tokens"] == 950  # reported usage, not an estimate from the 256-char answer
    assert app.envelope is not None and app.envelope.used_output_tokens == 950 and app.envelope.known_usd == 0.003
    # Without the forced key the sidecar falls back to the configured role.
    from core.config import resolve_config

    app2 = SidecarApp(directory=ws, data_root=tmp_path / "d2", secret_path=tmp_path / "s", plugin_call=plugin_call,
                      forced={"profile": "stock+programs", "persist": False})
    app2.handle("program.run", {"sessionID": "s2", "name": "locate_entry_points", "args": {"class_name": "JsonWriter"}})
    assert seen[-1]["model"] == resolve_config().role("program_sub").canonical
    with pytest.raises(ValueError):  # a malformed model fails at start-up, not mid-run
        SidecarApp(directory=ws, data_root=tmp_path / "d3", secret_path=tmp_path / "s",
                   forced={"profile": "stock+programs", "program_sub_model": "not a model"})


def test_program_sub_call_refused_by_the_envelope_is_never_dispatched(tmp_path: Path, in_memory_worker: None) -> None:
    ws = _deliver(tmp_path / "ws", ASK_ONCE_PY)
    seen: list[dict[str, Any]] = []
    env = {"reservation_id": "res-000002", "requests": 0, "max_output_tokens": 0, "cap_usd": 0.0}
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     plugin_call=lambda m, p, t: seen.append(p) or {"text": "x", "cost": 0.0},
                     forced={"profile": "stock+programs", "persist": True, "subcall_envelope": env})
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points", "args": {"class_name": "JsonWriter"}})
    assert seen == [] and out["abstained"]  # the program saw an llm_query error and abstained
    shown = json.loads(out["output"])
    # The program's abstention summary (here the sub-call's error reply) is its own text: never shown (review M2).
    assert shown["abstained"] is True and "summary" not in shown and "refused" not in out["output"]
    rec = json.loads(next((tmp_path / "d").glob("repos/*/sessions/s1.json")).read_text())["program_calls"][0]
    assert rec["refused_sub_calls"] == 1 and rec["cost_unknown_calls"] == 0 and rec["cost_usd"] == 0.0
    assert collect_subcall_costs(tmp_path / "d")["calls"] == 0


# --------------------------------------------------------------------------------------------------
# 5. C11 acceptance: oracle-rejected output never reaches the executor
# --------------------------------------------------------------------------------------------------

MISSING_PY = ("def run(args, context, llm_query):\n"
              "    e = {'file': 'Missing.java', 'line': 1, 'class_name': 'Missing', 'method': 'value',\n"
              "         'relation': 'target', 'pointer': 'Missing.java:1'}\n"
              "    return {'abstained': False, 'summary': 'value() is defined in Missing.java', 'entry_points': [e],\n"
              "            'pointers': ['Missing.java:1']}\n")


def test_oracle_rejected_program_output_never_reaches_the_executor(tmp_path: Path, in_memory_worker: None) -> None:
    ws = _deliver(tmp_path / "ws", MISSING_PY)
    spec = ProgramSpec.from_texts("locate_entry_points", MISSING_PY, SEED_MD)
    from core.config import ModelRef
    from core.rlm_runtime import GatewaySubCallBridge

    bridge = GatewaySubCallBridge(ledger=BudgetLedger(CAP), model=ModelRef.parse("evoh-mock/mock-model"),
                                  custom_handler=lambda p, r, m: "x")
    res = ProgramRuntime().execute(spec, args={"class_name": "JsonWriter", "method_name": "value"}, workspace_root=ws, bridge=bridge)
    # Execution succeeded; the oracle rejected the answer: not accepted.
    assert res.ok and not res.abstained and res.oracle_verified is False and res.invalid_pointers == ("Missing.java:1",)
    assert not res.accepted and res.oracle_rejected and res.to_dict()["oracle_rejected"] is True
    view = res.executor_view()
    assert view["abstained"] is True and view["unverified"] == "oracle rejected" and view["rejected_pointers"] == ["Missing.java:1"]
    assert "entry_points" not in view and "pointers" not in view and "summary" not in view

    # Through the sidecar (what the plugin returns to the executor is `output`).
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s", plugin_call=lambda m, p, t: {"text": "x"},
                     forced={"profile": "stock+programs", "persist": True})
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points",
                                     "args": {"class_name": "JsonWriter", "method_name": "value"}})
    shown = json.loads(out["output"])
    assert shown["abstained"] is True and shown["unverified"] == "oracle rejected"
    assert shown["rejected_pointers"] == ["Missing.java:1"] and shown["rejected"][0]["reason"] == "file not in workspace"
    assert "entry_points" not in shown and "pointers" not in shown and "value() is defined" not in out["output"]
    assert out["pointers"] == [] and out["accepted"] is False
    # Reliability telemetry counts the rejection as a failure.
    rec = json.loads(next((tmp_path / "d").glob("repos/*/sessions/s1.json")).read_text())
    call = rec["program_calls"][0]
    assert call["ok"] is False and call["executed_ok"] is True and call["oracle_rejected"] is True and call["accepted"] is False
    assert rec["applications"][0]["ok"] is False

    # A verified answer is still shown as program output.
    # Supply every overload, delegate and sibling, not a single valid-but-incomplete pointer.
    good = ProgramRuntime().execute(ProgramSpec.from_texts("locate_entry_points", SEED_PY, SEED_MD),
                                    args={"class_name": "JsonWriter", "method_name": "value"}, workspace_root=ws, bridge=bridge)
    assert good.accepted and good.oracle_verified is True and good.oracle_claims["complete"] is True
    # Shown: the verified entry points; not the sub-model's answers or the private `complete` claim (decision 2c).
    view = good.executor_view()
    assert view["entry_points"] and view["pointers"] == good.output["pointers"]
    assert "complete" not in view["oracle_claims"] and "lm_same_change" not in json.dumps(view)


# --------------------------------------------------------------------------------------------------
# 6. rlm_query: models from the stream; the envelope ends the query without dispatching
# --------------------------------------------------------------------------------------------------

ROOT_REPLY = ("```repl\nr = llm_query('what does line 1 say?')\n"
              "answer['content'] = json.dumps({'answer': r, 'pointers': ['log.txt:1'], 'confidence': 'high'})\n"
              "answer['ready'] = True\n```")


def test_rlm_models_from_forced_settings_and_envelope_refusal(tmp_path: Path, in_memory_worker: None) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "log.txt").write_text("BUILD FAILURE\n")
    seen: list[dict[str, Any]] = []

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        seen.append(dict(params))
        return {"text": ROOT_REPLY if params["role"] == "rlm_root" else "it says BUILD FAILURE", "cost": 0.001,
                "tokens": {"output": 20}}

    forced = {"profile": "evoh-rlm", "persist": True, "rlm_root_model": "evoh-mock/mock-model#high",
              "rlm_sub_model": "evoh-mock/mock-model#medium",
              "subcall_envelope": {"reservation_id": "res-000003", "requests": 10, "max_output_tokens": 10**6, "cap_usd": 1.0}}
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s", plugin_call=plugin_call, forced=forced)
    out = app.handle("rlm.query", {"sessionID": "s1", "question": "why did it fail?", "sources": ["log.txt"]})
    assert out["status"] == "complete" and "BUILD FAILURE" in out["answer"]
    assert [(c["role"], c["model"], c["maxOutputTokens"]) for c in seen] == [
        ("rlm_root", "evoh-mock/mock-model#high", 16_000), ("rlm_sub", "evoh-mock/mock-model#medium", 4_000)]
    # An exhausted envelope: the root call is refused before dispatch and the query ends `budget_exhausted`.
    seen.clear()
    no_budget = {**forced, "subcall_envelope": {**forced["subcall_envelope"], "reservation_id": "res-000004", "requests": 0}}
    app2 = SidecarApp(directory=ws, data_root=tmp_path / "d2", secret_path=tmp_path / "s", plugin_call=plugin_call, forced=no_budget)
    out2 = app2.handle("rlm.query", {"sessionID": "s1", "question": "why did it fail?", "sources": ["log.txt"]})
    assert seen == [] and out2["status"] == "budget_exhausted" and out2["cost_unknown_calls"] == 0
    assert collect_subcall_costs(tmp_path / "d2")["refused_calls"] == 1


# --------------------------------------------------------------------------------------------------
# 4. C10 continuations settle deltas from the session's cumulative usage
# --------------------------------------------------------------------------------------------------


class _CumulativeClient:
    """OpenCode stand-in whose session totals and captures are cumulative, like the real server's."""

    COSTS = (0.10, 0.25)  # session cost after episode 1, after the continuation
    OUTPUT = (40, 90)

    def __init__(self, ws: Path, counter: Path) -> None:
        self.base_url, self.password, self.directory, self.ledger = "http://fake", None, str(ws), None
        self.counter = counter

    def _n(self) -> int:
        return len(self.counter.read_text().splitlines()) if self.counter.is_file() else 0

    def create_session(self, **_: Any) -> str:
        return "ses_main"

    def get_captures(self, *, session_id: str | None = None, since_sequence: int | None = None) -> dict[str, Any]:
        caps = []
        for i in range(1, self._n() + 1):
            caps += [{"kind": "http.request", "sequence": 2 * i - 1, "sessionID": session_id, "scaffoldingSha256": "s"},
                     {"kind": "http.response", "sequence": 2 * i, "sessionID": session_id, "replayed": False}]
        return {"captures": [c for c in caps if since_sequence is None or c["sequence"] > since_sequence]}

    def get_session(self, session_id: str) -> dict[str, Any]:
        n = self._n()
        return {"cost": self.COSTS[n - 1], "tokens": {"input": 100 * n, "output": self.OUTPUT[n - 1]}}

    def request_json(self, method: str, path: str, *a: Any, **k: Any) -> Any:
        return {"data": []}

    def export_replay_rules(self, **_: Any) -> list[dict[str, Any]]:
        return []


def test_c10_continuation_settles_deltas_not_session_totals_again(tmp_path: Path) -> None:
    import core.launcher as LA
    from core.config import ModelRef
    from core.gateway import run_episode

    ws = tmp_path / "ws"
    ws.mkdir()
    counter = tmp_path / "episodes.txt"
    fake_bin = tmp_path / "opencode"
    # One provider request per episode; its own step telemetry reports tokens but no cost.
    fake_bin.write_text(f"#!{sys.executable}\nimport json\nopen({str(counter)!r}, 'a').write('x\\n')\n"
                        "print(json.dumps({'type': 'step_finish', 'part': {'tokens': {'input': 100, 'output': 1}}}))\n")
    fake_bin.chmod(0o755)
    svc = SimpleNamespace(opencode_bin=fake_bin, url="http://fake", password=None, workspace_dir=ws.resolve(), step_cap=8,
                          capture_dir=tmp_path / "caps", _service_env=lambda: {"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    client = _CumulativeClient(ws.resolve(), counter)
    ledger = BudgetLedger(CAP)
    model = ModelRef.parse("evoh-mock/mock-model")
    main = run_episode(service=svc, client=client, run_id="r1", message="fix it", output_dir=tmp_path / "run" / "episode",
                       model=model, timeout_s=60, ledger=ledger, task_id="t1", working_dir=ws, poll_interval_s=0.2)
    assert (main.cost_usd, main.requests) == (0.10, 1)
    # A C10 policy the run never satisfies: exactly one continuation in the same session.
    me = SimpleNamespace(c10_enabled=True, task_kind="maven", task=SimpleNamespace(maven_module="gson"), model=model,
                         ledger=ledger, replayed=False, thinking=True)
    policy = {"required_checks": [{"kind": "compile"}], "max_continuations": 1}
    frozen = LA.JavaOpencodeLauncher._frozen_c10_policy(me, Install(staging_dir=ws, fingerprint="fp",
                                                                    tree={LA.C10_TREE_PATH: json.dumps(policy)}))
    rec, merged = LA.JavaOpencodeLauncher._c10_lifecycle(me, frozen, service=svc, client=client, ep=main, ws_dir=ws.resolve(),
                                                         run_id="r1", run_dir=tmp_path / "run", task_ref="t1", wall_s=60.0,
                                                         round_index=None)
    assert rec["continuations_used"] == 1
    # The review's numbers: session $0.10 then $0.25 in total; before the fix the merged view said $0.35 and 3 requests.
    assert merged.cost_usd == pytest.approx(0.25) and merged.requests == 2 and merged.output_tokens == 90
    eps = [r for r in ledger.records() if r["role"] == "executor"]
    assert [r["copilot_cost_usd"] for r in eps] == [pytest.approx(0.10), pytest.approx(0.15)]
    assert [r["actual"]["requests"] for r in eps] == [1, 1] and [r["output_tokens"] for r in eps] == [40, 50]
    # Each episode records its streaming log, so a crash mid-episode is charged what the log already reported.
    assert all(str(r["progress_log"]).endswith("/stdout.jsonl") and Path(r["progress_log"]).is_file() for r in eps)
    assert SpendGuard(ledger, cap_usd=5.0, margin_usd=0.0).spent() == pytest.approx(0.25)
    assert merged.usage_cumulative["session_cost"] == 0.25 and merged.usage_cumulative["capture_sequence"] == 4


# --------------------------------------------------------------------------------------------------
# Commit-time / harness-side model calls consult the spend guard before anything is dispatched
# --------------------------------------------------------------------------------------------------


def test_gateway_and_role_model_calls_consult_the_guard_before_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.gateway as gw
    from core.config import ModelRef
    from core.gateway import GatewayClient
    from core.role_model import role_model_fn

    ledger = BudgetLedger(CAP)
    _call(ledger, cost=4.0)
    guard = SpendGuard(ledger, cap_usd=4.5, margin_usd=1.0)
    client = GatewayClient("http://127.0.0.1:1", ledger=ledger)  # nothing listens: any RPC would fail differently
    client.before_call = guard
    with pytest.raises(SpendCapReached):
        client.generate_exact(role="consolidator", model=ModelRef.parse("evoh-mock/mock-model"), system=["s"],
                              messages=[{"role": "user", "text": "u"}], purpose="block-commit")
    assert len(ledger.records()) == 1 and guard.events[-1]["label"] == "consolidator:block-commit"

    def no_service(**_: Any) -> Any:
        raise AssertionError("a refused call must not start a role service")

    monkeypatch.setattr(gw, "OpenCodeGatewayService", no_service)
    fn = role_model_fn(ModelRef.parse("evoh-mock/mock-model"), "test_writer", ledger=ledger, task_id="t9", before_call=guard)
    with pytest.raises(SpendCapReached):
        fn("system", "user")


# --------------------------------------------------------------------------------------------------
# Through real OpenCode + the mock provider: launcher envelope -> plugin -> sidecar -> provider
# --------------------------------------------------------------------------------------------------


@SLOW
@needs_bwrap
def test_envelope_through_real_opencode_plugin_and_sidecar(tmp_path: Path) -> None:
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.launcher import JavaOpencodeLauncher as JL
    from core.mock_provider import MockProvider, ScriptedResponder, Step

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("opencode v2.4.4 or the evoh venv is missing")
    root = tmp_path / "oc"
    ws = _deliver(Q._workspace(root))
    j = tmp_path / "stream" / "ledger.jsonl"
    ledger = BudgetLedger(CAP, journal_path=j)
    opts = {"features": True, "evohCommand": str(Q.EVOH_CMD), "dataRoot": str(root / "data"), "secretPath": str(root / "secret"),
            "profile": "evoh-views+programs", "arm": "hybrid", "capture": False, "persist": True,
            "program_sub_model": f"{Q.MODEL.provider_id}/{Q.MODEL.model_id}"}
    me = _launcher_self(ledger, SubcallBudget(program_sub_calls=3, program_cap_usd=0.5))
    env = JL._reserve_subcall_envelope(me, opts, Install(staging_dir=ws, fingerprint="fp", tree=_tree()), task_ref="task-1",
                                       run_id="r1", round_index=0, wall_s=600.0, run_dir=tmp_path)
    rid = env["forced"]["reservation_id"]
    reserved_at = ledger.records()[0]["created_at"]
    args = {"name": "locate_entry_points", "args": {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}}
    steps = [Step("tool", tool="evoh_program", args=args), Step("tool", tool="evoh_program", args=args), Step("text", "Done.")]
    with MockProvider(ScriptedResponder(steps, aux_text="OVERLOAD")) as mock:
        svc = Q._service(root, ws, mock, features={k: v for k, v in opts.items() if k not in ("features", "evohCommand", "dataRoot",
                                                                                                "secretPath")}
                         | {"subcall_envelope": env["forced"]})
        try:
            with svc as client:
                ep = Q._episode(svc, client, root / "ep", "Find the value() entry points.")
        finally:
            out = JL._settle_subcall_envelope(me, env, run_dir=tmp_path)
        subs = [r for r in mock.requests if not r["body"].get("tools")
                and "You classify how one Java method" in json.dumps(r["body"].get("messages"))]
    assert ep.stop_reason == "completed"
    # Exactly the envelope's 3 requests reached the provider, at the program's provider limit.
    assert len(subs) == 3 and all(r["body"].get("max_completion_tokens") == 2048 for r in subs)
    rows = read_subcalls(next((root / "data").glob(f"repos/*/{SUBCALLS_FILE}")), include_refused=True)
    done = [r for r in rows if r.get("phase") == "done"]
    refused = [r for r in rows if r.get("phase") == "refused"]
    assert len(done) == 3 and len(refused) >= 4 and {r["envelope_id"] for r in rows} == {rid}
    assert min(r["at"] for r in rows) > reserved_at  # the reservation preceded every dispatch
    assert all(r["model"] == f"{Q.MODEL.provider_id}/{Q.MODEL.model_id}" and r["cost_known"] for r in done)
    rec = next(r for r in ledger.records() if r["reservation_id"] == rid)
    assert out["state"] == "settled" and rec["state"] == "settled" and rec["actual"]["requests"] == 3
    assert rec["actual"]["max_output_tokens"] <= 3 * 2048 and rec["copilot_cost_usd"] == 0.0 and rec["unknown_cost_calls"] == 0
    sess = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())
    assert [c["refused_sub_calls"] for c in sess["program_calls"]] == [1, 4]
    assert all(c["sub_call_model"] == f"{Q.MODEL.provider_id}/{Q.MODEL.model_id}" for c in sess["program_calls"])
    ledger.close()
