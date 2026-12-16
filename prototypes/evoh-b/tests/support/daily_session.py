"""Sidecar-shaped daily sessions for session-task tests (no sidecar process, no model).

A real ExecutorSession turns recorded tool output into Belief entries bound to the
live source fingerprint; events and the persisted session record have the shape
``SidecarApp.session_observe`` and ``_persist`` write.
"""
from __future__ import annotations

import time

from core.daily import RepoData


# Recorded `python3 -m unittest discover -s tests` output for a `test_answer` regression test (asserting
# `answer() == 2`) before and after the fix. The traceback path is shown relative: executor_state reads
# "timeout" anywhere in the output, also in a path (pytest names a tmp dir after test_timeouts_...), as
# an inconclusive run.
FAIL_OUTPUT = """F
======================================================================
FAIL: test_answer (test_app.Regression.test_answer)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_app.py", line 6, in test_answer
    self.assertEqual(answer(), 2)
AssertionError: 1 != 2

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (failures=1)
"""
PASS_OUTPUT = """.
----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
"""


class DailySession:
    """Sidecar-shaped session: a real ExecutorSession turns tool results into Belief and events.

    Events and the persisted record (executor state with source fingerprints and the
    fingerprint epoch) have the same shape as `SidecarApp.session_observe` writes.
    """

    def __init__(self, data: RepoData, session_id: str) -> None:
        from core.bpe_se import VisibilityArm
        from core.executor_state import ExecutorSession, profile_source_state
        from core.lang_profiles import detect_profile
        from core.profiles import Profile, SessionSettings

        self.data, self.session_id = data, session_id
        self.since = time.time_ns() - 2_000_000_000
        profile = detect_profile(data.repo_root)
        self.session = ExecutorSession(session_id=session_id, root=data.repo_root, profile=profile,
                                       settings=SessionSettings(Profile.VIEWS, True, VisibilityArm.HYBRID),
                                       state_fn=lambda r: profile_source_state(r, profile, hash_since_ns=self.since))
        self.events: list[dict] = []
        self.extra_entries: list[dict] = []

    def tool(self, event_id: str, tool: str, tool_input: dict, output: str = "", exit_code: int | None = None) -> dict:
        from dataclasses import asdict

        ids = self.session.observe_tool(tool=tool, status="completed", tool_input=tool_input, output=output,
                                        metadata={"exit": exit_code} if exit_code is not None else None)
        checks = [{"id": i, **asdict(self.session.belief_history[i].observation),
                   "status": self.session.belief_history[i].observation.status.value} for i in ids]
        statuses = {c["status"] for c in checks}
        event = {"event_id": event_id, "tool": tool, "status": "completed", "input": tool_input,
                 "output_tail": output[-2000:], "verification": checks,
                 "verification_status": "failed" if "failed" in statuses else "passed" if statuses == {"passed"} else "inconclusive",
                 "verification_summary": "; ".join(c["summary"] for c in checks), "at": len(self.events) + 1}
        self.events.append(event)
        self.data.append_observed_event(self.session_id, event)
        return event

    def synthetic_check(self, event_id: str, command: str, status: str, output: str) -> dict:
        entry_id = f"belief:tests:{900 + len(self.extra_entries)}"
        observation = {"kind": "tests", "status": status, "command": command, "summary": f"node --test {status}",
                       "failing": [], "scope": "targeted", "coverage": "tests", "tool": "node", "trusted": False}
        self.extra_entries.append({"entry_id": entry_id, "observation": observation, "observed_at": time.time(),
                                   "state_fp": self.session._state_fn(self.data.repo_root)})
        event = {"event_id": event_id, "tool": "bash", "status": "completed", "input": {"command": command},
                 "output_tail": output, "verification": [{"id": entry_id, **observation}],
                 "verification_status": status, "verification_summary": observation["summary"], "at": len(self.events) + 1}
        self.events.append(event)
        self.data.append_observed_event(self.session_id, event)
        return event

    def save(self, **extra: object) -> None:
        state = self.session.to_state()
        state["entries"] = [*state["entries"], *self.extra_entries]
        self.data.save_session(self.session_id, {**self.data.load_session(self.session_id), "session_id": self.session_id,
                                                 "fingerprint_since_ns": self.since, "executor_state": state, **extra})
