"""Session task extraction: real Git/sandbox evidence, plus fault-injected boundaries.

Every repository/capture is synthetic DEV data under pytest's temporary root.
No model/provider, host-session scan, recorded stream or held-out bundle is used.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
import stat
import subprocess
import time
from types import SimpleNamespace

import pytest

from core.daily import RepoData, _append_jsonl, capture_session, distill_pending
from core.kernel_sandbox import KernelSandboxUnavailable, sandbox_mode
from core.recommend import RepositoryRecommendations, run_evaluation_job
from core.session_tasks import RUNNER_NAME, snapshot_start, validate_session_task
from tests.support.daily_session import FAIL_OUTPUT, PASS_OUTPUT, DailySession as _Session


COMMAND = "python3 -m unittest discover -s tests"
TEST = """import unittest
from app import answer

class Regression(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(answer(), 2)
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def _fixture(tmp_path: Path, *, initial: int = 1, final: int = 2, test: str = TEST,
             split: str = "DEV", original_test: str | None = None, duplicate_test: bool = False,
             before_pass: object = None) -> tuple[RepoData, str, list[dict]]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Synthetic Test")
    _git(repo, "config", "user.email", "synthetic@example.invalid")
    _write(repo / "app.py", f"def answer():\n    return {initial}\n")
    _write(repo / ".gitignore", "__pycache__/\n")
    if original_test is not None:
        _write(repo / "tests/test_app.py", original_test)
    if duplicate_test:
        _write(repo / "public_copy.txt", test)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "synthetic start")
    start = _git(repo, "rev-parse", "HEAD")
    data = RepoData(repo, tmp_path / "data").ensure()
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "ses_fix", "split": split, "block": "synthetic-dev"})
    session = _Session(data, "ses_fix")
    _write(repo / "tests/test_app.py", test)
    session.tool("new-test", "write", {"filePath": str(repo / "tests/test_app.py")})
    session.tool("failure", "bash", {"command": COMMAND}, FAIL_OUTPUT, 1)
    _write(repo / "app.py", f"def answer():\n    return {final}\n")
    session.tool("fix", "edit", {"filePath": str(repo / "app.py")})
    if callable(before_pass):
        before_pass(repo)
    session.tool("success", "bash", {"command": COMMAND}, PASS_OUTPUT, 0)
    session.save()
    events = session.events
    result = capture_session(data, "ses_fix", {"start_commit": start, "head_commit": start,
                            "tool_events": events, "messages": [{"role": "user", "text": "Repair the regression", "at": 0}]},
                             reason="idle", secret=b"synthetic-only", now=time.time() - 10)
    assert result.stored
    return data, start, events


def _real_sandbox() -> None:
    try:
        sandbox_mode()
    except KernelSandboxUnavailable as exc:
        pytest.skip(str(exc))


def _count(*, failed: int = 1, total: int = 1, executed: bool = True, secret: str = "") -> str:
    return secret + "\nEVOH_SESSION_RESULT=" + json.dumps({"executed": executed, "total": total,
             "failed": failed, "passed": failed == 0 and total > 0, "skipped": 0})


def _mock_validate(bundle: Path) -> dict:
    return {"ok": True, "acceptance": {"score": 0, "verdict": "semantic_failure", "exit_code": 1,
                                       "tail": _count()}}


class _Final:
    def __init__(self, *, profile: object, details: dict | None = None) -> None:
        self.details = details or {"score": 1, "exit_code": 0, "timed_out": False, "infrastructure": False,
                                   "tail": _count(failed=0)}

    def assess_hidden(self, spec: object, candidate: Path) -> object:
        return SimpleNamespace(verdict="complete", details=self.details)


def test_real_sandbox_measures_headroom_and_keeps_hidden_tests_private(tmp_path: Path) -> None:
    _real_sandbox()
    data, start, events = _fixture(tmp_path)
    before = _snapshot(data.repo_root)
    by_id = {event["event_id"]: event for event in events}
    result = validate_session_task(data, "ses_fix", command=COMMAND, failure=by_id["failure"], success=by_id["success"])
    assert result["status"] == "verified", result
    assert result["headroom"] is True and result["validation"]["valid"] is True and result["leak_check"] is True
    assert result["start_commit"] == start
    assert result["start_outcome"]["counts"] == {"executed": True, "failed": 1, "passed": False, "skipped": 0, "total": 1}
    assert result["final_outcome"]["counts"]["passed"] is True
    hidden, public = Path(result["hidden"]), Path(result["start_workspace"])
    assert (hidden / "tests/test_app.py").read_text() == TEST
    assert (hidden / RUNNER_NAME).is_file()
    assert not (public / "tests/test_app.py").exists()
    assert not (public / RUNNER_NAME).exists()
    assert hidden.is_relative_to(data.root) and not hidden.is_relative_to(public)
    assert not (Path(result["bundle"]) / "workspace/tests/test_app.py").exists()
    assert _snapshot(data.repo_root) == before  # includes index/ODB/worktree: no stash, no hooks
    for path in (data.root / "session_tasks").rglob("*"):
        assert not stat.S_IMODE(path.stat().st_mode) & 0o077


def test_changed_existing_session_tests_are_hidden_but_original_tests_remain_public(tmp_path: Path) -> None:
    _real_sandbox()
    original = TEST.replace("answer(), 2", "answer(), 1")
    data, _, _ = _fixture(tmp_path, original_test=original)
    result = validate_session_task(data, "ses_fix", command=COMMAND)
    assert result["headroom"] is True, result
    assert (Path(result["start_workspace"]) / "tests/test_app.py").read_text() == original
    assert (Path(result["hidden"]) / "tests/test_app.py").read_text() == TEST


@pytest.mark.parametrize("split", ["HOLDOUT", "VAULT", "PROSPECTIVE", "unknown"])
def test_non_dev_routing_happens_before_any_capture_or_session_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, split: str) -> None:
    data, _, _ = _fixture(tmp_path, split=split)
    before = _snapshot(data.root)
    monkeypatch.setattr(data, "capture_revisions", lambda _: pytest.fail("capture enumeration before DEV routing"))
    monkeypatch.setattr(data, "load_session", lambda _: pytest.fail("session content before DEV routing"))
    assert validate_session_task(data, "ses_fix", command=COMMAND)["reason"] == "session_not_unambiguously_dev"
    assert _snapshot(data.root) == before


def test_conflicting_split_metadata_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data, _, _ = _fixture(tmp_path)
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "ses_fix", "split": "HOLDOUT"})
    monkeypatch.setattr(data, "capture_revisions", lambda _: pytest.fail("conflicting split opened capture"))
    assert validate_session_task(data, "ses_fix", command=COMMAND)["headroom"] is None


def test_no_headroom_requires_an_actual_start_pass(tmp_path: Path) -> None:
    _real_sandbox()
    data, _, _ = _fixture(tmp_path, initial=2)
    result = validate_session_task(data, "ses_fix", command=COMMAND)
    assert result["headroom"] is False and result["status"] == "no_headroom"
    assert result["start_outcome"]["counts"]["passed"] is True
    assert "final_outcome" not in result


def test_failed_final_state_is_not_a_verified_fix(tmp_path: Path) -> None:
    _real_sandbox()
    data, _, _ = _fixture(tmp_path, final=3)
    result = validate_session_task(data, "ses_fix", command=COMMAND)
    assert result["status"] == "final_state_failed"
    assert result["headroom"] is None and not result["validation"]["valid"]
    assert result["final_outcome"]["counts"]["failed"] == 1


@pytest.mark.parametrize("body", ["# no executable tests\n", TEST.replace("class Regression", "@unittest.skip('not run')\nclass Regression")])
def test_zero_tests_or_all_skipped_are_unknown_not_false_headroom(tmp_path: Path, body: str) -> None:
    _real_sandbox()
    data, _, _ = _fixture(tmp_path, test=body)
    result = validate_session_task(data, "ses_fix", command=COMMAND)
    assert result["status"] == "unknown", result
    assert result["headroom"] is None


def test_missing_sandbox_is_recorded_unknown_and_cached_without_raw_exception(tmp_path: Path) -> None:
    data, _, _ = _fixture(tmp_path)
    calls = []

    def unavailable(bundle: Path) -> dict:
        calls.append(bundle)
        raise KernelSandboxUnavailable("password=do-not-save-this-value")

    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=unavailable)
    assert result["headroom"] is None and result["status"] == "unknown"
    assert result["error_type"] == "KernelSandboxUnavailable"
    again = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=unavailable)
    assert again["execution_id"] == result["execution_id"] and len(calls) == 1
    assert not any(b"do-not-save-this-value" in p.read_bytes() for p in (data.root / "session_tasks").rglob("*") if p.is_file())


@pytest.mark.parametrize("stage", ["start", "final"])
def test_timeouts_are_unknown_and_never_accepted_as_fail_to_pass(tmp_path: Path, stage: str) -> None:
    data, _, _ = _fixture(tmp_path)

    def validate(bundle: Path) -> dict:
        report = _mock_validate(bundle)
        if stage == "start":
            report["acceptance"]["verdict"] = "timeout"
        return report

    def factory(**kwargs: object) -> _Final:
        return _Final(**kwargs, details={"score": 1, "tail": _count(failed=0), "timed_out": stage == "final"})

    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=validate, assessor_factory=factory)
    assert result["status"] == "unknown" and result["headroom"] is None


def test_hidden_content_duplicate_anywhere_in_start_is_refused_before_execution(tmp_path: Path) -> None:
    data, _, _ = _fixture(tmp_path, duplicate_test=True)
    result = validate_session_task(data, "ses_fix", command=COMMAND,
                                   validate_fn=lambda _: pytest.fail("leaking task executed"))
    assert result["reason"] == "hidden_tests_leak_into_start"
    assert not (data.root / "session_tasks").exists()


def test_only_session_edited_new_tests_are_extracted_and_unrelated_untracked_files_are_not_read(tmp_path: Path) -> None:
    def unrelated(repo: Path) -> None:
        # Present when the session's passing check ran, but never touched by the session.
        _write(repo / "unrelated-private.txt", "password=do-not-copy-unrelated")
        _write(repo / "tests/test_unrelated.py", "raise RuntimeError('unrelated')\n")

    data, _, _ = _fixture(tmp_path, before_pass=unrelated)
    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=_mock_validate, assessor_factory=_Final)
    assert result["headroom"] is True, result
    assert result["test_files"] == ["tests/test_app.py"]
    assert not (Path(result["start_workspace"]).parent / "final/unrelated-private.txt").exists()
    assert not (Path(result["hidden"]) / "tests/test_unrelated.py").exists()


def test_tracked_secret_or_symlink_is_refused_before_persistence(tmp_path: Path) -> None:
    data, _, _ = _fixture(tmp_path)
    _write(data.repo_root / "settings.txt", "password=never-persist-this-value")
    _git(data.repo_root, "add", "settings.txt")
    result = validate_session_task(data, "ses_fix", command=COMMAND)
    assert result["reason"] == "source_needs_redaction"
    assert not (data.root / "session_tasks").exists()

    def symlinked(repo: Path) -> None:
        (repo / "app.py").unlink()
        (repo / "app.py").symlink_to(tmp_path / "outside.py")

    second, _, _ = _fixture(tmp_path / "second", before_pass=symlinked)
    assert validate_session_task(second, "ses_fix", command=COMMAND)["reason"] == "symlink_source_needs_review"
    assert not (second.root / "session_tasks").exists()


def test_cache_is_content_bound_and_modified_private_artifacts_are_not_overwritten(tmp_path: Path) -> None:
    data, _, _ = _fixture(tmp_path)
    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=_mock_validate, assessor_factory=_Final)
    _write(Path(result["hidden"]) / "tests/test_app.py", "operator changed private test\n")
    again = validate_session_task(data, "ses_fix", command=COMMAND,
                                  validate_fn=lambda _: pytest.fail("mutated cache silently rerun"), assessor_factory=_Final)
    assert again["reason"] == "validation_artifact_changed"
    assert (Path(result["hidden"]) / "tests/test_app.py").read_text() == "operator changed private test\n"


def test_mock_outputs_are_redacted_before_return_and_private_persistence(tmp_path: Path) -> None:
    data, _, _ = _fixture(tmp_path)

    def validate(bundle: Path) -> dict:
        result = _mock_validate(bundle)
        result["acceptance"]["tail"] = _count(secret="password=never-store-the-output")
        return result

    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=validate, assessor_factory=_Final)
    assert result["headroom"] is True
    assert "never-store-the-output" not in json.dumps(result)
    assert not any(b"never-store-the-output" in p.read_bytes() for p in (data.root / "session_tasks").rglob("*") if p.is_file())


def test_exact_start_snapshot_preserves_tracked_dotfiles_and_dispatch_v2_digest(tmp_path: Path) -> None:
    from core.dispatch import _verify_snapshot

    data, _, _ = _fixture(tmp_path)
    result = validate_session_task(data, "ses_fix", command=COMMAND, validate_fn=_mock_validate, assessor_factory=_Final)
    assert result["headroom"] is True, result
    destination = tmp_path / "frozen-draft-solver"
    snapshot = snapshot_start(result, destination)
    assert snapshot["schema"] == "evoh.working_snapshot/v2"
    assert (destination / ".gitignore").read_text() == "__pycache__/\n"
    assert not (destination / "tests/test_app.py").exists()
    _verify_snapshot(destination, snapshot)
    _verify_snapshot(Path(result["hidden_dir"]), result["hidden_snapshot"])
    assert result["hidden_digest"] == result["hidden_snapshot"]["sha256"]


@pytest.mark.parametrize("language", ["node", "go"])
def test_real_sandbox_native_test_counts_are_measured_not_exit_only(tmp_path: Path, language: str) -> None:
    _real_sandbox()
    if not shutil.which(language):
        pytest.skip(f"{language} is unavailable")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Synthetic Test")
    _git(repo, "config", "user.email", "synthetic@example.invalid")
    if language == "node":
        source, test_path = "app.js", "tests/answer.test.js"
        old, new = "module.exports = () => 1;\n", "module.exports = () => 2;\n"
        body = ("const test = require('node:test'); const assert = require('node:assert/strict');\n"
                "const answer = require('../app'); test('answer', () => assert.equal(answer(), 2));\n")
        command = "node --test tests/answer.test.js"
        environment = None
    else:
        source, test_path = "app.go", "answer_test.go"
        old, new = "package answer\nfunc Answer() int { return 1 }\n", "package answer\nfunc Answer() int { return 2 }\n"
        _write(repo / "go.mod", "module example.invalid/answer\n\ngo 1.20\n")
        body = 'package answer\nimport "testing"\nfunc TestAnswer(t *testing.T) { if Answer() != 2 { t.Fatal("incorrect answer") } }\n'
        command = "go test ./..."
        environment = {"env": {"GOCACHE": "/tmp/go-cache", "GOPATH": "/tmp/go-path", "GOPROXY": "off", "GOSUMDB": "off",
                                "GOTOOLCHAIN": "local", "CGO_ENABLED": "0"}}
    _write(repo / source, old)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "synthetic native start")
    start = _git(repo, "rev-parse", "HEAD")
    data = RepoData(repo, tmp_path / "data").ensure()
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "ses_native", "split": "DEV", "block": "synthetic"})
    session = _Session(data, "ses_native")
    _write(repo / test_path, body)
    session.tool("edit-test", "write", {"filePath": test_path})
    if language == "node":
        # Belief does not recognize `node --test`; inject its checks with the same event/state binding.
        session.synthetic_check("f", command, "failed", "not ok 1 - answer\n# tests 1\n# pass 0\n# fail 1\n")
    else:
        session.tool("f", "bash", {"command": command},
                     "--- FAIL: TestAnswer (0.00s)\n    answer_test.go:3: incorrect answer\nFAIL\n"
                     "FAIL\texample.invalid/answer\t0.002s\nFAIL\n", 1)
    _write(repo / source, new)
    session.tool("fix", "edit", {"filePath": source})
    if language == "node":
        session.synthetic_check("p", command, "passed", "ok 1 - answer\n# tests 1\n# pass 1\n# fail 0\n")
    else:
        session.tool("p", "bash", {"command": command}, "ok  \texample.invalid/answer\t0.002s\n", 0)
    session.save()
    capture_session(data, "ses_native", {"start_commit": start, "head_commit": start, "tool_events": session.events},
                     reason="idle", secret=b"synthetic-only")
    result = validate_session_task(data, "ses_native", command=command, environment=environment)
    assert result["status"] == "verified", result
    assert result["start_outcome"]["counts"]["failed"] == 1
    assert result["final_outcome"]["counts"]["total"] == 1


def test_real_production_refresh_select_draft_confirm_preserves_hidden_acceptance(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B5→B2: only queue publication is stubbed; all extraction/checks are real."""
    from core import task_cli
    from core.dispatch import _verify_snapshot, confirm_dispatch
    from core.lang_profiles import load_profile
    from core.records import SplitKind
    from core.task_spec import CommandTaskAssessor, check_solver_view, load_command_task
    from core.user_manifest import load_split_index

    _real_sandbox()
    data, start, _ = _fixture(tmp_path)
    data.save_session("ses_fix", {**data.load_session("ses_fix"), "start_commit": start})
    source_before = _snapshot(data.repo_root)
    service = RepositoryRecommendations(data)
    # An operator/RPC refresh never executes validation; it reports the candidate as pending.
    listed = service.refresh()
    assert [p["command"] for p in listed["session_tasks"]["pending_validation"]] == [COMMAND]
    assert not any(row["kind"] == "session_task" for row in listed["recommendations"])
    assert not (data.root / "session_tasks").exists()
    # The scheduler's recommend job validates it (real session_tasks.validate_session_task).
    job = run_evaluation_job({"repo": str(data.repo_root), "data_root": str(data.data_root)}, cap_usd=1,
                             settings={"stream_roots": []})
    assert job["session_tasks"]["validated_now"] == 1 and job["status"] == "evaluated"
    rows = service.refresh()["recommendations"]
    recommendation = next(row for row in rows if row["kind"] == "session_task")
    assert recommendation["evidence"]["status"] == "verified"
    assert recommendation["evidence"]["start_commit"] == start
    assert recommendation["evidence"]["checks"] == [COMMAND]  # the session's own failing command is public
    assert "Failing command: `" + COMMAND + "`" in recommendation["evidence"]["brief"]
    assert not (data.root / "dispatch").exists()  # validation never drafts/queues

    with monkeypatch.context() as draft_only:
        draft_only.setattr(task_cli, "validate_command_task", lambda *a, **k: pytest.fail("selection executed task commands"))
        selected = service.select(recommendation["id"])
    draft = selected["result"]
    assert draft["state"] == "draft" and draft["validation"]["status"] == "not_run"
    assert draft["environment"] == recommendation["evidence"]["environment"]
    # Dispatch re-records the frozen start state in its v3 snapshot format (P5); the bytes are the measured ones.
    assert draft["snapshot"]["sha256"] == recommendation["evidence"]["start_snapshot"]["sha256"]
    assert draft["snapshot"]["source_schema"] == recommendation["evidence"]["start_snapshot"]["schema"]
    assert draft["hidden_snapshot"]["sha256"] == recommendation["evidence"]["hidden_snapshot"]["sha256"]
    assert draft["hidden_snapshot"]["sha256"] == draft["source"]["hidden_digest"]
    assert draft["source"]["headroom_evidence"]["hidden_digest"] == draft["source"]["hidden_digest"]
    assert draft["review_digest"]
    draft_root = data.root / "dispatch" / draft["id"]
    _verify_snapshot(draft_root / "snapshot", draft["snapshot"])
    _verify_snapshot(draft_root / "hidden", draft["hidden_snapshot"])
    assert (draft_root / "snapshot/.gitignore").is_file()  # exact tracked-dotfile start copy
    assert not (draft_root / "snapshot/tests/test_app.py").exists()
    assert not (draft_root / "snapshot" / RUNNER_NAME).exists()
    hidden_bytes = {p.read_bytes() for p in (draft_root / "hidden").rglob("*") if p.is_file()}
    assert not any(p.read_bytes() in hidden_bytes for p in (draft_root / "snapshot").rglob("*") if p.is_file())
    assert (draft_root / "hidden/tests/test_app.py").read_text() == TEST

    # Freezing is meaningful: later changes to the evaluator's original private
    # copy cannot alter the reviewed draft or its eventual task bundle.
    _write(Path(recommendation["evidence"]["hidden_dir"]) / "tests/test_app.py", "raise RuntimeError('changed original')\n")
    queued = []

    class Scheduler:
        def enqueue(self, kind: str, payload: dict, **kwargs: object) -> dict:
            queued.append((kind, payload, kwargs))
            return {"id": "synthetic-job", "state": "queued"}

    result = confirm_dispatch(data, draft["id"], operator_confirmed=True,
                              expected_review_digest=draft["review_digest"], scheduler=Scheduler())
    assert result["state"] == "queued" and result["result_applied"] is False
    assert result["validation"]["ok"] is True
    assert result["validation"]["acceptance"]["score"] == 0  # measured failing start, not a model claim
    assert len(queued) == 1 and queued[0][0] == "dispatch"
    assert queued[0][2]["confirmed"] is True
    assert queued[0][2]["idempotency_key"] == "dispatch:" + draft["id"]
    bundle = Path(result["bundle"])
    assert (bundle / "hidden/tests/test_app.py").read_text() == TEST
    assert not (bundle / "workspace/tests/test_app.py").exists()
    assert not (bundle / "workspace" / RUNNER_NAME).exists()
    spec = load_command_task(bundle, group_id="synthetic", split=SplitKind.DEV)
    assert check_solver_view(spec, spec.public.workspace_dir) == []
    final_workspace = Path(recommendation["evidence"]["start_workspace"]).parent / "final"
    final = CommandTaskAssessor(profile=load_profile("generic")).assess_hidden(spec, final_workspace)
    assert final.details["score"] == 1  # the actual queued bundle accepts the measured fix
    assert load_split_index([Path(result["manifest"])]).get(bundle.name).split == SplitKind.DEV
    assert _snapshot(data.repo_root) == source_before


def test_real_production_confirm_refuses_changed_frozen_hidden_before_queue_publication(tmp_path: Path) -> None:
    from core.dispatch import confirm_dispatch

    _real_sandbox()
    data, _, _ = _fixture(tmp_path)
    service = RepositoryRecommendations(data)
    recommendation = next(r for r in service.refresh(validate_sessions=True)["recommendations"] if r["kind"] == "session_task")
    draft = service.select(recommendation["id"])["result"]
    _write(data.root / "dispatch" / draft["id"] / "hidden/tests/test_app.py", "# changed after review\n")

    class Scheduler:
        def enqueue(self, *args: object, **kwargs: object) -> None:
            pytest.fail("changed hidden acceptance reached the queue")

    with pytest.raises(ValueError, match="snapshot changed"):
        confirm_dispatch(data, draft["id"], operator_confirmed=True,
                         expected_review_digest=draft["review_digest"], scheduler=Scheduler())


def test_learning_format_pending_selection_retraction_and_revision_correction(tmp_path: Path) -> None:
    """Exercise the learning agent's actual applicability records, not a sidefile fixture."""
    data, _, events = _fixture(tmp_path)
    now = time.time()
    report = distill_pending(data, lambda system, user: (json.dumps({"lessons": [
        {"cue": "pending parser guidance", "procedure": "Run parser checks before changing input handling.", "evidence": ["failure"]},
        {"cue": "grounded parser recovery", "procedure": "Re-run parser checks after the repair.", "evidence": ["failure", "success"]},
    ]}), 0), cap_usd_per_day=10, now=now)
    assert report["consolidation"]["admitted"] == 2
    service = RepositoryRecommendations(data, session_validator=lambda *args, **kwargs: {})
    rows = service.refresh()["recommendations"]
    pending = next(r for r in rows if r["kind"] == "daily_memory" and r["status"] == "pending")
    active = next(r for r in rows if r["kind"] == "daily_memory" and r["status"] == "admitted")
    assert pending["provenance"]["revision"] == "1"
    assert active["evidence"]["grounded"] is True
    found = data.backend.retrieve_as_of("parser guidance", scopes=[data.scope], as_of_time=now + 10)
    assert "pending parser guidance" not in {p.cue for p in found}
    service.select(pending["id"])
    assert "pending parser guidance" in {p.cue for p in data.backend.retrieve_as_of("parser guidance", scopes=[data.scope], as_of_time=now + 10)}
    service.retract(pending["id"])
    assert "pending parser guidance" not in {p.cue for p in data.backend.retrieve_as_of("parser guidance", scopes=[data.scope], as_of_time=now + 10)}
    # A new capture revision retires the old active lesson explicitly. Refresh must stop
    # presenting that old admitted recommendation as still current.
    capture_session(data, "ses_fix", {"tool_events": events, "correction": "new revision"},
                     reason="idle", secret=b"synthetic-only", now=now + 1)
    distill_pending(data, lambda system, user: (json.dumps({"lessons": [
        {"cue": "revised parser guidance", "procedure": "Check revised parser input handling.", "evidence": ["failure"]},
    ], "retire": [p["id"] for p in json.loads(user.rsplit("[PRIOR REVISION LESSONS] ", 1)[1])
                  if p["cue"] == "grounded parser recovery"]}), 0), cap_usd_per_day=10, now=now + 2)
    current = service.refresh()["recommendations"]
    assert active["id"] not in {r["id"] for r in current}
    assert next(r for r in service.list(include_decided=True) if r["id"] == active["id"])["status"] == "superseded"
    with pytest.raises(ValueError):
        service.select(active["id"])
