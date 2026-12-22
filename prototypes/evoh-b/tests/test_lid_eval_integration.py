"""Q4 integration on REAL program output (slow; DEV bundles only; zero spend): Q3's probe runner (`core/lid_probe.py`)
runs the real seed `triage_build_log` and `locate_entry_points` through the real sandboxed `ProgramRuntime` on three
DEV single-fault start states with their hidden reference tests applied (the validation excerpt as the measurement-only
log; a fake sub-model whose answers vary), writing real private records; then the labeller (`core/lid_label.py`) and
the probe estimators run end to end. Every semantic label is checked against an independent truth (Q1's study
convention: `programs.site_identity` of the declarations the reference fix touches), and the rule baselines against
the program's own recorded answers. No held-out bundle is opened."""
from __future__ import annotations

import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any

import pytest

from core import frozen_eval as FE
from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_label as L
from core import lid_probe as LP
from core import lid_probe_analysis as PA
from core.ledger import BudgetLedger
from core.pilot import SpendGuard
from core.programs import java_method_declarations, site_identity
from tests.test_frozen_eval import _cfg, _manifest, _pool
from tests.test_lid_probe import SUB, UNITS, FakeClient

TASKS = FE.REPO_ROOT / "work" / "evoh-p-track" / "tasks"
# DEV single faults (the A4 reference list): the rule's first candidate is a fix site for one record and not the
# other (one an anonymous-class frame); the site is listed but never first; no listed site at all.
DEV = ("gson-fault-056ea4f429", "gson-fault-0db7779ff9", "gson-fault-10475e739b")

pytestmark = [
    pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: real sandboxed programs (EVOH_SKIP_SLOW=1)"),
    pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap missing"),
    pytest.mark.skipif(not all((TASKS / t / "hidden" / "reference_fix.patch").is_file() for t in DEV),
                       reason="the recorded DEV fault bundles are missing"),
]


class VaryingClient(FakeClient):
    """The fake sub-model: a fault-site answer chosen by the prompt's digest (the first or second option, NONE, or an
    unlisted name), a fixed category, and YES/NO for same-change questions."""

    def generate_exact(self, **kw: Any) -> Any:
        text = "\n".join(m["text"] for m in kw["messages"])
        h = int(hashlib.sha256(text.encode()).hexdigest(), 16)
        if "SAME_CHANGE" in text:
            self.reply = "SAME_CHANGE: " + ("YES" if h % 2 else "NO")
        else:
            self.reply = "CATEGORY: ASSERTION_FAILURE\nFAULT_SITE: " + ("1", "2", "NONE", "Nowhere.at")[h % 4]
        return super().generate_exact(**kw)


def _q1_truth(bundle: Path) -> set[str]:
    """Q1's study convention, independent of the labeller: `<file>#<owner>.<method>` of every declaration
    (`programs.java_method_declarations`) holding a removed line, or both sides of an inserted one, of the fix."""
    files: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    rel, old = None, 0
    for ln in (bundle / "hidden" / "reference_fix.patch").read_text(errors="replace").splitlines():
        if ln.startswith("--- "):
            continue
        if ln.startswith("+++ "):
            p = ln[4:].strip()
            rel = p[2:] if p.startswith("b/") else p
            continue
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", ln)
        if m:
            old = int(m.group(1))
            continue
        if rel is None or not ln or ln.startswith("\\"):
            continue
        if ln[0] == " ":
            old += 1
        elif ln[0] == "-":
            files[rel].append(("-", old))
            old += 1
        elif ln[0] == "+":
            files[rel].append(("+", old))
    out = set()
    for rel, tl in files.items():
        src = bundle / "workspace" / rel
        if not src.is_file() or "/src/test/" in rel:
            continue
        for d in java_method_declarations(src.read_text(errors="replace")):
            if any((k == "-" and d.start_line <= n <= d.end_line) or (k == "+" and d.start_line <= n - 1 and n <= d.end_line)
                   for k, n in tl):
                out.add(f"{rel}#{d.owner}.{d.name}")
    return out


def _idents_at(bundle: Path, ref: str) -> set[str]:
    """`<file>#<owner>.<method>` of the declarations named `name` holding the line of a `name@path:line` pointer (a
    target `Class.method@path:line` names its method after the last dot)."""
    name, _, ptr = str(ref).partition("@")
    name = name.rpartition(".")[2]
    rel, _, line = ptr.rpartition(":")
    decls = java_method_declarations((bundle / "workspace" / rel).read_text(errors="replace"))
    return {f"{rel}#{d.owner}.{d.name}" for d in decls if d.name == name and d.start_line <= int(line) <= d.end_line}


def _expected_site(answer: Any, options: list[dict[str, Any]], truth: set[str]) -> bool | None:
    if answer is None:
        return None
    a = str(answer)
    if a.upper() == "NONE":
        return not any(site_identity(o["site"], o["pointer"]) in truth for o in options)
    if a.startswith("unlisted:") or a == "unparsed":
        return False
    ptr = next((o["pointer"] for o in options if o["site"] == a), None)
    return ptr is not None and site_identity(a, ptr) in truth


def test_real_seed_programs_to_labels_and_probe_estimators(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FE, "DEFAULT_EXPOSURE_LOG", tmp_path / "default-exposure-log-unused.jsonl")
    monkeypatch.setattr(FE, "DEFAULT_FREEZE_PATH", tmp_path / "default-freeze-absent.json")
    tasks = tmp_path / "tasks"
    for t in DEV:
        shutil.copytree(TASKS / t, tasks / t, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline", "target"))
    manifest = _manifest(tmp_path / "manifest.json", [(t, "DEV", f"g-{t}") for t in DEV])
    pool = _pool(tmp_path / "pool.json", [])
    doc = {"schema": LP.PROBE_SPEC_SCHEMA, "eval_id": "probe-q4-integration", "purpose": "reference", "seed": 7,
           "replicates": 2, "programs": [LP.TRIAGE, LP.LOCATE], "manifests": [str(manifest)], "pool_manifests": [str(pool)],
           "caps": {"locate_fix_targets": 1, "locate_rule_top": 1},
           "tasks": [{"task_id": t, "bundle": str(tasks / t), "split": "DEV"} for t in DEV]}
    spec_path = tmp_path / "probe-spec.json"
    spec_path.write_text(json.dumps(doc))
    _doc, spec = LP.load_probe_spec(spec_path)
    out = tmp_path / "probe"
    cfg = _cfg(tmp_path / "exposures.jsonl")
    plan = LP.plan_probe(spec, out, config=cfg, views_root=out / "state_views", mock=False, sub_model=SUB,
                         freeze_path=tmp_path / "freeze-absent.json")

    def hidden(ctx: LP.TaskCtx) -> LP.LogSet:  # the validation excerpt: the start state against the hidden tests
        p = ctx.private_dir / "hidden.log"
        p.write_text(json.loads((tasks / ctx.task.task_id / "task_meta.json").read_text())["parent_failure_excerpt"])
        return LP.LogSet("ok", (p,), origin="hidden_run")

    ledger = BudgetLedger(UNITS)
    client = VaryingClient(ledger)
    deps = LP.ProbeDeps(ledger=ledger, guard=SpendGuard(ledger, cap_usd=10.0, margin_usd=0.0), client_factory=lambda: client,
                        hidden_runner=hidden, mode="test", infra_epoch="epoch:test", config_digest=cfg.digest())
    res = LP.ProbeEvaluation(plan, deps).run()
    rows = PA.load_probe_dirs([out])
    assert res.status == "complete" and rows and {r["status"] for r in rows} <= {"completed", "abstained", "skipped"}, \
        [(r["unit_key"], r["status"], r.get("status_detail")) for r in rows]

    # 1. the labeller on the real private records: every check lines up, every semantic check is labelled
    labels_path = tmp_path / "labels.jsonl"
    summary = L.label(probe_dirs=[out], task_roots=[tasks], out=labels_path)
    n_skipped = sum(1 for r in rows if not r["completed"])  # slots without an input of that kind: counted, never labelled
    assert summary["skipped"] == ({"not_completed": n_skipped} if n_skipped else {}), summary
    assert summary["unresolved_hunks"] == 0 and summary["tasks_without_reference_fix"] == 0, summary
    text = labels_path.read_text()
    for t in DEV:  # content-free: no method, test or class name of the tasks reaches the labels
        bundle_meta = json.loads((tasks / t / "task_meta.json").read_text())
        target = bundle_meta["validation_summary"]["target"]
        assert target["method"] not in text and target["class_name"].rsplit(".", 1)[-1] not in text
    labels = PA.load_labels([labels_path])

    # 2. every semantic label equals the independent truth on the program's own recorded options and answers
    truth = {t: _q1_truth(tasks / t) for t in DEV}
    seen = collections.Counter()
    by_row = {r["key"]: r for r in rows}
    for (src, rec, ci, cid), lab in labels.checks.items():
        row = by_row[rec]
        private = json.loads(Path(row["private_record"]).read_text())
        checks = private["result"]["subcall_checks"]
        check = dict(zip(LE.check_ids(checks), checks))[cid]
        t = row["task_id"]
        if lab["semantic_kind"] == "fault_site":
            opts = list(check["options"])
            assert lab["correct"] == _expected_site(check["model_answer"], opts, truth[t]), (t, check["model_answer"])
            assert lab["rule_correct"] == _expected_site(check["rule_answer"], opts, truth[t])
            assert lab["rule_frame_correct"] == _expected_site(check["rule_answer_frame"], opts, truth[t])
            seen["fault_site"] += 1
            seen[f"fault_site:{lab['correct']}"] += 1
            seen[f"rule:{lab['rule_correct']}"] += 1
        elif lab["semantic_kind"] == "same_change":
            ident = _idents_at(tasks / t, check["item"])
            target = _idents_at(tasks / t, check["target"])
            answer = {"yes": True, "no": False}.get(str(check["model_answer"]).lower())
            assert ident and target, (t, check["item"], check["target"])
            if not target & truth[t]:  # a rule_top target that needs no change: no true answer (M3)
                assert lab["correct"] is None and lab["reason"] == "target_not_fault_site", (t, check["target"])
                seen["same_change_target_not_fault_site"] += 1
                continue
            assert lab["correct"] == (answer is not None and answer == bool(ident & truth[t])), (t, check["item"])
            assert lab["truth_yes"] == bool(ident & truth[t])
            seen["same_change"] += 1
            seen[f"same_change_yes_truth:{bool(ident & truth[t])}"] += 1
    assert seen["fault_site"] >= 8 and seen["fault_site:True"] and seen["fault_site:False"], seen
    assert seen["rule:True"] and seen["rule:False"] and seen["same_change"] >= 2, seen

    # 3. probe estimators on the joined rows (sub-calls, families, decompositions, the checkpoint's parameters)
    sub = PA.probe_subcall_rows(rows, labels)
    labelled = [x for x in sub if x.get("correct_semantic") is not None]
    assert {x["truth_class"] for x in labelled} <= {"attainable", "unattainable", "unknown", "yes", "no"}
    assert {x["locate_input_source"] for x in labelled if x["program"] == LP.LOCATE} <= {"fix_target", "rule_top"}
    assert {x["family"] for x in sub} >= {"mixed", "semantic"} or {x["family"] for x in sub} >= {"mixed"}
    assert A.value_accuracy(sub, A._family_value("semantic"))[1] == sum(
        1 for x in sub if LE.family_correct(x, "semantic") is not None) > 0
    dec = PA.decomposition_rows(rows, labels)
    assert {d["task_id"] for d in dec} == set(DEV) and all(d["n_constituents"] == 1 for d in dec)
    design = A.probe_design(rows, labels, A.load_spec(None))
    for fam in ("micro", "semantic"):
        assert design[fam]["dev_tasks"] == 3 and design[fam]["subcalls_per_task_replicate"] > 0
        assert design[fam]["heldout_standin"]["tasks"] == 0
    # 4. the same rows relabelled as a pilot panel (plumbing only: real DEV tasks, no claim): LID-2 and LID-5 run
    pilot = [PA.normalize_probe(dict(r, split="PROSPECTIVE", panel="pilot", purpose="pilot")) if r["task_id"] == DEV[2] else r
             for r in rows]
    relabelled = PA.Labels(checks={(s, PA.probe_key(next(p for p in pilot if p["key"].endswith(rec.split("|", 2)[2]) and
                                                         p["task_id"] == by_row[rec]["task_id"])), c, i): v
                                   for (s, rec, c, i), v in labels.checks.items()},
                           decompositions={}, meta=labels.meta)
    info = A.task_info(pilot)
    data = A.Data(spec=A.load_spec(None), rep="prefix_abstract", panel="pilot", runs=[], measures={}, calls=[], info=info,
                  cluster=A.task_clusters(info), probe_runs=pilot, probe=PA.probe_subcall_rows(PA.common_replicates(pilot, 2), relabelled))
    lid2 = A.est_lid2(data)
    assert set(lid2["families"]) == {"micro", "semantic"}
    assert all(f.get("dev_tasks") == 2 or not f["available"] for f in lid2["families"].values())
    assert A.est_lid5(data)["kind_interaction"] is not None
