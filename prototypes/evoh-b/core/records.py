"""Evidence-bound records, bitemporal envelopes, and evidence-class routing (§5.2, §5.4, §6.2, §11.2).

Every record in Prototype A carries a bitemporal envelope and explicit evidence classes
so mechanical verifiers (P1–P14) can check provenance, freshness, and routing rules.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
from typing import Any, Mapping, Sequence


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


class EvidenceClass(StrEnum):
    """Evidence classes from §6.2."""

    T0 = "T0"  # Fixed assessment protocol and executor-run visible checks
    T1 = "T1"  # Harness-computed signals around runs (analyzers, reviewer, generated tests)
    D = "D"    # Hidden reference outcome of a DEV group (between tasks only)
    H = "H"    # Settled operator outcome (daily use, routed like D)
    V = "V"    # Hidden reference outcome of a HOLDOUT group (decision gates only)
    F = "F"    # Outcome on VAULT groups and prospective set (final reports only, single use)


class EvidenceConsumer(StrEnum):
    """Consumers enumerated in the §6.2 evidence routing matrix."""

    EXECUTOR_ATTEMPT = "executor_attempt"
    REVISE_ROUND = "revise_round"
    IMPROVER_STAGE = "improver_stage"  # B1 analyzer, proposers, composers
    SELECTOR = "selector"
    REFLECTOR_DEV = "reflector_dev"
    CONSOLIDATOR = "consolidator"
    B3_FEATURES = "b3_features"
    B3_LABELS = "b3_labels"
    SIGNAL_CALIBRATION = "signal_calibration"
    DECISION_GATE = "decision_gate"
    FINAL_REPORT = "final_report"


# Exact §6.2 routing table.
CONSUMER_ALLOWED_CLASSES: Mapping[EvidenceConsumer, frozenset[EvidenceClass]] = {
    EvidenceConsumer.EXECUTOR_ATTEMPT: frozenset({EvidenceClass.T0}),
    EvidenceConsumer.REVISE_ROUND: frozenset({EvidenceClass.T0}),
    EvidenceConsumer.IMPROVER_STAGE: frozenset({EvidenceClass.T0, EvidenceClass.T1}),
    EvidenceConsumer.SELECTOR: frozenset({EvidenceClass.T0, EvidenceClass.T1}),
    EvidenceConsumer.REFLECTOR_DEV: frozenset(
        {EvidenceClass.T0, EvidenceClass.T1, EvidenceClass.D, EvidenceClass.H}
    ),
    EvidenceConsumer.CONSOLIDATOR: frozenset(
        {EvidenceClass.T0, EvidenceClass.T1, EvidenceClass.D, EvidenceClass.H}
    ),
    EvidenceConsumer.B3_FEATURES: frozenset({EvidenceClass.T0, EvidenceClass.T1}),
    EvidenceConsumer.B3_LABELS: frozenset(
        {EvidenceClass.T0, EvidenceClass.T1, EvidenceClass.D, EvidenceClass.H}
    ),
    EvidenceConsumer.SIGNAL_CALIBRATION: frozenset(
        {EvidenceClass.T0, EvidenceClass.T1, EvidenceClass.D, EvidenceClass.H}
    ),
    EvidenceConsumer.DECISION_GATE: frozenset(
        {EvidenceClass.T0, EvidenceClass.T1, EvidenceClass.D, EvidenceClass.H, EvidenceClass.V}
    ),
    EvidenceConsumer.FINAL_REPORT: frozenset(EvidenceClass),
}

LEARNER_CONSUMERS: frozenset[EvidenceConsumer] = frozenset(
    {
        EvidenceConsumer.EXECUTOR_ATTEMPT,
        EvidenceConsumer.REVISE_ROUND,
        EvidenceConsumer.IMPROVER_STAGE,
        EvidenceConsumer.SELECTOR,
        EvidenceConsumer.REFLECTOR_DEV,
        EvidenceConsumer.CONSOLIDATOR,
        EvidenceConsumer.B3_FEATURES,
        EvidenceConsumer.B3_LABELS,
        EvidenceConsumer.SIGNAL_CALIBRATION,
    }
)


class RecordStatus(StrEnum):
    CANDIDATE = "candidate"
    ADMITTED = "admitted"
    ARCHIVED = "archived"


class SignalStatus(StrEnum):
    NOT_RUN = "not_run"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"
    STALE = "stale"


class SignalTag(StrEnum):
    PROJECT_CONFIGURED = "project-configured"
    HARNESS_ADDED = "harness-added"


class AttributionLayer(StrEnum):
    OBSERVED_FACT = "observed_fact"
    MECHANISM_HYPOTHESIS = "mechanism_hypothesis"
    OUTCOME_ASSOCIATION = "outcome_association"
    INTERVENTION_EVIDENCE = "intervention_evidence"


class SplitKind(StrEnum):
    DEV = "DEV"
    HOLDOUT = "HOLDOUT"
    VAULT = "VAULT"
    PROSPECTIVE = "PROSPECTIVE"


@dataclass(frozen=True)
class ExecutionIdentity:
    """Complete frozen execution identity for an experiment block (§5.2)."""

    opencode_version: str
    opencode_binary_sha256: str
    plugin_pins: Mapping[str, str]
    role_map: Mapping[str, str]
    scaffolding_sha256: str
    compaction_background: bool
    step_cap: int
    wall_timeout_s: int
    store_snapshot_id: str
    assessment_protocol_version: str
    env_hashes: Mapping[str, str]
    task_start_state_id: str
    observed_provider_model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "opencode_version": self.opencode_version,
            "opencode_binary_sha256": self.opencode_binary_sha256,
            "plugin_pins": dict(sorted(self.plugin_pins.items())),
            "role_map": dict(sorted(self.role_map.items())),
            "scaffolding_sha256": self.scaffolding_sha256,
            "compaction_background": self.compaction_background,
            "step_cap": self.step_cap,
            "wall_timeout_s": self.wall_timeout_s,
            "store_snapshot_id": self.store_snapshot_id,
            "assessment_protocol_version": self.assessment_protocol_version,
            "env_hashes": dict(sorted(self.env_hashes.items())),
            "task_start_state_id": self.task_start_state_id,
            "observed_provider_model": self.observed_provider_model,
        }

    def epoch_id(self) -> str:
        """Deterministic epoch fingerprint (excluding task_start_state_id)."""
        d = self.to_dict()
        d.pop("task_start_state_id", None)
        return "epoch:" + sha256_text(canonical_json(d))[:16]

    def full_hash(self) -> str:
        return sha256_text(canonical_json(self.to_dict()))


NEGATIVE_ASSOCIATION_PREFIX = "neg:"


@dataclass(frozen=True)
class EvidenceChannels:
    """Separate evidence channels retained per lesson (§2.3, §9.5); never merged into one scalar.

    `outcome_association` holds outcome evidence ids of runs where the item was applied. Ids that
    start with `neg:` are negative associations (the run failed); every other id is positive. A
    failed run is never `observed_harm`. `randomized_treatment_effect` is only filled through a
    declared randomized contrast (`experience_bank.record_randomized_contrast`).
    """

    exposure: int = 0
    application: int = 0
    outcome_association: tuple[str, ...] = ()
    intervention_evidence: tuple[str, ...] = ()
    observed_harm: tuple[str, ...] = ()
    randomized_treatment_effect: tuple[str, ...] = ()

    @property
    def positive_associations(self) -> tuple[str, ...]:
        return tuple(x for x in self.outcome_association if not x.startswith(NEGATIVE_ASSOCIATION_PREFIX))

    @property
    def negative_associations(self) -> tuple[str, ...]:
        return tuple(x for x in self.outcome_association if x.startswith(NEGATIVE_ASSOCIATION_PREFIX))

    def deduplicated_merge(self, other: "EvidenceChannels") -> "EvidenceChannels":
        return EvidenceChannels(
            exposure=self.exposure + other.exposure,
            application=self.application + other.application,
            outcome_association=tuple(sorted(set(self.outcome_association) | set(other.outcome_association))),
            intervention_evidence=tuple(
                sorted(set(self.intervention_evidence) | set(other.intervention_evidence))
            ),
            observed_harm=tuple(sorted(set(self.observed_harm) | set(other.observed_harm))),
            randomized_treatment_effect=tuple(
                sorted(set(self.randomized_treatment_effect) | set(other.randomized_treatment_effect))
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialized channels. The randomized channel is written only when non-empty, so records
        written before it existed keep byte-identical serializations (append-only store hashes)."""
        out: dict[str, Any] = {
            "exposure": self.exposure,
            "application": self.application,
            "outcome_association": list(self.outcome_association),
            "intervention_evidence": list(self.intervention_evidence),
            "observed_harm": list(self.observed_harm),
        }
        if self.randomized_treatment_effect:
            out["randomized_treatment_effect"] = list(self.randomized_treatment_effect)
        return out

    @classmethod
    def from_dict(cls, ch: Mapping[str, Any] | None) -> "EvidenceChannels":
        ch = ch or {}
        return cls(
            exposure=int(ch.get("exposure", 0) or 0),
            application=int(ch.get("application", 0) or 0),
            outcome_association=tuple(ch.get("outcome_association", ()) or ()),
            intervention_evidence=tuple(ch.get("intervention_evidence", ()) or ()),
            observed_harm=tuple(ch.get("observed_harm", ()) or ()),
            randomized_treatment_effect=tuple(ch.get("randomized_treatment_effect", ()) or ()),
        )


@dataclass(frozen=True)
class SourcePointer:
    """Resolvable reference to a recorded run, event, or signal and its evidence class."""

    pointer_id: str
    kind: str  # "run" | "event" | "signal" | "intervention"
    evidence_class: EvidenceClass


@dataclass(frozen=True)
class BitemporalEnvelope:
    """Common bitemporal metadata envelope carried by every stored record (§11.2)."""

    id: str
    type: str
    scope: str
    status: RecordStatus
    record_time: float  # POSIX epoch seconds (for deterministic as-of filtering)
    valid_from_commit: str | None
    valid_until_commit: str | None
    sources: tuple[SourcePointer, ...]
    executor_epoch: str
    harness_schema: str
    channels: EvidenceChannels = field(default_factory=EvidenceChannels)
    supersedes: str | None = None
    derived_under: tuple[str, ...] = ()
    ancestry_group_ids: tuple[str, ...] = ()

    def evidence_classes(self) -> frozenset[EvidenceClass]:
        return frozenset(src.evidence_class for src in self.sources)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "scope": self.scope,
            "status": self.status.value,
            "record_time": self.record_time,
            "valid_from_commit": self.valid_from_commit,
            "valid_until_commit": self.valid_until_commit,
            "sources": [
                {
                    "pointer_id": s.pointer_id,
                    "kind": s.kind,
                    "evidence_class": s.evidence_class.value,
                }
                for s in self.sources
            ],
            "executor_epoch": self.executor_epoch,
            "harness_schema": self.harness_schema,
            "channels": self.channels.to_dict(),
            "supersedes": self.supersedes,
            "derived_under": list(self.derived_under),
            "ancestry_group_ids": list(self.ancestry_group_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BitemporalEnvelope":
        ch = data.get("channels", {})
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            scope=str(data["scope"]),
            status=RecordStatus(data["status"]),
            record_time=float(data["record_time"]),
            valid_from_commit=data.get("valid_from_commit"),
            valid_until_commit=data.get("valid_until_commit"),
            sources=tuple(
                SourcePointer(
                    pointer_id=str(s["pointer_id"]),
                    kind=str(s["kind"]),
                    evidence_class=EvidenceClass(s["evidence_class"]),
                )
                for s in data.get("sources", ())
            ),
            executor_epoch=str(data["executor_epoch"]),
            harness_schema=str(data["harness_schema"]),
            channels=EvidenceChannels.from_dict(ch),
            supersedes=data.get("supersedes"),
            derived_under=tuple(data.get("derived_under", ())),
            ancestry_group_ids=tuple(data.get("ancestry_group_ids", ())),
        )


@dataclass(frozen=True)
class TaskManifest:
    """Frozen conditions for one task execution (§5.4)."""

    task_id: str
    group_id: str
    block_id: str
    split: SplitKind
    repository: str
    base_commit: str
    start_state_sha256: str
    execution_identity: ExecutionIdentity
    budget_cap: Mapping[str, float]
    task_time: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "group_id": self.group_id,
            "block_id": self.block_id,
            "split": self.split.value,
            "repository": self.repository,
            "base_commit": self.base_commit,
            "start_state_sha256": self.start_state_sha256,
            "execution_identity": self.execution_identity.to_dict(),
            "budget_cap": dict(self.budget_cap),
            "task_time": self.task_time,
        }


@dataclass(frozen=True)
class SignalRecord:
    """Freshness-aware, source-bound verification record (§5.4, §6.4)."""

    signal_id: str
    run_id: str
    signal_kind: str
    producer: str
    producer_version: str
    command: str
    config_hash: str
    source_fingerprint: str
    dependency_fingerprint: str
    coverage: str
    status: SignalStatus
    tag: SignalTag
    evidence_class: EvidenceClass
    raw_log_path: str | None = None
    findings: tuple[dict[str, Any], ...] = ()
    summary: str = ""
    recorded_at: float = 0.0

    def is_fresh_for(self, current_source_fp: str, current_dep_fp: str | None = None) -> bool:
        if self.status == SignalStatus.STALE:
            return False
        if self.source_fingerprint != current_source_fp:
            return False
        if current_dep_fp is not None and self.dependency_fingerprint != current_dep_fp:
            return False
        return True

    def invalidate_if_stale(
        self, current_source_fp: str, current_dep_fp: str | None = None
    ) -> "SignalRecord":
        if self.is_fresh_for(current_source_fp, current_dep_fp):
            return self
        return SignalRecord(
            signal_id=self.signal_id,
            run_id=self.run_id,
            signal_kind=self.signal_kind,
            producer=self.producer,
            producer_version=self.producer_version,
            command=self.command,
            config_hash=self.config_hash,
            source_fingerprint=self.source_fingerprint,
            dependency_fingerprint=self.dependency_fingerprint,
            coverage=self.coverage,
            status=SignalStatus.STALE,
            tag=self.tag,
            evidence_class=self.evidence_class,
            raw_log_path=self.raw_log_path,
            findings=self.findings,
            summary=self.summary,
            recorded_at=self.recorded_at,
        )

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["status"] = self.status.value
        out["tag"] = self.tag.value
        out["evidence_class"] = self.evidence_class.value
        return out


@dataclass(frozen=True)
class RunRecord:
    """One recorded executor or probe execution (§5.4)."""

    run_id: str
    task_id: str
    label: str
    harness_fingerprint: str
    start_source_fingerprint: str
    end_source_fingerprint: str
    event_ids: tuple[str, ...]
    signal_ids: tuple[str, ...]
    artifact_paths: tuple[str, ...]
    requests: int
    output_tokens: int
    wall_seconds: float
    copilot_cost_usd: float | None
    ok: bool
    delivered: bool
    replayed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class InterventionRecord:
    """One intended harness edit with procedure vs task-fact classification (§5.4, §9.4)."""

    intervention_id: str
    task_id: str
    round_index: int
    editor: str  # "INV" | "DOM" | "COMPOSE"
    component: str  # C1..C7 path
    diff_text: str
    kind: str  # "procedure" | "task-fact"
    cited_pointers: tuple[str, ...] = ()
    # Exact logical component (all files of a skill/program), not just its pathname.
    # Empty on historical records; those records cannot acquire new intervention credit by path.
    before_component_hash: str = ""
    after_component_hash: str = ""

    def __post_init__(self) -> None:
        if self.kind not in ("procedure", "task-fact"):
            raise ValueError(f"invalid intervention kind {self.kind!r}; expected 'procedure' or 'task-fact'")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AttributionRow:
    """Four-layer attribution row inside a ContrastReport (§9.2).

    evoh-b §2.3 labels are `association | confounded | inconclusive | intervention-supported`.
    `direction` keeps the sign that the legacy `helped`/`hurt` labels carried: `positive`
    (the edit is associated with a better outcome), `negative` (worse outcome, e.g. a T0
    regression or forbidden edit) or `none`.
    """

    edit_id: str
    observed_fact: str
    mechanism_hypothesis: str
    outcome_association: str
    intervention_evidence: str | None
    label: str  # §2.3 label (legacy rows may still carry "helped" | "hurt" | "no_effect")
    confidence: float
    supporting_pointers: tuple[str, ...] = ()
    contradicting_pointers: tuple[str, ...] = ()
    direction: str = "none"  # "positive" | "negative" | "none"

    @property
    def is_negative(self) -> bool:
        return self.direction == "negative" or self.label == "hurt"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AttributionRow":
        label = str(data.get("label", "confounded"))
        direction = str(data.get("direction") or ("negative" if label == "hurt" else "positive" if label == "helped" else "none"))
        return cls(
            edit_id=str(data["edit_id"]),
            observed_fact=str(data.get("observed_fact", "")),
            mechanism_hypothesis=str(data.get("mechanism_hypothesis", "")),
            outcome_association=str(data.get("outcome_association", "")),
            intervention_evidence=data.get("intervention_evidence"),
            label=label,
            confidence=float(data.get("confidence", 0.0)),
            supporting_pointers=tuple(str(p) for p in data.get("supporting_pointers", ())),
            contradicting_pointers=tuple(str(p) for p in data.get("contradicting_pointers", ())),
            direction=direction,
        )


@dataclass(frozen=True)
class ContrastReport:
    """Schema `evoh.contrast_report/v1` output seam for Stage 3 B1 analyzer (§9.2)."""

    report_id: str
    task_id: str
    schema: str = "evoh.contrast_report/v1"
    run_observations: Mapping[str, str] = field(default_factory=dict)
    edit_rows: tuple[AttributionRow, ...] = ()
    shared_failures: tuple[str, ...] = ()
    cross_run_relations: tuple[str, ...] = ()
    inspected_regions: tuple[str, ...] = ()
    omitted_regions: tuple[str, ...] = ()
    extraction_failures: tuple[str, ...] = ()
    status: str = "complete"  # "complete" | "incomplete"
    analyzer_version: str = "deterministic-diff-v0"
    root_model: str = ""
    sub_model: str = ""
    call_counts: Mapping[str, int] = field(default_factory=dict)
    pointer_validation: Mapping[str, Any] = field(default_factory=dict)

    def actionable_rows(self) -> tuple[AttributionRow, ...]:
        """Rows with concrete supporting evidence that are not pure `no_effect`."""
        return tuple(
            r
            for r in self.edit_rows
            if r.label in ("helped", "hurt", "association", "intervention-supported")
            and (r.supporting_pointers or r.contradicting_pointers)
        )

    def all_pointers(self) -> tuple[str, ...]:
        ptrs: list[str] = []
        for row in self.edit_rows:
            ptrs.extend(row.supporting_pointers)
            ptrs.extend(row.contradicting_pointers)
        return tuple(dict.fromkeys(ptrs))

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "task_id": self.task_id,
            "schema": self.schema,
            "run_observations": dict(self.run_observations),
            "edit_rows": [asdict(r) for r in self.edit_rows],
            "shared_failures": list(self.shared_failures),
            "cross_run_relations": list(self.cross_run_relations),
            "inspected_regions": list(self.inspected_regions),
            "omitted_regions": list(self.omitted_regions),
            "extraction_failures": list(self.extraction_failures),
            "status": self.status,
            "analyzer_version": self.analyzer_version,
            "root_model": self.root_model,
            "sub_model": self.sub_model,
            "call_counts": dict(self.call_counts),
            "pointer_validation": dict(self.pointer_validation),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ContrastReport":
        return cls(
            report_id=str(data["report_id"]),
            task_id=str(data["task_id"]),
            schema=str(data.get("schema", "evoh.contrast_report/v1")),
            run_observations=dict(data.get("run_observations", {})),
            edit_rows=tuple(AttributionRow.from_dict(r) for r in data.get("edit_rows", ())),
            shared_failures=tuple(str(x) for x in data.get("shared_failures", ())),
            cross_run_relations=tuple(str(x) for x in data.get("cross_run_relations", ())),
            inspected_regions=tuple(str(x) for x in data.get("inspected_regions", ())),
            omitted_regions=tuple(str(x) for x in data.get("omitted_regions", ())),
            extraction_failures=tuple(str(x) for x in data.get("extraction_failures", ())),
            status=str(data.get("status", "complete")),
            analyzer_version=str(data.get("analyzer_version", "deterministic-diff-v0")),
            root_model=str(data.get("root_model", "")),
            sub_model=str(data.get("sub_model", "")),
            call_counts={str(k): int(v) for k, v in dict(data.get("call_counts", {})).items()},
            pointer_validation=dict(data.get("pointer_validation", {})),
        )


@dataclass(frozen=True)
class TaskFact:
    """Discovered workspace fact valid only for one source state; never promoted (§5.4, §9.4)."""

    fact_id: str
    task_id: str
    source_fingerprint: str
    fact_text: str
    evidence_pointers: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LessonRevision:
    """Append-only lesson revision with applicability, procedure, and evidence channels (§5.4, §9.5)."""

    envelope: BitemporalEnvelope
    cue: str
    procedure: str
    domain: str
    task_type: str
    confidence_cap: float | None = None
    judge_only: bool = False
    forbidden_edit_flags: tuple[str, ...] = ()
    is_task_fact: bool = False
    # B-3 applicability metadata from task features, as sorted (key, value) pairs (hashable).
    applicability: tuple[tuple[str, str], ...] = ()

    def applicability_dict(self) -> dict[str, str]:
        return dict(self.applicability)

    def to_dict(self) -> dict[str, Any]:
        out = {
            "envelope": self.envelope.to_dict(),
            "cue": self.cue,
            "procedure": self.procedure,
            "domain": self.domain,
            "task_type": self.task_type,
            "confidence_cap": self.confidence_cap,
            "judge_only": self.judge_only,
            "forbidden_edit_flags": list(self.forbidden_edit_flags),
            "is_task_fact": self.is_task_fact,
        }
        if self.applicability:  # only when present: older records keep byte-identical serializations
            out["applicability"] = dict(self.applicability)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "LessonRevision":
        return cls(
            envelope=BitemporalEnvelope.from_dict(data["envelope"]),
            cue=str(data["cue"]),
            procedure=str(data["procedure"]),
            domain=str(data["domain"]),
            task_type=str(data["task_type"]),
            confidence_cap=data.get("confidence_cap"),
            judge_only=bool(data.get("judge_only", False)),
            forbidden_edit_flags=tuple(data.get("forbidden_edit_flags", ())),
            is_task_fact=bool(data.get("is_task_fact", False)),
            applicability=normalize_applicability(data.get("applicability")),
        )


def normalize_applicability(value: Any) -> tuple[tuple[str, str], ...]:
    """Sorted, string-valued (key, value) pairs from a mapping or pair sequence; empty values dropped."""
    if not value:
        return ()
    items = value.items() if isinstance(value, Mapping) else value
    out = {str(k): str(v) for k, v in items if v is not None and str(v).strip()}
    return tuple(sorted(out.items()))


@dataclass(frozen=True)
class SelectionRecord:
    """Recorded selection decision over eligible artifacts (§5.4, §9.4)."""

    selection_id: str
    task_id: str
    mode: str
    pool_labels: tuple[str, ...]
    eligible_labels: tuple[str, ...]
    filtered_by_t0: tuple[str, ...]
    chosen_label: str
    chosen_run_id: str
    chosen_is_incumbent: bool
    id_map: Mapping[str, str]
    decision_evidence: str
    committed_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_evidence_allowed(
    consumer: EvidenceConsumer,
    evidence_classes: Sequence[EvidenceClass] | frozenset[EvidenceClass],
) -> bool:
    """Return True iff every evidence class in `evidence_classes` is permitted for `consumer` (§6.2)."""
    allowed = CONSUMER_ALLOWED_CLASSES[consumer]
    return all(cls in allowed for cls in evidence_classes)
