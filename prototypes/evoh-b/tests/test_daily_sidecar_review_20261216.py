"""Adversarial sidecar integration checks, independent of the implementation's happy paths.

No provider, OpenCode process, real program worker or background scheduler is used.
Failing cases are executable review findings, not weaker replacement expectations.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import time

import pytest

from core.memory_backend import ExplicitStoreBackend
from core.programs import ProgramResult, ProgramRuntime, SEED_PROGRAMS_DIR, load_program_from_dir
from core.records import BitemporalEnvelope, EvidenceClass, LessonRevision, RecordStatus, SourcePointer
from core.repo_memory import promote_personal_lesson
from core.scheduler import BudgetRefused, Scheduler
from core.sidecar import RpcError, SidecarApp


NOW = time.time()


@pytest.fixture
def apps():
    result = []
    yield result
    for app in result:
        app.close()  # folds session journals; stops the flush and heartbeat threads
        thread = getattr(app, "_foreground_thread", None)
        if thread is not None:
            thread.join(2)
        worker = getattr(app, "_distill_worker", None)
        if worker is not None:
            worker.join(2)


def make_app(tmp_path, apps, *, profile="evoh-memory", forced=None, exec_store=None, plugin_call=None):
    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True, exist_ok=True)
    (repo / ".evoh/config.toml").write_text(
        f'[daily]\nprofile="{profile}"\ncapture=true\ndistill_cap_usd_per_day=0.0\nidle_minutes=30\n'
    )
    (repo / "pom.xml").write_text("<project/>\n")
    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret",
                     clock=lambda: NOW, forced=forced, exec_store=exec_store,
                     exec_scope="evoh/exec/java" if exec_store else None,
                     plugin_call=plugin_call, distill_model="evoh-mock/mock-model")
    apps.append(app)
    return app


def seed(backend, scope, rid, *, cue="review memory", procedure="Read the supporting check.", metadata=None):
    pointer = SourcePointer(f"check:{rid}", "event", EvidenceClass.T0)
    backend.store.register_pointer(pointer.pointer_id, kind=pointer.kind, evidence_class=pointer.evidence_class)
    lesson = LessonRevision(
        envelope=BitemporalEnvelope(id=rid, type="lesson_revision", scope=scope, status=RecordStatus.ADMITTED,
                                    record_time=NOW - 1000, valid_from_commit=None, valid_until_commit=None,
                                    sources=(pointer,), executor_epoch="daily", harness_schema="sidecar-review"),
        cue=cue, procedure=procedure, domain="java", task_type="daily",
        applicability=tuple(sorted((metadata or {"daily_status": "active", "grounding": "passing_check", "minimum_scope": "full"}).items())),
    )
    backend.store.admit_lesson(lesson)
    return lesson


def digest(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def deliver_program(repo):
    target = repo / ".evoh/programs/locate_entry_points"
    target.mkdir(parents=True, exist_ok=True)
    for path in (SEED_PROGRAMS_DIR / "locate_entry_points").iterdir():
        if path.suffix in (".md", ".py"):
            shutil.copyfile(path, target / path.name)
    return target


def test_offline_program_removal_must_invalidate_rehydrated_listing(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views+programs")
    target = deliver_program(app.directory)
    first = app.handle("session.render", {"sessionID": "s", "firstUserText": "review memory"})
    assert any("locate_entry_points" in b["text"] for b in first["blocks"])
    # Stop/change the harness while the sidecar is absent; the old session cache remains on disk.
    (target / "PROGRAM.md").unlink()
    reopened = make_app(tmp_path, apps, profile="evoh-views+programs")
    assert not reopened.programs
    actual = reopened.handle("session.render", {"sessionID": "s", "turn": 2})
    assert not any("locate_entry_points" in b["text"] for b in actual["blocks"]), actual["blocks"]


def test_live_reload_removal_control_clears_program_cache_on_disk(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views+programs")
    target = deliver_program(app.directory)
    app.handle("session.render", {"sessionID": "s", "firstUserText": "review memory"})
    (target / "PROGRAM.md").unlink()
    app.handle("harness.reload", {})
    assert not any("locate_entry_points" in b["text"] for b in app.handle("session.render", {"sessionID": "s"})["blocks"])
    reopened = make_app(tmp_path, apps, profile="evoh-views+programs")
    assert not any("locate_entry_points" in b["text"] for b in reopened.handle("session.render", {"sessionID": "s"})["blocks"])


def test_memory_to_views_profile_change_does_not_keep_daily_memory_block(tmp_path, apps):
    app = make_app(tmp_path, apps)
    seed(app.data.backend, app.data.scope, "repo:profile")
    assert any(b["key"] == "evoh.memory" for b in app.handle("session.render", {"sessionID": "s", "firstUserText": "review memory"})["blocks"])
    app.handle("session.set", {"sessionID": "s", "profile": "evoh-views"})
    rendered = app.handle("session.render", {"sessionID": "s", "turn": 2})
    assert not any(b["key"] == "evoh.memory" for b in rendered["blocks"]), rendered["blocks"]


def test_daily_recall_collision_routes_each_source_exposure_once(tmp_path, apps):
    stream_root = tmp_path / "stream-bank"
    stream = ExplicitStoreBackend(stream_root)
    seed(stream, "evoh/exec/java", "lesson:shared", procedure="Stream procedure for review memory.")
    app = make_app(tmp_path, apps, exec_store=stream_root)
    seed(app.data.backend, app.data.scope, "lesson:shared", procedure="Repository procedure for review memory.")
    before = digest(stream_root)
    result = app.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": "review memory"}})
    assert "Stream procedure" in result["output"] and "Repository procedure" in result["output"]
    assert digest(stream_root) == before
    exposures = [e for e in app.data.backend.events() if e["kind"] == "exposure"]
    assert len(exposures) == 1, exposures  # the stream exposure belongs only in the session record


def test_personal_block_reconstruction_preserves_its_eight_hundred_char_cap(tmp_path, apps):
    app = make_app(tmp_path, apps)
    source = ExplicitStoreBackend(tmp_path / "source")
    cue = "review memory"
    personal_id_length_example = "personal:" + "a" * 24
    old_header = "Personal cross-repository memory (operator promoted; verify locally):"
    prefix = f"- [{personal_id_length_example}] {cue}: "
    procedure = "p" * (800 - len(old_header) - 1 - len(prefix))
    lesson = seed(source, "evoh/exec/java", "personal-cap", cue=cue, procedure=procedure)
    promote_personal_lesson(app.directory, lesson, tmp_path / "data", operator_confirmed=True, record_time=NOW - 100)
    rendered = app.handle("session.render", {"sessionID": "s", "firstUserText": cue})
    personal = next(b for b in rendered["blocks"] if b["key"] == "evoh.personal")
    assert len(personal["text"]) <= 800, len(personal["text"])


def _beats(tmp_path, sid="s"):
    return [h for h in Scheduler(root=tmp_path / "data/scheduler")._heartbeats() if h["session_id"] == sid]


def test_render_of_active_visible_profile_publishes_foreground_heartbeat(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    # This is the visible-profile path: the plugin sends session.render, not an active-only heartbeat.
    app.handle("session.render", {"sessionID": "s", "firstUserText": "review memory"})
    beats = _beats(tmp_path)
    assert beats and beats[0]["active"] is True and beats[0]["repo"] == str(app.directory), beats


def test_idle_is_not_unload_and_distill_waits_for_quiet_threshold(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    app.handle("session.activity", {"sessionID": "s", "active": True})
    app.handle("session.activity", {"sessionID": "s"})  # plugin's onIdle request, not unload
    beats = _beats(tmp_path)
    # The idle session keeps a heartbeat (quiet time starts now); an unload would release it.
    assert beats and beats[0]["active"] is False and beats[0]["idle"] is True, beats


@pytest.mark.parametrize("enabled,refuse", [(True, False), (True, True), (False, False)])
def test_scheduler_budget_refusal_never_uses_background_fallback(tmp_path, apps, monkeypatch, enabled, refuse):
    app = make_app(tmp_path, apps, plugin_call=lambda *_: pytest.fail("no provider is allowed"))
    app.config = replace(app.config, distill_cap_usd_per_day=1)
    settings = {"enabled": enabled, "daily_budgets": {"distill": 1 if refuse else 0}}
    monkeypatch.setattr("core.config.load_config", lambda **_: SimpleNamespace(section=lambda _: settings))
    if refuse:
        monkeypatch.setattr(Scheduler, "enqueue", lambda *_a, **_kw: (_ for _ in ()).throw(BudgetRefused("review refusal")))
    fallback = []
    monkeypatch.setattr(app, "daily_distill", lambda _: fallback.append(True) or {"distilled": 0})
    app.queue_distill("s", 1)
    if app._distill_worker:
        app._distill_worker.join(2)
    assert bool(fallback) is (not enabled)


def test_c10_remains_advisory_and_c12_bounded(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    policies = app.directory / ".evoh/policies"
    policies.mkdir()
    (policies / "c10_work.json").write_text(json.dumps({"required_checks": [{"kind": "compile"}]}))
    (policies / "c12_budget.json").write_text('{"max_state_chars": 200}')
    before = len(app.sessions)
    result = app.handle("session.render", {"sessionID": "s", "firstUserText": "review memory"})
    assert len(app.sessions) == before + 1
    assert result["c12"]["composition"]["state_chars"] <= 200
    assert not any(k in result for k in ("continue", "continuation", "generate"))
    assert result["c12"]["omissions"]  # state text may be trimmed, never bypasses C12
    # P2-L4: a policy file without an applied harness is not an active C10 advisory.
    assert not any("C10 required checks" in b["text"] for b in result["blocks"])


def test_controlled_surface_refuses_workflows_reload_and_foreground_writes(tmp_path, apps):
    app = make_app(tmp_path, apps, forced={"profile": "evoh-views", "persist": False, "c12": False})
    app.handle("session.render", {"sessionID": "s", "firstUserText": "review memory"})
    app.handle("session.activity", {"sessionID": "s", "active": True})
    with pytest.raises(RpcError):
        app.handle("daily.workflow", {"action": "dispatch.list"})
    with pytest.raises(RpcError):
        app.handle("harness.reload", {})
    assert not (tmp_path / "data/scheduler").exists()
    assert "evoh_dispatch_draft" not in app.handle("session.open", {"sessionID": "s"})["tools"]


def install_program_budget_probe(app, monkeypatch, responses_per_run=2):
    spec = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    app.programs = {spec.name: spec}
    if app.forced:
        app.forced.update(program_sub_model="evoh-mock/mock-model")
    calls = []

    def execute(_runtime, actual_spec, *, bridge, **_kwargs):
        replies = [bridge.invoke("review slice") for _ in range(responses_per_run)]
        calls.append(replies)
        return ProgramResult(actual_spec.name, actual_spec.content_hash, True, True, {"abstained": True}, (), (), (),
                             bridge.call_count, 0, accepted=True)

    monkeypatch.setattr(ProgramRuntime, "execute", execute)
    return spec.name, calls


def test_unknown_program_calls_share_daily_cap_across_sessions(tmp_path, apps, monkeypatch):
    provider_calls = []
    app = make_app(tmp_path, apps, profile="evoh-views+programs", plugin_call=lambda *_: provider_calls.append(1) or {"text": "mock", "cost": None})
    app.config = replace(app.config, rlm_cap_usd_per_day=.5)
    name, _ = install_program_budget_probe(app, monkeypatch)
    for sid in ("s1", "s2", "s3"):
        app.handle("program.run", {"sessionID": sid, "name": name})
    assert len(provider_calls) == 2
    assert app.data.spend_on_day("program") == .5


def test_known_cheap_daily_program_subcalls_are_not_limited_to_one_by_unknown_reserve(tmp_path, apps, monkeypatch):
    provider_calls = []
    app = make_app(tmp_path, apps, profile="evoh-views+programs", plugin_call=lambda *_: provider_calls.append(1) or {"text": "mock", "cost": .001})
    name, replies = install_program_budget_probe(app, monkeypatch)
    app.handle("program.run", {"sessionID": "s", "name": name})
    assert len(provider_calls) == 2, replies


def test_controlled_program_does_not_inherit_interactive_daily_cap(tmp_path, apps, monkeypatch):
    provider_calls = []
    app = make_app(tmp_path, apps, forced={"profile": "evoh-views+programs", "persist": False},
                   plugin_call=lambda *_: provider_calls.append(1) or {"text": "mock", "cost": .001})
    app.config = replace(app.config, rlm_cap_usd_per_day=0)
    name, _ = install_program_budget_probe(app, monkeypatch)
    app.handle("program.run", {"sessionID": "s", "name": name})
    assert len(provider_calls) == 2
