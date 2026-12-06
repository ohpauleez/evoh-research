"""Zero-spend tests for reading archived study records (xz artifacts, workspace patches)."""
from __future__ import annotations

import json
import lzma
from pathlib import Path
import subprocess

import pytest

from core.artifacts import (
    capture_logical_path,
    iter_capture_files,
    materialize_run_workspace,
    read_artifact_text,
    resolve_artifact,
)
from core.gateway import export_session_replay, load_replay_rules
from core.recorded_runs import load_recorded_run
from core.signals import copy_workspace


def _xz(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_name(path.name + ".xz").write_bytes(lzma.compress(text.encode()))


def _git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(ws), *args], capture_output=True, text=True, check=True).stdout


def test_readers_accept_plain_or_xz(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text('{"x": 1}')
    _xz(tmp_path / "b.json", '{"x": 2}')
    assert json.loads(read_artifact_text(tmp_path / "a.json")) == {"x": 1}
    assert json.loads(read_artifact_text(tmp_path / "b.json")) == {"x": 2}
    assert resolve_artifact(tmp_path / "b.json") == tmp_path / "b.json.xz"
    assert resolve_artifact(tmp_path / "c.json") is None
    with pytest.raises(FileNotFoundError):
        read_artifact_text(tmp_path / "c.json")


def test_archived_captures_and_replay_rules_still_load(tmp_path: Path) -> None:
    run = tmp_path / "run"
    cap = tmp_path / "state" / "captures"
    body = "data: " + "y" * 1000 + "\n"
    _xz(cap / "bodies" / "http.response-2.txt", body)
    line = {"kind": "http.response", "sessionID": "ses_1", "status": 200, "requestKind": "primary",
            "headers": {}, "bodyText": "data: y", "bodyTruncated": True, "bodyFile": "bodies/http.response-2.txt"}
    _xz(cap / "gateway-captures.jsonl", json.dumps(line) + "\n")
    run.mkdir()
    (run / "gateway_state").symlink_to(tmp_path / "state", target_is_directory=True)
    files = iter_capture_files(run)
    assert [p.name for p in files] == ["gateway-captures.jsonl.xz"]
    assert "http.response" in read_artifact_text(capture_logical_path(files[0]))
    dest = export_session_replay(None, "ses_1", tmp_path / "rules.json", capture_dir=cap)  # type: ignore[arg-type]
    assert dest is not None and load_replay_rules(dest)[0]["body"] == body
    _xz(run / "episode" / "replay_rules.json", json.dumps({"rules": [{"ruleID": "r1"}]}))
    assert load_replay_rules(run / "episode" / "replay_rules.json")[0]["ruleID"] == "r1"


def test_recorded_workspace_is_rebuilt_from_patch_or_deliverable(tmp_path: Path) -> None:
    task_ws = tmp_path / "task" / "workspace"
    (task_ws / "src").mkdir(parents=True)
    (task_ws / "src" / "A.java").write_text("class A {\n  int x;\n}\n")
    ws = copy_workspace(task_ws, tmp_path / "ws", include_git=True)
    (ws / "src" / "A.java").write_text("class A {\n  int y;\n}\n")
    (ws / "src" / "B.java").write_text("class B {}\n")
    _git(ws, "add", "-N", "src/B.java")
    patch = _git(ws, "diff", "--binary")

    run = tmp_path / "t-c1"
    run.mkdir()
    (run / "assessment.json").write_text(json.dumps({"mandatory_passed": True, "signals": []}))
    (run / "deliverable.diff").write_text(patch)
    (run / "executor_env.json").write_text(json.dumps({"workspace_dir": str(tmp_path / "gone")}))
    # Without workspace.patch (an overwritten run), the recorded deliverable is used.
    rebuilt = materialize_run_workspace(run, task_ws, tmp_path / "r1")
    assert (rebuilt / "src" / "A.java").read_text() == "class A {\n  int y;\n}\n"
    (run / "workspace.patch").write_text(patch)
    rr = load_recorded_run(run, label="c1")
    assert rr.workspace_patch == run / "workspace.patch" and not rr.workspace_available()
    rebuilt = rr.materialize_workspace(task_ws, tmp_path / "r2")
    assert (rebuilt / "src" / "B.java").read_text() == "class B {}\n" and not (rebuilt / ".git").exists()
    (run / "workspace.patch").write_text("diff --git a/src/Z.java b/src/Z.java\n--- a/src/Z.java\n+++ b/src/Z.java\n@@ -1 +1 @@\n-a\n+b\n")
    with pytest.raises(ValueError):
        materialize_run_workspace(run, task_ws, tmp_path / "r3")


def test_copy_workspace_creates_base_commit_for_bundles_without_git(tmp_path: Path) -> None:
    src = tmp_path / "bundle"
    (src / "target").mkdir(parents=True)
    (src / "target" / "x.class").write_bytes(b"\0")
    (src / "A.java").write_text("class A {}\n")
    ws = copy_workspace(src, tmp_path / "ws", include_git=True)
    assert _git(ws, "log", "--format=%s").split() == ["base"]
    assert _git(ws, "status", "--porcelain") == "" and not (ws / "target").exists()
    assert not (copy_workspace(src, tmp_path / "plain") / ".git").exists()


def test_launcher_diffs_stay_applicable_and_rebuild_the_workspace(tmp_path: Path) -> None:
    from core.launcher import _workspace_git_diff

    task_ws = tmp_path / "task" / "workspace"
    (task_ws / "src").mkdir(parents=True)
    # The last hunk ends on an empty source line (diff line " "): stripping the diff corrupts it.
    (task_ws / "src" / "A.java").write_text("class A {\n  int x;\n  int z;\n}\n\n// tail\n// tail2\n")
    (task_ws / "logo.bin").write_bytes(bytes(range(256)))
    ws = copy_workspace(task_ws, tmp_path / "ws", include_git=True)
    (ws / "src" / "A.java").write_text("class A {\n  int y;\n  int z;\n}\n\n// tail\n// tail2\n")
    (ws / "src" / "0New.java").write_text("class N {}\n")
    text = _workspace_git_diff(ws)
    assert text.endswith("\n \n")
    run = tmp_path / "t-c1"
    run.mkdir()
    (run / "deliverable.diff").write_text(text)
    rebuilt = materialize_run_workspace(run, task_ws, tmp_path / "r1")
    assert (rebuilt / "src" / "A.java").read_text() == (ws / "src" / "A.java").read_text()
    # Binary changes are only in the exact patch (the deliverable says "Binary files differ").
    (ws / "logo.bin").write_bytes(bytes(reversed(range(256))))
    assert "Binary files" in _workspace_git_diff(ws)
    (run / "workspace.patch").write_text(_workspace_git_diff(ws, binary=True), errors="surrogateescape")
    rebuilt = materialize_run_workspace(run, task_ws, tmp_path / "r2")
    assert (rebuilt / "logo.bin").read_bytes() == (ws / "logo.bin").read_bytes()
    assert (rebuilt / "src" / "0New.java").is_file()


def test_workspace_tags_differ_for_reused_run_ids(tmp_path: Path) -> None:
    from core.launcher import executor_workspace_tag

    adapted = tmp_path / "h2_adapted" / "runs" / "gson-x-c1"
    faithful = tmp_path / "h2_code_faithful" / "runs" / "gson-x-c1"
    assert executor_workspace_tag(adapted) != executor_workspace_tag(faithful)
    assert executor_workspace_tag(adapted) == executor_workspace_tag(adapted)
    assert "gson" not in executor_workspace_tag(adapted)


def test_apply_patch_text_inside_an_enclosing_git_repository(tmp_path: Path) -> None:
    """`git apply` must patch the workspace even when it sits inside another repository (it used to skip silently)."""
    import subprocess

    from core.artifacts import apply_patch_text

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    ws = tmp_path / "study" / "final"
    (ws / "mod" / "src").mkdir(parents=True)
    (ws / "mod" / "src" / "A.java").write_text("a\n")
    ok, err = apply_patch_text(ws, "--- a/mod/src/A.java\n+++ b/mod/src/A.java\n@@ -1 +1 @@\n-a\n+b\n")
    assert ok, err
    assert (ws / "mod" / "src" / "A.java").read_text() == "b\n"
