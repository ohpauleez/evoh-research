"""Zero-spend tests for the interpretability fixes and the author-study machinery.

- semantic task screen (§7.3 step 4): message pins and new identifiers;
- test-granular hidden outcomes (fail-to-pass fraction and behavior classes);
- graded B3 quality;
- ledger cache/reasoning token accounting;
- facts/procedure split of a harness (neutral splitter, deterministic application);
- study metrics (similarity, stock overlap, uptake, condition table, judge summary, guard).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.author_study import (
    StudyGuard,
    condition_table,
    executor_uptake,
    harness_metrics,
    procedural_lines,
    shingle_jaccard,
    split_task_facts,
    summarise_judgements,
)
from core.b3_allocator import compute_quality_score
from core.config import ModelRef
from core.ledger import BudgetLedger, ObservableUnits, ReservationState, SpendCapReached
from core.signals import SurefireReport
from core.task_screen import screen_task
from core.tasks import PreparedJavaTask, classify_hidden_failure, hidden_outcome_details


# ── task screen ──────────────────────────────────────────────────────────────────────────────


def _task(tmp_path: Path, *, patch: str, brief: str, main_java: str, summary: dict[str, Any], excerpt: str = "") -> PreparedJavaTask:
    ws = tmp_path / "workspace"
    (ws / "src/main/java/p").mkdir(parents=True)
    (ws / "src/test/java/p").mkdir(parents=True)
    (ws / "src/main/java/p/Lib.java").write_text(main_java, encoding="utf-8")
    (ws / "src/test/java/p/LibTest.java").write_text("class LibTest { void existing() {} }\n", encoding="utf-8")
    (tmp_path / "ref.patch").write_text(patch, encoding="utf-8")
    (tmp_path / "brief_hard.md").write_text(brief, encoding="utf-8")
    (tmp_path / "brief_easy.md").write_text(brief, encoding="utf-8")
    return PreparedJavaTask(
        task_id="t-1", repository="lib", commit_sha="c", parent_sha="p", timestamp="0", bundle_dir=tmp_path,
        workspace_dir=ws, hidden_dir=tmp_path, reference_patch_path=tmp_path / "ref.patch",
        reference_test_files=("src/test/java/p/LibTest.java",), reference_test_classes=("p.LibTest",),
        main_files=("src/main/java/p/Lib.java",), maven_module=None, start_source_fingerprint="fp",
        brief_easy_path=tmp_path / "brief_easy.md", brief_hard_path=tmp_path / "brief_hard.md",
        parent_failure_excerpt=excerpt, validation_summary=summary,
    )


MAIN = '''class Lib {
  char q = '"';
  void a(String s, String path) {
    throw new IllegalStateException("Failed parsing '" + s + "' as URL; at path " + path);
  }
}
'''


def test_screen_flags_unconveyed_message_pins_but_not_templated_messages(tmp_path: Path) -> None:
    patch = (
        "+++ b/src/test/java/p/LibTest.java\n"
        "+    var e = assertThrows(IllegalStateException.class, () -> f());\n"
        "+    assertThat(e).hasMessageThat().isEqualTo(\"Failed parsing 'null' as URL; at path $\");\n"
        "+    var e2 = assertThrows(IllegalStateException.class, () -> g());\n"
        "+    assertThat(e2).hasMessageThat().isEqualTo(\"Null value is not allowed in int[] array; at path $[1]\");\n"
        "+    assertThat(e2).hasMessageThat().contains(\"\\uD834\\uDD1E\");\n"
    )
    t = _task(tmp_path, patch=patch, brief="symptoms only", main_java=MAIN, summary={"hidden_failing_tests": ["p.LibTest#x"], "parent_failure_kind": "tests"})
    r = screen_task(t)
    assert not r.eligible
    # Built by concatenation in the parent (char literal '"' must not break literal pairing): conveyed.
    assert "Failed parsing 'null' as URL; at path $" not in r.message_pins
    # A brand-new message: pinned. Test input (no prose) is ignored.
    assert r.message_pins == ("Null value is not allowed in int[] array; at path $[1]",)


def test_screen_new_api_eligible_only_when_named_in_brief(tmp_path: Path) -> None:
    patch = "+++ b/src/test/java/p/LibTest.java\n+    assertThat(Lib.isValidNumber(\"1\")).isTrue();\n"
    excerpt = "[ERROR] cannot find symbol\n  symbol:   method isValidNumber(java.lang.String)\n"
    summary = {"hidden_failing_tests": [], "parent_failure_kind": "test_compile", "commit_tests_run": 5}
    named = _task(tmp_path / "a", patch=patch, brief="Add `isValidNumber` ...", main_java=MAIN, summary=summary, excerpt=excerpt)
    unnamed = _task(tmp_path / "b", patch=patch, brief="Numbers are mis-validated.", main_java=MAIN, summary=summary, excerpt=excerpt)
    assert screen_task(named).eligible and screen_task(named).named_in_brief == ("isValidNumber",)
    r = screen_task(unnamed)
    assert not r.eligible and r.new_identifiers == ("isValidNumber",)


# ── test-granular hidden outcomes ────────────────────────────────────────────────────────────


def test_hidden_outcome_details_classifies_each_fail_to_pass_test(tmp_path: Path) -> None:
    f2p = ["p.T#a", "p.T#b", "p.T#c", "p.T#d"]
    t = _task(tmp_path, patch="", brief="", main_java=MAIN, summary={"hidden_failing_tests": f2p})
    rep = SurefireReport(
        test_ids=frozenset(f2p + ["p.T#old"]),
        failing=frozenset({"p.T#b", "p.T#c", "p.T#d", "p.T#old"}),
        details={
            "p.T#b": {"kind": "failure", "type": "AssertionError", "message": "value of: assertThrows(...).getMessage()\nexpected: X", "trace": ""},
            "p.T#c": {"kind": "failure", "type": "AssertionError", "message": "unexpected exception type thrown; expected:<X> but was:<Y>", "trace": ""},
            "p.T#d": {"kind": "error", "type": "NullPointerException", "message": "", "trace": "at p.Lib"},
        },
    )
    d = hidden_outcome_details(t, rep, applied=True, timed_out=False)
    assert d["f2p_total"] == 4 and d["f2p_passed"] == 1 and d["behavior_ok"] == 2
    assert d["classes"] == {"passed": 1, "message_only": 1, "wrong_type": 1, "other": 1}
    assert d["p2p_regressions"] == ["p.T#old"]
    assert classify_hidden_failure({"message": "expected instance of Foo"}) == "wrong_type"


def test_hidden_outcome_details_for_new_api_tasks(tmp_path: Path) -> None:
    t = _task(tmp_path, patch="", brief="", main_java=MAIN, summary={"hidden_failing_tests": [], "commit_tests_run": 7})
    ran = SurefireReport(test_ids=frozenset({"p.T#a", "p.T#b"}), failing=frozenset({"p.T#b"}))
    d = hidden_outcome_details(t, ran, applied=True, timed_out=False)
    assert (d["f2p_basis"], d["f2p_total"], d["f2p_passed"]) == ("all_reference_tests", 2, 1)
    # Hidden tests still do not compile against the candidate: every reference test fails.
    d2 = hidden_outcome_details(t, SurefireReport(), applied=True, timed_out=False)
    assert (d2["f2p_total"], d2["f2p_passed"], d2["classes"]) == (7, 0, {"compile_error": 7})


def test_graded_quality_uses_fraction_but_t0_still_gates() -> None:
    assert compute_quality_score(t0_mandatory_passed=True, hidden_passed=False, hidden_fraction=0.5) == 0.625
    assert compute_quality_score(t0_mandatory_passed=True, hidden_passed=False) == 0.25
    assert compute_quality_score(t0_mandatory_passed=False, hidden_passed=True, hidden_fraction=1.0) == 0.0


# ── ledger ───────────────────────────────────────────────────────────────────────────────────


def test_ledger_records_cache_and_reasoning_tokens() -> None:
    led = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=10_000, wall_seconds=100.0))
    res = led.reserve(ObservableUnits(requests=2, max_output_tokens=1000, wall_seconds=10.0), role="improver_author", purpose="x", task_id="t")
    led.dispatch(res.reservation_id, model="claude-opus-5.5", variant="xhigh")
    led.finish(
        res.reservation_id, outcome=ReservationState.SETTLED,
        actual=ObservableUnits(requests=2, max_output_tokens=100, wall_seconds=1.0),
        input_tokens=6, output_tokens=100, copilot_cost_usd=0.5,
        cache_read_tokens=40_000, cache_write_tokens=5_000, reasoning_tokens=30,
    )
    rec = led.records()[0]
    assert (rec["cache_read_tokens"], rec["cache_write_tokens"], rec["reasoning_tokens"]) == (40_000, 5_000, 30)


# ── facts / procedure split ──────────────────────────────────────────────────────────────────

HARNESS = {
    "systemprompt.md": "Reproduce first, then fix. The NPE is in `MapTypeAdapterFactory.read` line 186.\n",
    "LongTermMEMORY.md": "<!-- evoh:task-fact --> in this workspace, ArrayTypeAdapter is also affected <!-- /evoh:task-fact -->\n",
    "skills/verify/SKILL.md": "---\nname: verify\ndescription: verifying a change\n---\n\nRun the module's tests with `mvn -o -q test`.\n",
}


class FakeClient:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def generate_exact(self, **kw: Any) -> Any:
        self.calls.append(kw)
        return SimpleNamespace(text=self.reply)


def test_split_removes_tagged_and_marked_facts_and_keeps_procedure(tmp_path: Path) -> None:
    reply = json.dumps(
        {"spans": [
            {"file": "systemprompt.md", "text": "The NPE is in `MapTypeAdapterFactory.read` line 186."},
            {"file": "systemprompt.md", "text": "this text does not exist"},
        ]}
    )
    client = FakeClient(reply)
    guard_calls: list[tuple[str, str]] = []
    out = split_task_facts(
        HARNESS, client=client, model=ModelRef.parse("github-copilot/kimi-k3#max"), ledger_task="t:opus",
        guard=lambda k, l: guard_calls.append((k, l)), out_dir=tmp_path / "split", repository="somelib",  # type: ignore[arg-type]
    )
    proc, facts = out["procedure_tree"], out["facts_tree"]["LongTermMEMORY.md"]
    assert "MapTypeAdapterFactory" not in json.dumps(proc) and "ArrayTypeAdapter" not in json.dumps(proc)
    assert "Reproduce first, then fix." in proc["systemprompt.md"]
    assert proc["skills/verify/SKILL.md"] == HARNESS["skills/verify/SKILL.md"]
    assert "LongTermMEMORY.md" not in proc  # emptied files are dropped
    assert "MapTypeAdapterFactory.read" in facts and "ArrayTypeAdapter is also affected" in facts
    assert (out["spans_matched"], out["spans_unmatched"], out["facts"]) == (1, 1, 2)
    assert out["procedure_validation_error"] == ""
    assert 0.0 < out["fact_share_md_chars"] < 1.0
    assert guard_calls and client.calls[0]["role"] == "reviewer"
    # The splitter only sees markdown; scripts never go to it and are kept intact.
    assert "=== FILE: skills/verify/SKILL.md ===" in client.calls[0]["messages"][0]["text"]
    assert "in repository `somelib`" in client.calls[0]["messages"][0]["text"]  # the task's repository, never a fixed one


def test_split_with_unparseable_reply_falls_back_to_tags_only(tmp_path: Path) -> None:
    out = split_task_facts(
        HARNESS, client=FakeClient("sorry, no JSON"), model=ModelRef.parse("github-copilot/kimi-k3#max"),
        ledger_task="t", guard=lambda *_: None, out_dir=tmp_path / "s", repository="somelib",  # type: ignore[arg-type]
    )
    assert out["spans_marked"] == 0 and out["facts"] == 1
    assert "MapTypeAdapterFactory" in out["procedure_tree"]["systemprompt.md"]


# ── metrics ──────────────────────────────────────────────────────────────────────────────────


def test_harness_metrics_similarity_and_overlap() -> None:
    stock = "I will reproduce the failure first and then grep the package for the same call"
    m = harness_metrics(HARNESS, stock)
    assert m["skills"] == ["verify"] and m["tagged_facts"] == 1 and m["files"] == 3
    assert 0.0 <= m["stock_overlap_3gram"] <= 1.0
    assert shingle_jaccard("load the skill first", "load the skill first") == 1.0
    assert shingle_jaccard("alpha beta gamma", "delta epsilon zeta") == 0.0
    assert procedural_lines("- Always run tests\n- The bug is in Foo\nCheck the map path\n") == 2


def test_executor_uptake_counts_skills_and_scripts(tmp_path: Path) -> None:
    ep = tmp_path / "episode"
    ep.mkdir()
    lines = [
        {"type": "tool_use", "part": {"type": "tool", "tool": "skill", "state": {"input": {"id": "verify"}}}},
        {"type": "tool_use", "part": {"type": "tool", "tool": "shell", "state": {"input": {"command": "python3 scripts/check.py"}}}},
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"input": {"filePath": "x"}}}},
    ]
    (ep / "stdout.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    u = executor_uptake(tmp_path, HARNESS)
    assert u["skills_loaded"] == ["verify"] and u["scripts_run"] == 1 and u["tools"]["read"] == 1


def test_condition_table_groups_replicates_and_excludes_calibration() -> None:
    def row(cond: str, phase: str, frac: float | None, arm: str = "opus") -> dict[str, Any]:
        return {"task_id": "t", "arm": arm, "condition": cond, "phase": phase, "hidden_passed": frac == 1.0,
                "t0_mandatory_passed": True, "hidden": {"f2p_fraction": frac, "behavior_fraction": frac},
                "steps": 10, "wall_seconds": 60.0, "cost_usd": 0.01, "uptake": {"skills_loaded": []}}

    rows = [row("c1", "arm", 0.5), row("c1", "extra", 1.0), row("c1", "extra", 0.0),
            row("stock", "base", 0.0, "stock"), row("stock", "calibration", 1.0, "stock")]
    tab = {(r["arm"], r["condition"]): r for r in condition_table(rows)}
    assert tab[("opus", "c1")]["n"] == 3 and tab[("opus", "c1")]["f2p_mean"] == 0.5
    assert tab[("opus", "c1")]["hidden_pass"] == 1
    assert tab[("stock", "stock")]["n"] == 1


def test_judge_summary_maps_scores_back_to_arms_and_checks_order_consistency() -> None:
    v = [
        {"order": 1, "scores": {"opus": {"novelty": 4, "correctness": 5}, "sol": {"novelty": 2, "correctness": 4}}, "preference": "opus"},
        {"order": 2, "scores": {"sol": {"novelty": 3, "correctness": 4}, "opus": {"novelty": 4, "correctness": 4}}, "preference": "opus"},
    ]
    s = summarise_judgements(v)
    assert s["mean_scores"]["opus"] == {"novelty": 4.0, "correctness": 4.5}
    assert s["preferences"] == {"opus": 2} and s["consistent_across_orders"] is True


def test_study_guard_counts_inflight_sessions() -> None:
    led = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=10_000, wall_seconds=100.0))
    g = StudyGuard(led, cap_usd=4.0, margin_usd=1.0)
    g("rollout", "a")  # nothing spent or in flight: 0 + 0 + 1.0 <= 4.0
    res = led.reserve(ObservableUnits(requests=1, max_output_tokens=10, wall_seconds=1.0), role="improver_author", purpose="p", task_id="t")
    led.dispatch(res.reservation_id, model="claude-opus-5.5", variant="xhigh")
    with pytest.raises(SpendCapReached, match="in flight"):
        g("stage", "b")  # 0 spent + 3.2 for the improver-author session in flight + 1.0 margin > 4.0
    assert g.events[-1]["inflight_usd"] == 3.2  # estimated by ledger role, not by model name


def test_default_authors_and_judge_come_from_the_configured_roles() -> None:
    from core.author_study import arm_name, default_authors, default_judge
    from core.config import resolve_config

    cfg = resolve_config(protocol_override={"models": {"improver_author": "prov/alpha-model-2#high",
                                                       "selector": "prov/gpt-9-beta#high", "judge_panel": [
                                                           "prov/gpt-9-beta#high", "prov/kimi-k9#max"]}})
    authors = default_authors(cfg)
    assert authors == {"model": "prov/alpha-model-2#high", "beta": "prov/gpt-9-beta#high"}
    assert default_judge(cfg, authors) == "prov/kimi-k9#max"  # the first panel model no author shares a family with
    assert arm_name(ModelRef.parse("github-copilot/claude-opus-5.5#high")) == "opus"
    assert arm_name(ModelRef.parse("github-copilot/gpt-6.1-sol#high")) == "sol"


# ── B1 root-program extraction (live failure: inner fences cut every program) ────────────────


def test_repl_extraction_ignores_fences_inside_strings_and_flags_stderr_errors() -> None:
    from core.b1_analyzer import _exec_failed, extract_repl_code

    reply = (
        "Plan first.\n```repl\nimport json\n"
        "def clean(text):\n    if text.startswith(\"```\"):\n        text = text.strip(\"`\")\n    return text\n"
        "answer['content'] = json.dumps({'ok': clean('```x```')})\nanswer['ready'] = True\n```\ntrailing prose"
    )
    code, closed = extract_repl_code(reply)
    assert closed and code.rstrip().endswith("answer['ready'] = True")
    compile(code, "<root>", "exec")
    unclosed, closed2 = extract_repl_code("```python\nx = 1\n")
    assert unclosed == "x = 1\n" and not closed2
    # Tier A11: replies without a code fence are never executed.
    assert extract_repl_code("x = 2") == ("", False)
    ok_but_crashed = SimpleNamespace(ok=True, stderr="Traceback (most recent call last):\n  ...\nSyntaxError: bad")
    assert _exec_failed(ok_but_crashed)
    assert not _exec_failed(SimpleNamespace(ok=True, stderr=""))
    assert _exec_failed(SimpleNamespace(ok=False, stderr=""))


def test_screen_flags_reference_patches_that_rewrite_existing_assertions(tmp_path: Path) -> None:
    patch = (
        "diff --git a/src/test/java/p/LibTest.java b/src/test/java/p/LibTest.java\n"
        "--- a/src/test/java/p/LibTest.java\n+++ b/src/test/java/p/LibTest.java\n"
        "-    assertThat(e).hasMessageThat().startsWith(\"Old message\");\n"
        "+    assertThat(e).hasMessageThat().startsWith(\"Failed parsing\");\n"
        "diff --git a/src/test/java/p/NewTest.java b/src/test/java/p/NewTest.java\n"
        "new file mode 100644\n--- /dev/null\n+++ b/src/test/java/p/NewTest.java\n+    assertTrue(x);\n"
    )
    t = _task(tmp_path, patch=patch, brief="b", main_java=MAIN, summary={"hidden_failing_tests": ["p.LibTest#a"]})
    r = screen_task(t)
    assert not r.eligible and r.stats["removed_existing_assertions"] == 1
    assert any(x.startswith("t0_conflict") for x in r.reasons)
