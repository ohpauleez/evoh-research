"""Unified CLI entrypoint (`evoh`) of EvoH Prototype B (evoh-b).

Commands take their study-specific inputs (task bundles, output directories, recorded studies, pair files) from
required flags and their models, paths and toolchain from the layered configuration (`--config`, `core/config.py`).
No default points at recorded data.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from .assignment import TaskCandidate, assign_splits, group_tasks
from .b1_analyzer import DeterministicDiffAnalyzer, EvidenceBundle
from .b2_library import LibraryArm, StreamTaskSpec, run_leakage_audit
from .config import PACKAGE_CONFIG_PATH
from .daily_memory import capture_daily_session, prepare_daily_injection
from .gateway import DEFAULT_OPENCODE_BIN, DEFAULT_PLUGIN_DIR
from .lid_telemetry import analyze_input_composition, simlib_tokenize, weighted_jaccard_similarity
from .mining import mine_git_candidates
from .records import SplitKind
from .signals import workspace_source_fingerprint
from .store import KnowledgeStore
from .study_spec import add_config_args, config_from_args, toolchain_from_config
from .substrate_v2 import RunView


def _opencode_version() -> str:
    proc = subprocess.run([str(DEFAULT_OPENCODE_BIN), "--version"], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _cmd_info(args: argparse.Namespace) -> int:
    cfg = config_from_args(args)
    print(
        json.dumps(
            {
                "prototype": "evoh-b",
                "opencode_binary": str(DEFAULT_OPENCODE_BIN),
                "opencode_version": _opencode_version(),
                "plugin_dir": str(DEFAULT_PLUGIN_DIR),
                "config_digest": cfg.digest(),
                "roles": {k: v.canonical for k, v in sorted(cfg.roles.items())},
                "judge_panel": [m.canonical for m in cfg.judge_panel],
                "config_sources": list(cfg.sources),
                "warnings": list(cfg.warnings),
            },
            indent=2,
        )
    )
    return 0


def _cmd_mine(args: argparse.Namespace) -> int:
    commits = mine_git_candidates(
        Path(args.repo),
        args.name,
        since=args.since or None,
        max_commits=args.limit,
    )
    payload = [c.to_dict() for c in commits]
    if args.out:
        Path(args.out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    else:
        print(json.dumps({"count": len(payload), "sample": payload[:5]}, indent=2))
    return 0


def _cmd_assign(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.candidates).read_text(encoding="utf-8"))
    candidates = [
        TaskCandidate(
            task_id=item["task_id"],
            repository=item["repository"],
            presentation=args.presentation,
            band=item.get("band", "uncalibrated"),
            timestamp=item["timestamp"],
            patch_id=item["patch_id"],
            normalized_diff_hash=item["normalized_diff_hash"],
            issue_refs=tuple(item.get("issue_refs", ())),
            reverts_commit=item.get("reverts_commit"),
            commit_sha=item.get("commit_sha"),
            touched_methods=tuple(item.get("touched_methods", ())),
            touched_files=tuple(item.get("main_files", ())),
        )
        for item in raw
    ]
    groups = group_tasks(candidates)
    secret = Path(args.secret_file).read_bytes().strip()
    extra = {"min_tasks_per_block": args.min_block_size} if args.min_block_size is not None else {}
    manifest = assign_splits(groups, secret, protocol_id=args.protocol_id, custody_mode=args.custody_mode, **extra)
    out = manifest.to_dict()
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    else:
        print(json.dumps(out, indent=2))
    return 0


def _cmd_verify_store(args: argparse.Namespace) -> int:
    store = KnowledgeStore(Path(args.root))
    print(json.dumps(store.verify_integrity(), indent=2))
    return 0


def _cmd_fingerprint(args: argparse.Namespace) -> int:
    print(workspace_source_fingerprint(Path(args.workspace)))
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.runs_json).read_text(encoding="utf-8"))
    runs = tuple(
        RunView(
            label=str(r["label"]),
            run_id=str(r["run_id"]),
            run_dir=Path(r.get("run_dir", ".")),
            ok=bool(r.get("ok", True)),
            delivered=bool(r.get("delivered", True)),
            harness_fingerprint=str(r.get("harness_fingerprint", "h0")),
            deliverable_text=str(r.get("deliverable_text", "")),
            steps=int(r.get("steps", 0)),
            t0_mandatory_passed=r.get("t0_mandatory_passed"),
            t0_summary=str(r.get("t0_summary", "")),
        )
        for r in raw.get("runs", ())
    )
    bundle = EvidenceBundle(task_id=str(raw.get("task_id", "cli-task")), runs=runs)
    report = DeterministicDiffAnalyzer().analyze(bundle)
    print(json.dumps(report.to_dict(), indent=2))
    return 0


def _cmd_audit_leakage(args: argparse.Namespace) -> int:
    store = KnowledgeStore(Path(args.root))
    raw_tasks = json.loads(Path(args.tasks_json).read_text(encoding="utf-8"))
    specs = [
        StreamTaskSpec(
            task_id=str(t["task_id"]),
            group_id=str(t["group_id"]),
            block_id=str(t["block_id"]),
            split=SplitKind(t.get("split", "HOLDOUT")),
            task_time=float(t["task_time"]),
            query=str(t["query"]),
            domain=str(t.get("domain", "java")),
            task_type=str(t.get("task_type", "bugfix")),
            fix_identifiers=tuple(t.get("fix_identifiers", ())),
        )
        for t in raw_tasks
    ]
    res = run_leakage_audit(
        store=store,
        scope=args.scope,
        holdout_tasks=specs,
        canary_ids=tuple(args.canary or ()),
        arm=LibraryArm(args.arm),
    )
    print(json.dumps(res, indent=2))
    return 0


def _cmd_lid(args: argparse.Namespace) -> int:
    if args.captures_jsonl:
        rows = []
        from .artifacts import read_artifact_text

        for line in read_artifact_text(Path(args.captures_jsonl)).splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if item.get("kind") == "http.request":
                rows.append(analyze_input_composition(item).to_dict())
        print(json.dumps({"requests_analyzed": len(rows), "compositions": rows}, indent=2))
        return 0
    if args.text_a and args.text_b:
        ta = simlib_tokenize(Path(args.text_a).read_text(encoding="utf-8"))
        tb = simlib_tokenize(Path(args.text_b).read_text(encoding="utf-8"))
        print(json.dumps({"weighted_jaccard": round(weighted_jaccard_similarity(ta, tb), 6)}, indent=2))
        return 0
    raise SystemExit("provide either --captures-jsonl or both --text-a and --text-b")


def _cmd_prepare_task(args: argparse.Namespace) -> int:
    import sys

    from .tasks import prepare_java_tasks

    res = prepare_java_tasks(
        Path(args.repo),
        args.name,
        out_root=Path(args.out_dir),
        since=args.since or None,
        limit=args.limit,
        target=args.target,
        flake_reruns=args.flake_reruns,
        timeout_s=args.timeout_s,
        toolchain=toolchain_from_config(config_from_args(args), java_home=args.java_home, mvn=args.mvn, m2_repo=args.m2_repo),
        retry_rejected=args.retry_rejected,
        progress=lambda msg: print(f"[prepare-task] {msg}", file=sys.stderr, flush=True),
        only=tuple(args.only or ()),
    )
    print(json.dumps(res, indent=2))
    return 0


def _cmd_daily_capture(args: argparse.Namespace) -> int:
    store = KnowledgeStore(Path(args.store_root))
    secret = Path(args.secret_file).read_bytes().strip()
    cap = capture_daily_session(
        project=args.project,
        session_id=args.session_id,
        cli_jsonl_path=Path(args.jsonl),
        store=store,
        capture_root=Path(args.capture_root),
        assignment_secret=secret,
    )
    print(json.dumps(cap.to_dict(), indent=2))
    return 0


def _cmd_daily_inject(args: argparse.Namespace) -> int:
    store = KnowledgeStore(Path(args.store_root))
    res = prepare_daily_injection(
        project=args.project,
        store=store,
        task_brief=Path(args.brief).read_text(encoding="utf-8") if Path(args.brief).is_file() else args.brief,
        out_path=Path(args.out),
        top_k=args.top_k,
    )
    print(json.dumps(res, indent=2))
    return 0


def _cmd_pilot(args: argparse.Namespace) -> int:
    """Bounded live pilot: calibration + H2-adapted with B1/B2/B3 (+ optional code-faithful k=1)."""
    from .pilot import PilotConfig, run_pilot

    root = Path(args.out_dir)
    cfg = PilotConfig(
        pilot_root=root.resolve(),
        task_bundles=[Path(p) for p in args.task],
        h2_task_index=args.h2_task_index,
        variants=tuple(args.variant or ("medium", "xhigh")),
        calibration_runs=args.calibration_runs,
        base_runs=args.base_runs,
        max_rounds=args.max_rounds,
        cap_usd=args.cap_usd,
        margin_usd=args.margin_usd,
        rollout_timeout_s=args.rollout_timeout,
        run_code_faithful=not args.no_code_faithful,
        presentation=args.presentation,
        repo_config=Path(args.config) if args.config else PACKAGE_CONFIG_PATH,
        calibrate_only=args.calibrate_only,
        dry_run=args.dry_run,
    )
    report = run_pilot(cfg)
    print(json.dumps({k: report.get(k) for k in ("spent_usd", "h2_task", "h2_executor", "fatal_error", "stopped_by_spend_guard")}, indent=2))
    print(f"report: {root / 'report.json'}")
    return 0 if not report.get("fatal_error") else 1


def _cmd_screen_tasks(args: argparse.Namespace) -> int:
    """Semantic screen (§7.3 step 4) of every task in `<tasks-dir>/registry.jsonl`."""
    from .task_screen import screen_registry

    results = screen_registry(Path(args.tasks_dir))
    for r in results:
        print(f"{r.task_id}\t{'eligible' if r.eligible else 'INELIGIBLE'}\t{'; '.join(r.reasons)}")
    print(f"{sum(r.eligible for r in results)}/{len(results)} eligible; wrote {Path(args.tasks_dir) / 'screen.jsonl'}")
    return 0


def _cmd_author_study(args: argparse.Namespace) -> int:
    """Improver-author models compared on screened tasks, with comparators (LIVE spend unless --dry-run)."""
    from .author_study import StudyConfig, default_authors, run_author_study
    from .task_screen import screen_registry

    bundles = [Path(p) for p in (args.task or [])]
    if args.tasks_dir:
        eligible = {r.task_id for r in screen_registry(Path(args.tasks_dir)) if r.eligible}
        bundles += [Path(args.tasks_dir) / t for t in sorted(eligible)]
    if not bundles:
        raise SystemExit("no task bundles (use --task or --tasks-dir)")
    root = Path(args.out_dir)
    authors = default_authors(config_from_args(args)) if not args.only_authors else {}
    for item in args.author or []:
        name, _, ref = item.partition("=")
        authors[name] = ref
    if len(authors) < 2:
        raise SystemExit(f"an author study compares at least two authors, got {sorted(authors)}")
    cfg = StudyConfig(
        study_root=root,
        task_bundles=bundles,
        n_tasks=args.n_tasks,
        authors=authors,
        judge_model=args.judge,
        calibration_variants=tuple(args.variant or ("medium", "xhigh")),
        replicates=args.replicates,
        ablation_runs=args.ablation_runs,
        cap_usd=args.cap_usd,
        margin_usd=args.margin_usd,
        rollout_timeout_s=args.rollout_timeout,
        workers=args.workers,
        repo_config=Path(args.config) if args.config else None,
        isolated_config=args.isolated_config,
        dry_run=args.dry_run,
        only_tasks=tuple(args.only or ()),
        executor_variant=args.executor_variant,
        judge=not args.lean,
        ablations=not args.lean,
        min_task_budget_usd=args.min_task_budget,
    )
    rep = run_author_study(cfg)
    print(json.dumps({k: rep.get(k) for k in ("spent_usd", "fatal_error", "stopped_by_spend_guard")}, indent=2))
    print(f"report: {Path(cfg.study_root) / 'study_report.md'}")
    return 0 if not rep.get("fatal_error") else 1


def _cmd_scoreboard_snapshot(args: argparse.Namespace) -> int:
    """Write a development scoreboard snapshot (and the registry it was computed on) to `--out-dir`."""
    from .registry import RunRegistry, build_default_registry, registry_roots_from_config
    from .scoreboard import compute_scoreboard

    cfg = config_from_args(args)
    roots = [Path(r) for r in args.registry_root] if args.registry_root else registry_roots_from_config(cfg)
    if not roots:
        raise SystemExit("no registry roots: pass --registry-root or set [paths].registry_roots in the configuration")
    reg = build_default_registry(roots=roots, manifest_path=Path(args.manifest) if args.manifest else None, cfg=cfg)
    sb = compute_scoreboard(reg, phase=args.phase)
    out_dir = Path(args.out_dir)
    path = sb.write(out_dir / f"scoreboard-{args.phase}.json")
    # Only DEV runs are written next to the development scoreboard; held-out labels stay at their source.
    reg_path = RunRegistry([e for e in reg.entries() if e.split == "DEV"]).save(out_dir / f"registry-dev-{args.phase}.jsonl")
    print(
        json.dumps(
            {
                "snapshot": str(path),
                "registry": str(reg_path),
                "total_unique_runs": sb.registry_summary["total_unique_runs"],
                "duplicate_keys": sb.registry_summary["duplicate_keys"],
                "dev_runs": sb.dev_runs,
                "excluded_from_dev": sb.excluded_from_dev,
                "calibration_reproduction": {
                    k: sb.calibration_reproduction[k] for k in ("raw_rows", "eligible_rows", "t0_passed", "hidden_fail_among_t0_passed")
                },
            },
            indent=2,
        )
    )
    return 0


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, default=str) + "\n", encoding="utf-8")
    return path


def _need(args: argparse.Namespace, *names: str) -> None:
    missing = [f"--{n.replace('_', '-')}" for n in names if not getattr(args, n, None)]
    if missing:
        raise SystemExit(f"forced-dev-tasks {args.action} requires {' '.join(missing)}")


def _cmd_forced_dev_tasks(args: argparse.Namespace) -> int:
    """Build and check the forced-DEV task bundles (VEK, frontier, composed) and their addendum.

    Every location is a flag: nothing defaults to a recorded task set."""
    if args.action == "build-vek":
        from .vek_tasks import build_vek_bundles

        _need(args, "out_dir", "vek_source")
        print(json.dumps(build_vek_bundles(Path(args.out_dir), vek_root=Path(args.vek_source)), indent=1))
        return 0
    if args.action == "check-vek":
        from .task_spec import VekOpenJmlAssessor, build_vek_task_specs, export_solver_workspace
        from .vek_tasks import calibrate_vek_controls, reference_candidate
        import tempfile

        _need(args, "vek_bundles", "out_dir")
        root = Path(args.vek_bundles)
        assessor = VekOpenJmlAssessor()
        rows = []
        with tempfile.TemporaryDirectory(prefix="evoh-vek-check-") as tmp:
            for spec in build_vek_task_specs(root):
                start = assessor.assess_hidden(spec, export_solver_workspace(spec, Path(tmp) / spec.task_id / "start"))
                ref = assessor.assess_hidden(spec, reference_candidate(spec, Path(tmp) / spec.task_id / "reference"))
                rows.append({"task_id": spec.task_id, "start": start.verdict, "reference": ref.verdict})
            controls = calibrate_vek_controls(root / "evaluator", Path(tmp) / "controls", assessor=assessor)
        payload = {"bundles": rows, "controls": controls, "all_controls_agree": all(c["agrees"] for c in controls)}
        print(json.dumps({"bundles": rows, "all_controls_agree": payload["all_controls_agree"]}, indent=1))
        _write_json(Path(args.out_dir) / "vek_assessor_check.json", payload)
        return 0
    if args.action == "build-composed":
        from .compositional_tasks import compose_fault_tasks, load_pairs, record_validation, validate_composed_bundle

        _need(args, "pairs", "tasks_root", "out_dir")
        tasks_root, out_root = Path(args.tasks_root), Path(args.out_dir)
        summary = []
        for a, b in load_pairs(Path(args.pairs)):
            bundle = compose_fault_tasks(tasks_root / a, tasks_root / b, out_root)
            rep = validate_composed_bundle(bundle)
            record_validation(bundle, rep)
            summary.append({k: v for k, v in rep.to_dict().items() if k != "evidence"} | {"bundle": bundle.name, "constituents": [a, b]})
        _write_json(out_root / "validation_report.json", {"composed_tasks": summary})
        print(json.dumps(summary, indent=1))
        return 0 if all(s["valid"] for s in summary) else 1
    if args.action == "write-addendum":
        from .records import SplitKind
        from .task_spec import build_frontier_task_specs, build_vek_task_specs, task_spec_from_maven_bundle, write_forced_dev_addendum

        _need(args, "composed_root", "vek_bundles", "frontier_root", "addendum", "addendum_id")
        composed = []
        for bundle in sorted(p for p in Path(args.composed_root).iterdir() if (p / "task_meta.json").is_file()):
            comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
            if not json.loads((bundle / "validation.json").read_text(encoding="utf-8")).get("valid"):
                continue  # only validated compositions join the manifest
            composed.append(task_spec_from_maven_bundle(bundle, group_id=comp["group_id"], split=SplitKind(comp["split"]), band="uncalibrated"))
        frontier_kw = {"con1_grader_dir": Path(args.con1_grader_dir)} if args.con1_grader_dir else {}
        specs = [*build_vek_task_specs(Path(args.vek_bundles)), *build_frontier_task_specs(Path(args.frontier_root), **frontier_kw), *composed]
        out = write_forced_dev_addendum(specs, Path(args.addendum), addendum_id=args.addendum_id)
        print(out)
        return 0
    if args.action == "frontier-agreement":
        from .frontier_tasks import frontier_agreement_report
        from .task_spec import build_frontier_task_specs

        _need(args, "frontier_root", "out_dir")
        frontier_kw = {"con1_grader_dir": Path(args.con1_grader_dir)} if args.con1_grader_dir else {}
        rep = frontier_agreement_report(specs=build_frontier_task_specs(Path(args.frontier_root), **frontier_kw))
        _write_json(Path(args.out_dir) / "frontier_agreement.json", rep)
        print(json.dumps({k: rep[k] for k in ("graded_candidates", "agreements", "semantic_disagreements", "infrastructure_disagreements", "changed_by_adjudication")}, indent=1))
        return 0 if not rep["semantic_disagreements"] else 1
    return 0


def main(argv: list[str] | None = None) -> int:
    import sys

    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in[:1] == ["sidecar"]:
        # The plugin's sidecar takes its own options; argparse cannot pass `--` options through.
        from .sidecar import main_sidecar

        return main_sidecar(args_in[1:])
    argv = args_in
    parser = argparse.ArgumentParser(prog="evoh", description="EvoH Prototype B (evoh-b) CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Show resolved config, OpenCode v2.4.4 version, and plugin path")
    add_config_args(p_info)
    p_info.set_defaults(func=_cmd_info)

    p_mine = sub.add_parser("mine", help="Mine Java task candidates from a local Git repository")
    p_mine.add_argument("--repo", required=True)
    p_mine.add_argument("--name", required=True)
    p_mine.add_argument("--since", default=None, help="Only commits after this date (git --since; default: all history)")
    p_mine.add_argument("--limit", type=int, default=100)
    p_mine.add_argument("--out", default=None)
    p_mine.set_defaults(func=_cmd_mine)

    p_prep = sub.add_parser(
        "prepare-task",
        help="Validate mined Java commits offline on JDK 21 Maven, build task bundles, and update <out-dir>/registry.jsonl",
    )
    p_prep.add_argument("--repo", required=True)
    p_prep.add_argument("--name", required=True)
    p_prep.add_argument("--out-dir", required=True)
    p_prep.add_argument("--since", default=None, help="Only mine commits after this date (git --since; default: all history)")
    p_prep.add_argument("--limit", type=int, default=20, help="Maximum number of mined candidate commits")
    p_prep.add_argument(
        "--target", type=int, default=1, help="Stop once the registry holds N validated tasks (existing ones count)"
    )
    p_prep.add_argument("--flake-reruns", type=int, default=3)
    p_prep.add_argument("--timeout-s", type=float, default=240.0, help="Per Maven validation run")
    p_prep.add_argument(
        "--retry-rejected", action="store_true", help="Re-validate tasks rejected by the current validator version"
    )
    p_prep.add_argument("--only", action="append", default=None, help="Restrict to task id or SHA prefix (repeatable)")
    p_prep.add_argument("--java-home", default=None, help="JDK home (default: [toolchain].java_home, else discovered)")
    p_prep.add_argument("--mvn", default=None, help="Maven binary (default: [toolchain].mvn, else discovered)")
    p_prep.add_argument("--m2-repo", default=None, help="answer-free Maven repository (default: [toolchain].m2_repo, else discovered)")
    add_config_args(p_prep)
    p_prep.set_defaults(func=_cmd_prepare_task)

    p_assign = sub.add_parser("assign", help="Group mined candidates and emit a committed AssignmentManifest")
    p_assign.add_argument("--candidates", required=True)
    p_assign.add_argument("--secret-file", required=True)
    p_assign.add_argument("--protocol-id", required=True, help="the protocol the manifest belongs to")
    p_assign.add_argument("--presentation", default="hard", choices=["easy", "hard"])
    p_assign.add_argument("--min-block-size", type=int, default=None,
                          help="minimum tasks per block (default: core.assignment.assign_splits')")
    p_assign.add_argument("--custody-mode", default="detective")
    p_assign.add_argument("--out", default=None)
    p_assign.set_defaults(func=_cmd_assign)

    p_store = sub.add_parser("verify-store", help="Verify P3 integrity of a KnowledgeStore directory")
    p_store.add_argument("--root", required=True)
    p_store.set_defaults(func=_cmd_verify_store)

    p_fp = sub.add_parser("fingerprint", help="Compute deterministic workspace source fingerprint (P14)")
    p_fp.add_argument("--workspace", required=True)
    p_fp.set_defaults(func=_cmd_fingerprint)

    p_an = sub.add_parser("analyze", help="Run Stage 3 B1 deterministic ContrastReport analyzer over runs JSON")
    p_an.add_argument("--runs-json", required=True)
    p_an.set_defaults(func=_cmd_analyze)

    p_leak = sub.add_parser("audit-leakage", help="Run §8.8 leakage audit (canaries, naive contrast, identifier overlap)")
    p_leak.add_argument("--root", required=True)
    p_leak.add_argument("--scope", required=True)
    p_leak.add_argument("--tasks-json", required=True)
    p_leak.add_argument("--arm", default=LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE.value)
    p_leak.add_argument("--canary", action="append", default=[])
    p_leak.set_defaults(func=_cmd_audit_leakage)

    p_lid = sub.add_parser("lid", help="Option D LID input composition and trajectory similarity inspection")
    p_lid.add_argument("--captures-jsonl", default=None)
    p_lid.add_argument("--text-a", default=None)
    p_lid.add_argument("--text-b", default=None)
    p_lid.set_defaults(func=_cmd_lid)

    p_dc = sub.add_parser("daily-capture", help="P1: Capture one completed OpenCode session with weekly split assignment")
    p_dc.add_argument("--project", required=True)
    p_dc.add_argument("--session-id", required=True)
    p_dc.add_argument("--jsonl", required=True)
    p_dc.add_argument("--store-root", required=True)
    p_dc.add_argument("--capture-root", required=True)
    p_dc.add_argument("--secret-file", required=True)
    p_dc.set_defaults(func=_cmd_daily_capture)

    p_di = sub.add_parser("daily-inject", help="P1: Prepare reversible daily-memory injection file")
    p_di.add_argument("--project", required=True)
    p_di.add_argument("--store-root", required=True)
    p_di.add_argument("--brief", required=True)
    p_di.add_argument("--out", required=True)
    p_di.add_argument("--top-k", type=int, default=5)
    p_di.set_defaults(func=_cmd_daily_inject)

    p_pilot = sub.add_parser(
        "pilot",
        help="Bounded LIVE pilot (provider spend!): calibration + H2-adapted with B1/B2/B3 under a USD cap",
    )
    p_pilot.add_argument("--task", action="append", required=True, help="Prepared task bundle dir (repeatable)")
    p_pilot.add_argument("--h2-task-index", type=int, default=0)
    p_pilot.add_argument("--variant", action="append", default=None, help="Executor variant(s) to calibrate")
    p_pilot.add_argument("--calibration-runs", type=int, default=1)
    p_pilot.add_argument("--base-runs", type=int, default=2)
    p_pilot.add_argument("--max-rounds", type=int, default=1)
    p_pilot.add_argument("--cap-usd", type=float, default=25.0)
    p_pilot.add_argument("--margin-usd", type=float, default=3.0)
    p_pilot.add_argument("--rollout-timeout", type=int, default=1500)
    p_pilot.add_argument("--presentation", default="hard", choices=["easy", "hard"])
    p_pilot.add_argument("--no-code-faithful", action="store_true")
    p_pilot.add_argument("--calibrate-only", action="store_true")
    p_pilot.add_argument("--dry-run", action="store_true", help="Zero-spend: every model call answered by replay")
    p_pilot.add_argument("--config", default=None, help="configuration file (default: the package evoh.toml)")
    p_pilot.add_argument("--out-dir", required=True)
    p_pilot.set_defaults(func=_cmd_pilot)

    p_screen = sub.add_parser("screen-tasks", help="Semantic task screen: flag hidden tests a symptom brief cannot satisfy")
    p_screen.add_argument("--tasks-dir", required=True)
    p_screen.set_defaults(func=_cmd_screen_tasks)

    p_study = sub.add_parser(
        "author-study",
        help="LIVE (provider spend!): compare improver-author models on screened tasks with same-facts and ablation comparators",
    )
    p_study.add_argument("--task", action="append", default=None, help="Task bundle dir (repeatable)")
    p_study.add_argument("--tasks-dir", default=None, help="Use every screen-eligible task in this registry dir")
    p_study.add_argument("--only", action="append", default=None, help="Restrict to these task ids")
    p_study.add_argument("--n-tasks", type=int, default=3)
    p_study.add_argument("--author", action="append", default=None,
                         help="name=provider/model#variant (adds or overrides an arm; default arms: the configured "
                              "improver_author and selector roles)")
    p_study.add_argument("--only-authors", action="store_true", help="use only the --author arms")
    p_study.add_argument("--judge", default=None,
                         help="judge and splitter model (default: the first judge-panel model no author shares a family with)")
    p_study.add_argument("--variant", action="append", default=None, help="Executor variants to calibrate")
    p_study.add_argument("--executor-variant", default=None, help="Fix the executor variant instead of choosing it")
    p_study.add_argument("--replicates", type=int, default=2)
    p_study.add_argument("--ablation-runs", type=int, default=2)
    p_study.add_argument("--cap-usd", type=float, default=50.0)
    p_study.add_argument("--margin-usd", type=float, default=3.0)
    p_study.add_argument("--rollout-timeout", type=int, default=1500)
    p_study.add_argument("--workers", type=int, default=4)
    p_study.add_argument("--lean", action="store_true", help="Skip the Kimi judge and the facts/procedure ablations")
    p_study.add_argument("--min-task-budget", type=float, default=13.0, help="Do not start a task with less USD left")
    p_study.add_argument("--dry-run", action="store_true", help="Zero-spend: every model call answered by replay")
    add_config_args(p_study)
    p_study.add_argument("--out-dir", required=True)
    p_study.set_defaults(func=_cmd_author_study)

    p_sbs = sub.add_parser(
        "scoreboard-snapshot",
        help="Write the development scoreboard (DEV only) and its registry to --out-dir",
    )
    p_sbs.add_argument("--phase", default="current")
    p_sbs.add_argument("--out-dir", required=True)
    p_sbs.add_argument("--registry-root", action="append", default=None,
                       help="recorded study root to ingest (repeatable; default: [paths].registry_roots)")
    p_sbs.add_argument("--manifest", default=None, help="frozen manifest (default: the first of [paths].manifests)")
    add_config_args(p_sbs)
    p_sbs.set_defaults(func=_cmd_scoreboard_snapshot)

    p_fdt = sub.add_parser(
        "forced-dev-tasks",
        help="Build/check forced-DEV bundles (VEK, frontier, composed), the addendum and assessor reports (zero spend)",
    )
    p_fdt.add_argument(
        "action", choices=["build-vek", "check-vek", "build-composed", "write-addendum", "frontier-agreement"]
    )
    p_fdt.add_argument("--out-dir", default=None,
                       help="bundle root (build-vek, build-composed) or report directory (check-vek, frontier-agreement)")
    p_fdt.add_argument("--vek-source", default=None, help="build-vek: the recorded VEK calibration the bundles are built from")
    p_fdt.add_argument("--vek-bundles", default=None, help="check-vek, write-addendum: the built VEK bundle root")
    p_fdt.add_argument("--pairs", default=None, help="build-composed: pairs file (evoh-b.composed_pairs/v1)")
    p_fdt.add_argument("--tasks-root", default=None, help="build-composed: root of the single-fault constituent bundles")
    p_fdt.add_argument("--composed-root", default=None, help="write-addendum: the composed bundle root")
    p_fdt.add_argument("--frontier-root", default=None, help="write-addendum, frontier-agreement: capability-frontier tasks")
    p_fdt.add_argument("--con1-grader-dir", default=None, help="CON1 grader directory (default: task_spec's)")
    p_fdt.add_argument("--addendum", default=None, help="write-addendum: the addendum file to write")
    p_fdt.add_argument("--addendum-id", default=None, help="write-addendum: the addendum's id")
    p_fdt.set_defaults(func=_cmd_forced_dev_tasks)

    from .daily_cli import add_daily_commands
    from .dispatch_cli import add_dispatch_commands
    from .scheduler import add_scheduler_commands
    from .recommend_cli import add_recommend_commands, add_gate_commands
    from .evoh_b_cli import add_evoh_b_commands
    from .p_studies import add_study_commands
    from .t1_calibration import add_calibration_commands
    from .eval_cli import add_eval_commands
    from .pool_cli import add_pool_commands
    from .lid_eval_cli import add_lid_eval_commands

    add_daily_commands(sub)
    add_dispatch_commands(sub)
    add_scheduler_commands(sub)
    add_recommend_commands(sub)
    add_gate_commands(sub)
    add_evoh_b_commands(sub)
    add_study_commands(sub)
    add_calibration_commands(sub)
    add_eval_commands(sub)
    add_pool_commands(sub)
    add_lid_eval_commands(sub)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
