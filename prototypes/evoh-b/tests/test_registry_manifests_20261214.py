"""The run registry routes runs through any mix of split manifests (2026-12-14). No provider call.

`build_default_registry(manifest_paths=...)` merges manifests as the stream does (`user_manifest.load_split_index`):
frozen manifests, their forced-DEV addenda and standalone user manifests (`evoh task manifest init|add`).
Conflicting assignments are refused.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from core.p_assign import ADDENDUM_KIND, ManifestMissingError
from core.registry import build_default_registry
from core.user_manifest import ManifestConflictError, add_dev_tasks, init_user_manifest


def _frozen(path: Path) -> Path:
    doc = {
        "protocol_id": "test", "rules": {"forced_dev": {}},
        "assignments": [
            {"group_id": "grp-a", "task_ids": ["lib-a"], "split": "DEV", "source": "raf", "representative_time": "2026-01-01"},
            {"group_id": "grp-h", "task_ids": ["lib-h"], "split": "HOLDOUT", "source": "raf", "representative_time": "2026-02-01"},
        ],
        "excluded": [{"task_id": "lib-x", "reason": "screen: not satisfiable"}],
        "manifest_sha256": "frozen-test-manifest",
    }
    path.write_text(json.dumps(doc))
    return path


def _addendum(path: Path) -> Path:
    doc = {"kind": ADDENDUM_KIND, "base_manifest_sha256": "frozen-test-manifest",
           "assignments": [{"group_id": "add-c", "task_ids": ["lib-c"], "split": "DEV", "source": "composed",
                            "ancestry_group_ids": ["grp-a"]}]}
    path.write_text(json.dumps(doc))
    return path


def _user(path: Path, tasks_dir: Path, *ids: str) -> Path:
    init_user_manifest(path)
    for tid in ids:
        (tasks_dir / tid).mkdir(parents=True, exist_ok=True)
    add_dev_tasks(path, [tasks_dir / tid for tid in ids])
    return path


def _study_root(root: Path, task_ids: list[str]) -> Path:
    study = root / "study-1"
    runs = []
    for tid in task_ids:
        rel = f"tasks/{tid}/runs/{tid}-base1"
        runs.append({"run_id": f"{tid}-base1", "run_dir": rel, "patch_sha256": hashlib.sha256(tid.encode()).hexdigest()})
    study.mkdir(parents=True)
    (study / "ARCHIVE.json").write_text(json.dumps({"runs": runs}))
    (study / "report.json").write_text(json.dumps({"runs": [{"run_id": f"{t}-base1", "hidden_passed": True,
                                                             "t0_mandatory_passed": True} for t in task_ids]}))
    return root


def test_registry_merges_frozen_manifests_addenda_and_user_manifests(tmp_path: Path) -> None:
    frozen, addendum = _frozen(tmp_path / "manifest.json"), _addendum(tmp_path / "addendum-test.json")
    user = _user(tmp_path / "mine.json", tmp_path / "my-tasks", "my-task-1")
    root = _study_root(tmp_path / "runs-root", ["lib-a", "lib-h", "lib-c", "lib-x", "my-task-1", "other-9"])
    # Any order: the user manifest first, the addendum before its base manifest.
    reg = build_default_registry(roots=[root], manifest_paths=[user, addendum, frozen])
    by_task = {e.task_id: e for e in reg.entries()}
    assert {t: (e.split, e.group_id) for t, e in by_task.items()} == {
        "lib-a": ("DEV", "grp-a"), "lib-h": ("HOLDOUT", "grp-h"), "lib-c": ("DEV", "add-c"),
        "lib-x": ("EXCLUDED", "excluded:lib-x"), "my-task-1": ("DEV", by_task["my-task-1"].group_id),
        "other": ("UNLISTED", "unlisted:other"),  # not listed anywhere: the run id's first field, never DEV
    }
    assert by_task["my-task-1"].group_id.startswith("grp-") and by_task["my-task-1"].source_studies == ["study-1", "runs-root"]
    # Task-id directories are recognized from the manifests (assigned and excluded tasks), so they leave the arm dir.
    assert {e.task_id: e.arm_dir for e in reg.entries() if e.task_id != "other"} == dict.fromkeys(
        ["lib-a", "lib-h", "lib-c", "lib-x", "my-task-1"], ".")
    # A pattern recognizes task ids no manifest lists.
    reg2 = build_default_registry(roots=[root], manifest_paths=[frozen, addendum, user], task_id_pattern=r"other-\d+")
    other = next(e for e in reg2.entries() if e.task_id == "other-9")
    assert (other.split, other.arm_dir) == ("UNLISTED", ".")


def test_registry_refuses_conflicting_manifests_and_missing_ones(tmp_path: Path) -> None:
    frozen = _frozen(tmp_path / "manifest.json")
    clash = _user(tmp_path / "clash.json", tmp_path / "t", "lib-h")  # lib-h is HOLDOUT in the frozen manifest
    root = _study_root(tmp_path / "root", ["lib-a"])
    with pytest.raises(ManifestConflictError, match="lib-h"):
        build_default_registry(roots=[root], manifest_paths=[frozen, clash])
    orphan = tmp_path / "addendum-orphan.json"
    orphan.write_text(json.dumps({"kind": ADDENDUM_KIND, "base_manifest_sha256": "another", "assignments": []}))
    with pytest.raises(ManifestMissingError, match="not among the given manifests"):
        build_default_registry(roots=[root], manifest_paths=[frozen, orphan])
    with pytest.raises(ManifestMissingError):
        build_default_registry(roots=[root], manifest_paths=[tmp_path / "missing.json"])


def test_registry_single_manifest_path_keeps_its_sibling_addenda(tmp_path: Path) -> None:
    frozen, _ = _frozen(tmp_path / "manifest.json"), _addendum(tmp_path / "addendum-test.json")
    root = _study_root(tmp_path / "root", ["lib-c"])
    (e,) = build_default_registry(roots=[root], manifest_path=frozen).entries()
    assert (e.task_id, e.split, e.group_id) == ("lib-c", "DEV", "add-c")
