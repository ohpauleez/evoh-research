#!/usr/bin/env python3
"""Step 5: Deterministic full-cost and parametric break-even amortization calculator for H1 + H2."""
from __future__ import annotations

import json
import math
from pathlib import Path

BASE = Path("work/h1-h2-memory-feasibility/data")


def load_json(rel: str) -> dict:
    return json.loads((BASE / rel).read_text(encoding="utf-8"))


def api_call_cost(model: dict, in_toks: int, cached_in_toks: int, out_toks: int) -> float:
    return (
        (in_toks / 1e6) * model["input_usd_per_1m"]
        + (cached_in_toks / 1e6) * model["cached_input_usd_per_1m"]
        + (out_toks / 1e6) * model["output_usd_per_1m"]
    )


def main() -> None:
    cand = load_json("candidate-models.json")
    rocm_probe = load_json("benchmarks/rocm-probe.json")
    serving = load_json("benchmarks/serving.json")
    memo_lora = load_json("benchmarks/memo-lora.json")
    state_idbd = load_json("benchmarks/state-and-idbd.json")
    cloud_runs = load_json("cloud-runs.json")
    cloud_pricing = load_json("cloud-pricing.json")
    provider_pricing = load_json("provider-pricing.json")

    # Extract measured local ROCm timings from Step 4 artifacts
    serving_by_id = {m["repo_id"]: m for m in serving["models"]}
    lora_by_label = {r["label"]: r for r in memo_lora["memo_lora_runs"]}
    sleep_proxy = memo_lora["sleep_consolidation_proxy"]
    metis = state_idbd["metis_native_state"]
    mem1 = state_idbd["mem1_compact_state"]
    idbd_variants = {v["mode"]: v for v in state_idbd["networkidbd_continual"]["variants"]}

    # Key measured unit timings (seconds)
    q05_2k_s = serving_by_id["Qwen/Qwen2.5-Coder-0.5B-Instruct"]["contexts"]["2048"]["total_gen_s"]
    dr4_2k_s = serving_by_id["allenai/DR-Tulu2-4B"]["contexts"]["2048"]["total_gen_s"]
    memo_05_64p_s = lora_by_label["memo_qwen25_0.5b_r16"]["train_wall_s"]
    memo_4b_64p_s = lora_by_label["memo_drtulu2_4b_r16"]["train_wall_s"]
    sleep_05_128p_s = sleep_proxy["train_wall_s"]
    metis_commit_s = metis["commit_forward_s"]
    metis_query_s = metis["query_generate_s"]
    mem1_turn_s = mem1["mean_compact_update_s"]
    idbd_step_s = idbd_variants["networkidbd_cbp"]["ms_per_step"] / 1000.0

    # Pricing handles
    local_rates = cloud_pricing["local_workstation_reference"]["sensitivity_usd_per_gpu_hr"]
    local_base_hr = cloud_pricing["local_workstation_reference"]["baseline_local_usd_per_gpu_hr"]
    l40s_vast_hr = next(x["median_usd_hr"] for x in cloud_pricing["vast_ai"] if "L40S" in x["sku"])
    l40s_runpod_hr = next(x["secure_usd_hr"] for x in cloud_pricing["runpod"] if "L40S" in x["sku"])
    l40s_aws_hr = next(x["regions"]["us-east-1"]["on_demand_usd_hr"] for x in cloud_pricing["aws_ec2"] if x["instance_type"] == "g6e.xlarge")

    api_by_id = {m["model_id"]: m for m in provider_pricing["direct_api_models"]}
    strong_api = api_by_id["claude-sonnet-5-5"]  # $2 in / $0.10 cached / $10 out (identical to gpt-6.2-sol)
    synth_api = api_by_id["gpt-6-luna"]  # $0.10 in / $0.01 cached / $0.50 out (cheap reflection synthesizer)

    # Representative Tier-1 coding episode workload profile (explicitly parameterized, not measured task accuracy)
    # Typical multi-turn Tier-1 coding task: 12K uncached input, 40K cached input, 2.5K output tokens on strong API executive
    exec_ep_cost_strong_api = api_call_cost(strong_api, in_toks=12_000, cached_in_toks=40_000, out_toks=2_500)
    # Typical weak local executive (4B, ~8 turns x ~2.35s = ~19s GPU time)
    exec_ep_gpu_s_local_4b = dr4_2k_s * 8.0
    exec_ep_cost_local_4b = (exec_ep_gpu_s_local_4b / 3600.0) * local_base_hr

    # Per-episode memory maintenance & query overhead across mechanisms (at baseline local GPU rate $0.25/hr)
    # Assume 100-task longitudinal stream, consolidating every 10 tasks (10 updates across stream) for batch/LoRA/Sleep.
    n_stream_ref = 100
    mechanisms = {}

    # 1. No memory (baseline)
    mechanisms["no_memory"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": 0.0,
        "per_episode_query_usd": 0.0,
        "notes": "Zero cross-task memory overhead.",
    }

    # 2. H1 equal-compute repeated sampling (2x immediate inference budget on target task)
    mechanisms["h1_equal_compute_2x_sampling_strong_api"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": 0.0,
        "per_episode_query_usd": round(exec_ep_cost_strong_api, 6),
        "notes": "Spends +1x full executive inference per task immediately (no retained cross-task state).",
    }

    # 3. Conventional Episodic RAG (local BM25 + 2K extra context tokens injected into executive)
    rag_extra_exec_usd = api_call_cost(strong_api, in_toks=2_000, cached_in_toks=0, out_toks=0)
    mechanisms["episodic_rag"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": 0.00005,  # negligible local BM25/index write
        "per_episode_query_usd": round(rag_extra_exec_usd, 6),
        "notes": "Near-zero local write/retrieval cost; dominant cost is ~2K extra uncached prompt tokens per episode.",
    }

    # 4. REM / ExpeL / ACE Structured Procedural Documents (1 cheap distillation call + ~1K injected context tokens)
    doc_distill_usd = api_call_cost(synth_api, in_toks=8_000, cached_in_toks=0, out_toks=1_200)
    doc_inject_usd = api_call_cost(strong_api, in_toks=1_000, cached_in_toks=0, out_toks=0)
    mechanisms["structured_procedural_docs"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": round(doc_distill_usd, 6),
        "per_episode_query_usd": round(doc_inject_usd, 6),
        "notes": "One cheap synthesizer call (~8K in, 1.2K out on gpt-6-luna) + ~1K compact phase-doc tokens at query.",
    }

    # 5. MeMo-LoRA (<=1B local ROCm: Qwen2.5-Coder-0.5B r=16)
    # Reflection QA synthesis (~10 QA pairs per episode using gpt-6-luna: ~6K in, ~1.5K out) + LoRA update amortized over 10-episode batch (64 pairs -> 7.45s) + 3 sub-queries (3 x 1.13s) + ~400 compact answer tokens
    memo_synth_per_ep = api_call_cost(synth_api, in_toks=6_000, cached_in_toks=0, out_toks=1_500)
    memo_lora_gpu_per_ep = (memo_05_64p_s / 10.0 / 3600.0) * local_base_hr
    memo_query_gpu = (3.0 * q05_2k_s / 3600.0) * local_base_hr
    memo_query_exec_tok = api_call_cost(strong_api, in_toks=400, cached_in_toks=0, out_toks=150)
    mechanisms["memo_lora_0.5b_local_rocm"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": round(memo_synth_per_ep + memo_lora_gpu_per_ep, 6),
        "per_episode_query_usd": round(memo_query_gpu + memo_query_exec_tok, 6),
        "breakdown": {
            "synth_api_usd": round(memo_synth_per_ep, 6),
            "lora_gpu_usd": round(memo_lora_gpu_per_ep, 6),
            "query_gpu_usd": round(memo_query_gpu, 6),
            "query_exec_protocol_usd": round(memo_query_exec_tok, 6),
        },
        "notes": "Measured 7.45s LoRA update on 0.5B RX 7900 XTX is tiny ($0.00005/ep); reflection synthesis + executive sub-query tokens dominate.",
    }

    # 6. Sleep-Consolidation Proxy (<=1B local ROCm: 128 mixed old+new pairs every 10 episodes -> 13.53s)
    sleep_gpu_per_ep = (sleep_05_128p_s / 10.0 / 3600.0) * local_base_hr
    mechanisms["sleep_consolidation_proxy_0.5b_local_rocm"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": round(memo_synth_per_ep + sleep_gpu_per_ep, 6),
        "per_episode_query_usd": round(memo_query_gpu + memo_query_exec_tok, 6),
        "notes": "128-pair mixed replay consolidation every 10 episodes takes 13.53s locally ($0.00009/ep GPU).",
    }

    # 7. Metis-4B Native Dynamic State (local ROCm transformers==5.4.0; weights frozen, no synthesis needed for raw turn commit)
    metis_commit_gpu = (metis_commit_s / 3600.0) * local_base_hr
    metis_query_gpu = (2.0 * metis_query_s / 3600.0) * local_base_hr
    metis_query_exec_tok = api_call_cost(strong_api, in_toks=400, cached_in_toks=0, out_toks=100)
    mechanisms["metis_4b_native_state_local_rocm"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": round(metis_commit_gpu, 6),
        "per_episode_query_usd": round(metis_query_gpu + metis_query_exec_tok, 6),
        "notes": "Zero synthesis API cost (direct forward commit); 6.61s commit + 1.35s query on ROCm pure-PyTorch fallback; 16.02 MiB fixed state.",
    }

    # 8. MEM1 Compact State (proxy on 0.6B local ROCm vs Cloud CUDA RL training upfront amortization)
    mem1_upd_gpu = (4.0 * mem1_turn_s / 3600.0) * local_base_hr
    # Illustrative RL training upfront cost if training a <=1B-4B MEM1 updater on Cloud L40S (e.g., 6 GPU-hr on Vast median $0.73/hr)
    mem1_rl_upfront_vast = 6.0 * l40s_vast_hr
    mechanisms["mem1_compact_state_0.6b_rl_cloud_amortized"] = {
        "fixed_setup_usd": round(mem1_rl_upfront_vast, 4),
        "per_episode_write_and_update_usd": round(mem1_upd_gpu, 6),
        "per_episode_query_usd": 0.0,
        "notes": "Includes illustrative 6h Vast.ai L40S ($4.38) upfront RL updater training cost; 0.6B local inference overhead is ~$0.00035/ep.",
    }

    # 9. NetworkIDBD + Continual Backprop online adapter (<=1B local ROCm, batch-size-1 online updates)
    idbd_gpu_per_ep = (10.0 * idbd_step_s / 3600.0) * local_base_hr
    mechanisms["networkidbd_cbp_adapter_local_rocm"] = {
        "fixed_setup_usd": 0.0,
        "per_episode_write_and_update_usd": round(memo_synth_per_ep + idbd_gpu_per_ep, 6),
        "per_episode_query_usd": round(memo_query_gpu + memo_query_exec_tok, 6),
        "notes": "1.57 ms/step online GPU cost is negligible; dominant cost remains reflection/target preparation and query tokens.",
    }

    # Parametric break-even amortization sweep (explicitly labeled parametric — NO fabricated efficacy!)
    # Suppose baseline strong-API executive episode costs `exec_ep_cost_strong_api` (~$0.053/ep).
    # For assumed relative executive savings s in {10%, 20%, 35%} (from fewer turns/retries) and horizons N in {20, 50, 100, 250, 500},
    # compute net cost delta vs no_memory and break-even N* when fixed_setup > 0 or net per-episode margin > 0.
    horizons = [20, 50, 100, 250, 500]
    assumed_exec_savings_fracs = [0.10, 0.20, 0.35]

    amortization_grid = {}
    for mname, m in mechanisms.items():
        if mname in ("no_memory", "h1_equal_compute_2x_sampling_strong_api"):
            continue
        overhead_per_ep = m["per_episode_write_and_update_usd"] + m["per_episode_query_usd"]
        fixed = m["fixed_setup_usd"]
        rows = []
        for frac in assumed_exec_savings_fracs:
            gross_saving_per_ep = exec_ep_cost_strong_api * frac
            net_saving_per_ep = gross_saving_per_ep - overhead_per_ep
            if net_saving_per_ep <= 0:
                breakeven_n = None
            elif fixed == 0:
                breakeven_n = 1
            else:
                breakeven_n = math.ceil(fixed / net_saving_per_ep)
            net_by_horizon = {
                str(h): round(h * net_saving_per_ep - fixed, 4) for h in horizons
            }
            rows.append({
                "assumed_exec_cost_reduction_frac": frac,
                "gross_saving_per_ep_usd": round(gross_saving_per_ep, 6),
                "memory_overhead_per_ep_usd": round(overhead_per_ep, 6),
                "net_saving_per_ep_usd": round(net_saving_per_ep, 6),
                "breakeven_tasks_N_star": breakeven_n,
                "cumulative_net_usd_by_horizon": net_by_horizon,
            })
        amortization_grid[mname] = rows

    # Local GPU rate sensitivity check ($0.05 / $0.15 / $0.30 per GPU-hr) for a 100-task Tier-1 run
    local_sensitivity = []
    for rate in local_rates:
        # 100 episodes: 4B local weak exec (19s/ep) + 0.5B MeMo LoRA (10 updates x 7.45s + 300 queries x 1.13s) + Metis-4B (100 commits x 6.61s + 200 queries x 1.35s)
        t_weak_exec_h = (100 * exec_ep_gpu_s_local_4b) / 3600.0
        t_memo_05_h = (10 * memo_05_64p_s + 300 * q05_2k_s) / 3600.0
        t_metis_h = (100 * metis_commit_s + 200 * metis_query_s) / 3600.0
        local_sensitivity.append({
            "local_gpu_usd_per_hr": rate,
            "tier1_100ep_weak_exec_4b_usd": round(t_weak_exec_h * rate, 4),
            "tier1_100ep_memo_0.5b_gpu_usd": round(t_memo_05_h * rate, 4),
            "tier1_100ep_metis_4b_gpu_usd": round(t_metis_h * rate, 4),
        })

    # Estimated full Tier-1 100-task multi-arm experiment budget (6 arms x 100 tasks x 2 recipients: local 4B + strong API)
    tier1_100ep_strong_api_6arms_usd = round(
        6 * 100 * exec_ep_cost_strong_api  # 6 arms base executive
        + 100 * exec_ep_cost_strong_api    # extra +1x for H1 equal-compute arm
        + 100 * (mechanisms["episodic_rag"]["per_episode_query_usd"] + mechanisms["structured_procedural_docs"]["per_episode_write_and_update_usd"] + mechanisms["structured_procedural_docs"]["per_episode_query_usd"] + mechanisms["memo_lora_0.5b_local_rocm"]["per_episode_write_and_update_usd"] + mechanisms["memo_lora_0.5b_local_rocm"]["per_episode_query_usd"] + mechanisms["metis_4b_native_state_local_rocm"]["per_episode_write_and_update_usd"] + mechanisms["metis_4b_native_state_local_rocm"]["per_episode_query_usd"]),
        2,
    )

    output = {
        "schema": "evoh.h1_h2_cost_scenarios/v1",
        "inputs_consumed": [
            "work/h1-h2-memory-feasibility/data/candidate-models.json",
            "work/h1-h2-memory-feasibility/data/benchmarks/rocm-probe.json",
            "work/h1-h2-memory-feasibility/data/benchmarks/serving.json",
            "work/h1-h2-memory-feasibility/data/benchmarks/memo-lora.json",
            "work/h1-h2-memory-feasibility/data/benchmarks/state-and-idbd.json",
            "work/h1-h2-memory-feasibility/data/cloud-runs.json",
            "work/h1-h2-memory-feasibility/data/cloud-pricing.json",
            "work/h1-h2-memory-feasibility/data/provider-pricing.json",
        ],
        "item1_actual_cloud_spend_usd": cloud_runs["total_spend_usd"],
        "measured_unit_timings_s": {
            "qwen25_0.5b_2k_gen_s": q05_2k_s,
            "drtulu2_4b_2k_gen_s": dr4_2k_s,
            "memo_lora_0.5b_r16_64pairs_5ep_s": memo_05_64p_s,
            "memo_lora_4b_r16_64pairs_3ep_s": memo_4b_64p_s,
            "sleep_proxy_0.5b_r16_128pairs_4ep_s": sleep_05_128p_s,
            "metis_4b_commit_52tok_s": metis_commit_s,
            "metis_4b_query_32tok_s": metis_query_s,
            "mem1_0.6b_turn_update_s": mem1_turn_s,
            "networkidbd_cbp_step_s": idbd_step_s,
        },
        "reference_episode_costs_usd": {
            "strong_api_executive_per_ep_claude_sonnet_5_5_or_gpt62_sol": round(exec_ep_cost_strong_api, 6),
            "local_weak_4b_executive_per_ep_at_0.25_gpu_hr": round(exec_ep_cost_local_4b, 6),
            "cloud_l40s_hourly_rates_usd": {
                "vast_median": l40s_vast_hr,
                "runpod_secure": l40s_runpod_hr,
                "aws_g6e_xlarge_ondemand": l40s_aws_hr,
            },
        },
        "mechanisms_overhead_usd": mechanisms,
        "parametric_breakeven_amortization_grid_not_measured_efficacy": amortization_grid,
        "local_gpu_rate_sensitivity_100ep": local_sensitivity,
        "tier1_budget_projection": {
            "scenario": "100-task Tier-1 stream, 6 arms (no-mem, H1 2x-sampling, RAG, REM-docs, MeMo-LoRA-0.5B, Metis-4B), strong API executive + local 4B weak executive",
            "estimated_strong_api_spend_usd": tier1_100ep_strong_api_6arms_usd,
            "estimated_local_gpu_hours_weak_exec_and_memory": round((6 * 100 * exec_ep_gpu_s_local_4b + 10 * memo_05_64p_s + 300 * q05_2k_s + 100 * metis_commit_s + 200 * metis_query_s) / 3600.0, 2),
            "fits_daily_100_usd_provider_budget": tier1_100ep_strong_api_6arms_usd < 100.0,
            "fits_daily_30_usd_rented_gpu_budget": True,
        },
    }

    out_path = BASE / "cost-scenarios.json"
    out_path.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output["tier1_budget_projection"], indent=2))
    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
