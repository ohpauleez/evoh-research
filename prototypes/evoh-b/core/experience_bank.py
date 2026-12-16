"""Managed heuristic executor experience bank, B-3 feature retrieval, and D-5 promotion (evoh-b §B-3, §B-4, D-5, Phase 6).

Contracts:
- §2.3 evidence channels kept separate. Outcome association is recorded only with OBSERVED
  application; a failed run is a negative association (`neg:` outcome id), never harm. The
  randomized-treatment-effect channel is filled only through a declared randomized contrast
  (`declare_randomized_contrast` + `record_randomized_contrast`, estimand required).
- Value is an explicitly heuristic Beta posterior over associated outcomes with decay, never causal.
  Values are keyed by a STABLE lineage id (the root of the store's revision graph), so they survive
  channel folds, trims, updates and merges.
- Channel events are folded into the store channels at consolidation and before pruning, so the
  store channels and the values agree (`channel_value_agreement`).
- Block-end consolidation (`consolidate_block`) applies the Phase 4b admission gate
  (`exec_admission.gate_block`), refuses candidates without real, resolvable evidence pointers,
  stores "support" decisions, prunes, and is idempotent per candidate id (P20).
- Pruning: decay, archive below a value threshold once exposure/application minimums are reached,
  per-lesson length cap, deduplication BY MEANING through an injectable `dedup_fn` (the `lesson_deduplicator`
  role, `make_role_dedup_fn`; lexical Jaccard is only a labelled fallback), active cap (default 24).
- Two-phase retrieval: BM25 shortlist, then reranking by heuristic value.
- D-5: promotion candidates need positive association on >= 2 distinct tasks (labelled
  association); `promote_to_improver_library` creates real improver-library candidates in the
  per-repository scope improver retrieval reads (`evoh/improve/<language>/<repository>`, domain
  `<repository>`: `lang_profiles.improve_scope` / `library_domain`), registers in the improver store
  every evidence pointer it cites that the bank knows, and enforces the loop guard. Given the bare
  `evoh/improve/<language>` scope (a mixed-repository stream), promotions are routed to the
  repositories of their supporting tasks (`repository_of`); one whose repository is unknown is refused.
- Scope, domain and task-type defaults come from a language/repository profile (`core/lang_profiles.py`,
  default `java-maven`): bank scope `evoh/exec/<language>`, lesson domain `<language>`.

Crash safety (P20; the daily lane calls these directly):
- `record_outcome_association` saves the heuristic values WITH the event's idempotency key first
  (one atomic file), then appends the channel events under deterministic event ids. A retry after a
  crash finds the key, appends only the events still missing, and changes no count.
- `consolidate_block` writes a begin intent (store high-water mark) before each admission and the
  decision ledger after each candidate; a candidate applied before a crash is recovered, never
  applied twice. Support decisions are written once per (candidate, block).
- `prune_block` records the block id of its decay in the values file together with the decayed
  values, so a resumed prune never decays twice.
- `ManagedExperienceBank(root, readonly=True)` (or `open_readonly`) reads a frozen bank without
  creating, locking or writing any file (the executor sidecar's view).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Mapping, Sequence

from . import exec_admission
from .lang_profiles import (
    DEFAULT_PROFILE,
    LangProfile,
    exec_scope,
    improve_scope_repository,
    library_domain,
    load_profile,
)
from .b2_library import (
    ConsolidatorProposalFn,
    LessonCandidate,
    LibraryConsolidator,
    _bounded_procedure,
    _parse_json_obj,
    consolidate_improver_block,
)
from .memory_backend import (
    ExplicitStoreBackend,
    MemoryItem,
    ReadOnlyStoreError,
    _candidate_from_dict,
    append_jsonl_durable,
    atomic_write_json,
    store_revision_order,
)
from .records import (
    NEGATIVE_ASSOCIATION_PREFIX,
    EvidenceChannels,
    EvidenceClass,
    LessonRevision,
    SourcePointer,
    canonical_json,
    sha256_text,
    utc_now_iso,
)
from .store import KnowledgeStore, tokenize

DEFAULT_ACTIVE_CAP = 24
DEFAULT_LESSON_MAX_CHARS = 600
EXEC_SCOPE_PREFIX = "evoh/exec/"
IMPROVE_SCOPE_PREFIX = "evoh/improve/"
RepositoryOf = Mapping[str, str] | Callable[[str], "str | None"]


def _prof(profile: LangProfile | str | None) -> LangProfile:
    return profile if isinstance(profile, LangProfile) else load_profile(profile or DEFAULT_PROFILE)
LEXICAL_DEDUP_LABEL = "lexical-jaccard-fallback(>=0.72)"
VALUE_KIND = "heuristic_association"


@dataclass
class HeuristicValueState:
    """Explicitly heuristic Beta posterior over outcome associations (never causal), per lineage."""

    item_id: str  # stable lineage id
    alpha: float = 1.0  # prior + decayed positive outcome associations
    beta: float = 1.0   # prior + decayed negative outcome associations
    exposures: int = 0
    applications: int = 0
    positive_tasks: list[str] = field(default_factory=list)
    negative_tasks: list[str] = field(default_factory=list)
    n_positive: int = 0  # raw (undecayed) counts; must agree with the store channels after a fold
    n_negative: int = 0
    positive_pointers: list[str] = field(default_factory=list)  # registered run/event evidence of positive uses
    event_keys: list[str] = field(default_factory=list)  # idempotency keys of applied events (P20)
    value_kind: str = VALUE_KIND  # Explicitly NOT causal

    @property
    def mean(self) -> float:
        return round(self.alpha / max(self.alpha + self.beta, 1e-6), 4)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "mean": self.mean}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "HeuristicValueState":
        return cls(
            item_id=str(d["item_id"]),
            alpha=float(d.get("alpha", 1.0)),
            beta=float(d.get("beta", 1.0)),
            exposures=int(d.get("exposures", 0)),
            applications=int(d.get("applications", 0)),
            positive_tasks=list(d.get("positive_tasks") or ()),
            negative_tasks=list(d.get("negative_tasks") or ()),
            n_positive=int(d.get("n_positive", len(d.get("positive_tasks") or ()))),
            n_negative=int(d.get("n_negative", len(d.get("negative_tasks") or ()))),
            positive_pointers=list(d.get("positive_pointers") or ()),
            event_keys=list(d.get("event_keys") or ()),
            value_kind=str(d.get("value_kind", VALUE_KIND)),
        )

    def absorb(self, other: "HeuristicValueState") -> None:
        """Merge another lineage's evidence into this one (used when lessons are merged)."""
        self.alpha = round(self.alpha + (other.alpha - 1.0), 4)
        self.beta = round(self.beta + (other.beta - 1.0), 4)
        self.exposures += other.exposures
        self.applications += other.applications
        self.n_positive += other.n_positive
        self.n_negative += other.n_negative
        for src, dst in (
            (other.positive_tasks, self.positive_tasks),
            (other.negative_tasks, self.negative_tasks),
            (other.positive_pointers, self.positive_pointers),
            (other.event_keys, self.event_keys),
        ):
            for x in src:
                if x not in dst:
                    dst.append(x)


@dataclass(frozen=True)
class PromotionCandidate:
    """D-5 cross-scope promotion candidate citing positive outcome association on >= 2 tasks."""

    candidate_id: str
    source_exec_lesson_id: str
    cue: str
    procedure: str
    supporting_tasks: tuple[str, ...]
    heuristic_value: float
    evidence_label: str = "association"  # Never causal
    lineage_id: str = ""
    evidence_pointers: tuple[str, ...] = ()
    value_kind: str = VALUE_KIND

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RandomizedContrastDesign:
    """A declared randomized contrast (B-4 later causal arm). The estimand is mandatory."""

    design_id: str
    estimand: str  # e.g. "Δ_l(x) = E[Y | do(show l), x] − E[Y | do(omit l), x]"
    estimator: str  # e.g. "IPS" | "DR"
    unit: str = "run"  # randomization unit
    arms: tuple[str, ...] = ("show", "omit")

    def __post_init__(self) -> None:
        if not str(self.estimand).strip():
            raise ValueError("randomized contrast requires a stated estimand")
        if not str(self.estimator).strip():
            raise ValueError("randomized contrast requires a stated estimator")
        if len(set(self.arms)) < 2:
            raise ValueError("randomized contrast needs at least two arms")


def build_feature_retrieval_query(
    *,
    repository: str,
    task_type: str | None = None,
    failure_class: str = "unknown",
    band: str = "unknown",
    component_mix: str = "",
    extra_tags: Sequence[str] = (),
    profile: LangProfile | str | None = None,
) -> str:
    """§B-3: build B2 library retrieval query from structured task features rather than raw brief text.

    `task_type` defaults to the profile's improver task type."""
    parts = [repository, task_type or _prof(profile).improver_task_type]
    if failure_class and failure_class != "unknown":
        parts.append(failure_class.replace("_", " "))
    if band and band != "unknown":
        parts.append(band)
    if component_mix:
        parts.append(component_mix.replace("+", " "))
    parts.extend(str(t) for t in extra_tags if t)
    return " ".join(p.strip() for p in parts if p and p.strip())


def check_loop_guard(
    *,
    improver_scope: str,
    candidate_sources: Sequence[SourcePointer],
    candidate_derived_under: Sequence[str],
    exec_lesson_ids: Sequence[str],
) -> tuple[bool, str]:
    """D-5 live loop guard: an executor-experience entry cannot be the sole support for an improver lesson about itself."""
    if not improver_scope.startswith(IMPROVE_SCOPE_PREFIX):
        return True, "not an improver-scope lesson"
    exec_set = set(exec_lesson_ids)
    src_ids = {s.pointer_id for s in candidate_sources}
    if not src_ids:
        return False, "loop_guard: improver lesson has zero evidence pointers"
    independent = [
        s for s in candidate_sources
        if s.pointer_id not in exec_set and not s.pointer_id.startswith("exec_lesson:") and s.kind != "exec_experience"
    ]
    if not independent:
        return (
            False,
            f"loop_guard violation: improver lesson supported solely by executor-experience entry {sorted(src_ids)}",
        )
    # Also forbid circular self-derivation with no run/signal pointer
    if all(d.startswith("promo:") for d in candidate_derived_under) and not any(
        s.kind in ("event", "signal", "run", "intervention") for s in independent
    ):
        return False, "loop_guard violation: promotion lacks independent run/event/signal grounding"
    return True, f"loop_guard ok ({len(independent)} independent source pointer(s))"


DedupFn = Callable[[LessonRevision, LessonRevision], bool]
ModelFn = Callable[[str, str], tuple[str, float]]


def lexical_jaccard_dup(a: LessonRevision, b: LessonRevision, *, threshold: float = 0.72) -> bool:
    """FALLBACK ONLY (labelled `lexical-jaccard-fallback`): token Jaccard over cue + procedure."""
    ta = set(tokenize(f"{a.cue} {a.procedure}"))
    tb = set(tokenize(f"{b.cue} {b.procedure}"))
    if not ta or not tb:
        return False
    return (len(ta & tb) / len(ta | tb)) >= threshold


_default_semantic_dup = lexical_jaccard_dup  # backward-compatible name

DEDUP_SYSTEM = (
    "You decide whether two lessons for a coding agent say the same thing. Two lessons are duplicates "
    "when following either one leads to the same action in the same situation, even if the wording "
    "differs. Different situations or different actions are not duplicates. "
    'Reply with JSON only: {"duplicate": true|false, "reason": str}.'
)


def _dedup_prompt(a: LessonRevision, b: LessonRevision) -> str:
    return (
        f"LESSON A\ncue: {a.cue}\nprocedure: {a.procedure[:1200]}\n\n"
        f"LESSON B\ncue: {b.cue}\nprocedure: {b.procedure[:1200]}\n"
    )


def make_model_dedup_fn(model_fn: ModelFn, *, on_error: str = "not_duplicate") -> DedupFn:
    """Meaning-based dedup over any `(system, user) -> (text, cost)` model function (e.g. `role_model_fn`).

    Unparseable replies count as "not duplicate" (never archive on a failed judgment).
    """

    def _fn(a: LessonRevision, b: LessonRevision) -> bool:
        try:
            text, _cost = model_fn(DEDUP_SYSTEM, _dedup_prompt(a, b))
        except Exception:
            return on_error == "duplicate"
        parsed = _parse_json_obj(text or "")
        if not parsed or not isinstance(parsed.get("duplicate"), bool):
            return on_error == "duplicate"
        return bool(parsed["duplicate"])

    _fn.dedup_method = "model:lesson_deduplicator"  # type: ignore[attr-defined]
    return _fn


def make_role_dedup_fn(
    *,
    client: Any | None = None,
    model: Any | None = None,
    task_id: str = "experience-dedup",
    replayed: bool = False,
) -> DedupFn:
    """The `lesson_deduplicator` role (its model from the resolved role map unless `model` is given).

    With a `GatewayClient`, calls `generate_exact` (exact input, `evohNoTools`); without one, uses a
    costed role session per call (`role_model.role_model_fn`).
    """
    from .config import load_config

    ref = model or load_config().role("lesson_deduplicator")
    if client is None:
        from .role_model import role_model_fn

        fn = make_model_dedup_fn(role_model_fn(ref, "lesson_deduplicator", task_id=task_id))
        fn.dedup_method = f"lesson_deduplicator:{ref.canonical}"  # type: ignore[attr-defined]
        return fn

    def _model_fn(system: str, user: str) -> tuple[str, float]:
        res = client.generate_exact(
            role="lesson_deduplicator",
            model=ref,
            system=[system],
            messages=[{"role": "user", "text": user}],
            options={"evohNoTools": True},
            task_id=task_id,
            purpose="lesson_dedup",
            replayed=replayed,
            max_output_tokens=8_000,  # the limit includes reasoning tokens
        )
        return res.text, float(res.cost or 0.0)

    fn = make_model_dedup_fn(_model_fn)
    fn.dedup_method = f"lesson_deduplicator:{ref.canonical}"  # type: ignore[attr-defined]
    return fn


make_luna_dedup_fn = make_role_dedup_fn  # the historical name (core/evoh_b_cli.py imports it)


def _dedup_label(fn: DedupFn | None) -> str:
    if fn is None or fn is lexical_jaccard_dup:
        return LEXICAL_DEDUP_LABEL
    return str(getattr(fn, "dedup_method", "injected-dedup_fn"))


class ManagedExperienceBank:
    """Managed heuristic executor experience bank atop `ExplicitStoreBackend` (§B-4, D-5).

    `scope` (default `exec_scope(profile)`), and the `domain` and `task_type` given to candidates that carry none
    (default: the profile's language and `exec_task_type`), come from the language/repository profile."""

    def __init__(
        self,
        root: Path,
        *,
        scope: str | None = None,
        active_cap: int = DEFAULT_ACTIVE_CAP,
        max_lesson_chars: int = DEFAULT_LESSON_MAX_CHARS,
        decay_factor: float = 0.95,
        prune_min_exposures: int = 3,
        prune_min_applications: int = 2,
        prune_value_threshold: float = 0.35,
        dedup_fn: DedupFn | None = None,
        readonly: bool = False,
        profile: LangProfile | str | None = None,
        domain: str | None = None,
        task_type: str | None = None,
    ) -> None:
        self.root = Path(root)
        self.readonly = bool(readonly)
        if not self.readonly:
            self.root.mkdir(parents=True, exist_ok=True)
        prof = _prof(profile)
        self.profile = prof
        self.scope = scope or exec_scope(prof)
        self.domain = domain or prof.language
        self.task_type = task_type or prof.exec_task_type
        self.backend = ExplicitStoreBackend(self.root, readonly=self.readonly)
        self.active_cap = max(1, int(active_cap))
        self.max_lesson_chars = max(120, int(max_lesson_chars))
        self.decay_factor = float(decay_factor)
        self.prune_min_exposures = int(prune_min_exposures)
        self.prune_min_applications = int(prune_min_applications)
        self.prune_value_threshold = float(prune_value_threshold)
        self._dedup_fn: DedupFn | None = dedup_fn

        self._values_path = self.root / "heuristic_values.json"
        self._support_path = self.root / "support_decisions.jsonl"
        self._promo_path = self.root / "promotion_candidates.json"
        self._ledger_path = self.root / "consolidated_candidates.json"
        self._plans_dir = self.root / "gate_plans"
        self._pruned_path = self.root / "pruned_blocks.json"
        self._designs_path = self.root / "randomized_designs.json"
        self._contrasts_path = self.root / "randomized_contrasts.jsonl"
        self._dedup_cache_path = self.root / "dedup_cache.json"
        self.values: dict[str, HeuristicValueState] = {}
        self.aliases: dict[str, str] = {}
        self.decayed_blocks: list[str] = []
        self.pending_events: dict[str, dict[str, Any]] = {}
        if self._values_path.is_file():
            raw = json.loads(self._values_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and "values" in raw and isinstance(raw.get("values"), dict):
                self.values = {k: HeuristicValueState.from_dict(v) for k, v in raw["values"].items()}
                self.aliases = {str(k): str(v) for k, v in (raw.get("aliases") or {}).items()}
                self.decayed_blocks = [str(b) for b in raw.get("decayed_blocks") or ()]
                self.pending_events = {str(k): dict(v) for k, v in (raw.get("pending_events") or {}).items()}
            else:  # legacy flat format
                self.values = {k: HeuristicValueState.from_dict(v) for k, v in raw.items()}
        self._lineage_cache: dict[str, tuple[str, ...]] | None = None

    @classmethod
    def open_readonly(cls, root: Path, *, scope: str | None = None, **kw: Any) -> "ManagedExperienceBank":
        """A read-only view of an existing bank: retrieval and values, no file is created or written.

        Values default to the Beta(1, 1) prior when `heuristic_values.json` is absent (a fresh bank).
        Raises `FileNotFoundError` when `root` holds no knowledge store.
        """
        return cls(root, scope=scope, readonly=True, **kw)

    # ── persistence ──────────────────────────────────────────────────────────────────────────

    def _require_writable(self, op: str) -> None:
        if self.readonly:
            raise ReadOnlyStoreError(f"read-only experience bank {self.root}: refused {op}")

    def _save_values(self) -> None:
        self._require_writable("save values")
        payload = {
            "schema": "evoh-b.experience_values/v2",
            "value_kind": VALUE_KIND,
            "values": {k: v.to_dict() for k, v in sorted(self.values.items())},
            "aliases": dict(sorted(self.aliases.items())),
            "decayed_blocks": list(self.decayed_blocks),
            "pending_events": dict(sorted(self.pending_events.items())),
        }
        atomic_write_json(self._values_path, payload)

    def _read_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return default

    def _write_json(self, path: Path, data: Any) -> None:
        self._require_writable(f"write {path.name}")
        atomic_write_json(path, data)

    # ── lineage-keyed values ────────────────────────────────────────────────────────────────

    def _lineage_index(self, *, refresh: bool = False) -> dict[str, tuple[str, ...]]:
        if refresh or self._lineage_cache is None:
            self._lineage_cache = self.backend.store.lineage_index()
        return self._lineage_cache

    def lineage_id(self, lesson_id: str) -> str:
        """Stable lineage id of any revision id (channel fold, trim, update, merge, archive)."""
        idx = self._lineage_index()
        if lesson_id not in idx:
            idx = self._lineage_index(refresh=True)
        lid = self.backend.store.lineage_id(lesson_id, index=idx)
        seen = 0
        while lid in self.aliases and seen < 100:
            lid = self.aliases[lid]
            seen += 1
        return lid

    def _root_id(self, lesson_id: str) -> str:  # backward-compatible name
        return self.lineage_id(lesson_id)

    def _get_val(self, lesson_id: str) -> HeuristicValueState:
        rk = self.lineage_id(lesson_id)
        if rk not in self.values:
            self.values[rk] = HeuristicValueState(item_id=rk)
        return self.values[rk]

    def value_of(self, lesson_id: str) -> HeuristicValueState:
        return self._get_val(lesson_id)

    def _reconcile_lineages(self) -> list[tuple[str, str]]:
        """After a merge, fold the value states of every merged-in root into the canonical lineage."""
        idx = self._lineage_index(refresh=True)
        merged: list[tuple[str, str]] = []
        for les in self.backend.store.list_lessons(scope=self.scope, active_only=True, include_archived=False):
            roots = [self.aliases.get(r, r) for r in idx.get(les.envelope.id, (les.envelope.id,))]
            canonical = min(roots)
            for r in sorted(set(roots)):
                if r == canonical or r not in self.values:
                    continue
                tgt = self.values.setdefault(canonical, HeuristicValueState(item_id=canonical))
                tgt.absorb(self.values.pop(r))
                self.aliases[r] = canonical
                merged.append((r, canonical))
        if merged:
            self._save_values()
        return merged

    # ── channels ────────────────────────────────────────────────────────────────────────────

    def record_outcome_association(
        self,
        lesson_id: str,
        *,
        task_id: str,
        exposed: bool = True,
        applied: bool = False,
        outcome_passed: bool | None = None,
        pointer: str = "",
        record_time: float | None = None,
        run_id: str | None = None,
        evidence_pointer: str | None = None,
        evidence_registration: tuple[str, EvidenceClass] | None = None,
    ) -> HeuristicValueState:
        """Record §2.3 channel events and update the heuristic Beta value.

        - Outcome association is recorded ONLY with observed application (`applied=True`); an
          outcome on an exposed-but-unapplied lesson changes nothing.
        - A failed run is a negative association (`neg:` id), NEVER harm.
        - Idempotent per (lineage, task, run, flags): replaying the same event is a no-op (P20), and
          crash-safe (values + key first, then events under deterministic ids).
        - `evidence_pointer`: registered run/event pointer of a positive use (cited by D-5 promotion).
          With `evidence_registration=(kind, evidence_class)` (e.g. `("run", EvidenceClass.D)`), the
          pointer is registered in the bank store first (idempotent), so promotion can cite it.
        Events reach the store channels at the next `fold_channels` (called by consolidation/pruning).
        """
        if evidence_pointer and evidence_registration is not None and applied and outcome_passed is True:
            self.register_evidence_pointer(evidence_pointer, kind=evidence_registration[0], evidence_class=evidence_registration[1])
        vs = self._get_val(lesson_id)
        t = record_time if record_time is not None else time.time()
        run_ref = run_id or pointer or "run"
        outcome_key = "none" if (not applied or outcome_passed is None) else ("pos" if outcome_passed else "neg")
        key = f"{task_id}|{run_ref}|exp={int(bool(exposed))}|app={int(bool(applied))}|{outcome_key}"
        stem = "assoc:" + sha256_text(f"{lesson_id}|{key}")[:20]
        events: list[tuple[str, str, str]] = []  # (event_id, kind, pointer), deterministic per call
        if exposed:
            events.append((f"{stem}:exposure", "exposure", f"exp:{task_id}:{run_ref}"))
        if applied:
            events.append((f"{stem}:application", "application", f"app:{task_id}:{run_ref}"))
            if outcome_passed is True:
                events.append((f"{stem}:outcome", "outcome", f"pos:{task_id}:{run_ref}"))
            elif outcome_passed is False:
                # §2.3: a failed run is a negative outcome association, NEVER observed_harm.
                events.append((f"{stem}:outcome", "outcome", f"{NEGATIVE_ASSOCIATION_PREFIX}{task_id}:{run_ref}"))
        pending_key = f"{vs.item_id}|{key}"
        if key in vs.event_keys:
            if pending_key in self.pending_events:
                # Resume after a crash between the values write and the event appends.
                self._finish_pending_events(pending_key, check_existing=True)
            return vs
        vs.event_keys.append(key)
        if exposed:
            vs.exposures += 1
        if applied:
            vs.applications += 1
            if outcome_passed is True:
                vs.alpha = round(vs.alpha + 1.0, 4)
                vs.n_positive += 1
                if task_id not in vs.positive_tasks:
                    vs.positive_tasks.append(task_id)
                if evidence_pointer and evidence_pointer not in vs.positive_pointers:
                    vs.positive_pointers.append(evidence_pointer)
            elif outcome_passed is False:
                vs.beta = round(vs.beta + 1.0, 4)
                vs.n_negative += 1
                if task_id not in vs.negative_tasks:
                    vs.negative_tasks.append(task_id)
        # 1. Values, the idempotency key and the pending event list in one atomic write;
        # 2. the events under deterministic ids; 3. the pending entry is cleared.
        self.pending_events[pending_key] = {"lesson_id": lesson_id, "at": t,
                                            "events": [{"event_id": e, "kind": k, "pointer": p} for e, k, p in events]}
        self._save_values()
        self._finish_pending_events(pending_key, check_existing=False)
        return vs

    def _finish_pending_events(self, pending_key: str, *, check_existing: bool = True) -> None:
        """Append the pending entry's events (only those not in the log yet when `check_existing`), then clear it."""
        entry = self.pending_events.get(pending_key)
        if entry is None:
            return
        rows = list(entry.get("events") or ())
        have = self.backend.event_ids() if rows and check_existing else set()
        for ev in rows:
            if ev["event_id"] not in have:
                self.backend.record_event(str(entry["lesson_id"]), ev["kind"], pointer=str(ev["pointer"]),
                                          record_time=float(entry.get("at") or 0.0), event_id=str(ev["event_id"]))
        self.pending_events.pop(pending_key, None)
        self._save_values()

    def recover_pending_events(self) -> int:
        """Finish every association interrupted between its values write and its event appends."""
        keys = sorted(self.pending_events)
        for k in keys:
            self._finish_pending_events(k)
        return len(keys)

    def register_evidence_pointer(self, pointer_id: str, *, kind: str = "run",
                                  evidence_class: EvidenceClass = EvidenceClass.D,
                                  metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Register a run/event evidence pointer in the bank store (idempotent; an existing entry wins).

        Positive applications cite such pointers (`evidence_pointer="run:<run_id>"`); promotion can
        only cite pointers registered here. Use a grounded class (T0, D or H) for run outcomes.
        """
        self._require_writable("register_evidence_pointer")
        store = self.backend.store
        existing = store.get_pointer(pointer_id)
        if existing is not None:
            return existing
        store.register_pointer(pointer_id, kind=kind, evidence_class=evidence_class, metadata=metadata)
        return store.get_pointer(pointer_id) or {}

    def fold_channels(self, *, record_time: float) -> dict[str, int]:
        """Fold logged channel events into the store channels (keeps store channels == values)."""
        if self.pending_events:
            self.recover_pending_events()
        res = self.backend.fold_events(record_time=record_time)
        self._lineage_cache = None
        return res

    def channel_value_agreement(self) -> dict[str, dict[str, Any]]:
        """Per active lineage: do the store channels agree with the heuristic value counts?"""
        out: dict[str, dict[str, Any]] = {}
        for les in self.backend.store.list_lessons(scope=self.scope, active_only=True, include_archived=False):
            lid = self.lineage_id(les.envelope.id)
            vs = self.values.get(lid, HeuristicValueState(item_id=lid))
            ch = les.envelope.channels
            row = {
                "head": les.envelope.id,
                "store_application": ch.application,
                "value_applications": vs.applications,
                "store_exposure": ch.exposure,
                "value_exposures": vs.exposures,
                "store_positive": len(ch.positive_associations),
                "value_positive": vs.n_positive,
                "store_negative": len(ch.negative_associations),
                "value_negative": vs.n_negative,
                "store_harm": len(ch.observed_harm),
            }
            row["agree"] = (
                row["store_application"] == row["value_applications"]
                and row["store_exposure"] == row["value_exposures"]
                and row["store_positive"] == row["value_positive"]
                and row["store_negative"] == row["value_negative"]
            )
            out[lid] = row
        return out

    # ── declared randomized contrasts (the only writer of the randomized channel) ────────────

    def declare_randomized_contrast(self, design: RandomizedContrastDesign) -> RandomizedContrastDesign:
        designs = self._read_json(self._designs_path, {})
        rec = asdict(design)
        if design.design_id in designs and designs[design.design_id] != {**rec, "arms": list(design.arms)}:
            raise ValueError(f"randomized contrast {design.design_id!r} already declared differently")
        designs[design.design_id] = {**rec, "arms": list(design.arms)}
        self._write_json(self._designs_path, designs)
        return design

    def record_randomized_contrast(
        self,
        lesson_id: str,
        *,
        design_id: str,
        arm: str,
        propensity: float,
        task_id: str,
        run_id: str,
        outcome: float | None,
        record_time: float,
    ) -> str:
        """Record one unit of a DECLARED randomized contrast into the randomized-treatment-effect channel.

        Requires a prior `declare_randomized_contrast` (stated estimand and estimator), a declared
        arm and a propensity in (0, 1]. Heuristic values are not touched.
        """
        designs = self._read_json(self._designs_path, {})
        design = designs.get(design_id)
        if design is None:
            raise ValueError(f"randomized contrast {design_id!r} was not declared (estimand required)")
        if not str(design.get("estimand") or "").strip():
            raise ValueError(f"randomized contrast {design_id!r} lacks an estimand")
        if arm not in design.get("arms", ()):
            raise ValueError(f"arm {arm!r} not declared for {design_id!r}")
        if not (0.0 < float(propensity) <= 1.0):
            raise ValueError("propensity must be in (0, 1]")
        rte_id = f"rte:{design_id}:{arm}:{task_id}:{run_id}"
        row = {
            "lesson_id": lesson_id,
            "lineage_id": self.lineage_id(lesson_id),
            "design_id": design_id,
            "estimand": design["estimand"],
            "estimator": design["estimator"],
            "arm": arm,
            "propensity": float(propensity),
            "task_id": task_id,
            "run_id": run_id,
            "outcome": outcome,
            "rte_id": rte_id,
            "at": record_time,
        }
        with self._contrasts_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
        head = self.backend._latest_revision(lesson_id)
        if head is not None:
            self.backend.store.record_channel_event(
                head, record_time=record_time, add_randomized_treatment_effect=(rte_id,)
            )
            self._lineage_cache = None
        return rte_id

    # ── support decisions ───────────────────────────────────────────────────────────────────

    def record_support_decision(self, decision: Mapping[str, Any]) -> None:
        """§B-4: persistently store `"support"` decisions (not just log to stdout)."""
        row = {**dict(decision), "recorded_at": utc_now_iso()}
        self._require_writable("record_support_decision")
        append_jsonl_durable(self._support_path, row)

    def support_decisions(self) -> list[dict[str, Any]]:
        if not self._support_path.is_file():
            return []
        return [json.loads(ln) for ln in self._support_path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    # ── block-end consolidation (Phase 4b gate + pointer check + support + prune) ────────────

    def consolidated_candidates(self) -> dict[str, dict[str, Any]]:
        return dict(self._read_json(self._ledger_path, {}))

    def _consolidate_intents(self) -> dict[str, dict[str, Any]]:
        """Latest begin intent per candidate id (`consolidate_intents.jsonl`)."""
        out: dict[str, dict[str, Any]] = {}
        path = self.root / "consolidate_intents.jsonl"
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and row.get("candidate_id"):
                    out[str(row["candidate_id"])] = row
        return out

    def _append_intent(self, row: Mapping[str, Any]) -> None:
        self._require_writable("consolidate intent")
        append_jsonl_durable(self.root / "consolidate_intents.jsonl", dict(row))

    def _normalize_candidate(self, item: Any) -> tuple[LessonCandidate, dict[str, Any]]:
        if isinstance(item, LessonCandidate):
            return item, {}
        if not isinstance(item, Mapping):
            raise TypeError(f"unsupported candidate type {type(item).__name__}")
        meta = {k: v for k, v in item.items() if k != "candidate"}
        raw = item.get("candidate", item)
        if isinstance(raw, LessonCandidate):
            return raw, meta
        d = dict(raw)
        srcs = list(d.get("sources") or ())
        d["sources"] = [
            {"pointer_id": s.pointer_id, "kind": s.kind, "evidence_class": s.evidence_class.value}
            if isinstance(s, SourcePointer)
            else dict(s)
            for s in srcs
        ]
        task_id = str(d.get("task_id") or meta.get("task_id") or "unknown")
        d["task_id"] = task_id
        d.setdefault("candidate_id", "ecand:" + sha256_text(f"{task_id}:{d.get('cue', '')}:{d.get('procedure', '')}")[:12])
        d.setdefault("scope", self.scope)
        d.setdefault("group_id", f"grp:{task_id}")
        d.setdefault("domain", self.domain)
        d.setdefault("task_type", self.task_type)
        d.setdefault("executor_epoch", "unknown")
        d.setdefault("valid_from_commit", None)
        return _candidate_from_dict(d), meta

    def consolidate_block(
        self,
        candidates: Sequence[Any],
        *,
        record_time: float,
        gate: Callable[..., list[dict[str, Any]]] = exec_admission.gate_block,
        dedup_fn: DedupFn | None = None,
        require_pointers: bool = True,
        policy: exec_admission.AdmissionPolicy | None = None,
        proposal_fn: ConsolidatorProposalFn | None = None,
        block_id: str | None = None,
        prune: bool = True,
    ) -> dict[str, Any]:
        """Block-end consolidation of executor lesson candidates (B-4, P20).

        Steps: refuse candidates without real, registered evidence pointers; apply the Phase 4b
        admission gate (admit / support / reject); admit through the B2 consolidator; store support
        decisions; fold channel events; prune. Re-applying a candidate id already in the ledger is a
        no-op, and the gate plan for a set of candidate ids is persisted so a resumed commit makes
        the same decisions.
        """
        ledger = self.consolidated_candidates()
        normalized = [self._normalize_candidate(c) for c in candidates]
        replayed = [c.candidate_id for c, _ in normalized if c.candidate_id in ledger]
        # The gate plan is keyed by this commit's candidate set: fresh candidates plus those this same
        # block already ledgered before a crash, so a resumed commit loads the same plan.
        this_block = {c.candidate_id for c, _ in normalized
                      if c.candidate_id in ledger and block_id is not None and (ledger[c.candidate_id] or {}).get("block_id") == block_id}
        store = self.backend.store
        decisions: dict[str, dict[str, Any]] = {}
        intents = self._consolidate_intents()

        def commit(cid: str, rec: dict[str, Any]) -> None:
            decisions[cid] = rec
            ledger[cid] = {**rec, "block_id": block_id}
            self._write_json(self._ledger_path, ledger)

        # 1. Real, resolvable pointers only (no fabricated `ev:{task}:1`).
        gate_pool: list[tuple[LessonCandidate, dict[str, Any]]] = []
        for cand, meta in [(c, m) for c, m in normalized if c.candidate_id not in ledger or c.candidate_id in this_block]:
            missing = [s.pointer_id for s in cand.sources if not store.has_pointer(s.pointer_id)]
            if not cand.sources or (require_pointers and missing):
                if cand.candidate_id not in ledger:
                    commit(cand.candidate_id, {"decision": "reject", "reason": "no evidence pointers"} if not cand.sources
                           else {"decision": "reject", "reason": f"unresolvable pointer(s) {missing}"})
            else:
                gate_pool.append((cand, meta))

        # 2. Phase 4b admission gate, persisted per candidate set (deterministic on resume).
        plan: dict[str, dict[str, Any]] = {}
        if gate_pool:
            plan_key = sha256_text(canonical_json(sorted(c.candidate_id for c, _ in gate_pool)))[:16]
            plan_path = self._plans_dir / f"{plan_key}.json"
            if plan_path.is_file():
                plan = json.loads(plan_path.read_text(encoding="utf-8"))
            else:
                rows = [
                    {
                        "candidate": {
                            "candidate_id": c.candidate_id,
                            "cue": c.cue,
                            "procedure": c.procedure,
                            "task_id": c.task_id,
                        },
                        "failure_class": m.get("failure_class", "unknown"),
                        "cites_failed_check": bool(m.get("cites_failed_check", False)),
                        "task_id": c.task_id,
                    }
                    for c, m in gate_pool
                ]
                active = [
                    {"id": l.envelope.id, "cue": l.cue, "procedure": l.procedure}
                    for l in store.list_lessons(scope=self.scope, active_only=True, include_archived=False)
                ]
                pol = policy if policy is not None else exec_admission.AdmissionPolicy.default(self.profile)
                for d in gate(rows, active, pol):
                    plan[str(d["candidate_id"])] = dict(d)
                self._plans_dir.mkdir(parents=True, exist_ok=True)
                self._write_json(plan_path, plan)

        # 3. Apply: admit through the B2 consolidator; store support decisions. Each admission is
        # preceded by a begin intent (store high-water mark) and followed by its ledger entry.
        cons = LibraryConsolidator(store, proposal_fn=proposal_fn, require_pointers=require_pointers)
        admitted_rev: dict[str, str] = {}
        t = float(record_time)
        for i, (cand, _meta) in enumerate(gate_pool):
            d = plan.get(cand.candidate_id) or {"decision": "reject", "reason": "missing gate decision"}
            if d.get("decision") != "admit":
                continue
            if cand.candidate_id in ledger:  # ledgered by this block before a crash
                rev = (ledger[cand.candidate_id] or {}).get("revision")
                if rev:
                    admitted_rev[cand.candidate_id] = str(rev)
                continue
            order = store_revision_order(store)
            intent = intents.get(cand.candidate_id)
            if intent is not None and intent.get("block_id") == block_id and len(order) > int(intent.get("hwm", len(order))):
                new_ids = order[int(intent["hwm"]):]
                rev = next((r for r in new_ids if store.get_lesson(r) is not None), None)
                rec = {**d, "op": "recovered", "applied": rev is not None, "revision": rev,
                       "reason_store": f"applied before a crash; recovered from {len(new_ids)} store revision(s)", "recovered": True}
            else:
                ti = float(intent["t"]) if intent is not None and intent.get("block_id") == block_id else t + i * 1e-6
                self._append_intent({"candidate_id": cand.candidate_id, "block_id": block_id, "hwm": len(order), "t": ti})
                res = cons.consolidate_candidate(cand, record_time=ti)
                rec = {**d, "op": res.op, "applied": res.applied, "revision": res.created_revision_id, "reason_store": res.reason}
                rev = res.created_revision_id if res.applied else None
            if rec.get("applied") and rev:
                admitted_rev[cand.candidate_id] = str(rev)
                rec["lineage_id"] = self.lineage_id(str(rev))
            commit(cand.candidate_id, rec)
        supported = {(r.get("candidate_id"), r.get("block_id")) for r in self.support_decisions()}
        for cand, _meta in gate_pool:
            d = plan.get(cand.candidate_id) or {"decision": "reject", "reason": "missing gate decision"}
            if d.get("decision") == "admit" or cand.candidate_id in ledger:
                continue
            rec = dict(d)
            if d.get("decision") == "support":
                target = str(d.get("target") or "")
                target_rev = admitted_rev.get(target) or (ledger.get(target) or {}).get("revision") or target
                rec["target_revision"] = target_rev
                rec["target_lineage"] = self.lineage_id(target_rev) if target_rev else ""
                if (cand.candidate_id, block_id) not in supported:
                    self.record_support_decision(
                        {
                            "candidate_id": cand.candidate_id,
                            "task_id": cand.task_id,
                            "decision": "support",
                            "target": target,
                            "target_lineage": rec["target_lineage"],
                            "reason": d.get("reason", ""),
                            "sources": [s.pointer_id for s in cand.sources],
                            "block_id": block_id,
                        }
                    )
            commit(cand.candidate_id, rec)

        # 4. The ledger (idempotency per candidate id) was written after every decision.
        if not self._ledger_path.is_file():
            self._write_json(self._ledger_path, ledger)

        # 5. Fold channel events, then prune.
        folded = self.fold_channels(record_time=t + 1e-3)
        prune_summary = self.prune_block(record_time=t + 2e-3, block_id=block_id, dedup_fn=dedup_fn) if prune else None
        return {
            "block_id": block_id,
            "considered": len(normalized),
            "replayed_noop": replayed,
            "decisions": decisions,
            "admitted": sorted(admitted_rev),
            "supported": sorted(c for c, r in decisions.items() if r.get("decision") == "support"),
            "rejected": sorted(c for c, r in decisions.items() if r.get("decision") == "reject"),
            "folded": folded,
            "prune": prune_summary,
        }

    # ── retrieval ───────────────────────────────────────────────────────────────────────────

    def retrieve_two_phase(
        self,
        query: str,
        *,
        as_of_time: float,
        snapshot_id: str | None = None,
        shortlist_k: int = 12,
        top_k: int = 5,
    ) -> list[MemoryItem]:
        """§B-4 two-phase retrieval: BM25 shortlist, then rerank by heuristic Beta value."""
        shortlist = self.backend.retrieve_as_of(
            query,
            scopes=[self.scope],
            as_of_time=as_of_time,
            top_k=shortlist_k,
            snapshot_id=snapshot_id,
        )
        if not shortlist:
            return []
        max_bm25 = max(it.score for it in shortlist) or 1.0
        reranked: list[tuple[float, MemoryItem]] = []
        for it in shortlist:
            vs = self.values.get(self.lineage_id(it.item_id))
            val_mean = vs.mean if vs is not None else 0.5
            bm25_norm = it.score / max_bm25
            combined = round(0.55 * bm25_norm + 0.45 * val_mean, 6)
            reranked.append(
                (
                    combined,
                    MemoryItem(
                        item_id=it.item_id,
                        scope=it.scope,
                        cue=it.cue,
                        procedure=_bounded_procedure(it.procedure, max_chars=self.max_lesson_chars),
                        score=combined,
                        record_time=it.record_time,
                    ),
                )
            )
        reranked.sort(key=lambda pair: (-pair[0], pair[1].item_id))
        return [it for _, it in reranked[:top_k]]

    def render(self, items: Sequence[MemoryItem], *, max_chars: int = 4000) -> str:
        return self.backend.render(items, max_chars=max_chars)

    # ── pruning ─────────────────────────────────────────────────────────────────────────────

    def _dedup(self, a: LessonRevision, b: LessonRevision, fn: DedupFn | None, cache: dict[str, bool]) -> bool:
        if fn is None:
            return lexical_jaccard_dup(a, b)
        key = sha256_text(
            canonical_json(sorted([[a.cue, a.procedure], [b.cue, b.procedure]])) + _dedup_label(fn)
        )[:24]
        if key not in cache:
            cache[key] = bool(fn(a, b))
        return cache[key]

    def prune_block(
        self,
        *,
        record_time: float,
        block_id: str | None = None,
        dedup_fn: DedupFn | None = None,
    ) -> dict[str, Any]:
        """§B-4 heuristic block-end pruning: fold, decay, length cap, threshold archive, dedup, active cap.

        Idempotent per `block_id` (a second call for the same block returns the stored summary).
        Archived/trimmed entries are reported by stable lineage id.
        """
        pruned = self._read_json(self._pruned_path, {})
        if block_id is not None and block_id in pruned:
            return {**pruned[block_id], "replayed_noop": True}
        fn = dedup_fn if dedup_fn is not None else self._dedup_fn
        self.fold_channels(record_time=record_time)
        self._reconcile_lineages()
        store = self.backend.store

        # 1. Decay all heuristic values gently toward the Beta(1, 1) prior — once per block: the block id
        # is saved with the decayed values (one atomic write), so a resumed prune never decays twice.
        decayed_now = block_id is None or block_id not in self.decayed_blocks
        if decayed_now:
            for vs in self.values.values():
                vs.alpha = round(1.0 + (vs.alpha - 1.0) * self.decay_factor, 4)
                vs.beta = round(1.0 + (vs.beta - 1.0) * self.decay_factor, 4)
            if block_id is not None:
                self.decayed_blocks.append(block_id)

        active = store.list_lessons(scope=self.scope, active_only=True, include_archived=False)
        archived_threshold: list[str] = []
        archived_dedup: list[str] = []
        archived_cap: list[str] = []
        trimmed: list[str] = []
        t_cur = max([record_time] + [l.envelope.record_time for l in active])

        # 2. Per-lesson length cap (new revision; lineage preserved through `supersedes`)
        surviving: list[LessonRevision] = []
        for les in active:
            if len(les.procedure) > self.max_lesson_chars:
                t_cur += 1e-4
                new_id = f"{les.envelope.id.split(':ch:')[0]}:trim:{sha256_text(les.procedure)[:6]}"
                trimmed_les = LessonRevision(
                    envelope=les.envelope.__class__(
                        **{**les.envelope.__dict__, "id": new_id, "record_time": t_cur, "supersedes": les.envelope.id}
                    ),
                    cue=les.cue,
                    procedure=_bounded_procedure(les.procedure, max_chars=self.max_lesson_chars),
                    domain=les.domain,
                    task_type=les.task_type,
                    confidence_cap=les.confidence_cap,
                    judge_only=les.judge_only,
                    forbidden_edit_flags=les.forbidden_edit_flags,
                    is_task_fact=les.is_task_fact,
                    applicability=les.applicability,
                )
                store.update_lesson(les.envelope.id, trimmed_les, require_pointers=False)
                surviving.append(trimmed_les)
                trimmed.append(self.lineage_id(les.envelope.id))
            else:
                surviving.append(les)
        self._lineage_cache = None

        def _archive(les: LessonRevision, tag: str) -> str:
            nonlocal t_cur
            t_cur += 1e-4
            lid = self.lineage_id(les.envelope.id)
            arch_id = f"{les.envelope.id.split(':ch:')[0]}:{tag}:{sha256_text(f'{les.envelope.id}:{t_cur}')[:6]}"
            store.archive_lesson(les.envelope.id, arch_id, record_time=t_cur)
            return lid

        # 3. Archive below value threshold once exposure and application minimums are reached
        kept_after_thresh: list[LessonRevision] = []
        for les in surviving:
            vs = self._get_val(les.envelope.id)
            if (
                vs.exposures >= self.prune_min_exposures
                and vs.applications >= self.prune_min_applications
                and vs.mean < self.prune_value_threshold
            ):
                archived_threshold.append(_archive(les, "prune"))
            else:
                kept_after_thresh.append(les)

        # 4. Deduplication by meaning (keep the higher-value lesson among duplicates)
        cache = dict(self._read_json(self._dedup_cache_path, {}))
        kept_after_thresh.sort(key=lambda l: (-self._get_val(l.envelope.id).mean, l.envelope.record_time, l.envelope.id))
        kept_dedup: list[LessonRevision] = []
        for les in kept_after_thresh:
            if any(self._dedup(les, prior, fn, cache) for prior in kept_dedup):
                archived_dedup.append(_archive(les, "dedup"))
            else:
                kept_dedup.append(les)
        self._write_json(self._dedup_cache_path, cache)

        # 5. Active cap (lowest value first)
        while len(kept_dedup) > self.active_cap:
            victim = kept_dedup.pop()
            archived_cap.append(_archive(victim, "cap"))

        self._lineage_cache = None
        self._save_values()
        summary = {
            "block_id": block_id,
            "active_before": len(active),
            "active_after": len(kept_dedup),
            "trimmed_length": len(trimmed),
            "trimmed": trimmed,
            "archived_threshold": archived_threshold,
            "archived_dedup": archived_dedup,
            "archived_cap": archived_cap,
            "total_pruned": len(archived_threshold) + len(archived_dedup) + len(archived_cap),
            "dedup_method": _dedup_label(fn),
            "value_kind": VALUE_KIND,
            "decay_applied": decayed_now,
        }
        if block_id is not None:
            pruned[block_id] = summary
            self._write_json(self._pruned_path, pruned)
        return summary

    # ── D-5 promotion ───────────────────────────────────────────────────────────────────────

    def find_promotion_candidates(self, *, min_positive_tasks: int = 2) -> list[PromotionCandidate]:
        """D-5: promotion candidates (labelled association) from exec lessons with >= 2 positive tasks."""
        active = self.backend.store.list_lessons(scope=self.scope, active_only=True, include_archived=False)
        promos: list[PromotionCandidate] = []
        for les in active:
            lid = self.lineage_id(les.envelope.id)
            vs = self.values.get(lid)
            if vs is None:
                continue
            if len(vs.positive_tasks) >= min_positive_tasks and vs.mean > 0.5:
                cid = "promo:" + sha256_text(f"{lid}:{sorted(vs.positive_tasks)}")[:12]
                promos.append(
                    PromotionCandidate(
                        candidate_id=cid,
                        source_exec_lesson_id=les.envelope.id,
                        cue=les.cue,
                        procedure=les.procedure,
                        supporting_tasks=tuple(sorted(vs.positive_tasks)),
                        heuristic_value=vs.mean,
                        evidence_label="association",
                        lineage_id=lid,
                        evidence_pointers=tuple(vs.positive_pointers),
                    )
                )
        self._write_json(self._promo_path, [p.to_dict() for p in promos])
        return promos

    def promote_to_improver_library(
        self,
        promos: Sequence[PromotionCandidate],
        *,
        improver_store: KnowledgeStore,
        improver_scope: str,
        record_time: float,
        executor_epoch: str = "unknown",
        domain: str | None = None,
        task_type: str | None = None,
        proposal_fn: ConsolidatorProposalFn | None = None,
        require_pointers: bool = True,
        block_id: str = "",
        repository_of: RepositoryOf | None = None,
        profile: LangProfile | str | None = None,
    ) -> dict[str, Any]:
        """D-5: explicit, evidence-citing promotion into the improver library (`evoh/improve/...`).

        Each promotion becomes a real B2 `LessonCandidate` in the per-repository improver scope
        `evoh/improve/<language>/<repository>` with domain `library_domain(<repository>)`, exactly where the
        reflector files that repository's lessons and where improver retrieval (`retrieve_improver_lessons(...,
        scope=<that scope>, domain=<repository>)`) reads. Given such a scope, its repository is the target (an
        explicit `domain` overrides the derived one). Given the bare `evoh/improve/<language>` scope (a
        mixed-repository stream), each promotion is routed to the repositories of its supporting tasks
        (`repository_of`: task id -> repository, a mapping or a function); a promotion whose repository is unknown is
        refused, never filed where no retrieval reads it. `task_type` defaults to the profile's improver task type.

        Each candidate cites the executor lesson (kind `exec_experience`) plus the evidence pointers of its
        positive uses. Every cited pointer the bank store knows (`run:`/`hid:`/event pointers registered there) is
        registered in the improver store (an existing improver registration wins), so a promotion with grounded
        positive applications is admitted. The loop guard is enforced here: a candidate whose only support is the
        executor lesson itself is refused. Labelled association, never causal. Idempotent per (promotion id,
        improver scope).
        """
        if not improver_scope.startswith(IMPROVE_SCOPE_PREFIX):
            raise ValueError(f"improver scope must start with {IMPROVE_SCOPE_PREFIX!r}: {improver_scope!r}")
        task_type = task_type or _prof(profile).improver_task_type
        scope_repo = improve_scope_repository(improver_scope)

        def repo_of(task_id: str) -> str | None:
            if repository_of is None:
                return None
            got = repository_of(task_id) if callable(repository_of) else repository_of.get(task_id)
            return str(got) if got else None

        promoted: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        to_consolidate: list[LessonCandidate] = []
        bank_store = self.backend.store
        for i, p in enumerate(promos):
            lid = p.lineage_id or self.lineage_id(p.source_exec_lesson_id)
            if scope_repo is not None:
                targets = [(improver_scope, domain or library_domain(scope_repo))]
            else:
                repos = sorted({r for t in p.supporting_tasks if (r := repo_of(t))})
                if not repos:
                    refused.append({"promotion_id": p.candidate_id, "lineage_id": lid, "unresolved": [],
                                    "reason": f"repository unknown: the bare scope {improver_scope!r} is never retrieved; "
                                              "pass `repository_of` for the supporting tasks or a per-repository scope"})
                    continue
                targets = [(f"{improver_scope}/{r}", domain or library_domain(r)) for r in repos]
            exec_ptr = f"exec_lesson:{lid}"
            sources: list[SourcePointer] = [SourcePointer(exec_ptr, "exec_experience", EvidenceClass.T1)]
            unresolved: list[str] = []
            for ptr in p.evidence_pointers:
                # The improver registration wins (a pointer is registered once per store, P1).
                reg = improver_store.get_pointer(ptr) or bank_store.get_pointer(ptr)
                if reg is None:
                    unresolved.append(ptr)
                    continue
                src = SourcePointer(ptr, str(reg["kind"]), EvidenceClass(reg["evidence_class"]))
                if src.pointer_id not in {s.pointer_id for s in sources}:
                    sources.append(src)
            ok, why = check_loop_guard(
                improver_scope=targets[0][0],
                candidate_sources=sources,
                candidate_derived_under=(f"promo:{lid}",),
                exec_lesson_ids=(lid, p.source_exec_lesson_id, exec_ptr),
            )
            if not ok:
                refused.append({"promotion_id": p.candidate_id, "lineage_id": lid, "reason": why, "unresolved": unresolved})
                continue
            registered: list[str] = []
            for s in sources:
                if not improver_store.has_pointer(s.pointer_id):
                    bank_reg = bank_store.get_pointer(s.pointer_id) or {}
                    meta = {"promoted_from": self.scope} if s.kind == "exec_experience" else dict(bank_reg.get("metadata") or {})
                    improver_store.register_pointer(s.pointer_id, kind=s.kind, evidence_class=s.evidence_class, metadata=meta or None)
                    registered.append(s.pointer_id)
            for target_scope, target_domain in targets:
                cand_id = f"{p.candidate_id}@{sha256_text(target_scope)[:8]}"
                to_consolidate.append(
                    LessonCandidate(
                        candidate_id=cand_id,
                        task_id=f"promotion:{lid}",
                        group_id=f"promotion:{lid}",
                        scope=target_scope,
                        cue=p.cue,
                        procedure=p.procedure,
                        domain=target_domain,
                        task_type=task_type,
                        sources=tuple(sources),
                        executor_epoch=executor_epoch,
                        valid_from_commit=None,
                        channels=EvidenceChannels(),
                        derived_under=(f"promo:{lid}", f"evidence_label:{p.evidence_label}"),
                        applicability={"origin": "exec_promotion", "evidence_label": p.evidence_label},
                    )
                )
                promoted.append({"promotion_id": p.candidate_id, "candidate_id": cand_id, "lineage_id": lid, "guard": why,
                                 "unresolved": unresolved, "registered_pointers": registered, "improver_scope": target_scope,
                                 "domain": target_domain})
                registered = []  # registered once, reported on the first target
        cons = (
            consolidate_improver_block(
                to_consolidate,
                store=improver_store,
                record_time=record_time,
                proposal_fn=proposal_fn,
                require_pointers=require_pointers,
                block_id=block_id,
            )
            if to_consolidate
            else {"results": []}
        )
        by_id = {r["candidate_id"]: r for r in cons.get("results", [])}
        for row in promoted:
            row["consolidation"] = by_id.get(row["candidate_id"])
        return {"promoted": promoted, "refused": refused, "evidence_label": "association", "consolidation": cons,
                "improver_scope": improver_scope}


def refold_phase4_store(phase4_memory_dir: Path, dest_dir: Path, *, scope: str | None = None,
                        profile: LangProfile | str | None = None) -> dict[str, Any]:
    """Re-fold a recorded Phase 4 experience store into `ManagedExperienceBank` (Phase 6 L1 gate).

    The recorded store is COPIED into `dest_dir` first and only the copy is opened (opening a store
    takes a lock file and may write index/pointer files). Lessons are replayed under clean §2.3
    channels (nothing recorded at creation), their pointers are re-registered from the recorded
    registry, then heuristic pruning applies (cap <= 24, length cap, dedup) and rendering is checked.
    """
    dest_dir = Path(dest_dir)
    src_copy = dest_dir / "_phase4_source_copy"
    if src_copy.exists():
        shutil.rmtree(src_copy)
    shutil.copytree(Path(phase4_memory_dir), src_copy, ignore=shutil.ignore_patterns(".store.lock", "*.tmp"))
    src = ExplicitStoreBackend(src_copy)
    src_lessons = src.store.list_lessons(scope=scope, active_only=True, include_archived=False)
    eff_scope = scope or (src_lessons[0].envelope.scope if src_lessons else exec_scope(profile))
    bank = ManagedExperienceBank(dest_dir / "bank", scope=eff_scope)
    unresolved = 0
    for les in src_lessons:
        for ptr in les.envelope.sources:
            reg = src.store.get_pointer(ptr.pointer_id)
            if reg is None:
                unresolved += 1
                continue
            if not bank.backend.store.has_pointer(ptr.pointer_id):
                bank.backend.store.register_pointer(
                    ptr.pointer_id, kind=str(reg["kind"]), evidence_class=EvidenceClass(reg["evidence_class"])
                )
    cons = LibraryConsolidator(bank.backend.store, require_pointers=False)
    t0 = 1_700_000_000.0
    admitted = 0
    for idx, les in enumerate(src_lessons):
        cand = LessonCandidate(
            candidate_id=f"refold:{idx:03d}:{sha256_text(les.cue)[:8]}",
            task_id=les.envelope.ancestry_group_ids[0] if les.envelope.ancestry_group_ids else f"p4-{idx}",
            group_id=les.envelope.ancestry_group_ids[0] if les.envelope.ancestry_group_ids else f"grp-p4-{idx}",
            scope=eff_scope,
            cue=les.cue,
            procedure=_bounded_procedure(les.procedure, max_chars=bank.max_lesson_chars),
            domain=les.domain,
            task_type=les.task_type,
            sources=les.envelope.sources,
            executor_epoch=les.envelope.executor_epoch,
            valid_from_commit=les.envelope.valid_from_commit,
            derived_under=les.envelope.derived_under or (les.envelope.executor_epoch, "refold:phase4"),
            channels=EvidenceChannels(),
        )
        res = cons.consolidate_candidate(cand, record_time=t0 + idx)
        if res.applied:
            admitted += 1

    prune_summary = bank.prune_block(record_time=t0 + len(src_lessons) + 10.0, block_id="refold")
    active_after = bank.backend.store.list_lessons(scope=eff_scope, active_only=True, include_archived=False)
    items = [
        MemoryItem(l.envelope.id, l.envelope.scope, l.cue, l.procedure, bank._get_val(l.envelope.id).mean, l.envelope.record_time)
        for l in active_after
    ]
    rendered = bank.render(items, max_chars=4000)
    lineages = {bank.lineage_id(l.envelope.id) for l in active_after}
    return {
        "source_active": len(src_lessons),
        "admitted": admitted,
        "unresolved_source_pointers": unresolved,
        "prune": prune_summary,
        "active_after": len(active_after),
        "distinct_lineages": len(lineages),
        "max_procedure_len": max((len(l.procedure) for l in active_after), default=0),
        "any_creation_harm": any(bool(l.envelope.channels.observed_harm) for l in active_after),
        "any_creation_application": any(l.envelope.channels.application > 0 for l in active_after),
        "render_non_empty": bool(rendered) if active_after else True,
        "rendered_chars": len(rendered),
    }
