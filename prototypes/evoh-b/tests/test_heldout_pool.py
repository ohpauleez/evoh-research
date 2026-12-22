"""lid-eval P2 task supply (`core/heldout_pool.py`, `core/pool_cli.py`, the N-constituent composer): custody of
held-out material, private pool locations, keyed panels, 3-fault validation, the sealed manifest and archive,
per-constituent outcomes, and composites never reaching a learning stream.

Zero spend and no held-out data: every repository, bundle, manifest and archive here is synthetic or DEV material,
model calls are dry-run or scripted, and Maven is simulated except in one slow test, which validates a real 3-fault
composite of DEV primitives with offline Maven (set EVOH_SKIP_SLOW=1 to skip it). Tests name the critical property
they check (C1..C6, `core/heldout_pool.py`).
"""
from __future__ import annotations

import dataclasses
import difflib
import hashlib
import io
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tarfile
import types
from types import SimpleNamespace
from typing import Callable

import pytest

from core import compositional_tasks as ct
from core import fault_inject as fi
from core import heldout_pool as hp
from core.compositional_tasks import (
    UNSEEN_COMBINATION,
    CompositionValidationReport,
    compose_fault_bundles,
    constituent_hidden_tests,
    constituent_outcomes,
    validate_composed_bundle,
)
from core.p_assign import SplitRoutingError
from core.pool_cli import add_pool_commands
from core.records import SplitKind
from core.signals import SurefireReport
from core.supply_common import REPO_ROOT, rebase_tree
from core.tasks import hidden_outcome_details

CORE = Path(__file__).resolve().parents[1] / "core"


# ── shared synthetic material ─────────────────────────────────────────────────────────────────


def _diff(rel: str, old: str, new: str) -> str:
    lines = difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{rel}", f"b/{rel}", n=3)
    return f"diff --git a/{rel} b/{rel}\n" + "".join(lines)


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _frozen_manifest(path: Path, rows: list[tuple[str, str, str]], *, excluded: tuple[str, ...] = (), source: str = "fault") -> Path:
    """A frozen-manifest-shaped file: rows of (task_id, group_id, split)."""
    body = {
        "protocol_id": "test",
        "rules": {"forced_dev": {}},
        "assignments": [{"group_id": g, "source": source, "band": "band", "task_ids": [t], "split": s, "reason": "test",
                         "representative_time": "2026-01-01T00:00:00Z"} for t, g, s in rows],
        "excluded": [{"task_id": t, "reason": "screen: test"} for t in excluded],
    }
    body["manifest_sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _config(tmp: Path, *, manifests: list[Path], task_roots: list[Path]) -> Path:
    cfg = tmp / "evoh-test.toml"
    cfg.write_text("[paths]\nmanifests = [" + ", ".join(f'"{m}"' for m in manifests) + "]\n"
                   "task_roots = [" + ", ".join(f'"{r}"' for r in task_roots) + "]\n", encoding="utf-8")
    return cfg


def _run_cli(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="evoh")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add_pool_commands(sub)
    args = ap.parse_args(argv)
    return int(args.func(args))


# Java source of one synthetic class: method `value<i>` (the fault target) and `other<i>`.
def _clean_src(i: int, cls: str | None = None) -> str:
    cls = cls or f"A{i}"
    return (f"package p;\n\npublic final class {cls} {{\n  public static int value{i}(int x) {{\n    int y = x;\n"
            f"    y = y + {i};\n    return y;\n  }}\n\n  public static int other{i}(int x) {{\n    int z = x;\n"
            f"    z = z * 2;\n    return z;\n  }}\n}}\n")


def _faulty_src(i: int, cls: str | None = None) -> str:
    return _clean_src(i, cls).replace(f"y = y + {i};", f"y = y - {i};")


def _test_src(i: int, *, hidden: bool) -> str:
    body = (f"  @Test\n  public void testValue{i}() {{\n    assert A{i}.value{i}(1) == {1 + i};\n  }}\n\n" if hidden else "")
    return f"package p;\n\nimport org.junit.Test;\n\npublic class A{i}Test {{\n{body}  @Test\n  public void testKeep{i}() {{\n  }}\n}}\n"


MAIN = "mod/src/main/java/p/A{}.java"
TEST = "mod/src/test/java/p/A{}Test.java"


def _symptom(i: int) -> str:
    return f"java.lang.AssertionError: expected value {1 + i} but was {1 - i} for input one"


def _fault_bundle(root: Path, tid: str, i: int, *, n: int = 3, parent_sha: str = "base0", repository: str = "demo") -> Path:
    """A validated single-fault bundle in the `fault_inject` layout: the shared tree of classes A1..An with fault `i`
    applied and its hidden test removed; hidden fault, fix and test patches."""
    bundle = root / tid
    ws = bundle / "workspace"
    for k in range(1, n + 1):
        _write(ws, MAIN.format(k), _faulty_src(k) if k == i else _clean_src(k))
        _write(ws, TEST.format(k), _test_src(k, hidden=k != i))
    main, test = MAIN.format(i), TEST.format(i)
    hidden = bundle / "hidden"
    _write(hidden, "fault.patch", _diff(main, _clean_src(i), _faulty_src(i)))
    _write(hidden, "reference_fix.patch", _diff(main, _faulty_src(i), _clean_src(i)))
    _write(hidden, "reference_tests.patch", _diff(test, _test_src(i, hidden=False), _test_src(i, hidden=True)))
    brief = (f"# Task\n\n## Observed Failing Behavior\n```\n{_symptom(i)}\n```\n\n## Environment\nJava 21, Maven module `mod`.\n")
    _write(bundle, "brief_hard.md", brief)
    _write(bundle, "brief_easy.md", brief)
    b = bundle.resolve()
    meta = {
        "task_id": tid, "repository": repository, "commit_sha": f"c-{tid}", "parent_sha": parent_sha,
        "timestamp": "2026-01-01T00:00:00+00:00", "bundle_dir": str(b), "workspace_dir": str(b / "workspace"),
        "hidden_dir": str(b / "hidden"), "reference_patch_path": str(b / "hidden" / "reference_tests.patch"),
        "reference_test_files": [test], "reference_test_classes": [f"p.A{i}Test"], "main_files": [main],
        "maven_module": "mod", "start_source_fingerprint": f"fp-{tid}", "brief_easy_path": str(b / "brief_easy.md"),
        "brief_hard_path": str(b / "brief_hard.md"),
        "parent_failure_excerpt": f"[ERROR] Tests run: 1, Failures: 1\n{_symptom(i)}\n\tat p.A{i}Test.testValue{i}(A{i}Test.java:8)\n",
        "validation_summary": {"validated": True, "source": "fault_injection", "target": {"file": main, "method": f"value{i}"},
                               "touched_methods": [f"{main}#value{i}"], "hidden_failing_tests": [f"p.A{i}Test#testValue{i}"]},
    }
    _write(bundle, "task_meta.json", json.dumps(meta, indent=1))
    return bundle


def _singles(root: Path, n: int = 3, *, prefix: str = "demo-fault-s") -> list[Path]:
    return [_fault_bundle(root, f"{prefix}{i}", i, n=n) for i in range(1, n + 1)]


# ── C1: exclusions — held-out names never leave the hashing function ─────────────────────────


SECRET_TOKENS = ("zebraQuux", "Secret.java", "vaultOnlyMethod", "Vaulted.java", "archivedTarget", "excludedThing",
                 "Excluded.java", "heldoutLogTarget", "LogOnly.java")


def _raf_like_bundle(root: Path, tid: str, rel: str, cls: str, method: str) -> Path:
    """A bundle whose touched method is only discoverable from its reference fix (no recorded target)."""
    clean = f"package p;\n\npublic final class {cls} {{\n  public static int {method}(int x) {{\n    int y = x;\n    y = y + 1;\n    return y;\n  }}\n}}\n"
    faulty = clean.replace("y = y + 1;", "y = y + 2;")
    bundle = root / tid
    _write(bundle / "workspace", rel, faulty)
    _write(bundle / "hidden", "reference_fix.patch", _diff(rel, faulty, clean))
    _write(bundle, "task_meta.json", json.dumps({"task_id": tid, "repository": "demo", "parent_sha": "p", "commit_sha": "c",
                                                 "validation_summary": {"source": "raf"}}))
    return bundle


def _zst_archive(path: Path, files: dict[str, bytes]) -> Path:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        for name, data in sorted(files.items()):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    subprocess.run(["zstd", "-q", "-o", str(path)], input=raw.getvalue(), check=True)
    return path


@pytest.fixture()
def exclusion_world(tmp_path: Path) -> SimpleNamespace:
    """Synthetic task roots, manifest, held-out archive and supply logs; one mined DEV task needs a git repository."""
    roots = tmp_path / "tasks"
    dev_fault = _fault_bundle(roots, "dev-fault-1", 1, n=1)
    dev_raf = _raf_like_bundle(roots, "dev-raf-1", "mod/src/main/java/p/Calc.java", "Calc", "clampIt")
    _raf_like_bundle(roots, "hold-raf-1", "mod/src/main/java/p/Secret.java", "Secret", "zebraQuux")
    _raf_like_bundle(roots, "excl-raf-1", "mod/src/main/java/p/Excluded.java", "Excluded", "excludedThing")
    # A mined task (no reference fix in its bundle): its touched methods come from the fix commit.
    repo = tmp_path / "repo"
    repo.mkdir()
    rel = "mod/src/main/java/p/Mined.java"
    src = "package p;\n\npublic final class Mined {\n  public static int minedMethod(int x) {\n    int y = x;\n    y = y + 1;\n    return y;\n  }\n}\n"
    _write(repo, rel, src)
    rebase_tree(repo)
    parent = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    _write(repo, rel, src.replace("y + 1", "y + 3"))
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "fix"], check=True)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    _write(roots / "dev-mined-1", "task_meta.json", json.dumps({"task_id": "dev-mined-1", "repository": "demo", "parent_sha": parent,
                                                                 "commit_sha": commit, "validation_summary": {}}))
    # The VAULT task exists only in the held-out archive, which also carries a held-out supply log.
    vrel = "mod/src/main/java/p/Vaulted.java"
    vclean = "package p;\n\npublic final class Vaulted {\n  public static int vaultOnlyMethod(int x) {\n    int y = x;\n    y = y + 1;\n    return y;\n  }\n}\n"
    vfaulty = vclean.replace("+ 1", "+ 5")
    archive = _zst_archive(tmp_path / "heldout.tar.zst", {
        "tasks/vault-1/task_meta.json": json.dumps({"task_id": "vault-1", "validation_summary": {}}).encode(),
        "tasks/vault-1/hidden/reference_fix.patch": _diff(vrel, vfaulty, vclean).encode(),
        f"tasks/vault-1/workspace/{vrel}": vfaulty.encode(),
        "tasks/vault-1/workspace/mod/src/test/java/p/VaultedTest.java": b"class VaultedTest {}\n",
        "supply/heldout/fault_candidates.heldout.jsonl": (json.dumps({"task_id": "vault-1", "target": "mod/src/main/java/p/Hidden.java#archivedTarget@12"}) + "\n").encode(),
    })
    heldout_log = _write(tmp_path / "heldout-supply", "candidates.jsonl",
                         json.dumps({"task_id": "hold-raf-1", "target": "mod/src/main/java/p/LogOnly.java#heldoutLogTarget@3"}) + "\n")
    dev_log = _write(tmp_path / "supply", "fault_candidates.jsonl", "\n".join(json.dumps(r) for r in (
        {"task_id": "demo-fault-rejected", "target": "mod/src/main/java/p/Calc.java#twiceIt@20", "outcome": "rejected"},
        {"task_id": "excl-raf-1", "target": "mod/src/main/java/p/Excluded.java#excludedThing@4", "outcome": "validated"},
    )) + "\n")
    manifest = _frozen_manifest(tmp_path / "assignment" / "manifest.json", [
        ("dev-fault-1", "grp-d1", "DEV"), ("dev-raf-1", "grp-d2", "DEV"), ("dev-mined-1", "grp-d3", "DEV"),
        ("hold-raf-1", "grp-h1", "HOLDOUT"), ("vault-1", "grp-v1", "VAULT"),
    ], excluded=("excl-raf-1",))
    src_ = hp.ExclusionSources(manifests=(manifest,), task_roots=(roots,), repo=repo, supply_logs=(dev_log,),
                               heldout_supply_logs=(heldout_log,), heldout_archives=(archive,))
    held_ids = {"mod/src/main/java/p/Secret.java#zebraQuux", "mod/src/main/java/p/Vaulted.java#vaultOnlyMethod",
                "mod/src/main/java/p/Hidden.java#archivedTarget", "mod/src/main/java/p/Excluded.java#excludedThing",
                "mod/src/main/java/p/LogOnly.java#heldoutLogTarget"}
    dev_ids = {f"{MAIN.format(1)}#value1", "mod/src/main/java/p/Calc.java#clampIt", "mod/src/main/java/p/Calc.java#twiceIt",
               f"{rel}#minedMethod"}
    return SimpleNamespace(src=src_, roots=roots, repo=repo, manifest=manifest, archive=archive, dev_log=dev_log,
                           heldout_log=heldout_log, held_ids=held_ids, dev_ids=dev_ids, dev_fault=dev_fault, dev_raf=dev_raf,
                           tmp=tmp_path)


def test_c1_exclusions_list_dev_plainly_and_hash_held_out_without_leaking_names(exclusion_world: SimpleNamespace) -> None:
    w = exclusion_world
    key = b"k" * 32
    doc = hp.build_exclusions(w.src, key=key, created="2026-12-17")
    text = json.dumps(doc)
    assert set(doc["dev"]["methods"]) == w.dev_ids
    assert set(doc["heldout"]["hashes"]) == {hp.keyed(key, "method", m) for m in w.held_ids}
    assert not [t for t in SECRET_TOKENS if t in text], "a held-out or excluded name leaked into the exclusions document"
    assert key.hex() not in text and "kkkk" not in text and doc["key_sha256"] == hashlib.sha256(key).hexdigest()
    assert doc["dev"]["counts"]["supply_rows_hashed"] == 1  # the excluded task's row is hashed, never listed
    assert doc["heldout"]["counts"] == {"tasks": 3, "tasks_resolved": 3, "rows": 3, "hashes": 5}
    # The filter excludes both kinds and nothing else; a document under another key or altered is refused.
    out = w.tmp / "exclusions.json"
    out.write_text(json.dumps(doc))
    ex = hp.load_exclusions(out, key=key)
    assert all(ex.excludes_id(m) for m in w.held_ids | w.dev_ids)
    assert not ex.excludes_id("mod/src/main/java/p/Calc.java#freshMethod")
    assert ex(fi.TargetMethod("mod/src/main/java/p/Secret.java", "p.Secret", "zebraQuux", "zebraQuux(int x)", 4, 8))
    with pytest.raises(hp.PoolCustodyError, match="another pool key"):
        hp.load_exclusions(out, key=b"other-key")
    out.write_text(json.dumps({**doc, "dev": {**doc["dev"], "methods": []}}))
    with pytest.raises(hp.PoolCustodyError, match="exclusions_sha256"):
        hp.load_exclusions(out, key=key)


def test_c1_dev_exclusions_never_open_held_out_or_excluded_material(exclusion_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    w = exclusion_world
    read: list[str] = []
    orig = hp._DirView.read

    def spy(self: hp._DirView, rel: str) -> str | None:
        read.append(self.root.name)
        return orig(self, rel)

    monkeypatch.setattr(hp._DirView, "read", spy)
    monkeypatch.setattr(hp, "_archive_material", lambda *a, **k: pytest.fail("dev_exclusions read a held-out archive"))
    plain, counts = hp.dev_exclusions(w.src)
    assert plain == w.dev_ids and counts["dev_tasks_read"] == 3
    assert set(read) == {"dev-fault-1", "dev-raf-1", "dev-mined-1"}


def test_c1_exclusions_fail_closed(exclusion_world: SimpleNamespace) -> None:
    w = exclusion_world
    import dataclasses

    no_archive = dataclasses.replace(w.src, heldout_archives=())
    with pytest.raises(hp.ExclusionEvidenceMissing, match=r"^1 held-out or excluded task") as exc:
        hp.heldout_exclusion_hashes(no_archive, key=b"k")
    assert "vault-1" not in str(exc.value)
    with pytest.raises(hp.ExclusionEvidenceMissing, match="source repository"):
        hp.dev_exclusions(dataclasses.replace(w.src, repo=None))  # the mined task's fix commit is unreadable
    (w.roots / "dev-raf-1" / "workspace" / "mod/src/main/java/p/Calc.java").unlink()
    with pytest.raises(hp.ExclusionEvidenceMissing, match="missing"):
        hp.dev_exclusions(w.src)
    # Unexpected failures on held-out material surface as a generic error: no message, no chained traceback.
    (w.roots / "hold-raf-1" / "task_meta.json").write_text("{zebraQuux Secret.java")
    with pytest.raises(hp.ExclusionEvidenceMissing) as broken:
        hp.heldout_exclusion_hashes(w.src, key=b"k")
    assert str(broken.value) == "JSONDecodeError while reading held-out material"
    assert broken.value.__cause__ is None and broken.value.__suppress_context__


def test_c1_c3_exclusions_cli_prints_counts_only(exclusion_world: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    w = exclusion_world
    cfg = _config(w.tmp, manifests=[w.manifest], task_roots=[w.roots])
    out = w.tmp / "out" / "pool-exclusions.json"
    key_file = w.tmp / "keys" / "pool.key"
    argv = ["pool", "exclusions", "--out", str(out), "--repo", str(w.repo), "--supply-log", str(w.dev_log),
            "--heldout-supply-log", str(w.heldout_log), "--heldout-archive", str(w.archive), "--key-file", str(key_file),
            "--config", str(cfg), "--isolated-config"]
    assert _run_cli(argv) == 0
    printed = capsys.readouterr().out
    shown = json.loads(printed)
    assert shown["dev_methods"] == 4 and shown["heldout_hashes"] == 5
    assert not [t for t in (*SECRET_TOKENS, "clampIt", "minedMethod", "value1") if t in printed]
    assert oct(key_file.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(SystemExit, match="exists"):
        _run_cli(argv)


def test_c1_patch_mapping_finds_methods_changed_and_added() -> None:
    old = _clean_src(1, "Calc")
    new = old.replace("    z = z * 2;\n", "    z = z * 3;\n").replace(
        "}\n}\n", "}\n\n  public static int added(int q) {\n    return q;\n  }\n}\n")
    patch = _diff("mod/src/main/java/p/Calc.java", old, new)
    got = hp.patch_touched_methods(patch, pre=lambda rel: old, post=lambda rel: new)
    assert got == {"mod/src/main/java/p/Calc.java#other1", "mod/src/main/java/p/Calc.java#added"}
    # Content lines that look like headers inside a hunk are read as content.
    tricky = _diff("mod/src/main/java/p/Calc.java", old, old.replace("int z = x;", "-- a/b"))
    assert hp.patch_changes(tricky)[0].old_lines and len(hp.patch_changes(tricky)) == 1
    assert hp.normalize_method_id("f/A.java#m@12") == "f/A.java#m" and hp.normalize_method_id("f/A.java:m") == "f/A.java#m"


# ── C2: private pool locations ────────────────────────────────────────────────────────────────


def test_c2_private_dir_refuses_repository_git_trees_and_task_roots(tmp_path: Path) -> None:
    with pytest.raises(hp.PoolCustodyError, match="outside the repository"):
        hp.check_private_dir(REPO_ROOT / "work" / "pool-never-created")
    assert not (REPO_ROOT / "work" / "pool-never-created").exists()
    other = tmp_path / "other-repo"
    (other / ".git").mkdir(parents=True)
    with pytest.raises(hp.PoolCustodyError, match="git work tree"):
        hp.check_private_dir(other / "pool")
    root = tmp_path / "task-root"
    root.mkdir()
    with pytest.raises(hp.PoolCustodyError, match="task root"):
        hp.check_private_dir(root / "x" / "pool", task_roots=[root])
    link = tmp_path / "link-into-root"
    link.symlink_to(root)
    with pytest.raises(hp.PoolCustodyError, match="task root"):
        hp.check_private_dir(link / "pool", task_roots=[root])
    assert hp.check_private_dir(tmp_path / "private" / "pool", task_roots=[root]) == (tmp_path / "private" / "pool").resolve()
    with pytest.raises(hp.PoolCustodyError, match="key"):
        hp.load_pool_key(REPO_ROOT / "work" / "pool.key")


def test_c2_generate_cli_refuses_in_repo_dirs_and_live_without_cap(tmp_path: Path) -> None:
    cfg = _config(tmp_path, manifests=[_frozen_manifest(tmp_path / "m.json", [("t", "g", "DEV")])], task_roots=[tmp_path / "roots"])
    common = ["--exclusions", str(tmp_path / "x.json"), "--targets", "3", "--repo", str(tmp_path), "--repo-name", "demo",
              "--module", "mod", "--library-name", "Demo", "--config", str(cfg), "--isolated-config"]
    target = REPO_ROOT / "work" / "evoh-b" / "pool-never-created"
    with pytest.raises(SystemExit, match="outside the repository"):
        _run_cli(["pool", "generate", "--out-dir", str(target), *common])
    assert not target.exists()
    with pytest.raises(SystemExit, match="--cap-usd"):
        _run_cli(["pool", "generate", "--out-dir", str(tmp_path / "pool"), "--live", *common])
    with pytest.raises(SystemExit, match="--cap-usd"):
        _run_cli(["pool", "generate", "--out-dir", str(tmp_path / "pool"), "--live", "--cap-usd", "0", *common])


# ── Generation with exclusion (dry run and scripted; zero spend) ──────────────────────────────


FI_SRC = """package p;

public final class Calc {
  public static int alphaMethod(int v, int lo) {
    if (v < lo) {
      return lo;
    }
    return v;
  }

  public static int betaMethod(int[] values) {
    int total = 0;
    for (int i = 0; i < values.length; i++) {
      total += values[i];
    }
    return total;
  }

  public static int gammaMethod(int v) {
    int w = v;
    w = w * 2;
    w = w + 1;
    return w;
  }
}
"""


@pytest.fixture()
def fault_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "frepo"
    _write(repo, "mod/src/main/java/p/Calc.java", FI_SRC)
    _write(repo, "mod/src/test/java/p/CalcTest.java", "package p;\n\npublic class CalcTest {}\n")
    rebase_tree(repo)
    return repo


def test_exclusion_hook_filters_before_the_per_file_cap_and_keeps_the_default(fault_repo: Path) -> None:
    base = fi.select_target_methods(fault_repo, module="mod", limit=10, per_file=10)
    assert sorted(t.method for t in base) == ["alphaMethod", "betaMethod", "gammaMethod"]
    assert base == fi.select_target_methods(fault_repo, module="mod", limit=10, per_file=10, exclude=None)
    first = fi.select_target_methods(fault_repo, module="mod", limit=10, per_file=1)
    nxt = fi.select_target_methods(fault_repo, module="mod", limit=10, per_file=1, exclude=lambda t: t.method == first[0].method)
    assert len(nxt) == 1 and nxt[0].method != first[0].method  # the cap's slot goes to the next method


def test_run_fault_injection_applies_the_hook_to_given_targets_and_counts_it(fault_repo: Path, tmp_path: Path) -> None:
    targets = fi.select_target_methods(fault_repo, module="mod", limit=10, per_file=10)
    src = dict(repository="demo", module="mod", library_name="Demo", evaluate=False)
    plain = fi.ScriptedFaultGenerator(lambda t, u: "")
    res = fi.run_fault_injection(plain, fault_repo, out_root=tmp_path / "o1", supply_dir=tmp_path / "s1", targets=targets, **src)
    assert "excluded_targets" not in res and len(plain.calls) == 3  # no hook: the summary is unchanged
    hooked = fi.ScriptedFaultGenerator(lambda t, u: "")
    res = fi.run_fault_injection(hooked, fault_repo, out_root=tmp_path / "o2", supply_dir=tmp_path / "s2", targets=targets,
                                 exclude=lambda t: t.method == "betaMethod", **src)
    assert res["excluded_targets"] == 1 and res["targets"] == 2 and not any("betaMethod" in c for c in hooked.calls)
    selected = fi.ScriptedFaultGenerator(lambda t, u: "")
    res = fi.run_fault_injection(selected, fault_repo, out_root=tmp_path / "o3", supply_dir=tmp_path / "s3", limit=10, per_file=10,
                                 exclude=lambda t: t.method != "gammaMethod", **src)
    assert res["excluded_targets"] == 2 and [c.split("#")[1].split("@")[0] for c in selected.calls] == ["gammaMethod"]


def test_generate_dry_run_and_scripted_skip_every_excluded_target(fault_repo: Path, tmp_path: Path) -> None:
    key = b"pool-key"
    rel = "mod/src/main/java/p/Calc.java"
    ex = hp.TargetExclusion(frozenset({f"{rel}#alphaMethod"}), frozenset({hp.keyed(key, "method", f"{rel}#betaMethod")}), key)
    private = tmp_path / "private" / "pool"
    dry = fi.DryRunFaultGenerator(private / "supply" / "fault_prompts")
    common = dict(exclusion=ex, repo=fault_repo, repository="demo", module="mod", library_name="Demo", targets=10)
    res = hp.generate_pool(private, generator=dry, evaluate=False, **common)
    assert res["selected"] == 1 and res["excluded_methods"] == 2 and res["spent_usd"] == 0.0
    prompts = [json.loads(p.read_text()) for p in sorted((private / "supply" / "fault_prompts").glob("*.json"))]
    assert [p["target"]["method"] for p in prompts] == ["gammaMethod"]
    assert not [t for t in ("alphaMethod", "betaMethod", "gammaMethod", rel) if t in json.dumps(res)]
    assert oct(private.stat().st_mode & 0o777) == "0o700"
    scripted = fi.ScriptedFaultGenerator(lambda t, u: "")
    hp.generate_pool(tmp_path / "private" / "pool2", generator=scripted, evaluate=False, **common)
    assert [c.split("#")[1].split("@")[0] for c in scripted.calls] == ["gammaMethod"]
    with pytest.raises(hp.PoolCustodyError):
        hp.generate_pool(REPO_ROOT / "work" / "pool-never-created", generator=dry, evaluate=False, **common)


def _exclusions_file(path: Path, key: bytes, *, plain: tuple[str, ...] = (), hashed: tuple[str, ...] = ()) -> Path:
    from core.records import sha256_json

    doc = {"schema": hp.EXCLUSIONS_SCHEMA, "created": "2026-12-17", "method_id": hp.METHOD_ID_FORMAT, "manifests": [],
           "key_sha256": hp.key_digest(key), "hmac": hp.HMAC_RULE, "dev": {"methods": sorted(plain), "counts": {}},
           "heldout": {"hashes": sorted(hp.keyed(key, "method", m) for m in hashed), "counts": {}}}
    doc["exclusions_sha256"] = sha256_json(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    return path


def test_generate_caps_targets_at_the_eligible_count_and_reports_it(fault_repo: Path, tmp_path: Path,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    rel = "mod/src/main/java/p/Calc.java"
    key_file = tmp_path / "keys" / "pool.key"
    key = hp.load_pool_key(key_file)
    excl = _exclusions_file(tmp_path / "x.json", key, hashed=(f"{rel}#alphaMethod",))
    cfg = _config(tmp_path, manifests=[_frozen_manifest(tmp_path / "m.json", [("t", "g", "DEV")])], task_roots=[tmp_path / "roots"])
    argv = ["pool", "generate", "--out-dir", str(tmp_path / "private" / "pool"), "--exclusions", str(excl), "--targets", "150",
            "--min-lines", "4", "--repo", str(fault_repo), "--repo-name", "demo", "--module", "mod", "--library-name", "Demo",
            "--key-file", str(key_file), "--config", str(cfg), "--isolated-config"]
    assert _run_cli(argv) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["mode"] == "dry-run" and shown["targets_requested"] == 150
    assert shown["eligible_targets"] == shown["selected"] == 2 and shown["capped_at_eligible"] is True
    assert shown["excluded_methods"] == 1 and shown["already_attempted"] == 0 and shown["spent_usd"] == 0.0
    small = hp.generate_pool(tmp_path / "private" / "pool2", generator=fi.DryRunFaultGenerator(tmp_path / "p2"),
                             exclusion=hp.load_exclusions(excl, key=key), repo=fault_repo, repository="demo", module="mod",
                             library_name="Demo", targets=1, min_lines=4, evaluate=False)
    assert small["eligible_targets"] == 2 and small["selected"] == 1 and small["capped_at_eligible"] is False


def _reply_for(target: fi.TargetMethod) -> str:
    n = target.start_line + 1
    old = FI_SRC.splitlines()[n - 1]
    return f"DESCRIPTION: d\n```diff\n--- a/{target.file}\n+++ b/{target.file}\n@@ -{n},1 +{n},1 @@\n-{old}\n+{old} \n```\n"


class CappedGenerator:
    """Scripted replies at $0.09 each until `allow` calls, then the spend cap (as `GatewayFaultGenerator`)."""

    def __init__(self, allow: int) -> None:
        from core.config import ModelRef

        self.model = ModelRef.parse(fi.default_fault_model())
        self.allow, self.spent_usd, self.calls = allow, 0.0, []

    def generate(self, target: fi.TargetMethod, system: object, user: str) -> fi.FaultReply:
        from core.ledger import SpendCapReached

        if len(self.calls) >= self.allow:
            raise SpendCapReached(f"fault injection spend cap reached (spent ${self.spent_usd:.2f})")
        self.calls.append(target.method)
        self.spent_usd += 0.09
        return fi.FaultReply(text=_reply_for(target), model=self.model.canonical, cost_usd=0.09)


@pytest.fixture()
def fake_fault_evaluation(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`evaluate_fault` without Maven: each generated target becomes a synthetic validated bundle in the registry."""
    from core.tasks import PreparedJavaTask

    evaluated: list[str] = []
    number = {"alphaMethod": 1, "betaMethod": 2, "gammaMethod": 3}

    def evaluate(target: fi.TargetMethod, parsed: object, reply: object, *, out_root: Path, recorder: object, **kw: object) -> dict:
        evaluated.append(target.method)
        i = number[target.method]
        bundle = _fault_bundle(Path(out_root), f"demo-fault-g{i}", i, n=3)
        task = PreparedJavaTask.load(bundle)
        row = {"source": "fault_injection", "task_id": task.task_id, "target": target.target_id}
        recorder.validated(task, row)
        return {**row, "outcome": "validated"}

    monkeypatch.setattr(fi, "evaluate_fault", evaluate)
    monkeypatch.setattr(fi, "precompute_t0_baseline", lambda *a, **k: {"failing_tests": []})
    return evaluated


def test_generate_stops_at_the_spend_cap_with_a_partial_pool_that_resumes_and_seals(
        fault_repo: Path, tmp_path: Path, fake_fault_evaluation: list[str]) -> None:
    key = b"pool-key"
    private = tmp_path / "private" / "pool"
    common = dict(exclusion=hp.TargetExclusion(frozenset(), frozenset(), key), repo=fault_repo, repository="demo",
                  module="mod", library_name="Demo", targets=150, min_lines=4, toolchain=SimpleNamespace())
    first_gen = CappedGenerator(allow=2)
    first = hp.generate_pool(private, generator=first_gen, evaluate=True, **common)
    assert first["stopped"].startswith("fault injection spend cap") and first["generated"] == 2
    assert first["validated"] == 2 and first["pool_validated"] == 2 and first["pool_screen_eligible"] == 2
    assert first["eligible_targets"] == first["selected"] == 3 and round(first["spent_usd"], 2) == 0.18
    # The partial pool is complete as far as it goes: panels, composites and the seal work on it.
    hp.assign_panels(private, key=key, pilot_share=0.0)
    assert hp.compose_pool(private, validate=_valid_report, parallel=1)["counts"]["confirmatory"] == {"composite2": 1, "composite3": 0}
    # A resumed run (a new cap) generates only what the cap skipped; evaluated targets are never bought twice.
    gen = CappedGenerator(allow=5)
    second = hp.generate_pool(private, generator=gen, evaluate=True, **common)
    assert gen.calls == [m for m in ("alphaMethod", "betaMethod", "gammaMethod") if m not in first_gen.calls]
    assert second["already_attempted"] == 2 and second["generated"] == 1 and second["pool_validated"] == 3
    assert not second["stopped"]
    with pytest.raises(hp.PoolCustodyError, match="--force"):
        hp.assign_panels(private, key=key, pilot_share=0.0)  # panels are frozen once composites exist
    shutil.rmtree(private / "composites")
    hp.assign_panels(private, key=key, pilot_share=0.0, force=True)
    out = hp.compose_pool(private, validate=_valid_report, parallel=1)
    assert out["counts"]["confirmatory"] == {"composite2": 0, "composite3": 1}
    sealed = hp.seal_pool(private, manifest_out=tmp_path / "out" / "m.json", archive_out=tmp_path / "out" / "a.tar.zst")
    assert sealed["counts"]["confirmatory"] == {"single": 3, "composite2": 0, "composite3": 1}


def test_generate_replays_paid_replies_instead_of_buying_them_again(
        fault_repo: Path, tmp_path: Path, fake_fault_evaluation: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    key = b"pool-key"
    private = tmp_path / "private" / "pool"
    common = dict(exclusion=hp.TargetExclusion(frozenset(), frozenset(), key), repo=fault_repo, repository="demo",
                  module="mod", library_name="Demo", targets=150, min_lines=4, toolchain=SimpleNamespace())
    good = fi.evaluate_fault

    def crash(*a: object, **k: object) -> dict:
        raise RuntimeError("evaluation host died")

    monkeypatch.setattr(fi, "evaluate_fault", crash)
    with pytest.raises(RuntimeError, match="host died"):
        hp.generate_pool(private, generator=CappedGenerator(allow=2), evaluate=True, **common)
    paid = [json.loads(line)["target"] for line in (private / "supply" / "fault_replies.jsonl").read_text().splitlines()]
    assert len(paid) == 2  # paid replies were kept before the crash
    monkeypatch.setattr(fi, "evaluate_fault", good)
    gen = CappedGenerator(allow=1)
    res = hp.generate_pool(private, generator=gen, evaluate=True, **common)
    assert len(gen.calls) == 1 and res["replayed"] == 2 and res["generated"] == 3 and res["pool_validated"] == 3
    assert round(res["spent_usd"], 2) == 0.09  # only the reply that was never paid for


def test_live_generator_enforces_its_spend_cap_with_a_fake_gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import gateway
    from core.config import load_config
    from core.ledger import SpendCapReached

    class FakeClient:
        def generate_exact(self, **kw):  # noqa: ANN003
            return SimpleNamespace(text="reply", model=kw["model"].canonical, cost=0.3, replayed=False, latency_s=0.0)

    class FakeService:
        def __init__(self, **kw):  # noqa: ANN003
            self.kw = kw

        def __enter__(self) -> FakeClient:
            return FakeClient()

        def __exit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(gateway, "OpenCodeGatewayService", FakeService)
    target = fi.TargetMethod("f.java", "p.F", "m", "m()", 1, 9)
    with pytest.raises(ValueError, match="spend cap"):
        with hp.live_fault_generator(load_config(), model=fi.default_fault_model(), cap_usd=0):
            pass
    with hp.live_fault_generator(load_config(), model=fi.default_fault_model(), cap_usd=0.5, slots=1) as gen:
        assert gen.generate(target, ["s"], "u").cost_usd == 0.3
        with pytest.raises(SpendCapReached):
            gen.generate(target, ["s"], "u")  # 0.30 spent + 0.25 assumed > 0.50


# ── C4: panels ────────────────────────────────────────────────────────────────────────────────


def _fake_singles(n: int, *, shared: int = 0) -> list[dict]:
    out = [{"task_id": f"demo-fault-{i:03d}", "main_files": [f"m/src/main/java/p/F{i % 7}.java"],
            "group_key": f"m/src/main/java/p/F{i % 7}.java#meth{i}"} for i in range(n)]
    for i in range(shared):  # pairs of tasks on one method form one group
        out[i * 2 + 1]["group_key"] = out[i * 2]["group_key"]
    return out


def test_c4_panels_are_deterministic_keyed_and_outcome_free() -> None:
    key = b"pool-key"
    singles = _fake_singles(48, shared=3)
    a = hp.panel_assignment(singles, key=key, seed="s1")
    shuffled = singles[:]
    random.Random(7).shuffle(shuffled)
    assert hp.panel_assignment(shuffled, key=key, seed="s1") == a
    assert a["counts"]["pilot"]["tasks"] in (12, 13) and a["counts"]["pilot"]["tasks"] + a["counts"]["confirmatory"]["tasks"] == 48
    assert hp.panel_assignment(singles, key=key, seed="s2")["tasks"] != a["tasks"]
    for i in range(3):  # one method's tasks share a group and a panel
        t0, t1 = a["tasks"][f"demo-fault-{2 * i:03d}"], a["tasks"][f"demo-fault-{2 * i + 1:03d}"]
        assert t0 == t1
    assert not any("meth" in g or ".java" in g for g in a["groups"])
    # Any other field (an outcome, say) cannot move a task: only ids and group keys are read.
    noisy = [{**s, "outcome": random.Random(i).random(), "main_files": ["other.java"]} for i, s in enumerate(singles)]
    assert hp.panel_assignment(noisy, key=key, seed="s1") == a
    assert hp.panel_assignment(singles, key=key, seed="s1", pilot_share=0.0)["counts"]["pilot"]["tasks"] == 0


# ── C5: 2- and 3-fault composition and validation (Maven simulated) ──────────────────────────


def _routing(path: Path, ids: list[str], split: str = "PROSPECTIVE") -> Path:
    return _frozen_manifest(path, [(t, f"grp-{k}", split) for k, t in enumerate(ids)])


class FakeMaven:
    """Hidden runs decided by which faults the state carries; `breaks` adds cross-fault failures."""

    def __init__(self, n: int = 3, breaks: dict[int, set[int]] | None = None) -> None:
        self.n, self.breaks = n, breaks or {}
        self.runs = 0

    def hidden(self, task: object, ws: Path, *, timeout_s: float, toolchain: object = None) -> dict:
        self.runs += 1
        failing: set[str] = set()
        for i in range(1, self.n + 1):
            main = ws / MAIN.format(i)
            if main.is_file() and f"y = y - {i};" in main.read_text():
                failing |= {f"p.A{k}Test#testValue{k}" for k in {i, *self.breaks.get(i, ())}}
        return {"status": "failed" if failing else "passed", "failing": sorted(failing), "summary": f"failed={len(failing)}"}

    def full(self, ws: Path, goals: list[str], **kw: object) -> SimpleNamespace:
        return SimpleNamespace(exit_code=0, timed_out=False, report=SimpleNamespace(failing=frozenset(), tests_run=12))


@pytest.fixture()
def fake_maven(monkeypatch: pytest.MonkeyPatch) -> FakeMaven:
    from core import task_spec

    fm = FakeMaven()
    monkeypatch.setattr(ct, "_hidden_run", fm.hidden)
    monkeypatch.setattr(task_spec, "run_sandboxed_maven", fm.full)
    return fm


def test_c5_three_fault_composite_layout_split_and_constituent_map(tmp_path: Path) -> None:
    singles = _singles(tmp_path / "singles")
    ids = [b.name for b in singles]
    routing = _routing(tmp_path / "routing.json", ids)
    with pytest.raises(SplitRoutingError, match="only DEV compositions"):
        compose_fault_bundles(singles, tmp_path / "out", manifest_path=routing)
    bundle = compose_fault_bundles(singles, tmp_path / "out", manifest_path=routing, heldout_material=True)
    comp = json.loads((bundle / "hidden" / "composition.json").read_text())
    assert comp["split"] == "PROSPECTIVE" and comp["learning_eligible"] is False and comp["cg_role"] == UNSEEN_COMBINATION
    assert comp["constituents"] == ids and comp["constituent_groups"] == ["grp-0", "grp-1", "grp-2"]
    assert comp["constituent_hidden_tests"] == {t: [f"p.A{i}Test#testValue{i}"] for i, t in enumerate(ids, 1)}
    assert comp["constituent_test_classes"] == {t: [f"p.A{i}Test"] for i, t in enumerate(ids, 1)}
    brief = (bundle / "brief_hard.md").read_text()
    assert "Three independent defects" in brief and "## Issue 3" in brief and "Resolve all three" in brief
    ws = bundle / "workspace"
    for i in (1, 2, 3):  # every fault, no hidden test
        assert f"y = y - {i};" in (ws / MAIN.format(i)).read_text()
        assert f"testValue{i}" not in (ws / TEST.format(i)).read_text()
    meta = json.loads((bundle / "task_meta.json").read_text())
    assert meta["validation_summary"]["hidden_failing_tests"] == sorted(t for v in comp["constituent_hidden_tests"].values() for t in v)
    assert bundle.name == "demo-" + ct.composed_identity(*ids)[0]
    # DEV material: an explicit learning_eligible=False keeps it out of learning; it can never raise eligibility.
    dev_routing = _routing(tmp_path / "dev-routing.json", ids, "DEV")
    dev = compose_fault_bundles(singles[:2], tmp_path / "dev", manifest_path=dev_routing, learning_eligible=False)
    assert json.loads((dev / "hidden" / "composition.json").read_text())["learning_eligible"] is False
    held = compose_fault_bundles(singles[:2], tmp_path / "held", manifest_path=routing, heldout_material=True, learning_eligible=True)
    assert json.loads((held / "hidden" / "composition.json").read_text())["learning_eligible"] is False


def test_c5_composer_refuses_shared_groups_files_bases_and_four_constituents(tmp_path: Path) -> None:
    singles = _singles(tmp_path / "singles", n=3)
    ids = [b.name for b in singles]
    same_group = _frozen_manifest(tmp_path / "sg.json", [(t, "grp-same", "PROSPECTIVE") for t in ids])
    with pytest.raises(ValueError, match="share the group"):
        compose_fault_bundles(singles[:2], tmp_path / "o1", manifest_path=same_group, heldout_material=True)
    other_base = _fault_bundle(tmp_path / "other", "demo-fault-ob", 2, parent_sha="base1")
    routing = _routing(tmp_path / "r.json", [ids[0], "demo-fault-ob"])
    with pytest.raises(ValueError, match="different base commits"):
        compose_fault_bundles([singles[0], other_base], tmp_path / "o2", manifest_path=routing, heldout_material=True)
    with pytest.raises(ValueError, match="2..3 constituents"):
        compose_fault_bundles([*singles, singles[0]], tmp_path / "o3", manifest_path=None, heldout_material=True)


def test_c5_three_fault_validation_checks_every_partial_repair(tmp_path: Path, fake_maven: FakeMaven) -> None:
    singles = _singles(tmp_path / "singles")
    ids = [b.name for b in singles]
    routing = _routing(tmp_path / "routing.json", ids)
    bundle = compose_fault_bundles(singles, tmp_path / "out", manifest_path=routing, heldout_material=True)
    rep = validate_composed_bundle(bundle)
    assert rep.valid, rep.reasons
    assert rep.constituents == tuple(ids) and len(rep.partial_repairs) == 6 and all(rep.partial_repairs.values())
    assert fake_maven.runs == 8  # start + 6 partial repairs + complete repair
    assert set(rep.evidence["partials"]) == {ids[0], ids[1], ids[2], f"{ids[0]}+{ids[1]}", f"{ids[0]}+{ids[2]}", f"{ids[1]}+{ids[2]}"}
    assert rep.evidence["partials"][f"{ids[0]}+{ids[1]}"]["failing"] == ["p.A3Test#testValue3"]

    # Interacting faults: fault 2 also breaks constituent 3's test, so fixing 3 alone does not repair it.
    fake_maven.breaks = {2: {3}}
    bad = validate_composed_bundle(bundle)
    assert not bad.valid and bad.combined_faulty_fails and bad.complete_repair_passes
    assert bad.partial_repairs[ids[2]] is False and bad.partial_repairs[f"{ids[1]}+{ids[2]}"] is True
    assert bad.partial_repairs[f"{ids[0]}+{ids[2]}"] is False and not bad.partial_a_fails

    # A constituent whose fix repairs nothing breaks every repair that includes it, and the complete repair.
    fake_maven.breaks = {}
    (bundle / "hidden" / "constituents" / ids[0] / "reference_fix.patch").write_text("")
    noop = validate_composed_bundle(bundle)
    assert not noop.valid and not noop.complete_repair_passes
    assert [k for k, ok in noop.partial_repairs.items() if not ok] == [ids[0], f"{ids[0]}+{ids[1]}", f"{ids[0]}+{ids[2]}"]


def test_c5_two_fault_validation_keeps_the_legacy_report_fields(tmp_path: Path, fake_maven: FakeMaven) -> None:
    singles = _singles(tmp_path / "singles", n=2)
    routing = _routing(tmp_path / "routing.json", [b.name for b in singles], "DEV")
    bundle = compose_fault_bundles(singles, tmp_path / "out", manifest_path=routing)
    rep = validate_composed_bundle(bundle)
    assert rep.valid and rep.partial_a_fails and rep.partial_b_fails and len(rep.partial_repairs) == 2
    assert rep.evidence["partial_a"]["failing"] == ["p.A2Test#testValue2"] and fake_maven.runs == 4
    assert "Two independent defects" in (bundle / "brief_hard.md").read_text()


def test_c5_class_level_removal_of_a_constituent_carries_into_the_start(tmp_path: Path) -> None:
    singles = _singles(tmp_path / "singles", n=2)
    second = singles[1]
    (second / "workspace" / TEST.format(2)).unlink()  # that constituent removed its whole test class
    routing = _routing(tmp_path / "routing.json", [b.name for b in singles], "DEV")
    bundle = compose_fault_bundles(singles, tmp_path / "out", manifest_path=routing)
    assert not (bundle / "workspace" / TEST.format(2)).exists() and (bundle / "workspace" / TEST.format(1)).is_file()


def test_c5_a_raw_fault_patch_is_transplanted_from_the_constituent_start_state(tmp_path: Path) -> None:
    singles = _singles(tmp_path / "singles", n=2)
    (singles[1] / "hidden" / "fault.patch").write_text("--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n-nothing\n+like this\n")
    routing = _routing(tmp_path / "routing.json", [b.name for b in singles], "DEV")
    bundle = compose_fault_bundles(singles, tmp_path / "out", manifest_path=routing)
    assert (bundle / "workspace" / MAIN.format(2)).read_text() == _faulty_src(2)
    # A constituent whose fix does not lead back to the shared base state is refused.
    _write(singles[1] / "workspace", MAIN.format(2), _faulty_src(2).replace("z * 2", "z * 4"))
    _write(singles[1] / "hidden", "reference_fix.patch", _diff(MAIN.format(2), _faulty_src(2).replace("z * 2", "z * 4"),
                                                               _clean_src(2).replace("z * 2", "z * 4")))
    with pytest.raises(ValueError, match="does not fit the base start state"):
        compose_fault_bundles(singles, tmp_path / "out2", manifest_path=routing)


DEV_TASKS = REPO_ROOT / "work" / "evoh-p-track" / "tasks"
DEV_TRIPLE = ("gson-fault-10475e739b", "gson-fault-7b69895e5a", "gson-fault-b85756dcf0")  # DEV primitives only
RECORDED_COMPOSED = REPO_ROOT / "work" / "evoh-b" / "tasks" / "composed"


def _tree_bytes(root: Path, skip: set[str]) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts and p.relative_to(root).as_posix() not in skip}


def test_c5_composer_v2_rebuilds_the_recorded_composites_byte_for_byte(tmp_path: Path) -> None:
    from core.compositional_tasks import compose_fault_tasks, load_pairs

    pairs = load_pairs(REPO_ROOT / "work" / "evoh-b" / "assignment" / "composed-pairs.json")
    if not all((DEV_TASKS / t / "task_meta.json").is_file() for p in pairs for t in p) or not RECORDED_COMPOSED.is_dir():
        pytest.skip("DEV task bundles or recorded composites not extracted")
    meta_files = {"hidden/composition.json", "task_meta.json", "validation.json"}
    new_keys = {"constituent_hidden_tests", "constituent_test_classes", "constituent_test_files", "composer_version",
                "constituent_targets"}
    for a, b in pairs:
        bundle = compose_fault_tasks(DEV_TASKS / a, DEV_TASKS / b, tmp_path)
        recorded = RECORDED_COMPOSED / bundle.name
        assert _tree_bytes(bundle, meta_files) == _tree_bytes(recorded, meta_files), bundle.name
        new = json.loads((bundle / "hidden" / "composition.json").read_text())
        old = json.loads((recorded / "hidden" / "composition.json").read_text())
        assert {k: v for k, v in new.items() if k not in new_keys} == {k: v for k, v in old.items() if k not in new_keys}
        assert new["constituent_hidden_tests"] == old["hidden_failing_tests"]
        # Each constituent's recorded target with its lines (the method-length stratum of composites).
        assert new["constituent_targets"] == {t: json.loads((DEV_TASKS / t / "task_meta.json").read_text())
                                              ["validation_summary"]["target"] for t in new["constituents"]}
        assert all(hp.target_lines(t) for t in new["constituent_targets"].values())


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: real Maven in bwrap (~4 min)")
def test_c5_real_maven_three_fault_dev_composite_validates_every_partial_repair(tmp_path: Path) -> None:
    """A 3-fault composite of DEV primitives, validated with real offline Maven: each of the six partial repairs
    fails exactly the unfixed constituents' hidden tests."""
    if not all((DEV_TASKS / t / "task_meta.json").is_file() for t in DEV_TRIPLE):
        pytest.skip("DEV task bundles not extracted (tasks-dev.tar.zst)")
    bundle = compose_fault_bundles([DEV_TASKS / t for t in DEV_TRIPLE], tmp_path, learning_eligible=False)
    comp = json.loads((bundle / "hidden" / "composition.json").read_text())
    assert comp["split"] == "DEV" and comp["learning_eligible"] is False and len(comp["constituents"]) == 3
    rep = validate_composed_bundle(bundle)
    assert rep.valid, rep.reasons
    tests = constituent_hidden_tests(comp)
    assert set(rep.evidence["start"]["failing"]) == {t for ts in tests.values() for t in ts}
    assert len(rep.partial_repairs) == 6 and all(rep.partial_repairs.values())
    for key, run in rep.evidence["partials"].items():
        fixed = set(key.split("+"))
        assert set(run["failing"]) == {t for c, ts in tests.items() if c not in fixed for t in ts}, key
    assert rep.evidence["complete"]["status"] == "passed" and rep.evidence["preservation"]["unexpected"] == []
    assert rep.evidence["preservation"]["tests_run"] > 1000


# ── Keyed greedy selection ────────────────────────────────────────────────────────────────────


def test_select_disjoint_equals_sequential_greedy_for_any_batch_size() -> None:
    rng = random.Random(11)
    ids = [f"t{i:02d}" for i in range(12)]
    for trial in range(30):
        cands = [hp.Candidate("composite2", "p", tuple(sorted(rng.sample(ids, 2))), f"{k:04d}") for k in range(25)]
        validity = {c.key: rng.random() < 0.6 for c in cands}
        evaluate = lambda c: hp.Outcome(validity[c.key], c.key)  # noqa: E731
        want = rng.randint(1, 6)
        expected, taken = [], set()
        for c in cands:
            if len(expected) >= want:
                break
            if taken.isdisjoint(c.ids) and validity[c.key]:
                expected.append(c.key)
                taken |= set(c.ids)
        for parallel in (1, 2, 4):
            got, _ = hp.select_disjoint(cands, want, evaluate, parallel=parallel)
            assert [c.key for c, _ in got] == expected, (trial, parallel)
            used = [t for c, _ in got for t in c.ids]
            assert len(used) == len(set(used))


def _brute_max_matching(vertices: list[str], edges: list[tuple[str, str]]) -> int:
    """Maximum matching size by exhaustive search over vertex subsets (the first undecided vertex: unmatched, or matched
    to a free neighbour), memoized."""
    from functools import lru_cache

    adj = {v: {b for a, b in edges if a == v} | {a for a, b in edges if b == v} for v in vertices}

    @lru_cache(maxsize=None)
    def rec(rest: tuple[str, ...]) -> int:
        if not rest:
            return 0
        v, tail = rest[0], rest[1:]
        best = rec(tail)
        for u in adj[v]:
            if u in tail:
                best = max(best, 1 + rec(tuple(t for t in tail if t != u)))
        return best

    return rec(tuple(vertices))


def _random_graph(rng: random.Random, n: int, p: float) -> tuple[list[str], list[tuple[str, str]]]:
    vs = [f"v{i:02d}" for i in range(n)]
    es = [(a, b) for i, a in enumerate(vs) for b in vs[i + 1:] if rng.random() < p]
    rng.shuffle(es)
    return vs, es


def test_max_matching_is_maximum_valid_and_deterministic() -> None:
    rng = random.Random(5)
    augmented = 0
    for trial in range(400):
        vs, es = _random_graph(rng, rng.randint(1, 16), rng.choice((0.1, 0.2, 0.3, 0.5, 0.8)))
        m = hp.max_matching(vs, es)
        flat = [v for e in m for v in e]
        assert len(flat) == len(set(flat)), trial  # a matching
        assert all(e in es or e[::-1] in es for e in m), trial  # of graph edges
        assert len(m) == _brute_max_matching(vs, es), (trial, vs, es)  # of maximum size
        assert hp.max_matching(vs, es) == m  # deterministic
        greedy: set[str] = set()
        for a, b in es:
            if a not in greedy and b not in greedy:
                greedy |= {a, b}
        augmented += len(greedy) // 2 < len(m)
    assert augmented >= 20  # the greedy start is often not maximum: augmenting paths (and blossoms) are exercised
    # The 5-cycle a-b-c-d-e with pendants f (on a) and g (on c): greedy takes a-b and c-d, leaving e, f and g free; the
    # augmenting path from f runs along the odd cycle (f-a-b-c-d-e).
    five = [("a", "b"), ("c", "d"), ("b", "c"), ("d", "e"), ("e", "a"), ("f", "a"), ("g", "c")]
    assert len(hp.max_matching(list("fgabcde"), five)) == 3 == _brute_max_matching(list("fgabcde"), five)
    # A graph whose only augmenting path needs a contracted blossom (a search without contraction stops at 2 pairs).
    blossom = [("1", "2"), ("2", "4"), ("3", "4"), ("0", "1"), ("1", "5"), ("3", "5"), ("0", "3")]
    assert len(hp.max_matching(list("012345"), blossom)) == 3 == _brute_max_matching(list("012345"), blossom)


def test_max_valid_matching_is_a_maximum_valid_matching_for_any_parallelism() -> None:
    rng = random.Random(9)
    for trial in range(120):
        vs, es = _random_graph(rng, rng.randint(2, 10), rng.choice((0.3, 0.5, 0.9)))
        cands = [hp.Candidate("composite2", "p", tuple(sorted(e)), f"{k:04d}") for k, e in enumerate(es)]
        validity = {c.key: rng.random() < 0.65 for c in cands}
        results = []
        for parallel in (1, 3):
            asked: list[str] = []

            def evaluate(c: hp.Candidate) -> hp.Outcome:
                asked.append(c.key)
                return hp.Outcome(validity[c.key], c.key)

            got, outcomes = hp.max_valid_matching(vs, cands, evaluate, parallel=parallel)
            keys = [c.key for c, _ in got]
            flat = [t for c, _ in got for t in c.ids]
            assert len(flat) == len(set(flat)) and all(validity[k] for k in keys), trial
            valid_edges = [c.ids for c in cands if validity[c.key]]
            assert len(got) == _brute_max_matching(vs, valid_edges), trial
            assert len(asked) == len(set(asked)) and set(asked) <= set(outcomes)  # each candidate validated once
            results.append(keys)
        assert results[0] == results[1], trial  # parallelism never changes the selection


# ── Composite plan: disjoint pairs and triples, declared triple share ─────────────────────────


def test_composite_plan_declares_one_triple_per_three_pairs_and_maximizes_composites() -> None:
    plan = {n: hp.composite_plan(n) for n in range(0, 61)}
    assert plan[0] == plan[1] == (0, 0) and plan[2] == (1, 0) and plan[3] == (0, 1) and plan[4] == (0, 1)
    assert plan[9] == (3, 1) and plan[10] == (3, 1) and plan[30] == (10, 3) and plan[45] == (15, 5)
    for n, (pairs, triples) in plan.items():
        assert 2 * pairs + 3 * triples <= n and n - 2 * pairs - 3 * triples <= 1  # disjoint, at most one left over
        if n >= 3:
            assert triples == max(1, int(n / 9 + 0.5))  # one triple per 9 primitives (3 pairs + 1 triple), at least one
    assert hp.composite_plan(18, pairs_per_triple=2) == (4, 3)


def test_plan_pool_counts_for_40_50_60_singles(capsys: pytest.CaptureFixture[str]) -> None:
    expected = {
        40: {"pilot": (10, 3, 1), "confirmatory": (30, 10, 3), "total": (40, 13, 4)},
        50: {"pilot": (13, 5, 1), "confirmatory": (37, 12, 4), "total": (50, 17, 5)},
        60: {"pilot": (15, 4, 2), "confirmatory": (45, 15, 5), "total": (60, 19, 7)},
    }
    for n, want in expected.items():
        plan = hp.plan_pool(n)
        for part, (singles, pairs, triples) in want.items():
            assert (plan[part]["singles"], plan[part]["pairs"], plan[part]["triples"]) == (singles, pairs, triples), (n, part)
        assert plan["total"]["tasks"] == n + plan["total"]["pairs"] + plan["total"]["triples"]
    assert _run_cli(["pool", "plan", "--singles", "50"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["confirmatory"]["pairs"] == 12 and shown["pilot"]["triples"] == 1
    with pytest.raises(SystemExit, match="exactly one"):
        _run_cli(["pool", "plan"])


def test_plan_from_an_assigned_pool_counts_composable_primitives_without_validating(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=9)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    (private / "singles" / "demo-fault-p9" / "brief_hard.md").write_text(  # this primitive's brief names a hidden test
        "# Task\n\n## Observed Failing Behavior\n```\n" + _symptom(9) + " in testValue9\n```\n")
    plan = hp.plan_from_pool(private)
    conf = plan["confirmatory"]
    assert conf["singles"] == 9 and conf["composable"] == 8 and conf["planned"] == {"composite2": 2, "composite3": 1}
    assert conf["if_all_valid"] == {"composite2": 2, "composite3": 1} and conf["uncomposed_if_all_valid"] == 2
    assert plan["pilot"]["singles"] == 0 and not (private / "composites").exists()  # nothing was built


# ── C3/C5: compose, seal, archive ─────────────────────────────────────────────────────────────


def _pool(tmp_path: Path, n: int = 3) -> tuple[Path, bytes]:
    private = tmp_path / "private" / "pool"
    singles_root = private / "singles"
    bundles = _singles(singles_root, n=n, prefix="demo-fault-p")
    (singles_root / "registry.jsonl").write_text("".join(json.dumps(json.loads((b / "task_meta.json").read_text())) + "\n" for b in bundles))
    (singles_root / "screen.jsonl").write_text("".join(json.dumps({"task_id": b.name, "eligible": True}) + "\n" for b in bundles))
    for k, spent in enumerate((1.25, 0.5)):  # two generation runs' summaries (private logs)
        _write(private / "logs", f"generate-2026121{k}T000000Z.json", json.dumps({
            "generator_model": "prov/gen-model#max", "executor_family": "exec", "head_sha": "base0", "targets": 4,
            "validated": 2, "spent_usd": spent, "evaluated": True}))
    return private, b"pool-key"


def _valid_report(bundle: Path) -> CompositionValidationReport:
    comp = json.loads((bundle / "hidden" / "composition.json").read_text())
    return CompositionValidationReport(bundle.name, True, True, True, True, True, True, True,
                                       constituents=tuple(comp["constituents"]), partial_repairs={"x": True})


def _report_unless(invalid: set[frozenset[str]]) -> Callable[[Path], CompositionValidationReport]:
    """A validator (Maven simulated) that rejects composites whose constituent set contains one of `invalid`."""

    def validate(bundle: Path) -> CompositionValidationReport:
        comp = json.loads((bundle / "hidden" / "composition.json").read_text())
        ok = not any(bad <= set(comp["constituents"]) for bad in invalid)
        return CompositionValidationReport(bundle.name, ok, True, ok, ok, True, True, True,
                                           constituents=tuple(comp["constituents"]), partial_repairs={"x": ok})

    return validate


def _assert_disjoint(composites: list[dict]) -> None:
    used = [t for c in composites for t in c["constituents"]]
    assert len(used) == len(set(used)), "a primitive is in more than one composite"


def test_c5_compose_puts_each_primitive_in_at_most_one_composite_with_the_declared_triple_share(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=9)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    calls: list[str] = []

    def validate(bundle: Path) -> CompositionValidationReport:
        calls.append(bundle.name)
        return _valid_report(bundle)

    out = hp.compose_pool(private, validate=validate, parallel=1)
    index = json.loads((private / "composites" / "index.json").read_text())
    _assert_disjoint(index["composites"])
    assert not any("shares_primitives_with" in c for c in index["composites"])
    assert out["counts"]["confirmatory"] == {"composite2": 3, "composite3": 1}
    stats = index["panels"]["confirmatory"]
    assert stats["primitives"] == stats["composable"] == 9 and stats["uncomposed"] == 0
    assert stats["planned"] == stats["built"] == {"composite2": 3, "composite3": 1}
    assert index["rule"]["pairs_per_triple"] == 3 and len(calls) == 4  # every validated candidate was accepted
    again = hp.compose_pool(private, validate=validate, parallel=1)
    assert again["composites"] == out["composites"] and len(calls) == 4  # deterministic, logged outcomes reused
    wide = hp.compose_pool(private, validate=validate, parallel=3)
    assert wide["composites"] == out["composites"]  # batched (speculative) validation selects the same composites
    assert len(calls) == len(set(calls))  # and never validates a candidate twice


def test_c5_compose_maximizes_disjoint_composites_around_invalid_candidates(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=9)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    ids = sorted(json.loads((private / "panels.json").read_text())["tasks"])
    # Every candidate with the first primitive fails, and so do two pairs among the others.
    bad = {frozenset({ids[0]}), frozenset({ids[1], ids[2]}), frozenset({ids[3], ids[4]})}
    hp.compose_pool(private, validate=_report_unless(bad), parallel=2)
    index = json.loads((private / "composites" / "index.json").read_text())
    comps = index["composites"]
    _assert_disjoint(comps)
    assert not any(any(b <= set(c["constituents"]) for b in bad) for c in comps)
    triples = [c for c in comps if c["kind"] == "composite3"]
    pairs = [c for c in comps if c["kind"] == "composite2"]
    assert len(triples) == 1
    rest = [t for t in ids if t not in triples[0]["constituents"]]
    valid_edges = [(a, b) for i, a in enumerate(rest) for b in rest[i + 1:] if not any(x <= {a, b} for x in bad)]
    assert len(pairs) == _brute_max_matching(rest, valid_edges)  # as many pairs as the valid candidates allow
    assert index["panels"]["confirmatory"]["built"] == {"composite2": len(pairs), "composite3": 1}


def test_c3_c5_seal_a_pool_without_contents(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=9)
    res = hp.assign_panels(private, key=key, pilot_share=0.0)
    assert res["counts"] == {"pilot": {"groups": 0, "tasks": 0}, "confirmatory": {"groups": 9, "tasks": 9}}
    hp.compose_pool(private, validate=_valid_report, parallel=1)
    assert not (private / "composites" / ".staging").exists()

    manifest, archive = tmp_path / "out" / "pool-manifest.json", tmp_path / "out" / "pool.tar.zst"
    sealed = hp.seal_pool(private, manifest_out=manifest, archive_out=archive, created="2026-12-17")
    doc = json.loads(manifest.read_text())
    assert doc["schema"] == "evoh.pool_manifest/v1" and doc["counts"]["confirmatory"] == {"single": 9, "composite2": 3, "composite3": 1}
    assert doc["generation"]["runs"] == 2 and doc["generation"]["spent_usd"] == 1.75 and doc["generation"]["validated"] == 4
    assert doc["compose_rule"]["pairs_per_triple"] == 3 and "disjoint" in doc["compose_rule"]["rule"]
    assert {r["kind"] for r in doc["rows"]} == {"single", "composite2", "composite3"}
    _assert_disjoint([r for r in doc["rows"] if r["kind"] != "single"])
    singles = {r["task_id"] for r in doc["rows"] if r["kind"] == "single"}
    for row in doc["rows"]:
        assert row["split"] == "PROSPECTIVE" and row["learning_eligible"] is False and row["panel"] == "confirmatory"
        assert row["cg_role"] == ("known_primitive" if row["kind"] == "single" else "unseen_combination")
        assert row["content_digest"].startswith("sha256:") and row["bundle_relpath"].endswith(row["task_id"])
        assert "shares_primitives_with" not in row and set(row["constituents"]) <= singles  # constituents stay single tasks
    # No contents: no brief, symptom, diff, test, method, class or file name in the manifest or the README.
    text = manifest.read_text() + (tmp_path / "out" / "pool-README.md").read_text()
    leaks = ["Observed Failing", "AssertionError", "expected value", "testValue", "value1", "A1Test", "A1.java",
             "src/main", "y = y", "@@", "Environment"]
    assert not [t for t in leaks if t in text]
    # Archive: digest recorded and reproducible; contents survive a round trip; sealed files are never overwritten.
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == doc["archive"]["sha256"] == sealed["archive_sha256"]
    assert (tmp_path / "out" / "pool.tar.zst.sha256").read_text().split()[0] == doc["archive"]["sha256"]
    again = hp.seal_pool(private, manifest_out=tmp_path / "out2" / "m.json", archive_out=tmp_path / "out2" / "a.tar.zst", created="2026-12-17")
    assert again["archive_sha256"] == doc["archive"]["sha256"]
    check = hp.verify_pool_archive(manifest, archive, extract_to=tmp_path / "eval")
    assert check == {"manifest_ok": True, "archive_ok": True, "digests_ok": True, "digest_mismatches": 0}
    assert not list((tmp_path / "eval").rglob(".git"))
    with pytest.raises(hp.PoolCustodyError, match="never overwritten"):
        hp.seal_pool(private, manifest_out=manifest, archive_out=tmp_path / "out" / "other.tar.zst")
    archive.write_bytes(archive.read_bytes() + b"\0")
    assert hp.verify_pool_archive(manifest, archive)["archive_ok"] is False


def test_c5_seal_refuses_a_primitive_in_two_composites(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=3)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    hp.compose_pool(private, validate=_valid_report, parallel=1)
    index_path = private / "composites" / "index.json"
    index = json.loads(index_path.read_text())
    (triple,) = index["composites"]
    # An extra, validated pair of two primitives the triple already uses (what the old rule allowed).
    routing = private / "routing-manifest.json"
    pair = compose_fault_bundles([private / "singles" / t for t in triple["constituents"][:2]], private / "composites",
                                 manifest_path=routing, heldout_material=True, learning_eligible=False)
    ct.record_validation(pair, _valid_report(pair))
    comp = json.loads((pair / "hidden" / "composition.json").read_text())
    index["composites"].append({"task_id": pair.name, "kind": "composite2", "panel": "confirmatory",
                                "constituents": comp["constituents"], "group_id": comp["group_id"],
                                "ancestry_group_ids": comp["constituent_groups"], "checks": {}})
    index_path.write_text(json.dumps(index))
    with pytest.raises(hp.PoolCustodyError, match="more than one composite"):
        hp.seal_pool(private, manifest_out=tmp_path / "m.json", archive_out=tmp_path / "a.tar.zst")
    assert not (tmp_path / "a.tar.zst").exists() and not (tmp_path / "m.json").exists()


def _fake_toolchain(root: Path) -> dict[str, Path]:
    """A JDK, Maven home and answer-free repository that exist (nothing runs them: the sandbox is a spy)."""
    (root / "jdk" / "bin").mkdir(parents=True)
    (root / "jdk" / "bin" / "javac").write_text("")
    (root / "maven" / "bin").mkdir(parents=True)
    (root / "maven" / "bin" / "mvn").write_text("")
    (root / "m2").mkdir()
    return {"java_home": root / "jdk", "mvn": root / "maven" / "bin" / "mvn", "m2_repo": root / "m2"}


def _toolchain_config(path: Path, tc: dict[str, Path], *, manifests: tuple[Path, ...] = (), task_roots: tuple[Path, ...] = ()) -> Path:
    lines = ["[paths]", "manifests = [" + ", ".join(f'"{m}"' for m in manifests) + "]",
             "task_roots = [" + ", ".join(f'"{r}"' for r in task_roots) + "]", "", "[toolchain]",
             *(f'{k} = "{v}"' for k, v in tc.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class SandboxSpy:
    """`task_spec.run_sandboxed` stand-in: records the read-only binds of every sandboxed Maven run (nothing runs)."""

    def __init__(self) -> None:
        self.binds: list[dict[str, Path]] = []

    def __call__(self, command: list[str], *, work_dir: Path, timeout_s: float, ro_binds: tuple = (), rw_binds: tuple = (),
                 env: object = None, chdir: str = "/work", allow_network: bool = False) -> object:
        from core.task_spec import SandboxResult

        self.binds.append({target: Path(src) for target, src in ro_binds})
        return SandboxResult(argv=tuple(str(c) for c in command), exit_code=1, output="", timed_out=False, wall_s=0.0)

    def sources(self, target: str) -> set[Path]:
        return {b[target] for b in self.binds}


@pytest.fixture()
def toolchains(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A configured toolchain for the command's `--config`, and a different one in the default configuration
    (`EVOH_CONFIG`), which a command that ignored its `--config` would use; the sandbox is a spy."""
    from core import task_spec

    configured, default = _fake_toolchain(tmp_path / "tc-configured"), _fake_toolchain(tmp_path / "tc-default")
    monkeypatch.setenv("EVOH_CONFIG", str(_toolchain_config(tmp_path / "default.toml", default)))
    spy = SandboxSpy()
    monkeypatch.setattr(task_spec, "run_sandboxed", spy)
    return SimpleNamespace(configured=configured, default=default, spy=spy)


def test_compose_validates_with_the_commands_configured_toolchain(tmp_path: Path, toolchains: SimpleNamespace) -> None:
    private, key = _pool(tmp_path, n=2)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    cfg = _toolchain_config(tmp_path / "cmd.toml", toolchains.configured)
    assert _run_cli(["pool", "compose", "--pool-dir", str(private), "--config", str(cfg), "--isolated-config"]) == 0
    spy, tc = toolchains.spy, toolchains.configured
    assert len(spy.binds) == 5  # one pair: start, two partial repairs, complete repair, preservation
    assert spy.sources("/opt/m2-tail") == {tc["m2_repo"].resolve()}  # the configured answer-free repository
    assert spy.sources("/opt/jdk") == {tc["java_home"].resolve()} and spy.sources("/opt/maven") == {(tc["mvn"].parent.parent).resolve()}


def test_dev_composites_validate_with_the_commands_configured_toolchain(tmp_path: Path, toolchains: SimpleNamespace) -> None:
    roots = tmp_path / "roots"
    singles = _singles(roots, n=2, prefix="demo-fault-d")
    manifest = _frozen_manifest(tmp_path / "assignment" / "manifest.json", [(b.name, f"grp-{b.name}", "DEV") for b in singles])
    cfg = _toolchain_config(tmp_path / "cmd.toml", toolchains.configured, manifests=(manifest,), task_roots=(roots,))
    argv = ["pool", "dev-composites", "--out-dir", str(tmp_path / "out"), "--count", "1", "--addendum", str(tmp_path / "a.json"),
            "--config", str(cfg), "--isolated-config"]
    assert _run_cli(argv) == 0
    assert toolchains.spy.binds and toolchains.spy.sources("/opt/m2-tail") == {toolchains.configured["m2_repo"].resolve()}


def test_generate_coverage_filter_uses_the_commands_configured_toolchain(fault_repo: Path, tmp_path: Path,
                                                                          toolchains: SimpleNamespace,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(fi, "head_line_coverage", lambda head, tc, *a, **k: seen.append(tc) or {})
    key_file = tmp_path / "keys" / "pool.key"
    excl = _exclusions_file(tmp_path / "x.json", hp.load_pool_key(key_file))
    cfg = _toolchain_config(tmp_path / "cmd.toml", toolchains.configured)
    argv = ["pool", "generate", "--out-dir", str(tmp_path / "private" / "pool"), "--exclusions", str(excl), "--targets", "5",
            "--min-coverage", "0.5", "--repo", str(fault_repo), "--repo-name", "demo", "--module", "mod",
            "--library-name", "Demo", "--key-file", str(key_file), "--config", str(cfg), "--isolated-config"]
    assert _run_cli(argv) == 0
    assert [tc.m2_repo for tc in seen] == [toolchains.configured["m2_repo"].resolve()]


def test_c2_verify_refuses_extraction_into_git_trees_task_roots_and_the_repository(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=3)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    hp.compose_pool(private, validate=_valid_report, parallel=1)
    manifest, archive = tmp_path / "out" / "m.json", tmp_path / "out" / "a.tar.zst"
    hp.seal_pool(private, manifest_out=manifest, archive_out=archive)
    other = tmp_path / "other-repo"
    (other / ".git").mkdir(parents=True)
    root = tmp_path / "task-root"
    root.mkdir()
    for dest, roots in ((other / "eval", ()), (root / "eval", (root,)), (REPO_ROOT / "work" / "eval-never-created", ())):
        with pytest.raises(hp.PoolCustodyError):
            hp.verify_pool_archive(manifest, archive, extract_to=dest, task_roots=roots)
        assert not dest.exists()
    assert hp.verify_pool_archive(manifest, archive, extract_to=tmp_path / "eval", task_roots=(root,))["digests_ok"]


def test_c5_seal_refuses_unvalidated_or_learning_eligible_composites(tmp_path: Path) -> None:
    private, key = _pool(tmp_path)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    hp.compose_pool(private, validate=_valid_report, parallel=1)
    row = json.loads((private / "composites" / "index.json").read_text())["composites"][0]
    val = private / "composites" / row["task_id"] / "validation.json"
    val.write_text(json.dumps({**json.loads(val.read_text()), "valid": False}))
    with pytest.raises(hp.PoolCustodyError, match="not a validated"):
        hp.seal_pool(private, manifest_out=tmp_path / "m.json", archive_out=tmp_path / "a.tar.zst")
    assert not (tmp_path / "a.tar.zst").exists()


def test_c4_assign_panels_is_idempotent_and_frozen_once_composites_exist(tmp_path: Path) -> None:
    private, key = _pool(tmp_path, n=3)
    first = hp.assign_panels(private, key=key, seed="s")
    assert hp.assign_panels(private, key=key, seed="s") == first
    with pytest.raises(hp.PoolCustodyError, match="--force"):
        hp.assign_panels(private, key=key, seed="other")
    hp.assign_panels(private, key=key, seed="other", force=True)
    routing = json.loads((private / "routing-manifest.json").read_text())
    assert {r["split"] for r in routing["assignments"]} == {"PROSPECTIVE"}
    (private / "composites").mkdir()
    (private / "composites" / "index.json").write_text("{}")
    with pytest.raises(hp.PoolCustodyError, match="composites"):
        hp.assign_panels(private, key=key, seed="third", force=True)


# ── Per-constituent outcomes ──────────────────────────────────────────────────────────────────


COMP = {"constituents": ["a", "b"], "constituent_hidden_tests": {"a": ["p.ATest#t1", "p.ATest#t2"], "b": ["p.BTest#t"]}}


def _details(failing: set[str], *, regressions: tuple[str, ...] = ()) -> dict:
    union = ["p.ATest#t1", "p.ATest#t2", "p.BTest#t"]
    task = SimpleNamespace(validation_summary={"hidden_failing_tests": union})
    ids = frozenset({*union, "p.ATest#keep", "p.BTest#keep"})
    report = SurefireReport(test_ids=ids, failing=frozenset(failing | set(regressions)), details={})
    return hidden_outcome_details(task, report, applied=True, timed_out=False)


def test_constituent_outcomes_score_each_constituent_from_the_hidden_details() -> None:
    assert constituent_outcomes(COMP, _details(set())) == {
        "a": {"f2p_passed": 2, "f2p_total": 2, "full": True}, "b": {"f2p_passed": 1, "f2p_total": 1, "full": True}}
    assert constituent_outcomes(COMP, _details({"p.ATest#t2"})) == {
        "a": {"f2p_passed": 1, "f2p_total": 2, "full": False}, "b": {"f2p_passed": 1, "f2p_total": 1, "full": True}}
    own = constituent_outcomes(COMP, _details(set(), regressions=("p.BTest#keep",)))
    assert own["a"]["full"] is True and own["b"] == {"f2p_passed": 1, "f2p_total": 1, "full": False}
    task = SimpleNamespace(validation_summary={"hidden_failing_tests": ["p.ATest#t1", "p.ATest#t2", "p.BTest#t"]})
    missing = hidden_outcome_details(task, None, applied=False, timed_out=False)
    assert constituent_outcomes(COMP, missing) == {"a": {"f2p_passed": None, "f2p_total": 2, "full": None},
                                                   "b": {"f2p_passed": None, "f2p_total": 1, "full": None}}
    compile_error = {"f2p_basis": "all_reference_tests (did not compile)", "f2p_total": 3, "f2p_passed": 0, "behavior_ok": 0,
                     "classes": {"compile_error": 3}, "p2p_regressions": [], "evaluable": True}
    assert {c: o["full"] for c, o in constituent_outcomes(COMP, compile_error).items()} == {"a": False, "b": False}
    unclaimed = {**_details(set()), "p2p_regressions": ["p.Elsewhere#x"]}
    assert not any(o["full"] for o in constituent_outcomes(COMP, unclaimed).values())
    stripped = {k: v for k, v in _details(set()).items() if k != "per_test"} | {"p2p_regressions": 0}
    with pytest.raises(ValueError, match="per_test"):
        constituent_outcomes(COMP, stripped)
    with pytest.raises(ValueError, match="missing"):
        constituent_outcomes({**COMP, "constituent_hidden_tests": {"a": ["p.ATest#zz"], "b": ["p.BTest#t"]}}, _details(set()))


def test_constituent_map_reads_composer_v1_bundles_and_the_recorded_dev_composites() -> None:
    legacy = {"constituents": ["a", "b"], "hidden_failing_tests": {"a": ["p.ATest#t1"], "b": ["p.BTest#t"]}}
    assert constituent_hidden_tests(legacy) == {"a": ["p.ATest#t1"], "b": ["p.BTest#t"]}
    assert ct.constituent_test_classes(legacy) == {"a": ["p.ATest"], "b": ["p.BTest"]}
    with pytest.raises(ValueError, match="no hidden test"):
        constituent_hidden_tests({"constituents": ["a", "b"], "hidden_failing_tests": {"a": ["x#y"]}})
    root = REPO_ROOT / "work" / "evoh-b" / "tasks" / "composed"
    recorded = sorted(root.glob("*/hidden/composition.json")) if root.is_dir() else []
    for path in recorded:  # composer v1: the map is present under its legacy key, so no backfill changes a digest
        comp = json.loads(path.read_text())
        assert sorted(constituent_hidden_tests(comp)) == sorted(comp["constituents"])


# ── C6: composites never reach a learning stream ──────────────────────────────────────────────


def test_c6_stream_discovery_withholds_composites_and_the_filter_agrees(tmp_path: Path) -> None:
    from core.config import load_config
    from core.evoh_b_cli import discover_stream_tasks
    from core.p_assign import ADDENDUM_KIND

    roots = tmp_path / "roots"
    singles = _singles(roots, n=2, prefix="demo-fault-d")
    manifest = _frozen_manifest(tmp_path / "assignment" / "manifest.json",
                                [(b.name, f"grp-{b.name}", "DEV") for b in singles])
    mdoc = json.loads(manifest.read_text())
    comp = compose_fault_bundles(singles, roots, manifest_path=manifest, learning_eligible=False)
    cdoc = json.loads((comp / "hidden" / "composition.json").read_text())
    addendum = tmp_path / "lid" / "addendum-dev-composites.json"
    addendum.parent.mkdir()
    addendum.write_text(json.dumps({
        "kind": ADDENDUM_KIND, "base_manifest_sha256": mdoc["manifest_sha256"], "assignments": [
            {"group_id": cdoc["group_id"], "source": "composed", "task_ids": [comp.name], "split": "DEV",
             "ancestry_group_ids": cdoc["constituent_groups"], "cg_role": UNSEEN_COMBINATION, "learning_eligible": False}]}))
    manifests = [manifest, addendum]
    supply = discover_stream_tasks([roots], manifests, config=load_config())
    # Discovery withholds the composite before reading its bundle (core/evoh_b_cli.py, C6).
    assert {t.task_id for t in supply.tasks} == {b.name for b in singles}
    assert [s["reason"] for s in supply.skipped if s["task_id"] == comp.name] == [hp.SKIP_WITHHELD]
    # The standalone filter agrees on a supply that still contains it.
    supply.tasks = supply.tasks + [types.SimpleNamespace(task_id=comp.name, payload={"bundle": str(comp)})]
    supply.skipped = []
    filtered = hp.filter_stream_supply(supply, manifests)
    assert {t.task_id for t in filtered.tasks} == {b.name for b in singles}
    assert [s["reason"] for s in filtered.skipped if s["task_id"] == comp.name] == [hp.SKIP_WITHHELD]
    assert hp.learning_ineligible_ids(manifests) == {comp.name}


def test_c6_recorded_composites_and_the_dev_composite_addendum_are_withheld() -> None:
    from core.config import load_config
    from core.p_assign import load_frozen_manifest, validate_addendum
    from core.user_manifest import load_split_index

    cfg = load_config()
    manifests = [Path(p) for p in cfg.section("paths").get("manifests") or ()]
    index = load_split_index(manifests)
    composed = [i for i in index.infos.values() if i.source == "composed"]
    assert composed and all(hp.stream_withheld_reason(i) for i in composed)
    plain_dev = [i for i in index.infos.values() if i.split == SplitKind.DEV and i.source == "fault" and not i.ancestry_group_ids]
    assert plain_dev and not any(hp.stream_withheld_reason(i) for i in plain_dev)
    addendum = REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "assignment" / "addendum-2026-12-17-dev-composites.json"
    if not addendum.is_file():
        pytest.skip("DEV composite addendum not built yet (`evoh pool dev-composites`)")
    doc = json.loads(addendum.read_text())
    frozen = json.loads(manifests[0].read_text())
    validate_addendum(doc, frozen, name=addendum.name)
    merged = load_split_index([*manifests, addendum])
    ineligible = hp.learning_ineligible_ids([addendum])
    for row in doc["assignments"]:
        assert row["learning_eligible"] is False and row["cg_role"] == UNSEEN_COMBINATION and len(row["ancestry_group_ids"]) == 2
        for tid in row["task_ids"]:
            assert hp.stream_withheld_reason(merged.get(tid), learning_ineligible=ineligible)
    assert load_frozen_manifest(manifests[0], addenda=[addendum])


# ── No recorded data, repository names or models in the new modules ──────────────────────────


@pytest.mark.parametrize("module", ["heldout_pool", "pool_cli"])
def test_new_modules_define_no_recorded_defaults(module: str) -> None:
    from tests.test_study_specs_20261214 import hardcoding_findings

    assert hardcoding_findings((CORE / f"{module}.py").read_text(encoding="utf-8"), name=module) == []


def test_pool_cli_defaults_point_nowhere_into_work() -> None:
    import argparse

    ap = argparse.ArgumentParser(prog="evoh")
    sub = ap.add_subparsers(dest="cmd")
    add_pool_commands(sub)
    pool = sub.choices["pool"]
    actions = next(a for a in pool._actions if isinstance(a, argparse._SubParsersAction))
    assert set(actions.choices) == {"exclusions", "generate", "assign-panels", "plan", "compose", "seal", "verify",
                                    "dev-composites"}
    for name, parser in actions.choices.items():
        for action in parser._actions:
            assert "work/" not in str(action.default), (name, action.dest)


# ── Probe-only panel: a separate fresh pool of singles, measured in probe mode only ───────────


PROBE_FILES = {
    "mod/src/main/java/p/Alpha.java": ("Alpha", ("firstOp", "secondOp", "thirdOp", "fourthOp")),
    "mod/src/main/java/p/Beta.java": ("Beta", ("fifthOp", "sixthOp", "seventhOp")),
}


PROBE_METHODS = [m for _, (_, ms) in PROBE_FILES.items() for m in ms]


def _probe_source(cls: str, methods: tuple[str, ...], *, overload: str | None = None) -> str:
    body = "".join(f"  public static int {m}(int v) {{\n    int w = v;\n    w = w * {i + 2};\n    w = w + {i};\n    return w;\n  }}\n\n"
                   for i, m in enumerate(methods))
    if overload:  # a second method of the same name: one method id, never two probe primitives
        body += f"  public static int {overload}(long v) {{\n    long w = v;\n    w = w * 7;\n    w = w - 1;\n    return (int) w;\n  }}\n\n"
    return f"package p;\n\npublic final class {cls} {{\n{body}}}\n"


@pytest.fixture()
def probe_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "probe-repo"
    for rel, (cls, methods) in PROBE_FILES.items():
        _write(repo, rel, _probe_source(cls, methods, overload="firstOp" if cls == "Alpha" else None))
    _write(repo, "mod/src/test/java/p/AlphaTest.java", "package p;\n\npublic class AlphaTest {}\n")
    rebase_tree(repo)
    return repo


def _reply_any(repo: Path) -> Callable[[fi.TargetMethod, str], str]:
    def reply(target: fi.TargetMethod, _user: str) -> str:
        n = target.start_line + 1
        old = (repo / target.file).read_text().splitlines()[n - 1]
        return f"DESCRIPTION: d\n```diff\n--- a/{target.file}\n+++ b/{target.file}\n@@ -{n},1 +{n},1 @@\n-{old}\n+{old} \n```\n"
    return reply


@pytest.fixture()
def probe_evaluation(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """`evaluate_fault` without Maven for any target: a synthetic validated bundle whose recorded target is the real
    one, except for methods in `reject` (rejected with a detail that names a hidden test and a file)."""
    from core.tasks import PreparedJavaTask

    state = SimpleNamespace(evaluated=[], reject=set())

    def evaluate(target: fi.TargetMethod, parsed: object, reply: object, *, out_root: Path, recorder: object, **kw: object) -> dict:
        state.evaluated.append(target.target_id)
        tid = "demo-fault-" + hashlib.sha256(target.target_id.encode()).hexdigest()[:10]
        if target.method in state.reject:
            row = {"source": "fault_injection", "task_id": tid, "target": target.target_id, "outcome": "rejected",
                   "stage": "validation", "reason": "parent_did_not_fail",
                   "detail": f"p.SecretHiddenTest#{target.method}Case in {target.file}"}
            recorder.rejected(tid, "sha", {"reason": row["reason"], "detail": row["detail"]}, row)
            return row
        bundle = _fault_bundle(Path(out_root), tid, PROBE_METHODS.index(target.method) + 1, n=len(PROBE_METHODS))
        meta = json.loads((bundle / "task_meta.json").read_text())
        meta["validation_summary"]["target"] = dataclasses.asdict(target)  # as `fault_inject.evaluate_fault` records it
        meta["validation_summary"]["touched_methods"] = [f"{target.file}#{target.method}"]
        (bundle / "task_meta.json").write_text(json.dumps(meta, indent=1))
        recorder.validated(PreparedJavaTask.load(bundle), {"source": "fault_injection", "task_id": tid, "target": target.target_id})
        return {"task_id": tid, "target": target.target_id, "outcome": "validated", "stage": "validated", "reason": ""}

    monkeypatch.setattr(fi, "evaluate_fault", evaluate)
    monkeypatch.setattr(fi, "precompute_t0_baseline", lambda *a, **k: {"failing_tests": []})
    return state


@pytest.fixture()
def sealed_main_pool(tmp_path: Path) -> SimpleNamespace:
    """A sealed main pool (3 singles, 1 triple) with a rejected attempt in its supply log, and base exclusions."""
    private, key = _pool(tmp_path, n=3)
    hp.assign_panels(private, key=key, pilot_share=0.0)
    hp.compose_pool(private, validate=_valid_report, parallel=1)
    manifest, archive = tmp_path / "le" / "pool-manifest.json", tmp_path / "le" / "pool.tar.zst"
    hp.seal_pool(private, manifest_out=manifest, archive_out=archive, created="2026-12-17")
    supply = private / "supply"
    supply.mkdir(exist_ok=True)
    rejected = {"task_id": "demo-fault-rej0000000", "target": "mod/src/main/java/p/Beta.java#sixthOp@12", "outcome": "rejected"}
    (supply / "fault_candidates.jsonl").write_text(json.dumps(rejected) + "\n")
    (supply / "fault_replies.jsonl").write_text(json.dumps({"target": "mod/src/main/java/p/Beta.java#seventhOp@19", "text": "x"}) + "\n")
    # A failed call is recorded only in the generation log.
    _write(private, "logs/generate.log", "2026-12-17T00:00:00Z mod/src/main/java/p/Gamma.java#eighthOp@3: error: TimeoutError: x\n")
    key_file = tmp_path / "keys" / "pool.key"
    key_file.parent.mkdir()
    key_file.write_bytes(key)
    base = _exclusions_file(tmp_path / "le" / "pool-exclusions.json", key, plain=("mod/src/main/java/p/Alpha.java#thirdOp",),
                            hashed=("mod/src/main/java/p/Alpha.java#fourthOp",))
    return SimpleNamespace(private=private, key=key, key_file=key_file, manifest=manifest, archive=archive, base=base,
                           tmp=tmp_path)


PROBE_SECRET_NAMES = ("firstOp", "secondOp", "thirdOp", "fourthOp", "fifthOp", "sixthOp", "seventhOp", "value1", "value2",
                      "value3", "Alpha.java", "Beta.java", "A1.java", "SecretHiddenTest")


def _probe_cli(w: SimpleNamespace, argv: list[str]) -> int:
    """`evoh pool ...` with a configuration that lists no split manifest and no task root (the base's are recorded)."""
    cfg = _config(w.tmp, manifests=[], task_roots=[])
    return _run_cli([*argv, "--key-file", str(w.key_file), "--config", str(cfg), "--isolated-config"])


def _probe_exclusions(w: SimpleNamespace) -> Path:
    out = w.tmp / "le" / "probe-exclusions.json"
    assert _probe_cli(w, ["pool", "exclusions", "--extend", str(w.base), "--prior-pool-manifest", str(w.manifest),
                          "--prior-pool-dir", str(w.private), "--out", str(out)]) == 0
    return out


def _probe_ranked(repo: Path, exclusion: hp.TargetExclusion) -> list[fi.TargetMethod]:
    eligible, _ = hp.target_supply(repo, module="mod", seed=hp.DEFAULT_FAULT_SEED, exclusion=exclusion, min_lines=4,
                                   max_lines=60, one_per_method=True)
    return eligible


def test_c7_probe_exclusions_extend_the_base_with_the_sealed_pool_tasks_and_attempts(
        sealed_main_pool: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    w = sealed_main_pool
    prior = hp.prior_pool_hashes(w.manifest, key=w.key, pool_dir=w.private)
    tasks = {f"{MAIN.format(i)}#value{i}" for i in (1, 2, 3)}
    assert prior.tasks == {hp.keyed(w.key, "method", m) for m in tasks}
    assert prior.attempted == {hp.keyed(w.key, "method", f"mod/src/main/java/p/{m}") for m in
                               ("Beta.java#sixthOp", "Beta.java#seventhOp", "Gamma.java#eighthOp")}
    assert prior.counts()["singles"] == 3 and prior.counts()["composites"] == 1
    # The sealed archive alone resolves the tasks (no attempts without the private supply logs).
    from_archive = hp.prior_pool_hashes(w.manifest, key=w.key, archive=w.archive)
    assert from_archive.tasks == prior.tasks and not from_archive.attempted
    with pytest.raises(hp.ExclusionEvidenceMissing, match=r"^3 single\(s\) and 1 composite"):
        hp.prior_pool_hashes(w.manifest, key=w.key, pool_dir=w.tmp / "empty")  # fails closed, counts only
    with pytest.raises(hp.PoolCustodyError, match="SHA-256"):
        hp.prior_pool_hashes(w.manifest, key=w.key, archive=w.base)
    altered = json.loads(w.manifest.read_text())
    altered["rows"] = altered["rows"][1:]
    (w.tmp / "le" / "altered.json").write_text(json.dumps(altered))
    with pytest.raises(hp.PoolCustodyError, match="manifest_sha256"):
        hp.prior_pool_hashes(w.tmp / "le" / "altered.json", key=w.key, pool_dir=w.private)
    capsys.readouterr()
    out = _probe_exclusions(w)
    printed = capsys.readouterr().out
    shown = json.loads(printed)
    assert shown["prior_pool_tasks"] == 3 and shown["prior_pool_attempted"] == 3 and shown["dev_methods"] == 1
    text = out.read_text() + printed
    assert not [t for t in PROBE_SECRET_NAMES if t in text.replace("Alpha.java#thirdOp", "")]  # only the base's plain DEV id
    doc = json.loads(out.read_text())
    base = json.loads(w.base.read_text())
    assert doc["dev"] == base["dev"] and doc["heldout"] == base["heldout"]
    assert doc["extends"] == {"name": w.base.name, "exclusions_sha256": base["exclusions_sha256"]}
    assert doc["prior_pool"]["manifest"]["manifest_sha256"] == json.loads(w.manifest.read_text())["manifest_sha256"]
    ex = hp.load_exclusions(out, key=w.key)
    assert all(ex.excludes_id(m) for m in tasks) and ex.excludes_id("mod/src/main/java/p/Beta.java#sixthOp")
    assert ex.category_of("mod/src/main/java/p/Alpha.java#thirdOp") == "dev"
    assert ex.category_of("mod/src/main/java/p/Alpha.java#fourthOp") == "heldout"
    assert ex.category_of(f"{MAIN.format(2)}#value2") == "prior_pool_tasks"
    assert ex.category_of("mod/src/main/java/p/Beta.java#sixthOp") == "prior_pool_attempted"
    assert ex.category_of("mod/src/main/java/p/Beta.java#fifthOp") is None and ex.digest == doc["exclusions_sha256"]
    again = hp.load_exclusions(out, key=w.key, allow_reattempts=True)
    assert not again.excludes_id("mod/src/main/java/p/Beta.java#sixthOp") and again.excludes_id(f"{MAIN.format(1)}#value1")
    assert again.dropped == ("prior_pool_attempted",)
    with pytest.raises(hp.PoolCustodyError, match="another pool key"):
        hp.extend_exclusions(base, key=b"other", prior=prior)
    with pytest.raises(hp.PoolCustodyError, match="already extended"):
        hp.extend_exclusions(doc, key=w.key, prior=prior)
    # --extend refuses a base built from other split manifests than the configured ones.
    m = _frozen_manifest(w.tmp / "m.json", [("t", "g", "DEV")])
    (w.tmp / "c2").mkdir()
    cfg = _config(w.tmp / "c2", manifests=[m], task_roots=[])
    with pytest.raises(SystemExit, match="differ from those the base was built from"):
        _run_cli(["pool", "exclusions", "--extend", str(w.base), "--prior-pool-manifest", str(w.manifest), "--prior-pool-dir",
                  str(w.private), "--out", str(w.tmp / "le" / "x.json"), "--key-file", str(w.key_file), "--config", str(cfg),
                  "--isolated-config"])


def test_c7_probe_dry_run_reports_eligible_counts_and_the_estimate_only(
        sealed_main_pool: SimpleNamespace, probe_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    w = sealed_main_pool
    out = _probe_exclusions(w)
    capsys.readouterr()
    private = w.tmp / "private" / "probe"
    argv = ["pool", "generate", "--panel", "probe_only", "--dry-run", "--count", "80", "--out-dir", str(private),
            "--exclusions", str(out), "--min-lines", "4", "--repo", str(probe_repo), "--repo-name", "demo", "--module", "mod",
            "--library-name", "Demo"]
    assert _probe_cli(w, argv) == 0
    printed = capsys.readouterr().out
    shown = json.loads(printed)
    # 8 declarations, 7 method ids (an overload shares one); excluded: thirdOp (DEV), fourthOp (held-out), sixthOp and
    # seventhOp (the sealed pool's attempts).
    assert shown["mode"] == "dry-run" and shown["panel"] == "probe_only"
    assert shown["candidate_targets"] == 8 and shown["candidate_methods"] == 7
    assert shown["excluded_by"] == {"dev": 1, "heldout": 1, "prior_pool_tasks": 0, "prior_pool_attempted": 2}
    assert shown["eligible_targets"] == 3 and shown["already_attempted"] == 0 and shown["requested_singles"] == 80
    # Rates from the sealed pool's generation: 3 screen-eligible singles of 8 targets, $1.75 spent.
    assert shown["keep_rate"] == 0.375 and shown["cost_per_target_usd"] == pytest.approx(1.75 / 8, abs=1e-4)
    assert shown["estimated_targets_needed"] == 214 and shown["feasible"] is False
    assert shown["estimated_cost_usd"] == pytest.approx(214 * 1.75 / 8, abs=0.01)
    assert shown["rates_source"]["keep_rate"].startswith("sealed pool generation (3 screen-eligible singles, 8 targets")
    assert not [t for t in PROBE_SECRET_NAMES if t in printed] and not private.exists()
    capsys.readouterr()
    assert _probe_cli(w, [*argv, "--keep-rate", "0.41", "--cost-per-target", "0.05", "--allow-reattempts"]) == 0
    given = json.loads(capsys.readouterr().out)
    assert given["eligible_targets"] == 5 and given["excluded_by"]["prior_pool_attempted"] == 0
    assert given["estimated_targets_needed"] == 196 and given["estimated_cost_usd"] == pytest.approx(9.8)
    assert given["rates_source"] == {"keep_rate": "--keep-rate", "cost_per_target_usd": "--cost-per-target"}
    for bad in ([*argv[:5], "--targets", "5", *argv[5:]], [a for a in argv if a not in ("--count", "80")]):
        with pytest.raises(SystemExit, match="--count"):
            _probe_cli(w, bad)
    with pytest.raises(SystemExit, match="exclude each other"):
        _probe_cli(w, [*argv, "--live", "--cap-usd", "1"])
    assert not private.exists()


def test_c7_probe_generation_batches_to_the_count_masks_its_log_and_stays_singles_only(
        sealed_main_pool: SimpleNamespace, probe_repo: Path, probe_evaluation: SimpleNamespace) -> None:
    w = sealed_main_pool
    exclusion = hp.TargetExclusion(frozenset(), frozenset(), w.key)
    ranked = _probe_ranked(probe_repo, exclusion)
    assert len(ranked) == 7 and len({t.method for t in ranked}) == 7  # the overload is never a second target
    private = w.tmp / "private" / "probe"
    probe_evaluation.reject = {ranked[0].method}  # rejected at validation (its detail names a test and a file)

    def reply(target: fi.TargetMethod, user: str) -> str:
        if target.method == ranked[1].method:
            raise RuntimeError(f"provider failure for {target.file}#{target.method}")
        return _reply_any(probe_repo)(target, user)

    gen = fi.ScriptedFaultGenerator(reply)
    common = dict(exclusion=exclusion, repo=probe_repo, repository="demo", module="mod", library_name="Demo",
                  min_lines=4, toolchain=SimpleNamespace())
    res = hp.generate_pool(private, generator=gen, evaluate=True, panel=hp.PROBE_ONLY, count=3, keep_rate=1.0, **common)
    # Batch 1: the first 3 ranked (two fail); batch 2: the next 2 (the missing count at keep rate 1). Never more.
    assert gen.calls == [t.target_id for t in ranked[:5]] and res["batches"] == 2 and res["selected"] == 5
    assert res["pool_screen_eligible"] == 3 and res["reached"] and not res["exhausted"] and res["panel"] == "probe_only"
    assert res["validated"] == 3 and res["rejected"] == 1 and res["no_reply"] == 1 and len(res["new_task_ids"]) == 3
    assert len(list((private / "logs").glob("generate-*.json"))) == 2
    marker = json.loads((private / "pool.json").read_text())
    assert marker["panel"] == "probe_only" and marker["count"] == 3 and marker["learning_eligible"] is False
    # The progress log names task ids and keyed target tokens, never a target, file, test or provider message.
    log = (private / "logs" / "generate.log").read_text()
    assert not [t for t in PROBE_SECRET_NAMES if t in log] and ".java" not in log and "#" not in log
    assert all(t in log for t in res["new_task_ids"]) and ": error RuntimeError" in log
    assert hp.target_token(w.key, ranked[1].target_id) in log
    assert "rejected validation parent_did_not_fail\n" in log
    # A resumed run with a larger count continues with the targets not yet evaluated (the failed call is retried first,
    # in rank order); the targets then run out.
    more = hp.generate_pool(private, generator=gen, evaluate=True, panel=hp.PROBE_ONLY, count=6, keep_rate=1.0, **common)
    assert gen.calls[5:] == [ranked[1].target_id, ranked[5].target_id, ranked[6].target_id] and more["already_attempted"] == 4
    assert more["exhausted"] and not more["reached"] and more["pool_screen_eligible"] == 5
    # Singles only, and never mixed with a main pool.
    for refused in (lambda: hp.assign_panels(private, key=w.key), lambda: hp.compose_pool(private, validate=_valid_report),
                    lambda: hp.plan_from_pool(private),
                    lambda: hp.seal_pool(private, manifest_out=w.tmp / "m.json", archive_out=w.tmp / "a.tar.zst"),
                    lambda: hp.generate_pool(private, generator=gen, evaluate=True, targets=5, **common),
                    lambda: hp.generate_pool(w.private, generator=gen, evaluate=True, panel=hp.PROBE_ONLY, count=1,
                                             keep_rate=1.0, **common)):
        with pytest.raises(hp.PoolCustodyError, match="probe"):
            refused()
    with pytest.raises(ValueError, match="count"):
        hp.generate_pool(w.tmp / "private" / "p2", generator=gen, evaluate=True, panel=hp.PROBE_ONLY, targets=3, **common)


def test_c7_mask_progress_keeps_ids_and_codes_and_drops_everything_else() -> None:
    masks = {"mod/src/main/java/p/Alpha.java#firstOp@4": "target:0123456789"}
    m = lambda s: hp.mask_progress(s, masks)  # noqa: E731
    assert m("mod/src/main/java/p/Alpha.java#firstOp@4: generated ($0.0500, 12s)") == "target:0123456789: generated ($0.0500, 12s)"
    assert m("demo-fault-0123456789: rejected validation parent_did_not_fail p.SecretTest#x in Alpha.java") == \
        "demo-fault-0123456789: rejected validation parent_did_not_fail"
    assert m("mod/src/main/java/p/Alpha.java#firstOp@4: error: RuntimeError: boom Alpha.java#firstOp") == \
        "target:0123456789: error RuntimeError"
    assert m("mod/src/main/java/p/Other.java#x@1: validated validated ") == "target:masked: validated validated"
    assert m("skipping 4 targets already in fault_candidates.jsonl") == "skipping 4 targets already in fault_candidates.jsonl"
    assert m("fault injection spend cap $9.00 reached (spent $8.8000)") == "<progress line masked>"
    assert m("stopped: fault injection spend cap $9.00 reached (spent $8.8000)") == \
        "stopped: fault injection spend cap $9.00 reached (spent $8.8000)"
    assert m("stopped: cap near Alpha.java#firstOp") == "stopped: <masked>"
    assert m("anything else: Alpha.java") == "<progress line masked>"
    assert m("demo-fault-0123456789: Alpha.java#firstOp failed") == "demo-fault-0123456789: <masked>"


def test_c7_main_pool_generation_log_is_masked_too(fault_repo: Path, tmp_path: Path, fake_fault_evaluation: list[str]) -> None:
    private = tmp_path / "private" / "pool"
    hp.generate_pool(private, generator=CappedGenerator(allow=2), evaluate=True, targets=3, min_lines=4,
                     exclusion=hp.TargetExclusion(frozenset(), frozenset(), b"pool-key"), repo=fault_repo, repository="demo",
                     module="mod", library_name="Demo", toolchain=SimpleNamespace())
    log = (private / "logs" / "generate.log").read_text()
    assert "Method" not in log and "Calc" not in log and "#" not in log and log.count(": generated ($0.0900, 0s)") == 2
    assert "stopped: fault injection spend cap reached (spent $0.18)" in log


def test_c7_seal_probe_pool_writes_a_separate_manifest_linked_to_the_unchanged_main_one(
        sealed_main_pool: SimpleNamespace, probe_repo: Path, probe_evaluation: SimpleNamespace,
        capsys: pytest.CaptureFixture[str]) -> None:
    from core.frozen_eval import PROBE_ONLY_PANEL, load_pool_manifest

    w = sealed_main_pool
    base_bytes = w.manifest.read_bytes()
    excl = _probe_exclusions(w)
    private = w.tmp / "private" / "probe"
    gen = fi.ScriptedFaultGenerator(_reply_any(probe_repo))
    res = hp.generate_pool(private, generator=gen, evaluate=True, panel=hp.PROBE_ONLY, count=2, keep_rate=0.5,
                           exclusion=hp.load_exclusions(excl, key=w.key), repo=probe_repo, repository="demo", module="mod",
                           library_name="Demo", min_lines=4, toolchain=SimpleNamespace())
    assert res["batches"] == 1 and res["selected"] == 3 and res["pool_screen_eligible"] == 3  # all 3 eligible: overshoot
    manifest, archive = w.tmp / "le" / "probe-pool-manifest.json", w.tmp / "le" / "probe-pool.tar.zst"
    with pytest.raises(hp.PoolCustodyError, match="probe"):
        hp.seal_pool(private, manifest_out=manifest, archive_out=archive)  # the main seal refuses a probe pool
    with pytest.raises(hp.PoolCustodyError, match="probe"):
        hp.seal_probe_pool(w.private, key=w.key, exclusions=excl, base_manifest=w.manifest, manifest_out=manifest,
                           archive_out=archive)  # and the probe seal a main pool
    with pytest.raises(hp.PoolCustodyError, match="3 screen-eligible probe single"):
        hp.seal_probe_pool(private, key=w.key, exclusions=excl, base_manifest=w.manifest, manifest_out=manifest,
                           archive_out=archive, count=4)
    with pytest.raises(hp.PoolCustodyError, match="do not cover"):
        hp.seal_probe_pool(private, key=w.key, exclusions=w.base, base_manifest=w.manifest, manifest_out=manifest,
                           archive_out=archive)
    assert not manifest.exists() and not archive.exists()
    capsys.readouterr()
    assert _probe_cli(w, ["pool", "seal", "--panel", "probe_only", "--pool-dir", str(private), "--manifest", str(manifest),
                          "--archive", str(archive), "--base-manifest", str(w.manifest), "--exclusions", str(excl)]) == 0
    printed = capsys.readouterr().out
    shown = json.loads(printed)
    assert shown["available"] == 3 and shown["surplus"] == 1 and shown["counts"] == {"probe_only": {"single": 2, "composite2": 0}}
    doc = json.loads(manifest.read_text())
    assert w.manifest.read_bytes() == base_bytes  # the sealed main manifest is untouched
    base = json.loads(base_bytes)
    assert doc["schema"] == "evoh.pool_manifest/v1" and doc["panel"] == "probe_only" and doc["addendum_of"] == {
        "name": w.manifest.name, "manifest_sha256": base["manifest_sha256"], "archive_sha256": base["archive"]["sha256"]}
    assert doc["counts"] == {"probe_only": {"single": 2, "composite2": 0}} and len(doc["rows"]) == 2
    for row in doc["rows"]:
        assert row["panel"] == "probe_only" and row["kind"] == "single" and row["learning_eligible"] is False
        assert row["split"] == "PROSPECTIVE" and row["constituents"] == [] and row["cg_role"] == "known_primitive"
    assert len({r["group_id"] for r in doc["rows"]}) == 2  # each its own group
    assert not {r["task_id"] for r in doc["rows"]} & {r["task_id"] for r in base["rows"]}
    assert doc["exclusions"]["exclusions_sha256"] == json.loads(excl.read_text())["exclusions_sha256"]
    assert not [t for t in PROBE_SECRET_NAMES if t in manifest.read_text() + printed]
    assert (w.tmp / "le" / "probe-pool-README.md").is_file()
    # The selection is the keyed rank of the group ids, not the generation order.
    groups = sorted((hp._rank(hp.DEFAULT_PROBE_SEED, "pgrp-" + hp.keyed(w.key, "group", s["group_key"])[:12]), s["task_id"])
                    for s in hp.pool_singles(private))
    assert {r["task_id"] for r in doc["rows"]} == {t for _, t in groups[:2]}
    # The probe (Q3's loader) reads it as probe-only rows next to the main manifest.
    rows = load_pool_manifest(manifest)
    assert hp.PROBE_ONLY == PROBE_ONLY_PANEL and {r.panel for r in rows.values()} == {PROBE_ONLY_PANEL}
    assert not set(rows) & set(load_pool_manifest(w.manifest))
    check = hp.verify_pool_archive(manifest, archive, base_manifest=w.manifest, extract_to=w.tmp / "eval")
    assert check == {"manifest_ok": True, "archive_ok": True, "addendum_ok": True, "rows_ok": True, "digests_ok": True,
                     "digest_mismatches": 0}
    other = json.loads(base_bytes)
    other["manifest_sha256"] = "0" * 64
    (w.tmp / "le" / "other.json").write_text(json.dumps(other))
    assert hp.verify_pool_archive(manifest, archive, base_manifest=w.tmp / "le" / "other.json")["addendum_ok"] is False
    capsys.readouterr()
    verify = ["pool", "verify", "--manifest", str(manifest), "--archive", str(archive)]
    cfg = _config(w.tmp, manifests=[], task_roots=[])
    assert _run_cli([*verify, "--base-manifest", str(w.manifest), "--config", str(cfg), "--isolated-config"]) == 0
    assert _run_cli([*verify, "--config", str(cfg), "--isolated-config"]) == 1  # an addendum needs its main manifest
    with pytest.raises(hp.PoolCustodyError, match="never overwritten"):
        hp.seal_probe_pool(private, key=w.key, exclusions=excl, base_manifest=w.manifest, manifest_out=manifest,
                           archive_out=w.tmp / "le" / "x.tar.zst")
    # A probe single whose target another task already uses is refused at the seal (the exclusions are re-checked).
    sealed = {r["task_id"] for r in doc["rows"]}
    row = next(json.loads(x) for x in (private / "singles" / "registry.jsonl").read_text().splitlines()
               if json.loads(x)["task_id"] in sealed)
    target = row["validation_summary"]["target"]
    clash = _exclusions_file(w.tmp / "le" / "clash.json", w.key, hashed=(f"{target['file']}#{target['method']}",))
    with pytest.raises(hp.PoolCustodyError, match="already used"):
        hp.seal_probe_pool(private, key=w.key, exclusions=clash, base_manifest=w.manifest,
                           manifest_out=w.tmp / "le" / "m2.json", archive_out=w.tmp / "le" / "a2.tar.zst")


def test_c7_probe_exclusions_cover_other_generation_directories(sealed_main_pool: SimpleNamespace,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    """Abandoned attempts (a failed call is recorded only in their log) and model probes (supply and registry rows)."""
    w = sealed_main_pool
    beta, alpha = "mod/src/main/java/p/Beta.java", "mod/src/main/java/p/Alpha.java"
    kimi = w.tmp / "priv" / "pool-attempt1"
    _write(kimi, "logs/generate.log", f"2026-12-17T22:28:21Z {beta}#fifthOp@3: error: ProviderModelNotFound: unavailable\n"
                                      f"2026-12-17T22:28:22Z {alpha}#thirdOp@18: error: ProviderModelNotFound: unavailable\n")
    _write(kimi, "supply/fault_summary.json", "{}")
    probes = w.tmp / "priv" / "probes"
    _write(probes, "probe-a/supply/fault_candidates.jsonl", json.dumps({"target": f"{beta}#sixthOp@12"}) + "\n")
    _write(probes, "probe-a/singles/registry.jsonl", json.dumps({"task_id": "demo-fault-0000000001", "validation_summary": {
        "target": {"file": alpha, "method": "secondOp"}}}) + "\n")
    _write(probes, "probe-a/singles/demo-fault-0000000001/task_meta.json", "{}")  # a bundle: never read
    _write(probes, "probe-a/singles/demo-fault-0000000001/notes.log", f"{alpha}#firstOp@4: generated\n")
    _write(probes, "probe-a/tmp/head/x.log", f"{alpha}#firstOp@4\n")  # scratch: never read
    prior = hp.prior_pool_hashes(w.manifest, key=w.key, pool_dir=w.private, attempt_dirs=[kimi, probes])
    k = lambda m: hp.keyed(w.key, "method", m)  # noqa: E731
    assert prior.extra_attempted == {k(f"{beta}#fifthOp"), k(f"{alpha}#thirdOp"), k(f"{beta}#sixthOp"), k(f"{alpha}#secondOp")}
    with pytest.raises(hp.ExclusionEvidenceMissing, match="^1 attempt"):
        hp.prior_pool_hashes(w.manifest, key=w.key, pool_dir=w.private, attempt_dirs=[w.tmp / "missing"])
    out = w.tmp / "le" / "probe-exclusions-all.json"
    capsys.readouterr()
    assert _probe_cli(w, ["pool", "exclusions", "--extend", str(w.base), "--prior-pool-manifest", str(w.manifest),
                          "--prior-pool-dir", str(w.private), "--prior-attempts-dir", str(kimi), "--prior-attempts-dir",
                          str(probes), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    counts = json.loads(printed)["prior_pool"]
    # thirdOp (DEV) and sixthOp (the sealed pool's attempt) were already excluded; fifthOp and secondOp were not.
    assert counts["attempt_dirs"] == 2 and counts["attempt_dir_methods"] == 4
    assert counts["attempt_dir_methods_not_otherwise_excluded"] == 2
    assert not [t for t in PROBE_SECRET_NAMES if t in out.read_text().replace("Alpha.java#thirdOp", "") + printed]
    ex = hp.load_exclusions(out, key=w.key)
    assert ex.category_of(f"{beta}#fifthOp") == ex.category_of(f"{alpha}#secondOp") == "prior_pool_attempted"
    assert not ex.excludes_id(f"{alpha}#firstOp")
    with pytest.raises(SystemExit, match="--prior-pool-manifest"):
        _probe_cli(w, ["pool", "exclusions", "--extend", str(w.base), "--prior-attempts-dir", str(kimi), "--out",
                       str(w.tmp / "le" / "y.json")])


def test_c7_probe_pairs_compose_from_the_seal_selection_and_seal_into_the_probe_manifest(
        sealed_main_pool: SimpleNamespace, probe_repo: Path, probe_evaluation: SimpleNamespace,
        capsys: pytest.CaptureFixture[str]) -> None:
    from core.frozen_eval import load_pool_manifest
    from core.lid_eval_analysis import task_clusters

    w = sealed_main_pool
    excl = _probe_exclusions(w)
    private = w.tmp / "private" / "probe"
    hp.generate_pool(private, generator=fi.ScriptedFaultGenerator(_reply_any(probe_repo)), evaluate=True,
                     panel=hp.PROBE_ONLY, count=5, keep_rate=1.0, exclusion=hp.load_exclusions(excl, key=w.key,
                     allow_reattempts=True), repo=probe_repo, repository="demo", module="mod", library_name="Demo",
                     min_lines=4, toolchain=SimpleNamespace())
    selection, available, want = hp.probe_selection(private, key=w.key, count=4)
    assert available == 5 and want == 4 and len(selection) == 4
    sel = [s["task_id"] for s in selection]
    capsys.readouterr()
    # The dry plan: no Maven, nothing written.
    assert _probe_cli(w, ["pool", "plan", "--panel", "probe_only", "--pool-dir", str(private), "--count", "4"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["composable"] == 4 and plan["if_all_valid"] == {"composite2": 2} and plan["planned"] == {"composite2": 2}
    assert not (private / "composites").exists()
    with pytest.raises(SystemExit, match="probe"):
        _probe_cli(w, ["pool", "compose", "--pool-dir", str(private)])  # the main compose refuses a probe pool
    with pytest.raises(hp.PoolCustodyError, match="probe"):
        hp.compose_probe_pool(w.private, key=w.key, validate=_valid_report)  # and the probe compose a main pool
    # One candidate fails validation; the maximum matching of the valid pairs still covers all four singles.
    bad = frozenset(sel[:2])
    res = hp.compose_probe_pool(private, key=w.key, count=4, validate=_report_unless({bad}), parallel=1)
    pairs = res["composites"]
    assert res["counts"] == {"probe_only": {"composite2": 2}} and res["panels"]["probe_only"]["uncomposed"] == 0
    assert all(p["kind"] == "composite2" and p["panel"] == "probe_only" for p in pairs)
    assert sorted(t for p in pairs for t in p["constituents"]) == sorted(sel)
    assert all(frozenset(p["constituents"]) != bad for p in pairs)
    manifest, archive = w.tmp / "le" / "probe-pool-manifest.json", w.tmp / "le" / "probe-pool.tar.zst"
    seal = ["pool", "seal", "--panel", "probe_only", "--pool-dir", str(private), "--manifest", str(manifest), "--archive",
            str(archive), "--base-manifest", str(w.manifest), "--exclusions", str(excl)]
    # Method-length stratum: every single records its target's start and end lines, and every pair each constituent's
    # (the composition record and its task_meta copy).
    target_of = {t: json.loads((private / "singles" / t / "task_meta.json").read_text())["validation_summary"]["target"]
                 for t in sel}
    assert all(hp.target_lines(t) for t in target_of.values())
    for p in pairs:
        bundle = private / "composites" / p["task_id"]
        comp = json.loads((bundle / "hidden" / "composition.json").read_text())
        meta_comp = json.loads((bundle / "task_meta.json").read_text())["validation_summary"]["composition"]
        for record in (comp["constituent_targets"], meta_comp["constituent_targets"]):
            assert record == {c: target_of[c] for c in p["constituents"]}
            assert all(hp.target_lines(record[c]) == hp.target_lines(target_of[c]) for c in p["constituents"])
    # The seal fails closed without them.
    single_meta = private / "singles" / sel[0] / "task_meta.json"
    saved = single_meta.read_text()
    stripped = json.loads(saved)
    del stripped["validation_summary"]["target"]["end_line"]
    single_meta.write_text(json.dumps(stripped))
    with pytest.raises(SystemExit, match="1 probe single.*start and end lines"):
        _probe_cli(w, [*seal, "--count", "4"])
    single_meta.write_text(saved)
    comp_path = private / "composites" / pairs[0]["task_id"] / "hidden" / "composition.json"
    saved = comp_path.read_text()
    comp_path.write_text(json.dumps({k: v for k, v in json.loads(saved).items() if k != "constituent_targets"}))
    with pytest.raises(SystemExit, match="constituent_targets"):
        _probe_cli(w, [*seal, "--count", "4"])
    comp_path.write_text(saved)
    with pytest.raises(SystemExit, match="another selection"):
        _probe_cli(w, [*seal, "--count", "5"])  # the pairs were built on the selection of 4
    assert not manifest.exists()
    capsys.readouterr()
    assert _probe_cli(w, [*seal, "--count", "4"]) == 0
    printed = capsys.readouterr().out
    doc = json.loads(manifest.read_text())
    assert doc["counts"] == {"probe_only": {"single": 4, "composite2": 2}} and len(doc["rows"]) == 6
    assert doc["compose_rule"]["rule"] == hp.PROBE_COMPOSE_RULE and doc["compose_rule"]["rejected"] == 1
    group = {r["task_id"]: r["group_id"] for r in doc["rows"] if r["kind"] == "single"}
    for r in (r for r in doc["rows"] if r["kind"] == "composite2"):
        assert r["panel"] == "probe_only" and r["learning_eligible"] is False and r["cg_role"] == "unseen_combination"
        assert r["ancestry_group_ids"] == [group[c] for c in r["constituents"]] and r["group_id"] not in group.values()
    assert not [t for t in PROBE_SECRET_NAMES if t in manifest.read_text() + printed]
    check = hp.verify_pool_archive(manifest, archive, base_manifest=w.manifest, extract_to=w.tmp / "eval")
    assert all(check[k] for k in ("manifest_ok", "archive_ok", "addendum_ok", "rows_ok", "digests_ok"))
    # Each pair is one cluster with its two singles (the analysis's union-find over lineage groups).
    rows = load_pool_manifest(manifest)
    clusters = task_clusters({t: {"group_id": r.group_id, "lineage_group_ids": [r.group_id, *r.constituent_groups],
                                  "constituents": list(r.constituents)} for t, r in rows.items()})
    assert len(set(clusters.values())) == 2
    for p in pairs:
        assert clusters[p["task_id"]] == clusters[p["constituents"][0]] == clusters[p["constituents"][1]]
    # A pair that reuses a single, or whose lineage is not its singles' groups, breaks the rules.
    broken = [dict(r) for r in doc["rows"]]
    second = next(r for r in broken if r["kind"] == "composite2" and r["task_id"] != pairs[0]["task_id"])
    second["constituents"] = list(pairs[0]["constituents"])
    assert hp._probe_rows_ok(doc["rows"]) and not hp._probe_rows_ok(broken)


GSON_REPO = REPO_ROOT / "references" / "projects" / "gson"
# Two deterministic shallow-copy faults (scripted replies: zero spend), in different files and test classes.
GSON_FAULTS = {"gson/src/main/java/com/google/gson/JsonArray.java": ("result.add(element.deepCopy());", "result.add(element);"),
               "gson/src/main/java/com/google/gson/JsonObject.java": (
                   "result.add(entry.getKey(), entry.getValue().deepCopy());", "result.add(entry.getKey(), entry.getValue());")}


def _gson_reply(target: fi.TargetMethod, _user: str) -> str:
    old, new = GSON_FAULTS[target.file]
    lines = (GSON_REPO / target.file).read_text().splitlines()
    i = next(k for k in range(target.start_line - 1, target.end_line) if old in lines[k])
    hunk = [" " + x for x in lines[i - 3:i]] + ["-" + lines[i], "+" + lines[i].replace(old, new)] + [" " + x for x in lines[i + 1:i + 4]]
    return (f"DESCRIPTION: copies share elements\n```diff\n--- a/{target.file}\n+++ b/{target.file}\n"
            f"@@ -{i - 2},7 +{i - 2},7 @@\n" + "\n".join(hunk) + "\n```\n")


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: real Maven (~10 min)")
def test_c7_real_maven_probe_singles_and_pair_record_their_target_lines(tmp_path: Path) -> None:
    """The real generator (`evaluate_fault`, scripted replies) and composer (sandboxed validation) on the pinned gson
    repository through the probe-only path: each single's `validation_summary.target` and the pair's composition
    record carry the targets' start and end lines, and the seal's checks accept them."""
    from core.config import load_config
    from core.study_spec import toolchain_from_config

    if not (GSON_REPO / ".git").exists():
        pytest.skip("pinned gson repo missing")
    try:
        tc = toolchain_from_config(load_config())
    except RuntimeError as exc:
        pytest.skip(str(exc))
    key = b"probe-key"
    everything, _ = hp.target_supply(GSON_REPO, module="gson", seed=hp.DEFAULT_FAULT_SEED, min_lines=3, max_lines=60,
                                     exclusion=hp.TargetExclusion(frozenset(), frozenset(), key), one_per_method=True)
    wanted = {t.file: t for t in everything if t.file in GSON_FAULTS and t.method == "deepCopy"}
    assert len(wanted) == 2
    others = frozenset(hp.method_id(t.file, t.method) for t in everything) - {f"{f}#deepCopy" for f in GSON_FAULTS}
    private = tmp_path / "private" / "probe"
    res = hp.generate_pool(private, generator=fi.ScriptedFaultGenerator(_gson_reply), evaluate=True, panel=hp.PROBE_ONLY,
                           count=2, keep_rate=1.0, exclusion=hp.TargetExclusion(others, frozenset(), key), repo=GSON_REPO,
                           repository="gson", module="gson", library_name="Gson", min_lines=3, toolchain=tc, max_parallel=2)
    assert res["pool_screen_eligible"] == 2 and res["spent_usd"] == 0.0, res
    chosen, _, _ = hp.probe_selection(private, key=key, count=2)
    targets = {}
    for s in chosen:
        target = json.loads((private / "singles" / s["task_id"] / "task_meta.json").read_text())["validation_summary"]["target"]
        assert hp.target_lines(target) == (wanted[target["file"]].start_line, wanted[target["file"]].end_line)
        targets[s["task_id"]] = target
    composed = hp.compose_probe_pool(private, key=key, count=2, toolchain=tc, parallel=1)
    assert composed["counts"] == {"probe_only": {"composite2": 1}}, composed
    pair = composed["composites"][0]
    comp = json.loads((private / "composites" / pair["task_id"] / "hidden" / "composition.json").read_text())
    assert comp["constituent_targets"] == {t: targets[t] for t in pair["constituents"]}
    rows, _ = hp._probe_pair_rows(private, chosen, selection_seed=hp.DEFAULT_PROBE_SEED, count=2)
    assert [r["task_id"] for r in rows] == [pair["task_id"]]
