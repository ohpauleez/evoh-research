#!/usr/bin/env python3
"""Step 5: Full 30-episode DEV F1-F5 `no_memory` calibration + deterministic 10-episode `oracle_dev_only`
hint-recoverability diagnostic on `gpt-6-luna#medium` and `gpt-6.1-sol#medium` (<= $10.00 cumulative guard;
continues Step 3's `data/spend-journal.jsonl`; ZERO HOLDOUT/VAULT files on disk)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
SUITE_DIR = ITEM_DIR / "suite_v2"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"

os.environ["HF_HOME"] = str(FEAS_TOOLING / "hf_cache")
os.environ["TMPDIR"] = str(FEAS_TOOLING / "tmp")
os.environ["HF_HUB_OFFLINE"] = "1"

sys.path.insert(0, str(ITEM_DIR / "src"))
from v2_runner import (  # noqa: E402
    BudgetGuardExceeded,
    STRATUM_TO_MODEL,
    V2SpendJournal,
    assert_no_leftover_sandboxes,
    run_v2_dev_episode,
    start_v2_sidecar,
)

TRAP_TYPES = {"fact_api_migration_v1_to_v2", "procedural_interference_trap"}
ORACLE_PRIORITY = {
    "fact_api_migration_v1_to_v2": 0,
    "v2_application": 1,
    "procedural_interference_trap": 2,
    "retention_reprobe": 3,
    "forward_transfer": 4,
}


def _summarize_no_memory(eps: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(eps)
    valid = [e for e in eps if e["status"] == "completed"]
    infra = [e for e in eps if e["status"] == "infra_error"]
    solved = sum(1 for e in valid if e["outcome_passed"])
    traps = [e for e in eps if e["episode_type"] in TRAP_TYPES]
    trap_solved = sum(1 for e in traps if e["status"] == "completed" and e["outcome_passed"])

    by_fam: dict[str, dict[str, Any]] = {}
    by_type: dict[str, dict[str, Any]] = {}
    fg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    tg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in eps:
        fg[e["family"]].append(e)
        tg[e["episode_type"]].append(e)
    for f, g in sorted(fg.items()):
        s = sum(1 for x in g if x["status"] == "completed" and x["outcome_passed"])
        by_fam[f] = {"solved": s, "total": len(g), "solve_rate": round(s / max(len(g), 1), 4)}
    for t, g in sorted(tg.items()):
        s = sum(1 for x in g if x["status"] == "completed" and x["outcome_passed"])
        by_type[t] = {"solved": s, "total": len(g), "solve_rate": round(s / max(len(g), 1), 4)}

    cats = dict(Counter(str(e["failure_category"]) for e in eps))
    usd = round(sum(float(e["total_shadow_api_usd"]) for e in eps), 6)
    wall = round(sum(float(e["total_wall_s"]) for e in eps), 3)
    return {
        "total": total,
        "completed_valid": len(valid),
        "infra_errors": len(infra),
        "solved": solved,
        "solve_rate": round(solved / max(total, 1), 4),
        "headroom": round(1.0 - solved / max(total, 1), 4),
        "trap_subset_solved": trap_solved,
        "trap_subset_total": len(traps),
        "trap_subset_solve_rate": round(trap_solved / max(len(traps), 1), 4),
        "failure_categories": cats,
        "by_family": by_fam,
        "by_episode_type": by_type,
        "reconciled_shadow_api_usd": usd,
        "mean_shadow_api_usd": round(usd / max(total, 1), 6),
        "total_wall_s": wall,
        "mean_wall_s": round(wall / max(total, 1), 2),
    }


def select_oracle_10(no_memory_eps: list[dict[str, Any]]) -> list[str]:
    """Deterministic 10-episode ranking: failed first, then episode_type_priority, then episode_id."""
    ranked = sorted(
        no_memory_eps,
        key=lambda e: (
            0 if not e.get("outcome_passed") else 1,
            ORACLE_PRIORITY.get(str(e.get("episode_type", "")), 99),
            str(e["episode_id"]),
        ),
    )
    return [e["episode_id"] for e in ranked[:10]]


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 5: Full 30-ep DEV Tier-1 v2 calibration.")
    parser.add_argument("--stratum", choices=("luna", "sol", "all"), default="all")
    parser.add_argument("--arm", choices=("no_memory", "oracle_dev_only", "all"), default="all")
    parser.add_argument("--cap-usd", type=float, default=10.00)
    parser.add_argument("--run-id", default="v2_dev_cal_v1")
    parser.add_argument("--max-new-episodes", type=int, default=0, help="Stop cleanly after executing N non-checkpointed episodes (0 = unlimited).")
    args = parser.parse_args()

    # Physical zero-HOLDOUT/VAULT check!
    for rel in (
        "suite_v2/episodes/holdout",
        "suite_v2/episodes/vault",
        "suite_v2/oracles/holdout",
        "suite_v2/oracles/vault",
        "suite_v2/families",
    ):
        if (ITEM_DIR / rel).exists():
            raise RuntimeError(f"Step 5 requires physical removal of {rel} before live LLM calls!")

    manifest = json.loads((SUITE_DIR / "manifest.json").read_text(encoding="utf-8"))
    dev_by_id = {e["episode_id"]: e for e in manifest["episodes"] if e["split"] == "DEV"}
    del manifest
    stream = json.loads((SUITE_DIR / "streams" / "item3_fixed_bank_dev.json").read_text(encoding="utf-8"))
    ep_ids: list[str] = list(stream["episode_ids"])
    assert len(ep_ids) == 30
    hints_path = SUITE_DIR / "dev_oracle_hints.json"

    out_path = ITEM_DIR / "data" / "dev-v2-calibration.json"
    log_path = ITEM_DIR / "data" / "logs" / "step5-dev-v2-calibration.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
    nm_by_st: dict[str, list[dict[str, Any]]] = dict(existing.get("no_memory_episodes", {}))
    or_by_st: dict[str, list[dict[str, Any]]] = dict(existing.get("oracle_diagnostic_episodes", {}))
    or_sel_by_st: dict[str, list[str]] = dict(existing.get("oracle_selected_ids", {}))

    journal = V2SpendJournal(ITEM_DIR / "data" / "spend-journal.jsonl", cap_usd=args.cap_usd)
    strata = ["luna", "sol"] if args.stratum == "all" else [args.stratum]
    arms = ["no_memory", "oracle_dev_only"] if args.arm == "all" else [args.arm]
    t0 = time.perf_counter()

    def log(msg: str) -> None:
        print(msg, flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now(timezone.utc).strftime('%H:%M:%SZ')}] {msg}\n")

    log(f"=== Step 5: Tier-1 v2 DEV Calibration (strata={strata}, arms={arms}, cum_cap=${args.cap_usd:.2f}, max_new={args.max_new_episodes}) ===")
    budget_paused_reason: str | None = None
    new_executed = 0

    def _completed_ids(st_name: str, arm_name: str) -> set[str]:
        cp = ITEM_DIR / "data" / "runs" / args.run_id / st_name / arm_name / "checkpoint.jsonl"
        if not cp.exists():
            return set()
        done: set[str] = set()
        for line in cp.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if rec.get("status") == "completed":
                    done.add(str(rec.get("episode_id", "")))
            except json.JSONDecodeError:
                continue
        return done

    for arm in arms:
        if budget_paused_reason or (args.max_new_episodes > 0 and new_executed >= args.max_new_episodes):
            break
        mgr, _ = start_v2_sidecar(arm, hints_path=hints_path if arm == "oracle_dev_only" else None)
        try:
            for st in strata:
                if budget_paused_reason or (args.max_new_episodes > 0 and new_executed >= args.max_new_episodes):
                    break
                model_ref = STRATUM_TO_MODEL[st]
                if arm == "no_memory":
                    target_ids = ep_ids
                else:
                    if st not in nm_by_st or len(nm_by_st[st]) != 30:
                        raise RuntimeError(f"Run --arm no_memory on stratum={st} (30 eps) before oracle_dev_only!")
                    target_ids = select_oracle_10(nm_by_st[st])
                    or_sel_by_st[st] = target_ids

                already_done = _completed_ids(st, arm)
                out_eps: list[dict[str, Any]] = []
                for idx, eid in enumerate(target_ids, start=1):
                    is_new = eid not in already_done
                    if is_new and args.max_new_episodes > 0 and new_executed >= args.max_new_episodes:
                        log(f"  [BATCH LIMIT] Reached --max-new-episodes={args.max_new_episodes}; stopping cleanly before {eid}")
                        break
                    try:
                        r = run_v2_dev_episode(
                            run_id=args.run_id,
                            stratum=st,
                            arm_name=arm,
                            episode_meta=dev_by_id[eid],
                            base_dir=ITEM_DIR,
                            model_ref=model_ref,
                            sidecar_mgr=mgr,
                            spend_journal=journal,
                            max_steps=16,
                            timeout_s=180.0,
                        )
                    except BudgetGuardExceeded as exc:
                        budget_paused_reason = str(exc)
                        log(f"  [BUDGET PAUSE] {budget_paused_reason}")
                        break
                    if is_new:
                        new_executed += 1
                    out_eps.append(r)
                    js = journal.summary()
                    tag = "NEW" if is_new else "CKPT"
                    log(
                        f"  [{arm} | {st} {idx:02d}/{len(target_ids)} {tag}] {eid} ({r['episode_type']}) "
                        f"pass={r['outcome_passed']} cat={r['failure_category']} "
                        f"nagini={r['nagini_ok']} pytest={r['pytest_ok']} steps={r['steps']} "
                        f"wall={r['wall_s']:.1f}s usd=${r['total_shadow_api_usd']:.5f} "
                        f"(cum=${js['total_committed_usd']:.4f}/${args.cap_usd:.2f})"
                    )
                if out_eps:
                    if arm == "no_memory":
                        nm_by_st[st] = out_eps
                    else:
                        or_by_st[st] = out_eps
        finally:
            mgr.stop()

    nm_sums = {st: _summarize_no_memory(eps) for st, eps in nm_by_st.items()}
    or_sums: dict[str, dict[str, Any]] = {}
    for st, eps in or_by_st.items():
        sel_set = set(or_sel_by_st.get(st, []))
        nm_sub = [e for e in nm_by_st.get(st, []) if e["episode_id"] in sel_set]
        nm_sub_solved = sum(1 for e in nm_sub if e["status"] == "completed" and e["outcome_passed"])
        or_solved = sum(1 for e in eps if e["status"] == "completed" and e["outcome_passed"])
        or_sums[st] = {
            "scope_note": "Privileged DEV-only hint-recoverability diagnostic (NOT causal proof of memory).",
            "total": len(eps),
            "no_memory_solved_on_subset": nm_sub_solved,
            "oracle_solved_on_subset": or_solved,
            "delta_recovered": or_solved - nm_sub_solved,
            "reconciled_shadow_api_usd": round(sum(float(e["total_shadow_api_usd"]) for e in eps), 6),
        }

    # Evaluate pre-declared Tier-1 v2 admission gate when both strata complete
    admission: dict[str, Any] = {"evaluated": False, "admitted": False, "reasons": []}
    if "luna" in nm_sums and "sol" in nm_sums and "luna" in or_sums and "sol" in or_sums:
        reasons: list[str] = []
        for st in ("luna", "sol"):
            sm = nm_sums[st]
            if sm["completed_valid"] != 30 or sm["infra_errors"] > 0:
                reasons.append(f"{st}_incomplete_or_infra:{sm['completed_valid']}/30,infra={sm['infra_errors']}")
            if not (5 <= sm["solved"] <= 22):
                reasons.append(f"{st}_overall_out_of_band:{sm['solved']}/30 ({sm['solve_rate']:.4f} not in [0.15, 0.75])")
            if sm["trap_subset_solved"] >= 8:
                reasons.append(f"{st}_traps_saturated:{sm['trap_subset_solved']}/10 (>= 0.80)")
        if not (or_sums["luna"]["delta_recovered"] > 0 or or_sums["sol"]["delta_recovered"] > 0):
            reasons.append("oracle_did_not_improve_over_no_memory_on_either_stratum")
        admission = {"evaluated": True, "admitted": len(reasons) == 0, "reasons": reasons}

    leftover = assert_no_leftover_sandboxes()
    report = {
        "schema": "evoh.v2.dev_calibration/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": args.run_id,
        "split": "DEV",
        "wall_s_this_invocation": round(time.perf_counter() - t0, 2),
        "cloud_gpu_spend_usd": 0.0,
        "leftover_temp_sandboxes": leftover,
        "spend_journal_summary": journal.summary(),
        "budget_paused_reason": budget_paused_reason,
        "admission_gate": admission,
        "no_memory_summaries": nm_sums,
        "oracle_diagnostic_summaries": or_sums,
        "oracle_selected_ids": or_sel_by_st,
        "no_memory_episodes": nm_by_st,
        "oracle_diagnostic_episodes": or_by_st,
    }
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(
        f"Step 5 summary: admission={admission} | "
        f"journal_committed=${journal.summary()['total_committed_usd']:.5f} | leftover={len(leftover)}"
    )


if __name__ == "__main__":
    main()
