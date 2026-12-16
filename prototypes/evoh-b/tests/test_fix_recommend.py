"""P7 remediation: graded gate evidence, session tasks and the recommendation service.

All tasks, repositories, sessions and streams are synthetic DEV data under pytest's
temporary root. The replay executor is a zero-spend mock that follows the delivered
harness; hidden checks run as real subprocesses. No provider or network is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
import fcntl
import json
import math
import os
from pathlib import Path
import random
import statistics
import subprocess
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from core import gate, harness_tree as HT
from core.daily import RepoData, _append_jsonl, capture_session
from core.memory_backend import ExplicitStoreBackend
from core.recommend import RepositoryRecommendations
from core.records import (BitemporalEnvelope, EvidenceChannels, EvidenceClass, LessonRevision,
                          RecordStatus, SourcePointer, normalize_applicability)
from core.session_tasks import validate_session_task
from tests.support.daily_session import FAIL_OUTPUT, PASS_OUTPUT, DailySession
from tests.support.gate_pool import BREAKING, GUIDED, executor, make_pool

COMMAND = "python3 -m unittest discover -s tests"
TEST = """import unittest
from app import answer

class Regression(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(answer(), 2)
"""
ONE = {"systemprompt.md": "Check first rule.\n"}
TWO = {"systemprompt.md": "Check second rule.\n"}


def _json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _snapshot(path: Path) -> dict[str, bytes | None]:
    return {p.relative_to(path).as_posix(): p.read_bytes() if p.is_file() else None for p in path.rglob("*")}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def data(tmp_path: Path) -> RepoData:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "AGENTS.md").write_bytes(b"Team rules.\n")
    return RepoData(repo, tmp_path / "data").ensure()


@pytest.fixture
def pool(tmp_path: Path) -> list[dict[str, str]]:
    return make_pool(tmp_path / "tasks")


def _stream(tmp_path: Path, trees: dict[str, dict[str, str]]) -> Path:
    stream = tmp_path / "stream"
    _json(stream / "state" / "v0001" / "archive" / "archive.json", {
        "entries": {tid: {"tree_id": tid, "status": "active", "tree": tree, "validation_passed": True,
                          "applications": 5, "success_sum": 4} for tid, tree in trees.items()},
        "research_champion_id": next(iter(trees)), "daily_champion_id": None})
    (stream / "state" / "CURRENT").write_text("v0001\n")
    return stream


def _by_tree(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["provenance"]["tree_id"]: r for r in rows if r["kind"] == "harness"}


def _evaluate(service: RepositoryRecommendations, stream: Path, task_pool: list[dict[str, str]],
              runner: Callable[..., Any] | None = executor, **kwargs: Any) -> dict[str, Any]:
    return service.refresh(stream_roots=[stream], task_pool=task_pool, runner=runner, evaluate_gates=True, **kwargs)


# ── H14 ──────────────────────────────────────────────────────────────────────────────────────
# The 12-16 graded sign-test gate was replaced by the accumulated sequential gate of
# improve-gate-plan.md; its statistics, levels, selection and promotion tests are in tests/test_gate_v3.py.


# ── P7-M1: session-task discovery with reruns ───────────────────────────────────────────────


def _session_repo(tmp_path: Path) -> tuple[RepoData, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Synthetic Test")
    _git(repo, "config", "user.email", "synthetic@example.invalid")
    _write(repo / "app.py", "def answer():\n    return 1\n")
    _write(repo / ".gitignore", "__pycache__/\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "synthetic start")
    return RepoData(repo, tmp_path / "data").ensure(), _git(repo, "rev-parse", "HEAD")


def _fix_session(data: RepoData, start: str, sid: str = "ses_fix", *, fail_output: str = FAIL_OUTPUT,
                 command: str = COMMAND, reruns: int = 0, test: str = TEST) -> DailySession:
    repo = data.repo_root
    _append_jsonl(data.root / "splits.jsonl", {"session_id": sid, "split": "DEV", "block": "synthetic-dev"})
    session = DailySession(data, sid)
    _write(repo / "tests/test_app.py", test)
    session.tool("new-test", "write", {"filePath": str(repo / "tests/test_app.py")})
    session.tool("failure", "bash", {"command": command}, fail_output, 1)
    _write(repo / "app.py", "def answer():\n    return 2\n")
    session.tool("fix", "edit", {"filePath": str(repo / "app.py")})
    session.tool("success", "bash", {"command": command}, PASS_OUTPUT, 0)
    for i in range(reruns):
        session.tool(f"rerun-{i}", "bash", {"command": command}, PASS_OUTPUT, 0)
    session.save()
    capture_session(data, sid, {"start_commit": start, "head_commit": start, "tool_events": session.events},
                    reason="idle", secret=b"synthetic-only")
    return session


def _mock_validate(bundle: Path) -> dict:
    tail = "\nEVOH_SESSION_RESULT=" + json.dumps({"executed": True, "total": 1, "failed": 1, "passed": False, "skipped": 0})
    return {"ok": True, "acceptance": {"score": 0, "verdict": "semantic_failure", "exit_code": 1, "tail": tail}}


class _Final:
    def __init__(self, *, profile: object) -> None:
        self.details = {"score": 1, "exit_code": 0, "timed_out": False, "infrastructure": False,
                        "tail": "\nEVOH_SESSION_RESULT=" + json.dumps({"executed": True, "total": 1, "failed": 0,
                                                                         "passed": True, "skipped": 0})}

    def assess_hidden(self, spec: object, candidate: Path) -> object:
        return SimpleNamespace(verdict="complete", details=self.details)


def _real_validator(calls: list[tuple[str, str | None]]) -> Callable[..., dict]:
    """The production validator (its own fail/pass rule, Git export, task creation), with the sandbox mocked."""
    def validate(data: RepoData, sid: str, **kwargs: Any) -> dict:
        calls.append((sid, (kwargs.get("success") or {}).get("event_id")))
        return validate_session_task(data, sid, validate_fn=_mock_validate, assessor_factory=_Final, **kwargs)
    return validate


def test_reruns_give_one_candidate_and_attempts_are_counted_per_session(tmp_path: Path) -> None:
    data, start = _session_repo(tmp_path)
    _fix_session(data, start, "ses_rerun", reruns=2)
    # A later session in the same checkout reruns a test without changing any test: it is examined and refused.
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "ses_other", "split": "DEV", "block": "synthetic-dev"})
    other = DailySession(data, "ses_other")
    other.tool("o-fail", "bash", {"command": "python3 -m unittest tests.test_app"}, FAIL_OUTPUT, 1)
    other.tool("o-pass", "bash", {"command": "python3 -m unittest tests.test_app"}, PASS_OUTPUT, 0)
    other.save()
    capture_session(data, "ses_other", {"start_commit": start, "head_commit": start, "tool_events": other.events},
                    reason="idle", secret=b"synthetic-only")
    calls: list[tuple[str, str | None]] = []
    service = RepositoryRecommendations(data, max_per_kind=1, session_validator=_real_validator(calls))
    result = service.refresh(validate_sessions=True)
    # One (last failure, last pass) pair per (session, command): the final rerun, validated once.
    assert calls == [("ses_rerun", "rerun-1"), ("ses_other", "o-pass")]
    rows = [r for r in result["recommendations"] if r["kind"] == "session_task"]
    assert len(rows) == 1 and rows[0]["evidence"]["status"] == "verified"
    outcomes = {o["session_id"]: o for o in result["session_tasks"]["outcomes"]}
    assert outcomes["ses_other"]["reason"] == "no_session_changed_tests"
    # Cached by candidate key: the next scheduler run validates nothing again.
    again = service.refresh(validate_sessions=True)
    assert len(calls) == 2 and again["session_tasks"]["validated_now"] == 0


# ── P7-M4: session tasks ────────────────────────────────────────────────────────────────────


def test_workspace_changed_since_the_passing_check_is_skipped_and_not_revalidated(tmp_path: Path) -> None:
    data, start = _session_repo(tmp_path)
    _fix_session(data, start)
    _write(data.repo_root / "app.py", "def answer():\n    return 2  # edited after the passing check\n")
    calls: list[tuple[str, str | None]] = []
    service = RepositoryRecommendations(data, session_validator=_real_validator(calls))
    result = service.refresh(validate_sessions=True)
    assert [o["reason"] for o in result["session_tasks"]["outcomes"]] == ["workspace_changed_since_passing_check"]
    assert not [r for r in result["recommendations"] if r["kind"] == "session_task"]
    assert not (data.root / "session_tasks").exists()
    service.refresh(validate_sessions=True)
    assert len(calls) == 1


def test_brief_is_a_redacted_failure_summary_and_public_check_is_the_session_command(tmp_path: Path) -> None:
    data, start = _session_repo(tmp_path)
    repo = data.repo_root
    failing = FAIL_OUTPUT.replace('File "tests/test_app.py"', f'File "{repo}/tests/test_app.py"').replace(
        "AssertionError: 1 != 2", "AssertionError: 1 != 2\npassword=hunter2-never-in-a-brief")
    _fix_session(data, start, fail_output=failing)
    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=_mock_validate, assessor_factory=_Final)
    assert result["status"] == "verified", result
    brief = result["brief"]
    assert f"Failing command: `{COMMAND}`" in brief and "test_answer" in brief
    assert "AssertionError: 1 != 2" in brief and 'File "tests/test_app.py"' in brief
    assert str(repo) not in brief
    assert "self.assertEqual(answer(), 2)" not in brief  # hidden test source is not quoted
    assert "hunter2-never-in-a-brief" not in brief
    assert result["checks"] == [COMMAND] and result["checks_scope"] == "session_command"
    task = json.loads((Path(result["bundle"]) / "task.json").read_text())
    assert [c["command"] for c in task["checks"]] == [COMMAND]
    assert (Path(result["bundle"]) / "brief.md").read_text().strip() == brief.strip()


def test_a_session_command_naming_the_hidden_test_is_not_a_public_check(tmp_path: Path) -> None:
    data, start = _session_repo(tmp_path)
    command = "python3 -m unittest tests.test_app"
    _fix_session(data, start, command=command)
    result = validate_session_task(data, "ses_fix", command=command, validate_fn=_mock_validate, assessor_factory=_Final)
    assert result["status"] == "verified", result
    assert result["checks"] == ["test -d ."] and result["checks_scope"] == "workspace_only"


LONG_TEST = """import unittest
from app import answer


class Regression(unittest.TestCase):
    def test_answer(self):
        value = answer()
        self.assertIsInstance(value, int)
        self.assertGreater(value, 1)
        self.assertLess(value, 3)
        self.assertEqual(value, 2)
        self.assertNotEqual(value, 1)
        self.assertTrue(value % 2 == 0)
"""


@pytest.mark.parametrize("test,copy", [
    # Same test names, different body.
    (TEST, ("tests_old/regression_copy.py", "import unittest\n\nclass Old(unittest.TestCase):\n    def test_answer(self):\n"
                                            "        self.assertTrue(True)\n")),
    # More than 90% of the normalized lines, with the test renamed.
    (LONG_TEST, ("notes/session.txt", LONG_TEST.replace("def test_answer(self):", "def check_answer(self):"))),
])
def test_near_duplicate_of_a_hidden_test_in_the_start_tree_is_refused(tmp_path: Path, test: str,
                                                                      copy: tuple[str, str]) -> None:
    data, _ = _session_repo(tmp_path)
    _write(data.repo_root / copy[0], copy[1])
    _git(data.repo_root, "add", ".")
    _git(data.repo_root, "commit", "-qm", "copy in start")
    start = _git(data.repo_root, "rev-parse", "HEAD")
    _fix_session(data, start, test=test)
    result = validate_session_task(data, "ses_fix", command=COMMAND,
                                   validate_fn=lambda _: pytest.fail("leaking task executed"), assessor_factory=_Final)
    assert result["reason"] == "hidden_tests_near_duplicate_in_start"
    assert not (data.root / "session_tasks").exists()


def test_an_unrelated_start_test_is_not_a_leak(tmp_path: Path) -> None:
    data, _ = _session_repo(tmp_path)
    _write(data.repo_root / "tests/test_other.py", "import unittest\n\nclass Other(unittest.TestCase):\n"
                                                   "    def test_other(self):\n        self.assertEqual(1, 1)\n")
    _git(data.repo_root, "add", ".")
    _git(data.repo_root, "commit", "-qm", "other test")
    _fix_session(data, _git(data.repo_root, "rev-parse", "HEAD"))
    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=_mock_validate, assessor_factory=_Final)
    assert result["status"] == "verified", result


def test_rpc_refresh_never_validates_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import session_tasks
    from core.daily_workflows import workflow

    data, start = _session_repo(tmp_path)
    _fix_session(data, start)
    monkeypatch.setattr(session_tasks, "validate_session_task", lambda *a, **k: pytest.fail("RPC refresh validated"))
    app = SimpleNamespace(forced=None, data=data, directory=data.repo_root, lang_profile=SimpleNamespace(language="generic"))
    result = workflow(app, {"action": "recommend.refresh", "args": {}})
    assert result["session_tasks"]["pending_count"] == 1
    assert [p["command"] for p in result["session_tasks"]["pending_validation"]] == [COMMAND]


# ── P7-M2 and P7-M3: baselines and the lock ─────────────────────────────────────────────────


def test_an_edit_above_the_agents_block_keeps_refresh_select_and_rollback_working(data: RepoData, tmp_path: Path,
                                                                                pool: list[dict[str, str]]) -> None:
    stream = _stream(tmp_path, {"one": ONE, "two": TWO})
    before = _snapshot(stream)
    service = RepositoryRecommendations(data, max_new_harness=2, harness_interval_s=0)
    rows = _by_tree(_evaluate(service, stream, pool)["recommendations"])
    service.select(rows["one"]["id"], acknowledge_gate_model=True)
    agents = data.repo_root / "AGENTS.md"
    agents.write_bytes(b"# Added by the team above the EvoH block\n" + agents.read_bytes())
    result = _evaluate(service, stream, pool, recommendation_id=rows["two"]["id"])
    assert result["errors"] == []
    two = _by_tree(service.list())["two"]
    assert two["evidence"]["baseline_tree_hash"] == HT.tree_fingerprint(ONE)
    service.select(two["id"], acknowledge_gate_model=True)
    assert b"second rule" in agents.read_bytes() and b"first rule" not in agents.read_bytes()
    service.rollback()
    body = agents.read_bytes()
    assert body.startswith(b"# Added by the team above the EvoH block\n") and b"first rule" in body
    assert _snapshot(stream) == before


def _lesson(item_id: str, scope: str, *, cue: str = "Parser recovery", procedure: str = "Run the parser tests.",
            session: str = "session", grounded: bool = True, record_time: float = 10, application: int = 2) -> LessonRevision:
    env = BitemporalEnvelope(id=item_id, type="lesson", scope=scope, status=RecordStatus.ADMITTED,
                             record_time=record_time, valid_from_commit=None, valid_until_commit=None,
                             sources=(SourcePointer("check-1", "event", EvidenceClass.T0),),
                             executor_epoch="daily", harness_schema="evoh-b/v1",
                             channels=EvidenceChannels(application=application))
    return LessonRevision(envelope=env, cue=cue, procedure=procedure, domain="generic", task_type="daily",
                          judge_only=not grounded,
                          applicability=normalize_applicability({"daily_status": "active" if grounded else "pending",
                                                                "grounding": "passing_check" if grounded else "ungrounded",
                                                                "session_id": session, "capture_revision": "1"}))


def _admit(backend: ExplicitStoreBackend, lesson: LessonRevision) -> None:
    for p in lesson.envelope.sources:
        if not backend.store.has_pointer(p.pointer_id):
            backend.store.register_pointer(p.pointer_id, kind=p.kind, evidence_class=p.evidence_class)
    backend.store.admit_lesson(lesson)


def test_an_unknown_baseline_skips_only_harness_rows(data: RepoData, tmp_path: Path, pool: list[dict[str, str]]) -> None:
    stream = _stream(tmp_path, {"one": ONE, "two": TWO})
    _admit(ExplicitStoreBackend(stream / "state" / "v0001" / "experience_bank"), _lesson("stream-1", "evoh/exec/python"))
    service = RepositoryRecommendations(data, max_new_harness=2, harness_interval_s=0)
    service.select(_by_tree(_evaluate(service, stream, pool)["recommendations"])["one"]["id"], acknowledge_gate_model=True)
    agents = data.repo_root / "AGENTS.md"
    agents.write_bytes(agents.read_bytes().replace(b"first rule", b"team-edited rule"))
    _admit(data.backend, _lesson("daily-1", data.scope))
    result = service.refresh(stream_roots=[stream])
    assert [e["error_type"] for e in result["errors"]] == ["BaselineUnknown"]
    kinds = {r["kind"] for r in result["recommendations"]}
    assert {"daily_memory", "stream_lesson"} <= kinds


def test_gate_evaluation_runs_outside_the_lock_and_merges_by_row_and_baseline(data: RepoData, tmp_path: Path,
                                                                            pool: list[dict[str, str]]) -> None:
    stream = _stream(tmp_path, {"one": ONE, "two": TWO})
    service = RepositoryRecommendations(data, max_new_harness=2, harness_interval_s=0)
    rows = _by_tree(service.refresh(stream_roots=[stream])["recommendations"])
    _evaluate(service, stream, pool, recommendation_id=rows["two"]["id"])
    acted: dict[str, Any] = {}

    def operator_acts_during_replay(action: Callable[[], Any]) -> Callable[[gate.ReplayRequest], dict]:
        def runner(request: gate.ReplayRequest) -> dict:
            if not acted:
                fd = os.open(service.root / ".lock", os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if a refresh held the lock
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)
                acted["result"] = action()
            return executor(request)
        return runner

    # The operator applies `two` while `one` is being evaluated against h0: that baseline is gone.
    report = _evaluate(service, stream, pool, recommendation_id=rows["one"]["id"],
                       runner=operator_acts_during_replay(lambda: service.select(rows["two"]["id"],
                                                                                 acknowledge_gate_model=True)))["gates"]
    assert acted["result"]["status"] == "selected"
    assert [g["merged"] for g in report] == ["stale_baseline_changed"]
    assert _by_tree(service.list())["one"]["evidence"]["evidence_level"] == "none"  # nothing merged
    # The operator rejects `one` while it is evaluated against `two`: the decision wins.
    acted.clear()
    report = _evaluate(service, stream, pool, recommendation_id=rows["one"]["id"],
                       runner=operator_acts_during_replay(lambda: service.reject(rows["one"]["id"], reason="not now")))["gates"]
    assert [g["merged"] for g in report] == ["stale_row_decided"]
    one = next(r for r in service.list(include_decided=True) if r["id"] == rows["one"]["id"])
    assert one["status"] == "rejected" and one["evidence"]["evidence_level"] == "none"


def test_a_failed_switch_is_refused_before_the_current_harness_is_touched(data: RepoData, tmp_path: Path,
                                                                        pool: list[dict[str, str]]) -> None:
    clash = {"systemprompt.md": "Check second rule.\n", "scripts/helper.py": "print('help')\n"}
    stream = _stream(tmp_path, {"one": ONE, "clash": clash})
    service = RepositoryRecommendations(data, max_new_harness=2, harness_interval_s=0)
    rows = _by_tree(_evaluate(service, stream, pool)["recommendations"])
    service.select(rows["one"]["id"], acknowledge_gate_model=True)
    _evaluate(service, stream, pool, recommendation_id=rows["clash"]["id"])
    journal = json.loads((data.repo_root / ".evoh" / "daily_apply.json").read_text())
    agents = (data.repo_root / "AGENTS.md").read_bytes()
    _write(data.repo_root / "scripts" / "helper.py", "# the team's own helper\n")
    history = json.loads((service.root / "state.json").read_text())["history"]
    with pytest.raises(ValueError, match="overwrite an existing file"):
        service.select(rows["clash"]["id"], acknowledge_gate_model=True)
    assert json.loads((data.repo_root / ".evoh" / "daily_apply.json").read_text())["transaction_id"] == journal["transaction_id"]
    assert (data.repo_root / "AGENTS.md").read_bytes() == agents
    assert (data.repo_root / "scripts" / "helper.py").read_text() == "# the team's own helper\n"
    assert json.loads((service.root / "state.json").read_text())["history"] == history


# ── Lows ────────────────────────────────────────────────────────────────────────────────────


def _cli(*argv: str) -> dict[str, Any]:
    from core.recommend_cli import add_recommend_commands

    parser = argparse.ArgumentParser()
    add_recommend_commands(parser.add_subparsers())
    args = parser.parse_args(list(argv))
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert args.func(args) == 0
    return json.loads(out.getvalue())


def test_cli_refresh_uses_configured_bounds_and_the_repository_language(data: RepoData, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    (data.repo_root / "pyproject.toml").write_text("[project]\nname = 'repo'\n")
    stream = _stream(tmp_path, {"one": ONE})
    bank = ExplicitStoreBackend(stream / "state" / "v0001" / "experience_bank")
    _admit(bank, _lesson("py-lesson", "evoh/exec/python", cue="Python packaging"))
    # Ranked higher, so without the language filter it would be the one recommendation shown.
    _admit(bank, _lesson("java-lesson", "evoh/exec/java", cue="Maven packaging", application=10))
    for i in range(3):
        _admit(data.backend, _lesson(f"daily-{i}", data.scope, cue=f"Daily cue {i}"))
    config = tmp_path / "evoh.toml"
    config.write_text(f"[recommendations]\nmax_per_kind = 1\nstream_roots = [{json.dumps(str(stream))}]\n")
    monkeypatch.setenv("EVOH_CONFIG", str(config))
    out = _cli("recommend", "refresh", "--repo", str(data.repo_root), "--data-root", str(data.data_root))
    kinds = Counter(r["kind"] for r in out["recommendations"])
    assert kinds["daily_memory"] == 1  # the configured bound, not the default 5
    assert [r["title"] for r in out["recommendations"] if r["kind"] == "stream_lesson"] == ["Python packaging"]


def test_personal_promotion_copies_a_repository_lesson_with_its_language(data: RepoData, tmp_path: Path) -> None:
    from core.repo_memory import retrieve_personal

    (data.repo_root / "pyproject.toml").write_text("[project]\nname = 'repo'\n")
    _admit(data.backend, _lesson("daily-keep", data.scope, cue="Parser recovery"))
    source_before = _snapshot(data.root / "memory")
    out = _cli("recommend", "personal", "daily-keep", "--repo", str(data.repo_root), "--data-root", str(data.data_root))
    personal_id = out["result"]["item_id"]
    copied = ExplicitStoreBackend(data.data_root / "daily" / "personal", readonly=True).store.get_lesson(personal_id)
    meta = copied.applicability_dict()
    assert meta["language"] == "python" and meta["source_lesson_id"] == "daily-keep" and meta["memory_level"] == "personal"
    assert _snapshot(data.root / "memory") == source_before
    python_repo, java_repo = tmp_path / "py", tmp_path / "java"
    python_repo.mkdir()
    java_repo.mkdir()
    (python_repo / "setup.py").write_text("")
    (java_repo / "pom.xml").write_text("<project/>\n")
    assert personal_id in {i.item_id for i in retrieve_personal(python_repo, "parser recovery", data.data_root, as_of_time=1e12)}
    assert personal_id not in {i.item_id for i in retrieve_personal(java_repo, "parser recovery", data.data_root, as_of_time=1e12)}
    service = RepositoryRecommendations(data)
    service.retract(out["id"])
    assert personal_id not in {i.item_id for i in retrieve_personal(python_repo, "parser recovery", data.data_root, as_of_time=1e12)}
    with pytest.raises(ValueError, match="no active repository lesson"):
        service.promote_personal("missing-lesson")


def test_contradiction_is_computed_for_a_cross_session_supersession(data: RepoData) -> None:
    prior = _lesson("c-1", data.scope, cue="Lockfile refresh", procedure="Delete the lockfile first.", session="ses-a")
    _admit(data.backend, prior)
    # Daily distillation's cross-session update: the owner's session_id stays, the updater is recorded.
    meta = {**prior.applicability_dict(), "updated_by_session": "ses-b", "updated_by_revision": "1"}
    update = replace(prior, procedure="Keep the lockfile; run npm ci.", applicability=normalize_applicability(meta),
                     envelope=replace(prior.envelope, id="c-2", supersedes="c-1", record_time=12))
    data.backend.store.update_lesson("c-1", update)
    _admit(data.backend, _lesson("d-1", data.scope, cue="Parser recovery", session="ses-a"))
    rows = {r["provenance"]["item_id"]: r for r in RepositoryRecommendations(data).refresh()["recommendations"]
            if r["kind"] == "daily_memory"}
    assert rows["c-2"]["evidence"]["contradiction"] == {"kind": "supersedes_other_session", "supersedes": "c-1",
                                                        "other_session_id": "ses-a", "updated_by_session": "ses-b"}
    assert rows["c-2"]["provenance"]["contradiction"] == rows["c-2"]["evidence"]["contradiction"]
    assert rows["d-1"]["evidence"]["contradiction"] is None
    assert rows["c-2"]["rank"] < rows["d-1"]["rank"]  # a contradicted lesson ranks below an uncontested one


ARCHIVE_TREE = {
    "guardrails.md": "- Reproduce the reported failure through the named entry point before editing.\n"
                     "- When a fix touches an overloaded API, load the `repro-first` skill.\n",
    "skills/repro-first/SKILL.md": "---\nname: repro-first\ndescription: reproduce first\n---\nRun the narrowest failing test.\n",
}


def _archive(root: Path) -> str:
    from core.archive import HarnessArchive

    arch = HarnessArchive(root)
    ent, _ = arch.submit_derived_candidate(source_tree=dict(ARCHIVE_TREE), origin_task_id="t1", origin_group_id="g1",
                                           splitter_fn=lambda files: [])
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[1.0, 1.0])
    arch.promote_block_candidates("b0")
    return ent.tree_id


def test_promote_daily_accepts_only_a_receipted_gate_record_for_the_same_tree(tmp_path: Path) -> None:
    from core.archive import HarnessArchive
    from core.cli import main as evoh_cli_main

    root = tmp_path / "archive"
    tree_id = _archive(root)
    tree = dict(HarnessArchive(root).entries[tree_id].tree)
    data_root = tmp_path / "data"
    context = gate.GateContext(root=data_root / "repos" / "repo-key" / "recommendations",
                               receipt_key=gate.receipt_key_path(data_root), repository_key="repo-key")
    gates = context.root / "gates"
    record = gate.evaluate(tree, tree_id=tree_id, baseline_tree={}, task_pool=make_pool(tmp_path / "tasks"),
                           runner=executor, context=context)
    assert (record["evidence_level"], record["state"]) == ("non_inferior", "final")
    path = gates / record["evidence_key"][:32] / "record.json"
    base = ["archive", "promote-daily", "--root", str(root), "--tree-id", tree_id, "--data-root", str(data_root),
            "--operator-approved"]
    # A hand-written copy without the receipt, a tampered record, and another tree's record are refused.
    copy = tmp_path / "copy" / "record.json"
    _json(copy, record)
    tampered = json.loads(path.read_text())
    tampered["looks"][0]["p_ni"] = 0.0
    (tmp_path / "tampered").mkdir()
    _json(tmp_path / "tampered" / "record.json", tampered)
    (tmp_path / "tampered" / "receipt.json").write_bytes((path.parent / "receipt.json").read_bytes())
    other = gate.evaluate(dict(ARCHIVE_TREE, **{"guardrails.md": "- Other rule.\n"}), tree_id=tree_id, baseline_tree={},
                          task_pool=make_pool(tmp_path / "t2"), runner=executor, context=context)
    insufficient = gate.evaluate(tree, tree_id=tree_id, baseline_tree={}, task_pool=make_pool(tmp_path / "t3", hard=True),
                                 runner=executor, context=context)
    for evidence, message in ((copy, "core/gate.py"), (tmp_path / "tampered" / "record.json", "unverified"),
                              (gates / other["evidence_key"][:32] / "record.json", "unverified"),
                              (gates / insufficient["evidence_key"][:32] / "record.json", "non_inferior")):
        with pytest.raises(PermissionError, match=message):
            evoh_cli_main([*base, "--gate-evaluation", str(evidence)])
    assert HarnessArchive(root).daily_champion_id is None
    assert evoh_cli_main([*base, "--gate-evaluation", str(path)]) == 0
    arch = HarnessArchive(root)
    assert arch.daily_champion_id == tree_id
    promoted = arch.daily_promotions[-1]["gate_evaluation"]
    assert promoted["evidence_level"] == "non_inferior"
    assert promoted["computed_gate"]["record_sha256"] == gate.digest(record)
    # The recorded id resolves through the data root, with the same verification.
    second = tmp_path / "archive-2"
    second_id = _archive(second)
    assert second_id == tree_id
    assert evoh_cli_main(["archive", "promote-daily", "--root", str(second), "--tree-id", tree_id, "--data-root",
                          str(data_root), "--gate-evidence-id", record["gate_evaluation_id"], "--operator-approved"]) == 0
    assert HarnessArchive(second).daily_champion_id == tree_id
