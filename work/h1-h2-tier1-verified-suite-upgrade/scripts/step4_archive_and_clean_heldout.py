#!/usr/bin/env python3
"""Step 4.3: Package `suite-v2-dev.tar.zst` and `suite-v2-heldout.tar.zst`, verify round-trip
file-by-file SHA-256 integrity against `suite_v2/manifest.json` in a temp dir, and physically
delete materialized `holdout/`, `vault/`, and `families/` trees BEFORE Step 5 live LLM calls!"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
SUITE_DIR = ITEM_DIR / "suite_v2"


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tar_zstd_create(out_archive: Path, rel_paths: list[str]) -> None:
    if out_archive.exists():
        out_archive.unlink()
    cmd = ["tar", "--zstd", "-cf", str(out_archive), "-C", str(ITEM_DIR), *rel_paths]
    subprocess.run(cmd, check=True)


def _verify_roundtrip(dev_arc: Path, ho_arc: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    tmp = Path(tempfile.mkdtemp(prefix="v2_arc_rt_", dir="/tmp/opencode"))
    try:
        subprocess.run(["tar", "--zstd", "-xf", str(dev_arc), "-C", str(tmp)], check=True)
        subprocess.run(["tar", "--zstd", "-xf", str(ho_arc), "-C", str(tmp)], check=True)

        checked_files = 0
        mismatches: list[str] = []
        for ep in manifest["episodes"]:
            st_dir = tmp / ep["starter_dir"]
            for rel, exp_sha in ep["starter_sha256"].items():
                fp = st_dir / rel
                if not fp.exists() or sha256_file(fp) != exp_sha:
                    mismatches.append(f"{ep['episode_id']}:starter:{rel}")
                checked_files += 1
            or_fp = tmp / ep["oracle_file"]
            if not or_fp.exists() or sha256_file(or_fp) != ep["oracle_sha256"]:
                mismatches.append(f"{ep['episode_id']}:oracle")
            checked_files += 1
            pt_fp = tmp / ep["patch_file"]
            if not pt_fp.exists() or sha256_file(pt_fp) != ep["patch_sha256"]:
                mismatches.append(f"{ep['episode_id']}:patch")
            checked_files += 1
            if ep.get("contract_harness_file"):
                h_fp = tmp / ep["contract_harness_file"]
                if not h_fp.exists() or sha256_file(h_fp) != ep["contract_harness_sha256"]:
                    mismatches.append(f"{ep['episode_id']}:contract_harness")
                checked_files += 1

        fam_dir = tmp / "suite_v2" / "families"
        fam_files = sorted(p.name for p in fam_dir.glob("*.py")) if fam_dir.exists() else []
        ok = (not mismatches) and len(fam_files) == 7
        return {
            "ok": ok,
            "checked_files": checked_files,
            "mismatches": mismatches,
            "families_archived": fam_files,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    manifest = json.loads((SUITE_DIR / "manifest.json").read_text(encoding="utf-8"))
    dev_arc = ITEM_DIR / "suite-v2-dev.tar.zst"
    ho_arc = ITEM_DIR / "suite-v2-heldout.tar.zst"

    _tar_zstd_create(
        dev_arc,
        [
            "suite_v2/episodes/dev",
            "suite_v2/oracles/dev",
            "suite_v2/reference_patches/dev",
        ],
    )
    _tar_zstd_create(
        ho_arc,
        [
            "suite_v2/episodes/holdout",
            "suite_v2/episodes/vault",
            "suite_v2/oracles/holdout",
            "suite_v2/oracles/vault",
            "suite_v2/reference_patches/holdout",
            "suite_v2/reference_patches/vault",
            "suite_v2/families",
        ],
    )

    rt = _verify_roundtrip(dev_arc, ho_arc, manifest)
    assert rt["ok"], f"Round-trip archive verification failed: {rt}"

    # Physically remove HOLDOUT, VAULT, and families BEFORE Step 5 live LLM calls!
    removed: list[str] = []
    for rel in (
        "suite_v2/episodes/holdout",
        "suite_v2/episodes/vault",
        "suite_v2/oracles/holdout",
        "suite_v2/oracles/vault",
        "suite_v2/reference_patches/holdout",
        "suite_v2/reference_patches/vault",
        "suite_v2/families",
    ):
        p = ITEM_DIR / rel
        if p.exists():
            shutil.rmtree(p)
            removed.append(rel)

    summary = {
        "schema": "evoh.v2.archive_roundtrip/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dev_archive": {
            "path": str(dev_arc.relative_to(ITEM_DIR)),
            "bytes": dev_arc.stat().st_size,
            "sha256": sha256_file(dev_arc),
        },
        "heldout_archive": {
            "path": str(ho_arc.relative_to(ITEM_DIR)),
            "bytes": ho_arc.stat().st_size,
            "sha256": sha256_file(ho_arc),
        },
        "roundtrip_verification": rt,
        "removed_before_step5": removed,
    }
    (ITEM_DIR / "data" / "archive-roundtrip.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(
        f"Archives verified & HOLDOUT/VAULT/families removed: dev={dev_arc.stat().st_size}B "
        f"heldout={ho_arc.stat().st_size}B checked_files={rt['checked_files']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
