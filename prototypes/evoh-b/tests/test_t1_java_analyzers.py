"""Zero-spend tests for the Java T1 workers (`core/bytecode_api.py`, `core/java_analyzers.py`).

Logic is checked on small javac-compiled fixtures and synthetic tool outputs (javap, JaCoCo, PIT,
SpotBugs, Animal Sniffer, JBMC, JFR). One check compiles the real Gson sources from
`references/projects/gson` with javac (a few seconds) to calibrate the override-completeness rule
against `JsonTreeWriterTest#testOverrides`. The Maven end-to-end check on a recorded run is slow and runs by
default (`EVOH_SKIP_SLOW=1` skips it).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from core.bytecode_api import (
    BytecodeApiWorker,
    analyze_models,
    change_model_dict,
    classes_of_sources,
    delegating_pairs,
    exported_packages,
    override_completeness,
    parse_javap,
    run_javap,
    subtypes,
)
from core.java_analyzers import (
    ToolTailMavenSettings,
    aggregate_jfr_events,
    changed_methods,
    classify_changed_lines,
    compare_repeats,
    find_animal_sniffer_config,
    jbmc_failure_keys,
    parse_animal_sniffer,
    parse_jacoco_lines,
    parse_jbmc_properties,
    parse_pit_mutations,
    parse_spotbugs_xml,
    patch_surefire_argline,
    summarize_mutations,
)
from core.records import EvidenceClass, SignalStatus
from core.signals import diff_findings, workspace_source_fingerprint
from core.t1_base import BuiltWorkspace, Dispatch, T1Context, changed_line_map
from core.t1_java_eval import workspace_diff
from core.tasks import JavaToolchain, discover_java_toolchain

REPO_ROOT = Path(__file__).resolve().parents[3]
try:  # the research toolchain (`[toolchain]` of work/evoh-b/evoh-research.toml, see tests/conftest.py)
    _TC = discover_java_toolchain()
    DEFAULT_JAVA_HOME, DEFAULT_M2_REPO = _TC.java_home, _TC.m2_repo
except RuntimeError:
    DEFAULT_JAVA_HOME, DEFAULT_M2_REPO = Path("/nonexistent-jdk"), Path("/nonexistent-m2")
GSON_REPO = REPO_ROOT / "references" / "projects" / "gson"
JAVAC = DEFAULT_JAVA_HOME / "bin" / "javac"
EP_JAR = DEFAULT_M2_REPO / "com/google/errorprone/error_prone_annotations/2.51.0/error_prone_annotations-2.51.0.jar"

needs_jdk = pytest.mark.skipif(not JAVAC.is_file(), reason="JDK 21 not installed")


def _javac(src_root: Path, out: Path, *, classpath: str | None = None, files: list[Path] | None = None) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    srcs = files if files is not None else sorted(src_root.rglob("*.java"))
    cmd = [str(JAVAC), "-nowarn", "-XDsuppressNotes", "--release", "8", "-d", str(out)]
    if classpath:
        cmd += ["-cp", classpath]
    subprocess.run(cmd + [str(s) for s in srcs], check=True, capture_output=True, text=True)
    return out


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------------------------------
# Synthetic fixture: API delta + delegating subclass
# --------------------------------------------------------------------------------------------------

M = "mod/src/main/java/"

BASE = {
    M + "p/Api.java": """package p;
public class Api {
  public int count;
  public static String NAME = "x";
  protected long stamp;
  public Api() {}
  public void keep() {}
  public void gone() {}
  public int change(int x) { return x; }
  public void narrowed() {}
  protected void widened() {}
  public static void flip() {}
  public void willBeFinal() {}
  public final void willBeOpen() {}
  private void secret() {}
  public void lambdaUser() { Runnable r = () -> keep(); r.run(); Object o = new Object() { }; }
}
""",
    M + "p/ApiChild.java": "package p;\npublic class ApiChild extends Api {}\n",
    M + "p/Shape.java": "package p;\npublic interface Shape { double area(); }\n",
    M + "p/Sealed.java": "package p;\npublic class Sealed { public Sealed() {} }\n",
    M + "p/Impl.java": "package p;\npublic class Impl implements Shape, java.io.Serializable { public double area() { return 0; } }\n",
    M + "q/Internal.java": "package q;\npublic class Internal { public void x() {} }\n",
    M + "w/Writer.java": """package w;
public class Writer {
  public Writer() {}
  public Writer begin() { return this; }
  public Writer end() { return this; }
  public Writer value(String s) { return this; }
  public Writer value(long v) { return this; }
  public boolean isLenient() { return false; }
  public final void setLenient(boolean b) {}
  public void close() {}
}
""",
    M + "w/TreeWriter.java": """package w;
public class TreeWriter extends Writer {
  @Override public Writer begin() { return this; }
  @Override public Writer end() { return this; }
  @Override public Writer value(String s) { return this; }
  @Override public Writer value(long v) { return this; }
  @Override public void close() {}
}
""",
    M + "w/Partial.java": "package w;\npublic class Partial extends Writer { @Override public Writer begin() { return this; } }\n",
}

CAND = dict(BASE)
CAND.update(
    {
        M + "p/Api.java": """package p;
public class Api {
  public final int count = 0;
  public String NAME = "x";
  public Api() {}
  public void keep() {}
  public long change(long x) { return x; }
  protected void narrowed() {}
  public void widened() {}
  public void flip() {}
  public final void willBeFinal() {}
  public void willBeOpen() {}
  public void added() {}
  public void lambdaUser() { Runnable r = () -> keep(); r.run(); Runnable s = () -> added(); s.run(); Object o = new Object() { }; Object o2 = new Object() { }; }
}
""",
        M + "p/Shape.java": "package p;\npublic interface Shape { double area(); double perimeter(); default String name() { return \"s\"; } }\n",
        M + "p/Sealed.java": "package p;\npublic final class Sealed { public Sealed() {} }\n",
        M + "p/Impl.java": "package p;\npublic class Impl implements Shape { public double area() { return 0; } public double perimeter() { return 0; } }\n",
        M + "q/Internal.java": "package q;\npublic class Internal { }\n",
        M + "w/Writer.java": """package w;
public class Writer {
  public Writer() {}
  public Writer begin() { return this; }
  public Writer end() { return this; }
  public Writer value(String s) { return this; }
  public Writer value(long v) { return this; }
  public Writer value(double d) { return this; }
  public boolean isLenient() { return false; }
  public final void setLenient(boolean b) {}
  public final void setStrict(boolean b) {}
  public static boolean isValid(String s) { return s != null; }
  private void helper() {}
  public void close() {}
}
""",
    }
)
CHANGED = [M + f for f in ("p/Api.java", "p/Shape.java", "p/Sealed.java", "p/Impl.java", "q/Internal.java", "w/Writer.java")]


@pytest.fixture(scope="module")
def fixture_models(tmp_path_factory):
    if not JAVAC.is_file():
        pytest.skip("JDK 21 not installed")
    root = tmp_path_factory.mktemp("bytecode")
    for side, files in (("base", BASE), ("cand", CAND)):
        _write(root / side, files)
        _javac(root / side / M, root / f"{side}-classes")
    bm, _ = run_javap(DEFAULT_JAVA_HOME, root / "base-classes")
    cm, _ = run_javap(DEFAULT_JAVA_HOME, root / "cand-classes")
    return root, bm, cm


def _changes(analysis, cls):
    return {(c.member, c.change): c for c in analysis.changes if c.cls == cls}


@needs_jdk
def test_javap_member_model(fixture_models):
    _, bm, _ = fixture_models
    api = bm["p.Api"]
    assert api.kind == "class" and api.visibility == "public" and api.superclass == "java.lang.Object"
    mm = api.member_map()
    assert mm["field NAME"].static and mm["field NAME"].visibility == "public"
    assert mm["field stamp"].visibility == "protected"
    assert mm["<init>()V"].kind == "constructor"
    assert mm["willBeOpen()V"].final and not mm["keep()V"].final
    assert mm["secret()V"].visibility == "private"
    assert not any("$" in k for k in mm), "lambda$/synthetic members are excluded"
    assert bm["p.Shape"].kind == "interface" and bm["p.Shape"].member_map()["area()D"].abstract
    assert bm["p.Impl"].interfaces == ("p.Shape", "java.io.Serializable")
    assert bm["p.Api$1"].anonymous_or_local
    assert classes_of_sources(bm, [M + "p/Api.java"]) == {"p.Api", "p.Api$1"}
    assert subtypes(bm, {"p.Api"}) == {"p.ApiChild"}


def test_parse_javap_text_with_generics_and_line_tables():
    text = """Compiled from "Box.java"
public final class com.x.Box<K, V extends java.lang.Comparable<V>> extends java.util.AbstractMap<K, V> implements java.io.Serializable, java.lang.Cloneable {
  private final java.util.Map<K, java.util.List<V>> map;
    descriptor: Ljava/util/Map;

  public com.x.Box();
    descriptor: ()V
    LineNumberTable:
      line 10: 0
      line 11: 4
    LocalVariableTable:
      Start  Length  Slot  Name   Signature
          0       5     0  this   Lcom/x/Box;

  public <T> T convert(java.lang.Class<T>, java.lang.Object...) throws java.io.IOException;
    descriptor: (Ljava/lang/Class;[Ljava/lang/Object;)Ljava/lang/Object;
    LineNumberTable:
      line 20: 0

  static {};
    descriptor: ()V
}
Compiled from "package-info.java"
interface com.x.package-info {
}
"""
    model = parse_javap(text)
    assert list(model) == ["com.x.Box"]
    box = model["com.x.Box"]
    assert box.final and box.superclass == "java.util.AbstractMap"
    assert box.interfaces == ("java.io.Serializable", "java.lang.Cloneable")
    mm = box.member_map()
    assert set(mm) == {"field map", "<init>()V", "convert(Ljava/lang/Class;[Ljava/lang/Object;)Ljava/lang/Object;"}
    assert mm["<init>()V"].lines == (10, 11)
    assert mm["field map"].final and mm["field map"].visibility == "private"


@needs_jdk
def test_api_delta_classification_follows_jls13(fixture_models):
    _, bm, cm = fixture_models
    a = analyze_models(bm, cm, CHANGED, exported=frozenset({"p", "w"}))
    assert "p.ApiChild" in a.analyzed_classes and "p.Api$1" not in a.analyzed_classes
    api = _changes(a, "p.Api")
    expect = {
        ("field count", "final_added"): "breaking",
        ("field NAME", "static_to_instance"): "breaking",
        ("field stamp", "field_removed"): "breaking",
        ("gone()V", "method_removed"): "breaking",
        ("change(I)I", "descriptor_changed"): "breaking",
        ("narrowed()V", "visibility_decreased"): "breaking",
        ("widened()V", "visibility_increased"): "compatible",
        ("flip()V", "static_to_instance"): "breaking",
        ("willBeFinal()V", "final_added"): "breaking",
        ("willBeOpen()V", "final_removed"): "compatible",
        ("added()V", "method_added"): "compatible",
        ("secret()V", "method_removed"): "compatible",
    }
    for key, compat in expect.items():
        assert key in api, key
        assert api[key].compat == compat, (key, api[key])
    assert not api[("secret()V", "method_removed")].api
    assert not any("$" in c.member for c in a.changes)
    shape = _changes(a, "p.Shape")
    assert shape[("perimeter()D", "abstract_method_added")].compat == "breaking"
    assert shape[("name()Ljava/lang/String;", "method_added")].compat == "compatible"
    assert _changes(a, "p.Sealed")[("", "class_final_added")].compat == "breaking"
    assert _changes(a, "p.Impl")[("", "interface_removed")].compat == "breaking"
    internal = _changes(a, "q.Internal")[("x()V", "method_removed")]
    assert internal.compat == "breaking" and not internal.exported and not internal.counts_as_breaking
    model = change_model_dict(a, CHANGED)
    json.dumps(model)  # JSON-ready for B1
    assert model["schema"] == "evoh.bytecode_change_model.v1"
    assert model["classes"]["p.Api"]["status"] == "changed" and model["classes"]["p.ApiChild"]["status"] == "unchanged"
    assert model["counts"]["static_flips"] == 2 and model["counts"]["breaking_exported_api"] >= 10


@needs_jdk
def test_override_completeness_rule(fixture_models):
    _, bm, cm = fixture_models
    pairs = {(p.subclass, p.superclass): p for p in delegating_pairs(bm)}
    assert ("w.TreeWriter", "w.Writer") in pairs and ("w.Partial", "w.Writer") not in pairs
    assert pairs[("w.TreeWriter", "w.Writer")].exempt == ("isLenient()",)
    checked, findings = override_completeness(bm, cm, focus={"w.Writer"})
    assert [p["status"] for p in checked] == ["incomplete"]
    got = {(f.method, f.reason, f.added_in_candidate) for f in findings}
    assert got == {
        ("value(D)", "not_overridden", True),
        ("isValid(Ljava/lang/String;)", "new_static_not_redeclared", True),
        ("setStrict(Z)", "new_final_not_redeclared", True),
    }
    # Unchanged superclass: complete, nothing flagged (the exempt isLenient() stays exempt).
    checked, findings = override_completeness(bm, bm, focus={"w.Writer"})
    assert [p["status"] for p in checked] == ["complete"] and findings == []


@needs_jdk
def test_override_completeness_catches_removed_override(tmp_path, fixture_models):
    _, bm, _ = fixture_models
    files = dict(BASE)
    files[M + "w/TreeWriter.java"] = BASE[M + "w/TreeWriter.java"].replace("  @Override public void close() {}\n", "")
    _write(tmp_path / "c", files)
    cm, _ = run_javap(DEFAULT_JAVA_HOME, _javac(tmp_path / "c" / M, tmp_path / "cls"))
    _, findings = override_completeness(bm, cm, focus={"w.TreeWriter"})
    assert [(f.method, f.reason, f.added_in_candidate) for f in findings] == [("close()", "not_overridden", False)]


@needs_jdk
def test_changed_methods_from_line_tables(tmp_path):
    src = tmp_path / M
    _write(tmp_path, {M + "w/Writer.java": CAND[M + "w/Writer.java"]})
    model, _ = run_javap(DEFAULT_JAVA_HOME, _javac(src, tmp_path / "cls"), line_tables=True)
    lines = {i + 1: ln for i, ln in enumerate(CAND[M + "w/Writer.java"].splitlines())}
    at = lambda s: next(n for n, t in lines.items() if s in t)  # noqa: E731
    got = changed_methods(model, {M + "w/Writer.java": [at("value(double d)"), at("isValid(String s)")]})
    assert set(got) == {"w.Writer.value:(D)Lw/Writer;", "w.Writer.isValid:(Ljava/lang/String;)Z"}


@needs_jdk
def test_bytecode_worker_emits_fresh_signals(tmp_path, fixture_models):
    root, _, _ = fixture_models
    base_ws, cand_ws = tmp_path / "base", tmp_path / "cand"
    _write(base_ws, BASE)
    _write(cand_ws, CAND)
    _write(cand_ws, {M + "module-info.java": "module m { exports p; exports w; }\n"})

    class StubCache:
        def get(self, ws, module):
            side = "base" if Path(ws) == base_ws else "cand"
            cls = root / f"{side}-classes"
            return BuiltWorkspace(Path(ws), "fp", True, Path(ws) / "mod", cls, cls, tmp_path / "log", 0.0)

    diff, changed = workspace_diff(base_ws, cand_ws)
    ctx = T1Context(
        run_id="r1", task_id="t1", base_workspace=base_ws, candidate_workspace=cand_ws, diff_text=diff,
        changed_files=changed, maven_module="mod",
        toolchain=JavaToolchain(DEFAULT_JAVA_HOME, Path("/nonexistent/mvn"), DEFAULT_M2_REPO), work_dir=tmp_path / "w",
    )
    w = BytecodeApiWorker(StubCache())  # type: ignore[arg-type]
    assert w.dispatch == Dispatch.ALWAYS and w.applicable(ctx)
    res = w.run(ctx)
    assert res.status == "ok", res.detail
    sigs = {s.signal_kind: s for s in res.signals}
    assert sigs["bytecode_api_delta"].status == SignalStatus.FAILED
    assert sigs["override_completeness"].status == SignalStatus.FAILED
    for s in res.signals:
        assert s.evidence_class == EvidenceClass.T1
        assert s.is_fresh_for(workspace_source_fingerprint(cand_ws))
    assert all(f["class"] != "q.Internal" or not f["exported"] for f in sigs["bytecode_api_delta"].findings)
    assert json.loads(Path(res.artifacts["change_model"]).read_text())["exported_packages"] == ["p", "w"]
    assert exported_packages(cand_ws / "mod/src/main/java") == frozenset({"p", "w"})


# --------------------------------------------------------------------------------------------------
# Real Gson: JsonTreeWriterTest#testOverrides calibration
# --------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def gson_base(tmp_path_factory):
    if not (JAVAC.is_file() and (GSON_REPO / "gson/src/main/java").is_dir() and EP_JAR.is_file()):
        pytest.skip("JDK, Gson reference checkout or error_prone_annotations missing")
    root = tmp_path_factory.mktemp("gson")
    src = root / "src"
    shutil.copytree(GSON_REPO / "gson/src/main/java", src)
    (src / "module-info.java").unlink()
    tmpl = GSON_REPO / "gson/src/main/java-templates/com/google/gson/internal/GsonBuildConfig.java"
    (src / "com/google/gson/internal/GsonBuildConfig.java").write_text(
        tmpl.read_text(encoding="utf-8").replace("${project.version}", "test"), encoding="utf-8"
    )
    classes = _javac(src, root / "base-classes", classpath=str(EP_JAR))
    model, _ = run_javap(DEFAULT_JAVA_HOME, classes)
    return root, src, classes, model


def _gson_variant(gson_base, name: str, old: str, new: str):
    root, src, classes, _ = gson_base
    jw = src / "com/google/gson/stream/JsonWriter.java"
    text = jw.read_text(encoding="utf-8")
    assert old in text
    vsrc = root / f"{name}-src"
    vsrc.mkdir()
    (vsrc / "JsonWriter.java").write_text(text.replace(old, new, 1), encoding="utf-8")
    out = root / f"{name}-classes"
    shutil.copytree(classes, out)
    _javac(vsrc, out, classpath=f"{classes}:{EP_JAR}", files=[vsrc / "JsonWriter.java"])
    model, _ = run_javap(DEFAULT_JAVA_HOME, out)
    return model


JW = "gson/src/main/java/com/google/gson/stream/JsonWriter.java"


def test_gson_delegating_pairs_match_testoverrides(gson_base):
    _, _, _, bm = gson_base
    pairs = {p.subclass: p for p in delegating_pairs(bm)}
    assert set(pairs) == {"com.google.gson.internal.bind.JsonTreeWriter", "com.google.gson.internal.bind.JsonTreeReader"}
    # testOverrides ignores isLenient() (plus final accessors, which are not overridable).
    assert pairs["com.google.gson.internal.bind.JsonTreeWriter"].exempt == ("isLenient()",)


def test_gson_public_static_on_jsonwriter_is_flagged(gson_base):
    # The recorded regression: candidates made the number validator `public static`.
    _, _, _, bm = gson_base
    cm = _gson_variant(gson_base, "public_static", "  static boolean isValidJsonNumber(", "  public static boolean isValidJsonNumber(")
    a = analyze_models(bm, cm, [JW], exported=frozenset({"com.google.gson.stream"}))
    assert [(f.subclass.rsplit(".", 1)[-1], f.method, f.reason) for f in a.findings] == [
        ("JsonTreeWriter", "isValidJsonNumber(Ljava/lang/String;)", "new_static_not_redeclared")
    ]
    assert not any(c.counts_as_breaking for c in a.changes)


def test_gson_new_instance_method_and_clean_edit(gson_base):
    _, _, _, bm = gson_base
    anchor = "  public JsonWriter nullValue() throws IOException {"
    cm = _gson_variant(
        gson_base, "new_value", anchor,
        "  public JsonWriter value(char c) throws IOException {\n    return value(String.valueOf(c));\n  }\n\n" + anchor,
    )
    a = analyze_models(bm, cm, [JW])
    assert [(f.method, f.reason) for f in a.findings] == [("value(C)", "not_overridden")]
    clean = _gson_variant(
        gson_base, "private_helper", anchor, "  private static int evohHelper() {\n    return 1;\n  }\n\n" + anchor
    )
    a2 = analyze_models(bm, clean, [JW])
    assert a2.findings == [] and all(c.compat == "compatible" for c in a2.changes)


# --------------------------------------------------------------------------------------------------
# Tool-output parsing and differential normalization
# --------------------------------------------------------------------------------------------------

DIFF = """diff --git a/g/src/main/java/com/x/Foo.java b/g/src/main/java/com/x/Foo.java
--- a/g/src/main/java/com/x/Foo.java
+++ b/g/src/main/java/com/x/Foo.java
@@ -10,3 +10,4 @@
 a
-b
+B
+C
 d
"""


def test_changed_lines_and_jacoco_classification():
    cl = changed_line_map(DIFF)
    assert cl == {"g/src/main/java/com/x/Foo.java": frozenset({11, 12})}
    xml = """<?xml version="1.0"?><!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">
<report name="g"><package name="com/x"><sourcefile name="Foo.java">
<line nr="11" mi="0" ci="3" mb="1" cb="1"/><line nr="20" mi="2" ci="0" mb="0" cb="0"/>
</sourcefile></package></report>"""
    cov = parse_jacoco_lines(xml)
    rows = classify_changed_lines({"g/src/main/java/com/x/Foo.java": [11, 12, 20]}, cov)
    assert rows == [
        {
            "file": "g/src/main/java/com/x/Foo.java", "in_report": True, "executable": 2, "covered": 1,
            "uncovered": 1, "uncovered_lines": [20], "partial_branch_lines": [11], "non_executable": 1,
        }
    ]


def test_pit_mutations_filtered_to_changed_lines():
    xml = """<?xml version="1.0" encoding="UTF-8"?><mutations partial="true">
<mutation detected='true' status='KILLED' numberOfTestsRun='1'><sourceFile>Foo.java</sourceFile><mutatedClass>com.x.Foo</mutatedClass><mutatedMethod>a</mutatedMethod><methodDescription>()V</methodDescription><lineNumber>11</lineNumber><mutator>org.pitest.X</mutator><description>d</description></mutation>
<mutation detected='false' status='SURVIVED' numberOfTestsRun='2'><sourceFile>Foo.java</sourceFile><mutatedClass>com.x.Foo$In</mutatedClass><mutatedMethod>b</mutatedMethod><methodDescription>()V</methodDescription><lineNumber>12</lineNumber><mutator>org.pitest.Y</mutator><description>d</description></mutation>
<mutation detected='false' status='NO_COVERAGE' numberOfTestsRun='0'><sourceFile>Foo.java</sourceFile><mutatedClass>com.x.Foo</mutatedClass><mutatedMethod>c</mutatedMethod><methodDescription>()V</methodDescription><lineNumber>99</lineNumber><mutator>org.pitest.Z</mutator><description>d</description></mutation>
</mutations>"""
    s = summarize_mutations(parse_pit_mutations(xml), changed_line_map(DIFF))
    assert (s["total_mutations"], s["on_changed_lines"], s["killed"], s["survived"], s["no_coverage"]) == (3, 2, 1, 1, 0)
    assert s["score"] == 0.5 and s["undetected"][0]["line"] == 12


def test_spotbugs_findings_ignore_line_shifts():
    def xml(line: int, extra: str = "") -> str:
        return f"""<BugCollection><BugInstance type="REDOS" priority="2" category="SECURITY">
<Class classname="com.x.Foo"/><Method classname="com.x.Foo" name="check" signature="()V"/><SourceLine start="{line}"/>
<LongMessage>regex</LongMessage></BugInstance>{extra}<Errors errors="0" missingClasses="1"/></BugCollection>"""
    base, meta = parse_spotbugs_xml(xml(10))
    extra = '<BugInstance type="NP_NULL" priority="1"><Class classname="com.x.Foo"/><Method classname="com.x.Foo" name="other" signature="()V"/></BugInstance>'
    cand, _ = parse_spotbugs_xml(xml(25, extra))
    d = diff_findings(base, cand)
    assert meta["missing_classes"] == 1
    assert [f.rule for f in d.new_findings] == ["NP_NULL"] and len(d.moved_findings) == 1 and not d.resolved_findings


def test_animal_sniffer_parse_and_config(tmp_path):
    out = """[INFO] --- animal-sniffer:1.28:check (check-android-compatibility) @ gson ---
[ERROR] /w/ws/gson/src/main/java/com/x/Foo.java:5: Undefined reference: java.time.Instant java.time.Instant.now()
[ERROR] /w/ws/gson/src/main/java/com/x/Foo.java:9: Undefined reference: java.nio.file.Path
[ERROR] Failed to execute goal ...
"""
    base = parse_animal_sniffer(out.replace(":5:", ":4:"), "/w/ws")
    cand = parse_animal_sniffer(out + "[ERROR] /w/ws/gson/src/main/java/com/x/Bar.java:3: Undefined reference: java.util.stream.Stream\n", "/w/ws")
    assert base[0].symbol == "com.x.Foo" and base[0].file_path == "gson/src/main/java/com/x/Foo.java"
    d = diff_findings(base, cand)
    assert [f.symbol for f in d.new_findings] == ["com.x.Bar"]
    (tmp_path / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0"><build><pluginManagement><plugins><plugin>
<groupId>org.codehaus.mojo</groupId><artifactId>animal-sniffer-maven-plugin</artifactId><version>1.28</version>
<executions><execution><id>check-android-compatibility</id><goals><goal>check</goal></goals><configuration>
<signature><groupId>net.sf.androidscents.signature</groupId><artifactId>android-api-level-24</artifactId><version>7.0_r2</version></signature>
</configuration></execution></executions></plugin></plugins></pluginManagement></build></project>""",
        encoding="utf-8",
    )
    cfg = find_animal_sniffer_config(tmp_path)
    assert cfg is not None and (cfg.version, cfg.execution_id) == ("1.28", "check-android-compatibility")
    assert cfg.signature == "net.sf.androidscents.signature:android-api-level-24:7.0_r2"


def test_jbmc_property_parsing():
    out = """[java::com.x.Foo.m:(I)V.null-pointer-exception.1] line 12 Null pointer check: FAILURE
[java::com.x.Foo.m:(I)V.array-index-out-of-bounds-high.2] line 13 Array index should be < length: FAILURE
[java::com.x.Foo.m:(I)V.array-index-out-of-bounds-low.2] line 13 Array index should be >= 0: SUCCESS
[java::com.x.Foo.<clinit>:()V.bad-dynamic-cast.1] line 3 Dynamic cast check: FAILURE
** 3 of 4 failed (2 iterations)
VERIFICATION FAILED
"""
    props = parse_jbmc_properties(out)
    assert [p["property"] for p in props] == [
        "null-pointer-exception", "array-index-out-of-bounds-high", "array-index-out-of-bounds-low", "bad-dynamic-cast",
    ]
    assert jbmc_failure_keys(props) == {
        ("java::com.x.Foo.m:(I)V", "null-pointer-exception"): 1,
        ("java::com.x.Foo.m:(I)V", "array-index-out-of-bounds"): 1,
        ("java::com.x.Foo.<clinit>:()V", "bad-dynamic-cast"): 1,
    }


def test_jfr_aggregation_and_repeat_comparison():
    def frame(cls: str, meth: str) -> dict:
        return {"method": {"type": {"name": cls.replace(".", "/")}, "name": meth}}

    events = [
        {"type": "jdk.ExecutionSample", "values": {"stackTrace": {"frames": [frame("com.x.Foo", "a"), frame("T", "t")]}}},
        {"type": "jdk.ExecutionSample", "values": {"stackTrace": {"frames": [frame("java.lang.String", "x"), frame("com.x.Foo$In", "b")]}}},
        {"type": "jdk.ExecutionSample", "values": {"stackTrace": {"frames": [frame("com.x.Foobar", "z")]}}},
        {"type": "jdk.ObjectAllocationSample", "values": {"weight": 100, "stackTrace": {"frames": [frame("com.x.Foo", "a")]}}},
        {"type": "jdk.ObjectAllocationSample", "values": {"weight": 50, "stackTrace": {"frames": [frame("Other", "o")]}}},
    ]
    agg = aggregate_jfr_events(events, ["com.x.Foo"])
    assert (agg["cpu_samples"], agg["cpu_samples_changed_inclusive"], agg["cpu_samples_changed_self"]) == (3, 2, 1)
    assert (agg["alloc_bytes"], agg["alloc_bytes_changed"]) == (150, 100)
    assert agg["methods_cpu"] == {"com.x.Foo.a": 1, "com.x.Foo$In.b": 1}
    slow = compare_repeats([1.0, 1.1, 1.05], [2.0, 2.2, 2.1], min_rel=0.25)
    assert slow["regression"] and slow["rel_delta"] == pytest.approx(1.0, rel=0.01)
    overlap = compare_repeats([1.0, 1.6, 1.05], [1.5, 2.2, 2.1], min_rel=0.25)
    assert not overlap["regression"] and overlap["noise"] > 0.5


def test_tool_tail_settings_and_argline_patch(tmp_path):
    s = ToolTailMavenSettings(
        mvn_bin=Path("/m/bin/mvn"), java_home=DEFAULT_JAVA_HOME, answer_free_repo=Path("/af"), extra_tails=(Path("/tools"),)
    )
    assert s.repo_args(Path("/local")) == ["-Dmaven.repo.local=/local", "-Dmaven.repo.local.tail=/af,/tools"]
    assert ToolTailMavenSettings(mvn_bin=Path("/m"), java_home=Path("/j"), answer_free_repo=Path("/af")).repo_args(Path("/l"))[1] == "-Dmaven.repo.local.tail=/af"
    _write(tmp_path, {"pom.xml": "<project/>", "g/pom.xml": "<a><argLine>--illegal-access=deny</argLine><argLine>--add-opens x</argLine></a>"})
    assert patch_surefire_argline(tmp_path, "@{argLine}") == ["g/pom.xml"]
    assert patch_surefire_argline(tmp_path, "-Xint") == ["g/pom.xml"]  # re-patching starts from the original
    assert (tmp_path / "g/pom.xml").read_text() == "<a><argLine>-Xint --illegal-access=deny</argLine><argLine>-Xint --add-opens x</argLine></a>"


def test_workspace_diff_feeds_changed_line_map(tmp_path):
    _write(tmp_path / "b", {"g/src/main/java/A.java": "a\nb\nc\n", "AGENTS.md": "x", "g/src/test/java/T.java": "t\n"})
    _write(tmp_path / "c", {"g/src/main/java/A.java": "a\nB\nc\nd\n", "AGENTS.md": "changed", "g/src/main/java/N.java": "n\n"})
    diff, changed = workspace_diff(tmp_path / "b", tmp_path / "c")
    assert changed == ("g/src/main/java/A.java", "g/src/main/java/N.java", "g/src/test/java/T.java")
    assert changed_line_map(diff) == {"g/src/main/java/A.java": frozenset({2, 4}), "g/src/main/java/N.java": frozenset({1})}


# --------------------------------------------------------------------------------------------------
# Slow: workers end to end on a recorded Gson run (offline Maven; ~1-2 min; EVOH_SKIP_SLOW=1 skips)
# --------------------------------------------------------------------------------------------------


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="offline Maven, ~1-2 min (EVOH_SKIP_SLOW=1)")
def test_recorded_run_end_to_end(tmp_path):
    from core.java_analyzers import AnimalSnifferWorker, JacocoChangedLinesWorker
    from core.t1_base import BuildCache
    from core.t1_java_eval import corpus_run, recorded_run_context
    from core.tasks import discover_java_toolchain

    pilot = REPO_ROOT / "work" / "evoh-a-pilot"
    run_dir = next((p.parent for p in pilot.rglob("gson-2bc8b5ea5b-stock2/executor_env.json")), None)
    if run_dir is None or not (pilot / "tasks" / "gson-2bc8b5ea5b" / "workspace").is_dir():
        pytest.skip("recorded pilot runs or task bundles not extracted")
    tc = discover_java_toolchain()
    ctx = recorded_run_context(corpus_run(run_dir, pilot / "tasks"), tmp_path, tc)
    cache = BuildCache(tmp_path / "builds", tc)
    res = BytecodeApiWorker(cache).run(ctx)
    sigs = {s.signal_kind: s for s in res.signals}
    assert sigs["override_completeness"].status == SignalStatus.FAILED  # JsonTreeWriterTest#testOverrides regression
    assert sigs["bytecode_api_delta"].status == SignalStatus.PASSED
    assert AnimalSnifferWorker(cache).run(ctx).signals[0].status == SignalStatus.PASSED
    jac = JacocoChangedLinesWorker(cache).run(ctx).signals[0]
    assert jac.status in (SignalStatus.PASSED, SignalStatus.FAILED) and "changed executable lines" in jac.summary
