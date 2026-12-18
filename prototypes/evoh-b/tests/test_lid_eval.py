"""P4 LID v2 measurements (`core/lid_eval.py`): masking rules, measures, union similarity, oracle accuracy, LID-1
calibration, frozen thresholds and the `lid.md` re-render. Synthetic data only, except the read-only checks against
the recorded `work/evoh-b/lid/lid_validation.json` and (when extracted) the recorded P-track DEV runs."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import random

import pytest

from core import lid_eval as LE
from core.lid_telemetry import simlib_tokenize, weighted_jaccard_similarity

REPO_ROOT = Path(__file__).resolve().parents[3]


def rec(tool: str, tool_status: str = "completed", **inp) -> dict:
    return {"tool": tool, "status": tool_status, "input": inp, "output": "", "metadata": {}}


def abstract_tokens(records) -> list[str]:
    return simlib_tokenize(LE.abstract_trajectory_text(records))


# --------------------------------------------------------------------------------------------------
# Masking rules
# --------------------------------------------------------------------------------------------------


def test_abstract_masks_paths_identifiers_patterns_and_literals() -> None:
    records = [
        rec("read", path="gson/src/main/java/com/google/gson/stream/JsonWriter.java", offset=10, limit=50),
        rec("read", filePath="/home/user/ws/w1/gson/src/test/java/com/google/gson/JsonWriterTest.java"),
        rec("grep", pattern="beginObject|FooBarBaz\\(", path="gson/src/test", include="*.java"),
        rec("glob", pattern="gson/src/test/java/**/*JsonPrimitive*Test*.java"),
        rec("shell", command="cd gson && mvn -o -q -pl gson test -Dtest=JsonWriterTest#testNestedFlush 2>&1 | tail -50"),
        rec("shell", command="jshell --class-path gson/target/classes <<'EOF'\nimport com.google.gson.Gson;\n"
                             "System.out.println(new Gson().toJson(\"SECRETLITERAL\"));\nEOF"),
        rec("shell", command="git commit -m 'Fix JsonWriter flush 4711' && git diff -- gson/src/main/java/X.java"),
        rec("shell", command="./scripts/run-QuuxCorge.sh 42 --flag=Zyzzy"),
        rec("shell", command="sed -i 's/Alpha/Beta/' gson/src/main/java/Omega.java"),
        rec("patch", patchText="*** Begin Patch\n*** Update File: gson/src/main/java/com/google/gson/Alpha.java\n@@\n-x\n+y\n"
                               "*** Add File: gson/src/test/java/com/google/gson/AlphaTest.java\n+class AlphaTest {}\n*** End Patch"),
        rec("evoh_program", name="locate_entry_points", args={"class_name": "JsonPrimitive", "method_name": "equals"}),
        rec("evoh_program", name="find_json_writer_bug_v7", args={"class_name": "JsonWriter"}),
        rec("evoh_commit", status="done", subgoal="fix the JsonPrimitive equals bug", evidence="tests pass"),
        rec("read", tool_status="error", path="/home/user/.opencode/steering"),
    ]
    lines = LE.abstract_trajectory_text(records).splitlines()
    assert lines == [
        "read main_src ranged",
        "read test_src",
        "grep test_dir include_filter",
        "glob test_files",
        "shell cd mvn test tests_selected module_selected view",
        "shell jshell heredoc",
        "shell git commit git diff main_src",
        "shell cmd_other",
        "shell sed_inplace main_src",
        "patch update main_src add test_src",
        "evoh_program locate_entry_points arg_class_name arg_method_name",
        "evoh_program program_evolved arg_class_name",  # evolved names are masked (S-L6)
        "evoh_commit arg_evidence arg_status arg_subgoal",
        "read abs_path",  # no tool_error flag: a failed call is not allowed to reveal the outcome
    ]
    toks = set(abstract_tokens(records))
    for leaked in ("jsonwriter", "jsonwritertest", "testnestedflush", "beginobject", "foobarbaz", "secretliteral",
                   "jsonprimitive", "alpha", "beta", "omega", "quuxcorge", "zyzzy", "4711", "42", "equals", "gson",
                   "google", "fix", "steering", "tool_error", "find_json_writer_bug_v7"):
        assert leaked not in toks, leaked
    surface = set(simlib_tokenize(LE.trajectory_text(records, "surface")))
    assert {"jsonwriter", "jsonwritertest"} <= surface  # the surface form keeps identifiers (its known weakness)


def _closed_vocabulary() -> set[str]:
    words = set(LE._BUILD_TOOLS.values()) | {g.replace("-", "_") for g in LE._BUILD_GOALS}
    words |= {g.replace("-", "_") for g in LE._GIT_SUBCOMMANDS} | set(LE._JDK_CMDS) | set(LE._INTERPRETERS.values())
    words |= {"fs_" + c for c in LE._FS_CMDS}
    words |= {"git", "git_other", "search", "list", "view", "filter", "sed_inplace", "script", "echo", "builtin", "loop",
              "cd", "cmd_other", "heredoc", "tests_selected", "module_selected", "ranged", "include_filter", "tool_error",
              "add", "update", "delete", "test_files", "java_files", "doc_files", "build_files", "log_files", "files",
              "program_evolved"}
    words |= {"main_src", "test_src", "java_src", "build_file", "doc_file", "log_file", "profile_file", "config_file",
              "class_file", "build_output", "main_dir", "test_dir", "repo_root", "abs_path", "dir_other", "file_other"}
    words |= {"read", "grep", "glob", "shell", "bash", "patch", "edit", "write", "evoh_program", "locate_entry_points",
              "arg_class_name", "arg_command", "arg_other"}
    return words


def test_abstract_vocabulary_is_closed_under_random_task_identifiers() -> None:
    rng = random.Random(7)
    vocab = _closed_vocabulary()

    def ident() -> str:
        return "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") + "".join(rng.choice("abcdefghijkmnpqrstuvwxyz") for _ in range(5))
                       for _ in range(2))

    for _ in range(200):
        cls, meth, lit, num = ident(), ident().lower(), ident(), str(rng.randint(10, 99999))
        path = f"gson/src/{rng.choice(['main', 'test'])}/java/com/{ident().lower()}/{cls}.java"
        cmds = [f"mvn -q test -Dtest={cls}#{meth}", f"rg -n \"{meth}\\(\" {path}", f"sed -n '{num},+40p' {path}",
                f"git log -{num} -- {path}", f"echo {lit} | wc -l", f"{ident().lower()} --{meth}={lit}",
                f"python3 -c 'print(\"{lit}\")'", f"find . -name '*{cls}*'"]
        records = [rec("read", path=path), rec("grep", pattern=f"{meth}|{lit}", path=path), rec("glob", pattern=f"**/*{cls}*"),
                   rec("shell", command=" && ".join(rng.sample(cmds, 3))), rec("edit", filePath=path, oldString=lit, newString=num),
                   rec("evoh_program", name="locate_entry_points", args={"class_name": cls}),
                   rec(rng.choice(["write", "bash"]), command=f"cat {path}", filePath=path)]
        toks = set(abstract_tokens(records))
        assert toks <= vocab, toks - vocab
        assert not {cls.lower(), meth, lit.lower(), num} & toks


def test_path_roles_and_shell_parsing_edge_cases() -> None:
    assert LE.path_role("gson/src/main/java/com/x/Y.java") == "main_src"
    assert LE.path_role("gson/src/test/java/com/x/YTest.java") == "test_src"
    assert LE.path_role("extras/src/main/java/Foo.java") == "main_src"
    assert LE.path_role("Foo.java") == "java_src" and LE.path_role("FooTest.java") == "test_src"
    assert LE.path_role("pom.xml") == "build_file" and LE.path_role("gson/target/classes/A.class") == "class_file"
    assert LE.path_role("gson/target/surefire-reports") == "build_output"
    assert LE.path_role("logs/run.log") == "log_file" and LE.path_role("profile.jfr") == "profile_file"
    assert LE.path_role(".") == "repo_root" and LE.path_role("AGENTS.md") == "doc_file"
    assert LE.path_role("/tmp/somewhere") == "abs_path" and LE.path_role("gson/src/test") == "test_dir"
    assert LE.path_role("") is None
    assert LE.abstract_shell_tokens("timeout 600 env A=1 mvn -q clean verify") == ["mvn", "clean", "verify"]
    assert LE.abstract_shell_tokens("for f in a b; do echo $f; done") == ["loop", "loop", "echo", "loop"]
    assert LE.abstract_shell_tokens("cat <<EOF > out.txt\nsecret body\nEOF\nmvn test") == ["view", "mvn", "test", "heredoc"]
    assert LE.abstract_shell_tokens("echo 'unbalanced") == ["echo"]  # shlex fails: regex fallback
    assert LE.abstract_shell_tokens("") == []


# --------------------------------------------------------------------------------------------------
# Measures
# --------------------------------------------------------------------------------------------------


STD = [rec("read", path="gson/src/main/java/A.java"), rec("grep", pattern="x", path="gson/src/main"),
       rec("shell", command="mvn -q -pl gson test -Dtest=ATest"), rec("patch", patchText="*** Update File: gson/src/main/java/A.java"),
       rec("shell", command="mvn -q -pl gson test")]
ODD = [rec("glob", pattern="**/*.md"), rec("read", path="AGENTS.md"), rec("shell", command="find . -name '*.log'"),
       rec("read", path="logs/app.log"), rec("shell", command="jfr print profile.jfr")]


def run_row(task: str, arm: str, rep: int, records: list, *, split: str = "DEV", full: bool | None = True,
            graded: float | None = None, kind: str = "single", constituents=(), group: str | None = None,
            status: str = "completed", panel: str | None = None, program_calls=(), lineage=None) -> dict:
    row = {"schema": LE.RUN_SCHEMA, "eval_id": f"{task}|{arm}|{rep}", "task_id": task, "group_id": group or f"g-{task}",
           "split": split, "panel": panel, "kind": kind, "constituents": list(constituents), "arm": arm, "replicate": rep,
           "status": status, "graded_outcome": (1.0 if full else 0.0) if graded is None and full is not None else graded,
           "full_pass": full, "tool_records": records, "program_calls": list(program_calls)}
    if lineage is not None:
        row["lineage_group_ids"] = list(lineage)
    return LE.normalize_run(row)


def mutated(records: list, rng: random.Random, n: int = 1) -> list:
    out = list(records)
    for _ in range(n):
        out.insert(rng.randrange(len(out) + 1), rng.choice(STD + ODD))
    return out


# --------------------------------------------------------------------------------------------------
# The pre-outcome prefix
# --------------------------------------------------------------------------------------------------


def test_edit_detection_and_the_pre_outcome_prefix() -> None:
    reading = [rec("read", path="gson/src/main/java/A.java"), rec("shell", command="mvn -q test -Dtest=ATest 2>/dev/null"),
               rec("shell", command="git diff > /dev/null; git status"), rec("evoh_program", name="triage_build_log", args={})]
    for r in reading:
        assert not LE.is_edit_call(r), r
    edits = [rec("patch", patchText="*** Update File: a.java"), rec("edit", filePath="A.java"), rec("write", filePath="B.java"),
             rec("shell", command="sed -i 's/a/b/' A.java"), rec("shell", command="cat > A.java <<'EOF'\nclass A {}\nEOF"),
             rec("shell", command="echo x >> notes.txt"), rec("shell", command="git checkout -- A.java"),
             rec("shell", command="git apply fix.patch"), rec("shell", command="patch -p1 < fix.diff"),
             rec("shell", command="mv A.java B.java"), rec("shell", command="printf x | tee A.java")]
    for r in edits:
        assert LE.is_edit_call(r), r
    traj = reading + [edits[0]] + reading
    assert LE.pre_edit_length(traj) == 4 and LE.pre_edit_length(reading) == 4
    assert LE.prefix_records(traj, 10) == reading and LE.prefix_records(traj, 2) == reading[:2]
    # nothing after the first edit reaches a prefix representation (no test result about a fix)
    assert LE.trajectory_text(traj, "prefix_abstract", 10) == LE.trajectory_text(reading, "abstract")
    assert "evoh_program" not in LE.trajectory_text(traj, "prefix_abstract_noprog", 10)
    with pytest.raises(ValueError):
        LE.trajectory_text(traj, "prefix_abstract")
    with pytest.raises(ValueError):
        LE.parse_representation("prefix_bogus")


def test_prefix_rule_is_the_rounded_up_dev_median() -> None:
    runs = [run_row(f"gson-fault-d{i}", "h0", 0, STD[:1] * (i + 3) + [rec("edit", filePath="A.java")]) for i in range(6)]
    runs.append(run_row("gson-raf-x", "h0", 0, STD[:1] * 50))  # not a reference family
    runs.append(run_row("gson-fault-p", "h0", 0, STD[:1] * 50, split="PROSPECTIVE", panel="pilot"))  # not DEV
    rule = LE.prefix_rule_k(runs)
    assert rule["k"] == 6 and rule["median_pre_edit_calls"] == 5.5 and rule["n_runs"] == 6  # pre-edit lengths 3..8
    assert LE.prefix_rule_k(runs[:1])["k"] == 3 and LE.prefix_rule_k([])["k"] is None


# --------------------------------------------------------------------------------------------------
# Measures
# --------------------------------------------------------------------------------------------------


def test_measures_use_same_arm_dev_references_of_other_tasks_only() -> None:
    rng = random.Random(1)
    runs = []
    for i in range(5):
        for arm in ("h0", "h0p"):
            runs.append(run_row(f"gson-fault-d{i}", arm, 0, mutated(STD if arm == "h0" else ODD, rng), full=True))
    runs.append(run_row("gson-fault-d0", "h0", 1, STD, full=True))  # a replicate of d0: excluded for d0 runs
    runs.append(run_row("gson-fault-d9", "h0", 0, STD, full=True, group="g-gson-fault-d0"))  # same group as d0
    held = run_row("gson-fault-p0", "h0", 0, STD, split="PROSPECTIVE", panel="pilot", full=False)
    raf = run_row("gson-raf-r0", "h0", 0, STD, full=True)  # DEV, but not a reference family
    runs += [held, raf]
    m = {x["key"]: x for x in LE.measure_runs(runs, equalize_arms=None)}
    for key in m[held["key"]]["measures"]["abstract"]["sim_knn_success_ids"]:
        assert key.split("|")[1] == "h0" and not key.startswith("gson-raf")
    d0 = m["gson-fault-d0|h0|0"]["measures"]["abstract"]
    assert all(not k.startswith("gson-fault-d0|") and not k.startswith("gson-fault-d9|") for k in d0["sim_knn_success_ids"] + d0["neighbor_ids"])
    assert d0["reference_pool"] == 4  # d1..d4 in arm h0 (d0's replicate and its group-mate d9 excluded)
    assert m[held["key"]]["measures"]["abstract"]["reference_pool"] == 7
    assert set(m[held["key"]]["measures"]) == set(LE.DEFAULT_REPRESENTATIONS)
    assert m[held["key"]]["pre_edit_calls"] == 3


def test_reference_sets_are_equalized_across_arms_by_keyed_selection() -> None:
    runs = []
    for i in range(4):
        for k in range(4):
            runs.append(run_row(f"gson-fault-d{i}", "h0p", k, STD))  # h0p: r = 4
        for k in range(2):
            runs.append(run_row(f"gson-fault-d{i}", "h0", k, STD))  # h0: r = 2
    runs.append(run_row("gson-fault-d9", "h0p", 0, STD))  # only in h0p: dropped from both
    held = [run_row("gson-fault-p0", a, 0, STD, split="PROSPECTIVE", panel="pilot") for a in ("h0", "h0p")]
    ms = {x["key"]: x for x in LE.measure_runs(runs + held)}
    pools = {a: ms[f"gson-fault-p0|{a}|0"]["measures"]["prefix_abstract"]["reference_pool"] for a in ("h0", "h0p")}
    assert pools == {"h0": 8, "h0p": 8}
    eq = ms["gson-fault-p0|h0p|0"]["reference_equalization"]
    assert eq["tasks"] == 4 and eq["runs_per_arm"] == {"h0": 8, "h0p": 8}
    again = {x["key"]: x for x in LE.measure_runs(list(reversed(runs + held)))}
    assert again["gson-fault-p0|h0p|0"]["measures"]["abstract"]["neighbor_ids"] == ms["gson-fault-p0|h0p|0"]["measures"]["abstract"]["neighbor_ids"]


def test_neighbor_reward_is_outcome_free_for_the_run_under_test() -> None:
    rng = random.Random(2)
    refs = [run_row(f"gson-fault-d{i}", "h0p", 0, mutated(STD if i % 2 else ODD, rng, 2), full=bool(i % 2),
                    graded=0.25 * (i % 5)) for i in range(10)]
    base = run_row("gson-fault-p1", "h0p", 0, mutated(STD, rng), split="PROSPECTIVE", panel="pilot", full=True)
    flipped = dict(base, full=False, outcome=0.0)
    a = LE.measure_runs(refs + [base])[-1]["measures"]
    b = LE.measure_runs(refs + [flipped])[-1]["measures"]
    assert a == b
    nr = a["abstract"]["neighbor_reward"]
    ids = a["abstract"]["neighbor_ids"]
    graded = {r["key"]: r["outcome"] for r in refs}
    assert nr == pytest.approx(sum(graded[k] for k in ids) / 3, abs=1e-4)


def test_length_controls_choose_neighbours_by_length_only() -> None:
    short = STD[:2]
    long_ = STD + STD + STD
    refs = [run_row(f"gson-fault-s{i}", "h0", 0, short, full=True) for i in range(3)]
    refs += [run_row(f"gson-fault-l{i}", "h0", 0, long_, full=False) for i in range(3)]
    q = run_row("gson-fault-p", "h0", 0, ODD[:2], split="PROSPECTIVE", panel="pilot")
    m = LE.measure_runs(refs + [q], equalize_arms=None)[-1]["measures"]["abstract"]
    assert m["neighbor_full_pass_len"] == 1.0 and m["neighbor_reward_len"] == 1.0  # the three short runs
    toks = LE.trajectory_counts(ODD[:2], "abstract")
    ref_toks = LE.trajectory_counts(short, "abstract")
    assert m["len_tokens_knn_success"] == round(LE.length_ratio(sum(toks.values()), sum(ref_toks.values())), 4)
    assert m["len_calls_knn_success"] == 1.0


def test_composite_union_uses_one_keyed_run_per_constituent_and_excludes_constituents() -> None:
    a_traj = [rec("read", path="gson/src/main/java/A.java"), rec("shell", command="mvn test -Dtest=ATest")]
    b_traj = [rec("grep", pattern="q", path="gson/src/test"), rec("glob", pattern="**/*Test.java"), rec("shell", command="git diff")]
    runs = []
    for arm in ("h0", "h0p"):
        runs += [run_row("gson-fault-a", arm, k, a_traj, split="PROSPECTIVE", panel="pilot") for k in range(3)]
        runs += [run_row("gson-fault-b", arm, k, b_traj + [rec("glob", pattern="*.md")] * k, split="PROSPECTIVE", panel="pilot",
                         full=(arm == "h0p" or k == 0)) for k in range(3)]
    refs = [run_row(f"gson-fault-d{i}", arm, 0, t) for arm in ("h0", "h0p") for i, t in enumerate([a_traj, b_traj, STD, ODD])]
    comps = [run_row("gson-cmp-ab", arm, k, b_traj + a_traj, split="PROSPECTIVE", panel="pilot", kind="composite2",
                     constituents=["gson-fault-a", "gson-fault-b"], lineage=["g-cmp", "g-gson-fault-a", "g-gson-fault-b"])
             for arm in ("h0", "h0p") for k in range(2)]
    ms = {x["key"]: x["measures"] for x in LE.measure_runs(refs + runs + comps)}
    u = [ms[c["key"]]["abstract"] for c in comps]
    assert all(x["union_source"] == "successful" and len(x["union_runs"]) == 2 for x in u)
    assert u[0]["union_runs"] == u[1]["union_runs"]  # one fixed combination per (composite, arm)
    assert {x["union_runs"][0].split("|")[0] for x in u} == {"gson-fault-a"}
    assert u[0]["sim_union"] == 1.0  # the chosen b run is its successful replicate 0 (= b_traj)
    # constituents never serve as (a1) references of their composite; here they are not DEV, so check a DEV composite
    dev = [run_row("gson-fault-d0", "h0", 1, a_traj), run_row("gson-fault-d1", "h0", 1, b_traj)]
    dcomp = run_row("gson-cmp-d01", "h0", 0, b_traj + a_traj, kind="composite2", constituents=["gson-fault-d0", "gson-fault-d1"])
    dm = {x["key"]: x["measures"] for x in LE.measure_runs(refs + dev + [dcomp], equalize_arms=None)}[dcomp["key"]]["abstract"]
    assert not any(k.startswith(("gson-fault-d0|", "gson-fault-d1|")) for k in dm["sim_knn_success_ids"] + dm["neighbor_ids"])
    assert dm["sim_union"] == 1.0 and dm["sim_best_pair"] is not None and dm["sim_best_pair"] < 1.0


def test_composite_union_source_is_the_same_in_every_arm() -> None:
    a_traj, b_traj = STD[:2], ODD[:2]
    runs = []
    for arm in ("h0", "h0p"):
        runs.append(run_row("gson-fault-a", arm, 0, a_traj, split="PROSPECTIVE", panel="pilot", full=True))
        runs.append(run_row("gson-fault-b", arm, 0, b_traj, split="PROSPECTIVE", panel="pilot", full=(arm == "h0p")))
    comps = [run_row("gson-cmp-ab", arm, 0, a_traj + b_traj, split="PROSPECTIVE", panel="pilot", kind="composite2",
                     constituents=["gson-fault-a", "gson-fault-b"]) for arm in ("h0", "h0p")]
    ms = LE.measure_runs(runs + comps)
    srcs = {m["arm"]: m["measures"]["abstract"]["union_source"] for m in ms if m["task_id"] == "gson-cmp-ab"}
    assert srcs == {"h0": "completed", "h0p": "completed"}  # h0 has no successful b run, so both arms use completed
    orphan = run_row("gson-cmp-xy", "h0", 0, a_traj, split="PROSPECTIVE", panel="pilot", kind="composite2",
                     constituents=["gson-fault-x", "gson-fault-y"])
    mo = LE.measure_runs(runs + [orphan] + [run_row(f"gson-fault-d{i}", "h0", 0, t) for i, t in enumerate([a_traj, b_traj, STD])])
    mo = [m for m in mo if m["task_id"] == "gson-cmp-xy"][0]["measures"]["abstract"]
    assert mo["sim_union"] is None and mo["union_missing"] == ["gson-fault-x", "gson-fault-y"]
    assert mo["combined_source"] == "best_pair" and mo["sim_combined"] == mo["sim_best_pair"]


def test_union_counts_match_concatenation_and_maxmerge() -> None:
    a, b = Counter({"x": 2, "y": 1}), Counter({"x": 1, "z": 3})
    assert LE.summed([a, b]) == Counter({"x": 3, "y": 1, "z": 3}) and LE.maxmerge([a, b]) == Counter({"x": 2, "y": 1, "z": 3})
    rng = random.Random(4)
    for _ in range(50):
        ta = [rng.choice("abcdef") for _ in range(rng.randint(0, 12))]
        tb = [rng.choice("abcdefgh") for _ in range(rng.randint(0, 12))]
        assert LE.weighted_jaccard_counts(Counter(ta), Counter(tb)) == pytest.approx(weighted_jaccard_similarity(ta, tb))


def test_missing_outcomes_and_infra_errors_are_never_zero_or_references() -> None:
    infra = run_row("gson-fault-d0", "h0", 0, STD, status="infra_error", full=None)
    assert infra["completed"] is False and infra["outcome"] is None and infra["full"] is None
    unscored = run_row("gson-fault-d1", "h0", 0, STD, full=None, graded=None)
    assert unscored["completed"] and unscored["outcome"] is None
    refs = [run_row(f"gson-fault-d{i}", "h0", 0, STD) for i in range(2, 6)]
    held = run_row("gson-fault-p0", "h0", 0, STD, split="PROSPECTIVE", panel="pilot")
    m = {x["key"]: x for x in LE.measure_runs([infra, unscored, *refs, held])}
    assert m[infra["key"]]["trajectory_available"] is False and m[infra["key"]]["measures"] == {}
    for k in m[held["key"]]["measures"]["abstract"]["neighbor_ids"]:
        assert not k.startswith("gson-fault-d0|") and not k.startswith("gson-fault-d1|")
    with pytest.raises(ValueError):
        LE.normalize_run({"task_id": "t", "split": "VAULT"})


def check(sub_call: int, passed, *, linked: bool = True, kind: str = "build_failure_category", **extra) -> dict:
    return {"program_name": "triage_build_log", "sub_call": sub_call, "oracle_kind": kind, "oracle_passed": passed,
            "linked": linked, "input_chars": 900, "locality": "bounded", **extra}


def test_subcall_accuracy_is_per_dispatched_subcall_with_linked_checks_only() -> None:
    calls = [{"program": "triage_build_log", "program_hash": "h1", "locality": "bounded", "constituent": "gson-fault-a",
              "subcalls_dispatched": 6, "subcalls_answered": 4,
              "subcall_checks": [check(0, True), check(0, True, kind="build_fault_frame"),  # sub-call 0: both right
                                 check(1, True), check(1, False, kind="build_fault_frame"),  # sub-call 1: one wrong
                                 check(2, None),  # answered, no label: undetermined
                                 check(3, False, linked=False)]},  # unlinked: no evidence (sub-call 3 answered, unchecked)
             {"program": "decode_diagnostic", "locality": "unbounded", "constituent": "gson-fault-b",
              "subcalls_dispatched": 2, "subcalls_answered": 2,
              "subcall_checks": [check(0, True, locality="unbounded"), {"sub_call": 1, "passed": False, "linked": True}]}]
    r = run_row("gson-cmp-ab", "h0p", 0, STD, split="PROSPECTIVE", panel="pilot", kind="composite2",
                constituents=["gson-fault-a", "gson-fault-b"], program_calls=calls)
    rows = LE.subcall_rows([r])
    tri = [x for x in rows if x["program"] == "triage_build_log"]
    assert len(tri) == 6 and sum(1 for x in tri if not x["answered"]) == 2
    assert sorted(str(x["correct"]) for x in tri) == sorted(["True", "False", "None", "None", "False", "False"])
    assert LE.accuracy(tri) == (1, 4) and LE.accuracy(tri, "correct_answered") == (1, 2)  # 1/4 primary, 1/2 answered
    s = LE.oracle_summary(r)
    assert s["subcalls_dispatched"] == 8 and s["subcalls_answered"] == 6 and s["answer_rate"] == 0.75
    assert s["checked_subcalls"] == 6 and s["correct_subcalls"] == 2 and s["accuracy"] == round(2 / 6, 4)
    assert s["accuracy_answered"] == 0.5 and s["unlinked_checks"] == 1
    assert s["calls_per_constituent"] == {"gson-fault-a": 1, "gson-fault-b": 1}
    table = {(t["program"], t["locality"]): t for t in LE.oracle_accuracy_table(rows)}
    assert table[("triage_build_log", "bounded")]["accuracy"] == 0.25 and table[("triage_build_log", "bounded")]["answer_rate"] == round(4 / 6, 4)
    assert table[("decode_diagnostic", "unbounded")]["accuracy"] == 0.5
    kinds = {(c["check_kind"], c["correct"]) for c in LE.check_rows([r])}
    assert ("build_fault_frame", False) in kinds and len(LE.check_rows([r])) == 7  # linked checks only
    assert LE.subcall_rows([dict(r, completed=False)]) == []
    legacy = run_row("gson-fault-x", "h0p", 0, STD, split="PROSPECTIVE", panel="pilot",
                     program_calls=[{"program": "p", "subcall_checks": [check(0, True)]}])
    (only,) = LE.subcall_rows([legacy])
    assert only["dispatch_known"] is False and only["correct"] is True
    no_const = run_row("gson-cmp-ab", "h0p", 1, STD, split="PROSPECTIVE", panel="pilot", kind="composite2",
                       constituents=["a", "b"], program_calls=[{"program": "p", "subcall_checks": []}])
    assert LE.oracle_summary(no_const)["calls_per_constituent_note"] == "not determinable"


# --------------------------------------------------------------------------------------------------
# LID-1 calibration and thresholds
# --------------------------------------------------------------------------------------------------


def _lid1_measures(rng: random.Random, shift: float, n_id: int = 12, n_ood: int = 8, *, reps=("abstract",),
                   surface_shift: float | None = None) -> list[dict]:
    out = []
    for fam, n, mu in (("fault", n_id, 0.6 + shift), ("raf", n_ood, 0.6)):
        for i in range(n):
            t = rng.gauss(mu, 0.05)
            for rep in range(2):
                for arm in ("h0", "h0p"):
                    score = t + rng.gauss(0, 0.03)
                    ms = {r_: {"sim_knn_success": score} for r_ in reps}
                    if surface_shift is not None:
                        ms["prefix_surface"] = {"sim_knn_success": (score if fam == "raf" else score - shift + surface_shift)}
                    for r_ in ms.values():
                        r_["len_tokens_knn_success"] = rng.random()
                        r_["len_calls_knn_success"] = rng.random()
                    out.append({"key": f"{fam}{i}|{arm}|{rep}", "task_id": f"gson-{fam}-{i}", "group_id": f"g-{fam}-{i // 2}",
                                "arm": arm, "split": "DEV", "panel": None, "kind": "dev-single", "family": fam, "measures": ms})
    return out


def test_p1_runs_jsonl_rows_load_by_unit_with_superseded_attempts(tmp_path: Path) -> None:
    try:
        from core.frozen_eval import RUN_ROW_FIELDS
    except ImportError:  # P1 not present: its documented field subset
        RUN_ROW_FIELDS = ("schema", "eval_id", "unit_key", "task_id", "group_id", "lineage_group_ids", "split", "panel",
                          "kind", "constituents", "arm", "replicate", "attempt", "run_id", "run_dir", "status",
                          "graded_outcome", "full_pass", "trajectory_path", "episode_stream_path", "program_calls")
    stream = tmp_path / "s.jsonl"
    stream.write_text("".join(json.dumps({"type": "tool_use", "part": {"tool": r["tool"], "state": {"status": "completed", "input": r["input"]}}}) + "\n"
                              for r in STD))

    def p1row(eval_id: str, task: str, rep: int, status: str, full: bool | None, attempt: int) -> dict:
        row = dict.fromkeys(RUN_ROW_FIELDS)
        row.update(schema=LE.RUN_SCHEMA, eval_id=eval_id, unit_key=f"{task}|h0p|{rep}", task_id=task, group_id="g1",
                   lineage_group_ids=["g1"], split="DEV", panel=None, kind="single", constituents=[], arm="h0p",
                   replicate=rep, attempt=attempt, run_id=f"r{attempt}", status=status, program_calls=[],
                   graded_outcome=None if full is None else float(full), full_pass=full,
                   trajectory_path=str(tmp_path / "trajectory.md"), episode_stream_path=str(stream))
        return row

    for name in ("a4", "final"):
        (tmp_path / name).mkdir()
        rows = [p1row(f"eval-{name}", "gson-fault-d0", 0, "infra_error", None, 1),
                p1row(f"eval-{name}", "gson-fault-d0", 0, "completed", True, 2),
                p1row(f"eval-{name}", "gson-fault-d0", 1, "completed", False, 1)]
        (tmp_path / name / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    one = LE.load_eval_dirs([tmp_path / "a4"])
    assert sorted(r["key"] for r in one) == ["eval-a4|gson-fault-d0|h0p|0", "eval-a4|gson-fault-d0|h0p|1"]
    assert {r["key"]: r["full"] for r in one}["eval-a4|gson-fault-d0|h0p|0"] is True  # the superseding attempt wins
    both = LE.load_eval_dirs([tmp_path / "a4", tmp_path / "final"])
    assert len(both) == 4 and all(LE.tool_records_for_run(r) for r in both)


def test_lid1_auc_recovers_separation_and_keeps_null_error() -> None:
    rng = random.Random(11)
    sep = LE.lid1_auc(LE.lid1_rows(_lid1_measures(rng, 0.12), representation="abstract"), iters=200, perms=300)
    assert sep["auc"] > 0.8 and sep["p_perm_one_sided"] < 0.01 and sep["ci95"][0] > 0.6
    assert sep["n_id_tasks"] == 12 and sep["n_ood_tasks"] == 8 and set(sep["by_arm"]) == {"h0", "h0p"}
    assert sep["n_id_clusters"] == 6 and sep["n_ood_clusters"] == 4  # resampled by manifest group (2 tasks each)
    assert sep["p_mc_se"] is not None and 0.6 < sep["youden_pooled"]["threshold"] < 0.75
    rejections = 0
    for s in range(60):
        r = LE.lid1_auc(LE.lid1_rows(_lid1_measures(random.Random(100 + s), 0.0), representation="abstract"),
                        iters=10, perms=99, seed=s)
        rejections += r["p_perm_one_sided"] <= 0.05
    assert rejections / 60 <= 0.12  # nominal 0.05; binomial slack for 60 simulations
    assert LE.lid1_auc([], iters=1, perms=1)["available"] is False


def test_lid1_rows_never_use_holdout_or_confirmatory_runs() -> None:
    ms = [{"key": k, "task_id": k, "arm": "h0", "split": s, "panel": p, "kind": "single", "family": f,
           "measures": {"abstract": {"sim_knn_success": 0.5}}}
          for k, s, p, f in (("a", "DEV", None, "fault"), ("b", "DEV", None, "raf"), ("c", "HOLDOUT", None, "raf"),
                             ("d", "PROSPECTIVE", "confirmatory", "raf"), ("e", "PROSPECTIVE", "pilot", "logprof"),
                             ("f", "PROSPECTIVE", "pilot", "fault"))]
    keys = {r["key"]: r["id"] for r in LE.lid1_rows(ms, representation="abstract")}
    assert keys == {"a": True, "b": False, "e": False}


def test_youden_threshold_and_stratified_auc() -> None:
    y = LE.youden_threshold([0.1, 0.2, 0.3, 0.8, 0.9], [False, False, False, True, True])
    assert y["threshold"] == pytest.approx(0.55) and y["youden_j"] == 1.0
    assert LE.stratified_auc([0.9, 0.1, 0.2, 0.8], [True, False, False, True], ["a", "a", "b", "b"]) == 1.0
    assert LE.stratified_auc([0.9, 0.8], [True, True], ["a", "a"]) is None


def test_calibration_rules_primary_prefix_choice_and_condition1_margin() -> None:
    rng = random.Random(6)
    ms = _lid1_measures(rng, 0.10, reps=("prefix_abstract", "abstract"), surface_shift=0.03)
    cal = LE.lid1_calibration(ms, iters=50, perms=50)
    reps = cal["representations"]
    assert cal["primary_representation"] == "prefix_abstract"  # chosen among prefix candidates only
    assert reps["prefix_abstract"]["auc"] > reps["prefix_surface"]["auc"] and cal["lid1_auc_at_least_min"]
    m = cal["condition1_margin"]
    by_arm = reps["prefix_abstract"]["by_arm"]
    gap = sum((v["mean_id"] - v["mean_ood"]) * (v["n_id_runs"] + v["n_ood_runs"]) for v in by_arm.values()) / \
        sum(v["n_id_runs"] + v["n_ood_runs"] for v in by_arm.values())
    assert m["margin"] == round(0.5 * gap, 4) and 0.02 < m["margin"] < 0.08
    assert set(cal["length_controls"]["prefix_abstract"]) == set(LE.LENGTH_CONTROLS)
    flat = LE.lid1_calibration(_lid1_measures(rng, -0.02, reps=("prefix_abstract",)), iters=20, perms=20)
    assert flat["condition1_margin"]["margin"] == 0.05  # no positive ID - OOD gap: the declared fallback


def test_thresholds_file_digest_roundtrip_and_tamper(tmp_path: Path) -> None:
    rng = random.Random(5)
    cal = LE.lid1_calibration(_lid1_measures(rng, 0.1, reps=("prefix_abstract",)), candidates=("prefix_abstract",),
                              secondary=(), iters=50, perms=50)
    assert cal["primary_representation"] == "prefix_abstract" and cal["lid1_auc_at_least_min"]
    p = tmp_path / "thr.json"
    with pytest.raises(ValueError, match="prefix cap"):
        LE.write_thresholds(p, cal, sources=["synthetic"], provisional=True, prefix={})
    payload = LE.write_thresholds(p, cal, sources=["synthetic"], provisional=True, prefix={"k": 12, "rule": LE.PREFIX_RULE})
    assert payload["prefix_k"] == 12 and payload["condition1_margin"]["margin"] > 0
    assert LE.load_thresholds(p)["digest"] == payload["digest"] == LE.canonical_digest(payload)
    doc = json.loads(p.read_text())
    doc["prefix_k"] = 40
    p.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="digest"):
        LE.load_thresholds(p)


def test_runs_jsonl_tolerates_only_a_torn_last_line(tmp_path: Path) -> None:
    good = {"schema": LE.RUN_SCHEMA, "eval_id": "e", "unit_key": "t|h0|0", "task_id": "gson-fault-t", "split": "DEV",
            "arm": "h0", "replicate": 0, "status": "completed", "full_pass": True, "graded_outcome": 1.0}
    p = tmp_path / "runs.jsonl"
    p.write_text(json.dumps(good) + "\n" + json.dumps(dict(good, unit_key="t|h0|1"))[:40])
    assert [r["key"] for r in LE.load_runs_jsonl(p)] == ["e|t|h0|0"]
    p.write_text(json.dumps(good)[:40] + "\n" + json.dumps(good) + "\n")
    with pytest.raises(ValueError, match="non-final line"):
        LE.load_runs_jsonl(p)


# --------------------------------------------------------------------------------------------------
# Recorded artifacts (read-only)
# --------------------------------------------------------------------------------------------------


def test_lid_md_rerender_keeps_recorded_numbers_and_adds_condition_b(tmp_path: Path) -> None:
    vpath = LE.LID_DIR / "lid_validation.json"
    validation = json.loads(vpath.read_text())
    text = LE.rerender_lid_md(vpath, tmp_path / "lid.md")
    assert "| (b) oracle rate (n) | (b) | agreement | LID |" in text
    for name, row in validation["predictors"].items():
        assert f"AUC of `{name}` for success: {row['auc']}" in text
    for row in validation["rows"][-20:]:
        line = next(x for x in text.splitlines() if x.startswith(f"| `{row['run_id']}` |"))
        assert f"| {row['sim_success_knn']:.3f} |" in line
        assert "| unavailable |" in line  # condition (b): no oracle-checked sub-call
    assert (LE.LID_DIR / "lid.md").read_text() == text  # the committed file is the current render


@pytest.mark.skipif(not (LE.P_TRACK / "studies" / "calibration-fault" / "runs").is_dir(),
                    reason="recorded P-track study runs are not extracted")
def test_recorded_p_track_runs_are_dev_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.p_assign import load_frozen_manifest
    from core.records import SplitKind

    opened: list[str] = []
    real = LE.tool_records_for_run
    monkeypatch.setattr(LE, "tool_records_for_run", lambda r: (opened.append(r["task_id"]), real(r))[1])
    runs = LE.recorded_p_track_runs(studies=("calibration-1",))
    index = load_frozen_manifest(LE.P_TRACK_MANIFESTS[0], addenda=list(LE.P_TRACK_MANIFESTS[1:]))
    assert runs and all(index[r["task_id"]].split == SplitKind.DEV for r in runs)
    LE.measure_runs(runs)
    assert opened and all(index[t].split == SplitKind.DEV for t in opened)
