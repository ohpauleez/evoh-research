"""Stage 0B tests: grouping, ExposureLedger, Hypothesis P10 reference oracle, and offline Git mining."""
from __future__ import annotations

from pathlib import Path
from hypothesis import given, settings, strategies as st
import pytest

from core.assignment import (
    ExposureLedger,
    ExposureViolationError,
    TaskCandidate,
    assign_splits,
    group_tasks,
    reference_assign_groups,
)
from core.mining import build_task_brief, mine_git_candidates
from core.records import SplitKind
from core.verifiers import verify_p9_exposure_accounting, verify_p10_assignment_integrity


def test_grouping_rules_and_file_overlap_non_merge() -> None:
    tasks = [
        TaskCandidate("t1", "gson", "hard", "band", "2024-03-01T00:00:00Z", "pid-dup", "nd1", touched_files=("A.java",)),
        TaskCandidate("t2", "gson", "hard", "band", "2024-03-02T00:00:00Z", "pid-dup", "nd2", touched_files=("A.java",)),
        TaskCandidate("t3", "gson", "hard", "band", "2024-03-05T00:00:00Z", "pid-3", "nd3", touched_methods=("JsonReader.java#nextDouble",), touched_files=("JsonReader.java",)),
        TaskCandidate("t4", "gson", "hard", "band", "2024-03-20T00:00:00Z", "pid-4", "nd4", touched_methods=("JsonReader.java#nextDouble",), touched_files=("JsonReader.java",)),
        TaskCandidate("t5", "gson", "hard", "band", "2024-03-06T00:00:00Z", "pid-5", "nd5", touched_methods=("JsonReader.java#nextString",), touched_files=("JsonReader.java",)),
        TaskCandidate("t6", "gson", "hard", "band", "2024-03-07T00:00:00Z", "pid-6", "nd6", touched_methods=("JsonReader.java#nextInt",), touched_files=("JsonReader.java",)),
        TaskCandidate("t7", "gson", "hard", "band", "2024-07-01T00:00:00Z", "pid-7", "nd7", touched_methods=("JsonReader.java#nextDouble",), touched_files=("JsonReader.java",)),
    ]
    groups = group_tasks(tasks)
    by_task = {tid: g.group_id for g in groups for tid in g.task_ids}
    assert by_task["t1"] == by_task["t2"]
    assert by_task["t3"] == by_task["t4"]
    assert by_task["t5"] != by_task["t6"]  # File overlap alone NEVER merges (§8.3.1)
    assert by_task["t3"] != by_task["t7"]  # Outside 30-day window


@settings(max_examples=50, deadline=None)
@given(
    secret=st.binary(min_size=8, max_size=32),
    n_groups=st.integers(min_value=6, max_value=40),
)
def test_p10_differential_against_executable_reference_model(secret: bytes, n_groups: int) -> None:
    """Property P10: production assignment matches independent executable oracle across arbitrary histories."""
    candidates = [
        TaskCandidate(
            task_id=f"task-{i:03d}",
            repository="gson" if i % 2 == 0 else "jackson-core",
            presentation="hard",
            band="band" if i % 3 != 0 else "hard",
            timestamp=f"2024-{(i % 12) + 1:02d}-{(i % 25) + 1:02d}T12:00:00Z",
            patch_id=f"patch-{i}",
            normalized_diff_hash=f"nd-{i}",
        )
        for i in range(n_groups)
    ]
    groups = group_tasks(candidates)
    manifest = assign_splits(groups, secret, protocol_id="prop-test", min_tasks_per_block=5)

    specs = [(a.group_id, a.block_id, a.stratum) for a in manifest.assignments]
    oracle = reference_assign_groups(specs, secret, manifest.shares)
    actual = {a.group_id: a.split for a in manifest.assignments}
    assert actual == oracle
    assert verify_p10_assignment_integrity(manifest, revealed_secret=secret).passed
    assert manifest.verify_reveal(secret + b"x") is False


def test_exposure_ledger_p9_retirement_and_vault_single_use_p10() -> None:
    candidates = [
        TaskCandidate(
            task_id=f"t-{i:02d}",
            repository="gson",
            presentation="hard",
            band="band",
            timestamp=f"2024-01-{(i % 28) + 1:02d}T00:00:00Z",
            patch_id=f"p-{i}",
            normalized_diff_hash=f"n-{i}",
        )
        for i in range(20)
    ]
    secret = b"operator-held-test-secret-012345"
    manifest = assign_splits(group_tasks(candidates), secret, protocol_id="p9-test", min_tasks_per_block=10)
    ledger = ExposureLedger(manifest, max_holdout_exposures=3)

    holdout_gid = manifest.groups_in_split(SplitKind.HOLDOUT)[0].group_id
    vault_gid = manifest.groups_in_split(SplitKind.VAULT)[0].group_id

    with pytest.raises(ExposureViolationError, match="P1 violation"):
        ledger.record_learner_ingestion(holdout_gid)
    with pytest.raises(ExposureViolationError, match="P1 violation"):
        ledger.record_learner_ingestion(vault_gid)

    for idx in range(1, 4):
        ledger.record_validation_use(
            holdout_gid, decision_id=f"d{idx}", margin_required=0.02, observed_delta=0.05, timestamp="2024-05-01T00:00:00Z"
        )
    assert ledger.is_retired(holdout_gid) is True
    with pytest.raises(ExposureViolationError, match="retired"):
        ledger.record_validation_use(
            holdout_gid, decision_id="d4", margin_required=0.02, observed_delta=0.05, timestamp="2024-05-02T00:00:00Z"
        )

    ledger.record_vault_final_use(vault_gid, decision_id="final-stage6", observed_delta=0.1, timestamp="2024-06-01T00:00:00Z")
    with pytest.raises(ExposureViolationError, match="single-use"):
        ledger.record_vault_final_use(vault_gid, decision_id="final-retry", observed_delta=0.1, timestamp="2024-06-02T00:00:00Z")

    assert verify_p9_exposure_accounting(ledger).passed
    assert verify_p10_assignment_integrity(manifest, revealed_secret=secret, exposure_ledger=ledger).passed


def test_offline_mining_on_pinned_gson_and_jackson_repos() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    gson_repo = repo_root / "references" / "projects" / "gson"
    jackson_repo = repo_root / "references" / "projects" / "jackson-core"
    if not (gson_repo / ".git").exists() or not (jackson_repo / ".git").exists():
        pytest.skip("pinned gson/jackson-core submodules not present")

    gson_mined = mine_git_candidates(gson_repo, "gson", since="2024-01-01", max_commits=10)
    jackson_mined = mine_git_candidates(jackson_repo, "jackson-core", since="2024-01-01", max_commits=10)
    assert len(gson_mined) >= 5
    assert len(jackson_mined) >= 5
    # E3 fix verified: touched_methods must populate on real Java commits!
    assert any(c.touched_methods for c in gson_mined), "expected non-empty touched_methods on Gson commits"
    assert any(c.touched_methods for c in jackson_mined), "expected non-empty touched_methods on Jackson commits"

    sample = gson_mined[0]
    assert sample.patch_id and sample.normalized_diff_hash
    easy = build_task_brief(sample, presentation="easy")
    hard = build_task_brief(sample, presentation="hard", failing_test_output="AssertionError: expected 0")
    assert "Candidate Production Files" in easy
    # E4 fix verified: hard brief is symptom-only and NEVER leaks the fix commit subject
    assert "Observed Failing Behavior" in hard and "diff --git" not in hard
    assert sample.subject not in hard

    # Decision 4 verified: paired easy + hard presentations share one task group & split
    e_cand, h_cand = sample.to_paired_candidates(band="band")
    paired_groups = group_tasks([e_cand, h_cand])
    assert len(paired_groups) == 1
    assert "|multi|" in paired_groups[0].stratum
