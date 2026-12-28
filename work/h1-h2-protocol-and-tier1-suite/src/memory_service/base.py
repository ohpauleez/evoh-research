"""Abstract 8-operation MemoryBackend base class + SHA-256 manifest & RNG helpers."""
from __future__ import annotations

import abc
import hashlib
import json
import random
import shutil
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
    WriteReceipt,
)


def approx_token_count(text: str) -> int:
    if not text.strip():
        return 0
    return max(1, len(text.split()))


def truncate_to_tokens(text: str, max_tokens: int) -> tuple[str, int]:
    words = text.split()
    if len(words) <= max_tokens:
        return text, len(words)
    return " ".join(words[:max_tokens]), max_tokens


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def read_host_vmhwm_mib() -> float:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return 0.0


def capture_rng_state(include_torch: bool = False) -> dict[str, Any]:
    state: dict[str, Any] = {"py_random": list(random.getstate()[1]), "py_gauss": random.getstate()[2]}
    if include_torch:
        import torch

        state["torch_cpu"] = torch.get_rng_state().tolist()
        if torch.cuda.is_available():
            state["torch_cuda"] = torch.cuda.get_rng_state().tolist()
    return state


def restore_rng_state(state: dict[str, Any], include_torch: bool = False) -> None:
    if "py_random" in state:
        random.setstate((3, tuple(state["py_random"]), state.get("py_gauss")))
    if include_torch and "torch_cpu" in state:
        import torch

        torch.set_rng_state(torch.tensor(state["torch_cpu"], dtype=torch.uint8))
        if torch.cuda.is_available() and "torch_cuda" in state:
            torch.cuda.set_rng_state(torch.tensor(state["torch_cuda"], dtype=torch.uint8))


def seal_manifest(manifest: SnapshotManifest, bundle_dir: Path) -> tuple[SnapshotManifest, Path]:
    """Compute per-file SHA-256 hashes inside bundle_dir and write manifest.json with manifest_sha256."""
    files: dict[str, str] = {}
    for p in sorted(bundle_dir.rglob("*")):
        if p.is_file() and p.name != "manifest.json":
            files[str(p.relative_to(bundle_dir))] = sha256_file(p)
    manifest.files = files
    manifest.manifest_sha256 = ""
    canonical = json.dumps(manifest.model_dump(mode="json"), sort_keys=True).encode("utf-8")
    manifest.manifest_sha256 = sha256_bytes(canonical)
    mpath = bundle_dir / "manifest.json"
    mpath.write_text(json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
    return manifest, mpath


def load_and_verify_manifest(
    manifest_path: str | Path,
    expected_backend: str,
    expected_sha256: str | None = None,
) -> tuple[SnapshotManifest, Path]:
    mpath = Path(manifest_path)
    if mpath.is_dir():
        mpath = mpath / "manifest.json"
    if not mpath.exists():
        raise SnapshotIntegrityError(f"Snapshot manifest not found: {mpath}")
    try:
        raw = json.loads(mpath.read_text(encoding="utf-8"))
        manifest = SnapshotManifest(**raw)
    except Exception as exc:
        raise SnapshotIntegrityError(f"Malformed snapshot manifest {mpath}: {exc}") from exc

    if manifest.backend != expected_backend:
        raise SnapshotIntegrityError(
            f"Snapshot backend mismatch: expected {expected_backend!r}, got {manifest.backend!r}"
        )
    recorded_sha = manifest.manifest_sha256
    check_obj = manifest.model_copy(update={"manifest_sha256": ""})
    recomputed = sha256_bytes(
        json.dumps(check_obj.model_dump(mode="json"), sort_keys=True).encode("utf-8")
    )
    if recomputed != recorded_sha:
        raise SnapshotIntegrityError(
            f"Snapshot manifest tampered: recomputed {recomputed} != recorded {recorded_sha}"
        )
    if expected_sha256 is not None and recorded_sha != expected_sha256:
        raise SnapshotIntegrityError(
            f"Expected manifest SHA-256 {expected_sha256}, got {recorded_sha}"
        )

    bundle_dir = mpath.parent
    for rel, fsha in manifest.files.items():
        fp = bundle_dir / rel
        if not fp.exists():
            raise SnapshotIntegrityError(f"Missing snapshot file: {fp}")
        actual = sha256_file(fp)
        if actual != fsha:
            raise SnapshotIntegrityError(f"File SHA-256 mismatch for {rel}: {actual} != {fsha}")
    return manifest, bundle_dir


def prepare_bundle_dir(out_dir: str | Path, tag: str) -> Path:
    safe_tag = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in tag)
    bdir = Path(out_dir) / safe_tag
    if bdir.exists():
        shutil.rmtree(bdir)
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


class MemoryBackend(abc.ABC):
    """Canonical 8-operation Memory-Service backend interface."""

    backend_name: str = "abstract"
    code_license: str = "Apache-2.0"

    def __init__(self) -> None:
        self._mode: MemoryMode = "adapt"
        self._ledger = CostLedger(
            backend=self.backend_name,
            mode=self._mode,
            code_license=self.code_license,
        )

    @property
    def mode(self) -> MemoryMode:
        return self._mode

    def _require_adapt(self, op_name: str) -> None:
        if self._mode == "eval_frozen":
            raise AdaptationPausedError(
                f"Backend {self.backend_name!r} is in 'eval_frozen' mode; {op_name}() is blocked."
            )

    def set_mode(self, mode: MemoryMode) -> ModeReceipt:
        self._mode = mode
        self._ledger.mode = mode
        return ModeReceipt(backend=self.backend_name, mode=mode)

    def cost_telemetry(self) -> CostLedger:
        self._ledger.mode = self._mode
        self._ledger.peak_host_ram_mib = max(self._ledger.peak_host_ram_mib, read_host_vmhwm_mib())
        return self._ledger.model_copy(deep=True)

    def shutdown(self) -> None:
        """Optional hook to release GPU/file resources before process exit."""

    @abc.abstractmethod
    def write(self, episode: EpisodeRecord) -> WriteReceipt: ...

    @abc.abstractmethod
    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt: ...

    @abc.abstractmethod
    def query(self, req: QueryRequest) -> QueryResponse: ...

    @abc.abstractmethod
    def reset(self, scope: ResetScope = "full") -> ResetReceipt: ...

    @abc.abstractmethod
    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest: ...

    @abc.abstractmethod
    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt: ...
