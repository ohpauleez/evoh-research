#!/usr/bin/env python3
"""Step 7 (Final v3): Stdlib validator for all Item 2a (h1-h2-model-mechanisms-build) artifacts."""
from __future__ import annotations

import hashlib
import json
import math
import py_compile
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"
DATA_DIR = ITEM_DIR / "data"
TOOLING_DIR = REPO_ROOT / "tooling"
ITEM_ARTIFACTS = TOOLING_DIR / "h1-h2-feasibility" / "item2a_artifacts"

SECRET_PATTERNS = [
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("hf_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws_akid", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("runpod_key", re.compile(r"\brpa_[A-Za-z0-9]{20,}\b")),
    ("privkey_pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def check(name: str, ok: bool, detail: Any = None) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def main() -> None:
    checks: list[dict[str, Any]] = []

    # 1. Valid JSON across data/**/*.json
    json_files = sorted(DATA_DIR.rglob("*.json"))
    parsed_json: dict[str, Any] = {}
    bad_json: list[str] = []
    for jf in json_files:
        if jf.name == "validation.json":
            continue
        try:
            parsed_json[jf.name] = json.loads(jf.read_text(encoding="utf-8"))
        except Exception as exc:
            bad_json.append(f"{jf.name}: {exc}")
    required_jsons = [
        "environment.json",
        "metis-tf527-parity.json",
        "metis-guards.json",
        "networkidbd-scalar.json",
        "networkidbd-lora.json",
        "mem1-1.5b-local.json",
        "mem1-4b-runpod.json",
        "runpod-runs.json",
        "readiness-summary.json",
    ]
    missing_jsons = [n for n in required_jsons if n not in parsed_json]
    checks.append(
        check(
            "json_validity_and_completeness",
            not bad_json and not missing_jsons,
            {"parsed": sorted(parsed_json.keys()), "bad": bad_json, "missing": missing_jsons},
        )
    )

    # 2. All authored Python files compile + runtime unit checks on KL & strict EM
    py_files = sorted(
        list((ITEM_DIR / "src").glob("*.py"))
        + list((ITEM_DIR / "scripts").glob("*.py"))
        + [ITEM_DIR / "validate-artifacts.py"]
    )
    compile_errors: list[str] = []
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except Exception as exc:
            compile_errors.append(f"{pf.name}: {exc}")

    sys.path.insert(0, str(ITEM_DIR / "src"))
    import torch
    from mem1_env import score_mem1_outcome
    from mem1_grpo import tokenwise_schulman_kl

    kl_val = tokenwise_schulman_kl(torch.tensor([1.0, -1.0]), torch.tensor([0.0, 0.0])).item()
    kl_expected = 0.5 * ((math.exp(1.0) - 2.0) + (math.exp(-1.0)))
    kl_ok = abs(kl_val - kl_expected) < 1e-5
    strict_em_ok = (
        score_mem1_outcome("17", ["7"])["exact_match"] == 0.0
        and score_mem1_outcome("not sqlite-v2 but sqlite-v9", ["sqlite-v2"])["exact_match"] == 0.0
        and score_mem1_outcome("X-Vault-Token-V10", ["X-Vault-Token-V1"])["exact_match"] == 0.0
        and score_mem1_outcome("4040; FLAG_X_11", ["4040", "FLAG_X_11"])["exact_match"] == 1.0
    )
    checks.append(
        check(
            "python_compile_and_math_unit_checks",
            not compile_errors and len(py_files) >= 11 and kl_ok and strict_em_ok,
            {"py_count": len(py_files), "errors": compile_errors, "kl_unit_ok": kl_ok, "strict_em_ok": strict_em_ok},
        )
    )

    # 3. Step 2 Metis parity + all 9 hardened state-isolation/atomicity guards
    metis = parsed_json.get("metis-tf527-parity.json", {})
    mguards = parsed_json.get("metis-guards.json", {})
    ms = metis.get("parity_summary", {})
    lc = ms.get("lifecycle_checks", {})
    metis_ok = (
        metis.get("parity_passed") is True
        and ms.get("missing_keys") == 0
        and ms.get("unexpected_keys") == 0
        and ms.get("active_memory_layer_count") == 8
        and ms.get("state_tensor_count") == 16
        and ms.get("only_state_and_key_state_serialized") is True
        and ms.get("eval_frozen_guard_passed") is True
        and ms.get("same_version_wrapper_bit_exact") is True
        and float(ms.get("same_version_wrapper_vs_stock_qwen35_max_abs_logit_diff", 99.0)) <= 1e-4
        and float(ms.get("same_version_cached_decode2_max_abs_logit_diff", 99.0)) <= 1e-4
        and float(ms.get("cross_version_overall_max_abs_logit_diff", 99.0)) <= 0.30
        and float(ms.get("cross_version_min_cosine_similarity", 0.0)) >= 0.9995
        and ms.get("top1_argmax_match_rate") == 1.0
        and ms.get("answer_exact_match_rate") == 1.0
        and bool(lc) and all(lc.values())
        and mguards.get("all_guards_passed") is True
        and mguards.get("singleton_state_intact_after_b2_eval_frozen_generate") is True
        and mguards.get("atomic_restore_bad_snapshot_rejected") is True
        and mguards.get("atomic_restore_partial_key_rejected") is True
        and mguards.get("atomic_restore_mismatched_batch_rejected") is True
        and mguards.get("atomic_restore_meta_conversion_failure_rejected") is True
        and mguards.get("state_intact_after_meta_conversion_failure") is True
        and mguards.get("apply_dtype_transfer_moved_state_and_recalled") is True
        and mguards.get("mismatched_multibatch_read_blocked") is True
        and mguards.get("train_eval_propagated_to_wrappers") is True
    )
    checks.append(check("step2_metis_tf527_parity_and_9_guards", metis_ok, {"parity": ms, "guards": mguards}))

    # 4. Step 3 NetworkIDBD Gates 1(i)/(ii)/(iii) + exact XOR metadata + Trials A & B
    idbd_s = parsed_json.get("networkidbd-scalar.json", {})
    idbd_l = parsed_json.get("networkidbd-lora.json", {})
    g1_lin = idbd_s.get("gate1_linear_4096", {})
    g1_gly = idbd_s.get("gate1_noisy_glyph_28x28", {})
    g1_xor = idbd_s.get("gate1_noisy_xor_64x64", {})
    lin_ratio = g1_lin.get("variants", {}).get("networkidbd", {}).get("signal_to_noise_alpha_ratio", {}).get("mean", 0.0)
    gly_ratio = g1_gly.get("variants", {}).get("networkidbd", {}).get("signal_to_noise_alpha_ratio", {}).get("mean", 0.0)
    xor_ratio = g1_xor.get("variants", {}).get("networkidbd", {}).get("signal_to_noise_alpha_ratio", {}).get("mean", 0.0)
    xor_insep = g1_xor.get("linear_inseparability_proof", {}).get("provably_linearly_inseparable") is True
    xor_zero_mse_ok = abs(float(g1_xor.get("zero_predictor_population_clean_mse", 0.0)) - 0.15) < 1e-6
    xor_sig_mse = g1_xor.get("variants", {}).get("networkidbd", {}).get("tail_signal_only_mse", {}).get("mean", 99.0)
    trial_a_vars = idbd_s.get("trial_a_memory_gating_head", {}).get("variants", {})
    trial_b_vars = idbd_l.get("variants", {})
    step3_ok = (
        idbd_s.get("gate1_passed") is True
        and g1_lin.get("passed") is True
        and g1_gly.get("passed") is True
        and g1_xor.get("passed") is True
        and xor_insep
        and xor_zero_mse_ok
        and "excluded_non_learning_baselines" in g1_gly
        and "excluded_non_learning_baselines" in g1_xor
        and lin_ratio >= 5.0
        and gly_ratio >= 5.0
        and xor_ratio >= 5.0
        and xor_sig_mse < 0.85
        and "networkidbd_cbp_eq1" in trial_a_vars
        and len(trial_a_vars) >= 8
        and all(len(v.get("runs", [])) >= 3 for v in trial_a_vars.values())
        and len(trial_b_vars) >= 6
        and all(len(v.get("runs", [])) >= 3 for v in trial_b_vars.values())
    )
    checks.append(
        check(
            "step3_networkidbd_gates_xor_and_trials",
            step3_ok,
            {
                "gate1_passed": idbd_s.get("gate1_passed"),
                "linear_alpha_ratio": lin_ratio,
                "glyph_alpha_ratio": gly_ratio,
                "xor_alpha_ratio": xor_ratio,
                "xor_zero_pred_mse_0_15": xor_zero_mse_ok,
                "xor_signal_only_mse": xor_sig_mse,
                "trial_a_variant_count": len(trial_a_vars),
                "trial_b_variant_count": len(trial_b_vars),
            },
        )
    )

    # 5. Step 4 MEM1 1.5B local adapter + verified unwarped sampling + v3 strict eval JSON
    mem1_loc = parsed_json.get("mem1-1.5b-local.json", {})
    loc_adapter = ITEM_ARTIFACTS / "mem1" / "qwen25-1.5b-grpo-lora" / "adapter_model.safetensors"
    loc_sha_recorded = mem1_loc.get("adapter_artifact", {}).get("sha256")
    loc_sha_actual = hashlib.sha256(loc_adapter.read_bytes()).hexdigest() if loc_adapter.exists() else None
    loc_cc = mem1_loc.get("external_is_compressor_eval", {}).get("contract_checks", {})
    loc_scfg = mem1_loc.get("hyperparams", {}).get("resolved_sampling_config", {})
    step4_ok = (
        loc_adapter.exists()
        and loc_sha_actual is not None
        and loc_sha_actual == loc_sha_recorded
        and mem1_loc.get("transformers_version") == "5.27.1"
        and loc_scfg.get("behavior_matches_raw_softmax") is True
        and loc_scfg.get("active_logits_processors") == []
        and mem1_loc.get("post_training_mem1_pruned", {}).get("scoring") == "strict_exact_match_no_substring"
        and bool(mem1_loc.get("post_training_mem1_pruned", {}).get("per_task_records"))
        and "untrained_base_is_sub_accuracy" in mem1_loc.get("external_is_compressor_eval", {})
        and bool(loc_cc) and all(loc_cc.values())
    )
    checks.append(
        check(
            "step4_mem1_1.5b_local_adapter_and_unwarped_eval",
            step4_ok,
            {
                "exists": loc_adapter.exists(),
                "sha256_match": loc_sha_actual == loc_sha_recorded,
                "unwarped_sampling_verified": loc_scfg.get("behavior_matches_raw_softmax"),
            },
        )
    )

    # 6. Step 5 MEM1 4B RunPod v2 adapter durability + verified teardown + cumulative spend <= $15
    mem1_rp = parsed_json.get("mem1-4b-runpod.json", {})
    rp_runs = parsed_json.get("runpod-runs.json", {})
    rp_adapter = ITEM_ARTIFACTS / "mem1" / "qwen3-4b-runpod-lora" / "adapter_model.safetensors"
    rp_sha_remote = mem1_rp.get("adapter_artifact", {}).get("sha256")
    rp_sha_local = hashlib.sha256(rp_adapter.read_bytes()).hexdigest() if rp_adapter.exists() else None
    rp_cc = mem1_rp.get("external_is_compressor_eval", {}).get("contract_checks", {})
    spend = float(rp_runs.get("total_spend_usd", 999.0))
    teardown_ok = (
        bool(rp_runs.get("teardown_verified"))
        and rp_runs.get("status") == "completed"
        and rp_runs.get("remaining_account_resources_verified", {}).get("pods") == 0
        and rp_runs.get("remaining_account_resources_verified", {}).get("network_volumes") == 0
    )
    step5_ok = (
        rp_adapter.exists()
        and rp_sha_local is not None
        and rp_sha_local == rp_sha_remote
        and mem1_rp.get("transformers_version") == "5.27.1"
        and mem1_rp.get("post_training_mem1_pruned", {}).get("scoring") == "strict_exact_match_no_substring"
        and bool(mem1_rp.get("post_training_mem1_pruned", {}).get("per_task_records"))
        and "untrained_base_is_sub_accuracy" in mem1_rp.get("external_is_compressor_eval", {})
        and bool(rp_cc) and all(rp_cc.values())
        and teardown_ok
        and spend <= 15.0
    )
    checks.append(
        check(
            "step5_mem1_4b_runpod_adapter_teardown_and_spend",
            step5_ok,
            {
                "local_adapter_exists": rp_adapter.exists(),
                "sha256_match": rp_sha_local == rp_sha_remote,
                "teardown_verified": teardown_ok,
                "total_spend_usd": spend,
            },
        )
    )

    # 7. Markdown links resolve
    broken_links: list[str] = []
    for md in sorted(ITEM_DIR.rglob("*.md")):
        txt = md.read_text(encoding="utf-8")
        for target in MD_LINK_RE.findall(txt):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel = target.split("#", 1)[0]
            if not rel:
                continue
            if not (md.parent / rel).resolve().exists():
                broken_links.append(f"{md.name} -> {target}")
    checks.append(check("markdown_links_resolve", not broken_links, {"broken": broken_links}))

    # 8. Secret scan across logs/JSON/Markdown/source
    secret_hits: list[str] = []
    for p in sorted(ITEM_DIR.rglob("*")):
        if not p.is_file() or p.suffix not in (".json", ".md", ".txt", ".py"):
            continue
        content = p.read_text(encoding="utf-8", errors="ignore")
        for label, pat in SECRET_PATTERNS:
            if pat.search(content):
                secret_hits.append(f"{p.relative_to(REPO_ROOT)}:{label}")
    checks.append(check("secret_scan_clean", not secret_hits, {"hits": secret_hits}))

    # 9. Scoped git cleanliness & tooling storage < 100 GiB
    ign_rc = subprocess.run(
        ["git", "check-ignore", "-q", "tooling/h1-h2-feasibility"], cwd=REPO_ROOT
    ).returncode
    diff_chk = subprocess.run(
        ["git", "diff", "--check", "--", "work/h1-h2-model-mechanisms-build"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    st_proc = subprocess.run(
        ["git", "status", "--short", "-uall", "--", "work/h1-h2-model-mechanisms-build"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    bad_ext = (".safetensors", ".pt", ".bin", ".pdf", ".venv")
    bad_tracked = [
        line.strip()
        for line in st_proc.stdout.splitlines()
        if any(ext in line for ext in bad_ext)
    ]
    du_out = subprocess.check_output(["du", "-sb", str(TOOLING_DIR)], text=True)
    tooling_bytes = int(du_out.split()[0])
    tooling_gib = round(tooling_bytes / (1024.0**3), 3)
    git_storage_ok = (
        ign_rc == 0
        and diff_chk.returncode == 0
        and not bad_tracked
        and tooling_bytes < 100 * (1024**3)
    )
    checks.append(
        check(
            "git_hygiene_and_storage_cap",
            git_storage_ok,
            {
                "tooling_ignored": ign_rc == 0,
                "diff_check_ok": diff_chk.returncode == 0,
                "bad_binary_files_in_work": bad_tracked,
                "tooling_gib": tooling_gib,
                "cap_gib": 100.0,
            },
        )
    )

    # 10. Tight-tolerance cross-JSON consistency between readiness-summary.json & raw JSONs
    rs = parsed_json.get("readiness-summary.json", {})
    m_rs = rs.get("mechanisms", {})
    m_diffs: list[str] = []

    def _assert_close(label: str, summary_val: Any, raw_val: Any, tol: float = 1e-5) -> None:
        if summary_val is None or raw_val is None or abs(float(summary_val) - float(raw_val)) > tol:
            m_diffs.append(f"{label}: summary={summary_val} vs raw={raw_val}")

    _assert_close("metis.commit_s_tf527", m_rs.get("metis_4b_tf527", {}).get("commit_s_tf527"), metis.get("ported_tf527", {}).get("latencies", {}).get("commit_s"), tol=1e-4)
    _assert_close("metis.commit_s_tf540", m_rs.get("metis_4b_tf527", {}).get("commit_s_tf540"), metis.get("reference_tf540", {}).get("latencies", {}).get("commit_s"), tol=1e-4)
    _assert_close("idbd.linear_alpha", m_rs.get("networkidbd_scalar_and_cbp", {}).get("gate1_linear_alpha_ratio_mean"), lin_ratio)
    _assert_close("idbd.linear_mse", m_rs.get("networkidbd_scalar_and_cbp", {}).get("gate1_linear_tail_clean_mse", {}).get("networkidbd"), g1_lin.get("variants", {}).get("networkidbd", {}).get("tail_clean_mse", {}).get("mean"))
    _assert_close("idbd.glyph_alpha", m_rs.get("networkidbd_scalar_and_cbp", {}).get("gate1_noisy_glyph_diagnostic", {}).get("alpha_ratio_mean"), gly_ratio)
    _assert_close("idbd.xor_alpha", m_rs.get("networkidbd_scalar_and_cbp", {}).get("gate1_noisy_xor_provably_nonlinear", {}).get("networkidbd_alpha_ratio_mean"), xor_ratio)
    _assert_close("idbd.xor_sig_mse", m_rs.get("networkidbd_scalar_and_cbp", {}).get("gate1_noisy_xor_provably_nonlinear", {}).get("networkidbd_signal_only_mse"), xor_sig_mse)
    _assert_close("idbd.trial_a.cbp_mse", m_rs.get("networkidbd_scalar_and_cbp", {}).get("trial_a_gating_head", {}).get("overall_clean_mse", {}).get("networkidbd_cbp_eq1"), trial_a_vars.get("networkidbd_cbp_eq1", {}).get("overall_clean_mse", {}).get("mean"))
    _assert_close("idbd.trial_a.func_noise", m_rs.get("networkidbd_scalar_and_cbp", {}).get("trial_a_gating_head", {}).get("functional_distractor_sensitivity_mse", {}).get("networkidbd"), trial_a_vars.get("networkidbd", {}).get("functional_distractor_sensitivity_mse", {}).get("mean"))
    _assert_close("idbd.trial_a.func_noise_cbp", m_rs.get("networkidbd_scalar_and_cbp", {}).get("trial_a_gating_head", {}).get("functional_distractor_sensitivity_mse", {}).get("networkidbd_cbp_eq1"), trial_a_vars.get("networkidbd_cbp_eq1", {}).get("functional_distractor_sensitivity_mse", {}).get("mean"))
    _assert_close("idbd.trial_b.adamw_p3", m_rs.get("networkidbd_scalar_and_cbp", {}).get("trial_b_experimental_lora_optimizer", {}).get("phase3_new_acc", {}).get("adamw"), trial_b_vars.get("adamw", {}).get("phase3_new_acc", {}).get("mean"))
    _assert_close("mem1_1.5b.post_sub_acc", m_rs.get("mem1_1.5b_local_rocm", {}).get("post_pruned_sub_acc"), mem1_loc.get("post_training_mem1_pruned", {}).get("overall_sub_accuracy"))
    _assert_close("mem1_1.5b.post_em", m_rs.get("mem1_1.5b_local_rocm", {}).get("post_pruned_em"), mem1_loc.get("post_training_mem1_pruned", {}).get("overall_exact_match"))
    _assert_close("mem1_1.5b.train_wall_s", m_rs.get("mem1_1.5b_local_rocm", {}).get("train_wall_s"), mem1_loc.get("train_wall_s"), tol=1e-2)
    _assert_close("mem1_1.5b.peak_vram", m_rs.get("mem1_1.5b_local_rocm", {}).get("peak_vram_gib"), mem1_loc.get("peak_vram_allocated_gib"), tol=1e-4)
    _assert_close("mem1_4b.post_sub_acc", m_rs.get("mem1_4b_runpod_h100", {}).get("post_pruned_sub_acc"), mem1_rp.get("post_training_mem1_pruned", {}).get("overall_sub_accuracy"))
    _assert_close("mem1_4b.post_em", m_rs.get("mem1_4b_runpod_h100", {}).get("post_pruned_em"), mem1_rp.get("post_training_mem1_pruned", {}).get("overall_exact_match"))
    _assert_close("mem1_4b.k8_sub_acc", m_rs.get("mem1_4b_runpod_h100", {}).get("k8_post_sub_acc"), mem1_rp.get("post_training_mem1_pruned", {}).get("by_k", {}).get("8", {}).get("sub_accuracy"))
    _assert_close("mem1_4b.train_wall_s", m_rs.get("mem1_4b_runpod_h100", {}).get("train_wall_s"), mem1_rp.get("train_wall_s"), tol=1e-2)
    _assert_close("mem1_4b.peak_vram", m_rs.get("mem1_4b_runpod_h100", {}).get("peak_vram_gib"), mem1_rp.get("peak_vram_allocated_gib"), tol=1e-4)
    _assert_close("spend.total", rs.get("storage_and_spend", {}).get("total_cloud_spend_estimated_usd"), spend, tol=1e-3)
    rec_tooling_bytes = rs.get("storage_and_spend", {}).get("tooling_bytes")
    rec_tooling_gib = rs.get("storage_and_spend", {}).get("tooling_gib")
    if rec_tooling_bytes is None or rec_tooling_gib is None:
        m_diffs.append("storage.tooling_bytes_or_gib: missing in readiness-summary.json")
    else:
        _assert_close("storage.recorded_tooling_gib", rec_tooling_gib, round(float(rec_tooling_bytes) / (1024.0**3), 3), tol=1e-3)
        if float(rec_tooling_bytes) >= 100 * (1024**3):
            m_diffs.append(f"storage.recorded_tooling_bytes >= 100 GiB: {rec_tooling_bytes}")
    checks.append(check("readiness_summary_matches_raw_jsons", not m_diffs, {"mismatches": m_diffs}))

    all_passed = all(c["ok"] for c in checks)
    report = {
        "schema": "evoh.item2a.validation/v3",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_passed": all_passed,
        "checks": checks,
    }
    out_path = DATA_DIR / "validation.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    if not all_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
