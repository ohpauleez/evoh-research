"""Zero-spend tests for the experience-loop admission gate (full-p-plan §6.2)."""
from __future__ import annotations

from core.exec_admission import AdmissionPolicy, gate_block


def _row(cid: str, task: str, cue: str, proc: str, fclass: str = "misplaced", cites: bool = False) -> dict:
    return {"candidate": {"candidate_id": cid, "task_id": task, "cue": cue, "procedure": proc},
            "failure_class": fclass, "cites_failed_check": cites, "task_id": task}


def test_gate_rules_support_cap_and_failure_first() -> None:
    policy = AdmissionPolicy(max_per_block=2, standing_instructions="Prefer dedicated tools over shell commands and keep responses concise.")
    rows = [
        _row("c1", "t1", "Passed run advice", "Write a regression test first.", fclass="passed"),
        _row("c2", "t2", "Caught mistake", "Rerun the serializer suite after the edit; it caught a regression.", fclass="passed", cites=True),
        _row("c3", "t3", "Tool choice", "Prefer dedicated tools over shell commands; keep responses concise.", fclass="no_change"),
        _row("c4", "t4", "A sibling adapter shares the defect", "Search for other implementations of the changed behavior and check each one."),
        _row("c5", "t5", "A sibling adapter shares the defect", "Search for other implementations of the changed behavior and fix each one.", fclass="partial"),
        _row("c6", "t6", "Report names an entry point", "Reproduce the failure through the public entry point the report names."),
        _row("c7", "t7", "Date parsing edge", "Check fraction digits of timestamps carefully against the spec."),
        _row("c8", "t8", "Known lesson", "Validate a change in a multi-module Maven repository with module-scoped tests."),
    ]
    active = [{"id": "L1", "cue": "Validating a change in a multi-module Maven repository", "procedure": "Use module-scoped tests."}]
    d = {x["candidate_id"]: x for x in gate_block(rows, active, policy)}
    assert d["c1"]["decision"] == "reject" and "passed run" in d["c1"]["reason"]
    assert d["c3"]["decision"] == "reject" and "standing" in d["c3"]["reason"]
    assert d["c8"]["decision"] == "support" and d["c8"]["target"] == "L1"
    # c4 + c5 form the best-supported cluster (2 tasks): one representative admitted, the other supports it.
    assert {d["c4"]["decision"], d["c5"]["decision"]} == {"admit", "support"} and d["c4"]["support_tasks"] == 2
    admitted = [k for k, v in d.items() if v["decision"] == "admit"]
    assert len(admitted) == 2  # the cap
    # Ties on support go to failure-derived clusters before the passed run's (c2), then task order (c6 before c7).
    assert d["c6"]["decision"] == "admit" and d["c2"]["decision"] == "reject" and d["c7"]["decision"] == "reject"
    assert "cap" in d["c7"]["reason"]


def test_gate_is_deterministic_and_covers_every_row() -> None:
    rows = [_row(f"c{i}", f"t{i}", f"cue {i} alpha", f"procedure {i} beta gamma") for i in range(5)]
    a = gate_block(rows, [], AdmissionPolicy())
    assert a == gate_block(rows, [], AdmissionPolicy()) and [x["candidate_id"] for x in a] == [f"c{i}" for i in range(5)]
