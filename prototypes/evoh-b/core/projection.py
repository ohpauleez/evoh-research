"""Stable-event-ID trace projection and `[ACTION]`/`[OBSERVATION]`/`[ERROR]` renderer (§9.1, Stage 0C).

Extends `work/support/session_text.py` by assigning deterministic, content-addressed stable
event IDs to every assistant text, tool call, observation, and error event in an OpenCode
CLI JSONL stream, enabling resolvable pointers in `ContrastReport` and `LessonRevision`.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence


_REDACTED_RE = re.compile(r"\[redacted:text:[^\]]+\]")


@dataclass(frozen=True)
class TraceEvent:
    """One projected event with a deterministic stable ID."""

    event_id: str
    sequence: int
    kind: str  # "ACTION" | "OBSERVATION" | "ERROR" | "ASSISTANT"
    role: str
    tool: str | None
    message_id: str | None
    call_id: str | None
    payload: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "sequence": self.sequence,
            "kind": self.kind,
            "role": self.role,
            "tool": self.tool,
            "message_id": self.message_id,
            "call_id": self.call_id,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TraceEvent":
        return cls(
            event_id=str(data["event_id"]),
            sequence=int(data["sequence"]),
            kind=str(data["kind"]),
            role=str(data["role"]),
            tool=data.get("tool"),
            message_id=data.get("message_id"),
            call_id=data.get("call_id"),
            payload=dict(data.get("payload", {})),
        )


@dataclass(frozen=True)
class ProjectedTrace:
    """Lossless projected trace with stable event IDs and source digest."""

    format: str
    run_id: str
    source_sha256: str
    prompts: tuple[dict[str, Any], ...]
    events: tuple[TraceEvent, ...]
    coverage: str = (
        "all retained CLI assistant text, reasoning text surfaced by `--thinking` (REASONING events), "
        "tool invocations, observations, and errors; deterministic stable event IDs; provider-encrypted "
        "reasoning state that never reaches the CLI stream is excluded"
    )

    def reasoning_events(self) -> int:
        return sum(1 for e in self.events if e.kind == "REASONING")

    def event_ids(self) -> frozenset[str]:
        return frozenset(e.event_id for e in self.events)

    def get(self, event_id: str) -> TraceEvent | None:
        for ev in self.events:
            if ev.event_id == event_id:
                return ev
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "run_id": self.run_id,
            "source_sha256": self.source_sha256,
            "prompts": list(self.prompts),
            "events": [e.to_dict() for e in self.events],
            "coverage": self.coverage,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ProjectedTrace":
        if data.get("format") != "evoh-trace-v1":
            raise ValueError(f"unsupported projected trace format: {data.get('format')!r}")
        return cls(
            format=str(data["format"]),
            run_id=str(data["run_id"]),
            source_sha256=str(data["source_sha256"]),
            prompts=tuple(dict(p) for p in data.get("prompts", ())),
            events=tuple(TraceEvent.from_dict(e) for e in data.get("events", ())),
            coverage=str(data.get("coverage", "")),
        )


def _make_event_id(run_id: str, sequence: int, kind: str, body: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        {"run_id": run_id, "sequence": sequence, "kind": kind, "body": body},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:10]
    return f"ev:{run_id}:{sequence:04d}:{digest}"


def project_cli_stream(
    raw_bytes: bytes,
    *,
    run_id: str,
    prompts: Sequence[Mapping[str, Any]] = (),
) -> ProjectedTrace:
    """Project an OpenCode v2 CLI `--format json` JSONL byte stream with stable event IDs."""
    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    events: list[TraceEvent] = []
    raw_event_count = 0
    has_assistant = False

    def append_ev(
        kind: str,
        role: str,
        payload: Mapping[str, Any],
        *,
        tool: str | None = None,
        message_id: str | None = None,
        call_id: str | None = None,
    ) -> None:
        seq = len(events) + 1
        eid = _make_event_id(run_id, seq, kind, payload)
        events.append(
            TraceEvent(
                event_id=eid,
                sequence=seq,
                kind=kind,
                role=role,
                tool=tool,
                message_id=message_id,
                call_id=call_id,
                payload=dict(payload),
            )
        )

    for line in raw_bytes.decode("utf-8").splitlines():
        if not line.strip():
            continue
        parsed = json.loads(line)
        if not isinstance(parsed, dict) or "type" not in parsed:
            raise ValueError("not a native OpenCode CLI event stream")
        raw_event_count += 1
        etype = parsed["type"]
        part = parsed.get("part") if isinstance(parsed.get("part"), dict) else {}

        if etype == "text" and isinstance(part.get("text"), str) and part.get("type") != "reasoning":
            text = part["text"]
            if _REDACTED_RE.fullmatch(text.strip()):
                raise ValueError("sanitized export marker is not eligible session text")
            has_assistant = True
            append_ev(
                "ASSISTANT",
                "assistant",
                {"text": text},
                message_id=part.get("messageID"),
            )
        elif (etype == "reasoning" or part.get("type") == "reasoning") and isinstance(part.get("text"), str):
            # `opencode run --thinking` surfaces reasoning parts; Harness2 renders them as [THINKING].
            text = part["text"]
            if text.strip() and not _REDACTED_RE.fullmatch(text.strip()):
                append_ev(
                    "REASONING",
                    "assistant",
                    {"text": text},
                    message_id=part.get("messageID"),
                )
        elif etype == "tool_use":
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            tool_name = str(part.get("tool") or "unknown")
            call_id = part.get("callID") or part.get("id")
            msg_id = part.get("messageID")
            append_ev(
                "ACTION",
                "tool_call",
                {"tool": tool_name, "input": state.get("input")},
                tool=tool_name,
                message_id=msg_id,
                call_id=call_id,
            )
            status = str(state.get("status") or "completed")
            if status == "error":
                append_ev(
                    "ERROR",
                    "tool_error",
                    {"tool": tool_name, "error": state.get("error") or state.get("output") or ""},
                    tool=tool_name,
                    message_id=msg_id,
                    call_id=call_id,
                )
            else:
                append_ev(
                    "OBSERVATION",
                    "tool_result",
                    {"tool": tool_name, "status": status, "output": state.get("output") or ""},
                    tool=tool_name,
                    message_id=msg_id,
                    call_id=call_id,
                )
        elif etype == "error":
            append_ev(
                "ERROR",
                "system",
                {"error": parsed.get("error") or part.get("error") or str(parsed)},
            )

    if raw_event_count == 0 or not has_assistant:
        raise ValueError("CLI stream contains no eligible assistant text")

    return ProjectedTrace(
        format="evoh-trace-v1",
        run_id=run_id,
        source_sha256=source_sha256,
        prompts=tuple(dict(p) for p in prompts),
        events=tuple(events),
    )


def project_cli_file(
    path: Path,
    *,
    run_id: str,
    prompts: Sequence[Mapping[str, Any]] = (),
) -> ProjectedTrace:
    return project_cli_stream(Path(path).read_bytes(), run_id=run_id, prompts=prompts)


def _truncate(text: str, limit: int) -> str:
    """Clip one field with Harness2's explicit renderer-truncation marker (`opencode.py::_clip`)."""
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + f"…(+{len(text) - limit} chars — render truncation)"


def render_trajectory(
    trace: ProjectedTrace,
    *,
    obs_trunc: int = 2000,
    args_trunc: int = 400,
    max_chars: int = 120_000,
) -> str:
    """Render a `ProjectedTrace` into Harness2's `[ACTION]`/`[OBSERVATION]`/`[ERROR]` grammar with stable IDs."""
    lines: list[str] = [f"# Trajectory `{trace.run_id}` (source={trace.source_sha256[:12]})"]
    for ev in trace.events:
        if ev.kind == "ASSISTANT":
            body = str(ev.payload.get("text", "")).strip()
            lines.append(f"[{ev.event_id}] [ASSISTANT]\n{body}")
        elif ev.kind == "REASONING":
            body = _truncate(str(ev.payload.get("text", "")).strip(), obs_trunc)
            lines.append(f"[{ev.event_id}] [THINKING]\n{body}")
        elif ev.kind == "ACTION":
            args = _truncate(json.dumps(ev.payload.get("input"), ensure_ascii=False, sort_keys=True), args_trunc)
            lines.append(f"[{ev.event_id}] [ACTION] {ev.tool} {args}")
        elif ev.kind == "OBSERVATION":
            out = _truncate(str(ev.payload.get("output", "")), obs_trunc)
            lines.append(f"[{ev.event_id}] [OBSERVATION] {ev.tool}\n{out}")
        elif ev.kind == "ERROR":
            err = _truncate(str(ev.payload.get("error", "")), obs_trunc)
            lines.append(f"[{ev.event_id}] [ERROR] {ev.tool or 'system'}\n{err}")
    rendered = "\n\n".join(lines)
    if max_chars > 0 and len(rendered) > max_chars:
        rendered = rendered[: max(0, max_chars - 32)] + "\n\n[trajectory truncated]"
    return rendered
