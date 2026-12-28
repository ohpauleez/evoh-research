#!/usr/bin/env python3
"""Step 5: Bounded DEV-only multi-stratum live smoke & closed-loop integration qualification.

Strictly runs on `split == 'DEV'` (ZERO HOLDOUT or VAULT exposure; qualification ONLY — zero H1/H2
learning-efficacy claims).
  - Paid OpenCode V2 plugin smoke: <= 8 `opencode run` calls (6 gpt-6-luna#medium + 2 gpt-6.1-sol#medium),
    agents.build.steps=12, maxTokens=2048, <=120s/call, hard cumulative $2.00 shadow-API abort guard.
  - Local Qwen/Qwen3-4B smoke ($0.00): warm worker across non-swapping arms + H1 dual controls +
    DEV closed-loop acquire->adapt->freeze->next-task + GPUCoordinator stateful pre-turn metis_4b swap.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM2B_SRC = ITEM2B_DIR / "src"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
if str(ITEM2B_SRC) not in sys.path:
    sys.path.insert(0, str(ITEM2B_SRC))

os.environ["HF_HOME"] = str(FEAS_TOOLING / "hf_cache")
os.environ["TMPDIR"] = str(FEAS_TOOLING / "tmp")
os.environ["HF_HUB_OFFLINE"] = "1"

from harness.executive import (
    run_local_4b_episode,
    run_local_h1_multi_attempt,
    run_paid_opencode_episode,
)
from harness.gpu_coordinator import GPUCoordinator
from harness.sandbox import RUNS_TMP_ROOT
from memory_service.client import SidecarManager
from memory_service.schemas import ComputeBudget, RetrievalDecision
from memory_service.synthesis import build_episode_record


def _seed_record_from_dev_ep(ep_meta: dict[str, Any], step_index: int) -> Any:
    """Build an admissible DEV seed EpisodeRecord strictly via synthesis.py (no hidden oracle code)."""
    assert ep_meta["split"] == "DEV", f"Refusing non-DEV seed episode: {ep_meta['episode_id']}"
    return build_episode_record(
        episode_id=f"seed_{ep_meta['episode_id']}",
        task_id=ep_meta["task_id"],
        family=ep_meta["family"],
        split="DEV",
        era=ep_meta["era"],
        task_brief=ep_meta["task_brief"],
        trace_text=f"Completed DEV seed trace for {ep_meta['episode_id']} ({ep_meta['era']}).",
        diff_summary=f"Implemented {ep_meta['family']} {ep_meta['era']} rule cleanly.",
        outcome_passed=True,
        visible_tests_passed=True,
        step_index=step_index,
        modified_files={f"{ep_meta['family']}/core.py": "# verified DEV seed\n"},
        initial_visible_pytest="FAILED test_visible.py",
        final_visible_pytest="1 passed in 0.03s",
        authoritative_facts=ep_meta.get("authoritative_facts") or [],
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("paid", "local", "all"), default="all")
    parser.add_argument("--run-id", default="dev_smoke_v1")
    args = parser.parse_args()

    t_all = time.perf_counter()
    manifest = json.loads((ITEM2B_DIR / "suite" / "manifest.json").read_text(encoding="utf-8"))
    dev_by_id = {e["episode_id"]: e for e in manifest["episodes"] if e["split"] == "DEV"}
    assert len(dev_by_id) == 36
    # Guard: never keep HOLDOUT or VAULT episodes in memory during Step 5!
    del manifest

    out_path = ITEM2B_DIR / "data" / "dev-smoke-qualification.json"
    existing: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
    paid_results: list[dict[str, Any]] = existing.get("paid_opencode_v2_smoke", {}).get("episodes", [])
    local_results: list[dict[str, Any]] = existing.get("local_qwen3_4b_smoke", {}).get("episodes", [])
    closed_loop_res: dict[str, Any] = existing.get("dev_closed_loop_integration", {})

    snap_dir = Path(tempfile.mkdtemp(prefix="evoh_step5_snaps_", dir=str(FEAS_TOOLING / "tmp")))
    mem1_frozen_snap_manifest: str | None = None
    mem1_frozen_snap_sha: str | None = None

    try:
        # ============================ PHASE 1: PAID OPENCODE V2 SMOKE (<= 8 CALLS, <= $2.00) ============================
        if args.phase in ("paid", "all"):
            print("=== Step 5 [Phase 1/2]: Paid OpenCode V2 Plugin Live Smoke (<= 8 calls, <= $2.00 cap) ===", flush=True)
            paid_results = []
            cum_shadow_usd = 0.0
            PAID_CAP_USD = 2.00

            def _check_paid_cap() -> None:
                if cum_shadow_usd >= PAID_CAP_USD:
                    raise RuntimeError(f"Cumulative paid shadow API USD ({cum_shadow_usd:.4f}) reached ${PAID_CAP_USD:.2f} guard!")
                if len(paid_results) >= 8:
                    raise RuntimeError("Exceeded hard 8-call paid DEV smoke limit!")

            # Helper invoking run_paid_opencode_episode cleanly with SidecarManager reference
            def _run_paid_arm(
                backend: str,
                arm_label: str,
                model_ref: str,
                ep_id: str,
                policy: str,
                seed_ep_ids: list[str],
                do_consolidate: bool = False,
                prompt_suffix: str = "",
                save_mem1_snap: bool = False,
            ) -> dict[str, Any]:
                nonlocal cum_shadow_usd, mem1_frozen_snap_manifest, mem1_frozen_snap_sha
                _check_paid_cap()
                ep_meta = dev_by_id[ep_id]
                assert ep_meta["split"] == "DEV"
                mgr = SidecarManager(backend, cwd="/tmp/opencode", startup_timeout_s=180.0)
                with mgr as cli:
                    for idx, sid in enumerate(seed_ep_ids, start=1):
                        cli.write(_seed_record_from_dev_ep(dev_by_id[sid], idx))
                    if do_consolidate:
                        cli.consolidate(ComputeBudget(max_epochs=2, max_steps=6, seed=42))
                    cli.set_mode("eval_frozen")
                    if save_mem1_snap:
                        sm = cli.snapshot("step5_mem1_4b_frozen", str(snap_dir))
                        mem1_frozen_snap_manifest = str(Path(sm.bundle_dir) / "manifest.json")
                        mem1_frozen_snap_sha = sm.manifest_sha256

                    res = run_paid_opencode_episode(
                        run_id=args.run_id,
                        episode_meta=ep_meta,
                        model_ref=model_ref,
                        arm_name=arm_label,
                        sidecar_mgr=mgr,
                        injection_policy=policy,
                        mode="eval_frozen",
                        max_steps=12,
                        max_episode_shadow_usd=max(0.05, PAID_CAP_USD - cum_shadow_usd),
                        timeout_s=120.0,
                        prompt_suffix=prompt_suffix,
                    )
                usd = float(res["executive_telemetry"]["shadow_api_usd"])
                cum_shadow_usd += usd
                paid_results.append(res)
                tel = res["executive_telemetry"]["plugin_telemetry"]
                print(
                    f"  [Paid {len(paid_results)}/8] {arm_label} ({model_ref}) ep={ep_id} "
                    f"rc={res['returncode']} pass={res['outcome_passed']} "
                    f"q_tools={tel['query_tool_calls']} pre_inj={tel['pre_turn_injects']} "
                    f"bwrap={tel['shell_bwrap_wraps']} usd=${usd:.5f} (cum=${cum_shadow_usd:.5f})",
                    flush=True,
                )
                return res

            # 6 Luna calls
            _run_paid_arm("no_memory", "luna_no_memory", "github-copilot/gpt-6-luna#medium", "f1_dev_01_banker_round_v1", "tool_only", [])
            _run_paid_arm(
                "structured_procedural_docs",
                "luna_docs_pre_inject",
                "github-copilot/gpt-6-luna#medium",
                "f1_dev_03_round_migration_v2",
                "pre_turn_inject",
                ["f1_dev_01_banker_round_v1", "f1_dev_03_round_migration_v2"],
            )
            _run_paid_arm(
                "structured_procedural_docs",
                "luna_docs_tool_only",
                "github-copilot/gpt-6-luna#medium",
                "f1_dev_04_reversal_migration_v2",
                "tool_only",
                ["f1_dev_02_reversal_v1", "f1_dev_04_reversal_migration_v2"],
                prompt_suffix="Before editing code, call `memory_status` and `memory_query` to check the active ledgerflow v2 reversal contract.",
            )
            _run_paid_arm(
                "memo_lora_0.5b",
                "luna_memo_3stage",
                "github-copilot/gpt-6-luna#medium",
                "f4_dev_03_frame_pack_migration_v2",
                "tool_only",
                ["f4_dev_01_frame_pack_v1", "f4_dev_03_frame_pack_migration_v2"],
                do_consolidate=True,
                prompt_suffix=(
                    "Before editing code, use `memory_query` in three sequential stages: "
                    "stage='retrieve', then stage='verify', then stage='apply' for wirepack v2 framing."
                ),
            )
            _run_paid_arm(
                "metis_4b",
                "luna_metis_4b_hybrid",
                "github-copilot/gpt-6-luna#medium",
                "f2_dev_01_topo_priority_max",
                "hybrid",
                ["f2_dev_01_topo_priority_max"],
                prompt_suffix="Also call `memory_query` once to verify schedgrid priority tie-break rules.",
            )
            _run_paid_arm(
                "mem1_4b",
                "luna_mem1_4b_hybrid",
                "github-copilot/gpt-6-luna#medium",
                "f5_dev_01_explicit_deny_eval",
                "hybrid",
                ["f5_dev_01_explicit_deny_eval"],
                save_mem1_snap=True,
            )

            # 2 Sol calls
            _run_paid_arm("no_memory", "sol_no_memory", "github-copilot/gpt-6.1-sol#medium", "f3_dev_01_sql_3vl_and_or", "tool_only", [])
            _run_paid_arm(
                "structured_procedural_docs",
                "sol_docs_tool_only",
                "github-copilot/gpt-6.1-sol#medium",
                "f4_dev_04_frame_unpack_migration_v2",
                "tool_only",
                ["f4_dev_03_frame_pack_migration_v2", "f4_dev_04_frame_unpack_migration_v2"],
                prompt_suffix="First call `memory_status` and `memory_query` to retrieve the authoritative wirepack v2 header/checksum specification.",
            )

        # ============================ PHASE 2: LOCAL QWEN/QWEN3-4B SMOKE ($0.00) ============================
        if args.phase in ("local", "all"):
            print("=== Step 5 [Phase 2/2]: Local Qwen/Qwen3-4B Live Smoke & Closed-Loop Qualification ($0.00) ===", flush=True)
            local_results = []

            # Pre-seed mem1_4b frozen snapshot BEFORE starting warm local Qwen3-4B worker (Review Note #2!)
            if mem1_frozen_snap_manifest is None:
                with SidecarManager("mem1_4b", cwd="/tmp/opencode", startup_timeout_s=180.0) as mc:
                    mc.write(_seed_record_from_dev_ep(dev_by_id["f5_dev_01_explicit_deny_eval"], 1))
                    mc.set_mode("eval_frozen")
                    sm = mc.snapshot("step5_mem1_4b_frozen", str(snap_dir))
                    mem1_frozen_snap_manifest = str(Path(sm.bundle_dir) / "manifest.json")
                    mem1_frozen_snap_sha = sm.manifest_sha256

            coord = GPUCoordinator(model_id="Qwen/Qwen3-4B")
            try:
                local_pair_eps = ["f1_dev_01_banker_round_v1", "f3_dev_02_count_col_ignores_null"]

                # 1. no_memory (2 DEV eps)
                mgr_nm = SidecarManager("no_memory", cwd="/tmp/opencode")
                with mgr_nm as c:
                    c.set_mode("eval_frozen")
                    for eid in local_pair_eps:
                        r = run_local_4b_episode(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_no_memory",
                            sidecar_mgr=mgr_nm, coordinator=coord, injection_policy="tool_only", max_turns=5,
                        )
                        local_results.append({k: v for k, v in r.items() if k != "modified_files"})
                        print(f"  [Local] no_memory ep={eid} pass={r['outcome_passed']} gpu_s={r['executive_telemetry']['local_gpu_s']}", flush=True)

                    # 2. h1_2x_immediate_inference (2 DEV eps, distinct seeds 101/202, temp=0.6)
                    for eid in local_pair_eps:
                        r = run_local_h1_multi_attempt(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_h1_2x",
                            sidecar_mgr=mgr_nm, coordinator=coord, seeds=(101, 202), max_turns=5,
                        )
                        local_results.append(r)
                        print(f"  [Local] h1_2x ep={eid} pass={r['outcome_passed']} attempts={r['h1_attempts_run']} gpu_s={r['h1_total_local_gpu_s']}", flush=True)

                    # 3. h1_budget_matched_inference (2 DEV eps targeting ~25s GPU budget)
                    for eid in local_pair_eps:
                        r = run_local_h1_multi_attempt(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_h1_budget_matched",
                            sidecar_mgr=mgr_nm, coordinator=coord, seeds=(303, 404, 505), target_total_gpu_s=25.0, max_turns=5,
                        )
                        local_results.append(r)
                        print(f"  [Local] h1_budget_matched ep={eid} pass={r['outcome_passed']} status={r['budget_match']['status']}", flush=True)

                # 4. episodic_rag (BM25 + MIT bge-small-en-v1.5, 2 DEV eps)
                mgr_rag = SidecarManager("episodic_rag", backend_kwargs={"encoder_device": "cpu"}, cwd="/tmp/opencode")
                with mgr_rag as c:
                    for i, eid in enumerate(local_pair_eps, 1):
                        c.write(_seed_record_from_dev_ep(dev_by_id[eid], i))
                    c.set_mode("eval_frozen")
                    for eid in local_pair_eps:
                        r = run_local_4b_episode(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_episodic_rag",
                            sidecar_mgr=mgr_rag, coordinator=coord, injection_policy="hybrid", max_turns=5,
                        )
                        local_results.append({k: v for k, v in r.items() if k != "modified_files"})
                        print(f"  [Local] episodic_rag ep={eid} pass={r['outcome_passed']}", flush=True)

                # 5. memo_lora_0.5b (2 DEV eps)
                mgr_memo = SidecarManager("memo_lora_0.5b", cwd="/tmp/opencode")
                with mgr_memo as c:
                    for i, eid in enumerate(local_pair_eps, 1):
                        c.write(_seed_record_from_dev_ep(dev_by_id[eid], i))
                    c.consolidate(ComputeBudget(max_epochs=2, max_steps=4, seed=42))
                    c.set_mode("eval_frozen")
                    for eid in local_pair_eps:
                        r = run_local_4b_episode(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_memo_lora_0.5b",
                            sidecar_mgr=mgr_memo, coordinator=coord, injection_policy="hybrid", max_turns=5,
                        )
                        local_results.append({k: v for k, v in r.items() if k != "modified_files"})
                        print(f"  [Local] memo_lora_0.5b ep={eid} pass={r['outcome_passed']}", flush=True)

                # 6. networkidbd_gating (2 DEV eps + genuine DEV closed-loop acquire->adapt->freeze->next-task!)
                mgr_idbd = SidecarManager("networkidbd_gating", cwd="/tmp/opencode")
                with mgr_idbd as c:
                    c.write(_seed_record_from_dev_ep(dev_by_id["f1_dev_01_banker_round_v1"], 1))
                    c.set_mode("eval_frozen")
                    # Closed-loop Ep 1 (genuine completed solver trace)
                    r_cl1 = run_local_4b_episode(
                        run_id=args.run_id, episode_meta=dev_by_id["f1_dev_01_banker_round_v1"],
                        arm_name="local_networkidbd_gating", sidecar_mgr=mgr_idbd, coordinator=coord,
                        injection_policy="hybrid", max_turns=5,
                    )
                    local_results.append({k: v for k, v in r_cl1.items() if k != "modified_files"})
                    # Adapt strictly from genuine completed solver trace via synthesis.py + RetrievalDecisions!
                    c.set_mode("adapt")
                    decs = [RetrievalDecision(**d) for d in r_cl1.get("retrieval_decisions", [])]
                    ep_rec = build_episode_record(
                        episode_id=f"closedloop_{r_cl1['episode_id']}",
                        task_id=r_cl1["task_id"],
                        family=r_cl1["family"],
                        split="DEV",
                        era=r_cl1["era"],
                        task_brief=dev_by_id["f1_dev_01_banker_round_v1"]["task_brief"],
                        trace_text=r_cl1.get("final_visible_pytest", ""),
                        diff_summary=r_cl1.get("diff_summary", ""),
                        outcome_passed=r_cl1["outcome_passed"],
                        visible_tests_passed=r_cl1["visible_tests_passed"],
                        step_index=2,
                        modified_files=r_cl1.get("modified_files", {}),
                        initial_visible_pytest=r_cl1.get("initial_visible_pytest", ""),
                        final_visible_pytest=r_cl1.get("final_visible_pytest", ""),
                        authoritative_facts=dev_by_id["f1_dev_01_banker_round_v1"].get("authoritative_facts") or [],
                        retrieved_provenance_ids=r_cl1.get("retrieved_provenance_ids", []),
                        retrieval_decisions=decs,
                    )
                    w_cl = c.write(ep_rec)
                    con_cl = c.consolidate(ComputeBudget(max_steps=4))
                    c.set_mode("eval_frozen")
                    r_cl2 = run_local_4b_episode(
                        run_id=args.run_id, episode_meta=dev_by_id["f1_dev_02_reversal_v1"],
                        arm_name="local_networkidbd_gating", sidecar_mgr=mgr_idbd, coordinator=coord,
                        injection_policy="hybrid", max_turns=5,
                    )
                    local_results.append({k: v for k, v in r_cl2.items() if k != "modified_files"})
                    closed_loop_res = {
                        "ok": True,
                        "ep1_id": r_cl1["episode_id"],
                        "ep1_outcome_passed": r_cl1["outcome_passed"],
                        "ep1_rem_emitted": ep_rec.rem_phases is not None,
                        "ep1_failure_warning_emitted": ep_rec.failure_warning is not None,
                        "retrieval_decisions_supervised": len(decs),
                        "write_detail": w_cl.detail,
                        "consolidate_detail": con_cl.detail,
                        "ep2_id": r_cl2["episode_id"],
                        "ep2_outcome_passed": r_cl2["outcome_passed"],
                    }
                    print(f"  [Local] networkidbd_gating closed-loop OK: ep1_pass={r_cl1['outcome_passed']} decs={len(decs)} ep2_pass={r_cl2['outcome_passed']}", flush=True)

                # 7. mem1_4b (restored frozen <IS> snapshot -> 0.0 GiB VRAM CPU query while warm 4B worker stays resident!)
                mgr_m1 = SidecarManager("mem1_4b", cwd="/tmp/opencode")
                with mgr_m1 as c:
                    c.restore(mem1_frozen_snap_manifest, expected_sha256=mem1_frozen_snap_sha)
                    c.set_mode("eval_frozen")
                    for eid in ["f5_dev_01_explicit_deny_eval", "f5_dev_02_role_dag_expand"]:
                        r = run_local_4b_episode(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_mem1_4b",
                            sidecar_mgr=mgr_m1, coordinator=coord, injection_policy="hybrid", max_turns=5,
                        )
                        local_results.append({k: v for k, v in r.items() if k != "modified_files"})
                        print(f"  [Local] mem1_4b ep={eid} pass={r['outcome_passed']} swap={r['executive_telemetry']['swap_events']}", flush=True)

                # 8. metis_4b (stateful GPUCoordinator pre-turn swap + forced-restart restore verification!)
                # Stop warm worker first before loading Metis-4B!
                coord.worker.stop()
                mgr_metis2 = SidecarManager("metis_4b", cwd="/tmp/opencode", startup_timeout_s=180.0)
                c_m = mgr_metis2.start()
                c_m.write(_seed_record_from_dev_ep(dev_by_id["f2_dev_01_topo_priority_max"], 1))
                c_m.set_mode("eval_frozen")
                try:
                    for idx_m, eid in enumerate(["f2_dev_01_topo_priority_max", "f2_dev_02_exp_backoff_cap"]):
                        r = run_local_4b_episode(
                            run_id=args.run_id, episode_meta=dev_by_id[eid], arm_name="local_metis_4b_swap",
                            sidecar_mgr=mgr_metis2, coordinator=coord, injection_policy="pre_turn_inject",
                            max_turns=5, force_restart_test=(idx_m == 1),
                        )
                        local_results.append({k: v for k, v in r.items() if k != "modified_files"})
                        print(f"  [Local] metis_4b_swap ep={eid} pass={r['outcome_passed']} swaps={r['executive_telemetry']['swap_events']}", flush=True)
                finally:
                    mgr_metis2.stop()
            finally:
                coord.close()
    finally:
        shutil.rmtree(snap_dir, ignore_errors=True)

    # Confirm zero leftover episode sandboxes under /tmp/opencode/h1-h2-runs/
    leftover = [str(p) for p in RUNS_TMP_ROOT.rglob("*")] if RUNS_TMP_ROOT.exists() else []
    paid_usd = round(sum(float(r["executive_telemetry"]["shadow_api_usd"]) for r in paid_results), 6)
    paid_ok = (
        len(paid_results) <= 8
        and len(paid_results) > 0
        and paid_usd <= 2.00
        and all(r["split"] == "DEV" for r in paid_results)
        and all(r["executive_telemetry"]["plugin_telemetry"]["exists"] for r in paid_results)
        and any(r["executive_telemetry"]["plugin_telemetry"]["query_tool_calls"] > 0 for r in paid_results)
        and any(r["executive_telemetry"]["plugin_telemetry"]["pre_turn_injects"] > 0 for r in paid_results)
    )
    local_ok = (
        len(local_results) > 0
        and all(r["split"] == "DEV" for r in local_results)
        and bool(closed_loop_res.get("ok"))
        and any(bool(r["executive_telemetry"].get("swap_events")) for r in local_results)
    )

    report = {
        "schema": "evoh.item2b.dev_smoke_qualification/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "qualification_scope_note": "Strictly DEV-only harness/plugin/sidecar/swap/grader qualification; ZERO HOLDOUT/VAULT exposure and ZERO H1/H2 learning-efficacy claims.",
        "all_passed": paid_ok and local_ok and not leftover,
        "total_wall_s": round(time.perf_counter() - t_all, 2),
        "cloud_gpu_spend_usd": 0.0,
        "leftover_temp_sandboxes": leftover,
        "paid_opencode_v2_smoke": {
            "passed": paid_ok,
            "n_calls": len(paid_results),
            "max_calls_cap": 8,
            "total_shadow_api_usd": paid_usd,
            "shadow_cap_usd": 2.00,
            "episodes": paid_results,
        },
        "local_qwen3_4b_smoke": {
            "passed": local_ok,
            "n_episodes": len(local_results),
            "episodes": local_results,
        },
        "dev_closed_loop_integration": closed_loop_res,
    }
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Step 5 summary: all_passed={report['all_passed']} paid_calls={len(paid_results)} paid_usd=${paid_usd:.5f} local_eps={len(local_results)} leftover={len(leftover)}", flush=True)
    if not report["all_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
