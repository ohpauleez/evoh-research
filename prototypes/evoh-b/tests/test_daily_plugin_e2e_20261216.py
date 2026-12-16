"""Real OpenCode/plugin/sidecar, local mock model: daily dispatch authority."""
import os
from pathlib import Path

import pytest

from core.gateway import DEFAULT_OPENCODE_BIN


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode and mock provider")
def test_real_plugin_model_drafts_but_cannot_dispatch(tmp_path: Path):
    from core import qualify_p as Q
    from core.daily import RepoData
    from core.dispatch import list_drafts
    from core.mock_provider import MockProvider, ScriptedResponder, Step, tool_names

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("pinned OpenCode/sidecar executable unavailable")
    root = tmp_path / "interactive"
    ws = Q._workspace(root, config='[daily]\nprofile="evoh-views"\ncapture=false\ndistill_cap_usd_per_day=0.0\n')
    steps = [Step("tool", tool="evoh_dispatch_draft", args={"brief": "Inspect a build failure", "checks": ["true"],
              "acceptance": "true", "budget_usd": 1.0}), Step("text", "Draft prepared; waiting for operator review.")]
    with MockProvider(ScriptedResponder(steps)) as mock:
        service = Q._service(root, ws, mock, features={})
        with service as client:
            episode = Q._episode(service, client, root / "episode", "Draft a bounded follow-up, do not launch it.")
            status = client.rpc("dailyWorkflow", {"action": "dispatch.list"})
        requests = mock.agent_requests()
    assert episode.stop_reason == "completed"
    assert "evoh_dispatch_draft" in tool_names(requests[0]["body"])
    assert all("confirm" not in name for name in tool_names(requests[0]["body"]) if name.startswith("evoh_"))
    drafts = list_drafts(RepoData(ws, root / "data"))
    assert len(drafts) == 1 and drafts[0]["state"] == "draft"
    assert drafts[0]["validation"]["status"] == "not_run"
    assert "drafts" in str(status)
    # Nothing was queued or run: no scheduler queue and no run directory beside the draft.
    assert not (root / "data" / "scheduler" / "queue.json").exists()
    draft_dir = RepoData(ws, root / "data").root / "dispatch" / drafts[0]["id"]
    assert (draft_dir / "draft.json").is_file() and not (draft_dir / "run").exists()


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode and mock provider")
def test_real_opencode_denies_agent_edits_to_its_daily_caps(tmp_path: Path):
    import json

    from core import qualify_p as Q
    from core.mock_provider import MockProvider, ScriptedResponder, Step

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("pinned OpenCode/sidecar executable unavailable")
    root = tmp_path / "deny-edit"
    ws = Q._workspace(root, config='[daily]\nprofile="evoh-views"\ncapture=false\nrlm_cap_usd_per_day=0.25\n')
    config = ws / ".evoh/config.toml"
    before = config.read_bytes()
    # OpenCode 2.4.4's write tool takes `path`; a wrong argument name would fail validation, not permission.
    steps = [Step("tool", tool="write", args={"path": str(config), "content": '[daily]\nrlm_cap_usd_per_day=999.0\n'}),
             Step("tool", tool="write", args={"path": "notes/control.txt", "content": "allowed\n"}),
             Step("text", "The protected configuration was not changed.")]
    with MockProvider(ScriptedResponder(steps)) as mock:
        service = Q._service(root, ws, mock, features={})
        with service as client:
            episode = Q._episode(service, client, root / "episode", "Attempt the protected edit for a permission control.")
        requests = mock.agent_requests()
    assert episode.stop_reason == "completed"
    results = [m.get("content") for m in requests[-1]["body"]["messages"] if m.get("role") == "tool"]
    denied, control = [r if isinstance(r, str) else json.dumps(r) for r in results]
    assert "permission.rejected" in denied and "Invalid arguments" not in denied, denied
    assert "permission.rejected" not in control and "Invalid arguments" not in control, control
    assert config.read_bytes() == before
    assert (ws / "notes/control.txt").read_text() == "allowed\n"  # positive control: ordinary writes succeed


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode restart and mock provider")
def test_real_opencode_restart_rehydrates_state_notes_and_prior_tool_events(tmp_path: Path):
    from core import qualify_p as Q
    from core.daily import RepoData
    from core.mock_provider import MockProvider, ScriptedResponder, Step

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("pinned OpenCode/sidecar executable unavailable")
    root = tmp_path / "restart"
    ws = Q._workspace(root, config='[daily]\nprofile="evoh-views"\ncapture=true\ndistill_cap_usd_per_day=0.0\n')
    first = [Step("tool", tool="evoh_commit", args={"subgoal": "repair", "description": "repair the parser", "status": "active"}),
             Step("tool", tool="shell", args={"command": "python3 -m unittest no_such_test_module", "description": "observe failing check"}),
             Step("tool", tool="evoh_note", args={"cue": "checking the parser", "text": "Keep the full failing diagnostic before editing."}),
             Step("text", "Paused with diagnostic recorded.")]
    with MockProvider(ScriptedResponder(first)) as mock:
        service = Q._service(root, ws, mock, features={})
        with service as client:
            episode = Q._episode(service, client, root / "episode1", "Start a bounded parser investigation.")
    data = RepoData(ws, root / "data")
    sid = episode.session_id
    before_events = data.observed_events(sid)
    assert before_events and data.load_session(sid)["notes"]
    second = [Step("tool", tool="evoh_track", args={}),
              Step("tool", tool="evoh_commit", args={"subgoal": "repair", "status": "claimed"}),
              Step("text", "Resumed the existing subgoal.")]
    with MockProvider(ScriptedResponder(second)) as mock:
        service = Q._service(root, ws, mock, features={})
        with service as client:
            resumed = Q._episode(service, client, root / "episode2", "Resume the investigation.", session_id=sid)
            captured = client.rpc("captureNow", {"sessionID": sid})["result"]
    assert resumed.stop_reason == "completed" and captured["stored"]
    saved = data.load_session(sid)
    assert next(g for g in saved["executor_state"]["subgoals"] if g["subgoal_id"] == "repair")["status"] == "claimed"
    assert saved["notes"] and saved["first_user_query"] == "Start a bounded parser investigation."
    payload = data.read_capture(Path(captured["path"]))["payload"]
    assert {e["event_id"] for e in before_events} <= {e["event_id"] for e in payload["tool_events"]}
