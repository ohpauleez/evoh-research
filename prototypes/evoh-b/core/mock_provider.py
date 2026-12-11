"""A local OpenAI-compatible chat-completions endpoint for zero-spend OpenCode qualification.

It records every request body independently of the evoh plugin, so it can observe sessions that run
with no plugin at all (property P6 compares exactly that). Responses come from a responder function:
`ScriptedResponder` replays a fixed sequence of agent-loop steps (text or one tool call) and answers
auxiliary requests (titles, compaction, generate) with plain text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .gateway import make_openai_chat_replay_body, make_openai_sse_replay_body, make_openai_sse_tool_call_body

MODEL_ID = "mock-model"
PROVIDER_ID = "evoh-mock"

Responder = Callable[[Mapping[str, Any]], tuple[str, str]]  # body -> (kind, payload): ("text", s) | ("tool", json)


@dataclass
class Step:
    kind: str  # "text" | "tool"
    text: str = ""
    tool: str = ""
    args: Mapping[str, Any] = field(default_factory=dict)


class ScriptedResponder:
    """Agent-loop requests (those offering tools) consume `steps`; everything else gets `aux_text`."""

    def __init__(self, steps: Sequence[Step], *, aux_text: str = "OK", final_text: str = "Done.") -> None:
        self.steps = list(steps)
        self.aux_text = aux_text
        self.final_text = final_text
        self._lock = threading.Lock()

    def __call__(self, body: Mapping[str, Any]) -> Step:
        if not body.get("tools"):
            return Step("text", self.aux_text)
        with self._lock:
            return self.steps.pop(0) if self.steps else Step("text", self.final_text)


class MockProvider:
    def __init__(self, responder: Callable[[Mapping[str, Any]], Step]) -> None:
        self.responder = responder
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._calls = 0  # deterministic tool-call ids, so runs with and without the plugin compare equal
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def start(self) -> "MockProvider":
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    body = {}
                step = outer.responder(body)
                with outer._lock:
                    outer._calls += 1
                    call_id = f"call_{outer._calls:06d}"
                    outer.requests.append({
                        "at": time.time(),
                        "path": self.path,
                        "session": self.headers.get("x-opencode-session-id") or "",
                        "body": body,
                        "step": step.kind,
                    })
                if body.get("stream"):
                    payload = (
                        make_openai_sse_tool_call_body(step.tool, step.args, call_id=call_id, model=MODEL_ID)
                        if step.kind == "tool"
                        else make_openai_sse_replay_body(step.text, model=MODEL_ID)
                    )
                    ctype = "text/event-stream"
                else:
                    payload = make_openai_chat_replay_body(step.text or "OK", model=MODEL_ID)
                    ctype = "application/json"
                data = payload.encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> "MockProvider":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def agent_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [r for r in self.requests if r["body"].get("tools")]

    def provider_config(self, *, variants: Sequence[str] = ("high", "medium")) -> dict[str, Any]:
        """`providers` config entry pointing OpenCode at this endpoint."""
        return {
            PROVIDER_ID: {
                "name": "EvoH Mock",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": self.base_url, "apiKey": "evoh-mock-key"},
                "models": {
                    MODEL_ID: {
                        "modelID": MODEL_ID,
                        "name": "EvoH Mock Model",
                        "limit": {"context": 200_000, "output": 8_192},
                        "variants": [{"id": v, "body": {"evoh_variant": v}} for v in variants],
                    }
                },
            }
        }


def system_text(body: Mapping[str, Any]) -> str:
    """All system/developer text of a chat-completions body."""
    out: list[str] = []
    for m in body.get("messages") or ():
        if m.get("role") in ("system", "developer"):
            c = m.get("content")
            out.append(c if isinstance(c, str) else json.dumps(c))
    return "\n".join(out)


def tool_names(body: Mapping[str, Any]) -> list[str]:
    return sorted(str((t.get("function") or {}).get("name") or t.get("name") or "") for t in body.get("tools") or ())
