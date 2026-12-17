"""Phase 0 tests: Tier A validity and defect fixes (A1–A13) + scoreboard harness."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import time

import pytest

from core.assignment import ExposureLedger
from core.b1_analyzer import extract_repl_code
from core.b2_library import MAX_PROCEDURE_CHARS, LessonCandidate, LibraryConsolidator
from core.b3_allocator import (
    DEFAULT_LAMBDA_COST,
    DEFAULT_STAGE_COST_WEIGHT,
    ArmOutcome,
    NestedTaskLog,
    compute_allocation_reward,
    compute_quality_score,
    load_nested_task_log,
    save_nested_task_log,
)
from core.config import DEFAULT_ROLES, resolve_config
from core.executor_state import ExecutorSession, SessionSettings, SubgoalStatus
from core.h2_selection import _fallback, _render_pool, Selection
from core.launcher import ensure_outside_repo_workspace_root
from core.ledger import BudgetLedger, ObservableUnits, SpendCapReached
from core.memory_backend import ExplicitStoreBackend, MemoryItem
from core.p_assign import (
    default_manifest_path,
    ManifestMissingError,
    SplitRoutingError,
    load_frozen_manifest,
    resolve_task_splits,
)

DEFAULT_MANIFEST_PATH = default_manifest_path()  # the configured frozen manifest ([paths].manifests)
from core.prompts_v2 import MODE_ADAPTED, MODE_CODE_FAITHFUL, assert_prompt_p12_clean, compose_job
from core.records import (
    EvidenceChannels,
    EvidenceClass,
    ExecutionIdentity,
    SourcePointer,
    SplitKind,
)
from core.recursion_v2 import RecursionHooks, run_adapted_nested_sequential, run_code_faithful_sequential
from core.registry import build_default_registry
from core.rlm_runtime import GatewaySubCallBridge, HarnessCGRuntime
from core.scoreboard import compute_scoreboard
from core.stage6_eval import FinalArmObservation, FinalTaskSpec, run_stage6_final_evaluation
from core.store import KnowledgeStore, STOP_WORDS, tokenize
from core.stream import StreamRunner, StreamTask, TaskOutcome
from core.substrate_v2 import RunView
from core.verifiers import run_live_verifiers, verify_p6_request_comparison, verify_p10_manifest_dict


def test_a1_heldout_and_vault_refused_and_stage6_precheck(tmp_path: Path) -> None:
    manifest = load_frozen_manifest(DEFAULT_MANIFEST_PATH)
    assert manifest, "frozen manifest must exist in repository"
    holdout_task = next(tid for tid, info in manifest.items() if info.split == SplitKind.HOLDOUT)
    vault_task = next(tid for tid, info in manifest.items() if info.split == SplitKind.VAULT)
    dev_task = next(tid for tid, info in manifest.items() if info.split == SplitKind.DEV and not info.addendum)
    raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    frozen_group = next(r["group_id"] for r in raw["assignments"] if dev_task in r["task_ids"])

    # DEV succeeds and returns the real manifest group id (not a synthetic "grp:<task>")
    res = resolve_task_splits([dev_task], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=True)
    assert res[dev_task].group_id == frozen_group
    assert res.group_ids() == {dev_task: frozen_group}
    assert res.group_splits() == {frozen_group: SplitKind.DEV}
    assert res[dev_task].split == SplitKind.DEV

    # Planted HOLDOUT and VAULT tasks are refused for learning arms
    with pytest.raises(SplitRoutingError):
        resolve_task_splits([dev_task, holdout_task], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=True)
    with pytest.raises(SplitRoutingError):
        resolve_task_splits([vault_task], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=True)

    # Fail closed: an unknown task is refused on learning arms (strict by default, cannot be relaxed) ...
    with pytest.raises(SplitRoutingError, match="not in the frozen manifest"):
        resolve_task_splits(["gson-not-a-task"], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=True)
    with pytest.raises(SplitRoutingError):
        resolve_task_splits(["gson-not-a-task"], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=True, strict_unknown=False)
    # ... a task the screen excluded is unknown too, and a non-learning arm that opts out of strictness
    # gets an unlisted task as the most restrictive split, never DEV.
    excluded = str(raw["excluded"][0]["task_id"])
    with pytest.raises(SplitRoutingError):
        resolve_task_splits([excluded], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=True)
    lax = resolve_task_splits([excluded], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=False, strict_unknown=False)
    assert lax[excluded].split == SplitKind.PROSPECTIVE and lax[excluded].source == "unlisted"
    with pytest.raises(SplitRoutingError):
        resolve_task_splits([excluded], manifest_path=DEFAULT_MANIFEST_PATH, learning_arm=False, strict_unknown=True)

    # A missing manifest raises instead of returning an empty index (which used to make everything DEV)
    with pytest.raises(ManifestMissingError):
        load_frozen_manifest(tmp_path / "absent.json")
    with pytest.raises(ManifestMissingError):
        resolve_task_splits([dev_task], manifest_path=tmp_path / "absent.json", learning_arm=True)

    # StreamRunner refuses HOLDOUT task on a learning arm
    with pytest.raises(SplitRoutingError):
        StreamRunner(
            out_dir=tmp_path / "stream",
            arms=["learn"],
            tasks=[StreamTask(holdout_task, 1.0)],
            runner=lambda ctx: TaskOutcome(True, 0.0),
            learning_arms=["learn"],
            manifest_path=DEFAULT_MANIFEST_PATH,
        )

    # Stage 6 checks VAULT single-use BEFORE calling arm_runner
    from core.assignment import ExposureViolationError, TaskCandidate, assign_splits, group_tasks

    cand = TaskCandidate(
        task_id="t-v",
        repository="gson",
        presentation="hard",
        band="band",
        timestamp="2026-12-08T00:00:00Z",
        patch_id="p1",
        normalized_diff_hash="h1",
    )
    groups = group_tasks([cand])
    man = assign_splits(groups, b"secret-k", protocol_id="p-test", min_tasks_per_block=1, shares=(0.0, 0.0, 1.0))
    vg = man.assignments[0].group_id
    exp_ledger = ExposureLedger(man)
    exp_ledger.record_vault_final_use(vg, decision_id="prior", observed_delta=0.0, timestamp="2026-12-08T00:00:00Z")
    called = []

    def _boom(task: FinalTaskSpec, arm: str, rep: int) -> FinalArmObservation:
        called.append((task.task_id, arm, rep))
        return FinalArmObservation(task.task_id, task.group_id, task.repository, arm, rep, True, 1.0, 1.0)

    spec = FinalTaskSpec("t-v", vg, "gson", "b1", SplitKind.VAULT, "snap1")
    with pytest.raises(ExposureViolationError, match="single-use"):
        run_stage6_final_evaluation(
            protocol_id="p",
            tasks=[spec],
            arms=["stock"],
            replicates=1,
            generic_component_texts={"systemprompt.md": "generic"},
            exposure_ledger=exp_ledger,
            arm_runner=_boom,
        )
    assert called == [], "Stage 6 must refuse reused VAULT before running any arm"


def test_a2_workspaces_relocate_outside_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_inner = Path(__file__).resolve().parents[1] / "ws_test_inside"
    relocated = ensure_outside_repo_workspace_root(repo_inner)
    assert relocated != repo_inner.resolve()
    # Relocated path must not have an enclosing .opencode directory
    for p in (relocated, *relocated.parents):
        assert not (p / ".opencode").is_dir()

    # Already-outside path stays untouched
    outside = tmp_path / "clean_ws"
    assert ensure_outside_repo_workspace_root(outside) == outside.resolve()

    # `evoh pilot` and `evoh author-study` write only where told: --out-dir is required (no default under work/),
    # and the runners are captured, nothing runs.
    import core.author_study as author_study_mod
    import core.pilot as pilot_mod
    from core.cli import main as cli_main

    captured: dict[str, Path] = {}
    monkeypatch.setattr(pilot_mod, "run_pilot", lambda cfg: captured.setdefault("pilot", Path(cfg.pilot_root)) and {})
    monkeypatch.setattr(
        author_study_mod, "run_author_study", lambda cfg: captured.setdefault("study", Path(cfg.study_root)) and {}
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    for cmd in ("pilot", "author-study"):
        with pytest.raises(SystemExit):
            cli_main([cmd, "--task", str(bundle), "--dry-run"])
    assert cli_main(["pilot", "--task", str(bundle), "--dry-run", "--out-dir", str(tmp_path / "p")]) == 0
    assert cli_main(["author-study", "--task", str(bundle), "--dry-run", "--out-dir", str(tmp_path / "s")]) == 0
    work = Path(__file__).resolve().parents[3] / "work"
    assert captured["pilot"] == (tmp_path / "p").resolve() and captured["study"] == tmp_path / "s"
    for p in captured.values():
        # The executor workspaces derived from these roots are relocated out of the repository.
        assert not str(ensure_outside_repo_workspace_root(p / "ws")).startswith(str(work))


def test_a4_b3_labels_regressions_cost_and_persistence(tmp_path: Path) -> None:
    # Missing hidden outcome is excluded (None), never 1.0
    assert compute_quality_score(t0_mandatory_passed=True, hidden_passed=None) is None
    assert compute_allocation_reward(None, 1.0) is None
    # Pass-to-pass regression reduces graded label
    q_clean = compute_quality_score(t0_mandatory_passed=True, hidden_passed=False, hidden_fraction=1.0, p2p_regressions=0)
    q_reg = compute_quality_score(t0_mandatory_passed=True, hidden_passed=False, hidden_fraction=1.0, p2p_regressions=1)
    assert q_clean is not None and q_reg is not None and q_reg < q_clean
    assert DEFAULT_STAGE_COST_WEIGHT >= 10.0  # realistic ratio, not 0.35

    log = NestedTaskLog(
        task_id="t1",
        group_id="grp-1",
        block_id="2026-12",
        split=SplitKind.DEV,
        max_rounds=1,
        arm_outcomes={
            "accept": ArmOutcome("accept", -1, "t1-base1", True, True, 1.0, 1.0, cost_usd=0.04),
            "retry": ArmOutcome("retry", 0, "t1-base2", True, None, 2.0, None, excluded=True),
        },
        boundary_features={},
        lambda_cost=DEFAULT_LAMBDA_COST,
    )
    saved = save_nested_task_log(log, tmp_path / "nested_log.json")
    loaded = load_nested_task_log(saved)
    assert loaded.task_id == "t1"
    assert loaded.block_id == "2026-12"
    assert loaded.arm("retry").quality_score is None
    assert loaded.arm("retry").excluded is True


def test_a5_memory_render_stop_words_update_cap_and_stable_ch_ids(tmp_path: Path) -> None:
    assert "reproduce" not in STOP_WORDS
    assert "reproduce" in tokenize("always reproduce the bug first")

    backend = ExplicitStoreBackend(tmp_path / "mem")
    # Oversized first lesson is skipped instead of causing empty render
    items = [
        MemoryItem("les:huge", "evoh/exec/gson", "huge", "x" * 5000, 10.0, 1.0),
        MemoryItem("les:small", "evoh/exec/gson", "reproduce", "Run targeted test first.", 5.0, 2.0),
    ]
    rendered = backend.render(items, max_chars=500)
    assert "les:small" in rendered
    assert "les:huge" not in rendered

    # UPDATE length capped and derived_under populated; channel folds don't grow revision IDs
    store = backend.store
    store.register_pointer("ev:r1:1:aaa", kind="event", evidence_class=EvidenceClass.T0)
    cons = LibraryConsolidator(store)
    c1 = LessonCandidate(
        candidate_id="c1",
        task_id="t1",
        group_id="g1",
        scope="evoh/exec/gson",
        cue="reproduce failure with targeted test",
        procedure="A" * 1000,
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r1:1:aaa", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit=None,
    )
    r1 = cons.consolidate_candidate(c1, record_time=10.0)
    assert r1.applied and r1.created_revision_id
    les1 = store.get_lesson(r1.created_revision_id)
    assert les1 is not None and les1.envelope.derived_under

    c2 = LessonCandidate(
        candidate_id="c2",
        task_id="t2",
        group_id="g2",
        scope="evoh/exec/gson",
        cue="reproduce failure with targeted test case",
        procedure="B" * 1000,
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r1:1:aaa", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit=None,
    )
    r2 = cons.consolidate_candidate(c2, record_time=20.0)
    assert r2.applied and r2.created_revision_id
    les2 = store.get_lesson(r2.created_revision_id)
    assert les2 is not None and len(les2.procedure) <= MAX_PROCEDURE_CHARS

    # Repeated channel folds must keep revision ID length bounded (no :ch:xxx:ch:yyy:ch:zzz)
    cur_id = r2.created_revision_id
    for i in range(6):
        store.record_channel_event(cur_id, record_time=30.0 + i, add_exposure=1)
        active = store.list_lessons(scope="evoh/exec/gson", active_only=True)
        assert len(active) == 1
        cur_id = active[0].envelope.id
    assert cur_id.count(":ch:") == 1


def test_a6_prompts_base_count_and_p12_lint() -> None:
    job_r1 = compose_job(mode=MODE_ADAPTED, t=1, base_runs=2)
    assert "2 base rollouts" in job_r1
    assert "THE final harness" not in job_r1
    assert_prompt_p12_clean(job_r1)

    with pytest.raises(ValueError, match="P12"):
        assert_prompt_p12_clean("This is total of 3 rounds remaining.")
    with pytest.raises(ValueError, match="P12"):
        assert_prompt_p12_clean("Compose the final checkpoint now.")


def test_a7_selection_t0_none_and_mixed_fallback() -> None:
    rv_none = RunView(label="c1", run_id="r1", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="fp1", deliverable_text="diff", t0_mandatory_passed=None)
    rv_pass = RunView(label="c2", run_id="r2", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="fp2", deliverable_text="diff", t0_mandatory_passed=True)
    sel = Selection(task_id="t1", mode=MODE_ADAPTED, tag="r1")
    pool, _ = _render_pool({"c1": rv_none, "c2": rv_pass}, sel, t0_gate=True)
    assert list(pool) == ["c2"]
    assert "c1" in sel.filtered_by_t0

    # Mixed-pool fallback picks delivered candidate when no base delivered
    sel2 = Selection(task_id="t1", mode=MODE_ADAPTED, tag="r1", id_map={"A": "c2"})
    assert _fallback(sel2, {"c2": rv_pass}, "mixed", RuntimeError("boom")) is True
    assert sel2.chosen_label == "c2"


def test_a8_repl_bwrap_unix_broker_containment() -> None:
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap not available")
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=100_000, wall_seconds=600.0))
    cfg = resolve_config()
    bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=cfg.role("rlm_sub"),
        role="rlm_sub",
        task_id="t-a8",
        max_sub_calls=4,
        custom_handler=lambda p, r, m: f"echo:{p[:20]}",
    )
    with (
        tempfile.NamedTemporaryFile(prefix=".evoh-isolation-", dir=Path.home()) as host_canary,
        HarnessCGRuntime(bridge, use_bwrap=True, exec_timeout_s=30.0) as rt,
    ):
        rt.start("rollout-a8", context={"x": 42})
        # Sub-call works through Unix socket broker even with --unshare-net!
        r1 = rt.execute("res = llm_query('hello broker'); print(res)")
        assert r1.ok, r1.stderr
        assert "echo:hello broker" in r1.stdout
        # Network is isolated (--unshare-net) and real HOME is not visible
        r2 = rt.execute(
            "import os, socket\n"
            "print('HOME=' + os.environ.get('HOME', ''))\n"
            f"assert not os.path.exists({host_canary.name!r})\n"
            "print('HOST_CANARY_HIDDEN')\n"
            "try:\n"
            "    s = socket.create_connection(('1.1.1.1', 80), timeout=1)\n"
            "    print('NET_OK')\n"
            "except OSError as e:\n"
            "    print('NET_BLOCKED')\n"
        )
        assert r2.ok
        assert "NET_BLOCKED" in r2.stdout
        assert "HOST_CANARY_HIDDEN" in r2.stdout
        assert f"HOME={Path.home()}\n" not in r2.stdout


def test_a9_belief_scope_abandoned_reopen_and_newer_pass(tmp_path: Path) -> None:
    state_holder = ["fp1"]
    sess = ExecutorSession(
        session_id="s1",
        root=tmp_path,
        settings=SessionSettings(profile="hybrid", capture=False, arm="hybrid"),
        state_fn=lambda _: state_holder[0],
    )
    # 1. Full suite fails -> opens ob:tests requiring full scope
    sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o test"},
        output="Tests run: 10, Failures: 1, Errors: 0, Skipped: 0\nBUILD FAILURE",
        metadata={"exit": 1},
    )
    assert sess.subgoals["ob:tests"].status == SubgoalStatus.OPEN

    # 2. Targeted test pass does NOT close full-suite ob:tests
    sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o test -Dtest=FooTest"},
        output="Tests run: 1, Failures: 0, Errors: 0, Skipped: 0\nBUILD SUCCESS",
        metadata={"exit": 0},
    )
    assert sess.subgoals["ob:tests"].status == SubgoalStatus.OPEN

    # 3. Abandoning ob:tests then hitting a new failure reopens it
    sess.verb("evoh_commit", {"subgoal": "ob:tests", "status": "abandoned"})
    assert sess.subgoals["ob:tests"].status == SubgoalStatus.ABANDONED
    sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o test"},
        output="Tests run: 10, Failures: 2, Errors: 0, Skipped: 0\nBUILD FAILURE",
        metadata={"exit": 1},
    )
    assert sess.subgoals["ob:tests"].status == SubgoalStatus.OPEN

    # 4. Full suite passes -> closes ob:tests; user verifies subgoal; newer pass on same state keeps it verified
    created = sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o test"},
        output="Tests run: 10, Failures: 0, Errors: 0, Skipped: 0\nBUILD SUCCESS",
        metadata={"exit": 0},
    )
    tests_ev = [e for e in created if ":tests:" in e][0]
    assert sess.subgoals["ob:tests"].status == SubgoalStatus.VERIFIED
    sess.verb("evoh_commit", {"subgoal": "sg1", "status": "active", "description": "fix bug",
                              "required_evidence": {"kinds": ["tests"], "min_scope": "full"}})
    sess.verb("evoh_commit", {"subgoal": "sg1", "status": "claimed"})
    sess.verb("evoh_commit", {"subgoal": "sg1", "status": "verified", "evidence": tests_ev})
    assert sess.subgoals["sg1"].status == SubgoalStatus.VERIFIED
    # Newer passing test run on the SAME state_fp must NOT reopen sg1
    sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o test"},
        output="Tests run: 10, Failures: 0, Errors: 0, Skipped: 0\nBUILD SUCCESS",
        metadata={"exit": 0},
    )
    assert sess.subgoals["sg1"].status == SubgoalStatus.VERIFIED


def test_a13_scoreboard_dev_only_and_reproduces_t1_calibration_report(tmp_path: Path) -> None:
    from core.registry import RegistryEntry
    from core.scoreboard import failure_score

    reg = build_default_registry()
    sb = compute_scoreboard(reg, phase="phase-0")
    manifest = load_frozen_manifest(DEFAULT_MANIFEST_PATH)

    # DEV only: every run on a HOLDOUT/VAULT/excluded task is outside the development metrics.
    dev = [e for e in reg.entries() if e.task_id in manifest and manifest[e.task_id].split == SplitKind.DEV]
    assert sb.dev_runs == len(dev) == 600
    assert sb.excluded_from_dev == {"EXCLUDED": 34, "HOLDOUT": 24, "VAULT": 18}
    # A planted HOLDOUT run with a decisive signal changes nothing in the DEV metrics.
    planted = RegistryEntry(
        canonical_key="", task_id="planted", group_id="grp-planted", split="HOLDOUT", run_id="p", artifact_sha256="x",
        run_ref="planted::a::p", source_kinds=["p3-calibration"], t0_passed=True, hidden_passed=False,
        calibration_label={"t0_passed": True, "hidden_passed": False}, signals={"gson_diff_fuzz": {"status": "passed"}},
    )
    reg.upsert(planted)
    sb2 = compute_scoreboard(reg, phase="phase-0")
    assert sb2.dev_signal_aucs_t0_pass == sb.dev_signal_aucs_t0_pass and sb2.dev_runs == sb.dev_runs
    assert sb2.excluded_from_dev["HOLDOUT"] == 25

    # Fuzz polarity: "no delta" (passed) is the failure-predicting value; other signals flag on failed.
    assert failure_score("gson_diff_fuzz", "passed") == 1.0 and failure_score("gson_diff_fuzz", "failed") == 0.0
    assert failure_score("pit_changed_lines", "failed") == 1.0 and failure_score("pit_changed_lines", "skipped") is None

    # Reproduction of work/evoh-p-track/p3/calibration/README.md on its own corpus.
    rep = sb.calibration_reproduction
    assert (rep["raw_rows"], rep["empty_diff_rows"], rep["eligible_rows"]) == (174, 2, 172)
    # README: "172 runs ... 33 tasks". Both runs of gson-raf-4e65e6ab36 had empty diffs, so the 172
    # eligible rows cover 32 tasks; the 33 counts the tasks of all 174 rows.
    assert (rep["raw_tasks"], rep["eligible_tasks"]) == (33, 32)
    assert rep["t0_passed"] == 139 and rep["hidden_fail_among_t0_passed"] == 64
    readme_aucs = {  # README table, "Among T0-passed" AUC column (2 decimals)
        "bytecode_api_delta": 0.50, "override_completeness": 0.50, "animal_sniffer": 0.49, "jacoco_changed_lines": 0.60,
        "pit_changed_lines": 0.38, "jfr_delta": 0.46, "spotbugs_delta": 0.51, "gson_diff_fuzz": 0.36,
        "cross_family_review": 0.48, "generated_tests": 0.41,
    }
    for kind, auc in readme_aucs.items():
        assert abs(rep["aucs_t0_passed_source_polarity"][kind] - auc) <= 0.006, kind
    assert abs(rep["aucs_t0_passed_failure_polarity"]["gson_diff_fuzz"] - 0.64) <= 0.006  # "no fuzz delta" 0.64
    table = json.loads((Path(__file__).resolve().parents[3] / "work/evoh-p-track/p3/calibration/calibration_table.json").read_text())
    for kind, entry in table["signals"].items():
        assert rep["aucs_t0_passed_source_polarity"][kind] == entry["vs_hidden_fail_t0_passed"]["auc"], kind
        assert rep["n_t0_passed_per_signal"][kind] == entry["vs_hidden_fail_t0_passed"]["n"], kind

    # rows_rerun.jsonl is merged: a re-run worker's signal replaces the original row's.
    rerun = [json.loads(l) for l in (Path(__file__).resolve().parents[3] / "work/evoh-p-track/p3/calibration/rows_rerun.jsonl").read_text().splitlines() if l.strip()]
    by_key = {e.metadata.get("calibration_key"): e for e in reg.entries() if e.in_t1_calibration}
    expected: dict[tuple[str, str], dict] = {}
    for rr in rerun:  # later re-runs of a worker override earlier ones
        for sig in rr["signals"]:
            expected[(rr["key"], sig["signal_kind"])] = sig
    assert expected and all(by_key[k].signals[kind] == sig for (k, kind), sig in expected.items())
    original = {json.loads(l)["key"]: json.loads(l) for l in (Path(__file__).resolve().parents[3] / "work/evoh-p-track/p3/calibration/rows.jsonl").read_text().splitlines() if l.strip()}
    assert any(
        sig != next((s for s in original[k]["signals"] if s["signal_kind"] == kind), None) for (k, kind), sig in expected.items()
    ), "the re-runs must actually change some recorded signal"

    # CLI writes the snapshot (here into a temporary directory; default is work/evoh-b/scoreboard)
    from core.cli import main as cli_main

    assert cli_main(["scoreboard-snapshot", "--phase", "t", "--out-dir", str(tmp_path)]) == 0
    snap = json.loads((tmp_path / "scoreboard-t.json").read_text())
    assert snap["dev_runs"] == 600 and snap["calibration_reproduction"]["t0_passed"] == 139
    dev_rows = [json.loads(l) for l in (tmp_path / "registry-dev-t.jsonl").read_text().splitlines()]
    assert len(dev_rows) == 600 and {r["split"] for r in dev_rows} == {"DEV"}


def test_a10_a11_a13_verifiers_fence_and_registry(tmp_path: Path) -> None:
    # A11: replies without a code fence are not executed
    code, closed = extract_repl_code("Just plain prose with no code block.")
    assert code == "" and closed is False

    # A10: real request comparison (P6) and real manifest format (P10)
    assert verify_p6_request_comparison({"system": "s", "tools": []}, {"system": "s", "tools": []}).passed
    assert not verify_p6_request_comparison({"system": "s", "tools": []}, {"system": "s", "tools": ["t1"]}).passed

    manifest_raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert verify_p10_manifest_dict(manifest_raw).passed
    vr = run_live_verifiers(
        run_label="phase0-check",
        manifest_dict=manifest_raw,
        out_path=tmp_path / "verifier_report.json",
    )
    assert vr.passed and (tmp_path / "verifier_report.json").is_file()

    # A13: deduplicated run registry keyed by the identity tuple; counts match the source reports
    reg = build_default_registry()
    summary = reg.summary()
    sb = compute_scoreboard(reg, phase="phase-0")
    assert sb.registry_summary["duplicate_keys"] == 0
    assert sb.study_counts["evoh-a-pilot"] == 126
    assert sb.study_counts["evoh-p-track/studies"] == 176 + 327  # calibration and Phase 4 studies
    assert sb.study_counts["evoh-p-track/p4b_pilot"] == 47
    assert sb.study_counts["p3-calibration"] == 174
    assert sum(1 for e in reg.entries() if e.primary_study.startswith("calibration")) == 176
    assert summary["total_unique_runs"] == 676 == 126 + 176 + 327 + 47
    # Every calibration row joined its physical study run (same identity tuple): 174 counted once.
    assert summary["collisions"] == summary["cross_source_merges"] == 174
    assert summary["unmatched_calibration_rows"] == 0
    for e in reg.entries():
        assert e.canonical_key == "|".join(e.identity_tuple())
        assert e.identity_tuple()[2] == e.run_ref and e.run_ref.endswith("::" + e.run_id)
    # The 174 raw calibration rows include the 2 empty-diff runs; the source report's corpus is 172.
    cal = summary["t1_calibration"]
    assert (cal["raw_rows"], cal["empty_diff_rows"], cal["eligible_rows"], cal["eligible_t0_passed"]) == (174, 2, 172, 139)
    empty = sorted(e.run_id for e in reg.calibration_corpus(eligible_only=False) if e.empty_diff)
    assert empty == ["gson-raf-4e65e6ab36-stock-r0", "gson-raf-4e65e6ab36-stock-r1"]

    # Label joins use (study, arm dir, run id): the live pilot's two H2 arms reuse the run ids
    # -inv1/-dom1/-c1, and each run keeps its own arm's recorded steps and cost.
    live = "live-20261204T203721Z"
    report = json.loads((Path(__file__).resolve().parents[3] / "work/evoh-a-pilot" / live / "report.json").read_text())
    for arm in ("h2_adapted", "h2_code_faithful"):
        for row in report[arm]["runs"]:
            if row["label"] in ("inv1", "dom1", "c1"):
                (entry,) = reg.find(run_ref=f"{live}::{arm}::{row['run_id']}")
                assert (entry.steps, entry.cost_usd) == (row["steps"], row["cost_usd"])
    a_c1 = reg.find(run_ref=f"{live}::h2_adapted::gson-d9b5079eaa-c1")[0]
    f_c1 = reg.find(run_ref=f"{live}::h2_code_faithful::gson-d9b5079eaa-c1")[0]
    assert a_c1.steps != f_c1.steps and a_c1.artifact_sha256 != f_c1.artifact_sha256

    # duplicate_keys counts collisions within one source before merging (planted duplicate)
    from core.registry import RegistryEntry, RunRegistry

    dup = RunRegistry()
    base = dict(canonical_key="", task_id="t", group_id="g", split="DEV", run_id="r", artifact_sha256="a", run_ref="s::arm::r")
    dup.upsert(RegistryEntry(**base, source_kinds=["study-progress"]))
    dup.upsert(RegistryEntry(**base, source_kinds=["p3-calibration"]))
    dup.upsert(RegistryEntry(**base, source_kinds=["study-progress"]))
    assert len(dup) == 1 and dup.summary()["cross_source_merges"] == 1 and dup.summary()["duplicate_keys"] == 1

    # Verify new roles in config
    cfg = resolve_config(repo_path=Path(__file__).resolve().parents[1] / "evoh.toml")
    assert cfg.role("probe_writer").canonical == "github-copilot/gpt-6.1-sol#high"
    for r in ("fact_splitter", "lesson_deduplicator", "subcall_crosschecker", "preservation_test_writer", "program_sub"):
        assert "gpt-6-luna" in cfg.role(r).canonical
