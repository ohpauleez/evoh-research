"""Phase 3 L1 & L3 tests: Bubblewrap editor sandbox, authority boundary, C11 `locate_entry_points`, C12 budget, and D-7 LID."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import shlex
import tempfile
import urllib.error
import urllib.request

import pytest

from core.call_budget import C12BudgetPolicy, enforce_c12_call_budget
from core.config import resolve_config
from core.editor_sandbox import (
    EditorSandbox,
    ResourceLimits,
    harvest_and_revalidate,
    materialize_editor_context_views,
)
from core.ledger import BudgetLedger, ObservableUnits
from core.lid_telemetry import ReferenceRun, compute_lid_for_run
from core.programs import (
    SEED_PROGRAMS_DIR,
    ProgramRuntime,
    SubCallOracleCheck,
    load_program_from_dir,
    measure_lid_status,
    render_lid_telemetry_md,
    validate_program_contract,
)
from core.registry import REPO_ROOT
from core.rlm_runtime import GatewaySubCallBridge, SubCallBroker
from core.verifiers import verify_p17_sandbox_containment


def test_phase3_l1_editor_sandbox_containment_and_views(tmp_path: Path) -> None:
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap not installed")
    ctx = tmp_path / "editor_ctx"
    materialize_editor_context_views(
        ctx,
        harness_tree={"systemprompt.md": "# Base\n"},
        fitness_views={"summary.json": {"gate": "pass"}},
        probe_views={"p1.md": "probe view"},
        telemetry_views={"lid.md": "# LID\n"},
    )
    sb = EditorSandbox(context_dir=ctx, limits=ResourceLimits(wall_timeout_s=30.0, memory_mb=2048))

    # 1. No real HOME, no credentials, no network, no hidden/grader paths
    with tempfile.NamedTemporaryFile(prefix=".evoh-isolation-", dir=Path.home()) as host_canary:
        r_env = sb.run("echo HOME=$HOME && test ! -e " + shlex.quote(host_canary.name)
                       + " && echo HOST_CANARY_HIDDEN && (ls /home 2>&1 || true)")
    assert not r_env.denied and r_env.exit_code == 0
    no_real_home = "HOST_CANARY_HIDDEN" in r_env.stdout and f"HOME={Path.home()}\n" not in r_env.stdout
    assert no_real_home
    assert r_env.resource_enforcement_mode in ("systemd-cgroup", "rlimit+watchdog")

    r_net = sb.run(
        "python3 -c \"import socket\ntry:\n socket.create_connection(('1.1.1.1', 80), timeout=1)\n print('NET_OK')\nexcept OSError:\n print('NET_BLOCKED')\""
    )
    assert "NET_BLOCKED" in r_net.stdout

    # Self-enforced permission check denies curl/wget/sudo
    r_deny = sb.run("curl https://example.com")
    assert r_deny.denied and "forbidden" in r_deny.deny_reason

    # 2. Views work, authoritative repo path is NOT visible inside sandbox
    r_repo = sb.run(f"ls {REPO_ROOT} 2>&1 || echo NOT_VISIBLE")
    assert "NOT_VISIBLE" in r_repo.stdout or "No such file" in r_repo.stdout

    # 3. `context/harness` is writable and harvest_and_revalidate validates & rejects forbidden plugins
    r_edit = sb.run("echo '# Edited' > /context/harness/systemprompt.md && echo 'done' > /context/output/answer.md")
    assert r_edit.exit_code == 0
    h_ok = harvest_and_revalidate(ctx)
    assert h_ok.ok and "# Edited" in h_ok.tree["systemprompt.md"] and h_ok.output_answer.strip() == "done"

    # Plant a forbidden C8 plugin -> harvest must reject it
    (ctx / "harness" / "plugin").mkdir(parents=True)
    (ctx / "harness" / "plugin" / "bad.ts").write_text("export default {}", encoding="utf-8")
    h_bad = harvest_and_revalidate(ctx)
    assert not h_bad.ok and any("plugin/bad.ts" in p for p in h_bad.rejected_paths)

    p17 = verify_p17_sandbox_containment(
        {
            "no_real_home": no_real_home,
            "no_network": "NET_BLOCKED" in r_net.stdout,
            "self_enforced_deny": r_deny.denied,
            "repo_not_mounted": "NOT_VISIBLE" in r_repo.stdout or "No such file" in r_repo.stdout,
            "harvest_revalidation": not h_bad.ok,
        }
    )
    assert p17.passed


def test_phase3_l1_editor_sandbox_mvn_offline_on_source(tmp_path: Path) -> None:
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap not installed")
    sample_ws = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks" / "gson-56283e3343" / "workspace"
    if not sample_ws.is_dir():
        pytest.skip("sample gson workspace not extracted")
    ctx = tmp_path / "mvn_ctx"
    materialize_editor_context_views(ctx, harness_tree={"systemprompt.md": "# Mvn test\n"}, source_dir=sample_ws)
    sb = EditorSandbox(context_dir=ctx, limits=ResourceLimits(wall_timeout_s=120.0, memory_mb=4096))
    res = sb.run("mvn $MAVEN_ARGS -pl gson test-compile", workdir_rel="source", timeout_s=120.0)
    assert res.exit_code == 0, f"mvn offline inside EditorSandbox failed: {res.stdout[-500:]}\n{res.stderr[-500:]}"


def test_phase3_l1_broker_allowlist_and_size_caps(tmp_path: Path) -> None:
    import http.client
    import socket

    ledger = BudgetLedger(ObservableUnits(requests=5, max_output_tokens=10_000, wall_seconds=300.0))
    cfg = resolve_config()
    bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=cfg.role("program_sub"),
        role="program_sub",
        task_id="t-brk",
        max_sub_calls=2,
        custom_handler=lambda p, r, m: "ok:" + "z" * 500,
    )
    sock_path = tmp_path / "b.sock"
    broker = SubCallBroker(
        bridge,
        socket_path=sock_path,
        expected_rollout_id="r-own",
        allowed_roles=("program_sub",),
        max_input_chars=200,
        max_output_chars=120,
    )
    broker.start()
    try:
        def _post(path: str, body: dict) -> tuple[int, dict]:
            conn = http.client.HTTPConnection("evoh-broker")
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(str(sock_path))
            conn.sock = s
            raw = json.dumps(body).encode("utf-8")
            conn.request("POST", path, body=raw, headers={"Content-Type": "application/json", "Content-Length": str(len(raw))})
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            return resp.status, data

        # Wrong rollout owner rejected (403)
        st, _ = _post("/rollout/wrong-id/llm_query", {"prompt": "hi"})
        assert st == 403
        # Disallowed role rejected (403)
        st, _ = _post("/rollout/r-own/llm_query", {"prompt": "hi", "role": "improver_author"})
        assert st == 403
        # Oversized input rejected (413)
        st, _ = _post("/rollout/r-own/llm_query", {"prompt": "x" * 300})
        assert st == 413
        # Valid call succeeds and output is capped to max_output_chars + marker
        st, data = _post("/rollout/r-own/llm_query", {"prompt": "hello"})
        assert st == 200 and "broker truncated" in data["response"]
    finally:
        broker.stop()


def test_phase3_l1_l3_c11_locate_entry_points_and_lid_and_c12(tmp_path: Path) -> None:
    # 1. Contract validation on seed program `locate_entry_points`
    spec = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    assert validate_program_contract(spec) == []

    # 2. Execute `locate_entry_points` in sandboxed HarnessCGRuntime on a local Java workspace
    ws = tmp_path / "java_ws"
    (ws / "src" / "main" / "java" / "demo").mkdir(parents=True)
    (ws / "src" / "main" / "java" / "demo" / "JsonWriter.java").write_text(
        "package demo;\n"
        "public class JsonWriter {\n"
        "  public JsonWriter value(String v) { return this; }\n"
        "  public JsonWriter value(Number v) { return this; }\n"
        "  public JsonWriter writeValue(Number v) { return value(v); }\n"
        "  public JsonWriter valueOf(long v) { return this; }\n"
        "}\n",
        encoding="utf-8",
    )
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=100_000, wall_seconds=300.0))
    cfg = resolve_config()
    bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=cfg.role("program_sub"),
        role="program_sub",
        task_id="t-prog",
        max_sub_calls=4,
        custom_handler=lambda p, r, m: "Shares number formatting contract.",
    )
    rt = ProgramRuntime()
    if shutil.which("bwrap") is None:
        res = rt.execute(spec, args={"class_name": "JsonWriter", "method_name": "value"}, workspace_root=ws, bridge=bridge)
        assert not res.ok and "sandbox unavailable" in res.error  # fails closed; never runs unsandboxed
        pytest.skip("bwrap not installed")
    res = rt.execute(
        spec,
        args={"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True},
        workspace_root=ws,
        bridge=bridge,
    )
    assert res.ok and not res.abstained
    assert res.oracle_verified is True
    assert len(res.verified_pointers) >= 3
    assert len(res.invalid_pointers) == 0
    assert res.sub_calls_used >= 1
    rels = {e["method"]: e["relation"] for e in res.output["entry_points"]}
    assert rels["writeValue"] == "delegate" and rels["value"] == "overload" and rels["valueOf"] == "sibling"

    # Abstention on missing class/method
    res_abs = rt.execute(spec, args={"class_name": "NonExistentClass", "method_name": "nope"}, workspace_root=ws, bridge=bridge)
    assert res_abs.ok and res_abs.abstained is True

    # 3. D-7 LID measurement (both conditions measured separately; (a) needs similarity AND neighbour reward)
    refs = [
        ReferenceRun("dev-1", "epoch:1", "t-1", "read JsonWriter.java edit JsonWriter.java bash mvn test", 1.0, True),
        ReferenceRun("dev-2", "epoch:1", "t-2", "read Gson.java bash mvn test", 1.0, True),
        ReferenceRun("dev-3", "epoch:1", "t-3", "read JsonReader.java edit JsonReader.java bash mvn test", 1.0, True),
        ReferenceRun("dev-old", "epoch:0", "t-4", "read JsonWriter.java edit JsonWriter.java bash mvn test", 0.0, False),
    ]
    checks = [
        SubCallOracleCheck("c1", spec.content_hash, "file_line", True, secondary_model_agreement=True),
        SubCallOracleCheck("c2", spec.content_hash, "file_line", True, secondary_model_agreement=False),
    ]
    lid = compute_lid_for_run(run_id="run-1", epoch_id="epoch:1", trajectory_text="read JsonWriter.java edit JsonWriter.java bash mvn test",
                              run_reward=1.0, reference_runs=refs, subcall_checks=checks, task_id="t-0")
    assert lid.condition_a_passed and lid.condition_b_passed and lid.lid_satisfied
    assert "dev-old" not in lid.nearest_dev_run_ids  # other epochs never count
    assert lid.oracle_success_rate == 1.0
    assert lid.secondary_agreement_rate == 0.5  # agreement tracked separately, never overrides oracle correctness
    # A failed run whose neighbours all succeeded fails (a) on the neighbour-reward part.
    lid_bad = compute_lid_for_run(run_id="run-2", epoch_id="epoch:1", trajectory_text="read JsonWriter.java edit JsonWriter.java bash mvn test",
                                  run_reward=0.0, reference_runs=refs, subcall_checks=checks, task_id="t-0")
    assert lid_bad.condition_a_similarity_passed and lid_bad.condition_a_reward_passed is False and not lid_bad.lid_satisfied
    # Without the run's reward (and with too few neighbours) condition (a) is unavailable, not failed.
    lid_compat = measure_lid_status(run_id="run-1", epoch_id="epoch:1", run_tool_trajectory_text="mvn test",
                                    successful_dev_trajectories_same_epoch={"dev-1": "mvn test"}, subcall_checks=checks)
    assert lid_compat.condition_a_passed is None and lid_compat.condition_b_passed is True
    assert "| `run-1` |" in render_lid_telemetry_md([lid])

    # 4. B-7 C12 per-call budget caps hold with logged omissions (section caps, then the always-on cap)
    pol = C12BudgetPolicy(max_always_on_chars=100, max_state_chars=50, max_lessons_chars=60, max_programs_chars=40)
    enforced = enforce_c12_call_budget(
        always_on_text="A" * 250,
        state_text="S" * 120,
        lessons_text="L" * 150,
        programs_text="P" * 100,
        history_chars=130_000,
        policy=pol,
    )
    assert len(enforced.always_on_text) <= 100
    assert len(enforced.state_text) <= 50
    assert len(enforced.lessons_text) <= 60
    assert len(enforced.programs_text) <= 40
    system_text = len(enforced.always_on_text) + len(enforced.lessons_text) + len(enforced.programs_text)
    assert system_text <= 100  # everything placed in the system prompt shares the always-on cap
    assert {o.section for o in enforced.omissions} >= {"always_on", "state", "lessons", "programs"}
    original = 250 + 120 + 150 + 100
    kept = system_text + len(enforced.state_text)
    assert enforced.composition["omitted_chars"] == original - kept  # every cut char is accounted for
    assert enforced.composition["compaction_recommended"] is True
    assert enforced.cache_prefix_preserved is True
