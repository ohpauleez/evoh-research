"""`evoh stream` (Tier E CLI): planning, routing and a zero-spend mock run through real OpenCode and Maven."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pytest

from core.cli import main as evoh_cli_main
from core.evoh_b_cli import load_stream_tasks
from core.gateway import DEFAULT_OPENCODE_BIN
from core.records import SplitKind

# The recorded Gson pilot bundles (one of the research task roots, `work/evoh-b/evoh-research.toml`).
DEFAULT_TASKS_DIR = Path(__file__).resolve().parents[3] / "work" / "evoh-a-pilot" / "tasks"
TASK = "gson-e83ef91dc7"
needs_tasks = pytest.mark.skipif(not (DEFAULT_TASKS_DIR / TASK).is_dir(), reason="recorded Gson task bundles missing")


@needs_tasks
def test_stream_plan_routes_dev_tasks_in_time_order_and_drops_unlisted(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    tasks = load_stream_tasks(DEFAULT_TASKS_DIR)
    ids = [t.task_id for t in tasks]
    assert ids and all(t.split == SplitKind.DEV for t in tasks)
    assert [t.task_time for t in tasks] == sorted(t.task_time for t in tasks)
    m = json.loads((DEFAULT_TASKS_DIR.parents[1] / "evoh-p-track" / "assignment" / "manifest.json").read_text())
    listed = {t: a["split"] for a in m["assignments"] for t in a["task_ids"]}
    on_disk = sorted(p.name for p in DEFAULT_TASKS_DIR.iterdir() if (p / "task_meta.json").is_file())
    assert set(ids) == {t for t in on_disk if listed.get(t) == "DEV"}  # unlisted bundles never enter a learning stream
    assert all(t.group_id.startswith("grp-") for t in tasks)  # real manifest groups

    assert evoh_cli_main(["stream", "--out-dir", str(tmp_path / "s"), "--dry-run", "--block-size", "2", "--limit", "3"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "planned" and len(plan["tasks"]) == 3 and [len(b) for b in plan["blocks"]] == [2, 1]
    assert plan["mechanisms"]["fitness_v2"] and not (tmp_path / "s" / "stream.json").exists()  # nothing ran

    assert evoh_cli_main(["stream", "--out-dir", str(tmp_path / "s2"), "--dry-run", "--off", "b3_allocator", "--limit", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["mechanisms"]["b3_allocator"] is False
    with pytest.raises(SystemExit):
        evoh_cli_main(["stream", "--out-dir", str(tmp_path / "s3"), "--dry-run", "--off", "no_such_mechanism"])


@needs_tasks
@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven (EVOH_SKIP_SLOW=1)")
@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing")
def test_stream_mock_run_commits_one_block_with_zero_spend(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    tasks_dir = tmp_path / "tasks"
    shutil.copytree(DEFAULT_TASKS_DIR / TASK, tasks_dir / TASK, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline"))
    out = tmp_path / "stream"
    rc = evoh_cli_main([
        "stream", "--out-dir", str(out), "--mock", "--tasks-dir", str(tasks_dir), "--block-size", "1", "--base-runs", "1",
        "--forced-k", "0", "--parallel", "1", "--step-cap", "16", "--rollout-timeout", "600", "--no-editor-shell",
    ])
    summary = json.loads(capsys.readouterr().out)
    assert summary["blocks"] == 1 and summary["p16_propensities_passed"]
    report = json.loads((out / "stream_report.json").read_text())
    assert rc == 0 and not report["errors"] and report["blocks"] == 1 and not report["partial"], report
    assert report["ledger"]["observed_copilot_cost_usd"] in (None, 0.0)  # zero provider spend (mock reports $0)
    staged = json.loads((out / "blocks" / "block-000" / "staging" / f"{TASK}.json").read_text())
    assert staged["telemetry"]["schedule"] == "retry" and staged["b3_decision"]["forced"]
    assert staged["registry_entries"] and staged["identity_stamp"]["infra_epoch"]
    assert (out / "state" / "CURRENT").read_text().strip() == "v0001"
    assert json.loads((out / "state" / "v0001" / "commit.json").read_text())["tasks"] == [TASK]
    assert (out / "ledger.jsonl").is_file()  # durable ledger journal
    assert not (tasks_dir / TASK / "hidden_eval_logs").exists()  # nothing is written into a task bundle


@needs_tasks
@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven (EVOH_SKIP_SLOW=1)")
@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing")
def test_stream_mock_from_state_uses_new_operation_keys_and_requested_mode(capsys, tmp_path: Path) -> None:
    from core.block_stream import BlockFrozenStreamRunner
    from tests.test_review_fixes_20261211 import _evidence

    source = BlockFrozenStreamRunner(out_dir=tmp_path / "source", require_manifest=False)
    source.take_block_snapshot(0, "block-000")
    source.commit_block_atomic(0, "block-000", [_evidence("synthetic-dev", "- Retained generic rule.\n")])
    source_digest = source.state_digest()
    out = tmp_path / "continued"
    tasks_dir = tmp_path / "tasks"
    shutil.copytree(DEFAULT_TASKS_DIR / TASK, tasks_dir / TASK, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline"))
    args = ["stream", "--out-dir", str(out), "--mock", "--tasks-dir", str(tasks_dir), "--task", TASK,
            "--from-state", str(source.current_dir()), "--b3-mode", "acting", "--block-size", "1", "--base-runs", "1",
            "--forced-k", "0", "--parallel", "1", "--step-cap", "16", "--rollout-timeout", "600", "--no-editor-shell"]
    assert evoh_cli_main(args) == 0
    capsys.readouterr()
    report = json.loads((out / "stream_report.json").read_text())
    assert report["blocks"] == 1 and not report["errors"]
    assert report["ledger"]["observed_copilot_cost_usd"] in (None, 0.0)
    version = out / "state" / (out / "state" / "CURRENT").read_text().strip()
    learners = json.loads((version / "learners.json").read_text())
    assert learners["b3"]["mode"] == "acting" and learners["b3"]["blocks_observed"] == 2
    assert len(set(learners["b3"]["blocks_seen"])) == 2
    assert report["block_reports"][0]["learning_block_id"] != "block-000"
    assert not report["block_reports"][0]["bank_prune"].get("replayed_noop")
    assert source.state_digest() == source_digest
    # CLI resume must not apply any of the new observations twice.
    assert evoh_cli_main(args) == 0
    capsys.readouterr()
    assert (out / "state" / "CURRENT").read_text().strip() == version.name
    assert json.loads((version / "learners.json").read_text())["b3"] == learners["b3"]
