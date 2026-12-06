"""Unified CLI entrypoint (`evoh`) for EvoH Prototype A (Foundation Stages 0–2 + Option B Stages 3–5)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time

from .assignment import TaskCandidate, assign_splits, group_tasks
from .b1_analyzer import DeterministicDiffAnalyzer, EvidenceBundle
from .b2_library import LibraryArm, StreamTaskSpec, run_leakage_audit
from .config import resolve_config
from .daily_memory import capture_daily_session, prepare_daily_injection
from .gateway import DEFAULT_OPENCODE_BIN, DEFAULT_PLUGIN_DIR
from .lid_telemetry import analyze_input_composition, simlib_tokenize, weighted_jaccard_similarity
from .mining import mine_git_candidates
from .records import SplitKind
from .signals import workspace_source_fingerprint
from .store import KnowledgeStore
from .substrate_v2 import RunView
from .tasks import discover_java_toolchain, validate_and_prepare_java_task


def _opencode_version() -> str:
    proc = subprocess.run([str(DEFAULT_OPENCODE_BIN), "--version"], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _cmd_info(args: argparse.Namespace) -> int:
    repo_toml = Path(args.config) if args.config else Path(__file__).resolve().parents[1] / "evoh.toml"
    cfg = resolve_config(repo_path=repo_toml if repo_toml.is_file() else None)
    print(
        json.dumps(
            {
                "prototype": "evoh-a-option-b-stages-0-5",
                "opencode_binary": str(DEFAULT_OPENCODE_BIN),
                "opencode_version": _opencode_version(),
                "plugin_dir": str(DEFAULT_PLUGIN_DIR),
                "config_digest": cfg.digest(),
                "roles": {k: v.canonical for k, v in sorted(cfg.roles.items())},
                "judge_panel": [m.canonical for m in cfg.judge_panel],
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
    manifest = assign_splits(
        groups,
        secret,
        protocol_id=args.protocol_id,
        custody_mode=args.custody_mode,
        min_tasks_per_block=args.min_block_size,
    )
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
        toolchain=discover_java_toolchain(),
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

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    root = Path(args.out_dir) if args.out_dir else (
        Path(__file__).resolve().parents[3] / "work" / "evoh-a-pilot" / stamp
    )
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
        repo_config=Path(args.config) if args.config else Path(__file__).resolve().parents[1] / "evoh.toml",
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
    """Opus vs Sol as improver author on screened tasks, with comparators (LIVE spend unless --dry-run)."""
    from .author_study import DEFAULT_AUTHORS, StudyConfig, run_author_study
    from .task_screen import screen_registry

    bundles = [Path(p) for p in (args.task or [])]
    if args.tasks_dir:
        eligible = {r.task_id for r in screen_registry(Path(args.tasks_dir)) if r.eligible}
        bundles += [Path(args.tasks_dir) / t for t in sorted(eligible)]
    if not bundles:
        raise SystemExit("no task bundles (use --task or --tasks-dir)")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    root = Path(args.out_dir) if args.out_dir else (
        Path(__file__).resolve().parents[3] / "work" / "evoh-a-pilot" / f"author-study-{stamp}"
    )
    authors = dict(DEFAULT_AUTHORS)
    for item in args.author or []:
        name, _, ref = item.partition("=")
        authors[name] = ref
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
        repo_config=Path(args.config) if args.config else Path(__file__).resolve().parents[1] / "evoh.toml",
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


def main(argv: list[str] | None = None) -> int:
    import sys

    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in[:1] == ["sidecar"]:
        # The plugin's sidecar takes its own options; argparse cannot pass `--` options through.
        from .sidecar import main_sidecar

        return main_sidecar(args_in[1:])
    argv = args_in
    parser = argparse.ArgumentParser(
        prog="evoh", description="EvoH Prototype A (Stages 0–6 + Parallel Track P1–P3) CLI"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Show resolved config, OpenCode v2.4.4 version, and plugin path")
    p_info.add_argument("--config", default=None, help="Optional path to evoh.toml")
    p_info.set_defaults(func=_cmd_info)

    p_mine = sub.add_parser("mine", help="Mine Java task candidates from a local Git repository")
    p_mine.add_argument("--repo", required=True)
    p_mine.add_argument("--name", required=True)
    p_mine.add_argument("--since", default="2024-01-01")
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
    p_prep.add_argument("--since", default="2024-01-01", help="Only mine commits after this date (git --since)")
    p_prep.add_argument("--limit", type=int, default=20, help="Maximum number of mined candidate commits")
    p_prep.add_argument(
        "--target", type=int, default=1, help="Stop once the registry holds N validated tasks (existing ones count)"
    )
    p_prep.add_argument("--flake-reruns", type=int, default=3)
    p_prep.add_argument("--timeout-s", type=float, default=240.0, help="Per Maven validation run")
    p_prep.add_argument(
        "--retry-rejected", action="store_true", help="Re-validate tasks rejected by the current validator version"
    )
    p_prep.set_defaults(func=_cmd_prepare_task)
    p_prep.add_argument("--only", action="append", default=None, help="Restrict to task id or SHA prefix (repeatable)")

    p_assign = sub.add_parser("assign", help="Group mined candidates and emit a committed AssignmentManifest")
    p_assign.add_argument("--candidates", required=True)
    p_assign.add_argument("--secret-file", required=True)
    p_assign.add_argument("--protocol-id", default="evoh-a-proto-v1")
    p_assign.add_argument("--presentation", default="hard", choices=["easy", "hard"])
    p_assign.add_argument("--min-block-size", type=int, default=15)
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
    p_pilot.add_argument("--config", default=None)
    p_pilot.add_argument("--out-dir", default=None)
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
    p_study.add_argument("--author", action="append", default=None, help="name=provider/model#variant (overrides defaults)")
    p_study.add_argument("--judge", default="github-copilot/kimi-k3#max")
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
    p_study.add_argument("--config", default=None)
    p_study.add_argument("--out-dir", default=None)
    p_study.set_defaults(func=_cmd_author_study)

    from .daily_cli import add_daily_commands
    from .p_studies import add_study_commands
    from .t1_calibration import add_calibration_commands

    add_daily_commands(sub)
    add_study_commands(sub)
    add_calibration_commands(sub)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
