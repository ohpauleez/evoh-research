"""Shared contract for P3 T1 signal workers (full-p-plan §5).

A worker runs *around* an executor run, never inside the executor's context. It reads two
workspaces (the task start state and the candidate) and emits freshness-bound `SignalRecord`s
(evidence class T1 by default). Workers never build inside the given workspaces: `BuildCache`
copies a workspace into the worker scratch area, compiles it once per source fingerprint, and
shares the build between workers of the same run (and the base build between runs of a task).

Workers never see hidden reference tests; T1 is harness evidence available to improvers and
learners (design §6.2).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import json
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Literal, Mapping, Protocol, Sequence

from .kernel_sandbox import run_untrusted, tool_env
from .records import EvidenceClass, SignalRecord, SignalStatus, SignalTag, sha256_text
from .signals import copy_workspace, dependency_fingerprint, run_maven, workspace_source_fingerprint
from .tasks import JavaToolchain

REPO_ROOT = Path(__file__).resolve().parents[3]
# Pinned third-party analyzers live outside the answer-free Maven repository (operator decision,
# 2026-12-05). The directory is git-ignored; `work/evoh-p-track/tooling/manifest.json` records
# every artifact's URL, version and SHA-256.
DEFAULT_TOOL_CACHE = REPO_ROOT / ".opencode" / "tooling" / "evoh-p3"


class WorkerKind(StrEnum):
    DETERMINISTIC = "deterministic"
    MODEL = "model"


class Dispatch(StrEnum):
    ALWAYS = "always"  # cheap deterministic workers, run on every candidate
    PURCHASABLE = "purchasable"  # bought per run (logged; randomized in B3 studies)
    SPIKE = "spike"  # only after its go/no-go qualifies it


@dataclass(frozen=True)
class T1Context:
    run_id: str
    task_id: str
    base_workspace: Path  # pristine task start state (read only)
    candidate_workspace: Path  # candidate state (read only)
    diff_text: str  # unified diff candidate vs base, harness files excluded
    changed_files: tuple[str, ...]  # repo-relative paths, harness files excluded
    maven_module: str | None
    toolchain: JavaToolchain
    work_dir: Path  # private scratch directory for this run's workers
    brief_text: str = ""  # the executor-visible brief; never hidden-test content
    tool_cache: Path = DEFAULT_TOOL_CACHE
    evidence_class: EvidenceClass = EvidenceClass.T1

    @property
    def changed_main_files(self) -> tuple[str, ...]:
        return tuple(f for f in self.changed_files if "/src/main/java/" in f"/{f}" and f.endswith(".java"))

    @property
    def changed_test_files(self) -> tuple[str, ...]:
        return tuple(f for f in self.changed_files if "/src/test/java/" in f"/{f}" and f.endswith(".java"))


@dataclass(frozen=True)
class T1Result:
    worker: str
    status: Literal["ok", "skipped", "error"]
    signals: tuple[SignalRecord, ...] = ()
    wall_seconds: float = 0.0
    cost_usd: float = 0.0
    detail: str = ""
    artifacts: Mapping[str, str] = field(default_factory=dict)  # name -> path

    def to_dict(self) -> dict[str, Any]:
        return {
            "worker": self.worker,
            "status": self.status,
            "signals": [s.to_dict() for s in self.signals],
            "wall_seconds": self.wall_seconds,
            "cost_usd": self.cost_usd,
            "detail": self.detail,
            "artifacts": dict(self.artifacts),
        }


class T1Worker(Protocol):
    name: str
    version: str
    kind: WorkerKind
    dispatch: Dispatch

    def applicable(self, ctx: T1Context) -> bool: ...

    def run(self, ctx: T1Context) -> T1Result: ...


# --------------------------------------------------------------------------------------------------
# Signals
# --------------------------------------------------------------------------------------------------


def make_t1_signal(
    ctx: T1Context,
    *,
    producer: str,
    producer_version: str,
    signal_kind: str,
    status: SignalStatus,
    command: str,
    config: Mapping[str, Any] | str,
    coverage: str,
    findings: Sequence[Mapping[str, Any]] = (),
    summary: str = "",
    raw_log_path: Path | str | None = None,
    tag: SignalTag = SignalTag.HARNESS_ADDED,
) -> SignalRecord:
    """A `SignalRecord` bound to the candidate's current source and dependency fingerprints (P14)."""
    cand = Path(ctx.candidate_workspace)
    config_text = config if isinstance(config, str) else json.dumps(config, sort_keys=True, default=str)
    return SignalRecord(
        signal_id=f"sig:{ctx.run_id}:{signal_kind}:{sha256_text(config_text + summary)[:8]}",
        run_id=ctx.run_id,
        signal_kind=signal_kind,
        producer=producer,
        producer_version=producer_version,
        command=command,
        config_hash=sha256_text(config_text),
        source_fingerprint=workspace_source_fingerprint(cand),
        dependency_fingerprint=dependency_fingerprint(cand),
        coverage=coverage,
        status=status,
        tag=tag,
        evidence_class=ctx.evidence_class,
        raw_log_path=str(raw_log_path) if raw_log_path is not None else None,
        findings=tuple(dict(f) for f in findings),
        summary=summary,
        recorded_at=time.time(),
    )


# --------------------------------------------------------------------------------------------------
# Changed lines
# --------------------------------------------------------------------------------------------------

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_line_map(diff_text: str) -> dict[str, frozenset[int]]:
    """Candidate-side line numbers of added lines, per file (deleted files are omitted).

    A pure deletion inside a file marks the candidate line that follows it, so a worker asking
    "are the changed lines covered?" still sees the edit site.
    """
    out: dict[str, set[int]] = {}
    path: str | None = None
    line = 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            path = None if target == "/dev/null" else (target[2:] if target.startswith("b/") else target)
            continue
        if raw.startswith("--- ") or raw.startswith("diff --git"):
            continue
        m = _HUNK_RE.match(raw)
        if m:
            line = int(m.group(1))
            continue
        if path is None or not raw:
            continue
        tag = raw[0]
        if tag == "+":
            out.setdefault(path, set()).add(line)
            line += 1
        elif tag == "-":
            out.setdefault(path, set()).add(line)
        elif tag == " ":
            line += 1
    return {k: frozenset(v) for k, v in out.items()}


def java_class_of_source(rel_path: str) -> str | None:
    """`gson/src/main/java/com/google/gson/Gson.java` -> `com.google.gson.Gson`."""
    norm = "/" + rel_path.replace("\\", "/")
    for marker in ("/src/main/java/", "/src/test/java/"):
        if marker in norm and norm.endswith(".java"):
            return norm.split(marker, 1)[1][: -len(".java")].replace("/", ".")
    return None


# --------------------------------------------------------------------------------------------------
# Builds
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BuiltWorkspace:
    root: Path  # private copy that was built
    source_fingerprint: str
    ok: bool
    module_dir: Path  # root / module (or root)
    classes_dir: Path
    test_classes_dir: Path
    log_path: Path
    wall_seconds: float


class BuildCache:
    """Compile each distinct workspace state once (`mvn -o test-compile`) and share the result.

    Keyed by source fingerprint, so the base build of a task is reused by every candidate run that
    shares the cache root. Thread-safe: concurrent requests for one fingerprint build once.
    """

    def __init__(self, root: Path, toolchain: JavaToolchain, *, timeout_s: float = 600.0) -> None:
        self.root = Path(root)
        self.toolchain = toolchain
        self.timeout_s = timeout_s
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, workspace: Path, module: str | None) -> BuiltWorkspace:
        fp = workspace_source_fingerprint(Path(workspace))
        key = hashlib.sha256(f"{fp}|{module}".encode()).hexdigest()[:16]
        with self._lock(key):
            dest = self.root / key
            meta = dest / "build.json"
            if meta.is_file():
                d = json.loads(meta.read_text(encoding="utf-8"))
                return _built_from(dest, d)
            if dest.exists():
                shutil.rmtree(dest)
            ws = copy_workspace(Path(workspace), dest / "ws", include_git=False)
            settings = self.toolchain.maven_settings(module)
            log = dest / "build.log"
            run = run_maven(ws, settings, ["test-compile"], local_repo=dest / "m2", timeout_s=self.timeout_s, log_path=log)
            mod_dir = ws / module if module else ws
            d = {
                "source_fingerprint": fp,
                "ok": run.exit_code == 0 and not run.timed_out,
                "module": module,
                "wall_seconds": run.wall_seconds,
            }
            meta.write_text(json.dumps(d, indent=1) + "\n", encoding="utf-8")
            return BuiltWorkspace(
                root=ws,
                source_fingerprint=fp,
                ok=bool(d["ok"]),
                module_dir=mod_dir,
                classes_dir=mod_dir / "target" / "classes",
                test_classes_dir=mod_dir / "target" / "test-classes",
                log_path=log,
                wall_seconds=run.wall_seconds,
            )


def _built_from(dest: Path, d: Mapping[str, Any]) -> BuiltWorkspace:
    ws = dest / "ws"
    module = d.get("module")
    mod_dir = ws / module if module else ws
    return BuiltWorkspace(
        root=ws,
        source_fingerprint=str(d["source_fingerprint"]),
        ok=bool(d["ok"]),
        module_dir=mod_dir,
        classes_dir=mod_dir / "target" / "classes",
        test_classes_dir=mod_dir / "target" / "test-classes",
        log_path=dest / "build.log",
        wall_seconds=float(d.get("wall_seconds") or 0.0),
    )


# --------------------------------------------------------------------------------------------------
# JDK tools on candidate output
# --------------------------------------------------------------------------------------------------


def jdk_env(java_home: Path) -> dict[str, str]:
    """Clean environment for a sandboxed JDK tool."""
    return tool_env(Path(java_home) / "bin", JAVA_HOME=str(java_home))


def run_javap_sandboxed(
    java_home: Path,
    classes_dir: Path,
    class_names: Sequence[str] | None = None,
    *,
    line_tables: bool = False,
    timeout_s: float = 120.0,
    batch: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """`bytecode_api.run_javap` with every `javap` batch inside the kernel sandbox (the class files
    are candidate build output; they and the JDK are mounted read-only)."""
    import subprocess

    from .bytecode_api import JAVAP_BATCH, list_classes, parse_javap

    javap = Path(java_home) / "bin" / "javap"
    names = list(class_names) if class_names is not None else list_classes(classes_dir)
    size = batch or JAVAP_BATCH
    model: dict[str, Any] = {}
    cmds: list[str] = []
    flags = ["-p", "-s"] + (["-l"] if line_tables else [])
    for i in range(0, len(names), size):
        chunk = names[i : i + size]
        cmd = [str(javap), *flags, "-cp", str(classes_dir), *chunk]
        cmds.append(" ".join([str(javap), *flags, "-cp", str(classes_dir), f"<{len(chunk)} classes>"]))
        res = run_untrusted(cmd, cwd=Path(classes_dir), writable=[], readonly=[Path(classes_dir), Path(java_home)],
                            env=jdk_env(java_home), timeout_s=timeout_s, merge_stderr=False)
        if res.timed_out:
            raise subprocess.TimeoutExpired(cmd[:4], timeout_s)
        model.update(parse_javap(res.output))
    return model, cmds
