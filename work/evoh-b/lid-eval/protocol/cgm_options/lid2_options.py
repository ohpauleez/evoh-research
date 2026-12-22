import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "prototypes" / "evoh-b"))
from core import lid_eval_analysis as A

alphas = {"a8": 0.05 / 8, "a7": 0.05 / 7, "weighted": 0.025}
designs = {"S0": {}, "S1": {"lid2_include_holdout": True}, "S2-40": {"probe_only_heldout": 40},
           "S2-40 as 20 pairs": {"probe_only_heldout": 40, "probe_only_pairs": 20}}
settings = {"assumptions (sem ICC 0.30, acc 0.60, 5 sub-calls)": {},
            "sem ICC 0.20, acc 0.75, 5": {"probe": {"semantic": {"icc": 0.2, "accuracy": 0.75, "subcalls_per_task_replicate": 5.0}}},
            "sem ICC 0.10, acc 0.75, 10": {"probe": {"semantic": {"icc": 0.1, "accuracy": 0.75, "subcalls_per_task_replicate": 10.0}}},
            "sem ICC 0.10, acc 0.75, 10; micro ICC 0.05": {"probe": {"semantic": {"icc": 0.1, "accuracy": 0.75, "subcalls_per_task_replicate": 10.0},
                                                                    "micro": {"icc": 0.05}}}}
out = []
for sname, over in settings.items():
    for dname, d in designs.items():
        a = A._merge(A._merge(A.POWER_ASSUMPTIONS, over), {"design": d})
        ctx = {**A._power_ctx(a, sims=300, seed=A.LE.DEFAULT_SEED), "alphas": alphas}
        r = A._power_lid2_iut(ctx)
        out.append({"setting": sname, "design": dname, "heldout_clusters": r["heldout_clusters"],
                    **{k: r[f"iut_power_{k}"] for k in alphas}})
        print(json.dumps(out[-1]), flush=True)
# CG-M with the model's own power code (realistic model), 31 vs 51 clusters
for pairs in (0, 20):
    a = A._merge(A.POWER_ASSUMPTIONS, {"design": {"probe_only_pairs": pairs}})
    ctx = {**A._power_ctx(a, sims=300, seed=A.LE.DEFAULT_SEED),
           "alphas": {"nominal": 0.05, "a8": 0.05 / 8, "a11": 0.05 / 11, "a14": 0.05 / 14}}
    r = A._power_cgm(ctx, bounded_iters=2000)
    print(json.dumps({"cgm_clusters": r["composite_clusters"], **{k: v for k, v in r.items() if k.startswith(("power_at", "margin_80"))},
                      "signflip": r["sign_flip_t_approximation"]}), flush=True)
