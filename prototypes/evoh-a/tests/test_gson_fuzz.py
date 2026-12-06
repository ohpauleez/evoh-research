"""Gson differential fuzzing worker (full-p-plan §5.1): input generation, outcome normalization,
class mapping, fail-closed statuses, and real base-vs-candidate checks.

The `test_slow_*` tests build Gson with offline Maven (~35 s per distinct workspace) and run the
fuzz driver on the JDK; they skip when the toolchain or the task bundles are missing. Set
EVOH_SKIP_SLOW=1 to skip them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import random

import pytest

from core.gson_fuzz import (
    ALL_GROUPS,
    OPS,
    PRIMARY_WEIGHT,
    SIGNAL_KIND,
    Delta,
    FuzzCase,
    FuzzConfig,
    GsonDiffFuzzWorker,
    JsonGen,
    Outcome,
    classify_delta,
    coarse_message,
    compare_outcomes,
    encode_input,
    groups_for_classes,
    mutate,
    parse_driver_output,
    plan_cases,
    reductions,
    select_examples,
    shaped_json,
)
from core.records import SignalStatus
from core.signals import copy_workspace
from core.t1_base import BuildCache, BuiltWorkspace, T1Context

REPO_ROOT = Path(__file__).resolve().parents[3]
TASK_WS = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks" / "gson-7dd3383124" / "workspace"
READER = "gson/src/main/java/com/google/gson/stream/JsonReader.java"
WRITER = "gson/src/main/java/com/google/gson/stream/JsonWriter.java"
slow = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow real-Gson build (EVOH_SKIP_SLOW=1)")

SMALL = FuzzConfig(max_cases=600)


# --------------------------------------------------------------------------------------------------
# Input generation
# --------------------------------------------------------------------------------------------------


def test_plan_cases_is_deterministic_bounded_and_weighted() -> None:
    groups, unmapped = groups_for_classes(["com.google.gson.stream.JsonReader"])
    assert not unmapped and groups["reader"] == PRIMARY_WEIGHT and groups["tree"] == 1.0
    cases = plan_cases(groups, SMALL)
    assert cases == plan_cases(groups, SMALL)
    assert len(cases) == SMALL.max_cases
    assert len({c.case_id for c in cases}) == len(cases)
    assert all(len(c.input) <= SMALL.max_input_len for c in cases)
    other = plan_cases(groups, FuzzConfig(max_cases=600, seed=1))
    assert [c.input for c in other] != [c.input for c in cases]
    reader_ops = [c for c in cases if c.op.startswith("rd.")]
    writer_ops = [c for c in cases if c.op.startswith("wr.")]
    assert len(reader_ops) > 5 * max(1, len(writer_ops))
    full = plan_cases(groups)
    assert len(full) == FuzzConfig().max_cases and {c.op for c in full} == set(OPS)
    per_op: dict[str, set[str]] = {}
    for c in full:
        assert c.input not in per_op.setdefault(c.op, set())
        per_op[c.op].add(c.input)


def test_class_mapping_covers_task_classes_and_falls_back_to_general() -> None:
    expectations = {
        "com.google.gson.stream.JsonWriter": "writer",
        "com.google.gson.JsonPrimitive": "primitive",
        "com.google.gson.internal.bind.TypeAdapters": "typeadapters",
        "com.google.gson.internal.bind.JsonTreeWriter": "tree_writer",
        "com.google.gson.internal.bind.TreeTypeAdapter": "treeadapter",
        "com.google.gson.internal.bind.util.ISO8601Utils": "dates",
        "com.google.gson.internal.bind.MapTypeAdapterFactory": "collections",
        "com.google.gson.internal.sql.SqlDateTypeAdapter": "dates",
        "com.google.gson.stream.JsonReader$1": "reader",
    }
    for cls, primary in expectations.items():
        groups, unmapped = groups_for_classes([cls])
        assert groups[primary] == PRIMARY_WEIGHT and not unmapped, cls
    for cls in ("com.google.gson.Gson", "com.example.Unknown"):
        groups, unmapped = groups_for_classes([cls])
        assert set(groups) == ALL_GROUPS and unmapped == (cls,)
    mixed, unmapped = groups_for_classes(["com.google.gson.Gson", "com.google.gson.stream.JsonWriter"])
    assert "writer" in mixed and "dates" not in mixed and unmapped == ("com.google.gson.Gson",)
    assert all(op.groups <= ALL_GROUPS for op in OPS.values())


def test_json_generator_is_deterministic_and_mostly_parseable() -> None:
    docs = [JsonGen(random.Random(f"g{i}")).document() for i in range(300)]
    assert docs == [JsonGen(random.Random(f"g{i}")).document() for i in range(300)]
    ok = 0
    for d in docs:
        try:
            json.loads(d, strict=False)
            ok += 1
        except ValueError:
            pass
    assert ok >= 0.5 * len(docs)
    lenient = [JsonGen(random.Random(f"l{i}"), lenient=True).document() for i in range(300)]
    assert any("'" in d or "=" in d or ";" in d or "NaN" in d or "#" in d for d in lenient)
    rng = random.Random(3)
    shaped = [shaped_json("Map<String,List<Double>>", rng, JsonGen(rng)) for _ in range(50)]
    assert sum(s.startswith("{") for s in shaped) >= 30


def test_mutation_is_bounded_and_deterministic() -> None:
    base = '{"a":[1,2.5,"x"],"b":null}'
    m1 = [mutate(random.Random(i), base, 64) for i in range(200)]
    assert m1 == [mutate(random.Random(i), base, 64) for i in range(200)]
    assert all(len(m) <= 64 for m in m1)
    assert len(set(m1)) > 150


def test_input_encoding_keeps_lone_surrogates() -> None:
    s = "a\ud800b\U0001f600\u2028\x00"
    h = encode_input(s)
    units = [int(h[i : i + 4], 16) for i in range(0, len(h), 4)]
    assert "".join(map(chr, units)).encode("utf-16", "surrogatepass").decode("utf-16", "surrogatepass") == s
    assert len(units) == len(s.encode("utf-16-be", "surrogatepass")) // 2


# --------------------------------------------------------------------------------------------------
# Outcomes
# --------------------------------------------------------------------------------------------------


def test_coarse_message_drops_locations_values_and_numbers() -> None:
    a = "Expected BEGIN_OBJECT but was STRING at line 1 column 2 path $.a See https://github.com/google/gson/blob/main/Troubleshooting.md#unexpected-json-structure"
    b = "Expected BEGIN_OBJECT but was STRING at line 7 column 19 path $[3].b"
    assert coarse_message(a) == coarse_message(b) == "expected begin_object but was string"
    assert coarse_message("Expected a long but was 1.5x at line 1 column 3 path $[0]") == "expected a long but was <v>"
    assert coarse_message("For input string: \"12a\"") == coarse_message("For input string: \"zz\"")
    assert coarse_message("Duplicate key 'a'; at path $.a") == "duplicate key <v>"
    assert coarse_message("Nesting limit 255 reached") == coarse_message("Nesting limit 300 reached")
    assert coarse_message("Expected BEGIN_ARRAY but was NUMBER") != coarse_message("Expected BEGIN_OBJECT but was NUMBER")


def test_outcome_classification() -> None:
    v1, v2 = Outcome("V", "[1]"), Outcome("V", "[2]")
    e1 = Outcome("E", "", "com.google.gson.JsonSyntaxException<-com.google.gson.stream.MalformedJsonException|Unterminated array at line 1 column 3 path $[0]")
    e1b = Outcome("E", "", "com.google.gson.JsonSyntaxException<-com.google.gson.stream.MalformedJsonException|Unterminated array at line 9 column 1 path $[4]")
    e2 = Outcome("E", "", "java.lang.IllegalStateException|Unterminated array")
    e3 = Outcome("E", "", "com.google.gson.JsonSyntaxException<-com.google.gson.stream.MalformedJsonException|Unterminated object at line 1 column 3")
    p1, p2 = Outcome("P", "[ 1", e1.error), Outcome("P", "[ 2", e1.error)
    assert classify_delta(v1, Outcome("V", "[1]")) is None
    assert classify_delta(e1, e1b) is None
    assert classify_delta(v1, v2) == "value_changed"
    assert classify_delta(v1, e1) == "value_to_exception"
    assert classify_delta(e1, v1) == "exception_to_value"
    assert classify_delta(e1, e2) == "exception_changed"
    assert classify_delta(e1, e3) == "message_changed"
    assert classify_delta(p1, p2) == "value_changed"
    assert classify_delta(p1, e1) == "partial_changed"
    assert classify_delta(v1, Outcome("T")) == "timeout"
    cases = [FuzzCase("1", "rd.tok.strict", "[1"), FuzzCase("2", "rd.tok.strict", "[2"), FuzzCase("3", "pr", "1")]
    deltas, compared = compare_outcomes(cases, {"1": v1, "2": e1, "3": v1}, {"1": v1, "2": e3})
    assert compared == 2 and [d.category for d in deltas] == ["message_changed"]


def test_driver_output_parsing() -> None:
    text = "000001\tV\t[ #\"1\" ] $\t\n000002\tE\t\tjava.io.EOFException|End of input\nbroken line\n#deadline\n"
    out, marker = parse_driver_output(text)
    assert marker == "deadline" and set(out) == {"000001", "000002"}
    assert out["000002"].exception_chain == "java.io.EOFException" and out["000002"].message == "End of input"
    assert parse_driver_output("")[1] == "missing"


def test_example_selection_and_reductions() -> None:
    def d(cid: str, op: str, inp: str) -> Delta:
        return Delta(FuzzCase(cid, op, inp), Outcome("V", "a"), Outcome("V", "b"), "value_changed")

    deltas = [d("1", "a", "xxxx"), d("2", "a", "x"), d("3", "a", "xx"), d("4", "b", "yyy"), d("5", "c", "zz")]
    picked = select_examples(deltas, 4)
    assert [p.case.case_id for p in picked] == ["2", "4", "5", "3"]
    red = reductions("abcdefgh", 100)
    assert red[0] == "efgh" and "abcdefg" in red and len(red) == len(set(red))
    assert all(len(r) < 8 for r in red)
    rng = random.Random(1)
    assert len(reductions("".join(rng.choice("abcdef") for _ in range(2000)), 40)) == 40


# --------------------------------------------------------------------------------------------------
# Statuses without Maven
# --------------------------------------------------------------------------------------------------


class _FailingCache(BuildCache):
    def __init__(self, root: Path, toolchain, failing: Path) -> None:
        super().__init__(root, toolchain)
        self.failing = Path(failing)

    def get(self, workspace: Path, module: str | None) -> BuiltWorkspace:
        p = self.root / Path(workspace).name
        ok = Path(workspace) != self.failing
        return BuiltWorkspace(p, "fp", ok, p, p / "classes", p / "test-classes", p / "build.log", 0.0)


def _ctx(tmp_path: Path, base: Path, cand: Path, changed: tuple[str, ...] = (READER,), toolchain=None) -> T1Context:
    from core.tasks import JavaToolchain

    tc = toolchain or JavaToolchain(Path("/usr/lib/jvm/java-21-openjdk-amd64"), Path("/usr/bin/mvn"), Path("/nonexistent"))
    return T1Context(
        run_id="r1", task_id="gson-test", base_workspace=base, candidate_workspace=cand, diff_text="",
        changed_files=changed, maven_module="gson", toolchain=tc, work_dir=tmp_path / "work",
    )


@pytest.mark.parametrize("fail", ["base", "candidate"])
def test_build_failure_is_inconclusive(tmp_path: Path, fail: str) -> None:
    (tmp_path / "base").mkdir()
    (tmp_path / "cand").mkdir()
    ctx = _ctx(tmp_path, tmp_path / "base", tmp_path / "cand")
    failing = tmp_path / ("base" if fail == "base" else "cand")
    res = GsonDiffFuzzWorker(_FailingCache(tmp_path / "builds", ctx.toolchain, failing), SMALL).run(ctx)
    assert res.status == "ok" and len(res.signals) == 1
    sig = res.signals[0]
    assert sig.status == SignalStatus.INCONCLUSIVE and sig.signal_kind == SIGNAL_KIND and f"{fail} build failed" in sig.summary
    assert json.loads(Path(res.artifacts["report"]).read_text())["status"] == "inconclusive"


def test_applicability(tmp_path: Path) -> None:
    base = tmp_path / "base"
    (base / "gson/src/main/java/com/google/gson").mkdir(parents=True)
    (base / "gson/src/main/java/com/google/gson/Gson.java").write_text("class Gson {}\n")
    w = GsonDiffFuzzWorker()
    assert w.applicable(_ctx(tmp_path, base, base))
    assert not w.applicable(_ctx(tmp_path, base, base, changed=("gson/src/test/java/com/google/gson/GsonTest.java",)))
    assert not w.applicable(_ctx(tmp_path, tmp_path, tmp_path))


# --------------------------------------------------------------------------------------------------
# Real builds (slow)
# --------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def real_env(tmp_path_factory):
    if not TASK_WS.is_dir():
        pytest.skip("task bundle gson-7dd3383124 missing (extract work/evoh-a-pilot/tasks.tar.bz2)")
    from core.tasks import discover_java_toolchain

    try:
        tc = discover_java_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    if not (tc.java_home / "bin" / "javac").is_file() or not tc.m2_repo.is_dir():
        pytest.skip("JDK 21 or answer-free Maven repository missing")
    root = tmp_path_factory.mktemp("gson-fuzz")
    return tc, BuildCache(root / "builds", tc), root


def _planted(root: Path, name: str, rel: str, old: str, new: str) -> Path:
    cand = copy_workspace(TASK_WS, root / name)
    f = cand / rel
    src = f.read_text(encoding="utf-8")
    assert src.count(old) == 1, "planted edit no longer applies"
    f.write_text(src.replace(old, new), encoding="utf-8")
    return cand


@slow
def test_slow_unchanged_candidate_has_no_deltas(real_env) -> None:
    tc, cache, root = real_env
    ctx = _ctx(root / "unchanged", TASK_WS, TASK_WS, toolchain=tc)
    res = GsonDiffFuzzWorker(cache).run(ctx)
    sig = res.signals[0]
    rep = json.loads(Path(res.artifacts["report"]).read_text())
    assert sig.status == SignalStatus.PASSED, sig.summary
    assert rep["deltas"] == 0 and rep["compared"] == rep["cases"] == FuzzConfig().max_cases
    assert rep["markers"] == {"base": "end", "candidate": "end"}
    assert rep["timings"]["fuzz_run"] < 60


@slow
def test_slow_planted_jsonreader_change_is_detected(real_env) -> None:
    tc, cache, root = real_env
    cand = _planted(root, "reader-cand", READER, "      case 'f':\n        return '\\f';", "      case 'f':\n        return '\\b';")
    res = GsonDiffFuzzWorker(cache).run(_ctx(root / "reader", TASK_WS, cand, toolchain=tc))
    sig = res.signals[0]
    rep = json.loads(Path(res.artifacts["report"]).read_text())
    assert sig.status == SignalStatus.FAILED, sig.summary
    assert rep["deltas"] >= 5 and any(op.startswith("rd.") for op in rep["by_op"])
    examples = [f for f in sig.findings if f["kind"] == "example"]
    assert examples and len(examples) <= FuzzConfig().max_examples
    assert any("\\f" in e["input"] and len(e["input"]) <= 16 for e in examples), [e["input"] for e in examples]
    assert any("u000c" in e["base"] and "u0008" in e["candidate"] for e in examples)
    assert rep["timings"]["fuzz_run"] < 60


@slow
def test_slow_planted_jsonwriter_change_is_detected(real_env) -> None:
    tc, cache, root = real_env
    old = "      } else if (c == '\\u2029') {\n        replacement = \"\\\\u2029\";\n"
    cand = _planted(root, "writer-cand", WRITER, old, "")
    res = GsonDiffFuzzWorker(cache).run(_ctx(root / "writer", TASK_WS, cand, changed=(WRITER,), toolchain=tc))
    sig = res.signals[0]
    rep = json.loads(Path(res.artifacts["report"]).read_text())
    assert sig.status == SignalStatus.FAILED, sig.summary
    assert any(op.startswith(("wr.", "gs.")) for op in rep["by_op"])
    # base escapes U+2029 (`\\u2029` after the driver's own line escaping); the candidate writes it raw
    assert any("\\\\u2029" in e["base"] and "\\\\u2029" not in e["candidate"] for e in rep["examples"]), rep["examples"]


def test_delta_display_windows_the_first_difference() -> None:
    from core.gson_fuzz import diff_window

    a, b = "x" * 1000 + "AAA" + "y" * 50, "x" * 1000 + "BBB" + "y" * 50
    wa, wb = diff_window(a, b, 100)
    assert "AAA" in wa and "BBB" in wb and len(wa) < 130 and wa.startswith("…")
    assert diff_window("short", "other", 100) == ("short", "other")
    d = Delta(FuzzCase("1", "pr", "1e-400"), Outcome("V", a), Outcome("E", "", "java.lang.X|Raw message 12 at line 1 column 2"), "value_to_exception")
    shown = d.to_dict(100)
    assert shown["candidate"] == "java.lang.X: Raw message 12 at line 1 column 2"


@slow
def test_slow_deadline_cut_is_inconclusive_not_a_crash(real_env) -> None:
    tc, cache, root = real_env
    cfg = FuzzConfig(max_cases=300, time_budget_s=0.0)
    res = GsonDiffFuzzWorker(cache, cfg).run(_ctx(root / "deadline", TASK_WS, TASK_WS, toolchain=tc))
    rep = json.loads(Path(res.artifacts["report"]).read_text())
    assert res.signals[0].status == SignalStatus.INCONCLUSIVE, res.signals[0].summary
    assert rep["markers"] == {"base": "deadline", "candidate": "deadline"} and rep["compared"] < 150
