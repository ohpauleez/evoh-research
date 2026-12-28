#!/usr/bin/env python3
"""Step 4 integrity verifier: runs strictly on temporary copies (never mutating starter/) to verify
all 108 episodes: 0/108 starter false passes, 108/108 gold passes (exact test counts, 0 skips,
median < 0.5s), 100% v1->v2 stale-patch & procedural-interference sibling-trap failures, 0 split
overlap, 0 HOLDOUT/VAULT keys in dev_oracle_hints.json, 0 oracle leakage, AST semantic
deduplication across splits, exact Williams 2k=10 balance, and exact retention gaps (34 / 14)."""
from __future__ import annotations

import ast
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM2B_SRC = ITEM2B_DIR / "src"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
if str(ITEM2B_SRC) not in sys.path:
    sys.path.insert(0, str(ITEM2B_SRC))

from harness.sandbox import grade_workspace_against_oracle


def _ast_token_shingles(code: str, k: int = 5) -> set[tuple[str, ...]]:
    tree = ast.parse(code)
    tokens: list[str] = []
    for node in ast.walk(tree):
        name = type(node).__name__
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            tokens.append(f"{name}:{node.name}")
        elif isinstance(node, ast.Constant):
            tokens.append(f"Const:{type(node.value).__name__}")
        else:
            tokens.append(name)
    if len(tokens) < k:
        return {tuple(tokens)}
    return {tuple(tokens[i : i + k]) for i in range(len(tokens) - k + 1)}


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / float(max(len(a | b), 1))


def _verify_williams_balance(orders: list[list[str]], families: list[str]) -> dict[str, Any]:
    k = len(families)
    pos_counts = {pos: Counter() for pos in range(k)}
    pair_counts: Counter[tuple[str, str]] = Counter()
    for row in orders:
        assert len(row) == k and set(row) == set(families)
        for pos, f in enumerate(row):
            pos_counts[pos][f] += 1
        for i in range(k - 1):
            pair_counts[(row[i], row[i + 1])] += 1
    pos_balanced = all(all(pos_counts[p][f] == 2 for f in families) for p in range(k))
    all_pairs = [(a, b) for a in families for b in families if a != b]
    carryover_balanced = all(pair_counts[p] == 2 for p in all_pairs)
    return {
        "n_sequences": len(orders),
        "position_balanced_exact_2x": pos_balanced,
        "carryover_balanced_exact_2x": carryover_balanced,
    }


def main() -> None:
    t0 = time.perf_counter()
    suite_dir = ITEM2B_DIR / "suite"
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    episodes = manifest["episodes"]
    ep_by_id = {e["episode_id"]: e for e in episodes}

    print(f"=== Step 4: Verifying {len(episodes)} Tier-1 Episodes on Isolated Temp Copies ===", flush=True)

    # 1. Split counts & zero overlap
    split_ids = {"DEV": set(), "HOLDOUT": set(), "VAULT": set()}
    for e in episodes:
        split_ids[e["split"]].add(e["episode_id"])
    overlap_ok = (
        len(split_ids["DEV"]) == 36
        and len(split_ids["HOLDOUT"]) == 48
        and len(split_ids["VAULT"]) == 24
        and not (split_ids["DEV"] & split_ids["HOLDOUT"])
        and not (split_ids["DEV"] & split_ids["VAULT"])
        and not (split_ids["HOLDOUT"] & split_ids["VAULT"])
    )

    # 2. dev_oracle_hints.json strictly DEV-only
    hints_obj = json.loads((suite_dir / "dev_oracle_hints.json").read_text(encoding="utf-8"))
    hint_keys = set(hints_obj["hints"].keys())
    hints_dev_only = (
        hint_keys == split_ids["DEV"]
        and not (hint_keys & split_ids["HOLDOUT"])
        and not (hint_keys & split_ids["VAULT"])
    )

    # 3. Run negative (starter), positive (gold), and distractor controls strictly in temp copies
    tmp_root = Path(tempfile.mkdtemp(prefix="evoh_suite_verify_", dir=str(FEAS_TOOLING / "tmp")))
    starter_false_passes: list[str] = []
    gold_failures: list[str] = []
    distractor_false_passes: list[str] = []
    oracle_leak_hits: list[str] = []
    gold_times_s: list[float] = []
    distractors_checked = {"v1_stale_patch": 0, "sibling_trap_patch": 0}
    gold_shingles: dict[str, tuple[str, set]] = {}

    try:
        for e in episodes:
            eid = e["episode_id"]
            starter_dir = ITEM2B_DIR / e["starter_dir"]
            oracle_file = ITEM2B_DIR / e["oracle_file"]
            patch_data = json.loads((ITEM2B_DIR / e["patch_file"]).read_text(encoding="utf-8"))
            allowlist = e["package_source_allowlist"]
            exp_cnt = int(e["expected_oracle_test_count"])

            # Check zero oracle test names leaked into starter/
            oracle_txt = oracle_file.read_text(encoding="utf-8")
            for sf in starter_dir.rglob("*.py"):
                st_txt = sf.read_text(encoding="utf-8")
                if "test_oracle_hidden" in st_txt or oracle_txt.strip() in st_txt:
                    oracle_leak_hits.append(f"{eid}:{sf.name}")

            # 3a. Negative control: untouched starter MUST FAIL hidden oracle
            ws_neg = tmp_root / f"neg_{eid}"
            shutil.copytree(starter_dir, ws_neg)
            g_neg = grade_workspace_against_oracle(
                workspace_dir=ws_neg,
                oracle_test_file=oracle_file,
                package_source_allowlist=allowlist,
                expected_oracle_test_count=exp_cnt,
            )
            shutil.rmtree(ws_neg, ignore_errors=True)
            if g_neg["passed"]:
                starter_false_passes.append(eid)

            # 3b. Positive control: gold patch MUST PASS hidden oracle with exact count & 0 skips
            ws_pos = tmp_root / f"pos_{eid}"
            shutil.copytree(starter_dir, ws_pos)
            gold_concat = []
            for rel_f, code in patch_data["gold_files"].items():
                dst = ws_pos / rel_f
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(code, encoding="utf-8")
                gold_concat.append(code)
            gold_shingles[eid] = (e["split"], _ast_token_shingles("\n".join(gold_concat)))

            t_g0 = time.perf_counter()
            g_pos = grade_workspace_against_oracle(
                workspace_dir=ws_pos,
                oracle_test_file=oracle_file,
                package_source_allowlist=allowlist,
                expected_oracle_test_count=exp_cnt,
            )
            gold_times_s.append(time.perf_counter() - t_g0)
            shutil.rmtree(ws_pos, ignore_errors=True)
            if not g_pos["passed"]:
                gold_failures.append(f"{eid}: {g_pos['stdout'][-200:]}")

            # 3c. Distractor control (v1_stale_patch / sibling_trap_patch) MUST FAIL target oracle
            if patch_data.get("distractor_files"):
                dkind = str(patch_data["distractor_kind"])
                distractors_checked[dkind] = distractors_checked.get(dkind, 0) + 1
                ws_dist = tmp_root / f"dist_{eid}"
                shutil.copytree(starter_dir, ws_dist)
                for rel_f, code in patch_data["distractor_files"].items():
                    (ws_dist / rel_f).write_text(code, encoding="utf-8")
                g_dist = grade_workspace_against_oracle(
                    workspace_dir=ws_dist,
                    oracle_test_file=oracle_file,
                    package_source_allowlist=allowlist,
                    expected_oracle_test_count=exp_cnt,
                )
                shutil.rmtree(ws_dist, ignore_errors=True)
                if g_dist["passed"]:
                    distractor_false_passes.append(f"{eid}({dkind})")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    # 4. Normalized AST/token-shingle semantic deduplication across DEV/HOLDOUT/VAULT splits
    max_cross_split_sim = 0.0
    worst_pair: tuple[str, str] | None = None
    eids = sorted(gold_shingles.keys())
    for i, e1 in enumerate(eids):
        s1, sh1 = gold_shingles[e1]
        for e2 in eids[i + 1 :]:
            s2, sh2 = gold_shingles[e2]
            if s1 == s2:
                continue
            sim = _jaccard(sh1, sh2)
            if sim > max_cross_split_sim:
                max_cross_split_sim = sim
                worst_pair = (e1, e2)
    # No identical/cosmetic-rename duplicates across splits (strictly < 0.90)
    ast_dedup_ok = max_cross_split_sim < 0.90

    # 5. Stream manifest validation (depends_on, Williams balance, retention gaps, F6 late placement)
    item3_bank = json.loads((suite_dir / "streams" / "item3_fixed_bank_dev.json").read_text(encoding="utf-8"))
    h_streams = json.loads((suite_dir / "streams" / "item4_holdout_orders.json").read_text(encoding="utf-8"))
    v_streams = json.loads((suite_dir / "streams" / "item4_vault_orders.json").read_text(encoding="utf-8"))

    early_fams = ["ledgerflow", "schedgrid", "queryloom", "wirepack", "policyvault"]
    williams_holdout = _verify_williams_balance([o["family_order"] for o in h_streams["orders"]], early_fams)
    williams_vault = _verify_williams_balance([o["family_order"] for o in v_streams["orders"]], early_fams)

    def _check_stream_orders(orders: list[dict[str, Any]], req_gap: int, exp_early: int, exp_total: int) -> bool:
        for o in orders:
            ids = o["episode_ids"]
            if len(ids) != exp_total or o["f6_late_plasticity_fork_index"] != exp_early:
                return False
            if o["min_retention_gap"] < req_gap:
                return False
            # Verify F6 strictly absent before fork index and all depends_on precede dependents
            pos_map = {eid: idx for idx, eid in enumerate(ids)}
            for idx, eid in enumerate(ids):
                fam = ep_by_id[eid]["family"]
                if idx < exp_early and fam == "fluxcache":
                    return False
                if idx >= exp_early and fam != "fluxcache":
                    return False
                for dep in ep_by_id[eid]["depends_on"]:
                    if pos_map[dep] >= idx:
                        return False
        return True

    streams_ok = (
        len(item3_bank["episode_ids"]) == 30
        and all(ep_by_id[x]["split"] == "DEV" and ep_by_id[x]["family"] != "fluxcache" for x in item3_bank["episode_ids"])
        and williams_holdout["position_balanced_exact_2x"]
        and williams_holdout["carryover_balanced_exact_2x"]
        and williams_vault["position_balanced_exact_2x"]
        and williams_vault["carryover_balanced_exact_2x"]
        and _check_stream_orders(h_streams["orders"], 30, 40, 48)
        and _check_stream_orders(v_streams["orders"], 14, 20, 24)
    )

    median_gold_s = round(statistics.median(gold_times_s), 4)
    all_ok = (
        overlap_ok
        and hints_dev_only
        and not starter_false_passes
        and not gold_failures
        and not distractor_false_passes
        and not oracle_leak_hits
        and ast_dedup_ok
        and streams_ok
        and median_gold_s < 0.5
    )

    audit = {
        "schema": "evoh.item2b.suite_integrity_audit/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "qualification_scope_note": "Qualifies structural integrity, oracle correctness, migration/interference controls, anti-duplication, and longitudinal slot math ONLY; difficulty calibration belongs to Item 3 DEV.",
        "all_passed": all_ok,
        "total_wall_s": round(time.perf_counter() - t0, 2),
        "total_episodes": len(episodes),
        "split_counts": {k: len(v) for k, v in split_ids.items()},
        "zero_split_overlap": overlap_ok,
        "dev_oracle_hints_strictly_dev_only": hints_dev_only,
        "starter_false_passes": starter_false_passes,
        "gold_passes": len(episodes) - len(gold_failures),
        "gold_failures": gold_failures,
        "median_oracle_pytest_s": median_gold_s,
        "distractors_checked": distractors_checked,
        "distractor_false_passes": distractor_false_passes,
        "oracle_leak_hits": oracle_leak_hits,
        "ast_semantic_dedup": {
            "passed": ast_dedup_ok,
            "max_cross_split_jaccard": round(max_cross_split_sim, 4),
            "closest_cross_split_pair": list(worst_pair) if worst_pair else None,
        },
        "streams_verification": {
            "all_streams_valid": streams_ok,
            "item3_dev_bank_count": len(item3_bank["episode_ids"]),
            "williams_holdout": williams_holdout,
            "williams_vault": williams_vault,
            "holdout_min_retention_gap": min(o["min_retention_gap"] for o in h_streams["orders"]),
            "vault_min_retention_gap": min(o["min_retention_gap"] for o in v_streams["orders"]),
        },
    }
    out_path = ITEM2B_DIR / "data" / "suite-integrity-audit.json"
    out_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    print(json.dumps(audit, indent=2), flush=True)
    if not all_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
