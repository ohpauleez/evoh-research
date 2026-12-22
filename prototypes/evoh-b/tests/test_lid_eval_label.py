"""Q4 analysis-time semantic labelling (`core/lid_label.py`) on SYNTHETIC bundles only: reference-fix method extraction
(hunks located in the start workspace and mapped onto declarations), the failure-to-constituent map, the fault-site and
same-change rules (LM and rule baseline), the decomposition labels, the content-free output, and custody (pilot vs
confirmatory, the freeze, protected rows)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_label as L
from core import lid_probe_analysis as PA

JAVA = """package com.x;

import java.util.List;

public class Foo {
    private final int n;

    public Foo(int n) {
        this.n = n;
    }

    public int plus(int a) {
        return a + n;
    }

    public int times(int a) {
        // a comment with braces { }
        return a * n;
    }

    static class Inner {
        String name() {
            return "inner";
        }
    }

    Runnable r() {
        return () -> System.out.println(n);
    }
}
"""


def fix_patch(path: str, old_start: int, old: list[str], new: list[str], context_before: list[str] = (),
              context_after: list[str] = ()) -> str:
    """A git-style one-hunk patch replacing `old` by `new` at `old_start` (1-based, the first context line)."""
    body = [" " + c for c in context_before] + ["-" + o for o in old] + ["+" + n for n in new] + [" " + c for c in context_after]
    n_old = len(context_before) + len(old) + len(context_after)
    n_new = len(context_before) + len(new) + len(context_after)
    return (f"diff --git a/{path} b/{path}\nindex 1..2 100644\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -{old_start},{n_old} +{old_start},{n_new} @@ public class Foo {{\n" + "\n".join(body) + "\n")


SRC = "mod/src/main/java/com/x/Foo.java"


def write_bundle(root: Path, task_id: str, patch: str, *, java: str = JAVA, target_method: str = "plus",
                 tests: tuple[str, ...] = ("com.x.FooTest#testPlus",)) -> Path:
    b = root / task_id
    (b / "workspace" / Path(SRC).parent).mkdir(parents=True)
    (b / "workspace" / SRC).write_text(java)
    (b / "hidden").mkdir()
    (b / "hidden" / "reference_fix.patch").write_text(patch)
    (b / "task_meta.json").write_text(json.dumps({"task_id": task_id, "validation_summary": {
        "target": {"file": SRC, "class_name": "com.x.Foo", "method": target_method}, "hidden_failing_tests": list(tests)}}))
    return b


def write_composite(root: Path, task_id: str, parts: dict[str, tuple[str, str, tuple[str, ...]]], java: str = JAVA) -> Path:
    """`parts`: constituent id -> (its own fix patch, its target method, its failing tests)."""
    b = root / task_id
    (b / "workspace" / Path(SRC).parent).mkdir(parents=True)
    (b / "workspace" / SRC).write_text(java)
    (b / "hidden").mkdir()
    for cid, (patch, _m, _t) in parts.items():
        (b / "hidden" / "constituents" / cid).mkdir(parents=True)
        (b / "hidden" / "constituents" / cid / "reference_fix.patch").write_text(patch)
    (b / "hidden" / "reference_fix.patch").write_text("".join(p for p, _m, _t in parts.values()))
    (b / "hidden" / "composition.json").write_text(json.dumps({
        "task_id": task_id, "constituents": list(parts), "target_methods": [f"{SRC}:{m}" for _p, m, _t in parts.values()],
        "constituent_hidden_tests": {cid: list(t) for cid, (_p, _m, t) in parts.items()}}))
    return b


PLUS_FIX = fix_patch(SRC, 12, ["        return a + n;"], ["        return a + n + 0;"], ["    public int plus(int a) {"], ["    }"])
TIMES_FIX = fix_patch(SRC, 16, ["        return a * n;"], ["        return n * a;"], ["    public int times(int a) {",
                                                                                     "        // a comment with braces { }"], ["    }"])
CTOR_FIX = fix_patch(SRC, 8, ["        this.n = n;"], ["        this.n = n + 1;"], ["    public Foo(int n) {"], ["    }"])


def test_java_members_cover_methods_constructors_inner_types_and_lambdas() -> None:
    labels = {(m.label, m.start, m.end) for m in L.java_members(JAVA)}
    assert ("Foo.<init>", 8, 10) in labels and ("Foo.plus", 12, 14) in labels and ("Foo.times", 16, 19) in labels
    assert ("Inner.name", 22, 24) in labels and ("Foo.r", 27, 29) in labels
    assert L.members_at(L.java_members(JAVA), 23) == {"Inner.name"}
    assert L.members_at(L.java_members(JAVA), 11) == set()


def test_site_and_test_keys_normalize_frames_answers_and_test_ids() -> None:
    assert L.site_key("Foo.plus") == "Foo.plus" == L.site_key("com.x.Foo.plus(Foo.java:13)") == L.site_key("at com.x.Foo.plus")
    assert L.site_key("Foo$Inner.name") == "Inner.name" and L.site_key("Foo$1.compare") == "Foo.compare"
    assert L.site_key("Foo.lambda$r$0") == "Foo.r" and L.site_key("Foo.<init>") == "Foo.<init>" == L.site_key("Foo.Foo")
    assert L.site_key("mod/src/main/java/com/x/Foo.java#plus") == "Foo.plus"
    for none in ("NONE", "unlisted:Foo.plus", "unparsed", "", None, "plus"):
        assert L.site_key(none) is None
    assert L.test_key("com.x.FooTest#testPlus") == "FooTest#testPlus" == L.test_key("test:com.x.FooTest#testPlus")
    assert L.test_key("testPlus(com.x.FooTest)") == "FooTest#testPlus" == L.test_key("com.x.FooTest.testPlus[1]")


def test_reference_fix_methods_from_hunks_located_in_the_start_state(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / Path(SRC).parent).mkdir(parents=True)
    (ws / SRC).write_text(JAVA)
    assert L.touched_methods(PLUS_FIX, ws) == ({"Foo.plus"}, 0)
    assert L.touched_methods(PLUS_FIX + TIMES_FIX + CTOR_FIX, ws) == ({"Foo.plus", "Foo.times", "Foo.<init>"}, 0)
    # the header line is off (a composite's transplanted fault moved the code): located by its old-side lines
    shifted = PLUS_FIX.replace("@@ -12,3 +12,3 @@", "@@ -30,3 +30,3 @@")
    assert L.touched_methods(shifted, ws) == ({"Foo.plus"}, 0)
    # a hunk whose old lines are absent is unresolved; a test source and a non-Java file are ignored
    absent = fix_patch(SRC, 12, ["        return 42;"], ["        return 43;"])
    assert L.touched_methods(absent, ws) == (set(), 1)
    test_src = PLUS_FIX.replace(SRC, "mod/src/test/java/com/x/FooTest.java")
    assert L.touched_methods(test_src, ws) == (set(), 0)
    # a whole new method inserted between two methods belongs to neither; an insertion inside a body does
    between = (f"diff --git a/{SRC} b/{SRC}\n--- a/{SRC}\n+++ b/{SRC}\n@@ -14,2 +14,5 @@\n     }}\n+\n+    int extra() {{ return 1; }}\n+\n \n")
    assert L.touched_methods(between, ws) == (set(), 0)
    inside = (f"diff --git a/{SRC} b/{SRC}\n--- a/{SRC}\n+++ b/{SRC}\n@@ -12,2 +12,3 @@\n     public int plus(int a) {{\n"
              f"+        a = a + 0;\n         return a + n;\n")
    assert L.touched_methods(inside, ws) == ({"Foo.plus"}, 0)
    # a removed line that starts with "--" is a body line, never a file header
    dashes = f"diff --git a/{SRC} b/{SRC}\n--- a/{SRC}\n+++ b/{SRC}\n@@ -17,1 +17,1 @@\n--- not a header\n+x\n"
    h = L.parse_patch(dashes)
    assert len(h) == 1 and h[0].removed == [0] and h[0].old == ["-- not a header"] and h[0].path == SRC


def test_touched_declarations_is_the_one_public_reading_for_derivation_and_labelling(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / Path(SRC).parent).mkdir(parents=True)
    (ws / SRC).write_text(JAVA)
    decls = L.touched_declarations(TIMES_FIX + CTOR_FIX + PLUS_FIX + TIMES_FIX, ws)
    assert [(d.path, d.member.label, d.hunk) for d in decls] == [(SRC, "Foo.times", 0), (SRC, "Foo.<init>", 1), (SRC, "Foo.plus", 2)]
    times, ctor, plus = (d.member for d in decls)
    assert (times.name, times.owner, times.direct_owner, times.params, times.start, times.name_line, times.end) == (
        "times", "Foo", "Foo", ("int",), 16, 16, 19)
    assert ctor.constructor and ctor.params == ("int",) and (ctor.start, ctor.name_line, ctor.end) == (8, 8, 10)
    assert decls[2].site_key == "Foo.plus" and decls[2].ident == f"{SRC}#Foo.plus"
    keys, idents, unresolved = L.touched_sites(TIMES_FIX + CTOR_FIX + PLUS_FIX, ws)
    assert keys == {d.site_key for d in decls} and idents == {d.ident for d in decls} and unresolved == 0
    assert L.touched_methods(PLUS_FIX, ws) == ({"Foo.plus"}, 0) and L.locate_hunk is L._locate
    inner = fix_patch(SRC, 22, ['            return "inner";'], ['            return "INNER";'], ["        String name() {"], ["        }"])
    (d,) = L.touched_declarations(inner, ws)
    assert (d.member.label, d.member.owner, d.member.direct_owner, d.ident) == ("Inner.name", "Inner", "Inner", f"{SRC}#Inner.name")


def test_a_bundle_without_a_reference_fix_has_no_semantic_truth(tmp_path: Path) -> None:
    """A real-commit DEV bundle (no `reference_fix.patch`): its fault-site and same-change checks stay unlabelled (None,
    counted as `no_reference_fix`); its family is not the LID-2 DEV reference's."""
    b = write_bundle(tmp_path, "gson-2bc8b5ea5b", PLUS_FIX)
    (b / "hidden" / "reference_fix.patch").unlink()
    truth = L.load_task_truth(b)
    assert truth.fixed == (False,) and truth.touched == (frozenset(),) and truth.unresolved_hunks == 0
    for c in (fs_check("Foo.plus"), {"sub_call": 1, "oracle_kind": "locate_same_change", "semantic": True, "linked": True,
                                    "semantic_kind": "same_change", "item": f"times@{SRC}:16", "target": f"Foo.plus@{SRC}:12",
                                    "model_answer": "no"}):
        lab = L.label_check(c, truth, {})
        assert lab["correct"] is None and lab["rule_correct"] is None and lab["reason"] == "no_reference_fix"
    assert LE.task_family("gson-2bc8b5ea5b", "single") == "other"
    d = A.Data(spec=A.load_spec(None), rep="", panel="pilot", runs=[], measures={}, calls=[])
    real = PA.normalize_probe(_probe("gson-2bc8b5ea5b"))
    fault = PA.normalize_probe(_probe("gson-fault-0b8b7d2327"))
    assert not d.dev_single(real) and d.dev_single(fault)  # the 40 DEV faults only
    tasks = tmp_path / "roots"
    tasks.mkdir()
    shutil.move(str(b), str(tasks / b.name))
    pdir = _probe_dir(tmp_path, [(_probe("gson-2bc8b5ea5b"), _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Foo.plus")]))])
    res = L.label(probe_dirs=[pdir], task_roots=[tasks], out=tmp_path / "l.jsonl")
    labels = PA.load_labels([tmp_path / "l.jsonl"])
    assert res["tasks_without_reference_fix"] == 1 and labels.meta[0]["tasks_without_reference_fix"] == 1
    assert [v["reason"] for v in labels.checks.values()] == ["no_reference_fix"] and not labels.decompositions


def test_task_truth_single_and_composite_with_the_constituent_test_map(tmp_path: Path) -> None:
    single = L.load_task_truth(write_bundle(tmp_path, "gson-fault-s1", PLUS_FIX))
    assert single.constituents == ("gson-fault-s1",) and single.touched == (frozenset({"Foo.plus"}),)
    assert single.test_constituents("anything") == {0}
    comp = L.load_task_truth(write_composite(tmp_path, "gson-composed-c1", {
        "gson-fault-a": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus",)),
        "gson-fault-b": (TIMES_FIX, "times", ("com.x.FooTest#testTimes", "com.x.BarTest#testTimes"))}))
    assert comp.constituents == ("gson-fault-a", "gson-fault-b")
    assert comp.touched == (frozenset({"Foo.plus"}), frozenset({"Foo.times"}))
    assert comp.test_constituents("test:com.x.FooTest#testTimes") == {1} and comp.test_constituents("com.x.FooTest#testPlus") == {0}
    assert comp.test_constituents("com.x.Other#t") == frozenset()
    flipped = comp.reorder(["gson-fault-b", "gson-fault-a"])
    assert flipped.touched[0] == {"Foo.times"} and flipped.test_constituents("com.x.FooTest#testPlus") == {1}
    with pytest.raises(L.LabelRefused):
        comp.reorder(["gson-fault-b", "gson-fault-x"])
    # the generation-time target is added when no hunk resolves
    lost = L.load_task_truth(write_bundle(tmp_path, "gson-fault-s2", fix_patch(SRC, 12, ["  gone"], ["  x"]), target_method="times"))
    assert lost.touched == (frozenset({"Foo.times"}),) and lost.unresolved_hunks == 1


def fs_check(answer: str | None, *, test: str = "com.x.FooTest#testPlus", rule: str | None = "Foo.plus",
             options: list[str] | None = None) -> dict:
    c = {"sub_call": 0, "oracle_kind": "triage_fault_site", "semantic": True, "semantic_kind": "fault_site", "linked": True,
         "item": "test:" + test, "test_id": test, "model_answer": answer, "rule_answer": rule}
    if options is not None:
        c["options"] = options
    return c


def test_fault_site_rule_for_the_lm_and_the_rule_baseline(tmp_path: Path) -> None:
    truth = L.load_task_truth(write_composite(tmp_path, "gson-composed-c1", {
        "gson-fault-a": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus",)),
        "gson-fault-b": (TIMES_FIX, "times", ("com.x.FooTest#testTimes",))}))
    lab = lambda c: L.label_check(c, truth, {})  # noqa: E731
    assert lab(fs_check("Foo.plus")) | {} == {"semantic_kind": "fault_site", "correct": True, "rule_correct": True,
                                              "rule_frame_correct": None, "constituent": 0, "reason": "labelled",
                                              "attainable": True, "answer_none": False, "n_options": None, "truth_yes": None}
    # the OTHER constituent's fault site is wrong for this failure
    assert lab(fs_check("Foo.times"))["correct"] is False
    assert lab(fs_check("Foo.times", test="com.x.FooTest#testTimes", rule="Foo.plus")) | {} == {
        "semantic_kind": "fault_site", "correct": True, "rule_correct": False, "rule_frame_correct": None, "constituent": 1,
        "reason": "labelled", "attainable": None, "answer_none": False, "n_options": None, "truth_yes": None}
    # NONE: right iff no listed frame is a fault site of the failure's constituent
    assert lab(fs_check("NONE", rule="Util.f", options=["Util.f", "Util.g"]))["correct"] is True
    assert lab(fs_check("NONE", rule="Util.f", options=["Util.f", "Foo.plus"]))["correct"] is False
    assert lab(fs_check("NONE", rule="NONE"))["correct"] is True and lab(fs_check("NONE", rule="NONE"))["rule_correct"] is True
    assert lab(fs_check("NONE", rule="Foo.plus"))["correct"] is False  # the first listed frame is the site
    unknown = lab(fs_check("NONE", rule="Util.f"))
    assert unknown["correct"] is None and unknown["reason"] == "no_options"
    assert lab(fs_check("unlisted:Foo.plus"))["correct"] is False and lab(fs_check("unparsed"))["correct"] is False
    unmapped = lab(fs_check("Foo.plus", test="com.x.Other#t"))
    assert unmapped["correct"] is None and unmapped["reason"] == "test_unmapped"
    # a micro check of a composite gets only the constituent attribution
    micro = lab({"sub_call": 0, "oracle_kind": "build_failure_category", "oracle_passed": True, "linked": True,
                 "item": "test:com.x.FooTest#testTimes"})
    assert micro == {"semantic_kind": None, "correct": None, "rule_correct": None, "rule_frame_correct": None, "constituent": 1,
                     "reason": "attribution", "attainable": None, "answer_none": None, "n_options": None, "truth_yes": None}


def test_same_change_rule_resolves_pointers_in_the_start_state(tmp_path: Path) -> None:
    truth = L.load_task_truth(write_bundle(tmp_path, "gson-fault-s1", PLUS_FIX + TIMES_FIX))
    base = {"sub_call": 1, "oracle_kind": "locate_same_change", "semantic": True, "semantic_kind": "same_change", "linked": True,
            "target": f"Foo.plus@{SRC}:12"}
    lab = lambda **kw: L.label_check({**base, **kw}, truth, {})  # noqa: E731
    assert lab(item=f"times@{SRC}:16", model_answer="yes", rule_answer="no") | {} == {
        "semantic_kind": "same_change", "correct": True, "rule_correct": False, "rule_frame_correct": None, "constituent": 0,
        "reason": "labelled", "attainable": None, "answer_none": None, "n_options": None, "truth_yes": True}
    assert lab(item=f"name@{SRC}:22", model_answer="YES")["correct"] is False
    assert lab(item=f"name@{SRC}:22", model_answer="no")["correct"] is True
    assert lab(item=f"name@{SRC}:22", model_answer="maybe")["correct"] is False
    assert lab(item="", model_answer="no")["reason"] == "unresolved_candidate"
    assert lab(item="nowhere", model_answer="no")["correct"] is True  # a bare name that is no fault site: NO


def test_decomposition_labels_defects_hits_and_the_attainable_ceiling(tmp_path: Path) -> None:
    truth = L.load_task_truth(write_composite(tmp_path, "gson-composed-c1", {
        "gson-fault-a": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus", "com.x.FooTest#testPlus2")),
        "gson-fault-b": (TIMES_FIX, "times", ("com.x.FooTest#testTimes",))}))
    out = {"failures": [
        {"key": "test:com.x.FooTest#testPlus", "listed_frames": ["Foo.plus"], "rule_fault_site": {"frame": "Foo.plus"},
         "lm_fault_site": {"frame": "Foo.plus"}},
        {"key": "test:com.x.FooTest#testPlus2", "listed_frames": ["Util.f", "Foo.plus"], "rule_fault_site": {"frame": "Util.f"},
         "lm_fault_site": {"frame": "Foo.plus"}},
        {"key": "test:com.x.FooTest#testTimes", "listed_frames": [], "rule_fault_site": {"frame": "NONE"},
         "lm_fault_site": {"frame": "NONE"}},
        {"key": "compile:Foo.java:3:1"}],
        "defects": [{"id": "D1", "records": ["test:com.x.FooTest#testPlus", "test:com.x.FooTest#testPlus2"]},
                    {"id": "D2", "records": ["test:com.x.FooTest#testTimes"]}],
        "rule_defects": [{"id": "D1", "records": ["test:com.x.FooTest#testPlus"]},
                         {"id": "D2", "records": ["test:com.x.FooTest#testPlus2"]},
                         {"id": "D3", "records": ["test:com.x.FooTest#testTimes"]}]}
    d = L.label_decomposition(out, truth)
    assert d["listed"] == [True, False] and d["n_constituents"] == 2
    assert [r["constituent"] for r in d["records"]] == [0, 0, 1, None]
    assert [r["lm_defect"] for r in d["records"]] == [0, 0, 1, None] and [r["rule_defect"] for r in d["records"]] == [0, 1, 2, None]
    assert [r["lm_hits"] for r in d["records"]] == [[0], [0], [], []] and [r["rule_hits"] for r in d["records"]] == [[0], [], [], []]
    s = PA.decomposition_summary(d)
    assert s["ari_lm"] == pytest.approx(1.0) and s["ari_rule"] == pytest.approx(0.0)
    assert s["found_lm"] == [True, False] and s["recall_lm"] == 0.5 and s["record_acc_lm"] == pytest.approx(2 / 3)
    assert s["record_acc_rule"] == pytest.approx(1 / 3)


def test_truth_class_flags_and_the_same_change_target_rule(tmp_path: Path) -> None:
    """Content-free truth classes (the LID-2 semantic strata): `attainable` (some candidate option is a fault site of
    the failure's own constituent), `answer_none`, `n_options`; `truth_yes` for same change. A same-change question
    whose target is no fault site has no true answer: unlabelled (`target_not_fault_site`), never scored."""
    truth = L.load_task_truth(write_composite(tmp_path, "gson-composed-c1", {
        "gson-fault-a": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus",)),
        "gson-fault-b": (TIMES_FIX, "times", ("com.x.FooTest#testTimes",))}))
    lab = lambda c: L.label_check(c, truth, {})  # noqa: E731
    hit = lab(fs_check("NONE", rule="Util.f", options=["Util.f", "Foo.plus", "Util.g"]))
    assert (hit["attainable"], hit["answer_none"], hit["n_options"], hit["correct"]) == (True, True, 3, False)
    # the other constituent's site among the options does not make this failure's question attainable
    miss = lab(fs_check("Util.f", rule="Util.f", options=["Util.f", "Foo.times"]))
    assert (miss["attainable"], miss["answer_none"], miss["n_options"], miss["correct"]) == (False, False, 2, False)
    assert lab(fs_check("NONE", rule="NONE", options=[]))["attainable"] is False
    single = L.load_task_truth(write_bundle(tmp_path, "gson-fault-s1", PLUS_FIX + TIMES_FIX))
    base = {"sub_call": 1, "oracle_kind": "locate_same_change", "semantic": True, "semantic_kind": "same_change", "linked": True}
    sc = lambda **kw: L.label_check({**base, **kw}, single, {})  # noqa: E731
    assert sc(target=f"Foo.plus@{SRC}:12", item=f"times@{SRC}:16", model_answer="no")["truth_yes"] is True
    assert sc(target=f"Foo.plus@{SRC}:12", item=f"name@{SRC}:22", model_answer="no")["truth_yes"] is False
    # the target (a rule_top input, Inner.name) needs no change: no true answer, whatever the candidate
    off = sc(target=f"Inner.name@{SRC}:22", item=f"times@{SRC}:16", model_answer="yes", rule_answer="no")
    assert off["correct"] is None and off["rule_correct"] is None and off["truth_yes"] is None
    assert off["reason"] == "target_not_fault_site"
    assert sc(target="", item=f"times@{SRC}:16", model_answer="yes")["reason"] == "unresolved_target"


def test_decomposition_credits_a_constituent_only_from_its_own_records(tmp_path: Path) -> None:
    """A record of constituent a whose LM site is constituent b's fault site credits nobody (b's recall comes only from
    b's own failing tests); `asked` marks the records the LM was asked about (reach); `listed` is per own record;
    Q1's counts are copied when the output has them."""
    truth = L.load_task_truth(write_composite(tmp_path, "gson-composed-c1", {
        "gson-fault-a": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus",)),
        "gson-fault-b": (TIMES_FIX, "times", ("com.x.FooTest#testTimes",))}))
    out = {"failures": [
        {"key": "test:com.x.FooTest#testPlus", "candidates": [{"site": "Foo.times", "pointer": None}],
         "rule_fault_site": {"frame": "Foo.times"}, "lm_fault_site": {"frame": "Foo.times", "lm_call": 0}},
        {"key": "test:com.x.FooTest#testTimes", "candidates": [{"site": "Util.f", "pointer": None}],
         "rule_fault_site": {"frame": "Util.f"}}],
        "defects": [], "rule_defects": [], "records_total": 3, "records_asked": 1, "omitted_failures": 1,
        "test_classes_total": 1, "test_classes_asked": 1}
    d = L.label_decomposition(out, truth)
    assert [r["lm_hits"] for r in d["records"]] == [[], []] and [r["rule_hits"] for r in d["records"]] == [[], []]
    assert [r["constituents"] for r in d["records"]] == [[0], [1]] and [r["asked"] for r in d["records"]] == [True, False]
    assert d["listed"] == [False, False]  # Foo.times is listed, but only for a record of the other constituent
    assert (d["records_total"], d["records_asked"], d["omitted_failures"]) == (3, 1, 1)
    s = PA.decomposition_summary(d)
    assert s["found_lm"] == [False, False] and s["recall_lm"] == 0.0 and s["found_rule"] == [False, False]
    assert s["reached"] == [True, False] and s["reach"] == 0.5 and s["omitted_failures"] == 1
    # an older label without the own-constituent list: the summary still credits only own records
    legacy = {"n_constituents": 2, "records": [{"constituent": 0, "lm_hits": [1], "rule_hits": [0]},
                                               {"constituent": 1, "lm_hits": [], "rule_hits": []}]}
    old = PA.decomposition_summary(legacy)
    assert old["found_lm"] == [False, False] and old["found_rule"] == [True, False] and old["reach"] is None
    L.assert_content_free([{"schema": L.LABEL_SCHEMA, "label": "decomposition", "source": "probe", "record": "r1",
                            "task_id": "t", **d}], {"record": {"r1"}, "task_id": {"t"}})


def test_labeller_refuses_an_output_in_a_git_work_tree_or_the_repository(tmp_path: Path) -> None:
    """Labels derive from hidden reference fixes: an output inside any git work tree (or the repository) is refused
    before any input is read, even when every row would be content-free."""
    import subprocess

    repo = tmp_path / "somerepo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    missing = tmp_path / "no-such-probe-dir"
    for out in (repo / "labels.jsonl", repo / "deep" / "er" / "labels.jsonl", L.REPO_ROOT / "work" / "labels.jsonl"):
        with pytest.raises(L.LabelRefused, match="private directory"):
            L.label(probe_dirs=[missing], task_roots=[], out=out)  # refused before the (missing) inputs are read
        assert not out.exists()
    with pytest.raises(FileNotFoundError):  # a private output gets as far as reading the inputs
        L.label(probe_dirs=[missing], task_roots=[], out=tmp_path / "private" / "labels.jsonl")


def test_labeller_accepts_a_persistent_private_directory_in_a_git_work_tree(tmp_path: Path) -> None:
    """Labels may persist in a git-ignored (committed rule), owner-only, untracked directory with no symlink on its
    path (nor a symlinked label file); any other output in a git work tree is refused as before. The runner-property
    check counts private records the same way."""
    if shutil.which("git") is None:
        pytest.skip("git missing")
    from tests.test_frozen_eval import persistent_private_cases

    repo, cases = persistent_private_cases(tmp_path)
    missing = tmp_path / "no-such-probe-dir"
    with pytest.raises(FileNotFoundError):  # accepted: it gets as far as reading the (missing) inputs
        L.label(probe_dirs=[missing], task_roots=[], out=cases["ok"] / "labels.jsonl")
    for name, out in cases.items():
        if name != "ok":
            with pytest.raises(L.LabelRefused, match="not a persistent private directory"):
                L.label(probe_dirs=[missing], task_roots=[], out=out / "labels.jsonl")
            assert not (out / "labels.jsonl").exists()
    cases["ok"].mkdir(parents=True)
    (cases["ok"] / "labels.jsonl").symlink_to(repo / "plain" / "labels.jsonl")
    with pytest.raises(L.LabelRefused, match="is a symlink"):
        L.label(probe_dirs=[missing], task_roots=[], out=cases["ok"] / "labels.jsonl")
    rows = [{"private_record": str(out / "units" / "r.json")} for out in cases.values()]
    assert A.runner_properties([], [], [], rows)["private_record_dirs_in_git"] == len(cases) - 1


# --------------------------------------------------------------------------------------------------
# End to end: private records -> content-free labels -> analysis; custody
# --------------------------------------------------------------------------------------------------


def _probe_dir(tmp_path: Path, rows: list[tuple[dict, dict]], name: str = "probe") -> Path:
    """Write probe_runs.jsonl (content-free rows) and each row's private record (`evoh.probe_private/v1`)."""
    d = tmp_path / name
    (d / "private").mkdir(parents=True)
    lines = []
    for i, (row, private) in enumerate(rows):
        p = d / "private" / f"u{i}.json"
        p.write_text(json.dumps({"schema": "evoh.probe_private/v1", "result": private}))
        reduced = [{k: c.get(k) for k in ("program_name", "sub_call", "oracle_kind", "oracle_passed", "passed", "linked",
                                          "input_chars", "locality", "semantic", "semantic_kind")}
                   for c in private.get("subcall_checks") or ()]
        lines.append(json.dumps({**row, "checks": reduced, "private_record": f"private/u{i}.json"}))
    (d / "probe_runs.jsonl").write_text("\n".join(lines) + "\n")
    return d


def _probe(task: str, *, split="DEV", panel=None, kind="single", constituents=(), purpose="reference", rep=0) -> dict:
    return {"schema": PA.PROBE_SCHEMA, "eval_id": "probe-a1", "purpose": purpose, "task_id": task, "group_id": f"g-{task}",
            "unit_key": f"{task}|hidden_log|triage_build_log|i0|bounded|r{rep}", "split": split, "panel": panel, "kind": kind,
            "constituents": list(constituents), "program": "triage_build_log", "locality": "bounded",
            "input_source": "hidden_log", "input_index": 0, "replicate": rep, "status": "completed",
            "subcalls_dispatched": 2, "subcalls_answered": 2}


def _triage_private(tests_and_answers: list[tuple[str, str, str]]) -> dict:
    checks, failures, lm_def, rule_def = [], [], {}, {}
    for i, (test, lm, rule) in enumerate(tests_and_answers):
        key = "test:" + test
        checks += [{"sub_call": i, "oracle_kind": "build_failure_category", "oracle_passed": True, "linked": True,
                    "item": key, "model_answer": "ASSERTION_FAILURE", "ground_truth": "ASSERTION_FAILURE", "input_chars": 500},
                   {"sub_call": i, "oracle_kind": "triage_fault_site", "oracle_passed": None, "linked": True, "semantic": True,
                    "semantic_kind": "fault_site", "item": key, "test_id": test, "model_answer": lm, "rule_answer": rule,
                    "input_chars": 500}]
        failures.append({"key": key, "listed_frames": [rule] if rule != "NONE" else [], "rule_fault_site": {"frame": rule},
                         "lm_fault_site": {"frame": lm}})
        lm_def.setdefault(lm if lm != "NONE" else key, []).append(key)
        rule_def.setdefault(rule if rule != "NONE" else key, []).append(key)
    return {"output": {"failures": failures, "defects": [{"id": f"D{i}", "records": v} for i, v in enumerate(lm_def.values())],
                       "rule_defects": [{"id": f"D{i}", "records": v} for i, v in enumerate(rule_def.values())]},
            "subcall_checks": checks}


def test_labeller_end_to_end_writes_content_free_labels_the_analysis_joins(tmp_path: Path) -> None:
    roots = tmp_path / "tasks"
    roots.mkdir()
    d1 = write_bundle(roots, "gson-fault-d1", PLUS_FIX)
    meta = json.loads((d1 / "task_meta.json").read_text())
    meta["validation_summary"]["target"].update(start_line=12, end_line=14)  # Foo.plus: 3 lines
    (d1 / "task_meta.json").write_text(json.dumps(meta))
    write_bundle(roots, "gson-fault-p1", PLUS_FIX, tests=("com.x.FooTest#testPlus",))
    write_bundle(roots, "gson-fault-p2", TIMES_FIX, target_method="times", tests=("com.x.FooTest#testTimes",))
    write_composite(roots, "gson-composed-pc", {"gson-fault-p1": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus",)),
                                                "gson-fault-p2": (TIMES_FIX, "times", ("com.x.FooTest#testTimes",))})
    rows = [(_probe("gson-fault-d1"), _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Util.f")])),
            (_probe("gson-fault-p1", split="PROSPECTIVE", panel="pilot", purpose="pilot"),
             _triage_private([("com.x.FooTest#testPlus", "Foo.times", "Foo.plus")])),
            (_probe("gson-composed-pc", split="PROSPECTIVE", panel="pilot", kind="composite2",
                    constituents=["gson-fault-p1", "gson-fault-p2"], purpose="pilot"),
             _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Foo.plus"), ("com.x.FooTest#testTimes", "Foo.times", "Util.g")]))]
    pdir = _probe_dir(tmp_path, rows)
    out = tmp_path / "labels.jsonl"
    res = L.label(probe_dirs=[pdir], task_roots=[roots], out=out)
    assert res["rows"] > 0 and res["skipped"] == {} and res["unresolved_hunks"] == 0
    text = out.read_text()
    for content in ("Foo.plus", "Foo.times", "FooTest", "testPlus", "ASSERTION", "Util"):
        assert content not in text, content
    labels = PA.load_labels([out])
    assert labels.meta[0]["confirmatory"] is False and len(labels.decompositions) == 3
    # the target method's length per task (the method-length stratum), None for a composite or when not recorded
    assert labels.tasks["gson-fault-d1"]["target_method_lines"] == 3 and labels.tasks["gson-composed-pc"]["target_method_lines"] is None
    assert labels.tasks["gson-fault-p1"]["target_method_lines"] is None
    by_task = {}
    for (src, rec, ci, cid), lab in labels.checks.items():
        by_task.setdefault(rec.split("|")[1], []).append((cid, lab["correct"], lab["rule_correct"], lab["constituent"]))
    assert sorted(by_task["gson-fault-d1"]) == [("0:triage_fault_site:0", True, False, 0)]
    assert sorted(by_task["gson-fault-p1"]) == [("0:triage_fault_site:0", False, True, 0)]
    comp = sorted(by_task["gson-composed-pc"])
    assert ("0:triage_fault_site:0", True, True, 0) in comp and ("1:triage_fault_site:0", True, False, 1) in comp
    assert ("1:build_failure_category:0", None, None, 1) in comp  # micro checks of composites: attribution only
    probe_rows = PA.load_probe_dirs([pdir])
    sub = PA.probe_subcall_rows(probe_rows, labels)
    d1 = [x for x in sub if x["task_id"] == "gson-fault-d1"]
    assert len(d1) == 2 and d1[0]["family"] == "mixed" and d1[0]["correct_semantic"] is True and d1[0]["correct_micro"] is True
    assert d1[1]["family"] == "unknown"  # 2 answered, one with checks: the other has no check
    dec = {r["task_id"]: r for r in PA.decomposition_rows(probe_rows, labels)}
    assert dec["gson-composed-pc"]["found_lm"] == [True, True] and dec["gson-composed-pc"]["ari_lm"] == pytest.approx(1.0)
    assert dec["gson-fault-p1"]["recall_lm"] == 0.0 and dec["gson-fault-p1"]["recall_rule"] == 1.0


def test_labeller_reads_natural_use_checks_from_the_sidecar_session(tmp_path: Path) -> None:
    roots = tmp_path / "tasks"
    roots.mkdir()
    write_bundle(roots, "gson-fault-d1", PLUS_FIX)
    run_dir = tmp_path / "run"
    (run_dir / "evoh" / "repos" / "r" / "sessions").mkdir(parents=True)
    full = _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Util.f")])["subcall_checks"]
    (run_dir / "evoh" / "repos" / "r" / "sessions" / "s.json").write_text(json.dumps({"program_calls": [{"subcall_checks": full}]}))
    reduced = [{k: c.get(k) for k in ("sub_call", "oracle_kind", "oracle_passed", "linked", "semantic", "semantic_kind")} for c in full]
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "runs.jsonl").write_text(json.dumps({"schema": LE.RUN_SCHEMA, "eval_id": "a3", "unit_key": "gson-fault-d1|h0p|0",
                                               "task_id": "gson-fault-d1", "split": "DEV", "arm": "h0p", "status": "completed",
                                               "full_pass": True, "purpose": "reference", "run_dir": str(run_dir),
                                               "program_calls": [{"program": "triage_build_log", "invoked_by": "hook:triage",
                                                                  "accepted": True, "subcalls_dispatched": 1,
                                                                  "subcalls_answered": 1, "subcall_checks": reduced}]}) + "\n")
    out = tmp_path / "labels.jsonl"
    L.label(eval_dirs=[ev], task_roots=[roots], out=out)
    labels = PA.load_labels([out])
    runs = LE.load_eval_dirs([ev])
    rows = LE.subcall_rows(runs, labels=labels.checks)
    assert len(rows) == 1 and rows[0]["family"] == "mixed" and rows[0]["correct_semantic"] is True
    assert rows[0]["rule_correct"] is False and rows[0]["invoked_by"] == "hook"
    assert LE.subcall_rows(runs)[0]["correct_semantic"] is None  # without labels a semantic check never counts


def test_labeller_custody_pilot_confirmatory_freeze_and_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    roots = tmp_path / "tasks"
    roots.mkdir()
    write_bundle(roots, "gson-fault-c1", PLUS_FIX)
    priv = _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Foo.plus")])
    for name, kw in (("conf-panel", dict(split="PROSPECTIVE", panel="confirmatory", purpose="pilot")),
                     ("holdout", dict(split="HOLDOUT", purpose="pilot")),
                     ("dev-composite", dict(kind="composite2", constituents=["a", "b"], purpose="reference")),
                     ("purpose-conf", dict(purpose="confirmatory"))):
        d = _probe_dir(tmp_path, [(_probe("gson-fault-c1", **kw), priv)], name=name)
        with pytest.raises(L.LabelRefused, match="opens only after the analysis freeze"):
            L.label(probe_dirs=[d], task_roots=[roots], out=tmp_path / f"{name}.jsonl")
        assert not (tmp_path / f"{name}.jsonl").exists()  # refused before anything is read or written
    conf = _probe_dir(tmp_path, [(_probe("gson-fault-c1", split="PROSPECTIVE", panel="confirmatory", purpose="confirmatory"), priv),
                                 (_probe("gson-fault-c1", purpose="reference", rep=1), priv)], name="conf")
    freeze = tmp_path / "freeze.json"
    with pytest.raises(L.LabelRefused, match="no freeze record"):
        L.label(probe_dirs=[conf], task_roots=[roots], out=tmp_path / "c.jsonl", confirmatory=True, freeze_path=freeze)
    freeze.write_text(json.dumps({"analysis_code_sha256": "0" * 64}))
    with pytest.raises(L.LabelRefused, match="differs from the frozen"):
        L.label(probe_dirs=[conf], task_roots=[roots], out=tmp_path / "c.jsonl", confirmatory=True, freeze_path=freeze)
    freeze.write_text(json.dumps({"analysis_code_sha256": A.analysis_code_sha256()}))
    res = L.label(probe_dirs=[conf], task_roots=[roots], out=tmp_path / "c.jsonl", confirmatory=True, freeze_path=freeze)
    assert res["skipped"] == {"purpose:reference": 1} and res["rows"] == 2
    meta = PA.load_labels([tmp_path / "c.jsonl"]).meta[0]
    assert meta["confirmatory"] is True and meta["labeller_sha256"] == A.analysis_code_sha256()
    # the validator refuses anything that is not an identifier of the inputs, a vocabulary word, a bool or an int
    known = {"record": {"r1"}, "task_id": {"gson-fault-c1"}, "eval_id": {None}}
    good = {"schema": L.LABEL_SCHEMA, "label": "check", "source": "probe", "record": "r1", "task_id": "gson-fault-c1",
            "check": "0:triage_fault_site:0", "correct": True, "rule_frame_correct": None, "constituent": 0, "reason": "labelled"}
    L.assert_content_free([good], known)
    for bad in ({**good, "record": "Foo.plus"}, {**good, "answer": "Foo.plus"}, {**good, "reason": "Foo.plus"},
                {**good, "check": "0:Foo.plus:0"}, {**good, "correct": "yes"},
                {**good, "label": "decomposition", "records": [{"constituent": "Foo"}]}):
        with pytest.raises(L.LabelRefused):
            L.assert_content_free([bad], known)
    # a private record whose checks do not line up with the content-free row is skipped, never guessed
    mism = _probe_dir(tmp_path, [(_probe("gson-fault-c1"), priv)], name="mism")
    rows = (mism / "probe_runs.jsonl").read_text().splitlines()
    r0 = json.loads(rows[0])
    r0["checks"] = r0["checks"][:1]
    (mism / "probe_runs.jsonl").write_text(json.dumps(r0) + "\n")
    assert L.label(probe_dirs=[mism], task_roots=[roots], out=tmp_path / "m.jsonl")["skipped"] == {"check_mismatch": 1}
