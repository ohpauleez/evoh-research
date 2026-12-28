"""Unified 3-stratum executive driver (gpt-6.1-sol#medium, gpt-6-luna#medium, local Qwen/Qwen3-4B)
plus dual H1 immediate-inference controls (`h1_2x_immediate_inference` and `h1_budget_matched_inference`)
with complete total-compute accounting and fail-closed unmatched-budget checks."""
from __future__ import annotations

import difflib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from harness.gpu_coordinator import GPUCoordinator
from harness.headless_cli_fallback import parse_opencode_json_stream
from harness.sandbox import (
    create_episode_sandbox,
    grade_workspace_against_oracle,
    score_workspace_on_immutable_visible_tests,
)
from memory_service.client import SidecarManager

REPO_ROOT = Path(__file__).resolve().parents[4]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"

# Live-verified OpenCode model catalog shadow list API rates (USD per 1M tokens)
MODEL_SHADOW_RATES: dict[str, dict[str, float]] = {
    "github-copilot/gpt-6.1-sol#medium": {"input": 2.0, "output": 10.0, "cache_read": 0.10},
    "github-copilot/gpt-6.1-sol": {"input": 2.0, "output": 10.0, "cache_read": 0.10},
    "github-copilot/gpt-6-luna#medium": {"input": 0.10, "output": 0.50, "cache_read": 0.01},
    "github-copilot/gpt-6-luna": {"input": 0.10, "output": 0.50, "cache_read": 0.01},
    "local/Qwen/Qwen3-4B": {"input": 0.0, "output": 0.0, "cache_read": 0.0},
}


def compute_shadow_api_usd(
    model_ref: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    *,
    reasoning_tokens: int = 0,
    cache_write_tokens: int = 0,
    native_cost_usd: float = 0.0,
) -> float:
    """Compute complete shadow list API USD including reasoning (at output rate) and cache.write
    (at 1.25x input rate), taking max(computed, native_cost_usd) so cost is never understated."""
    rates = MODEL_SHADOW_RATES.get(model_ref, {"input": 0.0, "output": 0.0, "cache_read": 0.0})
    computed = (
        input_tokens * rates["input"]
        + (output_tokens + reasoning_tokens) * rates["output"]
        + cache_read_tokens * rates["cache_read"]
        + cache_write_tokens * (1.25 * rates["input"])
    ) / 1_000_000.0
    return round(max(computed, float(native_cost_usd or 0.0)), 6)


def compute_total_arm_cost(
    *,
    exec_shadow_api_usd: float,
    sidecar_api_usd: float,
    cloud_setup_usd: float,
    horizon_n: int,
    exec_local_gpu_s: float,
    sidecar_local_gpu_s: float,
) -> dict[str, Any]:
    """Complete H1 total-compute formula:
    C_total,arm(N) = C_exec,arm + C_setup / N + C_write+consolidate + C_query
    reported on both a 3-point equivalent-USD grid ($0.00, $0.25, $1.09 / GPU-hr) and unblended axes."""
    total_gpu_s = exec_local_gpu_s + sidecar_local_gpu_s
    amort_setup = cloud_setup_usd / float(max(horizon_n, 1))
    api_plus_cloud = exec_shadow_api_usd + sidecar_api_usd + amort_setup
    return {
        "horizon_n": horizon_n,
        "shadow_api_usd": round(exec_shadow_api_usd + sidecar_api_usd, 6),
        "amortized_setup_usd": round(amort_setup, 6),
        "total_local_gpu_s": round(total_gpu_s, 4),
        "total_equivalent_usd_by_gpu_rate": {
            "owned_0_00_hr": round(api_plus_cloud, 6),
            "amortized_0_25_hr": round(api_plus_cloud + (total_gpu_s / 3600.0) * 0.25, 6),
            "runpod_l40s_1_09_hr": round(api_plus_cloud + (total_gpu_s / 3600.0) * 1.09, 6),
        },
    }


def evaluate_budget_match_status(
    h1_cost: float, adaptive_cost: float, *, tolerance: float = 0.10
) -> dict[str, Any]:
    """Fail-closed H1 budget-match check: outside ±10% -> 'unmatched' (Pareto frontier only)."""
    if adaptive_cost <= 1e-9 and h1_cost <= 1e-9:
        return {"status": "matched", "rel_diff": 0.0}
    denom = max(adaptive_cost, 1e-9)
    rel_diff = abs(h1_cost - adaptive_cost) / denom
    return {
        "status": "matched" if rel_diff <= tolerance else "unmatched",
        "rel_diff": round(rel_diff, 4),
        "h1_cost": round(h1_cost, 6),
        "adaptive_cost": round(adaptive_cost, 6),
    }


def compute_workspace_diff(starter_dir: Path, workspace_dir: Path, allowlist: list[str]) -> tuple[dict[str, str], str]:
    modified: dict[str, str] = {}
    diff_chunks: list[str] = []
    for pat in allowlist:
        for ws_f in sorted(workspace_dir.glob(pat)):
            if not ws_f.is_file():
                continue
            rel = ws_f.relative_to(workspace_dir)
            st_f = starter_dir / rel
            new_txt = ws_f.read_text(encoding="utf-8", errors="ignore")
            old_txt = st_f.read_text(encoding="utf-8", errors="ignore") if st_f.exists() else ""
            if new_txt != old_txt:
                modified[str(rel)] = new_txt
                udiff = list(
                    difflib.unified_diff(
                        old_txt.splitlines(),
                        new_txt.splitlines(),
                        fromfile=f"a/{rel}",
                        tofile=f"b/{rel}",
                        lineterm="",
                        n=1,
                    )
                )
                diff_chunks.append("\n".join(udiff[:25]))
    return modified, "\n".join(diff_chunks)[:1200]


def _parse_plugin_telemetry(tel_path: Path) -> dict[str, Any]:
    if not tel_path.exists():
        return {
            "exists": False, "records": 0, "kinds": {}, "input_tokens": 0, "output_tokens": 0,
            "reasoning_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
            "native_cost_usd": 0.0, "steps": 0, "query_tool_calls": 0, "pre_turn_injects": 0,
            "shell_bwrap_wraps": 0, "web_tool_calls": 0,
            "retrieved_provenance_ids": [], "retrieval_decisions": [],
        }
    kinds: dict[str, int] = {}
    in_t = out_t = reas_t = cache_r = cache_w = steps = q_calls = pre_inj = bwrap_cnt = web_cnt = 0
    native_cost = 0.0
    prov_ids: list[str] = []
    ret_decs: list[dict[str, Any]] = []
    raw_lines = tel_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        k = str(rec.get("kind", "unknown"))
        kinds[k] = kinds.get(k, 0) + 1
        if k == "memory_query_tool":
            q_calls += 1
            prov_ids.extend(rec.get("provenance_ids") or [])
            ret_decs.extend(rec.get("retrieval_decisions") or [])
        elif k == "context_pre_turn_inject":
            pre_inj += 1
            prov_ids.extend(rec.get("provenance_ids") or [])
            ret_decs.extend(rec.get("retrieval_decisions") or [])
        elif k == "shell_wrapped_bwrap":
            bwrap_cnt += 1
        elif k == "tool_before" and rec.get("tool") in ("webfetch", "websearch"):
            web_cnt += 1
        elif k == "session_event" and rec.get("type") == "session.step.ended":
            steps += 1
            data = rec.get("data") or {}
            cval = data.get("cost")
            if isinstance(cval, (int, float)) and cval > 0:
                native_cost += float(cval)
            tok = data.get("tokens")
            if isinstance(tok, dict):
                in_t += int(tok.get("input", 0) or 0)
                out_t += int(tok.get("output", 0) or 0)
                reas_t += int(tok.get("reasoning", 0) or 0)
                cache = tok.get("cache")
                if isinstance(cache, dict):
                    cache_r += int(cache.get("read", 0) or 0)
                    cache_w += int(cache.get("write", 0) or 0)
    return {
        "exists": True,
        "records": len(raw_lines),
        "kinds": kinds,
        "input_tokens": in_t,
        "output_tokens": out_t,
        "reasoning_tokens": reas_t,
        "cache_read_tokens": cache_r,
        "cache_write_tokens": cache_w,
        "native_cost_usd": round(native_cost, 8),
        "steps": steps,
        "query_tool_calls": q_calls,
        "pre_turn_injects": pre_inj,
        "shell_bwrap_wraps": bwrap_cnt,
        "web_tool_calls": web_cnt,
        "retrieved_provenance_ids": list(dict.fromkeys(prov_ids)),
        "retrieval_decisions": ret_decs,
    }


def run_paid_opencode_episode(
    *,
    run_id: str,
    episode_meta: dict[str, Any],
    model_ref: str,
    arm_name: str,
    sidecar_mgr: SidecarManager,
    injection_policy: str = "hybrid",
    mode: str = "eval_frozen",
    max_steps: int = 12,
    max_episode_shadow_usd: float = 1.0,
    timeout_s: float = 120.0,
    prompt_suffix: str = "",
) -> dict[str, Any]:
    """Execute one episode on a paid OpenCode V2 stratum (`gpt-6-luna#medium` or `gpt-6.1-sol#medium`)."""
    ep_id = str(episode_meta["episode_id"])
    starter_dir = ITEM2B_DIR / episode_meta["starter_dir"]
    oracle_file = ITEM2B_DIR / episode_meta["oracle_file"]
    allowlist = list(episode_meta["package_source_allowlist"])
    exp_tests = int(episode_meta["expected_oracle_test_count"])
    rates = MODEL_SHADOW_RATES[model_ref]

    plugin_opts = {
        "sidecarUrl": sidecar_mgr.base_url,
        "queryToken": sidecar_mgr.query_token,
        "armName": arm_name,
        "taskId": str(episode_meta["task_id"]),
        "family": str(episode_meta["family"]),
        "era": str(episode_meta["era"]),
        "split": str(episode_meta["split"]),
        "mode": mode,
        "injectionPolicy": injection_policy,
        "maxQueryCallsPerEpisode": 6,
        "maxInjectTokens": 384,
        "maxOutputTokensPerRequest": 2048,
        "maxInputCharsPerRequest": 64000,
        "maxEpisodeShadowUsd": max_episode_shadow_usd,
        "inputUsdPerMTok": rates["input"],
        "outputUsdPerMTok": rates["output"],
        "cacheReadUsdPerMTok": rates["cache_read"],
    }
    sb = create_episode_sandbox(
        run_id=run_id,
        episode_id=f"{arm_name}_{ep_id}",
        starter_dir=starter_dir,
        plugin_options=plugin_opts,
        enable_plugin=True,
        max_steps=max_steps,
    )
    out_dir = ITEM2B_DIR / "data" / "runs" / run_id / f"{arm_name}_{ep_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    task_prompt = str(episode_meta["task_brief"])
    if prompt_suffix:
        task_prompt = f"{task_prompt}\n\n{prompt_suffix}"
    task_prompt += "\n\nRun `pytest -q` in the workspace to verify your fix before finishing."

    env = os.environ.copy()
    env["OPENCODE_CONFIG_DIR"] = os.path.abspath(str(sb.opencode_config_dir))
    cmd = [
        "opencode",
        "run",
        "--standalone",
        "--auto",
        "--archived",
        "--format",
        "json",
        "-m",
        model_ref,
        task_prompt,
    ]

    t0 = time.perf_counter()
    try:
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(sb.workspace_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            rc = proc.returncode
            timed_out = False
            raw_stdout = proc.stdout or ""
            raw_stderr = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            rc = 124
            timed_out = True
            raw_stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            raw_stderr = f"opencode run timed out after {timeout_s}s"
        wall_s = round(time.perf_counter() - t0, 3)

        # Redact queryToken defensively before persisting raw CLI output
        redacted_stdout = raw_stdout.replace(sidecar_mgr.query_token, "[REDACTED_TOKEN]")
        (out_dir / "raw_cli.jsonl").write_text(redacted_stdout, encoding="utf-8")
        if sb.telemetry_path.exists():
            tel_txt = sb.telemetry_path.read_text(encoding="utf-8", errors="ignore").replace(
                sidecar_mgr.query_token, "[REDACTED_TOKEN]"
            )
            (out_dir / "plugin_telemetry.jsonl").write_text(tel_txt, encoding="utf-8")

        cli_stats = parse_opencode_json_stream(redacted_stdout)
        tel_stats = _parse_plugin_telemetry(out_dir / "plugin_telemetry.jsonl")

        # Reconcile complete token counts & native OpenCode cost across CLI stdout & plugin telemetry
        in_tok = max(cli_stats["input_tokens"], tel_stats["input_tokens"])
        out_tok = max(cli_stats["output_tokens"], tel_stats["output_tokens"])
        reas_tok = max(cli_stats["reasoning_tokens"], tel_stats["reasoning_tokens"])
        cache_r_tok = max(cli_stats["cache_read_tokens"], tel_stats["cache_read_tokens"])
        cache_w_tok = max(cli_stats["cache_write_tokens"], tel_stats["cache_write_tokens"])
        native_cost = max(cli_stats["native_cost_usd"], tel_stats["native_cost_usd"])
        exec_shadow_usd = compute_shadow_api_usd(
            model_ref,
            in_tok,
            out_tok,
            cache_r_tok,
            reasoning_tokens=reas_tok,
            cache_write_tokens=cache_w_tok,
            native_cost_usd=native_cost,
        )

        vis_score = score_workspace_on_immutable_visible_tests(
            workspace_dir=sb.workspace_dir,
            pristine_starter_dir=starter_dir,
            package_source_allowlist=allowlist,
        )
        modified_files, diff_summary = compute_workspace_diff(starter_dir, sb.workspace_dir, allowlist)
        grade = grade_workspace_against_oracle(
            workspace_dir=sb.workspace_dir,
            oracle_test_file=oracle_file,
            package_source_allowlist=allowlist,
            expected_oracle_test_count=exp_tests,
        )
        (out_dir / "oracle_report.xml").write_text(grade["junit_xml"], encoding="utf-8")
        (out_dir / "grader_pytest.txt").write_text(grade["stdout"] + "\n" + grade["stderr"], encoding="utf-8")
        sidecar_ledger = sidecar_mgr.client.cost_telemetry().model_dump(mode="json")

        result = {
            "schema": "evoh.item2b.episode_result/v1",
            "run_id": run_id,
            "episode_id": ep_id,
            "task_id": episode_meta["task_id"],
            "family": episode_meta["family"],
            "split": episode_meta["split"],
            "era": episode_meta["era"],
            "arm": arm_name,
            "model_ref": model_ref,
            "transport": "opencode_v2_plugin",
            "injection_policy": injection_policy,
            "network_mode": "online_logged",
            "mode": mode,
            "returncode": rc,
            "timed_out": timed_out,
            "wall_s": wall_s,
            "outcome_passed": bool(grade["passed"]),
            "visible_tests_passed": bool(vis_score["all_visible_passed"]),
            "visible_pass_rate": float(vis_score["pass_rate"]),
            "grade": {k: v for k, v in grade.items() if k != "junit_xml"},
            "executive_telemetry": {
                "steps": max(cli_stats["steps"], tel_stats["steps"]),
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "reasoning_tokens": reas_tok,
                "cache_read_tokens": cache_r_tok,
                "cache_write_tokens": cache_w_tok,
                "native_opencode_cost_usd": round(native_cost, 6),
                "shadow_api_usd": exec_shadow_usd,
                "cli_event_count": cli_stats["event_count"],
                "plugin_telemetry": {
                    k: v for k, v in tel_stats.items() if k not in ("retrieval_decisions",)
                },
                "stderr_tail": raw_stderr[-400:],
            },
            "sidecar_cost_ledger": sidecar_ledger,
            "retrieved_provenance_ids": tel_stats["retrieved_provenance_ids"],
            "retrieval_decisions": tel_stats["retrieval_decisions"],
            "modified_files_list": sorted(modified_files.keys()),
            "diff_summary": diff_summary,
        }
        (out_dir / "episode_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result
    finally:
        sb.cleanup()


def run_local_4b_episode(
    *,
    run_id: str,
    episode_meta: dict[str, Any],
    arm_name: str,
    sidecar_mgr: SidecarManager,
    coordinator: GPUCoordinator,
    injection_policy: str = "hybrid",
    mode: str = "eval_frozen",
    max_turns: int = 6,
    temperature: float = 0.0,
    seed: int = 42,
    force_restart_test: bool = False,
) -> dict[str, Any]:
    """Execute one episode on the local Qwen/Qwen3-4B stratum via GPUCoordinator."""
    ep_id = str(episode_meta["episode_id"])
    starter_dir = ITEM2B_DIR / episode_meta["starter_dir"]
    oracle_file = ITEM2B_DIR / episode_meta["oracle_file"]
    allowlist = list(episode_meta["package_source_allowlist"])
    exp_tests = int(episode_meta["expected_oracle_test_count"])

    sb = create_episode_sandbox(
        run_id=run_id,
        episode_id=f"local_{arm_name}_{ep_id}_s{seed}",
        starter_dir=starter_dir,
        enable_plugin=False,
    )
    out_dir = ITEM2B_DIR / "data" / "runs" / run_id / f"local_{arm_name}_{ep_id}_s{seed}"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        solve_out = coordinator.run_episode_with_sidecar(
            sidecar_mgr=sidecar_mgr,
            workspace_dir=sb.workspace_dir,
            task_prompt=str(episode_meta["task_brief"]),
            task_id=str(episode_meta["task_id"]),
            family=str(episode_meta["family"]),
            split=str(episode_meta["split"]),
            era=str(episode_meta["era"]),
            injection_policy=injection_policy,
            max_turns=max_turns,
            temperature=temperature,
            seed=seed,
            force_restart_test=force_restart_test,
        )
        vis_score = score_workspace_on_immutable_visible_tests(
            workspace_dir=sb.workspace_dir,
            pristine_starter_dir=starter_dir,
            package_source_allowlist=allowlist,
        )
        modified_files, diff_summary = compute_workspace_diff(starter_dir, sb.workspace_dir, allowlist)
        grade = grade_workspace_against_oracle(
            workspace_dir=sb.workspace_dir,
            oracle_test_file=oracle_file,
            package_source_allowlist=allowlist,
            expected_oracle_test_count=exp_tests,
        )
        (out_dir / "oracle_report.xml").write_text(grade["junit_xml"], encoding="utf-8")
        (out_dir / "grader_pytest.txt").write_text(grade["stdout"] + "\n" + grade["stderr"], encoding="utf-8")
        # Preserve merged pre-swap + post-respawn CostLedger on heavy GPU swaps (never lose metis_4b GPU telemetry!)
        sidecar_ledger = (
            solve_out.get("merged_sidecar_cost_ledger")
            or sidecar_mgr.client.cost_telemetry().model_dump(mode="json")
        )

        result = {
            "schema": "evoh.item2b.episode_result/v1",
            "run_id": run_id,
            "episode_id": ep_id,
            "task_id": episode_meta["task_id"],
            "family": episode_meta["family"],
            "split": episode_meta["split"],
            "era": episode_meta["era"],
            "arm": arm_name,
            "model_ref": "local/Qwen/Qwen3-4B",
            "transport": "local_rocm_worker",
            "injection_policy": "pre_turn_inject" if sidecar_mgr.backend == "metis_4b" else injection_policy,
            "network_mode": "online_logged",
            "mode": mode,
            "seed": seed,
            "temperature": temperature,
            "outcome_passed": bool(grade["passed"]),
            "visible_tests_passed": bool(vis_score["all_visible_passed"]),
            "visible_pass_rate": float(vis_score["pass_rate"]),
            "grade": {k: v for k, v in grade.items() if k != "junit_xml"},
            "executive_telemetry": {
                "turns": solve_out["turns"],
                "wall_s": solve_out["wall_s"],
                "local_gpu_s": solve_out["local_gpu_s"],
                "swap_wall_s": solve_out.get("swap_wall_s", 0.0),
                "forced_restore_recall_match": solve_out.get("forced_restore_recall_match"),
                "input_tokens": solve_out["input_tokens"],
                "output_tokens": solve_out["output_tokens"],
                "shadow_api_usd": 0.0,
                "peak_vram_gib": solve_out["peak_vram_gib"],
                "tool_events": solve_out["tool_events"],
                "swap_events": solve_out["swap_events"],
                "host_memory_check": solve_out["host_memory_check"],
            },
            "sidecar_cost_ledger": sidecar_ledger,
            "retrieved_provenance_ids": solve_out.get("retrieved_provenance_ids", []),
            "retrieval_decisions": solve_out.get("retrieval_decisions", []),
            "initial_visible_pytest": solve_out.get("initial_visible_pytest", ""),
            "final_visible_pytest": solve_out.get("final_visible_pytest", ""),
            "modified_files": modified_files,
            "diff_summary": diff_summary,
        }
        (out_dir / "episode_result.json").write_text(
            json.dumps({k: v for k, v in result.items() if k != "modified_files"}, indent=2), encoding="utf-8"
        )
        return result
    finally:
        sb.cleanup()


def run_local_h1_multi_attempt(
    *,
    run_id: str,
    episode_meta: dict[str, Any],
    arm_name: str,
    sidecar_mgr: SidecarManager,
    coordinator: GPUCoordinator,
    seeds: tuple[int, ...] = (101, 202),
    target_total_gpu_s: float | None = None,
    max_turns: int = 6,
) -> dict[str, Any]:
    """Run `h1_2x_immediate_inference` or `h1_budget_matched_inference` on local Qwen3-4B:
    independent seeded attempts on fresh workspaces selected strictly via immutable visible starter tests."""
    attempts: list[dict[str, Any]] = []
    cum_gpu_s = 0.0
    for idx, sd in enumerate(seeds):
        res = run_local_4b_episode(
            run_id=run_id,
            episode_meta=episode_meta,
            arm_name=arm_name,
            sidecar_mgr=sidecar_mgr,
            coordinator=coordinator,
            injection_policy="tool_only",
            mode="eval_frozen",
            max_turns=max_turns,
            temperature=0.6,
            seed=sd,
        )
        attempts.append(res)
        cum_gpu_s += float(res["executive_telemetry"]["local_gpu_s"])
        if target_total_gpu_s is not None and idx >= 0 and cum_gpu_s >= target_total_gpu_s * 0.90:
            break

    # Deterministic selection strictly by immutable visible-test pass rate (NEVER hidden oracle!)
    best = max(attempts, key=lambda r: (r["visible_tests_passed"], r["visible_pass_rate"]))
    budget_chk = (
        evaluate_budget_match_status(cum_gpu_s, target_total_gpu_s)
        if target_total_gpu_s is not None
        else {"status": "fixed_2x_baseline"}
    )
    return {
        **{k: v for k, v in best.items() if k != "modified_files"},
        "arm": arm_name,
        "h1_attempts_run": len(attempts),
        "h1_attempt_seeds": [a["seed"] for a in attempts],
        "h1_total_local_gpu_s": round(cum_gpu_s, 3),
        "h1_selected_seed": best["seed"],
        "budget_match": budget_chk,
    }


def run_paid_h1_multi_attempt(
    *,
    run_id: str,
    episode_meta: dict[str, Any],
    model_ref: str,
    arm_name: str,
    sidecar_mgr: SidecarManager,
    max_attempts: int = 2,
    target_total_shadow_usd: float | None = None,
    max_steps: int = 12,
    max_cumulative_shadow_usd: float = 1.5,
    timeout_s: float = 120.0,
    episode_runner: Any = None,
) -> dict[str, Any]:
    """Symmetrical paid-stratum H1 multi-attempt controller (`h1_2x_immediate_inference` or
    `h1_budget_matched_inference`): runs independent fresh-workspace `opencode run` sessions
    under `eval_frozen`, selects strictly by immutable authoritative visible starter tests,
    and applies the fail-closed ±10% budget-match check."""
    runner = episode_runner or run_paid_opencode_episode
    attempts: list[dict[str, Any]] = []
    cum_usd = 0.0
    for att_idx in range(1, max(1, int(max_attempts)) + 1):
        if cum_usd >= max_cumulative_shadow_usd:
            break
        res = runner(
            run_id=run_id,
            episode_meta=episode_meta,
            model_ref=model_ref,
            arm_name=f"{arm_name}_att{att_idx}",
            sidecar_mgr=sidecar_mgr,
            injection_policy="tool_only",
            mode="eval_frozen",
            max_steps=max_steps,
            max_episode_shadow_usd=max(0.05, max_cumulative_shadow_usd - cum_usd),
            timeout_s=timeout_s,
            prompt_suffix=f"[Independent attempt {att_idx}/{max_attempts}; verify carefully against all visible tests.]",
        )
        attempts.append(res)
        cum_usd += float(res["executive_telemetry"]["shadow_api_usd"])
        if target_total_shadow_usd is not None and cum_usd >= target_total_shadow_usd * 0.90:
            break

    best = max(attempts, key=lambda r: (bool(r.get("visible_tests_passed")), float(r.get("visible_pass_rate", 0.0))))
    budget_chk = (
        evaluate_budget_match_status(cum_usd, target_total_shadow_usd)
        if target_total_shadow_usd is not None
        else {"status": "fixed_2x_baseline"}
    )
    return {
        **best,
        "arm": arm_name,
        "h1_attempts_run": len(attempts),
        "h1_total_shadow_api_usd": round(cum_usd, 6),
        "budget_match": budget_chk,
    }
