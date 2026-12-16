"""B5 boundary scenarios; all task fixtures are temporary DEV data, no providers."""
from __future__ import annotations

from dataclasses import replace
import json
import argparse
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from core import gate, harness_tree as HT
from core.daily import RepoData, _append_jsonl
from core.memory_backend import ExplicitStoreBackend
from core.recommend import RepositoryRecommendations, read_stream_snapshot, run_evaluation_job
from core.records import (BitemporalEnvelope, EvidenceChannels, EvidenceClass, LessonRevision,
                          RecordStatus, SourcePointer, normalize_applicability)
from tests.support.gate_pool import GUIDED, executor, make_pool


def _json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _snapshot(path: Path) -> dict[str, bytes | None]:
    return {p.relative_to(path).as_posix(): p.read_bytes() if p.is_file() else None
            for p in path.rglob("*")}


@pytest.fixture
def data(tmp_path: Path) -> RepoData:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "AGENTS.md").write_bytes(b"Team rules.\r\n")
    return RepoData(repo, tmp_path / "data").ensure()


@pytest.fixture
def pool(tmp_path: Path) -> list[dict[str, str]]:
    """Six real DEV bundles (the minimum informative pool) plus held-out rows that must stay closed."""
    return make_pool(tmp_path / "tasks")


def _stream(tmp_path: Path, trees: dict[str, dict[str, str]] | None = None) -> Path:
    stream = tmp_path / "stream"
    trees = trees or {"tree-good": {"systemprompt.md": "Run focused tests and report limitations.\n"}}
    _json(stream / "state" / "v0001" / "archive" / "archive.json", {
        "entries": {tid: {"tree_id": tid, "status": "active", "tree": tree,
                           "validation_passed": True, "applications": 5, "success_sum": 4}
                    for tid, tree in trees.items()},
        "research_champion_id": next(iter(trees)), "daily_champion_id": None,
    })
    (stream / "state" / "CURRENT").write_text("v0001\n")
    return stream


def _refresh(service: RepositoryRecommendations, stream: Path, pool: list[dict[str, str]],
             **kwargs: object) -> list[dict[str, object]]:
    return service.refresh(stream_roots=[stream], task_pool=pool, runner=executor,
                           evaluate_gates=True, **kwargs)["recommendations"]


def _context(out: Path) -> gate.GateContext:
    return gate.GateContext(root=out, receipt_key=out / "receipt.key", repository_key="repo-key")


def _evaluate(tree: dict[str, str], pool: list[dict[str, str]], out: Path, *, baseline: dict[str, str] | None = None,
              runner: object = executor) -> dict[str, object]:
    return gate.evaluate(tree, tree_id="t", baseline_tree=baseline, task_pool=pool, runner=runner, context=_context(out))


def test_listing_and_missing_archive_do_not_create_anything(data: RepoData, tmp_path: Path) -> None:
    missing = tmp_path / "never-created"
    service = RepositoryRecommendations(data)
    assert service.list() == []
    assert not service.root.exists()
    assert read_stream_snapshot(missing)[1] == {}
    service.refresh(stream_roots=[missing])
    assert not missing.exists()


def test_current_rejects_traversal_without_writing(tmp_path: Path) -> None:
    source = tmp_path / "stream"
    (source / "state").mkdir(parents=True)
    (source / "state" / "CURRENT").write_text("../../escape")
    before = _snapshot(source)
    with pytest.raises(ValueError, match="CURRENT"):
        read_stream_snapshot(source)
    assert _snapshot(source) == before


def test_computed_gate_runs_counterbalanced_paired_dev_arms_with_trials_and_a_receipt(tmp_path: Path,
                                                                                    pool: list[dict[str, str]]) -> None:
    calls = []

    def run(request: gate.ReplayRequest) -> dict[str, object]:
        calls.append((request.task["task_id"], request.arm, request.trial, request.model, request.purpose))
        return executor(request)

    tree = {"systemprompt.md": GUIDED}
    evidence = _evaluate(tree, pool, tmp_path / "rec", runner=run)
    assert (evidence["evidence_level"], evidence["state"], evidence["reason"]) == ("non_inferior", "final", "decided_at_look_1")
    order = evidence["pool_order"]
    dev = [row["task_id"] for row in pool if row["split"] == "DEV"]
    assert sorted(order) == sorted(dev) and order != dev  # the recorded seeded order
    # tasks x 3 trials x 2 arms replays under the gate model; held-out rows are never routed to the runner.
    assert len(calls) == len(dev) * 3 * 2 == evidence["cost"]["replays"] == len({r["run_id"] for r in evidence["runs"]})
    assert {c[3:] for c in calls} == {("github-copilot/gpt-6-luna#medium", "gate")}
    first = order[0]
    assert [c[:3] for c in calls[:6]] == [(first, "baseline", 0), (first, "candidate", 0), (first, "candidate", 1),
                                         (first, "baseline", 1), (first, "baseline", 2), (first, "candidate", 2)]
    assert [c[1] for c in calls[6:8]] == ["candidate", "baseline"]
    # Twelve tasks: one look at the full alpha; every shifted difference is positive, so p = 2**-12.
    look = evidence["looks"][0]
    assert evidence["planned_looks"] == [12] and look["alpha_k"] == pytest.approx(0.05)
    assert look["p_ni"] == 2 ** -12 and look["informative"] == 12 and look["decision"] == "non_inferior"
    assert evidence["method"] == "exact_sign_flip_permutation" and evidence["grid"] == 1200
    assert evidence["config"]["margin"] == 0.05 and evidence["config"]["trials"] == 3
    assert evidence["config_digest"] == gate.digest(evidence["config"])
    record, receipt = gate.load_evidence(tmp_path / "rec" / "gates" / evidence["evidence_key"][:32])
    assert record == evidence
    key = tmp_path / "rec" / "receipt.key"
    assert gate.verified_level(evidence, tree=tree, baseline_tree={}, receipt=receipt, key_path=key) == "non_inferior"
    # Bound to the candidate and baseline trees and to the receipt.
    assert gate.verified_level(evidence, tree=tree, baseline_tree=tree, receipt=receipt, key_path=key) is None
    assert gate.verified_level(evidence, tree={}, baseline_tree={}, receipt=receipt, key_path=key) is None
    assert gate.verified_level(evidence, tree=tree, baseline_tree={}, receipt={**receipt, "hmac_sha256": "0" * 64},
                               key_path=key) is None


@pytest.mark.parametrize("rows,reason", [([], "no_dev_task_pool"),
                                         ([{"task_id": "x", "split": "HOLDOUT"}], "no_dev_task_pool"),
                                         ([{"task_id": f"x{i}", "split": "DEV"} for i in range(11)], "too_few_dev_tasks")])
def test_no_or_small_pool_is_level_none_without_any_replay(tmp_path: Path, rows: list[dict[str, str]], reason: str) -> None:
    # Fewer DEV tasks than the first look (12) is level none, as no pool is.
    evidence = gate.evaluate({"systemprompt.md": "Test."}, tree_id="t", baseline_tree={}, task_pool=rows,
                             runner=lambda _: pytest.fail("must not execute"), context=_context(tmp_path / "rec"))
    assert (evidence["evidence_level"], evidence["state"], evidence["reason"]) == ("none", "not_started", reason)
    assert evidence["runs"] == [] and not (tmp_path / "rec").exists()


def test_no_runner_is_level_none(tmp_path: Path, pool: list[dict[str, str]]) -> None:
    evidence = gate.evaluate({"systemprompt.md": GUIDED}, tree_id="t", baseline_tree={}, task_pool=pool, runner=None,
                             context=_context(tmp_path / "rec"))
    assert (evidence["evidence_level"], evidence["reason"]) == ("none", "no_replay_runner")


@pytest.mark.parametrize("score", [None, float("nan"), True, -0.5, 1.5])
def test_inconclusive_scores_never_give_non_inferior(tmp_path: Path, pool: list[dict[str, str]], score: object) -> None:
    evidence = gate.evaluate({"systemprompt.md": "Test."}, tree_id="t", baseline_tree={}, task_pool=pool,
                             runner=lambda _: {"completed": True, "score": score}, context=_context(tmp_path / "rec"))
    # Every replay ran, none completed with a valid score: a final record of level none.
    assert (evidence["evidence_level"], evidence["state"], evidence["reason"]) == ("none", "final", "no_completed_replay")
    assert evidence["cost"]["replays"] == 72 and not any(r["completed"] for r in evidence["runs"])


def test_inferior_candidate_is_graded_inferior_and_tampering_is_detected(tmp_path: Path, pool: list[dict[str, str]]) -> None:
    from tests.support.gate_pool import BREAKING

    tree = {"systemprompt.md": BREAKING}
    evidence = _evaluate(tree, pool, tmp_path / "rec", baseline={"systemprompt.md": GUIDED})
    assert evidence["evidence_level"] == "inferior" and evidence["estimate"]["mean"] == -1
    _, receipt = gate.load_evidence(tmp_path / "rec" / "gates" / evidence["evidence_key"][:32])
    key = tmp_path / "rec" / "receipt.key"
    forged = json.loads(json.dumps(evidence))
    forged.update(evidence_level="non_inferior", status="non_inferior", reason="decided_at_look_1")
    assert gate.verified_level(forged, tree=tree, baseline_tree={"systemprompt.md": GUIDED}, receipt=receipt, key_path=key) is None
    # Without any receipt check, the re-derived looks still disagree with the forged level.
    assert gate.verified_level(forged, tree=tree, baseline_tree={"systemprompt.md": GUIDED}) is None


def test_false_green_scorer_shows_in_the_pool_qualification_and_never_blocks(tmp_path: Path,
                                                                            pool: list[dict[str, str]]) -> None:
    # A scorer that ignores the delivered harness: flaky by trial, identical for every arm and the control.
    def scorer(request: gate.ReplayRequest) -> dict[str, object]:
        return {"completed": True, "score": float(request.trial == 0)}

    context = _context(tmp_path / "rec")
    evidence = gate.evaluate({"systemprompt.md": "Test."}, tree_id="t", baseline_tree={}, task_pool=pool,
                             runner=scorer, context=context)
    qualification = gate.qualify_pool(baseline_tree={}, task_pool=pool, runner=scorer, context=context)
    assert qualification["status"] == "final" and qualification["control_called_inferior"] is False
    assert qualification["never_blocks"] is True
    assert evidence["evidence_level"] == "non_inferior"  # the qualification is reported, never a gate


def test_harness_selection_and_rollback_preserve_stream_bytes_and_team_rules(data: RepoData, tmp_path: Path,
                                                                             pool: list[dict[str, str]]) -> None:
    stream = _stream(tmp_path)
    before = _snapshot(stream)
    original = (data.repo_root / "AGENTS.md").read_bytes()
    service = RepositoryRecommendations(data)
    rows = _refresh(service, stream, pool)
    harness = next(r for r in rows if r["kind"] == "harness")
    assert harness["evidence"]["evidence_level"] == "non_inferior"
    assert (data.repo_root / "AGENTS.md").read_bytes() == original  # refresh never applies
    # A cheap foreground refresh must not discard the scheduler's receipt.
    service.refresh(stream_roots=[stream])
    with pytest.raises(ValueError, match="--acknowledge-gate-model"):
        service.select(harness["id"])  # no daily model is configured: the models differ
    result = service.select(harness["id"], acknowledge_gate_model=True)
    assert result["result"]["auto_promoted"] is False and result["gate_evidence_level"] == "non_inferior"
    assert result["acknowledged_insufficient"] is False and result["acknowledged_gate_model"] is True
    assert b"focused tests" in (data.repo_root / "AGENTS.md").read_bytes()
    assert service.rollback()["status"] == "rolled_back"
    assert (data.repo_root / "AGENTS.md").read_bytes() == original
    # The first-ever selection's rollback leaves no prepared h0 directory or exclude entry.
    assert not (data.repo_root / ".evoh" / "daily_harness").exists()
    exclude = data.repo_root / ".git" / "info" / "exclude"
    assert ".evoh" not in (exclude.read_text() if exclude.is_file() else "")
    assert _snapshot(stream) == before
    events = [json.loads(line) for line in (service.root / "decisions.jsonl").read_text().splitlines()]
    assert [r["action"] for r in events] == ["selected", "rolled_back"]
    assert events[0]["provenance"]["stream_root"] == str(stream)
    assert events[0]["gate_evidence_level"] == "non_inferior" and events[0]["acknowledged_insufficient"] is False


def test_no_gate_and_handwritten_gate_are_not_selectable(data: RepoData, tmp_path: Path) -> None:
    service = RepositoryRecommendations(data)
    stream = _stream(tmp_path)
    row = service.refresh(stream_roots=[stream])["recommendations"][0]
    with pytest.raises(ValueError, match="computed"):
        service.select(row["id"])
    path = service.root / "state.json"
    state = json.loads(path.read_text())
    state["rows"][row["id"]]["evidence"] = {
        "gate_evaluation_id": "hand-written", "tree_id": "tree-good",
        "replay_non_inferiority": {"n_tasks": 2, "delta": 0, "margin": .05, "non_inferior": True},
        "planted_controls": {"total": 2, "passed": 2}, "operator_approval_id": "yes",
    }
    path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="computed"):
        service.select(row["id"])


def test_rate_limit_bounds_evidence_ranking_and_rejection_provenance(data: RepoData, tmp_path: Path) -> None:
    trees = {f"tree-{i}": {"systemprompt.md": f"Check rule {i}.\n"} for i in range(5)}
    stream = _stream(tmp_path, trees)
    service = RepositoryRecommendations(data, max_per_kind=2, max_new_harness=1, harness_interval_s=100)
    first = service.refresh(stream_roots=[stream], now=1000)["recommendations"]
    assert len(first) == 1 and first[0]["provenance"]["research_champion"]
    service.reject(first[0]["id"], reason="not useful")
    assert service.refresh(stream_roots=[stream], now=1050)["recommendations"] == []
    assert len(service.refresh(stream_roots=[stream], now=1101)["recommendations"]) == 1
    event = json.loads((service.root / "decisions.jsonl").read_text().splitlines()[0])
    assert event["action"] == "rejected" and event["reason"] == "not useful"


def _lesson(item_id: str, scope: str, *, grounded: bool = False) -> LessonRevision:
    env = BitemporalEnvelope(id=item_id, type="lesson", scope=scope, status=RecordStatus.ADMITTED,
                             record_time=10, valid_from_commit=None, valid_until_commit=None,
                             sources=(SourcePointer("check-1", "event", EvidenceClass.T0),),
                             executor_epoch="daily", harness_schema="evoh-b/v1", channels=EvidenceChannels(application=2))
    return LessonRevision(envelope=env, cue="Parser recovery", procedure="Run the parser regression test after editing.",
                          domain="generic", task_type="daily", judge_only=not grounded,
                          applicability=normalize_applicability({"daily_status": "active" if grounded else "pending",
                                                                "grounding": "passing_check" if grounded else "ungrounded",
                                                                "session_id": "session", "capture_revision": "1"}))


def _admit(backend: ExplicitStoreBackend, lesson: LessonRevision) -> None:
    for p in lesson.envelope.sources:
        backend.store.register_pointer(p.pointer_id, kind=p.kind, evidence_class=p.evidence_class)
    backend.store.admit_lesson(lesson)


def test_native_pending_selection_grounded_auto_admission_and_retraction(data: RepoData) -> None:
    _admit(data.backend, _lesson("pending-1", data.scope))
    _admit(data.backend, replace(_lesson("grounded-1", data.scope, grounded=True), cue="Grounded parser recovery"))
    service = RepositoryRecommendations(data)
    rows = service.refresh()["recommendations"]
    pending = next(r for r in rows if r["status"] == "pending")
    grounded = next(r for r in rows if r["status"] == "admitted")
    before = data.backend.retrieve_as_of("parser recovery", scopes=[data.scope], as_of_time=1e12)
    assert "pending-1" not in {p.item_id for p in before}
    service.select(pending["id"])
    active = data.backend.store.list_lessons(scope=data.scope, active_only=True)
    assert any(p.applicability_dict().get("operator_selected") == pending["id"] for p in active)
    assert any(p.item_id.startswith("pending-1:operator:") for p in
               data.backend.retrieve_as_of("parser recovery", scopes=[data.scope], as_of_time=1e12))
    service.retract(pending["id"])
    assert not any(p.item_id.startswith("pending-1") for p in
                   data.backend.retrieve_as_of("parser recovery", scopes=[data.scope], as_of_time=1e12))
    service.retract(grounded["id"])
    assert not any(p.envelope.id == "grounded-1" for p in data.backend.store.list_lessons(scope=data.scope, active_only=True))
    events = [json.loads(line) for line in (service.root / "decisions.jsonl").read_text().splitlines()]
    assert {e["action"] for e in events} == {"auto_admitted", "selected", "retracted"}


def test_versioned_selection_rollback_restores_previous_daily_harness(data: RepoData, tmp_path: Path,
                                                                      pool: list[dict[str, str]]) -> None:
    trees = {"one": {"systemprompt.md": "Check first rule.\n"}, "two": {"systemprompt.md": "Check second rule.\n"}}
    stream = _stream(tmp_path, trees)
    before = _snapshot(stream)
    service = RepositoryRecommendations(data, max_new_harness=2, harness_interval_s=0)
    first = _refresh(service, stream, pool)
    one = next(r for r in first if r["provenance"]["tree_id"] == "one")
    two = next(r for r in first if r["provenance"]["tree_id"] == "two")
    service.select(one["id"], acknowledge_gate_model=True)
    with pytest.raises(ValueError, match="fresh"):
        service.select(two["id"], acknowledge_gate_model=True)  # evaluated against h0, not the now-applied tree
    _refresh(service, stream, pool)
    service.select(two["id"], acknowledge_gate_model=True)
    assert b"second rule" in (data.repo_root / "AGENTS.md").read_bytes()
    service.rollback()
    assert b"first rule" in (data.repo_root / "AGENTS.md").read_bytes()
    state = json.loads((service.root / "state.json").read_text())
    assert [h["version"] for h in state["history"]] == [1, 2]
    assert _snapshot(stream) == before


def test_edited_harness_block_survives_rollback_refusal(data: RepoData, tmp_path: Path,
                                                        pool: list[dict[str, str]]) -> None:
    stream = _stream(tmp_path)
    service = RepositoryRecommendations(data)
    row = _refresh(service, stream, pool)[0]
    service.select(row["id"], acknowledge_gate_model=True)
    path = data.repo_root / "AGENTS.md"
    edited = path.read_bytes().replace(b"focused tests", b"team-specific tests")
    path.write_bytes(edited)
    with pytest.raises(ValueError, match="user edits"):
        service.rollback()
    assert path.read_bytes() == edited


def test_stream_lesson_import_is_local_personal_copy_with_provenance(data: RepoData, tmp_path: Path) -> None:
    stream = _stream(tmp_path)
    backend = ExplicitStoreBackend(stream / "state" / "v0001" / "experience_bank")
    _admit(backend, _lesson("stream-lesson", "evoh/exec/python", grounded=True))
    before = _snapshot(stream)
    service = RepositoryRecommendations(data)
    rows = service.refresh(stream_roots=[stream], language="python")["recommendations"]
    row = next(r for r in rows if r["kind"] == "stream_lesson")
    result = service.select(row["id"])["result"]
    personal = ExplicitStoreBackend(service.personal_root, readonly=True)
    copied = personal.store.get_lesson(result["item_id"])
    assert copied.envelope.scope == "daily/personal"
    assert "stream-lesson" in copied.envelope.derived_under
    assert copied.envelope.sources[0].pointer_id.endswith(":check-1")
    assert copied.envelope.channels.application == 2
    # The stream scope evoh/exec/python stays a live language filter in personal memory.
    assert copied.applicability_dict()["language"] == "python"
    service.retract(row["id"])
    assert personal.store.list_lessons(active_only=True) == []
    assert _snapshot(stream) == before


def test_stream_lesson_is_actually_retrieved_in_second_repository(data: RepoData, tmp_path: Path) -> None:
    from core.repo_memory import retrieve_personal

    stream = _stream(tmp_path)
    backend = ExplicitStoreBackend(stream / "state" / "v0001" / "experience_bank")
    source = _lesson("stream-native-no-daily-status", "evoh/exec/python", grounded=True)
    source = replace(source, envelope=replace(source.envelope, valid_from_commit="a" * 40),
                     applicability=normalize_applicability({"repository_key": "foreign-source-repository",
                                                           "dependency_fingerprint": "foreign-lockfiles"}))
    _admit(backend, source)
    before = _snapshot(stream)
    service = RepositoryRecommendations(data)
    rows = service.refresh(stream_roots=[stream], language="python")["recommendations"]
    row = next(r for r in rows if r["kind"] == "stream_lesson")
    imported = service.select(row["id"])["result"]
    other = tmp_path / "other-repository"
    other.mkdir()
    (other / "pyproject.toml").write_text("[project]\nname = 'other'\n")
    found = retrieve_personal(other, "parser recovery", data.root.parent.parent, as_of_time=1e12)
    assert imported["item_id"] in {item.item_id for item in found}
    java = tmp_path / "java-repository"
    java.mkdir()
    (java / "pom.xml").write_text("<project/>\n")
    assert imported["item_id"] not in {item.item_id for item in
                                       retrieve_personal(java, "parser recovery", data.root.parent.parent, as_of_time=1e12)}
    personal = ExplicitStoreBackend(service.personal_root, readonly=True).store.get_lesson(imported["item_id"])
    meta = personal.applicability_dict()
    assert meta["daily_status"] == "active" and meta["memory_level"] == "personal"
    assert meta["operator_selected"] == row["id"]
    assert meta["source_repository_key"] == "foreign-source-repository"
    assert "repository_key" not in meta and personal.envelope.valid_from_commit is None
    assert _snapshot(stream) == before


def test_unapplied_preparation_is_not_gate_baseline_and_rollback_restores_preparation_only(data: RepoData, tmp_path: Path,
                                                                                           pool: list[dict[str, str]]) -> None:
    from core.daily_cli import prepare_daily_harness

    original = (data.repo_root / "AGENTS.md").read_bytes()
    only_prepared = {"tree": {"systemprompt.md": "Prepared but deliberately not applied.\n"},
                     "tree_id": "prepared-only", "harness_ref": "prepared-only", "lane_status": "explicit_directory"}
    prepare_daily_harness(data.repo_root, only_prepared)
    service = RepositoryRecommendations(data)
    assert service._current()["tree"] == {}
    row = _refresh(service, _stream(tmp_path), pool)[0]
    assert row["evidence"]["baseline_tree_hash"] == HT.tree_fingerprint({})
    service.select(row["id"], acknowledge_gate_model=True)
    service.rollback()
    assert (data.repo_root / "AGENTS.md").read_bytes() == original
    settings = json.loads((data.repo_root / ".evoh/daily_harness/settings.json").read_text())
    assert settings["tree_id"] == "prepared-only" and not settings.get("applied")
    assert service._current()["tree"] == {}


def test_never_write_inside_configured_stream(data: RepoData, tmp_path: Path) -> None:
    stream = _stream(tmp_path)
    before = _snapshot(stream)
    service = RepositoryRecommendations(data, personal_root=stream / "oops")
    with pytest.raises(ValueError, match="overlaps"):
        service.refresh(stream_roots=[stream])
    assert _snapshot(stream) == before


def test_verified_fail_then_pass_with_executed_headroom_creates_only_draft(data: RepoData, tmp_path: Path) -> None:
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "fix", "split": "DEV"})
    _append_jsonl(data.root / "splits.jsonl", {"session_id": "hidden", "split": "HOLDOUT"})
    for status in ("failed", "passed"):
        data.append_observed_event("fix", {"event_id": status, "input": {"command": "python check.py"},
                                          "verification": [{"kind": "tests", "status": status}]})
    calls = []

    def validate(local: RepoData, sid: str, **kwargs: object) -> dict[str, object]:
        assert sid == "fix"
        # Execute a failing start fixture and a passing fix; no self-reported headroom.
        bad = subprocess.run([sys.executable, "-I", "-c", "raise SystemExit(1)"], check=False)
        good = subprocess.run([sys.executable, "-I", "-c", "raise SystemExit(0)"], check=False)
        return {"headroom": bad.returncode != 0 and good.returncode == 0, "leak_check": True,
                "validation": {"valid": True}, "start_commit": "abc123", "acceptance": "python hidden.py"}

    def draft(local: RepoData, sid: str, brief: str, **kwargs: object) -> dict[str, str]:
        calls.append((sid, kwargs))
        return {"id": "draft-test", "state": "draft"}

    service = RepositoryRecommendations(data, session_validator=validate, draft_fn=draft)
    # Operator/RPC refreshes never validate; they only report the candidate.
    plain = service.refresh()
    assert plain["recommendations"] == [] and plain["session_tasks"]["pending_count"] == 1
    rows = service.refresh(validate_sessions=True)["recommendations"]  # the scheduler's recommend job
    assert len(rows) == 1 and rows[0]["kind"] == "session_task"
    assert calls == []
    result = service.select(rows[0]["id"])
    assert result["result"]["state"] == "draft"
    assert calls[0][1]["source"]["start_commit"] == "abc123"


def test_launcher_runner_calls_real_launcher_protocol_with_bound_install(tmp_path: Path) -> None:
    calls = []

    class Launcher:
        split = "DEV"

        def __call__(self, task_ref: str, install: object, run_id: str, run_dir: Path, timeout: int) -> object:
            calls.append((task_ref, install.fingerprint, run_id, timeout))
            return SimpleNamespace(ok=True, cost_usd=0, run_dir=run_dir, source_fingerprint="start")

    runner = gate.LauncherReplayRunner(lambda request: Launcher(), lambda launcher, view: 1.0)
    request = gate.ReplayRequest({"task_id": "t", "split": "DEV"}, {"systemprompt.md": "Check."},
                                 "candidate", "run-x", tmp_path, gate.GateConfig())
    assert runner(request)["score"] == 1
    assert calls[0][1] == HT.tree_fingerprint(dict(request.tree))


def _job_settings(data: RepoData, stream: Path, tmp_path: Path) -> dict[str, object]:
    from core.user_manifest import new_user_manifest

    rows = [row for row in make_pool(tmp_path / "tasks") if row["split"] == "DEV"]
    manifest = new_user_manifest()
    manifest["assignments"] = [{"group_id": "g-" + row["task_id"], "split": "DEV", "task_ids": [row["task_id"]]}
                               for row in rows]
    path = tmp_path / "manifest.json"
    _json(path, manifest)
    return {"manifests": [str(path)], "task_roots": [str(tmp_path / "tasks")], "stream_roots": [str(stream)]}


def test_scheduler_job_is_evaluation_only_and_budget_refusal_is_insufficient_evidence(data: RepoData, tmp_path: Path) -> None:
    stream = _stream(tmp_path)
    settings = _job_settings(data, stream, tmp_path)
    payload = {"repo": str(data.repo_root), "data_root": str(data.root.parent.parent)}
    before = (data.repo_root / "AGENTS.md").read_bytes()
    result = run_evaluation_job(payload, cap_usd=.01, settings=settings,
                                 runner=lambda _: pytest.fail("over-budget work dispatched"))
    assert result["refused_budget"] > 0 and result["spend_usd"] == 0
    assert result["status"] == "evaluated"  # a budget refusal is resumable evidence, not a failed job
    evidence = result["recommendations"][0]["evidence"]
    assert (evidence["evidence_level"], evidence["state"], evidence["reason"]) == (
        "none", "continuing", "budget_refused_before_first_replay")
    result = run_evaluation_job(payload, cap_usd=10, settings=settings, runner=executor)
    evidence = result["recommendations"][0]["evidence"]
    assert (evidence["evidence_level"], evidence["state"]) == ("non_inferior", "final")
    assert result["gates"][0]["merged"] == "merged"
    # No daily model is configured: the insight is skipped with that note; the pool qualification ran once.
    assert result["gates"][0]["insight"]["note"] == "insight_model_not_configured"
    assert result["gates"][0]["qualification"] == "final"
    assert (data.repo_root / "AGENTS.md").read_bytes() == before


def test_cli_parser_hooks_and_readonly_list(data: RepoData, capsys: pytest.CaptureFixture[str]) -> None:
    from core.recommend_cli import add_gate_commands, add_recommend_commands

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()
    add_gate_commands(sub)
    add_recommend_commands(sub)
    args = parser.parse_args(["recommend", "list", "--repo", str(data.repo_root),
                              "--data-root", str(data.root.parent.parent)])
    assert args.func(args) == 0
    assert json.loads(capsys.readouterr().out) == {"recommendations": []}
    args = parser.parse_args(["gate", "evaluate", "--cap-usd", "1"])
    assert args.cap_usd == 1


def test_configured_production_runner_requires_explicit_opt_in_and_wires_private_paths(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import core.evo_runner
    import core.launcher
    import core.task_adapters

    assert gate.configured_launcher_runner({}, spend_guard=None) is None
    assert gate.configured_launcher_runner({"executor_model": "test/model"}, spend_guard=None) is None
    calls = []
    guard = SimpleNamespace(ledger="scheduler-ledger")

    class Guard:
        ledger = guard.ledger

        def __call__(self, kind: str, run_id: str) -> None:
            calls.append((kind, run_id))

    class Launcher:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs
            self.split = kwargs["split"]
            calls.append(kwargs)

        def __call__(self, task_ref: str, install: object, run_id: str, run_dir: Path, timeout: int) -> object:
            return SimpleNamespace(ok=True, cost_usd=0, run_dir=run_dir, source_fingerprint="start")

    adapter = SimpleNamespace(task="task-view", brief=lambda: "Fix the fixture.", launch="spec-adapter", c10_task_kind="command")
    monkeypatch.setattr(core.task_adapters, "classify_bundle", lambda p: SimpleNamespace(task_type="command"))
    monkeypatch.setattr(core.task_adapters, "load_task_adapter", lambda p: adapter)
    monkeypatch.setattr(core.evo_runner, "_toolchain_for", lambda p: None)
    monkeypatch.setattr(core.evo_runner, "graded_outcome", lambda launcher, view: 1.0)
    monkeypatch.setattr(core.launcher, "JavaOpencodeLauncher", Launcher)
    runner = gate.configured_launcher_runner({"replay_enabled": True, "executor_model": "test/model"}, spend_guard=Guard())
    request = gate.ReplayRequest({"task_id": "x", "split": "DEV", "bundle": str(tmp_path / "bundle")},
                                 {"systemprompt.md": "Check."}, "candidate", "run-real-seam", tmp_path / "local", gate.GateConfig())
    assert runner(request)["score"] == 1.0
    constructed = next(c for c in calls if isinstance(c, dict))
    assert constructed["ledger"] == "scheduler-ledger"
    assert constructed["hidden_log_dir"].is_relative_to(request.run_dir)
    assert constructed["baseline_cache_dir"].is_relative_to(request.run_dir)
    assert constructed["workspace_root"].is_relative_to(request.run_dir)
    assert constructed["c10_enabled"] is False
