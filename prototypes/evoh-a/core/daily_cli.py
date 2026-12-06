"""`evoh daily …` and `evoh sidecar` commands (full-p-plan §7)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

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

    p_sc = sub.add_parser("sidecar", help="Internal: JSON-lines sidecar started by the OpenCode plugin")
    p_sc.add_argument("sidecar_args", nargs=argparse.REMAINDER)
    p_sc.set_defaults(func=_cmd_sidecar)
