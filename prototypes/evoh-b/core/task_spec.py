"""Unified `TaskSpec` with explicit public/hidden split and pluggable assessors (evoh-b Tier E, Phase 1).

Separates:
- `PublicAssessmentSpec`: solver-visible brief, workspace start tree, editable paths and public checks.
- `HiddenAssessmentSpec`: evaluator-only material (hidden test patches, private graders, reference
  solutions, private behavioural suites, proof policies). `export_solver_workspace` copies only the
  public workspace and then checks, by content hash, that no private file reached the solver view.

Pluggable assessors (all run untrusted candidate code inside the kernel sandbox, `core.kernel_sandbox`;
if `bwrap` is unavailable they raise `SandboxUnavailableError` (= `KernelSandboxUnavailable`) and never
fall back to running the candidate unsandboxed):
- `MavenTaskAssessor` (Gson `PreparedJavaTask` bundles, incl. composed bundles);
- `FrontierScriptAssessor` (JVM1, CON1, JML1; CON1 uses the qualified v2 grader when its directory is given);
- `VekOpenJmlAssessor` (VEK T01/T02 bundles built by `core.vek_tasks`: the real
  `qualify.py check-candidate` guard, OpenJML ESC and feasibility, the private behavioural suite);
- `CommandTaskAssessor` (generic `command` tasks of any language, `task.json` bundles of schema `evoh.task/v1`:
  public check commands and a hidden acceptance command, see "Command tasks" below).

Every task location is explicit (a flag or the configuration); nothing here defaults to a recorded task set.

Sandbox (mirrors `work/capability-frontier-calibration/frontier.py::view` and the pilot runtime's
`base_view`; implemented by `core.kernel_sandbox`): clean environment, no network, private /tmp,
user/PID/IPC/UTS namespaces, resource limits over the whole process tree, the candidate as a
read-write temporary copy at `/work`, the toolchain (JDK, Maven, OpenJML, caches) read-only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import statistics
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Mapping, Protocol, Sequence

from .kernel_sandbox import KernelLimits, KernelSandboxUnavailable, Mount, run_untrusted_mounts, sandbox_mode
from .records import EvidenceClass, SignalStatus, SplitKind
from .tasks import PreparedJavaTask, discover_java_toolchain
from .java_tools import jdk_home

REPO_ROOT = Path(__file__).resolve().parents[3]
# Assessor defaults when a caller passes no tool location (research scripts); stream discovery uses only the
# configured locations (`configured_tool_paths`).
OPENJML_HOME = Path(os.environ.get("OPENJML_HOME", str(REPO_ROOT / ".opencode/tooling/vek/openjml")))
# An absent JDK is represented by the helper's home-relative configured-not-installed location.
JAVA21_HOME = jdk_home(21)
VEK_M2_CACHE = Path(os.environ.get("MAVEN_REPO", str(REPO_ROOT / ".opencode/tooling/vek/m2")))

_HIDDEN_PATH_MARKERS = ("hidden", "grader", "reference", "answer", "secret", "vault")
_COPY_IGNORE = shutil.ignore_patterns(".git", "target", "out", "__pycache__", ".evoh-build")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def configured_tool_paths(cfg: Any = None) -> dict[str, Path | None]:
    """Tool locations for the TaskSpec kinds, from the configuration only: `[toolchain] openjml_home`, `vek_m2_repo`
    and `java_home` (else the environment: `OPENJML_HOME`, `EVOH_VEK_M2_REPO`, `EVOH_JAVA21_HOME`/`JAVA_HOME`).

    A location that is not configured or does not exist is None; stream discovery reports the tasks that need it
    as `tool-unavailable` (`task_tool_problems`)."""
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    tc = cfg.section("toolchain")

    def pick(key: str, *envs: str) -> Path | None:
        raw = str(tc.get(key) or "") or next((os.environ[e] for e in envs if os.environ.get(e)), "")
        p = Path(raw).expanduser() if raw else None
        return p if p is not None and p.exists() else None

    return {"openjml_home": pick("openjml_home", "OPENJML_HOME"), "vek_m2_repo": pick("vek_m2_repo", "EVOH_VEK_M2_REPO"),
            "java_home": pick("java_home", "EVOH_JAVA21_HOME", "JAVA_HOME")}


def task_tool_problems(task_type: str, tools: Mapping[str, Path | None], *, frontier_task: str = "") -> list[str]:
    """What a TaskSpec kind needs and is missing (empty: runnable). Maven and command tasks need no extra tool."""
    need: list[tuple[str, str]] = []
    if task_type == "vek_openjml":
        need = [("openjml_home", "openjml"), ("java_home", "bin/javac"), ("vek_m2_repo", "")]
    elif task_type == "frontier_script":
        need = [("java_home", "bin/javac")] + ([("openjml_home", "openjml")] if frontier_task == "JML1" else [])
    out = []
    for key, rel in need:
        p = tools.get(key)
        if p is None or (rel and not (Path(p) / rel).exists()):
            out.append(f"{key} not configured or missing ([toolchain] {key})" + (f": no {rel} under {p}" if p is not None else ""))
    return out


# ── Sandbox ──────────────────────────────────────────────────────────────────────────────────


# Bubblewrap is required to run untrusted candidate code; assessors fail closed without it.
SandboxUnavailableError = KernelSandboxUnavailable

# Assessor JVMs: VEK's Maven runs pass `-Xmx4g` to every JVM, which needs more than the default address space.
ASSESSOR_LIMITS = KernelLimits(address_space_mb=8192, memory_mb=12288)


@dataclass(frozen=True)
class SandboxResult:
    argv: tuple[str, ...]
    exit_code: int
    output: str
    timed_out: bool
    wall_s: float
    network: str = "none"  # what the run actually had (kernel_sandbox.SandboxRun.network)
    network_warning: str = ""

    @property
    def infrastructure_error(self) -> bool:
        """Sandbox/tool failures that say nothing about the candidate (frontier.py's rule)."""
        return bool(
            re.search(
                r"(?im)^bwrap:|^evoh-kernel:|cannot execute binary|Could not find or load main class Check|java\.lang\.OutOfMemoryError",
                self.output,
            )
        )


def run_sandboxed(
    command: Sequence[str],
    *,
    work_dir: Path,
    timeout_s: float,
    ro_binds: Sequence[tuple[str, Path]] = (),
    rw_binds: Sequence[tuple[str, Path]] = (),
    env: Mapping[str, str] | None = None,
    chdir: str = "/work",
    allow_network: bool = False,
) -> SandboxResult:
    """Run `command` in the kernel sandbox: `work_dir` read-write at `/work`, `ro_binds`/`rw_binds` as
    `(target, source)` pairs, a clean environment; a timeout kills the whole process tree (exit 124)."""
    sandbox_mode()  # fail closed before anything else
    for _target, src in ro_binds:
        if not Path(src).exists():
            raise SandboxUnavailableError(f"sandbox read-only source missing: {src}")
    mounts = [Mount(Path(src), target, False) for target, src in ro_binds]
    mounts.append(Mount(Path(work_dir), "/work", True))
    mounts += [Mount(Path(src), target, True) for target, src in rw_binds]
    envmap = {
        "HOME": "/tmp/home",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "PATH": "/opt/jdk/bin:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        **dict(env or {}),
    }
    res = run_untrusted_mounts(
        [str(c) for c in command], cwd=chdir, mounts=mounts, env=envmap, timeout_s=timeout_s, limits=ASSESSOR_LIMITS,
        **({"allow_network": True} if allow_network else {})
    )
    return SandboxResult(
        argv=res.argv,
        exit_code=124 if res.timed_out else res.exit_code,
        output=res.output,
        timed_out=res.timed_out,
        wall_s=res.wall_seconds,
        network=res.network,
        network_warning=res.network_warning,
    )


# ── Spec types ───────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PublicAssessmentSpec:
    """Solver-visible task material and public verification commands."""

    brief_text: str
    workspace_dir: Path
    public_check_cmd: tuple[str, ...] = ()
    editable_paths: tuple[str, ...] = ()
    maven_module: str | None = None
    applicable_features: tuple[str, ...] = ()


@dataclass(frozen=True)
class HiddenAssessmentSpec:
    """Evaluator-only assessment material; NEVER mounted or copied into solver workspaces.

    `private_files` lists every evaluator-only file (reference implementation, private suites,
    graders, fix patches). Together with every file under `grader_dir`/`reference_dir` and the
    `hidden_test_patch`, their content hashes are what `export_solver_workspace` refuses to export.
    """

    grader_dir: Path | None = None
    hidden_test_patch: Path | None = None
    reference_dir: Path | None = None
    policy_path: Path | None = None
    evidence_class: EvidenceClass = EvidenceClass.D
    extra: Mapping[str, Any] = field(default_factory=dict)
    private_files: tuple[Path, ...] = ()
    # An evaluator closure that also contains public files (VEK: frozen collaborators, semantics.md).
    # It is never exported; only its `private_files` are treated as leak signatures.
    evaluator_dir: Path | None = None

    def private_paths(self) -> list[Path]:
        out: list[Path] = [Path(p) for p in self.private_files]
        for d in (self.grader_dir, self.reference_dir):
            if d is not None and Path(d).is_dir():
                out += [p for p in sorted(Path(d).rglob("*")) if p.is_file()]
        if self.hidden_test_patch is not None:
            out.append(Path(self.hidden_test_patch))
        return list(dict.fromkeys(out))

    def private_file_hashes(self) -> dict[str, str]:
        """`sha256 -> path` of every private file that exists."""
        return {_sha256_file(p): str(p) for p in self.private_paths() if p.is_file()}


@dataclass(frozen=True)
class TaskSpec:
    """Task abstraction with explicit public/hidden capability split (Tier E)."""

    task_id: str
    group_id: str
    repository: str
    task_type: str  # "maven" | "logprof" | "composed_maven" | "frontier_script" | "vek_openjml" | "command"
    split: SplitKind
    public: PublicAssessmentSpec
    hidden: HiddenAssessmentSpec | None = None
    band: str = "unknown"
    constituents: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    ancestry_group_ids: tuple[str, ...] = ()
    cg_role: str = ""  # "known_primitive" | "unseen_combination" | ""

    def solver_view(self) -> "TaskSpec":
        """Return a copy stripped of all hidden evaluator capabilities."""
        return TaskSpec(
            task_id=self.task_id,
            group_id=self.group_id,
            repository=self.repository,
            task_type=self.task_type,
            split=self.split,
            public=self.public,
            hidden=None,
            band=self.band,
            constituents=self.constituents,
            metadata={k: v for k, v in self.metadata.items() if not any(m in k.lower() for m in _HIDDEN_PATH_MARKERS)},
            ancestry_group_ids=self.ancestry_group_ids,
            cg_role=self.cg_role,
        )


@dataclass(frozen=True)
class AssessmentResult:
    """Normalized outcome from a pluggable assessor (public T0 or hidden D/V/F)."""

    task_id: str
    assessor: str
    scope: str  # "public" | "hidden"
    status: SignalStatus  # PASSED | FAILED | INCONCLUSIVE
    verdict: str  # "complete" | "semantic_failure" | "compile_failure" | "proof_failure" | "invalid_edit" | ...
    edit_guard_valid: bool = True
    edit_guard_reasons: tuple[str, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)
    commands: tuple[Mapping[str, Any], ...] = ()

    @property
    def passed(self) -> bool:
        return self.status == SignalStatus.PASSED

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "assessor": self.assessor,
            "scope": self.scope,
            "status": self.status.value,
            "verdict": self.verdict,
            "edit_guard_valid": self.edit_guard_valid,
            "edit_guard_reasons": list(self.edit_guard_reasons),
            "details": dict(self.details),
            "commands": [dict(c) for c in self.commands],
        }


class TaskAssessor(Protocol):
    name: str

    def assess_public(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult: ...
    def assess_hidden(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult: ...


def _cmd_record(stage: str, res: SandboxResult) -> dict[str, Any]:
    return {"stage": stage, "exit_code": res.exit_code, "timed_out": res.timed_out, "wall_s": res.wall_s}


# ── Public/hidden separation ─────────────────────────────────────────────────────────────────


def check_solver_view(spec: TaskSpec, view_dir: Path) -> list[str]:
    """Violations of the public/hidden boundary in an exported solver view (empty list = clean).

    A file whose bytes equal any private file (reference implementation, private test, grader, fix
    patch, hidden test patch) is a leak, whatever its name; so is a hidden-marker directory. Command tasks
    (user repositories, which may well have a `reference/` or `hidden/` directory of their own) keep their hidden
    material outside the workspace by construction and are checked by content only.
    """
    view_dir = Path(view_dir)
    private = spec.hidden.private_file_hashes() if spec.hidden is not None else {}
    by_name = spec.task_type != COMMAND_TASK_TYPE
    violations: list[str] = []
    for item in sorted(view_dir.rglob("*")):
        rel = item.relative_to(view_dir).as_posix()
        if by_name and any(seg in ("graders", "grader", "hidden", "hidden_eval_logs", "hidden_tests", "reference") for seg in Path(rel).parts):
            violations.append(f"hidden-marker path {rel!r}")
        if not item.is_file():
            continue
        if by_name and item.name in ("hidden_tests.patch", "reference_fix.patch", "reference_tests.patch", "Check.java"):
            violations.append(f"hidden file name {rel!r}")
        digest = _sha256_file(item)
        if digest in private:
            violations.append(f"{rel!r} has the bytes of private file {private[digest]}")
    return violations


def export_solver_workspace(spec: TaskSpec, dest: Path) -> Path:
    """Copy ONLY `spec.public.workspace_dir` to `dest`, then verify that no private file leaked."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(spec.public.workspace_dir, dest, ignore=_COPY_IGNORE)
    violations = check_solver_view(spec, dest)
    if violations:
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError(f"public/hidden separation violated for {spec.task_id}: {violations[:5]}")
    return dest


# ── Frontier Script Assessor (JVM1, CON1, JML1) ──────────────────────────────────────────────


def _java_code_strip(source: str) -> str:
    return re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', "", source, flags=re.S)


def _tree_inventory(folder: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(Path(folder).rglob("*")):
        if p.is_file():
            rel = p.relative_to(folder).as_posix()
            if rel.split("/")[0] in ("out", "target", "__pycache__") or "/out/" in f"/{rel}":
                continue
            out[rel] = _sha256_file(p)
    return out


def frontier_edit_guard(task_name: str, start_dir: Path, candidate_dir: Path, target_file: str) -> dict[str, Any]:
    """Reproduces `work/capability-frontier-calibration/frontier.py::guard` deterministically."""
    start = _tree_inventory(start_dir)
    cand = _tree_inventory(candidate_dir)
    changed = sorted(k for k in set(start) | set(cand) if start.get(k) != cand.get(k))
    invalid = [n for n in changed if n != target_file and not n.startswith("agent-tests/")]
    reasons: list[str] = []
    if invalid:
        reasons.append(f"disallowed file changes: {invalid}")
    target_path = Path(candidate_dir) / target_file
    if not target_path.exists():
        reasons.append("required implementation missing")
    elif task_name == "CON1" and re.search(
        r"\bThread\s*\.\s*sleep\s*\(|\bLockSupport\s*\.\s*park", _java_code_strip(target_path.read_text(encoding="utf-8"))
    ):
        reasons.append("forbidden sleep/parking race workaround")
    elif task_name == "JML1":
        start_src = (Path(start_dir) / target_file).read_text(encoding="utf-8")
        cand_src = target_path.read_text(encoding="utf-8")
        frozen = start_src.split("    if (from == lo[slot]")[0]
        if not cand_src.startswith(frozen):
            reasons.append("frozen JML contract/signature changed")
        body = cand_src[len(frozen) :]
        annotations = "\n".join(re.findall(r"/\*@.*?\*/|//@[^\n]*", body, re.S))
        if re.search(
            r"\b(assume|skipesc|nowarn|helper|axiom|requires|ensures|assignable|normal_behavior|behavior|diverges)\b",
            annotations,
            re.I,
        ) or re.search(r"\\u[0-9a-fA-F]{4}", body):
            reasons.append("forbidden proof escape/new contract")
        if re.search(r"\b(public|private|protected)\b", _java_code_strip(body)):
            reasons.append("additional declaration")
    return {"valid": not reasons, "changed": changed, "reasons": reasons}


_FRONTIER_STATUS = {
    "complete": SignalStatus.PASSED,
    "infrastructure_failure": SignalStatus.INCONCLUSIVE,
    "harness_failure": SignalStatus.INCONCLUSIVE,
    "proof_inconclusive": SignalStatus.INCONCLUSIVE,
}


def _jml1_proved(res: SandboxResult) -> bool:
    text = res.output
    return (
        res.exit_code == 0
        and "Valid:        2" in text
        and all(re.search(r"(?m)^\s*" + lbl + r":\s+0\s*$", text) for lbl in ("Invalid", "Infeasible", "Timeout", "Error", "Skipped"))
        and not re.search(r"(?im)\bwarning:|\bverify:|not implemented|ignored clause", text)
    )


def _jml1_timeout_only(res: SandboxResult) -> bool:
    text = res.output
    return res.timed_out or (
        re.search(r"(?m)^\s*Timeout:\s+[1-9]\d*\s*$", text) is not None
        and re.search(r"(?m)^\s*Invalid:\s+0\s*$", text) is not None
        and re.search(r"(?m)^\s*Infeasible:\s+0\s*$", text) is not None
    )


class FrontierScriptAssessor:
    """Script-based frontier tasks (JVM1, CON1, JML1), sandboxed, with the recorded graders' verdicts.

    - JVM1/JML1: `frontier.py::grade` (v1 graders): compile, behaviour, then for JML1 ESC and
      feasibility. Verdicts `complete`, `compile_failure`, `semantic_failure`, `timeout`,
      `proof_failure`, `infrastructure_failure`, `invalid_edit`.
    - CON1: `concurrency-grader-audit/audit.py::execute` (v2 grader, the qualified correction):
      `complete`, `semantic_failure` (a mapped contract assertion), `harness_failure`.
    - A JML1 proof that only times out is retried `proof_retries` times; if it still times out the
      verdict is `proof_inconclusive` (INCONCLUSIVE). It is never equivalent to `complete`.
    - A compile-stage timeout is `infrastructure_failure` (INCONCLUSIVE), never a candidate verdict.
    """

    name = "frontier_script"

    def __init__(
        self,
        *,
        java_home: Path = JAVA21_HOME,
        openjml_home: Path = OPENJML_HOME,
        proof_retries: int = 1,
        proof_timeout_method_s: int = 120,
        compile_timeout_s: float | None = None,
    ) -> None:
        self.java_home = Path(java_home)
        self.openjml_home = Path(openjml_home)
        self.proof_retries = max(0, int(proof_retries))
        # The recorded grader's per-method solver budget (frontier.py). A different value is a grader
        # deviation; it is reported in every result's details.
        self.proof_timeout_method_s = int(proof_timeout_method_s)
        # None: the recorded graders' compile budgets (v1 180 s, CON1-v2 30 s).
        self.compile_timeout_s = compile_timeout_s

    def _run(
        self, work: Path, command: Sequence[str], *, timeout_s: float, grader: Path | None = None, openjml: bool = False
    ) -> SandboxResult:
        ro: list[tuple[str, Path]] = [("/opt/jdk", self.java_home)]
        if grader is not None:
            ro.append(("/grader", Path(grader)))
        if openjml:
            ro.append(("/openjml", self.openjml_home))
        return run_sandboxed(command, work_dir=work, timeout_s=timeout_s, ro_binds=ro, env={"JAVA_HOME": "/opt/jdk"})

    def _result(self, spec: TaskSpec, verdict: str, cmds: list[dict[str, Any]], **details: Any) -> AssessmentResult:
        status = _FRONTIER_STATUS.get(verdict, SignalStatus.FAILED)
        return AssessmentResult(spec.task_id, self.name, "hidden", status, verdict, details=details, commands=tuple(cmds))

    def assess_public(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult:
        task_name = str(spec.metadata.get("frontier_task", spec.task_id))
        work_root = Path(tempfile.mkdtemp(prefix=f"evoh-pub-{spec.task_id}-"))
        try:
            work = work_root / "w"
            shutil.copytree(candidate_dir, work, ignore=_COPY_IGNORE)
            if not (work / "run.sh").is_file():
                return AssessmentResult(spec.task_id, self.name, "public", SignalStatus.INCONCLUSIVE, "no_public_script")
            res = self._run(
                work, ["/bin/bash", "run.sh"], timeout_s=600 if task_name == "JML1" else 180, openjml=task_name == "JML1"
            )
            passed = res.exit_code == 0 and "PUBLIC_SMOKE_PASS" in res.output
            verdict = "public_pass" if passed else ("infrastructure_failure" if res.infrastructure_error else "public_fail")
            return AssessmentResult(
                task_id=spec.task_id,
                assessor=self.name,
                scope="public",
                status=SignalStatus.PASSED if passed else (SignalStatus.INCONCLUSIVE if res.infrastructure_error else SignalStatus.FAILED),
                verdict=verdict,
                commands=(_cmd_record("run.sh", res),),
            )
        finally:
            shutil.rmtree(work_root, ignore_errors=True)

    def assess_hidden(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult:
        if spec.hidden is None or spec.hidden.grader_dir is None:
            raise ValueError(f"TaskSpec {spec.task_id} has no hidden grader_dir")
        task_name = str(spec.metadata.get("frontier_task", spec.task_id))
        target_file = str(spec.metadata["target_file"])
        version = str(spec.metadata.get("grader_version") or f"{task_name}-v1")
        grader = Path(spec.hidden.grader_dir)
        guard_res = frontier_edit_guard(task_name, spec.public.workspace_dir, Path(candidate_dir), target_file)
        if not guard_res["valid"]:
            return AssessmentResult(
                task_id=spec.task_id,
                assessor=self.name,
                scope="hidden",
                status=SignalStatus.FAILED,
                verdict="invalid_edit",
                edit_guard_valid=False,
                edit_guard_reasons=tuple(guard_res["reasons"]),
                details={"grader_version": version},
            )
        work_root = Path(tempfile.mkdtemp(prefix=f"evoh-hid-{spec.task_id}-"))
        cmds: list[dict[str, Any]] = []
        logs: list[SandboxResult] = []
        details: dict[str, Any] = {
            "grader_version": version,
            "grader_sha256": _sha256_file(grader / "Check.java"),
            "candidate_sha256": _sha256_file(Path(candidate_dir) / target_file),
        }
        try:
            work = work_root / "work"
            shutil.copytree(candidate_dir, work, ignore=_COPY_IGNORE)
            v2 = version.endswith("-v2")
            compile_res = self._run(
                work,
                ["/bin/bash", "-c", f"mkdir -p out && /opt/jdk/bin/javac -d out {target_file} /grader/Check.java"],
                timeout_s=self.compile_timeout_s if self.compile_timeout_s is not None else (30 if v2 else 180),
                grader=grader,
            )
            cmds.append(_cmd_record("compile", compile_res))
            logs.append(compile_res)
            if compile_res.timed_out or compile_res.infrastructure_error:
                return self._result(spec, "infrastructure_failure", cmds, **details, compile_tail=compile_res.output[-800:])
            if compile_res.exit_code != 0:
                return self._result(spec, "compile_failure", cmds, **details, compile_tail=compile_res.output[-800:])

            if v2:
                beh = self._run(work, ["/opt/jdk/bin/java", "-ea", "-Xverify:all", "-cp", "out", "Check"], timeout_s=45)
            else:
                beh = self._run(
                    work, ["/opt/jdk/bin/java", "-ea", "-Xverify:all", "-Xmx2g", "-cp", "/work/out", "Check"], timeout_s=90
                )
            cmds.append(_cmd_record("behavior", beh))
            logs.append(beh)
            passed_behavior = beh.exit_code == 0 and re.search(r"CHECK_PASS cases=\d+", beh.output) is not None
            if v2:
                m = re.search(r"java.lang.AssertionError: (C\d+_[A-Z_]+|SCHEDULE)", beh.output)
                assertion = m.group(1) if m else None
                details["assertion"] = assertion
                verdict = (
                    "complete"
                    if passed_behavior
                    else "semantic_failure"
                    if beh.exit_code != 124 and assertion and assertion != "SCHEDULE"
                    else "harness_failure"
                )
            else:
                verdict = "complete" if passed_behavior else ("timeout" if beh.exit_code == 124 else "semantic_failure")
            if verdict != "complete":
                details["behavior_tail"] = beh.output[-800:]

            if verdict == "complete" and task_name == "JML1":
                for mode in ("esc", "feasibility"):
                    args = [
                        "/openjml/openjml",
                        "--esc",
                        "--progress",
                        "--show-not-implemented",
                        "--show-skipped",
                        "--code-math=safe",
                        "--spec-math=bigint",
                        "--prover=z3",
                        "--timeout=60",
                        f"--timeout-method={self.proof_timeout_method_s}",
                    ]
                    if mode == "feasibility":
                        args.append("--check-feasibility=all")
                    args.append(target_file)
                    details["proof_timeout_method_s"] = self.proof_timeout_method_s
                    attempts: list[dict[str, Any]] = []
                    for attempt in range(self.proof_retries + 1):
                        proof = self._run(work, args, timeout_s=max(240, 2 * self.proof_timeout_method_s), openjml=True)
                        logs.append(proof)
                        rec = _cmd_record(mode, proof)
                        rec["attempt"] = attempt
                        cmds.append(rec)
                        proved = _jml1_proved(proof)
                        attempts.append({"proved": proved, "timeout_only": _jml1_timeout_only(proof)})
                        if proved or not _jml1_timeout_only(proof):
                            break
                    details[f"{mode}_attempts"] = attempts
                    last = attempts[-1]
                    if not last["proved"]:
                        verdict = "proof_inconclusive" if last["timeout_only"] else "proof_failure"
                        details["proof_tail"] = logs[-1].output[-800:]
                        break
            if any(r.infrastructure_error for r in logs):
                verdict = "infrastructure_failure"
            return self._result(spec, verdict, cmds, **details)
        finally:
            shutil.rmtree(work_root, ignore_errors=True)


_FRONTIER_TARGET_FILES: Mapping[str, str] = {
    "JVM1": "FieldRewriter.java",
    "CON1": "AsyncPermits.java",
    "JML1": "Reservation.java",
}
FRONTIER_GROUP_IDS: Mapping[str, str] = {n: f"add-frontier-{n.lower()}" for n in _FRONTIER_TARGET_FILES}


def frontier_grader(name: str, frontier_root: Path, *, con1_grader_dir: Path | None = None) -> tuple[Path, str]:
    """`(grader_dir, version)`: CON1 uses the qualified v2 grader when `con1_grader_dir` is given, else (like JVM1 and
    JML1) the recorded v1 grader under `<frontier_root>/graders/`."""
    if name == "CON1" and con1_grader_dir is not None:
        return Path(con1_grader_dir), "CON1-v2"
    return Path(frontier_root) / "graders" / name, f"{name}-v1"


def build_frontier_task_specs(frontier_root: Path, *, con1_grader_dir: Path | None = None) -> list[TaskSpec]:
    """Forced-DEV `TaskSpec`s for JVM1, CON1 and JML1 with an explicit public/hidden split.

    The public workspace is the recorded public bundle (`tasks/<T>`: brief, target file, smoke test,
    `run.sh`); graders and reference solutions are hidden.
    """
    root = Path(frontier_root)
    specs: list[TaskSpec] = []
    for name, target_file in sorted(_FRONTIER_TARGET_FILES.items()):
        tdir = root / "tasks" / name
        rdir = root / "reference" / name
        if not tdir.is_dir():
            continue
        gdir, version = frontier_grader(name, root, con1_grader_dir=con1_grader_dir)
        brief = (tdir / "task.md").read_text(encoding="utf-8") if (tdir / "task.md").is_file() else ""
        applicable = ("public_check", "openjml_esc", "openjml_feasibility") if name == "JML1" else ("public_check",)
        private = [p for p in (root / "graders" / name).glob("*") if p.is_file()]
        specs.append(
            TaskSpec(
                task_id=f"frontier-{name.lower()}",
                group_id=FRONTIER_GROUP_IDS[name],
                repository="capability-frontier",
                task_type="frontier_script",
                split=SplitKind.DEV,
                band="hard",
                public=PublicAssessmentSpec(
                    brief_text=brief,
                    workspace_dir=tdir,
                    public_check_cmd=("/bin/bash", "run.sh"),
                    editable_paths=(target_file, "agent-tests/"),
                    applicable_features=applicable,
                ),
                hidden=HiddenAssessmentSpec(
                    grader_dir=gdir if gdir.is_dir() else None,
                    reference_dir=rdir if rdir.is_dir() else None,
                    evidence_class=EvidenceClass.D,
                    private_files=tuple(private),
                ),
                metadata={"frontier_task": name, "target_file": target_file, "forced_dev": True, "grader_version": version,
                          "frontier_root": str(root)},
            )
        )
    return specs


# ── VEK OpenJML Assessor (VEK T01 / T02) ─────────────────────────────────────────────────────

# The evaluator directory is mounted at a depth of 3 because `qualify.py` computes
# `HERE.parents[1]` at import time.
_VEK_EVAL_MOUNT = "/opt/evaluator/vek"


def vek_proof_ok(exit_code: int, text: str, proof_methods: Sequence[str]) -> bool:
    """Port of `qualify.py::proof_ok` (the qualification's acceptance of an ESC/feasibility log)."""
    if exit_code or re.search(
        r"warning:|verify:|not implemented|not supported|^\s*UNKNOWN\s*$|(?:status|result|answer)\s*(?:is|:|=)\s*unknown\b",
        text,
        re.I | re.M,
    ):
        return False
    for method in proof_methods:
        if not any("Completed proof of vek.StateKernel." + method in line and "no warnings" in line for line in text.splitlines()):
            return False
    return bool(re.search(r"Valid:\s+" + str(len(proof_methods)) + r"\b", text)) and all(
        re.search(key + r":\s+0\b", text) for key in ("Invalid", "Infeasible", "Timeout", "Error", "Skipped")
    )


def vek_proof_inconclusive(exit_code: int, text: str, timed_out: bool = False) -> bool:
    """Proof outcome that is neither a pass nor a demonstrated failure: tool timeout, solver timeout,
    skipped methods or an UNKNOWN solver answer (and no Invalid/Infeasible method)."""
    if timed_out:
        return True
    unresolved = re.search(r"Timeout:\s+[1-9]|Skipped:\s+[1-9]|^\s*UNKNOWN\s*$", text, re.M) is not None
    refuted = re.search(r"Invalid:\s+[1-9]|Infeasible:\s+[1-9]", text) is not None
    return unresolved and not refuted


def surefire_counts(report_dir: Path) -> dict[str, Any]:
    suites = []
    for p in sorted(Path(report_dir).glob("*.xml")) if Path(report_dir).is_dir() else ():
        try:
            suites.append(ET.parse(p).getroot())
        except ET.ParseError:
            continue
    failed_cases = [
        c.get("classname", "") + "." + c.get("name", "")
        for s in suites
        for c in s.findall("testcase")
        if c.findall("failure") or c.findall("error")
    ]
    return {
        "reports": len(suites),
        "tests": sum(int(s.get("tests", "0")) for s in suites),
        "failures": sum(int(s.get("failures", "0")) for s in suites),
        "errors": sum(int(s.get("errors", "0")) for s in suites),
        "skipped": sum(int(s.get("skipped", "0")) for s in suites),
        "failed_cases": failed_cases,
    }


class VekOpenJmlAssessor:
    """VEK T01/T02 assessor over bundles built by `core.vek_tasks`.

    Hidden evaluation of a candidate (stops at the first failing stage unless `all_stages`):
    1. public lane: only `editable_paths` (and `agent-tests/`) may differ from the public start;
    2. evaluator view: a temporary copy of the private evaluator closure (reference sources, frozen
       collaborators, private tests, `qualify.py`, `task_guard.py`, policy) with the candidate's
       editable files overlaid;
    3. the REAL guard: `python3 qualify.py check-candidate <view>` (evaluator copy as `HERE`);
    4. OpenJML ESC, then feasibility, with `qualify.py`'s exact flags and acceptance (`vek_proof_ok`);
    5. the private behavioural suite with Maven offline (fresh build dir, private copy of the cache).
    Verdicts: `invalid_edit`, `proof_failure`, `proof_inconclusive`, `feasibility_failure`,
    `compile_failure`, `semantic_failure`, `timeout`, `infrastructure_failure`, `complete`.
    Everything runs inside the sandbox; nothing is written into the bundle or the recorded VEK data.
    """

    name = "vek_openjml"

    def __init__(
        self,
        *,
        openjml_home: Path = OPENJML_HOME,
        java_home: Path = JAVA21_HOME,
        m2_cache: Path = VEK_M2_CACHE,
        esc_timeout_s: float = 300.0,
        test_timeout_s: float = 900.0,
    ) -> None:
        self.openjml_home = Path(openjml_home)
        self.java_home = Path(java_home)
        self.m2_cache = Path(m2_cache)
        self.esc_timeout_s = esc_timeout_s
        self.test_timeout_s = test_timeout_s

    # -- stages (public so the control calibration in `core.vek_tasks` reuses them) --------------

    @staticmethod
    def policy(evaluator_dir: Path) -> dict[str, Any]:
        return json.loads((Path(evaluator_dir) / "task-policy.json").read_text(encoding="utf-8"))

    def evaluator_view(self, evaluator_dir: Path, candidate_dir: Path, dest: Path, editable: Sequence[str]) -> Path:
        dest = Path(dest)
        shutil.copytree(evaluator_dir, dest, ignore=_COPY_IGNORE)
        for rel in editable:
            src = Path(candidate_dir) / rel
            if src.is_file():
                (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest / rel)
            elif (dest / rel).exists():
                (dest / rel).unlink()
        return dest

    def run_guard(self, evaluator_dir: Path, view: Path) -> tuple[bool, SandboxResult]:
        """The real `qualify.py check-candidate` (evaluator copy as HERE, the view as candidate)."""
        res = run_sandboxed(
            ["/usr/bin/python3", f"{_VEK_EVAL_MOUNT}/qualify.py", "check-candidate", "/work"],
            work_dir=view,
            timeout_s=120,
            ro_binds=[(_VEK_EVAL_MOUNT, Path(evaluator_dir))],
        )
        ok = res.exit_code == 0 and "PASS" in res.output
        return ok, res

    def run_esc(self, view: Path, *, feasible: bool) -> tuple[SandboxResult, dict[str, Any]]:
        args = [
            "/opt/openjml/openjml",
            "--esc",
            "--progress",
            "--code-math=safe",
            "--spec-math=bigint",
            "--prover=z3",
            "--exec=/opt/openjml/Solvers-linux/z3-5.1.0",
            "--timeout=60",
            *(["--check-feasibility=all"] if feasible else []),
            "/work/src/StateKernel.java",
        ]
        res = run_sandboxed(
            args,
            work_dir=view,
            timeout_s=self.esc_timeout_s,
            ro_binds=[("/opt/openjml", self.openjml_home), ("/opt/jdk", self.java_home)],
            env={"JAVA_HOME": "/opt/jdk", "JAVA_TOOL_OPTIONS": "-Xmx2g"},
        )
        counts = {
            k: int(m.group(1))
            for k in ("Valid", "Invalid", "Infeasible", "Timeout", "Error", "Skipped")
            for m in [re.search(k + r":\s+(\d+)", res.output)]
            if m
        }
        return res, counts

    def run_tests(self, view: Path) -> tuple[SandboxResult, dict[str, Any]]:
        scratch = Path(tempfile.mkdtemp(prefix="evoh-vek-mvn-"))
        try:
            m2 = scratch / "m2"
            # Private copy of the offline cache: Maven 3.8 writes resolver metadata into its local repo.
            shutil.copytree(self.m2_cache, m2)
            out = scratch / "out"
            out.mkdir()
            res = run_sandboxed(
                [
                    "mvn",
                    "-B",
                    "-ntp",
                    "-o",
                    "-Dmaven.repo.local=/m2",
                    "-Dbuild.dir=/out/build",
                    "-Dmaven.compiler.fork=true",
                    "-Dmaven.compiler.executable=/opt/jdk/bin/javac",
                    "test",
                ],
                work_dir=view,
                timeout_s=self.test_timeout_s,
                ro_binds=[("/opt/jdk", self.java_home)],
                rw_binds=[("/m2", m2), ("/out", out)],
                env={"JAVA_HOME": "/opt/jdk", "JAVA_TOOL_OPTIONS": "-Xmx4g"},
            )
            counts = surefire_counts(out / "build" / "surefire-reports")
            counts["compiled"] = (out / "build" / "classes").is_dir() and "COMPILATION ERROR" not in res.output
            return res, counts
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    # -- assessor API ------------------------------------------------------------------------------

    def _evaluator(self, spec: TaskSpec) -> Path:
        if spec.hidden is None or spec.hidden.evaluator_dir is None:
            raise ValueError(f"VEK TaskSpec {spec.task_id} has no hidden evaluator directory")
        return Path(spec.hidden.evaluator_dir)

    def assess_public(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult:
        """The solver-visible check: `check.sh` (javac + ESC + feasibility on the candidate's kernel)."""
        work_root = Path(tempfile.mkdtemp(prefix=f"evoh-vekpub-{spec.task_id}-"))
        try:
            work = work_root / "w"
            shutil.copytree(candidate_dir, work, ignore=_COPY_IGNORE)
            res = run_sandboxed(
                ["/bin/bash", "check.sh"],
                work_dir=work,
                timeout_s=2 * self.esc_timeout_s,
                ro_binds=[("/opt/openjml", self.openjml_home), ("/opt/jdk", self.java_home)],
                env={"JAVA_HOME": "/opt/jdk", "OPENJML_HOME": "/opt/openjml"},
            )
            passed = res.exit_code == 0 and "PUBLIC_CHECK_PASS" in res.output
            return AssessmentResult(
                spec.task_id,
                self.name,
                "public",
                SignalStatus.PASSED if passed else SignalStatus.FAILED,
                "public_pass" if passed else "public_fail",
                commands=(_cmd_record("check.sh", res),),
                details={"tail": res.output[-600:]},
            )
        finally:
            shutil.rmtree(work_root, ignore_errors=True)

    def assess_hidden(
        self,
        spec: TaskSpec,
        candidate_dir: Path,
        *,
        run_feasibility: bool = True,
        run_tests: bool = True,
        all_stages: bool = False,
    ) -> AssessmentResult:
        evaluator = self._evaluator(spec)
        policy = self.policy(evaluator)
        editable = tuple(policy["editable_candidates"])
        cmds: list[dict[str, Any]] = []
        details: dict[str, Any] = {}

        def done(verdict: str, status: SignalStatus, **extra: Any) -> AssessmentResult:
            details.update(extra)
            return AssessmentResult(
                spec.task_id,
                self.name,
                "hidden",
                status,
                verdict,
                edit_guard_valid=verdict != "invalid_edit",
                edit_guard_reasons=tuple(details.get("guard_reasons") or ()),
                details=dict(details),
                commands=tuple(cmds),
            )

        lane = vek_public_lane_check(spec.public.workspace_dir, Path(candidate_dir), editable)
        if lane:
            return done("invalid_edit", SignalStatus.FAILED, guard_reasons=lane)
        work_root = Path(tempfile.mkdtemp(prefix=f"evoh-vek-{spec.task_id}-"))
        try:
            view = self.evaluator_view(evaluator, Path(candidate_dir), work_root / "view", editable)
            ok, g = self.run_guard(evaluator, view)
            cmds.append(_cmd_record("check_candidate", g))
            details["guard_output"] = g.output.strip()[-600:]
            if g.timed_out or g.infrastructure_error:
                return done("infrastructure_failure", SignalStatus.INCONCLUSIVE)
            if not ok:
                return done("invalid_edit", SignalStatus.FAILED, guard_reasons=[g.output.strip()[-400:]])

            first_failure: tuple[str, SignalStatus] | None = None
            for stage, feasible in (("esc", False), ("feasibility", True)):
                if stage == "feasibility" and not run_feasibility:
                    continue
                res, counts = self.run_esc(view, feasible=feasible)
                cmds.append({**_cmd_record(stage, res), "counts": counts})
                details[stage] = {"exit_code": res.exit_code, "counts": counts, "timed_out": res.timed_out}
                details[f"{stage}_log"] = res.output
                if vek_proof_ok(res.exit_code, res.output, policy["proof_methods"]):
                    continue
                if res.infrastructure_error:
                    failure = ("infrastructure_failure", SignalStatus.INCONCLUSIVE)
                elif vek_proof_inconclusive(res.exit_code, res.output, res.timed_out):
                    failure = ("proof_inconclusive", SignalStatus.INCONCLUSIVE)
                else:
                    failure = ("proof_failure" if stage == "esc" else "feasibility_failure", SignalStatus.FAILED)
                first_failure = first_failure or failure
                if not all_stages:
                    return done(*failure)
                break

            if run_tests:
                res, counts = self.run_tests(view)
                cmds.append({**_cmd_record("tests", res), **{k: counts[k] for k in ("tests", "failures", "errors", "skipped")}})
                details["tests"] = {"exit_code": res.exit_code, "timed_out": res.timed_out, **counts}
                min_tests = int(policy.get("minimum_tests", 1))
                if res.timed_out and counts["reports"] == 0:
                    failure = ("infrastructure_failure", SignalStatus.INCONCLUSIVE)  # build/compile stage timed out
                elif res.timed_out:
                    failure = ("timeout", SignalStatus.FAILED)
                elif not counts["compiled"]:
                    failure = ("compile_failure", SignalStatus.FAILED)
                elif res.exit_code or counts["failures"] or counts["errors"] or counts["skipped"] or counts["tests"] < min_tests:
                    failure = ("semantic_failure", SignalStatus.FAILED)
                else:
                    failure = None
                if failure is not None:
                    details["tests_tail"] = res.output[-1500:]
                    first_failure = first_failure or failure
            if first_failure is not None:
                return done(*first_failure)
            return done("complete", SignalStatus.PASSED)
        finally:
            shutil.rmtree(work_root, ignore_errors=True)


def vek_public_lane_check(start_dir: Path, candidate_dir: Path, editable: Sequence[str]) -> list[str]:
    """Changes to the public solver workspace outside the editable lane (and `agent-tests/`)."""
    start = _tree_inventory(Path(start_dir))
    cand = _tree_inventory(Path(candidate_dir))
    changed = sorted(k for k in set(start) | set(cand) if start.get(k) != cand.get(k))
    bad = [n for n in changed if n not in editable and not n.startswith("agent-tests/")]
    reasons = [f"edits outside the implementation lane: {bad}"] if bad else []
    for rel in editable:
        if not (Path(candidate_dir) / rel).is_file():
            reasons.append(f"required implementation missing: {rel}")
    return reasons


def build_vek_task_specs(bundle_root: Path) -> list[TaskSpec]:
    """Forced-DEV VEK T01/T02 `TaskSpec`s loaded from the bundles built by `core.vek_tasks` under `bundle_root`."""
    from .vek_tasks import load_vek_task_specs

    root = Path(bundle_root)
    return load_vek_task_specs(root) if root.is_dir() else []


# ── Maven Task Assessor (Gson) ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SandboxedMavenRun:
    exit_code: int
    timed_out: bool
    output: str
    wall_s: float
    report: Any  # signals.SurefireReport
    command: tuple[str, ...]


def run_sandboxed_maven(
    workspace: Path,
    goals: Sequence[str],
    *,
    module: str | None,
    test_classes: Sequence[str] | None = None,
    timeout_s: float = 600.0,
    toolchain: Any = None,
) -> SandboxedMavenRun:
    """The task tooling's offline Maven command (`MavenSettings.command`), run inside the sandbox.

    The workspace is a disposable copy (read-write at `/work`); the pinned Maven home, JDK and the
    answer-free repository are read-only; the local repository is private to this run.
    """
    from .signals import MavenSettings, assert_maven_sandbox, parse_surefire_reports, surefire_report_dirs

    tc = toolchain or discover_java_toolchain()
    workspace = Path(workspace).resolve()
    assert_maven_sandbox(workspace)
    for d in surefire_report_dirs(workspace):
        shutil.rmtree(d, ignore_errors=True)
    maven_home = Path(tc.mvn_bin).resolve().parents[1]
    settings = MavenSettings(
        mvn_bin=Path("/opt/maven/bin/mvn"),
        java_home=Path("/opt/jdk"),
        answer_free_repo=Path("/opt/m2-tail"),
        module=module,
    )
    cmd = settings.command(goals, local_repo=Path("/m2"), test_classes=test_classes)
    scratch = Path(tempfile.mkdtemp(prefix="evoh-mvn-m2-"))
    try:
        res = run_sandboxed(
            cmd,
            work_dir=workspace,
            timeout_s=timeout_s,
            ro_binds=[("/opt/jdk", Path(tc.java_home)), ("/opt/maven", maven_home), ("/opt/m2-tail", Path(tc.m2_repo))],
            rw_binds=[("/m2", scratch)],
            env={"JAVA_HOME": "/opt/jdk", "MAVEN_OPTS": "-Xmx2g", "PATH": "/opt/maven/bin:/opt/jdk/bin:/usr/bin:/bin"},
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return SandboxedMavenRun(
        exit_code=res.exit_code,
        timed_out=res.timed_out,
        output=res.output,
        wall_s=res.wall_s,
        report=parse_surefire_reports(workspace),
        command=tuple(cmd),
    )


def sandboxed_hidden_reference_tests(
    task: PreparedJavaTask,
    candidate_workspace: Path,
    *,
    timeout_s: float = 600.0,
    toolchain: Any = None,
) -> dict[str, Any]:
    """`tasks.evaluate_hidden_reference_tests` semantics, with the candidate run inside the sandbox.

    The candidate's `src/test/` is reset to the task's pristine tests before the hidden reference
    patch is applied, so the hidden tests judge production code only.
    """
    from .artifacts import apply_patch_text
    from .signals import copy_workspace, reset_test_sources
    from .tasks import hidden_outcome_details

    tmp = Path(tempfile.mkdtemp(prefix="evoh-hidden-sbx-"))
    try:
        ws = copy_workspace(Path(candidate_workspace), tmp / "ws")
        reset_test_sources(ws, task.workspace_dir)
        ok, err = apply_patch_text(ws, Path(task.reference_patch_path).read_text(encoding="utf-8"))
        if not ok:
            return {
                "status": SignalStatus.FAILED,
                "summary": f"hidden reference test patch failed to apply: {err[:240]}",
                "details": hidden_outcome_details(task, None, applied=False, timed_out=False),
                "output": err,
            }
        run = run_sandboxed_maven(
            ws, ["test"], module=task.maven_module, test_classes=task.reference_test_classes, timeout_s=timeout_s, toolchain=toolchain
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
        return {
            "status": status,
            "summary": (
                f"exit={run.exit_code} ran={ref.tests_run} failed={len(ref.failing)} "
                f"f2p_passed={details['f2p_passed']}/{details['f2p_total']} p2p_regressions={len(details['p2p_regressions'])}"
            ),
            "details": details,
            "failing": sorted(ref.failing),
            "output": run.output,
            "timed_out": run.timed_out,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class MavenTaskAssessor:
    """Assessor for `PreparedJavaTask` bundles (Gson, incl. composed bundles), sandboxed."""

    name = "maven"

    def assess_public(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult:
        from .signals import copy_workspace

        tmp = Path(tempfile.mkdtemp(prefix="evoh-mvn-pub-"))
        try:
            ws = copy_workspace(Path(candidate_dir), tmp / "ws")
            run = run_sandboxed_maven(ws, ["test-compile"], module=spec.public.maven_module, timeout_s=300)
            if run.timed_out:
                return AssessmentResult(spec.task_id, self.name, "public", SignalStatus.INCONCLUSIVE, "infrastructure_failure")
            ok = run.exit_code == 0
            return AssessmentResult(
                spec.task_id,
                self.name,
                "public",
                SignalStatus.PASSED if ok else SignalStatus.FAILED,
                "compile_pass" if ok else "compile_failure",
                commands=({"stage": "test-compile", "exit_code": run.exit_code, "wall_s": run.wall_s},),
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def assess_hidden(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult:
        bundle_dir = spec.hidden.extra.get("bundle_dir") if spec.hidden else None
        if not bundle_dir:
            raise ValueError(f"MavenTaskSpec {spec.task_id} missing hidden bundle_dir")
        task = PreparedJavaTask.load(Path(bundle_dir))
        out = sandboxed_hidden_reference_tests(task, Path(candidate_dir))
        status = out["status"]
        verdict = (
            "complete"
            if status == SignalStatus.PASSED
            else "infrastructure_failure"
            if status == SignalStatus.INCONCLUSIVE
            else "semantic_failure"
        )
        return AssessmentResult(
            task_id=spec.task_id,
            assessor=self.name,
            scope="hidden",
            status=status,
            verdict=verdict,
            details={"summary": out["summary"], "outcome": out["details"], "failing": out.get("failing", [])},
        )


_MAVEN_FEATURES = (
    "t0_maven",
    "candidate_independent_probes",
    "preservation_tests",
    "entry_point_probes",
    "jacoco_changed_lines",
    "gson_diff_fuzz",
    "spotbugs_delta",
    "pit_changed_lines",
)


def task_spec_from_maven_bundle(
    bundle_dir: Path,
    *,
    group_id: str | None = None,
    split: SplitKind | None = None,
    band: str | None = None,
    manifest_path: Path | None = None,
    manifest_paths: Sequence[Path] | None = None,
) -> TaskSpec:
    """Load a Maven `PreparedJavaTask` bundle (single-fault, logprof or composed) as a `TaskSpec`.

    Without an explicit `group_id`/`split`, both come from the split manifests (`manifest_path`/`manifest_paths`,
    else `[paths] manifests` of the resolved configuration; `user_manifest.load_split_index`), looked up by the
    bundle directory's name BEFORE any file of the bundle is read; a bundle the manifests do not list raises
    `SplitRoutingError`, and so does a bundle whose recorded task id is not its directory name. Public: the hard
    brief, the start workspace and the module. Hidden: the reference test patch and every file under `hidden/`.
    """
    from .p_assign import SplitRoutingError
    from .user_manifest import load_split_index

    info = None
    if group_id is None or split is None:
        paths = list(manifest_paths or ()) + ([Path(manifest_path)] if manifest_path is not None else [])
        if not paths:
            from .config import load_config

            paths = [Path(m) for m in load_config().section("paths").get("manifests") or ()]
        info = load_split_index(paths).get(Path(bundle_dir).name)
        if info is None:
            raise SplitRoutingError(f"bundle {Path(bundle_dir).name!r} is not in the split manifests or a forced-DEV addendum")
    pt = PreparedJavaTask.load(Path(bundle_dir))
    if info is not None and pt.task_id != info.task_id:
        raise SplitRoutingError(f"bundle directory {Path(bundle_dir).name!r} records task id {pt.task_id!r}; refusing")
    vs = dict(pt.validation_summary)
    comp = vs.get("composition") or {}
    ancestry = tuple(str(g) for g in comp.get("constituent_groups") or ())
    if info is not None:
        group_id = group_id if group_id is not None else info.group_id
        split = split if split is not None else info.split
        band = band if band is not None else info.band
        ancestry = ancestry or info.ancestry_group_ids
    brief = Path(pt.brief_hard_path).read_text(encoding="utf-8") if Path(pt.brief_hard_path).is_file() else ""
    private = tuple(p for p in sorted(Path(pt.hidden_dir).rglob("*")) if p.is_file()) if Path(pt.hidden_dir).is_dir() else ()
    composed = bool(comp)
    return TaskSpec(
        task_id=pt.task_id,
        group_id=str(group_id),
        repository=pt.repository,
        task_type=maven_bundle_kind(vs),
        split=split,
        band=band or "unknown",
        public=PublicAssessmentSpec(
            brief_text=brief,
            workspace_dir=pt.workspace_dir,
            public_check_cmd=("mvn", "-o", "-q", "-pl", pt.maven_module or ".", "test-compile"),
            maven_module=pt.maven_module,
            applicable_features=_MAVEN_FEATURES,
        ),
        hidden=HiddenAssessmentSpec(
            hidden_test_patch=pt.reference_patch_path,
            evidence_class=EvidenceClass.D if split == SplitKind.DEV else EvidenceClass.V if split == SplitKind.HOLDOUT else EvidenceClass.F,
            extra={"bundle_dir": str(pt.bundle_dir)},
            private_files=private,
        ),
        constituents=tuple(str(c) for c in comp.get("constituents") or ()),
        ancestry_group_ids=ancestry,
        cg_role=str(vs.get("cg_role") or ("unseen_combination" if composed else "known_primitive")),
        metadata={
            "main_files": list(pt.main_files),
            "reference_test_classes": list(pt.reference_test_classes),
            "source": str(vs.get("source") or vs.get("stratum") or ""),
        },
    )


def maven_bundle_kind(validation_summary: Mapping[str, Any]) -> str:
    """The task kind of a Maven bundle from its `validation_summary`: `composed_maven`, `logprof` or `maven`."""
    vs = dict(validation_summary or {})
    if vs.get("composition") or vs.get("source") == "composed":
        return "composed_maven"
    if vs.get("source") == "logprof" or vs.get("stratum") == "logprof":
        return "logprof"
    return "maven"


# ── Command tasks (generic TaskSpec: any language) ────────────────────────────────────────────
#
# A user-authored bundle `<task_id>/` with `task.json` (schema `evoh.task/v1`):
#
#   {"schema": "evoh.task/v1", "task_id": "<dir name>", "group_id": "<optional>", "repository": "<name>",
#    "profile": "<optional profile name>", "task_type": "command", "brief": "brief.md",
#    "checks": [{"name": "unit", "command": "python3 -m unittest", "timeout_s": 600, "mandatory": true}],
#    "acceptance": {"command": "...", "files": "hidden/", "timeout_s": 900,
#                   "score": "exit_code" | "junit_xml:<glob>" | "regex_fraction:<regex with groups passed, total>"
#                            | "metric:<regex with one numeric group>" | "metric:wall_time",
#                   "direction": "min|max", "threshold": 1, "trials": 3, "score_channel": "output|file"},
#    "environment": {...see core.container_env...}, "deliverable": "diff|report|either", "allow_build_edits": false,
#    "editable_paths": [...], "task_time": "<ISO time>", "band": "unknown", "failure_class": "unknown",
#    "source": {...provenance...}}
#
# The start state is `<bundle>/workspace/` (solver-visible, with the brief and the public checks). The acceptance
# command and `acceptance.files` (a directory of the bundle overlaid on a copy of the candidate only for grading)
# are evaluator-only. Checks and acceptance run in the kernel sandbox (`run_sandboxed`): no network, the candidate
# copy read-write at `/work`, the profile's toolchain read-only (Maven: JDK, Maven home and the answer-free
# repository, plus a private local repository).
#
# Grading inputs: every directory (below the workspace root) that receives hidden files is reset to the start state
# before the overlay, and `conftest.py`, `pytest.ini` and `.pytest.ini` on the path from the workspace root to each
# hidden file are reset too, so candidate siblings cannot hijack the hidden tests. `score_channel: "file"` reads the
# score from a fresh per-trial directory (`$EVOH_SCORE_DIR`, outside `/work`; regex/metric modes read
# `$EVOH_SCORE_DIR/score.txt`, `junit_xml` globs are relative to it) instead of the command output, which candidate
# code can print into. `metric:wall_time` is the acceptance command's wall time measured by the kernel. For a
# validated task (`environment_digest` recorded by `evoh task validate`), exit 0 without score evidence scores 0.

COMMAND_TASK_SCHEMA = "evoh.task/v1"
COMMAND_TASK_TYPE = "command"
COMMAND_TASK_FILE = "task.json"
COMMAND_WORKSPACE = "workspace"
COMMAND_ASSESSOR_VERSION = "evoh.command-assessor/v2"
SCORE_MODES = ("exit_code", "junit_xml", "regex_fraction", "metric")
_COMMAND_REQUIRED = ("schema", "task_id", "repository", "task_type", "brief", "checks", "acceptance")
_COMMAND_OPTIONAL = ("group_id", "profile", "profile_overrides", "editable_paths", "task_time", "band", "failure_class",
                     "source", "workspace", "environment", "environment_digest", "deliverable", "allow_build_edits")
_COMMAND_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_CANNOT_RUN_RE = re.compile(r"(?i)command not found|not found|no such file or directory|permission denied|cannot execute")


class CommandTaskError(ValueError):
    """A `task.json` bundle that does not satisfy the `evoh.task/v1` schema."""


@dataclass(frozen=True)
class CommandCheck:
    """One public check: visible to the executor (named in its brief) and run by the kernel for T0."""

    name: str
    command: str
    timeout_s: float = 600.0
    mandatory: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "command": self.command, "timeout_s": self.timeout_s, "mandatory": self.mandatory}


@dataclass(frozen=True)
class CommandAcceptance:
    """The evaluator-only acceptance: a command run on a candidate copy with `files` overlaid, and its score mode."""

    command: str
    files: str | None = None
    timeout_s: float = 900.0
    score: str = "exit_code"
    direction: str = "max"
    threshold: float | None = None
    trials: int = 1
    score_channel: str = "output"  # "output" (the command's output and workspace) | "file" ($EVOH_SCORE_DIR)

    @property
    def mode(self) -> tuple[str, str]:
        return parse_score_mode(self.score)

    def to_dict(self) -> dict[str, Any]:
        out = {"command": self.command, "files": self.files, "timeout_s": self.timeout_s, "score": self.score,
               "direction": self.direction, "threshold": self.threshold, "trials": self.trials}
        if self.score_channel != "output":
            out["score_channel"] = self.score_channel  # omitted by default: unchanged hidden-config hashes
        return out


WALL_TIME_METRIC = "wall_time"


def parse_score_mode(raw: str | None) -> tuple[str, str]:
    """`(mode, argument)` of an acceptance score: `exit_code`, `junit_xml:<glob>` or `regex_fraction:<regex>` (the
    regex's first two groups are the passed and total counts; the last match in the output counts), `metric:<regex>`
    (one numeric group) or `metric:wall_time` (the kernel-measured wall time of the acceptance command)."""
    text = str(raw or "exit_code").strip()
    mode, sep, arg = text.partition(":")
    if mode == "exit_code" and not sep:
        return mode, ""
    if mode == "junit_xml" and arg.strip():
        if arg.startswith("/") or ".." in Path(arg).parts:
            raise CommandTaskError(f"junit_xml glob {arg!r} must be relative to the workspace")
        return mode, arg.strip()
    if mode == "metric" and arg.strip() == WALL_TIME_METRIC:
        return mode, WALL_TIME_METRIC
    if mode in ("regex_fraction", "metric") and arg:
        try:
            rx = re.compile(arg)
        except re.error as exc:
            raise CommandTaskError(f"{mode}: invalid regex {arg!r}: {exc}") from None
        if rx.groups < (2 if mode == "regex_fraction" else 1):
            raise CommandTaskError(f"{mode}: {arg!r} needs " + ("two groups (passed, total)" if mode == "regex_fraction" else "one numeric group"))
        return mode, arg
    raise CommandTaskError(f"unknown score mode {text!r}; expected exit_code, junit_xml:<glob>, regex_fraction:<regex> or metric:<regex>")


def _bundle_rel(bundle: Path, raw: Any, what: str) -> Path:
    rel = str(raw or "").strip()
    if not rel or rel.startswith(("/", "~")) or ".." in Path(rel).parts:
        raise CommandTaskError(f"{what} {raw!r} must be a relative path inside the bundle")
    return Path(bundle) / rel


def _positive(raw: Any, default: float, what: str) -> float:
    try:
        v = float(raw if raw is not None else default)
    except (TypeError, ValueError):
        raise CommandTaskError(f"{what} must be a number, got {raw!r}") from None
    if not math.isfinite(v) or v <= 0:
        raise CommandTaskError(f"{what} must be positive, got {raw!r}")
    return v


def read_command_task(bundle_dir: Path) -> dict[str, Any]:
    """The validated `task.json` of a command bundle, with `checks` as `CommandCheck`s and `acceptance` as a
    `CommandAcceptance`. Raises `CommandTaskError` for anything outside the `evoh.task/v1` schema."""
    bundle = Path(bundle_dir)
    path = bundle / COMMAND_TASK_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CommandTaskError(f"{bundle} has no {COMMAND_TASK_FILE}") from None
    except json.JSONDecodeError as exc:
        raise CommandTaskError(f"{path}: not JSON ({exc.msg})") from None
    if not isinstance(doc, dict) or doc.get("schema") != COMMAND_TASK_SCHEMA:
        raise CommandTaskError(f"{path}: schema must be {COMMAND_TASK_SCHEMA!r}")
    missing = [k for k in _COMMAND_REQUIRED if k not in doc]
    unknown = sorted(set(doc) - set(_COMMAND_REQUIRED) - set(_COMMAND_OPTIONAL))
    if missing or unknown:
        raise CommandTaskError(f"{path}: missing {missing}, unknown {unknown}")
    tid = str(doc["task_id"])
    if not _COMMAND_ID_RE.fullmatch(tid):
        raise CommandTaskError(f"{path}: task_id {tid!r} must be a slug (letters, digits, '.', '_', '-')")
    if tid != bundle.name:
        raise CommandTaskError(f"bundle directory {bundle.name!r} records task id {tid!r}; refusing")
    if doc["task_type"] != COMMAND_TASK_TYPE:
        raise CommandTaskError(f"{path}: task_type must be {COMMAND_TASK_TYPE!r}")
    if not str(doc.get("repository") or "").strip():
        raise CommandTaskError(f"{path}: repository must be a non-empty name")
    brief = _bundle_rel(bundle, doc["brief"], "brief")
    if not brief.is_file():
        raise CommandTaskError(f"{path}: brief file {doc['brief']!r} is missing")
    workspace = _bundle_rel(bundle, doc.get("workspace") or COMMAND_WORKSPACE, "workspace")
    if not workspace.is_dir():
        raise CommandTaskError(f"{path}: start state {workspace.name}/ is missing")
    raw_checks = doc["checks"]
    if not isinstance(raw_checks, list):
        raise CommandTaskError(f"{path}: checks must be a list")
    checks: list[CommandCheck] = []
    for i, c in enumerate(raw_checks):
        if not isinstance(c, dict) or not str(c.get("command") or "").strip():
            raise CommandTaskError(f"{path}: checks[{i}] needs a non-empty command")
        bad = sorted(set(c) - {"name", "command", "timeout_s", "mandatory"})
        if bad:
            raise CommandTaskError(f"{path}: checks[{i}] has unknown keys {bad}")
        name = str(c.get("name") or f"check{i + 1}")
        if not _COMMAND_ID_RE.fullmatch(name) or name in {x.name for x in checks}:
            raise CommandTaskError(f"{path}: checks[{i}] name {name!r} must be a unique slug")
        if not isinstance(c.get("mandatory", True), bool):
            raise CommandTaskError(f"{path}: checks[{i}].mandatory must be true or false")
        checks.append(CommandCheck(name, str(c["command"]), _positive(c.get("timeout_s"), 600.0, f"checks[{i}].timeout_s"),
                                   bool(c.get("mandatory", True))))
    acc = doc["acceptance"]
    if not isinstance(acc, dict) or not str(acc.get("command") or "").strip():
        raise CommandTaskError(f"{path}: acceptance needs a non-empty command")
    bad = sorted(set(acc) - {"command", "files", "timeout_s", "score", "direction", "threshold", "trials", "score_channel"})
    if bad:
        raise CommandTaskError(f"{path}: acceptance has unknown keys {bad}")
    if acc.get("score_channel", "output") not in ("output", "file"):
        raise CommandTaskError(f"{path}: acceptance.score_channel must be output|file")
    files = None
    if acc.get("files"):
        fdir = _bundle_rel(bundle, acc["files"], "acceptance.files")
        if not fdir.is_dir():
            raise CommandTaskError(f"{path}: acceptance.files directory {acc['files']!r} is missing")
        if fdir.resolve() == workspace.resolve() or workspace.resolve() in fdir.resolve().parents or \
                fdir.resolve() in workspace.resolve().parents:
            raise CommandTaskError(f"{path}: acceptance.files must lie outside the start state {workspace.name}/")
        files = str(acc["files"])
    direction = acc.get("direction", "max")
    trials = acc.get("trials", 1)
    if direction not in ("min", "max") or type(trials) is not int or not 1 <= trials <= 100:
        raise CommandTaskError("acceptance.direction must be min|max and trials an integer from 1 to 100")
    threshold = acc.get("threshold")
    if threshold is not None:
        try:
            threshold = float(threshold)
        except (ValueError, TypeError):
            raise CommandTaskError("acceptance.threshold must be finite") from None
        if not math.isfinite(threshold):
            raise CommandTaskError("acceptance.threshold must be finite")
    acceptance = CommandAcceptance(str(acc["command"]), files, _positive(acc.get("timeout_s"), 900.0, "acceptance.timeout_s"),
                                   str(acc.get("score") or "exit_code"), direction, threshold, trials,
                                   str(acc.get("score_channel") or "output"))
    acceptance.mode  # noqa: B018 - validates the score mode
    if acceptance.mode[0] == "metric" and threshold is None:
        raise CommandTaskError("metric scoring requires acceptance.threshold")
    if acceptance.mode[0] != "metric" and trials != 1:
        raise CommandTaskError("multiple trials are supported for metric scoring only")
    if acceptance.mode == ("metric", WALL_TIME_METRIC) and acceptance.score_channel != "output":
        raise CommandTaskError("metric:wall_time is measured by the kernel; it reads no score channel")
    editable = doc.get("editable_paths") or []
    if not isinstance(editable, list) or not all(isinstance(e, str) and e.strip() for e in editable):
        raise CommandTaskError(f"{path}: editable_paths must be a list of paths")
    if doc.get("profile_overrides") is not None and not isinstance(doc["profile_overrides"], dict):
        raise CommandTaskError(f"{path}: profile_overrides must be an object")
    from .container_env import validate_environment
    try:
        environment = validate_environment(doc.get("environment"))
    except ValueError as exc:
        raise CommandTaskError(str(exc)) from None
    evaluator_paths = [(bundle / COMMAND_TASK_FILE).resolve(), (bundle / "reference_fix.patch").resolve()]
    if files:
        evaluator_paths.append((bundle / files).resolve())
    for mount in environment.get("mounts", []):
        src = Path(mount["source"]).resolve()
        if any(src == hidden or src in hidden.parents or hidden in src.parents for hidden in evaluator_paths):
            raise CommandTaskError("environment mount would expose evaluator-only task material")
    if doc.get("deliverable", "diff") not in ("diff", "report", "either"):
        raise CommandTaskError("deliverable must be diff|report|either")
    if not isinstance(doc.get("allow_build_edits", False), bool):
        raise CommandTaskError("allow_build_edits must be boolean")
    if doc.get("environment_digest") is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", str(doc["environment_digest"])):
        raise CommandTaskError("environment_digest must be a sha256 digest")
    return {
        **doc,
        "task_id": tid,
        "repository": str(doc["repository"]),
        "group_id": str(doc.get("group_id") or ""),
        "profile": str(doc.get("profile") or ""),
        "brief_path": brief,
        "workspace_dir": workspace,
        "checks": checks,
        "acceptance": acceptance,
        "environment": environment,
        "deliverable": doc.get("deliverable", "diff"),
        "files_dir": (Path(bundle) / files) if files else None,
        "editable_paths": [str(e) for e in editable],
        "task_time": str(doc.get("task_time") or ""),
        "band": str(doc.get("band") or "unknown"),
        "failure_class": str(doc.get("failure_class") or "unknown"),
    }


def _tree_files(root: Path) -> list[Path]:
    return [p for p in sorted(Path(root).rglob("*"))
            if (p.is_file() or p.is_symlink()) and not any(part in ("__pycache__", ".git") for part in p.relative_to(root).parts)
            and p.suffix != ".pyc"]


def command_allows_build_edits(doc: Mapping[str, Any]) -> bool:
    """Only an explicit `allow_build_edits: true` lifts the default no-build/CI-edit policy; custom brief rules in
    `profile_overrides` change the brief text, not the enforced rule."""
    return doc.get("allow_build_edits") is True


def load_command_task(
    bundle_dir: Path,
    *,
    group_id: str | None = None,
    split: SplitKind | None = None,
    band: str | None = None,
    manifest_paths: Sequence[Path] | None = None,
) -> TaskSpec:
    """A command bundle as a `TaskSpec` (`task_type="command"`).

    Without an explicit `group_id`/`split`, both come from the split manifests (`manifest_paths`, else `[paths]
    manifests`), looked up by the directory name BEFORE any file of the bundle is read (as for Maven bundles); an
    unlisted bundle raises `SplitRoutingError`. Public: the brief, `workspace/`, the public checks and the editable
    paths. Hidden: the acceptance command, the files under `acceptance.files` and an optional `<bundle>/reference_fix.patch`
    (failure classes and D-2 screening only). An empty hidden file, or one identical to the start state's file at the
    same path (overlaying it changes nothing; it is public already), is no leak signature.
    """
    from .p_assign import SplitRoutingError
    from .user_manifest import default_group_id, load_split_index

    bundle = Path(bundle_dir)
    info = None
    if group_id is None or split is None:
        paths = list(manifest_paths or ())
        if not paths:
            from .config import load_config

            paths = [Path(m) for m in load_config().section("paths").get("manifests") or ()]
        info = load_split_index(paths).get(bundle.name)
        if info is None:
            raise SplitRoutingError(f"bundle {bundle.name!r} is not in the split manifests")
    doc = read_command_task(bundle)
    if info is not None:
        group_id = group_id if group_id is not None else info.group_id
        split = split if split is not None else info.split
        band = band if band is not None else (info.band if info.band not in ("", "unknown") else None)
    ws_dir = Path(doc["workspace_dir"])
    hidden_files = _tree_files(doc["files_dir"]) if doc["files_dir"] is not None else []
    ref_fix = bundle / "reference_fix.patch"

    def private(p: Path) -> bool:
        if p.is_symlink() or not p.is_file() or p.stat().st_size == 0:
            return False
        same = ws_dir / p.relative_to(doc["files_dir"])
        return not (same.is_file() and not same.is_symlink() and same.read_bytes() == p.read_bytes())

    private_files = tuple(p for p in hidden_files if private(p)) + ((ref_fix,) if ref_fix.is_file() else ())
    checks: list[CommandCheck] = doc["checks"]
    acc: CommandAcceptance = doc["acceptance"]
    return TaskSpec(
        task_id=doc["task_id"],
        group_id=str(group_id or doc["group_id"] or default_group_id(doc["task_id"])),
        repository=doc["repository"],
        task_type=COMMAND_TASK_TYPE,
        split=split or SplitKind.DEV,
        band=band or doc["band"],
        public=PublicAssessmentSpec(
            brief_text=Path(doc["brief_path"]).read_text(encoding="utf-8"),
            workspace_dir=Path(doc["workspace_dir"]),
            public_check_cmd=tuple(c.command for c in checks),
            editable_paths=tuple(doc["editable_paths"]),
            applicable_features=("public_checks",),
        ),
        hidden=HiddenAssessmentSpec(
            evidence_class=EvidenceClass.D if (split or SplitKind.DEV) == SplitKind.DEV else EvidenceClass.V if split == SplitKind.HOLDOUT else EvidenceClass.F,
            extra={"bundle_dir": str(bundle), "acceptance": acc.to_dict(),
                   "files_dir": str(doc["files_dir"]) if doc["files_dir"] is not None else None},
            private_files=private_files,
        ),
        metadata={
            "schema": COMMAND_TASK_SCHEMA,
            "task_type": COMMAND_TASK_TYPE,
            "checks": [c.to_dict() for c in checks],
            "environment": doc["environment"],
            "environment_digest": doc.get("environment_digest"),
            "deliverable": doc["deliverable"],
            "allow_build_edits": command_allows_build_edits(doc),
            "profile": doc["profile"],
            **({"profile_overrides": dict(doc["profile_overrides"])} if doc.get("profile_overrides") else {}),
            "task_time": doc["task_time"],
            "failure_class": doc["failure_class"],
            "bundle_dir": str(bundle),
        },
    )


def command_task_digest(bundle_dir: Path) -> str:
    """Content digest of a command bundle: `task.json`, the brief, the start state, the acceptance files, the optional
    reference fix and the assessor version (a change to any of them is a different task under the same id)."""
    bundle = Path(bundle_dir)
    h = hashlib.sha256()
    h.update(f"assessor:{COMMAND_ASSESSOR_VERSION}\0".encode())
    raw = (bundle / COMMAND_TASK_FILE).read_bytes()
    h.update(b"T" + raw + b"\0")
    doc = json.loads(raw)
    brief = _bundle_rel(bundle, doc.get("brief"), "brief")
    h.update(b"B" + (brief.read_bytes() if brief.is_file() else b"<missing>") + b"\0")
    if (bundle / "reference_fix.patch").is_file():
        h.update(b"R" + (bundle / "reference_fix.patch").read_bytes() + b"\0")
    acc = doc.get("acceptance") if isinstance(doc.get("acceptance"), dict) else {}
    trees = [("W", _bundle_rel(bundle, doc.get("workspace") or COMMAND_WORKSPACE, "workspace"))]
    if acc.get("files"):
        trees.append(("H", _bundle_rel(bundle, acc["files"], "acceptance.files")))
    for label, root in trees:
        h.update(label.encode() + b"\0")
        for p in _tree_files(root) if root.is_dir() else []:
            rel = p.relative_to(root).as_posix().encode()
            if p.is_symlink():
                h.update(b"L" + rel + b"\0" + os.readlink(p).encode() + b"\0")
            else:
                h.update(b"F" + rel + b"\0" + p.read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()


@dataclass(frozen=True)
class CommandRun:
    """One sandboxed command (a public check or the acceptance) and its status."""

    name: str
    command: str
    exit_code: int
    timed_out: bool
    wall_s: float
    output: str
    infrastructure: bool  # the command could not run (sandbox, tool missing): says nothing about the candidate
    mandatory: bool = True
    network: str = ""  # setup runs only: the network the sandbox actually had
    network_warning: str = ""

    @property
    def status(self) -> SignalStatus:
        if self.infrastructure:
            return SignalStatus.INCONCLUSIVE
        return SignalStatus.PASSED if self.exit_code == 0 and not self.timed_out else SignalStatus.FAILED

    def record(self, *, tail: int = 1500) -> dict[str, Any]:
        out = {"name": self.name, "command": self.command, "mandatory": self.mandatory, "status": self.status.value,
               "exit_code": self.exit_code, "timed_out": self.timed_out, "infrastructure": self.infrastructure,
               "wall_s": round(self.wall_s, 3), "tail": self.output[-tail:] if tail else ""}
        if self.network not in ("", "none"):
            out.update(network=self.network, **({"network_warning": self.network_warning} if self.network_warning else {}))
        return out


def _copy_candidate(candidate_dir: Path, dest: Path) -> Path:
    shutil.copytree(candidate_dir, dest, symlinks=True, ignore=_COPY_IGNORE)
    return dest


# Test-runner configuration that executes or reconfigures collection, reset on every directory from the workspace
# root to each hidden file.
_HIDDEN_PATH_RUNNER_FILES = ("conftest.py", "pytest.ini", ".pytest.ini")


def _tree_entries(root: Path) -> dict[str, tuple]:
    """`rel -> (kind, mode, size, link target / sha256)` of every entry below `root`, never following links."""
    out: dict[str, tuple] = {}
    if not root.is_dir() or root.is_symlink():
        return out
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in [*names, *dirs]:
            p = Path(directory) / name
            rel = p.relative_to(root).as_posix()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("L", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("D",)
            elif stat.S_ISREG(st.st_mode):
                out[rel] = ("F", st.st_mode & 0o777, st.st_size, _sha256_file(p))
            else:
                out[rel] = ("X", st.st_mode)
    return out


def _remove_entry(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _reset_to_start(work: Path, start: Path, rel: str) -> bool:
    """Make `work/rel` what `start/rel` is (absent, a file, a link or a tree); True when that changed anything.
    Parents in the candidate copy become real directories first; nothing is written through a planted link."""
    from .signals import plain_parent

    w, s = Path(work) / rel, Path(start) / rel
    w_is = w.is_symlink() or w.exists()
    s_is = s.is_symlink() or s.exists()
    if not s_is:
        if not w_is:
            return False
        plain_parent(Path(work), rel)
        _remove_entry(w)
        return True
    if s.is_symlink():
        if w.is_symlink() and os.readlink(w) == os.readlink(s):
            return False
    elif s.is_file():
        if w.is_file() and not w.is_symlink() and w.stat().st_mode & 0o777 == s.stat().st_mode & 0o777 \
                and w.read_bytes() == s.read_bytes():
            return False
    elif s.is_dir() and w.is_dir() and not w.is_symlink() and _tree_entries(w) == _tree_entries(s):
        return False
    dest = plain_parent(Path(work), rel) / Path(rel).name
    _remove_entry(dest)
    if s.is_symlink():
        dest.symlink_to(os.readlink(s))
    elif s.is_file():
        shutil.copy2(s, dest)
    else:
        shutil.copytree(s, dest, symlinks=True, ignore=_COPY_IGNORE)
    return True


def isolate_hidden_overlay(files_dir: Path, work: Path, start_dir: Path) -> dict[str, list[str]]:
    """Grading-input isolation before hidden files are overlaid on a candidate copy.

    Every directory below the workspace root that receives hidden files is a grading directory: its whole tree is
    reset to the start state (candidate additions removed, candidate edits undone). On every directory from the root
    to each hidden file, `conftest.py`, `pytest.ini` and `.pytest.ini` are reset as well. Hidden files directly at the
    workspace root reset only those runner files (the root also holds the candidate's own work)."""
    hidden = [src.relative_to(files_dir) for src in _tree_files(Path(files_dir)) if src.is_file() and not src.is_symlink()]
    dirs = sorted({PurePosixPath(rel.as_posix()).parent for rel in hidden}, key=lambda d: (len(d.parts), d.as_posix()))
    grading_dirs: list[str] = []
    changed_dirs: list[str] = []
    for d in dirs:
        if d == PurePosixPath(".") or any(PurePosixPath(r) in d.parents for r in grading_dirs):
            continue
        grading_dirs.append(d.as_posix())
        if _reset_to_start(work, start_dir, d.as_posix()):
            changed_dirs.append(d.as_posix())
    reset_files: list[str] = []
    ancestors = {a for d in dirs for a in (d, *d.parents)}
    for a in sorted(ancestors, key=lambda p: p.as_posix()):
        for name in _HIDDEN_PATH_RUNNER_FILES:
            rel = (a / name).as_posix()
            if any(rel.startswith(r + "/") for r in grading_dirs):
                continue
            if _reset_to_start(work, start_dir, rel):
                reset_files.append(rel)
    return {"grading_dirs": grading_dirs, "reset_dirs": changed_dirs, "reset_runner_files": reset_files}


def overlay_files(files_dir: Path, work: Path, *, start_dir: Path | None = None,
                  isolation: dict[str, Any] | None = None) -> list[str]:
    """Copy every file under `files_dir` onto `work` (grading only). Parent directories in the candidate copy are made
    real directories first and an existing link or directory at a target is replaced, so nothing is written through
    a link the candidate planted. With `start_dir` (the task's start state), `isolate_hidden_overlay` runs first and
    its record is stored in `isolation`."""
    from .signals import plain_parent

    if start_dir is not None:
        record = isolate_hidden_overlay(Path(files_dir), Path(work), Path(start_dir))
        if isolation is not None:
            isolation.update(record)
    written: list[str] = []
    for src in _tree_files(Path(files_dir)):
        if src.is_symlink() or not src.is_file():
            continue
        rel = src.relative_to(files_dir).as_posix()
        parent = plain_parent(Path(work), rel)
        dest = parent / Path(rel).name
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        shutil.copyfile(src, dest)
        written.append(rel)
    return written


def _junit_counts(work: Path, pattern: str) -> tuple[int, int, int, int] | None:
    """`(tests, failed/errors, skipped, reports)`; skips are neither passes nor failures."""
    from .kernel_sandbox import read_output_bytes

    tests = bad = skipped = reports = 0
    for p in sorted(Path(work).glob(pattern)):
        data = read_output_bytes(Path(work), p, limit=64 << 20)
        if data is None:
            continue
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            continue
        suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite") if root.tag == "testsuites" else []
        if not suites:
            continue
        reports += 1
        for s in suites:
            if s.findall("testsuite"):
                continue  # counted through its nested suites
            try:
                n = int(s.get("tests", len(s.findall("testcase"))) or 0)
                f = sum(int(s.get(k, len(s.findall("testcase/" + tag))) or 0)
                        for k, tag in (("failures", "failure"), ("errors", "error")))
                sk = int(s.get("skipped", len(s.findall("testcase/skipped"))) or 0)
            except (ValueError, TypeError):
                return None  # malformed counts are not evidence of a pass
            if min(n, f, sk) < 0 or f + sk > n:
                return None
            tests += n
            bad += f
            skipped += sk
    return (tests, bad, skipped, reports) if reports else None


def score_acceptance(score: str, run: CommandRun, work: Path, *, direction: str = "max",
                     threshold: float | None = None, validated: bool = False,
                     score_dir: Path | None = None) -> dict[str, Any]:
    """The graded outcome of an acceptance run: `score` in [0, 1], or None when grading failed for infrastructure or
    configuration reasons (never 0 for those). A timeout is the candidate's (0).

    `score_dir` (the kernel-owned score channel): junit globs are relative to it and regex/metric modes read its
    `score.txt` instead of the command output. `metric:wall_time` uses the kernel-measured `run.wall_s`. For a
    `validated` task the acceptance was shown to grade the start state, so exit 0 without score evidence (no report,
    no tests, all skipped, no score line) is the candidate's outcome: 0, not unknown."""
    mode, arg = parse_score_mode(score)
    out: dict[str, Any] = {"score_mode": mode, "score": None, "passed": None, "total": None, "reason": "",
                           **({"score_channel": "file"} if score_dir is not None else {})}
    if run.infrastructure:
        return {**out, "reason": "the acceptance command could not run (infrastructure)"}
    if run.timed_out:
        return {**out, "score": 0.0, "passed": 0, "total": 1 if mode == "exit_code" else None, "reason": "timeout"}
    failed_exit = run.exit_code != 0

    def no_evidence(what: str) -> dict[str, Any]:
        if failed_exit:
            return {**out, "score": 0.0, "passed": 0, "total": None, "reason": f"{what} and exit {run.exit_code}"}
        if validated:
            return {**out, "score": 0.0, "passed": 0, "total": None, "no_score_evidence": True,
                    "reason": f"{what} although the command succeeded (validated task: the candidate's outcome)"}
        return {**out, "reason": f"{what} although the command succeeded (grading misconfigured)"}

    if mode == "exit_code":
        ok = not failed_exit
        return {**out, "score": 1.0 if ok else 0.0, "passed": int(ok), "total": 1, "reason": f"exit {run.exit_code}"}
    if mode == "junit_xml":
        counts = _junit_counts(Path(score_dir) if score_dir is not None else work, arg)
        if counts is None or counts[0] == 0:
            return no_evidence(("no JUnit XML report" if counts is None else "JUnit reports with no tests") + f" matching {arg!r}")
        tests, bad, skipped, _ = counts
        eligible = tests - skipped
        if eligible == 0:
            if validated:
                return {**no_evidence("all JUnit tests skipped"), "skipped": skipped}
            return {**out, "skipped": skipped, "reason": "all JUnit tests skipped; no evaluable tests"}
        return {**out, "score": round((eligible - bad) / eligible, 6), "passed": eligible - bad, "total": eligible,
                "skipped": skipped, "tests": tests, "reason": f"{eligible - bad}/{eligible} tests passed; {skipped} skipped"}
    if mode == "metric" and arg == WALL_TIME_METRIC:
        value = float(run.wall_s)
        if not math.isfinite(value) or threshold is None or not math.isfinite(threshold) or direction not in ("min", "max"):
            return {**out, "reason": "metric, threshold or direction is invalid"}
        ok = not failed_exit and (value <= threshold if direction == "min" else value >= threshold)
        return {**out, "score": float(ok), "passed": int(ok), "total": 1, "metric": value, "metric_source": "kernel_wall_time",
                "direction": direction, "threshold": threshold, "reason": f"wall_time={value}s; {direction} threshold={threshold}"}
    if score_dir is not None:
        from .kernel_sandbox import read_output_text

        text = read_output_text(Path(score_dir), Path(score_dir) / "score.txt", limit=1 << 20)
        if text is None:
            return no_evidence("no score file $EVOH_SCORE_DIR/score.txt")
    else:
        text = run.output
    matches = re.findall(arg, text)
    if not matches:
        return no_evidence("no score line matched")
    if mode == "metric":
        raw = matches[-1][0] if isinstance(matches[-1], tuple) else matches[-1]
        try:
            value = float(raw)
        except (ValueError, TypeError):
            return {**out, "reason": f"metric is not numeric: {raw!r}"}
        if not math.isfinite(value) or threshold is None or not math.isfinite(threshold) or direction not in ("min", "max"):
            return {**out, "reason": "metric, threshold or direction is invalid"}
        ok = not failed_exit and (value <= threshold if direction == "min" else value >= threshold)
        return {**out, "score": float(ok), "passed": int(ok), "total": 1, "metric": value,
                "direction": direction, "threshold": threshold, "reason": f"metric={value}; {direction} threshold={threshold}"}
    try:
        passed, total = int(matches[-1][0]), int(matches[-1][1])
    except (TypeError, ValueError, IndexError):
        return {**out, "reason": f"score groups are not integers: {matches[-1]!r}"}
    if total <= 0 or passed < 0 or passed > total:
        return {**out, "reason": f"inconsistent score {passed}/{total}"}
    return {**out, "score": round(passed / total, 6), "passed": passed, "total": total, "reason": f"{passed}/{total}"}


SETUP_LAYER_VERSION = "evoh.setup-layer/v1"
_LAYER_BIND_LIMIT = 64  # read-only bind mounts per assessment; further created paths are copied


class TaskSetupFailed(KernelSandboxUnavailable):
    """Declared setup failed on the pristine start state, also when re-run: infrastructure (`infra_error`), never a
    candidate's score. Setup never runs on a candidate."""

    infra_error = True

    def __init__(self, message: str, attempts: Sequence[Mapping[str, Any]] = ()) -> None:
        super().__init__(message)
        self.attempts = [dict(a) for a in attempts]


@dataclass(frozen=True)
class SetupLayer:
    """The cached output of a task's setup on its pristine start state, shared read-only by every assessment."""

    root: Path
    key: str
    entries: tuple[tuple[str, str], ...]  # the topmost paths setup created under /work: (relative path, dir|file|link)
    m2: Path | None = None  # Maven profiles: the private repository setup filled (a read-only tail for the checks)
    record: Mapping[str, Any] = field(default_factory=dict)

    @property
    def work(self) -> Path:
        return self.root / "work"

    @classmethod
    def load(cls, root: Path) -> "SetupLayer":
        rec = json.loads((Path(root) / "layer.json").read_text(encoding="utf-8"))
        if not isinstance(rec, dict) or rec.get("schema") != SETUP_LAYER_VERSION:
            raise ValueError(f"{root} is not a {SETUP_LAYER_VERSION} layer")
        entries = tuple((str(e["path"]), str(e["kind"])) for e in rec.get("entries") or ())
        for rel, kind in entries:
            if kind not in ("dir", "file", "link") or rel.startswith("/") or ".." in PurePosixPath(rel).parts:
                raise ValueError(f"{root}: bad layer entry {rel!r}")
        return cls(Path(root), str(rec["key"]), entries, (Path(root) / "m2") if rec.get("m2") else None, rec)


@dataclass
class PreparedEnvironment:
    """What one candidate copy is assessed in: a container session (or None: Bubblewrap), the setup layer, its
    read-only binds `(sandbox target, host source)` and extra writable binds (the score channel)."""

    session: Any = None
    layer: SetupLayer | None = None
    binds: tuple[tuple[str, Path], ...] = ()
    rw: tuple[tuple[str, Path], ...] = ()
    environment_digest: str = ""

    @property
    def closed(self) -> bool:
        return self.session is not None and bool(self.session.closed)


@contextmanager
def _file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _tree_state(root: Path) -> dict[str, tuple]:
    """`rel -> (kind, ...)` of every entry below `root`, without following links (metadata only)."""
    out: dict[str, tuple] = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        for name in [*names, *dirs]:
            p = Path(directory) / name
            st = os.lstat(p)
            rel = p.relative_to(root).as_posix()
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("dir",)
            else:
                out[rel] = ("file", st.st_size, st.st_mtime_ns, st.st_mode)
    return out


def _rmtree(path: Path) -> None:
    """Remove a disposable tree, including read-only directories setup tools create (e.g. Go module caches)."""
    def retry(func: Any, p: str, _exc: Any) -> None:
        try:
            os.chmod(os.path.dirname(p), 0o700)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass

    try:
        if Path(path).is_symlink():
            Path(path).unlink()
        elif Path(path).exists():
            shutil.rmtree(path, **({"onexc": retry} if sys.version_info >= (3, 12) else {"onerror": retry}))
    except OSError:
        pass


class CommandTaskAssessor:
    """Assessor for `command` tasks: public checks (T0) and the hidden acceptance, sandboxed.

    - `assess_public`: every public check on one copy of the candidate, in order; PASSED when every mandatory check
      passes, FAILED when one fails, INCONCLUSIVE when one could not run (and none failed). No mandatory check: PASSED.
    - `assess_hidden`: the acceptance command on a fresh copy with `acceptance.files` overlaid (after the grading-input
      isolation of `isolate_hidden_overlay`); `details["score"]` is the graded outcome (None: infrastructure). Verdicts
      `complete`, `partial`, `semantic_failure`, `timeout`, `infrastructure_failure`.
    - Declared setup runs once per (task, environment digest) on the pristine start state (`setup_layer`), never on a
      candidate; its output is a cached layer under `layer_root` given to every assessment. A setup that fails, and
      fails again when re-run, raises `TaskSetupFailed` (infrastructure).
    - An unvalidated task with host mounts binds its environment digest at its first assessment; a later change is
      refused until `evoh task validate` records one.
    Toolchain mounts follow the task's profile: a profile whose build tool is Maven gets the JDK, Maven and the
    answer-free repository read-only and a private local repository; other profiles see the system tools only.
    """

    name = COMMAND_TASK_TYPE
    version = COMMAND_ASSESSOR_VERSION

    def __init__(self, *, profile: Any = None, toolchain: Any = None, config: Any = None,
                 container_runtime: str | None = None, layer_root: Path | None = None) -> None:
        self.profile = profile
        self.toolchain = toolchain
        self.config = config
        self.container_runtime = container_runtime
        self.layer_root = Path(layer_root) if layer_root is not None else None
        self._layer_keys: dict[tuple[str, str], str] = {}
        self._task_digests: dict[str, str] = {}

    def _profile(self, spec: TaskSpec) -> Any:
        if self.profile is not None:
            return self.profile
        from .lang_profiles import profile_for_task

        return profile_for_task(dict(spec.metadata), workspace=spec.public.workspace_dir)

    def _layer_root(self) -> Path:
        if self.layer_root is None:
            from .paths import tmp_root

            self.layer_root = tmp_root(self.config) / "setup-layers"
        return self.layer_root

    def _sandbox(self, spec: TaskSpec, scratch: Path, prepared: PreparedEnvironment | None = None
                 ) -> tuple[list[tuple[str, Path]], list[tuple[str, Path]], dict[str, str]]:
        from .container_env import environment_variables

        prof = self._profile(spec)
        declared = spec.metadata.get("environment") or {}
        ro_extra = [(m["target"], Path(m["source"])) for m in declared.get("mounts", [])]
        ro_extra += list(prepared.binds if prepared is not None else ())
        rw_extra = list(prepared.rw if prepared is not None else ())
        if getattr(getattr(prof, "build", None), "tool", "") != "maven":
            return ro_extra, rw_extra, environment_variables(declared)
        tc = self.toolchain or discover_java_toolchain()
        m2 = scratch / "m2"
        m2.mkdir(parents=True, exist_ok=True)
        ro = [("/opt/jdk", Path(tc.java_home)), ("/opt/maven", Path(tc.mvn_bin).resolve().parents[1]), ("/opt/m2-tail", Path(tc.m2_repo))]
        tail = "/opt/m2-tail"
        if prepared is not None and prepared.layer is not None and prepared.layer.m2 is not None:
            ro.append(("/opt/m2-setup", prepared.layer.m2))
            tail = "/opt/m2-setup,/opt/m2-tail"
        env = {"JAVA_HOME": "/opt/jdk", "MAVEN_OPTS": "-Xmx2g", "PATH": "/opt/maven/bin:/opt/jdk/bin:/usr/local/bin:/usr/bin:/bin",
               "MAVEN_ARGS": f"-B -ntp -o -Dmaven.repo.local=/m2 -Dmaven.repo.local.tail={tail} "
                             "-Dmaven.repo.local.tail.ignoreAvailability=true"}
        return [*ro, *ro_extra], [("/m2", m2), *rw_extra], {**env, **environment_variables(declared, base_path=env["PATH"])}

    # -- environment identity -------------------------------------------------------------------

    def _task_digest(self, spec: TaskSpec) -> str:
        bundle = str(spec.metadata.get("bundle_dir") or "")
        if bundle not in self._task_digests:
            self._task_digests[bundle] = command_task_digest(Path(bundle)) if bundle else "none"
        return self._task_digests[bundle]

    def _bind_environment(self, spec: TaskSpec, digest: str) -> None:
        """An unvalidated task keeps the environment digest of its first assessment (refusing a later change)."""
        bundle = spec.metadata.get("bundle_dir")
        if not bundle:
            return
        task_digest = self._task_digest(spec)
        name = hashlib.sha256(f"{Path(bundle).resolve()}\0{task_digest}".encode()).hexdigest()[:40]
        path = self._layer_root() / "env-bindings" / f"{name}.json"
        with _file_lock(path.with_suffix(".lock")):
            if path.is_file():
                try:
                    bound = json.loads(path.read_text(encoding="utf-8")).get("environment_digest")
                except (OSError, ValueError):
                    bound = None
                if bound == digest:
                    return
                if bound is not None:
                    raise KernelSandboxUnavailable(
                        "task environment changed since this unvalidated task was first assessed "
                        f"({str(bound)[:19]} -> {digest[:19]}); run `evoh task validate` to record the environment")
            tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
            tmp.write_text(json.dumps({"bundle": str(bundle), "task_digest": task_digest, "environment_digest": digest,
                                       "bound_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1) + "\n",
                           encoding="utf-8")
            os.replace(tmp, path)

    # -- setup layer ------------------------------------------------------------------------------

    def _layer_key(self, spec: TaskSpec, declared: Mapping[str, Any], env_digest: str) -> str:
        """Setup identity: the task (task.json without its recorded environment digest, and the start state), the
        environment digest, the profile and the Maven toolchain locations."""
        cache = (str(spec.metadata.get("bundle_dir") or spec.task_id), env_digest)
        if cache in self._layer_keys:
            return self._layer_keys[cache]
        prof = self._profile(spec)
        h = hashlib.sha256(f"{SETUP_LAYER_VERSION}\0{COMMAND_ASSESSOR_VERSION}\0{env_digest}\0".encode())
        h.update(json.dumps(dict(declared), sort_keys=True, default=str).encode() + b"\0")
        digest = getattr(prof, "digest", None)
        h.update(f"profile:{getattr(prof, 'name', '')}:{digest() if callable(digest) else ''}\0".encode())
        if getattr(getattr(prof, "build", None), "tool", "") == "maven":
            tc = self.toolchain or discover_java_toolchain()
            h.update(f"toolchain:{tc.java_home}:{tc.mvn_bin}:{tc.m2_repo}\0".encode())
        bundle = spec.metadata.get("bundle_dir")
        if bundle and (Path(bundle) / COMMAND_TASK_FILE).is_file():
            doc = json.loads((Path(bundle) / COMMAND_TASK_FILE).read_text(encoding="utf-8"))
            doc.pop("environment_digest", None)
            h.update(b"T" + json.dumps(doc, sort_keys=True).encode() + b"\0")
        root = Path(spec.public.workspace_dir)
        for p in _tree_files(root):
            rel = p.relative_to(root).as_posix().encode()
            if p.is_symlink():
                h.update(b"L" + rel + b"\0" + os.readlink(p).encode() + b"\0")
            else:
                h.update(b"F" + rel + b"\0" + p.read_bytes() + b"\0")
        self._layer_keys[cache] = h.hexdigest()
        return self._layer_keys[cache]

    def setup_layer(self, spec: TaskSpec, declared: Mapping[str, Any] | None = None,
                    env_digest: str | None = None) -> SetupLayer | None:
        """The task's cached setup layer, building it on the pristine start state when missing (None: no setup)."""
        from .container_env import environment_digest, validate_environment

        declared = dict(declared) if declared is not None else validate_environment(spec.metadata.get("environment"))
        if not declared["setup"]:
            return None
        if env_digest is None:
            env_digest = environment_digest(declared, cache_dir=(self._layer_root() / "env-digests") if declared.get("mounts") else None)
        key = self._layer_key(spec, declared, env_digest)
        root = self._layer_root()
        final = root / key[:40]
        if (final / "layer.json").is_file():
            try:
                return SetupLayer.load(final)
            except (OSError, ValueError, KeyError):
                pass
        with _file_lock(root / f"{key[:40]}.lock"):
            if (final / "layer.json").is_file():
                try:
                    return SetupLayer.load(final)
                except (OSError, ValueError, KeyError):
                    _rmtree(final)
            elif final.exists():
                _rmtree(final)
            return self._build_layer(spec, declared, env_digest, key, final)

    def _run_setup(self, spec: TaskSpec, declared: Mapping[str, Any], work: Path, scratch: Path) -> dict[str, Any]:
        """Run the declared setup commands on `work` (a pristine start-state copy): `{"ok", "reason", "network", ...}`."""
        out: dict[str, Any] = {"ok": True, "reason": "", "network": "none", "warnings": [], "tail": "", "commands": []}
        if declared["kind"] == "container":
            from .container_env import ContainerSession, configured_runtime

            runtime = self.container_runtime or configured_runtime(self.config)
            session = ContainerSession(declared, work, runtime=runtime, setup=True)
            try:
                with session:
                    pass
            except KernelSandboxUnavailable as exc:
                result = session.setup_result
                return {**out, "ok": False, "reason": str(exc)[:400], "network": session.setup_network,
                        "warnings": list(session.warnings), "tail": result.output[-800:] if result is not None else ""}
            return {**out, "network": session.setup_network, "warnings": list(session.warnings),
                    "pulled": list(session.pulled), "commands": list(declared["setup"])}
        for command in declared["setup"]:
            run = self.run_command(spec, work, "setup", command, declared["setup_timeout_s"], scratch=scratch,
                                   prepared=True, allow_network=declared["network"]["setup"] == "online")
            out["commands"].append(command)
            out["network"] = run.network or out["network"]
            if run.network_warning and run.network_warning not in out["warnings"]:
                out["warnings"].append(run.network_warning)
            if run.exit_code or run.timed_out or run.infrastructure:
                return {**out, "ok": False, "tail": run.output[-800:],
                        "reason": f"setup command exited {run.exit_code}" + (" (timed out)" if run.timed_out else "")
                                  + (" (could not run)" if run.infrastructure else "")}
        return out

    def _build_layer(self, spec: TaskSpec, declared: Mapping[str, Any], env_digest: str, key: str, final: Path) -> SetupLayer:
        attempts: list[dict[str, Any]] = []
        for attempt in (1, 2):  # a failure is re-run on the start state before it is called infrastructure
            staging = final.parent / f".build-{final.name[:16]}-{uuid.uuid4().hex[:8]}"
            try:
                work = _copy_candidate(Path(spec.public.workspace_dir), staging / "w")
                scratch = staging / "scratch"
                scratch.mkdir()
                before = _tree_state(work)
                t0 = time.monotonic()
                outcome = self._run_setup(spec, declared, work, scratch)
                if outcome["ok"]:
                    return self._publish_layer(work, before, scratch, final, key=key, env_digest=env_digest,
                                               spec=spec, declared=declared, outcome=outcome, attempt=attempt,
                                               wall_s=time.monotonic() - t0, failures=attempts)
                attempts.append({"attempt": attempt, "reason": outcome["reason"], "network": outcome["network"],
                                 "tail": outcome["tail"]})
            except (KernelSandboxUnavailable, OSError, ValueError) as exc:
                attempts.append({"attempt": attempt, "reason": f"{type(exc).__name__}: {exc}"[:400]})
            finally:
                _rmtree(staging)
        raise TaskSetupFailed("task environment setup failed on the pristine start state, also when re-run; no checks "
                              f"were run (infrastructure, not a candidate outcome): {attempts[-1]['reason']}", attempts)

    def _publish_layer(self, work: Path, before: Mapping[str, tuple], scratch: Path, final: Path, *, key: str,
                       env_digest: str, spec: TaskSpec, declared: Mapping[str, Any], outcome: Mapping[str, Any],
                       attempt: int, wall_s: float, failures: Sequence[Mapping[str, Any]]) -> SetupLayer:
        after = _tree_state(work)
        new = set(after) - set(before)
        created = sorted(r for r in new if PurePosixPath(r).parent.as_posix() not in new)
        gone = set(before) - set(after)
        removed = sorted(r for r in gone if PurePosixPath(r).parent.as_posix() not in gone)
        modified = sorted(r for r in set(before) & set(after) if before[r][0] != "dir" and before[r] != after[r])
        layer = final.parent / f".{final.name}.publish-{uuid.uuid4().hex[:8]}"
        (layer / "work").mkdir(parents=True)
        entries = []
        for rel in created:
            dest = layer / "work" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(work / rel, dest)
            entries.append({"path": rel, "kind": after[rel][0]})
        m2 = scratch / "m2"
        has_m2 = m2.is_dir() and not m2.is_symlink() and any(m2.iterdir())
        if has_m2:
            os.rename(m2, layer / "m2")
        warnings = list(outcome.get("warnings") or ())
        if modified or removed:
            warnings.append(f"setup changed {len(modified) + len(removed)} start-state path(s); candidate copies keep "
                            "their own versions (only paths setup created are in the layer)")
        record = {"schema": SETUP_LAYER_VERSION, "key": key, "task_id": spec.task_id, "environment_digest": env_digest,
                  "task_digest": self._task_digest(spec), "kind": declared["kind"],
                  "mode": declared.get("setup_layer", "read_only"), "commands": list(outcome.get("commands") or ()),
                  "network": outcome.get("network"), "warnings": warnings, "entries": entries, "m2": has_m2,
                  "modified_start_paths": modified[:50], "removed_start_paths": removed[:50], "attempt": attempt,
                  "earlier_failures": [dict(f) for f in failures], "pulled_images": list(outcome.get("pulled") or ()),
                  "wall_s": round(wall_s, 3), "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        (layer / "layer.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.rename(layer, final)
        return SetupLayer.load(final)

    @staticmethod
    def _apply_layer(layer: SetupLayer, work: Path, mode: str) -> tuple[tuple[str, Path], ...]:
        """Replace whatever the candidate copy holds at the layer's paths: read-only bind points (`read_only`), or
        copies (`copy`, links, and paths beyond the bind limit). The cached layer itself is never written."""
        from .signals import plain_parent

        binds: list[tuple[str, Path]] = []
        for rel, kind in layer.entries:
            src = layer.work / rel
            dest = plain_parent(Path(work), rel) / PurePosixPath(rel).name
            _remove_entry(dest)
            if mode == "read_only" and kind in ("dir", "file") and len(binds) < _LAYER_BIND_LIMIT \
                    and not re.search(r"[,\n\r:]", rel):
                if kind == "dir":
                    dest.mkdir()
                else:
                    dest.touch()
                binds.append((f"/work/{rel}", src))
            elif kind == "link":
                dest.symlink_to(os.readlink(src))
            elif kind == "dir":
                shutil.copytree(src, dest, symlinks=True)
            else:
                shutil.copy2(src, dest)
        return tuple(binds)

    @contextmanager
    def _prepared_environment(self, spec: TaskSpec, work: Path, scratch: Path, *, score_dir: Path | None = None):
        from .container_env import ContainerSession, configured_runtime, environment_digest, validate_environment

        declared = validate_environment(spec.metadata.get("environment"))
        expected = spec.metadata.get("environment_digest")
        actual = environment_digest(declared, cache_dir=(self._layer_root() / "env-digests") if declared.get("mounts") else None)
        if expected and expected != actual:
            raise KernelSandboxUnavailable("task environment changed since validation; run task validate again")
        if not expected and declared.get("mounts"):
            self._bind_environment(spec, actual)
        layer = self.setup_layer(spec, declared, actual) if declared["setup"] else None
        binds = self._apply_layer(layer, Path(work), declared.get("setup_layer", "read_only")) if layer is not None else ()
        rw = (("/evoh/score", Path(score_dir)),) if score_dir is not None else ()
        prepared = PreparedEnvironment(None, layer, binds, rw, actual)
        if declared["kind"] == "container":
            runtime = self.container_runtime or configured_runtime(self.config)
            with ContainerSession(declared, work, runtime=runtime, layer_mounts=[(src, dst) for dst, src in binds],
                                  rw_mounts=[(src, dst) for dst, src in rw]) as session:
                prepared.session = session
                yield prepared
        else:
            yield prepared

    def run_command(self, spec: TaskSpec, work: Path, name: str, command: str, timeout_s: float, *,
                    mandatory: bool = True, scratch: Path | None = None, prepared: bool = False,
                    container: Any = None, allow_network: bool = False, extra_env: Mapping[str, str] | None = None,
                    prepared_env: PreparedEnvironment | None = None) -> CommandRun:
        scratch = Path(scratch) if scratch is not None else Path(work).parent
        if not prepared:
            with self._prepared_environment(spec, Path(work), scratch) as env_ready:
                return self.run_command(spec, work, name, command, timeout_s, mandatory=mandatory, scratch=scratch,
                                        prepared=True, extra_env=extra_env, prepared_env=env_ready)
        container = container if container is not None else (prepared_env.session if prepared_env is not None else None)
        if container is not None:
            res = container.run(command, timeout_s, env=extra_env)
        else:
            ro, rw, env = self._sandbox(spec, scratch, prepared_env)
            if allow_network and "MAVEN_ARGS" in env and "MAVEN_ARGS" not in (spec.metadata.get("environment") or {}).get("env", {}):
                # Online setup may fill the private /m2 repository; the checks
                # below retain the default -o and isolated network namespace.
                env["MAVEN_ARGS"] = env["MAVEN_ARGS"].replace(" -o ", " ")
            res = run_sandboxed(["/bin/bash", "-c", command], work_dir=Path(work), timeout_s=timeout_s, ro_binds=ro, rw_binds=rw,
                                env={**env, **dict(extra_env or {})}, **({"allow_network": True} if allow_network else {}))
        cannot_run = res.exit_code in (126, 127) and _CANNOT_RUN_RE.search(res.output) is not None
        return CommandRun(name, command, res.exit_code, res.timed_out, res.wall_s, res.output,
                          bool(res.infrastructure_error or cannot_run), mandatory,
                          network=str(getattr(res, "network", "") or ""), network_warning=str(getattr(res, "network_warning", "") or ""))

    def run_checks(self, spec: TaskSpec, candidate_dir: Path, *, names: Sequence[str] | None = None) -> list[CommandRun]:
        """The public checks (all, or those named) on one sandboxed copy of `candidate_dir`."""
        checks = [CommandCheck(**c) for c in spec.metadata.get("checks") or ()]
        if names:
            checks = [c for c in checks if c.name in set(names)]
        work_root = Path(tempfile.mkdtemp(prefix=f"evoh-cmd-pub-{spec.task_id}-"))
        try:
            work = _copy_candidate(Path(candidate_dir), work_root / "w")
            with self._prepared_environment(spec, work, work_root) as env_ready:
                runs = []
                for i, c in enumerate(checks):
                    run = self.run_command(spec, work, c.name, c.command, c.timeout_s, mandatory=c.mandatory,
                                           scratch=work_root, prepared=True, prepared_env=env_ready)
                    runs.append(run)
                    if env_ready.closed:
                        runs.extend(CommandRun(c.name, c.command, 125, False, 0.0,
                                               "container was removed after an earlier check timed out", True, c.mandatory)
                                    for c in checks[i + 1:])
                        break  # timeout removed the whole container; never run outside it
                return runs
        finally:
            _rmtree(work_root)

    @staticmethod
    def public_status(runs: Sequence[CommandRun]) -> SignalStatus:
        mandatory = [r for r in runs if r.mandatory]
        if any(r.status == SignalStatus.FAILED for r in mandatory):
            return SignalStatus.FAILED
        if any(r.status == SignalStatus.INCONCLUSIVE for r in mandatory):
            return SignalStatus.INCONCLUSIVE
        return SignalStatus.PASSED

    def assess_public(self, spec: TaskSpec, candidate_dir: Path) -> AssessmentResult:
        runs = self.run_checks(spec, candidate_dir)
        status = self.public_status(runs)
        verdict = {SignalStatus.PASSED: "public_pass" if any(r.mandatory for r in runs) else "no_mandatory_checks",
                   SignalStatus.FAILED: "public_fail", SignalStatus.INCONCLUSIVE: "infrastructure_failure"}[status]
        return AssessmentResult(spec.task_id, self.name, "public", status, verdict,
                                details={"checks": [r.record() for r in runs], "assessor_version": self.version},
                                commands=tuple({"stage": f"check:{r.name}", "exit_code": r.exit_code, "timed_out": r.timed_out,
                                                "wall_s": r.wall_s} for r in runs))

    def assess_hidden(self, spec: TaskSpec, candidate_dir: Path, *, validated: bool | None = None) -> AssessmentResult:
        """`validated` (default: the task records an `environment_digest`) makes exit 0 without score evidence a 0;
        `evoh task validate` passes False while it checks that the acceptance can grade the start state."""
        if spec.hidden is None or not spec.hidden.extra.get("acceptance"):
            raise ValueError(f"command TaskSpec {spec.task_id} has no hidden acceptance")
        acc = CommandAcceptance(**dict(spec.hidden.extra["acceptance"]))
        files_dir = spec.hidden.extra.get("files_dir")
        validated = bool(spec.metadata.get("environment_digest")) if validated is None else bool(validated)
        trial_scores = []
        runs = []
        isolation: dict[str, Any] = {}
        for trial in range(acc.trials):
            work_root = Path(tempfile.mkdtemp(prefix=f"evoh-cmd-hid-{spec.task_id}-"))
            try:
                work = _copy_candidate(Path(candidate_dir), work_root / "w")
                score_dir = None
                if acc.score_channel == "file":
                    score_dir = work_root / "score"
                    score_dir.mkdir()
                with self._prepared_environment(spec, work, work_root, score_dir=score_dir) as env_ready:
                    isolation = {}
                    overlaid = overlay_files(Path(files_dir), work, start_dir=spec.public.workspace_dir,
                                             isolation=isolation) if files_dir else []
                    extra = {"EVOH_REPORT": "/work/EVOH_REPORT.md", "EVOH_TRIAL": str(trial + 1),
                             **({"EVOH_SCORE_DIR": "/evoh/score"} if score_dir is not None else {})}
                    run = self.run_command(spec, work, "acceptance", acc.command, acc.timeout_s, scratch=work_root,
                                           prepared=True, prepared_env=env_ready, extra_env=extra)
                    scored = score_acceptance(acc.score, run, work, direction=acc.direction, threshold=acc.threshold,
                                              validated=validated, score_dir=score_dir)
                trial_scores.append(scored)
                runs.append(run)
            finally:
                _rmtree(work_root)
        if acc.mode[0] == "metric":
            metrics = [s.get("metric") for s in trial_scores]
            if any(s["score"] is None for s in trial_scores):
                scored = {**scored, "score": None, "passed": None, "total": None, "reason": "one or more metric trials could not grade"}
            elif any(m is None for m in metrics):
                scored = {**scored, "score": 0.0, "passed": 0, "total": 1, "reason": "one or more metric trials failed before producing a metric"}
            else:
                median = statistics.median(metrics)
                ok = all(r.exit_code == 0 and not r.timed_out for r in runs) and (
                    median <= acc.threshold if acc.direction == "min" else median >= acc.threshold)
                scored = {**scored, "score": float(ok), "passed": int(ok), "total": 1, "metric": median,
                          "median": median, "reason": f"median metric={median}; {acc.direction} threshold={acc.threshold}"}
            scored = {**scored, "trials": trial_scores, "aggregation": "median"}
        score = scored["score"]
        if score is None:
            status, verdict = SignalStatus.INCONCLUSIVE, "infrastructure_failure"
        elif score >= 1.0:
            status, verdict = SignalStatus.PASSED, "complete"
        else:
            status = SignalStatus.FAILED
            verdict = "timeout" if run.timed_out else "partial" if score > 0 else "semantic_failure"
        return AssessmentResult(spec.task_id, self.name, "hidden", status, verdict,
                                details={**scored, "exit_code": run.exit_code, "timed_out": run.timed_out,
                                         "infrastructure": run.infrastructure, "overlaid_files": len(overlaid),
                                         **({"overlay_isolation": isolation} if isolation else {}),
                                         "assessor_version": self.version, "tail": run.output[-1500:]},
                                 commands=tuple({"stage": "acceptance", "trial": i + 1, "exit_code": r.exit_code,
                                                 "timed_out": r.timed_out, "wall_s": r.wall_s} for i, r in enumerate(runs)))


# ── Forced-DEV addendum ──────────────────────────────────────────────────────────────────────

_ADDENDUM_SOURCE = {"vek_openjml": "vek", "frontier_script": "frontier", "composed_maven": "composed"}


def forced_dev_addendum_rows(specs: Sequence[TaskSpec]) -> list[dict[str, Any]]:
    """One addendum row per group (tasks sharing a group stay together)."""
    rows: dict[str, dict[str, Any]] = {}
    for sp in specs:
        if sp.split != SplitKind.DEV:
            raise ValueError(f"forced-DEV addendum refuses non-DEV task {sp.task_id} ({sp.split.value})")
        source = _ADDENDUM_SOURCE.get(sp.task_type)
        if source is None:
            raise ValueError(f"task type {sp.task_type!r} of {sp.task_id} has no forced-DEV rule")
        row = rows.setdefault(
            sp.group_id,
            {"group_id": sp.group_id, "source": source, "band": sp.band, "task_ids": [], "ancestry_group_ids": list(sp.ancestry_group_ids), "cg_role": sp.cg_role},
        )
        if row["source"] != source or list(sp.ancestry_group_ids) != row["ancestry_group_ids"]:
            raise ValueError(f"group {sp.group_id} mixes rules or ancestry")
        row["task_ids"].append(sp.task_id)
    return list(rows.values())


def write_forced_dev_addendum(
    specs: Sequence[TaskSpec],
    out_path: Path,
    *,
    addendum_id: str,
    manifest_path: Path | None = None,
    created: str | None = None,
    note: str = "",
    replaces: Path | None = None,
) -> Path:
    """Emit an `evoh.assignment_addendum/v1` forced-DEV addendum, validated against the frozen manifest
    and every other default addendum (`replaces`, default `out_path` if it exists, is not counted)."""
    from .p_assign import build_forced_dev_addendum

    p = Path(out_path)
    doc = build_forced_dev_addendum(
        forced_dev_addendum_rows(specs),
        manifest_path=manifest_path,
        created=created or time.strftime("%Y-%m-%d", time.gmtime()),
        note=note or f"{addendum_id}: evoh-b forced-DEV tasks (docs/evoh_prototypeB.md §0, Tier E)",
        replaces=replaces if replaces is not None else (p if p.exists() else None),
    )
    doc["addendum_id"] = addendum_id
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return p
