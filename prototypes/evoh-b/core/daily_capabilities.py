"""Read-only interactive capability and C10 advisory views (A5).

No check is run and no continuation is requested. The caller owns reload ordering: reload the
repository config and delivered C9/C12/program inventory under its existing session locks, then
compute this snapshot and persist it with the session/capture. Controlled runs stay pinned.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Mapping, TYPE_CHECKING

from .profiles import RepoConfig, SessionSettings, load_repo_config

if TYPE_CHECKING:
    from .executor_state import ExecutorSession


def _applied_record(root: Path) -> dict[str, Any]:
    try:
        value = json.loads((root / ".evoh/daily_harness/settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) and value.get("applied") else {}


def harness_provenance(root: Path) -> dict[str, Any]:
    """Identity of the applied, not merely prepared harness; absent identity is explicit."""
    record = _applied_record(Path(root))
    fingerprint = record.get("tree_fingerprint")
    stream_id = f"tree:{str(fingerprint)[:16]}" if fingerprint else None
    return {"tree_id": record.get("tree_id") or stream_id, "stream_tree_id": record.get("stream_tree_id") or stream_id,
            "fingerprint": fingerprint, "harness_ref": record.get("harness_ref"), "applied": bool(record)}


def _present_components(root: Path, components: set[str]) -> set[str]:
    """An apply record is provenance, not proof that its delivered files still exist."""
    from .substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

    present = set()
    for rel in sorted(components)[:2048]:
        parts = Path(rel).parts
        if not parts or Path(rel).is_absolute() or ".." in parts:
            continue
        if rel.startswith("skills/"):
            path = root / ".opencode" / rel
        elif rel.startswith("sub_agents/") and rel.endswith("/AGENT.md") and len(parts) == 3:
            path = root / ".opencode/agents" / f"{parts[1]}.md"
        elif rel.startswith(("policies/", "programs/")):
            path = root / ".evoh" / rel
        elif rel.startswith("scripts/"):
            path = root / rel
        else:
            path = root / "AGENTS.md"
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if AGENTS_BEGIN_MARKER not in text or AGENTS_END_MARKER not in text:
                continue
        if path.is_file():
            present.add(rel)
    return present


def _policy_doc(root: Path, rel: str, tree: Mapping[str, str] | None) -> Any:
    try:
        text = tree[rel] if tree is not None else (root / ".evoh" / rel).read_text(encoding="utf-8")
        return json.loads(text) if len(text) <= 128_000 else None
    except (OSError, ValueError, KeyError, UnicodeError):
        return None


def capability_matrix(root: Path, *, config: RepoConfig | None = None, settings: SessionSettings | None = None,
                      tree: Mapping[str, str] | None = None, applied: bool | None = None,
                      exec_store: str | Path | None = None) -> dict[str, Any]:
    """JSON snapshot for daily-start plans, status and persistence.

    `tree` + `applied=True` projects an apply plan without writing it; runtime callers omit both.
    `settings` must be the effective session settings. `exec_store` means an actually opened
    read-only bank, not just a configured path. All statuses describe interactive use only.
    """
    root = Path(root)
    cfg = config or load_repo_config(root)
    features = (settings or SessionSettings(cfg.profile, cfg.capture, cfg.arm, programs=cfg.programs)).features
    programs = settings.features.programs if settings else cfg.programs
    record = _applied_record(root)
    live = bool(record) if applied is None else applied
    components = set(tree) if tree is not None else set(record.get("components") or ())
    if tree is None:
        components = _present_components(root, components)
    rows: list[dict[str, Any]] = []

    def row(component: str, enabled: bool, *, status: str = "active", fields: tuple[str, ...] = (),
            reason: str = "not delivered or not applied") -> None:
        rows.append({"component": component, "status": status if enabled else "inactive",
                     "active_fields": list(fields) if enabled else [], "reason": reason})

    native_block = live and any(p in components for p in ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md", "tool_descriptions/tool_guidance.md"))
    row("AGENTS.md", native_block, reason="OpenCode reads the delivered block natively" if native_block else "no applied instruction block")
    for component, prefix, suffix in (("skills", "skills/", "/SKILL.md"), ("subagents", "sub_agents/", "/AGENT.md")):
        present = live and any(p.startswith(prefix) and p.endswith(suffix) for p in components)
        row(component, present, reason="available natively on demand; not automatically executed" if present else "no applied files for this component")
    # Every delivered script counts: top-level `scripts/*.py` and skill scripts of any type.
    for component in ("scripts",):
        present = live and any(p.startswith("scripts/") or re.match(r"skills/[^/]+/scripts/[^/]+$", p) for p in components)
        row(component, present, reason="available natively on demand; not automatically executed" if present else "no applied files for this component")
    visible = features.memory or features.views
    from .visibility_control import validate_c9_config
    from .c10_checks import validate_c10_policy
    from .call_budget import validate_c12_policy

    c9_doc = _policy_doc(root, "policies/c9_coordination.json", tree)
    c9_fields = tuple(k for k in ("recall_top_k", "positional_first_turn_anchor") if isinstance(c9_doc, Mapping) and k in c9_doc)
    c9_valid = c9_doc is not None and not validate_c9_config(c9_doc)
    if c9_fields:
        # A delivered C9 policy also pins the kernel's fixed state placement (after the history).
        c9_fields += ("state_placement",)
    row("C9", live and c9_valid and bool(c9_fields) and visible, status="partial", fields=c9_fields,
        reason="only listed interactive fields apply; stream action/learner policies do not" if c9_fields and c9_valid and visible
        else "no valid delivered interactive fields, or profile renders no memory/views")
    c10_doc = _policy_doc(root, "policies/c10_work.json", tree)
    c10_present = live and c10_doc is not None and not validate_c10_policy(c10_doc)
    row("C10", c10_present and features.views, status="advisory", fields=("required_checks",),
        reason="read-only check status; no forced continuation" if c10_present and features.views else
        "profile renders no state view" if not features.views else "no valid delivered C10 policy")
    program_present = any(p.startswith("programs/") and p.endswith("/PROGRAM.md") for p in components)
    if tree is None and program_present:
        from .programs import load_delivered_programs
        inventory, _ = load_delivered_programs(root)
        program_present = bool(inventory)
    row("C11", live and program_present and programs,
        reason="opt-in delivered programs; oracle reports distinguish verified claims" if live and program_present and programs else
        "profile needs +programs" if not programs else "no valid applied programs")
    c12_doc = _policy_doc(root, "policies/c12_budget.json", tree)
    c12_delivered = c12_doc is not None and not validate_c12_policy(c12_doc) and (live or tree is None)
    c12_source = "delivered C12 caps" if c12_delivered else "kernel default C12 caps"
    row("C12", features.any_model_visible(), status="partial", fields=("sidecar_blocks",),
        reason=f"{c12_source}; sidecar-rendered blocks only, not OpenCode's entire prompt" if features.any_model_visible() else
        "profile renders no sidecar blocks")
    row("experience_bank", bool(exec_store) and visible, status="active",
        reason="frozen read-only import; daily sessions never append stream exposures" if exec_store and visible else
        "profile renders no memory or views" if not visible else "no read-only executor bank connected")
    return {"schema": "evoh.daily_capabilities/v1", "profile_spec": settings.profile_spec if settings else cfg.profile_spec,
            "components": rows, "harness": harness_provenance(root), "projected": tree is not None}


def c10_advisory(root: Path, session: ExecutorSession) -> dict[str, Any]:
    """Required-check rows from current Belief, without running commands or changing lifecycle state."""
    from .c10_checks import load_c10_policy

    policy, errors = load_c10_policy(Path(root))
    if policy is None:
        return {"mode": "advisory", "checks": [], "errors": errors}
    state = session.current_state()
    rows = []
    for check in policy.required_checks:
        kind = {"module_tests": "tests", "targeted_test": "tests", "openjml_esc": "openjml"}.get(check.kind, check.kind)
        if check.kind == "command":
            status, entry = "inconclusive", None  # never execute task checks from an interactive view
        else:
            signal, entry = session.trusted_status(kind, min_scope="module" if check.kind == "module_tests" else "targeted",
                                                   target=check.target or None, state=state)
            status = signal.value
        rows.append({"kind": check.kind, "target": check.target, "status": status,
                     "entry": entry.entry_id if entry else None, "scope": entry.observation.scope if entry else None,
                     "command": entry.observation.command if entry else None})
    return {"mode": "advisory", "checks": rows, "errors": errors}


def render_c10_advisory(root: Path, session: ExecutorSession) -> str:
    """Bounded state-view suffix; an empty string means no delivered policy."""
    advisory = c10_advisory(root, session)
    if not advisory["checks"] and not advisory["errors"]:
        return ""
    lines = ["## C10 required checks (advisory; no forced continuation)"]
    for check in advisory["checks"]:
        target = f" ({check['target']})" if check["target"] else ""
        lines.append(f"- {check['kind']}{target}: {check['status']}" + (f" [{check['entry']}]" if check["entry"] else ""))
    lines.extend(f"- policy unavailable: {e}" for e in advisory["errors"][:4])
    return "\n".join(lines)
