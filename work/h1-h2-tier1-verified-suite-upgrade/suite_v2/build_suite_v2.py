#!/usr/bin/env python3
"""Build all 108 Nagini 1.3.1-native Tier-1 v2 episodes (36 DEV / 48 HOLDOUT / 24 VAULT),
strictly DEV-only `dev_oracle_hints.json` (36 keys), exact Williams 2k=10 stream manifests,
and SHA-256-sealed `suite_v2/manifest.json`."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
SUITE_DIR = ITEM_DIR / "suite_v2"

if str(ITEM_DIR) not in sys.path:
    sys.path.insert(0, str(ITEM_DIR))

from suite_v2.families import build_all_episodes  # noqa: E402


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def williams_2k_orders(families: list[str]) -> list[list[str]]:
    """Exact Williams (1949) 2k carryover-balanced design for odd k = 5 families (10 sequences)."""
    k = len(families)
    assert k == 5
    # Standard Williams 10-sequence design for k=5 (exact 2x position & exact 2x ordered-pair carryover balance)
    base_idx = [
        [0, 1, 4, 2, 3],
        [1, 2, 0, 3, 4],
        [2, 3, 1, 4, 0],
        [3, 4, 2, 0, 1],
        [4, 0, 3, 1, 2],
    ]
    rev_idx = [list(reversed(row)) for row in base_idx]
    return [[families[i] for i in row] for row in (base_idx + rev_idx)]


def build_round_robin_stream(
    split_eps: list[dict[str, Any]],
    fam_order: list[str],
) -> tuple[list[str], int]:
    """Place Round-1 anchors at slots 0..4, mid-stream episodes interleaved respecting `depends_on`,
    all 5 `retention_reprobe` episodes at the end of F1-F5 in identical order, and F6 strictly last."""
    by_fam: dict[str, list[dict[str, Any]]] = {}
    for e in split_eps:
        by_fam.setdefault(e["family"], []).append(e)
    for f in by_fam:
        by_fam[f].sort(key=lambda x: (int(x["round_hint"]), x["episode_id"]))

    anchors: list[str] = []
    mid_queues: dict[str, list[str]] = {}
    reprobes: list[str] = []
    for f in fam_order:
        f_eps = by_fam[f]
        rep = [e for e in f_eps if e["episode_type"] == "retention_reprobe"]
        non_rep = [e for e in f_eps if e["episode_type"] != "retention_reprobe"]
        assert len(rep) == 1
        anchors.append(non_rep[0]["episode_id"])
        mid_queues[f] = [e["episode_id"] for e in non_rep[1:]]
        reprobes.append(rep[0]["episode_id"])

    mid_flat: list[str] = []
    max_q = max(len(q) for q in mid_queues.values())
    for r in range(max_q):
        for f in fam_order:
            if r < len(mid_queues[f]):
                mid_flat.append(mid_queues[f][r])

    f6_ids = [e["episode_id"] for e in by_fam["fluxcache"]]
    seq = anchors + mid_flat + reprobes + f6_ids
    f6_fork_slot = len(anchors) + len(mid_flat) + len(reprobes)
    return seq, f6_fork_slot


def main() -> None:
    # Clean previous materialized episode trees before rebuilding deterministically
    for sub in ("episodes", "oracles", "reference_patches", "streams"):
        d = SUITE_DIR / sub
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    raw_eps = build_all_episodes()
    assert len(raw_eps) == 108, f"Expected 108 episodes, got {len(raw_eps)}"

    manifest_entries: list[dict[str, Any]] = []
    dev_hints: dict[str, str] = {}

    for ep in raw_eps:
        eid = ep["episode_id"]
        fam = ep["family"]
        split = ep["split"]
        s_low = split.lower()

        st_dir = SUITE_DIR / "episodes" / s_low / eid / "starter"
        or_dir = SUITE_DIR / "oracles" / s_low / eid
        rp_dir = SUITE_DIR / "reference_patches" / s_low / eid
        for d in (st_dir / fam, or_dir, rp_dir):
            d.mkdir(parents=True, exist_ok=True)

        (st_dir / fam / "__init__.py").write_text("", encoding="utf-8")
        (st_dir / ep["module_rel"]).write_text(ep["starter_src"], encoding="utf-8")
        (st_dir / "test_visible.py").write_text(ep["visible_test_src"], encoding="utf-8")

        oracle_path = or_dir / "test_oracle.py"
        oracle_path.write_text(ep["oracle_test_src"], encoding="utf-8")

        harness_rel: str | None = None
        harness_sha: str | None = None
        if ep.get("contract_harness_src"):
            hpath = or_dir / "test_family_contract.py"
            hpath.write_text(ep["contract_harness_src"], encoding="utf-8")
            harness_rel = str(hpath.relative_to(ITEM_DIR))
            harness_sha = sha256_file(hpath)

        patch_obj: dict[str, Any] = {
            "episode_id": eid,
            "gold_files": {ep["module_rel"]: ep["gold_src"]},
        }
        if ep.get("distractor_kind") and ep.get("distractor_src"):
            patch_obj["distractor_kind"] = ep["distractor_kind"]
            patch_obj["distractor_files"] = {ep["module_rel"]: ep["distractor_src"]}
        patch_path = rp_dir / "patch.json"
        patch_path.write_text(json.dumps(patch_obj, indent=2), encoding="utf-8")

        starter_shas = {
            str(p.relative_to(st_dir)): sha256_file(p)
            for p in sorted(st_dir.rglob("*"))
            if p.is_file()
        }

        if split == "DEV":
            assert ep["dev_hint"] is not None
            dev_hints[eid] = ep["dev_hint"]

        manifest_entries.append(
            {
                "episode_id": eid,
                "task_id": ep["task_id"],
                "family": fam,
                "split": split,
                "episode_type": ep["episode_type"],
                "era": ep["era"],
                "round_hint": ep["round_hint"],
                "depends_on": ep["depends_on"],
                "contract_mode": ep["contract_mode"],
                "task_brief": ep["task_brief"],
                "forbidden_brief_tokens": ep["forbidden_brief_tokens"],
                "starter_dir": str(st_dir.relative_to(ITEM_DIR)),
                "oracle_file": str(oracle_path.relative_to(ITEM_DIR)),
                "contract_harness_file": harness_rel,
                "contract_harness_sha256": harness_sha,
                "patch_file": str(patch_path.relative_to(ITEM_DIR)),
                "package_source_allowlist": [f"{fam}/**/*.py"],
                "nagini_verify_targets": [ep["module_rel"]],
                "expected_oracle_test_count": ep["expected_oracle_test_count"],
                "authoritative_facts": ep["authoritative_facts"],
                "distractor_kind": ep["distractor_kind"],
                "starter_sha256": starter_shas,
                "oracle_sha256": sha256_file(oracle_path),
                "patch_sha256": sha256_file(patch_path),
            }
        )

    assert len(dev_hints) == 36
    (SUITE_DIR / "dev_oracle_hints.json").write_text(
        json.dumps({"schema": "evoh.v2.dev_oracle_hints/v1", "count": len(dev_hints), "hints": dev_hints}, indent=2),
        encoding="utf-8",
    )

    early_fams = ["ledgerflow", "schedgrid", "queryloom", "wirepack", "policyvault"]
    w_orders = williams_2k_orders(early_fams)

    # 1. Item 3 DEV F1-F5 fixed-bank stream (30 eps, F6 excluded)
    dev_f1_f5 = [e for e in manifest_entries if e["split"] == "DEV" and e["family"] != "fluxcache"]
    dev_seq_full, _ = build_round_robin_stream(
        [e for e in manifest_entries if e["split"] == "DEV"],
        ["ledgerflow", "schedgrid", "policyvault", "queryloom", "wirepack"],
    )
    dev_30 = [eid for eid in dev_seq_full if not eid.startswith("f6_")]
    assert len(dev_30) == 30
    (SUITE_DIR / "streams" / "item3_fixed_bank_dev.json").write_text(
        json.dumps(
            {
                "schema": "evoh.v2.stream_manifest/v1",
                "purpose": "Item 3 fixed-bank construction strictly from DEV F1-F5 (F6 excluded)",
                "split": "DEV",
                "excluded_families": ["fluxcache"],
                "episode_count": 30,
                "episode_ids": dev_30,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # 2. Item 4 HOLDOUT Williams 10-order manifest (48 eps, exact 34 intervening retention gaps)
    ho_eps = [e for e in manifest_entries if e["split"] == "HOLDOUT"]
    ho_seqs = []
    for idx, fo in enumerate(w_orders):
        seq, fork = build_round_robin_stream(ho_eps, fo)
        assert len(seq) == 48 and fork == 40
        ho_seqs.append({"order_id": idx, "family_order": fo, "episode_ids": seq, "f6_fresh_control_fork_slot": fork})
    (SUITE_DIR / "streams" / "item4_holdout_orders.json").write_text(
        json.dumps(
            {
                "schema": "evoh.v2.williams_stream_orders/v1",
                "split": "HOLDOUT",
                "design": "williams_2k_10_sequences",
                "sol_mirrored_pair_order_ids": [0, 5],
                "episode_count": 48,
                "expected_retention_gap": 34,
                "sequences": ho_seqs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # 3. Item 4 VAULT Williams 10-order manifest (24 eps, exact 14 intervening retention gaps)
    va_eps = [e for e in manifest_entries if e["split"] == "VAULT"]
    va_seqs = []
    for idx, fo in enumerate(w_orders):
        seq, fork = build_round_robin_stream(va_eps, fo)
        assert len(seq) == 24 and fork == 20
        va_seqs.append({"order_id": idx, "family_order": fo, "episode_ids": seq, "f6_fresh_control_fork_slot": fork})
    (SUITE_DIR / "streams" / "item4_vault_orders.json").write_text(
        json.dumps(
            {
                "schema": "evoh.v2.williams_stream_orders/v1",
                "split": "VAULT",
                "design": "williams_2k_10_sequences",
                "episode_count": 24,
                "expected_retention_gap": 14,
                "sequences": va_seqs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    manifest_obj: dict[str, Any] = {
        "schema": "evoh.v2.tier1_suite_manifest/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verifier": "nagini==1.3.1 (Viper Silicon + Z3 4.8.7)",
        "total_episodes": len(manifest_entries),
        "split_counts": {
            "DEV": sum(1 for e in manifest_entries if e["split"] == "DEV"),
            "HOLDOUT": sum(1 for e in manifest_entries if e["split"] == "HOLDOUT"),
            "VAULT": sum(1 for e in manifest_entries if e["split"] == "VAULT"),
        },
        "families": early_fams + ["fluxcache"],
        "episodes": manifest_entries,
    }
    manifest_obj["manifest_sha256"] = sha256_bytes(json.dumps(manifest_obj, sort_keys=True).encode("utf-8"))
    (SUITE_DIR / "manifest.json").write_text(json.dumps(manifest_obj, indent=2), encoding="utf-8")
    print(
        f"Built Tier-1 v2 suite: {manifest_obj['total_episodes']} episodes "
        f"({manifest_obj['split_counts']}), manifest_sha256={manifest_obj['manifest_sha256'][:16]}...",
        flush=True,
    )


if __name__ == "__main__":
    main()
