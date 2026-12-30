#!/usr/bin/env python3
"""Step 6: Remove remaining materialized DEV / micro_probe working trees BEFORE validation
and seal `data/protocol-spec-v2.json` with SHA-256 digests and self-hash."""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main() -> None:
    # 1. Clean ALL remaining materialized working trees BEFORE sealing & validation!
    removed: list[str] = []
    for rel in (
        "suite_v2/episodes",
        "suite_v2/oracles",
        "suite_v2/reference_patches",
        "suite_v2/families",
        "data/micro_probe",
    ):
        p = ITEM_DIR / rel
        if p.exists():
            shutil.rmtree(p)
            removed.append(rel)

    v1_spec = json.loads((ITEM2B_DIR / "data" / "protocol-spec.json").read_text(encoding="utf-8"))
    cal = json.loads((ITEM_DIR / "data" / "dev-v2-calibration.json").read_text(encoding="utf-8"))
    cert = json.loads((ITEM_DIR / "data" / "suite-v2-certification.json").read_text(encoding="utf-8"))
    tc = json.loads((ITEM_DIR / "data" / "nagini-toolchain.json").read_text(encoding="utf-8"))

    sealed_paths = [
        "suite_v2/manifest.json",
        "suite_v2/dev_oracle_hints.json",
        "suite_v2/streams/item3_fixed_bank_dev.json",
        "suite_v2/streams/item4_holdout_orders.json",
        "suite_v2/streams/item4_vault_orders.json",
        "suite-v2-dev.tar.zst",
        "suite-v2-heldout.tar.zst",
    ]
    seals = {rel: sha256_file(ITEM_DIR / rel) for rel in sealed_paths}

    spec_v2: dict[str, Any] = {
        "schema": "evoh.v2.protocol_spec/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "isolated_from_evoh_a_and_b": True,
        "supersedes_v1_suite_protocol_sha256": v1_spec["protocol_spec_sha256"],
        "verifier_toolchain": {
            "nagini_version": tc["nagini_version"],
            "nagini_license": tc["nagini_license"],
            "nagini_venv_rel": tc["nagini_venv_rel"],
            "java17_home": tc["java17_home"],
            "bundled_z3_rel": tc["bundled_z3_rel"],
            "bundled_z3_version": tc["bundled_z3_version"],
            "bundled_z3_sha256": tc["bundled_z3_sha256"],
        },
        "runtime_bounds": {
            "max_steps": 16,
            "episode_timeout_s": 180.0,
            "nagini_timeout_s": 60.0,
            "pytest_timeout_s": 45.0,
            "venvDir": tc["nagini_venv_rel"],
            "network_mode_primary": "online_logged",
            "transport_primary": "opencode_v2_plugin",
        },
        "suite_v2_summary": {
            "total_episodes": cert["total_episodes"],
            "split_counts": cert["split_counts"],
            "g_verify_gold_passed": cert["g_verify_gold_passed"],
            "g_diff_starter_rejected": cert["g_diff_starter_rejected"],
            "g_mut_rejected": cert["g_mut_rejected"],
            "gold_nagini_median_s": cert["gold_nagini_median_s"],
            "max_cross_split_jaccard": cert["ast_semantic_dedup"]["max_cross_split_jaccard"],
        },
        "dev_calibration_admission": cal["admission_gate"],
        "dev_no_memory_baselines": {
            st: {
                "solved": sm["solved"],
                "total": sm["total"],
                "solve_rate": sm["solve_rate"],
                "trap_subset_solved": sm["trap_subset_solved"],
                "mean_shadow_api_usd": sm["mean_shadow_api_usd"],
            }
            for st, sm in cal["no_memory_summaries"].items()
        },
        "working_trees_removed_before_seal": removed,
        "sealed_artifact_sha256": seals,
    }
    spec_v2["protocol_spec_v2_sha256"] = sha256_bytes(json.dumps(spec_v2, sort_keys=True).encode("utf-8"))
    out_p = ITEM_DIR / "data" / "protocol-spec-v2.json"
    out_p.write_text(json.dumps(spec_v2, indent=2), encoding="utf-8")
    print(
        f"Sealed data/protocol-spec-v2.json (sha={spec_v2['protocol_spec_v2_sha256'][:16]}...) | removed={removed}",
        flush=True,
    )


if __name__ == "__main__":
    main()
