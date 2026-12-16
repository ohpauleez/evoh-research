"""A4/A7 boundary evidence: fail closed; undo preserves subsequent user work.

No providers, repository bundles, or recorded work data are used. Git histories
are generated locally to check checkout/worktree and staged/committed behavior.
"""
from __future__ import annotations

import copy
import json
import lzma
from pathlib import Path
import stat
import subprocess
import tarfile

import pytest

from core import daily_safety, redaction
from core.daily import RepoData
from core.daily_cli import apply_daily_harness, prepare_daily_harness, stop_daily_harness, strip_daily_harness
from core.daily_install import ensure_local_exclude, git_exclude_path, install, install_record_path, remove_local_exclude, uninstall
from core.gateway import DAILY_PROTECTED_PERMISSIONS, protect_daily_config

SECRET = "ghp_" + "aB34cD56" * 5
PASSWORD = "aPrivatePassword789!"
TREE = {
    "guardrails.md": "Reproduce the reported failure before editing.\n",
    "skills/repro/SKILL.md": "---\nname: repro\ndescription: reproduce\n---\nUse the entry point.\n",
    "scripts/probe.py": "print('ready')\n",
    "policies/c10_work.json": '{"required_checks": [{"kind": "compile"}]}\n',
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _repo(tmp_path: Path, *, worktree: bool = False) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=Safety Test", "-c", "user.email=safety@example.invalid", "commit", "-qm", "initial", "--allow-empty")
    if worktree:
        target = tmp_path / "linked"
        _git(repo, "worktree", "add", "-qb", "linked-test", str(target))
        assert (target / ".git").is_file()
        return target
    return repo


def _prepare(repo: Path) -> dict:
    return prepare_daily_harness(repo, {"harness_ref": "test", "tree_id": "test-tree", "tree": TREE,
                                        "lane_status": "explicit_directory"})


@pytest.mark.parametrize("surface", ["notes", "recall_queries", "rlm_turns", "programs", "omissions", "events"])
def test_redact_record_filters_every_content_surface(surface: str) -> None:
    original = {"session_id": "ses_local", surface: [{"text": f'password="{PASSWORD}" {SECRET}'}]}
    before = copy.deepcopy(original)
    safe = daily_safety.redact_record(original)
    serialized = json.dumps(safe)
    assert SECRET not in serialized and PASSWORD not in serialized
    assert "<redacted:" in serialized and safe["session_id"] == "ses_local"
    assert original == before


@pytest.mark.parametrize("failure", ["raises", "outcome"])
def test_redaction_failure_keeps_only_constant_drop_metadata(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    record = {"type": SECRET, "schema": PASSWORD, "notes": [SECRET]}
    if failure == "raises":
        def broken(value, **kwargs):
            raise RuntimeError(f"password={PASSWORD} {SECRET}")
        monkeypatch.setattr(daily_safety, "redact_capture", broken)
    else:
        monkeypatch.setattr(daily_safety, "redact_capture", lambda value, **kwargs: redaction.RedactionOutcome(False, None, None, SECRET))
    # With no working detector, no field can be kept.
    assert daily_safety.redact_record(record) == {"schema": "evoh.redaction_drop/v1", "redaction_drop": True}


@pytest.mark.parametrize("failure", ["opaque", "cycle", "nan"])
def test_redaction_failure_drops_only_the_failing_field(failure: str) -> None:
    # P3-L6: one unredactable value must not erase overrides, subcall accounting and exposures.
    record = {"session_id": "ses_local", "overrides": {"profile": "evoh-views"},
              "subcall_costs": {"calls": 3, "cost_usd": 0.12, "unknown_cost_calls": 1},
              "exposures": [{"ids": ["les_1"], "via": "recall", "query": f"token {SECRET}"}],
              "notes": [{"text": f'password="{PASSWORD}" {SECRET}'}]}
    if failure == "opaque":
        record["opaque"] = object()
    elif failure == "cycle":
        record["telemetry"] = {"parent": record}
    else:
        record["summary"] = {"cost": float("nan"), "turns": 2}
    safe = daily_safety.redact_record(record)
    text = json.dumps(safe)
    assert SECRET not in text and PASSWORD not in text
    assert safe["redaction_drop"] is True and safe["redaction_dropped_fields"] >= 1
    assert safe["overrides"] == {"profile": "evoh-views"} and safe["subcall_costs"] == record["subcall_costs"]
    assert safe["exposures"][0]["ids"] == ["les_1"] and safe["session_id"] == "ses_local"
    assert "<redacted:" in json.dumps(safe["notes"])
    if failure == "nan":
        assert safe["summary"] == {"turns": 2}  # only the failing value is dropped
    else:
        assert "opaque" not in safe and "parent" not in safe.get("telemetry", {})


def test_daily_persistence_choke_points_keep_secrets_off_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = RepoData(_repo(tmp_path), tmp_path / "private-data").ensure()
    record = {key: [{"text": f'password="{PASSWORD}" {SECRET}'}]
              for key in ("notes", "recall_queries", "rlm_turns", "programs", "omissions")}
    data.save_session("ses_local", record)
    data.append_telemetry("ses_local", record)
    data.append_observed_event("ses_local", {"event_id": "ev_local", **record})
    for path in data.root.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes() and PASSWORD.encode() not in path.read_bytes()

    def broken(value):
        raise ValueError(f"private diagnostic {SECRET}")

    monkeypatch.setattr(daily_safety, "redact_capture", broken)
    data.save_session("ses_broken", record)
    data.append_telemetry("ses_broken", record)
    data.append_observed_event("ses_broken", {"event_id": "ev_broken", **record})
    for path in data.root.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert SECRET.encode() not in content and PASSWORD.encode() not in content
            if "ses_broken" in path.name:
                assert b'"redaction_drop": true' in content


def test_redactor_failure_does_not_quote_raw_json_keys() -> None:
    outcome = redaction.redact_capture({SECRET: object()})
    assert not outcome.ok and SECRET not in outcome.error


def test_sensitive_record_metadata_is_also_redacted() -> None:
    safe = daily_safety.redact_record({"input": {"filePath": ".env"}, "id": SECRET, "output": PASSWORD})
    assert SECRET not in json.dumps(safe) and PASSWORD not in json.dumps(safe)


@pytest.mark.parametrize("path", [
    "kubeconfig", "prod.kubeconfig", "/home/me/.kube/config", "ci/settings.xml", ".mvn/settings.xml",
    ".aws/config", ".m2/settings.xml", ".docker/config.json", ".envrc", "prod.env", "secrets.yaml",
    "prod.tfstate", "prod.tfvars", ".pgpass", ".vault-token", "service-account-prod.json",
    r"C:\HOME\ME\.MVN\SETTINGS.XML", "CI/./settings.xml", "sub/../ci/settings.xml",
])
def test_shared_denylist_is_case_insensitive(path: str) -> None:
    assert redaction.sensitive_path_reason(path)
    assert redaction.sensitive_path_reason(path.upper())
    safe = daily_safety.redact_record({"input": {"filePath": path}, "output": "opaque private contents"})
    assert "opaque private contents" not in json.dumps(safe)


def test_loader_denylist_parity() -> None:
    from core.rlm_tool import _denied

    examples = [pattern.replace("*", "sample") for _, pattern in redaction._DENY_BASENAME]
    examples += [suffix for _, suffix in redaction._DENY_SUFFIX]
    examples += [f"{directory}/sample" for _, directory in redaction._DENY_DIRS]
    for path in examples:
        for variant in (path, path.upper()):
            assert redaction.sensitive_path_reason(variant), variant
            assert _denied(Path(variant)), variant
    assert _denied(Path(".git/config")) and not _denied(Path("src/main.py"))


@pytest.mark.parametrize("path", [r"CI\SETTINGS.XML", r".MVN\SETTINGS.XML", r".AWS\CONFIG"])
def test_command_redaction_uses_normalized_path_hints(path: str) -> None:
    safe = daily_safety.redact_record({"input": {"command": f"cat {path}"}, "output": "opaque private contents"})
    assert "opaque private contents" not in json.dumps(safe)


def test_secure_export_redacts_legacy_records_before_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    planted = {"notes": [SECRET], "query": f'password="{PASSWORD}"', "program": {"error": SECRET}}
    (data / "session.json").write_text(json.dumps(planted))
    (data / "telemetry.jsonl").write_text(json.dumps(planted) + "\n" + f"broken password={PASSWORD}\n")
    (data / "rev-1.json.xz").write_bytes(lzma.compress(json.dumps(planted).encode()))
    (data / "notes.md").write_text(SECRET)
    (data / "opaque.bin").write_bytes(b"\xff" + SECRET.encode())
    (data / "install_backup.json").write_text(json.dumps({"opencode_json": json.dumps({"raw": SECRET, "password": PASSWORD})}))
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(planted))
    (data / "symlink.json").symlink_to(outside)
    export = tmp_path / "export.tgz"
    real_open = tarfile.open
    modes = []

    def checked_open(*args, **kwargs):
        modes.append(stat.S_IMODE(export.stat().st_mode))
        return real_open(*args, **kwargs)

    monkeypatch.setattr(daily_safety.tarfile, "open", checked_open)
    daily_safety.secure_export(data, export)
    assert modes == [0o600]
    assert stat.S_IMODE(export.stat().st_mode) == 0o600
    with real_open(export, "r:gz") as archive:
        assert not any(member.issym() or member.islnk() for member in archive)
        assert "data/symlink.json" not in archive.getnames()
        for member in archive:
            content = archive.extractfile(member).read()
            if member.name.endswith(".xz"):
                content = lzma.decompress(content)
            assert SECRET.encode() not in content and PASSWORD.encode() not in content, member.name
            assert member.mode == 0o600
    # Export sanitizes in memory; old private files are never silently rewritten.
    assert SECRET in (data / "session.json").read_text()


def test_secure_export_refuses_existing_or_symlink_destinations(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    target = tmp_path / "existing"
    target.write_bytes(b"user work")
    link = tmp_path / "link"
    link.symlink_to(target)
    for path in (target, link):
        with pytest.raises(FileExistsError):
            daily_safety.secure_export(data, path)
    with pytest.raises(ValueError, match="outside"):
        daily_safety.secure_export(data, data / "export.tgz")
    assert target.read_bytes() == b"user work"


def test_reset_backup_filter_drops_full_legacy_config() -> None:
    record = {"opencode_json": json.dumps({"password": PASSWORD, "arbitrary": SECRET})}
    filtered = daily_safety.redact_install_backup(record)
    assert filtered["legacy_unowned"] and "opencode_json" not in filtered
    assert PASSWORD not in json.dumps(filtered) and SECRET not in json.dumps(filtered)


def test_interactive_permission_denies_follow_global_and_agent_allows() -> None:
    original = {"permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
                "agents": {"build": {"permissions": [{"action": "edit", "resource": "*", "effect": "allow"}]}}}
    config, additions = protect_daily_config(original)
    assert config["permissions"][-4:] == list(DAILY_PROTECTED_PERMISSIONS)
    assert config["agents"]["build"]["permissions"][-4:] == list(DAILY_PROTECTED_PERMISSIONS)
    assert len(additions) == 8 and len(original["permissions"]) == 1
    config2, additions2 = protect_daily_config(config)
    assert config2 == config and not additions2
    # V2 '*' includes '/', unlike pathlib glob's directory wildcard.
    import fnmatch
    for path in (".evoh/config.toml", ".evoh/deep/private/caps.toml", "sub/.evoh/config.toml"):
        rules = [r for r in config["agents"]["build"]["permissions"] if fnmatch.fnmatchcase(path, r["resource"])]
        assert rules[-1]["action"] == "edit" and rules[-1]["effect"] == "deny"


@pytest.mark.parametrize("worktree", [False, True])
@pytest.mark.parametrize("prior_exclude", [False, True])
def test_install_uninstall_preserves_user_changes(tmp_path: Path, worktree: bool, prior_exclude: bool) -> None:
    repo = _repo(tmp_path, worktree=worktree)
    exclude = git_exclude_path(repo)
    before_exclude = b"# user excludes without final newline"
    if prior_exclude:
        before_exclude += b"\r\n.evoh/\r\n"
    exclude.write_bytes(before_exclude)
    (repo / ".opencode").mkdir()
    config_path = repo / ".opencode/opencode.json"
    config_path.write_text(json.dumps({"plugins": ["other-plugin"], "providers": {"private": {"token": SECRET}},
                                       "agents": {"build": {"permissions": [{"action": "edit", "resource": "*", "effect": "allow"}]}}}))
    data_root = tmp_path / "private-data"
    plugin = tmp_path / "plugin"
    install(repo, plugin_dir=plugin, evoh_cmd=tmp_path / "evoh", data_root=data_root)
    data = RepoData(repo, data_root)
    backup_text = install_record_path(repo, data_root).read_text()
    assert SECRET not in backup_text and "opencode_json" not in backup_text and "providers" not in backup_text
    config = json.loads(config_path.read_text())
    absolute_rule = {"action": "edit", "resource": (repo / ".evoh").as_posix() + "/*", "effect": "deny"}
    assert absolute_rule in config["permissions"] and absolute_rule in config["agents"]["build"]["permissions"]
    config["model"] = "operator/new-model"
    config["plugins"].append("new-user-plugin")
    config["mcp"] = {"servers": {"team": {"url": "https://example.invalid"}}}
    config_path.write_text(json.dumps(config))
    own_config = repo / ".evoh/config.toml"
    own_config.write_text(own_config.read_text() + "\n# user edit\n")
    research_config = repo / ".evoh/evoh.toml"
    research_config.write_text("# user research configuration\n")
    exclude.write_bytes(exclude.read_bytes() + b"later-user-exclude\n")
    out = uninstall(repo, plugin_dir=plugin, data_root=data_root)
    restored = json.loads(config_path.read_text())
    assert restored["plugins"] == ["other-plugin", "new-user-plugin"]
    assert restored["model"] == "operator/new-model" and restored["mcp"] == config["mcp"]
    assert restored["providers"]["private"]["token"] == SECRET
    assert restored["agents"]["build"]["permissions"] == [{"action": "edit", "resource": "*", "effect": "allow"}]
    assert "permissions" not in restored
    assert own_config.exists() and research_config.read_text() == "# user research configuration\n"
    assert ".evoh/config.toml" in out["kept"] and ".evoh/evoh.toml" in out["kept"]
    # P3-L1: .evoh/ still holds user files, so the exclude line stays until they are gone.
    assert out["exclude"] == "kept_for_remaining_evoh_files"
    assert exclude.read_bytes() == before_exclude + (b"" if prior_exclude else b"\n.evoh/\n") + b"later-user-exclude\n"
    for leftover in (own_config, research_config):
        leftover.unlink()
    again = uninstall(repo, plugin_dir=plugin, data_root=data_root)
    assert again["exclude"] == "released" and not install_record_path(repo, data_root).exists()
    assert exclude.read_bytes() == before_exclude + (b"" if prior_exclude else b"\n") + b"later-user-exclude\n"


@pytest.mark.parametrize("original", [b"", b"team rules", b"# Team\r\n  spaced\r\n", b"# Team\n\n\n", b"\xff legacy bytes\r\n"])
def test_apply_strip_restores_exact_original_agents_bytes(tmp_path: Path, original: bytes) -> None:
    repo = _repo(tmp_path)
    agents = repo / "AGENTS.md"
    agents.write_bytes(original)
    preexisting = repo / "scripts"
    preexisting.mkdir()
    applied = apply_daily_harness(repo, TREE)
    assert agents.read_bytes().startswith(original)
    result = strip_daily_harness(repo, applied)
    assert not result["kept_modified"] and agents.read_bytes() == original
    assert preexisting.is_dir()  # only created directories can be removed
    assert not (repo / ".opencode").exists()


def test_strip_preserves_edited_block_and_owned_file_and_warns_indexed_apply(tmp_path: Path) -> None:
    from core.substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

    repo = _repo(tmp_path)
    _prepare(repo)
    applied = apply_daily_harness(repo, TREE)
    agents = repo / "AGENTS.md"
    skill = repo / ".opencode/skills/repro/SKILL.md"
    agents.write_bytes(agents.read_bytes().replace(b"Reproduce", b"User team rule: reproduce"))
    skill.write_bytes(skill.read_bytes() + b"User edits\n")
    # Delivered files are git-excluded (P3-L4); committing one takes an explicit force-add.
    _git(repo, "add", "-f", "AGENTS.md", ".opencode/skills/repro/SKILL.md")
    before_agents, before_skill = agents.read_bytes(), skill.read_bytes()
    result = stop_daily_harness(repo)
    assert not result["stopped"] and (repo / ".evoh/daily_harness/settings.json").exists()
    # P3-M2: the edited block keeps all of its text; only EvoH's marker lines go and ownership is released.
    assert "AGENTS.md (EvoH block)" not in result["kept_modified"]
    assert [r["action"] for r in result["released"]] == ["kept_text_removed_markers"]
    assert agents.read_bytes() == before_agents.replace(AGENTS_BEGIN_MARKER.encode() + b"\n", b"").replace(AGENTS_END_MARKER.encode() + b"\n", b"")
    assert b"User team rule: reproduce" in agents.read_bytes()
    assert ".opencode/skills/repro/SKILL.md" in result["kept_modified"] and skill.read_bytes() == before_skill
    assert any("AGENTS.md" in w and "staged" in w for w in result["stripped"]["warnings"])
    assert any("SKILL.md" in w for w in result["stripped"]["warnings"])
    assert applied["agents_md"]["original_existed"] is False


def test_strip_warns_when_applied_files_are_already_committed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    applied = apply_daily_harness(repo, TREE)
    _git(repo, "add", "-f", "AGENTS.md", "scripts/probe.py")  # delivered files are git-excluded (P3-L4)
    _git(repo, "-c", "user.name=Safety Test", "-c", "user.email=safety@example.invalid", "commit", "-qm", "local fixture apply")
    result = strip_daily_harness(repo, applied)
    assert any("AGENTS.md" in warning and "committed" in warning for warning in result["warnings"])
    assert any("scripts/probe.py" in warning for warning in result["warnings"])


def test_strip_preserves_edits_outside_the_block(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    agents = repo / "AGENTS.md"
    agents.write_bytes(b"# Team\r\n")
    applied = apply_daily_harness(repo, TREE)
    agents.write_bytes(agents.read_bytes() + b"\r\n# User appended\r\n")
    result = strip_daily_harness(repo, applied)
    assert not result["kept_modified"]
    assert agents.read_bytes() == b"# Team\r\n\r\n# User appended\r\n"


def test_strip_preserves_changed_original_prefix_without_whitespace_artifacts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    agents = repo / "AGENTS.md"
    agents.write_bytes(b"# Team\r\n")
    applied = apply_daily_harness(repo, TREE)
    agents.write_bytes(agents.read_bytes().replace(b"# Team", b"# New longer team heading"))
    result = strip_daily_harness(repo, applied)
    assert not result["kept_modified"]
    assert agents.read_bytes() == b"# New longer team heading\r\n"


def test_strip_keeps_a_block_with_both_markers_edited(tmp_path: Path) -> None:
    from core.substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

    repo = _repo(tmp_path)
    applied = apply_daily_harness(repo, TREE)
    agents = repo / "AGENTS.md"
    edited = agents.read_bytes().replace(AGENTS_BEGIN_MARKER.encode(), b"<!-- team begin -->").replace(AGENTS_END_MARKER.encode(), b"<!-- team end -->")
    agents.write_bytes(edited)
    result = strip_daily_harness(repo, applied)
    # Without its markers EvoH cannot tell its text from the user's: released, file untouched.
    assert not result["kept_modified"] and result["released"][0]["action"] == "released_untouched"
    assert agents.read_bytes() == edited


@pytest.mark.parametrize("worktree", [False, True])
def test_uninstall_strips_applied_harness_before_removing_install(tmp_path: Path, worktree: bool) -> None:
    repo = _repo(tmp_path, worktree=worktree)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    (repo / "AGENTS.md").write_bytes(b"# team\r\n")
    _prepare(repo)
    apply_daily_harness(repo, TREE)
    result = uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert result["harness"]["stopped"]
    assert (repo / "AGENTS.md").read_bytes() == b"# team\r\n"
    assert not (repo / ".evoh").exists() and not (repo / ".opencode").exists()


def test_uninstall_refuses_to_orphan_an_edited_applied_harness(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    _prepare(repo)
    apply_daily_harness(repo, TREE)
    script = repo / "scripts/probe.py"
    script.write_bytes(script.read_bytes() + b"print('team edit')\n")
    config = (repo / ".opencode/opencode.json").read_bytes()
    with pytest.raises(RuntimeError, match="modified"):
        uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert (repo / ".opencode/opencode.json").read_bytes() == config
    assert install_record_path(repo, data_root).exists()
    assert (repo / ".evoh/daily_harness/settings.json").exists()


def test_uninstall_refuses_unowned_legacy_agents_block(tmp_path: Path) -> None:
    from core.substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    (repo / "AGENTS.md").write_text(f"{AGENTS_BEGIN_MARKER}\nlegacy instructions\n{AGENTS_END_MARKER}\n")
    config = (repo / ".opencode/opencode.json").read_bytes()
    with pytest.raises(RuntimeError, match="unowned EvoH block"):
        uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert (repo / ".opencode/opencode.json").read_bytes() == config


def test_prepare_stop_keeps_user_additions_in_prepared_directory(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _prepare(repo)
    base = repo / ".evoh/daily_harness"
    (base / "user.txt").write_text("user work")
    (base / "user-empty-dir").mkdir()
    with pytest.raises(SystemExit, match="modified"):
        _prepare(repo)
    result = stop_daily_harness(repo)
    assert not result["stopped"]
    assert (base / "user.txt").read_text() == "user work" and (base / "user-empty-dir").is_dir()


def test_stop_preserves_user_edited_settings_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _prepare(repo)
    path = repo / ".evoh/daily_harness/settings.json"
    settings = json.loads(path.read_text())
    settings["operator_note"] = "user work"
    path.write_text(json.dumps(settings))
    before = path.read_bytes()
    result = stop_daily_harness(repo)
    assert not result["stopped"] and path.read_bytes() == before


def test_apply_stop_preserve_symlink_replacement_of_settings(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _prepare(repo)
    path = repo / ".evoh/daily_harness/settings.json"
    outside = tmp_path / "user-settings.json"
    outside.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(outside)
    original = outside.read_bytes()
    with pytest.raises(ValueError, match="symlink"):
        apply_daily_harness(repo, TREE)
    result = stop_daily_harness(repo)
    assert not result["stopped"] and path.is_symlink() and outside.read_bytes() == original
    assert not (repo / "AGENTS.md").exists()


def test_repeated_install_and_prepare_undo_is_idempotent(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data = tmp_path / "data"
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": data}
    for _ in range(2):
        install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    _prepare(repo)
    _prepare(repo)
    apply_daily_harness(repo, TREE)
    first = stop_daily_harness(repo)
    assert first["stopped"]
    assert not stop_daily_harness(repo)["stopped"]
    uninstall(repo, **kwargs)
    uninstall(repo, **kwargs)
    assert not (repo / ".opencode").exists() and not (repo / ".evoh").exists()


def test_cleanup_refuses_symlink_ancestors_and_preserves_outside_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    applied = apply_daily_harness(repo, TREE)
    outside = tmp_path / "outside"
    (outside / "repro").mkdir(parents=True)
    external = outside / "repro/SKILL.md"
    external.write_text(TREE["skills/repro/SKILL.md"])
    skill_dir = repo / ".opencode/skills"
    (skill_dir / "repro/SKILL.md").unlink()
    (skill_dir / "repro").rmdir()
    skill_dir.rmdir()
    skill_dir.symlink_to(outside, target_is_directory=True)
    result = strip_daily_harness(repo, applied)
    assert ".opencode/skills/repro/SKILL.md" in result["kept_modified"]
    assert external.read_text() == TREE["skills/repro/SKILL.md"]


def test_preexisting_plugin_entry_is_not_owned_or_replaced(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".opencode").mkdir()
    path = repo / ".opencode/opencode.json"
    entry = {"package": str(tmp_path / "plugin"), "options": {"operator": True, "token": SECRET}}
    path.write_text(json.dumps({"plugins": [entry]}))
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=tmp_path / "data")
    assert json.loads(path.read_text())["plugins"] == [entry]
    backup = install_record_path(repo, tmp_path / "data")
    assert SECRET not in backup.read_text()
    uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=tmp_path / "data")
    assert json.loads(path.read_text()) == {"plugins": [entry]}


def test_uninstall_preserves_a_user_modified_permission_rule(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": tmp_path / "data"}
    install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    path = repo / ".opencode/opencode.json"
    config = json.loads(path.read_text())
    changed = {"action": "edit", "resource": ".evoh/operator-scope/*", "effect": "ask"}
    config["permissions"][1] = changed
    path.write_text(json.dumps(config))
    result = uninstall(repo, **kwargs)
    assert json.loads(path.read_text())["permissions"] == [changed]
    assert any("modified" in value for value in result["kept"])


def test_exclude_ownership_keeps_preexisting_and_edited_lines(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    path = git_exclude_path(repo)
    path.write_bytes(b"# no final newline")
    record = ensure_local_exclude(repo)
    assert record["added"]
    path.write_bytes(path.read_bytes() + b"user addition\n")
    assert remove_local_exclude(repo, record)
    assert path.read_bytes() == b"# no final newline\nuser addition\n"
    path.write_bytes(b"# old\r\n.evoh/\r\n")
    record = ensure_local_exclude(repo)
    assert not record["added"] and not remove_local_exclude(repo, record)
    assert path.read_bytes() == b"# old\r\n.evoh/\r\n"
