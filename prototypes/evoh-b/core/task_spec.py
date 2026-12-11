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
- `FrontierScriptAssessor` (JVM1, CON1, JML1; CON1 uses the qualified v2 grader of
  `work/concurrency-grader-audit/graders/CON1-v2`);
- `VekOpenJmlAssessor` (VEK T01/T02 bundles built by `core.vek_tasks`: the real
  `qualify.py check-candidate` guard, OpenJML ESC and feasibility, the private behavioural suite).

Sandbox (mirrors `work/capability-frontier-calibration/frontier.py::view` and the pilot runtime's
`base_view`; implemented by `core.kernel_sandbox`): clean environment, no network, private /tmp,
user/PID/IPC/UTS namespaces, resource limits over the whole process tree, the candidate as a
read-write temporary copy at `/work`, the toolchain (JDK, Maven, OpenJML, caches) read-only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from typing import Any, Mapping, Protocol, Sequence

from .kernel_sandbox import KernelLimits, KernelSandboxUnavailable, Mount, run_untrusted_mounts, sandbox_mode
from .records import EvidenceClass, SignalStatus, SplitKind
from .tasks import PreparedJavaTask, discover_java_toolchain

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTIER_ROOT = REPO_ROOT / "work" / "capability-frontier-calibration"
VEK_ROOT = REPO_ROOT / "work" / "verified-event-kernel-stateful-calibration"
CON1_AUDIT_ROOT = REPO_ROOT / "work" / "concurrency-grader-audit"
CON1_V2_GRADER_DIR = CON1_AUDIT_ROOT / "graders" / "CON1-v2"
EVOH_B_WORK = REPO_ROOT / "work" / "evoh-b"
EVOH_B_TASKS_ROOT = EVOH_B_WORK / "tasks"
OPENJML_HOME = Path(os.environ.get("OPENJML_HOME", str(REPO_ROOT / ".opencode/tooling/vek/openjml")))
JAVA21_HOME = Path(os.environ.get("EVOH_JAVA21_HOME", "/usr/lib/jvm/java-21-openjdk-amd64"))
VEK_M2_CACHE = Path(os.environ.get("MAVEN_REPO", str(REPO_ROOT / ".opencode/tooling/vek/m2")))

_HIDDEN_PATH_MARKERS = ("hidden", "grader", "reference", "answer", "secret", "vault")
_COPY_IGNORE = shutil.ignore_patterns(".git", "target", "out", "__pycache__", ".evoh-build")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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
        [str(c) for c in command], cwd=chdir, mounts=mounts, env=envmap, timeout_s=timeout_s, limits=ASSESSOR_LIMITS
    )
    return SandboxResult(
        argv=res.argv,
        exit_code=124 if res.timed_out else res.exit_code,
        output=res.output,
        timed_out=res.timed_out,
        wall_s=res.wall_seconds,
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
    task_type: str  # "maven" | "frontier_script" | "vek_openjml" | "composed_maven"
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
    patch, hidden test patch) is a leak, whatever its name; so is a hidden-marker directory.
    """
    view_dir = Path(view_dir)
    private = spec.hidden.private_file_hashes() if spec.hidden is not None else {}
    violations: list[str] = []
    for item in sorted(view_dir.rglob("*")):
        rel = item.relative_to(view_dir).as_posix()
        if any(seg in ("graders", "grader", "hidden", "hidden_eval_logs", "hidden_tests", "reference") for seg in Path(rel).parts):
            violations.append(f"hidden-marker path {rel!r}")
        if not item.is_file():
            continue
        if item.name in ("hidden_tests.patch", "reference_fix.patch", "reference_tests.patch", "Check.java"):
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


def frontier_grader(name: str, frontier_root: Path = FRONTIER_ROOT, *, con1_grader_dir: Path = CON1_V2_GRADER_DIR) -> tuple[Path, str]:
    """`(grader_dir, version)`: CON1 uses the qualified v2 grader; JVM1/JML1 the recorded v1 graders."""
    if name == "CON1":
        return Path(con1_grader_dir), "CON1-v2"
    return Path(frontier_root) / "graders" / name, f"{name}-v1"


def build_frontier_task_specs(
    frontier_root: Path = FRONTIER_ROOT, *, con1_grader_dir: Path = CON1_V2_GRADER_DIR
) -> list[TaskSpec]:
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
                metadata={"frontier_task": name, "target_file": target_file, "forced_dev": True, "grader_version": version},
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


def build_vek_task_specs(bundle_root: Path | None = None) -> list[TaskSpec]:
    """Forced-DEV VEK T01/T02 `TaskSpec`s loaded from the bundles built by `core.vek_tasks`."""
    from .vek_tasks import DEFAULT_VEK_BUNDLE_ROOT, load_vek_task_specs

    root = Path(bundle_root) if bundle_root is not None else DEFAULT_VEK_BUNDLE_ROOT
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
) -> TaskSpec:
    """Load a Gson `PreparedJavaTask` bundle (single-fault or composed) as a `TaskSpec`.

    Without an explicit `group_id`/`split`, both come from the frozen manifest plus forced-DEV
    addenda (`p_assign.load_frozen_manifest`); a bundle the manifest does not list raises
    `SplitRoutingError`. Public: the hard brief, the start workspace and the module. Hidden: the
    reference test patch and every file under the bundle's `hidden/` directory.
    """
    from .p_assign import SplitRoutingError, load_frozen_manifest

    pt = PreparedJavaTask.load(Path(bundle_dir))
    vs = dict(pt.validation_summary)
    comp = vs.get("composition") or {}
    ancestry = tuple(str(g) for g in comp.get("constituent_groups") or ())
    if group_id is None or split is None:
        index = load_frozen_manifest(manifest_path)
        info = index.get(pt.task_id)
        if info is None:
            raise SplitRoutingError(f"bundle task {pt.task_id!r} is not in the frozen manifest or a forced-DEV addendum")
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
        task_type="composed_maven" if composed else "maven",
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
