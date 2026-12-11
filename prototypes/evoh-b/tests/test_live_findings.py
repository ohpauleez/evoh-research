"""Defects found by the implementation-phase live checks (`work/evoh-b/live-qual-20261209/`), as regressions."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.c10_checks import C10LifecycleController, C10Policy, RequiredCheck, evaluate_finish_from_trace
from core.records import SignalStatus

REPO_ROOT = Path(__file__).resolve().parents[3]
LIVE_C10 = REPO_ROOT / "work" / "evoh-b" / "live-qual-20261209" / "phase6-c10" / "runs" / "gson-fdb93ae603-c10-module_tests"
ENUM_OBFUSCATED = "com.google.gson.functional.EnumWithObfuscatedTest#testEnumClassWithObfuscated"


@pytest.mark.skipif(not (LIVE_C10 / "c10.json").is_file(), reason="recorded Phase 6 live run missing")
def test_c10_module_tests_judges_failures_against_the_start_state_on_the_recorded_live_run() -> None:
    """Phase 6 live: after the continuation the executor ran `mvn -o -q -pl gson test`; the only failure was
    Gson's `EnumWithObfuscatedTest` (it needs the obfuscated build and fails on every start state). Judged
    absolutely, `module_tests` could never pass on Gson; judged like T0, against the baseline, it passes."""
    events = [json.loads(line) for line in (LIVE_C10 / "episode" / "stdout.jsonl").read_text().splitlines() if line.strip()]
    policy = C10Policy.from_dict(json.loads((LIVE_C10 / "c10.json").read_text())["policy"], task_kind="maven")
    root = "/tmp/opencode/evoh-ws/b3606c2c7929/wcb193d4f43"  # the run's workspace, as recorded in its events

    def decide(baseline: list[str] | None) -> str:
        return evaluate_finish_from_trace(events, policy, task_kind="maven", recorded_root=root, prior_continuations=1,
                                          module="gson", baseline_failing=baseline).decision

    assert decide(None) == "invalid_delivery"  # the recorded live decision
    assert decide([ENUM_OBFUSCATED]) == "accept"
    assert decide(["com.google.gson.OtherTest#other"]) == "invalid_delivery"  # a NEW failure stays unmet


def _session(summary: str, failing: tuple[str, ...]) -> SimpleNamespace:
    obs = SimpleNamespace(scope="module", command="mvn -o -q -pl gson test", summary=summary, failing=failing)
    ent = SimpleNamespace(entry_id="belief:tests:1", observation=obs)

    def trusted_status(kind: str, **kw: object) -> tuple[SignalStatus, object]:
        return (SignalStatus.FAILED, ent) if kind == "tests" else (SignalStatus.PASSED, ent)

    return SimpleNamespace(trusted_status=trusted_status, current_state=lambda: "fp")


@pytest.mark.parametrize("summary,failing,baseline,accepted", [
    ("1 of 4744 failed (23 skipped)", ("com.google.gson.functional.EnumWithObfuscatedTest.testEnumClassWithObfuscated",
                                       "EnumWithObfuscatedTest.testEnumClassWithObfuscated"), [ENUM_OBFUSCATED], True),
    ("2 of 4744 failed (23 skipped)", ("EnumWithObfuscatedTest.testEnumClassWithObfuscated",), [ENUM_OBFUSCATED], False),  # one unnamed
    ("1 of 10 failed (0 skipped)", ("FooTest.bar",), [ENUM_OBFUSCATED], False),  # a new failure
    ("1 of 10 failed (0 skipped)", ("EnumWithObfuscatedTest.testEnumClassWithObfuscated",), None, False),  # no baseline
    ("test failures reported", tuple(f"A{i}Test.m" for i in range(8)), [f"x.A{i}Test#m" for i in range(8)], False),  # maybe truncated
    ("test failures reported", ("EnumWithObfuscatedTest.testEnumClassWithObfuscated",), [ENUM_OBFUSCATED], True),
])
def test_c10_test_checks_pass_only_when_every_failure_is_a_named_start_state_failure(summary, failing, baseline, accepted) -> None:
    ctrl = C10LifecycleController(C10Policy(required_checks=(RequiredCheck("compile"), RequiredCheck("module_tests")),
                                            max_continuations=0), task_kind="maven", module="gson", baseline_failing=baseline)
    out = ctrl.on_finish_requested(_session(summary, failing))
    assert (out.decision == "accept") is accepted, out
    row = [r for r in out.check_states if r["kind"] == "module_tests"][0]
    assert ("baseline_failures_only" in row) is accepted


def test_c10_continuation_prompt_names_the_start_state_failures() -> None:
    ctrl = C10LifecycleController(C10Policy(), task_kind="maven", module="gson", baseline_failing=[ENUM_OBFUSCATED])
    out = ctrl.on_finish_requested(_session("1 of 10 failed (0 skipped)", ("FooTest.bar",)))
    assert out.decision == "continue"
    assert "already fail on the start state" in out.continuation_prompt and "EnumWithObfuscatedTest.testEnumClassWithObfuscated" in out.continuation_prompt


LIVE_B2 = REPO_ROOT / "work" / "evoh-b" / "live-qual-20261209" / "phase8-stream" / "blocks" / "block-001" / "staging" / "gson-2bc8b5ea5b.json"


@pytest.mark.skipif(not LIVE_B2.is_file(), reason="recorded Phase 8 block 2 missing")
def test_splitter_spans_echoing_tag_markers_count_as_removed_with_their_tagged_fact() -> None:
    """Phase 8 block 2: the live Luna splitter flagged three passages the editor had tagged as task facts,
    echoing the `<!-- evoh:task-fact -->` marker. The tag layer had removed them, but the marker made the
    exact match fail, so the strict screen reported them as unapplied and sent a clean tree to `research`."""
    from core.archive import derive_generic_candidate

    staged = json.loads(LIVE_B2.read_text())
    cand = staged["derived_candidate"]
    spans = [{"file": u["file"], "text": u["text"], "category": "task_fact"} for u in cand["screening"]["unmatched_splitter_spans"]]
    assert len(spans) == 3 and all(s["text"].lstrip().startswith("<!-- evoh:task-fact -->") for s in spans)
    again = derive_generic_candidate(cand["source_tree"], fix_identifiers=tuple(staged["fix_identifiers"]),
                                     splitter_fn=lambda files: spans, task_id=staged["task_id"])
    assert again.screening["unmatched_splitter_spans"] == [] and again.genericity_verified, again.genericity_problems
    assert again.generic_tree == cand["generic_tree"]  # the screened tree itself is unchanged
    # A span that is NOT inside a removed tagged fact still blocks activation.
    stray = spans + [{"file": spans[0]["file"], "text": "a sentence that is not in the tree at all", "category": "task_fact"}]
    worse = derive_generic_candidate(cand["source_tree"], fix_identifiers=tuple(staged["fix_identifiers"]),
                                     splitter_fn=lambda files: stray, task_id=staged["task_id"])
    assert not worse.genericity_verified


def _db_with_credential(state_root: Path) -> Path:
    import sqlite3

    db = state_root / "data" / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE credential (id TEXT PRIMARY KEY, integration_id TEXT, label TEXT, secret TEXT)")
    con.execute("INSERT INTO credential VALUES ('c1', 'github-copilot', 'test', 'not-a-real-token')")
    con.commit()
    con.close()
    return db


def _credential_rows(db: Path) -> int:
    import sqlite3

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute("SELECT count(*) FROM credential").fetchone()[0]
    finally:
        con.close()


def test_a_gateway_service_scrubs_its_seeded_credential_when_it_stops(tmp_path: Path) -> None:
    """Phase 8 live: 42 kept gateway state directories under `work/evoh-b/` still held the seeded Copilot
    credential, because only the P-track study runner scrubbed. The service now scrubs on every stop."""
    from core.config import ModelRef
    from core.gateway import OpenCodeGatewayService

    svc = OpenCodeGatewayService(workspace_dir=tmp_path / "ws", state_root=tmp_path / "state",
                                 model=ModelRef.parse("github-copilot/gpt-6-luna#medium"), seed_copilot=True)
    db = _db_with_credential(svc.state_root)
    svc._seed_attempted = True  # as after `start()` seeded the credential
    svc.stop()
    assert _credential_rows(db) == 0 and svc.scrub_report and svc.scrub_report["rows"] == 1
    assert not (svc.state_root / "CREDENTIAL_SCRUB_FAILED").exists()


def test_a_failed_start_after_seeding_is_scrubbed_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A start that fails after seeding (readiness never reached) must not leave the credential behind."""
    import core.gateway as G
    from core.config import ModelRef

    fake_bin = tmp_path / "opencode"
    fake_bin.write_text("#!/bin/sh\nsleep 30\n")
    fake_bin.chmod(0o755)
    svc = G.OpenCodeGatewayService(workspace_dir=tmp_path / "ws", state_root=tmp_path / "state", opencode_bin=fake_bin,
                                   model=ModelRef.parse("github-copilot/gpt-6-luna#medium"), seed_copilot=True, plugin_path=None)
    db = _db_with_credential(svc.state_root)

    class _Client:
        def __init__(self, *a: object, **k: object) -> None:
            pass

        def info(self) -> dict:
            return {}

    def seed_then_fail(state_root: Path) -> None:
        raise RuntimeError("copied part of the credential, then failed")

    monkeypatch.setattr(G, "GatewayClient", _Client)
    monkeypatch.setattr(G, "seed_copilot_credentials", seed_then_fail)
    with pytest.raises(RuntimeError, match="readiness timeout"):
        svc.start(readiness_timeout_s=1.0)
    assert _credential_rows(db) == 0 and svc._proc is None


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode (EVOH_SKIP_SLOW=1)")
def test_real_opencode_gateway_seeds_then_scrubs_with_a_fake_host_credential(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end on real OpenCode v2.4.4: the isolated DB is seeded (from a FAKE host DB with the real
    schema; the real credential is never touched) and holds no credential once the service stops."""
    import sqlite3

    import core.gateway as G
    from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder

    host = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    if not G.DEFAULT_OPENCODE_BIN.is_file() or not host.is_file():
        pytest.skip("opencode v2.4.4 or a host OpenCode DB is missing")
    con = sqlite3.connect(f"file:{host}?mode=ro", uri=True)
    ddl = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='credential'").fetchone()[0]
    cols = [r[1] for r in con.execute("PRAGMA table_info(credential)")]
    con.close()
    fake_host = tmp_path / "host.db"
    con = sqlite3.connect(str(fake_host))
    con.execute(ddl)
    con.execute(f"INSERT INTO credential ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                [("github-copilot" if c == "integration_id" else f"fake-{c}") if c not in ("time_created", "time_updated") else 0
                 for c in cols])
    con.commit()
    con.close()
    real_seed = G.seed_copilot_credentials
    monkeypatch.setattr(G, "seed_copilot_credentials", lambda root: real_seed(root, host_db_path=fake_host))
    with MockProvider(ScriptedResponder([])) as mock:
        svc = G.OpenCodeGatewayService(workspace_dir=tmp_path / "ws", state_root=tmp_path / "state", seed_copilot=True,
                                       model=G.ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID),
                                       custom_providers=mock.provider_config())
        with svc:
            db = svc.state_root / "data" / "opencode" / "opencode.db"
            assert _credential_rows(db) == 1  # seeded while running
    assert _credential_rows(db) == 0 and svc.scrub_report["rows"] == 1


LIVE_R1 = REPO_ROOT / "work" / "evoh-b" / "live-lifecycle-20261210" / "stream-r" / "blocks" / "block-000" / "staging" / "gson-56283e3343.json"


@pytest.mark.skipif(not LIVE_R1.is_file(), reason="recorded lifecycle stream R block 1 missing")
def test_identifier_check_redacts_frontmatter_fields_instead_of_dropping_them() -> None:
    """Live (2026-12-10): a skill's `description:` mentioned `JsonPrimitive` (a fix identifier); layer 3 dropped
    the whole line, the skill lost its description and the derived tree was rejected as invalid."""
    from core.archive import derive_generic_candidate

    staged = json.loads(LIVE_R1.read_text())
    src = staged["derived_candidate"]["source_tree"]
    assert staged["derived_candidate"]["valid"] is False  # the recorded verdict
    cand = derive_generic_candidate(src, fix_identifiers=tuple(staged["fix_identifiers"]), splitter_fn=lambda files: [],
                                    task_id=staged["task_id"])
    skill = cand.generic_tree["skills/java-value-equality/SKILL.md"]
    head = skill.split("---")[1]
    assert cand.valid and "description:" in head and "JsonPrimitive" not in skill
    assert not cand.screening["residual_identifiers"] and not cand.screening["code_identifier_hits"]


def test_identifier_check_keeps_prose_stripping_and_drops_an_emptied_field() -> None:
    from core.archive import derive_generic_candidate

    tree = {"skills/x/SKILL.md": "---\nname: x\ndescription: JsonPrimitive\n---\n\nUse JsonPrimitive here.\nGeneric advice.\n",
            "systemprompt.md": "Load skill x.\n"}
    cand = derive_generic_candidate(tree, fix_identifiers=("JsonPrimitive",), splitter_fn=lambda files: [], task_id="t")
    body = cand.generic_tree.get("skills/x/SKILL.md", "")
    assert "JsonPrimitive" not in body and "Generic advice." in body and "Use JsonPrimitive" not in body
    assert not cand.valid  # nothing generic was left of the description: the skill is invalid, not silently empty


def test_a_client_revives_its_server_when_the_plugin_rpc_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live (2026-12-10): after ~70 min idle the block-end gateway answered `RPC is unavailable: evoh`. A
    service-managed client restarts its server once and retries."""
    from core.gateway import GatewayClient

    client = GatewayClient("http://127.0.0.1:1")
    calls = {"n": 0, "revived": 0}

    def once(method: str, payload: object = None, *, rpc_id: str = "evoh") -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError('OpenCode API POST /api/rpc/evoh/registerPayload failed (400): {"type":"rpc.unavailable"}')
        return {"ok": True}

    monkeypatch.setattr(client, "_rpc_once", once)
    client._revive = lambda: calls.__setitem__("revived", calls["revived"] + 1)
    assert client.rpc("registerPayload", {}) == {"ok": True} and calls == {"n": 2, "revived": 1}
    bare = GatewayClient("http://127.0.0.1:1")  # not service-managed: the error surfaces
    monkeypatch.setattr(bare, "_rpc_once", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("rpc.unavailable")))
    with pytest.raises(RuntimeError):
        bare.rpc("health", {})


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode (EVOH_SKIP_SLOW=1)")
def test_real_gateway_service_revives_after_its_server_is_gone(tmp_path: Path) -> None:
    import os as _os
    import signal

    import core.gateway as G
    from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder

    if not G.DEFAULT_OPENCODE_BIN.is_file():
        pytest.skip("opencode v2.4.4 missing")
    with MockProvider(ScriptedResponder([])) as mock:
        svc = G.OpenCodeGatewayService(workspace_dir=tmp_path / "ws", state_root=tmp_path / "state",
                                       model=G.ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID), custom_providers=mock.provider_config())
        with svc as client:
            assert client.plugin_health()["pluginId"] == "evoh-gateway"
            _os.killpg(svc._proc.pid, signal.SIGKILL)  # the server (and its plugin) is gone
            svc._proc.wait(timeout=10)
            assert client.plugin_health()["pluginId"] == "evoh-gateway" and client.revivals == 1


def test_block_end_roles_start_a_gateway_only_when_a_decision_must_be_bought(tmp_path: Path) -> None:
    """The commit's role gateway opens on the first model call and closes with the commit; a commit whose
    decisions are all journaled (a retried commit) starts none."""
    from contextlib import contextmanager

    from core.block_stream import BlockFrozenStreamRunner
    from tests.test_h_stream_hardening import _Coin, _staged_block

    opened: list[str] = []

    def factory():  # noqa: ANN202
        coin = _Coin()

        @contextmanager
        def cm():  # noqa: ANN202
            opened.append("open")
            yield (coin.consolidator, coin.dedup)
            opened.append("close")

        return cm()

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=3, clock=lambda: 1_000.0, commit_roles_factory=factory)
    s.take_block_snapshot(0, "block-000")
    summary = s.commit_block_atomic(0, "block-000", _staged_block())
    assert opened == ["open", "close"] and summary["commit_decisions"]["role_gateway_starts"] == 1
    assert summary["commit_decisions"]["called"] >= 2
    # The same block committed from scratch elsewhere with the journal: every decision replays, no gateway.
    import shutil

    t = BlockFrozenStreamRunner(out_dir=tmp_path / "t", block_size=3, clock=lambda: 1_000.0, commit_roles_factory=factory)
    t.take_block_snapshot(0, "block-000")
    (tmp_path / "t" / "blocks" / "block-000").mkdir(parents=True, exist_ok=True)
    shutil.copy(tmp_path / "s" / "blocks" / "block-000" / "decisions.jsonl", tmp_path / "t" / "blocks" / "block-000" / "decisions.jsonl")
    opened.clear()
    again = t.commit_block_atomic(0, "block-000", _staged_block())
    assert opened == [] and again["commit_decisions"]["role_gateway_starts"] == 0 and again["commit_decisions"]["called"] == 0


LIVE_LC = REPO_ROOT / "work" / "evoh-b" / "live-lifecycle-20261210"
_LC_STAGED = ("stream-r/blocks/block-000/staging/gson-56283e3343.json", "stream-f/blocks/block-000/staging/gson-56283e3343.json",
              "stream-r2/blocks/block-000/staging/gson-56283e3343.json", "stream-f2/blocks/block-000/staging/gson-56283e3343.json",
              "stream-f2/blocks/block-001/staging/gson-c616243d1d.json")


def _rescreen(staged: dict) -> object:
    """Derive again from the recorded source tree, replaying the recorded splitter spans."""
    from core.archive import derive_generic_candidate

    d = staged["derived_candidate"]
    scr = d["screening"]
    spans = [{"file": s["file"], "text": s["text"], "category": "task_fact"} for s in scr["stripped_spans"] if s["layer"] == "layer2_splitter"]
    spans += [{"file": u["file"], "text": u["text"], "category": "task_fact"} for u in scr["unmatched_splitter_spans"]]
    return derive_generic_candidate(d["source_tree"], fix_identifiers=tuple(staged["fix_identifiers"]),
                                    splitter_fn=lambda files: spans, task_id=staged["task_id"])


@pytest.mark.parametrize("rel", _LC_STAGED)
def test_recorded_lifecycle_candidates_are_valid_and_verified_after_the_screening_fixes(rel: str) -> None:
    """Live (2026-12-10): all five derived trees of the lifecycle evaluation were rejected, as invalid (a skill's
    description or trigger line dropped by layer 3) or as genericity-unverified (a flagged span inside an
    already-removed tagged fact, with its list marker outside the tag or one extra backtick)."""
    p = LIVE_LC / rel
    if not p.is_file():
        pytest.skip("recorded lifecycle evaluation missing")
    staged = json.loads(p.read_text())
    rec = staged["derived_candidate"]
    assert not (rec["valid"] and not rec["genericity_problems"])  # the recorded verdict: rejected
    cand = _rescreen(staged)
    assert cand.valid and cand.genericity_verified, (cand.validation_errors, cand.genericity_problems)
    assert not cand.screening["residual_identifiers"] and not cand.screening["kept_flagged_spans"]


def test_recorded_trigger_line_is_redacted_not_dropped() -> None:
    p = LIVE_LC / _LC_STAGED[3]
    if not p.is_file():
        pytest.skip("recorded lifecycle evaluation missing")
    cand = _rescreen(json.loads(p.read_text()))
    sp = cand.generic_tree["systemprompt.md"]
    trigger = next(ln for ln in sp.splitlines() if "gson-number-semantics" in ln)
    assert "LazilyParsedNumber" not in sp and "JsonPrimitive" not in sp
    assert "(equals/hashCode/getAs*, NumberLimits, ToNumberPolicy)" in trigger
    desc = next(ln for ln in cand.generic_tree["skills/gson-number-semantics/SKILL.md"].splitlines() if ln.startswith("description:"))
    assert "(NumberLimits, ToNumberPolicy)" in desc  # no `(, , ...)` left by the removed names


def test_layer3_redacts_only_frontmatter_fields_and_always_on_skill_triggers() -> None:
    from core.archive import derive_generic_candidate

    tree = {
        "systemprompt.md": "When parsing numbers (FooParser, BarCodec), load the `num-rules` skill.\n"
                           "FooParser.parse drops the sign.\nAlways reproduce first.\n",
        "skills/num-rules/SKILL.md": "---\nname: num-rules\ndescription: Number rules (FooParser, BarCodec, Quux).\n---\n\n"
                                     "Load `num-rules` details: FooParser is lenient.\nCheck both branches.\n",
    }
    cand = derive_generic_candidate(tree, fix_identifiers=("FooParser", "BarCodec"), splitter_fn=lambda files: [], task_id="t")
    sp, skill = cand.generic_tree["systemprompt.md"], cand.generic_tree["skills/num-rules/SKILL.md"]
    assert "When parsing numbers, load the `num-rules` skill." in sp  # the trigger, redacted
    assert "drops the sign" not in sp and "Always reproduce first." in sp  # a plain prose line is still dropped
    assert "description: Number rules (Quux)." in skill
    assert "is lenient" not in skill and "Check both branches." in skill  # a skill body line naming the skill: dropped
    assert cand.valid and cand.genericity_verified
    red = [s for s in cand.screening["stripped_spans"] if s["layer"] == "layer3_identifiers_redacted"]
    assert sorted(s["file"] for s in red) == ["skills/num-rules/SKILL.md", "systemprompt.md"]


def test_flagged_span_inside_an_already_removed_tagged_fact() -> None:
    from core.archive import derive_generic_candidate

    fact = "the suite has 4706 tests and `FooTest.bar` fails before any change, which is pre-existing."
    tree = {"guardrails.md": f"- Verify.\n- <!-- evoh:task-fact --> {fact} <!-- /evoh:task-fact -->\n- Keep going.\n"}

    def screen(span: str, extra: str = "") -> object:
        t = {"guardrails.md": tree["guardrails.md"] + extra}
        return derive_generic_candidate(t, fix_identifiers=(), task_id="t",
                                        splitter_fn=lambda files: [{"file": "guardrails.md", "text": span, "category": "task_fact"}])

    echoed = screen(f"- <!-- evoh:task-fact --> {fact} <!-- /evoh:task-fact -->")  # list marker outside the tag
    assert echoed.genericity_verified and echoed.generic_tree["guardrails.md"] == "- Verify.\n- Keep going.\n"
    slipped = screen("- " + fact.replace("`FooTest.bar`", "``FooTest.bar`"))  # one extra backtick
    assert slipped.genericity_verified
    # The same slipped text still present elsewhere in the file is not "already removed": unapplied, unverified.
    still = screen("- " + fact.replace("`FooTest.bar`", "``FooTest.bar`"), extra=f"Note: {fact}\n")
    assert not still.genericity_verified and still.screening["unmatched_splitter_spans"]
    short = screen("4706 tests")  # inside the fact, exact: fine; too short for the tolerant comparison otherwise
    assert short.genericity_verified
    assert not screen("`4706` tests").genericity_verified


LIVE_F2_B4 = LIVE_LC / "stream-f2" / "blocks" / "block-003" / "work" / "gson-2bc8b5ea5b" / "attempt-1" / "h2" / "summary.json"


def test_b2_reflector_sees_the_whole_component_diff(tmp_path: Path) -> None:
    """Live (2026-12-10): the only positive intervention-supported row of the lifecycle evaluation
    (`skills/hidden-test-compile-error`, ablated 0/2 vs 2/2) reached the reflector with its diff cut at 500
    characters: one removed line and none of the 38 added ones. The reflector answered NO_ENTRY because "the
    diff omits the replacement guidance"."""
    from core.b2_library import MAX_REFLECTOR_DIFF_CHARS, _bounded_diff
    from core.records import InterventionRecord
    from tests.test_b_wpc_learning import LUNA, ScriptedClient, _b2_store, _reflect, _row

    if LIVE_F2_B4.is_file():
        rec = next(i for i in json.loads(LIVE_F2_B4.read_text())["interventions"]
                   if i["intervention_id"] == "int:gson-2bc8b5ea5b:r1:DOM:01")
        diff = rec["diff_text"]
    else:
        diff = "--- a/x\n+++ b/x\n@@ -1,1 +1,30 @@\n-old line\n" + "".join(f"+procedure step {i}: decide it\n" for i in range(40))
    added = [ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    assert len(diff) > 500 and len(diff) <= MAX_REFLECTOR_DIFF_CHARS
    st = _b2_store(tmp_path)
    itv = InterventionRecord("i2", "t1", 1, "DOM", "skills/overloads/SKILL.md", diff, "procedure", ("ev:r1:2:bb",))
    client = ScriptedClient(lambda kw: '{"cue": "c", "procedure": "p", "suggested_op": "add"}')
    out = _reflect(st, [_row("i2", "intervention-supported", ptrs=("ev:r1:2:bb",), conf=0.9)], [itv],
                   reflector_client=client, reflector_model=LUNA, d_class_passed=True, d_class_pointer_id="sig:dev:hidden")
    sent = client.calls[0]["messages"][0]["text"]
    assert all(ln in sent for ln in added) and "diff truncated" not in sent and len(out.candidates) == 1
    long = "x" * (MAX_REFLECTOR_DIFF_CHARS + 37)
    assert _bounded_diff(long).endswith("[diff truncated: 37 more characters not shown]")


def test_model_written_improver_lessons_are_retrievable_by_editor_queries(tmp_path: Path) -> None:
    """Editor retrieval queries are `"<domain> <task_type> <stage>"` when the failure class and band are unknown.
    BM25 scored only the cue and procedure, and the live reflector's lesson (2026-12-10) named neither `gson` nor
    `bugfix`: admitted, then never retrieved. Improver retrieval now scores the lesson's metadata too; the
    executor bank's retrieval (same store class) is unchanged."""
    from core.b2_library import LessonCandidate, LibraryConsolidator, retrieve_improver_lessons
    from core.records import EvidenceClass, SourcePointer
    from core.store import KnowledgeStore

    rep = LIVE_LC / "reflector-diff-check" / "report.json"
    live = (json.loads(json.loads(rep.read_text())["results"]["full_diff"]["text"]) if rep.is_file() else
            {"cue": "A hidden-test compilation error suggests adding a member.", "procedure": "Inspect tests first."})
    st = KnowledgeStore(tmp_path / "s")
    st.register_pointer("ev:r1:1:aa", kind="event", evidence_class=EvidenceClass.T0)
    cand = LessonCandidate("c1", "t1", "g-dev", "evoh/improve/gson", live["cue"], live["procedure"], "gson", "bugfix",
                           (SourcePointer("ev:r1:1:aa", "event", EvidenceClass.T0),), "e1", None)
    res = LibraryConsolidator(st, require_pointers=True).consolidate_candidate(cand, record_time=10.0)
    assert res.applied and st.get_lesson(res.created_revision_id).cue == live["cue"]  # the text is not rewritten
    for stage in ("propose", "compose"):
        got, _ = retrieve_improver_lessons(st, features={"repository": "gson", "failure_class": "unknown", "band": "unknown",
                                                         "component": stage},
                                           scope="evoh/improve/gson", as_of_time=100.0, domain="gson", task_type="bugfix")
        assert list(got.selected_ids) == [res.created_revision_id], got
    plain = st.retrieve("gson bugfix propose", scope="evoh/improve/gson", as_of_time=100.0, domain="gson")
    assert plain.no_match  # text-only scoring (the executor bank's) is unchanged

LIVE_CRASH_INV1 = (LIVE_LC / "improver-check" / "stream" / "blocks" / "block-000" / "work" / "gson-b8bc58254c" / "attempt-1"
                   / "improver_audit" / "gson-b8bc58254c.inv1.a1.try1" / "episode" / "stdout.jsonl")


def _step_log(path: Path, costs: list[float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"type": "step_finish", "part": {"cost": c, "tokens": {"output": 10}}}) + "\n" for c in costs)
                    + "{torn", encoding="utf-8")
    return path


def test_an_interrupted_session_is_charged_what_its_log_already_reported(tmp_path: Path) -> None:
    """Live (2026-12-10): a host-session crash killed two Opus editor sessions after $0.60 and $0.52 of reported
    steps; on recovery the spend guard charged each the $0.25 allowance. Episodes now record their streaming log,
    and a call without an observed cost counts at least what that log reported."""
    from core.gateway import episode_reported_cost
    from core.ledger import UNKNOWN_COST_ALLOWANCE_USD, BudgetLedger, ObservableUnits
    from core.pilot import SpendGuard

    big = LIVE_CRASH_INV1 if LIVE_CRASH_INV1.is_file() else _step_log(tmp_path / "inv1" / "stdout.jsonl", [0.3, 0.296])
    want = episode_reported_cost(big)
    assert want > UNKNOWN_COST_ALLOWANCE_USD
    small = _step_log(tmp_path / "small" / "stdout.jsonl", [0.05])
    cap = ObservableUnits(requests=10**4, max_output_tokens=10**9, wall_seconds=10**6)
    journal = tmp_path / "ledger.jsonl"
    led = BudgetLedger(cap, journal_path=journal)
    units = ObservableUnits(requests=10, max_output_tokens=1000, wall_seconds=60.0)
    for name, log in (("big", big), ("small", small), ("none", None)):
        r = led.reserve(units, role="improver_author", purpose=f"episode:{name}", task_id="t", run_id=name, progress_log=log)
        led.dispatch(r.reservation_id, model="m")
    led.close()  # the process dies with three sessions in flight
    after = BudgetLedger.load(journal, cap)
    recs = {r["run_id"]: r for r in after.records()}
    assert all(r["state"] == "unknown" and r["copilot_cost_usd"] is None for r in recs.values())
    guard = SpendGuard(after, cap_usd=100.0, margin_usd=0.0)
    assert guard.charge(recs["big"]) == pytest.approx(want)
    assert guard.charge(recs["small"]) == UNKNOWN_COST_ALLOWANCE_USD == guard.charge(recs["none"])
    assert guard.spent() == pytest.approx(want + 2 * UNKNOWN_COST_ALLOWANCE_USD)


def _fake_gateway_db(state_root: Path) -> Path:
    import sqlite3

    db = state_root / "data" / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE credential (id TEXT PRIMARY KEY, integration_id TEXT, secret TEXT)")
    con.execute("INSERT INTO credential VALUES ('c1', 'github-copilot', 'not-a-real-token')")
    con.commit()
    con.close()
    return db


def _credential_rows(db: Path) -> int:
    import sqlite3

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return int(con.execute("SELECT COUNT(*) FROM credential").fetchone()[0])
    finally:
        con.close()


def test_a_crashed_streams_gateway_credentials_are_scrubbed_when_the_stream_is_next_opened(tmp_path: Path) -> None:
    """Live (2026-12-10): a host-session crash left four seeded Copilot credentials in open gateways' state. The
    next process to own the stream scrubs them before anything else; a reader that cannot take the lock (another
    process owns the stream and its live gateways) leaves them alone."""
    from core.block_stream import BlockFrozenStreamRunner
    from core.cli import main as evoh_cli_main

    out = tmp_path / "stream"
    owner = BlockFrozenStreamRunner(out_dir=out, block_size=1)
    db = _fake_gateway_db(out / "blocks" / "block-000" / "work" / "t" / "attempt-1" / "role_gateway" / "state")
    with owner.writer():  # a running owner: its gateways are live
        reader = BlockFrozenStreamRunner(out_dir=out, block_size=1)
        assert _credential_rows(db) == 1 and reader.credential_scrub == []
    del owner, reader
    nxt = BlockFrozenStreamRunner(out_dir=out, block_size=1)  # the next owner, after the crash
    assert _credential_rows(db) == 0 and [r["rows"] for r in nxt.credential_scrub] == [1]
    assert json.loads((out / "credential_scrub.jsonl").read_text().splitlines()[-1])["scrubbed"][0]["rows"] == 1
    other = _fake_gateway_db(tmp_path / "check" / "role_gateway" / "state")
    assert evoh_cli_main(["scrub-credentials", "--root", str(tmp_path / "check")]) == 0 and _credential_rows(other) == 0


LIVE_IC = LIVE_LC / "improver-check" / "stream2"


def _recorded_notes(attempt: int, label: str) -> str:
    import re

    p = LIVE_IC / "blocks" / "block-000" / "work" / "gson-b8bc58254c" / f"attempt-{attempt}" / "improver_audit" / \
        f"gson-b8bc58254c.{label}.a1.response.md"
    text = p.read_text(encoding="utf-8")
    m = re.search(r"<notes>(.*?)</notes>", text, re.S)
    return m.group(1).strip() if m else text.strip()


@pytest.mark.skipif(not (LIVE_IC / "blocks" / "block-000" / "work" / "gson-b8bc58254c" / "attempt-2" / "improver_audit"
                         / "gson-b8bc58254c.agg1.a1.response.md").is_file(),
                    reason="recorded improver check runs missing (release archive; scripts/fetch_data.py)")
def test_live_editor_citations_are_detected_and_recorded_as_applications(tmp_path: Path) -> None:
    """Live (2026-12-10): all three Opus editors cited the seeded lesson, as "(applied-lesson: les:18e919d144a8).",
    "applied-lesson: les:18e919d144a8." and "*Applied lesson `les:18e919d144a8`:*". The old pattern kept the
    trailing punctuation, so the committed block recorded 3 exposures and 0 applications. Replayed here on a copy
    of the published improver store (the published version is never modified)."""
    import shutil
    from types import SimpleNamespace

    from core.block_stream import _record_improver_channels
    from core.evo_runner import cited_lessons, improver_channel_events
    from core.store import KnowledgeStore

    lid = "les:18e919d144a8"
    for attempt in (1, 2):
        for label in ("inv1", "dom1", "agg1"):
            assert cited_lessons(_recorded_notes(attempt, label), [lid]) == {lid}, (attempt, label)

    staged = json.loads((LIVE_IC / "blocks" / "block-000" / "staging" / "gson-b8bc58254c.json").read_text())
    assert [e["applied"] for e in staged["improver_channel_events"]] == [False, False, False]  # the recorded defect
    quality = {o["label"].split("-main-")[-1]: o["quality"] for o in staged["visibility_observations"]}
    stages = [SimpleNamespace(label=lbl, notes=_recorded_notes(2, lbl)) for lbl in ("inv1", "dom1", "agg1")]
    rollouts = {lbl: SimpleNamespace(run_id=f"gson-b8bc58254c-main-{lbl}") for lbl in ("inv1", "dom1", "agg1")}
    outcome = SimpleNamespace(stages=stages, rollouts=rollouts)
    events = improver_channel_events(staged["telemetry"]["improver_retrieval"], outcome,
                                     lambda rv: quality[rv.run_id.split("-main-")[-1]])
    assert sorted((e["stage_label"], e["applied"], e["outcome_passed"]) for e in events) == \
        [("agg1", True, False), ("dom1", True, False), ("inv1", True, False)]  # 0.93 is not a full pass

    root = tmp_path / "v"
    shutil.copytree(LIVE_IC / "state" / "v0001", root)  # the block-start version: before this block's channels
    st = SimpleNamespace(improver_store=KnowledgeStore(root / "improver_store"))
    out = _record_improver_channels(st, [(None, e) for e in events], record_time=2e9)
    assert out["exposures"] == 3 and out["applications"] == 3 and not out["skipped"]
    head = max(st.improver_store.list_lessons(active_only=False, include_archived=True), key=lambda l: l.envelope.record_time)
    ch = head.envelope.channels
    assert (ch.exposure, ch.application, len(ch.negative_associations), ch.observed_harm) == (3, 3, 3, ())
