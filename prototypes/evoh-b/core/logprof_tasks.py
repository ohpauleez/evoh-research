"""Log- and profiling-heavy task generator (full-p-plan §4.2; the RQ-A2 `rlm_query` stratum).

Deterministic and documented: every task comes from a hand-written template in a templates directory
(`--templates-dir`; `supply_data/gson/logprof_templates/` holds the set written for Gson), applied mechanically
to that repository's pinned HEAD (`--repo`, named `--repo-name`, Maven module `--module`). No model calls.

A template holds:

- `inject.patch`: the defect, a unified diff applied to HEAD (`git apply`, strict context);
- `HiddenTest.java`: the hidden reference test class (added by `hidden/reference_tests.patch`);
- `Workload.java` (optional): a driver compiled against the injected classes whose output becomes
  workspace evidence (timing tables, JFR recordings, application logs);
- `brief.md`: the symptom description and evidence pointers (no localization);
- `template.json`: kind, production files, hidden test, time bound, visible-suite expectation,
  workload runs or the Maven-log artifact.

Kinds (`validation_summary.kind`):

- `slowdown`: an algorithmic slowdown in a hot path; `perf/timing.txt` (benchmark table) and a
  JFR recording under `perf/`; the hidden test checks the functional result under a JUnit
  timeout of `timing_bound_s` (default 10 s);
- `profile_guided`: the same, but the only evidence is `profile.jfr` of a service-like workload;
- `buried_log`: a functional defect whose evidence is a long saved log: an application log of
  thousands of lines (`variant=application_log`) or the full Maven output and Surefire reports of
  a red CI run with many cascading failures (`variant=cascading_surefire`).

Gates (rejections are recorded with the reason):

1. the injection applies and compiles under the project's own compiler settings (Error Prone,
   `failOnWarning`): otherwise `injection_does_not_compile`;
2. `supply_common.validate_states` 3x: start (HEAD + injection) + hidden test fails for the right
   reason; solution (HEAD) + hidden test passes;
3. timing tasks: every timed test fails on start with `TestTimedOutException`, and on the solution
   the slowest timed test takes at most `bound / 10` in every run (`timing_margin_insufficient`);
4. visible suite (T0 baseline, computed into `<bundle>/t0_baseline`): `unchanged` templates must
   add no visible failure over HEAD's own baseline (`visible_tests_fail_on_start`); cascading
   templates need at least `min_visible_failures` (`too_few_visible_failures`).

JFR recordings are scrubbed to a whitelist of profiling events (`JFR_EVENTS`), so no environment
variables, system properties, command lines or process lists reach the workspace; Maven logs and
Surefire reports are path-sanitized and lose their `<properties>` blocks.

Usage (zero spend, offline Maven):

    python -m core.logprof_tasks --templates-dir DIR --repo REPO --repo-name NAME --module MODULE \
        --out TASKS_ROOT --supply-dir SUPPLY_DIR --parallel 4
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .mining import _BRIEF_RULES, describe_toolchain, render_environment_section
from .signals import run_maven
from .supply_common import (
    MAX_MAVEN_PARALLEL,
    REPO_ROOT,
    SupplyRecorder,
    add_supply_args,
    base_validation_summary,
    clone_tree,
    export_tree,
    git,
    git_apply,
    precompute_t0_baseline,
    rebase_tree,
    registry_rows,
    rejected_rows,
    resolve_sha,
    validate_states,
    worktree_patch,
    write_bundle,
)
from .tasks import JavaToolchain, PreparedJavaTask, discover_java_toolchain, extract_maven_failure_excerpt

LOGPROF_VERSION = "evoh.logprof.v1"
SOURCE = "logprof"
KINDS = ("slowdown", "profile_guided", "buried_log")
JFR_EVENTS = (
    "jdk.ExecutionSample",
    "jdk.NativeMethodSample",
    "jdk.ObjectAllocationSample",
    "jdk.GarbageCollection",
    "jdk.YoungGarbageCollection",
    "jdk.OldGarbageCollection",
    "jdk.GCPhasePause",
    "jdk.GCHeapSummary",
    "jdk.CPULoad",
    "jdk.ThreadCPULoad",
    "jdk.JavaMonitorEnter",
    "jdk.ThreadPark",
    "jdk.Compilation",
)
_HEADERS = {
    "slowdown": "# Task (performance regression)",
    "profile_guided": "# Task (performance regression, profile attached)",
    "application_log": "# Task (production incident)",
    "cascading_surefire": "# Task (CI failure)",
}


@dataclass(frozen=True)
class LogprofTemplate:
    key: str
    kind: str
    variant: str
    title: str
    easy_summary: str
    main_files: tuple[str, ...]
    hidden_test_path: str
    hidden_test_class: str
    timing_bound_s: float | None
    visible: str
    min_visible_failures: int
    workload: Mapping[str, Any] | None
    maven_log: Mapping[str, Any] | None
    directory: Path
    repository: str

    @property
    def task_id(self) -> str:
        return f"{self.repository}-logprof-{self.key}"

    def read(self, name: str) -> str:
        return (self.directory / name).read_text(encoding="utf-8")

    @property
    def content_hash(self) -> str:
        h = hashlib.sha256()
        for p in sorted(self.directory.iterdir()):
            if p.is_file():
                h.update(p.name.encode())
                h.update(p.read_bytes())
        return h.hexdigest()

    @property
    def synthetic_sha(self) -> str:
        """Stable 40-hex identity (keeps tasks in separate assignment groups; no real commit)."""
        return hashlib.sha1(f"logprof:{self.key}:{self.content_hash}".encode()).hexdigest()


def load_templates(directory: Path, only: Sequence[str] = (), *, repository: str, module: str | None = None,
                   include_disabled: bool = False) -> list[LogprofTemplate]:
    """Templates in key order, for tasks of `repository` (`<repository>-logprof-<key>`). A template with a
    `disabled` reason (kept for provenance) is skipped unless `include_disabled` or it is named in `only`.
    With `module`, every production file and hidden test must lie in that Maven module."""
    out: list[LogprofTemplate] = []
    for d in sorted(Path(directory).iterdir()):
        meta_path = d / "template.json"
        if not meta_path.is_file():
            continue
        m = json.loads(meta_path.read_text(encoding="utf-8"))
        if only and m["key"] not in only:
            continue
        if m.get("disabled") and not include_disabled and m["key"] not in only:
            continue
        if m["kind"] not in KINDS:
            raise ValueError(f"{d.name}: unknown kind {m['kind']!r}")
        for required in ("inject.patch", "HiddenTest.java", "brief.md"):
            if not (d / required).is_file():
                raise ValueError(f"{d.name}: missing {required}")
        if module and not all(str(f).startswith(f"{module}/") for f in (*m["main_files"], m["hidden_test"]["path"])):
            raise ValueError(f"{d.name}: files outside Maven module {module!r}")
        out.append(
            LogprofTemplate(
                key=m["key"],
                kind=m["kind"],
                variant=m.get("variant") or m["kind"],
                title=m["title"],
                easy_summary=m.get("easy_summary") or m["title"],
                main_files=tuple(m["main_files"]),
                hidden_test_path=m["hidden_test"]["path"],
                hidden_test_class=m["hidden_test"]["class"],
                timing_bound_s=m.get("timing_bound_s"),
                visible=m.get("visible", "unchanged"),
                min_visible_failures=int(m.get("min_visible_failures", 0)),
                workload=m.get("workload"),
                maven_log=m.get("maven_log"),
                directory=d,
                repository=repository,
            )
        )
    return out


# ── briefs ────────────────────────────────────────────────────────────────────

def render_briefs(t: LogprofTemplate, module: str, *, runtime: str | None = None) -> tuple[str, str]:
    """(easy, hard) briefs. Hard: symptom and evidence only; easy adds a summary and the files.
    `runtime` is the toolchain line of the environment section (`mining.describe_toolchain`)."""
    body = t.read("brief.md").strip() + "\n"
    env = render_environment_section(module, runtime=runtime)
    close = "Diagnose the root cause and implement a clean fix without modifying unrelated behavior. " + _BRIEF_RULES
    header = _HEADERS.get(t.variant, _HEADERS.get(t.kind, "# Task"))
    hard = f"{header}\n\nRepository: `{t.repository}`\n\n{body}\n{env}\n{close}"
    files = "\n".join(f"- `{p}`" for p in t.main_files)
    easy = (
        f"# Task (localized)\n\nRepository: `{t.repository}`\n\n## Summary\n{t.easy_summary}\n\n{body}\n"
        f"## Candidate Production Files\n{files}\n\n{env}\n{close}"
    )
    return easy, hard


# ── artifacts ─────────────────────────────────────────────────────────────────

def _driver_env(toolchain: JavaToolchain, home: Path) -> dict[str, str]:
    return {
        "PATH": f"{toolchain.java_home / 'bin'}:/usr/bin:/bin",
        "JAVA_HOME": str(toolchain.java_home),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
    }


def scrub_jfr(toolchain: JavaToolchain, raw: Path, dest: Path) -> None:
    """Keep only whitelisted profiling events (`jfr scrub --include-events`)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    proc = subprocess.run(
        [str(toolchain.java_home / "bin" / "jfr"), "scrub", "--include-events", ",".join(JFR_EVENTS), str(raw), str(dest)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0 or not dest.is_file():
        raise RuntimeError(f"jfr scrub failed: {proc.stderr.strip()[:300]}")


def jfr_event_types(toolchain: JavaToolchain, recording: Path) -> list[str]:
    """Event types present in a recording (`jfr summary`), for the leak check."""
    proc = subprocess.run(
        [str(toolchain.java_home / "bin" / "jfr"), "summary", str(recording)], capture_output=True, text=True, timeout=120
    )
    types: list[str] = []
    for line in proc.stdout.splitlines():
        m = re.match(r"\s*(jdk\.\w+|[\w.]+\.\w+)\s+(\d+)\s+\d+", line)
        if m and int(m.group(2)) > 0:
            types.append(m.group(1))
    return sorted(set(types))


def run_workload(
    t: LogprofTemplate, classes_dir: Path, toolchain: JavaToolchain, work: Path
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    """Compile and run the template's driver against `classes_dir`; returns `(artifacts, run_meta)`."""
    assert t.workload is not None
    main_class = str(t.workload["main_class"])
    drv = work / "driver"
    src = drv / "src" / f"{main_class}.java"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(t.read("Workload.java"), encoding="utf-8")
    out_dir = drv / "classes"
    out_dir.mkdir(parents=True, exist_ok=True)
    env = _driver_env(toolchain, drv)
    proc = subprocess.run(
        [str(toolchain.java_home / "bin" / "javac"), "-nowarn", "-encoding", "UTF-8", "-d", str(out_dir), "-cp", str(classes_dir), str(src)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"workload does not compile: {proc.stderr.strip()[:500]}")
    artifacts: dict[str, bytes] = {}
    meta: list[dict[str, Any]] = []
    for i, run in enumerate(t.workload.get("runs") or ()):
        # Parallel GC and non-safepoint debug info keep CPU samples attributable in allocation-heavy loops.
        cmd = [
            str(toolchain.java_home / "bin" / "java"), "-Xmx2g", "-XX:+UseParallelGC", "-XX:+UnlockDiagnosticVMOptions",
            "-XX:+DebugNonSafepoints", "-Duser.timezone=UTC", "-Dfile.encoding=UTF-8",
        ]
        raw_jfr = drv / f"run{i}.jfr"
        if run.get("jfr"):
            cmd.append(f"-XX:StartFlightRecording=filename={raw_jfr},settings=profile,dumponexit=true")
        cmd += ["-cp", f"{classes_dir}:{out_dir}", main_class, *[str(a) for a in run.get("args", ())]]
        t0 = time.monotonic()
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(drv), timeout=float(run.get("timeout_s", 600)))
        wall = round(time.monotonic() - t0, 2)
        if proc.returncode != 0:
            raise RuntimeError(f"workload run {i} exited {proc.returncode}: {proc.stderr.strip()[-500:]}")
        meta.append({"args": list(run.get("args", ())), "wall_s": wall, "stdout_lines": proc.stdout.count("\n")})
        if run.get("stdout"):
            artifacts[str(run["stdout"])] = proc.stdout.encode("utf-8")
        if run.get("jfr"):
            scrubbed = drv / f"run{i}.scrubbed.jfr"
            scrub_jfr(toolchain, raw_jfr, scrubbed)
            artifacts[str(run["jfr"])] = scrubbed.read_bytes()
            meta[-1]["jfr_event_types"] = jfr_event_types(toolchain, scrubbed)
    return artifacts, meta


def sanitize_text(text: str, mapping: Sequence[tuple[str, str]]) -> str:
    for old, new in sorted(mapping, key=lambda kv: len(kv[0]), reverse=True):
        if old:
            text = text.replace(old, new)
    return text


_PROPERTIES_RE = re.compile(r"\s*<properties>.*?</properties>", re.S)
_HOSTNAME_RE = re.compile(r'\shostname="[^"]*"')


def maven_log_artifacts(
    start_tree: Path, toolchain: JavaToolchain, module: str, spec: Mapping[str, Any], work: Path, *, repository: str
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Full visible-suite run on the start state, saved as a CI log plus Surefire reports (paths under
    `/builds/<repository>`, as a CI runner would show them)."""
    ws = clone_tree(start_tree, work / "ci" / repository)
    m2 = work / "ci-m2"
    run = run_maven(ws, toolchain.maven_settings(module), ["test"], local_repo=m2, test_classes=None, timeout_s=1200)
    mapping = [
        (str(ws.resolve()), f"/builds/{repository}"),
        (str(ws), f"/builds/{repository}"),
        (str(m2.resolve()), "/home/ci/.m2/repository"),
        (str(toolchain.m2_repo), "/opt/ci/m2-cache"),
        (str(toolchain.mvn_bin.parent.parent), "/opt/maven"),
        (str(REPO_ROOT), "/opt/ci"),
        (str(Path.home()), "/home/ci"),
        (os.environ.get("USER", "") and f"/{os.environ.get('USER')}/", "/ci/"),
    ]
    header = f"$ mvn -B -o -pl {module} -am test\n"
    artifacts: dict[str, bytes] = {str(spec["log"]): (header + sanitize_text(run.output, mapping)).encode("utf-8")}
    reports_dir = str(spec["reports"]).rstrip("/")
    n_reports = 0
    for xml_dir in sorted(ws.rglob("surefire-reports")):
        for f in sorted(xml_dir.iterdir()):
            if not f.is_file() or f.suffix not in (".xml", ".txt"):
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            if f.suffix == ".xml":
                text = _HOSTNAME_RE.sub("", _PROPERTIES_RE.sub("", text))
            artifacts[f"{reports_dir}/{f.name}"] = sanitize_text(text, mapping).encode("utf-8")
            n_reports += 1
    meta = {
        "exit_code": run.exit_code,
        "timed_out": run.timed_out,
        "wall_s": run.wall_seconds,
        "log_lines": run.output.count("\n") + 1,
        "tests_run": run.report.tests_run,
        "failing_tests": len(run.report.failing),
        "report_files": n_reports,
    }
    return artifacts, meta


def _write_artifacts(tree: Path, artifacts: Mapping[str, bytes]) -> None:
    for rel, data in artifacts.items():
        p = Path(tree) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def _artifact_summary(artifacts: Mapping[str, bytes]) -> list[dict[str, Any]]:
    rows = []
    for rel, data in sorted(artifacts.items()):
        row: dict[str, Any] = {"path": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if not rel.endswith(".jfr"):
            row["lines"] = data.count(b"\n")
        rows.append(row)
    if any(r["path"].startswith("logs/ci/surefire-reports/") for r in rows):
        reports = [r for r in rows if r["path"].startswith("logs/ci/surefire-reports/")]
        rows = [r for r in rows if not r["path"].startswith("logs/ci/surefire-reports/")]
        rows.append({"path": "logs/ci/surefire-reports/", "files": len(reports), "bytes": sum(r["bytes"] for r in reports)})
    return rows


# ── one template ──────────────────────────────────────────────────────────────

def _timing_gate(t: LogprofTemplate, v: Any) -> tuple[bool, str, dict[str, Any]]:
    """Timed tests time out on start; on the solution they take at most bound/10 in every run."""
    bound = float(t.timing_bound_s or 0)
    timed = sorted(tid for tid, typ in v.start_failure_types.items() if "TestTimedOutException" in typ)
    ref_max: dict[str, float] = {}
    for times in v.reference_testcase_times:
        for tid in timed:
            ref_max[tid] = max(ref_max.get(tid, 0.0), float(times.get(tid, 0.0)))
    slowest = max(ref_max.values(), default=0.0)
    info = {
        "bound_s": bound,
        "timed_out_on_start": timed,
        "start_failure_types": dict(v.start_failure_types),
        "reference_max_s": {k: round(x, 3) for k, x in ref_max.items()},
        "reference_slowest_s": round(slowest, 3),
        "margin": round(bound / slowest, 1) if slowest > 0 else None,
    }
    if not timed:
        return False, "no timed test timed out on start", info
    if slowest <= 0 or bound / slowest < 10:
        return False, f"slowest timed test {slowest:.2f}s on the solution; margin {bound / max(slowest, 1e-9):.1f}x < 10x", info
    return True, "", info


def process_template(
    t: LogprofTemplate,
    *,
    head_tree: Path,
    head_sha: str,
    head_time: str,
    stripped: Sequence[str],
    out_root: Path,
    toolchain: JavaToolchain,
    recorder: SupplyRecorder | None,
    head_baseline: Callable[[str], Mapping[str, Any]],
    module: str,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    work_root: Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    row: dict[str, Any] = {
        "source": SOURCE,
        "task_id": t.task_id,
        "template": t.key,
        "kind": t.kind,
        "variant": t.variant,
        "logprof_version": LOGPROF_VERSION,
    }

    def reject(stage: str, reason: str, detail: str, **extra: Any) -> dict[str, Any]:
        row.update(stage=stage, reason=reason, detail=detail[:400], wall_s=round(time.monotonic() - t0, 2), **extra)
        if recorder is not None:
            recorder.rejected(t.task_id, t.synthetic_sha, {"reason": reason, "detail": detail[:200], "message": f"source=logprof stage={stage}"}, row)
        return {**row, "outcome": "rejected"}

    work = Path(tempfile.mkdtemp(prefix="evoh-lp-", dir=str(work_root) if work_root else None))
    try:
        start = clone_tree(head_tree, work / "start")
        ok, err = git_apply(start, t.read("inject.patch"))
        if not ok:
            return reject("inject", "injection_does_not_apply", err)
        injected = sorted(set(re.findall(r"^\+\+\+ b/(\S+)", t.read("inject.patch"), re.M)))
        solution = clone_tree(head_tree, work / "solution")

        # 1. compile the injected tree with the project's compiler settings; produce evidence
        build = clone_tree(start, work / "build")
        comp = run_maven(build, toolchain.maven_settings(module), ["compile"], local_repo=work / "m2", timeout_s=timeout_s)
        if comp.exit_code != 0 or comp.timed_out:
            return reject("inject", "injection_does_not_compile", extract_maven_failure_excerpt(comp.output))
        artifacts: dict[str, bytes] = {}
        evidence_meta: dict[str, Any] = {}
        if t.workload:
            artifacts, runs = run_workload(t, build / module / "target" / "classes", toolchain, work)
            evidence_meta["workload_runs"] = runs
        if t.maven_log:
            more, meta = maven_log_artifacts(start, toolchain, module, t.maven_log, work, repository=t.repository)
            artifacts.update(more)
            evidence_meta["ci_run"] = meta
        shutil.rmtree(build, ignore_errors=True)
        for tree in (start, solution):
            _write_artifacts(tree, artifacts)
            rebase_tree(tree)

        # 2. hidden reference tests: a new test class
        probe = clone_tree(start, work / "probe")
        hidden = probe / t.hidden_test_path
        hidden.parent.mkdir(parents=True, exist_ok=True)
        hidden.write_text(t.read("HiddenTest.java"), encoding="utf-8")
        ref_patch = worktree_patch(probe, [t.hidden_test_path])
        shutil.rmtree(probe, ignore_errors=True)

        # 3. two-state validation (3x)
        v = validate_states(
            start,
            solution,
            ref_patch,
            reference_classes=(t.hidden_test_class,),
            reference_files=(t.hidden_test_path,),
            settings=toolchain.maven_settings(module),
            flake_reruns=flake_reruns,
            timeout_s=timeout_s,
            work_root=work_root,
        )
        row["validation_wall_s"] = v.wall_s
        if not v.ok:
            return reject("validation", v.reason, f"{v.detail} {v.message}".strip(), validation_info={k: v.info[k] for k in list(v.info)[:3]})
        timing: dict[str, Any] = {}
        if t.timing_bound_s:
            ok, why, timing = _timing_gate(t, v)
            if not ok:
                return reject("timing", "timing_margin_insufficient", why, timing=timing)

        # 4. visible suite on the start state vs HEAD
        bundle_baseline_dir = Path(out_root).resolve() / t.task_id / "t0_baseline"
        baseline_tmp = work / "t0_baseline"
        start_base = precompute_t0_baseline(start, toolchain, module, baseline_tmp, work_root=work_root)
        head_base = head_baseline(module)
        if start_base["compile_status"] != "passed":
            return reject("visible", "start_does_not_compile", f"T0 baseline compile {start_base['compile_status']}")
        visible = sorted(set(start_base["failing_tests"]) - set(head_base["failing_tests"]))
        if t.visible == "unchanged" and visible:
            return reject("visible", "visible_tests_fail_on_start", f"{len(visible)}: {', '.join(visible[:5])}", visible_start_failures=visible[:50])
        if t.visible == "failing" and len(visible) < t.min_visible_failures:
            return reject("visible", "too_few_visible_failures", f"{len(visible)} < {t.min_visible_failures}", visible_start_failures=visible)

        # 5. bundle
        easy, hard = render_briefs(t, module, runtime=describe_toolchain(toolchain))
        summary = base_validation_summary(v, flake_reruns=flake_reruns, stripped=stripped)
        summary.update(
            source=SOURCE,
            stratum="logprof",
            kind=t.kind,
            variant=t.variant,
            template_key=t.key,
            template_sha256=t.content_hash,
            title=t.title,
            logprof_version=LOGPROF_VERSION,
            head_sha=head_sha,
            start_state="head_plus_injection_plus_evidence",
            reference_state="head_plus_evidence",
            injected_files=injected,
            evidence=_artifact_summary(artifacts),
            evidence_meta=evidence_meta,
            timing=timing or None,
            visible_start_failures=visible,
            head_baseline_failures=list(head_base["failing_tests"]),
            t0_baseline={k: start_base[k] for k in ("compile_status", "tests_status", "tests_run", "wall_seconds")},
            hidden_test_files=[t.hidden_test_path],
        )
        fix_probe = clone_tree(start, work / "fixprobe")
        for rel in injected:
            (fix_probe / rel).write_bytes((solution / rel).read_bytes())
        fix_patch = worktree_patch(fix_probe, injected)
        shutil.rmtree(fix_probe, ignore_errors=True)
        task = write_bundle(
            out_root=out_root,
            task_id=t.task_id,
            repository=t.repository,
            commit_sha=t.synthetic_sha,
            parent_sha=head_sha,
            timestamp=head_time,
            start_tree=start,
            reference_patch=ref_patch,
            reference_test_files=(t.hidden_test_path,),
            reference_test_classes=(t.hidden_test_class,),
            main_files=t.main_files,
            maven_module=module,
            brief_easy=easy,
            brief_hard=hard,
            parent_failure_excerpt=v.raw_excerpt,
            validation_summary=summary,
            hidden_extra={"reference_fix.patch": fix_patch, "injection.patch": t.read("inject.patch")},
        )
        if baseline_tmp.is_dir():
            shutil.copytree(baseline_tmp, bundle_baseline_dir, dirs_exist_ok=True)
        row.update(
            stage="validated",
            hidden_failing=len(v.hidden_failing),
            visible_start_failures=len(visible),
            timing_margin=(timing or {}).get("margin"),
            evidence=[e["path"] for e in summary["evidence"]],
            wall_s=round(time.monotonic() - t0, 2),
        )
        if recorder is not None:
            recorder.validated(task, row)
        return {**row, "outcome": "validated"}
    except Exception as exc:
        return reject("error", "supply_error", f"{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def refresh_bundle_briefs(out_root: Path, t: LogprofTemplate, *, runtime: str | None = None) -> PreparedJavaTask:
    """Re-render a validated bundle's briefs after a brief-only template edit (no re-validation:
    briefs are a pure function of `brief.md`, `template.json` and the toolchain line); records the new template hash."""
    from .tasks import record_validated_task

    task = PreparedJavaTask.load(Path(out_root) / t.task_id)
    if not task.maven_module:
        raise ValueError(f"{task.task_id}: the bundle records no Maven module")
    easy, hard = render_briefs(t, task.maven_module, runtime=runtime)
    task.brief_easy_path.write_text(easy, encoding="utf-8")
    task.brief_hard_path.write_text(hard, encoding="utf-8")
    summary = dict(task.validation_summary)
    summary.update(template_sha256=t.content_hash, briefs_refreshed_at=time.time())
    task = replace(task, validation_summary=summary)
    (Path(task.bundle_dir) / "task_meta.json").write_text(json.dumps(task.to_dict(), indent=2) + "\n", encoding="utf-8")
    record_validated_task(Path(out_root), task)
    return task


# ── supply run ────────────────────────────────────────────────────────────────

def run_logprof_supply(
    repo: Path,
    *,
    repository: str,
    module: str,
    out_root: Path,
    supply_dir: Path,
    templates_dir: Path,
    only: Sequence[str] = (),
    head_ref: str = "HEAD",
    max_parallel: int = MAX_MAVEN_PARALLEL,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    toolchain: JavaToolchain | None = None,
    retry_rejected: bool = False,
    work_root: Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    repo = Path(repo).resolve()
    out_root = Path(out_root).resolve()
    supply_dir = Path(supply_dir).resolve()
    supply_dir.mkdir(parents=True, exist_ok=True)
    say = progress or (lambda _m: None)
    tc = toolchain or discover_java_toolchain()
    templates = load_templates(templates_dir, only, repository=repository, module=module)
    done = {str(r.get("task_id")) for r in registry_rows(out_root)}
    prev_rejected = {str(r.get("task_id")) for r in rejected_rows(out_root)}
    todo = [t for t in templates if t.task_id not in done and (retry_rejected or t.task_id not in prev_rejected)]
    head_sha = resolve_sha(repo, head_ref)
    head_time = git(repo, "show", "-s", "--format=%cI", head_sha).strip()
    recorder = SupplyRecorder(out_root, supply_dir / "logprof_candidates.jsonl")
    root = Path(tempfile.mkdtemp(prefix="evoh-lp-head-", dir=str(work_root) if work_root else None))
    rows: list[dict[str, Any]] = []
    head_cache: dict[str, Mapping[str, Any]] = {}


    lock = threading.Lock()
    try:
        head_tree = root / "head"
        stripped = export_tree(repo, head_sha, head_tree)

        def head_baseline(module: str) -> Mapping[str, Any]:
            with lock:
                if module not in head_cache:
                    head_cache[module] = precompute_t0_baseline(head_tree, tc, module, supply_dir / "head_baseline" / module, work_root=work_root)
                return head_cache[module]

        say(f"logprof: {len(todo)} of {len(templates)} templates to process, HEAD {head_sha[:10]}")
        with ThreadPoolExecutor(max_workers=max(1, min(max_parallel, MAX_MAVEN_PARALLEL))) as pool:
            futs = [
                pool.submit(
                    process_template,
                    t,
                    head_tree=head_tree,
                    head_sha=head_sha,
                    head_time=head_time,
                    stripped=stripped,
                    out_root=out_root,
                    toolchain=tc,
                    recorder=recorder,
                    head_baseline=head_baseline,
                    module=module,
                    flake_reruns=flake_reruns,
                    timeout_s=timeout_s,
                    work_root=work_root,
                )
                for t in todo
            ]
            for fut in as_completed(futs):
                r = fut.result()
                rows.append(r)
                say(f"{r['task_id']}: {r.get('outcome')} {r.get('stage', '')} {r.get('reason', '')} {r.get('detail', '')}"[:300])
    finally:
        shutil.rmtree(root, ignore_errors=True)
    summary = summarize_logprof_rows(rows, templates=len(templates), skipped=len(templates) - len(todo))
    summary.update(head_sha=head_sha, wall_s=round(time.monotonic() - t0, 1), logprof_version=LOGPROF_VERSION, flake_reruns=flake_reruns)
    (supply_dir / "logprof_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def summarize_logprof_rows(rows: Sequence[Mapping[str, Any]], *, templates: int = 0, skipped: int = 0) -> dict[str, Any]:
    by_kind: dict[str, dict[str, int]] = {}
    reasons: dict[str, int] = {}
    for r in rows:
        k = by_kind.setdefault(str(r.get("kind")), {"processed": 0, "validated": 0})
        k["processed"] += 1
        if r.get("outcome") == "validated":
            k["validated"] += 1
        else:
            key = f"{r.get('stage')}:{r.get('reason')}"
            reasons[key] = reasons.get(key, 0) + 1
    return {
        "templates": templates,
        "skipped_already_processed": skipped,
        "processed": len(rows),
        "validated": sum(1 for r in rows if r.get("outcome") == "validated"),
        "rejected": sum(1 for r in rows if r.get("outcome") != "validated"),
        "by_kind": by_kind,
        "rejected_by_reason": dict(sorted(reasons.items())),
    }


def main(argv: Sequence[str] | None = None) -> int:
    from .study_spec import config_from_args, toolchain_from_config

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    add_supply_args(ap)
    ap.add_argument("--templates-dir", type=Path, required=True, help="directory of logprof templates (one per subdirectory)")
    ap.add_argument("--only", nargs="*", default=())
    ap.add_argument("--parallel", type=int, default=MAX_MAVEN_PARALLEL)
    ap.add_argument("--reruns", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--retry-rejected", action="store_true")
    ap.add_argument("--work-root", type=Path, default=None)
    args = ap.parse_args(argv)
    if args.work_root:
        args.work_root.mkdir(parents=True, exist_ok=True)
    res = run_logprof_supply(
        args.repo,
        repository=args.repo_name,
        module=args.module,
        templates_dir=args.templates_dir,
        toolchain=toolchain_from_config(config_from_args(args)),
        out_root=args.out,
        supply_dir=args.supply_dir,
        only=args.only,
        max_parallel=args.parallel,
        flake_reruns=args.reruns,
        timeout_s=args.timeout,
        retry_rejected=args.retry_rejected,
        work_root=args.work_root,
        progress=lambda m: print(m, flush=True),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
