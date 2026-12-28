"""Dual-token role-separated, RLock-serialized localhost HTTP sidecar for the 8-op Memory Service."""
from __future__ import annotations

import argparse
import gc
import hmac
import json
import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from memory_service.backends import create_backend
from memory_service.base import MemoryBackend
from memory_service.schemas import (
    AdaptationPausedError,
    ComputeBudget,
    EpisodeRecord,
    ModeRequest,
    QueryRequest,
    ResetRequest,
    RestoreRequest,
    SnapshotIntegrityError,
    SnapshotRequest,
    SplitIsolationError,
)


class MemorySidecarServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        backend: MemoryBackend,
        *,
        admin_token: str,
        query_token: str,
    ) -> None:
        self.backend = backend
        self.admin_token = admin_token
        self.query_token = query_token
        self.op_lock = threading.RLock()
        self._shutdown_requested = False
        super().__init__(server_address, MemorySidecarHandler)


class MemorySidecarHandler(BaseHTTPRequestHandler):
    server: MemorySidecarServer

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet structured stderr logging; never log Authorization headers or tokens!
        pass

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _check_auth(self, *, allow_query_token: bool) -> bool:
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Bearer "):
            self._send_json(401, {"error": "unauthorized", "detail": "Missing Bearer token"})
            return False
        token = hdr[len("Bearer ") :]
        if hmac.compare_digest(token, self.server.admin_token):
            return True
        if allow_query_token and hmac.compare_digest(token, self.server.query_token):
            return True
        if hmac.compare_digest(token, self.server.query_token):
            self._send_json(
                403,
                {"error": "forbidden_role", "detail": "Read-only query_token cannot invoke admin/mutation routes"},
            )
            return False
        self._send_json(401, {"error": "unauthorized", "detail": "Invalid Bearer token"})
        return False

    def _read_body_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            if not self._check_auth(allow_query_token=True):
                return
            with self.server.op_lock:
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "backend": self.server.backend.backend_name,
                        "mode": self.server.backend.mode,
                        "pid": os.getpid(),
                    },
                )
            return

        if self.path == "/cost_telemetry":
            if not self._check_auth(allow_query_token=False):
                return
            with self.server.op_lock:
                ledger = self.server.backend.cost_telemetry()
            self._send_json(200, ledger.model_dump(mode="json"))
            return

        self._send_json(404, {"error": "not_found", "path": self.path})

    def do_POST(self) -> None:  # noqa: N802
        is_query = self.path == "/query"
        if not self._check_auth(allow_query_token=is_query):
            return

        try:
            body = self._read_body_json()
        except Exception as exc:
            self._send_json(400, {"error": "invalid_json", "detail": str(exc)})
            return

        try:
            with self.server.op_lock:
                if self.path == "/query":
                    req = QueryRequest(**body)
                    resp = self.server.backend.query(req)
                    self._send_json(200, resp.model_dump(mode="json"))
                    return
                if self.path == "/write":
                    ep = EpisodeRecord(**body)
                    rec = self.server.backend.write(ep)
                    self._send_json(200, rec.model_dump(mode="json"))
                    return
                if self.path == "/consolidate":
                    budget = ComputeBudget(**body)
                    rec = self.server.backend.consolidate(budget)
                    self._send_json(200, rec.model_dump(mode="json"))
                    return
                if self.path == "/set_mode":
                    mreq = ModeRequest(**body)
                    rec = self.server.backend.set_mode(mreq.mode)
                    self._send_json(200, rec.model_dump(mode="json"))
                    return
                if self.path == "/reset":
                    rreq = ResetRequest(**body)
                    rec = self.server.backend.reset(rreq.scope)
                    self._send_json(200, rec.model_dump(mode="json"))
                    return
                if self.path == "/snapshot":
                    sreq = SnapshotRequest(**body)
                    man = self.server.backend.snapshot(sreq.tag, sreq.out_dir)
                    self._send_json(200, man.model_dump(mode="json"))
                    return
                if self.path == "/restore":
                    rreq = RestoreRequest(**body)
                    rec = self.server.backend.restore(rreq.manifest_path, rreq.expected_sha256)
                    self._send_json(200, rec.model_dump(mode="json"))
                    return
                if self.path == "/shutdown":
                    self.server._shutdown_requested = True
                    self.server.backend.shutdown()
                    gc.collect()
                    try:
                        import torch

                        if torch.cuda.is_available():
                            torch.cuda.empty_cache()
                    except Exception:
                        pass
                    self._send_json(200, {"status": "shutting_down", "pid": os.getpid()})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                self._send_json(404, {"error": "not_found", "path": self.path})
        except AdaptationPausedError as exc:
            self._send_json(409, {"error": "adaptation_paused", "detail": str(exc)})
        except SplitIsolationError as exc:
            self._send_json(403, {"error": "split_isolation_violation", "detail": str(exc)})
        except SnapshotIntegrityError as exc:
            self._send_json(400, {"error": "snapshot_integrity_error", "detail": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"error": "bad_request", "detail": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": "internal_error", "detail": f"{type(exc).__name__}: {exc}"})


def main() -> None:
    parser = argparse.ArgumentParser(description="H1+H2 8-operation Memory-Service HTTP sidecar")
    parser.add_argument("--backend", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--port-file", type=Path, required=True)
    parser.add_argument("--backend-kwargs-json", default="{}")
    args = parser.parse_args()

    admin_token = os.environ.get("EVOH_SIDECAR_ADMIN_TOKEN", "")
    query_token = os.environ.get("EVOH_SIDECAR_QUERY_TOKEN", "")
    if not admin_token or not query_token:
        raise SystemExit("EVOH_SIDECAR_ADMIN_TOKEN and EVOH_SIDECAR_QUERY_TOKEN env vars are required")

    kwargs = json.loads(args.backend_kwargs_json)
    backend = create_backend(args.backend, **kwargs)
    srv = MemorySidecarServer(
        ("127.0.0.1", args.port),
        backend,
        admin_token=admin_token,
        query_token=query_token,
    )
    bound_port = int(srv.server_address[1])

    def _sig_handler(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    args.port_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_pf = args.port_file.with_suffix(".tmp")
    tmp_pf.write_text(json.dumps({"port": bound_port, "pid": os.getpid(), "backend": args.backend}), encoding="utf-8")
    tmp_pf.replace(args.port_file)

    try:
        srv.serve_forever(poll_interval=0.1)
    finally:
        with srv.op_lock:
            backend.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
