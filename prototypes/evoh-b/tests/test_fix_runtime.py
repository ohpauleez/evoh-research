"""P2 remediation (improve-daily-fixes.md §4 P2): sidecar speed, protocol, persistence and reload.

No provider, OpenCode process or scheduler daemon is used. Repositories are real directories (git
where identity matters); restarts are simulated the way a crash looks to the next sidecar: a new
`SidecarApp` over the same data root, without flushing or closing the old one.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import select
import statistics
import subprocess
import threading
import time

from hypothesis import given, settings as hsettings, strategies as st
import pytest

from core import session_journal
from core import executor_state as ES
from core.daily import RepoData, _append_jsonl, capture_split
from core.memory_backend import ExplicitStoreBackend
from core.qualify_p import feature_health_failures
from core.records import BitemporalEnvelope, EvidenceClass, LessonRevision, RecordStatus, SignalStatus, SourcePointer, SplitKind
from core.sidecar import PROTOCOL_VERSION, RpcError, SidecarApp, StdioServer

NOW = time.time()
SECRET = b"p2-runtime-secret"
# pytest's own summary lines (Belief needs the runner's format, not a bare count).
PYTEST_FAIL = ("FAILED tests/test_parser.py::test_strip - AssertionError: assert ' a' == 'a'\n"
               "========================= 1 failed, 2 passed in 0.12s =========================")
PYTEST_PASS = "============================== 3 passed in 0.10s =============================="
SLOW = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="10,000-file benchmark (EVOH_SKIP_SLOW=1)")


@pytest.fixture
def apps():
    made: list[SidecarApp] = []
    yield made
    for app in made:
        app.close()
        thread = getattr(app, "_foreground_thread", None)
        if thread is not None:
            thread.join(2)
        worker = getattr(app, "_distill_worker", None)
        if worker is not None:
            worker.join(5)


def make_repo(tmp_path: Path, profile: str = "evoh-views", *, cap: float = 0.0) -> Path:
    repo = tmp_path / "repo"
    if not repo.exists():
        (repo / ".evoh").mkdir(parents=True)
        (repo / "src").mkdir()
        (repo / "src/parser.py").write_text("def parse(s):\n    return s\n")
        (repo / "pyproject.toml").write_text("[project]\nname = 'p2'\n")
    (repo / ".evoh/config.toml").write_text(
        f'[daily]\nprofile="{profile}"\ncapture=true\ndistill_cap_usd_per_day={cap}\nidle_minutes=30\n')
    return repo


def make_app(tmp_path: Path, apps: list, *, profile: str = "evoh-views", clock=lambda: NOW, **kw) -> SidecarApp:
    repo = make_repo(tmp_path, profile, cap=kw.pop("cap", 0.0))
    secret = tmp_path / "secret"
    secret.write_bytes(SECRET)
    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=secret, clock=clock, **kw)
    apps.append(app)
    return app


def observe(app: SidecarApp, sid: str, n: int, *, command: str = "pytest tests", output: str = PYTEST_FAIL,
            exit_code: int = 1) -> dict:
    return app.handle("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:call{n}", "at": NOW + n, "tool": "bash",
                                          "status": "completed", "input": {"command": command, "description": "run tests"},
                                          "output": output, "metadata": {"exit": exit_code}})


def seed(backend: ExplicitStoreBackend, scope: str, rid: str, *, cue: str = "parser tests", procedure: str = "Run pytest for the parser.") -> None:
    pointer = SourcePointer(f"check:{rid}", "event", EvidenceClass.T0)
    backend.store.register_pointer(pointer.pointer_id, kind=pointer.kind, evidence_class=pointer.evidence_class)
    backend.store.admit_lesson(LessonRevision(
        envelope=BitemporalEnvelope(id=rid, type="lesson_revision", scope=scope, status=RecordStatus.ADMITTED,
                                    record_time=NOW - 1000, valid_from_commit=None, valid_until_commit=None,
                                    sources=(pointer,), executor_epoch="daily", harness_schema="p2-runtime"),
        cue=cue, procedure=procedure, domain="python", task_type="daily",
        applicability=(("daily_status", "active"), ("grounding", "passing_check"), ("minimum_scope", "full")),
    ))


def dev_sid(data: RepoData) -> str:
    return next(f"ses_{i}" for i in range(2000) if capture_split(SECRET, data.key, f"ses_{i}") == SplitKind.DEV)


def files_under(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


# ---- H7: one fingerprint walk per request, the same digest, fast enough on 10,000 files ------------------------


def _reference_source_state(root, *, hash_since_ns=None, extensions=None, filenames=frozenset(), skip_dirs=None):
    """The pathlib implementation at HEAD f2d3efb + 12-16 (the digest a faster walk must keep)."""
    h = hashlib.sha256()
    count = hashed = 0
    root = Path(root)
    exts = ES._STATE_EXTS if extensions is None else extensions
    skip = ES._STATE_SKIP_DIRS if skip_dirs is None else skip_dirs
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip)
        for fn in sorted(fns):
            if Path(fn).suffix not in exts and fn not in filenames:
                continue
            p = Path(dp) / fn
            try:
                st_ = p.stat()
            except OSError:
                continue
            h.update(f"{p.relative_to(root).as_posix()}\0{st_.st_size}\0{st_.st_mtime_ns}\0{st_.st_ctime_ns}\0{st_.st_ino}\n".encode())
            if hash_since_ns is not None and st_.st_mtime_ns >= hash_since_ns and hashed + st_.st_size <= ES.MAX_HASHED_BYTES:
                try:
                    h.update(hashlib.sha256(p.read_bytes()).digest())
                    hashed += st_.st_size
                except OSError:
                    pass
            count += 1
            if count >= ES.MAX_STATE_FILES:
                h.update(b"truncated")
                return h.hexdigest()[:16]
    return h.hexdigest()[:16]


def test_fast_fingerprint_keeps_the_digest_on_awkward_trees(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    for rel in ("a.py", "b/c.py", "b/d/e.java", "b/d/pom.xml", ".hidden.py", "noext", "x.", "..py", "Makefile",
                "node_modules/skip.py", "target/skip.java", "z/y/x/w.ts", "src/b.test.tsx", "src/b/index.tsx"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(rel)
    (root / "link.py").symlink_to(root / "a.py")
    (root / "linkdir").symlink_to(root / "b", target_is_directory=True)
    (root / "dangling.py").symlink_to(root / "missing.py")
    kw = dict(extensions=frozenset({".py", ".java", ".xml", ".ts", ".tsx"}), filenames=frozenset({"Makefile"}),
              skip_dirs=frozenset({"node_modules", "target"}))
    for since in (None, 0, time.time_ns() + 10**12):
        assert ES.source_state(root, hash_since_ns=since, **kw) == _reference_source_state(root, hash_since_ns=since, **kw)
    assert ES.source_state(root) == _reference_source_state(root)
    monkeypatch.setattr(ES, "MAX_STATE_FILES", 3)
    assert ES.source_state(root, **kw) == _reference_source_state(root, **kw)


def test_each_request_walks_the_workspace_once(tmp_path, apps, monkeypatch):
    calls: list[int] = []
    real = ES.profile_source_state
    monkeypatch.setattr("core.sidecar.profile_source_state", lambda *a, **k: calls.append(1) or real(*a, **k))
    app = make_app(tmp_path, apps, profile="evoh-views")
    sid = "ses_walk"
    for name, fn in (("open", lambda: app.handle("session.open", {"sessionID": sid})),
                     ("render1", lambda: app.handle("session.render", {"sessionID": sid, "turn": 1, "firstUserText": "fix parser"})),
                     ("observe", lambda: observe(app, sid, 1)),
                     ("render2", lambda: app.handle("session.render", {"sessionID": sid, "turn": 2})),
                     ("activity", lambda: app.handle("session.activity", {"sessionID": sid, "active": True})),
                     ("commit", lambda: app.handle("session.verb", {"sessionID": sid, "name": "evoh_commit",
                                                                     "args": {"subgoal": "fix", "description": "Fix", "status": "active"}}))):
        calls.clear()
        fn()
        assert len(calls) == 1, (name, len(calls))
    # An edit between requests is still seen: the memo never outlives its request.
    before = app.sessions[sid].belief_status("tests")
    (app.directory / "src/parser.py").write_text("def parse(s):\n    return s.strip()\n")
    assert before[0] == SignalStatus.FAILED and app.sessions[sid].belief_status("tests")[0] == SignalStatus.STALE


@SLOW
def test_benchmark_10000_files_observe_and_first_render(tmp_path, apps):
    """H7 acceptance: observe < 300 ms, first render < 1 s with memory disabled (reviewer: 750 ms / 1,132 ms)."""
    repo = make_repo(tmp_path, "evoh-views")
    for i in range(10_000):
        d = repo / "src" / f"pkg{i // 100:03d}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"mod{i:05d}.py").write_text(f"def f{i}():\n    return {i}\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=p2@example.invalid", "-c", "user.name=p2", "commit", "-qm", "init"], check=True)
    app = make_app(tmp_path, apps, profile="evoh-views", clock=time.time)
    sid = "ses_bench"

    def timed(method, params):
        t0 = time.perf_counter()
        app.handle(method, params)
        return time.perf_counter() - t0

    opened = timed("session.open", {"sessionID": sid})
    render1 = timed("session.render", {"sessionID": sid, "turn": 1, "firstUserText": "fix the parser", "composition": {"userChars": 40}})
    observes = [timed("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:{i}", "at": time.time() * 1000, "tool": "bash",
                                          "status": "completed", "input": {"command": "pytest"}, "output": PYTEST_FAIL,
                                          "metadata": {"exit": 1}}) for i in range(7)]
    activity = statistics.median(timed("session.activity", {"sessionID": sid, "active": True}) for _ in range(5))
    later = statistics.median(timed("session.render", {"sessionID": sid, "turn": 2 + i}) for i in range(5))
    timings = {"open": opened, "render1": render1, "observe_median": statistics.median(observes), "observe_max": max(observes),
               "activity": activity, "render": later}
    print("P2 benchmark (s):", json.dumps({k: round(v, 4) for k, v in timings.items()}))
    assert timings["observe_median"] < 0.3 and timings["observe_max"] < 0.6, timings
    assert render1 < 1.0, timings


# ---- A2 / P2-M1: journaled persistence, restart, crash points ---------------------------------------------------


def session_files(app: SidecarApp, sid: str) -> tuple[Path, Path]:
    snapshot = app.data.session_path(sid)
    return snapshot, session_journal.journal_path(snapshot)


def full_session(app: SidecarApp, sid: str) -> None:
    app.handle("session.open", {"sessionID": sid})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_commit", "args": {"subgoal": "fix", "description": "Fix parser", "status": "active"}})
    observe(app, sid, 1)
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "parser", "text": "Run focused tests first"}})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_recall", "args": {"query": "parser"}})
    app.handle("session.render", {"sessionID": sid, "turn": 1, "firstUserText": "fix parser"})


@pytest.fixture
def no_background_fold(monkeypatch):
    """Keep journal entries unfolded for the test's duration (a crash before the background fold)."""
    monkeypatch.setattr("core.sidecar.FLUSH_DELAY_S", 3600.0)


def test_restart_before_any_fold_keeps_belief_subgoals_notes_exposures_and_events(tmp_path, apps, no_background_fold):
    app = make_app(tmp_path, apps, profile="evoh-full")
    sid = "ses_restart"
    full_session(app, sid)
    snapshot, journal = session_files(app, sid)
    assert len(session_journal._read_entries(journal)) >= 5  # the changes live in the journal, not yet folded
    before = app.sessions[sid].to_state()
    # Another process (status, distill, the stream runner) reads the same record.
    record = app.data.load_session(sid)
    assert record["executor_state"]["notes"] and record["first_user_query"] == "fix parser"
    reopened = make_app(tmp_path, apps, profile="evoh-full")
    reopened.handle("session.open", {"sessionID": sid})
    assert reopened.sessions[sid].to_state() == before
    assert reopened.sessions[sid].belief_status("tests")[0] == SignalStatus.FAILED
    assert reopened.meta[sid]["first_user_query"] == "fix parser" and reopened.sessions[sid].exposures
    reopened.handle("session.verb", {"sessionID": sid, "name": "evoh_commit", "args": {"subgoal": "fix", "status": "claimed"}})
    again = observe(reopened, sid, 1)  # the same tool call again: no new Belief id
    assert again["beliefIds"] == [c["id"] for c in record["latest_observed_event"]["verification"]]
    assert [e["event_id"] for e in reopened.data.observed_events(sid)] == [f"ev:{sid}:call1"]


def test_torn_journal_tail_and_compaction_race_are_consistent(tmp_path, apps, monkeypatch, no_background_fold):
    app = make_app(tmp_path, apps)
    sid = "ses_torn"
    full_session(app, sid)
    snapshot, journal = session_files(app, sid)
    good = app.data.load_session(sid)
    # A writer killed mid-append leaves a torn last line: readers stop before it.
    with journal.open("ab") as fh:
        fh.write(b'{"seq": 999, "ops": [["set", ["first_user_query"], "torn')
    assert app.data.load_session(sid) == good
    # A compaction between a reader's snapshot read and its journal read is detected and re-read.
    real = session_journal._read_entries
    raced = []

    def racing(path):
        if not raced:
            raced.append(1)
            session_journal.compact(snapshot)
        return real(path)

    monkeypatch.setattr(session_journal, "_read_entries", racing)
    assert session_journal.load(snapshot)[0] == good
    monkeypatch.setattr(session_journal, "_read_entries", real)
    assert [r for r in real(journal) if not r.get("base")] == []
    assert json.loads(snapshot.read_text())[session_journal.SEQ_KEY] == app._journal_seq[sid]
    reopened = make_app(tmp_path, apps)
    reopened.handle("session.open", {"sessionID": sid})
    assert reopened.sessions[sid].to_state() == app.sessions[sid].to_state()


def test_capture_status_and_shutdown_fold_the_journal(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    sid = "ses_fold"
    full_session(app, sid)
    snapshot, journal = session_files(app, sid)
    app.handle("session.capture", {"sessionID": sid, "reason": "operator", "messages": [{"role": "user", "text": "fix parser"}]})
    assert [r for r in session_journal._read_entries(journal) if not r.get("base")] == []
    assert json.loads(snapshot.read_text())["notes"]
    observe(app, sid, 2, output=PYTEST_PASS, exit_code=0)
    status = app.handle("session.status", {"sessionID": sid})
    assert status["persistence"]["mode"] == "journal" and status["persistence"]["flush_error"] is None
    assert [r for r in session_journal._read_entries(journal) if not r.get("base")] == []
    observe(app, sid, 3)
    app.close()
    assert [r for r in session_journal._read_entries(journal) if not r.get("base")] == []
    assert json.loads(snapshot.read_text())["latest_observed_event"]["event_id"] == f"ev:{sid}:call3"


def test_journal_and_snapshot_never_hold_a_planted_secret(tmp_path, apps, no_background_fold):
    token = "ghp_" + "Q" * 36
    app = make_app(tmp_path, apps, profile="evoh-full")
    sid = "ses_secret"
    app.handle("session.open", {"sessionID": sid})
    observe(app, sid, 1, command=f"GITHUB_TOKEN={token} pytest", output=f"token={token}\n" + PYTEST_FAIL)
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "auth", "text": f"use {token}"}})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_recall", "args": {"query": f"auth {token}"}})
    app.handle("session.render", {"sessionID": sid, "firstUserText": f"deploy with {token}"})
    snapshot, journal = session_files(app, sid)
    assert journal.is_file()
    for path in files_under(app.data.root):
        assert token.encode() not in path.read_bytes(), path
    app.close()
    for path in files_under(app.data.root):
        assert token.encode() not in path.read_bytes(), path


def test_controlled_runs_write_the_whole_snapshot_at_every_step(tmp_path, apps):
    app = make_app(tmp_path, apps, forced={"profile": "evoh-views", "arm": "hybrid", "persist": True})
    sid = "ses_forced"
    app.handle("session.open", {"sessionID": sid})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "c", "text": "t"}})
    snapshot, journal = session_files(app, sid)
    assert not journal.exists()
    # p_studies._sidecar_session reads exactly this file after the run.
    assert json.loads(snapshot.read_text())["executor_state"]["notes"][0]["text"] == "t"


@hsettings(max_examples=60, deadline=None)
@given(st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=5),
                    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=3), inner, max_size=4),
                    max_leaves=12),
       st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=5),
                    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=3), inner, max_size=4),
                    max_leaves=12))
def test_journal_delta_round_trips(a, b):
    old = {"executor_state": {"telemetry": {"x": a}, "notes": [a]}, "k": a}
    new = {"executor_state": {"telemetry": {"x": b}, "notes": [a, b]}, "k": b, "extra": b}
    containers = frozenset({(), ("executor_state",), ("executor_state", "telemetry")})
    ops = session_journal.delta(old, new, containers=containers)
    assert session_journal.apply_ops(json.loads(json.dumps(old)), json.loads(json.dumps(ops))) == new


def test_saved_record_can_shrink_but_accumulated_evidence_cannot(tmp_path, apps):
    """P2-M1: the old recursive merge never wrote an emptied list back (a dropped memory block stayed)."""
    app = make_app(tmp_path, apps, profile="evoh-memory")
    seed(app.data.backend, app.data.scope, "repo:parser")
    sid = "ses_shrink"
    rendered = app.handle("session.render", {"sessionID": sid, "firstUserText": "parser tests"})
    assert any(b["key"] == "evoh.memory" for b in rendered["blocks"])
    assert app.data.load_session(sid)["executor_state"]["experience_block"]
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "parser", "text": "keep this note"}})
    app.handle("session.set", {"sessionID": sid, "profile": "evoh-views"})
    app.handle("session.render", {"sessionID": sid, "turn": 2})
    saved = app.data.load_session(sid)
    assert saved["executor_state"]["experience_block"] == [] and saved["summary"]["experience_block_ids"] == []
    assert "## Experience" not in app.handle("session.verb", {"sessionID": sid, "name": "evoh_track", "args": {}})["output"]
    assert saved["injected_ids"] == ["repo:parser"]  # exposure evidence is kept
    # An accumulated note missing from memory (e.g. a partial restore) is not dropped from the record.
    app.sessions[sid].notes.clear()
    app.handle("session.activity", {"sessionID": sid, "active": True})
    assert [n["text"] for n in app.data.load_session(sid)["notes"]] == ["keep this note"]


def test_unrestorable_state_is_quarantined_and_the_session_keeps_working(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    sid = "ses_quarantine"
    full_session(app, sid)
    app.close()
    snapshot, _ = session_files(app, sid)
    record = json.loads(snapshot.read_text())
    original_note = record["executor_state"]["notes"][0]["text"]
    record["executor_state"]["entries"][0]["observation"]["status"] = "exploded"  # a schema the code no longer knows
    snapshot.write_text(json.dumps(record))
    reopened = make_app(tmp_path, apps, profile="evoh-views")
    for _ in range(2):  # no request re-raises the restore failure
        rendered = reopened.handle("session.render", {"sessionID": sid, "turn": 2})
        assert rendered["blocks"]
    assert [n["text"] for n in reopened.sessions[sid].notes] == [original_note]
    assert reopened.sessions[sid].exposures and not reopened.sessions[sid].belief_history
    status = reopened.handle("session.status", {"sessionID": sid})
    quarantine = Path(status["restore"]["quarantine"])
    assert status["restore"]["error"] == "ValueError" and quarantine.is_file()
    assert json.loads(quarantine.read_text())["executor_state"]["entries"][0]["observation"]["status"] == "exploded"
    # Kept outside sessions/, so readers of sessions/*.json (the stream runner) never pick it up.
    assert quarantine.parent == reopened.data.root / "quarantine"
    assert [p.name for p in snapshot.parent.glob("*.json")] == [snapshot.name]
    observe(reopened, sid, 2, output=PYTEST_PASS, exit_code=0)
    assert reopened.sessions[sid].belief_status("tests")[0] == SignalStatus.PASSED


def test_controlled_exposures_have_parity_across_a_sidecar_restart(tmp_path, apps):
    """A2 acceptance (stream lane): a restart records the same exposures as an uninterrupted run."""
    results = []
    for restart in (False, True):
        case = tmp_path / f"restart-{restart}"
        store_root = case / "bank"
        bank = ExplicitStoreBackend(store_root)
        seed(bank, "evoh/exec/java", "lesson:parser")
        seed(bank, "evoh/exec/java", "lesson:other", cue="parser fixtures", procedure="Regenerate the parser fixtures.")
        before = {p.relative_to(store_root).as_posix(): p.read_bytes() for p in files_under(store_root)}
        kw = dict(forced={"profile": "evoh-views", "arm": "hybrid", "persist": True, "exec_readonly": True},
                  exec_store=store_root, exec_scope="evoh/exec/java")
        app = make_app(case, apps, **kw)
        sid = "ses_stream"
        app.handle("session.render", {"sessionID": sid, "turn": 1, "firstUserText": "parser tests"})
        app.handle("session.verb", {"sessionID": sid, "name": "evoh_recall", "args": {"query": "parser"}})
        if restart:
            app = make_app(case, apps, **kw)
        app.handle("session.render", {"sessionID": sid, "turn": 2})
        app.handle("session.verb", {"sessionID": sid, "name": "evoh_recall", "args": {"query": "parser fixtures"}})
        saved = json.loads(app.data.session_path(sid).read_text())  # what the stream runner reads
        results.append((saved["injected_ids"], [(e["query"], e["ids"]) for e in saved["exposures"]]))
        assert {p.relative_to(store_root).as_posix(): p.read_bytes() for p in files_under(store_root)} == before
    assert results[0] == results[1] and results[0][0]


# ---- H8 / P2-M3: protocol negotiation over stdio --------------------------------------------------------------


class _Pipe:
    """A StdioServer on OS pipes, read with timeouts (a missing reply fails instead of hanging)."""

    def __init__(self, app_factory):
        r_in, w_in = os.pipe()
        r_out, w_out = os.pipe()
        self.server = StdioServer(app_factory, stdin=os.fdopen(r_in, "r"), stdout=os.fdopen(w_out, "w"))
        self.to = os.fdopen(w_in, "w")
        self._fd = r_out
        self._buf = b""
        self.thread = threading.Thread(target=self.server.serve, daemon=True)
        self.thread.start()
        self.lines: dict = {}

    def send(self, rid, method, params):
        self.to.write(json.dumps({"id": rid, "method": method, "params": params}) + "\n")
        self.to.flush()

    def _line(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self._buf:
            remaining = deadline - time.monotonic()
            assert remaining > 0, "no line from the sidecar in time"
            if select.select([self._fd], [], [], remaining)[0]:
                self._buf += os.read(self._fd, 65536)
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def read(self, rid, timeout=5.0):
        deadline = time.monotonic() + timeout
        while rid not in self.lines:
            msg = self._line(max(0.01, deadline - time.monotonic()))
            self.lines[msg["id"] if "id" in msg else ("call", msg.get("call"))] = msg
        return self.lines.pop(rid)

    def next_call(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while True:
            key = next((k for k in self.lines if isinstance(k, tuple)), None)
            if key is not None:
                return self.lines.pop(key)
            msg = self._line(max(0.01, deadline - time.monotonic()))
            self.lines[msg["id"] if "id" in msg else ("call", msg.get("call"))] = msg

    def close(self):
        self.to.write(json.dumps({"id": 0, "method": "shutdown"}) + "\n")
        self.to.flush()
        self.thread.join(5)


def _factory(tmp_path, profile="evoh-views"):
    repo = make_repo(tmp_path, profile)
    return lambda call: SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret", plugin_call=call)


@pytest.mark.parametrize("hello", [None, {}, {"protocol": 2}])
def test_older_plugins_are_refused_clearly_and_write_no_events(tmp_path, hello):
    pipe = _Pipe(_factory(tmp_path))
    try:
        if hello is not None:
            pipe.send(1, "hello", hello)
            reply = pipe.read(1)["result"]
            assert reply["protocol"] == PROTOCOL_VERSION and reply["pluginAccepted"] is False
            assert "update the plugin" in reply["pluginError"]
        pipe.send(2, "session.observe", {"sessionID": "old", "tool": "bash", "status": "completed",
                                         "input": {"command": "pytest"}, "output": PYTEST_FAIL, "metadata": {"exit": 1}})
        refused = pipe.read(2)
        assert refused["ok"] is False and refused["error"]["code"] == "protocol_mismatch"
        assert "protocol 3" in refused["error"]["message"]
        pipe.send(3, "session.capture", {"sessionID": "old", "reason": "idle", "toolEvents": [{"event_id": "x"}]})
        assert pipe.read(3)["error"]["code"] == "protocol_mismatch"
        assert not list((tmp_path / "data").rglob("events/*.jsonl")) and not list((tmp_path / "data").rglob("captures/*"))
    finally:
        pipe.close()


def test_current_plugin_is_accepted_and_shutdown_folds_journals(tmp_path):
    pipe = _Pipe(_factory(tmp_path))
    pipe.send(1, "hello", {"protocol": PROTOCOL_VERSION, "plugin": "test"})
    assert pipe.read(1)["result"]["pluginAccepted"] is True
    pipe.send(2, "session.observe", {"sessionID": "new", "eventID": "ev:new:c1", "at": NOW * 1000, "tool": "bash", "status": "completed",
                                     "input": {"command": "pytest"}, "output": PYTEST_FAIL, "metadata": {"exit": 1}})
    observed = pipe.read(2)
    assert observed["ok"] and observed["result"]["verification"][0]["status"] == "failed"
    app = pipe.server.app
    pipe.close()
    snapshot, journal = session_files(app, "new")
    assert [r for r in session_journal._read_entries(journal) if not r.get("base")] == []
    assert json.loads(snapshot.read_text())["latest_observed_event"]["event_id"] == "ev:new:c1"


def test_reader_thread_never_waits_for_a_busy_session(tmp_path):
    """While one session's slow call holds its lock, other sessions and reverse-call replies are served."""
    pipe = _Pipe(_factory(tmp_path))
    try:
        pipe.send(1, "hello", {"protocol": PROTOCOL_VERSION})
        pipe.read(1)
        app = pipe.server.app
        for rid, sid in ((2, "busy"), (3, "free")):
            pipe.send(rid, "session.open", {"sessionID": sid})
            pipe.read(rid)
        lock = app.lock_for("busy")
        lock.acquire()  # e.g. an rlm_query or capture of "busy" running on a worker
        try:
            pipe.send(4, "session.render", {"sessionID": "busy", "turn": 1})
            pipe.send(5, "session.render", {"sessionID": "free", "turn": 1})
            assert pipe.read(5, timeout=3)["ok"]
            result: dict = {}
            caller = threading.Thread(target=lambda: result.update(pipe.server.plugin_call("generate", {"x": 1}, 5.0)))
            caller.start()
            call = pipe.next_call()
            assert call["method"] == "generate"
            pipe.to.write(json.dumps({"reply": call["call"], "ok": True, "result": {"text": "hi", "cost": 0.0}}) + "\n")
            pipe.to.flush()
            caller.join(3)
            assert result == {"text": "hi", "cost": 0.0}
            assert 4 not in pipe.lines
        finally:
            lock.release()
        assert pipe.read(4)["ok"]
    finally:
        pipe.close()


def test_qualification_fails_a_views_run_whose_protocol_was_refused():
    clean = {"health": {"renderFailures": 0, "protocolRefusals": 0, "protocolState": "ok", "dailyProtocolError": ""}}
    assert feature_health_failures(clean) == []
    refused = {"health": {"renderFailures": 3, "protocolRefusals": 3, "protocolState": "mismatch",
                          "dailyProtocolError": "EvoH sidecar protocol 2 does not match plugin protocol 3"}}
    assert {f.split("=")[0] for f in feature_health_failures(refused)} == {"renderFailures", "protocolRefusals", "protocolState", "dailyProtocolError"}
    # The 12-16 plugin reported no refusal counter; a missing counter is not a pass.
    assert feature_health_failures({"health": {"renderFailures": 0, "dailyProtocolError": ""}})


# ---- P2-M4: reload without session locks, applied per session ----------------------------------------------------


def test_reload_never_waits_for_a_busy_session_and_applies_at_its_next_request(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views+programs")
    sid = "ses_reload"
    first = app.handle("session.render", {"sessionID": sid, "firstUserText": "find entry points"})
    lock = app.lock_for(sid)
    lock.acquire()
    try:
        from core.programs import SEED_PROGRAMS_DIR
        target = app.directory / ".evoh/programs/locate_entry_points"
        target.mkdir(parents=True)
        for path in (SEED_PROGRAMS_DIR / "locate_entry_points").iterdir():
            if path.suffix in (".md", ".py"):
                (target / path.name).write_bytes(path.read_bytes())
        done = threading.Event()
        threading.Thread(target=lambda: (app.handle("harness.reload", {}), done.set()), daemon=True).start()
        assert done.wait(3), "reload waited for the busy session"
        assert app.meta[sid]["harness_generation"] != app.harness_generation  # not touched while busy
    finally:
        lock.release()
    later = app.handle("session.render", {"sessionID": sid, "turn": 2})
    assert later["harnessGeneration"] == app.harness_generation > first["harnessGeneration"]
    assert any("locate_entry_points" in b["text"] for b in later["blocks"]) and "evoh_program" in later["tools"]


# ---- P2-L1 / L2 / L4 / L6 ---------------------------------------------------------------------------------------


def _distill_app(tmp_path, apps, calls):
    app = make_app(tmp_path, apps, profile="evoh-views", cap=1.0, plugin_call=lambda *_: {"text": '{"lessons": []}', "cost": 0.0},
                   distill_model="evoh-mock/mock-model", clock=time.time)
    app.daily_distill = lambda _params: calls.append(1) or {"distilled": 0}
    return app


def test_operator_capture_queues_distillation_at_once(tmp_path, apps):
    calls: list = []
    app = _distill_app(tmp_path, apps, calls)
    sid = dev_sid(app.data)
    out = app.handle("session.capture", {"sessionID": sid, "reason": "operator", "messages": [{"role": "user", "text": "q"}]})
    assert out["stored"] and out["distill"]["queued"]
    app._distill_worker.join(5)
    assert calls


@pytest.mark.parametrize("cause", ["retries_exhausted", "daily_cap"])
def test_unrunnable_queue_entries_leave_the_queue_so_open_does_not_rescan(tmp_path, apps, cause):
    calls: list = []
    app = _distill_app(tmp_path, apps, calls)
    app.data.ensure()
    sid = "ses_q"
    app.queue_distill(sid, 1, start=False)
    if cause == "retries_exhausted":
        for _ in range(2):
            _append_jsonl(app.data.root / "distill_attempts.jsonl", {"session_id": sid, "revision": 1, "content_hash": "h", "phase": "dispatch"})
    else:
        app.data.record_spend("distill", 1.0)
    app.handle("session.open", {"sessionID": "ses_other"})  # opening starts a drain only for runnable work
    assert not calls and not app.distill_queue_status()["jobs"]
    assert app.distill_queue_status()["last_report"]["dropped"][0]["reason"] == cause


def test_scheduled_distill_key_and_cap_do_not_depend_on_todays_spend(tmp_path, apps, monkeypatch):
    from types import SimpleNamespace
    from core.scheduler import Scheduler

    calls: list = []
    app = _distill_app(tmp_path, apps, calls)
    settings = {"enabled": True, "daily_budgets": {"distill": 1.0}}
    monkeypatch.setattr("core.config.load_config", lambda **_: SimpleNamespace(section=lambda _: settings))
    seen = []
    monkeypatch.setattr(Scheduler, "enqueue", lambda self, kind, payload, cap_usd, **kw: seen.append((cap_usd, kw["idempotency_key"])) or {"id": "j"})
    app.data.ensure()
    app.queue_distill("ses_k", 1, start=False)
    app.start_background_distill()
    app.data.record_spend("distill", .8)  # the old cap (today's remaining $0.20) would name a different job
    app.start_background_distill()
    assert len(seen) == 2 and seen[0] == seen[1] and seen[0][0] == .25 and not calls


def test_controlled_runs_never_read_the_users_scheduler_config(tmp_path, apps, monkeypatch):
    app = make_app(tmp_path, apps, forced={"profile": "evoh-views", "capture": True, "persist": True},
                   plugin_call=lambda *_: {"text": "{}", "cost": 0.0}, distill_model="evoh-mock/mock-model")
    app.config = replace(app.config, distill_cap_usd_per_day=1.0)
    monkeypatch.setattr("core.config.load_config", lambda **_: pytest.fail("controlled runs must not load user config"))
    assert app._schedule_distill() is False


def test_status_survives_a_corrupt_scheduler_queue_and_distill_queue(tmp_path, apps):
    app = make_app(tmp_path, apps)
    app.handle("session.open", {"sessionID": "s"})
    scheduler = tmp_path / "data/scheduler"
    scheduler.mkdir(parents=True, exist_ok=True)
    (scheduler / "queue.json").write_text("{not json")
    (app.data.root / "distill_queue.json").write_text("[truncated")
    status = app.handle("session.status", {"sessionID": "s"})
    assert status["settings"]["profile"] == "evoh-views"
    assert status["distillQueue"]["jobs"] == [] and status["distillQueue"]["error"]
    assert isinstance(status["scheduler"], dict)  # an error row or a status, never an exception


def test_c10_advisory_only_when_the_harness_is_applied(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    policies = app.directory / ".evoh/policies"
    policies.mkdir(parents=True)
    (policies / "c10_work.json").write_text(json.dumps({"required_checks": [{"kind": "compile"}]}))
    rendered = app.handle("session.render", {"sessionID": "s", "firstUserText": "fix"})
    assert not any(b["key"] == "evoh.c10" or "C10 required checks" in b["text"] for b in rendered["blocks"])
    matrix = {c["component"]: c["status"] for c in app.handle("session.status", {"sessionID": "s"})["capabilities"]["components"]}
    assert matrix["C10"] == "inactive"


def test_render_heartbeat_is_debounced_but_state_changes_publish(tmp_path, apps, monkeypatch):
    published = []
    import core.daily_runtime as runtime
    real = runtime.foreground_activity
    monkeypatch.setattr(runtime, "foreground_activity", lambda app, params: published.append(dict(params)) or real(app, params))
    app = make_app(tmp_path, apps, profile="evoh-views")
    for turn in range(1, 6):
        app.handle("session.render", {"sessionID": "s", "turn": turn, "firstUserText": "fix"})
    assert len(published) == 1  # open; the four later renders reuse the fresh active heartbeat
    app.handle("session.activity", {"sessionID": "s"})  # idle: a state change always publishes
    app.handle("session.render", {"sessionID": "s", "turn": 6})
    assert [p.get("active") for p in published] == [True, None, True]
    app._heartbeat_at["s"] -= 60  # stale debounce window: publish again
    app.handle("session.render", {"sessionID": "s", "turn": 7})
    assert len(published) == 4


def test_render_and_open_report_tools_and_generation_for_the_plugin(tmp_path, apps):
    app = make_app(tmp_path, apps, profile="evoh-views")
    opened = app.handle("session.open", {"sessionID": "s"})
    rendered = app.handle("session.render", {"sessionID": "s", "firstUserText": "fix"})
    assert opened["tools"] == rendered["tools"] and opened["harnessGeneration"] == rendered["harnessGeneration"] == 0
    with pytest.raises(RpcError):
        make_app(tmp_path / "f", apps, forced={"profile": "evoh-views"}).handle("harness.reload", {})


# ---- Follow-up: saved tool output is per session (with P3's loader restriction) ------------------------------


def _saved_outputs(tmp_path, monkeypatch):
    """OpenCode's own layout under XDG_DATA_HOME: opencode/shell/<hash>/sh_<id>.out (recorded runs show it)."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    shell = tmp_path / "xdg/opencode/shell/8292a88e0b71"
    shell.mkdir(parents=True)
    own, other = shell / "sh_own.out", shell / "sh_other.out"
    own.write_text("".join(f"[INFO] step {i}\n" for i in range(3000)) + "[ERROR] parser index 17 out of range\n")
    other.write_text("another session's (or repository's) build log\n")
    outside = tmp_path / "elsewhere.out"
    outside.write_text("not saved tool output\n")
    marker = (f"[INFO] step 0\n\n[lines 211-2900 of 3001 cut (92 KB); full output saved to {own}]\n\n"
              f"[ERROR] parser index 17 out of range\n[full output saved to {outside}]")
    return own, other, outside, marker


def test_rlm_reads_only_this_sessions_saved_output_and_keeps_it_across_restart(tmp_path, apps, monkeypatch):
    from core.rlm_tool import load_sources

    own, other, outside, marker = _saved_outputs(tmp_path, monkeypatch)
    seen = []
    monkeypatch.setattr("core.rlm_tool.run_rlm_query", lambda **kw: seen.append(kw["saved_outputs"]) or
                        {"ok": True, "status": "complete", "answer": "line 3001", "cost_usd": 0.0})
    kw = dict(profile="evoh-full", plugin_call=lambda *_: {"text": "", "cost": 0.0})
    app = make_app(tmp_path, apps, **kw)
    sid = "ses_saved"
    observe(app, sid, 1, command="mvn -q test", output=marker)
    app.handle("rlm.query", {"sessionID": sid, "question": "Which error?", "sources": [str(own)]})
    assert seen == [[str(own)]]
    files, omitted = load_sources([str(own), str(other)], app.directory, saved_outputs=seen[0])
    assert list(files) == [str(own.resolve())] and any("another session" in o for o in omitted)
    reopened = make_app(tmp_path, apps, **kw)
    reopened.handle("rlm.query", {"sessionID": sid, "question": "Which error?", "sources": [str(own)]})
    assert seen[-1] == [str(own)]
    # Another session of the same repository gets none of it.
    reopened.handle("rlm.query", {"sessionID": "ses_other", "question": "Which error?", "sources": [str(own)]})
    assert seen[-1] == []
    assert reopened.handle("session.status", {"sessionID": sid})["savedOutputs"] == 1


def test_code_mode_sources_follow_the_same_saved_output_rule(tmp_path, apps, monkeypatch):
    own, other, _outside, marker = _saved_outputs(tmp_path, monkeypatch)
    app = make_app(tmp_path, apps, forced={"profile": "evoh-views", "codemode_sources": True, "persist": True})
    sid = "ses_codemode"
    # The plugin also passes the paths it read from the full result (the marker can be cut from `output`).
    app.handle("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:1", "at": NOW, "tool": "bash", "status": "completed",
                                   "input": {"command": "mvn -q test"}, "output": "[INFO] step 0\n...", "metadata": {"exit": 1},
                                   "savedOutputs": [str(own), str(_outside)]})
    loaded = app.handle("sources.load", {"sessionID": sid, "sources": [str(own), str(other)]})
    assert list(loaded["files"]) == [str(own.resolve())]
    assert any("another session" in o for o in loaded["omitted"])
    assert json.loads(app.data.session_path(sid).read_text())["saved_outputs"] == [str(own)]


# ---- Follow-up: records with P3's field-level redaction drops -------------------------------------------------


def test_field_level_redaction_drops_are_journaled_reported_and_restorable(tmp_path, apps, monkeypatch, no_background_fold):
    from core.redaction import Redactor

    real = Redactor.redact_text

    def failing(self, text, *args, **kwargs):
        if "UNREDACTABLE" in text:  # a detector failure on one value
            raise RuntimeError("detector bug")
        return real(self, text, *args, **kwargs)

    monkeypatch.setattr(Redactor, "redact_text", failing)
    app = make_app(tmp_path, apps, profile="evoh-views")
    sid = "ses_drop"
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "kept", "text": "Run the parser tests first"}})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "lost", "text": "UNREDACTABLE value"}})
    observe(app, sid, 1)
    snapshot, journal = session_files(app, sid)
    assert journal.is_file()
    for path in files_under(app.data.root):
        assert b"UNREDACTABLE" not in path.read_bytes(), path
    saved = app.data.load_session(sid)
    assert saved["redaction_drop"] is True and saved["redaction_dropped_fields"] >= 1
    assert "Run the parser tests first" in json.dumps(saved["notes"])
    status = app.handle("session.status", {"sessionID": sid})
    assert status["redaction"]["dropped"] is True and status["redaction"]["dropped_fields"] >= 1
    reopened = make_app(tmp_path, apps, profile="evoh-views")
    reopened.handle("session.open", {"sessionID": sid})
    assert reopened.sessions[sid].belief_status("tests")[0] == SignalStatus.FAILED
    assert reopened.handle("session.status", {"sessionID": sid})["redaction"]["dropped"] is True


def test_a_record_with_dropped_fields_still_opens(tmp_path, apps):
    """P3's fallback keeps what it can redact; missing or reshaped fields must not break the session."""
    app = make_app(tmp_path, apps, profile="evoh-views")
    sid = "ses_partial"
    full_session(app, sid)
    app.close()
    snapshot, _ = session_files(app, sid)
    record = json.loads(snapshot.read_text())
    for key in ("injected_ids", "opened_at", "first_user_query"):
        record.pop(key, None)
    record["rlm_turns"] = {"schema": "evoh.redaction_drop/v1", "redaction_drop": True}
    record["session_blocks"] = [{"key": "evoh.memory"}]  # a block whose other fields were dropped
    record["executor_state"]["entries"][0].pop("observation")
    record.update(redaction_drop=True, redaction_dropped_fields=6)
    snapshot.write_text(json.dumps(record))
    reopened = make_app(tmp_path, apps, profile="evoh-views")
    assert reopened.handle("session.render", {"sessionID": sid, "turn": 2})["blocks"]
    status = reopened.handle("session.status", {"sessionID": sid})
    assert status["restore"]["error"] == "KeyError" and status["redaction"] == {"dropped": True, "dropped_fields": 6}
    assert [n["text"] for n in reopened.sessions[sid].notes] == ["Run focused tests first"]


# ---- Follow-up: call times reach Belief, so quiet Maven runs are counted from fresh reports (P4 S1) --------------


@pytest.mark.parametrize("tests,offset,send_times,status,summary", [
    (0, 0.5, True, "inconclusive", "no tests executed"),   # fresh report: nothing ran
    (3, 0.5, True, "passed", "3 passed"),                  # fresh report with a positive count
    (0, -600, True, "passed", "exit 0 (quiet build"),      # a stale report (earlier build) is ignored
    (0, 0.5, False, "passed", "exit 0 (quiet build"),      # without times only the exit-0 rule applies
])
def test_quiet_maven_observe_is_counted_from_reports_written_during_the_call(tmp_path, apps, tests, offset, send_times, status, summary):
    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True)
    (repo / ".evoh/config.toml").write_text('[daily]\nprofile="evoh-views"\ncapture=true\ndistill_cap_usd_per_day=0.0\n')
    (repo / "pom.xml").write_text("<project><modelVersion>4.0.0</modelVersion><groupId>e</groupId><artifactId>p</artifactId>"
                                  "<version>1</version></project>\n")
    (repo / "src/test/java/com/example").mkdir(parents=True)
    (repo / "src/test/java/com/example/ParserTest.java").write_text("class ParserTest {}\n")
    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret", clock=time.time)
    apps.append(app)
    started = time.time() - 5
    report = repo / "target/surefire-reports/TEST-com.example.ParserTest.xml"
    report.parent.mkdir(parents=True)
    report.write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                      f'<testsuite name="com.example.ParserTest" time="0.04" tests="{tests}" errors="0" skipped="0" failures="0">\n'
                      + "".join(f'  <testcase name="t{i}" classname="com.example.ParserTest" time="0.01"/>\n' for i in range(tests))
                      + "</testsuite>\n")
    os.utime(report, (started + offset, started + offset))
    times = {"startedAt": started * 1000, "endedAt": (started + 1) * 1000} if send_times else {}
    observed = app.handle("session.observe", {"sessionID": "ses_mvn", "eventID": "ev:ses_mvn:c1", "at": (started + 1) * 1000,
                                              "tool": "bash", "status": "completed", "input": {"command": "mvn -q test"},
                                              "output": "", "metadata": {"exit": 0}, **times})
    check = next(c for c in observed["verification"] if c["kind"] == "tests")
    assert check["status"] == status and summary in check["summary"], check


def test_call_times_are_validated():
    from core.sidecar import _call_times

    assert _call_times({"startedAt": 1_765_000_000_000, "endedAt": 1_765_000_002_500}) == (1_765_000_000.0, 1_765_000_002.5)
    assert _call_times({"startedAt": 1_765_000_000.5}) == (1_765_000_000.5, None)
    assert _call_times({"startedAt": 1_765_000_009_000, "endedAt": 1_765_000_000_000}) == (None, None)  # inverted
    assert _call_times({"startedAt": True, "endedAt": float("nan")}) == (None, None)
    assert _call_times({"endedAt": 1_765_000_000_000}) == (None, None)  # an end without a start bounds nothing


def test_capped_queue_marks_unchanged_revisions_done_and_drops_only_model_work(tmp_path, apps):
    """Under a spent cap, a revision with its session's last distilled content costs nothing: it is marked done
    (as distill_pending's `skipped_unchanged`), never dropped; one that needs a model call is dropped."""
    from core.daily import _read_jsonl, capture_session, content_hash, distill_pending

    calls: list = []
    app = _distill_app(tmp_path, apps, calls)
    data = app.data
    data.ensure()
    sid = dev_sid(data)
    body = {"session_id": sid, "messages": [{"role": "user", "text": "fix the parser", "at": 1}],
            "tool_events": [{"event_id": "ev:1", "tool": "bash", "input": {"command": "pytest"}, "at": 2,
                             "verification": [{"id": "belief:tests:1", "kind": "tests", "status": "passed", "summary": "3 passed",
                                               "scope": "full", "trusted": False, "coverage": "all"}]}],
            "notes": [], "state_summary": {"session_id": sid, "belief": {"tests": "passed"}}}
    capture_session(data, sid, body, reason="operator", secret=SECRET, now=NOW)
    first = distill_pending(data, lambda *_: ('{"lessons": []}', 0.0), cap_usd_per_day=1.0, now=NOW + 1)
    assert first["distilled"] == 1
    # The same session captured again with nothing new (only the live Belief summary moved).
    capture_session(data, sid, {**body, "state_summary": {"session_id": sid, "belief": {"tests": "stale"}}},
                    reason="operator", secret=SECRET, now=NOW + 2)
    # Pin the repository's ledger clock to this test's timeline: the spend below and the sidecar's "today" check
    # (`spend_on_day` without a day) then agree with the NOW-based passes even if the suite crosses a UTC midnight.
    data.clock = lambda: NOW + 4
    data.record_spend("distill", 1.0)  # today's cap is spent
    app.queue_distill(sid, 2, start=False)
    changed = "ses_changed"
    while capture_split(SECRET, data.key, changed) != SplitKind.DEV:
        changed += "x"
    capture_session(data, changed, {**body, "session_id": changed, "notes": [{"note_id": f"note:{changed}:1", "cue": "c", "text": "new"}]},
                    reason="operator", secret=SECRET, now=NOW + 3)
    app.queue_distill(changed, 1, start=False)
    app.start_background_distill()
    rows = _read_jsonl(data.root / "distilled.jsonl")
    assert rows[-1]["session_id"] == sid and rows[-1]["revision"] == 2 and rows[-1]["same_content_as_revision"] == 1
    assert rows[-1]["content_hash"] == rows[0]["content_hash"] == content_hash(data.read_capture(data.capture_revisions(sid)[-1])["payload"])
    dropped = app.distill_queue_status()["last_report"]["dropped"]
    assert [(d["session_id"], d["reason"]) for d in dropped] == [(changed, "daily_cap")]
    assert not app.distill_queue_status()["jobs"] and not calls
    # distill_pending agrees: nothing left to do for the unchanged revision.
    assert distill_pending(data, lambda *_: pytest.fail("no model call"), cap_usd_per_day=1.0, now=NOW + 4,
                           clock=lambda: NOW + 4)["skipped_done"] >= 1
