"""Zero-spend tests for the task assignment manifest (grouping, per-source rules, keyed ranks, reveal)."""
from __future__ import annotations

from core.p_assign import PoolTask, build_manifest, verify_manifest

SECRET = b"s" * 32


def _t(tid: str, source: str, ts: str, *, band: str | None = "band", methods: tuple[str, ...] = (), patch: str = "") -> PoolTask:
    return PoolTask(task_id=tid, source=source, timestamp=ts, band=band, root="/r", patch_id=patch or tid,
                    normalized_diff_hash=tid, touched_methods=methods)


def test_rules_per_source_and_reveal() -> None:
    pool = [_t(f"raf{i}", "raf", f"2024-0{i + 1}-01T00:00:00+00:00", methods=(f"A#m{i}",)) for i in range(6)]
    pool += [_t(f"fault{i}", "fault", "2026-01-01T00:00:00+00:00", methods=(f"B#m{i}",)) for i in range(8)]
    pool += [_t("lp1", "logprof", "2026-02-01T00:00:00+00:00"), _t("pilot1", "pilot", "2025-01-01T00:00:00+00:00")]
    m = build_manifest(pool, SECRET, raf_holdout=2, raf_vault=1, fault_holdout=3, fault_vault=1)
    split = {t: r["split"] for r in m["assignments"] for t in r["task_ids"]}
    assert split["lp1"] == "DEV" and split["pilot1"] == "DEV"
    # Reverse-applied fixes: the latest by time are HOLDOUT, then VAULT; the earliest stay DEV.
    assert [split[f"raf{i}"] for i in range(6)] == ["DEV", "DEV", "DEV", "VAULT", "HOLDOUT", "HOLDOUT"]
    assert sum(split[f"fault{i}"] == "HOLDOUT" for i in range(8)) == 3 and sum(split[f"fault{i}"] == "VAULT" for i in range(8)) == 1
    assert verify_manifest(m, SECRET) and not verify_manifest(m, b"x" * 32)
    m2 = build_manifest(pool, SECRET, raf_holdout=2, raf_vault=1, fault_holdout=3, fault_vault=1)
    assert m2["manifest_sha256"] == m["manifest_sha256"]  # deterministic


def test_same_method_groups_across_sources_and_restrictive_source_wins() -> None:
    pool = [_t("raf1", "raf", "2024-01-01T00:00:00+00:00", methods=("A#x",)),
            _t("fault1", "fault", "2026-06-01T00:00:00+00:00", methods=("A#x",)),
            _t("pilotA", "pilot", "2025-01-01T00:00:00+00:00", methods=("C#y",)),
            _t("fault2", "fault", "2026-06-01T00:00:00+00:00", methods=("C#y",))]
    m = build_manifest(pool, SECRET, raf_holdout=1, raf_vault=0, fault_holdout=1, fault_vault=0)
    groups = {tuple(sorted(r["task_ids"])): r for r in m["assignments"]}
    assert ("fault1", "raf1") in groups and ("fault2", "pilotA") in groups  # same method, years apart
    assert groups[("fault2", "pilotA")]["split"] == "DEV" and groups[("fault2", "pilotA")]["source"] == "pilot"


def test_holdout_prefers_band_or_hard() -> None:
    pool = [_t(f"f{i}", "fault", "2026-01-01T00:00:00+00:00", band="trivial" if i % 2 else "hard", methods=(f"M#{i}",)) for i in range(10)]
    m = build_manifest(pool, SECRET, raf_holdout=0, raf_vault=0, fault_holdout=4, fault_vault=0)
    assert m["holdout_band_or_hard_share"] == 1.0
