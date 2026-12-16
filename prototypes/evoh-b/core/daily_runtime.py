"""Interactive-only runtime adapters: foreground heartbeats and delivered-tree reload.

No adapter changes stream snapshots or learners. The sidecar owns its heartbeat
thread; on shutdown it stops publishing and the last record expires naturally.

Every known session is published every `HEARTBEAT_PUBLISH_S` as active, or as idle with
`idle_since` (the time between turns is foreground for heavy scheduler jobs until
`[scheduler] foreground_idle_s`). An active session without activity for the repository's
idle time is published as idle since its last activity, so an abandoned session cannot
postpone background work. Heartbeat writes are not fsynced, and repeated activity in
the same state is written at most every `HEARTBEAT_DEBOUNCE_S`.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any, Mapping

HEARTBEAT_PUBLISH_S = 30.0
HEARTBEAT_DEBOUNCE_S = 10.0


def _foreground_scheduler(app: Any) -> Any:
    scheduler = getattr(app, "_foreground_scheduler", None)
    if scheduler is None:
        from .scheduler import Scheduler

        # Settings are resolved lazily: writing heartbeats never reads configuration.
        scheduler = Scheduler(root=app.data.root.parent.parent / "scheduler")
        app._foreground_scheduler = scheduler
    return scheduler


def _publish(app: Any, session_id: str, meta: dict[str, Any], now: float) -> None:
    state = meta["foreground"]
    if state["state"] == "active":
        last = float(meta.get("last_activity_at") or state["since"])
        if now - last >= app.config.idle_minutes * 60:
            state.update(state="idle", since=last)  # abandoned: idle since its last activity
    scheduler = _foreground_scheduler(app)
    if state["state"] == "active":
        scheduler.write_heartbeat(str(app.directory), session_id, active=True, now=now)
    elif state["state"] == "idle":
        scheduler.write_heartbeat(str(app.directory), session_id, active=False, idle=True,
                                  idle_since=float(state["since"]), now=now)
    else:
        scheduler.write_heartbeat(str(app.directory), session_id, active=False, idle=False, now=now)
    state["written_at"] = now


def foreground_activity(app: Any, params: Mapping[str, Any]) -> None:
    if app.forced:
        return
    sid = str(params.get("sessionID") or "")
    if not sid:
        return
    now = app.clock()
    active = params.get("active") is True
    unloaded = params.get("active") is False or params.get("unloaded") is True
    state = "active" if active else "unloaded" if unloaded else "idle"
    meta = app.meta.get(sid)
    if meta is None:
        meta = {}
    previous = meta.get("foreground") or {}
    same = previous.get("state") == state
    meta["foreground_active"] = active
    meta["foreground"] = {"state": state, "since": previous.get("since", now) if same else now,
                          "written_at": previous.get("written_at")}
    written = previous.get("written_at")
    if not same or written is None or now - float(written) >= HEARTBEAT_DEBOUNCE_S:
        try:
            _publish(app, sid, meta, now)
        except (OSError, ValueError, RuntimeError):
            pass  # an unavailable scheduler directory never fails a render
    if getattr(app, "_foreground_stop", None) is not None:
        return
    stop = threading.Event()
    app._foreground_stop = stop

    def publish() -> None:
        while not stop.wait(HEARTBEAT_PUBLISH_S):
            now = app.clock()
            for session_id, session_meta in list(app.meta.items()):
                current = session_meta.get("foreground") if isinstance(session_meta, dict) else None
                if not current or current.get("state") == "unloaded":
                    continue
                try:
                    _publish(app, session_id, session_meta, now)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                    # Foreground work never fails because optional scheduling is unavailable.
                    continue

    thread = threading.Thread(target=publish, name="evoh-foreground", daemon=True)
    app._foreground_thread = thread
    thread.start()


def stop_foreground(app: Any, *, timeout_s: float = 2.0) -> None:
    """Stop the heartbeat publisher (sidecar shutdown, tests). Later activity does not restart it."""
    stop = getattr(app, "_foreground_stop", None)
    if stop is None:
        app._foreground_stop = stop = threading.Event()
    stop.set()
    thread = getattr(app, "_foreground_thread", None)
    if thread is not None:
        thread.join(timeout=timeout_s)


def applied_harness(repo: Path) -> dict[str, Any]:
    """Read applied provenance; a prepared-but-unapplied tree is not active."""
    path = repo / ".evoh" / "daily_harness" / "settings.json"
    if not path.is_file() or path.is_symlink():
        return {"tree_id": None, "fingerprint": None, "applied": False}
    try:
        settings = json.loads(path.read_text())
    except (OSError, ValueError):
        return {"tree_id": None, "fingerprint": None, "applied": False, "error": "invalid prepared settings"}
    active = bool(settings.get("applied"))
    return {"tree_id": settings.get("tree_id") if active else None,
            "fingerprint": settings.get("tree_fingerprint") if active else None,
            "applied": active, "harness_ref": settings.get("harness_ref"),
            "experimental": settings.get("experimental", True)}


def delivered_stamp(repo: Path, *, notification_path: Path | None = None) -> tuple[tuple[str, int, int], ...]:
    """Cheap change detector, not an artifact identity. Reload revalidates the files."""
    paths = [repo / ".evoh" / "daily_harness" / "settings.json"]
    for sub in ("policies", "programs"):
        base = repo / ".evoh" / sub
        if base.is_dir() and not base.is_symlink():
            paths.extend(p for p in base.rglob("*") if p.is_file() and not p.is_symlink())
    rows = []
    for path in sorted(paths):
        try:
            stat = path.stat()
            rows.append((path.relative_to(repo).as_posix(), stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            continue
    if notification_path is not None:
        try:
            stat = notification_path.stat()
            rows.append(("reload_notification", stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            pass
    return tuple(rows)


def request_reload(repo: Path, *, data_root: Path | None = None) -> str:
    """Notify every sidecar sharing this checkout without depending on a server URL.

    The next render also detects delivered-file changes, so an unavailable notification
    channel does not require restarting OpenCode.
    """
    from .daily import _write_private
    from .profiles import repo_data_dir
    import time

    # Never create data for a repository no sidecar has opened (a sidecar's data root has `sessions/`):
    # there is nothing to notify. Returns "" then.
    root = repo_data_dir(Path(repo), data_root)
    if not (root / "sessions").is_dir():
        return ""
    path = root / "reload.json"
    _write_private(path, json.dumps({"at": time.time(), "repo": str(Path(repo).resolve())}).encode())
    return str(path)
