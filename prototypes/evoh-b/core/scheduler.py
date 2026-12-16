"""Durable, per-user background queue (daily plan B4).

Trust boundary: callers may automatically enqueue distill/recommend *evaluation*;
dispatch/stream require ``confirmed=True`` from the operator confirmation path, and
every dispatch job names the confirmed draft it came from (``draft_dir``, the review
digest and the bundle digest recorded at confirmation). Payloads contain typed
parameters, never commands, argv, or model-authored shell.

State machine (also exercised by test_daily_scheduler_20261216.py)::

    queued -> running -> succeeded | failed | cancelled | queued (known-cost safe retry)
                      -> interrupted (recovery; never automatically replayed)
    queued -> cancelled (operator) | failed (its cap exceeds its kind's daily budget)

Invariants:
I1. A flock owner covers dispatch THROUGH settlement. Production children inherit
    it, so killing the daemon cannot allow a second worker beside an orphan.
I2. The oldest ELIGIBLE queued job runs first. Jobs of one kind and repository keep
    their order; a blocked job never blocks another kind or repository. Status
    reports each queued job's blocking reason.
I3. Spent dollars + queued/running remaining caps must fit the kind's UTC daily
    budget, and the repository's lower budget when it sets one, BEFORE
    enqueue/dispatch. Commitments carry across day boundaries; spend is charged on
    the UTC day the attempt started.
I4. A job's cap is a TOTAL across attempts. Unknown results and interruptions
    consume the remaining cap. Only an explicit known-cost RetryableError retries.
    A failed job's idempotency key may be enqueued again (a new attempt); queued,
    running, succeeded, interrupted and cancelled jobs deduplicate.
I5. The running transition is durable before invoking a handler. Recovery marks
    it interrupted, conservatively charges it, scrubs seeded provider credentials
    from its directories and continues the rest of the queue.

Budgets: the daily budgets and background streams come from user-level
configuration (`config.scheduler_settings`: built-in, package and
``$XDG_CONFIG_HOME/evoh/evoh.toml``, plus an explicit ``--config``), which the
daemon re-reads every loop. A repository's ``[scheduler]`` table can only LOWER
the budget for its own jobs (`config.scheduler_repo_limits`); repository
background streams are ignored with a warning. Enqueue and dispatch apply the
same rule. A job whose cap exceeds its kind's budget fails at once.

Foreground: sidecars publish heartbeats for active and idle sessions (with
``idle_since``). Heavy kinds (dispatch, stream, recommend) wait while a session is
active or has been idle for less than ``foreground_idle_s``; distillation waits for
active sessions and for its own session to be quiet. Running children are lowered
in CPU and I/O priority (once per new process) while the foreground is busy; the
daemon itself keeps its priority.

Children: every child is ``python -P`` with ``PACKAGE_ROOT`` first on PYTHONPATH and
its working directory in the job's artifact directory, so a repository's own
``core`` package is never imported (C1). The repository and config are explicit
arguments; a dispatch/stream config is resolved at enqueue time into the payload
(with its digest, verified at run time).

Supervision: ``evoh scheduler start`` runs a small restart supervisor
(`supervise`, cwd PACKAGE_ROOT) that runs the daemon as a child. The supervisor
never holds the owner lock, so the daemon and its job children keep exactly the
lock semantics above. A daemon that dies abnormally is restarted with backoff, at
most ``supervisor_max_restarts_per_hour`` times an hour (then ``crash_loop``);
``evoh scheduler stop`` stops the supervisor first, so nothing is restarted.

This is local queue accounting, not cross-repository provider reservations. Real
provider prices can exceed an estimate; overages are recorded, never clamped away.
The scheduler directory lives under the operator's XDG data directory, which the
interactive model's host shell can also write (an accepted prototype risk): the
run-time dispatch checks re-read the draft and the bundle rather than trusting the
queue alone. JSON corruption of the queue fails closed.

Handlers have signature ``handler(job: Mapping, context: JobContext) -> Mapping``.
Return ``spend_usd`` (None/missing means unknown); results must be content-free
metadata/paths, not raw prompts, provider output, or secrets. A handler that
refuses before any provider work raises `JobRefused` (no charge). Inject handlers
for offline tests. The default handlers are lazy and can make paid calls ONLY when
an operator actually runs the daemon with a nonzero configured budget.

Production evaluations run in fixed-function children. They inherit the owner
lock, but not the daemon's launch-repository EVOH_CONFIG override. Distillation
has both the repository's absolute daily ceiling and an incremental per-job
SpendGuard. Dispatch result pointers are in ``dispatch_result.json`` and the job
result's ``selected_artifacts`` (with size and SHA-256); callers must not
recursively offer *.patch. Stream jobs run all blocks unless explicitly limited.
A standing schedule runs once unless ``inherit_previous=true`` authorizes later
occurrences over its declared task_ids; each occurrence gets its own
output/ledger and pins the last published predecessor version through the
stream's read-only --from-state path. ``evoh scheduler unblock <schedule> --fresh``
lets a schedule whose predecessor published no state start one fresh occurrence.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, is_dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid

from .durable import atomic_write_json
from .runs import PACKAGE_ROOT, python_child_env, python_module_argv, record_lock_owner

KINDS = ("distill", "dispatch", "recommend", "stream")
HEAVY_KINDS = frozenset({"dispatch", "recommend", "stream"})
TERMINAL = frozenset({"succeeded", "failed", "interrupted", "cancelled"})
DEDUPLICATING = frozenset({"queued", "running", "succeeded", "interrupted", "cancelled"})
SCHEMA = "evoh.scheduler/v1"
HEARTBEAT_PUBLISH_S = 30.0  # daily_runtime's heartbeat publisher interval
PRIORITY_CHECK_S = 3.0
MAX_DAEMON_ERRORS = 20
DISPATCH_LINK_FIELDS = ("draft_id", "draft_dir", "review_digest", "bundle_digest")
DEFAULTS: dict[str, Any] = {
    "daily_budgets": {kind: 0.0 for kind in KINDS},
    "max_queue": 128, "max_attempts": 3, "retry_delay_s": 60.0,
    "heartbeat_ttl_s": 120.0, "quiet_s": 1800.0, "foreground_idle_s": 600.0, "poll_interval_s": 5.0,
    "nice": 10, "ionice_class": 3, "retention_s": 7 * 86400.0, "status_job_limit": 100,
    # Process-level restart supervisor (`start`): backoff doubles from the first value to the second; more than
    # `supervisor_max_restarts_per_hour` crashes within an hour stop it with `crash_loop`.
    "supervisor_backoff_s": 1.0, "supervisor_backoff_max_s": 60.0, "supervisor_max_restarts_per_hour": 10,
}
Handler = Callable[[Mapping[str, Any], "JobContext"], Mapping[str, Any] | None]


class SchedulerError(RuntimeError):
    """An invalid queue or refused operation; no work has been dispatched."""


class SchedulerBusy(SchedulerError):
    """Another worker owns the queue (possibly a surviving child)."""


class BudgetRefused(SchedulerError):
    """The job's commitment would exceed its kind's remaining daily budget."""


class QueueFull(SchedulerError):
    """The bounded pending queue cannot accept another job."""


class JobRefused(SchedulerError):
    """A handler refused BEFORE any provider work started: the job fails with no charge."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RetryableError(RuntimeError):
    """Handler certifies safe replay AND a known cost for this attempt."""

    def __init__(self, message: str, *, spend_usd: float) -> None:
        super().__init__(message)
        self.spend_usd = _number(spend_usd, "retry spend_usd")


def default_root() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "evoh" / "scheduler"


def _number(value: Any, label: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    out = float(value)
    if not math.isfinite(out) or out < 0 or (positive and out <= 0):
        raise ValueError(f"{label} must be finite and {'positive' if positive else 'nonnegative'}")
    return out


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _read(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        raise SchedulerError(f"cannot read scheduler file {path.name}") from exc


def _quick_write_json(path: Path, value: Any) -> None:
    """Atomic but not fsynced: heartbeats are refreshed continuously and are worthless after a crash."""
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(value, sort_keys=True))
    os.replace(tmp, path)


def _settings(raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    elif hasattr(raw, "section"):
        raw = raw.section("scheduler")
    elif is_dataclass(raw):
        raw = asdict(raw)
    if not isinstance(raw, Mapping):
        raise ValueError("scheduler settings must be a mapping or config object")
    if isinstance(raw.get("scheduler"), Mapping):
        raw = raw["scheduler"]
    out = {**DEFAULTS, **dict(raw)}
    out["max_queue"] = raw.get("max_queue", raw.get("max_jobs", DEFAULTS["max_queue"]))
    out["heartbeat_ttl_s"] = raw.get("heartbeat_ttl_s", raw.get("foreground_stale_s", DEFAULTS["heartbeat_ttl_s"]))
    budgets = raw.get("daily_budgets", raw.get("budgets_usd_per_day", {}))
    if not isinstance(budgets, Mapping) or set(budgets) - set(KINDS):
        raise ValueError("daily_budgets must map supported job kinds to dollars")
    out["daily_budgets"] = {
        k: _number(budgets.get(k, raw.get(f"{k}_cap_usd_per_day", 0.0)), f"{k} daily budget") for k in KINDS
    }
    for k in ("max_queue", "max_attempts", "status_job_limit", "supervisor_max_restarts_per_hour"):
        if type(out[k]) is not int or out[k] < 1:
            raise ValueError(f"{k} must be a positive integer")
    if out["max_attempts"] > 10 or out["max_queue"] > 10000:
        raise ValueError("max_attempts <= 10 and max_queue <= 10000 are required")
    for k in ("retry_delay_s", "heartbeat_ttl_s", "quiet_s", "poll_interval_s", "foreground_idle_s", "retention_s",
              "supervisor_backoff_s", "supervisor_backoff_max_s"):
        out[k] = _number(out[k], k, positive=k in {"heartbeat_ttl_s", "poll_interval_s", "retention_s",
                                                    "supervisor_backoff_s", "supervisor_backoff_max_s"})
    warnings: list[str] = []
    if out["heartbeat_ttl_s"] < 2 * HEARTBEAT_PUBLISH_S:
        # A TTL below the publisher interval would let a live session look absent between refreshes.
        warnings.append(f"heartbeat_ttl_s={out['heartbeat_ttl_s']:g} is below twice the {HEARTBEAT_PUBLISH_S:g} s "
                        f"heartbeat interval; using {2 * HEARTBEAT_PUBLISH_S:g}")
        out["heartbeat_ttl_s"] = 2 * HEARTBEAT_PUBLISH_S
    if out["retention_s"] < 2 * 86400:
        warnings.append(f"retention_s={out['retention_s']:g} would drop today's accounting; using {2 * 86400}")
        out["retention_s"] = 2 * 86400.0
    if type(out["nice"]) is not int or not 0 <= out["nice"] <= 19:
        raise ValueError("nice must be an integer from 0 to 19")
    if out["ionice_class"] not in (2, 3):
        raise ValueError("ionice_class must be 2 or 3")
    streams = out.get("background_streams", [])
    if not isinstance(streams, list):
        raise ValueError("background_streams must be a list")
    out["warnings"] = warnings
    return out


def _path(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or "\0" in value or not Path(value).is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    return str(Path(value).resolve())


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", value):
        raise ValueError(f"invalid {name}")
    return value


_DIGEST_RE = re.compile(r"(?:sha256:)?[a-f0-9]{64}")


def validate_payload(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the queue's small, command-free parameter language."""
    if kind not in KINDS or not isinstance(payload, Mapping):
        raise ValueError("unsupported job kind or payload")
    common = {"repo", "data_root"}
    run = {"manifest", "manifests", "task_root", "task_roots", "out_dir", "config", "config_sha256", "arm", "mock",
           "max_blocks", "from_state"}
    allowed = {
        "distill": common | {"session_id", "revision", "content_hash", "unloaded"},
        "recommend": common | {"recommendation_id"},
        "dispatch": common | run | {"task_id", *DISPATCH_LINK_FIELDS},
        "stream": common | run | {"task_ids"},
    }[kind]
    if set(payload) - allowed:
        raise ValueError(f"unsupported {kind} payload fields: {sorted(set(payload) - allowed)}")
    out = dict(payload)
    out["repo"] = _path(out.get("repo"), "repo")
    for k in ("data_root", "manifest", "config", "task_root", "out_dir", "from_state", "draft_dir"):
        if k in out:
            out[k] = _path(out[k], k)
    for k in ("session_id", "task_id", "draft_id", "recommendation_id"):
        if k in out:
            out[k] = _identifier(out[k], k)
    for k in ("review_digest", "bundle_digest", "config_sha256"):
        if k in out and (not isinstance(out[k], str) or not _DIGEST_RE.fullmatch(out[k])):
            raise ValueError(f"{k} must be a sha256 digest")
    if "config_sha256" in out and "config" not in out:
        raise ValueError("config_sha256 requires config")
    if kind == "dispatch" and "task_id" not in out:
        raise ValueError("dispatch requires task_id")
    if kind in {"dispatch", "stream"} and not (out.get("manifest") or out.get("manifests")):
        raise ValueError("run jobs require an explicit operator task manifest")
    if kind == "stream":
        tasks = out.get("task_ids")
        if not isinstance(tasks, list) or not tasks or len(tasks) > 1024:
            raise ValueError("stream requires a nonempty bounded task_ids list")
        out["task_ids"] = [_identifier(t, "task_id") for t in tasks]
    for k in ("task_roots", "manifests"):
        if k in out:
            if not isinstance(out[k], list) or not 1 <= len(out[k]) <= 64:
                raise ValueError(f"{k} must be a nonempty bounded list")
            out[k] = [_path(p, k) for p in out[k]]
    if kind in {"dispatch", "stream"} and not (out.get("task_root") or out.get("task_roots")):
        raise ValueError("run jobs require explicit operator task roots")
    for k in ("revision", "max_blocks"):
        if k in out and (type(out[k]) is not int or out[k] < 1):
            raise ValueError(f"{k} must be a positive integer")
    for k in ("mock", "unloaded"):
        if k in out and type(out[k]) is not bool:
            raise ValueError(f"{k} must be a boolean")
    if "arm" in out and out["arm"] not in {"main", "stock", "faithful"}:
        raise ValueError("invalid stream arm")
    if "content_hash" in out and (not isinstance(out["content_hash"], str) or not re.fullmatch(r"[a-f0-9]{64}", out["content_hash"])):
        raise ValueError("content_hash must be sha256")
    if len(json.dumps(out)) > 65536:
        raise ValueError("payload is too large")
    return out


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_run_config(repo: Path | str, payload: Mapping[str, Any] | None = None) -> dict[str, str]:
    """The config a run job uses, fixed at enqueue time: an explicit `config`, else the repository's
    `.evoh/evoh.toml` layer pinned by digest (children no longer start inside the repository)."""
    if payload and payload.get("config"):
        return {}
    from .config import repo_config_path

    layer = repo_config_path(Path(repo))
    if layer is None:
        return {}
    return {"config": str(layer.resolve()), "config_sha256": _file_sha256(layer)}


def _pid_identity(pid: int) -> str | None:
    """The process start time, or None when it is gone (a zombie counts as gone)."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    if not fields or fields[0] in ("Z", "X") or len(fields) < 20:
        return None
    return fields[19]


def _job_run_dir(root: Path, job: Mapping[str, Any]) -> Path:
    return Path(job["payload"].get("out_dir") or root / "jobs" / job["id"] / "run")


def _check_state_output_separation(payload: Mapping[str, Any], out: Path) -> None:
    if payload.get("from_state"):
        source = Path(payload["from_state"]).resolve()
        target = out.resolve()
        if source.is_relative_to(target) or target.is_relative_to(source):
            raise SchedulerError("stream output must not overlap its read-only from_state source")


def _previous_published_state(root: Path, jobs: Sequence[Mapping[str, Any]], schedule_id: str) -> tuple[str, str] | None:
    """Resolve CURRENT read-only, then pin an immutable vNNNN, never CURRENT itself.

    Skip jobs that never published any state, but never silently skip a corrupt
    published CURRENT in favor of older learning. The stream validates/copies the
    chosen version and records lineage/epoch/repeated-task evidence itself.
    """
    from .block_stream import StreamDefinitionError, inspect_published_state

    for job in reversed(jobs):
        if job.get("schedule_id") != schedule_id or job["state"] not in TERMINAL:
            continue
        state = _job_run_dir(root, job) / "state"
        current = state / "CURRENT"
        if not current.exists() and not current.is_symlink():
            continue
        try:
            if current.is_symlink():
                raise ValueError("CURRENT must not be a symlink")
            name = current.read_text(encoding="utf-8").strip()
            if not re.fullmatch(r"v[0-9]{4,}", name):
                raise ValueError("unsafe state version")
            version = (state / name).resolve()
            if not version.is_relative_to(state.resolve()):
                raise ValueError("state version escapes its stream")
            info = inspect_published_state(version)
            return info["source_state_dir"], job["id"]
        except (OSError, ValueError, KeyError, TypeError, StreamDefinitionError) as exc:
            raise SchedulerError("invalid published predecessor state") from exc
    return None


@contextmanager
def _flock(path: Path, *, blocking: bool = True) -> Iterator[int]:
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise SchedulerBusy("another scheduler worker owns this queue") from exc
        yield fd
    finally:
        # Do not LOCK_UN: an orphan subprocess can still own this open description.
        os.close(fd)


def _flock_held(path: Path) -> bool:
    """Whether /proc/locks lists a flock on `path` (positive evidence only: Linux hides a lock whose original
    owner died even while an inheriting child still holds it)."""
    try:
        st = os.stat(path)
        rows = Path("/proc/locks").read_text().splitlines()
    except OSError:
        return False
    key = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    return any("FLOCK" in row and "->" not in row and key in row.split() for row in rows)


def _source_settings(root: Path, source: Mapping[str, Any] | None) -> Any:
    """User-level settings as the daemon resolves them (see `start`): an operator settings file or config."""
    source = source if source is not None else _read(root / "settings_source.json", None)
    if isinstance(source, Mapping) and source.get("kind") == "file":
        raw = _read(Path(str(source["path"])))
        if raw is None:
            raise SchedulerError("scheduler settings file is missing")
        return raw
    from .config import scheduler_settings

    if isinstance(source, Mapping) and source.get("kind") == "config":
        return scheduler_settings(Path(source["path"]) if source.get("path") else None,
                                  isolated=source.get("isolated") if isinstance(source.get("isolated"), bool) else None)
    return scheduler_settings()


class Scheduler:
    def __init__(self, root: Path | str | None = None, settings: Any = None, *,
                 source: Mapping[str, Any] | None = None) -> None:
        self.root = Path(root if root is not None else default_root()).expanduser().resolve()
        # Explicit settings are used as given; otherwise user-level settings are resolved lazily, so
        # heartbeat writers never parse configuration.
        self._settings_input = settings
        self._source = source
        self._settings: dict[str, Any] | None = None
        self.settings_error: str | None = None
        self.heartbeat_errors = 0
        self._owner_fd: int | None = None
        self._owner_token: str | None = None
        self._owner_pid: int | None = None
        self._run_lock = threading.Lock()
        self._stop = threading.Event()

    @property
    def settings(self) -> dict[str, Any]:
        if self._settings is None:
            raw = self._settings_input if self._settings_input is not None else _source_settings(self.root, self._source)
            self._settings = _settings(raw)
        return self._settings

    def refresh_settings(self) -> dict[str, Any]:
        """Re-read user-level settings (every daemon loop). A broken source fails closed: zero budgets."""
        if self._settings_input is not None:
            return self.settings
        try:
            self._settings = _settings(_source_settings(self.root, self._source))
            self.settings_error = None
        except (SchedulerError, ValueError, OSError) as exc:
            self._settings = _settings({})
            self._settings["warnings"].append(f"scheduler settings unavailable ({type(exc).__name__}); all budgets are 0")
            self.settings_error = type(exc).__name__
        return self._settings

    def _mkdir(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)

    def _state(self) -> dict[str, Any]:
        state = _read(self.root / "queue.json", {"schema": SCHEMA, "jobs": [], "accounts": {}})
        if not isinstance(state, dict) or state.get("schema") != SCHEMA or not isinstance(state.get("jobs"), list):
            raise SchedulerError("invalid scheduler queue schema")
        jobs = state["jobs"]
        if (not isinstance(state.get("accounts"), dict) or not all(isinstance(j, dict) for j in jobs)
                or len({j.get("id") for j in jobs}) != len(jobs)):
            raise SchedulerError("invalid scheduler accounts or duplicate job ids")
        if not isinstance(state.setdefault("schedules", {}), dict):
            raise SchedulerError("invalid scheduler schedule overrides")
        try:
            for day, amounts in state["accounts"].items():
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not isinstance(amounts, dict) or set(amounts) - set(KINDS):
                    raise ValueError("invalid daily account")
                for cost in amounts.values():
                    _number(cost, "daily spend")
        except (ValueError, TypeError) as exc:
            raise SchedulerError("invalid scheduler daily accounting") from exc
        for job in jobs:
            try:
                if job["state"] not in TERMINAL | {"queued", "running"}:
                    raise ValueError("unknown job state")
                validate_payload(job["kind"], job["payload"])
                if _number(job["cap_usd"], "cap", positive=True) < 0.000001:
                    raise ValueError("job cap is below accounting precision")
                _number(job["spent_usd"], "spent")
                if job["kind"] in {"dispatch", "stream"} and job.get("confirmed") is not True:
                    raise ValueError("unconfirmed run job")
                if (job["kind"] == "dispatch" and job["state"] not in TERMINAL
                        and any(k not in job["payload"] for k in DISPATCH_LINK_FIELDS)):
                    raise ValueError("dispatch job is not linked to a confirmed draft")
                if not isinstance(job["attempts"], list) or type(job["max_attempts"]) is not int:
                    raise ValueError("invalid attempts")
                if job["state"] == "running" and not job["attempts"]:
                    raise ValueError("running job without attempt")
            except (KeyError, ValueError, TypeError) as exc:
                raise SchedulerError("invalid durable job") from exc
        if sum(j["state"] == "running" for j in jobs) > 1:
            raise SchedulerError("queue invariant violated: multiple running jobs")
        return state

    def _save(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.root / "queue.json", state)

    @contextmanager
    def _transaction(self) -> Iterator[dict[str, Any]]:
        self._mkdir()
        with _flock(self.root / "state.lock"):
            yield self._state()

    @contextmanager
    def worker(self, *, wait_s: float = 0.0) -> Iterator["Scheduler"]:
        """Hold exclusive ownership across a daemon loop or recovery transaction."""
        if self._owner_fd is not None:
            raise SchedulerBusy("this scheduler already has a worker")
        self._mkdir()
        fd = os.open(self.root / "owner.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            deadline = time.monotonic() + wait_s
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise SchedulerBusy("another scheduler worker owns this queue") from exc
                    time.sleep(0.05)
            self._owner_fd = fd
            self._owner_token = uuid.uuid4().hex
            self._owner_pid = os.getpid()
            record: dict[str, Any] = {}
            try:
                record_lock_owner(fd)
                record = {"pid": os.getpid(), "pid_start": _pid_identity(os.getpid()), "host": socket.gethostname(),
                          "token": self._owner_token, "started_at": time.time()}
                atomic_write_json(self.root / "owner.json", record)
                yield self
            finally:
                if record:
                    try:
                        # A living process that no longer owns the queue is not its owner (see _owner_live).
                        atomic_write_json(self.root / "owner.json", {**record, "released_at": time.time()})
                    except OSError:
                        pass
                self._owner_fd = None
                self._owner_token = None
                self._owner_pid = None
        finally:
            # Do not LOCK_UN: an orphan subprocess can still own this open description.
            os.close(fd)

    @staticmethod
    def _remaining(job: Mapping[str, Any]) -> float:
        return max(0.0, round(job["cap_usd"] - job["spent_usd"], 9))

    def _repo_limit(self, repo: str | None, kind: str) -> float | None:
        if not repo:
            return None
        from .config import scheduler_repo_limits

        try:
            return scheduler_repo_limits(Path(repo))["daily_budgets"].get(kind)
        except Exception:  # noqa: BLE001 - an unreadable repository limit fails closed
            return 0.0

    def _usage(self, state: Mapping[str, Any], kind: str, now: float, repo: str | None = None) -> tuple[float, float]:
        day = _day(now)
        jobs = [j for j in state["jobs"] if j["kind"] == kind and (repo is None or j["payload"].get("repo") == repo)]
        if repo is None:
            spent = float(state["accounts"].get(day, {}).get(kind, 0.0))
        else:
            spent = sum(float(a.get("spend_usd") or 0.0) for j in jobs for a in j["attempts"]
                        if "spend_usd" in a and _day(a["started_at"]) == day)
        committed = sum(self._remaining(j) for j in jobs if j["state"] in {"queued", "running"})
        return round(spent, 9), round(committed, 9)

    def _budget(self, state: Mapping[str, Any], kind: str, now: float, repo: str | None = None) -> dict[str, Any]:
        cap = self.settings["daily_budgets"][kind]
        spent, committed = self._usage(state, kind, now)
        out: dict[str, Any] = {"cap_usd": cap, "spent_usd": spent, "committed_usd": committed,
                               "remaining_usd": max(0.0, round(cap - spent - committed, 9))}
        limit = self._repo_limit(repo, kind)
        if limit is not None and limit < cap:
            rspent, rcommitted = self._usage(state, kind, now, repo)
            out["repository"] = {"repo": repo, "cap_usd": limit, "spent_usd": rspent, "committed_usd": rcommitted,
                                 "remaining_usd": max(0.0, round(limit - rspent - rcommitted, 9))}
        return out

    @staticmethod
    def _constraints(budget: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        return [budget, *([budget["repository"]] if "repository" in budget else [])]

    def enqueue(self, kind: str, payload: Mapping[str, Any], cap_usd: float, *, confirmed: bool = False,
                idempotency_key: str | None = None, max_attempts: int | None = None,
                not_before: float | None = None, now: float | None = None,
                schedule_id: str | None = None, cadence_s: float | None = None,
                inherit_previous: bool = False) -> dict[str, Any]:
        payload = validate_payload(kind, payload)
        cap = _number(cap_usd, "cap_usd", positive=True)
        # SpendGuard reports at micro-dollar precision. Never round a positive
        # authorization down to zero, or let the comparison epsilon admit paid
        # work under the default zero-dollar budget.
        if cap < 0.000001:
            raise ValueError("cap_usd must be at least one micro-dollar")
        now = time.time() if now is None else _number(now, "now")
        if kind in {"dispatch", "stream"} and confirmed is not True:
            raise SchedulerError("operator confirmation is required for run jobs")
        if kind == "dispatch":
            if any(k not in payload for k in DISPATCH_LINK_FIELDS):
                raise SchedulerError("a dispatch job must name its confirmed draft (draft_dir, review and bundle digests)")
            from .dispatch import check_confirmed_payload

            try:
                check_confirmed_payload(payload, cap_usd=cap)
            except (PermissionError, ValueError, OSError) as exc:
                raise SchedulerError(f"dispatch is not linked to a confirmed draft: {exc}") from None
        elif kind == "stream":
            payload = {**payload, **resolve_run_config(payload["repo"], payload)}
        attempts = self.settings["max_attempts"] if max_attempts is None else max_attempts
        if type(attempts) is not int or not 1 <= attempts <= self.settings["max_attempts"]:
            raise ValueError("max_attempts exceeds the configured bound")
        if idempotency_key is not None and (not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 512):
            raise ValueError("invalid idempotency_key")
        fingerprint = hashlib.sha256(json.dumps([kind, payload, cap], sort_keys=True).encode()).hexdigest()
        key = hashlib.sha256(idempotency_key.encode()).hexdigest() if idempotency_key else None
        if schedule_id is not None:
            _identifier(schedule_id, "schedule_id")
            if kind != "stream":
                raise ValueError("only streams may have a recurring schedule")
            cadence_s = _number(cadence_s, "cadence_s", positive=True)
        if type(inherit_previous) is not bool or inherit_previous and schedule_id is None:
            raise ValueError("inherit_previous requires an explicit recurring stream schedule")
        with self._transaction() as state:
            previous = None
            source_job = None
            fresh_override = False
            if schedule_id is not None:
                previous = next((j for j in reversed(state["jobs"]) if j.get("schedule_id") == schedule_id), None)
                if previous and (previous["state"] in {"queued", "running"} or now < previous["created_at"] + cadence_s):
                    return {**previous, "enqueue_status": "existing"}
                if previous:
                    blocked = None
                    override = state["schedules"].get(schedule_id) or {}
                    if not inherit_previous:
                        blocked = "continuation_not_enabled"
                    elif previous["payload"]["repo"] != payload["repo"]:
                        blocked = "schedule_repository_changed"
                    else:
                        try:
                            pinned = _previous_published_state(self.root, state["jobs"], schedule_id)
                        except SchedulerError:
                            pinned = None
                            blocked = "invalid_previous_state"
                        if pinned is not None:
                            payload = {**payload, "from_state": pinned[0]}
                            source_job = pinned[1]
                        elif blocked is None:
                            blocked = "previous_state_unavailable"
                    if blocked in {"previous_state_unavailable", "invalid_previous_state"} and override.get("fresh"):
                        # The operator explicitly accepted one occurrence without inherited state.
                        blocked, fresh_override = None, True
                    if blocked:
                        if previous.get("schedule_blocked_reason") != blocked:
                            previous["schedule_blocked_reason"] = blocked
                            self._save(state)
                        return {**previous, "enqueue_status": "blocked", "blocked_reason": blocked,
                                **({"unblock": f"evoh scheduler unblock {schedule_id} --fresh"}
                                   if blocked in {"previous_state_unavailable", "invalid_previous_state"} else {})}
                fingerprint = hashlib.sha256(json.dumps([kind, payload, cap], sort_keys=True).encode()).hexdigest()
            for job in state["jobs"]:
                if key and job.get("idempotency_key") == key and job["state"] in DEDUPLICATING:
                    if job["fingerprint"] != fingerprint:
                        raise SchedulerError("idempotency key already names a different job")
                    return {**job, "enqueue_status": "existing"}
            if sum(j["state"] in {"queued", "running"} for j in state["jobs"]) >= self.settings["max_queue"]:
                raise QueueFull("scheduler queue is full")
            budget = self._budget(state, kind, now, payload["repo"])
            for limit in self._constraints(budget):
                scope = "repository " if limit is not budget else ""
                if limit["cap_usd"] <= 0 or limit["remaining_usd"] <= 0 or cap > limit["remaining_usd"] + 1e-9:
                    raise BudgetRefused(f"{kind} cap ${cap:.4f} exceeds the remaining {scope}daily budget "
                                        f"${limit['remaining_usd']:.4f}")
            job = {"id": uuid.uuid4().hex, "kind": kind, "payload": payload, "cap_usd": cap, "spent_usd": 0.0,
                   "state": "queued", "confirmed": confirmed is True, "created_at": now,
                   "not_before": now if not_before is None else _number(not_before, "not_before"),
                   "max_attempts": attempts, "attempts": [], "idempotency_key": key, "fingerprint": fingerprint}
            retried = [j["id"] for j in state["jobs"] if key and j.get("idempotency_key") == key and j["state"] == "failed"]
            if retried:
                job["retry_of"] = retried[-1]
            if schedule_id is not None:
                base = payload.get("out_dir")
                out = Path(base) / f"occurrence-{job['id']}" if base else self.root / "jobs" / job["id"] / "run"
                job["payload"] = {**payload, "out_dir": str(out)}
                job.update(schedule_id=schedule_id, cadence_s=cadence_s, inherit_previous=inherit_previous,
                           out_dir_base=base, source_job_id=source_job)
                if fresh_override:
                    job["fresh_after_unblock"] = True
                    state["schedules"].pop(schedule_id, None)
                if previous:
                    previous.pop("schedule_blocked_reason", None)
            _check_state_output_separation(job["payload"], _job_run_dir(self.root, job))
            state["jobs"].append(job)
            self._save(state)
            return {**job, "enqueue_status": "added"}

    def unblock_schedule(self, schedule_id: str, *, fresh: bool, now: float | None = None) -> dict[str, Any]:
        """Operator action: let a schedule whose predecessor published no (valid) state start one occurrence
        without inherited state. Nothing is enqueued here; the next configured occurrence uses it."""
        _identifier(schedule_id, "schedule_id")
        if fresh is not True:
            raise ValueError("unblock requires --fresh: the next occurrence starts without inherited state")
        now = time.time() if now is None else _number(now, "now")
        with self._transaction() as state:
            previous = next((j for j in reversed(state["jobs"]) if j.get("schedule_id") == schedule_id), None)
            if previous is None:
                raise SchedulerError("unknown schedule id")
            state["schedules"][schedule_id] = {"fresh": True, "requested_at": now}
            self._save(state)
            return {"schedule_id": schedule_id, "fresh": True, "previous_job_id": previous["id"],
                    "blocked_reason": previous.get("schedule_blocked_reason")}

    def heartbeat(self, repo: Path | str, session_id: str, *, active: bool = True,
                  idle: bool = False, now: float | None = None, idle_since: float | None = None) -> dict[str, Any]:
        """Active work pauses heavy jobs; idle records `idle_since`; neither (unloaded) releases the session."""
        repo = _path(str(repo), "repo")
        _identifier(session_id, "session_id")
        if type(active) is not bool:
            raise ValueError("active must be boolean")
        if type(idle) is not bool or active and idle:
            raise ValueError("idle must be boolean and cannot accompany active")
        now = time.time() if now is None else _number(now, "now")
        since = (now if idle_since is None else _number(idle_since, "idle_since")) if idle else None
        self._mkdir()
        directory = self.root / "foreground"
        directory.mkdir(mode=0o700, exist_ok=True)
        key = hashlib.sha256(f"{repo}\0{session_id}".encode()).hexdigest()
        body = {"repo": repo, "session_id": session_id, "active": active, "idle": idle, "idle_since": since,
                "updated_at": now}
        _quick_write_json(directory / f"{key}.json", body)
        return body

    write_heartbeat = heartbeat

    def enqueue_configured_streams(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """Operator-owned user-level [scheduler].background_streams is standing authorization.

        Each mapping must supply repo, task_ids, task_roots, manifest(s), cap_usd,
        cadence_s; optional id/enabled and other validated stream parameters.
        inherit_previous=true enables later occurrences, using the last published
        predecessor version; without it a schedule is one-shot. out_dir is a BASE
        for unique occurrence directories, not a repeatedly resumed stream. Slots
        deduplicate across restarts. No implicit task roots, manifests or selection.
        Each returned row carries `enqueue_status`: added, existing, blocked or refused.
        """
        now = time.time() if now is None else _number(now, "now")
        schedules = self.settings.get("background_streams", [])
        if not isinstance(schedules, list):
            raise ValueError("background_streams must be a list")
        rows = []
        names: set[str] = set()
        for index, raw in enumerate(schedules):
            if not isinstance(raw, Mapping):
                raise ValueError("background stream must be a mapping")
            if "enabled" in raw and type(raw["enabled"]) is not bool:
                raise ValueError("background stream enabled must be boolean")
            if raw.get("enabled", True) is False:
                continue
            data = dict(raw)
            name = _identifier(data.pop("id", f"stream-{index}"), "stream schedule id")
            if name in names:
                raise ValueError("background stream schedule ids must be unique")
            names.add(name)
            data.pop("enabled", None)
            cadence = _number(data.pop("cadence_s", None), "stream cadence_s", positive=True)
            cap = _number(data.pop("cap_usd", None), "stream cap_usd", positive=True)
            inherit = data.pop("inherit_previous", False)
            if type(inherit) is not bool:
                raise ValueError("inherit_previous must be boolean")
            # Validate even if today's budget is exhausted: typos must fail closed.
            payload = validate_payload("stream", data)
            try:
                rows.append(self.enqueue("stream", payload, cap, confirmed=True, now=now,
                                         idempotency_key=f"schedule:{name}:{int(now // cadence)}",
                                         schedule_id=name, cadence_s=cadence, inherit_previous=inherit))
            except (BudgetRefused, QueueFull) as exc:
                rows.append({"schedule_id": name, "enqueue_status": "refused", "reason": type(exc).__name__})
        return rows

    def _heartbeats(self) -> list[dict[str, Any]]:
        result, bad = [], 0
        directory = self.root / "foreground"
        for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
            try:
                body = json.loads(path.read_text(encoding="utf-8"))
                if (not isinstance(body, dict) or type(body.get("active")) is not bool
                        or not isinstance(body.get("repo"), str) or not isinstance(body.get("session_id"), str)):
                    raise ValueError("invalid heartbeat")
                body["updated_at"] = _number(body.get("updated_at"), "heartbeat updated_at")
                if body.get("idle_since") is not None:
                    body["idle_since"] = _number(body["idle_since"], "heartbeat idle_since")
            except (OSError, ValueError, TypeError):
                # A malformed or half-written heartbeat never stops the queue.
                bad += 1
                continue
            result.append(body)
        self.heartbeat_errors = bad
        return result

    def _foreground_reason(self, beats: Sequence[Mapping[str, Any]], now: float) -> str | None:
        fresh = [h for h in beats if now - h["updated_at"] < self.settings["heartbeat_ttl_s"]]
        if any(h["active"] for h in fresh):
            return "foreground_active"
        if any(h.get("idle") and now - float(h.get("idle_since") or h["updated_at"]) < self.settings["foreground_idle_s"]
               for h in fresh):
            return "foreground_recent"
        return None

    def _session_quiet_reason(self, job: Mapping[str, Any], beats: Sequence[Mapping[str, Any]], now: float) -> str | None:
        from .profiles import load_repo_config

        repo_settings = load_repo_config(Path(job["payload"]["repo"]))
        quiet_s = repo_settings.idle_minutes * 60 if repo_settings.installed else self.settings["quiet_s"]
        matching = [h for h in beats if h["repo"] == job["payload"]["repo"] and
                    (not job["payload"].get("session_id") or h["session_id"] == job["payload"]["session_id"])]
        for h in matching:
            if h["active"]:
                origin = now if now - h["updated_at"] < self.settings["heartbeat_ttl_s"] else h["updated_at"]
            elif h.get("idle"):
                origin = float(h.get("idle_since") or h["updated_at"])
            else:
                continue  # unloaded
            if now - origin < quiet_s:
                return "session_not_quiet"
        if not matching and now - job["created_at"] < quiet_s:
            return "session_not_quiet"
        return None

    def _block_reason(self, state: Mapping[str, Any], job: Mapping[str, Any], now: float,
                      beats: Sequence[Mapping[str, Any]], handler_kinds: set[str] | None) -> str | None:
        budget = self._budget(state, job["kind"], now, job["payload"].get("repo"))
        limits = self._constraints(budget)
        if self._remaining(job) > min(c["cap_usd"] for c in limits) + 1e-9:
            return "cap_exceeds_daily_budget"
        if now < job["not_before"]:
            return "not_before"
        if any(c["spent_usd"] + c["committed_usd"] > c["cap_usd"] + 1e-9 for c in limits):
            return "daily_budget"
        foreground = self._foreground_reason(beats, now)
        if foreground == "foreground_active" or (foreground and job["kind"] in HEAVY_KINDS):
            return foreground
        if job["kind"] == "distill" and not job["payload"].get("unloaded"):
            quiet = self._session_quiet_reason(job, beats, now)
            if quiet:
                return quiet
        if handler_kinds is not None and job["kind"] not in handler_kinds:
            return "handler_unavailable"
        return None

    def _schedule(self, state: Mapping[str, Any], now: float, beats: Sequence[Mapping[str, Any]],
                  handler_kinds: set[str] | None) -> list[tuple[dict[str, Any], str | None]]:
        """Every queued job with its blocking reason, in queue order (None: eligible)."""
        rows: list[tuple[dict[str, Any], str | None]] = []
        blocked: dict[tuple[str, Any], str] = {}
        for job in state["jobs"]:
            if job["state"] != "queued":
                continue
            reason = self._block_reason(state, job, now, beats, handler_kinds)
            if reason != "cap_exceeds_daily_budget":
                group = (job["kind"], job["payload"].get("repo"))
                if reason is None and group in blocked:
                    reason = "behind:" + blocked[group]
                if reason is not None:
                    blocked.setdefault(group, job["id"])
            rows.append((job, reason))
        return rows

    @staticmethod
    def _charge(state: dict[str, Any], job: dict[str, Any], cost: float, now: float) -> None:
        attempt = job["attempts"][-1]
        attempt.update(ended_at=now, spend_usd=cost)
        job["spent_usd"] = round(job["spent_usd"] + cost, 9)
        # Charged on the UTC day the attempt started: a job crossing midnight is not charged on both days.
        account = state["accounts"].setdefault(_day(attempt["started_at"]), {})
        account[job["kind"]] = round(account.get(job["kind"], 0.0) + cost, 9)

    def _recover(self, state: dict[str, Any], now: float) -> bool:
        changed = False
        for job in state["jobs"]:
            if job["state"] == "running":
                cost = self._remaining(job)
                if job["kind"] in {"dispatch", "stream"}:
                    run_dir = _job_run_dir(self.root, job)
                    observed = _observed_run_cost(run_dir / "ledger.jsonl")
                    if observed is not None:
                        cost = max(cost, observed)
                self._charge(state, job, cost, now)
                job.update(state="interrupted", ended_at=now, reason="worker_lost_unknown_outcome")
                job["credentials_scrubbed"] = _scrub_job_credentials(self.root, job)
                changed = True
        return changed

    def recover(self, *, now: float | None = None) -> dict[str, Any]:
        """Recover only under ownership; never steal work from a living worker."""
        with self.worker():
            with self._transaction() as state:
                self._recover(state, time.time() if now is None else _number(now, "now"))
                self._save(state)
                return state

    def run_once(self, handlers: Mapping[str, Handler] | None = None, *, now: float | None = None) -> dict[str, Any]:
        if self._owner_fd is not None and self._owner_pid != os.getpid():
            raise SchedulerBusy("an inherited worker lock is not permission to dispatch another queue job")
        if not self._run_lock.acquire(blocking=False):
            raise SchedulerBusy("this worker is already executing a job")
        try:
            if self._owner_fd is None:
                with self.worker():
                    return self._run_once(handlers, now)
            return self._run_once(handlers, now)
        finally:
            self._run_lock.release()

    def _run_once(self, handlers: Mapping[str, Handler] | None, now: float | None) -> dict[str, Any]:
        stamp = time.time() if now is None else _number(now, "now")
        handler_map = production_handlers() if handlers is None else dict(handlers)
        failed_fast: list[dict[str, Any]] = []
        with self._transaction() as state:
            changed = self._recover(state, stamp)
            if self.stop_requested():
                if changed:
                    self._save(state)
                return {"status": "stopped"}
            picked, first_blocked = None, None
            for job, reason in self._schedule(state, stamp, self._heartbeats(), set(handler_map)):
                if reason == "cap_exceeds_daily_budget":
                    # The daemon's own budget can never admit it: fail now, nothing was spent.
                    job.update(state="failed", reason=reason, ended_at=stamp, result={"spend_usd": 0.0})
                    failed_fast.append(job)
                    changed = True
                elif reason is None:
                    picked = job
                    break
                elif first_blocked is None:
                    first_blocked = (job, reason)
            if picked is None:
                if changed:
                    self._save(state)
                if first_blocked is not None:
                    return {"status": "paused", "reason": first_blocked[1], "job_id": first_blocked[0]["id"],
                            "failed_fast": [j["id"] for j in failed_fast]}
                if failed_fast:
                    return {"status": "failed", "reason": "cap_exceeds_daily_budget", "job_id": failed_fast[0]["id"],
                            "job": dict(failed_fast[0]), "failed_fast": [j["id"] for j in failed_fast]}
                return {"status": "idle"}
            handler = handler_map[picked["kind"]]
            cap = self._remaining(picked)
            picked["attempts"].append({"started_at": stamp, "cap_usd": cap})
            picked.update(state="running", started_at=stamp)
            self._save(state)
            snapshot = json.loads(json.dumps(picked))
        context = JobContext(self, snapshot, cap)
        result: Mapping[str, Any] = {}
        retry = False
        reason = None
        try:
            raw = handler(snapshot, context)
            if raw is not None and not isinstance(raw, Mapping):
                raise ValueError("handler result must be a mapping")
            result = dict(raw or {})
            # Validate BEFORE publishing so non-JSON data cannot strand a running job.
            json.dumps(result, allow_nan=False)
            cost = cap if result.get("spend_usd") is None else _number(result["spend_usd"], "handler spend_usd")
            outcome = "failed" if result.get("status") == "failed" else "succeeded"
            if outcome == "failed":
                reason = "handler_failed"
        except JobRefused as exc:
            cost, outcome, reason, result = 0.0, "failed", exc.reason, {"refused": exc.reason, "spend_usd": 0.0}
        except RetryableError as exc:
            cost, retry, outcome, reason = exc.spend_usd, True, "failed", "retryable_failure"
        except Exception as exc:  # noqa: BLE001 - ambiguous failures consume remaining cap; no raw error text persisted
            cost, outcome, reason = cap, "failed", type(exc).__name__
        finally:
            context.close()
        ended = time.time() if now is None else stamp
        with self._transaction() as state:
            job = next(j for j in state["jobs"] if j["id"] == snapshot["id"])
            self._charge(state, job, cost, ended)
            if self._cancel_requested(job["id"]):
                outcome, reason, retry = "cancelled", "operator_cancelled", False
            if retry and len(job["attempts"]) < job["max_attempts"] and self._remaining(job) > 1e-9 and not self.stop_requested():
                outcome = "queued"
                job["not_before"] = ended + self.settings["retry_delay_s"]
            job.update(state=outcome, result=dict(result), reason=reason, ended_at=ended)
            self._save(state)
        self._clear_cancel(snapshot["id"])
        return {"status": outcome, "job_id": job["id"], "job": dict(job)}

    def stop_requested(self) -> bool:
        if self._stop.is_set():
            return True
        request = _read(self.root / "stop.json", {})
        return bool(self._owner_token and request.get("token") == self._owner_token)

    def _cancel_path(self, job_id: str) -> Path:
        return self.root / "cancel" / f"{_identifier(job_id, 'job id')}.json"

    def _cancel_requested(self, job_id: str) -> bool:
        return self._cancel_path(job_id).is_file()

    def _clear_cancel(self, job_id: str) -> None:
        try:
            self._cancel_path(job_id).unlink()
        except FileNotFoundError:
            pass

    def cancel(self, job_id: str, *, now: float | None = None) -> dict[str, Any]:
        """Operator action. A queued job is cancelled at once (no charge); a running job's child group is
        terminated and the job settles as cancelled with its observed (or unknown: full remaining) cost."""
        now = time.time() if now is None else _number(now, "now")
        _identifier(job_id, "job id")
        with self._transaction() as state:
            job = next((j for j in state["jobs"] if j["id"] == job_id), None)
            if job is None:
                raise SchedulerError("unknown job id")
            if job["state"] == "queued":
                job.update(state="cancelled", reason="operator_cancelled", ended_at=now)
                self._save(state)
                return {"status": "cancelled", "job": dict(job)}
            if job["state"] != "running":
                raise SchedulerError(f"job is already {job['state']}")
            path = self._cancel_path(job_id)
            path.parent.mkdir(mode=0o700, exist_ok=True)
            atomic_write_json(path, {"job_id": job_id, "requested_at": now})
            child = job.get("child") or {}
        pid = child.get("pid")
        if pid and child.get("pid_start") and _pid_identity(pid) == child["pid_start"]:
            _signal_group(pid, signal.SIGTERM)
        return {"status": "cancel_requested", "job_id": job_id}

    def prune(self, *, now: float | None = None) -> dict[str, Any]:
        """Drop terminal jobs older than `retention_s` (keeping each schedule's latest occurrence), old daily
        accounts, and stale heartbeat files. Job artifact and run directories are kept."""
        now = time.time() if now is None else _number(now, "now")
        cutoff = now - self.settings["retention_s"]
        with self._transaction() as state:
            latest = {}
            for job in state["jobs"]:
                if job.get("schedule_id"):
                    latest[job["schedule_id"]] = job["id"]
            keep_ids = set(latest.values())
            before = len(state["jobs"])
            state["jobs"] = [j for j in state["jobs"] if j["state"] not in TERMINAL or j["id"] in keep_ids
                             or float(j.get("ended_at") or j["created_at"]) >= cutoff]
            oldest = _day(cutoff)
            accounts = {d: v for d, v in state["accounts"].items() if d >= oldest}
            removed_days = len(state["accounts"]) - len(accounts)
            state["accounts"] = accounts
            removed = before - len(state["jobs"])
            if removed or removed_days:
                self._save(state)
        stale = 0
        directory = self.root / "foreground"
        for path in directory.glob("*.json") if directory.is_dir() else []:
            try:
                body = json.loads(path.read_text(encoding="utf-8"))
                old = now - float(body["updated_at"]) > max(86400.0, 4 * self.settings["heartbeat_ttl_s"])
            except (OSError, ValueError, TypeError, KeyError):
                old = True
            if old:
                path.unlink(missing_ok=True)
                stale += 1
        return {"jobs_removed": removed, "accounts_removed": removed_days, "heartbeats_removed": stale}

    def status(self, *, now: float | None = None) -> dict[str, Any]:
        return status(self.root, self._settings_input, now=now, scheduler=self)


def _lower_priority(pid: int, settings: Mapping[str, Any]) -> None:
    """Best effort, only lower one process's CPU and I/O priority."""
    ionice = shutil.which("ionice")
    try:
        if os.getpriority(os.PRIO_PROCESS, pid) < settings["nice"]:
            os.setpriority(os.PRIO_PROCESS, pid, settings["nice"])
        if ionice:
            args = [ionice, "-c", str(settings["ionice_class"])]
            if settings["ionice_class"] == 2:
                current = subprocess.run([ionice, "-p", str(pid)], capture_output=True, text=True, timeout=2)
                if "idle" in current.stdout:
                    return  # never raise an already idle process's I/O priority
                args.extend(["-n", "7"])
            subprocess.run([*args, "-p", str(pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
    except (OSError, subprocess.SubprocessError):
        pass


def _process_tree(pid: int) -> set[int]:
    """`pid` and its live descendants (one /proc scan)."""
    parents: dict[int, int] = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            parents[int(path.parent.name)] = int(path.read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
    tree, frontier = {pid}, [pid]
    while frontier:
        parent = frontier.pop()
        for child, ppid in parents.items():
            if ppid == parent and child not in tree:
                tree.add(child)
                frontier.append(child)
    return tree


def _pids_with_token(token: str) -> list[int]:
    """Processes whose environment carries a child launch token (covers the Popen-to-record window)."""
    needle = f"EVOH_SCHEDULER_CHILD_TOKEN={token}".encode()
    found = []
    for path in Path("/proc").glob("[0-9]*/environ"):
        try:
            if needle in path.read_bytes().split(b"\0"):
                found.append(int(path.parent.name))
        except (OSError, ValueError):
            continue
    return found


def _scrub_job_credentials(root: Path, job: Mapping[str, Any]) -> int:
    """Scrub provider credentials a killed child seeded into its gateway state (no gateway can be running:
    recovery holds the owner lock that every live child inherits)."""
    try:
        from .gateway import scrub_stale_credentials
    except Exception:  # noqa: BLE001
        return 0
    count = 0
    for directory in {root / "jobs" / job["id"], _job_run_dir(root, job)}:
        try:
            count += len(scrub_stale_credentials(directory))
        except Exception:  # noqa: BLE001 - best effort; never blocks recovery
            continue
    return count


class JobContext:
    """Trusted handler services; injected handlers need not touch provider modules."""
    def __init__(self, scheduler: Scheduler, job: Mapping[str, Any], cap_usd: float) -> None:
        self.scheduler, self.job, self.cap_usd = scheduler, job, cap_usd
        self.idempotency_key = job["id"]
        self.artifact_dir = scheduler.root / "jobs" / job["id"]
        self.artifact_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._ledger: Any = None
        self._guard: Any = None

    @property
    def spend_guard(self) -> Any:
        if self._guard is None:
            from .ledger import BudgetLedger, ObservableUnits
            from .pilot import SpendGuard

            self._ledger = BudgetLedger(ObservableUnits(requests=10000, max_output_tokens=100_000_000,
                                                      wall_seconds=10_000_000),
                                        journal_path=self.artifact_dir / f"spend-{len(self.job['attempts'])}.jsonl")
            self._guard = SpendGuard(self._ledger, cap_usd=self.cap_usd, margin_usd=0.0)
        return self._guard

    def close(self) -> None:
        if self._ledger is not None:
            self._ledger.close()

    def _record_child(self, update: Mapping[str, Any]) -> None:
        scheduler = self.scheduler
        with scheduler._transaction() as state:
            job = next(j for j in state["jobs"] if j["id"] == self.job["id"])
            job["child"] = {**(job.get("child") or {}), **update}
            scheduler._save(state)

    def run_process(self, argv: Sequence[str], *, cwd: Path | None = None) -> int:
        """Trusted adapter only. No queue payload can supply argv; never uses a shell.

        Python children start with `-P` and `PACKAGE_ROOT` first on PYTHONPATH, in the job's artifact
        directory (or PACKAGE_ROOT), never inside a repository (C1). Keep the worker flock alive in the
        child across daemon SIGKILL. The child is recorded (an intent with a launch token) before it is
        spawned. Child groups are terminated on stop or cancel, with a bounded grace period, before
        settling the job.
        """
        scheduler = self.scheduler
        if scheduler.stop_requested() or scheduler._cancel_requested(self.job["id"]):
            raise JobRefused("stopped_before_launch")
        workdir = self.artifact_dir.resolve() if cwd is None else Path(cwd).resolve()
        if workdir != PACKAGE_ROOT and not workdir.is_relative_to(self.artifact_dir.resolve()):
            raise SchedulerError("a child must start in its job artifact directory or the EvoH package root")
        argv = list(argv)
        if argv and argv[0] == sys.executable and argv[1:2] != ["-P"]:
            argv.insert(1, "-P")
        # A daemon's launch-time EVOH_CONFIG belongs to its launch repository, not
        # every subsequently queued repository. A run's explicit payload config
        # still wins through the fixed --config CLI flag.
        env = python_child_env()
        env.pop("EVOH_CONFIG", None)
        launch = uuid.uuid4().hex
        env["EVOH_SCHEDULER_OWNER_FD"] = str(scheduler._owner_fd)
        env["EVOH_SCHEDULER_OWNER_TOKEN"] = str(scheduler._owner_token)
        env["EVOH_SCHEDULER_CHILD_TOKEN"] = launch
        self._record_child({"launch_token": launch, "owner_token": scheduler._owner_token, "intent_at": time.time()})
        with (self.artifact_dir / "process.log").open("a", encoding="utf-8") as log:
            process = subprocess.Popen(argv, cwd=workdir, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                       pass_fds=(scheduler._owner_fd,))
            try:
                self._record_child({"pid": process.pid, "pid_start": _pid_identity(process.pid)})
                lowered: set[int] = set()
                next_check, stop_at = 0.0, None
                while process.poll() is None:
                    if scheduler.stop_requested() or scheduler._cancel_requested(self.job["id"]):
                        if stop_at is None:
                            stop_at = time.monotonic()
                            _signal_group(process.pid, signal.SIGTERM)
                        elif time.monotonic() - stop_at > 10:
                            _signal_group(process.pid, signal.SIGKILL)
                    elif time.monotonic() >= next_check:
                        next_check = time.monotonic() + PRIORITY_CHECK_S
                        if scheduler._foreground_reason(scheduler._heartbeats(), time.time()):
                            # Each new process is lowered once; lowering is never undone.
                            for pid in sorted(_process_tree(process.pid) - lowered):
                                _lower_priority(pid, scheduler.settings)
                                lowered.add(pid)
                    time.sleep(0.1)
                return process.wait()
            finally:
                # Disk/heartbeat errors and handler cancellation must not leave an
                # unobserved child beside the daemon's next queue job (I1).
                if process.poll() is None:
                    _signal_group(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        _signal_group(process.pid, signal.SIGKILL)
                        process.wait()


def _signal_group(pid: int, signum: int) -> None:
    try:
        os.killpg(pid, signum)
    except ProcessLookupError:
        pass


def _verify_config(payload: Mapping[str, Any]) -> None:
    if payload.get("config_sha256"):
        try:
            current = _file_sha256(Path(payload["config"]))
        except OSError:
            raise JobRefused("config_missing") from None
        if current != payload["config_sha256"]:
            raise JobRefused("config_changed_since_enqueue")


def _run_job(job: Mapping[str, Any], context: JobContext) -> Mapping[str, Any]:
    """Fixed stream CLI adapter; CLI constructs the real per-run SpendGuard."""
    payload = validate_payload(job["kind"], job["payload"])
    out = _job_run_dir(context.scheduler.root, job)
    _check_state_output_separation(payload, out)
    if job["kind"] == "dispatch":
        from .dispatch import verify_dispatch_job

        try:
            verify_dispatch_job(payload)
        except (PermissionError, ValueError, OSError, KeyError, TypeError):
            raise JobRefused("dispatch_verification_failed") from None
    _verify_config(payload)
    tasks = [payload["task_id"]] if job["kind"] == "dispatch" else payload["task_ids"]
    args = ["stream", "--out-dir", str(out), "--arm", payload.get("arm", "main"),
            "--cap-usd", str(context.cap_usd), "--margin-usd", "0", "--parallel", "1"]
    if "max_blocks" in payload or job["kind"] == "dispatch":
        args.extend(["--max-blocks", str(payload.get("max_blocks", 1))])
    if payload.get("from_state"):
        args.extend(["--from-state", payload["from_state"]])
    for manifest in ([payload["manifest"]] if payload.get("manifest") else []) + payload.get("manifests", []):
        args.extend(["--manifest", manifest])
    for task in tasks:
        args.extend(["--task", task])
    for root in payload.get("task_roots", []):
        args.extend(["--tasks-dir", root])
    if payload.get("task_root"):
        args.extend(["--tasks-dir", payload["task_root"]])
    if payload.get("config"):
        args.extend(["--config", payload["config"]])
    if payload.get("mock"):
        args.append("--mock")
    rc = context.run_process(python_module_argv("core.cli", *args))
    # Read only our run's ledger, never its task bundles. Use the same accounting
    # (including unknown-call allowances) as the real run's SpendGuard. If the
    # ledger is absent or damaged, retain the full authorized cap instead.
    cost = _observed_run_cost(out / "ledger.jsonl")
    try:
        delivery = _selected_results(out, tasks)
    except (SchedulerError, OSError, ValueError, KeyError, TypeError) as exc:
        # A corrupt result must not discard an already observed provider overage.
        delivery = {"execution_failed": True, "selected_artifacts": [], "failed_task_ids": list(tasks),
                    "result_applied": False, "result_error_type": type(exc).__name__}
    return {"run_dir": str(out), "exit_code": rc, "spend_usd": cost, **delivery,
            "status": "failed" if rc or delivery["execution_failed"] else "succeeded"}


def _excluded_changes(directory: Path, delivered: Mapping[str, Any]) -> list[Any]:
    """Harness/EvoH paths the launcher left out of the deliverable (P4 S3), when it recorded them."""
    rows = delivered.get("excluded_changes")
    if rows is None:
        side = _read(directory / "excluded_changes.json", None)
        rows = side.get("excluded_changes") if isinstance(side, Mapping) else side
    return [r for r in rows if isinstance(r, (str, Mapping))][:200] if isinstance(rows, list) else []


def _selected_results(out: Path, tasks: Sequence[str]) -> dict[str, Any]:
    """Offer only the selected run's task artifact, never arbitrary *.patch files.

    Stream exit 0 means the block committed, NOT that its executor ran correctly.
    Consume committed staging metadata and retain a separate execution verdict.
    Raw workspaces, rejected attempts and replay patches are not deliverables.
    Each artifact records its size and SHA-256 at completion, so later display can
    detect a changed file.
    """
    out = out.resolve()
    report = _read(out / "stream_report.json", {})
    committed: dict[str, Path] = {}
    selected, failures, uncommitted = [], [], []
    for block in report.get("block_reports", []):
        block_id = block.get("block_id", "")
        if not re.fullmatch(r"block-[0-9]+", block_id):
            continue
        for task in block.get("tasks_committed", []):
            if task in tasks and Path(task).name == task:
                committed[task] = out / "blocks" / block_id / "staging" / f"{task}.json"
    for task in tasks:
        path = committed.get(task)
        if path is None:
            uncommitted.append(task)
            continue
        if not path.resolve().is_relative_to(out):
            failures.append(task)
            continue
        stage = _read(path, {})
        if stage.get("ok") is not True:
            failures.append(task)
            continue
        telemetry = stage.get("telemetry") or {}
        label = telemetry.get("selected_label")
        rows = [r for r in stage.get("registry_entries", []) if r.get("split") == "DEV" and
                r.get("metadata", {}).get("label") == label and
                r.get("metadata", {}).get("run_role") == "selection" and r.get("ok") is True]
        # Never guess among ambiguous registry identities.
        if len(rows) != 1 or rows[0].get("delivered") is not True:
            continue
        row = rows[0]
        run_id = row.get("run_id", "")
        if not run_id or Path(run_id).name != run_id:
            continue
        work = Path(telemetry.get("work_dir") or path.parent.parent / "work" / task)
        directory = work / "h2" / "runs" / run_id
        if not directory.resolve().is_relative_to(out):
            continue
        delivered = _read(directory / "delivery.json", {})
        if delivered.get("delivered") is not True or delivered.get("kind") not in {"diff", "report"}:
            continue
        artifact = directory / ("EVOH_REPORT.md" if delivered["kind"] == "report" else "deliverable.diff")
        if artifact.is_symlink() or not artifact.is_file() or not artifact.resolve().is_relative_to(out) or not artifact.stat().st_size:
            continue
        selected.append({"task_id": task, "run_id": run_id, "kind": delivered["kind"], "path": str(artifact),
                         "size": artifact.stat().st_size, "sha256": _file_sha256(artifact),
                         "excluded_changes": _excluded_changes(directory, delivered),
                         "t0_passed": row.get("t0_passed"), "full_pass": row.get("full_pass")})
    # An explicit --max-blocks limit is a successful bounded (partial) stream,
    # not a failed execution of tasks the operator chose not to start yet.
    partial = report.get("partial") is True
    failed = failures + ([] if partial else uncommitted)
    result = {"execution_failed": bool(failed), "failed_task_ids": failed, "selected_artifacts": selected,
              "partial": partial, "uncommitted_task_ids": uncommitted,
              "report": str(out / "stream_report.json"), "result_applied": False}
    if out.is_dir():
        atomic_write_json(out / "dispatch_result.json", result)
    return result


def _observed_run_cost(journal: Path) -> float | None:
    if not journal.is_file():
        return None
    try:
        from .ledger import BudgetLedger, ObservableUnits
        from .pilot import SpendGuard

        view = BudgetLedger.snapshot(journal, ObservableUnits())
        if view.load_report.get("skipped_lines") or not view.records():
            return None
        return _number(SpendGuard(view, cap_usd=0, margin_usd=0).spent(), "observed run cost")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _distill_job(job: Mapping[str, Any], context: JobContext) -> Mapping[str, Any]:
    # daily CLI --cap-usd is a per-DAY ceiling, not an incremental per-JOB cap.
    # The owned child adapter preserves the repo daily ceiling AND uses a real
    # SpendGuard for this job, including jobs spanning UTC midnight.
    return _run_isolated_job(job, context)


def _recommend_job(job: Mapping[str, Any], context: JobContext) -> Mapping[str, Any]:
    # Gate runners may own provider subprocesses. Run the entire handler behind
    # the same inherited owner lock and live-priority monitor as dispatch jobs.
    return _run_isolated_job(job, context)


def _recommend_in_process(job: Mapping[str, Any], context: JobContext) -> Mapping[str, Any]:
    # B5 implements this bounded evaluation-only hook; no apply/select operation.
    from . import recommend

    if hasattr(recommend, "scheduler_handler"):
        return recommend.scheduler_handler(job, context)

    return recommend.evaluate_pending(repo=Path(job["payload"]["repo"]),
                            data_root=Path(job["payload"]["data_root"]) if job["payload"].get("data_root") else None,
                            recommendation_id=job["payload"].get("recommendation_id"),
                            cap_usd=context.cap_usd, spend_guard=context.spend_guard,
                             out_dir=context.artifact_dir, idempotency_key=context.idempotency_key)


def _run_isolated_job(job: Mapping[str, Any], context: JobContext) -> Mapping[str, Any]:
    settings = context.artifact_dir / "settings.json"
    atomic_write_json(settings, context.scheduler.settings)
    try:
        rc = context.run_process(python_module_argv("core.scheduler", "execute-job", "--root", str(context.scheduler.root),
                                                    "--job-id", job["id"], "--settings", str(settings)))
    finally:
        # The child is gone (run_process reaps its group): a crashed gateway cannot keep seeded credentials.
        _scrub_job_credentials(context.scheduler.root, job)
    result = _read(context.artifact_dir / f"result-{len(job['attempts'])}.json", {})
    if rc or not result:
        return {"status": "failed", "exit_code": rc, "spend_usd": None}
    return result


def _distill_in_process(job: Mapping[str, Any], context: JobContext) -> Mapping[str, Any]:
    from .daily import DISTILL_EST_COST_USD, RepoData, distill_pending
    from .ledger import ObservableUnits, ReservationState, SubcallRefusedError
    from .profiles import daily_model, load_repo_config

    payload = job["payload"]
    repo = Path(payload["repo"])
    data_root = Path(payload.get("data_root") or default_root().parent)
    data = RepoData(repo, data_root)
    cfg = load_repo_config(repo)
    # No gateway startup (and no credential copying) for empty/held-out-only
    # repositories. This examines split metadata, never held-out payloads.
    splits = data.root / "splits.jsonl"
    if not splits.is_file() or not any(json.loads(line).get("split") == "DEV"
                                      for line in splits.read_text().splitlines() if line.strip()):
        return {"spend_usd": 0.0, "counts": {"distilled": 0}, "skipped": "no_dev_captures"}
    if cfg.distill_cap_usd_per_day <= 0:
        return {"spend_usd": 0.0, "skipped": "repository_daily_cap"}
    before = data.spend_on_day("distill")
    effective_cap = min(cfg.distill_cap_usd_per_day, before + context.cap_usd)
    guard = context.spend_guard
    guard.unknown_allowance_usd = DISTILL_EST_COST_USD
    model = None
    client = None
    with ExitStack() as stack:
        def model_fn(system: str, user: str) -> tuple[str, float | None]:
            nonlocal client, model
            if context.scheduler.stop_requested() or guard.spent() + DISTILL_EST_COST_USD > context.cap_usd + 1e-9:
                raise SubcallRefusedError("distill scheduler job cap or stop request")
            guard("distill", job["id"])
            units = ObservableUnits(requests=1, max_output_tokens=8000, wall_seconds=180)
            res = context._ledger.reserve(units, role="distill", purpose="daily_distill", task_id=job["id"])
            context._ledger.dispatch(res.reservation_id)
            try:
                if client is None:
                    from .gateway import OpenCodeGatewayService

                    model = daily_model("distill", repo_config=cfg)
                    client = stack.enter_context(OpenCodeGatewayService(
                        workspace_dir=context.artifact_dir / "provider-workspace",
                        state_root=context.artifact_dir / "provider-state", model=model,
                        plugin_mode="record", seed_copilot=True))
                response = client.generate_exact(role="distill", model=model, system=[system],
                    messages=[{"role": "user", "text": user}], purpose="daily_distill", timeout_s=180,
                    options={"evohNoTools": True, "maxOutputTokens": 8000})
            except BaseException:
                context._ledger.finish(res.reservation_id, outcome=ReservationState.UNKNOWN)
                raise
            cost = response.cost
            known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0
            context._ledger.finish(res.reservation_id, outcome=ReservationState.SETTLED,
                                   actual=ObservableUnits(requests=1), copilot_cost_usd=float(cost) if known else None)
            return response.text, float(cost) if known else None

        report = distill_pending(data, model_fn, cap_usd_per_day=effective_cap,
                                 quiet_seconds=cfg.idle_minutes * 60)
    counts = {k: v for k, v in report.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    # The per-job ledger follows exactly this dispatch, including UTC midnight;
    # unlike a daily-total subtraction it cannot confuse yesterday's dollars
    # with a cost-free job today. It also charges interrupted/unknown calls.
    return {"status": "failed" if report.get("errors") else "succeeded", "spend_usd": guard.spent(),
            "counts": counts, "effective_daily_cap_usd": effective_cap}


def _execute_job(root: Path, job_id: str, settings: Path) -> int:
    """Private fixed-function child entry; not an operator/model queue language."""
    scheduler = Scheduler(root, _read(settings))
    fd = int(os.environ.get("EVOH_SCHEDULER_OWNER_FD", "-1"))
    token = os.environ.get("EVOH_SCHEDULER_OWNER_TOKEN")
    try:
        inherited = os.fstat(fd)
        owner_lock = (root / "owner.lock").stat()
    except OSError as exc:
        raise SchedulerError("execute-job requires an inherited worker lock") from exc
    owner = _read(root / "owner.json", {})
    if (inherited.st_dev, inherited.st_ino) != (owner_lock.st_dev, owner_lock.st_ino) or not token or token != owner.get("token"):
        raise SchedulerError("execute-job owner identity mismatch")
    scheduler._owner_fd, scheduler._owner_token = fd, token
    scheduler._owner_pid = owner.get("pid")
    state = scheduler._state()
    job = next((j for j in state["jobs"] if j["id"] == job_id and j["state"] == "running"), None)
    if job is None or job["kind"] not in {"distill", "recommend"}:
        raise SchedulerError("execute-job requires an authorized running evaluation job")
    context = JobContext(scheduler, job, job["attempts"][-1]["cap_usd"])
    try:
        from .runs import stream_process

        with stream_process(context.artifact_dir, heartbeat=False) as process:
            scheduler._stop = process.stop
            result = dict((_distill_in_process if job["kind"] == "distill" else _recommend_in_process)(job, context))
            if process.stop.is_set():
                result["status"] = "failed"
        # Recommendations can contain copied lesson prose. Persist it only in the
        # recommendation store's own redaction choke point, never raw queue JSON.
        recommendations = result.pop("recommendations", None)
        if isinstance(recommendations, list):
            result["recommendation_ids"] = [r["id"] for r in recommendations if isinstance(r, dict) and
                                             isinstance(r.get("id"), str) and re.fullmatch(r"rec-[a-f0-9]+", r["id"])]
        errors = result.get("errors")
        if isinstance(errors, list):
            result["errors"] = len(errors)
        json.dumps(result, allow_nan=False)
        atomic_write_json(context.artifact_dir / f"result-{len(job['attempts'])}.json", result)
        return 0
    finally:
        context.close()


def production_handlers() -> dict[str, Handler]:
    return {"distill": _distill_job, "dispatch": _run_job, "stream": _run_job, "recommend": _recommend_job}


def _owner_live(root: Path) -> bool:
    """A live owner without touching its lock where possible: the recorded owner process (pid, start time and
    host), or a flock listed in /proc/locks. Only otherwise probe the lock; a starting daemon retries its
    acquisition briefly, so this probe cannot make it fail (L4)."""
    path = root / "owner.lock"
    if not path.exists():
        return False
    try:
        owner = _read(root / "owner.json", {}) or {}
    except SchedulerError:
        owner = {}
    pid = owner.get("pid")
    if (isinstance(pid, int) and not owner.get("released_at") and owner.get("host") == socket.gethostname()
            and owner.get("pid_start") and _pid_identity(pid) == owner["pid_start"]):
        return True
    if _flock_held(path):
        return True
    try:
        with _flock(path, blocking=False):
            return False
    except SchedulerBusy:
        return True


def status(root: Path | str | None = None, settings: Any = None, *, now: float | None = None,
           scheduler: Scheduler | None = None) -> dict[str, Any]:
    """A bounded read-only summary: every queued/running job with its blocking reason, the newest terminal
    jobs (`status_job_limit`), counts, budgets, daemon health and settings warnings."""
    scheduler = scheduler if scheduler is not None else Scheduler(root, settings)
    now = time.time() if now is None else _number(now, "now")
    # Atomic queue snapshots make this read-only, including when not installed.
    state = scheduler._state()
    owner = _read(scheduler.root / "owner.json", {})
    live = _owner_live(scheduler.root)
    budgets = {kind: scheduler._budget(state, kind, now) for kind in KINDS}
    beats = scheduler._heartbeats()
    reasons = {job["id"]: reason for job, reason in scheduler._schedule(state, now, beats, None)}
    head = next((jid for jid, reason in reasons.items() if reason is None), None)
    first_blocked = next(((jid, reason) for jid, reason in reasons.items() if reason is not None), None)
    limit = scheduler.settings["status_job_limit"]
    terminal_ids = [j["id"] for j in state["jobs"] if j["state"] in TERMINAL][-limit:]
    shown = []
    for job in state["jobs"]:
        if job["state"] in TERMINAL and job["id"] not in terminal_ids:
            continue
        row = dict(job)
        if job["state"] == "queued":
            row["blocked_reason"] = reasons.get(job["id"])
        shown.append(row)
    daemon: Any = {}
    try:
        daemon = _read(scheduler.root / "daemon.json", {}) or {}
    except SchedulerError:
        daemon = {"error": "daemon.json unreadable"}
    supervisor = _supervisor_view(scheduler.root, now)
    state_name = "running" if live else "restarting" if supervisor.get("alive") else "stopped"
    return {"root": str(scheduler.root), "status": state_name, "owner": owner,
            "recovery_needed": not live and any(j["state"] == "running" for j in state["jobs"]),
            "next_job_id": head, "paused_reason": None if head else (first_blocked[1] if first_blocked else None),
            "jobs": shown, "jobs_total": len(state["jobs"]),
            "counts": {s: sum(j["state"] == s for j in state["jobs"])
                       for s in ("queued", "running", "succeeded", "failed", "interrupted", "cancelled")},
            "budgets": budgets, "daemon": daemon, "supervisor": supervisor,
            "foreground": {"reason": scheduler._foreground_reason(beats, now), "sessions": len(beats),
                           "malformed_heartbeats": scheduler.heartbeat_errors},
            "warnings": list(scheduler.settings.get("warnings") or []),
            "settings_sources": list(scheduler.settings.get("settings_sources") or [])}


def _supervisor_record(root: Path) -> dict[str, Any]:
    try:
        return _read(root / "supervisor.json", {}) or {}
    except SchedulerError:
        return {}


def _supervisor_live(root: Path) -> dict[str, Any] | None:
    """The live restart supervisor's record (pid, start time and host verified), or None."""
    record = _supervisor_record(root)
    pid = record.get("pid")
    if (isinstance(pid, int) and not record.get("exited_at") and record.get("host") == socket.gethostname()
            and record.get("pid_start") and _pid_identity(pid) == record["pid_start"]):
        return record
    return None


def _supervisor_view(root: Path, now: float) -> dict[str, Any]:
    record = _supervisor_record(root)
    if not record:
        return {}
    crashes = [t for t in record.get("crashes") or [] if isinstance(t, (int, float))]
    return {"pid": record.get("pid"), "alive": _supervisor_live(root) is not None, "state": record.get("state"),
            "daemon_pid": record.get("daemon_pid"), "restarts_total": record.get("restarts_total", 0),
            "crashes_last_hour": sum(now - t < 3600 for t in crashes), "last_exit": record.get("last_exit"),
            "started_at": record.get("started_at"), "exited_at": record.get("exited_at")}


def _exit_view(rc: int, at: float) -> dict[str, Any]:
    name = None
    if rc < 0:
        try:
            name = signal.Signals(-rc).name
        except ValueError:
            name = None
    return {"code": rc, "signal": name, "at": at}


def supervise(root: Path | str | None = None, *, source: Mapping[str, Any] | None = None) -> int:
    """Process-level restart supervisor for the daemon (`evoh scheduler start` runs it).

    It never takes the owner lock: the daemon child acquires it and its job children inherit it, exactly as
    without a supervisor. When the daemon dies abnormally (killed, OOM, interpreter crash) it is restarted
    after a backoff that doubles from `supervisor_backoff_s` to `supervisor_backoff_max_s`; the restarted
    daemon recovers any running job as interrupted (never replayed) and continues the queue. A restarted
    daemon that finds the lock held by a surviving job child exits busy (2); the supervisor keeps waiting
    (not counted as a crash). More than `supervisor_max_restarts_per_hour` crashes within an hour stop it
    with `crash_loop` in daemon.json and supervisor.json. A clean exit (0), the daemon's own crash loop (3),
    SIGTERM/SIGHUP/SIGINT to the supervisor, or a stop request carrying its token end it without restart.
    """
    scheduler = Scheduler(root, source=source)
    scheduler._mkdir()
    token = uuid.uuid4().hex
    record: dict[str, Any] = {"pid": os.getpid(), "pid_start": _pid_identity(os.getpid()), "host": socket.gethostname(),
                              "token": token, "started_at": time.time(), "state": "running", "crashes": [],
                              "restarts_total": 0, "last_exit": None, "daemon_pid": None, "exited_at": None}
    stopping = threading.Event()
    child: dict[str, subprocess.Popen[Any] | None] = {"proc": None}

    def save(**update: Any) -> None:
        record.update(update)
        try:
            atomic_write_json(scheduler.root / "supervisor.json", record)
        except OSError:
            pass

    def on_signal(_signum: int, _frame: Any) -> None:
        stopping.set()
        proc = child["proc"]
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signal.SIGTERM)  # the daemon stops its job children and settles
            except ProcessLookupError:
                pass

    def stop_requested() -> bool:
        if stopping.is_set():
            return True
        try:
            return _read(scheduler.root / "stop.json", {}).get("supervisor_token") == token
        except SchedulerError:
            return False

    saved = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            saved[sig] = signal.signal(sig, on_signal)
    save()
    exit_code, reason = 0, "stopped"
    crash_wait = busy_wait = None
    try:
        while not stop_requested():
            settings = scheduler.refresh_settings()
            base, cap = settings["supervisor_backoff_s"], max(settings["supervisor_backoff_s"], settings["supervisor_backoff_max_s"])
            env = python_child_env()
            env.pop("EVOH_CONFIG", None)  # the daemon follows settings_source.json, as without a supervisor
            with (scheduler.root / "daemon.log").open("a", encoding="utf-8") as log:
                proc = subprocess.Popen(python_module_argv("core.scheduler", "run", "--root", str(scheduler.root)),
                                        cwd=PACKAGE_ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                        stderr=subprocess.STDOUT, start_new_session=True)
            child["proc"] = proc
            save(daemon_pid=proc.pid, daemon_started_at=time.time(), state="running")
            if stop_requested():
                proc.send_signal(signal.SIGTERM)
            began = time.monotonic()
            rc = proc.wait()
            child["proc"] = None
            now = time.time()
            save(last_exit=_exit_view(rc, now))
            if rc == 0 or stop_requested():
                break
            if rc == 3:
                exit_code, reason = 3, "daemon_crash_loop"
                break
            if rc == 2:
                # A surviving job child still holds the inherited owner lock: wait for it, never beside it.
                busy_wait = base if busy_wait is None else min(cap, busy_wait * 2)
                save(state="waiting_for_owner_lock")
                stopping.wait(busy_wait)
                continue
            busy_wait = None
            if time.monotonic() - began > cap:
                crash_wait = None  # a long healthy run resets the backoff
            recent = [t for t in record["crashes"] if now - t < 3600] + [now]
            save(crashes=recent)
            if len(recent) > settings["supervisor_max_restarts_per_hour"]:
                exit_code, reason = 3, "crash_loop"
                _daemon_record(scheduler, state="exited", exited={"reason": "crash_loop", "by": "supervisor", "at": now,
                                                                  "crashes_last_hour": len(recent),
                                                                  "last_exit": record["last_exit"]})
                break
            crash_wait = base if crash_wait is None else min(cap, crash_wait * 2)
            save(state="restarting", restart_at=now + crash_wait, restarts_total=record["restarts_total"] + 1)
            stopping.wait(crash_wait)
    finally:
        proc = child["proc"]
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        save(state=reason, exited_at=time.time())
        for sig, prior in saved.items():
            signal.signal(sig, prior)
    return exit_code


def start(root: Path | str | None = None, settings: Any = None, *, wait_s: float = 5.0,
          config_path: Path | str | None = None, settings_file: Path | str | None = None) -> dict[str, Any]:
    """Start the detached restart supervisor, which runs the daemon. The daemon re-reads its settings every loop
    from the source recorded here: explicit `settings` (written to `<root>/settings.json`), an operator
    `settings_file`, or user-level config (`config_path`, else `EVOH_CONFIG`, else the user config file)."""
    wait_s = _number(wait_s, "wait_s", positive=True)
    root_path = Path(root if root is not None else default_root()).expanduser().resolve()
    if settings is not None:
        source: dict[str, Any] = {"kind": "file", "path": str(root_path / "settings.json")}
    elif settings_file is not None:
        source = {"kind": "file", "path": str(Path(settings_file).expanduser().resolve())}
    else:
        from .config import CONFIG_ENV, ISOLATED_ENV

        chosen = config_path or os.environ.get(CONFIG_ENV) or None
        source = {"kind": "config", "path": str(Path(chosen).expanduser().resolve()) if chosen else None,
                  "isolated": os.environ.get(ISOLATED_ENV, "") not in ("", "0", "false")}
    scheduler = Scheduler(root_path, settings, source=source if settings is None else None)
    scheduler._mkdir()
    with _flock(scheduler.root / "start.lock"):
        if _owner_live(scheduler.root) or _supervisor_live(scheduler.root):
            return {**scheduler.status(), "status": "already_running"}
        if settings is not None:
            atomic_write_json(scheduler.root / "settings.json", scheduler.settings)
        else:
            scheduler.settings  # noqa: B018 - fail before detaching when the source is unreadable
        atomic_write_json(scheduler.root / "settings_source.json", source)
        env = python_child_env()
        env.pop("EVOH_CONFIG", None)  # recorded explicitly in settings_source.json
        with (scheduler.root / "supervisor.log").open("a", encoding="utf-8") as log:
            proc = subprocess.Popen(python_module_argv("core.scheduler", "supervise", "--root", str(scheduler.root)),
                                    cwd=PACKAGE_ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            record = _supervisor_record(scheduler.root)
            if (record.get("pid") == proc.pid and record.get("daemon_pid") and _owner_live(scheduler.root)
                    and _read(scheduler.root / "owner.json", {}).get("pid") == record["daemon_pid"]):
                return {**scheduler.status(), "status": "started"}
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        return {"status": "failed", "pid": proc.pid, "root": str(scheduler.root),
                "log": str(scheduler.root / "daemon.log"), "supervisor_log": str(scheduler.root / "supervisor.log")}


def _signal_children(root: Path, state: Mapping[str, Any], owner: Mapping[str, Any], signum: int) -> None:
    for job in state.get("jobs", []):
        child = job.get("child", {}) if job.get("state") == "running" else {}
        if not child or child.get("owner_token") != owner.get("token"):
            continue
        pid = child.get("pid")
        if pid and child.get("pid_start") and _pid_identity(pid) == child["pid_start"]:
            _signal_group(pid, signum)
        elif not pid and child.get("launch_token"):
            # Spawned but not yet recorded: find it by its launch token (L9).
            for found in _pids_with_token(str(child["launch_token"])):
                _signal_group(found, signum)


def stop(root: Path | str | None = None, *, grace_s: float = 15.0) -> dict[str, Any]:
    """Stop the supervisor first (so nothing is restarted), then the daemon and its job children."""
    grace_s = _number(grace_s, "grace_s")
    root = Path(root if root is not None else default_root()).expanduser().resolve()
    supervisor = _supervisor_live(root)
    if not _owner_live(root) and supervisor is None:
        return {"status": "already_stopped", "root": str(root)}
    owner = _read(root / "owner.json", {}) if _owner_live(root) else {}
    atomic_write_json(root / "stop.json", {"token": owner.get("token"), "requested_at": time.time(),
                                           "supervisor_token": (supervisor or {}).get("token")})
    if supervisor is not None:
        try:
            os.kill(supervisor["pid"], signal.SIGTERM)  # forwards SIGTERM to its daemon; never restarts it
        except ProcessLookupError:
            pass
    _signal_children(root, _read(root / "queue.json", {}), owner, signal.SIGTERM)

    def target_live() -> bool:
        daemon = bool(owner) and _owner_live(root) and _read(root / "owner.json", {}).get("token") == owner.get("token")
        return daemon or _supervisor_live(root) is not None

    deadline = time.monotonic() + grace_s
    while target_live() and time.monotonic() < deadline:
        time.sleep(0.05)
    if target_live():
        # Verify process incarnation: never signal an unrelated PID from a stale record.
        _signal_children(root, _read(root / "queue.json", {}), owner, signal.SIGKILL)
        for record in (_supervisor_live(root), owner):
            pid = (record or {}).get("pid")
            if (pid and pid != os.getpid() and record.get("host") == socket.gethostname() and record.get("pid_start")
                    and _pid_identity(pid) == record["pid_start"]):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        return {"status": "stop_requested", "root": str(root), "escalated": True}
    return {"status": "stopped", "root": str(root)}


def _daemon_record(scheduler: Scheduler, **update: Any) -> dict[str, Any]:
    path = scheduler.root / "daemon.json"
    try:
        current = _read(path, {}) or {}
    except SchedulerError:
        current = {}
    current = {**current, **update}
    try:
        atomic_write_json(path, current)
    except OSError:
        pass
    return current


def run_daemon(root: Path | str | None = None, settings: Any = None, *, handlers: Mapping[str, Handler] | None = None,
               source: Mapping[str, Any] | None = None) -> int:
    """The daemon loop. Each iteration re-reads settings, prunes hourly, enqueues due background streams and
    runs at most one job. An unexpected error is recorded and retried with backoff (bounded: after
    `MAX_DAEMON_ERRORS` consecutive errors the daemon exits with status `crash_loop`)."""
    scheduler = Scheduler(root, settings, source=source)
    saved = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            saved[sig] = signal.signal(sig, lambda _s, _f: scheduler._stop.set())
    try:
        # Briefly retry ownership: a concurrent status probe must not make a starting daemon fail.
        with scheduler.worker(wait_s=2.0):
            record = _daemon_record(scheduler, pid=os.getpid(), started_at=time.time(), state="running",
                                    consecutive_errors=0, exited=None)
            errors, last_prune = 0, -math.inf
            total = int(record.get("errors_total") or 0) if isinstance(record.get("errors_total"), int) else 0
            while not scheduler.stop_requested():
                try:
                    scheduler.refresh_settings()
                    if time.monotonic() - last_prune > 3600:
                        scheduler.prune()
                        last_prune = time.monotonic()
                    scheduler.enqueue_configured_streams()
                    scheduler.run_once(handlers)
                    if errors:
                        _daemon_record(scheduler, consecutive_errors=0)
                    errors = 0
                    wait = scheduler.settings["poll_interval_s"]
                except SchedulerBusy:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad iteration never kills the daemon
                    errors, total = errors + 1, total + 1
                    _daemon_record(scheduler, consecutive_errors=errors, errors_total=total,
                                   last_error={"type": type(exc).__name__, "at": time.time()})
                    if errors >= MAX_DAEMON_ERRORS:
                        _daemon_record(scheduler, state="exited", exited={"reason": "crash_loop", "at": time.time()})
                        return 3
                    wait = min(300.0, scheduler.settings["poll_interval_s"] * 2 ** min(errors, 8))
                scheduler._stop.wait(wait)
            _daemon_record(scheduler, state="exited", exited={"reason": "stopped", "at": time.time()})
        return 0
    except SchedulerBusy:
        return 2
    finally:
        for sig, prior in saved.items():
            signal.signal(sig, prior)


def write_heartbeat(repo: Path | str, session_id: str, *, root: Path | str | None = None,
                    active: bool = True, idle: bool = False, now: float | None = None,
                    idle_since: float | None = None) -> dict[str, Any]:
    return Scheduler(root).heartbeat(repo, session_id, active=active, idle=idle, now=now, idle_since=idle_since)


def _require_terminal(action: str) -> None:
    if not sys.stdin.isatty():
        raise SchedulerError(f"{action} needs an interactive terminal (operator confirmation)")


def _command(args: argparse.Namespace) -> int:
    command = args.scheduler_command
    if command == "stop":
        # A broken/deleted configuration must never prevent stopping paid work.
        print(json.dumps(stop(args.root), indent=2, sort_keys=True))
        return 0
    if command in ("run", "supervise"):
        source = ({"kind": "file", "path": str(Path(args.settings).resolve())} if args.settings else
                  {"kind": "config", "path": str(Path(args.config).resolve())} if args.config else None)
        return run_daemon(args.root, source=source) if command == "run" else supervise(args.root, source=source)
    if command == "start":
        result = start(args.root, config_path=args.config, settings_file=args.settings)
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
        return 2 if result.get("status") == "failed" else 0
    from .config import scheduler_settings

    settings = _read(Path(args.settings)) if args.settings else (
        scheduler_settings(Path(args.config)) if args.config else None)
    scheduler = Scheduler(args.root, settings)
    if command == "run-once":
        scheduler.enqueue_configured_streams()
        result = scheduler.run_once()
    elif command == "cancel":
        result = scheduler.cancel(args.job_id)
    elif command == "prune":
        result = scheduler.prune()
    elif command == "unblock":
        result = scheduler.unblock_schedule(args.schedule_id, fresh=bool(args.fresh))
    elif command == "stream":
        if not args.confirm:
            raise SchedulerError("stream requires --confirm (operator authorization)")
        _require_terminal("scheduler stream --confirm")
        payload = {"repo": str(Path(args.repo).resolve()), "task_ids": args.task,
                    "task_roots": [str(Path(p).expanduser().resolve()) for p in args.tasks_dir],
                    "manifests": [str(Path(p).expanduser().resolve()) for p in args.manifest], "mock": args.mock}
        for key in ("from_state", "out_dir", "config"):
            if getattr(args, key, None):
                payload[key] = str(Path(getattr(args, key)).expanduser().resolve())
        if args.max_blocks is not None:
            payload["max_blocks"] = args.max_blocks
        result = scheduler.enqueue("stream", payload, args.cap_usd, confirmed=True,
                                   idempotency_key=args.idempotency_key)
    else:
        result = scheduler.status()
        if command == "queue":
            result = {"jobs": [j for j in result["jobs"] if j["state"] in {"queued", "running"}]}
        elif command == "show":
            result = next((j for j in scheduler._state()["jobs"] if j["id"] == args.job_id), None)
            if result is None:
                raise SchedulerError("unknown job id")
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 2 if result.get("status") == "failed" else 0


def add_scheduler_commands(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("scheduler", help="operator-authorized durable background queue")
    commands = parser.add_subparsers(dest="scheduler_command", required=True)
    for command in ("start", "stop", "status", "run", "supervise", "run-once", "queue", "show", "stream", "cancel",
                    "prune", "unblock"):
        child = commands.add_parser(command)
        child.add_argument("--root", default=None, help="queue directory (default: XDG_DATA_HOME/evoh/scheduler)")
        child.add_argument("--repo", default=".", help="the repository of a `stream` job")
        child.add_argument("--settings", default=None, help="operator scheduler settings JSON instead of user config")
        child.add_argument("--config", default=None, help="user-level config file (default: EVOH_CONFIG or the user config)")
        if command in ("show", "cancel"):
            child.add_argument("job_id")
        elif command == "unblock":
            child.add_argument("schedule_id")
            child.add_argument("--fresh", action="store_true",
                               help="let the next occurrence start without inherited state")
        elif command == "stream":
            child.add_argument("--task", action="append", required=True)
            child.add_argument("--tasks-dir", action="append", required=True)
            child.add_argument("--manifest", action="append", required=True)
            child.add_argument("--cap-usd", type=float, required=True)
            child.add_argument("--confirm", action="store_true")
            child.add_argument("--mock", action="store_true")
            child.add_argument("--idempotency-key")
            child.add_argument("--from-state", default=None, help="explicit published vNNNN state (read-only)")
            child.add_argument("--out-dir", default=None)
            child.add_argument("--max-blocks", type=int, default=None, help="default: run all blocks within the job cap")
        child.set_defaults(func=_command)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.scheduler")
    # Keep detached invocation short, and expose the same parser to core.cli.
    actual = list(sys.argv[1:] if argv is None else argv)
    if actual and actual[0] == "execute-job":
        internal = argparse.ArgumentParser(prog="core.scheduler execute-job")
        internal.add_argument("--root", type=Path, required=True)
        internal.add_argument("--job-id", required=True)
        internal.add_argument("--settings", type=Path, required=True)
        args = internal.parse_args(actual[1:])
        try:
            return _execute_job(args.root, args.job_id, args.settings)
        except Exception as exc:  # no raw prompts/provider errors in the scheduler's process log
            print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
            return 1
    if not actual or actual[0] != "scheduler":
        actual.insert(0, "scheduler")
    add_scheduler_commands(parser.add_subparsers(required=True))
    args = parser.parse_args(actual)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
