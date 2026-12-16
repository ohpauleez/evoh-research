"""Design-conformance tests for evoh-b (docs/evoh_prototypeB.md rev 2): the ten couplings, §2.1, P16–P20.

Fast and zero-spend: the production stream (`BlockFrozenStreamRunner`) and task runner (`EvoTaskRunner`) run
with a fake executor launcher (hidden outcome = whether the delivered harness carries a marker) and a scripted
improver, on real DEV task ids and the real frozen manifest. The slow end-to-end counterpart with real
OpenCode and Maven is `test_b_e2e_stream_mock.py`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from pathlib import Path
import shutil
import threading
from typing import Any, Callable, Mapping

import pytest

from core import harness_tree as HT
from core import recursion_v2 as R
from core.block_stream import (
    BlockFrozenStreamRunner,
    BlockTaskInput,
    StagedTaskArtifacts,
    identity_stamp_problems,
)
from core.config import ModelRef
from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner
from core.fitness import FitnessVersion
from core.improver_adapter import ProposerReply
from core.ledger import BudgetLedger, ObservableUnits, SpendCapReached
from core.p_assign import SplitRoutingError
from core.records import EvidenceClass, SignalRecord, SignalStatus, SignalTag, SplitKind
from core.registry import REPO_ROOT
from core.substrate_v2 import Install, RunView
from core.verifiers import verify_p16_propensity_logged, verify_p20_atomic_commit_idempotence

PILOT_TASKS = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks"
TASK_A, TASK_B, TASK_C = "gson-56283e3343", "gson-fdb93ae603", "gson-e83ef91dc7"
MARKER = "EVOH-CONFORMANCE-FIX"
MODEL = ModelRef(provider_id="evoh-mock", model_id="mock-model")
ROLES = {r: MODEL for r in ("executor", "improver_author", "selector", "reflector", "consolidator")}

needs_tasks = pytest.mark.skipif(not (PILOT_TASKS / TASK_A).is_dir(), reason="recorded Gson task bundles missing")


def _bundle(task_id: str, root: Path) -> Path:
    """A metadata-only copy of a recorded bundle (the fake launcher never reads the workspace)."""
    src, dest = PILOT_TASKS / task_id, root / task_id
    (dest / "hidden").mkdir(parents=True)
    (dest / "workspace").mkdir()
    for f in ("task_meta.json", "brief_hard.md", "brief_easy.md"):
        shutil.copy2(src / f, dest / f)
    (dest / "hidden" / "reference_fix.patch").write_text(
        "--- a/gson/src/main/java/A.java\n+++ b/gson/src/main/java/A.java\n@@ -1 +1 @@\n-x\n+int conformanceFixValue = 1;\n",
        encoding="utf-8")
    return dest


@dataclass
class FakeLauncher:
    """Behaves like `JavaOpencodeLauncher` for the runner: hidden pass iff the harness carries MARKER."""

    task: Any
    arm: str
    settings_fn: Callable[[Path, Install], Mapping[str, Any]] | None
    c10: bool
    features: bool
    workspace_root: Path
    step_cap: int = 128
    wall_timeout_s: int | None = 1500
    max_attempts_on_non_delivery: int = 1
    calls: list[dict[str, Any]] = field(default_factory=list)
    signals_by_run: dict[str, tuple] = field(default_factory=dict)
    traces_by_run: dict[str, Any] = field(default_factory=dict)
    hidden_signals_by_run: dict[str, SignalRecord] = field(default_factory=dict)
    workspaces_by_run: dict[str, Path] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def ensure_baseline(self) -> None:
        return None

    def for_code_faithful_arm(self, limits: Mapping[str, Any]) -> "FakeLauncher":
        self.step_cap = int(limits.get("step_cap_emulated_as") or 1000)
        self.wall_timeout_s = int(limits["wall_timeout_s"])
        self.max_attempts_on_non_delivery = int(limits["max_attempts_on_non_delivery"])
        self.c10 = False
        self.settings_fn = None
        return self

    def __call__(self, task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int, round_index: int | None = None) -> RunView:
        run_dir.mkdir(parents=True, exist_ok=True)
        settings = dict(self.settings_fn(run_dir, install)) if self.settings_fn is not None else {}
        fixed = any(MARKER in body for body in install.tree.values())
        traj = run_dir / "trajectory.md"
        traj.write_text(f"# {run_id}\n<ev:{run_id}:1:aa> ACTION shell edit A.java\n<ev:{run_id}:2:bb> ACTION shell mvn test\n", encoding="utf-8")
        sig = SignalRecord(
            signal_id=f"sig:{run_id}:hidden", run_id=run_id, signal_kind="hidden_tests", producer="fake", producer_version="1",
            command="", config_hash="", source_fingerprint="", dependency_fingerprint="", coverage="",
            status=SignalStatus.PASSED if fixed else SignalStatus.FAILED, tag=SignalTag.PROJECT_CONFIGURED,
            evidence_class=EvidenceClass.D,
            findings=({"f2p_total": 2, "f2p_passed": 2 if fixed else 0, "p2p_regressions": []},),
        )
        with self.lock:
            self.hidden_signals_by_run[run_id] = sig
            self.calls.append({"run_id": run_id, "tree": dict(install.tree), "settings": settings, "round_index": round_index,
                               "c10": self.c10, "features": self.features})
        diff = f"diff --git a/A.java b/A.java\n+{'fix' if fixed else 'noop'} {run_id}\n"
        return RunView(
            label=run_id, run_id=run_id, run_dir=run_dir, ok=True, delivered=True, harness_fingerprint=install.fingerprint,
            deliverable_text=diff, cost_usd=0.0, t0_mandatory_passed=True, trajectory_path=traj,
            start_source_fingerprint="fp", scaffolding_sha256="s", round_index=round_index,
            executor_settings=settings,
        )


class ScriptedImprover:
    """Authors write MARKER + a C10 policy; the selector picks A; the reflector writes one experience."""

    def __init__(self) -> None:
        self.contexts: list[tuple[str, str, Path | None]] = []
        self.lock = threading.Lock()

    def call(self, mission: str, context_dir: Path | None, label: str, *, role: str = "improver_author",
             harvest: str | None = None, timeout: int = 3600, task_id: str = "adhoc", round_index: int | None = None,
             read_only_workspace: bool = False) -> ProposerReply:
        with self.lock:
            snap = None
            if context_dir is not None and Path(context_dir).is_dir():
                snap = Path(str(context_dir) + f".seen-{len(self.contexts)}")
                shutil.copytree(context_dir, snap, symlinks=True, ignore_dangling_symlinks=True, dirs_exist_ok=True)
            self.contexts.append((role, task_id, snap))
        if role == "selector" or "```choice" in mission:
            # Prefers a deliverable that fixes the bug (the selector only sees anonymous deliverables).
            pick = "A"
            cdir = Path(context_dir) / "candidates" if context_dir is not None else None
            if cdir is not None and cdir.is_dir():
                fixed = sorted(p.stem for p in cdir.glob("*.md") if "+fix " in p.read_text(encoding="utf-8", errors="replace"))
                pick = fixed[0] if fixed else pick
            return ProposerReply(label=label, text=f"<why>{pick}</why>\n```choice\n{pick}\n```", ok=True, replayed=True)
        if role == "reflector" or "<experience>" in mission:
            return ProposerReply(label=label, ok=True, replayed=True, text=(
                "<experience>\ncue: when a reported Java fix has sibling entry points\n"
                "lesson: guardrails.md: reproduce first, then check sibling overloads\nevidence: adopted run passed\n"
                "confidence: low\n</experience>"))
        hdir = Path(context_dir) / "harness" if context_dir is not None else None
        if hdir is not None and harvest:
            (hdir / "policies").mkdir(parents=True, exist_ok=True)
            (hdir / "guardrails.md").write_text(f"- {MARKER}: reproduce the reported failure first.\n", encoding="utf-8")
            (hdir / "policies" / "c10_work.json").write_text(json.dumps({"required_checks": [{"kind": "compile"}], "max_continuations": 1}))
        cited = ""
        lessons = Path(context_dir) / "lessons.md" if context_dir is not None else None
        if lessons is not None and lessons.is_file():
            ids = re.findall(r"^## `([^`]+)`", lessons.read_text(encoding="utf-8"), re.M)
            cited = f" applied-lesson: {ids[0]}" if ids else ""
        return ProposerReply(label=label, text=f"<notes>added a reproduce-first rule.{cited}</notes>", ok=True, replayed=True,
                             harvested_dir=hdir)


def _stream(tmp_path: Path, **kw: Any) -> BlockFrozenStreamRunner:
    return BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=1, parallel=1, clock=lambda: 1_000.0, **kw)


def _runner(tmp_path: Path, stream: BlockFrozenStreamRunner, *, arm: str = "main", improver: ScriptedImprover | None = None,
            launchers: list[FakeLauncher] | None = None, before_unit: Any = None, max_k_override: int = 1,
            splitter: Any = "scripted", **cfg_kw: Any) -> EvoTaskRunner:
    improver = improver or ScriptedImprover()
    made = launchers if launchers is not None else []

    def factory(**kw: Any) -> FakeLauncher:
        fl = FakeLauncher(**kw)
        made.append(fl)
        return fl

    cfg_kw.setdefault("purchases", ())
    cfg = EvoRunnerConfig(arm=arm, roles=ROLES, base_runs=1, max_k=max_k_override, reexec_replicates=2, editor_shell=False,
                          rollout_workers=1, propose_workers=1, **cfg_kw)
    # The scripted fact splitter runs and flags nothing (the strict genericity screen requires a splitter run).
    splitter_fn = (lambda files: []) if splitter == "scripted" else splitter
    deps = EvoRunnerDeps(ledger=BudgetLedger(ObservableUnits(requests=10**6, max_output_tokens=10**10, wall_seconds=10**9)),
                         workspace_root=tmp_path / "ws", launcher_factory=factory,
                         proposer_factory=lambda task, audit, prefix, roles: improver, before_unit=before_unit,
                         lid_reference_runs=stream.lid_reference_runs, splitter_fn=splitter_fn)
    return EvoTaskRunner(cfg, deps)


def _tasks(bundles: Mapping[str, Path], ids: list[str], **payload: Any) -> list[BlockTaskInput]:
    """Tasks with the qualification width k=1 pinned (B3's randomized width has its own test)."""
    payload.setdefault("forced_k", 1)
    if payload["forced_k"] is None:
        payload.pop("forced_k")
    return [BlockTaskInput(tid, "", float(i + 1), SplitKind.DEV, "band", "partial_fix", {"bundle": str(bundles[tid]), **payload})
            for i, tid in enumerate(ids)]


def _staged(tmp_path: Path, block: int, tid: str) -> dict[str, Any]:
    return json.loads((tmp_path / "stream" / "blocks" / f"block-{block:03d}" / "staging" / f"{tid}.json").read_text())


@needs_tasks
def test_couplings_1_to_4_and_6_through_two_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fitness → selection; derivation with its own identity; inheritance only after validation and
    re-execution, and only from the next block; parent credit from base runs; editor-written C10
    reaches the executor's lifecycle settings; B2 reflection reaches the improver library."""
    import core.b2_library as B2

    import dataclasses

    # The scripted runs give B1 only pointer-less 'inconclusive' rows. Turn them into associations citing
    # the selected run's registered hidden outcome, so B2's real reflection (evidence-gated, pointer-
    # checked) produces a candidate for the library coupling.
    real_reflect = B2.reflect_on_task

    def reflect(**kw: Any) -> Any:
        rep, ptr = kw["report"], kw["d_class_pointer_id"]
        rows = tuple(dataclasses.replace(r, label="association", supporting_pointers=(ptr,)) for r in rep.edit_rows)
        return real_reflect(**{**kw, "report": dataclasses.replace(rep, edit_rows=rows)})

    monkeypatch.setattr(B2, "reflect_on_task", reflect)
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B)}
    stream = _stream(tmp_path)
    launchers: list[FakeLauncher] = []
    improver = ScriptedImprover()
    report = stream.run_stream(_tasks(bundles, [TASK_A, TASK_B]), _runner(tmp_path, stream, improver=improver, launchers=launchers))
    assert not report["errors"] and report["blocks"] == 2 and report["p16_propensities_passed"], report
    a, b = _staged(tmp_path, 0, TASK_A), _staged(tmp_path, 1, TASK_B)

    # 1. Fitness v2 decided (gates pass for all; the selector broke the tie) and was recorded.
    assert set(a["telemetry"]["fitness_decisions"]) >= {"r0", "r1"}
    assert a["telemetry"]["selected_label"] == "agg1" and a["hidden_quality"] == 1.0 and a["base_run_outcomes"] == [0.0]
    # 2. Derivation: the task-specific tree is preserved; the generic tree has a new identity and lineage edge.
    d = a["derived_candidate"]
    assert d["tree_id"].startswith("gen:") and d["derived_from"].startswith("src:") and d["tree_id"][4:] != d["derived_from"][4:]
    assert stream.archive.task_specific_trees[d["derived_from"]]["guardrails.md"].startswith(f"- {MARKER}")
    assert "conformanceFixValue" not in json.dumps(d["generic_tree"])  # fix identifiers are never inherited
    # 3. Inheritance: re-executed twice, promoted at block end; block 2 starts from it (snapshot of block 1 had none).
    assert a["reexecution"]["outcomes"] == [1.0, 1.0] and a["parent_decision"]["action"] == "h0"
    snap0 = json.loads((tmp_path / "stream" / "blocks" / "block-000" / "snapshot.json").read_text())
    snap1 = json.loads((tmp_path / "stream" / "blocks" / "block-001" / "snapshot.json").read_text())
    assert snap0["archive_active_ids"] == [] and snap1["archive_active_ids"] == [d["tree_id"]]
    assert b["parent_decision"]["action"] == d["tree_id"] and b["base_run_outcomes"] == [1.0]
    # 4. Parent value: credited from the base runs that started from it (stratum-adjusted association).
    ent = stream.archive.entries[d["tree_id"]]
    assert ent.status == "active" and ent.applications == 1 and ent.base_outcomes[0]["basis"] == "base_runs"
    assert stream.archive.h0_outcomes and stream.archive.h0_outcomes[0]["task_id"] == TASK_A
    # 6. The editor-written C10 policy is part of the delivered tree; C10 is enabled in the main arm's executor.
    rx = [c for fl in launchers for c in fl.calls if c["run_id"].endswith("-main-rx1")]
    assert rx and "policies/c10_work.json" in rx[0]["tree"] and rx[0]["c10"]
    assert a["identity_stamp"]["c10_schema_version"] != "c10:none" and identity_stamp_problems(a["identity_stamp"]) == []
    # §2.2: every run records a complete stamp; its candidate tree id is that run's own tree.
    stamps = {r["run_id"]: r["metadata"]["identity_stamp"] for r in a["registry_entries"]}
    assert set(stamps) >= {f"{TASK_A}-main-base1", f"{TASK_A}-main-agg1"}
    assert all(identity_stamp_problems(st) == [] for st in stamps.values())
    assert stamps[f"{TASK_A}-main-base1"]["candidate_tree_id"] != stamps[f"{TASK_A}-main-agg1"]["candidate_tree_id"]
    assert stamps[f"{TASK_A}-main-base1"]["c10_schema_version"] == "c10:none"
    # B-5: one visibility decision per task, one observation per run with that run's own outcome.
    obs = {o["label"]: o for o in a["visibility_observations"]}
    assert obs["base1"]["quality"] == 0.0 and obs["agg1"]["quality"] == 1.0, obs
    assert {(o["action"], o["propensity"]) for o in obs.values()} == {(a["visibility_decision"]["action"],
                                                                        a["visibility_decision"]["propensity"])}
    # 7 (part): telemetry flows to editors: block 2's editor context has fitness, archive and LID views.
    seen_b = [p for role, tid, p in improver.contexts if tid == TASK_B and role == "improver_author" and p is not None]
    assert seen_b
    ctx = seen_b[0]
    assert (ctx / "archive" / "README.md").read_text().count(d["tree_id"]) >= 1
    assert (ctx / "fitness" / "base1.md").is_file() and (ctx / "telemetry" / "lid.md").is_file()
    # LID neighbours come only from committed (earlier) blocks: none in block 1, block 1's runs in block 2.
    assert all(r["reference_pool_size"] == 0 for r in a["telemetry"]["lid"])
    assert b["telemetry"]["lid"] and all(r["reference_pool_size"] > 0 for r in b["telemetry"]["lid"])
    assert f"`{TASK_B}-main-base1`" in (ctx / "telemetry" / "lid.md").read_text()
    # B-3 library: block 1's reflection reached the improver library at block end and block 2's editors read it.
    refl = a["telemetry"]["b2_reflection"]
    assert any(d["decision"] == "candidate" for d in refl["decisions"]), refl
    applied = report["block_reports"][0].get("improver_consolidation", {}).get("applied", [])
    assert any(r.get("op") and r.get("applied") for r in applied), applied
    assert any((p / "lessons.md").is_file() and "refine guardrails.md" in (p / "lessons.md").read_text() for p in seen_b)
    # §2.3 channels of improver lessons: exposure per shown stage; application recorded where cited;
    # Decision C: base-relative outcome association (here base=1.0 and candidate=1.0 → neutral, no outcome assoc).
    ich = b["improver_channel_events"]
    assert ich and any(e["applied"] and e["outcome_association"] == "neutral" and e["outcome_passed"] is None for e in ich), ich
    applied = report["block_reports"][1]["improver_channels"]
    assert applied["exposures"] == len(ich) and applied["applications"] >= 1 and applied["neutral_applications"] >= 1
    lessons_now = [les for les in stream.improver_store.list_lessons(active_only=True, include_archived=False)
                   if les.cue.endswith("refine guardrails.md")]
    assert lessons_now and lessons_now[0].envelope.channels.application >= 1 and lessons_now[0].envelope.channels.exposure >= 1
    # The pinned width is logged as a deterministic decision; B3 still refits at every block end.
    widths = [x for x in [*a["decisions"], *b["decisions"]] if x["kind"] == "b3_width"]
    assert len(widths) == 2 and all(w["forced"] and w["randomized"] is False and w["propensity"] == 1.0 for w in widths)
    assert stream.b3.blocks_observed == 2


@needs_tasks
def test_snapshot_is_frozen_within_a_block_and_never_rewritten_on_resume(tmp_path: Path) -> None:
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B)}
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=2, parallel=2, clock=lambda: 1_000.0)
    runner = _runner(tmp_path, stream)
    seen: list[str] = []
    barrier = threading.Barrier(2, timeout=60)

    def task_fn(t: BlockTaskInput, snap: Any, stage: Path) -> StagedTaskArtifacts:
        barrier.wait()  # both tasks of the block run concurrently
        seen.append(snap.bank_snapshot_id + "|" + ",".join(snap.archive_active_ids))
        return runner(t, snap, stage)

    report = stream.run_stream(_tasks(bundles, [TASK_A, TASK_B]), task_fn)
    assert not report["errors"] and len(set(seen)) == 1 and seen[0].endswith("|")  # neither saw the other's candidate
    # Both derived the same generic tree; one archive entry with two derivations, one re-execution each.
    entries = [e for e in stream.archive.entries.values()]
    assert len(entries) == 1 and len(entries[0].derivations) == 2 and len(entries[0].reexecutions) == 2
    path = tmp_path / "stream" / "blocks" / "block-000" / "snapshot.json"
    before = path.read_text()
    again = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=2, parallel=2, clock=lambda: 2_000.0)
    assert again.take_block_snapshot(0, "block-000").as_of_time == 1_000.0 and path.read_text() == before


@needs_tasks
def test_faithful_arm_runs_the_contract_and_its_library_grows_between_blocks(tmp_path: Path) -> None:
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B)}
    stream = _stream(tmp_path)
    launchers: list[FakeLauncher] = []
    improver = ScriptedImprover()
    report = stream.run_stream(_tasks(bundles, [TASK_A, TASK_B]), _runner(tmp_path, stream, arm="faithful", improver=improver,
                                                                           launchers=launchers))
    assert not report["errors"] and report["blocks"] == 2
    a, b = _staged(tmp_path, 0, TASK_A), _staged(tmp_path, 1, TASK_B)
    man = a["telemetry"]["deviation_manifest"]
    assert man["arm_name"] == R.H2_FAITHFUL_ARM_NAME and man["executor_adapter_limits"]["wall_timeout_s"] == 2400
    assert all(fl.step_cap == 1000 and fl.wall_timeout_s == 2400 and fl.max_attempts_on_non_delivery == 2 for fl in launchers)
    assert all(not c["features"] and not c["c10"] and not c["settings"] for fl in launchers for c in fl.calls)
    assert all("policies/c10_work.json" not in c["tree"] for fl in launchers for c in fl.calls)  # C1-C7 surface only
    assert a["parent_decision"]["action"] == "h2-faithful" and not a.get("derived_candidate")
    # The faithful arm's whole library: block 1's entry was merged at block end and copied to block 2's editors.
    assert a["library_entry_dir"] and stream.library.entries() == [TASK_A, TASK_B]
    snap1 = json.loads((tmp_path / "stream" / "blocks" / "block-001" / "snapshot.json").read_text())
    assert snap1["library_task_ids"] == [TASK_A]
    libs = [p for role, tid, p in improver.contexts if tid == TASK_B and role == "improver_author" and p is not None]
    assert libs and any((p / "library").is_dir() or any(p.rglob("EXPERIENCE.md")) for p in libs)


@needs_tasks
def test_stock_arm_and_visibility_settings_reach_the_executor(tmp_path: Path) -> None:
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A,)}
    stream = _stream(tmp_path)
    launchers: list[FakeLauncher] = []
    report = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path, stream, arm="stock", launchers=launchers))
    assert not report["errors"]
    a = _staged(tmp_path, 0, TASK_A)
    assert a["parent_decision"]["action"] == "h0" and len(launchers[0].calls) == 1 and launchers[0].calls[0]["tree"] == {}
    # Main arm: the run-start visibility arm becomes forced sidecar settings for every executor run.
    stream2 = BlockFrozenStreamRunner(out_dir=tmp_path / "s2", block_size=1, parallel=1, clock=lambda: 1_000.0)
    ls2: list[FakeLauncher] = []
    stream2.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / "r2", stream2, launchers=ls2))
    staged = json.loads((tmp_path / "s2" / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())
    action = staged["visibility_decision"]["action"]
    profiles = {c["settings"].get("profile") for fl in ls2 for c in fl.calls}
    want = {"none": "stock", "view": "evoh-views", "lessons": "evoh-memory", "view+lessons": "evoh-views"}[action]
    assert profiles and all(p is not None and p.startswith(want) for p in profiles)
    assert staged["identity_stamp"]["randomized_action"] == f"visibility:{action}"


@needs_tasks
def test_spend_cap_keeps_staged_evidence_and_failures_leave_the_block_uncommitted(tmp_path: Path) -> None:
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B, TASK_C)}
    calls: dict[str, Any] = {"n": 0, "trip_at": None}

    def guard(kind: str, label: str) -> None:
        calls["n"] += 1
        if calls["trip_at"] is not None and calls["n"] >= calls["trip_at"]:
            raise SpendCapReached("test cap")

    # Count the first two tasks' guarded units, then trip in the middle of the second task (the tasks' unit
    # counts differ, e.g. when a bundle earns add-one contrasts, so each is measured).
    probe1 = _stream(tmp_path / "probe1")
    probe1.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / "probe1", probe1, before_unit=guard))
    units_a = calls["n"]
    calls["n"] = 0
    probe2 = _stream(tmp_path / "probe2")
    probe2.run_stream(_tasks(bundles, [TASK_A, TASK_B]), _runner(tmp_path / "probe2", probe2, before_unit=guard))
    units_b = calls["n"] - units_a
    assert units_b >= 2
    calls["n"] = 0
    calls["trip_at"] = units_a + max(1, units_b // 2)

    stream = _stream(tmp_path)
    tasks = _tasks(bundles, [TASK_A, TASK_B, TASK_C])
    report = stream.run_stream(tasks, _runner(tmp_path, stream, before_unit=guard))
    assert report["spend_capped"] and report["partial"] and not report["errors"]
    assert report["blocks"] == 1 and stream.current_index() == 1  # block 2 is NOT committed on a spend cap
    capped = tmp_path / "stream" / "blocks" / "block-001" / "staging" / f"{TASK_B}.json"
    art = json.loads(capped.read_text())
    assert art["spend_capped"] and art["task_id"] == TASK_B and art["decisions"]  # its partial evidence is kept on disk

    # Resume with budget: the capped task re-runs (its partial file kept for audit), the block commits.
    calls["trip_at"] = None
    rep = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=1, parallel=1, clock=lambda: 1_000.0).run_stream(
        tasks, _runner(tmp_path / "r-resume", stream))
    assert not rep["errors"] and not rep["partial"] and rep["blocks"] == 3
    assert (capped.parent / f"{TASK_B}.capped-1.json").is_file()

    # A hard failure in a task: its block is not committed; a resume retries it.
    stream2 = BlockFrozenStreamRunner(out_dir=tmp_path / "s2", block_size=2, parallel=1, clock=lambda: 1_000.0)
    ok_runner = _runner(tmp_path / "r2", stream2)
    state = {"fail": True}

    def flaky(t: BlockTaskInput, snap: Any, stage: Path) -> StagedTaskArtifacts:
        if t.task_id == TASK_B and state["fail"]:
            raise RuntimeError("boom")
        return ok_runner(t, snap, stage)

    rep = stream2.run_stream(_tasks(bundles, [TASK_A, TASK_B]), flaky)
    assert rep["errors"] and rep["blocks"] == 0 and stream2.current_index() == 0
    state["fail"] = False
    rep2 = BlockFrozenStreamRunner(out_dir=tmp_path / "s2", block_size=2, parallel=1, clock=lambda: 1_000.0).run_stream(
        _tasks(bundles, [TASK_A, TASK_B]), flaky)
    assert not rep2["errors"] and rep2["blocks"] == 1 and rep2["block_reports"][0]["tasks_committed"] == [TASK_A, TASK_B]

    # Close-partial (operator action): commit a block with what is staged, the rest recorded as skipped.
    s3 = BlockFrozenStreamRunner(out_dir=tmp_path / "s3", block_size=2, parallel=1, clock=lambda: 1_000.0)
    state["fail"] = True
    s3.run_stream(_tasks(bundles, [TASK_A, TASK_B]), flaky)
    closed = s3.close_partial(0)
    assert closed["tasks_committed"] == [TASK_A] and closed["skipped_tasks"] == [TASK_B]
    meta = json.loads((tmp_path / "s3" / "state" / "v0001" / "commit.json").read_text())
    assert meta["skipped"] == [TASK_B]


def test_resume_refuses_a_changed_task_list_and_append_adds_new_blocks(tmp_path: Path) -> None:
    """Finding 4: a resume must request the defined stream; tasks are added only by an explicit append."""
    from core.block_stream import StreamDefinitionError

    def staged_fn(t: BlockTaskInput, snap: Any, stage: Path) -> StagedTaskArtifacts:
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0)
    first = [BlockTaskInput(TASK_A, "", 1.0)]
    rep = stream.run_stream(first, staged_fn)
    assert rep["blocks"] == 1 and not rep["partial"]
    ran: list[str] = []

    def counting(t: BlockTaskInput, snap: Any, stage: Path) -> StagedTaskArtifacts:
        ran.append(t.task_id)
        return staged_fn(t, snap, stage)

    again = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0)
    with pytest.raises(StreamDefinitionError):
        again.run_stream([BlockTaskInput(TASK_B, "", 2.0)], counting)  # the old bug: B silently skipped
    assert ran == [] and again.current_index() == 1
    with pytest.raises(StreamDefinitionError):
        BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0,
                                mechanisms={"b3_allocator": False}).run_stream(first, counting)
    rep2 = again.run_stream([BlockTaskInput(TASK_B, "", 2.0)], counting, append=True)
    assert ran == [TASK_B] and rep2["blocks"] == 2 and not rep2["partial"]
    d = json.loads((tmp_path / "s" / "stream.json").read_text())
    assert [[t["task_id"] for t in b["tasks"]] for b in d["blocks"]] == [[TASK_A], [TASK_B]]
    # Re-running the full definition is a no-op that reports every block.
    rep3 = again.run_stream([BlockTaskInput(TASK_A, "", 1.0), BlockTaskInput(TASK_B, "", 2.0)], counting)
    assert ran == [TASK_B] and rep3["blocks"] == 2


def _art(tid: str, t: float, **kw: Any) -> StagedTaskArtifacts:
    base: dict[str, Any] = dict(
        task_id=tid, group_id=f"grp-{tid}", task_time=t, split="DEV", band="band", failure_class="partial_fix", ok=True,
        cost_usd=0.1, stock_cost_usd=0.04, t0_passed=True, hidden_quality=1.0, matched_h0_score=None, identity_stamp={},
        parent_decision={"action": "h0", "propensity": 1.0, "randomized": False},
        visibility_decision={"action": "view", "propensity": 0.4, "context": {"task_type": "maven", "band": "band"}},
        b3_decision={"action": "agg_k=1", "agg_k": 1, "propensity": 0.9, "features": {}},
    )
    base.update(kw)
    return StagedTaskArtifacts(**base)


def test_coupling_8_promotion_candidates_reach_the_improver_library_as_association(tmp_path: Path) -> None:
    # A single-repository stream: promotions land in its per-repository scope, where improver retrieval reads (a
    # mixed-repository stream routes them by the supporting tasks' repositories).
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, clock=lambda: 1_000.0, repository="repo-a")
    cand = {"cue": "a serializer fix that passes the edited class but not its JsonTreeWriter twin",
            "procedure": "diff JsonTreeWriter against JsonWriter for every overload touched by the fix",
            "pointers": [["ev:r1:1", "event", "T0"]], "task_id": "t1", "failure_class": "partial"}
    blk0 = [_art("t1", 1.0, lesson_candidates=(cand,), exec_pointers=(("ev:r1:1", "event", "T0"),))]
    stream.take_block_snapshot(0, "block-000")
    s0 = stream.commit_block_atomic(0, "block-000", blk0)
    admitted = s0["bank_consolidation"]["admitted"]
    assert admitted, s0["bank_consolidation"]
    lesson_id = s0["bank_consolidation"]["decisions"][admitted[0]]["revision"]
    # Applied in two tasks of the next block with full passes: two positive associations → promotion candidate.
    ev = lambda tid: {"item_id": lesson_id, "exposed": True, "applied": True, "outcome_passed": True, "run_id": f"{tid}-r",
                      "evidence_pointer": f"run:{tid}-r"}
    blk1 = [_art(t, tt, channel_events=(ev(t),), event_pointers=((f"run:{t}-r", "run", "D"),)) for t, tt in (("t2", 2.0), ("t3", 3.0))]
    stream.take_block_snapshot(1, "block-001")
    s1 = stream.commit_block_atomic(1, "block-001", blk1)
    assert s1["promotions"]["promotion_candidates"] == 1
    promos = json.loads((stream.current_dir() / "experience_bank" / "promotion_candidates.json").read_text())
    assert promos[0]["evidence_label"] == "association" and sorted(promos[0]["supporting_tasks"]) == ["t2", "t3"]
    # Exposure without application never creates an outcome association; a failed applied run is negative, not harm.
    vs = stream.bank.values[stream.bank.lineage_id(lesson_id)]
    assert vs.n_positive == 2 and vs.n_negative == 0
    # The promotion cites the grounded run pointers and lands in the improver library, labelled as association.
    promoted = s1["promotions"]["promoted"]["promoted"]
    assert promoted and not promoted[0]["unresolved"] and {"run:t2-r", "run:t3-r"} <= set(promoted[0]["registered_pointers"])
    lessons = [les for les in stream.improver_store.list_lessons(active_only=True, include_archived=False)
               if "JsonTreeWriter" in les.cue]
    assert lessons and str(lessons[0].envelope.scope) == f"{stream.improver_scope}/repo-a" and lessons[0].domain == "repo-a"


def test_coupling_9_visibility_learns_only_from_logged_propensities_and_is_idempotent(tmp_path: Path) -> None:
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, clock=lambda: 1_000.0)
    stream.take_block_snapshot(0, "block-000")
    v0 = stream.visibility.version
    stream.commit_block_atomic(0, "block-000", [_art("t1", 1.0), _art("t2", 2.0, hidden_quality=0.0)])
    v1 = stream.visibility.to_dict()
    assert stream.visibility.version != v0 and stream.visibility.version.startswith("vis-v1:block-000:")
    stream.commit_block_atomic(0, "block-000", [_art("t1", 1.0)])  # re-commit: no-op
    assert stream.visibility.to_dict() == v1
    bad = BlockFrozenStreamRunner(out_dir=tmp_path / "bad", block_size=1, clock=lambda: 1_000.0)
    bad.take_block_snapshot(0, "block-000")
    with pytest.raises(ValueError, match="propensity"):
        bad.commit_block_atomic(0, "block-000", [_art("t1", 1.0, visibility_decision={"action": "view", "context": {}})])
    # P16 over the stream's decisions: a missing propensity is a failure, deterministic choices are exempt.
    assert not verify_p16_propensity_logged([{"action": "view"}]).passed
    assert verify_p16_propensity_logged([{"action": "h0", "randomized": False}]).passed


def test_coupling_10_fitness_is_refit_per_block_on_dev_rows_only(tmp_path: Path) -> None:
    seen: list[tuple[int, str, str]] = []

    def refit(entries: Any, block_id: str, prev: FitnessVersion) -> FitnessVersion:
        seen.append((len(entries), block_id, prev.version))
        return FitnessVersion(f"fit-v2:test-{block_id}", ("DEV",), block_id, {}, {})

    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0, fitness_refit_fn=refit)
    row = lambda tid, run: {"canonical_key": f"{tid}|g|{run}|a", "task_id": tid, "group_id": "g", "split": "DEV", "run_id": run}
    stream.take_block_snapshot(0, "block-000")
    stream.commit_block_atomic(0, "block-000", [_art("t1", 1.0, registry_entries=(row("t1", "r1"), row("t1", "r2")))])
    snap1 = stream.take_block_snapshot(1, "block-001")
    assert snap1.fitness_version.version == "fit-v2:test-block-000" and snap1.fitness_version.frozen_for_block == "block-000"
    stream.commit_block_atomic(1, "block-001", [_art("t2", 2.0, registry_entries=(row("t2", "r3"), row("t1", "r1")))])
    assert seen == [(2, "block-000", "fit-v2:init"), (3, "block-001", "fit-v2:test-block-000")]  # accumulated, deduplicated
    stream.take_block_snapshot(2, "block-002")
    with pytest.raises(SplitRoutingError, match="not DEV"):
        stream.commit_block_atomic(2, "block-002", [_art("t3", 3.0, registry_entries=({**row("t3", "r9"), "split": "HOLDOUT"},))])


def test_stream_refuses_held_out_and_unlisted_tasks(tmp_path: Path) -> None:
    m = json.loads((REPO_ROOT / "work" / "evoh-p-track" / "assignment" / "manifest.json").read_text())
    holdout = next(t for a in m["assignments"] if a["split"] == "HOLDOUT" for t in a["task_ids"])
    stream = _stream(tmp_path)
    for tid in (holdout, "not-a-task"):
        with pytest.raises(SplitRoutingError):
            stream.run_stream([BlockTaskInput(tid, "g", 1.0)], lambda *a: None)  # type: ignore[arg-type]
    stream.take_block_snapshot(0, "block-000")
    with pytest.raises(SplitRoutingError):
        stream.commit_block_atomic(0, "block-000", [_art("t", 1.0, split="HOLDOUT")])


@needs_tasks
def test_p20_crash_at_every_persistence_boundary_of_a_commit_resumes_to_the_reference(tmp_path: Path, monkeypatch) -> None:
    """P20 by fault injection: crash the block commit at EVERY write (file writes, renames, appends) and
    resume in a fresh runner; the state always equals the uninterrupted reference and no evidence is
    applied twice. Power loss is covered by the fsync ordering and `formal/StreamCommit.tla`."""
    import builtins
    import os
    import shutil as sh

    from core.durable import InjectedCrash

    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A,)}
    template = tmp_path / "template"
    stream = BlockFrozenStreamRunner(out_dir=template, block_size=1, parallel=1, clock=lambda: 1_000.0)
    t0 = stream._route(_tasks(bundles, [TASK_A]))[0]
    stream.define([t0])
    snap = stream.take_block_snapshot(0, "block-000")
    art = _runner(tmp_path / "run", stream)(t0, snap, template / "blocks" / "block-000" / "work")
    staged = [StagedTaskArtifacts.from_dict(json.loads(json.dumps(art.to_dict(), default=str)))]

    ref_dir = tmp_path / "reference"
    sh.copytree(template, ref_dir, symlinks=True)
    ref = BlockFrozenStreamRunner(out_dir=ref_dir, block_size=1, parallel=1, clock=lambda: 1_000.0)
    ref.commit_block_atomic(0, "block-000", staged)
    reference = ref.state_digest()

    state = {"n": 0, "at": None}
    real_replace, real_write_text, real_open = os.replace, Path.write_text, builtins.open

    def tick(label: str) -> None:
        state["n"] += 1
        if state["at"] is not None and state["n"] == state["at"]:
            raise InjectedCrash(f"crash at write {state['n']} ({label})")

    def replace(src: Any, dst: Any, *a: Any, **k: Any) -> Any:
        tick(f"replace {dst}")
        return real_replace(src, dst, *a, **k)

    def write_text(self: Path, *a: Any, **k: Any) -> Any:
        tick(f"write {self}")
        return real_write_text(self, *a, **k)

    def opener(file: Any, mode: str = "r", *a: Any, **k: Any) -> Any:
        if any(c in mode for c in "wax+"):
            tick(f"open {file} {mode}")
        return real_open(file, mode, *a, **k)

    def commit_with_crash_at(at: int | None, out: Path) -> bool:
        state.update(n=0, at=at)
        runner = BlockFrozenStreamRunner(out_dir=out, block_size=1, parallel=1, clock=lambda: 1_000.0)
        with monkeypatch.context() as m:
            m.setattr(os, "replace", replace)
            m.setattr(Path, "write_text", write_text)
            m.setattr(builtins, "open", opener)
            try:
                runner.commit_block_atomic(0, "block-000", staged)
                return False
            except InjectedCrash:
                return True

    probe = tmp_path / "probe"
    sh.copytree(template, probe, symlinks=True)
    commit_with_crash_at(None, probe)
    total = state["n"]
    assert total > 20, total
    points = list(range(1, total + 1))
    for at in points:
        out = tmp_path / f"crash-{at}"
        sh.copytree(template, out, symlinks=True)
        crashed = commit_with_crash_at(at, out)
        assert crashed, f"no crash at write {at} of {total}"
        resumed = BlockFrozenStreamRunner(out_dir=out, block_size=1, parallel=1, clock=lambda: 1_000.0)
        if resumed.current_index() == 0:
            resumed.commit_block_atomic(0, "block-000", staged)
        again = resumed.commit_block_atomic(0, "block-000", staged)  # replay of a committed block: no-op
        assert resumed.current_index() == 1 and not list((out / "state").glob("*.tmp*")), at
        assert again["state_digest"] == resumed.state_digest() == reference, f"crash at write {at} diverged"
        sh.rmtree(out)


@needs_tasks
def test_b3_randomized_width_is_decided_after_base_runs_and_b1_and_logged(tmp_path: Path) -> None:
    """D-9: B3 chooses k in {0,1,2} after the base runs and the pre-propose B1 analysis, with an exact
    propensity; k=0 delivers the stopping-point-0 selection without a population step."""
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B, TASK_C)}
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=3, parallel=1, clock=lambda: 1_000.0)
    launchers: list[FakeLauncher] = []
    report = stream.run_stream(_tasks(bundles, [TASK_A, TASK_B, TASK_C], forced_k=None),
                               _runner(tmp_path, stream, launchers=launchers, max_k_override=2))
    assert not report["errors"] and report["p16_propensities_passed"]
    for tid in (TASK_A, TASK_B, TASK_C):
        art = _staged(tmp_path, 0, tid)
        w = next(d for d in art["decisions"] if d["kind"] == "b3_width")
        assert w["randomized"] and 0 < w["propensity"] <= 1 and abs(sum(w["probabilities"].values()) - 1) < 1e-6
        assert w["propensity"] == w["probabilities"][w["action"]]
        assert set(w["features"]) >= {"base_disagreement_count", "b1_divergence_count", "fitness_spread", "parent_value"}
        k = art["telemetry"]["agg_k"]
        assert k == w["agg_k"]
        runs = [c["run_id"] for fl in launchers for c in fl.calls if c["run_id"].startswith(f"{tid}-main-")]
        n_extra = sum(1 for r in runs if any(tag in r for tag in ("-rx", "-abl", "-add1")))
        assert len(runs) - n_extra == 1 + 3 * k  # b + 3k rollouts (excluding re-executions and fixed ablations)
        if k == 0:
            assert art["telemetry"]["schedule"] == "retry" and art["telemetry"]["selected_label"] == "base1"


def _tree_hashes(root: Path) -> dict[str, str]:
    import hashlib

    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_published_versions_are_immutable_and_operator_actions_publish_their_own_version(tmp_path: Path) -> None:
    """Readers, later commits and operator actions never modify a published version (P20's premise)."""
    from core.block_stream import StreamLockedError, resolve_archive_root

    cand = {"cue": "a serializer fix that passes the edited class but not its JsonTreeWriter twin",
            "procedure": "diff JsonTreeWriter against JsonWriter for every overload touched by the fix",
            "pointers": [["ev:r1:1", "event", "T0"]], "task_id": "t1", "failure_class": "partial"}
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0)
    stream.take_block_snapshot(0, "block-000")
    stream.commit_block_atomic(0, "block-000", [_art("t1", 1.0, lesson_candidates=(cand,), exec_pointers=(("ev:r1:1", "event", "T0"),))])
    published = {v: _tree_hashes(tmp_path / "s" / "state" / v) for v in ("v0000", "v0001")}

    reader = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0)
    reader.state_digest(), reader.archive.active_entries(), reader.bank.values, reader.lid_reference_runs()
    assert resolve_archive_root(tmp_path / "s") == tmp_path / "s" / "state" / "v0001" / "archive"

    # An operator action is its own version; it does not count as a block.
    with pytest.raises(KeyError):
        reader.operator_action("restore", tree_id="gen:missing")  # nothing to restore: refused, nothing published
    assert reader.current_index() == 1 and not list((tmp_path / "s" / "state").glob("*.tmp"))

    # One writer at a time: a second writer is refused while the first holds the stream.
    with stream.writer():
        with pytest.raises(StreamLockedError):
            reader.commit_block_atomic(1, "block-001", [_art("t2", 2.0)])
    stream.take_block_snapshot(1, "block-001")
    stream.commit_block_atomic(1, "block-001", [_art("t2", 2.0)])
    assert stream.blocks_committed() == 2 and [m["block_id"] for m in stream.committed_blocks()] == ["block-000", "block-001"]
    for v, hashes in published.items():
        assert _tree_hashes(tmp_path / "s" / "state" / v) == hashes, f"{v} was modified after publication"
