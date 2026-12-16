"""A7 recovery histories: journal before mutation, hashes/inodes before deletion.

Synthetic repositories only. No providers, task bundles or recorded work data.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from core import daily_cli as cli
from core import daily_install as installer
from core.daily import RepoData, reset

TREE = {
    "guardrails.md": "Reproduce the failure before editing.\n",
    "scripts/probe.py": "print('ready')\n",
    "skills/repro/SKILL.md": "---\nname: repro\ndescription: reproduce\n---\nReproduce first.\n",
    "policies/c10_work.json": '{"required_checks": [{"kind": "compile"}]}\n',
}


def git(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def repo_at(path: Path) -> Path:
    path.mkdir()
    git(path, "init", "-q")
    git(path, "-c", "user.name=A7 Test", "-c", "user.email=a7@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture", "--allow-empty")
    return path


def prepare(repo: Path, tree=None):
    return cli.prepare_daily_harness(repo, {"harness_ref": "fixture", "tree": TREE if tree is None else tree,
                                          "lane_status": "explicit_directory"})


@pytest.mark.parametrize("ancestor", ["scripts", ".opencode", ".evoh"])
def test_full_ancestor_preflight_has_no_checkout_side_effects(tmp_path: Path, ancestor: str) -> None:
    repo = repo_at(tmp_path / "repo")
    (repo / ancestor).write_bytes(b"user work\n")
    before = {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    with pytest.raises((ValueError, SystemExit), match="ancestor|exist|directory"):
        cli.apply_daily_harness(repo, TREE)
    assert {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("boundary", [1, 2, 3, 4])
def test_stop_recovers_every_publication_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: int, after: bool) -> None:
    repo = repo_at(tmp_path / "repo")
    original = b"# Team rules\r\n  keep whitespace\r\n"
    (repo / "AGENTS.md").write_bytes(original)
    prepare(repo)
    operations = 0
    real_link, real_replace = os.link, os.replace

    def publish(operation, source, target, *args, **kwargs):
        nonlocal operations
        if Path(source).name.startswith(".daily-apply-"):
            operations += 1
            journal = json.loads((repo / ".evoh/daily_apply.json").read_text())
            rel = Path(target).relative_to(repo).as_posix()
            assert journal["phase"] == "applying"
            assert rel in journal["file_proofs"]
            assert stat_inode(Path(source)) == journal["file_proofs"][rel]["inode"]
            if operations == boundary and not after:
                raise OSError("fault before publication")
            result = operation(source, target, *args, **kwargs)
            if operations == boundary and after:
                raise OSError("fault after publication")
            return result
        return operation(source, target, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", lambda *a, **k: publish(real_link, *a, **k))
        scoped.setattr(os, "replace", lambda *a, **k: publish(real_replace, *a, **k))
        with pytest.raises(OSError, match="fault"):
            cli.apply_daily_harness(repo, TREE)
    result = cli.stop_daily_harness(repo)
    assert result["stopped"] and not result["kept_modified"]
    assert (repo / "AGENTS.md").read_bytes() == original
    assert not (repo / "scripts").exists() and not (repo / ".opencode").exists()
    assert not (repo / ".evoh").exists()


def stat_inode(path: Path) -> list[int]:
    st = path.stat()
    return [st.st_dev, st.st_ino]


def test_late_same_bytes_user_file_is_never_claimed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = repo_at(tmp_path / "repo")
    prepare(repo)
    real_link = os.link

    def user_collision(source, target, *args, **kwargs):
        if Path(target) == repo / "scripts/probe.py":
            Path(target).write_bytes(Path(source).read_bytes())
            raise FileExistsError("late user collision")
        return real_link(source, target, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", user_collision)
        with pytest.raises(FileExistsError):
            cli.apply_daily_harness(repo, TREE)
    result = cli.stop_daily_harness(repo)
    assert not result["stopped"] and "scripts/probe.py" in result["kept_modified"]
    assert (repo / "scripts/probe.py").read_text() == TREE["scripts/probe.py"]
    assert (repo / ".evoh/daily_apply.json").exists()


def test_replaced_same_bytes_file_survives_stop(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    prepare(repo)
    cli.apply_daily_harness(repo, TREE)
    script = repo / "scripts/probe.py"
    replacement = repo / "replacement"
    replacement.write_bytes(script.read_bytes())
    os.replace(replacement, script)
    result = cli.stop_daily_harness(repo)
    assert not result["stopped"] and "scripts/probe.py" in result["kept_modified"]
    assert script.read_text() == TREE["scripts/probe.py"]


def test_direct_apply_without_prepare_is_recoverable_by_stop(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    cli.apply_daily_harness(repo, TREE)
    result = cli.stop_daily_harness(repo)
    assert result["stopped"] and result["recovered_interrupted_apply"]
    assert not (repo / "AGENTS.md").exists() and not (repo / ".evoh").exists()


def test_stop_recovers_after_child_exits_without_python_cleanup(tmp_path: Path) -> None:
    import subprocess
    import sys

    repo = repo_at(tmp_path / "repo")
    tree = {"guardrails.md": "Reproduce first.\n", "scripts/probe.py": "print('ready')\n"}
    prepare(repo, tree)
    code = """
import json, os, sys
from pathlib import Path
from core.daily_cli import apply_daily_harness
real_link = os.link
def abrupt_exit(source, target, *args, **kwargs):
    result = real_link(source, target, *args, **kwargs)
    if Path(source).name.startswith('.daily-apply-'):
        os._exit(91)
    return result
os.link = abrupt_exit
apply_daily_harness(Path(sys.argv[1]), json.loads(sys.argv[2]))
"""
    child_tmp = tmp_path / "child-temp"
    child_tmp.mkdir()
    process = subprocess.run([sys.executable, "-c", code, str(repo), json.dumps(tree)],
                             cwd=Path(__file__).resolve().parents[1], capture_output=True,
                             env={**os.environ, "TMPDIR": str(child_tmp)})
    assert process.returncode == 91
    assert (repo / ".evoh/daily_apply.json").exists()
    assert cli.stop_daily_harness(repo)["stopped"]
    assert not (repo / ".evoh").exists() and not (repo / "AGENTS.md").exists()


def test_stop_recovers_after_agents_was_stripped_but_receipt_not_settled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = repo_at(tmp_path / "repo")
    original = b"# Team rules\r\n"
    (repo / "AGENTS.md").write_bytes(original)
    prepare(repo)
    cli.apply_daily_harness(repo, TREE)
    agents = repo / "AGENTS.md"
    agents.write_bytes(agents.read_bytes() + b"\r\n# Operator suffix\r\n")
    real_replace = os.replace

    def interrupted(source, target, *args, **kwargs):
        value = real_replace(source, target, *args, **kwargs)
        if Path(source).name.startswith(".daily-strip-"):
            raise OSError("crash after strip publication")
        return value

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "replace", interrupted)
        first = cli.stop_daily_harness(repo)
        assert not first["stopped"]
    # Further operator edits after the interrupted stop must survive recovery too.
    expected = original + b"\r\n# Operator suffix\r\n# Further edit\r\n"
    agents.write_bytes(agents.read_bytes() + b"# Further edit\r\n")
    assert cli.stop_daily_harness(repo)["stopped"]
    assert agents.read_bytes() == expected


def test_user_edited_interrupted_stage_is_preserved_and_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = repo_at(tmp_path / "repo")
    prepare(repo)
    real_link = os.link

    def fault(source, target, *args, **kwargs):
        if Path(source).name.startswith(".daily-apply-"):
            raise OSError("crash before publish")
        return real_link(source, target, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", fault)
        with pytest.raises(OSError):
            cli.apply_daily_harness(repo, TREE)
    stage = next((repo / ".evoh").glob(".daily-apply-*.stage"))
    stage.write_text("operator recovery notes\n")
    result = cli.stop_daily_harness(repo)
    assert not result["stopped"] and stage.relative_to(repo).as_posix() in result["kept_modified"]
    assert stage.read_text() == "operator recovery notes\n" and (repo / ".evoh/daily_apply.json").exists()


def test_prepare_can_restore_after_interrupted_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = repo_at(tmp_path / "repo")
    prepare(repo)
    real_link = os.link

    def fault(source, target, *args, **kwargs):
        if Path(target) == repo / "scripts/probe.py":
            raise OSError("interrupted apply")
        return real_link(source, target, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", fault)
        with pytest.raises(OSError):
            cli.apply_daily_harness(repo, TREE)
    prior = {"guardrails.md": "Previous safe harness.\n"}
    prepare(repo, prior)
    cli.apply_daily_harness(repo, prior)
    assert "Previous safe harness" in (repo / "AGENTS.md").read_text()
    assert cli.stop_daily_harness(repo)["stopped"]


def test_rollback_preparation_recovers_a_final_settings_write_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = repo_at(tmp_path / "repo")
    prepare(repo)
    real_json = installer.atomic_json

    def fault(path, value):
        if Path(path).name == "settings.json" and (value.get("applied") or {}).get("phase") == "applied":
            raise OSError("final settings failed")
        return real_json(path, value)

    with monkeypatch.context() as scoped:
        scoped.setattr(installer, "atomic_json", fault)
        with pytest.raises(OSError, match="final settings"):
            cli.apply_daily_harness(repo, TREE)
    assert json.loads((repo / ".evoh/daily_apply.json").read_text())["phase"] == "committing"
    previous = {"guardrails.md": "Prior harness.\n"}
    prepare(repo, previous)
    cli.apply_daily_harness(repo, previous)
    assert "Prior harness" in (repo / "AGENTS.md").read_text()
    assert cli.stop_daily_harness(repo)["stopped"]


def test_user_edited_apply_journal_is_preserved(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    prepare(repo)
    cli.apply_daily_harness(repo, TREE)
    path = repo / ".evoh/daily_apply.json"
    row = json.loads(path.read_text())
    row["operator_notes"] = "preserve these recovery notes"
    path.write_text(json.dumps(row))
    before = path.read_bytes()
    result = cli.stop_daily_harness(repo)
    assert not result["stopped"] and path.read_bytes() == before
    assert (repo / "AGENTS.md").exists()


def test_interrupted_preparation_has_intended_ownership_before_tree_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = repo_at(tmp_path / "repo")
    real_link = os.link

    def fault(source, target, *args, **kwargs):
        if "/daily_harness/tree/" in str(target):
            settings = json.loads((repo / ".evoh/daily_harness/settings.json").read_text())
            assert settings["prepare_phase"] == "preparing"
            assert "tree/guardrails.md" in settings["prepared_sha256"]
            raise OSError("interrupted preparation")
        return real_link(source, target, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", fault)
        with pytest.raises(OSError):
            prepare(repo)
    assert cli.stop_daily_harness(repo)["stopped"]


@pytest.mark.parametrize("first", ["install", "prepare"])
def test_install_and_prepare_claims_share_one_line(tmp_path: Path, first: str) -> None:
    repo = repo_at(tmp_path / "repo")
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": tmp_path / "data"}
    if first == "prepare":
        prepare(repo)
    installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    if first == "install":
        prepare(repo)
    assert cli.stop_daily_harness(repo)["stopped"]
    exclude = installer.git_exclude_path(repo)
    assert exclude.read_text().splitlines().count(".evoh/") == 1
    installer.uninstall(repo, **kwargs)
    assert ".evoh/" not in exclude.read_text().splitlines()


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_linked_checkouts_have_independent_records_and_shared_excludes(tmp_path: Path, order: tuple[int, int]) -> None:
    main = repo_at(tmp_path / "repo")
    linked = tmp_path / "linked"
    git(main, "worktree", "add", "-qb", "linked-test", str(linked))
    roots = [main, linked]
    data_root = tmp_path / "data"
    assert RepoData(main, data_root).root == RepoData(linked, data_root).root
    (main / ".opencode").mkdir()
    (main / ".opencode/opencode.json").write_text(json.dumps({"plugins": ["team"], "password": "synthetic-private-value"}))
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    records = []
    for repo in roots:
        installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
        records.append(installer.install_record_path(repo, data_root))
    assert records[0] != records[1] and all(record.exists() for record in records)
    before = records[order[1]].read_bytes()
    installer.uninstall(roots[order[0]], **kwargs)
    assert records[order[1]].read_bytes() == before
    exclude = installer.git_exclude_path(linked)
    assert ".evoh/" in exclude.read_text().splitlines()
    assert (roots[order[1]] / ".evoh/config.toml").exists()
    installer.uninstall(roots[order[1]], **kwargs)
    assert ".evoh/" not in exclude.read_text().splitlines()
    assert json.loads((main / ".opencode/opencode.json").read_text()) == {"plugins": ["team"], "password": "synthetic-private-value"}
    assert not (linked / ".opencode").exists()


def test_clones_with_shared_memory_cannot_overwrite_each_others_install_receipts(tmp_path: Path) -> None:
    import subprocess

    main = repo_at(tmp_path / "repo")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(main), str(clone)], check=True, capture_output=True)
    for repo in (main, clone):
        if git(repo, "remote"):
            git(repo, "remote", "remove", "origin")
        git(repo, "remote", "add", "origin", "https://example.invalid/team/repository.git")
    data_root = tmp_path / "data"
    assert RepoData(main, data_root).root == RepoData(clone, data_root).root
    configs = {main: {"model": "operator-one", "password": "synthetic-private-one"},
               clone: {"model": "operator-two", "password": "synthetic-private-two"}}
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    for repo, config in configs.items():
        (repo / ".opencode").mkdir()
        (repo / ".opencode/opencode.json").write_text(json.dumps(config))
        installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    other_before = installer.install_record_path(main, data_root).read_bytes()
    installer.uninstall(clone, **kwargs)
    assert installer.install_record_path(main, data_root).read_bytes() == other_before
    installer.uninstall(main, **kwargs)
    for repo, config in configs.items():
        assert json.loads((repo / ".opencode/opencode.json").read_text()) == config
    for path in (data_root / "installs").rglob("*"):
        if path.is_file():
            assert b"synthetic-private-" not in path.read_bytes()


def test_reset_of_shared_memory_cannot_delete_checkout_ownership(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    data_root = tmp_path / "data"
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    record = installer.install_record_path(repo, data_root)
    before = record.read_bytes()
    result = reset(repo, data_root=data_root)
    assert result["reset_scope"] == "shared_repository_memory_all_clones_and_worktrees"
    assert record.read_bytes() == before
    installer.uninstall(repo, **kwargs)
    assert not (repo / ".opencode").exists()


def test_reset_from_other_worktree_retains_legacy_owner_and_all_scoped_receipts(tmp_path: Path) -> None:
    main = repo_at(tmp_path / "repo")
    linked = tmp_path / "linked"
    git(main, "worktree", "add", "-qb", "linked-test", str(linked))
    data_root = tmp_path / "data"
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    for repo in (main, linked):
        installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    owner_record = installer.install_record_path(main, data_root)
    other_record = installer.install_record_path(linked, data_root)
    owner_before, other_before = owner_record.read_bytes(), other_record.read_bytes()
    shared = RepoData(main, data_root).root
    (shared / "install_backup.json").write_bytes(owner_before)
    owner_record.unlink()
    result = reset(linked, data_root=data_root)
    assert result["reset_scope"] == "shared_repository_memory_all_clones_and_worktrees"
    assert owner_record.read_bytes() == owner_before and other_record.read_bytes() == other_before
    for repo in (main, linked):
        installer.uninstall(repo, **kwargs)
        assert not (repo / ".opencode").exists()


def test_reset_sanitizes_legacy_full_config_without_retaining_its_secret(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    data = RepoData(repo, tmp_path / "data").ensure()
    planted = "synthetic-private-password-123"
    (data.root / "install_backup.json").write_text(json.dumps({"opencode_json": json.dumps({"password": planted})}))
    reset(repo, data_root=tmp_path / "data")
    legacy = json.loads((data.root / "install_backup.json").read_text())
    assert legacy["legacy_unowned"]
    assert all(planted.encode() not in path.read_bytes() for path in (tmp_path / "data").rglob("*") if path.is_file())


def test_single_checkout_v2_legacy_record_migrates_without_config_snapshot(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    data_root = tmp_path / "data"
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    scoped = installer.install_record_path(repo, data_root)
    legacy = RepoData(repo, data_root).root / "install_backup.json"
    legacy.write_bytes(scoped.read_bytes())
    scoped.unlink()
    installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    assert scoped.exists() and not legacy.exists()
    assert "opencode_json" not in scoped.read_text()
    installer.uninstall(repo, **kwargs)
    assert not (repo / ".opencode").exists()


def test_ambiguous_legacy_shared_ownership_refuses_install_and_reset(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    data_root = tmp_path / "data"
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    scoped = installer.install_record_path(repo, data_root)
    row = json.loads(scoped.read_text())
    row.pop("receipt_sha256")
    row["permission_additions"].append({"location": [], "rule": {"action": "edit", "resource": str(tmp_path / "other/.evoh/*"), "effect": "deny"}, "permissions_existed": False})
    legacy = RepoData(repo, data_root).root / "install_backup.json"
    legacy.write_text(json.dumps(row))
    scoped.unlink()
    config = (repo / ".opencode/opencode.json").read_bytes()
    with pytest.raises(ValueError, match="multiple checkouts"):
        installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    with pytest.raises(ValueError, match="multiple checkouts"):
        reset(repo, data_root=data_root)
    assert legacy.exists() and (repo / ".opencode/opencode.json").read_bytes() == config


def test_user_edited_scoped_receipt_refuses_uninstall_before_harness_changes(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    data_root = tmp_path / "data"
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data_root}
    installer.install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    prepare(repo)
    cli.apply_daily_harness(repo, TREE)
    receipt = installer.install_record_path(repo, data_root)
    row = json.loads(receipt.read_text())
    row["operator_notes"] = "user work"
    receipt.write_text(json.dumps(row))
    before = receipt.read_bytes()
    with pytest.raises(ValueError, match="modified"):
        installer.uninstall(repo, **kwargs)
    assert receipt.read_bytes() == before and (repo / "AGENTS.md").exists()


def test_concurrent_exclude_claims_are_idempotent(tmp_path: Path) -> None:
    repo = repo_at(tmp_path / "repo")
    with ThreadPoolExecutor(max_workers=4) as executor:
        claims = list(executor.map(lambda _: installer.ensure_local_exclude(repo, owner="prepare"), range(8)))
    exclude = installer.git_exclude_path(repo)
    assert exclude.read_text().splitlines().count(".evoh/") == 1
    state = json.loads((exclude.parent / "evoh-exclude-owners.json").read_text())
    assert len(state["owners"]) == 1
    assert installer.remove_local_exclude(repo, claims[0])
