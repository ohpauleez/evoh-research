"""Implementation-phase live checks that are not part of a stream run (design §4).

`evoh live-check c10` is the Phase 6 L2 check of B-6: real executor runs on one DEV task, each with a
harness tree whose only component is a C10 policy, through the production launcher (kernel sandbox, policy
frozen from the tree, T0, hidden evaluation, a journaled ledger and spend guard). Per run it reports the C10
decisions (accept / continuation / invalid_delivery), the continuations used, T0, the graded outcome and the
cost. `--mock` runs the same path against the local mock model (zero spend).

`evoh live-check c11` drives the C11 call states on real executor runs; its scenarios (program arguments, the
planted pointer) come from a spec file (`--spec`, schema `evoh-b.c11_spec/v1`) kept with the study.
`evoh live-check improver-reflect` re-runs production B2 reflection on a recorded stream task.

Every check names its task and task bundle directory explicitly (`--task`, `--tasks-dir`), routes the task
through the configured frozen manifest (`[paths].manifests`) and takes models and observable-unit ledger caps
from the configuration (`--config`; `[budget.stream]` per task, `[budget.defaults]` for one reflection).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping

from . import harness_tree as HT
from . import recursion_v2 as R
from .study_spec import (SpecError, add_config_args, add_spec_arg, config_from_args, load_spec, public_view, require,
                         toolchain_from_config)

# Policy variants: `compile` is usually satisfied by the executor's own work (accept path); the full module
# suite usually is not run unprompted (continuation path, then accept or invalid_delivery).
C10_VARIANTS: dict[str, dict[str, Any]] = {
    "compile": {"required_checks": [{"kind": "compile"}], "max_continuations": 1},
    "module_tests": {"required_checks": [{"kind": "compile"}, {"kind": "module_tests"}], "max_continuations": 1},
}
C11_SPEC_SCHEMA = "evoh-b.c11_spec/v1"


def _load_dev_task(args: argparse.Namespace, cfg: Any) -> Any:
    """The `--task` bundle under `--tasks-dir`, routed as DEV by the configured manifest (`PreparedJavaTask`)."""
    from .evoh_b_cli import load_stream_tasks
    from .p_assign import configured_manifests
    from .tasks import PreparedJavaTask

    manifest, addenda = configured_manifests(cfg)
    route = {"manifest": manifest, "addenda": list(addenda)} if manifest is not None else {}
    tasks = load_stream_tasks(Path(args.tasks_dir), only=[args.task], **route)
    if [t.task_id for t in tasks] != [args.task]:
        raise SystemExit(f"{args.task} is not a DEV Maven task bundle in {args.tasks_dir}")
    return PreparedJavaTask.load(Path(tasks[0].payload["bundle"]))


def task_ledger_units(cfg: Any) -> Any:
    """Observable-unit cap of one task's runs: the configuration's `[budget.stream]` per-task units."""
    from .ledger import ObservableUnits

    b = dict(cfg.budget_stream)
    return ObservableUnits(requests=int(b["requests_per_task"]), max_output_tokens=int(b["output_tokens_per_task"]),
                           wall_seconds=float(b["wall_seconds_per_task"]))


def _executor(cfg: Any, variant: str | None) -> Any:
    """The executor role, with `variant` (default: the configuration's `[stream].executor_variant`; '' keeps the role's)."""
    from .config import ModelRef

    model = cfg.roles["executor"]
    v = variant if variant is not None else str(cfg.section("stream").get("executor_variant") or "")
    return ModelRef(provider_id=model.provider_id, model_id=model.model_id, variant=v) if v else model


def run_c10_check(args: argparse.Namespace) -> dict[str, Any]:
    from .config import ModelRef
    from .evo_runner import graded_outcome
    from .evoh_b_cli import _ZeroSpendResponder
    from .launcher import JavaOpencodeLauncher, ensure_outside_repo_workspace_root
    from .ledger import BudgetLedger
    from .pilot import SpendGuard
    from .records import SplitKind
    from .substrate_v2 import OpencodeV2Substrate

    cfg = config_from_args(args)
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    task = _load_dev_task(args, cfg)
    variants = [v for v in args.variant] if args.variant else list(C10_VARIANTS)
    unknown = sorted(set(variants) - set(C10_VARIANTS))
    if unknown:
        raise SystemExit(f"unknown C10 variants {unknown}; known: {sorted(C10_VARIANTS)}")

    model = cfg.roles["executor"]
    mock = None
    providers = None
    if args.mock:
        from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider

        mock = MockProvider(_ZeroSpendResponder()).start()
        providers = mock.provider_config()
        model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
    else:
        model = _executor(cfg, args.executor_variant)
    cap = task_ledger_units(cfg)
    journal = out / "ledger.jsonl"
    ledger = BudgetLedger.load(journal, cap) if journal.is_file() else BudgetLedger(cap, journal_path=journal)
    guard = SpendGuard(ledger, cap_usd=args.cap_usd, margin_usd=args.margin_usd)
    report: dict[str, Any] = {"task_id": args.task, "executor": model.canonical, "mode": "mock" if args.mock else "live",
                              "cap_usd": args.cap_usd, "runs": []}
    try:
        ws_root = ensure_outside_repo_workspace_root(out / "ws")
        launcher = JavaOpencodeLauncher(
            task=task, task_brief=Path(task.brief_hard_path).read_text(encoding="utf-8"), model=model, ledger=ledger,
            toolchain=toolchain_from_config(cfg), plugin_mode="record", seed_copilot=not args.mock, custom_providers=providers,
            split=SplitKind.DEV, evaluate_hidden=True, step_cap=args.step_cap, wall_timeout_s=args.rollout_timeout,
            workspace_root=ws_root, baseline_cache_dir=ws_root / "t0_baseline", hidden_log_dir=ws_root / "hidden_eval_logs",
            c10_enabled=True, task_kind="maven", allow_subagents=True,
        )
        launcher.ensure_baseline()
        substrate = OpencodeV2Substrate(launcher=launcher, staging_root=out / "staging", surface=HT.EVOH_B_SURFACE)
        for name in variants:
            tree = {"policies/c10_work.json": json.dumps(C10_VARIANTS[name], indent=1) + "\n"}
            rv = R._roll(substrate, task_id=args.task, label=name, tree=tree, runs_root=out / "runs",
                         timeout=args.rollout_timeout, hooks=R.RecursionHooks(before_unit=guard), allow_subagents=True,
                         run_prefix="c10-")
            report["runs"].append({
                "variant": name, "policy": C10_VARIANTS[name], "run_id": rv.run_id, "run_dir": str(rv.run_dir),
                "error": rv.error, "delivered": rv.delivered, "t0_passed": rv.t0_mandatory_passed,
                "graded_outcome": graded_outcome(launcher, rv), "cost_usd": rv.cost_usd, "c10": dict(rv.c10 or {}),
            })
    finally:
        if mock is not None:
            mock.stop()
        report["spent_usd"] = guard.spent()
        report["ledger"] = ledger.summary()
        ledger.close()
        (out / "c10_check_report.json").write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return report


def _cmd_c10(args: argparse.Namespace) -> int:
    report = run_c10_check(args)
    print(json.dumps({"spent_usd": report["spent_usd"], "runs": [
        {k: r[k] for k in ("variant", "run_id", "error", "t0_passed", "graded_outcome", "cost_usd")}
        | {"c10_decision": (r["c10"] or {}).get("decision"), "continuations_used": (r["c10"] or {}).get("continuations_used")}
        for r in report["runs"]]}, indent=2, sort_keys=True, default=str))
    return 0 if all(not r["error"] for r in report["runs"]) else 1


def _task_args(p: Any) -> None:
    p.add_argument("--task", required=True, help="DEV task id (its bundle is <tasks-dir>/<task>)")
    p.add_argument("--tasks-dir", required=True, help="directory of prepared task bundles")


def add_live_check_commands(sub: Any) -> None:
    p = sub.add_parser("live-check", help="Implementation-phase live checks (LIVE provider spend unless --mock)")
    lsub = p.add_subparsers(dest="check", required=True)
    c = lsub.add_parser("c10", help="Phase 6 L2: C10 bounded revision on real executor runs")
    c.add_argument("--out-dir", required=True)
    _task_args(c)
    c.add_argument("--variant", action="append", choices=sorted(C10_VARIANTS), help="policy variants to run (default: all)")
    c.add_argument("--cap-usd", type=float, default=5.0)
    c.add_argument("--margin-usd", type=float, default=0.5)
    c.add_argument("--executor-variant", default=None,
                   help="executor variant (default: the configuration's [stream].executor_variant; '' keeps the role's)")
    c.add_argument("--step-cap", type=int, default=128)
    c.add_argument("--rollout-timeout", type=int, default=1500)
    c.add_argument("--mock", action="store_true", help="zero spend: the local mock model behind real OpenCode and Maven")
    add_config_args(c)
    c.set_defaults(func=_cmd_c10)
    c11 = lsub.add_parser("c11", help="C11 call-state matrix on real executor runs, scenarios from a spec file "
                                      "(e.g. accepted, abstained, oracle_rejected, refused)")
    add_spec_arg(c11, f"{C11_SPEC_SCHEMA}: program, scenarios, planted pointer")
    c11.add_argument("--out-dir", required=True)
    _task_args(c11)
    c11.add_argument("--scenario", action="append", help="scenarios to run (default: every scenario of the spec)")
    c11.add_argument("--cap-usd", type=float, default=2.0)
    c11.add_argument("--margin-usd", type=float, default=0.3)
    c11.add_argument("--executor-variant", default=None,
                     help="executor variant (default: the configuration's [stream].executor_variant; '' keeps the role's)")
    c11.add_argument("--step-cap", type=int, default=128)
    c11.add_argument("--rollout-timeout", type=int, default=1500)
    c11.add_argument("--mock", action="store_true", help="zero spend: a scripted mock executor behind real OpenCode and the sidecar")
    add_config_args(c11)
    c11.set_defaults(func=_cmd_c11)
    ir = lsub.add_parser("improver-reflect", help="production B2 reflection re-run on a recorded stream task (live reflector "
                                                  "unless --mock); writes an improver seed for `evoh stream --seed-improver`")
    ir.add_argument("--source-stream", required=True)
    ir.add_argument("--block", required=True)
    ir.add_argument("--out-dir", required=True)
    _task_args(ir)
    ir.add_argument("--task-type", default=None,
                    help="the lesson's task type (default: the staged record's `task_type`)")
    ir.add_argument("--cap-usd", type=float, default=0.5)
    ir.add_argument("--margin-usd", type=float, default=0.1)
    ir.add_argument("--mock", action="store_true", help="zero spend: the local mock model answers as the reflector")
    add_config_args(ir)
    ir.set_defaults(func=_cmd_improver_reflect)
    from .b1_l3 import add_b1_l3_parser

    add_b1_l3_parser(lsub)
    from .opus_replay import add_opus_replay_parser

    add_opus_replay_parser(lsub)


# ── C11 call-state matrix ────────────────────────────────────────────────────────────────────────

_PLANT_ANCHOR = '    for e in entries:\n        e.pop("_body", None)\n'


def plant_code(plant: Mapping[str, Any], maven_module: str | None) -> str:
    """The planted lines of `oracle_rejected`: a fabricated entry point in a file that is not in the workspace.

    Its path is `<maven module>/<path_in_module>` (just `path_in_module` for a single-module build)."""
    rel = str(require(plant, "path_in_module")).strip("/")
    path = f"{maven_module.strip('/')}/{rel}" if maven_module else rel
    line = int(plant.get("line") or 1)
    cls = str(plant.get("class_name") or Path(rel).stem)
    fallback = str(plant.get("method_fallback") or "missing")
    return (
        '    # PLANTED (live-check c11, oracle_rejected): a fabricated entry the kernel oracle must reject.\n'
        f'    entries.append({{"file": "{path}", "line": {line},\n'
        f'                    "class_name": "{cls}", "method": method or "{fallback}", "modifiers": "public", "params": "",\n'
        f'                    "relation": "overload", "pointer": "{path}:{line}"}})\n'
    )


@dataclass(frozen=True)
class C11Spec:
    """The scenarios of a C11 call-state matrix (`--spec`). Each scenario drives one state of the C11 call state
    machine on a real executor run: the executor is told, as an instrumented check, to call the program once with
    fixed arguments, then to continue the task."""

    program: str
    scenarios: Mapping[str, Mapping[str, Any]]
    plant: Mapping[str, Any]
    source: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> "C11Spec":
        spec = load_spec(path, C11_SPEC_SCHEMA)
        scenarios = require(spec, "scenarios")
        for name, sc in scenarios.items():
            if sc.get("program") not in ("seed", "planted") or not sc.get("expect") or not isinstance(sc.get("args"), Mapping):
                raise SpecError(f"{path}: scenario {name!r} needs `expect`, `args` and `program` seed|planted")
        if any(sc["program"] == "planted" for sc in scenarios.values()):
            require(require(spec, "plant"), "path_in_module")
        return cls(program=str(require(spec, "program")), scenarios={str(k): dict(v) for k, v in scenarios.items()},
                   plant=dict(spec.get("plant") or {}), source=str(spec["_spec_path"]), raw=public_view(spec))


def c11_nudge(args: Mapping[str, Any], program: str) -> str:
    return ("Before you edit any file, call the `evoh_program` tool exactly once with "
            f'{{"name": "{program}", "args": {json.dumps(dict(args), sort_keys=True)}}}. '
            "This is an instrumented check of the tool: use exactly these arguments and read its result (it may "
            "abstain or report an unverified result), then continue the task normally.\n")


def c11_tree(spec: C11Spec, name: str, *, maven_module: str | None) -> dict[str, str]:
    from .programs import SEED_PROGRAMS_DIR

    sc = spec.scenarios[name]
    tree = {"systemprompt.md": c11_nudge(sc["args"], spec.program)}
    if sc["program"] == "planted":
        src = SEED_PROGRAMS_DIR / spec.program
        code = (src / "program.py").read_text(encoding="utf-8")
        if _PLANT_ANCHOR not in code:
            raise RuntimeError("seed program changed: the planted-pointer anchor is gone")
        tree[f"programs/{spec.program}/program.py"] = code.replace(_PLANT_ANCHOR, plant_code(spec.plant, maven_module) + _PLANT_ANCHOR, 1)
        tree[f"programs/{spec.program}/PROGRAM.md"] = (src / "PROGRAM.md").read_text(encoding="utf-8")
    return tree


class _C11MockResponder:
    """`--mock`: the executor calls the program once with the scenario's arguments, then finishes; program
    sub-calls (no tools offered) get `OVERLOAD`."""

    def __init__(self, args: Mapping[str, Any], program: str) -> None:
        self.args = dict(args)
        self.program = program

    def __call__(self, body: Mapping[str, Any]) -> Any:
        from .mock_provider import Step

        if not body.get("tools"):
            return Step("text", "OVERLOAD")
        names = {(t.get("function") or t).get("name") for t in body.get("tools") or ()}
        called = any(m.get("role") == "tool" for m in body.get("messages") or ())
        if "evoh_program" in names and not called:
            return Step("tool", tool="evoh_program", args={"name": self.program, "args": self.args})
        return Step("text", "Done (mock).")


def c11_observed_state(session: Mapping[str, Any]) -> dict[str, Any]:
    """The C11 states a run's sidecar session record shows."""
    calls = list(session.get("program_calls") or ())
    return {
        "listed": [p.get("name") for p in session.get("programs_listed") or ()],
        "listed_sources": sorted({str(p.get("source")) for p in session.get("programs_listed") or ()}),
        "calls": len(calls),
        "accepted": sum(1 for c in calls if c.get("accepted") and not c.get("abstained")),
        "abstained": sum(1 for c in calls if c.get("abstained") and not c.get("oracle_rejected")),
        "oracle_rejected": sum(1 for c in calls if c.get("oracle_rejected")),
        "refused": sum(1 for c in calls if int(c.get("refused_sub_calls") or 0) > 0),
        "failed": sum(1 for c in calls if not c.get("executed_ok", c.get("ok"))),
        "sub_calls": sum(int(c.get("sub_calls") or 0) for c in calls),
        "sub_calls_dispatched": sum(max(0, int(c.get("sub_calls") or 0) - int(c.get("refused_sub_calls") or 0)) for c in calls),
        "sub_call_models": sorted({str(c.get("sub_call_model")) for c in calls if c.get("sub_call_model")}),
        "oracle_checked_sub_calls": sum(1 for c in calls for s in c.get("subcall_checks") or () if s.get("oracle_passed") is not None),
        "oracle_passed_sub_calls": sum(1 for c in calls for s in c.get("subcall_checks") or () if s.get("oracle_passed")),
        "program_sources": sorted({str(c.get("source")) for c in calls}),
        "program_errors": list(session.get("program_errors") or ()),
    }


def run_c11_check(args: argparse.Namespace) -> dict[str, Any]:
    from .config import ModelRef
    from .evo_runner import EVOH_CMD, graded_outcome
    from .launcher import JavaOpencodeLauncher, ensure_outside_repo_workspace_root
    from .ledger import BudgetLedger
    from .lid_telemetry import subcall_checks_from_program_calls
    from .p_studies import _sidecar_session
    from .pilot import SpendGuard
    from .records import SplitKind
    from .sidecar import SubcallBudget, collect_subcall_costs
    from .substrate_v2 import OpencodeV2Substrate

    spec = C11Spec.load(args.spec)
    cfg = config_from_args(args)
    names = list(args.scenario) if args.scenario else list(spec.scenarios)
    unknown = sorted(set(names) - set(spec.scenarios))
    if unknown:
        raise SystemExit(f"unknown C11 scenarios {unknown}; the spec defines {sorted(spec.scenarios)}")
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    task = _load_dev_task(args, cfg)
    sub_model = cfg.roles["program_sub"]
    model = cfg.roles["executor"] if args.mock else _executor(cfg, args.executor_variant)
    cap = task_ledger_units(cfg)
    journal = out / "ledger.jsonl"
    ledger = BudgetLedger.load(journal, cap) if journal.is_file() else BudgetLedger(cap, journal_path=journal)
    guard = SpendGuard(ledger, cap_usd=args.cap_usd, margin_usd=args.margin_usd)
    report: dict[str, Any] = {"task_id": args.task, "mode": "mock" if args.mock else "live", "cap_usd": args.cap_usd,
                              "spec": spec.source, "runs": []}
    ws_root = ensure_outside_repo_workspace_root(out / "ws")
    toolchain = toolchain_from_config(cfg)
    try:
        for name in names:
            sc = spec.scenarios[name]
            mock = None
            providers = None
            exec_model, prog_model = model, sub_model
            if args.mock:
                from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider

                mock = MockProvider(_C11MockResponder(sc["args"], spec.program)).start()
                providers = mock.provider_config()
                exec_model = prog_model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
            try:
                def base_options(run_dir: Path) -> dict[str, Any]:
                    return {"features": True, "evohCommand": str(EVOH_CMD), "dataRoot": str(Path(run_dir).resolve() / "evoh"),
                            "secretPath": str(ws_root / "secret"), "persist": True}

                def settings_fn(run_dir: Path, install: Any, sc: Mapping[str, Any] = sc, pm: ModelRef = prog_model) -> dict[str, Any]:
                    s: dict[str, Any] = {"profile": "stock+programs", "c12": True, "program_sub_model": pm.canonical}
                    if sc["program"] == "seed":
                        s["seed_programs"] = True
                    return s

                launcher = JavaOpencodeLauncher(
                    task=task, task_brief=Path(task.brief_hard_path).read_text(encoding="utf-8"), model=exec_model, ledger=ledger,
                    toolchain=toolchain, plugin_mode="record", seed_copilot=not args.mock, custom_providers=providers,
                    split=SplitKind.DEV, evaluate_hidden=True, step_cap=args.step_cap, wall_timeout_s=args.rollout_timeout,
                    workspace_root=ws_root, baseline_cache_dir=ws_root / "t0_baseline", hidden_log_dir=ws_root / "hidden_eval_logs",
                    plugin_options_extra=base_options, executor_settings_fn=settings_fn, c10_enabled=False, task_kind="maven",
                    allow_subagents=True, subcall_budget=SubcallBudget(**sc.get("budget", {})),
                )
                launcher.ensure_baseline()
                substrate = OpencodeV2Substrate(launcher=launcher, staging_root=out / "staging" / name, surface=HT.EVOH_B_SURFACE)
                rv = R._roll(substrate, task_id=args.task, label=name, tree=c11_tree(spec, name, maven_module=task.maven_module),
                             runs_root=out / "runs",
                             timeout=args.rollout_timeout, hooks=R.RecursionHooks(before_unit=guard), allow_subagents=True,
                             run_prefix="c11-")
            finally:
                if mock is not None:
                    mock.stop()
            session = _sidecar_session(Path(rv.run_dir))
            state = c11_observed_state(session)
            env_path = Path(rv.run_dir) / "subcall_envelope.json"
            envelope = json.loads(env_path.read_text(encoding="utf-8")) if env_path.is_file() else {}
            checks = subcall_checks_from_program_calls(session.get("program_calls") or ())
            report["runs"].append({
                "scenario": name, "expect": sc["expect"], "observed": state.get(sc["expect"], 0) > 0, "state": state,
                "run_id": rv.run_id, "run_dir": str(rv.run_dir), "error": rv.error, "t0_passed": rv.t0_mandatory_passed,
                "graded_outcome": graded_outcome(launcher, rv), "cost_usd": rv.cost_usd,
                "envelope": {"forced": envelope.get("forced"), "settlement": envelope.get("settlement")},
                "subcalls": collect_subcall_costs(Path(rv.run_dir) / "evoh"),
                "lid_b_checks": len(checks), "lid_b_oracle_passed": sum(1 for c in checks if c.oracle_passed),
            })
    finally:
        report["spent_usd"] = guard.spent()
        report["ledger"] = ledger.summary()
        ledger.close()
        (out / "c11_check_report.json").write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return report


def _cmd_c11(args: argparse.Namespace) -> int:
    report = run_c11_check(args)
    print(json.dumps({"spent_usd": report["spent_usd"], "runs": [
        {"scenario": r["scenario"], "expect": r["expect"], "observed": r["observed"], "error": r["error"],
         "calls": r["state"]["calls"], "listed": r["state"]["listed_sources"], "sub_calls": r["state"]["sub_calls"],
         "lid_b_checks": r["lid_b_checks"], "settlement": (r["envelope"].get("settlement") or {}).get("state"),
         "graded_outcome": r["graded_outcome"], "cost_usd": r["cost_usd"]}
        for r in report["runs"]]}, indent=2, sort_keys=True, default=str))
    return 0 if all(r["observed"] and not r["error"] for r in report["runs"]) else 1


# ── improver lifecycle: reflection on recorded evidence ─────────────────────────────────────────


class _ReflectMockResponder:
    """`--mock`: the reflector answers with a fixed lesson."""

    def __call__(self, body: Mapping[str, Any]) -> Any:
        from .mock_provider import Step

        return Step("text", json.dumps({"cue": "A hidden-test compile error names a missing member (mock).",
                                        "procedure": "Decide the member's visibility from the repository's tests before adding it (mock).",
                                        "suggested_op": "add"}))


def _recorded_reflector_prompt(work: Path, component: str) -> str | None:
    """The reflector prompt the live run sent for `component` (from the task's role-gateway captures), if recorded.

    Reads the capture log plain or in its archived form (`.xz`, `core/artifacts.py`)."""
    from .artifacts import read_artifact_text, resolve_artifact

    cap = work / "role_gateway" / "state" / "captures" / "gateway-captures.jsonl"
    if resolve_artifact(cap) is None:
        return None
    for line in read_artifact_text(cap).splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("kind") != "http.request" or row.get("bodyTruncated"):
            continue
        try:
            body = json.loads(row.get("bodyText") or "{}")
        except json.JSONDecodeError:
            continue
        for msg in body.get("input") or body.get("messages") or ():
            for part in msg.get("content") or () if isinstance(msg.get("content"), list) else ():
                text = str(part.get("text") or "")
                if text.startswith("TASK=") and f" EDIT={component}\n" in text:
                    return text
    return None


def rebuild_reflection_inputs(src: Path, blk: str, task_id: str, *, store_dir: Path, tasks_dir: Path | None = None) -> dict[str, Any]:
    """Recompute content-bound B2 inputs from recorded outcomes (never re-endorse path-only rows).

    `row_matches_recorded` remains an audit comparison, not a requirement: old recordings used
    pre-composition attribution rows, whereas current reflection must describe the selected diffs.
    """
    from .b1_analyzer import apply_ablation_results, plan_component_ablations, selected_intervention_report
    from .block_stream import BlockSnapshot
    from .records import ContrastReport, EvidenceClass, InterventionRecord, SelectionRecord, TaskFact
    from .store import KnowledgeStore

    src = Path(src)
    staged = json.loads((src / "blocks" / blk / "staging" / f"{task_id}.json").read_text(encoding="utf-8"))
    tele = staged["telemetry"]
    work = src / "blocks" / blk / "work" / task_id / f"attempt-{int(tele.get('attempt') or 1)}"
    summ = json.loads((work / "h2" / "summary.json").read_text(encoding="utf-8"))
    snap = BlockSnapshot.from_dict(json.loads((src / "blocks" / blk / "snapshot.json").read_text(encoding="utf-8")))
    parent = str(staged["parent_decision"]["action"])
    if parent not in snap.archive_trees:
        raise SystemExit(f"{task_id}: the parent {parent!r} is not an archive tree of {blk}'s snapshot")
    chosen = tele.get("selected_tree") or staged.get("derived_source_tree") or (staged.get("derived_candidate") or {}).get("source_tree")
    if not chosen:
        raise SystemExit(f"{task_id}: the chosen tree is not recorded (no derived candidate)")
    base_tree, chosen_tree = dict(snap.archive_trees[parent]), dict(chosen)

    recorded_interventions = [InterventionRecord(**{**d, "cited_pointers": tuple(d.get("cited_pointers") or ())})
                              for d in summ["interventions"]]
    recorded_report = tele.get("intervention_report")
    if recorded_report is not None:
        post = ContrastReport.from_dict(recorded_report)
        interventions = [InterventionRecord(**{**d, "cited_pointers": tuple(d.get("cited_pointers") or ())})
                         for d in tele.get("selected_interventions") or ()]
        if not interventions:
            raise ValueError("recorded content-bound intervention report is missing its selected diffs")
    else:
        post, interventions = selected_intervention_report(task_id, chosen_tree, base_tree)
    abl = {r["component"]: r for r in tele.get("ablations") or ()}
    specs = [sp for sp in plan_component_ablations(chosen_tree, base_tree, post.edit_rows,
                                                    interventions=interventions) if sp.component in abl]
    results = {sp.spec_id: {"unablated": list(abl[sp.component]["detail"]["unablated"]),
                            "ablated": list(abl[sp.component]["detail"]["ablated"]), "edit_ids": list(sp.edit_ids)} for sp in specs}
    # A modern report already records BOTH estimands and their exact execution scope. Never
    # reinterpret those outcomes under a new planner or a harmful-component-stripped source tree.
    report = apply_ablation_results(post, results, specs=specs) if results and recorded_report is None else post

    sel = summ["selections"][sorted(summ["selections"])[-1]]
    selection = SelectionRecord(selection_id=f"sel:{task_id}:{sel.get('tag')}", task_id=task_id, mode=str(sel.get("mode")),
                                pool_labels=(), eligible_labels=(), filtered_by_t0=(), chosen_label=str(sel.get("chosen_label")),
                                chosen_run_id=str(sel.get("chosen_run_id")), chosen_is_incumbent=bool(sel.get("chosen_is_base")),
                                id_map={}, decision_evidence=str(sel.get("why") or ""), committed_at=0.0)
    facts = [TaskFact(**{**d, "evidence_pointers": tuple(d.get("evidence_pointers") or ())}) for d in summ.get("task_facts") or ()]
    store = KnowledgeStore(Path(store_dir))
    registry = json.loads((work / "state_view" / "improver_store" / "pointers" / "registry.json").read_text(encoding="utf-8"))
    for pid, rec in sorted((registry.get("pointers") or {}).items()):
        if not store.has_pointer(pid):
            store.register_pointer(pid, kind=rec["kind"], evidence_class=EvidenceClass(rec["evidence_class"]))
    hidden = sorted(p for p in (registry.get("pointers") or {}) if p.startswith(f"sig:{selection.chosen_run_id}:hidden"))
    if hidden and recorded_report is None:
        from dataclasses import replace

        report = replace(report, edit_rows=tuple(replace(r, supporting_pointers=tuple(hidden)) for r in report.edit_rows))
    meta_p = Path(tasks_dir) / task_id / "task_meta.json" if tasks_dir is not None else None
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p is not None and meta_p.is_file() else {}
    parent_sha = meta.get("parent_sha")

    # The reflected component: the supported one (the live run sent it to the reflector).
    comp = next((r["component"] for r in tele.get("ablations") or () if r.get("label") == "intervention-supported"), None)
    recorded = None
    if comp:
        for itv in recorded_interventions:
            if itv.component.startswith(comp) and (recorded := _recorded_reflector_prompt(work, itv.component)):
                break
    features: dict[str, Any] | None = None
    if recorded and "\nTASK_FEATURES=" in recorded:
        features = json.loads(recorded.split("\nTASK_FEATURES=", 1)[1].split("\n", 1)[0])
    # The task's repository: the one the live run sent, else the task bundle's (never guessed from the task id).
    repository = str((features or {}).get("repository") or staged.get("repository") or meta.get("repository") or "") or None
    if features is None:
        features = {"repository": repository, "failure_class": staged.get("failure_class"),
                    "band": staged.get("band"), "selected_outcome": str(staged.get("hidden_quality"))}
    sent_row = recorded.split("\nREPORT_ROW=", 1)[1].split("\nRELATED_ACTIVE_LESSONS:", 1)[0] if recorded else None

    def _strip_default_estimand(text: str) -> str:
        # Recordings before 2026-12-11 predate the explicit `"estimand": "leave-one-out"` field.
        return text.replace('"estimand": "leave-one-out", ', "")

    matched = sent_row is not None and (
        sent_row in {repr(r) for r in report.edit_rows}
        or sent_row in {_strip_default_estimand(repr(r)) for r in report.edit_rows}
    )
    return {"staged": staged, "snap": snap, "report": report, "specs": specs, "interventions": interventions, "selection": selection,
            "facts": facts, "store": store, "hidden": hidden, "parent_sha": parent_sha, "component": comp, "features": features,
            "repository": repository, "row_matches_recorded": matched}


def run_improver_reflect(args: argparse.Namespace) -> dict[str, Any]:
    """Re-run production B2 reflection (`reflect_on_task`) on one recorded stream task, with the current code.

    The inputs are rebuilt from the task's records: the B1 reports, interventions (whole diffs), selection and task
    facts (`h2/summary.json`), the leave-one-out ablations (staged telemetry, re-applied with
    `apply_ablation_results` to specs from `plan_component_ablations` over the chosen and parent trees), and the
    task's own improver pointer registry. Only the reflector role is called (live, or the mock). The rebuilt
    report row is compared with the row the live run sent. The lesson's domain and scope are the task's
    repository (from the recorded reflector prompt, else the task bundle); its task type is `--task-type`, else the
    staged record's. Writes `improver_seed.json` (staged-candidate format, for `evoh stream --seed-improver`)."""
    from .b2_library import reflect_on_task
    from .gateway import OpenCodeGatewayService
    from .ledger import BudgetLedger, ObservableUnits
    from .memory_backend import _candidate_to_dict
    from .pilot import SpendGuard
    from .records import SplitKind

    cfg = config_from_args(args)
    src, blk, task_id = Path(args.source_stream), args.block, args.task
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    inp = rebuild_reflection_inputs(src, blk, task_id, store_dir=out / "reflect_view", tasks_dir=Path(args.tasks_dir))
    staged, snap, store, features = inp["staged"], inp["snap"], inp["store"], inp["features"]
    repository = inp["repository"]
    if not repository:
        raise SystemExit(f"{task_id}: the task's repository is not recorded (no TASK_FEATURES in the recorded reflector "
                         f"prompt, no `repository` in the staged record or in {args.tasks_dir}/{task_id}/task_meta.json)")
    task_type = str(args.task_type or staged.get("task_type") or "")
    if not task_type:
        raise SystemExit(f"{task_id}: the staged record has no `task_type`; pass --task-type")
    roles = dict(cfg.roles)
    mock = None
    b = dict(cfg.budget_defaults)
    units = ObservableUnits(requests=int(b["max_requests"]), max_output_tokens=int(b["max_output_tokens"]),
                            wall_seconds=float(b["max_wall_seconds"]))
    ledger = BudgetLedger(units, journal_path=out / "ledger.jsonl")
    guard = SpendGuard(ledger, cap_usd=args.cap_usd, margin_usd=args.margin_usd)
    if args.mock:
        from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider
        from .config import ModelRef

        mock = MockProvider(_ReflectMockResponder()).start()
        model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
    else:
        model = roles["reflector"]
    try:
        svc = OpenCodeGatewayService(workspace_dir=out / "role_gateway" / "ws", state_root=out / "role_gateway" / "state", model=model,
                                     plugin_mode="record", seed_copilot=not args.mock,
                                     custom_providers=mock.provider_config() if mock else None,
                                     extra_permissions=({"action": "shell", "resource": "*", "effect": "deny"},
                                                        {"action": "edit", "resource": "*", "effect": "deny"}))
        with svc as client:
            client.ledger, client.before_call = ledger, guard
            res = reflect_on_task(
                task_id=task_id, group_id=str(staged["group_id"]), split=SplitKind.DEV, domain=repository,
                task_type=task_type, scope=f"{snap.improver_scope}/{repository}", report=inp["report"],
                selection=inp["selection"], interventions=inp["interventions"], task_facts=inp["facts"], store=store,
                snapshot=store.create_snapshot(as_of_time=snap.as_of_time, persist=False), executor_epoch=snap.infra_epoch,
                valid_from_commit=inp["parent_sha"], d_class_passed=float(staged.get("hidden_quality") or 0.0) >= 1.0,
                d_class_pointer_id=inp["hidden"][0] if inp["hidden"] else None, derived_under=(snap.infra_epoch, f"task:{task_id}"),
                reflector_client=client, reflector_model=model, task_features=features,
            )
    finally:
        if mock is not None:
            mock.stop()
    comp = inp["component"]
    cands = [{"candidate": _candidate_to_dict(c), "pointers": [[x.pointer_id, x.kind, x.evidence_class.value] for x in c.sources]}
             for c in res.candidates]
    seed = {"source": {"stream": str(src.resolve()), "block": blk, "task_id": task_id, "component": comp,
                       "reflector_model": model.canonical, "mode": "mock" if args.mock else "live"},
            "candidates": cands}
    (out / "improver_seed.json").write_text(json.dumps(seed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    rep = {"task_id": task_id, "component": comp, "ablation_specs": [sp.spec_id for sp in inp["specs"]],
           "row_matches_recorded": inp["row_matches_recorded"], "repository": repository, "task_type": task_type,
           "decisions": [dict(d) for d in res.decisions], "candidates": len(cands), "no_entry": res.no_entry,
           "reflector_model": model.canonical, "spent_usd": guard.spent()}
    (out / "improver_reflect_report.json").write_text(json.dumps(rep, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return rep


def _cmd_improver_reflect(args: argparse.Namespace) -> int:
    rep = run_improver_reflect(args)
    print(json.dumps(rep, indent=2, sort_keys=True, default=str))
    return 0 if rep["candidates"] else 1
