"""Step 2 pytest contract suite for the 8-op Memory-Service sidecar (non-parametric + security + concurrency)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_SRC = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite" / "src"
ITEM2A_SRC = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build" / "src"
if str(ITEM2B_SRC) not in sys.path:
    sys.path.insert(0, str(ITEM2B_SRC))

from memory_service.client import SidecarManager
from memory_service.schemas import (
    AdaptationPausedError,
    ComputeBudget,
    QueryRequest,
    SnapshotIntegrityError,
    SplitIsolationError,
)
from memory_service.synthesis import build_episode_record


def _sample_passed_ep(ep_id: str = "ep_001", family: str = "ledgerflow", era: str = "v1", step: int = 1, fact_ver: int = 1, supersedes: str | None = None):
    return build_episode_record(
        episode_id=ep_id,
        task_id=f"{family}_{ep_id}",
        family=family,
        split="DEV",
        era=era,
        task_brief=f"Implement {family} {era} rounding invariant",
        trace_text="Edited ledger.py and verified pytest",
        diff_summary=f"Updated {family}.py to enforce {era} invariant",
        outcome_passed=True,
        visible_tests_passed=True,
        step_index=step,
        modified_files={f"{family}/core.py": "def compute_total(x):\n    return round(x, 2)\n"},
        initial_visible_pytest="FAILED test_basic.py::test_round - AssertionError: expected banker rounding",
        final_visible_pytest="2 passed in 0.04s",
        authoritative_facts=[
            {
                "fact_id": f"{family}.rounding_rule",
                "version": fact_ver,
                "supersedes_id": supersedes,
                "content": f"{family} {era} rule: use {'ROUND_HALF_EVEN' if era == 'v1' else 'ROUND_HALF_UP_CENTS'}",
                "authoritative": True,
            }
        ],
    )


def _sample_failed_ep(ep_id: str = "ep_fail", family: str = "schedgrid", step: int = 2):
    return build_episode_record(
        episode_id=ep_id,
        task_id=f"{family}_{ep_id}",
        family=family,
        split="DEV",
        era="v1",
        task_brief="Fix DAG topological tie-breaker",
        trace_text="Attempted reverse sort; failed tests",
        diff_summary="Reversed heap tie-break order",
        outcome_passed=False,
        visible_tests_passed=False,
        step_index=step,
        initial_visible_pytest="FAILED test_dag.py::test_order - AssertionError",
        final_visible_pytest="FAILED test_dag.py::test_order - AssertionError: wrong tie-break",
    )


def test_synthesis_failed_episode_never_emits_positive_rem_or_qa():
    passed = _sample_passed_ep()
    assert passed.rem_phases is not None
    assert passed.failure_warning is None
    assert len(passed.qa_pairs) == 2

    failed = _sample_failed_ep()
    assert failed.rem_phases is None
    assert failed.failure_warning is not None
    assert failed.qa_pairs == []


def test_cold_outside_repo_subprocess_import():
    """Verify cold subprocess launched from /tmp/opencode imports both Item 2b and Item 2a src cleanly."""
    py_exe = str(REPO_ROOT / "tooling" / "h1-h2-feasibility" / ".venv" / "bin" / "python")
    abs_pypath = f"{ITEM2B_SRC.resolve()}:{ITEM2A_SRC.resolve()}"
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": abs_pypath,
        "HF_HOME": str((REPO_ROOT / "tooling" / "h1-h2-feasibility" / "hf_cache").resolve()),
        "TMPDIR": str((REPO_ROOT / "tooling" / "h1-h2-feasibility" / "tmp").resolve()),
        "HF_HUB_OFFLINE": "1",
    }
    code = (
        "import memory_service.server, memory_service.backends.adaptive, mem1_grpo, metis_tf527, network_idbd; "
        "print('COLD_IMPORT_OK')"
    )
    proc = subprocess.run(
        [py_exe, "-c", code],
        cwd="/tmp/opencode",
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"Cold import failed: {proc.stderr}"
    assert "COLD_IMPORT_OK" in proc.stdout


def test_dual_token_role_separation_and_eval_frozen(tmp_path: Path):
    with SidecarManager("structured_procedural_docs", cwd="/tmp/opencode") as client:
        # Read-only query_token allowed on /health and /query
        st, _ = client.raw_request("GET", "/health", token=client.query_token)
        assert st == 200
        st, _ = client.raw_request(
            "POST", "/query", QueryRequest(query_text="hello", task_id="t1", split="DEV").model_dump(mode="json"),
            token=client.query_token,
        )
        assert st == 200

        # Read-only query_token MUST get HTTP 403 on ALL admin/mutation routes
        for method, route, body in [
            ("POST", "/write", _sample_passed_ep().model_dump(mode="json")),
            ("POST", "/consolidate", ComputeBudget().model_dump(mode="json")),
            ("POST", "/set_mode", {"mode": "eval_frozen"}),
            ("POST", "/reset", {"scope": "full"}),
            ("POST", "/snapshot", {"tag": "t", "out_dir": str(tmp_path)}),
            ("POST", "/restore", {"manifest_path": str(tmp_path / "m.json")}),
            ("GET", "/cost_telemetry", None),
            ("POST", "/shutdown", {}),
        ]:
            st, body_out = client.raw_request(method, route, body, token=client.query_token)
            assert st == 403, f"Expected 403 for query_token on {method} {route}, got {st}: {body_out}"

        # Admin token performs write -> freeze -> eval_frozen blocks write & consolidate with HTTP 409
        rec = client.write(_sample_passed_ep())
        assert rec.records_ingested >= 2
        client.set_mode("eval_frozen")
        with pytest.raises(AdaptationPausedError):
            client.write(_sample_passed_ep("ep_002"))
        with pytest.raises(AdaptationPausedError):
            client.consolidate(ComputeBudget())


def test_oracle_dev_only_split_isolation(tmp_path: Path):
    hints_file = tmp_path / "dev_hints.json"
    hints_file.write_text(json.dumps({"hints": {"dev_task_1": "Use banker rounding."}}), encoding="utf-8")
    with SidecarManager("oracle_dev_only", backend_kwargs={"hints_path": str(hints_file)}, cwd="/tmp/opencode") as client:
        resp = client.query(QueryRequest(query_text="rounding", task_id="dev_task_1", split="DEV"))
        assert not resp.abstained
        assert "banker rounding" in resp.text_payload
        with pytest.raises(SplitIsolationError):
            client.query(QueryRequest(query_text="rounding", task_id="dev_task_1", split="HOLDOUT"))
        with pytest.raises(SplitIsolationError):
            client.query(QueryRequest(query_text="rounding", task_id="dev_task_1", split="VAULT"))


def test_episodic_rag_bm25_bge_bitemporal_and_tamper_detection(tmp_path: Path):
    with SidecarManager("episodic_rag", backend_kwargs={"encoder_device": "cpu"}, cwd="/tmp/opencode") as client:
        client.write(_sample_passed_ep("ep_v1", "ledgerflow", "v1", step=1, fact_ver=1))
        client.write(_sample_passed_ep("ep_v2", "ledgerflow", "v2", step=5, fact_ver=2, supersedes="ledgerflow.rounding_rule"))
        resp = client.query(QueryRequest(query_text="ledgerflow rounding rule", task_id="q1", family="ledgerflow", split="DEV"))
        assert not resp.abstained
        assert "ROUND_HALF_UP_CENTS" in resp.text_payload
        assert "ROUND_HALF_EVEN" not in resp.text_payload
        assert resp.backend_meta["dense_model"] == "BAAI/bge-small-en-v1.5"

        # Snapshot -> reset -> restore round-trip
        snap = client.snapshot("rag_s1", str(tmp_path))
        client.reset("full")
        assert client.query(QueryRequest(query_text="ledgerflow", task_id="q2", split="DEV")).abstained
        client.restore(str(Path(snap.bundle_dir) / "manifest.json"), expected_sha256=snap.manifest_sha256)
        resp2 = client.query(QueryRequest(query_text="ledgerflow rounding rule", task_id="q3", family="ledgerflow", split="DEV"))
        assert resp2.text_payload == resp.text_payload

        # Tamper detection
        meta_file = Path(snap.bundle_dir) / "meta.json"
        meta_file.write_text(meta_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
        with pytest.raises(SnapshotIntegrityError):
            client.restore(str(Path(snap.bundle_dir) / "manifest.json"))


def test_concurrent_set_mode_serialization_race(tmp_path: Path):
    """Interleaved concurrent writes vs set_mode('eval_frozen'): zero writes may land after freeze receipt."""
    with SidecarManager("structured_procedural_docs", cwd="/tmp/opencode") as client:
        freeze_done_t = [0.0]
        post_freeze_accepted: list[str] = []
        errors: list[str] = []

        def writer(wid: int) -> None:
            for k in range(15):
                ep = _sample_passed_ep(f"race_{wid}_{k}", step=k + 1)
                t_before = time.perf_counter()
                try:
                    client.write(ep)
                    if freeze_done_t[0] > 0.0 and t_before > freeze_done_t[0]:
                        post_freeze_accepted.append(ep.episode_id)
                except AdaptationPausedError:
                    pass
                except Exception as exc:
                    errors.append(str(exc))

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        time.sleep(0.02)
        client.set_mode("eval_frozen")
        freeze_done_t[0] = time.perf_counter()
        for t in threads:
            t.join()

        assert not errors, f"Unexpected HTTP errors during race test: {errors}"
        assert not post_freeze_accepted, f"Writes succeeded after eval_frozen receipt: {post_freeze_accepted}"


def test_no_memory_and_shuffled_experience(tmp_path: Path):
    with SidecarManager("no_memory", cwd="/tmp/opencode") as nm:
        nm.write(_sample_passed_ep())
        assert nm.query(QueryRequest(query_text="anything", task_id="t", split="DEV")).abstained

    with SidecarManager("shuffled_experience", cwd="/tmp/opencode") as sh:
        sh.write(_sample_passed_ep("ep_a", "ledgerflow"))
        sh.write(_sample_passed_ep("ep_b", "wirepack"))
        resp = sh.query(QueryRequest(query_text="ledgerflow", task_id="t", family="ledgerflow", split="DEV"))
        assert not resp.abstained
        assert "wirepack" in resp.text_payload
