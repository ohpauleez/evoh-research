"""Ownership-based daily installation; never backs up a user's OpenCode config.

Invariants: uninstall removes only an owned, unchanged value/file; pre-existing
files and directories are never claimed. A legacy full-config backup is never
restored over the current config. Git excludes work in linked worktrees too.
Install receipts are keyed by checkout path outside shared repository memory;
a `.evoh/daily_install.json` marker lets a moved checkout find its receipt
(a copy whose original still exists is not adopted). Common-Git exclude claims
are idempotent and released only by their owner, and kept while `.evoh/` still
holds files. Ambiguous legacy ownership and edited metadata (or an edited EvoH
plugin entry) fail closed, retaining evidence.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
from typing import Any, Mapping

from .profiles import CONFIG_REL, DEFAULT_CONFIG_TOML, DEFAULT_DATA_ROOT

INSTALL_SCHEMA = "evoh.daily_install/v2"
OPENCODE_CONFIG_REL = Path(".opencode") / "opencode.json"
_CHECKOUT_MUTEX = threading.RLock()
_CHECKOUT_ACTIVE = threading.local()


def _lock_directory(kind: str) -> Path:
    # This implementation is Linux-only (flock/O_DIRECTORY). Deliberately do not
    # use TMPDIR: two callers with different task temp environments must lock the
    # same inode, including callers with different daily data-root overrides.
    directory = Path("/tmp") / f"evoh-{kind}-locks-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid() or stat.S_IMODE(directory.stat().st_mode) != 0o700:
        raise ValueError("unsafe EvoH lock directory")
    return directory


@contextmanager
def checkout_lock(repo: Path):
    """Reentrant in-process and flocked across processes; no checkout files added."""
    key = checkout_key(repo)
    directory = _lock_directory("checkout")
    with _CHECKOUT_MUTEX:
        active = getattr(_CHECKOUT_ACTIVE, "keys", set())
        if key in active:
            yield
            return
        with _file_lock(directory / (key + ".lock")):
            _CHECKOUT_ACTIVE.keys = active | {key}
            try:
                yield
            finally:
                _CHECKOUT_ACTIVE.keys = active


def owned_path(repo: Path, rel: str | Path) -> Path:
    """Reject traversal and symlink ancestors, including a symlink target itself."""
    root = Path(repo).resolve()
    relative = Path(rel)
    if relative.is_absolute() or not relative.parts or any(p in (".", "..") for p in relative.parts):
        raise ValueError("invalid owned relative path")
    target = root / relative
    for candidate in (target, *target.parents):
        if candidate == root:
            break
        if candidate.is_symlink():
            raise ValueError("refusing to change an owned path through a symlink")
        if candidate != target and candidate.exists() and not candidate.is_dir():
            raise ValueError("refusing a non-directory owned path ancestor")
    return target


def atomic_bytes(path: Path, content: bytes, *, mode: int = 0o600) -> None:
    """Publish a complete file, then fsync its directory; no raw backup is kept."""
    fd, temporary = tempfile.mkstemp(prefix=".evoh-write-", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    atomic_bytes(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode())


@contextmanager
def _file_lock(path: Path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def checkout_key(repo: Path) -> str:
    return hashlib.sha256(os.fsencode(Path(repo).resolve())).hexdigest()


def install_record_path(repo: Path, data_root: Path | None = None) -> Path:
    """Checkout-local ownership, deliberately outside shared/resettable memory."""
    return Path(data_root or DEFAULT_DATA_ROOT).expanduser().resolve() / "installs" / checkout_key(repo) / "install_backup.json"


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def git_exclude_path(repo: Path) -> Path | None:
    repo = Path(repo).resolve()
    proc = subprocess.run(["git", "rev-parse", "--git-path", "info/exclude"], cwd=repo,
                          capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        path = Path(proc.stdout.strip())
        return path if path.is_absolute() else repo / path
    # Old fixtures and not-yet-initialized local repositories can have .git/info.
    if (repo / ".git").is_dir():
        return repo / ".git" / "info" / "exclude"
    return None


def _exclude_owner(repo: Path, owner: str) -> str:
    if owner not in ("manual", "install", "prepare"):
        raise ValueError("unknown exclude owner kind")
    return checkout_key(repo) + ":" + owner


def _exclude_lock_path(path: Path) -> Path:
    # A stable flock inode must not be unlinked after use. Keep it outside the
    # checkout, keyed by the canonical common-Git exclude file, not by worktree.
    directory = _lock_directory("exclude")
    return directory / (hashlib.sha256(os.fsencode(path.resolve())).hexdigest() + ".lock")


def ensure_local_exclude(repo: Path, *, owner: str = "manual", previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Acquire an idempotent claim shared by every linked checkout/preparation.

    The registry contains only owner hashes and insertion metadata. It is durable
    before the exclude edit, and is protected by a common-git-directory flock.
    """
    path = git_exclude_path(repo)
    if path is None:
        return {"added": False}
    if path.is_symlink():
        raise ValueError("refusing a symlink git exclude file")
    path.parent.mkdir(parents=True, exist_ok=True)
    registry = path.parent / "evoh-exclude-owners.json"
    claim = _exclude_owner(repo, owner)
    with _file_lock(_exclude_lock_path(path)):
        state = _read_exclude_registry(registry)
        before = path.read_bytes() if path.is_file() else b""
        insertion = state.get("insertion") or {"path": str(path), "added": False}
        prior = (previous.get("insertion") if isinstance((previous or {}).get("insertion"), Mapping) else previous) or {}
        if prior.get("added") and prior.get("path") == str(path) and not insertion.get("added"):
            insertion = {key: prior[key] for key in ("path", "added", "offset", "before_sha256", "insertion", "file_existed") if key in prior}
        addition = b""
        if not any(line.strip() in (b".evoh/", b"/.evoh/") for line in before.splitlines()):
            newline = b"\r\n" if b"\r\n" in before else b"\n"
            addition = (newline if before and not before.endswith(b"\n") else b"") + b".evoh/" + newline
            insertion = {"path": str(path), "added": True, "offset": len(before), "before_sha256": _digest(before),
                         "insertion": addition.decode("ascii"), "file_existed": path.exists()}
        state["owners"][claim] = True
        state["insertion"] = insertion
        _write_exclude_registry(registry, state)
        if addition:
            atomic_bytes(path, before + addition, mode=stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600)
        # The full insertion proof also lives in the caller's receipt, so a re-run after a crash
        # that already released the line can tell "already removed" from "changed".
        return {"path": str(path), "owner": claim, "shared": True, "added": bool(insertion.get("added")),
                "insertion": dict(insertion)}


def _read_exclude_registry(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("refusing a symlink exclude ownership registry")
    state = json.loads(path.read_text()) if path.exists() else {"schema": "evoh.exclude_owners/v1", "owners": {}}
    if not isinstance(state, dict) or state.get("schema") != "evoh.exclude_owners/v1" or not isinstance(state.get("owners"), dict):
        raise ValueError("invalid exclude ownership registry; inspect before modifying excludes")
    checksum = state.pop("registry_sha256", None)
    if checksum is not None and checksum != _digest(json.dumps(state, sort_keys=True, separators=(",", ":")).encode()):
        raise ValueError("exclude ownership registry was modified; inspect it before continuing")
    return state


def _write_exclude_registry(path: Path, state: Mapping[str, Any]) -> None:
    body = {key: value for key, value in state.items() if key != "registry_sha256"}
    checksum = _digest(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
    atomic_json(path, {**body, "registry_sha256": checksum})


def remove_local_exclude(repo: Path, record: Mapping[str, Any]) -> bool:
    """Release a claim; only the last owner may remove an unchanged owned line."""
    path = git_exclude_path(repo)
    if path is None or str(path) != record.get("path") or path.is_symlink():
        return False
    registry = path.parent / "evoh-exclude-owners.json"
    with _file_lock(_exclude_lock_path(path)):
        registry_existed = registry.exists()
        state = _read_exclude_registry(registry)
        if record.get("shared"):
            claim = record.get("owner")
            if not isinstance(claim, str) or not claim.startswith(checkout_key(repo) + ":"):
                raise ValueError("exclude claim belongs to another checkout")
            state["owners"].pop(claim, None)
        elif state["owners"]:
            # A legacy proof can establish the origin of the line, but cannot
            # revoke other current owners' claims.
            if record.get("added") and not (state.get("insertion") or {}).get("added"):
                state["insertion"] = dict(record)
        recorded = record.get("insertion") if isinstance(record.get("insertion"), Mapping) else None
        insertion = state.get("insertion") or recorded or record
        if state["owners"]:
            _write_exclude_registry(registry, state)
            return bool(insertion.get("added"))
        changed = _remove_exclude_insertion(path, insertion)
        if changed or not insertion.get("added"):
            if registry_existed:
                registry.unlink(missing_ok=True)
                sync_directory(registry.parent)
        elif registry_existed:
            _write_exclude_registry(registry, state)  # retain ambiguous ownership for inspection/retry
        return changed


def release_exclude_owner(repo: Path, owner: str) -> bool:
    path = git_exclude_path(repo)
    if path is None or not (path.parent / "evoh-exclude-owners.json").exists():
        return False
    return remove_local_exclude(repo, {"path": str(path), "owner": _exclude_owner(repo, owner), "shared": True})


def _remove_exclude_insertion(path: Path, record: Mapping[str, Any]) -> bool:
    if not record.get("added"):
        return False
    if not path.exists():
        return True
    content = path.read_bytes()
    insertion = str(record.get("insertion", "")).encode("ascii")
    offset = int(record.get("offset", -1))
    if insertion not in (b".evoh/\n", b"\n.evoh/\n", b".evoh/\r\n", b"\r\n.evoh/\r\n"):
        return False
    if offset >= 0 and _digest(content[:offset]) == record.get("before_sha256") and content[offset:].startswith(insertion):
        after = content[offset + len(insertion):]
        # If the user appended another line, retain the separator which now
        # separates that line from the old unterminated line/comment.
        separator = insertion[:-len(b".evoh/\r\n")] if insertion.endswith(b"\r\n") else insertion[:-len(b".evoh/\n")]
        cleaned = content[:offset] + (separator if after else b"") + after
    else:
        lines = content.splitlines(keepends=True)
        matches = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == b".evoh/"]
        if not matches:
            return True  # already removed, or the pre-write intent never reached the file
        if len(matches) != 1:
            return False  # ambiguous ownership; leave the user's exclude alone
        lines.pop(matches[0])
        cleaned = b"".join(lines)
    atomic_bytes(path, cleaned, mode=stat.S_IMODE(path.stat().st_mode))
    return True


def _exclude_pattern(rel: str) -> str:
    escaped = "".join("\\" + c if c in "*?[\\" else c for c in rel)
    return "/" + escaped


def plan_exclude_block(repo: Path, tag: str, paths: list[str]) -> dict[str, Any]:
    """The exact git-exclude block for delivered files (`/scripts/x.py`, `/.opencode/skills/...`).
    Nothing is written: the caller journals the plan first, then calls `write_exclude_block`."""
    path = git_exclude_path(repo)
    if path is None or not paths:
        return {}
    before = path.read_bytes() if path.is_file() else b""
    newline = "\r\n" if b"\r\n" in before else "\n"
    lines = [f"# >>> evoh daily apply {tag} (removed by `evoh daily stop`)", *(_exclude_pattern(p) for p in sorted(paths)),
             f"# <<< evoh daily apply {tag}"]
    separator = newline if before and not before.endswith(b"\n") else ""
    return {"path": str(path), "block": separator + newline.join(lines) + newline}


def write_exclude_block(repo: Path, record: Mapping[str, Any]) -> bool:
    path = git_exclude_path(repo)
    if not record or path is None or str(path) != record.get("path"):
        return False
    if path.is_symlink():
        raise ValueError("refusing a symlink git exclude file")
    path.parent.mkdir(parents=True, exist_ok=True)
    block = str(record["block"]).encode()
    with _file_lock(_exclude_lock_path(path)):
        before = path.read_bytes() if path.is_file() else b""
        if block.strip() in before:
            return True
        if before and not before.endswith(b"\n") and not block.startswith((b"\n", b"\r\n")):
            block = (b"\r\n" if block.endswith(b"\r\n") else b"\n") + block
        atomic_bytes(path, before + block, mode=stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600)
    return True


def remove_exclude_block(repo: Path, record: Mapping[str, Any]) -> bool:
    """Remove an unchanged block; True when it is gone (also when it was never written)."""
    path = git_exclude_path(repo)
    if not record or path is None or str(path) != record.get("path") or path.is_symlink():
        return not record
    block = str(record["block"]).encode()
    with _file_lock(_exclude_lock_path(path)):
        content = path.read_bytes() if path.is_file() else b""
        if content.count(block) != 1:
            block = block.lstrip(b"\r\n")
            if content.count(block) != 1:
                first = block.splitlines()[0]
                return first not in content  # gone, or edited (kept for the user)
        start = content.index(block)
        cleaned = content[:start] + content[start + len(block):]
        atomic_bytes(path, cleaned, mode=stat.S_IMODE(path.stat().st_mode))
    return True


def _mkdirs(repo: Path, parent: Path) -> list[str]:
    created = []
    while parent != repo and not parent.exists():
        created.append(parent.relative_to(repo).as_posix())
        parent = parent.parent
    for rel in reversed(created):
        owned_path(repo, rel).mkdir()
    return list(reversed(created))


def _save_backup(path: Path, manifest: Mapping[str, Any]) -> None:
    from .daily_safety import redact_install_backup

    body = {key: value for key, value in manifest.items() if key != "receipt_sha256"}
    safe = redact_install_backup(body)
    if safe != body:
        raise ValueError("ownership metadata needs redaction review; no raw backup was written")
    checksum = _digest(json.dumps(safe, sort_keys=True, separators=(",", ":")).encode())
    atomic_json(path, {**safe, "receipt_sha256": checksum})


def _read_receipt(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("refusing a symlink install receipt")
    row = json.loads(path.read_text())
    if not isinstance(row, dict) or row.get("schema") != INSTALL_SCHEMA:
        raise ValueError("invalid checkout install ownership record")
    checksum = row.pop("receipt_sha256", None)
    if checksum is not None and checksum != _digest(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()):
        raise ValueError("install ownership receipt was modified; inspect it before continuing")
    return row


def _record_directory(repo: Path, data_root: Path | None) -> Path:
    root = Path(data_root or DEFAULT_DATA_ROOT).expanduser().resolve()
    path = owned_path(root, Path("installs") / checkout_key(repo) / "install_backup.json")
    missing = []
    parent = path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    for directory in reversed(missing):
        sync_directory(directory.parent)
    return path


def _manifest_checkout_roots(row: Mapping[str, Any]) -> set[str]:
    roots: set[str] = set()
    for addition in row.get("permission_additions", []):
        resource = (addition.get("rule") or {}).get("resource", "")
        if isinstance(resource, str) and resource.startswith("/"):
            for suffix in ("/.evoh/*", "/.evoh"):
                if resource.endswith(suffix):
                    roots.add(str(Path(resource[:-len(suffix)]).resolve()))
    return roots


def retain_install_receipts(data: Any) -> dict[str, Any]:
    """Prepare reset without losing any checkout's ownership in shared memory.

    Current receipts already live outside the reset subtree. Move an attributable
    old shared receipt there too; keep only a content-free compatibility marker
    when no checkout can be inferred. Ambiguous ownership refuses deletion.
    """
    from .daily_safety import redact_install_backup

    records_root = install_record_path(data.repo_root, data.data_root).parent.parent
    if records_root.is_relative_to(data.root.resolve()):
        raise ValueError("installation receipts overlap the reset directory")
    result: dict[str, Any] = {"records_root": str(records_root), "legacy_backup": None}
    legacy = data.root / "install_backup.json"
    if legacy.is_symlink():
        raise ValueError("legacy install receipt is a symlink; inspect it before reset")
    if not legacy.exists():
        return result
    raw = json.loads(legacy.read_text())
    if not isinstance(raw, dict):
        raise ValueError("invalid legacy install record; reset refused to avoid losing ownership")
    safe = redact_install_backup(raw)
    roots = _manifest_checkout_roots(safe)
    if len(roots) > 1:
        raise ValueError("legacy shared install record covers multiple checkouts; resolve ownership before reset")
    if roots:
        owner = Path(next(iter(roots)))
        destination = _record_directory(owner, data.data_root)
        with checkout_lock(owner), _file_lock(destination.parent / "install.lock"):
            if destination.exists() and _read_receipt(destination) != safe:
                raise ValueError("conflicting scoped and legacy install receipts; resolve ownership before reset")
            _save_backup(destination, safe)
    else:
        result["legacy_backup"] = (json.dumps(safe, sort_keys=True) + "\n").encode()
    return result


def _load_install_record(repo: Path, data: Any, path: Path) -> dict[str, Any]:
    """Migrate attributable legacy metadata, never another checkout's record.

    Old shared records with multiple checkout roots cannot safely establish
    original file ownership. Refuse rather than guess which user files to delete.
    Full-config legacy backups become a content-free compatibility marker.
    """
    if path.is_symlink():
        raise ValueError("refusing a symlink install receipt")
    if path.is_file():
        return _read_receipt(path)
    legacy = data.root / "install_backup.json"
    if legacy.is_symlink():
        raise ValueError("legacy install receipt is a symlink; inspect it before migration")
    if not legacy.is_file():
        return {}
    row = json.loads(legacy.read_text())
    if not isinstance(row, dict):
        raise ValueError("invalid legacy install record")
    row.pop("receipt_sha256", None)
    from .daily_safety import redact_install_backup

    if row.get("schema") != INSTALL_SCHEMA:
        row = redact_install_backup(row)
        atomic_json(legacy, row)  # discard legacy secret-bearing config, never duplicate it
    roots = _manifest_checkout_roots(row)
    if roots and str(repo) not in roots:
        return {}  # belongs to another checkout sharing repository memory
    if len(roots) > 1:
        raise ValueError("legacy shared install record covers multiple checkouts; review ownership manually before reinstall/uninstall")
    old_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in repo.name)[:40] or "repo"
    old_key = old_name + "-" + hashlib.sha256(str(repo).encode()).hexdigest()[:12]
    attributable = roots == {str(repo)} or data.root.name == old_key
    if not attributable and not row.get("legacy_unowned"):
        raise ValueError("legacy install ownership has no checkout identity; review before migration")
    _save_backup(path, row)
    if attributable:
        legacy.unlink()
        sync_directory(legacy.parent)
    return row


INSTALL_MARKER_REL = Path(".evoh") / "daily_install.json"
INSTALL_MARKER_SCHEMA = "evoh.daily_install_marker/v1"
JSONC_HELP = ("found {name}; EvoH does not rewrite JSONC. Add the plugin entry, `permissions` and `policies` by hand "
              "(print them with `evoh daily install --print-config`; see INSTALL.md)")


def _config_indent(text: str) -> str | int:
    """The indentation of an existing JSON file (tabs or a space count), default 2."""
    m = re.search(r"\n([ \t]+)\S", text)
    if not m:
        return 2
    return "\t" if m.group(1).startswith("\t") else len(m.group(1))


def _render_config(cfg: Mapping[str, Any], indent: str | int) -> bytes:
    return (json.dumps(cfg, indent=indent, ensure_ascii=False) + "\n").encode("utf-8")


def _git_tracked(repo: Path, rel: str) -> bool:
    proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "ls-files", "--error-unmatch", "--", rel], cwd=repo,
                          capture_output=True, check=False)
    return proc.returncode == 0


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def _read_marker(repo: Path) -> dict[str, Any] | None:
    path = Path(repo) / INSTALL_MARKER_REL
    try:
        if path.is_symlink() or not path.is_file():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("schema") == INSTALL_MARKER_SCHEMA else None


def _marker_bytes(repo: Path, plugin_package: str, data_root: Path | None) -> bytes:
    marker = {"schema": INSTALL_MARKER_SCHEMA, "checkout_key": checkout_key(repo), "repo_path": str(repo),
              "plugin_package": plugin_package,
              "data_root": str(Path(data_root or DEFAULT_DATA_ROOT).expanduser().resolve()),
              "note": "EvoH daily install marker: lets `evoh daily uninstall` find this install after the checkout moves."}
    return (json.dumps(marker, indent=1, sort_keys=True) + "\n").encode()


def _moved_receipt(repo: Path, data_root: Path | None) -> tuple[dict[str, Any], Path | None, str]:
    """(receipt, its path, note): a receipt recorded under this checkout's previous path, located
    through the `.evoh/` marker. A copied checkout (the old path still carries the marker) is not adopted."""
    marker = _read_marker(repo)
    if marker is None:
        return {}, None, "no install receipt for this checkout, and no EvoH install marker in .evoh/"
    old_key = str(marker.get("checkout_key") or "")
    if old_key == checkout_key(repo):
        return {}, None, "no install receipt for this checkout (its install marker names this path)"
    if not re.fullmatch(r"[0-9a-f]{64}", old_key):
        return {}, None, "no install receipt for this checkout, and its install marker is unrecognized"
    old_path = Path(str(marker.get("repo_path") or ""))
    old_marker = _read_marker(old_path) if old_path.is_absolute() and old_path.is_dir() else None
    if old_marker is not None and old_marker.get("checkout_key") == old_key:
        return {}, None, f"the install receipt belongs to {old_path}, which still exists (a copied checkout)"
    receipt = Path(data_root or DEFAULT_DATA_ROOT).expanduser().resolve() / "installs" / old_key / "install_backup.json"
    if receipt.is_symlink() or not receipt.is_file():
        return {}, None, f"no install receipt for this checkout or its previous path {old_path}"
    return _read_receipt(receipt), receipt, f"adopted the install receipt of the previous checkout path {old_path}"


def _adopted_key(receipt: Path | None) -> str | None:
    return receipt.parent.name if receipt is not None else None


def install(repo: Path, *, plugin_dir: Path, evoh_cmd: Path, data_root: Path | None = None) -> dict[str, Any]:
    """Install the plugin and denies without replacing existing plugin options.

    The denies (`gateway.daily_install_permissions`, also as `tool.use` policies) cover native
    edit/write/patch tools for EvoH and OpenCode configuration, and direct EvoH authority commands
    in the shell. They are not an isolation boundary: host shell authority is an accepted
    prototype residual.
    """
    repo = Path(repo).resolve()
    backup = _record_directory(repo, data_root)
    with checkout_lock(repo), _file_lock(backup.parent / "install.lock"):
        return _install_owned(repo, plugin_dir=plugin_dir, evoh_cmd=evoh_cmd, data_root=data_root, backup=backup)


def install_preview(repo: Path, *, plugin_dir: Path, evoh_cmd: Path, data_root: Path | None = None) -> dict[str, Any]:
    """The plugin entry, permissions and policies an install adds, for a hand-edited `.jsonc` config."""
    from .daily import _plugin_entry
    from .gateway import DAILY_RULESET, daily_install_permissions, daily_policies

    repo = Path(repo).resolve()
    rules = daily_install_permissions(repo, data_root=Path(data_root or DEFAULT_DATA_ROOT), config_home=_config_home())
    return {"ruleset": DAILY_RULESET, "plugins": [_plugin_entry(plugin_dir, evoh_cmd, data_root)],
            "permissions": rules, "policies": daily_policies(rules),
            "instructions": "Append `plugins`, then `permissions` LAST in the top-level array and in every "
                            "agents.<id>.permissions array, and `policies` to the top-level `policies` array."}


def _install_owned(repo: Path, *, plugin_dir: Path, evoh_cmd: Path, data_root: Path | None, backup: Path) -> dict[str, Any]:
    from .daily import RepoData, _plugin_entry
    from .gateway import DAILY_RULESET, protect_daily_config

    repo = Path(repo).resolve()
    for jsonc in (repo / ".opencode" / "opencode.jsonc", repo / "opencode.jsonc"):
        if jsonc.exists():
            raise RuntimeError(JSONC_HELP.format(name=jsonc.relative_to(repo).as_posix()))
    cfg_path = owned_path(repo, OPENCODE_CONFIG_REL)
    evoh_cfg = owned_path(repo, CONFIG_REL)
    marker_path = owned_path(repo, INSTALL_MARKER_REL)
    text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    cfg = json.loads(text) if text else {"$schema": "https://opencode.ai/config.json"}
    if not isinstance(cfg, dict) or not isinstance(cfg.get("plugins", []), list):
        raise ValueError("OpenCode config must be an object with a plugins array")
    indent = _config_indent(text)
    data = RepoData(repo, data_root).ensure()
    previous = _load_install_record(repo, data, backup)
    adopted_from: Path | None = None
    notes: list[str] = []
    if not previous:
        previous, adopted_from, note = _moved_receipt(repo, data_root)
        if adopted_from is not None:
            notes.append(note)
    manifest = previous if previous.get("schema") == INSTALL_SCHEMA else {
        "schema": INSTALL_SCHEMA, "config_existed": cfg_path.exists(), "plugins_existed": "plugins" in cfg,
        "created_files": {}, "created_dirs": [], "permission_additions": [], "plugin_added": False,
    }
    manifest.pop("retained_exclude_only", None)
    manifest.setdefault("config_existed", cfg_path.exists())
    manifest.setdefault("plugins_existed", "plugins" in cfg)
    manifest.setdefault("policy_additions", [])
    entry = _plugin_entry(plugin_dir, evoh_cmd, data_root)
    plugins = list(cfg.get("plugins", []))
    if not any(p == entry["package"] or isinstance(p, dict) and p.get("package") == entry["package"] for p in plugins):
        plugins.append(entry)
        manifest.update(plugin_entry=entry, plugin_added=True)
    cfg["plugins"] = plugins
    cfg, additions = protect_daily_config(cfg, repo_root=repo, install=True,
                                          data_root=Path(data_root or DEFAULT_DATA_ROOT), config_home=_config_home())
    manifest["permission_additions"].extend(a for a in additions if "rule" in a)
    manifest["policy_additions"].extend(a for a in additions if "policy" in a)
    manifest["ruleset"] = DAILY_RULESET
    manifest["repo_path"] = str(repo)
    warnings: list[str] = []
    if cfg_path.is_file() and _git_tracked(repo, OPENCODE_CONFIG_REL.as_posix()):
        warnings.append(f"{OPENCODE_CONFIG_REL.as_posix()} is tracked by git: EvoH added its plugin entry, deny rules and "
                        "absolute local paths (plugin, data root, user config) to it; do not commit these changes")
    manifest["warnings"] = warnings
    missing_dirs = set()
    for parent in (cfg_path.parent, evoh_cfg.parent):
        while parent != repo and not parent.exists():
            missing_dirs.add(parent.relative_to(repo).as_posix())
            parent = parent.parent
    manifest["created_dirs"] = sorted(set(manifest["created_dirs"]) | missing_dirs)
    create_config = not evoh_cfg.exists()
    if create_config:
        manifest["created_files"][CONFIG_REL.as_posix()] = _digest(DEFAULT_CONFIG_TOML.encode())
    marker = _marker_bytes(repo, entry["package"], data_root)
    marker_rel = INSTALL_MARKER_REL.as_posix()
    owned_marker = manifest["created_files"].get(marker_rel)
    current_marker = _read_marker(repo)
    write_marker = not marker_path.exists() or (
        owned_marker is not None and marker_path.is_file() and _digest(marker_path.read_bytes()) == owned_marker) or (
        current_marker is not None and current_marker.get("checkout_key") in (checkout_key(repo), _adopted_key(adopted_from)))
    if write_marker:
        manifest["created_files"][marker_rel] = _digest(marker)
    manifest["exclude"] = ensure_local_exclude(repo, owner="install", previous=manifest.get("exclude"))
    # Ownership intent is durable before creating config files or changing the
    # current OpenCode config. The record contains no original config values.
    _save_backup(backup, manifest)
    if adopted_from is not None and adopted_from != backup:
        adopted_from.unlink(missing_ok=True)
    _mkdirs(repo, cfg_path.parent)
    if create_config or write_marker:
        _mkdirs(repo, evoh_cfg.parent)
    if create_config:
        with evoh_cfg.open("xb") as stream:
            stream.write(DEFAULT_CONFIG_TOML.encode())
            stream.flush()
            os.fsync(stream.fileno())
        sync_directory(evoh_cfg.parent)
    if write_marker:
        atomic_bytes(marker_path, marker, mode=0o644)
    atomic_bytes(cfg_path, _render_config(cfg, indent), mode=stat.S_IMODE(cfg_path.stat().st_mode) if cfg_path.exists() else 0o600)
    return {"repo": str(repo), "data_dir": str(data.root), "opencode_json": str(cfg_path), "config": str(evoh_cfg),
            "ownership_schema": INSTALL_SCHEMA, "install_record": str(backup), "ruleset": DAILY_RULESET,
            "permission_rules_added": len(manifest["permission_additions"]), "policies_added": len(manifest["policy_additions"]),
            "warnings": warnings, "notes": notes}


def _remove_permission_additions(cfg: dict[str, Any], manifest: Mapping[str, Any]) -> list[str]:
    kept = []
    for addition in reversed(manifest.get("permission_additions", [])):
        scope: Any = cfg
        location = addition["location"]
        for key in location:
            scope = scope.get(key) if isinstance(scope, dict) else None
        if not isinstance(scope, dict) or not isinstance(scope.get("permissions"), list):
            continue
        rules = scope["permissions"]
        indexes = [i for i, rule in enumerate(rules) if rule == addition["rule"]]
        if indexes:
            rules.pop(indexes[-1])
        else:
            kept.append("/".join([*location, "permissions"]) + " (modified or removed rule)")
        if not rules and not addition.get("permissions_existed"):
            scope.pop("permissions", None)
    for addition in reversed(manifest.get("policy_additions", [])):
        policies = cfg.get("policies")
        if not isinstance(policies, list):
            continue
        indexes = [i for i, statement in enumerate(policies) if statement == addition["policy"]]
        if indexes:
            policies.pop(indexes[-1])
        else:
            kept.append("policies (modified or removed statement)")
        if not policies and not addition.get("policies_existed"):
            cfg.pop("policies", None)
    return kept


def _receiptless_manifest(repo: Path, cfg: Mapping[str, Any], plugin_dir: Path, marker: Mapping[str, Any]) -> dict[str, Any]:
    """Ownership reconstructed from the `.evoh/` marker when no receipt exists: the EvoH plugin entry
    (by package) and the exact EvoH rules at the end of each array. No file is claimed."""
    from .gateway import DAILY_PROTECTED_PERMISSIONS, daily_install_permissions, daily_policies

    pkg = str(Path(plugin_dir).resolve())
    entries = [p for p in cfg.get("plugins", []) if p == pkg or isinstance(p, dict) and p.get("package") in (pkg, marker.get("plugin_package"))]
    known: list[dict[str, str]] = [dict(r) for r in DAILY_PROTECTED_PERMISSIONS]
    data_root = Path(str(marker.get("data_root") or DEFAULT_DATA_ROOT))
    for root in dict.fromkeys([str(repo), str(marker.get("repo_path") or repo)]):
        known += daily_install_permissions(Path(root), data_root=data_root, config_home=_config_home())
        absolute = (Path(root) / ".evoh").as_posix()
        known += [{"action": "edit", "resource": r, "effect": "deny"} for r in (absolute, absolute + "/*")]
    scopes = [([], cfg)] + [(["agents", n], a) for n, a in (cfg.get("agents") or {}).items() if isinstance(a, dict)]
    permission_additions = [{"location": loc, "rule": rule, "permissions_existed": True}
                            for loc, scope in scopes for rule in (scope.get("permissions") or []) if rule in known]
    statements = daily_policies(known)
    policy_additions = [{"location": [], "policy": s, "policies_existed": True}
                        for s in (cfg.get("policies") or []) if s in statements]
    return {"schema": INSTALL_SCHEMA, "receiptless": True, "plugin_added": len(entries) == 1,
            "plugin_entry": entries[0] if len(entries) == 1 else None, "plugins_existed": True, "config_existed": True,
            "created_files": {}, "created_dirs": [], "permission_additions": permission_additions,
            "policy_additions": policy_additions}


def uninstall(repo: Path, *, plugin_dir: Path, data_root: Path | None = None) -> dict[str, Any]:
    """Strip a harness first; remove owned additions from the *current* config.

    Only unchanged EvoH-created files are deleted. Edited applied files, or an edited EvoH plugin
    entry, refuse uninstall (nothing is changed) so their ownership record is not orphaned. Other
    user files/configuration are left and reported. A moved checkout is found through `.evoh/`.
    """
    repo = Path(repo).resolve()
    backup = _record_directory(repo, data_root)
    with checkout_lock(repo), _file_lock(backup.parent / "install.lock"):
        return _uninstall_owned(repo, plugin_dir=plugin_dir, data_root=data_root, backup=backup)


def _uninstall_owned(repo: Path, *, plugin_dir: Path, data_root: Path | None, backup: Path) -> dict[str, Any]:
    from .daily import RepoData
    from .daily_cli import stop_daily_harness
    from .substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

    repo = Path(repo).resolve()
    data = RepoData(repo, data_root)
    raw = _load_install_record(repo, data, backup)
    warnings: list[str] = []
    adopted_from: Path | None = None
    receipt = "found" if raw else "missing"
    cfg_path = owned_path(repo, OPENCODE_CONFIG_REL)
    text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    cfg = json.loads(text) if text else None
    if cfg is not None and (not isinstance(cfg, dict) or not isinstance(cfg.get("plugins", []), list)):
        raise ValueError("invalid current OpenCode config; refusing uninstall")
    if not raw:
        raw, adopted_from, note = _moved_receipt(repo, data_root)
        if adopted_from is not None:
            receipt = "adopted_from_previous_path"
            warnings.append(note)
        else:
            marker = _read_marker(repo)
            warnings.append(note.upper()[:1] + note[1:] if note else "no install receipt for this checkout")
            if marker is not None and cfg is not None:
                raw = _receiptless_manifest(repo, cfg, plugin_dir, marker)
                receipt = "missing_reconstructed_from_marker"
                warnings.append("removing the EvoH plugin entry and EvoH deny rules identified by package and the .evoh/ "
                                "install marker; EvoH-created files cannot be verified and are kept")
    manifest = raw if raw.get("schema") == INSTALL_SCHEMA else {}
    if cfg is not None and manifest.get("plugin_added") and manifest.get("plugin_entry") not in cfg.get("plugins", []):
        pkg = (manifest.get("plugin_entry") or {}).get("package")
        if any(p == pkg or isinstance(p, dict) and p.get("package") == pkg for p in cfg.get("plugins", [])):
            raise RuntimeError(f"the EvoH plugin entry in {OPENCODE_CONFIG_REL.as_posix()} was edited since install, so it is not "
                               "removed automatically; nothing was changed (deny rules and the install receipt are kept). Remove "
                               f"the entry with package {pkg!r} by hand, or restore it, then re-run `evoh daily uninstall`.")
    stopped = stop_daily_harness(repo)
    if stopped.get("kept_modified"):
        raise RuntimeError("applied or prepared harness files were modified; review `evoh daily stop` kept_modified paths before uninstall: "
                           + ", ".join(stopped["kept_modified"][:10]))
    agents = repo / "AGENTS.md"
    if not agents.is_symlink() and agents.is_file() and any(marker.encode() in agents.read_bytes() for marker in (AGENTS_BEGIN_MARKER, AGENTS_END_MARKER)):
        raise RuntimeError("AGENTS.md still carries an unowned EvoH block; restore its daily_harness ownership record, run "
                           "`evoh daily stop --release-agents-md`, or remove the block manually before uninstall")
    kept: list[str] = []
    removed: list[str] = []
    config_result = "none"
    if cfg is not None:
        indent = _config_indent(text)
        changed = False
        if manifest.get("plugin_added"):
            plugins = cfg.get("plugins", [])
            if manifest.get("plugin_entry") in plugins:
                plugins.remove(manifest["plugin_entry"])
                changed = True
                if not plugins and not manifest.get("plugins_existed"):
                    cfg.pop("plugins", None)
            else:
                kept.append(".opencode/opencode.json (plugin entry already removed)")
        elif (not manifest and raw) or manifest.get("legacy_unowned"):
            # Legacy backups cannot establish safe file/exclude ownership, but
            # the explicit uninstall identifies the local EvoH plugin package.
            pkg = str(Path(plugin_dir).resolve())
            old_plugins = cfg.get("plugins", [])
            cfg["plugins"] = [p for p in old_plugins if p != pkg and not (isinstance(p, dict) and p.get("package") == pkg)]
            changed = cfg["plugins"] != old_plugins
        before = json.dumps(cfg, sort_keys=True)
        kept.extend(_remove_permission_additions(cfg, manifest))
        changed = changed or json.dumps(cfg, sort_keys=True) != before
        if changed:
            if manifest and not manifest.get("config_existed") and cfg == {"$schema": "https://opencode.ai/config.json"}:
                cfg_path.unlink()
                removed.append(OPENCODE_CONFIG_REL.as_posix())
                config_result = "removed"
            else:
                atomic_bytes(cfg_path, _render_config(cfg, indent), mode=stat.S_IMODE(cfg_path.stat().st_mode))
                config_result = "entry_removed"
        else:
            config_result = "kept"
    for rel, digest in manifest.get("created_files", {}).items():
        try:
            path = owned_path(repo, rel)
        except ValueError:
            kept.append(rel)
            continue
        if not path.exists():
            continue
        if path.is_file() and _digest(path.read_bytes()) == digest:
            path.unlink()
            removed.append(rel)
        else:
            kept.append(rel)
    for rel in sorted(set(manifest.get("created_dirs", [])), key=lambda p: len(Path(p).parts), reverse=True):
        try:
            path = owned_path(repo, rel)
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except (ValueError, OSError):
            kept.append(rel)
    evoh_dir = repo / ".evoh"
    evoh_left = sorted(p.relative_to(repo).as_posix() for p in evoh_dir.rglob("*")
                       if p.is_file() or p.is_symlink()) if evoh_dir.is_dir() and not evoh_dir.is_symlink() else []
    exclude = manifest.get("exclude") or {}
    exclude_result = "none"
    if evoh_left and (exclude.get("added") or exclude.get("shared")):
        # Releasing the line would make kept user files under .evoh/ visible to `git add`.
        exclude_result = "kept_for_remaining_evoh_files"
        kept.append("git info/exclude .evoh/ line (kept: .evoh/ still holds files; re-run uninstall after removing them)")
    elif exclude:
        released = remove_local_exclude(repo, exclude)
        exclude_result = "released"
        if exclude.get("added") and not released:
            exclude_result = "kept_changed_or_ambiguous"
            kept.append("git info/exclude (owned line changed or ambiguous)")
    elif not evoh_left:
        release_exclude_owner(repo, "install")
    for base in (evoh_dir, repo / ".opencode"):
        if base.is_dir() and not base.is_symlink():
            kept.extend(p.relative_to(repo).as_posix() for p in base.rglob("*") if p.is_file() or p.is_symlink())
    if exclude_result == "kept_for_remaining_evoh_files":
        _save_backup(backup, {"schema": INSTALL_SCHEMA, "retained_exclude_only": True, "exclude": exclude,
                              "created_files": {}, "created_dirs": [], "permission_additions": [], "policy_additions": [],
                              "plugin_added": False, "repo_path": str(repo)})
    elif backup.is_file():
        backup.unlink()  # also discard unsafe legacy backup, never restore it
    if adopted_from is not None and adopted_from != backup:
        adopted_from.unlink(missing_ok=True)
    return {"repo": str(repo), "receipt": receipt, "opencode_json": config_result, "data_dir_kept": str(data.root),
            "removed": removed, "kept": sorted(set(kept)), "exclude": exclude_result, "warnings": warnings, "harness": stopped}
