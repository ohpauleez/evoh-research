"""Strict Pydantic v2 wire schemas & typed exceptions for the 8-operation Memory-Service Contract."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


SplitName = Literal["DEV", "HOLDOUT", "VAULT"]
MemoryMode = Literal["adapt", "eval_frozen"]
ResetScope = Literal["session", "full"]
QueryStage = Literal["default", "retrieve", "verify", "apply"]


class AdaptationPausedError(RuntimeError):
    """Raised (HTTP 409) when write() or consolidate() is called while mode == 'eval_frozen'."""


class SplitIsolationError(PermissionError):
    """Raised (HTTP 403) when a DEV-only backend (oracle_dev_only) is queried on HOLDOUT/VAULT."""


class SnapshotIntegrityError(ValueError):
    """Raised (HTTP 400) when snapshot SHA-256 or schema verification fails."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ProvenanceRecord(BaseModel):
    fact_id: str
    version: int = Field(ge=1)
    supersedes_id: str | None = None
    valid_from_step: int = Field(ge=0)
    valid_until_step: int | None = None
    source_episode_id: str
    observed_at_step: int = Field(ge=0)
    authoritative: bool = True
    content: str = ""
    sha256: str = ""


class REMPhases(BaseModel):
    localize: str
    understand: str
    fix: str
    verify: str


class FailureWarning(BaseModel):
    failure_signature: str
    attempted_diff_summary: str


class QAPair(BaseModel):
    question: str
    answer: str
    fact_id: str | None = None
    era: str = "v1"


class RetrievalDecision(BaseModel):
    decision_id: str
    query_text: str
    candidate_id: str
    candidate_version: int = Field(ge=1)
    stage: QueryStage = "default"
    feature_vector_256: list[float] = Field(min_length=256, max_length=256)
    predicted_score: float
    selected: bool


class EpisodeRecord(BaseModel):
    """Strictly solver-visible episode trace & outcome (NEVER hidden oracle source code)."""

    episode_id: str
    task_id: str
    family: str
    split: SplitName
    era: str = "v1"
    task_brief: str = ""
    trace_text: str = ""
    diff_summary: str = ""
    outcome_passed: bool = False
    visible_tests_passed: bool = False
    retrieved_provenance_ids: list[str] = Field(default_factory=list)
    retrieval_decisions: list[RetrievalDecision] = Field(default_factory=list)
    facts: list[ProvenanceRecord] = Field(default_factory=list)
    rem_phases: REMPhases | None = None
    failure_warning: FailureWarning | None = None
    qa_pairs: list[QAPair] = Field(default_factory=list)
    step_index: int = Field(default=0, ge=0)


class WriteReceipt(BaseModel):
    episode_id: str
    backend: str
    accepted: bool = True
    records_ingested: int = 1
    latency_s: float = 0.0
    provenance_ids: list[str] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)


class ComputeBudget(BaseModel):
    max_wall_s: float = Field(default=60.0, gt=0.0)
    max_steps: int = Field(default=64, ge=1)
    max_epochs: int = Field(default=4, ge=1)
    batch_size: int = Field(default=8, ge=1)
    replay_ratio: float = Field(default=0.5, ge=0.0, le=1.0)
    seed: int = 42


class ConsolidateReceipt(BaseModel):
    backend: str
    steps_run: int = 0
    epochs_run: int = 0
    latency_s: float = 0.0
    final_loss: float | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class QueryRequest(BaseModel):
    query_text: str
    task_id: str
    family: str | None = None
    split: SplitName
    max_tokens: int = Field(default=512, ge=1, le=4096)
    stage: QueryStage = "default"
    metadata: dict[str, Any] = Field(default_factory=dict)


class QueryResponse(BaseModel):
    text_payload: str
    token_count: int = Field(ge=0)
    provenance_ids: list[str] = Field(default_factory=list)
    latency_s: float = Field(ge=0.0)
    abstained: bool = False
    backend_meta: dict[str, Any] = Field(default_factory=dict)


class ModeRequest(BaseModel):
    mode: MemoryMode


class ModeReceipt(BaseModel):
    backend: str
    mode: MemoryMode
    changed_at_utc: str = Field(default_factory=utc_now_iso)


class ResetRequest(BaseModel):
    scope: ResetScope = "full"


class ResetReceipt(BaseModel):
    backend: str
    scope: ResetScope
    baseline_sha256: str


class SnapshotRequest(BaseModel):
    tag: str
    out_dir: str


class SnapshotManifest(BaseModel):
    schema_version: str = "evoh.item2b.snapshot_manifest/v1"
    backend: str
    tag: str
    mode: MemoryMode
    bundle_dir: str
    files: dict[str, str] = Field(default_factory=dict)
    extra_meta: dict[str, Any] = Field(default_factory=dict)
    manifest_sha256: str = ""
    created_at_utc: str = Field(default_factory=utc_now_iso)


class RestoreRequest(BaseModel):
    manifest_path: str
    expected_sha256: str | None = None


class RestoreReceipt(BaseModel):
    backend: str
    tag: str
    mode: MemoryMode
    manifest_sha256: str
    restored_files: int


class CostLedger(BaseModel):
    """Memory-service side resource telemetry ONLY (executive turns/shadow USD live in EpisodeResult)."""

    backend: str
    mode: MemoryMode
    writes: int = 0
    consolidations: int = 0
    queries: int = 0
    local_gpu_s: float = 0.0
    cloud_gpu_s: float = 0.0
    cloud_usd: float = 0.0
    peak_vram_gib: float = 0.0
    peak_host_ram_mib: float = 0.0
    storage_bytes: int = 0
    embed_tokens: int = 0
    synth_input_tokens: int = 0
    synth_output_tokens: int = 0
    query_input_tokens: int = 0
    query_output_tokens: int = 0
    api_usd: float = 0.0
    code_license: str = "Apache-2.0"
    extra: dict[str, Any] = Field(default_factory=dict)
