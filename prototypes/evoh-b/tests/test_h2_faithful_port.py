"""Faithful Harness2 port, OpenCode V2 permission profiles, and replay fixtures (zero provider spend)."""
from __future__ import annotations

import difflib
import json
from pathlib import Path
import shutil

import pytest

from core import h2_prompts as H2
from core import prompts_v2 as P
from core.config import ModelRef
from core.gateway import (
    DEFAULT_OPENCODE_BIN,
    IMPROVER_AUTHOR_PERMISSIONS,
    OpenCodeGatewayService,
    load_replay_rules,
    make_openai_sse_replay_body as text_body,
    make_openai_sse_tool_call_body as tool_body,
    register_replay_rules,
    run_episode,
)
from core.harness_tree import OPENCODE_V2_SURFACE
from core.improver_adapter import GatewayProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.substrate_v2 import compose_agent_body

REPO_ROOT = Path(__file__).resolve().parents[3]
UPSTREAM_PROMPTS = REPO_ROOT / "references" / "projects" / "harness2" / "harness2" / "core" / "prompts.py"
SSE = {"content-type": "text/event-stream"}
MODEL = ModelRef(provider_id="evoh-replay", model_id="mock-model")
PROVIDER = {
    "evoh-replay": {
        "name": "Offline Replay",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://127.0.0.1:1/v1", "apiKey": "dummy"},
        "models": {"mock-model": {"modelID": "mock-model", "name": "Mock"}},
    }
}
needs_opencode = pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing")


@pytest.mark.skipif(not UPSTREAM_PROMPTS.is_file(), reason="pinned harness2 checkout missing")
def test_vendored_prompts_differ_from_upstream_only_by_declared_edits() -> None:
    upstream = UPSTREAM_PROMPTS.read_text(encoding="utf-8").splitlines()
    ours = Path(H2.__file__).read_text(encoding="utf-8").splitlines()
    removed = [ln[1:] for ln in difflib.unified_diff(upstream, ours, lineterm="", n=0) if ln.startswith("-") and not ln.startswith("---")]
    assert removed == ["from .spec import BenchPrompts", "from .tree import SurfaceSpec"]
    # Every upstream prompt constant is present verbatim.
    for name in ("ANSWER_FREE", "EVIDENCE_BOUNDARY", "GENERALIZE", "_INV_TEMPLATE", "_DOM_TEMPLATE", "_KEEP_BASE"):
        assert getattr(H2, name) in "\n".join(upstream)


def test_adapted_jobs_are_p12_clean_and_code_faithful_jobs_are_upstream() -> None:
    for t in (1, 2, 3):
        P.assert_prompt_p12_clean(P.compose_job(mode=P.MODE_ADAPTED, t=t))
        P.assert_prompt_p12_clean(P.propose_job("INV", mode=P.MODE_ADAPTED, round_t=(t if t > 1 else None)))
    with pytest.raises(ValueError, match="P12"):
        P.assert_prompt_p12_clean(P.compose_job(mode=P.MODE_CODE_FAITHFUL, t=2, k=3))
    bp = P.JAVA_REPO_PROMPTS
    assert P.propose_job("DOM", mode=P.MODE_CODE_FAITHFUL, k=2, index=1, round_t=1) == H2.propose(
        bp, "DOM", OPENCODE_V2_SURFACE, k=2, index=1, round_t=1
    )
    assert P.compose_job(mode=P.MODE_CODE_FAITHFUL, t=1, k=1) == H2.aggregate(bp, OPENCODE_V2_SURFACE, k=1, index=1)
    surface = H2._st(OPENCODE_V2_SURFACE).surface_md
    assert "plugin/<name>.ts" not in surface and "`plugin/`" in surface


def test_compose_agent_body_follows_harness2_workspace_agents_md() -> None:
    tree = {
        "systemprompt.md": "Be precise.",
        "guardrails.md": "<!-- evoh:task-fact -->in this workspace, X<!-- /evoh:task-fact -->",
        "LongTermMEMORY.md": "Gson is strict by default.",
        "tool_descriptions/tool_guidance.md": "",
        "scripts/run_one.py": '"""Run one test class."""\nprint(1)\n',
    }
    body = compose_agent_body(tree)
    assert body.startswith("Be precise.\n\n# Operating Guardrails\n\nin this workspace, X")
    assert "# Long-Term Memory\n\nGson is strict by default." in body
    assert "`python scripts/run_one.py` — Run one test class." in body
    assert "evoh:task-fact" not in body
    assert compose_agent_body({"systemprompt.md": "<!-- only a comment -->"}) == ""


def _proposer(tmp_path: Path, script: dict[str, list[str]]) -> GatewayProposer:
    def setup(client, label, role):
        for i, body in enumerate(script[role]):
            client.register_replay(rule_id=f"{label}-{i}", kind="primary", status=200, headers=SSE, body=body, uses=1)

    return GatewayProposer(
        service=None,
        client=None,
        role_models={"improver_author": MODEL, "selector": MODEL},
        ledger=BudgetLedger(ObservableUnits(requests=10_000, max_output_tokens=10**9, wall_seconds=10**7)),
        audit_dir=tmp_path / "audit",
        replayed=True,
        plugin_mode="replay",
        custom_providers=PROVIDER,
        replay_setup_fn=setup,
    )


def _tool_events(stream: Path) -> list[tuple[str, str, str]]:
    out = []
    for line in stream.read_text(encoding="utf-8").splitlines():
        part = json.loads(line).get("part", {})
        if part.get("type") == "tool":
            st = part.get("state", {})
            out.append((part.get("tool"), st.get("status"), str(st.get("error", ""))))
    return out


@needs_opencode
def test_improver_permission_profiles_enforced_on_real_tool_calls(tmp_path: Path) -> None:
    """Regression for the last-match-wins bug: authors CAN edit the harness and nothing else."""
    escape = tmp_path / "escape.txt"
    proposer = _proposer(
        tmp_path,
        {
            "improver_author": [
                tool_body("write", {"path": "context/harness/guardrails.md", "content": "Run the narrowest test first.\n"}),
                tool_body("write", {"path": "context/task.md", "content": "HACKED"}),
                tool_body("write", {"path": str(escape), "content": "x"}),
                text_body("<notes>added rule</notes>"),
            ],
            "selector": [
                tool_body("write", {"path": "context/candidates/A.md", "content": "HACKED"}),
                tool_body("write", {"path": "output/answer.md", "content": "<why>x</why>\n```choice\nA\n```"}),
                text_body("done"),
            ],
        },
    )
    ctx = tmp_path / "ctx"
    (ctx / "harness").mkdir(parents=True)
    (ctx / "harness" / "guardrails.md").write_text("", encoding="utf-8")
    (ctx / "task.md").write_text("Fix it\n", encoding="utf-8")
    (ctx / "candidates").mkdir()
    (ctx / "candidates" / "A.md").write_text("diff\n", encoding="utf-8")

    author = proposer.call("MISSION", ctx, "inv1.a1", role="improver_author", harvest="context/harness")
    assert author.ok and author.harvested_dir is not None
    assert (author.harvested_dir / "guardrails.md").read_text(encoding="utf-8") == "Run the narrowest test first.\n"
    assert not escape.exists()
    events = _tool_events(tmp_path / "audit" / "inv1.a1.try1" / "episode" / "stdout.jsonl")
    assert events[0][:2] == ("write", "completed")
    assert events[1][1] == "error" and "Permission denied: edit" in events[1][2]
    assert events[2][1] == "error" and "external_directory" in events[2][2]

    selector = proposer.call("SELECT", ctx, "select.r1", role="selector", read_only_workspace=True)
    assert "```choice\nA\n```" in selector.text  # read from output/answer.md
    sel_events = _tool_events(tmp_path / "audit" / "select.r1.try1" / "episode" / "stdout.jsonl")
    assert sel_events[0][1] == "error" and "Permission denied: edit" in sel_events[0][2]
    assert sel_events[1][:2] == ("write", "completed")


@needs_opencode
def test_exported_replay_rules_redrive_a_recorded_session(tmp_path: Path) -> None:
    """A session's exported rules replay the same tool sequence on a fresh service (zero spend)."""

    def episode(ws: Path, state: Path, out: Path, bodies: list[str] | None, rules_file: Path | None):
        (ws / "context" / "harness").mkdir(parents=True, exist_ok=True)
        (ws / "context" / "harness" / "guardrails.md").write_text("", encoding="utf-8")
        svc = OpenCodeGatewayService(
            workspace_dir=ws, state_root=state, model=MODEL, plugin_mode="replay", custom_providers=PROVIDER,
            extra_permissions=IMPROVER_AUTHOR_PERMISSIONS,
        )
        with svc as client:
            if bodies is not None:
                for i, b in enumerate(bodies):
                    client.register_replay(rule_id=f"r{i}", kind="primary", status=200, headers=SSE, body=b, uses=1)
            else:
                register_replay_rules(client, load_replay_rules(rules_file), prefix="re-")
            return run_episode(
                service=svc, client=client, run_id="r", message="go", output_dir=out, model=MODEL,
                replayed=True, working_dir=ws, permissions=IMPROVER_AUTHOR_PERMISSIONS,
            )

    bodies = [
        tool_body("write", {"path": "context/harness/guardrails.md", "content": "rule\n"}),
        tool_body("read", {"path": "context/harness/guardrails.md"}),
        text_body("<notes>ok</notes>"),
    ]
    first = episode(tmp_path / "ws1", tmp_path / "st1", tmp_path / "out1", bodies, None)
    assert first.replay_rules_path is not None
    exported = json.loads(first.replay_rules_path.read_text(encoding="utf-8"))
    assert exported["rule_count"] == 3 and exported["complete"] is True
    second = episode(tmp_path / "ws2", tmp_path / "st2", tmp_path / "out2", None, first.replay_rules_path)
    assert _tool_events(first.stdout_jsonl) == _tool_events(second.stdout_jsonl)
    assert (tmp_path / "ws2" / "context" / "harness" / "guardrails.md").read_text(encoding="utf-8") == "rule\n"


@needs_opencode
def test_replay_fixture_is_complete_for_bodies_over_the_capture_bound(tmp_path: Path) -> None:
    """Responses larger than the plugin's 256 KB in-memory bound are exported in full (side files)."""
    big_text = "x" * 400_000
    body = text_body(big_text)
    ws = tmp_path / "ws"
    svc = OpenCodeGatewayService(
        workspace_dir=ws, state_root=tmp_path / "st", model=MODEL, plugin_mode="replay", custom_providers=PROVIDER
    )
    with svc as client:
        client.register_replay(rule_id="big", kind="primary", status=200, headers=SSE, body=body, uses=1)
        ep = run_episode(
            service=svc, client=client, run_id="big", message="go", output_dir=tmp_path / "out", model=MODEL,
            replayed=True, working_dir=ws,
        )
    assert list((svc.capture_dir / "bodies").glob("http.response-*.txt"))
    fixture = json.loads(ep.replay_rules_path.read_text(encoding="utf-8"))
    assert fixture["complete"] is True and fixture["truncated_responses"] == 0
    assert fixture["rules"][0]["body"] == body
    # The complete fixture re-drives a fresh service.
    ws2 = tmp_path / "ws2"
    svc2 = OpenCodeGatewayService(
        workspace_dir=ws2, state_root=tmp_path / "st2", model=MODEL, plugin_mode="replay", custom_providers=PROVIDER
    )
    with svc2 as client2:
        register_replay_rules(client2, fixture["rules"])
        ep2 = run_episode(
            service=svc2, client=client2, run_id="big2", message="go", output_dir=tmp_path / "out2", model=MODEL,
            replayed=True, working_dir=ws2,
        )
    assert ep2.exit_code == 0 and ep2.projection is not None
    assert any(len(str(e.payload.get("text", ""))) == len(big_text) for e in ep2.projection.events if e.kind == "ASSISTANT")
