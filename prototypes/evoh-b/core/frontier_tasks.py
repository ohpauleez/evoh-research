"""Frontier task labels and assessor agreement (JVM1, CON1, JML1; evoh-b Tier E, Phase 1 gate).

The Phase 1 gate compares the `FrontierScriptAssessor` with the frontier graders on the 13 graded
candidates of `work/capability-frontier-calibration/data/runs`. The reference labels are the
ADJUDICATED ones:

- JVM1 and JML1: the recorded `grading/result.json` verdicts (v1 graders);
- CON1: the qualified v2 regrade (`work/concurrency-grader-audit/data/regrades.json`), which replaces
  the five false v1 rejections (v1 required a deferred refund that the written contract does not).

Verdicts are compared exactly. In particular `proof_inconclusive` (a JML1 proof timeout) is a
disagreement with `complete`, never an equivalent; every disagreement is listed in the report.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any, Mapping, Sequence

from .task_spec import CON1_AUDIT_ROOT, FRONTIER_ROOT, FrontierScriptAssessor, TaskSpec, build_frontier_task_specs


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def adjudicated_frontier_labels(
    frontier_root: Path = FRONTIER_ROOT, audit_root: Path = CON1_AUDIT_ROOT
) -> list[dict[str, Any]]:
    """One row per graded candidate: original verdict, adjudicated verdict and its source.

    A CON1 candidate without a v2 regrade, or whose regrade names a different candidate or original
    verdict, raises: the label must be traceable to the exact candidate bytes.
    """
    regrades = json.loads((Path(audit_root) / "data" / "regrades.json").read_text(encoding="utf-8"))
    by_episode = {r["episode_id"]: r for r in regrades["rows"]}
    rows: list[dict[str, Any]] = []
    for run_dir in sorted((Path(frontier_root) / "data" / "runs").iterdir()):
        gfile, cdir = run_dir / "grading" / "result.json", run_dir / "candidate"
        if not (gfile.is_file() and cdir.is_dir()):
            continue
        rec = json.loads(gfile.read_text(encoding="utf-8"))
        task, original = str(rec["task"]), str(rec["verdict"])
        row = {
            "episode_id": run_dir.name,
            "task": task,
            "candidate_dir": str(cdir),
            "candidate_sha256": rec.get("candidate_sha256"),
            "original_verdict": original,
            "adjudicated_verdict": original,
            "label_source": "recorded grading (v1 grader)",
        }
        if task == "CON1":
            rg = by_episode.get(run_dir.name)
            if rg is None:
                raise ValueError(f"CON1 candidate {run_dir.name} has no v2 regrade")
            if rg["candidate_sha256"] != rec.get("candidate_sha256") or rg["source_sha256"] != _sha256(cdir / "AsyncPermits.java"):
                raise ValueError(f"CON1 regrade of {run_dir.name} does not name this candidate")
            if rg["original_verdict"] != original:
                raise ValueError(f"CON1 regrade of {run_dir.name} disagrees on the original verdict")
            row.update(
                adjudicated_verdict=str(rg["current_verdict"]),
                label_source=f"{regrades['version']} regrade: {rg['adjudication']}",
            )
        rows.append(row)
    return rows


def frontier_agreement_report(
    *,
    specs: Sequence[TaskSpec] | None = None,
    assessor: FrontierScriptAssessor | None = None,
    labels: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the assessor on copies of every graded candidate and compare with the adjudicated label."""
    specs_by_name = {sp.metadata["frontier_task"]: sp for sp in (specs or build_frontier_task_specs())}
    assessor = assessor or FrontierScriptAssessor()
    labels = list(labels if labels is not None else adjudicated_frontier_labels())
    rows: list[dict[str, Any]] = []
    tmp = Path(tempfile.mkdtemp(prefix="evoh-frontier-agree-"))
    try:
        for lab in labels:
            cand = tmp / str(lab["episode_id"])
            shutil.copytree(lab["candidate_dir"], cand)
            res = assessor.assess_hidden(specs_by_name[lab["task"]], cand)
            agrees = res.verdict == lab["adjudicated_verdict"]
            kind = None
            if not agrees:
                # A tool/solver timeout says nothing about the candidate; it is still a disagreement.
                kind = "infrastructure" if res.verdict in ("proof_inconclusive", "infrastructure_failure") else "semantic"
            rows.append(
                {
                    "episode_id": lab["episode_id"],
                    "task": lab["task"],
                    "original_verdict": lab["original_verdict"],
                    "adjudicated_verdict": lab["adjudicated_verdict"],
                    "assessor_verdict": res.verdict,
                    "assessor_status": res.status.value,
                    "agrees": agrees,
                    "disagreement_kind": kind,
                    "grader_version": res.details.get("grader_version"),
                    "details": {k: v for k, v in res.details.items() if k.endswith("_attempts") or k == "assertion"},
                    "commands": [dict(c) for c in res.commands],
                }
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    disagreements = [r for r in rows if not r["agrees"]]
    return {
        "graded_candidates": len(rows),
        "agreements": len(rows) - len(disagreements),
        "disagreements": disagreements,
        "semantic_disagreements": [r["episode_id"] for r in disagreements if r["disagreement_kind"] == "semantic"],
        "infrastructure_disagreements": [r["episode_id"] for r in disagreements if r["disagreement_kind"] == "infrastructure"],
        "changed_by_adjudication": [r["episode_id"] for r in rows if r["original_verdict"] != r["adjudicated_verdict"]],
        "rows": rows,
    }
