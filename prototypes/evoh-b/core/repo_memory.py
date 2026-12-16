"""Daily-memory identity and policy adapters (improve-daily-plan B3, improve-daily-fixes P6).

This module deliberately does not change the stream store or its scope conventions.
Integration points are ``migrate_path_data`` at daily-data construction,
``lesson_context`` at capture/admission, and ``retrieve_daily_memory`` at daily recall.
Recorded/forced executor scopes must be passed to ``executor_scope`` unchanged.

Repository identity (schema v2; it replaces the unused 12-16 root-commit scheme):
* with a remote, the basis is the normalized URL of ``origin``, else of the first
  remote sorted by name. Credentials, query and fragment never participate; the host
  is lowercase, and so is the path on GitHub, GitLab and Bitbucket. A local-path
  remote is followed (no network) to the identity of the repository it names;
* without a remote, the basis is the common git directory (path and inode), so
  every worktree shares it. A move on the same filesystem keeps it via the inode;
* root commits (``rev-list --max-parents=0 --all``, capped) are recorded per key
  only as a check: they never form the key;
* checkout registrations (common directory path and inode) never override a
  different remote identity. Such a checkout gets the remote's key, and the earlier
  registration is offered through ``evoh daily memory reconcile``;
* nothing on the read path raises on disagreement. When a remote identity is
  registered to another key, this checkout keeps its existing registration; the
  migrating constructor writes a conflict receipt and status reports it.

Migration invariants (path-keyed data from before 12-16):
* originals and immutable store bytes are never edited or removed by migration;
* whole stores are copied, never file-merged (including their pointer/index files);
* competing stores remain separate read sources, with explicit conflict receipts;
* rollback changes routing only; both old data and post-migration writes survive;
* the alias table contains hashes, not remote URLs, credentials or checkout paths.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import fcntl
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence, TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit
import uuid

if TYPE_CHECKING:
    from .memory_backend import ExplicitStoreBackend, MemoryItem
    from .records import LessonRevision

ALIAS_FILE = "repository-aliases.json"
ALIAS_SCHEMA = "evoh.repo_aliases/v2"
IDENTITY_VERSION = "evoh.repo-identity/v2"
CONFLICT_DIR = "identity-conflicts"
RECONCILE_DIR = "reconciled"
PERSONAL_SCOPE = "daily/personal"
PERSONAL_MAX_CHARS = 800
PERSONAL_TOP_K = 2
DEPENDENCY_DISCOUNT = 0.5
OTHER_BRANCH_DISCOUNT = 0.5
ROOT_COMMIT_CAP = 64
ANCESTRY_SET_LIMIT = 20000
EXPENSIVE_COMMIT_LIMIT = 32
MANIFEST_DIR_CAP = 64
FORGE_HOSTS = {
    "github.com": "github.com", "www.github.com": "github.com", "ssh.github.com": "github.com",
    "gitlab.com": "gitlab.com", "www.gitlab.com": "gitlab.com", "altssh.gitlab.com": "gitlab.com",
    "bitbucket.org": "bitbucket.org", "www.bitbucket.org": "bitbucket.org", "altssh.bitbucket.org": "bitbucket.org",
}
RECEIPT_KINDS = frozenset({"identity_conflict", "remote_changed", "registration_not_reused"})
BRANCH_NOTES = {"other_branch": "learned on another branch", "unknown": "learned at a commit not in this checkout"}
_LOCK = threading.RLock()
_UNSET = object()
_FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_KEY = re.compile(r"(?:git|path)-[0-9a-f]{24}")
_SKIP_DIRS = frozenset({".git", ".evoh", ".venv", "venv", "node_modules", "vendor", "target", "build", "dist", "__pycache__"})
_MANIFESTS = frozenset({
    "pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock",
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
    "go.mod", "go.sum", "go.work", "go.work.sum", "Cargo.toml", "Cargo.lock", "pom.xml",
    "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.lockfile",
})
_LANGUAGE_MARKERS = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"),
    "node": ("package.json",), "go": ("go.mod", "go.work"), "rust": ("Cargo.toml",),
    "java": ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"),
}


class IdentityConflict(ValueError):
    """Two records disagree and an explicit operator decision is required."""


def _hash(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _digest(*parts: str) -> str:
    return _hash("\0".join((IDENTITY_VERSION, *parts)))


def _data_root(data_root: Path | None) -> Path:
    return Path(data_root) if data_root is not None else Path(
        os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "evoh"


def _git(repo: Path, *args: str, input: str | None = None, timeout: float = 15) -> subprocess.CompletedProcess[str]:
    # No shell, network, hooks, fsmonitor, lazy fetches, remote or credential helpers.
    # Never raises: a failed or timed-out call is an unsuccessful result.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"))}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    command = ["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args]
    try:
        return subprocess.run(command, text=True, capture_output=True, env=env, timeout=timeout, check=False, input=input)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        return subprocess.CompletedProcess(command, 125, "", f"{type(exc).__name__}")


def _git_text(repo: Path, *args: str) -> str:
    result = _git(repo, *args)
    return result.stdout.strip() if result.returncode == 0 else ""


def legacy_repo_key(repo: Path) -> str:
    """Exact compatibility with profiles.repo_key's former realpath key."""
    real = str(Path(repo).resolve())
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in Path(real).name)[:40] or "repo"
    return f"{name}-{_hash(real)[:12]}"


def normalize_remote(remote: str, *, relative_to: Path | None = None) -> str:
    """Credential-free comparison form; HTTPS and SSH for the same host/path agree.

    Userinfo, query and fragment never participate. Unsupported helper transports
    are opaque hashes, not executable commands. Local paths are absolute. In scp
    syntax, ``host:/abs`` (absolute on the host) and ``host:rel`` stay distinct,
    except on the known forges, which treat both as the same project path.
    """
    value = remote.strip()
    if not value:
        return ""
    if "::" in value and "://" not in value:
        return "opaque:" + _hash(value)
    absolute = False
    if "://" in value:
        try:
            parsed = urlsplit(value)
            if parsed.scheme.lower() == "file":
                # Remote file hosts are not treated as paths on this machine.
                if parsed.hostname not in (None, "", "localhost"):
                    return "opaque:" + _hash(value)
                return "local:" + str((Path(relative_to or Path.cwd()) / unquote(parsed.path)).resolve())
            host = (parsed.hostname or "").lower()
            if not host:
                return "opaque:" + _hash(value)
            port = parsed.port
            default_port = {"ssh": 22, "git+ssh": 22, "ssh+git": 22, "http": 80, "https": 443, "git": 9418}.get(parsed.scheme.lower())
            port_part = f":{port}" if port and port != default_port else ""
            path = parsed.path
        except ValueError:
            return "opaque:" + _hash(value)
    else:
        # scp-like syntax (git@host:org/repo), not a filesystem path or drive letter.
        match = re.fullmatch(r"(?:[^/@:\s]+@)?(\[[^\]\s]+\]|[^/:\s]+):(.+)", value)
        if match and not value.startswith(("/", "./", "../", "~")) and not re.fullmatch(r"[A-Za-z]", match[1]):
            host, path, port_part = match[1].strip("[]").lower(), match[2].split("?", 1)[0].split("#", 1)[0], ""
            absolute = path.startswith("/")
        else:
            return "local:" + str((Path(relative_to or Path.cwd()) / Path(value).expanduser()).resolve())
    path = re.sub(r"/+", "/", path).strip("/")
    forge = FORGE_HOSTS.get(host)
    if forge:
        host, port_part, absolute, path = forge, "", False, path.lower()
    if path.endswith(".git"):
        path = path[:-4]
    return f"remote:{host}{port_part}/{'/' if absolute else ''}{path}"


def _inode(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{st.st_dev}:{st.st_ino}"


@dataclass(frozen=True)
class _Observation:
    """What one checkout says about itself; computed without writing anything."""

    repo: Path                  # worktree top level, or the git directory of a bare repository
    common: Path | None         # common git directory (shared by worktrees); None outside git
    shallow: bool
    kind: str                   # remote | local | common | path
    basis: str                  # normalized remote, or "common-dir path\0inode", or the path
    basis_repo: Path            # repository whose history backs the basis (followed local upstream)
    basis_inode: str | None     # common-directory inode of the basis repository (no-remote bases)
    remote_name: str | None
    common_inode: str | None
    worktree_inode: str | None

    @property
    def is_git(self) -> bool:
        return self.common is not None

    @property
    def basis_digest(self) -> str:
        return _digest("basis", self.kind, self.basis)

    @property
    def checkout_digest(self) -> str:
        return _digest("common", str(self.common or self.repo))

    @property
    def inode_digest(self) -> str | None:
        return _digest("inode", self.common_inode) if self.common_inode else None

    @property
    def basis_inode_digest(self) -> str | None:
        return _digest("inode", self.basis_inode) if self.basis_inode and self.basis_inode != self.common_inode else None

    @property
    def worktree_digest(self) -> str:
        return _digest("worktree", self.worktree_inode or str(self.repo))


def _remotes(repo: Path) -> dict[str, str]:
    result = _git(repo, "config", "-z", "--get-regexp", r"^remote\..*\.url$")
    remotes: dict[str, str] = {}
    for entry in result.stdout.split("\0") if result.returncode == 0 else ():
        name_key, _, value = entry.partition("\n")
        if name_key.startswith("remote.") and name_key.endswith(".url") and value.strip():
            remotes.setdefault(name_key[len("remote."):-len(".url")], value.strip())
    return remotes


def _observe(repo: Path, *, _seen: frozenset[Path] = frozenset()) -> _Observation:
    repo = Path(repo).resolve()
    info = _git(repo, "rev-parse", "--is-bare-repository", "--is-shallow-repository", "--git-common-dir", "--show-toplevel")
    if info.returncode != 0:  # bare repositories have no top level
        info = _git(repo, "rev-parse", "--is-bare-repository", "--is-shallow-repository", "--git-common-dir")
    lines = info.stdout.splitlines() if info.returncode == 0 else []
    if len(lines) < 3:
        inode = _inode(repo)
        return _Observation(repo, None, False, "path", str(repo), repo, None, None, None, inode)
    bare, shallow = lines[0] == "true", lines[1] == "true"
    common = (repo / lines[2]).resolve()
    top = common if bare else (Path(lines[3]).resolve() if len(lines) > 3 else repo)
    common_inode, worktree_inode = _inode(common), _inode(top)
    remotes = _remotes(top)
    name = "origin" if "origin" in remotes else min(remotes, default=None)
    if name is None:
        return _Observation(top, common, shallow, "common", f"{common}\0{common_inode}", top, common_inode, None,
                            common_inode, worktree_inode)
    normalized = normalize_remote(remotes[name], relative_to=top)
    if normalized.startswith("local:"):
        upstream = Path(normalized[len("local:"):])
        if len(_seen) < 4 and common not in _seen and upstream.exists():
            sub = _observe(upstream, _seen=_seen | {common})
            if sub.is_git and sub.common != common:
                return _Observation(top, common, shallow, sub.kind, sub.basis, sub.basis_repo, sub.basis_inode, name,
                                    common_inode, worktree_inode)
        return _Observation(top, common, shallow, "local", normalized, top, None, name, common_inode, worktree_inode)
    return _Observation(top, common, shallow, "remote", normalized, top, None, name, common_inode, worktree_inode)


def _root_commits(repo: Path) -> tuple[str, ...]:
    """History roots across all refs (capped); recorded as a check, never used as the key."""
    result = _git(repo, "rev-list", "--max-parents=0", f"--max-count={ROOT_COMMIT_CAP}", "--all", timeout=10)
    if result.returncode != 0:
        return ()
    return tuple(sorted({line for line in result.stdout.split() if _FULL_SHA.fullmatch(line)}))


def _commits_present(repo: Path, commits: Sequence[str]) -> set[str]:
    wanted = [c for c in commits if _FULL_SHA.fullmatch(c)]
    if not wanted:
        return set()
    result = _git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)", input="".join(c + "\n" for c in wanted))
    return {line.split()[0] for line in result.stdout.splitlines() if line.endswith(" commit")}


def _new_key(obs: _Observation, salt: str | None = None) -> str:
    prefix = "path-" if obs.kind == "path" else "git-"
    return prefix + _digest("key", obs.kind, obs.basis, *(("salt", salt) if salt else ()))[:24]


def _empty_table() -> dict[str, Any]:
    return {"schema": ALIAS_SCHEMA, "identities": {}, "checkouts": {}, "inodes": {}, "keys": {},
            "bindings": {}, "migrations": {}, "overrides": {}}


def _valid_table(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or raw.get("schema") != ALIAS_SCHEMA:
        return None
    table = _empty_table()
    for name in table:
        if name == "schema":
            continue
        value = raw.get(name, {})
        if not isinstance(value, dict):
            return None
        table[name] = value
    return table


def _notice(kind: str, obs: _Observation | None = None, **keys: str | None) -> dict[str, Any]:
    keys = {k: v for k, v in keys.items() if v}
    messages = {
        "identity_conflict": "this checkout keeps its registered memory {chosen_key}; its remote identity is registered "
                             "to {other_key}. Choose with `evoh daily memory reconcile --use KEY`.",
        "remote_changed": "a checkout at this location was registered as {previous_key} under a different remote; this "
                          "checkout now uses {chosen_key}. If it is the same repository (a renamed remote), run "
                          "`evoh daily memory reconcile --use {previous_key}`.",
        "registration_not_reused": "an earlier registration ({previous_key}) does not share history with this "
                                   "checkout and was not reused.",
        "basis_changed": "this checkout's identity changed (for example a remote was added); it keeps {chosen_key}.",
        "binding_stale": "an operator binding to {other_key} was made for another remote and is ignored.",
        "history_mismatch": "none of the root commits recorded for {chosen_key} exist in this checkout.",
        "alias_table_unreadable": "the repository alias table is unreadable; routing uses the computed identity.",
        "alias_table_v1_ignored": "a 12-16 (v1) alias table is ignored; v2 routing uses the computed identity.",
        "alias_table_moved_aside": "an unreadable or v1 alias table was moved aside to {other_key}.",
        "rollback_receipt_missing": "a routing rollback names a missing migration receipt and is ignored.",
    }
    row: dict[str, Any] = {"kind": kind, **keys, "message": messages[kind].format_map({"chosen_key": "?", "other_key": "?",
                                                                                     "previous_key": "?", **keys})}
    if kind in RECEIPT_KINDS and obs is not None:
        row["checkout"] = obs.checkout_digest
        row["basis"] = obs.basis_digest
        row["id"] = _hash(json.dumps([kind, obs.checkout_digest, obs.basis_digest, keys], sort_keys=True))
    return row


class _History:
    """Root-commit check against registered keys, cached per resolution."""

    def __init__(self, obs: _Observation, table: Mapping[str, Any]) -> None:
        self.obs, self.table, self._cache = obs, table, {}

    def roots(self, key: str) -> list[str]:
        entry = self.table["keys"].get(key)
        value = entry.get("roots") if isinstance(entry, dict) else None
        return [r for r in value if isinstance(r, str)] if isinstance(value, list) else []

    def __call__(self, key: str) -> bool:
        if key not in self._cache:
            roots = self.roots(key)
            # A key registered before its first commit cannot be checked; a shallow
            # checkout may lack the true roots. Neither is evidence of a different repository.
            self._cache[key] = not roots or self.obs.shallow or bool(_commits_present(self.obs.basis_repo, roots))
        return self._cache[key]


def _registration(table: Mapping[str, Any], obs: _Observation) -> dict[str, Any] | None:
    for section, digest in (("checkouts", obs.checkout_digest), ("inodes", obs.inode_digest), ("inodes", obs.basis_inode_digest)):
        row = table[section].get(digest) if digest else None
        if isinstance(row, dict) and isinstance(row.get("key"), str) and _KEY.fullmatch(row["key"]):
            return row
    return None


def _resolve(obs: _Observation, table: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]], str | None]:
    """(key, notices, stale identity key) for one checkout; pure apart from the history check."""
    notices: list[dict[str, Any]] = []
    history = _History(obs, table)
    binding = table["bindings"].get(obs.checkout_digest)
    if isinstance(binding, dict) and isinstance(binding.get("key"), str) and _KEY.fullmatch(binding["key"]):
        if binding.get("basis") == obs.basis_digest:
            return binding["key"], notices, None
        notices.append(_notice("binding_stale", other_key=binding["key"]))
    identity_key = table["identities"].get(obs.basis_digest)
    identity_key = identity_key if isinstance(identity_key, str) and _KEY.fullmatch(identity_key) else None
    stale = None
    salt = None
    if identity_key and obs.kind != "remote" and not history(identity_key):
        # A no-remote identity is path-and-inode based; a reused inode is not proof.
        notices.append(_notice("registration_not_reused", obs, previous_key=identity_key))
        stale, identity_key = identity_key, None
        salt = ",".join(_root_commits(obs.basis_repo)) or "unborn"
    reg = _registration(table, obs)
    if reg is not None and reg["key"] != identity_key and reg["key"] != stale:
        if reg.get("kind") == "remote" and obs.kind == "remote" and reg.get("basis") != obs.basis_digest:
            # Never let a location or inode alias override a different remote identity (forks).
            chosen = identity_key or _new_key(obs, salt)
            notices.append(_notice("remote_changed", obs, previous_key=reg["key"], chosen_key=chosen))
            return chosen, notices, stale
        if history(reg["key"]):
            if identity_key:
                notices.append(_notice("identity_conflict", obs, chosen_key=reg["key"], other_key=identity_key))
            elif reg.get("basis") != obs.basis_digest:
                notices.append(_notice("basis_changed", chosen_key=reg["key"]))
            return reg["key"], notices, stale
        notices.append(_notice("registration_not_reused", obs, previous_key=reg["key"]))
    key = identity_key or _new_key(obs, salt)
    if obs.kind == "remote" and history.roots(key) and not history(key):
        notices.append(_notice("history_mismatch", chosen_key=key))
    return key, notices, stale


def _read_table(root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read-only; never raises. Invalid or 12-16 tables route by computed identity."""
    path = root / ALIAS_FILE
    if not path.is_file():
        return _empty_table(), []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_table(), [_notice("alias_table_unreadable")]
    if isinstance(raw, dict) and raw.get("schema") == "evoh.repo_aliases/v1":
        return _empty_table(), [_notice("alias_table_v1_ignored")]
    table = _valid_table(raw)
    return (table, []) if table is not None else (_empty_table(), [_notice("alias_table_unreadable")])


def _read_table_for_update(root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Under the migration lock: keep the bytes of an unusable table, then start a new one."""
    table, notices = _read_table(root)
    if notices:
        path = root / ALIAS_FILE
        aside = path.with_name(f"{ALIAS_FILE}.{int(time.time())}-{uuid.uuid4().hex[:8]}.aside")
        os.replace(path, aside)
        _sync_directory(root)
        notices = [_notice("alias_table_moved_aside", other_key=aside.name)]
    return table, notices


@dataclass(frozen=True)
class RepositoryIdentity:
    key: str
    root_commits: tuple[str, ...]
    locator_digest: str
    aliases: tuple[str, ...]
    is_git: bool
    basis: str = "path"
    notices: tuple[dict[str, Any], ...] = ()


def repository_identity(repo: Path, *, data_root: Path | None = None) -> RepositoryIdentity:
    """Compute identity and resolve registrations. Read-only; never raises on conflicts.

    ``migrate_path_data`` registers aliases. Pass the same data_root when resolving
    no-remote moves; .key is filesystem-safe.
    """
    obs = _observe(repo)
    table, notices = _read_table(_data_root(data_root))
    key, resolved, _stale = _resolve(obs, table)
    aliases = tuple(a for a in ("identity:" + obs.basis_digest, "checkout:" + obs.checkout_digest,
                                obs.inode_digest and "inode:" + obs.inode_digest, "worktree:" + obs.worktree_digest) if a)
    return RepositoryIdentity(key, _root_commits(obs.basis_repo) if obs.is_git else (), obs.basis_digest, aliases, obs.is_git,
                              obs.kind, tuple(notices + resolved))


def _mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _write_json(path: Path, value: Any) -> None:
    _mkdir(path.parent)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(value, fh, sort_keys=True, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _sync_directory(path.parent)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _migration_lock(root: Path) -> Iterator[None]:
    with _LOCK:
        _mkdir(root)
        fd = os.open(root / ".repository-aliases.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield


def _copy_tree(source: Path, destination: Path) -> None:
    """Atomic publication of a private, independent copy; never follow symlinks."""
    if source.is_symlink() or not source.is_dir():
        raise ValueError("refused symlink or non-directory legacy repository data")
    entries = sorted(source.rglob("*"))
    if any(p.is_symlink() or not (p.is_dir() or p.is_file()) for p in entries):
        raise ValueError("refused symlink or special file in legacy repository data")
    _mkdir(destination.parent)
    staging = destination.with_name(f".{destination.name}.copy-{uuid.uuid4().hex}")
    _mkdir(staging)
    for entry in entries:
        target = staging / entry.relative_to(source)
        if entry.is_dir():
            _mkdir(target)
        else:
            _mkdir(target.parent)
            # Source stores must be quiescent during migration; never rewrite them.
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as dst, entry.open("rb") as src:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
    for directory in sorted((p for p in staging.rglob("*") if p.is_dir()), reverse=True):
        _sync_directory(directory)
    _sync_directory(staging)
    if destination.is_symlink() or (destination.exists() and (not destination.is_dir() or any(destination.iterdir()))):
        raise FileExistsError("migration destination already exists; private staging copy retained")
    os.rename(staging, destination)
    _sync_directory(destination.parent)


@dataclass(frozen=True)
class MemorySource:
    root: Path  # ExplicitStoreBackend root, not its nested store directory
    scopes: tuple[str, ...]
    conflict: bool = False


@dataclass(frozen=True)
class MigrationResult:
    key: str
    root: Path
    legacy_key: str
    copied: bool
    conflicts: tuple[Path, ...]
    read_sources: tuple[MemorySource, ...]
    receipt: Path | None = None
    rolled_back: bool = False
    notices: tuple[dict[str, Any], ...] = ()
    # Directories that may hold this repository's earlier rows (legacy copies, conflict
    # snapshots, the canonical store during a rollback): used to keep stored splits.
    related_roots: tuple[Path, ...] = ()


def _receipt_path(root: Path, token: str) -> Path:
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("invalid migration receipt reference")
    return root / "daily" / "migrations" / f"{token}.json"


def _all_receipts(root: Path) -> list[tuple[str, dict[str, Any]]]:
    directory = root / "daily" / "migrations"
    out = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        row = _read_json(path)
        if isinstance(row, dict) and row.get("phase") == "done" and isinstance(row.get("source_key"), str):
            out.append((path.stem, row))
    return out


def _receipts(root: Path, key: str) -> list[dict[str, Any]]:
    return [row for _token, row in _all_receipts(root) if row.get("target_key") == key]


def _merged_tokens(root: Path, key: str) -> set[str]:
    directory = root / "daily" / RECONCILE_DIR
    tokens = set()
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        row = _read_json(path)
        if isinstance(row, dict) and row.get("target_key") == key and row.get("source_kind") == "migration_conflict":
            tokens.add(str(row.get("source")))
    return tokens


def _sources(root: Path, key: str) -> tuple[tuple[MemorySource, ...], tuple[Path, ...], tuple[Path, ...]]:
    scopes = [f"daily/{key}"]
    conflicts: list[Path] = []
    sources: list[MemorySource] = []
    related: list[Path] = []
    merged = _merged_tokens(root, key)
    for token, row in _all_receipts(root):
        if row.get("target_key") != key:
            continue
        if row.get("kind") == "copy":
            scopes.append(f"daily/{row['source_key']}")
            related.append(root / "repos" / row["source_key"])
        elif isinstance(row.get("copy_rel"), str):
            path = root / row["copy_rel"]
            related.append(path)
            if token in merged or not path.is_dir():
                continue  # merged into the canonical store with provenance, or deleted by reset
            conflicts.append(path)
            sources.append(MemorySource(path / "memory", (f"daily/{row['source_key']}",), True))
    canonical = MemorySource(root / "repos" / key / "memory", tuple(dict.fromkeys(scopes)))
    return (canonical, *sources), tuple(conflicts), tuple(related)


def _rolled_back(root: Path, table: Mapping[str, Any], obs: _Observation) -> tuple[MigrationResult | None, bool]:
    token = table["overrides"].get(obs.worktree_digest)
    if not token:
        return None, False
    try:
        receipt = _receipt_path(root, token)
    except ValueError:
        return None, True
    row = _read_json(receipt)
    if not isinstance(row, dict) or not isinstance(row.get("source_key"), str):
        return None, True
    old_key = row["source_key"]
    related = (root / "repos" / row["target_key"],) if isinstance(row.get("target_key"), str) else ()
    return MigrationResult(old_key, root / "repos" / old_key, old_key, False, (),
                           (MemorySource(root / "repos" / old_key / "memory", (f"daily/{old_key}",)),), receipt, True,
                           related_roots=related), False


def _register(table: dict[str, Any], obs: _Observation, key: str, stale: str | None, notices: Sequence[Mapping[str, Any]]) -> None:
    conflict = any(n["kind"] == "identity_conflict" for n in notices)
    if stale is not None and table["identities"].get(obs.basis_digest) == stale:
        table["identities"][obs.basis_digest] = key
    elif not conflict:
        table["identities"].setdefault(obs.basis_digest, key)
    row = {"key": key, "basis": obs.basis_digest, "kind": obs.kind}
    previous = table["checkouts"].get(obs.checkout_digest)
    table["checkouts"][obs.checkout_digest] = row
    if obs.inode_digest:
        table["inodes"][obs.inode_digest] = row
    entry = table["keys"].setdefault(key, {})
    if not isinstance(entry, dict):
        entry = table["keys"][key] = {}
    roots = [r for r in entry.get("roots", []) if isinstance(r, str)] if isinstance(entry.get("roots"), list) else []
    if obs.is_git and (not roots or not isinstance(previous, dict) or previous.get("key") != key):
        roots = sorted(set(roots) | set(_root_commits(obs.basis_repo)))[:ROOT_COMMIT_CAP]
    entry["roots"] = roots
    entry["kinds"] = sorted(set(entry.get("kinds", []) if isinstance(entry.get("kinds"), list) else []) | {obs.kind})


def _identity_receipt_path(root: Path, notice_id: str) -> Path:
    return root / "daily" / CONFLICT_DIR / f"{notice_id}.json"


def _write_identity_receipts(root: Path, notices: Sequence[Mapping[str, Any]]) -> None:
    for notice in notices:
        if notice["kind"] not in RECEIPT_KINDS or "id" not in notice:
            continue
        path = _identity_receipt_path(root, notice["id"])
        if path.exists():
            continue
        _write_json(path, {"schema": "evoh.identity_conflict/v1", "status": "open", "created_at": time.time(), **notice})


def identity_receipts(root: Path, *, checkout: str | None = None, key: str | None = None) -> list[dict[str, Any]]:
    directory = Path(root) / "daily" / CONFLICT_DIR
    rows = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        row = _read_json(path)
        if not isinstance(row, dict) or row.get("schema") != "evoh.identity_conflict/v1":
            continue
        keys = {row.get("chosen_key"), row.get("previous_key"), row.get("other_key")}
        if (checkout is None or row.get("checkout") == checkout) and (key is None or key in keys):
            rows.append(row)
    return rows


def migrate_path_data(repo: Path, data_root: Path | None = None, *, resume: bool = False,
                      _observation: _Observation | None = None) -> MigrationResult:
    """Register aliases and copy old path-keyed data on first use (quiescent writers).

    A second store is NEVER merged into an existing store, even if its filenames
    appear disjoint. It receives a private conflict snapshot and read-source entry.
    Existing legacy scopes remain valid: callers must search ``read_sources``.
    ``resume=True`` explicitly clears a previous routing rollback. Identity
    disagreements never raise: they are resolved conservatively and receipted.
    """
    root = _data_root(data_root)
    obs, legacy = _observation or _observe(repo), legacy_repo_key(repo)
    with _migration_lock(root):
        table, table_notices = _read_table_for_update(root)
        if resume:
            table["overrides"].pop(obs.worktree_digest, None)
        rolled, missing = _rolled_back(root, table, obs)
        if rolled is not None:
            return rolled
        if missing:
            table["overrides"].pop(obs.worktree_digest, None)
            table_notices.append(_notice("rollback_receipt_missing"))
        key, notices, stale = _resolve(obs, table)
        notices = table_notices + notices
        _register(table, obs, key, stale, notices)
        _write_json(root / ALIAS_FILE, table)
        _write_identity_receipts(root, notices)
        destination, source = root / "repos" / key, root / "repos" / legacy
        if destination.is_symlink():
            raise ValueError("refused symlink repository-data destination")
        receipt: Path | None = None
        copied = False
        if legacy != key and (source.exists() or source.is_symlink()):
            token = _hash(key + "\0" + legacy)
            receipt = _receipt_path(root, token)
            if receipt.exists():
                row = json.loads(receipt.read_text(encoding="utf-8"))
            else:
                kind = "conflict" if destination.exists() and (not destination.is_dir() or any(destination.iterdir())) else "copy"
                target = destination if kind == "copy" else root / "daily" / "migration-conflicts" / key / token
                row = {"schema": "evoh.path_migration/v1", "source_key": legacy, "target_key": key,
                       "kind": kind, "copy_rel": str(target.relative_to(root)), "phase": "intent"}
                _write_json(receipt, row)
            if row["phase"] != "done":
                target = root / row["copy_rel"]
                if not target.exists() or (target.is_dir() and not any(target.iterdir())):
                    _copy_tree(source, target)
                    copied = True
                # A published target after an interrupted intent is already a full copy.
                _write_json(receipt, {**row, "phase": "done"})
            table["migrations"][obs.worktree_digest] = token
            _write_json(root / ALIAS_FILE, table)
        _mkdir(destination)
        sources, conflicts, related = _sources(root, key)
        return MigrationResult(key, destination, legacy, copied, conflicts, sources, receipt,
                               notices=tuple(notices), related_roots=related)


def rollback_path_migration(repo: Path, data_root: Path | None = None) -> MigrationResult:
    """Route this checkout back to its untouched legacy store; delete no data.

    New canonical-store writes are intentionally not merged into the old store.
    They remain at the canonical path and are visible again after explicit resume.
    """
    root = _data_root(data_root)
    obs, legacy = _observe(repo), legacy_repo_key(repo)
    with _migration_lock(root):
        table, _notices = _read_table_for_update(root)
        key, _notices, _stale = _resolve(obs, table)
        token = table["migrations"].get(obs.worktree_digest, _hash(key + "\0" + legacy))
        receipt = _receipt_path(root, token)
        if not receipt.is_file():
            raise FileNotFoundError("no preserved path-keyed migration for this checkout")
        row = json.loads(receipt.read_text(encoding="utf-8"))
        if not (root / "repos" / row["source_key"]).is_dir():
            raise FileNotFoundError("preserved path-keyed migration data is missing")
        if row.get("phase") != "done":
            raise ValueError("migration is incomplete; complete it before rollback")
        table["overrides"][obs.worktree_digest] = token
        _write_json(root / ALIAS_FILE, table)
    return migrate_path_data(repo, root)


def _has_own_git(repo: Path) -> bool:
    return (repo / ".git").exists() or (
        (repo / "HEAD").is_file() and (repo / "objects").is_dir()
        and _git_text(repo, "rev-parse", "--is-bare-repository") == "true")


def repository_data_layout(repo: Path, data_root: Path | None = None, *, migrate: bool = False) -> MigrationResult:
    """Resolve daily routing, optionally migrating an actual git repository root.

    A directory without its own git metadata retains its exact legacy path key.
    In particular, exported controlled workspaces must not inherit an enclosing
    research repository's identity or create migration state on a read path.
    With migrate=False this function never creates directories, writes aliases or
    raises on identity disagreements; it reports them in ``notices``.
    """
    repo, root = Path(repo).resolve(), _data_root(data_root)
    legacy = legacy_repo_key(repo)
    obs = _observe(repo) if _has_own_git(repo) else None
    if obs is None or not obs.is_git:
        # No git metadata of its own, or metadata git cannot read (a placeholder `.git`).
        path = root / "repos" / legacy
        return MigrationResult(legacy, path, legacy, False, (),
                               (MemorySource(path / "memory", (f"daily/{legacy}",)),))
    if migrate:
        return migrate_path_data(repo, root, _observation=obs)
    table, notices = _read_table(root)
    rolled, missing = _rolled_back(root, table, obs)
    if rolled is not None:
        return rolled
    if missing:
        notices.append(_notice("rollback_receipt_missing"))
    key, resolved, _stale = _resolve(obs, table)
    sources, conflicts, related = _sources(root, key)
    return MigrationResult(key, root / "repos" / key, legacy, False, conflicts, sources,
                           notices=tuple(notices + resolved), related_roots=related)


def prior_split_row(data: Any, session_id: str) -> dict[str, Any] | None:
    """A split stored for this session before a migration, conflict copy or rollback."""
    for directory in getattr(data, "related_roots", ()) or ():
        path = Path(directory) / "splits.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("session_id") == session_id and row.get("split"):
                return row
    return None


def reset_plan(data: Any) -> dict[str, Any]:
    """Directories and receipts that ``daily reset`` deletes besides ``data.root`` (P6-M3).

    These are the legacy path-keyed copies and the migration-conflict snapshots named
    in the migration receipts of this repository's key (and, during a routing rollback,
    the canonical store it was rolled back from). Nothing is deleted here.
    """
    root = _data_root(getattr(data, "data_root", None))
    keys = {data.key}
    if getattr(data, "rolled_back", False) and getattr(data, "migration_receipt", None):
        row = _read_json(Path(data.migration_receipt))
        if isinstance(row, dict) and isinstance(row.get("target_key"), str) and _KEY.fullmatch(row["target_key"]):
            keys.add(row["target_key"])
    own = Path(data.root).resolve()
    directories: list[dict[str, Any]] = []
    seen: set[Path] = {own}

    def add(path: Path, label: str, token: str | None) -> None:
        resolved = path.resolve() if not path.is_symlink() else path
        if resolved in seen or not resolved.is_relative_to(root.resolve()):
            return
        seen.add(resolved)
        if path.is_dir() and not path.is_symlink():
            directories.append({"path": path, "label": label, "token": token})

    for key in sorted(keys - {data.key}):
        add(root / "repos" / key, f"canonical-{key}", None)
    tokens: list[str] = []
    for token, row in _all_receipts(root):
        if row.get("target_key") not in keys:
            continue
        tokens.append(token)
        add(root / "repos" / row["source_key"], f"legacy-{row['source_key']}", token)
        if row.get("kind") != "copy" and isinstance(row.get("copy_rel"), str):
            add(root / row["copy_rel"], f"conflict-{token[:16]}", token)
    return {"keys": sorted(keys), "directories": directories, "receipts": tokens}


def finish_reset(data: Any, plan: Mapping[str, Any], kept_tokens: Sequence[str] = ()) -> int:
    """After deletion: drop the receipts of deleted copies and the routing entries that name them."""
    root = _data_root(getattr(data, "data_root", None))
    drop = {t for t in plan["receipts"] if t not in set(kept_tokens)}
    removed = 0
    with _migration_lock(root):
        for token in sorted(drop):
            path = _receipt_path(root, token)
            if path.is_file():
                path.unlink()
                removed += 1
        directory = root / "daily" / RECONCILE_DIR
        for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
            row = _read_json(path)
            if isinstance(row, dict) and row.get("target_key") in set(plan["keys"]):
                path.unlink()
                removed += 1
        table, _notices = _read_table(root)
        if (root / ALIAS_FILE).is_file() and _valid_table(_read_json(root / ALIAS_FILE)) is not None:
            for section in ("migrations", "overrides"):
                table[section] = {k: v for k, v in table[section].items() if v not in drop}
            _write_json(root / ALIAS_FILE, table)
    return removed


# --------------------------------------------------------------------------------------------------
# Dependency manifests
# --------------------------------------------------------------------------------------------------


def _manifest_paths(repo: Path) -> list[Path]:
    result = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if result.returncode == 0:
        candidates = [repo / name for name in result.stdout.split("\0") if name]
    else:
        candidates = []
        for directory, dirs, names in os.walk(repo, followlinks=False):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not (Path(directory) / d).is_symlink()]
            candidates.extend(Path(directory) / name for name in names)
    return sorted({p for p in candidates if not _SKIP_DIRS.intersection(p.relative_to(repo).parts[:-1])
                   and (p.name in _MANIFESTS or fnmatch.fnmatchcase(p.name, "requirements*.txt"))
                   and p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(repo)})


def _manifest_state(repo: Path) -> tuple[str, dict[str, str]]:
    repo = Path(repo).resolve()
    digest = hashlib.sha256(b"evoh.dependencies/v1\0")
    per_dir: dict[str, Any] = {}
    for path in _manifest_paths(repo):
        rel = path.relative_to(repo)
        content = hashlib.sha256(path.read_bytes()).digest()
        digest.update(rel.as_posix().encode() + b"\0")
        digest.update(content)
        directory = rel.parent.as_posix()
        per_dir.setdefault("" if directory == "." else directory, hashlib.sha256(b"evoh.dependencies.dir/v1\0")).update(
            rel.name.encode() + b"\0" + content)
    return "sha256:" + digest.hexdigest(), {d: h.hexdigest()[:12] for d, h in sorted(per_dir.items())}


def _pack_fingerprint(overall: str, per_dir: Mapping[str, str]) -> str:
    if not per_dir or len(per_dir) > MANIFEST_DIR_CAP:
        return overall
    return overall + "".join(f";{quote(d or '.', safe='/._-')}={h}" for d, h in sorted(per_dir.items()))


def _parse_fingerprint(value: str) -> tuple[str, dict[str, str] | None]:
    overall, *parts = str(value).split(";")
    per_dir: dict[str, str] = {}
    for part in parts:
        name, sep, digest = part.partition("=")
        if not sep:
            return overall, None
        directory = unquote(name)
        per_dir["" if directory == "." else directory] = digest
    return overall, per_dir if parts else None


def dependency_fingerprint(repo: Path) -> str:
    """Hash names and bytes of public dependency manifests/locks, including dirty files.

    No credential/config denylist files or external symlink targets are read.
    File order, checkout location and git metadata do not affect the result. The
    value starts with the whole-repository digest; per-directory digests follow
    (``;dir=hash``), so a change can be attributed to a directory subtree.
    """
    return _pack_fingerprint(*_manifest_state(repo))


def lesson_context(repo: Path, *, data_root: Path | None = None) -> dict[str, str]:
    """String-valued metadata accepted by LessonCandidate.applicability."""
    return {"repository_key": repository_data_layout(repo, data_root).key,
            "dependency_fingerprint": dependency_fingerprint(repo)}


# --------------------------------------------------------------------------------------------------
# Applicability
# --------------------------------------------------------------------------------------------------


def _field(value: Any, key: str, default: Any = None) -> Any:
    return value.get(key, default) if isinstance(value, Mapping) else getattr(value, key, default)


def _metadata(lesson: Any) -> dict[str, Any]:
    return dict(_field(lesson, "applicability", {}) or {})


_PATH_MENTION = re.compile(r"(?<![\w./:-])(?:\./)?((?:[\w.-]+/)+[\w.-]*)")


def _lesson_dirs(lesson: Any, meta: Mapping[str, Any]) -> tuple[str, ...]:
    explicit = meta.get("path_scope")
    if isinstance(explicit, str) and explicit.strip():
        values = explicit.split(",")
    else:
        text = f"{_field(lesson, 'cue', '') or ''} {_field(lesson, 'procedure', '') or ''}"
        values = [m.group(1) for m in _PATH_MENTION.finditer(text)]
    return tuple(sorted({v.strip().strip("/") for v in values if v.strip().strip("/") and ".." not in v.split("/")}))


def _overlaps(directory: str, lesson_dirs: Sequence[str]) -> bool:
    # A root manifest governs every lesson; a nested one only lessons in its subtree.
    return directory == "" or any(m == directory or m.startswith(directory + "/") or directory.startswith(m + "/")
                                  for m in lesson_dirs)


def _repo_languages(repo: Path) -> frozenset[str]:
    root = Path(repo)
    return frozenset(lang for lang, files in _LANGUAGE_MARKERS.items() if any((root / f).is_file() for f in files))


def _lesson_language(meta: Mapping[str, Any]) -> str | None:
    value = meta.get("language") or meta.get("source_language")
    if not value:
        scope = str(meta.get("source_scope") or "")
        value = scope.removeprefix("evoh/exec/") if scope.startswith("evoh/exec/") else None
    value = str(value or "").strip().lower()
    return None if value in ("", "generic") else value


class RetrievalContext:
    """Per-retrieval facts about the live checkout, each computed at most once (H9).

    HEAD, the reachable-commit set (one bounded ``rev-list``), commit existence (one
    ``cat-file --batch-check``) and the manifest state are shared by every lesson.
    Commits outside the bounded set are checked with cached git calls, at most
    ``EXPENSIVE_COMMIT_LIMIT`` distinct commits per retrieval; beyond that they are
    treated as unknown (the configured branch policy applies).
    """

    def __init__(self, repo: Path, *, accepted_keys: Sequence[str] | None = None, data_root: Path | None = None,
                 current_fingerprint: str | None = None, language: str | None = None) -> None:
        self.repo = Path(repo)
        self._accepted = frozenset(accepted_keys) if accepted_keys is not None else None
        self._data_root = data_root
        self._fingerprint = current_fingerprint
        self._language = language
        self._languages: frozenset[str] | None = None
        self._head: Any = _UNSET
        self._reachable: set[str] | None = None
        self._truncated = False
        self._present: dict[str, bool] = {}
        self._class: dict[str, str] = {}
        self._expensive = 0

    @classmethod
    def for_data(cls, data: Any, *, language: str | None = None) -> "RetrievalContext":
        keys = {data.key, *(scope[len("daily/"):] for source in data.memory_sources if not source.conflict
                            for scope in source.scopes if scope.startswith("daily/"))}
        return cls(data.repo_root, accepted_keys=sorted(keys), data_root=data.data_root, language=language)

    def accepted_keys(self) -> frozenset[str]:
        if self._accepted is None:
            layout = repository_data_layout(self.repo, self._data_root)
            self._accepted = frozenset({layout.key, *(scope[len("daily/"):] for source in layout.read_sources
                                                      if not source.conflict for scope in source.scopes
                                                      if scope.startswith("daily/"))})
        return self._accepted

    def languages(self) -> frozenset[str]:
        if self._languages is None:
            explicit = (self._language or "").strip().lower()
            self._languages = _repo_languages(self.repo) | ({explicit} if explicit and explicit != "generic" else set())
        return self._languages

    def dependency_state(self) -> tuple[str, dict[str, str] | None]:
        if self._fingerprint is None:
            self._fingerprint = dependency_fingerprint(self.repo)
        return _parse_fingerprint(self._fingerprint)

    def head(self) -> str | None:
        if self._head is _UNSET:
            out = _git(self.repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
            value = out.stdout.strip()
            self._head = value if out.returncode == 0 and _FULL_SHA.fullmatch(value) else None
        return self._head

    def _reachable_set(self) -> set[str]:
        if self._reachable is None:
            head = self.head()
            out = _git(self.repo, "rev-list", f"--max-count={ANCESTRY_SET_LIMIT}", head) if head else None
            self._reachable = set(out.stdout.split()) if out is not None and out.returncode == 0 else set()
            self._truncated = bool(head) and (out is None or out.returncode != 0 or len(self._reachable) >= ANCESTRY_SET_LIMIT)
        return self._reachable

    def prefetch(self, commits: Sequence[str]) -> None:
        """Resolve the existence of many commits with one batched call."""
        if self.head() is None:
            return
        reachable = self._reachable_set()
        wanted = sorted({c.lower() for c in commits if isinstance(c, str) and _FULL_SHA.fullmatch(c.lower())
                         and c.lower() not in reachable and c.lower() not in self._present})
        if wanted:
            present = _commits_present(self.repo, wanted)
            self._present.update({c: c in present for c in wanted})

    def _spend(self) -> bool:
        if self._expensive >= EXPENSIVE_COMMIT_LIMIT:
            return False
        self._expensive += 1
        return True

    def classify(self, commit: str) -> str:
        """ancestor | merged | other_branch | unrelated | unknown, relative to HEAD."""
        value = str(commit).strip().lower()
        if not _FULL_SHA.fullmatch(value):
            return "unknown"  # abbreviated, symbolic or option-like values are never resolved
        if value in self._class:
            return self._class[value]
        head = self.head()
        if head is None:
            return "unknown"
        if value in self._reachable_set():
            return self._class.setdefault(value, "ancestor")
        if value not in self._present:
            self.prefetch([value])
        if not self._present.get(value):
            return self._class.setdefault(value, "unknown")
        if not self._spend():
            return "unknown"
        if self._truncated:
            check = _git(self.repo, "merge-base", "--is-ancestor", value, head)
            if check.returncode == 0:
                return self._class.setdefault(value, "ancestor")
        base = _git(self.repo, "merge-base", value, head)
        if base.returncode == 1:
            return self._class.setdefault(value, "unrelated")
        merge_base = base.stdout.strip()
        if base.returncode != 0 or not _FULL_SHA.fullmatch(merge_base):
            return self._class.setdefault(value, "unknown")
        return self._class.setdefault(value, "merged" if self._content_merged(merge_base, value, head) else "other_branch")

    def _content_merged(self, merge_base: str, commit: str, head: str) -> bool:
        """The branch's final version of every path it changed is in HEAD (e.g. a squash merge)."""
        changed = _git(self.repo, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", merge_base, commit)
        paths = [p for p in changed.stdout.split("\0") if p] if changed.returncode == 0 else None
        if paths is None or len(paths) > 1000:
            return False
        if not paths:
            return True
        same = _git(self.repo, "diff", "--quiet", "--no-renames", "--no-ext-diff", "--no-textconv", commit, head, "--",
                    *(":(literal)" + p for p in paths))
        return same.returncode == 0


@dataclass(frozen=True)
class MemoryApplicability:
    applicable: bool
    rank_multiplier: float = 1.0
    caveats: tuple[str, ...] = ()
    ancestry: str = "unrestricted"
    dependency_changed: bool = False
    notes: tuple[str, ...] = field(default=())

    def __bool__(self) -> bool:
        return self.applicable


def memory_applicability(repo: Path, lesson: Any, *, other_branch: str = "caveat",
                         dependency_discount: float = DEPENDENCY_DISCOUNT,
                         data_root: Path | None = None, current_fingerprint: str | None = None,
                         context: RetrievalContext | None = None) -> MemoryApplicability:
    """Check a LessonRevision, candidate, or serialized mapping without changing it.

    A lesson learned at an ancestor of HEAD applies; so does one whose branch content
    is already in HEAD (a squash merge). A lesson from another branch that shares
    history, or from a commit this checkout lacks (shallow, unfetched), follows the
    ``other_branch`` policy: ``caveat`` (default) shows it at lower rank with a short
    note, ``suppress`` hides it. A lesson from unrelated history never applies.
    Legacy lessons with no commit/fingerprint stay usable, without fabricated proof.
    """
    if other_branch not in {"suppress", "caveat"}:
        raise ValueError("other_branch must be suppress or caveat")
    if not math.isfinite(dependency_discount) or not 0 <= dependency_discount <= 1:
        raise ValueError("dependency_discount must be in [0, 1]")
    ctx = context or RetrievalContext(repo, data_root=data_root, current_fingerprint=current_fingerprint)
    meta = _metadata(lesson)
    envelope = _field(lesson, "envelope", lesson)
    key = meta.get("repository_key")
    if key and key not in ctx.accepted_keys():
        return MemoryApplicability(False, 0.0, ("different repository",))
    language = _lesson_language(meta)
    if language and language not in ctx.languages():
        return MemoryApplicability(False, 0.0, ("different language",))
    caveats: list[str] = []
    notes: list[str] = []
    rank, ancestry = 1.0, "unrestricted"
    commit = _field(envelope, "valid_from_commit") or meta.get("valid_from_commit")
    if commit:
        ancestry = ctx.classify(str(commit))
        if ancestry == "unrelated":
            return MemoryApplicability(False, 0.0, ("unrelated history",), ancestry)
        if ancestry in ("other_branch", "unknown"):
            warning = "other branch" if ancestry == "other_branch" else "branch ancestry unavailable"
            if other_branch == "suppress":
                return MemoryApplicability(False, 0.0, (warning,), ancestry)
            caveats.append(warning)
            notes.append(ancestry)
            rank *= OTHER_BRANCH_DISCOUNT
    until = _field(envelope, "valid_until_commit")
    if until and ctx.classify(str(until)) == "ancestor":
        return MemoryApplicability(False, 0.0, ("lesson expired on this branch",), ancestry)
    fingerprint = meta.get("dependency_fingerprint") or _field(lesson, "dependency_fingerprint")
    changed = False
    if fingerprint:
        current_overall, current_dirs = ctx.dependency_state()
        lesson_overall, lesson_dirs = _parse_fingerprint(str(fingerprint))
        if lesson_overall != current_overall:
            if lesson_dirs is None or current_dirs is None:
                changed = True  # whole-repository fingerprint: no subtree attribution possible
            else:
                moved = {d for d in set(lesson_dirs) | set(current_dirs) if lesson_dirs.get(d) != current_dirs.get(d)}
                scope_dirs = _lesson_dirs(lesson, meta)
                changed = any(_overlaps(d, scope_dirs) for d in moved)
    if changed:
        caveats.append("dependency manifests changed; recheck this lesson")
        notes.append("dependency_changed")
        rank *= dependency_discount
    return MemoryApplicability(True, rank, tuple(caveats), ancestry, changed, tuple(notes))


def _apply(item: MemoryItem, check: MemoryApplicability) -> MemoryItem:
    branch = [BRANCH_NOTES[n] for n in check.notes if n in BRANCH_NOTES]
    procedure = item.procedure + ("".join(f" [{note}]" for note in branch))
    return replace(item, score=item.score * check.rank_multiplier, procedure=procedure,
                   notes=tuple(dict.fromkeys((*getattr(item, "notes", ()), *check.notes))))


def filter_memory_items(repo: Path, items: Sequence[MemoryItem], lesson_of: Callable[[str], Any], *,
                        other_branch: str = "caveat", data_root: Path | None = None,
                        dependency_discount: float = DEPENDENCY_DISCOUNT, context: RetrievalContext | None = None,
                        top_k: int | None = None) -> list[MemoryItem]:
    """Adapter for explicit-store and bank retrieval; filter BEFORE final top-k.

    Items are checked in descending raw score. Applicability only lowers scores, so
    once ``top_k`` items are kept, a raw score below the k-th kept score ends the
    scan: lower-ranked lessons cost no git calls.
    """
    ctx = context or RetrievalContext(repo, data_root=data_root)
    ordered = sorted(items, key=lambda m: (-m.score, m.item_id))
    lessons = {item.item_id: lesson_of(item.item_id) for item in ordered}
    commits = []
    for lesson in lessons.values():
        if lesson is not None:
            envelope = _field(lesson, "envelope", lesson)
            commits.extend(c for c in (_field(envelope, "valid_from_commit"), _field(envelope, "valid_until_commit")) if c)
    if commits:
        ctx.prefetch(commits)
    kept: list[MemoryItem] = []
    for item in ordered:
        if top_k is not None and len(kept) >= top_k and item.score < kept[top_k - 1].score:
            break
        lesson = lessons[item.item_id]
        if lesson is None:
            continue
        check = memory_applicability(repo, lesson, other_branch=other_branch, dependency_discount=dependency_discount,
                                     context=ctx)
        if check:
            kept.append(_apply(item, check))
            kept.sort(key=lambda m: (-m.score, m.item_id))
    return kept if top_k is None else kept[:top_k]


def retrieve_applicable(repo: Path, backend: ExplicitStoreBackend, query: str, *, scopes: Sequence[str],
                        as_of_time: float, top_k: int = 5, other_branch: str = "caveat",
                        data_root: Path | None = None, dependency_discount: float = DEPENDENCY_DISCOUNT,
                        context: RetrievalContext | None = None) -> list[MemoryItem]:
    """Daily-only retrieval without starvation by inapplicable top-scoring lessons.

    Do not use this to reinterpret recorded stream retrieval. The immutable store
    and its BM25/snapshot API remain unchanged.
    """
    if top_k <= 0:
        return []
    items = backend.retrieve_as_of(query, scopes=scopes, as_of_time=as_of_time, top_k=2 ** 31)
    return filter_memory_items(repo, items, backend.store.get_lesson, other_branch=other_branch,
                               data_root=data_root, dependency_discount=dependency_discount,
                               context=context, top_k=top_k)


# --------------------------------------------------------------------------------------------------
# Personal memory and daily recall
# --------------------------------------------------------------------------------------------------


def personal_data_root(data_root: Path | None = None) -> Path:
    """Separate cross-repository backend; calling this never creates a directory."""
    return _data_root(data_root) / "daily" / "personal"


def promote_personal_lesson(repo: Path, lesson: LessonRevision, data_root: Path | None = None, *,
                            operator_confirmed: bool = False, record_time: float | None = None) -> str:
    """Explicit operator-only copy of an active lesson; the source is never modified.

    The caller must enforce operator authority (a boolean is not authentication).
    Stream callers must select an active source revision, not a superseded one.
    This function is not a model tool or an automatic distillation destination.
    """
    if operator_confirmed is not True:
        raise PermissionError("personal memory requires explicit operator confirmation")
    from .daily_safety import redact_record
    from .memory_backend import ExplicitStoreBackend
    from .records import EvidenceChannels, EvidenceClass, LessonRevision, RecordStatus

    active_daily = not lesson.envelope.scope.startswith("daily/") or lesson.applicability_dict().get("daily_status") == "active"
    if (lesson.envelope.status != RecordStatus.ADMITTED or not active_daily or lesson.is_task_fact
            or lesson.forbidden_edit_flags or any(p.evidence_class in {EvidenceClass.V, EvidenceClass.F} for p in lesson.envelope.sources)):
        raise ValueError("lesson is not eligible for personal memory")
    source_key = repository_data_layout(repo, data_root).key
    lesson_id = "personal:" + _hash(source_key + "\0" + lesson.envelope.id)[:24]
    cleaned = redact_record(lesson.to_dict())
    if cleaned.get("redaction_drop"):
        raise ValueError("personal lesson redaction failed")
    clean = LessonRevision.from_dict(cleaned)
    meta = clean.applicability_dict()
    for name in ("repository_key", "dependency_fingerprint", "valid_from_commit"):
        if name in meta:
            meta["source_" + name] = meta.pop(name)
    meta.update(memory_level="personal", operator_promoted="true", daily_status="active", source_repository_key=source_key,
                source_lesson_id=clean.envelope.id)
    promoted = replace(clean, envelope=replace(clean.envelope, id=lesson_id, scope=PERSONAL_SCOPE,
                       status=RecordStatus.ADMITTED, record_time=time.time() if record_time is None else record_time,
                       valid_from_commit=None, valid_until_commit=None, supersedes=None, channels=EvidenceChannels()),
                       applicability=tuple(sorted(meta.items())))
    cleaned = redact_record(promoted.to_dict())
    if cleaned.get("redaction_drop"):
        raise ValueError("personal lesson redaction failed")
    promoted = LessonRevision.from_dict(cleaned)
    root = personal_data_root(data_root)
    _mkdir(root)
    backend = ExplicitStoreBackend(root)
    existing = backend.store.get_lesson(lesson_id)
    if existing is not None:
        if (existing.cue, existing.procedure, existing.envelope.sources) != (promoted.cue, promoted.procedure, promoted.envelope.sources):
            raise IdentityConflict("conflicting personal lesson revision; explicit new revision required")
        return lesson_id
    for pointer in promoted.envelope.sources:
        if not backend.store.has_pointer(pointer.pointer_id):
            backend.store.register_pointer(pointer.pointer_id, kind=pointer.kind, evidence_class=pointer.evidence_class)
    backend.store.admit_lesson(promoted)
    # The backend's pre-existing store writer uses ordinary umask; tighten new files.
    for path in root.rglob("*"):
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
    return lesson_id


def retrieve_personal(repo: Path, query: str, data_root: Path | None = None, *, as_of_time: float,
                      top_k: int = PERSONAL_TOP_K, language: str | None = None,
                      context: RetrievalContext | None = None) -> list[MemoryItem]:
    """Operator-promoted cross-repository lessons. A lesson with a language (for example
    an imported stream lesson) applies only where that language is live: the
    repository's markers, plus ``language`` when the caller knows it."""
    from .memory_backend import ExplicitStoreBackend

    root = personal_data_root(data_root)
    if not (root / "store" / "index.json").is_file():
        return []
    backend = ExplicitStoreBackend(root, readonly=True)
    ctx = context or RetrievalContext(repo, accepted_keys=(), data_root=data_root, language=language)
    return retrieve_applicable(repo, backend, query, scopes=[PERSONAL_SCOPE], as_of_time=as_of_time, top_k=top_k,
                               context=ctx)


def retrieve_daily_memory(data: Any, query: str, *, as_of_time: float, top_k: int = 5,
                          other_branch: str | None = None, dependency_discount: float = DEPENDENCY_DISCOUNT,
                          include_personal: bool = False, personal_top_k: int = PERSONAL_TOP_K,
                          extra: Sequence[tuple[ExplicitStoreBackend, str]] = (),
                          language: str | None = None) -> tuple[list[MemoryItem], list[MemoryItem]]:
    """Read-only daily recall adapter returning separate repository/personal lists.

    ``data`` is a RepoData. Conflicting migration snapshots require operator
    reconciliation and are not injected. Explicit extra executor stores retain
    their recorded retrieval semantics and are never opened writable here.
    The repository key, HEAD, ancestry and manifest state are computed once for
    the whole call. ``other_branch=None`` uses the default policy (``caveat``).
    """
    from .memory_backend import ExplicitStoreBackend

    if top_k <= 0:
        return [], []
    policy = other_branch or "caveat"
    context = RetrievalContext.for_data(data, language=language)
    items: list[MemoryItem] = []
    for source in data.memory_sources:
        if source.conflict or not (source.root / "store" / "index.json").is_file():
            continue
        backend = ExplicitStoreBackend(source.root, readonly=True)
        items.extend(retrieve_applicable(data.repo_root, backend, query, scopes=source.scopes,
                     as_of_time=as_of_time, top_k=top_k, other_branch=policy,
                     dependency_discount=dependency_discount, data_root=data.data_root, context=context))
    for backend, scope in extra:
        items.extend(backend.retrieve_as_of(query, scopes=[scope], as_of_time=as_of_time, top_k=top_k))
    # Keep one revision per (scope, id), without conflating ids from different scopes.
    unique = {(item.scope, item.item_id): item for item in items}
    repository = sorted(unique.values(), key=lambda item: (-item.score, item.item_id, item.scope))[:top_k]
    # Personal lessons carry no live repository key or commit; the shared context
    # adds only the language check (P6-L2).
    personal = retrieve_personal(data.repo_root, query, data.data_root, as_of_time=as_of_time, top_k=personal_top_k,
                                 language=language, context=context) if include_personal and personal_top_k > 0 else []
    return repository, personal


def record_daily_memory_event(data: Any, item: MemoryItem | str, kind: str, *, pointer: str,
                              record_time: float, event_id: str | None = None) -> str | None:
    """Route an event for a selected daily item to its own backend, never a stream.

    A MemoryItem routes by scope. For legacy sidecar exposure lists, an id is
    looked up in registered daily stores and must have exactly one source; its
    spelling is never used to guess the backend. Unknown items, ambiguous ids,
    conflict snapshots and executor-store scopes are refused, never misrouted.
    """
    from .daily_safety import redact_record
    from .memory_backend import ExplicitStoreBackend

    if isinstance(item, str):
        candidates = [source for source in data.memory_sources if not source.conflict]
        candidates.append(MemorySource(personal_data_root(data.data_root), (PERSONAL_SCOPE,)))
        found_sources = []
        for source in candidates:
            if not (source.root / "store" / "index.json").is_file():
                continue
            candidate = ExplicitStoreBackend(source.root, readonly=True).store.get_lesson(item)
            if candidate is not None and candidate.envelope.scope in source.scopes:
                found_sources.append((source.root, candidate.envelope.scope))
        if len(found_sources) != 1:
            raise ValueError("item has no unambiguous writable daily-memory source")
        root, scope = found_sources[0]
        item_id = item
    elif item.scope == PERSONAL_SCOPE:
        root = personal_data_root(data.data_root)
        item_id, scope = item.item_id, item.scope
    else:
        matches = [source for source in data.memory_sources if not source.conflict and item.scope in source.scopes]
        if len(matches) != 1:
            raise ValueError("item has no unambiguous writable daily-memory source")
        root = matches[0].root
        item_id, scope = item.item_id, item.scope
    if not (root / "store" / "index.json").is_file():
        raise ValueError("daily-memory source no longer exists")
    readonly = ExplicitStoreBackend(root, readonly=True)
    lesson = readonly.store.get_lesson(item_id)
    if lesson is None or lesson.envelope.scope != scope:
        raise ValueError("item does not belong to the selected daily-memory source")
    clean = redact_record({"pointer": pointer, "event_id": event_id})
    if clean.get("redaction_drop") or "pointer" not in clean:
        raise ValueError("daily-memory event redaction failed")
    return ExplicitStoreBackend(root).record_event(item_id, kind, pointer=clean["pointer"],
                                                  record_time=record_time, event_id=clean.get("event_id"))


def memory_block_note(items: Sequence[MemoryItem]) -> str:
    """One dependency caveat for a whole block, naming the affected lessons."""
    ids = [item.item_id for item in items if "dependency_changed" in getattr(item, "notes", ())]
    if not ids:
        return ""
    names = ", ".join(f"[{i}]" for i in ids)
    return (f"Dependency manifests changed since {names} {'was' if len(ids) == 1 else 'were'} learned; "
            f"recheck before relying on {'it' if len(ids) == 1 else 'them'}.")


def render_memory_levels(repository_items: Sequence[MemoryItem], personal_items: Sequence[MemoryItem], *,
                         max_chars: int = 4000, personal_max_chars: int = PERSONAL_MAX_CHARS,
                         personal_top_k: int = PERSONAL_TOP_K) -> tuple[str, list[MemoryItem]]:
    """Repository-first injection; personal memory gets a smaller, separate remainder.

    Return only actually rendered items, so exposure accounting cannot count an
    oversized lesson that was skipped. Personal scores never displace repo items.
    A dependency caveat is shown once per block, not on every lesson.
    """
    parts: list[str] = []
    shown: list[MemoryItem] = []
    for title, items, cap, limit in (
        ("Repository memory (verify before relying on it):", repository_items, max_chars, len(repository_items)),
        ("Personal cross-repository memory (operator promoted; verify locally):", personal_items,
         min(max(0, personal_max_chars), max(0, max_chars) // 4), max(0, personal_top_k)),
    ):
        remaining = max_chars - len("\n\n".join(parts)) - (2 if parts else 0)
        budget = min(remaining, cap)
        lines, selected = [title], []
        used = len(title)
        for item in items:
            if len(selected) >= limit:
                break
            line = f"- [{item.item_id}] {item.cue}: {item.procedure}"
            if used + 1 + len(line) <= budget:
                lines.append(line)
                selected.append(item)
                used += 1 + len(line)
        note = memory_block_note(selected)
        while selected and note and used + 1 + len(note) > budget:
            dropped = selected.pop()
            lines.pop()
            used -= 1 + len(f"- [{dropped.item_id}] {dropped.cue}: {dropped.procedure}")
            note = memory_block_note(selected)
        if selected:
            parts.append("\n".join([lines[0], *([note] if note else []), *lines[1:]]))
            shown.extend(selected)
    return "\n\n".join(parts), shown


# --------------------------------------------------------------------------------------------------
# Executor scopes
# --------------------------------------------------------------------------------------------------


def infer_language(repo: Path | None = None, runner: str | Sequence[str] | None = None, *,
                   profile_language: str = "generic") -> str:
    """Infer generic executor language from the runner, then unambiguous markers.

    Commands are parsed, NEVER executed. A non-generic profile stays authoritative;
    an unknown/polyglot repository stays generic instead of borrowing another scope.
    """
    if profile_language and profile_language != "generic":
        return profile_language
    if runner:
        try:
            tokens = shlex.split(runner) if isinstance(runner, str) else list(runner)
        except ValueError:
            tokens = []
        start = True
        for token in tokens:
            if token in {"&&", ";", "||", "|"}:
                start = True
                continue
            if not start:
                continue
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", token) or token in {"env", "uv", "poetry", "pipenv", "run"}:
                continue
            name = Path(token).name
            if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", name) or name in {"pytest", "tox", "pdm", "hatch"}:
                return "python"
            if name in {"node", "npm", "npx", "yarn", "pnpm", "bun", "jest", "vitest"}:
                return "node"
            if name == "go":
                return "go"
            if name in {"cargo", "rustc"}:
                return "rust"
            start = False
    if repo is not None:
        root = Path(repo)
        markers = {"python": ("pyproject.toml", "setup.py", "requirements.txt", "Pipfile"),
                   "node": ("package.json",), "go": ("go.mod", "go.work"), "rust": ("Cargo.toml",)}
        languages = [language for language, files in markers.items() if any((root / f).is_file() for f in files)]
        if len(languages) == 1:
            return languages[0]
    return "generic"


def executor_scope(repo: Path | None = None, runner: str | Sequence[str] | None = None, *,
                   profile_language: str = "generic", recorded_scope: str | None = None,
                   forced_scope: str | None = None) -> str:
    """New daily/generic scope only; explicit recorded/forced scopes are immutable."""
    if recorded_scope is not None and forced_scope is not None and recorded_scope != forced_scope:
        raise ValueError("recorded and forced executor scopes disagree")
    explicit = recorded_scope if recorded_scope is not None else forced_scope
    if explicit is not None:
        if not explicit:
            raise ValueError("explicit executor scope cannot be empty")
        return explicit
    return "evoh/exec/" + infer_language(repo, runner, profile_language=profile_language)
