"""`evoh lid-eval`: LID v2 measurements and the final-evaluation analysis (P4/P6, Q4; zero provider spend).

Registered by the coordinator in `core/cli.py` with `add_lid_eval_commands(sub)`. Every subcommand reads recorded
artifacts only (evaluation output directories are read by path); nothing calls a model.

- `measure`: LID v2 measures and per-dispatched-sub-call rows for evaluation directories (`runs.jsonl`).
- `calibrate`: on DEV (and pilot) rows, fit the prefix cap k, LID-1, the primary representation and the Condition-1
  margin; writes the frozen thresholds file with its digest.
- `recorded-lid1`: the same on the recorded P-track DEV runs (development evidence; optional provisional thresholds).
- `label`: analysis-time semantic labels of probe-mode and natural-use sub-calls (`core/lid_label.py`): PRIVATE; reads
  bundles' hidden material and private records mechanically, writes content-free labels, prints counts only;
  confirmatory, HOLDOUT and DEV-composite material only with `--confirmatory` after the freeze.
- `checkpoint`: the Stage A' checkpoint (five go criteria, LID-2 power from probe counts, LID coverage; no contrasts).
- `analyze`: every pre-registered estimator, the LID-1 gate then Holm, the LID verdict -> results.json and report.md.
  Confirmatory mode has no override: it needs the frozen hash, the declared inputs and labels made by the frozen code.
  `--slice` (staged Stage B) decides only the tests whose inputs are complete, at fixed worst-case levels;
  `--prior-slice` carries earlier slices' decisions forward.
- `power`: the power simulation -> protocol/power.json.
- `spec`, `hash`, `freeze`: the analysis spec file, the analysis-code hash, and the (write-once) freeze record.
- `rerender-lid-md`: re-render `work/evoh-b/lid/lid.md` from the recorded validation (numbers unchanged).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _paths(values: Any) -> list[Path]:
    return [Path(v) for v in (values or ())]


def _cmd(args: argparse.Namespace) -> int:
    from . import lid_eval as LE
    from . import lid_eval_analysis as A

    action = args.lid_eval_action
    if action == "measure":
        runs = LE.load_eval_dirs([*_paths(args.eval), *_paths(args.reference)])
        prefix_k = args.prefix_k or (LE.load_thresholds(LE.THRESHOLDS_PATH)["prefix_k"] if LE.THRESHOLDS_PATH.is_file() else LE.DEFAULT_PREFIX_K)
        measures = LE.measure_runs(runs, prefix_k=prefix_k, equalize_arms=A.DEFAULT_SPEC["lid_arms"])
        calls = LE.subcall_rows(runs)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "measures.jsonl").write_text("".join(json.dumps(m, sort_keys=True, default=str) + "\n" for m in measures), encoding="utf-8")
        (out / "subcalls.jsonl").write_text("".join(json.dumps(c, sort_keys=True, default=str) + "\n" for c in calls), encoding="utf-8")
        print(json.dumps({"runs": len(runs), "measured": sum(1 for m in measures if m["trajectory_available"]),
                          "prefix_k": prefix_k, "subcalls_dispatched": len(calls), "out": str(out)}, indent=1))
    elif action == "calibrate":
        runs, _dropped = A.select_runs(LE.load_eval_dirs([*_paths(args.eval), *_paths(args.reference)]), confirmatory=False)
        prefix, _measures, cal = LE.fit_lid_inputs(runs, iters=args.iters, perms=args.perms, equalize_arms=A.DEFAULT_SPEC["lid_arms"])
        payload = LE.write_thresholds(Path(args.out), cal, sources=[str(p) for p in [*_paths(args.eval), *_paths(args.reference)]],
                                      provisional=args.provisional, prefix=prefix, note=args.note or "")
        print(json.dumps({"digest": payload["digest"], "prefix_k": payload["prefix_k"],
                          "primary_representation": payload["primary_representation"],
                          "lid1_auc_at_least_min": payload["lid1_auc_at_least_min"],
                          "condition1_margin": payload["condition1_margin"],
                          "auc": {k: v.get("auc") for k, v in payload["thresholds"].items()}}, indent=1))
    elif action == "recorded-lid1":
        res = LE.recorded_lid1(Path(args.out) if args.out else None, iters=args.iters, perms=args.perms,
                               thresholds_path=Path(args.thresholds) if args.thresholds else None)
        cal = res["calibration"]
        print(json.dumps({"n_runs": res["n_runs"], "n_tasks": res["n_tasks"], "prefix_k": res["prefix"]["k"],
                          "primary": cal["primary_representation"], "auc_at_least_min": cal["lid1_auc_at_least_min"],
                          "auc": {k: (v.get("auc"), v.get("ci95")) for k, v in cal["representations"].items()},
                          "condition1_margin": cal["condition1_margin"]}, indent=1))
    elif action == "label":
        from . import lid_label as LL

        res = LL.label(probe_dirs=_paths(args.probe), eval_dirs=_paths(args.eval), task_roots=_paths(args.task_root),
                       out=Path(args.out), confirmatory=args.confirmatory,
                       freeze_path=Path(args.freeze) if args.freeze else None,
                       spec_path=Path(args.spec) if args.spec else None,
                       thresholds_path=Path(args.thresholds) if args.thresholds else None)
        print(json.dumps(res, indent=1, sort_keys=True))
    elif action == "checkpoint":
        design = json.loads(args.design) if args.design else None
        res = A.checkpoint(_paths(args.eval), Path(args.out), spec_path=Path(args.spec) if args.spec else None,
                           stream_dirs=_paths(args.stream), probe_dirs=_paths(args.probe), label_files=_paths(args.labels),
                           epoch=args.epoch, design=design, sims=args.sims, development_evidence=args.development_evidence)
        print(json.dumps({"go": res["go"], "criteria": {k: v["holds"] for k, v in res["criteria"].items()}, "out": str(args.out)}, indent=1))
    elif action == "analyze":
        res = A.analyze(_paths(args.eval), _paths(args.reference), Path(args.out), confirmatory=args.confirmatory,
                        spec_path=Path(args.spec) if args.spec else None,
                        thresholds_path=Path(args.thresholds) if args.thresholds else None,
                        stream_dirs=_paths(args.stream), pool_manifest=_paths(args.pool_manifest),
                        exposure_log=Path(args.exposure_log) if args.exposure_log else None, bayes=not args.no_bayes,
                        freeze_path=Path(args.freeze) if args.freeze else None, probe_dirs=_paths(args.probe),
                        label_files=_paths(args.labels), slice_mode=args.slice, slice_name=args.slice_name,
                        prior_slices=_paths(args.prior_slice))
        print(json.dumps({"mode": res["mode"], "verdict": res["lid_verdict"]["verdict"],
                          "primary": {k: {"p": v.get("p"), "p_holm": v.get("p_holm"), "holds": v.get("holds"), "tested": v.get("tested"),
                                          **({"level": v.get("level"), "status": v.get("slice_status")} if res.get("slice") else {})}
                                      for k, v in res["gatekeeping"]["decisions"].items()},
                          **({"secondary": {k: {"p": v.get("p"), "reject": v.get("reject"), "level": v.get("level"),
                                                "status": v.get("slice_status")} for k, v in res["holm_secondary"].items()},
                              "complete_inputs": res["slice"]["complete_inputs"]} if res.get("slice") else {}),
                          "out": str(args.out)}, indent=1))
    elif action == "power":
        res = A.write_power(Path(args.out), sims=args.sims, seed=args.seed)
        print(json.dumps(res["summary"], indent=1))
    elif action == "spec":
        print(str(A.write_spec(Path(args.out))))
    elif action == "hash":
        print(A.analysis_code_sha256(spec_path=Path(args.spec) if args.spec else A.SPEC_PATH,
                                     thresholds_path=Path(args.thresholds) if args.thresholds else LE.THRESHOLDS_PATH))
    elif action == "freeze":
        payload = A.write_freeze(Path(args.out), note=args.note or "", dry_run=args.dry_run)
        print(json.dumps({k: payload[k] for k in ("analysis_code_sha256", "would_write", "checks")}, indent=1)
              if args.dry_run else payload["analysis_code_sha256"])
    elif action == "rerender-lid-md":
        LE.rerender_lid_md()
        print(str(LE.LID_DIR / "lid.md"))
    return 0


def add_lid_eval_commands(sub: argparse._SubParsersAction) -> None:
    from . import lid_eval as LE
    from . import lid_eval_analysis as A

    p = sub.add_parser("lid-eval", help="LID v2 measurements and the final-evaluation analysis (zero provider spend)")
    s = p.add_subparsers(dest="lid_eval_action", required=True)

    def dirs(q: argparse.ArgumentParser) -> None:
        q.add_argument("--eval", action="append", default=[], help="evaluation output directory with runs.jsonl (repeatable)")
        q.add_argument("--reference", action="append", default=[], help="DEV reference evaluation directory (repeatable)")

    m = s.add_parser("measure", help="LID v2 measures (a1, a2, a3, length controls, b) per run")
    dirs(m)
    m.add_argument("--out", required=True)
    m.add_argument("--prefix-k", type=int, default=None, help="prefix cap (default: the thresholds file's)")
    c = s.add_parser("calibrate", help="fit prefix k, LID-1, primary representation, C1 margin; write the thresholds file")
    dirs(c)
    c.add_argument("--out", default=str(LE.THRESHOLDS_PATH))
    c.add_argument("--provisional", action="store_true")
    c.add_argument("--note", default="")
    c.add_argument("--iters", type=int, default=1000)
    c.add_argument("--perms", type=int, default=2000)
    r = s.add_parser("recorded-lid1", help="LID-1 on the recorded P-track DEV runs (development evidence)")
    r.add_argument("--out", default=None)
    r.add_argument("--thresholds", default=None, help="also write PROVISIONAL inputs here")
    r.add_argument("--iters", type=int, default=1000)
    r.add_argument("--perms", type=int, default=2000)
    lb = s.add_parser("label", help="PRIVATE: content-free semantic labels of probe and natural-use sub-calls")
    lb.add_argument("--probe", action="append", default=[], help="probe output directory with probe_runs.jsonl (repeatable)")
    lb.add_argument("--eval", action="append", default=[], help="evaluation output directory with runs.jsonl (repeatable)")
    lb.add_argument("--task-root", action="append", default=[], help="directory holding the task bundles (repeatable)")
    lb.add_argument("--out", required=True, help="labels JSONL (content-free)")
    lb.add_argument("--confirmatory", action="store_true", help="label confirmatory rows (needs the freeze record)")
    lb.add_argument("--freeze", default=None)
    lb.add_argument("--spec", default=None)
    lb.add_argument("--thresholds", default=None)
    k = s.add_parser("checkpoint", help="the Stage A' checkpoint: go criteria, LID-2 power from probe counts, coverage (no contrasts)")
    k.add_argument("--eval", action="append", default=[], help="Stage A' evaluation output directory (repeatable)")
    k.add_argument("--probe", action="append", default=[], help="Stage A' probe output directory (repeatable)")
    k.add_argument("--labels", action="append", default=[], help="labels JSONL from `evoh lid-eval label` (repeatable)")
    k.add_argument("--epoch", default=None, help="criterion 2: only DEV runs of this infrastructure epoch")
    k.add_argument("--stream", action="append", default=[], help="stream directory (per-task costs)")
    k.add_argument("--out", required=True)
    k.add_argument("--spec", default=None)
    k.add_argument("--design", default=None, help='JSON overrides of the power design, e.g. {"dev_reference_tasks": 40}')
    k.add_argument("--sims", type=int, default=200)
    k.add_argument("--development-evidence", action="store_true",
                   help="also write the pilot analysis to <out>/development_evidence (labelled; not part of the decision)")
    a = s.add_parser("analyze", help="all pre-registered estimators -> results.json, report.md")
    dirs(a)
    a.add_argument("--out", required=True)
    a.add_argument("--confirmatory", action="store_true", help="confirmatory panel (needs the frozen code hash and declared inputs)")
    a.add_argument("--spec", default=None)
    a.add_argument("--thresholds", default=None)
    a.add_argument("--stream", action="append", default=[], help="stream directory with staged lesson_inclusion decisions")
    a.add_argument("--pool-manifest", action="append", default=[],
                   help="pool manifest (repeatable; confirmatory mode reads every manifest analysis_spec.json declares and "
                        "refuses an undeclared one)")
    a.add_argument("--exposure-log", default=None, help="exposure rows (DEV composites run before the freeze are excluded)")
    a.add_argument("--no-bayes", action="store_true")
    a.add_argument("--probe", action="append", default=[], help="probe output directory with probe_runs.jsonl (repeatable)")
    a.add_argument("--labels", action="append", default=[], help="labels JSONL from `evoh lid-eval label` (repeatable)")
    a.add_argument("--freeze", default=None, help="freeze record (default: protocol/freeze.json)")
    a.add_argument("--slice", action="store_true",
                   help="staged Stage B: decide only the tests whose inputs are complete (from the runners' records) at "
                        "their fixed worst-case levels; the others are reported as not yet run")
    a.add_argument("--slice-name", default=None, help="label of the slice (e.g. stageb-slice-1)")
    a.add_argument("--prior-slice", action="append", default=[],
                   help="results.json of an earlier slice analysis (repeatable): its decided tests are carried forward")
    w = s.add_parser("power", help="power simulation -> protocol/power.json")
    w.add_argument("--out", default=str(A.POWER_PATH))
    w.add_argument("--sims", type=int, default=300)
    w.add_argument("--seed", type=int, default=LE.DEFAULT_SEED)
    sp = s.add_parser("spec", help="write the default analysis spec")
    sp.add_argument("--out", default=str(A.SPEC_PATH))
    h = s.add_parser("hash", help="print analysis_code_sha256()")
    h.add_argument("--spec", default=None)
    h.add_argument("--thresholds", default=None)
    f = s.add_parser("freeze", help="record the analysis-code hash once (before the confirmatory panel opens)")
    f.add_argument("--out", default=str(A.FREEZE_PATH))
    f.add_argument("--note", default="")
    f.add_argument("--dry-run", action="store_true", help="print the hash and the freeze checks; write nothing")
    s.add_parser("rerender-lid-md", help="re-render work/evoh-b/lid/lid.md (recorded numbers unchanged)")
    p.set_defaults(func=_cmd)
