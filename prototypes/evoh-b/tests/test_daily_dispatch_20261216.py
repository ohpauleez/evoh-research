"""Daily dispatch authority and snapshot regression scenarios (zero model calls)."""
from pathlib import Path
import json
import subprocess

import pytest

from core.daily import RepoData
from core.dispatch import confirm_dispatch, discard_dispatch, dispatch_results, draft_dispatch, edit_draft, list_drafts


@pytest.fixture(autouse=True)
def _isolated_home_data(tmp_path, monkeypatch):
    # Nothing here may write to the real ~/.local/share/evoh, including default-root fallbacks.
    from core import daily, daily_install, profiles

    root = tmp_path / "xdg-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(root))
    for module in (daily, daily_install, profiles):
        monkeypatch.setattr(module, "DEFAULT_DATA_ROOT", root / "evoh", raising=False)


def git_checkout(root, files):
    root.mkdir(parents=True)
    for rel, content in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(content) if isinstance(content, bytes) else (root / rel).write_text(content)
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-C", str(root), *args],
                       check=True, capture_output=True)
    return root


def test_draft_never_validates_or_starts_and_freezes_working_tree(tmp_path):
    repo = git_checkout(tmp_path / "repo", {"main.py": "print('before')\n", ".gitignore": ".env\n"})
    (repo / ".env").write_text("PASSWORD=do-not-retain\n")  # ignored by git: never part of the start state
    data = RepoData(repo, tmp_path / "data").ensure()
    row = draft_dispatch(data, "ses_test", "fix the script", checks=["python main.py"],
                         acceptance="touch NEVER_RUN")
    assert row["state"] == "draft"
    assert row["validation"]["status"] == "not_run"
    assert not (repo / "NEVER_RUN").exists()
    snapshot = data.root / "dispatch" / row["id"] / "snapshot"
    (repo / "main.py").write_text("print('after')\n")
    assert "before" in (snapshot / "main.py").read_text()
    assert not (snapshot / ".env").exists()
    assert len(list_drafts(data)) == 1
    with pytest.raises(PermissionError):
        confirm_dispatch(data, row["id"], operator_confirmed=False)


def test_a_credential_path_refuses_the_draft_and_leaves_nothing_behind(tmp_path):
    repo = tmp_path / "plain"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    (repo / ".env").write_text("PASSWORD=do-not-retain\n")
    data = RepoData(repo, tmp_path / "data").ensure()
    with pytest.raises(ValueError, match="secret denylist"):
        draft_dispatch(data, "s", "inspect", checks=["true"])
    assert not list((data.root / "dispatch").glob("draft-*"))


def test_confirm_validates_then_queues_once_without_applying(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "ses_x", "repair", checks=["python main.py"], acceptance="python main.py")
    calls = []

    def create(**kwargs):
        calls.append("create")
        target = kwargs["out_root"] / kwargs["task_id"]
        target.mkdir(parents=True)
        return {"bundle": str(target)}

    def validate(bundle):
        calls.append("validate")
        return {"ok": True}

    class Queue:
        def enqueue(self, kind, payload, **kwargs):
            calls.append("enqueue")
            assert kind == "dispatch"
            assert kwargs["cap_usd"] == 1.0
            return {"id": "job-1"}

    result = confirm_dispatch(data, draft["id"], operator_confirmed=True, creator=create,
                              validator=validate, scheduler=Queue(), mock=True, expected_review_digest=draft["review_digest"])
    assert calls == ["create", "validate", "enqueue"]
    again = confirm_dispatch(data, draft["id"], operator_confirmed=True, expected_review_digest=draft["review_digest"])
    assert again["state"] == result["state"] == "queued"
    assert result["result_applied"] is False
    assert (repo / "main.py").read_text() == "pass\n"
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert manifest["assignments"][0]["split"] == "DEV"
    with pytest.raises(ValueError):
        discard_dispatch(data, draft["id"])


def test_invalid_task_is_not_queued(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "ses_x", "repair", checks=["false"], acceptance="false")

    def create(**kwargs):
        (kwargs["out_root"] / kwargs["task_id"]).mkdir(parents=True)
        return {}

    with pytest.raises(ValueError, match="validation failed"):
        confirm_dispatch(data, draft["id"], operator_confirmed=True, creator=create,
                         validator=lambda _: {"ok": False, "errors": ["not runnable"]}, expected_review_digest=draft["review_digest"])
    assert list_drafts(data)[0]["state"] == "draft"


def test_edited_acceptance_never_reuses_old_bundle(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "ses_x", "repair", checks=["true"], acceptance="false")
    bundles = []

    def create(**kwargs):
        target = kwargs["out_root"] / kwargs["task_id"]
        target.mkdir(parents=True)
        bundles.append(target)
        return {}

    with pytest.raises(ValueError):
        confirm_dispatch(data, draft["id"], operator_confirmed=True, creator=create,
                         validator=lambda _: {"ok": False}, expected_review_digest=draft["review_digest"])
    draft = edit_draft(data, draft["id"], {"acceptance": "true"})
    with pytest.raises(ValueError):
        confirm_dispatch(data, draft["id"], operator_confirmed=True, creator=create,
                         validator=lambda _: {"ok": False}, expected_review_digest=draft["review_digest"])
    assert len(bundles) == 2 and bundles[0] != bundles[1]


def test_stale_review_and_mutated_snapshot_are_refused(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "s", "repair", checks=["true"], acceptance="false")
    edited = edit_draft(data, draft["id"], {"acceptance": "true", "budget_usd": 3.0})
    with pytest.raises(PermissionError, match="review"):
        confirm_dispatch(data, draft["id"], operator_confirmed=True, expected_review_digest=draft["review_digest"])
    (data.root / "dispatch" / draft["id"] / "snapshot/main.py").write_text("changed\n")
    with pytest.raises(ValueError, match="snapshot changed"):
        confirm_dispatch(data, draft["id"], operator_confirmed=True, expected_review_digest=edited["review_digest"])


def test_opaque_bytes_are_reproduced_and_a_link_into_credentials_refuses(tmp_path):
    # Replaces a test that codified silent dropping (H12): bytes are kept exactly; only paths can refuse.
    repo = tmp_path / "repo"
    repo.mkdir()
    blob = b"\xffghp_" + b"A" * 36
    (repo / "opaque.bin").write_bytes(blob)
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "s", "inspect", checks=["true"])
    assert (data.root / "dispatch" / draft["id"] / "snapshot" / "opaque.bin").read_bytes() == blob
    (repo / ".aws").mkdir()
    (repo / ".aws/config").write_text("credential_source=Ec2InstanceMetadata\n")
    (repo / "alias").symlink_to(repo / ".aws", target_is_directory=True)
    with pytest.raises(ValueError, match="snapshot refused"):
        draft_dispatch(data, "s", "inspect", checks=["true"])
    assert len(list((data.root / "dispatch").glob("draft-*"))) == 1


def test_enqueue_crash_retains_confirmation_intent_and_refuses_edits(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "s", "repair", checks=["true"], acceptance="false")
    queued = {}

    class Queue:
        crash = True

        def enqueue(self, kind, payload, **kwargs):
            queued.setdefault(kwargs["idempotency_key"], payload)
            if self.crash:
                self.crash = False
                raise RuntimeError("crash after queue publication")
            return {"id": "one-job"}

    def create(**kwargs):
        (kwargs["out_root"] / kwargs["task_id"]).mkdir(parents=True)
        return {}

    queue = Queue()
    with pytest.raises(RuntimeError):
        confirm_dispatch(data, draft["id"], operator_confirmed=True, expected_review_digest=draft["review_digest"],
                         creator=create, validator=lambda _: {"ok": True}, scheduler=queue)
    assert list_drafts(data)[0]["state"] == "confirming"
    with pytest.raises(ValueError):
        edit_draft(data, draft["id"], {"budget_usd": 10.0})
    with pytest.raises(ValueError):
        discard_dispatch(data, draft["id"])
    row = confirm_dispatch(data, draft["id"], operator_confirmed=True, expected_review_digest=draft["review_digest"], scheduler=queue)
    assert row["state"] == "queued" and len(queued) == 1


def test_partial_results_expose_errors_spend_and_scheduler_failure(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    data = RepoData(repo, tmp_path / "data").ensure()
    draft = draft_dispatch(data, "s", "inspect", checks=["true"])
    run = data.root / "dispatch" / draft["id"] / "run"
    run.mkdir()
    (run / "stream_report.json").write_text(json.dumps({"partial": True, "interrupted": True,
        "errors": ["executor interrupted"], "spent_usd": 0.37}))
    result = dispatch_results(data)[0]
    assert result["state"] == "interrupted" and result["spend"] == 0.37
    assert result["partial"] and result["errors"] and result["result_applied"] is False
