"""P1 daily memory and daily packaging (full-p-plan §7).

Data for one repository lives in `~/.local/share/evoh/repos/<repo-key>/` with owner-only
permissions, outside every repository:

    captures/<session>/rev-<n>.json.xz   redacted capture revisions (append-only)
    splits.jsonl                          DEV/HOLDOUT/VAULT per session, assigned at capture time
    memory/                               the `daily/<repo-key>` MemoryBackend (store + candidates + events)
    sessions/<session>.json               per-session overrides and the last state summary
    telemetry/<session>.jsonl             per-call input composition (C12 telemetry)
    ledger.jsonl                          evoh-side spend (distillation, rlm_query)
    distilled.jsonl                       captures already distilled

Rules (design §18.2): only sessions of opted-in repositories are captured and opted-out sessions
never are; the host session store is never read wholesale; redaction runs before anything is
written and fails closed; splits are assigned before any learner reads a capture; only DEV
captures are distilled; nothing reaches the executor unless the session's profile includes memory.
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
import hmac
import json
import lzma
import os
from pathlib import Path
import secrets
import shutil
import tarfile
import time
from typing import Any, Callable, Mapping, Sequence

from .assignment import DEFAULT_SHARES
from .b2_library import LessonCandidate
from .memory_backend import ExplicitStoreBackend, MemoryItem
from .profiles import (
    CONFIG_REL,
    DEFAULT_CONFIG_TOML,
    DEFAULT_DATA_ROOT,
    load_repo_config,
    repo_data_dir,
    repo_key,
    set_config_value,
)
from .records import EvidenceChannels, EvidenceClass, SourcePointer, SplitKind, sha256_text

SECRET_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "evoh" / "assignment.secret"
CAPTURE_SCHEMA = "evoh.daily_capture/v1"
MAX_TRANSCRIPT_CHARS = 14_000
MAX_LESSONS_PER_SESSION = 3
DISTILL_EST_COST_USD = 0.05  # reserved per distillation call before the real cost is known


# --------------------------------------------------------------------------------------------------
# Secret custody and capture-time split assignment
# --------------------------------------------------------------------------------------------------


def load_or_create_secret(path: Path = SECRET_PATH) -> bytes:
    """The assignment secret (created on first use, owner-only). Custody is detective: agents with
    filesystem access could read it, so only its SHA-256 is ever recorded elsewhere."""
    path = Path(path)
    if path.is_file():
        data = path.read_bytes().strip()
        if not data:
            raise ValueError(f"empty assignment secret at {path}")
        return data
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    data = secrets.token_hex(32).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data + b"\n")
    return data


def capture_split(secret: bytes, repo: str, session_id: str, shares: tuple[float, float, float] = DEFAULT_SHARES) -> SplitKind:
    """Keyed uniform split for one session: a pure function of (secret, repo, session).

    Systematic within-block balancing needs the whole block, which a capture-time decision cannot
    see; a keyed uniform draw keeps the shares in expectation and stays unpredictable to learners.
    """
    digest = hmac.new(secret, f"daily:{repo}:{session_id}".encode(), hashlib.sha256).digest()
    u = int.from_bytes(digest[:8], "big") / 2**64
    if u < shares[0]:
        return SplitKind.DEV
    if u < shares[0] + shares[1]:
        return SplitKind.HOLDOUT
    return SplitKind.VAULT


def week_block(ts: float) -> str:
    y, w, _ = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


# --------------------------------------------------------------------------------------------------
# Repository data directory
# --------------------------------------------------------------------------------------------------


def _private_mkdir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def _write_private(path: Path, data: bytes) -> None:
    _private_mkdir(path.parent)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    _private_mkdir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


class RepoData:
    def __init__(self, repo_root: Path, data_root: Path | None = None) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.key = repo_key(self.repo_root)
        self.root = repo_data_dir(self.repo_root, data_root)
        self.scope = f"daily/{self.key}"

    def ensure(self) -> "RepoData":
        _private_mkdir(self.root.parent.parent)
        _private_mkdir(self.root.parent)
        _private_mkdir(self.root)
        for sub in ("captures", "sessions", "telemetry", "memory"):
            _private_mkdir(self.root / sub)
        return self

    @property
    def backend(self) -> ExplicitStoreBackend:
        return ExplicitStoreBackend(_private_mkdir(self.root / "memory"))

    # ledger --------------------------------------------------------------------------------
    def record_spend(self, kind: str, usd: float, **meta: Any) -> None:
        _append_jsonl(self.root / "ledger.jsonl", {"kind": kind, "usd": round(float(usd), 6), "at": time.time(), **meta})

    def spend_on_day(self, kind: str, *, day: dt.date | None = None) -> float:
        day = day or dt.datetime.now(tz=dt.timezone.utc).date()
        total = 0.0
        for r in _read_jsonl(self.root / "ledger.jsonl"):
            if r.get("kind") == kind and dt.datetime.fromtimestamp(float(r["at"]), tz=dt.timezone.utc).date() == day:
                total += float(r.get("usd") or 0.0)
        return total

    def spend_for_session(self, session_id: str) -> float:
        return sum(float(r.get("usd") or 0.0) for r in _read_jsonl(self.root / "ledger.jsonl") if r.get("session_id") == session_id)

    # sessions ------------------------------------------------------------------------------
    def session_path(self, session_id: str) -> Path:
        safe = "".join(c for c in session_id if c.isalnum() or c in "_-")[:80]
        return self.root / "sessions" / f"{safe}.json"

    def load_session(self, session_id: str) -> dict[str, Any]:
        p = self.session_path(session_id)
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}

    def save_session(self, session_id: str, data: Mapping[str, Any]) -> None:
        _write_private(self.session_path(session_id), (json.dumps(dict(data), indent=1, sort_keys=True, default=str) + "\n").encode())

    def append_telemetry(self, session_id: str, row: Mapping[str, Any]) -> None:
        safe = "".join(c for c in session_id if c.isalnum() or c in "_-")[:80]
        _append_jsonl(self.root / "telemetry" / f"{safe}.jsonl", row)

    # splits and captures -------------------------------------------------------------------
    def split_of(self, session_id: str) -> dict[str, Any] | None:
        for r in _read_jsonl(self.root / "splits.jsonl"):
            if r.get("session_id") == session_id:
                return r
        return None

    def capture_revisions(self, session_id: str) -> list[Path]:
        d = self.root / "captures" / "".join(c for c in session_id if c.isalnum() or c in "_-")[:80]
        return sorted(d.glob("rev-*.json.xz"), key=lambda p: int(p.name.split("-")[1].split(".")[0])) if d.is_dir() else []

    def read_capture(self, path: Path) -> dict[str, Any]:
        return json.loads(lzma.decompress(path.read_bytes()).decode("utf-8"))

    def all_captures(self) -> list[dict[str, Any]]:
        """Latest revision of every captured session (metadata + payload)."""
        out = []
        cap_root = self.root / "captures"
        for d in sorted(cap_root.iterdir()) if cap_root.is_dir() else ():
            revs = sorted(d.glob("rev-*.json.xz"), key=lambda p: int(p.name.split("-")[1].split(".")[0]))
            if revs:
                out.append(self.read_capture(revs[-1]))
        return out


# --------------------------------------------------------------------------------------------------
# Capture
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CaptureResult:
    stored: bool
    session_id: str
    reason: str
    revision: int | None = None
    split: str | None = None
    block: str | None = None
    path: str | None = None
    redaction: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


RedactFn = Callable[[Any], Any]  # returns an object with .ok, .value, .report


def _default_redactor() -> RedactFn:
    from .redaction import redact_capture

    return redact_capture


def capture_session(
    data: RepoData,
    session_id: str,
    payload: Mapping[str, Any],
    *,
    reason: str,
    secret: bytes,
    now: float | None = None,
    redactor: RedactFn | None = None,
) -> CaptureResult:
    """Redact, assign a split (first capture only) and store one append-only capture revision.

    Fails closed: if redaction does not succeed, nothing is written and `stored` is False.
    """
    now = time.time() if now is None else now
    data.ensure()
    redact = redactor or _default_redactor()
    try:
        outcome = redact(dict(payload))
        ok = bool(getattr(outcome, "ok", False))
    except Exception as exc:  # any redaction failure stores nothing
        return CaptureResult(False, session_id, f"redaction_failed: {type(exc).__name__}")
    if not ok:
        return CaptureResult(False, session_id, "redaction_failed")
    report = dict(getattr(outcome, "report", {}) or {})
    split_row = data.split_of(session_id)
    if split_row is None:
        split = capture_split(secret, data.key, session_id)
        split_row = {
            "session_id": session_id,
            "split": split.value,
            "block": week_block(now),
            "at": now,
            "secret_sha256": hashlib.sha256(secret).hexdigest(),
            "method": "keyed-uniform-v1",
        }
        _append_jsonl(data.root / "splits.jsonl", split_row)
    revision = len(data.capture_revisions(session_id)) + 1
    record = {
        "schema": CAPTURE_SCHEMA,
        "session_id": session_id,
        "repo_key": data.key,
        "revision": revision,
        "captured_at": now,
        "reason": reason,
        "split": split_row["split"],
        "block": split_row["block"],
        "redaction_report": report,
        "payload": getattr(outcome, "value"),
    }
    safe = "".join(c for c in session_id if c.isalnum() or c in "_-")[:80]
    path = data.root / "captures" / safe / f"rev-{revision}.json.xz"
    _write_private(path, lzma.compress(json.dumps(record, sort_keys=True, default=str).encode("utf-8"), preset=6))
    return CaptureResult(True, session_id, reason, revision, split_row["split"], split_row["block"], str(path), report)


# --------------------------------------------------------------------------------------------------
# Distillation (DEV captures only) and consolidation
# --------------------------------------------------------------------------------------------------

ModelFn = Callable[[str, str], tuple[str, float]]  # (system, user) -> (text, cost_usd)

DISTILL_SYSTEM = (
    "You distill reusable working lessons from one completed coding session in this repository. "
    "A lesson is a procedure that would help a future, different task here (how to build, test, "
    "navigate, or avoid a mistake). Never output facts that only describe this task's code state. "
    "Cite the event ids that support each lesson; prefer builds and tests the session ran. "
    'Return JSON only: {"lessons": [{"cue": str, "procedure": str, "kind": "procedure"|"task_fact", '
    '"evidence": [event ids]}]} with at most 3 lessons; return {"lessons": []} when nothing generalizes.'
)


def render_transcript(payload: Mapping[str, Any], *, max_chars: int = MAX_TRANSCRIPT_CHARS) -> tuple[str, dict[str, bool]]:
    """Compact, event-id-addressable transcript of a capture; returns (text, {event_id: is_verification})."""
    lines: list[str] = []
    events: dict[str, bool] = {}
    for msg in payload.get("messages") or ():
        role = msg.get("role") or msg.get("type") or "?"
        text = str(msg.get("text") or "")[:600]
        if text:
            lines.append(f"[{role}] {text}")
    for ev in payload.get("tool_events") or ():
        eid = str(ev.get("event_id") or "")
        if not eid:
            continue
        verification = bool(ev.get("verification"))
        events[eid] = verification
        cmd = str((ev.get("input") or {}).get("command") or (ev.get("input") or {}).get("path") or "")[:160]
        outcome = ev.get("verification_summary") or str(ev.get("status") or "")
        lines.append(f"<{eid}> {ev.get('tool')}: {cmd} -> {outcome}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars // 2] + "\n...[middle omitted]...\n" + text[-max_chars // 2 :]
    return text, events


def _parse_lessons(text: str) -> list[dict[str, Any]]:
    s, e = text.find("{"), text.rfind("}")
    if s == -1 or e <= s:
        return []
    try:
        obj = json.loads(text[s : e + 1])
    except json.JSONDecodeError:
        return []
    raw = obj.get("lessons") if isinstance(obj, dict) else None
    return [x for x in raw if isinstance(x, dict)][:MAX_LESSONS_PER_SESSION] if isinstance(raw, list) else []


def distill_pending(
    data: RepoData,
    model_fn: ModelFn,
    *,
    cap_usd_per_day: float,
    executor_epoch: str = "daily",
    now: float | None = None,
) -> dict[str, Any]:
    """Distill undistilled DEV captures into candidates (within the daily cap), then consolidate."""
    now = time.time() if now is None else now
    done = {r["session_id"] for r in _read_jsonl(data.root / "distilled.jsonl")}
    backend = data.backend
    report: dict[str, Any] = {"distilled": 0, "candidates": 0, "dropped_task_facts": 0, "skipped_cap": 0, "errors": 0}
    for cap in data.all_captures():
        sid = cap["session_id"]
        if cap.get("split") != SplitKind.DEV.value or sid in done:
            continue
        if data.spend_on_day("distill") + DISTILL_EST_COST_USD > cap_usd_per_day:
            report["skipped_cap"] += 1
            continue
        transcript, events = render_transcript(cap.get("payload") or {})
        if not transcript.strip():
            _append_jsonl(data.root / "distilled.jsonl", {"session_id": sid, "at": now, "lessons": 0, "note": "empty"})
            continue
        try:
            text, cost = model_fn(DISTILL_SYSTEM, transcript)
        except Exception as exc:
            report["errors"] += 1
            report.setdefault("error_detail", []).append(f"{sid}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        data.record_spend("distill", cost, session_id=sid)
        n = 0
        for i, lesson in enumerate(_parse_lessons(text)):
            if lesson.get("kind") == "task_fact":
                report["dropped_task_facts"] += 1
                continue
            cue, proc = str(lesson.get("cue") or "").strip(), str(lesson.get("procedure") or "").strip()
            cited = [str(e) for e in lesson.get("evidence") or () if str(e) in events]
            if not cue or not proc or not cited:
                continue
            grounded = any(events[e] for e in cited)
            pointers = [(e, "event", EvidenceClass.T0 if events[e] else EvidenceClass.H) for e in cited]
            cand = LessonCandidate(
                candidate_id="dcand:" + sha256_text(f"{sid}:{i}:{cue}")[:12],
                task_id=sid,
                group_id=f"daily:{sid}",
                scope=data.scope,
                cue=cue[:300],
                procedure=proc[:1200],
                domain=data.key,
                task_type="daily",
                sources=tuple(SourcePointer(pid, kind, cls) for pid, kind, cls in pointers),
                executor_epoch=executor_epoch,
                valid_from_commit=cap.get("payload", {}).get("head_commit"),
                judge_only=not grounded,
                confidence_cap=None if grounded else 0.6,
                channels=EvidenceChannels(),  # §2.3: nothing at creation; application only from observed use
            )
            backend.write_candidate(cand, pointers=pointers)
            n += 1
        report["distilled"] += 1
        report["candidates"] += n
        _append_jsonl(data.root / "distilled.jsonl", {"session_id": sid, "at": now, "lessons": n, "cost_usd": cost})
    summary = backend.consolidate(record_time=now)
    report["consolidation"] = {"considered": summary.considered, "admitted": summary.admitted,
                               "skipped": summary.skipped, "rejected": summary.rejected}
    return report


# --------------------------------------------------------------------------------------------------
# Injection
# --------------------------------------------------------------------------------------------------


def memory_block(
    data: RepoData,
    query: str,
    *,
    as_of_time: float,
    top_k: int = 5,
    max_chars: int = 4000,
    extra: Sequence[tuple[ExplicitStoreBackend, str]] = (),
) -> tuple[str, list[MemoryItem]]:
    """As-of retrieval over `daily/<repo>` (plus optional extra backends/scopes such as `evoh/exec/java`)."""
    items: list[MemoryItem] = []
    backend = data.backend
    items.extend(backend.retrieve_as_of(query, scopes=[data.scope], as_of_time=as_of_time, top_k=top_k))
    for b, scope in extra:
        items.extend(b.retrieve_as_of(query, scopes=[scope], as_of_time=as_of_time, top_k=top_k))
    items.sort(key=lambda m: (-m.score, m.item_id))
    items = items[:top_k]
    return backend.render(items, max_chars=max_chars), items


# --------------------------------------------------------------------------------------------------
# Install / uninstall / reset / status / card
# --------------------------------------------------------------------------------------------------

OPENCODE_CONFIG_REL = Path(".opencode") / "opencode.json"


def _plugin_entry(plugin_dir: Path, evoh_cmd: Path, data_root: Path | None) -> dict[str, Any]:
    opts: dict[str, Any] = {"mode": "observe", "suppressTitles": False, "features": True, "evohCommand": str(evoh_cmd)}
    if data_root is not None:
        opts["dataRoot"] = str(data_root)
    return {"package": str(Path(plugin_dir).resolve()), "options": opts}


def install(repo: Path, *, plugin_dir: Path, evoh_cmd: Path, data_root: Path | None = None) -> dict[str, Any]:
    """Add the pinned local plugin to `.opencode/opencode.json` and write `.evoh/config.toml`.

    The original `.opencode/opencode.json` (if any) is saved in the data directory, so `uninstall`
    restores it exactly. `.opencode/opencode.jsonc` is not edited (comments would be lost).
    """
    repo = Path(repo).resolve()
    if (repo / ".opencode" / "opencode.jsonc").exists():
        raise RuntimeError("found .opencode/opencode.jsonc; add the plugin entry by hand (see INSTALL.md)")
    data = RepoData(repo, data_root).ensure()
    cfg_path = repo / OPENCODE_CONFIG_REL
    original = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else None
    backup = data.root / "install_backup.json"
    if not backup.is_file():
        _write_private(backup, json.dumps({"opencode_json": original}).encode())
    cfg: dict[str, Any] = json.loads(original) if original else {"$schema": "https://opencode.ai/config.json"}
    entry = _plugin_entry(plugin_dir, evoh_cmd, data_root)
    plugins = [p for p in cfg.get("plugins", []) if not (isinstance(p, dict) and p.get("package") == entry["package"]) and p != entry["package"]]
    plugins.append(entry)
    cfg["plugins"] = plugins
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    evoh_cfg = repo / CONFIG_REL
    if not evoh_cfg.is_file():
        evoh_cfg.parent.mkdir(parents=True, exist_ok=True)
        evoh_cfg.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
    # Local-only ignore: the files hold machine-specific paths; never edit the shared .gitignore.
    exclude = repo / ".git" / "info" / "exclude"
    if exclude.parent.is_dir():
        current = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if ".evoh/" not in current.split():
            exclude.write_text(current + ("" if current.endswith("\n") or not current else "\n") + ".evoh/\n", encoding="utf-8")
    return {"repo": str(repo), "data_dir": str(data.root), "opencode_json": str(cfg_path), "config": str(evoh_cfg)}


def uninstall(repo: Path, *, plugin_dir: Path, data_root: Path | None = None) -> dict[str, Any]:
    """Remove the plugin entry and `.evoh/`; restore the original `.opencode/opencode.json`."""
    repo = Path(repo).resolve()
    data = RepoData(repo, data_root)
    cfg_path = repo / OPENCODE_CONFIG_REL
    backup = data.root / "install_backup.json"
    restored = "none"
    if backup.is_file():
        original = json.loads(backup.read_text(encoding="utf-8")).get("opencode_json")
        if original is None:
            if cfg_path.is_file():
                cfg_path.unlink()
                if not any(cfg_path.parent.iterdir()):
                    cfg_path.parent.rmdir()
            restored = "removed"
        else:
            cfg_path.write_text(original, encoding="utf-8")
            restored = "original"
        backup.unlink()
    elif cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        pkg = str(Path(plugin_dir).resolve())
        cfg["plugins"] = [p for p in cfg.get("plugins", []) if not (isinstance(p, dict) and p.get("package") == pkg) and p != pkg]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        restored = "entry_removed"
    evoh_dir = repo / ".evoh"
    if evoh_dir.is_dir():
        shutil.rmtree(evoh_dir)
    exclude = repo / ".git" / "info" / "exclude"
    if exclude.is_file():
        exclude.write_text("".join(l for l in exclude.read_text(encoding="utf-8").splitlines(keepends=True) if l.strip() != ".evoh/"), encoding="utf-8")
    return {"repo": str(repo), "opencode_json": restored, "data_dir_kept": str(data.root)}


def set_capture(repo: Path, enabled: bool) -> Path:
    return set_config_value(repo, "daily", "capture", enabled)


def reset(repo: Path, *, data_root: Path | None = None, export: Path | None = None) -> dict[str, Any]:
    """Delete this repository's captures, store, splits, ledgers and cards (optionally export first)."""
    data = RepoData(repo, data_root)
    if not data.root.exists():
        return {"deleted": False, "reason": "no data"}
    exported = None
    if export is not None:
        export = Path(export)
        export.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(export, "w:gz") as tf:
            tf.add(data.root, arcname=data.key)
        os.chmod(export, 0o600)
        exported = str(export)
    backup = data.root / "install_backup.json"
    keep = backup.read_bytes() if backup.is_file() else None
    shutil.rmtree(data.root)
    if keep is not None:  # still installed: keep only what uninstall needs to restore the config
        _write_private(backup, keep)
    return {"deleted": True, "data_dir": str(data.root), "exported": exported, "kept_install_backup": keep is not None}


def status(repo: Path, *, data_root: Path | None = None, session_id: str | None = None) -> dict[str, Any]:
    cfg = load_repo_config(Path(repo))
    data = RepoData(cfg.repo_root, data_root)
    splits = _read_jsonl(data.root / "splits.jsonl")
    out: dict[str, Any] = {
        "repo": str(cfg.repo_root),
        "config": cfg.to_dict(),
        "data_dir": str(data.root),
        "captured_sessions": len(splits),
        "splits": {k.value: sum(1 for r in splits if r.get("split") == k.value) for k in (SplitKind.DEV, SplitKind.HOLDOUT, SplitKind.VAULT)},
        "spend_today_usd": {"distill": round(data.spend_on_day("distill"), 4), "rlm": round(data.spend_on_day("rlm"), 4)},
    }
    if data.root.is_dir():
        out["memory_active_lessons"] = len(data.backend.store.list_lessons(scope=data.scope))
    if session_id:
        out["session"] = data.load_session(session_id)
        out["session_split"] = data.split_of(session_id)
    return out


def render_card(repo: Path, session_id: str, *, data_root: Path | None = None) -> str:
    """Compact session summary to paste into the external research notebook (no report collection)."""
    cfg = load_repo_config(Path(repo))
    data = RepoData(cfg.repo_root, data_root)
    sess = data.load_session(session_id)
    split = data.split_of(session_id)
    revs = data.capture_revisions(session_id)
    summary = sess.get("summary") or {}
    tele = summary.get("telemetry") or {}

    def ts(v: Any) -> str:
        return dt.datetime.fromtimestamp(float(v), tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if v else "?"

    lines = [
        f"evoh session card — {cfg.repo_root.name}",
        f"- session: {session_id}",
        f"- repo key: {data.key}",
        f"- time: {ts(sess.get('opened_at'))} – {ts(sess.get('last_activity_at'))}",
        f"- profile: {(sess.get('settings') or {}).get('profile', '?')} (arm {(sess.get('settings') or {}).get('arm', '?')})",
        f"- capture: {'captured rev ' + str(len(revs)) if revs else ('off' if not (sess.get('settings') or {}).get('capture') else 'pending')}"
        + (f"; split {split['split']} ({split['block']})" if split else ""),
        f"- memories injected: {', '.join(sess.get('injected_ids') or []) or 'none'}",
        f"- verbs: {json.dumps(tele.get('verbs') or {}, sort_keys=True)}; rlm_query calls: {sess.get('rlm_calls', 0)}",
        f"- T1 advisory: {sess.get('t1_summary') or 'none'}",
        f"- evoh-side cost: ${data.spend_for_session(session_id):.4f}",
    ]
    if sess.get("omissions"):
        lines.append(f"- omitted (fail-visible): {'; '.join(sess['omissions'][:5])}")
    return "\n".join(lines)
