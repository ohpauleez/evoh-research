"""`evoh task new` and `evoh task validate`: day-to-day command tasks for any repository.

`evoh task new` turns a repository state, a brief, public check commands and a hidden acceptance command into a
`task.json` bundle (schema `evoh.task/v1`, `core.task_spec`) under a task root, and adds it as DEV to a user manifest:

    evoh task new --repo PATH [--ref REV] (--brief FILE | --brief-text TEXT) --check CMD [--check CMD ...]
                  --accept CMD [--hidden DIR] [--score MODE] [--profile NAME] [--id ID] --out TASKS_ROOT
                  [--manifest M.json]

The start state (`workspace/`) is `git archive REV` of the repository (REV defaults to HEAD), with optional
`--include-dirty`, `--include-untracked` and recursive `--submodules`, or, outside git, a copy without `.git` and
build outputs. Omitted changes produce warnings; untracked hidden/sensitive paths are refused, while tracked files
with secret-looking names are kept with a warning; `--exclude-path` leaves any path out. Creation only
copies/validates declarations (host-mount names are screened): it never runs setup, checks, acceptance or a model.
`--hidden DIR` is copied to the bundle's `hidden/` (overlaid on a candidate copy for
grading only) and never into the workspace; a hidden directory inside the repository is removed from the workspace,
and a workspace file with the bytes of a hidden file refuses the task. A check `profile:build` or `profile:test`
expands to the profile's command for the whole repository (Maven: `mvn -o -q test`), and without any `--check` the
profile's test command is used when it has one.

`--environment JSON_FILE` declares host RO mounts/env/PATH/setup, or a pinned container and private services.
`--deliverable report|either` accepts `EVOH_REPORT.md`; `--allow-build-edits` (the only override) lifts the enforced
default build/CI ban. `--score metric:<regex> --direction min|max --threshold N --trials N` grades the median metric
against the threshold; `metric:wall_time` uses the kernel-measured wall time; `--score-channel file` reads the score
from `$EVOH_SCORE_DIR` instead of the command output.

`evoh task validate DIR` builds the setup layer once on the start state (a setup that fails twice is an
infrastructure error), runs the public checks and acceptance on the start state, binds the environment digest into
task identity, and
reports: an error when a mandatory check or the acceptance cannot run (or hidden bytes leak into the workspace), a
warning when the acceptance already passes on the start state (no headroom).
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time
from typing import Any, Sequence
import warnings

from .records import SplitKind
from .task_spec import (
    COMMAND_ASSESSOR_VERSION,
    COMMAND_TASK_FILE,
    COMMAND_TASK_SCHEMA,
    COMMAND_TASK_TYPE,
    COMMAND_WORKSPACE,
    CommandTaskAssessor,
    CommandTaskError,
    check_solver_view,
    command_task_digest,
    load_command_task,
    parse_score_mode,
    read_command_task,
)

_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class TaskCreationError(RuntimeError):
    """`evoh task new` could not build a valid bundle (nothing is left behind)."""


def _slug(text: str) -> str:
    return _SLUG_RE.sub("-", text).strip("-.").lower()[:60] or "task"


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    # Never rewrite the live checkout's config (unlike disposable executor trees).
    # Disable executable hooks/fsmonitor/maintenance and all global config here.
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                           "-c", "core.untrackedCache=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                           "-c", "commit.gpgSign=false",
                           "-c", "gpg.program=/bin/false", "-c", "gpg.ssh.program=/bin/false",
                           "-c", "gpg.openpgp.program=/bin/false", "-c", "gpg.x509.program=/bin/false",
                           "-c", "protocol.allow=never", "-C", str(repo), *args], capture_output=True, check=check,
                           env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(Path.home()),
                                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                                "GIT_PAGER": "cat", "GIT_EDITOR": "/bin/false", "GIT_SSH_COMMAND": "/bin/false",
                                "LANG": "C.UTF-8"})


def _git_toplevel(repo: Path) -> bool:
    res = _git(repo, "rev-parse", "--is-inside-work-tree", check=False)
    return res.returncode == 0 and res.stdout.decode().strip() == "true"


def _snapshot_path(rel: str, *, untracked: bool = False, sensitive: list[str] | None = None) -> None:
    """Refuse unsafe snapshot paths. Denylisted (secret-looking) names are refused for untracked files; for tracked
    files they are collected in `sensitive` (a warning; `--exclude-path` drops them) when a list is given."""
    from .redaction import sensitive_path_reason

    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or ".git" in p.parts or (untracked and any(x.startswith(".") for x in p.parts)):
        raise TaskCreationError(f"refusing snapshot path {rel!r}: hidden or unsafe path")
    reason = sensitive_path_reason(rel)
    if reason:
        if untracked or sensitive is None:
            raise TaskCreationError(f"refusing snapshot path {rel!r}: {reason} (pass --exclude-path to leave it out)")
        if rel not in sensitive:
            sensitive.append(rel)


def _excluded(rel: str, patterns: Sequence[str]) -> bool:
    """`--exclude-path`: an exact relative path, a directory prefix (`dir/`), or a glob (on the path, or on the
    basename for patterns without `/`)."""
    for raw in patterns:
        p = raw.strip().removeprefix("./")
        if not p:
            continue
        if rel == p.rstrip("/") or rel.startswith(p.rstrip("/") + "/"):
            return True
        if any(c in p for c in "*?[") and (fnmatch.fnmatchcase(rel, p) or ("/" not in p and fnmatch.fnmatchcase(Path(rel).name, p))):
            return True
    return False


def _snapshot_warning(source: dict[str, Any], message: str) -> None:
    source.setdefault("warnings", []).append(message)
    warnings.warn(message, UserWarning, stacklevel=3)


def _export_git(repo: Path, rev: str, dest: Path, *, include_dirty: bool = False,
                include_untracked: bool = False, submodules: bool = False,
                exclude_paths: Sequence[str] = ()) -> dict[str, Any]:
    """Snapshot `repo` into new `dest`, without running any task-authored commands.

    Dirty snapshots require HEAD, use `git stash create` (no stash entry/index/HEAD
    mutation), and capture staged plus working-tree content. Callers must prevent
    concurrent source edits if they need an application-consistent snapshot.
    Untracked files with hidden or secret-looking names are refused; tracked files
    with secret-looking names are kept with a warning (`sensitive_tracked`).
    `exclude_paths` drops matching paths, tracked or not, before either rule.
    """
    repo = Path(repo).expanduser().resolve()
    exclude_paths = tuple(exclude_paths)
    if _git(repo, "config", "--get", "tar.tar.command", check=False).returncode == 0:
        raise TaskCreationError("refusing a repository-configured tar exporter during snapshot creation")
    # Even `git diff --name-only` can invoke clean filters while checking for
    # dirty state. Refuse them before *any* worktree/index inspection, not merely
    # before stash create. Global filters were already excluded by _git's env.
    if _git(repo, "config", "--get-regexp", r"^filter\..*\.(clean|process)$", check=False).stdout.strip():
        raise TaskCreationError("snapshot inspection would execute repository-configured clean/process filters; refusing")
    prefix = _git(repo, "rev-parse", "--show-prefix").stdout.decode().strip()
    try:
        commit = _git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}").stdout.decode().strip()
    except subprocess.CalledProcessError as exc:
        raise TaskCreationError(f"--ref {rev!r} is not a commit of {repo}: {exc.stderr.decode().strip()[:200]}") from None
    when = _git(repo, "log", "-1", "--format=%cI", commit).stdout.decode().strip()
    head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    if (include_dirty or include_untracked) and commit != head:
        raise TaskCreationError("dirty/untracked snapshots require --ref HEAD (refusing to mix different start states)")
    sensitive: list[str] = []
    excluded: list[str] = []
    # Freeze this list before creating the destination, which may be inside the
    # source repository. Otherwise the snapshot can recursively ingest itself.
    untracked = [p for p in _git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", ".").stdout.decode().split("\0") if p]
    excluded += [p for p in untracked if _excluded(p, exclude_paths)]
    untracked = [p for p in untracked if not _excluded(p, exclude_paths)]
    if include_untracked:
        for rel in untracked:
            _snapshot_path(rel, untracked=True)
            if (repo / rel).is_symlink() or not (repo / rel).is_file():
                raise TaskCreationError(f"refusing non-regular untracked snapshot file {rel!r}")
    dirty_paths = _git(repo, "diff", "HEAD", "--no-ext-diff", "--no-textconv", "--relative", "--name-only", "-z", "--", ".").stdout.decode().split("\0")
    dirty = any(dirty_paths)
    snapshot = commit
    if include_dirty and dirty:
        for rel in dirty_paths:
            if rel and not _excluded(rel, exclude_paths):
                _snapshot_path(rel, sensitive=sensitive)
        # Creates a dangling snapshot object, not a stash entry; index/worktree/HEAD remain untouched.
        snapshot = _git(repo, "stash", "create").stdout.decode().strip() or commit
    tree = f"{snapshot}:{prefix}" if prefix else snapshot
    # archive applies the process's repository prefix even to an explicit subtree
    # object. Run at the git root so `subdir` is not accidentally applied twice.
    top = Path(_git(repo, "rev-parse", "--show-toplevel").stdout.decode().strip())
    data = _git(top, "archive", "--format=tar", tree).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        members = []
        for member in tf.getmembers():
            name = member.name.rstrip("/")
            if exclude_paths and _excluded(name, exclude_paths):
                excluded.append(name)
                continue
            _snapshot_path(name, sensitive=sensitive if (member.isfile() or member.issym()) else [])
            members.append(member)
        dest.mkdir(parents=True)
        tf.extractall(dest, members=members, filter="data")
    source: dict[str, Any] = {"kind": "git", "ref": rev, "commit": commit, "snapshot_commit": snapshot,
                              "subdir": prefix.rstrip("/"), "commit_time": when,
                              "working_tree_changes_ignored": dirty and not include_dirty,
                              "include_dirty": include_dirty, "include_untracked": include_untracked,
                              "submodules": submodules}
    if dirty and not include_dirty:
        _snapshot_warning(source, "tracked working-tree changes were left out; use --include-dirty")
    if untracked and not include_untracked:
        _snapshot_warning(source, "untracked files were left out; use --include-untracked")
    if include_untracked:
        from .signals import plain_parent
        for rel in untracked:
            _snapshot_path(rel, untracked=True)
            src = repo / rel
            if src.is_symlink() or not src.is_file():
                raise TaskCreationError(f"refusing non-regular untracked snapshot file {rel!r}")
            parent = plain_parent(dest, rel)
            shutil.copy2(src, parent / Path(rel).name)
    # Gitlinks are not in git archive. Read their paths from the selected tree,
    # then recursively export only initialized submodules at the recorded commit.
    links = []
    for row in _git(repo, "ls-tree", "--full-tree", "-r", "-z", tree).stdout.split(b"\0"):
        if row.startswith(b"160000 "):
            meta, name = row.split(b"\t", 1)
            if not _excluded(name.decode(), exclude_paths):
                links.append((name.decode(), meta.split()[2].decode()))
    if links and not submodules:
        _snapshot_warning(source, "submodule contents were left out; use --submodules")
    if submodules:
        for rel, sha in links:
            _snapshot_path(rel)
            sub = repo / rel
            if sub.is_symlink() or not (sub / ".git").exists():
                raise TaskCreationError(f"submodule {rel!r} is not initialized; initialize it before snapshotting")
            target = dest / rel
            if target.is_dir():
                target.rmdir()  # archive can create an empty gitlink directory
            child_excludes = [p[len(rel) + 1:] for p in exclude_paths if p.startswith(rel + "/")] + \
                [p for p in exclude_paths if "/" not in p.rstrip("/")]
            child_source = _export_git(sub, "HEAD" if include_dirty else sha, target, include_dirty=include_dirty,
                                       include_untracked=include_untracked, submodules=True, exclude_paths=child_excludes)
            source.setdefault("submodule_snapshots", {})[rel] = child_source
            source.setdefault("warnings", []).extend(f"submodule {rel}: {w}" for w in child_source.get("warnings", []))
            sensitive += [f"{rel}/{p}" for p in child_source.get("sensitive_tracked", [])]
    for p in dest.rglob("*"):
        if p.is_file() or p.is_symlink():
            rel = p.relative_to(dest).as_posix()
            if not any(rel == s for s in sensitive):
                _snapshot_path(rel, sensitive=sensitive)
    if excluded:
        source["excluded_paths"] = sorted(set(excluded))
    if sensitive:
        source["sensitive_tracked"] = sorted(set(sensitive))
        shown = ", ".join(sorted(set(sensitive))[:5]) + (" ..." if len(set(sensitive)) > 5 else "")
        _snapshot_warning(source, f"{len(set(sensitive))} tracked file(s) have secret-looking names and were kept: {shown}; "
                                  "review them, or leave them out with --exclude-path")
    return source


def _export_copy(repo: Path, dest: Path, skip: Sequence[str], exclude_paths: Sequence[str] = ()) -> dict[str, Any]:
    """A non-git directory: nothing is tracked, so secret-looking names are refused unless `exclude_paths` drops them."""
    repo = Path(repo).expanduser().resolve()
    skipped = set(skip) | {".git"}
    excluded: list[str] = []
    for directory, dirs, names in os.walk(repo, followlinks=False):
        dirs[:] = [n for n in dirs if n not in skipped and not _excluded((Path(directory) / n).relative_to(repo).as_posix(), exclude_paths)]
        for name in [*names, *(n for n in dirs if (Path(directory) / n).is_symlink())]:
            if name != ".git":
                path = Path(directory) / name
                if _excluded(path.relative_to(repo).as_posix(), exclude_paths):
                    excluded.append(path.relative_to(repo).as_posix())
                    continue
                _snapshot_path(path.relative_to(repo).as_posix())
                if path.is_symlink():
                    resolved = path.resolve()
                    if repo != resolved and repo not in resolved.parents:
                        raise TaskCreationError(f"refusing escaping snapshot symlink {path.relative_to(repo)}")
                    _snapshot_path(resolved.relative_to(repo).as_posix())
    def ignore(d: str, names: list[str]) -> list[str]:
        return [n for n in names if n == ".git" or (n in skipped and (Path(d) / n).is_dir())
                or _excluded((Path(d) / n).relative_to(repo).as_posix(), exclude_paths)]
    shutil.copytree(repo, dest, symlinks=True, ignore=ignore)
    for p in dest.rglob("*"):
        if p.is_file() or p.is_symlink():
            _snapshot_path(p.relative_to(dest).as_posix())
    return {"kind": "copy", "skipped_dirs": sorted(skipped), **({"excluded_paths": sorted(excluded)} if excluded else {})}


def _expand_check(raw: str, profile: Any) -> str:
    from .task_adapters import repo_command

    if raw in ("profile:build", "profile:test"):
        cmd = repo_command(profile, raw.split(":", 1)[1])
        if not cmd:
            raise TaskCreationError(f"{raw}: the profile {profile.name!r} names no {raw.split(':', 1)[1]} command")
        return cmd
    return raw


def create_command_task(
    *,
    repo: Path,
    out_root: Path,
    accept: str,
    checks: Sequence[str] = (),
    advisory_checks: Sequence[str] = (),
    brief_text: str,
    ref: str | None = None,
    hidden: Path | None = None,
    score: str = "exit_code",
    profile: str | None = None,
    task_id: str | None = None,
    repository: str | None = None,
    group: str | None = None,
    manifest: Path | None = None,
    check_timeout_s: float = 600.0,
    accept_timeout_s: float = 900.0,
    editable_paths: Sequence[str] = (),
    band: str = "unknown",
    force: bool = False,
    config: Any = None,
    include_dirty: bool = False,
    include_untracked: bool = False,
    submodules: bool = False,
    environment: dict[str, Any] | None = None,
    deliverable: str = "diff",
    direction: str = "max",
    threshold: float | None = None,
    trials: int = 1,
    allow_build_edits: bool = False,
    exclude_paths: Sequence[str] = (),
    score_channel: str = "output",
) -> dict[str, Any]:
    """Build a command-task bundle `<out_root>/<task_id>/` (see the module docstring); returns a summary."""
    from .lang_profiles import GENERIC_PROFILE, detect_profile, load_profile
    from .container_env import screen_mount_tree, validate_environment

    repo = Path(repo).expanduser().resolve()
    if not repo.is_dir():
        raise TaskCreationError(f"--repo {repo} is not a directory")
    if not brief_text.strip():
        raise TaskCreationError("the brief is empty")
    if not accept.strip():
        raise TaskCreationError("--accept needs a command")
    if task_id is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", task_id):
        raise TaskCreationError("--id must be a task slug (letters, digits, '.', '_' and '-')")
    if score_channel not in ("output", "file"):
        raise TaskCreationError("--score-channel must be output or file")
    try:
        parse_score_mode(score)
        normalized_env = validate_environment(environment)
        screen_mount_tree(normalized_env)  # names only; setup and checks are never run here
    except (CommandTaskError, ValueError) as exc:
        raise TaskCreationError(str(exc)) from None
    hidden = Path(hidden).expanduser().resolve() if hidden else None
    if hidden is not None and not hidden.is_dir():
        raise TaskCreationError(f"--hidden {hidden} is not a directory")
    is_git = _git_toplevel(repo)
    if ref and not is_git:
        raise TaskCreationError(f"--ref needs a git repository; {repo} is not one")
    prof = load_profile(profile) if profile else detect_profile(repo, config=config)
    repo_name = repository or repo.name
    out_root = Path(out_root).expanduser().resolve()
    if not is_git and (repo == out_root or repo in out_root.parents):
        raise TaskCreationError("--out must be outside a non-git source directory")
    out_root.mkdir(parents=True, exist_ok=True)
    tmp = out_root / f".new-{int(time.time() * 1000)}"
    try:
        ws = tmp / COMMAND_WORKSPACE
        source = _export_git(repo, ref or "HEAD", ws, include_dirty=include_dirty, include_untracked=include_untracked,
                             submodules=submodules, exclude_paths=exclude_paths) if is_git else _export_copy(
            repo, ws, load_profile(GENERIC_PROFILE).files.skip_dirs, exclude_paths)
        if hidden is not None and (hidden == repo or repo in hidden.parents):
            inside = ws / hidden.relative_to(repo)
            if inside.exists():
                shutil.rmtree(inside) if inside.is_dir() else inside.unlink()
                source["hidden_dir_removed_from_workspace"] = hidden.relative_to(repo).as_posix()
        if hidden is not None:
            shutil.copytree(hidden, tmp / "hidden", symlinks=False, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (tmp / "brief.md").write_text(brief_text.rstrip() + "\n", encoding="utf-8")
        expanded = [_expand_check(c, prof) for c in checks]
        if not expanded and not advisory_checks:
            if not prof.build.test_command:
                raise TaskCreationError(f"pass --check CMD (the profile {prof.name!r} names no test command)")
            expanded = [_expand_check("profile:test", prof)]
        rows = [{"name": f"check{i}", "command": c, "timeout_s": float(check_timeout_s), "mandatory": True}
                for i, c in enumerate(expanded, start=1)]
        rows += [{"name": f"advisory{i}", "command": _expand_check(c, prof), "timeout_s": float(check_timeout_s),
                  "mandatory": False} for i, c in enumerate(advisory_checks, start=1)]
        key = json.dumps([source.get("commit") or "", brief_text, accept, [r["command"] for r in rows]], sort_keys=True)
        tid = task_id or f"{_slug(repo_name)}-{hashlib.sha256(key.encode()).hexdigest()[:10]}"
        doc: dict[str, Any] = {
            "schema": COMMAND_TASK_SCHEMA, "task_id": tid, "repository": repo_name, "task_type": COMMAND_TASK_TYPE,
            "brief": "brief.md", "checks": rows,
            "acceptance": {"command": accept, **({"files": "hidden/"} if hidden is not None else {}),
                           "timeout_s": float(accept_timeout_s), "score": score, "direction": direction,
                           "threshold": threshold, "trials": trials,
                           **({"score_channel": score_channel} if score_channel != "output" else {})},
            "environment": normalized_env, "deliverable": deliverable, "allow_build_edits": allow_build_edits,
            "task_time": source.get("commit_time") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "band": band,
            "source": {"repo": str(repo), **{k: v for k, v in source.items() if k != "commit_time"}},
        }
        if group:
            doc["group_id"] = group
        if profile:
            doc["profile"] = prof.name
        if editable_paths:
            doc["editable_paths"] = list(editable_paths)
        (tmp / COMMAND_TASK_FILE).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        dest = out_root / tid
        if dest.exists():
            if not force:
                raise TaskCreationError(f"{dest} exists; pass --force to replace it (or --id for another id)")
            shutil.rmtree(dest)
        tmp.rename(dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    try:
        read_command_task(dest)
        spec = load_command_task(dest, group_id=group or "", split=SplitKind.DEV)
        leaks = check_solver_view(spec, spec.public.workspace_dir)
        if leaks:
            raise TaskCreationError(f"hidden material in the start state: {leaks[:5]}")
    except (CommandTaskError, TaskCreationError):
        shutil.rmtree(dest, ignore_errors=True)
        raise
    out: dict[str, Any] = {"task_id": tid, "bundle": str(dest), "profile": prof.name, "workspace_from": source,
                            "warnings": source.get("warnings", []),
                           "workspace_files": sum(1 for p in spec.public.workspace_dir.rglob("*") if p.is_file()),
                           "hidden_files": sum(1 for p in (dest / "hidden").rglob("*") if p.is_file()) if hidden else 0,
                           "checks": rows, "digest": command_task_digest(dest)}
    if manifest is not None:
        from .user_manifest import add_dev_tasks, init_user_manifest

        mpath = Path(manifest).expanduser()
        if not mpath.exists():
            init_user_manifest(mpath)
        out["manifest"] = add_dev_tasks(mpath, [dest], group=group)
    return out


def validate_command_task(bundle_dir: Path, *, manifests: Sequence[Path] = (), config: Any = None,
                          toolchain: Any = None) -> dict[str, Any]:
    """Run the public checks and the acceptance on a command bundle's start state (sandboxed) and report."""
    from .lang_profiles import profile_for_task

    bundle = Path(bundle_dir).expanduser().resolve()
    report: dict[str, Any] = {"bundle": str(bundle), "errors": [], "warnings": [], "notes": []}
    if manifests:
        from .user_manifest import load_split_index

        info = load_split_index(manifests).get(bundle.name)
        if info is None or info.split != SplitKind.DEV:
            report["errors"].append(f"{bundle.name} is {'not in the manifests' if info is None else info.split.value}: "
                                    "only DEV tasks are validated (the bundle was not opened)")
            report["ok"] = False
            return report
    if not (bundle / COMMAND_TASK_FILE).is_file():
        report["errors"].append(f"{bundle} has no {COMMAND_TASK_FILE}: not a command task bundle (nothing else was read)")
        report["ok"] = False
        return report
    try:
        read_command_task(bundle)
        spec = load_command_task(bundle, group_id="", split=SplitKind.DEV)
    except CommandTaskError as exc:
        report["errors"].append(str(exc))
        report["ok"] = False
        return report
    prof = profile_for_task(spec.metadata, config=config, workspace=spec.public.workspace_dir)
    report.update(task_id=spec.task_id, profile=prof.name, digest=command_task_digest(bundle), assessor=COMMAND_ASSESSOR_VERSION)
    leaks = check_solver_view(spec, spec.public.workspace_dir)
    if leaks:
        report["errors"].append(f"hidden material in the start state: {leaks[:5]}")
    files_dir = (spec.hidden.extra.get("files_dir") if spec.hidden is not None else None) or ""
    for p in sorted(Path(files_dir).rglob("*")) if files_dir else []:
        same = spec.public.workspace_dir / p.relative_to(files_dir)
        if p.is_file() and not p.is_symlink() and p.stat().st_size and same.is_file() and same.read_bytes() == p.read_bytes():
            report["warnings"].append(f"hidden file {p.relative_to(files_dir).as_posix()} is identical to the start state's: "
                                      "the executor sees it")
    if toolchain is None and prof.build.tool == "maven":
        from .tasks import discover_java_toolchain

        toolchain = discover_java_toolchain(config=config)
    from .container_env import environment_digest
    from .kernel_sandbox import KernelSandboxUnavailable
    from .task_spec import TaskSetupFailed
    try:
        env_digest = environment_digest(spec.metadata["environment"])
        # Revalidation is how an operator intentionally refreshes a changed host toolchain.
        spec = replace(spec, metadata={**spec.metadata, "environment_digest": env_digest})
        assessor = CommandTaskAssessor(profile=prof, toolchain=toolchain, config=config)
        layer = assessor.setup_layer(spec, spec.metadata["environment"], env_digest)
        if layer is not None:
            rec = dict(layer.record)
            report["setup"] = {"layer": str(layer.root), "created_paths": [e["path"] for e in rec.get("entries", [])][:20],
                               "network": rec.get("network"), "mode": rec.get("mode"), "attempt": rec.get("attempt"),
                               "warnings": list(rec.get("warnings") or [])}
            report["warnings"].extend(f"setup: {w}" for w in rec.get("warnings") or [])
        runs = assessor.run_checks(spec, spec.public.workspace_dir)
    except TaskSetupFailed as exc:
        report["errors"].append(f"setup failed on the start state (infrastructure): {exc}")
        report["setup"] = {"failed": True, "attempts": exc.attempts}
        report["ok"] = False
        return report
    except (ValueError, OSError, KernelSandboxUnavailable) as exc:
        report["errors"].append(f"environment/checks unavailable: {exc}")
        report["ok"] = False
        return report
    report["checks"] = [r.record(tail=800) for r in runs]
    for r in runs:
        if r.infrastructure:
            (report["errors"] if r.mandatory else report["warnings"]).append(
                f"{'mandatory' if r.mandatory else 'advisory'} check {r.name!r} cannot run (exit {r.exit_code}): `{r.command}`")
        elif r.status.value == "failed":
            report["notes"].append(f"check {r.name!r} fails on the start state (exit {r.exit_code}"
                                   f"{', timed out' if r.timed_out else ''}): the executor must make it pass"
                                   if r.mandatory else f"advisory check {r.name!r} fails on the start state")
    try:
        # Not yet validated: a start state without score evidence is a grading problem, not a 0.
        hid = assessor.assess_hidden(spec, spec.public.workspace_dir, validated=False)
    except (ValueError, OSError, KernelSandboxUnavailable) as exc:
        report["errors"].append(f"acceptance environment unavailable: {exc}")
        report["ok"] = False
        return report
    det = dict(hid.details)
    report["acceptance"] = {"verdict": hid.verdict, "score": det.get("score"), "passed": det.get("passed"),
                            "total": det.get("total"), "score_mode": det.get("score_mode"), "reason": det.get("reason"),
                            "exit_code": det.get("exit_code"), "tail": str(det.get("tail") or "")[-800:]}
    if det.get("score") is None:
        report["errors"].append(f"the acceptance cannot grade the start state: {det.get('reason')}")
    elif float(det["score"]) >= 1.0:
        report["warnings"].append("the acceptance already passes on the start state: no headroom")
    report["environment_digest"] = env_digest
    if not report["errors"]:
        doc = json.loads((bundle / COMMAND_TASK_FILE).read_text(encoding="utf-8"))
        doc["environment_digest"] = env_digest
        (bundle / COMMAND_TASK_FILE).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        report["digest"] = command_task_digest(bundle)
    report["ok"] = not report["errors"]
    return report


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────


def _cmd_task_new(args: argparse.Namespace) -> int:
    from .config import ConfigError, load_config

    if bool(args.brief) == bool(args.brief_text):
        raise SystemExit("pass exactly one of --brief FILE or --brief-text TEXT")
    brief = Path(args.brief).read_text(encoding="utf-8") if args.brief else str(args.brief_text)
    try:
        cfg = load_config(Path(args.config) if args.config else None, isolated=True if args.isolated_config else None)
        out = create_command_task(
            repo=Path(args.repo), out_root=Path(args.out), accept=args.accept, checks=args.check or (),
            advisory_checks=args.advisory_check or (), brief_text=brief, ref=args.ref, hidden=Path(args.hidden) if args.hidden else None,
            score=args.score, profile=args.profile, task_id=args.id, repository=args.repository, group=args.group,
            manifest=Path(args.manifest) if args.manifest else None, check_timeout_s=args.check_timeout,
            accept_timeout_s=args.accept_timeout, editable_paths=args.editable or (), band=args.band, force=args.force,
             config=cfg, include_dirty=args.include_dirty, include_untracked=args.include_untracked,
             submodules=args.submodules, environment=json.loads(Path(args.environment).read_text()) if args.environment else None,
             deliverable=args.deliverable, direction=args.direction, threshold=args.threshold, trials=args.trials,
             allow_build_edits=args.allow_build_edits, exclude_paths=args.exclude_path or (),
             score_channel=args.score_channel)
    except (TaskCreationError, CommandTaskError, ConfigError) as exc:
        raise SystemExit(f"evoh task new: {exc}") from None
    out["next"] = [f"evoh task validate {out['bundle']}"]
    if args.manifest:
        out["next"].append(f"evoh stream --tasks-dir {Path(args.out).expanduser().resolve()} --manifest "
                           f"{Path(args.manifest).expanduser().resolve()} --out-dir <stream dir>")
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


def _cmd_task_validate(args: argparse.Namespace) -> int:
    from .config import ConfigError, activated_config, load_config
    from .kernel_sandbox import KernelSandboxUnavailable

    try:
        cfg = load_config(Path(args.config) if args.config else None, isolated=True if args.isolated_config else None)
    except ConfigError as exc:
        raise SystemExit(f"configuration: {exc}") from None
    try:
        with activated_config(args.config, isolated=bool(args.isolated_config)):
            rep = validate_command_task(Path(args.task_dir), manifests=[Path(m) for m in args.manifest or ()], config=cfg)
    except KernelSandboxUnavailable as exc:
        print(json.dumps({"ok": False, "errors": [f"kernel sandbox unavailable (nothing was run): {exc}"]}, indent=2))
        return 2
    print(json.dumps(rep, indent=2, sort_keys=True, default=str))
    return 0 if rep.get("ok") else 1


def add_task_commands(tsub: argparse._SubParsersAction) -> None:
    """Mount `task new` and `task validate` under `evoh task`."""
    p_new = tsub.add_parser("new", help="create a command task bundle (task.json) from a repository, a brief, public checks "
                                        "and a hidden acceptance command; add it as DEV to a user manifest")
    p_new.add_argument("--repo", required=True, help="the repository (a git checkout, or any directory)")
    p_new.add_argument("--ref", default=None, help="git revision of the start state (default HEAD; uncommitted changes are ignored)")
    p_new.add_argument("--include-dirty", action="store_true", help="snapshot tracked staged and working-tree changes without changing the index")
    p_new.add_argument("--include-untracked", action="store_true", help="include untracked regular non-hidden, non-sensitive files")
    p_new.add_argument("--exclude-path", action="append", default=None, metavar="PATH",
                       help="leave a path out of the start state (repeatable; exact path, dir/ prefix or glob). Untracked "
                            "files with secret-looking names are refused, tracked ones are kept with a warning unless excluded")
    p_new.add_argument("--submodules", action="store_true", help="export initialized submodules recursively")
    p_new.add_argument("--allow-build-edits", action="store_true", help="permit build and CI configuration changes")
    p_new.add_argument("--environment", metavar="JSON_FILE", help="declared task environment (creation never executes setup)")
    p_new.add_argument("--deliverable", choices=("diff", "report", "either"), default="diff")
    p_new.add_argument("--direction", choices=("min", "max"), default="max", help="metric optimization direction")
    p_new.add_argument("--threshold", type=float, help="metric passing threshold (required with metric:<regex>)")
    p_new.add_argument("--trials", type=int, default=1, help="metric trial count; the median is compared to the threshold")
    p_new.add_argument("--brief", default=None, metavar="FILE", help="the task brief (markdown)")
    p_new.add_argument("--brief-text", default=None, metavar="TEXT", help="the task brief as text")
    p_new.add_argument("--check", action="append", default=None, metavar="CMD",
                       help="a mandatory public check, run from the repository root (repeatable); profile:build and "
                            "profile:test expand to the profile's commands; default: the profile's test command")
    p_new.add_argument("--advisory-check", action="append", default=None, metavar="CMD", help="a public check that does not gate T0")
    p_new.add_argument("--accept", required=True, metavar="CMD", help="the hidden acceptance command (grading only)")
    p_new.add_argument("--hidden", default=None, metavar="DIR",
                       help="files overlaid on a candidate copy for grading only (copied to the bundle's hidden/)")
    p_new.add_argument("--score", default="exit_code",
                        help="exit_code (default), junit_xml:<glob>, regex_fraction:<regex with passed,total groups>, "
                             "metric:<regex with one numeric group>, or metric:wall_time (kernel-measured seconds; "
                             "declare direction/threshold/trials for metrics)")
    p_new.add_argument("--score-channel", choices=("output", "file"), default="output",
                       help="file: read the score from $EVOH_SCORE_DIR (score.txt for regex/metric, junit globs relative "
                            "to it), a fresh per-trial directory outside the workspace, instead of the command output")
    p_new.add_argument("--profile", default=None, help="language/repository profile (default: detected from the repository)")
    p_new.add_argument("--id", default=None, help="task id (default: <repository>-<content hash>)")
    p_new.add_argument("--repository", default=None, help="repository name (default: the directory name)")
    p_new.add_argument("--group", default=None, help="group id (default: one group per task)")
    p_new.add_argument("--editable", action="append", default=None, metavar="PATH",
                       help="restrict edits to these paths (repeatable; a change elsewhere fails T0)")
    p_new.add_argument("--band", default="unknown")
    p_new.add_argument("--check-timeout", type=float, default=600.0)
    p_new.add_argument("--accept-timeout", type=float, default=900.0)
    p_new.add_argument("--out", required=True, metavar="TASKS_ROOT", help="task root to write the bundle under")
    p_new.add_argument("--manifest", default=None, metavar="M.json", help="user manifest to add the task to (created if missing)")
    p_new.add_argument("--force", action="store_true", help="replace an existing bundle of the same id")
    p_new.add_argument("--config", default=None, metavar="FILE")
    p_new.add_argument("--isolated-config", action="store_true")
    p_new.set_defaults(func=_cmd_task_new)

    p_val = tsub.add_parser("validate", help="run a command task's public checks and acceptance on its start state (sandboxed)")
    p_val.add_argument("task_dir")
    p_val.add_argument("--manifest", action="append", default=None,
                       help="split manifest to route the task first (only DEV tasks are opened)")
    p_val.add_argument("--config", default=None, metavar="FILE")
    p_val.add_argument("--isolated-config", action="store_true")
    p_val.set_defaults(func=_cmd_task_validate)
