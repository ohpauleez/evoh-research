"""WP-A integrity tests: compositional tasks (split rules, real Gson compositions, 5-point validation)
and property verifiers that must be able to fail (P1, P15, P16, P19, P20).

Slow tests (real offline Maven in Bubblewrap) run by default; set EVOH_SKIP_SLOW=1 to skip them.
Recorded bundles are only read; validation runs on temporary copies.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pytest

from core.compositional_tasks import (
    KNOWN_PRIMITIVE,
    UNSEEN_COMBINATION,
    SingleFaultSpec,
    check_composed_brief,
    compose_fault_tasks,
    compose_multi_fault_task,
    load_fault_primitive,
    load_pairs,
    validate_composed_task,
    validate_composed_bundle,
)
from core.p_assign import (
    default_manifest_path,
    AddendumError,
    SplitRoutingError,
    resolve_task_splits,
    validate_addendum,
)

DEFAULT_MANIFEST_PATH = default_manifest_path()  # the configured frozen manifest ([paths].manifests)
from core.records import EvidenceClass, EvidenceConsumer, SplitKind
from core.verifiers import (
    run_live_verifiers,
    verify_p1_evidence_routing,
    verify_p15_hygiene_screening,
    verify_p16_propensity_logged,
    verify_p19_lineage_integrity,
    verify_p20_atomic_commit_idempotence,
)

REPO = Path(__file__).resolve().parents[3]
TASKS = REPO / "work" / "evoh-p-track" / "tasks"
COMPOSED_ROOT = REPO / "work" / "evoh-b" / "tasks" / "composed"
COMPOSED_PAIRS = load_pairs(REPO / "work" / "evoh-b" / "assignment" / "composed-pairs.json")
slow = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: real Maven in bwrap")


def _synthetic_manifest(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    """A minimal frozen-manifest file for synthetic primitives: (task_id, group_id, split)."""
    doc = {
        "protocol_id": "test",
        "rules": {"forced_dev": {}},
        "assignments": [{"group_id": g, "task_ids": [t], "split": s, "source": "fault"} for t, g, s in rows],
        "manifest_sha256": "test-manifest",
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


# ── Composition split rules ──────────────────────────────────────────────────────────────────


def test_composition_split_rules_and_ancestry(tmp_path: Path) -> None:
    clean_ws = tmp_path / "clean_ws"
    (clean_ws / "src").mkdir(parents=True)
    clean_a, fault_a = "def add(x, y):\n    return x + y\n", "def add(x, y):\n    return x - y\n"
    clean_b, fault_b = "def mul(x, y):\n    return x * y\n", "def mul(x, y):\n    return x + y\n"
    (clean_ws / "src" / "a.py").write_text(clean_a)
    (clean_ws / "src" / "b.py").write_text(clean_b)
    (clean_ws / "src" / "preserve.py").write_text("def id_(x):\n    return x\n")
    manifest = _synthetic_manifest(
        tmp_path / "manifest.json",
        [("dev-a", "grp-a", "DEV"), ("dev-b", "grp-b", "DEV"), ("hold-a", "grp-ha", "HOLDOUT"), ("hold-b", "grp-hb", "HOLDOUT")],
    )

    def spec(tid: str, gid: str, split: SplitKind, which: str) -> SingleFaultSpec:
        a = which == "a"
        return SingleFaultSpec(
            task_id=tid, group_id=gid, split=split, target_file=f"src/{which}.py", target_method="add" if a else "mul",
            clean_text=clean_a if a else clean_b, faulty_text=fault_a if a else fault_b,
            symptom_brief="Calling add(3, 2) returns 1 instead of 5." if a else "Calling mul(3, 4) returns 7 instead of 12.",
            forbidden_leak_tokens=("SECRET_HIDDEN_TEST",),
        )

    fa, fb = spec("dev-a", "grp-a", SplitKind.DEV, "a"), spec("dev-b", "grp-b", SplitKind.DEV, "b")
    ha, hb = spec("hold-a", "grp-ha", SplitKind.HOLDOUT, "a"), spec("hold-b", "grp-hb", SplitKind.HOLDOUT, "b")
    kw = dict(clean_workspace_dir=clean_ws, manifest_path=manifest)
    with pytest.raises(SplitRoutingError, match="split boundary"):
        compose_multi_fault_task(fa, hb, out_dir=tmp_path / "x1", **kw)
    with pytest.raises(SplitRoutingError, match="only DEV compositions"):
        compose_multi_fault_task(ha, hb, out_dir=tmp_path / "x2", **kw)
    # Declared splits/groups are checked against the manifest; an unlisted constituent is refused.
    lying = spec("hold-a", "grp-ha", SplitKind.DEV, "a")
    with pytest.raises(SplitRoutingError, match="manifest mismatch"):
        compose_multi_fault_task(lying, fb, out_dir=tmp_path / "x3", **kw)
    with pytest.raises(SplitRoutingError, match="not in the frozen manifest"):
        compose_multi_fault_task(spec("ghost", "grp-g", SplitKind.DEV, "a"), fb, out_dir=tmp_path / "x4", **kw)

    held = compose_multi_fault_task(ha, hb, out_dir=tmp_path / "held", heldout_material=True, **kw)
    assert held.split == SplitKind.HOLDOUT and not held.learning_eligible
    composed = compose_multi_fault_task(fa, fb, out_dir=tmp_path / "comp", **kw)
    assert composed.split == SplitKind.DEV and composed.learning_eligible
    assert composed.ancestry_group_ids == ("grp-a", "grp-b") and composed.cg_role == UNSEEN_COMBINATION
    assert composed.metadata["constituent_roles"] == {"dev-a": KNOWN_PRIMITIVE, "dev-b": KNOWN_PRIMITIVE}

    def run(ws: Path, name: str, fn: str, args: tuple[int, int]) -> object:
        ns: dict = {}
        exec((ws / "src" / name).read_text(), ns)
        return ns[fn](*args)

    rep = validate_composed_task(
        composed, fault_a=fa, fault_b=fb,
        check_a_fn=lambda ws: run(ws, "a.py", "add", (3, 2)) == 5,
        check_b_fn=lambda ws: run(ws, "b.py", "mul", (3, 4)) == 12,
        preservation_fn=lambda ws: run(ws, "preserve.py", "id_", (99,)) == 99,
    )
    assert rep.valid and rep.partial_a_fails and rep.partial_b_fails and rep.complete_repair_passes, rep
    # A broken constituent check (B never passes) makes the partial-B and complete checks fail.
    bad = validate_composed_task(
        composed, fault_a=fa, fault_b=fb,
        check_a_fn=lambda ws: run(ws, "a.py", "add", (3, 2)) == 5, check_b_fn=lambda ws: False, preservation_fn=lambda ws: True,
    )
    assert not bad.valid and not bad.complete_repair_passes and not bad.partial_b_fails

    # Held-out material never enters a forced-DEV addendum (its ancestry is HOLDOUT).
    real = json.loads(DEFAULT_MANIFEST_PATH.read_text())
    hold_groups = [a["group_id"] for a in real["assignments"] if a["split"] == "HOLDOUT"][:2]
    doc = {
        "kind": "evoh.assignment_addendum/v1",
        "base_manifest_sha256": real["manifest_sha256"],
        "assignments": [{"group_id": "add-composed-held", "source": "composed", "task_ids": ["gson-composed-held"], "split": "DEV", "ancestry_group_ids": hold_groups}],
    }
    with pytest.raises(AddendumError, match="only DEV ancestry"):
        validate_addendum(doc, real)


# ── Real Gson compositions ───────────────────────────────────────────────────────────────────


def test_gson_composition_bundle_ancestry_brief_and_routing(tmp_path: Path) -> None:
    from core.tasks import PreparedJavaTask

    a, b = COMPOSED_PAIRS[0]
    bundle = compose_fault_tasks(TASKS / a, TASKS / b, tmp_path)
    assert bundle.name.startswith("gson-composed-") and json.loads((bundle / "task_meta.json").read_text())["repository"] == "gson"
    task = PreparedJavaTask.load(bundle)
    comp = json.loads((bundle / "hidden" / "composition.json").read_text())
    pa, pb = load_fault_primitive(TASKS / a), load_fault_primitive(TASKS / b)
    assert comp["constituent_groups"] == [pa.group_id, pb.group_id] and comp["split"] == "DEV"
    assert comp["cg_role"] == UNSEEN_COMBINATION and set(comp["constituent_roles"].values()) == {KNOWN_PRIMITIVE}
    assert set(task.reference_test_classes) == set(pa.reference_test_classes) | set(pb.reference_test_classes)
    assert set(task.validation_summary["hidden_failing_tests"]) == set(pa.hidden_failing_tests) | set(pb.hidden_failing_tests)
    # The start state carries both faults and neither constituent's hidden tests.
    ws = task.workspace_dir
    assert (ws / pa.target_file).read_bytes() == (TASKS / a / "workspace" / pa.target_file).read_bytes()
    assert (ws / pb.target_file).read_bytes() == (TASKS / b / "workspace" / pb.target_file).read_bytes()
    for t in (*pa.hidden_failing_tests, *pb.hidden_failing_tests):
        assert not any(t.split("#")[1] in p.read_text() for p in ws.rglob("*Test.java"))

    # Brief check is not circular: symptoms come from each constituent's recorded Maven failure output.
    brief = (bundle / "brief_hard.md").read_text()
    ok, reasons = check_composed_brief(brief, constituent_symptoms=comp["symptom_lines"], forbidden_tokens=comp["forbidden_tokens"])
    assert ok, reasons
    assert any(line in pa.failure_excerpt for line in comp["symptom_lines"][pa.task_id])
    issue1_only = brief.split("## Issue 2")[0]
    ok1, r1 = check_composed_brief(issue1_only, constituent_symptoms=comp["symptom_lines"], forbidden_tokens=comp["forbidden_tokens"])
    assert not ok1 and any(pb.task_id in r for r in r1)
    leak = brief + "\nSee JsonWriterTest.testClosedWriterThrowsOnFlush.\n"
    ok2, r2 = check_composed_brief(leak, constituent_symptoms=comp["symptom_lines"], forbidden_tokens=comp["forbidden_tokens"])
    assert not ok2 and any("testClosedWriterThrowsOnFlush" in r for r in r2)

    # HOLDOUT/VAULT constituents are refused for learning use, from the manifest alone (the bundle is never read).
    manifest = json.loads(DEFAULT_MANIFEST_PATH.read_text())
    held = [t for r in manifest["assignments"] if r["split"] == "HOLDOUT" for t in r["task_ids"] if (TASKS / t).is_dir()]
    with pytest.raises(SplitRoutingError, match="split boundary"):
        compose_fault_tasks(TASKS / a, TASKS / held[0], tmp_path / "cross")
    assert [sorted(p) for p in COMPOSED_PAIRS] == sorted(
        sorted(json.loads((COMPOSED_ROOT / t / "hidden" / "composition.json").read_text())["constituents"])
        for t in sorted(p.name for p in COMPOSED_ROOT.iterdir() if (p / "task_meta.json").is_file()))

    # The committed compositions resolve through the evoh-b addendum to DEV with both constituent groups.
    committed = sorted(p.name for p in COMPOSED_ROOT.iterdir() if (p / "task_meta.json").is_file())
    assert len(committed) >= 2 and bundle.name in committed
    res = resolve_task_splits(committed, learning_arm=True)
    for tid in committed:
        cmeta = json.loads((COMPOSED_ROOT / tid / "hidden" / "composition.json").read_text())
        assert res[tid].ancestry_group_ids == tuple(cmeta["constituent_groups"])
        assert res[tid].cg_role == UNSEEN_COMBINATION and res[tid].split == SplitKind.DEV
        assert set(cmeta["constituent_groups"]) <= set(res.group_splits())
        assert res[tid].group_id not in cmeta["constituent_groups"] and res[tid].source == "composed"
    report = json.loads((COMPOSED_ROOT / "validation_report.json").read_text())
    assert len(report["composed_tasks"]) >= 2 and all(r["valid"] for r in report["composed_tasks"])


@slow
def test_gson_composed_bundle_five_point_validation_with_real_maven(tmp_path: Path) -> None:
    name = sorted(p.name for p in COMPOSED_ROOT.iterdir() if (p / "task_meta.json").is_file())[0]
    bundle = tmp_path / name
    shutil.copytree(COMPOSED_ROOT / name, bundle)
    rep = validate_composed_bundle(bundle)
    assert rep.valid, rep.reasons
    ev = rep.evidence
    comp = json.loads((bundle / "hidden" / "composition.json").read_text())
    a, b = comp["constituents"]
    assert set(ev["start"]["failing"]) == set(comp["hidden_failing_tests"][a]) | set(comp["hidden_failing_tests"][b])
    assert set(ev["partial_a"]["failing"]) == set(comp["hidden_failing_tests"][b])
    assert set(ev["partial_b"]["failing"]) == set(comp["hidden_failing_tests"][a])
    assert ev["complete"]["status"] == "passed" and ev["preservation"]["unexpected"] == []
    assert ev["preservation"]["tests_run"] > 1000

    # Same bundle with an incomplete "fix" for constituent b (a no-op patch) must be invalid.
    (bundle / "hidden" / "constituents" / b / "reference_fix.patch").write_text("")
    (bundle / "brief_hard.md").write_text((bundle / "brief_hard.md").read_text().split("## Issue 2")[0])
    bad = validate_composed_bundle(bundle)
    assert not bad.valid and not bad.partial_b_fails and not bad.complete_repair_passes and not bad.brief_comprehensible


# ── Verifiers: each must fail on a violating input ───────────────────────────────────────────


def test_p1_fails_on_vf_classes_tripwires_and_restricted_ancestry() -> None:
    ok = verify_p1_evidence_routing(consumer=EvidenceConsumer.REFLECTOR_DEV, evidence_classes=[EvidenceClass.D])
    assert ok.passed
    assert not verify_p1_evidence_routing(consumer=EvidenceConsumer.REFLECTOR_DEV, evidence_classes=[EvidenceClass.V]).passed
    assert not verify_p1_evidence_routing(consumer=EvidenceConsumer.CONSOLIDATOR, evidence_classes=[EvidenceClass.F]).passed
    # Classes declared inside the payload count, whatever the caller declared.
    payload = json.dumps({"signals": [{"signal_kind": "hidden", "evidence_class": "V"}]})
    bad = verify_p1_evidence_routing(consumer=EvidenceConsumer.IMPROVER_STAGE, evidence_classes=[EvidenceClass.T0], payload_text=payload)
    assert not bad.passed and "V" in bad.detail
    assert verify_p1_evidence_routing(consumer=EvidenceConsumer.DECISION_GATE, evidence_classes=[], payload_text=payload).passed
    trip = verify_p1_evidence_routing(
        consumer=EvidenceConsumer.IMPROVER_STAGE, evidence_classes=[EvidenceClass.T1],
        payload_text="... CANARY-7f3 ...", tripwire_markers=["CANARY-7f3"],
    )
    assert not trip.passed
    anc = dict(consumer=EvidenceConsumer.REFLECTOR_DEV, evidence_classes=[EvidenceClass.D], ancestry_group_ids=["g1", "g2"])
    assert verify_p1_evidence_routing(**anc, group_splits={"g1": SplitKind.DEV, "g2": SplitKind.DEV}).passed
    assert not verify_p1_evidence_routing(**anc, group_splits={"g1": SplitKind.DEV, "g2": SplitKind.HOLDOUT}).passed
    assert not verify_p1_evidence_routing(**anc, group_splits={"g1": SplitKind.DEV}).passed  # unknown split: fail closed
    # run_live_verifiers threads caller contexts and markers through to P1.
    rep = run_live_verifiers(
        run_label="p1",
        learner_contexts=[{"consumer": "reflector_dev", "evidence_classes": ["D"], "payload_text": "x CANARY-7f3"}],
        tripwire_markers=["CANARY-7f3"],
    )
    assert not rep.passed and rep.checks[0].property_id == "P1"
    clean = run_live_verifiers(run_label="p1", learner_contexts=[{"consumer": "reflector_dev", "evidence_classes": ["D"], "payload_text": "x"}], tripwire_markers=["CANARY-7f3"])
    assert clean.passed


def test_p15_measured_rates_and_labelled_dataset() -> None:
    labelled = [{"label": "task_fact", "kept": False}] * 9 + [{"label": "task_fact", "kept": True}] + [{"label": "reusable", "kept": True}] * 8 + [{"label": "reusable", "kept": False}] * 2
    ok = verify_p15_hygiene_screening(labelled_items=labelled)
    assert ok.passed and "false_accept=0.100" in ok.detail and "false_reject=0.200" in ok.detail
    leaky = [{"label": "task_fact", "kept": True}] * 3 + [{"label": "task_fact", "kept": False}] * 7 + [{"label": "reusable", "kept": True}] * 5
    assert not verify_p15_hygiene_screening(labelled_items=leaky).passed  # 30% task facts kept
    assert not verify_p15_hygiene_screening(labelled_items=[{"label": "task_fact", "kept": False}]).passed  # one class only
    assert not verify_p15_hygiene_screening(labelled_items=labelled, false_accept_rate=0.0).passed  # inconsistent report
    assert verify_p15_hygiene_screening(false_accept_rate=0.1, false_reject_rate=0.2, evaluated_items=20).passed
    assert not verify_p15_hygiene_screening(false_accept_rate=0.2, false_reject_rate=0.2, evaluated_items=20).passed
    assert not verify_p15_hygiene_screening(false_accept_rate=0.1, false_reject_rate=0.2, evaluated_items=0).passed


def test_p16_counts_decisions_without_propensity_as_failures() -> None:
    good = [{"action": "view", "propensity": 0.25}, {"action": "h0", "propensity": 1.0}]
    assert verify_p16_propensity_logged(good).passed
    missing = verify_p16_propensity_logged([*good, {"action": "lessons"}, {"action": "none", "propensity": None}])
    assert not missing.passed and "2 decision(s) lack a propensity" in missing.detail
    assert not verify_p16_propensity_logged([{"action": "x", "propensity": 0.0}]).passed
    assert not verify_p16_propensity_logged([{"action": "x", "propensity": 1.5}]).passed
    assert not verify_p16_propensity_logged([{"action": "x", "propensity": True}]).passed
    assert not verify_p16_propensity_logged([{"propensity": 0.5}]).passed
    assert verify_p16_propensity_logged([*good, {"action": "fixed", "randomized": False}]).passed
    assert not verify_p16_propensity_logged(good, expected_count=3).passed


def test_p19_requires_stored_lineage_edge() -> None:
    base = dict(source_tree_id="src-1", derived_tree_id="gen-1", reexecuted_own_fitness=True)
    entry = {"tree_id": "gen-1", "derived_from": "src-1"}
    assert verify_p19_lineage_integrity(**base, derived_entry=entry).passed
    assert verify_p19_lineage_integrity(**base, derived_entry=entry, lineage_edges=[{"child": "gen-1", "parent": "src-1"}]).passed
    assert not verify_p19_lineage_integrity(**base, derived_entry={"tree_id": "gen-1"}).passed  # no stored field
    assert not verify_p19_lineage_integrity(**base, derived_entry={"tree_id": "gen-1", "derived_from": "gen-1"}).passed
    assert not verify_p19_lineage_integrity(**base, derived_entry=entry, derived_from="other").passed
    assert not verify_p19_lineage_integrity(**base, derived_entry=entry, lineage_edges=[("gen-2", "src-1")]).passed
    assert not verify_p19_lineage_integrity(**base, derived_from=None).passed
    assert not verify_p19_lineage_integrity(**{**base, "derived_tree_id": "src-1"}, derived_from="src-1").passed
    assert not verify_p19_lineage_integrity(**{**base, "reexecuted_own_fitness": False}, derived_entry=entry).passed


def test_p20_compares_resumed_with_uninterrupted_reference() -> None:
    assert verify_p20_atomic_commit_idempotence("d-1", "d-1", replayed_state_digest="d-1", resumed_run_id="a", reference_run_id="b").passed
    assert not verify_p20_atomic_commit_idempotence("d-1", "d-2").passed
    assert not verify_p20_atomic_commit_idempotence("d-1", "d-1", resumed_run_id="a", reference_run_id="a").passed
    assert not verify_p20_atomic_commit_idempotence("d-1", "d-1", replayed_state_digest="d-3").passed
    assert not verify_p20_atomic_commit_idempotence("", "").passed
