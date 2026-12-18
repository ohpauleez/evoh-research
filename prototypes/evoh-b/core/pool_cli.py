"""`evoh pool`: the sealed prospective task pool and the DEV composites of the final evaluation (lid-eval P2).

Steps (`core/heldout_pool.py`): `exclusions` -> `generate` -> `assign-panels` -> (`plan`) -> `compose` -> `seal`
(-> `verify`), plus `dev-composites`. Every step prints counts, ids, costs and digests only (no brief, diff, test,
method or file name).
Nothing spends money unless `generate --live --cap-usd X` is given. Registered by `core/cli.py` through
`add_pool_commands(subparsers)`.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .study_spec import add_config_args, config_from_args


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=1, default=str), flush=True)


def _task_roots(cfg: Any) -> list[Path]:
    return [Path(str(p)) for p in cfg.section("paths").get("task_roots") or () if str(p)]


def _key(args: argparse.Namespace, *, create: bool) -> bytes:
    from .heldout_pool import load_pool_key

    return load_pool_key(Path(args.key_file) if args.key_file else None, create=create)


def _exclusions(args: argparse.Namespace) -> int:
    from .heldout_pool import ExclusionEvidenceMissing, ExclusionSources, PoolCustodyError, build_exclusions, exclusions_summary

    cfg = config_from_args(args)
    manifests = [Path(str(p)) for p in cfg.section("paths").get("manifests") or () if str(p)]
    if not manifests:
        raise SystemExit("no split manifests configured ([paths].manifests): exclusions fail closed")
    out = Path(args.out)
    if out.exists() and not args.force:
        raise SystemExit(f"{out} exists (pass --force to rewrite it)")
    src = ExclusionSources(
        manifests=tuple(manifests),
        task_roots=tuple(_task_roots(cfg)),
        repo=Path(args.repo) if args.repo else None,
        supply_logs=tuple(Path(p) for p in args.supply_log or ()),
        heldout_supply_logs=tuple(Path(p) for p in args.heldout_supply_log or ()),
        heldout_archives=tuple(Path(p) for p in args.heldout_archive or ()),
    )
    try:
        doc = build_exclusions(src, key=_key(args, create=True))
    except (PoolCustodyError, ExclusionEvidenceMissing) as exc:
        raise SystemExit(f"exclusions refused: {exc}") from None
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    _print({"out": out.name, **exclusions_summary(doc)})
    return 0


def _generate(args: argparse.Namespace) -> int:
    from .fault_inject import DryRunFaultGenerator, default_executor_model, default_fault_model
    from .heldout_pool import PoolCustodyError, check_private_dir, generate_pool, live_fault_generator, load_exclusions
    from .study_spec import toolchain_from_config

    cfg = config_from_args(args)
    roots = _task_roots(cfg)
    if args.live and (args.cap_usd is None or args.cap_usd <= 0):
        raise SystemExit("--live requires --cap-usd > 0")
    try:
        private = check_private_dir(Path(args.out_dir), task_roots=roots)
        exclusion = load_exclusions(Path(args.exclusions), key=_key(args, create=False))
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    model = args.model or default_fault_model(cfg)
    common = dict(exclusion=exclusion, repo=Path(args.repo), repository=args.repo_name, module=args.module,
                  library_name=args.library_name, targets=args.targets, task_roots=roots, seed=args.seed,
                  per_file=args.per_file, min_lines=args.min_lines, max_lines=args.max_lines, min_coverage=args.min_coverage,
                  executor_model=default_executor_model(cfg), max_parallel=args.parallel)
    if args.live:
        with live_fault_generator(cfg, model=model, cap_usd=args.cap_usd, slots=args.gen_parallel) as gen:
            res = generate_pool(private, generator=gen, evaluate=True, toolchain=toolchain_from_config(cfg),
                                gen_parallel=args.gen_parallel, **common)
    else:
        from .heldout_pool import _private_mkdir

        _private_mkdir(private)
        gen = DryRunFaultGenerator(private / "supply" / "fault_prompts", model=model)
        res = generate_pool(private, generator=gen, evaluate=False, **common)
    _print({"mode": "live" if args.live else "dry-run", **res})
    return 0


def _assign_panels(args: argparse.Namespace) -> int:
    from .heldout_pool import PoolCustodyError, assign_panels

    cfg = config_from_args(args)
    try:
        res = assign_panels(Path(args.pool_dir), key=_key(args, create=False), seed=args.seed, pilot_share=args.pilot_share,
                            force=args.force, task_roots=_task_roots(cfg))
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    _print(res)
    return 0


def _compose(args: argparse.Namespace) -> int:
    from .heldout_pool import PoolCustodyError, compose_pool

    cfg = config_from_args(args)
    try:
        res = compose_pool(Path(args.pool_dir), seed=args.seed, pairs_per_triple=args.pairs_per_triple, parallel=args.parallel,
                           task_roots=_task_roots(cfg))
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    _print(res)
    return 0


def _plan(args: argparse.Namespace) -> int:
    from .heldout_pool import PoolCustodyError, plan_from_pool, plan_pool

    if (args.singles is None) == (args.pool_dir is None):
        raise SystemExit("pool plan needs exactly one of --singles N and --pool-dir DIR")
    if args.singles is not None:
        _print(plan_pool(args.singles, pilot_share=args.pilot_share, pairs_per_triple=args.pairs_per_triple))
        return 0
    cfg = config_from_args(args)
    try:
        _print(plan_from_pool(Path(args.pool_dir), seed=args.seed, pairs_per_triple=args.pairs_per_triple,
                              task_roots=_task_roots(cfg)))
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    return 0


def _verify(args: argparse.Namespace) -> int:
    from .heldout_pool import PoolCustodyError, verify_pool_archive

    cfg = config_from_args(args)
    try:
        res = verify_pool_archive(Path(args.manifest), Path(args.archive),
                                  extract_to=Path(args.extract_to) if args.extract_to else None, task_roots=_task_roots(cfg))
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    _print(res)
    return 0 if all(v for k, v in res.items() if k.endswith("_ok")) else 1


def _seal(args: argparse.Namespace) -> int:
    from .heldout_pool import PoolCustodyError, seal_pool

    cfg = config_from_args(args)
    try:
        res = seal_pool(Path(args.pool_dir), manifest_out=Path(args.manifest), archive_out=Path(args.archive),
                        readme_out=Path(args.readme) if args.readme else None, task_roots=_task_roots(cfg))
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    _print(res)
    return 0


def _dev_composites(args: argparse.Namespace) -> int:
    from .heldout_pool import PoolCustodyError, build_dev_composites

    cfg = config_from_args(args)
    try:
        res = build_dev_composites(Path(args.out_dir), count=args.count, addendum_path=Path(args.addendum), cfg=cfg,
                                   seed=args.seed, parallel=args.parallel, revalidate_existing=not args.no_revalidate_existing,
                                   addendum_id=args.addendum_id)
    except PoolCustodyError as exc:
        raise SystemExit(str(exc)) from None
    _print(res)
    return 0 if all(r["valid"] for r in [*res["built"], *res["existing"]]) else 1


def add_pool_commands(sub: argparse._SubParsersAction) -> None:
    from .heldout_pool import (
        DEFAULT_COMPOSE_SEED,
        DEFAULT_DEV_COMPOSE_SEED,
        DEFAULT_FAULT_SEED,
        DEFAULT_PANEL_SEED,
        DEFAULT_PILOT_SHARE,
        PAIRS_PER_TRIPLE,
    )

    parser = sub.add_parser("pool", help="Sealed prospective task pool and DEV composites (lid-eval P2; zero spend unless "
                                         "`generate --live`); prints counts and ids only")
    actions = parser.add_subparsers(dest="pool_action", required=True)

    def key_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--key-file", default=None,
                       help="pool key outside the repository (default: $XDG_DATA_HOME/evoh/lid-eval/pool.key)")

    p = actions.add_parser("exclusions", help="Methods no fresh fault may target: DEV ids plainly, held-out ones as keyed "
                                              "hashes (reads held-out material mechanically; prints counts only)")
    p.add_argument("--out", required=True, help="exclusions file to write (evoh.pool_exclusions/v1)")
    p.add_argument("--repo", default=None, help="source repository: fix commits of tasks without a reference fix (mined tasks)")
    p.add_argument("--supply-log", action="append", default=None,
                   help="DEV-readable fault candidate log (rows: target, task_id); repeatable")
    p.add_argument("--heldout-supply-log", action="append", default=None, help="held-out supply log (hashed only); repeatable")
    p.add_argument("--heldout-archive", action="append", default=None,
                   help="held-out bundle archive (.tar.zst; streamed in memory, hashed only); repeatable")
    p.add_argument("--force", action="store_true", help="rewrite an existing exclusions file")
    key_arg(p)
    add_config_args(p)
    p.set_defaults(func=_exclusions)

    p = actions.add_parser("generate", help="Fault injection with target exclusion into a private directory outside the "
                                            "repository (dry run unless --live --cap-usd X)")
    p.add_argument("--out-dir", required=True, help="private pool directory (outside the repository and every task root)")
    p.add_argument("--exclusions", required=True, help="the `pool exclusions` file")
    p.add_argument("--targets", type=int, required=True, help="target methods to attempt")
    p.add_argument("--repo", required=True, help="git checkout of the source repository (its HEAD is pinned)")
    p.add_argument("--repo-name", required=True, help="the repository's name (task ids `<name>-fault-...`)")
    p.add_argument("--module", required=True, help="the Maven module whose production methods are targets")
    p.add_argument("--library-name", required=True, help="the library's name in the generator prompt")
    p.add_argument("--seed", default=DEFAULT_FAULT_SEED, help="target ranking seed")
    p.add_argument("--per-file", type=int, default=None, help="at most this many target methods per source file (default: no cap)")
    p.add_argument("--min-lines", type=int, default=5, help="shortest target method body, in lines")
    p.add_argument("--max-lines", type=int, default=60, help="longest target method body, in lines")
    p.add_argument("--min-coverage", type=float, default=0.0, help="minimum HEAD line coverage of a target method")
    p.add_argument("--model", default=None, help="generator model (default: the configuration's `reviewer` role)")
    p.add_argument("--live", action="store_true", help="call the generator model (spends money; needs --cap-usd)")
    p.add_argument("--cap-usd", type=float, default=None, help="dollar cap enforced before every model call (--live)")
    p.add_argument("--gen-parallel", type=int, default=4, help="concurrent model calls (--live)")
    p.add_argument("--parallel", type=int, default=None, help="concurrent Maven evaluations (default: supply maximum)")
    key_arg(p)
    add_config_args(p)
    p.set_defaults(func=_generate)

    p = actions.add_parser("assign-panels", help="Keyed-hash pilot/confirmatory panels of the pool's primitive groups")
    p.add_argument("--pool-dir", required=True)
    p.add_argument("--seed", default=DEFAULT_PANEL_SEED, help="declared panel seed")
    p.add_argument("--pilot-share", type=float, default=DEFAULT_PILOT_SHARE)
    p.add_argument("--force", action="store_true", help="reassign panels for a changed single set (refused once composites exist)")
    key_arg(p)
    add_config_args(p)
    p.set_defaults(func=_assign_panels)

    p = actions.add_parser("compose", help="Disjoint validated pairs and 3-fault composites within each panel, every "
                                           "primitive in at most one composite (local Maven, zero spend)")
    p.add_argument("--pool-dir", required=True)
    p.add_argument("--seed", default=DEFAULT_COMPOSE_SEED, help="declared candidate ranking seed")
    p.add_argument("--pairs-per-triple", type=int, default=PAIRS_PER_TRIPLE,
                   help="declared composite mix: one triple per this many pairs (at least one triple per panel)")
    p.add_argument("--parallel", type=int, default=2, help="concurrent composite validations")
    add_config_args(p)
    p.set_defaults(func=_compose)

    p = actions.add_parser("plan", help="Dry estimate (no Maven, no spend): planned singles, pairs and triples per panel for "
                                        "N singles (--singles) or for an assigned pool (--pool-dir)")
    p.add_argument("--singles", type=int, default=None, help="number of validated, screen-eligible singles")
    p.add_argument("--pool-dir", default=None, help="an assigned pool: counts its composable primitives and candidates")
    p.add_argument("--pilot-share", type=float, default=DEFAULT_PILOT_SHARE, help="with --singles")
    p.add_argument("--pairs-per-triple", type=int, default=PAIRS_PER_TRIPLE)
    p.add_argument("--seed", default=DEFAULT_COMPOSE_SEED, help="with --pool-dir: the compose seed")
    add_config_args(p)
    p.set_defaults(func=_plan)

    p = actions.add_parser("seal", help="Write the pool manifest (no contents), the bundle archive with its SHA-256 and a "
                                        "README stub")
    p.add_argument("--pool-dir", required=True)
    p.add_argument("--manifest", required=True, help="pool manifest to write (evoh.pool_manifest/v1)")
    p.add_argument("--archive", required=True, help="bundle archive to write (.tar.zst)")
    p.add_argument("--readme", default=None, help="README stub (default: pool-README.md next to the manifest)")
    add_config_args(p)
    p.set_defaults(func=_seal)

    p = actions.add_parser("verify", help="Check a sealed archive against its manifest; --extract-to also checks every "
                                          "bundle digest in a private evaluation directory")
    p.add_argument("--manifest", required=True)
    p.add_argument("--archive", required=True)
    p.add_argument("--extract-to", default=None,
                   help="private directory outside the repository, git work trees and stream task roots")
    add_config_args(p)
    p.set_defaults(func=_verify)

    p = actions.add_parser("dev-composites", help="DEV 2-fault composites of DEV fault primitives, withheld from every "
                                                  "stream, and their forced-DEV addendum (local Maven, zero spend)")
    p.add_argument("--out-dir", required=True, help="bundle directory (never a configured stream task root)")
    p.add_argument("--count", type=int, required=True, help="new composites to build")
    p.add_argument("--addendum", required=True, help="addendum file to write (evoh.assignment_addendum/v1)")
    p.add_argument("--addendum-id", default="lid-eval-dev-composites-v1")
    p.add_argument("--seed", default=DEFAULT_DEV_COMPOSE_SEED, help="declared pair ranking seed")
    p.add_argument("--parallel", type=int, default=2, help="concurrent composite validations")
    p.add_argument("--no-revalidate-existing", action="store_true",
                   help="list the existing DEV composites with their recorded validation instead of re-running it")
    add_config_args(p)
    p.set_defaults(func=_dev_composites)
