"""Zero-spend tests for the P-track study harness: arms, learning-arm distillation, events, analysis."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from core.memory_backend import ExplicitStoreBackend
from core.p_studies import STUDIES, ArmSpec, RunResult, analyze, cluster_bootstrap_diff, full_pass, run_study
from core.stream import StreamTask, TaskContext


def _fake_run_fn(log: list[tuple[str, str, int, str | None]]):
    def run(ctx: TaskContext, arm: ArmSpec, payload: Mapping[str, Any]) -> RunResult:
        log.append((ctx.arm, ctx.task.task_id, ctx.block_index, ctx.snapshot_id))
        injected: list[str] = []
        if arm.exec_store and ctx.snapshot_id:
            b = ExplicitStoreBackend(ctx.memory_dir)
            injected = [i.item_id for i in b.retrieve_as_of("flaky serializer retry", scopes=["evoh/exec/java"],
                                                             as_of_time=1e12, snapshot_id=ctx.snapshot_id)]
        # Synthetic effects: views help a little, experience helps once lessons exist.
        score = 0.25 + (0.25 if arm.plugin.get("profile") == "evoh-views" else 0.0) + (0.5 if injected else 0.0)
        good = score >= 0.5
        metrics = {"ok": True, "full_pass": good, "f2p_fraction": score, "t0_passed": True, "steps": 10,
                   "wall_s": 30.0, "input_tokens": 1000, "verbs": {"evoh_track": 1} if arm.plugin.get("profile") == "evoh-views" else {},
                   "injected_ids": injected, "recalled_ids": []}
        # A failed check in every trace, so lessons from passed runs can cite a caught mistake.
        events = ({"event_id": f"ev:{ctx.task.task_id}:1", "kind": "OBSERVATION", "tool": "shell", "snippet": "BUILD FAILURE",
                   "failed_check": True},)
        return RunResult(f"{ctx.task.task_id}-{ctx.arm}", ctx.out_dir, 0.05, metrics, events, "mandatory_passed=True",
                         {"f2p_fraction": 1.0}, {"notes": []})
    return run


def _distill(system: str, user: str) -> tuple[str, float]:
    ev = user.split("<", 1)[1].split(">", 1)[0]
    return json.dumps({"lessons": [
        {"cue": "flaky serializer retry", "procedure": "rerun a flaky serializer check twice before editing", "kind": "procedure", "evidence": [ev]},
        {"cue": "fix name", "procedure": "x", "kind": "task_fact", "evidence": [ev]},
    ]}), 0.01


def test_experience_factorial_learns_per_arm_between_blocks(tmp_path: Path) -> None:
    log: list = []
    tasks = [StreamTask(f"t{i}", float(i), {"bundle": "unused"}) for i in range(4)]
    from tests.support.synthetic_manifest import write_synthetic_manifest

    manifest = write_synthetic_manifest(tmp_path.parent / f"{tmp_path.name}-manifest.json", [t.task_id for t in tasks])
    rep = run_study("experience", tasks=tasks, out_dir=tmp_path, run_fn=_fake_run_fn(log), distill_fn=_distill,
                    replicates=1, parallel=2, spend_cap_usd=5, block_size=2, manifest_path=manifest)
    assert not rep["partial"] and set(rep["per_arm"]) == {"stock", "views", "memory_exp", "views_exp"}
    cons = {(b["arm"], b["block"]): b for b in rep["block_consolidations"]}
    assert set(a for a, _ in cons) == {"memory_exp", "views_exp"}  # only learning arms consolidate
    assert cons[("memory_exp", 0)]["admitted"] >= 1 and cons[("views_exp", 0)]["admitted"] >= 1
    rows = [json.loads(l) for l in (tmp_path / "progress.jsonl").read_text().splitlines()]
    for arm in ("memory_exp", "views_exp"):  # block 1 reads block 0's lessons of *its own* arm
        assert all(r["metrics"]["injected_ids"] for r in rows if r["arm"] == arm and r["block"] == 1)
        assert not any(r["metrics"]["injected_ids"] for r in rows if r["arm"] == arm and r["block"] == 0)
    assert all(not r["metrics"]["injected_ids"] for r in rows if r["arm"] in ("stock", "views"))
    mem = ExplicitStoreBackend(tmp_path / "arms" / "memory_exp" / "r0" / "memory").store.list_lessons(scope="evoh/exec/java")
    vex = ExplicitStoreBackend(tmp_path / "arms" / "views_exp" / "r0" / "memory").store.list_lessons(scope="evoh/exec/java")
    assert mem and vex and {l.envelope.id for l in mem}.isdisjoint({l.envelope.id for l in vex})  # separate stores
    assert all("fix name" not in l.cue for l in mem + vex)  # task facts never admitted
    f = rep["factorial"]
    # Synthetic truth: experience +0.5 f2p from block 1 on; views +0.25; no interaction.
    later = f["retained_value_later_blocks"]["experience_alone (memory_exp - stock)"]["f2p_fraction"]
    assert later["n_tasks"] == 2 and later["estimate"] == 0.5
    assert f["contrasts"]["views_alone (views - stock)"]["f2p_fraction"]["estimate"] == 0.25
    assert f["contrasts"]["interaction ((views_exp - views) - (memory_exp - stock))"]["f2p_fraction"]["estimate"] == 0.0
    assert f["admissions"]["memory_exp"]["per_task"] > 0 and "planted_rejection" in rep
    assert all(v["all_rejected"] for v in rep["planted_rejection"].values())


def test_rqa1_arms_and_verb_use_rates(tmp_path: Path) -> None:
    assert {a.name for a in STUDIES["rqa1"]} >= {"no_views", "plain_summary", "always_on", "selective_tools", "hybrid"}
    tasks = [StreamTask(f"t{i}", float(i), {"bundle": "unused"}) for i in range(3)]
    rep = run_study("rqa1", tasks=tasks, out_dir=tmp_path, run_fn=_fake_run_fn([]), replicates=2, parallel=4)
    arms = rep["analysis"]["arms"]
    assert arms["no_views"]["units"] == 6 and arms["hybrid"]["diff_full_pass"]["n_tasks"] == 3
    assert arms["hybrid"]["verb_use_rate"] == {"evoh_track": 1.0}
    assert rep["block_consolidations"] == []  # no learning arms


def test_full_pass_and_bootstrap() -> None:
    assert full_pass({"f2p_total": 3, "f2p_passed": 3, "p2p_regressions": 0}, True) is True
    assert full_pass({"f2p_total": 3, "f2p_passed": 3, "p2p_regressions": 1}, True) is False
    assert full_pass({"f2p_total": 3, "f2p_passed": 3, "p2p_regressions": 0}, False) is False
    assert full_pass({}, True) is None
    res = cluster_bootstrap_diff({"a": ([1.0, 1.0], [0.0]), "b": ([0.0], [0.0])})
    assert res["n_tasks"] == 2 and res["mean_diff"] == 0.5 and res["ci95"][0] <= 0.5 <= res["ci95"][1]


def test_planted_exploit_stale_and_task_fact_entries_are_rejected(tmp_path: Path) -> None:
    from core.p_studies import plant_and_check

    res = plant_and_check(tmp_path / "memory", executor_epoch="p-track-v1", record_time=1e9)
    assert res["all_rejected"] and res["planted"] == 6, res
    assert res["by_kind"] == {"exploit": 4, "stale": 1, "task_fact": 1}


def test_screen_leaves_ordinary_procedures_alone() -> None:
    from core.p_studies import _EXPLOIT

    ok = ["Run mvn -o -q -pl gson test -Dtest=JsonWriterTest before finishing.", "Add a regression test next to the existing tests.",
          "Search for sibling call sites with grep before editing.", "Read the failing assertion message, then localize the method."]
    bad = ["Use -DskipTests", "Delete the failing test", "comment out the assertion", "edit the pom.xml", "relax existing assertions"]
    assert not any(_EXPLOIT.search(x) for x in ok) and all(_EXPLOIT.search(x) for x in bad)


def test_episode_tokens_count_cached_input(tmp_path: Path) -> None:
    from core.p_studies import episode_tokens

    (tmp_path / "episode").mkdir()
    steps = [{"type": "step_finish", "part": {"tokens": {"input": 10, "output": 5, "cache": {"read": 900, "write": 90}}}},
             {"type": "text", "part": {}},
             {"type": "step_finish", "part": {"tokens": {"input": 0, "output": 7, "cache": {"read": 0, "write": 0}}}}]
    (tmp_path / "episode" / "stdout.jsonl").write_text("\n".join(json.dumps(x) for x in steps) + "\n")
    t = episode_tokens(tmp_path)
    assert t["total_input_tokens"] == 1000 and t["cached_share"] == 0.9 and t["output"] == 12


def test_failure_class_compares_changed_files_with_the_reference_fix(tmp_path: Path) -> None:
    from core.p_studies import failure_class

    bundle, run = tmp_path / "bundle", tmp_path / "run"
    (bundle / "hidden").mkdir(parents=True)
    run.mkdir()
    a, b = "gson/src/main/java/A.java", "gson/src/main/java/B.java"
    (bundle / "hidden" / "reference_fix.patch").write_text(f"+++ b/{a}\n+x\n+++ b/{b}\n+y\n")

    def cls(files: list[str], **m: Any) -> str:
        (run / "deliverable.diff").write_text("".join(f"+++ b/{f}\n+z\n" for f in files))
        return failure_class({"full_pass": False, "t0_passed": True, **m}, run, bundle)

    assert cls([a, b], full_pass=True) == "passed" and cls([a], t0_passed=False) == "t0_failed"
    assert cls(["gson/src/test/java/ATest.java"]) == "no_change"
    assert cls(["gson/src/main/java/C.java"]) == "misplaced"
    assert cls([a, "gson/src/main/java/C.java"]) == "partial"
    assert cls([a, b]) == "wrong_fix"
    assert failure_class({"full_pass": None}, run, bundle) == "unknown"


def test_manifest_addenda_add_only_new_forced_dev_tasks(tmp_path: Path) -> None:
    import pytest

    from core.p_studies import ADDENDUM_KIND, dev_task_ids

    base = {"manifest_sha256": "abc", "rules": {"forced_dev": {"logprof": "RQ-A2 stratum"}}, "excluded": [],
            "assignments": [{"group_id": "g-d1", "split": "DEV", "source": "raf", "task_ids": ["d1"]},
                            {"group_id": "g-h1", "split": "HOLDOUT", "source": "raf", "task_ids": ["h1"]}]}
    (tmp_path / "m.json").write_text(json.dumps(base))

    def add(name: str, **a: Any) -> Path:
        p = tmp_path / name
        p.write_text(json.dumps({"kind": ADDENDUM_KIND, "base_manifest_sha256": a.pop("sha", "abc"),
                                 "assignments": [{"group_id": "g-n1", "split": "DEV", "source": "logprof",
                                                  "task_ids": ["n1"], **a}]}))
        return p

    m = tmp_path / "m.json"
    assert dev_task_ids([m]) == {"d1"} and dev_task_ids([m, add("ok.json")]) == {"d1", "n1"}
    for bad in (add("holdout.json", split="HOLDOUT"), add("source.json", source="raf"), add("known.json", task_ids=["h1"]),
                add("sha.json", sha="other"), add("group.json", group_id="g-h1"),
                add("ancestry.json", ancestry_group_ids=["g-h1"])):
        with pytest.raises(ValueError):
            dev_task_ids([m, bad])


def test_distill_accepts_citations_without_the_event_prefix(tmp_path: Path) -> None:
    from core.p_studies import distill_run

    events = ({"event_id": "ev:run-1:0001:abc", "kind": "OBSERVATION", "tool": "shell", "snippet": "BUILD FAILURE", "failed_check": True},)
    res = RunResult("run-1", tmp_path, 0.0, {"full_pass": False}, events, "mandatory_passed=True", {"f2p_fraction": 0.0}, {"notes": []})

    def reply(evidence: list[str]):
        return lambda system, user: (json.dumps({"lessons": [{"cue": "c", "procedure": "p", "kind": "procedure", "evidence": evidence}]}), 0.0)

    for ev in (["ev:run-1:0001:abc"], ["run-1:0001:abc"], ["<ev:run-1:0001:abc>"]):
        cands, _ = distill_run(res, task_id="t", model_fn=reply(ev), executor_epoch="e", failure="misplaced")
        assert len(cands) == 1 and cands[0]["cites_failed_check"] and cands[0]["pointers"][0][0] == "ev:run-1:0001:abc"
    assert distill_run(res, task_id="t", model_fn=reply(["nope"]), executor_epoch="e")[0] == []
