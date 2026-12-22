"""Detached long runs (decision K, part 2): supervisor, heartbeat, status, stop and list.

Long streams run detached on the host with their run directory on disk; the agent only monitors them. Patterns
follow harness-cg (a re-runnable run script, a watcher, `status.py`, a heartbeat lock that is fresh while younger
than max(180 s, 4 x poll)) and LoongFlow (background start with a pid file, an explicit stop).

- `evoh stream ... --detach` (`detach_stream`) first plans the same command in the foreground (`--dry-run`; refused,
  exit 2, when that fails or names no runnable task), then starts `python -P -m core.runs supervise` in its own session
  (setsid: its own process group), which runs the same stream command without `--detach` and applies the restart
  policy. Every EvoH Python child starts with `-P` and `PACKAGE_ROOT` first on `PYTHONPATH`, so a repository's own
  `core` package in the working directory is never imported. The run directory (`--out-dir`, default
  `<[paths] runs_root>/<--name>`) must not be RAM-backed
  (tmpfs/ramfs) unless `EVOH_ALLOW_RAM_RUNS=1`. It holds `run.pid` (the supervisor), `logs/stream.log`,
  `logs/supervisor.log`, `heartbeat.json`, `status.json`, `code_rev.txt` and `code_files.sha256` (the git revision and
  a hash of every harness source file, uncommitted changes included; rewritten before every attempt) and, at the end,
  exactly one terminal marker: `COMPLETE` (normal finish) or `STOPPED` (JSON with the reason).
- Restart policy (`supervise`): exit 0 -> COMPLETE. Exit `EXIT_REFUSED` (2: refused resume, definition mismatch,
  corruption, locked), `EXIT_SPEND_CAP` (3), `EXIT_PROVIDER_AUTH` (4) or `EXIT_DISK_LOW` (5: the free-disk preflight
  refused to dispatch; free space, then resume) -> STOPPED, no restart. Any other exit is a
  crash: wait `restart_delay_s` (60 s), then resume (the stream resumes from `stream.json`); 3 consecutive crashes
  with no new committed block -> STOPPED (`crash_loop`). An evaluation (`evoh eval run --detach`, supervised with
  `--progress eval_units`) counts newly finished units instead (`eval_units_done`). A SIGTERM/SIGHUP to the supervisor (or `evoh runs stop`)
  -> STOPPED. Re-running `--detach` on a COMPLETE directory exits at once; on a STOPPED one it starts a new
  supervisor (the earlier marker moves into `status.json` history); with a live supervisor it is refused.
- The stream process itself (detached or not; `stream_process`) writes `heartbeat.json` atomically every 30 s from a
  daemon thread (and early when `stream.json` or `state/CURRENT` changes): pid, host, state version, block i/N, the
  current block's tasks and their observable phase, spend against the cap, the last commit time. It is stale after
  `HEARTBEAT_STALE_S` = max(180 s, 4 x 30 s). The writer lock file `stream.lock` records the owning pid and host
  (`record_lock_owner`); a second writer is refused by the lock, with that pid, whether it is alive and the heartbeat
  age (`lock_owner_diagnostics`).
- SIGTERM/SIGHUP in the stream process: no new block, task, gateway or commit starts (`BlockFrozenStreamRunner.
  stop_event`, `gateway.request_shutdown`), running gateway and episode processes are terminated
  (`gateway.terminate_live_processes`), the ledger is closed; the partial block stays uncommitted (§2.1). The
  process exits 128 + the signal number (143, 129).
- `evoh runs status <dir>` (read-only), `evoh runs stop <dir>` (SIGTERM to the supervisor's process group, 60 s grace,
  then SIGKILL; `STOPPED` with reason `operator`), `evoh runs list [--root DIR]` (runs under `[paths] runs_root`).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence

from .durable import atomic_write_json, atomic_write_text

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def python_child_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of EvoH's own Python children: `PACKAGE_ROOT` first, then only absolute `PYTHONPATH` entries.

    An empty or relative entry would put the child's working directory on `sys.path`, where a repository's own
    `core` package (or a module named like a standard one) would shadow EvoH's code (C1)."""
    out = dict(os.environ if env is None else env)
    extra = [p for p in out.get("PYTHONPATH", "").split(os.pathsep) if p and os.path.isabs(p) and p != str(PACKAGE_ROOT)]
    out["PYTHONPATH"] = os.pathsep.join([str(PACKAGE_ROOT), *extra])
    return out


def python_module_argv(module: str, *args: str) -> list[str]:
    """`python -P -m <module> ...`. `-P` keeps the working directory off `sys.path`, so a child started inside a
    repository still imports EvoH's `core` (C1)."""
    return [sys.executable, "-P", "-m", module, *args]

HEARTBEAT_INTERVAL_S = 30.0
HEARTBEAT_STALE_S = max(180.0, 4 * HEARTBEAT_INTERVAL_S)
RESTART_DELAY_S = 60.0
MAX_CRASHES_WITHOUT_PROGRESS = 3
STOP_GRACE_S = 60.0

# `evoh stream` exit codes (the supervisor's restart policy reads them).
EXIT_OK = 0
EXIT_FAILED = 1  # task errors or a crash: restart
EXIT_REFUSED = 2  # refused resume, definition mismatch, corruption, a locked stream
EXIT_SPEND_CAP = 3  # the spend cap stopped the stream with blocks left
EXIT_PROVIDER_AUTH = 4  # provider credentials missing or not authorized
EXIT_DISK_LOW = 5  # the free-disk preflight refused to dispatch with blocks left (`[runtime] min_free_disk_gb`)
STOP_EXIT_CODES: Mapping[int, str] = {EXIT_REFUSED: "refused", EXIT_SPEND_CAP: "spend_cap", EXIT_PROVIDER_AUTH: "provider_auth",
                                      EXIT_DISK_LOW: "disk_low"}

COMPLETE = "COMPLETE"
STOPPED = "STOPPED"
ALLOW_RAM_ENV = "EVOH_ALLOW_RAM_RUNS"
RAM_FILESYSTEMS = frozenset({"tmpfs", "ramfs"})
_SOURCE_PARTS = ("core", "plugin", "policies", "evoh.toml", "pyproject.toml")
_AUTH_RE = re.compile(r"ProviderAuthError|\bunauthori[sz]ed\b|\b401\b|authentication (?:failed|required|error)|"
                      r"No authorized .* credential|invalid (?:api key|token)|token (?:has )?expired", re.I)


def _now_iso(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if t is None else t))


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def pid_alive(pid: int | None) -> bool:
    if not pid or int(pid) <= 0:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie child of this process is not alive
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        return stat.rsplit(")", 1)[-1].split()[0] != "Z"
    except OSError:
        return True


def is_auth_failure(text: str) -> bool:
    """Whether an error message reports missing or rejected provider credentials."""
    return bool(_AUTH_RE.search(str(text or "")))


def exit_code_for_report(report: Mapping[str, Any], *, signum: int | None = None) -> int:
    """The `evoh stream` exit code for a run report (see `STOP_EXIT_CODES`)."""
    if signum:
        return 128 + int(signum)
    errors = [str(e) for e in report.get("errors") or ()]
    if any(is_auth_failure(e) for e in errors):
        return EXIT_PROVIDER_AUTH
    if errors:
        return EXIT_FAILED
    if report.get("spend_capped") and report.get("partial"):
        return EXIT_SPEND_CAP
    if report.get("disk_low") and report.get("partial"):
        return EXIT_DISK_LOW
    return EXIT_OK


# ── code identity ────────────────────────────────────────────────────────────────────────────


def code_identity(root: Path = PACKAGE_ROOT) -> tuple[str, str]:
    """`(code_rev.txt, code_files.sha256)`: the git revision and status of the repository holding the harness, and
    `sha256  path` lines for every harness source file as it is on disk (uncommitted changes included)."""
    def git(*a: str) -> str:
        try:
            return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    lines: list[str] = []
    for part in _SOURCE_PARTS:
        p = root / part
        files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else []
        for f in files:
            rel = f.relative_to(root)
            if "__pycache__" in rel.parts or f.suffix == ".pyc" or "node_modules" in rel.parts:
                continue
            lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {rel.as_posix()}")
    files_txt = "\n".join(lines) + "\n"
    status = git("status", "--porcelain", "--", ".")
    rev = "\n".join([
        f"rev: {git('rev-parse', 'HEAD') or 'unknown'}",
        f"describe: {git('describe', '--always', '--dirty') or 'unknown'}",
        f"uncommitted_files: {len([ln for ln in status.splitlines() if ln.strip()])}",
        f"source_digest: {hashlib.sha256(files_txt.encode()).hexdigest()}",
        f"recorded_at: {_now_iso()}",
    ]) + "\n"
    return rev, files_txt


def write_code_identity(out_dir: Path) -> str:
    rev, files = code_identity()
    atomic_write_text(Path(out_dir) / "code_rev.txt", rev)
    atomic_write_text(Path(out_dir) / "code_files.sha256", files)
    return next((ln.split(": ", 1)[1] for ln in rev.splitlines() if ln.startswith("source_digest: ")), "")


# ── filesystem ───────────────────────────────────────────────────────────────────────────────


def filesystem_type(path: Path) -> str:
    """The filesystem type of the mount holding `path` (longest mount-point prefix in /proc/self/mounts)."""
    p = Path(path).resolve()
    while not p.exists() and p != p.parent:
        p = p.parent
    best, fstype = "", "unknown"
    try:
        for line in Path("/proc/self/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mnt = parts[1].replace("\\040", " ")
            if (str(p) == mnt or str(p).startswith(mnt.rstrip("/") + "/")) and len(mnt) >= len(best):
                best, fstype = mnt, parts[2]
    except OSError:
        pass
    return fstype


def check_on_disk(path: Path) -> str:
    """The filesystem type of `path`; raises `SystemExit` for a RAM-backed one unless `EVOH_ALLOW_RAM_RUNS=1`."""
    fstype = filesystem_type(path)
    if fstype in RAM_FILESYSTEMS and os.environ.get(ALLOW_RAM_ENV, "") in ("", "0", "false"):
        raise SystemExit(f"run directory {path} is on {fstype} (RAM-backed): a detached run must live on disk (decision K); "
                         f"pass --out-dir on a disk, set [paths] runs_root, or set {ALLOW_RAM_ENV}=1 to accept the risk")
    return fstype


# ── lock owner and heartbeat ─────────────────────────────────────────────────────────────────


def record_lock_owner(fd: int) -> None:
    """Write the owning pid and host into the (flocked) `stream.lock` file."""
    data = json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "acquired_at": _now_iso()}).encode() + b"\n"
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, data, 0)
    except OSError:
        pass


def heartbeat_age(out_dir: Path, *, now: float | None = None) -> float | None:
    hb = _read_json(Path(out_dir) / "heartbeat.json")
    if not hb or "updated_at_epoch" not in hb:
        return None
    return max(0.0, (time.time() if now is None else now) - float(hb["updated_at_epoch"]))


def lock_owner_diagnostics(out_dir: Path) -> str:
    """Who holds `stream.lock`: pid, host, whether it is alive, heartbeat age and freshness."""
    owner = _read_json(Path(out_dir) / "stream.lock") or {}
    pid = owner.get("pid")
    same_host = owner.get("host") in (None, socket.gethostname())
    alive = pid_alive(pid) if same_host else None
    age = heartbeat_age(out_dir)
    parts = [f"held by pid {pid} on host {owner.get('host', '?')}" if pid else "holder unknown (no owner record)"]
    if alive is not None:
        parts.append("alive" if alive else "not alive")
    parts.append("no heartbeat" if age is None else
                 f"heartbeat {age:.0f} s old ({'fresh' if age < HEARTBEAT_STALE_S else 'stale'})")
    return ", ".join(parts)


def observe_stream(out_dir: Path) -> dict[str, Any]:
    """What the run directory shows of a stream (read-only): state version, blocks committed/planned, the current
    block's tasks with their observable phase (`staged`, `running` with the latest work entry, `queued`), the last
    commit time."""
    out = Path(out_dir)
    res: dict[str, Any] = {"state_version": None, "blocks_committed": 0, "blocks_planned": None, "current_block": None,
                           "last_commit_at": None}
    cur = out / "state" / "CURRENT"
    if cur.is_file():
        name = cur.read_text(encoding="utf-8").strip()
        res["state_version"] = name
        meta = _read_json(out / "state" / name / "commit.json") or {}
        res["blocks_committed"] = int(meta.get("blocks_committed") or 0)
        try:
            res["last_commit_at"] = _now_iso((out / "state" / name / "commit.json").stat().st_mtime)
        except OSError:
            pass
    d = _read_json(out / "stream.json")
    if d is not None:
        blocks = list(d.get("blocks") or ())
        res["blocks_planned"] = len(blocks)
        i = res["blocks_committed"]
        if i < len(blocks):
            blk = blocks[i]
            bid = str(blk.get("block_id"))
            tasks: dict[str, Any] = {}
            for t in blk.get("tasks") or ():
                tid = str(t.get("task_id"))
                if (out / "blocks" / bid / "staging" / f"{tid}.json").is_file():
                    tasks[tid] = {"phase": "staged"}
                    continue
                tdir = out / "blocks" / bid / "work" / re.sub(r"[^A-Za-z0-9_.-]+", "_", tid)
                attempts = sorted(tdir.glob("attempt-*"), key=lambda p: int(p.name.split("-")[-1]) if p.name.split("-")[-1].isdigit() else 0)
                if not attempts:
                    tasks[tid] = {"phase": "queued"}
                    continue
                latest, mtime = "", 0.0
                for p in [*attempts[-1].iterdir(), *(q for c in attempts[-1].iterdir() if c.is_dir() for q in c.iterdir())]:
                    try:
                        m = p.stat().st_mtime
                    except OSError:
                        continue
                    if m >= mtime:
                        latest, mtime = p.relative_to(attempts[-1]).as_posix(), m
                tasks[tid] = {"phase": "running", "attempt": attempts[-1].name, "latest": latest,
                              "latest_age_s": round(time.time() - mtime, 1) if mtime else None}
            res["current_block"] = {"index": i + 1, "block_id": bid, "tasks": tasks,
                                    "snapshot_taken": (out / "blocks" / bid / "snapshot.json").is_file()}
    return res


class Heartbeat:
    """`heartbeat.json`, rewritten atomically every `interval_s` from a daemon thread (decision K)."""

    def __init__(self, out_dir: Path, info_fn: Callable[[], Mapping[str, Any]] | None = None, *,
                 interval_s: float = HEARTBEAT_INTERVAL_S) -> None:
        self.out_dir = Path(out_dir)
        self.info_fn = info_fn
        self.interval_s = float(interval_s)
        self.started_at = time.time()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.writes = 0

    def payload(self, state: str = "running") -> dict[str, Any]:
        now = time.time()
        body: dict[str, Any] = {
            "schema": "evoh.heartbeat/v1", "pid": os.getpid(), "host": socket.gethostname(), "state": state,
            "started_at": _now_iso(self.started_at), "updated_at": _now_iso(now), "updated_at_epoch": now,
            "interval_s": self.interval_s, "stale_after_s": HEARTBEAT_STALE_S,
        }
        try:
            body.update(observe_stream(self.out_dir))
        except Exception as exc:  # noqa: BLE001 - a heartbeat never fails the run
            body["observe_error"] = f"{type(exc).__name__}: {exc}"[:300]
        if self.info_fn is not None:
            try:
                body.update(dict(self.info_fn()))
            except Exception as exc:  # noqa: BLE001
                body["info_error"] = f"{type(exc).__name__}: {exc}"[:300]
        return body

    def beat(self, state: str = "running") -> None:
        try:
            atomic_write_json(self.out_dir / "heartbeat.json", self.payload(state))
            self.writes += 1
        except OSError:
            pass

    def _signature(self) -> tuple[float, ...]:
        out = []
        for p in (self.out_dir / "stream.json", self.out_dir / "state" / "CURRENT"):
            try:
                out.append(p.stat().st_mtime)
            except OSError:
                out.append(0.0)
        return tuple(out)

    def _loop(self) -> None:
        # Every `interval_s`, and early (checked every 2 s) when the definition or the current version changes.
        last, sig = time.monotonic(), self._signature()
        while not self._stop.wait(min(2.0, self.interval_s)):
            now_sig = self._signature()
            if time.monotonic() - last >= self.interval_s or now_sig != sig:
                self.beat()
                last, sig = time.monotonic(), now_sig

    def start(self) -> "Heartbeat":
        self.beat()
        self._thread = threading.Thread(target=self._loop, name="evoh-heartbeat", daemon=True)
        self._thread.start()
        return self

    def stop(self, state: str = "exited") -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.beat(state)


class StopRequest(threading.Event):
    """Set by SIGTERM/SIGHUP in the stream process; `signum` is the signal received."""

    signum: int | None = None


@dataclass
class StreamProcess:
    """The stream process's stop request and heartbeat (`stream_process`)."""

    stop: StopRequest
    heartbeat: Heartbeat | None = None
    info: dict[str, Any] = field(default_factory=dict)
    spend_fn: Callable[[], float] | None = None

    @property
    def signum(self) -> int | None:
        return self.stop.signum


@contextmanager
def stream_process(out_dir: Path, *, cap_usd: float | None = None, interval_s: float = HEARTBEAT_INTERVAL_S,
                   heartbeat: bool = True) -> Iterator[StreamProcess]:
    """SIGTERM/SIGHUP handling and the heartbeat of a stream process (decision K).

    On a signal: the stop request is set (`BlockFrozenStreamRunner.stop_event`), no new gateway or episode process
    starts and the running ones are terminated in the background. Handlers are installed only in the main thread and
    restored afterwards (the shutdown flag is cleared then, so a later command in the same process can start gateways).
    """
    from . import gateway

    stop = StopRequest()
    proc = StreamProcess(stop=stop)

    def handler(signum: int, _frame: Any) -> None:
        if stop.signum is None:
            stop.signum = signum
        stop.set()
        gateway.request_shutdown()
        threading.Thread(target=gateway.terminate_live_processes, name="evoh-stop-gateways", daemon=True).start()

    saved: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP):
            saved[sig] = signal.signal(sig, handler)

    def info() -> dict[str, Any]:
        spend = None
        if proc.spend_fn is not None:
            try:
                spend = round(float(proc.spend_fn()), 6)
            except Exception:  # noqa: BLE001
                spend = None
        return {**proc.info, "spend_usd": spend, "cap_usd": cap_usd, "stop_requested": stop.is_set(),
                "stop_signal": signal.Signals(stop.signum).name if stop.signum else None}

    try:
        if heartbeat:
            proc.heartbeat = Heartbeat(out_dir, info, interval_s=interval_s)
        yield proc
    finally:
        if proc.heartbeat is not None and proc.heartbeat._thread is not None:
            proc.heartbeat.stop("interrupted" if stop.is_set() else "exited")
        if stop.is_set():
            gateway.terminate_live_processes()
        for sig, old in saved.items():
            signal.signal(sig, old)
        gateway.reset_shutdown()


# ── supervisor ───────────────────────────────────────────────────────────────────────────────


def _marker(out_dir: Path) -> tuple[str | None, dict[str, Any]]:
    out = Path(out_dir)
    if (out / COMPLETE).is_file():
        return COMPLETE, _read_json(out / COMPLETE) or {}
    if (out / STOPPED).is_file():
        return STOPPED, _read_json(out / STOPPED) or {}
    return None, {}


def _write_marker(out_dir: Path, name: str, body: Mapping[str, Any]) -> None:
    atomic_write_json(Path(out_dir) / name, {"marker": name, "at": _now_iso(), **dict(body)})


class _Log:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, msg: str) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"{_now_iso()} [supervisor {os.getpid()}] {msg}\n")


def eval_units_done(out_dir: Path) -> int:
    """Units of an evaluation directory whose current state is a finished unit: the last row of the unit in
    `runs.jsonl` (`evoh eval run`, `core.frozen_eval`: `completed` or `infra_error`) or `probe_runs.jsonl` (`evoh eval
    probe run`, `core.lid_probe`: also `abstained` and `skipped`); refusals and spend-capped units ran nothing. A torn
    final line is skipped."""
    last: dict[str, str] = {}
    for name in ("runs.jsonl", "probe_runs.jsonl"):
        path = Path(out_dir) / name
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("unit_key"):
                last[f"{name}:{row['unit_key']}"] = str(row.get("status") or "")
    return sum(1 for s in last.values() if s in ("completed", "infra_error", "abstained", "skipped"))


# What the restart policy counts as progress between attempts, and the name its records give the count.
PROGRESS_KINDS: Mapping[str, str] = {"blocks": "blocks_committed", "eval_units": "eval_units_done"}


def run_progress(out_dir: Path, kind: str = "blocks") -> int:
    """Committed blocks of a stream (`blocks`), or the finished units of an evaluation directory (`eval_units`)."""
    if kind not in PROGRESS_KINDS:
        raise ValueError(f"unknown progress kind {kind!r}; expected one of {sorted(PROGRESS_KINDS)}")
    return eval_units_done(out_dir) if kind == "eval_units" else int(observe_stream(out_dir)["blocks_committed"] or 0)


def supervise(out_dir: Path, cmd: Sequence[str], *, restart_delay_s: float = RESTART_DELAY_S,
              max_crashes: int = MAX_CRASHES_WITHOUT_PROGRESS, cwd: Path | None = None,
              env: Mapping[str, str] | None = None, progress: str = "blocks") -> int:
    """Run `cmd` (the stream command without `--detach`) under the restart policy; returns 0 on COMPLETE, 1 on STOPPED.

    A crash is without progress unless `run_progress(out, progress)` grew during the attempt: committed blocks for a
    stream, finished units for an evaluation (`progress="eval_units"`)."""
    out = Path(out_dir)
    label = PROGRESS_KINDS[progress]
    # Stream records keep their historical keys; evaluation records name their unit counts.
    before_key, after_key = ("blocks_before", "blocks_after") if progress == "blocks" else ("units_before", "units_after")
    unit = "blocks committed" if progress == "blocks" else "units finished"
    (out / "logs").mkdir(parents=True, exist_ok=True)
    log = _Log(out / "logs" / "supervisor.log")
    atomic_write_text(out / "run.pid", f"{os.getpid()}\n")
    stop_reason: dict[str, Any] = {}
    child: dict[str, subprocess.Popen[Any] | None] = {"proc": None}

    def on_signal(signum: int, _frame: Any) -> None:
        if not stop_reason:
            req = _read_json(out / "STOP_REQUESTED") or {}
            stop_reason.update(reason=str(req.get("reason") or "signal"), signal=signal.Signals(signum).name,
                               requested_by=req.get("requested_by"))
        p = child["proc"]
        if p is not None and p.poll() is None:
            try:
                p.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)

    status: dict[str, Any] = {"schema": "evoh.run_status/v1", "supervisor_pid": os.getpid(), "pgid": os.getpgid(0),
                              "host": socket.gethostname(), "cmd": list(cmd), "cwd": str(cwd or os.getcwd()),
                              "started_at": _now_iso(), "attempts": [], "crashes_without_progress": 0,
                              "restart_delay_s": restart_delay_s, "max_crashes": max_crashes}
    prior = _read_json(out / "status.json")
    if prior and prior.get("attempts"):
        status["previous_supervisors"] = [*list(prior.get("previous_supervisors") or ()),
                                          {k: prior.get(k) for k in ("supervisor_pid", "started_at", "state", "stopped")}]

    def save(state: str, **extra: Any) -> None:
        status.update(state=state, updated_at=_now_iso(), **extra)
        atomic_write_json(out / "status.json", status)

    def finish(name: str, body: Mapping[str, Any]) -> int:
        _write_marker(out, name, body)
        save("complete" if name == COMPLETE else "stopped", **({"stopped": dict(body)} if name == STOPPED else {}))
        log(f"{name}: {json.dumps(dict(body), sort_keys=True)}")
        try:
            (out / "STOP_REQUESTED").unlink()
        except FileNotFoundError:
            pass
        return 0 if name == COMPLETE else 1

    log(f"supervising: {' '.join(cmd)}")
    crashes = 0
    attempt = 0
    while True:
        if stop_reason:
            return finish(STOPPED, {**stop_reason, "detail": "stop requested before the attempt"})
        attempt += 1
        source_digest = write_code_identity(out)
        before = run_progress(out, progress)
        rec: dict[str, Any] = {"attempt": attempt, "started_at": _now_iso(), before_key: before, "source_digest": source_digest}
        with (out / "logs" / "stream.log").open("a", encoding="utf-8") as fh:
            fh.write(f"\n=== {_now_iso()} attempt {attempt} (supervisor {os.getpid()}) ===\n")
            fh.flush()
            proc = subprocess.Popen(list(cmd), cwd=str(cwd) if cwd else None, env=dict(env) if env is not None else None,
                                    stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT)
            child["proc"] = proc
            rec["child_pid"] = proc.pid
            status["attempts"].append(rec)
            save("running", child_pid=proc.pid)
            log(f"attempt {attempt}: started stream pid {proc.pid} ({before} {unit})")
            if stop_reason:  # a signal that arrived while starting
                proc.send_signal(signal.SIGTERM)
            rc = proc.wait()
            child["proc"] = None
        after = run_progress(out, progress)
        rec.update({"ended_at": _now_iso(), "exit_code": rc, after_key: after})
        log(f"attempt {attempt}: stream exited {rc} ({after} {unit})")
        if stop_reason:
            rec["classification"] = "stopped"
            return finish(STOPPED, {**stop_reason, "exit_code": rc, label: after})
        if rc == EXIT_OK:
            rec["classification"] = "complete"
            return finish(COMPLETE, {"exit_code": rc, "attempts": attempt, label: after})
        if rc in STOP_EXIT_CODES:
            rec["classification"] = STOP_EXIT_CODES[rc]
            return finish(STOPPED, {"reason": STOP_EXIT_CODES[rc], "exit_code": rc, label: after,
                                    "last_log_line": last_log_line(out)})
        rec["classification"] = "crash"
        crashes = 0 if after > before else crashes + 1
        status["crashes_without_progress"] = crashes
        if crashes >= max_crashes:
            return finish(STOPPED, {"reason": "crash_loop", "exit_code": rc, "crashes_without_progress": crashes,
                                    label: after, "last_log_line": last_log_line(out)})
        save("waiting_restart", restart_at=_now_iso(time.time() + restart_delay_s))
        log(f"crash ({crashes} without {'a new committed block' if progress == 'blocks' else 'a newly finished unit'}); "
            f"resuming in {restart_delay_s:.0f} s")
        deadline = time.monotonic() + restart_delay_s
        while time.monotonic() < deadline and not stop_reason:
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))


def last_log_line(out_dir: Path, *, name: str = "stream.log", max_chars: int = 300) -> str | None:
    path = Path(out_dir) / "logs" / name
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 16384))
            lines = [ln for ln in fh.read().decode("utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return None
    return lines[-1][:max_chars] if lines else None


def _supervisor_pid(out_dir: Path) -> int | None:
    try:
        return int((Path(out_dir) / "run.pid").read_text(encoding="utf-8").strip().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _running_supervisor(out_dir: Path) -> int | None:
    pid = _supervisor_pid(out_dir)
    st = _read_json(Path(out_dir) / "status.json") or {}
    if pid and pid_alive(pid) and st.get("host", socket.gethostname()) == socket.gethostname() and st.get("state") not in ("complete", "stopped"):
        return pid
    return None


def start_supervisor(out_dir: Path, cmd: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None,
                     restart_delay_s: float = RESTART_DELAY_S, max_crashes: int = MAX_CRASHES_WITHOUT_PROGRESS,
                     wait_s: float = 15.0, progress: str = "blocks") -> dict[str, Any]:
    """Start `python -m core.runs supervise` for `cmd` in its own session; returns once `run.pid` names it. `progress`
    is the restart policy's progress measure (`run_progress`; streams keep the default)."""
    if progress not in PROGRESS_KINDS:
        raise ValueError(f"unknown progress kind {progress!r}; expected one of {sorted(PROGRESS_KINDS)}")
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "logs").mkdir(exist_ok=True)
    marker, body = _marker(out)
    if marker == COMPLETE:
        return {"status": "complete", "out_dir": str(out), "marker": body, "detail": "already COMPLETE; nothing to do"}
    running = _running_supervisor(out)
    if running:
        return {"status": "refused", "out_dir": str(out), "supervisor_pid": running,
                "error": f"a supervisor (pid {running}) is already running this directory"}
    if marker == STOPPED:
        st = _read_json(out / "status.json") or {}
        st["previous_stops"] = [*list(st.get("previous_stops") or ()), body]
        atomic_write_json(out / "status.json", st)
        (out / STOPPED).unlink()
    try:
        (out / "run.pid").unlink()
    except FileNotFoundError:
        pass
    run_env = python_child_env(env)
    sup = python_module_argv("core.runs", "supervise", "--out-dir", str(out), "--restart-delay", str(restart_delay_s),
                             "--max-crashes", str(max_crashes), "--cwd", str(cwd or os.getcwd()),
                             *(("--progress", progress) if progress != "blocks" else ()), "--", *cmd)
    with (out / "logs" / "supervisor.log").open("a", encoding="utf-8") as log:
        proc = subprocess.Popen(sup, cwd=str(PACKAGE_ROOT), env=run_env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline and _supervisor_pid(out) != proc.pid:
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    return {"status": "detached", "out_dir": str(out), "supervisor_pid": proc.pid, "pgid": proc.pid,
            "logs": {"stream": str(out / "logs" / "stream.log"), "supervisor": str(out / "logs" / "supervisor.log")},
            "status_command": f"evoh runs status {out}", "stop_command": f"evoh runs stop {out}"}


def argv_from_namespace(parser: argparse.ArgumentParser, args: argparse.Namespace, *, skip: Sequence[str] = ()) -> list[str]:
    """The optional arguments of `args` that differ from `parser`'s defaults, as command-line flags."""
    out: list[str] = []
    for act in parser._actions:  # noqa: SLF001 - argparse has no public action list
        if not act.option_strings or act.dest in skip or isinstance(act, argparse._HelpAction):  # noqa: SLF001
            continue
        val = getattr(args, act.dest, act.default)
        if val is None or val == act.default:
            continue
        flag = max(act.option_strings, key=len)
        if isinstance(act, argparse._StoreTrueAction):  # noqa: SLF001
            out.append(flag)
        elif isinstance(act, argparse._AppendAction):  # noqa: SLF001
            for v in val:
                out += [flag, str(v)]
        else:
            out += [flag, str(val)]
    return out


def detach_stream(args: argparse.Namespace, cfg: Any, parser: argparse.ArgumentParser) -> int:
    """`evoh stream ... --detach`: resolve the run directory (default `<runs_root>/<--name>`), require it on disk,
    and start the supervisor running the same stream command without `--detach`."""
    from .paths import runs_root

    if args.out_dir:
        out = Path(args.out_dir).expanduser().resolve()
    else:
        name = args.name or f"{args.arm}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
        if "/" in name or name in (".", ".."):
            raise SystemExit(f"--name {name!r} must be a plain directory name")
        out = (runs_root(cfg) / name).resolve()
    fstype = check_on_disk(out)
    args.out_dir = str(out)
    argv = ["stream", *argv_from_namespace(parser, args, skip=("detach", "name"))]
    marker, body = _marker(out)
    if marker == COMPLETE:
        print(json.dumps({"status": "complete", "out_dir": str(out), "marker": body, "detail": "already COMPLETE; nothing to do"},
                         indent=2, sort_keys=True))
        return EXIT_OK
    # Fail fast in the foreground: the same command's plan (configuration, task supply, toolchain) must succeed.
    # The stream keeps the operator's working directory (relative flags and the repository config layer), and
    # `-P` keeps that directory off `sys.path` (C1).
    env = python_child_env()
    pre = subprocess.run(python_module_argv("core.cli", *argv, "--dry-run"), cwd=str(Path.cwd()), env=env,
                         capture_output=True, text=True, timeout=900)
    if pre.returncode != 0:
        print(json.dumps({"status": "refused", "out_dir": str(out), "error": "the stream's plan (--dry-run) failed; nothing was started",
                          "detail": (pre.stderr or pre.stdout)[-2000:]}, indent=2, sort_keys=True))
        return EXIT_REFUSED
    try:
        planned = {t["task_id"] for t in json.loads(pre.stdout).get("tasks") or ()}
    except (ValueError, AttributeError):
        planned = set()
    missing = sorted(set(args.task or ()) - planned)
    if missing or (not planned and getattr(args, "close_partial", None) is None):
        print(json.dumps({"status": "refused", "out_dir": str(out), "error": "no runnable DEV tasks" if not planned else
                          f"requested tasks are not runnable DEV tasks: {missing}", "detail": pre.stdout[-2000:]},
                         indent=2, sort_keys=True))
        return EXIT_REFUSED
    res = start_supervisor(out, python_module_argv("core.cli", *argv), cwd=Path.cwd())
    res["filesystem"] = fstype
    print(json.dumps(res, indent=2, sort_keys=True))
    return EXIT_OK if res["status"] in ("detached", "complete") else EXIT_REFUSED


# ── status, stop, list ───────────────────────────────────────────────────────────────────────


def run_status(out_dir: Path) -> dict[str, Any]:
    """Everything `evoh runs status` reports (read-only)."""
    out = Path(out_dir).resolve()
    marker, body = _marker(out)
    hb = _read_json(out / "heartbeat.json") or {}
    st = _read_json(out / "status.json") or {}
    sup = _supervisor_pid(out)
    age = heartbeat_age(out)
    obs = observe_stream(out)
    stream_pid = hb.get("pid")
    stream_alive = pid_alive(stream_pid) if hb.get("host") in (None, socket.gethostname()) else None
    sup_alive = pid_alive(sup)
    if marker == COMPLETE:
        state = "complete"
    elif marker == STOPPED:
        state = "stopped"
    elif stream_alive and age is not None and age < HEARTBEAT_STALE_S:
        state = "running"
    elif stream_alive:
        state = "running (heartbeat stale)"
    elif sup_alive and st.get("state") == "waiting_restart":
        state = "waiting_restart"
    elif sup_alive:
        state = "starting"
    else:
        state = "not running (no marker)"
    return {
        "out_dir": str(out), "state": state, "marker": marker, "marker_detail": body or None,
        "supervisor": {"pid": sup, "alive": sup_alive, "state": st.get("state"), "attempts": len(st.get("attempts") or ()),
                       "crashes_without_progress": st.get("crashes_without_progress")},
        "stream": {"pid": stream_pid, "alive": stream_alive, "host": hb.get("host")},
        "heartbeat": {"age_s": None if age is None else round(age, 1), "fresh": age is not None and age < HEARTBEAT_STALE_S,
                      "stale_after_s": HEARTBEAT_STALE_S, "state": hb.get("state"), "updated_at": hb.get("updated_at"),
                      "current_block": hb.get("current_block"), "stop_requested": hb.get("stop_requested")},
        "blocks": {"committed": obs["blocks_committed"], "planned": obs["blocks_planned"], "state_version": obs["state_version"],
                   "last_commit_at": obs["last_commit_at"]},
        "current_block": obs["current_block"],
        "spend": {"usd": hb.get("spend_usd"), "cap_usd": hb.get("cap_usd")},
        "last_log_line": last_log_line(out),
        "code": (out / "code_rev.txt").read_text(encoding="utf-8").strip().splitlines()[:2] if (out / "code_rev.txt").is_file() else None,
    }


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Only zombies left (e.g. children of this process) count as gone.
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                stat = (d / "stat").read_text()
            except OSError:
                continue
            rest = stat.rsplit(")", 1)[-1].split()
            if len(rest) > 2 and rest[2] == str(pgid) and rest[0] != "Z":
                return True
    return False


def stop_run(out_dir: Path, *, grace_s: float = STOP_GRACE_S, reason: str = "operator") -> dict[str, Any]:
    """SIGTERM to the supervisor's process group, `grace_s` to finish, then SIGKILL; `STOPPED` with `reason`."""
    out = Path(out_dir).resolve()
    marker, body = _marker(out)
    sup = _supervisor_pid(out)
    if marker is not None and not (sup and pid_alive(sup)):
        return {"out_dir": str(out), "status": "already-" + marker.lower(), "marker": body}
    atomic_write_json(out / "STOP_REQUESTED", {"reason": reason, "requested_by": os.getpid(), "at": _now_iso()})
    pgid: int | None = None
    if sup and pid_alive(sup):
        try:
            pgid = os.getpgid(sup)
        except ProcessLookupError:
            pgid = None
    hb = _read_json(out / "heartbeat.json") or {}
    stream_pid = hb.get("pid") if hb.get("host") in (None, socket.gethostname()) else None
    sent: list[str] = []
    if pgid is not None:
        os.killpg(pgid, signal.SIGTERM)
        sent.append(f"SIGTERM to process group {pgid}")
    elif stream_pid and pid_alive(stream_pid):
        os.kill(int(stream_pid), signal.SIGTERM)  # a stream without a supervisor
        sent.append(f"SIGTERM to stream pid {stream_pid}")
    deadline = time.monotonic() + grace_s
    escalated = False

    def alive() -> bool:
        return (pgid is not None and _group_alive(pgid)) or bool(stream_pid and pid_alive(stream_pid))

    while alive() and time.monotonic() < deadline:
        time.sleep(0.2)
    if alive():
        escalated = True
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
                sent.append(f"SIGKILL to process group {pgid}")
            except ProcessLookupError:
                pass
        if stream_pid and pid_alive(stream_pid):
            try:
                os.kill(int(stream_pid), signal.SIGKILL)
                sent.append(f"SIGKILL to stream pid {stream_pid}")
            except ProcessLookupError:
                pass
        time.sleep(0.5)
    if not (out / STOPPED).is_file() or escalated:
        _write_marker(out, STOPPED, {"reason": reason, "escalated_to_sigkill": escalated, "signals": sent,
                                     "blocks_committed": observe_stream(out)["blocks_committed"]})
    try:
        (out / "STOP_REQUESTED").unlink()
    except FileNotFoundError:
        pass
    return {"out_dir": str(out), "status": "stopped", "signals": sent, "escalated_to_sigkill": escalated,
            "marker": _read_json(out / STOPPED)}


def list_runs(root: Path) -> list[dict[str, Any]]:
    rows = []
    root = Path(root)
    if not root.is_dir():
        return rows
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if not any((d / n).exists() for n in ("run.pid", "heartbeat.json", "stream.json", COMPLETE, STOPPED)):
            continue
        s = run_status(d)
        rows.append({"name": d.name, "out_dir": s["out_dir"], "state": s["state"], "blocks": s["blocks"],
                     "spend": s["spend"], "heartbeat_age_s": s["heartbeat"]["age_s"],
                     "stopped_reason": (s["marker_detail"] or {}).get("reason") if s["marker"] == STOPPED else None})
    return rows


# ── commands ─────────────────────────────────────────────────────────────────────────────────


def _cmd_status(args: argparse.Namespace) -> int:
    out = Path(args.dir)
    if not out.is_dir():
        raise SystemExit(f"{out} is not a directory")
    print(json.dumps(run_status(out), indent=2, sort_keys=True, default=str))
    return 0


def _cmd_stop(args: argparse.Namespace) -> int:
    out = Path(args.dir)
    if not out.is_dir():
        raise SystemExit(f"{out} is not a directory")
    print(json.dumps(stop_run(out, grace_s=float(args.grace)), indent=2, sort_keys=True, default=str))
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    from .config import ConfigError, load_config
    from .paths import runs_root

    if args.root:
        root = Path(args.root)
    else:
        try:
            cfg = load_config(Path(args.config) if args.config else None, isolated=True if args.isolated_config else None)
        except ConfigError as exc:
            raise SystemExit(f"configuration: {exc}") from None
        root = runs_root(cfg)
    print(json.dumps({"root": str(root.resolve()), "runs": list_runs(root)}, indent=2, sort_keys=True, default=str))
    return 0


def add_runs_commands(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("runs", help="Detached runs (decision K): status, stop, list")
    rsub = p.add_subparsers(dest="runs_cmd", required=True)
    s = rsub.add_parser("status", help="heartbeat, liveness, marker, last log line, blocks, spend (read-only)")
    s.add_argument("dir")
    s.set_defaults(func=_cmd_status)
    t = rsub.add_parser("stop", help="SIGTERM to the supervisor's process group, grace, then SIGKILL; marks STOPPED (operator)")
    t.add_argument("dir")
    t.add_argument("--grace", type=float, default=STOP_GRACE_S, help=f"seconds before SIGKILL (default {STOP_GRACE_S:.0f})")
    t.set_defaults(func=_cmd_stop)
    ls = rsub.add_parser("list", help="runs under [paths] runs_root (or --root)")
    ls.add_argument("--root", default=None)
    ls.add_argument("--config", default=None, metavar="FILE")
    ls.add_argument("--isolated-config", action="store_true")
    ls.set_defaults(func=_cmd_list)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.runs")
    sub = ap.add_subparsers(dest="subcmd", required=True)
    sp = sub.add_parser("supervise", help="run a command under the restart policy (started by `evoh stream --detach`)")
    sp.add_argument("--out-dir", required=True)
    sp.add_argument("--restart-delay", type=float, default=RESTART_DELAY_S)
    sp.add_argument("--max-crashes", type=int, default=MAX_CRASHES_WITHOUT_PROGRESS)
    sp.add_argument("--cwd", default=None)
    sp.add_argument("--progress", default="blocks", choices=sorted(PROGRESS_KINDS),
                    help="what counts as progress between attempts: committed blocks (streams) or finished evaluation units")
    sp.add_argument("command", nargs=argparse.REMAINDER)
    add_runs_commands(sub)
    a = ap.parse_args(argv)
    if a.subcmd == "supervise":
        cmd = list(a.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            raise SystemExit("supervise: no command given (after --)")
        return supervise(Path(a.out_dir), cmd, restart_delay_s=a.restart_delay, max_crashes=a.max_crashes,
                         cwd=Path(a.cwd) if a.cwd else None, progress=a.progress)
    return int(a.func(a))


if __name__ == "__main__":
    raise SystemExit(main())
