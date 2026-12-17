"""OpenCode v2.4.4 single-gateway client, private service launcher, and episode controller (§12, §13).

Provides:
- `OpenCodeGatewayService`: launches an isolated private `opencode serve` v2.4.4 process
  (clean temp XDG state/config, pinned local `evoh-gateway` plugin path, `compaction.background: false`,
  explicit `external_directory: deny`), optionally inside Bubblewrap.
- `GatewayClient`: HTTP client for OpenCode v2.4.4 REST & Plugin RPC (`/api/rpc/evoh/*`),
  managing role sessions `(role, model, variant)`, exact-input `session.generate`,
  and zero-provider-spend record/replay rules.
- `run_episode`: extended unattended CLI runner (configurable `--agent`, process-group wall
  timeout, permission/form monitor, direct-file `stdout.jsonl` capture, and `BudgetLedger`
  reservations).
- Process lifetime (decision K): every `opencode serve` and `opencode run` process starts in its own
  session from one long-lived spawner thread with PR_SET_PDEATHSIG (it dies with the harness process,
  even on SIGKILL), and is registered: `request_shutdown()` refuses new ones and
  `terminate_live_processes()` stops the running ones (SIGTERM/SIGHUP handling of `evoh stream`).
  Missing provider credentials raise `ProviderAuthError` at once (a stream stops; restarts cannot help).
"""
from __future__ import annotations

import base64
from concurrent.futures import Future
import ctypes
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid
import warnings

from .artifacts import read_artifact_text, resolve_artifact
from .replay_privacy import public_response_headers
from .config import ModelRef, ResolvedConfig
from .ledger import BudgetLedger, ObservableUnits, ReservationState
from .projection import ProjectedTrace, project_cli_file


DEFAULT_PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin"
DEFAULT_OPENCODE_BIN = Path(
    os.environ.get("OPENCODE_BIN")
    or shutil.which("opencode")
    or str(Path.home() / ".npm-packages" / "bin" / "opencode")
).resolve()


DEFAULT_SEED_PROVIDERS: tuple[str, ...] = ("github-copilot",)


# ── process lifetime (decision K): gateway and episode processes die with the harness process ───────────────

PR_SET_PDEATHSIG = 1  # <linux/prctl.h>


class ProviderAuthError(RuntimeError):
    """The provider credentials a gateway needs are missing or not authorized (a stream stops; no restart helps)."""


class GatewayShutdown(RuntimeError):
    """The process is shutting down (SIGTERM/SIGHUP): no new gateway or episode process is started."""


_SHUTDOWN = threading.Event()
_LIVE_LOCK = threading.Lock()
_LIVE: dict[int, subprocess.Popen[Any]] = {}


def _die_with_parent_preexec(sig: int = signal.SIGKILL) -> Callable[[], None] | None:
    """A `preexec_fn` that sets PR_SET_PDEATHSIG (Linux): the child gets `sig` when its parent goes away.

    The kernel ties the signal to the THREAD that forked the child, so every gateway and episode process is started
    from one long-lived spawner thread (`_spawn`), which ends only with the process. A parent that is already gone
    when the child runs this (the race before prctl) makes the child exit at once.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError):
        return None
    parent = os.getpid()

    def preexec() -> None:
        prctl(PR_SET_PDEATHSIG, int(sig), 0, 0, 0)
        if os.getppid() != parent:
            os._exit(1)

    return preexec


class _Spawner:
    """One daemon thread that starts every gateway and episode subprocess (see `_die_with_parent_preexec`)."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[Future[Any], tuple[Any, ...], dict[str, Any]]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def popen(self, *args: Any, **kw: Any) -> subprocess.Popen[Any]:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="evoh-process-spawner", daemon=True)
                self._thread.start()
        fut: Future[Any] = Future()
        self._queue.put((fut, args, kw))
        return fut.result()

    def _loop(self) -> None:
        while True:
            fut, args, kw = self._queue.get()
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(subprocess.Popen(*args, **kw))
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                fut.set_exception(exc)


_SPAWNER = _Spawner()


def _spawn(cmd: Sequence[str], **kw: Any) -> subprocess.Popen[Any]:
    """Start a process in its own session that dies with this process (PR_SET_PDEATHSIG) and is registered, so a
    shutdown (`terminate_live_processes`) reaches it. Refused once a shutdown was requested."""
    if _SHUTDOWN.is_set():
        raise GatewayShutdown(f"shutting down: not starting {Path(str(cmd[0])).name}")
    preexec = _die_with_parent_preexec()
    proc = _SPAWNER.popen(list(cmd), start_new_session=True, **({"preexec_fn": preexec} if preexec else {}), **kw)
    with _LIVE_LOCK:
        _LIVE[proc.pid] = proc
    return proc


def _forget(proc: subprocess.Popen[Any] | None) -> None:
    if proc is not None:
        with _LIVE_LOCK:
            _LIVE.pop(proc.pid, None)


def request_shutdown() -> None:
    """No new gateway or episode process starts after this (SIGTERM/SIGHUP handling)."""
    _SHUTDOWN.set()


def shutdown_requested() -> bool:
    return _SHUTDOWN.is_set()


def reset_shutdown() -> None:
    """Allow processes to start again (a command that handled a stop request and returned, e.g. in tests)."""
    _SHUTDOWN.clear()


def live_process_pids() -> list[int]:
    with _LIVE_LOCK:
        return sorted(pid for pid, p in _LIVE.items() if p.poll() is None)


def terminate_live_processes(grace_s: float = 5.0) -> list[int]:
    """SIGTERM every registered gateway/episode process group, SIGKILL what is left after `grace_s`; returns the pids."""
    with _LIVE_LOCK:
        procs = [p for p in _LIVE.values() if p.poll() is None]
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.monotonic() + max(0.0, grace_s)
    for p in procs:
        try:
            p.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=3)
            except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
                pass
    return sorted(p.pid for p in procs)


def configured_seed_providers(cfg: ResolvedConfig | None = None) -> tuple[str, ...]:
    """The provider credentials an isolated gateway seeds: `[runtime] seed_providers` of the resolved configuration
    (`load_config`), default `["github-copilot"]`."""
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    raw = (cfg.runtime or {}).get("seed_providers", list(DEFAULT_SEED_PROVIDERS))
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise ValueError(f"[runtime] seed_providers must be a list of provider ids, got {raw!r}")
    return tuple(dict.fromkeys(x.strip() for x in raw))


def seed_provider_credentials(state_root: Path, *, providers: Sequence[str] | None = None,
                              host_db_path: Path | None = None) -> dict[str, Any]:
    """Copy only the credential rows of `providers` (default: `configured_seed_providers()`) into an initialized
    isolated XDG DB (never host sessions/settings). Every provider must have a row."""
    wanted = tuple(providers) if providers is not None else configured_seed_providers()
    if not wanted:
        return {"integration": "", "integrations": [], "rows": 0, "dst_db": None}
    label = ", ".join(wanted)
    src_db = host_db_path or (Path.home() / ".local" / "share" / "opencode" / "opencode.db")
    if not src_db.is_file():
        raise ProviderAuthError(f"Host OpenCode DB not found at {src_db}; cannot seed {label} credentials")
    dst_db = Path(state_root) / "data" / "opencode" / "opencode.db"
    if not dst_db.is_file():
        raise RuntimeError(f"Isolated OpenCode DB not initialized at {dst_db}; start server once first")

    host = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    try:
        marks = ",".join("?" for _ in wanted)
        rows = host.execute(f"SELECT * FROM credential WHERE integration_id IN ({marks})", wanted).fetchall()
        columns = [r[1] for r in host.execute("PRAGMA table_info(credential)")]
    finally:
        host.close()
    found = {row[columns.index("integration_id")] for row in rows} if "integration_id" in columns else set()
    missing = [p for p in wanted if p not in found]
    if not rows or missing:
        raise ProviderAuthError(f"No authorized {', '.join(missing or wanted)} credential row found in host OpenCode DB")

    target = sqlite3.connect(str(dst_db))
    try:
        for row in rows:
            vals = list(row)
            if "label" in columns:
                vals[columns.index("label")] = "EvoH isolated gateway credential"
            placeholders = ",".join("?" for _ in columns)
            target.execute(
                f"INSERT OR REPLACE INTO credential ({','.join(columns)}) VALUES ({placeholders})",
                vals,
            )
        target.commit()
    finally:
        target.close()
    os.chmod(dst_db, 0o600)
    return {"integration": label, "integrations": list(wanted), "rows": len(rows), "dst_db": str(dst_db)}


def seed_copilot_credentials(state_root: Path, *, host_db_path: Path | None = None,
                             providers: Sequence[str] | None = None) -> dict[str, Any]:
    """Seed the configured provider credentials (`[runtime] seed_providers`; by default only `github-copilot`).

    The historical name; the gateway service calls it on start (`seed_copilot=True`)."""
    return seed_provider_credentials(state_root, providers=providers, host_db_path=host_db_path)


def episode_reported_cost(stdout_jsonl: Path) -> float:
    """The cost an episode's streaming log (`opencode run --format json`) reported for its finished steps."""
    path = Path(stdout_jsonl)
    if not path.is_file():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = ev.get("part") if isinstance(ev, dict) and isinstance(ev.get("part"), dict) else {}
        if ev.get("type") == "step_finish" and isinstance(part.get("cost"), (int, float)):
            total += float(part["cost"])
    return round(total, 6)


def scrub_stale_credentials(root: Path) -> list[dict[str, Any]]:
    """Scrub seeded credentials from every isolated gateway DB under `root` (`<state>/data/opencode/opencode.db`).

    A gateway scrubs its own DB when it stops; a crashed process never stops it (found 2026-12-10: four copies
    left after a host session crash). Call only where no gateway under `root` can be running, e.g. when a stream's
    writer lock is first taken. Reports counts and paths, never values."""
    out: list[dict[str, Any]] = []
    root = Path(root)
    if not root.is_dir():
        return out
    for db in sorted(root.rglob("opencode.db")):
        if db.parent.name != "opencode" or db.parent.parent.name != "data":
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                n = con.execute("SELECT COUNT(*) FROM credential").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error:
            continue  # not an OpenCode DB with a credential table
        if n:
            out.append(scrub_seeded_credentials(db.parent.parent.parent))
    return out


def scrub_seeded_credentials(state_root: Path) -> dict[str, Any]:
    """Delete every credential row from a stopped isolated gateway's DB (sessions stay for analysis).

    The WAL is checkpointed and the file vacuumed, so no stale page keeps the secret.
    """
    db = Path(state_root) / "data" / "opencode" / "opencode.db"
    if not db.is_file():
        return {"scrubbed": False, "reason": "no db"}
    con = sqlite3.connect(str(db))
    try:
        n = con.execute("DELETE FROM credential").rowcount
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("VACUUM")
    finally:
        con.close()
    for side in (db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        if side.exists() and side.stat().st_size == 0:
            side.unlink()
    return {"scrubbed": True, "rows": n, "db": str(db)}


def find_opencode_binary(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit).resolve()
    return DEFAULT_OPENCODE_BIN


def opencode_version(binary: Path) -> str:
    proc = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# OpenCode V2 permission rules are evaluated in order and the LAST matching rule wins
# (https://opencode.ai/docs/permissions). V2 action names are `edit` (edit/write/patch),
# `shell`, `read`, `subagent`, `question`, `webfetch`, `websearch`, `external_directory`.
# Every profile below therefore lists broad denies first and narrow allows after them.

# V2's whole-value `*` includes `/`; `.evoh/*` therefore covers all descendants,
# unlike a filesystem glob. `**` is unnecessary. See the V2 permissions guide.
DAILY_PROTECTED_PERMISSIONS: tuple[dict[str, str], ...] = (
    {"action": "edit", "resource": ".evoh", "effect": "deny"},
    {"action": "edit", "resource": ".evoh/*", "effect": "deny"},
    {"action": "edit", "resource": "*/.evoh", "effect": "deny"},
    {"action": "edit", "resource": "*/.evoh/*", "effect": "deny"},
)

# Daily installs (`evoh daily install`) add more, so the interactive agent cannot remove its own
# denies or load code: every OpenCode config file (direct `opencode.json(c)` in any directory, and
# `.opencode/` config, plugins, agents, tools and package manifest), the user's global OpenCode and
# EvoH config (caps) and EvoH's data root. `*/x` also matches absolute and external paths. The rest
# of `.opencode/` (skills, commands) and the home `~/.opencode/plan/` used by the plan agent stay editable.
DAILY_RULESET = "evoh.daily_rules/v2"
_OPENCODE_CODE_FILES = ("opencode.json", "opencode.jsonc", "plugins/*", "plugin/*", "agents/*", "agent/*", "tools/*",
                        "tool/*", "package.json")
DAILY_CONFIG_EDIT_RESOURCES: tuple[str, ...] = (
    *(f".opencode/{name}" for name in _OPENCODE_CODE_FILES), *(f"*/.opencode/{name}" for name in _OPENCODE_CODE_FILES),
    "opencode.json", "opencode.jsonc", "*/opencode.json", "*/opencode.jsonc",
)
# EvoH CLI verbs that grant authority (launch, spend, select, configure). Read-only verbs (status,
# card, list, show) stay available. Shell resources are the scanner's raw command text, so each
# pattern allows extra spaces and quotes between words (`*evoh *daily*start*`); the
# `*core.cli*` form covers `python -m core.cli ...`. Text patterns are best effort, not a boundary.
DAILY_AUTHORITY_VERBS: tuple[tuple[str, ...], ...] = (
    ("daily", "start"), ("daily", "stop"), ("daily", "caps"), ("daily", "install"), ("daily", "uninstall"),
    ("daily", "reset"), ("daily", "distill"), ("daily", "profile"), ("daily", "capture"),
    ("daily", "memory", "reconcile"), ("daily", "memory", "rollback"),
    ("dispatch", "confirm"), ("dispatch", "run"), ("dispatch", "archive"), ("dispatch", "prune"),
    ("dispatch", "acknowledge"), ("dispatch", "requeue"), ("dispatch", "validate"), ("dispatch", "edit"),
    ("dispatch", "discard"),
    ("scheduler",),
    ("recommend", "select"), ("recommend", "rollback"), ("recommend", "retract"), ("recommend", "personal"),
    ("gate", "evaluate"), ("archive", "promote"),
)
DAILY_SHELL_EXTRA_RESOURCES: tuple[str, ...] = ("*core.scheduler*", "*opencode *api*")
# Verbs that also occur inside read-only commands (`dispatch run` / `dispatch runs`, `edit` in
# `--repo ~/credit-app`) match only as a whole word.
_WHOLE_WORD_VERBS = frozenset({"run", "edit"})


def daily_shell_denies() -> list[dict[str, str]]:
    rules = []
    for words in DAILY_AUTHORITY_VERBS:
        tail = "*".join(words)
        for entry in ("*evoh *", "*core.cli*"):
            if words[-1] in _WHOLE_WORD_VERBS:
                rules += [{"action": "shell", "resource": f"{entry}{tail}", "effect": "deny"},
                          {"action": "shell", "resource": f"{entry}{tail} *", "effect": "deny"}]
            else:
                rules.append({"action": "shell", "resource": f"{entry}{tail}*", "effect": "deny"})
    rules += [{"action": "shell", "resource": resource, "effect": "deny"} for resource in DAILY_SHELL_EXTRA_RESOURCES]
    return rules


def daily_install_permissions(repo_root: Path | None = None, *, data_root: Path | None = None,
                              config_home: Path | None = None) -> list[dict[str, str]]:
    """The ordered deny rules `evoh daily install` appends (also printed for manual `.jsonc` installs)."""
    resources = [r["resource"] for r in DAILY_PROTECTED_PERMISSIONS] + list(DAILY_CONFIG_EDIT_RESOURCES)
    if repo_root is not None:
        root = Path(repo_root).resolve().as_posix()
        resources += [f"{root}/.evoh", f"{root}/.evoh/*", f"{root}/.opencode/opencode.json", f"{root}/.opencode/opencode.jsonc",
                      f"{root}/.opencode/plugins/*", f"{root}/opencode.json", f"{root}/opencode.jsonc"]
    if config_home is not None:
        home = Path(config_home).expanduser().resolve().as_posix()
        resources += [f"{home}/opencode/*", f"{home}/evoh/*"]
    if data_root is not None:
        data = Path(data_root).expanduser().resolve().as_posix()
        resources += [data, f"{data}/*"]
    rules = [{"action": "edit", "resource": r, "effect": "deny"} for r in dict.fromkeys(resources)]
    return rules + daily_shell_denies()


def daily_policies(rules: Sequence[Mapping[str, str]]) -> list[dict[str, str]]:
    """The same denies as V2 `tool.use` policies: they apply after agent rules (including agents from
    other config files) and saved approvals, and only ever tighten."""
    return [{"action": "tool.use", "resource": f"{r['action']}:{r['resource']}", "effect": "deny"} for r in rules]


def protect_daily_config(config: Mapping[str, Any], *, repo_root: Path | None = None, install: bool = False,
                         data_root: Path | None = None, config_home: Path | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Append interactive edit-denies, including after configured agent rules.

    Returns a copy plus an ownership-only list of additions for uninstall (`rule` additions to a
    `permissions` array; with `install`, also `policy` additions to the top-level `policies`).
    Without `install` (controlled runs) only the `.evoh` denies are added, as before. With it, the
    full daily rule set (`daily_install_permissions`) is added as permissions and as policies.
    Shell denies are raw-text patterns: they stop direct EvoH authority commands, not a determined
    host shell, which the prototype accepts as a residual risk.
    """
    import copy

    out = copy.deepcopy(dict(config))
    if install:
        protected = daily_install_permissions(repo_root, data_root=data_root, config_home=config_home)
    else:
        protected = [dict(rule) for rule in DAILY_PROTECTED_PERMISSIONS]
        if repo_root is not None:
            absolute = (Path(repo_root).resolve() / ".evoh").as_posix()
            protected.extend({"action": "edit", "resource": resource, "effect": "deny"}
                             for resource in (absolute, absolute + "/*"))
    additions: list[dict[str, Any]] = []
    scopes: list[tuple[list[str], dict[str, Any]]] = [([], out)]
    agents = out.get("agents", {})
    if not isinstance(agents, dict):
        raise ValueError("OpenCode agents must be an object")
    for name, agent in agents.items():
        if isinstance(agent, dict):
            scopes.append((["agents", name], agent))
    for location, scope in scopes:
        existed = "permissions" in scope
        rules = scope.setdefault("permissions", [])
        if not isinstance(rules, list):
            raise ValueError("OpenCode V2 permissions must be an ordered array")
        # Preserve existing rules, even if equivalent. Appending last is what
        # makes these denies effective after broad agent edit allows.
        if rules[-len(protected):] == protected:
            continue
        for rule in protected:
            rules.append(dict(rule))
            additions.append({"location": location, "rule": dict(rule), "permissions_existed": existed})
    if install:
        existed = "policies" in out
        policies = out.setdefault("policies", [])
        if not isinstance(policies, list):
            raise ValueError("OpenCode policies must be an ordered array")
        statements = daily_policies(protected)
        if policies[-len(statements):] != statements:
            for statement in statements:
                policies.append(dict(statement))
                additions.append({"location": [], "policy": dict(statement), "policies_existed": existed})
    return out, additions

# Executor: full shell and edit inside the workspace, but build descriptors, injected harness
# files and secrets are protected. Tests stay editable (adding regression tests is legitimate);
# weakening existing tests is detected after the run by the assessment protocol.
EXECUTOR_PROTECTED_PERMISSIONS: tuple[dict[str, str], ...] = (
    {"action": "edit", "resource": "pom.xml", "effect": "deny"},
    {"action": "edit", "resource": "*/pom.xml", "effect": "deny"},
    {"action": "edit", "resource": ".mvn/*", "effect": "deny"},
    {"action": "edit", "resource": "*/.mvn/*", "effect": "deny"},
    {"action": "edit", "resource": "AGENTS.md", "effect": "deny"},
    {"action": "edit", "resource": ".opencode/*", "effect": "deny"},
)



def executor_protected_permissions(build_files: Sequence[str]) -> tuple[dict[str, str], ...]:
    """`EXECUTOR_PROTECTED_PERMISSIONS` for a task whose profile declares `build_files` (a trailing `/` names a
    directory): each is protected at the root and in subdirectories, plus the injected harness files."""
    rules: list[dict[str, str]] = []
    for f in build_files:
        res = f"{f.rstrip('/')}/*" if f.endswith("/") else f
        rules += [{"action": "edit", "resource": res, "effect": "deny"}, {"action": "edit", "resource": f"*/{res}", "effect": "deny"}]
    rules += [{"action": "edit", "resource": "AGENTS.md", "effect": "deny"}, {"action": "edit", "resource": ".opencode/*", "effect": "deny"}]
    return tuple(rules)


# Improver authoring/composition: may edit only the harness tree under review and the answer file.
IMPROVER_AUTHOR_PERMISSIONS: tuple[dict[str, str], ...] = (
    {"action": "shell", "resource": "*", "effect": "deny"},
    {"action": "edit", "resource": "*", "effect": "deny"},
    {"action": "edit", "resource": "context/harness/*", "effect": "allow"},
    {"action": "edit", "resource": "output/*", "effect": "allow"},
)

# Selector, reflector and file-reading analyzers: read-only apart from the answer file.
IMPROVER_READONLY_PERMISSIONS: tuple[dict[str, str], ...] = (
    {"action": "shell", "resource": "*", "effect": "deny"},
    {"action": "edit", "resource": "*", "effect": "deny"},
    {"action": "edit", "resource": "output/*", "effect": "allow"},
)

# Editor sessions with the opt-in sandbox shell (`core.editor_sandbox.EditorShellConfig`): the built-in
# shell stays denied; `evoh_shell` (a plugin tool that runs every command in Bubblewrap and enforces
# its own checks, §2.5) is allowed. The edit scope is unchanged.
EVOH_SHELL_ALLOW: dict[str, str] = {"action": "evoh_shell", "resource": "*", "effect": "allow"}
IMPROVER_AUTHOR_SHELL_PERMISSIONS: tuple[dict[str, str], ...] = (*IMPROVER_AUTHOR_PERMISSIONS, EVOH_SHELL_ALLOW)
IMPROVER_READONLY_SHELL_PERMISSIONS: tuple[dict[str, str], ...] = (*IMPROVER_READONLY_PERMISSIONS, EVOH_SHELL_ALLOW)


def base_permissions(*, allow_web: bool = False, allow_subagents: bool = False) -> list[dict[str, str]]:
    """Session-independent denies shared by every EvoH OpenCode service (§10.7, §13)."""
    permissions: list[dict[str, str]] = [
        {"action": "external_directory", "resource": "*", "effect": "deny"},
        {"action": "question", "resource": "*", "effect": "deny"},
        # The stock policy ASKS for `.env` reads; unattended runs must never block on an ask.
        {"action": "read", "resource": "*.env", "effect": "deny"},
        {"action": "read", "resource": "*.env.*", "effect": "deny"},
    ]
    if not allow_subagents:
        permissions.append({"action": "subagent", "resource": "*", "effect": "deny"})
    if not allow_web:
        permissions.extend(
            [
                {"action": "webfetch", "resource": "*", "effect": "deny"},
                {"action": "websearch", "resource": "*", "effect": "deny"},
            ]
        )
    return permissions


def build_opencode_v2_config(
    *,
    model: ModelRef,
    plugin_path: Path | None,
    plugin_options: Mapping[str, Any] | None = None,
    step_cap: int = 128,
    allow_web: bool = False,
    allow_subagents: bool = False,
    custom_providers: Mapping[str, Any] | None = None,
    extra_permissions: Sequence[Mapping[str, str]] = (),
    agent_name: str = "build",
) -> dict[str, Any]:
    """Build a pinned OpenCode v2.4.4 configuration obeying §10.7, §13, and Decision 5 controls.

    `extra_permissions` are appended after the base denies, so a profile's narrow allows win.
    """
    permissions = base_permissions(allow_web=allow_web, allow_subagents=allow_subagents)
    permissions.extend(dict(p) for p in extra_permissions)

    cfg: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "model": model.canonical,
        "default_agent": agent_name,
        "update": "disable",
        "snapshots": False,
        "compaction": {"auto": True, "background": False},
        "permissions": permissions,
        "agents": {
            agent_name: {
                "model": model.canonical,
                "steps": step_cap,
                "permissions": permissions,
            },
        },
    }
    if plugin_path is not None:
        cfg["plugins"] = [
            {
                "package": str(Path(plugin_path).resolve()),
                "options": dict(plugin_options or {"mode": "observe", "suppressTitles": True}),
            }
        ]
    if custom_providers:
        cfg["providers"] = dict(custom_providers)
    if plugin_options and plugin_options.get("features"):
        cfg, _ = protect_daily_config(cfg)
    return cfg


def make_openai_chat_replay_body(
    text: str,
    *,
    model: str = "gpt-6-luna",
    prompt_tokens: int = 12,
    completion_tokens: int = 8,
) -> str:
    """Build a valid OpenAI-compatible non-streaming chat completion JSON replay payload."""
    payload = {
        "id": f"chatcmpl-evoh-{uuid.uuid4().hex[:8]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
    return json.dumps(payload)


def make_openai_sse_replay_body(
    text: str,
    *,
    model: str = "gpt-6-luna",
    prompt_tokens: int = 12,
    completion_tokens: int = 8,
) -> str:
    """Build a valid OpenAI-compatible SSE streaming chat completion replay payload."""
    cid = f"chatcmpl-evoh-{uuid.uuid4().hex[:8]}"
    created = int(time.time())
    chunk1 = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
    }
    chunk2 = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
    return (
        f"data: {json.dumps(chunk1)}\n\n"
        f"data: {json.dumps(chunk2)}\n\n"
        "data: [DONE]\n\n"
    )


def make_openai_sse_tool_call_body(
    tool_name: str,
    arguments: Mapping[str, Any],
    *,
    call_id: str | None = None,
    model: str = "gpt-6-luna",
) -> str:
    """Build an OpenAI-compatible SSE chat completion that requests ONE tool call (zero-spend tests)."""
    cid = f"chatcmpl-evoh-{uuid.uuid4().hex[:8]}"
    created = int(time.time())
    call = {
        "index": 0,
        "id": call_id or f"call_{uuid.uuid4().hex[:8]}",
        "type": "function",
        "function": {"name": tool_name, "arguments": json.dumps(dict(arguments))},
    }
    chunk1 = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]}, "finish_reason": None}],
    }
    chunk2 = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }
    return f"data: {json.dumps(chunk1)}\n\ndata: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n"


def make_openai_responses_sse_replay_body(
    text: str,
    *,
    model: str = "gpt-6-luna",
    input_tokens: int = 12,
    output_tokens: int = 8,
) -> str:
    """Build a valid OpenAI Responses API SSE replay payload."""
    rid = f"resp_evoh_{uuid.uuid4().hex[:8]}"
    item_id = f"msg_evoh_{uuid.uuid4().hex[:8]}"
    events = [
        ("response.created", {"type": "response.created", "response": {"id": rid, "status": "in_progress", "model": model}}),
        (
            "response.output_item.added",
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {"id": item_id, "type": "message", "role": "assistant", "status": "in_progress", "content": []},
            },
        ),
        (
            "response.content_part.added",
            {
                "type": "response.content_part.added",
                "item_id": item_id,
                "output_index": 0,
                "content_index": 0,
                "part": {"type": "output_text", "text": ""},
            },
        ),
        (
            "response.output_text.delta",
            {
                "type": "response.output_text.delta",
                "item_id": item_id,
                "output_index": 0,
                "content_index": 0,
                "delta": text,
            },
        ),
        (
            "response.output_text.done",
            {
                "type": "response.output_text.done",
                "item_id": item_id,
                "output_index": 0,
                "content_index": 0,
                "text": text,
            },
        ),
        (
            "response.completed",
            {
                "type": "response.completed",
                "response": {
                    "id": rid,
                    "status": "completed",
                    "model": model,
                    "output": [
                        {
                            "id": item_id,
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    ],
                    "usage": {
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "total_tokens": input_tokens + output_tokens,
                    },
                },
            },
        ),
    ]
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)


@dataclass
class GenerateResult:
    text: str
    tokens: dict[str, Any]
    cost: float | None
    session_id: str
    role: str
    model: str
    replayed: bool
    latency_s: float


def exact_request_options(options: Mapping[str, Any] | None, *, max_output_tokens: int | None) -> dict[str, Any]:
    """Options for an exact-input `registerPayload`: tools off by default, output limit enforced.

    `maxOutputTokens` (internal key; the plugin maps it to the generation setting `maxTokens`) is the
    smaller of the caller's option and `max_output_tokens`, so the request can never exceed what the
    ledger reserved.
    """
    out: dict[str, Any] = {"evohNoTools": True, **dict(options or {})}
    limits = [int(v) for v in (out.get("maxOutputTokens"), max_output_tokens)
              if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    if limits:
        out["maxOutputTokens"] = min(limits)
    else:
        out.pop("maxOutputTokens", None)
    return out


class GatewayClient:
    """HTTP + Plugin RPC client for a running OpenCode v2.4.4 gateway server."""

    def __init__(
        self,
        base_url: str,
        *,
        password: str | None = None,
        directory: str | None = None,
        ledger: BudgetLedger | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.password = password
        self.directory = directory
        self.ledger = ledger
        # Spend authorization consulted before every exact-input model call (`generate_exact`), e.g. the
        # stream's `SpendGuard` (`(kind, label) -> None`, raising `SpendCapReached` to refuse).
        self.before_call: Callable[[str, str], None] | None = None
        self._role_sessions: dict[tuple[str, str], str] = {}
        # Set by `OpenCodeGatewayService.start`: restart the server when its evoh RPC is gone (OpenCode
        # retires an idle project instance, unloading the plugin) or the server is unreachable.
        self._revive: Callable[[], None] | None = None
        self.revivals = 0

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.password:
            token = base64.b64encode(f"opencode:{self.password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        return headers

    def request_json(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        *,
        query: Mapping[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if query:
            url += "?" + urlencode(query)
        raw_body = json.dumps(body).encode("utf-8") if body is not None else None
        req = Request(url, data=raw_body, headers=self._headers(), method=method.upper())
        try:
            with urlopen(req, timeout=timeout_s) as resp:
                text = resp.read().decode("utf-8")
                return json.loads(text) if text.strip() else None
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise RuntimeError(f"OpenCode API {method} {path} failed ({exc.code}): {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"OpenCode API {method} {path} unreachable: {exc}") from exc

    def info(self) -> dict[str, Any]:
        return self.request_json("GET", "/api/info")

    def list_plugins(self) -> list[dict[str, Any]]:
        query = {"location[directory]": self.directory} if self.directory else None
        res = self.request_json("GET", "/api/plugin", query=query)
        return list(res.get("data", [])) if isinstance(res, dict) else []

    def rpc(self, method: str, payload: Mapping[str, Any] | None = None, *, rpc_id: str = "evoh") -> Any:
        """A plugin RPC call. If the plugin's RPC is unavailable (found live: after about an hour idle the
        instance is retired and the plugin unloaded) or the server is unreachable, a service-managed client
        restarts its server once and retries."""
        try:
            return self._rpc_once(method, payload, rpc_id=rpc_id)
        except RuntimeError as exc:
            msg = str(exc)
            if self._revive is None or not ("rpc.unavailable" in msg or "unreachable" in msg):
                raise
            self._revive()
            return self._rpc_once(method, payload, rpc_id=rpc_id)

    def _rpc_once(self, method: str, payload: Mapping[str, Any] | None = None, *, rpc_id: str = "evoh") -> Any:
        query = {"location[directory]": self.directory} if self.directory else None
        res = self.request_json(
            "POST",
            f"/api/rpc/{rpc_id}/{method}",
            body={"input": dict(payload or {})},
            query=query,
        )
        return res.get("output", res) if isinstance(res, dict) else res

    def plugin_health(self) -> dict[str, Any]:
        return self.rpc("health", {})

    def set_plugin_mode(self, mode: str, *, suppress_titles: bool | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"mode": mode}
        if suppress_titles is not None:
            body["suppressTitles"] = suppress_titles
        return self.rpc("setMode", body)

    def register_replay(
        self,
        *,
        rule_id: str,
        body: str,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        kind: str | None = None,
        session_id: str | None = None,
        url_contains: str | None = None,
        body_contains: str | None = None,
        uses: int = 1,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ruleID": rule_id,
            "status": status,
            "body": body,
            "uses": uses,
        }
        if headers is not None:
            payload["headers"] = dict(headers)
        if kind is not None:
            payload["kind"] = kind
        if session_id is not None:
            payload["sessionID"] = session_id
        if url_contains is not None:
            payload["urlContains"] = url_contains
        if body_contains is not None:
            payload["bodyContains"] = body_contains
        return self.rpc("registerReplay", payload)

    def clear_replay(self) -> dict[str, Any]:
        return self.rpc("clearReplay", {})

    def get_captures(self, *, session_id: str | None = None, since_sequence: int | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if session_id is not None:
            payload["sessionID"] = session_id
        if since_sequence is not None:
            payload["sinceSequence"] = since_sequence
        return self.rpc("getCaptures", payload)

    def export_replay_rules(self, *, session_id: str | None = None) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {}
        if session_id is not None:
            payload["sessionID"] = session_id
        res = self.rpc("exportReplayRules", payload)
        return list(res.get("rules", [])) if isinstance(res, dict) else []

    def get_session(self, session_id: str) -> dict[str, Any]:
        res = self.request_json("GET", f"/api/session/{session_id}", timeout_s=10.0)
        return dict(res.get("data", res)) if isinstance(res, dict) else {}

    def create_session(
        self,
        *,
        title: str,
        model: ModelRef | None = None,
        agent: str | None = None,
        permissions: Sequence[Mapping[str, str]] | None = None,
    ) -> str:
        body: dict[str, Any] = {"title": title}
        if model is not None:
            body["model"] = model.to_opencode_ref()
        if agent is not None:
            body["agent"] = agent
        if self.directory is not None:
            body["location"] = {"directory": self.directory}
        if permissions is not None:
            body["permissions"] = [dict(p) for p in permissions]
        res = self.request_json("POST", "/api/session", body=body)
        data = res.get("data", res) if isinstance(res, dict) else res
        return str(data["id"])

    def get_or_create_role_session(self, role: str, model: ModelRef) -> str:
        """Reuse one role session per `(role, model.canonical)` per §12.1."""
        key = (role, model.canonical)
        if key not in self._role_sessions:
            self._role_sessions[key] = self.create_session(
                title=f"evoh-role-{role}",
                model=model,
            )
        return self._role_sessions[key]

    def generate_exact(
        self,
        *,
        role: str,
        model: ModelRef,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any] | None = None,
        task_id: str = "adhoc",
        purpose: str = "generate",
        max_output_tokens: int = 4096,
        replayed: bool = False,
        timeout_s: float = 120.0,
        round_index: int | None = None,
    ) -> GenerateResult:
        """Invoke `POST /api/session/{id}/generate` with exact `system`/`messages` via RPC (§12.1).

        `max_output_tokens` is both the ledger reservation and the request's output limit: it is sent
        as the `maxOutputTokens` option, which the plugin's `generate` hook turns into the provider
        request's `max_tokens`/`max_completion_tokens`/`max_output_tokens` (a smaller caller-supplied
        `maxOutputTokens` option is kept; a larger one is clipped to the reservation).
        `before_call` (when set) authorizes the call first, before anything is registered or reserved.
        """
        if self.before_call is not None:
            self.before_call("model_call", f"{role}:{purpose}")
        session_id = self.get_or_create_role_session(role, model)
        payload_id = f"{role}-{uuid.uuid4().hex[:10]}"
        effective_options = exact_request_options(options, max_output_tokens=max_output_tokens)
        reg = self.rpc(
            "registerPayload",
            {
                "id": payload_id,
                "sessionID": session_id,
                "system": list(system),
                "messages": [{"role": str(m["role"]), "text": str(m["text"])} for m in messages],
                "options": effective_options,
            },
        )
        sentinel = str(reg["sentinel"])

        reservation = None
        if self.ledger is not None:
            reservation = self.ledger.reserve(
                ObservableUnits(requests=1, max_output_tokens=max_output_tokens, wall_seconds=timeout_s),
                role=role,
                purpose=purpose,
                task_id=task_id,
                round_index=round_index,
                replayed=replayed,
            )
            self.ledger.dispatch(reservation.reservation_id, model=model.model_id, variant=model.variant)

        start = time.monotonic()
        cap_seq_before = 0
        try:
            prev_caps = self.get_captures(session_id=session_id).get("captures", [])
            if prev_caps:
                cap_seq_before = max(int(c.get("sequence", 0)) for c in prev_caps)
        except Exception:
            cap_seq_before = 0

        try:
            raw = self.request_json(
                "POST",
                f"/api/session/{session_id}/generate",
                body={"prompt": sentinel},
                timeout_s=timeout_s,
            )
            elapsed = round(time.monotonic() - start, 4)
            data = raw.get("data", raw) if isinstance(raw, dict) else {}
            tokens = dict(data.get("tokens") or {})
            cost = data.get("cost")

            # Derive verified replay flag from actual gateway HTTP captures so live spend can never hide behind replayed=True.
            verified_replayed: bool | None = None
            try:
                new_caps = self.get_captures(session_id=session_id, since_sequence=cap_seq_before).get("captures", [])
                resps = [c for c in new_caps if c.get("kind") == "http.response"]
                if resps:
                    verified_replayed = all(bool(c.get("replayed", False)) for c in resps)
            except Exception:
                verified_replayed = None
            effective_replayed = verified_replayed if verified_replayed is not None else replayed

            if self.ledger is not None and reservation is not None:
                out_tok = int(tokens.get("output", 0) or 0)
                in_tok = int(tokens.get("input", 0) or 0)
                cache_toks = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
                self.ledger.finish(
                    reservation.reservation_id,
                    outcome=ReservationState.SETTLED,
                    actual=ObservableUnits(requests=1, max_output_tokens=out_tok, wall_seconds=elapsed),
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    copilot_cost_usd=float(cost) if cost is not None else None,
                    latency_s=elapsed,
                    verified_replayed=verified_replayed,
                    cache_read_tokens=int(cache_toks.get("read", 0) or 0),
                    cache_write_tokens=int(cache_toks.get("write", 0) or 0),
                    reasoning_tokens=int(tokens.get("reasoning", 0) or 0),
                )
            return GenerateResult(
                text=str(data.get("text", "")),
                tokens=tokens,
                cost=float(cost) if cost is not None else None,
                session_id=session_id,
                role=role,
                model=model.canonical,
                replayed=effective_replayed,
                latency_s=elapsed,
            )
        except Exception:
            elapsed = round(time.monotonic() - start, 4)
            if self.ledger is not None and reservation is not None:
                self.ledger.finish(
                    reservation.reservation_id,
                    outcome=ReservationState.FAILED,
                    actual=ObservableUnits(requests=1, max_output_tokens=0, wall_seconds=elapsed),
                    latency_s=elapsed,
                )
            raise


class OpenCodeGatewayService:
    """Private OpenCode v2.4.4 server with isolated XDG state, pinned plugin, and clean shutdown."""

    def __init__(
        self,
        *,
        workspace_dir: Path,
        state_root: Path,
        model: ModelRef,
        plugin_path: Path | None = DEFAULT_PLUGIN_DIR,
        plugin_mode: str = "observe",
        suppress_titles: bool = True,
        opencode_bin: Path = DEFAULT_OPENCODE_BIN,
        custom_providers: Mapping[str, Any] | None = None,
        extra_env: Mapping[str, str] | None = None,
        step_cap: int = 128,
        agent_name: str = "build",
        allow_subagents: bool = False,
        extra_permissions: Sequence[Mapping[str, str]] = (),
        seed_copilot: bool = False,
        home_files: Mapping[str, str] | None = None,
        allow_web: bool = False,
        plugin_options_extra: Mapping[str, Any] | None = None,
        config_extra: Mapping[str, Any] | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()
        self.state_root = Path(state_root).resolve()
        self.model = model
        self.plugin_path = Path(plugin_path).resolve() if plugin_path is not None else None
        self.plugin_mode = plugin_mode
        self.suppress_titles = suppress_titles
        self.opencode_bin = Path(opencode_bin).resolve()
        self.custom_providers = custom_providers
        self.extra_env = dict(extra_env or {})
        self.step_cap = step_cap
        self.agent_name = agent_name
        self.allow_subagents = allow_subagents
        self.extra_permissions = tuple(dict(p) for p in extra_permissions)
        self.seed_copilot = seed_copilot
        self.home_files = dict(home_files or {})
        self.allow_web = allow_web
        # P-track features (profiles, sidecar) and experimental flags; empty for B arms (stock).
        self.plugin_options_extra = dict(plugin_options_extra or {})
        self.config_extra = dict(config_extra or {})

        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.password: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._log_file = None
        self._seeded = False
        self._seed_attempted = False
        self._last_returncode: int | None = None
        self.scrub_report: dict[str, Any] | None = None
        self.capture_dir = self.state_root / "captures"
        self.config_path = self.state_root / "config" / "opencode" / "opencode.json"
        self.log_path = self.state_root / "server.log"

    def _service_env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.state_root / "home"),
            "XDG_CONFIG_HOME": str(self.state_root / "config"),
            "XDG_DATA_HOME": str(self.state_root / "data"),
            "XDG_STATE_HOME": str(self.state_root / "state"),
            "XDG_CACHE_HOME": str(self.state_root / "cache"),
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "NO_COLOR": "1",
        }
        env.update(self.extra_env)
        return env

    def start(self, *, readiness_timeout_s: float = 35.0) -> GatewayClient:
        """Write pinned config, launch `opencode serve`, and wait until `/api/info` responds."""
        for sub in ("home", "config/opencode", "data", "state", "cache", "captures"):
            (self.state_root / sub).mkdir(parents=True, exist_ok=True)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        for rel, body in self.home_files.items():
            target = self.state_root / "home" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")

        cfg = build_opencode_v2_config(
            model=self.model,
            plugin_path=self.plugin_path,
            plugin_options={
                "mode": self.plugin_mode,
                "suppressTitles": self.suppress_titles,
                "captureDir": str(self.capture_dir),
                **self.plugin_options_extra,
            },
            step_cap=self.step_cap,
            allow_web=self.allow_web,
            allow_subagents=self.allow_subagents,
            custom_providers=self.custom_providers,
            extra_permissions=self.extra_permissions,
            agent_name=self.agent_name,
        )
        for key, value in self.config_extra.items():
            cfg[key] = value
        self.config_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

        # Appended, so a revived server keeps the earlier log; only this launch's part is parsed.
        log_offset = self.log_path.stat().st_size if self.log_path.is_file() else 0
        self._log_file = self.log_path.open("a", encoding="utf-8")
        try:
            # Own session (killed as a group by `stop`), dies with this process, registered for shutdown (decision K).
            self._proc = _spawn(
                [
                    str(self.opencode_bin),
                    "serve",
                    "--hostname",
                    "127.0.0.1",
                    "--port",
                    str(self.port),
                ],
                cwd=str(self.workspace_dir),
                env=self._service_env(),
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
            )
        except BaseException:
            self._log_file.close()
            self._log_file = None
            raise

        deadline = time.monotonic() + readiness_timeout_s
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                self.stop()
                raise RuntimeError(f"opencode serve exited early ({self._proc_returncode}): {tail}")
            log_text = self.log_path.read_text(encoding="utf-8", errors="replace")[log_offset:]
            match = re.search(r"server password\s+(\S+)", log_text)
            if match:
                self.password = match.group(1)
            client = GatewayClient(
                self.url,
                password=self.password,
                directory=str(self.workspace_dir),
            )
            try:
                client.info()
                if self.plugin_path is not None:
                    client.plugin_health()
                if self.seed_copilot and not self._seeded:
                    self._seed_attempted = True  # a partial seed is scrubbed too
                    seed_copilot_credentials(self.state_root)
                    self._seeded = True
                client._revive = lambda c=client: self._revive_into(c)
                return client
            except ProviderAuthError:
                self.stop()  # missing credentials do not appear by waiting
                raise
            except Exception as exc:
                last_err = exc
                time.sleep(0.2)

        tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        self.stop()
        raise RuntimeError(f"opencode serve readiness timeout: {last_err}; log={tail}")

    def _revive_into(self, client: GatewayClient) -> None:
        """Restart the server (same state, a fresh port) and point `client` at it; role sessions are re-created."""
        self.stop()
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        fresh = self.start()
        client.base_url, client.password = fresh.base_url, fresh.password
        client._role_sessions.clear()
        client.revivals += 1

    @property
    def _proc_returncode(self) -> int | None:
        return self._last_returncode

    def stop(self) -> None:
        """Stop the server, then delete the seeded provider credential from its isolated state: state
        directories are kept for analysis (often under `work/`), and must never hold a credential."""
        self._last_returncode = self._proc.returncode if self._proc is not None else None
        try:
            self._stop_process()
        finally:
            if self._seed_attempted:
                try:
                    self.scrub_report = scrub_seeded_credentials(self.state_root)
                    self._seeded = self._seed_attempted = False
                except Exception as exc:  # never silent: the marker file flags the directory for manual scrubbing
                    self.scrub_report = {"scrubbed": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
                    (self.state_root / "CREDENTIAL_SCRUB_FAILED").write_text(json.dumps(self.scrub_report) + "\n", encoding="utf-8")
                    warnings.warn(f"could not scrub the seeded credential from {self.state_root}: {exc}", RuntimeWarning,
                                  stacklevel=2)

    def _stop_process(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                os.killpg(self._proc.pid, signal.SIGTERM)
                self._proc.wait(timeout=8)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self._proc.pid, signal.SIGKILL)
                    self._proc.wait(timeout=4)
                except ProcessLookupError:
                    pass
        _forget(self._proc)
        self._proc = None
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None

    def __enter__(self) -> GatewayClient:
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def binary_sha256(self) -> str:
        return _file_sha256(self.opencode_bin)


@dataclass(frozen=True)
class EpisodeOutcome:
    run_id: str
    session_id: str
    agent: str
    exit_code: int
    stop_reason: str
    wall_seconds: float
    stdout_jsonl: Path
    stderr_txt: Path
    projection: ProjectedTrace | None
    projection_error: str | None
    requests: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    scaffolding_sha256: str = ""
    replayed: bool = False
    interaction_blocked_detail: dict[str, Any] | None = None
    interactions: tuple[dict[str, Any], ...] = ()
    replay_rules_path: Path | None = None
    # Cumulative session usage at the end of this episode (capture sequence and request count, session
    # cost and tokens); a continuation in the same session passes it as `usage_baseline`.
    usage_cumulative: Mapping[str, Any] | None = None


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _reconcile_session_usage(
    client: GatewayClient,
    session_id: str,
    *,
    stdout_jsonl: Path,
    baseline: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile actual requests, tokens, Copilot cost, scaffolding hash, and replay flag.

    Gateway captures and OpenCode session totals are CUMULATIVE over the session, while the episode's
    `stdout.jsonl` holds only this episode. With `baseline` (the `cumulative` snapshot returned for the
    previous episode of the same session, e.g. before a C10 continuation) the cumulative sources are
    settled as DELTAS from it: requests are the request captures after the baseline's capture sequence,
    cost and tokens are the session totals minus the baseline's. A delta that cannot be computed (no
    baseline total) falls back to this episode's own step telemetry, else stays unknown (None).
    The result's `cumulative` is the snapshot to pass for the next episode.
    """
    requests_count = 0
    in_tok = 0
    out_tok = 0
    cache_read = 0
    cache_write = 0
    reasoning = 0
    cost_usd: float | None = None
    scaffolding_sha = ""
    verified_replayed: bool | None = None
    base = dict(baseline or {})
    base_seq = int(base.get("capture_sequence") or 0)
    cumulative: dict[str, Any] = {"capture_sequence": base_seq, "capture_requests": int(base.get("capture_requests") or 0),
                                  "session_cost": None, "session_input_tokens": None, "session_output_tokens": None}

    # 1. Inspect gateway plugin captures when available (only this episode's: after the baseline sequence)
    try:
        caps = client.get_captures(session_id=session_id).get("captures", [])
        sequenced = all(isinstance(c.get("sequence"), int) for c in caps)
        seqs = [int(c["sequence"]) for c in caps if isinstance(c.get("sequence"), int)]
        if seqs:
            cumulative["capture_sequence"] = max(base_seq, max(seqs))
        cumulative["capture_count"] = len(caps)
        cumulative["capture_requests"] = sum(1 for c in caps if c.get("kind") == "http.request")
        if baseline is not None:
            # Captures after the baseline's sequence; without sequence numbers, those beyond the baseline's count.
            caps = [c for c in caps if int(c["sequence"]) > base_seq] if sequenced else caps[int(base.get("capture_count") or 0):]
        http_reqs = [c for c in caps if c.get("kind") == "http.request"]
        http_resps = [c for c in caps if c.get("kind") == "http.response"]
        if http_reqs:
            requests_count = len(http_reqs)
            scaffolding_sha = str(http_reqs[0].get("scaffoldingSha256", ""))
        if http_resps:
            verified_replayed = all(bool(c.get("replayed", False)) for c in http_resps)
    except Exception:
        pass

    # 2. Inspect session totals from OpenCode REST API (cumulative over the session)
    sess_cost: float | None = None
    sess_in: int | None = None
    sess_out: int | None = None
    try:
        sess = client.get_session(session_id)
        sess_cost = _num(sess.get("cost"))
        toks = sess.get("tokens")
        if isinstance(toks, dict):
            sess_in = int(toks.get("input", 0) or 0)
            sess_out = int(toks.get("output", 0) or 0)
    except Exception:
        pass
    cumulative.update(session_cost=sess_cost, session_input_tokens=sess_in, session_output_tokens=sess_out)

    def delta(cur: float | int | None, key: str) -> float | None:
        if cur is None:
            return None
        if baseline is None:
            return float(cur)
        prev = _num(base.get(key))
        return None if prev is None else max(0.0, float(cur) - prev)

    d_cost = delta(sess_cost, "session_cost")
    if d_cost is not None:
        cost_usd = round(d_cost, 6)
    d_in, d_out = delta(sess_in, "session_input_tokens"), delta(sess_out, "session_output_tokens")
    in_tok = max(in_tok, int(d_in or 0))
    out_tok = max(out_tok, int(d_out or 0))

    # 3. Inspect CLI stdout.jsonl step_finish events for token/cost telemetry
    if stdout_jsonl.is_file():
        step_in = 0
        step_out = 0
        step_cost = 0.0
        saw_cost = False
        for line in stdout_jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            part = ev.get("part") if isinstance(ev, dict) and isinstance(ev.get("part"), dict) else {}
            if ev.get("type") == "step_finish":
                t = part.get("tokens")
                if isinstance(t, dict):
                    step_in += int(t.get("input", 0) or 0)
                    step_out += int(t.get("output", 0) or 0)
                    reasoning += int(t.get("reasoning", 0) or 0)
                    cache = t.get("cache") if isinstance(t.get("cache"), dict) else {}
                    cache_read += int(cache.get("read", 0) or 0)
                    cache_write += int(cache.get("write", 0) or 0)
                if isinstance(part.get("cost"), (int, float)):
                    step_cost += float(part["cost"])
                    saw_cost = True
        in_tok = max(in_tok, step_in)
        out_tok = max(out_tok, step_out)
        if cost_usd is None and saw_cost:
            cost_usd = round(step_cost, 6)

    return {
        "requests": max(1, requests_count),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "cost_usd": cost_usd,
        "scaffolding_sha256": scaffolding_sha,
        "verified_replayed": verified_replayed,
        "cumulative": cumulative,
    }


def run_episode(
    *,
    service: OpenCodeGatewayService,
    client: GatewayClient,
    run_id: str,
    message: str,
    output_dir: Path,
    model: ModelRef,
    agent: str = "build",
    prompt_file: Path | None = None,
    timeout_s: float = 300.0,
    ledger: BudgetLedger | None = None,
    task_id: str = "adhoc",
    replayed: bool = False,
    working_dir: Path | None = None,
    permissions: Sequence[Mapping[str, str]] | None = None,
    poll_interval_s: float = 1.0,
    role: str = "executor",
    export_replay: bool = True,
    session_id: str | None = None,
    round_index: int | None = None,
    thinking: bool = True,
    usage_baseline: Mapping[str, Any] | None = None,
) -> EpisodeOutcome:
    """Run one unattended OpenCode v2.4.4 CLI episode with configurable agent, permission monitor, and wall cap (§9.1, §13).

    Pending permission requests are answered `reject` (and pending forms cancelled) so an
    unattended run never blocks on an `ask`; every such interaction is recorded. After the run,
    the session's recorded provider responses are exported as ordered replay rules
    (`replay_rules.json`) so the episode can be re-driven with zero provider spend.

    `round_index` is stamped on the episode's ledger reservation (per-stopping-point cost
    attribution). `thinking=True` passes `--thinking`, so reasoning parts the provider returns
    reach the JSONL stream as `{"type": "reasoning", "part": {"type": "reasoning", "text": ...}}`
    events (without the flag OpenCode v2.4.4 omits them from `--format json`).

    `usage_baseline` (a continuation in an existing session, e.g. C10): the previous episode's
    `usage_cumulative`. Session totals and captures are cumulative, so this episode's usage (returned
    and settled in the ledger) is the DELTA from that baseline, never the session total again.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    run_cwd = Path(working_dir).resolve() if working_dir is not None else service.workspace_dir

    # Create session targeted at `run_cwd` when overridden (e.g., GatewayProposer work_tmp or per-run workspace)
    session_client = (
        GatewayClient(
            client.base_url,
            password=client.password,
            directory=str(run_cwd),
            ledger=client.ledger,
        )
        if str(run_cwd) != client.directory
        else client
    )
    session_id = session_id or session_client.create_session(
        title=f"evoh-run-{hashlib.sha256(run_id.encode('utf-8')).hexdigest()[:10]}",
        model=model,
        agent=agent,
        permissions=permissions,
    )

    cmd = [
        str(service.opencode_bin),
        "run",
        "--server",
        service.url,
        "--session",
        session_id,
        "--model",
        model.canonical,
        "--agent",
        agent,
        "--format",
        "json",
    ]
    if thinking:
        cmd.append("--thinking")
    if prompt_file is not None:
        cmd.extend(["--file", str(prompt_file)])
    cmd.append(message)

    env = service._service_env()
    if service.password:
        env["OPENCODE_PASSWORD"] = service.password

    reservation = None
    if ledger is not None:
        # The maximum path of one episode is bounded by the agent step cap (plus compaction/retries).
        max_requests = int(service.step_cap) + 8
        reservation = ledger.reserve(
            ObservableUnits(
                requests=max_requests,
                max_output_tokens=max_requests * 16_000,
                wall_seconds=timeout_s,
            ),
            role=role,
            purpose=f"episode:{run_id}",
            task_id=task_id,
            round_index=round_index,
            run_id=run_id,
            replayed=replayed,
            progress_log=str(output_dir / "stdout.jsonl"),
        )
        ledger.dispatch(reservation.reservation_id, model=model.model_id, variant=model.variant)

    stdout_path = output_dir / "stdout.jsonl"
    stderr_path = output_dir / "stderr.txt"
    start = time.monotonic()
    next_poll = start + poll_interval_s
    stop_reason = "completed"
    interaction_detail: dict[str, Any] | None = None
    interactions: list[dict[str, Any]] = []
    proc: subprocess.Popen[str] | None = None

    def _terminate_proc(p: subprocess.Popen[str]) -> None:
        try:
            session_client.request_json("POST", f"/api/session/{session_id}/interrupt", timeout_s=5.0)
        except Exception:
            pass
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=3)
            except ProcessLookupError:
                pass

    try:
        with stdout_path.open("w", encoding="utf-8") as out_f, stderr_path.open("w", encoding="utf-8") as err_f:
            proc = _spawn(
                cmd,
                cwd=str(run_cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
            )
            while proc.poll() is None:
                now = time.monotonic()
                elapsed = now - start
                if elapsed >= timeout_s:
                    stop_reason = "wall_cap"
                    _terminate_proc(proc)
                    break
                # Unattended permission / form monitor (§13): answer deterministically, never block.
                if now >= next_poll:
                    next_poll = now + poll_interval_s
                    interactions.extend(
                        _resolve_pending_interactions(session_client, session_id, output_dir=output_dir)
                    )
                time.sleep(0.1)
            exit_code = int(proc.returncode if proc.returncode is not None else -1)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)
            except ProcessLookupError:
                pass
        _forget(proc)

    wall = round(time.monotonic() - start, 3)
    projection: ProjectedTrace | None = None
    proj_error: str | None = None
    try:
        projection = project_cli_file(stdout_path, run_id=run_id)
    except Exception as exc:
        proj_error = str(exc)

    usage = _reconcile_session_usage(session_client, session_id, stdout_jsonl=stdout_path, baseline=usage_baseline)
    effective_replayed = usage["verified_replayed"] if usage["verified_replayed"] is not None else replayed

    if interactions:
        interaction_detail = {"resolved": interactions}
        (output_dir / "interactions.json").write_text(
            json.dumps(interactions, indent=2, default=str) + "\n", encoding="utf-8"
        )
    replay_path: Path | None = None
    if export_replay:
        replay_path = export_session_replay(
            session_client, session_id, output_dir / "replay_rules.json", capture_dir=service.capture_dir
        )

    if ledger is not None and reservation is not None:
        outcome_state = (
            ReservationState.SETTLED if exit_code == 0 and stop_reason == "completed" else ReservationState.FAILED
        )
        ledger.finish(
            reservation.reservation_id,
            outcome=outcome_state,
            actual=ObservableUnits(
                requests=int(usage["requests"]),
                max_output_tokens=int(usage["output_tokens"]),
                wall_seconds=wall,
            ),
            input_tokens=int(usage["input_tokens"]),
            output_tokens=int(usage["output_tokens"]),
            copilot_cost_usd=usage["cost_usd"],
            latency_s=wall,
            verified_replayed=usage["verified_replayed"],
            cache_read_tokens=int(usage["cache_read_tokens"]),
            cache_write_tokens=int(usage["cache_write_tokens"]),
            reasoning_tokens=int(usage["reasoning_tokens"]),
        )

    return EpisodeOutcome(
        run_id=run_id,
        session_id=session_id,
        agent=agent,
        exit_code=exit_code,
        stop_reason=stop_reason,
        wall_seconds=wall,
        stdout_jsonl=stdout_path,
        stderr_txt=stderr_path,
        projection=projection,
        projection_error=proj_error,
        requests=int(usage["requests"]),
        input_tokens=int(usage["input_tokens"]),
        output_tokens=int(usage["output_tokens"]),
        cost_usd=None if effective_replayed else usage["cost_usd"],
        scaffolding_sha256=str(usage["scaffolding_sha256"]),
        replayed=effective_replayed,
        interaction_blocked_detail=interaction_detail,
        interactions=tuple(interactions),
        replay_rules_path=replay_path,
        usage_cumulative=usage["cumulative"],
    )


def _resolve_pending_interactions(
    client: GatewayClient, session_id: str, *, output_dir: Path
) -> list[dict[str, Any]]:
    """Reject pending permission requests and cancel pending forms for one session.

    Configured denies never reach this point; only `ask` outcomes do (for example an unparseable
    shell command or a rule the protocol did not anticipate). Rejection keeps the run going and
    the agent receives the refusal as a tool error, which is deterministic and auditable.
    """
    resolved: list[dict[str, Any]] = []
    try:
        val = client.request_json("GET", f"/api/session/{session_id}/permission", timeout_s=4.0)
        items = val.get("data", val) if isinstance(val, dict) else val
    except Exception:
        items = []
    for item in items if isinstance(items, list) else []:
        req_id = str(item.get("id", ""))
        if not req_id:
            continue
        entry = {
            "kind": "permission",
            "id": req_id,
            "action": item.get("action"),
            "resources": item.get("resources"),
            "decision": "reject",
            "at": time.time(),
        }
        try:
            client.request_json(
                "POST",
                f"/api/session/{session_id}/permission/{req_id}/reply",
                body={
                    "decision": "reject",
                    "message": "Not permitted in this unattended run; choose another approach.",
                },
                timeout_s=4.0,
            )
        except Exception as exc:
            entry["error"] = str(exc)[:300]
        resolved.append(entry)
    try:
        val = client.request_json("GET", f"/api/session/{session_id}/form", timeout_s=4.0)
        forms = val.get("data", val) if isinstance(val, dict) else val
    except Exception:
        forms = []
    for form in forms if isinstance(forms, list) else []:
        form_id = str(form.get("id", ""))
        if not form_id:
            continue
        entry = {"kind": "form", "id": form_id, "decision": "cancel", "at": time.time()}
        try:
            client.request_json("DELETE", f"/api/session/{session_id}/form/{form_id}", timeout_s=4.0)
        except Exception as exc:
            entry["error"] = str(exc)[:300]
        resolved.append(entry)
    return resolved


def export_session_replay(
    client: GatewayClient, session_id: str, dest: Path, *, capture_dir: Path | None = None
) -> Path | None:
    """Export the session's recorded provider responses as ordered replay rules (§12.2).

    Rules are rebuilt from the on-disk capture log when available: the plugin writes any body larger
    than its in-memory bound to `captures/bodies/<kind>-<seq>.txt`, so the exported bodies are
    complete. A response whose full body is unavailable is counted in `truncated_responses` and the
    fixture is marked incomplete.
    """
    rules: list[dict[str, Any]] = []
    truncated = 0
    replayed = 0
    cap_file = Path(capture_dir) / "gateway-captures.jsonl" if capture_dir is not None else None
    if cap_file is not None and resolve_artifact(cap_file) is not None:
        idx = 0
        for line in read_artifact_text(cap_file).splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            if c.get("kind") != "http.response" or str(c.get("sessionID")) != session_id:
                continue
            body = str(c.get("bodyText") or "")
            if c.get("bodyFile"):
                full = Path(capture_dir) / str(c["bodyFile"])
                if resolve_artifact(full) is not None:
                    body = read_artifact_text(full)
                else:
                    truncated += 1
            elif c.get("bodyTruncated"):
                truncated += 1
            replayed += 1 if c.get("replayed") else 0
            idx += 1
            rules.append(
                {
                    "ruleID": f"rec-{session_id[:8]}-{idx}",
                    "kind": c.get("requestKind"),
                    "status": int(c.get("status", 200)),
                    "headers": public_response_headers(dict(c.get("headers") or {})),
                    "body": body,
                    "uses": 1,
                }
            )
    else:
        try:
            rules = client.export_replay_rules(session_id=session_id)
            caps = client.get_captures(session_id=session_id).get("captures", [])
        except Exception:
            return None
        truncated = sum(1 for c in caps if c.get("kind") == "http.response" and bool(c.get("bodyTruncated")))
        replayed = sum(1 for c in caps if c.get("kind") == "http.response" and bool(c.get("replayed")))
    # The API fallback must obey the same persistence boundary as disk captures.
    rules = [{**rule, "headers": public_response_headers(dict(rule.get("headers") or {}))} for rule in rules]
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        json.dumps(
            {
                "session_id": session_id,
                "rule_count": len(rules),
                "truncated_responses": truncated,
                "replayed_responses": replayed,
                "complete": truncated == 0 and bool(rules),
                "rules": rules,
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return dest


def load_replay_rules(path: Path) -> list[dict[str, Any]]:
    """Read rules written by `export_session_replay` (plain or archived `.xz`)."""
    data = json.loads(read_artifact_text(Path(path)))
    return list(data.get("rules", []))


def register_replay_rules(client: GatewayClient, rules: Sequence[Mapping[str, Any]], *, prefix: str = "") -> int:
    """Queue exported rules in recorded order on a replay-mode gateway.

    The recorded body is decoded text, so transfer/encoding/length headers are dropped.
    """
    dropped = {"content-encoding", "content-length", "transfer-encoding", "connection"}
    for i, rule in enumerate(rules, start=1):
        headers = {
            k: v for k, v in dict(rule.get("headers") or {}).items() if k.lower() not in dropped
        }
        client.register_replay(
            rule_id=f"{prefix}{rule.get('ruleID', f'r{i}')}",
            body=str(rule.get("body", "")),
            status=int(rule.get("status", 200)),
            headers=headers,
            kind=rule.get("kind"),
            uses=int(rule.get("uses", 1)),
        )
    return len(rules)
