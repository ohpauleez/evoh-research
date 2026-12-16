"""Reverse-applied-fix (RAF) task supply on a pinned repository HEAD (full-p-plan §4.2, minimal-b-plan §4).

For every non-merge commit since `since` (default: all history) that the Stage 0B miner accepts
(`mine_git_candidates`: changes both `src/main/java` and `src/test/java`, not a formatting or
dependency/build chore, production diff within size bounds), excluding the fix commits of tasks
already used live (by SHA and by `git patch-id`):

1. **Start state** = pinned HEAD minus the commit's production hunks minus its test hunks
   (`git apply -R`, strict context, checked with `--check` first). If either set of hunks no longer
   reverse-applies, the candidate is rejected with the reason (no method-level surgery).
2. **Reference patch** (hidden tests) = the start -> HEAD diff of the commit's test files, i.e. the
   commit's test hunks as they still exist at HEAD. **Reference fix** = the start -> HEAD diff of the
   commit's production files (kept in `hidden/reference_fix.patch`, never shown to anyone).
3. Exactness check: start + reference fix + reference patch must reproduce HEAD byte-for-byte
   (source fingerprint), else `reference_state_mismatch`.
4. Validation 3x (`supply_common.validate_states`): start + reference tests fails for the right
   reason (`diagnose_parent_failure`); start + fix + tests (= HEAD) passes the reference classes.
5. Briefs exactly as the existing pipeline writes them (`build_task_brief`: the localized brief sees
   only the commit subject and production file list, the symptom-only brief only the redacted
   failing-test output; neither sees the fix).
6. Optional T0 baseline on the start state (`<bundle>/t0_baseline`, reused by the launcher). Its
   failures beyond HEAD's own baseline failures are recorded as `visible_start_failures`
   (visible tests that already reveal the reverted fix).

Bundles are compatible with `PreparedJavaTask`; RAF-specific facts live in `validation_summary`
(`source="raf"`, `stratum`, `head_sha`, `fix_sha`, `fix_parent_sha`, grouping keys, ...).
`commit_sha`/`parent_sha` keep their provenance meaning (fix commit and its parent); the workspace
itself derives from `head_sha`.

Usage (zero spend, offline Maven):

    python -m core.raf_tasks --repo REPO --repo-name NAME --out TASKS_ROOT --supply-dir SUPPLY_DIR \
        [--since YYYY-MM-DD] [--used-tasks DIR_OR_TAR ...] --parallel 4
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .mining import (MinedCommit, build_task_brief, describe_toolchain, maven_module_for_files, mine_git_candidates,
                     test_file_to_class_name)
from .supply_common import (
    add_supply_args,
    classify_start_failure,
    count_test_methods,
    ensure_test_compiles,
    java_methods,
    remove_java_methods,
    MAX_MAVEN_PARALLEL,
    SupplyRecorder,
    base_validation_summary,
    clone_tree,
    export_tree,
    git,
    git_apply,
    load_used_task_commits,
    patch_ids_of,
    precompute_t0_baseline,
    prune_registry,
    rebase_tree,
    registry_rows,
    rejected_rows,
    resolve_sha,
    tree_fingerprint,
    validate_states,
    worktree_patch,
    write_bundle,
)
from .tasks import JavaToolchain, PreparedJavaTask, discover_java_toolchain

RAF_VERSION = "evoh.raf.v1"
REVERT_POLICIES = ("strict", "merge", "merge_theirs")
SOURCE = "raf"


def raf_task_id(commit: MinedCommit) -> str:
    return f"{commit.repository}-raf-{commit.commit_sha[:10]}"


# ── candidate selection ───────────────────────────────────────────────────────

def select_raf_candidates(
    repo: Path,
    repository: str,
    *,
    since: str | None = None,
    used: Mapping[str, str] | None = None,
    max_commits: int = 100_000,
) -> tuple[list[MinedCommit], list[dict[str, Any]]]:
    """Mined candidates minus used-live fix commits (same SHA or same `git patch-id`)."""
    mined = mine_git_candidates(Path(repo), repository, since=since, max_commits=max_commits)
    used = dict(used or {})
    used_pids = patch_ids_of(Path(repo), used)
    kept: list[MinedCommit] = []
    excluded: list[dict[str, Any]] = []
    for c in mined:
        if c.commit_sha in used:
            excluded.append({"task_id": raf_task_id(c), "commit_sha": c.commit_sha, "reason": "used_live_task", "detail": used[c.commit_sha]})
        elif c.patch_id in used_pids:
            excluded.append({"task_id": raf_task_id(c), "commit_sha": c.commit_sha, "reason": "same_patch_id_as_used_task", "detail": used_pids[c.patch_id]})
        else:
            kept.append(c)
    return kept, excluded


# ── start/solution construction ───────────────────────────────────────────────

def commit_patches(repo: Path, commit: MinedCommit) -> tuple[str, str]:
    """The commit's production and test hunks (`parent..commit`, restricted to its Java files)."""
    base = ("diff", "--no-color", "--no-ext-diff", "--binary", commit.parent_sha, commit.commit_sha, "--")
    return git(repo, *base, *commit.main_files), git(repo, *base, *commit.test_files)


@dataclass
class RafStates:
    ok: bool
    reason: str = ""
    detail: str = ""
    start_tree: Path | None = None
    solution_tree: Path | None = None
    fix_patch: str = ""
    reference_patch: str = ""
    revert_mode: str = ""
    revert_notes: tuple[str, ...] = ()


def _name_status(repo: Path, commit: MinedCommit, files: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    raw = git(repo, "diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-status", commit.parent_sha, commit.commit_sha, "--", *files)
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            out[parts[1]] = parts[0][:1]
    return out


def merge_revert_files(
    repo: Path, commit: MinedCommit, tree: Path, files: Sequence[str], *, resolve_conflicts: bool = False, max_conflicts: int = 3
) -> tuple[bool, str, list[str]]:
    """Undo the commit's changes to `files` in `tree` with a per-file 3-way merge (`git revert`
    semantics: ours = tree content, base = commit's version, theirs = parent's version).

    Files the commit created are deleted even if later commits edited them (the whole file at HEAD
    becomes part of the reference). With `resolve_conflicts`, a file with at most `max_conflicts`
    conflicting regions is resolved toward the parent's version (`git merge-file --theirs`), which
    also rolls back later edits inside those regions; they become part of the reference fix and
    are recorded in the notes. Any other conflict rejects. Returns `(ok, detail, notes)`.
    """
    status = _name_status(repo, commit, files)
    notes: list[str] = []
    for path in files:
        kind = status.get(path, "M")
        target = Path(tree) / path
        if kind == "A":
            if not target.is_file():
                return False, f"{path}: created by the fix but absent at HEAD", notes
            if target.read_bytes() != subprocess_show(repo, commit.commit_sha, path):
                notes.append(f"created_file_changed_since_fix:{path}")
            target.unlink()
            continue
        if kind == "D":
            if target.exists():
                return False, f"{path}: deleted by the fix but present at HEAD", notes
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess_show(repo, commit.parent_sha, path))
            continue
        if not target.is_file():
            return False, f"{path}: modified by the fix but absent at HEAD", notes
        with tempfile.TemporaryDirectory(prefix="evoh-merge-") as td:
            base, theirs = Path(td) / "base", Path(td) / "theirs"
            base.write_bytes(subprocess_show(repo, commit.commit_sha, path))
            theirs.write_bytes(subprocess_show(repo, commit.parent_sha, path))
            cmd = ["git", "merge-file", "-p", "--quiet", str(target), str(base), str(theirs)]
            proc = subprocess.run(cmd, capture_output=True)
            if proc.returncode > 0 and resolve_conflicts and proc.returncode <= max_conflicts:
                n = proc.returncode
                proc = subprocess.run([*cmd[:3], "--theirs", *cmd[3:]], capture_output=True)
                if proc.returncode == 0:
                    notes.append(f"conflicts_resolved_to_parent:{path}:{n}")
        if proc.returncode != 0:
            n = proc.returncode if proc.returncode > 0 else "error"
            return False, f"{path}: {n} conflict(s)", notes
        target.write_bytes(proc.stdout)
    return True, "", notes


def subprocess_show(repo: Path, sha: str, path: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{path}"], capture_output=True, check=True).stdout


def prepare_raf_states(
    repo: Path,
    head_tree: Path,
    head_fingerprint: str,
    commit: MinedCommit,
    work_dir: Path,
    *,
    revert_policy: str = "merge_theirs",
    max_conflicts: int = 3,
    isolate_changed_tests: bool = True,
) -> RafStates:
    """Build `<work_dir>/start` and `<work_dir>/solution` (both git trees whose base is their content).

    Strict mode first (`revert_mode="apply_r"`): both the production and the test hunks must pass
    `git apply -R --check`. Otherwise, by `revert_policy`:

    - `strict`: reject;
    - `merge`: per-file clean 3-way revert (`merge_revert`, `git revert` semantics);
    - `merge_theirs` (default): as `merge`, then, if that conflicts, resolve at most `max_conflicts`
      regions per file toward the parent (`merge_revert_theirs`).

    Failures reject with `prod_reverse_apply_failed` / `test_reverse_apply_failed`.

    With `isolate_changed_tests`, pre-existing `@Test` methods whose start version differs from
    HEAD (`isolate_changed_test_methods`) are removed from the start tree, so the reference patch
    re-adds them instead of rewriting visible assertions (the semantic screen's `t0_conflict`).
    """
    if revert_policy not in REVERT_POLICIES:
        raise ValueError(f"revert_policy must be one of {REVERT_POLICIES}")
    prod, tests = commit_patches(repo, commit)
    if not prod.strip() or not tests.strip():
        return RafStates(False, "empty_commit_patch", "production" if not prod.strip() else "tests")
    start = clone_tree(head_tree, Path(work_dir) / "start")
    ok_p, err_p = git_apply(start, prod, reverse=True, check_only=True)
    ok_t, err_t = git_apply(start, tests, reverse=True, check_only=True)
    notes: list[str] = []
    if ok_p and ok_t:
        mode = "apply_r"
        for patch in (prod, tests):
            ok, err = git_apply(start, patch, reverse=True)
            if not ok:  # pragma: no cover - `--check` passed above
                return RafStates(False, "reverse_apply_failed", _first_apply_error(err))
    else:
        strict = "prod" if not ok_p else "test"
        strict_err = _first_apply_error(err_p if not ok_p else err_t)
        if revert_policy == "strict":
            return RafStates(False, f"{strict}_reverse_apply_failed", strict_err)
        attempts = ["merge_revert"] + (["merge_revert_theirs"] if revert_policy == "merge_theirs" else [])
        failure: tuple[str, str] = ("", "")
        for attempt in attempts:
            shutil.rmtree(start, ignore_errors=True)
            start = clone_tree(head_tree, Path(work_dir) / "start")
            notes = []
            failure = ("", "")
            for files, reason in ((commit.main_files, "prod_reverse_apply_failed"), (commit.test_files, "test_reverse_apply_failed")):
                ok, detail, more = merge_revert_files(
                    repo, commit, start, files, resolve_conflicts=attempt == "merge_revert_theirs", max_conflicts=max_conflicts
                )
                notes.extend(more)
                if not ok:
                    failure = (reason, f"{attempt}: {detail}; strict: {strict_err}"[:400])
                    break
            if not failure[0]:
                mode = attempt
                break
        if failure[0]:
            return RafStates(False, failure[0], failure[1])
        notes.append(f"strict_failed:{strict}")
    if isolate_changed_tests:
        notes.extend(isolate_changed_test_methods(start, head_tree, commit.test_files))
    fix_patch = worktree_patch(start, commit.main_files, reverse=True)
    ref_patch = worktree_patch(start, commit.test_files, reverse=True)
    if not fix_patch.strip() or not ref_patch.strip():
        return RafStates(False, "no_change_at_head", "production" if not fix_patch.strip() else "tests")
    rebase_tree(start)
    solution = clone_tree(start, Path(work_dir) / "solution")
    ok, err = git_apply(solution, fix_patch)
    if not ok:
        return RafStates(False, "reference_state_mismatch", f"fix patch: {_first_apply_error(err)}")
    rebase_tree(solution)
    check = clone_tree(solution, Path(work_dir) / "check")
    try:
        ok, err = git_apply(check, ref_patch)
        if not ok or tree_fingerprint(check) != head_fingerprint:
            return RafStates(False, "reference_state_mismatch", err[:200] or "start + fix + tests != HEAD")
    finally:
        shutil.rmtree(check, ignore_errors=True)
    return RafStates(
        True, start_tree=start, solution_tree=solution, fix_patch=fix_patch, reference_patch=ref_patch,
        revert_mode=mode, revert_notes=tuple(notes),
    )


def isolate_changed_test_methods(start: Path, head_tree: Path, test_files: Sequence[str]) -> list[str]:
    """Remove from `start` the pre-existing `@Test` methods of `test_files` that differ from HEAD.

    After the revert, such a method still asserts the pre-fix behavior, so a correct fix would make
    a visible test fail (T0 regression) while the reference rewrites it. Removing it makes it part
    of the hidden tests. Overloaded names are left alone; a class left without any `@Test` method
    is removed as a whole (JUnit 4 rejects test classes without runnable methods). Returns notes.
    """
    notes: list[str] = []
    for rel in test_files:
        sp, hp = Path(start) / rel, Path(head_tree) / rel
        if not sp.is_file():
            continue
        src = sp.read_text(encoding="utf-8")
        head_src = hp.read_text(encoding="utf-8") if hp.is_file() else ""
        head_texts: dict[str, list[str]] = {}
        for jm in java_methods(head_src):
            head_texts.setdefault(jm.name, []).append(jm.text(head_src))
        methods = java_methods(src)
        counts: dict[str, int] = {}
        for jm in methods:
            counts[jm.name] = counts.get(jm.name, 0) + 1
        changed = [
            jm.name for jm in methods
            if counts[jm.name] == 1
            and ("Test" in jm.annotations or "org.junit.Test" in jm.annotations)
            and jm.text(src) not in head_texts.get(jm.name, [])
        ]
        if not changed:
            continue
        new, removed, _ = remove_java_methods(src, changed)
        if count_test_methods(new) == 0:
            sp.unlink()
            notes.append(f"isolated_test_class:{rel}")
        else:
            sp.write_text(new, encoding="utf-8")
            notes.extend(f"isolated_test_method:{rel}#{n}" for n in removed)
    return notes


def _after_import_fixes(states: RafStates, head_tree: Path, commit: MinedCommit, fixes: Sequence[str], work: Path) -> RafStates:
    """Rebuild solution and reference patch after unused imports were removed from the start tree.

    The solution keeps the same test sources as the start (start + reference fix); the reference
    patch is recomputed as start -> HEAD for the commit's test files. Files outside them may now
    differ from HEAD by the removed imports only (listed in the notes).
    """
    assert states.start_tree is not None
    start = states.start_tree
    rebase_tree(start)

    def head_diff(files: Sequence[str], name: str) -> str:
        probe = clone_tree(start, Path(work) / name)
        try:
            for rel in files:
                src, dst = Path(head_tree) / rel, probe / rel
                if src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(src.read_bytes())
                elif dst.exists():
                    dst.unlink()
            return worktree_patch(probe, list(files))
        finally:
            shutil.rmtree(probe, ignore_errors=True)

    fix_patch = head_diff(commit.main_files, "probe-fix")
    ref_patch = head_diff(commit.test_files, "probe-ref")
    solution = clone_tree(start, Path(work) / "solution-fixed")
    ok, err = git_apply(solution, fix_patch)
    if not ok:  # pragma: no cover - the patch is computed against this very start tree
        raise RuntimeError(f"fix patch does not apply after import fixes: {err[:200]}")
    rebase_tree(solution)
    return replace(
        states, solution_tree=solution, reference_patch=ref_patch, fix_patch=fix_patch,
        revert_notes=(*states.revert_notes, *(f"removed_unused_import:{f}" for f in fixes)),
    )


def _first_apply_error(err: str) -> str:
    lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
    picked = [ln for ln in lines if ln.startswith("error:")][:3] or lines[:3]
    return " | ".join(picked)[:400]


# ── one candidate ─────────────────────────────────────────────────────────────

class _HeadBaselines:
    """HEAD's own T0 baseline failures per Maven module (computed once, lazily)."""

    def __init__(self, head_tree: Path, toolchain: JavaToolchain, cache_dir: Path, work_root: Path | None) -> None:
        self.head_tree = head_tree
        self.toolchain = toolchain
        self.cache_dir = cache_dir
        self.work_root = work_root
        self._values: dict[str | None, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def get(self, module: str | None) -> dict[str, Any]:
        with self._lock:
            if module not in self._values:
                self._values[module] = precompute_t0_baseline(
                    self.head_tree, self.toolchain, module, self.cache_dir / (module or "root"), work_root=self.work_root
                )
            return self._values[module]


def _log_row(commit: MinedCommit) -> dict[str, Any]:
    return {
        "source": SOURCE,
        "raf_version": RAF_VERSION,
        "task_id": raf_task_id(commit),
        "commit_sha": commit.commit_sha,
        "timestamp": commit.timestamp,
        "subject": commit.subject,
        "main_files": list(commit.main_files),
        "test_files": list(commit.test_files),
        "diff_lines": commit.diff_lines,
    }


def process_raf_candidate(
    repo: Path,
    commit: MinedCommit,
    *,
    head_tree: Path,
    head_sha: str,
    head_fingerprint: str,
    stripped: Sequence[str],
    out_root: Path,
    toolchain: JavaToolchain,
    recorder: SupplyRecorder | None,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    work_root: Path | None = None,
    prefilter_only: bool = False,
    head_baselines: _HeadBaselines | None = None,
    revert_policy: str = "merge_theirs",
    max_conflicts: int = 3,
) -> dict[str, Any]:
    """Prepare, validate and (if valid) bundle one candidate; returns the candidate-log row."""
    t0 = time.monotonic()
    row = _log_row(commit)
    task_id = row["task_id"]
    work = Path(tempfile.mkdtemp(prefix="evoh-raf-", dir=str(work_root) if work_root else None))
    try:
        states = prepare_raf_states(repo, head_tree, head_fingerprint, commit, work, revert_policy=revert_policy, max_conflicts=max_conflicts)
        if not states.ok:
            row.update(stage="reverse_apply", reason=states.reason, detail=states.detail, wall_s=round(time.monotonic() - t0, 2))
            if recorder is not None and not prefilter_only:
                recorder.rejected(task_id, commit.commit_sha, {"reason": states.reason, "detail": states.detail, "message": f"source=raf stage=reverse_apply"}, row)
            elif recorder is not None:
                recorder.note({**row, "outcome": "rejected"})
            return {**row, "outcome": "rejected"}
        row.update(stage="reverse_apply_ok", revert_mode=states.revert_mode, revert_notes=list(states.revert_notes))
        if prefilter_only:
            row.update(outcome="prefiltered", wall_s=round(time.monotonic() - t0, 2))
            if recorder is not None:
                recorder.note(row)
            return row

        assert states.start_tree is not None and states.solution_tree is not None
        ref_classes = tuple(sorted({test_file_to_class_name(f) for f in commit.test_files}))
        module = maven_module_for_files(list(commit.main_files) + list(commit.test_files))

        # The visible start state must build on its own (Error Prone, warnings are errors).
        ok_c, detail_c, fixes = ensure_test_compiles(states.start_tree, toolchain.maven_settings(module), work_root=work_root)
        if not ok_c and any(n.startswith("isolated_test") for n in states.revert_notes):
            plain = prepare_raf_states(
                repo, head_tree, head_fingerprint, commit, work / "plain",
                revert_policy=revert_policy, max_conflicts=max_conflicts, isolate_changed_tests=False,
            )
            if plain.ok and plain.start_tree is not None:
                ok2, detail2, fixes2 = ensure_test_compiles(plain.start_tree, toolchain.maven_settings(module), work_root=work_root)
                if ok2:
                    plain.revert_notes = (*plain.revert_notes, "isolation_dropped:start_did_not_compile")
                    states, ok_c, fixes = plain, True, fixes2
                else:
                    detail_c = f"{detail_c} | without isolation: {detail2}"
        if not ok_c:
            reason = classify_start_failure(detail_c)
            row.update(stage="start_compile", reason=reason, detail=detail_c[:300], wall_s=round(time.monotonic() - t0, 2))
            if recorder is not None:
                recorder.rejected(task_id, commit.commit_sha, {"reason": reason, "detail": detail_c[:200], "message": "source=raf stage=start_compile"}, row)
            return {**row, "outcome": "rejected"}
        if fixes:
            states = _after_import_fixes(states, head_tree, commit, fixes, work)
        row.update(revert_mode=states.revert_mode, revert_notes=list(states.revert_notes))
        v = validate_states(
            states.start_tree,
            states.solution_tree,
            states.reference_patch,
            reference_classes=ref_classes,
            reference_files=commit.test_files,
            settings=toolchain.maven_settings(module),
            flake_reruns=flake_reruns,
            timeout_s=timeout_s,
            work_root=work_root,
        )
        row["validation_wall_s"] = v.wall_s
        if not v.ok:
            row.update(stage="validation", reason=v.reason, detail=v.detail, message=v.message[:300], wall_s=round(time.monotonic() - t0, 2))
            if recorder is not None:
                recorder.rejected(task_id, commit.commit_sha, {**v.rejection(), "message": f"source=raf stage=validation {v.message}"}, row)
            return {**row, "outcome": "rejected"}

        brief_kwargs = dict(
            failing_test_output=v.symptom_source,
            maven_module=module,
            hidden_test_methods=v.hidden_methods,
            workspace_root=v.start_root,
            runtime=describe_toolchain(toolchain),
        )
        brief_easy = build_task_brief(commit, presentation="easy", **brief_kwargs)
        brief_hard = build_task_brief(commit, presentation="hard", **brief_kwargs)
        summary = base_validation_summary(v, flake_reruns=flake_reruns, stripped=stripped)
        summary.update(
            source=SOURCE,
            stratum="raf",
            raf_version=RAF_VERSION,
            head_sha=head_sha,
            fix_sha=commit.commit_sha,
            fix_parent_sha=commit.parent_sha,
            start_state="head_minus_fix_minus_fix_tests",
            revert_mode=states.revert_mode,
            revert_notes=list(states.revert_notes),
            reference_state="head",
            fix_subject=commit.subject,
            fix_timestamp=commit.timestamp,
            patch_id=commit.patch_id,
            normalized_diff_hash=commit.normalized_diff_hash,
            issue_refs=list(commit.issue_refs),
            reverts_commit=commit.reverts_commit,
            touched_methods=list(commit.touched_methods),
            fix_diff_lines=commit.diff_lines,
            hidden_test_files=list(commit.test_files),
        )
        task = write_bundle(
            out_root=out_root,
            task_id=task_id,
            repository=commit.repository,
            commit_sha=commit.commit_sha,
            parent_sha=commit.parent_sha,
            timestamp=commit.timestamp,
            start_tree=states.start_tree,
            reference_patch=states.reference_patch,
            reference_test_files=commit.test_files,
            reference_test_classes=ref_classes,
            main_files=commit.main_files,
            maven_module=module,
            brief_easy=brief_easy,
            brief_hard=brief_hard,
            parent_failure_excerpt=v.raw_excerpt,
            validation_summary=summary,
            hidden_extra={"reference_fix.patch": states.fix_patch},
        )
        if head_baselines is not None:
            task = _attach_visible_baseline(task, toolchain, head_baselines, work_root)
        row.update(
            stage="validated",
            parent_failure_kind=v.parent_failure_kind,
            hidden_failing=len(v.hidden_failing),
            visible_start_failures=len(task.validation_summary.get("visible_start_failures") or ()),
            wall_s=round(time.monotonic() - t0, 2),
        )
        if recorder is not None:
            recorder.validated(task, row)
        return {**row, "outcome": "validated"}
    except Exception as exc:  # infrastructure error: record, never abort the whole supply run
        row.update(stage="error", reason="supply_error", detail=f"{type(exc).__name__}: {exc}"[:400], wall_s=round(time.monotonic() - t0, 2))
        if recorder is not None and not prefilter_only:
            recorder.rejected(task_id, commit.commit_sha, {"reason": "supply_error", "detail": row["detail"]}, row)
        return {**row, "outcome": "rejected"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _attach_visible_baseline(
    task: PreparedJavaTask, toolchain: JavaToolchain, head_baselines: _HeadBaselines, work_root: Path | None
) -> PreparedJavaTask:
    """Compute the start-state T0 baseline into the bundle and record visible failures vs HEAD."""
    head = head_baselines.get(task.maven_module)
    start = precompute_t0_baseline(
        task.workspace_dir, toolchain, task.maven_module, Path(task.bundle_dir) / "t0_baseline", work_root=work_root
    )
    visible = sorted(set(start["failing_tests"]) - set(head["failing_tests"]))
    summary = dict(task.validation_summary)
    summary.update(
        t0_baseline={k: start[k] for k in ("compile_status", "tests_status", "tests_run", "wall_seconds")},
        visible_start_failures=visible,
        head_baseline_failures=list(head["failing_tests"]),
    )
    task = replace(task, validation_summary=summary)
    (Path(task.bundle_dir) / "task_meta.json").write_text(json.dumps(task.to_dict(), indent=2) + "\n", encoding="utf-8")
    return task


# ── supply run ────────────────────────────────────────────────────────────────

def run_raf_supply(
    repo: Path,
    *,
    repository: str,
    out_root: Path,
    supply_dir: Path,
    since: str | None = None,
    head_ref: str = "HEAD",
    limit: int | None = None,
    only: Sequence[str] = (),
    max_parallel: int = MAX_MAVEN_PARALLEL,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    toolchain: JavaToolchain | None = None,
    baseline: bool = True,
    prefilter_only: bool = False,
    retry_rejected: bool = False,
    used_sources: Sequence[Path] = (),
    work_root: Path | None = None,
    revert_policy: str = "merge_theirs",
    max_conflicts: int = 3,
    rebuild: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the RAF supply over all eligible commits (or the first `limit`); returns stage counts."""
    t0 = time.monotonic()
    repo = Path(repo).resolve()
    out_root = Path(out_root).resolve()
    supply_dir = Path(supply_dir).resolve()
    supply_dir.mkdir(parents=True, exist_ok=True)
    max_parallel = max(1, min(int(max_parallel), MAX_MAVEN_PARALLEL))
    say = progress or (lambda _m: None)
    tc = toolchain or (None if prefilter_only else discover_java_toolchain())

    used = load_used_task_commits(used_sources)
    candidates, excluded = select_raf_candidates(repo, repository, since=since, used=used)
    mined_total = len(candidates) + len(excluded)
    if only:
        candidates = [c for c in candidates if any(c.commit_sha.startswith(o) or raf_task_id(c) == o for o in only)]
    done_ids = {str(r.get("task_id")) for r in registry_rows(out_root)}
    prev_rejected = {str(r.get("task_id")) for r in rejected_rows(out_root)}
    skipped: list[str] = []
    todo: list[MinedCommit] = []
    for c in candidates:
        tid = raf_task_id(c)
        if not prefilter_only and not rebuild and (tid in done_ids or (tid in prev_rejected and not retry_rejected)):
            skipped.append(tid)
            continue
        todo.append(c)
    if limit is not None:
        todo = todo[: max(0, int(limit))]

    head_sha = resolve_sha(repo, head_ref)
    root = Path(tempfile.mkdtemp(prefix="evoh-raf-head-", dir=str(work_root) if work_root else None))
    log_name = "raf_prefilter.jsonl" if prefilter_only else "raf_candidates.jsonl"
    recorder = SupplyRecorder(out_root, supply_dir / log_name)
    for ex in excluded:
        recorder.note({"source": SOURCE, "stage": "excluded", "outcome": "excluded", **ex})
    rows: list[dict[str, Any]] = []
    try:
        head_tree = root / "head"
        stripped = export_tree(repo, head_sha, head_tree)
        head_fp = tree_fingerprint(head_tree)
        head_baselines = (
            _HeadBaselines(head_tree, tc, supply_dir / "head_baseline", work_root) if (baseline and tc is not None and not prefilter_only) else None
        )
        say(f"RAF: {len(todo)} candidates to process (mined {mined_total}, excluded {len(excluded)}, skipped {len(skipped)}), HEAD {head_sha[:10]}")
        with ThreadPoolExecutor(max_workers=max_parallel) as pool:
            futs = {
                pool.submit(
                    process_raf_candidate,
                    repo,
                    c,
                    head_tree=head_tree,
                    head_sha=head_sha,
                    head_fingerprint=head_fp,
                    stripped=stripped,
                    out_root=out_root,
                    toolchain=tc,  # type: ignore[arg-type]
                    recorder=recorder,
                    flake_reruns=flake_reruns,
                    timeout_s=timeout_s,
                    work_root=work_root,
                    prefilter_only=prefilter_only,
                    head_baselines=head_baselines,
                    revert_policy=revert_policy,
                    max_conflicts=max_conflicts,
                ): c
                for c in todo
            }
            for fut in as_completed(futs):
                r = fut.result()
                rows.append(r)
                say(f"{r['task_id']}: {r.get('outcome')} {r.get('stage', '')} {r.get('reason', '')} {r.get('detail', '')}"[:240])
    finally:
        shutil.rmtree(root, ignore_errors=True)
    # Re-processed (rebuild) tasks that are now rejected must not stay registered.
    pruned = prune_registry(out_root, [r["task_id"] for r in rows if r.get("outcome") == "rejected" and r["task_id"] in done_ids])

    summary = summarize_raf_rows(rows, excluded=excluded, mined_total=mined_total, skipped=skipped)
    summary["pruned_superseded"] = pruned
    summary.update(
        head_sha=head_sha,
        since=since,
        limit=limit,
        prefilter_only=prefilter_only,
        flake_reruns=flake_reruns,
        max_parallel=max_parallel,
        wall_s=round(time.monotonic() - t0, 1),
        raf_version=RAF_VERSION,
        revert_policy=revert_policy,
        max_conflicts=max_conflicts,
    )
    (supply_dir / ("raf_prefilter_summary.json" if prefilter_only else "raf_summary.json")).write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def summarize_raf_rows(
    rows: Sequence[Mapping[str, Any]], *, excluded: Sequence[Mapping[str, Any]] = (), mined_total: int = 0, skipped: Sequence[str] = ()
) -> dict[str, Any]:
    """Per-stage counts: mined -> excluded -> processed -> reverse-apply ok -> validated (+ reasons)."""
    reasons: dict[str, int] = {}
    for r in rows:
        if r.get("outcome") == "rejected":
            key = f"{r.get('stage')}:{r.get('reason')}" + (f":{r.get('detail')}" if r.get("stage") == "validation" else "")
            reasons[key] = reasons.get(key, 0) + 1
    reverse_ok = sum(1 for r in rows if r.get("stage") not in ("reverse_apply", "error"))
    modes: dict[str, int] = {}
    for r in rows:
        if r.get("revert_mode"):
            modes[str(r["revert_mode"])] = modes.get(str(r["revert_mode"]), 0) + 1
    validated_modes: dict[str, int] = {}
    for r in rows:
        if r.get("outcome") == "validated":
            validated_modes[str(r.get("revert_mode"))] = validated_modes.get(str(r.get("revert_mode")), 0) + 1
    validated = sum(1 for r in rows if r.get("outcome") == "validated")
    return {
        "mined": mined_total,
        "excluded": len(excluded),
        "excluded_reasons": sorted({str(e.get("reason")) for e in excluded}),
        "skipped_already_processed": len(skipped),
        "processed": len(rows),
        "reverse_apply_ok": reverse_ok,
        "reverse_apply_ok_by_mode": modes,
        "validated_by_mode": validated_modes,
        "validated": validated,
        "rejected": sum(1 for r in rows if r.get("outcome") == "rejected"),
        "rejected_by_reason": dict(sorted(reasons.items())),
        "yield_validated_over_processed": round(validated / len(rows), 3) if rows else 0.0,
    }


def main(argv: Sequence[str] | None = None) -> int:
    from .study_spec import config_from_args, toolchain_from_config

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    add_supply_args(ap, module=False)
    ap.add_argument("--since", default=None, help="only commits after this date (git --since; default: all history)")
    ap.add_argument("--used-tasks", type=Path, action="append", default=[],
                    help="task bundle root or tar archive of tasks already used live (their fix commits are excluded; repeatable)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--only", nargs="*", default=())
    ap.add_argument("--parallel", type=int, default=MAX_MAVEN_PARALLEL)
    ap.add_argument("--reruns", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--prefilter-only", action="store_true")
    ap.add_argument("--retry-rejected", action="store_true")
    ap.add_argument("--work-root", type=Path, default=None)
    ap.add_argument("--revert-policy", choices=REVERT_POLICIES, default="merge_theirs")
    ap.add_argument("--max-conflicts", type=int, default=3)
    ap.add_argument("--rebuild", action="store_true", help="re-process registered tasks too (use with --only)")
    args = ap.parse_args(argv)
    if args.work_root:
        args.work_root.mkdir(parents=True, exist_ok=True)
    tc = None if args.prefilter_only else toolchain_from_config(config_from_args(args))
    res = run_raf_supply(
        args.repo,
        repository=args.repo_name,
        used_sources=args.used_tasks,
        toolchain=tc,
        out_root=args.out,
        supply_dir=args.supply_dir,
        since=args.since,
        limit=args.limit,
        only=args.only,
        max_parallel=args.parallel,
        flake_reruns=args.reruns,
        timeout_s=args.timeout,
        baseline=not args.no_baseline,
        prefilter_only=args.prefilter_only,
        retry_rejected=args.retry_rejected,
        work_root=args.work_root,
        revert_policy=args.revert_policy,
        max_conflicts=args.max_conflicts,
        rebuild=args.rebuild,
        progress=lambda m: print(m, flush=True),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
