"""`evoh lid-eval`: LID v2 measurements and the final-evaluation analysis (P4/P6; zero provider spend).

Registered by the coordinator in `core/cli.py` with `add_lid_eval_commands(sub)`. Every subcommand reads recorded
artifacts only (evaluation output directories are read by path); nothing calls a model.

- `measure`: LID v2 measures and per-dispatched-sub-call rows for evaluation directories (`runs.jsonl`).
- `calibrate`: on DEV (and pilot) rows, fit the prefix cap k, LID-1, the primary representation and the Condition-1
  margin; writes the frozen thresholds file with its digest.
- `recorded-lid1`: the same on the recorded P-track DEV runs (development evidence; optional provisional thresholds).
- `checkpoint`: the $100 checkpoint section (five go criteria, costs, ICC, call rates, recomputed power; no contrasts).
- `analyze`: every pre-registered estimator, gatekeeping, the LID verdict -> results.json and report.md. Confirmatory
  mode has no override: it needs the frozen hash and the declared inputs.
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
    elif action == "checkpoint":
        design = json.loads(args.design) if args.design else None
        res = A.checkpoint(_paths(args.eval), Path(args.out), spec_path=Path(args.spec) if args.spec else None,
                           stream_dirs=_paths(args.stream), design=design, sims=args.sims,
                           development_evidence=args.development_evidence)
        print(json.dumps({"go": res["go"], "criteria": {k: v["holds"] for k, v in res["criteria"].items()}, "out": str(args.out)}, indent=1))
    elif action == "analyze":
        res = A.analyze(_paths(args.eval), _paths(args.reference), Path(args.out), confirmatory=args.confirmatory,
                        spec_path=Path(args.spec) if args.spec else None,
                        thresholds_path=Path(args.thresholds) if args.thresholds else None,
                        stream_dirs=_paths(args.stream), pool_manifest=Path(args.pool_manifest) if args.pool_manifest else None,
                        exposure_log=Path(args.exposure_log) if args.exposure_log else None, bayes=not args.no_bayes)
        print(json.dumps({"mode": res["mode"], "verdict": res["lid_verdict"]["verdict"],
                          "primary": {k: {"p": v.get("p"), "p_holm": v.get("p_holm"), "holds": v.get("holds"), "tested": v.get("tested")}
                                      for k, v in res["gatekeeping"]["decisions"].items()},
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
        payload = A.write_freeze(Path(args.out), note=args.note or "")
        print(payload["analysis_code_sha256"])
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
    k = s.add_parser("checkpoint", help="the $100 checkpoint section: go criteria, costs, ICC, recomputed power (no contrasts)")
    k.add_argument("--eval", action="append", default=[], help="Stage A evaluation output directory (repeatable)")
    k.add_argument("--stream", action="append", default=[], help="stream directory (per-task costs)")
    k.add_argument("--out", required=True)
    k.add_argument("--spec", default=None)
    k.add_argument("--design", default=None, help='JSON overrides of the power design, e.g. {"pool_singles": 52}')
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
    a.add_argument("--pool-manifest", default=None)
    a.add_argument("--exposure-log", default=None, help="exposure rows (DEV composites run before the freeze are excluded)")
    a.add_argument("--no-bayes", action="store_true")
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
    s.add_parser("rerender-lid-md", help="re-render work/evoh-b/lid/lid.md (recorded numbers unchanged)")
    p.set_defaults(func=_cmd)
