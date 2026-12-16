"""Zero-spend tests for the P2 belief-accuracy replay (patch application, shell-write detection, P14)."""
from __future__ import annotations

import json
from pathlib import Path

from core.belief_check import _SHELL_WRITES, apply_codex_patch, replay_run


def test_codex_patch_update_add_delete_and_fuzzy_context(tmp_path: Path) -> None:
    root = "/abs/ws"
    (tmp_path / "src").mkdir()
    (tmp_path / "src/A.java").write_text("class A {\n  int f() {\n    return 1;\n  }\n\n  int g() {\n    return 2;\n  }\n}\n")
    (tmp_path / "src/Old.java").write_text("x\n")
    patch = """*** Begin Patch
*** Update File: /abs/ws/src/A.java
@@ int g() {
-    return 2;
+    return 3;
@@
   int f() {
-    return 1;   
+    return 10;
*** Add File: src/B.java
+class B {}
*** Delete File: src/Old.java
*** End Patch"""
    ok, touched = apply_codex_patch(tmp_path, patch, root)
    assert ok and touched == ["src/A.java", "src/B.java", "src/Old.java"]
    assert (tmp_path / "src/A.java").read_text() == "class A {\n  int f() {\n    return 10;\n  }\n\n  int g() {\n    return 3;\n  }\n}\n"
    assert (tmp_path / "src/B.java").read_text() == "class B {}\n" and not (tmp_path / "src/Old.java").exists()
    bad = "*** Begin Patch\n*** Update File: src/A.java\n@@\n-    return 99;\n+    return 0;\n*** End Patch"
    assert apply_codex_patch(tmp_path, bad, root)[0] is False


def test_shell_write_detection() -> None:
    writes = ["sed -i 's/a/b/' X.java", "git stash && mvn -o -q test", "cat > A.java <<EOF", "echo x >> f.txt", "git checkout -- .",
              "python3 - <<'EOF'\nopen('a.java','w').write('x')\nEOF"]
    reads = ["mvn -o -q -pl gson test -Dtest=FooTest 2>&1 | tail -40", "grep -rn foo src > /dev/null", "git diff", "ls -la",
             "mvn -q test; echo exit=$?", "cmd 2>&1"]
    assert all(_SHELL_WRITES.search(c) for c in writes)
    assert not any(_SHELL_WRITES.search(c) for c in reads)


def _event(tool: str, inp: dict, output: str = "", meta: dict | None = None) -> str:
    return json.dumps({"type": "tool_use", "part": {"tool": tool, "state": {"status": "completed", "input": inp, "output": output,
                                                                             "metadata": meta or {}}}})


def test_replay_marks_belief_stale_after_every_edit(tmp_path: Path) -> None:
    task_ws = tmp_path / "task" / "workspace"
    (task_ws / "src").mkdir(parents=True)
    (task_ws / "src/A.java").write_text("class A {}\n")
    run = tmp_path / "run-x"
    (run / "episode").mkdir(parents=True)
    root = str(tmp_path / "recorded")
    (run / "executor_env.json").write_text(json.dumps({"workspace_dir": root}))
    events = [
        # Recorded output of a passing quiet run (exit 0): `mvn -q` prints no test summary on success.
        _event("shell", {"command": "mvn -o -q test"},
               "OpenJDK 64-Bit Server VM warning: Ignoring option --illegal-access=deny; support was removed in 17.0\n"
               "java.time fields are accessible: true\n", {"metadata": {"exit": 0}}),
        _event("write", {"path": f"{root}/src/A.java", "content": "class A { int x; }\n"}),
        _event("shell", {"command": "mvn -o -q test"}, "[ERROR] Tests run: 3, Failures: 1, Errors: 0, Skipped: 0", {"metadata": {"exit": 1}}),
        _event("patch", {"patchText": "*** Begin Patch\n*** Update File: src/A.java\n@@\n-class A { int x; }\n+class A { int y; }\n*** End Patch"}),
    ]
    (run / "episode" / "stdout.jsonl").write_text("\n".join(events) + "\n")
    (run / "workspace.patch").write_text(
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -1 +1 @@\n-class A {}\n+class A { int y; }\n")
    rep = replay_run(run, task_ws, tmp_path / "work", snapshot_at=[2])
    assert rep.final_matches and rep.reproducible_until == 4
    assert [c["belief"] for c in rep.checked] == [{"compile": "passed", "tests": "passed"}, {"compile": "passed", "tests": "failed"}]
    assert rep.stale_checks and all(s["ok"] for s in rep.stale_checks)
    assert (rep.snapshots[2] / "src/A.java").read_text() == "class A { int x; }\n"  # state the second test run saw


def test_same_size_rewrites_in_one_timestamp_tick_mark_belief_stale(tmp_path: Path) -> None:
    """P14 with coarse file timestamps: back-to-back same-size edits must still change the fingerprint."""
    from core.bpe_se import VisibilityArm
    from core.executor_state import ExecutorSession
    from core.profiles import Profile, SessionSettings
    from core.records import SignalStatus

    (tmp_path / "src").mkdir()
    f = tmp_path / "src" / "A.java"
    f.write_text("class A { int x0; }\n")
    sess = ExecutorSession(session_id="s", root=tmp_path, settings=SessionSettings(Profile("evoh-views"), False, VisibilityArm("hybrid")))
    for i in range(1, 200):
        sess.observe_tool(tool="shell", status="completed", tool_input={"command": "mvn -o -q test"}, output="",
                          metadata={"metadata": {"exit": 0}})
        f.write_text(f"class A {{ int x{i % 10}; }}\n")  # same size, immediately after the observation
        assert sess.belief_status("tests")[0] == SignalStatus.STALE, i
