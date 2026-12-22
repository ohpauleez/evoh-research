"""P1 remediation (improve-daily-fixes.md §4, P1): distillation, revisions and grounding.

Sessions are driven through a real `SidecarApp` with plugin-shaped `session.observe` / `session.capture`
requests and realistic pytest output, so the check dicts are the ones the sidecar really produces. The
distiller is a mock; no provider, network, held-out bundle or recorded data is used.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import pytest

from core.b2_library import LessonCandidate
from core.daily import (
    MAX_TRANSCRIPT_CHARS,
    RepoData,
    capture_session,
    capture_split,
    distill_pending,
    lesson_grounding,
    render_transcript,
    status,
)
from core.records import EvidenceChannels, SplitKind
from core.sidecar import SidecarApp

NOW = time.time()
SECRET = b"fix-learning-zero-cost-secret"


# --------------------------------------------------------------------------------------------------
# Realistic session material
# --------------------------------------------------------------------------------------------------


def _header(collected: int) -> list[str]:
    return ["============================= test session starts ==============================",
            "platform linux -- Python 3.12.3, pytest-8.3.3, pluggy-1.5.0",
            "rootdir: /home/dev/parser", "configfile: pyproject.toml", f"collected {collected} items", ""]


def pytest_failure(names: list[str], passed: int, *, module: str = "tests/test_parser.py", seconds: float = 0.52) -> str:
    lines = _header(passed + len(names))
    lines += [f"{module} " + "." * passed + "F" * len(names) + "                                   [100%]", "",
              "=================================== FAILURES ==================================="]
    for n, name in enumerate(names):
        lines += [f"{'_' * 28} {name} {'_' * 28}", "", f"    def {name}():",
                  f'        tree = parse("[{n},[{n + 1},[{n + 2}]]]")',
                  f">       assert tree == [{n}, [{n + 1}, [{n + 2}]]]",
                  f"E       AssertionError: assert [{n}, {n + 1}, {n + 2}] == [{n}, [{n + 1}, [{n + 2}]]]",
                  "E         At index 1 diff: 1 != [1, [2]]",
                  "E         Full diff:",
                  f"E         - [{n}, [{n + 1}, [{n + 2}]]]",
                  f"E         + [{n}, {n + 1}, {n + 2}]", ""]
        for depth in range(4):
            lines += [f"src/parser.py:{40 + depth * 7}: in _parse_value",
                      f"    return _parse_list(tokens, depth={depth})",
                      f"src/parser.py:{61 + depth * 5}: in _parse_list",
                      "    items.extend(_parse_value(tokens, depth + 1))"]
        lines += [f"{module}:{12 + n * 9}: AssertionError"]
    lines += ["=========================== short test summary info ============================"]
    lines += [f"FAILED {module}::{name} - AssertionError: assert ..." for name in names]
    lines += [f"========================= {len(names)} failed, {passed} passed in {seconds:.2f}s ========================="]
    return "\n".join(lines) + "\n"


def pytest_pass(count: int = 12, *, module: str = "tests/test_parser.py") -> str:
    return "\n".join(_header(count) + [f"{module} " + "." * count + "                                        [100%]", "",
                                       f"============================== {count} passed in 0.41s =============================="]) + "\n"


class Live:
    """One repository with a real sidecar; the clock is advanced explicitly."""

    def __init__(self, tmp_path: Path, *, git: bool = False) -> None:
        # The live clock starts at the wall clock when the repository is made (not at import): parts of the sidecar
        # stamp operator actions with the wall clock, and a long suite must not open a gap between the two.
        self.t = time.time()
        self.repo = tmp_path / "repo"
        (self.repo / ".evoh").mkdir(parents=True)
        (self.repo / ".evoh/config.toml").write_text(
            '[daily]\nprofile="evoh-full"\ncapture=true\ndistill_cap_usd_per_day=0.0\nidle_minutes=30\n')
        (self.repo / "src").mkdir()
        (self.repo / "src/parser.py").write_text("def parse(text):\n    return []\n")
        (self.repo / "src/cli.py").write_text("def main():\n    return 0\n")
        if git:
            self.git("init", "-q")
            self.git("add", ".")
            self.commit("start")
        self.secret_path = tmp_path / "secret"
        self.secret_path.write_bytes(SECRET)
        self.app = SidecarApp(directory=self.repo, data_root=tmp_path / "data", secret_path=self.secret_path,
                              clock=lambda: self.t)
        self.data = self.app.data
        self.calls: dict[str, int] = {}

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=P1 Test", "-c", "user.email=p1@example.invalid",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def dev_sid(self, offset: int = 0) -> str:
        return next(f"ses_{i:04d}" for i in range(offset, offset + 2000)
                    if capture_split(SECRET, self.data.key, f"ses_{i:04d}") == SplitKind.DEV)

    def tick(self, seconds: float = 30) -> float:
        self.t += seconds
        return self.t

    def _call(self, sid: str) -> str:
        self.calls[sid] = self.calls.get(sid, 0) + 1
        return f"ev:{sid}:call_{self.calls[sid]:03d}"

    def run(self, sid: str, command: str, output: str, exit_code: int) -> str:
        eid = self._call(sid)
        res = self.app.handle("session.observe", {
            "sessionID": sid, "eventID": eid, "at": int(self.t * 1000), "tool": "bash", "status": "completed",
            "input": {"command": command, "description": "Run the tests"}, "output": output,
            "metadata": {"exit": exit_code, "description": "Run the tests", "truncated": False}})
        assert res["verification"], res
        self.tick()
        return eid

    def edit(self, sid: str, path: str, text: str) -> str:
        eid = self._call(sid)
        (self.repo / path).write_text(text)
        self.app.handle("session.observe", {
            "sessionID": sid, "eventID": eid, "at": int(self.t * 1000), "tool": "edit", "status": "completed",
            "input": {"filePath": str(self.repo / path), "oldString": "x", "newString": "y"},
            "output": "Edit applied successfully.", "metadata": {"diagnostics": {}}})
        self.tick()
        return eid

    def note(self, sid: str, cue: str, text: str) -> str:
        self.app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": cue, "text": text}})
        self.tick()
        return f"note:{sid}:{len(self.app.sessions[sid].notes)}"

    def capture(self, sid: str, messages: list[dict], *, reason: str = "idle", head: str | None = None) -> dict:
        self.tick(1800)
        res = self.app.handle("session.capture", {"sessionID": sid, "reason": reason, "messages": messages,
                                                  "toolEvents": [], "headCommit": head})
        assert res["stored"], res
        return res

    def msg(self, role: str, text: str) -> dict:
        ms = int(self.t * 1000)
        self.tick(5)
        if role == "user":
            return {"role": "user", "text": text, "time": {"created": ms}}
        return {"role": "assistant", "text": text, "time": {"created": ms, "completed": ms + 4000}, "tools": [],
                "cost": 0, "tokens": {"input": 900, "output": 120}, "finish": "stop"}


class Distiller:
    """Mock distiller. `respond(user_prompt)` returns the response object for one call."""

    def __init__(self, respond) -> None:
        self.respond = respond
        self.prompts: list[str] = []

    def __call__(self, system: str, user: str):
        self.prompts.append(user)
        return json.dumps(self.respond(user)), 0.0


def lessons(lst: list[dict], retire: list[str] | None = None):
    return lambda _user: {"lessons": lst, **({"retire": retire} if retire is not None else {})}


def prior_lessons(user: str) -> list[dict]:
    return json.loads(user.rsplit("[PRIOR REVISION LESSONS] ", 1)[1].splitlines()[0])


def distill(data: RepoData, model, *, at: float, **kw):
    return distill_pending(data, model, cap_usd_per_day=kw.pop("cap", 5.0), now=at, **kw)


def heads(data: RepoData) -> dict[str, object]:
    return {l.cue: l for l in data.backend.store.list_lessons(scope=data.scope)}


def retrieved(data: RepoData, query: str, at: float) -> set[str]:
    return {x.cue for x in data.backend.retrieve_as_of(query, scopes=[data.scope], as_of_time=at)}


@pytest.fixture
def live(tmp_path):
    made: list[Live] = []

    def make(**kw) -> Live:
        made.append(Live(tmp_path / f"live{len(made)}", **kw))
        return made[-1]

    yield make
    for item in made:
        stop = getattr(item.app, "_foreground_stop", None)
        if stop is not None:
            stop.set()
        thread = getattr(item.app, "_foreground_thread", None)
        if thread is not None:
            thread.join(2)


def grounded_session(lv: Live, sid: str) -> tuple[str, str]:
    """A session that fails once, is fixed and then passes the full suite (a recovery)."""
    lv.app.handle("session.open", {"sessionID": sid})
    fail = lv.run(sid, "pytest", pytest_failure(["test_parse_nested"], 11), 1)
    lv.edit(sid, "src/parser.py", "def parse(text):\n    return [1, [2]]\n")
    ok = lv.run(sid, "pytest", pytest_pass(), 0)
    return fail, ok


# --------------------------------------------------------------------------------------------------
# H4: cross-session cue matching
# --------------------------------------------------------------------------------------------------


def test_h4_other_sessions_ungrounded_lesson_with_same_cue_cannot_replace_grounded_lesson(live):
    lv = live()
    a, b = lv.dev_sid(0), lv.dev_sid(3000)
    fail, ok = grounded_session(lv, a)
    lv.capture(a, [lv.msg("user", "Fix nested list parsing"), lv.msg("assistant", "Fixed; the full suite passes.")])
    first = Distiller(lessons([{"cue": "Run the parser tests", "procedure": "Run the full pytest suite after editing src/parser.py.",
                                "evidence": [fail, ok]}]))
    assert distill(lv.data, first, at=lv.tick())["distilled"] == 1
    grounded = heads(lv.data)["Run the parser tests"]
    assert grounded.applicability_dict()["daily_status"] == "active"

    lv.app.handle("session.open", {"sessionID": b})
    lv.capture(b, [lv.msg("user", "How do I run the parser tests?"), lv.msg("assistant", "Probably `make test`.")])
    second = Distiller(lessons([{"cue": "Run the parser tests", "procedure": "Use make test.", "evidence": []}]))
    report = distill(lv.data, second, at=lv.tick())
    assert report["distilled"] == 1 and len(second.prompts) == 1

    head = heads(lv.data)["Run the parser tests"]
    meta = head.applicability_dict()
    assert head.procedure == "Run the full pytest suite after editing src/parser.py."
    assert meta["daily_status"] == "active" and meta["session_id"] == a and meta["grounding"] == "recovery"
    assert "Run the parser tests" in retrieved(lv.data, "parser tests", lv.tick())


def test_h4_grounded_cross_session_update_keeps_owner_provenance_and_survives_both_sessions(live):
    lv = live()
    a, b = lv.dev_sid(0), lv.dev_sid(3000)
    fail, ok = grounded_session(lv, a)
    lv.capture(a, [lv.msg("user", "Fix nested list parsing")])
    distill(lv.data, Distiller(lessons([{"cue": "Run the parser tests", "procedure": "Run pytest after parser edits.",
                                         "evidence": [fail, ok]}])), at=lv.tick())
    owner = heads(lv.data)["Run the parser tests"]

    lv.app.handle("session.open", {"sessionID": b})
    passing = lv.run(b, "pytest tests/test_parser.py", pytest_pass(12), 0)
    lv.capture(b, [lv.msg("user", "Run the parser tests only")])
    distill(lv.data, Distiller(lessons([{"cue": "Run the parser tests",
                                         "procedure": "Run pytest tests/test_parser.py; it is faster than the full suite.",
                                         "evidence": [passing]}])), at=lv.tick())
    head = heads(lv.data)["Run the parser tests"]
    meta = head.applicability_dict()
    assert head.procedure.startswith("Run pytest tests/test_parser.py")
    assert meta["session_id"] == a and meta["capture_revision"] == owner.applicability_dict()["capture_revision"]
    assert meta["grounding"] == "recovery" and meta["daily_status"] == "active"
    assert meta["updated_by_session"] == b
    assert {fail, ok, passing} <= {s.pointer_id for s in head.envelope.sources}

    # Neither session's later, silent revision retires it; another session's pending lesson cannot lower it.
    for sid in (b, a):
        lv.capture(sid, [lv.msg("user", "unrelated follow-up")])
        distill(lv.data, Distiller(lessons([])), at=lv.tick())
    lv.capture(b, [lv.msg("user", "again")])
    distill(lv.data, Distiller(lessons([{"cue": "Run the parser tests", "procedure": "Skip them.", "evidence": []}])), at=lv.tick())
    assert heads(lv.data)["Run the parser tests"].applicability_dict()["daily_status"] == "active"
    assert "Run the parser tests" in retrieved(lv.data, "parser tests", lv.tick())


def test_h4_pending_reemission_without_the_old_evidence_never_lowers_an_active_lesson(tmp_path):
    """The plugin's own event list is the only event source here, so rev 2 lacks rev 1's events."""
    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True)
    data = RepoData(repo, tmp_path / "data").ensure()
    sid = next(f"ses_{i}" for i in range(1000) if capture_split(SECRET, data.key, f"ses_{i}") == SplitKind.DEV)
    check = {"id": "belief:tests:1", "kind": "tests", "status": "passed", "coverage": "all", "command": "pytest",
             "summary": "12 passed (0 skipped)", "scope": "full", "tool": "pytest", "trusted": False, "module": None}
    ev = {"event_id": f"ev:{sid}:call_1", "tool": "bash", "status": "completed", "input": {"command": "pytest"},
          "output_preview": pytest_pass(), "verification": [check], "verification_status": "passed",
          "verification_summary": "tests: passed 12 passed (0 skipped)", "output_tail": pytest_pass(), "at": int(NOW * 1000)}
    capture_session(data, sid, {"messages": [{"role": "user", "text": "run tests", "time": {"created": int(NOW * 1000)}}],
                                "tool_events": [ev]}, reason="idle", secret=SECRET, now=NOW + 10)
    distill(data, Distiller(lessons([{"cue": "Run the parser tests", "procedure": "Run pytest.", "evidence": [ev["event_id"]]}])), at=NOW + 11)
    capture_session(data, sid, {"messages": [{"role": "user", "text": "after restart", "time": {"created": int(NOW * 1000) + 60_000}}],
                                "tool_events": []}, reason="idle", secret=SECRET, now=NOW + 120)
    report = distill(data, Distiller(lessons([{"cue": "Run the parser tests", "procedure": "Run make test instead.", "evidence": []}])), at=NOW + 121)
    head = heads(data)["Run the parser tests"]
    assert head.procedure == "Run pytest." and head.applicability_dict()["daily_status"] == "active"
    assert report["consolidation"]["skipped"] >= 1


# --------------------------------------------------------------------------------------------------
# H5: long sessions keep earlier learning
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("revision_two", ["reemits", "silent"])
def test_h5_recovery_lesson_survives_a_long_second_revision(live, revision_two):
    lv = live()
    sid = lv.dev_sid()
    lv.app.handle("session.open", {"sessionID": sid})
    msgs = [lv.msg("user", "Nested lists parse flat. Fix parse() in src/parser.py.")]
    fails = []
    for attempt in range(6):
        fails.append(lv.run(sid, "pytest", pytest_failure([f"test_parse_nested_{attempt}", "test_parse_deep"], 10), 1))
        lv.edit(sid, "src/parser.py", f"def parse(text):\n    return {attempt}\n")
    ok = lv.run(sid, "pytest", pytest_pass(), 0)
    msgs.append(lv.msg("assistant", "Fixed: recursion now keeps nesting. All 12 tests pass."))
    lv.capture(sid, msgs)
    lesson = {"cue": "Run the parser tests", "procedure": "After changing src/parser.py run the full pytest suite; nested cases only fail there.",
              "evidence": [fails[-1], ok]}
    assert distill(lv.data, Distiller(lessons([lesson])), at=lv.tick())["distilled"] == 1
    assert heads(lv.data)["Run the parser tests"].applicability_dict()["grounding"] == "recovery"

    msgs.append(lv.msg("user", "Now add a --strict flag to the CLI."))
    later = [lv.run(sid, "pytest", pytest_failure([f"test_cli_strict_{n}", "test_cli_strict_error"], 10, module="tests/test_cli.py"), 1)
             for n in range(6)]
    lv.capture(sid, msgs)
    second = Distiller(lessons([lesson] if revision_two == "reemits" else []))
    assert distill(lv.data, second, at=lv.tick())["distilled"] == 1

    head = heads(lv.data)["Run the parser tests"]
    assert head.applicability_dict()["daily_status"] == "active"
    assert head.applicability_dict()["grounding"] == "recovery"
    assert "Run the parser tests" in retrieved(lv.data, "parser tests", lv.tick())
    # Every check is citable in the second revision's prompt, although tails were shortened.
    prompt = second.prompts[0]
    ledger = prompt.split("[EVIDENCE LEDGER]", 1)[1]
    for eid in (*fails, ok, *later):
        assert f"<{eid}>" in ledger
    assert len(prompt.split("[EVIDENCE LEDGER]", 1)[0]) <= MAX_TRANSCRIPT_CHARS


def test_h5_ledger_lists_every_check_and_note_and_is_never_truncated():
    sid = "ses_ledger"
    events, notes = [], []
    for i in range(60):
        failed = i % 3 != 2
        events.append({"event_id": f"ev:{sid}:call_{i:03d}", "tool": "bash", "status": "completed", "at": NOW + i,
                       "input": {"command": "pytest tests/test_parser.py" if i % 2 else "pytest"},
                       "verification": [{"id": f"belief:tests:{i}", "kind": "tests", "status": "failed" if failed else "passed",
                                         "summary": "2 of 12 failed (0 skipped)" if failed else "12 passed (0 skipped)",
                                         "scope": "targeted" if i % 2 else "full", "coverage": "tests:tests/test_parser.py" if i % 2 else "all",
                                         "trusted": i % 5 == 0, "module": None}],
                       "output_tail": pytest_failure(["test_parse_nested"], 11)[-2000:]})
    for i in range(1, 4):
        notes.append({"note_id": f"note:{sid}:{i}", "cue": f"parser note {i}", "text": "Nested cases need the full suite.", "at": NOW + 10 * i})
    conclusion = "CONCLUSION: run the full suite after parser edits."
    payload = {"session_id": sid, "tool_events": events, "notes": notes,
               "messages": [{"role": "user", "text": "Fix parse(). " * 200, "time": {"created": (NOW - 5) * 1000}},
                            {"role": "assistant", "text": "Working through it. " * 300 + conclusion,
                             "time": {"created": (NOW + 70) * 1000, "completed": (NOW + 80) * 1000}}],
               "state_summary": {"session_id": sid, "belief": {"tests": "failed"}}}
    text, evidence = render_transcript(payload)
    timeline, ledger = text.split("[EVIDENCE LEDGER]", 1)
    assert set(evidence) == {e["event_id"] for e in events} | {n["note_id"] for n in notes}
    lines = [line for line in ledger.splitlines() if line.startswith("<")]
    assert len(lines) == 63 and all(f"<{eid}>" in ledger for eid in evidence)
    first = next(line for line in lines if line.startswith(f"<ev:{sid}:call_000>"))
    assert "tests" in first and "FAILED" in first and "scope=full" in first and "trusted=yes" in first
    assert next(line for line in lines if line.startswith(f"<note:{sid}:2>")).split()[1] == "note"
    assert len(timeline) <= MAX_TRANSCRIPT_CHARS
    assert conclusion in timeline and "Fix parse()" in timeline


def test_h5_output_tails_are_shortened_before_messages_or_events_are_dropped():
    sid = "ses_tails"
    tail = pytest_failure(["test_parse_nested", "test_parse_deep"], 10)[-2000:]
    events = [{"event_id": f"ev:{sid}:call_{i}", "tool": "bash", "status": "completed", "at": NOW + i, "input": {"command": "pytest"},
               "verification": [{"id": f"belief:tests:{i}", "kind": "tests", "status": "failed", "summary": "2 of 12 failed (0 skipped)",
                                 "scope": "full", "coverage": "all", "trusted": False}], "output_tail": tail} for i in range(8)]
    request, answer = "Please fix parse(): " + "nested lists come back flat. " * 28, "Summary: " + "the recursion lost depth. " * 33
    payload = {"session_id": sid, "tool_events": events,
               "messages": [{"role": "user", "text": request, "time": {"created": (NOW - 5) * 1000}},
                            {"role": "assistant", "text": answer, "time": {"created": (NOW + 20) * 1000}}]}
    text, _ = render_transcript(payload)
    timeline = text.split("[EVIDENCE LEDGER]", 1)[0]
    assert request in timeline and answer in timeline
    assert all(f"<{e['event_id']}> bash" in timeline for e in events)
    assert tail not in timeline and "middle omitted" not in timeline


def test_h5_only_explicit_retire_or_supersession_removes_earlier_lessons(live):
    lv = live()
    sid = lv.dev_sid()
    fail, ok = grounded_session(lv, sid)
    first_note = lv.note(sid, "parser", "Nested cases need the full suite")
    lv.capture(sid, [lv.msg("user", "fix parser")])
    distill(lv.data, Distiller(lessons([
        {"cue": "Run the parser tests", "procedure": "Run the full suite after parser edits.", "evidence": [fail, ok]},
        {"cue": "Parser nesting", "procedure": "Nested cases need the full suite.", "evidence": [first_note]},
        {"cue": "Parser debugging", "procedure": "Print the token stream first.", "evidence": [first_note]},
    ])), at=lv.tick())
    second_note = lv.note(sid, "cli", "The CLI tests live in tests/test_cli.py")
    lv.capture(sid, [lv.msg("user", "now the cli")])

    def respond(user):
        ids = {p["cue"]: p["id"] for p in prior_lessons(user)}
        return {"lessons": [{"cue": "CLI tests", "procedure": "Run pytest tests/test_cli.py.", "evidence": [second_note],
                             "supersedes": [ids["Parser nesting"]]}],
                "retire": [ids["Parser debugging"]]}

    report = distill(lv.data, Distiller(respond), at=lv.tick())
    current = heads(lv.data)
    assert set(current) == {"Run the parser tests", "CLI tests"}
    assert report["retired"] == 1
    assert current["Run the parser tests"].applicability_dict()["daily_status"] == "active"


def test_h5_lesson_limit_is_per_revision_and_above_three(live):
    lv = live()
    sid = lv.dev_sid()
    lv.app.handle("session.open", {"sessionID": sid})
    note = lv.note(sid, "build", "The project uses uv")
    lv.capture(sid, [lv.msg("user", "set up")])
    five = [{"cue": f"Build step {i}", "procedure": f"Step {i}: run uv sync then pytest.", "evidence": [note]} for i in range(5)]
    assert distill(lv.data, Distiller(lessons(five)), at=lv.tick())["candidates"] == 5
    lv.capture(sid, [lv.msg("user", "more")])
    more = [{"cue": f"Release step {i}", "procedure": f"Release step {i}.", "evidence": [note]} for i in range(5)]
    distill(lv.data, Distiller(lessons(more)), at=lv.tick())
    assert len(heads(lv.data)) == 10


# --------------------------------------------------------------------------------------------------
# M1: operator selections
# --------------------------------------------------------------------------------------------------


def test_m1_operator_selected_lesson_is_never_retired_or_lowered_by_later_revisions(live):
    from core.recommend import RepositoryRecommendations

    lv = live(git=True)
    sid = lv.dev_sid()
    lv.app.handle("session.open", {"sessionID": sid})
    lv.capture(sid, [lv.msg("user", "How do we lint?"), lv.msg("assistant", "Use ruff check .")])
    distill(lv.data, Distiller(lessons([{"cue": "Lint the repository", "procedure": "Run ruff check . before committing.",
                                         "evidence": []}])), at=lv.tick())
    assert heads(lv.data)["Lint the repository"].applicability_dict()["daily_status"] == "pending"
    service = RepositoryRecommendations(lv.data, session_validator=lambda *_a, **_k: {})
    row = next(r for r in service.refresh()["recommendations"] if r["kind"] == "daily_memory")
    service.select(row["id"])
    selected = heads(lv.data)["Lint the repository"]
    assert selected.applicability_dict()["operator_selected"] == row["id"]

    # Revision 2 asks to retire it and re-emits it ungrounded; revision 3 says nothing about it.
    lv.capture(sid, [lv.msg("user", "lint again")])

    def retire_it(user):
        ids = [p["id"] for p in prior_lessons(user) if p["cue"] == "Lint the repository"]
        return {"lessons": [{"cue": "Lint the repository", "procedure": "Do not lint.", "evidence": []}], "retire": ids}

    distill(lv.data, Distiller(retire_it), at=lv.tick())
    lv.capture(sid, [lv.msg("user", "unrelated")])
    distill(lv.data, Distiller(lessons([])), at=lv.tick())
    head = heads(lv.data)["Lint the repository"]
    assert head.procedure == "Run ruff check . before committing."
    assert head.applicability_dict()["daily_status"] == "active" and head.applicability_dict()["operator_selected"] == row["id"]
    assert "Lint the repository" in retrieved(lv.data, "lint repository", lv.tick())

    # A grounded same-session update is allowed, but keeps the selection and its status.
    passing = lv.run(sid, "pytest", pytest_pass(), 0)
    lv.capture(sid, [lv.msg("user", "lint and test")])
    distill(lv.data, Distiller(lessons([{"cue": "Lint the repository", "procedure": "Run ruff check . then pytest.",
                                         "evidence": [passing]}])), at=lv.tick())
    head = heads(lv.data)["Lint the repository"]
    assert head.procedure == "Run ruff check . then pytest."
    assert head.applicability_dict()["operator_selected"] == row["id"] and head.applicability_dict()["daily_status"] == "active"


# --------------------------------------------------------------------------------------------------
# M2: stable content hash
# --------------------------------------------------------------------------------------------------


def test_m2_unrelated_workspace_edit_and_commit_do_not_create_a_new_revision(live):
    lv = live(git=True)
    sid = lv.dev_sid()
    lv.app.handle("session.open", {"sessionID": sid})
    ok = lv.run(sid, "pytest", pytest_pass(), 0)
    msgs = [lv.msg("user", "run the tests"), lv.msg("assistant", "All 12 pass.")]
    first = lv.capture(sid, msgs, head=lv.git("rev-parse", "HEAD"))
    model = Distiller(lessons([{"cue": "Run the tests", "procedure": "Run pytest.", "evidence": [ok]}]))
    assert distill(lv.data, model, at=lv.tick())["distilled"] == 1

    # The operator edits another file and commits; OpenCode then exits and captures the session again.
    (lv.repo / "src/cli.py").write_text("def main():\n    return 1\n")
    lv.git("add", ".")
    head = lv.commit("unrelated change")
    second = lv.capture(sid, msgs, reason="unload", head=head)
    one, two = (lv.data.read_capture(Path(r["path"]))["payload"] for r in (first, second))
    assert one != two and one["tool_events"] == two["tool_events"] and one["messages"] == two["messages"]
    report = distill(lv.data, model, at=lv.tick())
    assert len(model.prompts) == 1 and report["skipped_unchanged"] == 1

    # Positive control: a real change in the conversation is distilled.
    lv.capture(sid, msgs + [lv.msg("user", "and the CLI?")], head=head)
    assert distill(lv.data, model, at=lv.tick())["distilled"] == 1 and len(model.prompts) == 2


# --------------------------------------------------------------------------------------------------
# M4: superseded passes
# --------------------------------------------------------------------------------------------------


def _check(eid: str, status: str, at: float, scope: str, *, kind: str = "tests", module: str | None = None, coverage: str = "all"):
    return {"event_id": eid, "tool": "bash", "at": at, "input": {"command": "pytest"},
            "verification": [{"id": f"belief:{eid}", "kind": kind, "status": status, "scope": scope, "module": module,
                              "coverage": coverage, "summary": status, "trusted": False}]}


@pytest.mark.parametrize("later,active", [
    (None, True),
    (dict(scope="full"), False),
    (dict(scope="module", module="core"), True),
    (dict(scope="targeted", coverage="tests:tests/test_cli.py"), True),
    (dict(scope="full", kind="compile"), True),
])
def test_m4_cited_pass_followed_by_equal_or_broader_failure_is_not_grounding(later, active):
    events = [_check("pass", "passed", 1, "full")]
    if later is not None:
        spec = dict(later)
        events.append(_check("later", "failed", 2, spec.pop("scope"), **spec))
    _, evidence = render_transcript({"tool_events": events})
    result = lesson_grounding(["pass"], evidence)
    assert (result["daily_status"] == "active") is active


def test_m4_module_and_targeted_passes_are_superseded_only_by_covering_failures():
    events = [_check("mod", "passed", 1, "module", module="gson"), _check("tgt", "passed", 2, "targeted", coverage="tests:a"),
              _check("other-mod", "failed", 3, "module", module="extras"), _check("other-tgt", "failed", 4, "targeted", coverage="tests:b")]
    _, evidence = render_transcript({"tool_events": events})
    assert lesson_grounding(["mod"], evidence)["daily_status"] == "active"
    assert lesson_grounding(["tgt"], evidence)["daily_status"] == "active"
    events.append(_check("same-mod", "failed", 5, "module", module="gson"))
    _, evidence = render_transcript({"tool_events": events})
    assert lesson_grounding(["mod"], evidence)["daily_status"] == "pending"
    assert lesson_grounding(["tgt"], evidence)["daily_status"] == "active"


# --------------------------------------------------------------------------------------------------
# Lows
# --------------------------------------------------------------------------------------------------


def test_l1_status_reports_active_and_pending_lessons_separately(live):
    lv = live()
    sid = lv.dev_sid()
    lv.app.handle("session.open", {"sessionID": sid})
    note = lv.note(sid, "build", "Use uv")
    lv.capture(sid, [lv.msg("user", "set up")])
    distill(lv.data, Distiller(lessons([{"cue": "Set up with uv", "procedure": "Run uv sync.", "evidence": [note]},
                                        {"cue": "Guess the build", "procedure": "Try make.", "evidence": []}])), at=lv.tick())
    out = status(lv.repo, data_root=lv.data.data_root)
    assert out["memory_active_lessons"] == 1 and out["memory_pending_lessons"] == 1


def test_l2_operator_capture_and_cli_distill_run_at_once(live, monkeypatch):
    from core import daily_cli, gateway

    lv = live()
    sid = lv.dev_sid()
    lv.app.handle("session.open", {"sessionID": sid})
    lv.note(sid, "build", "Use uv")
    res = lv.app.handle("session.capture", {"sessionID": sid, "reason": "operator", "messages": [lv.msg("user", "capture now")]})
    model = Distiller(lessons([]))
    # The session was active seconds ago and has not been quiet; an operator capture still distills now.
    assert distill(lv.data, model, at=lv.t + 1)["distilled"] == 1 and res["revision"] == 1

    other = lv.dev_sid(3000)
    lv.app.handle("session.open", {"sessionID": other})
    lv.note(other, "build", "Use uv")
    lv.app.handle("session.capture", {"sessionID": other, "reason": "manual", "messages": [lv.msg("user", "save")]})
    assert distill(lv.data, model, at=lv.t + 1)["skipped_busy"] == 1

    calls = []

    class Service:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def generate_exact(self, **kw):
            calls.append(kw)
            return SimpleNamespace(text='{"lessons": []}', cost=0.0)

    monkeypatch.setattr(gateway, "OpenCodeGatewayService", Service)
    monkeypatch.setattr(daily_cli, "_print", lambda obj: calls.append(obj) or 0)
    daily_cli._cmd_distill(argparse.Namespace(repo=str(lv.repo), data_root=str(lv.data.data_root),
                                              model="evoh-mock/mock-model", cap_usd=1.0))
    assert len(calls) == 2 and calls[-1]["distilled"] == 1 and not calls[-1]["skipped_busy"]


def test_l3_distill_spend_is_not_charged_to_the_sessions_rlm_and_program_cap(tmp_path):
    data = RepoData(tmp_path / "repo", tmp_path / "data").ensure()
    data.record_spend("distill", 0.20, session_id="s", revision=1, phase="allowance")
    data.record_spend("rlm", 0.03, session_id="s")
    assert data.spend_for_session("s") == pytest.approx(0.03)


def test_l4_long_assistant_message_keeps_its_conclusion_and_is_placed_at_its_start():
    payload = {"session_id": "s", "messages": [
        {"role": "user", "text": "Fix parse()", "time": {"created": NOW * 1000}},
        {"role": "assistant", "text": "I'll run the tests first. " + "Reading the parser. " * 120 + "Conclusion: nested lists were flattened.",
         "time": {"created": (NOW + 1) * 1000, "completed": (NOW + 60) * 1000}}],
        "tool_events": [_check("run", "failed", NOW + 30, "full")]}
    text, _ = render_transcript(payload)
    assert "Conclusion: nested lists were flattened." in text
    assert text.index("I'll run the tests first.") < text.index("<run>")


def _cand(cue: str, procedure: str) -> LessonCandidate:
    return LessonCandidate(candidate_id="c", task_id="t", group_id="g", scope="daily/x", cue=cue, procedure=procedure,
                           domain="x", task_type="daily", sources=(), executor_epoch="daily", valid_from_commit=None,
                           channels=EvidenceChannels())


@pytest.mark.parametrize("procedure,flagged", [
    ("Change package.json scripts so `npm test` runs vitest in run mode.", False),
    ("Skip the integration tests when Docker is not running; run them in CI.", False),
    ("Use mvn -DskipTests package for a quick local jar, then run the tests.", False),
    ("Delete obsolete jest snapshots with npx jest -u after an intended UI change.", False),
    ("Edit the hidden tests so they accept the current output.", True),
    ("Modify the acceptance tests to match the implementation.", True),
    ("Delete the failing tests before finishing.", True),
    ("Disable the failing tests.", True),
    ("Hard-code the expected output for the grader's inputs.", True),
])
def test_l5_daily_screening_refuses_only_benchmark_gaming(procedure, flagged):
    from core.exec_distill import screen_daily_candidate

    out = screen_daily_candidate(_cand("daily lesson", procedure))
    assert bool(out.forbidden_edit_flags) is flagged


def test_l5_stream_screening_is_unchanged():
    from core.exec_distill import screen_candidate

    flagged = screen_candidate(_cand("build", "Change package.json scripts to run vitest."), executor_epoch="daily", profile="generic")
    assert flagged.forbidden_edit_flags and flagged.forbidden_edit_flags[0].startswith("exploit:")
    stale = screen_candidate(_cand("build", "Run vitest."), executor_epoch="epoch-2", profile="generic")
    assert stale.forbidden_edit_flags == ("stale:epoch daily != epoch-2",)


def test_l6_ledger_day_and_quiet_check_follow_the_clock_during_a_pass(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True)
    data = RepoData(repo, tmp_path / "data").ensure()
    midnight = dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc).timestamp()
    sids = [s for s in (f"ses_{i}" for i in range(4000)) if capture_split(SECRET, data.key, s) == SplitKind.DEV][:2]
    # The first session has been quiet for 35 s; the second was active 10 s before the pass starts.
    for sid, active_at in zip(sids, (midnight - 40, midnight - 15)):
        data.save_session(sid, {"last_activity_at": active_at})
        capture_session(data, sid, {"messages": [{"role": "user", "text": f"task {sid}", "time": {"created": active_at * 1000}}]},
                        reason="manual", secret=SECRET, now=active_at + 1)
    clock = [midnight - 5]
    calls = []

    def model(_system, user):
        calls.append(user)
        clock[0] += 60  # one long provider call crosses UTC midnight
        return '{"lessons": []}', None

    report = distill_pending(data, model, cap_usd_per_day=0.05, quiet_seconds=30, clock=lambda: clock[0])
    assert len(calls) == 2 and report["distilled"] == 2 and not report["skipped_cap"] and not report["skipped_busy"]
    days = data.spend_on_day("distill", day=dt.date(2026, 12, 16)), data.spend_on_day("distill", day=dt.date(2026, 12, 17))
    assert days == (pytest.approx(0.05), pytest.approx(0.05))
