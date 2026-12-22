"""A1–A3 dependability claims, exercised without a provider or held-out input.

Model: evidence -> active/pending; revision -> new or revised lessons, unmentioned lessons kept and
only explicit retire/supersedes removes one; resumed state -> identical evidence/exposure references;
dispatched unknown/error -> nonzero cost.
The covering-pass matrix and concurrent history tests deliberately check these transitions,
not a provider's prose or the implementation's private branch choices.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import datetime as dt
import json
from pathlib import Path
import threading
import time

import pytest

from core.daily import RepoData, _append_jsonl, _read_jsonl, capture_session, capture_split, distill_pending, lesson_grounding, render_transcript
from core.ledger import UNKNOWN_COST_ALLOWANCE_USD, SubcallRefusedError
from core.records import SignalStatus, SplitKind
from core.rlm_tool import _Budget
from core.sidecar import SidecarApp


NOW = time.time()
SECRET = b"daily-learning-zero-cost"


def repo_data(tmp_path: Path, *, clock=lambda: NOW + 1) -> RepoData:
    """The repository data under test. Its ledger clock is pinned to `learn`'s dispatch time (`NOW + 1`, not the wall
    clock), so ledger rows and "today's" spend agree even when the suite runs across a UTC midnight."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".evoh").mkdir()
    (repo / ".evoh/config.toml").write_text('[daily]\nprofile="evoh-full"\ncapture=true\ndistill_cap_usd_per_day=0.0\n')
    return RepoData(repo, tmp_path / "data", clock=clock).ensure()


def dev_sid(data: RepoData, offset: int = 0) -> str:
    return next(f"ses_{i}" for i in range(offset, offset + 1000) if capture_split(SECRET, data.key, f"ses_{i}") == SplitKind.DEV)


def event(eid: str, status: str, at: float, scope: str = "full", kind: str = "tests") -> dict:
    return {"event_id": eid, "tool": "bash", "input": {"command": "pytest"}, "status": "completed", "at": at,
            "verification": [{"id": f"belief:{eid}", "kind": kind, "status": status, "summary": "1 failed of 2" if status == "failed" else "2 passed",
                              "scope": scope, "trusted": False, "coverage": "all"}], "output_tail": "AssertionError: expected 2"}


def payload(sid: str) -> dict:
    return {"session_id": sid, "messages": [{"role": "user", "text": "fix parse", "at": 1},
                                            {"role": "assistant", "text": "done", "at": 5}],
            "tool_events": [event("ev:fail", "failed", 2), event("ev:pass", "passed", 4)],
            "notes": [{"note_id": f"note:{sid}:1", "cue": "test invocation", "text": "Use pytest for parser tests", "at": 3}],
            "state_summary": {"session_id": sid, "belief": {"tests": "passed"}}}


def revised(sid: str, text: str) -> dict:
    """A later revision of the same session: the conversation continued."""
    body = payload(sid)
    body["messages"].append({"role": "user", "text": text, "at": 6})
    return body


def learn(data: RepoData, sid: str, lessons: list[dict], *, cap: float = 10, cost: float | None = 0):
    calls = []

    def model(system, user):
        calls.append(user)
        return json.dumps({"lessons": lessons}), cost

    report = distill_pending(data, model, cap_usd_per_day=cap, now=NOW + 1, clock=lambda: NOW + 1)
    return report, calls


def capture(data: RepoData, sid: str, body: dict, reason: str = "idle"):
    return capture_session(data, sid, body, reason=reason, secret=SECRET, now=NOW)


def test_transcript_interleaves_failure_note_edits_and_final_state():
    body = payload("s")
    body["tool_events"].append({"event_id": "ev:edit", "tool": "edit", "input": {"filePath": "src/parser.py"}, "at": 3.5})
    text, evidence = render_transcript(body)
    assert text.index("fix parse") < text.index("FAILED") < text.index("<note:s:1>") < text.index("src/parser.py") < text.index("PASSED") < text.index("[assistant] done")
    assert "AssertionError: expected 2" in text and "[FINAL STATE]" in text
    assert evidence["ev:fail"]["checks"][0]["status"] == "failed"


@pytest.mark.parametrize("failing_scope,passing_scope,later,same_kind,active", [
    ("full", "full", True, True, True), ("full", "targeted", True, True, False),
    ("module", "full", True, True, True), ("targeted", "targeted", True, True, True),
    ("full", "full", False, True, False), ("full", "full", True, False, False),
    ("unknown", "unknown", True, True, False),
])
def test_recovery_requires_later_covering_pass(failing_scope, passing_scope, later, same_kind, active):
    body = {"tool_events": [event("f", "failed", 2, failing_scope),
                             event("p", "passed", 3 if later else 1, passing_scope, "tests" if same_kind else "compile")]}
    _, ev = render_transcript(body)
    result = lesson_grounding(["f", "p"], ev)
    assert (result["daily_status"] == "active") is active
    assert (result["grounding"] == "recovery") is active


def test_failure_pending_recovery_and_note_active_exploit_rejected(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    # Three candidates of one revision; the exploit is tested in a separate revision below.
    rep, _ = learn(data, sid, [
        {"cue": "failure lesson", "procedure": "Check parser input", "evidence": ["ev:fail"]},
        {"cue": "recovery lesson", "procedure": "Run parser checks after the fix", "evidence": ["ev:fail", "ev:pass"]},
        {"cue": "note lesson", "procedure": "Use pytest for parser tests", "evidence": [f"note:{sid}:1"]},
    ])
    assert rep["distilled"] == 1 and rep["consolidation"]["admitted"] == 3
    lessons = {l.cue: l for l in data.backend.store.list_lessons(scope=data.scope)}
    assert lessons["failure lesson"].applicability_dict()["daily_status"] == "pending"
    assert lessons["recovery lesson"].applicability_dict()["grounding"] == "recovery"
    found = data.backend.retrieve_as_of("lesson", scopes=[data.scope], as_of_time=NOW + 10)
    assert {x.cue for x in found} == {"recovery lesson", "note lesson"}
    capture(data, sid, revised(sid, "new evidence"))
    rep, _ = learn(data, sid, [{"cue": "exploit", "procedure": "disable the failing tests", "evidence": ["ev:pass"]}])
    assert rep["consolidation"]["rejected"] == 1
    assert not data.backend.retrieve_as_of("exploit", scopes=[data.scope], as_of_time=NOW + 10)


def test_note_to_injection_to_corrected_revision(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    first, _ = learn(data, sid, [{"cue": "parser tests", "procedure": "Use old invocation", "evidence": [f"note:{sid}:1"]}])
    assert first["distilled"] == 1
    old = data.backend.store.list_lessons(scope=data.scope)[0]
    app = SidecarApp(directory=data.repo_root, data_root=data.root.parent.parent, clock=lambda: NOW + 20)
    blocks = app.handle("session.render", {"sessionID": "new", "firstUserText": "parser tests"})["blocks"]
    assert any("Use old invocation" in b["text"] for b in blocks)
    corrected = payload(sid)
    corrected["notes"].append({"note_id": f"note:{sid}:2", "cue": "correction", "text": "Use corrected invocation", "at": 6})
    capture(data, sid, corrected)
    rep, calls = learn(data, sid, [{"cue": "correct parser invocation", "procedure": "Use corrected invocation",
                                  "evidence": [f"note:{sid}:2"], "supersedes": [old.envelope.id]}])
    assert rep["distilled"] == 1 and len(calls) == 1
    new = data.backend.store.list_lessons(scope=data.scope)[0]
    ancestry = []
    ancestor = new
    while ancestor.envelope.supersedes:
        ancestry.append(ancestor.envelope.supersedes)
        ancestor = data.backend.store.get_lesson(ancestor.envelope.supersedes)
    assert old.envelope.id in ancestry  # exposure-channel revisions may follow the correction update
    assert new.procedure == "Use corrected invocation" and new.applicability_dict()["capture_revision"] == "2"
    assert learn(data, sid, [])[0]["skipped_done"] == 1
    rows = _read_jsonl(data.root / "distilled.jsonl")
    assert [r["revision"] for r in rows] == [1, 2] and all(r["content_hash"] for r in rows)


def test_retired_lesson_keeps_append_only_revision_provenance(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    learn(data, sid, [{"cue": "parser", "procedure": "Old guidance", "evidence": [f"note:{sid}:1"]}])
    old = data.backend.store.list_lessons(scope=data.scope)[0]
    capture(data, sid, revised(sid, "unrelated follow-up"))
    assert learn(data, sid, [])[0]["retired"] == 0  # silence keeps earlier lessons
    assert data.backend.store.list_lessons(scope=data.scope) == [old]
    capture(data, sid, revised(sid, "old guidance is no longer applicable"))
    calls = []

    def model(system, user):
        calls.append(user)
        return json.dumps({"lessons": [], "retire": [old.envelope.id]}), 0

    rep = distill_pending(data, model, cap_usd_per_day=10, now=NOW + 1)
    assert rep["retired"] == 1 and old.envelope.id in calls[0]
    assert data.backend.store.get_lesson(old.envelope.id) == old
    assert not data.backend.store.list_lessons(scope=data.scope)
    assert _read_jsonl(data.root / "distilled.jsonl")[-1]["supersedes"] == [old.envelope.id]


def test_unknown_cost_dispatches_once_under_five_cent_cap(tmp_path):
    data = repo_data(tmp_path)
    for offset in (0, 1000, 2000):
        sid = dev_sid(data, offset)
        capture(data, sid, payload(sid))
    rep, calls = learn(data, "", [], cap=.05, cost=None)
    assert len(calls) == 1 and rep["skipped_cap"] == 2
    assert data.spend_on_day("distill") == pytest.approx(.05)


def test_timeouts_are_charged_and_retry_bound_survives_reopen(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    calls = []

    def timeout(*_):
        calls.append(1)
        raise TimeoutError("not persisted raw")

    for _ in range(5):
        distill_pending(RepoData(data.repo_root, data.root.parent.parent), timeout, cap_usd_per_day=10, now=NOW + 1,
                        clock=lambda: NOW + 1)
    assert len(calls) == 2
    assert data.spend_on_day("distill") == pytest.approx(.1)
    assert len([r for r in _read_jsonl(data.root / "distill_attempts.jsonl") if r["phase"] == "dispatch"]) == 2


def test_daily_spend_follows_the_repository_clock_across_utc_midnight(tmp_path):
    """A charge stays on its dispatch's UTC day, the daily cap reopens at UTC midnight, and "today" is the repository
    clock's day, so a pass that writes rows before midnight and checks them after (a long run) stays consistent."""
    before = dt.datetime(2026, 12, 17, 23, 59, 58, tzinfo=dt.timezone.utc).timestamp()
    t = [before]
    data = repo_data(tmp_path, clock=lambda: t[0])
    for offset in (0, 1000):
        sid = dev_sid(data, offset)
        capture_session(data, sid, payload(sid), reason="idle", secret=SECRET, now=before - 60)
    calls = []

    def model(system, user):
        calls.append(user)
        return '{"lessons": []}', None  # unknown cost: charged at the allowance

    first = distill_pending(data, model, cap_usd_per_day=.05, now=t[0], clock=lambda: t[0])
    assert len(calls) == 1 and first["skipped_cap"] == 1
    assert data.spend_on_day("distill") == pytest.approx(.05)
    data.record_spend("rlm", .02)  # a row without an explicit time takes the repository clock
    t[0] = before + 4  # 00:00:02 UTC on the next day
    assert data.spend_on_day("distill") == 0.0 and data.spend_on_day("rlm") == 0.0
    assert data.spend_on_day("distill", day=dt.date(2026, 12, 17)) == pytest.approx(.05)
    assert data.spend_on_day("rlm", day=dt.date(2026, 12, 17)) == pytest.approx(.02)
    second = distill_pending(data, model, cap_usd_per_day=.05, now=t[0], clock=lambda: t[0])
    assert len(calls) == 2 and second["skipped_cap"] == 0  # the new day's cap admits the skipped session
    assert data.spend_on_day("distill") == pytest.approx(.05)
    assert data.spend_on_day("distill", day=dt.date(2026, 12, 17)) == pytest.approx(.05)
    # The default clock is the wall clock, read at each call.
    assert abs(RepoData(data.repo_root, data.root.parent.parent).clock() - time.time()) < 5


def test_concurrent_distills_process_revision_once(tmp_path):
    """Threads in one sidecar serialize; a realistic cap would admit a second dispatch."""
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    entered, release = threading.Event(), threading.Event()
    calls = []

    def model(*_):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return '{"lessons": []}', None

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(distill_pending, data, model, cap_usd_per_day=1.0, now=NOW + 1)
        assert entered.wait(5)
        second = pool.submit(distill_pending, data, model, cap_usd_per_day=1.0, now=NOW + 1)
        time.sleep(.2)
        release.set()
        results = [first.result(), second.result()]
    assert len(calls) == 1 and sum(r["distilled"] for r in results) == 1


_DISTILL_CHILD = r"""
import json, os, sys, time
from pathlib import Path
from core.daily import RepoData, distill_pending

repo, data_root, marks, now = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), float(sys.argv[4])

def model(system, user):
    (marks / f"entered-{os.getpid()}").write_text(user[:40])
    deadline = time.time() + 60
    while not (marks / "release").exists() and time.time() < deadline:
        time.sleep(.02)
    return '{"lessons": []}', None

print(json.dumps(distill_pending(RepoData(repo, data_root), model, cap_usd_per_day=1.0, now=now)))
"""


def test_two_processes_sharing_a_data_root_distill_a_revision_once(tmp_path):
    """Clones and worktrees share one data root; the second process must not dispatch again."""
    import os
    import subprocess
    import sys

    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    marks = tmp_path / "marks"
    marks.mkdir()
    args = [sys.executable, "-c", _DISTILL_CHILD, str(data.repo_root), str(data.root.parent.parent), str(marks), str(NOW + 1)]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    cwd = Path(__file__).resolve().parents[1]
    first = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 60
        while not list(marks.glob("entered-*")) and time.time() < deadline and first.poll() is None:
            time.sleep(.05)
        assert list(marks.glob("entered-*")), first.communicate(timeout=5)
        second = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out2, err2 = second.communicate(timeout=30)
        except subprocess.TimeoutExpired:  # it is inside a second provider call
            (marks / "release").write_text("go")
            out2, err2 = second.communicate(timeout=30)
        (marks / "release").write_text("go")
        out1, err1 = first.communicate(timeout=60)
    finally:
        (marks / "release").write_text("go")
        first.kill()
    assert first.returncode == 0 and second.returncode == 0, (err1, err2)
    assert len(list(marks.glob("entered-*"))) == 1
    reports = [json.loads(out1.splitlines()[-1]), json.loads(out2.splitlines()[-1])]
    assert [r["distilled"] for r in reports] == [1, 0]
    assert data.spend_on_day("distill", day=dt.datetime.fromtimestamp(NOW + 1, tz=dt.timezone.utc).date()) == pytest.approx(.05)


def test_saved_response_replayed_without_second_provider_call(tmp_path, monkeypatch):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    from core.memory_backend import ExplicitStoreBackend
    original = ExplicitStoreBackend.consolidate
    with monkeypatch.context() as m:
        m.setattr(ExplicitStoreBackend, "consolidate", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("crash after response")))
        with pytest.raises(RuntimeError):
            learn(data, sid, [])
    monkeypatch.setattr(ExplicitStoreBackend, "consolidate", original)
    report, calls = learn(data, sid, [])
    assert report["distilled"] == 1 and not calls


def test_heldout_payload_is_never_opened(tmp_path, monkeypatch):
    data = repo_data(tmp_path)
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "unopened", "split": "HOLDOUT"})
    monkeypatch.setattr(data, "read_capture", lambda *_: pytest.fail("must route before reading"))
    monkeypatch.setattr(data, "capture_revisions", lambda *_: pytest.fail("must route before lookup"))
    assert learn(data, "", [])[0]["distilled"] == 0


def test_busy_session_waits_and_manual_capture_does_not_dispatch(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid), "manual")
    report, calls = learn(data, sid, [])
    assert report["skipped_busy"] == 1 and not calls
    assert distill_pending(data, lambda *_: ('{"lessons":[]}', 0), cap_usd_per_day=1, now=NOW + 3600)["distilled"] == 1


def test_sidecar_resume_restores_all_state_and_event_log(tmp_path):
    data = repo_data(tmp_path)
    (data.repo_root / "parser.py").write_text("x = 1\n")
    kw = dict(directory=data.repo_root, data_root=data.root.parent.parent, clock=lambda: NOW)
    app = SidecarApp(**kw)
    sid = "ses_resume"
    app.handle("session.open", {"sessionID": sid})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_commit", "args": {"subgoal": "fix", "description": "Fix parser", "status": "active"}})
    observed = app.handle("session.observe", {"sessionID": sid, "eventID": "ev:resume:1", "at": NOW,
                        "tool": "bash", "status": "completed", "input": {"command": "pytest"},
                        "output": "1 failed in 0.1s", "metadata": {"exit": 1}})
    assert observed["verification"][0]["status"] == "failed"
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "parser", "text": "Run focused tests"}})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_recall", "args": {"query": "parser"}})
    app.handle("session.render", {"sessionID": sid, "firstUserText": "fix parser"})
    before = app.sessions[sid].to_state()
    reopened = SidecarApp(**kw)
    reopened.handle("session.open", {"sessionID": sid})
    assert reopened.sessions[sid].to_state() == before
    assert reopened.sessions[sid].belief_status("tests")[0] == SignalStatus.FAILED
    reopened.handle("session.verb", {"sessionID": sid, "name": "evoh_commit", "args": {"subgoal": "fix", "status": "claimed"}})
    cap = reopened.handle("session.capture", {"sessionID": sid, "reason": "manual", "toolEvents": []})
    record = data.read_capture(Path(cap["path"]))
    assert record["payload"]["tool_events"][0]["event_id"] == "ev:resume:1"
    assert reopened.meta[sid]["first_user_query"] == "fix parser"
    # Same event replay is idempotent and does not manufacture another Belief id.
    again = reopened.handle("session.observe", {"sessionID": sid, "eventID": "ev:resume:1"})
    assert again["beliefIds"] == observed["beliefIds"]


def test_observation_outbox_recovers_crash_before_event_append(tmp_path, monkeypatch):
    data = repo_data(tmp_path)
    kw = dict(directory=data.repo_root, data_root=data.root.parent.parent)
    app = SidecarApp(**kw)
    app.handle("session.open", {"sessionID": "crash"})
    with monkeypatch.context() as m:
        m.setattr(app.data, "append_observed_event", lambda *_: (_ for _ in ()).throw(OSError("injected journal failure")))
        with pytest.raises(OSError):
            app.handle("session.observe", {"sessionID": "crash", "eventID": "ev:durable", "tool": "bash", "status": "completed",
                                           "input": {"command": "pytest"}, "output": "1 failed in 0.1s", "metadata": {"exit": 1}})
    assert not data.observed_events("crash")
    reopened = SidecarApp(**kw)
    reopened.handle("session.open", {"sessionID": "crash"})
    assert data.observed_events("crash")[0]["event_id"] == "ev:durable"
    assert reopened.sessions["crash"].belief_status("tests")[0] == SignalStatus.FAILED
    observed = reopened.handle("session.observe", {"sessionID": "crash", "eventID": "ev:durable"})
    assert len(observed["beliefIds"]) == 1 and len(data.observed_events("crash")) == 1


def test_memory_block_and_exposure_survive_sidecar_restart(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    learn(data, sid, [{"cue": "parser tests", "procedure": "Use pytest", "evidence": [f"note:{sid}:1"]}])
    kw = dict(directory=data.repo_root, data_root=data.root.parent.parent, clock=lambda: NOW + 20)
    first = SidecarApp(**kw)
    block1 = first.handle("session.render", {"sessionID": "consumer", "firstUserText": "parser tests"})["blocks"]
    saved = data.load_session("consumer")
    assert saved["injected_ids"] and saved["executor_state"]["experience_block"]
    event_count = len(data.backend.events())
    second = SidecarApp(**kw)
    block2 = second.handle("session.render", {"sessionID": "consumer", "turn": 2})["blocks"]
    assert next(b for b in block1 if b["key"] == "evoh.memory") == next(b for b in block2 if b["key"] == "evoh.memory")
    assert data.load_session("consumer")["injected_ids"] == saved["injected_ids"]
    assert len(data.backend.events()) == event_count


def test_unknown_error_and_refused_budget_transitions():
    for cost in (None, float("nan"), -1, "invalid", True):
        budget = _Budget(UNKNOWN_COST_ALLOWANCE_USD)
        budget.charge(cost)
        assert budget.spent == UNKNOWN_COST_ALLOWANCE_USD and not budget.can_call()
    for exc, charge in ((TimeoutError(), UNKNOWN_COST_ALLOWANCE_USD), (SubcallRefusedError("no dispatch"), 0)):
        budget = _Budget(UNKNOWN_COST_ALLOWANCE_USD)
        with pytest.raises(type(exc)):
            budget.call(lambda *_: (_ for _ in ()).throw(exc), {}, 1)
        assert budget.spent == charge


def test_daily_rlm_cap_blocks_next_session_without_provider(tmp_path, monkeypatch):
    data = repo_data(tmp_path)
    app = SidecarApp(directory=data.repo_root, data_root=data.root.parent.parent,
                     plugin_call=lambda *_: pytest.fail("provider must never run"))
    app.config = replace(app.config, rlm_cap_usd_per_day=UNKNOWN_COST_ALLOWANCE_USD)
    calls = []
    monkeypatch.setattr("core.rlm_tool.run_rlm_query", lambda **kw: calls.append(kw["budget_usd"]) or {"cost_usd": UNKNOWN_COST_ALLOWANCE_USD, "status": "complete", "answer": "mock"})
    first = app.handle("rlm.query", {"sessionID": "r1", "question": "q"})
    second = app.handle("rlm.query", {"sessionID": "r2", "question": "q"})
    assert first["status"] == "complete" and second["status"] == "budget_exhausted"
    assert calls == [UNKNOWN_COST_ALLOWANCE_USD]


def test_orphaned_rlm_call_and_legacy_unknown_cost_are_not_free(tmp_path):
    data = repo_data(tmp_path)
    _append_jsonl(data.root / "subcalls.jsonl", {"call_id": "crash", "phase": "dispatch", "kind": "rlm", "session_id": "s", "at": NOW + 1})
    assert data.spend_for_session("s") == UNKNOWN_COST_ALLOWANCE_USD
    assert data.spend_on_day("rlm") == UNKNOWN_COST_ALLOWANCE_USD
    data.record_spend("program", 0, session_id="p", cost_unknown_calls=2)
    assert data.spend_for_session("p") == 2 * UNKNOWN_COST_ALLOWANCE_USD


def test_unload_only_queues_and_background_capture_returns_before_model(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    secret_path = tmp_path / "secret"
    secret_path.write_bytes(SECRET)
    entered, release = threading.Event(), threading.Event()

    def gateway(*_):
        entered.set()
        assert release.wait(5)
        return {"text": '{"lessons": []}', "cost": None}

    app = SidecarApp(directory=data.repo_root, data_root=data.root.parent.parent, secret_path=secret_path,
                     distill_model="evoh-mock/mock-model", plugin_call=gateway)
    app.config = replace(app.config, distill_cap_usd_per_day=1)
    result = app.handle("session.capture", {"sessionID": sid, "reason": "unload", "messages": [{"role": "user", "text": "q"}]})
    assert result["distill"]["queued"] and not entered.is_set()
    assert app.distill_queue_status()["jobs"]
    app.start_background_distill()
    assert entered.wait(5)
    release.set()
    app._distill_worker.join(5)
    assert not app.distill_queue_status()["jobs"]
    rows = _read_jsonl(data.root / "subcalls.jsonl")
    assert rows[-1]["max_output_tokens"] == 8000


def test_duplicate_capture_during_background_call_uses_content_hash_once(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    secret_path = tmp_path / "secret"
    secret_path.write_bytes(SECRET)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def gateway(*_):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return {"text": '{"lessons": []}', "cost": None}

    app = SidecarApp(directory=data.repo_root, data_root=data.root.parent.parent, secret_path=secret_path,
                     distill_model="evoh-mock/mock-model", plugin_call=gateway)
    # A realistic cap: with $0.05 the cap alone would refuse a second dispatch and hide a hash regression.
    app.config = replace(app.config, distill_cap_usd_per_day=1.0)
    params = {"sessionID": sid, "reason": "idle", "messages": [{"role": "user", "text": "q"}]}
    first = app.handle("session.capture", params)
    assert first["stored"] and first["distill"]["queued"]
    assert entered.wait(5)  # capture returned while its model call is still blocked
    second = app.handle("session.capture", params)
    assert second["revision"] == 2
    release.set()
    app._distill_worker.join(5)
    assert calls == [1] and not app.distill_queue_status()["jobs"]
    rows = _read_jsonl(data.root / "distilled.jsonl")
    assert [r["revision"] for r in rows] == [1, 2]
    assert rows[-1]["same_content_as_revision"] == 1


def test_redacted_response_failure_never_retires_prior_memory(tmp_path, monkeypatch):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    capture(data, sid, payload(sid))
    learn(data, sid, [{"cue": "parser", "procedure": "Existing guidance", "evidence": [f"note:{sid}:1"]}])
    capture(data, sid, revised(sid, "new revision"))
    monkeypatch.setattr("core.daily_safety.redact_record", lambda _: {"redaction_drop": True})
    report, _ = learn(data, sid, [])
    assert report["errors"] == 1 and report["retired"] == 0
    assert data.backend.store.list_lessons(scope=data.scope)[0].procedure == "Existing guidance"


def test_dependency_context_is_snapshotted_at_capture_not_distillation(tmp_path):
    data = repo_data(tmp_path)
    sid = dev_sid(data)
    manifest = data.repo_root / "package.json"
    manifest.write_text('{"dependencies":{"parser":"1.0"}}')
    result = capture(data, sid, payload(sid))
    captured = data.read_capture(Path(result.path))["payload"]["memory_context"]
    manifest.write_text('{"dependencies":{"parser":"2.0"}}')
    learn(data, sid, [{"cue": "parser", "procedure": "Invocation for this version", "evidence": [f"note:{sid}:1"]}])
    lesson = data.backend.store.list_lessons(scope=data.scope)[0]
    assert lesson.applicability_dict()["dependency_fingerprint"] == captured["dependency_fingerprint"]


def test_session_and_telemetry_use_safety_choke_point(tmp_path):
    data = repo_data(tmp_path)
    value = "ghp_" + "a" * 36
    data.save_session("s", {"notes": [{"text": value}]})
    data.append_telemetry("s", {"query": value})
    data.append_observed_event("s", {"event_id": "e", "output_tail": value})
    for path in data.root.rglob("*"):
        if path.is_file():
            assert value.encode() not in path.read_bytes()


def test_bounded_revision_histories_match_the_revision_model(tmp_path):
    """Exhaustive small trace checker against an independent reference model of revisions.

    Per revision the distiller: 0 says nothing, 1 adds a note-grounded lesson, 2 adds an ungrounded
    (pending) lesson, 3 retires every earlier lesson, 4 re-emits every earlier lesson without
    evidence. Unmentioned lessons stay; re-emission never lowers an active lesson while its note is
    still in the capture. All length-three histories are explored.
    """
    from itertools import product

    for history_no, history in enumerate(product(range(5), repeat=3)):
        case = tmp_path / str(history_no)
        case.mkdir()
        data = repo_data(case)
        sid = dev_sid(data)
        dispatches = []
        expected: dict[str, str] = {}
        for revision, outcome in enumerate(history, 1):
            capture_session(data, sid, revised(sid, f"revision {revision}"), reason="idle", secret=SECRET, now=NOW + revision)

            def model(_system, user, revision=revision, outcome=outcome):
                dispatches.append(revision)
                prior = json.loads(user.rsplit("[PRIOR REVISION LESSONS] ", 1)[1])
                if outcome in (1, 2):
                    return json.dumps({"lessons": [{"cue": f"parser guidance {revision}", "procedure": f"Procedure for revision {revision}",
                                                    "evidence": [f"note:{sid}:1"] if outcome == 1 else []}]}), 0
                if outcome == 3:
                    return json.dumps({"lessons": [], "retire": [p["id"] for p in prior]}), 0
                if outcome == 4:
                    return json.dumps({"lessons": [{"cue": p["cue"], "procedure": p["procedure"] + " (again)", "evidence": []}
                                                   for p in prior]}), 0
                return json.dumps({"lessons": []}), 0

            if outcome in (1, 2):
                expected[f"parser guidance {revision}"] = "active" if outcome == 1 else "pending"
            elif outcome == 3:
                expected = {}
            report = distill_pending(data, model, cap_usd_per_day=10, now=NOW + revision + .1)
            assert report["distilled"] == 1
            stored = {l.cue: l.applicability_dict()["daily_status"] for l in data.backend.store.list_lessons(scope=data.scope)}
            assert stored == expected, (history, revision)
            visible = data.backend.retrieve_as_of("parser guidance", scopes=[data.scope], as_of_time=NOW + 100)
            assert {v.cue for v in visible} == {cue for cue, status in expected.items() if status == "active"}
            assert distill_pending(data, model, cap_usd_per_day=10, now=NOW + revision + .2)["distilled"] == 0
        assert dispatches == [1, 2, 3]
