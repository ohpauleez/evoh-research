#!/usr/bin/env python3
"""Step 7 (Hardened): Stdlib validator for all Item 2b (h1-h2-protocol-and-tier1-suite) artifacts.
Actively executes pytest & plugin TS tests, verifies self-hashes + sealed hashes, enforces strict
smoke & cost-accounting checks (including reasoning/cache.write & Metis swap CostLedger),
checks secret/redaction hygiene, evoh-a/evoh-b code isolation, and storage < 100 GiB."""
from __future__ import annotations

import hashlib
import json
import os
import py_compile
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
DATA_DIR = ITEM_DIR / "data"
PLUGIN_DIR = ITEM_DIR / "plugin"
TOOLING_DIR = REPO_ROOT / "tooling"
RUNS_TMP_ROOT = Path("/tmp/opencode/h1-h2-runs")

SECRET_PATTERNS = [
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("hf_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws_akid", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("runpod_key", re.compile(r"\brpa_[A-Za-z0-9]{20,}\b")),
    ("privkey_pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer_hex_token", re.compile(r"Bearer\s+[0-9a-f]{32,}")),
]

EVOH_AB_CODE_RE = re.compile(r"\b(evoh[-_]a|evoh[-_]b|prototypes/evoh-[ab])\b")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def check(name: str, ok: bool, detail: Any = None) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_self_hash(obj: dict[str, Any], hash_key: str) -> bool:
    recorded = obj.get(hash_key)
    if not isinstance(recorded, str) or len(recorded) != 64:
        return False
    without = {k: v for k, v in obj.items() if k != hash_key}
    recomputed = hashlib.sha256(json.dumps(without, sort_keys=True).encode("utf-8")).hexdigest()
    return recomputed == recorded


def main() -> None:
    checks: list[dict[str, Any]] = []

    # 1. Valid JSON + required schema fields across all 6 top-level data/*.json
    required_schemas = {
        "environment.json": "evoh.item2b.environment/v1",
        "memory-service-contract-tests.json": "evoh.item2b.memory_service_contract_tests/v1",
        "plugin-and-driver-tests.json": "evoh.item2b.plugin_and_driver_tests/v1",
        "suite-integrity-audit.json": "evoh.item2b.suite_integrity_audit/v1",
        "dev-smoke-qualification.json": "evoh.item2b.dev_smoke_qualification/v1",
        "protocol-spec.json": "evoh.item2b.protocol_spec/v1",
    }
    parsed_json: dict[str, Any] = {}
    bad_json: list[str] = []
    schema_bad: list[str] = []
    for jf in sorted(DATA_DIR.glob("*.json")):
        if jf.name == "validation.json":
            continue
        try:
            parsed_json[jf.name] = json.loads(jf.read_text(encoding="utf-8"))
        except Exception as exc:
            bad_json.append(f"{jf.name}: {exc}")
    missing = [n for n in required_schemas if n not in parsed_json]
    for name, exp_schema in required_schemas.items():
        if name in parsed_json and parsed_json[name].get("schema") != exp_schema:
            schema_bad.append(f"{name}: {parsed_json[name].get('schema')} != {exp_schema}")
    checks.append(
        check(
            "json_validity_and_schema_completeness",
            not bad_json and not missing and not schema_bad,
            {"parsed": sorted(parsed_json.keys()), "bad": bad_json, "missing": missing, "schema_bad": schema_bad},
        )
    )

    # 2. All authored Python modules compile AND live pytest + plugin TS tests pass!
    py_files = sorted(
        p
        for p in ITEM_DIR.rglob("*.py")
        if "node_modules" not in p.parts and "episodes" not in p.parts and "oracles" not in p.parts
    )
    compile_errors: list[str] = []
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except Exception as exc:
            compile_errors.append(f"{pf.relative_to(ITEM_DIR)}: {exc}")

    env = os.environ.copy()
    env["HF_HOME"] = str((TOOLING_DIR / "h1-h2-feasibility" / "hf_cache").resolve())
    env["TMPDIR"] = str((TOOLING_DIR / "h1-h2-feasibility" / "tmp").resolve())
    env["HF_HUB_OFFLINE"] = "1"
    env["NPM_CONFIG_CACHE"] = str((TOOLING_DIR / "h1-h2-feasibility" / "tmp" / "npm_cache").resolve())

    pt_live = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            str(ITEM_DIR / "tests" / "test_memory_service.py"),
            str(ITEM_DIR / "tests" / "test_isolation_and_driver.py"),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    ts_live = subprocess.run(
        ["npm", "--prefix", str(PLUGIN_DIR), "test"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    checks.append(
        check(
            "python_compile_and_live_pytest_and_node_tests",
            not compile_errors and len(py_files) >= 18 and pt_live.returncode == 0 and ts_live.returncode == 0,
            {
                "py_count": len(py_files),
                "compile_errors": compile_errors,
                "pytest_rc": pt_live.returncode,
                "pytest_tail": pt_live.stdout.strip().splitlines()[-1:] if pt_live.stdout.strip() else [],
                "node_test_rc": ts_live.returncode,
            },
        )
    )

    # 3. Step 1 environment + Step 2 memory service contract & 6 GPU backends
    env_j = parsed_json.get("environment.json", {})
    ms_j = parsed_json.get("memory-service-contract-tests.json", {})
    gpu_b = ms_j.get("live_rocm_adaptive_backends", {})
    step12_ok = (
        env_j.get("packages", {}).get("transformers") == "5.27.1"
        and env_j.get("cached_models", {}).get("bge_small_en_v1_5", {}).get("license") == "MIT"
        and env_j.get("cached_models", {}).get("qwen3_4b", {}).get("dtype") == "bfloat16"
        and ms_j.get("all_passed") is True
        and all(
            gpu_b.get(b, {}).get("ok") is True
            for b in ("memo_lora_0.5b", "sleep_replay_0.5b", "networkidbd_gating", "mem1_4b", "mem1_1.5b", "metis_4b")
        )
        and gpu_b.get("mem1_4b", {}).get("frozen_query_gpu_loaded") is False
        and gpu_b.get("metis_4b", {}).get("empty_state_snapshot_restore_ok") is True
    )
    checks.append(check("step1_env_and_step2_memory_service_backends", step12_ok, {"gpu_backends": sorted(gpu_b.keys())}))

    # 4. Step 3 TypeScript OpenCode V2 plugin artifacts
    pd_j = parsed_json.get("plugin-and-driver-tests.json", {})
    dist_ok = (PLUGIN_DIR / "dist" / "index.js").exists()
    lock_ok = (PLUGIN_DIR / "package-lock.json").exists()
    step3_ok = pd_j.get("all_passed") is True and dist_ok and lock_ok and pd_j.get("opencode_plugin_version_pinned") == "2.4.5"
    checks.append(
        check(
            "step3_opencode_v2_plugin_and_driver",
            step3_ok,
            {"dist_present": dist_ok, "lock_present": lock_ok, "checks": pd_j.get("checks")},
        )
    )

    # 5. Step 4 108-episode Python Tier-1 suite integrity + manifest self-hash + Williams slot math
    sa_j = parsed_json.get("suite-integrity-audit.json", {})
    sv = sa_j.get("streams_verification", {})
    suite_manifest = json.loads((ITEM_DIR / "suite" / "manifest.json").read_text(encoding="utf-8"))
    manifest_self_ok = verify_self_hash(suite_manifest, "manifest_sha256")
    step4_ok = (
        manifest_self_ok
        and sa_j.get("all_passed") is True
        and sa_j.get("total_episodes") == 108
        and sa_j.get("split_counts") == {"DEV": 36, "HOLDOUT": 48, "VAULT": 24}
        and sa_j.get("zero_split_overlap") is True
        and sa_j.get("dev_oracle_hints_strictly_dev_only") is True
        and sa_j.get("starter_false_passes") == []
        and sa_j.get("gold_passes") == 108
        and sa_j.get("distractor_false_passes") == []
        and sa_j.get("oracle_leak_hits") == []
        and sa_j.get("ast_semantic_dedup", {}).get("passed") is True
        and sv.get("all_streams_valid") is True
        and sv.get("holdout_min_retention_gap", 0) >= 30
        and sv.get("vault_min_retention_gap", 0) >= 14
    )
    checks.append(
        check(
            "step4_tier1_suite_108_integrity_and_williams",
            step4_ok,
            {
                "manifest_self_hash_ok": manifest_self_ok,
                "total": sa_j.get("total_episodes"),
                "gold_passes": sa_j.get("gold_passes"),
                "holdout_gap": sv.get("holdout_min_retention_gap"),
                "vault_gap": sv.get("vault_min_retention_gap"),
            },
        )
    )

    # 6. Step 5 DEV-only multi-stratum smoke bounds, complete cost accounting, Metis swap ledger & forced restart
    ds_j = parsed_json.get("dev-smoke-qualification.json", {})
    paid_s = ds_j.get("paid_opencode_v2_smoke", {})
    loc_s = ds_j.get("local_qwen3_4b_smoke", {})
    leftover_now = [str(p) for p in RUNS_TMP_ROOT.rglob("*")] if RUNS_TMP_ROOT.exists() else []
    paid_eps = paid_s.get("episodes", [])
    loc_eps = loc_s.get("episodes", [])
    strata_seen = {r.get("model_ref") for r in paid_eps + loc_eps}
    metis_swaps = [r for r in loc_eps if r.get("arm") == "local_metis_4b_swap"]
    metis_ledger_ok = (
        len(metis_swaps) >= 2
        and all(float(r.get("sidecar_cost_ledger", {}).get("local_gpu_s", 0.0)) > 0.0 for r in metis_swaps)
        and all(int(r.get("sidecar_cost_ledger", {}).get("queries", 0)) >= 1 for r in metis_swaps)
        and all(float(r.get("executive_telemetry", {}).get("swap_wall_s", 0.0)) > 0.0 for r in metis_swaps)
        and any(r.get("executive_telemetry", {}).get("forced_restore_recall_match") is True for r in metis_swaps)
    )
    paid_accounting_ok = (
        len(paid_eps) == 8
        and all(r.get("returncode") == 0 for r in paid_eps)
        and all(int(r.get("executive_telemetry", {}).get("cache_write_tokens", 0)) > 0 for r in paid_eps)
        and all(float(r.get("executive_telemetry", {}).get("shadow_api_usd", 0.0)) >= float(r.get("executive_telemetry", {}).get("native_opencode_cost_usd", 0.0)) - 1e-6 for r in paid_eps)
        and all(r.get("executive_telemetry", {}).get("plugin_telemetry", {}).get("shell_bwrap_wraps", 0) >= 1 for r in paid_eps)
        and any(r.get("executive_telemetry", {}).get("plugin_telemetry", {}).get("query_tool_calls", 0) >= 3 for r in paid_eps)
        and any(r.get("executive_telemetry", {}).get("plugin_telemetry", {}).get("pre_turn_injects", 0) >= 1 for r in paid_eps)
    )
    step5_ok = (
        ds_j.get("all_passed") is True
        and float(ds_j.get("cloud_gpu_spend_usd", 99.0)) == 0.0
        and paid_s.get("n_calls", 99) <= 8
        and float(paid_s.get("total_shadow_api_usd", 99.0)) <= 2.00
        and paid_accounting_ok
        and metis_ledger_ok
        and all(r.get("split") == "DEV" for r in paid_eps + loc_eps)
        and "github-copilot/gpt-6-luna#medium" in strata_seen
        and "github-copilot/gpt-6.1-sol#medium" in strata_seen
        and "local/Qwen/Qwen3-4B" in strata_seen
        and not leftover_now
    )
    checks.append(
        check(
            "step5_dev_smoke_3_strata_accounting_and_swaps",
            step5_ok,
            {
                "paid_calls": paid_s.get("n_calls"),
                "paid_shadow_usd": paid_s.get("total_shadow_api_usd"),
                "paid_accounting_ok": paid_accounting_ok,
                "metis_ledger_and_sigkill_restore_ok": metis_ledger_ok,
                "local_eps": loc_s.get("n_episodes"),
                "strata_seen": sorted(strata_seen),
                "leftover_sandboxes": leftover_now,
            },
        )
    )

    # 7. Step 6 SHA-256-sealed pre-registration protocol verification (self-hash + all 7 artifact seals!)
    ps_j = parsed_json.get("protocol-spec.json", {})
    ps_self_ok = verify_self_hash(ps_j, "protocol_spec_sha256")
    sealed = ps_j.get("sealed_artifact_sha256", {})
    seal_mismatches: list[str] = []
    for rel, exp_sha in sealed.items():
        fp = ITEM_DIR / rel
        if not fp.exists():
            seal_mismatches.append(f"missing:{rel}")
        elif sha256_file(fp) != exp_sha:
            seal_mismatches.append(f"mismatch:{rel}")
    step6_ok = (
        ps_self_ok
        and bool(sealed)
        and not seal_mismatches
        and ps_j.get("arms", {}).get("item3_arm_count") == 10
        and ps_j.get("arms", {}).get("item4_arm_count") == 11
        and ps_j.get("statistical_plan", {}).get("singleton_task_clustering_forbidden") is True
    )
    checks.append(
        check(
            "step6_preregistration_sha256_sealed",
            step6_ok,
            {"protocol_self_hash_ok": ps_self_ok, "mismatches": seal_mismatches},
        )
    )

    # 8. Markdown links resolve
    broken_links: list[str] = []
    for md in sorted(ITEM_DIR.glob("*.md")):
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

    # 9. Secret scan (incl. Bearer hex tokens & data/runs/) + strict evoh-a/evoh-b code isolation check
    secret_hits: list[str] = []
    evoh_code_hits: list[str] = []
    for p in sorted(ITEM_DIR.rglob("*")):
        if not p.is_file() or "node_modules" in p.parts or "dist" in p.parts:
            continue
        if p.suffix not in (".json", ".jsonl", ".md", ".txt", ".py", ".ts", ".mjs", ".xml"):
            continue
        content = p.read_text(encoding="utf-8", errors="ignore")
        for label, pat in SECRET_PATTERNS:
            if pat.search(content):
                secret_hits.append(f"{p.relative_to(REPO_ROOT)}:{label}")
        if p.suffix in (".py", ".ts", ".mjs") and p.name != "validate-artifacts.py":
            if EVOH_AB_CODE_RE.search(content):
                evoh_code_hits.append(str(p.relative_to(REPO_ROOT)))
    checks.append(
        check(
            "secret_scan_and_evoh_ab_code_isolation",
            not secret_hits and not evoh_code_hits,
            {"secret_hits": secret_hits, "evoh_ab_code_hits": evoh_code_hits},
        )
    )

    # 10. Scoped git hygiene & tooling storage < 100 GiB
    ign_rc = subprocess.run(["git", "check-ignore", "-q", "tooling/h1-h2-feasibility"], cwd=REPO_ROOT).returncode
    diff_chk = subprocess.run(
        ["git", "diff", "--check", "--", "work/h1-h2-protocol-and-tier1-suite"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    st_proc = subprocess.run(
        ["git", "status", "--short", "-uall", "--", "work/h1-h2-protocol-and-tier1-suite"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    bad_tracked = [
        line.strip()
        for line in st_proc.stdout.splitlines()
        if any(bad in line for bad in ("node_modules/", ".safetensors", ".pt", ".bin", ".venv"))
    ]
    du_out = subprocess.check_output(["du", "-sb", str(TOOLING_DIR)], text=True)
    tooling_bytes = int(du_out.split()[0])
    tooling_gib = round(tooling_bytes / (1024.0**3), 3)
    hygiene_ok = ign_rc == 0 and diff_chk.returncode == 0 and not bad_tracked and tooling_bytes < 100 * (1024**3)
    checks.append(
        check(
            "git_hygiene_and_storage_cap",
            hygiene_ok,
            {
                "tooling_ignored": ign_rc == 0,
                "diff_check_ok": diff_chk.returncode == 0,
                "bad_tracked": bad_tracked,
                "tooling_gib": tooling_gib,
                "cap_gib": 100.0,
            },
        )
    )

    all_passed = all(c["ok"] for c in checks)
    report = {
        "schema": "evoh.item2b.validation/v2",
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
