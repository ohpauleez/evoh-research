"""Java T1 analyzers around an executor run (P3, full-p-plan §5.1): JaCoCo and PIT on changed
lines, a JFR profile delta, Animal Sniffer, and the SpotBugs and JBMC spikes.

Every worker follows `core/t1_base.py`: it reads the base and candidate workspaces only through
the shared `BuildCache`, copies a build into its own scratch directory before running anything
(Maven writes into `target/`), and emits freshness-bound `SignalRecord`s via `make_t1_signal`.

Offline Maven: each run gets a private local repository and reads the answer-free repository as
`maven.repo.local.tail`. Analyzer artifacts that the answer-free repository lacks (Animal Sniffer
1.28 and its Android signature, PIT's report aggregator and Jackson) live in a separate tool-cache
repository appended to the tail (`<answer-free>,<tool-cache>/m2-tools`; Maven 3.9 accepts a
comma-separated tail). Plugins are invoked by full coordinates so no prefix resolution (which
would want extra plugin descriptors) happens. `-Dmaven.compiler.useIncrementalCompilation=false`
keeps the copied build from recompiling: with it the compiler only rebuilds stale sources, and
the copy preserves timestamps.

Containment: every Maven run, JVM, javac, javap, jfr, SpotBugs and JBMC invocation on candidate
output runs in the kernel sandbox (`core/kernel_sandbox.py`); the scratch copy (or a per-run output
directory) is the only writable path, and reports written there are read without following links.
A missing sandbox is never an inconclusive signal: `KernelSandboxUnavailable` propagates.

Surefire argLine: Gson's module pom pins `<argLine>--illegal-access=deny</argLine>`, which
overrides the `argLine` property JaCoCo's `prepare-agent` sets (and `-DargLine`). Workers that
need JVM flags in the test JVM rewrite `<argLine>` in their private copy of the poms; the task
workspaces are never touched.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import time
from typing import Any, Iterable, Mapping, Sequence
import xml.etree.ElementTree as ET

from .bytecode_api import ModuleModel, classes_of_sources
from .kernel_sandbox import (
    KernelSandboxUnavailable,
    copy_output_file,
    is_plain_path,
    read_output_text,
    run_untrusted,
    tool_env,
)
from .records import SignalStatus
from .signals import (
    DEFAULT_MAVEN_FLAGS,
    DifferentialBaselineCache,
    MavenRun,
    MavenSettings,
    NormalizedFinding,
    diff_findings,
    run_maven,
)
from .t1_base import (
    BuildCache,
    BuiltWorkspace,
    Dispatch,
    T1Context,
    T1Result,
    WorkerKind,
    changed_line_map,
    java_class_of_source,
    jdk_env,
    make_t1_signal,
    run_javap_sandboxed,
)

JACOCO_VERSION = "0.8.16"  # answer-free repository
PIT_VERSION = "1.30.2"  # answer-free repository (+ pitest-aggregator, Jackson in the tool cache)
SPOTBUGS_VERSION = "4.10.5"
FINDSECBUGS_VERSION = "1.14.0"
CBMC_VERSION = "6.11.0"  # JBMC ships in the CBMC release .deb
NO_RECOMPILE_FLAG = "-Dmaven.compiler.useIncrementalCompilation=false"


# --------------------------------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolTailMavenSettings(MavenSettings):
    """`MavenSettings` whose read-only tail also lists the tool-cache repositories."""

    extra_tails: tuple[Path, ...] = ()

    def repo_args(self, local_repo: Path) -> list[str]:
        if not self.use_repo_tail or not self.extra_tails:
            return super().repo_args(local_repo)
        tail = ",".join(str(p) for p in (self.answer_free_repo, *self.extra_tails))
        return [f"-Dmaven.repo.local={local_repo}", f"-Dmaven.repo.local.tail={tail}"]

    def readonly_paths(self) -> list[Path]:
        return [*super().readonly_paths(), *self.extra_tails]


def tool_m2(tool_cache: Path) -> Path:
    return Path(tool_cache) / "m2-tools"


def scratch_copy(built: BuiltWorkspace, dest: Path) -> Path:
    """Copy a `BuildCache` build (sources and `target/`, timestamps kept) to a private directory."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(built.root, dest, symlinks=True)
    return dest


def patch_surefire_argline(workspace: Path, prefix: str) -> list[str]:
    """Prefix every `<argLine>` in the copy's poms with `prefix`; returns the patched poms.

    Poms without an explicit `<argLine>` need nothing: Surefire then reads the `argLine` property.
    """
    patched: list[str] = []
    for pom in sorted(Path(workspace).rglob("pom.xml")):
        if "target" in pom.relative_to(workspace).parts:
            continue
        text = pom.read_text(encoding="utf-8")
        orig = pom.with_name("pom.xml.evoh-orig")
        if orig.is_file():
            text = orig.read_text(encoding="utf-8")
        if "<argLine>" not in text:
            continue
        if not orig.is_file():
            orig.write_text(text, encoding="utf-8")
        pom.write_text(text.replace("<argLine>", f"<argLine>{prefix} "), encoding="utf-8")
        patched.append(pom.relative_to(workspace).as_posix())
    return patched


def run_worker_maven(
    ctx: T1Context,
    workspace: Path,
    goals: Sequence[str],
    *,
    local_repo: Path,
    log_path: Path,
    extra_flags: Sequence[str] = (),
    test_classes: Sequence[str] | None = None,
    timeout_s: float = 600.0,
    tool_tail: bool = False,
) -> MavenRun:
    base = ctx.toolchain.maven_settings(ctx.maven_module)
    settings = ToolTailMavenSettings(
        mvn_bin=base.mvn_bin,
        java_home=base.java_home,
        answer_free_repo=base.answer_free_repo,
        module=base.module,
        flags=(*DEFAULT_MAVEN_FLAGS, NO_RECOMPILE_FLAG, *extra_flags),
        skip_flags=base.skip_flags,
        use_repo_tail=base.use_repo_tail,
        extra_tails=(tool_m2(ctx.tool_cache),) if tool_tail else (),
    )
    return run_maven(
        workspace, settings, list(goals), local_repo=local_repo, test_classes=test_classes,
        timeout_s=timeout_s, log_path=log_path,
    )


def source_key(rel_path: str) -> tuple[str, str] | None:
    """`gson/src/main/java/com/x/Foo.java` -> (`com/x`, `Foo.java`): JaCoCo/PIT/javap file identity."""
    fq = java_class_of_source(rel_path)
    if not fq:
        return None
    pkg = fq.rsplit(".", 1)[0].replace(".", "/") if "." in fq else ""
    return pkg, Path(rel_path).name


def changed_main_lines(ctx: T1Context) -> dict[str, frozenset[int]]:
    """Changed candidate lines of changed main `.java` files (files deleted by the candidate omitted)."""
    cmap = changed_line_map(ctx.diff_text)
    return {f: cmap[f] for f in ctx.changed_main_files if cmap.get(f)}


def surefire_test_classpath(module_dir: Path) -> list[str]:
    """`surefire.test.class.path` recorded in the module's Surefire XML reports (written by sandboxed
    code: links are not followed, and callers must not trust the entries as host paths)."""
    for xml_path in sorted((Path(module_dir) / "target" / "surefire-reports").glob("TEST-*.xml")):
        text = read_output_text(Path(module_dir), xml_path)
        if text is None:
            continue
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            continue
        for prop in root.iter("property"):
            if prop.get("name") == "surefire.test.class.path" and prop.get("value"):
                return [p for p in prop.get("value", "").split(os.pathsep) if p]
    return []


def class_exists(classes_dir: Path, binary_name: str) -> bool:
    return (Path(classes_dir) / (binary_name.replace(".", "/") + ".class")).is_file()


@dataclass(frozen=True)
class MethodSpan:
    cls: str
    name: str
    descriptor: str
    first_line: int
    last_line: int

    @property
    def key(self) -> str:
        return f"{self.cls}.{self.name}:{self.descriptor}"


def changed_methods(model: ModuleModel, changed: Mapping[str, Iterable[int]], *, lookback: int = 3) -> dict[str, list[int]]:
    """Methods (`cls.name:desc`) whose line span contains a changed line, from a `javap -l` model.

    A changed line just above a method's first statement (its signature) maps to that method.
    Returns method key -> changed lines inside it.
    """
    by_file: dict[tuple[str, str], set[int]] = {}
    for path, lines in changed.items():
        k = source_key(path)
        if k:
            by_file.setdefault(k, set()).update(lines)
    spans: dict[tuple[str, str], list[MethodSpan]] = {}
    for c in model.values():
        k = (c.package.replace(".", "/"), c.source_file or "")
        if k not in by_file:
            continue
        for m in c.members:
            if m.kind != "field" and m.lines and "$" not in m.name:
                spans.setdefault(k, []).append(MethodSpan(c.name, m.name, m.descriptor, min(m.lines), max(m.lines)))
    out: dict[str, list[int]] = {}
    for k, lines in by_file.items():
        ms = sorted(spans.get(k, []), key=lambda s: (s.first_line, s.last_line))
        for ln in sorted(lines):
            inside = [s for s in ms if s.first_line <= ln <= s.last_line]
            if not inside:
                inside = [s for s in ms if 0 < s.first_line - ln <= lookback][:1]
            # nested spans (lambdas are excluded; anonymous-class methods sit inside): innermost wins
            for s in sorted(inside, key=lambda s: s.last_line - s.first_line)[:1]:
                out.setdefault(s.key, []).append(ln)
    return out


class _WorkerBase:
    name = "t1_java"
    version = "1.0"
    kind = WorkerKind.DETERMINISTIC
    dispatch = Dispatch.ALWAYS

    def __init__(self, build_cache: BuildCache | None = None, *, keep_scratch: bool = False) -> None:
        self.build_cache = build_cache
        self.keep_scratch = keep_scratch

    def _cache(self, ctx: T1Context) -> BuildCache:
        return self.build_cache or BuildCache(Path(ctx.work_dir) / "build-cache", ctx.toolchain)

    def _out(self, ctx: T1Context) -> Path:
        d = Path(ctx.work_dir) / self.name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _drop(self, path: Path) -> None:
        if not self.keep_scratch:
            shutil.rmtree(path, ignore_errors=True)

    def _signal(self, ctx: T1Context, kind: str, status: SignalStatus, *, config: Mapping[str, Any], **kw: Any):
        return make_t1_signal(
            ctx, producer=f"evoh-{self.name}", producer_version=self.version, signal_kind=kind, status=status,
            config={"worker": self.name, "version": self.version, **config}, **kw,
        )

    def _build_failed(self, ctx: T1Context, kind: str, which: str, built: BuiltWorkspace, t0: float, config: Mapping[str, Any]) -> T1Result:
        sig = self._signal(
            ctx, kind, SignalStatus.INCONCLUSIVE, config=config, command="mvn -o test-compile",
            coverage="none: build failed", summary=f"{which} build failed", raw_log_path=built.log_path,
        )
        return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=f"{which} build failed")

    def _error(self, t0: float, exc: BaseException) -> T1Result:
        if isinstance(exc, KernelSandboxUnavailable):
            raise exc  # fail closed: never an inconclusive signal
        return T1Result(self.name, "error", wall_seconds=_since(t0), detail=f"{type(exc).__name__}: {exc}")


def _since(t0: float) -> float:
    return round(time.monotonic() - t0, 3)


# --------------------------------------------------------------------------------------------------
# JaCoCo changed-line coverage
# --------------------------------------------------------------------------------------------------


def parse_jacoco_lines(xml_text: str) -> dict[tuple[str, str], dict[int, tuple[int, int, int, int]]]:
    """(package path, source file) -> line -> (missed instr, covered instr, missed br, covered br)."""
    root = ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", xml_text, count=1))
    out: dict[tuple[str, str], dict[int, tuple[int, int, int, int]]] = {}
    for pkg in root.iter("package"):
        pname = pkg.get("name", "")
        for sf in pkg.iter("sourcefile"):
            lines = out.setdefault((pname, sf.get("name", "")), {})
            for ln in sf.iter("line"):
                lines[int(ln.get("nr", "0"))] = (
                    int(ln.get("mi", "0")), int(ln.get("ci", "0")), int(ln.get("mb", "0")), int(ln.get("cb", "0")),
                )
    return out


def classify_changed_lines(
    changed: Mapping[str, Iterable[int]],
    coverage: Mapping[tuple[str, str], Mapping[int, tuple[int, int, int, int]]],
) -> list[dict[str, Any]]:
    """Per changed file: covered / uncovered / partially-covered-branch / non-executable lines."""
    out: list[dict[str, Any]] = []
    for path in sorted(changed):
        key = source_key(path)
        lines = coverage.get(key, {}) if key else {}
        covered, uncovered, partial, nonexec = [], [], [], []
        for ln in sorted(set(changed[path])):
            if ln not in lines:
                nonexec.append(ln)
                continue
            mi, ci, mb, cb = lines[ln]
            if ci > 0:
                covered.append(ln)
                if mb > 0:
                    partial.append(ln)
            else:
                uncovered.append(ln)
        out.append(
            {
                "file": path,
                "in_report": bool(lines),
                "executable": len(covered) + len(uncovered),
                "covered": len(covered),
                "uncovered": len(uncovered),
                "uncovered_lines": uncovered,
                "partial_branch_lines": partial,
                "non_executable": len(nonexec),
            }
        )
    return out


class JacocoChangedLinesWorker(_WorkerBase):
    """Coverage of the candidate's changed main lines by the module's whole test suite (existing
    plus candidate tests), via jacoco-maven-plugin by coordinates on a copy of the candidate build.

    Dispatch ALWAYS: 7-18 s per Gson run on a warm build (whole module suite under the agent;
    `work/evoh-p-track/p3/worker_costs.json`), well under the ~2 min bar.
    """

    name = "jacoco_changed_lines"
    version = "1.0"
    dispatch = Dispatch.ALWAYS
    signal_kind = "jacoco_changed_lines"

    def __init__(self, build_cache: BuildCache | None = None, *, timeout_s: float = 900.0, keep_scratch: bool = False) -> None:
        super().__init__(build_cache, keep_scratch=keep_scratch)
        self.timeout_s = timeout_s

    def applicable(self, ctx: T1Context) -> bool:
        return bool(changed_main_lines(ctx))

    def _config(self) -> dict[str, Any]:
        return {"jacoco": JACOCO_VERSION, "suite": "module (existing + candidate tests)", "lines": "changed_line_map"}

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        changed = changed_main_lines(ctx)
        if not changed:
            return T1Result(self.name, "skipped", detail="no changed main lines")
        config = self._config()
        try:
            built = self._cache(ctx).get(ctx.candidate_workspace, ctx.maven_module)
            build_s = _since(t0)
            if not built.ok:
                return self._build_failed(ctx, self.signal_kind, "candidate", built, t0, config)
            out = self._out(ctx)
            ws = scratch_copy(built, out / "ws")
            patch_surefire_argline(ws, "@{argLine}")
            goals = [
                f"org.jacoco:jacoco-maven-plugin:{JACOCO_VERSION}:prepare-agent",
                "test",
                f"org.jacoco:jacoco-maven-plugin:{JACOCO_VERSION}:report",
            ]
            run = run_worker_maven(ctx, ws, goals, local_repo=out / "m2", log_path=out / "maven.log", timeout_s=self.timeout_s)
            mod = ws / ctx.maven_module if ctx.maven_module else ws
            xml_path = mod / "target" / "site" / "jacoco" / "jacoco.xml"
            report_copy = out / "jacoco.xml"
            cmd = run.command_str
            xml_text = None if run.timed_out else read_output_text(ws, xml_path)
            if xml_text is None:
                self._drop(ws)
                sig = self._signal(
                    ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command=cmd,
                    coverage="none", summary="timed out" if run.timed_out else f"no jacoco.xml (exit {run.exit_code})",
                    raw_log_path=out / "maven.log",
                )
                return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
            report_copy.write_text(xml_text, encoding="utf-8")
            files = classify_changed_lines(changed, parse_jacoco_lines(xml_text))
            self._drop(ws)
        except Exception as exc:  # noqa: BLE001 - fail open (full-p-plan §3.3)
            return self._error(t0, exc)
        execu = sum(f["executable"] for f in files)
        cov = sum(f["covered"] for f in files)
        unc = sum(f["uncovered"] for f in files)
        status = SignalStatus.INCONCLUSIVE if execu == 0 else (SignalStatus.PASSED if unc == 0 else SignalStatus.FAILED)
        rep = run.report
        summary = (
            f"changed executable lines {execu}: covered {cov}, uncovered {unc}"
            + (f" ({100.0 * cov / execu:.1f}%)" if execu else "")
            + f"; tests run {rep.tests_run}, failing {len(rep.failing)}"
        )
        sig = self._signal(
            ctx, self.signal_kind, status, config=config, command=cmd,
            coverage=f"{len(files)} changed main files, module suite", findings=files, summary=summary,
            raw_log_path=report_copy,
        )
        return T1Result(
            self.name, "ok", (sig,), wall_seconds=_since(t0),
            detail=f"build {build_s}s, maven {run.wall_seconds}s",
            artifacts={"jacoco_xml": str(report_copy), "maven_log": str(out / "maven.log")},
        )


# --------------------------------------------------------------------------------------------------
# PIT on changed lines
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Mutation:
    source: tuple[str, str]  # (package path, file)
    mutated_class: str
    method: str
    descriptor: str
    line: int
    mutator: str
    status: str
    detected: bool
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "class": self.mutated_class,
            "method": self.method,
            "line": self.line,
            "mutator": self.mutator.rsplit(".", 1)[-1],
            "status": self.status,
            "description": self.description,
        }


def parse_pit_mutations(xml_text: str) -> list[Mutation]:
    root = ET.fromstring(xml_text)
    out: list[Mutation] = []
    for m in root.iter("mutation"):
        cls = m.findtext("mutatedClass") or ""
        pkg = cls.rsplit(".", 1)[0].replace(".", "/") if "." in cls else ""
        out.append(
            Mutation(
                source=(pkg, m.findtext("sourceFile") or ""),
                mutated_class=cls,
                method=m.findtext("mutatedMethod") or "",
                descriptor=m.findtext("methodDescription") or "",
                line=int(m.findtext("lineNumber") or 0),
                mutator=m.findtext("mutator") or "",
                status=m.get("status", ""),
                detected=m.get("detected") == "true",
                description=m.findtext("description") or "",
            )
        )
    return out


def summarize_mutations(mutations: Sequence[Mutation], changed: Mapping[str, Iterable[int]]) -> dict[str, Any]:
    """Counts and score of the mutations on changed lines (score = detected / all on changed lines)."""
    wanted: dict[tuple[str, str], set[int]] = {}
    for path, lines in changed.items():
        k = source_key(path)
        if k:
            wanted.setdefault(k, set()).update(lines)
    on = [m for m in mutations if m.line in wanted.get(m.source, ())]
    by_status: dict[str, int] = {}
    for m in on:
        by_status[m.status] = by_status.get(m.status, 0) + 1
    detected = sum(1 for m in on if m.detected)
    return {
        "total_mutations": len(mutations),
        "on_changed_lines": len(on),
        "killed": by_status.get("KILLED", 0),
        "survived": by_status.get("SURVIVED", 0),
        "no_coverage": by_status.get("NO_COVERAGE", 0),
        "timed_out": by_status.get("TIMED_OUT", 0),
        "other": sum(v for k, v in by_status.items() if k not in ("KILLED", "SURVIVED", "NO_COVERAGE", "TIMED_OUT")),
        "detected": detected,
        "score": round(detected / len(on), 4) if on else None,
        "undetected": [m.to_dict() for m in on if not m.detected][:50],
    }


class PitChangedLinesWorker(_WorkerBase):
    """PIT mutation testing of the changed main classes using only the candidate's changed/added
    test classes (Gson tests are JUnit 4, which PIT supports natively); mutations are filtered to
    changed lines. The pass threshold `min_score` is provisional until P3 calibration.
    """

    name = "pit_changed_lines"
    version = "1.0"
    dispatch = Dispatch.PURCHASABLE
    signal_kind = "pit_changed_lines"

    def __init__(
        self,
        build_cache: BuildCache | None = None,
        *,
        threads: int = 4,
        min_score: float = 0.6,
        timeout_s: float = 1200.0,
        keep_scratch: bool = False,
    ) -> None:
        super().__init__(build_cache, keep_scratch=keep_scratch)
        self.threads = threads
        self.min_score = min_score
        self.timeout_s = timeout_s

    def _test_classes(self, ctx: T1Context) -> list[str]:
        cand = Path(ctx.candidate_workspace)
        return sorted({java_class_of_source(f) for f in ctx.changed_test_files if (cand / f).is_file()} - {None})  # type: ignore[arg-type]

    def applicable(self, ctx: T1Context) -> bool:
        return bool(changed_main_lines(ctx)) and bool(self._test_classes(ctx))

    def _config(self) -> dict[str, Any]:
        return {"pit": PIT_VERSION, "threads": self.threads, "mutators": "DEFAULTS", "min_score": self.min_score}

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        changed = changed_main_lines(ctx)
        tests = self._test_classes(ctx)
        if not changed or not tests:
            return T1Result(self.name, "skipped", detail="needs changed main lines and candidate test classes")
        config = self._config()
        try:
            built = self._cache(ctx).get(ctx.candidate_workspace, ctx.maven_module)
            build_s = _since(t0)
            if not built.ok:
                return self._build_failed(ctx, self.signal_kind, "candidate", built, t0, config)
            out = self._out(ctx)
            ws = scratch_copy(built, out / "ws")
            targets = sorted({java_class_of_source(f) for f in changed} - {None})  # type: ignore[arg-type]
            target_glob = ",".join(t for c in targets for t in (c, f"{c}$*"))
            flags = [
                f"-DtargetClasses={target_glob}",
                f"-DtargetTests={','.join(tests)}",
                "-DoutputFormats=XML",
                "-DtimestampedReports=false",
                f"-Dthreads={self.threads}",
                "-DfailWhenNoMutations=false",
                "-DexportLineCoverage=false",
            ]
            run = run_worker_maven(
                ctx, ws, [f"org.pitest:pitest-maven:{PIT_VERSION}:mutationCoverage"], local_repo=out / "m2",
                log_path=out / "maven.log", extra_flags=flags, timeout_s=self.timeout_s, tool_tail=True,
            )
            mod = ws / ctx.maven_module if ctx.maven_module else ws
            xml_path = mod / "target" / "pit-reports" / "mutations.xml"
            xml_text = None if run.timed_out else read_output_text(ws, xml_path)
            if xml_text is None:
                self._drop(ws)
                sig = self._signal(
                    ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command=run.command_str,
                    coverage="none", summary="timed out" if run.timed_out else f"no mutations.xml (exit {run.exit_code})",
                    raw_log_path=out / "maven.log",
                )
                return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
            report_copy = out / "mutations.xml"
            report_copy.write_text(xml_text, encoding="utf-8")
            summary_d = summarize_mutations(parse_pit_mutations(xml_text), changed)
            self._drop(ws)
        except Exception as exc:  # noqa: BLE001
            return self._error(t0, exc)
        score = summary_d["score"]
        status = (
            SignalStatus.INCONCLUSIVE if score is None
            else SignalStatus.PASSED if score >= self.min_score else SignalStatus.FAILED
        )
        summary = (
            f"mutations on changed lines {summary_d['on_changed_lines']} (of {summary_d['total_mutations']}): "
            f"killed {summary_d['killed']}, survived {summary_d['survived']}, no coverage {summary_d['no_coverage']}, "
            f"timed out {summary_d['timed_out']}; score {score if score is not None else 'n/a'}; tests {','.join(tests)}"
        )
        sig = self._signal(
            ctx, self.signal_kind, status, config=config, command=run.command_str,
            coverage=f"{len(targets)} changed classes x {len(tests)} candidate test classes",
            findings=[summary_d], summary=summary, raw_log_path=report_copy,
        )
        return T1Result(
            self.name, "ok", (sig,), wall_seconds=_since(t0), detail=f"build {build_s}s, maven {run.wall_seconds}s",
            artifacts={"mutations_xml": str(report_copy), "maven_log": str(out / "maven.log")},
        )


# --------------------------------------------------------------------------------------------------
# JFR delta
# --------------------------------------------------------------------------------------------------

JFR_DRIVER_CLASS = "EvohJfrWorkload"
JFR_DRIVER_SOURCE = """\
import org.junit.runner.JUnitCore;
import org.junit.runner.Result;

/**
 * Runs the given JUnit 4 classes in one JVM and prints one JSON line (evoh P3 JFR worker).
 * First argument: an iteration count, or {@code auto:<seconds>} to repeat until that much time
 * has elapsed (calibration).
 */
public final class EvohJfrWorkload {
  public static void main(String[] args) throws Exception {
    boolean auto = args[0].startsWith("auto:");
    double budget = auto ? Double.parseDouble(args[0].substring(5)) : 0;
    int n = auto ? Integer.MAX_VALUE : Integer.parseInt(args[0]);
    Class<?>[] classes = new Class<?>[args.length - 1];
    for (int i = 1; i < args.length; i++) {
      classes[i - 1] = Class.forName(args[i]);
    }
    JUnitCore core = new JUnitCore();
    int run = 0;
    int failed = 0;
    int done = 0;
    long t0 = System.nanoTime();
    while (done < n) {
      Result r = core.run(classes);
      run += r.getRunCount();
      failed += r.getFailureCount();
      done++;
      if (auto && (System.nanoTime() - t0) / 1e9 >= budget) {
        break;
      }
    }
    long t1 = System.nanoTime();
    System.out.println("EVOH_WORKLOAD {\\"iterations\\":" + done + ",\\"seconds\\":" + ((t1 - t0) / 1e9)
        + ",\\"tests_run\\":" + run + ",\\"failures\\":" + failed + "}");
  }
}
"""
# `method-profiling=max` samples every 1 ms. With the default 10/20 ms the sampler kept only ~5-10
# stacks per second of a JUnit workload on this host (stack walks fail and are dropped), versus
# ~80/s at 1 ms; a pure CPU loop gets the nominal 100/s either way.
JFR_SETTINGS = "settings=profile,method-profiling=max"
JFR_PINNED_FLAGS = (
    "-Xms512m",
    "-Xmx512m",
    "-XX:+UseSerialGC",
    "-XX:ActiveProcessorCount=2",
    "-XX:+UnlockDiagnosticVMOptions",
    "-XX:+DebugNonSafepoints",
)


def _frame_class(frame: Mapping[str, Any]) -> str:
    return str(((frame.get("method") or {}).get("type") or {}).get("name") or "").replace("/", ".")


def _frame_method(frame: Mapping[str, Any]) -> str:
    m = frame.get("method") or {}
    return f"{_frame_class(frame)}.{m.get('name', '')}"


def in_classes(class_name: str, roots: Sequence[str]) -> bool:
    return any(class_name == r or class_name.startswith(r + "$") for r in roots)


def aggregate_jfr_events(events: Sequence[Mapping[str, Any]], roots: Sequence[str]) -> dict[str, Any]:
    """CPU samples and allocation weight overall and attributed to `roots` (top-level classes).

    `inclusive`: any frame of the stack is in a root class; `self`: the top frame is.
    """
    cpu_total = cpu_incl = cpu_self = 0
    alloc_total = alloc_incl = 0
    per_method: dict[str, int] = {}
    alloc_method: dict[str, int] = {}
    for ev in events:
        typ = ev.get("type")
        vals = ev.get("values") or {}
        frames = ((vals.get("stackTrace") or {}).get("frames")) or []
        hits = [f for f in frames if in_classes(_frame_class(f), roots)]
        if typ == "jdk.ExecutionSample":
            cpu_total += 1
            if hits:
                cpu_incl += 1
                for meth in {_frame_method(f) for f in hits}:
                    per_method[meth] = per_method.get(meth, 0) + 1
            if frames and in_classes(_frame_class(frames[0]), roots):
                cpu_self += 1
        elif typ == "jdk.ObjectAllocationSample":
            w = int(vals.get("weight") or 0)
            alloc_total += w
            if hits:
                alloc_incl += w
                top = _frame_method(hits[0])
                alloc_method[top] = alloc_method.get(top, 0) + w
    return {
        "cpu_samples": cpu_total,
        "cpu_samples_changed_inclusive": cpu_incl,
        "cpu_samples_changed_self": cpu_self,
        "alloc_bytes": alloc_total,
        "alloc_bytes_changed": alloc_incl,
        "methods_cpu": per_method,
        "methods_alloc": alloc_method,
    }


def compare_repeats(base: Sequence[float], cand: Sequence[float], *, min_rel: float) -> dict[str, Any]:
    """Median delta, per-side relative spread (repeat noise), and a regression flag.

    Flagged only when the candidate median exceeds the base median by `min_rel` and the ranges do
    not overlap (every candidate repeat is worse than every base repeat).
    """
    bm, cm = statistics.median(base), statistics.median(cand)
    noise = max(
        ((max(xs) - min(xs)) / statistics.median(xs)) if statistics.median(xs) else 0.0 for xs in (base, cand)
    )
    rel = (cm - bm) / bm if bm else (math.inf if cm > 0 else 0.0)
    return {
        "base": list(base),
        "candidate": list(cand),
        "base_median": bm,
        "candidate_median": cm,
        "delta": cm - bm,
        "rel_delta": None if math.isinf(rel) else round(rel, 4),
        "noise": round(noise, 4),
        "regression": bool(rel > min_rel and min(cand) > max(base)),
    }


class JfrDeltaWorker(_WorkerBase):
    """JFR profile delta (CPU samples and allocation attributed to the changed classes, plus
    workload wall time), base vs candidate, `repeats` runs each.

    Workload: the candidate's changed/added test classes that also exist in the base build, else
    `<ChangedClass>Test` classes of the base. Both sides run the *base* compiled test classes
    (identical test code; only production code differs), driven `iterations` times in one JVM by
    a tiny JUnit 4 driver so each recording holds a few seconds of samples (Gson's per-class
    suites take ~0.1 s). The iteration count is calibrated once on the base. The test classpath
    comes from the Surefire report of one Maven run on the base copy.
    """

    name = "jfr_delta"
    version = "1.0"
    dispatch = Dispatch.PURCHASABLE
    signal_kind = "jfr_delta"

    def __init__(
        self,
        build_cache: BuildCache | None = None,
        *,
        repeats: int = 3,
        target_seconds: float = 3.0,
        max_iterations: int = 5000,
        min_rel_regression: float = 0.25,
        run_timeout_s: float = 300.0,
        keep_scratch: bool = False,
    ) -> None:
        super().__init__(build_cache, keep_scratch=keep_scratch)
        self.repeats = repeats
        self.target_seconds = target_seconds
        self.max_iterations = max_iterations
        self.min_rel_regression = min_rel_regression
        self.run_timeout_s = run_timeout_s

    def _config(self) -> dict[str, Any]:
        return {
            "repeats": self.repeats,
            "target_seconds": self.target_seconds,
            "jvm_flags": list(JFR_PINNED_FLAGS),
            "jfr_settings": JFR_SETTINGS,
            "min_rel_regression": self.min_rel_regression,
        }

    def applicable(self, ctx: T1Context) -> bool:
        return bool(ctx.changed_main_files)

    def workload(self, ctx: T1Context, base_test_classes: Path) -> tuple[list[str], str]:
        cand = [c for c in (java_class_of_source(f) for f in ctx.changed_test_files) if c]
        picked = sorted(c for c in set(cand) if class_exists(base_test_classes, c))
        if picked:
            return picked, "candidate_changed_tests"
        own = sorted(
            f"{c}Test" for c in {java_class_of_source(f) for f in ctx.changed_main_files} if c and class_exists(base_test_classes, f"{c}Test")
        )
        return own, "tests_of_changed_classes"

    def _java(
        self, ctx: T1Context, args: Sequence[str], log: Path, timeout_s: float, *, cwd: Path,
        readonly: Sequence[Path], writable: Sequence[Path] = (),
    ) -> tuple[int, str, float]:
        """The JDK's `java` on candidate classes, in the kernel sandbox (`readonly` holds the classpath roots)."""
        t = time.monotonic()
        java_home = Path(ctx.toolchain.java_home)
        res = run_untrusted(
            [str(java_home / "bin" / "java"), *args], cwd=cwd, writable=list(writable), readonly=[*readonly, java_home],
            env=jdk_env(java_home), timeout_s=timeout_s, merge_stderr=False,
        )
        if res.timed_out:
            code, text = -1, f"timeout after {timeout_s}s\n{res.output}"
        else:
            code, text = res.exit_code, res.output + res.stderr
        log.write_text(text, encoding="utf-8")
        return code, text, _since(t)

    @staticmethod
    def _workload_line(text: str) -> dict[str, Any] | None:
        for line in text.splitlines():
            if line.startswith("EVOH_WORKLOAD "):
                return json.loads(line.split(" ", 1)[1])
        return None

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        if not ctx.changed_main_files:
            return T1Result(self.name, "skipped", detail="no changed main sources")
        config = self._config()
        try:
            cache = self._cache(ctx)
            base = cache.get(ctx.base_workspace, ctx.maven_module)
            cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
            build_s = _since(t0)
            for which, b in (("base", base), ("candidate", cand)):
                if not b.ok:
                    return self._build_failed(ctx, self.signal_kind, which, b, t0, config)
            tests, origin = self.workload(ctx, base.test_classes_dir)
            if not tests:
                return T1Result(self.name, "skipped", wall_seconds=_since(t0), detail="no workload test classes")
            out = self._out(ctx)
            ws = scratch_copy(base, out / "base-ws")
            mrun = run_worker_maven(
                ctx, ws, ["test"], local_repo=out / "m2", log_path=out / "classpath.log", test_classes=tests,
                timeout_s=self.run_timeout_s,
            )
            mod = ws / ctx.maven_module if ctx.maven_module else ws
            cp = surefire_test_classpath(mod)
            self._drop(ws)
            if not cp:
                sig = self._signal(
                    ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command=mrun.command_str,
                    coverage="none", summary="no test classpath from Surefire", raw_log_path=out / "classpath.log",
                )
                return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
            copy_classes = str(mod / "target" / "classes")
            copy_tests = str(mod / "target" / "test-classes")
            # The classpath comes from a report sandboxed code wrote: keep only jars inside the run's
            # local repository or the toolchain repositories (the only roots mounted below).
            dep_roots = [r for r in ((out / "m2").resolve(), Path(ctx.toolchain.m2_repo).resolve(),
                                     tool_m2(ctx.tool_cache).resolve()) if r.is_dir()]
            deps = [p for p in cp if p not in (copy_classes, copy_tests) and any(is_plain_path(r, Path(p)) for r in dep_roots)]
            junit = [p for p in deps if re.search(r"/junit-4[^/]*\.jar$", p)]
            if not junit:
                sig = self._signal(
                    ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command=mrun.command_str,
                    coverage="none", summary="JUnit 4 not on the test classpath (driver needs JUnitCore)",
                )
                return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
            drv = out / "driver"
            drv.mkdir(exist_ok=True)
            (drv / f"{JFR_DRIVER_CLASS}.java").write_text(JFR_DRIVER_SOURCE, encoding="utf-8")
            java_home = Path(ctx.toolchain.java_home)
            jc = run_untrusted(
                [str(java_home / "bin" / "javac"), "--release", "8", "-nowarn", "-cp", junit[0],
                 "-d", str(drv), str(drv / f"{JFR_DRIVER_CLASS}.java")],
                cwd=drv, writable=[drv], readonly=[*dep_roots, java_home], env=jdk_env(java_home), timeout_s=120,
            )
            if jc.timed_out or jc.exit_code != 0:
                raise RuntimeError(f"JFR driver javac failed (exit {jc.exit_code}): {jc.output[-400:]}")

            def classpath(side: BuiltWorkspace) -> str:
                return os.pathsep.join([str(drv), str(base.test_classes_dir), str(side.classes_dir), *deps])

            def cp_roots(side: BuiltWorkspace) -> list[Path]:
                return [drv, base.test_classes_dir, side.classes_dir, *dep_roots]

            # Calibrate the iteration count on the base (no recording): as many as fit in target_seconds.
            code, text, _ = self._java(
                ctx, [*JFR_PINNED_FLAGS, "-cp", classpath(base), JFR_DRIVER_CLASS, f"auto:{self.target_seconds}", *tests],
                out / "calibrate.log", self.run_timeout_s, cwd=drv, readonly=cp_roots(base),
            )
            cal = self._workload_line(text)
            if code != 0 or cal is None:
                sig = self._signal(
                    ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command="java EvohJfrWorkload 1",
                    coverage="none", summary=f"workload calibration failed (exit {code})", raw_log_path=out / "calibrate.log",
                )
                return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
            iterations = max(1, min(self.max_iterations, int(cal["iterations"])))
            roots = sorted({c for c in (java_class_of_source(f) for f in ctx.changed_main_files) if c})
            samples: dict[str, list[dict[str, Any]]] = {"base": [], "candidate": []}
            for r in range(self.repeats):
                for side, b in (("base", base), ("candidate", cand)):
                    rec = out / f"{side}-{r}.jfr"
                    rec.unlink(missing_ok=True)
                    rec_dir = out / f"{side}-{r}.jfr.d"  # the run's only writable path
                    shutil.rmtree(rec_dir, ignore_errors=True)
                    rec_dir.mkdir()
                    code, text, wall = self._java(
                        ctx,
                        [f"-XX:StartFlightRecording=filename={rec_dir / 'recording.jfr'},{JFR_SETTINGS},dumponexit=true",
                         *JFR_PINNED_FLAGS, "-cp", classpath(b), JFR_DRIVER_CLASS, str(iterations), *tests],
                        out / f"{side}-{r}.log", self.run_timeout_s, cwd=drv, readonly=cp_roots(b), writable=[rec_dir],
                    )
                    copied = copy_output_file(rec_dir, rec_dir / "recording.jfr", rec)
                    shutil.rmtree(rec_dir, ignore_errors=True)
                    w = self._workload_line(text)
                    if code != 0 or w is None or not copied:
                        sig = self._signal(
                            ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command="java -XX:StartFlightRecording ...",
                            coverage="none", summary=f"{side} repeat {r} failed (exit {code})", raw_log_path=out / f"{side}-{r}.log",
                        )
                        return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
                    agg = self._aggregate(ctx, rec, roots)
                    samples[side].append({**agg, "workload_seconds": w["seconds"], "jvm_wall_seconds": wall,
                                          "tests_run": w["tests_run"], "failures": w["failures"]})
                    if not self.keep_scratch:
                        rec.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            return self._error(t0, exc)
        metrics = {
            name: compare_repeats([s[name] for s in samples["base"]], [s[name] for s in samples["candidate"]], min_rel=self.min_rel_regression)
            for name in ("workload_seconds", "cpu_samples_changed_inclusive", "alloc_bytes_changed")
        }
        hot = self._hot_methods(samples)
        regressions = [k for k, v in metrics.items() if v["regression"]]
        fails = {s: [x["failures"] for x in samples[s]] for s in samples}
        reached = any(
            x["cpu_samples_changed_inclusive"] or x["alloc_bytes_changed"] for side in samples.values() for x in side
        )
        status = (
            SignalStatus.FAILED if regressions
            else SignalStatus.PASSED if reached
            else SignalStatus.INCONCLUSIVE  # the workload never sampled the changed classes
        )
        summary = (
            f"workload {','.join(t.rsplit('.', 1)[-1] for t in tests)} x{iterations} ({origin}); "
            + "; ".join(
                f"{k} {v['base_median']:.4g}->{v['candidate_median']:.4g} ({'n/a' if v['rel_delta'] is None else f'{100 * v['rel_delta']:+.1f}%'}, noise {100 * v['noise']:.0f}%)"
                for k, v in metrics.items()
            )
            + (f"; regressions: {','.join(regressions)}" if regressions else "")
            + ("" if reached else "; no CPU or allocation sample in the changed classes")
        )
        findings = [{"metric": k, **v} for k, v in metrics.items()] + [
            {"hot_methods": hot, "iterations": iterations, "workload": tests, "workload_origin": origin, "test_failures": fails}
        ]
        artifacts_path = out / "jfr_delta.json"
        artifacts_path.write_text(json.dumps({"samples": samples, "metrics": metrics}, indent=1, default=str) + "\n", encoding="utf-8")
        sig = self._signal(
            ctx, self.signal_kind, status, config=config, command=f"java -XX:StartFlightRecording={JFR_SETTINGS} EvohJfrWorkload; jfr print --json",
            coverage=f"{len(tests)} workload classes, {self.repeats} repeats per side", findings=findings, summary=summary,
            raw_log_path=artifacts_path,
        )
        return T1Result(
            self.name, "ok", (sig,), wall_seconds=_since(t0), detail=f"build {build_s}s, iterations {iterations}",
            artifacts={"jfr_delta": str(artifacts_path)},
        )

    def _aggregate(self, ctx: T1Context, rec: Path, roots: Sequence[str]) -> dict[str, Any]:
        java_home = Path(ctx.toolchain.java_home)
        jfr = java_home / "bin" / "jfr"
        cmd = [str(jfr), "print", "--json", "--stack-depth", "32", "--events", "jdk.ExecutionSample,jdk.ObjectAllocationSample", str(rec)]
        # The recording was written by candidate code: parse it in the sandbox too.
        res = run_untrusted(cmd, cwd=Path("/tmp"), writable=[], readonly=[rec, java_home], env=jdk_env(java_home),
                            timeout_s=300, merge_stderr=False)
        if res.timed_out or res.exit_code != 0:
            raise RuntimeError(f"jfr print failed (exit {res.exit_code}): {res.stderr[-400:]}")
        events = json.loads(res.output).get("recording", {}).get("events", [])
        return aggregate_jfr_events(events, roots)

    @staticmethod
    def _hot_methods(samples: Mapping[str, Sequence[Mapping[str, Any]]], top: int = 10) -> list[dict[str, Any]]:
        def med(side: str, key: str, meth: str) -> float:
            return statistics.median([s[key].get(meth, 0) for s in samples[side]])

        meths = {m for side in samples for s in samples[side] for m in s["methods_cpu"]}
        rows = [
            {"method": m, "cpu_base": med("base", "methods_cpu", m), "cpu_candidate": med("candidate", "methods_cpu", m),
             "alloc_base": med("base", "methods_alloc", m), "alloc_candidate": med("candidate", "methods_alloc", m)}
            for m in meths
        ]
        rows.sort(key=lambda r: -max(r["cpu_base"], r["cpu_candidate"]))
        return rows[:top]


# --------------------------------------------------------------------------------------------------
# Animal Sniffer
# --------------------------------------------------------------------------------------------------

_ANIMAL_ERROR_RE = re.compile(r"^\[ERROR\] (?P<file>\S+?\.java):(?P<line>\d+)(?::\d+)?: Undefined reference: (?P<sig>.+?)\s*$")


@dataclass(frozen=True)
class AnimalSnifferConfig:
    version: str
    execution_id: str
    signature: str  # groupId:artifactId:version


def find_animal_sniffer_config(workspace: Path) -> AnimalSnifferConfig | None:
    """The project's configured animal-sniffer-maven-plugin execution (version, id, signature)."""
    for pom in [Path(workspace) / "pom.xml", *sorted(Path(workspace).glob("*/pom.xml"))]:
        if not pom.is_file():
            continue
        try:
            root = ET.parse(pom).getroot()
        except ET.ParseError:
            continue
        ns = {"m": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
        q = (lambda t: f"m:{t}") if ns else (lambda t: t)
        for plugin in root.iter(root.tag.split("}")[0] + "}plugin" if ns else "plugin"):
            if (plugin.findtext(q("artifactId"), namespaces=ns) or "").strip() != "animal-sniffer-maven-plugin":
                continue
            version = (plugin.findtext(q("version"), namespaces=ns) or "").strip()
            for ex in plugin.iter(root.tag.split("}")[0] + "}execution" if ns else "execution"):
                sig = ex.find(f".//{q('signature')}", ns)
                if sig is None:
                    continue
                coords = ":".join((sig.findtext(q(t), namespaces=ns) or "").strip() for t in ("groupId", "artifactId", "version"))
                ex_id = (ex.findtext(q("id"), namespaces=ns) or "default").strip()
                if version:
                    return AnimalSnifferConfig(version, ex_id, coords)
    return None


def parse_animal_sniffer(output: str, workspace_root: Path | str) -> list[NormalizedFinding]:
    """`Undefined reference` errors as findings keyed by (source class, referenced signature)."""
    prefix = str(workspace_root).rstrip("/") + "/"
    out: list[NormalizedFinding] = []
    for line in output.splitlines():
        m = _ANIMAL_ERROR_RE.match(line)
        if not m:
            continue
        path = m.group("file")
        rel = path[len(prefix):] if path.startswith(prefix) else path
        cls = java_class_of_source(rel) or Path(rel).stem
        out.append(
            NormalizedFinding(
                analyzer="animal_sniffer", rule="undefined_reference", symbol=cls, file_path=rel,
                normalized_code=m.group("sig"), line=int(m.group("line")), severity="error",
                message=f"Undefined reference: {m.group('sig')}",
            )
        )
    return out


class AnimalSnifferWorker(_WorkerBase):
    """The project's configured Animal Sniffer signature check (Gson: Android API 24), run in
    isolation on copies of the base and candidate builds; only violations new in the candidate
    count. Dispatch ALWAYS: one plugin goal per side, no compilation (a few seconds).
    """

    name = "animal_sniffer"
    version = "1.0"
    dispatch = Dispatch.ALWAYS
    signal_kind = "animal_sniffer"

    def __init__(
        self,
        build_cache: BuildCache | None = None,
        *,
        baseline_cache_dir: Path | None = None,
        timeout_s: float = 300.0,
        keep_scratch: bool = False,
    ) -> None:
        super().__init__(build_cache, keep_scratch=keep_scratch)
        self.baseline_cache_dir = baseline_cache_dir
        self.timeout_s = timeout_s

    def applicable(self, ctx: T1Context) -> bool:
        return bool(ctx.changed_main_files) and find_animal_sniffer_config(Path(ctx.candidate_workspace)) is not None

    def _check(self, ctx: T1Context, built: BuiltWorkspace, cfg: AnimalSnifferConfig, dest: Path) -> tuple[MavenRun, list[NormalizedFinding]]:
        ws = scratch_copy(built, dest / "ws")
        goal = f"org.codehaus.mojo:animal-sniffer-maven-plugin:{cfg.version}:check@{cfg.execution_id}"
        run = run_worker_maven(
            ctx, ws, [goal], local_repo=dest / "m2", log_path=dest / "maven.log", timeout_s=self.timeout_s, tool_tail=True,
        )
        findings = parse_animal_sniffer(run.output, ws)
        self._drop(ws)
        return run, findings

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        cfg = find_animal_sniffer_config(Path(ctx.candidate_workspace))
        if not ctx.changed_main_files or cfg is None:
            return T1Result(self.name, "skipped", detail="no changed main sources or no animal-sniffer configuration")
        config = {"plugin": f"animal-sniffer-maven-plugin:{cfg.version}", "execution": cfg.execution_id, "signature": cfg.signature}
        try:
            cache = self._cache(ctx)
            base = cache.get(ctx.base_workspace, ctx.maven_module)
            cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
            build_s = _since(t0)
            for which, b in (("base", base), ("candidate", cand)):
                if not b.ok:
                    return self._build_failed(ctx, self.signal_kind, which, b, t0, config)
            out = self._out(ctx)
            bcache = DifferentialBaselineCache(self.baseline_cache_dir or (Path(ctx.work_dir) / "baselines"))
            analyzer_version = f"{self.version}|{cfg.version}|{cfg.execution_id}|{cfg.signature}"
            base_findings = bcache.get(base.source_fingerprint, self.name, analyzer_version)
            if base_findings is None:
                brun, base_findings = self._check(ctx, base, cfg, out / "base")
                if brun.timed_out or (brun.exit_code != 0 and not base_findings):
                    sig = self._signal(
                        ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command=brun.command_str,
                        coverage="none", summary=f"base check did not run (exit {brun.exit_code})", raw_log_path=out / "base" / "maven.log",
                    )
                    return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
                bcache.put(base.source_fingerprint, self.name, analyzer_version, base_findings)
            crun, cand_findings = self._check(ctx, cand, cfg, out / "candidate")
        except Exception as exc:  # noqa: BLE001
            return self._error(t0, exc)
        if crun.timed_out or (crun.exit_code != 0 and not cand_findings):
            sig = self._signal(
                ctx, self.signal_kind, SignalStatus.INCONCLUSIVE, config=config, command=crun.command_str,
                coverage="none", summary=f"candidate check did not run (exit {crun.exit_code})",
                raw_log_path=out / "candidate" / "maven.log",
            )
            return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=sig.summary)
        diff = diff_findings(base_findings, cand_findings)
        new = list(diff.new_findings)
        status = SignalStatus.FAILED if new else SignalStatus.PASSED
        summary = (
            f"signature {cfg.signature}: new {len(new)}, resolved {len(diff.resolved_findings)}, "
            f"pre-existing {len(diff.unchanged_findings) + len(diff.moved_findings)}"
            + ("; " + "; ".join(f"{f.symbol}: {f.normalized_code}" for f in new[:3]) if new else "")
        )
        sig = self._signal(
            ctx, self.signal_kind, status, config=config, command=crun.command_str,
            coverage=f"module classes vs {cfg.signature}", findings=[f.to_dict() for f in new], summary=summary,
            raw_log_path=out / "candidate" / "maven.log",
        )
        return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=f"build {build_s}s")


# --------------------------------------------------------------------------------------------------
# SpotBugs + Find-Security-Bugs spike
# --------------------------------------------------------------------------------------------------


def parse_spotbugs_xml(xml_text: str) -> tuple[list[NormalizedFinding], dict[str, Any]]:
    """BugInstances as findings normalized by bug type + class + method (never line)."""
    root = ET.fromstring(xml_text)
    out: list[NormalizedFinding] = []
    for bug in root.iter("BugInstance"):
        typ = bug.get("type", "")
        cls_el = bug.find("Class")
        meth_el = bug.find("Method")
        cls = cls_el.get("classname", "") if cls_el is not None else ""
        meth = meth_el.get("name", "") if meth_el is not None else ""
        line_el = bug.find("SourceLine")
        line = int(line_el.get("start", "0") or 0) if line_el is not None else None
        msg = bug.findtext("LongMessage") or bug.findtext("ShortMessage") or ""
        out.append(
            NormalizedFinding(
                analyzer="spotbugs", rule=typ, symbol=f"{cls}#{meth}" if meth else cls,
                file_path=cls, normalized_code=f"{typ}|{cls}|{meth}", line=line,
                severity={"1": "high", "2": "medium", "3": "low"}.get(bug.get("priority", ""), "low"),
                message=msg[:300],
            )
        )
    errors = root.find("Errors")
    meta = {
        "missing_classes": int(errors.get("missingClasses", "0")) if errors is not None else 0,
        "analysis_errors": int(errors.get("errors", "0")) if errors is not None else 0,
    }
    return out, meta


class SpotBugsSpikeWorker(_WorkerBase):
    """SpotBugs + Find-Security-Bugs on the changed classes only (`-onlyAnalyze`), base vs
    candidate; differential findings keyed by bug type + class + method. SPIKE until its go/no-go
    (baseline reproduces across 2 runs; one run < 2 min) is recorded in `work/evoh-p-track/p3/`.
    """

    name = "spotbugs_spike"
    version = "1.0"
    dispatch = Dispatch.SPIKE
    signal_kind = "spotbugs_delta"

    def __init__(
        self,
        build_cache: BuildCache | None = None,
        *,
        effort: str = "max",
        threshold: str = "low",
        timeout_s: float = 300.0,
        keep_scratch: bool = False,
    ) -> None:
        super().__init__(build_cache, keep_scratch=keep_scratch)
        self.effort = effort
        self.threshold = threshold
        self.timeout_s = timeout_s

    def _paths(self, ctx: T1Context) -> tuple[Path, Path]:
        root = Path(ctx.tool_cache)
        return root / f"spotbugs-{SPOTBUGS_VERSION}" / "lib" / "spotbugs.jar", root / "downloads" / f"findsecbugs-plugin-{FINDSECBUGS_VERSION}.jar"

    def applicable(self, ctx: T1Context) -> bool:
        jar, fsb = self._paths(ctx)
        return bool(ctx.changed_main_files) and jar.is_file() and fsb.is_file()

    def analyze(self, ctx: T1Context, built: BuiltWorkspace, classes: Sequence[str], out_xml: Path) -> tuple[list[NormalizedFinding], dict[str, Any]]:
        """SpotBugs on candidate class files in the kernel sandbox; the report goes to a private directory."""
        jar, fsb = self._paths(ctx)
        java_home = Path(ctx.toolchain.java_home)
        sbx_out = out_xml.with_name(out_xml.name + ".d")
        shutil.rmtree(sbx_out, ignore_errors=True)
        sbx_out.mkdir(parents=True)
        raw_xml = sbx_out / out_xml.name
        cmd = [
            str(java_home / "bin" / "java"), "-Xmx1g", "-jar", str(jar), "-textui",
            "-xml:withMessages", "-output", str(raw_xml), f"-effort:{self.effort}", f"-{self.threshold}",
            "-pluginList", str(fsb), "-onlyAnalyze", ",".join(classes), str(built.classes_dir),
        ]
        t = time.monotonic()
        try:
            res = run_untrusted(
                cmd, cwd=sbx_out, writable=[sbx_out], readonly=[jar.resolve().parent.parent, fsb, built.classes_dir, java_home],
                env=jdk_env(java_home), timeout_s=self.timeout_s, merge_stderr=False,
            )
            wall = _since(t)
            out_xml.unlink(missing_ok=True)
            if not copy_output_file(sbx_out, raw_xml, out_xml):
                raise RuntimeError(f"spotbugs produced no report (exit {res.exit_code}): {res.stderr[-400:]}")
        finally:
            shutil.rmtree(sbx_out, ignore_errors=True)
        findings, meta = parse_spotbugs_xml(out_xml.read_text(encoding="utf-8"))
        return findings, {**meta, "wall_seconds": wall, "exit_code": res.exit_code, "command": " ".join(cmd[:4] + ["..."])}

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        if not self.applicable(ctx):
            return T1Result(self.name, "skipped", detail="no changed main sources or SpotBugs not in the tool cache")
        config = {"spotbugs": SPOTBUGS_VERSION, "findsecbugs": FINDSECBUGS_VERSION, "effort": self.effort, "threshold": self.threshold}
        try:
            cache = self._cache(ctx)
            base = cache.get(ctx.base_workspace, ctx.maven_module)
            cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
            build_s = _since(t0)
            for which, b in (("base", base), ("candidate", cand)):
                if not b.ok:
                    return self._build_failed(ctx, self.signal_kind, which, b, t0, config)
            out = self._out(ctx)
            bm, _ = run_javap_sandboxed(ctx.toolchain.java_home, base.classes_dir)
            cm, _ = run_javap_sandboxed(ctx.toolchain.java_home, cand.classes_dir)
            base_classes = sorted(classes_of_sources(bm, ctx.changed_main_files))
            cand_classes = sorted(classes_of_sources(cm, ctx.changed_main_files))
            bf, bmeta = self.analyze(ctx, base, base_classes, out / "base.xml") if base_classes else ([], {"wall_seconds": 0.0})
            cf, cmeta = self.analyze(ctx, cand, cand_classes, out / "candidate.xml") if cand_classes else ([], {"wall_seconds": 0.0})
        except Exception as exc:  # noqa: BLE001
            return self._error(t0, exc)
        diff = diff_findings(bf, cf)
        new = list(diff.new_findings)
        status = SignalStatus.FAILED if new else SignalStatus.PASSED
        summary = (
            f"changed classes {len(cand_classes)}: new {len(new)}, resolved {len(diff.resolved_findings)}, "
            f"pre-existing {len(diff.unchanged_findings) + len(diff.moved_findings)}"
            + ("; " + "; ".join(f"{f.rule} {f.symbol}" for f in new[:3]) if new else "")
        )
        sig = self._signal(
            ctx, self.signal_kind, status, config=config, command=str(cmeta.get("command", "spotbugs")),
            coverage=f"{len(cand_classes)} classes of changed sources (-onlyAnalyze)",
            findings=[f.to_dict() for f in new], summary=summary, raw_log_path=out / "candidate.xml",
        )
        return T1Result(
            self.name, "ok", (sig,), wall_seconds=_since(t0),
            detail=f"build {build_s}s, spotbugs base {bmeta['wall_seconds']}s cand {cmeta['wall_seconds']}s",
            artifacts={"base_xml": str(out / "base.xml"), "candidate_xml": str(out / "candidate.xml")},
        )


# --------------------------------------------------------------------------------------------------
# JBMC spike
# --------------------------------------------------------------------------------------------------

_JBMC_PROP_RE = re.compile(r"^\[(?P<id>[^\]]+)\] (?:line (?P<line>\d+) )?(?P<desc>.*): (?P<status>SUCCESS|FAILURE|UNKNOWN|ERROR)$")
JBMC_CHECK_CLASSES = ("null-pointer-exception", "array-index-out-of-bounds", "bad-dynamic-cast", "array-create-negative-size")


def parse_jbmc_properties(output: str) -> list[dict[str, Any]]:
    """Property results `[java::Cls.m:(desc)V.null-pointer-exception.3] line 12 ...: FAILURE`."""
    out: list[dict[str, Any]] = []
    for line in output.splitlines():
        m = _JBMC_PROP_RE.match(line.strip())
        if not m:
            continue
        pid = m.group("id")
        parts = pid.rsplit(".", 2)  # descriptors use '/', so the last two dots delimit class and index
        function, prop_class = (parts[0], parts[1]) if len(parts) == 3 else (pid, pid)
        out.append(
            {"id": pid, "function": function, "property": prop_class, "line": int(m.group("line") or 0),
             "description": m.group("desc"), "status": m.group("status")}
        )
    return out


def jbmc_failure_keys(props: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], int]:
    """(function, check class) -> failing property count, for the exception classes we check."""
    out: dict[tuple[str, str], int] = {}
    for p in props:
        if p["status"] != "FAILURE":
            continue
        cls = next((c for c in JBMC_CHECK_CLASSES if p["property"].startswith(c)), None)
        if cls is None:
            continue
        k = (p["function"], cls)
        out[k] = out.get(k, 0) + 1
    return out


def method_class(method_key: str) -> str:
    """`com.x.Foo$Bar.m:(I)V` -> `com.x.Foo$Bar`."""
    return method_key.split(":", 1)[0].rsplit(".", 1)[0]


def short_method(method_key: str) -> str:
    """`com.x.Foo.m:(I)V` -> `Foo.m`."""
    head = method_key.split(":", 1)[0]
    cls, _, name = head.rpartition(".")
    return f"{cls.rsplit('.', 1)[-1]}.{name}"


class JbmcSpikeWorker(_WorkerBase):
    """JBMC bounded exception-freedom (null pointer, array index, class cast) on changed methods,
    base vs candidate. SPIKE until its go/no-go (>= 3 corpus methods in <= 60 s each, results
    stable across 2 runs) is recorded in `work/evoh-p-track/p3/`.

    `unwind=2`: on `JsonReader.skipQuotedValue` (gson-7dd3383124) unwind 1/2/3/5 took 0.8 s / 7 s /
    76 s / >120 s, so the bound, not the method size, decides cost. Inputs are assumed non-null and
    uncaught-exception checks are off (explicit `throw`s are API behavior), leaving JBMC's
    null-pointer, array-bounds and cast checks. `this` and its fields are nondet, so absolute
    failures are mostly spurious; only the base-vs-candidate difference is reported.
    """

    name = "jbmc_spike"
    version = "1.0"
    dispatch = Dispatch.SPIKE
    signal_kind = "jbmc_exception_delta"

    def __init__(
        self,
        build_cache: BuildCache | None = None,
        *,
        max_methods: int = 3,
        unwind: int = 2,
        timeout_s: float = 60.0,
        keep_scratch: bool = False,
    ) -> None:
        super().__init__(build_cache, keep_scratch=keep_scratch)
        self.max_methods = max_methods
        self.unwind = unwind
        self.timeout_s = timeout_s

    def _jbmc(self, ctx: T1Context) -> Path:
        return Path(ctx.tool_cache) / f"cbmc-{CBMC_VERSION}" / "usr" / "bin" / "jbmc"

    def applicable(self, ctx: T1Context) -> bool:
        return bool(changed_main_lines(ctx)) and self._jbmc(ctx).is_file()

    def jbmc_args(self, classpath: str, cls: str, function: str) -> list[str]:
        return [
            cls.split("$", 1)[0], "--classpath", classpath, "--function", function,
            "--unwind", str(self.unwind), "--max-nondet-string-length", "16", "--java-max-vla-length", "32",
            "--max-nondet-array-length", "8", "--disable-uncaught-exception-check", "--java-assume-inputs-non-null",
        ]

    def check(self, ctx: T1Context, classes_dir: Path, method_key: str, log: Path) -> dict[str, Any]:
        """JBMC on one candidate method, in the kernel sandbox (class files and the tool read-only)."""
        cls = method_class(method_key)
        cmd = [str(self._jbmc(ctx)), *self.jbmc_args(str(classes_dir), cls, method_key)]
        t = time.monotonic()
        res = run_untrusted(
            cmd, cwd=Path("/tmp"), writable=[], readonly=[Path(ctx.tool_cache) / f"cbmc-{CBMC_VERSION}", classes_dir],
            env=tool_env(), timeout_s=self.timeout_s, merge_stderr=False,
        )
        if res.timed_out:
            text, code, timed_out = res.output + "\n<timeout>", -1, True
        else:
            text, code, timed_out = res.output + res.stderr, res.exit_code, False
        wall = _since(t)
        log.write_text(f"$ {' '.join(cmd)}\n\n{text}", encoding="utf-8")
        props = parse_jbmc_properties(text)
        verdict = (
            "timeout" if timed_out
            else "successful" if "VERIFICATION SUCCESSFUL" in text
            else "failed" if "VERIFICATION FAILED" in text
            else "error"
        )
        reason = re.search(r"^Reason: (.*)$", text, re.M) if verdict == "error" else None
        return {
            "method": method_key, "verdict": verdict, "exit_code": code, "wall_seconds": wall,
            "properties": len(props), "failures": {f"{k[0]}|{k[1]}": v for k, v in jbmc_failure_keys(props).items()},
            **({"error": reason.group(1)[:300]} if reason else {}),
        }

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        if not self.applicable(ctx):
            return T1Result(self.name, "skipped", detail="no changed main lines or JBMC not in the tool cache")
        config = {"cbmc": CBMC_VERSION, "unwind": self.unwind, "timeout_s": self.timeout_s, "max_methods": self.max_methods,
                  "checks": list(JBMC_CHECK_CLASSES)}
        try:
            cache = self._cache(ctx)
            base = cache.get(ctx.base_workspace, ctx.maven_module)
            cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
            build_s = _since(t0)
            for which, b in (("base", base), ("candidate", cand)):
                if not b.ok:
                    return self._build_failed(ctx, self.signal_kind, which, b, t0, config)
            out = self._out(ctx)
            changed = changed_main_lines(ctx)
            cm, _ = run_javap_sandboxed(ctx.toolchain.java_home, cand.classes_dir, line_tables=True)
            bm, _ = run_javap_sandboxed(ctx.toolchain.java_home, base.classes_dir)
            methods = sorted(changed_methods(cm, changed).items(), key=lambda kv: (-len(kv[1]), kv[0]))[: self.max_methods]
            results: list[dict[str, Any]] = []
            for i, (mk, lines) in enumerate(methods):
                cls = method_class(mk)
                name_desc = mk[len(cls) + 1:]
                bcls = bm.get(cls)
                in_base = bcls is not None and any(f"{m.name}:{m.descriptor}" == name_desc for m in bcls.members)
                r_c = self.check(ctx, cand.classes_dir, mk, out / f"m{i}-candidate.log")
                r_b = self.check(ctx, base.classes_dir, mk, out / f"m{i}-base.log") if in_base else None
                new = sorted(set(r_c["failures"]) - set((r_b or {}).get("failures", {}))) if r_b else sorted(r_c["failures"])
                results.append({"method": mk, "changed_lines": lines, "in_base": in_base, "candidate": r_c, "base": r_b, "new_failures": new})
        except Exception as exc:  # noqa: BLE001
            return self._error(t0, exc)
        decided = [r for r in results if r["candidate"]["verdict"] in ("successful", "failed") and (r["base"] is None or r["base"]["verdict"] in ("successful", "failed"))]
        new_total = sum(len(r["new_failures"]) for r in decided)
        status = (
            SignalStatus.INCONCLUSIVE if not decided
            else SignalStatus.FAILED if new_total else SignalStatus.PASSED
        )
        summary = (
            f"changed methods {len(results)} (decided {len(decided)}): new failing checks {new_total}; "
            + ", ".join(f"{short_method(r['method'])}={r['candidate']['verdict']}/{r['candidate']['wall_seconds']}s" for r in results[:5])
        )
        path = out / "jbmc.json"
        path.write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
        sig = self._signal(
            ctx, self.signal_kind, status, config=config, command=f"jbmc --function <method> --unwind {self.unwind} ...",
            coverage=f"{len(decided)}/{len(results)} changed methods decided", findings=results, summary=summary, raw_log_path=path,
        )
        return T1Result(self.name, "ok", (sig,), wall_seconds=_since(t0), detail=f"build {build_s}s", artifacts={"jbmc": str(path)})
