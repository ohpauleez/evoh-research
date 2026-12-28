#!/usr/bin/env python3
"""Step 2 verification runner: executes pytest contract suite + sequential live ROCm GPU tests
across ALL 6 H2 adaptive backends (memo_lora_0.5b w/ 3 MeMo stages, sleep_replay_0.5b, metis_4b w/
empty-state snapshot fix, mem1_4b w/ 0-VRAM frozen query, mem1_1.5b, and networkidbd_gating w/
immutable RetrievalDecision supervision + continuation identity tests)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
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
sys.path.insert(0, str(ITEM2B_SRC))

os.environ["HF_HOME"] = str(FEAS_TOOLING / "hf_cache")
os.environ["TMPDIR"] = str(FEAS_TOOLING / "tmp")
os.environ["HF_HUB_OFFLINE"] = "1"

from memory_service.client import SidecarManager
from memory_service.schemas import AdaptationPausedError, ComputeBudget, QueryRequest, RetrievalDecision
from memory_service.synthesis import build_episode_record


def _make_ep(ep_id: str, family: str, era: str, rule_text: str, step: int, passed: bool = True, decisions: list[RetrievalDecision] | None = None):
    return build_episode_record(
        episode_id=ep_id,
        task_id=f"{family}_{ep_id}",
        family=family,
        split="DEV",
        era=era,
        task_brief=f"Enforce {family} {era} contract",
        trace_text=f"Verified {rule_text}",
        diff_summary=rule_text,
        outcome_passed=passed,
        visible_tests_passed=passed,
        step_index=step,
        modified_files={f"{family}/core.py": "def apply_rule(x):\n    return x\n"},
        initial_visible_pytest="FAILED test_core.py - AssertionError",
        final_visible_pytest="2 passed in 0.03s" if passed else "FAILED test_core.py",
        authoritative_facts=[
            {
                "fact_id": f"{family}.rule",
                "version": 1 if era == "v1" else 2,
                "supersedes_id": f"{family}.rule" if era == "v2" else None,
                "content": rule_text,
                "authoritative": True,
            }
        ],
        retrieval_decisions=decisions or [],
    )


def verify_memo_and_continuation(tmp_root: Path) -> dict[str, Any]:
    print("  [GPU 1/6] memo_lora_0.5b (3-stage active interrogation + continuation identity)...", flush=True)
    snap_dir = tmp_root / "snaps_memo"
    ep1 = _make_ep("m1", "ledgerflow", "v1", "Use banker rounding ROUND_HALF_EVEN for ledgerflow v1", 1)
    ep2 = _make_ep("m2", "wirepack", "v1", "Validate CRC32 trailer on wirepack v1 frames", 2)

    with SidecarManager("memo_lora_0.5b", cwd="/tmp/opencode") as c:
        c.write(ep1)
        c1 = c.consolidate(ComputeBudget(max_epochs=2, max_steps=4, seed=101))
        snap = c.snapshot("after_ep1", str(snap_dir))

        # Path A: uninterrupted continuation with ep2
        c.write(ep2)
        c2_unint = c.consolidate(ComputeBudget(max_epochs=2, max_steps=4, seed=202))
        c.set_mode("eval_frozen")
        q_ret_a = c.query(QueryRequest(query_text="wirepack frame validation", task_id="q", family="wirepack", split="DEV", stage="retrieve", metadata={"era": "v1"}))
        q_ver_a = c.query(QueryRequest(query_text="wirepack frame validation", task_id="q", family="wirepack", split="DEV", stage="verify", metadata={"era": "v1", "prior_recall": q_ret_a.text_payload}))
        q_app_a = c.query(QueryRequest(query_text="wirepack frame validation", task_id="q", family="wirepack", split="DEV", stage="apply", metadata={"era": "v1", "prior_recall": q_ver_a.text_payload}))

        # Verify eval_frozen blocks write/consolidate
        frozen_blocked = False
        try:
            c.write(ep2)
        except AdaptationPausedError:
            frozen_blocked = True

        # Path B: reset -> restore(after_ep1) -> continue with identical ep2 & seed
        c.reset("full")
        c.restore(str(Path(snap.bundle_dir) / "manifest.json"), expected_sha256=snap.manifest_sha256)
        c.write(ep2)
        c2_rest = c.consolidate(ComputeBudget(max_epochs=2, max_steps=4, seed=202))
        c.set_mode("eval_frozen")
        q_ret_b = c.query(QueryRequest(query_text="wirepack frame validation", task_id="q", family="wirepack", split="DEV", stage="retrieve", metadata={"era": "v1"}))
        ledger = c.cost_telemetry()

    cont_match = (q_ret_a.text_payload == q_ret_b.text_payload) and (abs((c2_unint.final_loss or 0.0) - (c2_rest.final_loss or 0.0)) < 1e-4)
    return {
        "ok": frozen_blocked and cont_match and not q_ret_a.abstained and not q_ver_a.abstained and not q_app_a.abstained,
        "frozen_blocked": frozen_blocked,
        "continuation_identity_exact": cont_match,
        "loss_uninterrupted": c2_unint.final_loss,
        "loss_restored": c2_rest.final_loss,
        "stages_nonempty": {"retrieve": len(q_ret_a.text_payload) > 0, "verify": len(q_ver_a.text_payload) > 0, "apply": len(q_app_a.text_payload) > 0},
        "peak_vram_gib": ledger.peak_vram_gib,
        "local_gpu_s": round(ledger.local_gpu_s, 3),
    }


def verify_sleep_replay(tmp_root: Path) -> dict[str, Any]:
    print("  [GPU 2/6] sleep_replay_0.5b (mixed replay + continuation identity)...", flush=True)
    snap_dir = tmp_root / "snaps_sleep"
    ep1 = _make_ep("s1", "ledgerflow", "v1", "Banker rounding on ledgerflow", 1)
    ep2 = _make_ep("s2", "queryloom", "v1", "Three-valued NULL comparison in queryloom", 2)
    ep3 = _make_ep("s3", "policyvault", "v1", "Explicit deny overrides allow in policyvault", 3)

    with SidecarManager("sleep_replay_0.5b", cwd="/tmp/opencode") as c:
        c.write(ep1)
        c.consolidate(ComputeBudget(max_epochs=1, max_steps=2, replay_ratio=0.5, seed=11))
        c.write(ep2)
        snap = c.snapshot("pre_ep2_sleep", str(snap_dir))

        c_a = c.consolidate(ComputeBudget(max_epochs=2, max_steps=4, replay_ratio=0.5, seed=22))
        c.write(ep3)
        c_a2 = c.consolidate(ComputeBudget(max_epochs=1, max_steps=2, replay_ratio=0.5, seed=33))
        c.set_mode("eval_frozen")
        qa = c.query(QueryRequest(query_text="policyvault deny override", task_id="q", family="policyvault", split="DEV"))

        c.reset("full")
        c.restore(str(Path(snap.bundle_dir) / "manifest.json"), expected_sha256=snap.manifest_sha256)
        c_b = c.consolidate(ComputeBudget(max_epochs=2, max_steps=4, replay_ratio=0.5, seed=22))
        c.write(ep3)
        c_b2 = c.consolidate(ComputeBudget(max_epochs=1, max_steps=2, replay_ratio=0.5, seed=33))
        c.set_mode("eval_frozen")
        qb = c.query(QueryRequest(query_text="policyvault deny override", task_id="q", family="policyvault", split="DEV"))
        ledger = c.cost_telemetry()

    cont_ok = (qa.text_payload == qb.text_payload) and (abs((c_a2.final_loss or 0.0) - (c_b2.final_loss or 0.0)) < 1e-4)
    return {
        "ok": cont_ok and c_a.detail.get("items_trained", 0) >= 3,
        "continuation_identity_exact": cont_ok,
        "replay_items_trained": c_a.detail.get("items_trained"),
        "peak_vram_gib": ledger.peak_vram_gib,
        "local_gpu_s": round(ledger.local_gpu_s, 3),
    }


def verify_networkidbd_gating(tmp_root: Path) -> dict[str, Any]:
    print("  [GPU 3/6] networkidbd_gating (RetrievalDecision supervision + continuation identity)...", flush=True)
    snap_dir = tmp_root / "snaps_idbd"
    ep1 = _make_ep("n1", "ledgerflow", "v1", "Banker rounding ROUND_HALF_EVEN", 1)
    ep2 = _make_ep("n2", "wirepack", "v1", "Header flag bit 0x04 enables CRC32", 2)

    with SidecarManager("networkidbd_gating", cwd="/tmp/opencode") as c:
        c.write(ep1)
        c.write(ep2)
        q1 = c.query(QueryRequest(query_text="wirepack CRC32 header flag", task_id="q1", family="wirepack", split="DEV", metadata={"era": "v1"}))
        decs = [RetrievalDecision(**d) for d in q1.backend_meta["retrieval_decisions"]]
        assert len(decs) > 0 and len(decs[0].feature_vector_256) == 256
        snap = c.snapshot("pre_supervise", str(snap_dir))

        # Uninterrupted supervision on exact RetrievalDecision vectors
        ep3 = _make_ep("n3", "wirepack", "v1", "Verify wirepack checksum", 3, passed=True, decisions=decs)
        c.write(ep3)
        c.set_mode("eval_frozen")
        qa = c.query(QueryRequest(query_text="wirepack CRC32 header flag", task_id="q2", family="wirepack", split="DEV", metadata={"era": "v1"}))

        # Restored continuation
        c.reset("full")
        c.restore(str(Path(snap.bundle_dir) / "manifest.json"), expected_sha256=snap.manifest_sha256)
        c.write(ep3)
        c.set_mode("eval_frozen")
        qb = c.query(QueryRequest(query_text="wirepack CRC32 header flag", task_id="q2", family="wirepack", split="DEV", metadata={"era": "v1"}))
        ledger = c.cost_telemetry()

    cont_ok = (qa.text_payload == qb.text_payload) and (qa.backend_meta["retrieval_decisions"][0]["predicted_score"] == qb.backend_meta["retrieval_decisions"][0]["predicted_score"])
    return {
        "ok": cont_ok and not qa.abstained and len(decs) > 0,
        "continuation_identity_exact": cont_ok,
        "decisions_recorded": len(decs),
        "top_score": qa.backend_meta["retrieval_decisions"][0]["predicted_score"],
        "local_gpu_s": round(ledger.local_gpu_s, 4),
    }


def verify_mem1_backend(variant: str, tmp_root: Path) -> dict[str, Any]:
    label = f"mem1_{variant}"
    print(f"  [GPU {4 if variant == '4b' else 5}/6] {label} (lazy GPU write -> eval_frozen unload -> 0-VRAM CPU query)...", flush=True)
    snap_dir = tmp_root / f"snaps_{label}"
    ep1 = _make_ep(f"c1_{variant}", "ledgerflow", "v1", "Token ORION-7391 and ROUND_HALF_EVEN rule", 1)

    with SidecarManager(label, cwd="/tmp/opencode", startup_timeout_s=180.0) as c:
        w = c.write(ep1)
        c.set_mode("eval_frozen")
        q_frozen = c.query(QueryRequest(query_text="ledgerflow rule", task_id="q1", family="ledgerflow", split="DEV"))
        frozen_blocked = False
        try:
            c.write(ep1)
        except AdaptationPausedError:
            frozen_blocked = True
        snap = c.snapshot("frozen_is", str(snap_dir))
        c.reset("full")
        assert c.query(QueryRequest(query_text="ledgerflow", task_id="q2", split="DEV")).abstained
        c.restore(str(Path(snap.bundle_dir) / "manifest.json"), expected_sha256=snap.manifest_sha256)
        q_rest = c.query(QueryRequest(query_text="ledgerflow rule", task_id="q3", family="ledgerflow", split="DEV"))
        ledger = c.cost_telemetry()

    return {
        "ok": (
            not q_frozen.abstained
            and q_frozen.text_payload == q_rest.text_payload
            and q_frozen.backend_meta.get("gpu_loaded") is False
            and frozen_blocked
        ),
        "frozen_query_gpu_loaded": q_frozen.backend_meta.get("gpu_loaded"),
        "frozen_blocked": frozen_blocked,
        "snapshot_restore_exact": q_frozen.text_payload == q_rest.text_payload,
        "is_chars": w.detail.get("is_chars"),
        "peak_vram_gib": ledger.peak_vram_gib,
        "local_gpu_s": round(ledger.local_gpu_s, 3),
    }


def verify_metis_4b(tmp_root: Path) -> dict[str, Any]:
    print("  [GPU 6/6] metis_4b (empty-state snapshot/restore + commit_turn + eval_frozen + recall)...", flush=True)
    snap_dir = tmp_root / "snaps_metis"
    ep1 = _make_ep("mt1", "ledgerflow", "v1", "The synthetic repository launch token is ORION-7391.", 1)

    with SidecarManager("metis_4b", cwd="/tmp/opencode", startup_timeout_s=180.0) as c:
        # 1. Empty-state snapshot -> restore MUST NOT crash!
        empty_snap = c.snapshot("empty_before_commit", str(snap_dir))
        assert empty_snap.extra_meta.get("has_committed_state") is False
        c.restore(str(Path(empty_snap.bundle_dir) / "manifest.json"), expected_sha256=empty_snap.manifest_sha256)
        q_empty = c.query(QueryRequest(query_text="What token?", task_id="q0", split="DEV"))
        assert q_empty.abstained

        # 2. Commit -> freeze -> recall -> snapshot -> reset -> restore -> recall
        c.write(ep1)
        c.set_mode("eval_frozen")
        frozen_blocked = False
        try:
            c.write(ep1)
        except AdaptationPausedError:
            frozen_blocked = True
        q1 = c.query(QueryRequest(query_text="What synthetic repository launch token did I ask you to remember?", task_id="q1", split="DEV"))
        full_snap = c.snapshot("after_orion", str(snap_dir))
        c.reset("full")
        assert c.query(QueryRequest(query_text="What token?", task_id="q2", split="DEV")).abstained
        c.restore(str(Path(full_snap.bundle_dir) / "manifest.json"), expected_sha256=full_snap.manifest_sha256)
        q2 = c.query(QueryRequest(query_text="What synthetic repository launch token did I ask you to remember?", task_id="q3", split="DEV"))
        ledger = c.cost_telemetry()

    return {
        "ok": (
            empty_snap.extra_meta.get("has_committed_state") is False
            and full_snap.extra_meta.get("has_committed_state") is True
            and frozen_blocked
            and not q1.abstained
            and q1.text_payload == q2.text_payload
            and ("ORION-7391" in q1.text_payload)
        ),
        "empty_state_snapshot_restore_ok": True,
        "frozen_blocked": frozen_blocked,
        "recalled_orion": "ORION-7391" in q1.text_payload,
        "restore_recall_exact": q1.text_payload == q2.text_payload,
        "answer_sample": q1.text_payload[:160],
        "code_license": ledger.code_license,
        "peak_vram_gib": ledger.peak_vram_gib,
        "local_gpu_s": round(ledger.local_gpu_s, 3),
    }


def main() -> None:
    t0 = time.perf_counter()
    print("=== Step 2: Memory-Service Contract, Security, Concurrency & Live GPU Verification ===", flush=True)

    # 1. Run pytest non-parametric, security, concurrency & cold-import suite
    pt_proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-v", str(ITEM2B_DIR / "tests" / "test_memory_service.py")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    print(pt_proc.stdout, flush=True)
    if pt_proc.returncode != 0:
        print(pt_proc.stderr, flush=True)
        raise SystemExit(pt_proc.returncode)

    # 2. Sequential live ROCm GPU tests across all 6 adaptive backends (never co-locating 4B models!)
    tmp_root = Path(tempfile.mkdtemp(prefix="evoh_step2_gpu_", dir=str(FEAS_TOOLING / "tmp")))
    try:
        gpu_results = {
            "memo_lora_0.5b": verify_memo_and_continuation(tmp_root),
            "sleep_replay_0.5b": verify_sleep_replay(tmp_root),
            "networkidbd_gating": verify_networkidbd_gating(tmp_root),
            "mem1_4b": verify_mem1_backend("4b", tmp_root),
            "mem1_1.5b": verify_mem1_backend("1.5b", tmp_root),
            "metis_4b": verify_metis_4b(tmp_root),
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    all_ok = (pt_proc.returncode == 0) and all(v["ok"] for v in gpu_results.values())
    report = {
        "schema": "evoh.item2b.memory_service_contract_tests/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_passed": all_ok,
        "total_wall_s": round(time.perf_counter() - t0, 2),
        "pytest_contract_suite": {
            "returncode": pt_proc.returncode,
            "passed": pt_proc.returncode == 0,
        },
        "live_rocm_adaptive_backends": gpu_results,
    }
    out_path = ITEM2B_DIR / "data" / "memory-service-contract-tests.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    if not all_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
