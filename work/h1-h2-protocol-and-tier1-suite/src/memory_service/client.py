"""Subprocess launcher (absolute PYTHONPATH bootstrap) & HTTP client for the 8-op Memory-Service sidecar."""
from __future__ import annotations

import atexit
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from memory_service.schemas import (
    AdaptationPausedError,
    ComputeBudget,
    ConsolidateReceipt,
    CostLedger,
    EpisodeRecord,
    MemoryMode,
    ModeReceipt,
    QueryRequest,
    QueryResponse,
    ResetReceipt,
    ResetScope,
    RestoreReceipt,
    SnapshotIntegrityError,
    SnapshotManifest,
    SplitIsolationError,
    WriteReceipt,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
ITEM2B_SRC = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite" / "src"
ITEM2A_SRC = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build" / "src"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
VENV_PYTHON = FEAS_TOOLING / ".venv" / "bin" / "python"


class SidecarHTTPError(RuntimeError):
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self.body = body
        super().__init__(f"Sidecar HTTP {status}: {body}")


class SidecarClient:
    """Thin stdlib HTTP client for all 8 Memory-Service operations."""

    def __init__(self, base_url: str, *, admin_token: str, query_token: str, timeout_s: float = 180.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_token = admin_token
        self.query_token = query_token
        self.timeout_s = float(timeout_s)

    def raw_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        token: str | None = None,
        timeout_s: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        use_tok = token if token is not None else self.admin_token
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url=f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {use_tok}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s or self.timeout_s) as resp:
                return int(resp.status), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            try:
                body = json.loads(err.read().decode("utf-8"))
            except Exception:
                body = {"detail": str(err)}
            return int(err.code), body

    def _call(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, use_query_token: bool = False
    ) -> dict[str, Any]:
        tok = self.query_token if use_query_token else self.admin_token
        status, body = self.raw_request(method, path, payload, token=tok)
        if status == 200:
            return body
        err_kind = body.get("error", "")
        if status == 409 or err_kind == "adaptation_paused":
            raise AdaptationPausedError(body.get("detail", str(body)))
        if status == 403 and err_kind == "split_isolation_violation":
            raise SplitIsolationError(body.get("detail", str(body)))
        if status == 400 and err_kind == "snapshot_integrity_error":
            raise SnapshotIntegrityError(body.get("detail", str(body)))
        raise SidecarHTTPError(status, body)

    def health(self, *, use_query_token: bool = True) -> dict[str, Any]:
        return self._call("GET", "/health", use_query_token=use_query_token)

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        return WriteReceipt(**self._call("POST", "/write", episode.model_dump(mode="json")))

    def consolidate(self, budget: ComputeBudget | None = None) -> ConsolidateReceipt:
        b = budget or ComputeBudget()
        return ConsolidateReceipt(**self._call("POST", "/consolidate", b.model_dump(mode="json")))

    def query(self, req: QueryRequest, *, use_query_token: bool = True) -> QueryResponse:
        return QueryResponse(**self._call("POST", "/query", req.model_dump(mode="json"), use_query_token=use_query_token))

    def set_mode(self, mode: MemoryMode) -> ModeReceipt:
        return ModeReceipt(**self._call("POST", "/set_mode", {"mode": mode}))

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        return ResetReceipt(**self._call("POST", "/reset", {"scope": scope}))

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        return SnapshotManifest(**self._call("POST", "/snapshot", {"tag": tag, "out_dir": str(out_dir)}))

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        return RestoreReceipt(
            **self._call("POST", "/restore", {"manifest_path": str(manifest_path), "expected_sha256": expected_sha256})
        )

    def cost_telemetry(self) -> CostLedger:
        return CostLedger(**self._call("GET", "/cost_telemetry"))

    def shutdown(self) -> dict[str, Any]:
        return self._call("POST", "/shutdown", {})


class SidecarManager:
    """Spawns & manages an isolated Memory-Service HTTP sidecar subprocess using absolute PYTHONPATH."""

    def __init__(
        self,
        backend: str,
        *,
        backend_kwargs: dict[str, Any] | None = None,
        startup_timeout_s: float = 120.0,
        cwd: str | Path | None = None,
        offline: bool = True,
    ) -> None:
        self.backend = backend
        self.backend_kwargs = dict(backend_kwargs or {})
        self.startup_timeout_s = float(startup_timeout_s)
        self.cwd = str(cwd) if cwd is not None else str(REPO_ROOT)
        self.offline = offline

        self.admin_token = secrets.token_hex(24)
        self.query_token = secrets.token_hex(24)
        self._proc: subprocess.Popen[str] | None = None
        self._port_dir: Path | None = None
        self._port: int | None = None
        self._client: SidecarClient | None = None
        self._stderr_path: Path | None = None

    @property
    def base_url(self) -> str:
        assert self._port is not None
        return f"http://127.0.0.1:{self._port}"

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def client(self) -> SidecarClient:
        assert self._client is not None, "SidecarManager not started"
        return self._client

    def start(self) -> SidecarClient:
        if self._proc is not None and self._proc.poll() is None:
            assert self._client is not None
            return self._client

        tmp_root = FEAS_TOOLING / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        self._port_dir = Path(tempfile.mkdtemp(prefix=f"sidecar_{self.backend}_", dir=str(tmp_root)))
        port_file = self._port_dir / "port.json"
        self._stderr_path = self._port_dir / "stderr.log"

        env = os.environ.copy()
        abs_pypath = f"{ITEM2B_SRC.resolve()}:{ITEM2A_SRC.resolve()}"
        env["PYTHONPATH"] = abs_pypath
        env["HF_HOME"] = str((FEAS_TOOLING / "hf_cache").resolve())
        env["TMPDIR"] = str(tmp_root.resolve())
        env["EVOH_SIDECAR_ADMIN_TOKEN"] = self.admin_token
        env["EVOH_SIDECAR_QUERY_TOKEN"] = self.query_token
        if self.offline:
            env["HF_HUB_OFFLINE"] = "1"

        py_exe = os.path.abspath(str(VENV_PYTHON)) if VENV_PYTHON.exists() else sys.executable
        cmd = [
            py_exe,
            "-m",
            "memory_service.server",
            "--backend",
            self.backend,
            "--port",
            "0",
            "--port-file",
            str(port_file),
            "--backend-kwargs-json",
            json.dumps(self.backend_kwargs),
        ]
        stderr_fh = self._stderr_path.open("w", encoding="utf-8")
        self._proc = subprocess.Popen(
            cmd,
            cwd=self.cwd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=stderr_fh,
            text=True,
        )
        atexit.register(self.stop)

        t0 = time.perf_counter()
        while time.perf_counter() - t0 < self.startup_timeout_s:
            if self._proc.poll() is not None:
                err_txt = self._stderr_path.read_text(encoding="utf-8", errors="ignore")[-2000:]
                raise RuntimeError(
                    f"Sidecar ({self.backend}) exited early with rc={self._proc.returncode}:\n{err_txt}"
                )
            if port_file.exists():
                info = json.loads(port_file.read_text(encoding="utf-8"))
                self._port = int(info["port"])
                self._client = SidecarClient(
                    self.base_url, admin_token=self.admin_token, query_token=self.query_token
                )
                try:
                    h = self._client.health(use_query_token=True)
                    if h.get("status") == "ok":
                        stderr_fh.close()
                        return self._client
                except Exception:
                    pass
            time.sleep(0.1)

        stderr_fh.close()
        self.stop()
        raise TimeoutError(f"Timed out waiting {self.startup_timeout_s}s for sidecar {self.backend}")

    def stop(self, timeout_s: float = 15.0) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            if self._client is not None:
                try:
                    self._client.shutdown()
                except Exception:
                    pass
            try:
                self._proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5.0)
        self._proc = None
        self._client = None
        self._port = None
        if self._port_dir is not None and self._port_dir.exists():
            import shutil

            shutil.rmtree(self._port_dir, ignore_errors=True)
            self._port_dir = None

    def __enter__(self) -> SidecarClient:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()
