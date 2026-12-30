"""DEV-only verified-episode runner for Tier-1 v2 (Nagini 1.3.1 + AST-erased pytest)
with corrected non-double-counted V2SpendJournal, explicit v2 hints_path wiring,
and resumable attempt/episode checkpointing."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM3_DIR = REPO_ROOT / "work" / "h1-h2-tier1-fixed-bank-study"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"

for _p in (str(ITEM2B_DIR / "src"), str(ITEM3_DIR / "src"), str(ITEM_DIR / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from harness.executive import (  # noqa: E402
    MODEL_SHADOW_RATES,
    _parse_plugin_telemetry,
    compute_shadow_api_usd,
    compute_workspace_diff,
)
from harness.headless_cli_fallback import parse_opencode_json_stream  # noqa: E402
from item3_runner import (  # noqa: E402
    ALLOWED_EXECUTIVE_MODELS,
    PRELAUNCH_ENVELOPE_USD,
    STRATUM_TO_MODEL,
    BudgetGuardExceeded,
    ModelAllowlistViolation,
    assert_no_leftover_sandboxes,
    assert_paid_model_allowed,
    check_mem_available_gib,
    decode_proc_stream,
    diff_cost_ledgers,
    extract_plugin_query_latency_s,
    is_pre_dispatch_transient_error,
    start_frozen_sidecar,
    utc_now_iso,
)
from nagini_grader import create_verified_episode_sandbox, grade_verified_workspace  # noqa: E402


class SplitViolation(RuntimeError):
    """Raised if any non-DEV episode is passed to the Tier-1 v2 DEV calibration runner."""


class V2SpendJournal:
    """Line-flushed append-only shadow-API spend journal with corrected non-double-counted
    `unknown_partial` settlement (`unknown_topup = max(0.0, envelope - reconciled)`)."""

    def __init__(self, path: Path, cap_usd: float) -> None:
        self.path = Path(path)
        self.cap_usd = float(cap_usd)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        recs: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                recs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return recs

    def summary(self) -> dict[str, Any]:
        recs = self._load()
        active_res: dict[str, float] = {}
        reconciled_usd = 0.0
        unknown_topup_usd = 0.0
        completed = 0
        unknown_cnt = 0

        for r in recs:
            aid = str(r.get("attempt_id", ""))
            if r.get("kind") == "reserve":
                active_res[aid] = float(r.get("envelope_usd", 0.0))
            elif r.get("kind") == "settle":
                active_res.pop(aid, None)
                completed += 1
                reconciled_usd += float(r.get("reconciled_usd", 0.0))
                top = float(r.get("unknown_topup_usd", 0.0))
                if r.get("usage_reconciliation") == "unknown_partial":
                    unknown_cnt += 1
                    unknown_topup_usd += top

        dangling = sum(active_res.values())
        total_committed = reconciled_usd + unknown_topup_usd + dangling
        return {
            "cap_usd": round(self.cap_usd, 6),
            "reconciled_usd": round(reconciled_usd, 6),
            "unknown_topup_usd": round(unknown_topup_usd + dangling, 6),
            "dangling_reservations": len(active_res),
            "total_committed_usd": round(total_committed, 6),
            "remaining_usd": round(max(0.0, self.cap_usd - total_committed), 6),
            "completed_attempts": completed,
            "unknown_partial_attempts": unknown_cnt,
        }

    def _append(self, rec: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
            fh.flush()

    def next_attempt_id(self, base_id: str) -> str:
        """Return `base_id` if unused in the journal, else a monotonic restart-unique suffix `:n<k>`."""
        used = {str(r.get("attempt_id", "")) for r in self._load()}
        if base_id not in used:
            return base_id
        k = 1
        while f"{base_id}:n{k}" in used:
            k += 1
        return f"{base_id}:n{k}"

    def reserve(
        self, attempt_id: str, *, model_ref: str, run_id: str, stratum: str, arm: str, episode_id: str
    ) -> float:
        assert_paid_model_allowed(model_ref)
        env_usd = PRELAUNCH_ENVELOPE_USD[model_ref]
        cur = self.summary()
        if cur["total_committed_usd"] + env_usd > self.cap_usd + 1e-9:
            raise BudgetGuardExceeded(
                f"V2SpendJournal guard tripped before {attempt_id}: "
                f"committed=${cur['total_committed_usd']:.4f} + env=${env_usd:.4f} > cap=${self.cap_usd:.4f}"
            )
        self._append(
            {
                "timestamp_utc": utc_now_iso(),
                "kind": "reserve",
                "attempt_id": attempt_id,
                "run_id": run_id,
                "stratum": stratum,
                "arm": arm,
                "episode_id": episode_id,
                "model_ref": model_ref,
                "envelope_usd": env_usd,
            }
        )
        # Return post-reserve remaining headroom for plugin cap binding
        post_committed = cur["total_committed_usd"] + env_usd
        return round(max(0.01, self.cap_usd - post_committed), 6)

    def settle(
        self,
        attempt_id: str,
        *,
        model_ref: str,
        reconciled_usd: float,
        usage_reconciliation: str,
        returncode: int,
        timed_out: bool,
    ) -> float:
        env_usd = PRELAUNCH_ENVELOPE_USD[model_ref]
        rec_f = float(reconciled_usd)
        topup = max(0.0, env_usd - rec_f) if usage_reconciliation == "unknown_partial" else 0.0
        self._append(
            {
                "timestamp_utc": utc_now_iso(),
                "kind": "settle",
                "attempt_id": attempt_id,
                "model_ref": model_ref,
                "reconciled_usd": round(rec_f, 6),
                "unknown_topup_usd": round(topup, 6),
                "usage_reconciliation": usage_reconciliation,
                "returncode": int(returncode),
                "timed_out": bool(timed_out),
            }
        )
        return round(topup, 6)


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
        fh.flush()


def start_v2_sidecar(arm_name: str, *, hints_path: Path | None = None) -> tuple[Any, dict[str, Any]]:
    """Start frozen sidecar with explicit v2 `hints_path` whenever `arm_name == 'oracle_dev_only'`."""
    if arm_name == "oracle_dev_only":
        if hints_path is None or not Path(hints_path).exists():
            raise FileNotFoundError(f"Explicit v2 hints_path required for oracle_dev_only, got: {hints_path}")
        return start_frozen_sidecar("oracle_dev_only", backend_kwargs={"hints_path": str(Path(hints_path).resolve())})
    return start_frozen_sidecar("no_memory")


def run_v2_dev_episode(
    *,
    run_id: str,
    stratum: str,
    arm_name: str,
    episode_meta: dict[str, Any],
    base_dir: Path,
    model_ref: str,
    sidecar_mgr: Any,
    spend_journal: V2SpendJournal,
    max_steps: int = 16,
    timeout_s: float = 180.0,
    max_transient_retries: int = 2,
    runs_root: Path | None = None,
    proc_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Execute one DEV Tier-1 v2 episode (strictly `split == 'DEV'`), grading with Nagini + AST-erased pytest."""
    assert_paid_model_allowed(model_ref)
    if str(episode_meta.get("split", "")).upper() != "DEV":
        raise SplitViolation(f"Refusing non-DEV episode in v2 calibration runner: {episode_meta.get('episode_id')}")
    for forbidden in ("suite_v2/episodes/holdout", "suite_v2/episodes/vault", "suite_v2/oracles/vault"):
        if (ITEM_DIR / forbidden).exists():
            raise SplitViolation(f"Forbidden HOLDOUT/VAULT directory exists during DEV calibration: {forbidden}")
    check_mem_available_gib(2.0)

    ep_id = str(episode_meta["episode_id"])
    base_runs = runs_root or (ITEM_DIR / "data" / "runs")
    arm_dir = base_runs / run_id / stratum / arm_name
    ckpt_path = arm_dir / "checkpoint.jsonl"
    attempts_path = arm_dir / "attempts.jsonl"

    for prev in _load_jsonl(ckpt_path):
        if prev.get("episode_id") == ep_id and prev.get("status") == "completed":
            return prev

    starter_dir = base_dir / episode_meta["starter_dir"]
    oracle_file = base_dir / episode_meta["oracle_file"]
    harness_rel = episode_meta.get("contract_harness_file")
    harness_file = (base_dir / harness_rel) if harness_rel else None
    allowlist = list(episode_meta["package_source_allowlist"])
    exp_tests = int(episode_meta["expected_oracle_test_count"])
    pkg_name = str(episode_meta["family"])
    contract_mode = str(episode_meta.get("contract_mode", "frozen_public_contract"))
    verify_targets = list(episode_meta.get("nagini_verify_targets") or [])
    rates = MODEL_SHADOW_RATES[model_ref]
    injection_policy = "hybrid" if arm_name == "oracle_dev_only" else "tool_only"

    task_prompt = str(episode_meta["task_brief"])
    targets_str = " ".join(verify_targets) if verify_targets else f"{pkg_name}/"
    if contract_mode == "deleaked_family_contract":
        task_prompt += (
            "\n\nIMPORTANT (Nagini Modular Verification): Author/strengthen the function's `Ensures(...)` "
            "postconditions so they formally express the active family specification on the returned value, "
            "without altering the function signature, decorators, or frozen base predicates."
        )
    else:
        task_prompt += (
            "\n\nIMPORTANT (Frozen Public Spec): Do NOT modify frozen function signatures, decorators, "
            "`Requires`/`Ensures`/`Exsures`, or frozen `@Predicate`/`@Pure` helpers, and do NOT use "
            "`Assume`, `@ContractOnly`, `@abstractmethod`, or `# type: ignore`. "
            "Add loop `Invariant(...)` / proof steps as needed."
        )
    task_prompt += f"\n\nVerify your fix with BOTH `nagini {targets_str}` AND `pytest -q` before finishing."

    all_attempts: list[dict[str, Any]] = []
    final_rec: dict[str, Any] | None = None

    for r_idx in range(0, max_transient_retries + 1):
        attempt_id = spend_journal.next_attempt_id(f"{run_id}:{stratum}:{arm_name}:{ep_id}:r{r_idx}")
        post_res_headroom = spend_journal.reserve(
            attempt_id,
            model_ref=model_ref,
            run_id=run_id,
            stratum=stratum,
            arm=arm_name,
            episode_id=ep_id,
        )
        plugin_cap = round(min(1.0, max(0.01, post_res_headroom)), 6)
        plugin_opts = {
            "sidecarUrl": sidecar_mgr.base_url,
            "queryToken": sidecar_mgr.query_token,
            "armName": arm_name,
            "taskId": str(episode_meta["task_id"]),
            "family": pkg_name,
            "era": str(episode_meta["era"]),
            "split": "DEV",
            "mode": "eval_frozen",
            "injectionPolicy": injection_policy,
            "maxQueryCallsPerEpisode": 6,
            "maxInjectTokens": 384,
            "maxOutputTokensPerRequest": 2048,
            "maxInputCharsPerRequest": 64000,
            "maxEpisodeShadowUsd": plugin_cap,
            "inputUsdPerMTok": rates["input"],
            "outputUsdPerMTok": rates["output"],
            "cacheReadUsdPerMTok": rates["cache_read"],
        }
        sb = create_verified_episode_sandbox(
            run_id=f"{run_id}_{stratum}",
            episode_id=f"{arm_name}_{ep_id}_r{r_idx}",
            starter_dir=starter_dir,
            plugin_options=plugin_opts,
            enable_plugin=True,
            max_steps=max_steps,
        )
        out_dir = arm_dir / f"{ep_id}_r{r_idx}"
        out_dir.mkdir(parents=True, exist_ok=True)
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

        ledger_before = sidecar_mgr.client.cost_telemetry().model_dump(mode="json")
        started_utc = utc_now_iso()
        t0 = time.perf_counter()
        settled = False
        try:
            runner = proc_runner or subprocess.run
            try:
                proc = runner(cmd, cwd=str(sb.workspace_dir), env=env, capture_output=True, text=True, timeout=timeout_s)
                rc = int(proc.returncode)
                timed_out = False
                raw_stdout = decode_proc_stream(proc.stdout)
                raw_stderr = decode_proc_stream(proc.stderr)
            except subprocess.TimeoutExpired as exc:
                rc = 124
                timed_out = True
                raw_stdout = decode_proc_stream(exc.stdout)
                raw_stderr = decode_proc_stream(exc.stderr) or f"opencode timed out after {timeout_s}s"
            wall_s = round(time.perf_counter() - t0, 3)
            ended_utc = utc_now_iso()

            red_out = raw_stdout.replace(sidecar_mgr.query_token, "[REDACTED_TOKEN]")
            red_err = raw_stderr.replace(sidecar_mgr.query_token, "[REDACTED_TOKEN]")
            (out_dir / "raw_cli.jsonl").write_text(red_out, encoding="utf-8")
            tel_path = out_dir / "plugin_telemetry.jsonl"
            if sb.telemetry_path.exists():
                tel_path.write_text(
                    sb.telemetry_path.read_text(encoding="utf-8", errors="ignore").replace(
                        sidecar_mgr.query_token, "[REDACTED_TOKEN]"
                    ),
                    encoding="utf-8",
                )

            cli_stats = parse_opencode_json_stream(red_out)
            tel_stats = _parse_plugin_telemetry(tel_path)
            q_lat_s = extract_plugin_query_latency_s(tel_path)
            in_t = max(int(cli_stats["input_tokens"]), int(tel_stats["input_tokens"]))
            out_t = max(int(cli_stats["output_tokens"]), int(tel_stats["output_tokens"]))
            reas_t = max(int(cli_stats["reasoning_tokens"]), int(tel_stats["reasoning_tokens"]))
            cr_t = max(int(cli_stats["cache_read_tokens"]), int(tel_stats["cache_read_tokens"]))
            cw_t = max(int(cli_stats["cache_write_tokens"]), int(tel_stats["cache_write_tokens"]))
            nat_usd = max(float(cli_stats["native_cost_usd"]), float(tel_stats["native_cost_usd"]))
            steps = max(int(cli_stats["steps"]), int(tel_stats["steps"]))
            tot_tok = in_t + out_t + reas_t + cr_t + cw_t
            shadow_usd = compute_shadow_api_usd(
                model_ref,
                in_t,
                out_t,
                cr_t,
                reasoning_tokens=reas_t,
                cache_write_tokens=cw_t,
                native_cost_usd=nat_usd,
            )

            transient = is_pre_dispatch_transient_error(
                returncode=rc, timed_out=timed_out, steps=steps, total_tokens=tot_tok, stderr_text=red_err
            )
            if rc == 0 and (steps > 0 or tot_tok > 0):
                usage_rec = "reconciled"
            elif transient:
                usage_rec = "pre_dispatch_transient"
            elif timed_out or rc != 0:
                usage_rec = "unknown_partial"
            else:
                usage_rec = "reconciled"

            unk_topup = spend_journal.settle(
                attempt_id,
                model_ref=model_ref,
                reconciled_usd=shadow_usd,
                usage_reconciliation=usage_rec,
                returncode=rc,
                timed_out=timed_out,
            )
            settled = True

            grade = grade_verified_workspace(
                workspace_dir=sb.workspace_dir,
                starter_dir=starter_dir,
                oracle_test_file=oracle_file,
                package_name=pkg_name,
                package_source_allowlist=allowlist,
                expected_oracle_test_count=exp_tests,
                contract_mode=contract_mode,
                nagini_verify_targets=verify_targets,
                contract_harness_file=harness_file,
                nagini_timeout_s=60.0,
                pytest_timeout_s=45.0,
            )
            _, diff_summary = compute_workspace_diff(starter_dir, sb.workspace_dir, allowlist)
            (out_dir / "oracle_report.xml").write_text(str(grade["pytest"].get("junit_xml", "")), encoding="utf-8")
            (out_dir / "grader_pytest.txt").write_text(
                str(grade["pytest"].get("stdout", "")) + "\n" + str(grade["pytest"].get("stderr", "")),
                encoding="utf-8",
            )
            ledger_after = sidecar_mgr.client.cost_telemetry().model_dump(mode="json")
            ldelta = diff_cost_ledgers(ledger_before, ledger_after)

            if transient or (rc != 0 and not timed_out and steps == 0 and tot_tok == 0):
                status = "infra_error"
            else:
                status = "completed"

            a_rec = {
                "schema": "evoh.v2.attempt_result/v1",
                "attempt_id": attempt_id,
                "run_id": run_id,
                "stratum": stratum,
                "arm": arm_name,
                "episode_id": ep_id,
                "family": pkg_name,
                "episode_type": str(episode_meta.get("episode_type", "")),
                "contract_mode": contract_mode,
                "split": "DEV",
                "era": str(episode_meta["era"]),
                "model_ref": model_ref,
                "transport": "opencode_v2_plugin",
                "started_utc": started_utc,
                "ended_utc": ended_utc,
                "returncode": rc,
                "timed_out": timed_out,
                "wall_s": wall_s,
                "status": status,
                "transient_pre_dispatch": transient,
                "usage_reconciliation": usage_rec,
                "shadow_api_usd": shadow_usd,
                "unknown_topup_usd": unk_topup,
                "steps": steps,
                "tokens": {"input": in_t, "output": out_t, "reasoning": reas_t, "cache_read": cr_t, "cache_write": cw_t},
                "plugin_logged_query_latency_s": q_lat_s,
                "sidecar_delta": ldelta,
                "outcome_passed": bool(grade["passed"]) and status == "completed",
                "failure_category": "infra_error" if status == "infra_error" else ("timed_out" if timed_out and not grade["passed"] else grade["failure_category"]),
                "nagini_ok": bool(grade["nagini_ok"]),
                "pytest_ok": bool(grade["pytest_ok"]),
                "contract_check": grade["contract_check"],
                "called_frozen_pure_in_exec_body": grade["called_frozen_pure_in_exec_body"],
                "used_frozen_pure_shortcut": bool(grade["used_frozen_pure_shortcut"]),
                "nagini_total_wall_s": grade["nagini_total_wall_s"],
                "diff_summary": diff_summary,
            }
            _append_jsonl(attempts_path, a_rec)
            all_attempts.append(a_rec)
            final_rec = a_rec
            if not transient:
                break
        except Exception:
            if not settled:
                spend_journal.settle(
                    attempt_id,
                    model_ref=model_ref,
                    reconciled_usd=0.0,
                    usage_reconciliation="unknown_partial",
                    returncode=-1,
                    timed_out=False,
                )
            raise
        finally:
            sb.cleanup()

    assert final_rec is not None
    ep_res = {
        **final_rec,
        "schema": "evoh.v2.episode_result/v1",
        "total_launches": len(all_attempts),
        "transient_retries_run": max(0, len(all_attempts) - 1),
        "total_shadow_api_usd": round(sum(a["shadow_api_usd"] for a in all_attempts), 6),
        "total_unknown_topup_usd": round(sum(a["unknown_topup_usd"] for a in all_attempts), 6),
        "total_wall_s": round(sum(a["wall_s"] for a in all_attempts), 3),
    }
    _append_jsonl(ckpt_path, ep_res)
    return ep_res


__all__ = [
    "ALLOWED_EXECUTIVE_MODELS",
    "BudgetGuardExceeded",
    "ModelAllowlistViolation",
    "STRATUM_TO_MODEL",
    "SplitViolation",
    "V2SpendJournal",
    "assert_no_leftover_sandboxes",
    "run_v2_dev_episode",
    "start_v2_sidecar",
]
