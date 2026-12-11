"""Phase 8 L1 tests: end-to-end 2-block mock flow (seq k=1 -> archive parent -> agg k=2), P20 crash/resume, and daily opt-in lane."""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time

import pytest

from core.archive import HarnessArchive
from core.b3_allocator import B3AllocationContext
from core.block_stream import (
    BlockFrozenStreamRunner,
    BlockTaskInput,
    BlockSnapshot,
    IdentityStamp,
    StagedTaskArtifacts,
)
from core.cli import main as evoh_cli_main
from core.improver_adapter import ProposerReply
from core.records import ExecutionIdentity, SplitKind
from core.recursion_v2 import run_adapted_nested_sequential, run_adapted_parallel
from core.substrate_v2 import Install, OpencodeV2Substrate, RunView
from core.verifiers import verify_p16_propensity_logged, verify_p20_atomic_commit_idempotence
from core.visibility_control import VisibilityContext
from tests.support.synthetic_manifest import write_synthetic_manifest



def _screened(tree: dict) -> dict:
    """A derived candidate whose genericity screen ran with a (scripted) splitter that flagged nothing."""
    from core.archive import derive_generic_candidate

    cand = derive_generic_candidate(tree, fix_identifiers=(), splitter_fn=lambda files: [])
    return {**cand.to_dict(), "source_tree": dict(tree)}

def _manifest(tmp_path: Path, ids: list[str]) -> Path:
    return write_synthetic_manifest(tmp_path / "manifest.json", ids)


class _MockProposer:
    def call(
        self,
        mission: str,
        context_dir: Path | None,
        label: str,
        *,
        role: str = "improver_author",
        harvest: str | None = None,
        timeout: int = 3600,
        task_id: str = "adhoc",
        round_index: int | None = None,
        read_only_workspace: bool = False,
    ) -> ProposerReply:
        if role == "selector" or "```choice" in mission:
            return ProposerReply(label=label, text="<why>Pick A.</why>\n```choice\nA\n```", ok=True, replayed=True)
        if role == "reflector" or "<experience>" in mission:
            return ProposerReply(label=label, text="<experience>NO_ENTRY</experience>", ok=True, replayed=True)
        hdir = (context_dir / "harness") if context_dir is not None else None
        if hdir is not None and harvest:
            hdir.mkdir(parents=True, exist_ok=True)
            (hdir / "systemprompt.md").write_text(
                f"# Procedure from {label}\nCheck sibling overloads and run module tests.\n", encoding="utf-8"
            )
            (hdir / "guardrails.md").write_text("- Reproduce before editing.\n", encoding="utf-8")
        return ProposerReply(
            label=label,
            text=f"<notes>Added overload procedure in {label}.</notes>",
            ok=True,
            replayed=True,
            harvested_dir=hdir,
        )


def _mock_substrate(tmp_path: Path) -> OpencodeV2Substrate:
    def _launch(task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int) -> RunView:
        run_dir.mkdir(parents=True, exist_ok=True)
        diff = f"diff --git a/A.java b/A.java\n--- a/A.java\n+++ b/A.java\n@@ -1 +1 @@\n-x\n+y_{run_id}\n"
        (run_dir / "deliverable.diff").write_text(diff, encoding="utf-8")
        traj = run_dir / "trajectory.md"
        traj.write_text(f"# Trajectory {run_id}\n<ev:{run_id}:1:aaa> ACTION edit A.java\n", encoding="utf-8")
        return RunView(
            label=run_id,
            run_id=run_id,
            run_dir=run_dir,
            ok=True,
            delivered=True,
            harness_fingerprint=install.fingerprint,
            deliverable_text=diff,
            t0_mandatory_passed=True,
            start_source_fingerprint="start-fp-1",
            scaffolding_sha256="scaff-1",
            trajectory_path=traj,
        )

    return OpencodeV2Substrate(launcher=_launch, staging_root=tmp_path / "staging_sub")


def _dummy_ident(snap_id: str) -> ExecutionIdentity:
    return ExecutionIdentity(
        opencode_version="v2.4.4",
        opencode_binary_sha256="binsha",
        plugin_pins={},
        role_map={"improver_author": "opus", "selector": "sol", "reflector": "sol"},
        scaffolding_sha256="scaff-1",
        compaction_background=False,
        step_cap=128,
        wall_timeout_s=1500,
        store_snapshot_id=snap_id,
        assessment_protocol_version="v2",
        env_hashes={"jdk": "21"},
        task_start_state_id="start-fp-1",
    )


def test_phase8_l1_within_block_parallelism_and_p20_crash_resume_idempotence(tmp_path: Path) -> None:
    runner = BlockFrozenStreamRunner(
        out_dir=tmp_path / "stream_p20",
        block_size=2,
        parallel=2,
        manifest_path=_manifest(tmp_path, ["t1", "t2"]),
    )
    # 1. Verify within-block parallelism (two tasks run concurrently and read the SAME frozen snapshot)
    barrier = threading.Barrier(2, timeout=5.0)
    seen_snapshots: list[str] = []

    def _task_fn(t: BlockTaskInput, snap: BlockSnapshot, stage_dir: Path) -> StagedTaskArtifacts:
        barrier.wait()  # Proves both tasks execute concurrently inside the block!
        seen_snapshots.append(snap.bank_snapshot_id)
        pdec = runner.archive.select_parent(start_mode="parent", failure_class=t.failure_class, seed=int(t.task_time))
        vctx = VisibilityContext("maven", t.band, 0.0, True)
        vdec = runner.visibility.decide(vctx, seed=int(t.task_time))
        b3dec = runner.b3.decide_agg_width(B3AllocationContext(), seed=int(t.task_time))
        stamp = IdentityStamp(
            infra_epoch=runner.infra_epoch,
            parent_tree_id=pdec.action,
            candidate_tree_id=f"cand:{t.task_id}",
            store_snapshot_id=snap.bank_snapshot_id,
            fitness_version=snap.fitness_version.version,
            visibility_policy_version=str(snap.visibility_policy_state.get("version")),
            parent_selection_version="parent-v1",
            b3_policy_version=str(snap.b3_policy_state.get("version")),
            c9_schema_version=vdec.c9_version,
            c10_schema_version="c10:v1",
            c11_program_hashes={"locate_entry_points": "abc123"},
            randomized_action=vdec.action,
            propensity=vdec.propensity,
        )
        return StagedTaskArtifacts(
            task_id=t.task_id,
            group_id=t.group_id,
            task_time=t.task_time,
            split=t.split.value,
            band=t.band,
            failure_class=t.failure_class,
            ok=True,
            cost_usd=0.05,
            stock_cost_usd=0.04,
            t0_passed=True,
            hidden_quality=1.0,
            matched_h0_score=0.5,
            identity_stamp=stamp.to_dict(),
            parent_decision=pdec.to_dict(),
            visibility_decision=vdec.to_dict(),
            b3_decision=b3dec.to_dict(),
            derived_candidate=_screened({"systemprompt.md": f"# Generic rule from {t.task_id}\n"}),
            reexecution_outcomes=(True, True),
            lesson_candidates=({"cue": f"cue unique {t.task_id}", "procedure": f"proc {t.task_id}"},),
        )

    tasks = [
        BlockTaskInput("t1", "grp-1", 1.0, SplitKind.DEV, "band", "partial_fix"),
        BlockTaskInput("t2", "grp-2", 2.0, SplitKind.DEV, "band", "partial_fix"),
    ]
    res = runner.run_stream(tasks, _task_fn)
    assert len(seen_snapshots) == 2 and seen_snapshots[0] == seen_snapshots[1]
    assert res["p16_propensities_passed"] is True
    assert len(runner.archive.active_entries()) == 2

    # 2. P20: crash after step 3 (and inside a step, after applying but before marking it done), resume,
    # and compare with an UNINTERRUPTED reference run of the same block in another directory.
    def staged_items() -> list[StagedTaskArtifacts]:
        return [
            StagedTaskArtifacts(
                task_id="tc1",
                group_id="grp-c1",
                task_time=1.0,
                split="DEV",
                band="band",
                failure_class="partial_fix",
                ok=True,
                cost_usd=0.05,
                stock_cost_usd=0.04,
                t0_passed=True,
                hidden_quality=1.0,
                matched_h0_score=0.5,
                identity_stamp={"infra_epoch": "e1"},
                parent_decision={"action": "h0", "propensity": 1.0},
                visibility_decision={"action": "view", "propensity": 0.25, "context": {}},
                b3_decision={"action": "agg_k=1", "agg_k": 1, "propensity": 0.85, "features": {}},
                derived_candidate=_screened({"systemprompt.md": "# Crash resume test rule\n"}),
                reexecution_outcomes=(1.0, 1.0),
                base_run_outcomes=(1.0, 0.0),
                lesson_candidates=({"cue": "crash resume lesson", "procedure": "check wal idempotence",
                                    "pointers": [["ev:tc1:1", "event", "T0"]]},),
                exec_pointers=(("ev:tc1:1", "event", "T0"),),
            )
        ]

    def fixed_clock() -> float:
        return 1_000.0

    reference = BlockFrozenStreamRunner(out_dir=tmp_path / "stream_reference", block_size=1, parallel=1, clock=fixed_clock)
    reference.take_block_snapshot(0, "block-000")
    ref_summary = reference.commit_block_atomic(0, "block-000", staged_items())

    runner2 = BlockFrozenStreamRunner(out_dir=tmp_path / "stream_crash", block_size=1, parallel=1, clock=fixed_clock)
    runner2.take_block_snapshot(0, "block-000")
    with pytest.raises(RuntimeError, match="injected crash after commit step 3"):
        runner2.commit_block_atomic(0, "block-000", staged_items(), fail_after_step=3)
    # A fresh process (new runner object) resumes; crash again inside the parent-selection refit.
    runner3 = BlockFrozenStreamRunner(out_dir=tmp_path / "stream_crash", block_size=1, parallel=1, clock=fixed_clock)
    with pytest.raises(RuntimeError, match="injected crash inside step5:vis:block-000"):
        runner3.commit_block_atomic(0, "block-000", staged_items(), fail_inside_key="step5:vis:block-000")
    # Nothing was published: CURRENT still names version 0 and only a temporary copy was left behind.
    assert runner3.current_index() == 0 and list((tmp_path / "stream_crash" / "state").glob("v0001.tmp"))
    runner4 = BlockFrozenStreamRunner(out_dir=tmp_path / "stream_crash", block_size=1, parallel=1, clock=fixed_clock)
    c1 = runner4.commit_block_atomic(0, "block-000", staged_items())
    d1 = runner4.state_digest()
    # Replaying the committed block changes nothing (no double counting).
    c2 = runner4.commit_block_atomic(0, "block-000", staged_items())
    d2 = runner4.state_digest()
    assert verify_p20_atomic_commit_idempotence(
        d1, reference.state_digest(), replayed_state_digest=d2, resumed_run_id="stream_crash", reference_run_id="stream_reference"
    ).passed
    assert c1["state_digest"] == c2["state_digest"] == d1 == ref_summary["state_digest"]
    assert runner4.current_index() == 1 and not list((tmp_path / "stream_crash" / "state").glob("*.tmp"))
    assert len(runner4.archive.active_entries()) == 1
    ent = runner4.archive.active_entries()[0]
    assert ent.reexecution_runs == 2 and len(ent.reexecutions) == 1  # re-execution recorded once
    assert runner4.visibility.to_dict() == reference.visibility.to_dict()  # visibility updated once
    assert len(runner4.archive.h0_outcomes) == 1


def test_phase8_l1_two_block_mock_flow_seq_k1_then_agg_k2(tmp_path: Path) -> None:
    """Mock-provider equivalent of Phase 8 L2 live smoke:
    Block 1: DEV task (seq, k=1) -> derived generic tree -> validated & promoted at block end.
    Block 2: DEV task starts from that active archive parent in agg k=2!
    """
    runner = BlockFrozenStreamRunner(out_dir=tmp_path / "two_block", block_size=1, parallel=1,
                                     manifest_path=_manifest(tmp_path, ["dev-blk1", "dev-blk2"]))
    sub = _mock_substrate(tmp_path)
    prop = _MockProposer()
    block2_parent_seen: list[str] = []
    block2_finals_seen: list[list[str]] = []

    def _run_task(t: BlockTaskInput, snap: BlockSnapshot, stage_dir: Path) -> StagedTaskArtifacts:
        pdec = runner.archive.select_parent(start_mode="parent", failure_class=t.failure_class, seed=int(t.task_time))
        vdec = runner.visibility.decide(VisibilityContext("maven", t.band, 0.0, True), seed=int(t.task_time))
        ident = _dummy_ident(snap.bank_snapshot_id)

        if snap.block_index == 0:
            # Block 1: seq k=1 from cold start H0
            assert pdec.action == "h0"
            out = run_adapted_nested_sequential(
                task_id=t.task_id,
                task_brief="Fix overload bug.",
                base_tree=pdec.tree,
                substrate=sub,
                proposer=prop,
                work_dir=stage_dir / "seq_k1",
                execution_identity=ident,
                base_runs=1,
                max_rounds=1,
                reflect=False,
            )
            chosen_tree = out.trees.get(out.finals[-1], {})
            agg_k = 1
        else:
            # Block 2: starts from Block 1's promoted active parent in agg k=2!
            block2_parent_seen.append(pdec.action)
            assert pdec.action.startswith("gen:") and pdec.tree
            out = run_adapted_parallel(
                task_id=t.task_id,
                task_brief="Fix second overload bug.",
                k=2,
                base_runs=2,
                base_tree=pdec.tree,
                substrate=sub,
                proposer=prop,
                work_dir=stage_dir / "agg_k2",
                execution_identity=ident,
                reflect=False,
            )
            block2_finals_seen.append(list(out.finals))
            assert out.finals == ["agg1", "agg2"]
            assert out.similarity["n"] == 2
            chosen_tree = out.trees.get(out.finals[-1], {})
            agg_k = 2

        stamp = IdentityStamp(
            infra_epoch=runner.infra_epoch,
            parent_tree_id=pdec.action,
            candidate_tree_id="cand:" + t.task_id,
            store_snapshot_id=snap.bank_snapshot_id,
            fitness_version=snap.fitness_version.version,
            visibility_policy_version=str(snap.visibility_policy_state.get("version")),
            parent_selection_version="parent-v1",
            b3_policy_version=str(snap.b3_policy_state.get("version")),
            c9_schema_version=vdec.c9_version,
            c10_schema_version="c10:v1",
            c11_program_hashes={},
            randomized_action=pdec.action,
            propensity=pdec.propensity,
        )
        return StagedTaskArtifacts(
            task_id=t.task_id,
            group_id=t.group_id,
            task_time=t.task_time,
            split="DEV",
            band="band",
            failure_class="partial_fix",
            ok=True,
            cost_usd=0.05,
            stock_cost_usd=0.04,
            t0_passed=True,
            hidden_quality=1.0,
            matched_h0_score=0.0,
            identity_stamp=stamp.to_dict(),
            parent_decision=pdec.to_dict(),
            visibility_decision=vdec.to_dict(),
            b3_decision={"action": f"agg_k={agg_k}", "agg_k": agg_k, "propensity": 1.0, "features": {}},
            derived_candidate=_screened(chosen_tree),
            reexecution_outcomes=(True, True),
        )

    tasks = [
        BlockTaskInput("dev-blk1", "grp-b1", 1.0, SplitKind.DEV, "band", "partial_fix"),
        BlockTaskInput("dev-blk2", "grp-b2", 2.0, SplitKind.DEV, "band", "partial_fix"),
    ]
    summary = runner.run_stream(tasks, _run_task)
    assert summary["blocks"] == 2
    assert len(block2_parent_seen) == 1 and block2_parent_seen[0].startswith("gen:")
    assert block2_finals_seen == [["agg1", "agg2"]]


def test_phase8_l1_daily_opt_in_lane_and_tier_e_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Seed archive with a research champion ONLY (no daily champion!)
    arch_dir = tmp_path / "arch"
    arch = HarnessArchive(arch_dir)
    ent, _ = arch.submit_derived_candidate(
        source_tree={"systemprompt.md": "# Reusable procedure\nVerify before finishing.\n"},
        origin_task_id="t1",
        origin_group_id="g1",
        splitter_fn=lambda files: [],
    )
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[True, True])
    arch.promote_block_candidates("b1")
    arch.credit_parent_outcome(ent.tree_id, outcome_score=1.0)
    arch.credit_parent_outcome(ent.tree_id, outcome_score=1.0)
    assert arch.research_champion_id == ent.tree_id
    assert arch.daily_champion_id is None

    # `evoh daily start --harness daily-champion` MUST refuse (never auto-promotes research champion!)
    with pytest.raises(SystemExit):
        evoh_cli_main(["daily", "start", "--repo", str(tmp_path), "--harness", "daily-champion", "--archive-root", str(arch_dir)])

    # `evoh daily start --harness research-champion` succeeds with explicit EXPERIMENTAL warning
    plan_out = tmp_path / "daily_plan.json"
    rc = evoh_cli_main(
        [
            "daily",
            "start",
            "--repo",
            str(tmp_path),
            "--harness",
            "research-champion",
            "--archive-root",
            str(arch_dir),
            "--out",
            str(plan_out),
        ]
    )
    assert rc == 0
    plan = json.loads(plan_out.read_text(encoding="utf-8"))
    assert plan["auto_loaded"] is False and plan["auto_promoted"] is False
    assert "EXPERIMENTAL" in plan["warning"]

    # Tier E CLI commands: scoreboard, registry, task, stream --dry-run
    assert evoh_cli_main(["scoreboard", "--phase", "phase-8", "--out", str(tmp_path / "sb.json")]) == 0
    assert (tmp_path / "sb.json").is_file()
    assert evoh_cli_main(["task", "list-forced-dev"]) == 0
    assert evoh_cli_main(["stream", "--out-dir", str(tmp_path / "cli_stream"), "--dry-run", "--block-size", "1", "--limit", "2"]) == 0
