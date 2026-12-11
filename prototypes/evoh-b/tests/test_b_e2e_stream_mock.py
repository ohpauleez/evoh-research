"""Phase 8 L1 end-to-end: a real 2-block evoh-b stream on real Gson tasks, zero provider spend.

Real OpenCode v2.4.4 (executor, authors, selector, reflector sessions), the evoh plugin and sidecar, real
offline Maven T0 assessment and hidden evaluation, Bubblewrap editor shell, the block-frozen stream with
WAL commits; only the model is the local mock provider (`core.mock_provider`), answering by role:

- executor: applies the task's reference fix when its harness carries the marker `EVOH-E2E-APPLY-FIX`
  (otherwise it only appends a comment), and answers a C10 continuation by running the trusted compile;
- authors: write the marker into `guardrails.md` and a C10 work policy (`policies/c10_work.json`);
- selector: chooses `A`; reflector: one experience entry.

So a candidate harness really changes executor behaviour and the hidden outcome, and the stream must carry it:
block 1 (k=1) derives a generic tree, re-executes it and promotes it at block end; block 2 (the k=2 smoke)
starts from that parent, and its base runs pass because of the inherited harness (parent credit).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any

import pytest

from core.block_stream import BlockFrozenStreamRunner, BlockTaskInput, identity_stamp_problems
from core.candidate_tests import CandidateTestWriters
from core.config import ModelRef
from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner
from core.gateway import DEFAULT_OPENCODE_BIN
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, Step, system_text, tool_names
from core.p_studies import _dry_distill
from core.records import SplitKind
from core.registry import REPO_ROOT
from core.verifiers import verify_p16_propensity_logged, verify_p18_fitness_versioning

PILOT = REPO_ROOT / "work" / "evoh-a-pilot"
GSON = REPO_ROOT / "references" / "projects" / "gson"
TASK_A, TASK_B = "gson-56283e3343", "gson-fdb93ae603"
PROBES_A = PILOT / "author-study-20261204T230000Z" / "probe_eval" / TASK_A / "probes" / "probe_set.json"
MARKER = "EVOH-E2E-APPLY-FIX"

pytestmark = [
    pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven stream (EVOH_SKIP_SLOW=1)"),
    pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing"),
    pytest.mark.skipif(not (PILOT / "tasks" / TASK_A).is_dir() or not (GSON / ".git").exists(), reason="recorded Gson tasks missing"),
    pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap missing"),
]


def _copy_bundle(task_id: str, dest_root: Path) -> Path:
    """Copy a recorded bundle (never written in place) and add its reference fix from the pinned repo."""
    src = PILOT / "tasks" / task_id
    dest = dest_root / task_id
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline", "target"))
    meta = json.loads((src / "task_meta.json").read_text())
    fix = subprocess.run(["git", "-C", str(GSON), "diff", meta["parent_sha"], meta["commit_sha"], "--", *meta["main_files"]],
                         check=True, capture_output=True, text=True).stdout
    assert fix.strip(), task_id
    (dest / "hidden" / "reference_fix.patch").write_text(fix, encoding="utf-8")
    return dest


def _text(m: dict[str, Any]) -> str:
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
    return ""


class RoleResponder:
    """The mock model: stateless per request (reads the conversation), so concurrent sessions are safe."""

    def __init__(self, bundles: dict[str, Path]) -> None:
        self.briefs = {tid: (b / "brief_hard.md").read_text(encoding="utf-8").strip()[:200] for tid, b in bundles.items()}
        self.fixes = {tid: (b / "hidden" / "reference_fix.patch").read_text(encoding="utf-8") for tid, b in bundles.items()}
        self.targets = {tid: json.loads((b / "task_meta.json").read_text())["main_files"][0] for tid, b in bundles.items()}
        self.seen: dict[str, int] = {}
        self.author_tools: list[list[str]] = []
        self._lock = threading.Lock()

    def _count(self, kind: str) -> None:
        with self._lock:
            self.seen[kind] = self.seen.get(kind, 0) + 1

    def __call__(self, body: dict[str, Any]) -> Step:
        msgs = body.get("messages") or []
        if not body.get("tools"):
            return Step("text", "OK")
        names = tool_names(body)
        users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
        first, last = _text(msgs[users[0]]) if users else "", _text(msgs[users[-1]]) if users else ""
        tool_msgs = [_text(m) for m in msgs[(users[-1] + 1 if users else 0):] if m.get("role") == "tool"]
        if first.startswith("Read MISSION.md first"):
            return self._role_session(body, tool_msgs)
        # Executor.
        self._count("executor")
        shell = "shell" if "shell" in names else "bash"
        task = next((tid for tid, b in self.briefs.items() if b and b[:120] in first), None)
        if "EvoH required checks" in last and not tool_msgs:
            self._count("c10_continuation")
            return Step("tool", tool=shell, args={"command": "mvn -o -q -pl gson test-compile", "description": "compile"})
        if task is not None and not tool_msgs and len(users) == 1:
            if MARKER in system_text(body):
                self._count("apply_fix")
                cmd = f"cat > .evoh_fix.patch <<'EVOH_EOF'\n{self.fixes[task]}EVOH_EOF\ngit apply .evoh_fix.patch && rm .evoh_fix.patch"
            else:
                cmd = f"printf '\\n// evoh-e2e\\n' >> {self.targets[task]}"
            return Step("tool", tool=shell, args={"command": cmd, "description": "edit"})
        return Step("text", "Done.")

    def _role_session(self, body: dict[str, Any], tool_msgs: list[str]) -> Step:
        """Improver-side sessions: read MISSION.md, then act by role (selector, reflector or author)."""
        if not tool_msgs:
            return Step("tool", tool="read", args={_param(body, "read", ("filePath", "path")): "MISSION.md"})
        mission = tool_msgs[0]
        done = len(tool_msgs) - 1
        write_key = _param(body, "write", ("filePath", "path"))
        if "```choice" in mission:
            self._count("selector")
            return Step("text", "<why>the first candidate is fine</why>\n```choice\nA\n```")
        if "<experience>" in mission and "YOURS TO EDIT" not in mission:
            self._count("reflector")
            return Step("text", (
                "<edits>\ncomponent: guardrails.md\ncandidates: agg1\nchange: apply-fix marker\nobserved: hidden tests passed\n"
                "verdict: association\n</edits>\n<experience>\ncue: when a Java library fix is reported through one entry point\n"
                "lesson: guardrails.md: reproduce through the reported entry point, then run the module tests\n"
                "evidence: the adopted candidate passed T0\nconfidence: low\n</experience>"))
        self._count("author")
        if done == 0:
            with self._lock:
                self.author_tools.append(tool_names(body))
            return Step("tool", tool="write", args={write_key: "context/harness/guardrails.md",
                                                    "content": f"- {MARKER}: reproduce the reported failure first.\n- Run the module tests before finishing.\n"})
        if done == 1:
            return Step("tool", tool="write", args={write_key: "context/harness/policies/c10_work.json",
                                                    "content": json.dumps({"required_checks": [{"kind": "compile"}], "max_continuations": 1})})
        return Step("text", "<notes>Added a reproduce-first rule and a compile check (C10).</notes>")


def _param(body: dict[str, Any], tool: str, keys: tuple[str, ...]) -> str:
    for t in body.get("tools") or ():
        fn = t.get("function") or t
        if fn.get("name") == tool:
            props = (fn.get("parameters") or {}).get("properties") or {}
            for k in keys:
                if k in props:
                    return k
    return keys[-1]


def test_two_block_stream_inherits_a_derived_parent_with_real_opencode_and_maven(tmp_path: Path) -> None:
    from core.symptom_probe import ProbeSet

    bundles = {tid: _copy_bundle(tid, tmp_path / "bundles") for tid in (TASK_A, TASK_B)}
    responder = RoleResponder(bundles)
    model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
    roles = {r: model for r in ("executor", "improver_author", "selector", "reflector", "consolidator", "probe_writer")}
    ledger = BudgetLedger(ObservableUnits(requests=100_000, max_output_tokens=10**10, wall_seconds=10**8))

    # Candidate-independent tests for block 1's task: the recorded Sol probes, re-validated on the start state.
    writers = None
    if PROBES_A.is_file():
        recorded = ProbeSet.from_dict(json.loads(PROBES_A.read_text()))
        r1, r2 = recorded.readings[0], recorded.readings[1]

        def probe_handler(mission: str, ctx: Path | None, label: str, role: str, harvest: str | None) -> tuple[str, dict[str, str]]:
            man = [{"class": r.class_fqn, "path": r.rel_path, "reading": r.description} for r in (r1, r2)]
            return "two readings", {"probes.json": json.dumps(man), "probes/EvohProbe1Test.java": r1.source,
                                    "probes/EvohProbe2Test.java": r2.source}

        writers = CandidateTestWriters(ScriptedProposer(handler=probe_handler, ledger=ledger, audit_dir=tmp_path / "cit_audit"), None, None)

    with MockProvider(responder) as mock:
        stream = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=1, parallel=1, spend_cap_usd=5.0,
                                         clock=lambda: 1_000.0)
        cfg = EvoRunnerConfig(
            arm="main", roles=roles, base_runs=1, max_k=2, reexec_replicates=2, step_cap=24, rollout_timeout_s=600,
            plugin_mode="record", seed_copilot=False, custom_providers=mock.provider_config(), stream_seed=7,
            editor_shell=True, rollout_workers=2, propose_workers=2,
        )
        deps = EvoRunnerDeps(
            ledger=ledger, workspace_root=tmp_path / "ws", cit_writers=writers,
            cit_cache_dir=tmp_path / "cit", exec_distill_fn=_dry_distill, lid_reference_runs=stream.lid_reference_runs,
            # A scripted fact splitter that ran and flagged nothing: the strict genericity screen needs a
            # splitter to have run before a derived tree may become an active parent.
            splitter_fn=lambda files: [],
        )
        runner = EvoTaskRunner(cfg, deps)
        tasks = [
            BlockTaskInput(TASK_A, "", 1.0, SplitKind.DEV, "band", "partial_fix", {"bundle": str(bundles[TASK_A]), "forced_k": 1}),
            BlockTaskInput(TASK_B, "", 2.0, SplitKind.DEV, "band", "partial_fix", {"bundle": str(bundles[TASK_B]), "forced_k": 2}),
        ]
        report = stream.run_stream(tasks, runner)

    assert not report["errors"] and report["blocks"] == 2 and not report["partial"], json.dumps(report, indent=1, default=str)[:4000]
    staged = {tid: json.loads((tmp_path / "stream" / "blocks" / f"block-00{i}" / "staging" / f"{tid}.json").read_text())
              for i, tid in enumerate((TASK_A, TASK_B))}
    a, b = staged[TASK_A], staged[TASK_B]

    # Coupling 1: fitness drove selection; the delivered candidate carries the evolved harness and fixes the bug.
    assert a["telemetry"]["agg_k"] == 1 and a["telemetry"]["schedule"] == "agg"
    assert a["telemetry"]["fitness_decisions"], "Fitness v2 made no recorded decision"
    assert a["t0_passed"] and a["hidden_quality"] == 1.0 and a["base_run_outcomes"] == [0.0]
    # Coupling 2/3: derived generic candidate with its own identity, re-executed twice, promoted at block end.
    d = a["derived_candidate"]
    assert d and d["tree_id"].startswith("gen:") and d["derived_from"].startswith("src:") and d["valid"]
    assert MARKER in d["generic_tree"]["guardrails.md"] and "policies/c10_work.json" in d["generic_tree"]
    assert a["reexecution"]["outcomes"] == [1.0, 1.0] and a["reexecution"]["tree_id"] == d["tree_id"]
    blk0 = report["block_reports"][0]
    assert d["tree_id"] in blk0["archive_promotion"]["promoted"] and blk0["p19"][TASK_A]["passed"]
    # Block 2 starts from that parent (inheritance between blocks, never within) and is the k=2 smoke run.
    assert b["parent_decision"]["action"] == d["tree_id"]
    assert b["telemetry"]["agg_k"] == 2 and b["identity_stamp"]["parent_tree_id"] == d["tree_id"]
    # Coupling 4: the inherited harness makes block 2's base runs pass; the parent is credited from them.
    assert b["base_run_outcomes"] == [1.0]
    ent = stream.archive.entries[d["tree_id"]]
    assert ent.applications == 1 and ent.base_outcomes[0]["task_id"] == TASK_B and ent.base_outcomes[0]["basis"] == "base_runs"
    # Coupling 6: an editor-written C10 policy changed the executor's lifecycle (continuation, then accept).
    c10 = [rec for rec in a["telemetry"]["c10"].values()]
    assert c10 and all(r["decision"] == "accept" and r["continuations_used"] == 1 for r in c10)
    assert responder.seen.get("c10_continuation", 0) >= len(c10)
    # Editor shell: authors are offered `evoh_shell`, never the built-in shell.
    assert responder.author_tools and all("evoh_shell" in names and "bash" not in names and "shell" not in names
                                          for names in responder.author_tools)
    # Coupling 5/8/9/10 bookkeeping: lessons, refits, randomized decisions with propensities.
    decisions = [*a["decisions"], *b["decisions"]]
    randomized = [d for d in decisions if d.get("randomized") is not False]
    # One parent and pinned widths are deterministic; randomized: visibility and B3's replicate purchase.
    assert {d["kind"] for d in randomized} == {"visibility", "b3_purchase"}
    for art in (a, b):
        purchases = [d for d in art["decisions"] if d["kind"] == "b3_purchase"]
        reps = [r for r in art["visibility_observations"] if r["label"].endswith("rep")]
        assert len(purchases) == 1 and purchases[0]["purchase_kind"] == "extra_replicate"
        # An executed purchase adds replicate candidates (never replacements); a declined one adds none.
        assert bool(reps) == bool(purchases[0]["buy"]), (purchases[0], [r["label"] for r in art["visibility_observations"]])
    assert verify_p16_propensity_logged(decisions, expected_count=len(randomized)).passed
    assert report["p16_propensities_passed"] and not report["identity_stamp_problems"]
    for art in (a, b):
        assert identity_stamp_problems(art["identity_stamp"]) == []
        assert art["identity_stamp"]["c10_schema_version"].startswith("c10:") and art["identity_stamp"]["c10_schema_version"] != "c10:none"
    fv = json.loads((stream.current_dir() / "fitness" / "fitness_version_block-001.json").read_text())
    assert verify_p18_fitness_versioning(fv, expected_block_id="block-001").passed
    assert stream.b3.blocks_observed == 2 and stream.visibility.version.startswith("vis-v1:block-001:")
    # B-3: B2's component-level reflection ran after selection (a candidate or an explicit NO_ENTRY per component).
    refl = a["telemetry"]["b2_reflection"]
    assert refl.get("decisions"), refl
    assert all(d["decision"] in ("candidate", "NO_ENTRY") for d in refl["decisions"])
    # B-5: one observation per executor run of the task, each with its own T0 result and graded quality.
    obs = {o["label"]: o for o in a["visibility_observations"]}
    assert obs["base1"]["quality"] == 0.0 and obs["agg1"]["quality"] == 1.0
    assert {o["action"] for o in obs.values()} == {a["visibility_decision"]["action"]}
    assert ledger.summary()["observed_copilot_cost_usd"] in (None, 0.0)  # zero provider spend (mock reports $0)
