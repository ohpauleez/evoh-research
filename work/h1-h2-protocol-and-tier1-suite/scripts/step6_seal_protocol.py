#!/usr/bin/env python3
"""Step 6: Generate and SHA-256-seal `data/protocol-spec.json` locking the pre-registered H1+H2
experimental protocol, suite manifest, Williams stream manifests, live verified model prices,
Item 2a actual RunPod spend, and exact Item 3 (10-arm) / Item 4 (11-arm) cost matrices."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM2A_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    item2a_rs = json.loads((ITEM2A_DIR / "data" / "readiness-summary.json").read_text(encoding="utf-8"))
    suite_manifest_path = ITEM2B_DIR / "suite" / "manifest.json"
    streams_dir = ITEM2B_DIR / "suite" / "streams"
    prereg_md = ITEM2B_DIR / "preregistration-protocol.md"
    tier2_md = ITEM2B_DIR / "tier2-transfer-boundary.md"

    locked_files = {
        "suite/manifest.json": sha256_file(suite_manifest_path),
        "suite/dev_oracle_hints.json": sha256_file(ITEM2B_DIR / "suite" / "dev_oracle_hints.json"),
        "suite/streams/item3_fixed_bank_dev.json": sha256_file(streams_dir / "item3_fixed_bank_dev.json"),
        "suite/streams/item4_holdout_orders.json": sha256_file(streams_dir / "item4_holdout_orders.json"),
        "suite/streams/item4_vault_orders.json": sha256_file(streams_dir / "item4_vault_orders.json"),
        "preregistration-protocol.md": sha256_file(prereg_md),
        "tier2-transfer-boundary.md": sha256_file(tier2_md),
    }

    item3_arms = [
        "no_memory",
        "h1_2x_immediate_inference",
        "h1_budget_matched_inference",
        "episodic_rag",
        "structured_procedural_docs",
        "shuffled_experience",
        "memo_lora_0.5b",
        "metis_4b",
        "mem1_4b",
        "networkidbd_gating",
    ]
    item4_arms = item3_arms + ["sleep_replay_0.5b"]

    spec: dict[str, Any] = {
        "schema": "evoh.item2b.protocol_spec/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "isolated_from_evoh_a_and_b": True,
        "runtime_standard": {
            "transformers_version": "5.27.1",
            "opencode_version": "2.4.5",
            "opencode_plugin_version": "2.4.5",
            "network_mode_primary": "online_logged",
        },
        "executive_strata": [
            {
                "stratum": "strong_paid",
                "model_ref": "github-copilot/gpt-6.1-sol#medium",
                "transport": "opencode_v2_plugin",
                "shadow_rates_usd_per_mtok": {"input": 2.0, "output": 10.0, "cache_read": 0.10},
            },
            {
                "stratum": "mid_paid",
                "model_ref": "github-copilot/gpt-6-luna#medium",
                "transport": "opencode_v2_plugin",
                "shadow_rates_usd_per_mtok": {"input": 0.10, "output": 0.50, "cache_read": 0.01},
            },
            {
                "stratum": "weak_local_4b",
                "model_ref": "local/Qwen/Qwen3-4B",
                "enable_thinking": False,
                "transport": "local_rocm_worker",
                "shadow_rates_usd_per_mtok": {"input": 0.0, "output": 0.0, "cache_read": 0.0},
            },
        ],
        "transport_pooling_policy": {
            "pool_plugin_and_headless_fallback": False,
            "headless_cli_fallback_item2b_status": "unit_and_mock_qualified_only",
        },
        "arms": {
            "item3_fixed_bank_core": item3_arms,
            "item3_arm_count": len(item3_arms),
            "item4_closed_loop_core": item4_arms,
            "item4_arm_count": len(item4_arms),
            "dev_only_diagnostic": ["oracle_dev_only"],
            "optional_sensitivity": ["memo_lora_1.5b", "mem1_1.5b"],
            "excluded_per_item2a_trial_b": ["normalized_meta_step_lora_unpreconditioned"],
        },
        "item2a_verified_setup_costs_usd": {
            "mem1_4b_run2_authoritative_est_usd": item2a_rs["storage_and_spend"]["runpod_run2_estimated_usd"],
            "mem1_4b_cumulative_est_usd": item2a_rs["storage_and_spend"]["total_cloud_spend_estimated_usd"],
            "local_rocm_spend_usd": 0.0,
        },
        "cost_accounting": {
            "total_cost_formula": "C_total,arm(N) = C_exec,arm + C_setup / N + C_write+consolidate + C_query",
            "gpu_rate_sensitivity_usd_per_hr": [0.0, 0.25, 1.09],
            "amortization_horizons_n": [20, 50, 100, 250, 500],
            "h1_budget_match_tolerance_frac": 0.10,
            "h1_unmatched_fallback": "pareto_quality_cost_frontier_no_equal_compute_claim",
            "item3_single_pass_executions_n48": 13 * 48,
            "item3_reference_executions_n100": 13 * 100,
            "item4_single_order_executions_n48": 14 * 48,
            "item4_per_stratum_f6_fresh_controls_7_memory_arms_n8": 7 * 8,
            "item4_reference_executions_n100_plus_7arm_f6_reset": (14 * 100) + (7 * 16),
            "item4_williams_orders": {
                "weak_local_4b": 10,
                "mid_paid_luna": 10,
                "strong_paid_sol": 2,
                "strong_paid_sol_design_label": "mirrored_reversed_2_sequence_pair",
            },
        },
        "statistical_plan": {
            "within_suite_primary_inference": "paired_order_block_permutation_and_family_block_bootstrap_95ci",
            "multiplicity_correction": "holm_bonferroni",
            "family_cluster_count": {"early_families": 5, "late_plasticity_families": 1},
            "singleton_task_clustering_forbidden": True,
            "secondary_descriptive_item3": "mcnemar_exact",
            "separate_newly_solved_and_regressions": True,
        },
        "tier1_to_tier2_promotion_rules": {
            "min_strata_net_positive_vs_no_memory": 2,
            "max_regression_rate_of_baseline_solved": 0.10,
            "min_v1_to_v2_migration_accuracy": 0.50,
            "max_breakeven_horizon_n": 250,
            "metis_research_only_license": "PolyForm-Noncommercial-1.0.0",
        },
        "sealed_artifact_sha256": locked_files,
    }
    canon = json.dumps(spec, sort_keys=True).encode("utf-8")
    spec["protocol_spec_sha256"] = hashlib.sha256(canon).hexdigest()

    out_path = ITEM2B_DIR / "data" / "protocol-spec.json"
    out_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    print(f"Sealed protocol spec -> {out_path} (sha256={spec['protocol_spec_sha256'][:16]}...)")


if __name__ == "__main__":
    main()
