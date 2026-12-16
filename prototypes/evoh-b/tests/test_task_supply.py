"""Task supply (full-p-plan §4.2): reverse-applied fixes, log/profiling templates, fault injection.

Zero spend: model calls are scripted or dry-run only. Everything except the last test uses
synthetic git repositories or a Gson HEAD export without Maven. The last test
(`test_real_gson_raf_validation_bundle_and_hidden_eval`, ~2 min) validates one real RAF task
offline and runs the unchanged hidden evaluator on it; set `EVOH_SKIP_SLOW=1` to skip it.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

from core.config import ModelRef
from core.ledger import SpendCapReached
from core.mining import MinedCommit, mine_git_candidates
from core.records import SignalStatus, SplitKind
from core.signals import MavenRun, SurefireReport
import core.supply_common as sc
from core.supply_common import (
    count_test_methods,
    export_tree,
    git_apply,
    java_methods,
    load_used_task_commits,
    mask_java,
    remove_java_methods,
    tree_fingerprint,
    validate_states,
    worktree_patch,
    write_bundle,
)
from core import fault_inject as fi
from core import logprof_tasks as lp
from core import raf_tasks as raf
from core.task_screen import screen_task
from core.tasks import PreparedJavaTask

GSON_REPO = Path(__file__).resolve().parents[3] / "references" / "projects" / "gson"
LOGPROF_TEMPLATES = Path(__file__).resolve().parents[1] / "supply_data" / "gson" / "logprof_templates"  # Gson supply data


# ── synthetic repositories ────────────────────────────────────────────────────

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _commit(repo: Path, files: dict[str, str | None], msg: str, date: str) -> str:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg],
        check=True, capture_output=True, env=env,
    )
    return _git(repo, "rev-parse", "HEAD").strip()


MAIN = "mod/src/main/java/p/Calc.java"
TEST = "mod/src/test/java/p/CalcTest.java"
NEW_TEST = "mod/src/test/java/p/CalcEdgeTest.java"

CALC_V1 = """package p;

public final class Calc {
  public static int clamp(int v, int lo, int hi) {
    if (v < lo) {
      return lo;
    }
    return v;
  }

  public static int twice(int v) {
    return v * 2;
  }
}
"""
CALC_V2 = CALC_V1.replace("    return v;\n  }\n\n  public static int twice", "    if (v > hi) {\n      return hi;\n    }\n    return v;\n  }\n\n  public static int twice")
CALC_V3 = CALC_V2.replace("    return v * 2;", "    return v + v;  // later refactor")
TEST_V1 = """package p;

import org.junit.Test;

public class CalcTest {
  @Test
  public void testLow() {
    assert Calc.clamp(-1, 0, 5) == 0;
  }
}
"""
TEST_V2 = TEST_V1.replace("    assert Calc.clamp(-1, 0, 5) == 0;\n  }\n", "    assert Calc.clamp(-1, 0, 5) == 0;\n  }\n\n  @Test\n  public void testHigh() {\n    assert Calc.clamp(9, 0, 5) == 5;\n  }\n")
EDGE = """package p;

import org.junit.Test;

public class CalcEdgeTest {
  @Test
  public void testEqualBounds() {
    assert Calc.clamp(3, 2, 2) == 2;
  }
}
"""


@pytest.fixture()
def calc_repo(tmp_path: Path) -> SimpleNamespace:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    base = _commit(repo, {MAIN: CALC_V1, TEST: TEST_V1}, "initial", "2023-02-01T10:00:00+00:00")
    fix = _commit(repo, {MAIN: CALC_V2, TEST: TEST_V2, NEW_TEST: EDGE}, "Fix clamp ignoring the upper bound (#12)", "2023-03-01T10:00:00+00:00")
    later = _commit(repo, {MAIN: CALC_V3, NEW_TEST: EDGE + "// later\n"}, "Refactor twice", "2023-04-01T10:00:00+00:00")
    return SimpleNamespace(repo=repo, base=base, fix=fix, later=later)


def _mined_fix(ns: SimpleNamespace) -> MinedCommit:
    mined = mine_git_candidates(ns.repo, "calc", since="2023-01-01", max_commits=10, min_diff_lines=1)
    return next(c for c in mined if c.commit_sha == ns.fix)


# ── Java source surgery ───────────────────────────────────────────────────────

JAVA_SRC = '''package p;

/** Class doc with { brace. */
public class FooTest {
  private static final String S = "not a method() { here";
  private static final char C = '{';

  /** Javadoc of first. */
  @Test
  public void testFirst() {
    String t = "}";
    assertThat(t).isEqualTo("}");
  }

  @Test(expected = IllegalStateException.class)
  @SuppressWarnings("unused")
  public void testSecond() throws Exception {
    // a { comment
    run(new Runnable() {
      @Override
      public void run() {}
    });
  }

  private static void helper(int a) {}

  private static void helper(String a) {}

  @Test
  public void testThird() {}
}
'''


def test_mask_and_method_discovery_ignore_strings_comments_and_nested_members() -> None:
    masked = mask_java(JAVA_SRC)
    assert len(masked) == len(JAVA_SRC) and masked.count("\n") == JAVA_SRC.count("\n")
    assert "not a method" not in masked and "a { comment" not in masked
    names = [m.name for m in java_methods(JAVA_SRC)]
    assert names == ["testFirst", "testSecond", "helper", "helper", "testThird"]  # anonymous `run` is depth 2
    first = java_methods(JAVA_SRC)[0]
    assert "Test" in first.annotations and first.text(JAVA_SRC).lstrip().startswith("/** Javadoc of first. */")
    assert count_test_methods(JAVA_SRC) == 3


def test_remove_java_methods_keeps_the_rest_and_reports_overloads() -> None:
    out, removed, problems = remove_java_methods(JAVA_SRC, ["testSecond", "helper", "missing"])
    assert removed == ["testSecond"]
    assert problems == ["helper: overloaded", "missing: not found"]
    assert "testSecond" not in out and "IllegalStateException" not in out and "a { comment" not in out
    assert "testFirst" in out and "testThird" in out and "Javadoc of first" in out
    assert mask_java(out).count("{") == mask_java(out).count("}")
    assert count_test_methods(out) == 2


# ── reverse-applied fixes on synthetic repositories ───────────────────────────

def test_raf_states_strict_revert_reference_patch_and_exactness(calc_repo: SimpleNamespace, tmp_path: Path) -> None:
    commit = _mined_fix(calc_repo)
    assert commit.main_files == (MAIN,) and set(commit.test_files) == {TEST, NEW_TEST}
    head = tmp_path / "head"
    export_tree(calc_repo.repo, calc_repo.later, head)
    states = raf.prepare_raf_states(calc_repo.repo, head, tree_fingerprint(head), commit, tmp_path / "w")
    # The later edit of the created test file blocks strict `apply -R`; the merge revert deletes it.
    assert states.ok and states.revert_mode == "merge_revert", states
    assert any(n.startswith("created_file_changed_since_fix:") for n in states.revert_notes)
    start, solution = states.start_tree, states.solution_tree
    assert start is not None and solution is not None
    calc = (start / MAIN).read_text()
    assert "v > hi" not in calc and "v + v" in calc  # fix reverted, later refactor kept
    assert "testHigh" not in (start / TEST).read_text() and not (start / NEW_TEST).exists()
    assert (solution / MAIN).read_text() == CALC_V3 and "testHigh" not in (solution / TEST).read_text()
    # Reference patch: forward `a/` -> `b/`, adds the commit's tests as they are at HEAD.
    assert states.reference_patch.startswith(f"diff --git a/{NEW_TEST} b/{NEW_TEST}") or f"diff --git a/{TEST} b/{TEST}" in states.reference_patch
    assert "+  public void testHigh()" in states.reference_patch and "+// later" in states.reference_patch
    assert "new file mode" in states.reference_patch
    assert f"--- a/{MAIN}" in states.fix_patch and "+    if (v > hi) {" in states.fix_patch
    # start + fix + tests == HEAD (checked inside prepare as well)
    check = sc.clone_tree(start, tmp_path / "check")
    assert git_apply(check, states.fix_patch)[0] and git_apply(check, states.reference_patch)[0]
    assert tree_fingerprint(check) == tree_fingerprint(head)
    # Single `base` commit, no fix SHA visible in the start tree's history.
    assert _git(start, "log", "--format=%s").split() == ["base"]


def test_raf_strict_policy_rejects_and_conflicts_resolve_toward_parent(calc_repo: SimpleNamespace, tmp_path: Path) -> None:
    commit = _mined_fix(calc_repo)
    head = tmp_path / "head"
    export_tree(calc_repo.repo, calc_repo.later, head)
    fp = tree_fingerprint(head)
    strict = raf.prepare_raf_states(calc_repo.repo, head, fp, commit, tmp_path / "s", revert_policy="strict")
    assert not strict.ok and strict.reason == "test_reverse_apply_failed"

    # A later commit that rewrites the fixed lines conflicts with a clean revert.
    later2 = _commit(calc_repo.repo, {MAIN: CALC_V3.replace("    if (v > hi) {\n      return hi;\n    }", "    if (v >= hi) {\n      return hi;\n    }")}, "tweak", "2023-05-01T10:00:00+00:00")
    head2 = tmp_path / "head2"
    export_tree(calc_repo.repo, later2, head2)
    merge_only = raf.prepare_raf_states(calc_repo.repo, head2, tree_fingerprint(head2), commit, tmp_path / "m", revert_policy="merge")
    assert not merge_only.ok and merge_only.reason == "prod_reverse_apply_failed" and "conflict" in merge_only.detail
    theirs = raf.prepare_raf_states(calc_repo.repo, head2, tree_fingerprint(head2), commit, tmp_path / "t", revert_policy="merge_theirs")
    assert theirs.ok and theirs.revert_mode == "merge_revert_theirs"
    assert any(n.startswith(f"conflicts_resolved_to_parent:{MAIN}") for n in theirs.revert_notes)
    assert "v >= hi" not in (theirs.start_tree / MAIN).read_text()
    assert "+    if (v >= hi) {" in theirs.fix_patch  # the later edit inside the region is part of the fix


def test_raf_isolates_changed_pre_existing_test_methods(tmp_path: Path) -> None:
    start, head = tmp_path / "start", tmp_path / "head"
    rel = "mod/src/test/java/p/BTest.java"
    old = TEST_V1.replace("CalcTest", "BTest") + ""
    new = old.replace("Calc.clamp(-1, 0, 5) == 0", "Calc.clamp(-1, 0, 5) == 1")
    for root, text in ((start, old), (head, new)):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text(text)
    # The only @Test method changed: the whole class goes (no runnable method would be left).
    assert raf.isolate_changed_test_methods(start, head, [rel]) == [f"isolated_test_class:{rel}"]
    assert not (start / rel).exists()
    two = TEST_V2.replace("CalcTest", "BTest")
    (start / rel).write_text(two)
    (head / rel).write_text(two.replace("Calc.clamp(9, 0, 5) == 5", "Calc.clamp(9, 0, 5) == 4"))
    assert raf.isolate_changed_test_methods(start, head, [rel]) == [f"isolated_test_method:{rel}#testHigh"]
    kept = (start / rel).read_text()
    assert "testHigh" not in kept and "testLow" in kept


def test_used_task_exclusion_by_sha_and_patch_id_from_dir_and_tarballs(calc_repo: SimpleNamespace, tmp_path: Path) -> None:
    reg_dir = tmp_path / "pilot" / "tasks"
    reg_dir.mkdir(parents=True)
    (reg_dir / "registry.jsonl").write_text(json.dumps({"task_id": "calc-x", "commit_sha": calc_repo.fix}) + "\n")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        data = json.dumps({"task_id": "calc-y", "commit_sha": "f" * 40}).encode()
        info = tarfile.TarInfo("tasks/registry.jsonl")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    (tmp_path / "pilot" / "tasks.tar.bz2").write_bytes(buf.getvalue())
    used = load_used_task_commits([reg_dir, tmp_path / "pilot" / "tasks.tar.bz2"])
    assert used == {calc_repo.fix: "calc-x", "f" * 40: "calc-y"}
    # The committed archives are zstd (`tasks.tar.zst`).
    raw = subprocess.run(["bzip2", "-dc"], input=buf.getvalue(), capture_output=True, check=True).stdout
    zst = subprocess.run(["zstd", "-19", "--long=27", "-q", "-c"], input=raw, capture_output=True, check=True).stdout
    (tmp_path / "pilot" / "tasks.tar.zst").write_bytes(zst)
    assert load_used_task_commits([reg_dir, tmp_path / "pilot" / "tasks.tar.zst"]) == used

    # A cherry-pick of the used fix onto another branch has the same patch-id and is excluded too.
    _git(calc_repo.repo, "checkout", "-q", "-b", "other", calc_repo.base)
    subprocess.run(["git", "-C", str(calc_repo.repo), "-c", "user.name=t", "-c", "user.email=t@t", "cherry-pick", calc_repo.fix],
                   check=True, capture_output=True, env={**os.environ, "GIT_COMMITTER_DATE": "2023-06-01T00:00:00+00:00"})
    kept, excluded = raf.select_raf_candidates(calc_repo.repo, "calc", since="2023-01-01", used=used)
    reasons = {e["reason"] for e in excluded}
    assert reasons == {"same_patch_id_as_used_task"} and not any(c.subject.startswith("Fix clamp") for c in kept)


# ── validation gates with scripted Maven runs ─────────────────────────────────

def _report(failing: dict[str, str], passing: list[str]) -> SurefireReport:
    ids = frozenset(list(failing) + passing)
    return SurefireReport(
        test_ids=ids, failing=frozenset(failing),
        details={t: {"kind": "failure", "type": typ, "message": "boom", "trace": f"{typ}: boom"} for t, typ in failing.items()},
    )


def test_validate_states_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = tmp_path / "tree"
    (tree / "m").mkdir(parents=True)
    (tree / "m" / "A.txt").write_text("a\n")
    sc.rebase_tree(tree)
    probe = sc.clone_tree(tree, tmp_path / "probe")
    (probe / "m" / "T.txt").write_text("t\n")
    patch = worktree_patch(probe, ["m/T.txt"])
    cls = "p.HiddenT"
    outcomes: list[MavenRun] = []

    def fake_run(ws, settings, goals, **kw):  # noqa: ANN001
        assert (Path(ws) / "m" / "T.txt").is_file()  # the hidden patch was applied to the copy
        return outcomes.pop(0)

    monkeypatch.setattr(sc, "run_maven", fake_run)
    fail = MavenRun((), 0, False, 1.0, "", _report({f"{cls}#a": "java.lang.AssertionError"}, [f"{cls}#b"]))
    ok = MavenRun((), 0, False, 1.0, "", _report({}, [f"{cls}#a", f"{cls}#b"]))
    kw = dict(reference_classes=(cls,), reference_files=("m/T.txt",), settings=None, flake_reruns=2)

    outcomes[:] = [fail, fail, ok, ok]
    v = validate_states(tree, tree, patch, **kw)
    assert v.ok and v.parent_failure_kind == "tests" and v.hidden_failing == (f"{cls}#a",)
    assert v.hidden_methods == ("a", "b") and v.start_failure_types == {f"{cls}#a": "java.lang.AssertionError"}

    outcomes[:] = [fail, ok]
    v = validate_states(tree, tree, patch, **kw)
    assert not v.ok and v.reason == "parent_did_not_fail"

    outcomes[:] = [fail, fail, ok, fail]
    v = validate_states(tree, tree, patch, **kw)
    assert not v.ok and v.reason == "commit_did_not_consistently_pass" and v.detail == "reference_tests_failed"

    v = validate_states(tree, tree, "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-no\n+yes\n", **kw)
    assert not v.ok and v.reason == "ref_patch_apply_failed"


def test_write_bundle_is_a_loadable_screenable_task(tmp_path: Path) -> None:
    start = tmp_path / "start"
    (start / "mod" / "src" / "main" / "java" / "p").mkdir(parents=True)
    (start / "mod" / "src" / "main" / "java" / "p" / "A.java").write_text("package p; class A { int f() { return 1; } }\n")
    sc.rebase_tree(start)
    patch = "diff --git a/mod/src/test/java/p/ATest.java b/mod/src/test/java/p/ATest.java\nnew file mode 100644\n--- /dev/null\n+++ b/mod/src/test/java/p/ATest.java\n@@ -0,0 +1 @@\n+class ATest { void t() { assertThat(new A().f()).isEqualTo(2); } }\n"
    task = write_bundle(
        out_root=tmp_path / "out", task_id="gson-x-1", repository="gson", commit_sha="a" * 40, parent_sha="b" * 40,
        timestamp="2026-01-01T00:00:00Z", start_tree=start, reference_patch=patch,
        reference_test_files=("mod/src/test/java/p/ATest.java",), reference_test_classes=("p.ATest",),
        main_files=("mod/src/main/java/p/A.java",), maven_module="mod", brief_easy="easy", brief_hard="hard",
        parent_failure_excerpt="", validation_summary={"validated": True, "source": "raf", "parent_failure_kind": "tests", "hidden_failing_tests": ["p.ATest#t"]},
        hidden_extra={"reference_fix.patch": "fix"},
    )
    loaded = PreparedJavaTask.load(task.bundle_dir)
    assert loaded == task and loaded.validation_summary["source"] == "raf"
    assert (task.hidden_dir / "reference_fix.patch").read_text() == "fix"
    assert _git(task.workspace_dir, "log", "--format=%s").split() == ["base"]
    assert screen_task(loaded).eligible


# ── log/profiling templates ───────────────────────────────────────────────────

def test_logprof_templates_are_complete_and_briefs_do_not_leak() -> None:
    templates = lp.load_templates(LOGPROF_TEMPLATES, repository="gson", module="gson")
    assert all(t.task_id == f"gson-logprof-{t.key}" for t in templates)
    with pytest.raises(ValueError, match="outside Maven module"):
        lp.load_templates(LOGPROF_TEMPLATES, repository="gson", module="other")
    assert 8 <= len(templates) <= 12
    kinds = {t.kind for t in templates}
    assert kinds == {"slowdown", "profile_guided", "buried_log"}
    assert {t.variant for t in templates if t.kind == "buried_log"} == {"application_log", "cascading_surefire"}
    ids = set()
    for t in templates:
        ids.add(t.task_id)
        src = t.read("HiddenTest.java")
        pkg = t.hidden_test_class.rsplit(".", 1)[0]
        assert f"package {pkg};" in src and f"class {t.hidden_test_class.rsplit('.', 1)[1]} " in src
        assert t.hidden_test_path.endswith(t.hidden_test_class.replace(".", "/") + ".java")
        if t.timing_bound_s:
            assert f"timeout = {int(t.timing_bound_s * 1000):_}" in src
        easy, hard = lp.render_briefs(t, "gson")
        assert "Repository: `gson`" in hard and "Repository: `gson`" in easy
        simple = t.hidden_test_class.rsplit(".", 1)[1]
        for brief in (easy, hard):
            assert simple not in brief and "## Environment" in brief and "HiddenTest" not in brief
        assert not any(f in hard for f in t.main_files) and all(f in easy for f in t.main_files)
        if t.workload:
            assert (t.directory / "Workload.java").is_file()
            for run in t.workload["runs"]:
                for key in ("stdout", "jfr"):
                    if run.get(key):
                        assert run[key] in hard  # every artifact is pointed to by the brief
        if t.maven_log:
            assert t.maven_log["log"] in hard
        assert len(t.synthetic_sha) == 40
    assert len(ids) == len(templates)


def test_moved_logprof_templates_reproduce_the_recorded_bundles() -> None:
    """The templates live in `supply_data/gson/` (Gson supply data, outside `core/`); the recorded DEV bundles they
    produced keep their template hash and both briefs byte for byte. Routing is checked before a bundle is read."""
    from core.p_assign import resolve_task_splits

    root = Path(__file__).resolve().parents[3] / "work" / "evoh-p-track" / "tasks"
    assert not (Path(lp.__file__).resolve().parent / "logprof_templates").exists()
    templates = lp.load_templates(LOGPROF_TEMPLATES, repository="gson", module="gson", include_disabled=True)
    present = [t for t in templates if (root / t.task_id).is_dir()]
    if not present:
        pytest.skip("recorded P-track task bundles not extracted")
    splits = resolve_task_splits([t.task_id for t in present], learning_arm=False, strict_unknown=False)
    dev = [t for t in present if splits[t.task_id].split == SplitKind.DEV]
    assert len(dev) >= 8
    runtime = "Java 21 (JDK 21) and Apache Maven 3.9"  # `mining.describe_toolchain` of the pinned toolchain
    for t in dev:
        meta = json.loads((root / t.task_id / "task_meta.json").read_text(encoding="utf-8"))
        assert meta["validation_summary"]["template_sha256"] == t.content_hash, t.key
        easy, hard = lp.render_briefs(t, "gson", runtime=runtime)
        assert (root / t.task_id / "brief_hard.md").read_text(encoding="utf-8") == hard, t.key
        assert (root / t.task_id / "brief_easy.md").read_text(encoding="utf-8") == easy, t.key


@pytest.mark.skipif(not (GSON_REPO / ".git").exists(), reason="pinned gson repo missing")
def test_logprof_injections_apply_to_pinned_head_and_touch_only_main_files(tmp_path: Path) -> None:
    head = tmp_path / "head"
    export_tree(GSON_REPO, sc.resolve_sha(GSON_REPO), head)
    for t in lp.load_templates(LOGPROF_TEMPLATES, repository="gson", module="gson"):
        patch = t.read("inject.patch")
        ok, err = git_apply(head, patch, check_only=True)
        assert ok, (t.key, err)
        touched = set(re.findall(r"^\+\+\+ b/(\S+)", patch, re.M))
        assert touched == set(t.main_files), t.key
        assert not (head / t.hidden_test_path).exists()  # hidden test is new


def test_logprof_timing_gate_and_sanitizer() -> None:
    t = SimpleNamespace(timing_bound_s=10)
    tid = "p.T#slow"
    v = SimpleNamespace(
        start_failure_types={tid: "org.junit.runners.model.TestTimedOutException", "p.T#x": "java.lang.AssertionError"},
        reference_testcase_times=({tid: 0.3}, {tid: 0.5}, {tid: 0.4}),
    )
    ok, why, info = lp._timing_gate(t, v)
    assert ok and info["margin"] == 20.0 and info["timed_out_on_start"] == [tid]
    v.reference_testcase_times = ({tid: 0.3}, {tid: 1.5})
    ok, why, _ = lp._timing_gate(t, v)
    assert not ok and "margin" in why
    v.start_failure_types = {tid: "java.lang.AssertionError"}
    assert not lp._timing_gate(t, v)[0]
    text = "[INFO] /tmp/evoh-x/ci/gson/target and /home/u/m2 and /tmp/evoh-x/ci/gson2"
    assert lp.sanitize_text(text, [("/tmp/evoh-x/ci/gson", "/builds/gson"), ("/home/u", "/home/ci")]) == (
        "[INFO] /builds/gson/target and /home/ci/m2 and /builds/gson2"
    )
    xml = '<testsuite hostname="box" name="T">\n  <properties>\n    <property name="user.name" value="paul"/>\n  </properties>\n<testcase/></testsuite>'
    cleaned = lp._HOSTNAME_RE.sub("", lp._PROPERTIES_RE.sub("", xml))
    assert "paul" not in cleaned and "hostname" not in cleaned and "<testcase/>" in cleaned


# ── fault injection (scripted only) ───────────────────────────────────────────

FI_MAIN = "gson/src/main/java/com/google/gson/Calc.java"
FI_TEST = "gson/src/test/java/com/google/gson/CalcTest.java"
FI_SOURCE = """package com.google.gson;

public final class Calc {
  public static int clamp(int v, int lo, int hi) {
    if (v < lo) {
      return lo;
    }
    if (v > hi) {
      return hi;
    }
    return v;
  }

  public static int sum(int[] values) {
    int total = 0;
    for (int i = 0; i < values.length; i++) {
      total += values[i];
    }
    return total;
  }
}
"""
FI_TESTS = """package com.google.gson;

import org.junit.Test;

public class CalcTest {
  @Test
  public void testClamp() {}

  @Test
  public void testSum() {}

  @Test
  public void testOther() {}
}
"""


@pytest.fixture()
def fi_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    for rel, text in ((FI_MAIN, FI_SOURCE), (FI_TEST, FI_TESTS), ("gson/src/main/java/com/google/gson/annotations/Ann.java", FI_SOURCE)):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text)
    sc.rebase_tree(tree)
    return tree


def _bug_reply(target: fi.TargetMethod, old: str = "    for (int i = 0; i < values.length; i++) {", new: str = "    for (int i = 1; i < values.length; i++) {") -> str:
    return (
        "DESCRIPTION: skips the first element\n```diff\n"
        f"--- a/{target.file}\n+++ b/{target.file}\n@@ -14,4 +14,4 @@\n   public static int sum(int[] values) {{\n     int total = 0;\n-{old}\n+{new}\n       total += values[i];\n```\n"
    )


def test_fault_targets_prompt_and_reply_parsing(fi_tree: Path) -> None:
    targets = fi.select_target_methods(fi_tree, module="gson", limit=10, min_lines=3)
    assert [t.method for t in sorted(targets, key=lambda t: t.start_line)] == ["clamp", "sum"]  # annotations package excluded
    assert targets == fi.select_target_methods(fi_tree, module="gson", limit=10, min_lines=3)
    sum_t = next(t for t in targets if t.method == "sum")
    assert (sum_t.start_line, sum_t.end_line, sum_t.class_name) == (14, 20, "com.google.gson.Calc")
    system, user = fi.build_fault_prompt(sum_t, FI_SOURCE, library_name="Calc")
    assert system == [fi.fault_system("Calc")] and "lines 14-20" in user and "   15      int total = 0;" in user
    assert "on the Calc Java library" in system[0]

    parsed = fi.parse_fault_reply(_bug_reply(sum_t), sum_t)
    assert parsed.ok and parsed.description == "skips the first element"
    ok, err = git_apply(fi_tree, parsed.diff, check_only=True)
    assert ok, err
    other = _bug_reply(sum_t).replace(f"a/{FI_MAIN}", "a/gson/src/main/java/com/google/gson/Other.java")
    assert "touches_other_files" in fi.parse_fault_reply(other, sum_t).problems[0]
    hinted = _bug_reply(sum_t, new="    for (int i = 1; i < values.length; i++) { // BUG")
    assert "adds_comment_or_hint" in fi.parse_fault_reply(hinted, sum_t).problems
    clamp_t = next(t for t in targets if t.method == "clamp")
    assert any(p.startswith("change_outside_method") for p in fi.parse_fault_reply(_bug_reply(sum_t), clamp_t).problems)
    assert fi.parse_fault_reply("no diff here", sum_t).problems == ("no_diff_block",)


def test_fault_generators_spend_cap_and_family_rule(tmp_path: Path) -> None:
    fi.check_cross_family(ModelRef.parse(fi.default_fault_model()), ModelRef.parse(fi.default_executor_model()))
    with pytest.raises(ValueError, match="shares family"):
        fi.check_cross_family(ModelRef.parse("github-copilot/gpt-6.1-sol#high"), ModelRef.parse(fi.default_executor_model()))
    target = fi.TargetMethod("f.java", "p.F", "m", "m()", 1, 9)

    class FakeClient:
        def __init__(self, costs: list[float | None]) -> None:
            self.costs = costs
            self.calls: list[dict] = []

        def generate_exact(self, **kw):  # noqa: ANN003
            self.calls.append(kw)
            return SimpleNamespace(text="reply", model=kw["model"].canonical, cost=self.costs.pop(0), replayed=False, latency_s=0.1)

    client = FakeClient([0.03, None, 0.01])
    gen = fi.GatewayFaultGenerator(client, max_spend_usd=0.1, assumed_cost_per_call_usd=0.04)
    assert gen.generate(target, ["s"], "u").cost_usd == 0.03
    assert gen.generate(target, ["s"], "u").cost_usd == 0.04  # unreported cost is charged as assumed
    assert client.calls[0]["role"] == fi.FAULT_ROLE and client.calls[0]["messages"] == [{"role": "user", "text": "u"}]
    with pytest.raises(SpendCapReached):
        gen.generate(target, ["s"], "u")  # 0.07 spent + 0.04 assumed > 0.10
    assert gen.calls == 2 and round(gen.spent_usd, 4) == 0.07 and len(client.calls) == 2
    with pytest.raises(ValueError):
        fi.GatewayFaultGenerator(client, max_spend_usd=0)

    dry = fi.DryRunFaultGenerator(tmp_path / "prompts")
    assert dry.generate(target, ["s"], "u").text == ""
    prompt = json.loads((tmp_path / "prompts" / "001.json").read_text())
    assert prompt["role"] == fi.FAULT_ROLE and prompt["model"] == fi.default_fault_model()  # the configured reviewer role
    scripted = fi.ScriptedFaultGenerator(lambda t, u: "x")
    assert scripted.generate(target, [], "u").replayed and scripted.calls == [target.target_id]


def test_fault_test_removal_levels(fi_tree: Path) -> None:
    plan, why = fi.plan_test_removal(fi_tree, ["com.google.gson.CalcTest#testSum"], module="gson")
    assert plan is not None and plan.classes["com.google.gson.CalcTest"]["level"] == "method"
    tree = sc.clone_tree(fi_tree, fi_tree.parent / "t1")
    fi.apply_test_removal(tree, plan)
    src = (tree / FI_TEST).read_text()
    assert "testSum" not in src and count_test_methods(src) == 2
    all_three = [f"com.google.gson.CalcTest#{m}" for m in ("testClamp", "testSum", "testOther")]
    plan, _ = fi.plan_test_removal(fi_tree, all_three, module="gson")
    assert plan.classes["com.google.gson.CalcTest"] == {"file": FI_TEST, "level": "class", "methods": sorted(m.split("#")[1] for m in all_three), "reason": "no_test_left"}
    plan, _ = fi.plan_test_removal(fi_tree, ["com.google.gson.CalcTest$Inner#testX"], module="gson")
    assert plan.classes["com.google.gson.CalcTest"]["level"] == "class"
    plan, why = fi.plan_test_removal(fi_tree, ["com.google.gson.Missing#t"], module="gson")
    assert plan is None and "not found" in why


def test_fault_run_scripted_and_dry_run_without_evaluation(fi_tree: Path, tmp_path: Path) -> None:
    repo = tmp_path / "frepo"
    sc.clone_tree(fi_tree, repo)  # a git repo whose HEAD holds the synthetic tree
    sum_t = next(t for t in fi.select_target_methods(fi_tree, module="gson", limit=10, min_lines=3) if t.method == "sum")
    scripted = fi.ScriptedFaultGenerator(lambda t, u: _bug_reply(t) if t.method == "sum" else "")
    src = dict(repository="calc", module="gson", library_name="Calc")
    res = fi.run_fault_injection(scripted, repo, out_root=tmp_path / "out", supply_dir=tmp_path / "sup", targets=[sum_t], evaluate=False,
                                 **src)
    assert res["generated"] == 1 and res["generator_family"] == "moonshot" and res["executor_family"] == "openai"
    assert res["spent_usd"] == 0.0 and scripted.calls == [sum_t.target_id]
    dry = fi.DryRunFaultGenerator(tmp_path / "prompts")
    res = fi.run_fault_injection(dry, repo, out_root=tmp_path / "out", supply_dir=tmp_path / "sup", limit=5, evaluate=False, **src)
    assert res["no_reply"] == res["targets"] == 2 and len(list((tmp_path / "prompts").glob("*.json"))) == 2
    assert all("on the Calc Java library" in json.loads(p.read_text())["system"][0] for p in (tmp_path / "prompts").glob("*.json"))

    class Capped:
        model = ModelRef.parse(fi.default_fault_model())
        spent_usd = 1.0

        def generate(self, *a):  # noqa: ANN002
            raise SpendCapReached("cap")

    res = fi.run_fault_injection(Capped(), repo, out_root=tmp_path / "out", supply_dir=tmp_path / "sup", limit=5, evaluate=False, **src)
    assert res["stopped"] == "cap" and res["generated"] == 0


def test_raf_summary_counts() -> None:
    rows = [
        {"outcome": "validated", "stage": "validated", "revert_mode": "apply_r"},
        {"outcome": "rejected", "stage": "validation", "reason": "parent_did_not_fail", "detail": "did_not_fail", "revert_mode": "merge_revert"},
        {"outcome": "rejected", "stage": "reverse_apply", "reason": "prod_reverse_apply_failed", "detail": "x"},
    ]
    s = raf.summarize_raf_rows(rows, excluded=[{"reason": "used_live_task"}], mined_total=4)
    assert s["reverse_apply_ok"] == 2 and s["validated"] == 1 and s["excluded"] == 1
    assert s["rejected_by_reason"] == {"reverse_apply:prod_reverse_apply_failed": 1, "validation:parent_did_not_fail:did_not_fail": 1}
    assert s["reverse_apply_ok_by_mode"] == {"apply_r": 1, "merge_revert": 1} and s["validated_by_mode"] == {"apply_r": 1}


# ── real Gson (slow) ──────────────────────────────────────────────────────────

def test_real_gson_raf_validation_bundle_and_hidden_eval(tmp_path: Path) -> None:
    """Slow (~2 min): RAF task for 72537db9a6 on pinned HEAD, validated once; hidden eval unchanged."""
    if os.environ.get("EVOH_SKIP_SLOW"):
        pytest.skip("EVOH_SKIP_SLOW set")
    if not (GSON_REPO / ".git").exists():
        pytest.skip("pinned gson repo missing")
    from core.tasks import discover_java_toolchain, evaluate_hidden_reference_tests

    try:
        tc = discover_java_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    if not tc.m2_repo.is_dir():
        pytest.skip("answer-free Maven repository missing")
    sha = subprocess.run(["git", "-C", str(GSON_REPO), "rev-parse", "72537db9a6^{commit}"], capture_output=True, text=True).stdout.strip()
    if not sha:
        pytest.skip("commit 72537db9a6 not in the gson clone")
    commit = next(c for c in mine_git_candidates(GSON_REPO, "gson", since="2025-10-01", max_commits=200) if c.commit_sha == sha)
    head_sha = sc.resolve_sha(GSON_REPO)
    head = tmp_path / "head"
    stripped = export_tree(GSON_REPO, head_sha, head)
    row = raf.process_raf_candidate(
        GSON_REPO, commit, head_tree=head, head_sha=head_sha, head_fingerprint=tree_fingerprint(head), stripped=stripped,
        out_root=tmp_path / "out", toolchain=tc, recorder=None, flake_reruns=1, timeout_s=300.0,
    )
    assert row["outcome"] == "validated", row
    task = PreparedJavaTask.load(tmp_path / "out" / raf.raf_task_id(commit))
    vs = task.validation_summary
    assert vs["source"] == "raf" and vs["head_sha"] == head_sha and vs["fix_sha"] == sha and vs["revert_mode"] == "apply_r"
    assert vs["hidden_failing_tests"] == ["com.google.gson.internal.StreamsTest#testWriterForAppendable"]
    hard = task.brief_hard_path.read_text()
    assert "StreamsTest" not in hard and sha[:7] not in hard and head_sha[:7] not in hard and "testWriterForAppendable" not in hard
    assert screen_task(task).eligible
    # The unchanged hidden evaluator: start state fails, start + reference fix passes.
    failed = evaluate_hidden_reference_tests(task, task.workspace_dir, run_id="raf-start", split=SplitKind.DEV, toolchain=tc)
    assert failed.status == SignalStatus.FAILED and failed.findings[0]["f2p_passed"] == 0
    fixed = sc.clone_tree(task.workspace_dir, tmp_path / "fixed")
    assert git_apply(fixed, (task.hidden_dir / "reference_fix.patch").read_text())[0]
    passed = evaluate_hidden_reference_tests(task, fixed, run_id="raf-fixed", split=SplitKind.DEV, toolchain=tc)
    assert passed.status == SignalStatus.PASSED and passed.findings[0]["f2p_passed"] == 1


def test_remove_imports_handles_static_and_plain_imports() -> None:
    src = "package p;\n\nimport static java.util.stream.Collectors.toList;\nimport java.util.List;\nimport java.util.Map;\n\nclass A {}\n"
    out, removed = sc.remove_imports(src, ["java.util.stream.Collectors.toList", "java.util.Map", "java.util.Set"])
    assert removed == ["java.util.stream.Collectors.toList", "java.util.Map"]
    assert out == "package p;\n\nimport java.util.List;\n\nclass A {}\n"


def test_real_gson_scripted_fault_injection_end_to_end(tmp_path: Path) -> None:
    """Slow (~4 min): a scripted (zero-spend) bug in JsonArray.deepCopy through the full pipeline."""
    if os.environ.get("EVOH_SKIP_SLOW"):
        pytest.skip("EVOH_SKIP_SLOW set")
    if not (GSON_REPO / ".git").exists():
        pytest.skip("pinned gson repo missing")
    from core.tasks import discover_java_toolchain, evaluate_hidden_reference_tests

    try:
        tc = discover_java_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    rel = "gson/src/main/java/com/google/gson/JsonArray.java"
    head = tmp_path / "head"
    export_tree(GSON_REPO, sc.resolve_sha(GSON_REPO), head)
    source = (head / rel).read_text()
    jm = next(m for m in java_methods(source) if m.name == "deepCopy")
    target = fi.TargetMethod(rel, "com.google.gson.JsonArray", "deepCopy", jm.signature,
                             source.count("\n", 0, jm.head_start) + 1, source.count("\n", 0, jm.body_close) + 1)
    old = "        result.add(element.deepCopy());\n"
    line = source[: source.index(old)].count("\n") + 1
    reply = (
        "DESCRIPTION: deepCopy shares the element instances\n```diff\n"
        f"--- a/{rel}\n+++ b/{rel}\n@@ -{line - 3},7 +{line - 3},7 @@\n"
        + "".join(" " + ln + "\n" for ln in source.splitlines()[line - 4 : line - 1])
        + "-" + old + "+        result.add(element);\n"
        + "".join(" " + ln + "\n" for ln in source.splitlines()[line : line + 3])
        + "```\n"
    )
    gen = fi.ScriptedFaultGenerator(lambda t, _u: reply)
    res = fi.run_fault_injection(
        gen, GSON_REPO, out_root=tmp_path / "out", supply_dir=tmp_path / "sup", targets=[target], toolchain=tc,
        flake_reruns=1, max_parallel=1, repository="gson", module="gson", library_name="Gson",
    )
    assert res["validated"] == 1, (res, (tmp_path / "sup" / "fault_candidates.jsonl").read_text()[-1500:])
    bundle = next(p for p in (tmp_path / "out").iterdir() if p.name.startswith("gson-fault-"))
    task = PreparedJavaTask.load(bundle)
    vs = task.validation_summary
    assert vs["source"] == "fault_injection" and vs["generator_family"] == "moonshot" and vs["executor_family"] == "openai"
    assert "com.google.gson.JsonArrayTest#testDeepCopy" in vs["failing_on_bug"]
    assert vs["removal_levels"] == ["method"] and not vs["visible_start_failures"]
    src = (task.workspace_dir / "gson/src/test/java/com/google/gson/JsonArrayTest.java").read_text()
    assert "void testDeepCopy()" not in src and "@Test" in src
    hard = task.brief_hard_path.read_text()
    assert "testDeepCopy" not in hard and "JsonArrayTest" not in hard and "deepCopy shares" not in hard
    failed = evaluate_hidden_reference_tests(task, task.workspace_dir, run_id="fi-start", split=SplitKind.DEV, toolchain=tc)
    assert failed.status == SignalStatus.FAILED
    fixed = sc.clone_tree(task.workspace_dir, tmp_path / "fixed")
    assert git_apply(fixed, (task.hidden_dir / "reference_fix.patch").read_text())[0]
    passed = evaluate_hidden_reference_tests(task, fixed, run_id="fi-fixed", split=SplitKind.DEV, toolchain=tc)
    assert passed.status == SignalStatus.PASSED


def test_supply_report_renders_from_empty_and_minimal_inputs(tmp_path: Path) -> None:
    from core.supply_report import build_supply_report, render_supply_report_md, write_supply_report

    out, sup = tmp_path / "tasks", tmp_path / "supply"
    out.mkdir()
    sup.mkdir()
    rep = build_supply_report(out, sup)
    assert rep["validated_total"] == 0 and "## Reverse-applied fixes" in render_supply_report_md(rep)
    (sup / "raf_candidates.jsonl").write_text(
        json.dumps({"task_id": "gson-raf-1", "outcome": "rejected", "stage": "reverse_apply", "reason": "prod_reverse_apply_failed"}) + "\n"
        + json.dumps({"task_id": "gson-raf-1", "outcome": "rejected", "stage": "validation", "reason": "parent_did_not_fail", "detail": "did_not_fail"}) + "\n"
    )
    mp, jp = write_supply_report(out, sup, notes="## Notes\nx")
    data = json.loads(jp.read_text())
    assert data["raf"]["processed"] == 1 and data["raf"]["rejected_by_reason"] == {"validation:parent_did_not_fail:did_not_fail": 1}
    assert mp.read_text().rstrip().endswith("x")


def test_fuzzy_apply_method_diff_tolerates_shifted_indentation() -> None:
    src = "class A {\n  int f(int p) {\n    if (p == 1) {\n      return 2;\n    } else {\n      return 3;\n    }\n  }\n}\n"
    diff = ("--- a/A.java\n+++ b/A.java\n@@ -3,4 +3,4 @@\n"
            "   if (p == 1) {\n-    return 2;\n+    return 4;\n   } else {\n")  # context indented 2 too little
    out = fi.fuzzy_apply_method_diff(src, diff, 2, 8)
    assert out == src.replace("      return 2;", "      return 4;")
    # Ambiguous context (two matches in range) is refused.
    dup = "class A {\n  void g() {\n    x();\n    x();\n  }\n}\n"
    assert fi.fuzzy_apply_method_diff(dup, "@@ -1 +1 @@\n-  x();\n+  y();\n", 2, 5) is None
