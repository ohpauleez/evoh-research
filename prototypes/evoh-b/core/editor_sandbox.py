"""Bubblewrap editor sandbox (`evoh_shell`), signal views and harvest revalidation (§2.5, Tier C).

Authority boundary
- Authoritative data (stores, graders, hidden tests, archive records, credentials) never enters the
  sandbox. The sandbox root (the improver workspace, or a flat editor context) is mounted READ-ONLY.
  Only `context/harness/` (`harness/` in a flat context), `output/` and `scratch/` are writable.
  Evidence views (`fitness/`, `probes/`, `tests/`, `archive/`, `telemetry/`, `source/`, `bin/`,
  `checks/`, `signals/`, `analysis/`, `rollouts/`, `pool/`, `library/`, ...) are copies and stay
  read-only; Maven `target/` directories under `source/` are empty per-command scratch.
- Writable areas are staged: a command runs on private copies of `harness/` and `output/`, and only
  regular files are synced back afterwards (symlinks, special files and oversized files are dropped
  and reported). Host-side tools therefore never meet an editor-created symlink. `scratch/` lives
  outside the workspace (in the sandbox state directory) and is visible only inside the sandbox.
- `harvest_and_revalidate` never follows symlinks: it refuses symlinks, non-regular, hard-linked,
  oversized or escaping files with a structured rejection list, and revalidates every artifact.

Isolation: `--unshare-user --disable-userns --unshare-net/pid/ipc/uts/cgroup`, `--new-session`,
`--die-with-parent`, `--clearenv` with a minimal environment (HOME on tmpfs), stdin `/dev/null`;
JDK 21, the answer-free Maven repository (read-only `maven.repo.local.tail`), OpenJML and the system
Python are mounted read-only. A missing `bwrap` fails closed (`SandboxUnavailableError`).

Resources cover the whole process tree: inside the sandbox `RLIMIT_NPROC` (counted per user
namespace, so per sandbox), `RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE`; outside, a watchdog over the
descendant tree enforces aggregate CPU seconds, aggregate RSS and the wall timeout, and a lock-file
semaphore bounds the number of concurrent sandboxes (builds) per host. With a reachable user bus the
command also runs in a `systemd-run --user --scope` with MemoryMax, TasksMax and CPUQuota; the bus
variables are given only to `systemd-run`, never to the sandbox. The active mode is recorded in
every result (`resource_enforcement_mode`).

CLI (used by the plugin tool `evoh_shell`):
    python -m core.editor_sandbox exec --config <file.json> [--root <dir>] [--cwd <rel>] -- <command>
prints one JSON line (`SandboxExecResult.to_dict()`).

Program authoring (decision H, option 2; `EditorShellConfig(program_authoring=True)`, the main arm's authoring
sessions): `context/templates/program/` holds a valid program skeleton (`policies/templates/program/`), and
`run-program` runs a program of the editor's harness through the session's `EditorProgramService`: a Unix socket
bind-mounted into the sandbox (`EDITOR_PROGRAM_SOCKET`) through which the kernel, outside the sandbox, runs the program
exactly as the executor's `evoh_program` does (`programs.ProgramRuntime`: contract validation, the Bubblewrap worker,
`llm_query` sub-calls through the §2.5 broker to the `program_sub` model, the contract's kernel oracle, the executor
view) on a no-follow copy of a sandbox directory, under a per-session sub-call cap (`EDITOR_PROGRAM_SUBCALL_CAP`) drawn
from one envelope reserved from the stream ledger. Without the socket `run-program` runs offline in the sandbox, with
`llm_query` answering an abstention marker and pointer checks only.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field, fields
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid
import weakref

from . import harness_tree as HT
from .ledger import UNKNOWN_COST_ALLOWANCE_USD

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OPENJML_HOME = Path(os.environ.get("OPENJML_HOME", str(REPO_ROOT / ".opencode/tooling/vek/openjml")))

LEGACY_MOUNT = "/context"  # flat editor context (`materialize_editor_context_views`)
SHELL_MOUNT = "/work"  # improver workspace (`GatewayProposer` + `evoh_shell`)
_M2_RO = "/opt/m2-ro"
_M2_RW = "/opt/m2-rw"
_JDK = "/opt/jdk"

VIEW_DIRS: tuple[str, ...] = (
    "fitness", "probes", "tests", "archive", "telemetry", "source", "bin", "checks", "signals",
    "analysis", "rollouts", "pool", "library", "templates",
)
WRITABLE_TOP = frozenset({"harness", "output", "scratch"})
HELPER_NAMES: tuple[str, ...] = ("apply-candidate", "run-tests", "run-probes", "fitness", "lid", "run-program")
SUBCALL_ABSTAIN_MARKER = (
    "[evoh:sub-call-disabled] llm_query is unavailable in the offline editor sandbox; treat this as an abstention."
)

# ── Program authoring (decision H, option 2) ──
# Sub-calls per editor (authoring) session, all `run-program` runs together.
EDITOR_PROGRAM_SUBCALL_CAP = 20
# Declared per-sub-call reservation bound: no broker states a per-call maximum cost, so a sub-call is bounded by what
# the stream's spend guard charges any call whose cost it cannot observe (`ledger.UNKNOWN_COST_ALLOWANCE_USD`), which is
# also what a failed or cost-less reply settles at. Stage A's DEV program sub-calls (Luna) cost at most $0.0035 each.
EDITOR_PROGRAM_CALL_BOUND_USD = UNKNOWN_COST_ALLOWANCE_USD
# The session envelope's dollar cap, never exceeded: a sub-call is admitted only while at least one bound remains, so
# the session spends up to cap - bound ($0.25) before the bound stops it, and the last admitted call fits in the rest.
EDITOR_PROGRAM_CAP_USD = 0.25 + EDITOR_PROGRAM_CALL_BOUND_USD
# Per-call wall bound of a program sub-call (as the sidecar's program lane: min(120, max(5, timeout_s))).
EDITOR_PROGRAM_CALL_WALL_S = 120.0
EDITOR_PROGRAM_SOCKET = "/run/evoh-program/program.sock"  # inside the editor sandbox
EDITOR_PROGRAM_MAX_BODY_BYTES = 2_500_000  # the two program files (each at most MAX_HARVEST_FILE_BYTES) and the args
EDITOR_PROGRAM_MAX_WORKSPACE_BYTES = 256_000_000  # the no-follow copy a run reads (Java sources, logs, reports)
EDITOR_PROGRAM_MAX_WORKSPACE_FILE_BYTES = 16_000_000
EDITOR_PROGRAM_MAX_REPLY_CHARS = 20_000
_PROGRAM_COPY_SKIP = frozenset({".git", "hidden", "hidden_eval_logs", ".opencode", "node_modules", "__pycache__", ".idea"})
PROGRAM_TEMPLATE_DIR = PACKAGE_ROOT / "policies" / "templates" / "program"
PROGRAM_TEMPLATE_FILES: tuple[str, ...] = ("PROGRAM.md", "program.py")

MAX_HARVEST_FILE_BYTES = 512_000
MAX_HARVEST_TOTAL_BYTES = 8_000_000
MAX_ANSWER_BYTES = 2_000_000
MAX_SYNC_FILE_BYTES = 4_000_000
MAX_SYNC_TOTAL_BYTES = 64_000_000
MAX_SYNC_FILES = 4_000
_SOURCE_SKIP = frozenset({".git", "target", "hidden", "hidden_eval_logs", ".opencode", "node_modules", "__pycache__", ".idea"})

# Self-enforced `evoh_shell` check (defence in depth; the sandbox has no network and no privileges).
_FORBIDDEN_CMD_RE = re.compile(
    r"(?:^|[\s;&|(`$])(curl|wget|ssh|scp|sftp|nc|ncat|netcat|telnet|ftp|sudo|su|doas)(?=$|[\s;&|)`])"
)


class SandboxUnavailableError(RuntimeError):
    """The sandbox cannot be built (e.g. no `bwrap`); nothing was executed (fail closed)."""


@dataclass(frozen=True)
class ResourceLimits:
    """Per-command limits; each covers the command's whole process tree."""

    wall_timeout_s: float = 120.0
    cpu_seconds: int = 300  # aggregate CPU seconds over the process tree (and RLIMIT_CPU per process)
    memory_mb: int = 4096  # aggregate RSS (watchdog) / cgroup MemoryMax
    max_procs: int = 256  # RLIMIT_NPROC in the sandbox user namespace / cgroup TasksMax
    address_space_mb: int = 0  # RLIMIT_AS per process; 0 = max(2 * memory_mb, 2048)
    cpu_quota_percent: int = 200  # cgroup CPUQuota (cgroup mode only)
    max_file_mb: int = 1024  # RLIMIT_FSIZE
    tmp_size_mb: int = 512  # size of the /tmp tmpfs
    max_concurrent: int = 0  # concurrent sandboxes per slots directory; 0 = min(4, cpus // 4)
    max_output_chars: int = 60_000  # stdout cap (stderr gets half)

    def effective_address_space_mb(self) -> int:
        return self.address_space_mb or max(2 * self.memory_mb, 2048)

    def effective_max_concurrent(self) -> int:
        return self.max_concurrent or max(1, min(4, (os.cpu_count() or 4) // 4))

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "ResourceLimits":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in dict(raw or {}).items() if k in names})


EDITOR_SHELL_LIMITS = ResourceLimits(wall_timeout_s=300.0, cpu_seconds=900, memory_mb=4096, max_procs=512)


@dataclass(frozen=True)
class SandboxExecResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    wall_s: float
    timed_out: bool
    rss_exceeded: bool
    denied: bool
    deny_reason: str
    resource_enforcement_mode: str  # "systemd-cgroup" | "rlimit+watchdog"
    network_isolated: bool = True
    cpu_exceeded: bool = False
    limit_hit: str = ""  # "" | "wall" | "cpu" | "memory"
    cwd: str = ""
    sync_changes: tuple[str, ...] = ()
    sync_rejected: tuple[str, ...] = ()
    slot_wait_s: float = 0.0
    output_truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ── Host helpers: user bus, process tree, locks, no-follow file access ─────────────────────────


def user_bus_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """`XDG_RUNTIME_DIR` / `DBUS_SESSION_BUS_ADDRESS` for `systemd-run --user` (never for the sandbox)."""
    env = os.environ if environ is None else environ
    out: dict[str, str] = {}
    xdg = env.get("XDG_RUNTIME_DIR") or ""
    if not xdg and os.path.isdir(f"/run/user/{os.getuid()}"):
        xdg = f"/run/user/{os.getuid()}"
    if xdg:
        out["XDG_RUNTIME_DIR"] = xdg
    bus = env.get("DBUS_SESSION_BUS_ADDRESS") or ""
    if not bus and xdg and os.path.exists(os.path.join(xdg, "bus")):
        bus = f"unix:path={xdg}/bus"
    if bus:
        out["DBUS_SESSION_BUS_ADDRESS"] = bus
    return out


_SYSTEMD_PROBES: dict[tuple[str, tuple[tuple[str, str], ...]], bool] = {}
_SYSTEMD_LOCK = threading.Lock()
_SYSTEMD_RUN_ERRORS = (b"Failed to start transient scope unit", b"Failed to connect to bus", b"Failed to create bus connection")


def systemd_scope_available(systemd_run: str | None, bus_env: Mapping[str, str]) -> bool:
    """True iff a transient user scope with resource properties can be started (probe cached)."""
    if not systemd_run or "XDG_RUNTIME_DIR" not in bus_env:
        return False
    key = (systemd_run, tuple(sorted(bus_env.items())))
    with _SYSTEMD_LOCK:
        if key in _SYSTEMD_PROBES:
            return _SYSTEMD_PROBES[key]
    try:
        proc = subprocess.run(
            [systemd_run, "--user", "--scope", "--quiet", "--collect", "-p", "MemoryMax=64M", "-p", "TasksMax=16",
             "-p", "CPUQuota=100%", "--", "true"],
            env={"PATH": "/usr/bin:/bin", **bus_env},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        ok = proc.returncode == 0
    except Exception:
        ok = False
    with _SYSTEMD_LOCK:
        _SYSTEMD_PROBES[key] = ok
    return ok


_CLK_TCK = os.sysconf("SC_CLK_TCK")
_PAGE = os.sysconf("SC_PAGE_SIZE")


def _proc_table() -> dict[int, tuple[int, float, int]]:
    """pid -> (ppid, CPU seconds including reaped children, RSS bytes), from `/proc/<pid>/stat`."""
    out: dict[int, tuple[int, float, int]] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                raw = fh.read()
            f = raw[raw.rfind(b")") + 2 :].split()
            cpu = (int(f[11]) + int(f[12]) + int(f[13]) + int(f[14])) / _CLK_TCK
            out[int(name)] = (int(f[1]), cpu, int(f[21]) * _PAGE)
        except (OSError, IndexError, ValueError):
            continue
    return out


def _descendants(root_pid: int, table: Mapping[int, tuple[int, float, int]]) -> list[int]:
    """`root_pid` and every live descendant. With `--unshare-pid` orphans are reaped by the sandbox
    init, a descendant of `root_pid`, so `setsid()` or double forks cannot leave the tree."""
    children: dict[int, list[int]] = {}
    for pid, (ppid, _, _) in table.items():
        children.setdefault(ppid, []).append(pid)
    out: list[int] = []
    stack = [root_pid]
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if pid in table:
            out.append(pid)
        stack.extend(children.get(pid, ()))
    return out


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        pids = _descendants(proc.pid, _proc_table())
    except Exception:
        pids = []
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _try_lock(path: Path) -> int | None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def _acquire_any(paths: Sequence[Path], deadline: float) -> int | None:
    """Lock one of `paths` (flock; released if the holder dies), polling until `deadline`."""
    while True:
        for p in paths:
            fd = _try_lock(p)
            if fd is not None:
                return fd
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def _release(fd: int | None) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _private_dir(path: Path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise SandboxUnavailableError(f"sandbox state directory {path} is not a private directory")
    return path


def _default_base_dir() -> Path:
    return Path(tempfile.gettempdir()) / f"evoh-editor-{os.getuid()}"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _walk_nofollow(root: Path) -> Iterator[tuple[str, str, str, os.stat_result]]:
    """Yield `(rel, kind, path, lstat)` top-down; kind is dir | file | symlink | special. Never follows links."""
    stack: list[tuple[str, str]] = [("", str(root))]
    while stack:
        rel_dir, abs_dir = stack.pop()
        try:
            with os.scandir(abs_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[tuple[str, str]] = []
        for e in entries:
            rel = f"{rel_dir}{e.name}"
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                kind = "symlink"
            elif stat.S_ISDIR(st.st_mode):
                kind = "dir"
                subdirs.append((rel + "/", e.path))
            elif stat.S_ISREG(st.st_mode):
                kind = "file"
            else:
                kind = "special"
            yield rel, kind, e.path, st
        stack.extend(reversed(subdirs))


def _read_nofollow(path: str | Path, expected: os.stat_result | None, limit: int) -> bytes | None:
    """Read a regular file without following a final symlink; None if it changed, is not regular or exceeds `limit`."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if expected is not None and (st.st_ino, st.st_dev) != (expected.st_ino, expected.st_dev):
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _within(path: str, root_real: str) -> bool:
    real = os.path.realpath(path)
    return real == root_real or real.startswith(root_real + os.sep)


def _ensure_real_dirs(base: Path, parts: Sequence[str], *, create: bool) -> Path | None:
    """Walk `base/parts...` refusing symlinked or non-directory components; optionally create them."""
    cur = Path(base)
    for part in parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            if not create:
                return None
            os.mkdir(cur, 0o755)
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None
    return cur


def plain_subdir(base: Path, rel: str) -> Path | None:
    """`base/rel` if every component below `base` is a real directory (no symlink), else None."""
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts:
        return None
    return _ensure_real_dirs(Path(base), parts, create=False)


def _safe_write(host_root: Path, rel: str, data: bytes, mode: int) -> bool:
    parts = rel.split("/")
    parent = _ensure_real_dirs(host_root, parts[:-1], create=True)
    if parent is None:
        return False
    final = parent / parts[-1]
    try:
        if stat.S_ISDIR(os.lstat(final).st_mode):
            return False
    except FileNotFoundError:
        pass
    tmp = parent / f".evoh-sync-{uuid.uuid4().hex[:10]}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, final)  # rename never follows a symlink at `final`
    return True


def _host_digest(host_root: Path, rel: str) -> str | None:
    """sha256 of a host file (None if missing; "!" if not a plain regular file on a plain path)."""
    cur = Path(host_root)
    parts = rel.split("/")
    for part in parts[:-1]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return "!"
    final = cur / parts[-1]
    try:
        st = os.lstat(final)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return "!"
    data = _read_nofollow(final, st, MAX_SYNC_FILE_BYTES)
    return "!" if data is None else _sha256(data)


def _file_mode(st: os.stat_result) -> int:
    return 0o755 if st.st_mode & 0o111 else 0o644


def _snapshot_copy(src: Path, dst: Path) -> tuple[dict[str, str], set[str], list[str]]:
    """Stage in: copy regular files of `src` to `dst`. Returns ({rel: sha256}, dirs, skipped)."""
    snap: dict[str, str] = {}
    dirs: set[str] = set()
    skipped: list[str] = []
    dst.mkdir(parents=True, exist_ok=True)
    for rel, kind, path, st in _walk_nofollow(src):
        if kind == "dir":
            (dst / rel).mkdir(exist_ok=True)
            dirs.add(rel)
            continue
        if kind != "file":
            skipped.append(f"{rel} ({kind})")
            continue
        data = _read_nofollow(path, st, MAX_SYNC_FILE_BYTES)
        if data is None:
            skipped.append(f"{rel} (unreadable or over {MAX_SYNC_FILE_BYTES} bytes)")
            continue
        (dst / rel).write_bytes(data)
        os.chmod(dst / rel, _file_mode(st))
        snap[rel] = _sha256(data)
    return snap, dirs, skipped


def _sync_back(
    stage: Path, host: Path, snap: Mapping[str, str], snap_dirs: set[str], *, label: str
) -> tuple[list[str], list[str]]:
    """Stage out: apply the command's changes to `host` (regular files only; symlinks never reach the host)."""
    changes: list[str] = []
    rejected: list[str] = []
    present: set[str] = set()
    stage_dirs: set[str] = set()
    total = 0
    count = 0
    for rel, kind, path, st in _walk_nofollow(stage):
        shown = f"{label}/{rel}"
        if kind == "dir":
            stage_dirs.add(rel)
            if rel not in snap_dirs and _ensure_real_dirs(host, rel.split("/"), create=True) is None:
                rejected.append(f"{shown} (directory could not be created)")
            continue
        present.add(rel)
        if kind != "file":
            rejected.append(f"{shown} ({kind}; not synced)")
            continue
        count += 1
        if count > MAX_SYNC_FILES:
            rejected.append(f"{shown} (more than {MAX_SYNC_FILES} files; not synced)")
            continue
        data = _read_nofollow(path, st, MAX_SYNC_FILE_BYTES)
        if data is None:
            rejected.append(f"{shown} (over {MAX_SYNC_FILE_BYTES} bytes or unreadable; not synced)")
            continue
        total += len(data)
        if total > MAX_SYNC_TOTAL_BYTES:
            rejected.append(f"{shown} (total over {MAX_SYNC_TOTAL_BYTES} bytes; not synced)")
            continue
        digest = _sha256(data)
        if snap.get(rel) == digest:
            continue
        if _host_digest(host, rel) != snap.get(rel):
            rejected.append(f"{shown} (changed outside the shell during the command; shell version discarded)")
            continue
        if _safe_write(host, rel, data, _file_mode(st)):
            changes.append(f"{shown} ({'modified' if rel in snap else 'created'})")
        else:
            rejected.append(f"{shown} (unsafe destination; not synced)")
    for rel in sorted(set(snap) - present):
        cur = _host_digest(host, rel)
        if cur is None:
            continue
        if cur == snap[rel]:
            parent = _ensure_real_dirs(host, rel.split("/")[:-1], create=False)
            if parent is not None:
                os.unlink(parent / rel.split("/")[-1])
                changes.append(f"{label}/{rel} (deleted)")
        else:
            rejected.append(f"{label}/{rel} (changed outside the shell during the command; deletion skipped)")
    for rel in sorted(snap_dirs - stage_dirs, key=lambda r: -r.count("/")):
        d = _ensure_real_dirs(host, rel.rstrip("/").split("/"), create=False)
        if d is not None:
            try:
                os.rmdir(d)
            except OSError:
                pass
    return changes, rejected


def _bounded_text(path: Path, cap: int) -> tuple[str, bool]:
    """Whole file up to `cap` bytes, else head and tail (build output ends matter most)."""
    size = path.stat().st_size if path.exists() else 0
    if size == 0:
        return "", False
    with open(path, "rb") as fh:
        if size <= cap:
            return fh.read().decode("utf-8", errors="replace"), False
        head_n = cap // 4
        tail_n = cap - head_n
        head = fh.read(head_n)
        fh.seek(size - tail_n)
        tail = fh.read()
    return (
        f"{head.decode('utf-8', errors='replace')}\n...[{size - cap} bytes omitted]...\n"
        f"{tail.decode('utf-8', errors='replace')}",
        True,
    )


# ── The sandbox ───────────────────────────────────────────────────────────────────────────────


class EditorSandbox:
    """Hardened Bubblewrap shell (`evoh_shell`) with self-enforced permission checks (§2.5).

    `context_dir` is the sandbox root, mounted read-only at `mount_point`. Two layouts are recognized:
    an improver workspace (`<root>/context/harness`, `<root>/output`, as staged by `GatewayProposer`)
    and a flat editor context (`<root>/harness`, `<root>/output`, as built by
    `materialize_editor_context_views`). `state_dir` (outside the root) holds the private `scratch/`,
    the per-root lock and the writable Maven repository; by default a private temporary directory that
    is removed with the object. `slots_dir` holds the host-wide concurrency slots (default
    `$TMPDIR/evoh-editor-<uid>/slots`); sandboxes sharing it share `limits.max_concurrent`.
    """

    def __init__(
        self,
        *,
        context_dir: Path,
        java_home: Path | None = None,
        m2_repo: Path | None = None,
        openjml_home: Path | None = OPENJML_HOME,
        limits: ResourceLimits | None = None,
        prefer_cgroup: bool = True,
        mount_point: str = LEGACY_MOUNT,
        state_dir: Path | None = None,
        mvn_bin: Path | None = None,
        slots_dir: Path | None = None,
        maven_module: str | None = None,
        systemd_env: Mapping[str, str] | None = None,
        check_commands: Sequence[str] = (),
        probes_applicable: bool = True,
        program_socket: Path | None = None,
        program_rollout: str = "",
    ) -> None:
        self.root = Path(context_dir).resolve()
        if not self.root.is_dir():
            raise ValueError(f"sandbox root {self.root} is not a directory")
        self.context_dir = self.root
        if not re.fullmatch(r"/[A-Za-z0-9_-]+", mount_point) or mount_point in ("/usr", "/bin", "/lib", "/etc", "/proc", "/dev", "/tmp", "/opt"):
            raise ValueError(f"bad sandbox mount point {mount_point!r}")
        self.mount_point = mount_point
        # `run-program`'s kernel capability (`EditorProgramService`): bound into the sandbox only while it is a live socket.
        if program_socket is not None and not re.fullmatch(r"[0-9a-f]{16}", str(program_rollout)):
            raise ValueError("a program service socket needs its 16-hex rollout id")
        self.program_socket = Path(program_socket) if program_socket is not None else None
        self.program_rollout = str(program_rollout) if program_socket is not None else ""
        flat = (self.root / "harness").is_dir() or not (self.root / "context").is_dir()
        self.ctx_rel = "" if flat else "context"
        self.writable_rels: tuple[str, ...] = ("harness" if flat else "context/harness", "output")
        tc = None
        if java_home is None or m2_repo is None or mvn_bin is None:
            try:
                from .tasks import discover_java_toolchain

                tc = discover_java_toolchain()
            except Exception:
                tc = None
        self.java_home = Path(java_home) if java_home is not None else (tc.java_home if tc else None)
        self.m2_repo = Path(m2_repo) if m2_repo is not None else (tc.m2_repo if tc else None)
        self.mvn_bin = Path(mvn_bin) if mvn_bin is not None else (tc.mvn_bin if tc else None)
        self.openjml_home = Path(openjml_home) if (openjml_home and Path(openjml_home).is_dir()) else None
        self.limits = limits or ResourceLimits()
        self.maven_module = maven_module or ""
        self.check_commands = tuple(str(c) for c in check_commands)
        self.probes_applicable = bool(probes_applicable)
        base = _default_base_dir()
        self._owned_state: Path | None = None
        if state_dir is None:
            # Direct use without a configured state dir: a private one, removed with the sandbox object.
            self._owned_state = Path(tempfile.mkdtemp(prefix="evoh-ed-state-"))
            weakref.finalize(self, shutil.rmtree, str(self._owned_state), True)
        self.state_dir = Path(state_dir) if state_dir is not None else self._owned_state  # type: ignore[assignment]
        if self.state_dir.resolve() == self.root or self.root in self.state_dir.resolve().parents:
            raise ValueError("sandbox state_dir must be outside the sandbox root")
        self.slots_dir = Path(slots_dir) if slots_dir is not None else base / "slots"
        self.bus_env = dict(systemd_env) if systemd_env is not None else user_bus_env()
        self.systemd_run = shutil.which("systemd-run")
        self.use_cgroup = bool(prefer_cgroup) and systemd_scope_available(self.systemd_run, self.bus_env)
        self.enforcement_mode = "systemd-cgroup" if self.use_cgroup else "rlimit+watchdog"

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "EditorSandbox":
        """Build from the JSON config written by `EditorShellConfig.write_sandbox_config`."""

        def _p(key: str) -> Path | None:
            v = cfg.get(key)
            return Path(str(v)) if v else None

        root = _p("root")
        state = _p("state_dir")
        if root is None or state is None:
            raise ValueError("sandbox config needs `root` and `state_dir`")
        return cls(
            context_dir=root,
            state_dir=state,
            mount_point=str(cfg.get("mount_point") or SHELL_MOUNT),
            java_home=_p("java_home"),
            m2_repo=_p("m2_repo"),
            mvn_bin=_p("mvn_bin"),
            openjml_home=_p("openjml_home"),
            limits=ResourceLimits.from_mapping(cfg.get("limits")),
            prefer_cgroup=bool(cfg.get("prefer_cgroup", True)),
            slots_dir=_p("slots_dir"),
            maven_module=str(cfg.get("maven_module") or "") or None,
            check_commands=tuple(str(c) for c in cfg.get("check_commands") or ()),
            probes_applicable=bool(cfg.get("probes_applicable", True)),
            systemd_env=(
                {str(k): str(v) for k, v in dict(cfg["systemd_env"]).items()} if isinstance(cfg.get("systemd_env"), Mapping) else None
            ),
            **_program_service_kwargs(cfg.get("program_service")),
        )

    # ── permission checks ──

    def _check_command_permission(self, command: str) -> str | None:
        """Self-enforced `evoh_shell` permission check (does not rely on OpenCode tool permissions)."""
        if not isinstance(command, str) or not command.strip():
            return "empty command"
        if "\x00" in command:
            return "NUL byte in command"
        if len(command) > 64_000:
            return "command longer than 64000 characters"
        m = _FORBIDDEN_CMD_RE.search(command)
        if m:
            return f"forbidden network/privilege command token {m.group(1)!r}"
        return None

    def _resolve_cwd(self, workdir_rel: str) -> tuple[str, str | None]:
        """Map a root-relative working directory into the sandbox, refusing anything that escapes it."""
        raw = str(workdir_rel or "").strip()
        if "\x00" in raw:
            return "", "working directory contains a NUL byte"
        if raw.startswith("/") or raw.startswith("~"):
            return "", f"working directory {raw!r} must be relative to the sandbox root"
        parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
        if ".." in parts:
            return "", f"working directory {raw!r} escapes the sandbox root"
        if parts and parts[0] == "scratch":
            host_base, rest = self.state_dir / "scratch", parts[1:]
        else:
            host_base, rest = self.root, parts
        if rest and _ensure_real_dirs(host_base, rest, create=False) is None:
            return "", f"working directory {raw!r} does not exist (or is not a plain directory)"
        return "/".join([self.mount_point, *parts]), None

    def _result(self, command: str, *, exit_code: int, stderr: str, deny: str = "", cwd: str = "", wall: float = 0.0) -> SandboxExecResult:
        return SandboxExecResult(
            command=command,
            exit_code=exit_code,
            stdout="",
            stderr=stderr,
            wall_s=wall,
            timed_out=False,
            rss_exceeded=False,
            denied=bool(deny),
            deny_reason=deny,
            resource_enforcement_mode=self.enforcement_mode,
            cwd=cwd,
        )

    # ── execution ──

    def run(self, command: str, *, workdir_rel: str = "", timeout_s: float | None = None) -> SandboxExecResult:
        """Execute one command inside the Bubblewrap editor sandbox.

        Raises `SandboxUnavailableError` (nothing executed) when `bwrap` is missing.
        """
        deny = self._check_command_permission(command)
        cwd_in = ""
        if deny is None:
            cwd_in, deny = self._resolve_cwd(workdir_rel)
        if deny is not None:
            return self._result(command, exit_code=126, stderr=f"evoh_shell denied: {deny}", deny=deny, cwd=str(workdir_rel))
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise SandboxUnavailableError("bwrap binary required for EditorSandbox (fail closed: nothing was executed)")

        wall_cap = float(timeout_s if timeout_s is not None else self.limits.wall_timeout_s)
        t0 = time.monotonic()
        deadline = t0 + wall_cap
        _private_dir(self.state_dir)
        _private_dir(self.slots_dir)
        root_fd = _acquire_any([self.state_dir / "root.lock"], deadline)
        if root_fd is None:
            return self._result(command, exit_code=125, stderr="evoh_shell: another command is still running in this sandbox", cwd=cwd_in)
        slot_fd: int | None = None
        try:
            n = self.limits.effective_max_concurrent()
            slot_fd = _acquire_any([self.slots_dir / f"slot-{i}.lock" for i in range(n)], deadline)
            if slot_fd is None:
                return self._result(command, exit_code=125, stderr=f"evoh_shell: all {n} sandbox slots are busy", cwd=cwd_in)
            slot_wait = round(time.monotonic() - t0, 3)
            run_tmp = Path(tempfile.mkdtemp(prefix="run-", dir=self.state_dir))
            try:
                return self._run_locked(bwrap, command, cwd_in, wall_cap, run_tmp, slot_wait)
            finally:
                shutil.rmtree(run_tmp, ignore_errors=True)
        finally:
            _release(slot_fd)
            _release(root_fd)

    def _ensure_host_dir(self, rel: str) -> Path:
        d = _ensure_real_dirs(self.root, rel.split("/"), create=True)
        if d is None:
            raise SandboxUnavailableError(f"{rel}/ in the sandbox root is not a plain directory")
        return d

    def _ephemeral_targets(self, run_tmp: Path) -> list[tuple[str, Path]]:
        """Per-command empty `target/` directories for Maven projects in the read-only `source/` view."""
        src_rel = f"{self.ctx_rel}/source" if self.ctx_rel else "source"
        src = self.root / src_rel
        out: list[tuple[str, Path]] = []
        if _ensure_real_dirs(self.root, src_rel.split("/"), create=False) is None:
            return out
        for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
            depth = len(Path(dirpath).relative_to(src).parts)
            dirnames[:] = sorted(d for d in dirnames if d not in _SOURCE_SKIP and depth < 4 and not os.path.islink(os.path.join(dirpath, d)))
            if "pom.xml" not in filenames or not os.path.isfile(os.path.join(dirpath, "pom.xml")) or len(out) >= 64:
                continue
            tgt = Path(dirpath) / "target"
            try:
                st = os.lstat(tgt)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                    continue
            except FileNotFoundError:
                os.mkdir(tgt, 0o755)
            host_tmp = run_tmp / "targets" / str(len(out))
            host_tmp.mkdir(parents=True)
            out.append((f"{self.mount_point}/{tgt.relative_to(self.root).as_posix()}", host_tmp))
        return out

    def _live_program_socket(self) -> Path | None:
        """The program service socket when configured and live (a Unix socket owned by this user), else None."""
        if self.program_socket is None:
            return None
        try:
            st = os.lstat(self.program_socket)
        except OSError:
            return None
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            return None
        return self.program_socket

    def _write_etc(self, run_tmp: Path) -> Path:
        etc = run_tmp / "etc"
        etc.mkdir()
        uid, gid = os.getuid(), os.getgid()
        (etc / "passwd").write_text(f"editor:x:{uid}:{gid}:editor:/tmp/home:/bin/bash\n", encoding="utf-8")
        (etc / "group").write_text(f"editor:x:{gid}:\n", encoding="utf-8")
        (etc / "hosts").write_text("127.0.0.1 localhost evoh-editor\n::1 localhost\n", encoding="utf-8")
        (etc / "hostname").write_text("evoh-editor\n", encoding="utf-8")
        (etc / "nsswitch.conf").write_text("passwd: files\ngroup: files\nhosts: files\n", encoding="utf-8")
        return etc

    def _bwrap_argv(
        self,
        bwrap: str,
        command: str,
        cwd_in: str,
        *,
        stages: Sequence[tuple[str, Path]],
        targets: Sequence[tuple[str, Path]],
        etc_dir: Path,
        scratch: Path,
        m2_local: Path,
        started_dir: Path,
    ) -> list[str]:
        L = self.limits
        M = self.mount_point
        argv = [
            bwrap,
            "--die-with-parent",
            "--new-session",
            "--unshare-user",
            "--disable-userns",
            "--unshare-net",
            "--unshare-ipc",
            "--unshare-pid",
            "--unshare-uts",
            "--unshare-cgroup-try",
            "--hostname",
            "evoh-editor",
            "--clearenv",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--size",
            str(L.tmp_size_mb * 1024 * 1024),
            "--tmpfs",
            "/tmp",
            "--ro-bind",
            "/usr",
            "/usr",
        ]
        for top in ("/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32"):
            if os.path.islink(top):
                argv.extend(["--symlink", os.readlink(top), top])
            elif os.path.isdir(top):
                argv.extend(["--ro-bind", top, top])
        for etc in ("/etc/alternatives", "/etc/java-21-openjdk", "/etc/ssl/certs", "/etc/ld.so.cache", "/etc/localtime", "/etc/maven"):
            if os.path.exists(etc):
                argv.extend(["--ro-bind", etc, etc])
        for name in ("passwd", "group", "hosts", "hostname", "nsswitch.conf"):
            argv.extend(["--ro-bind", str(etc_dir / name), f"/etc/{name}"])
        if self.java_home is not None and self.java_home.is_dir():
            argv.extend(["--ro-bind", str(self.java_home), _JDK])
        if self.m2_repo is not None and self.m2_repo.is_dir():
            argv.extend(["--ro-bind", str(self.m2_repo), _M2_RO])
        mvn_inside = "mvn"
        mvn_dir = ""
        if self.mvn_bin is not None and self.mvn_bin.is_file():
            real = self.mvn_bin.resolve()
            home = real.parent.parent
            if str(home).startswith("/usr/"):
                mvn_dir = str(real.parent)
            else:
                argv.extend(["--ro-bind", str(home), "/opt/maven"])
                mvn_dir = "/opt/maven/bin"
            mvn_inside = f"{mvn_dir}/{real.name}"
        if self.openjml_home is not None:
            argv.extend(["--ro-bind", str(self.openjml_home), "/opt/openjml"])

        # The root is read-only; staged writable areas, scratch and Maven build dirs are mounted over it.
        argv.extend(["--ro-bind", str(self.root), M])
        for rel, stage in stages:
            argv.extend(["--bind", str(stage), f"{M}/{rel}"])
        argv.extend(["--bind", str(scratch), f"{M}/scratch"])
        for inside, host_tmp in targets:
            argv.extend(["--bind", str(host_tmp), inside])
        argv.extend(["--bind", str(m2_local), _M2_RW])
        argv.extend(["--bind", str(started_dir), "/run/evoh"])
        program_sock = self._live_program_socket()
        if program_sock is not None:
            # The one capability the sandbox gets beyond its files: this session's `run-program` service (no network).
            argv.extend(["--bind", str(program_sock), EDITOR_PROGRAM_SOCKET])
        argv.extend(["--chdir", cwd_in])

        ctx_in = f"{M}/{self.ctx_rel}" if self.ctx_rel else M
        path_parts = [f"{ctx_in}/bin", *([mvn_dir] if mvn_dir else []), f"{_JDK}/bin", "/usr/local/bin", "/usr/bin", "/bin"]
        env_map = {
            "HOME": "/tmp/home",
            "TMPDIR": "/tmp",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "JAVA_HOME": _JDK,
            "MAVEN_ARGS": (
                f"-B -ntp -o -Dmaven.repo.local={_M2_RW} -Dmaven.repo.local.tail={_M2_RO} "
                "-Dmaven.repo.local.tail.ignoreAvailability=true"
            ),
            "MAVEN_OPTS": f"-Xmx{min(2048, max(256, L.memory_mb // 2))}m -XX:+UseSerialGC",
            "MALLOC_ARENA_MAX": "2",
            "PATH": ":".join(path_parts),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "PYTHONNOUSERSITE": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "EVOH_SANDBOX": "editor-bwrap-v2",
            "EVOH_ROOT": M,
            "EVOH_CONTEXT": ctx_in,
            "EVOH_SCRATCH": f"{M}/scratch",
            "EVOH_OUTPUT": f"{M}/output",
            "EVOH_MVN": mvn_inside,
            "EVOH_M2_LOCAL": _M2_RW,
            "EVOH_M2_TAIL": _M2_RO if (self.m2_repo is not None and self.m2_repo.is_dir()) else "",
            "EVOH_MAVEN_MODULE": self.maven_module,
            "EVOH_CHECK_COMMANDS": json.dumps(list(self.check_commands)) if self.check_commands else "",
            "EVOH_PROBES": "1" if self.probes_applicable else "0",
        }
        if program_sock is not None:
            env_map["EVOH_PROGRAM_SOCK"] = EDITOR_PROGRAM_SOCKET
            env_map["EVOH_PROGRAM_ROLLOUT"] = self.program_rollout
        if self.openjml_home is not None:
            env_map["OPENJML_HOME"] = "/opt/openjml"
        for k, v in sorted(env_map.items()):
            argv.extend(["--setenv", k, v])

        as_kb = L.effective_address_space_mb() * 1024
        fsize = L.max_file_mb * 1024  # 1024-byte blocks
        prologue = (
            ": > /run/evoh/started\n"
            f"ulimit -c 0 && ulimit -t {int(L.cpu_seconds)} && ulimit -u {int(L.max_procs)} && "
            f"ulimit -v {int(as_kb)} && ulimit -f {int(fsize)} "
            "|| { echo 'evoh_shell: resource limits could not be applied; nothing was run' >&2; exit 125; }\n"
            'mkdir -p "$HOME"\n'
            'exec /bin/bash -c "$1"\n'
        )
        argv.extend(["--", "/bin/bash", "-c", prologue, "evoh-shell", command])
        return argv

    def _outer_argv(self, inner: list[str], *, cgroup: bool) -> tuple[list[str], dict[str, str]]:
        outer: list[str] = []
        setpriv = shutil.which("setpriv")
        if setpriv:
            outer.extend([setpriv, "--pdeathsig", "KILL", "--"])
        env = {"PATH": "/usr/bin:/bin"}
        if cgroup and self.systemd_run:
            L = self.limits
            outer.extend(
                [
                    self.systemd_run, "--user", "--scope", "--quiet", "--collect",
                    "-p", f"MemoryMax={int(L.memory_mb)}M",
                    "-p", "MemorySwapMax=0",
                    "-p", f"TasksMax={int(L.max_procs)}",
                    "-p", f"CPUQuota={int(L.cpu_quota_percent)}%",
                    "--",
                ]
            )
            env.update(self.bus_env)  # the user bus reaches systemd-run only; bwrap clears the sandbox env
        nice = shutil.which("nice")
        if nice:
            outer.extend([nice, "-n", "10"])
        return outer + inner, env

    def _run_locked(self, bwrap: str, command: str, cwd_in: str, wall_cap: float, run_tmp: Path, slot_wait: float) -> SandboxExecResult:
        L = self.limits
        scratch = _private_dir(self.state_dir / "scratch")
        m2_local = _private_dir(self.state_dir / "m2")
        self._ensure_host_dir("scratch")
        stage_info: list[tuple[str, Path, Path, dict[str, str], set[str]]] = []
        pre_rejected: list[str] = []
        for i, rel in enumerate(self.writable_rels):
            host = self._ensure_host_dir(rel)
            stage = run_tmp / "stage" / str(i)
            snap, dirs, skipped = _snapshot_copy(host, stage)
            pre_rejected.extend(f"{rel}/{s} (not staged)" for s in skipped)
            stage_info.append((rel, host, stage, snap, dirs))
        targets = self._ephemeral_targets(run_tmp)
        etc_dir = self._write_etc(run_tmp)
        started_dir = run_tmp / "started"
        started_dir.mkdir()
        inner = self._bwrap_argv(
            bwrap,
            command,
            cwd_in,
            stages=[(rel, stage) for rel, _, stage, _, _ in stage_info],
            targets=targets,
            etc_dir=etc_dir,
            scratch=scratch,
            m2_local=m2_local,
            started_dir=started_dir,
        )
        out_p, err_p = run_tmp / "stdout", run_tmp / "stderr"
        t0 = time.monotonic()
        mode = self.enforcement_mode
        limit_hit = ""
        timed_out = False
        returncode = -1
        for attempt in (1, 2):
            argv, env = self._outer_argv(inner, cgroup=self.use_cgroup)
            state = {"limit": ""}
            with open(out_p, "wb") as out_fh, open(err_p, "wb") as err_fh:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=out_fh,
                    stderr=err_fh,
                    env=env,
                    start_new_session=True,
                    close_fds=True,
                )
            stop = threading.Event()

            def _watch(proc: subprocess.Popen[bytes] = proc, state: dict[str, str] = state) -> None:
                while not stop.wait(0.2):
                    if proc.poll() is not None:
                        return
                    table = _proc_table()
                    pids = _descendants(proc.pid, table)
                    rss = sum(table[p][2] for p in pids)
                    cpu = sum(table[p][1] for p in pids)
                    if rss > L.memory_mb * 1024 * 1024:
                        state["limit"] = "memory"
                    elif cpu > L.cpu_seconds:
                        state["limit"] = "cpu"
                    if state["limit"]:
                        _kill_tree(proc)
                        return

            watcher = threading.Thread(target=_watch, daemon=True)
            watcher.start()
            try:
                proc.wait(timeout=wall_cap)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            finally:
                stop.set()
                watcher.join(timeout=2.0)
            returncode = proc.returncode if proc.returncode is not None else -1
            limit_hit = "wall" if timed_out else state["limit"]
            if (
                attempt == 1
                and self.use_cgroup
                and returncode != 0
                and not limit_hit
                and not (started_dir / "started").exists()
                and err_p.read_bytes()[:512].lstrip().startswith(_SYSTEMD_RUN_ERRORS)
            ):
                # The user manager refused the scope before the sandbox started: fall back to rlimits.
                self.use_cgroup = False
                self.enforcement_mode = mode = "rlimit+watchdog"
                continue
            break

        changes: list[str] = []
        rejected = list(pre_rejected)
        for rel, host, stage, snap, dirs in stage_info:
            c, r = _sync_back(stage, host, snap, dirs, label=rel)
            changes.extend(c)
            rejected.extend(r)
        stdout, t_out = _bounded_text(out_p, L.max_output_chars)
        stderr, t_err = _bounded_text(err_p, max(1000, L.max_output_chars // 2))
        if limit_hit:
            what = {"wall": f"wall timeout {wall_cap:g}s", "cpu": f"CPU limit {L.cpu_seconds}s", "memory": f"memory limit {L.memory_mb} MB"}[limit_hit]
            stderr += f"\nevoh_shell: killed: {what} exceeded (whole process tree)"
        if rejected:
            stderr += "\nevoh_shell: not synced back: " + "; ".join(rejected[:20])
        return SandboxExecResult(
            command=command,
            exit_code=returncode,
            stdout=stdout,
            stderr=stderr.lstrip("\n"),
            wall_s=round(time.monotonic() - t0, 3),
            timed_out=timed_out,
            rss_exceeded=limit_hit == "memory",
            denied=False,
            deny_reason="",
            resource_enforcement_mode=mode,
            cpu_exceeded=limit_hit == "cpu",
            limit_hit=limit_hit,
            cwd=cwd_in,
            sync_changes=tuple(changes),
            sync_rejected=tuple(rejected),
            slot_wait_s=slot_wait,
            output_truncated=t_out or t_err,
        )


# ── Shell configuration for improver sessions (GatewayProposer) ────────────────────────────────


@dataclass(frozen=True)
class EditorShellConfig:
    """Opt-in `evoh_shell` for improver editor sessions (§2.5; Tier C "Editor sandbox shell").

    With `enabled=True`, `GatewayProposer` starts each authoring session's private OpenCode service
    with the evoh plugin's `editorShell` option pointing at that session's staged workspace; the
    built-in `shell` stays denied. Toolchain paths default to `discover_java_toolchain()`.
    `maven_module` becomes the default `-pl` module of `run-tests`/`run-probes`. For tasks without a Maven build
    (command, VEK, frontier tasks) `check_commands` are the task's public checks, which `run-tests` runs instead of
    Maven, and `probes_applicable=False` makes `run-probes` report that probes do not apply.
    """

    enabled: bool = False
    java_home: Path | None = None
    m2_repo: Path | None = None
    mvn_bin: Path | None = None
    openjml_home: Path | None = OPENJML_HOME
    limits: ResourceLimits = EDITOR_SHELL_LIMITS
    prefer_cgroup: bool = True
    python: Path | None = None  # interpreter for the sandbox CLI; default: sys.executable
    package_root: Path = PACKAGE_ROOT
    maven_module: str | None = None
    max_output_chars: int = 30_000
    slots_dir: Path | None = None
    readonly_roles: bool = False  # also give the shell to selector/reflector/reader sessions
    check_commands: tuple[str, ...] = ()  # the task's public checks (non-Maven tasks): `run-tests` runs these
    probes_applicable: bool = True  # False: candidate-independent probes do not exist for the task kind
    # Program authoring (decision H, option 2): authoring sessions get `context/templates/program/` and a kernel
    # `run-program` service (`EditorProgramService`) with at most `program_subcall_cap` sub-calls per session. Off: the
    # helper runs programs offline (no sub-calls), as before; the faithful arm keeps it off.
    program_authoring: bool = False
    program_subcall_cap: int = EDITOR_PROGRAM_SUBCALL_CAP
    program_cap_usd: float = EDITOR_PROGRAM_CAP_USD

    def sandbox_config(self, *, root: Path, state_dir: Path, program_service: "EditorProgramService | None" = None) -> dict[str, Any]:
        java_home, m2_repo, mvn_bin = self.java_home, self.m2_repo, self.mvn_bin
        if java_home is None or m2_repo is None or mvn_bin is None:
            from .tasks import discover_java_toolchain

            tc = discover_java_toolchain()
            java_home = java_home or tc.java_home
            m2_repo = m2_repo or tc.m2_repo
            mvn_bin = mvn_bin or tc.mvn_bin
        oj = self.openjml_home if (self.openjml_home is not None and Path(self.openjml_home).is_dir()) else None
        return {
            "version": 1,
            "root": str(Path(root).resolve()),
            "state_dir": str(Path(state_dir).resolve()),
            "mount_point": SHELL_MOUNT,
            "java_home": str(java_home),
            "m2_repo": str(m2_repo),
            "mvn_bin": str(mvn_bin),
            "openjml_home": str(oj) if oj is not None else None,
            "limits": asdict(self.limits),
            "prefer_cgroup": self.prefer_cgroup,
            "slots_dir": str(self.slots_dir) if self.slots_dir is not None else None,
            "systemd_env": user_bus_env(),
            "maven_module": self.maven_module,
            "max_output_chars": self.max_output_chars,
            # Tasks without a Maven build only (Maven sandbox configs stay as they were).
            **({"check_commands": list(self.check_commands)} if self.check_commands else {}),
            **({"probes_applicable": False} if not self.probes_applicable else {}),
            # Authoring sessions with a running program service only (other configs stay as they were).
            **({"program_service": program_service.sandbox_capability()} if program_service is not None else {}),
        }

    def write_sandbox_config(self, path: Path, *, root: Path, state_dir: Path,
                             program_service: "EditorProgramService | None" = None) -> Path:
        """Write the CLI config OUTSIDE the sandbox root (the editor must not be able to change it)."""
        path = Path(path).resolve()
        root_r = Path(root).resolve()
        if path == root_r or root_r in path.parents:
            raise ValueError("the editor shell config must live outside the sandbox root")
        path.parent.mkdir(parents=True, exist_ok=True)
        cfg = self.sandbox_config(root=root, state_dir=state_dir, program_service=program_service)
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return path

    def plugin_options(self, *, root: Path, config_path: Path, program_service: bool = False) -> dict[str, Any]:
        """`plugin_options_extra` for `OpenCodeGatewayService` (registers the `evoh_shell` tool). `program_service`: the
        session has a running `run-program` service, so the tool describes `run-program` as running through the kernel
        (without it the description is the offline one, unchanged)."""
        return {
            "editorShell": {
                "contextDir": str(Path(root).resolve()),
                "configPath": str(Path(config_path).resolve()),
                "python": str(self.python or sys.executable),
                "packageRoot": str(Path(self.package_root).resolve()),
                "timeoutMs": int((2 * self.limits.wall_timeout_s + 60) * 1000),
                "maxOutputChars": int(self.max_output_chars),
                **({"programService": True} if program_service else {}),
            }
        }

    def prepare_workspace(self, root: Path, *, authoring: bool = True) -> None:
        """Install `context/bin/` helpers, the `scratch/` mount point and read-only view modes; for an authoring
        session with `program_authoring`, also the program template (`context/templates/program/`)."""
        root = Path(root)
        ctx = root / "context"
        ctx.mkdir(exist_ok=True)
        install_editor_bin(ctx)
        if self.program_authoring and authoring:
            install_program_template(ctx)
        (root / "scratch").mkdir(exist_ok=True)
        (root / "output").mkdir(exist_ok=True)
        mark_views_read_only(ctx)

    def program_service(
        self,
        *,
        root: Path,
        state_dir: Path,
        ledger: Any,
        model: Any,
        task_id: str,
        label: str,
        round_index: int | None = None,
        replayed: bool = False,
        before_call: Callable[[str, str], None] | None = None,
    ) -> tuple["EditorProgramService | None", str]:
        """Start the `run-program` service of one authoring session (`(service, "")`), or `(None, reason)` when program
        authoring is off, no `program_sub` model is configured, or the stream ledger refuses the session's envelope."""
        if not self.program_authoring:
            return None, "program authoring is off"
        if model is None:
            return None, "no program_sub model"
        svc = EditorProgramService(
            harness_dir=Path(root) / "context" / "harness", sandbox_root=Path(root), scratch_dir=Path(state_dir) / "scratch",
            model=model, task_id=task_id, label=label, ledger=ledger, cap=self.program_subcall_cap,
            cap_usd=self.program_cap_usd, round_index=round_index, replayed=replayed, before_call=before_call,
        )
        try:
            svc.start()
        except Exception as exc:  # e.g. BudgetExceededError: the session runs programs offline
            svc.close()
            return None, f"{type(exc).__name__}: {exc}"[:300]
        return svc, ""


# ── Program authoring: the kernel side of `run-program` (decision H, option 2; §2.5) ─────────────────


def _program_service_kwargs(raw: Any) -> dict[str, Any]:
    """`EditorSandbox` keyword arguments from a sandbox config's `program_service` entry (absent: none)."""
    if not isinstance(raw, Mapping):
        return {}
    sock, rollout = raw.get("socket"), raw.get("rollout")
    if not sock or not isinstance(rollout, str):
        return {}
    return {"program_socket": Path(str(sock)), "program_rollout": rollout}


def install_program_template(context_dir: Path) -> Path:
    """Write the program template (`policies/templates/`) to `context/templates/` (a read-only view): the guide
    `README.md` and the valid example program `program/{PROGRAM.md,program.py}` to copy into `harness/programs/<name>/`."""
    ctx = Path(context_dir)
    top = _ensure_real_dirs(ctx, ["templates"], create=True)
    if top is None:
        raise ValueError(f"{context_dir}/templates is not a plain directory")
    dest = top / "program"
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)
    dest.mkdir()
    for src, out in ((PROGRAM_TEMPLATE_DIR.parent / "README.md", top / "README.md"),
                     *((PROGRAM_TEMPLATE_DIR / n, dest / n) for n in PROGRAM_TEMPLATE_FILES)):
        if out.is_symlink() or out.exists():
            out.unlink()
        out.write_bytes(src.read_bytes())
        os.chmod(out, 0o444)
    return dest


DispatchFn = Callable[[str, str, int, float], Mapping[str, Any]]


def gateway_subcall_dispatch(client: Any, *, model: Any, task_id: str, label: str, replayed: bool = False) -> DispatchFn:
    """A `program_sub` dispatcher over the session's gateway (`GatewayClient.generate_exact`).

    It uses its own client for the same server WITHOUT a ledger: the session's envelope already holds the budget, so
    no call is reserved twice. `(system, prompt, max_output_tokens, timeout_s) -> {"text", "cost", "tokens", "replayed"}`.
    """
    from .gateway import GatewayClient

    state: dict[str, Any] = {"key": None, "client": None}
    lock = threading.Lock()

    def dispatch(system: str, prompt: str, max_output_tokens: int, timeout_s: float) -> Mapping[str, Any]:
        with lock:
            key = (client.base_url, client.password, client.directory)  # a revived server gets a fresh client
            if state["key"] != key:
                state["client"] = GatewayClient(client.base_url, password=client.password, directory=client.directory)
                state["key"] = key
            sub = state["client"]
        res = sub.generate_exact(role="program_sub", model=model, system=[system], messages=[{"role": "user", "text": prompt}],
                                 options={"evohNoTools": True}, task_id=task_id, purpose=f"editor_program:{label}",
                                 max_output_tokens=int(max_output_tokens), replayed=replayed, timeout_s=float(timeout_s))
        return {"text": res.text, "cost": res.cost, "tokens": dict(res.tokens or {}), "replayed": res.replayed}

    return dispatch


class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class EditorProgramService:
    """The kernel side of `run-program` for ONE editor (authoring) session (decision H, option 2; §2.5).

    A Unix-socket HTTP endpoint (`POST /rollout/<rollout>/program_run`), bind-mounted into that session's editor sandbox
    as `EDITOR_PROGRAM_SOCKET`. For each request the kernel, outside the sandbox:

    1. takes `programs/<name>/{program.py,PROGRAM.md}` as the sandbox sees them (the helper sends both; without them
       the session's harness is read on the host without following links) and validates the whole D-6 contract
       (`validate_program_contract`; all errors are returned, nothing runs on an invalid one);
    2. copies the requested sandbox directory (`context/...` or `scratch/...`; no link followed, hidden-test and VCS
       directories skipped, size-capped) to a private temporary workspace;
    3. runs the program there exactly as the executor's `evoh_program` does: `programs.ProgramRuntime` (the Bubblewrap
       harness-cg worker, `llm_query` through the §2.5 broker), then the contract's kernel oracle; the reply carries the
       executor's view (`executor_view()`), the oracle's claims and reasons, the program's raw output, and the sub-call
       counts and kernel sub-call checks (runtime ground truth only).

    The socket is a capability for this session, one role and one model: requests must name the session's random
    rollout id; the socket lives in a private directory outside the sandbox root; runs are serialized (a concurrent
    request is refused with 429). Budget: `start()` reserves one sub-call envelope from the stream ledger (role
    `sidecar_envelope`, purpose `editor_program:<label>`, `cap_usd`): at most `cap` sub-calls for the session, all runs
    together (a session ledger refuses the next). Dispatch is serialized; before each one the stream's spend guard is
    consulted and the envelope must keep at least `EDITOR_PROGRAM_CALL_BOUND_USD` (the declared per-call bound) above the
    dollars already charged (known costs, and the bound for each failed or cost-less call). So the envelope's cap is
    never exceeded while every reply costs at most the bound; a reply reported above it is recorded
    (`bound_exceeded`) and stops the session's sub-calls. A call refused at admission still counts toward the session
    cap (the bridge reserves before it asks). `close()` settles the envelope from the calls' reported usage.
    Sub-calls dispatch through `bind_gateway`.
    """

    def __init__(
        self,
        *,
        harness_dir: Path,
        sandbox_root: Path,
        scratch_dir: Path,
        model: Any,
        task_id: str,
        label: str,
        ledger: Any = None,
        cap: int = EDITOR_PROGRAM_SUBCALL_CAP,
        cap_usd: float = EDITOR_PROGRAM_CAP_USD,
        round_index: int | None = None,
        replayed: bool = False,
        before_call: Callable[[str, str], None] | None = None,
        dispatch: DispatchFn | None = None,
    ) -> None:
        from .ledger import ObservableUnits, ReportedUsageLedger
        from .programs import LIMIT_BOUNDS, PROGRAM_SUB_MIN_OUTPUT_TOKENS

        if int(cap) < 0 or not (isinstance(cap_usd, (int, float)) and cap_usd >= 0):
            raise ValueError("the program sub-call cap and its dollar cap must be >= 0")
        self.harness_dir = Path(harness_dir)
        self.sandbox_root = Path(sandbox_root)
        self.scratch_dir = Path(scratch_dir)
        self.model = model
        self.task_id = str(task_id)
        self.label = str(label)
        self.ledger = ledger
        self.cap = int(cap)
        self.cap_usd = float(cap_usd)
        self.round_index = round_index
        self.replayed = bool(replayed)
        self.before_call = before_call
        self._dispatch = dispatch
        self.rollout = secrets.token_hex(8)
        self.per_call_tokens = max(int(LIMIT_BOUNDS["max_tokens_per_call"][1]), PROGRAM_SUB_MIN_OUTPUT_TOKENS)
        self.per_call_wall_s = float(LIMIT_BOUNDS["timeout_s"][1])
        self.units = ObservableUnits(requests=self.cap, max_output_tokens=max(1, self.cap * self.per_call_tokens),
                                     wall_seconds=max(1.0, self.cap * self.per_call_wall_s))
        # Session cap on sub-calls (requests), all runs together; settled per call with the provider's reported usage.
        self._session_ledger = ReportedUsageLedger(self.units)
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._dispatch_lock = threading.Lock()
        self._sock_dir: Path | None = None
        self.socket_path: Path | None = None
        self._server: _UnixHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.envelope_id: str | None = None
        self.settlement: dict[str, Any] | None = None
        self._closed = False
        self.calls = 0  # sub-calls dispatched to the model
        self.unknown_cost_calls = 0
        self.refused = 0  # refused before dispatch by this service (dollar cap, spend guard, no gateway)
        self.known_usd = 0.0
        self.charged_usd = 0.0  # known dollars plus the allowance of each call of unknown cost
        self.output_tokens = 0
        self.latency_s = 0.0
        self.bound_exceeded = 0  # replies whose reported cost exceeded EDITOR_PROGRAM_CALL_BOUND_USD
        self.runs: list[dict[str, Any]] = []
        self.rejected_requests: list[dict[str, Any]] = []

    # ── lifecycle ──

    def sandbox_capability(self) -> dict[str, Any]:
        """The sandbox config entry: the host socket and the session's rollout id (written outside the sandbox root)."""
        if self.socket_path is None:
            raise RuntimeError("the program service is not started")
        return {"socket": str(self.socket_path), "rollout": self.rollout}

    def start(self) -> "EditorProgramService":
        """Reserve the session's envelope from the stream ledger (may raise `BudgetExceededError`), then listen."""
        from .ledger import SIDECAR_ENVELOPE_ROLE

        if self.ledger is not None:
            res = self.ledger.reserve(self.units, role=SIDECAR_ENVELOPE_ROLE, purpose=f"editor_program:{self.label}",
                                      task_id=self.task_id, round_index=self.round_index, run_id=f"editor:{self.label}",
                                      replayed=self.replayed, cap_usd=self.cap_usd)
            self.envelope_id = res.reservation_id
            self.ledger.dispatch(res.reservation_id, model="editor-program-service", variant=None)
        self._sock_dir = Path(tempfile.mkdtemp(prefix="evoh-edprog-"))
        os.chmod(self._sock_dir, 0o700)
        self.socket_path = self._sock_dir / "program.sock"
        service = self

        class _Handler(BaseHTTPRequestHandler):
            def address_string(self) -> str:
                return "editor-sandbox"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                raw_len = self.headers.get("Content-Length")
                try:
                    length = int(raw_len) if raw_len is not None else -1
                except ValueError:
                    length = -1
                if length < 0 or length > EDITOR_PROGRAM_MAX_BODY_BYTES:
                    self.close_connection = True
                    service._reject(411 if raw_len is None else 413, "Content-Length missing or too large", self.path)
                    self._reply(411 if raw_len is None else 413, {"error": "Content-Length missing or too large"})
                    return
                raw = self.rfile.read(length)
                parts = [p for p in self.path.split("/") if p]
                if len(parts) != 3 or parts[0] != "rollout" or parts[2] != "program_run":
                    self._reply(404, {"error": f"unknown path {self.path[:100]}"})
                    return
                if not secrets.compare_digest(parts[1], service.rollout):
                    service._reject(403, "rollout mismatch", self.path)
                    self._reply(403, {"error": "this socket serves another session"})
                    return
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self._reply(400, {"error": f"bad json: {exc}"})
                    return
                if not isinstance(body, dict):
                    self._reply(400, {"error": "the body must be a JSON object"})
                    return
                code, reply = service.run_program(body)
                self._reply(code, reply)

            def _reply(self, status: int, payload: Mapping[str, Any]) -> None:
                data = json.dumps(payload, default=str).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = _UnixHTTPServer(str(self.socket_path), _Handler)
        os.chmod(self.socket_path, 0o600)
        self._thread = threading.Thread(target=self._server.serve_forever, name="evoh-editor-programs", daemon=True)
        self._thread.start()
        return self

    def bind_gateway(self, client: Any) -> None:
        """Dispatch sub-calls through the session's gateway (`gateway_subcall_dispatch`)."""
        self._dispatch = gateway_subcall_dispatch(client, model=self.model, task_id=self.task_id, label=self.label,
                                                  replayed=self.replayed)

    def close(self, *, audit_path: Path | None = None) -> dict[str, Any]:
        """Stop listening, settle the envelope from the calls' usage and return (and optionally write) the summary.
        Never raises."""
        from .ledger import BudgetExceededError, ObservableUnits, ReservationState

        with self._lock:
            already, self._closed = self._closed, True
        if not already:
            try:
                if self._server is not None:
                    self._server.shutdown()
                    self._server.server_close()
                if self._thread is not None:
                    self._thread.join(timeout=5.0)
            except Exception:  # noqa: BLE001 - closing is best-effort
                pass
            if self._sock_dir is not None:
                shutil.rmtree(self._sock_dir, ignore_errors=True)
            # A run still in flight (its sub-calls are refused from now on) finishes before the envelope is settled.
            in_flight_done = self._run_lock.acquire(timeout=60.0)
            if self.ledger is not None and self.envelope_id is not None:
                out: dict[str, Any] = {"reservation_id": self.envelope_id}
                if not in_flight_done:
                    out["note"] = "a run was still in flight after 60 s; its later usage is not in this settlement"
                with self._lock:
                    calls, tokens, latency = self.calls, self.output_tokens, self.latency_s
                    known, unknown = self.known_usd, self.unknown_cost_calls
                try:
                    self.ledger.finish(self.envelope_id, outcome=ReservationState.SETTLED,
                                       actual=ObservableUnits(requests=calls, max_output_tokens=min(tokens, self.units.max_output_tokens),
                                                              wall_seconds=round(latency, 3)),
                                       output_tokens=tokens, copilot_cost_usd=round(known, 6), unknown_cost_calls=unknown,
                                       latency_s=round(latency, 3))
                    out["state"] = "settled"
                except BudgetExceededError as exc:  # closed with `overrun=True`
                    out.update(state="settled", overrun=str(exc)[:300])
                except Exception as exc:  # noqa: BLE001 - stays open: the spend guard keeps charging its cap
                    out.update(state="open", settle_error=f"{type(exc).__name__}: {exc}"[:300])
                self.settlement = out
            if in_flight_done:
                self._run_lock.release()
        summary = self.summary()
        if audit_path is not None:
            try:
                Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
                Path(audit_path).write_text(json.dumps(summary, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
            except OSError:
                pass
        return summary

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "label": self.label, "task_id": self.task_id, "model": getattr(self.model, "canonical", str(self.model)),
                "sub_call_cap": self.cap, "cap_usd": self.cap_usd, "call_bound_usd": EDITOR_PROGRAM_CALL_BOUND_USD,
                "sub_calls": self.calls, "refused": self.refused, "bound_exceeded": self.bound_exceeded,
                "unknown_cost_calls": self.unknown_cost_calls, "known_usd": round(self.known_usd, 6),
                "charged_usd": round(self.charged_usd, 6), "output_tokens": self.output_tokens,
                "latency_s": round(self.latency_s, 3), "envelope_id": self.envelope_id, "settlement": self.settlement,
                "runs": [dict(r) for r in self.runs], "rejected_requests": [dict(r) for r in self.rejected_requests][:50],
            }

    def _reject(self, code: int, reason: str, path: str) -> None:
        with self._lock:
            if len(self.rejected_requests) < 200:
                self.rejected_requests.append({"code": code, "reason": reason, "path": path[:120]})

    # ── one run ──

    def _load_program(self, name: str, body: Mapping[str, Any] | None = None) -> tuple[Any, str]:
        """The program as the sandbox sees it: the two files the helper sent (`program_py`, `program_md`; the harness
        is synced back only when a command ends), else the session's harness on the host, read without following links."""
        from .programs import ProgramSpec

        sent = body or {}
        if isinstance(sent.get("program_py"), str) and isinstance(sent.get("program_md"), str):
            py, md = sent["program_py"], sent["program_md"]
            if max(len(py.encode("utf-8", "replace")), len(md.encode("utf-8", "replace"))) > MAX_HARVEST_FILE_BYTES:
                return None, f"programs/{name}/: a file is over {MAX_HARVEST_FILE_BYTES} bytes (the harvest would refuse it)"
            return ProgramSpec.from_texts(name, py, md, source="editor-sandbox"), ""
        pdir = plain_subdir(self.harness_dir, f"programs/{name}")
        texts: dict[str, str] = {}
        for fname in ("program.py", "PROGRAM.md"):
            p = (pdir / fname) if pdir is not None else None
            try:
                st = os.lstat(p) if p is not None else None
            except OSError:
                st = None
            data = _read_nofollow(p, st, MAX_HARVEST_FILE_BYTES) if (p is not None and st is not None and stat.S_ISREG(st.st_mode)) else None
            if data is None:
                progs = plain_subdir(self.harness_dir, "programs")
                avail = sorted(d.name for d in progs.iterdir() if d.is_dir() and not d.is_symlink()) if progs is not None else []
                return None, (f"no program {name!r} (programs/{name}/{fname} is missing, not a regular file or over "
                              f"{MAX_HARVEST_FILE_BYTES} bytes); programs in the harness: {', '.join(avail) or 'none'}")
            texts[fname] = data.decode("utf-8", errors="replace")
        return ProgramSpec.from_texts(name, texts["program.py"], texts["PROGRAM.md"], source="editor"), ""

    def _host_dir(self, rel: str) -> tuple[Path | None, str]:
        """The host directory of a sandbox-root-relative path (`scratch/...` is the session's scratch), never via a link."""
        raw = str(rel or "").replace("\\", "/")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or raw.startswith("/") or ".." in parts or "\x00" in raw:
            return None, f"dir {rel!r} must be a relative path inside the sandbox root"
        if parts[0] == "scratch":
            base, rest = self.scratch_dir, parts[1:]
        elif parts[0] == "output":
            return None, "dir must be under context/ (views, harness) or scratch/"
        else:
            base, rest = self.sandbox_root, parts
        d = plain_subdir(base, "/".join(rest)) if rest else (base if base.is_dir() and not base.is_symlink() else None)
        if d is None or not d.is_dir():
            return None, f"dir {rel!r} is not a plain directory in the sandbox"
        return d, ""

    def run_program(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Handle one `program_run` request: `{"name", "args", "dir", "locality"}` -> `(status, reply)`."""
        from .programs import LOCALITY_MODES, PROGRAM_NAME_RE, ProgramRuntime, validate_program_contract

        name = str(body.get("name") or "")
        args = body.get("args") if body.get("args") is not None else {}
        rel = str(body.get("dir") or "context/source")
        locality = str(body.get("locality") or "bounded")
        if not PROGRAM_NAME_RE.match(name):
            return 400, {"error": f"bad program name {name!r} (expected {PROGRAM_NAME_RE.pattern})"}
        if not isinstance(args, Mapping):
            return 400, {"error": "args must be a JSON object"}
        if locality not in LOCALITY_MODES:
            return 400, {"error": f"locality must be one of {list(LOCALITY_MODES)}"}
        if self._closed:
            return 503, {"error": "the program service of this session is closed"}
        if not self._run_lock.acquire(blocking=False):
            return 429, {"error": "another run-program is in progress in this session; run them one at a time"}
        try:
            spec, err = self._load_program(name, body)
            if spec is None:
                return 404, {"error": err}
            errs = validate_program_contract(spec)
            base: dict[str, Any] = {"program": name, "program_hash": spec.content_hash, "mode": "kernel"}
            if errs:
                self._record_run(base | {"ok": False, "ran": False, "contract_errors": len(errs)})
                return 200, base | {"ok": False, "ran": False, "contract_errors": errs[:40],
                                    "note": "the executor would never receive this program: harvest rejects it"}
            host, err = self._host_dir(rel)
            if host is None:
                return 400, base | {"error": err}
            with tempfile.TemporaryDirectory(prefix="evoh-edprog-ws-") as tmp:
                ws = Path(tmp) / "ws"
                skipped = copy_tree_nofollow(host, ws, skip_names=sorted(_PROGRAM_COPY_SKIP),
                                             max_file_bytes=EDITOR_PROGRAM_MAX_WORKSPACE_FILE_BYTES,
                                             max_total_bytes=EDITOR_PROGRAM_MAX_WORKSPACE_BYTES)
                res = ProgramRuntime().execute(spec, args=dict(args), workspace_root=ws, bridge=self._run_bridge(spec),
                                               rollout_id=f"edprog-{self.rollout[:8]}-{len(self.runs) + 1}", locality=locality)
            checks = [c for c in res.subcall_checks if isinstance(c, Mapping)]
            linked = [c for c in checks if c.get("linked")]
            reasons = [{"pointer": str(d.get("pointer") or d.get("entry")), "reason": str(d.get("reason") or "not verified")}
                       for d in res.oracle_details if isinstance(d, Mapping) and not d.get("ok")][:20]
            reply = base | {
                "ok": res.ok, "ran": True, "accepted": res.accepted, "abstained": res.abstained,
                "oracle_rejected": res.oracle_rejected, "error": res.error,
                "oracle": {"kind": res.oracle_kind, "verified": res.oracle_verified, "claims": dict(res.oracle_claims),
                           "verified_pointers": list(res.verified_pointers)[:40], "invalid_pointers": list(res.invalid_pointers)[:40],
                           "rejected": reasons},
                # What `evoh_program` would return to the executor for this call; the raw output only when it is withheld.
                "executor_view": res.executor_view(),
                **({} if res.accepted else {"output": res.output}),
                "sub_calls": {"used": res.sub_calls_used, **{k: int(v) for k, v in dict(res.subcall_counts).items()}},
                # Kernel checks of the sub-call answers (runtime ground truth from the workspace, never hidden labels;
                # a semantic check has no run-time label and is only counted).
                "subcall_checks": {"linked": len(linked), "correct": sum(1 for c in linked if c.get("oracle_passed") is True),
                                   "incorrect": sum(1 for c in linked if c.get("oracle_passed") is False),
                                   "unscored": sum(1 for c in linked if c.get("oracle_passed") is None),
                                   "semantic_unlabelled": sum(1 for c in linked if c.get("semantic")),
                                   "unlinked": len(checks) - len(linked)},
                "limit_violations": list(res.limit_violations), "locality": res.locality, "wall_s": res.wall_s,
                "workspace": {"dir": rel, "not_copied": [r.label() for r in skipped][:10],
                              "java_files": (res.sources or {}).get("files"), "index_files": (res.sources or {}).get("index_files")},
            }
            self._record_run({k: reply[k] for k in ("program", "program_hash", "ok", "accepted", "abstained", "oracle_rejected")}
                             | {"ran": True, "sub_calls": reply["sub_calls"], "subcall_checks": reply["subcall_checks"]})
            reply["session"] = self._session_view()
            if len(json.dumps(reply, default=str)) > EDITOR_PROGRAM_MAX_REPLY_CHARS and "output" in reply:
                reply["output"] = {"truncated": True, "chars": len(json.dumps(res.output, default=str))}
            return 200, reply
        except Exception as exc:  # noqa: BLE001 - reported to the editor; the session goes on
            return 500, {"program": name, "mode": "kernel", "ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
        finally:
            self._run_lock.release()

    def _record_run(self, row: Mapping[str, Any]) -> None:
        with self._lock:
            if len(self.runs) < 200:
                self.runs.append({"at": time.time(), **dict(row)})

    def _session_view(self) -> dict[str, Any]:
        with self._lock:
            return {"sub_calls_used": self.calls, "sub_call_cap": self.cap, "refused": self.refused,
                    "charged_usd": round(self.charged_usd, 4), "cap_usd": self.cap_usd}

    def _run_bridge(self, spec: Any) -> Any:
        """The per-run bridge: the program's own limits, the session ledger (the session cap) and this service's
        admission and dispatch (`_subcall`), as the sidecar builds one per `evoh_program` call."""
        from .programs import CHARS_PER_TOKEN, program_provider_output_limit
        from .rlm_runtime import GatewaySubCallBridge

        lim = spec.limits
        provider_limit = program_provider_output_limit(lim)
        system_prompt = (spec.contract.sub_call_contract.strip() if spec.contract else "") or "C11 program sub-call."
        timeout_s = min(EDITOR_PROGRAM_CALL_WALL_S, max(5.0, float(lim.timeout_s)))
        answer_chars = int(lim.max_tokens_per_call) * CHARS_PER_TOKEN

        def handler(prompt: str, role: str, model: Any) -> str:
            return self._subcall(prompt, system=system_prompt, provider_limit=provider_limit, timeout_s=timeout_s)[:answer_chars]

        return GatewaySubCallBridge(ledger=self._session_ledger, model=self.model, role="program_sub", task_id=self.task_id,
                                    max_sub_calls=lim.max_sub_calls, max_output_tokens_per_call=provider_limit,
                                    per_call_timeout_s=float(lim.timeout_s), custom_handler=handler,
                                    system_prompt=system_prompt, replayed=self.replayed)

    def _subcall(self, prompt: str, *, system: str, provider_limit: int, timeout_s: float) -> str:
        """Admit one sub-call, dispatch it and settle its cost. One call at a time: admission requires the declared
        per-call bound to fit in what the envelope has left, so settling any reply within the bound cannot pass the cap."""
        from .programs import SUBCALL_REFUSED_MARK

        bound = EDITOR_PROGRAM_CALL_BOUND_USD
        with self._dispatch_lock:  # serialized: never two calls admitted against the same remaining dollars
            with self._lock:
                remaining = self.cap_usd - self.charged_usd
                refusal = ("the program service of this session is closed" if self._closed
                           else "no model gateway is bound to this session" if self._dispatch is None
                           else (f"an earlier reply cost more than the declared per-call bound ${bound:.2f}"
                                 if self.bound_exceeded
                                 else (f"the editor session's program sub-call envelope ${self.cap_usd:.2f} has "
                                       f"${max(0.0, remaining):.4f} left, less than the per-call bound ${bound:.2f}")
                                 if remaining + 1e-9 < bound else ""))
                if refusal:
                    self.refused += 1
                    raise RuntimeError(f"{SUBCALL_REFUSED_MARK}: {refusal}")
            if self.before_call is not None:
                try:
                    self.before_call("program_sub", f"editor_program:{self.label}")
                except Exception as exc:  # the spend guard (`SpendCapReached`) or a stop request: refused, never dispatched
                    with self._lock:
                        self.refused += 1
                    raise RuntimeError(f"{SUBCALL_REFUSED_MARK}: {type(exc).__name__}: {exc}") from None
            t0 = time.monotonic()
            dispatch = self._dispatch
            assert dispatch is not None
            try:
                res = dispatch(system, prompt, provider_limit, timeout_s)
            except BaseException:
                with self._lock:  # a failed or timed-out call may still have been billed: charged the bound
                    self.calls += 1
                    self.unknown_cost_calls += 1
                    self.charged_usd += bound
                    self.latency_s += time.monotonic() - t0
                raise
            cost = res.get("cost")
            known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(float(cost)) and cost >= 0
            tokens = res.get("tokens") if isinstance(res.get("tokens"), Mapping) else {}

            def num(v: Any) -> int:
                return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0

            used = min(provider_limit, num(tokens.get("output")) + num(tokens.get("reasoning")))
            with self._lock:  # settle the actual cost (the bound when none was reported)
                self.calls += 1
                self.output_tokens += used
                self.latency_s += time.monotonic() - t0
                if known:
                    self.known_usd += float(cost)
                    self.charged_usd += float(cost)
                    self.bound_exceeded += int(float(cost) > bound + 1e-9)
                else:
                    self.unknown_cost_calls += 1
                    self.charged_usd += bound
            self._session_ledger.report_usage(output_tokens=tokens.get("output"), reasoning_tokens=tokens.get("reasoning"),
                                              input_tokens=tokens.get("input"), cost_usd=float(cost) if known else None)
            return str(res.get("text") or "")


# ── Signal views & helpers (§2.5, Tier C) ───────────────────────────────────────────────────


_HELPERS_PY = r'''"""EvoH editor-sandbox helpers (`context/bin/`). They read views and write only to scratch/.

apply-candidate <label>     copy context/source/ to scratch/<label>/ and apply the candidate's patch
run-tests [--dir D] [...]   offline Maven test run with the executor's Maven arguments (the task's public check
                            commands instead, for tasks without a Maven build)
run-probes [--dir D]        compile and run the probe readings in context/probes/ against a copy (Maven tasks)
fitness                     print the read-only fitness views (context/fitness/)
lid                         print the read-only LID telemetry view (context/telemetry/lid.md)
run-program <name> [...]    run context/harness/programs/<name>/program.py through this session's program service
                            (kernel oracle, budgeted sub-calls) when it has one, else offline (no sub-calls)
"""
import argparse
import ast
import builtins
import inspect
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
CTX = Path(os.environ.get("EVOH_CONTEXT") or HERE.parent)
ROOT = Path(os.environ.get("EVOH_ROOT") or CTX)
SCRATCH = Path(os.environ.get("EVOH_SCRATCH") or (ROOT / "scratch"))
MVN = os.environ.get("EVOH_MVN") or "mvn"
M2_LOCAL = os.environ.get("EVOH_M2_LOCAL") or str(
    Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "evoh" / "m2")  # on disk, as core/paths.py
M2_TAIL = os.environ.get("EVOH_M2_TAIL") or ""
DEFAULT_MODULE = os.environ.get("EVOH_MAVEN_MODULE") or ""
CHECK_COMMANDS = json.loads(os.environ.get("EVOH_CHECK_COMMANDS") or "[]")
PROBES_APPLICABLE = os.environ.get("EVOH_PROBES", "1") != "0"
# This session's program service (authoring sessions): a Unix socket the kernel binds in, and the session's id.
PROGRAM_SOCK = os.environ.get("EVOH_PROGRAM_SOCK") or ""
PROGRAM_ROLLOUT = os.environ.get("EVOH_PROGRAM_ROLLOUT") or ""
# Mirrors core/signals.py MavenSettings (flags, skip flags, test-goal flags).
MAVEN_FLAGS = ["-B", "-ntp", "-o"]
SKIP_FLAGS = ["-Dspotless.check.skip=true", "-Dcheckstyle.skip=true", "-Drat.skip=true", "-Denforcer.skip=true"]
TEST_GOAL_FLAGS = ["-DskipITs=true", "-DfailIfNoTests=false", "-Dsurefire.failIfNoSpecifiedTests=false",
                   "-Dmaven.test.failure.ignore=true"]
SKIP_COPY = {".git", "target", "__pycache__", "node_modules", ".idea", ".opencode"}
ABSTAIN = @@ABSTAIN@@
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
PROGRAM_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
# Mirrors core/programs.py static validation.
FORBIDDEN_IMPORTS = {"subprocess", "socket", "urllib", "http", "ctypes", "shutil", "os"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
PROGRAM_MD_SECTIONS = ("applicability", "input schema", "bounded output", "correctness check", "abstention", "limits")
PATCH_SOURCES = ("pool/{label}/deliverable.patch", "pool/{label}/workspace.patch", "pool/{label}/produced.md",
                 "deliverables/{label}.md")


def fail(msg, code=2):
    print(f"error: {msg}", file=sys.stderr)
    return code


def show(p):
    p = Path(p)
    for base, prefix in ((SCRATCH, "scratch/"), (ROOT, "")):
        try:
            rel = p.relative_to(base).as_posix()
            return prefix + rel if rel != "." else (prefix.rstrip("/") or ".")
        except ValueError:
            continue
    return str(p)


def resolve_dir(arg, default):
    if not arg:
        return default
    p = Path(arg)
    if p.is_absolute():
        return p
    here = Path.cwd() / p
    return here if here.exists() else ROOT / p


def copy_tree(src, dst):
    """Copy regular files (never symlinks; no VCS/build dirs) with writable modes."""
    n = 0
    src = Path(src)
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_COPY and not os.path.islink(os.path.join(dirpath, d)))
        rel = os.path.relpath(dirpath, src)
        out = Path(dst) if rel == "." else Path(dst) / rel
        out.mkdir(parents=True, exist_ok=True)
        for name in sorted(filenames):
            sp = os.path.join(dirpath, name)
            if os.path.islink(sp) or not os.path.isfile(sp):
                continue
            shutil.copyfile(sp, out / name)
            os.chmod(out / name, 0o755 if os.stat(sp).st_mode & 0o111 else 0o644)
            n += 1
    return n


def maven_cmd(goals, *, module, test_classes=(), extra=()):
    cmd = [MVN, *MAVEN_FLAGS, f"-Dmaven.repo.local={M2_LOCAL}"]
    if M2_TAIL:
        cmd += [f"-Dmaven.repo.local.tail={M2_TAIL}", "-Dmaven.repo.local.tail.ignoreAvailability=true"]
    cmd += SKIP_FLAGS
    if module:
        cmd += ["-pl", module, "-am"]
    if "test" in goals:
        cmd += TEST_GOAL_FLAGS
        if test_classes:
            cmd.append("-Dtest=" + ",".join(test_classes))
            if not any("JavaTimeTest" in t for t in test_classes):
                cmd.append("-DskipJavaTimeTest=true")
    return cmd + list(extra) + list(goals)


def run_logged(cmd, cwd, tag, timeout=None):
    logs = SCRATCH / ".logs"
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"{tag}-{int(time.time() * 1000)}.log"
    env = dict(os.environ)
    env.pop("MAVEN_ARGS", None)
    with open(log, "w", encoding="utf-8", errors="replace") as fh:
        try:
            rc = subprocess.run(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=fh,
                                stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            rc = None
    return rc, log.read_text(encoding="utf-8", errors="replace"), log


def surefire_reports(d, since=0.0):
    found = []
    for dirpath, dirnames, filenames in os.walk(d, followlinks=False):
        dirnames[:] = [x for x in dirnames if x not in (".git", "node_modules", "src")]
        if os.path.basename(dirpath) != "surefire-reports":
            continue
        for f in filenames:
            p = os.path.join(dirpath, f)
            if f.startswith("TEST-") and f.endswith(".xml") and os.path.getmtime(p) >= since - 1:
                found.append(p)
    return sorted(found)


def summarize(paths):
    tot = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    failing = []
    for p in paths:
        try:
            root = ET.parse(p).getroot()
        except ET.ParseError:
            continue
        for s in ([root] if root.tag == "testsuite" else root.findall("testsuite")):
            for k in tot:
                tot[k] += int(float(s.get(k, 0) or 0))
            for tc in s.findall("testcase"):
                for kind in ("failure", "error"):
                    el = tc.find(kind)
                    if el is not None:
                        msg = (el.get("message") or el.get("type") or "").strip().splitlines()
                        failing.append(f"{tc.get('classname')}.{tc.get('name')}: {kind}: {msg[0][:200] if msg else ''}")
    return tot, failing


def extract_patch(text):
    m = re.search(r"```(?:diff|patch)?[ \t]*\n(.*?)```", text, re.S)
    if m and ("diff --git" in m.group(1) or "\n+++ " in m.group(1)):
        text = m.group(1)
    lines = text.splitlines(keepends=True)
    for i, ln in enumerate(lines):
        if ln.startswith("diff --git ") or (ln.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")):
            body = "".join(lines[i:])
            return body if body.endswith("\n") else body + "\n"
    return ""


def apply_candidate(argv):
    ap = argparse.ArgumentParser(prog="apply-candidate", description="Copy context/source/ to scratch/<label>/ and apply candidate <label>'s patch (from context/pool/<label>/ or context/deliverables/<label>.md).")
    ap.add_argument("label")
    ap.add_argument("--force", action="store_true", help="replace an existing scratch/<label>/")
    ap.add_argument("--patch", default="", help="explicit patch file instead of the candidate's")
    a = ap.parse_args(argv)
    if not LABEL_RE.match(a.label):
        return fail(f"bad label {a.label!r}")
    src = CTX / "source"
    if not src.is_dir():
        return fail("no context/source/ view in this context")
    cands = [resolve_dir(a.patch, None)] if a.patch else [CTX / t.format(label=a.label) for t in PATCH_SOURCES]
    patch, origin = "", None
    for c in cands:
        if c is not None and c.is_file():
            patch = extract_patch(c.read_text(encoding="utf-8", errors="replace"))
            if patch:
                origin = c
                break
    if not patch:
        looked = ", ".join(show(c) for c in cands if c is not None)
        return fail(f"no patch for {a.label!r} (looked in {looked}); the rollout may have produced no code change", 3)
    dest = SCRATCH / a.label
    if dest.exists():
        if not a.force:
            return fail(f"{show(dest)} exists; use --force to replace it")
        shutil.rmtree(dest)
    n = copy_tree(src, dest)
    pfile = SCRATCH / f".{a.label}.patch"
    pfile.write_text(patch, encoding="utf-8")
    # `git apply` outside any repository (discovery stops at scratch/): it acts like `patch` and
    # refuses absolute or `..` paths.
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(dest.parent), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    num = subprocess.run(["git", "apply", "--numstat", str(pfile)], cwd=dest, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    res = subprocess.run(["git", "apply", "--whitespace=nowarn", str(pfile)], cwd=dest, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if res.returncode != 0:
        print(res.stdout + res.stderr, file=sys.stderr)
        return fail(f"patch from {show(origin)} did not apply to a copy of context/source/", 1)
    print(f"applied {show(origin)} to {show(dest)} ({n} source files copied)")
    for line in num.stdout.splitlines()[:60]:
        parts = line.split("\t")
        if len(parts) == 3:
            print(f"  +{parts[0]} -{parts[1]}  {parts[2]}")
    print(f"next: run-tests --dir {show(dest)}")
    return 0


def run_tests(argv):
    ap = argparse.ArgumentParser(prog="run-tests", description="Offline Maven tests with the executor's Maven arguments (answer-free repository, read-only). Unknown arguments such as -Dtest=FooTest go to Maven.")
    ap.add_argument("--dir", default="", help="project directory (default: context/source; e.g. scratch/<label>)")
    ap.add_argument("--module", default=None, help="Maven module for -pl <module> -am ('.' = whole reactor; default: $EVOH_MAVEN_MODULE)")
    ap.add_argument("--goal", default="test", help="Maven goal(s), space-separated (default: test)")
    ap.add_argument("--tail", type=int, default=60, help="lines of Maven output shown on a build failure")
    a, extra = ap.parse_known_args(argv)
    d = resolve_dir(a.dir, CTX / "source")
    if CHECK_COMMANDS:
        return run_check_commands(d, a.tail)
    if not (d / "pom.xml").is_file():
        return fail(f"no pom.xml in {show(d)}")
    module = DEFAULT_MODULE if a.module is None else ("" if a.module in (".", "") else a.module)
    tests = [x.split("=", 1)[1] for x in extra if x.startswith("-Dtest=")]
    rest = [x for x in extra if not x.startswith("-Dtest=")]
    cmd = maven_cmd(a.goal.split(), module=module, test_classes=tests, extra=rest)
    start = time.time()
    rc, out, log = run_logged(cmd, d, "run-tests")
    tot, failing = summarize(surefire_reports(d, since=start))
    print(f"run-tests: {show(d)}  module: {module or '(reactor)'}  maven exit: {rc}  log: {show(log)}")
    if rc != 0:
        print("--- maven output (tail) ---")
        print("\n".join(out.splitlines()[-a.tail:]))
    print(f"tests: {tot['tests']}, failures: {tot['failures']}, errors: {tot['errors']}, skipped: {tot['skipped']}")
    for f in failing[:40]:
        print(f"FAILED {f}")
    if rc != 0:
        return 2
    return 1 if (tot["failures"] or tot["errors"]) else 0


def run_check_commands(d, tail):
    """The task's public checks (tasks without a Maven build), each in `d` with bash."""
    if not d.is_dir():
        return fail(f"no directory {show(d)}")
    failed = 0
    for i, cmd in enumerate(CHECK_COMMANDS, start=1):
        rc, out, log = run_logged(["/bin/bash", "-c", cmd], d, f"check{i}")
        status = "passed" if rc == 0 else ("timeout" if rc is None else f"failed (exit {rc})")
        print(f"check {i}: `{cmd}` in {show(d)}: {status}  log: {show(log)}")
        if rc != 0:
            failed += 1
            print("\n".join(out.splitlines()[-tail:]))
    print(f"checks: {len(CHECK_COMMANDS) - failed}/{len(CHECK_COMMANDS)} passed")
    return 1 if failed else 0


def _safe_rel(rel):
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts or str(rel).startswith("/"):
        return None
    return "/".join(parts)


def load_readings(module):
    pdir = CTX / "probes"
    readings, used = [], set()
    if not pdir.is_dir():
        return readings
    man = pdir / "probes.json"
    if man.is_file():
        try:
            data = json.loads(man.read_text(encoding="utf-8"))
        except ValueError:
            data = []
        for d in data if isinstance(data, list) else []:
            if not isinstance(d, dict) or not d.get("class") or not d.get("path"):
                continue
            src = next((c for c in (pdir / Path(str(d["path"])).name, pdir / str(d["path"])) if c.is_file()), None)
            if src is None:
                continue
            used.add(src.name)
            readings.append({"id": str(d.get("id") or Path(str(d["path"])).stem), "fqn": str(d["class"]), "rel_path": str(d["path"]),
                             "source": src.read_text(encoding="utf-8", errors="replace"), "description": str(d.get("reading") or "")})
    for jf in sorted(pdir.glob("*.json")):
        if jf.name == "probes.json":
            continue
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for r in (data.get("readings") or []) if isinstance(data, dict) else []:
            if isinstance(r, dict) and r.get("class_fqn") and r.get("rel_path") and r.get("source"):
                readings.append({"id": str(r.get("reading_id") or str(r["class_fqn"]).rsplit(".", 1)[-1]), "fqn": str(r["class_fqn"]),
                                 "rel_path": str(r["rel_path"]), "source": str(r["source"]), "description": str(r.get("description") or "")})
    for jv in sorted(pdir.glob("*.java")):
        if jv.name in used:
            continue
        text = jv.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.M)
        pkg = m.group(1) if m else ""
        base = f"{module}/src/test/java" if module else "src/test/java"
        rel = f"{base}/{pkg.replace('.', '/')}/{jv.name}" if pkg else f"{base}/{jv.name}"
        readings.append({"id": jv.stem, "fqn": f"{pkg}.{jv.stem}" if pkg else jv.stem, "rel_path": rel, "source": text, "description": ""})
    seen, out = set(), []
    for r in readings:
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
    return out


def _files(root):
    out = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_COPY]
        for f in filenames:
            p = os.path.join(dirpath, f)
            if os.path.isfile(p) and not os.path.islink(p):
                out.add(os.path.relpath(p, root).replace(os.sep, "/"))
    return out


def reset_tests(ws, pristine):
    """Test sources back to the start state: candidate-added tests removed, changed ones restored."""
    is_test = lambda rel: "/src/test/" in "/" + rel  # noqa: E731
    pr = {r for r in _files(pristine) if is_test(r)}
    for r in _files(ws):
        if is_test(r) and r not in pr:
            (Path(ws) / r).unlink()
    for r in pr:
        s, d = Path(pristine) / r, Path(ws) / r
        if not d.is_file() or d.read_bytes() != s.read_bytes():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(s, d)


def run_probes(argv):
    ap = argparse.ArgumentParser(prog="run-probes", description="Compile and run each probe reading in context/probes/ against a copy of a workspace (test sources reset to context/source/), one reading at a time.")
    ap.add_argument("--dir", default="", help="workspace to probe (default: context/source; e.g. scratch/<label>)")
    ap.add_argument("--module", default=None, help="Maven module (default: $EVOH_MAVEN_MODULE)")
    ap.add_argument("--reading", action="append", default=[], help="only this reading id (repeatable)")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--keep", action="store_true", help="keep scratch/.probes/<reading>/ copies")
    a = ap.parse_args(argv)
    if not PROBES_APPLICABLE:
        print("run-probes: not applicable to this task (candidate-independent probes exist for Java/Maven tasks only); "
              "use run-tests for the task's public checks")
        return 3
    module = DEFAULT_MODULE if a.module is None else ("" if a.module in (".", "") else a.module)
    readings = load_readings(module)
    if a.reading:
        readings = [r for r in readings if r["id"] in a.reading]
    if not readings:
        print("no probe readings in context/probes/ (expected probes.json + *.java, a ProbeSet *.json, or *.java)")
        return 3
    pristine = CTX / "source"
    base = resolve_dir(a.dir, pristine)
    if not base.is_dir():
        return fail(f"no workspace at {show(base)}")
    passed = 0
    for r in readings:
        rel = _safe_rel(r["rel_path"])
        rid = re.sub(r"[^A-Za-z0-9_.-]", "_", r["id"])[:60] or "reading"
        if rel is None:
            print(f"reading {r['id']} [{r['fqn']}]: ERROR - unsafe path {r['rel_path']!r}")
            continue
        ws = SCRATCH / ".probes" / rid
        shutil.rmtree(ws, ignore_errors=True)
        copy_tree(base, ws)
        if pristine.is_dir():
            reset_tests(ws, pristine)
        target = ws / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(r["source"], encoding="utf-8")
        start = time.time()
        rc, out, _log = run_logged(maven_cmd(["test"], module=module, test_classes=[r["fqn"]]), ws, f"probe-{rid}", timeout=a.timeout)
        tot, failing = summarize(surefire_reports(ws, since=start))
        if rc is None:
            status, detail = "TIMEOUT", f"no result within {a.timeout:g}s"
        elif "COMPILATION ERROR" in out and tot["tests"] == 0:
            errs = [ln for ln in out.splitlines() if ln.startswith("[ERROR]") and Path(rel).name in ln]
            status, detail = "COMPILE_ERROR", (errs[0][:300] if errs else "compilation failed")
        elif tot["tests"] == 0:
            status, detail = "ERROR", f"no test ran (maven exit {rc})"
        elif failing:
            status, detail = "FAIL", failing[0]
        else:
            status, detail = "PASS", f"{tot['tests']} test(s) passed"
            passed += 1
        desc = f" ({r['description'][:120]})" if r["description"] else ""
        print(f"reading {r['id']} [{r['fqn']}]{desc}: {status} - {detail}")
        if not a.keep:
            shutil.rmtree(ws, ignore_errors=True)
    print(f"probes: {passed}/{len(readings)} readings passed on {show(base)}")
    return 0


def _print_views(paths, empty_msg):
    if not paths:
        print(empty_msg)
        return 0
    for p in paths:
        text = p.read_text(encoding="utf-8", errors="replace")
        print(f"## {p.relative_to(CTX).as_posix()}")
        print(text[:20000] + ("\n...[truncated]" if len(text) > 20000 else ""))
    return 0


def fitness(argv):
    ap = argparse.ArgumentParser(prog="fitness", description="Print the read-only fitness views (context/fitness/).")
    ap.add_argument("name", nargs="?", default="", help="only views whose file name contains this")
    a = ap.parse_args(argv)
    d = CTX / "fitness"
    files = sorted((p for p in d.rglob("*") if p.is_file() and not p.is_symlink()), key=lambda p: (p.suffix != ".md", p.as_posix())) if d.is_dir() else []
    files = [p for p in files if a.name in p.name]
    return _print_views(files, "no fitness views in this context (context/fitness/ is empty)")


def lid(argv):
    ap = argparse.ArgumentParser(prog="lid", description="Print the read-only LID telemetry view (context/telemetry/lid.md).")
    ap.parse_args(argv)
    p = CTX / "telemetry" / "lid.md"
    return _print_views([p] if p.is_file() and not p.is_symlink() else [], "no LID telemetry view in this context (context/telemetry/lid.md)")


def static_errors(src, label):
    try:
        tree = ast.parse(src, filename=label)
    except SyntaxError as exc:
        return [f"{label}: syntax error: {exc}"]
    errs, has_run = [], False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "run":
            has_run = True
        elif isinstance(node, ast.Import):
            for al in node.names:
                if al.name.split(".")[0] in FORBIDDEN_IMPORTS:
                    errs.append(f"{label}: forbidden import {al.name.split('.')[0]!r}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in FORBIDDEN_IMPORTS:
            errs.append(f"{label}: forbidden import-from {node.module.split('.')[0]!r}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            errs.append(f"{label}: forbidden call {node.func.id!r}")
    if not has_run:
        errs.append(f"{label}: missing required `def run(args, context, llm_query)` entrypoint")
    return errs


def collect_java(base, max_files=80, max_chars=80000):
    files = {}
    for p in sorted(Path(base).rglob("*.java")):
        s = p.as_posix()
        if "/target/" in s or "/.git/" in s or p.is_symlink() or not p.is_file():
            continue
        files[p.relative_to(base).as_posix()] = p.read_text(encoding="utf-8", errors="replace")[:max_chars]
        if len(files) >= max_files:
            break
    return files


def check_pointers(ptrs, base):
    valid, invalid = [], []
    root = Path(base).resolve()
    for ptr in ptrs:
        m = re.match(r"^([^:]+):(\d+)$", str(ptr).strip())
        f = (root / m.group(1)).resolve() if m else None
        if f is None or (root not in f.parents) or not f.is_file():
            invalid.append(str(ptr))
            continue
        n = len(f.read_text(encoding="utf-8", errors="replace").splitlines())
        (valid if 1 <= int(m.group(2)) <= n else invalid).append(str(ptr))
    return valid, invalid


def sandbox_rel(p):
    """`p` relative to the sandbox root (`scratch/...` for the session's scratch), or None outside both."""
    p = Path(p).resolve()
    for base, prefix in ((SCRATCH, "scratch"), (ROOT, "")):
        try:
            rel = p.relative_to(Path(base).resolve()).as_posix()
        except ValueError:
            continue
        return "/".join(x for x in (prefix, rel) if x and x != ".")
    return None


def kernel_program_run(payload, timeout):
    """POST one run to this session's program service (the socket bound in by the kernel): (status, reply)."""
    import http.client
    import socket

    class Conn(http.client.HTTPConnection):
        def connect(self):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(self.timeout)
            s.connect(PROGRAM_SOCK)
            self.sock = s

    body = json.dumps(payload).encode("utf-8")
    conn = Conn("evoh-program", timeout=timeout)
    try:
        conn.request("POST", f"/rollout/{PROGRAM_ROLLOUT}/program_run", body=body,
                     headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", errors="replace")
    finally:
        conn.close()
    try:
        reply = json.loads(data) if data else {}
    except ValueError:
        reply = {"error": data[:500]}
    return resp.status, reply


def run_program(argv):
    ap = argparse.ArgumentParser(prog="run-program", description=(
        "Run context/harness/programs/<name>/program.py. With this session's program service (authoring sessions) the "
        "kernel runs it as the executor's evoh_program does: the D-6 contract validated, the sandboxed worker, budgeted "
        "llm_query sub-calls (a per-session cap) and the contract's kernel oracle; it prints what the executor would "
        "receive. Otherwise (or with --offline) it runs here, deterministically, and every llm_query returns an "
        "abstention marker."))
    ap.add_argument("name")
    ap.add_argument("--dir", default="", help="workspace the program reads (default: context/source; e.g. scratch/<label> after apply-candidate); `path` inputs are relative to it")
    ap.add_argument("--args", default="{}", help="program args as a JSON object")
    ap.add_argument("--offline", action="store_true", help="run here without sub-calls or the kernel oracle")
    ap.add_argument("--locality", default="bounded", choices=("bounded", "unbounded"), help="sub-call locality (kernel mode)")
    ap.add_argument("--timeout", type=int, default=60, help="offline mode: seconds (kernel mode: the contract's timeout_s)")
    ap.add_argument("--max-files", type=int, default=80, help="offline mode: Java files in context['files']")
    a = ap.parse_args(argv)
    if not PROGRAM_RE.match(a.name):
        return fail(f"bad program name {a.name!r}")
    try:
        args = json.loads(a.args)
    except ValueError as exc:
        return fail(f"--args is not JSON: {exc}")
    if not isinstance(args, dict):
        return fail("--args must be a JSON object")
    base = resolve_dir(a.dir, CTX / "source")
    if not a.offline and PROGRAM_SOCK and os.path.exists(PROGRAM_SOCK):
        rel = sandbox_rel(base)
        if rel is None or not base.is_dir():
            return fail(f"--dir {a.dir!r} must be a directory inside the sandbox root or scratch/")
        pdir = CTX / "harness" / "programs" / a.name
        texts = {}
        for fname, key in (("program.py", "program_py"), ("PROGRAM.md", "program_md")):
            p = pdir / fname
            if p.is_symlink() or not p.is_file():
                avail = sorted(d.name for d in pdir.parent.iterdir() if d.is_dir()) if pdir.parent.is_dir() else []
                return fail(f"no {fname} for program {a.name!r} under context/harness/programs/ (programs: {', '.join(avail) or 'none'})")
            texts[key] = p.read_text(encoding="utf-8", errors="replace")
        try:
            status, reply = kernel_program_run({"name": a.name, "args": args, "dir": rel, "locality": a.locality, **texts},
                                               timeout=900)
        except OSError as exc:
            return fail(f"the program service did not answer ({type(exc).__name__}: {exc}); rerun with --offline", 3)
        text = json.dumps(reply, indent=2, default=str)
        print(text if len(text) <= 20000 else text[:20000] + "\n...[truncated]")
        if status != 200:
            return 3 if status in (429, 503) else 2
        if reply.get("contract_errors"):
            return 2
        return 0 if reply.get("ok") and reply.get("accepted") else 1
    return run_program_offline(a, args, base)


def run_program_offline(a, args, base):
    progs = CTX / "harness" / "programs"
    py = progs / a.name / "program.py"
    if not py.is_file() or py.is_symlink():
        avail = sorted(p.name for p in progs.iterdir() if (p / "program.py").is_file()) if progs.is_dir() else []
        return fail(f"no program {a.name!r} under context/harness/programs/ (available: {', '.join(avail) or 'none'})")
    src = py.read_text(encoding="utf-8")
    label = f"programs/{a.name}/program.py"
    errs = static_errors(src, label)
    md = py.parent / "PROGRAM.md"
    md_low = md.read_text(encoding="utf-8", errors="replace").lower() if md.is_file() else ""
    warnings = [f"programs/{a.name}/PROGRAM.md missing section {s!r}" for s in PROGRAM_MD_SECTIONS if s not in md_low]
    if errs:
        print(json.dumps({"program": a.name, "mode": "offline", "ok": False, "ran": False, "errors": errs, "warnings": warnings}, indent=2))
        return 2
    files = collect_java(base, a.max_files) if base.is_dir() else {}
    calls = []

    def llm_query(prompt, *_a, **_k):
        calls.append(str(prompt)[:160])
        return ABSTAIN

    def llm_query_batched(prompts, *_a, **_k):
        return [llm_query(p) for p in prompts]

    context = {"args": dict(args), "files": files, "limits": {"max_sub_calls": 0, "max_output_chars": 4000, "timeout_s": a.timeout}}
    ns = {"__name__": f"evoh_program_{a.name}", "__builtins__": builtins, "llm_query": llm_query, "llm_query_batched": llm_query_batched}
    random.seed(0)

    def on_alarm(*_):
        raise TimeoutError(f"program exceeded {a.timeout}s")

    signal.signal(signal.SIGALRM, on_alarm)
    signal.alarm(max(1, a.timeout))
    t0 = time.monotonic()
    result, error = None, ""
    try:
        exec(compile(src, str(py), "exec"), ns)
        fn = ns.get("run")
        if not callable(fn):
            raise TypeError("program.py defines no callable run")
        nparams = len(inspect.signature(fn).parameters)
        result = fn(args, context, llm_query) if nparams >= 3 else fn(args, context)
    except Exception as exc:  # a program may raise anything; report it
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        signal.alarm(0)
    ptrs = [p for p in (result.get("pointers") or []) if isinstance(p, str)] if isinstance(result, dict) else []
    valid, invalid = check_pointers(ptrs, base) if base.is_dir() else ([], ptrs)
    note = "llm_query is disabled offline; every call returned the abstention marker"
    if not PROGRAM_SOCK:
        note += " (this session has no program service: the kernel oracle and sub-calls are unavailable)"
    out = {
        "program": a.name, "mode": "offline", "ok": not error, "ran": True, "error": error,
        "abstained": bool(result.get("abstained")) if isinstance(result, dict) else None,
        "sub_calls": {"attempted": len(calls), "answered": 0, "note": note},
        "pointers": {"valid": valid, "invalid": invalid}, "files_in_context": len(files),
        "wall_s": round(time.monotonic() - t0, 3), "warnings": warnings, "result": result,
    }
    text = json.dumps(out, indent=2, default=str)
    print(text if len(text) <= 20000 else text[:20000] + "\n...[truncated]")
    return 0 if not error else 1


COMMANDS = {"apply-candidate": apply_candidate, "run-tests": run_tests, "run-probes": run_probes,
            "fitness": fitness, "lid": lid, "run-program": run_program}


def main(name, argv):
    fn = COMMANDS.get(name)
    if fn is None:
        return fail(f"unknown helper {name!r}")
    return fn(list(argv))
'''

_HELPER_STUB = """#!/usr/bin/env python3
# EvoH editor helper `{name}` (read-only view; runs inside the editor sandbox). See README.md.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _evoh_helpers  # noqa: E402

sys.exit(_evoh_helpers.main({name!r}, sys.argv[1:]))
"""

_BIN_README = """# context/bin: editor helpers (read-only)

Run them through `evoh_shell`; they are on PATH inside the sandbox. They read the read-only views under
`context/` and write only to `scratch/`. `<command> --help` shows the options.

- `apply-candidate <label>`: copy `context/source/` to `scratch/<label>/` and apply candidate `<label>`'s
  patch (`context/pool/<label>/` or `context/deliverables/<label>.md`).
- `run-tests [--dir scratch/<label>] [--module M] [-Dtest=Class]`: offline Maven tests with the executor's
  Maven arguments; prints the Surefire summary (exit 0 pass, 1 test failures, 2 build failure). For a task without
  a Maven build it runs the task's public check commands instead (exit 0 all pass, 1 otherwise).
- `run-probes [--dir scratch/<label>]`: compile and run each probe reading in `context/probes/` against a
  copy (test sources reset to the start state); prints PASS/FAIL per reading.
- `fitness`, `lid`: print the fitness and LID telemetry views.
- `run-program <name> [--args JSON] [--dir D]`: run `context/harness/programs/<name>/program.py`. In an authoring
  session with a program service the kernel runs it as the executor's `evoh_program` does (contract validation, the
  sandboxed worker, budgeted `llm_query` sub-calls, the contract's kernel oracle) on a copy of `--dir` and prints what
  the executor would receive (exit 0 accepted, 1 rejected or failed, 2 invalid contract). Otherwise (or `--offline`)
  it runs here and `llm_query` returns an abstention marker instead of calling a model.
"""


def install_editor_bin(context_dir: Path) -> Path:
    """Write the `context/bin/` helpers (a read-only view of helper code; executed only in the sandbox)."""
    ctx = Path(context_dir)
    bin_dir = ctx / "bin"
    if bin_dir.is_symlink():
        raise ValueError(f"{bin_dir} is a symlink")
    if bin_dir.exists():
        shutil.rmtree(bin_dir)
    bin_dir.mkdir(parents=True)
    lib = bin_dir / "_evoh_helpers.py"
    lib.write_text(_HELPERS_PY.replace("@@ABSTAIN@@", repr(SUBCALL_ABSTAIN_MARKER)), encoding="utf-8")
    os.chmod(lib, 0o444)
    for name in HELPER_NAMES:
        p = bin_dir / name
        p.write_text(_HELPER_STUB.format(name=name), encoding="utf-8")
        os.chmod(p, 0o555)
    readme = bin_dir / "README.md"
    readme.write_text(_BIN_README, encoding="utf-8")
    os.chmod(readme, 0o444)
    return bin_dir


def mark_views_read_only(context_dir: Path) -> None:
    """chmod view files to read-only (0444, 0555 if executable); writable areas are left alone."""
    ctx = Path(context_dir)
    for rel, kind, path, st in _walk_nofollow(ctx):
        top = rel.split("/", 1)[0]
        if top in WRITABLE_TOP or kind != "file":
            continue
        os.chmod(path, 0o555 if st.st_mode & 0o111 else 0o444)


@dataclass(frozen=True)
class HarvestRejection:
    """One refused entry: `reason` is symlink | not_regular | hardlink | outside_root | oversize |
    total_cap | off_surface | not_utf8 | unreadable."""

    path: str
    reason: str

    def label(self) -> str:
        return self.path if self.reason == "off_surface" else f"{self.path} ({self.reason})"


def copy_tree_nofollow(
    src: Path,
    dst: Path,
    *,
    skip_names: Sequence[str] = (),
    max_file_bytes: int | None = None,
    max_total_bytes: int | None = None,
    reject_hardlinks: bool = False,
) -> list[HarvestRejection]:
    """Copy regular files and directories of `src` to `dst` without ever following a symlink.

    Symlinks, special files, hard-linked files (when `reject_hardlinks`), files resolving outside `src`
    and files over the caps are not copied and are returned as rejections.
    """
    src = Path(src)
    st0 = os.lstat(src)
    if stat.S_ISLNK(st0.st_mode) or not stat.S_ISDIR(st0.st_mode):
        raise ValueError(f"{src} is not a plain directory")
    dst = Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    root_real = os.path.realpath(src)
    skip = set(skip_names)
    rejected: list[HarvestRejection] = []
    skipped_dirs: list[str] = []
    total = 0
    file_cap = max_file_bytes if max_file_bytes is not None else 1 << 62
    for rel, kind, path, st in _walk_nofollow(src):
        if any(rel == d or rel.startswith(d + "/") for d in skipped_dirs):
            continue
        if rel.rsplit("/", 1)[-1] in skip:
            if kind == "dir":
                skipped_dirs.append(rel)
            continue
        if kind == "dir":
            (dst / rel).mkdir(exist_ok=True)
            continue
        if kind == "symlink":
            rejected.append(HarvestRejection(rel, "symlink"))
            continue
        if kind != "file":
            rejected.append(HarvestRejection(rel, "not_regular"))
            continue
        if reject_hardlinks and st.st_nlink > 1:
            rejected.append(HarvestRejection(rel, "hardlink"))
            continue
        if not _within(path, root_real):
            rejected.append(HarvestRejection(rel, "outside_root"))
            continue
        if st.st_size > file_cap:
            rejected.append(HarvestRejection(rel, "oversize"))
            continue
        if max_total_bytes is not None and total + st.st_size > max_total_bytes:
            rejected.append(HarvestRejection(rel, "total_cap"))
            continue
        data = _read_nofollow(path, st, file_cap)
        if data is None:
            rejected.append(HarvestRejection(rel, "unreadable"))
            continue
        total += len(data)
        out = dst / rel
        if out.is_symlink() or out.exists():
            out.unlink()
        out.write_bytes(data)
        os.chmod(out, _file_mode(st))
    return rejected


def safe_read_text(path: Path, *, max_bytes: int = MAX_ANSWER_BYTES) -> tuple[str, HarvestRejection | None]:
    """Read an editor-written file (e.g. `output/answer.md`) without following symlinks.

    Returns `("", rejection)` for a symlink, non-regular, hard-linked or oversized file, `("", None)`
    when it does not exist.
    """
    p = Path(path)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return "", None
    parent_real = os.path.realpath(p.parent)
    if stat.S_ISLNK(st.st_mode):
        return "", HarvestRejection(p.name, "symlink")
    if not stat.S_ISREG(st.st_mode):
        return "", HarvestRejection(p.name, "not_regular")
    if st.st_nlink > 1:
        return "", HarvestRejection(p.name, "hardlink")
    if not _within(str(p), parent_real):
        return "", HarvestRejection(p.name, "outside_root")
    if st.st_size > max_bytes:
        return "", HarvestRejection(p.name, "oversize")
    data = _read_nofollow(p, st, max_bytes)
    if data is None:
        return "", HarvestRejection(p.name, "unreadable")
    return data.decode("utf-8", errors="replace"), None


def _normalize_view_rel(rel: str) -> str:
    s = str(rel).replace("\\", "/")
    if not s or "\x00" in s or s.startswith("/") or s.startswith("~"):
        raise ValueError(f"view path {rel!r} must be a non-empty relative path")
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"view path {rel!r} escapes the context")
    if parts[0] in WRITABLE_TOP or parts[0] == "bin":
        raise ValueError(f"view path {rel!r} targets a writable or helper directory")
    return "/".join(parts)


def _write_view(ctx: Path, rel: str, value: Any) -> None:
    parts = rel.split("/")
    parent = _ensure_real_dirs(ctx, parts[:-1], create=True)
    if parent is None:
        raise ValueError(f"view path {rel!r} crosses a symlink or a file")
    target = parent / parts[-1]
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)
    if isinstance(value, Path):
        try:
            st = os.lstat(value)
        except FileNotFoundError as exc:
            raise ValueError(f"view source {value} does not exist") from exc
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"view source {value} is a symlink; views are copied without following symlinks")
        if stat.S_ISDIR(st.st_mode):
            copy_tree_nofollow(value, target)
            return
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"view source {value} is not a regular file")
        data = _read_nofollow(value, st, 1 << 34)
        if data is None:
            raise ValueError(f"view source {value} changed while it was copied")
        target.write_bytes(data)
    elif isinstance(value, bytes):
        target.write_bytes(value)
    elif isinstance(value, str):
        target.write_text(value, encoding="utf-8")
    else:
        target.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def materialize_editor_context_views(
    context_dir: Path,
    *,
    views: Mapping[str, str | bytes | Path | Any] | None = None,
    source_dir: Path | None = None,
    harness_tree: HT.Tree | None = None,
    surface: HT.SurfaceSpec = HT.EVOH_B_SURFACE,
    fitness_views: Mapping[str, Any] = (),  # type: ignore[assignment]
    probe_views: Mapping[str, Any] = (),  # type: ignore[assignment]
    test_views: Mapping[str, Any] = (),  # type: ignore[assignment]
    archive_views: Mapping[str, Any] = (),  # type: ignore[assignment]
    telemetry_views: Mapping[str, Any] = (),  # type: ignore[assignment]
    program_template: bool = False,
) -> Path:
    """Build a flat editor context: views (copies) of signals and a scratch copy of the source only.

    `views` maps a context-relative path (e.g. `fitness/summary.md`, `probes/EvohProbe1Test.java`) to
    text, bytes, any JSON value, or a `Path` copied without following symlinks (a symlinked source is
    refused). Paths are normalized; absolute paths, `..`, and the writable or helper directories
    (`harness/`, `output/`, `scratch/`, `bin/`) are refused. The `*_views` keywords are the older
    per-directory form. View files become read-only (0444); inside the sandbox the views are also
    mounted read-only. Authoritative data stays outside. `program_template` adds `templates/program/`.
    """
    ctx = Path(context_dir)
    if ctx.is_symlink():
        raise ValueError(f"{ctx} is a symlink")
    combined: dict[str, Any] = {}
    for sub, mapping in (
        ("fitness", fitness_views),
        ("probes", probe_views),
        ("tests", test_views),
        ("archive", archive_views),
        ("telemetry", telemetry_views),
    ):
        if isinstance(mapping, Mapping):
            for fname, val in mapping.items():
                combined[f"{sub}/{fname}"] = val
    combined.update(dict(views or {}))
    normalized = {_normalize_view_rel(rel): val for rel, val in combined.items()}  # validate before writing

    ctx.mkdir(parents=True, exist_ok=True)
    if harness_tree is not None:
        HT.write_tree(surface, harness_tree, ctx / "harness")
    else:
        (ctx / "harness").mkdir(exist_ok=True)
    (ctx / "output").mkdir(exist_ok=True)
    install_editor_bin(ctx)
    if program_template:
        install_program_template(ctx)

    if source_dir is not None:
        src = Path(source_dir)
        st = os.lstat(src)
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"source_dir {src} is a symlink; views are copied without following symlinks")
        if stat.S_ISDIR(st.st_mode):
            dst_src = ctx / "source"
            if dst_src.is_symlink():
                dst_src.unlink()
            elif dst_src.exists():
                shutil.rmtree(dst_src)
            copy_tree_nofollow(src, dst_src, skip_names=sorted(_SOURCE_SKIP))

    for sub in ("fitness", "probes", "tests", "archive", "telemetry"):
        (ctx / sub).mkdir(exist_ok=True)
    for rel, val in sorted(normalized.items()):
        _write_view(ctx, rel, val)
    mark_views_read_only(ctx)
    return ctx


@dataclass(frozen=True)
class HarvestResult:
    ok: bool
    tree: HT.Tree
    rejected_paths: tuple[str, ...]
    errors: tuple[str, ...]
    output_answer: str = ""
    rejections: tuple[HarvestRejection, ...] = ()


_UNSAFE_REASONS = frozenset({"symlink", "not_regular", "hardlink", "outside_root", "unreadable"})


def _scan_harness(hdir: Path, *, max_file_bytes: int, max_total_bytes: int) -> tuple[dict[str, bytes], list[HarvestRejection]]:
    files: dict[str, bytes] = {}
    rejected: list[HarvestRejection] = []
    root_real = os.path.realpath(hdir)
    total = 0
    skip_prefixes: list[str] = []
    for rel, kind, path, st in _walk_nofollow(hdir):
        if any(rel.startswith(p) for p in skip_prefixes):
            continue
        if kind == "dir":
            if rel.rsplit("/", 1)[-1] == "__pycache__":
                skip_prefixes.append(rel + "/")
            continue
        if kind == "symlink":
            rejected.append(HarvestRejection(rel, "symlink"))
            continue
        if kind != "file":
            rejected.append(HarvestRejection(rel, "not_regular"))
            continue
        if st.st_nlink > 1:
            rejected.append(HarvestRejection(rel, "hardlink"))
            continue
        if not _within(path, root_real):
            rejected.append(HarvestRejection(rel, "outside_root"))
            continue
        if st.st_size > max_file_bytes:
            rejected.append(HarvestRejection(rel, "oversize"))
            continue
        if total + st.st_size > max_total_bytes:
            rejected.append(HarvestRejection(rel, "total_cap"))
            continue
        data = _read_nofollow(path, st, max_file_bytes)
        if data is None:
            rejected.append(HarvestRejection(rel, "unreadable"))
            continue
        total += len(data)
        files[rel] = data
    return files, rejected


def harvest_and_revalidate(
    context_dir: Path,
    *,
    surface: HT.SurfaceSpec = HT.EVOH_B_SURFACE,
    allow_subagents: bool = True,
    output_dir: Path | None = None,
    max_file_bytes: int = MAX_HARVEST_FILE_BYTES,
    max_total_bytes: int = MAX_HARVEST_TOTAL_BYTES,
    max_answer_bytes: int = MAX_ANSWER_BYTES,
) -> HarvestResult:
    """Harvest ONLY `harness/` (and `output/answer.md`) and independently revalidate every artifact.

    `context_dir` is a flat editor context (`<ctx>/harness`) or an improver workspace
    (`<root>/context/harness`, `<root>/output`). Nothing is followed: symlinks, non-regular,
    hard-linked, escaping, oversized or non-UTF-8 files are refused, listed in `rejections` and make
    the harvest fail; their targets are never read.
    """
    from .h2_context import assert_tree_has_no_grader_verdicts

    ctx = Path(context_dir)
    hdir = ctx / "harness"
    if not os.path.lexists(hdir) and os.path.isdir(ctx / "context") and not os.path.islink(ctx / "context"):
        hdir = ctx / "context" / "harness"
    out_dir = Path(output_dir) if output_dir is not None else ctx / "output"
    errors: list[str] = []
    rejections: list[HarvestRejection] = []
    try:
        hst = os.lstat(hdir)
    except FileNotFoundError:
        return HarvestResult(False, {}, (), ("missing context/harness/",))
    if stat.S_ISLNK(hst.st_mode) or not stat.S_ISDIR(hst.st_mode):
        rej = HarvestRejection("harness", "symlink" if stat.S_ISLNK(hst.st_mode) else "not_regular")
        return HarvestResult(False, {}, (rej.label(),), ("context/harness/ is not a plain directory",), rejections=(rej,))

    files, rejections = _scan_harness(hdir, max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes)
    stubs = {rel for rel, _ in surface.stubs}
    tree: HT.Tree = {}
    for rel, data in sorted(files.items()):
        if rel in stubs:
            continue
        if not HT.is_allowed_path(surface, rel):
            rejections.append(HarvestRejection(rel, "off_surface"))
            continue
        try:
            tree[rel] = data.decode("utf-8")
        except UnicodeDecodeError:
            rejections.append(HarvestRejection(rel, "not_utf8"))

    unsafe = sorted(r.label() for r in rejections if r.reason in _UNSAFE_REASONS)
    if unsafe:
        errors.append(f"unsafe harness entries refused (never followed or read): {unsafe}")
    big = sorted(r.label() for r in rejections if r.reason in ("oversize", "total_cap", "not_utf8"))
    if big:
        errors.append(f"harness files refused: {big}")
    off = sorted(r.path for r in rejections if r.reason == "off_surface")
    if off:
        errors.append(f"off-surface paths rejected: {off}")
    try:
        # Validate standard C1-C7 + C8 prohibition + grader-leak check
        base_tree_only = {k: v for k, v in tree.items() if HT.is_allowed_path(HT.OPENCODE_V2_SURFACE, k)}
        if base_tree_only:
            HT.validate_tree(HT.OPENCODE_V2_SURFACE, base_tree_only, allow_subagents=allow_subagents)
        assert_tree_has_no_grader_verdicts(tree)
    except ValueError as exc:
        errors.append(str(exc))

    # Independently revalidate C9, C10, C11, C12 extensions if present
    for rel, body in sorted(tree.items()):
        if rel.startswith("policies/") and rel.endswith(".json"):
            try:
                parsed = json.loads(body)
                if not isinstance(parsed, dict):
                    errors.append(f"{rel} must be a JSON object")
            except json.JSONDecodeError as exc:
                errors.append(f"{rel} invalid JSON: {exc}")
        elif rel.startswith("programs/") and rel.endswith("/program.py"):
            from .programs import validate_program_source

            errors.extend(validate_program_source(body, rel))

    answer = ""
    if _ensure_real_dirs(out_dir.parent, [out_dir.name], create=False) is not None:
        answer, ans_rej = safe_read_text(out_dir / "answer.md", max_bytes=max_answer_bytes)
        if ans_rej is not None:
            rejections.append(HarvestRejection("output/answer.md", ans_rej.reason))
            errors.append(f"output/answer.md refused ({ans_rej.reason})")
    elif os.path.lexists(out_dir):
        rejections.append(HarvestRejection("output", "symlink" if os.path.islink(out_dir) else "not_regular"))
        errors.append("output/ is not a plain directory")
    return HarvestResult(
        ok=(not errors),
        tree=tree,
        rejected_paths=tuple(sorted(r.label() for r in rejections)),
        errors=tuple(errors),
        output_answer=answer,
        rejections=tuple(rejections),
    )


# ── CLI: `python -m core.editor_sandbox exec ...` (spawned by the plugin tool `evoh_shell`) ────


def _load_config(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("{"):
        data = json.loads(text)
    else:
        p = Path(raw)
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError("config must be a regular file")
        data = json.loads(p.read_text(encoding="utf-8"))
        root = Path(str(data.get("root") or "")).resolve()
        if root == p.resolve().parent or root in p.resolve().parents:
            raise ValueError("config file must live outside the sandbox root")
    if not isinstance(data, dict):
        raise ValueError("config must be a JSON object")
    return data


def _emit(obj: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.editor_sandbox", description="EvoH editor sandbox CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("exec", help="run one command in the editor sandbox; prints one JSON line")
    ex.add_argument("--config", required=True, help="sandbox config: JSON file (outside the root) or inline JSON")
    ex.add_argument("--root", default="", help="expected sandbox root (refused if it differs from the config)")
    ex.add_argument("--cwd", default="", help="working directory relative to the sandbox root")
    ex.add_argument("--timeout", type=float, default=None, help="wall timeout in seconds (capped by the config)")
    ex.add_argument("command", nargs=argparse.REMAINDER)
    ib = sub.add_parser("install-bin", help="write the context/bin helpers into a context directory")
    ib.add_argument("context_dir")
    a = ap.parse_args(argv)

    if a.cmd == "install-bin":
        print(install_editor_bin(Path(a.context_dir)))
        return 0

    parts = list(a.command)
    if parts and parts[0] == "--":
        parts = parts[1:]
    command = parts[0] if len(parts) == 1 else " ".join(parts)
    try:
        cfg = _load_config(a.config)
        if a.root and Path(a.root).resolve() != Path(str(cfg.get("root"))).resolve():
            raise ValueError("sandbox root mismatch between the tool and its config")
        sb = EditorSandbox.from_config(cfg)
        timeout = sb.limits.wall_timeout_s if a.timeout is None else max(1.0, min(float(a.timeout), sb.limits.wall_timeout_s))
        res = sb.run(command, workdir_rel=a.cwd, timeout_s=timeout)
    except SandboxUnavailableError as exc:
        _emit({"command": command, "exit_code": 125, "stdout": "", "stderr": f"evoh_shell: sandbox unavailable: {exc}",
               "denied": True, "deny_reason": "sandbox unavailable (fail closed)", "error": str(exc)})
        return 125
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        _emit({"command": command, "exit_code": 2, "stdout": "", "stderr": f"evoh_shell: configuration error: {exc}",
               "denied": True, "deny_reason": "configuration error", "error": str(exc)})
        return 2
    _emit(res.to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
