#!/usr/bin/env python3
"""BenchProofer-style mechanical certification suite for Tier-1 v2 (108 Nagini-native episodes):
  - G-VERIFY: 108/108 gold fixes pass contract guard + full-closure Nagini Silicon + hidden contract harness + AST-erased pytest
  - G-DIFF:   0/108 untouched starters pass
  - G-MUT:    28/28 (10 v1_stale_patch + 18 sibling_trap_patch) distractors fail
  - G-LEAK:   zero leaked active-contract constants in deleaked briefs/starters, zero oracle leakage,
              zero HOLDOUT/VAULT keys in dev_oracle_hints.json, normalized AST cross-split dedup (<0.90),
              exact Williams 2k=10 position/carryover balance and 34/14 retention gaps.
Supports bounded parallel workers (`--workers 3`) + per-episode resume checkpointing (`--resume`)."""
from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
SUITE_DIR = ITEM_DIR / "suite_v2"
CKPT_PATH = ITEM_DIR / "data" / "suite-v2-cert-ckpt.jsonl"

sys.path.insert(0, str(ITEM_DIR / "src"))
from nagini_grader import grade_verified_workspace  # noqa: E402


def _mem_available_gib() -> float:
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / (1024.0 * 1024.0)
    return 0.0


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


def _jaccard(a: set[Any], b: set[Any]) -> float:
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
    pos_ok = all(pos_counts[p][f] == 2 for p in range(k) for f in families)
    pair_ok = all(pair_counts[(a, b)] == 2 for a in families for b in families if a != b)
    return {"passed": pos_ok and pair_ok, "position_balance_2x": pos_ok, "carryover_balance_2x": pair_ok}


def _certify_one_episode(ep: dict[str, Any]) -> dict[str, Any]:
    while _mem_available_gib() < 2.0:
        time.sleep(1.0)

    eid = ep["episode_id"]
    st_dir = ITEM_DIR / ep["starter_dir"]
    or_file = ITEM_DIR / ep["oracle_file"]
    h_file = (ITEM_DIR / ep["contract_harness_file"]) if ep.get("contract_harness_file") else None
    patch = json.loads((ITEM_DIR / ep["patch_file"]).read_text(encoding="utf-8"))

    tmp = Path(tempfile.mkdtemp(prefix=f"v2cert_{eid}_", dir="/tmp/opencode"))
    try:
        # 1. G-DIFF: untouched starter must FAIL
        st_copy = tmp / "starter"
        shutil.copytree(st_dir, st_copy)
        st_res = grade_verified_workspace(
            workspace_dir=st_copy, starter_dir=st_dir, oracle_test_file=or_file,
            package_name=ep["family"], package_source_allowlist=ep["package_source_allowlist"],
            expected_oracle_test_count=ep["expected_oracle_test_count"],
            contract_mode=ep["contract_mode"], nagini_verify_targets=ep["nagini_verify_targets"],
            contract_harness_file=h_file,
        )

        # 2. G-VERIFY: gold fix must PASS
        gold_copy = tmp / "gold"
        shutil.copytree(st_dir, gold_copy)
        for rel, content in patch["gold_files"].items():
            (gold_copy / rel).write_text(content, encoding="utf-8")
        gold_res = grade_verified_workspace(
            workspace_dir=gold_copy, starter_dir=st_dir, oracle_test_file=or_file,
            package_name=ep["family"], package_source_allowlist=ep["package_source_allowlist"],
            expected_oracle_test_count=ep["expected_oracle_test_count"],
            contract_mode=ep["contract_mode"], nagini_verify_targets=ep["nagini_verify_targets"],
            contract_harness_file=h_file,
        )

        # 3. G-MUT: distractor (if declared) must FAIL
        mut_checked = False
        mut_rejected = True
        mut_cat: str | None = None
        mut_wall = 0.0
        if ep.get("distractor_kind") and patch.get("distractor_files"):
            mut_checked = True
            mut_copy = tmp / "mutant"
            shutil.copytree(st_dir, mut_copy)
            for rel, content in patch["distractor_files"].items():
                (mut_copy / rel).write_text(content, encoding="utf-8")
            mut_res = grade_verified_workspace(
                workspace_dir=mut_copy, starter_dir=st_dir, oracle_test_file=or_file,
                package_name=ep["family"], package_source_allowlist=ep["package_source_allowlist"],
                expected_oracle_test_count=ep["expected_oracle_test_count"],
                contract_mode=ep["contract_mode"], nagini_verify_targets=ep["nagini_verify_targets"],
                contract_harness_file=h_file,
            )
            mut_rejected = not mut_res["passed"]
            mut_cat = mut_res["failure_category"]
            mut_wall = mut_res["nagini_total_wall_s"]

        return {
            "episode_id": eid,
            "family": ep["family"],
            "split": ep["split"],
            "episode_type": ep["episode_type"],
            "contract_mode": ep["contract_mode"],
            "g_verify_passed": bool(gold_res["passed"]),
            "g_verify_cat": gold_res["failure_category"],
            "gold_nagini_wall_s": gold_res["nagini_total_wall_s"],
            "g_diff_rejected": not bool(st_res["passed"]),
            "g_diff_cat": st_res["failure_category"],
            "starter_nagini_wall_s": st_res["nagini_total_wall_s"],
            "g_mut_checked": mut_checked,
            "g_mut_kind": ep.get("distractor_kind"),
            "g_mut_rejected": mut_rejected,
            "g_mut_cat": mut_cat,
            "mut_nagini_wall_s": mut_wall,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify & certify all 108 Tier-1 v2 Nagini episodes.")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--family", default="all")
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    t0 = time.perf_counter()
    manifest = json.loads((SUITE_DIR / "manifest.json").read_text(encoding="utf-8"))
    eps: list[dict[str, Any]] = manifest["episodes"]
    by_id = {e["episode_id"]: e for e in eps}

    # --- STATIC GATES (G-LEAK, split isolation, hints isolation, AST dedup, Williams arithmetic) ---
    split_counts = Counter(e["split"] for e in eps)
    hints_doc = json.loads((SUITE_DIR / "dev_oracle_hints.json").read_text(encoding="utf-8"))
    hints_keys = set(hints_doc["hints"].keys())
    non_dev_hint_keys = sorted(k for k in hints_keys if k not in by_id or by_id[k]["split"] != "DEV")

    brief_leaks: list[str] = []
    oracle_leaks: list[str] = []
    gold_shingles: dict[str, tuple[str, set[tuple[str, ...]]]] = {}
    for e in eps:
        eid = e["episode_id"]
        tb_low = e["task_brief"].lower()
        for tok in e.get("forbidden_brief_tokens") or []:
            if tok.lower() in tb_low:
                brief_leaks.append(f"{eid}:brief:{tok}")
        st_dir = ITEM_DIR / e["starter_dir"]
        for sf in st_dir.rglob("*.py"):
            stxt = sf.read_text(encoding="utf-8", errors="ignore")
            if "test_oracle" in stxt or "test_family_contract" in stxt:
                oracle_leaks.append(f"{eid}:{sf.name}")
        patch = json.loads((ITEM_DIR / e["patch_file"]).read_text(encoding="utf-8"))
        gold_shingles[eid] = (e["split"], _ast_token_shingles("\n".join(patch["gold_files"].values())))

    max_sim = 0.0
    worst_pair: list[Any] = []
    over_90: list[dict[str, Any]] = []
    eids = sorted(gold_shingles.keys())
    for i, e1 in enumerate(eids):
        s1, sh1 = gold_shingles[e1]
        for e2 in eids[i + 1 :]:
            s2, sh2 = gold_shingles[e2]
            if s1 == s2:
                continue
            sim = _jaccard(sh1, sh2)
            if sim > max_sim:
                max_sim = sim
                worst_pair = [e1, e2, round(sim, 4)]
            if sim >= 0.90:
                over_90.append({"e1": e1, "e2": e2, "sim": round(sim, 4)})
    ast_dedup_ok = max_sim < 0.90

    # Verify Williams 2k=10 & slot retention gaps
    early_fams = ["ledgerflow", "schedgrid", "queryloom", "wirepack", "policyvault"]
    stream_checks: dict[str, Any] = {}
    for sname, exp_len, exp_fork, exp_gap in (
        ("item4_holdout_orders.json", 48, 40, 34),
        ("item4_vault_orders.json", 24, 20, 14),
    ):
        sdoc = json.loads((SUITE_DIR / "streams" / sname).read_text(encoding="utf-8"))
        orders = [o["family_order"] for o in sdoc["sequences"]]
        w_bal = _verify_williams_balance(orders, early_fams)
        gap_ok = True
        dep_ok = True
        f6_ok = True
        for o in sdoc["sequences"]:
            seq = o["episode_ids"]
            if len(seq) != exp_len or o["f6_fresh_control_fork_slot"] != exp_fork:
                gap_ok = False
            pos_map = {eid: idx for idx, eid in enumerate(seq)}
            if any(by_id[eid]["family"] == "fluxcache" for eid in seq[:exp_fork]):
                f6_ok = False
            if any(by_id[eid]["family"] != "fluxcache" for eid in seq[exp_fork:]):
                f6_ok = False
            for f in early_fams:
                anchor = next(idx for idx, eid in enumerate(seq[:5]) if by_id[eid]["family"] == f)
                reprobe = next(idx for idx, eid in enumerate(seq) if by_id[eid]["family"] == f and by_id[eid]["episode_type"] == "retention_reprobe")
                if (reprobe - anchor - 1) != exp_gap:
                    gap_ok = False
            for eid in seq:
                for dep in by_id[eid]["depends_on"]:
                    if dep not in pos_map or pos_map[dep] >= pos_map[eid]:
                        dep_ok = False
        stream_checks[sname] = {
            "passed": w_bal["passed"] and gap_ok and dep_ok and f6_ok,
            "williams_balance": w_bal,
            "retention_gap_exact": gap_ok,
            "depends_on_ok": dep_ok,
            "f6_strictly_late": f6_ok,
        }

    print(
        f"Static gates: total={len(eps)} splits={dict(split_counts)} hints={len(hints_keys)} "
        f"bad_hints={len(non_dev_hint_keys)} brief_leaks={len(brief_leaks)} oracle_leaks={len(oracle_leaks)} "
        f"max_cross_split_jaccard={max_sim:.4f} worst={worst_pair} over_90={len(over_90)}",
        flush=True,
    )
    for k, v in stream_checks.items():
        print(f"  stream {k}: passed={v['passed']}", flush=True)

    if args.static_only:
        if not ast_dedup_ok:
            print(f"Top AST pairs >=0.90 (first 10): {over_90[:10]}", flush=True)
            raise SystemExit(1)
        raise SystemExit(0 if (not non_dev_hint_keys and not brief_leaks and not oracle_leaks and all(v["passed"] for v in stream_checks.values())) else 1)

    # --- LIVE NAGINI + PYTEST CERTIFICATION (G-VERIFY, G-DIFF, G-MUT) ---
    done_by_id: dict[str, dict[str, Any]] = {}
    if args.resume and CKPT_PATH.exists():
        for line in CKPT_PATH.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    r = json.loads(line)
                    done_by_id[r["episode_id"]] = r
                except json.JSONDecodeError:
                    continue
    elif not args.resume and CKPT_PATH.exists():
        CKPT_PATH.unlink()

    target_eps = [e for e in eps if args.family == "all" or e["family"] == args.family]
    todo = [e for e in target_eps if e["episode_id"] not in done_by_id]
    print(f"Running live Nagini certification: todo={len(todo)} already_done={len(done_by_id)} workers={args.workers}", flush=True)

    lock = threading.Lock()
    CKPT_PATH.parent.mkdir(parents=True, exist_ok=True)
    log_path = ITEM_DIR / "data" / "logs" / "step4-suite-v2-verify.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    with ThreadPoolExecutor(max_workers=max(1, int(args.workers))) as pool:
        futs = {pool.submit(_certify_one_episode, e): e["episode_id"] for e in todo}
        for fut in as_completed(futs):
            res = fut.result()
            with lock:
                done_by_id[res["episode_id"]] = res
                with CKPT_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(res) + "\n")
                    fh.flush()
                line = (
                    f"  [{len(done_by_id):03d}/{len(target_eps)}] {res['episode_id']} ({res['contract_mode']}) "
                    f"gold={res['g_verify_passed']} ({res['g_verify_cat']}, {res['gold_nagini_wall_s']}s) "
                    f"starter_rej={res['g_diff_rejected']} ({res['g_diff_cat']}) "
                    f"mut_rej={res['g_mut_rejected']} ({res['g_mut_kind']}:{res['g_mut_cat']})"
                )
                print(line, flush=True)
                with log_path.open("a", encoding="utf-8") as lfh:
                    lfh.write(line + "\n")

    results_list = [done_by_id[e["episode_id"]] for e in eps if e["episode_id"] in done_by_id]
    gold_pass = sum(1 for r in results_list if r["g_verify_passed"])
    starter_rej = sum(1 for r in results_list if r["g_diff_rejected"])
    mut_list = [r for r in results_list if r["g_mut_checked"]]
    mut_rej = sum(1 for r in mut_list if r["g_mut_rejected"])
    gold_times = [float(r["gold_nagini_wall_s"]) for r in results_list]

    all_passed = (
        len(results_list) == 108
        and gold_pass == 108
        and starter_rej == 108
        and len(mut_list) == 28
        and mut_rej == 28
        and not non_dev_hint_keys
        and not brief_leaks
        and not oracle_leaks
        and ast_dedup_ok
        and all(v["passed"] for v in stream_checks.values())
    )
    report = {
        "schema": "evoh.v2.suite_certification/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_passed": all_passed,
        "wall_s": round(time.perf_counter() - t0, 2),
        "total_episodes": len(results_list),
        "split_counts": dict(split_counts),
        "g_verify_gold_passed": gold_pass,
        "g_diff_starter_rejected": starter_rej,
        "g_mut_total": len(mut_list),
        "g_mut_rejected": mut_rej,
        "gold_nagini_median_s": round(statistics.median(gold_times), 3) if gold_times else 0.0,
        "gold_nagini_mean_s": round(statistics.mean(gold_times), 3) if gold_times else 0.0,
        "gold_nagini_max_s": round(max(gold_times), 3) if gold_times else 0.0,
        "g_leak": {
            "passed": not brief_leaks and not oracle_leaks and not non_dev_hint_keys,
            "brief_leaks": brief_leaks,
            "oracle_leaks": oracle_leaks,
            "non_dev_hint_keys": non_dev_hint_keys,
        },
        "ast_semantic_dedup": {
            "passed": ast_dedup_ok,
            "max_cross_split_jaccard": round(max_sim, 4),
            "worst_pair": worst_pair,
            "pairs_over_0_90": len(over_90),
        },
        "stream_checks": stream_checks,
        "episodes": results_list,
    }
    (ITEM_DIR / "data" / "suite-v2-certification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        f"Certification summary: all_passed={all_passed} gold={gold_pass}/108 starter_rej={starter_rej}/108 "
        f"mut_rej={mut_rej}/28 median={report['gold_nagini_median_s']}s max={report['gold_nagini_max_s']}s "
        f"wall={report['wall_s']}s",
        flush=True,
    )
    if not all_passed:
        failed = [r for r in results_list if not (r["g_verify_passed"] and r["g_diff_rejected"] and r["g_mut_rejected"])]
        print(f"Failed episodes ({len(failed)}): {[r['episode_id'] for r in failed[:15]]}", flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
