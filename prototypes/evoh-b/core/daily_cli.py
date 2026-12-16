"""`evoh daily …` and `evoh sidecar` commands (full-p-plan §7)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from typing import Any, Mapping

from .config import ModelRef
from .daily import (
    RepoData,
    distill_pending,
    install,
    render_card,
    reset,
    set_capture,
    status,
    uninstall,
)
from .profiles import Profile, daily_model, load_repo_config, parse_profile_spec, set_config_value

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin"


def _default_evoh_cmd() -> Path:
    exe = Path(sys.argv[0]).resolve()
    if exe.name == "evoh" and exe.is_file():
        return exe
    return Path(__file__).resolve().parents[1] / ".venv" / "bin" / "evoh"


def _data_root(args: argparse.Namespace) -> Path | None:
    return Path(args.data_root) if getattr(args, "data_root", None) else None


def _print(obj: Any) -> int:
    print(json.dumps(obj, indent=2, default=str))
    return 0


def _cmd_install(args: argparse.Namespace) -> int:
    evoh_cmd = Path(args.evoh_command or _default_evoh_cmd())
    if getattr(args, "print_config", False):
        from .daily_install import install_preview
        return _print(install_preview(Path(args.repo), plugin_dir=Path(args.plugin_dir), evoh_cmd=evoh_cmd, data_root=_data_root(args)))
    return _print(install(Path(args.repo), plugin_dir=Path(args.plugin_dir), evoh_cmd=evoh_cmd, data_root=_data_root(args)))


def _cmd_uninstall(args: argparse.Namespace) -> int:
    return _print(uninstall(Path(args.repo), plugin_dir=Path(args.plugin_dir), data_root=_data_root(args)))


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _cmd_caps(args: argparse.Namespace) -> int:
    """`evoh daily caps show|set`: user-level caps outside the repository; the repository can only lower them."""
    from .profiles import CAP_NAMES, caps_report, set_user_cap

    cfg = load_repo_config(Path(args.repo))
    if args.caps_action == "show":
        return _print(caps_report(cfg))
    if args.name not in CAP_NAMES:
        raise SystemExit(f"unknown cap {args.name!r}; known: {', '.join(CAP_NAMES)}")
    if not _interactive():
        # Confirmation requires a terminal: an agent's shell or a pipe cannot raise a cap.
        raise SystemExit("`evoh daily caps set` needs an interactive terminal (stdin and stdout); nothing was changed")
    scope = "all repositories ([defaults])" if args.all_repositories else f"checkout {cfg.repo_root}"
    answer = input(f"Set the user-level {args.name} to ${args.usd:.4f} for {scope}? Type 'set' to confirm: ")
    if answer.strip() != "set":
        print("aborted")
        return 1
    path = set_user_cap(args.name, args.usd, repo_root=None if args.all_repositories else cfg.repo_root)
    return _print({"user_caps_path": str(path), **caps_report(load_repo_config(Path(args.repo)))})


def _cmd_capture(args: argparse.Namespace) -> int:
    path = set_capture(Path(args.repo), args.state == "on")
    return _print({"config": str(path), "capture": args.state == "on"})


def _cmd_profile(args: argparse.Namespace) -> int:
    parse_profile_spec(args.profile)  # validate base and opt-in flags
    path = set_config_value(Path(args.repo), "daily", "profile", args.profile)
    return _print({"config": str(path), "profile": args.profile})


def _cmd_status(args: argparse.Namespace) -> int:
    from .memory_cli import identity_summary  # P6: status reads routing without migrating, and reports identity
    out = status(Path(args.repo), data_root=_data_root(args), session_id=args.session, migrate=False)
    return _print({**out, "memory_identity": identity_summary(Path(args.repo), _data_root(args))})


def _cmd_card(args: argparse.Namespace) -> int:
    print(render_card(Path(args.repo), args.session, data_root=_data_root(args)))
    return 0


def _cmd_reset(args: argparse.Namespace) -> int:
    data = RepoData(load_repo_config(Path(args.repo)).repo_root, _data_root(args))
    if not args.yes:
        answer = input(f"Delete the SHARED EvoH repository memory/captures for all clones and worktrees of {data.repo_root} "
                       f"at {data.root}? Installation receipts are retained. Type 'reset' to confirm: ")
        if answer.strip() != "reset":
            print("aborted")
            return 1
    return _print(reset(Path(args.repo), data_root=_data_root(args), export=Path(args.export) if args.export else None))


def _cmd_distill(args: argparse.Namespace) -> int:
    """Distill pending DEV captures through a private OpenCode service (LIVE provider spend, capped)."""
    from .gateway import OpenCodeGatewayService

    cfg = load_repo_config(Path(args.repo))
    data = RepoData(cfg.repo_root, _data_root(args))
    model = ModelRef.parse(args.model) if args.model else daily_model("distill", repo_config=cfg)
    cap = float(args.cap_usd if args.cap_usd is not None else cfg.distill_cap_usd_per_day)
    with tempfile.TemporaryDirectory(prefix="evoh-distill-") as td:
        svc = OpenCodeGatewayService(workspace_dir=Path(td) / "ws", state_root=Path(td) / "state", model=model,
                                     plugin_mode="record", seed_copilot=True)
        with svc as client:
            def model_fn(system: str, user: str) -> tuple[str, float | None]:
                res = client.generate_exact(role="distill", model=model, system=[system],
                                            messages=[{"role": "user", "text": user}], purpose="daily_distill",
                                             timeout_s=180, options={"evohNoTools": True, "maxOutputTokens": 8000})
                return res.text, float(res.cost) if res.cost is not None else None

            report = distill_pending(data, model_fn, cap_usd_per_day=cap, now=time.time(),
                                     quiet_seconds=cfg.idle_minutes * 60, operator=True)
    return _print(report)


def _cmd_sidecar(args: argparse.Namespace) -> int:
    from .sidecar import main_sidecar

    return main_sidecar(args.sidecar_args)


DAILY_HARNESS_REL = Path(".evoh") / "daily_harness"
DAILY_HARNESS_SCHEMA = "evoh.daily_harness/v1"
AGENTS_ORIGINAL_MAX_BYTES = 1_000_000


def _prepared_dir(repo: Path) -> Path:
    return Path(repo).resolve() / DAILY_HARNESS_REL


def _resolve_daily_harness(args: argparse.Namespace) -> dict[str, Any]:
    """Resolve and VALIDATE the requested harness; refuse anything not explicitly allowed.

    - `h0` / `h2-faithful`: control lanes, nothing to prepare.
    - `daily-champion`: the operator-promoted daily champion (must be active).
    - `research-champion` or an ACTIVE archive entry: allowed, flagged EXPERIMENTAL (not promoted).
    - a `research` archive entry: only with `--confirm-experimental`, flagged EXPERIMENTAL.
    - `candidate` / `retired` / invalid entries: refused.
    - a directory: read on the evoh-b surface and validated like a derived generic tree.
    """
    from . import harness_tree as HT
    from .archive import validate_generic_candidate_tree

    harness_ref = str(args.harness).strip()
    if not harness_ref:
        raise SystemExit("`evoh daily start` requires explicit `--harness <daily-champion|research-champion|h0|h2-faithful|path|tree_id>`")
    archive_root = Path(args.archive_root) if getattr(args, "archive_root", None) else None
    confirm = bool(getattr(args, "confirm_experimental", False))
    out: dict[str, Any] = {"harness_ref": harness_ref, "tree": {}, "tree_id": None, "warning": "", "experimental": False}

    if harness_ref in ("h0", "h2-faithful"):
        out["lane_status"] = f"control:{harness_ref}"
        return out
    if Path(harness_ref).is_dir():
        rejected: list[str] = []
        tree = HT.read_tree(HT.EVOH_B_SURFACE, Path(harness_ref), rejected=rejected)
        if rejected:
            raise SystemExit(f"Harness directory {harness_ref!r} has files off the evoh-b surface: {sorted(rejected)[:10]}")
        errs = validate_generic_candidate_tree(tree)
        if errs:
            raise SystemExit(f"Harness directory {harness_ref!r} failed validation: {errs[:5]}")
        # One tree-id format with archive and stream trees (`tree:<16 hex>`), so provenance joins;
        # the full fingerprint is recorded alongside as `tree_fingerprint`.
        out.update(tree=tree, tree_id="tree:" + HT.tree_fingerprint(tree)[:16], tree_fingerprint=HT.tree_fingerprint(tree),
                   lane_status="explicit_directory", experimental=True,
                   warning="EXPERIMENTAL: explicit directory harness, not an operator-promoted daily champion.")
        return out
    if archive_root is None or not archive_root.is_dir():
        raise SystemExit(
            f"Harness {harness_ref!r} is neither h0/h2-faithful, an existing directory, nor found with --archive-root"
        )
    from .archive import HarnessArchive
    from .block_stream import resolve_archive_root

    arch = HarnessArchive(resolve_archive_root(archive_root))  # a stream directory reads its CURRENT version
    if harness_ref == "daily-champion":
        if not arch.daily_champion_id:
            raise SystemExit("No operator-promoted daily champion exists in archive (research champions are never auto-promoted).")
        ent = arch.entries[arch.daily_champion_id]
        if ent.status != "active":
            raise SystemExit(f"Daily champion {ent.tree_id} is {ent.status!r}, not active; refusing.")
        lane = f"operator_promoted_daily_champion:{ent.tree_id}"
        warning, experimental = "", False
    elif harness_ref == "research-champion":
        if not arch.research_champion_id:
            raise SystemExit("No research champion exists in archive yet.")
        ent = arch.entries[arch.research_champion_id]
        if ent.status != "active":
            raise SystemExit(f"Research champion {ent.tree_id} is {ent.status!r}, not active; refusing.")
        lane = f"experimental_research_champion:{ent.tree_id}"
        warning = "EXPERIMENTAL: research champion has NOT passed operator-approved daily promotion gates."
        experimental = True
    elif harness_ref in arch.entries:
        ent = arch.entries[harness_ref]
        if ent.status == "active":
            experimental = ent.tree_id != arch.daily_champion_id
            warning = "EXPERIMENTAL: entry is not the operator-promoted daily champion." if experimental else ""
            lane = f"explicit_archive_entry:{ent.tree_id}"
        elif ent.status == "research":
            if not confirm:
                raise SystemExit(
                    f"Archive entry {ent.tree_id} is a research (stepping-stone) entry; pass --confirm-experimental to use it."
                )
            experimental = True
            warning = "EXPERIMENTAL: research archive entry (not active, not promoted); explicitly confirmed by the operator."
            lane = f"experimental_research_entry:{ent.tree_id}"
        else:
            raise SystemExit(f"Archive entry {ent.tree_id} has status {ent.status!r}; only active (or confirmed research) entries can be used.")
    else:
        raise SystemExit(f"Unknown harness reference {harness_ref!r} in archive {archive_root}")
    if not ent.validation_passed:
        raise SystemExit(f"Archive entry {ent.tree_id} failed validation: {ent.validation_errors[:5]}")
    errs = validate_generic_candidate_tree(dict(ent.tree))
    if errs:
        raise SystemExit(f"Archive entry {ent.tree_id} no longer validates: {errs[:5]}")
    out.update(tree=dict(ent.tree), tree_id=ent.tree_id, lane_status=lane, warning=warning, experimental=experimental)
    return out


def _with_daily_lock(function):
    from functools import wraps

    @wraps(function)
    def locked(repo, *args, **kwargs):
        from .daily_install import checkout_lock
        with checkout_lock(Path(repo)):
            return function(repo, *args, **kwargs)
    return locked


def _exclude_evoh_dir(repo: Path) -> None:
    from .daily_install import ensure_local_exclude

    ensure_local_exclude(repo, owner="prepare")


@_with_daily_lock
def prepare_daily_harness(repo: Path, resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Write the validated tree and the session settings under `<repo>/.evoh/daily_harness/`.

    Preparation alone does not activate or promote a tree. The complete intended
    file set is recorded before publication, so stop can also recover an interrupted
    preparation without claiming late user files or following symlink ancestors.
    """
    from . import harness_tree as HT
    from .daily_install import ensure_local_exclude, owned_path

    repo = Path(repo).resolve()
    pending = _read_apply_journal(repo)
    if pending:
        if pending.get("phase") == "applied":
            raise SystemExit("a daily harness is applied; run `evoh daily stop` first")
        recovered = strip_daily_harness(repo, pending)
        if recovered["kept_modified"]:
            raise SystemExit(f"interrupted apply has modified files; review `evoh daily stop`: {recovered['kept_modified'][:10]}")
    base = owned_path(repo, DAILY_HARNESS_REL)
    created_parents = [p.relative_to(repo).as_posix() for p in (base.parent,) if not p.exists()]
    previous_exclude = None
    if base.exists():
        sp = owned_path(repo, DAILY_HARNESS_REL / "settings.json")
        try:
            previous = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SystemExit("refusing to replace unrecognized daily_harness directory") from None
        if previous.get("applied"):
            raise SystemExit("a daily harness is applied; run `evoh daily stop` first")
        created_parents = previous.get("created_parents", created_parents)
        previous_exclude = previous.get("exclude")
        kept = _clean_prepared_harness(repo, previous)
        if kept:
            raise SystemExit(f"refusing to replace modified prepared files: {kept[:10]}")
    tree = dict(resolved.get("tree") or {})
    tree_dir = base / "tree"
    # Render before touching the checkout. The complete intended preparation is
    # recorded before the first source file, just like applied delivery.
    with tempfile.TemporaryDirectory(prefix="evoh-daily-prepare-") as temporary:
        probe = Path(temporary) / "tree"
        if tree:
            HT.write_tree(HT.EVOH_B_SURFACE, tree, probe, stubs=False)
        bodies = {"tree/" + path.relative_to(probe).as_posix(): path.read_bytes()
                  for path in sorted(probe.rglob("*")) if path.is_file()}
    directories = set()
    for rel in bodies:
        parent = Path(rel).parent
        while parent != Path("."):
            directories.add(parent.as_posix())
            parent = parent.parent
    exclude = ensure_local_exclude(repo, owner="prepare", previous=previous_exclude)
    settings = {
        "schema": DAILY_HARNESS_SCHEMA,
        "harness_ref": resolved["harness_ref"],
        "tree_id": resolved.get("tree_id"),
        "tree_fingerprint": HT.tree_fingerprint(tree) if tree else None,
        # The stream/candidate id format (`tree:<16 hex>`), also for archive (`gen:`) entries.
        "stream_tree_id": "tree:" + HT.tree_fingerprint(tree)[:16] if tree else None,
        "tree_dir": str(tree_dir) if tree else None,
        "components": sorted(tree),
        "lane_status": resolved["lane_status"],
        "experimental": bool(resolved.get("experimental")),
        "warning": resolved.get("warning", ""),
        "auto_loaded": False,
        "auto_promoted": False,
        "applies_to": "new sessions started after this command; running sessions are unchanged",
        "prepared_at": time.time(),
        "exclude": exclude,
        "prepared_sha256": {rel: hashlib.sha256(body).hexdigest() for rel, body in bodies.items()},
        "prepared_dirs": sorted(directories),
        "prepared_proofs": {}, "prepared_dir_proofs": {}, "prepare_stages": {}, "prepare_phase": "preparing",
        "created_parents": created_parents,
    }
    base.mkdir(parents=True, exist_ok=True)
    from .daily_install import sync_directory
    sync_directory(base.parent)
    sync_directory(repo)
    _save_prepared_settings(base / "settings.json", settings)
    for rel in sorted(directories, key=lambda path: len(Path(path).parts)):
        directory = owned_path(repo, DAILY_HARNESS_REL / rel)
        directory.mkdir()
        settings["prepared_dir_proofs"][rel] = _inode(directory)
        _save_prepared_settings(base / "settings.json", settings)
    for index, (rel, body) in enumerate(bodies.items()):
        stage_name = f".prepare-{index}.stage"
        stage = base / stage_name
        proof = {"sha256": hashlib.sha256(body).hexdigest()}
        settings["prepare_stages"][stage_name] = proof
        _save_prepared_settings(base / "settings.json", settings)
        with stage.open("xb") as stream:
            os.chmod(stage, 0o600)
            proof["inode"] = _inode(stage)
            _save_prepared_settings(base / "settings.json", settings)
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        settings["prepared_proofs"][rel] = proof["inode"]
        _save_prepared_settings(base / "settings.json", settings)
        target = owned_path(repo, DAILY_HARNESS_REL / rel)
        os.link(stage, target)
        stage.unlink()
        sync_directory(target.parent)
    settings["prepare_phase"] = "prepared"
    _save_prepared_settings(base / "settings.json", settings)
    return {"prepared_dir": str(base), "settings_path": str(base / "settings.json"), **settings}


def _save_prepared_settings(path: Path, settings: dict[str, Any]) -> None:
    from .daily_install import atomic_json

    settings["settings_sha256"] = _prepared_settings_digest(settings)
    atomic_json(path, settings)


@_with_daily_lock
def apply_daily_harness(repo: Path, tree: Mapping[str, str]) -> dict[str, Any]:
    """Deliver a prepared tree into the repository for NEW sessions (explicit `--apply`; rev2 §18.5).

    Uses the executor delivery (`AGENTS.md` block between markers, `.opencode/skills|agents/`,
    `scripts/`, `.evoh/programs|policies/`) but never overwrites a file the user already has: any
    clash refuses the whole apply. Intended hashes and staged inode proofs are fsync'd
    before publication. Stop/rollback can therefore recover an interrupted apply and
    retain late user files even when their bytes equal the intended delivery.
    """
    from . import harness_tree as HT
    from .substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER, Install, apply_install_to_workspace
    from .daily_install import atomic_json, owned_path, sync_directory
    import uuid

    repo = Path(repo).resolve()
    if _read_apply_journal(repo):
        raise SystemExit("an applied or interrupted harness has an ownership journal; run `evoh daily stop` first")
    created_dirs: set[str] = set()
    agents_record = None
    sp = owned_path(repo, DAILY_HARNESS_REL / "settings.json")
    settings_snapshot = None
    if sp.exists():
        settings_snapshot = json.loads(sp.read_text(encoding="utf-8"))
        if not isinstance(settings_snapshot, dict) or settings_snapshot.get("settings_sha256") != _prepared_settings_digest(settings_snapshot):
            raise SystemExit("refusing to apply: prepared settings were modified or have no ownership hash")
    with tempfile.TemporaryDirectory(prefix="evoh-daily-apply-") as td:
        probe = Path(td) / "ws"
        written = apply_install_to_workspace(Install(staging_dir=Path(td), fingerprint=HT.tree_fingerprint(dict(tree)), tree=dict(tree)), probe)
        files = sorted(str(f.relative_to(probe)) for f in probe.rglob("*") if f.is_file())
        if (repo / "AGENTS.md").is_symlink():
            raise SystemExit("refusing to apply: AGENTS.md is a symlink; EvoH never edits a file through a symlink "
                             "(replace it with a regular file, or apply a tree without an AGENTS.md block)")
        try:
            targets = {rel: owned_path(repo, rel) for rel in files}
        except ValueError as exc:
            raise SystemExit(f"refusing to apply: {exc}") from None
        # owned_path checks every ancestor, not just leaf collisions. No source
        # or ownership files have been changed if this preflight refuses.
        clashes = [rel for rel, target in targets.items() if rel != "AGENTS.md" and target.exists()]
        if clashes:
            raise SystemExit(f"refusing to apply: these files already exist in the repository: {clashes[:10]}")
        agents = owned_path(repo, "AGENTS.md")
        original = agents.read_bytes() if agents.is_file() else b""
        if agents.exists() and not agents.is_file():
            raise SystemExit("refusing to apply: AGENTS.md is not a regular file")
        if AGENTS_BEGIN_MARKER.encode() in original or AGENTS_END_MARKER.encode() in original:
            raise SystemExit("refusing to apply: AGENTS.md already carries an EvoH block (run `evoh daily stop` first)")
        # Render only in a fresh directory, then append at the byte boundary. The
        # executor's text-mode delivery would normalize existing CRLF/whitespace.
        if "AGENTS.md" in targets:
            import base64

            newline = b"\r\n" if b"\r\n" in original else b"\n"
            block = (probe / "AGENTS.md").read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline)
            separator = b"" if not original or original.endswith(newline * 2) else (newline if original.endswith(newline) else newline * 2)
            insertion = separator + block
            agents_record = {"original_existed": agents.exists(), "original_size": len(original),
                             "original_sha256": hashlib.sha256(original).hexdigest(),
                             "block_size": len(block), "block_sha256": hashlib.sha256(block).hexdigest(),
                             "insertion_size": len(insertion), "insertion_sha256": hashlib.sha256(insertion).hexdigest(),
                             "separator_size": len(separator)}
            # The exact original bytes (plan A7.1), so a stop after user edits can still report
            # and compare against what the user had; the journal lives under the excluded .evoh/.
            if len(original) <= AGENTS_ORIGINAL_MAX_BYTES:
                agents_record["original_b64"] = base64.b64encode(original).decode("ascii")
        bodies = {rel: (original + insertion if rel == "AGENTS.md" else (probe / rel).read_bytes())
                  for rel in files}
        if agents_record is not None:
            agents_record["original_inode"] = _inode(agents) if agents.exists() else None
        for rel, target in targets.items():
            parent = target.parent
            while parent != repo and not parent.exists():
                created_dirs.add(parent.relative_to(repo).as_posix())
                parent = parent.parent
        journal_path = owned_path(repo, ".evoh/daily_apply.json")
        if not journal_path.parent.exists():
            created_dirs.add(".evoh")
            journal_path.parent.mkdir()
            sync_directory(repo)
        applied = {"schema": "evoh.daily_apply/v1", "transaction_id": uuid.uuid4().hex, "phase": "applying",
                   "written": {key: list(value) for key, value in written.items()},
                   "sha256": {rel: hashlib.sha256(body).hexdigest() for rel, body in bodies.items() if rel != "AGENTS.md"},
                   "agents_md": agents_record, "created_dirs": sorted(created_dirs),
                   "file_proofs": {}, "directory_proofs": {}, "stage_files": {}, "strip_results": {},
                   "warnings": _daily_git_warnings(repo, files)}
        if ".evoh" in created_dirs:
            applied["directory_proofs"][".evoh"] = _inode(journal_path.parent)
        # Delivered scripts/ and .opencode/ files are git-excluded (AGENTS.md is the user's file,
        # .evoh/ has its own line); the planned block is journaled before it is written.
        excluded = [rel for rel in files if rel != "AGENTS.md" and not rel.startswith(".evoh/")]
        if excluded:
            from .daily_install import plan_exclude_block
            applied["exclude_block"] = plan_exclude_block(repo, applied["transaction_id"], excluded)
        # Every target/hash/directory intention is fsync'd BEFORE delivery. The
        # independent journal also covers direct API callers with no preparation.
        _persist_apply_journal(repo, applied)
        if applied.get("exclude_block"):
            from .daily_install import write_exclude_block
            write_exclude_block(repo, applied["exclude_block"])
        if settings_snapshot is not None:
            settings_snapshot["applied"] = applied
            atomic_json(sp, settings_snapshot)
        for rel in sorted(created_dirs, key=lambda path: len(Path(path).parts)):
            if rel == ".evoh":
                continue
            directory = owned_path(repo, rel)
            directory.mkdir()  # exclusive; a new user-created ancestor is not claimed
            sync_directory(directory.parent)
            applied["directory_proofs"][rel] = _inode(directory)
            _persist_apply_journal(repo, applied)
        for index, (rel, target) in enumerate(targets.items()):
            stage_rel = f".evoh/.daily-apply-{applied['transaction_id']}-{index}.stage"
            stage = owned_path(repo, stage_rel)
            proof = {"target": rel, "sha256": hashlib.sha256(bodies[rel]).hexdigest()}
            applied["stage_files"][stage_rel] = proof
            _persist_apply_journal(repo, applied)
            with stage.open("xb") as stream:
                os.chmod(stage, 0o600)
                proof["inode"] = _inode(stage)
                _persist_apply_journal(repo, applied)
                stream.write(bodies[rel])
                stream.flush()
                os.fsync(stream.fileno())
            sync_directory(stage.parent)
            # The staged inode is a durable ownership proof BEFORE publication.
            # A crash after link/replace cannot turn a user-created same-name
            # file into a file that stop is allowed to delete.
            applied["file_proofs"][rel] = {"inode": proof["inode"], "sha256": proof["sha256"]}
            _persist_apply_journal(repo, applied)
            owned_path(repo, rel)  # repeat ancestor check immediately before publication
            if rel == "AGENTS.md":
                if agents_record["original_existed"]:
                    if not target.is_file() or _inode(target) != agents_record["original_inode"] or hashlib.sha256(target.read_bytes()).hexdigest() != agents_record["original_sha256"]:
                        raise RuntimeError("AGENTS.md changed during apply; its edits were preserved; run `evoh daily stop`")
                    os.chmod(stage, target.stat().st_mode & 0o777)
                    os.replace(stage, target)
                else:
                    os.link(stage, target)
                    stage.unlink()
            else:
                os.link(stage, target)  # no overwrite, even if a user creates a late collision
                stage.unlink()
            sync_directory(target.parent)
            sync_directory(journal_path.parent)
        applied["phase"] = "committing"
        _persist_apply_journal(repo, applied)
        if settings_snapshot is not None:
            finished = {**applied, "phase": "applied"}
            finished["journal_sha256"] = _apply_journal_digest(finished)
            settings_snapshot["applied"] = finished
            atomic_json(sp, settings_snapshot)
        # No settings write follows this commit point. If settings publication
        # fails, prepare/rollback still sees a recoverable 'committing' intent.
        applied["phase"] = "applied"
        _persist_apply_journal(repo, applied)
        return applied


def _inode(path: Path) -> list[int]:
    value = path.stat(follow_symlinks=False)
    return [value.st_dev, value.st_ino]


def _read_apply_journal(repo: Path) -> dict[str, Any] | None:
    from .daily_install import owned_path

    path = owned_path(repo, ".evoh/daily_apply.json")
    if not path.exists():
        return None
    value = json.loads(path.read_text())
    if not isinstance(value, dict) or value.get("schema") != "evoh.daily_apply/v1" or not value.get("transaction_id"):
        raise ValueError("unrecognized apply journal; inspect .evoh/daily_apply.json before continuing")
    if value.get("journal_sha256") != _apply_journal_digest(value):
        raise ValueError("apply journal was modified; inspect it before continuing")
    return value


def _persist_apply_journal(repo: Path, applied: Mapping[str, Any]) -> None:
    from .daily_install import atomic_json, owned_path, sync_directory

    body = {key: value for key, value in applied.items() if key != "journal_sha256"}
    checksum = _apply_journal_digest(body)
    if isinstance(applied, dict):
        applied["journal_sha256"] = checksum
    atomic_json(owned_path(repo, ".evoh/daily_apply.json"), {**body, "journal_sha256": checksum})
    sync_directory(repo)  # persist a newly prepared .evoh ancestor before external delivery


def _apply_journal_digest(value: Mapping[str, Any]) -> str:
    body = {key: item for key, item in value.items() if key != "journal_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _without_marker_lines(content: bytes, markers: tuple[bytes, ...]) -> bytes:
    """`content` with each EvoH marker removed; a line left blank by it is removed with its newline."""
    out = []
    for line in content.splitlines(keepends=True):
        body = line.rstrip(b"\r\n")
        if any(m in body for m in markers):
            for m in markers:
                body = body.replace(m, b"")
            if not body.strip():
                continue
            line = body + line[len(line.rstrip(b"\r\n")):]
        out.append(line)
    return b"".join(out)


@_with_daily_lock
def strip_daily_harness(repo: Path, applied: Mapping[str, Any], *, release_agents_md: bool = False) -> dict[str, Any]:
    """Recover/reverse apply using block hashes and inode-proved unchanged files.

    Edited or unverifiable stages are retained with the journal, never guessed
    away. A successful strip clears its ownership from settings and removes the
    finished journal; stable flock files live outside the checkout.

    `AGENTS.md` never traps the operator: when its EvoH block was edited, EvoH keeps
    all of its text, removes only the two marker lines and releases ownership; when
    the block is gone (deleted, moved, or a checkout replaced the file) or the file is
    now a symlink, ownership is released without touching it. Each release is
    reported in `released`. `release_agents_md` also releases a block EvoH cannot
    prove it published (an interrupted apply).
    """
    from .substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER
    from .daily_install import atomic_json, owned_path, sync_directory

    repo = Path(repo).resolve()
    journal = _read_apply_journal(repo)
    if journal:
        if journal.get("transaction_id") != applied.get("transaction_id"):
            raise ValueError("a different apply transaction owns the current journal; run `evoh daily stop`")
        applied = journal
    modern = applied.get("schema") == "evoh.daily_apply/v1"
    if modern:
        applied = dict(applied)
        sp = owned_path(repo, DAILY_HARNESS_REL / "settings.json")
        try:
            settings = json.loads(sp.read_text()) if sp.is_file() and not sp.is_symlink() else None
        except (OSError, ValueError):
            settings = None  # missing or truncated: the journal alone proves the apply
        if not isinstance(settings, dict):
            settings = None
        if settings is not None and settings.get("settings_sha256") != _prepared_settings_digest(settings):
            return {"removed": [], "kept_modified": [(DAILY_HARNESS_REL / "settings.json").as_posix()], "warnings": []}
        applied["was_published"] = applied.get("was_published") or applied.get("phase") == "applied"
        applied["phase"] = "stripping"
        if journal:
            _persist_apply_journal(repo, applied)
    removed: list[str] = []
    kept: list[str] = []
    if modern:
        for rel, proof in applied.get("stage_files", {}).items():
            stage = owned_path(repo, rel)
            if not stage.exists():
                continue
            if (not stage.is_file() or _inode(stage) != proof.get("inode")
                    or hashlib.sha256(stage.read_bytes()).hexdigest() != proof["sha256"]):
                kept.append(rel)
            else:
                stage.unlink()
                sync_directory(stage.parent)
        if kept:
            return {"removed": [], "kept_modified": kept, "warnings": []}
    paths = list((applied.get("sha256") or {}).keys())
    if applied.get("agents_md") or (applied.get("written") or {}).get("agents_md"):
        paths.append("AGENTS.md")
    git_warnings = _daily_git_warnings(repo, paths)
    released: list[dict[str, Any]] = []
    if "AGENTS.md" in paths:
        record = applied.get("agents_md") or {}
        begin = AGENTS_BEGIN_MARKER.encode()
        end = AGENTS_END_MARKER.encode()
        try:
            if (repo / "AGENTS.md").is_symlink():
                released.append({"path": "AGENTS.md", "action": "released_untouched",
                                 "reason": "AGENTS.md is now a symlink; EvoH never follows it"})
                raise _Released()
            agents = owned_path(repo, "AGENTS.md")
            if agents.exists() and not agents.is_file():
                if not release_agents_md:
                    raise ValueError("AGENTS.md is not a regular file")
                released.append({"path": "AGENTS.md", "action": "released_untouched", "reason": "not a regular file"})
                raise _Released()
            content = agents.read_bytes() if agents.is_file() else b""
            previous_strip = (applied.get("strip_results") or {}).get("AGENTS.md")
            proof = (applied.get("file_proofs") or {}).get("AGENTS.md")
            original = _recorded_original(record)
            if begin not in content and end not in content:
                if agents.is_file() and hashlib.sha256(content).hexdigest() != record.get("original_sha256") and not previous_strip:
                    # The block was deleted or moved out, its markers edited, or a checkout replaced
                    # the file. Without the markers EvoH cannot tell its text from the user's.
                    released.append({"path": "AGENTS.md", "action": "released_untouched",
                                     "reason": "the EvoH block markers are gone (block deleted or moved, markers edited, or "
                                               "the file replaced); AGENTS.md was kept as it is",
                                     "original_bytes_recorded": original is not None})
            else:
                start = content.find(begin)
                size = int(record.get("block_size", 0))
                block = content[start:start + size] if start >= 0 else b""
                owned = (not modern or (proof and (_inode(agents) == proof.get("inode") or applied.get("was_published") or previous_strip)))
                exact = (owned and content.count(begin) == 1 and content.count(end) == 1 and size
                         and hashlib.sha256(block).hexdigest() == record.get("block_sha256"))
                if not exact:
                    if not (owned or release_agents_md):
                        raise ValueError("EvoH cannot prove it published this AGENTS.md block")
                    cleaned = _without_marker_lines(content, (begin, end))
                    outside = None
                    if content.count(begin) == 1 and content.count(end) == 1 and start < content.find(end):
                        stop = content.find(end) + len(end)
                        stop += 2 if content[stop:stop + 2] == b"\r\n" else 1 if content[stop:stop + 1] == b"\n" else 0
                        outside = content[:max(0, start - int(record.get("separator_size", 0)))] + content[stop:]
                    if modern:
                        applied.setdefault("strip_results", {})["AGENTS.md"] = {"sha256": hashlib.sha256(cleaned).hexdigest(),
                                                                                "released": True}
                        _persist_apply_journal(repo, applied)
                    if agents.read_bytes() != content:
                        raise RuntimeError("AGENTS.md changed during strip; edits were preserved")
                    from .daily_install import atomic_bytes
                    atomic_bytes(agents, cleaned, mode=agents.stat().st_mode & 0o777)
                    released.append({"path": "AGENTS.md", "action": "kept_text_removed_markers",
                                     "reason": "the EvoH block was edited since apply" if owned else "explicit --release-agents-md",
                                     "text_outside_block_unchanged": bool(original is not None and outside == original),
                                     "note": "review AGENTS.md and delete harness text you do not want"})
                else:
                    # Ownership metadata contains hashes/sizes, not a backup of
                    # team rules. Atomic stages are private and removed on success
                    # (or retained, with their proof, for interrupted recovery).
                    offset = start - int(record["separator_size"])
                    ins_size = int(record["insertion_size"])
                    insertion = content[offset:offset + ins_size]
                    if offset >= 0 and hashlib.sha256(insertion).hexdigest() == record["insertion_sha256"]:
                        cleaned = content[:offset] + content[offset + ins_size:]
                    else:
                        cleaned = content[:start] + content[start + size:]
                    if modern:
                        # Journal the strip result before atomically replacing
                        # AGENTS. A crash after replacement is then idempotent,
                        # including user edits outside the owned block.
                        strip_stage_rel = f".evoh/.daily-strip-{applied['transaction_id']}.stage"
                        applied.setdefault("strip_results", {})["AGENTS.md"] = {"sha256": hashlib.sha256(cleaned).hexdigest()}
                        applied.setdefault("stage_files", {})[strip_stage_rel] = {"target": "AGENTS.md", "sha256": hashlib.sha256(cleaned).hexdigest()}
                        _persist_apply_journal(repo, applied)
                        if cleaned or record.get("original_existed"):
                            stage = owned_path(repo, strip_stage_rel)
                            with stage.open("xb") as stream:
                                os.chmod(stage, agents.stat().st_mode & 0o777)
                                applied["stage_files"][strip_stage_rel]["inode"] = _inode(stage)
                                _persist_apply_journal(repo, applied)
                                stream.write(cleaned)
                                stream.flush()
                                os.fsync(stream.fileno())
                            if agents.read_bytes() != content:
                                raise RuntimeError("AGENTS.md changed during strip; edits were preserved")
                            os.replace(stage, agents)
                            sync_directory(stage.parent)
                        else:
                            if agents.read_bytes() != content:
                                raise RuntimeError("AGENTS.md changed during strip; edits were preserved")
                            agents.unlink()
                        sync_directory(repo)
                    elif cleaned or record.get("original_existed"):
                        from .daily_install import atomic_bytes
                        atomic_bytes(agents, cleaned, mode=agents.stat().st_mode & 0o777)
                    else:
                        agents.unlink()
                    removed.append("AGENTS.md (EvoH block)")
        except _Released:
            pass
        except (ValueError, KeyError, OSError, RuntimeError):
            if release_agents_md:
                released.append({"path": "AGENTS.md", "action": "released_untouched", "reason": "explicit --release-agents-md"})
            else:
                kept.append("AGENTS.md (EvoH block)")
    for rel, digest in sorted((applied.get("sha256") or {}).items()):
        try:
            f = owned_path(repo, rel)
        except ValueError:
            kept.append(rel)
            continue
        if not f.is_file():
            if f.exists():
                kept.append(rel)
            continue
        if hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            kept.append(rel)  # edited since apply: never delete user work
            continue
        if modern and _inode(f) != ((applied.get("file_proofs") or {}).get(rel) or {}).get("inode"):
            kept.append(rel)  # a late user-created/replaced file is not ours, even if its bytes match
            continue
        f.unlink()
        sync_directory(f.parent)
        removed.append(rel)
    for rel in sorted(applied.get("created_dirs", []), key=lambda p: len(Path(p).parts), reverse=True):
        try:
            parent = owned_path(repo, rel)
            if parent.exists() and modern and _inode(parent) != (applied.get("directory_proofs") or {}).get(rel):
                kept.append(rel)
                continue
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except (ValueError, OSError):
            kept.append(rel)
    if modern and not kept:
        if applied.get("exclude_block"):
            from .daily_install import remove_exclude_block
            if not remove_exclude_block(repo, applied["exclude_block"]):
                git_warnings.append("git info/exclude: the EvoH block for delivered files was edited; it was kept")
        applied["phase"] = "stripped"
        _persist_apply_journal(repo, applied)
        if settings is not None:
            current_applied = settings.get("applied") or {}
            if current_applied and current_applied.get("transaction_id") != applied.get("transaction_id"):
                kept.append((DAILY_HARNESS_REL / "settings.json").as_posix())
            else:
                settings["applied"] = None
                atomic_json(sp, settings)
        if not kept:
            path = owned_path(repo, ".evoh/daily_apply.json")
            path.unlink(missing_ok=True)
            sync_directory(path.parent)
            for rel in sorted(applied.get("created_dirs", []), key=lambda path: len(Path(path).parts), reverse=True):
                directory = owned_path(repo, rel)
                if directory.is_dir() and _inode(directory) == (applied.get("directory_proofs") or {}).get(rel) and not any(directory.iterdir()):
                    directory.rmdir()
    return {"removed": removed, "kept_modified": sorted(set(kept)), "warnings": git_warnings, "released": released}


class _Released(Exception):
    """AGENTS.md ownership was released without a change to the file."""


def _recorded_original(record: Mapping[str, Any]) -> bytes | None:
    import base64

    raw = record.get("original_b64")
    if not isinstance(raw, str):
        return None
    try:
        value = base64.b64decode(raw, validate=True)
    except ValueError:
        return None
    return value if hashlib.sha256(value).hexdigest() == record.get("original_sha256") else None


def _daily_git_warnings(repo: Path, paths: list[str]) -> list[str]:
    """Warn only when applied EvoH content is staged or committed: an applied file in the index or
    HEAD, or an index/HEAD `AGENTS.md` that carries the EvoH block. Undo cannot remove it from history."""
    import subprocess
    from .substrate_v2 import AGENTS_BEGIN_MARKER

    if not paths:
        return []

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=repo, capture_output=True, check=False)

    warnings = []
    files = [p for p in paths if p != "AGENTS.md"]
    if files:
        listed: set[str] = set()
        for args in (("ls-files", "-z", "--", *files), ("ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *files)):
            proc = git(*args)
            if proc.returncode == 0:
                listed |= {p for p in proc.stdout.decode("utf-8", errors="replace").split("\0") if p}
        warnings += [f"{path}: applied content is staged or committed; review git diff --cached and git history"
                     for path in sorted(listed)]
    if "AGENTS.md" in paths:
        for ref, where in ((":AGENTS.md", "staged"), ("HEAD:AGENTS.md", "committed")):
            proc = git("show", ref)
            if proc.returncode == 0 and AGENTS_BEGIN_MARKER.encode() in proc.stdout:
                warnings.append(f"AGENTS.md: the EvoH block is {where}; review git diff --cached and git history")
    return warnings


def _clean_prepared_harness(repo: Path, settings: Mapping[str, Any]) -> list[str]:
    """Delete known unchanged preparation files, never recursively delete user additions."""
    from .daily_install import owned_path

    base = owned_path(repo, DAILY_HARNESS_REL)
    if (base / "settings.json").is_symlink():
        return [(DAILY_HARNESS_REL / "settings.json").as_posix()]
    expected = settings.get("prepared_sha256")
    if settings.get("schema") != DAILY_HARNESS_SCHEMA or not isinstance(expected, dict):
        return [str(DAILY_HARNESS_REL) + " (legacy/unrecognized ownership; inspect manually)"]
    if settings.get("settings_sha256") != _prepared_settings_digest(settings):
        return [(DAILY_HARNESS_REL / "settings.json").as_posix()]
    kept = []
    unchanged = []
    expected_dirs = set(settings.get("prepared_dirs", []))
    for path in sorted(base.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            rel = path.relative_to(base).as_posix()
            if rel not in expected_dirs or ("prepared_dir_proofs" in settings and _inode(path) != settings["prepared_dir_proofs"].get(rel)):
                kept.append(path.relative_to(repo).as_posix())
            continue
        rel = path.relative_to(base).as_posix()
        if rel == "settings.json":
            continue
        stage = (settings.get("prepare_stages") or {}).get(rel)
        digest = stage.get("sha256") if stage else expected.get(rel)
        inode = stage.get("inode") if stage else (settings.get("prepared_proofs") or {}).get(rel)
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest or ("prepared_proofs" in settings and _inode(path) != inode):
            kept.append(path.relative_to(repo).as_posix())
        else:
            unchanged.append(path)
    if kept:
        return kept
    for path in unchanged:
        path.unlink()
    (base / "settings.json").unlink(missing_ok=True)
    for directory in sorted((p for p in base.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        if not any(directory.iterdir()):
            directory.rmdir()
    if base.is_dir() and not any(base.iterdir()):
        base.rmdir()
    return []


def _prepared_settings_digest(settings: Mapping[str, Any]) -> str:
    # Apply ownership and the display-only applicability string are updated by
    # start after prepare; every other setting is part of the owned file hash.
    body = {k: v for k, v in settings.items() if k not in ("settings_sha256", "applied", "applies_to")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@_with_daily_lock
def stop_daily_harness(repo: Path, *, release_agents_md: bool = False) -> dict[str, Any]:
    """Safe stop helper for CLI dispatch and uninstall; retain records for edited files.

    A missing or truncated `settings.json` does not block the way back: a valid apply journal
    still strips the applied harness; the unverifiable prepared files are kept and reported.
    """
    from .daily_install import owned_path, remove_local_exclude, release_exclude_owner

    repo = Path(repo).resolve()
    try:
        pending = _read_apply_journal(repo)
        base = owned_path(repo, DAILY_HARNESS_REL)
    except (ValueError, OSError):
        return {"stopped": False, "kept_modified": [".evoh/daily_apply.json"], "reason": "invalid apply ownership journal or ancestor"}
    if not base.exists():
        if pending:
            stripped = strip_daily_harness(repo, pending, release_agents_md=release_agents_md)
            if not stripped["kept_modified"]:
                release_exclude_owner(repo, "prepare")
            return {"stopped": not stripped["kept_modified"], "stripped": stripped, "released": stripped.get("released", []),
                    "kept_modified": stripped["kept_modified"], "recovered_interrupted_apply": True}
        release_exclude_owner(repo, "prepare")
        return {"stopped": False, "reason": "no prepared daily harness", "prepared_dir": str(base)}
    if (base / "settings.json").is_symlink():
        return {"stopped": False, "kept_modified": [(DAILY_HARNESS_REL / "settings.json").as_posix()],
                "reason": "ownership record replaced with a symlink"}
    try:
        settings = json.loads((base / "settings.json").read_text(encoding="utf-8"))
        if not isinstance(settings, dict):
            raise ValueError("not an object")
    except (OSError, ValueError):
        if not pending:
            return {"stopped": False, "kept_modified": [str(DAILY_HARNESS_REL)], "reason": "unrecognized ownership record"}
        stripped = strip_daily_harness(repo, pending, release_agents_md=release_agents_md)
        kept = list(stripped["kept_modified"]) + [f"{DAILY_HARNESS_REL} (settings.json missing or unreadable: the applied "
                                                  "harness was removed through its journal; the prepared files cannot be "
                                                  "verified and were kept; delete the directory by hand)"]
        return {"stopped": False, "stripped": stripped, "released": stripped.get("released", []), "kept_modified": kept,
                "reason": "prepared settings missing or unreadable; recovered the apply from its journal"}
    stripped = (strip_daily_harness(repo, pending or settings["applied"], release_agents_md=release_agents_md)
                if pending or settings.get("applied") else None)
    kept = (stripped or {}).get("kept_modified", [])
    if not kept:
        kept = _clean_prepared_harness(repo, settings)
    if not kept:
        exclude = settings.get("exclude") or {}
        if exclude.get("shared"):
            remove_local_exclude(repo, exclude)
        else:
            # Upgrade a legacy insertion proof into the common registry before
            # releasing it, so installed worktrees retain their claims.
            from .daily_install import ensure_local_exclude
            claim = ensure_local_exclude(repo, owner="prepare", previous=exclude)
            remove_local_exclude(repo, claim)
        for rel in settings.get("created_parents", []):
            parent = owned_path(repo, rel)
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
    return {"stopped": not kept, "removed": str(base) if not kept else None, "prepared_dir": str(base),
            "harness_ref": settings.get("harness_ref"), "tree_id": settings.get("tree_id"),
            "stripped": stripped, "released": (stripped or {}).get("released", []), "kept_modified": kept}


def _notify_reload(repo: Path, data_root: Path | None) -> str | None:
    """Tell running sidecars to reload, without creating daily data for a never-installed repository."""
    from .profiles import repo_data_dir

    if not repo_data_dir(repo, data_root).is_dir():
        return None
    from .daily_runtime import request_reload
    return request_reload(repo, data_root=data_root)


@_with_daily_lock
def _record_start_apply(repo: Path, settings_path: Path, applied: Mapping[str, Any]) -> None:
    """Atomically record the finished apply in the prepared settings (under the checkout lock)."""
    from .daily_install import atomic_json

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["applied"] = dict(applied)
    settings["applies_to"] = "new OpenCode sessions in this repository until `evoh daily stop`"
    atomic_json(settings_path, settings)


def _cmd_daily_start(args: argparse.Namespace) -> int:
    """Tier C opt-in daily experimental lane: explicit `--harness`, validated, prepared; no auto-loading or promotion."""
    resolved = _resolve_daily_harness(args)
    repo = Path(args.repo).resolve()
    if getattr(args, "apply", False) and resolved.get("experimental") and not getattr(args, "confirm_experimental", False):
        # Refuse before preparing anything.
        raise SystemExit("`--apply` of an EXPERIMENTAL harness also needs --confirm-experimental")
    current = _prepared_dir(repo) / "settings.json"
    if current.is_file() and not getattr(args, "dry_run", False):
        try:
            applied_before = json.loads(current.read_text(encoding="utf-8")).get("applied")
        except json.JSONDecodeError:
            applied_before = None
        if applied_before:
            # Preparing again would lose the record of what was delivered (and so the way back).
            raise SystemExit("a daily harness is applied in this repository; run `evoh daily stop` first")
    prepared = prepare_daily_harness(repo, resolved) if not getattr(args, "dry_run", False) else None
    tree = resolved.get("tree") or {}
    from .daily_capabilities import capability_matrix
    capabilities = capability_matrix(repo, tree=tree, applied=bool(getattr(args, "apply", False)))
    applied = None
    if getattr(args, "apply", False) and prepared is not None and tree:
        applied = apply_daily_harness(repo, tree)
        _record_start_apply(repo, Path(prepared["settings_path"]), applied)
        _notify_reload(repo, _data_root(args))
    plan = {
        "lane": "daily_start_opt_in",
        "auto_loaded": False,
        "auto_promoted": False,
        "repo": str(repo),
        "harness_ref": resolved["harness_ref"],
        "tree_id": resolved.get("tree_id"),
        "lane_status": resolved["lane_status"],
        "experimental": bool(resolved.get("experimental")),
        "component_count": len(tree),
        "components": sorted(tree.keys()),
        "warning": resolved.get("warning", ""),
        "prepared": prepared,
        "applied": applied,
        "capabilities": capabilities,
        "reversible_with": "evoh daily stop",
    }
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(plan, indent=2, sort_keys=True))
    return 0


def _cmd_daily_stop(args: argparse.Namespace) -> int:
    """Remove the prepared daily harness (reverses `evoh daily start`)."""
    result = stop_daily_harness(Path(args.repo), release_agents_md=bool(getattr(args, "release_agents_md", False)))
    result["reload_notification"] = _notify_reload(Path(args.repo), _data_root(args))
    return _print(result)


def add_daily_commands(sub: argparse._SubParsersAction) -> None:
    p_daily = sub.add_parser("daily", help="Daily use: install, capture toggles, status, card, distill, reset (P1)")
    dsub = p_daily.add_subparsers(dest="daily_cmd", required=True)

    def common(p: argparse.ArgumentParser, *, repo_required: bool = False) -> None:
        p.add_argument("--repo", default=os.getcwd(), required=repo_required, help="Repository root (default: cwd)")
        p.add_argument("--data-root", default=None, help="Override ~/.local/share/evoh (tests)")

    p = dsub.add_parser("install", help="Add the pinned local plugin to .opencode/opencode.json and write .evoh/config.toml")
    common(p)
    p.add_argument("--plugin-dir", default=str(PLUGIN_DIR))
    p.add_argument("--evoh-command", default=None)
    p.add_argument("--print-config", action="store_true",
                   help="Print the plugin entry, permissions and policies for a hand-edited .jsonc config; change nothing")
    p.set_defaults(func=_cmd_install)

    p = dsub.add_parser("uninstall", help="Remove the plugin entry and EvoH deny rules, and only the EvoH-created files that are "
                                          "unchanged (edited files and data are kept and reported; see reset)")
    common(p)
    p.add_argument("--plugin-dir", default=str(PLUGIN_DIR))
    p.set_defaults(func=_cmd_uninstall)

    p = dsub.add_parser("caps", help="User-level spend caps outside the repository (.evoh/config.toml can only lower them)")
    caps_sub = p.add_subparsers(dest="caps_action", required=True)
    c = caps_sub.add_parser("show", help="Repository, user-level and effective caps")
    common(c)
    c.set_defaults(func=_cmd_caps)
    c = caps_sub.add_parser("set", help="Set a user-level cap (needs an interactive terminal and confirmation)")
    common(c)
    c.add_argument("name", help="distill_cap_usd_per_day | rlm_session_cap_usd | rlm_cap_usd_per_day")
    c.add_argument("usd", type=float)
    c.add_argument("--all-repositories", action="store_true", help="Set the [defaults] value instead of this checkout's")
    c.set_defaults(func=_cmd_caps)

    p = dsub.add_parser("capture", help="Repository opt-in for automatic capture: on | off")
    common(p)
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=_cmd_capture)

    p = dsub.add_parser("profile", help="Default profile for new sessions in this repository")
    common(p)
    p.add_argument("profile", help="profile name, optionally +programs (e.g. evoh-views+programs)")
    p.set_defaults(func=_cmd_profile)

    p = dsub.add_parser("status", help="Configuration, capture counts, splits and spend")
    common(p)
    p.add_argument("--session", default=None)
    p.set_defaults(func=_cmd_status)

    p = dsub.add_parser("card", help="Session card to paste into the research notebook")
    common(p)
    p.add_argument("session")
    p.set_defaults(func=_cmd_card)

    p = dsub.add_parser("reset", help="Delete shared repository memory/captures for all clones/worktrees; keep installation receipts")
    common(p)
    p.add_argument("--export", default=None, help="Write a .tar.gz copy first")
    p.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    p.set_defaults(func=_cmd_reset)

    p = dsub.add_parser("distill", help="LIVE (provider spend, capped): distill DEV captures into memory now")
    common(p)
    p.add_argument("--model", default=None,
                   help="provider/model#variant (default: [models] distill in .evoh/config.toml, else the reflector role)")
    p.add_argument("--cap-usd", type=float, default=None, help="Daily cap (default: config distill_cap_usd_per_day)")
    p.set_defaults(func=_cmd_distill)

    p = dsub.add_parser("start", help="Explicit opt-in experimental daily lane (no automatic loading or promotion)")
    common(p)
    p.add_argument("--harness", required=True, help="h0 | h2-faithful | daily-champion | research-champion | <tree_id> | <dir>")
    p.add_argument("--archive-root", default=None, help="Optional archive directory for champion/tree lookup")
    p.add_argument("--out", default=None, help="Optional path to write the reversible session plan JSON")
    p.add_argument("--confirm-experimental", action="store_true",
                   help="Required to use a research (non-active) archive entry; it is flagged EXPERIMENTAL")
    p.add_argument("--dry-run", action="store_true", help="Validate and print the plan without preparing anything")
    p.add_argument("--apply", action="store_true",
                   help="Also deliver the prepared tree into the repository for new sessions (never overwrites; undo with `daily stop`)")
    p.set_defaults(func=_cmd_daily_start)

    p = dsub.add_parser("stop", help="Remove the harness prepared by `evoh daily start` (reversible opt-in)")
    common(p)
    p.add_argument("--release-agents-md", action="store_true",
                   help="Give up EvoH ownership of AGENTS.md: keep all of its text, remove only EvoH's marker lines")
    p.set_defaults(func=_cmd_daily_stop)

    from .memory_cli import add_memory_commands  # P6: `evoh daily memory status|reconcile|rollback`
    add_memory_commands(dsub)

    p_sc = sub.add_parser("sidecar", help="Internal: JSON-lines sidecar started by the OpenCode plugin")
    p_sc.add_argument("sidecar_args", nargs=argparse.REMAINDER)
    p_sc.set_defaults(func=_cmd_sidecar)
