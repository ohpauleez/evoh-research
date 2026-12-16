"""B3 boundary scenarios: real local git operations, opaque migration, zero spend.

The snapshots below are synthetic test data, not recorded research captures.
No provider, network operation, held-out bundle, or production data is used.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import multiprocessing
from pathlib import Path
import stat
import subprocess

import pytest

from core.memory_backend import ExplicitStoreBackend, MemoryItem
from core.records import BitemporalEnvelope, EvidenceClass, LessonRevision, RecordStatus, SourcePointer
from core import repo_memory as R


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-c", "user.name=B3 Test", "-c", "user.email=b3@example.invalid",
                             "-c", "commit.gpgsign=false", "-C", str(repo), *args],
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


def init_repo(path: Path) -> Path:
    path.mkdir()
    git(path, "init", "-b", "main")
    (path / "readme.txt").write_text(f"repository {path.name}\n")
    git(path, "add", ".")
    git(path, "commit", "-m", "root")
    return path


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name + "\n")
    git(repo, "add", name)
    git(repo, "commit", "-m", name)
    return git(repo, "rev-parse", "HEAD")


def clone(source: Path, target: Path) -> Path:
    git(target.parent, "clone", "--no-hardlinks", str(source), str(target))
    return target


def tree_bytes(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def lesson(lesson_id: str, scope: str, *, valid_from: str | None = None,
           meta: dict[str, str] | None = None, cue: str = "run regression tests", procedure: str = "Use the local test runner.") -> LessonRevision:
    envelope = BitemporalEnvelope(lesson_id, "lesson_revision", scope, RecordStatus.ADMITTED, 1.0, valid_from, None,
                                  (SourcePointer("note:" + lesson_id, "operator_note", EvidenceClass.H),), "daily", "test/v1")
    return LessonRevision(envelope, cue, procedure, "test", "daily",
                          applicability=tuple(sorted({"daily_status": "active", **(meta or {})}.items())))


def admit(backend: ExplicitStoreBackend, item: LessonRevision) -> None:
    for pointer in item.envelope.sources:
        backend.store.register_pointer(pointer.pointer_id, kind=pointer.kind, evidence_class=pointer.evidence_class)
    backend.store.admit_lesson(item)


def migrate_in_process(args: tuple[Path, Path]) -> str:
    return R.migrate_path_data(*args).key


@pytest.fixture(autouse=True)
def _never_read_the_real_alias_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Identity tests pass data_root; a default lookup must never reach ~/.local/share/evoh."""
    real = (Path.home() / ".local" / "share" / "evoh").resolve()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    original = R._read_table

    def guarded(root: Path):
        assert Path(root).resolve() != real, "test resolved the real repository alias table"
        return original(root)

    monkeypatch.setattr(R, "_read_table", guarded)


@pytest.mark.parametrize("remote", [
    "https://operator:very-secret-password@EXAMPLE.invalid/team/repo.git?token=private#fragment",
    "ssh://git@Example.invalid:22/team/repo.git/",
    "git@example.invalid:team/repo.git",
    "https://example.invalid/team/repo/",
])
def test_normalized_remote_is_transport_and_credential_independent(remote: str) -> None:
    assert R.normalize_remote(remote) == "remote:example.invalid/team/repo"


def test_clones_worktrees_and_moves_share_identity_and_memory(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "source")
    data = tmp_path / "data"
    first = R.migrate_path_data(repo, data)
    copied_repo = clone(repo, tmp_path / "clone")
    worktree = tmp_path / "worktree"
    git(repo, "worktree", "add", "-b", "feature", str(worktree))
    assert R.repository_identity(repo, data_root=data).key == R.repository_identity(copied_repo, data_root=data).key
    assert R.repository_identity(worktree, data_root=data).key == first.key
    backend = ExplicitStoreBackend(first.root / "memory")
    admit(backend, lesson("les:shared", f"daily/{first.key}", valid_from=git(repo, "rev-parse", "HEAD")))
    for checkout in (copied_repo, worktree):
        result = R.migrate_path_data(checkout, data)
        assert result.root == first.root
        shared = ExplicitStoreBackend(result.read_sources[0].root, readonly=True)
        assert [m.item_id for m in R.retrieve_applicable(checkout, shared, "regression", scopes=result.read_sources[0].scopes,
                                                       as_of_time=10.0, data_root=data)] == ["les:shared"]
    # Moving the remote-backed clone is path independent even without aliases.
    moved = tmp_path / "renamed-clone"
    copied_repo.rename(moved)
    assert R.migrate_path_data(moved, data).root == first.root


def test_no_remote_move_uses_common_directory_inode_alias(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "before")
    data = tmp_path / "data"
    first = R.migrate_path_data(repo, data)
    moved = tmp_path / "after"
    repo.rename(moved)
    assert R.migrate_path_data(moved, data).key == first.key
    assert R.repository_identity(moved, data_root=data).key == first.key


def test_unborn_repository_keeps_first_registration_after_first_commit(tmp_path: Path) -> None:
    repo, data = tmp_path / "repo", tmp_path / "data"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    first = R.migrate_path_data(repo, data)
    commit(repo, "initial.txt")
    assert R.migrate_path_data(repo, data).key == first.key


def test_orphan_branch_stays_in_repository_but_suppresses_original_branch_lesson(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    original = lesson("les:original-branch", "daily/test", valid_from=git(repo, "rev-parse", "HEAD"))
    first = R.migrate_path_data(repo, data)
    git(repo, "checkout", "--orphan", "unrelated")
    commit(repo, "orphan.txt")
    assert R.migrate_path_data(repo, data).key == first.key
    assert not R.memory_applicability(repo, original, data_root=data)


def test_clone_of_moved_no_remote_checkout_finds_prior_alias(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "before")
    data = tmp_path / "data"
    first = R.migrate_path_data(repo, data)
    moved = tmp_path / "after"
    repo.rename(moved)
    copied = clone(moved, tmp_path / "new-clone")
    assert R.migrate_path_data(copied, data).key == first.key


def test_local_clone_resolves_hosted_upstream_without_contacting_it(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "upstream")
    git(repo, "remote", "add", "origin", "https://alice:private-token@example.invalid/acme/repo.git?key=private-query")
    copied = clone(repo, tmp_path / "copied")
    data = tmp_path / "data"
    first, second = R.migrate_path_data(repo, data), R.migrate_path_data(copied, data)
    assert first.key == second.key
    table_path = data / R.ALIAS_FILE
    table = table_path.read_text()
    for forbidden in ("alice", "private-token", "private-query", "example.invalid", str(repo), str(copied)):
        assert forbidden not in table
    assert stat.S_IMODE(table_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    # Changing authentication and protocol does not create another memory.
    git(repo, "remote", "set-url", "origin", "git@example.invalid:acme/repo.git")
    assert R.repository_identity(repo, data_root=data).key == first.key


def test_identity_follows_the_remote_and_keeps_forks_separate(tmp_path: Path) -> None:
    data = tmp_path / "data"
    a, b = init_repo(tmp_path / "a"), init_repo(tmp_path / "b")
    url = "https://example.invalid/repo.git"
    git(a, "remote", "add", "origin", url)
    git(b, "remote", "add", "origin", url)
    # v2: the remote is the identity; root commits are only a recorded check.
    first = R.migrate_path_data(a, data)
    assert R.repository_identity(b, data_root=data).key == first.key
    second = R.migrate_path_data(b, data)
    assert second.key == first.key and any(n["kind"] == "history_mismatch" for n in second.notices)
    fork = clone(a, tmp_path / "fork")
    git(fork, "remote", "set-url", "origin", "https://example.invalid/different-fork.git")
    assert R.repository_identity(fork, data_root=data).key != first.key
    # Inner working directories refer to the same git identity.
    nested = a / "nested"
    nested.mkdir()
    assert R.repository_identity(nested, data_root=data).key == first.key


def test_non_git_fallback_and_legacy_key_compatibility(tmp_path: Path) -> None:
    repo = tmp_path / "plain repo"
    repo.mkdir()
    expected = "plain_repo-" + hashlib.sha256(str(repo.resolve()).encode()).hexdigest()[:12]
    assert R.legacy_repo_key(repo) == expected
    assert not R.repository_identity(repo, data_root=tmp_path / "data").is_git
    assert R.migrate_path_data(repo, tmp_path / "data").key.startswith("path-")


def test_legacy_migration_preserves_every_byte_and_old_scope(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    key = R.legacy_repo_key(repo)
    old = data / "repos" / key
    original = ExplicitStoreBackend(old / "memory")
    admit(original, lesson("les:legacy", f"daily/{key}"))
    (old / "captures" / "synthetic-session").mkdir(parents=True)
    (old / "captures" / "synthetic-session" / "rev-1.json.xz").write_bytes(b"synthetic opaque archive\x00\xff")
    (old / "splits.jsonl").write_bytes(b'{"session_id":"synthetic-session","split":"DEV"}\n')
    (old / "empty-directory").mkdir()
    before = tree_bytes(old)
    result = R.migrate_path_data(repo, data)
    assert result.copied and not result.conflicts
    assert result.root != old and tree_bytes(old) == before == tree_bytes(result.root)
    assert (result.root / "empty-directory").is_dir()
    assert f"daily/{key}" in result.read_sources[0].scopes
    backend = ExplicitStoreBackend(result.root / "memory", readonly=True)
    assert backend.store.verify_integrity()["ok"]
    assert [m.item_id for m in R.retrieve_applicable(repo, backend, "regression", scopes=result.read_sources[0].scopes,
                                                   as_of_time=10.0, data_root=data)] == ["les:legacy"]
    for path in result.root.rglob("*"):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
        if path.is_file():
            assert path.stat().st_ino != (old / path.relative_to(result.root)).stat().st_ino
    again = R.migrate_path_data(repo, data)
    assert not again.copied and again.read_sources == result.read_sources
    assert tree_bytes(old) == before == tree_bytes(result.root)


def test_conflicting_clone_stores_are_copied_separately_never_merged(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    copied = clone(repo, tmp_path / "clone")
    old_roots = [data / "repos" / R.legacy_repo_key(p) for p in (repo, copied)]
    for i, old in enumerate(old_roots):
        store = ExplicitStoreBackend(old / "memory")
        # Deliberately conflicting immutable record ids and pointer registries.
        admit(store, lesson("les:collision", f"daily/{old.name}", procedure=f"Local procedure number {i}."))
        (old / "ledger.jsonl").write_text(json.dumps({"usd": i}) + "\n")
    before = [tree_bytes(p) for p in old_roots]
    first = R.migrate_path_data(repo, data)
    first_bytes = tree_bytes(first.root)
    second = R.migrate_path_data(copied, data)
    assert first.key == second.key and len(second.conflicts) == 1
    assert tree_bytes(first.root) == first_bytes == before[0]
    assert tree_bytes(second.conflicts[0]) == before[1]
    assert [tree_bytes(p) for p in old_roots] == before
    assert len(second.read_sources) == 2 and second.read_sources[1].conflict
    assert R.migrate_path_data(copied, data).conflicts == second.conflicts
    # The source checkout also learns about the second read-only source.
    assert R.migrate_path_data(repo, data).read_sources == second.read_sources


def test_rollback_routes_to_original_but_preserves_new_canonical_writes(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    old = data / "repos" / R.legacy_repo_key(repo)
    old.mkdir(parents=True)
    (old / "ledger.jsonl").write_text("old data\n")
    migrated = R.migrate_path_data(repo, data)
    (migrated.root / "new-record.json").write_text('{"new": true}')
    original, canonical = tree_bytes(old), tree_bytes(migrated.root)
    reversed_ = R.rollback_path_migration(repo, data)
    assert reversed_.rolled_back and reversed_.root == old
    assert R.migrate_path_data(repo, data).root == old
    assert tree_bytes(old) == original and tree_bytes(migrated.root) == canonical
    assert R.migrate_path_data(repo, data, resume=True).root == migrated.root
    assert tree_bytes(old) == original and tree_bytes(migrated.root) == canonical


def test_moved_checkout_can_reverse_its_original_path_migration(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "before"), tmp_path / "data"
    old = data / "repos" / R.legacy_repo_key(repo)
    old.mkdir(parents=True)
    (old / "row.json").write_text('{"original": true}')
    migrated = R.migrate_path_data(repo, data)
    moved = tmp_path / "after"
    repo.rename(moved)
    rollback = R.rollback_path_migration(moved, data)
    assert rollback.root == old and rollback.rolled_back
    assert R.migrate_path_data(moved, data, resume=True).root == migrated.root


def test_empty_canonical_directory_does_not_turn_first_legacy_copy_into_conflict(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    copied = clone(repo, tmp_path / "clone")
    first = R.migrate_path_data(copied, data)
    assert not list(first.root.iterdir())
    old = data / "repos" / R.legacy_repo_key(repo)
    old.mkdir(parents=True)
    (old / "row.json").write_text('{"original": true}')
    second = R.migrate_path_data(repo, data)
    assert second.copied and not second.conflicts and second.key == first.key
    assert tree_bytes(second.root) == tree_bytes(old)


def test_interrupted_publication_recovers_without_overwrite_or_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    old = data / "repos" / R.legacy_repo_key(repo)
    old.mkdir(parents=True)
    (old / "row.json").write_text('{"original": true}')
    real_write = R._write_json

    def fail_completion(path: Path, value: object) -> None:
        if path.parent.name == "migrations" and isinstance(value, dict) and value.get("phase") == "done":
            raise OSError("synthetic power loss after atomic copy publication")
        real_write(path, value)

    monkeypatch.setattr(R, "_write_json", fail_completion)
    with pytest.raises(OSError, match="synthetic power loss"):
        R.migrate_path_data(repo, data)
    destination = data / "repos" / R.repository_identity(repo, data_root=data).key
    assert tree_bytes(destination) == tree_bytes(old)
    # A new write must not be overwritten when an intent is recovered.
    (destination / "new.json").write_text('{"new": true}')
    before = tree_bytes(destination)
    monkeypatch.setattr(R, "_write_json", real_write)
    recovered = R.migrate_path_data(repo, data)
    assert not recovered.copied and not recovered.conflicts and tree_bytes(recovered.root) == before
    assert json.loads(recovered.receipt.read_text())["phase"] == "done"


def test_parallel_first_use_has_one_copy_and_no_lost_aliases(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    copied = clone(repo, tmp_path / "clone")
    old = data / "repos" / R.legacy_repo_key(repo)
    old.mkdir(parents=True)
    (old / "row.json").write_text('{"synthetic": true}')
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda p: R.migrate_path_data(p, data), [repo, repo, copied, copied]))
    assert len({r.key for r in results}) == 1
    assert sum(r.copied for r in results) == 1
    assert all(not r.conflicts for r in results)


def test_process_lock_preserves_competing_store_copies(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    copied = clone(repo, tmp_path / "clone")
    originals = []
    for i, checkout in enumerate((repo, copied)):
        old = data / "repos" / R.legacy_repo_key(checkout)
        old.mkdir(parents=True)
        (old / "same-file.json").write_text(json.dumps({"source": i}))
        originals.append((old, tree_bytes(old)))
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn")) as executor:
        keys = list(executor.map(migrate_in_process, [(repo, data), (copied, data)] * 2))
    assert len(set(keys)) == 1
    result = R.migrate_path_data(repo, data)
    assert len(result.conflicts) == 1
    all_copies = [tree_bytes(result.root), tree_bytes(result.conflicts[0])]
    assert all(tree_bytes(old) == before and before in all_copies for old, before in originals)


def test_conflicting_alias_table_keeps_registration_and_writes_receipt(tmp_path: Path) -> None:
    # H10: a remote identity registered to another key never raises on the read path.
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    first = R.migrate_path_data(repo, data)
    identity = R.repository_identity(repo, data_root=data)
    path = data / R.ALIAS_FILE
    table = json.loads(path.read_text())
    table["identities"][identity.locator_digest] = "git-" + "f" * 24
    path.write_text(json.dumps(table))
    before = tree_bytes(data)
    readonly = R.repository_data_layout(repo, data)
    assert readonly.key == first.key and [n["kind"] for n in readonly.notices] == ["identity_conflict"]
    assert tree_bytes(data) == before  # the read path reports but writes nothing
    again = R.migrate_path_data(repo, data)
    assert again.key == first.key and again.root == first.root
    receipts = R.identity_receipts(data)
    assert [(r["kind"], r["status"], r["chosen_key"], r["other_key"]) for r in receipts] == [
        ("identity_conflict", "open", first.key, "git-" + "f" * 24)]
    assert R.migrate_path_data(repo, data).key == first.key and len(R.identity_receipts(data)) == 1


def test_symlink_migration_refuses_without_reading_or_modifying_target(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    old = data / "repos" / R.legacy_repo_key(repo)
    old.mkdir(parents=True)
    external = tmp_path / "secret"
    external.write_text("never copy me")
    (old / "linked").symlink_to(external)
    with pytest.raises(ValueError, match="symlink"):
        R.migrate_path_data(repo, data)
    assert external.read_text() == "never copy me" and (old / "linked").is_symlink()
    assert not (data / "repos" / R.repository_identity(repo, data_root=data).key).exists()


def test_divergent_branch_ancestry_suppression_caveat_and_merge(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    root = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-c", "feature")
    feature = commit(repo, "feature.txt")
    item = lesson("les:branch", "daily/test", valid_from=feature)
    assert R.memory_applicability(repo, item, other_branch="suppress").applicable
    git(repo, "switch", "main")
    commit(repo, "main.txt")
    suppressed = R.memory_applicability(repo, item, other_branch="suppress")
    assert not suppressed and suppressed.ancestry == "other_branch"
    caveated = R.memory_applicability(repo, item.to_dict())  # caveat is the default policy (P6-M2)
    assert caveated and caveated.rank_multiplier < 1 and "other branch" in caveated.caveats
    assert R.memory_applicability(repo, {"valid_from_commit": root}, other_branch="suppress")
    git(repo, "merge", "--no-edit", "feature")
    assert R.memory_applicability(repo, item, other_branch="suppress")
    expired = replace(item, envelope=replace(item.envelope, valid_until_commit=feature))
    assert not R.memory_applicability(repo, expired)


@pytest.mark.parametrize("commit_id", ["f" * 40, "--help", "HEAD; touch /tmp/no", "feature~1"])
def test_unavailable_or_untrusted_commit_is_not_proof_of_applicability(tmp_path: Path, commit_id: str) -> None:
    repo = init_repo(tmp_path / "repo")
    assert not R.memory_applicability(repo, {"valid_from_commit": commit_id}, other_branch="suppress")
    check = R.memory_applicability(repo, {"valid_from_commit": commit_id}, other_branch="caveat")
    assert check and "branch ancestry unavailable" in check.caveats and check.ancestry == "unknown"


def test_dependency_fingerprint_dirty_nested_manifests_and_rank_discount(tmp_path: Path) -> None:
    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    (repo / "pyproject.toml").write_text("[project]\nname='repo'\n")
    (repo / "packages").mkdir()
    (repo / "packages" / "package-lock.json").write_text('{"version": 1}')
    git(repo, "add", ".")
    git(repo, "commit", "-m", "dependencies")
    other = clone(repo, tmp_path / "clone")
    context = R.lesson_context(repo, data_root=data)
    before = context["dependency_fingerprint"]
    assert R.dependency_fingerprint(other) == before
    item = lesson("les:dependencies", "daily/test", meta=context)
    scoped = lesson("les:packages", "daily/test", meta=context, procedure="Run npm ci inside packages/ first.")
    assert R.memory_applicability(other, item, data_root=data).rank_multiplier == 1
    unrelated = init_repo(tmp_path / "unrelated")
    assert not R.memory_applicability(unrelated, item, data_root=data)
    (repo / ".env").write_text("PASSWORD=do-not-hash")
    (repo / "readme.txt").write_text("unrelated source edit")
    assert R.dependency_fingerprint(repo) == before
    (repo / "packages" / "package-lock.json").write_text('{"version": 2}')
    # P6-L4: a nested manifest change discounts only lessons whose scope overlaps that subtree.
    assert R.memory_applicability(repo, item, data_root=data).rank_multiplier == 1
    changed = R.memory_applicability(repo, scoped, data_root=data)
    assert changed and changed.dependency_changed and changed.rank_multiplier == R.DEPENDENCY_DISCOUNT
    (repo / "requirements-dev.txt").write_text("pytest==8.3.0\n")
    assert R.dependency_fingerprint(repo) != R.dependency_fingerprint(other)
    root_change = R.memory_applicability(repo, item, data_root=data)  # a root manifest governs every lesson
    assert root_change.dependency_changed and root_change.rank_multiplier == R.DEPENDENCY_DISCOUNT
    # Dependency-manager installed trees and external symlinks do not contaminate the hash.
    current = R.dependency_fingerprint(repo)
    (repo / "node_modules" / "thing").mkdir(parents=True)
    (repo / "node_modules" / "thing" / "package.json").write_text("ignored")
    (repo / "Cargo.toml").symlink_to(tmp_path / "absent-secret")
    assert R.dependency_fingerprint(repo) == current


def test_retrieval_filters_before_top_k_and_reranks_changed_dependencies(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    git(repo, "switch", "-c", "feature")
    branch = commit(repo, "feature.txt")
    git(repo, "switch", "main")
    backend = ExplicitStoreBackend(tmp_path / "memory")
    scope = "daily/test"
    admit(backend, lesson("les:a-wrong-branch", scope, valid_from=branch, cue="alpha regression tests"))
    admit(backend, lesson("les:b-outdated", scope, meta={"dependency_fingerprint": "sha256:old"}, cue="bravo regression tests"))
    admit(backend, lesson("les:c-current", scope, cue="delta regression tests"))
    found = R.retrieve_applicable(repo, backend, "regression", scopes=[scope], as_of_time=10, top_k=1, other_branch="suppress")
    assert [m.item_id for m in found] == ["les:c-current"]
    all_ = R.retrieve_applicable(repo, backend, "regression", scopes=[scope], as_of_time=10, top_k=3, other_branch="caveat")
    assert all_[0].item_id == "les:c-current"
    assert "[learned on another branch]" in next(m.procedure for m in all_ if m.item_id == "les:a-wrong-branch")
    assert "learned on another branch" not in backend.store.get_lesson("les:a-wrong-branch").procedure
    # The dependency caveat is not repeated in each lesson; the block shows it once.
    outdated = next(m for m in all_ if m.item_id == "les:b-outdated")
    assert "dependency_changed" in outdated.notes and "Dependency" not in outdated.procedure


def test_personal_memory_requires_operator_confirmation_and_crosses_repository_boundary(tmp_path: Path) -> None:
    repo, other, data = init_repo(tmp_path / "one"), init_repo(tmp_path / "two"), tmp_path / "data"
    source = ExplicitStoreBackend(tmp_path / "source-memory")
    original = lesson("les:personal", "daily/source", valid_from=git(repo, "rev-parse", "HEAD"), meta=R.lesson_context(repo, data_root=data))
    admit(source, original)
    source_before = tree_bytes(source.root)
    assert R.personal_data_root(data) == data / "daily" / "personal"
    assert R.retrieve_personal(other, "regression", data, as_of_time=10) == []
    with pytest.raises(PermissionError, match="operator"):
        R.promote_personal_lesson(repo, original, data)
    assert not data.exists()
    promoted = R.promote_personal_lesson(repo, original, data, operator_confirmed=True, record_time=2)
    retrieved = R.retrieve_personal(other, "regression", data, as_of_time=10)
    assert [m.item_id for m in retrieved] == [promoted]
    assert retrieved[0].scope == R.PERSONAL_SCOPE
    assert R.retrieve_personal(other, "regression", data, as_of_time=1.5) == []
    personal = ExplicitStoreBackend(R.personal_data_root(data), readonly=True)
    imported = personal.store.get_lesson(promoted)
    assert imported.envelope.valid_from_commit is None
    assert imported.applicability_dict()["source_lesson_id"] == original.envelope.id
    assert imported.applicability_dict()["operator_promoted"] == "true"
    assert "repository_key" not in imported.applicability_dict()
    assert R.promote_personal_lesson(repo, original, data, operator_confirmed=True, record_time=3) == promoted
    assert tree_bytes(source.root) == source_before


def test_personal_budget_never_displaces_repository_lessons_or_overcounts_exposure() -> None:
    repo = MemoryItem("repo:1", "daily/repo", "regression", "R" * 120, 0.1, 1)
    huge = MemoryItem("personal:huge", R.PERSONAL_SCOPE, "regression", "X" * 2000, 100, 1)
    personal = [huge, *[MemoryItem(f"personal:{i}", R.PERSONAL_SCOPE, "tests", "P" * 25, 100, 1) for i in range(5)]]
    text, shown = R.render_memory_levels([repo], personal, max_chars=1200, personal_max_chars=250)
    assert text.index("Repository memory") < text.index("Personal cross-repository")
    assert shown[0] == repo and huge not in shown and len(shown) == 3
    assert len(text.split("\n\n")[1]) <= 250
    assert len(text) <= 1200
    assert R.render_memory_levels([repo], personal, max_chars=220)[1] == [repo]
    assert R.render_memory_levels([repo], personal, max_chars=0) == ("", [])


def test_personal_redaction_failure_creates_no_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import daily_safety

    repo, data = init_repo(tmp_path / "repo"), tmp_path / "data"
    item = lesson("les:private", "daily/test")
    monkeypatch.setattr(daily_safety, "redact_record", lambda _: {"redaction_drop": True})
    with pytest.raises(ValueError, match="redaction failed"):
        R.promote_personal_lesson(repo, item, data, operator_confirmed=True)
    assert not data.exists()


@pytest.mark.parametrize("command,language", [
    ("pytest tests/", "python"), ("uv run pytest -q", "python"), ("poetry run python -m unittest", "python"),
    (".venv/bin/python3.12 -m pytest", "python"), ("env CI=1 python -m pytest", "python"),
    ("cd src && python -m pytest", "python"), ("npm test -- user.test.ts", "node"),
    ("npx vitest run", "node"), ("pnpm -r test", "node"), ("yarn test", "node"),
    ("go test ./...", "go"), ("cargo test -p crate", "rust"), ("make test", "generic"),
    ("echo pytest", "generic"), ("echo 'npm test'", "generic"),
])
def test_generic_runner_scopes_and_recorded_scopes_are_separate(command: str, language: str) -> None:
    assert R.infer_language(runner=command) == language
    assert R.executor_scope(runner=command) == f"evoh/exec/{language}"
    assert R.executor_scope(runner=command, recorded_scope="evoh/exec/generic") == "evoh/exec/generic"
    assert R.executor_scope(runner=command, forced_scope="recorded/custom-scope") == "recorded/custom-scope"
    assert R.executor_scope(runner=command, profile_language="java") == "evoh/exec/java"


def test_language_markers_fail_closed_on_polyglot_and_explicit_scope_conflicts(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module test\n")
    assert R.infer_language(tmp_path) == "go"
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    assert R.infer_language(tmp_path) == "generic"
    assert R.infer_language(tmp_path, "cargo test") == "rust"
    assert R.infer_language(runner=["uv", "run", "pytest"]) == "python"
    with pytest.raises(ValueError, match="disagree"):
        R.executor_scope(recorded_scope="old", forced_scope="new")
    with pytest.raises(ValueError, match="empty"):
        R.executor_scope(recorded_scope="")


# Integration is intentionally limited to the released profiles/RepoData/injection/scope sections.


def test_profiles_and_repo_data_share_git_layout_without_mutating_read_only_resolution(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block
    from core.profiles import repo_data_dir, repo_key

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    key = repo_key(repo, data_root)
    assert repo_data_dir(repo, data_root) == data_root / "repos" / key
    readonly = RepoData(repo, data_root, migrate=False)
    assert readonly.key == key and not data_root.exists()
    assert memory_block(readonly, "regression", as_of_time=10) == ("", [])
    assert not data_root.exists()
    data = RepoData(repo, data_root)
    assert data.root == repo_data_dir(repo, data_root) and data.key == repo_key(repo, data_root)
    assert data.memory_sources == (R.MemorySource(data.root / "memory", (data.scope,)),)
    assert data.conflicts == ()
    admit(data.backend, lesson("les:integrated", data.scope, valid_from=git(repo, "rev-parse", "HEAD")))
    copied = clone(repo, tmp_path / "clone")
    worktree = tmp_path / "worktree"
    git(repo, "worktree", "add", "-b", "feature", str(worktree))
    for checkout in (copied, worktree):
        other = RepoData(checkout, data_root)
        assert other.root == data.root and other.scope == data.scope
        before = tree_bytes(data_root)
        text, items = memory_block(other, "regression", as_of_time=10)
        assert "les:integrated" in text and [item.item_id for item in items] == ["les:integrated"]
        assert tree_bytes(data_root) == before


def test_repo_data_memory_block_keeps_legacy_scopes_and_pending_filter(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    old_key = R.legacy_repo_key(repo)
    original = ExplicitStoreBackend(data_root / "repos" / old_key / "memory")
    admit(original, lesson("les:old-active", f"daily/{old_key}", cue="regression old active"))
    admit(original, lesson("les:old-pending", f"daily/{old_key}", cue="regression old pending", meta={"daily_status": "pending"}))
    admit(original, replace(lesson("les:old-unreviewed", f"daily/{old_key}", cue="regression old unreviewed"), applicability=()))
    old_bytes = tree_bytes(original.root)
    data = RepoData(repo, data_root)
    assert f"daily/{old_key}" in data.memory_sources[0].scopes
    admit(data.backend, lesson("les:new-active", data.scope, cue="regression new active"))
    before = tree_bytes(data.root)
    text, items = memory_block(data, "regression", as_of_time=10)
    assert {item.item_id for item in items} == {"les:old-active", "les:new-active"}
    assert "old-pending" not in text and "old-unreviewed" not in text
    assert tree_bytes(data.root) == before and tree_bytes(original.root) == old_bytes


def test_memory_block_filters_branch_and_discounts_dependencies_before_top_k(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    data = RepoData(repo, data_root)
    git(repo, "switch", "-c", "feature")
    feature = commit(repo, "feature.txt")
    admit(data.backend, lesson("les:a-branch", data.scope, valid_from=feature, cue="alpha regression tests"))
    git(repo, "switch", "main")
    admit(data.backend, lesson("les:b-stale", data.scope, cue="bravo regression tests", meta={"dependency_fingerprint": "sha256:old"}))
    admit(data.backend, lesson("les:c-current", data.scope, cue="delta regression tests"))
    text, items = memory_block(data, "regression", as_of_time=10, top_k=1)
    assert [item.item_id for item in items] == ["les:c-current"] and "learned on" not in text and "Dependency" not in text
    text, items = memory_block(data, "regression", as_of_time=10, top_k=3, other_branch="caveat")
    assert items[0].item_id == "les:c-current"
    assert "[learned on another branch]" in text
    # One dependency caveat per block, naming the lesson, instead of one per lesson.
    assert text.count("Dependency manifests changed") == 1 and "[les:b-stale] was learned" in text
    assert memory_block(data, "regression", as_of_time=10, max_chars=1) == ("", [])


def test_memory_block_reports_but_does_not_inject_conflicting_migration_store(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    copied = clone(repo, tmp_path / "clone")
    roots = []
    for i, checkout in enumerate((repo, copied)):
        old_key = R.legacy_repo_key(checkout)
        backend = ExplicitStoreBackend(data_root / "repos" / old_key / "memory")
        admit(backend, lesson("les:collision", f"daily/{old_key}", procedure=f"Original procedure {i}."))
        roots.append(backend.root)
    first = RepoData(repo, data_root)
    second = RepoData(copied, data_root)
    assert first.root == second.root and len(second.conflicts) == 1 and len(second.memory_sources) == 2
    before = [tree_bytes(root) for root in (*roots, *second.conflicts)]
    text, items = memory_block(second, "regression", as_of_time=10)
    assert len(items) == 1 and "Original procedure 0" in text and "Original procedure 1" not in text
    assert [tree_bytes(root) for root in (*roots, *second.conflicts)] == before


def test_memory_block_personal_budget_and_source_aware_events_never_touch_stream(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block

    repo, other, data_root = init_repo(tmp_path / "one"), init_repo(tmp_path / "two"), tmp_path / "data"
    stream = ExplicitStoreBackend(tmp_path / "recorded-stream")
    source = lesson("les:stream", "evoh/exec/python", valid_from=git(repo, "rev-parse", "HEAD"))
    admit(stream, source)
    stream_before = tree_bytes(stream.root)
    personal_id = R.promote_personal_lesson(repo, source, data_root, operator_confirmed=True, record_time=2)
    data = RepoData(other, data_root)
    admit(data.backend, lesson("les:local", data.scope, cue="local regression tests"))
    default_text, default_items = memory_block(data, "regression", as_of_time=10)
    assert [item.item_id for item in default_items] == ["les:local"] and personal_id not in default_text
    before = tree_bytes(data_root)
    text, items = memory_block(data, "regression", as_of_time=10, include_personal=True,
                               max_chars=1200, personal_max_chars=250)
    assert [item.item_id for item in items] == ["les:local", personal_id]
    assert text.index("Repository memory") < text.index("Personal cross-repository")
    assert len(text.split("\n\n")[1]) <= 250 and len(text) <= 1200
    assert tree_bytes(data_root) == before
    local_item, personal_item = items
    R.record_daily_memory_event(data, personal_item, "exposure", pointer="session:test", record_time=3, event_id="ev:personal")
    personal_backend = ExplicitStoreBackend(R.personal_data_root(data_root), readonly=True)
    assert [event["item_id"] for event in personal_backend.events()] == [personal_id]
    assert data.backend.events() == []
    R.record_daily_memory_event(data, personal_id, "application", pointer="session:test", record_time=3, event_id="ev:personal-use")
    assert [event["item_id"] for event in personal_backend.events()] == [personal_id, personal_id]
    R.record_daily_memory_event(data, local_item, "exposure", pointer="session:test", record_time=3, event_id="ev:local")
    assert [event["item_id"] for event in data.backend.events()] == ["les:local"]
    stream_item = MemoryItem(source.envelope.id, source.envelope.scope, source.cue, source.procedure, 1, 1)
    with pytest.raises(ValueError, match="daily-memory source"):
        R.record_daily_memory_event(data, stream_item, "exposure", pointer="session:test", record_time=3)
    with pytest.raises(ValueError, match="daily-memory source"):
        R.record_daily_memory_event(data, stream_item.item_id, "exposure", pointer="session:test", record_time=3)
    admit(data.backend, lesson(personal_id, data.scope, cue="local id collision regression"))
    before_ambiguous = tree_bytes(data_root)
    with pytest.raises(ValueError, match="unambiguous"):
        R.record_daily_memory_event(data, personal_id, "exposure", pointer="session:test", record_time=3)
    assert tree_bytes(data_root) == before_ambiguous
    assert tree_bytes(stream.root) == stream_before


@pytest.mark.parametrize("source_state", ["pending", "missing", "archived"])
def test_personal_import_accepts_only_active_source_lessons(tmp_path: Path, source_state: str) -> None:
    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    item = lesson("les:inactive", "daily/test", meta={"daily_status": "pending"})
    if source_state == "missing":
        item = replace(item, applicability=())
    elif source_state == "archived":
        item = replace(item, envelope=replace(item.envelope, scope="evoh/exec/python", status=RecordStatus.ARCHIVED))
    with pytest.raises(ValueError, match="not eligible"):
        R.promote_personal_lesson(repo, item, data_root, operator_confirmed=True)
    assert not data_root.exists()


def test_controlled_non_git_workspace_keeps_old_layout_and_read_paths_write_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.daily import RepoData, memory_block
    from core.profiles import repo_data_dir, repo_key
    from core.lang_profiles import exec_scope

    enclosing = init_repo(tmp_path / "enclosing")
    workspace = enclosing / "exported-workspace"
    workspace.mkdir()
    (workspace / "pyproject.toml").write_text("[project]\nname='exported'\n")
    data_root = tmp_path / "controlled-data"

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("controlled read path must not trigger migration")

    monkeypatch.setattr(R, "migrate_path_data", forbidden)
    data = RepoData(workspace, data_root)
    assert data.key == repo_key(workspace, data_root) == R.legacy_repo_key(workspace)
    assert data.root == repo_data_dir(workspace, data_root) == data_root / "repos" / data.key
    assert memory_block(data, "regression", as_of_time=10, include_personal=True) == ("", [])
    assert exec_scope("generic", workspace=workspace) == "evoh/exec/python"
    assert exec_scope("generic", workspace=workspace, recorded_scope="evoh/exec/generic") == "evoh/exec/generic"
    assert not data_root.exists()


def test_memory_block_extra_recorded_store_is_read_only_and_keeps_scope_semantics(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block

    workspace = tmp_path / "export"
    workspace.mkdir()
    data_root = tmp_path / "controlled-data"
    stream = ExplicitStoreBackend(tmp_path / "stream")
    # No git ancestry is available in an exported workspace; recorded stream retrieval is not reinterpreted.
    source = lesson("les:recorded", "evoh/exec/generic", valid_from="a" * 40)
    admit(stream, source)
    before = tree_bytes(stream.root)
    readonly = ExplicitStoreBackend(stream.root, readonly=True)
    text, items = memory_block(RepoData(workspace, data_root), "regression", as_of_time=10,
                               extra=[(readonly, source.envelope.scope)])
    assert [item.item_id for item in items] == [source.envelope.id] and source.procedure in text
    assert tree_bytes(stream.root) == before and not data_root.exists()


def test_profile_layout_and_repo_data_honor_explicit_routing_rollback(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block
    from core.profiles import repo_data_dir, repo_key

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    old_key = R.legacy_repo_key(repo)
    old = ExplicitStoreBackend(data_root / "repos" / old_key / "memory")
    admit(old, lesson("les:original", f"daily/{old_key}"))
    migrated = RepoData(repo, data_root)
    admit(migrated.backend, lesson("les:new", migrated.scope, cue="new regression tests"))
    canonical_before = tree_bytes(migrated.root)
    R.rollback_path_migration(repo, data_root)
    assert repo_key(repo, data_root) == old_key
    assert repo_data_dir(repo, data_root) == old.root.parent
    reversed_ = RepoData(repo, data_root)
    assert reversed_.key == old_key and reversed_.root == old.root.parent
    assert [item.item_id for item in memory_block(reversed_, "regression", as_of_time=10)[1]] == ["les:original"]
    assert tree_bytes(migrated.root) == canonical_before


def test_exec_scope_workspace_adapter_preserves_old_and_explicit_scopes(tmp_path: Path) -> None:
    from core.lang_profiles import exec_scope, load_profile

    generic = load_profile("generic")
    (tmp_path / "go.mod").write_text("module example.invalid/test\n")
    assert exec_scope(generic) == "evoh/exec/generic"
    assert exec_scope(generic, workspace=tmp_path) == "evoh/exec/go"
    assert exec_scope(generic, runner="cargo test") == "evoh/exec/rust"
    assert exec_scope(generic.with_overrides({"build": {"test_command": "uv run pytest"}}), workspace=tmp_path) == "evoh/exec/python"
    for key in ("recorded_scope", "forced_scope", "explicit_scope"):
        assert exec_scope("nonexistent-profile", workspace=tmp_path, **{key: "recorded/scope"}) == "recorded/scope"
    with pytest.raises(ValueError, match="disagree"):
        exec_scope(generic, recorded_scope="old", explicit_scope="new")


def test_migrated_unverified_lesson_is_reviewable_selectable_and_retractable_without_stream_writes(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    old_key = R.legacy_repo_key(repo)
    original = ExplicitStoreBackend(data_root / "repos" / old_key / "memory")
    old = lesson("les:legacy-review", f"daily/{old_key}", valid_from=git(repo, "rev-parse", "HEAD"), meta={"grounding": "note"})
    old = replace(old, applicability=tuple((key, value) for key, value in old.applicability if key != "daily_status"))
    admit(original, old)
    original_before = tree_bytes(original.root)
    stream_root = tmp_path / "stream"
    stream = ExplicitStoreBackend(stream_root / "experience_bank")
    admit(stream, lesson("les:stream-immutable", "evoh/exec/python"))
    (stream_root / "archive").mkdir()
    (stream_root / "archive" / "archive.json").write_text('{"entries": {}}')
    stream_before = tree_bytes(stream_root)
    data = RepoData(repo, data_root)
    copied_before = tree_bytes(data.root / "memory" / "store" / "entries")
    assert memory_block(data, "regression", as_of_time=1e12) == ("", [])
    service = RepositoryRecommendations(data)
    rows = service.refresh(stream_roots=[stream_root])["recommendations"]
    row = next(row for row in rows if row["kind"] == "daily_memory")
    assert row["status"] == "pending" and row["evidence"]["status"] == "pending"
    assert row["evidence"]["unverified"] is True and row["evidence"]["grounded"] is False
    assert row["provenance"]["source_backend_root"] == str((data.root / "memory").resolve())
    assert row["provenance"]["source_scope"] == old.envelope.scope
    saved = json.loads((service.root / "state.json").read_text())["rows"][row["id"]]
    assert saved["payload"]["source_backend_root"] == row["provenance"]["source_backend_root"]
    assert saved["payload"]["source_scope"] == old.envelope.scope
    selected_id = service.select(row["id"])["result"]["item_id"]
    assert [item.item_id for item in memory_block(data, "regression", as_of_time=1e12)[1]] == [selected_id]
    selected = data.backend.store.get_lesson(selected_id)
    assert selected.envelope.scope == old.envelope.scope and selected.envelope.supersedes == old.envelope.id
    assert selected.applicability_dict()["daily_status"] == "active"
    assert selected.applicability_dict().get("grounding") == "note"  # unchanged evidence, not a new verification claim
    assert data.backend.store.get_lesson(old.envelope.id).to_dict() == old.to_dict()
    for name, body in copied_before.items():
        assert (data.root / "memory" / "store" / "entries" / name).read_bytes() == body
    service.retract(row["id"])
    assert memory_block(data, "regression", as_of_time=1e12) == ("", [])
    assert data.backend.store.get_lesson(old.envelope.id).to_dict() == old.to_dict()
    assert tree_bytes(original.root) == original_before and tree_bytes(stream_root) == stream_before


def test_recommendation_status_sidefile_never_hides_or_activates_migrated_unverified_record(tmp_path: Path) -> None:
    from core.daily import RepoData
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    old_key = R.legacy_repo_key(repo)
    original = ExplicitStoreBackend(data_root / "repos" / old_key / "memory")
    old = replace(lesson("les:unverified", f"daily/{old_key}"), applicability=())
    admit(original, old)
    data = RepoData(repo, data_root)
    admit(data.backend, lesson("les:current", data.scope, cue="current regression tests", meta={"grounding": "note"}))
    (data.root / "memory" / "daily_status.json").write_text(json.dumps({"items": {
        "legacy": {"item_id": old.envelope.id, "status": "active", "grounded": True, "source_scope": old.envelope.scope},
        "current": {"item_id": "les:current", "status": "active", "grounded": True},
    }}))
    service = RepositoryRecommendations(data)
    rows = service.refresh()["recommendations"]
    by_id = {row["provenance"]["item_id"]: row for row in rows if row["kind"] == "daily_memory"}
    assert set(by_id) == {"les:unverified", "les:current"}
    assert by_id["les:unverified"]["status"] == "pending" and by_id["les:unverified"]["evidence"]["unverified"]
    assert not by_id["les:unverified"]["evidence"]["grounded"]
    assert by_id["les:current"]["status"] == "admitted"


def test_recommendations_namespace_backend_and_scope_and_only_mutate_selected_allowed_store(tmp_path: Path) -> None:
    from core.daily import RepoData, memory_block
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    data = RepoData(repo, data_root)
    primary = data.backend
    secondary = ExplicitStoreBackend(data_root / "repos" / "trusted-secondary" / "memory")
    for i, backend in enumerate((primary, secondary)):
        admit(backend, replace(lesson("les:same-id", data.scope, procedure=f"Procedure {i}."), applicability=()))
    data.memory_sources = (*data.memory_sources, R.MemorySource(secondary.root, (data.scope,)))
    service = RepositoryRecommendations(data)
    rows = [row for row in service.refresh()["recommendations"] if row["kind"] == "daily_memory"]
    assert len(rows) == 2 and len({row["id"] for row in rows}) == 2
    by_root = {row["provenance"]["source_backend_root"]: row for row in rows}
    target = by_root[str(secondary.root.resolve())]
    state_rows = json.loads((service.root / "state.json").read_text())["rows"]
    forged = json.loads(json.dumps(state_rows[by_root[str(primary.root.resolve())]["id"]]))
    for section in ("payload", "provenance"):
        forged[section]["source_backend_root"] = str(secondary.root.resolve())
    before = [tree_bytes(backend.root) for backend in (primary, secondary)]
    with pytest.raises(ValueError, match="namespace"):
        service._memory_change(forged, "active")
    saved_sources = data.memory_sources
    data.memory_sources = data.memory_sources[:1]
    with pytest.raises(ValueError, match="allowed"):
        service._memory_change(state_rows[target["id"]], "active")
    data.memory_sources = saved_sources
    assert [tree_bytes(backend.root) for backend in (primary, secondary)] == before
    selected_id = service.select(target["id"])["result"]["item_id"]
    assert tree_bytes(primary.root) == before[0]
    assert secondary.store.get_lesson("les:same-id").envelope.id == "les:same-id"
    assert secondary.store.get_lesson(selected_id).applicability_dict()["daily_status"] == "active"
    assert [item.item_id for item in memory_block(data, "regression", as_of_time=1e12)[1]] == [selected_id]
    service.retract(target["id"])
    assert tree_bytes(primary.root) == before[0]
    assert memory_block(data, "regression", as_of_time=1e12) == ("", [])


def test_conflicting_migration_lessons_are_not_recommended_or_selectable_before_reconciliation(tmp_path: Path) -> None:
    from core.daily import RepoData
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    copied = clone(repo, tmp_path / "clone")
    for i, checkout in enumerate((repo, copied)):
        key = R.legacy_repo_key(checkout)
        backend = ExplicitStoreBackend(data_root / "repos" / key / "memory")
        admit(backend, replace(lesson(f"les:source-{i}", f"daily/{key}"), applicability=()))
    RepoData(repo, data_root)
    data = RepoData(copied, data_root)
    service = RepositoryRecommendations(data)
    rows = [row for row in service.refresh()["recommendations"] if row["kind"] == "daily_memory"]
    assert [row["provenance"]["item_id"] for row in rows] == ["les:source-0"]
    source = next(source for source in data.memory_sources if source.conflict)
    payload = {"item_id": "les:source-1", "status": "pending", "source_backend_root": str(source.root), "source_scope": source.scopes[0]}
    forged = service._row("daily_memory", ["daily-memory-v1", str(source.root), source.scopes[0], "les:source-1", None],
                         rank=0, title="conflict", payload=payload, provenance=payload, evidence={}, now=1)
    before = tree_bytes(source.root)
    with pytest.raises(ValueError, match="allowed"):
        service._memory_change(forged, "active")
    assert tree_bytes(source.root) == before


def test_daily_recommendation_source_paths_cannot_redirect_to_stream_unlisted_or_symlink_backend(tmp_path: Path) -> None:
    from core.daily import RepoData
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    data = RepoData(repo, data_root)
    admit(data.backend, replace(lesson("les:daily", data.scope), applicability=()))
    stream = ExplicitStoreBackend(tmp_path / "stream" / "experience_bank")
    admit(stream, lesson("les:stream", "evoh/exec/python"))
    unlisted = ExplicitStoreBackend(data_root / "repos" / "unlisted" / "memory")
    admit(unlisted, replace(lesson("les:unlisted", data.scope), applicability=()))
    linked = data_root / "repos" / "linked" / "memory"
    linked.parent.mkdir()
    linked.symlink_to(stream.root, target_is_directory=True)
    data.memory_sources = (*data.memory_sources, R.MemorySource(stream.root, (data.scope,)), R.MemorySource(linked, (data.scope,)))
    stream_before = tree_bytes(stream.root)
    service = RepositoryRecommendations(data)
    rows = [row for row in service.refresh()["recommendations"] if row["kind"] == "daily_memory"]
    assert [row["provenance"]["item_id"] for row in rows] == ["les:daily"]
    for root, item_id in ((stream.root, "les:stream"), (unlisted.root, "les:unlisted"), (linked, "les:stream")):
        payload = {"item_id": item_id, "status": "pending", "source_backend_root": str(root), "source_scope": data.scope}
        forged = service._row("daily_memory", ["daily-memory-v1", str(root.resolve()), data.scope, item_id, None],
                             rank=0, title="untrusted path", payload=payload, provenance=payload, evidence={}, now=1)
        before = tree_bytes(unlisted.root)
        with pytest.raises(ValueError, match="allowed"):
            service._memory_change(forged, "active")
        assert tree_bytes(unlisted.root) == before
    assert tree_bytes(stream.root) == stream_before


def test_daily_recommendation_action_hook_is_bound_to_matched_backend_and_legacy_scope(tmp_path: Path) -> None:
    from core.daily import RepoData
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    data = RepoData(repo, data_root)
    primary = data.backend
    secondary = ExplicitStoreBackend(data_root / "repos" / "secondary" / "memory")
    legacy_scope = "daily/old-path-key"
    admit(primary, replace(lesson("les:duplicate", data.scope), applicability=()))
    admit(secondary, replace(lesson("les:duplicate", legacy_scope), applicability=()))
    data.memory_sources = (*data.memory_sources, R.MemorySource(secondary.root, (legacy_scope,)))
    primary_before = tree_bytes(primary.root)
    original_routing = data.root, data.scope, data.key, data.memory_sources
    selected = {}

    def action(local: RepoData, item_id: str, status: str, provenance: dict[str, str]) -> dict[str, str]:
        assert local.root == secondary.root.parent and local.scope == legacy_scope
        assert provenance["source_scope"] == legacy_scope
        store = local.backend.store
        prior = store.get_lesson(item_id)
        revision_id = item_id + ":hook"
        if status == "retracted":
            store.archive_lesson(item_id, revision_id, record_time=3)
        else:
            store.update_lesson(item_id, replace(prior, envelope=replace(prior.envelope, id=revision_id, supersedes=item_id,
                                                                        record_time=2),
                                                applicability=(("daily_status", "active"), ("operator_selected", selected["id"]))))
        return {"item_id": revision_id, "status": status}

    service = RepositoryRecommendations(data, memory_action=action)
    selected.update(next(row for row in service.refresh()["recommendations"] if row["provenance"]["source_scope"] == legacy_scope))
    service.select(selected["id"])
    assert secondary.store.get_lesson("les:duplicate:hook").applicability_dict()["daily_status"] == "active"
    service.retract(selected["id"])
    assert secondary.store.list_lessons(scope=legacy_scope, active_only=True) == []
    assert tree_bytes(primary.root) == primary_before
    assert (data.root, data.scope, data.key, data.memory_sources) == original_routing


def test_daily_recommendation_ids_include_scope_for_status_row_adapters(tmp_path: Path) -> None:
    from core.daily import RepoData
    from core.recommend import RepositoryRecommendations

    repo, data_root = init_repo(tmp_path / "repo"), tmp_path / "data"
    data = RepoData(repo, data_root)
    data.memory_sources = (R.MemorySource(data.root / "memory", (data.scope, "daily/old-scope")),)
    service = RepositoryRecommendations(data, memory_rows=lambda _: [
        {"item_id": "same-adapter-id", "source_scope": scope} for scope in (data.scope, "daily/old-scope")
    ])
    rows = service.refresh()["recommendations"]
    assert len(rows) == 2 and len({row["id"] for row in rows}) == 2
    assert all(row["status"] == "pending" and row["evidence"]["unverified"] for row in rows)
