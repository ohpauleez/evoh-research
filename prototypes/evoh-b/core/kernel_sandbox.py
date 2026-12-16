"""Kernel execution boundary for untrusted code (docs/evoh_prototypeB.md §2.5, review finding 1).

Everything the kernel runs on candidate, generated or task code goes through `run_untrusted`: Maven
builds and test runs (T0 baseline and assessment, hidden evaluation, probes, preservation and
entry-point tests, task mining and validation), T1 analyzers (JaCoCo, PIT, SpotBugs, Animal
Sniffer, JFR, JBMC, javap, jdeps), the Gson fuzz driver and OpenJML. Executor-modified sources,
generated tests and candidate builds are model output; they never run on the host.

Isolation (Bubblewrap): new user, PID, IPC, UTS, network and cgroup namespaces
(`--unshare-user --disable-userns --unshare-net/pid/ipc/uts/cgroup`), so there is no network (only a
private loopback) and nested namespaces are refused; `--new-session`, `--die-with-parent`; a clean
environment (only the given variables, `HOME=/tmp/home` on a private `/tmp` tmpfs), stdin `/dev/null`;
private `/proc`, `/dev` and `/tmp`. The root is an empty read-only tmpfs: `/usr` and the `/bin`,
`/lib*` links are read-only, `/etc` holds only the JDK/Maven/TLS/timezone entries plus generated
`passwd`, `group`, `hosts` and `nsswitch.conf`. Only the listed paths are mounted, each at its own
host path (so absolute paths in build output stay valid): `writable` paths read-write, `readonly`
paths read-only. Nothing else of the host home, the repository or `/tmp` is visible.

Resources cover the whole process tree. Inside the sandbox `RLIMIT_NPROC` (tasks, counted per user
namespace, so per sandbox), `RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE` and no core dumps; outside, a
watchdog over the descendant tree enforces aggregate CPU seconds, aggregate RSS and the task count,
and the wall timeout kills the whole tree. A PID namespace means no process survives the run (a
daemonized child dies with the sandbox init). With a reachable user bus the command also runs in a
`systemd-run --user --scope` with MemoryMax, TasksMax and CPUQuota (mode `cgroup`); otherwise the
mode is `rlimit-watchdog`. The mode is reported on every run. A host-wide lock-file semaphore bounds
the number of concurrent sandboxed runs (`KernelLimits.max_concurrent`).

Fail closed: without a working `bwrap`, every entry point raises `KernelSandboxUnavailable` before
anything runs; there is no unsandboxed fallback.
Only explicitly declared task setup can use `allow_network=True`. It keeps its own network
namespace and gets user-mode outbound networking from `slirp4netns --disable-host-loopback`
(no host loopback, no inbound ports; DNS through the helper at 10.0.2.3). Nothing runs until
the helper is ready. Without a working helper (not installed, no `/dev/net/tun`) setup shares
the host network and DNS, and the run records `network="host"` with a warning; the
filesystem/process boundary is unchanged. Graded checks keep the default isolated network
namespace.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import select
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence

from .editor_sandbox import (
    _SYSTEMD_RUN_ERRORS,
    _acquire_any,
    _kill_tree,
    _release,
    systemd_scope_available,
    user_bus_env,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SANDBOX_HOME = "/tmp/home"
HOSTNAME = "evoh-kernel"
MODE_CGROUP = "cgroup"
MODE_RLIMIT = "rlimit-watchdog"

_SYSTEM_TOPS = ("/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32")
_ETC_READ_ONLY = ("/etc/alternatives", "/etc/ssl/certs", "/etc/ld.so.cache", "/etc/timezone", "/etc/maven")
_LOCALE_VARS = (
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_NUMERIC", "LC_TIME", "LC_COLLATE", "LC_MONETARY",
    "LC_MESSAGES", "TZ",
)
_PROC_FS = ("/proc", "/sys", "/dev", "/run")
_SYSTEM_DIRS = ("/usr", "/etc", "/boot", "/var", *_SYSTEM_TOPS)


class KernelSandboxUnavailable(RuntimeError):
    """The kernel sandbox cannot be built (no working `bwrap`); nothing was executed (fail closed)."""


@dataclass(frozen=True)
class KernelLimits:
    """Per-run limits; each covers the run's whole process tree.

    Sized for offline Maven with forked Surefire/PIT JVMs: a JVM with `-Xmx2g` reserves about 4 GB of
    address space (heap, compressed class space, code cache, thread stacks), and the JVM sizes its
    default heap to half of `RLIMIT_AS`. Task counts include threads (one JVM has dozens).
    """

    wall_timeout_s: float = 3600.0  # ceiling; a lower per-call `timeout_s` wins
    cpu_seconds: int = 7200  # aggregate CPU seconds of the tree (watchdog); RLIMIT_CPU per process slightly above
    memory_mb: int = 8192  # aggregate RSS of the tree (watchdog) / cgroup MemoryMax
    address_space_mb: int = 6144  # RLIMIT_AS per process
    max_procs: int = 2048  # RLIMIT_NPROC (tasks) in the sandbox user namespace / cgroup TasksMax; the watchdog kills at this count
    max_file_mb: int = 2048  # RLIMIT_FSIZE
    tmp_size_mb: int = 1024  # private /tmp tmpfs
    cpu_quota_percent: int = 800  # cgroup CPUQuota (cgroup mode only)
    max_output_bytes: int = 64 << 20  # captured output per stream (head and tail kept beyond this)
    max_concurrent: int = 0  # host-wide concurrent sandboxed runs; 0 = $EVOH_KERNEL_MAX_CONCURRENT or min(8, cpus // 2)

    def effective_max_concurrent(self) -> int:
        if self.max_concurrent > 0:
            return self.max_concurrent
        env = os.environ.get("EVOH_KERNEL_MAX_CONCURRENT", "")
        if env.isdigit() and int(env) > 0:
            return int(env)
        return max(2, min(8, (os.cpu_count() or 4) // 2))


DEFAULT_LIMITS = KernelLimits()


@dataclass(frozen=True)
class Mount:
    """`source` (host) mounted at `target` (sandbox), read-only unless `writable`."""

    source: Path
    target: str
    writable: bool = False


@dataclass(frozen=True)
class SandboxRun:
    exit_code: int  # -1 after a wall timeout; a negative signal number if the tree was killed otherwise
    output: str  # stdout and stderr interleaved (stdout only with `merge_stderr=False`)
    timed_out: bool  # wall timeout (the whole tree was killed)
    wall_seconds: float
    mode: str  # "cgroup" | "rlimit-watchdog"
    limit_hit: str = ""  # "" | "wall" | "cpu" | "memory" | "procs"
    stderr: str = ""  # only with `merge_stderr=False`
    output_truncated: bool = False
    slot_wait_seconds: float = 0.0
    argv: tuple[str, ...] = ()
    network: str = "none"  # "none" | "slirp4netns" (setup through the helper) | "host" (setup fallback)
    network_warning: str = ""


# ── Probes ─────────────────────────────────────────────────────────────────────────────────────

_PROBE_LOCK = threading.Lock()
_BWRAP_OK: set[str] = set()
_CGROUP: dict[str, bool] = {}


def _bwrap() -> str:
    """Path of a working `bwrap` (functional probe cached per binary), else raise (fail closed)."""
    path = shutil.which("bwrap")
    if not path:
        raise KernelSandboxUnavailable(
            "bubblewrap (bwrap) is not available; refusing to run untrusted code unsandboxed (nothing was executed)"
        )
    with _PROBE_LOCK:
        if path in _BWRAP_OK:
            return path
    argv = [
        path, "--die-with-parent", "--unshare-user", "--disable-userns", "--unshare-net", "--unshare-pid",
        "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try", "--hostname", HOSTNAME, "--clearenv", "--proc", "/proc",
        "--dev", "/dev", "--size", str(16 << 20), "--tmpfs", "/tmp", "--dir", SANDBOX_HOME, "--ro-bind", "/usr", "/usr",
        *_system_top_args(), "--remount-ro", "/", "--", "/bin/bash", "-c", "ulimit -u 64 && exit 0",
    ]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError) as exc:
        raise KernelSandboxUnavailable(f"bwrap probe failed ({exc}); nothing was executed") from exc
    if proc.returncode != 0:
        raise KernelSandboxUnavailable(
            f"bwrap cannot build the kernel sandbox (exit {proc.returncode}): "
            f"{proc.stderr.decode('utf-8', 'replace').strip()[:300]}; nothing was executed"
        )
    with _PROBE_LOCK:
        _BWRAP_OK.add(path)
    return path


def _cgroup_available() -> bool:
    with _PROBE_LOCK:
        if "ok" in _CGROUP:
            return _CGROUP["ok"]
    ok = systemd_scope_available(shutil.which("systemd-run"), user_bus_env())
    with _PROBE_LOCK:
        _CGROUP.setdefault("ok", ok)
        return _CGROUP["ok"]


def _cgroup_failed() -> None:
    with _PROBE_LOCK:
        _CGROUP["ok"] = False


def sandbox_mode() -> str:
    """`"cgroup"` or `"rlimit-watchdog"` (cached probe). Raises `KernelSandboxUnavailable` without `bwrap`."""
    _bwrap()
    return MODE_CGROUP if _cgroup_available() else MODE_RLIMIT


# ── Paths and environment ──────────────────────────────────────────────────────────────────────


def _is_within(path: PurePosixPath, root: PurePosixPath) -> bool:
    return path == root or root in path.parents


def _guard_source(path: Path, *, writable: bool) -> None:
    """Refuse mounts that would expose the host home, the repository, `/tmp` or kernel filesystems."""
    p = PurePosixPath(path)
    if str(p) == "/":
        raise ValueError("refusing to mount / into the kernel sandbox")
    for exposed in (Path.home(), REPO_ROOT, Path(tempfile.gettempdir()), Path("/tmp")):
        e = PurePosixPath(exposed.resolve())
        if _is_within(e, p):
            raise ValueError(f"refusing to mount {p} into the kernel sandbox (it contains {e})")
    for root in _PROC_FS:
        if _is_within(p, PurePosixPath(root)):
            raise ValueError(f"refusing to mount {p} into the kernel sandbox")
    if writable:
        for root in _SYSTEM_DIRS:
            if _is_within(p, PurePosixPath(root)):
                raise ValueError(f"refusing to mount system path {p} writable")


def _system_top_args() -> list[str]:
    args: list[str] = []
    for top in _SYSTEM_TOPS:
        if os.path.islink(top):
            args.extend(["--symlink", os.readlink(top), top])
        elif os.path.isdir(top):
            args.extend(["--ro-bind", top, top])
    return args


def locale_env() -> dict[str, str]:
    """The host's locale and timezone variables (no secrets; keeps test locale behaviour unchanged)."""
    return {k: v for k in _LOCALE_VARS if (v := os.environ.get(k))}


def tool_env(*path_dirs: Path | str, **extra: str) -> dict[str, str]:
    """A clean environment for sandboxed tools: `PATH` (the given directories, then the system ones),
    the host locale, and `extra`."""
    path = ":".join([*(str(d) for d in path_dirs), "/usr/local/bin", "/usr/bin", "/bin"])
    return {"PATH": path, **locale_env(), **extra}


def is_plain_path(root: Path, path: Path) -> bool:
    """True if `path` is `root` or below it and no component below `root` is a symlink.

    Host-side readers of sandbox output (reports written by untrusted code) use it so they never
    follow a link planted by that code.
    """
    root, path = Path(root), Path(path)
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    cur = root
    for part in rel.parts:
        if part in ("..", ""):
            return False
        cur = cur / part
        try:
            if stat.S_ISLNK(os.lstat(cur).st_mode):
                return False
        except FileNotFoundError:
            return False
    return True


def read_output_bytes(root: Path, path: Path, *, limit: int = 256 << 20) -> bytes | None:
    """Bytes of a regular file `path` under `root` written by sandboxed code (None if missing, a
    symlink anywhere below `root`, not a regular file, or larger than `limit`)."""
    if not is_plain_path(root, path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(fd, 1 << 20):
            total += len(chunk)
            if total > limit:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_output_text(root: Path, path: Path, *, limit: int = 256 << 20) -> str | None:
    data = read_output_bytes(root, path, limit=limit)
    return None if data is None else data.decode("utf-8", errors="replace")


def copy_output_file(root: Path, src: Path, dst: Path, *, limit: int = 256 << 20) -> bool:
    """Copy a sandbox-written regular file to `dst` without following links (False if refused)."""
    data = read_output_bytes(root, src, limit=limit)
    if data is None:
        return False
    Path(dst).write_bytes(data)
    return True


# ── Execution ──────────────────────────────────────────────────────────────────────────────────


class _Capture:
    """Reads one pipe to EOF, keeping the head and the tail beyond `cap` bytes."""

    def __init__(self, fd: int, cap: int) -> None:
        self.fd = fd
        self.head_cap = max(1, cap // 4)
        self.tail_cap = max(1, cap - self.head_cap)
        self.head = bytearray()
        self.tail: deque[bytes] = deque()
        self.tail_len = 0
        self.total = 0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            while chunk := os.read(self.fd, 1 << 16):
                self.total += len(chunk)
                room = self.head_cap - len(self.head)
                if room > 0:
                    self.head.extend(chunk[:room])
                    chunk = chunk[room:]
                if chunk:
                    self.tail.append(chunk)
                    self.tail_len += len(chunk)
                    while self.tail_len - len(self.tail[0]) >= self.tail_cap:
                        self.tail_len -= len(self.tail.popleft())
        except OSError:
            pass

    def result(self) -> tuple[str, bool]:
        self.thread.join(timeout=10.0)
        tail = b"".join(self.tail)
        truncated = len(self.head) + len(tail) < self.total
        if len(tail) > self.tail_cap:
            truncated = True
            tail = tail[-self.tail_cap :]
        data = bytes(self.head) + (f"\n...[{self.total - len(self.head) - len(tail)} bytes omitted]...\n".encode() if truncated else b"") + tail
        return data.decode("utf-8", errors="replace"), truncated


def _tree_usage(root_pid: int) -> tuple[float, int, int]:
    """(CPU seconds incl. reaped children, RSS bytes, tasks) summed over `root_pid` and its descendants."""
    table: dict[int, tuple[int, float, int, int]] = {}
    clk = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    try:
        names = os.listdir("/proc")
    except OSError:
        return 0.0, 0, 0
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                raw = fh.read()
            f = raw[raw.rfind(b")") + 2 :].split()
            cpu = (int(f[11]) + int(f[12]) + int(f[13]) + int(f[14])) / clk
            table[int(name)] = (int(f[1]), cpu, int(f[21]) * page, int(f[17]))
        except (OSError, IndexError, ValueError):
            continue
    children: dict[int, list[int]] = {}
    for pid, (ppid, *_rest) in table.items():
        children.setdefault(ppid, []).append(pid)
    cpu_s, rss, tasks = 0.0, 0, 0
    stack, seen = [root_pid], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if pid in table:
            _, c, r, t = table[pid]
            cpu_s, rss, tasks = cpu_s + c, rss + r, tasks + t
        stack.extend(children.get(pid, ()))
    return cpu_s, rss, tasks


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise KernelSandboxUnavailable(f"kernel sandbox state directory {path} is not a private directory")
    return path


def _slots_dir() -> Path:
    return _private_dir(Path(tempfile.gettempdir()) / f"evoh-kernel-{os.getuid()}" / "slots")


def _write_etc(run_tmp: Path) -> Path:
    etc = run_tmp / "etc"
    etc.mkdir()
    uid, gid = os.getuid(), os.getgid()
    (etc / "passwd").write_text(f"kernel:x:{uid}:{gid}:kernel:{SANDBOX_HOME}:/bin/bash\n", encoding="utf-8")
    (etc / "group").write_text(f"kernel:x:{gid}:\n", encoding="utf-8")
    (etc / "hosts").write_text(f"127.0.0.1 localhost {HOSTNAME}\n::1 localhost\n", encoding="utf-8")
    (etc / "hostname").write_text(f"{HOSTNAME}\n", encoding="utf-8")
    (etc / "nsswitch.conf").write_text("passwd: files\ngroup: files\nhosts: files\n", encoding="utf-8")
    return etc


def _bwrap_argv(
    bwrap: str,
    cmd: Sequence[str],
    *,
    cwd: str,
    mounts: Sequence[Mount],
    env: Mapping[str, str],
    limits: KernelLimits,
    etc_dir: Path,
    started_dir: Path | None,
    allow_network: bool = False,
    resolv_conf: Path | None = None,
    sync_fds: tuple[int, int] | None = None,
) -> list[str]:
    L = limits
    argv = [
        bwrap,
        "--die-with-parent", "--new-session",
        "--unshare-user", "--disable-userns", *([] if allow_network else ["--unshare-net"]), "--unshare-ipc", "--unshare-pid", "--unshare-uts",
        "--unshare-cgroup-try",
        "--hostname", HOSTNAME,
        "--clearenv",
        *(["--info-fd", str(sync_fds[0]), "--block-fd", str(sync_fds[1])] if sync_fds is not None else []),
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", str(L.tmp_size_mb * 1024 * 1024), "--tmpfs", "/tmp",
        "--dir", SANDBOX_HOME,
        "--ro-bind", "/usr", "/usr",
        *_system_top_args(),
    ]
    for etc in (*_ETC_READ_ONLY, *sorted(str(p) for p in Path("/etc").glob("java-*"))):
        if os.path.exists(etc):
            argv.extend(["--ro-bind", etc, etc])
    if os.path.islink("/etc/localtime"):
        argv.extend(["--symlink", os.readlink("/etc/localtime"), "/etc/localtime"])
    elif os.path.isfile("/etc/localtime"):
        argv.extend(["--ro-bind", "/etc/localtime", "/etc/localtime"])
    for name in ("passwd", "group", "hosts", "hostname", "nsswitch.conf"):
        argv.extend(["--ro-bind", str(etc_dir / name), f"/etc/{name}"])
    if resolv_conf is not None:
        argv.extend(["--ro-bind", str(resolv_conf), "/etc/resolv.conf"])
    elif allow_network and Path("/etc/resolv.conf").exists():
        argv.extend(["--ro-bind", str(Path("/etc/resolv.conf").resolve()), "/etc/resolv.conf"])
    # Shallower mounts first so nested ones override them; at equal depth read-only wins.
    for m in sorted(mounts, key=lambda m: (len(PurePosixPath(m.target).parts), not m.writable, m.target)):
        argv.extend(["--bind" if m.writable else "--ro-bind", str(m.source), m.target])
    if started_dir is not None:
        argv.extend(["--bind", str(started_dir), "/run/evoh"])
    argv.extend(["--remount-ro", "/", "--chdir", cwd])
    for k, v in sorted(env.items()):
        argv.extend(["--setenv", k, v])
    prologue = (
        ("[ -d /run/evoh ] && : > /run/evoh/started\n" if started_dir is not None else "")
        + f"ulimit -c 0 && ulimit -t {int(L.cpu_seconds) + 10} && ulimit -u {int(L.max_procs)} && "
        f"ulimit -v {int(L.address_space_mb) * 1024} && ulimit -f {int(L.max_file_mb) * 1024} "
        "|| { echo 'evoh-kernel: resource limits could not be applied; nothing was run' >&2; exit 125; }\n"
        'exec "$@"\n'
    )
    argv.extend(["--", "/bin/bash", "-c", prologue, "evoh-kernel", *[str(c) for c in cmd]])
    return argv


def _outer_argv(inner: list[str], limits: KernelLimits, *, cgroup: bool) -> tuple[list[str], dict[str, str]]:
    outer: list[str] = []
    setpriv = shutil.which("setpriv")
    if setpriv:
        outer.extend([setpriv, "--pdeathsig", "KILL", "--"])
    env = {"PATH": "/usr/bin:/bin"}
    systemd_run = shutil.which("systemd-run")
    if cgroup and systemd_run:
        L = limits
        outer.extend(
            [
                systemd_run, "--user", "--scope", "--quiet", "--collect",
                "-p", f"MemoryMax={int(L.memory_mb)}M", "-p", "MemorySwapMax=0",
                "-p", f"TasksMax={int(L.max_procs)}", "-p", f"CPUQuota={int(L.cpu_quota_percent)}%",
                "--",
            ]
        )
        env.update(user_bus_env())  # the user bus reaches systemd-run only; bwrap clears the sandbox env
    return outer + inner, env


# ── Setup network helper ───────────────────────────────────────────────────────────────────────

SLIRP_DNS = "10.0.2.3"
_HELPER_FAILED: dict[str, str] = {}  # helper path -> reason it could not configure a sandbox (cached per process)


class _HelperFailed(Exception):
    def __init__(self, reason: str, *, helper_fault: bool = True) -> None:
        super().__init__(reason)
        self.helper_fault = helper_fault  # False: the sandbox itself exited before the helper could attach


def network_helper() -> tuple[str | None, str]:
    """`(slirp4netns path, "")` when setup can get user-mode networking, else `(None, reason)`."""
    path = shutil.which("slirp4netns")
    if not path:
        return None, "slirp4netns is not installed"
    with _PROBE_LOCK:
        reason = _HELPER_FAILED.get(path, "")
    return (None, reason) if reason else (path, "")


def _read_info(fd: int, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    data = b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise _HelperFailed("bwrap did not report its sandbox pid in time")
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            raise _HelperFailed("the sandbox exited before the network helper could attach", helper_fault=False)
        data += chunk
        try:
            return json.loads(data)
        except ValueError:
            continue


class _SlirpAttach:
    """Attaches `slirp4netns` to the network namespace of a sandbox blocked on `--block-fd`, then releases it.

    Host loopback is not mapped (`--disable-host-loopback`) and nothing is forwarded inwards. The sandboxed
    command starts only after the helper reported the namespace configured; `close()` stops the helper."""

    def __init__(self, helper: str, timeout: float = 15.0) -> None:
        self.helper, self.timeout = helper, timeout
        self.info_r, self.info_w = os.pipe()
        self.block_r, self.block_w = os.pipe()
        self.proc: subprocess.Popen | None = None
        self.exit_w: int | None = None

    @property
    def child_fds(self) -> tuple[int, int]:
        return self.info_w, self.block_r

    def __call__(self, _sandbox: subprocess.Popen) -> None:
        for fd in self.child_fds:
            os.close(fd)
        self.info_w = self.block_r = -1
        pid = int(_read_info(self.info_r, self.timeout)["child-pid"])
        ready_r, ready_w = os.pipe()
        exit_r, self.exit_w = os.pipe()
        try:
            self.proc = subprocess.Popen(
                [self.helper, "--configure", "--mtu=65520", "--disable-host-loopback", f"--ready-fd={ready_w}",
                 f"--exit-fd={exit_r}", str(pid), "tap0"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, pass_fds=(ready_w, exit_r),
                env={"PATH": "/usr/bin:/bin"}, start_new_session=True)
        except OSError as exc:
            os.close(ready_r)
            raise _HelperFailed(f"slirp4netns could not start: {exc}") from None
        finally:
            os.close(ready_w)
            os.close(exit_r)
        try:
            ready, _, _ = select.select([ready_r], [], [], self.timeout)
            ok = bool(ready) and os.read(ready_r, 1) == b"1"
        finally:
            os.close(ready_r)
        if not ok:
            detail = " ".join(self._stop().split())[-200:]
            raise _HelperFailed(f"slirp4netns did not configure the sandbox network ({detail or 'no readiness signal'})")
        os.write(self.block_w, b"1")

    def _stop(self) -> str:
        if self.exit_w is not None:
            os.close(self.exit_w)
            self.exit_w = None
        if self.proc is None:
            return ""
        try:
            out, _ = self.proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out, _ = self.proc.communicate()
        self.proc = None
        return (out or b"").decode("utf-8", "replace")

    def close(self) -> None:
        self._stop()
        for fd in (self.info_r, self.info_w, self.block_r, self.block_w):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.info_r = self.info_w = self.block_r = self.block_w = -1


def run_untrusted_mounts(
    cmd: Sequence[str],
    *,
    cwd: str,
    mounts: Sequence[Mount],
    env: Mapping[str, str],
    timeout_s: float,
    limits: KernelLimits | None = None,
    merge_stderr: bool = True,
    allow_network: bool = False,
    network_helper_mode: str | None = "auto",
) -> SandboxRun:
    """`run_untrusted` with explicit (source, target) mounts; targets need not equal the host paths.

    `allow_network` (declared setup only) tries the user-mode helper first (`network_helper_mode="auto"`); with
    `None` it shares the host network directly. The run reports the network it actually had."""
    bwrap = _bwrap()
    L = limits or DEFAULT_LIMITS
    if not cmd:
        raise ValueError("empty command")
    checked: list[Mount] = []
    seen: set[tuple[str, bool]] = set()
    for m in mounts:
        src = Path(m.source).resolve()
        target = PurePosixPath(m.target)
        if not target.is_absolute() or ".." in target.parts or str(target) in ("/", "/tmp", SANDBOX_HOME):
            raise ValueError(f"bad sandbox mount target {m.target!r}")
        if any(_is_within(target, PurePosixPath(r)) for r in _PROC_FS):
            raise ValueError(f"bad sandbox mount target {m.target!r}")
        _guard_source(src, writable=m.writable)
        if not src.exists():
            if m.writable:
                raise ValueError(f"writable sandbox path {src} does not exist")
            continue  # nothing to expose
        key = (str(target), m.writable)
        if key not in seen:
            seen.add(key)
            checked.append(Mount(src, str(target), m.writable))
    cwd_p = PurePosixPath(cwd)
    private = str(cwd_p) in ("/tmp", SANDBOX_HOME)  # the sandbox's own tmpfs
    if not cwd_p.is_absolute() or not (private or any(_is_within(cwd_p, PurePosixPath(m.target)) for m in checked)):
        raise ValueError(f"sandbox working directory {cwd} is not inside a mounted path")
    run_env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "TMPDIR": "/tmp", "MALLOC_ARENA_MAX": "2", **dict(env)}
    run_env["HOME"] = SANDBOX_HOME
    wall_cap = max(0.1, min(float(timeout_s), float(L.wall_timeout_s)))

    n = L.effective_max_concurrent()
    t_wait = time.monotonic()
    slot = _acquire_any([_slots_dir() / f"slot-{i}.lock" for i in range(n)], t_wait + 6 * 3600)
    if slot is None:
        raise KernelSandboxUnavailable(f"no kernel sandbox slot became free ({n} slots)")
    slot_wait = round(time.monotonic() - t_wait, 3)
    run_tmp = Path(tempfile.mkdtemp(prefix="evoh-kernel-run-"))
    try:
        etc_dir = _write_etc(run_tmp)
        network, warning, helper = "none", "", None
        if allow_network:
            (etc_dir / "nsswitch.conf").write_text("passwd: files\ngroup: files\nhosts: files dns\n", encoding="utf-8")
            helper, reason = network_helper() if network_helper_mode == "auto" else (None, "")
            network = "slirp4netns" if helper else "host"
            if network_helper_mode == "auto" and not helper:
                warning = f"setup network isolation unavailable ({reason}); setup shared the host network"
            if helper:
                (etc_dir / "resolv.conf").write_text(f"nameserver {SLIRP_DNS}\n", encoding="utf-8")
        use_cgroup = _cgroup_available()
        for attempt in (1, 2, 3):
            started_dir: Path | None = None
            if use_cgroup:
                started_dir = run_tmp / f"started-{attempt}"
                started_dir.mkdir()
            attach = _SlirpAttach(helper) if network == "slirp4netns" and helper else None
            try:
                inner = _bwrap_argv(
                    bwrap, cmd, cwd=str(cwd_p), mounts=checked, env=run_env, limits=L, etc_dir=etc_dir, started_dir=started_dir,
                    allow_network=network == "host", resolv_conf=(etc_dir / "resolv.conf") if attach else None,
                    sync_fds=attach.child_fds if attach else None,
                )
                argv, outer_env = _outer_argv(inner, L, cgroup=use_cgroup)
                result = _execute(argv, outer_env, L, wall_cap, merge_stderr, MODE_CGROUP if use_cgroup else MODE_RLIMIT,
                                  pass_fds=attach.child_fds if attach else (), on_start=attach)
            finally:
                if attach is not None:
                    attach.close()
            if (
                use_cgroup
                and result.exit_code != 0
                and not result.limit_hit
                and started_dir is not None
                and not (started_dir / "started").exists()
                and (result.stderr or result.output).encode()[:512].lstrip().startswith(_SYSTEMD_RUN_ERRORS)
            ):
                # The user manager refused the scope before the sandbox started: rlimits + watchdog.
                _cgroup_failed()
                use_cgroup = False
                continue
            if result.network == "helper-failed" and helper:
                # Nothing ran: the sandbox was still blocked when the helper failed.
                with _PROBE_LOCK:
                    _HELPER_FAILED.setdefault(helper, result.network_warning)
                network = "host"
                warning = f"setup network isolation unavailable ({result.network_warning}); setup shared the host network"
                continue
            break
        return SandboxRun(
            exit_code=result.exit_code,
            output=result.output,
            timed_out=result.timed_out,
            wall_seconds=result.wall_seconds,
            mode=result.mode,
            limit_hit=result.limit_hit,
            stderr=result.stderr,
            output_truncated=result.output_truncated,
            slot_wait_seconds=slot_wait,
            argv=tuple(argv),
            network=network,
            network_warning=warning,
        )
    finally:
        shutil.rmtree(run_tmp, ignore_errors=True)
        _release(slot)


def _execute(
    argv: list[str], outer_env: Mapping[str, str], L: KernelLimits, wall_cap: float, merge_stderr: bool, mode: str,
    *, pass_fds: Sequence[int] = (), on_start: Any = None,
) -> SandboxRun:
    t0 = time.monotonic()
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        env=dict(outer_env),
        start_new_session=True,
        close_fds=True,
        pass_fds=tuple(pass_fds),
    )
    assert proc.stdout is not None
    out_cap = _Capture(proc.stdout.fileno(), L.max_output_bytes)
    err_cap = _Capture(proc.stderr.fileno(), L.max_output_bytes) if proc.stderr is not None else None
    if on_start is not None:
        try:
            on_start(proc)
        except _HelperFailed as exc:
            if exc.helper_fault:
                _kill_tree(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                output, trunc = out_cap.result()
                stderr, trunc_e = err_cap.result() if err_cap is not None else ("", False)
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()
                return SandboxRun(exit_code=proc.returncode if proc.returncode is not None else -1, output=output,
                                  timed_out=False, wall_seconds=round(time.monotonic() - t0, 3), mode=mode, stderr=stderr,
                                  output_truncated=trunc or trunc_e, network="helper-failed", network_warning=str(exc))
        except BaseException:
            _kill_tree(proc)
            raise
    state = {"limit": ""}
    stop = threading.Event()

    def _watch() -> None:
        while not stop.wait(0.2):
            if proc.poll() is not None:
                return
            cpu, rss, tasks = _tree_usage(proc.pid)
            if rss > L.memory_mb * 1024 * 1024:
                state["limit"] = "memory"
            elif cpu > L.cpu_seconds:
                state["limit"] = "cpu"
            elif tasks >= L.max_procs:
                state["limit"] = "procs"
            if state["limit"]:
                _kill_tree(proc)
                return

    watcher = threading.Thread(target=_watch, daemon=True)
    watcher.start()
    timed_out = False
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
    output, trunc = out_cap.result()
    stderr, trunc_e = err_cap.result() if err_cap is not None else ("", False)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()
    limit = "wall" if timed_out else state["limit"]
    if limit:
        what = {
            "wall": f"wall timeout {wall_cap:g}s",
            "cpu": f"CPU limit {L.cpu_seconds}s",
            "memory": f"memory limit {L.memory_mb} MB",
            "procs": f"task limit {L.max_procs}",
        }[limit]
        note = f"\n[evoh-kernel] killed: {what} exceeded (whole process tree)\n"
        if merge_stderr:
            output += note
        else:
            stderr += note
    code = proc.returncode if proc.returncode is not None else -1
    return SandboxRun(
        exit_code=-1 if timed_out else code,
        output=output,
        timed_out=timed_out,
        wall_seconds=round(time.monotonic() - t0, 3),
        mode=mode,
        limit_hit=limit,
        stderr=stderr,
        output_truncated=trunc or trunc_e,
    )


def run_untrusted(
    cmd: Sequence[str],
    *,
    cwd: Path,
    writable: Sequence[Path],
    readonly: Sequence[Path],
    env: Mapping[str, str],
    timeout_s: float,
    limits: KernelLimits | None = None,
    merge_stderr: bool = True,
) -> SandboxRun:
    """Run `cmd` in the kernel sandbox; the single execution boundary for kernel-run untrusted code.

    `writable` and `readonly` paths are mounted at their own host paths (both the resolved and the
    given absolute form when they differ); nothing else of the host filesystem outside the system
    directories is visible. `env` is the whole environment (plus `HOME=/tmp/home`, and
    `PATH`/`TMPDIR`/`MALLOC_ARENA_MAX` defaults when absent). `cwd` must lie inside a mounted path
    (or be `/tmp`, the sandbox's private tmpfs). Raises `KernelSandboxUnavailable` (nothing executed) without `bwrap`, and `ValueError` for a path
    that would expose the host home, the repository root or `/tmp`.
    """
    mounts: list[Mount] = []
    for paths, rw in ((readonly, False), (writable, True)):
        for p in paths:
            real = Path(p).resolve()
            for target in dict.fromkeys((str(real), os.path.abspath(p))):
                mounts.append(Mount(real, target, rw))
    return run_untrusted_mounts(
        cmd, cwd=os.path.abspath(cwd), mounts=mounts, env=env, timeout_s=timeout_s, limits=limits, merge_stderr=merge_stderr
    )


__all__ = [
    "DEFAULT_LIMITS",
    "KernelLimits",
    "KernelSandboxUnavailable",
    "Mount",
    "SandboxRun",
    "copy_output_file",
    "is_plain_path",
    "locale_env",
    "network_helper",
    "read_output_bytes",
    "read_output_text",
    "run_untrusted",
    "run_untrusted_mounts",
    "sandbox_mode",
    "tool_env",
]
