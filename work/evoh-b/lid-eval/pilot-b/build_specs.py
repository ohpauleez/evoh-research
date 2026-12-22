"""Pilot B: build the three specs (A1, A2, C) and dry-run them; prints counts and ids only (content-free).

Run from prototypes/evoh-b with the package's interpreter (zero spend; nothing is dispatched or logged):

    TMPDIR=/tmp/opencode EVOH_ALLOW_RAM_RUNS=1 .venv/bin/python ../../work/evoh-b/lid-eval/pilot-b/build_specs.py

The 6 triples are the `cg_role: pilot_development` rows of the pilot-B addendum (the config's last manifest); the 4
pilot pairs are the pool manifest's pilot-panel `composite2` rows; the real-commit tasks and hard singles are fixed
below (README "Track A tasks"). `--config`, `--priv` and `--pool-root` let a rehearsal point at synthetic material.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PKG = HERE.parents[3] / "prototypes" / "evoh-b"
REAL_COMMIT = ("gson-b8bc58254c", "gson-6c06cbc679", "gson-c616243d1d", "gson-e83ef91dc7", "gson-fdb93ae603",
               "gson-2bc8b5ea5b")
HARD_SINGLES = ("gson-fault-6e19b3708e", "gson-fault-b16a9bedb5", "gson-fault-6294a2d4a6", "gson-raf-1471917391",
                "gson-raf-58d1a9f0eb")
SEED = 20261219
ARMS_A1 = [{"name": "h0", "tree": "h0", "programs": False, "visibility_arm": "none", "replicates": 2},
           {"name": "h0p", "tree": "h0p", "programs": True, "hooks": True, "visibility_arm": "none", "replicates": 2}]
ARMS_A2 = [{"name": "h0p-nohooks", "tree": "h0p", "programs": True, "hooks": False, "visibility_arm": "none", "replicates": 1},
           {"name": "stock", "tree": "h0", "stock": True, "replicates": 1}]
# (eval id, kind, cap, parallel)
STEPS = {"a1": ("pilotb-a1-main", "eval", 5.0, 4), "a2": ("pilotb-a2-secondary", "eval", 2.5, 2),
         "c": ("pilotb-c-probe", "probe", 1.5, 1)}


def evoh(*argv: str) -> dict:
    env = dict(os.environ, TMPDIR=os.environ.get("TMPDIR", "/tmp/opencode"), EVOH_ALLOW_RAM_RUNS="1")
    res = subprocess.run([str(PKG / ".venv" / "bin" / "evoh"), *argv], cwd=PKG, env=env, capture_output=True, text=True)
    try:
        out = json.loads(res.stdout)
    except ValueError:
        sys.exit(f"evoh {' '.join(argv[:3])} failed (rc {res.returncode}): {res.stdout[-400:]}{res.stderr[-400:]}")
    if res.returncode != 0:
        sys.exit(f"evoh {' '.join(argv[:3])} refused: {json.dumps(out)[:600]}")
    return out


def custody(cfg: object, sets: dict, pool_manifest: str, priv: Path) -> dict:
    """The runners' own custody rules on every spec's routed tasks (counts only): nothing protected, held out, VAULT,
    confirmatory-panel, probe-only or evaluation-only; PROSPECTIVE tasks only from the pilot panel; the DEV composites
    are exactly the addendum's pilot-development triples; free disk."""
    import shutil

    from core import frozen_eval as FE
    from core.records import SplitKind

    manifests = [Path(m) for m in cfg.section("paths")["manifests"]]
    out: dict = {}
    for step in sets:
        doc, spec = (FE.load_spec if STEPS[step][1] == "eval" else _load_probe)(priv / step / "spec.json")
        tasks = FE.route_tasks(spec.tasks, manifests=manifests, pool_manifests=[Path(pool_manifest)])
        out[step] = {
            "purpose": spec.purpose, "confirmatory": spec.confirmatory,
            "splits": dict(Counter(t.split.value for t in tasks)), "panels": dict(Counter(str(t.panel) for t in tasks)),
            "protected": sum(1 for t in tasks if FE.task_protection(t.split, t.panel, t.evaluation_only)),
            "evaluation_only": sum(1 for t in tasks if t.evaluation_only),
            "pilot_development": sum(1 for t in tasks if t.pilot_development),
            "dev_composites_not_pilot_development": sum(1 for t in tasks if t.split == SplitKind.DEV and t.constituents
                                                        and not t.pilot_development),
            "non_pilot_prospective": sum(1 for t in tasks if t.split == SplitKind.PROSPECTIVE and t.panel != "pilot"),
            "logged_units_tasks": sum(1 for t in tasks if t.logged)}
    free = shutil.disk_usage(priv).free / 2**30
    out["free_disk_gib"] = round(free, 1)
    out["ok"] = free >= 8 and all(v["protected"] == v["evaluation_only"] == v["dev_composites_not_pilot_development"]
                                  == v["non_pilot_prospective"] == 0 and not v["confirmatory"] and v["purpose"] == "pilot"
                                  and set(v["splits"]) <= {"DEV", "PROSPECTIVE"}
                                  for k, v in out.items() if isinstance(v, dict))
    return out


def _load_probe(path: Path) -> tuple:
    from core.lid_probe import load_probe_spec

    return load_probe_spec(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(HERE / "evoh-pilot-b.toml"))
    ap.add_argument("--priv", default=str(Path.home() / "scratch" / "evoh-lid-eval-private" / "pilot-b"))
    ap.add_argument("--pool-root", default=str(Path.home() / "scratch" / "evoh-lid-eval-private" / "pool"))
    ap.add_argument("--pool-manifest", default=str(HERE.parent / "assignment" / "pool-manifest.json"))
    args = ap.parse_args()
    sys.path.insert(0, str(PKG))
    from core.config import load_config

    cfg = load_config(Path(args.config))
    paths = cfg.section("paths")
    addendum = Path(paths["manifests"][-1])
    if not addendum.is_file():
        sys.exit(f"the pilot-B addendum is not there yet: {addendum}")
    rows = json.loads(addendum.read_text(encoding="utf-8")).get("assignments") or []
    triples = sorted(t for r in rows if r.get("cg_role") == "pilot_development" for t in r.get("task_ids") or ())
    pool = json.loads(Path(args.pool_manifest).read_text(encoding="utf-8"))
    pairs = sorted(r["task_id"] for r in pool.get("rows") or pool.get("tasks") or ()
                   if r.get("panel") == "pilot" and r.get("kind") == "composite2")
    priv = Path(args.priv)
    priv.mkdir(parents=True, exist_ok=True)
    os.chmod(priv, 0o700)
    sets = {"a1": [*triples, *pairs, *REAL_COMMIT, *HARD_SINGLES], "a2": [*triples, *pairs, *HARD_SINGLES],
            "c": [*triples, *HARD_SINGLES, *REAL_COMMIT]}
    roots = [x for r in [*paths["task_roots"], args.pool_root] for x in ("--task-root", str(r))]
    arms = {"a1": ARMS_A1, "a2": ARMS_A2}
    summary: dict = {"triples": len(triples), "pilot_pairs": len(pairs), "real_commit": len(REAL_COMMIT),
                     "hard_singles": len(HARD_SINGLES)}
    for step, ids in sets.items():
        eval_id, kind, cap, parallel = STEPS[step]
        d = priv / step
        d.mkdir(exist_ok=True)
        (priv / f"{step}-tasks.txt").write_text("\n".join(ids) + "\n", encoding="utf-8")
        common = ["--config", args.config, "--from", "tasks", "--tasks-file", str(priv / f"{step}-tasks.txt"), *roots,
                  "--pool-manifest", args.pool_manifest, "--purpose", "pilot", "--seed", str(SEED), "--eval-id", eval_id,
                  "--out", str(d / "spec.json"), "--force"]
        if kind == "eval":
            arms_file = priv / f"arms-{step}.json"
            arms_file.write_text(json.dumps({"arms": arms[step]}, indent=1) + "\n", encoding="utf-8")
            built = evoh("eval", "spec", *common, "--arms", str(arms_file), "--replicates", "1")
            plan = evoh("eval", "run", "--config", args.config, "--spec", str(d / "spec.json"), "--out", str(d),
                        "--dry-run", "--cap-usd", str(cap), "--parallel", str(parallel))
        else:
            # No profile_hotspots: none of these tasks has a profile recording (every slot would be a skipped row).
            built = evoh("eval", "probe", "spec", *common, "--input-source", "hidden_log", "--replicates", "2",
                         "--program", "triage_build_log", "--program", "decode_diagnostic", "--program", "locate_entry_points",
                         "--replicates-by-program", "triage_build_log=4", "--replicates-scope", "composite_clusters",
                         "--locate-rule-top", "0")
            plan = evoh("eval", "probe", "run", "--config", args.config, "--spec", str(d / "spec.json"), "--out", str(d),
                        "--dry-run", "--cap-usd", str(cap), "--parallel", str(parallel))
        summary[step] = {"eval_id": eval_id, "tasks": built["tasks"], "skipped": len(built.get("skipped") or {}),
                         "by_split": built["by_split"], "by_kind": built["by_kind"], "status": plan["status"],
                         "units": plan["units"], "spec_digest": plan["spec_digest"][:16], "cap_usd": plan["cap_usd"],
                         "parallel": plan["parallel"], "exposure_refusals": plan["exposure_refusals_preview"],
                         "analysis_code_check": plan["analysis_code_check"], "tasks_plan": plan["tasks"]}
        if kind == "probe":
            summary[step].update(units_by_program=plan["units_by_program"], composite_clusters=plan["composite_clusters"],
                                 timeouts_s=plan["timeouts_s"]["triage_build_log"])
        else:
            summary[step]["arms"] = {a: v.get("replicates") for a, v in plan["arms"].items()}
    summary["custody"] = custody(cfg, sets, args.pool_manifest, priv)
    (priv / "dryrun-summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
