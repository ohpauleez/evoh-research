"""Stateful GPUCoordinator managing warm local Qwen/Qwen3-4B worker subprocess,
4B+4B sequential VRAM swap (Metis-4B snapshot -> shutdown -> exec -> respawn -> restore),
cumulative CostLedger persistence, and aggregate process-tree RSS / MemAvailable safety guards."""
from __future__ import annotations

import atexit
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from memory_service.client import SidecarManager
from memory_service.schemas import CostLedger, MemoryMode, QueryRequest, QueryResponse

REPO_ROOT = Path(__file__).resolve().parents[4]
ITEM2B_SRC = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite" / "src"
ITEM2A_SRC = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build" / "src"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
VENV_PYTHON = FEAS_TOOLING / ".venv" / "bin" / "python"
WORKER_SCRIPT = ITEM2B_SRC / "harness" / "local_exec_worker.py"


def read_mem_available_gib() -> float:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return round(int(line.split()[1]) / (1024.0 * 1024.0), 3)
    except OSError:
        pass
    return 99.0


def read_pid_rss_mib(pid: int | None) -> float:
    if pid is None:
        return 0.0
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return 0.0


def assert_host_memory_safe(
    child_pids: list[int | None], min_avail_gib: float = 2.0
) -> dict[str, float]:
    parent_rss = read_pid_rss_mib(os.getpid())
    children_rss = sum(read_pid_rss_mib(p) for p in child_pids if p is not None)
    agg_rss = round(parent_rss + children_rss, 2)
    avail = read_mem_available_gib()
    if avail < min_avail_gib:
        raise MemoryError(
            f"Host MemAvailable ({avail:.3f} GiB) dropped below {min_avail_gib:.2f} GiB safety floor "
            f"(aggregate RSS={agg_rss:.1f} MiB)"
        )
    return {
        "parent_rss_mib": parent_rss,
        "children_rss_mib": round(children_rss, 2),
        "aggregate_rss_mib": agg_rss,
        "mem_available_gib": avail,
    }


class LocalExecWorkerHandle:
    """Manages a persistent warm Qwen/Qwen3-4B worker subprocess."""

    def __init__(self, model_id: str = "Qwen/Qwen3-4B", startup_timeout_s: float = 120.0) -> None:
        self.model_id = model_id
        self.startup_timeout_s = float(startup_timeout_s)
        self._proc: subprocess.Popen[str] | None = None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if (self._proc is not None and self._proc.poll() is None) else None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.is_running:
            return
        env = os.environ.copy()
        env["PYTHONPATH"] = f"{ITEM2B_SRC.resolve()}:{ITEM2A_SRC.resolve()}"
        env["HF_HOME"] = str((FEAS_TOOLING / "hf_cache").resolve())
        env["TMPDIR"] = str((FEAS_TOOLING / "tmp").resolve())
        env["HF_HUB_OFFLINE"] = "1"
        env["EVOH_LOCAL_EXEC_MODEL"] = self.model_id
        py_exe = os.path.abspath(str(VENV_PYTHON))
        self._proc = subprocess.Popen(
            [py_exe, os.path.abspath(str(WORKER_SCRIPT))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
        )
        atexit.register(self.stop)
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline()
        if not ready_line:
            rc = self._proc.poll()
            raise RuntimeError(f"local_exec_worker failed during startup (rc={rc})")
        obj = json.loads(ready_line)
        if not obj.get("ready"):
            raise RuntimeError(f"Unexpected worker ready payload: {obj}")

    def solve(self, req: dict[str, Any]) -> dict[str, Any]:
        self.start()
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        payload = {"cmd": "solve", **req}
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise RuntimeError(f"local_exec_worker exited unexpectedly during solve (rc={self._proc.poll()})")
        return json.loads(line)

    def stop(self, timeout_s: float = 15.0) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write(json.dumps({"cmd": "exit"}) + "\n")
                    self._proc.stdin.flush()
                self._proc.wait(timeout=timeout_s)
            except Exception:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5.0)
        self._proc = None


class GPUCoordinator:
    """Coordinates warm local 4B worker + Memory-Service sidecar without ever co-locating two 4B GPU models.

    For `metis_4b` paired with local `Qwen/Qwen3-4B`:
      1. Query `metis_4b` BEFORE swap (`pre_turn_inject`);
      2. Snapshot `metis_4b` state + export cumulative `CostLedger`;
      3. Shutdown `metis_4b` and confirm process exit + host RAM safety;
      4. Start/run `LocalExecWorkerHandle` passing the pre-turn memory payload (mid-episode `memory_query` disabled);
      5. Stop `LocalExecWorkerHandle` so 100% of VRAM is freed;
      6. Respawn `metis_4b`, restore verified SHA-256 snapshot, and restore `mode`!
    """

    HEAVY_GPU_BACKENDS = {"metis_4b"}

    def __init__(self, model_id: str = "Qwen/Qwen3-4B") -> None:
        self.worker = LocalExecWorkerHandle(model_id=model_id)
        self._swap_tmp = Path(tempfile.mkdtemp(prefix="evoh_gpu_swap_", dir=str(FEAS_TOOLING / "tmp")))
        self.cumulative_sidecar_gpu_s: float = 0.0
        self.cumulative_swap_wall_s: float = 0.0
        self.swap_count: int = 0

    def run_episode_with_sidecar(
        self,
        *,
        sidecar_mgr: SidecarManager,
        workspace_dir: Path,
        task_prompt: str,
        task_id: str,
        family: str,
        split: str,
        era: str = "v1",
        injection_policy: str = "hybrid",
        max_turns: int = 8,
        temperature: float = 0.0,
        seed: int = 42,
        restore_sidecar_after: bool = True,
        force_restart_test: bool = False,
    ) -> dict[str, Any]:
        is_heavy = sidecar_mgr.backend in self.HEAVY_GPU_BACKENDS
        mem_context = ""
        pre_prov_ids: list[str] = []
        pre_decisions: list[dict[str, Any]] = []
        swap_events: list[str] = []

        if is_heavy:
            # Ensure local 4B worker is stopped BEFORE querying/running heavy 4B sidecar
            if self.worker.is_running:
                self.worker.stop()
                swap_events.append("worker_stopped_before_metis")
            t_sw0 = time.perf_counter()
            client = sidecar_mgr.start()
            saved_mode: MemoryMode = client.health()["mode"]

            # Step 1: Pre-turn query while metis_4b is active (propagating exact era metadata!)
            qr: QueryResponse = client.query(
                QueryRequest(
                    query_text=task_prompt[:1500],
                    task_id=task_id,
                    family=family,
                    split=split,
                    max_tokens=384,
                    metadata={"era": era},
                )
            )
            if not qr.abstained:
                mem_context = qr.text_payload
                pre_prov_ids = list(qr.provenance_ids)

            # Step 2: Snapshot metis_4b + export complete pre-shutdown CostLedger!
            snap = client.snapshot(f"swap_{self.swap_count}_{task_id}", str(self._swap_tmp))
            ledger_before: CostLedger = client.cost_telemetry()
            self.cumulative_sidecar_gpu_s += ledger_before.local_gpu_s
            swap_events.append(f"metis_snapshotted:{snap.manifest_sha256[:12]}")

            # Step 3: Shutdown metis_4b cleanly (or simulate real SIGKILL forced crash if force_restart_test=True!)
            if force_restart_test and sidecar_mgr._proc is not None and sidecar_mgr._proc.poll() is None:
                sidecar_mgr._proc.kill()
                sidecar_mgr._proc.wait(timeout=5.0)
                sidecar_mgr.stop()
                swap_events.append("metis_sigkill_forced_crash")
            else:
                sidecar_mgr.stop()
                swap_events.append("metis_shutdown_for_exec")
            mem_mid = assert_host_memory_safe([self.worker.pid, sidecar_mgr.pid])

            # Step 4: Run local Qwen3-4B worker with pre-turn memory context (no live sidecar URL)
            solve_out = self.worker.solve(
                {
                    "workspace_dir": str(workspace_dir),
                    "task_prompt": task_prompt,
                    "memory_context": mem_context,
                    "sidecar_url": None,
                    "query_token": None,
                    "task_id": task_id,
                    "family": family,
                    "era": era,
                    "split": split,
                    "max_turns": max_turns,
                    "temperature": temperature,
                    "seed": seed,
                }
            )
            mem_during = assert_host_memory_safe([self.worker.pid, sidecar_mgr.pid])

            # Step 5 & 6: Unload Qwen3-4B -> respawn metis_4b -> restore verified snapshot + mode
            post_ledger: CostLedger | None = None
            forced_restore_recall_match: bool | None = None
            if restore_sidecar_after or force_restart_test:
                self.worker.stop()
                swap_events.append("worker_stopped_after_exec")
                client2 = sidecar_mgr.start()
                client2.restore(str(Path(snap.bundle_dir) / "manifest.json"), expected_sha256=snap.manifest_sha256)
                client2.set_mode(saved_mode)
                swap_events.append("metis_respawned_and_restored")
                if force_restart_test:
                    qr_after = client2.query(
                        QueryRequest(
                            query_text=task_prompt[:1500],
                            task_id=task_id,
                            family=family,
                            split=split,
                            max_tokens=384,
                            metadata={"era": era},
                        )
                    )
                    forced_restore_recall_match = qr_after.text_payload == qr.text_payload
                    swap_events.append(f"metis_sigkill_restore_recall_match:{forced_restore_recall_match}")
                post_ledger = client2.cost_telemetry()

            ep_swap_wall_s = round(time.perf_counter() - t_sw0, 3)
            self.swap_count += 1
            self.cumulative_swap_wall_s += ep_swap_wall_s

            # Merge pre-shutdown + post-respawn CostLedger so zero GPU/query telemetry is lost across swaps!
            merged_ledger = ledger_before.model_copy(deep=True)
            if post_ledger is not None:
                merged_ledger.writes += post_ledger.writes
                merged_ledger.consolidations += post_ledger.consolidations
                merged_ledger.queries += post_ledger.queries
                merged_ledger.local_gpu_s = round(merged_ledger.local_gpu_s + post_ledger.local_gpu_s, 4)
                merged_ledger.peak_vram_gib = max(merged_ledger.peak_vram_gib, post_ledger.peak_vram_gib)
                merged_ledger.peak_host_ram_mib = max(merged_ledger.peak_host_ram_mib, post_ledger.peak_host_ram_mib)
                merged_ledger.storage_bytes = max(merged_ledger.storage_bytes, post_ledger.storage_bytes)
                merged_ledger.query_input_tokens += post_ledger.query_input_tokens
                merged_ledger.query_output_tokens += post_ledger.query_output_tokens

            solve_out["pre_turn_memory_context"] = mem_context
            solve_out["retrieved_provenance_ids"] = list(
                dict.fromkeys(pre_prov_ids + solve_out.get("retrieved_provenance_ids", []))
            )
            solve_out["swap_events"] = swap_events
            solve_out["swap_wall_s"] = ep_swap_wall_s
            solve_out["forced_restore_recall_match"] = forced_restore_recall_match
            solve_out["merged_sidecar_cost_ledger"] = merged_ledger.model_dump(mode="json")
            solve_out["host_memory_check"] = {"pre_exec": mem_mid, "post_exec": mem_during}
            return solve_out

        # Non-heavy sidecar: keep local Qwen3-4B worker warm across episodes!
        client = sidecar_mgr.start()
        if injection_policy in ("pre_turn_inject", "hybrid"):
            qr = client.query(
                QueryRequest(
                    query_text=task_prompt[:1500],
                    task_id=task_id,
                    family=family,
                    split=split,
                    max_tokens=384,
                    metadata={"era": era},
                )
            )
            if not qr.abstained:
                mem_context = qr.text_payload
                pre_prov_ids = list(qr.provenance_ids)
                pre_decisions = list((qr.backend_meta or {}).get("retrieval_decisions") or [])

        mem_pre = assert_host_memory_safe([self.worker.pid, sidecar_mgr.pid])
        solve_out = self.worker.solve(
            {
                "workspace_dir": str(workspace_dir),
                "task_prompt": task_prompt,
                "memory_context": mem_context,
                "sidecar_url": sidecar_mgr.base_url if injection_policy in ("tool_only", "hybrid") else None,
                "query_token": sidecar_mgr.query_token if injection_policy in ("tool_only", "hybrid") else None,
                "task_id": task_id,
                "family": family,
                "era": era,
                "split": split,
                "max_turns": max_turns,
                "temperature": temperature,
                "seed": seed,
            }
        )
        mem_post = assert_host_memory_safe([self.worker.pid, sidecar_mgr.pid])
        solve_out["pre_turn_memory_context"] = mem_context
        solve_out["retrieved_provenance_ids"] = list(
            dict.fromkeys(pre_prov_ids + solve_out.get("retrieved_provenance_ids", []))
        )
        solve_out["retrieval_decisions"] = pre_decisions + solve_out.get("retrieval_decisions", [])
        solve_out["swap_events"] = []
        solve_out["swap_wall_s"] = 0.0
        solve_out["merged_sidecar_cost_ledger"] = None
        solve_out["host_memory_check"] = {"pre_exec": mem_pre, "post_exec": mem_post}
        return solve_out

    def close(self) -> None:
        self.worker.stop()
        import shutil

        shutil.rmtree(self._swap_tmp, ignore_errors=True)
