"""The opt-in daily harness lane (Tier C "Start selection", rev2 §18.5) and operator daily promotion (D-3, P8)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.archive import HarnessArchive
from core.cli import main as evoh_cli_main

TREE = {
    "guardrails.md": "- Reproduce the reported failure through the named entry point before editing.\n"
                     "- When a fix touches an overloaded API, load the `repro-first` skill.\n",
    "skills/repro-first/SKILL.md": "---\nname: repro-first\ndescription: reproduce first\n---\nRun the narrowest failing test.\n",
    "policies/c10_work.json": json.dumps({"required_checks": [{"kind": "compile"}], "max_continuations": 1}),
}


def _archive(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "archive"
    arch = HarnessArchive(root)
    ent, _ = arch.submit_derived_candidate(source_tree=dict(TREE), origin_task_id="t1", origin_group_id="g1",
                                           splitter_fn=lambda files: [])  # injected splitter ran: no task facts
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[1.0, 1.0])
    arch.promote_block_candidates("b0")
    for i in range(2):
        arch.credit_parent_outcome(ent.tree_id, base_run_outcomes=[1.0], task_id=f"t{i + 2}")
    assert arch.research_champion_id == ent.tree_id
    return root, ent.tree_id


def test_daily_start_apply_never_overwrites_and_stop_restores_the_repository(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root, tree_id = _archive(tmp_path)
    repo = tmp_path / "repo"
    (repo / ".git" / "info").mkdir(parents=True)
    (repo / "AGENTS.md").write_text("# Team rules\nUse Java 21.\n", encoding="utf-8")
    (repo / ".evoh").mkdir()
    (repo / ".evoh" / "config.toml").write_text("[daily]\nprofile = \"evoh-observe\"\n", encoding="utf-8")
    before = {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()}

    base = ["daily", "start", "--repo", str(repo), "--harness", "research-champion", "--archive-root", str(root)]
    # An experimental harness is only applied with an explicit confirmation.
    with pytest.raises(SystemExit):
        evoh_cli_main([*base, "--apply"])
    assert evoh_cli_main([*base, "--apply", "--confirm-experimental"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["auto_loaded"] is False and plan["auto_promoted"] is False and "EXPERIMENTAL" in plan["warning"]
    agents = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert agents.startswith("# Team rules") and "Reproduce the reported failure" in agents
    assert (repo / ".opencode" / "skills" / "repro-first" / "SKILL.md").is_file()
    assert (repo / ".evoh" / "policies" / "c10_work.json").is_file() and (repo / ".evoh" / "config.toml").is_file()

    # A second apply refuses (the block is already there); nothing is overwritten.
    with pytest.raises(SystemExit):
        evoh_cli_main([*base, "--apply", "--confirm-experimental"])

    assert evoh_cli_main(["daily", "stop", "--repo", str(repo)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["stopped"] and out["stripped"]["kept_modified"] == []
    after = {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    after.pop(".git/info/exclude", None)
    assert {k: v for k, v in after.items()} == {k: v for k, v in before.items()}

    # A user file in the way refuses the whole apply.
    (repo / ".opencode" / "skills" / "repro-first").mkdir(parents=True)
    (repo / ".opencode" / "skills" / "repro-first" / "SKILL.md").write_text("mine\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="already exist"):
        evoh_cli_main([*base, "--apply", "--confirm-experimental"])
    assert (repo / ".opencode" / "skills" / "repro-first" / "SKILL.md").read_text() == "mine\n"
    del tree_id


def test_promote_daily_requires_a_structured_gate_evaluation_and_operator_approval(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root, tree_id = _archive(tmp_path)
    gate = {
        "gate_evaluation_id": "gate-001",
        "tree_id": tree_id,
        "replay_non_inferiority": {"n_tasks": 6, "delta": 0.02, "margin": 0.05, "non_inferior": True},
        "planted_controls": {"total": 4, "passed": 4},
        "operator_approval_id": "op-2026-12-09",
    }
    gp = tmp_path / "gate.json"
    gp.write_text(json.dumps(gate), encoding="utf-8")
    with pytest.raises(SystemExit):
        evoh_cli_main(["archive", "promote-daily", "--root", str(root), "--tree-id", tree_id])
    with pytest.raises(PermissionError):
        evoh_cli_main(["archive", "promote-daily", "--root", str(root), "--tree-id", tree_id, "--gate-evaluation", str(gp)])
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**gate, "gate_evaluation_id": "gate-002", "planted_controls": {"total": 4, "passed": 3}}), encoding="utf-8")
    with pytest.raises(PermissionError):
        evoh_cli_main(["archive", "promote-daily", "--root", str(root), "--tree-id", tree_id, "--gate-evaluation", str(bad),
                       "--operator-approved"])
    assert HarnessArchive(root).daily_champion_id is None
    capsys.readouterr()
    # Hand-written gate JSON is refused even with approval; tests/test_fix_recommend.py covers the computed record.
    with pytest.raises(PermissionError, match="core/gate.py"):
        evoh_cli_main(["archive", "promote-daily", "--root", str(root), "--tree-id", tree_id, "--gate-evaluation", str(gp),
                       "--operator-approved"])
    assert HarnessArchive(root).daily_champion_id is None
