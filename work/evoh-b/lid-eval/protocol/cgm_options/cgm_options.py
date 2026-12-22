"""CG-M options (zero spend): power with no true difference and calibration on the margin, for the cluster-level
Gaffke test (current), the exact sign-flip (reference), a constituent-level Gaffke test and a constituent-level
McNemar-type non-inferiority test (Tango's score test), with 31 or 51 composite clusters, at the levels each placement
gives CG-M."""
from __future__ import annotations

import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "prototypes" / "evoh-b"))
from core import gate  # noqa: E402

M = 0.10
R = 4
LEVELS = {"nominal": 0.05, "primary_a8": 0.05 / 8, "secondary_a11": 0.05 / 11, "weighted_a14": 0.05 / 14}
SIZES31 = [2] * 14 + [3] * 5 + [2] * 12
SIZES51 = SIZES31 + [2] * 20
NORMAL = statistics.NormalDist()


def expit(z: float) -> float:
    return 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))


def fit_m(mean: float, s: float) -> float:
    zs = [(-7 + 14 * i / 400) for i in range(401)]
    w = [math.exp(-z * z / 2) for z in zs]
    W = sum(w)
    lo, hi = -20.0, 20.0
    for _ in range(70):
        mid = (lo + hi) / 2
        e = sum(wi * expit(mid + s * z) for wi, z in zip(w, zs)) / W
        lo, hi = (mid, hi) if e < mean else (lo, mid)
    return (lo + hi) / 2


M_REAL = fit_m(0.6, 1.5)


def binf(rng: random.Random, p: float) -> float:
    return sum(rng.random() < p for _ in range(R)) / R


def gen(rng: random.Random, sizes: list[int], model: str, loss: float, level: str) -> list[list[tuple[float, float]]]:
    """Per composite: (found rate as a single, found rate in the composite) per constituent, r = 4 each.
    `model`: real (logit-normal recall 0.6, task SD 1.5, composite perturbation SD 0.5), struct (each constituent always
    or never found, P(found) 0.6), twopoint (always found). `level`: losses per constituent or per composite (all its
    constituents at once)."""
    out = []
    for k in sizes:
        comp_lost = rng.random() < loss if level == "composite" else False
        cs = []
        for _ in range(k):
            if model == "real":
                z = rng.gauss(0, 1.5)
                ps, pc = expit(M_REAL + z), expit(M_REAL + z + rng.gauss(0, 0.5))
            elif model == "struct":
                ps = pc = 1.0 if rng.random() < 0.6 else 0.0
            else:
                ps = pc = 1.0
            lost = comp_lost or (level == "constituent" and rng.random() < loss)
            if lost:
                pc = 0.0
            cs.append((binf(rng, ps), binf(rng, pc)))
        out.append(cs)
    return out


def gaffke_p(values: list[float], rng: random.Random, iters: int, lower: float = -1.0) -> float:
    """Gaffke's bounded-mean p for H0 mean <= -M (Dirichlet weights; equal values grouped as Gamma draws)."""
    counts: dict[float, int] = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    items = list(counts.items())
    hits = 0
    for _ in range(iters):
        e = rng.expovariate(1.0)
        num, den = lower * e, e
        for v, n in items:
            g = rng.gammavariate(n, 1.0)
            num += v * g
            den += g
        hits += num / den <= -M
    return (1 + hits) / (1 + iters)


def tango_p(pairs: list[tuple[float, float]]) -> float:
    """Tango's score test (1998) of non-inferiority for paired binary data, H0: p(composite) - p(single) <= -M, on each
    constituent's majority-found indicators (found in at least half the replicates); constituents independent."""
    n = len(pairs)
    b = sum(1 for s, c in pairs if s >= 0.5 > c)   # found as a single, lost in the composite
    c = sum(1 for s, cc in pairs if cc >= 0.5 > s)  # found in the composite, not as a single
    d0 = -M
    lo, hi = M + 1e-12, (1 + M) / 2 - 1e-12        # q = p10 under H0; p01 = q - M

    def deriv(q: float) -> float:
        return (b / q if b else 0.0) + (c / (q - M) if c else 0.0) - 2 * (n - b - c) / (1 - 2 * q + M)

    if deriv(lo) <= 0:
        q = lo
    else:
        for _ in range(100):
            mid = (lo + hi) / 2
            if deriv(mid) > 0:
                lo = mid
            else:
                hi = mid
        q = (lo + hi) / 2
    var = (q + (q - M) - d0 * d0) / n
    if var <= 0:
        return 0.0 if (c - b) / n > d0 else 1.0
    z = ((c - b) / n - d0) / math.sqrt(var)
    return 1 - NORMAL.cdf(z)


TESTS = ("gaffke_cluster", "signflip_cluster", "gaffke_constituent", "mcnemar_tango_constituent")


def pvalues(data: list[list[tuple[float, float]]], rng: random.Random, iters: int) -> dict[str, float]:
    clus = [statistics.fmean(c - s for s, c in cs) for cs in data]
    cons = [c - s for cs in data for s, c in cs]
    return {"gaffke_cluster": gaffke_p(clus, rng, iters),
            "signflip_cluster": gate.permutation_p_values([v + M for v in clus])[0],
            "gaffke_constituent": gaffke_p(cons, rng, iters),
            "mcnemar_tango_constituent": tango_p([x for cs in data for x in cs])}


def run(name: str, sizes: list[int], model: str, loss: float, level: str, sims: int, iters: int, seed: int) -> dict:
    rng = random.Random(seed)
    rej = {t: {lv: 0 for lv in LEVELS} for t in TESTS}
    means = []
    t0 = time.time()
    for _ in range(sims):
        data = gen(rng, sizes, model, loss, level)
        means.append(statistics.fmean(statistics.fmean(c - s for s, c in cs) for cs in data))
        ps = pvalues(data, rng, iters)
        for t, p in ps.items():
            for lv, a in LEVELS.items():
                rej[t][lv] += p <= a + 1e-12
    return {"scenario": name, "clusters": len(sizes), "constituents": sum(sizes), "model": model, "loss": loss,
            "loss_level": level, "mean_difference": round(statistics.fmean(means), 4), "sims": sims,
            "rejection": {t: {lv: round(v / sims, 4) for lv, v in r.items()} for t, r in rej.items()},
            "seconds": round(time.time() - t0)}


def calibrate_loss(model: str, level: str, sizes: list[int]) -> float:
    lo, hi = 0.0, 0.6
    for _ in range(14):
        mid = (lo + hi) / 2
        rng = random.Random(1)
        mean = statistics.fmean(statistics.fmean(statistics.fmean(c - s for s, c in cs) for cs in gen(rng, sizes, model, mid, level))
                                for _ in range(300))
        lo, hi = (mid, hi) if mean > -M else (lo, mid)
    return round((lo + hi) / 2, 4)


if __name__ == "__main__":
    which = sys.argv[1]
    sims = int(sys.argv[2])
    iters = int(sys.argv[3])
    sizes = SIZES31 if which.endswith("31") else SIZES51
    kind = which[:-2]
    out = []
    if kind == "power":
        out.append(run("realistic, no true difference", sizes, "real", 0.0, "none", sims, iters, 11))
        out.append(run("structural zeros, no true difference", sizes, "struct", 0.0, "none", min(sims, 50), iters, 12))
    else:
        for name, model, level in (("realistic, constituent losses", "real", "constituent"),
                                   ("realistic, composite losses", "real", "composite"),
                                   ("structural, constituent losses", "struct", "constituent"),
                                   ("structural, composite losses", "struct", "composite"),
                                   ("two-point (every constituent found; composite losses)", "twopoint", "composite")):
            loss = calibrate_loss(model, level, sizes)
            out.append(run(f"null on the margin: {name}", sizes, model, loss, level, sims, iters, 21))
    print(json.dumps(out))
