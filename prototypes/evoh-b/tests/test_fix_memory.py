"""P6 acceptance (improve-daily-fixes §4 P6): repository identity, applicability and migration.

Every scenario uses real local git repositories in temporary directories: clones of a
local "server", worktrees, an orphan gh-pages branch, remote renames, forks with a
different remote, a shallow clone, a repository without a remote and one without
commits. Remote URLs name hosted projects but are never contacted (no network). Lessons
are synthetic test data; no provider, recorded capture or user data directory is used.
"""
from __future__ import annotations

import argparse
import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import statistics
import subprocess
import time
from types import SimpleNamespace

import pytest

from core import memory_cli as M
from core import repo_memory as R
from core.memory_backend import ExplicitStoreBackend
from core.records import BitemporalEnvelope, EvidenceClass, LessonRevision, RecordStatus, SourcePointer

slow = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: 1,000-commit repository benchmark")
ALICE = "https://github.com/Alice/Widget.git"


@pytest.fixture(autouse=True)
def _never_read_the_real_alias_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = (Path.home() / ".local" / "share" / "evoh").resolve()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    original = R._read_table

    def guarded(root: Path):
        assert Path(root).resolve() != real, "test resolved the real repository alias table"
        return original(root)

    monkeypatch.setattr(R, "_read_table", guarded)


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-c", "user.name=P6 Test", "-c", "user.email=p6@example.invalid",
                             "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", "-C", str(repo), *args],
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit(repo: Path, name: str, text: str | None = None) -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text((text or name) + "\n")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


def init_repo(path: Path, *, commits: int = 1) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    for i in range(commits):
        commit(path, f"file{i}.txt")
    return path


def make_server(tmp_path: Path) -> Path:
    """A bare 'hosted' repository with main (history) and an orphan gh-pages branch."""
    work = init_repo(tmp_path / "seed", commits=3)
    git(work, "switch", "-q", "--orphan", "gh-pages")  # starts with an empty index and tree
    commit(work, "index.html", "<html></html>")
    git(work, "switch", "-q", "main")
    server = tmp_path / "server.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(server))
    return server


def checkout(server: Path, dest: Path, url: str, *, branch: str | None = None, depth: int | None = None) -> Path:
    """Clone the local server, then name the hosted project as origin (as a GitHub clone would)."""
    args = ["clone", "-q", *(["--depth", str(depth)] if depth else []), *(["--branch", branch] if branch else []),
            ("file://" + str(server)) if depth else str(server), str(dest)]
    dest.parent.mkdir(parents=True, exist_ok=True)
    git(dest.parent, *args)
    git(dest, "remote", "set-url", "origin", url)
    return dest


def lesson(lesson_id: str, scope: str, *, valid_from: str | None = None, meta: dict[str, str] | None = None,
           cue: str = "run regression tests", procedure: str = "Use the local test runner.") -> LessonRevision:
    envelope = BitemporalEnvelope(lesson_id, "lesson_revision", scope, RecordStatus.ADMITTED, 1.0, valid_from, None,
                                  (SourcePointer("note:" + lesson_id, "operator_note", EvidenceClass.H),), "daily", "test/v1")
    return LessonRevision(envelope, cue, procedure, "test", "daily",
                          applicability=tuple(sorted({"daily_status": "active", **(meta or {})}.items())))


def admit(backend: ExplicitStoreBackend, item: LessonRevision) -> None:
    for pointer in item.envelope.sources:
        if not backend.store.has_pointer(pointer.pointer_id):
            backend.store.register_pointer(pointer.pointer_id, kind=pointer.kind, evidence_class=pointer.evidence_class)
    backend.store.admit_lesson(item, allow_duplicate_cue=True)


def tree_bytes(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()} if root.exists() else {}


def repo_data(repo: Path, data_root: Path, *, migrate: bool = True):
    from core.daily import RepoData

    return RepoData(repo, data_root, migrate=migrate)


def recalled(data, query: str = "regression", **kwargs) -> list[str]:
    from core.daily import memory_block

    return [item.item_id for item in memory_block(data, query, as_of_time=1e12, **kwargs)[1]]


# --------------------------------------------------------------------------------------------------
# H10: repository identity
# --------------------------------------------------------------------------------------------------


def test_clones_on_main_orphan_gh_pages_and_shallow_share_one_key(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    main = checkout(server, tmp_path / "main", ALICE)
    pages = checkout(server, tmp_path / "pages", "git@github.com:alice/widget.git", branch="gh-pages")
    shallow = checkout(server, tmp_path / "shallow", "https://github.com/alice/widget", depth=1)
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    keys = {repo_data(p, data_root).key for p in (main, pages, shallow)}
    assert len(keys) == 1  # the 12-16 scheme keyed by HEAD's root commit and split gh-pages off
    data = repo_data(main, data_root)
    admit(data.backend, lesson("les:main", data.scope, valid_from=git(main, "rev-parse", "HEAD")))
    assert recalled(repo_data(shallow, data_root)) == ["les:main"]
    # gh-pages has unrelated history: same memory, but the main-branch lesson does not apply there.
    assert recalled(repo_data(pages, data_root), other_branch="caveat") == []


def test_switching_branches_and_orphans_never_raises(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    a = checkout(server, tmp_path / "a", ALICE)
    b = checkout(server, tmp_path / "b", ALICE, branch="gh-pages")
    key = repo_data(a, data_root).key
    assert repo_data(b, data_root).key == key
    git(a, "switch", "-q", "gh-pages")
    git(b, "switch", "-q", "main")
    git(b, "switch", "-q", "--orphan", "scratch")  # unborn orphan branch
    for checkout_dir in (a, b):
        assert R.repository_data_layout(checkout_dir, data_root).key == key
        data = repo_data(checkout_dir, data_root)
        assert data.key == key and recalled(data) == []
    assert R.identity_receipts(data_root) == []


def test_remote_rename_does_not_raise_is_reported_and_reconcilable(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "widget", ALICE)
    first = repo_data(repo, data_root)
    admit(first.backend, lesson("les:kept", first.scope, valid_from=git(repo, "rev-parse", "HEAD")))
    git(repo, "remote", "rename", "origin", "upstream")  # renaming the remote's name: same identity
    assert repo_data(repo, data_root).key == first.key and repo_data(repo, data_root).identity_notices == ()
    git(repo, "remote", "rename", "upstream", "origin")
    git(repo, "remote", "set-url", "origin", "https://github.com/alice/widget-renamed.git")  # project renamed
    before = tree_bytes(data_root)
    layout = R.repository_data_layout(repo, data_root)
    assert layout.key != first.key and [n["kind"] for n in layout.notices] == ["remote_changed"]
    assert layout.notices[0]["previous_key"] == first.key and tree_bytes(data_root) == before
    moved = repo_data(repo, data_root)
    assert moved.key == layout.key and recalled(moved) == []
    admit(moved.backend, lesson("les:after-rename", moved.scope, cue="after regression tests"))
    status = M.memory_status(repo, data_root)
    assert [(r["kind"], r["status"]) for r in status["receipts"]] == [("remote_changed", "open")]
    assert {c["key"]: c["lessons"] for c in status["candidate_keys"]}[first.key] == 1
    summary = M.identity_summary(repo, data_root)
    assert summary["open_receipts"] == 1 and summary["notices"][0]["kind"] == "remote_changed"
    result = M.reconcile(repo, data_root, use=first.key, merge=[moved.key])
    assert not result["use"]["remote_follows"] and len(result["closed_receipts"]) == 1  # the new key holds data
    [merge] = result["merges"]
    assert len(merge["merged"]) == 1
    back = repo_data(repo, data_root)
    assert back.key == first.key and sorted(recalled(back)) == sorted(["les:kept", *merge["merged"]])
    assert back.backend.store.get_lesson(merge["merged"][0]).applicability_dict()["source_lesson_id"] == "les:after-rename"
    # Another checkout of the renamed project keeps the key that already holds its data.
    fresh = checkout(server, tmp_path / "fresh", "git@github.com:alice/widget-renamed.git")
    assert repo_data(fresh, data_root).key == moved.key


def test_remote_rename_before_any_new_data_lets_fresh_clones_follow(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "widget", ALICE)
    first = repo_data(repo, data_root)
    git(repo, "remote", "set-url", "origin", "https://github.com/alice/widget-renamed.git")
    assert repo_data(repo, data_root).key != first.key
    result = M.reconcile(repo, data_root, use=first.key)
    assert result["use"]["remote_follows"] and len(result["closed_receipts"]) == 1
    assert repo_data(repo, data_root).key == first.key
    # The renamed remote's key held no data, so fresh clones of the renamed project follow too.
    fresh = checkout(server, tmp_path / "fresh", "git@github.com:alice/widget-renamed.git")
    assert repo_data(fresh, data_root).key == first.key


def test_fork_cloned_at_alices_old_path_gets_its_own_key(tmp_path: Path) -> None:
    # P6-M1, the reviewer's repro: path and inode aliases never join a different remote identity.
    server, data_root = make_server(tmp_path), tmp_path / "data"
    alice = checkout(server, tmp_path / "work" / "widget", ALICE)
    alice_data = repo_data(alice, data_root)
    admit(alice_data.backend, lesson("les:alice", alice_data.scope, valid_from=git(alice, "rev-parse", "HEAD")))
    moved = tmp_path / "work" / "widget-alice"
    alice.rename(moved)
    bob = checkout(server, tmp_path / "work" / "widget", "https://github.com/bob/widget.git")
    git(bob, "remote", "add", "upstream", ALICE)
    bob_data = repo_data(bob, data_root)
    assert bob_data.key != alice_data.key and recalled(bob_data) == []
    assert [n["kind"] for n in bob_data.identity_notices] == ["remote_changed"]
    assert alice_data.key in {c["key"] for c in M.memory_status(bob, data_root)["candidate_keys"]}  # offered, not joined
    alice_again = repo_data(moved, data_root)
    assert alice_again.key == alice_data.key and recalled(alice_again) == ["les:alice"]
    # Forks with different remotes stay separate in both directions.
    assert repo_data(checkout(server, tmp_path / "alice-2", ALICE), data_root).key == alice_data.key


def test_repository_without_remote_or_commits(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    git(unborn, "init", "-q", "-b", "main")
    data = repo_data(unborn, data_root)
    assert recalled(data) == []
    commit(unborn, "first.txt")
    assert repo_data(unborn, data_root).key == data.key
    linked = tmp_path / "linked"
    git(unborn, "worktree", "add", "-q", "-b", "side", str(linked))
    assert repo_data(linked, data_root).key == data.key
    # Adding a first remote keeps the registration (nothing else claims that remote).
    git(unborn, "remote", "add", "origin", "https://gitlab.com/Team/Local.git")
    assert repo_data(unborn, data_root).key == data.key and repo_data(linked, data_root).key == data.key
    assert R.identity_receipts(data_root) == []
    assert M.memory_status(linked, data_root)["identity"]["basis"] == "remote"


def test_remote_registered_to_another_key_keeps_this_checkouts_registration(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    local = checkout(server, tmp_path / "local", ALICE)
    git(local, "remote", "remove", "origin")
    local_key = repo_data(local, data_root).key
    hosted_key = repo_data(checkout(server, tmp_path / "hosted", ALICE), data_root).key
    assert local_key != hosted_key
    git(local, "remote", "add", "origin", ALICE)  # now claims a remote another checkout registered
    data = repo_data(local, data_root)  # never raises
    assert data.key == local_key
    receipts = R.identity_receipts(data_root)
    assert [(r["kind"], r["chosen_key"], r["other_key"]) for r in receipts] == [("identity_conflict", local_key, hosted_key)]
    M.reconcile(local, data_root, use=hosted_key)
    assert repo_data(local, data_root).key == hosted_key
    assert [r["status"] for r in R.identity_receipts(data_root)] == ["resolved"]


def test_placeholder_git_directory_keeps_its_legacy_layout_and_writes_no_identity(tmp_path: Path) -> None:
    workspace, data_root = tmp_path / "workspace", tmp_path / "data"
    (workspace / ".git").mkdir(parents=True)  # e.g. a fixture or a broken checkout git cannot read
    data = repo_data(workspace, data_root)
    assert data.key == R.legacy_repo_key(workspace) and data.root == data_root / "repos" / data.key
    assert not (data_root / R.ALIAS_FILE).exists() and not (data_root / "repos").exists()


def test_unreadable_alias_table_never_breaks_the_read_path_and_is_kept(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "repo", ALICE)
    key = repo_data(repo, data_root).key
    (data_root / R.ALIAS_FILE).write_text("{not json")
    layout = R.repository_data_layout(repo, data_root)
    assert layout.key == key and [n["kind"] for n in layout.notices] == ["alias_table_unreadable"]
    assert repo_data(repo, data_root).key == key
    aside = list(data_root.glob(R.ALIAS_FILE + ".*.aside"))
    assert len(aside) == 1 and aside[0].read_text() == "{not json"


@pytest.mark.parametrize("left,right,same", [
    ("host.example:/srv/git/repo.git", "host.example:srv/git/repo.git", False),
    ("git@github.com:/Acme/Repo.git", "git@github.com:acme/repo", True),
    ("ssh://git@ssh.github.com:443/Acme/Repo.git", "https://token:x-oauth@github.com/acme/repo.git", True),
    ("https://GitLab.com/Group/Sub/Project.git", "git@gitlab.com:group/sub/project.git", True),
    ("https://example.invalid/Team/Repo.git", "https://example.invalid/team/repo.git", False),
])
def test_normalize_remote_forges_case_and_absolute_scp_paths(left: str, right: str, same: bool) -> None:
    assert (R.normalize_remote(left) == R.normalize_remote(right)) is same
    assert "token" not in R.normalize_remote(right) and "oauth" not in R.normalize_remote(right)


# --------------------------------------------------------------------------------------------------
# H9: one set of git facts per retrieval
# --------------------------------------------------------------------------------------------------


def _fast_history(repo: Path, commits: int) -> list[str]:
    stream = []
    for i in range(commits):
        stream.append(f"commit refs/heads/main\nmark :{i + 1}\ncommitter P6 <p6@example.invalid> {1700000000 + i} +0000\n"
                      f"data 2\nc\n{f'from :{i}' + chr(10) if i else ''}M 644 inline src/f{i % 40}.txt\ndata {len(str(i)) + 1}\n{i}\n")
    subprocess.run(["git", "-C", str(repo), "fast-import", "--quiet"], input="".join(stream), text=True, check=True)
    git(repo, "reset", "-q", "--hard", "main")
    return git(repo, "rev-list", "--reverse", "HEAD").split()


def _bulk_repo(tmp_path: Path, *, commits: int, lessons: int):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    history = _fast_history(repo, commits)
    (repo / "pyproject.toml").write_text("[project]\nname='bench'\n")
    git(repo, "add", "pyproject.toml")
    git(repo, "commit", "-q", "-m", "deps")
    git(repo, "switch", "-q", "-c", "feature")
    feature = [commit(repo, f"feature/f{i}.txt") for i in range(5)]
    git(repo, "switch", "-q", "main")
    data_root = tmp_path / "data"
    data = repo_data(repo, data_root)
    context = R.lesson_context(repo, data_root=data_root)
    for i in range(lessons):
        valid_from = feature[i % 5] if i % 10 == 0 else ("f" * 39 + str(i % 10)) if i % 10 == 1 else history[i % len(history)]
        admit(data.backend, lesson(f"les:{i:04d}", data.scope, valid_from=valid_from, meta=context,
                                   cue=f"regression tests topic{i}", procedure=f"Run the suite variant {i}."))
    return repo, data


def _count_git(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []
    original = R._git

    def counting(repo, *args, **kwargs):
        calls.append(args)
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(R, "_git", counting)
    return calls


def test_retrieval_git_calls_are_bounded_and_independent_of_lesson_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    counts = {}
    for n in (30, 120):
        repo, data = _bulk_repo(tmp_path / str(n), commits=60, lessons=n)
        calls = _count_git(monkeypatch)
        repository, _personal = R.retrieve_daily_memory(data, "regression tests", as_of_time=1e12, top_k=5)
        assert len(repository) == 5
        counts[n] = len(calls)
        monkeypatch.undo()
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    assert counts[30] == counts[120] <= 8, counts  # the 12-16 code ran about six calls per lesson


def test_worst_case_suppressed_branch_lessons_stay_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = init_repo(tmp_path / "repo")
    data = repo_data(repo, tmp_path / "data")
    git(repo, "switch", "-q", "-c", "feature")
    branch_commits = [commit(repo, f"f{i}.txt") for i in range(40)]
    git(repo, "switch", "-q", "main")
    for i in range(80):
        admit(data.backend, lesson(f"les:{i:03d}", data.scope, valid_from=branch_commits[i % 40], cue=f"regression {i}"))
    calls = _count_git(monkeypatch)
    repository, _ = R.retrieve_daily_memory(data, "regression", as_of_time=1e12, top_k=5, other_branch="suppress")
    assert repository == []
    assert len(calls) <= 4 + 3 * R.EXPENSIVE_COMMIT_LIMIT


@slow
def test_500_lessons_on_a_1000_commit_repository_retrieve_under_300ms(tmp_path: Path) -> None:
    from core.daily import memory_block

    repo, data = _bulk_repo(tmp_path, commits=1000, lessons=500)
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        text, items = memory_block(data, "regression tests", as_of_time=1e12, top_k=5, other_branch="caveat")
        timings.append(time.perf_counter() - started)
        assert len(items) == 5
    print(f"P6 H9 retrieval timings (s): {[round(t, 4) for t in timings]}")
    assert statistics.median(timings) < 0.3, timings


# --------------------------------------------------------------------------------------------------
# P6-M2: branch ancestry policy
# --------------------------------------------------------------------------------------------------


def test_squash_merged_feature_lesson_applies_on_main_and_policy_governs_other_branches(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", commits=2)
    data = repo_data(repo, tmp_path / "data")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, "src/parser.py", "def parse(): pass")
    tip = commit(repo, "tests/test_parser.py", "def test_parse(): pass")
    git(repo, "switch", "-q", "-c", "open-feature", "main")
    open_tip = commit(repo, "src/other.py", "x = 1")
    git(repo, "switch", "-q", "main")
    commit(repo, "docs.txt", "main moved on")
    admit(data.backend, lesson("les:squashed", data.scope, valid_from=tip, cue="parser regression tests"))
    admit(data.backend, lesson("les:open", data.scope, valid_from=open_tip, cue="other regression tests"))
    git(repo, "switch", "-q", "--orphan", "pages")
    orphan_tip = commit(repo, "index.html", "pages")
    git(repo, "switch", "-q", "main")
    admit(data.backend, lesson("les:orphan", data.scope, valid_from=orphan_tip, cue="pages regression tests"))
    assert R.memory_applicability(repo, data.backend.store.get_lesson("les:squashed"), other_branch="suppress").ancestry == "other_branch"
    git(repo, "merge", "-q", "--squash", "feature")
    git(repo, "commit", "-q", "-m", "Squash-merge feature")
    git(repo, "branch", "-D", "feature")  # the usual cleanup; the lesson's commit is now unreachable
    squashed = R.memory_applicability(repo, data.backend.store.get_lesson("les:squashed"), other_branch="suppress")
    assert squashed and squashed.ancestry == "merged" and squashed.caveats == () and squashed.rank_multiplier == 1
    from core.daily import memory_block

    text, items = memory_block(data, "regression", as_of_time=1e12, other_branch="caveat")
    assert [i.item_id for i in items] == ["les:squashed", "les:open"]
    assert "parser regression tests: Use the local test runner.\n" in text + "\n"
    assert "[les:open] other regression tests: Use the local test runner. [learned on another branch]" in text
    assert recalled(data, other_branch="suppress") == ["les:squashed"]
    # Default policy (no explicit setting) is caveat.
    assert [i.item_id for i in R.retrieve_daily_memory(data, "regression", as_of_time=1e12)[0]] == ["les:squashed", "les:open"]


def test_sidecar_reads_memory_other_branch_setting(tmp_path: Path) -> None:
    from core.sidecar import SidecarApp

    results = {}
    for policy in ("caveat", "suppress"):
        repo = init_repo(tmp_path / policy / "repo")
        git(repo, "switch", "-q", "-c", "feature")
        branch = commit(repo, "feature.txt")
        git(repo, "switch", "-q", "main")
        commit(repo, "main.txt")
        (repo / ".evoh").mkdir()
        (repo / ".evoh" / "config.toml").write_text(f'[daily]\nprofile="evoh-memory"\ncapture=false\nother_branch="{policy}"\n')
        data_root = tmp_path / policy / "data"
        data = repo_data(repo, data_root)
        admit(data.backend, lesson("les:branch", data.scope, valid_from=branch, cue="flaky regression tests"))
        app = SidecarApp(directory=repo, data_root=data_root, secret_path=tmp_path / policy / "secret", clock=lambda: 1e12,
                         distill_model="evoh-mock/mock-model")
        try:
            assert getattr(app.config, "memory_other_branch", "caveat") == policy
            app.handle("session.open", {"sessionID": "s"})
            rendered = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": "flaky regression tests"})
        finally:
            for name in ("_foreground_stop",):
                stop = getattr(app, name, None)
                if stop is not None:
                    stop.set()
        results[policy] = "\n".join(b["text"] for b in rendered["blocks"] if b["key"] == "evoh.memory")
    assert "[les:branch]" in results["caveat"] and "[learned on another branch]" in results["caveat"]
    assert "[les:branch]" not in results["suppress"]


# --------------------------------------------------------------------------------------------------
# P6-M3, P6-M4, P6-L5: migration conflicts, reset and stored splits
# --------------------------------------------------------------------------------------------------


def _legacy_pair(tmp_path: Path):
    """Two clones that each had pre-12-16 path-keyed memory (one becomes a conflict snapshot)."""
    server, data_root = make_server(tmp_path), tmp_path / "data"
    first = checkout(server, tmp_path / "first", ALICE)
    second = checkout(server, tmp_path / "second", ALICE)
    for i, repo in enumerate((first, second)):
        old_key = R.legacy_repo_key(repo)
        backend = ExplicitStoreBackend(data_root / "repos" / old_key / "memory")
        admit(backend, lesson(f"les:legacy-{i}", f"daily/{old_key}", cue=f"legacy{i} regression tests",
                              procedure=f"Procedure from clone {i}.", meta={"session_id": f"old-{i}"}))
        admit(backend, lesson(f"les:pending-{i}", f"daily/{old_key}", cue=f"pending{i} regression tests",
                              meta={"daily_status": "pending"}))
    return server, data_root, first, second


def test_conflict_snapshot_lessons_are_listed_and_merged_with_provenance(tmp_path: Path) -> None:
    _server, data_root, first, second = _legacy_pair(tmp_path)
    repo_data(first, data_root)
    data = repo_data(second, data_root)
    assert len(data.conflicts) == 1 and recalled(data) == ["les:legacy-0"]
    snapshot_before = tree_bytes(data.conflicts[0])
    listing = M.reconcile(second, data_root)
    [snapshot] = listing["conflict_snapshots"]
    assert {l["id"]: l["daily_status"] for l in snapshot["lessons"]} == {"les:legacy-1": "active", "les:pending-1": "pending"}
    assert any("--merge" in s for s in listing["suggestions"])
    result = M.reconcile(second, data_root, merge=[snapshot["id"][:12]])
    [merge] = result["merges"]
    assert len(merge["merged"]) == 2 and merge["duplicates"] == []
    data = repo_data(second, data_root)
    merged = [data.backend.store.get_lesson(i) for i in merge["merged"]]
    by_source = {m.applicability_dict()["source_lesson_id"]: m for m in merged}
    active = by_source["les:legacy-1"]
    assert data.conflicts == () and set(recalled(data)) == {"les:legacy-0", active.envelope.id}
    meta = active.applicability_dict()
    assert meta["reconciled_from"] == f"migration_conflict:{snapshot['id']}" and meta["repository_key"] == data.key
    assert meta["source_scope"] == f"daily/{R.legacy_repo_key(second)}" and active.envelope.scope == data.scope
    assert by_source["les:pending-1"].applicability_dict()["daily_status"] == "pending"
    assert tree_bytes(Path(snapshot["path"])) == snapshot_before  # the snapshot itself is never modified
    again = M.reconcile(second, data_root, merge=["all"])
    assert again["merges"] == []  # nothing unmerged remains; merging is idempotent


def test_reset_deletes_legacy_copies_and_conflict_snapshots_and_reports_them(tmp_path: Path) -> None:
    from core.daily import reset

    _server, data_root, first, second = _legacy_pair(tmp_path)
    unrelated = init_repo(tmp_path / "unrelated")
    unrelated_old = data_root / "repos" / R.legacy_repo_key(unrelated)
    admit(ExplicitStoreBackend(unrelated_old / "memory"), lesson("les:unrelated", f"daily/{unrelated_old.name}"))
    unrelated_before = tree_bytes(unrelated_old)
    repo_data(first, data_root)
    data = repo_data(second, data_root)
    legacy_dirs = [data_root / "repos" / R.legacy_repo_key(p) for p in (first, second)]
    conflict = data.conflicts[0]
    assert all(p.is_dir() for p in (*legacy_dirs, conflict))
    export = tmp_path / "export" / "memory.tar.gz"
    result = reset(second, data_root=data_root, export=export)
    assert result["deleted"] and sorted(result["deleted_legacy_copies"]) == sorted(map(str, legacy_dirs))
    assert result["deleted_conflict_snapshots"] == [str(conflict)] and result["deleted_migration_receipts"] == 2
    assert len(result["exported_extra"]) == 3 and all(Path(p).is_file() for p in result["exported_extra"])
    assert not any(p.exists() for p in (*legacy_dirs, conflict, data.root))
    assert list((data_root / "daily" / "migrations").glob("*.json")) == []
    assert tree_bytes(unrelated_old) == unrelated_before
    after = repo_data(first, data_root)
    assert after.conflicts == () and recalled(after) == []
    assert recalled(repo_data(second, data_root)) == []


def test_session_spanning_a_conflict_migration_keeps_its_stored_split(tmp_path: Path) -> None:
    from core.daily import capture_session, capture_split
    from core.records import SplitKind

    server, data_root = make_server(tmp_path), tmp_path / "data"
    first = checkout(server, tmp_path / "first", ALICE)
    second = checkout(server, tmp_path / "second", ALICE)
    secret = b"p6-test-secret"
    first_old = data_root / "repos" / R.legacy_repo_key(first)
    (first_old / "memory").mkdir(parents=True)
    (first_old / "splits.jsonl").write_text(json.dumps({"session_id": "unrelated", "split": "DEV"}) + "\n")
    key = R.repository_identity(second, data_root=data_root).key
    recomputed = capture_split(secret, key, "sess-1").value
    stored = next(s.value for s in (SplitKind.HOLDOUT, SplitKind.DEV, SplitKind.VAULT) if s.value != recomputed)
    second_old = data_root / "repos" / R.legacy_repo_key(second)
    second_old.mkdir(parents=True)
    (second_old / "splits.jsonl").write_text(json.dumps({"session_id": "sess-1", "split": stored, "block": "2026-W50",
                                                         "at": 1.0, "method": "keyed-uniform-v1"}) + "\n")
    repo_data(first, data_root)
    data = repo_data(second, data_root)
    assert data.key == key and len(data.conflicts) == 1  # the stored row is now only in the conflict snapshot
    result = capture_session(data, "sess-1", {"messages": [], "events": []}, reason="test", secret=secret,
                             redactor=lambda value: SimpleNamespace(ok=True, value=value, report={}))
    assert result.stored and result.split == stored != recomputed
    assert data.split_of("sess-1")["split"] == stored  # pinned in the canonical store from now on


def test_memory_rollback_and_resume_through_the_cli_api(tmp_path: Path) -> None:
    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "repo", ALICE)
    old = data_root / "repos" / R.legacy_repo_key(repo)
    admit(ExplicitStoreBackend(old / "memory"), lesson("les:old", f"daily/{old.name}"))
    migrated = repo_data(repo, data_root)
    admit(migrated.backend, lesson("les:new", migrated.scope, cue="new regression tests"))
    back = M.rollback(repo, data_root)
    assert back["rolled_back"] and back["key"] == old.name and recalled(repo_data(repo, data_root)) == ["les:old"]
    assert M.memory_status(repo, data_root)["rolled_back"] is True
    resumed = M.rollback(repo, data_root, resume=True)
    assert not resumed["rolled_back"] and sorted(recalled(repo_data(repo, data_root))) == ["les:new", "les:old"]


# --------------------------------------------------------------------------------------------------
# P6-L2, P6-L3, nits
# --------------------------------------------------------------------------------------------------


def test_personal_lessons_follow_the_live_repository_language(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    source = init_repo(tmp_path / "source")
    for lesson_id, meta in (("les:py", {"language": "python"}), ("les:stream-py", {"source_scope": "evoh/exec/python"}),
                            ("les:any", {})):
        R.promote_personal_lesson(source, lesson(lesson_id, "daily/source", meta=meta, cue=f"{lesson_id} regression tests"),
                                  data_root, operator_confirmed=True, record_time=2)
    python_repo, node_repo, plain_repo = (init_repo(tmp_path / n) for n in ("py", "node", "plain"))
    (python_repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    (node_repo / "package.json").write_text("{}\n")

    def sources(repo: Path, **kwargs) -> set[str]:
        items = R.retrieve_personal(repo, "regression tests", data_root, as_of_time=10, top_k=5, **kwargs)
        promoted = ExplicitStoreBackend(R.personal_data_root(data_root), readonly=True).store
        return {promoted.get_lesson(i.item_id).applicability_dict()["source_lesson_id"] for i in items}

    assert sources(python_repo) == {"les:py", "les:stream-py", "les:any"}
    assert sources(node_repo) == sources(plain_repo) == {"les:any"}
    assert sources(plain_repo, language="python") == {"les:py", "les:stream-py", "les:any"}


def test_repository_fsmonitor_hook_never_runs(tmp_path: Path) -> None:
    marker = tmp_path / "fsmonitor-ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho ran >> {marker}\nprintf '\\0'\n")
    hook.chmod(0o755)
    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "repo", ALICE)
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    git(repo, "config", "core.fsmonitor", str(hook))
    data = repo_data(repo, data_root)
    admit(data.backend, lesson("les:x", data.scope, valid_from=git(repo, "rev-parse", "HEAD"),
                               meta=R.lesson_context(repo, data_root=data_root)))
    recalled(data)
    R.repository_identity(repo, data_root=data_root)
    assert not marker.exists()  # 12-16: `git ls-files` for the dependency fingerprint ran the hook
    M.memory_status(repo, data_root)
    assert not marker.exists()


def test_daily_status_does_not_migrate_and_reports_identity(tmp_path: Path) -> None:
    from core.daily_cli import _cmd_status

    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "repo", ALICE)
    old = data_root / "repos" / R.legacy_repo_key(repo)
    admit(ExplicitStoreBackend(old / "memory"), lesson("les:old", f"daily/{old.name}"))
    before = tree_bytes(data_root)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert _cmd_status(argparse.Namespace(repo=str(repo), data_root=str(data_root), session=None)) == 0
    report = json.loads(out.getvalue())
    assert tree_bytes(data_root) == before and not (data_root / R.ALIAS_FILE).exists()
    assert report["memory_identity"]["key"] == R.repository_identity(repo, data_root=data_root).key
    assert report["memory_identity"]["basis"] == "remote"


def test_memory_commands_are_registered_and_writes_need_a_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.daily_cli import add_daily_commands

    server, data_root = make_server(tmp_path), tmp_path / "data"
    repo = checkout(server, tmp_path / "repo", ALICE)
    key = repo_data(repo, data_root).key
    parser = argparse.ArgumentParser()
    add_daily_commands(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(["daily", "memory", "status", "--repo", str(repo), "--data-root", str(data_root)])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert args.func(args) == 0
    assert json.loads(out.getvalue())["key"] == key
    before = tree_bytes(data_root)
    monkeypatch.setattr("sys.stdin", io.StringIO("reconcile\n"))  # piped input is not a terminal
    for argv in (["reconcile", "--use", key], ["rollback"], ["reconcile", "--dismiss", "all"]):
        args = parser.parse_args(["daily", "memory", *argv, "--repo", str(repo), "--data-root", str(data_root)])
        with pytest.raises(SystemExit, match="interactive terminal"):
            args.func(args)
    assert tree_bytes(data_root) == before
