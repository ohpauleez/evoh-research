"""Wave-2 integration tests: the pieces the main recursion and runner compose (zero spend, fast).

- Tier A7: the held task envelope is drawn from by child reservations (never double-booked).
- B-6: the launcher's kernel-side C10 lifecycle continues in the same session and ends in
  `accept` or `invalid_delivery`; continuation events are merged into the run's trajectory.
- Tier C: the JobBench adapter's retry on non-delivery, and the faithful launcher's limits.
- Arm contracts: surface mismatches are refused; the faithful arm refuses every adapted hook.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core import harness_tree as HT
from core import recursion_v2 as R
from core.c10_checks import DELIVERED_C10_REL
from core.gateway import EpisodeOutcome
from core.ledger import BudgetExceededError, BudgetLedger, ObservableUnits, ReservationState
from core.records import ExecutionIdentity
from core.substrate_v2 import Install, OpencodeV2Substrate, RunView

MVN_OK = "[INFO] Tests run: 9, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n"


def _units(req: int) -> ObservableUnits:
    return ObservableUnits(requests=req, max_output_tokens=req * 10, wall_seconds=float(req))


def test_task_envelope_is_held_and_children_draw_from_it_without_double_booking() -> None:
    led = BudgetLedger(_units(120))
    env = led.reserve(_units(100), role="task_envelope", purpose="task_max_path:t1", task_id="t1")
    # Without drawing, 100 (envelope) + 50 would exceed the cap of 120.
    c1 = led.reserve(_units(50), role="executor", purpose="episode:a", task_id="t1", run_id="a")
    assert c1.envelope_id == env.reservation_id and c1.drawn == _units(50)
    assert env.reserved.requests == 50
    c2 = led.reserve(_units(50), role="executor", purpose="episode:b", task_id="t1", run_id="b")
    assert env.reserved.requests == 0 and c2.drawn.requests == 50
    # The envelope is exhausted: further work must fit the remaining cap on its own.
    led.reserve(_units(20), role="executor", purpose="episode:c", task_id="t1", run_id="c")
    with pytest.raises(BudgetExceededError):
        led.reserve(_units(1), role="executor", purpose="episode:d", task_id="t1", run_id="d")
    # Another task never draws from t1's envelope.
    led2 = BudgetLedger(_units(120))
    led2.reserve(_units(100), role="task_envelope", purpose="task_max_path:t1", task_id="t1")
    with pytest.raises(BudgetExceededError):
        led2.reserve(_units(50), role="executor", purpose="episode:x", task_id="t2", run_id="x")
    # Releasing the envelope frees what it still holds; settled children keep their actuals.
    led3 = BudgetLedger(_units(120))
    e3 = led3.reserve(_units(100), role="task_envelope", purpose="task_max_path:t1", task_id="t1")
    k = led3.reserve(_units(30), role="executor", purpose="episode:k", task_id="t1", run_id="k")
    led3.dispatch(k.reservation_id)
    led3.finish(k.reservation_id, outcome=ReservationState.SETTLED, actual=_units(10))
    led3.release(e3.reservation_id)
    assert led3.summary()["committed"]["requests"] == 10
    rec = next(r for r in led3.records() if r["run_id"] == "k")
    assert rec["envelope_id"] == e3.reservation_id and rec["drawn"]["requests"] == 30


def _tool(cmd: str, output: str = "", *, workdir: str) -> dict[str, Any]:
    return {"type": "tool_use", "part": {"tool": "bash", "callID": f"c-{abs(hash((cmd, output)))}", "state": {
        "status": "completed", "input": {"command": cmd, "workdir": workdir}, "output": output, "metadata": {"exit": 0}}}}


def _edit(path: str) -> dict[str, Any]:
    return {"type": "tool_use", "part": {"tool": "edit", "callID": f"e-{abs(hash(path))}", "state": {
        "status": "completed", "input": {"filePath": path, "oldString": "a", "newString": "b"}, "output": "", "metadata": {}}}}


def _episode(out: Path, run_id: str, events: list[dict[str, Any]], *, session: str = "ses_main") -> EpisodeOutcome:
    out.mkdir(parents=True, exist_ok=True)
    stdout = out / "stdout.jsonl"
    stdout.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (out / "stderr.txt").write_text("", encoding="utf-8")
    return EpisodeOutcome(
        run_id=run_id, session_id=session, agent="build", exit_code=0, stop_reason="completed", wall_seconds=1.0,
        stdout_jsonl=stdout, stderr_txt=out / "stderr.txt", projection=None, projection_error=None, requests=2,
        cost_usd=0.01,
    )


def _c10_self(ws: Path, policy: dict[str, Any] | None) -> tuple[SimpleNamespace, Any]:
    """A launcher stand-in plus the policy frozen from its tree BEFORE the run (as `_execute_once` does).

    The delivered copy is also written into the workspace, where the executor could change it."""
    import core.launcher as LA

    fake = SimpleNamespace(
        c10_enabled=True, task_kind="maven", task=SimpleNamespace(maven_module="gson"), model=SimpleNamespace(),
        ledger=None, replayed=True, thinking=True,
    )
    tree = {LA.C10_TREE_PATH: json.dumps(policy)} if policy is not None else {}
    frozen = LA.JavaOpencodeLauncher._frozen_c10_policy(fake, Install(staging_dir=ws, fingerprint="fp", tree=tree))
    if policy is not None:
        (ws / DELIVERED_C10_REL).parent.mkdir(parents=True, exist_ok=True)
        (ws / DELIVERED_C10_REL).write_text(json.dumps(policy), encoding="utf-8")
    return fake, frozen


def test_launcher_c10_lifecycle_continues_in_the_same_session_then_accepts(tmp_path: Path, monkeypatch) -> None:
    import core.launcher as LA

    ws = tmp_path / "ws"
    root = str(ws)
    fake_self, frozen = _c10_self(ws, {"required_checks": [{"kind": "module_tests"}], "max_continuations": 1})
    main = _episode(tmp_path / "run" / "episode", "r1", [_edit(f"{root}/gson/A.java")])
    sent: list[dict[str, Any]] = []

    def fake_run_episode(**kw: Any) -> EpisodeOutcome:
        sent.append(kw)
        return _episode(kw["output_dir"], kw["run_id"], [_tool("mvn -o -q -pl gson test", MVN_OK, workdir=root)],
                        session=kw["session_id"])

    monkeypatch.setattr(LA, "run_episode", fake_run_episode)
    # The executor rewrites the delivered policy to require nothing: the frozen policy still applies.
    (ws / DELIVERED_C10_REL).write_text(json.dumps({"required_checks": [], "max_continuations": 0}), encoding="utf-8")
    rec, merged = LA.JavaOpencodeLauncher._c10_lifecycle(
        fake_self, frozen, service=None, client=None, ep=main, ws_dir=ws, run_id="r1", run_dir=tmp_path / "run",
        task_ref="t1", wall_s=60.0, round_index=2,
    )
    assert [d["decision"] for d in rec["decisions"]] == ["continue", "accept"]
    assert rec["decision"] == "accept" and rec["continuations_used"] == 1 and not rec["invalid_delivery"]
    assert len(sent) == 1 and sent[0]["session_id"] == "ses_main" and sent[0]["round_index"] == 2
    assert "bounded revision 1 of 1" in sent[0]["message"]
    # Continuation events are appended to the main trajectory; usage is summed.
    body = Path(merged.stdout_jsonl).read_text(encoding="utf-8")
    assert "mvn -o -q -pl gson test" in body and merged.requests == 4 and merged.cost_usd == pytest.approx(0.02)
    assert json.loads((tmp_path / "run" / "c10.json").read_text())["decision"] == "accept"


def test_c10_ignores_non_tool_rows_of_a_real_opencode_stream(tmp_path: Path) -> None:
    """`opencode run --format json` interleaves step_start, text, reasoning and step_finish rows with
    `tool_use` rows; only `tool_use` rows (part type `tool`) are tool calls. Found by the e2e stream."""
    from core.c10_checks import C10Policy, RequiredCheck, evaluate_finish_from_trace, normalize_tool_events

    root = str(tmp_path / "ws")
    def row(kind: str, part_type: str, **part: Any) -> dict[str, Any]:
        return {"type": kind, "sessionID": "ses_1", "part": {"id": f"prt_{kind}_{len(part)}", "type": part_type, **part}}

    tool = _tool("mvn -o -q -pl gson test-compile", "", workdir=root)
    tool["part"]["type"] = "tool"
    stream = [row("step_start", "step-start"), row("reasoning", "reasoning", text="thinking"), row("text", "text", text="ok"),
              tool, row("step_finish", "step-finish", reason="stop")]
    assert [r["tool"] for r in normalize_tool_events(stream)] == ["bash"]
    d = evaluate_finish_from_trace(stream, C10Policy((RequiredCheck("compile"),), 1), task_kind="maven", recorded_root=root, module="gson")
    assert d.decision == "accept" and d.pending_tools == 0


def test_launcher_c10_lifecycle_ends_in_invalid_delivery_and_is_off_without_a_policy(tmp_path: Path, monkeypatch) -> None:
    import core.launcher as LA

    ws = tmp_path / "ws"
    root = str(ws)
    fake_self, frozen = _c10_self(ws, {"required_checks": [{"kind": "compile"}], "max_continuations": 1})
    main = _episode(tmp_path / "run" / "episode", "r1", [_edit(f"{root}/gson/A.java")])
    calls: list[str] = []

    def never_checks(**kw: Any) -> EpisodeOutcome:
        calls.append(kw["run_id"])
        return _episode(kw["output_dir"], kw["run_id"], [_edit(f"{root}/gson/B.java")], session=kw["session_id"])

    monkeypatch.setattr(LA, "run_episode", never_checks)
    # The executor deletes the delivered policy: the frozen one still governs the lifecycle.
    (ws / DELIVERED_C10_REL).unlink()
    rec, _ = LA.JavaOpencodeLauncher._c10_lifecycle(
        fake_self, frozen, service=None, client=None, ep=main, ws_dir=ws, run_id="r1", run_dir=tmp_path / "run",
        task_ref="t1", wall_s=60.0, round_index=None,
    )
    assert calls == ["r1-c10-1"]  # bounded: exactly max_continuations continuation prompts
    assert rec["decision"] == "invalid_delivery" and rec["invalid_delivery"] and rec["incomplete_flag"]

    # No delivered policy (faithful arm, H0): nothing happens.
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    off_self, off_frozen = _c10_self(ws2, None)
    # A policy the executor wrote into the workspace is never read: no tree policy, no C10.
    (ws2 / DELIVERED_C10_REL).parent.mkdir(parents=True, exist_ok=True)
    (ws2 / DELIVERED_C10_REL).write_text(json.dumps({"required_checks": [{"kind": "compile"}]}), encoding="utf-8")
    rec2, ep2 = LA.JavaOpencodeLauncher._c10_lifecycle(
        off_self, off_frozen, service=None, client=None, ep=main, ws_dir=ws2, run_id="r2", run_dir=tmp_path / "run2",
        task_ref="t1", wall_s=60.0, round_index=None,
    )
    assert rec2 == {} and ep2 is main
    # An invalid policy (arbitrary command) is reported, never run.
    bad_self, bad_frozen = _c10_self(ws2, {"required_checks": [{"kind": "module_tests", "command": "rm -rf /"}]})
    rec3, _ = LA.JavaOpencodeLauncher._c10_lifecycle(
        bad_self, bad_frozen, service=None, client=None, ep=main, ws_dir=ws2, run_id="r3", run_dir=tmp_path / "run3",
        task_ref="t1", wall_s=60.0, round_index=None,
    )
    assert rec3["policy"] is None and any("arbitrary" in e for e in rec3["errors"])


def test_launcher_retries_on_non_delivery_keeping_earlier_attempts(tmp_path: Path, monkeypatch) -> None:
    import core.launcher as LA

    seen: list[int] = []

    def once(self: Any, task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int, *, round_index=None) -> RunView:
        n = len(seen) + 1
        seen.append(n)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "marker.txt").write_text(str(n), encoding="utf-8")
        return RunView(label=run_id, run_id=run_id, run_dir=run_dir, ok=True, delivered=n >= 2, harness_fingerprint="fp",
                       round_index=round_index)

    monkeypatch.setattr(LA.JavaOpencodeLauncher, "_execute_once", once)
    launcher = SimpleNamespace(max_attempts_on_non_delivery=2, _execute_once=lambda *a, **k: once(None, *a, **k))
    rv = LA.JavaOpencodeLauncher.__call__(launcher, "t1", Install(tmp_path, "fp", {}), "r1", tmp_path / "run", 60, round_index=3)
    assert rv.delivered and rv.attempts == 2 and rv.round_index == 3 and seen == [1, 2]
    assert (tmp_path / "run" / "_attempt1" / "marker.txt").read_text() == "1"
    assert (tmp_path / "run" / "marker.txt").read_text() == "2"

    seen.clear()
    launcher1 = SimpleNamespace(max_attempts_on_non_delivery=1, _execute_once=lambda *a, **k: once(None, *a, **k))
    rv1 = LA.JavaOpencodeLauncher.__call__(launcher1, "t1", Install(tmp_path, "fp", {}), "r2", tmp_path / "run2", 60)
    assert not rv1.delivered and rv1.attempts == 1 and seen == [1]


def test_faithful_launcher_uses_the_named_adapter_limits(tmp_path: Path) -> None:
    from core.launcher import JavaOpencodeLauncher

    task = SimpleNamespace(task_id="t", maven_module=None)
    base = JavaOpencodeLauncher(
        task=task, task_brief="b", model=SimpleNamespace(), ledger=None, toolchain=SimpleNamespace(),
        c10_enabled=True, executor_settings_fn=lambda d, i: {"profile": "x"}, step_cap=128, wall_timeout_s=1500,
    )
    f = base.for_code_faithful_arm(R.JOBBENCH_ADAPTER_LIMITS)
    assert (f.step_cap, f.wall_timeout_s, f.max_attempts_on_non_delivery) == (1000, 2400, 2)
    assert not f.c10_enabled and f.executor_settings_fn is None and f.allow_subagents
    assert f.signals_by_run is base.signals_by_run and f.hidden_signals_by_run is base.hidden_signals_by_run


def _ident() -> ExecutionIdentity:
    return ExecutionIdentity(
        opencode_version="v2.4.4", opencode_binary_sha256="b", plugin_pins={}, role_map={}, scaffolding_sha256="s",
        compaction_background=False, step_cap=128, wall_timeout_s=1500, store_snapshot_id="snap",
        assessment_protocol_version="v2", env_hashes={}, task_start_state_id="fp",
    )


def test_adapted_arm_surface_follows_the_substrate_and_mismatches_are_refused(tmp_path: Path) -> None:
    sub = OpencodeV2Substrate(launcher=lambda *a, **k: None, staging_root=tmp_path / "s", surface=HT.OPENCODE_V2_SURFACE)
    assert R._arm_surface(sub, None) is HT.OPENCODE_V2_SURFACE
    with pytest.raises(ValueError, match="substrate surface"):
        R._arm_surface(sub, HT.EVOH_B_SURFACE)
    main = OpencodeV2Substrate(launcher=lambda *a, **k: None, staging_root=tmp_path / "m", surface=HT.EVOH_B_SURFACE)
    assert R._arm_surface(main, None) is HT.EVOH_B_SURFACE
    with pytest.raises(ValueError, match="substrate surface"):
        R.run_adapted_parallel(
            task_id="t", task_brief="b", base_tree={}, substrate=sub, proposer=None, work_dir=tmp_path / "w",
            execution_identity=_ident(), surface=HT.EVOH_B_SURFACE,
        )


@pytest.mark.parametrize("hook", ["analyze", "lessons", "allocate", "fitness", "views", "reflection_evidence", "width"])
def test_faithful_arm_refuses_every_adapted_hook(tmp_path: Path, hook: str) -> None:
    hooks = R.RecursionHooks(**{hook: (lambda *a, **k: None)})
    with pytest.raises(ValueError, match="adapted hooks"):
        R.assert_code_faithful_config(base_tree={}, hooks=hooks)
    with pytest.raises(ValueError, match="H0"):
        R.assert_code_faithful_config(base_tree={"guardrails.md": "x"})
    with pytest.raises(ValueError, match="mechanism"):
        R.assert_code_faithful_config(base_tree={}, mechanisms={"c10_required_checks": True})


def test_agg_k2_with_refinement_keeps_every_candidate_identity_and_artifact(tmp_path: Path) -> None:
    """Finding 7: refinement labels are namespaced (`r<t>inv`, `r<t>dom`, `r<t>c`), so the agg population
    (`inv1..inv2`, `dom1..dom2`) is never overwritten; B3's executed continuation decision is honoured."""
    from core.improver_adapter import ProposerReply

    class Proposer:
        def call(self, mission: str, context_dir: Path | None, label: str, *, role: str = "improver_author",
                 harvest: str | None = None, timeout: int = 3600, task_id: str = "adhoc", round_index: int | None = None,
                 read_only_workspace: bool = False) -> ProposerReply:
            if role == "selector" or "```choice" in mission:
                return ProposerReply(label=label, text="<why>A</why>\n```choice\nA\n```", ok=True, replayed=True)
            hdir = Path(context_dir) / "harness"
            hdir.mkdir(parents=True, exist_ok=True)
            (hdir / "guardrails.md").write_text(f"- rule written by {label}\n", encoding="utf-8")
            return ProposerReply(label=label, text=f"<notes>{label}</notes>", ok=True, replayed=True, harvested_dir=hdir)

    def launch(task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int) -> RunView:
        run_dir.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"run": run_id, "tree": install.tree}, sort_keys=True)
        (run_dir / "deliverable.diff").write_text(body, encoding="utf-8")
        traj = run_dir / "trajectory.md"
        traj.write_text(f"# {run_id}\n<ev:{run_id}:1:aa> ACTION edit A.java\n", encoding="utf-8")
        return RunView(label=run_id, run_id=run_id, run_dir=run_dir, ok=True, delivered=True, harness_fingerprint=install.fingerprint,
                       deliverable_text=body, t0_mandatory_passed=True, start_source_fingerprint="fp", trajectory_path=traj)

    sub = OpencodeV2Substrate(launcher=launch, staging_root=tmp_path / "staging", surface=HT.EVOH_B_SURFACE)
    decisions: list[bool] = []

    def allocate(next_round: int, outcome: Any) -> R.AllocatorDecision:
        decisions.append(next_round == 2)  # continue into round 2 only, then stop
        return R.AllocatorDecision(boundary_round=next_round - 1, continue_=next_round == 2, policy="test", detail={})

    out = R.run_adapted_parallel(
        task_id="t1", task_brief="Fix it.", k=2, base_runs=1, base_tree={}, substrate=sub, proposer=Proposer(),
        work_dir=tmp_path / "h2", execution_identity=_ident(), hooks=R.RecursionHooks(allocate=allocate),
        max_refine_rounds=2, reflect=False, rollout_workers=1, propose_workers=1,
    )
    labels = out.rollout_labels
    assert len(labels) == len(set(labels)) == 1 + 3 * 2 + 3  # b + 3k + one refinement round (B3 stopped round 3)
    assert {"inv1", "dom1", "inv2", "dom2", "agg1", "agg2", "r2inv", "r2dom", "r2c"} <= set(labels)
    assert decisions == [True, False] and out.rounds == 2
    for lbl in ("inv2", "dom2"):
        rv = out.rollouts[lbl]
        assert json.loads((rv.run_dir / "deliverable.diff").read_text())["run"] == rv.run_id
        assert f"written by t1.{lbl}" in out.trees[lbl]["guardrails.md"] or f"{lbl}" in out.trees[lbl]["guardrails.md"]
        assert json.loads((rv.run_dir / "deliverable.diff").read_text())["tree"] == out.trees[lbl]
    assert out.rollouts["inv2"].run_dir != out.rollouts["r2inv"].run_dir
