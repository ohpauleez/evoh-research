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

from .config import ModelRef, resolve_config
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
from .profiles import Profile, load_repo_config, set_config_value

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
    return _print(install(Path(args.repo), plugin_dir=Path(args.plugin_dir), evoh_cmd=Path(args.evoh_command or _default_evoh_cmd()),
                          data_root=_data_root(args)))


def _cmd_uninstall(args: argparse.Namespace) -> int:
    return _print(uninstall(Path(args.repo), plugin_dir=Path(args.plugin_dir), data_root=_data_root(args)))


def _cmd_capture(args: argparse.Namespace) -> int:
    path = set_capture(Path(args.repo), args.state == "on")
    return _print({"config": str(path), "capture": args.state == "on"})


def _cmd_profile(args: argparse.Namespace) -> int:
    Profile(args.profile)  # validate
    path = set_config_value(Path(args.repo), "daily", "profile", args.profile)
    return _print({"config": str(path), "profile": args.profile})


def _cmd_status(args: argparse.Namespace) -> int:
    return _print(status(Path(args.repo), data_root=_data_root(args), session_id=args.session))


def _cmd_card(args: argparse.Namespace) -> int:
    print(render_card(Path(args.repo), args.session, data_root=_data_root(args)))
    return 0


def _cmd_reset(args: argparse.Namespace) -> int:
    data = RepoData(load_repo_config(Path(args.repo)).repo_root, _data_root(args))
    if not args.yes:
        answer = input(f"Delete all evoh data for {data.repo_root} at {data.root}? Type 'reset' to confirm: ")
        if answer.strip() != "reset":
            print("aborted")
            return 1
    return _print(reset(Path(args.repo), data_root=_data_root(args), export=Path(args.export) if args.export else None))


def _cmd_distill(args: argparse.Namespace) -> int:
    """Distill pending DEV captures through a private OpenCode service (LIVE provider spend, capped)."""
    from .gateway import OpenCodeGatewayService

    cfg = load_repo_config(Path(args.repo))
    data = RepoData(cfg.repo_root, _data_root(args))
    model = ModelRef.parse(args.model or resolve_config().roles["reflector"].canonical)
    cap = float(args.cap_usd if args.cap_usd is not None else cfg.distill_cap_usd_per_day)
    with tempfile.TemporaryDirectory(prefix="evoh-distill-") as td:
        svc = OpenCodeGatewayService(workspace_dir=Path(td) / "ws", state_root=Path(td) / "state", model=model,
                                     plugin_mode="record", seed_copilot=True)
        with svc as client:
            def model_fn(system: str, user: str) -> tuple[str, float]:
                res = client.generate_exact(role="distill", model=model, system=[system],
                                            messages=[{"role": "user", "text": user}], purpose="daily_distill",
                                            timeout_s=600, options={"evohNoTools": True})
                return res.text, float(res.cost or 0.0)

            report = distill_pending(data, model_fn, cap_usd_per_day=cap, now=time.time())
    return _print(report)


def _cmd_sidecar(args: argparse.Namespace) -> int:
    from .sidecar import main_sidecar

    return main_sidecar(args.sidecar_args)


DAILY_HARNESS_REL = Path(".evoh") / "daily_harness"
DAILY_HARNESS_SCHEMA = "evoh.daily_harness/v1"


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
        out.update(tree=tree, lane_status="explicit_directory", experimental=True,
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


def _exclude_evoh_dir(repo: Path) -> None:
    exclude = repo / ".git" / "info" / "exclude"
    if exclude.parent.is_dir():
        current = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if ".evoh/" not in current.split():
            exclude.write_text(current + ("" if current.endswith("\n") or not current else "\n") + ".evoh/\n", encoding="utf-8")


def prepare_daily_harness(repo: Path, resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Write the validated tree and the session settings under `<repo>/.evoh/daily_harness/`.

    Opt-in (only `evoh daily start` writes it) and reversible (`evoh daily stop` removes it). The
    tree is NOT loaded into any running session and nothing is promoted; the settings file tells the
    sidecar / OpenCode launcher which prepared tree a NEW session may use.
    """
    from . import harness_tree as HT

    repo = Path(repo).resolve()
    base = _prepared_dir(repo)
    if base.exists():
        shutil.rmtree(base)
    tree = dict(resolved.get("tree") or {})
    tree_dir = base / "tree"
    if tree:
        HT.write_tree(HT.EVOH_B_SURFACE, tree, tree_dir, stubs=False)
    _exclude_evoh_dir(repo)
    settings = {
        "schema": DAILY_HARNESS_SCHEMA,
        "harness_ref": resolved["harness_ref"],
        "tree_id": resolved.get("tree_id"),
        "tree_fingerprint": HT.tree_fingerprint(tree) if tree else None,
        "tree_dir": str(tree_dir) if tree else None,
        "components": sorted(tree),
        "lane_status": resolved["lane_status"],
        "experimental": bool(resolved.get("experimental")),
        "warning": resolved.get("warning", ""),
        "auto_loaded": False,
        "auto_promoted": False,
        "applies_to": "new sessions started after this command; running sessions are unchanged",
        "prepared_at": time.time(),
    }
    base.mkdir(parents=True, exist_ok=True)
    (base / "settings.json").write_text(json.dumps(settings, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"prepared_dir": str(base), "settings_path": str(base / "settings.json"), **settings}


def apply_daily_harness(repo: Path, tree: Mapping[str, str]) -> dict[str, Any]:
    """Deliver a prepared tree into the repository for NEW sessions (explicit `--apply`; rev2 §18.5).

    Uses the executor delivery (`AGENTS.md` block between markers, `.opencode/skills|agents/`,
    `scripts/`, `.evoh/programs|policies/`) but never overwrites a file the user already has: any
    clash refuses the whole apply. Each written file is recorded with its content hash so
    `evoh daily stop` removes exactly those files (and only if unchanged).
    """
    from . import harness_tree as HT
    from .substrate_v2 import AGENTS_BEGIN_MARKER, Install, apply_install_to_workspace

    repo = Path(repo).resolve()
    with tempfile.TemporaryDirectory(prefix="evoh-daily-apply-") as td:
        probe = Path(td) / "ws"
        written = apply_install_to_workspace(Install(staging_dir=Path(td), fingerprint=HT.tree_fingerprint(dict(tree)), tree=dict(tree)), probe)
        files = sorted(str(f.relative_to(probe)) for f in probe.rglob("*") if f.is_file())
        clashes = [rel for rel in files if rel != "AGENTS.md" and (repo / rel).exists()]
        if clashes:
            raise SystemExit(f"refusing to apply: these files already exist in the repository: {clashes[:10]}")
        agents = repo / "AGENTS.md"
        if agents.is_file() and AGENTS_BEGIN_MARKER in agents.read_text(encoding="utf-8"):
            raise SystemExit("refusing to apply: AGENTS.md already carries an EvoH block (run `evoh daily stop` first)")
    written = apply_install_to_workspace(Install(staging_dir=repo, fingerprint=HT.tree_fingerprint(dict(tree)), tree=dict(tree)), repo)
    hashes = {}
    for key, rels in written.items():
        if key == "agents_md":
            continue
        for rel in rels:
            f = repo / rel
            if f.is_file():
                hashes[rel] = hashlib.sha256(f.read_bytes()).hexdigest()
    return {"written": {k: list(v) for k, v in written.items()}, "sha256": hashes}


def strip_daily_harness(repo: Path, applied: Mapping[str, Any]) -> dict[str, Any]:
    """Reverse `apply_daily_harness`: the AGENTS.md block, then each recorded file if unchanged."""
    from .substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

    repo = Path(repo).resolve()
    removed: list[str] = []
    kept: list[str] = []
    agents = repo / "AGENTS.md"
    if agents.is_file():
        text = agents.read_text(encoding="utf-8")
        if AGENTS_BEGIN_MARKER in text and AGENTS_END_MARKER in text:
            pre = text.split(AGENTS_BEGIN_MARKER, 1)[0].rstrip()
            post = text.split(AGENTS_END_MARKER, 1)[1].lstrip()
            cleaned = (pre + ("\n\n" + post if post else "")).strip()
            if cleaned:
                agents.write_text(cleaned + "\n", encoding="utf-8")
            else:
                agents.unlink()
            removed.append("AGENTS.md (EvoH block)")
    for rel, digest in sorted((applied.get("sha256") or {}).items()):
        f = repo / rel
        if not f.is_file():
            continue
        if hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            kept.append(rel)  # edited since apply: never delete user work
            continue
        f.unlink()
        removed.append(rel)
        parent = f.parent
        while parent != repo and parent.is_dir() and not any(parent.iterdir()) and parent.name not in (".evoh", ".opencode"):
            parent.rmdir()
            parent = parent.parent
    return {"removed": removed, "kept_modified": kept}


def _cmd_daily_start(args: argparse.Namespace) -> int:
    """Tier C opt-in daily experimental lane: explicit `--harness`, validated, prepared; no auto-loading or promotion."""
    resolved = _resolve_daily_harness(args)
    repo = Path(args.repo).resolve()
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
    applied = None
    if getattr(args, "apply", False) and prepared is not None and tree:
        if resolved.get("experimental") and not getattr(args, "confirm_experimental", False):
            raise SystemExit("`--apply` of an EXPERIMENTAL harness also needs --confirm-experimental")
        applied = apply_daily_harness(repo, tree)
        sp = Path(prepared["settings_path"])
        settings = json.loads(sp.read_text(encoding="utf-8"))
        settings["applied"] = applied
        settings["applies_to"] = "new OpenCode sessions in this repository until `evoh daily stop`"
        sp.write_text(json.dumps(settings, indent=2, sort_keys=True) + "\n", encoding="utf-8")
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
    base = _prepared_dir(Path(args.repo))
    if not base.exists():
        return _print({"stopped": False, "reason": "no prepared daily harness", "prepared_dir": str(base)})
    settings = {}
    sp = base / "settings.json"
    if sp.is_file():
        try:
            settings = json.loads(sp.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            settings = {}
    stripped = strip_daily_harness(Path(args.repo), settings["applied"]) if settings.get("applied") else None
    shutil.rmtree(base)
    return _print({"stopped": True, "removed": str(base), "harness_ref": settings.get("harness_ref"), "tree_id": settings.get("tree_id"),
                   "stripped": stripped})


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
    p.set_defaults(func=_cmd_install)

    p = dsub.add_parser("uninstall", help="Remove the plugin entry and .evoh/ (data is kept; see reset)")
    common(p)
    p.add_argument("--plugin-dir", default=str(PLUGIN_DIR))
    p.set_defaults(func=_cmd_uninstall)

    p = dsub.add_parser("capture", help="Repository opt-in for automatic capture: on | off")
    common(p)
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=_cmd_capture)

    p = dsub.add_parser("profile", help="Default profile for new sessions in this repository")
    common(p)
    p.add_argument("profile", choices=[x.value for x in Profile])
    p.set_defaults(func=_cmd_profile)

    p = dsub.add_parser("status", help="Configuration, capture counts, splits and spend")
    common(p)
    p.add_argument("--session", default=None)
    p.set_defaults(func=_cmd_status)

    p = dsub.add_parser("card", help="Session card to paste into the research notebook")
    common(p)
    p.add_argument("session")
    p.set_defaults(func=_cmd_card)

    p = dsub.add_parser("reset", help="Delete this repository's captures, store, splits, ledgers and cards")
    common(p)
    p.add_argument("--export", default=None, help="Write a .tar.gz copy first")
    p.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    p.set_defaults(func=_cmd_reset)

    p = dsub.add_parser("distill", help="LIVE (provider spend, capped): distill DEV captures into memory now")
    common(p)
    p.add_argument("--model", default=None, help="provider/model#variant (default: reflector role, Sol)")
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
    p.set_defaults(func=_cmd_daily_stop)

    p_sc = sub.add_parser("sidecar", help="Internal: JSON-lines sidecar started by the OpenCode plugin")
    p_sc.add_argument("sidecar_args", nargs=argparse.REMAINDER)
    p_sc.set_defaults(func=_cmd_sidecar)
