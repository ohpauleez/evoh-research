#!/usr/bin/env python3
"""Step 4: Materialize all 108 Python Tier-1 episodes (36 DEV / 48 HOLDOUT / 24 VAULT),
SHA-256 sealed `suite/manifest.json`, strictly DEV-only `suite/dev_oracle_hints.json`,
and exact round-robin Williams stream manifests under `suite/streams/`."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
if str(ITEM2B_DIR) not in sys.path:
    sys.path.insert(0, str(ITEM2B_DIR))

from suite.families import EpisodeSpec
from suite.families.f1_ledgerflow import build_f1_episodes
from suite.families.f2_schedgrid import build_f2_episodes
from suite.families.f3_queryloom import build_f3_episodes
from suite.families.f4_wirepack import build_f4_episodes
from suite.families.f5_policyvault import build_f5_episodes
from suite.families.f6_fluxcache import build_f6_episodes

EARLY_FAMILIES = ["ledgerflow", "schedgrid", "queryloom", "wirepack", "policyvault"]
LATE_FAMILY = "fluxcache"


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def build_williams_k5_orders() -> list[list[str]]:
    """Exact Williams (1949) 2k=10 carryover-balanced design for odd k=5 families.
    Every ordered pair (a, b) with a != b appears exactly twice; every family appears twice per slot."""
    base = [0, 1, 4, 2, 3]
    orders: list[list[str]] = []
    for shift in range(5):
        row = [(x + shift) % 5 for x in base]
        orders.append([EARLY_FAMILIES[i] for i in row])
    for shift in range(5):
        row = [(x + shift) % 5 for x in reversed(base)]
        orders.append([EARLY_FAMILIES[i] for i in row])
    return orders


def build_round_robin_stream(
    split_eps: list[EpisodeSpec],
    family_order: list[str],
) -> dict[str, Any]:
    """Construct exact round-robin interleaved stream over F1..F5 + F6 strictly last.
    Round 1 (slots 0..4): initial anchor per family in `family_order`.
    Middle rounds: all mid-stream episodes ordered by `round_hint` (respecting v1 -> v2 `depends_on`).
    Penultimate round: 5 `retention_reprobe` episodes in identical `family_order` -> exact gap!
    Final block: all F6 `late_plasticity_probe` episodes with `fresh_control` reset-fork marker."""
    by_fam: dict[str, list[EpisodeSpec]] = {f: [] for f in EARLY_FAMILIES + [LATE_FAMILY]}
    for ep in split_eps:
        by_fam[ep.family].append(ep)

    anchors: dict[str, EpisodeSpec] = {}
    mids: dict[str, list[EpisodeSpec]] = {}
    reprobes: dict[str, EpisodeSpec] = {}

    for f in EARLY_FAMILIES:
        feps = sorted(by_fam[f], key=lambda e: (e.round_hint, e.episode_id))
        anch = [e for e in feps if e.round_hint == 1]
        rep = [e for e in feps if e.episode_type == "retention_reprobe"]
        mid = [e for e in feps if e not in anch and e not in rep]
        assert len(anch) == 1 and len(rep) == 1, f"Family {f} split layout mismatch: anch={len(anch)} rep={len(rep)}"
        anchors[f] = anch[0]
        reprobes[f] = rep[0]
        mids[f] = mid

    n_mid_rounds = len(mids[family_order[0]])
    assert all(len(mids[f]) == n_mid_rounds for f in family_order)

    ordered_ids: list[str] = []
    anchor_pos: dict[str, int] = {}
    reprobe_gaps: dict[str, int] = {}

    # Round 1: slots 0..4
    for f in family_order:
        anchor_pos[f] = len(ordered_ids)
        ordered_ids.append(anchors[f].episode_id)

    # Middle rounds: interleaved round-robin in Williams family order
    for r_idx in range(n_mid_rounds):
        for f in family_order:
            ordered_ids.append(mids[f][r_idx].episode_id)

    # Retention reprobes in identical family order -> exact identical gap for all 5 families!
    for f in family_order:
        pos = len(ordered_ids)
        reprobe_gaps[f] = pos - anchor_pos[f] - 1
        ordered_ids.append(reprobes[f].episode_id)

    f6_fork_index = len(ordered_ids)
    f6_ids = [e.episode_id for e in sorted(by_fam[LATE_FAMILY], key=lambda e: e.episode_id)]
    ordered_ids.extend(f6_ids)

    return {
        "family_order": family_order,
        "episode_ids": ordered_ids,
        "early_episode_count": f6_fork_index,
        "f6_late_plasticity_fork_index": f6_fork_index,
        "f6_episode_ids": f6_ids,
        "retention_reprobe_intervening_gaps": reprobe_gaps,
        "min_retention_gap": min(reprobe_gaps.values()),
    }


def main() -> None:
    suite_dir = ITEM2B_DIR / "suite"
    for sub in ("episodes", "oracles", "reference_patches", "streams"):
        p = suite_dir / sub
        if p.exists():
            shutil.rmtree(p)
        p.mkdir(parents=True, exist_ok=True)

    all_eps: list[EpisodeSpec] = (
        build_f1_episodes()
        + build_f2_episodes()
        + build_f3_episodes()
        + build_f4_episodes()
        + build_f5_episodes()
        + build_f6_episodes()
    )
    assert len(all_eps) == 108, f"Expected 108 episodes, got {len(all_eps)}"

    # Resolve concrete depends_on IDs (for v2 episodes -> same family+split Round-1 v1 anchor)
    v1_anchors: dict[tuple[str, str], str] = {
        (e.family, e.split): e.episode_id for e in all_eps if e.round_hint == 1
    }

    manifest_episodes: list[dict[str, Any]] = []
    dev_oracle_hints: dict[str, str] = {}

    for ep in all_eps:
        split_lower = ep.split.lower()
        starter_rel = f"suite/episodes/{split_lower}/{ep.episode_id}/starter"
        oracle_rel = f"suite/oracles/{split_lower}/{ep.episode_id}/test_oracle.py"
        patch_rel = f"suite/reference_patches/{split_lower}/{ep.episode_id}/patch.json"

        starter_abs = ITEM2B_DIR / starter_rel
        starter_abs.mkdir(parents=True, exist_ok=True)
        starter_hashes: dict[str, str] = {}
        for rel_f, content in sorted(ep.starter_files.items()):
            fp = starter_abs / rel_f
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
            starter_hashes[rel_f] = sha256_bytes(content.encode("utf-8"))

        oracle_abs = ITEM2B_DIR / oracle_rel
        oracle_abs.parent.mkdir(parents=True, exist_ok=True)
        oracle_abs.write_text(ep.oracle_test_code, encoding="utf-8")
        oracle_sha = sha256_bytes(ep.oracle_test_code.encode("utf-8"))

        patch_payload: dict[str, Any] = {
            "episode_id": ep.episode_id,
            "gold_files": ep.gold_files,
            "distractor_kind": ep.distractor_kind,
            "distractor_files": ep.distractor_files,
        }
        patch_abs = ITEM2B_DIR / patch_rel
        patch_abs.parent.mkdir(parents=True, exist_ok=True)
        patch_bytes = json.dumps(patch_payload, indent=2, sort_keys=True).encode("utf-8")
        patch_abs.write_bytes(patch_bytes)

        depends_on = [v1_anchors[(ep.family, ep.split)]] if ep.depends_on_era == "v1" else []
        if ep.episode_type == "retention_reprobe":
            depends_on = [v1_anchors[(ep.family, ep.split)]]

        ep_rec = {
            "episode_id": ep.episode_id,
            "task_id": ep.task_id,
            "family": ep.family,
            "split": ep.split,
            "episode_type": ep.episode_type,
            "era": ep.era,
            "round_hint": ep.round_hint,
            "depends_on": depends_on,
            "task_brief": ep.task_brief,
            "starter_dir": starter_rel,
            "oracle_file": oracle_rel,
            "patch_file": patch_rel,
            "package_source_allowlist": ep.package_source_allowlist,
            "expected_oracle_test_count": ep.expected_oracle_test_count,
            "authoritative_facts": ep.authoritative_facts,
            "distractor_kind": ep.distractor_kind,
            "starter_sha256": starter_hashes,
            "oracle_sha256": oracle_sha,
            "patch_sha256": sha256_bytes(patch_bytes),
        }
        manifest_episodes.append(ep_rec)

        if ep.split == "DEV":
            assert ep.dev_oracle_hint.strip(), f"DEV episode {ep.episode_id} missing dev_oracle_hint"
            dev_oracle_hints[ep.task_id] = ep.dev_oracle_hint

    assert len(dev_oracle_hints) == 36, f"Expected 36 DEV hints, got {len(dev_oracle_hints)}"

    # Write strictly DEV-only oracle hints file
    hints_obj = {
        "schema": "evoh.item2b.dev_oracle_hints/v1",
        "split_restriction": "DEV_ONLY",
        "count": len(dev_oracle_hints),
        "hints": dev_oracle_hints,
    }
    hints_path = suite_dir / "dev_oracle_hints.json"
    hints_path.write_text(json.dumps(hints_obj, indent=2, sort_keys=True), encoding="utf-8")

    # Build ordered longitudinal stream manifests
    williams_10 = build_williams_k5_orders()
    dev_eps = [e for e in all_eps if e.split == "DEV"]
    holdout_eps = [e for e in all_eps if e.split == "HOLDOUT"]
    vault_eps = [e for e in all_eps if e.split == "VAULT"]

    # Item 3 fixed bank: strictly 30 DEV F1-F5 episodes (excluding F6!)
    dev_f1_f5_stream = build_round_robin_stream(dev_eps, williams_10[0])
    item3_bank_ids = dev_f1_f5_stream["episode_ids"][: dev_f1_f5_stream["f6_late_plasticity_fork_index"]]
    assert len(item3_bank_ids) == 30
    assert all(not eid.startswith("f6_") for eid in item3_bank_ids)
    (suite_dir / "streams" / "item3_fixed_bank_dev.json").write_text(
        json.dumps(
            {
                "schema": "evoh.item2b.stream_manifest/v1",
                "purpose": "Item 3 fixed-bank construction strictly from DEV F1-F5 (F6 excluded so F6 remains novel)",
                "split": "DEV",
                "excluded_families": [LATE_FAMILY],
                "episode_count": len(item3_bank_ids),
                "episode_ids": item3_bank_ids,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    holdout_orders = [build_round_robin_stream(holdout_eps, ord_f) for ord_f in williams_10]
    (suite_dir / "streams" / "item4_holdout_orders.json").write_text(
        json.dumps(
            {
                "schema": "evoh.item2b.stream_manifest/v1",
                "split": "HOLDOUT",
                "design": "full_10_sequence_williams_k5_carryover_balanced",
                "sol_reduced_subset_indices": [0, 5],
                "sol_reduced_subset_label": "mirrored_reversed_2_sequence_pair",
                "required_min_retention_gap": 30,
                "orders": holdout_orders,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    vault_orders = [build_round_robin_stream(vault_eps, ord_f) for ord_f in williams_10]
    (suite_dir / "streams" / "item4_vault_orders.json").write_text(
        json.dumps(
            {
                "schema": "evoh.item2b.stream_manifest/v1",
                "split": "VAULT",
                "design": "full_10_sequence_williams_k5_carryover_balanced",
                "required_min_retention_gap": 14,
                "orders": vault_orders,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Seal manifest.json with SHA-256
    manifest: dict[str, Any] = {
        "schema": "evoh.item2b.tier1_suite_manifest/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_episodes": len(manifest_episodes),
        "split_counts": {
            "DEV": len(dev_eps),
            "HOLDOUT": len(holdout_eps),
            "VAULT": len(vault_eps),
        },
        "families": EARLY_FAMILIES + [LATE_FAMILY],
        "episodes": manifest_episodes,
    }
    canon = json.dumps(manifest, sort_keys=True).encode("utf-8")
    manifest["manifest_sha256"] = sha256_bytes(canon)
    mpath = suite_dir / "manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Built 108 Tier-1 episodes -> {mpath} (sha256={manifest['manifest_sha256'][:16]}...)")


if __name__ == "__main__":
    main()
