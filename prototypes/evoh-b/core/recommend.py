"""Bounded daily recommendations, with an explicit read-only stream boundary.

Only ``refresh`` discovers sources, and only from roots supplied by the caller.
It copies evidence locally; subsequent selections never open the source stream.
Harness gates and session-task validation are scheduler work (``recommend``
jobs), not a side effect of listing or refreshing recommendations. Gate
replays run outside the recommendations lock and are merged back by row id and
baseline hash. No path in this module calls archive promotion or confirms a
dispatch draft.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import fcntl
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid

from . import gate, gate_insight, harness_tree as HT
from .daily_safety import redact_record

KINDS = ("harness", "daily_memory", "session_task", "stream_lesson", "personal_memory")
# Local computed evidence outranks borrowed stream standing.
LEVEL_RANK = {"non_inferior": 10, "insufficient": 0, "none": 0, "inferior": -10}
_LANGUAGES = ("java", "python", "node", "go", "rust")


class BaselineUnknown(ValueError):
    """The current daily harness cannot be established; harness rows are skipped, others still update."""


def _read(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def _private_write(path: Path, value: Mapping[str, Any]) -> None:
    """All daily recommendation content passes the shared redaction choke point."""
    from .daily import _write_private

    clean = redact_record(value)
    if clean.get("redaction_drop"):
        raise ValueError("recommendation persistence refused: redaction failed")
    _write_private(path, (json.dumps(clean, sort_keys=True, indent=1, allow_nan=False) + "\n").encode())


def read_stream_snapshot(root: Path) -> tuple[Path, dict[str, Any]]:
    """Resolve CURRENT without constructors, recovery, mkdir, lock files or writes.

    ``HarnessArchive`` is intentionally not used: even opening a missing archive
    constructs directories. CURRENT must name a direct immutable version, never
    a traversal, temporary version, or path outside the configured stream.
    Returns the version directory and archive JSON; a plain archive root works.
    """
    base = Path(root).resolve()
    current = base / "state" / "CURRENT"
    if current.is_file():
        name = current.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"v[0-9]+", name):
            raise ValueError("invalid stream CURRENT version")
        version = base / "state" / name
        archive = version / "archive" / "archive.json"
    elif (base / "archive" / "archive.json").is_file():
        version, archive = base, base / "archive" / "archive.json"
    else:
        version, archive = base.parent, base / "archive.json"
    if archive.is_symlink() or not archive.resolve().is_relative_to(base):
        raise ValueError("archive escapes configured stream root")
    return version, _read(archive, {})


def _listed(row: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in ("payload", "insight_receipt", "gate_receipt")}
    if row.get("kind") == "harness":
        # The gate model, level, estimate/bound, MDE, insight and qualification the selection dialog shows.
        out["evidence"] = gate.summary(row.get("evidence"))
        out["insight"] = gate_insight.summary(row.get("insight"))
        qualification = row.get("qualification")
        out["qualification"] = ({k: qualification.get(k) for k in ("status", "reason", "control_called_inferior", "p_inf",
                                                                    "tasks", "qualification_id")}
                                if isinstance(qualification, Mapping) else None)
    return out


def _scope_language(scope: Any) -> str | None:
    """``evoh/exec/<language>`` names a stream lesson's language; generic scopes name none."""
    text = str(scope)
    language = text.removeprefix("evoh/exec/") if text.startswith("evoh/exec/") else None
    return language if language in _LANGUAGES else None


def _rank_lesson(lesson: Any) -> float:
    ch = lesson.envelope.channels
    # Outcome ASSOCIATION is explicitly not a causal effect.
    return (3 * len(ch.intervention_evidence) + len(ch.positive_associations)
            - len(ch.negative_associations) - 3 * len(ch.observed_harm)
            + min(ch.application, 10) / 10 - int(lesson.judge_only))


def _contradictions(store: Any, active: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """Active daily lessons whose revision replaced another session's active procedure.

    The updating session is ``updated_by_session`` (daily distillation keeps the
    owner's ``session_id`` on a cross-session update) or the lesson's own
    session. Shown for review; it does not change retrieval.
    """
    marks: dict[str, dict[str, Any]] = {}
    for lesson in active:
        meta = lesson.applicability_dict()
        updater = meta.get("updated_by_session") or meta.get("session_id")
        prior_id = lesson.envelope.supersedes
        if not updater or not prior_id or "," in str(prior_id):
            continue
        prior = store.get_lesson(str(prior_id))
        prior_meta = prior.applicability_dict() if prior is not None else {}
        if (prior is not None and prior_meta.get("session_id") not in (None, "", updater)
                and prior_meta.get("daily_status") == "active" and prior.procedure != lesson.procedure):
            marks[lesson.envelope.id] = {"kind": "supersedes_other_session", "supersedes": str(prior_id),
                                         "other_session_id": prior_meta["session_id"], "updated_by_session": updater}
    return marks


class RepositoryRecommendations:
    """Repository-local selection journal and evidence-ranked recommendation view.

    ``data`` is ``daily.RepoData``. Optional seams are for integration/tests:
    ``memory_rows(data)`` yields status-bearing daily rows; ``memory_action`` is
    called with (data, item_id, 'active'|'retracted', provenance). A session
    validator must EXECUTE start-state headroom/hidden acceptance and return
    ``{headroom: True, leak_check: True, validation: {valid: True}, ...}``.
    Missing integration never silently certifies evidence.
    """

    def __init__(self, data: Any, *, max_per_kind: int = 5,
                 harness_interval_s: float = 3600, max_new_harness: int = 1,
                 personal_root: Path | None = None,
                 memory_rows: Callable[[Any], Sequence[Mapping[str, Any]]] | None = None,
                 memory_action: Callable[..., Any] | None = None,
                 session_validator: Callable[..., Mapping[str, Any]] | None = None,
                 draft_fn: Callable[..., Any] | None = None,
                 max_session_validations: int = 10,
                 settings: Mapping[str, Any] | None = None) -> None:
        if (not 1 <= max_per_kind <= 100 or not 1 <= max_new_harness <= 100 or harness_interval_s < 0
                or not 1 <= max_session_validations <= 1000):
            raise ValueError("invalid recommendation bounds")
        self.data = data
        self.settings = dict(settings or {})
        self.root = Path(data.root) / "recommendations"
        self.data_root = Path(getattr(data, "data_root", None) or Path(data.root).parent.parent)
        self.personal_root = Path(personal_root or (Path(data.root).parent.parent / "daily" / "personal"))
        self.receipt_key = gate.receipt_key_path(self.data_root)
        self.max_per_kind = max_per_kind
        self.harness_interval_s = harness_interval_s
        self.max_new_harness = max_new_harness
        self.max_session_validations = max_session_validations
        self.memory_rows = memory_rows
        self.memory_action = memory_action
        self.session_validator = session_validator
        self.draft_fn = draft_fn

    @classmethod
    def configured(cls, data: Any, settings: Mapping[str, Any], **kwargs: Any) -> "RepositoryRecommendations":
        """A service with the ``[recommendations]`` bounds, intervals and gate/insight models."""
        return cls(data, max_per_kind=int(settings.get("max_per_kind", 5)),
                   harness_interval_s=float(settings.get("harness_interval_s", 86400)),
                   max_new_harness=int(settings.get("max_new_harness", 1)),
                   max_session_validations=int(settings.get("max_session_validations", 10)), settings=settings, **kwargs)

    def gate_context(self, *, gate_model: str | None = None, gate_profile: str | None = None,
                     execution_identity: Mapping[str, Any] | None = None) -> gate.GateContext:
        return gate.GateContext(root=self.root, receipt_key=self.receipt_key, repository_key=str(self.data.key),
                                gate_model=str(gate_model or self.settings.get("executor_model") or gate.DEFAULT_GATE_MODEL),
                                gate_profile=str(gate_profile or self.settings.get("profile") or gate.DEFAULT_GATE_PROFILE),
                                execution_identity=dict(execution_identity if execution_identity is not None
                                                        else self.settings.get("execution_identity") or {}))

    def insight_settings(self) -> gate_insight.InsightSettings:
        from .profiles import load_repo_config

        return gate_insight.InsightSettings.from_settings(
            self.settings, default_profile=load_repo_config(Path(self.data.repo_root)).profile.value)

    @contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(self.root / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            state = _read(self.root / "state.json", {"schema": "evoh.daily_recommend/v1", "rows": {}, "history": []})
            yield state
            _private_write(self.root / "state.json", state)

    def _event(self, state: dict[str, Any], row: Mapping[str, Any], action: str,
               *, actor: str = "operator", reason: str = "", result: Any = None, now: float | None = None,
               extra: Mapping[str, Any] | None = None) -> None:
        from .daily import _append_jsonl

        event = redact_record({"event_id": "decision-" + uuid.uuid4().hex, "recommendation_id": row["id"],
                               "kind": row["kind"], "action": action, "actor": actor, "reason": reason,
                               "provenance": row.get("provenance", {}), "evidence_digest": gate.digest(row.get("evidence", {})),
                               "result": result, "at": time.time() if now is None else now, **dict(extra or {})})
        if event.get("redaction_drop"):
            raise ValueError("decision redaction failed")
        _append_jsonl(self.root / "decisions.jsonl", event)
        state["rows"][row["id"]] = dict(row)

    def list(self, *, include_decided: bool = False) -> list[dict[str, Any]]:
        """Listing is entirely read-only, including on an uninitialized service."""
        rows = list((_read(self.root / "state.json", {}).get("rows") or {}).values())
        shown = []
        for kind in KINDS:
            pool = [r for r in rows if r["kind"] == kind and
                    (include_decided or r["status"] in ("pending", "admitted"))]
            shown.extend(sorted(pool, key=lambda r: (-r["rank"], r["id"]))[:self.max_per_kind])
        # Tree/lesson payloads and per-replay gate rows stay local, but do not flood RPC/TUI responses.
        daily_model = self.settings.get("insight_model")
        out = [_listed(r) for r in shown]
        for row in out:
            if row["kind"] == "harness":
                gate_model = (row.get("evidence") or {}).get("gate_model")
                row["daily_model"] = daily_model
                row["gate_model_differs"] = bool(gate_model) and (not daily_model or daily_model != gate_model)
        return out

    def _row(self, kind: str, identity: Any, *, rank: float, title: str,
             payload: Mapping[str, Any], provenance: Mapping[str, Any],
             evidence: Mapping[str, Any], now: float) -> dict[str, Any]:
        return {"id": "rec-" + gate.digest([kind, identity])[:24], "kind": kind, "rank": rank, "source_rank": rank,
                "title": title, "status": "pending", "created_at": now,
                "payload": dict(payload), "provenance": dict(provenance), "evidence": dict(evidence)}

    def _current(self) -> dict[str, Any]:
        try:
            return self._current_harness()
        except BaselineUnknown:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise BaselineUnknown(str(exc) if isinstance(exc, ValueError) else f"daily harness unreadable ({type(exc).__name__})") from None

    def _current_harness(self) -> dict[str, Any]:
        settings_path = Path(self.data.repo_root) / ".evoh" / "daily_harness" / "settings.json"
        settings = _read(settings_path, {})
        tree_dir = settings_path.parent / "tree"
        rejected: list[str] = []
        tree = HT.read_tree(HT.EVOH_B_SURFACE, tree_dir, rejected=rejected)
        if rejected:
            raise ValueError("prepared daily tree contains unsafe/off-surface files")
        # write_tree materializes missing always-on components as empty files.
        # They are delivery scaffolding, not part of the evaluated tree hash.
        if "components" in settings:
            declared = set(settings["components"])
            extras = {rel: text for rel, text in tree.items() if rel not in declared}
            if any(text or rel not in HT.EVOH_B_SURFACE.always_on for rel, text in extras.items()):
                raise ValueError("prepared daily tree has undeclared components")
            tree = {rel: text for rel, text in tree.items() if rel in declared}
        if settings.get("tree_fingerprint") and settings["tree_fingerprint"] != HT.tree_fingerprint(tree):
            raise ValueError("prepared daily tree changed; refusing recommendation switch")
        prepared = {"tree": tree, "tree_id": settings.get("tree_id"), "settings": settings,
                    "harness_ref": settings.get("harness_ref", "h0"), "lane_status": settings.get("lane_status", "control:h0"),
                    "experimental": bool(settings.get("experimental")), "warning": settings.get("warning", "")}
        applied = settings.get("applied")
        journal = _read(settings_path.parent.parent / "daily_apply.json", {})
        if journal and (journal.get("phase") != "applied" or not applied):
            raise ValueError("unreconciled harness ownership journal; run daily stop before gate evaluation")
        if not applied:
            # Preparation alone changes no interactive harness behavior. Keep
            # its reversible packaging in history, but NEVER use it as baseline.
            return {"tree": {}, "tree_id": None, "settings": settings, "harness_ref": "h0",
                    "lane_status": "control:h0", "experimental": False, "warning": "",
                    "prepared_only": bool(settings), "prepared": prepared}
        from .daily_install import owned_path
        from .substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

        for rel, expected in (applied.get("sha256") or {}).items():
            path = owned_path(Path(self.data.repo_root), rel)
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("applied harness has user edits or missing files; baseline is unknown")
        agents_record = applied.get("agents_md")
        if agents_record:
            # Locate the block by its markers and body hash, as strip_daily_harness
            # does: team edits above or below the block do not change the baseline.
            agents = owned_path(Path(self.data.repo_root), "AGENTS.md")
            content = agents.read_bytes() if agents.is_file() else b""
            begin, end = AGENTS_BEGIN_MARKER.encode(), AGENTS_END_MARKER.encode()
            start = content.find(begin)
            size = int(agents_record["block_size"])
            block = content[start:start + size] if start >= 0 else b""
            if (content.count(begin) != 1 or content.count(end) != 1 or not size
                    or hashlib.sha256(block).hexdigest() != agents_record["block_sha256"]):
                raise ValueError("applied harness has user edits; baseline is unknown")
        return prepared

    def refresh(self, *, stream_roots: Sequence[Path] = (),
                task_pool: Sequence[Mapping[str, Any]] = (), runner: gate.ReplayRunner | None = None,
                gate_config: gate.GateConfig | None = None,
                gate_model: str | None = None, gate_profile: str | None = None,
                execution_identity: Mapping[str, Any] | None = None,
                insight: gate_insight.InsightSettings | None = None,
                should_stop: Callable[[], bool] | None = None,
                evaluate_gates: bool = False, validate_sessions: bool = False, now: float | None = None,
                language: str | None = None, recommendation_id: str | None = None) -> dict[str, Any]:
        """Discover, rank and locally snapshot sources. Never auto-apply a harness.

        ``evaluate_gates`` and ``validate_sessions`` are scheduler work AFTER
        budget admission (``run_evaluation_job``); operator and RPC refreshes
        only report unvalidated session candidates. Gate, insight and pool
        qualification replays run without the recommendations lock and are
        merged by row id and baseline hash. With no pool/runner a gate records
        level ``none``. The current harness is computed only for harness rows:
        an unknown baseline skips those rows (reported in ``errors``) while
        memory, session and lesson rows update. No scanning of research work
        directories, task roots, or host session stores occurs.
        """
        now = time.time() if now is None else now
        roots = [Path(p).resolve() for p in stream_roots]
        for source in roots:
            # A caller cannot configure a stream as the local write destination.
            if any(p.resolve().is_relative_to(source) for p in (self.root, self.personal_root, Path(self.data.repo_root))):
                raise ValueError("daily write destination overlaps a configured stream")
        discovered: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        baseline: dict[str, Any] = {}

        def current() -> dict[str, Any] | None:
            if "value" not in baseline:
                try:
                    baseline["value"] = self._current()
                except BaselineUnknown as exc:
                    baseline["value"] = None
                    errors.append({"source": "daily_harness", "error_type": "BaselineUnknown", "reason": str(exc)[:200]})
            return baseline["value"]

        for source in roots:
            try:
                version, archive = read_stream_snapshot(source)
                for tid, entry in (archive.get("entries") or {}).items():
                    champion = tid == archive.get("research_champion_id")
                    if not (entry.get("status") == "active" or champion and entry.get("status") == "research"):
                        continue
                    tree = dict(entry.get("tree") or {})
                    from .archive import validate_generic_candidate_tree

                    if not entry.get("validation_passed") or validate_generic_candidate_tree(tree):
                        continue
                    active = current()
                    if active is None:
                        break
                    if tree == active["tree"]:
                        continue
                    row = self._row("harness", [str(source), tid, HT.tree_fingerprint(tree)],
                                    rank=float(entry.get("success_sum") or 0) / max(1, int(entry.get("applications") or 0))
                                         + int(champion), title=f"Harness {tid}",
                                    payload={"tree": tree, "tree_id": tid},
                                    provenance={"stream_root": str(source), "version": str(version),
                                                "tree_id": tid, "research_champion": champion},
                                    evidence={"evidence_level": "none", "status": "none", "reason": "not_evaluated"}, now=now)
                    discovered.append(row)
                discovered.extend(self._stream_lessons(source, version, now, language))
            except (OSError, ValueError, KeyError) as exc:
                errors.append({"source": str(source), "error_type": type(exc).__name__})
        discovered.extend(self._daily_lessons(now))
        cache = dict((_read(self.root / "state.json", {}) or {}).get("session_validations") or {})
        session_rows, session_report, outcomes = self._session_tasks(now, validate=validate_sessions, cache=cache)
        session_report = redact_record(session_report)
        discovered.extend(session_rows)
        discovered.sort(key=lambda r: (-r["rank"], r["id"]))
        work: list[dict[str, Any]] = []
        with self._locked() as state:
            rows = state["rows"]
            validations = state.setdefault("session_validations", {})
            validations.update(outcomes)
            for stale in sorted(validations, key=lambda k: float(validations[k].get("at") or 0))[:max(0, len(validations) - 2000)]:
                del validations[stale]
            daily_current = {r["id"] for r in discovered if r["kind"] == "daily_memory"}
            for old in list(rows.values()):
                if (old["kind"] == "daily_memory" and old["status"] in ("pending", "admitted")
                        and old["id"] not in daily_current):
                    old["status"] = "superseded"
                    self._event(state, old, "superseded", actor="daily_revision", reason="source_no_longer_current", now=now)
            recent = [r for r in rows.values() if r["kind"] == "harness" and now - r["created_at"] < self.harness_interval_s]
            allowance = max(0, self.max_new_harness - len(recent))
            new_by_kind = {kind: 0 for kind in KINDS}
            for row in discovered:
                existing = rows.get(row["id"])
                if existing and existing["status"] in ("selected", "rejected", "retracted", "rolled_back"):
                    continue
                if not existing:
                    if new_by_kind[row["kind"]] >= self.max_per_kind:
                        continue
                    if row["kind"] == "harness":
                        if not allowance:
                            continue
                        allowance -= 1
                    new_by_kind[row["kind"]] += 1
                else:
                    row["created_at"], row["status"] = existing["created_at"], existing["status"]
                    if row["kind"] == "harness":
                        row["evidence"] = existing["evidence"]
                        if existing.get("gate_receipt"):
                            row["gate_receipt"] = existing["gate_receipt"]
                        for field in ("insight", "insight_receipt", "qualification"):
                            if existing.get(field) is not None:
                                row[field] = existing[field]
                    elif row["kind"] == "daily_memory" and row["payload"].get("status") != "active":
                        row["status"] = "pending"
                if row["kind"] == "harness":
                    row["rank"] = row["source_rank"] + LEVEL_RANK.get(str(row["evidence"].get("evidence_level")), 0)
                    active = current()
                    if (evaluate_gates and active is not None and len(work) < self.max_per_kind
                            and (recommendation_id is None or row["id"] == recommendation_id)):
                        work.append({"id": row["id"], "tree": dict(row["payload"]["tree"]),
                                     "tree_id": row["payload"]["tree_id"], "baseline_tree": dict(active["tree"])})
                if row["kind"] == "daily_memory" and row["payload"].get("status") == "active" and row["evidence"].get("grounded"):
                    row["status"] = "admitted"
                    if not existing:
                        self._event(state, row, "auto_admitted", actor="grounded_daily_learning", now=now)
                rows[row["id"]] = row
        gates = self._evaluate_outside_lock(
            work, task_pool=task_pool, runner=runner, gate_config=gate_config,
            context=self.gate_context(gate_model=gate_model, gate_profile=gate_profile, execution_identity=execution_identity),
            insight=insight if insight is not None else self.insight_settings(), should_stop=should_stop,
            now=now) if work else []
        return {"recommendations": self.list(), "errors": errors, "auto_promoted": False,
                "gates": gates, "session_tasks": session_report}

    def _gate_receipt(self, record: Mapping[str, Any]) -> dict[str, Any] | None:
        directory = self.root / "gates" / str(record.get("evidence_key") or "")[:32]
        try:
            stored, receipt = gate.load_evidence(directory)
        except (OSError, ValueError):
            return None
        return receipt if stored == record else None

    def _evaluate_outside_lock(self, work: Sequence[Mapping[str, Any]], *, task_pool: Sequence[Mapping[str, Any]],
                               runner: gate.ReplayRunner | None, gate_config: gate.GateConfig | None,
                               context: gate.GateContext, insight: gate_insight.InsightSettings,
                               should_stop: Callable[[], bool] | None, now: float) -> list[dict[str, Any]]:
        """Run gates, insights and pool qualification without the lock, then merge by row id and baseline hash.

        A row decided meanwhile, a changed candidate tree or a changed current
        harness discards the merge (reported as stale; the evidence stays on disk
        and a later job continues from it).
        """
        cfg = gate_config or gate.GateConfig.from_settings(self.settings.get("gate"))
        evaluated = []
        for item in work:
            record = gate.evaluate(item["tree"], tree_id=item["tree_id"], baseline_tree=item["baseline_tree"],
                                   task_pool=task_pool, runner=runner, context=context, config=cfg,
                                   should_stop=should_stop, now=now)
            receipt = self._gate_receipt(record)
            found: dict[str, Any] = {}
            if record.get("state") == "final":
                try:
                    found["insight"] = gate_insight.run_insight(
                        gate_record=record, tree=item["tree"], baseline_tree=item["baseline_tree"], task_pool=task_pool,
                        runner=runner, context=context, settings=insight, config=cfg, should_stop=should_stop, now=now)
                except ValueError as exc:
                    found["insight"] = {"status": "error", "note": str(exc)[:200]}
                loaded = (gate_insight.load_insight(self.root, found["insight"]["insight_id"])
                          if isinstance(found["insight"], Mapping) and found["insight"].get("insight_id") else None)
                found["insight_receipt"] = loaded[1] if loaded and loaded[0] == found["insight"] else None
            if cfg.pool_qualification and record.get("runs"):
                found["qualification"] = {k: v for k, v in gate.qualify_pool(
                    baseline_tree=item["baseline_tree"], task_pool=task_pool, runner=runner, context=context,
                    config=cfg, should_stop=should_stop).items() if k != "runs"}
            evaluated.append((item, record, receipt, found))
        try:
            baseline_hash: str | None = HT.tree_fingerprint(self._current()["tree"])
        except BaselineUnknown:
            baseline_hash = None
        report = []
        with self._locked() as state:
            for item, record, receipt, found in evaluated:
                row = state["rows"].get(item["id"])
                outcome = {"recommendation_id": item["id"], "gate_evaluation_id": record["gate_evaluation_id"],
                           "evidence_level": record["evidence_level"], "state": record.get("state"),
                           "reason": record["reason"],
                           "insight": gate_insight.summary(found.get("insight")) if found.get("insight") else None,
                           "qualification": (found.get("qualification") or {}).get("status")}
                if row is None or row["kind"] != "harness" or row["status"] != "pending":
                    outcome["merged"] = "stale_row_decided"
                elif HT.tree_fingerprint(dict(row["payload"]["tree"])) != record["tree_hash"]:
                    outcome["merged"] = "stale_candidate_changed"
                elif baseline_hash is None or record["baseline_tree_hash"] != baseline_hash:
                    outcome["merged"] = "stale_baseline_changed"
                else:
                    row["evidence"] = record
                    row["gate_receipt"] = receipt
                    row.update({k: v for k, v in found.items() if v is not None})
                    row["rank"] = row.get("source_rank", row["rank"]) + LEVEL_RANK.get(record["evidence_level"], 0)
                    outcome["merged"] = "merged"
                report.append(outcome)
        return report

    def _stream_lessons(self, source: Path, version: Path, now: float, language: str | None) -> list[dict[str, Any]]:
        from .memory_backend import ReadOnlyKnowledgeStore

        out = []
        for label, store_root in (("executor", version / "experience_bank" / "store"),
                                  ("improver", version / "improver_store")):
            if not store_root.is_dir() or not store_root.resolve().is_relative_to(source):
                continue
            try:
                store = ReadOnlyKnowledgeStore(store_root)
            except FileNotFoundError:
                continue
            for lesson in store.list_lessons(active_only=True, include_archived=False):
                if lesson.is_task_fact or lesson.forbidden_edit_flags:
                    continue
                applicability = lesson.applicability_dict()
                source_language = _scope_language(lesson.envelope.scope)
                if language and source_language and source_language != language:
                    continue
                if language and applicability.get("language") not in (None, "", language):
                    continue
                if applicability.get("repository") not in (None, "", self.data.key, str(self.data.repo_root), Path(self.data.repo_root).name):
                    continue
                # Preserve the source pointer classes; held-out evidence cannot be imported as daily learning.
                if any(str(s.evidence_class) not in ("T0", "T1", "D", "H") for s in lesson.envelope.sources):
                    continue
                out.append(self._row("stream_lesson", [str(source), label, lesson.envelope.id],
                                     rank=_rank_lesson(lesson), title=lesson.cue,
                                     payload={"lesson": lesson.to_dict()},
                                     provenance={"stream_root": str(source), "version": str(version), "store": label,
                                                 "source_item_id": lesson.envelope.id},
                                     evidence={"evidence_classes": sorted({str(s.evidence_class) for s in lesson.envelope.sources}),
                                               "channels": lesson.envelope.channels.to_dict(), "applicability": applicability,
                                               "value_kind": "outcome_association_not_causal"}, now=now))
        return out

    def _allowed_daily_sources(self) -> dict[Path, set[str]]:
        """Non-conflicting direct daily repository backends and their daily scopes."""
        primary = (Path(self.data.root) / "memory").absolute()
        repos = Path(getattr(self.data, "data_root", Path(self.data.root).parent.parent)).resolve() / "repos"
        blocked = {(Path(p) / "memory").resolve() for p in getattr(self.data, "conflicts", ())}
        sources = list(getattr(self.data, "memory_sources", ()))
        blocked.update(Path(s.root).resolve() for s in sources if s.conflict)
        allowed: dict[Path, set[str]] = {}
        for root, scopes in [(primary, (self.data.scope,)), *[(Path(s.root).absolute(), s.scopes) for s in sources if not s.conflict]]:
            resolved = root.resolve()
            # Only direct daily repo backends are writable destinations. Reject
            # aliases into a stream, personal memory, conflict snapshots, or a
            # symlinked store/entries directory, even if a descriptor names one.
            if resolved in blocked or resolved.parent.parent != repos or resolved.name != "memory":
                continue
            if root.is_symlink() or root.parent.is_symlink() or any(p.is_symlink() for p in root.rglob("*")):
                continue
            allowed.setdefault(resolved, set()).update(
                s for s in scopes if isinstance(s, str) and re.fullmatch(r"daily/[^/\\]+", s)
                and s != "daily/personal")
        return allowed

    def _daily_lessons(self, now: float) -> list[dict[str, Any]]:
        from .memory_backend import ReadOnlyKnowledgeStore

        primary = (Path(self.data.root) / "memory").absolute()
        allowed = self._allowed_daily_sources()

        lessons: dict[tuple[Path, str, str], dict[str, Any]] = {}

        def add(value: Mapping[str, Any], root: Path, scope: str) -> None:
            item_id = value.get("item_id") or value.get("candidate_id")
            if root not in allowed or scope not in allowed[root] or not isinstance(item_id, str) or not item_id:
                return
            missing = value.get("status") in (None, "")
            status = "pending" if missing else value["status"]
            if status not in ("pending", "active", "contradicted"):
                return
            lessons[(root, scope, item_id)] = {**value, "item_id": item_id, "status": status,
                "grounded": False if missing else value.get("grounded") is True,
                "unverified": missing or value.get("unverified") is True,
                "source_backend_root": str(root), "source_scope": scope}

        if self.memory_rows is not None:
            for value in self.memory_rows(self.data):
                add(value, Path(value.get("source_backend_root") or primary).resolve(),
                    str(value.get("source_scope") or self.data.scope))
        else:
            for root, scopes in sorted(allowed.items()):
                store_root = root / "store"
                store = ReadOnlyKnowledgeStore(store_root) if store_root.is_dir() else None
                # Retain the status-sidefile seam, but a stored revision is
                # authoritative. A stale sidefile cannot activate a legacy
                # lesson or resurrect a superseded/archived revision.
                side_rows = list((_read(root / "daily_status.json", {}).get("items") or {}).values())
                known = {p.envelope.id for p in store.list_lessons(active_only=False, include_archived=True)} if store and side_rows else set()
                for value in side_rows:
                    if (value.get("item_id") or value.get("candidate_id")) not in known:
                        add(value, root, str(value.get("source_scope") or self.data.scope))
                if store is None:
                    continue
                for scope in sorted(scopes):
                    active = store.list_lessons(scope=scope, active_only=True, include_archived=False)
                    marks = _contradictions(store, active)
                    for lesson in active:
                        meta = lesson.applicability_dict()
                        if meta.get("operator_selected"):
                            continue
                        add({"item_id": lesson.envelope.id, "cue": lesson.cue,
                             "status": meta.get("daily_status"),
                             "grounded": meta.get("grounding") in ("note", "passing_check", "recovery"),
                             "session_id": meta.get("session_id"), "revision": meta.get("capture_revision"),
                             "evidence": [p.pointer_id for p in lesson.envelope.sources],
                             "contradiction": meta.get("contradiction") or marks.get(lesson.envelope.id)}, root, scope)
        out = []
        for (root, scope, item_id), lesson in lessons.items():
            out.append(self._row("daily_memory", ["daily-memory-v1", str(root), scope, item_id, lesson.get("revision")],
                                 rank=(2 if lesson["grounded"] else 0) - (1 if lesson.get("contradiction") else 0),
                                 title=str(lesson.get("cue") or item_id), payload=lesson,
                                 provenance={"item_id": item_id, "session_id": lesson.get("session_id"),
                                             "revision": lesson.get("revision"), "contradiction": lesson.get("contradiction"),
                                             "source_backend_root": str(root), "source_scope": scope},
                                 evidence={"grounded": lesson["grounded"], "status": lesson["status"],
                                           "unverified": lesson["unverified"], "contradiction": lesson.get("contradiction"),
                                           "evidence": lesson.get("evidence", [])}, now=now))
        return out

    def _session_tasks(self, now: float, *, validate: bool,
                       cache: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        """Fail→pass session candidates; validation runs only when ``validate`` (scheduler jobs).

        Sessions are routed through splits before any content is read. Each
        (session, command) gives one candidate, derived with the validator's own
        rule, so reruns do not consume attempts. Outcomes are cached by the
        candidate key; operator and RPC refreshes report uncached candidates as
        pending validation and never execute anything.
        """
        from . import session_tasks
        from .daily import _read_jsonl

        validator = self.session_validator or session_tasks.validate_session_task
        rows: list[dict[str, Any]] = []
        outcomes: dict[str, Any] = {}
        pending: list[dict[str, Any]] = []
        known: list[dict[str, Any]] = []
        validated = 0
        sessions = list(dict.fromkeys(str(s["session_id"]) for s in _read_jsonl(Path(self.data.root) / "splits.jsonl")
                                      if s.get("split") == "DEV" and s.get("session_id")))
        for sid in sessions:
            attempts = 0
            for candidate in session_tasks.candidates(self.data, sid):
                key, command = candidate["key"], candidate["command"]
                summary = {"session_id": sid, "command": command, "key": key}
                if key in cache:
                    known.append({**summary, **{k: cache[key].get(k) for k in ("status", "reason", "recommendation_id")}})
                    continue
                if not validate or attempts >= self.max_per_kind or validated >= self.max_session_validations:
                    pending.append(summary)
                    continue
                attempts += 1
                validated += 1
                failure, success = candidate["failure"], candidate["success"]
                verified = dict(validator(self.data, sid, command=command, failure=failure, success=success))
                outcome = {"status": verified.get("status"), "reason": verified.get("reason"), "session_id": sid,
                           "command": command, "at": now}
                if (verified.get("headroom") is True and verified.get("leak_check") is True
                        and (verified.get("validation") or {}).get("valid") is True and verified.get("start_commit")):
                    row = self._row("session_task", [sid, verified["start_commit"], command], rank=2,
                                    title=f"Session task from {sid}: {command}"[:200],
                                    payload={"session_id": sid, "checks": [command], **verified},
                                    provenance={"session_id": sid, "split": "DEV", "failure": failure.get("event_id"),
                                                "success": success.get("event_id"), "candidate_key": key},
                                    evidence=verified, now=now)
                    rows.append(row)
                    outcome["recommendation_id"] = row["id"]
                outcomes[key] = outcome
                known.append({**summary, **{k: outcome.get(k) for k in ("status", "reason", "recommendation_id")}})
        report = {"validated_now": validated, "pending_validation": pending[:self.max_per_kind * 4],
                  "pending_count": len(pending), "outcomes": known[-self.max_per_kind * 4:],
                  "validation_runs_in": "scheduler recommend job"}
        return rows, report, outcomes

    def _memory_change(self, row: Mapping[str, Any], status: str) -> Any:
        from .memory_backend import ExplicitStoreBackend, ReadOnlyKnowledgeStore

        if row.get("kind") != "daily_memory" or status not in ("active", "retracted"):
            raise ValueError("invalid daily-memory change")
        primary = (Path(self.data.root) / "memory").absolute()
        allowed = self._allowed_daily_sources()
        payload, provenance = row["payload"], row["provenance"]
        for field in ("source_backend_root", "source_scope"):
            if payload.get(field) != provenance.get(field):
                raise ValueError("daily-memory source provenance changed; refresh recommendations")
        root = Path(payload.get("source_backend_root") or primary).resolve()
        scope = payload.get("source_scope") or self.data.scope
        if root not in allowed or scope not in allowed[root]:
            raise ValueError("daily-memory source is not an allowed non-conflicting repository backend")
        if payload.get("source_backend_root"):
            identity = ["daily-memory-v1", str(root), scope, provenance.get("item_id"), provenance.get("revision")]
            expected = "rec-" + gate.digest(["daily_memory", identity])[:24]
            if row["id"] != expected or payload.get("revision") != provenance.get("revision"):
                raise ValueError("daily-memory source namespace changed; refresh recommendations")
        item_id = payload["item_id"]
        original_id = provenance.get("item_id", item_id)
        if status == "active" and item_id != original_id:
            raise ValueError("daily-memory item changed; refresh recommendations")
        # Preserve the callback signature, but bind data.backend/data.scope to
        # the validated source. Old callbacks must not accidentally write a
        # legacy-scope or secondary-store selection to the primary backend.
        if self.memory_action is not None:
            target_data = self.data
            if root != primary.resolve() or scope != self.data.scope:
                from copy import copy
                from .repo_memory import MemorySource

                target_data = copy(self.data)
                target_data.root, target_data.scope = root.parent, scope
                target_data.key = scope.removeprefix("daily/")
                target_data.memory_sources, target_data.conflicts = (MemorySource(root, (scope,)),), ()
                # RepoData.backend is a property; support simple adapter objects
                # that instead carry a backend instance as an attribute, too.
                if "backend" in vars(target_data):
                    target_data.backend = ExplicitStoreBackend(root)
            return self.memory_action(target_data, payload["item_id"], status, provenance)
        # Native applicability-based A1 store adapter. Append a revision; do not
        # overwrite historical evidence or resurrect a superseded correction.
        store_root = root / "store"
        if not store_root.is_dir():
            raise ValueError("daily-memory source store is unavailable; refresh recommendations")
        readonly = ReadOnlyKnowledgeStore(store_root)
        prior = next((p for p in readonly.list_lessons(scope=scope, active_only=True)
                      if p.envelope.id == item_id), None)
        if prior is None:
            raise ValueError("daily lesson has been superseded or retired; refresh recommendations")
        if item_id != original_id and prior.applicability_dict().get("operator_selected") != row["id"]:
            raise ValueError("daily-memory selection revision does not match recommendation")
        backend = self.data.backend if root == primary.resolve() and scope == self.data.scope else ExplicitStoreBackend(root)
        method = getattr(backend, "set_daily_status", None)
        if method is not None:
            return method(item_id, status, provenance=provenance)
        store = backend.store
        now = max(time.time(), prior.envelope.record_time)
        revision_id = item_id + ":operator:" + uuid.uuid4().hex[:12]
        if status == "retracted":
            return {"item_id": store.archive_lesson(item_id, revision_id, record_time=now), "status": status}
        from .records import normalize_applicability

        envelope = replace(prior.envelope, id=revision_id, supersedes=item_id, record_time=now)
        meta = {**prior.applicability_dict(), "daily_status": "active", "operator_selected": row["id"],
                "operator_source_backend_root": str(root), "operator_source_scope": scope}
        store.update_lesson(item_id, replace(prior, envelope=envelope, applicability=normalize_applicability(meta)))
        return {"item_id": revision_id, "status": "active"}

    def select(self, recommendation_id: str, *, actor: str = "operator",
               acknowledge_insufficient: bool = False, acknowledge_gate_model: bool = False) -> dict[str, Any]:
        """Apply one recommendation. Harness rows follow the graded gate (improve-gate-plan.md §6.10):

        a final ``non_inferior`` selects, with ``acknowledge_gate_model`` when the gate
        model differs from the daily (insight) model; a final ``insufficient`` needs
        ``acknowledge_insufficient``; ``inferior``, ``none``, a ``continuing`` record
        and unverifiable evidence refuse. Acknowledgements and the insight id are recorded.
        """
        extra: dict[str, Any] = {}
        with self._locked() as state:
            row = state["rows"][recommendation_id]
            if row["status"] not in ("pending", "admitted"):
                raise ValueError("recommendation has already been decided")
            if row["kind"] == "harness":
                current = self._current()
                record = row["evidence"]
                level = gate.verified_level(record, tree=row["payload"]["tree"], baseline_tree=current["tree"],
                                            receipt=row.get("gate_receipt"), key_path=self.receipt_key)
                if level is None:
                    raise ValueError("harness requires fresh, computed gate evidence with a matching receipt "
                                     "against the current daily harness")
                if level in ("none", "inferior"):
                    raise ValueError(f"gate evidence level is {level!r} ({record.get('reason')}); selection refused")
                if record.get("state") != "final":
                    raise ValueError(f"the gate is still continuing ({record.get('reason')}; next look at "
                                     f"{record.get('next_look_tasks')} tasks); a continuing record cannot be selected. "
                                     "Queue `evoh gate evaluate` to resume it")
                gate_model = str(record.get("gate_model"))
                daily_model = self.settings.get("insight_model")
                models_differ = not daily_model or str(daily_model) != gate_model
                if level == "insufficient" and acknowledge_insufficient is not True:
                    raise ValueError(f"gate evidence level is 'insufficient' ({record.get('reason')}); "
                                     "selecting it needs an explicit acknowledgement (--acknowledge-insufficient)")
                if level == "non_inferior" and models_differ and acknowledge_gate_model is not True:
                    raise ValueError(f"the gate decided under {gate_model}, but the daily model is "
                                     f"{daily_model or 'not configured ([recommendations] insight_model)'}; "
                                     "selecting on gate-model evidence needs --acknowledge-gate-model")
                insight = row.get("insight")
                insight_ok = gate_insight.verify_insight(insight, row.get("insight_receipt"), self.receipt_key)
                extra = {"gate_evidence_level": level, "gate_evaluation_id": record["gate_evaluation_id"],
                         "gate_model": gate_model, "daily_model": daily_model,
                         "acknowledged_insufficient": level == "insufficient",
                         "acknowledged_gate_model": bool(models_differ and (acknowledge_gate_model or level == "insufficient")),
                         "insight_id": insight["insight_id"] if insight_ok else None,
                         "insight_flag": insight.get("flag") if insight_ok else None,
                         "estimate": (record.get("estimate") or {}).get("mean"),
                         "lower_95": (record.get("estimate") or {}).get("lower_95")}
                target = {**row["payload"], "harness_ref": row["payload"]["tree_id"], "lane_status": "operator_selected_daily",
                          "experimental": True, "warning": "Experimental daily harness; not promoted in the stream."}
                history = {"version": len(state["history"]) + 1, "recommendation_id": row["id"],
                           "previous": current, "selected": target, "status": "preparing", "at": time.time(), **extra}
                # Verify the target renders and fits before any recovery intent or file change.
                self._preflight(target, current)
                # Persist the recovery intent before touching applied files.
                state["history"].append(history)
                _private_write(self.root / "state.json", state)
                result = self._switch(target, current)
                history["status"] = "applied"
            elif row["kind"] == "daily_memory":
                result = self._memory_change(row, "active")
                if isinstance(result, Mapping) and result.get("item_id"):
                    row["payload"]["item_id"] = result["item_id"]
            elif row["kind"] == "stream_lesson":
                result = self._import_lesson(row)
            elif row["kind"] == "session_task":
                draft_fn = self.draft_fn
                if draft_fn is None:
                    from .dispatch import draft_dispatch

                    draft_fn = draft_dispatch
                payload = row["payload"]
                snapshot_args: dict[str, Any] = {}
                if self.draft_fn is None:
                    # A live working-tree snapshot would destroy measured start
                    # headroom. The validator must provide the tested start copy.
                    start_workspace = payload.get("start_workspace")
                    if not start_workspace or not Path(start_workspace).is_dir():
                        raise ValueError("session validator must supply its verified start_workspace")
                    if payload.get("start_snapshot"):
                        from .session_tasks import snapshot_start

                        snapshot_args["snapshot_fn"] = lambda repo, target: snapshot_start(payload, target)
                    else:
                        from .dispatch import _working_snapshot

                        snapshot_args["snapshot_fn"] = lambda repo, target: _working_snapshot(Path(start_workspace), target)
                hidden_dir = payload.get("hidden_dir") or payload.get("hidden")
                if hidden_dir:
                    parameters = inspect.signature(draft_fn).parameters
                    if "hidden_dir" in parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
                        snapshot_args["hidden_dir"] = hidden_dir
                    else:
                        raise RuntimeError("dispatch must support freezing hidden_dir before session selection")
                result = draft_fn(self.data, payload["session_id"], str(payload.get("brief") or row["title"]),
                                  checks=payload.get("checks"), acceptance=payload.get("acceptance"),
                                  environment=payload.get("environment"),
                                  source={**row["provenance"], "start_commit": payload["start_commit"],
                                          "hidden_dir": hidden_dir, "hidden_digest": payload.get("hidden_digest"),
                                          "hidden_snapshot": payload.get("hidden_snapshot"),
                                          "headroom_evidence": row["evidence"]}, **snapshot_args)
            else:
                raise ValueError("unknown recommendation kind")
            row["status"] = "selected"
            row["selection_result"] = result
            if extra:
                row["selection"] = extra
            self._event(state, row, "selected", actor=actor, result=result, extra=extra)
        return {"id": recommendation_id, "status": "selected", "result": result, **extra}

    def promote_personal(self, item_id: str, *, language: str | None = None, actor: str = "operator") -> dict[str, Any]:
        """Copy an active repository lesson into personal (cross-repository) memory; the source is unchanged.

        The copy keeps ``language`` as a live applicability filter (the repository's
        language when the lesson has none) and records the source repository.
        """
        from .memory_backend import ReadOnlyKnowledgeStore
        from .records import normalize_applicability
        from .repo_memory import personal_data_root, promote_personal_lesson

        if personal_data_root(self.personal_root.parent.parent) != self.personal_root:
            raise ValueError("personal promotion needs the standard personal memory root")
        found = None
        for root, scopes in self._allowed_daily_sources().items():
            store_root = root / "store"
            if not store_root.is_dir():
                continue
            store = ReadOnlyKnowledgeStore(store_root)
            for scope in sorted(scopes):
                for lesson in store.list_lessons(scope=scope, active_only=True, include_archived=False):
                    if lesson.envelope.id == item_id:
                        found = (root, scope, lesson)
        if found is None:
            raise ValueError("no active repository lesson with that id; see `evoh recommend list --include-decided`")
        root, scope, lesson = found
        meta = lesson.applicability_dict()
        if meta.get("daily_status") != "active":
            raise ValueError("only active (grounded or selected) repository lessons can be promoted to personal memory")
        if language and language != "generic" and not meta.get("language"):
            lesson = replace(lesson, applicability=normalize_applicability({**meta, "language": language}))
        row = self._row("personal_memory", ["personal-memory-v1", str(root), scope, item_id], rank=0,
                        title=str(lesson.cue), payload={"item_id": item_id},
                        provenance={"item_id": item_id, "source_backend_root": str(root), "source_scope": scope,
                                    "repository_key": self.data.key, "session_id": meta.get("session_id")},
                        evidence={"grounding": meta.get("grounding"), "daily_status": meta.get("daily_status"),
                                  "language": lesson.applicability_dict().get("language")}, now=time.time())
        with self._locked() as state:
            existing = state["rows"].get(row["id"])
            if existing and existing["status"] == "selected":
                return {"id": row["id"], "status": "selected", "result": existing["selection_result"]}
            personal_id = promote_personal_lesson(Path(self.data.repo_root), lesson, self.personal_root.parent.parent,
                                                  operator_confirmed=True)
            row["status"] = "selected"
            row["selection_result"] = {"item_id": personal_id, "scope": "daily/personal"}
            self._event(state, row, "promoted_personal", actor=actor, result=row["selection_result"])
        return {"id": row["id"], "status": "selected", "result": row["selection_result"]}

    def reject(self, recommendation_id: str, *, reason: str = "", actor: str = "operator") -> dict[str, Any]:
        with self._locked() as state:
            row = state["rows"][recommendation_id]
            if row["status"] != "pending":
                raise ValueError("only pending recommendations can be rejected; retract active memory instead")
            row["status"] = "rejected"
            self._event(state, row, "rejected", actor=actor, reason=reason)
        return {"id": recommendation_id, "status": "rejected"}

    def retract(self, recommendation_id: str, *, actor: str = "operator", reason: str = "") -> dict[str, Any]:
        with self._locked() as state:
            row = state["rows"][recommendation_id]
            if (row["kind"] not in ("daily_memory", "stream_lesson", "personal_memory")
                    or row["status"] not in ("admitted", "selected")):
                raise ValueError("only active memory can be retracted")
            if row["kind"] == "daily_memory":
                result = self._memory_change(row, "retracted")
            else:
                from .memory_backend import ExplicitStoreBackend

                store = ExplicitStoreBackend(self.personal_root).store
                item_id = row["selection_result"]["item_id"]
                result = store.archive_lesson(item_id, "retract-" + uuid.uuid4().hex, record_time=time.time())
            row["status"] = "retracted"
            self._event(state, row, "retracted", actor=actor, reason=reason, result=result)
        return {"id": recommendation_id, "status": "retracted", "result": result}

    def _import_lesson(self, row: Mapping[str, Any]) -> dict[str, Any]:
        from .memory_backend import ExplicitStoreBackend
        from .records import LessonRevision, normalize_applicability

        source = LessonRevision.from_dict(row["payload"]["lesson"])
        if self.personal_root.resolve().is_relative_to(Path(row["provenance"]["stream_root"]).resolve()):
            raise ValueError("personal import destination overlaps source stream")
        # Content crossing the daily boundary must already be redacted. Do not
        # silently change a procedure while preserving its original evidence.
        if redact_record(source.to_dict()) != source.to_dict():
            raise ValueError("stream lesson needs redaction review before import")
        self.personal_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.personal_root.chmod(0o700)
        backend = ExplicitStoreBackend(self.personal_root)
        item_id = "personal-" + gate.digest([row["id"], row["payload"]["lesson"]])[:24]
        if backend.store.get_lesson(item_id) is not None:
            return {"item_id": item_id, "scope": "daily/personal", "source": row["provenance"]}
        for pointer in source.envelope.sources:
            # Namespaced pointers prevent collisions across independent streams.
            pid = row["id"] + ":" + pointer.pointer_id
            backend.store.register_pointer(pid, kind=pointer.kind, evidence_class=pointer.evidence_class,
                                           metadata={"source_pointer_id": pointer.pointer_id, **row["provenance"]})
        pointers = tuple(replace(p, pointer_id=row["id"] + ":" + p.pointer_id) for p in source.envelope.sources)
        envelope = replace(source.envelope, id=item_id, scope="daily/personal", record_time=time.time(),
                           sources=pointers, supersedes=None, valid_from_commit=None, valid_until_commit=None,
                           derived_under=(*source.envelope.derived_under, row["id"], source.envelope.id))
        meta = source.applicability_dict()
        # Personal selection is a new, explicit daily admission, not a change to
        # stream status. Repository/branch constraints remain SOURCE provenance;
        # keeping them as live constraints silently suppresses cross-repo recall.
        # Language stays a live filter: a Java lesson must not reach Python work.
        for key in ("repository_key", "repository", "dependency_fingerprint", "valid_from_commit"):
            if key in meta:
                meta["source_" + key] = meta.pop(key)
        language = _scope_language(source.envelope.scope)
        if not meta.get("language") and language:
            meta["language"] = language
        meta.update(daily_status="active", memory_level="personal", operator_promoted="true",
                    operator_selected=row["id"], source_lesson_id=source.envelope.id,
                    source_scope=source.envelope.scope)
        backend.store.admit_lesson(replace(source, envelope=envelope, applicability=normalize_applicability(meta)))
        for path in self.personal_root.rglob("*"):
            if not path.is_symlink():
                path.chmod(0o700 if path.is_dir() else 0o600)
        return {"item_id": item_id, "scope": "daily/personal", "source": row["provenance"]}

    def _preflight(self, target: Mapping[str, Any], previous: Mapping[str, Any]) -> None:
        """Prepare and verify the target in a scratch directory before the current harness is touched.

        The target tree must validate, survive a write/read round trip on the
        EvoH-B surface, and deliver no file that already exists in the
        repository except files the current harness owns and will remove.
        """
        from .archive import validate_generic_candidate_tree
        from .daily_install import owned_path
        from .substrate_v2 import AGENTS_BEGIN_MARKER, Install, apply_install_to_workspace

        repo = Path(self.data.repo_root)
        resolved = target["prepared"] if target.get("prepared_only") else target
        tree = dict(resolved.get("tree") or {})
        if not tree:
            return
        problems = validate_generic_candidate_tree(tree)
        if problems:
            raise ValueError(f"target harness failed validation; the current harness was not changed: {problems[:3]}")
        with tempfile.TemporaryDirectory(prefix="evoh-recommend-preflight-") as scratch:
            probe = Path(scratch) / "tree"
            HT.write_tree(HT.EVOH_B_SURFACE, tree, probe, stubs=False)
            rejected: list[str] = []
            back = HT.read_tree(HT.EVOH_B_SURFACE, probe, rejected=rejected)
            if rejected or {rel: text for rel, text in back.items() if rel in tree} != tree:
                raise ValueError("target harness does not round-trip on the daily surface; the current harness was not changed")
            if target.get("prepared_only"):
                return
            workspace = Path(scratch) / "ws"
            apply_install_to_workspace(Install(staging_dir=Path(scratch), fingerprint=HT.tree_fingerprint(tree), tree=tree), workspace)
            delivered = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file())
        applied = (previous.get("settings") or {}).get("applied") or {}
        owned = set(applied.get("sha256") or {})
        for rel in delivered:
            if rel == "AGENTS.md":
                continue
            if owned_path(repo, rel).exists() and rel not in owned:
                raise ValueError(f"target harness would overwrite an existing file ({rel}); the current harness was not changed")
        agents = owned_path(repo, "AGENTS.md")
        if "AGENTS.md" in delivered and agents.is_file():
            blocks = agents.read_bytes().count(AGENTS_BEGIN_MARKER.encode())
            if blocks > (1 if applied.get("agents_md") else 0):
                raise ValueError("AGENTS.md carries an EvoH block that the current harness does not own")

    def _switch(self, target: Mapping[str, Any], previous: Mapping[str, Any]) -> dict[str, Any]:
        from .daily_cli import apply_daily_harness, prepare_daily_harness, stop_daily_harness, strip_daily_harness

        repo = Path(self.data.repo_root)
        self._preflight(target, previous)
        applied = previous.get("settings", {}).get("applied")
        if applied:
            stripped = strip_daily_harness(repo, applied)
            if stripped.get("kept_modified"):
                raise ValueError("daily harness has user edits; retained files prevent switching")
            settings_path = repo / ".evoh" / "daily_harness" / "settings.json"
            settings = _read(settings_path, {})
            settings["applied"] = None
            _private_write(settings_path, settings)
        try:
            if "settings" in target and not target["settings"] and not target.get("tree"):
                # Rolling back the first-ever selection: nothing was prepared
                # before it, so leave no prepared h0 directory or exclude entry.
                stopped = stop_daily_harness(repo)
                if stopped.get("kept_modified"):
                    raise ValueError(f"daily harness files were edited; retained: {stopped['kept_modified'][:5]}")
                return {"tree_id": None, "tree_hash": HT.tree_fingerprint({}), "prepared": None, "applied": None,
                        "stopped": stopped, "auto_promoted": False}
            resolved = target["prepared"] if target.get("prepared_only") else target
            prepared = prepare_daily_harness(repo, resolved)
            applied_new = apply_daily_harness(repo, target["tree"]) if target["tree"] and not target.get("prepared_only") else None
            path = Path(prepared["settings_path"])
            settings = _read(path, {})
            settings["applied"] = applied_new
            settings["auto_promoted"] = False
            _private_write(path, settings)
            return {"tree_id": target.get("tree_id"), "tree_hash": HT.tree_fingerprint(dict(target["tree"])),
                    "prepared": prepared, "applied": applied_new, "auto_promoted": False}
        except BaseException:
            # Best-effort restore through the same safety hooks, never overwrite
            # user files to force rollback. The persisted intent remains inspectable.
            if applied:
                prepared = prepare_daily_harness(repo, previous)
                restored = apply_daily_harness(repo, previous["tree"])
                path = Path(prepared["settings_path"])
                settings = _read(path, {})
                settings["applied"] = restored
                _private_write(path, settings)
            raise

    def rollback(self, *, actor: str = "operator") -> dict[str, Any]:
        with self._locked() as state:
            history = next((h for h in reversed(state["history"]) if h["status"] == "applied"), None)
            if history is None:
                raise ValueError("no applied recommendation to roll back")
            current = self._current()
            if current["tree"] != history["selected"]["tree"]:
                raise ValueError("current harness differs from selected version; refusing rollback")
            result = self._switch(history["previous"], current)
            history["status"] = "rolled_back"
            row = state["rows"][history["recommendation_id"]]
            row["status"] = "rolled_back"
            self._event(state, row, "rolled_back", actor=actor, result=result)
        return {"status": "rolled_back", "result": result}

    def transfer(self, *, all_repositories: bool = True) -> dict[str, Any]:
        """The gate-model / daily-model transfer report (every receipted pair; calibration pairs flagged)."""
        return gate_insight.transfer_report(self.data_root, repository_root=None if all_repositories else self.root)

    def preview(self, *, task_pool: Sequence[Mapping[str, Any]], cap_usd: float | None = None,
                recommendation_id: str | None = None, gate_config: gate.GateConfig | None = None) -> dict[str, Any]:
        """Planned maximum replays and expected cost of the next ``recommend`` job; a warning, never a refusal.

        Gate replays exclude cached baselines and replays already recorded; the
        insight maximum applies only if the gate presents the candidate (or draws
        it for calibration). Costs use this repository's median recorded cost per
        model, else the fallbacks (Luna $0.012, Sol $0.25, Opus $0.75, other $0.25).
        """
        from .ledger import UNKNOWN_COST_ALLOWANCE_USD

        cfg = gate_config or gate.GateConfig.from_settings(self.settings.get("gate"))
        context = self.gate_context()
        insight = self.insight_settings()
        try:
            baseline_tree = self._current()["tree"]
        except BaselineUnknown as exc:
            return {"candidates": [], "error": str(exc)[:200], "warnings": [], "planned_max_replays": 0,
                    "expected_cost_usd": 0.0}
        baseline_hash = HT.tree_fingerprint(baseline_tree)
        rows = [r for r in (_read(self.root / "state.json", {}) or {}).get("rows", {}).values()
                if r.get("kind") == "harness" and r.get("status") == "pending"
                and (not recommendation_id or r["id"] == recommendation_id)][:self.max_per_kind]
        order = gate.pool_order(task_pool, repository_key=context.repository_key, baseline_hash=baseline_hash,
                                limit=max(cfg.looks[-1], insight.tasks))
        gate_tasks = order["tasks"][:cfg.looks[-1]]
        gate_order_digest = gate.digest(order["identities"][:cfg.looks[-1]])
        planned = gate.planned_looks(cfg.looks, len(gate_tasks))
        planned_tasks = gate_tasks[:planned[-1]] if planned else []
        gate_cache = gate.BaselineCache(self.root, baseline_hash=baseline_hash, model=context.gate_model,
                                        profile=context.gate_profile, execution_identity=context.identity,
                                        timeout_s=cfg.timeout_s, step_cap=cfg.step_cap, refs=order["refs"])
        cached = sum(gate_cache.get(t, k) is not None for t in planned_tasks for k in range(cfg.trials))
        gate_cost, gate_basis = gate.expected_cost(context.gate_model, gate.recorded_costs(self.root, context.gate_model))
        insight_cost, insight_basis = (gate.expected_cost(insight.model, gate.recorded_costs(self.root, insight.model))
                                       if insight.model else (0.0, "not_configured"))
        insight_cache = (gate.BaselineCache(self.root, baseline_hash=baseline_hash, model=insight.model,
                                            profile=insight.profile, execution_identity=context.identity,
                                            timeout_s=cfg.timeout_s, step_cap=cfg.step_cap, refs=order["refs"])
                         if insight.model else None)
        insight_tasks = order["tasks"][:insight.tasks]
        insight_cached = (sum(insight_cache.get(t, k) is not None for t in insight_tasks for k in range(insight.trials))
                          if insight_cache else 0)
        candidates, total_runs, total_cost = [], 0, 0.0
        qualification_runs = len(planned_tasks) if cfg.pool_qualification else 0
        if qualification_runs:
            qkey, _ = gate.qualification_key(order_digest=gate_order_digest, context=context,
                                             baseline_hash=baseline_hash, cfg=cfg)
            stored = gate._read_record(self.root / "qualification" / qkey[:32] / "record.json")
            if stored is not None and stored.get("status") == "final":
                qualification_runs = 0
            else:
                qualification_runs = max(0, qualification_runs - len(gate.read_jsonl(
                    self.root / "qualification" / qkey[:32] / "runs.jsonl")))
        for row in rows:
            candidate_hash = HT.tree_fingerprint(dict(row["payload"]["tree"]))
            key = gate.digest(gate.evidence_key_parts(
                candidate_hash=candidate_hash, baseline_hash=baseline_hash, gate_model=context.gate_model,
                gate_profile=context.gate_profile, execution_identity=context.identity,
                order_digest=gate_order_digest, config_digest=gate.digest(cfg.to_dict())))
            directory = self.root / "gates" / key[:32]
            final = gate._final_record(directory, key)
            # Rows already recorded; a baseline row whose slot is cached is already counted in `cached`.
            existing = sum(1 for r in gate.read_jsonl(directory / "runs.jsonl")
                           if r.get("arm") != "baseline" or gate_cache.get(str(r.get("task_id")), r.get("trial")) is None)
            gate_runs = 0 if final else gate.planned_replays(cfg=cfg, pool_size=len(gate_tasks),
                                                            cached_baseline_slots=cached, existing_rows=existing)
            insight_runs = (max(0, len(insight_tasks) * insight.trials * 2 - insight_cached)
                            if insight.model and insight.enabled else 0)
            if final is not None and insight_runs:
                # A final gate's insight is due only if presented or drawn for calibration, and only once.
                if gate_insight.insight_purpose(final, insight) is None:
                    insight_runs = 0
                else:
                    ikey, _ = gate_insight.insight_key(gate_record=final, identities=order["identities"],
                                                       settings=insight, context=context, cfg=cfg)
                    stored_insight = gate._read_record(self.root / "insights" / ikey[:32] / "record.json")
                    if stored_insight is not None and stored_insight.get("status") in ("final", "skipped"):
                        insight_runs = 0
            cost = gate_runs * gate_cost + qualification_runs * gate_cost
            candidates.append({"recommendation_id": row["id"], "tree_id": row["payload"].get("tree_id"),
                               "gate_final": final is not None, "gate_max_replays": gate_runs,
                               "gate_expected_cost_usd": round(gate_runs * gate_cost, 4),
                               "insight_max_replays_if_due": insight_runs,
                               "insight_expected_cost_usd_if_due": round(insight_runs * insight_cost, 4),
                               "qualification_replays": qualification_runs})
            total_runs += gate_runs + qualification_runs
            total_cost += cost
            qualification_runs = 0  # one qualification per pool order, not per candidate
        insight_max = sum(c["insight_expected_cost_usd_if_due"] for c in candidates)
        out = {"gate_model": context.gate_model, "gate_profile": context.gate_profile,
               "insight_model": insight.model, "insight_profile": insight.profile,
               "per_replay_usd": {"gate": gate_cost, "gate_basis": gate_basis, "insight": insight_cost,
                                  "insight_basis": insight_basis},
               "pool_tasks": len(gate_tasks), "planned_looks": planned, "trials": cfg.trials,
               "candidates": candidates, "planned_max_replays": total_runs,
               "expected_cost_usd": round(total_cost, 4), "insight_expected_cost_usd_if_due": round(insight_max, 4),
               "expected_hours": round(total_runs * 3 / 60, 2),
               "replay_headroom_usd": UNKNOWN_COST_ALLOWANCE_USD, "warnings": []}
        if not gate_tasks or not planned:
            out["warnings"].append(f"the DEV pool has {len(gate_tasks)} tasks; the first look needs {cfg.looks[0]} "
                                   "(the gate records level none)")
        if cap_usd is not None and cap_usd < total_cost + insight_max:
            out["warnings"].append(f"the cap ${cap_usd:.2f} is below the planned maximum ${total_cost + insight_max:.2f}; "
                                   "the evaluation stops at the budget and resumes in a later job")
        return out


def configured_dev_pool(settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Manifest-first task routing. Never inspect a non-DEV bundle, even to classify it."""
    from .user_manifest import load_split_index

    manifests = [Path(p) for p in settings.get("manifests", [])]
    roots = [Path(p) for p in settings.get("task_roots", [])]
    if not manifests or not roots:
        return []
    index = load_split_index(manifests)
    pool = []
    for tid, info in sorted(index.infos.items()):
        if str(info.split) != "DEV" or tid in index.excluded:
            continue
        if Path(tid).name != tid or tid in (".", ".."):
            raise ValueError("task id is not a direct bundle name")
        for root in roots:
            bundle = root / tid
            if not bundle.is_symlink() and bundle.is_dir():
                row = {"task_id": tid, "split": "DEV", "group_id": info.group_id,
                       "bundle": str(bundle.resolve()), "manifest": index.origin[tid]}
                # The gate's pool order interleaves repositories; this DEV bundle is already routed.
                row["repository"] = _bundle_repository(bundle)
                pool.append(row)
                break
    return pool


def _bundle_repository(bundle: Path) -> str | None:
    path = bundle / "task.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("repository")
    except (OSError, ValueError, AttributeError):
        return None
    return str(value) if isinstance(value, str) and value else None


def run_evaluation_job(payload: Mapping[str, Any], *, cap_usd: float,
                       runner: gate.ReplayRunner | None = None,
                       settings: Mapping[str, Any] | None = None,
                       spend_guard: Callable[..., Any] | None = None,
                       should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Scheduler-owned evaluation only. Never selects, promotes or starts a dispatch.

    One ``recommend`` job continues each eligible gate (looks fixed in advance),
    then its daily-model insight and the cached pool qualification, all within
    this job's cap. The scheduler must supply a trusted budgeted runner (usually
    ``gate.LauncherReplayRunner``); queue JSON cannot supply executable Python or
    self-certified gate evidence. Without one, gate records have level ``none``.
    A replay needs ``UNKNOWN_COST_ALLOWANCE_USD`` of headroom and is charged its
    real cost; the first refusal stops the job's replays and leaves the gate
    ``continuing`` for a later job. Jobs without a recommendation id also
    validate pending session-task candidates.
    """
    from .daily import RepoData
    from .ledger import UNKNOWN_COST_ALLOWANCE_USD

    if isinstance(cap_usd, bool) or not math.isfinite(cap_usd) or cap_usd <= 0:
        raise ValueError("evaluation job requires a positive finite scheduler cap")
    repo = Path(str(payload["repo"]))
    data = RepoData(repo, Path(payload["data_root"]) if payload.get("data_root") else None)
    if settings is None:
        from .config import load_config

        settings = load_config(cwd=repo).section("recommendations")
    if runner is None and spend_guard is not None:
        runner = gate.configured_launcher_runner(settings, spend_guard=spend_guard)
    pool = configured_dev_pool(settings)
    spent = 0.0
    refused = 0
    exhausted = False

    def bounded(request: gate.ReplayRequest) -> Mapping[str, Any]:
        nonlocal spent, refused, exhausted
        if exhausted:
            refused += 1
            raise gate.BudgetExhausted("recommendation job budget already exhausted")
        if spend_guard is not None:
            from .pilot import SpendCapReached

            try:
                spend_guard("recommendation_replay", request.run_id)
            except SpendCapReached:
                refused += 1
                exhausted = True
                raise gate.BudgetExhausted("scheduler spend guard refused the replay") from None
        if spent + UNKNOWN_COST_ALLOWANCE_USD > cap_usd:
            refused += 1
            exhausted = True
            raise gate.BudgetExhausted("recommendation job allowance exhausted")
        try:
            result = dict(runner(request))  # type: ignore[misc]
        except BaseException:
            spent += UNKNOWN_COST_ALLOWANCE_USD
            raise
        cost = result.get("cost_usd")
        known = (isinstance(cost, (int, float)) and not isinstance(cost, bool)
                 and math.isfinite(cost) and cost >= 0)
        spent += float(cost) if known else UNKNOWN_COST_ALLOWANCE_USD
        if spent > cap_usd:
            # The replay happened and is kept as evidence; nothing further runs in this job.
            exhausted = True
        return result

    config = gate.GateConfig.from_settings(settings.get("gate"))
    service = RepositoryRecommendations.configured(data, settings)
    from .repo_memory import infer_language

    language = infer_language(repo)
    # Session-task validation is part of every whole-repository evaluation job;
    # a job for one recommendation id evaluates only that row.
    result = service.refresh(stream_roots=settings.get("stream_roots") or [], task_pool=pool,
                             runner=bounded if runner is not None else None, evaluate_gates=True,
                             validate_sessions=not payload.get("recommendation_id"),
                             language=None if language == "generic" else language,
                             gate_config=config, should_stop=should_stop,
                             recommendation_id=payload.get("recommendation_id") or None)
    if spend_guard is not None and callable(getattr(spend_guard, "spent", None)):
        # A real ledger also counts program/RLM subcalls and timed-out episodes;
        # the outer RunView cost alone is not authoritative for those.
        spent = max(spent, float(spend_guard.spent()))
    # A budget stop is resumable evidence (a continuing gate), not a failed job.
    return {**result, "spend_usd": round(spent, 6), "refused_budget": refused, "budget_exhausted": exhausted,
            "runner_configured": runner is not None,
            "status": "failed" if spent > cap_usd + UNKNOWN_COST_ALLOWANCE_USD + 1e-9 else "evaluated"}


def scheduler_handler(job: Mapping[str, Any], context: Any) -> Mapping[str, Any]:
    """B4 production handler. A trusted host may attach ``recommend_runner`` to context.

    No configured runner is a visible evidence gap, never a successful gate.
    Context/payload are deliberately separate: queued data cannot import code.
    """
    from .config import load_config

    settings = load_config(cwd=Path(job["payload"]["repo"])).section("recommendations")
    runner = getattr(context, "recommend_runner", None)
    if runner is None and settings.get("replay_enabled") is True:
        runner = gate.configured_launcher_runner(settings, spend_guard=context.spend_guard)
    scheduler = getattr(context, "scheduler", None)

    def should_stop() -> bool:
        # A scheduler stop or cancel ends the job's replays; the gate stays continuing and resumable.
        if scheduler is None:
            return False
        cancelled = getattr(scheduler, "_cancel_requested", None)
        return bool(scheduler.stop_requested() or (callable(cancelled) and cancelled(job.get("id"))))

    return run_evaluation_job(job["payload"], cap_usd=context.cap_usd, settings=settings, should_stop=should_stop,
                              runner=runner, spend_guard=context.spend_guard if runner is not None else None)
