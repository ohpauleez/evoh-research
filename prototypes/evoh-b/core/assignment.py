"""Grouped, time-blocked, keyed-random held-out assignment and exposure ledger (§8, P9, P10, P11).

Implements:
1. Task grouping (patch-id, issue/PR, revert/re-apply, normalized-diff cherry-pick, or
   same method/constructor within 30 days; NEVER file-overlap alone).
2. Time blocking (calendar quarters merged to `min_tasks_per_block`, or weekly blocks for daily).
3. Keyed systematic assignment using HMAC-SHA256(secret, group_id) with commit-and-reveal.
4. ExposureLedger enforcing max 3 HOLDOUT exposures, irreversible retirement to DEV, and
   single-use VAULT (P9, P10).
5. Independent minimal executable reference model (`reference_assign_groups`) for
   differential and Hypothesis property-based testing (`.opencode/steering/lfm.md`).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from .records import SplitKind, sha256_json


DEFAULT_SHARES = (0.60, 0.25, 0.15)  # DEV, HOLDOUT, VAULT


@dataclass(frozen=True)
class TaskCandidate:
    """Minimal task metadata required for grouping, time-blocking, and stratified assignment."""

    task_id: str
    repository: str
    presentation: str  # "easy" | "hard"
    band: str          # "trivial" | "band" | "hard"
    timestamp: str     # ISO-8601 UTC (fix commit time or daily session start)
    patch_id: str
    normalized_diff_hash: str
    issue_refs: tuple[str, ...] = ()
    reverts_commit: str | None = None
    commit_sha: str | None = None
    touched_methods: tuple[str, ...] = ()
    touched_files: tuple[str, ...] = ()  # intentionally NOT used for grouping (§8.3.1)

    @property
    def dt(self) -> datetime:
        parsed = datetime.fromisoformat(self.timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class TaskGroup:
    """Unit of assignment (§8.3): tasks linked by duplication or 30-day same-method fixes."""

    group_id: str
    repository: str
    stratum: str
    representative_time: str
    task_ids: tuple[str, ...]
    merge_reasons: tuple[str, ...]


@dataclass(frozen=True)
class GroupAssignment:
    group_id: str
    block_id: str
    stratum: str
    split: SplitKind
    hmac_key_hex: str
    task_ids: tuple[str, ...]
    representative_time: str


@dataclass(frozen=True)
class AssignmentManifest:
    """Committed pre-learning assignment manifest with commit-and-reveal verification (P10)."""

    protocol_id: str
    secret_sha256: str
    custody_mode: str  # "sandboxed" | "detective"
    shares: tuple[float, float, float]
    blocks: tuple[str, ...]
    assignments: tuple[GroupAssignment, ...]
    manifest_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.manifest_sha256:
            payload = {
                "protocol_id": self.protocol_id,
                "secret_sha256": self.secret_sha256,
                "custody_mode": self.custody_mode,
                "shares": list(self.shares),
                "blocks": list(self.blocks),
                "assignments": [{**asdict(a), "split": a.split.value} for a in self.assignments],
            }
            object.__setattr__(self, "manifest_sha256", sha256_json(payload))

    def split_of_group(self, group_id: str) -> SplitKind:
        for item in self.assignments:
            if item.group_id == group_id:
                return item.split
        raise KeyError(f"Unknown group_id: {group_id}")

    def restricted_group_ids(self) -> frozenset[str]:
        return frozenset(
            a.group_id for a in self.assignments if a.split in (SplitKind.HOLDOUT, SplitKind.VAULT)
        )

    def groups_in_split(self, split: SplitKind) -> tuple[GroupAssignment, ...]:
        return tuple(a for a in self.assignments if a.split == split)

    def verify_reveal(self, secret: bytes) -> bool:
        if hashlib.sha256(secret).hexdigest() != self.secret_sha256:
            return False
        for item in self.assignments:
            if compute_group_hmac(secret, item.group_id) != item.hmac_key_hex:
                return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "secret_sha256": self.secret_sha256,
            "custody_mode": self.custody_mode,
            "shares": list(self.shares),
            "blocks": list(self.blocks),
            "assignments": [{**asdict(a), "split": a.split.value} for a in self.assignments],
            "manifest_sha256": self.manifest_sha256,
        }


def compute_group_hmac(secret: bytes, group_id: str) -> str:
    return hmac.new(secret, group_id.encode("utf-8"), hashlib.sha256).hexdigest()


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb
        return True


def group_tasks(
    candidates: Sequence[TaskCandidate],
    *,
    method_window_days: int = 30,
) -> list[TaskGroup]:
    """Group tasks per §8.3.1 without ever merging on file overlap alone."""
    ordered = sorted(candidates, key=lambda c: (c.timestamp, c.task_id))
    n = len(ordered)
    uf = _UnionFind(n)
    reasons: dict[int, set[str]] = defaultdict(set)

    by_patch: dict[str, int] = {}
    by_norm_diff: dict[str, int] = {}
    by_issue: dict[tuple[str, str], int] = {}
    by_commit: dict[tuple[str, str], int] = {}
    by_method: dict[tuple[str, str], list[int]] = defaultdict(list)

    for idx, task in enumerate(ordered):
        if task.patch_id:
            if task.patch_id in by_patch:
                uf.union(by_patch[task.patch_id], idx)
                reasons[uf.find(idx)].add("patch_id")
            else:
                by_patch[task.patch_id] = idx

        if task.normalized_diff_hash:
            if task.normalized_diff_hash in by_norm_diff:
                uf.union(by_norm_diff[task.normalized_diff_hash], idx)
                reasons[uf.find(idx)].add("normalized_diff")
            else:
                by_norm_diff[task.normalized_diff_hash] = idx

        for ref in task.issue_refs:
            key = (task.repository, ref)
            if key in by_issue:
                uf.union(by_issue[key], idx)
                reasons[uf.find(idx)].add("issue_ref")
            else:
                by_issue[key] = idx

        if task.commit_sha:
            by_commit[(task.repository, task.commit_sha)] = idx

        if task.reverts_commit and (task.repository, task.reverts_commit) in by_commit:
            other = by_commit[(task.repository, task.reverts_commit)]
            uf.union(other, idx)
            reasons[uf.find(idx)].add("revert_link")

        for method in task.touched_methods:
            mkey = (task.repository, method)
            for prev_idx in by_method[mkey]:
                delta_days = abs((task.dt - ordered[prev_idx].dt).total_seconds()) / 86400.0
                if delta_days <= method_window_days:
                    uf.union(prev_idx, idx)
                    reasons[uf.find(idx)].add("same_method_30d")
            by_method[mkey].append(idx)

    for idx, task in enumerate(ordered):
        if task.reverts_commit and (task.repository, task.reverts_commit) in by_commit:
            other = by_commit[(task.repository, task.reverts_commit)]
            if uf.union(other, idx):
                reasons[uf.find(idx)].add("revert_link")

    buckets: dict[int, list[TaskCandidate]] = defaultdict(list)
    merged_reasons: dict[int, set[str]] = defaultdict(set)
    for idx, task in enumerate(ordered):
        root = uf.find(idx)
        buckets[root].append(task)
        merged_reasons[root].update(reasons.get(idx, set()))
        merged_reasons[root].update(reasons.get(root, set()))

    groups: list[TaskGroup] = []
    for root, members in buckets.items():
        members.sort(key=lambda c: (c.timestamp, c.task_id))
        rep = members[0]
        task_ids = tuple(m.task_id for m in members)
        gid = f"grp-{hashlib.sha256('|'.join(task_ids).encode('utf-8')).hexdigest()[:12]}"
        # Decision 4: when easy and hard presentations of a commit share a group, make stratum
        # presentation-independent (`multi`) so grouping never depends on presentation sort order.
        presentations = sorted({m.presentation for m in members})
        pres_label = presentations[0] if len(presentations) == 1 else "multi"
        bands = sorted({m.band for m in members})
        band_label = "band" if "band" in bands else ("hard" if "hard" in bands else bands[0])
        stratum = f"{rep.repository}|{pres_label}|{band_label}"
        groups.append(
            TaskGroup(
                group_id=gid,
                repository=rep.repository,
                stratum=stratum,
                representative_time=rep.timestamp,
                task_ids=task_ids,
                merge_reasons=tuple(sorted(merged_reasons[root])) or ("singleton",),
            )
        )
    groups.sort(key=lambda g: (g.representative_time, g.group_id))
    return groups


def _raw_block_key(iso_ts: str, cadence: str) -> str:
    dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    if cadence == "week":
        iso_year, iso_week, _ = dt.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    quarter = (dt.month - 1) // 3 + 1
    return f"{dt.year}-Q{quarter}"


def build_time_blocks(
    groups: Sequence[TaskGroup],
    *,
    cadence: str = "quarter",
    min_tasks_per_block: int = 15,
) -> list[tuple[str, list[TaskGroup]]]:
    by_period: dict[str, list[TaskGroup]] = defaultdict(list)
    for grp in sorted(groups, key=lambda g: (g.representative_time, g.group_id)):
        by_period[_raw_block_key(grp.representative_time, cadence)].append(grp)

    raw_blocks = sorted(by_period.items(), key=lambda kv: kv[0])
    merged: list[tuple[list[str], list[TaskGroup]]] = []
    for period, period_groups in raw_blocks:
        if not merged:
            merged.append(([period], list(period_groups)))
            continue
        prev_periods, prev_groups = merged[-1]
        if sum(len(g.task_ids) for g in prev_groups) < min_tasks_per_block:
            prev_periods.append(period)
            prev_groups.extend(period_groups)
        else:
            merged.append(([period], list(period_groups)))

    if len(merged) > 1:
        last_periods, last_groups = merged[-1]
        if sum(len(g.task_ids) for g in last_groups) < min_tasks_per_block:
            merged[-2][0].extend(last_periods)
            merged[-2][1].extend(last_groups)
            merged.pop()

    return [
        (periods[0] if len(periods) == 1 else f"{periods[0]}..{periods[-1]}", blk_groups)
        for periods, blk_groups in merged
    ]


def _systematic_split_for_rank(rank: int, total: int, shares: tuple[float, float, float]) -> SplitKind:
    dev_share, holdout_share, vault_share = shares
    if abs((dev_share + holdout_share + vault_share) - 1.0) > 1e-6:
        raise ValueError(f"Shares must sum to 1.0, got {shares}")
    pos = (rank + 0.5) / total
    if pos < dev_share:
        return SplitKind.DEV
    if pos < dev_share + holdout_share:
        return SplitKind.HOLDOUT
    return SplitKind.VAULT


def assign_splits(
    groups: Sequence[TaskGroup],
    secret: bytes,
    *,
    protocol_id: str,
    custody_mode: str = "detective",
    cadence: str = "quarter",
    min_tasks_per_block: int = 15,
    shares: tuple[float, float, float] = DEFAULT_SHARES,
) -> AssignmentManifest:
    if not secret:
        raise ValueError("Assignment secret must be non-empty bytes")
    blocks = build_time_blocks(groups, cadence=cadence, min_tasks_per_block=min_tasks_per_block)
    block_ids = tuple(b_id for b_id, _ in blocks)
    assigned: list[GroupAssignment] = []

    for block_id, blk_groups in blocks:
        by_stratum: dict[str, list[TaskGroup]] = defaultdict(list)
        for grp in blk_groups:
            by_stratum[grp.stratum].append(grp)
        for stratum in sorted(by_stratum):
            keyed = sorted(
                ((compute_group_hmac(secret, g.group_id), g) for g in by_stratum[stratum]),
                key=lambda pair: (pair[0], pair[1].group_id),
            )
            total = len(keyed)
            for rank, (key_hex, grp) in enumerate(keyed):
                assigned.append(
                    GroupAssignment(
                        group_id=grp.group_id,
                        block_id=block_id,
                        stratum=stratum,
                        split=_systematic_split_for_rank(rank, total, shares),
                        hmac_key_hex=key_hex,
                        task_ids=grp.task_ids,
                        representative_time=grp.representative_time,
                    )
                )

    assigned.sort(key=lambda a: (a.block_id, a.stratum, a.hmac_key_hex, a.group_id))
    return AssignmentManifest(
        protocol_id=protocol_id,
        secret_sha256=hashlib.sha256(secret).hexdigest(),
        custody_mode=custody_mode,
        shares=shares,
        blocks=block_ids,
        assignments=tuple(assigned),
    )


def reference_assign_groups(
    group_specs: Sequence[tuple[str, str, str]],
    secret: bytes,
    shares: tuple[float, float, float] = DEFAULT_SHARES,
) -> dict[str, SplitKind]:
    """Independent minimal executable reference model for differential/property testing (P10)."""
    dev_s, holdout_s, _ = shares
    buckets: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for gid, bid, stratum in group_specs:
        digest = hmac.new(secret, gid.encode("utf-8"), hashlib.sha256).hexdigest()
        buckets.setdefault((bid, stratum), []).append((digest, gid))
    out: dict[str, SplitKind] = {}
    for key in sorted(buckets):
        items = sorted(buckets[key])
        n = len(items)
        for i, (_, gid) in enumerate(items):
            q = (i + 0.5) / n
            out[gid] = (
                SplitKind.DEV
                if q < dev_s
                else (SplitKind.HOLDOUT if q < dev_s + holdout_s else SplitKind.VAULT)
            )
    return out


def load_heldout_exposure_flags(path: Path) -> frozenset[str]:
    """Group ids flagged in a held-out exposure record (`evoh.heldout_exposure/v1`), for `ExposureLedger`."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != "evoh.heldout_exposure/v1":
        raise ValueError(f"{path}: not an evoh.heldout_exposure/v1 record")
    return frozenset(str(e["group_id"]) for e in data.get("events", ()) if e.get("flag"))


class ExposureViolationError(RuntimeError):
    """Raised on P9/P10 exposure-limit, retirement, or VAULT reuse violations."""


@dataclass(frozen=True)
class ExposureEvent:
    group_id: str
    split: SplitKind
    decision_id: str
    margin_required: float
    observed_delta: float
    accepted: bool
    timestamp: str


class ExposureLedger:
    """Tracks V-class reuse limits (<=3), irreversible retirement to DEV, and single-use VAULT (P9, P10)."""

    def __init__(
        self,
        manifest: AssignmentManifest,
        *,
        max_holdout_exposures: int = 3,
        ledger_path: Path | None = None,
        flagged_groups: Iterable[str] = (),
    ) -> None:
        self.manifest = manifest
        self.max_holdout_exposures = max_holdout_exposures
        self.ledger_path = ledger_path
        # Held-out groups exposed outside an evaluation (e.g. read during development): never used as VAULT/V.
        self.flagged_groups = frozenset(flagged_groups)
        self._events: list[ExposureEvent] = []
        self._retired_to_dev: set[str] = set()
        self._vault_used_groups: set[str] = set()
        self._learner_ingested_groups: set[str] = set()
        if self.ledger_path is not None and Path(self.ledger_path).is_file():
            self._load()

    def _load(self) -> None:
        assert self.ledger_path is not None
        data = json.loads(Path(self.ledger_path).read_text(encoding="utf-8"))
        if data.get("manifest_sha256") != self.manifest.manifest_sha256:
            raise ExposureViolationError(
                f"ExposureLedger manifest mismatch: file={data.get('manifest_sha256')} "
                f"vs active={self.manifest.manifest_sha256}"
            )
        self._retired_to_dev = set(data.get("retired_to_dev", ()))
        self._vault_used_groups = set(data.get("vault_used_groups", ()))
        self._learner_ingested_groups = set(data.get("learner_ingested_groups", ()))
        self._events = [
            ExposureEvent(
                group_id=str(e["group_id"]),
                split=SplitKind(e["split"]),
                decision_id=str(e["decision_id"]),
                margin_required=float(e["margin_required"]),
                observed_delta=float(e["observed_delta"]),
                accepted=bool(e["accepted"]),
                timestamp=str(e["timestamp"]),
            )
            for e in data.get("events", ())
        ]

    def record_learner_ingestion(self, group_id: str) -> None:
        split = self.manifest.split_of_group(group_id)
        if split == SplitKind.VAULT:
            raise ExposureViolationError(f"P1 violation: VAULT group {group_id} cannot enter learner")
        if split == SplitKind.HOLDOUT and group_id not in self._retired_to_dev:
            raise ExposureViolationError(
                f"P1 violation: active HOLDOUT group {group_id} cannot enter learner before retirement"
            )
        self._learner_ingested_groups.add(group_id)
        self._persist()

    def exposures_for(self, group_id: str) -> int:
        return sum(1 for e in self._events if e.group_id == group_id)

    def is_retired(self, group_id: str) -> bool:
        return group_id in self._retired_to_dev

    def record_validation_use(
        self,
        group_id: str,
        *,
        decision_id: str,
        margin_required: float,
        observed_delta: float,
        timestamp: str,
    ) -> ExposureEvent:
        split = self.manifest.split_of_group(group_id)
        if split != SplitKind.HOLDOUT:
            raise ExposureViolationError(f"Group {group_id} is {split.value}, not HOLDOUT")
        if group_id in self._retired_to_dev:
            raise ExposureViolationError(
                f"P9 violation: retired group {group_id} can never return to HOLDOUT"
            )
        if group_id in self._learner_ingested_groups:
            raise ExposureViolationError(
                f"P1/P9 violation: group {group_id} already entered a learner and cannot serve as V"
            )
        current = self.exposures_for(group_id)
        if current >= self.max_holdout_exposures:
            self._retired_to_dev.add(group_id)
            self._persist()
            raise ExposureViolationError(
                f"P9 violation: HOLDOUT group {group_id} reached max {self.max_holdout_exposures} exposures"
            )
        accepted = observed_delta > margin_required
        event = ExposureEvent(
            group_id=group_id,
            split=SplitKind.HOLDOUT,
            decision_id=decision_id,
            margin_required=margin_required,
            observed_delta=observed_delta,
            accepted=accepted,
            timestamp=timestamp,
        )
        self._events.append(event)
        if current + 1 >= self.max_holdout_exposures:
            self._retired_to_dev.add(group_id)
        self._persist()
        return event

    def record_decision_batch(
        self,
        group_ids: Sequence[str],
        *,
        decision_id: str,
        margin_required: float,
        observed_delta: float,
        timestamp: str,
    ) -> list[ExposureEvent]:
        """Record ONE validation exposure per unique HOLDOUT group for a multi-arm decision gate."""
        events: list[ExposureEvent] = []
        for gid in sorted(set(group_ids)):
            events.append(
                self.record_validation_use(
                    gid,
                    decision_id=decision_id,
                    margin_required=margin_required,
                    observed_delta=observed_delta,
                    timestamp=timestamp,
                )
            )
        return events

    def is_vault_used(self, group_id: str) -> bool:
        return group_id in self._vault_used_groups

    def assert_vault_unused(self, group_ids: Sequence[str]) -> None:
        used = sorted({gid for gid in group_ids if gid in self._vault_used_groups})
        if used:
            raise ExposureViolationError(
                f"P10 violation: VAULT group(s) {used} already consumed; final evaluation is strictly single-use"
            )
        flagged = sorted({gid for gid in group_ids if gid in self.flagged_groups})
        if flagged:
            raise ExposureViolationError(
                f"P10 violation: held-out group(s) {flagged} were exposed outside an evaluation (flagged); "
                "they cannot serve as VAULT"
            )

    def record_vault_final_use(
        self,
        group_id: str,
        *,
        decision_id: str,
        observed_delta: float,
        timestamp: str,
    ) -> ExposureEvent:
        split = self.manifest.split_of_group(group_id)
        if split != SplitKind.VAULT:
            raise ExposureViolationError(f"Group {group_id} is {split.value}, not VAULT")
        if group_id in self._vault_used_groups:
            raise ExposureViolationError(
                f"P10 violation: VAULT group {group_id} is single-use and already evaluated"
            )
        self._vault_used_groups.add(group_id)
        event = ExposureEvent(
            group_id=group_id,
            split=SplitKind.VAULT,
            decision_id=decision_id,
            margin_required=0.0,
            observed_delta=observed_delta,
            accepted=True,
            timestamp=timestamp,
        )
        self._events.append(event)
        self._persist()
        return event

    def audit(self) -> dict[str, Any]:
        counts: dict[str, int] = defaultdict(int)
        for ev in self._events:
            counts[ev.group_id] += 1
            if ev.split == SplitKind.HOLDOUT and counts[ev.group_id] > self.max_holdout_exposures:
                raise ExposureViolationError(
                    f"P9 audit failure: {ev.group_id} exposed {counts[ev.group_id]} times"
                )
            if ev.split == SplitKind.VAULT and counts[ev.group_id] > 1:
                raise ExposureViolationError(
                    f"P10 audit failure: VAULT group {ev.group_id} used {counts[ev.group_id]} times"
                )
        return {
            "total_events": len(self._events),
            "retired_holdout_groups": sorted(self._retired_to_dev),
            "vault_used_groups": sorted(self._vault_used_groups),
            "ok": True,
        }

    def _persist(self) -> None:
        if self.ledger_path is None:
            return
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "manifest_sha256": self.manifest.manifest_sha256,
            "max_holdout_exposures": self.max_holdout_exposures,
            "retired_to_dev": sorted(self._retired_to_dev),
            "vault_used_groups": sorted(self._vault_used_groups),
            "learner_ingested_groups": sorted(self._learner_ingested_groups),
            "events": [{**asdict(e), "split": e.split.value} for e in self._events],
        }
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.ledger_path)
