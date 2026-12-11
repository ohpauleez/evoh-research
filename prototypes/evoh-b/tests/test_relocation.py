"""Zero-spend tests: recorded absolute paths never send a moved checkout back to where data was built.

Task bundles and study runs record absolute paths from where they were created; they are archived
and extracted in other checkouts, so loaders re-anchor those paths at the data's actual location.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.p_studies import analyze, dev_tasks, relocate_run_dir, study_rows
from core.tasks import PreparedJavaTask


def _bundle(root: Path, task_id: str, *, recorded_root: Path) -> Path:
    b = root / task_id
    (b / "workspace").mkdir(parents=True)
    (b / "hidden").mkdir()
    old = recorded_root / task_id
    meta = {
        "task_id": task_id, "repository": "gson", "commit_sha": "c" * 40, "parent_sha": "p" * 40,
        "timestamp": "2026-01-01T00:00:00+00:00", "bundle_dir": str(old), "workspace_dir": str(old / "workspace"),
        "hidden_dir": str(old / "hidden"), "reference_patch_path": str(old / "hidden" / "reference_tests.patch"),
        "reference_test_files": [], "reference_test_classes": [], "main_files": [], "maven_module": "gson",
        "start_source_fingerprint": "f", "brief_easy_path": str(old / "brief_easy.md"), "brief_hard_path": str(old / "brief_hard.md"),
        "parent_failure_excerpt": "", "validation_summary": {},
    }
    (b / "task_meta.json").write_text(json.dumps(meta))
    return b


def test_moved_bundle_reads_its_own_files(tmp_path: Path) -> None:
    b = _bundle(tmp_path / "new" / "tasks", "t1", recorded_root=Path("/old/checkout/tasks"))
    task = PreparedJavaTask.load(b)
    assert task.bundle_dir == b.resolve() and task.workspace_dir == b.resolve() / "workspace"
    assert task.hidden_dir == b.resolve() / "hidden" and task.brief_hard_path == b.resolve() / "brief_hard.md"
    assert task.reference_patch_path == b.resolve() / "hidden" / "reference_tests.patch"
    assert "/old/checkout" not in json.dumps(task.to_dict())


def test_dev_tasks_prefer_the_bundle_next_to_the_registry(tmp_path: Path) -> None:
    elsewhere = tmp_path / "old" / "tasks"
    _bundle(elsewhere, "t1", recorded_root=elsewhere)  # the recorded location exists too
    here = tmp_path / "new" / "tasks"
    _bundle(here, "t1", recorded_root=elsewhere)
    (here / "registry.jsonl").write_text(json.dumps({"task_id": "t1", "bundle_dir": str(elsewhere / "t1"),
                                                     "timestamp": "2026-01-01T00:00:00+00:00"}) + "\n")
    [task] = dev_tasks([here], None, limit=None)
    assert task.payload["bundle"] == str((here / "t1").resolve())


def test_study_runs_are_found_where_the_study_is(tmp_path: Path) -> None:
    study = tmp_path / "new" / "studies" / "moved-study"
    rel = Path("runs") / "arm" / "r0" / "t1" / "runs" / "t1-arm-r0"
    episode = study / rel / "episode"
    episode.mkdir(parents=True)
    step = {"type": "step_finish", "part": {"tokens": {"input": 10, "output": 1, "cache": {"read": 90, "write": 0}}}}
    (episode / "stdout.jsonl").write_text(json.dumps(step) + "\n")
    # Recorded under another checkout *and* another study name (runs moved after they ran).
    recorded = f"/old/checkout/studies/original/{rel.as_posix()}"
    row = {"status": "done", "arm": "arm", "replicate": 0, "task_id": "t1", "block": 0, "cost_usd": 0.01,
           "metrics": {"run_dir": recorded, "full_pass": True, "steps": 3}}
    (study / "progress.jsonl").write_text(json.dumps(row) + "\n")
    assert relocate_run_dir(recorded, study) == str((study / rel).resolve())
    assert relocate_run_dir("not/a/run/dir", study) == "not/a/run/dir"
    assert study_rows(study)[0]["metrics"]["run_dir"] == str((study / rel).resolve())
    arm = analyze(study, reference="arm")["arms"]["arm"]
    assert arm["mean_total_input_tokens"] == 100 and arm["mean_cached_share"] == 0.9
