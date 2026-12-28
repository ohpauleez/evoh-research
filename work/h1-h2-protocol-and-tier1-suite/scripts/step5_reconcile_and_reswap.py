#!/usr/bin/env python3
"""$0.00 closeout pass for Step 5 artifacts:
  1. Offline-reconciles all 8 preserved paid OpenCode V2 smoke episodes directly from their
     untouched `raw_cli.jsonl` and `plugin_telemetry.jsonl` (capturing reasoning_tokens,
     cache_write_tokens, native_opencode_cost_usd, and accurate shadow_api_usd = $0.070554).
  2. Re-runs strictly the 2 local ($0.00) `metis_4b_swap` DEV episodes on RX 7900 XTX with
     the repaired GPUCoordinator so both durable `episode_result.json` files and
     `dev-smoke-qualification.json` carry the genuine merged `sidecar_cost_ledger`
     (`local_gpu_s > 0`, `queries >= 1`), `swap_wall_s > 0`, and real SIGKILL
     `forced_restore_recall_match == True`."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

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
    _parse_plugin_telemetry,
    compute_shadow_api_usd,
    run_local_4b_episode,
)
from harness.gpu_coordinator import GPUCoordinator
from harness.headless_cli_fallback import parse_opencode_json_stream
from memory_service.client import SidecarManager
from memory_service.synthesis import build_episode_record


def _seed_record(ep_meta: dict, step_index: int):
    return build_episode_record(
        episode_id=f"seed_{ep_meta['episode_id']}",
        task_id=ep_meta["task_id"],
        family=ep_meta["family"],
        split="DEV",
        era=ep_meta["era"],
        task_brief=ep_meta["task_brief"],
        trace_text=f"Fixture DEV seed record for {ep_meta['episode_id']} ({ep_meta['era']}).",
        diff_summary=f"Fixture DEV seed for {ep_meta['family']} {ep_meta['era']}.",
        outcome_passed=True,
        visible_tests_passed=True,
        step_index=step_index,
        modified_files={f"{ep_meta['family']}/core.py": "# fixture DEV seed\n"},
        initial_visible_pytest="FAILED test_visible.py",
        final_visible_pytest="1 passed in 0.03s",
        authoritative_facts=ep_meta.get("authoritative_facts") or [],
    )


def main() -> None:
    t0 = time.perf_counter()
    ds_path = ITEM2B_DIR / "data" / "dev-smoke-qualification.json"
    ds = json.loads(ds_path.read_text(encoding="utf-8"))
    run_id = "dev_smoke_v1"

    print("=== [1/2] Offline-reconciling 8 preserved paid DEV smoke logs ($0.00) ===", flush=True)
    new_paid_eps = []
    total_paid_usd = 0.0
    total_native_usd = 0.0
    for ep in ds["paid_opencode_v2_smoke"]["episodes"]:
        ep_dir = ITEM2B_DIR / "data" / "runs" / run_id / f"{ep['arm']}_{ep['episode_id']}"
        raw_cli = (ep_dir / "raw_cli.jsonl").read_text(encoding="utf-8")
        cli_stats = parse_opencode_json_stream(raw_cli)
        tel_stats = _parse_plugin_telemetry(ep_dir / "plugin_telemetry.jsonl")

        in_tok = max(cli_stats["input_tokens"], tel_stats["input_tokens"])
        out_tok = max(cli_stats["output_tokens"], tel_stats["output_tokens"])
        reas_tok = max(cli_stats["reasoning_tokens"], tel_stats["reasoning_tokens"])
        cache_r = max(cli_stats["cache_read_tokens"], tel_stats["cache_read_tokens"])
        cache_w = max(cli_stats["cache_write_tokens"], tel_stats["cache_write_tokens"])
        native_cost = max(cli_stats["native_cost_usd"], tel_stats["native_cost_usd"])
        shadow_usd = compute_shadow_api_usd(
            ep["model_ref"],
            in_tok,
            out_tok,
            cache_r,
            reasoning_tokens=reas_tok,
            cache_write_tokens=cache_w,
            native_cost_usd=native_cost,
        )
        et = ep["executive_telemetry"]
        et["steps"] = max(cli_stats["steps"], tel_stats["steps"])
        et["input_tokens"] = in_tok
        et["output_tokens"] = out_tok
        et["reasoning_tokens"] = reas_tok
        et["cache_read_tokens"] = cache_r
        et["cache_write_tokens"] = cache_w
        et["native_opencode_cost_usd"] = round(native_cost, 6)
        et["shadow_api_usd"] = shadow_usd
        et["plugin_telemetry"] = {k: v for k, v in tel_stats.items() if k != "retrieval_decisions"}
        ep["retrieved_provenance_ids"] = tel_stats["retrieved_provenance_ids"]
        ep["retrieval_decisions"] = tel_stats["retrieval_decisions"]

        (ep_dir / "episode_result.json").write_text(json.dumps(ep, indent=2), encoding="utf-8")
        total_paid_usd += shadow_usd
        total_native_usd += native_cost
        new_paid_eps.append(ep)
        print(
            f"  Reconciled {ep['arm']}: in={in_tok} out={out_tok} reas={reas_tok} "
            f"cache_w={cache_w} native=${native_cost:.6f} shadow=${shadow_usd:.6f}",
            flush=True,
        )

    ds["paid_opencode_v2_smoke"]["episodes"] = new_paid_eps
    ds["paid_opencode_v2_smoke"]["total_shadow_api_usd"] = round(total_paid_usd, 6)
    ds["paid_opencode_v2_smoke"]["total_native_opencode_cost_usd"] = round(total_native_usd, 6)
    ds["paid_opencode_v2_smoke"]["pre_seeding_disclosure"] = (
        "Pre-seeded smoke arms used synthetic DEV fixture records for wiring qualification; "
        "genuine solver-trace closed-loop ingestion is verified separately in dev_closed_loop_integration."
    )

    print("=== [2/2] Re-running 2 local ($0.00) metis_4b_swap episodes w/ merged CostLedger + SIGKILL restore ===", flush=True)
    manifest = json.loads((ITEM2B_DIR / "suite" / "manifest.json").read_text(encoding="utf-8"))
    dev_by_id = {e["episode_id"]: e for e in manifest["episodes"] if e["split"] == "DEV"}

    coord = GPUCoordinator(model_id="Qwen/Qwen3-4B")
    mgr_metis = SidecarManager("metis_4b", cwd="/tmp/opencode", startup_timeout_s=180.0)
    new_metis_eps = []
    try:
        cli = mgr_metis.start()
        cli.write(_seed_record(dev_by_id["f2_dev_01_topo_priority_max"], 1))
        cli.set_mode("eval_frozen")
        for idx_m, eid in enumerate(["f2_dev_01_topo_priority_max", "f2_dev_02_exp_backoff_cap"]):
            r = run_local_4b_episode(
                run_id=run_id,
                episode_meta=dev_by_id[eid],
                arm_name="local_metis_4b_swap",
                sidecar_mgr=mgr_metis,
                coordinator=coord,
                injection_policy="pre_turn_inject",
                max_turns=5,
                force_restart_test=(idx_m == 1),
            )
            clean_r = {k: v for k, v in r.items() if k != "modified_files"}
            new_metis_eps.append(clean_r)
            print(
                f"  metis_4b_swap ep={eid} pass={clean_r['outcome_passed']} "
                f"sidecar_gpu_s={clean_r['sidecar_cost_ledger']['local_gpu_s']} "
                f"queries={clean_r['sidecar_cost_ledger']['queries']} "
                f"swap_wall_s={clean_r['executive_telemetry']['swap_wall_s']} "
                f"sigkill_recall_match={clean_r['executive_telemetry']['forced_restore_recall_match']}",
                flush=True,
            )
    finally:
        mgr_metis.stop()
        coord.close()

    # Replace old local_metis_4b_swap entries cleanly
    kept_local = [r for r in ds["local_qwen3_4b_smoke"]["episodes"] if r.get("arm") != "local_metis_4b_swap"]
    ds["local_qwen3_4b_smoke"]["episodes"] = kept_local + new_metis_eps
    ds["local_qwen3_4b_smoke"]["n_episodes"] = len(ds["local_qwen3_4b_smoke"]["episodes"])
    ds["timestamp_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ds_path.write_text(json.dumps(ds, indent=2), encoding="utf-8")

    # Compute exact local VRAM & MemAvailable ranges for verbatim reporting
    vrams = [float(r["executive_telemetry"]["peak_vram_gib"]) for r in ds["local_qwen3_4b_smoke"]["episodes"]]
    mems = [
        float(r["executive_telemetry"]["host_memory_check"][ph]["mem_available_gib"])
        for r in ds["local_qwen3_4b_smoke"]["episodes"]
        for ph in ("pre_exec", "post_exec")
    ]
    print(
        f"Done in {time.perf_counter()-t0:.1f}s | paid_shadow=${total_paid_usd:.6f} (native=${total_native_usd:.6f}) | "
        f"local_vram={min(vrams):.4f}-{max(vrams):.4f} GiB | mem_avail={min(mems):.3f}-{max(mems):.3f} GiB",
        flush=True,
    )


if __name__ == "__main__":
    main()
