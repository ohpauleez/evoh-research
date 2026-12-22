"""Diagnose CG-M reach on the pilot composites (Stage A'). Mechanical, content-free: prints counts and task ids only."""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
PRIVATE = Path.home() / "scratch" / "evoh-lid-eval-private"
sys.path.insert(0, str(REPO / "prototypes" / "evoh-b"))
from core import lid_label as L  # noqa: E402
from core import lid_probe_analysis as PA  # noqa: E402
from core.programs import parse_build_log  # noqa: E402

SAP = PRIVATE / "stage-a-prime"
ROOTS = [REPO / "work" / "evoh-a-pilot" / "tasks", REPO / "work" / "evoh-p-track" / "tasks",
         PRIVATE / "pool"]
LABELS = SAP / "labels" / "aprime-labels.jsonl"


def classify(test: str, truth: L.TaskTruth) -> str:
    """Why a failing test of the log maps to no constituent (content-free class names only)."""
    k = L.test_key(test)
    if k is None:
        return "unparseable_test_id"
    if truth.test_constituents(test):
        return "mapped"
    cls, _, meth = k.partition("#")
    map_keys = set(truth.tests)
    map_classes = {m.partition("#")[0] for m in map_keys}
    outer = {m.partition("#")[0].split("$")[0] for m in map_keys}
    loose = {(m.partition("#")[0].split("$")[-1].lower(), m.partition("#")[2].lower()) for m in map_keys}
    if (cls.split("$")[-1].lower(), meth.lower()) in loose:
        return "format_mismatch:nested_or_case"
    if any(m.partition("#")[2] == meth for m in map_keys):
        return "format_mismatch:method_in_map_other_class_form"
    if re.search(r"[\s\[\]()]", test.split("#")[-1] if "#" in test else test):
        return "format:display_or_parameterized_name"
    if cls in map_classes or cls.split("$")[0] in outer:
        return "outside_map:same_test_class_other_method"
    return "outside_map:other_test_class"


def main() -> None:
    rows = PA.load_probe_dirs([SAP / "a1-probe", SAP / "a2c-probe"])
    comp = [r for r in rows if r["split"] == "PROSPECTIVE" and r.get("panel") == "pilot" and str(r["kind"]).startswith("composite")
            and r["program"] == "triage_build_log"]
    labels = PA.load_labels([LABELS])
    truths: dict[str, L.TaskTruth] = {}
    table = collections.defaultdict(collections.Counter)
    log_classes = collections.defaultdict(collections.Counter)
    out_classes = collections.defaultdict(collections.Counter)
    per_task = collections.defaultdict(collections.Counter)
    reach_check = collections.Counter()
    for r in sorted(comp, key=lambda r: (r["input_source"], r["task_id"], r["locality"], r["input_index"], r["replicate"])):
        src = r["input_source"]
        t = r["task_id"]
        if t not in truths:
            b = L.find_bundle(t, ROOTS)
            truths[t] = L.load_task_truth(b)
        truth = truths[t].reorder(r["constituents"])
        k = len(truth.constituents)
        cell = table[src]
        cell["calls"] += 1
        cell[f"status:{r['status']}"] += 1
        if not r["completed"]:
            continue
        cell["completed_calls"] += 1
        cell["constituent_slots"] += k
        priv = json.loads(Path(r["private_record"]).read_text())
        inp = priv.get("input") or {}
        files = inp.get("files") or {}
        ref = next(iter(files.values()), "") if files else ""
        if (inp.get("args") or {}).get("log_text"):  # the call's own log (a task may hold several)
            log = inp["args"]["log_text"]
        else:
            log = Path(ref).read_text(errors="replace") if ref and len(ref) < 400 and Path(ref).is_file() else ""
        cell["calls_without_log"] += int(not log)
        recs = parse_build_log(log)
        tests_in_log = [x for x in recs if x.kind == "test"]
        cell["log_test_records"] += len(tests_in_log)
        cell["log_compile_records"] += sum(1 for x in recs if x.kind != "test")
        in_log = set()
        for x in tests_in_log:
            c = classify(x.test, truth)
            log_classes[src][c] += 1
            in_log |= set(truth.test_constituents(x.test))
        cell["constituents_failing_in_log"] += len(in_log)
        out = ((priv.get("result") or {}).get("output") or {})
        fails = [f for f in out.get("failures") or () if isinstance(f, dict)]
        tests_out = [f for f in fails if str(f.get("key", "")).startswith("test:") or f.get("kind") == "test"]
        cell["output_test_records"] += len(tests_out)
        cell["output_compile_records"] += len(fails) - len(tests_out)
        cell["omitted_failures_field"] += int(out.get("omitted_failures") or 0)
        in_out, asked = set(), set()
        for f in tests_out:
            test = f.get("test") or f.get("key")
            js = set(truth.test_constituents(test))
            out_classes[src][classify(str(test), truth)] += 1
            in_out |= js
            if isinstance(f.get("lm_fault_site"), dict):
                asked |= js
                cell["output_records_asked"] += 1
        cell["constituents_with_output_record"] += len(in_out)
        cell["constituents_asked"] += len(asked)
        per_task[(src, t)]["calls"] += 1
        per_task[(src, t)]["slots"] += k
        per_task[(src, t)]["in_log"] += len(in_log)
        per_task[(src, t)]["asked"] += len(asked)
        # the checkpoint's reach, recomputed from the labels of this very row
        lab = labels.decompositions.get(("probe", r["key"], 0))
        if lab is not None:
            s = PA.decomposition_summary(lab)
            if s.get("reached") is not None:
                reach_check[(src, "slots")] += len(s["reached"])
                reach_check[(src, "reached")] += sum(s["reached"])
    print("== per input source ==")
    for src, c in table.items():
        print(src, json.dumps(dict(sorted(c.items()))))
    print("== failing tests IN THE INPUT LOG, by mapping class ==")
    for src, c in log_classes.items():
        print(src, json.dumps(dict(sorted(c.items()))))
    print("== test records IN THE PROGRAM OUTPUT, by mapping class ==")
    for src, c in out_classes.items():
        print(src, json.dumps(dict(sorted(c.items()))))
    print("== reach from the labels (per call x constituent) ==")
    print(json.dumps({f"{a}|{b}": v for (a, b), v in sorted(reach_check.items())}))
    print("== per composite (task id, calls, constituent slots, slots failing in log, slots asked) ==")
    for (src, t), c in sorted(per_task.items()):
        print(src, t, c["calls"], c["slots"], c["in_log"], c["asked"])


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never echo content: the exception's type and the line only
        import traceback
        tb = traceback.extract_tb(e.__traceback__)[-1]
        print("ERROR", type(e).__name__, "at line", tb.lineno)
        sys.exit(1)
