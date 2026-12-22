"""P5 randomized lesson inclusion (the B-4 causal arm; work/evoh-b/lid-eval/README.md, `core/lesson_randomization.py`).

Critical properties, each with a test:
- (R1) Every inclusion decision logs the exact, reproducible propensity of its executed action (P16), and the shown
  share over many seeds matches the declared probability.
- (R2) Improver scope: an omitted lesson is never rendered to the stage's editors, records no exposure and cannot be
  cited; a shown lesson is rendered and recorded as before.
- (R3) Executor scope: one decision per (task, lesson), applied by the sidecar to the lesson block and `evoh_recall`
  alike, so every run of the task sees the same lesson set; omitted lessons are never injected nor exposed, and the
  runner stages one decision per lesson from the sidecar records (a setting that never reaches the sidecar is
  detected).
- (R4) Off (the default): staged artifacts are those of the code without P5, and stream identities are unchanged.
- (R5) Estimators: unbiased on synthetic data with known effects (including lessons that share one outcome), with
  effective sample size, overlap and clipping reported, task-cluster intervals, and missing outcomes excluded.

Zero spend: fake launchers and editors (`tests/test_b_design_conformance.py`), an in-process sidecar, no model calls.
"""
from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path
import random
import re
import shutil
import statistics
from typing import Any, Mapping

import pytest

from core import lesson_randomization as LR
from core.b2_library import LessonCandidate
from core.block_stream import BlockFrozenStreamRunner, StagedTaskArtifacts, compose_stream_identity
from core.config import DEFAULT_MECHANISMS, PACKAGE_CONFIG_PATH, identity_mechanisms, load_toml_layer, resolve_config
from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner, _seed
from core.exec_admission import AdmissionPolicy
from core.experience_bank import ManagedExperienceBank
from core.improver_adapter import ProposerReply
from core.ledger import BudgetLedger, ObservableUnits
from core.records import EvidenceClass, SourcePointer
from core.sidecar import SidecarApp
from core.substrate_v2 import Install, RunView
from core.verifiers import verify_p16_propensity_logged
from core.visibility_control import VisibilityPolicyV1, arm_to_executor_settings
from tests.test_b_design_conformance import (
    ROLES,
    TASK_A,
    TASK_B,
    FakeLauncher,
    ScriptedImprover,
    _bundle,
    _stream,
    _tasks,
    needs_tasks,
)

PROTO = Path(__file__).resolve().parents[1]
EXEC_SCOPE = "evoh/exec/java"
QUERY = "json writer serialize escaping null flush lenient unicode nested pretty"  # the executor's first user text
RECALL_QUERY = "lenient parse unicode nested arrays reading input"


def _plugin_forced_keys() -> tuple[str, ...]:
    """`FORCED_SETTING_KEYS` of the plugin: the only plugin options that reach the sidecar's `--forced-json`."""
    text = (PROTO / "plugin" / "src" / "features.ts").read_text(encoding="utf-8")
    body = re.search(r"export const FORCED_SETTING_KEYS = \[(.*?)\] as const;", text, re.S)
    assert body is not None
    return tuple(re.findall(r'"([^"]+)"', body.group(1)))


# ── (R1) decisions and propensities ─────────────────────────────────────────────────────────


def test_decision_rows_log_exact_reproducible_propensities_p16() -> None:
    rows = []
    for p in (0.5, 0.3):
        for i in range(40):
            seed = LR.improver_decision_seed(1234, "propose", 1, f"les:{i}")
            # The seed is the runner's `_seed` construction over the task seed, stage, round and lesson.
            assert seed == _seed(1234, "lesson_inclusion", "improver", "propose", 1, f"les:{i}")
            row = LR.decision_row(scope="improver", stage="propose", round_index=1, lesson_id=f"les:{i}", seed=seed, p=p)
            again = LR.decision_row(scope="improver", stage="propose", round_index=1, lesson_id=f"les:{i}", seed=seed, p=p)
            assert row == again  # reproducible from the logged seed alone
            assert row["shown"] is (random.Random(seed).random() < p)
            assert row["action"] == ("show" if row["shown"] else "omit")
            assert row["probabilities"] == {"show": p, "omit": round(1 - p, 12)}
            assert row["propensity"] == (p if row["shown"] else round(1 - p, 12))
            assert row["randomized"] is True and row["kind"] == "lesson_inclusion" and row["seed"] == seed
            rows.append(row)
    assert {r["shown"] for r in rows} == {True, False}
    res = verify_p16_propensity_logged(rows, expected_count=len(rows))
    assert res.passed, res.detail
    # The executor scope: one task-level seed; each lesson's decision depends on it and the lesson id only.
    setting = LR.executor_setting(99, 0.5)
    assert setting == {"seed": LR.executor_scope_seed(99), "p": 0.5}
    inc = LR.ExecutorInclusion.from_setting(json.loads(json.dumps(setting)))  # as the plugin forwards it (JSON)
    for lid in ("rev:a", "rev:b", "rev:c"):
        shown, seed = inc.decide(lid)
        assert seed == LR.derive_seed(setting["seed"], lid) and shown is LR.draw_shown(seed, 0.5)
        assert inc.decide(lid) == (shown, seed)


def test_shown_share_matches_p_and_decisions_are_independent_over_many_seeds() -> None:
    n = 4000
    for p in (0.5, 0.3):
        shown = [LR.decision_row(scope="executor", stage="task", round_index=None, lesson_id="rev:x",
                                 seed=LR.executor_decision_seed(LR.executor_scope_seed(s), "rev:x"), p=p)["shown"] for s in range(n)]
        share, se = sum(shown) / n, math.sqrt(p * (1 - p) / n)
        assert abs(share - p) < 4 * se, (p, share)
        # Two lessons of one task are decided independently: P(both shown) = p^2.
        both = sum(LR.ExecutorInclusion(LR.executor_scope_seed(s), p).decide("rev:x")[0]
                   and LR.ExecutorInclusion(LR.executor_scope_seed(s), p).decide("rev:y")[0] for s in range(n)) / n
        assert abs(both - p * p) < 4 * math.sqrt(p * p * (1 - p * p) / n), (p, both)
    imp = [LR.draw_shown(LR.improver_decision_seed(s, "compose", 1, "les:z"), 0.5) for s in range(n)]
    assert abs(sum(imp) / n - 0.5) < 4 * math.sqrt(0.25 / n)


@pytest.mark.parametrize("bad", [0, 0.0, 1, 1.0, -0.2, 1.5, True, float("nan"), "0.5", None])
def test_inclusion_probability_is_validated_in_the_open_unit_interval(bad: Any) -> None:
    with pytest.raises(ValueError, match="lesson_inclusion_p"):
        LR.validate_inclusion_p(bad)
    with pytest.raises(ValueError):
        EvoRunnerConfig(lesson_inclusion_p=bad)
    with pytest.raises(ValueError):
        LR.ExecutorInclusion.from_setting({"seed": 1, "p": bad})


def test_executor_setting_is_refused_unless_well_formed(tmp_path: Path) -> None:
    for bad in ({"seed": -1, "p": 0.5}, {"seed": True, "p": 0.5}, {"seed": "1", "p": 0.5}, {"seed": 1}, {"seed": 1, "p": 0.5, "x": 1}, [1, 0.5]):
        with pytest.raises(ValueError, match="exec_lesson_inclusion"):
            LR.ExecutorInclusion.from_setting(bad)
    (tmp_path / "ws").mkdir()
    with pytest.raises(ValueError, match="exec_lesson_inclusion"):  # the sidecar refuses it at start-up
        SidecarApp(directory=tmp_path / "ws", data_root=tmp_path / "d", secret_path=tmp_path / "s",
                   forced={"profile": "stock", "exec_lesson_inclusion": {"seed": 1}})


def test_p16_checks_lesson_inclusion_rows() -> None:
    good = LR.decision_row(scope="improver", stage="propose", round_index=1, lesson_id="les:a", seed=7, p=0.5)
    assert verify_p16_propensity_logged([good]).passed
    # A `shown` flag that is not the logged action, or a missing distribution, fails P16.
    for bad in ({**good, "shown": not good["shown"]}, {k: v for k, v in good.items() if k != "probabilities"},
                {k: v for k, v in good.items() if k != "shown"}):
        res = verify_p16_propensity_logged([bad])
        assert not res.passed and "lesson-inclusion" in res.detail, res.detail
    other = "omit" if good["action"] == "show" else "show"
    res = verify_p16_propensity_logged([{**good, "action": other, "shown": other == "show", "propensity": 0.4,
                                         "probabilities": {"show": 0.5, "omit": 0.5}}])
    assert not res.passed and "not the probability" in res.detail


# ── (R2) improver scope, end to end through the stream ───────────────────────────────────────


class _LabelledImprover(ScriptedImprover):
    """`ScriptedImprover` that also records which lesson ids each editor stage's context listed."""

    def __init__(self) -> None:
        super().__init__()
        self.seen_lessons: list[tuple[str, str, list[str] | None]] = []

    def call(self, mission: str, context_dir: Path | None, label: str, **kw: Any) -> ProposerReply:
        if kw.get("role", "improver_author") == "improver_author" and "```choice" not in mission and context_dir is not None:
            f = Path(context_dir) / "lessons.md"
            ids = re.findall(r"^## `([^`]+)`", f.read_text(encoding="utf-8"), re.M) if f.is_file() else None
            with self.lock:
                self.seen_lessons.append((str(kw.get("task_id")), label, ids))
        return super().call(mission, context_dir, label, **kw)


def _reflect_with_pointers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block 1's reflection writes library lessons (as in the coupling test), so block 2's editors retrieve them."""
    import core.b2_library as B2

    real = B2.reflect_on_task

    def reflect(**kw: Any) -> Any:
        rep, ptr = kw["report"], kw["d_class_pointer_id"]
        rows = tuple(dataclasses.replace(r, label="association", supporting_pointers=(ptr,)) for r in rep.edit_rows)
        return real(**{**kw, "report": dataclasses.replace(rep, edit_rows=rows)})

    monkeypatch.setattr(B2, "reflect_on_task", reflect)


def _runner(root: Path, stream: BlockFrozenStreamRunner, *, improver: ScriptedImprover, launcher_cls: type = FakeLauncher,
            launchers: list[Any] | None = None, **cfg_kw: Any) -> EvoTaskRunner:
    made = launchers if launchers is not None else []

    def factory(**kw: Any) -> Any:
        fl = launcher_cls(**kw)
        made.append(fl)
        return fl

    cfg = EvoRunnerConfig(arm="main", roles=ROLES, base_runs=1, max_k=1, reexec_replicates=2, editor_shell=False,
                          rollout_workers=1, propose_workers=1, purchases=(), **cfg_kw)
    deps = EvoRunnerDeps(ledger=BudgetLedger(ObservableUnits(requests=10**6, max_output_tokens=10**10, wall_seconds=10**9)),
                         workspace_root=root / "ws", launcher_factory=factory,
                         proposer_factory=lambda task, audit, prefix, roles: improver,
                         lid_reference_runs=stream.lid_reference_runs, splitter_fn=lambda files: [])
    return EvoTaskRunner(cfg, deps)


def _two_blocks(root: Path, **cfg_kw: Any) -> tuple[dict[str, Any], dict[str, Any], _LabelledImprover, list[Any], dict[str, Any]]:
    if root.exists():
        shutil.rmtree(root)
    bundles = {t: _bundle(t, root / "b") for t in (TASK_A, TASK_B)}
    stream = _stream(root)
    improver, launchers = _LabelledImprover(), []
    report = stream.run_stream(_tasks(bundles, [TASK_A, TASK_B]), _runner(root, stream, improver=improver, launchers=launchers, **cfg_kw))
    assert not report["errors"] and report["blocks"] == 2, report
    staged = {tid: json.loads((root / "stream" / "blocks" / f"block-{i:03d}" / "staging" / f"{tid}.json").read_text())
              for i, tid in enumerate((TASK_A, TASK_B))}
    return staged[TASK_A], staged[TASK_B], improver, launchers, report


def _stage_of(label: str) -> str:
    return "compose" if label.startswith("agg") else "propose"


@needs_tasks
def test_improver_omitted_lessons_are_never_rendered_exposed_or_cited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _reflect_with_pointers(monkeypatch)
    found = None
    for stream_seed in range(12):  # deterministic search for a stage whose lessons were partly shown
        a, b, improver, _l, report = _two_blocks(tmp_path / f"s{stream_seed}", mechanisms={"lesson_randomization": True},
                                                 stream_seed=stream_seed)
        rows = [d for d in b["decisions"] if d["kind"] == "lesson_inclusion"]
        if any({r["shown"] for r in rows if r["stage"] == st} == {True, False} for st in ("propose", "compose")):
            found = (stream_seed, a, b, improver, report, rows)
            break
    assert found is not None, "no seed gave a partly shown stage"
    stream_seed, a, b, improver, report, rows = found
    assert report["p16_propensities_passed"], report["p16_detail"]
    assert verify_p16_propensity_logged(b["decisions"]).passed
    task_seed = _seed(stream_seed, "block-001", TASK_B, "main")
    retrieval = {(e["stage"], e["t"]): e for e in b["telemetry"]["improver_retrieval"]}
    for stage in ("propose", "compose"):
        st_rows = [r for r in rows if r["stage"] == stage]
        entry = retrieval[(stage, 1)]
        # One decision per retrieved lesson, in retrieval order, each reproducible from the task seed.
        assert [r["lesson_id"] for r in st_rows] == entry["selected"] and [r["rank"] for r in st_rows] == list(range(len(st_rows)))
        for r in st_rows:
            assert r["scope"] == "improver" and r["round"] == 1 and r["p"] == 0.5 and r["propensity"] == 0.5
            assert r["seed"] == LR.improver_decision_seed(task_seed, stage, 1, r["lesson_id"])
            assert r["shown"] is LR.draw_shown(r["seed"], 0.5)
        shown = [r["lesson_id"] for r in st_rows if r["shown"]]
        omitted = [r["lesson_id"] for r in st_rows if not r["shown"]]
        assert entry["shown"] == shown and entry["omitted"] == omitted
        # Rendering: each of the stage's editors saw exactly the shown lessons (no lessons file when none was shown).
        seen = [ids for tid, label, ids in improver.seen_lessons if tid == TASK_B and _stage_of(label) == stage]
        assert seen and all(ids == (shown or None) for ids in seen), (stage, seen, shown)
        # Channels: exposure (and citation) only for shown lessons; the candidates each decision reached are logged.
        labels = sorted(st_rows[0]["candidates"])
        assert labels == (["dom1", "inv1"] if stage == "propose" else ["agg1"])
        assert all(r["candidates"][lbl] == f"{TASK_B}-main-{lbl}" for r in st_rows for lbl in labels)
        events = [e for e in b["improver_channel_events"] if e["stage_label"] in labels]
        assert sorted({e["lesson_id"] for e in events}) == sorted(shown)
        assert not {e["lesson_id"] for e in events} & set(omitted)
        assert all(e["lesson_id"] in shown for e in events if e["applied"])
    tele = b["telemetry"]["lesson_randomization"]
    assert tele["improver_decisions"] == len(rows) and tele["p"] == 0.5 and tele["problems"] == []
    # The stream's commit counted exposures from the staged events only (omitted lessons got none).
    assert report["block_reports"][1]["improver_channels"]["exposures"] == len(b["improver_channel_events"])
    # Block 1 retrieved nothing: no decision, nothing staged beyond the telemetry.
    assert not [d for d in a["decisions"] if d["kind"] == "lesson_inclusion"]

    # Extraction joins each decision with its stage's base-relative candidate outcome (B-3's quantity).
    units, problems = LR.extract_units(tmp_path / f"s{stream_seed}" / "stream")
    assert problems == {} and len(units) == len(rows) and {u.task_id for u in units} == {TASK_B}
    base_mean = statistics.mean(b["base_run_outcomes"])
    by_key = {(r["stage"], r["lesson_id"]): r for r in rows}
    for u in units:
        r = by_key[(u.stage[:-1], u.lesson_id)]
        qs = [b["telemetry"]["rewards"][rid] for rid in r["candidates"].values()]
        assert u.outcome == pytest.approx(statistics.mean(q - base_mean for q in qs))
        assert (u.shown, u.p_show, u.stage, u.scope) == (r["shown"], 0.5, f"{r['stage']}1", "improver")
    rep = LR.analyze_stream(tmp_path / f"s{stream_seed}" / "stream", n_boot=50)
    assert rep["units"]["improver"] == len(rows) and rep["pooled"]["improver"]["units"] == len(rows)
    assert rep["conformance_problems"] == {}


def _strip_p5(obj: Any) -> Any:
    """`obj` without the fields P5 adds when on (decision rows, log keys, telemetry, the forced setting)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("exec_lesson_inclusion", "lesson_randomization") or (k in ("shown", "omitted") and "selected" in obj):
                continue
            if k == "decisions" and isinstance(v, list):
                v = [d for d in v if not (isinstance(d, dict) and d.get("kind") == "lesson_inclusion")]
            out[k] = _strip_p5(v)
        return out
    if isinstance(obj, list):
        return [_strip_p5(x) for x in obj]
    return obj


@needs_tasks
def test_off_switch_stages_exactly_what_the_code_without_p5_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(R4) Off, nothing P5 adds appears anywhere. On with every lesson shown, the staged artifacts differ from the
    off run only by P5's declared additions, so the switch is a pure filter on what is shown."""
    _reflect_with_pointers(monkeypatch)
    a_off, b_off, imp_off, l_off, rep_off = _two_blocks(tmp_path / "off")
    text_off = json.dumps({"a": a_off, "b": b_off, "settings": [c["settings"] for fl in l_off for c in fl.calls]}, sort_keys=True)
    for marker in ("lesson_inclusion", "exec_lesson_inclusion", "lesson_randomization", '"omitted"', '"shown"'):
        assert marker not in text_off, marker
    assert rep_off["p16_detail"].startswith("verified explicit propensities on 2 ")  # parent + visibility only, as before

    monkeypatch.setattr(LR, "draw_shown", lambda seed, p: True)
    a_on, b_on, imp_on, l_on, rep_on = _two_blocks(tmp_path / "on", mechanisms={"lesson_randomization": True})
    assert any(d["kind"] == "lesson_inclusion" for d in b_on["decisions"])

    def norm(x: Any, root: Path) -> str:
        return json.dumps(_strip_p5(x), sort_keys=True).replace(str((root / "stream").resolve()), "<S>").replace(str(root), "<R>")

    assert norm(a_on, tmp_path / "on") == norm(a_off, tmp_path / "off")
    assert norm(b_on, tmp_path / "on") == norm(b_off, tmp_path / "off")
    assert imp_on.seen_lessons == imp_off.seen_lessons  # the editors saw the same lessons files
    assert (norm([c["settings"] for fl in l_on for c in fl.calls], tmp_path / "on")
            == norm([c["settings"] for fl in l_off for c in fl.calls], tmp_path / "off"))


# ── (R3) executor scope: sidecar and runner ──────────────────────────────────────────────────

LESSONS = [  # lexically distinct (the bank clusters similar candidates), each sharing a word with QUERY
    ("json escaping of html characters", "escape angle brackets before emitting output"),
    ("null handling in serializers", "check serializeNulls before writing a missing field"),
    ("flush ordering on close", "call flush after closing streaming adapters"),
    ("date serialize formats", "register a type adapter for calendar values"),
    ("lenient parse mode", "enable lenient mode when reading relaxed input"),
    ("pretty printing indentation", "set an indent string on the writer for readable output"),
    ("unicode escape sequences", "decode surrogate pairs explicitly in the reader"),
    ("nested array depth", "track nesting depth when reading arrays of arrays"),
]


def _exec_bank(root: Path) -> tuple[ManagedExperienceBank, str]:
    bank = ManagedExperienceBank(root, scope=EXEC_SCOPE)
    for i in range(1, len(LESSONS) + 2):
        bank.backend.store.register_pointer(f"ev:run{i}:1:x", kind="event", evidence_class=EvidenceClass.T0)
    cands = [LessonCandidate(candidate_id=f"c{i}", task_id=f"t{i}", group_id=f"g-t{i}", scope=EXEC_SCOPE, cue=cue, procedure=proc,
                             domain="java", task_type="bugfix", sources=(SourcePointer(f"ev:run{i + 1}:1:x", "event", EvidenceClass.T0),),
                             executor_epoch="e1", valid_from_commit=None)
             for i, (cue, proc) in enumerate(LESSONS)]
    res = bank.consolidate_block(cands, record_time=10.0, policy=AdmissionPolicy(max_per_block=20), block_id="b0", prune=False)
    assert all(res["decisions"][c.candidate_id]["revision"] for c in cands), res["decisions"]
    return bank, bank.backend.snapshot(as_of_time=500.0)


def _block_ids(r: Mapping[str, Any]) -> list[str]:
    block = next(b for b in r["blocks"] if b["key"] in ("evoh.memory", "evoh.experience"))
    return [line.split("]", 1)[0].split("[", 1)[1] for line in block["text"].splitlines() if line.startswith("- [")]


def _sidecar(root: Path, name: str, bank_root: Path, snap_id: str, *, action: str = "lessons",
             setting: Mapping[str, Any] | None = None) -> SidecarApp:
    forced = {**arm_to_executor_settings(action)["forced"], "persist": True, "exec_readonly": True,
              **({LR.SETTING_KEY: dict(setting)} if setting is not None else {})}
    (root / "ws").mkdir(parents=True, exist_ok=True)
    return SidecarApp(directory=root / "ws", data_root=root / name, secret_path=root / "s", forced=forced, exec_store=bank_root,
                      exec_scope=EXEC_SCOPE, exec_snapshot=snap_id, clock=lambda: 1_000.0)


def _record(root: Path, name: str, sid: str = "s") -> dict[str, Any]:
    return json.loads(next((root / name).glob(f"repos/*/sessions/{sid}.json")).read_text())


def _mixed_setting(*id_lists: list[str], p: float = 0.5) -> dict[str, Any]:
    """The first task seed whose decisions both show and omit within each of `id_lists` (deterministic)."""
    for task_seed in range(500):
        setting = LR.executor_setting(task_seed, p)
        inc = LR.ExecutorInclusion.from_setting(setting)
        if all({inc.decide(i)[0] for i in ids} == {True, False} for ids in id_lists):
            return setting
    raise AssertionError("no mixed seed")


@pytest.mark.parametrize("action", ["lessons", "view+lessons"])
def test_sidecar_drops_omitted_lessons_from_block_and_recall_and_records_every_decision(tmp_path: Path, action: str) -> None:
    bank_root = tmp_path / "bank"
    bank, snap_id = _exec_bank(bank_root)
    top_k = 5 if action == "lessons" else 3
    block = [i.item_id for i in bank.retrieve_two_phase(QUERY, as_of_time=1_000.0, snapshot_id=snap_id, top_k=top_k)]
    recall = [i.item_id for i in bank.retrieve_two_phase(RECALL_QUERY, as_of_time=1_000.0, snapshot_id=snap_id, top_k=5)]
    assert len(block) == top_k and len(recall) >= 3
    setting = _mixed_setting(block, recall)
    inc = LR.ExecutorInclusion.from_setting(setting)

    # Off (no setting): the whole retrieval is shown and nothing new is recorded.
    off = _sidecar(tmp_path, "off", bank_root, snap_id, action=action)
    assert _block_ids(off.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": QUERY})) == block
    off_out = off.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": RECALL_QUERY, "top_k": 5}})
    off.close()
    assert "lesson_inclusion" not in _record(tmp_path, "off")

    records = []
    for run in ("run1", "run2"):  # two runs of one task: the same setting, the same lessons
        app = _sidecar(tmp_path, run, bank_root, snap_id, action=action, setting=setting)
        shown_block = _block_ids(app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": QUERY}))
        out = app.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": RECALL_QUERY, "top_k": 5}})
        app.close()
        # Omitted lessons are dropped in place: order kept, nothing back-filled from lower ranks.
        assert shown_block == [i for i in block if inc.decide(i)[0]]
        recalled = [ln.split("]", 1)[0].split("[", 1)[1] for ln in out["output"].splitlines() if ln.startswith("- [")]
        assert recalled == [i for i in recall if inc.decide(i)[0]]
        rec = _record(tmp_path, run)
        omitted = {i for i in block + recall if not inc.decide(i)[0]}
        exposed = set(rec["injected_ids"]) | {i for e in rec["exposures"] for i in e["ids"]}
        assert omitted and not exposed & omitted and set(rec["injected_ids"]) == set(shown_block)
        assert rec["lesson_inclusion"] == (
            [{"item_id": i, "via": "block", "rank": r, "shown": inc.decide(i)[0], "seed": inc.decide(i)[1], "p": 0.5}
             for r, i in enumerate(block)]
            + [{"item_id": i, "via": "recall", "rank": r, "shown": inc.decide(i)[0], "seed": inc.decide(i)[1], "p": 0.5}
               for r, i in enumerate(recall)])
        records.append(rec["lesson_inclusion"])
    assert records[0] == records[1]
    assert off_out["output"] != out["output"]

    # A restarted sidecar keeps the session's earlier decisions and appends new ones.
    again = _sidecar(tmp_path, "run1", bank_root, snap_id, action=action, setting=setting)
    again.handle("session.verb", {"sessionID": "s", "name": "evoh_recall", "args": {"query": "json writer unicode", "top_k": 5}})
    again.close()
    after = _record(tmp_path, "run1")["lesson_inclusion"]
    assert after[:len(records[0])] == records[0] and len({(e["item_id"], e["via"]) for e in after}) == len(after)


def test_the_plugin_forwards_the_inclusion_setting_to_the_sidecar() -> None:
    # The plugin forwards only its allowlist to `--forced-json`; a setting missing there never reaches the sidecar.
    assert LR.SETTING_KEY in _plugin_forced_keys()


class _SidecarLauncher(FakeLauncher):
    """A fake launcher whose executor opens a real in-process sidecar session under the run's forced settings, as the
    plugin forwards them (`forward`): the lesson block at session start, then one `evoh_recall`."""

    forward: tuple[str, ...] = _plugin_forced_keys()

    def __call__(self, task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int,
                 round_index: int | None = None) -> RunView:
        rv = super().__call__(task_ref, install, run_id, run_dir, timeout, round_index)
        s = dict(rv.executor_settings or {})
        if s.get("execStore"):
            forced = {**{k: v for k, v in s.items() if k in self.forward}, "persist": True}
            (Path(run_dir) / "sidecar-ws").mkdir(exist_ok=True)
            app = SidecarApp(directory=Path(run_dir) / "sidecar-ws", data_root=Path(run_dir) / "evoh",
                             secret_path=Path(run_dir) / "secret", forced=forced, exec_store=Path(s["execStore"]),
                             exec_scope=s["execScope"], exec_snapshot=s.get("execSnapshot") or None, clock=lambda: 1_000.0)
            try:
                app.handle("session.render", {"sessionID": "main", "turn": 1, "firstUserText": QUERY})
                app.handle("session.verb", {"sessionID": "main", "name": "evoh_recall", "args": {"query": RECALL_QUERY, "top_k": 5}})
            finally:
                app.close()
        return rv


class _OldPluginLauncher(_SidecarLauncher):
    forward = tuple(k for k in _plugin_forced_keys() if k != LR.SETTING_KEY)  # a plugin that drops the setting


def _force_lessons_arm(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run-start arm is `lessons` (its logged propensity is that arm's mixture probability, P16)."""
    real = VisibilityPolicyV1.decide

    def decide(self: VisibilityPolicyV1, ctx: Any, *, seed: int, allowed_arms: Any = None) -> Any:
        d = real(self, ctx, seed=seed, allowed_arms=allowed_arms)
        return dataclasses.replace(d, action="lessons", propensity=d.arm_probabilities["lessons"])

    monkeypatch.setattr(VisibilityPolicyV1, "decide", decide)


def _executor_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, launcher_cls: type = _SidecarLauncher,
                   **cfg_kw: Any) -> tuple[StagedTaskArtifacts, list[Any], list[str], int]:
    _force_lessons_arm(monkeypatch)
    bank, snap_id = _exec_bank(tmp_path / "bank")
    block = [i.item_id for i in bank.retrieve_two_phase(QUERY, as_of_time=1_000.0, snapshot_id=snap_id, top_k=5)]
    stream = _stream(tmp_path)
    snap = dataclasses.replace(stream.take_block_snapshot(0, "block-000"), bank_root=str(tmp_path / "bank"),
                               bank_snapshot_id=snap_id, bank_scope=EXEC_SCOPE)
    t = _tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A])[0]
    # A stream seed whose task-level decisions both show and omit among the block's lessons (deterministic).
    stream_seed = next(s for s in range(200)
                       if {LR.ExecutorInclusion.from_setting(LR.executor_setting(_seed(s, "block-000", TASK_A, "main"), 0.5)).decide(i)[0]
                           for i in block} == {True, False})
    launchers: list[Any] = []
    runner = _runner(tmp_path, stream, improver=ScriptedImprover(), launcher_cls=launcher_cls, launchers=launchers,
                     stream_seed=stream_seed, **cfg_kw)
    art = runner(t, snap, tmp_path / "stage")
    assert art.visibility_decision["action"] == "lessons"
    return art, launchers, block, _seed(stream_seed, "block-000", TASK_A, "main")


@needs_tasks
def test_executor_decisions_are_per_task_constant_across_runs_and_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    art, launchers, block, task_seed = _executor_task(tmp_path, monkeypatch, mechanisms={"lesson_randomization": True})
    setting = LR.executor_setting(task_seed, 0.5)
    inc = LR.ExecutorInclusion.from_setting(setting)
    calls = [c for fl in launchers for c in fl.calls]
    assert len(calls) >= 4  # base, two proposals, the composition, re-executions
    # Every run of the task carries the same per-task setting (like its visibility arm) ...
    assert all(c["settings"][LR.SETTING_KEY] == setting for c in calls)
    shown_block = [i for i in block if inc.decide(i)[0]]
    omitted = [i for i in block if not inc.decide(i)[0]]
    assert shown_block and omitted
    # ... so every run's executor saw the same lessons, and never an omitted one.
    for c in calls:
        rec = next(Path(art.telemetry["trajectories"][c["run_id"]]).parent.glob("evoh/repos/*/sessions/main.json"))
        data = json.loads(rec.read_text())
        assert data["injected_ids"] == shown_block
        assert not {i for e in data["exposures"] for i in e["ids"]} & set(omitted)
    # One staged decision per lesson the sidecar decided, logged with its propensity (P16).
    rows = [d for d in art.decisions if d["kind"] == "lesson_inclusion"]
    assert rows and all(r["scope"] == "executor" for r in rows)
    assert {r["lesson_id"] for r in rows if "block" in r["retrieved_via"]} == set(block)
    for r in rows:
        shown, seed = inc.decide(r["lesson_id"])
        assert (r["shown"], r["seed"], r["propensity"], r["stage"], r["round"]) == (shown, seed, 0.5, "task", None)
        assert r["run_ids"] == sorted(c["run_id"] for c in calls)
        assert r["given_visibility"] == {"action": "lessons", "propensity": art.visibility_decision["propensity"]}
        if "block" in r["retrieved_via"]:
            assert r["rank"] == block.index(r["lesson_id"])
    assert verify_p16_propensity_logged(art.randomized_decisions()).passed
    tele = art.telemetry["lesson_randomization"]
    assert tele["problems"] == [] and tele["executor_decisions"] == len(rows) and tele["executor_setting"] == setting
    # §2.3 exposure channel events: shown lessons only.
    assert {e["item_id"] for e in art.channel_events} <= {r["lesson_id"] for r in rows if r["shown"]}
    assert not {e["item_id"] for e in art.channel_events} & {r["lesson_id"] for r in rows if not r["shown"]}
    # The analysis unit of a block lesson is the task's settled base-run mean; recall-only lessons are post-treatment.
    units, problems = LR.units_from_artifact(art.to_dict())
    assert problems == [] and len(units) == len(rows)
    for u in units:
        assert u.outcome == pytest.approx(statistics.mean(art.base_run_outcomes))
        assert u.pre_treatment is (u.lesson_id in block)


@needs_tasks
def test_executor_switch_off_shows_every_retrieved_lesson_and_stages_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    art, launchers, block, _ = _executor_task(tmp_path, monkeypatch)
    calls = [c for fl in launchers for c in fl.calls]
    assert calls and not any(LR.SETTING_KEY in c["settings"] for c in calls)
    for c in calls:
        rec = next(Path(art.telemetry["trajectories"][c["run_id"]]).parent.glob("evoh/repos/*/sessions/main.json"))
        data = json.loads(rec.read_text())
        assert data["injected_ids"] == block and "lesson_inclusion" not in data
    assert not [d for d in art.decisions if d["kind"] == "lesson_inclusion"]
    assert "lesson_randomization" not in art.telemetry


@needs_tasks
def test_a_setting_that_never_reaches_the_sidecar_is_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    art, _l, block, _ = _executor_task(tmp_path, monkeypatch, launcher_cls=_OldPluginLauncher, mechanisms={"lesson_randomization": True})
    tele = art.telemetry["lesson_randomization"]
    assert tele["executor_decisions"] == 0
    assert tele["problems"] and all("without a logged inclusion decision" in p for p in tele["problems"])
    units, problems = LR.units_from_artifact(art.to_dict())
    assert problems == tele["problems"] and not [u for u in units if u.scope == "executor"]


# ── (R4) configuration and identity ─────────────────────────────────────────────────────────


def test_switch_is_off_by_default_and_identities_are_unchanged_when_off() -> None:
    assert DEFAULT_MECHANISMS["lesson_randomization"] is False
    cfg = resolve_config()
    assert cfg.mechanisms["lesson_randomization"] is False and cfg.allocation["lesson_inclusion_p"] == 0.5
    pkg = load_toml_layer(PACKAGE_CONFIG_PATH)
    assert pkg["mechanisms"]["lesson_randomization"] is False and pkg["allocation"]["lesson_inclusion_p"] == 0.5
    assert EvoRunnerConfig().lesson_inclusion_p == 0.5 and not EvoRunnerConfig().on("lesson_randomization")
    kw: dict[str, Any] = dict(schema="evoh-b.stream/v4", arm="evoh-b:main", start_mode="parent", block_size=2, infra_epoch="e",
                              exec_scope="x", improver_scope="y", repository="gson", b3_mode="logged", b3_epsilon=0.15, extra={})
    # The switches before P5 (and before Q2a's `c11_hooks`, a late switch that defaults on).
    before = {k: v for k, v in DEFAULT_MECHANISMS.items() if k not in ("lesson_randomization", "c11_hooks")}
    assert compose_stream_identity(mechanisms=dict(DEFAULT_MECHANISMS), **kw)["mechanisms"] == dict(sorted(before.items()))
    assert compose_stream_identity(mechanisms=before, **kw) == compose_stream_identity(mechanisms=dict(DEFAULT_MECHANISMS), **kw)
    on = compose_stream_identity(mechanisms={**DEFAULT_MECHANISMS, "lesson_randomization": True}, **kw)
    assert on["mechanisms"]["lesson_randomization"] is True
    assert identity_mechanisms({"b": True, "lesson_randomization": False, "a": False}) == {"a": False, "b": True}


def test_stream_cli_passes_the_switch_and_probability_to_the_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                   capsys: pytest.CaptureFixture[str]) -> None:
    from core.cli import main as evoh_cli_main
    from tests.support.synthetic_manifest import write_synthetic_manifest
    from tests.test_config_and_supply_20261214 import _bundle as _meta_bundle, _capture_stream, _toml

    seen = _capture_stream(monkeypatch)
    _meta_bundle(tmp_path / "tasks", "u-1")
    write_synthetic_manifest(tmp_path / "m.json", ["u-1"])
    paths = '[paths]\ntask_roots = ["tasks"]\nmanifests = ["m.json"]\n'
    for name, text, expect_on, expect_p in (("off", paths, False, 0.5),
                                            ("on", paths + "[mechanisms]\nlesson_randomization = true\n[allocation]\nlesson_inclusion_p = 0.25\n",
                                             True, 0.25)):
        cfg = _toml(tmp_path / f"{name}.toml", text)
        out = tmp_path / f"s-{name}"
        assert evoh_cli_main(["stream", "--out-dir", str(out), "--mock", "--isolated-config", "--config", str(cfg)]) == 0
        capsys.readouterr()
        runner = seen["runner"]
        assert runner.cfg.on("lesson_randomization") is expect_on and runner.cfg.lesson_inclusion_p == expect_p
        ident = json.loads((out / "stream.json").read_text())["identity"]
        assert ("lesson_randomization" in ident["mechanisms"]) is expect_on
        assert ident["settings"]["allocation"]["lesson_inclusion_p"] == expect_p


# ── (R5) estimators ─────────────────────────────────────────────────────────────────────────

TRUE_EFFECT = {"les:a": 0.30, "les:b": -0.20, "les:c": 0.0, "les:d": 0.10}
P_SHOW = {"les:a": 0.5, "les:b": 0.3, "les:c": 0.7, "les:d": 0.5}


def _simulate(rng: random.Random, *, tasks: int = 30, beta: float = 0.0) -> list[LR.InclusionUnit]:
    """Improver-like data: per task two stages; each stage retrieves three of four lessons, each decided independently;
    every lesson of a stage shares the stage's outcome Y = task effect + β·n_retrieved + Σ Δ_l A_l + noise."""
    units = []
    for t in range(tasks):
        alpha = rng.gauss(0.0, 0.5)
        for stage in ("propose1", "compose1"):
            lessons = rng.sample(sorted(TRUE_EFFECT), 3)
            shown = {lid: rng.random() < P_SHOW[lid] for lid in lessons}
            x = float(rng.randint(1, 5))
            y = alpha + beta * x + sum(TRUE_EFFECT[lid] for lid in lessons if shown[lid]) + rng.gauss(0.0, 0.3)
            for lid in lessons:
                units.append(LR.InclusionUnit(task_id=f"t{t}", scope="improver", lesson_id=lid, stage=stage, shown=shown[lid],
                                              p_show=P_SHOW[lid], outcome=y, covariates={"x": x}, stratum=f"improver:{stage}"))
    return units


def test_per_lesson_estimators_are_unbiased_on_synthetic_data_with_known_effects() -> None:
    rng = random.Random(20261217)
    est: dict[tuple[str, str], list[float]] = {}
    pooled: list[float] = []
    for _ in range(200):
        units = _simulate(rng, beta=0.4)
        for row in LR.per_lesson_effects(units, n_boot=0, outcome_model="ridge", features=("x",)):
            for name in ("ips", "dr", "hajek"):
                est.setdefault((row["lesson_id"], name), []).append(row[name])
        for row in LR.per_lesson_effects(units, n_boot=0, outcome_model="stratum"):
            est.setdefault((row["lesson_id"], "dr_stratum"), []).append(row["dr"])
        pooled.append(LR.pooled_effect(units, n_boot=0)["estimate"])
    for (lid, name), vals in est.items():
        mean, se = statistics.mean(vals), statistics.stdev(vals) / math.sqrt(len(vals))
        assert abs(mean - TRUE_EFFECT[lid]) < 4 * se + 0.01, (lid, name, mean, se)
    # The covariate explains outcome variance: the ridge outcome model makes DR more precise than IPS.
    for lid in TRUE_EFFECT:
        assert statistics.stdev(est[(lid, "dr")]) < statistics.stdev(est[(lid, "ips")]), lid
    # Pooled shown-vs-omitted (Hajek): every lesson's unit share is equal in expectation, so it estimates the mean Δ.
    target = statistics.mean(TRUE_EFFECT.values())
    assert abs(statistics.mean(pooled) - target) < 4 * statistics.stdev(pooled) / math.sqrt(len(pooled)) + 0.01


def test_task_cluster_bootstrap_intervals_cover_the_pooled_effect() -> None:
    rng = random.Random(7)
    target = statistics.mean(TRUE_EFFECT.values())
    covered = 0
    sims = 60
    for i in range(sims):
        res = LR.pooled_effect(_simulate(rng, tasks=24), n_boot=300, seed=i)
        lo, hi = res["bootstrap"]["ci"]
        covered += int(lo <= target <= hi)
        assert res["bootstrap"]["unit"] == "task" and res["dependence"]["tasks"] == 24
    assert covered / sims >= 0.8, covered


def test_intervals_resample_tasks_so_units_within_a_task_add_no_information() -> None:
    """Repeating every unit of every task three times (perfectly dependent units) leaves the estimates and the task-
    cluster intervals unchanged; only the unit count, the effective sample size and the cluster sizes grow."""
    units = _simulate(random.Random(11), tasks=16)
    tripled = [dataclasses.replace(u, seed=k) for u in units for k in range(3)]  # distinct units, same task
    a, b = LR.pooled_effect(units, n_boot=400, seed=5), LR.pooled_effect(tripled, n_boot=400, seed=5)
    assert b["estimate"] == a["estimate"] and b["bootstrap"]["ci"] == a["bootstrap"]["ci"] and a["bootstrap"]["ci"] is not None
    assert b["units"] == 3 * a["units"] and b["dependence"]["max_units_per_task"] == 3 * a["dependence"]["max_units_per_task"]
    assert b["ess"]["total"] == pytest.approx(3 * a["ess"]["total"])
    pa = {r["lesson_id"]: r for r in LR.per_lesson_effects(units, n_boot=200, seed=2)}
    for r in LR.per_lesson_effects(tripled, n_boot=200, seed=2):
        assert r["ips"] == pa[r["lesson_id"]]["ips"] and r["intervals"]["ips"] == pa[r["lesson_id"]]["intervals"]["ips"]


@pytest.mark.parametrize("model", ["stratum", "ridge"])
def test_outcome_model_never_uses_the_units_own_task(model: str) -> None:
    """Leave-one-task-out cross-fitting: changing one task's outcomes leaves that task's predictions unchanged."""
    units = _simulate(random.Random(13), tasks=10, beta=0.4)
    moved = [dataclasses.replace(u, outcome=float(u.outcome) + 5.0) if u.task_id == "t0" else u for u in units]  # type: ignore[arg-type]
    before = LR._cross_fit(units, model=model, features=("x",), ridge_lambda=1.0)
    after = LR._cross_fit(moved, model=model, features=("x",), ridge_lambda=1.0)
    own = [i for i, u in enumerate(units) if u.task_id == "t0"]
    assert own and all(before[i] == after[i] for i in own)
    assert any(before[i] != after[i] for i in range(len(units)) if i not in own)


def test_ess_overlap_and_clipping_are_reported_exactly() -> None:
    units = [LR.InclusionUnit("t1", "executor", "rev:a", "task", True, 0.1, 1.0),  # weight 10, clipped to 5
             LR.InclusionUnit("t2", "executor", "rev:a", "task", False, 0.1, 0.0),  # weight 1/0.9
             LR.InclusionUnit("t3", "executor", "rev:a", "task", True, 0.5, 0.5),  # weight 2
             LR.InclusionUnit("t4", "executor", "rev:a", "task", False, 0.5, 0.25)]  # weight 2
    res = LR.pooled_effect(units, clip=5.0, n_boot=0)
    assert res["clipping"] == {"clip": 5.0, "clipped": 1, "share_clipped": 0.25}
    assert res["overlap"] == {"min_p_show": 0.1, "max_p_show": 0.5, "min_propensity": 0.1, "max_propensity": 0.9}
    w_shown, w_omit = [5.0, 2.0], [1 / 0.9, 2.0]
    assert res["ess"]["shown"] == pytest.approx(sum(w_shown) ** 2 / sum(w * w for w in w_shown), abs=1e-6)
    assert res["ess"]["omitted"] == pytest.approx(sum(w_omit) ** 2 / sum(w * w for w in w_omit), abs=1e-6)
    assert res["mean_shown"] == pytest.approx((5 * 1.0 + 2 * 0.5) / 7, abs=1e-6)
    assert res["mean_omitted"] == pytest.approx((1 / 0.9 * 0.0 + 2 * 0.25) / (1 / 0.9 + 2), abs=1e-6)
    assert res["estimate"] == pytest.approx(res["mean_shown"] - res["mean_omitted"], abs=1e-6)
    unclipped = LR.pooled_effect(units, clip=20.0, n_boot=0)
    assert unclipped["clipping"]["clipped"] == 0 and unclipped["mean_shown"] == pytest.approx((10 * 1.0 + 2 * 0.5) / 12, abs=1e-6)
    lesson = LR.per_lesson_effects(units, clip=5.0, n_boot=0)[0]
    # Horvitz-Thompson with clipped weights: (1/n) Σ [A·min(1/p, c)·Y − (1−A)·min(1/(1−p), c)·Y].
    assert lesson["ips"] == pytest.approx((5 * 1.0 - (1 / 0.9) * 0.0 + 2 * 0.5 - 2 * 0.25) / 4, abs=1e-6)
    assert lesson["clipping"]["share_clipped"] == 0.25 and lesson["ess"]["total"] > 0
    with pytest.raises(ValueError, match="clip"):
        LR.pooled_effect(units, clip=1.0)


def test_missing_outcomes_are_excluded_never_scored_zero() -> None:
    rng = random.Random(3)
    units = _simulate(rng, tasks=12)
    holes = [dataclasses.replace(u, outcome=None) if i % 5 == 0 else u for i, u in enumerate(units)]
    kept = [u for u in holes if u.outcome is not None]
    zeros = [dataclasses.replace(u, outcome=0.0) if u.outcome is None else u for u in holes]
    a = LR.pooled_effect(holes, n_boot=0)
    assert a["excluded"]["missing_outcome"] == len(holes) - len(kept) > 0 and a["units"] == len(kept)
    assert a["estimate"] == LR.pooled_effect(kept, n_boot=0)["estimate"]
    assert a["estimate"] != LR.pooled_effect(zeros, n_boot=0)["estimate"]
    per = {r["lesson_id"]: r for r in LR.per_lesson_effects(holes, n_boot=0)}
    for r in LR.per_lesson_effects(kept, n_boot=0):
        assert per[r["lesson_id"]]["ips"] == r["ips"] and per[r["lesson_id"]]["units"] == r["units"]
        assert per[r["lesson_id"]]["excluded"]["missing_outcome"] == sum(1 for u in holes if u.lesson_id == r["lesson_id"] and u.outcome is None)
    # Post-treatment (recall-only) executor units are excluded unless asked for.
    post = [dataclasses.replace(u, pre_treatment=False) if i % 7 == 0 else u for i, u in enumerate(kept)]
    b = LR.pooled_effect(post, n_boot=0)
    assert b["excluded"]["post_treatment"] == sum(1 for u in post if not u.pre_treatment)
    assert LR.pooled_effect(post, n_boot=0, include_post_treatment=True)["units"] == len(kept)


def test_lessons_without_both_arms_are_not_estimable() -> None:
    units = [LR.InclusionUnit(f"t{i}", "improver", "les:solo", "propose1", True, 0.5, 0.2 * i) for i in range(4)]
    row = LR.per_lesson_effects(units, n_boot=20)[0]
    assert row["estimable"] is False and row["ips"] is None and row["dr"] is None and row["intervals"]["dr"] is None
    assert LR.pooled_effect(units, n_boot=20)["estimate"] is None
