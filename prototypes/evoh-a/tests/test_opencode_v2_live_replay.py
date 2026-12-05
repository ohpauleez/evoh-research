"""Stage 0A live OpenCode v2.4.4 qualification smoke with ZERO provider spend (§12.1–12.2, §13).

Launches a real private `opencode v2.4.4 serve` process with:
- isolated temporary XDG state (never touching host `~/.local/share/opencode`);
- pinned local `prototypes/evoh-a/plugin` loaded (`evoh-gateway`);
- custom offline OpenAI-compatible provider pointed at `http://127.0.0.1:1/v1` (physically
  incapable of reaching any external provider!);
- verifies `/api/info`, `/api/plugin`, `POST /api/rpc/evoh/health`, `setMode("replay")`,
  `registerReplay`, and `generate_exact` (`registerPayload` + `generate` hook + `http.request`
  `event.response` short-circuit + `http.response` capture) end-to-end with ZERO provider calls!
"""
from __future__ import annotations

from pathlib import Path
import time
import pytest

from core.config import ModelRef
from core.gateway import (
    DEFAULT_OPENCODE_BIN,
    DEFAULT_PLUGIN_DIR,
    OpenCodeGatewayService,
    make_openai_chat_replay_body,
    make_openai_sse_replay_body,
)
from core.ledger import BudgetLedger, ObservableUnits
from core.verifiers import verify_p4_budget_safety


def _offline_mock_provider() -> dict:
    return {
        "evoh-replay": {
            "name": "EvoH Offline Replay Provider",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {
                "baseURL": "http://127.0.0.1:1/v1",
                "apiKey": "evoh-offline-dummy-key",
            },
            "models": {
                "mock-model": {
                    "modelID": "mock-model",
                    "name": "EvoH Mock Model",
                    "limit": {"context": 32768, "output": 4096},
                }
            },
        }
    }


@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary not installed")
def test_live_opencode_v244_plugin_rpc_exact_generate_and_zero_spend_replay(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    state = tmp_path / "state"
    model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=10_000, wall_seconds=60.0, peak_memory_mb=4096))

    service = OpenCodeGatewayService(
        workspace_dir=ws,
        state_root=state,
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        suppress_titles=True,
        custom_providers=_offline_mock_provider(),
    )

    with service as client:
        client.ledger = ledger
        info = client.info()
        assert "2.4.4" in str(info)

        # Wait for async location/plugin activation, then verify pinned evoh-gateway plugin + RPC
        deadline = time.monotonic() + 20.0
        health = None
        last_err = None
        while time.monotonic() < deadline:
            try:
                health = client.plugin_health()
                break
            except Exception as exc:
                last_err = exc
                time.sleep(0.25)
        assert health is not None, f"evoh RPC did not become ready: {last_err}"
        assert health["pluginId"] == "evoh-gateway"
        assert health["mode"] == "replay"
        assert health["suppressTitles"] is True

        # Register an HTTP replay rule (SSE stream matching OpenAI-compatible streaming)
        replayed_text = "EVOH_REPLAY_OK_ZERO_PROVIDER_CALLS"
        sse_body = make_openai_sse_replay_body(replayed_text, model="mock-model", prompt_tokens=19, completion_tokens=7)
        client.register_replay(
            rule_id="rule-gen-1",
            kind="generate",
            body_contains="EXACT_SYSTEM_MARKER_987",
            status=200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            body=sse_body,
            uses=1,
        )

        # Fallback non-streaming rule in case OpenCode issues non-stream generate
        json_body = make_openai_chat_replay_body(replayed_text, model="mock-model", prompt_tokens=19, completion_tokens=7)
        client.register_replay(
            rule_id="rule-gen-fallback",
            kind="generate",
            status=200,
            headers={"content-type": "application/json"},
            body=json_body,
            uses=2,
        )

        # Execute exact-input `session.generate` through real OpenCode v2.4.4 -> ZERO external network!
        res = client.generate_exact(
            role="selector",
            model=model,
            system=["You are an exact-input verifier. EXACT_SYSTEM_MARKER_987"],
            messages=[{"role": "user", "text": "EXACT_USER_MESSAGE_456"}],
            options={"temperature": 0},
            task_id="SMOKE-0A",
            purpose="stage0a-exact-replay",
            replayed=True,
        )
        assert replayed_text in res.text
        assert res.replayed is True

        # Verify plugin captured both request (proving exact-input substitution!) and response with replayed=True
        caps = client.get_captures(session_id=res.session_id)
        req_caps = [c for c in caps["captures"] if c["kind"] == "http.request"]
        res_caps = [c for c in caps["captures"] if c["kind"] == "http.response"]
        assert len(req_caps) >= 1
        assert req_caps[0]["replayed"] is True
        assert "EXACT_SYSTEM_MARKER_987" in req_caps[0]["bodyText"]
        assert "EXACT_USER_MESSAGE_456" in req_caps[0]["bodyText"]
        assert req_caps[0]["scaffoldingSha256"]
        assert len(res_caps) >= 1

        # Verify zero live spend recorded in ledger
        assert ledger.committed().requests == 0
        assert ledger.summary()["replayed_reservations"] == 1
        assert verify_p4_budget_safety(ledger).passed


@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary not installed")
def test_live_opencode_v244_episode_projection_and_p6_reversibility(tmp_path: Path) -> None:
    """Qualify `opencode run --server` CLI JSONL -> stable-event-ID projection, title suppression, and P6."""
    from core.gateway import run_episode
    from core.substrate_v2 import Install, apply_install_to_workspace, strip_install_from_workspace
    from core.verifiers import verify_p6_reversibility

    ws = tmp_path / "workspace"
    ws.mkdir()
    state = tmp_path / "state"
    model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
    ledger = BudgetLedger(ObservableUnits(requests=20, max_output_tokens=100_000, wall_seconds=120.0, peak_memory_mb=4096))

    service = OpenCodeGatewayService(
        workspace_dir=ws,
        state_root=state,
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        suppress_titles=True,
        custom_providers=_offline_mock_provider(),
    )

    with service as client:
        client.ledger = ledger
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                client.plugin_health()
                break
            except Exception:
                time.sleep(0.25)

        sse_body = make_openai_sse_replay_body(
            "STAGE0A_EPISODE_REPLAY_COMPLETE", model="mock-model", prompt_tokens=25, completion_tokens=9
        )
        client.register_replay(
            rule_id="rule-primary-reusable",
            kind="primary",
            status=200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            body=sse_body,
            uses=4,
        )

        # 1. Baseline H0 episode (no AGENTS.md injected)
        ep_stock = run_episode(
            service=service,
            client=client,
            run_id="ep-stock",
            message="Say hello for P6 baseline.",
            output_dir=tmp_path / "out_stock",
            model=model,
            agent="build",
            timeout_s=30.0,
            ledger=ledger,
            task_id="SMOKE-P6",
            replayed=True,
        )
        assert ep_stock.exit_code == 0
        assert ep_stock.stop_reason == "completed"
        assert ep_stock.projection is not None
        assert len(ep_stock.projection.events) >= 1
        assert any("STAGE0A_EPISODE_REPLAY_COMPLETE" in str(e.payload) for e in ep_stock.projection.events)

        stock_caps = client.get_captures(session_id=ep_stock.session_id)["captures"]
        stock_reqs = [c for c in stock_caps if c["kind"] == "http.request"]
        assert len(stock_reqs) >= 1
        # Title suppression verified: zero `title` HTTP requests dispatched!
        assert all(c["requestKind"] != "title" for c in stock_reqs)
        stock_scaff = stock_reqs[0]["scaffoldingSha256"]

        # 2. Apply a non-empty C1 harness, then strip it completely -> scaffolding MUST match stock (P6)!
        written = apply_install_to_workspace(
            Install(staging_dir=tmp_path, fingerprint="fp-tmp", tree={"systemprompt.md": "TEMPORARY RULE\n"}),
            ws,
        )
        assert (ws / "AGENTS.md").is_file()
        strip_install_from_workspace(ws, written)
        assert not (ws / "AGENTS.md").exists()

        ep_stripped = run_episode(
            service=service,
            client=client,
            run_id="ep-stripped",
            message="Say hello for P6 stripped check.",
            output_dir=tmp_path / "out_stripped",
            model=model,
            agent="build",
            timeout_s=30.0,
            ledger=ledger,
            task_id="SMOKE-P6",
            replayed=True,
        )
        assert ep_stripped.exit_code == 0
        stripped_caps = client.get_captures(session_id=ep_stripped.session_id)["captures"]
        stripped_reqs = [c for c in stripped_caps if c["kind"] == "http.request"]
        assert len(stripped_reqs) >= 1
        assert verify_p6_reversibility(
            stock_scaffolding_sha256=stock_scaff,
            observe_or_stripped_scaffolding_sha256=stripped_reqs[0]["scaffoldingSha256"],
        ).passed
        assert ledger.committed().requests == 0



@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary not installed")
def test_live_opencode_v244_cli_episode_replay_projection_and_p6_scaffolding(tmp_path: Path) -> None:
    """Verify `opencode run --server --format json`, stable-ID projection, title suppression, and P6."""
    from core.gateway import run_episode
    from core.verifiers import verify_p6_reversibility

    ws = tmp_path / "workspace"
    state = tmp_path / "state"
    model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=10_000, wall_seconds=60.0, peak_memory_mb=4096))

    service = OpenCodeGatewayService(
        workspace_dir=ws,
        state_root=state,
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        suppress_titles=True,
        custom_providers=_offline_mock_provider(),
    )

    with service as client:
        client.ledger = ledger
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                client.plugin_health()
                break
            except Exception:
                time.sleep(0.2)

        sse_reply = make_openai_sse_replay_body(
            "Verified JsonWriter zero handling with zero provider calls.",
            model="mock-model",
            prompt_tokens=42,
            completion_tokens=11,
        )
        client.register_replay(
            rule_id="rule-primary-ep",
            kind="primary",
            status=200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            body=sse_reply,
            uses=2,
        )

        ep1 = run_episode(
            service=service,
            client=client,
            run_id="smoke-ep-1",
            message="Say hello and exit.",
            output_dir=tmp_path / "ep1",
            model=model,
            agent="build",
            timeout_s=30.0,
            ledger=ledger,
            task_id="SMOKE-EP",
            replayed=True,
        )
        ep2 = run_episode(
            service=service,
            client=client,
            run_id="smoke-ep-2",
            message="Say hello and exit.",
            output_dir=tmp_path / "ep2",
            model=model,
            agent="build",
            timeout_s=30.0,
            ledger=ledger,
            task_id="SMOKE-EP",
            replayed=True,
        )

        assert ep1.exit_code == 0 and ep1.stop_reason == "completed"
        assert ep1.projection is not None
        assert len(ep1.projection.events) >= 1
        assert any(
            "Verified JsonWriter zero handling" in str(ev.payload.get("text", ""))
            for ev in ep1.projection.events
        )

        # Verify title hook suppressed auxiliary title HTTP calls (§12.3, §13)
        caps = client.get_captures()
        req_caps = [c for c in caps["captures"] if c["kind"] == "http.request"]
        assert all(c["requestKind"] != "title" for c in req_caps)

        # Verify deterministic scaffolding hash across identical stock H0 runs (P6)
        ep1_reqs = [c for c in req_caps if c["sessionID"] == ep1.session_id]
        ep2_reqs = [c for c in req_caps if c["sessionID"] == ep2.session_id]
        assert ep1_reqs and ep2_reqs
        assert verify_p6_reversibility(
            stock_scaffolding_sha256=ep1_reqs[0]["scaffoldingSha256"],
            observe_or_stripped_scaffolding_sha256=ep2_reqs[0]["scaffoldingSha256"],
        ).passed
        assert ledger.committed().requests == 0
