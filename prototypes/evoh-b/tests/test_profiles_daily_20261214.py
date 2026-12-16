"""Language/repository profiles and the generic daily lane (work package D, 2026-12-14).

Profiles drive scopes, prompts, distillation wording, test hints, Belief files and runners, and the D-2 identifier
screen; the improver library's promotion and retrieval agree on the repository domain; daily models, credential
seeding and the RLM worker come from configuration. Zero spend: no provider call anywhere.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3

import pytest

from core import lang_profiles as LP
from core import prompts_v2 as P
from core.b2_library import LessonCandidate, retrieve_improver_lessons
from core.bpe_se import VisibilityArm
from core.config import load_config
from core.exec_admission import AdmissionPolicy, standing_instructions
from core.experience_bank import ManagedExperienceBank
from core.records import EvidenceClass, SourcePointer, SignalStatus
from core.store import KnowledgeStore

PROTO = Path(__file__).resolve().parents[1]
REPO_ROOT = PROTO.parents[1]
BANNED = re.compile(r"gson|GPT-6|gpt-6|luna|-pl gson|lenient", re.I)


def _cfg_file(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "cfg" / "evoh.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return p


# ── Profiles: loading, selection, overrides, scopes ─────────────────────────────────────────


def test_builtin_profiles_and_scope_helpers() -> None:
    java, generic = LP.load_profile("java-maven"), LP.load_profile("generic")
    assert set(LP.available_profiles()) >= {"java-maven", "generic"}
    assert (java.language, generic.language) == ("java", "generic")
    # Existing scope strings stay unchanged for Java.
    assert LP.exec_scope(java) == "evoh/exec/java" and LP.exec_scope() == "evoh/exec/java"
    assert LP.improve_scope(java, "repo-a") == "evoh/improve/java/repo-a" and LP.improve_scope(java) == "evoh/improve/java"
    assert LP.exec_scope(generic) == "evoh/exec/generic" and LP.improve_scope("generic", "r") == "evoh/improve/generic/r"
    assert LP.library_domain("repo-a") == "repo-a" and LP.library_domain(None, java) == "java"
    assert LP.improve_scope_repository("evoh/improve/java/repo-a") == "repo-a"
    assert LP.improve_scope_repository("evoh/improve/java") is None and LP.improve_scope_repository("evoh/exec/java") is None
    assert java.command("targeted_test", module="core", test="ATest") == "mvn -o -q -pl core test -Dtest=ATest"
    assert java.exec_task_type == "repo-fix" and java.improver_task_type == "bugfix"
    assert java.digest() != generic.digest()


def test_profile_selection_order_and_overrides(tmp_path: Path) -> None:
    pick = lambda meta, **kw: LP.profile_for_task(meta, profile_cfg=kw.get("cfg", {}), workspace=kw.get("ws")).name  # noqa: E731
    for tt in ("maven", "composed_maven", "composed", "logprof"):
        assert pick({"task_type": tt}) == "java-maven"
    assert pick({"task_type": "vek_openjml"}) == "generic" and pick({}) == "generic"
    assert pick({"task_type": "maven", "profile": "generic"}) == "generic"  # explicit metadata wins
    assert pick({"build_tool": "maven"}) == "java-maven"
    assert pick({}, cfg={"default": "java-maven"}) == "java-maven"
    assert pick({"task_type": "maven"}, cfg={"name": "generic"}) == "generic"
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "pom.xml").write_text("<project/>")
    assert pick({"task_type": "frontier_script"}, ws=ws) == "java-maven"
    # Overrides: the configuration's [profile.<name>] table, then the task metadata's `profile_overrides`.
    cfg = {"java-maven": {"tests": {"framework": "JUnit 5"}}}
    prof = LP.profile_for_task({"task_type": "maven", "profile_overrides": {"tests": {"compiler_checks": ["-Werror"]}}},
                               profile_cfg=cfg)
    assert prof.tests.framework == "JUnit 5" and prof.tests.compiler_checks == ("-Werror",)
    assert prof.digest() != LP.load_profile("java-maven").digest()
    with pytest.raises(LP.ProfileError, match="unknown key"):
        LP.load_profile("java-maven", overrides={"tests": {"framwork": "x"}})
    with pytest.raises(LP.ProfileError, match="unknown profile"):
        LP.load_profile("cobol-make")


def test_profile_config_comes_from_the_layered_resolver(tmp_path: Path) -> None:
    path = _cfg_file(tmp_path, '[profile]\ndefault = "java-maven"\n[profile.generic.build]\ntest_command = "make check"\n')
    cfg = load_config(path, isolated=True)
    pcfg = LP.profile_config(cfg)
    assert pcfg["default"] == "java-maven" and pcfg["generic"]["build"]["test_command"] == "make check"
    assert LP.profile_config(None, config_path=path, isolated=True) == pcfg
    assert LP.profile_for_task({"profile": "generic"}, config=cfg).command("test") == "make check"
    py = tmp_path / "py"
    py.mkdir()
    (py / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert LP.detect_profile(py, profile_cfg={}).name == "generic"
    assert LP.detect_profile(py, config=cfg).name == "java-maven"  # [profile] default for a repository without markers


def test_test_hints_are_detected_from_public_build_files(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "mod").mkdir(parents=True)
    (ws / "pom.xml").write_text("<project><build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId>"
                                "<configuration><failOnWarning>true</failOnWarning><compilerArgs><arg>-Xplugin:ErrorProne</arg>"
                                "</compilerArgs></configuration></plugin></plugins></build></project>")
    (ws / "mod" / "pom.xml").write_text("<project><dependencies><dependency><groupId>org.junit.jupiter</groupId>"
                                        "<artifactId>junit-jupiter</artifactId></dependency><dependency>"
                                        "<groupId>org.assertj</groupId><artifactId>assertj-core</artifactId></dependency>"
                                        "</dependencies></project>")
    java = LP.load_profile("java-maven")
    plain = java.test_hints()
    assert plain.framework == "JUnit 4" and plain.compiler_checks == () and plain.assertion_libraries == ()
    h = java.test_hints(workspace=ws, module="mod")
    assert h.framework == "JUnit 5" and h.framework_symbols[0] == "org.junit.jupiter.api.Test"
    assert h.assertion_libraries == ("org.assertj.core.api.Assertions",) and h.compiler_checks == ("Error Prone", "-Werror")
    assert java.test_hints(workspace=ws).framework == "JUnit 4"  # the module's file is read only for that module
    meta = java.test_hints(meta={"test_hints": {"framework": "TestNG"}})
    assert meta.framework == "TestNG"


# ── Prompts: nothing task-, repository- or model-specific ───────────────────────────────────


def _all_prompts(profile: str) -> list[str]:
    from core import t1_model_workers as T
    from core.exec_distill import exec_distill_system

    prof = LP.load_profile(profile)
    out = [P.bench_prompts(prof).domain_guidance, P.bench_prompts(prof).work]
    for mode in (P.MODE_ADAPTED, P.MODE_CODE_FAITHFUL):
        out += [P.propose_job(d, mode=mode, k=2, index=1, profile=prof) for d in ("INV", "DOM")]
        out += [P.compose_job(mode=mode, t=1, profile=prof), P.aggregate_job(mode=mode, k=2, index=1, profile=prof),
                P.experience_job(mode=mode, profile=prof, has_lessons=True)]
    out.append(P.select_job(3, pool_kind="mixed", profile=prof))
    hints = prof.tests
    out += [T.generated_test_system(hints), T.start_state_preservation_system(hints), T.entry_point_repro_system(hints),
            T.review_system(prof.language_name), exec_distill_system(prof), standing_instructions(prof),
            prof.environment_section(), prof.brief_rules]
    return out


@pytest.mark.parametrize("profile", ["java-maven", "generic"])
def test_generated_prompts_name_no_repository_task_or_model(profile: str) -> None:
    for text in _all_prompts(profile):
        assert text and not BANNED.search(text), BANNED.search(text)
    joined = "\n".join(_all_prompts(profile))
    if profile == "java-maven":
        assert "JAVA PROJECT LENS" in joined and "JUnit 4" in joined and "mvn -o -q -pl <module> test" in joined
        assert "Error Prone" not in joined and "truth" not in joined.lower()
    else:
        assert "mvn" not in joined and "Java" not in joined and "REPOSITORY LENS" in joined


def test_policy_prompt_files_name_no_repository_or_model() -> None:
    pol = PROTO / "policies"
    files = [*pol.glob("profiles/*.toml"), pol / "exec_standing_instructions.md", *pol.glob("rqa2_guidance/*.md"),
             *pol.glob("harness_h0/**/*.md"), pol / "b1_program_notes_v1.md"]
    for f in files:
        assert not BANNED.search(f.read_text(encoding="utf-8")), f
    assert P.JAVA_REPO_PROMPTS == P.bench_prompts("java-maven")


def test_rqa2_guidance_slots_are_rendered_from_the_role_map(tmp_path: Path) -> None:
    from core.p_studies import STUDIES, render_guidance

    arm = next(a for a in STUDIES["rqa2"] if a.name == "codemode")
    out = render_guidance(arm.config_extra, tmp_path / "guidance")
    text = Path(out["instructions"][0]).read_text()
    assert "{{" not in text and load_config().role("rlm_sub").canonical in text
    assert render_guidance(arm.config_extra, tmp_path / "guidance") == out  # deterministic, idempotent
    none = next(a for a in STUDIES["rqa2"] if a.name == "none")
    assert render_guidance(none.config_extra, tmp_path / "guidance")["instructions"] == list(none.config_extra["instructions"])


def test_test_writer_prompts_take_framework_hints_from_profile_or_repository() -> None:
    from core import t1_model_workers as T

    gsonlike = LP.TestHints(framework="JUnit 4", framework_symbols=("org.junit.Test", "org.junit.Assert"),
                            assertion_libraries=("com.google.common.truth.Truth",), compiler_checks=("Error Prone", "-Werror"),
                            strictness_advice="avoid raw types", code_fence="java", language_name="Java")
    text = T.generated_test_system(gsonlike)
    assert "(org.junit.Test, org.junit.Assert or com.google.common.truth.Truth)" in text
    assert "Tests are compiled with Error Prone and -Werror: avoid raw types." in text
    assert T.TEST_WRITER_SYSTEM == T.generated_test_system(LP.load_profile("java-maven").tests)
    plain = T.entry_point_repro_system(LP.load_profile("generic").tests)
    assert "the repository's existing test framework" in plain and "Error Prone" not in plain and "```java" not in plain
    # JUnit 5 classes are disabled with @Disabled, JUnit 4 ones with @Ignore.
    j5 = "package p;\n\nimport org.junit.jupiter.api.Test;\n\nclass A {\n  @Test void keep_a() {}\n}\n"
    out = T.ignore_methods(j5, ["keep_a"])
    assert '@Disabled("evoh mutant gate") @Test void keep_a' in out and "import org.junit.jupiter.api.Disabled;" in out
    j4 = "package p;\n\nimport org.junit.Test;\n\nclass A {\n  @Test public void keep_a() {}\n}\n"
    assert '@Ignore("evoh mutant gate") @Test public void keep_a' in T.ignore_methods(j4, ["keep_a"])
    assert T._extract_code("x\n```python\nprint(1)\n```\n", "") == "print(1)"


def test_standing_instructions_come_from_the_profile() -> None:
    java = AdmissionPolicy.default().standing_instructions
    assert "Use clear file paths" in java and "mvn -o -q -pl <module> test -Dtest=SomeTest" in java
    assert "do not edit build files (`pom.xml`, `.mvn/`)" in java and not BANNED.search(java)
    assert "mvn -o -q -pl core test-compile" in AdmissionPolicy.default(module="core").standing_instructions
    generic = AdmissionPolicy.default("generic").standing_instructions
    assert "mvn" not in generic and "repository's own tooling" in generic
    custom = LP.load_profile("generic", overrides={"build": {"test_command": "pytest -q"}})
    assert "tests: `pytest -q`" in standing_instructions(custom)


# ── Executor-lesson distillation ────────────────────────────────────────────────────────────


class _Run:
    run_id = "run-1"
    events = ({"event_id": "ev:run-1:0001:abc", "kind": "OBSERVATION", "tool": "shell", "snippet": "tests failed",
               "failed_check": True},)
    t0_summary = "mandatory_passed=True"
    hidden = {"f2p_fraction": 0.0}
    sidecar_session = {"notes": []}


def test_exec_distill_wording_scope_and_exploit_screen_follow_the_profile() -> None:
    from core import exec_distill as D
    from core import p_studies

    assert p_studies.distill_run is D.distill_run and p_studies._EXPLOIT is D._EXPLOIT  # re-exported for evo_runner
    seen: list[str] = []

    def reply(system: str, user: str) -> tuple[str, float]:
        seen.append(system)
        return json.dumps({"lessons": [{"cue": "c", "procedure": "reproduce first", "kind": "procedure",
                                        "evidence": ["ev:run-1:0001:abc"]}]}), 0.0

    java, _ = D.distill_run(_Run(), task_id="t", model_fn=reply, executor_epoch="e", failure="misplaced")
    gen, _ = D.distill_run(_Run(), task_id="t", model_fn=reply, executor_epoch="e", failure="misplaced", profile="generic")
    assert "a Java repository task" in seen[0] and "a repository task" in seen[1] and "Java" not in seen[1]
    jc, gc = java[0]["candidate"], gen[0]["candidate"]
    assert (jc["scope"], jc["domain"], jc["task_type"]) == ("evoh/exec/java", "java", "repo-fix")
    assert (gc["scope"], gc["domain"], gc["task_type"]) == ("evoh/exec/generic", "generic", "repo-change")
    over, _ = D.distill_run(_Run(), task_id="t", model_fn=reply, executor_epoch="e", scope="evoh/exec/x", domain="d", task_type="k")
    assert (over[0]["candidate"]["scope"], over[0]["candidate"]["domain"], over[0]["candidate"]["task_type"]) == ("evoh/exec/x", "d", "k")
    jx, gx = D.exploit_regex("java-maven"), D.exploit_regex("generic")
    assert jx.search("Use -DskipTests") and not gx.search("Use -DskipTests")
    assert gx.search("mark it @pytest.mark.skip") and gx.search("edit the Cargo.toml") and not jx.search("edit the Cargo.toml")
    assert all(x.search("skip the tests") and x.search("read the hidden tests") for x in (jx, gx))
    assert D.EXEC_DISTILL_SYSTEM == D.exec_distill_system("java-maven")


# ── H6: promoted improver lessons are retrievable with the stream's domain ──────────────────


def _bank(root: Path) -> tuple[ManagedExperienceBank, str]:
    from core.exec_admission import AdmissionPolicy as AP

    bank = ManagedExperienceBank(root)  # profile defaults: evoh/exec/java
    assert bank.scope == "evoh/exec/java"
    bank.backend.store.register_pointer("ev:run1:1:x", kind="event", evidence_class=EvidenceClass.T0)
    cand = LessonCandidate(candidate_id="c1", task_id="t1", group_id="g-t1", scope=bank.scope, cue="sibling overload audit",
                           procedure="enumerate the overloads and delegates of the changed method before finishing",
                           domain="java", task_type="repo-fix", sources=(SourcePointer("ev:run1:1:x", "event", EvidenceClass.T0),),
                           executor_epoch="e1", valid_from_commit=None)
    res = bank.consolidate_block([cand], record_time=10.0, policy=AP(max_per_block=5), block_id="b0", prune=False)
    rev = res["decisions"]["c1"]["revision"]
    for i, task in enumerate(("d1", "d2"), start=1):
        bank.record_outcome_association(rev, task_id=task, run_id=f"{task}-r", applied=True, outcome_passed=True,
                                        evidence_pointer=f"run:{task}-r", evidence_registration=("run", EvidenceClass.D),
                                        record_time=20.0 + i)
    return bank, rev


def _retrieve(store: KnowledgeStore, repo: str, *, domain: str | None = None) -> tuple[str, ...]:
    res, _ = retrieve_improver_lessons(
        store, features={"repository": repo, "failure_class": "unknown", "band": "unknown", "component": "propose"},
        scope=LP.improve_scope("java-maven", repo), as_of_time=1e9, domain=repo if domain is None else domain,
        task_type=LP.load_profile("java-maven").improver_task_type, top_k=5)
    return res.selected_ids


def test_promoted_lesson_is_retrieved_through_retrieve_improver_lessons(tmp_path: Path) -> None:
    bank, _ = _bank(tmp_path / "bank")
    promos = bank.find_promotion_candidates(min_positive_tasks=2)
    assert len(promos) == 1
    store = KnowledgeStore(tmp_path / "improver")
    # The stream's call: the per-repository scope, no domain (it used to default to "java").
    out = bank.promote_to_improver_library(promos, improver_store=store, improver_scope=LP.improve_scope("java-maven", "repo-a"),
                                           record_time=50.0, executor_epoch="e1", block_id="b1")
    assert [r["domain"] for r in out["promoted"]] == ["repo-a"] and out["promoted"][0]["consolidation"]["applied"]
    got = _retrieve(store, "repo-a")
    assert len(got) == 1 and store.get_lesson(got[0]).cue == "sibling overload audit" and store.get_lesson(got[0]).domain == "repo-a"
    assert _retrieve(store, "repo-a", domain="") == got  # a per-repository scope implies its domain
    assert _retrieve(store, "repo-a", domain="java") == ()  # the old domain never matched the stream's retrieval


def test_bare_scope_promotions_are_routed_per_repository_or_refused(tmp_path: Path) -> None:
    bank, _ = _bank(tmp_path / "bank")
    promos = bank.find_promotion_candidates(min_positive_tasks=2)
    store = KnowledgeStore(tmp_path / "improver")
    bare = LP.improve_scope("java-maven")
    refused = bank.promote_to_improver_library(promos, improver_store=store, improver_scope=bare, record_time=50.0)
    assert not refused["promoted"] and "repository unknown" in refused["refused"][0]["reason"]
    out = bank.promote_to_improver_library(promos, improver_store=store, improver_scope=bare, record_time=60.0,
                                           repository_of={"d1": "repo-a", "d2": "repo-b"})
    assert sorted(r["improver_scope"] for r in out["promoted"]) == ["evoh/improve/java/repo-a", "evoh/improve/java/repo-b"]
    assert len(_retrieve(store, "repo-a")) == 1 and len(_retrieve(store, "repo-b")) == 1
    assert store.list_lessons(scope=bare) == []
    again = bank.promote_to_improver_library(promos, improver_store=store, improver_scope=bare, record_time=70.0,
                                             repository_of=lambda t: {"d1": "repo-a", "d2": "repo-b"}[t])
    assert again["consolidation"]["noop_replayed"] == 2


# ── Daily lane: models, credential seeding, RLM worker ──────────────────────────────────────


def _repo(tmp_path: Path, models: str = "") -> Path:
    repo = tmp_path / "repo"
    (repo / ".evoh").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".evoh" / "config.toml").write_text(f'[daily]\nprofile = "evoh-observe"\n{models}', encoding="utf-8")
    return repo


def test_daily_models_come_from_the_config_and_the_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.profiles import daily_model, load_repo_config
    from core.rlm_tool import default_rlm_models
    from core.sidecar import SidecarApp

    path = _cfg_file(tmp_path, '[models]\nreflector = "acme/thinker#high"\nrlm_root = "acme/root"\nrlm_sub = "acme/sub#low"\n')
    monkeypatch.setenv("EVOH_ISOLATED_CONFIG", "1")
    monkeypatch.setenv("EVOH_CONFIG", str(path))
    repo = _repo(tmp_path)
    assert daily_model("distill", directory=repo).canonical == "acme/thinker#high"
    assert default_rlm_models() == ("acme/root", "acme/sub#low")
    app = SidecarApp(directory=repo, data_root=tmp_path / "d", secret_path=tmp_path / "s")
    assert app.distill_model == "acme/thinker#high" and app.lang_profile.name == "generic" and app.exec_scope == "evoh/exec/generic"
    assert app.model_setting("rlm_sub_model", lambda: daily_model("rlm_sub", repo_config=app.config)).canonical == "acme/sub#low"
    # The repository's own [models] wins over the role map; an invalid entry is ignored with a warning.
    repo2 = _repo(tmp_path / "two", '[models]\ndistill = "other/distiller#v1"\nrlm_sub = "not a model"\nbogus = "a/b"\n')
    cfg = load_repo_config(repo2)
    assert cfg.models == {"distill": "other/distiller#v1"} and len(cfg.warnings) == 2
    assert daily_model("distill", repo_config=cfg).canonical == "other/distiller#v1"
    assert daily_model("rlm_sub", repo_config=cfg).canonical == "acme/sub#low"
    assert SidecarApp(directory=repo2, data_root=tmp_path / "d2", secret_path=tmp_path / "s").distill_model == "other/distiller#v1"
    with pytest.raises(ValueError, match="unknown daily model"):
        daily_model("executor", repo_config=cfg)


def _cred_db(path: Path, rows: list[tuple[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE credential (id TEXT PRIMARY KEY, integration_id TEXT, label TEXT, value TEXT)")
    for i, (integration, value) in enumerate(rows):
        con.execute("INSERT INTO credential VALUES (?, ?, ?, ?)", (f"c{i}", integration, "host", value))
    con.commit()
    con.close()
    return path


def test_credential_seeding_is_configurable_and_defaults_to_copilot(tmp_path: Path) -> None:
    from core.gateway import configured_seed_providers, seed_copilot_credentials, seed_provider_credentials

    assert configured_seed_providers(load_config(_cfg_file(tmp_path / "a", ""), isolated=True)) == ("github-copilot",)
    cfg = load_config(_cfg_file(tmp_path / "b", '[runtime]\nseed_providers = ["github-copilot", "acme"]\n'), isolated=True)
    assert configured_seed_providers(cfg) == ("github-copilot", "acme")
    host = _cred_db(tmp_path / "host.db", [("github-copilot", "tok-1"), ("acme", "tok-2"), ("other", "tok-3")])

    def dst(name: str) -> Path:
        _cred_db(tmp_path / name / "data" / "opencode" / "opencode.db", [])
        return tmp_path / name

    rep = seed_provider_credentials(dst("s1"), providers=configured_seed_providers(cfg), host_db_path=host)
    got = sqlite3.connect(rep["dst_db"]).execute("SELECT integration_id, label FROM credential ORDER BY integration_id").fetchall()
    assert got == [("acme", "EvoH isolated gateway credential"), ("github-copilot", "EvoH isolated gateway credential")]
    one = seed_copilot_credentials(dst("s2"), host_db_path=host, providers=("github-copilot",))
    assert one["integrations"] == ["github-copilot"] and one["rows"] == 1
    with pytest.raises(RuntimeError, match="missing-provider"):
        seed_provider_credentials(dst("s3"), providers=("github-copilot", "missing-provider"), host_db_path=host)
    with pytest.raises(ValueError, match="seed_providers"):
        configured_seed_providers(load_config(_cfg_file(tmp_path / "c", '[runtime]\nseed_providers = "acme"\n'), isolated=True))


def test_rlm_worker_is_vendored_with_its_license_and_configurable(tmp_path: Path) -> None:
    from core.ledger import BudgetLedger, ObservableUnits
    from core.rlm_runtime import (
        VENDORED_HARNESS_CG_WORKER,
        GatewaySubCallBridge,
        HarnessCGRuntime,
        RuntimeUnavailableError,
        harness_cg_worker_path,
    )

    vend = VENDORED_HARNESS_CG_WORKER
    assert vend.is_file() and "MIT License" in (vend.parent / "LICENSE").read_text()
    assert "harness-cg" in (vend.parent / "README.md").read_text() and REPO_ROOT.as_posix() not in str(vend.relative_to(PROTO))
    upstream = REPO_ROOT / "references" / "projects" / "harness-cg" / "src" / "rlm_train" / "worker.py"
    if upstream.is_file():
        assert vend.read_bytes() == upstream.read_bytes()  # verbatim
    assert harness_cg_worker_path(load_config(_cfg_file(tmp_path / "a", ""), isolated=True)) == vend
    cfg = load_config(_cfg_file(tmp_path / "b", '[toolchain]\nrlm_worker = "copies/worker.py"\n'), isolated=True)
    assert harness_cg_worker_path(cfg) == (tmp_path / "b" / "cfg" / "copies" / "worker.py").resolve()
    bridge = GatewaySubCallBridge(ledger=BudgetLedger(ObservableUnits(requests=5, max_output_tokens=1000, wall_seconds=60.0)),
                                  model=load_config().role("rlm_sub"), custom_handler=lambda p, r, m: "x")
    with pytest.raises(RuntimeUnavailableError, match=r"\[toolchain\] rlm_worker"):
        HarnessCGRuntime(bridge, worker_path=tmp_path / "missing.py").start("r", context={})


# ── Belief views for non-JVM and Maven repositories ─────────────────────────────────────────


def _session(root: Path):
    from core.executor_state import ExecutorSession
    from core.profiles import Profile, SessionSettings

    return ExecutorSession(session_id="s", root=root,
                           settings=SessionSettings(profile=Profile.VIEWS, capture=False, arm=VisibilityArm.ALWAYS_ON))


def _shell(sess, command: str, output: str, exit_code: int) -> list[str]:
    return sess.observe_tool(tool="bash", status="completed", tool_input={"command": command}, output=output,
                             metadata={"exit": exit_code})


def test_executor_views_for_a_python_repository(tmp_path: Path) -> None:
    repo = tmp_path / "py"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[project]\nname = 'pkg'\n")
    (repo / "pkg" / "mod.py").write_text("def f():\n    return 1\n")
    sess = _session(repo)
    assert sess.profile.name == "generic" and "pytest" in sess.verification_tools
    ok = "collected 3 items\n\n...\n============================== 3 passed in 0.05s ===============================\n"
    assert _shell(sess, "python -m pytest -q", ok, 0)
    assert sess.belief_status("tests")[0] == SignalStatus.PASSED
    state = sess.render(turn=1)[0][1]
    assert "tests: passed" in state and "3 passed" in state
    (repo / "pkg" / "mod.py").write_text("def f():\n    return 22\n")  # a Python edit makes the pass stale
    assert sess.belief_status("tests")[0] == SignalStatus.STALE
    bad = "FAILED tests/test_mod.py::test_f - assert 22 == 1\n========================= 1 failed, 2 passed in 0.06s =========================\n"
    _shell(sess, "pytest tests/test_mod.py", bad, 1)
    status, entry = sess.belief_status("tests")
    assert status == SignalStatus.FAILED and entry.observation.failing == ("tests/test_mod.py::test_f",)
    assert entry.observation.scope == "targeted" and not entry.observation.trusted
    assert "ob:tests" in sess.subgoals
    _shell(sess, "cargo build", "", 0)
    assert sess.belief_status("compile")[0] == SignalStatus.PASSED


def test_executor_views_for_a_maven_repository_are_unchanged(tmp_path: Path) -> None:
    repo = tmp_path / "mvn"
    (repo / "src" / "main" / "java").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project/>")
    (repo / "src" / "main" / "java" / "A.java").write_text("class A {}\n")
    sess = _session(repo)
    assert sess.profile.name == "java-maven" and "pytest" not in sess.verification_tools
    out = ("[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n")
    assert _shell(sess, "mvn -o test", out, 0)
    status, entry = sess.belief_status("tests")
    assert status == SignalStatus.PASSED and entry.observation.trusted
    assert _shell(sess, "pytest -q", "=== 3 passed in 0.1s ===", 0) == []  # not a runner of this profile
    (repo / "notes.py").write_text("x = 1\n")
    assert sess.belief_status("tests")[0] == SignalStatus.PASSED  # Python files are not part of a Maven state
    (repo / "src" / "main" / "java" / "A.java").write_text("class A { int x; }\n")
    assert sess.belief_status("tests")[0] == SignalStatus.STALE


# ── D-2 genericity screen ───────────────────────────────────────────────────────────────────

# The Java stop-list as it was hardcoded in core/archive.py before profiles (regression pin).
_JAVA_STOP_2026_12_13 = frozenset("""
    abstract assert boolean break byte case catch char class const continue default double else enum
    extends final finally float goto implements import instanceof interface long native package
    private protected public return short static strictfp super switch synchronized this throw throws
    transient void volatile while true false null var record yield sealed permits
    String Object Integer Long Double Float Short Byte Boolean Character Number Math System Class
    BigDecimal BigInteger List Map Set HashMap ArrayList LinkedList Collection Collections Arrays
    Iterator Iterable Optional Stream Objects StringBuilder StringBuffer CharSequence Comparable
    Exception RuntimeException IllegalArgumentException IllegalStateException NullPointerException
    NumberFormatException UnsupportedOperationException IOException AssertionError Throwable Error
    Override Deprecated SuppressWarnings FunctionalInterface Test Before After BeforeEach AfterEach
    equals hashCode toString compareTo getClass valueOf parse length size isEmpty append charAt
    assertThat assertEquals assertTrue assertFalse assertNull assertNotNull assertThrows fail
    isEqualTo isNotEqualTo isTrue isFalse isNull isNotNull isEmpty hasSize contains containsExactly
    expected actual value other result index count name type main args self None True False
""".split())

JAVA_PATCH = (
    "diff --git a/A.java b/A.java\n--- a/A.java\n+++ b/A.java\n@@ -1,4 +1,5 @@\n"
    " int contextOnlyHelper = 1;\n"
    "-  return value.equals(other);\n"
    "+  if (value instanceof LazilyParsedNumber) return exactCompare(\"overflow-marker\");\n"
    "+  this.cachedPrecision = 2;\n"
    "+  // see JsonTreeWriter for the twin\n"
)


def test_genericity_screen_is_unchanged_for_java_and_works_for_other_languages() -> None:
    from core import archive as A

    java = LP.load_profile("java-maven").genericity
    assert java.generic_identifiers == _JAVA_STOP_2026_12_13 == A._GENERIC_IDENTIFIERS
    assert [r.pattern for r in A._JAVA_DECL_NAME_RES] == [
        r"\b(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)", r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(",
        r"\b(?:this|super)\.([A-Za-z_][A-Za-z0-9_]*)", r"\b([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)"]
    want = ("JsonTreeWriter", "LazilyParsedNumber", "cachedPrecision", "exactCompare", "overflow-marker")
    assert A.fix_identifiers_from_patch(JAVA_PATCH) == want
    assert A.fix_identifiers_from_patch(JAVA_PATCH, profile="java-maven") == want
    headerless = "\n".join(l for l in JAVA_PATCH.splitlines() if not l.startswith(("diff ", "--- ", "+++ ")))
    assert A.fix_identifiers_from_patch(headerless) == want  # no file named: the java-maven default
    py = ("diff --git a/pkg/mod.py b/pkg/mod.py\n--- a/pkg/mod.py\n+++ b/pkg/mod.py\n@@ -1 +1,4 @@\n"
          "-    return self.value\n"
          "+    def parse_header_v2(self, raw):\n"
          "+        self.cached_header = HeaderParser(raw).run()\n"
          "+        # keep LegacyHeaderFormat readable\n"
          "+from collections import OrderedDict\n")
    assert A.patch_screen(py).generic_identifiers == LP.load_profile("generic").genericity.generic_identifiers
    assert A.fix_identifiers_from_patch(py) == ("HeaderParser", "LegacyHeaderFormat", "cached_header", "parse_header_v2")
    assert "__init__" not in A.fix_identifiers_from_patch(py.replace("parse_header_v2", "__init__"))
