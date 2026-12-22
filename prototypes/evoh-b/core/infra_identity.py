"""Infrastructure identity for §2.2 stamps: `infra_epoch` is a digest of what makes runs comparable.

Components: the OpenCode binary (content hash of its bytes), the evoh plugin sources, the Python harness
(kernel code, seed policies and programs), the model role map as it runs, the JDK and Maven installations,
the assessment protocol, and the kernel sandbox mode (cgroup or the labelled rlimit + watchdog fallback).
Editor changes to C9/C10/C11 are tree identities, never epochs.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
from pathlib import Path
import platform
import subprocess
from typing import Any, Mapping

from .records import canonical_json, sha256_text


@lru_cache(maxsize=16)
def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_sha256(root: Path, *, suffixes: tuple[str, ...] = (".ts", ".json", ".py", ".toml"),
                exclude: frozenset[str] = frozenset()) -> str:
    """Content digest of the source files under `root` (sorted paths; build output and `exclude`d relative paths
    excluded)."""
    root = Path(root)
    h = hashlib.sha256()
    if not root.is_dir():
        return "missing"
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if not p.is_file() or p.suffix not in suffixes or any(part in ("node_modules", "dist", ".git", "__pycache__") for part in p.parts):
            continue
        if rel in exclude:
            continue
        h.update(rel.encode())
        h.update(b"\0")
        h.update(p.read_bytes())
    return h.hexdigest()


def _version_of(cmd: list[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return (out.stdout + out.stderr).strip().splitlines()[0][:200] if (out.stdout + out.stderr).strip() else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


@lru_cache(maxsize=16)
def _toolchain_identity_of(java_home: str, mvn_bin: str, m2_repo: str) -> tuple[tuple[str, str], ...]:
    return (
        ("java", _version_of([str(Path(java_home) / "bin" / "java"), "-version"])),
        ("maven", _version_of([mvn_bin, "-v"])),
        ("maven_home", str(Path(mvn_bin).resolve().parent.parent)),
        ("m2_repo", str(Path(m2_repo).resolve())),
    )


def toolchain_identity(toolchain: Any | None = None) -> dict[str, str]:
    """JDK and Maven versions plus the Maven home and repository tail of `toolchain` (default: discovered from the
    resolved configuration, `tasks.discover_java_toolchain()`)."""
    if toolchain is None:
        from .tasks import discover_java_toolchain

        toolchain = discover_java_toolchain()
    return dict(_toolchain_identity_of(str(toolchain.java_home), str(toolchain.mvn_bin), str(toolchain.m2_repo)))


def sandbox_mode_label() -> str:
    """Kernel sandbox mode (`cgroup` or `rlimit-watchdog`) plus the Bubblewrap binary's digest."""
    import shutil

    from .kernel_sandbox import sandbox_mode

    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return "unavailable:no-bwrap"  # every kernel run fails closed
    return f"{sandbox_mode()}:bwrap-{file_sha256(Path(bwrap))[:12]}"


NO_TOOLCHAIN_IDENTITY: dict[str, str] = {"java": "not-required", "maven": "not-required"}


def infra_identity(*, roles: Mapping[str, Any], assessment_protocol: Path | None = None,
                   opencode_bin: Path | None = None, plugin_dir: Path | None = None,
                   toolchain: Any | None = None, java_required: bool = True) -> dict[str, Any]:
    """The components of the infrastructure epoch (stable across runs on the same setup).

    A stream none of whose tasks builds with the JDK or Maven (`java_required=False`) records the toolchain as not
    required when none is configured or installed."""
    from .gateway import DEFAULT_OPENCODE_BIN, DEFAULT_PLUGIN_DIR, opencode_version
    from .signals import DEFAULT_ASSESSMENT_TOML

    binary = Path(opencode_bin or DEFAULT_OPENCODE_BIN)
    proto = Path(assessment_protocol or DEFAULT_ASSESSMENT_TOML)
    return {
        "host": platform.system().lower() + "-" + platform.machine(),
        "opencode_version": opencode_version(binary) if binary.is_file() else "missing",
        "opencode_binary_sha256": file_sha256(str(binary)) if binary.is_file() else "missing",
        "plugin_sha256": tree_sha256(Path(plugin_dir or DEFAULT_PLUGIN_DIR) / "src"),
        # Selection, learning, grading and prompt code: a change makes runs incomparable.
        "harness_sha256": harness_sha256(),
        "roles": {k: (v.canonical if hasattr(v, "canonical") else str(v)) for k, v in sorted(roles.items())},
        "toolchain": (toolchain_identity(toolchain) if toolchain is not None or java_required
                      else dict(NO_TOOLCHAIN_IDENTITY)),
        "assessment_protocol_sha256": file_sha256(str(proto)) if proto.is_file() else "missing",
        "kernel_sandbox": sandbox_mode_label(),
    }


HARNESS_ROOT = Path(__file__).resolve().parents[1]

# Evaluation- and analysis-only modules (the lid-eval frozen evaluation and its analysis). No stream, task or executor
# sidecar imports them (tests/test_lid_eval_stream_order.py checks it), so they cannot change stream behaviour; they
# carry their own digests (`frozen_eval.evaluation_code_sha256`, the analysis freeze hash). Kept out of the harness
# digest so that a later evaluation or analysis fix does not end a running stream's infrastructure epoch.
HARNESS_DIGEST_EXCLUDED: frozenset[str] = frozenset({
    "eval_cli.py", "frozen_eval.py", "lid_eval.py", "lid_eval_analysis.py", "lid_eval_cli.py", "lid_label.py",
    "lid_probe.py", "lid_probe_analysis.py",
})


def harness_sha256(root: Path = HARNESS_ROOT) -> str:
    """Digest of the Python harness (`core/`, without `HARNESS_DIGEST_EXCLUDED`), its seed policies and programs
    (`policies/`) and `pyproject.toml`."""
    h = hashlib.sha256()
    for part in ("core", "policies"):
        exclude = HARNESS_DIGEST_EXCLUDED if part == "core" else frozenset()
        h.update(f"{part}:{tree_sha256(root / part, suffixes=('.py', '.json', '.toml', '.md', '.java', '.txt'), exclude=exclude)}".encode())
    pyproject = root / "pyproject.toml"
    h.update(pyproject.read_bytes() if pyproject.is_file() else b"missing")
    return h.hexdigest()


def evaluation_code_sha256(root: Path = HARNESS_ROOT) -> str:
    """Digest of the evaluation- and analysis-only modules left out of `harness_sha256` (`HARNESS_DIGEST_EXCLUDED`)."""
    h = hashlib.sha256()
    for name in sorted(HARNESS_DIGEST_EXCLUDED):
        p = root / "core" / name
        h.update(name.encode() + b"\0" + (p.read_bytes() if p.is_file() else b"missing") + b"\0")
    return h.hexdigest()


def infra_epoch(identity: Mapping[str, Any]) -> str:
    return "epoch:" + sha256_text(canonical_json(dict(identity)))[:16]
