"""Zero-spend tests for the P1/P2 Python core: profiles, executor state, memory backend, daily capture, sidecar."""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import lzma
import os
from pathlib import Path
import stat
import threading
import time
from typing import Any

import pytest

from core.bpe_se import DEFAULT_C9_C12_TOML, DeclarativePolicies, SubgoalStatus, VisibilityArm
from core.daily import (
    RepoData,
    capture_session,
    capture_split,
    distill_pending,
    install,
    load_or_create_secret,
    render_card,
    reset,
    uninstall,
)
from core.executor_state import ExecutorSession, VerbError, classify_shell_verification
from core.profiles import (
    ALL_EVOH_TOOLS,
    Profile,
    SessionSettings,
    load_repo_config,
    repo_key,
    set_config_value,
)
from core.records import SignalStatus, SplitKind
from core.sidecar import RpcError, SidecarApp, StdioServer

MVN_PASS = "[INFO] Results:\n[INFO] \n[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 1\n[INFO] BUILD SUCCESS\n"
MVN_FAIL = (
    "[ERROR] Tests run: 4, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 0.1 s <<< FAILURE! -- in a.FooTest\n"
    "[ERROR] a.FooTest.testBar -- Time elapsed: 0.01 s <<< FAILURE!\n[ERROR] Results:\n"
    "[ERROR] Tests run: 4, Failures: 1, Errors: 0, Skipped: 0\n[INFO] BUILD FAILURE\n"
)
MVN_COMPILE_ERR = "[ERROR] COMPILATION ERROR :\n[ERROR] /w/gson/src/main/java/A.java:[10,5] cannot find symbol\n[INFO] BUILD FAILURE\n"
# Recorded output of a passing `mvn -o -q -pl gson test -Dtest=...` (exit 0; 384 such calls under work/evoh-b, e.g.
# live-check-20261211/.../gson-56283e3343-main-rx2/episode/stdout.jsonl): quiet Maven prints no test summary.
MVN_QUIET_PASS = ("OpenJDK 64-Bit Server VM warning: Ignoring option --illegal-access=deny; support was removed in 17.0\n"
                  "java.time fields are accessible: true\n")


@dataclass
class _Ok:
    ok: bool
    value: Any
    report: dict


def _redact_ok(obj: Any) -> _Ok:
    return _Ok(True, obj, {"redactions": 0})


def _redact_fail(obj: Any) -> _Ok:
    raise RuntimeError("detector crashed")


# ---- verification parsing -------------------------------------------------------------------


def test_verification_parsing_covers_quiet_verbose_and_compile_failures() -> None:
    # A quiet build prints no summary on success: with no fresh test reports, a clean, attributable exit 0 of a
    # command whose arguments were all understood is a pass (S1).
    v = classify_shell_verification("mvn -o -q -pl gson test", MVN_QUIET_PASS, exit_code=0)
    assert [(o.kind, o.status) for o in v] == [("compile", SignalStatus.PASSED), ("tests", SignalStatus.PASSED)]
    v = classify_shell_verification("mvn -o -q -pl gson test -Dunknown.property=1", MVN_QUIET_PASS, exit_code=0)
    assert v[-1].status == SignalStatus.INCONCLUSIVE and v[-1].scope == "targeted"
    v = classify_shell_verification("mvn -o test -Dtest=FooTest", MVN_FAIL, exit_code=1)
    assert v[1].status == SignalStatus.FAILED and v[1].coverage == "tests:FooTest" and "a.FooTest.testBar" in v[1].failing
    v = classify_shell_verification("mvn -o test", MVN_PASS, exit_code=0)
    assert v[1].status == SignalStatus.PASSED and "12 passed" in v[1].summary
    v = classify_shell_verification("mvn -o -q test-compile", MVN_COMPILE_ERR, exit_code=1)
    assert v[0].kind == "compile" and v[0].status == SignalStatus.FAILED and v[0].failing
    # `; echo exit=$?` reports echo's status; the echoed value is the build's.
    v = classify_shell_verification("mvn -o -q -pl gson test-compile; echo exit=$?", "exit=1\n", exit_code=0)
    assert v[0].status == SignalStatus.FAILED
    # A pipeline hides the exit status: no summary means inconclusive, never a pass.
    v = classify_shell_verification("mvn -o -q test | tail -5", "", exit_code=0)
    assert v[-1].status == SignalStatus.INCONCLUSIVE
    assert classify_shell_verification("ls -la", "x", exit_code=0) == []
    assert classify_shell_verification("mvn -v", "Apache Maven 3.9", exit_code=0) == []


# ---- executor state (P14 freshness and Progress legality) ----------------------------------


def _session(tmp_path: Path, arm: VisibilityArm = VisibilityArm.ALWAYS_ON) -> tuple[ExecutorSession, Path]:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "A.java").write_text("class A {}\n")
    s = ExecutorSession(session_id="ses_1", root=root, settings=SessionSettings(Profile.VIEWS, True, arm))
    return s, root


def _edit(root: Path) -> None:
    p = root / "src" / "A.java"
    p.write_text(p.read_text() + "// edit\n")
    t = time.time() + 1
    os.utime(p, (t, t))


def test_belief_goes_stale_after_any_edit_and_reopens_verified_work(tmp_path: Path) -> None:
    s, root = _session(tmp_path)
    ids = s.observe_tool(tool="shell", status="completed", tool_input={"command": "mvn -o test"}, output=MVN_PASS, metadata={"exit": 0})
    tests_id = [i for i in ids if i.startswith("belief:tests")][0]
    assert s.belief_status("tests")[0] == SignalStatus.PASSED
    s.verb("evoh_commit", {"subgoal": "fix", "description": "fix the bug", "status": "active"})
    s.verb("evoh_commit", {"subgoal": "fix", "status": "claimed"})
    s.verb("evoh_commit", {"subgoal": "fix", "status": "verified", "evidence": tests_id})
    assert s.subgoals["fix"].status == SubgoalStatus.EVIDENCE_LINKED
    _edit(root)  # a shell-side edit, invisible to edit tools
    assert s.belief_status("tests")[0] == SignalStatus.STALE
    s.verb("evoh_track", {})
    assert s.subgoals["fix"].status == SubgoalStatus.OPEN  # verification went stale -> work reopened
    assert s.subgoals["ob:tests"].status == SubgoalStatus.OPEN  # automatic obligation
    with pytest.raises(VerbError):  # stale evidence cannot verify
        s.verb("evoh_commit", {"subgoal": "fix", "status": "active"})
        s.verb("evoh_commit", {"subgoal": "fix", "status": "claimed"})
        s.verb("evoh_commit", {"subgoal": "fix", "status": "verified", "evidence": tests_id})


def test_changing_focus_never_verifies_earlier_work(tmp_path: Path) -> None:
    s, _ = _session(tmp_path)
    s.verb("evoh_commit", {"subgoal": "a", "description": "first", "status": "active"})
    s.verb("evoh_commit", {"subgoal": "b", "description": "second", "status": "active"})
    assert s.subgoals["a"].status == SubgoalStatus.OPEN and s.subgoals["b"].status == SubgoalStatus.ACTIVE
    with pytest.raises(VerbError):
        s.verb("evoh_commit", {"subgoal": "a", "status": "verified", "evidence": "belief:tests:1"})
    with pytest.raises(VerbError):
        s.verb("evoh_commit", {"subgoal": "c", "description": "x", "status": "verified"})


def test_failing_tests_open_an_obligation_that_a_later_pass_verifies(tmp_path: Path) -> None:
    s, _ = _session(tmp_path)
    s.observe_tool(tool="shell", status="completed", tool_input={"command": "mvn -o test"}, output=MVN_FAIL, metadata={"exit": 1})
    assert s.subgoals["ob:tests"].status == SubgoalStatus.OPEN
    s.observe_tool(tool="shell", status="completed", tool_input={"command": "mvn -o test"}, output=MVN_PASS, metadata={"exit": 0})
    assert s.subgoals["ob:tests"].status == SubgoalStatus.VERIFIED


def test_render_arms(tmp_path: Path) -> None:
    outputs = {}
    for arm in VisibilityArm:
        s, _ = _session(tmp_path / arm.value, arm)
        s.observe_tool(tool="shell", status="completed", tool_input={"command": "mvn -o test"}, output=MVN_FAIL, metadata={"exit": 1})
        outputs[arm] = dict(s.render(turn=1))
    assert outputs[VisibilityArm.NO_VIEWS] == {}
    assert "evoh.summary" in outputs[VisibilityArm.PLAIN_SUMMARY] and "evoh_" not in outputs[VisibilityArm.PLAIN_SUMMARY]["evoh.summary"]
    assert "<evoh-state>" in outputs[VisibilityArm.ALWAYS_ON]["evoh.state"]
    assert set(outputs[VisibilityArm.SELECTIVE_TOOLS]) == {"evoh.anchor"}
    assert "evoh_track" in outputs[VisibilityArm.HYBRID]["evoh.state"]
    # Profiles without views render nothing and expose no verbs.
    plain = ExecutorSession(session_id="x", root=tmp_path, settings=SessionSettings(Profile.OBSERVE, True, VisibilityArm.ALWAYS_ON))
    assert plain.render(turn=1) == [] and plain.settings.tools() == ()


# ---- profiles and config ---------------------------------------------------------------------


def test_repo_config_defaults_and_overrides(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    cfg = load_repo_config(repo / "sub" if (repo / "sub").mkdir() is None else repo)
    assert cfg.profile == Profile.STOCK and not cfg.capture and not cfg.installed
    (repo / ".evoh").mkdir()
    (repo / ".evoh" / "config.toml").write_text('[daily]\nprofile = "evoh-full"\ncapture = false\nidle_minutes = 0\n[views]\narm = "nope"\n')
    cfg = load_repo_config(repo)
    assert cfg.profile == Profile.FULL and not cfg.capture and cfg.idle_minutes == 30 and cfg.arm == VisibilityArm.HYBRID
    assert len(cfg.warnings) == 2
    set_config_value(repo, "daily", "capture", True)
    set_config_value(repo, "views", "arm", "always_on")
    cfg = load_repo_config(repo)
    assert cfg.capture and cfg.arm == VisibilityArm.ALWAYS_ON
    (repo / ".evoh" / "config.toml").write_text("not = [toml")
    assert load_repo_config(repo).profile == Profile.STOCK  # unreadable config never enables anything
    full = SessionSettings(Profile.FULL, True, VisibilityArm.HYBRID)
    assert set(full.tools()) == set(ALL_EVOH_TOOLS)
    assert SessionSettings(Profile.VIEWS, True, VisibilityArm.PLAIN_SUMMARY).tools() == ()
    assert SessionSettings(Profile.STOCK, True, VisibilityArm.HYBRID).features.capture is False


# ---- daily capture, splits, distillation, install/reset --------------------------------------


def test_capture_split_is_keyed_and_balanced() -> None:
    secret = b"k" * 32
    splits = [capture_split(secret, "repo", f"ses_{i}") for i in range(4000)]
    assert splits == [capture_split(secret, "repo", f"ses_{i}") for i in range(4000)]
    share = {k: splits.count(k) / len(splits) for k in SplitKind if k in (SplitKind.DEV, SplitKind.HOLDOUT, SplitKind.VAULT)}
    assert abs(share[SplitKind.DEV] - 0.60) < 0.03 and abs(share[SplitKind.HOLDOUT] - 0.25) < 0.03
    assert capture_split(b"other" * 8, "repo", "ses_1") in (SplitKind.DEV, SplitKind.HOLDOUT, SplitKind.VAULT)


def test_capture_fails_closed_and_stores_private_append_only_revisions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    data = RepoData(repo, tmp_path / "data")
    secret = load_or_create_secret(tmp_path / "cfg" / "assignment.secret")
    assert stat.S_IMODE((tmp_path / "cfg" / "assignment.secret").stat().st_mode) == 0o600
    res = capture_session(data, "ses_a", {"messages": []}, reason="idle", secret=secret, redactor=_redact_fail)
    assert not res.stored and not list((data.root / "captures").rglob("*.xz"))
    r1 = capture_session(data, "ses_a", {"messages": [{"role": "user", "text": "hi"}]}, reason="idle", secret=secret, redactor=_redact_ok)
    r2 = capture_session(data, "ses_a", {"messages": [{"role": "user", "text": "hi again"}]}, reason="resume", secret=secret, redactor=_redact_ok)
    assert (r1.revision, r2.revision) == (1, 2) and r1.split == r2.split
    assert stat.S_IMODE(data.root.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(r1.path).stat().st_mode) == 0o600
    assert json.loads(lzma.decompress(Path(r2.path).read_bytes()))["payload"]["messages"][0]["text"] == "hi again"


def test_distillation_only_reads_dev_and_admits_grounded_procedures(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".evoh").mkdir()
    data = RepoData(repo, tmp_path / "data")
    secret = b"s" * 32
    sids = [f"ses_{i}" for i in range(12)]
    for sid in sids:
        payload = {"messages": [{"role": "user", "text": f"task {sid}"}],
                   "tool_events": [{"event_id": f"ev:{sid}:1", "tool": "shell", "input": {"command": "mvn -o -q -pl gson test"},
                                    "verification": [{"id": "belief:tests:1", "kind": "tests", "status": "passed",
                                                      "summary": "12 passed", "scope": "module", "module": "gson",
                                                      "coverage": "module:gson", "trusted": True}],
                                    "verification_status": "passed", "verification_summary": "tests: passed; 12 passed"}]}
        capture_session(data, sid, payload, reason="idle", secret=secret, redactor=_redact_ok)
    dev = {sid for sid in sids if capture_split(secret, data.key, sid) == SplitKind.DEV}
    seen: list[str] = []

    def model(system: str, user: str) -> tuple[str, float]:
        sid = user.split("task ", 1)[1].split()[0]
        seen.append(sid)
        return json.dumps({"lessons": [
            {"cue": f"run quiet maven tests {sid}", "procedure": "use mvn -o -q -pl gson test", "kind": "procedure", "evidence": [f"ev:{sid}:1"]},
            {"cue": "this task's method name", "procedure": "x", "kind": "task_fact", "evidence": [f"ev:{sid}:1"]},
            {"cue": "uncited", "procedure": "y", "kind": "procedure", "evidence": ["ev:other"]},
        ]}), 0.01

    rep = distill_pending(data, model, cap_usd_per_day=1.0, now=time.time())
    assert set(seen) == dev  # HOLDOUT and VAULT captures never reach the distiller
    assert rep["dropped_task_facts"] == len(dev) and rep["consolidation"]["admitted"] >= 1
    lessons = data.backend.store.list_lessons(scope=data.scope)
    grounded = [l for l in lessons if l.applicability_dict().get("daily_status") == "active"]
    pending = [l for l in lessons if l.applicability_dict().get("daily_status") == "pending"]
    assert len(grounded) == len(dev) and all(not l.judge_only for l in grounded)
    assert all(l.applicability_dict()["minimum_scope"] == "module" for l in grounded)
    # Uncited procedures are retained for review, not silently granted verification or injected.
    assert pending and all(l.judge_only for l in pending)
    retrieved = data.backend.retrieve_as_of("maven uncited", scopes=[data.scope], as_of_time=time.time() + 1)
    assert retrieved and {i.item_id for i in retrieved}.issubset({l.envelope.id for l in grounded})
    assert not data.backend.retrieve_as_of("uncited", scopes=[data.scope], as_of_time=time.time() + 1)
    # A tiny cap stops distillation instead of overspending.
    rep2 = distill_pending(RepoData(repo, tmp_path / "data2"), model, cap_usd_per_day=0.0)
    assert rep2["distilled"] == 0


def test_install_uninstall_and_reset_restore_the_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git" / "info").mkdir(parents=True)
    (repo / ".opencode").mkdir()
    original = json.dumps({"$schema": "https://opencode.ai/config.json", "plugins": ["other-plugin"]}, indent=2) + "\n"
    (repo / ".opencode" / "opencode.json").write_text(original)
    data_root = tmp_path / "data"
    info = install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    cfg = json.loads((repo / ".opencode" / "opencode.json").read_text())
    assert cfg["plugins"][0] == "other-plugin" and cfg["plugins"][1]["options"]["features"] is True
    assert load_repo_config(repo).installed and ".evoh/" in (repo / ".git" / "info" / "exclude").read_text()
    data = RepoData(repo, data_root)
    capture_session(data, "ses_z", {"messages": []}, reason="idle", secret=b"x" * 32, redactor=_redact_ok)
    out = reset(repo, data_root=data_root, export=tmp_path / "export.tgz")
    assert out["deleted"] and (tmp_path / "export.tgz").is_file() and not list(data.root.rglob("*.xz"))
    uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert (repo / ".opencode" / "opencode.json").read_text() == original and not (repo / ".evoh").exists()
    assert ".evoh/" not in (repo / ".git" / "info" / "exclude").read_text()
    # A repository without any OpenCode config gets none back.
    repo2 = tmp_path / "repo2"
    repo2.mkdir()
    install(repo2, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    uninstall(repo2, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert not (repo2 / ".opencode").exists()


# ---- sidecar -----------------------------------------------------------------------------------


def _app(tmp_path: Path, *, profile: str = "evoh-full", calls: list | None = None) -> tuple[SidecarApp, Path]:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "src" / "A.java").write_text("class A {}\n")
    (repo / ".evoh").mkdir()
    (repo / ".evoh" / "config.toml").write_text(f'[daily]\nprofile = "{profile}"\ncapture = true\n[views]\narm = "hybrid"\n')

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        (calls if calls is not None else []).append((method, params))
        return {"text": json.dumps({"lessons": []}), "cost": 0.001}

    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret", plugin_call=plugin_call)
    return app, repo


def test_sidecar_session_flow_render_verbs_and_overrides(tmp_path: Path) -> None:
    app, repo = _app(tmp_path)
    opened = app.handle("session.open", {"sessionID": "ses_1"})
    assert opened["profile"] == "evoh-full" and set(opened["tools"]) == {*ALL_EVOH_TOOLS, "evoh_dispatch_draft"}
    app.handle("session.observe", {"sessionID": "ses_1", "tool": "shell", "status": "completed",
                                   "input": {"command": "mvn -o test"}, "output": MVN_FAIL, "metadata": {"exit": 1}})
    r = app.handle("session.render", {"sessionID": "ses_1", "turn": 1, "firstUserText": "fix FooTest",
                                      "composition": {"systemChars": 100, "historyChars": 20}})
    keys = [b["key"] for b in r["blocks"]]
    assert "evoh.state" in keys and "evoh.anchor" in keys
    # Per-turn state goes after the history by default (C9 `state_placement = "tail"`).
    assert {b["placement"] for b in r["blocks"] if b["key"] in ("evoh.state", "evoh.anchor")} == {"tail"}
    out = app.handle("session.verb", {"sessionID": "ses_1", "name": "evoh_commit",
                                      "args": {"subgoal": "fix", "description": "fix FooTest", "status": "active"}})
    assert "fix: active" in out["output"]
    app.handle("session.verb", {"sessionID": "ses_1", "name": "evoh_note", "args": {"cue": "test invocation", "text": "Run focused tests first."}})
    app.handle("session.verb", {"sessionID": "ses_1", "name": "evoh_recall", "args": {"query": "FooTest"}})
    with pytest.raises(RpcError) as e:
        app.handle("session.verb", {"sessionID": "ses_1", "name": "evoh_commit", "args": {"subgoal": "fix", "status": "verified"}})
    assert e.value.code == "verb_error"
    app.handle("session.set", {"sessionID": "ses_1", "profile": "stock"})
    assert app.handle("session.render", {"sessionID": "ses_1", "turn": 2})["blocks"] == []
    with pytest.raises(RpcError):
        app.handle("session.verb", {"sessionID": "ses_1", "name": "evoh_track", "args": {}})
    # Overrides and complete executor state survive a restart at the same repository location.
    before_restart = app.sessions["ses_1"].to_state()
    app2 = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret")
    assert app2.handle("session.open", {"sessionID": "ses_1"})["profile"] == "stock"
    assert app2.sessions["ses_1"].to_state() == before_restart
    assert app2.sessions["ses_1"].subgoals["fix"].description == "fix FooTest"
    assert app2.sessions["ses_1"].notes and app2.sessions["ses_1"].exposures
    assert app2.meta["ses_1"]["first_user_query"] == "fix FooTest"
    # Per-session opt-out: capture stores nothing.
    app.handle("session.set", {"sessionID": "ses_1", "capture": False})
    assert app.handle("session.capture", {"sessionID": "ses_1", "messages": []})["stored"] is False
    status = app.handle("session.status", {"sessionID": "ses_1"})
    assert "ses_1" in status["card"] and "stock" in status["card"]


def test_sidecar_status_without_session_and_live_config_reload(tmp_path: Path) -> None:
    """Home screen `/evoh-status`; `evoh daily profile …` applies to new sessions without a restart."""
    from core.daily import set_capture
    from core.profiles import set_config_value

    app, repo = _app(tmp_path, profile="evoh-observe")
    st = app.handle("session.status", {"sessionID": ""})
    assert st["settings"] is None and st["defaults"]["profile"] == "evoh-observe" and st["defaults"]["capture"] is True
    assert "" not in app.sessions  # no phantom session
    old = app.handle("session.open", {"sessionID": "s-old"})
    set_config_value(repo, "daily", "profile", "evoh-views")
    set_capture(repo, False)
    st = app.handle("session.status", {"sessionID": ""})
    assert st["defaults"]["profile"] == "evoh-views" and st["defaults"]["capture"] is False
    new = app.handle("session.open", {"sessionID": "s-new"})
    assert new["profile"] == "evoh-views"
    assert old["profile"] == "evoh-observe" and app.sessions["s-old"].settings.profile.value == "evoh-observe"


def test_memory_profile_recall_searches_repo_lessons_in_daily_use(tmp_path: Path) -> None:
    from core.b2_library import LessonCandidate
    from core.records import EvidenceClass, SourcePointer

    app, repo = _app(tmp_path, profile="evoh-memory")
    app.handle("session.open", {"sessionID": "s0"})
    assert app.sessions["s0"].settings.tools() == ("evoh_recall", "evoh_note")
    assert app.handle("session.verb", {"sessionID": "s0", "name": "evoh_recall", "args": {"query": "maven tests"}})["output"] == "No matching experience."
    with pytest.raises(RpcError):
        app.handle("session.verb", {"sessionID": "s0", "name": "evoh_track", "args": {}})  # no views in evoh-memory
    # Admit one lesson into this repository's daily scope, then a new session can recall it.
    b = app.data.ensure().backend
    ptr = "ev:daily:1"
    b.write_candidate(LessonCandidate(
        candidate_id="c1", task_id="s-prev", group_id="s-prev", scope=app.data.scope, cue="maven module tests",
        procedure="Run mvn -q -pl core test before finishing.", domain="java", task_type="daily",
        sources=(SourcePointer(ptr, "event", EvidenceClass.T0),), executor_epoch="daily", valid_from_commit=None,
        applicability={"daily_status": "active", "grounding": "passing_check", "minimum_scope": "module"},
    ), pointers=[(ptr, "event", EvidenceClass.T0)])
    assert b.consolidate(record_time=app.clock()).admitted == 1
    app.handle("session.open", {"sessionID": "s1"})
    out = app.handle("session.verb", {"sessionID": "s1", "name": "evoh_recall", "args": {"query": "maven module tests"}})["output"]
    assert "mvn -q -pl core test" in out
    events = (app.data.root / "memory").rglob("*event*")
    assert any("session:s1:recall" in p.read_text() for p in events if p.is_file())
    note = app.handle("session.verb", {"sessionID": "s1", "name": "evoh_note", "args": {"cue": "c", "text": "t"}})
    assert note["output"]


def test_sidecar_forced_settings_reject_overrides(tmp_path: Path) -> None:
    repo = tmp_path / "ws"
    repo.mkdir()
    app = SidecarApp(directory=repo, data_root=tmp_path / "d", forced={"profile": "stock", "capture": False})
    assert app.handle("session.open", {"sessionID": "s"})["tools"] == []
    with pytest.raises(RpcError) as e:
        app.handle("session.set", {"sessionID": "s", "profile": "evoh-full"})
    assert e.value.code == "forced"


def test_stdio_server_round_trip_and_reverse_calls(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".evoh").mkdir()
    (repo / ".evoh" / "config.toml").write_text('[daily]\nprofile = "evoh-observe"\ncapture = true\n')
    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()
    stdin, stdout = os.fdopen(r_in, "r"), os.fdopen(w_out, "w")
    to_server, from_server = os.fdopen(w_in, "w"), os.fdopen(r_out, "r")
    server = StdioServer(lambda call: SidecarApp(directory=repo, data_root=tmp_path / "d", secret_path=tmp_path / "s", plugin_call=call),
                         stdin=stdin, stdout=stdout)
    t = threading.Thread(target=server.serve, daemon=True)
    t.start()
    to_server.write(json.dumps({"id": 1, "method": "hello", "params": {"protocol": 3}}) + "\n")
    to_server.flush()
    hello = json.loads(from_server.readline())["result"]
    assert hello["protocol"] == 3 and hello["daily_protocol"] == 3 and hello["pluginAccepted"] is True
    assert {"outcome_events", "durable_state", "revision_distill", "queued_distill"}.issubset(hello["dailyCapabilities"])
    to_server.write(json.dumps({"id": 2, "method": "nope", "params": {}}) + "\n")
    to_server.flush()
    assert json.loads(from_server.readline())["error"]["code"] == "unknown_method"
    # A reverse call is answered by the "plugin" while the request waits on it.
    result: dict = {}
    th = threading.Thread(target=lambda: result.update(server.plugin_call("generate", {"x": 1}, 5.0)))
    th.start()
    call = json.loads(from_server.readline())
    assert call["method"] == "generate"
    to_server.write(json.dumps({"reply": call["call"], "ok": True, "result": {"text": "hi", "cost": 0.0}}) + "\n")
    to_server.flush()
    th.join(5)
    assert result == {"text": "hi", "cost": 0.0}
    to_server.write(json.dumps({"id": 3, "method": "shutdown"}) + "\n")
    to_server.flush()
    t.join(5)
    assert not t.is_alive()


# ---- rlm_query -----------------------------------------------------------------------------------


def test_rlm_query_answers_over_sources_with_valid_pointers_and_budget(tmp_path: Path) -> None:
    from core.rlm_tool import load_sources, run_rlm_query

    root = tmp_path / "ws"
    (root / "logs").mkdir(parents=True)
    log = "\n".join(f"[INFO] step {i}" for i in range(5000)) + "\n[ERROR] NullPointerException at Foo.bar(Foo.java:42)\n"
    (root / "logs" / "build.log").write_text(log)
    (root / ".env").write_text("SECRET=1\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    files, omitted = load_sources(["logs/*.log", ".env", str(outside), "missing/*.txt"], root)
    assert list(files) == ["logs/build.log"] and len(omitted) == 3
    program = (
        "```repl\n"
        "import json\n"
        "lines = context['files']['logs/build.log'].splitlines()\n"
        "i = next(n for n, l in enumerate(lines, 1) if '[ERROR]' in l)\n"
        "summary = llm_query('Explain: ' + lines[i-1])\n"
        "answer['content'] = json.dumps({'answer': 'NPE at Foo.bar: ' + summary, 'pointers': ['logs/build.log:%d' % i, 'nope.txt:1'], 'confidence': 'high'})\n"
        "answer['ready'] = True\n"
        "```"
    )
    calls: list[str] = []

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        calls.append(params["role"])
        if params["role"] == "rlm_root":
            return {"text": program, "cost": 0.01}
        return {"text": "a null dereference", "cost": 0.001}

    res = run_rlm_query(question="Why did the build fail?", sources=["logs/*.log"], root=root, plugin_call=plugin_call,
                        budget_usd=0.5, session_id="ses_x", use_bwrap=False)
    assert res["status"] == "complete" and "NPE at Foo.bar" in res["answer"]
    assert res["pointers"] == ["logs/build.log:5001"] and res["invalid_pointers"] == 1
    assert calls == ["rlm_root", "rlm_sub"] and res["cost_usd"] == pytest.approx(0.011)
    broke = run_rlm_query(question="q", sources=["logs/*.log"], root=root, plugin_call=plugin_call,
                          budget_usd=0.0, session_id="ses_y", use_bwrap=False)
    assert broke["status"] == "budget_exhausted" and broke["cost_usd"] == 0.0


def test_dev_capture_triggers_background_distillation(tmp_path: Path) -> None:
    calls: list = []
    app, _repo = _app(tmp_path, profile="evoh-observe", calls=calls)
    secret = b"q" * 32
    (tmp_path / "secret").write_bytes(secret)
    sid = next(f"ses_{i}" for i in range(200) if capture_split(secret, app.data.key, f"ses_{i}") == SplitKind.DEV)
    app.handle("session.open", {"sessionID": sid})
    entered, release = threading.Event(), threading.Event()
    original_gateway = app._raw_plugin_call

    def blocked_gateway(method: str, params: dict, timeout: float) -> dict:
        entered.set()
        assert release.wait(5)
        return original_gateway(method, params, timeout)

    app._raw_plugin_call = blocked_gateway
    try:
        out = app.handle("session.capture", {"sessionID": sid, "reason": "idle", "messages": [{"role": "user", "text": "hi"}]})
        assert out["stored"] and out["split"] == "DEV" and out["distill"]["queued"]
        assert entered.wait(5)  # capture returned while its model call is still blocked
        assert calls == []
    finally:
        release.set()
        if app._distill_worker is not None:
            app._distill_worker.join(5)
    assert app._distill_worker is not None and not app._distill_worker.is_alive()
    assert [m for m, _p in calls] == ["generate"]
    assert calls[0][1]["maxOutputTokens"] == 8000
    assert app.distill_queue_status()["jobs"] == []
    assert app.handle("session.status", {})["repoKey"] == app.data.key


def test_scrub_seeded_credentials_removes_secret_but_keeps_sessions(tmp_path: Path) -> None:
    import sqlite3

    from core.gateway import scrub_seeded_credentials

    db = tmp_path / "state" / "data" / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(str(db))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE credential (integration_id TEXT, secret TEXT)")
    con.execute("CREATE TABLE session (id TEXT)")
    con.execute("INSERT INTO credential VALUES ('github-copilot', 'gho_SUPERSECRETTOKENVALUE')")
    con.execute("INSERT INTO session VALUES ('ses_1')")
    con.commit()
    con.close()
    res = scrub_seeded_credentials(tmp_path / "state")
    assert res["scrubbed"] and res["rows"] == 1
    con = sqlite3.connect(str(db))
    assert con.execute("SELECT COUNT(*) FROM credential").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM session").fetchone()[0] == 1
    con.close()
    blob = b"".join(p.read_bytes() for p in db.parent.iterdir() if p.is_file())
    assert b"SUPERSECRETTOKENVALUE" not in blob


def test_sidecar_state_placement_forced_and_policy(tmp_path: Path) -> None:
    from core.bpe_se import StatePlacement

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "A.java").write_text("class A {}\n")
    forced = {"profile": "evoh-views", "arm": "hybrid", "capture": False, "persist": False, "state_placement": "system"}
    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret", forced=forced)
    app.handle("session.open", {"sessionID": "ses_f"})
    r = app.handle("session.render", {"sessionID": "ses_f", "turn": 1, "firstUserText": "fix it"})
    assert r["blocks"] and {b["placement"] for b in r["blocks"]} == {"system"}
    with pytest.raises(ValueError):
        SidecarApp(directory=repo, data_root=tmp_path / "d2", secret_path=tmp_path / "secret", forced={**forced, "state_placement": "middle"})
    pol = tmp_path / "c9.toml"
    pol.write_text(DEFAULT_C9_C12_TOML.read_text(encoding="utf-8").replace('state_placement = "tail"', 'state_placement = "system"'))
    assert DeclarativePolicies.load_toml(pol).state_placement == StatePlacement.SYSTEM
    assert DeclarativePolicies.load_toml().state_placement == DeclarativePolicies().state_placement == StatePlacement.TAIL
