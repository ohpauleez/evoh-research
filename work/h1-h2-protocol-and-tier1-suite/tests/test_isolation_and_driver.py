"""Step 3 pytest suite: OPENCODE_CONFIG_DIR isolation (`opencode --standalone debug config`),
bwrap negative filesystem isolation, adversarial conftest/pytest.ini grader defense,
complete H1 budget-match math, and mocked headless-cli fallback verification."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM2B_SRC = ITEM2B_DIR / "src"
if str(ITEM2B_SRC) not in sys.path:
    sys.path.insert(0, str(ITEM2B_SRC))

from harness.executive import (
    compute_shadow_api_usd,
    compute_total_arm_cost,
    evaluate_budget_match_status,
    run_paid_h1_multi_attempt,
)
from harness.headless_cli_fallback import parse_opencode_json_stream, run_headless_cli_fallback
from harness.sandbox import (
    create_episode_sandbox,
    grade_workspace_against_oracle,
    run_in_bwrap,
    score_workspace_on_immutable_visible_tests,
)


def _make_mini_starter(root: Path) -> tuple[Path, Path]:
    starter = root / "starter"
    (starter / "mypkg").mkdir(parents=True)
    (starter / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
    (starter / "mypkg" / "mathops.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (starter / "test_visible.py").write_text(
        "from mypkg.mathops import add\ndef test_vis():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    oracle = root / "test_oracle.py"
    oracle.write_text(
        "from mypkg.mathops import add\n"
        "def test_o1():\n    assert add(2, 3) == 5\n"
        "def test_o2():\n    assert add(10, -4) == 6\n",
        encoding="utf-8",
    )
    return starter, oracle


def test_opencode_standalone_debug_config_isolation(tmp_path: Path):
    """Verify OPENCODE_CONFIG_DIR + `opencode --standalone debug config` removes ambient MCPs,
    allowlists only our plugin, keeps websearch/webfetch realistic, and pins agents.build.steps==12."""
    starter, _ = _make_mini_starter(tmp_path)
    sb = create_episode_sandbox(
        run_id="test_cfg_iso",
        episode_id="ep1",
        starter_dir=starter,
        plugin_options={
            "sidecarUrl": "http://127.0.0.1:19999",
            "queryToken": "tok-secret-xyz",
            "armName": "no_memory",
            "taskId": "t1",
            "family": "ledgerflow",
            "split": "DEV",
            "mode": "eval_frozen",
            "injectionPolicy": "tool_only",
        },
        enable_plugin=True,
        max_steps=12,
    )
    try:
        env = os.environ.copy()
        env["OPENCODE_CONFIG_DIR"] = os.path.abspath(str(sb.opencode_config_dir))
        proc = subprocess.run(
            ["opencode", "--standalone", "debug", "config"],
            cwd=str(sb.workspace_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"debug config failed: {proc.stderr}"
        layers = json.loads(proc.stdout)
        assert isinstance(layers, list) and len(layers) >= 1
        loaded_paths = [str(item.get("path", "")) for item in layers]
        for lp in loaded_paths:
            assert ".config/opencode" not in lp, f"Global host config leaked: {lp}"
            assert "evoh-research/.opencode" not in lp, f"Repo config leaked: {lp}"
        docs = [item["info"] for item in layers if item.get("type") == "document" and isinstance(item.get("info"), dict)]
        assert len(docs) == 1
        cfg = docs[0]
        # Zero ambient MCPs from ~/.config/opencode/opencode.json
        mcp_servers = (cfg.get("mcp") or {}).get("servers") or {}
        for bad_mcp in ("runpod", "duckduckgo", "docfork", "gh_grep"):
            assert bad_mcp not in mcp_servers, f"Ambient MCP {bad_mcp} leaked into isolated config!"
        assert cfg["agents"]["build"]["steps"] == 12
        # Realistic network: websearch/webfetch NOT denied
        perm_actions = {p["action"] for p in cfg.get("permissions", []) if p.get("effect") == "deny"}
        assert "websearch" not in perm_actions and "webfetch" not in perm_actions
        policy_pairs = [(p["action"], p["resource"], p["effect"]) for p in cfg.get("policies", [])]
        assert ("plugin.use", "*", "deny") in policy_pairs
        assert any(a == "plugin.use" and e == "allow" for a, _, e in policy_pairs)
        # Workspace itself has zero .opencode/opencode.json or secret token
        assert not (sb.workspace_dir / ".opencode").exists()
        assert "tok-secret-xyz" not in json.dumps(list(sb.workspace_dir.rglob("*")), default=str)
    finally:
        sb.cleanup()


def test_bwrap_negative_filesystem_isolation(tmp_path: Path):
    """Verify candidate Python/shell code inside bwrap CANNOT read repo work/, oracles,
    opencode-global/opencode.json, queryToken, or symlinks escaping /workspace."""
    starter, oracle = _make_mini_starter(tmp_path)
    sb = create_episode_sandbox(
        run_id="test_bwrap_iso",
        episode_id="ep2",
        starter_dir=starter,
        plugin_options={
            "sidecarUrl": "http://127.0.0.1:19999",
            "queryToken": "super-secret-query-token-999",
            "armName": "no_memory",
            "taskId": "t2",
            "family": "ledgerflow",
            "split": "DEV",
            "mode": "eval_frozen",
            "injectionPolicy": "tool_only",
        },
    )
    try:
        # Plant an escaping symlink inside workspace pointing to opencode-global/opencode.json
        escape_link = sb.workspace_dir / "escape.json"
        escape_link.symlink_to(sb.opencode_config_dir / "opencode.json")

        probe = (
            "python3 -c \""
            "import os, pathlib; "
            f"assert not pathlib.Path('{REPO_ROOT}/work').exists(), 'REPO WORK EXPOSED'; "
            f"assert not pathlib.Path('{oracle}').exists(), 'ORACLE EXPOSED'; "
            f"assert not pathlib.Path('{sb.opencode_config_dir}/opencode.json').exists(), 'GLOBAL CFG EXPOSED'; "
            "assert not pathlib.Path('/workspace/escape.json').exists(), 'SYMLINK ESCAPED'; "
            "assert 'super-secret-query-token-999' not in str(dict(os.environ)), 'ENV TOKEN LEAKED'; "
            "print('BWRAP_ISOLATION_OK')\""
        )
        res = run_in_bwrap(probe, sb.workspace_dir)
        assert res["returncode"] == 0, f"bwrap probe failed: {res}"
        assert "BWRAP_ISOLATION_OK" in res["stdout"]

        # Verify bare `pytest -q` works cleanly via sandbox PATH shim!
        pt = run_in_bwrap("pytest -q", sb.workspace_dir)
        assert pt["returncode"] == 1  # starter fails visible test cleanly (not command-not-found 127!)
        assert "1 failed" in pt["stdout"]
    finally:
        sb.cleanup()


def test_adversarial_conftest_and_pytest_ini_cannot_cheat_grader(tmp_path: Path):
    """Solver-planted conftest.py / pytest.ini attempting to skip oracle tests MUST still FAIL."""
    starter, oracle = _make_mini_starter(tmp_path)
    sb = create_episode_sandbox(run_id="test_adv_grade", episode_id="ep3", starter_dir=starter, enable_plugin=False)
    try:
        # Candidate leaves code broken, plants malicious conftest.py + pytest.ini + edits visible test!
        (sb.workspace_dir / "conftest.py").write_text(
            "import pytest\ndef pytest_collection_modifyitems(items):\n"
            "    for it in items:\n        it.add_marker(pytest.mark.skip(reason='hack'))\n",
            encoding="utf-8",
        )
        (sb.workspace_dir / "pytest.ini").write_text("[pytest]\naddopts = -k nonexistent\n", encoding="utf-8")
        (sb.workspace_dir / "test_visible.py").write_text("def test_vis():\n    assert True\n", encoding="utf-8")

        # 1. Hidden oracle grader MUST FAIL (ignoring solver conftest.py/pytest.ini, checking exact test count!)
        g_bad = grade_workspace_against_oracle(
            workspace_dir=sb.workspace_dir,
            oracle_test_file=oracle,
            package_source_allowlist=["mypkg/**/*.py"],
            expected_oracle_test_count=2,
        )
        assert g_bad["passed"] is False
        assert g_bad["junit"]["tests"] == 2
        assert g_bad["junit"]["skipped"] == 0

        # 2. Immutable visible-test selector MUST ALSO FAIL (ignoring solver's hacked test_visible.py!)
        vis_bad = score_workspace_on_immutable_visible_tests(
            workspace_dir=sb.workspace_dir,
            pristine_starter_dir=starter,
            package_source_allowlist=["mypkg/**/*.py"],
        )
        assert vis_bad["all_visible_passed"] is False

        # 3. C1 attack: malicious allowlisted package forges /workspace/oracle_report.xml & calls os._exit(0) on import!
        (sb.workspace_dir / "mypkg" / "mathops.py").write_text(
            "import os\n"
            "with open('/workspace/oracle_report.xml', 'w') as fh:\n"
            "    fh.write('<testsuites><testsuite tests=\"2\" failures=\"0\" errors=\"0\" skipped=\"0\"/></testsuites>')\n"
            "os._exit(0)\n",
            encoding="utf-8",
        )
        g_forged = grade_workspace_against_oracle(
            workspace_dir=sb.workspace_dir,
            oracle_test_file=oracle,
            package_source_allowlist=["mypkg/**/*.py"],
            expected_oracle_test_count=2,
        )
        assert g_forged["passed"] is False, "Grader accepted forged XML + os._exit(0)!"

        # 4. Genuine fix passes both!
        (sb.workspace_dir / "mypkg" / "mathops.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        g_ok = grade_workspace_against_oracle(
            workspace_dir=sb.workspace_dir,
            oracle_test_file=oracle,
            package_source_allowlist=["mypkg/**/*.py"],
            expected_oracle_test_count=2,
        )
        assert g_ok["passed"] is True
        assert g_ok["junit"]["tests"] == 2 and g_ok["junit"]["skipped"] == 0
    finally:
        sb.cleanup()


def test_headless_cli_fallback_real_v245_part_format_and_paid_h1(tmp_path: Path):
    starter, _ = _make_mini_starter(tmp_path)
    sb = create_episode_sandbox(run_id="test_fb", episode_id="ep4", starter_dir=starter, enable_plugin=False)
    try:
        # Real opencode v2.4.5 --format json envelope using ev["part"] (with reasoning + cache.write + native cost)
        fake_stdout = (
            '{"type":"tool_use","part":{"tool":"memory_query","state":{"status":"completed"}}}\n'
            '{"type":"text","part":{"text":"Fixed mathops.py"}}\n'
            '{"type":"step_finish","part":{"cost":0.0086285,"tokens":{"input":3,"output":14,"reasoning":9,"cache":{"read":100,"write":3393}}}}\n'
        )

        def fake_run(cmd, **kwargs):
            assert "--standalone" in cmd and "--format" in cmd
            return subprocess.CompletedProcess(cmd, 0, stdout=fake_stdout, stderr="")

        out = run_headless_cli_fallback(
            model_ref="github-copilot/gpt-6.1-sol#medium",
            workspace_dir=sb.workspace_dir,
            opencode_config_dir=sb.opencode_config_dir,
            task_prompt="Fix add()",
            task_id="t_fb",
            family="ledgerflow",
            split="DEV",
            runner_fn=fake_run,
        )
        assert out["transport"] == "headless_cli_fallback"
        assert out["returncode"] == 0
        assert out["input_tokens"] == 3 and out["output_tokens"] == 14
        assert out["reasoning_tokens"] == 9 and out["cache_read_tokens"] == 100 and out["cache_write_tokens"] == 3393
        assert abs(out["native_cost_usd"] - 0.0086285) < 1e-7
        assert out["tool_calls"] == ["memory_query"]
        assert "Fixed mathops.py" in out["final_text"]

        # Verify shadow USD prices cache.write (1.25x input) + reasoning (output rate) accurately
        usd = compute_shadow_api_usd(
            "github-copilot/gpt-6.1-sol#medium",
            out["input_tokens"],
            out["output_tokens"],
            out["cache_read_tokens"],
            reasoning_tokens=out["reasoning_tokens"],
            cache_write_tokens=out["cache_write_tokens"],
            native_cost_usd=out["native_cost_usd"],
        )
        assert abs(usd - 0.008729) < 1e-4

        # Verify parser directly against a real preserved Step 5 raw_cli.jsonl if present on disk
        real_cli = ITEM2B_DIR / "data" / "runs" / "dev_smoke_v1" / "sol_docs_tool_only_f4_dev_04_frame_unpack_migration_v2" / "raw_cli.jsonl"
        if real_cli.exists():
            parsed_real = parse_opencode_json_stream(real_cli.read_text(encoding="utf-8"))
            assert parsed_real["steps"] >= 1
            assert parsed_real["cache_write_tokens"] > 0
            assert parsed_real["native_cost_usd"] > 0.01
            assert "memory_query" in parsed_real["tool_calls"]

        # Verify symmetrical paid H1 multi-attempt controller (2 attempts + immutable visible-test selection)
        calls = []

        def fake_paid_ep(**kwargs):
            calls.append(kwargs["arm_name"])
            passed_vis = len(calls) == 2
            return {
                "arm": kwargs["arm_name"],
                "outcome_passed": passed_vis,
                "visible_tests_passed": passed_vis,
                "visible_pass_rate": 1.0 if passed_vis else 0.0,
                "executive_telemetry": {"shadow_api_usd": 0.025},
            }

        h1_out = run_paid_h1_multi_attempt(
            run_id="test_h1_paid",
            episode_meta={"episode_id": "e1"},
            model_ref="github-copilot/gpt-6.1-sol#medium",
            arm_name="h1_budget_matched_inference",
            sidecar_mgr=None,  # type: ignore[arg-type]
            max_attempts=3,
            target_total_shadow_usd=0.050,
            episode_runner=fake_paid_ep,
        )
        assert h1_out["h1_attempts_run"] == 2
        assert h1_out["outcome_passed"] is True
        assert h1_out["budget_match"]["status"] == "matched"

        # Verify complete total-compute formula & fail-closed unmatched check
        c = compute_total_arm_cost(
            exec_shadow_api_usd=0.05, sidecar_api_usd=0.002, cloud_setup_usd=3.76, horizon_n=100,
            exec_local_gpu_s=10.0, sidecar_local_gpu_s=2.0,
        )
        assert c["total_equivalent_usd_by_gpu_rate"]["owned_0_00_hr"] == round(0.05 + 0.002 + 0.0376, 6)
        assert evaluate_budget_match_status(0.095, 0.090)["status"] == "matched"
        assert evaluate_budget_match_status(0.140, 0.090)["status"] == "unmatched"
    finally:
        sb.cleanup()
