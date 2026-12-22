"""Q2a: harness-driven C11 program hooks (`work/evoh-b/lid-eval/pre-stage-b-plan.md` §2; `core/c11_hooks.py`).

Critical properties, each checked below and failing on the code before Q2a (no hooks policy, no `session.hooks`, no
`invoked_by`):

- H1 Only verified or abstaining output reaches the executor: an oracle-rejected answer, an execution error or an
  unverified result injects nothing (and its content appears in no request); a finish result is shown only for entry
  points the sub-model flagged. What is shown is recomputed by the kernel (the log's parse, the chosen kernel-listed
  candidate, the re-read declaration), never a program's own text, even an editor-written program's.
- H2 Caps are never exceeded: `max_per_run` program invocations per hook per run, also across a sidecar restart (the
  run journal); the injected block stays within `max_injected_chars` with C12 on (C12 cuts whole slots, logged) and off
  (the hook mechanism's own bound, logged).
- H3 Hooks never fire when disabled or absent: the forced `c11_hooks: false`, no policy, an invalid policy (refused
  whole), programs off, daily use.
- H4 The policy is frozen: read and validated at start-up and pinned; later edits of the delivered file (even across a
  restart) change nothing; the finish hook compares with the start state even after a restart.
- H5 Every invocation is recorded: program records carry `invoked_by`; invocations, skips (cap, no input), injections,
  omissions and clearings are hook events; per-run coverage counts executor and hook calls and their sub-calls.

Also: the one schema validator (tree validation, archive admission, runtime), the seed tree H0p and the genericity
screen, placement after the history (the system prompt is unchanged), the finish/C10 interaction (shown only in the
next turn, never an extra turn), the switches, and two real-OpenCode mock runs. Review round (2026-12-18): `h0p` and
`h0p-nohooks` differ only in the hooks; only the launcher's validated tree's policy runs; hook runs are bounded by the
episode's remaining wall time; a program and its hook entries are one component for ablation and stripping. Zero
provider spend: program results are fakes (`ProgramRuntime.execute` patched) except where the real sandbox runs the
seeds on a scripted mock model.
"""
from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Callable, Mapping, Sequence

import pytest

from core import c11_hooks as H
from core import harness_tree as HT
from core.archive import derive_generic_candidate, validate_generic_candidate_tree
from core.config import DEFAULT_MECHANISMS, identity_mechanisms
from core.programs import (
    SEED_PROGRAM_NAMES,
    SEED_PROGRAMS_DIR,
    ProgramResult,
    ProgramRuntime,
    load_program_from_tree,
    seed_program_tree,
)
from core.sidecar import SidecarApp, plan_subcall_envelope

PROTO = Path(__file__).resolve().parents[1]
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed")
SEED_HOOKS = json.loads(H.seed_c11_hooks_text())  # H0p's seed policy: the triage hook only (decision 2b)
TRIAGE, FINISH = "triage_on_test_failure", "entry_points_on_finish"
# The finish hook an editor may add (with a C10 policy); most finish tests deliver this editor-style policy.
FINISH_HOOK = {"name": FINISH, "program": "locate_entry_points", "trigger": "finish_requested", "max_per_run": 1}
BOTH_HOOKS = {**SEED_HOOKS, "hooks": [*SEED_HOOKS["hooks"], FINISH_HOOK]}

CALC = """package demo;

public class Calc {
  public int add(int a, int b) {
    return a - b;
  }
  public int add(long a, long b) {
    return (int) (a - b);
  }
}
"""
CALC_TEST = """package demo;

import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class CalcTest {
  @Test
  public void testAdd() {
    assertEquals(3, new Calc().add(1, 2));
  }
}
"""
LOG = """[INFO] Running demo.CalcTest
[ERROR] Tests run: 1, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 0.01 s <<< FAILURE! -- in demo.CalcTest
[ERROR] demo.CalcTest.testAdd -- Time elapsed: 0.003 s <<< FAILURE!
java.lang.AssertionError: expected:<3> but was:<-1>
\tat org.junit.Assert.fail(Assert.java:89)
\tat demo.Calc.add(Calc.java:5)
\tat demo.CalcTest.testAdd(CalcTest.java:9)

[ERROR] Failures:
[ERROR]   CalcTest.testAdd:9 expected:<3> but was:<-1>
[ERROR] Tests run: 1, Failures: 1, Errors: 0, Skipped: 0
[ERROR] BUILD FAILURE
"""
CALC_REL = "src/main/java/demo/Calc.java"
REJECTED_MARK = "REJECTED-CLAIM-7f3a"  # appears only in answers the oracle rejected
TRIAGE_OK = {
    "abstained": False, "summary": "1 failure record(s): 0 compiler error(s), 1 failing test(s).",
    "failures": [{"key": "test:demo.CalcTest#testAdd", "kind": "test", "category": "ASSERTION_FAILURE",
                  "exception": "java.lang.AssertionError",
                  "rule_fault_site": {"frame": "Calc.add", "pointer": f"{CALC_REL}:5"},
                  "test_frame": {"frame": "CalcTest.testAdd", "pointer": "src/test/java/demo/CalcTest.java:9"},
                  "lm_fault_site": {"frame": "Calc.add", "pointer": f"{CALC_REL}:5", "lm_call": 0}}],
    "pointers": [f"{CALC_REL}:5", "src/test/java/demo/CalcTest.java:9"],
}
TRIAGE_ABSTAIN = {"abstained": True, "reason": "no failure record in the log", "fallback": "read the log around [ERROR]",
                  "failures": [], "pointers": []}
TRIAGE_REJECTED = {**TRIAGE_OK, "summary": REJECTED_MARK}


def _locate(flag_long: str = "yes") -> dict[str, Any]:
    return {"abstained": False, "summary": "2 entry point(s) for demo.Calc.add",
            "entry_points": [
                {"file": CALC_REL, "line": 4, "class_name": "Calc", "method": "add", "params": "int a, int b",
                 "relation": "overload", "pointer": f"{CALC_REL}:4", "lm_same_change": "yes"},  # the edited method itself
                {"file": CALC_REL, "line": 7, "class_name": "Calc", "method": "add", "params": "long a, long b",
                 "relation": "overload", "pointer": f"{CALC_REL}:7", "lm_same_change": flag_long}],
            "pointers": [f"{CALC_REL}:4", f"{CALC_REL}:7"]}


# ── helpers ──────────────────────────────────────────────────────────────────────────────────


def _ws(root: Path, *, hooks: Any = BOTH_HOOKS, programs: tuple[str, ...] = SEED_PROGRAM_NAMES) -> Path:
    """A Maven-layout workspace with delivered seed programs and (unless None) a delivered hooks policy (default: the
    seed triage hook plus an editor's finish hook)."""
    ws = root / "ws"
    (ws / "src/main/java/demo").mkdir(parents=True)
    (ws / "src/test/java/demo").mkdir(parents=True)
    (ws / "pom.xml").write_text("<project/>\n")
    (ws / CALC_REL).write_text(CALC)
    (ws / "src/test/java/demo/CalcTest.java").write_text(CALC_TEST)
    for name in programs:
        dest = ws / ".evoh" / "programs" / name
        dest.mkdir(parents=True)
        for f in ("program.py", "PROGRAM.md"):
            shutil.copyfile(SEED_PROGRAMS_DIR / name / f, dest / f)
    if hooks is not None:
        pol = ws / ".evoh" / "policies" / "c11_hooks.json"
        pol.parent.mkdir(parents=True, exist_ok=True)
        pol.write_text(hooks if isinstance(hooks, str) else json.dumps(hooks))
    return ws


def _delivered_sha(ws: Path) -> str:
    """What the launcher passes as `c11_hooks_sha256`: the digest of the tree's (here: the delivered) hooks policy."""
    pol = ws / H.DELIVERED_C11_HOOKS_REL
    if not pol.is_file():
        return ""
    try:
        doc = json.loads(pol.read_text())
    except json.JSONDecodeError:
        return "unparseable"
    return H.policy_sha256(doc) if isinstance(doc, Mapping) else "unparseable"


def _app(ws: Path, data: Path, *, forced: Mapping[str, Any] | None = None, plugin_call: Any = None,
         clock: Callable[[], float] | None = None) -> SidecarApp:
    """A controlled-run sidecar with what the launcher adds: C10 runs for the run (`c10_active`, by default) and the
    validated tree's hooks digest (`c11_hooks_sha256`, unless given)."""
    f = {"profile": "stock+programs", "persist": True, "c10_active": True} if forced is None else dict(forced)
    if f and "c11_hooks_sha256" not in f:
        f["c11_hooks_sha256"] = _delivered_sha(ws)
    return SidecarApp(directory=ws, data_root=data, secret_path=data.parent / "secret", forced=f or None,
                      plugin_call=plugin_call, **({"clock": clock} if clock is not None else {}))


class FakeRuntime:
    """`ProgramRuntime.execute` replaced: each call returns `results[program]()` (a kind and an output)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, results: Mapping[str, Callable[[], tuple[Any, ...]]]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.results = dict(results)
        fake = self

        def execute(_rt: Any, spec: Any, *, args: Mapping[str, Any], workspace_root: Path, bridge: Any,
                    rollout_id: str | None = None, files: Any = None, locality: str = "bounded",
                    saved_outputs: Any = None) -> ProgramResult:
            fake.calls.append({"program": spec.name, "args": dict(args), "rollout_id": rollout_id,
                               "saved_outputs": list(saved_outputs or ()), "timeout_s": spec.limits.timeout_s})
            got = fake.results[spec.name]()
            kind, output = got[0], got[1]
            if kind == "raise":
                raise RuntimeError("worker crashed")
            res = _result(spec, kind, output)
            return dataclasses.replace(res, subcall_checks=tuple(got[2])) if len(got) > 2 else res

        monkeypatch.setattr(ProgramRuntime, "execute", execute)


def _result(spec: Any, kind: str, output: Any) -> ProgramResult:
    ptrs = tuple(output.get("pointers") or ()) if isinstance(output, Mapping) else ()
    return ProgramResult(
        program_name=spec.name, program_hash=spec.content_hash, ok=kind != "error", abstained=kind == "abstained",
        output=None if kind == "error" else output, pointers=ptrs,
        verified_pointers=ptrs if kind == "verified" else (), invalid_pointers=ptrs if kind == "rejected" else (),
        sub_calls_used=1, wall_s=0.01, error="worker failed" if kind == "error" else "",
        oracle_verified=True if kind == "verified" else (None if kind == "abstained" else False),
        oracle_kind=spec.contract.oracle if spec.contract else "", accepted=kind in ("verified", "abstained"),
        subcall_counts={"subcalls_dispatched": 1, "subcalls_answered": 1, "subcalls_refused": 0})


def _observe(app: SidecarApp, sid: str, n: int, *, exit_code: int = 1, output: str = LOG,
             command: str = "mvn -o -q test") -> dict[str, Any]:
    return app.handle("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:{n}", "tool": "bash", "status": "completed",
                                          "input": {"command": command}, "output": output, "metadata": {"exit": exit_code}})


def _render(app: SidecarApp, sid: str, turn: int) -> dict[str, Any]:
    return app.handle("session.render", {"sessionID": sid, "turn": turn, "firstUserText": "fix the failing test" if turn == 1 else ""})


def _tail(res: Mapping[str, Any]) -> str:
    return "\n".join(b["text"] for b in res["blocks"] if b["placement"] == "tail")


def _system(res: Mapping[str, Any]) -> list[str]:
    return [b["text"] for b in res["blocks"] if b["placement"] != "tail"]


def _record(data: Path, sid: str = "s1") -> dict[str, Any]:
    return json.loads(next(data.glob(f"repos/*/sessions/{sid}.json")).read_text())


def _events(data: Path, sid: str = "s1") -> list[tuple[str, str, str]]:
    return [(e["hook"], e["event"], str(e.get("outcome") or e.get("reason") or "")) for e in _record(data, sid)["hook_events"]]


def _fail_and_run(app: SidecarApp, sid: str, n: int) -> dict[str, Any]:
    obs = _observe(app, sid, n)
    assert obs.get("hooksPending") == 1, obs
    return app.handle("session.hooks", {"sessionID": sid, "event": "observed"})


def _edit_calc(ws: Path) -> None:
    (ws / CALC_REL).write_text(CALC.replace("return a - b;", "return a + b;"))


# The finish hook's arguments after `_edit_calc`: the edited overload named with its parameter types.
FINISH_ARGS = {"class_name": "demo.Calc", "method_name": "add(int, int)", "same_change": True}


# ── schema: one validator ────────────────────────────────────────────────────────────────────


def _inputs() -> dict[str, Any]:
    return H.tree_program_inputs(seed_program_tree())


def test_the_seed_policy_is_valid_and_the_schema_constant_is_importable() -> None:
    """Decision 2b: H0p's seed policy holds only the triage hook (the finish hook never ran there: H0p delivers no C10
    policy); the `finish_requested` trigger stays available to editors."""
    assert HT.C11_HOOKS_SCHEMA == H.C11_HOOKS_SCHEMA == "evoh.c11_hooks/v1" and HT.TREE_C11_HOOKS_REL == "policies/c11_hooks.json"
    assert H.validate_c11_hooks_policy(SEED_HOOKS, programs=_inputs()) == []
    pol = H.c11_hooks_policy_from_doc(SEED_HOOKS, programs=_inputs())
    assert [(h.name, h.program, h.trigger, h.max_per_run) for h in pol.hooks] == [(TRIAGE, "triage_build_log", "test_command_failed", 3)]
    assert pol.max_injected_chars == 4000 and set(H.TRIGGERS) == {"test_command_failed", "finish_requested"}
    assert H.validate_c11_hooks_policy(BOTH_HOOKS, programs=_inputs()) == []  # an editor may still add the finish hook
    assert H.enabled_triggers(seed_program_tree()) == {"test_command_failed"}


def _hook(**kw: Any) -> dict[str, Any]:
    return {"name": "h", "program": "triage_build_log", "trigger": "test_command_failed", "max_per_run": 2, **kw}


@pytest.mark.parametrize("doc, fragment", [
    ("not an object", "must be a JSON object"),
    ({**SEED_HOOKS, "schema": "evoh.c11_hooks/v2"}, "schema must be"),
    ({**SEED_HOOKS, "extra": 1}, "unknown key 'extra'"),
    ({**SEED_HOOKS, "hooks": {}}, "hooks must be a list"),
    ({**SEED_HOOKS, "max_injected_chars": 100}, "outside the kernel bounds"),
    ({**SEED_HOOKS, "max_injected_chars": 4000.0}, "max_injected_chars must be an integer"),
    ({**SEED_HOOKS, "hooks": [_hook(trigger="task_start")]}, "unknown trigger 'task_start'"),
    ({**SEED_HOOKS, "hooks": [_hook(), _hook(name="h2")]}, "one hook per trigger"),
    ({**SEED_HOOKS, "hooks": [_hook(), _hook(trigger="finish_requested", program="locate_entry_points", max_per_run=1)]},
     "duplicate hook name"),
    ({**SEED_HOOKS, "hooks": [_hook(name="Bad-Name")]}, "name must match"),
    ({**SEED_HOOKS, "hooks": [_hook(max_per_run=5)]}, "outside the kernel bounds [1, 4]"),
    ({**SEED_HOOKS, "hooks": [_hook(max_per_run=True)]}, "max_per_run must be an integer"),
    ({**SEED_HOOKS, "hooks": [_hook(enabled="yes")]}, "enabled must be a boolean"),
    ({**SEED_HOOKS, "hooks": [{k: v for k, v in _hook().items() if k != "max_per_run"}]}, "missing 'max_per_run'"),
    ({**SEED_HOOKS, "hooks": [_hook(interval=3)]}, "unknown key 'interval'"),
    ({**SEED_HOOKS, "hooks": [_hook(program="no_such_program")]}, "is not in the tree"),
    # A program that cannot take the trigger's inputs: locate needs class_name, a test failure offers only logs.
    ({**SEED_HOOKS, "hooks": [_hook(program="locate_entry_points")]}, "declares none of the trigger's inputs"),
    ({**SEED_HOOKS, "hooks": [_hook(program="locate_entry_points")]}, "requires input 'class_name'"),
    ({**SEED_HOOKS, "hooks": [_hook(trigger="finish_requested", program="decode_diagnostic", max_per_run=1)]},
     "requires input 'message'"),
])
def test_the_validator_rejects_every_out_of_schema_field(doc: Any, fragment: str) -> None:
    errs = H.validate_c11_hooks_policy(doc, programs=_inputs())
    assert any(fragment in e for e in errs), errs


def test_an_input_declared_with_another_type_is_rejected() -> None:
    inputs = {"p": [{"name": "log_text", "type": "int", "required": False}]}
    errs = H.validate_c11_hooks_policy({**SEED_HOOKS, "hooks": [_hook(program="p")]}, programs=inputs)
    assert any("declares 'log_text' as 'int'" in e for e in errs), errs


def test_a_test_failure_passes_one_log_and_never_omits_a_required_input() -> None:
    triage = _inputs()["triage_build_log"]
    saved = H.test_failure_offers(output=LOG, saved_outputs=["/x/saved"])
    observed = H.test_failure_offers(output=LOG, saved_outputs=[])
    assert H.program_args("test_command_failed", saved, triage) == {"log_path": "/x/saved"}
    assert H.program_args("test_command_failed", observed, triage) == {"log_text": LOG}
    needs_text = [{"name": "log_path", "type": "path", "required": False}, {"name": "log_text", "type": "string", "required": True}]
    assert H.program_args("test_command_failed", saved, needs_text) == {"log_path": "/x/saved", "log_text": LOG}
    needs_path = [{"name": "log_path", "type": "path", "required": True}, {"name": "log_text", "type": "string", "required": False}]
    args = H.program_args("test_command_failed", observed, needs_path)
    assert args == {"log_text": LOG} and H.missing_required(needs_path, args) == ["log_path"]
    # A finish request names the edited overload by its parameter types and asks for the same-change question.
    target = H.EditedMethod(CALC_REL, 4, "demo.Calc", "Calc", "add", "body", "int a, int b")
    assert H.program_args("finish_requested", H.finish_offers(target), _inputs()["locate_entry_points"]) == FINISH_ARGS
    generic = H.EditedMethod("a/B.java", 9, "p.B", "B", "toJson", "body", "@Nullable Map<String, List<X>> src, final Appendable... out")
    assert H.finish_offers(generic)["method_name"] == "toJson(Map, Appendable...)"
    assert H.param_types("String s[], java.lang.Object o, T value") == ["String[]", "Object", "T"]


def test_parameter_types_name_the_overload_the_locate_seed_compares_with(tmp_path: Path) -> None:
    """Differential against the seed program's own reading of `method_name(types)`: the hook's form selects the edited
    overload's declaration as the same-change target (the second `add`, not the first in file order)."""
    tree = seed_program_tree()
    ns: dict[str, Any] = {}
    exec(compile(tree["programs/locate_entry_points/program.py"], "locate_program", "exec"), ns)  # noqa: S102 - the seed itself
    if "_target_args" not in ns:
        pytest.skip("the locate seed does not read parameter types")
    edited = H.EditedMethod(CALC_REL, 7, "demo.Calc", "Calc", "add", "body", "long a, long b")
    cls, method, params = ns["_target_args"](H.finish_offers(edited))
    assert (cls, method) == ("demo.Calc", "add") and params is not None
    decl_types = [ns["_param_types"](p) for p in ("int a, int b", "long a, long b")]
    assert [ns["_params_match"](d, params) for d in decl_types] == [False, True]


def test_tree_validation_archive_admission_and_the_sidecar_share_the_validator(tmp_path: Path) -> None:
    """H3: an invalid policy fails tree validation and archive admission with the validator's message, and the sidecar
    refuses it as a whole (no hook ever runs)."""
    bad = {**SEED_HOOKS, "hooks": [_hook(program="locate_entry_points")]}
    tree = {**seed_program_tree(), HT.TREE_C11_HOOKS_REL: json.dumps(bad)}
    with pytest.raises(ValueError, match="policies/c11_hooks.json: hooks\\[0\\]: program 'locate_entry_points'"):
        HT.validate_tree(HT.EVOH_B_SURFACE, tree)
    assert any("policies/c11_hooks.json: hooks[0]" in e for e in validate_generic_candidate_tree(tree))
    assert HT.is_allowed_path(HT.EVOH_B_SURFACE, HT.TREE_C11_HOOKS_REL) and not HT.is_allowed_path(HT.OPENCODE_V2_SURFACE, HT.TREE_C11_HOOKS_REL)
    app = _app(_ws(tmp_path, hooks=bad), tmp_path / "d")
    view = app._hooks_view()
    assert view["source"] == "refused" and view["enabled"] is False and any("class_name" in e for e in view["errors"])
    assert app.handle("session.open", {"sessionID": "s1"})["hookTriggers"] == []
    # Unreadable JSON is refused too.
    app2 = _app(_ws(tmp_path / "x", hooks="{not json"), tmp_path / "d2")
    assert app2._hooks_view()["source"] == "refused" and "unreadable" in app2._hooks_view()["errors"][0]


# ── the seed tree H0p, the genericity screen and ablation ────────────────────────────────────


def test_h0p_is_the_seed_programs_plus_the_hooks_policy() -> None:
    tree = seed_program_tree()
    assert tree[HT.TREE_C11_HOOKS_REL] == (PROTO / "policies" / "c11_hooks.json").read_text()
    assert {k for k in tree if not k.startswith("programs/")} == {HT.TREE_C11_HOOKS_REL}
    census = HT.validate_tree(HT.EVOH_B_SURFACE, dict(tree))
    assert census["programs"] == 4 and census["policies"] == 1 and validate_generic_candidate_tree(dict(tree)) == []
    # A subset of the seeds carries no hooks policy unless asked; `hooks=False` gives the programs alone.
    assert HT.TREE_C11_HOOKS_REL not in seed_program_tree(["triage_build_log"])
    assert HT.TREE_C11_HOOKS_REL not in seed_program_tree(hooks=False)
    assert HT.TREE_C11_HOOKS_REL in seed_program_tree(["triage_build_log", "locate_entry_points"], hooks=True)
    # Envelope sizing: 3 triage runs x triage's max_sub_calls (12 since Q1); H0p has no finish hook (decision 2b).
    def subs(name: str) -> int:
        return load_program_from_tree(tree, name).limits.max_sub_calls

    assert H.hook_subcall_demand(tree) == H.hook_subcall_demand(tree, c10_active=False) == 3 * subs("triage_build_log") == 36
    assert H.hook_subcall_demand(seed_program_tree(hooks=False)) == 0
    with_finish = {**tree, HT.TREE_C11_HOOKS_REL: json.dumps(BOTH_HOOKS)}  # an editor's finish hook adds its own demand
    assert H.hook_subcall_demand(with_finish) == 36 + subs("locate_entry_points")


def test_the_genericity_screen_keeps_the_seed_hooks_file_and_screens_an_edited_copy() -> None:
    seeds = seed_program_tree()
    sent: list[set[str]] = []

    def splitter(files: dict[str, str]) -> list[dict[str, str]]:
        sent.append(set(files))
        return []

    # A token of the hooks file stands in for a task identifier: the same screen, the same identifiers, both trees.
    fix_ids = ["Calc", "max_per_run"]
    cand = derive_generic_candidate({**seeds, "guardrails.md": "- Reproduce the failure first.\n"}, fix_identifiers=fix_ids,
                                    splitter_fn=splitter, task_id="t1")
    assert HT.TREE_C11_HOOKS_REL in cand.screening["seed_program_files"]
    assert cand.generic_tree[HT.TREE_C11_HOOKS_REL] == seeds[HT.TREE_C11_HOOKS_REL] and cand.validation_errors == ()
    assert cand.rejection_reasons == () and all(HT.TREE_C11_HOOKS_REL not in s for s in sent)
    # An edited copy is screened like any structured file: the identifier check now sees its lines and rejects it.
    edited = json.loads(seeds[HT.TREE_C11_HOOKS_REL])
    edited["hooks"][0]["max_per_run"] = 2
    cand2 = derive_generic_candidate({**seeds, HT.TREE_C11_HOOKS_REL: json.dumps(edited, indent=1)}, fix_identifiers=fix_ids,
                                     splitter_fn=splitter, task_id="t1")
    assert HT.TREE_C11_HOOKS_REL not in cand2.screening["seed_program_files"]
    hits = [h for h in cand2.screening.get("code_identifier_hits", ()) if h["file"] == HT.TREE_C11_HOOKS_REL]
    assert hits and cand2.rejection_reasons, cand2.screening
    # The hooks file alone (no programs) is still recognised as the seed file (and fails validation as a tree).
    only = derive_generic_candidate({HT.TREE_C11_HOOKS_REL: seeds[HT.TREE_C11_HOOKS_REL]}, fix_identifiers=fix_ids,
                                    splitter_fn=splitter, task_id="t1")
    assert only.screening["seed_program_files"] == [HT.TREE_C11_HOOKS_REL]
    assert any("not in the tree" in e for e in only.validation_errors)


def test_the_hooks_policy_is_one_ablatable_component() -> None:
    from core.b1_analyzer import plan_component_ablations

    h0p = seed_program_tree()
    assert HT.component_key(HT.TREE_C11_HOOKS_REL) == HT.TREE_C11_HOOKS_REL
    # Leave-one-out of an added hooks file reverts to the parent without it: a valid, testable contrast.
    parent = seed_program_tree(hooks=False)
    specs = plan_component_ablations(h0p, parent, [])
    spec = next(s for s in specs if s.component == HT.TREE_C11_HOOKS_REL)
    assert spec.validation_errors == () and HT.TREE_C11_HOOKS_REL not in spec.ablated_tree
    # A tree that removes a program the policy names is invalid; ablations and strips repair the entry (below).
    no_triage = {k: v for k, v in h0p.items() if not k.startswith("programs/triage_build_log/")}
    with pytest.raises(ValueError, match="program 'triage_build_log' is not in the tree"):
        HT.validate_tree(HT.EVOH_B_SURFACE, no_triage)


def _child_with_hooked_program() -> tuple[dict[str, str], dict[str, str]]:
    """(child, parent): the child adds program `foo` (a triage copy) and points the triage hook at it."""
    parent = seed_program_tree()
    child = dict(parent)
    for f in ("program.py", "PROGRAM.md"):
        child[f"programs/foo/{f}"] = parent[f"programs/triage_build_log/{f}"]
    doc = json.loads(parent[HT.TREE_C11_HOOKS_REL])
    doc["hooks"][0]["program"] = "foo"
    child[HT.TREE_C11_HOOKS_REL] = json.dumps(doc, indent=2)
    assert H.validate_c11_hooks_in_tree(child) == []
    return child, parent


def test_ablating_a_hooked_program_takes_its_hook_entries_along(tmp_path: Path) -> None:
    """Review M3: a program and the hook entries naming it are one component. Leave-one-out of the hooked program `foo`
    reverts its hook entry to the base tree's entry for the trigger (the tree stays valid and testable; the policy is a
    logged auxiliary path with a note); before, the contrast was 'structurally untestable'. The policy's own contrast
    is never repaired."""
    from core.b1_analyzer import plan_component_ablations

    child, parent = _child_with_hooked_program()
    specs = {s.component: s for s in plan_component_ablations(child, parent, [])}
    foo = specs["programs/foo"]
    assert foo.validation_errors == () and H.validate_c11_hooks_in_tree(foo.ablated_tree) == []
    assert foo.ablated_tree[HT.TREE_C11_HOOKS_REL] == parent[HT.TREE_C11_HOOKS_REL]  # the base's entry, verbatim
    assert foo.auxiliary_paths == (HT.TREE_C11_HOOKS_REL,)
    assert [(n["hook"], n["action"], n["to_program"]) for n in foo.auxiliary_notes] == [(TRIAGE, "reverted", "triage_build_log")]
    assert foo.to_dict()["auxiliary_notes"][0]["reason"] == "program 'foo' is not in the tree"
    assert specs[HT.TREE_C11_HOOKS_REL].validation_errors == () and specs[HT.TREE_C11_HOOKS_REL].auxiliary_notes == ()
    # Without a base entry for the trigger the entry is dropped (the base has no hooks policy at all).
    bare = seed_program_tree(hooks=False)
    spec = next(s for s in plan_component_ablations(child, bare, []) if s.component == "programs/foo")
    assert spec.validation_errors == () and [n["action"] for n in spec.auxiliary_notes] == ["dropped"]
    assert json.loads(spec.ablated_tree[HT.TREE_C11_HOOKS_REL])["hooks"] == []  # a valid policy without hooks


def test_stripping_a_hooked_program_keeps_the_candidate_valid_and_records_the_repair() -> None:
    """Review M3: `strip_harmful_components(..., ["programs/foo"])` used to leave a policy naming a missing program (the
    candidate was then rejected); the entry now goes back to the parent's, and the repair is recorded."""
    from core.archive import strip_harmful_components

    child, parent = _child_with_hooked_program()
    repairs: list[dict[str, Any]] = []
    stripped, comps = strip_harmful_components(child, parent, ["programs/foo"], repairs=repairs)
    assert comps == ["programs/foo"] and "programs/foo/program.py" not in stripped
    assert stripped[HT.TREE_C11_HOOKS_REL] == parent[HT.TREE_C11_HOOKS_REL]
    assert validate_generic_candidate_tree(stripped) == []
    HT.validate_tree(HT.EVOH_B_SURFACE, stripped)
    assert [(r["hook"], r["program"], r["action"]) for r in repairs] == [(TRIAGE, "foo", "reverted")]
    # Nothing to repair: nothing recorded, the policy untouched.
    again: list[dict[str, Any]] = []
    assert strip_harmful_components(child, parent, ["programs/decode_diagnostic"], repairs=again)[0] == child and again == []


# ── H3: never fires when disabled or absent ──────────────────────────────────────────────────


@pytest.mark.parametrize("case", ["forced_off", "no_policy", "programs_off", "daily", "invalid"])
def test_hooks_never_fire_when_disabled_or_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK), "locate_entry_points": lambda: ("verified", _locate())})
    hooks: Any = SEED_HOOKS
    forced: dict[str, Any] | None = {"profile": "stock+programs", "persist": True}
    if case == "forced_off":
        forced["c11_hooks"] = False
    elif case == "no_policy":
        hooks = None
    elif case == "programs_off":
        forced["profile"] = "evoh-views"
    elif case == "daily":
        forced = {}
    else:
        hooks = {**SEED_HOOKS, "max_injected_chars": 10}
    ws = _ws(tmp_path, hooks=hooks)
    app = _app(ws, tmp_path / "d", forced=forced)
    assert app.handle("session.open", {"sessionID": "s1"})["hookTriggers"] == []
    _render(app, "s1", 1)
    obs = _observe(app, "s1", 1)
    assert not obs.get("hooksPending")
    _edit_calc(ws)
    for event in ("observed", "finish_requested"):
        assert app.handle("session.hooks", {"sessionID": "s1", "event": event}) == {"active": False, "ran": [], "harnessGeneration": 0}
    assert rt.calls == [] and "EvoH program hooks" not in _tail(_render(app, "s1", 2))
    view = app._hooks_view()
    assert view["enabled"] is False and view["source"] == {"forced_off": "disabled", "no_policy": "absent", "programs_off": "inactive",
                                                          "daily": "inactive", "invalid": "refused"}[case]
    assert not list((tmp_path / "d").glob(f"repos/*/{H.HOOKS_BASELINE}"))  # no start-state snapshot either
    if case != "daily":
        rec = _record(tmp_path / "d")
        assert rec["hook_events"] == [] and rec["program_coverage"]["hook_calls"] == 0


def test_a_non_boolean_c11_hooks_setting_is_refused_at_startup(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="c11_hooks"):
        _app(_ws(tmp_path), tmp_path / "d", forced={"profile": "stock+programs", "c11_hooks": "false"})


# ── H1: only verified output reaches the executor ────────────────────────────────────────────


@pytest.mark.parametrize("kind, shown", [("verified", "first production frame Calc.add at src/main/java/demo/Calc.java:5"),
                                         ("abstained", None), ("rejected", None), ("error", None), ("raise", None)])
def test_a_test_failure_shows_only_verified_triage_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
                                                          shown: str | None) -> None:
    """Only a verified answer is shown. An abstention ("no answer") shows nothing either (decision 2a: 8 of 27 pilot-B
    hook calls had no answer and still injected a line), recorded as `no_answer`."""
    out = {"verified": TRIAGE_OK, "abstained": TRIAGE_ABSTAIN, "rejected": TRIAGE_REJECTED, "error": None, "raise": None}[kind]
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: (kind, out)})
    app = _app(_ws(tmp_path), tmp_path / "d")
    before = _render(app, "s1", 1)
    ran = _fail_and_run(app, "s1", 1)
    assert len(rt.calls) == 1 and rt.calls[0]["args"] == {"log_text": LOG}  # the observed output (nothing was saved)
    after = _render(app, "s1", 2)
    assert _system(after) == _system(before)  # nothing changes before the history (the cached prefix)
    tail = _tail(after)
    if shown is None:
        assert "EvoH program hooks" not in tail and REJECTED_MARK not in json.dumps(after)
        assert ran["ran"][0]["presented"] is False
        want = {"abstained": ("completed", "abstained"), "rejected": ("withheld", "oracle_rejected"),
                "error": ("withheld", "execution_error"), "raise": ("withheld", "error")}[kind]
        assert (TRIAGE, *want) in _events(tmp_path / "d")
        assert _record(tmp_path / "d")["hook_slots"] == {}
        if kind == "abstained":
            done = next(e for e in _record(tmp_path / "d")["hook_events"] if e["event"] == "completed")
            assert done["reason"] == "no_answer" and done["presented"] is False
    else:
        assert tail.startswith(H.HOOK_BLOCK_HEADER) and shown in tail and "`mvn -o -q test`" in tail
        assert [b["key"] for b in after["blocks"]][-1] == H.HOOK_BLOCK_KEY  # the last block, after the history
        assert "no failure record in the log" not in tail and "read the log around" not in tail  # never the program's text
    rec = _record(tmp_path / "d")
    assert REJECTED_MARK not in json.dumps(rec.get("hook_slots"))
    if kind != "raise":
        call = rec["program_calls"][0]
        assert call["invoked_by"] == f"hook:{TRIAGE}" and call["hook"] == TRIAGE and call["trigger"] == "test_command_failed"
        assert call["hook_inputs"] == {"source": "observed_output", "log_chars": len(LOG)}
        assert rec["applications"] == []  # the executor did not choose this call


def test_the_saved_full_output_is_the_triage_input_when_opencode_saved_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    saved = xdg / "opencode" / "tool-output" / "tool_1"
    saved.parent.mkdir(parents=True)
    saved.write_text(LOG)
    app = _app(_ws(tmp_path), tmp_path / "d")
    obs = app.handle("session.observe", {"sessionID": "s1", "eventID": "e1", "tool": "bash", "status": "completed",
                                         "input": {"command": "mvn -o -q test"}, "output": LOG[:200], "metadata": {"exit": 1},
                                         "savedOutputs": [str(saved)]})
    assert obs["hooksPending"] == 1
    app.handle("session.hooks", {"sessionID": "s1", "event": "observed"})
    assert rt.calls[0]["args"] == {"log_path": str(saved)} and str(saved) in rt.calls[0]["saved_outputs"]
    assert _record(tmp_path / "d")["program_calls"][0]["hook_inputs"] == {"source": "saved_output", "log_chars": 0}


PRIVATE_MARK = "PRIVATE-LABEL-91c2"
PRIVATE_ROWS = ({"oracle_kind": "build_fault_site", "item": PRIVATE_MARK, "model_answer": PRIVATE_MARK,
                 "rule_answer": PRIVATE_MARK, "test_id": PRIVATE_MARK, "linked": True, "oracle_passed": True},)


def test_subcall_check_rows_never_leave_the_session_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defence in depth: the check rows (kernel labels, the model's answers) stay in the session's `program_calls`;
    neither the `program.run` reply (the plugin forwards only `output`) nor a hook's injected block carries them."""
    FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK, PRIVATE_ROWS),
                              "locate_entry_points": lambda: ("verified", _locate(), PRIVATE_ROWS)})
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data)
    _render(app, "s1", 1)
    reply = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points", "args": {"class_name": "Calc"}})
    assert reply["accepted"] and "subcall_checks" not in reply and PRIVATE_MARK not in json.dumps(reply)
    _fail_and_run(app, "s1", 1)
    _edit_calc(ws)
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    rendered = _render(app, "s1", 2)
    assert "EvoH program hooks" in _tail(rendered) and PRIVATE_MARK not in json.dumps(rendered)
    rec = _record(data)
    assert PRIVATE_MARK not in json.dumps(rec["hook_slots"]) and PRIVATE_MARK not in json.dumps(rec["hook_events"])
    assert all(c["subcall_checks"] == [dict(r) for r in PRIVATE_ROWS] for c in rec["program_calls"])  # kept here


@pytest.mark.parametrize("kind, flag, shown", [("verified", "yes", True), ("verified", "no", True), ("abstained", "yes", False),
                                               ("rejected", "yes", False), ("error", "yes", False)])
def test_a_finish_request_shows_the_kernels_relations_never_the_same_change_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                 kind: str, flag: str, shown: bool) -> None:
    """A verified answer shows its related methods with the kernel's relations whatever the sub-model's same-change
    flag says (consistent with fix c: the flag is measured, never shown); the edited method itself never."""
    out = _locate(flag) if kind != "abstained" else {"abstained": True, "reason": "x", "entry_points": [], "pointers": []}
    if kind == "rejected":
        out = {**out, "summary": REJECTED_MARK}
    rt = FakeRuntime(monkeypatch, {"locate_entry_points": lambda: (kind, out)})
    ws = _ws(tmp_path)
    app = _app(ws, tmp_path / "d")
    _render(app, "s1", 1)
    _edit_calc(ws)
    ran = app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert rt.calls[0]["args"] == FINISH_ARGS
    assert ran["ran"][0]["presented"] is shown
    tail = _tail(_render(app, "s1", 2))  # the next turn (a C10 continuation)
    if shown:
        assert f"Calc.add(long, long) [overload] at {CALC_REL}:7" in tail and f"{CALC_REL}:4" not in tail
        assert "the kernel's relations and declarations; not a judgement that they need the same change" in tail
        assert "same change (sub-model" not in tail and "judged" not in tail and "lm_same_change" not in tail
    else:
        assert "EvoH program hooks" not in tail and REJECTED_MARK not in tail
    inputs = _record(tmp_path / "d")["program_calls"][0]["hook_inputs"] if kind != "error" else None
    if inputs is not None:
        assert inputs == {"class_name": "demo.Calc", "method_name": "add(int, int)", "file": CALC_REL, "line": 4, "change": "body"}


# Review (2026-12-18, H2): a hook block is built ONLY from values the kernel recomputes; the oracles check claims and
# pointers, not prose, and a hook may run an editor-written program whose sub-model text would otherwise be shown.
FREE = "FREE-TEXT-5e1d"  # an editor-written program's own words; must never reach the executor through a hook


def _add_program(ws: Path, name: str, py: str, md: str) -> None:
    dest = ws / ".evoh" / "programs" / name
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "program.py").write_text(py)
    (dest / "PROGRAM.md").write_text(md.replace("`flag_same_change`", f"`{name}`"))


def _editor_ws(root: Path, hooks: list[dict[str, Any]]) -> Path:
    """Seed programs plus editor-written copies (`my_triage`, `my_locate`: other names, same contracts) that the hooks
    run; the failing test's body also calls `Calc.reset`, a second kernel-listed fault-site candidate."""
    ws = _ws(root, hooks={**SEED_HOOKS, "hooks": hooks})
    for name, seed in (("my_triage", "triage_build_log"), ("my_locate", "locate_entry_points")):
        _add_program(ws, name, (SEED_PROGRAMS_DIR / seed / "program.py").read_text(), (SEED_PROGRAMS_DIR / seed / "PROGRAM.md").read_text())
    (ws / CALC_REL).write_text(CALC.replace("\n}\n", "\n  public void reset() {\n  }\n}\n"))
    test = ws / "src/test/java/demo/CalcTest.java"
    test.write_text(CALC_TEST.replace("add(1, 2));\n", "add(1, 2));\n    new Calc().reset();\n"))
    return ws


def test_a_hook_shows_kernel_values_only_never_an_editor_programs_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An editor-written triage program (same `build_log_triage` oracle) puts free text in every field; the hook block
    shows the kernel's parse of the log (record key, category, exception type, resolved frames) and the sub-model's
    fault site only as the kernel-listed candidate it chose (the kernel's site and pointer), never the program's
    words. Its abstention is a fixed line. Fails on the pre-review renderer, which showed the program's fields."""
    rec = {"key": "test:demo.CalcTest#testAdd", "kind": "test", "category": FREE, "test": FREE, "exception": FREE,
           "message": FREE, "location": FREE, "rule_fault_site": {"frame": FREE, "pointer": FREE},
           "test_frame": {"frame": FREE, "pointer": FREE}, "lm_fault_site": {"frame": "Calc.reset", "pointer": FREE, "lm_call": 0}}
    answer = {"abstained": False, "summary": FREE, "failures": [rec, {**rec, "key": FREE}],
              "defects": [{"id": FREE, "records": [FREE], "fault_site": {"frame": FREE, "pointer": FREE}}],
              "pointers": [f"{CALC_REL}:5"]}
    abstain = {"abstained": True, "reason": FREE, "fallback": FREE, "failures": [], "pointers": []}
    results = iter([("verified", answer), ("abstained", abstain)])
    FakeRuntime(monkeypatch, {"my_triage": lambda: next(results)})
    ws, data = _editor_ws(tmp_path, [{**SEED_HOOKS["hooks"][0], "program": "my_triage"}]), tmp_path / "d"
    app = _app(ws, data)
    _render(app, "s1", 1)
    _fail_and_run(app, "s1", 1)
    tail = _tail(_render(app, "s1", 2))
    assert FREE not in tail, tail
    reset = next(i for i, ln in enumerate((ws / CALC_REL).read_text().splitlines(), 1) if "void reset" in ln)
    for want in ("my_triage (hook `triage_on_test_failure`)", "1 new failure record(s) in the log",
                 "[ASSERTION_FAILURE] test:demo.CalcTest#testAdd: AssertionError",
                 f"first production frame Calc.add at {CALC_REL}:5", "test line src/test/java/demo/CalcTest.java:9",
                 f"sub-model fault site Calc.reset at {CALC_REL}:{reset} (its choice among 2 kernel-listed candidate(s))"):
        assert want in tail, (want, tail)
    _fail_and_run(app, "s1", 2)  # the same program abstains: nothing is shown, none of its words
    tail = _tail(_render(app, "s1", 3))
    assert FREE not in tail and "EvoH program hooks" not in tail
    assert FREE not in json.dumps(_record(data)["hook_slots"]) and FREE not in json.dumps(_record(data)["hook_events"])


def test_a_finish_hook_shows_the_kernels_declarations_never_an_editor_programs_text(tmp_path: Path,
                                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """An editor-written locate program (`java_entry_point` oracle) lists entries whose class, parameters, relation and
    summary are free text: the block names each listed method by the declaration the kernel re-parses at its verified
    pointer (owner, name, erased parameter types, kernel relation, declaration line); an entry naming no declaration
    there is dropped, and the edited method itself is never listed."""
    entries = [{"file": CALC_REL, "line": 7, "class_name": FREE, "method": "add", "params": FREE, "relation": "overload",
                "pointer": f"{CALC_REL}:7", "lm_same_change": "yes", "note": FREE},
               {"file": CALC_REL, "line": 7, "class_name": "Calc", "method": FREE, "params": "", "relation": "overload",
                "pointer": f"{CALC_REL}:7", "lm_same_change": "yes"},
               {"file": CALC_REL, "line": 4, "class_name": "Calc", "method": "add", "params": "int a, int b",
                "relation": "overload", "pointer": f"{CALC_REL}:4", "lm_same_change": "yes"}]
    out = {"abstained": False, "summary": FREE, "same_change_target": {"pointer": FREE}, "entry_points": entries,
           "pointers": [f"{CALC_REL}:7", f"{CALC_REL}:4"]}
    FakeRuntime(monkeypatch, {"my_locate": lambda: ("verified", out)})
    ws, data = _editor_ws(tmp_path, [{**FINISH_HOOK, "program": "my_locate"}]), tmp_path / "d"
    app = _app(ws, data)
    _render(app, "s1", 1)
    (ws / CALC_REL).write_text((ws / CALC_REL).read_text().replace("return a - b;", "return a + b;"))
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    tail = _tail(_render(app, "s1", 2))
    assert FREE not in tail, tail
    assert "my_locate (hook `entry_points_on_finish`) checked Calc.add(int, int)" in tail
    assert f"  - Calc.add(long, long) [overload] at {CALC_REL}:7" in tail and f"{CALC_REL}:4" not in tail
    assert ": 1 related method(s) (the kernel's relations" in tail


def test_an_oracle_without_a_kernel_view_shows_verified_lines_only_or_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An editor program checked by another oracle (`file_line`): at a test failure only the workspace lines the kernel
    verifies are shown (re-checked; an invalid one is dropped); at a finish request nothing is shown (recorded)."""
    log_md = FLAG_PROGRAM_MD.replace("- `class_name` (string, required): the class.\n- `method_name` (string, optional): the method, "
                                     "with its parameter types.", "- `log_text` (string, required): the build output.")
    log_md = log_md.replace("oracle: java_entry_point", "oracle: file_line")
    out = {"abstained": False, "summary": FREE, "entry_points": [{"pointer": f"{CALC_REL}:7", "lm_same_change": "yes", "method": "add"}],
           "pointers": [f"{CALC_REL}:5", "src/main/java/demo/Missing.java:1", f"{CALC_REL}:7"]}
    rt = FakeRuntime(monkeypatch, {"my_lines": lambda: ("verified", out), "my_flag": lambda: ("verified", out)})
    hooks = [{"name": "lines_on_failure", "program": "my_lines", "trigger": "test_command_failed", "max_per_run": 1},
             {"name": "flag_on_finish", "program": "my_flag", "trigger": "finish_requested", "max_per_run": 1}]
    ws = _ws(tmp_path, hooks={**SEED_HOOKS, "hooks": hooks})
    _add_program(ws, "my_lines", FLAG_PROGRAM_PY, log_md)
    _add_program(ws, "my_flag", FLAG_PROGRAM_PY, FLAG_PROGRAM_MD.replace("oracle: java_entry_point", "oracle: file_line"))
    data = tmp_path / "d"
    app = _app(ws, data)
    _render(app, "s1", 1)
    _fail_and_run(app, "s1", 1)
    _edit_calc(ws)
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert [c["program"] for c in rt.calls] == ["my_lines", "my_flag"]
    tail = _tail(_render(app, "s1", 2))
    assert FREE not in tail and "its answer passed the kernel check `file_line`" in tail
    assert f"  - {CALC_REL}:5" in tail and f"  - {CALC_REL}:7" in tail and "Missing.java" not in tail
    assert "flag_on_finish" not in tail
    assert ("flag_on_finish", "completed", "verified") in _events(data)
    done = [e for e in _record(data)["hook_events"] if e["hook"] == "flag_on_finish" and e["event"] == "completed"]
    assert done[0]["presented"] is False and "no kernel view" in done[0]["reason"]
    # The editor surface can say so: each trigger's `shows` line names the oracle its kernel view needs.
    assert all(f"`{H.KERNEL_VIEW_ORACLES[t]}`" in spec.shows for t, spec in H.TRIGGERS.items())


# ── H2: caps ─────────────────────────────────────────────────────────────────────────────────


def test_max_per_run_is_never_exceeded_even_across_a_sidecar_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data)
    for n in range(1, 4):
        _fail_and_run(app, "s1", n)
    assert len(rt.calls) == 3
    obs = _observe(app, "s1", 4)
    assert obs["hooksPending"] == 0 and len(rt.calls) == 3
    assert (TRIAGE, "skipped", "cap_reached") in _events(data)
    journal = H.read_hook_journal(next(data.glob("repos/*")) / H.HOOKS_JOURNAL)
    assert [r["n"] for r in journal if r["event"] == "invoked"] == [1, 2, 3]
    # A restarted sidecar rebuilds the count from the run journal: still no fourth run.
    app2 = _app(ws, data)
    assert app2._hooks_view()["invocations"][TRIAGE] == 3
    assert _observe(app2, "s1", 5)["hooksPending"] == 0
    app2.handle("session.hooks", {"sessionID": "s1", "event": "observed"})
    assert len(rt.calls) == 3
    # The journal is the authority even for a queued trigger: a cap reached between queueing and running skips it.
    app3 = _app(ws, tmp_path / "d3")
    _observe(app3, "s1", 1)
    with app3._hooks_lock:
        app3._hook_counts[TRIAGE] = 3
    assert app3.handle("session.hooks", {"sessionID": "s1", "event": "observed"})["ran"][0]["calls"] == []
    assert len(rt.calls) == 3 and (TRIAGE, "skipped", "cap_reached") in _events(tmp_path / "d3")


def _many_failures(n: int) -> tuple[dict[str, Any], str]:
    """A triage answer listing `n` failing tests, and the log it triaged (the hook shows the kernel's parse of it)."""
    rec = TRIAGE_OK["failures"][0]
    names = [f"testCase{i:03d}WithAVeryLongDescriptiveNameForPadding" for i in range(n)]
    log = "[INFO] Running demo.CalcTest\n" + "".join(
        f"[ERROR] demo.CalcTest.{m} -- Time elapsed: 0.003 s <<< FAILURE!\njava.lang.AssertionError: expected:<3> but was:<-1>\n"
        "\tat demo.Calc.add(Calc.java:5)\n\tat demo.CalcTest.testAdd(CalcTest.java:9)\n\n" for m in names) + (
        f"[ERROR] Tests run: {n}, Failures: {n}, Errors: 0, Skipped: 0\n[ERROR] BUILD FAILURE\n")
    return {**TRIAGE_OK, "summary": f"{n} failure record(s)",
            "failures": [{**rec, "key": f"test:demo.CalcTest#{m}"} for m in names]}, log


@pytest.mark.parametrize("c12", [True, False])
def test_the_injected_block_never_exceeds_max_injected_chars_and_cuts_are_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                c12: bool) -> None:
    cap = 900
    many, log = _many_failures(12)
    FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", many),
                              "locate_entry_points": lambda: ("verified", _locate())})
    ws, data = _ws(tmp_path, hooks={**BOTH_HOOKS, "max_injected_chars": cap}), tmp_path / "d"
    app = _app(ws, data, forced={"profile": "stock+programs", "persist": True, "c12": c12, "c10_active": True})
    _render(app, "s1", 1)
    assert _observe(app, "s1", 1, output=log)["hooksPending"] == 1
    app.handle("session.hooks", {"sessionID": "s1", "event": "observed"})
    slot = _record(data)["hook_slots"][TRIAGE]
    assert slot["omitted_lines"] > 0 and slot["lines"][-1].startswith("  - ... ") and slot["chars"] <= cap
    tail = _tail(_render(app, "s1", 2))
    assert len(tail) <= cap and "omitted (hook bound" in tail
    # A second slot that does not fit beside the first is left out whole, and logged.
    _edit_calc(ws)
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    res = _render(app, "s1", 3)
    tail = _tail(res)
    assert len(tail) <= cap and "entry_points_on_finish" not in tail
    assert (FINISH, "omitted", "the hooks block cap (max_injected_chars) was used by earlier slots") in _events(data)
    rec = _record(data)
    if c12:
        assert any(o["section"] == "hooks" and o["key"] == H.HOOK_BLOCK_KEY for o in rec["c12_omissions"])
        assert res["c12"]["composition"]["caps"]["max_hooks_chars"] == cap and res["c12"]["composition"]["hooks_chars"] == len(tail)


# ── H4: the frozen policy ────────────────────────────────────────────────────────────────────


def test_the_policy_is_frozen_at_startup_and_pinned_across_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    ws, data = _ws(tmp_path, hooks={**SEED_HOOKS, "hooks": [{**SEED_HOOKS["hooks"][0], "max_per_run": 1}]}), tmp_path / "d"
    app = _app(ws, data)
    pinned = app._hooks_view()["sha256"]
    # The executor rewrites the delivered file (its shell can): raise the cap, add nothing else.
    looser = {**SEED_HOOKS, "hooks": [{**SEED_HOOKS["hooks"][0], "max_per_run": 4}]}
    (ws / ".evoh/policies/c11_hooks.json").write_text(json.dumps(looser))
    _fail_and_run(app, "s1", 1)
    assert _observe(app, "s1", 2)["hooksPending"] == 0 and len(rt.calls) == 1
    app2 = _app(ws, data, forced=app.forced)  # a restart (same forced settings) reads the pinned policy, not the rewritten file
    view = app2._hooks_view()
    assert view["source"] == "pinned" and view["sha256"] == pinned and view["policy"]["hooks"][0]["max_per_run"] == 1
    assert any("changed after the run started" in e for e in view["errors"])
    assert _observe(app2, "s1", 3)["hooksPending"] == 0 and len(rt.calls) == 1
    # Deleting the delivered file changes nothing either.
    (ws / ".evoh/policies/c11_hooks.json").unlink()
    assert _app(ws, data, forced=app.forced)._hooks_view()["source"] == "pinned"


def test_the_finish_hook_compares_with_the_start_state_even_after_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FakeRuntime(monkeypatch, {"locate_entry_points": lambda: ("verified", _locate())})
    two = {**SEED_HOOKS, "hooks": [SEED_HOOKS["hooks"][0], {**FINISH_HOOK, "max_per_run": 2}]}
    ws, data = _ws(tmp_path, hooks=two), tmp_path / "d"
    _app(ws, data)  # the first sidecar of the run snapshots the start state
    _edit_calc(ws)
    app2 = _app(ws, data)  # restarted after the executor's edit
    _render(app2, "s1", 1)
    app2.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert [c["args"] for c in rt.calls] == [FINISH_ARGS]
    # Without the pinned snapshot a later sidecar never snapshots again (that would capture the edits): no input.
    next(data.glob(f"repos/*/{H.HOOKS_BASELINE}")).unlink()
    app3 = _app(ws, data)
    assert app3._hooks_baseline is None and any("snapshot is missing" in e for e in app3._hooks_view()["errors"])
    _render(app3, "s2", 1)
    app3.handle("session.hooks", {"sessionID": "s2", "event": "finish_requested"})
    assert len(rt.calls) == 1 and not list(data.glob(f"repos/*/{H.HOOKS_BASELINE}"))
    assert (FINISH, "skipped", "no_input") in _events(data, "s2")


# ── H5: records, coverage, and the finish / C10 interaction ──────────────────────────────────


def test_every_call_records_who_invoked_it_and_coverage_counts_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK), "locate_entry_points": lambda: ("verified", _locate())})
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data)
    _render(app, "s1", 1)
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points", "args": {"class_name": "Calc"}})
    assert out["accepted"]
    _fail_and_run(app, "s1", 1)
    rec = _record(data)
    assert [(c["call"], c["invoked_by"]) for c in rec["program_calls"]] == [(1, "executor"), (2, f"hook:{TRIAGE}")]
    assert [a["call"] for a in rec["applications"]] == [1]  # only the executor's own call is an application
    assert rec["program_coverage"] == {"executor_calls": 1, "hook_calls": 1, "by_hook": {TRIAGE: 1},
                                       "executor_subcalls_dispatched": 1, "executor_subcalls_answered": 1,
                                       "hook_subcalls_dispatched": 1, "hook_subcalls_answered": 1,
                                       "executor_wall_s": 0.01, "hook_wall_s": 0.01, "hook_records_listed": 1,
                                       "hook_records_shown": 1, "hook_records_baseline": 0, "hook_skipped_baseline_only": 0}
    assert rec["c11_hooks"]["invocations"] == {TRIAGE: 1, FINISH: 0} and rec["c11_hooks"]["source"] == "delivered"
    _render(app, "s1", 2)
    _observe(app, "s1", 2, exit_code=0, output="[INFO] Tests run: 1, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n")
    assert [e for e in _events(data) if e[0] == TRIAGE] == [
        (TRIAGE, "queued", ""), (TRIAGE, "invoked", ""), (TRIAGE, "completed", "verified"), (TRIAGE, "ready", ""),
        (TRIAGE, "injected", ""), (TRIAGE, "cleared", "a newer test or build result")]
    assert "EvoH program hooks" not in _tail(_render(app, "s1", 3))  # a passing run clears the triage slot
    tele = [json.loads(line) for p in data.glob("repos/*/telemetry/s1.jsonl") for line in p.read_text().splitlines()]
    assert [r["event"] for r in tele if r.get("kind") == "c11_hook" and r["hook"] == TRIAGE][:3] == ["queued", "invoked", "completed"]
    assert any(r.get("c11_hooks_chars") for r in tele)


def test_no_input_skips_are_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK), "locate_entry_points": lambda: ("verified", _locate())})
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data)
    _render(app, "s1", 1)
    # A failed compile with no output at all: nothing to triage.
    assert _observe(app, "s1", 1, output="", command="javac src/main/java/demo/Calc.java")["hooksPending"] == 0
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})  # no edit yet
    (ws / "src/test/java/demo/CalcTest.java").write_text(CALC_TEST.replace("3", "4"))  # test edits do not count
    _render(app, "s1", 2)
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert rt.calls == []
    assert [e for e in _events(data) if e[1] == "skipped"] == [(TRIAGE, "skipped", "no_input"), (FINISH, "skipped", "no_input"),
                                                               (FINISH, "skipped", "no_input")]


def test_the_finish_slot_is_shown_in_the_next_turn_only_and_never_adds_a_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The C10 interaction: the finish hook runs before the session goes idle (the C10 decision comes after). Its slot
    appears only in requests of the next turn (in a stream run, a C10 continuation), stays for that turn, survives a
    second idle without a request (no second run), and is cleared at the next finish request; the hook API returns
    no prompt and the cap (1) stops a rerun."""
    rt = FakeRuntime(monkeypatch, {"locate_entry_points": lambda: ("verified", _locate())})
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data)
    assert "EvoH program hooks" not in _tail(_render(app, "s1", 1))
    _edit_calc(ws)
    reply = app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert set(reply) == {"active", "ran", "harnessGeneration"}  # a report: nothing a runner could send as a prompt
    slot = _record(data)["hook_slots"][FINISH]
    assert slot["deliveries"] == 0 and slot["first_delivered_turn"] is None
    # A second idle before any request (OpenCode wakes the session for a finished background shell): no rerun.
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert len(rt.calls) == 1 and (FINISH, "skipped", "same_turn") in _events(data)
    t2, t3 = _tail(_render(app, "s1", 2)), _tail(_render(app, "s1", 3))
    assert f"{CALC_REL}:7" in t2 and t2 == t3  # shown in every request of the continuation turn
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})  # the continuation ends
    assert (FINISH, "cleared", "the next finish request") in _events(data) and (FINISH, "skipped", "cap_reached") in _events(data)
    assert len(rt.calls) == 1 and "EvoH program hooks" not in _tail(_render(app, "s1", 4))
    injected = [e for e in _record(data)["hook_events"] if e["event"] == "injected"]
    assert [(e["hook"], e["turn"]) for e in injected] == [(FINISH, 2)]


@pytest.mark.parametrize("c10", [None, False])
def test_the_finish_hook_is_skipped_unless_c10_runs_for_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, c10: Any) -> None:
    """Without C10 (no policy delivered, as in H0p, or C10 off) no continuation can show a finish result: the finish
    request is recorded as skipped (`no_c10_policy`), no program runs, no sub-call is made and no start state is
    snapshotted. The test-failure hook is unaffected, and the editor surface says so (`TriggerSpec.condition`)."""
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK), "locate_entry_points": lambda: ("verified", _locate())})
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data, forced={"profile": "stock+programs", "persist": True, **({} if c10 is None else {"c10_active": c10})})
    assert app._hooks_baseline is None and not list(data.glob(f"repos/*/{H.HOOKS_BASELINE}"))
    assert app._hooks_view()["c10_active"] is False
    _render(app, "s1", 1)
    _edit_calc(ws)
    app.handle("session.hooks", {"sessionID": "s1", "event": "finish_requested"})
    assert rt.calls == [] and (FINISH, "skipped", "no_c10_policy") in _events(data)
    assert "EvoH program hooks" not in _tail(_render(app, "s1", 2))
    _fail_and_run(app, "s1", 1)  # triage still runs
    assert [c["program"] for c in rt.calls] == ["triage_build_log"]
    assert "C10 policy" in H.TRIGGERS["finish_requested"].condition and "baseline_only" in H.TRIGGERS["test_command_failed"].condition


def test_edited_methods_come_from_the_diff_deterministically() -> None:
    util = "package demo;\n\npublic class Util {\n  public static int twice(int a) {\n    return a + a;\n  }\n}\n"
    other = "package demo;\n\nclass Other {\n  Other() {\n    int x = 1;\n  }\n}\n"
    base = {CALC_REL: CALC, "src/test/java/demo/CalcTest.java": CALC_TEST, "src/main/java/demo/Other.java": other,
            "src/main/java/demo/Util.java": util}
    cur = dict(base)
    cur[CALC_REL] = (CALC.replace("return (int) (a - b);", "return (int) (a + b);")  # body edit of add(long, long)
                     .replace("  public int add(int a, int b) {", "  public long add(int a, int b) {")  # signature edit
                     .replace("\n}\n", "\n  public int sub(int a, int b) {\n    return a - b;\n  }\n}\n"))  # a new method
    cur["src/test/java/demo/CalcTest.java"] = CALC_TEST.replace("3", "4")  # a test edit
    cur["src/main/java/demo/Other.java"] = other.replace("int x = 1;", "int x = 2;")  # a constructor edit
    cur["src/main/java/demo/Util.java"] = util.replace("a + a", "2 * a")  # a body edit in a second file
    got = H.edited_methods(base, cur)
    # One per (class, method name): the program's inputs name a method, not an overload; file order, then line.
    assert [(m.class_name, m.method_name, m.line, m.change, m.params) for m in got] == [
        ("demo.Calc", "add", 4, "signature", "int a, int b"), ("demo.Util", "twice", 4, "body", "int a")]
    assert H.edited_methods(base, cur) == got and H.edited_methods(base, base) == []
    only_long = dict(base, **{CALC_REL: CALC.replace("return (int) (a - b);", "return (int) (a * b);")})
    assert [(m.method_name, m.line, m.change, m.params) for m in H.edited_methods(base, only_long)] == [("add", 7, "body", "long a, long b")]


def test_the_subcall_envelope_can_reserve_the_hooks_demand() -> None:
    forced = {"profile": "stock+programs"}
    base = plan_subcall_envelope(forced)
    more = plan_subcall_envelope(forced, hook_sub_calls=22)
    assert more["requests"] == base["requests"] + 22 and more["by_kind"]["program"]["requests"] == base["by_kind"]["program"]["requests"] + 22
    assert plan_subcall_envelope({**forced, "c11_hooks": False}, hook_sub_calls=22)["requests"] == base["requests"]


@pytest.mark.parametrize("seed", [True, False])
@pytest.mark.parametrize("off, c10", [(False, True), (False, False), (True, True)])
def test_the_launcher_reserves_the_trees_hook_demand_before_the_run(tmp_path: Path, off: bool, c10: bool, seed: bool) -> None:
    """The run's envelope holds the executor's program sub-calls plus every hook that can run: `max_per_run` x its
    program's `max_sub_calls`. H0p's seed policy (decision 2b): 3 x 12 triage = 36, with or without C10; an editor's
    finish hook adds 1 x 4 locate only when C10 runs. Reserved in the ledger before the run; none with hooks off."""
    from types import SimpleNamespace

    from core.launcher import JavaOpencodeLauncher as JL
    from core.ledger import BudgetLedger, ObservableUnits
    from core.sidecar import SubcallBudget
    from core.substrate_v2 import Install

    ledger = BudgetLedger(ObservableUnits(requests=10_000, max_output_tokens=10**9, wall_seconds=1e7))
    me = SimpleNamespace(ledger=ledger, subcall_budget=SubcallBudget(program_sub_calls=2), replayed=False)
    opts = {"features": True, "dataRoot": str(tmp_path / "evoh"), "profile": "stock+programs",
            **({"c11_hooks": False} if off else {}), **({"c10_active": True} if c10 else {})}
    tree = seed_program_tree() if seed else {**seed_program_tree(), HT.TREE_C11_HOOKS_REL: json.dumps(BOTH_HOOKS)}
    env = JL._reserve_subcall_envelope(me, opts, Install(staging_dir=tmp_path, fingerprint="fp", tree=tree), task_ref="t",
                                       run_id="r1", round_index=0, wall_s=3600.0, run_dir=tmp_path / "run")
    triage, locate = (load_program_from_tree(tree, n).limits.max_sub_calls for n in ("triage_build_log", "locate_entry_points"))
    finish = 0 if seed else locate
    assert (H.hook_subcall_demand(tree), H.hook_subcall_demand(tree, c10_active=False)) == (3 * triage + finish, 3 * triage)
    want = 0 if off else 3 * triage + (finish if c10 else 0)
    assert env["forced"]["requests"] == 2 + want == ledger.records()[0]["reserved"]["requests"]


@pytest.mark.parametrize("c10_enabled, policy, marked", [
    (True, {"required_checks": [{"kind": "compile"}], "max_continuations": 1}, True),
    (False, {"required_checks": [{"kind": "compile"}], "max_continuations": 1}, False),  # C10 off (`--off c10_required_checks`)
    (True, None, False),  # the tree delivers no C10 policy (H0p)
    (True, {"required_checks": [{"kind": "rm -rf"}], "max_continuations": 1}, False),  # an invalid policy is not frozen
])
def test_the_launcher_marks_c10_active_only_when_c10_runs_with_the_trees_policy(tmp_path: Path, c10_enabled: bool,
                                                                                policy: Any, marked: bool) -> None:
    from types import SimpleNamespace

    import core.launcher as LA
    from core.substrate_v2 import Install

    me = SimpleNamespace(c10_enabled=c10_enabled, task_kind="maven")
    tree = {**seed_program_tree(), **({LA.C10_TREE_PATH: json.dumps(policy)} if policy is not None else {})}
    frozen = LA.JavaOpencodeLauncher._frozen_c10_policy(me, Install(staging_dir=tmp_path, fingerprint="fp", tree=tree))
    for features, opts in ((True, {"features": True}), (False, {"profile": "x"})):
        LA.JavaOpencodeLauncher._mark_c10_active(opts, frozen)
        assert opts.get("c10_active") is (True if marked and features else None)
    LA.JavaOpencodeLauncher._mark_c10_active(None, frozen)  # no plugin options: nothing to mark


# ── switches ─────────────────────────────────────────────────────────────────────────────────


def test_the_mechanism_defaults_on_and_enters_the_identity_only_when_off() -> None:
    import argparse

    import core.evoh_b_cli as CLI
    from core.block_stream import compose_stream_identity
    from core.config import PACKAGE_CONFIG_PATH, load_toml_layer, resolve_config

    assert DEFAULT_MECHANISMS["c11_hooks"] is True and resolve_config().mechanisms["c11_hooks"] is True
    # Listed in the package configuration at its default: the resolved mechanisms, and so every identity, are unchanged.
    assert load_toml_layer(PACKAGE_CONFIG_PATH)["mechanisms"]["c11_hooks"] is True
    kw: dict[str, Any] = dict(schema="evoh-b.stream/v4", arm="evoh-b:main", start_mode="parent", block_size=2, infra_epoch="e",
                              exec_scope="x", improver_scope="y", repository="gson", b3_mode="logged", b3_epsilon=0.15, extra={})
    before = {k: v for k, v in DEFAULT_MECHANISMS.items() if k not in ("lesson_randomization", "c11_hooks")}
    assert compose_stream_identity(mechanisms=dict(resolve_config().mechanisms), **kw) == compose_stream_identity(mechanisms=before, **kw)
    assert CLI._mechanisms(argparse.Namespace(off=["c11_hooks"], no_ablations=False), resolve_config())["c11_hooks"] is False
    assert "c11_hooks" not in identity_mechanisms(DEFAULT_MECHANISMS)
    assert identity_mechanisms({**DEFAULT_MECHANISMS, "c11_hooks": False})["c11_hooks"] is False
    # The rule is the one late switches already follow: lesson_randomization (default off) enters only when on.
    assert "lesson_randomization" not in identity_mechanisms(DEFAULT_MECHANISMS)


def test_off_c11_hooks_reaches_the_executor_settings_only_with_programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.opus_replay import executor_settings as replay_settings
    from core.substrate_v2 import Install
    from tests.test_frozen_eval import FULL_ROLES, _bundle, _stream_settings_fn

    bundle = _bundle(tmp_path / "bundles", "dev-a")
    for mech, want in (({}, None), ({"c11_hooks": False}, False)):
        on = {**DEFAULT_MECHANISMS, **mech}
        fn, _ = _stream_settings_fn(tmp_path / f"s{len(mech)}", bundle, vis="none", seed_programs=False,
                                    mechanisms=on, bank_root=tmp_path / "bank", monkeypatch=monkeypatch)
        for tree in (seed_program_tree(), {}):
            stream = dict(fn(tmp_path / "run", Install(staging_dir=tmp_path, fingerprint="f", tree=tree)))
            assert stream.get("c11_hooks") is (want if tree else None)
            # The opus replay recomputes the same settings (programs on, mechanism off: `c11_hooks: false`).
            replay = replay_settings("none", tree, mechanisms=on, seed_programs=False, roles=FULL_ROLES, bank_view=None,
                                     bank_scope="evoh/exec/java", bank_snapshot="snap-x")
            assert replay == stream


def test_the_plugin_allowlist_forwards_c11_hooks() -> None:
    import re

    text = (PROTO / "plugin" / "src" / "features.ts").read_text(encoding="utf-8")
    body = re.search(r"export const FORCED_SETTING_KEYS = \[(.*?)\] as const;", text, re.S)
    assert body is not None and "c11_hooks" in re.findall(r'"([^"]+)"', body.group(1))


def test_the_editor_shell_options_say_whether_run_program_has_the_kernel_service(tmp_path: Path) -> None:
    """The plugin describes `run-program` from the `editorShell.programService` flag (plugin test: editor-shell.test.ts);
    only a session with a running service sets it, so the offline description (the faithful arm) is unchanged."""
    from core.editor_sandbox import EditorShellConfig

    cfg = EditorShellConfig(enabled=True, program_authoring=True)
    root, conf = tmp_path / "ws", tmp_path / "cfg.json"
    assert cfg.plugin_options(root=root, config_path=conf, program_service=True)["editorShell"]["programService"] is True
    assert "programService" not in cfg.plugin_options(root=root, config_path=conf)["editorShell"]


# ── the real sandbox and real OpenCode (mock provider, zero spend) ──────────────────────────


# ── decision 2 (2026-12-19): a. only new failures; d. `.evoh/` outside git ─────────────────────────────────────

# A second failing test beside `testAdd` (LOG's record): the start state already fails `testAdd` in these tests.
LOG2 = LOG.replace("\n[ERROR] Failures:", "[ERROR] demo.CalcTest.testOther -- Time elapsed: 0.002 s <<< ERROR!\n"
                   "java.lang.IllegalStateException: boom\n\tat demo.Calc.add(Calc.java:8)\n"
                   "\tat demo.CalcTest.testOther(CalcTest.java:9)\n\n[ERROR] Failures:")
OTHER = {"key": "test:demo.CalcTest#testOther", "kind": "test", "category": "EXCEPTION", "exception": "java.lang.IllegalStateException",
         "lm_fault_site": {"frame": "Calc.add", "pointer": f"{CALC_REL}:8", "lm_call": 1}}


def test_start_state_failure_identities() -> None:
    from core.programs import parse_build_log

    assert H.test_identity("demo.CalcTest#testAdd") == H.test_identity("demo.CalcTest.testAdd") == ("demo.CalcTest", "testAdd")
    assert H.test_identity("demo.CalcTest$Inner#t[2]") == H.test_identity("demo.CalcTest#t()") == ("demo.CalcTest", "t")
    assert H.test_identity("nonsense") is None
    recs = {r.test: r for r in parse_build_log(LOG2)}
    base = H.baseline_identities(["demo.CalcTest#testAdd"])
    assert [H.is_baseline_failure(recs[t], base) for t in ("demo.CalcTest#testAdd", "demo.CalcTest#testOther")] == [True, False]
    assert H.is_baseline_failure(recs["demo.CalcTest#testAdd"], H.baseline_identities(["CalcTest#testAdd"]))  # no package
    assert not H.is_baseline_failure(recs["demo.CalcTest#testAdd"], H.baseline_identities(["other.CalcTest#testAdd"]))
    assert H.failure_counts(LOG2, base) == (2, 1) and H.failure_counts(LOG, base) == (1, 1)


def _start_state_app(tmp_path: Path, failing: list[str] | None, **kw: Any) -> SidecarApp:
    forced = {"profile": "stock+programs", "persist": True, "c10_active": True,
              **({"baseline_failing_tests": failing} if failing is not None else {})}
    return _app(_ws(tmp_path, hooks=SEED_HOOKS), tmp_path / "d", forced=forced, **kw)


def test_a_start_state_failure_never_fires_the_triage_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 2a: a failing command whose failures all already fail in the start state (13 of 27 pilot-B hook calls)
    does not fire the hook: no program run, no invocation used, a `baseline_only` skip in the events and the coverage.
    Before, the hook ran and showed the start-state failure."""
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    app = _start_state_app(tmp_path, ["demo.CalcTest#testAdd", "demo.SlowTest#flaky"])
    assert app._hooks_view()["start_state_failures"] == 2
    _render(app, "s1", 1)
    obs = _observe(app, "s1", 1)  # LOG fails only testAdd
    assert obs["hooksPending"] == 0 and rt.calls == []
    assert "EvoH program hooks" not in _tail(_render(app, "s1", 2))
    skip = next(e for e in _record(tmp_path / "d")["hook_events"] if e["event"] == "skipped")
    assert (skip["reason"], skip["records"], skip["start_state"]) == ("baseline_only", 1, 1)
    assert app._hooks_view()["invocations"][TRIAGE] == 0
    assert _record(tmp_path / "d")["program_coverage"]["hook_skipped_baseline_only"] == 1


def test_a_triage_block_shows_only_the_new_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 2a: with a new failure beside a start-state one, the program reads the WHOLE log (its records unchanged)
    and the block shows only the new record; the counts are recorded (call, events, coverage). An answer that lists
    only the start-state failure shows nothing (`baseline_only`)."""
    both = {**TRIAGE_OK, "failures": [*TRIAGE_OK["failures"], OTHER], "pointers": [*TRIAGE_OK["pointers"], f"{CALC_REL}:8"]}
    results = iter([("verified", both), ("verified", TRIAGE_OK)])
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: next(results)})
    app = _start_state_app(tmp_path, ["demo.CalcTest#testAdd"])
    data = tmp_path / "d"
    _render(app, "s1", 1)
    assert _observe(app, "s1", 1, output=LOG2)["hooksPending"] == 1
    app.handle("session.hooks", {"sessionID": "s1", "event": "observed"})
    assert rt.calls[0]["args"] == {"log_text": LOG2}  # the full log, start-state failure included
    tail = _tail(_render(app, "s1", 2))
    assert "test:demo.CalcTest#testOther: IllegalStateException" in tail and "testAdd" not in tail
    assert "1 new failure record(s) in the log" in tail and "1 test(s) already failing in the start state are not shown" in tail
    rec = _record(data)
    assert rec["program_calls"][0]["hook_records"] == {"listed": 2, "shown": 1, "baseline": 1}
    done = next(e for e in rec["hook_events"] if e["event"] == "completed")
    assert done["records"] == {"listed": 2, "shown": 1, "baseline": 1} and done["presented"] is True
    # The next run lists only the start-state failure: nothing is shown, recorded as `baseline_only`.
    _observe(app, "s1", 2, output=LOG2)
    ran = app.handle("session.hooks", {"sessionID": "s1", "event": "observed"})
    assert ran["ran"][0]["presented"] is False and "EvoH program hooks" not in _tail(_render(app, "s1", 3))
    done = [e for e in _record(data)["hook_events"] if e["event"] == "completed"][-1]
    assert done["reason"] == "baseline_only" and done["records"] == {"listed": 1, "shown": 0, "baseline": 1}
    cov = _record(data)["program_coverage"]
    assert (cov["hook_records_listed"], cov["hook_records_shown"], cov["hook_records_baseline"]) == (3, 1, 2)


def test_without_a_known_start_state_every_failure_counts_as_new(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No `baseline_failing_tests` (a task kind without a Maven T0 baseline): the hook fires and shows as before, and the
    queued event says the start state's failures were unknown."""
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    app = _start_state_app(tmp_path, None)
    assert app._hooks_view()["start_state_failures"] is None
    _render(app, "s1", 1)
    _fail_and_run(app, "s1", 1)
    assert len(rt.calls) == 1 and "test:demo.CalcTest#testAdd" in _tail(_render(app, "s1", 2))
    queued = next(e for e in _record(tmp_path / "d")["hook_events"] if e["event"] == "queued")
    assert queued["start_state_failures"] == "unknown"
    with pytest.raises(ValueError, match="baseline_failing_tests"):
        _start_state_app(tmp_path / "bad", "demo.CalcTest#testAdd")  # type: ignore[arg-type]


WRITER_TEST = ("package demo;\npublic class WriterTest {\n  @Test public void startsBroken() {}\n  @Test public void fine() {}\n}\n")
OTHER_TEST = "package demo;\npublic class OtherTest {\n  @Test public void alsoBroken() {}\n}\n"


def _t0_task(root: Path, **summary: Any) -> Any:
    """A DEV-like fault task, loaded the way the launcher's task is (`PreparedJavaTask.from_dict` of a `task_meta.json`):
    the visible start state holds `WriterTest` (its fault-revealing method removed) and `OtherTest`; the hidden
    reference tests (in `hidden_dir`) add `WriterTest#hiddenCase` back and a new class `NewHiddenTest`, and their
    fail-to-pass ids are recorded where the bundle records them, in `validation_summary["hidden_failing_tests"]`."""
    from core.tasks import PreparedJavaTask

    ws, hidden = root / "workspace", root / "hidden"
    (ws / "src/test/java/demo").mkdir(parents=True)
    (ws / "src/test/java/demo/WriterTest.java").write_text(WRITER_TEST)
    (ws / "src/test/java/demo/OtherTest.java").write_text(OTHER_TEST)
    (hidden / "src/test/java/demo").mkdir(parents=True)
    (hidden / "src/test/java/demo/WriterTest.java").write_text(WRITER_TEST.replace("}\n}\n", "}\n  @Test public void hiddenCase() {}\n}\n"))
    (hidden / "src/test/java/demo/NewHiddenTest.java").write_text("package demo;\npublic class NewHiddenTest {\n  @Test public void brandNew() {}\n}\n")
    meta = {"task_id": "gson-fault-0000000000", "repository": "gson", "commit_sha": "c" * 40, "parent_sha": "p" * 40,
            "timestamp": "2026-11-28T08:16:07-08:00", "bundle_dir": str(root), "workspace_dir": str(ws), "hidden_dir": str(hidden),
            "reference_patch_path": str(hidden / "reference_tests.patch"),
            "reference_test_files": ["src/test/java/demo/WriterTest.java", "src/test/java/demo/NewHiddenTest.java"],
            "reference_test_classes": ["demo.NewHiddenTest", "demo.WriterTest"], "main_files": ["src/main/java/demo/Writer.java"],
            "maven_module": None, "start_source_fingerprint": "f" * 64, "brief_easy_path": str(root / "brief_easy.md"),
            "brief_hard_path": str(root / "brief_hard.md"), "parent_failure_excerpt": "",
            "validation_summary": {"validated": True, "parent_failure_kind": "tests",
                                   "hidden_failing_tests": ["demo.NewHiddenTest#brandNew", "demo.WriterTest#hiddenCase"], **summary}}
    return PreparedJavaTask.from_dict(meta)


def _baseline(ran: Sequence[str], failing: Sequence[str]) -> Any:
    from core.signals import JavaBaseline

    return JavaBaseline("p", "c", "fp", None, "passed", (), (), "failed" if failing else "passed", len(ran), tuple(ran),
                        tuple(failing), 1.0, 0.0)


def test_no_hidden_test_id_can_enter_the_start_state_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 2a's material is what the executor can see: the launcher takes the start state's failing tests from the
    pristine T0 baseline, which runs the suite of `task.workspace_dir` (the start state the executor's workspace is
    copied from; hidden tests live in `hidden_dir`). A fake T0 that fails EVERY test it finds in the directory it is
    given proves the hidden tests never run there. The set reaches the sidecar as a forced setting; no set without a
    triage hook, with hooks off, or for an adapter's task kind."""
    import threading
    from types import MethodType, SimpleNamespace

    import core.launcher as LA
    from core.substrate_v2 import Install

    task = _t0_task(tmp_path)
    seen: list[Path] = []

    def fake_t0(pristine: Path, settings: Any, **_: Any) -> Any:
        seen.append(Path(pristine))
        ids = [f"demo.{f.stem}#{m}" for f in sorted(Path(pristine).rglob("*Test.java"))
               for m in re.findall(r"@Test public void (\w+)", f.read_text())]
        return _baseline(ids, ids)

    monkeypatch.setattr(LA, "compute_java_baseline", fake_t0)
    monkeypatch.setattr(LA, "java_maven_settings", lambda **_: None)
    monkeypatch.setattr(LA, "load_assessment_protocol_config", lambda *_: {})
    me = SimpleNamespace(task=task, adapter=None, _baseline=None, _baseline_lock=threading.Lock(), assessment_config_path=None,
                         toolchain=SimpleNamespace(mvn_bin=None, java_home=None, m2_repo=None),
                         baseline_cache=lambda: tmp_path / "cache")
    me.ensure_baseline = MethodType(LA.JavaOpencodeLauncher.ensure_baseline, me)
    opts: dict[str, Any] = {"features": True, "profile": "stock+programs"}
    install = Install(staging_dir=tmp_path, fingerprint="fp", tree=seed_program_tree())
    got = LA.JavaOpencodeLauncher._hook_start_state_failures(me, opts, install)
    assert seen == [task.workspace_dir]
    assert got == ["demo.OtherTest#alsoBroken", "demo.WriterTest#fine", "demo.WriterTest#startsBroken"]
    assert not set(got) & LA._hidden_test_ids(task) and not any("Hidden" in t for t in got)
    LA.JavaOpencodeLauncher._mark_hooks_settings(opts, install, wall_s=900, baseline_failing=got)
    assert opts["baseline_failing_tests"] == got
    # No set when the baseline cannot say, for an adapter's task kind, with hooks off, or without a triage hook.
    timed_out = _baseline([], [])
    assert LA.visible_start_state_failures(timed_out, task) is None
    seen.clear()
    for o, tree, adapter in (({**opts, "c11_hooks": False}, seed_program_tree(), None),
                             (opts, seed_program_tree(hooks=False), None),
                             (opts, {**seed_program_tree(), HT.TREE_C11_HOOKS_REL: json.dumps({**SEED_HOOKS, "hooks": [FINISH_HOOK]})}, None),
                             ({"profile": "x"}, seed_program_tree(), None),
                             (opts, seed_program_tree(), object())):
        me.adapter, me._baseline = adapter, None
        assert LA.JavaOpencodeLauncher._hook_start_state_failures(me, o, Install(staging_dir=tmp_path, fingerprint="fp", tree=tree)) is None
    assert seen == []  # T0 was never computed for them


def test_the_start_state_set_never_depends_on_which_tests_are_hidden(tmp_path: Path) -> None:
    """Review L2: a visible start-state failure inside a class that also holds hidden tests stays in the set (dropping it
    showed it as "new" while other start-state failures stayed hidden, revealing which class holds hidden tests). The
    set is the visible failing tests whatever the hidden metadata says: the same with the task's own metadata, with none,
    and with different hidden classes and ids; a visible test whose id is also a hidden test's (a test the commit
    edited) stays too."""
    import core.launcher as LA

    task = _t0_task(tmp_path / "a")
    ran = ["demo.OtherTest#alsoBroken", "demo.WriterTest#fine", "demo.WriterTest#startsBroken"]
    failing = ["demo.OtherTest#alsoBroken", "demo.WriterTest#startsBroken"]
    want = LA.visible_start_state_failures(_baseline(ran, failing), task)
    assert want == failing  # `WriterTest` holds hidden tests; its visible start-state failure is kept
    plain = _t0_task(tmp_path / "b")
    object.__setattr__(plain, "reference_test_classes", ())
    object.__setattr__(plain, "reference_test_files", ())
    plain.validation_summary["hidden_failing_tests"] = []
    other = _t0_task(tmp_path / "c")
    object.__setattr__(other, "reference_test_classes", ("demo.OtherTest",))
    edited = _t0_task(tmp_path / "d", hidden_failing_tests=["demo.WriterTest#startsBroken"])  # the commit edited a visible test
    assert [LA.visible_start_state_failures(_baseline(ran, failing), t) for t in (plain, other, edited)] == [want] * 3


def test_a_baseline_that_ran_hidden_tests_or_is_too_large_is_not_passed(tmp_path: Path) -> None:
    """Review L1 and L3. The fail-closed guard reads the task's real fields (`PreparedJavaTask.validation_summary`'s
    `hidden_failing_tests`, a per-constituent map in early composites; the reference test classes and files): a
    baseline whose run includes a hidden-only test (a hidden method of a visible class, or a hidden-only class) is not
    passed at all (unknown: every failure counts as new). Nor is a set above the sidecar's bound
    (`MAX_BASELINE_FAILURES`), which the sidecar would refuse at start-up."""
    import core.launcher as LA

    task = _t0_task(tmp_path / "a")
    assert LA._hidden_test_ids(task) == {"demo.NewHiddenTest#brandNew", "demo.WriterTest#hiddenCase"}
    visible = ["demo.OtherTest#alsoBroken", "demo.WriterTest#fine", "demo.WriterTest#startsBroken"]
    assert LA.visible_start_state_failures(_baseline(visible, visible[:1]), task) == visible[:1]
    for extra in ("demo.WriterTest#hiddenCase", "demo.NewHiddenTest#brandNew", "demo.NewHiddenTest#other"):
        assert LA.visible_start_state_failures(_baseline([*visible, extra], visible[:1]), task) is None, extra
    composite = _t0_task(tmp_path / "b", hidden_failing_tests={"c1": ["demo.WriterTest#hiddenCase"], "c2": []})
    assert LA._hidden_test_ids(composite) == {"demo.WriterTest#hiddenCase"}
    assert LA.visible_start_state_failures(_baseline([*visible, "demo.WriterTest#hiddenCase"], []), composite) is None
    # L3: one more failing test than the sidecar accepts gives no set (unknown), never a refused start-up.
    many = [f"demo.OtherTest#t{i}" for i in range(H.MAX_BASELINE_FAILURES + 1)]
    assert LA.visible_start_state_failures(_baseline(many, many), task) is None
    assert LA.visible_start_state_failures(_baseline(many[:-1], many[:-1]), task) == sorted(many[:-1])
    with pytest.raises(ValueError, match="baseline_failing_tests"):
        _start_state_app(tmp_path / "s", many)  # what the launcher now avoids


def _git(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def test_evoh_is_excluded_from_git_in_a_prepared_workspace(tmp_path: Path) -> None:
    """Decision 2d: `.evoh/` showed as untracked (9 of 34 `h0p` runs opened it). After `exclude_evoh_from_git`, `git
    status` does not list it; the tracked `.gitignore` is untouched; the call is idempotent; and what the kernel reads
    of the workspace is unchanged: the deliverable diff (which always left `.evoh/` out) and the excluded-changes
    listing (untracked files without the standard excludes) still see the same paths."""
    from core.launcher import EVOH_GIT_EXCLUDE, _workspace_git_diff, exclude_evoh_from_git, excluded_workspace_changes
    from core.signals import init_base_repo
    from core.substrate_v2 import Install, apply_install_to_workspace

    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "A.java").write_text("class A {}\n")
    (ws / ".gitignore").write_text("target/\n")
    init_base_repo(ws)
    apply_install_to_workspace(Install(tmp_path / "stage", "fp", seed_program_tree()), ws)
    assert ".evoh/" in _git(ws, "status", "--porcelain")  # before: the executor sees it
    before_excluded = excluded_workspace_changes(ws, [".evoh"])
    assert exclude_evoh_from_git(ws) and exclude_evoh_from_git(ws)
    assert ".evoh" not in _git(ws, "status", "--porcelain", "--untracked-files=all")
    assert (ws / ".git/info/exclude").read_text().splitlines().count(EVOH_GIT_EXCLUDE) == 1
    assert (ws / ".gitignore").read_text() == "target/\n" and _git(ws, "status", "--porcelain") == ""
    (ws / "src" / "A.java").write_text("class A { int x; }\n")
    (ws / "src" / "B.java").write_text("class B {}\n")
    (ws / ".evoh" / "scratch.txt").write_text("executor wrote here\n")
    assert _git(ws, "status", "--porcelain").split() == ["M", "src/A.java", "??", "src/B.java"]
    diff = _workspace_git_diff(ws)
    assert "src/A.java" in diff and "src/B.java" in diff and ".evoh" not in diff
    after_excluded = excluded_workspace_changes(ws, [".evoh"])
    assert ".evoh/scratch.txt" in after_excluded and set(before_excluded) <= set(after_excluded)
    # Nothing to do without `.evoh/` or without a repository.
    bare = tmp_path / "bare"
    bare.mkdir()
    assert not exclude_evoh_from_git(bare)
    (bare / ".evoh").mkdir()
    assert not exclude_evoh_from_git(bare) and not (bare / ".git").exists()


def test_the_launcher_hides_evoh_from_git_before_the_executor_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real launcher (episode and gateway faked): what `git status` shows inside the executor's workspace
    during the episode has no `.evoh/`; the install record says so; the deliverable is unchanged."""
    from types import SimpleNamespace

    import core.launcher as LA
    from core.lang_profiles import load_profile
    from core.projection import ProjectedTrace
    from core.records import SplitKind
    from core.substrate_v2 import Install
    from core.task_adapters import SpecLaunchAdapter, _command_view, command_brief
    from core.task_spec import CommandTaskAssessor
    from tests.test_daily_tasks_20261216 import bundle, fake_sandbox, spec

    import core.task_spec as TS

    b = bundle(tmp_path / "tasks", deliverable="report")
    s = spec(b)
    profile = load_profile("generic")
    adapter = SpecLaunchAdapter(s, CommandTaskAssessor(profile=profile), "command", profile)
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox([]))
    statuses: list[str] = []

    class Gateway:
        def __init__(self, **kw: Any) -> None:
            self.kw = kw

        def __enter__(self) -> Any:
            return SimpleNamespace(ledger=None)

        def __exit__(self, *exc: Any) -> None:
            pass

    def episode(**kw: Any) -> Any:
        assert (kw["working_dir"] / ".evoh" / "programs").is_dir()  # delivered for the episode
        statuses.append(_git(kw["working_dir"], "status", "--porcelain", "--untracked-files=all"))
        (kw["working_dir"] / "EVOH_REPORT.md").write_text("# Result\nEvidence.\n")
        return SimpleNamespace(projection=ProjectedTrace("evoh-trace-v1", "report", "fp", (), ()), stop_reason="completed",
                               exit_code=0, cost_usd=0, input_tokens=0, output_tokens=0, wall_seconds=.01, replayed=False,
                               scaffolding_sha256="fp")

    monkeypatch.setattr(LA, "OpenCodeGatewayService", Gateway)
    monkeypatch.setattr(LA, "run_episode", episode)
    monkeypatch.setattr(LA, "ensure_outside_repo_workspace_root", lambda p: p)
    launcher = LA.JavaOpencodeLauncher(_command_view(s), command_brief(s, profile), None, None, toolchain=None, adapter=adapter,
                                       workspace_root=tmp_path / "ws", baseline_cache_dir=tmp_path / "baseline",
                                       evaluate_hidden=False, split=SplitKind.DEV)
    rv = launcher("task-one", Install(tmp_path / "stage", "fp", seed_program_tree()), "r1", tmp_path / "run", 30)
    assert rv.ok and statuses and ".evoh" not in statuses[0] and "EVOH_REPORT.md" not in statuses[0]
    install = json.loads((tmp_path / "run" / "harness_install.json").read_text())
    assert install["status"] == "applied" and install["git_excluded"] == [LA.EVOH_GIT_EXCLUDE]
    assert ".evoh" not in (tmp_path / "run" / "deliverable.diff").read_text()


# ── review (2026-12-18): M1 the arms differ only in hooks; L1 the tree's policy only; L3 the wall bound ───────


def test_h0p_and_h0p_nohooks_differ_only_in_the_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review M1. Given the same plugin calls (the plugin forwards every programs session's shell results whatever the
    hook setting: plugin/tests/hooks.test.ts), the executor's own `evoh_program` call reads the same saved full output
    in `h0p` and `h0p-nohooks`, and the replies, rendered blocks and session records differ only in hook fields.
    (Before, `h0p-nohooks` never saw the saved output: the plugin forwarded shell results only with a hook.)"""
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    saved = xdg / "opencode" / "tool-output" / "tool_1"
    saved.parent.mkdir(parents=True)
    saved.write_text(LOG)
    hook_fields = {"hook_events", "hook_slots", "c11_hooks", "hooks_renders", "hooks_episode_at", "hooks_idle", "hook_generation"}
    # Workspace stamps (file times of two separate workspaces), not arm behaviour.
    env_fields = {"delivered_cache_stamp", "state_fp"}

    def strip(v: Any, drop: set[str]) -> Any:
        if isinstance(v, dict):
            return {k: strip(x, drop) for k, x in v.items() if k not in drop}
        return [strip(x, drop) for x in v] if isinstance(v, list) else v

    arms: dict[str, dict[str, Any]] = {}
    for arm, extra in (("h0p", {}), ("h0p-nohooks", {"c11_hooks": False})):
        root = tmp_path / arm
        ws, data = _ws(root), root / "d"
        app = _app(ws, data, forced={"profile": "stock+programs", "persist": True, "c10_active": True, **extra}, clock=lambda: 1000.0)
        renders = [_render(app, "s1", 1)]
        obs = app.handle("session.observe", {"sessionID": "s1", "eventID": "e1", "tool": "bash", "status": "completed",
                                             "input": {"command": "mvn -o -q test"}, "output": LOG[:200], "metadata": {"exit": 1},
                                             "savedOutputs": [str(saved)]})
        if obs.get("hooksPending"):
            app.handle("session.hooks", {"sessionID": "s1", "event": "observed"})
        renders.append(_render(app, "s1", 2))
        reply = app.handle("program.run", {"sessionID": "s1", "name": "triage_build_log", "args": {"log_path": str(saved)}})
        renders.append(_render(app, "s1", 3))
        rec = json.loads(json.dumps(_record(data)).replace(str(root), "<arm>"))
        own = [{k: v for k, v in c.items() if k != "call"} for c in rec.pop("program_calls") if c["invoked_by"] == "executor"]
        cov = rec.pop("program_coverage")
        arms[arm] = {"observe": {k: v for k, v in obs.items() if k != "hooksPending"}, "reply": reply, "executor_calls": own,
                     "coverage": {k: v for k, v in cov.items() if k.startswith("executor_")},
                     "applications": [{k: v for k, v in a.items() if k != "call"} for a in rec.pop("applications")],
                     "blocks": [[b for b in r["blocks"] if b["key"] != H.HOOK_BLOCK_KEY] for r in renders],
                     "record": strip(rec, hook_fields | env_fields)}
        assert ("hooksPending" in obs) is (arm == "h0p")
    on, off = arms["h0p"], arms["h0p-nohooks"]
    assert on == off
    own = [c for c in rt.calls if "-hook-" not in str(c["rollout_id"])]
    assert [c["args"] for c in own] == [{"log_path": str(saved)}] * 2 and all(str(saved) in c["saved_outputs"] for c in own)
    assert own[0]["rollout_id"] == own[1]["rollout_id"]  # the executor's call ordinal ignores hook calls
    assert len(rt.calls) == 3 and off["executor_calls"][0]["accepted"]


def test_only_the_validated_trees_hooks_policy_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review L1: the sidecar runs the delivered policy only when its digest is the launcher's (`c11_hooks_sha256`, from
    the validated tree): a document changed before the first sidecar start, one the tree does not have, or a run
    without the digest is refused (hooks off, recorded)."""
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    tree_sha = H.policy_sha256(SEED_HOOKS)
    looser = {**SEED_HOOKS, "hooks": [{**SEED_HOOKS["hooks"][0], "max_per_run": 4}]}
    cases = [(SEED_HOOKS, tree_sha, "delivered", None),
             (looser, tree_sha, "refused", f"is not the validated tree's {tree_sha}"),  # rewritten before the sidecar read it
             (SEED_HOOKS, "", "refused", "the validated tree has no hooks policy"),
             (SEED_HOOKS, None, "refused", "passed no digest"),
             (None, tree_sha, "refused", "was not delivered"),
             (None, "", "absent", None)]
    for i, (doc, sha, source, why) in enumerate(cases):
        ws, data = _ws(tmp_path / str(i), hooks=doc), tmp_path / str(i) / "d"
        forced = {"profile": "stock+programs", "persist": True, "c10_active": True}
        app = (SidecarApp(directory=ws, data_root=data, secret_path=data.parent / "secret", forced=forced) if sha is None
               else _app(ws, data, forced={**forced, "c11_hooks_sha256": sha}))
        view = app._hooks_view()
        assert view["source"] == source and view["enabled"] is (source == "delivered"), (i, view)
        assert why is None or any(why in e for e in view["errors"]), (i, view)
        assert (app.handle("session.open", {"sessionID": "s1"})["hookTriggers"] != []) is (source == "delivered")
        if source != "delivered":
            assert not _observe(app, "s1", 1).get("hooksPending")
    assert len(rt.calls) == 0
    with pytest.raises(ValueError, match="c11_hooks_sha256"):
        _app(_ws(tmp_path / "bad"), tmp_path / "bad" / "d", forced={"profile": "stock+programs", "c11_hooks_sha256": 7})


def test_the_launcher_passes_the_trees_hooks_digest_and_the_episode_wall_time(tmp_path: Path) -> None:
    from core.launcher import JavaOpencodeLauncher as JL
    from core.substrate_v2 import Install

    for tree, want in ((seed_program_tree(), H.policy_sha256(SEED_HOOKS)), (seed_program_tree(hooks=False), "")):
        opts: dict[str, Any] = {"features": True}
        JL._mark_hooks_settings(opts, Install(staging_dir=tmp_path, fingerprint="fp", tree=tree), wall_s=900)
        assert opts == {"features": True, "c11_hooks_sha256": want, "run_wall_s": 900.0}
    plain: dict[str, Any] = {"profile": "x"}
    JL._mark_hooks_settings(plain, Install(staging_dir=tmp_path, fingerprint="fp", tree=seed_program_tree()), wall_s=900)
    JL._mark_hooks_settings(None, Install(staging_dir=tmp_path, fingerprint="fp", tree=seed_program_tree()), wall_s=900)
    assert plain == {"profile": "x"}  # no plugin features: no sidecar, nothing to set
    text = (PROTO / "plugin" / "src" / "features.ts").read_text(encoding="utf-8")
    assert '"c11_hooks_sha256",' in text and '"run_wall_s",' in text  # the plugin forwards both


def test_the_hook_wall_bound() -> None:
    assert H.hook_timeout_s(60, remaining_s=None) == 60.0
    assert H.hook_timeout_s(900, remaining_s=None) == H.HOOK_MAX_WALL_S == 120.0
    assert H.hook_timeout_s(60, remaining_s=100) == 40.0  # remaining - HOOK_WALL_MARGIN_S
    assert H.hook_timeout_s(60, remaining_s=69) is None  # under HOOK_MIN_WALL_S: skipped


def test_hook_runs_are_bounded_by_the_episodes_remaining_wall_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review L3: each hook program run gets min(contract timeout_s, 120 s, the episode's remaining `run_wall_s` - 60 s),
    counted from the episode's first model request; with too little left the trigger is a recorded `no_time` skip
    (no invocation is used up). A C10 continuation (a request after the session went idle) is a new episode. Hook
    wall seconds are in the coverage telemetry."""
    rt = FakeRuntime(monkeypatch, {"triage_build_log": lambda: ("verified", TRIAGE_OK)})
    now = [10_000.0]
    ws, data = _ws(tmp_path), tmp_path / "d"
    app = _app(ws, data, forced={"profile": "stock+programs", "persist": True, "c10_active": True, "run_wall_s": 200},
               clock=lambda: now[0])
    _render(app, "s1", 1)  # the episode starts
    now[0] += 100
    _fail_and_run(app, "s1", 1)
    assert rt.calls[-1]["timeout_s"] == 40.0  # 200 - 100 - 60 < the seed's 60 s
    call = _record(data)["program_calls"][0]
    assert call["hook_timeout_s"] == 40.0 and call["program_hash"] == \
        load_program_from_tree(seed_program_tree(), "triage_build_log").content_hash  # still the delivered program
    now[0] += 40  # 60 s left: less than the margin plus the minimum
    _render(app, "s1", 2)
    _fail_and_run(app, "s1", 2)
    assert len(rt.calls) == 1 and (TRIAGE, "skipped", "no_time") in _events(data)
    assert app._hooks_view()["invocations"][TRIAGE] == 1  # a skip uses no invocation
    app.handle("session.activity", {"sessionID": "s1"})  # the episode ends (the plugin's idle hook)
    now[0] += 3600
    _render(app, "s1", 3)  # a C10 continuation: a new episode with its own wall time
    now[0] += 10
    _fail_and_run(app, "s1", 3)
    assert len(rt.calls) == 2 and rt.calls[-1]["timeout_s"] == 60.0
    rec = _record(data)
    assert rec["program_coverage"]["hook_wall_s"] == 0.02 and rec["program_coverage"]["hook_calls"] == 2
    done = [e for e in rec["hook_events"] if e["event"] == "completed"]
    assert len(done) == 2 and all(isinstance(e["wall_s"], float) for e in done)
    assert [e["timeout_s"] for e in rec["hook_events"] if e["event"] == "invoked"] == [40.0, 60.0]


@needs_bwrap
def test_the_seed_triage_program_runs_as_a_hook_in_the_real_sandbox(tmp_path: Path) -> None:
    """The unpatched path: the seed program in Bubblewrap, its kernel oracle, the scripted sub-model through the broker."""
    seen: list[dict[str, Any]] = []

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        seen.append(params)
        return {"text": "CATEGORY: ASSERTION_FAILURE\nFRAME: Calc.add", "cost": 0.0001, "tokens": {"output": 4}}

    data = tmp_path / "d"
    app = _app(_ws(tmp_path), data, plugin_call=plugin_call)
    _render(app, "s1", 1)
    _fail_and_run(app, "s1", 1)
    call = _record(data)["program_calls"][0]
    assert call["invoked_by"] == f"hook:{TRIAGE}" and call["accepted"] and call["oracle_verified"] is True and call["sandboxed"]
    assert seen and all(p["role"] == "program_sub" for p in seen) and call["subcalls_dispatched"] == len(seen)
    assert f"{CALC_REL}:5" in _tail(_render(app, "s1", 2))


def _oc_ws(root: Path, hooks: Mapping[str, Any], programs: tuple[str, ...] = SEED_PROGRAM_NAMES) -> Path:
    from core import qualify_p as Q

    base = Q._workspace(root)
    shutil.rmtree(base)
    ws = _ws(root, hooks=hooks, programs=programs)
    assert ws == base
    (ws / "build.log").write_text(LOG)
    mvnw = ws / "mvnw"
    mvnw.write_text("#!/bin/sh\ncat \"$(dirname \"$0\")/build.log\"\nexit 1\n")
    os.chmod(mvnw, 0o755)
    return ws


def _requests_text(reqs: list[dict[str, Any]]) -> list[str]:
    return [json.dumps(r["body"]) for r in reqs]


def _skip_without_opencode() -> None:
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN

    if os.environ.get("EVOH_SKIP_SLOW") == "1":
        pytest.skip("slow: real opencode serve")
    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("opencode v2.4.4 or the evoh venv is missing")


@needs_bwrap
def test_real_opencode_a_failing_test_command_triggers_triage_and_the_next_request_carries_it(tmp_path: Path) -> None:
    """End to end: the stream's forced settings through the plugin's allowlist (`c11_hooks`), the shell result observed
    for a programs-only session, `session.hooks` awaited in `tool.execute.after`, and the hook block in the NEXT model
    request, after the history. With `c11_hooks: false` the same run gets no block and no hook call."""
    from core import qualify_p as Q
    from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder, Step

    _skip_without_opencode()
    for hooks_on in (True, False):
        root = tmp_path / ("on" if hooks_on else "off")
        ws = _oc_ws(root, SEED_HOOKS)
        steps = [Step("tool", tool="shell", args={"command": "./mvnw -o -q test", "description": "run the tests"}),
                 Step("text", "Done.")]
        features = {"profile": "stock+programs", "capture": False, "persist": True, "c11_hooks_sha256": _delivered_sha(ws),
                    "program_sub_model": f"{PROVIDER_ID}/{MODEL_ID}", **({} if hooks_on else {"c11_hooks": False})}
        with MockProvider(ScriptedResponder(steps, aux_text="CATEGORY: ASSERTION_FAILURE\nFRAME: Calc.add")) as mock:
            svc = Q._service(root, ws, mock, features=features)
            with svc as client:
                ep = Q._episode(svc, client, root / "ep", "Fix the failing test in demo.Calc.")
            reqs = mock.agent_requests()
        assert ep.stop_reason == "completed" and len(reqs) == 2, ep
        first, second = _requests_text(reqs)
        rec = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())
        assert H.HOOK_BLOCK_HEADER not in first
        if not hooks_on:
            assert H.HOOK_BLOCK_HEADER not in second and rec["program_calls"] == []
            assert rec["c11_hooks"]["source"] == "disabled"  # the forced setting reached the sidecar
            continue
        assert H.HOOK_BLOCK_HEADER in second and f"{CALC_REL}:5" in second, second[-3000:]
        msgs = reqs[1]["body"]["messages"]
        tool_at = max(i for i, m in enumerate(msgs) if m.get("role") == "tool")
        hook_at = max(i for i, m in enumerate(msgs) if H.HOOK_BLOCK_HEADER in json.dumps(m))
        assert hook_at == len(msgs) - 1 and hook_at > tool_at  # the tail, after the tool result that triggered it
        call = rec["program_calls"][0]
        assert call["invoked_by"] == f"hook:{TRIAGE}" and call["accepted"] and call["oracle_verified"] is True
        assert [e["turn"] for e in rec["hook_events"] if e["event"] == "injected"] == [2]


FLAG_PROGRAM_PY = '''import re


def _types(params):
    return [part.split()[-2] for part in params.split(",") if len(part.split()) >= 2]


def run(args, context, llm_query):
    cls = str(args.get("class_name") or "").split(".")[-1]
    raw = str(args.get("method_name") or "")
    method = raw.split("(")[0].strip()
    want = [t.strip() for t in raw[len(method):].strip().strip("()").split(",") if t.strip()] if "(" in raw else None
    files = context.get("files") or {}
    rel = next((r for r in sorted(files) if r.endswith("/" + cls + ".java")), None)
    if rel is None or not method:
        return {"abstained": True, "reason": "class or method not found", "fallback": "grep the sources",
                "entry_points": [], "pointers": []}
    decls = []
    for i, line in enumerate(files[rel].splitlines(), 1):
        m = re.search(r"\\b" + re.escape(method) + r"\\s*\\(([^)]*)\\)\\s*\\{", line)
        if m and "return" not in line:
            decls.append((i, m.group(1)))
    target = next((d for d in decls if want is None or _types(d[1]) == want), None)
    if target is None:
        return {"abstained": True, "reason": "no such overload", "fallback": "grep the sources",
                "entry_points": [], "pointers": []}
    tptr = rel + ":" + str(target[0])
    entries = [{"file": rel, "line": target[0], "class_name": cls, "method": method, "params": target[1],
                "relation": "overload", "pointer": tptr}]
    calls = 0
    for i, params in decls:
        if (i, params) == target:
            continue
        ptr = rel + ":" + str(i)
        reply = llm_query("Target method (being changed): " + cls + "." + method + "(" + target[1] + ") declared in " + tptr
                          + "\\nCandidate: " + method + "(" + params + ") declared in " + ptr + "\\nSAME_CHANGE?")
        entries.append({"file": rel, "line": i, "class_name": cls, "method": method, "params": params, "relation": "overload",
                        "pointer": ptr, "lm_same_change": "yes" if "YES" in str(reply).upper() else "no", "lm_call": calls})
        calls += 1
    return {"abstained": False, "summary": str(len(entries)) + " overload(s)", "same_change_target": {"pointer": tptr},
            "entry_points": entries, "pointers": [e["pointer"] for e in entries]}
'''
FLAG_PROGRAM_MD = """# C11 LM Program: `flag_same_change`

## Applicability
Flag the overloads of an edited method that may need the same change. Applies to Java sources.

## Input Schema
- `class_name` (string, required): the class.
- `method_name` (string, optional): the method, with its parameter types.
- Sufficient context: the class's own source file.

## Bounded Output
A JSON object with `entry_points` (each with a `path:line` pointer), `same_change_target` and `pointers`.

## Correctness Check
- oracle: java_entry_point
Every entry must be a declaration of the method in the class, with the kernel's relation.

## Abstention and Fallback
Abstains without a class or method. Fallback: grep the sources.

## Limits
- `max_sub_calls`: 4
- `max_fan_out`: 1
- `max_input_chars`: 2000
- `max_output_chars`: 4000
- `max_tokens_per_call`: 16
- `timeout_s`: 30

## Sub-call Contract
Answer SAME_CHANGE: YES or SAME_CHANGE: NO.

## Tests
- known_local demo: args={"class_name": "Calc", "method_name": "add"} expect={"min_entries": 1}
- unseen_composition demo: args=[{"class_name": "Calc", "method_name": "add"}, {"class_name": "Calc"}] expect={"min_entries": 0}
"""


@needs_bwrap
def test_real_opencode_the_finish_hook_runs_before_idle_and_its_result_reaches_the_continuation_only(tmp_path: Path) -> None:
    """The C10 interaction end to end: the executor edits a method and finishes; the idle hook runs the finish hook
    (an editor-style program; the real sandbox, a scripted sub-model) BEFORE the session goes idle, so the slot is
    recorded when the episode returns, i.e. before any C10 decision. The episode makes exactly its scripted requests
    (no turn is added); the continuation sent in the same session (as C10 does) carries the flagged overload in its
    first request, after the continuation message."""
    from core import qualify_p as Q
    from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder, Step

    _skip_without_opencode()
    root = tmp_path / "finish"
    hooks = {"schema": H.C11_HOOKS_SCHEMA, "max_injected_chars": 2000,
             "hooks": [{"name": "same_change_on_finish", "program": "flag_same_change", "trigger": "finish_requested", "max_per_run": 1}]}
    ws = _oc_ws(root, hooks, programs=())
    prog = ws / ".evoh" / "programs" / "flag_same_change"
    prog.mkdir(parents=True)
    (prog / "program.py").write_text(FLAG_PROGRAM_PY)
    (prog / "PROGRAM.md").write_text(FLAG_PROGRAM_MD)
    edited = CALC.replace("return a - b;", "return a + b;")
    steps = [Step("tool", tool="write", args={"path": CALC_REL, "content": edited}), Step("text", "Fixed."), Step("text", "Checked.")]
    features = {"profile": "stock+programs", "capture": False, "persist": True, "program_sub_model": f"{PROVIDER_ID}/{MODEL_ID}",
                "c10_active": True,  # as the launcher sets it when C10 runs with the tree's policy
                "c11_hooks_sha256": _delivered_sha(ws), "run_wall_s": 900.0}
    with MockProvider(ScriptedResponder(steps, aux_text="SAME_CHANGE: YES")) as mock:
        svc = Q._service(root, ws, mock, features=features)
        with svc as client:
            ep1 = Q._episode(svc, client, root / "ep1", "Fix Calc.add for ints.")
            n1 = len(mock.agent_requests())
            rec1 = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())
            ep2 = Q._episode(svc, client, root / "ep2", "EvoH required checks (bounded revision 1 of 1): run the tests.",
                             session_id=ep1.session_id)
        reqs = mock.agent_requests()
    assert (ws / CALC_REL).read_text() == edited and ep1.stop_reason == ep2.stop_reason == "completed"
    assert n1 == 2 and len(reqs) == 3  # the hook added no turn and no request
    assert all(H.HOOK_BLOCK_HEADER not in t for t in _requests_text(reqs[:2]))
    slot = rec1["hook_slots"]["same_change_on_finish"]  # ready before the session went idle (before a C10 decision)
    assert slot["deliveries"] == 0 and f"{CALC_REL}:7" in "\n".join(slot["lines"])
    cont = reqs[2]["body"]["messages"]
    # The block is the tail of the continuation's first request: after the continuation message (on this route
    # OpenCode appends the per-turn state to the last user message as a `<system-update>`).
    last = json.dumps(cont[-1])
    assert "bounded revision 1 of 1" in last and last.index("bounded revision 1 of 1") < last.index(H.HOOK_BLOCK_HEADER)
    assert all(H.HOOK_BLOCK_HEADER not in json.dumps(m) for m in cont[:-1])
    assert f"Calc.add(long, long) [overload] at {CALC_REL}:7" in last
    assert f"{CALC_REL}:4" not in last  # the edited method itself is not listed
    rec = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())
    call = rec["program_calls"][0]
    assert call["invoked_by"] == "hook:same_change_on_finish" and call["oracle_verified"] is True and call["subcalls_dispatched"] == 1
    assert call["hook_inputs"]["method_name"] == "add(int, int)" and call["hook_inputs"]["change"] == "body"
    assert call["hook_timeout_s"] == 30.0 and rec["program_coverage"]["hook_wall_s"] > 0  # bounded and reported
