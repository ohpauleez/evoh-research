"""Offline JDK 21 + Maven Java task builder, validator, registry, and hidden reference-test evaluator (Stages 0B & 1, §7.3).

Connects mined Git commits (`core/mining.py`) to real runnable Java workspaces:
1. Exports `parent_sha` and `commit_sha` into clean disposable directories (git archive only; Maven
   never runs under `references/` or inside a canonical task workspace).
2. Extracts the commit's reference test files into a hidden evaluator patch outside the task workspace.
3. Runs offline Maven on JDK 21 with a private local repository and the answer-free repository as a
   read-only `maven.repo.local.tail` (inside the kernel sandbox, `core/kernel_sandbox.py`), reading
   outcomes from Surefire XML, to verify:
   - `parent_sha + reference_tests` FAILS FOR THE RIGHT REASON (a reference test fails/errors, or a
     test-compile error is located in a reference test file) on every repetition; infrastructure
     failures (plugin/dependency resolution, main-code compile errors, timeouts) are rejected as
     `parent_infrastructure_failure`;
   - `commit_sha` PASSES across `flake_reruns` repetitions.
4. Packages a `PreparedJavaTask` whose `workspace_dir` is a clean `parent_sha` checkout (git message
   `base`, no task id or SHA anywhere the executor can see) with hidden reference tests strictly
   separated into `hidden_dir`, and records it in `<out>/registry.jsonl` (rejections in
   `<out>/rejected.jsonl`).
5. Provides `evaluate_hidden_reference_tests` to score any candidate workspace copy offline and emit
   D/V/F-classified `SignalRecord`s without exposing hidden tests to the executor or improver.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence
import xml.etree.ElementTree as ET

from .kernel_sandbox import run_untrusted, tool_env
from .mining import (  # `maven_module_for_files` / `test_file_to_class_name` are re-exported
    MinedCommit,
    build_task_brief,
    describe_toolchain,
    maven_module_for_files,
    mine_git_candidates,
    test_file_to_class_name,
)
from .records import EvidenceClass, SignalRecord, SignalStatus, SignalTag, SplitKind, sha256_text
from .signals import (
    MavenRun,
    MavenSettings,
    SurefireReport,
    copy_workspace,
    dependency_fingerprint,
    init_base_repo,
    reset_test_sources,
    run_maven,
    workspace_source_fingerprint,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
VALIDATOR_VERSION = "evoh.validate.v2"
REGISTRY_FILE = "registry.jsonl"
REJECTED_FILE = "rejected.jsonl"


@dataclass(frozen=True)
class JavaToolchain:
    java_home: Path
    mvn_bin: Path
    m2_repo: Path

    def env(self) -> dict[str, str]:
        base = os.environ.copy()
        base["JAVA_HOME"] = str(self.java_home)
        base["PATH"] = f"{self.mvn_bin.parent}:{self.java_home / 'bin'}:{base.get('PATH', '/usr/bin:/bin')}"
        base["MAVEN_OPTS"] = "-Xmx2g"
        return base

    def maven_settings(self, module: str | None = None) -> MavenSettings:
        """Harness Maven settings: private local repo per run + answer-free repo as read-only tail."""
        return MavenSettings(
            mvn_bin=self.mvn_bin, java_home=self.java_home, answer_free_repo=self.m2_repo, module=module
        )

    def executor_maven_args(self, local_repo: Path) -> str:
        """`MAVEN_ARGS` for the executor's own `mvn` calls (Maven 3.9 reads it; verified with 3.9.11)."""
        return f"-o -Dmaven.repo.local={local_repo} -Dmaven.repo.local.tail={self.m2_repo}"


def discover_java_toolchain(
    *,
    java_home: Path | None = None,
    mvn_bin: Path | None = None,
    m2_repo: Path | None = None,
    config: Any | None = None,
) -> JavaToolchain:
    """Locate the JDK, Maven and the read-only Maven repository tail.

    Explicit arguments win; then `[toolchain]` of `config` (default: `config.load_config()`, so a command's
    `--config` applies); then the environment: `JAVA_HOME` (else `javac` on `PATH`), `mvn` on `PATH`, and
    `~/.m2/repository`. Nothing here names a particular installation.
    """
    if config is None and (java_home is None or mvn_bin is None or m2_repo is None):
        from .config import load_config

        config = load_config()
    tc = config.section("toolchain") if config is not None else {}

    jh = Path(java_home) if java_home else (Path(str(tc["java_home"])) if tc.get("java_home") else None)
    if jh is None and os.environ.get("JAVA_HOME") and (Path(os.environ["JAVA_HOME"]) / "bin" / "javac").is_file():
        jh = Path(os.environ["JAVA_HOME"])
    if jh is None:
        found_javac = shutil.which("javac")
        if not found_javac:
            raise RuntimeError("no JDK found: set [toolchain] java_home, JAVA_HOME, or put javac on PATH")
        jh = Path(found_javac).resolve().parents[1]

    if mvn_bin:
        mb = Path(mvn_bin)
    elif tc.get("mvn"):
        mb = Path(str(tc["mvn"]))
    else:
        found = shutil.which("mvn")
        if not found:
            raise RuntimeError("Maven (`mvn`) not found: set [toolchain] mvn or put mvn on PATH")
        mb = Path(found)

    m2 = Path(m2_repo) if m2_repo else (Path(str(tc["m2_repo"])) if tc.get("m2_repo") else Path.home() / ".m2" / "repository")
    return JavaToolchain(java_home=jh.resolve(), mvn_bin=mb.resolve(), m2_repo=m2.resolve())


def toolchain_from_config(cfg: Any) -> JavaToolchain:
    """The build toolchain of a resolved configuration (`[toolchain]`, else discovered)."""
    return discover_java_toolchain(config=cfg)


def extract_maven_failure_excerpt(output: str, *, max_chars: int = 2400) -> str:
    """Extract concise failing-test symptom lines from Maven stdout/stderr (Surefire failures first)."""
    lines = output.splitlines()
    # First pass: look specifically for Surefire failure/error summary blocks
    primary_markers = ("[ERROR] Failures:", "[ERROR] Errors:", "<<< FAILURE!", "<<< ERROR!", "AssertionError", "AssertionFailedError")
    picked: list[str] = []
    capture = False
    for ln in lines:
        if any(tok in ln for tok in primary_markers):
            capture = True
        if capture:
            if ln.startswith("[INFO] ------------------------------------------------------------------------"):
                if picked:
                    break
            picked.append(ln)
            if len("\n".join(picked)) >= max_chars:
                break
    if not picked:
        # Fallback to compile errors or tail
        picked = [ln for ln in lines if ln.startswith("[ERROR]") and "Help " not in ln][:40]
    text = "\n".join(picked).strip() or "\n".join(lines[-40:]).strip()
    return text[:max_chars]


def compile_failure_excerpt(output: str, *, max_lines: int = 60) -> str:
    """The `COMPILATION ERROR` block of Maven output (keeps `symbol:`/`location:` lines in order)."""
    lines = output.splitlines()
    start = next((i for i, ln in enumerate(lines) if "COMPILATION ERROR" in ln), None)
    if start is None:
        return extract_maven_failure_excerpt(output)
    picked: list[str] = []
    for ln in lines[start : start + max_lines]:
        picked.append(ln)
        if re.match(r"^\[INFO\] \d+ errors?\s*$", ln) or "BUILD FAILURE" in ln:
            break
    return "\n".join(picked).strip()


def surefire_failure_excerpt(report: SurefireReport, classes: Sequence[str], *, max_tests: int = 5) -> str:
    """Symptom text for failing tests of `classes`, built from Surefire XML (type, message, stack)."""
    ref = report.restricted_to(classes)
    failing = sorted(ref.failing)
    lines: list[str] = []
    for tid in failing[:max_tests]:
        d = ref.details.get(tid, {})
        cls, _, meth = tid.partition("#")
        lines.append(f"{cls}.{meth} <<< {str(d.get('kind', 'failure')).upper()}!")
        trace = str(d.get("trace") or "").strip() or f"{d.get('type', '')}: {d.get('message', '')}"
        lines.extend(trace.splitlines()[:40])
    if len(failing) > max_tests:
        lines.append(f"... and {len(failing) - max_tests} more failing tests")
    return "\n".join(lines)


# Plugins that only format, enforce, sign, publish, or obfuscate. None of them participates in
# compiling or running tests, and older pinned versions are not in the answer-free offline repo.
PORTABLE_STRIPPED_PLUGINS: frozenset[str] = frozenset(
    {
        "central-publishing-maven-plugin",
        "proguard-maven-plugin",
        "spotless-maven-plugin",
        "maven-enforcer-plugin",
        "maven-artifact-plugin",
        "maven-gpg-plugin",
        "maven-source-plugin",
        "maven-release-plugin",
        "maven-deploy-plugin",
        "japicmp-maven-plugin",
        "roseau-maven-plugin",
        "maven-checkstyle-plugin",
        "apache-rat-plugin",
        "license-maven-plugin",
    }
)
# Plugins that define how code is compiled (incl. Error Prone) and how tests run; never stripped.
PORTABLE_PROTECTED_PLUGINS: frozenset[str] = frozenset(
    {"maven-compiler-plugin", "maven-surefire-plugin", "maven-failsafe-plugin", "maven-resources-plugin"}
)
assert not PORTABLE_STRIPPED_PLUGINS & PORTABLE_PROTECTED_PLUGINS


def apply_portable_maven_profile(workspace: Path) -> list[str]:
    """Strip formatting/enforcement/publishing/obfuscation plugins absent from `m2-answer-free`.

    Extends `portable_maven.py` (central-publishing, proguard) with `PORTABLE_STRIPPED_PLUGINS`.
    Compiler (incl. Error Prone), Surefire, and Failsafe configuration is never touched.
    Returns `<pom path>:<artifactId>` entries for every stripped plugin (audit trail).
    """
    ns = {"m": "http://maven.apache.org/POM/4.0.0"}
    ET.register_namespace("", "http://maven.apache.org/POM/4.0.0")
    workspace = Path(workspace)
    stripped: list[str] = []
    for pom in sorted(workspace.rglob("pom.xml")):
        try:
            tree = ET.parse(pom)
        except ET.ParseError:
            continue
        root = tree.getroot()
        parents = {child: parent for parent in root.iter() for child in parent}
        changed = False
        for plugin in list(root.findall(".//m:plugin", ns)):
            aid = plugin.findtext("m:artifactId", namespaces=ns)
            if aid in PORTABLE_STRIPPED_PLUGINS:
                parents[plugin].remove(plugin)
                stripped.append(f"{pom.relative_to(workspace).as_posix()}:{aid}")
                changed = True
        if changed:
            tree.write(pom, encoding="utf-8", xml_declaration=True)
    return stripped


def _checkout_commit_to_dir(repo_path: Path, commit_sha: str, dest: Path) -> list[str]:
    """Export a clean git tree at `commit_sha` into `dest`, apply the portable offline Maven profile,
    and init a fresh git repo whose only commit message is `base` (no SHA visible via `git log`).

    Returns the stripped-plugin audit list from `apply_portable_maven_profile`.
    """
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "-C", str(repo_path), "archive", "--format=tar", commit_sha],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["tar", "-xf", "-", "-C", str(dest)],
        input=archive.stdout,
        capture_output=True,
        check=True,
    )
    stripped = apply_portable_maven_profile(dest)
    # Remove upstream AGENTS.md / .opencode / .github so candidate harnesses control instructions cleanly
    for name in (".github", ".opencode"):
        p = dest / name
        if p.is_dir():
            shutil.rmtree(p)
    for agents_file in list(dest.rglob("AGENTS.md")):
        agents_file.unlink()
    # Initialize an isolated git repo so candidate diffs and `git status` work without touching the source clone
    init_base_repo(dest)
    return stripped


def run_maven_offline_tests(
    workspace: Path,
    *,
    toolchain: JavaToolchain,
    test_classes: Sequence[str],
    module: str | None = None,
    timeout_s: float = 240.0,
) -> dict[str, Any]:
    """Run targeted offline Maven tests in a disposable `workspace` (compat wrapper over `run_maven`)."""
    tmp = Path(tempfile.mkdtemp(prefix="evoh-m2-"))
    try:
        run = run_maven(
            workspace,
            toolchain.maven_settings(module),
            ["test"],
            local_repo=tmp / "m2",
            test_classes=tuple(test_classes) or None,
            timeout_s=timeout_s,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report = run.report.restricted_to(test_classes) if test_classes else run.report
    return {
        "command": run.command_str,
        "exit_code": run.exit_code,
        "passed": (not run.timed_out) and run.exit_code == 0 and report.tests_run > 0 and not report.failing,
        "timed_out": run.timed_out,
        "tests_run": report.tests_run,
        "tests_failed": len(report.failing),
        "failing": sorted(report.failing),
        "wall_seconds": run.wall_seconds,
        "output": run.output,
        "excerpt": extract_maven_failure_excerpt(run.output),
    }


# ── Parent/commit validation verdicts (Surefire XML first, console only for build errors) ──

_RESOLUTION_ERROR_RE = re.compile(
    r"could not be resolved|Could not resolve dependencies|Non-resolvable|has not been downloaded from it before"
    r"|Cannot access \S+ in offline mode|Unresolveable build extension|PluginResolutionException",
    re.I,
)
_COMPILER_GOAL_FAILURE_RE = re.compile(r"Failed to execute goal \S*maven-compiler-plugin:[^:\s]+:(compile|testCompile)\b")
_COMPILE_ERROR_FILE_RE = re.compile(r"^\[ERROR\]\s+(/\S+?\.java):\[\d+,\d+\]")


@dataclass(frozen=True)
class ParentFailureDiagnosis:
    """Why `parent + reference tests` failed; `right_reason` only for hidden-test-caused failures."""

    right_reason: bool
    kind: str
    hidden_failing: tuple[str, ...] = ()
    detail: str = ""


def compile_error_files(output: str, workspace_root: Path | str) -> list[str]:
    """Repo-relative `.java` files named in `[ERROR] /abs/File.java:[l,c]` compiler diagnostics."""
    prefix = str(Path(workspace_root).resolve()).rstrip("/") + "/"
    files: list[str] = []
    for line in output.splitlines():
        m = _COMPILE_ERROR_FILE_RE.match(line)
        if not m:
            continue
        path = m.group(1)
        rel = path[len(prefix):] if path.startswith(prefix) else path
        if rel not in files:
            files.append(rel)
    return files


def diagnose_parent_failure(
    run: MavenRun,
    *,
    workspace_root: Path | str,
    reference_test_classes: Sequence[str],
    reference_test_files: Sequence[str],
) -> ParentFailureDiagnosis:
    """Classify a `parent + reference tests` run.

    Right reasons: `tests` (a reference test failed/errored per Surefire XML) or `test_compile`
    (every compiler error is located in a reference test file). Everything else is either
    `did_not_fail` or an infrastructure kind (`timeout`, `plugin_or_dependency_resolution`,
    `main_compile_error`, `test_compile_error_outside_reference_tests`, `reference_tests_not_run`,
    `unclassified_build_failure`).
    """
    if run.timed_out:
        return ParentFailureDiagnosis(False, "timeout", detail=f"timed out after {run.wall_seconds}s")
    ref = run.report.restricted_to(reference_test_classes)
    if ref.failing:
        return ParentFailureDiagnosis(True, "tests", tuple(sorted(ref.failing)), f"{len(ref.failing)} reference test(s) failed")
    if run.exit_code == 0:
        if ref.tests_run == 0:
            return ParentFailureDiagnosis(False, "reference_tests_not_run", detail="build passed but no reference test ran")
        return ParentFailureDiagnosis(False, "did_not_fail", detail=f"{ref.tests_run} reference tests passed")
    if _RESOLUTION_ERROR_RE.search(run.output):
        m = _RESOLUTION_ERROR_RE.search(run.output)
        line = next((ln for ln in run.output.splitlines() if m and m.group(0) in ln), "")
        return ParentFailureDiagnosis(False, "plugin_or_dependency_resolution", detail=line.strip()[:300])
    goal = _COMPILER_GOAL_FAILURE_RE.search(run.output)
    if goal and goal.group(1) == "compile":
        return ParentFailureDiagnosis(False, "main_compile_error", detail="production sources failed to compile")
    if goal and goal.group(1) == "testCompile":
        files = compile_error_files(run.output, workspace_root)
        refs = set(reference_test_files)
        if files and all(f in refs for f in files):
            return ParentFailureDiagnosis(True, "test_compile", detail=f"compile errors in {len(files)} reference test file(s)")
        outside = [f for f in files if f not in refs]
        return ParentFailureDiagnosis(
            False, "test_compile_error_outside_reference_tests", detail=", ".join(outside[:5]) or "no file located"
        )
    return ParentFailureDiagnosis(False, "unclassified_build_failure", detail=f"exit={run.exit_code}")


def commit_run_verdict(run: MavenRun, reference_test_classes: Sequence[str]) -> tuple[bool, str]:
    """`commit_sha` must build, run at least one reference test, and have no reference failures."""
    if run.timed_out:
        return False, "timeout"
    if run.exit_code != 0:
        if _RESOLUTION_ERROR_RE.search(run.output):
            return False, "plugin_or_dependency_resolution"
        return False, "build_failure"
    ref = run.report.restricted_to(reference_test_classes)
    if ref.tests_run == 0:
        return False, "reference_tests_not_run"
    if ref.failing:
        return False, "reference_tests_failed"
    return True, "passed"


@dataclass(frozen=True)
class PreparedJavaTask:
    """Validated runnable Java task bundle with cleanly separated hidden reference tests (§7.3)."""

    task_id: str
    repository: str
    commit_sha: str
    parent_sha: str
    timestamp: str
    bundle_dir: Path
    workspace_dir: Path
    hidden_dir: Path
    reference_patch_path: Path
    reference_test_files: tuple[str, ...]
    reference_test_classes: tuple[str, ...]
    main_files: tuple[str, ...]
    maven_module: str | None
    start_source_fingerprint: str
    brief_easy_path: Path
    brief_hard_path: Path
    parent_failure_excerpt: str
    validation_summary: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "repository": self.repository,
            "commit_sha": self.commit_sha,
            "parent_sha": self.parent_sha,
            "timestamp": self.timestamp,
            "bundle_dir": str(self.bundle_dir),
            "workspace_dir": str(self.workspace_dir),
            "hidden_dir": str(self.hidden_dir),
            "reference_patch_path": str(self.reference_patch_path),
            "reference_test_files": list(self.reference_test_files),
            "reference_test_classes": list(self.reference_test_classes),
            "main_files": list(self.main_files),
            "maven_module": self.maven_module,
            "start_source_fingerprint": self.start_source_fingerprint,
            "brief_easy_path": str(self.brief_easy_path),
            "brief_hard_path": str(self.brief_hard_path),
            "parent_failure_excerpt": self.parent_failure_excerpt,
            "validation_summary": dict(self.validation_summary),
        }

    @classmethod
    def from_dict(cls, meta: Mapping[str, Any]) -> "PreparedJavaTask":
        return cls(
            task_id=str(meta["task_id"]),
            repository=str(meta["repository"]),
            commit_sha=str(meta["commit_sha"]),
            parent_sha=str(meta["parent_sha"]),
            timestamp=str(meta["timestamp"]),
            bundle_dir=Path(meta["bundle_dir"]),
            workspace_dir=Path(meta["workspace_dir"]),
            hidden_dir=Path(meta["hidden_dir"]),
            reference_patch_path=Path(meta["reference_patch_path"]),
            reference_test_files=tuple(meta["reference_test_files"]),
            reference_test_classes=tuple(meta["reference_test_classes"]),
            main_files=tuple(meta["main_files"]),
            maven_module=meta.get("maven_module"),
            start_source_fingerprint=str(meta["start_source_fingerprint"]),
            brief_easy_path=Path(meta["brief_easy_path"]),
            brief_hard_path=Path(meta["brief_hard_path"]),
            parent_failure_excerpt=str(meta["parent_failure_excerpt"]),
            validation_summary=dict(meta["validation_summary"]),
        )

    @classmethod
    def load(cls, bundle_dir: Path) -> "PreparedJavaTask":
        """Load `<bundle_dir>/task_meta.json`, with its recorded paths re-anchored at `bundle_dir`.

        `task_meta.json` records absolute paths from where the bundle was built. Bundles are archived
        and extracted elsewhere (another checkout, another machine), so the files are always read from
        the bundle being loaded, never from the location recorded at build time.
        """
        bundle_dir = Path(bundle_dir).resolve()
        meta = json.loads((bundle_dir / "task_meta.json").read_text(encoding="utf-8"))
        return cls.from_dict(relocate_task_meta(meta, bundle_dir))


_TASK_META_PATHS = ("bundle_dir", "workspace_dir", "hidden_dir", "reference_patch_path", "brief_easy_path", "brief_hard_path")


def relocate_task_meta(meta: Mapping[str, Any], bundle_dir: Path) -> dict[str, Any]:
    """`meta` with every path under its recorded `bundle_dir` moved to the same place under `bundle_dir`."""
    recorded = Path(str(meta.get("bundle_dir") or ""))
    out = dict(meta)
    for key in _TASK_META_PATHS:
        value = meta.get(key)
        if not value:
            continue
        try:
            rel = Path(str(value)).relative_to(recorded)
        except ValueError:
            continue
        out[key] = str(Path(bundle_dir) / rel)
    return out


def validate_and_prepare_java_task(
    repo_path: Path,
    commit: MinedCommit,
    *,
    out_root: Path,
    toolchain: JavaToolchain | None = None,
    flake_reruns: int = 3,
    timeout_s: float = 240.0,
    runtime: str | None = None,
) -> tuple[bool, PreparedJavaTask | None, dict[str, Any]]:
    """Validate a mined Java commit offline on JDK 21 and package it.

    Gates (each repeated `flake_reruns` times): the parent with reference tests must fail for the
    right reason (`diagnose_parent_failure`) and `commit_sha` must pass. Rejections return
    `(False, None, {"reason": ..., "detail": ...})` with `reason` in `parent_did_not_fail`,
    `parent_infrastructure_failure`, `commit_did_not_consistently_pass`, `empty_test_patch`,
    `ref_patch_apply_failed`. All Maven runs happen in a temporary directory whose name carries no
    task id; the canonical workspace is materialized only after validation and never built.
    """
    tc = toolchain or discover_java_toolchain()
    repo_path = Path(repo_path).resolve()
    bundle_dir = Path(out_root).resolve() / commit.task_id
    ws_dir = bundle_dir / "workspace"
    hidden_dir = bundle_dir / "hidden"
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    hidden_dir.mkdir(parents=True, exist_ok=True)

    # 1. Extract reference test patch from commit_sha
    test_patch = subprocess.run(
        ["git", "-C", str(repo_path), "diff", commit.parent_sha, commit.commit_sha, "--", *commit.test_files],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if not test_patch.strip():
        return False, None, {"reason": "empty_test_patch", "detail": ""}
    ref_patch_path = hidden_dir / "reference_tests.patch"
    ref_patch_path.write_text(test_patch, encoding="utf-8")

    ref_classes = tuple(sorted({test_file_to_class_name(f) for f in commit.test_files}))
    module = maven_module_for_files(list(commit.main_files) + list(commit.test_files))
    settings = tc.maven_settings(module)

    tmp_root = Path(tempfile.mkdtemp(prefix="evoh-val-"))
    parent_ws = tmp_root / "parent"
    commit_ws = tmp_root / "commit"
    m2 = tmp_root / "m2"
    try:
        # 2. parent + reference tests must FAIL for the right reason on every repetition
        stripped = _checkout_commit_to_dir(repo_path, commit.parent_sha, parent_ws)
        apply_proc = subprocess.run(
            ["git", "-C", str(parent_ws), "apply", str(ref_patch_path)],
            capture_output=True,
            text=True,
        )
        if apply_proc.returncode != 0:
            return False, None, {"reason": "ref_patch_apply_failed", "detail": apply_proc.stderr[:500]}

        parent_runs: list[tuple[MavenRun, ParentFailureDiagnosis]] = []
        for _ in range(flake_reruns):
            run = run_maven(parent_ws, settings, ["test"], local_repo=m2, test_classes=ref_classes, timeout_s=timeout_s)
            diag = diagnose_parent_failure(
                run,
                workspace_root=parent_ws,
                reference_test_classes=ref_classes,
                reference_test_files=commit.test_files,
            )
            parent_runs.append((run, diag))
            if not diag.right_reason:
                return False, None, {
                    "reason": "parent_did_not_fail" if diag.kind == "did_not_fail" else "parent_infrastructure_failure",
                    "detail": diag.kind,
                    "message": diag.detail,
                    "stripped_plugins": stripped,
                    "parent_runs": [{"exit_code": r.exit_code, "kind": d.kind} for r, d in parent_runs],
                }

        first_run, first_diag = parent_runs[0]
        raw_excerpt = extract_maven_failure_excerpt(first_run.output)
        symptom_source = (
            surefire_failure_excerpt(first_run.report, ref_classes)
            if first_diag.kind == "tests"
            else compile_failure_excerpt(first_run.output)
        )
        hidden_methods = sorted(
            {tid.split("#", 1)[1] for tid in first_run.report.restricted_to(ref_classes).test_ids}
        )
        parent_root = str(parent_ws.resolve())

        # 3. commit_sha must PASS on every repetition
        _checkout_commit_to_dir(repo_path, commit.commit_sha, commit_ws)
        commit_runs: list[tuple[MavenRun, str]] = []
        for _ in range(flake_reruns):
            run = run_maven(commit_ws, settings, ["test"], local_repo=m2, test_classes=ref_classes, timeout_s=timeout_s)
            ok, why = commit_run_verdict(run, ref_classes)
            commit_runs.append((run, why))
            if not ok:
                return False, None, {
                    "reason": "commit_did_not_consistently_pass",
                    "detail": why,
                    "commit_runs": [{"exit_code": r.exit_code, "verdict": w} for r, w in commit_runs],
                    "excerpt": extract_maven_failure_excerpt(run.output)[:400],
                }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    # 4. Materialize clean parent workspace (NO hidden reference tests present, never built in place)
    _checkout_commit_to_dir(repo_path, commit.parent_sha, ws_dir)
    start_fp = workspace_source_fingerprint(ws_dir)

    brief_kwargs = dict(
        failing_test_output=symptom_source,
        maven_module=module,
        hidden_test_methods=hidden_methods,
        workspace_root=parent_root,
        runtime=runtime,
    )
    brief_easy = build_task_brief(commit, presentation="easy", **brief_kwargs)
    brief_hard = build_task_brief(commit, presentation="hard", **brief_kwargs)
    brief_easy_path = bundle_dir / "brief_easy.md"
    brief_hard_path = bundle_dir / "brief_hard.md"
    brief_easy_path.write_text(brief_easy, encoding="utf-8")
    brief_hard_path.write_text(brief_hard, encoding="utf-8")

    summary = {
        "validated": True,
        "validator_version": VALIDATOR_VERSION,
        "flake_reruns": flake_reruns,
        "parent_failure_kind": first_diag.kind,
        "hidden_failing_tests": list(first_diag.hidden_failing),
        "parent_exit_codes": [r.exit_code for r, _ in parent_runs],
        "commit_exit_codes": [r.exit_code for r, _ in commit_runs],
        "commit_tests_run": commit_runs[0][0].report.restricted_to(ref_classes).tests_run,
        "commit_wall_s": commit_runs[0][0].wall_seconds,
        "stripped_plugins": stripped,
    }
    prepared = PreparedJavaTask(
        task_id=commit.task_id,
        repository=commit.repository,
        commit_sha=commit.commit_sha,
        parent_sha=commit.parent_sha,
        timestamp=commit.timestamp,
        bundle_dir=bundle_dir,
        workspace_dir=ws_dir,
        hidden_dir=hidden_dir,
        reference_patch_path=ref_patch_path,
        reference_test_files=commit.test_files,
        reference_test_classes=ref_classes,
        main_files=commit.main_files,
        maven_module=module,
        start_source_fingerprint=start_fp,
        brief_easy_path=brief_easy_path,
        brief_hard_path=brief_hard_path,
        parent_failure_excerpt=raw_excerpt,
        validation_summary=summary,
    )
    (bundle_dir / "task_meta.json").write_text(
        json.dumps(prepared.to_dict(), indent=2) + "\n", encoding="utf-8"
    )
    return True, prepared, summary


# ── Task registry (`registry.jsonl` / `rejected.jsonl`) ───────────────────────

def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(row), sort_keys=True) + "\n")


def load_task_registry(out_root: Path) -> dict[str, dict[str, Any]]:
    """Latest `task_meta` per task id from `<out_root>/registry.jsonl`."""
    return {str(r["task_id"]): r for r in _read_jsonl(Path(out_root) / REGISTRY_FILE) if "task_id" in r}


def load_rejected_tasks(out_root: Path) -> dict[str, dict[str, Any]]:
    """Latest rejection per task id from `<out_root>/rejected.jsonl`."""
    return {str(r["task_id"]): r for r in _read_jsonl(Path(out_root) / REJECTED_FILE) if "task_id" in r}


def record_validated_task(out_root: Path, task: PreparedJavaTask) -> None:
    row = task.to_dict()
    row["recorded_at"] = time.time()
    _append_jsonl(Path(out_root) / REGISTRY_FILE, row)


def record_rejected_task(out_root: Path, commit: MinedCommit, info: Mapping[str, Any]) -> None:
    _append_jsonl(
        Path(out_root) / REJECTED_FILE,
        {
            "task_id": commit.task_id,
            "commit_sha": commit.commit_sha,
            "reason": str(info.get("reason", "unknown")),
            "detail": str(info.get("detail", "")),
            "message": str(info.get("message", ""))[:400],
            "validator_version": VALIDATOR_VERSION,
            "recorded_at": time.time(),
        },
    )


def prepare_java_tasks(
    repo_path: Path,
    repository_name: str,
    *,
    out_root: Path,
    since: str | None,
    limit: int,
    target: int,
    flake_reruns: int = 3,
    timeout_s: float = 240.0,
    toolchain: JavaToolchain | None = None,
    retry_rejected: bool = False,
    progress: Callable[[str], None] | None = None,
    only: Sequence[str] = (),
) -> dict[str, Any]:
    """Mine, validate, and register tasks until the registry holds `target` validated tasks.

    Tasks already in the registry are skipped; tasks rejected by the current `VALIDATOR_VERSION`
    are skipped unless `retry_rejected`. Bundles are written under `out_root/<task_id>/`.
    `only` restricts preparation to the given task ids (e.g. `gson-d9b5079eaa`) or SHA prefixes.
    """
    out_root = Path(out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    tc = toolchain or discover_java_toolchain()
    runtime = describe_toolchain(tc)  # the brief's runtime line, from the versions the toolchain reports
    registry = load_task_registry(out_root)
    rejected = load_rejected_tasks(out_root)
    commits = mine_git_candidates(Path(repo_path), repository_name, since=since or None, max_commits=limit)
    if only:
        commits = [c for c in commits if any(c.task_id == o or c.commit_sha.startswith(o) for o in only)]
    newly: list[str] = []
    rejections: list[dict[str, str]] = []
    skipped_registered = 0
    skipped_rejected = 0
    for c in commits:
        if len(registry) >= target:
            break
        if c.task_id in registry:
            skipped_registered += 1
            continue
        prev = rejected.get(c.task_id)
        if prev is not None and not retry_rejected and prev.get("validator_version") == VALIDATOR_VERSION:
            skipped_rejected += 1
            continue
        if progress:
            progress(f"validating {c.task_id}")
        ok, prep, info = validate_and_prepare_java_task(
            Path(repo_path), c, out_root=out_root, toolchain=tc, flake_reruns=flake_reruns, timeout_s=timeout_s,
            runtime=runtime,
        )
        if ok and prep is not None:
            record_validated_task(out_root, prep)
            registry[prep.task_id] = prep.to_dict()
            newly.append(prep.task_id)
        else:
            shutil.rmtree(out_root / c.task_id, ignore_errors=True)
            record_rejected_task(out_root, c, info)
            rejections.append({"task_id": c.task_id, "reason": str(info.get("reason")), "detail": str(info.get("detail", ""))})
        if progress:
            progress(f"{c.task_id}: {'validated' if ok else info.get('reason')} {info.get('detail', '')}")
    return {
        "registry_path": str(out_root / REGISTRY_FILE),
        "rejected_path": str(out_root / REJECTED_FILE),
        "validated_total": len(registry),
        "target": target,
        "newly_validated": newly,
        "rejected": rejections,
        "skipped_registered": skipped_registered,
        "skipped_rejected": skipped_rejected,
        "mined": len(commits),
    }


# ── Hidden reference-test evaluation (D/V/F; never visible to executor/improver) ──

def split_to_hidden_evidence_class(split: SplitKind) -> EvidenceClass:
    if split == SplitKind.DEV:
        return EvidenceClass.D
    if split == SplitKind.HOLDOUT:
        return EvidenceClass.V
    return EvidenceClass.F


def classify_hidden_failure(detail: Mapping[str, str]) -> str:
    """Behavior-level class of one failing hidden test (D-class detail, never shown to improvers).

    - `message_only`: the expected exception type was thrown but an assertion on its message text
      failed (e.g. Truth `value of: assertThrows(...).getMessage()`), i.e. right behavior, different
      wording;
    - `wrong_type`: a different exception type was thrown (`unexpected exception type thrown`);
    - `other`: any other failure or error (wrong value, crash, compile-level error).
    """
    text = f"{detail.get('message', '')}\n{detail.get('trace', '')[:1500]}"
    if "unexpected exception type thrown" in text or "expected instance of" in text:
        return "wrong_type"
    if "getMessage()" in text or "hasMessageThat" in text or "messageThat" in text:
        return "message_only"
    return "other"


def hidden_outcome_details(
    task: "PreparedJavaTask", report: SurefireReport | None, *, applied: bool, timed_out: bool
) -> dict[str, Any]:
    """Test-granular hidden outcome over the task's fail-to-pass set (tests failing on the parent)."""
    f2p = list(task.validation_summary.get("hidden_failing_tests") or ())
    basis = "parent_failing_tests"
    if not f2p and report is not None:
        # Hidden tests did not compile on the parent (new API): every reference test is fail-to-pass.
        f2p = sorted(report.test_ids)
        basis = "all_reference_tests"
        if not f2p:
            # ...and they do not compile on the candidate either: all of them fail.
            n = int(task.validation_summary.get("commit_tests_run") or 0)
            return {
                "f2p_basis": "all_reference_tests (did not compile)",
                "f2p_total": n,
                "f2p_passed": 0,
                "behavior_ok": 0,
                "classes": {"compile_error": n},
                "p2p_regressions": [],
                "evaluable": True,
            }
    if report is None or not applied or timed_out:
        return {
            "f2p_basis": basis,
            "f2p_total": len(f2p),
            "f2p_passed": 0,
            "behavior_ok": 0,
            "classes": {},
            "p2p_regressions": [],
            "evaluable": False,
        }
    per_test: dict[str, str] = {}
    for tid in f2p:
        if tid not in report.test_ids:
            per_test[tid] = "not_run"
        elif tid in report.failing:
            per_test[tid] = classify_hidden_failure(report.details.get(tid, {}))
        else:
            per_test[tid] = "passed"
    counts: dict[str, int] = {}
    for cls in per_test.values():
        counts[cls] = counts.get(cls, 0) + 1
    f2p_set = set(f2p)
    regressions = sorted(t for t in report.failing if t not in f2p_set)
    return {
        "f2p_basis": basis,
        "f2p_total": len(f2p),
        "f2p_passed": counts.get("passed", 0),
        "behavior_ok": counts.get("passed", 0) + counts.get("message_only", 0),
        "classes": counts,
        "per_test": per_test,
        "p2p_regressions": regressions,
        "evaluable": True,
    }


def sandboxed_git_apply(workspace: Path, patch_path: Path, *, timeout_s: float = 120.0) -> tuple[bool, str]:
    """`git apply <patch>` in a candidate copy, inside the kernel sandbox.

    The copy's `.git` (config, attributes, filter drivers) and tree come from the candidate, so git
    must not run on the host there. Returns `(ok, output)`.
    """
    workspace = Path(workspace).resolve()
    res = run_untrusted(
        ["git", "-C", str(workspace), "apply", str(Path(patch_path).resolve())],
        cwd=workspace,
        writable=[workspace],
        readonly=[Path(patch_path)],
        env=tool_env(GIT_CONFIG_NOSYSTEM="1"),
        timeout_s=timeout_s,
    )
    return res.exit_code == 0 and not res.timed_out, res.output


def evaluate_hidden_reference_tests(
    task: PreparedJavaTask,
    candidate_workspace: Path,
    *,
    run_id: str,
    split: SplitKind,
    toolchain: JavaToolchain | None = None,
    log_dir: Path | None = None,
    timeout_s: float = 240.0,
) -> SignalRecord:
    """Evaluate hidden reference tests on an isolated copy of `candidate_workspace` (emits D/V/F class).

    The copy has `src/test/` reset to the pristine task workspace before the reference patch is
    applied, so hidden tests judge the candidate's production code (candidate test edits cannot
    make the patch fail to apply). The record's `findings` carry the test-granular outcome over the
    fail-to-pass set (`hidden_outcome_details`); `status` stays the binary all-pass verdict. The patch
    is applied and the tests run inside the kernel sandbox.
    """
    tc = toolchain or discover_java_toolchain()
    src_fp = workspace_source_fingerprint(candidate_workspace)
    dep_fp = dependency_fingerprint(candidate_workspace)
    ev_class = split_to_hidden_evidence_class(split)
    details: dict[str, Any] = {}

    eval_tmp = Path(tempfile.mkdtemp(prefix="evoh-hidden-"))
    try:
        copy_ws = copy_workspace(candidate_workspace, eval_tmp / "ws", include_git=True)
        reset_test_sources(copy_ws, task.workspace_dir)
        applied, apply_out = sandboxed_git_apply(copy_ws, task.reference_patch_path)
        if not applied:
            status = SignalStatus.FAILED
            summary = f"hidden reference test patch failed to apply: {apply_out[:240]}"
            cmd_str = "git apply reference_tests.patch"
            output = apply_out
            details = hidden_outcome_details(task, None, applied=False, timed_out=False)
        else:
            run = run_maven(
                copy_ws,
                tc.maven_settings(task.maven_module),
                ["test"],
                local_repo=eval_tmp / "m2",
                test_classes=task.reference_test_classes,
                timeout_s=timeout_s,
            )
            ref = run.report.restricted_to(task.reference_test_classes)
            if run.timed_out:
                status = SignalStatus.INCONCLUSIVE
            elif run.exit_code != 0 or ref.failing:
                status = SignalStatus.FAILED
            elif ref.tests_run == 0:
                status = SignalStatus.INCONCLUSIVE
            else:
                status = SignalStatus.PASSED
            details = hidden_outcome_details(task, ref, applied=True, timed_out=run.timed_out)
            summary = (
                f"exit={run.exit_code} ran={ref.tests_run} failed={len(ref.failing)} "
                f"f2p_passed={details['f2p_passed']}/{details['f2p_total']} "
                f"behavior_ok={details['behavior_ok']}/{details['f2p_total']} "
                f"p2p_regressions={len(details['p2p_regressions'])}"
            )
            cmd_str = run.command_str
            output = run.output
    finally:
        shutil.rmtree(eval_tmp, ignore_errors=True)

    sid = f"sig:{run_id}:hidden_ref:{sha256_text(f'{run_id}:{src_fp}')[:8]}"
    raw_log: str | None = None
    if log_dir is not None:
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        lp = log_dir / f"{sid.replace(':', '_')}.log"
        lp.write_text(output, encoding="utf-8")
        raw_log = str(lp)

    return SignalRecord(
        signal_id=sid,
        run_id=run_id,
        signal_kind="hidden_reference_tests",
        producer="maven-surefire-hidden",
        producer_version="3.9.11",
        command=cmd_str,
        config_hash=sha256_text(f"{task.task_id}|{task.reference_test_classes}"),
        source_fingerprint=src_fp,
        dependency_fingerprint=dep_fp,
        coverage=f"hidden_tests:{','.join(task.reference_test_classes)}",
        status=status,
        tag=SignalTag.HARNESS_ADDED,
        evidence_class=ev_class,
        raw_log_path=raw_log,
        findings=(dict(details),) if details else (),
        summary=summary,
        recorded_at=time.time(),
    )
