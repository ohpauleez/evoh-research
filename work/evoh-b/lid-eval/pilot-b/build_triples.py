"""Pilot B: build the 3-fault DEV composites ("triples") of pilot B (plan: README.md in this directory).

Zero provider spend: local Maven only. The frozen composer and validator of prototypes/evoh-b/core are imported and
called, never edited (stream infrastructure epoch `epoch:1b355298b11393c0`): `compositional_tasks.compose_fault_bundles`
(through the evaluator `heldout_pool.build_dev_composites` uses) and `compositional_tasks.validate_composed_bundle` with
the configuration's toolchain. DEV material only: DEV fault primitives routed by the configured split manifests, the
two DEV-composite addenda (for the protected pairings) and the DEV rows of the Stage A and A' run files.

Selection rule (declared; deterministic given the inputs):

1. Pooled DEV pass rate per task: the DEV rows of `PRIV/evals/a4-*/runs.jsonl` and `PRIV/stage-a-prime/a3-dev/
   runs.jsonl`, one row per (file, unit_key): the latest attempt with a boolean `full_pass` (12 runs per task).
2. Primitives: DEV fault primitives (`heldout_pool.dev_fault_primitives`). Protected: the 12 DEV composites of
   `PROTECTED_ADDENDA`; a primitive is free when its group is no protected composite's ancestry group. The stream
   tasks of pilot B (`EXCLUDED`) are never used.
3. Easy faults: free primitives with pooled pass >= 0.9. Hard faults, in preference order: `HARD_ORDER` (the fifth,
   a Track-A single, only as a fallback).
4. Candidates: the composer's structurally compatible 3-subsets (`heldout_pool.candidate_composites`: one base commit,
   distinct groups and methods, disjoint main and hidden test files, a passing composed brief), ranked by
   HMAC-SHA256(SEED, "pilot-b" NUL "composite3" NUL ids). Refused: a triple with a protected pairing (two of its
   constituents' groups are one protected composite's ancestry) and a triple whose id is already a task.
5. Easy candidates: three easy faults each, pairwise disjoint: the lexicographically first (in rank order) of the
   largest sets of at most 4 such triples. Hard candidates: one hard fault and two easy faults, the easy faults
   disjoint across hard candidates; per hard fault the compatible pair with the fewest constituents in the first three
   easy candidates (the intended kept easy set), ties by rank. The initial candidates: the easy set, then one hard
   triple for each of the first 4 hard faults (8 when 4 disjoint easy triples exist).
6. Validation (`validate_composed_bundle`: every constituent's hidden tests fail on the composite start state, every
   partial repair still fails, the complete repair passes, preservation suite, brief). Kept: the first 3 valid easy
   and the first 3 valid hard in candidate order (one triple per hard fault). While fewer validate, further
   candidates (the next easy candidate; the next option for the hard faults without a valid triple, in order) are
   tried, at most 12 candidates in total.

Output: bundles in a private directory (0700), an addendum of the kept triples (`evoh.assignment_addendum/v1`, ids,
groups and digests only; `cg_role: pilot_development`, `learning_eligible: false`) and a private index. Prints counts
and ids only.

Run from prototypes/evoh-b:
    TMPDIR=/tmp/opencode EVOH_ALLOW_RAM_RUNS=1 .venv/bin/python ../../work/evoh-b/lid-eval/pilot-b/build_triples.py \
        --config ../../work/evoh-b/lid-eval/evoh-lid-eval.toml
A re-run reuses the logged validation outcomes; `--fresh` validates again from scratch, `--force` rewrites the
addendum; `--dry-run` lists the initial candidates without Maven.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import glob
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

REPO = Path(__file__).resolve().parents[4]
EVOH_B = REPO / "prototypes" / "evoh-b"
PRIV = Path.home() / "scratch" / "evoh-lid-eval-private"
HERE = Path(__file__).resolve().parent

SEED = "evoh-b.lid-eval.pilot-b.triples.v1"
PANEL = "pilot-b"
HARD_ORDER = ("gson-fault-672a05c613", "gson-fault-ae5bfb19ff", "gson-fault-b16a9bedb5", "gson-fault-6e19b3708e",
              "gson-fault-6294a2d4a6")
HARD_INITIAL = 4  # the fifth hard fault is a Track-A single: a fallback only
EXCLUDED = frozenset({"gson-fault-4a3a8e2586"})  # pilot B's stream task
EASY_MIN_PASS = 0.9
KEEP, INITIAL, MAX_CANDIDATES = 3, 4, 12
RUN_FILES = ("evals/a4-*/runs.jsonl", "stage-a-prime/a3-dev/runs.jsonl")
PROTECTED_ADDENDA = (REPO / "work/evoh-b/assignment/addendum-2026-12-08-evoh-b.json",
                     REPO / "work/evoh-b/lid-eval/assignment/addendum-2026-12-17-dev-composites.json")
ADDENDUM_ID = "pilot-b-dev-triples-v1"
CG_ROLE, BAND = "pilot_development", "pilot_b"
REASON = "pilot B development triple of DEV primitives; never a confirmatory or stream task"
DEFAULT_OUT = PRIV / "pilot-b" / "triples"
DEFAULT_ADDENDUM = HERE / "addendum-pilot-b-triples.json"


def pooled_pass_rates(priv: Path) -> dict[str, list[bool]]:
    """DEV full-pass outcomes per task: one row per (file, unit_key), its latest attempt with a boolean `full_pass`."""
    best: dict[tuple[str, str], dict[str, Any]] = {}
    files = [f for pat in RUN_FILES for f in sorted(glob.glob(str(priv / pat)))]
    if len(files) < 2:
        raise SystemExit(f"run files missing under {priv}")
    for f in files:
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("split") != "DEV" or not isinstance(r.get("full_pass"), bool):
                continue
            key = (f, str(r["unit_key"]))
            if key not in best or (r.get("attempt") or 0) >= (best[key].get("attempt") or 0):
                best[key] = r
    out: dict[str, list[bool]] = {}
    for r in best.values():
        out.setdefault(str(r["task_id"]), []).append(bool(r["full_pass"]))
    return out


def protected_composites() -> list[tuple[str, frozenset[str]]]:
    out = []
    for path in PROTECTED_ADDENDA:
        for row in json.loads(path.read_text(encoding="utf-8"))["assignments"]:
            if row.get("ancestry_group_ids"):
                out.append((str(row["task_ids"][0]), frozenset(str(g) for g in row["ancestry_group_ids"])))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--config", required=True, help="the lid-eval configuration (manifests, task roots, toolchain)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="private bundle directory (0700)")
    ap.add_argument("--addendum", default=str(DEFAULT_ADDENDUM))
    ap.add_argument("--parallel", type=int, default=3, help="concurrent validations (local Maven)")
    ap.add_argument("--dry-run", action="store_true", help="list the initial candidates; no Maven, nothing written")
    ap.add_argument("--fresh", action="store_true", help="clear the bundle directory and validate from scratch")
    ap.add_argument("--force", action="store_true", help="rewrite an existing addendum")
    args = ap.parse_args(argv)
    # The addendum builder resolves the frozen manifest's default addenda through the configuration.
    os.environ["EVOH_CONFIG"] = str(Path(args.config).resolve())
    os.environ["EVOH_ISOLATED_CONFIG"] = "1"
    sys.path.insert(0, str(EVOH_B))

    from core import heldout_pool as hp
    from core.block_stream import task_content_digest
    from core.compositional_tasks import composed_identity
    from core.config import load_config
    from core.p_assign import build_forced_dev_addendum, validate_addendum
    from core.study_spec import toolchain_from_config

    t0 = time.monotonic()
    cfg = load_config(Path(args.config), isolated=True)
    manifests, roots = hp._configured(cfg)
    frozen = manifests[0]
    index = hp._split_index(manifests)

    runs = pooled_pass_rates(PRIV)
    rate = {t: sum(v) / len(v) for t, v in runs.items()}
    prims = {p.task_id: p for p in hp.dev_fault_primitives(roots, index, manifest_path=frozen)}
    protected = protected_composites()
    protected_groups = frozenset().union(*(g for _, g in protected))
    known_ids = set(index.infos) | {t for path in PROTECTED_ADDENDA
                                    for r in json.loads(path.read_text(encoding="utf-8"))["assignments"] for t in r["task_ids"]}
    missing = [t for t in HARD_ORDER if t not in prims or t not in rate]
    if missing:
        raise SystemExit(f"hard faults without a DEV primitive or pass rate: {missing}")
    easy = sorted(t for t, p in prims.items() if p.group_id not in protected_groups and t not in EXCLUDED
                  and t not in HARD_ORDER and rate.get(t, 0.0) >= EASY_MIN_PASS)
    free = [t for t, p in prims.items() if p.group_id not in protected_groups]

    def allowed(c: Any) -> bool:
        groups = {prims[t].group_id for t in c.ids}
        tid = f"{prims[c.ids[0]].repository}-{composed_identity(*c.ids)[0]}"
        return not any(g <= groups for _, g in protected) and tid not in known_ids

    pool = [prims[t] for t in (*easy, *HARD_ORDER)]
    ranked = [c for c in hp.candidate_composites(pool, kind=hp.COMPOSITE3, panel=PANEL, seed=SEED) if allowed(c)]
    easy_set, hard_set = set(easy), set(HARD_ORDER)
    easy_ranked = [c for c in ranked if set(c.ids) <= easy_set]
    hard_ranked = {h: [c for c in ranked if h in c.ids and len(set(c.ids) & hard_set) == 1] for h in HARD_ORDER}

    tried: list[tuple[str, Any]] = []  # (difficulty, candidate) in candidate order
    tried_keys: set[str] = set()

    def next_easy(blocked: set[str]) -> Any:
        return next((c for c in easy_ranked if c.key not in tried_keys and blocked.isdisjoint(c.ids)), None)

    def first_disjoint(k: int, start: int = 0, used: frozenset[str] = frozenset()) -> list[Any] | None:
        """The lexicographically first (by rank index) k pairwise-disjoint easy triples, or None."""
        if k == 0:
            return []
        for i in range(start, len(easy_ranked)):
            c = easy_ranked[i]
            if used.isdisjoint(c.ids):
                rest = first_disjoint(k - 1, i + 1, used | set(c.ids))
                if rest is not None:
                    return [c, *rest]
        return None

    initial_easy = next(s for k in range(INITIAL, -1, -1) if (s := first_disjoint(k)) is not None)
    tried_keys.update(c.key for c in initial_easy)
    reserve = {t for c in initial_easy[:KEEP] for t in c.ids}

    def next_hard(h: str, used_easy: set[str]) -> Any:
        opts = [c for c in hard_ranked[h] if c.key not in tried_keys and used_easy.isdisjoint(set(c.ids) - {h})]
        return min(opts, key=lambda c: (len(reserve & set(c.ids)), c.rank, c.key), default=None)

    initial_hard: list[Any] = []
    for h in HARD_ORDER[:HARD_INITIAL]:
        c = next_hard(h, {t for x in initial_hard for t in x.ids} - hard_set)
        if c is not None:
            initial_hard.append(c)
            tried_keys.add(c.key)
    tried = [("easy", c) for c in initial_easy] + [("hard", c) for c in initial_hard]

    def ids_view(c: Any) -> dict[str, Any]:
        product = math.prod(rate[t] for t in c.ids)
        return {"constituents": list(c.ids), "pass_rates": [round(rate[t], 3) for t in c.ids],
                "expected_pass_product": round(product, 3)}

    summary: dict[str, Any] = {
        "dev_fault_primitives": len(prims), "protected_composites": len(protected), "free_primitives": len(free),
        "easy_faults": len(easy),
        "easy_faults_never_composable": sorted(set(easy) - {t for c in ranked for t in c.ids}),
        "compatible_easy_triples": len(easy_ranked),
        "compatible_hard_triples": {h: len(v) for h, v in hard_ranked.items()},
    }
    if args.dry_run:
        print(json.dumps({**summary, "initial_candidates": [{"difficulty": d, **ids_view(c)} for d, c in tried]}, indent=1))
        return 0

    out = hp.check_private_dir(Path(args.out), task_roots=roots)
    addendum_path = Path(args.addendum)
    if addendum_path.exists() and not args.force:
        raise SystemExit(f"{addendum_path.name} exists (pass --force to rewrite it)")
    if args.fresh and out.exists():
        shutil.rmtree(out)
    for d in (out.parent, out):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    validate = hp._maven_validator(toolchain_from_config(cfg))
    ev = hp._CompositeEvaluator(out, lambda t: prims[t].bundle_dir, manifest_path=frozen, heldout_material=False,
                                validate=validate, private_log=out / "compose-log.jsonl")
    known = ev.known()
    outcomes: dict[str, Any] = {}

    def run(batch: list[Any]) -> None:
        todo = [c for c in batch if c.key not in outcomes]
        for c in todo:
            if c.key in known:
                outcomes[c.key] = known[c.key]
        todo = [c for c in todo if c.key not in outcomes]
        with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool_:
            for c, o in zip(todo, pool_.map(ev, todo)):
                outcomes[c.key] = o

    run([c for _, c in tried])

    def kept() -> tuple[list[Any], list[Any]]:
        e = [c for d, c in tried if d == "easy" and outcomes[c.key].valid][:KEEP]
        h, seen = [], set()
        for d, c in tried:
            hard = (set(c.ids) & hard_set) if d == "hard" else set()
            if hard and outcomes[c.key].valid and not hard & seen and len(h) < KEEP:
                h.append(c)
                seen |= hard
        return e, h

    while len(tried) < MAX_CANDIDATES:
        e, h = kept()
        if len(e) >= KEEP and len(h) >= KEEP:
            break
        batch: list[Any] = []
        for _ in range(KEEP - len(e)):
            blocked = {t for d, c in tried if d == "easy" and outcomes.get(c.key) is not None and outcomes[c.key].valid
                       for t in c.ids} | {t for c in batch for t in c.ids}
            c = next_easy(blocked)
            if c is not None and len(tried) + len(batch) < MAX_CANDIDATES:
                batch.append(c)
                tried_keys.add(c.key)
        n_easy = len(batch)
        valid_hard = {t for c in h for t in c.ids if t in hard_set}
        used = {t for c in h for t in c.ids} - hard_set
        for hf in [x for x in HARD_ORDER if x not in valid_hard]:
            if len(h) + len(batch) - n_easy >= KEEP or len(tried) + len(batch) >= MAX_CANDIDATES:
                break
            c = next_hard(hf, used | {t for c in batch[n_easy:] for t in c.ids})
            if c is not None:
                batch.append(c)
                tried_keys.add(c.key)
        if not batch:
            break
        tried += [("easy", c) for c in batch[:n_easy]] + [("hard", c) for c in batch[n_easy:]]
        run(batch)

    keep_easy, keep_hard = kept()
    keep_all = keep_hard + keep_easy
    rows: list[dict[str, Any]] = []
    for c in keep_all:
        bundle = ev.publish(c, outcomes[c.key])
        comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
        meta_comp = json.loads((bundle / "task_meta.json").read_text(encoding="utf-8"))["validation_summary"]["composition"]
        targets_ok = all(hp.target_lines((rec or {}).get(t)) is not None for rec in (comp.get("constituent_targets"),
                         meta_comp.get("constituent_targets")) for t in comp["constituents"])
        if not targets_ok:
            raise SystemExit(f"{bundle.name}: a constituent target without start and end lines (constituent_targets)")
        rows.append({"task_id": bundle.name, "group_id": comp["group_id"], "constituents": list(comp["constituents"]),
                     "constituent_groups": list(comp["constituent_groups"]), "content_digest": task_content_digest(bundle),
                     "difficulty": "hard" if set(c.ids) & hard_set else "easy", **ids_view(c)})
    ev.clear_staging()
    keep_ids = {r["task_id"] for r in rows}
    for stale in sorted(p for p in out.iterdir() if p.is_dir() and (p / "hidden" / "composition.json").is_file()
                        and p.name not in keep_ids):
        shutil.rmtree(stale)  # valid candidates beyond the kept ones, or of an earlier selection

    addendum = None
    if rows:
        doc = build_forced_dev_addendum(
            [{"group_id": r["group_id"], "source": "composed", "band": BAND, "task_ids": [r["task_id"]],
              "ancestry_group_ids": r["constituent_groups"], "cg_role": CG_ROLE, "reason": REASON}
             for r in sorted(rows, key=lambda r: r["task_id"])],
            manifest_path=frozen, created=time.strftime("%Y-%m-%d", time.gmtime()),
            note=f"{ADDENDUM_ID}: pilot B DEV 3-fault composites of DEV fault primitives (work/evoh-b/lid-eval/pilot-b). "
                 "learning_eligible false: development evidence only, withheld from every stream, never confirmatory.")
        by_id = {r["task_id"]: r for r in rows}
        for row in doc["assignments"]:
            row["learning_eligible"] = False
            row["content_digest"] = by_id[row["task_ids"][0]]["content_digest"]
        doc["addendum_id"] = ADDENDUM_ID
        doc["selection"] = {
            "script": "work/evoh-b/lid-eval/pilot-b/build_triples.py", "seed": SEED,
            "rule": "see the script's docstring: easy faults pooled DEV pass >= 0.9 and free of the 12 protected DEV "
                    "composites; hard faults in declared order; first 3 valid hard and 3 valid easy triples",
            "pass_rate_runs": list(RUN_FILES), "candidates_tried": len(tried),
            "triples": [{k: r[k] for k in ("task_id", "difficulty", "constituents", "pass_rates", "expected_pass_product")}
                        for r in rows],
        }
        # Also no clash with the (unconfigured) DEV-composite addendum of 2026-12-17.
        later = json.loads(PROTECTED_ADDENDA[1].read_text(encoding="utf-8"))
        validate_addendum(doc, json.loads(frozen.read_text(encoding="utf-8")),
                          known_tasks=set(index.infos) | {t for r in later["assignments"] for t in r["task_ids"]},
                          name=addendum_path.name)
        addendum_path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        addendum = addendum_path
    index_doc = {"seed": SEED, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **summary,
                 "candidates": [{"difficulty": d, "key": c.key, **ids_view(c), "valid": outcomes[c.key].valid,
                                 "stage": outcomes[c.key].stage, "checks": dict(outcomes[c.key].checks),
                                 "task_id": outcomes[c.key].task_id} for d, c in tried],
                 "kept": rows, "addendum": str(addendum) if addendum else None}
    (out / "triples.json").write_text(json.dumps(index_doc, indent=1) + "\n", encoding="utf-8")

    def failed(o: Any) -> list[str]:
        return ["compose_refused"] if o.stage == "compose" else sorted(k for k, v in o.checks.items() if not v)

    print(json.dumps({
        **summary,
        "candidates": [{"difficulty": d, "constituents": list(c.ids), "valid": outcomes[c.key].valid,
                        "task_id": outcomes[c.key].task_id or None, "failed": failed(outcomes[c.key])} for d, c in tried],
        "kept": [{k: r[k] for k in ("task_id", "difficulty", "constituents", "pass_rates", "expected_pass_product")}
                 for r in rows],
        "kept_counts": {"hard": len(keep_hard), "easy": len(keep_easy)},
        "addendum": str(addendum) if addendum else None,
        "addendum_sha256": hashlib.sha256(addendum.read_bytes()).hexdigest() if addendum else None,
        "bundle_root": str(out), "wall_s": round(time.monotonic() - t0, 1),
    }, indent=1))
    return 0 if len(keep_hard) >= KEEP and len(keep_easy) >= KEEP else 1


if __name__ == "__main__":
    raise SystemExit(main())
