"""A5/A6 evidence: fail-closed scopes, honest subgoals, advisory-only C10 and explicit C11 claims.

All workspaces are synthetic; no provider, recorded task, heldout bundle or work/ read is needed.
"""
from __future__ import annotations

from dataclasses import replace
from itertools import product
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from core.bpe_se import BPESEManager, SubgoalStatus, VisibilityArm
from core.daily_capabilities import capability_matrix, c10_advisory, harness_provenance, render_c10_advisory
from core.executor_state import ExecutorSession, GENERIC_TOOLS, JVM_TOOLS, VerbError, classify_shell_verification
from core.lang_profiles import load_profile
from core.profiles import Profile, SessionSettings, load_repo_config
from core.programs import ProgramResult, oracle_file_line, oracle_java_entry_point
from core.records import EvidenceClass, SignalRecord, SignalStatus, SignalTag


@pytest.mark.parametrize(("command", "scope"), [
    ("npm test", "full"), ("npm test -- user.test.ts", "targeted"),
    ("npm test -- -t foo", "targeted"), ("npm test -- --testNamePattern=x", "targeted"),
    ("npm test --workspace api", "module"), ("npm --prefix api test", "module"),
    ("yarn test -- foo.test.ts", "targeted"), ("pnpm --filter api test", "module"),
    ("npm run test:unit", "targeted"), ("npm test --new-unknown-flag", "targeted"),
    ("cd sub && npm test", "module"), ("go test ./...", "full"),
    ("go test ./pkg", "module"), ("go test -run=X", "targeted"),
    ("go test -run X ./...", "targeted"), ("pytest", "full"),
    ("go test", "module"),
    ("pytest tests/", "targeted"), ("pytest -k=X", "targeted"),
    ("pytest -m fast", "targeted"), ("pytest --lf", "targeted"),
    ("pytest --new-unknown-flag", "targeted"), ("cargo test", "full"),
    ("cargo test -p crate", "module"), ("cargo test --package=crate", "module"),
    ("cargo test -- foo", "targeted"), ("cargo test -p crate -- foo", "targeted"),
    ("make test", "full"), ("make -C sub test", "module"),
    ("make test TESTS=parser", "targeted"), ("gradle test", "full"),
    ("gradle :mod:test", "module"), ("gradle -p mod test", "module"),
    ("gradle test --tests Foo", "targeted"), ("gradle test --unknown", "targeted"),
    ("npx jest user.test.ts", "targeted"), ("npx vitest run", "full"),
    ("uv run pytest -k x", "targeted"), ("poetry run pytest", "full"),
    ("python -m unittest", "full"), ("python -m unittest discover -s tests", "targeted"),
    ("python3 -m pytest tests/", "targeted"), ("tox", "full"), ("tox -e py", "targeted"),
])
def test_scope_is_never_broader_than_parsed_request(tmp_path: Path, command: str, scope: str) -> None:
    observations = classify_shell_verification(command, "", exit_code=0, root=tmp_path, tools=GENERIC_TOOLS | JVM_TOOLS)
    tests = [o for o in observations if o.kind == "tests"]
    assert tests, command
    assert tests[-1].scope == scope
    assert not tests[-1].trusted  # none of these runners is a kernel-defined Maven/OpenJML check
    if command == "cargo test -p crate":
        assert tests[-1].module == "crate" and tests[-1].test_selector is None


@pytest.mark.parametrize("command", ["echo pytest", "cat old.log", "uv run --unknown pytest", "npx --unknown jest", "uv run"])
def test_unrecognized_wrappers_do_not_mint_belief(tmp_path: Path, command: str) -> None:
    assert not classify_shell_verification(command, "Tests: 1 passed, 1 total", exit_code=0, root=tmp_path,
                                           tools=GENERIC_TOOLS | JVM_TOOLS)


@pytest.mark.parametrize("flag", ["-Dmaven.test.skip.exec=true", "-Dmaven.test.skip.exec", "-Dgroups=fast",
                                  "-DexcludedGroups=slow", "-Dit.test=Foo", "-Dsurefire.excludesFile=omit.txt"])
def test_maven_narrowing_and_skip_flags_never_certify_a_trusted_pass(tmp_path: Path, flag: str) -> None:
    output = "[INFO] Tests run: 2, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n"
    observations = classify_shell_verification(f"mvn test {flag}", output, exit_code=0, root=tmp_path)
    assert observations and not any(o.trusted and o.status == SignalStatus.PASSED for o in observations)
    if "skip.exec" not in flag:
        assert all(o.scope == "targeted" for o in observations)


# Recorded output of a passing quiet Maven test run: 384 `mvn -o -q -pl gson test -Dtest=...` calls with exit 0 under
# work/evoh-b (e.g. live-check-20261211/stream/blocks/block-000/work/gson-56283e3343/attempt-1/reexec/runs/
# gson-56283e3343-main-rx2/episode/stdout.jsonl) printed exactly this: `-q` prints no test summary on success.
QUIET_MVN_OK = ("OpenJDK 64-Bit Server VM warning: Ignoring option --illegal-access=deny; support was removed in 17.0\n"
                "java.time fields are accessible: true\n")


@pytest.mark.parametrize(("output", "status"), [
    (QUIET_MVN_OK, SignalStatus.PASSED),  # no summary, no reports: a clean exit 0 with every argument understood
    ("Tests run: 0, Failures: 0, Errors: 0, Skipped: 0", SignalStatus.INCONCLUSIVE),
    ("Tests run: 2, Failures: 0, Errors: 0, Skipped: 2", SignalStatus.INCONCLUSIVE),
    ("Tests run: 2, Failures: 0, Errors: 0, Skipped: 0", SignalStatus.PASSED),
])
def test_maven_needs_executed_tests_when_counted_and_accepts_a_clean_quiet_exit(tmp_path: Path, output: str,
                                                                                 status: SignalStatus) -> None:
    tests = [o for o in classify_shell_verification("mvn -q test", output, exit_code=0, root=tmp_path) if o.kind == "tests"]
    assert len(tests) == 1 and tests[0].status == status


@pytest.mark.parametrize("extra", ["--future-selector=fast", "-DfutureSelector=fast", "extra-goal", "-P fast"])
def test_unparsed_maven_tokens_never_claim_full_scope(tmp_path: Path, extra: str) -> None:
    observations = classify_shell_verification(f"mvn -q test {extra}", QUIET_MVN_OK, exit_code=0, root=tmp_path)
    assert observations and all(o.scope != "full" for o in observations)
    assert not any(o.kind == "tests" and o.status == SignalStatus.PASSED for o in observations)


@pytest.mark.parametrize(("output", "status"), [("Ran 0 tests in 0.001s\nOK", SignalStatus.INCONCLUSIVE),
                                                ("Ran 2 tests in 0.001s\nOK", SignalStatus.PASSED)])
def test_unittest_recognizes_positive_and_vacuous_results(tmp_path: Path, output: str, status: SignalStatus) -> None:
    result = classify_shell_verification("python -m unittest", output, exit_code=0, root=tmp_path, tools=GENERIC_TOOLS)
    assert len(result) == 1 and result[0].status == status


def _session(root: Path) -> ExecutorSession:
    return ExecutorSession(session_id="synthetic", root=root, settings=SessionSettings(Profile.VIEWS, False, VisibilityArm.HYBRID),
                           profile=load_profile("generic"), state_fn=lambda _: "workspace-fp")


def _observe(session: ExecutorSession, command: str, *, failed: bool = False) -> list[str]:
    return session.observe_tool(tool="bash", status="completed", tool_input={"command": command},
                                output="Tests: 1 failed, 1 total" if failed else "Tests: 1 passed, 1 total",
                                metadata={"exit": 1 if failed else 0})


def _claim(session: ExecutorSession, sid: str, **requirements: object) -> None:
    session.verb("evoh_commit", {"subgoal": sid, "description": "prove the service cannot lose acknowledged writes",
                                "status": "active", **requirements})
    session.verb("evoh_commit", {"subgoal": sid, "status": "claimed"})


def test_undeclared_goal_is_only_evidence_linked_and_later_tests_reopen_build_goal(tmp_path: Path) -> None:
    session = _session(tmp_path)
    build = _observe(session, "npm run build")[-1]
    _claim(session, "durability")
    rendered = session.verb("evoh_commit", {"subgoal": "durability", "status": "verified", "evidence": build})
    assert session.subgoals["durability"].status == SubgoalStatus.EVIDENCE_LINKED
    assert "[verified] durability" not in rendered
    assert "command `npm run build`; scope full" in rendered
    _observe(session, "npm test", failed=True)
    assert session.subgoals["durability"].status == SubgoalStatus.OPEN


def test_declared_goal_requires_each_cited_kind_and_minimum_scope(tmp_path: Path) -> None:
    session = _session(tmp_path)
    build = _observe(session, "npm run build")[-1]
    _claim(session, "fix", required_evidence={"kinds": ["compile", "tests"], "min_scope": "full"})
    with pytest.raises(VerbError, match="required tests"):
        session.verb("evoh_commit", {"subgoal": "fix", "status": "verified", "evidence": build})
    targeted = _observe(session, "npm test -- user.test.ts")[-1]
    with pytest.raises(VerbError, match="required tests"):
        session.verb("evoh_commit", {"subgoal": "fix", "status": "verified", "evidence": [build, targeted]})
    full = _observe(session, "npm test")[-1]
    session.verb("evoh_commit", {"subgoal": "fix", "status": "verified", "evidence": [build, full]})
    assert session.subgoals["fix"].status == SubgoalStatus.VERIFIED
    _observe(session, "npm run build", failed=True)
    assert session.subgoals["fix"].status == SubgoalStatus.OPEN


def test_evidence_requirements_survive_json_state_round_trip(tmp_path: Path) -> None:
    session = _session(tmp_path)
    build = _observe(session, "npm run build")[-1]
    tests = _observe(session, "npm test")[-1]
    _claim(session, "declared", required_evidence={"kinds": ["compile", "tests"], "min_scope": "full"})
    session.verb("evoh_commit", {"subgoal": "declared", "status": "verified", "evidence": [build, tests]})
    _claim(session, "undeclared")
    session.verb("evoh_commit", {"subgoal": "undeclared", "status": "verified", "evidence": tests})
    restored = _session(tmp_path)
    restored.restore_state(json.loads(json.dumps(session.to_state())))
    assert restored.subgoals["declared"].required_kinds == ("compile", "tests")
    assert restored.subgoals["declared"].evidence_ids == (build, tests)
    assert restored.subgoals["undeclared"].status == SubgoalStatus.EVIDENCE_LINKED
    _observe(restored, "npm run build", failed=True)
    assert restored.subgoals["declared"].status == SubgoalStatus.OPEN
    assert restored.subgoals["undeclared"].status == SubgoalStatus.OPEN


@pytest.mark.parametrize("narrow", ["npm test -- user.test.ts", "npm test --workspace api", "cd sub && npm test", "npm test --unknown"])
def test_non_full_pass_cannot_discharge_full_failure(tmp_path: Path, narrow: str) -> None:
    session = _session(tmp_path)
    _observe(session, "npm test", failed=True)
    _observe(session, narrow)
    assert session.subgoals["ob:tests"].status == SubgoalStatus.OPEN
    assert session.subgoals["ob:tests"].required_scope == "full"
    _observe(session, "npm test")
    assert session.subgoals["ob:tests"].status == SubgoalStatus.VERIFIED


def test_auto_obligation_cannot_be_manually_verified_with_wrong_kind(tmp_path: Path) -> None:
    session = _session(tmp_path)
    _observe(session, "npm test", failed=True)
    build = _observe(session, "npm run build")[-1]
    for status in ("active", "claimed"):
        session.verb("evoh_commit", {"subgoal": "ob:tests", "status": status})
    with pytest.raises(VerbError, match="required tests|illegal transition"):
        session.verb("evoh_commit", {"subgoal": "ob:tests", "status": "verified", "evidence": build})
    with pytest.raises(VerbError, match="required tests"):
        session._check_evidence(build, session.current_state(), subgoal=session.subgoals["ob:tests"])


def test_obligation_histories_match_an_independent_scope_model(tmp_path: Path) -> None:
    """Exhaustive bounded traces: only a full pass discharges an existing full obligation."""
    actions = [("npm test", True), ("npm test", False), ("npm test -- user.test.ts", False),
               ("npm test --workspace api", False), ("npm test --unknown", False)]
    for history in product(actions, repeat=4):
        session = _session(tmp_path)
        _observe(session, "npm test", failed=True)
        expected = SubgoalStatus.OPEN
        for command, failed in history:
            if failed:
                expected = SubgoalStatus.OPEN
            elif command == "npm test":
                expected = SubgoalStatus.VERIFIED
            _observe(session, command, failed=failed)
            assert session.subgoals["ob:tests"].status == expected, history


def test_profiles_accept_programs_and_validate_daily_rlm_cap(tmp_path: Path) -> None:
    directory = tmp_path / ".evoh"
    directory.mkdir()
    config = directory / "config.toml"
    config.write_text('[daily]\nprofile="evoh-views+programs"\nrlm_cap_usd_per_day=0.25\n')
    cfg = load_repo_config(tmp_path)
    assert cfg.profile == Profile.VIEWS and cfg.programs and cfg.profile_spec == "evoh-views+programs"
    assert cfg.to_dict()["rlm_cap_usd_per_day"] == 0.25
    assert "evoh_program" in SessionSettings(cfg.profile, cfg.capture, cfg.arm, programs=cfg.programs).tools()
    for invalid in ("nan", "inf", "-1"):
        config.write_text(f'[daily]\nrlm_cap_usd_per_day={invalid}\n')
        cfg = load_repo_config(tmp_path)
        assert cfg.rlm_cap_usd_per_day == 2.0 and cfg.warnings


def test_daily_branch_memory_policy_is_configurable_and_fails_closed(tmp_path: Path) -> None:
    directory = tmp_path / ".evoh"
    directory.mkdir()
    config = directory / "config.toml"
    config.write_text('[daily]\nother_branch="caveat"\n')
    assert load_repo_config(tmp_path).other_branch == "caveat"
    assert load_repo_config(tmp_path).to_dict()["other_branch"] == "caveat"
    config.write_text('[daily]\nother_branch="allow"\n')
    cfg = load_repo_config(tmp_path)
    assert cfg.other_branch == "suppress" and cfg.warnings


def test_all_component_matrix_and_applied_provenance(tmp_path: Path) -> None:
    cfg = replace(load_repo_config(tmp_path), profile=Profile.FULL, programs=True)
    tree = {p: "{}" for p in ("systemprompt.md", "skills/test/SKILL.md", "sub_agents/test/AGENT.md", "scripts/test.py",
                              "policies/c9_coordination.json", "policies/c10_work.json", "policies/c12_budget.json",
                              "programs/test/PROGRAM.md")}
    tree["policies/c9_coordination.json"] = '{"recall_top_k": 3}'
    tree["policies/c10_work.json"] = '{"required_checks": [{"kind": "compile"}]}'
    projected = capability_matrix(tmp_path, config=cfg, tree=tree, applied=True, exec_store="read-only")
    rows = {r["component"]: r for r in projected["components"]}
    assert len(rows) == 9 and rows["C10"]["status"] == "advisory" and rows["C11"]["status"] == "active"
    assert rows["C9"]["status"] == "partial" and "recall_top_k" in rows["C9"]["active_fields"]
    assert rows["C12"]["status"] == "partial" and projected["projected"]
    assert harness_provenance(tmp_path)["tree_id"] is None
    base = tmp_path / ".evoh/daily_harness"
    base.mkdir(parents=True)
    (base / "settings.json").write_text(json.dumps({"tree_id": "tree:synthetic", "tree_fingerprint": "abc",
                                                  "components": list(tree), "applied": {"written": {"scripts": []}}}))
    actual = capability_matrix(tmp_path, config=cfg)
    assert actual["harness"]["tree_id"] == "tree:synthetic" and not actual["projected"]
    assert actual["components"][-1]["status"] == "inactive"
    assert all(r["status"] == "inactive" for r in actual["components"] if r["component"] != "C12")
    c12 = next(r for r in actual["components"] if r["component"] == "C12")
    assert c12["status"] == "partial" and "kernel default" in c12["reason"]


def test_c10_advisory_reads_belief_without_continuation_or_command_execution(tmp_path: Path) -> None:
    session = _session(tmp_path)
    policy = tmp_path / ".evoh/policies/c10_work.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"required_checks": [{"kind": "module_tests"}, {"kind": "command", "target": "unit"}]}))
    before = session.summary()
    advisory = c10_advisory(tmp_path, session)
    assert advisory["mode"] == "advisory"
    assert [r["status"] for r in advisory["checks"]] == ["not_run", "inconclusive"]
    assert "no forced continuation" in render_c10_advisory(tmp_path, session)
    assert session.summary() == before
    session.verification_tools = JVM_TOOLS
    session.observe_tool(tool="bash", status="completed", tool_input={"command": "mvn -q test"},
                         output=QUIET_MVN_OK, metadata={"exit": 0})
    assert c10_advisory(tmp_path, session)["checks"][0]["status"] == "passed"


def test_c10_openjml_policy_maps_to_observed_openjml_belief(tmp_path: Path) -> None:
    session = _session(tmp_path)
    session.verification_tools = JVM_TOOLS
    session.openjml_bins = ("/opt/synthetic/openjml",)
    policy = tmp_path / ".evoh/policies/c10_work.json"
    policy.parent.mkdir(parents=True)
    policy.write_text('{"required_checks": [{"kind": "openjml_esc"}]}')
    ids = session.observe_tool(tool="bash", status="completed", tool_input={"command": "/opt/synthetic/openjml --esc --progress A.java"},
                               output="Valid: 1\nInvalid: 0\nInfeasible: 0\nTimeout: 0\nError: 0\nSkipped: 0\n", metadata={"exit": 0})
    assert ids and ids[0].startswith("belief:openjml:")
    check = c10_advisory(tmp_path, session)["checks"][0]
    assert check["kind"] == "openjml_esc" and check["status"] == "passed" and check["entry"] == ids[0]


JAVA = """package p;
public class A {
  public void value(int x) {}
  public void value(String x) {}
  private void hidden() {}
  public void wrapper() { value(1); }
  class Nested { public void nestedOnly() {} }
}
"""


def _java(tmp_path: Path) -> str:
    src = tmp_path / "src/main/java/p/A.java"
    src.parent.mkdir(parents=True)
    src.write_text(JAVA)
    return "src/main/java/p/A.java"


def _entry(rel: str, line: int, method: str, relation: str) -> dict[str, object]:
    return {"pointer": f"{rel}:{line}", "method": method, "relation": relation}


def test_java_oracle_checks_public_modifiers_and_reports_completeness(tmp_path: Path) -> None:
    rel = _java(tmp_path)
    args = {"class_name": "p.A"}
    private = oracle_java_entry_point(tmp_path, args, {"entry_points": [_entry(rel, 5, "hidden", "public_entry")]}, "h")
    assert not private.passed and private.invalid and private.answer_verified is False
    assert private.pointers_valid and private.relations_valid is False
    one = _entry(rel, 3, "value", "public_entry")
    partial = oracle_java_entry_point(tmp_path, args, {"entry_points": [one]}, "h")
    assert partial.pointers_valid and partial.relations_valid and partial.complete is False
    # Completeness is reported, not required: a correct partial answer passes (S2).
    assert partial.passed and not partial.answer_verified
    entries = [one, _entry(rel, 4, "value", "public_entry"), _entry(rel, 6, "wrapper", "public_entry")]
    full = oracle_java_entry_point(tmp_path, args, {"entry_points": entries}, "h")
    assert full.passed and full.complete and full.answer_verified
    nested = oracle_java_entry_point(tmp_path, args, {"entry_points": [_entry(rel, 7, "nestedOnly", "public_entry")]}, "h")
    assert not nested.passed


def test_java_method_completeness_includes_overloads_and_delegates(tmp_path: Path) -> None:
    rel = _java(tmp_path)
    entries = [_entry(rel, 3, "value", "overload"), _entry(rel, 4, "value", "overload")]
    partial = oracle_java_entry_point(tmp_path, {"class_name": "A", "method_name": "value"}, {"entry_points": entries}, "h")
    assert partial.passed and not partial.complete and partial.claims()["answer_verified"] is False
    full = oracle_java_entry_point(tmp_path, {"class_name": "A", "method_name": "value"},
                                   {"entry_points": [*entries, _entry(rel, 6, "wrapper", "delegate")]}, "h")
    assert full.passed and full.claims()["complete"] is True


def test_java_oracle_does_not_attribute_anonymous_class_methods_to_outer_class(tmp_path: Path) -> None:
    source = tmp_path / "A.java"
    source.write_text("class A {\n public void outer() {}\n Object o = new Object() {\n public void inner() {}\n };\n}\n")
    report = oracle_java_entry_point(tmp_path, {"class_name": "A"}, {"entry_points": [_entry("A.java", 2, "outer", "public_entry")]}, "h")
    assert report.passed and report.complete
    nested = oracle_java_entry_point(tmp_path, {"class_name": "A"}, {"entry_points": [_entry("A.java", 4, "inner", "public_entry")]}, "h")
    assert not nested.passed


@pytest.mark.parametrize("bad", [4, "not-an-array", {"x": 1}])
def test_oracles_reject_malformed_output_collections(tmp_path: Path, bad: object) -> None:
    _java(tmp_path)
    assert not oracle_file_line(tmp_path, {}, {"pointers": bad}, "h").passed
    assert not oracle_java_entry_point(tmp_path, {"class_name": "A"}, {"entry_points": bad}, "h").passed


def test_pointer_summaries_are_unique_but_per_entry_diagnostics_survive(tmp_path: Path) -> None:
    _java(tmp_path)
    entry = _entry("Missing.java", 1, "value", "target")
    report = oracle_java_entry_point(tmp_path, {"class_name": "A", "method_name": "value"},
                                     {"entry_points": [entry, entry], "pointers": ["Missing.java:1", "Missing.java:1"]}, "h")
    assert report.invalid == ("Missing.java:1",)
    assert len([d for d in report.details if d.get("pointer") == "Missing.java:1"]) == 2
    result = ProgramResult("test", "h", True, False, {}, ("Missing.java:1", "Missing.java:1"), (),
                           ("Missing.java:1", "Missing.java:1"), 0, 0.0, oracle_details=report.details)
    assert result.to_dict()["invalid_pointers"] == ("Missing.java:1",)
    assert result.pointers == ("Missing.java:1",) and result.executor_view()["rejected_pointers"] == ["Missing.java:1"]


def test_pointer_oracle_never_claims_to_verify_answer(tmp_path: Path) -> None:
    rel = _java(tmp_path)
    report = oracle_file_line(tmp_path, {}, {"pointers": [f"{rel}:1"], "answer": "fiction"}, "h")
    assert report.passed and report.pointers_valid
    assert report.complete is None and report.relations_valid is None and not report.answer_verified
    result = ProgramResult("test", "h", True, False, {"answer": "fiction"}, (), report.verified, (), 0, 0.0,
                           accepted=True, oracle_claims=report.claims())
    assert result.executor_view()["oracle_claims"]["answer_verified"] is False


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="C11 has no unsandboxed fallback")
def test_incomplete_seed_output_is_returned_with_complete_false_by_the_real_program_runtime(tmp_path: Path) -> None:
    from core.config import ModelRef
    from core.ledger import BudgetLedger, ObservableUnits
    from core.programs import ProgramRuntime, SEED_PROGRAMS_DIR, load_program_from_dir
    from core.rlm_runtime import GatewaySubCallBridge

    (tmp_path / "A.java").write_text("class A {\n" + "".join(f"public void method{i}() {{}}\n" for i in range(100)) + "}\n")
    bridge = GatewaySubCallBridge(ledger=BudgetLedger(ObservableUnits(requests=1, max_output_tokens=100, wall_seconds=30)),
                                  model=ModelRef.parse("mock/mock"), custom_handler=lambda *_: "not called", replayed=True)
    result = ProgramRuntime().execute(load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points"),
                                      args={"class_name": "A"}, workspace_root=tmp_path, bridge=bridge)
    assert result.ok and not result.abstained and len(result.output["entry_points"]) < 100
    assert result.oracle_claims["pointers_valid"] is True and result.oracle_claims["relations_valid"] is True
    assert result.oracle_claims["complete"] is False and result.oracle_claims["answer_verified"] is False
    # The bounded program shortens its output; every entry it returns is verified, so the answer is returned (S2).
    assert result.oracle_verified is True and result.accepted
    view = result.executor_view()
    # `complete` stays private (the session record and the lifecycle report read it); the executor gets the verified
    # entries and the count of entries the output bound dropped (decision 2c).
    assert not view.get("abstained") and "complete" not in view["oracle_claims"] and view["entry_points"]
    assert view["omitted_entries"] > 0


def test_lifecycle_report_does_not_conflate_pointer_and_answer_verification() -> None:
    from core.lifecycle_report import _Tally, _program_calls

    tally = _Tally()
    _program_calls(tally, {"program_calls": [{"accepted": True, "oracle_claims": {
        "pointers_valid": True, "relations_valid": None, "complete": None, "answer_verified": False}}]}, "synthetic", None)
    assert tally.n["c11.accepted"] == 1 and tally.n["c11.pointers_valid"] == 1
    assert tally.n["c11.answer_verified"] == 0 and tally.n["c11.complete"] == 0


def test_abstention_does_not_count_as_reliable_program_call(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import p_studies
    from core.evo_runner import EvoTaskRunner

    monkeypatch.setattr(p_studies, "_sidecar_session", lambda _: {"program_calls": [
        {"program_hash": "h", "ok": True, "abstained": True},
        {"program_hash": "h", "ok": True, "abstained": False, "oracle_verified": True, "oracle_kind": "java_entry_point"},
    ]})
    row = EvoTaskRunner._program_reliability([SimpleNamespace(run_dir="synthetic")])[0]
    assert row["calls"] == 2 and row["ok"] == 1 and row["abstained"] == 1


def test_bpe_manager_requires_real_evidence_and_does_not_overclaim() -> None:
    manager = BPESEManager(task_id="synthetic", initial_source_fp="fp")
    manager.commit("goal", description="durability")
    manager.commit("goal", status=SubgoalStatus.CLAIMED)
    with pytest.raises(ValueError, match="fresh, passing"):
        manager.commit("goal", status=SubgoalStatus.VERIFIED, evidence_pointer="invented")
    signal = SignalRecord("s1", "r", "compile", "npm", "1", "npm run build", "c", "fp", "d", "all",
                          SignalStatus.PASSED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0)
    manager.record_signal(signal)
    manager.commit("goal", status=SubgoalStatus.VERIFIED, evidence_pointer="s1")
    assert manager.subgoals["goal"].status == SubgoalStatus.EVIDENCE_LINKED
    manager.record_signal(replace(signal, signal_id="s2", signal_kind="tests", status=SignalStatus.FAILED))
    assert manager.subgoals["goal"].status == SubgoalStatus.OPEN


def test_bpe_declared_evidence_checks_multiple_kinds_and_empty_edit_list_freshness() -> None:
    manager = BPESEManager(task_id="synthetic", initial_source_fp="fp")
    manager.commit("goal", description="test-backed build", required_kinds=["compile", "tests"], required_scope="full")
    manager.commit("goal", status=SubgoalStatus.CLAIMED)
    build = SignalRecord("s1", "r", "compile", "npm", "1", "npm run build", "c", "fp", "d", "all",
                         SignalStatus.PASSED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0)
    manager.record_signal(build)
    with pytest.raises(ValueError, match="declared kinds"):
        manager.commit("goal", status=SubgoalStatus.VERIFIED, evidence_pointer="s1")
    manager.record_signal(replace(build, signal_id="s2", signal_kind="tests", command="npm test"))
    manager.commit("goal", status=SubgoalStatus.VERIFIED, evidence_pointers=["s1", "s2"])
    assert manager.subgoals["goal"].status == SubgoalStatus.VERIFIED
    manager.track(source_fp="new-fp")
    assert manager.subgoals["goal"].status == SubgoalStatus.OPEN


def test_bpe_full_obligation_cannot_be_closed_with_a_targeted_pass() -> None:
    manager = BPESEManager(task_id="synthetic", initial_source_fp="fp")
    failed = SignalRecord("s1", "r", "tests", "npm", "1", "npm test", "c", "fp", "d", "all",
                          SignalStatus.FAILED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0)
    manager.record_signal(failed)
    manager.commit("ob:tests", status=SubgoalStatus.ACTIVE)
    manager.commit("ob:tests", status=SubgoalStatus.CLAIMED)
    manager.record_signal(replace(failed, signal_id="s2", status=SignalStatus.PASSED, coverage="tests:unit"))
    with pytest.raises(ValueError, match="minimum scope"):
        manager.commit("ob:tests", status=SubgoalStatus.VERIFIED, evidence_pointer="s2")
    assert manager.subgoals["ob:tests"].status != SubgoalStatus.VERIFIED
