"""Frontier task labels and assessor agreement (JVM1, CON1, JML1; evoh-b Tier E, Phase 1 gate).

The Phase 1 gate compares the `FrontierScriptAssessor` with the frontier graders on the 13 graded
candidates of a recorded frontier calibration (`<frontier_root>/data/runs`). The reference labels are the
ADJUDICATED ones:

- JVM1 and JML1: the recorded `grading/result.json` verdicts (v1 graders);
- CON1: the qualified v2 regrade (`<audit_root>/data/regrades.json` of the concurrency grader audit), which replaces
  the five false v1 rejections (v1 required a deferred refund that the written contract does not).

`build_frontier_bundles` writes self-contained frontier task bundles (public workspace, grader, reference and a
`task.json` of schema `evoh-b.frontier_bundle/v1`) under a task root a stream can use. Every location is explicit.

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

from .records import EvidenceClass, SplitKind
from .task_spec import (
    _FRONTIER_TARGET_FILES,
    FRONTIER_GROUP_IDS,
    FrontierScriptAssessor,
    HiddenAssessmentSpec,
    PublicAssessmentSpec,
    TaskSpec,
    build_frontier_task_specs,
)

FRONTIER_BUNDLE_SCHEMA = "evoh-b.frontier_bundle/v1"


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def adjudicated_frontier_labels(frontier_root: Path, audit_root: Path) -> list[dict[str, Any]]:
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
    specs: Sequence[TaskSpec],
    assessor: FrontierScriptAssessor | None = None,
    labels: Sequence[Mapping[str, Any]] | None = None,
    audit_root: Path | None = None,
) -> dict[str, Any]:
    """Run the assessor on copies of every graded candidate and compare with the adjudicated label.

    Without `labels`, they come from `adjudicated_frontier_labels` over the specs' frontier root and `audit_root`
    (default: the audit directory holding the CON1 spec's v2 grader, `<audit_root>/graders/CON1-v2`)."""
    specs_by_name = {sp.metadata["frontier_task"]: sp for sp in specs}
    assessor = assessor or FrontierScriptAssessor()
    if labels is None:
        any_spec = next(iter(specs_by_name.values()))
        root = Path(str(any_spec.metadata.get("frontier_root") or Path(any_spec.public.workspace_dir).parents[1]))
        con1 = specs_by_name.get("CON1")
        if audit_root is None and con1 is not None and str(con1.metadata.get("grader_version")) == "CON1-v2" \
                and con1.hidden is not None and con1.hidden.grader_dir is not None:
            audit_root = Path(con1.hidden.grader_dir).parents[1]
        if audit_root is None:
            raise ValueError("frontier agreement needs `labels` or the CON1 audit root (`audit_root`)")
        labels = adjudicated_frontier_labels(root, Path(audit_root))
    labels = list(labels)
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


# ── Frontier task bundles (a task root a stream can use) ───────────────────────────────────────


def build_frontier_bundles(frontier_root: Path, out_root: Path, *, con1_grader_dir: Path | None = None) -> dict[str, Any]:
    """Self-contained bundles `<out_root>/frontier-<name>/` from a recorded frontier calibration directory:
    `public/` (the recorded public task), `grader/` and `reference/` (hidden), and `task.json`
    (`evoh-b.frontier_bundle/v1`). CON1 uses the v2 grader when `con1_grader_dir` is given. Returns a summary."""
    out_root = Path(out_root)
    rows = []
    for spec in build_frontier_task_specs(Path(frontier_root), con1_grader_dir=con1_grader_dir):
        name = str(spec.metadata["frontier_task"])
        bdir = out_root / spec.task_id
        if bdir.exists():
            shutil.rmtree(bdir)
        shutil.copytree(spec.public.workspace_dir, bdir / "public", ignore=shutil.ignore_patterns("out", "target", "__pycache__"))
        assert spec.hidden is not None
        if spec.hidden.grader_dir is not None:
            shutil.copytree(spec.hidden.grader_dir, bdir / "grader")
        if spec.hidden.reference_dir is not None:
            shutil.copytree(spec.hidden.reference_dir, bdir / "reference")
        meta = {
            "schema": FRONTIER_BUNDLE_SCHEMA, "task_id": spec.task_id, "group_id": spec.group_id, "split": SplitKind.DEV.value,
            "band": spec.band, "frontier_task": name, "target_file": spec.metadata["target_file"],
            "grader_version": spec.metadata["grader_version"], "public_dir": "public", "grader_dir": "grader",
            "reference_dir": "reference" if spec.hidden.reference_dir is not None else None,
            "editable": list(spec.public.editable_paths),
            "grader_sha256": _sha256(bdir / "grader" / "Check.java") if (bdir / "grader" / "Check.java").is_file() else None,
        }
        (bdir / "task.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
        rows.append({"task_id": spec.task_id, "frontier_task": name, "grader_version": meta["grader_version"]})
    return {"schema": FRONTIER_BUNDLE_SCHEMA, "tasks": rows}


def load_frontier_bundle(bundle_dir: Path, *, meta: Mapping[str, Any] | None = None) -> TaskSpec:
    """One frontier bundle written by `build_frontier_bundles` as a `TaskSpec` (public: `public/`; hidden: the grader
    and reference copies)."""
    bdir = Path(bundle_dir)
    meta = dict(meta) if meta is not None else json.loads((bdir / "task.json").read_text(encoding="utf-8"))
    if meta.get("schema") != FRONTIER_BUNDLE_SCHEMA:
        raise ValueError(f"{bdir} is not a frontier bundle ({FRONTIER_BUNDLE_SCHEMA})")
    name = str(meta["frontier_task"])
    if name not in _FRONTIER_TARGET_FILES:
        raise ValueError(f"{bdir}: unknown frontier task {name!r}")
    pub = bdir / str(meta.get("public_dir") or "public")
    gdir = bdir / str(meta.get("grader_dir") or "grader")
    rdir = bdir / str(meta["reference_dir"]) if meta.get("reference_dir") else None
    brief = (pub / "task.md").read_text(encoding="utf-8") if (pub / "task.md").is_file() else ""
    applicable = ("public_check", "openjml_esc", "openjml_feasibility") if name == "JML1" else ("public_check",)
    return TaskSpec(
        task_id=str(meta["task_id"]),
        group_id=str(meta.get("group_id") or FRONTIER_GROUP_IDS[name]),
        repository="capability-frontier",
        task_type="frontier_script",
        split=SplitKind(str(meta.get("split") or SplitKind.DEV.value)),
        band=str(meta.get("band") or "hard"),
        public=PublicAssessmentSpec(brief_text=brief, workspace_dir=pub, public_check_cmd=("/bin/bash", "run.sh"),
                                    editable_paths=tuple(meta.get("editable") or (meta["target_file"], "agent-tests/")),
                                    applicable_features=applicable),
        hidden=HiddenAssessmentSpec(grader_dir=gdir if gdir.is_dir() else None,
                                    reference_dir=rdir if rdir is not None and rdir.is_dir() else None,
                                    evidence_class=EvidenceClass.D,
                                    private_files=tuple(p for p in sorted(gdir.glob("*")) if p.is_file())),
        metadata={"frontier_task": name, "target_file": str(meta["target_file"]), "forced_dev": True,
                  "grader_version": str(meta["grader_version"]), "bundle_dir": str(bdir)},
    )
