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
    distill.lock                          one distilling process per data root (clones and worktrees share it)

Rules (design §18.2): only sessions of opted-in repositories are captured and opted-out sessions
never are; the host session store is never read wholesale; redaction runs before anything is
written and fails closed; splits are assigned before any learner reads a capture; only DEV
captures are distilled; nothing reaches the executor unless the session's profile includes memory.
"""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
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
import math
import threading
import uuid
from typing import Any, Callable, Mapping, Sequence

from .assignment import DEFAULT_SHARES
from .b2_library import ConsolidationOp, LessonCandidate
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
MAX_TRANSCRIPT_CHARS = 14_000  # the conversation timeline; the evidence ledger is added in full
MAX_LESSONS_PER_REVISION = 6  # new or revised lessons per capture revision; unmentioned lessons are kept
DISTILL_EST_COST_USD = 0.05  # reserved per distillation call before the real cost is known
DISTILL_MAX_ATTEMPTS = 2
DISTILL_LOCK_NAME = "distill.lock"
# One thread per process, and one process per shared data root (non-blocking `distill.lock`), owns the
# daily learning transition, including completion and consolidation. This deliberately is not a
# repository-wide budget reservation protocol.
_DISTILL_LOCK = threading.RLock()
_DISTILL_DEPTH = threading.local()
_DATA_LOCK = threading.RLock()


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
    tmp = path.with_name(path.name + f".tmp{os.getpid()}.{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    _private_mkdir(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.seek(0, os.SEEK_END)
        end = fh.tell()
        prefix = b""
        if end:
            fh.seek(end - 1)
            prefix = b"" if fh.read(1) == b"\n" else b"\n"
            fh.seek(0, os.SEEK_END)
        fh.write(prefix + (json.dumps(row, sort_keys=True, default=str) + "\n").encode())
        fh.flush()
        os.fsync(fh.fileno())


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except json.JSONDecodeError:
                continue
    return rows


class RepoData:
    def __init__(self, repo_root: Path, data_root: Path | None = None, *, migrate: bool = True,
                 clock: Callable[[], float] | None = None) -> None:
        from .repo_memory import repository_data_layout

        self.repo_root = Path(repo_root).resolve()
        self.data_root = Path(data_root or DEFAULT_DATA_ROOT)
        # The ledger's wall clock: the time of a `record_spend` row without an explicit `at`, and "today" for
        # `spend_on_day` without a `day` (UTC). Default: `time.time()` at each call. Tests pin it so a run crossing
        # UTC midnight between writing rows and checking a daily cap stays consistent.
        self.clock: Callable[[], float] = clock if clock is not None else (lambda: time.time())
        layout = repository_data_layout(self.repo_root, self.data_root, migrate=migrate)
        self.key = layout.key
        self.root = layout.root
        self.scope = f"daily/{self.key}"
        self.memory_sources = layout.read_sources
        self.conflicts = layout.conflicts
        self.migration_receipt = layout.receipt
        self.rolled_back = layout.rolled_back
        # Identity disagreements are reported, never raised (see repo_memory); receipts are
        # written only when migrate=True. related_roots keep stored splits across a migration.
        self.identity_notices = layout.notices
        self.related_roots = layout.related_roots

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
    def record_spend(self, kind: str, usd: float | None, **meta: Any) -> None:
        from .ledger import UNKNOWN_COST_ALLOWANCE_USD

        known = isinstance(usd, (int, float)) and not isinstance(usd, bool) and math.isfinite(usd) and usd >= 0
        charged = float(usd) if known else UNKNOWN_COST_ALLOWANCE_USD
        _append_jsonl(self.root / "ledger.jsonl", {"kind": kind, "usd": round(charged, 6),
                      "cost_known": known, "at": self.clock(), **meta})

    def spend_on_day(self, kind: str, *, day: dt.date | None = None) -> float:
        from .ledger import UNKNOWN_COST_ALLOWANCE_USD

        day = day or dt.datetime.fromtimestamp(self.clock(), tz=dt.timezone.utc).date()
        total = 0.0
        for r in _read_jsonl(self.root / "ledger.jsonl"):
            if r.get("kind") == kind and dt.datetime.fromtimestamp(float(r["at"]), tz=dt.timezone.utc).date() == day:
                total += float(r["usd"]) if isinstance(r.get("usd"), (int, float)) else UNKNOWN_COST_ALLOWANCE_USD
                if not r.get("unknown_cost_charged"):
                    total += int(r.get("cost_unknown_calls") or 0) * UNKNOWN_COST_ALLOWANCE_USD
        if kind in ("rlm", "program"):
            total = max(total, self._journal_spend(kind, day=day))
        return total

    def spend_for_session(self, session_id: str, *, include_distill: bool = False) -> float:
        """The session's own evoh-side spend (its RLM and program caps). Distilling the session's capture
        afterwards is repository spend under the daily distill cap, so it is excluded unless asked for."""
        from .ledger import UNKNOWN_COST_ALLOWANCE_USD

        by_kind: dict[str, float] = {}
        for r in _read_jsonl(self.root / "ledger.jsonl"):
            if r.get("session_id") != session_id:
                continue
            kind = str(r.get("kind") or "other")
            if kind == "distill" and not include_distill:
                continue
            charge = float(r["usd"]) if isinstance(r.get("usd"), (int, float)) else UNKNOWN_COST_ALLOWANCE_USD
            if not r.get("unknown_cost_charged"):
                charge += int(r.get("cost_unknown_calls") or 0) * UNKNOWN_COST_ALLOWANCE_USD
            by_kind[kind] = by_kind.get(kind, 0.0) + charge
        for kind in ("rlm", "program"):
            by_kind[kind] = max(by_kind.get(kind, 0.0), self._journal_spend(kind, session_id=session_id))
        return sum(by_kind.values())

    def _journal_spend(self, kind: str, *, session_id: str | None = None, day: dt.date | None = None) -> float:
        """An interrupted query/program remains charged even before its aggregate ledger row."""
        from .ledger import UNKNOWN_COST_ALLOWANCE_USD

        calls = {str(r.get("call_id")): r for r in _read_jsonl(self.root / "subcalls.jsonl")
                 if r.get("kind") == kind and r.get("phase") != "refused"}
        total = 0.0
        for r in calls.values():
            if session_id is not None and r.get("session_id") != session_id:
                continue
            if day is not None and dt.datetime.fromtimestamp(float(r.get("at") or 0), tz=dt.timezone.utc).date() != day:
                continue
            cost = r.get("cost_usd")
            known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0
            total += float(cost) if known else UNKNOWN_COST_ALLOWANCE_USD
        return total

    # sessions ------------------------------------------------------------------------------
    def session_path(self, session_id: str) -> Path:
        safe = "".join(c for c in session_id if c.isalnum() or c in "_-")[:80]
        return self.root / "sessions" / f"{safe}.json"

    def load_session(self, session_id: str) -> dict[str, Any]:
        # The sidecar journals daily changes beside the snapshot (core/session_journal.py).
        from .session_journal import load as load_journaled

        return load_journaled(self.session_path(session_id))[0]

    def save_session(self, session_id: str, data: Mapping[str, Any]) -> None:
        from .daily_safety import redact_record

        with _DATA_LOCK:
            clean = redact_record(dict(data))
            _write_private(self.session_path(session_id), (json.dumps(clean, indent=1, sort_keys=True, default=str) + "\n").encode())

    def append_telemetry(self, session_id: str, row: Mapping[str, Any]) -> None:
        from .daily_safety import redact_record

        safe = "".join(c for c in session_id if c.isalnum() or c in "_-")[:80]
        _append_jsonl(self.root / "telemetry" / f"{safe}.jsonl", redact_record(dict(row)))

    def observed_events(self, session_id: str) -> list[dict[str, Any]]:
        safe = self.session_path(session_id).stem
        rows = _read_jsonl(self.root / "events" / f"{safe}.jsonl")
        return list({str(r.get("event_id")): r for r in rows if r.get("event_id")}.values())

    def append_observed_event(self, session_id: str, row: Mapping[str, Any]) -> None:
        from .daily_safety import redact_record

        safe = self.session_path(session_id).stem
        _append_jsonl(self.root / "events" / f"{safe}.jsonl", redact_record(dict(row)))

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
        from .repo_memory import lesson_context

        captured_payload = dict(payload)
        if "memory_context" not in captured_payload:
            captured_payload["memory_context"] = lesson_context(data.repo_root, data_root=data.root.parent.parent)
        outcome = redact(captured_payload)
        ok = bool(getattr(outcome, "ok", False))
    except Exception as exc:  # any redaction failure stores nothing
        return CaptureResult(False, session_id, f"redaction_failed: {type(exc).__name__}")
    if not ok:
        return CaptureResult(False, session_id, "redaction_failed")
    report = dict(getattr(outcome, "report", {}) or {})
    split_row = data.split_of(session_id)
    if split_row is None:
        # P6-L5: a session that spans a migration (conflict copy or rollback) keeps its stored split.
        from .repo_memory import prior_split_row

        split_row = prior_split_row(data, session_id)
        if split_row is not None:
            _append_jsonl(data.root / "splits.jsonl", split_row)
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

ModelFn = Callable[[str, str], tuple[str, float | None]]

DISTILL_SYSTEM = (
    "You distill reusable working lessons from one coding session in this repository. "
    "A lesson is a procedure that would help a future, different task here (how to build, test, "
    "navigate, or avoid a mistake). Never output facts that only describe this task's code state. "
    "Cite the event or note ids listed in [EVIDENCE LEDGER] that support each lesson; the ledger lists "
    "every check and note of the session, including ones whose output was shortened. A failed check alone is "
    "not grounding: a recovery lesson must also cite a later passing check of the same kind and at least the "
    "failing scope. Notes can ground lessons but are not test results. Review the final state and corrections. "
    "[PRIOR REVISION LESSONS] lists this session's lessons from earlier revisions; they are kept unless you "
    "change them. Return only new lessons and lessons you revise. Use supersedes: [prior lesson ids] when a "
    "lesson replaces one, even if its cue changes, and list in retire the prior lesson ids that later evidence "
    "in this session contradicts. "
    'Return JSON only: {"lessons": [{"cue": str, "procedure": str, "kind": "procedure"|"task_fact", '
    '"evidence": [ids], "supersedes": [prior lesson ids]}], "retire": [prior lesson ids]} with at most '
    f'{MAX_LESSONS_PER_REVISION} lessons; return {{"lessons": []}} when nothing new generalizes.'
)


def _event_time(value: Any, fallback: float = 0.0) -> float:
    if isinstance(value, Mapping):
        value = value.get("completed", value.get("created", value.get("start")))
    if isinstance(value, (int, float)):
        return float(value) / 1000 if value > 100_000_000_000 else float(value)
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return fallback


_TAIL_CAPS = (2000, 600, 200, 0)  # output tails are shortened first ...
_MESSAGE_CAPS = (1000, 400, 160)  # ... then messages and notes; then whole timeline lines are omitted


def _message_time(value: Any, fallback: float) -> float:
    """Conversation text is placed at its start: a long assistant turn spans the tool calls it made."""
    if isinstance(value, Mapping):
        value = value.get("start", value.get("created", value.get("completed")))
    return _event_time(value, fallback)


def _clip(text: str, cap: int, *, keep_end: bool) -> str:
    """Head and tail of `text`; `keep_end` gives the tail (an assistant's conclusion) the larger share."""
    if len(text) <= cap:
        return text
    marker = " ...[shortened]... "
    room = max(0, cap - len(marker))
    head = room * 2 // 5 if keep_end else room * 3 // 5
    return text[:head] + marker + (text[len(text) - (room - head):] if room > head else "")


def _ledger_line(eid: str, check: Mapping[str, Any], cmd: str) -> str:
    scope = str(check.get("scope") or "unknown")
    where = (f" module={check.get('module')}" if scope == "module" and check.get("module") else "") + \
            (f" coverage={str(check.get('coverage'))[:80]}" if scope == "targeted" and check.get("coverage") else "")
    summary = str(check.get("summary") or "")[:80]
    return (f"<{eid}> {check.get('kind') or 'check'} {str(check.get('status') or 'inconclusive').upper()} scope={scope}{where} "
            f"trusted={'yes' if check.get('trusted') else 'no'} - {summary}" + (f" - {cmd[:60]}" if cmd else ""))


def render_transcript(payload: Mapping[str, Any], *, max_chars: int = MAX_TRANSCRIPT_CHARS) -> tuple[str, dict[str, dict[str, Any]]]:
    """Chronological transcript, then an evidence ledger that is never truncated.

    The timeline (messages, events with failure output tails, notes) is fitted into `max_chars` by
    shortening output tails, then messages, then omitting whole middle lines. The ledger lists every
    check and note with its id, so every returned evidence id stays citable. Legacy boolean
    verification never implies a pass.
    """
    items: list[dict[str, Any]] = []
    evidence: dict[str, dict[str, Any]] = {}
    cursor = 0.0
    for msg in payload.get("messages") or ():
        if not isinstance(msg, Mapping):
            continue
        role = str(msg.get("role") or msg.get("type") or "?")
        cursor = _message_time(msg.get("at", msg.get("time")), cursor)
        parts = [p for p in msg.get("parts") or () if isinstance(p, Mapping) and str(p.get("text") or "")]
        for part in parts or ({"text": msg.get("text")},):
            text = str(part.get("text") or "")
            if text:
                items.append({"kind": "text", "at": _message_time(part.get("time", part.get("at")), cursor),
                              "role": role, "text": text})
    for ev in payload.get("tool_events") or ():
        eid = str(ev.get("event_id") or "")
        if not eid:
            continue
        entries = ev.get("verification")
        checks = [dict(x) for x in entries if isinstance(x, Mapping)] if isinstance(entries, list) else []
        at = _event_time(ev.get("at"), cursor)
        evidence[eid] = {"kind": "event", "at": at, "checks": checks}
        inp = ev.get("input") if isinstance(ev.get("input"), Mapping) else {}
        cmd = str(inp.get("command") or inp.get("filePath") or inp.get("path") or "")[:300]
        outcomes = [f"{c.get('kind')}: {str(c.get('status') or 'inconclusive').upper()} {c.get('summary') or ''} "
                    f"(scope={c.get('scope') or 'unknown'}, trusted={bool(c.get('trusted'))})" for c in checks]
        outcome = "; ".join(outcomes) or str(ev.get("verification_summary") or ev.get("status") or "INCONCLUSIVE")
        failing = any(c.get("status") in ("failed", "inconclusive") for c in checks)
        items.append({"kind": "event", "at": at, "id": eid, "cmd": cmd, "checks": checks,
                      "line": f"<{eid}> {ev.get('tool')}: {cmd} -> {outcome}",
                      "tail": str(ev.get("output_tail") or ev.get("output_preview") or "") if failing else ""})
    sid = str(payload.get("session_id") or (payload.get("state_summary") or {}).get("session_id") or "session")
    for i, note in enumerate(payload.get("notes") or (), 1):
        nid = str(note.get("note_id") or f"note:{sid}:{i}")
        at = _event_time(note.get("at"), cursor)
        evidence[nid] = {"kind": "note", "at": at, "checks": []}
        items.append({"kind": "note", "at": at, "id": nid, "cue": str(note.get("cue") or ""), "text": str(note.get("text") or "")})
    order = sorted(range(len(items)), key=lambda i: (items[i]["at"], i))
    items = [items[i] for i in order]
    ledger: list[str] = []
    for n, item in enumerate(items):
        if item["kind"] == "text":
            continue
        evidence[item["id"]]["order"] = n
        if item["kind"] == "note":
            ledger.append(f"<{item['id']}> note - {item['cue'][:80]}")
        for check in item.get("checks", ()):
            ledger.append(_ledger_line(item["id"], check, item["cmd"]))

    def render(tail_cap: int, msg_cap: int) -> list[str]:
        out = []
        for item in items:
            if item["kind"] == "text":
                out.append(f"[{item['role']}] {_clip(item['text'], msg_cap, keep_end=item['role'] == 'assistant')}")
            elif item["kind"] == "note":
                out.append(f"<{item['id']}> NOTE {item['cue']}: {_clip(item['text'], msg_cap, keep_end=False)}")
            else:
                tail = item["tail"][-tail_cap:] if tail_cap and item["tail"] else ""
                out.append(item["line"] + ("\n[CHECK OUTPUT TAIL] " + tail if tail else ""))
        return out

    final = "\n[FINAL STATE] " + json.dumps(payload.get("state_summary") or {}, sort_keys=True, default=str)[:2500]
    ledger_text = "\n[EVIDENCE LEDGER] every check and note of this session, in order; cite these ids\n" + ("\n".join(ledger) or "(none)")
    room = max(max_chars // 3, max_chars - len(final) - len(ledger_text))
    plans = [(t, _MESSAGE_CAPS[0]) for t in _TAIL_CAPS] + [(0, m) for m in _MESSAGE_CAPS[1:]]
    for tail_cap, msg_cap in plans:
        lines = render(tail_cap, msg_cap)
        text = "\n".join(lines)
        if len(text) <= room:
            break
    else:
        marker = "...[middle of the timeline omitted; the evidence ledger lists every check and note]..."
        budget = max(0, room - len(marker) - 2)
        head: list[str] = []
        used = 0
        for line in lines:
            if used + len(line) + 1 > budget // 2:
                break
            head.append(line)
            used += len(line) + 1
        tail_lines: list[str] = []
        for line in reversed(lines[len(head):]):
            if used + len(line) + 1 > budget:
                break
            tail_lines.append(line)
            used += len(line) + 1
        text = "\n".join([*head, marker, *reversed(tail_lines)])
    return text + ledger_text + final, evidence


_SCOPE_RANK = {"unknown": -1, "targeted": 0, "module": 1, "full": 2}


def _covers(narrow: Mapping[str, Any], broad: Mapping[str, Any]) -> bool:
    """`broad` is a check of the same kind at `narrow`'s scope or wider (same module or same selection)."""
    if broad.get("kind") != narrow.get("kind") or _SCOPE_RANK.get(str(broad.get("scope")), -1) < _SCOPE_RANK.get(str(narrow.get("scope")), 2):
        return False
    if broad.get("scope") == "module" and narrow.get("module") != broad.get("module"):
        return False
    if broad.get("scope") == "targeted" and narrow.get("coverage") != broad.get("coverage"):
        return False
    return broad.get("scope") in ("targeted", "module", "full")


def lesson_grounding(cited: Sequence[str], evidence: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """Grounding of one lesson against the whole revision's evidence.

    A failure needs a later covering pass of the same kind, even when a note is also cited. A cited
    pass that a later failure of the same kind at equal or broader scope superseded (cited or not)
    grounds nothing.
    """
    cited = [e for e in cited if e in evidence]

    def when(e: str) -> tuple[float, int]:
        return (float(evidence[e]["at"]), int(evidence[e].get("order", 0)))

    checks = [(when(e), c) for e in cited for c in evidence[e].get("checks", ())]
    later_failures = [(when(e), c) for e in evidence for c in evidence[e].get("checks", ()) if c.get("status") == "failed"]
    failed = [(at, c) for at, c in checks if c.get("status") == "failed"]
    cited_passes = [(at, c) for at, c in checks if c.get("status") == "passed"]
    passed = [(pa, p) for pa, p in cited_passes if not any(fa > pa and _covers(p, f) for fa, f in later_failures)]
    superseded = len(passed) < len(cited_passes)
    recovery = bool(failed) and all(any(pa > fa and _covers(f, p) for pa, p in passed) for fa, f in failed)
    note = any(evidence[e].get("kind") == "note" for e in cited)
    grounded = recovery if failed else bool(passed or note)
    scopes = [str(c.get("scope") or "unknown") for _, c in passed]
    kind = ("recovery" if recovery else "note" if note and not failed else "passing_check" if grounded
            else "superseded_check" if superseded else "ungrounded")
    return {"daily_status": "active" if grounded else "pending", "grounding": kind,
            "minimum_scope": min(scopes, key=lambda x: _SCOPE_RANK.get(x, -1)) if scopes else "note" if note else "unknown"}


def _parse_response(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """(at most MAX_LESSONS_PER_REVISION lessons, prior lesson ids the revision retires)."""
    s, e = text.find("{"), text.rfind("}")
    if s == -1 or e <= s:
        return [], []
    try:
        obj = json.loads(text[s : e + 1])
    except json.JSONDecodeError:
        return [], []
    if not isinstance(obj, dict):
        return [], []
    raw, retire = obj.get("lessons"), obj.get("retire")
    lessons = [x for x in raw if isinstance(x, dict)][:MAX_LESSONS_PER_REVISION] if isinstance(raw, list) else []
    return lessons, ([str(x) for x in retire if isinstance(x, (str, int)) and not isinstance(x, bool)] if isinstance(retire, list) else [])


def content_hash(payload: Mapping[str, Any]) -> str:
    """What a revision can learn from: messages, tool events, notes and the session's own state.

    `state_summary.belief` is recomputed against the live workspace at capture time, so an unrelated edit
    changes it; the outcomes it summarizes are in the hashed events. Head commit, memory context,
    capabilities and harness history describe the checkout, not the session, and are not hashed.
    """
    state = {k: v for k, v in (payload.get("state_summary") or {}).items() if k != "belief"}
    return sha256_text(json.dumps({"messages": payload.get("messages") or [], "tool_events": payload.get("tool_events") or [],
                                   "notes": payload.get("notes") or [], "state": state}, sort_keys=True, default=str))


def _new_report() -> dict[str, Any]:
    return {"distilled": 0, "candidates": 0, "dropped_task_facts": 0, "skipped_cap": 0, "errors": 0, "skipped_done": 0,
            "skipped_unchanged": 0, "skipped_busy": 0, "skipped_retries": 0, "skipped_locked": 0, "retired": 0, "kept": 0,
            "protected_operator_selected": 0, "carried_grounding": 0, "cross_session_updates": 0}


def distill_pending(
    data: RepoData,
    model_fn: ModelFn,
    *,
    cap_usd_per_day: float,
    executor_epoch: str = "daily",
    now: float | None = None,
    unknown_allowance_usd: float = DISTILL_EST_COST_USD,
    max_attempts: int = DISTILL_MAX_ATTEMPTS,
    quiet_seconds: float = 1800,
    operator: bool = False,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """One serialized revision transition; dispatch intent/charge precedes every possibly billed call.

    A saved response is replayed after a crash without re-calling the provider. At most `max_attempts`
    dispatches are permitted for a revision, including interrupted attempts. Threads of one process wait
    for each other; another process holding `<data root>/distill.lock` (a clone or worktree sharing the
    data root) makes this call return at once with `skipped_locked`. No cross-process budget
    reservations are claimed by this API.

    `operator=True` (`evoh daily distill`) distills busy sessions at once; a capture taken with reason
    `operator` (`/evoh-capture now`) is never treated as busy. `now` is the record time of this pass;
    the ledger day and the quiet check read `clock` (default: `now` advanced by the elapsed time).
    """
    with _DISTILL_LOCK:
        depth = getattr(_DISTILL_DEPTH, "n", 0)
        if not data.root.is_dir():
            return {**_new_report(), "consolidation": {"considered": 0, "admitted": 0, "skipped": 0, "rejected": 0}}
        fd = None
        if depth == 0:
            fd = os.open(data.root / DISTILL_LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return {**_new_report(), "skipped_locked": 1,
                        "consolidation": {"considered": 0, "admitted": 0, "skipped": 0, "rejected": 0}}
        _DISTILL_DEPTH.n = depth + 1
        try:
            return _distill_pending(data, model_fn, cap_usd_per_day=cap_usd_per_day, executor_epoch=executor_epoch,
                                    now=now, unknown_allowance_usd=unknown_allowance_usd, max_attempts=max_attempts,
                                    quiet_seconds=quiet_seconds, operator=operator, clock=clock)
        finally:
            _DISTILL_DEPTH.n = depth
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)


def _cue_key(cue: str) -> str:
    from .store import tokenize

    return " ".join(tokenize(cue))


def _owner(lesson: Any) -> str | None:
    """The session a daily lesson belongs to (pre-A1 lessons: their single `daily:` ancestry group)."""
    meta = lesson.applicability_dict()
    if meta.get("session_id"):
        return str(meta["session_id"])
    groups = [g for g in lesson.envelope.ancestry_group_ids if g.startswith("daily:")]
    return groups[0][len("daily:"):] if len(groups) == 1 else None


def _owned_by(lesson: Any, session_id: str) -> bool:
    meta = lesson.applicability_dict()
    return meta.get("session_id") == session_id or (
        not meta.get("session_id") and f"daily:{session_id}" in lesson.envelope.ancestry_group_ids)


def _daily_target(cue: str, owner: str, related: Sequence[str], active: Sequence[Any],
                  resolve: Callable[[str], str | None]) -> Any | None:
    """The active lesson a candidate revises: an explicit supersession, else the same cue in the same
    session, else the same cue in another session (the store keeps one active lesson per cue)."""
    by_id = {l.envelope.id: l for l in active}
    for rid in related:
        head = by_id.get(rid) or by_id.get(resolve(rid) or "")
        if head is not None:
            return head
    key = _cue_key(cue)
    same = [l for l in active if _cue_key(l.cue) == key]
    return next((l for l in same if _owned_by(l, owner)), same[0] if same else None)


def _daily_refusal(meta: Mapping[str, str], target: Any, owner: str) -> str | None:
    target_meta = target.applicability_dict()
    if meta.get("daily_status") != "active":
        if target_meta.get("daily_status") == "active" or target_meta.get("operator_selected"):
            return "a pending candidate never updates an active lesson"
        if not _owned_by(target, owner):
            return "a pending candidate never updates another session's lesson"
    elif not _owned_by(target, owner) and target_meta.get("operator_selected"):
        return "another session never changes an operator-selected lesson"
    return None


def _daily_proposal_fn(backend: ExplicitStoreBackend) -> Callable[[LessonCandidate, Sequence[Any]], ConsolidationOp]:
    def propose(candidate: LessonCandidate, active: Sequence[Any]) -> ConsolidationOp:
        meta = candidate.applicability_dict()
        owner = str(meta.get("session_id") or candidate.task_id)
        target = _daily_target(candidate.cue, owner, candidate.related_lesson_ids, active, backend._latest_revision)
        if target is None:
            return ConsolidationOp(op="add", candidate_id=candidate.candidate_id, cue=candidate.cue,
                                   procedure=candidate.procedure, reason="daily outcome-gated lesson")
        refusal = _daily_refusal(meta, target, owner)
        if refusal:
            return ConsolidationOp(op="skip", candidate_id=candidate.candidate_id, target_ids=(target.envelope.id,), reason=refusal)
        # Daily corrections replace the old procedure, never concatenate contradictory instructions.
        return ConsolidationOp(op="update", candidate_id=candidate.candidate_id, target_ids=(target.envelope.id,),
                               cue=candidate.cue, procedure=candidate.procedure,
                               reason=f"daily revision {meta.get('updated_by_revision') or meta.get('capture_revision')}")
    return propose


def _evidence_present(lesson: Any, evidence: Mapping[str, Any]) -> bool:
    cited = [s.pointer_id for s in lesson.envelope.sources if s.kind in ("event", "note")]
    return bool(cited) and all(p in evidence for p in cited)


def _retire_daily(backend: ExplicitStoreBackend, lesson_id: str, *, revision: str, digest: str, at: float,
                  report: dict[str, Any]) -> bool:
    """Archive the current head of `lesson_id`; operator selections and this revision's own lessons stay."""
    head_id = backend._latest_revision(lesson_id)
    head = backend.store.get_lesson(head_id) if head_id else None
    if head is None or head.applicability_dict().get("capture_revision") == revision:
        return False
    if head.applicability_dict().get("operator_selected"):
        report["protected_operator_selected"] += 1
        return False
    backend.store.archive_lesson(head.envelope.id, f"{head.envelope.id}:daily-retired:{revision}:{digest[:8]}",
                                 record_time=max(at, head.envelope.record_time))
    report["retired"] += 1
    return True


def _distill_pending(data: RepoData, model_fn: ModelFn, *, cap_usd_per_day: float, executor_epoch: str,
                     now: float | None, unknown_allowance_usd: float, max_attempts: int,
                     quiet_seconds: float, operator: bool, clock: Callable[[], float] | None) -> dict[str, Any]:
    from .daily_safety import redact_record
    from .exec_distill import screen_daily_candidate
    from .ledger import SubcallRefusedError

    if clock is None:
        if now is None:
            clock = time.time
        else:
            origin, t0 = float(now), time.monotonic()

            def clock() -> float:
                return origin + (time.monotonic() - t0)
    now = clock() if now is None else now
    if not math.isfinite(unknown_allowance_usd) or unknown_allowance_usd <= 0:
        raise ValueError("unknown_allowance_usd must be positive and finite")
    done_rows = _read_jsonl(data.root / "distilled.jsonl")
    done = {(r.get("session_id"), r.get("revision"), r.get("content_hash")) for r in done_rows}
    backend = data.backend
    propose = _daily_proposal_fn(backend)
    report = _new_report()
    totals = {"considered": 0, "admitted": 0, "skipped": 0, "rejected": 0}
    # Route by split metadata BEFORE opening a payload: do not read held-out captures at all.
    for split in _read_jsonl(data.root / "splits.jsonl"):
        if split.get("split") != SplitKind.DEV.value:
            continue
        sid = str(split["session_id"])
        revs = data.capture_revisions(sid)
        if not revs:
            continue
        cap = data.read_capture(revs[-1])
        payload = cap.get("payload") or {}
        digest = content_hash(payload)
        revision = str(cap["revision"])
        identity = {"session_id": sid, "revision": int(cap["revision"]), "content_hash": digest}
        legacy = sha256_text(json.dumps(payload, sort_keys=True, default=str))  # rows written before the stable hash
        if (sid, cap["revision"], digest) in done or (sid, cap["revision"], legacy) in done:
            report["skipped_done"] += 1
            continue
        identical = next((r for r in reversed(done_rows) if r.get("session_id") == sid), None)
        if identical is not None and identical.get("content_hash") == digest:
            _append_jsonl(data.root / "distilled.jsonl", {**identity, "at": clock(), "status": "done",
                          "same_content_as_revision": identical.get("revision"), "lessons": identical.get("lessons", 0)})
            report["skipped_unchanged"] += 1
            continue
        if not operator and cap.get("reason") != "operator":
            saved = data.load_session(sid)
            activity = float(saved.get("last_activity_at") or cap["captured_at"])
            if (activity > float(cap["captured_at"]) or
                    (cap.get("reason") not in ("idle", "unload") and clock() - activity < quiet_seconds)):
                report["skipped_busy"] += 1
                continue
        transcript, events = render_transcript({"session_id": sid, **payload})
        prior = [l for l in backend.store.list_lessons(scope=data.scope, active_only=True)
                 if _owned_by(l, sid) and l.applicability_dict().get("capture_revision") != revision]
        prior_ids = {l.envelope.id for l in prior}
        previous = [{"id": l.envelope.id, "cue": l.cue, "procedure": l.procedure,
                     "status": l.applicability_dict().get("daily_status") or "pending"} for l in prior]
        prompt = transcript + "\n[PRIOR REVISION LESSONS] " + json.dumps(previous)
        response_path = data.root / "distill_responses" / data.session_path(sid).stem / f"rev-{cap['revision']}-{digest[:16]}.json"
        cached = json.loads(response_path.read_text()) if response_path.is_file() else None
        if cached is None:
            # A capture revision is immutable, so its attempts are counted by (session, revision).
            attempts = [r for r in _read_jsonl(data.root / "distill_attempts.jsonl")
                        if r.get("session_id") == sid and r.get("revision") == identity["revision"] and r.get("phase") == "dispatch"]
            if len(attempts) >= max_attempts:
                report["skipped_retries"] += 1
                continue
            dispatched_at = clock()
            day = dt.datetime.fromtimestamp(dispatched_at, tz=dt.timezone.utc).date()
            if data.spend_on_day("distill", day=day) + unknown_allowance_usd > cap_usd_per_day + 1e-9:
                report["skipped_cap"] += 1
                continue
            call_id = uuid.uuid4().hex
            _append_jsonl(data.root / "distill_attempts.jsonl", {**identity, "phase": "dispatch", "call_id": call_id, "at": dispatched_at})
            data.record_spend("distill", unknown_allowance_usd, **identity, call_id=call_id, at=dispatched_at, phase="allowance", cost_known=False)
            cost = None
            try:
                text, cost = model_fn(DISTILL_SYSTEM, prompt)
                known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0
                if known:
                    # Append-only settlement on the dispatch day; only this delta may be negative.
                    _append_jsonl(data.root / "ledger.jsonl", {"kind": "distill", "usd": float(cost) - unknown_allowance_usd,
                                  **identity, "at": dispatched_at, "call_id": call_id, "phase": "settlement", "cost_known": True})
                start, end = text.find("{"), text.rfind("}")
                parsed = json.loads(text[start:end + 1]) if start >= 0 and end > start else None
                if not isinstance(parsed, dict) or not isinstance(parsed.get("lessons"), list):
                    raise ValueError("distillation response must contain a lessons list")
                cached = redact_record({"text": text, "cost_usd": cost if known else None, **identity})
                if not isinstance(cached.get("text"), str) or cached.get("redaction_drop"):
                    raise ValueError("distillation response redaction failed")
                _write_private(response_path, json.dumps(cached, sort_keys=True).encode())
            except Exception as exc:
                report["errors"] += 1
                _append_jsonl(data.root / "distill_attempts.jsonl", {**identity, "phase": "error", "call_id": call_id,
                              "at": clock(), "error": type(exc).__name__, "dispatched": not isinstance(exc, SubcallRefusedError)})
                if isinstance(exc, SubcallRefusedError):
                    _append_jsonl(data.root / "ledger.jsonl", {"kind": "distill", "usd": -unknown_allowance_usd,
                                  **identity, "at": dispatched_at, "call_id": call_id, "phase": "refused"})
                continue
        lessons, retire = _parse_response(str(cached.get("text") or ""))
        revised: list[str] = []
        # Lessons this revision does not mention are kept. Explicit retirements run first, so a
        # retired cue can be learned again below; operator selections are never retired.
        for rid in dict.fromkeys(retire):
            if rid in prior_ids and _retire_daily(backend, rid, revision=revision, digest=digest, at=now, report=report):
                revised.append(rid)
        active_now = backend.store.list_lessons(scope=data.scope, active_only=True)
        context = {k: str(v) for k, v in (payload.get("memory_context") or {}).items() if k in ("repository_key", "dependency_fingerprint")}
        extra_superseded: dict[str, list[str]] = {}
        carried: set[str] = set()
        cross: set[str] = set()
        n = 0
        for i, lesson in enumerate(lessons):
            if lesson.get("kind") == "task_fact":
                report["dropped_task_facts"] += 1
                continue
            cue, proc = str(lesson.get("cue") or "").strip(), str(lesson.get("procedure") or "").strip()
            cited = list(dict.fromkeys(str(e).strip().strip("<>") for e in lesson.get("evidence") or ()))
            cited = [e for e in cited if e in events]
            if not cue or not proc:
                continue
            grounding = lesson_grounding(cited, events)
            supersedes = [x for x in dict.fromkeys(str(x) for x in lesson.get("supersedes") or ()) if x in prior_ids]
            target = _daily_target(cue, sid, supersedes, active_now, backend._latest_revision)
            meta: dict[str, str] = {**context, **grounding, "session_id": sid, "capture_revision": revision, "content_hash": digest}
            cid = "dcand:" + sha256_text(f"{sid}:{cap['revision']}:{digest}:{i}:{cue}")[:20]
            if target is not None:
                target_meta = target.applicability_dict()
                meta.update(updated_by_session=sid, updated_by_revision=revision)
                if _owned_by(target, sid):
                    # A re-emitted or superseding lesson keeps the grounding of the lesson it replaces
                    # while that lesson's evidence is still in this capture.
                    if (grounding["daily_status"] != "active" and target_meta.get("daily_status") == "active"
                            and _evidence_present(target, events)):
                        meta.update({k: target_meta[k] for k in ("daily_status", "grounding", "minimum_scope") if k in target_meta})
                        carried.add(cid)
                elif grounding["daily_status"] == "active" and not target_meta.get("operator_selected"):
                    # Another session's grounded lesson with this cue: the lesson keeps its owner's
                    # provenance (and grounding, when it had one); the new procedure is recorded as an update.
                    owner = _owner(target)
                    meta.update({k: target_meta[k] for k in ("session_id", "capture_revision", "content_hash") if k in target_meta})
                    if owner and "session_id" not in target_meta:
                        meta["session_id"] = owner
                    if target_meta.get("daily_status") == "active":
                        meta.update({k: target_meta[k] for k in ("daily_status", "grounding", "minimum_scope") if k in target_meta})
                    meta["updated_grounding"] = grounding["grounding"]
                    if _cue_key(target.procedure) != _cue_key(proc):
                        meta["contradiction"] = target.envelope.id
                    cross.add(cid)
            grounded = meta.get("daily_status") == "active"
            pointers = [(e, events[e]["kind"], EvidenceClass.T1 if events[e]["kind"] == "note" else EvidenceClass.T0) for e in cited]
            if not pointers:
                pid = f"capture:{sid}:{cap['revision']}:{digest[:12]}"
                pointers = [(pid, "capture", EvidenceClass.T1)]
            cand = LessonCandidate(
                candidate_id=cid,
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
                related_lesson_ids=(target.envelope.id,) if target is not None else (),
                applicability=meta,
                channels=EvidenceChannels(),  # §2.3: nothing at creation; application only from observed use
            )
            cand = screen_daily_candidate(cand)
            backend.write_candidate(cand, pointers=pointers)
            extra_superseded[cid] = [x for x in supersedes if target is None or x != target.envelope.id
                                     and backend._latest_revision(x) != target.envelope.id]
            n += 1
        report["distilled"] += 1
        report["candidates"] += n
        summary = backend.consolidate(record_time=now, proposal_fn=propose)
        for field in totals:
            totals[field] += getattr(summary, field)
        applied = {r.get("candidate_id") for r in summary.results if r.get("applied") and r.get("op") in ("add", "update")}
        report["carried_grounding"] += len(carried & applied)
        report["cross_session_updates"] += len(cross & applied)
        # A lesson that replaces several prior lessons retires the others once it is stored.
        for cid, ids in extra_superseded.items():
            for rid in ids if cid in applied else ():
                if _retire_daily(backend, rid, revision=revision, digest=digest, at=now + .01, report=report):
                    revised.append(rid)
        kept = 0
        for old in prior:
            head_id = backend._latest_revision(old.envelope.id)
            head = backend.store.get_lesson(head_id) if head_id else None
            if head is not None and head.applicability_dict().get("capture_revision") != revision:
                kept += 1
            elif old.envelope.id not in revised:
                revised.append(old.envelope.id)
        report["kept"] += kept
        _append_jsonl(data.root / "distilled.jsonl", {**identity, "at": clock(), "lessons": n, "kept": kept,
                      "cost_usd": cached.get("cost_usd"), "status": "done", "supersedes": revised})
    summary = backend.consolidate(record_time=now + .02, proposal_fn=propose)
    report["consolidation"] = {field: totals[field] + getattr(summary, field) for field in totals}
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
    other_branch: str = "caveat",
    dependency_discount: float = 0.5,
    include_personal: bool = False,
    personal_max_chars: int = 800,
    personal_top_k: int = 2,
) -> tuple[str, list[MemoryItem]]:
    """Applicable repository memory, with optional separately bounded personal memory.

    Returns only actually rendered items. Personal injection is opt-in until the
    sidecar uses record_daily_memory_event to route exposures to their own store.
    This read path never creates storage or writes stream state.
    """
    from .repo_memory import render_memory_levels, retrieve_daily_memory

    repository, personal = retrieve_daily_memory(data, query, as_of_time=as_of_time, top_k=top_k,
                            other_branch=other_branch, dependency_discount=dependency_discount,
                            include_personal=include_personal, personal_top_k=personal_top_k, extra=extra)
    return render_memory_levels(repository, personal, max_chars=max_chars,
                                personal_max_chars=personal_max_chars, personal_top_k=personal_top_k)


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
    """Install owned additions, never a secret-bearing full-config backup."""
    from .daily_install import install as install_owned
    return install_owned(repo, plugin_dir=plugin_dir, evoh_cmd=evoh_cmd, data_root=data_root)


def uninstall(repo: Path, *, plugin_dir: Path, data_root: Path | None = None) -> dict[str, Any]:
    """Remove only owned, unchanged additions; retain and report user edits."""
    from .daily_install import uninstall as uninstall_owned
    return uninstall_owned(repo, plugin_dir=plugin_dir, data_root=data_root)


def set_capture(repo: Path, enabled: bool) -> Path:
    return set_config_value(repo, "daily", "capture", enabled)


def reset(repo: Path, *, data_root: Path | None = None, export: Path | None = None) -> dict[str, Any]:
    """Delete this repository's captures, store, splits, ledgers and cards (optionally export first).

    Also deletes the legacy path-keyed copies and migration-conflict snapshots named in this
    repository's migration receipts (exported first, to sibling archives, when ``export`` is
    given), removes those receipts, and reports every deleted directory.
    """
    from types import SimpleNamespace

    from .repo_memory import finish_reset, reset_plan

    data = RepoData(repo, data_root)
    plan = reset_plan(data)
    extra = plan["directories"]
    if not data.root.exists() and not extra:
        return {"deleted": False, "reason": "no data"}
    exported = None
    exported_extra: list[str] = []
    if export is not None:
        export = Path(export)
        export.parent.mkdir(parents=True, exist_ok=True)
        from .daily_safety import secure_export
        if data.root.exists():
            exported = secure_export(data.root, export, arcname=data.key)
        for entry in extra:
            exported_extra.append(secure_export(entry["path"], export.with_name(f"{export.name}.{entry['label']}.tar.gz"),
                                                arcname=entry["label"]))
    backup = data.root / "install_backup.json"
    from .daily_install import install_record_path, retain_install_receipts
    # Ownership is retained for every directory before anything is deleted.
    receipts = retain_install_receipts(data) if data.root.exists() else {"legacy_backup": None,
        "records_root": str(install_record_path(data.repo_root, data.data_root).parent.parent)}
    keep = receipts["legacy_backup"]
    extra_keep = [retain_install_receipts(SimpleNamespace(root=entry["path"], repo_root=data.repo_root,
                                                          data_root=data.data_root))["legacy_backup"] for entry in extra]
    if data.root.exists():
        shutil.rmtree(data.root)
        if keep is not None:  # legacy compatibility marker only; scoped receipts are outside shared memory
            _write_private(backup, keep)
    kept_tokens = []
    for entry, marker in zip(extra, extra_keep):
        shutil.rmtree(entry["path"])
        if marker is not None:
            _write_private(entry["path"] / "install_backup.json", marker)
            if entry["token"]:
                kept_tokens.append(entry["token"])  # its receipt stays, so the marker is not migrated again
    removed_receipts = finish_reset(data, plan, kept_tokens)
    return {"deleted": True, "data_dir": str(data.root), "exported": exported,
            "kept_install_backup": keep is not None or install_record_path(repo, data.data_root).is_file(),
            "installation_receipts_kept": receipts["records_root"],
            "deleted_legacy_copies": [str(e["path"]) for e in extra if not e["label"].startswith("conflict-")],
            "deleted_conflict_snapshots": [str(e["path"]) for e in extra if e["label"].startswith("conflict-")],
            "deleted_migration_receipts": removed_receipts,
            "exported_extra": exported_extra,
            "reset_scope": "shared_repository_memory_all_clones_and_worktrees"}


def status(repo: Path, *, data_root: Path | None = None, session_id: str | None = None,
           migrate: bool = True) -> dict[str, Any]:
    cfg = load_repo_config(Path(repo))
    data = RepoData(cfg.repo_root, data_root, migrate=migrate)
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
        statuses = [l.applicability_dict().get("daily_status") for l in data.backend.store.list_lessons(scope=data.scope)]
        out["memory_active_lessons"] = sum(1 for s in statuses if s == "active")
        # Lessons without a status (pre-A1) are pending until an operator selects them.
        out["memory_pending_lessons"] = len(statuses) - out["memory_active_lessons"]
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
        f"- evoh-side cost: ${data.spend_for_session(session_id, include_distill=True):.4f}",
    ]
    if sess.get("omissions"):
        lines.append(f"- omitted (fail-visible): {'; '.join(sess['omissions'][:5])}")
    return "\n".join(lines)
