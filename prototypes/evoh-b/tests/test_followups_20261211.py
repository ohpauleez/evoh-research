"""Opus `#high` as the default improver author, and the B1 follow-ups to Step 7 (2026-12-11). No provider calls.

- The improver author defaults to Opus `#high` (operator decision after Step 8's paired replay).
- A closing fence glued to the next block's opening fence still closes the first block.
- A failed sub-call makes a report incomplete only when the root's answer lacks a run summary or an edit result.
- The live root has 5 turns; the turn before the last says one turn remains.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.author_study import default_authors
from core.b1_analyzer import extract_repl_code
from core.config import DEFAULT_ROLES, resolve_config
from core.ledger import BudgetLedger, ObservableUnits
from core.pilot import B1_ROOT_TURNS, make_adaptive_analyzer
from tests.test_b1_root_and_l3_20261211 import _analyzer


def test_improver_author_defaults_to_opus_high() -> None:
    assert DEFAULT_ROLES["improver_author"] == "github-copilot/claude-opus-5.5#high"
    assert resolve_config().roles["improver_author"].canonical == "github-copilot/claude-opus-5.5#high"
    repo = resolve_config(repo_path=Path(__file__).resolve().parents[1] / "evoh.toml")
    assert repo.roles["improver_author"].variant == "high"
    assert default_authors(repo)["opus"].endswith("#high")


def test_glued_fence_closes_the_first_block() -> None:
    code, closed = extract_repl_code("```repl\nx = 1\n``````repl\ny = 2\n```\n")
    assert closed and code == "x = 1\n"
    code, closed = extract_repl_code("```repl\nx = 1\n```\n")
    assert closed and code == "x = 1\n"


def _answer(*, summaries: dict[str, str], sub_errors: list[str]) -> str:
    content = {
        "run_summaries": {k: json.dumps({"observation": v, "pointers": []}) for k, v in summaries.items()},
        "edit_results": [{"edit_id": "int:t:r1:INV:01", "error": "", "raw": json.dumps({
            "mechanism_hypothesis": "h", "label": "confounded", "direction": "none", "confidence": 0.3,
            "supporting_pointers": [], "contradicting_pointers": []})}],
        "sub_errors": sub_errors, "inspected_runs": list(summaries), "omitted_slices": [],
    }
    return f"```repl\nimport json\nanswer['content'] = json.dumps({content!r})\nanswer['ready'] = True\n```"


def test_sub_call_errors_are_recovered_when_the_answer_covers_every_run_and_edit(tmp_path: Path) -> None:
    an, bundle = _analyzer(tmp_path, [_answer(summaries={"base1": "a", "c1": "b"}, sub_errors=["slice 0 not JSON"])], [])
    rep = an.analyze(bundle)
    assert rep.status == "complete" and "sub_errors_recovered=1" in rep.omitted_regions
    assert rep.call_counts["sub_errors"] == 1 and not rep.extraction_failures


def test_sub_call_errors_still_degrade_a_report_missing_a_run(tmp_path: Path) -> None:
    an, bundle = _analyzer(tmp_path / "x", [_answer(summaries={"base1": "a"}, sub_errors=["slice 0 not JSON"])], [])
    rep = an.analyze(bundle)
    assert rep.status == "incomplete" and "slice 0 not JSON" in rep.extraction_failures


def test_live_root_has_five_turns_and_is_warned_before_the_last(tmp_path: Path) -> None:
    cfg = resolve_config()
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=100_000, wall_seconds=60.0))
    an = make_adaptive_analyzer(ledger=ledger, roles=cfg.roles, task_id="t", client=object(), replayed=False, log_dir=None)
    assert an.max_root_turns == B1_ROOT_TURNS == 5
    prompts: list[str] = []
    an2, bundle = _analyzer(tmp_path, ["```repl\nx = 1\n```"], prompts, turns=4)
    an2.analyze(bundle)
    assert len(prompts) == 4
    assert "One turn remains" in prompts[2] and "One turn remains" not in prompts[1] + prompts[3]
    assert "THIS IS THE LAST TURN" in prompts[3]
