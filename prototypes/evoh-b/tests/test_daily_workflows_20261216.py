"""Production-boundary scenarios for the daily tranche; no provider dispatches."""
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from core.daily_cli import apply_daily_harness, prepare_daily_harness, stop_daily_harness
from core.daily_runtime import stop_foreground
from core.sidecar import RpcError, SidecarApp

_APPS: list = []


@pytest.fixture(autouse=True)
def _isolated_apps(tmp_path, monkeypatch):
    # No default-root fallback may write to the real ~/.local/share/evoh, and every sidecar's
    # foreground heartbeat thread is stopped (no leaked `evoh-foreground` threads between tests).
    from core import daily, daily_install, profiles

    root = tmp_path / "xdg-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(root))
    for module in (daily, daily_install, profiles):
        monkeypatch.setattr(module, "DEFAULT_DATA_ROOT", root / "evoh", raising=False)
    yield
    while _APPS:
        stop_foreground(_APPS.pop())


def _app(tmp_path, profile="evoh-views+programs"):
    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True)
    (repo / ".evoh/config.toml").write_text(f'[daily]\nprofile="{profile}"\ncapture=true\ndistill_cap_usd_per_day=0.0\n')
    (repo / "pom.xml").write_text("<project/>\n")
    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret")
    _APPS.append(app)
    return app, repo


def _tree():
    base = Path(__file__).resolve().parents[1]
    tree = {"guardrails.md": "- Read the failing check before editing.\n",
            "policies/c9_coordination.json": '{"recall_top_k": 2}',
            "policies/c10_work.json": '{"required_checks": [{"kind": "module_tests"}]}',
            "policies/c12_budget.json": '{"max_state_chars": 8000}'}
    for path in (base / "policies/programs/locate_entry_points").iterdir():
        if path.is_file() and path.suffix in (".md", ".py"):
            tree[f"programs/locate_entry_points/{path.name}"] = path.read_text()
    return tree


def test_apply_reload_status_c10_capture_and_stop_on_existing_sidecar(tmp_path):
    app, repo = _app(tmp_path)
    assert "evoh_program" in app.handle("session.open", {"sessionID": "s"})["tools"]
    app.handle("session.render", {"sessionID": "s", "firstUserText": "find entry points"})
    assert not app.programs
    tree = _tree()
    prepare_daily_harness(repo, {"harness_ref": "test-tree", "tree_id": "tree:test", "tree": tree,
                                 "lane_status": "experimental", "experimental": True})
    apply_daily_harness(repo, tree)
    rendered = app.handle("session.render", {"sessionID": "s", "turn": 2})
    assert "locate_entry_points" in app.programs
    assert app.policies.recall_top_k == 2
    assert any("C10 required checks" in b["text"] for b in rendered["blocks"])
    assert any("locate_entry_points" in b["text"] for b in rendered["blocks"])
    status = app.handle("session.status", {"sessionID": "s"})
    matrix = {c["component"]: c["status"] for c in status["capabilities"]["components"]}
    assert matrix["C10"] == "advisory" and matrix["C11"] == "active"
    assert status["harness"]["tree_id"] == "tree:test"
    capture = app.handle("session.capture", {"sessionID": "s", "reason": "operator", "messages": []})
    payload = app.data.read_capture(Path(capture["path"]))["payload"]
    assert payload["harness"]["tree_id"] == "tree:test"
    assert app.data.load_session("s")["harness"]["tree_id"] == "tree:test"
    assert stop_daily_harness(repo)["stopped"]
    later = app.handle("session.render", {"sessionID": "s", "turn": 3})
    assert not app.programs and app.policies.recall_top_k != 2
    assert not any("C10 required checks" in b["text"] for b in later["blocks"])
    assert app.data.load_session("s")["harness"]["applied"] is False
    assert app.data.load_session("s")["harness"]["tree_id"] is None
    assert len(app.data.load_session("s")["harness_history"]) >= 3
    restored = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret")
    _APPS.append(restored)
    assert not any("locate_entry_points" in b["text"] for b in restored.handle("session.render", {"sessionID": "s"})["blocks"])


def test_model_draft_is_offered_only_in_visible_daily_profiles_and_never_queues(tmp_path):
    app, _ = _app(tmp_path)
    opened = app.handle("session.open", {"sessionID": "s"})
    assert "evoh_dispatch_draft" in opened["tools"]
    drafted = app.handle("session.verb", {"sessionID": "s", "name": "evoh_dispatch_draft",
        "args": {"brief": "Investigate the failure", "checks": ["true"], "acceptance": "true"}})
    assert drafted["draft"]["state"] == "draft"
    assert not (tmp_path / "data/scheduler/queue.json").exists()
    forced = SidecarApp(directory=app.directory, data_root=tmp_path / "forced", forced={"profile": "evoh-full"})
    assert "evoh_dispatch_draft" not in forced.handle("session.open", {"sessionID": "s"})["tools"]
    with pytest.raises(RpcError, match="not enabled"):
        forced.handle("session.verb", {"sessionID": "s", "name": "evoh_dispatch_draft", "args": {"brief": "no"}})
    with pytest.raises(RpcError, match="controlled"):
        forced.handle("daily.workflow", {"action": "dispatch.list"})


def test_daily_executor_store_is_read_only_even_without_forced_setting(tmp_path):
    from core.b2_library import LessonCandidate
    from core.memory_backend import ExplicitStoreBackend
    from core.records import EvidenceClass, SourcePointer

    app, repo = _app(tmp_path, "evoh-memory")
    root = tmp_path / "stream-bank"
    backend = ExplicitStoreBackend(root)
    pointer = SourcePointer("check:1", "check", EvidenceClass.T0)
    backend.write_candidate(LessonCandidate(candidate_id="candidate", task_id="prior", group_id="g", scope="evoh/exec/java",
        cue="entry point lookup", procedure="Read sibling declarations before changing an overload.", domain="java",
        task_type="bugfix", sources=(pointer,), executor_epoch="daily", valid_from_commit=None), pointers=[("check:1", "check", EvidenceClass.T0)])
    backend.consolidate(record_time=1.0)

    def digest():
        return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob("*") if p.is_file()}

    before = digest()
    daily = SidecarApp(directory=repo, data_root=tmp_path / "d2", exec_store=root, exec_scope="evoh/exec/java")
    _APPS.append(daily)
    daily.handle("session.render", {"sessionID": "s", "firstUserText": "entry point lookup"})
    daily.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": "entry point lookup"}})
    assert daily.exec_readonly and daily.exec_backend is None
    assert digest() == before
