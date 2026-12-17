"""Phase 1 L1 gate tests: TaskSpec public/hidden split, frontier/VEK/Maven assessors, forced-DEV addendum.

Slow tests (real Java, OpenJML, Maven, Bubblewrap) run by default; set EVOH_SKIP_SLOW=1 to skip them.
Recorded data is only read; anything an assessor or builder could write to runs on a temporary copy.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest

from core.p_assign import (
    default_manifest_path,
    AddendumError,
    SplitRoutingError,
    load_frozen_manifest,
    resolve_task_splits,
    validate_addendum,
)

DEFAULT_MANIFEST_PATH = default_manifest_path()  # the configured frozen manifest ([paths].manifests)
from core.records import EvidenceClass, SignalStatus, SplitKind
from core.task_spec import (
    FrontierScriptAssessor,
    MavenTaskAssessor,
    SandboxResult,
    SandboxUnavailableError,
    VekOpenJmlAssessor,
    build_frontier_task_specs,
    build_vek_task_specs,
    check_solver_view,
    export_solver_workspace,
    run_sandboxed,
    task_spec_from_maven_bundle,
    write_forced_dev_addendum,
)

from tests.support.research_paths import CON1_AUDIT_ROOT, CON1_V2_GRADER_DIR, FRONTIER_ROOT, VEK_BUNDLES, VEK_ROOT

REPO = Path(__file__).resolve().parents[3]
ADDENDUM = REPO / "work" / "evoh-b" / "assignment" / "addendum-2026-12-08-evoh-b.json"  # listed in the research config
slow = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: real Java/OpenJML/Maven/bwrap")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _copy_vek_source(tmp: Path) -> Path:
    """A private copy of the recorded VEK directory (and its shared `support/`), never written in place."""
    shutil.copytree(VEK_ROOT, tmp / "vek" / VEK_ROOT.name, ignore=shutil.ignore_patterns("data", "target", "__pycache__"))
    shutil.copytree(VEK_ROOT.parent / "support", tmp / "vek" / "support", ignore=shutil.ignore_patterns("__pycache__"))
    return tmp / "vek" / VEK_ROOT.name


# ── Public/hidden separation ─────────────────────────────────────────────────────────────────


def test_phase1_public_hidden_separation_and_addendum(tmp_path: Path) -> None:
    f_specs = build_frontier_task_specs(FRONTIER_ROOT, con1_grader_dir=CON1_V2_GRADER_DIR)
    v_specs = build_vek_task_specs(VEK_BUNDLES)
    assert sorted(s.metadata["frontier_task"] for s in f_specs) == ["CON1", "JML1", "JVM1"]
    assert sorted(s.task_id for s in v_specs) == [
        "vek-t01-statekernel",
        "vek-t02-atomicity",
        "vek-t02-generation",
        "vek-t02-ordering",
        "vek-t02-owner",
        "vek-t02-preservation",
    ]
    # CON1 is graded by the qualified v2 grader, not the v1 checker that falsely rejected 5 candidates.
    con1 = next(s for s in f_specs if s.metadata["frontier_task"] == "CON1")
    assert con1.metadata["grader_version"] == "CON1-v2"
    assert con1.hidden is not None and con1.hidden.grader_dir == CON1_AUDIT_ROOT / "graders" / "CON1-v2"

    # Independent ground truth from the recorded VEK directory: the proven reference and the private suite.
    private_vek = {_sha(VEK_ROOT / "src" / "StateKernel.java"): "reference StateKernel.java"}
    private_vek |= {_sha(p): f"private test {p.name}" for p in (VEK_ROOT / "test").glob("*.java")}
    for sp in [*f_specs, *v_specs]:
        sv = sp.solver_view()
        assert sv.hidden is None
        ws = export_solver_workspace(sp, tmp_path / sp.task_id)
        files = [p for p in ws.rglob("*") if p.is_file()]
        assert files
        assert not (ws / "Check.java").exists() and not (ws / "test").exists()
        if sp.task_type == "vek_openjml":
            leaked = [private_vek[_sha(p)] for p in files if _sha(p) in private_vek]
            assert not leaked, f"{sp.task_id} solver view leaks {leaked}"
            assert {p.relative_to(ws).as_posix() for p in files} == {
                "TASK.md", "semantics.md", "check.sh", "task.json", "src/StateKernel.java", "src/Scheduler.java", "src/RetryDriver.java"
            }
            start = (ws / "src" / "StateKernel.java").read_text()
            assert start != (VEK_ROOT / "src" / "StateKernel.java").read_text()
        else:
            graders = [FRONTIER_ROOT / "graders" / sp.metadata["frontier_task"] / "Check.java", CON1_AUDIT_ROOT / "graders" / "CON1-v2" / "Check.java"]
            refs = list((FRONTIER_ROOT / "reference" / sp.metadata["frontier_task"]).glob("*"))
            secret = {_sha(p) for p in (*graders, *refs)}
            assert not any(_sha(p) in secret for p in files)

    # The check can fail: a planted reference implementation and a planted private test are both caught.
    vek = v_specs[0]
    planted = tmp_path / "planted"
    shutil.copytree(vek.public.workspace_dir, planted)
    shutil.copyfile(VEK_ROOT / "src" / "StateKernel.java", planted / "src" / "StateKernel.java")
    (planted / "notes").mkdir()
    shutil.copyfile(VEK_ROOT / "test" / "HistoryTest.java", planted / "notes" / "renamed.txt")
    violations = check_solver_view(vek, planted)
    assert any("StateKernel.java" in v for v in violations) and any("renamed.txt" in v for v in violations)
    bad = dataclasses.replace(vek, public=dataclasses.replace(vek.public, workspace_dir=planted))
    with pytest.raises(RuntimeError, match="separation violated"):
        export_solver_workspace(bad, tmp_path / "bad-export")

    # The committed forced-DEV addendum is valid against the frozen manifest and covers every task.
    manifest = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    doc = json.loads(ADDENDUM.read_text(encoding="utf-8"))
    rows = validate_addendum(doc, manifest, name=ADDENDUM.name)
    added = {t for r in rows for t in r["task_ids"]}
    assert {s.task_id for s in [*f_specs, *v_specs]} <= added
    assert all(r["split"] == "DEV" for r in rows)
    # Re-generating it from the specs (into a temporary path) yields the same assignment rows.
    composed_ids = {t for r in rows if r["source"] == "composed" for t in r["task_ids"]}
    assert len(composed_ids) >= 2
    regen = write_forced_dev_addendum([*v_specs, *f_specs], tmp_path / "addendum.json", addendum_id="t", replaces=ADDENDUM)
    regen_rows = json.loads(regen.read_text())["assignments"]
    assert regen_rows == [r for r in doc["assignments"] if r["source"] != "composed"]
    # Without discounting the committed version, the same tasks cannot be added twice.
    with pytest.raises(AddendumError, match="only add new tasks"):
        write_forced_dev_addendum(f_specs, tmp_path / "again.json", addendum_id="t2")

    # Default loading includes the evoh-b addendum: every task resolves to DEV with its real group.
    res = resolve_task_splits(sorted(added), learning_arm=True)
    assert {info.addendum for info in res.values()} == {ADDENDUM.name}
    assert res["frontier-con1"].group_id == "add-frontier-con1"
    assert res["vek-t02-ordering"].group_id == res["vek-t01-statekernel"].group_id == "add-vek-statekernel"


def test_phase1_addendum_rules_fail_closed(tmp_path: Path) -> None:
    manifest = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    doc = json.loads(ADDENDUM.read_text(encoding="utf-8"))
    holdout_task = next(t for a in manifest["assignments"] if a["split"] == "HOLDOUT" for t in a["task_ids"])
    holdout_group = next(a["group_id"] for a in manifest["assignments"] if a["split"] == "HOLDOUT")
    dev_group = next(a["group_id"] for a in manifest["assignments"] if a["split"] == "DEV")

    def variant(**row_changes: object) -> dict:
        d = json.loads(json.dumps(doc))
        d["assignments"][0].update(row_changes)
        return d

    with pytest.raises(AddendumError, match="forced-DEV only"):
        validate_addendum(variant(split="HOLDOUT"), manifest)
    with pytest.raises(AddendumError, match="only add new tasks"):
        validate_addendum(variant(task_ids=[holdout_task]), manifest)
    with pytest.raises(AddendumError, match="must be new"):
        validate_addendum(variant(group_id=holdout_group), manifest)
    with pytest.raises(AddendumError, match="only DEV ancestry"):
        validate_addendum(variant(ancestry_group_ids=[dev_group, holdout_group]), manifest)
    with pytest.raises(AddendumError, match="not a forced-DEV rule"):
        validate_addendum(variant(source="raf"), manifest)
    stale = json.loads(json.dumps(doc))
    stale["base_manifest_sha256"] = "0" * 64
    with pytest.raises(AddendumError, match="not an addendum"):
        validate_addendum(stale, manifest)
    # A broken addendum passed explicitly makes loading fail (no silent skip).
    broken = tmp_path / "addendum-broken.json"
    broken.write_text(json.dumps(variant(split="VAULT")))
    with pytest.raises(AddendumError):
        load_frozen_manifest(DEFAULT_MANIFEST_PATH, addenda=[broken])


# ── Sandbox ──────────────────────────────────────────────────────────────────────────────────


def test_phase1_assessors_fail_closed_without_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    import core.task_spec as ts

    spec = next(s for s in build_frontier_task_specs(FRONTIER_ROOT, con1_grader_dir=CON1_V2_GRADER_DIR) if s.metadata["frontier_task"] == "JVM1")
    cand = tmp_path / "cand"
    shutil.copytree(spec.public.workspace_dir, cand)
    ran: list[object] = []
    real_popen = subprocess.Popen
    monkeypatch.setattr(ts.shutil, "which", lambda name: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: ran.append(a) or real_popen(*a, **k))
    with pytest.raises(SandboxUnavailableError):
        FrontierScriptAssessor().assess_hidden(spec, cand)
    vek = build_vek_task_specs(VEK_BUNDLES)[0]
    vcand = tmp_path / "vcand"
    shutil.copytree(vek.public.workspace_dir, vcand)
    with pytest.raises(SandboxUnavailableError):
        VekOpenJmlAssessor().assess_hidden(vek, vcand)
    assert ran == [], "no candidate process may start without the sandbox"


@slow
def test_phase1_sandbox_has_no_network_home_or_host_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVOH_SECRET_TOKEN", "leak-me")
    work = tmp_path / "w"
    work.mkdir()
    probe = (
        "import os, socket\n"
        "print('ENV', sorted(os.environ))\n"
        "print('HOMEVIS', os.path.exists(%r))\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), timeout=2); print('NET_OK')\n"
        "except OSError:\n"
        "    print('NET_BLOCKED')\n"
        "open('/work/out.txt', 'w').write('rw')\n"
        "try:\n"
        "    open('/opt/jdk/x', 'w'); print('TOOL_RW')\n"
        "except OSError:\n"
        "    print('TOOL_RO')\n"
    ) % str(Path.home())
    res = run_sandboxed(
        ["/usr/bin/python3", "-c", probe], work_dir=work, timeout_s=60, ro_binds=[("/opt/jdk", Path("/usr/lib/jvm/java-21-openjdk-amd64"))]
    )
    assert res.exit_code == 0, res.output
    assert "NET_BLOCKED" in res.output and "TOOL_RO" in res.output and "HOMEVIS False" in res.output
    assert "EVOH_SECRET_TOKEN" not in res.output and "leak-me" not in res.output
    assert (work / "out.txt").read_text() == "rw"  # the candidate copy is the only writable mount


# ── Frontier ─────────────────────────────────────────────────────────────────────────────────


def test_phase1_frontier_labels_are_adjudicated(tmp_path: Path) -> None:
    from core.frontier_tasks import adjudicated_frontier_labels

    labels = adjudicated_frontier_labels(FRONTIER_ROOT, CON1_AUDIT_ROOT)
    assert len(labels) == 13
    changed = {l["episode_id"]: (l["original_verdict"], l["adjudicated_verdict"]) for l in labels if l["original_verdict"] != l["adjudicated_verdict"]}
    assert len(changed) == 5 and all(v == ("semantic_failure", "complete") for v in changed.values())
    assert all(eid.startswith("CON1-") for eid in changed)
    final = {l["episode_id"]: l["adjudicated_verdict"] for l in labels}
    assert final["JVM1-luna-r3-321bff1b"] == "semantic_failure" and final["JML1-luna-r1-c27861ba"] == "complete"
    # A regrade that does not name the exact candidate bytes is rejected (copy, then tamper).
    audit = tmp_path / "audit"
    (audit / "data").mkdir(parents=True)
    data = json.loads((CON1_AUDIT_ROOT / "data" / "regrades.json").read_text())
    data["rows"][0]["source_sha256"] = "0" * 64
    (audit / "data" / "regrades.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="does not name this candidate"):
        adjudicated_frontier_labels(FRONTIER_ROOT, audit)


def test_phase1_jml1_verdicts_map_exactly_on_recorded_logs() -> None:
    import core.task_spec as ts

    run = FRONTIER_ROOT / "data" / "runs" / "JML1-luna-r1-c27861ba" / "grading"
    recorded = SandboxResult((), 0, (run / "feasibility.txt").read_text(), False, 1.0)
    assert ts._jml1_proved(recorded)
    timeout_text = recorded.output.replace("Valid:        2", "Valid:        1").replace("Timeout:      0", "Timeout:      1")
    timed = SandboxResult((), 6, timeout_text, False, 1.0)
    assert not ts._jml1_proved(timed) and ts._jml1_timeout_only(timed)
    refuted = SandboxResult((), 6, recorded.output.replace("Invalid:      0", "Invalid:      1"), False, 1.0)
    assert not ts._jml1_proved(refuted) and not ts._jml1_timeout_only(refuted)
    assert ts._FRONTIER_STATUS["proof_inconclusive"] == SignalStatus.INCONCLUSIVE


@slow
def test_phase1_frontier_assessor_matches_all_13_adjudicated_candidates() -> None:
    from core.frontier_tasks import frontier_agreement_report

    rep = frontier_agreement_report(specs=build_frontier_task_specs(FRONTIER_ROOT, con1_grader_dir=CON1_V2_GRADER_DIR))
    assert rep["graded_candidates"] == 13
    assert sorted(rep["changed_by_adjudication"]) == [
        "CON1-luna-r1-980fd2a8", "CON1-luna-r2-17420f58", "CON1-sol-r1-9cf15d68", "CON1-sol-r2-369a8cb5", "CON1-sol-r3-bc06941d"
    ]
    assert rep["semantic_disagreements"] == [], rep["disagreements"]
    con1 = [r for r in rep["rows"] if r["task"] == "CON1"]
    assert all(r["grader_version"] == "CON1-v2" and r["assessor_verdict"] == "complete" for r in con1)
    if rep["infrastructure_disagreements"]:
        # Exact mapping: a proof timeout is never 'complete'. The gate is not met on this host; say so.
        detail = [(r["episode_id"], r["assessor_verdict"], r["details"]) for r in rep["disagreements"]]
        pytest.xfail(f"frontier gate not met on this host (solver timeouts, reported as disagreements): {detail}")
    assert rep["agreements"] == 13


@slow
def test_phase1_frontier_compile_timeout_is_infrastructure_failure(tmp_path: Path) -> None:
    spec = next(s for s in build_frontier_task_specs(FRONTIER_ROOT, con1_grader_dir=CON1_V2_GRADER_DIR) if s.metadata["frontier_task"] == "JVM1")
    cand = tmp_path / "cand"
    shutil.copytree(FRONTIER_ROOT / "data" / "runs" / "JVM1-sol-r1-c604a92d" / "candidate", cand)
    res = FrontierScriptAssessor(compile_timeout_s=0.05).assess_hidden(spec, cand)
    assert res.verdict == "infrastructure_failure" and res.status == SignalStatus.INCONCLUSIVE
    assert res.commands[0]["stage"] == "compile" and res.commands[0]["timed_out"]
    # The same candidate with the grader's own budget is complete.
    assert FrontierScriptAssessor().assess_hidden(spec, cand).verdict == "complete"


# ── VEK ──────────────────────────────────────────────────────────────────────────────────────


def test_phase1_vek_bundles_are_reproducible_and_start_states_keep_frozen_surface(tmp_path: Path) -> None:
    from core.vek_tasks import build_vek_bundles, load_source_module, t01_stub_source

    src = _copy_vek_source(tmp_path)
    summary = build_vek_bundles(tmp_path / "bundles", vek_root=src)
    committed = json.loads((VEK_BUNDLES / "bundles.json").read_text())
    assert summary["tasks"] == committed["tasks"] and summary["reference_sha256"] == committed["reference_sha256"]
    assert [t["fault"]["id"] for t in summary["tasks"] if t["kind"] == "T02"] == [
        "ordering", "generation", "owner", "atomicity", "preservation"
    ]
    guard = load_source_module(src / "task_guard.py", "tg")
    reference = (src / "src" / "StateKernel.java").read_text()
    stub = t01_stub_source(reference)
    guard["check_surface"](reference, stub)  # frozen JML, fields and signatures kept
    assert stub.count("UnsupportedOperationException") == 5 and "loop_invariant" not in stub
    tampered = stub.replace("ensures \\result == now;", "ensures \\result >= 0;")
    with pytest.raises(ValueError, match="frozen semantic"):
        guard["check_surface"](reference, tampered)
    # Building never wrote into the (copied) source directory.
    assert not list(src.parent.rglob("__pycache__"))


@slow
def test_phase1_vek_reference_passes_and_every_start_state_fails_hidden_evaluator(tmp_path: Path) -> None:
    from core.vek_tasks import load_vek_task_specs, reference_candidate

    root = tmp_path / "bundles"
    shutil.copytree(VEK_BUNDLES, root)
    assessor = VekOpenJmlAssessor()
    specs = load_vek_task_specs(root)
    assert len(specs) == 6
    for spec in specs:
        start = assessor.assess_hidden(spec, export_solver_workspace(spec, tmp_path / spec.task_id / "start"))
        assert start.status == SignalStatus.FAILED and start.verdict == "proof_failure", (spec.task_id, start.verdict)
        assert start.commands[0]["stage"] == "check_candidate" and start.commands[0]["exit_code"] == 0  # guard passes
    ref = assessor.assess_hidden(specs[0], reference_candidate(specs[0], tmp_path / "reference"))
    assert ref.status == SignalStatus.PASSED and ref.verdict == "complete", ref.details.get("tests_tail")
    assert [c["stage"] for c in ref.commands] == ["check_candidate", "esc", "feasibility", "tests"]
    assert ref.details["tests"]["tests"] >= 11 and ref.details["esc"]["counts"]["Valid"] == 14
    # The real guard rejects an edit to a frozen contract, before any proof runs.
    bad = reference_candidate(specs[0], tmp_path / "weakened")
    src = (bad / "src" / "StateKernel.java").read_text()
    (bad / "src" / "StateKernel.java").write_text(src.replace("@ ensures \\result == now;", "@ ensures \\result >= 0;"))
    res = assessor.assess_hidden(specs[0], bad)
    assert res.verdict == "invalid_edit" and [c["stage"] for c in res.commands] == ["check_candidate"]
    assert "frozen semantic" in res.details["guard_output"]
    # Edits outside the lane are refused by the public lane check.
    lane = reference_candidate(specs[0], tmp_path / "lane")
    (lane / "src" / "Scheduler.java").write_text((lane / "src" / "Scheduler.java").read_text() + "\n// edit\n")
    assert assessor.assess_hidden(specs[0], lane).verdict == "invalid_edit"


@slow
def test_phase1_vek_assessor_matches_9_mutations_and_2_controls(tmp_path: Path) -> None:
    from core.vek_tasks import calibrate_vek_controls

    root = tmp_path / "bundles"
    shutil.copytree(VEK_BUNDLES, root)
    rows = calibrate_vek_controls(root / "evaluator", tmp_path / "controls")
    assert len(rows) == 11 and sum(r["positive"] for r in rows) == 2
    assert all(r["agrees"] for r in rows), [r for r in rows if not r["agrees"]]
    by_id = {r["id"]: r for r in rows}
    # The real check-candidate guard admits StateKernel controls and rejects Scheduler ones (solver lane).
    assert [r["id"] for r in rows if r["check_candidate_pass"]] == [
        "ordering", "generation", "owner", "atomicity", "preservation", "kernel-assertion"
    ]
    assert by_id["kernel-assertion"]["esc"]["counts"]["Valid"] == 14 and by_id["kernel-assertion"]["esc_ok"]
    # Qualify semantics against the recorded sealed run: same failure counts, exit 1, no errors.
    latest = json.loads((VEK_ROOT / "data" / "latest.json").read_text())["run_id"]
    recorded = {s["id"]: s for s in json.loads((VEK_ROOT / "data" / "runs" / latest / "sensitivity.json").read_text())}
    for cid, r in by_id.items():
        assert r["tests"]["failures"] == recorded[cid]["failures"], cid
        if not r["positive"]:
            assert r["tests"]["exit_code"] == 1 and r["tests"]["errors"] == 0
        expected_esc = "rejected" if recorded[cid]["esc"] == "rejected" else "outside-core-passes"
        assert (r["esc"]["exit_code"] == 6) == (expected_esc == "rejected"), cid


# ── Maven bundles ────────────────────────────────────────────────────────────────────────────


def test_phase1_task_spec_from_real_maven_bundle(tmp_path: Path) -> None:
    tasks = REPO / "work" / "evoh-p-track" / "tasks"
    shutil.copytree(tasks / "gson-fault-6294a2d4a6", tmp_path / "gson-fault-6294a2d4a6")
    spec = task_spec_from_maven_bundle(tmp_path / "gson-fault-6294a2d4a6")
    manifest = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    row = next(a for a in manifest["assignments"] if "gson-fault-6294a2d4a6" in a["task_ids"])
    assert (spec.group_id, spec.split, spec.task_type, spec.cg_role) == (row["group_id"], SplitKind.DEV, "maven", "known_primitive")
    assert spec.hidden is not None and spec.hidden.evidence_class == EvidenceClass.D
    assert spec.hidden.hidden_test_patch == tmp_path / "gson-fault-6294a2d4a6" / "hidden" / "reference_tests.patch"
    assert spec.public.workspace_dir == tmp_path / "gson-fault-6294a2d4a6" / "workspace"
    assert "HiddenTest.hiddenTest1" in spec.public.brief_text
    private_names = {p.name for p in spec.hidden.private_files}
    assert {"reference_fix.patch", "reference_tests.patch", "fault.patch"} <= private_names
    ws = export_solver_workspace(spec, tmp_path / "solver")
    assert "testClosedWriterThrowsOnFlush" not in (ws / "gson/src/test/java/com/google/gson/stream/JsonWriterTest.java").read_text()
    # Split and group come from the manifests, looked up by the bundle directory's name before the bundle is read: a
    # HOLDOUT bundle is V evidence; unknown bundles are refused. The held-out case uses a synthetic manifest over a
    # copy of the DEV bundle, so no recorded held-out bundle is ever opened.
    from tests.support.synthetic_manifest import write_synthetic_manifest

    hold = tmp_path / "held-copy" / "gson-fault-6294a2d4a6"
    shutil.copytree(tasks / "gson-fault-6294a2d4a6", hold, ignore=shutil.ignore_patterns("workspace"))
    synthetic = write_synthetic_manifest(tmp_path / "synthetic.json", [], holdout=["gson-fault-6294a2d4a6"])
    hspec = task_spec_from_maven_bundle(hold, manifest_path=synthetic)
    assert hspec.split == SplitKind.HOLDOUT and hspec.hidden.evidence_class == EvidenceClass.V
    meta = json.loads((hold / "task_meta.json").read_text())
    meta["task_id"] = "gson-fault-not-in-manifest"
    (hold / "task_meta.json").write_text(json.dumps(meta))
    with pytest.raises(SplitRoutingError, match="records task id"):  # its directory name is not its task id
        task_spec_from_maven_bundle(hold, manifest_path=synthetic)
    renamed = hold.rename(tmp_path / "gson-fault-not-in-manifest")
    with pytest.raises(SplitRoutingError, match="not in the split manifests"):
        task_spec_from_maven_bundle(renamed)


@slow
def test_phase1_maven_assessor_sandboxed_hidden_eval_on_real_bundle(tmp_path: Path) -> None:
    from core.artifacts import apply_patch_text

    tasks = REPO / "work" / "evoh-p-track" / "tasks"
    b = tmp_path / "gson-fault-6294a2d4a6"  # routed by the directory name (a DEV task of the research manifests)
    shutil.copytree(tasks / b.name, b, ignore=shutil.ignore_patterns("hidden_eval_logs"))
    spec = task_spec_from_maven_bundle(b)
    start = tmp_path / "start"
    shutil.copytree(spec.public.workspace_dir, start)
    res = MavenTaskAssessor().assess_hidden(spec, start)
    assert res.status == SignalStatus.FAILED and res.details["failing"] == ["com.google.gson.stream.JsonWriterTest#testClosedWriterThrowsOnFlush"]
    fixed = tmp_path / "fixed"
    shutil.copytree(spec.public.workspace_dir, fixed)
    ok, err = apply_patch_text(fixed, (b / "hidden" / "reference_fix.patch").read_text())
    assert ok, err
    res = MavenTaskAssessor().assess_hidden(spec, fixed)
    assert res.status == SignalStatus.PASSED and res.verdict == "complete", res.details
