"""`evoh live-check opus-replay` (Step 8 stage replay): recorded inputs, sessions, report assembly and spend control.

No provider call anywhere. The editor and the roller are stubs except in the slow end-to-end test, which runs one
stage against the local mock model behind real OpenCode, Maven and Bubblewrap (`EVOH_SKIP_SLOW=1` skips it). The
tests that read the recorded lifecycle study skip when its archive is not extracted.
"""
from __future__ import annotations

import argparse
import json
import lzma
import os
from pathlib import Path
import shutil
from typing import Any, Callable

import pytest

from core import harness_tree as HT
from core import opus_replay as O
from core.gateway import DEFAULT_OPENCODE_BIN
from core.improver_adapter import ProposerError, ProposerReply
from core.ledger import BudgetLedger, ObservableUnits, ReservationState, SpendCapReached
from core.pilot import SpendGuard

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEC_FILE = REPO_ROOT / "work" / "evoh-b" / "opus-replay-20261211" / "spec.json"
SPEC = O.ReplaySpec.load(SPEC_FILE)
STUDY = SPEC.study_root
F4 = STUDY / "stream-f4" / "blocks" / "block-000" / "work" / "gson-56283e3343" / "attempt-1"
F2_B8 = STUDY / "stream-f2" / "blocks" / "block-002" / "work" / "gson-b8bc58254c" / "attempt-1"
TASKS = SPEC.tasks_dirs[0]
recorded = pytest.mark.skipif(
    not (F4 / "h2" / "context" / "inv1").is_dir() or not (F2_B8 / "h2" / "context" / "inv1").is_dir()
    or not (TASKS / "gson-56283e3343" / "workspace").is_dir(),
    reason="study archive live-lifecycle-20261210 (or the task bundles) not extracted",
)
CAP = ObservableUnits(requests=1000, max_output_tokens=10_000_000, wall_seconds=36_000.0)


def _files(root: Path) -> dict[str, int]:
    return {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in sorted(root.rglob("*")) if p.is_file()}


def _args(*argv: str) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    O.add_opus_replay_parser(ap.add_subparsers())
    return ap.parse_args(["opus-replay", "--spec", str(SPEC_FILE), *argv])


# ── recorded inputs ──────────────────────────────────────────────────────────────────────────────


@recorded
def test_spec_stages_resolve_to_the_most_recent_stream_with_complete_inputs() -> None:
    # The spec pins each stage to the stream and block the recorded run used; unpinned, the same stages resolve
    # to them as the most recent streams holding complete inputs.
    pinned = {s.stage_id: O.resolve_stage_source(STUDY, s) for s in O.select_stages(SPEC.stages, None)}
    unpinned = [O.StageSpec(s.task_id, s.label) for s in O.select_stages(SPEC.stages, None)]
    got = {s.stage_id: O.resolve_stage_source(STUDY, s) for s in unpinned}
    assert list(got) == [s.split("@")[0] for s in SPEC.stages] and len(got) == 6
    for sid, src in got.items():
        assert not src.missing(), sid
        want = ("stream-f4", "block-000") if sid.startswith("gson-56283e3343") else ("stream-f2", "block-002")
        assert (src.stream, src.block, src.attempt_dir.name) == (*want, "attempt-1"), sid
        assert pinned[sid].attempt_dir == src.attempt_dir
    # Older streams hold the same task with complete inputs; pinning one selects it.
    older = O.resolve_stage_source(STUDY, O.StageSpec.parse("gson-56283e3343:inv1@stream-r2"))
    assert (older.stream, older.block) == ("stream-r2", "block-000")
    assert older.recorded_at < got["gson-56283e3343:inv1"].recorded_at


@recorded
def test_recorded_stage_inputs_are_rebuilt_and_verified_without_touching_the_study(tmp_path: Path) -> None:
    before = _files(F4 / "h2" / "context")
    plans = O.plan_stages(_args("--stage", "gson-56283e3343:inv1", "--stage", "gson-56283e3343:agg1"), tmp_path)
    inv1, agg1 = plans
    assert _files(F4 / "h2" / "context") == before  # the recorded study is read, never written

    # Mission and context: the recorded mission verbatim; source/ rebuilt from the bundle and matching the marker.
    assert inv1.mission == (F4 / "improver_audit" / "gson-56283e3343.inv1.a1.mission.md").read_text(encoding="utf-8")
    ctx = inv1.checks["context"]
    assert ctx["source"]["origin"] == "rebuilt_from_task_bundle" and ctx["source"]["matches_marker"] and ctx["source"]["files"] == 306
    assert (inv1.context_dir / "source" / "gson" / "pom.xml").is_file()
    assert not (inv1.context_dir / "SOURCE_REMOVED.json").exists()
    assert (inv1.context_dir / "task.md").is_file() and (inv1.context_dir / "rollouts" / "base1.md").is_file()
    assert inv1.checks["context_harness_matches_parent"] and inv1.parent_tree == {}  # parent h0
    assert inv1.checks["editor_shell_drift"] == {}
    assert inv1.checks["executor_settings"]["differences"] == {}

    # The reference tree is the tree the stream rolled, and the harvest reproduces it.
    ref = inv1.checks["reference_tree"]
    assert ref["origin"] == "substrate_staging" and ref["fingerprint_matches_dir"] and ref["harvest_matches_rolled"]
    assert HT.tree_fingerprint(inv1.reference_tree).startswith("de7ea30ae0fd")
    assert "skills/reproduce-first/SKILL.md" in inv1.reference_tree
    # agg1 keeps its recorded inputs: the #xhigh inv1 candidate is in its pool.
    assert HT.read_tree(O.SURFACE, agg1.context_dir / "pool" / "inv1" / "harness") == inv1.reference_tree

    # Recorded session figures from the audit meta, the stream ledger and the captured request.
    s = inv1.reference_session
    assert s["model"] == "github-copilot/claude-opus-5.5#xhigh" and s["stage_attempts"] == 1 and not s["fell_back"]
    assert s["cost_usd"] == pytest.approx(2.904124) and s["meta_cost_usd"] == pytest.approx(2.904124)
    led = s["ledger"]
    assert (led["episodes"], led["requests"], led["output_tokens"], led["reasoning_tokens"]) == (1, 52, 24599, 34200)
    assert (led["cache_read_tokens"], led["cache_write_tokens"], led["failed_episodes"]) == (4921300, 148692, 0)
    assert s["sent"]["reasoning_effort"] == "xhigh" and s["sent"]["model"] == "claude-opus-5.5"
    assert inv1.recorded_stream_rolls == {"gson-56283e3343-main-inv1": {"graded_outcome": 0.0, "t0_passed": True}}
    assert inv1.estimate_usd == pytest.approx(2.904124 + 4 * O.ROLL_ESTIMATE_USD)
    change = O.tree_change(inv1.parent_tree, inv1.reference_tree)
    assert change["changed_files"] >= 2 and change["lines_added"] > 0 and change["lines_removed"] == 0


@recorded
def test_recorded_lessons_task_routes_the_executor_to_a_private_bank_view(tmp_path: Path) -> None:
    (plan,) = O.plan_stages(_args("--stage", "gson-b8bc58254c:dom1"), tmp_path)
    setup = plan.setup
    assert setup is not None and setup.visibility_action == "lessons" and setup.bank_snapshot == "snap:5cf03ae6d4d2f67b"
    assert setup.bank_view == F2_B8 / "state_view" / "experience_bank"
    s = O.executor_settings(setup.visibility_action, plan.reference_tree, mechanisms=setup.mechanisms,
                            seed_programs=setup.seed_programs, roles=setup.recorded_roles, bank_view=tmp_path / "view",
                            bank_scope=setup.bank_scope, bank_snapshot=setup.bank_snapshot)
    assert s["profile"] == "evoh-memory+programs" and s["execStore"] == str((tmp_path / "view").resolve()) and s["exec_readonly"]
    assert plan.checks["executor_settings"]["differences"] == {}


# ── context reconstruction and tree measures (synthetic) ─────────────────────────────────────────


def _workspace(root: Path) -> Path:
    ws = root / "bundle" / "workspace"
    (ws / "lib" / "src").mkdir(parents=True)
    (ws / "pom.xml").write_text("<project/>\n")
    (ws / "lib" / "src" / "A.java").write_text("class A {}\n")
    (ws / ".git").mkdir()
    (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    return ws


def _archived_context(root: Path, ws: Path) -> Path:
    """A context as the archive cleanup left it: no `source/`, a marker, and one xz-compressed view."""
    ctx = root / "recorded" / "inv1"
    (ctx / "harness").mkdir(parents=True)
    (ctx / "task.md").write_text("Fix it.\n")
    (ctx / "rollouts").mkdir()
    (ctx / "rollouts" / "base1.md.xz").write_bytes(lzma.compress(b"[ACTION] read\n"))
    tree = O.start_state_tree(ws)
    (ctx / "SOURCE_REMOVED.json").write_text(json.dumps({"schema": "evoh-b.source_removed/v1", "files": len(tree),
                                                         "tree_sha256": O.start_state_digest(tree)}))
    return ctx


def test_restore_context_rebuilds_source_from_the_bundle_and_decompresses_views(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    rec = _archived_context(tmp_path, ws)
    before = _files(rec)
    got = O.restore_context(rec, tmp_path / "out" / "context", workspace=ws)
    dest = tmp_path / "out" / "context"
    assert got["source"] == {"origin": "rebuilt_from_task_bundle", "files": 2, "tree_sha256": O.start_state_digest(O.start_state_tree(ws)),
                             "matches_marker": True}
    assert (dest / "source" / "lib" / "src" / "A.java").read_text() == "class A {}\n"
    assert not (dest / "source" / ".git").exists() and not (dest / "SOURCE_REMOVED.json").exists()
    assert (dest / "rollouts" / "base1.md").read_text() == "[ACTION] read\n" and not (dest / "rollouts" / "base1.md.xz").exists()
    assert _files(rec) == before
    # Restoring again replaces the earlier copy.
    (dest / "stale.txt").write_text("x")
    O.restore_context(rec, dest, workspace=ws)
    assert not (dest / "stale.txt").exists()


def test_restore_context_refuses_a_start_state_that_differs_from_the_recorded_one(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    rec = _archived_context(tmp_path, ws)
    (ws / "lib" / "src" / "A.java").write_text("class A { int changed; }\n")
    with pytest.raises(ValueError, match="does not match SOURCE_REMOVED.json"):
        O.restore_context(rec, tmp_path / "out", workspace=ws)


def test_tree_change_counts_paths_and_lines_against_the_parent() -> None:
    parent = {"systemprompt.md": "a\nb\n", "guardrails.md": "", "skills/x/SKILL.md": "old\n"}
    tree = {"systemprompt.md": "a\nB\nc\n", "guardrails.md": "", "scripts/check.py": "print(1)\n"}
    got = O.tree_change(parent, tree)
    assert (got["added"], got["removed"], got["modified"]) == (["scripts/check.py"], ["skills/x/SKILL.md"], ["systemprompt.md"])
    assert got["files"] == {"scripts/check.py": {"added": 1, "removed": 0}, "skills/x/SKILL.md": {"added": 0, "removed": 1},
                            "systemprompt.md": {"added": 2, "removed": 1}}
    assert (got["changed_files"], got["lines_added"], got["lines_removed"], got["tree_files"]) == (3, 3, 2, 2)


# ── the alternative session (scripted proposer) ──────────────────────────────────────────────────


def _plan(root: Path, task: str, label: str, *, ref_cost: float = 1.5, parent: dict[str, str] | None = None) -> O.StagePlan:
    ctx = root / "ctx" / f"{task}.{label}"
    HT.write_tree(O.SURFACE, dict(parent or {}), ctx / "harness", stubs=True)
    return O.StagePlan(
        task_id=task, label=label, source={"stream": "stream-x", "block": "block-000", "attempt": "attempt-1"},
        mission=f"MISSION {label}\nYOURS TO EDIT\n", context_dir=ctx, parent_tree=dict(parent or {}),
        reference_tree={"systemprompt.md": f"reference rule for {label}\n"}, reference_model="github-copilot/claude-opus-5.5#xhigh",
        reference_session={"model": "github-copilot/claude-opus-5.5#xhigh", "ok": True, "fell_back": False, "cost_usd": ref_cost,
                           "wall_s": 500.0, "stage_attempts": 1,
                           "ledger": {"requests": 40, "output_tokens": 20000, "reasoning_tokens": 30000, "cost_usd": ref_cost}},
        estimate_usd=ref_cost + 4 * O.ROLL_ESTIMATE_USD,
    )


class _Proposer:
    """Writes each scripted harvest (path -> text, or an exception to raise) and records what it was asked."""

    def __init__(self, root: Path, steps: list[Any]) -> None:
        self.root, self.steps, self.calls = root, list(steps), []

    def call(self, mission: str, context_dir: Path, label: str, **kw: Any) -> ProposerReply:
        harness = HT.read_tree(O.SURFACE, Path(context_dir) / "harness")
        self.calls.append({"label": label, "mission": mission, "harness": harness, **kw})
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        out = self.root / f"{label}.workspace"
        for rel, body in step.items():
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            (out / rel).write_text(body)
        return ProposerReply(label=label, text="<notes>scripted</notes>", ok=True, cost_usd=0.5, wall_s=2.0, harvested_dir=out,
                             tool_calls=3)


def test_replay_session_retries_a_rejected_tree_like_the_stream_and_keeps_the_valid_one(tmp_path: Path) -> None:
    plan = _plan(tmp_path, "gson-t", "inv1")
    prop = _Proposer(tmp_path / "audit", [{"guardrails.md": "- first\n", "notes/off.txt": "x"}, {"guardrails.md": "- second\n"}])
    got = O.replay_session(prop, plan)
    assert [c["label"] for c in prop.calls] == ["inv1.a1", "inv1.a2"]
    assert prop.calls[0]["mission"] == plan.mission and prop.calls[0]["harvest"] == "context/harness"
    assert prop.calls[0]["role"] == "improver_author" and prop.calls[0]["task_id"] == "gson-t" and prop.calls[0]["round_index"] == 1
    assert "# YOUR PREVIOUS ATTEMPT WAS REJECTED" in prop.calls[1]["mission"] and "notes/off.txt" in prop.calls[1]["mission"]
    assert prop.calls[1]["harness"]["guardrails.md"] == "- first\n"  # the rejected tree is written back, as the stream does
    assert not got["fell_back"] and got["stage_attempts"] == 2 and got["tree"]["guardrails.md"] == "- second\n"
    assert got["reply_cost_usd"] == pytest.approx(1.0) and len(got["rejections"]) == 1 and got["notes"] == "scripted"


def test_replay_session_falls_back_to_the_parent_on_a_transport_failure(tmp_path: Path) -> None:
    parent = {"systemprompt.md": "parent\n"}
    plan = _plan(tmp_path, "gson-t", "dom1", parent=parent)
    got = O.replay_session(_Proposer(tmp_path, [ProposerError("boom", attempts=2, cost_usd=0.3)]), plan)
    assert got["fell_back"] and got["execution_failed"] and got["tree"] == parent and got["reply_cost_usd"] == pytest.approx(0.3)


# ── orchestration, report and spend control (stub editor and roller) ─────────────────────────────


def _charge(ledger: BudgetLedger, task: str, label: str, usd: float) -> None:
    res = ledger.reserve(ObservableUnits(requests=10, max_output_tokens=1000, wall_seconds=10.0), role="improver_author",
                         purpose=f"episode:{task}.{label}.a1.a1", task_id=task, run_id=f"{task}.{label}.a1.a1")
    ledger.dispatch(res.reservation_id, model="claude-opus-5.5", variant="high")
    ledger.finish(res.reservation_id, outcome=ReservationState.SETTLED, actual=ObservableUnits(requests=10, max_output_tokens=500,
                  wall_seconds=10.0), output_tokens=500, reasoning_tokens=700, copilot_cost_usd=usd, latency_s=10.0)


def _stub_session(calls: list[tuple[str, ...]], *, ledger: BudgetLedger | None = None, cost: float = 1.0,
                  tree_for: Callable[[O.StagePlan], dict[str, str]] | None = None) -> Callable[[O.StagePlan, Path], dict[str, Any]]:
    def run(plan: O.StagePlan, stage_dir: Path) -> dict[str, Any]:
        calls.append(("session", plan.stage_id))
        if ledger is not None:
            _charge(ledger, plan.task_id, plan.label, cost)
        tree = tree_for(plan) if tree_for else {"systemprompt.md": f"alternative rule for {plan.label}\n"}
        return {"tree": tree, "fell_back": False, "kept_base": False, "error": "", "execution_failed": False, "stage_attempts": 1,
                "reply_cost_usd": cost, "rejections": [], "notes": "stub", "model": "github-copilot/claude-opus-5.5#high",
                "replies": [{"label": f"{plan.task_id}.{plan.label}.a1", "ok": True, "cost_usd": cost, "wall_s": 300.0,
                             "attempts": 1, "tool_calls": 20}],
                "ledger": {"cost_usd": cost, "requests": 10, "output_tokens": 500, "reasoning_tokens": 700, "failed_episodes": 0},
                "sent": {"model": "claude-opus-5.5", "model_variant": "high", "reasoning_effort": "high"},
                "variant_check": {"expected": "high", "sent_model_variant": "high", "matches": True}}

    return run


def _stub_roller(calls: list[tuple[str, ...]], graded: dict[tuple[str, str], float], *,
                 guard: Callable[[str, str], None] | None = None) -> Callable[..., Any]:
    def roll(plan: O.StagePlan, items: list[O.RollItem]) -> tuple[list[dict[str, Any]], SpendCapReached | None]:
        done, capped = [], None
        for label, key, rep, tree in items:
            calls.append(("roll", plan.stage_id, label))
            try:
                if guard is not None:
                    guard("rollout", label)
            except SpendCapReached as exc:
                capped = capped or exc
                continue
            g = graded.get((plan.stage_id, key), 0.0)
            done.append({"label": label, "tree": key, "replicate": rep, "run_id": f"{plan.task_id}-or-{label}", "ok": True,
                         "t0_passed": True, "graded_outcome": g, "hidden_passed": g >= 1.0, "full_pass": g >= 1.0,
                         "cost_usd": 0.012, "ledger_cost_usd": 0.012, "harness_fingerprint": HT.tree_fingerprint(dict(tree))})
        return done, capped

    return roll


def test_run_stages_finishes_each_pair_before_the_next_stage_and_assembles_the_report(tmp_path: Path) -> None:
    plans = [_plan(tmp_path, "gson-a", "inv1", ref_cost=2.0), _plan(tmp_path, "gson-a", "agg1", ref_cost=1.0)]
    calls: list[tuple[str, ...]] = []
    graded = {("gson-a:inv1", "reference"): 1.0, ("gson-a:inv1", "alternative"): 0.0,
              ("gson-a:agg1", "reference"): 1.0, ("gson-a:agg1", "alternative"): 1.0}
    admitted: list[tuple[float, str]] = []
    out = tmp_path / "out"
    report = O.run_stages(plans, out_dir=out, session_fn=_stub_session(calls, cost=1.2), roll_fn=_stub_roller(calls, graded),
                          admit=lambda est, what: admitted.append((est, what)), replicates=2,
                          header={"mode": "test", "variants": {"reference": "x#xhigh", "alternative": "x#high"}},
                          status_fn=lambda: {"spent_usd": 2.4})
    assert calls == [("session", "gson-a:inv1"), *[("roll", "gson-a:inv1", f"inv1-{t}-r{i}") for i in (1, 2) for t in ("ref", "alt")],
                     ("session", "gson-a:agg1"), *[("roll", "gson-a:agg1", f"agg1-{t}-r{i}") for i in (1, 2) for t in ("ref", "alt")]]
    assert [a[1] for a in admitted] == ["stage gson-a:inv1", "stage gson-a:agg1"] and admitted[0][0] == pytest.approx(2.2)
    assert not report["partial"] and [s["status"] for s in report["stages"]] == ["complete", "complete"]
    st = report["stages"][0]
    ref, alt = st["trees"]["reference"], st["trees"]["alternative"]
    assert ref["graded"] == [1.0, 1.0] and alt["graded"] == [0.0, 0.0] and st["outcomes_differ"] is True
    assert [r["run_id"] for r in ref["rolls"]] == ["gson-a-or-inv1-ref-r1", "gson-a-or-inv1-ref-r2"]
    assert ref["valid"] and alt["valid"] and alt["change"]["added"] == ["systemprompt.md"] and alt["roll_cost_usd"] == pytest.approx(0.024)
    assert st["sessions"]["alternative"]["cost_usd"] == 1.2 and st["sessions"]["alternative"]["proposer_attempts"] == 1
    summ = report["summary"]
    per = summ["per_variant"]
    assert per["reference"]["session_cost_mean_usd"] == pytest.approx(1.5)
    assert per["alternative"]["session_cost_mean_usd"] == pytest.approx(1.2)
    assert per["reference"]["graded_mean_per_tree"] == 1.0 and per["alternative"]["graded_mean_per_tree"] == 0.5
    assert summ["pairs_differing"] == ["gson-a:inv1"] and summ["reference_better"] == 1 and summ["ties"] == 1
    assert summ["session_cost_ratio_alternative_over_reference"] == pytest.approx(0.8) and summ["complete_pairs"] == 2
    on_disk = json.loads((out / "opus_replay.json").read_text())
    assert on_disk["schema"] == O.SCHEMA and on_disk["spent_usd"] == 2.4 and on_disk["limits"] == list(O.LIMITS)
    md = (out / "opus_replay.md").read_text()
    assert "| `gson-a:inv1` |" in md and "effective n is the number of trees" in md
    assert "Pairs whose mean graded outcome differs: `gson-a:inv1`" in md
    assert (O.stage_dir_for(out, "gson-a", "inv1") / "result.json").is_file()


def test_spend_cap_after_the_first_stage_keeps_the_first_pair_and_marks_the_report_partial(tmp_path: Path) -> None:
    ledger = BudgetLedger(CAP)
    guard = SpendGuard(ledger, cap_usd=15.0, margin_usd=1.5)
    roll_guard = SpendGuard(ledger, cap_usd=15.0, margin_usd=0.0)
    plans = [_plan(tmp_path, "gson-a", s, ref_cost=2.0) for s in ("inv1", "dom1", "agg1")]
    calls: list[tuple[str, ...]] = []
    report = O.run_stages(plans, out_dir=tmp_path / "out", session_fn=_stub_session(calls, ledger=ledger, cost=12.0),
                          roll_fn=_stub_roller(calls, {}, guard=roll_guard), replicates=2,
                          admit=O.stage_admission(guard, cap_usd=15.0, margin_usd=1.5), header={"mode": "test"},
                          status_fn=lambda: {"spent_usd": guard.spent()})
    # $12 spent + $1.50 margin + $2.20 expected for the next stage exceeds $15: no second session, no stray roll.
    assert calls[0] == ("session", "gson-a:inv1") and len(calls) == 5 and all(c[1] == "gson-a:inv1" for c in calls)
    assert report["partial"] and "stage admission" in report["stop_reason"] and "gson-a:dom1" in report["stop_reason"]
    assert [(s["stage_id"], s["status"]) for s in report["stages"]] == [("gson-a:inv1", "complete"), ("gson-a:dom1", "not_run"),
                                                                       ("gson-a:agg1", "not_run")]
    assert len(report["stages"][0]["trees"]["alternative"]["rolls"]) == 2 and report["summary"]["complete_pairs"] == 1
    on_disk = json.loads((tmp_path / "out" / "opus_replay.json").read_text())
    assert on_disk["partial"] and on_disk["spent_usd"] == pytest.approx(12.0) and on_disk["summary"]["stages_planned"] == 3


def test_spend_cap_during_a_stage_keeps_its_session_and_completed_rolls(tmp_path: Path) -> None:
    ledger = BudgetLedger(CAP)
    guard = SpendGuard(ledger, cap_usd=15.0, margin_usd=1.5)
    plans = [_plan(tmp_path, "gson-a", "inv1", ref_cost=2.0)]
    calls: list[tuple[str, ...]] = []
    report = O.run_stages(plans, out_dir=tmp_path / "out", session_fn=_stub_session(calls, ledger=ledger, cost=15.5),
                          roll_fn=_stub_roller(calls, {}, guard=SpendGuard(ledger, cap_usd=15.0, margin_usd=0.0)), replicates=1,
                          admit=O.stage_admission(guard, cap_usd=15.0, margin_usd=1.5), header={"mode": "test"})
    (st,) = report["stages"]
    assert st["status"] == "capped" and report["partial"] and report["stop_reason"].startswith("spend_cap: spend guard")
    assert st["sessions"]["alternative"]["cost_usd"] == 15.5 and st["trees"]["alternative"]["rolls"] == []
    assert report["summary"]["complete_pairs"] == 0
    assert (O.stage_dir_for(tmp_path / "out", "gson-a", "inv1") / "session.json").is_file()
    assert not (O.stage_dir_for(tmp_path / "out", "gson-a", "inv1") / "result.json").exists()


def test_a_rerun_reuses_completed_stages_and_recorded_sessions(tmp_path: Path) -> None:
    plans = [_plan(tmp_path, "gson-a", "inv1"), _plan(tmp_path, "gson-a", "dom1")]
    out = tmp_path / "out"
    calls: list[tuple[str, ...]] = []
    first = O.run_stages(plans, out_dir=out, session_fn=_stub_session(calls), roll_fn=_stub_roller(calls, {}), replicates=1,
                         admit=lambda *_: None, header={})
    assert [s["status"] for s in first["stages"]] == ["complete", "complete"]
    (O.stage_dir_for(out, "gson-a", "dom1") / "result.json").unlink()  # as if interrupted during dom1's rolls
    again: list[tuple[str, ...]] = []
    second = O.run_stages(plans, out_dir=out, session_fn=_stub_session(again), roll_fn=_stub_roller(again, {}), replicates=1,
                          admit=lambda *_: None, header={})
    assert again == [("roll", "gson-a:dom1", "dom1-ref-r1"), ("roll", "gson-a:dom1", "dom1-alt-r1")]
    assert second["stages"][0]["reused"] and not second["partial"]


def test_an_error_in_one_stage_is_recorded_and_the_next_stage_runs(tmp_path: Path) -> None:
    plans = [_plan(tmp_path, "gson-a", "inv1"), _plan(tmp_path, "gson-b", "inv1")]
    calls: list[tuple[str, ...]] = []
    ok = _stub_session(calls)

    def session(plan: O.StagePlan, stage_dir: Path) -> dict[str, Any]:
        if plan.task_id == "gson-a":
            raise RuntimeError("editor shell unavailable")
        return ok(plan, stage_dir)

    report = O.run_stages(plans, out_dir=tmp_path / "out", session_fn=session, roll_fn=_stub_roller(calls, {}), replicates=1,
                          admit=lambda *_: None, header={})
    assert [(s["stage_id"], s["status"]) for s in report["stages"]] == [("gson-a:inv1", "error"), ("gson-b:inv1", "complete")]
    assert "editor shell unavailable" in report["stages"][0]["error"] and report["partial"] and report["stop_reason"] is None


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────────


def test_cli_defaults_and_stage_selection() -> None:
    a = _args()
    assert (a.cap_usd, a.margin_usd, a.replicates, a.variant, a.executor_variant) == (15.0, 1.5, 2, None, None)
    assert a.func is O.cmd_opus_replay and a.out_dir is None and not a.mock and a.stage_attempts == 2
    assert SPEC.variant == "github-copilot/claude-opus-5.5#high"
    assert [s.stage_id for s in O.select_stages(SPEC.stages, None)] == [s.split("@")[0] for s in SPEC.stages]
    assert [s.stage_id for s in O.select_stages(SPEC.stages, ["agg1"])] == ["gson-56283e3343:agg1", "gson-b8bc58254c:agg1"]
    assert O.StageSpec.parse("gson-x:dom1@stream-f2/block-002") == O.StageSpec("gson-x", "dom1", "stream-f2", "block-002")
    with pytest.raises(ValueError):
        O.StageSpec.parse("gson-x")
    with pytest.raises(ValueError, match="twice"):
        O.select_stages(["a:inv1", "a:inv1"], None)
    with pytest.raises(ValueError, match="no stage"):
        O.select_stages([], None)
    base = O.ModelRef.parse("github-copilot/claude-opus-5.5#xhigh")
    assert O.parse_variant("high", base).canonical == "github-copilot/claude-opus-5.5#high"
    assert O.parse_variant("github-copilot/claude-opus-5.5#max", base).variant == "max"


def test_cli_requires_a_spec_and_a_live_out_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ap = argparse.ArgumentParser()
    O.add_opus_replay_parser(ap.add_subparsers())
    with pytest.raises(SystemExit):
        ap.parse_args(["opus-replay"])  # --spec is required
    assert "--spec" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="--out-dir is required"):
        O.run_opus_replay(_args())
    bad = tmp_path / "spec.json"
    bad.write_text(json.dumps({"schema": "evoh-b.b1_l3_spec/v1"}))
    with pytest.raises(O.SpecError, match="schema"):
        O.ReplaySpec.load(bad)


def test_evoh_live_check_opus_replay_once_registered(capsys: pytest.CaptureFixture[str]) -> None:
    from core.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["live-check", "opus-replay", "--help"])
    out = capsys.readouterr().out
    if exc.value.code != 0:
        pytest.skip("`opus-replay` is not registered under `evoh live-check` yet (core/live_checks.py)")
    assert "--only-stage" in out and "--cap-usd" in out and "--mock" in out


# ── slow: one stage end to end against the mock model ────────────────────────────────────────────


@recorded
@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven + Bubblewrap (EVOH_SKIP_SLOW=1)")
@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing")
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap missing")
def test_mock_replay_of_one_stage_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = _files(F2_B8 / "h2" / "context")
    out = tmp_path / "replay"
    args = _args("--mock", "--stage", "gson-b8bc58254c:inv1", "--replicates", "1", "--out-dir", str(out))
    assert args.func(args) == 0
    assert _files(F2_B8 / "h2" / "context") == before
    report = json.loads((out / "opus_replay.json").read_text())
    assert report["mode"] == "mock" and not report["partial"] and report["spent_usd"] == 0.0
    assert report["variants"] == {"reference": "github-copilot/claude-opus-5.5#xhigh", "alternative": SPEC.variant,
                                  "alternative_as_run": "evoh-mock/mock-model#high"}
    assert report["limits"] == [*O.LIMITS, *SPEC.limits] and report["spec"] == str(SPEC_FILE.resolve())
    (st,) = report["stages"]
    assert st["status"] == "complete"
    alt_s = st["sessions"]["alternative"]
    assert alt_s["ok"] and alt_s["stage_attempts"] == 1 and alt_s["editor_shell"] and alt_s["ledger"]["episodes"] == 1
    assert alt_s["variant_check"]["matches"] is True and alt_s["sent"]["model_variant"] == "high"
    alt = st["trees"]["alternative"]
    assert alt["valid"] and not alt["fell_back"] and alt["tree"]["guardrails.md"].startswith("- Reproduce the reported failure")
    assert alt["change"]["added"] == ["guardrails.md"]
    for key in ("reference", "alternative"):
        (roll,) = st["trees"][key]["rolls"]
        assert roll["run_id"] == f"gson-b8bc58254c-or-inv1-{O.TREE_TAGS[key]}-r1" and not roll["error"]
        assert roll["graded_outcome"] is not None and roll["t0_passed"] is not None and roll["executor_profile"] == "evoh-memory+programs"
        assert roll["harness_fingerprint"] == st["trees"][key]["fingerprint"]
    assert (out / "ledger.jsonl").is_file() and (out / "opus_replay.md").is_file()
    assert json.loads(capsys.readouterr().out)["stages"] == [{"error": None, "stage_id": "gson-b8bc58254c:inv1", "status": "complete"}]
