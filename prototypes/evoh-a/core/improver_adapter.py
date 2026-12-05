"""Improver-session transport adapter replacing Harness2 `core/proposer.py::_opencode` (§9.1).

Every improver session (INV/DOM authoring, composition, blind selection, reflection, agentic
evidence reading) is an agentic OpenCode v2.4.4 session over files, exactly as in Harness2:

- a throwaway workspace receives a copy of the stage's `context/` tree and `MISSION.md`;
- the session is told: "Read MISSION.md first. Do what it asks. Reply with the requested output as
  your final message AND save it verbatim to output/answer.md.";
- the reply is `output/answer.md` when present, otherwise the session's assistant text;
- an empty reply is retried once (Harness2 `Proposer.attempts=2`), and transport errors raise
  `ProposerError` rather than becoming an empty string;
- authoring stages harvest `context/harness` before the workspace is destroyed;
- an audit trail (mission, response, meta, episode stream and replay rules) is kept per call.

Permissions follow OpenCode V2 last-match-wins ordering (`core.gateway` profiles): authoring may
edit only `context/harness/*` and `output/*`; selector, reflector and readers may edit only
`output/*`; shell is denied to all improver sessions.

`harvest=None, read_only_workspace=False, context_dir=None` keeps a single-turn exact-input path
(`GatewayClient.generate_exact`) for B-component calls that need no files.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Callable, Mapping, Protocol

from .config import ModelRef
from .gateway import (
    DEFAULT_OPENCODE_BIN,
    DEFAULT_PLUGIN_DIR,
    IMPROVER_AUTHOR_PERMISSIONS,
    IMPROVER_READONLY_PERMISSIONS,
    GatewayClient,
    OpenCodeGatewayService,
    run_episode,
)
from .ledger import BudgetLedger, ObservableUnits, ReservationState


# Back-compat aliases (older modules import these names).
IMPROVER_HARNESS_SCOPED_PERMISSIONS = IMPROVER_AUTHOR_PERMISSIONS
SELECTOR_READONLY_PERMISSIONS = IMPROVER_READONLY_PERMISSIONS

SESSION_PROMPT = (
    "Read MISSION.md first. Do what it asks. Reply with the requested output as "
    "your final message AND save it verbatim to output/answer.md."
)


class ProposerError(RuntimeError):
    """A session did not produce a usable reply. Never swallowed into an empty string."""

    def __init__(self, message: str, *, attempts: int = 0, cost_usd: float = 0.0):
        super().__init__(message)
        self.attempts = attempts
        self.cost_usd = cost_usd


@dataclass(frozen=True)
class ProposerReply:
    """Outcome of one improver authoring/selection/reflection session."""

    label: str
    text: str
    ok: bool
    cost_usd: float | None = None
    wall_s: float = 0.0
    attempts: int = 1
    replayed: bool = False
    error: str = ""
    harvested_dir: Path | None = None
    tool_calls: int = 0
    denied_interactions: int = 0


class ImproverProposer(Protocol):
    """Protocol matching Harness2 `Proposer.call(...)`."""

    def call(
        self,
        mission: str,
        context_dir: Path | None,
        label: str,
        *,
        role: str = "improver_author",
        harvest: str | None = None,
        timeout: int = 3600,
        task_id: str = "adhoc",
        round_index: int | None = None,
        read_only_workspace: bool = False,
    ) -> ProposerReply: ...


def _safe_label(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", label)


class GatewayProposer:
    """Runs Harness2 improver sessions on private OpenCode v2.4.4 services (§9.1)."""

    def __init__(
        self,
        *,
        service: OpenCodeGatewayService | None,
        client: GatewayClient | None,
        role_models: Mapping[str, ModelRef],
        ledger: BudgetLedger,
        audit_dir: Path,
        replayed: bool = False,
        plugin_path: Path | None = DEFAULT_PLUGIN_DIR,
        plugin_mode: str = "observe",
        opencode_bin: Path = DEFAULT_OPENCODE_BIN,
        custom_providers: Mapping[str, Any] | None = None,
        seed_copilot: bool = False,
        replay_setup_fn: Callable[[GatewayClient, str, str], None] | None = None,
        step_cap: int = 120,
        attempts: int = 2,
        before_call: Callable[[str, str], None] | None = None,
        label_prefix: str = "",
    ) -> None:
        self.service = service
        self.label_prefix = label_prefix
        self.client = client
        self.role_models = dict(role_models)
        self.ledger = ledger
        self.audit_dir = Path(audit_dir)
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self.replayed = replayed
        self.plugin_path = plugin_path
        self.plugin_mode = plugin_mode
        self.opencode_bin = opencode_bin
        self.custom_providers = custom_providers
        self.seed_copilot = seed_copilot
        self.replay_setup_fn = replay_setup_fn
        self.step_cap = step_cap
        self.attempts = max(1, attempts)
        self.before_call = before_call
        self.calls: list[ProposerReply] = []

    def call(
        self,
        mission: str,
        context_dir: Path | None,
        label: str,
        *,
        role: str = "improver_author",
        harvest: str | None = None,
        timeout: int = 3600,
        task_id: str = "adhoc",
        round_index: int | None = None,
        read_only_workspace: bool = False,
    ) -> ProposerReply:
        """Run one session; raise `ProposerError` if no usable reply after `attempts`."""
        model = self.role_models[role]
        label = f"{self.label_prefix}{label}"
        if self.before_call is not None:
            self.before_call(role, label)

        if harvest is None and not read_only_workspace and context_dir is None:
            return self._generate(mission, label, role=role, model=model, timeout=timeout, task_id=task_id)

        perms = IMPROVER_AUTHOR_PERMISSIONS if harvest is not None else IMPROVER_READONLY_PERMISSIONS
        t0 = time.monotonic()
        spent = 0.0
        saw_cost = False
        last = ""
        replayed_any = False
        for attempt in range(1, self.attempts + 1):
            if attempt > 1 and not self.replayed:
                time.sleep(10 * (attempt - 1))
            work_tmp = Path(tempfile.mkdtemp(prefix="evoh-prop-"))
            call_dir = self.audit_dir / f"{_safe_label(label)}.try{attempt}"
            if call_dir.exists():
                shutil.rmtree(call_dir)
            call_dir.mkdir(parents=True)
            try:
                if context_dir is not None and Path(context_dir).is_dir():
                    shutil.copytree(context_dir, work_tmp / "context", dirs_exist_ok=True)
                (work_tmp / "MISSION.md").write_text(mission, encoding="utf-8")
                (work_tmp / "output").mkdir(exist_ok=True)
                local_service = OpenCodeGatewayService(
                    workspace_dir=work_tmp,
                    state_root=call_dir / "gateway_state",
                    model=model,
                    plugin_path=self.plugin_path,
                    plugin_mode=self.plugin_mode,
                    suppress_titles=True,
                    opencode_bin=self.opencode_bin,
                    custom_providers=self.custom_providers,
                    extra_permissions=perms,
                    seed_copilot=self.seed_copilot,
                    step_cap=self.step_cap,
                )
                with local_service as local_client:
                    local_client.ledger = self.ledger
                    if self.replay_setup_fn is not None:
                        self.replay_setup_fn(local_client, label, role)
                    ep = run_episode(
                        service=local_service,
                        client=local_client,
                        run_id=f"{_safe_label(label)}.a{attempt}",
                        message=SESSION_PROMPT,
                        output_dir=call_dir / "episode",
                        model=model,
                        agent="build",
                        timeout_s=float(timeout),
                        ledger=self.ledger,
                        task_id=task_id,
                        replayed=self.replayed,
                        working_dir=work_tmp,
                        permissions=perms,
                        role=role,
                    )
                if ep.cost_usd is not None:
                    spent += float(ep.cost_usd)
                    saw_cost = True
                replayed_any = replayed_any or ep.replayed
                answer = work_tmp / "output" / "answer.md"
                text = ""
                if answer.is_file() and answer.read_text(encoding="utf-8", errors="replace").strip():
                    text = answer.read_text(encoding="utf-8", errors="replace")
                elif ep.projection is not None:
                    text = "\n\n".join(
                        str(e.payload.get("text", ""))
                        for e in ep.projection.events
                        if e.kind == "ASSISTANT" and str(e.payload.get("text", "")).strip()
                    )
                harvest_out: Path | None = None
                if harvest is not None and (work_tmp / harvest).is_dir():
                    harvest_out = self.audit_dir / f"{_safe_label(label)}.workspace"
                    if harvest_out.exists():
                        shutil.rmtree(harvest_out)
                    shutil.copytree(work_tmp / harvest, harvest_out)
                tool_calls = (
                    sum(1 for e in ep.projection.events if e.kind == "ACTION") if ep.projection else 0
                )
                if not text.strip():
                    last = f"empty reply (exit={ep.exit_code} stop={ep.stop_reason})"
                    continue
                reply = ProposerReply(
                    label=label,
                    text=text,
                    ok=True,
                    cost_usd=round(spent, 6) if saw_cost else None,
                    wall_s=round(time.monotonic() - t0, 3),
                    attempts=attempt,
                    replayed=replayed_any,
                    harvested_dir=harvest_out,
                    tool_calls=tool_calls,
                    denied_interactions=len(ep.interactions),
                )
                self._write_audit(reply, mission, role=role, model=model)
                self.calls.append(reply)
                return reply
            except Exception as exc:  # transport or service failure is evidence, never an empty reply
                last = f"{type(exc).__name__}: {exc}"
            finally:
                shutil.rmtree(work_tmp, ignore_errors=True)

        failed = ProposerReply(
            label=label,
            text="",
            ok=False,
            cost_usd=round(spent, 6) if saw_cost else None,
            wall_s=round(time.monotonic() - t0, 3),
            attempts=self.attempts,
            replayed=replayed_any,
            error=last[:400],
        )
        self._write_audit(failed, mission, role=role, model=model)
        self.calls.append(failed)
        raise ProposerError(f"[{label}] {model.canonical}: {last}", attempts=self.attempts, cost_usd=spent)

    def _generate(
        self, mission: str, label: str, *, role: str, model: ModelRef, timeout: int, task_id: str
    ) -> ProposerReply:
        if self.client is None:
            raise ProposerError("GatewayProposer requires an active GatewayClient for generate_exact calls")
        reply = self.client.generate_exact(
            role=role,
            model=model,
            system=[f"You are the EvoH {role} component."],
            messages=[{"role": "user", "text": mission}],
            task_id=task_id,
            purpose=label,
            replayed=self.replayed,
            timeout_s=float(timeout),
        )
        out = ProposerReply(
            label=label,
            text=reply.text,
            ok=bool(reply.text.strip()),
            cost_usd=None if reply.replayed else reply.cost,
            wall_s=reply.latency_s,
            attempts=1,
            replayed=reply.replayed,
        )
        self.calls.append(out)
        return out

    def _write_audit(self, reply: ProposerReply, mission: str, *, role: str, model: ModelRef) -> None:
        base = self.audit_dir / _safe_label(reply.label)
        (base.parent / f"{base.name}.mission.md").write_text(mission, encoding="utf-8")
        (base.parent / f"{base.name}.response.md").write_text(reply.text, encoding="utf-8")
        (base.parent / f"{base.name}.meta.json").write_text(
            json.dumps(
                {
                    "label": reply.label,
                    "role": role,
                    "model": model.canonical,
                    "ok": reply.ok,
                    "attempts": reply.attempts,
                    "wall_s": reply.wall_s,
                    "cost_usd": reply.cost_usd,
                    "replayed": reply.replayed,
                    "tool_calls": reply.tool_calls,
                    "denied_interactions": reply.denied_interactions,
                    "harvested": str(reply.harvested_dir) if reply.harvested_dir else None,
                    "error": reply.error,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


ScriptedHandler = Callable[[str, Path | None, str, str, str | None], tuple[str, dict[str, str] | None]]


class ScriptedProposer:
    """Deterministic in-process proposer for zero-provider-spend unit & planted-control tests.

    The handler returns `(reply_text, edited_files)`; `edited_files` maps harness-relative paths to
    new content, or to `None` to delete the file (mirrors an agent editing `context/harness/`).
    """

    def __init__(
        self,
        *,
        handler: ScriptedHandler,
        ledger: BudgetLedger,
        audit_dir: Path,
        cost_per_call: float = 0.0,
    ) -> None:
        self._handler = handler
        self.ledger = ledger
        self.audit_dir = Path(audit_dir)
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self.cost_per_call = cost_per_call
        self.recorded_missions: list[tuple[str, str, str]] = []
        self.recorded_contexts: dict[str, list[str]] = {}

    def call(
        self,
        mission: str,
        context_dir: Path | None,
        label: str,
        *,
        role: str = "improver_author",
        harvest: str | None = None,
        timeout: int = 3600,
        task_id: str = "adhoc",
        round_index: int | None = None,
        read_only_workspace: bool = False,
    ) -> ProposerReply:
        del read_only_workspace
        self.recorded_missions.append((label, role, mission))
        if context_dir is not None and Path(context_dir).is_dir():
            self.recorded_contexts[label] = sorted(
                p.relative_to(context_dir).as_posix() for p in Path(context_dir).rglob("*") if p.is_file()
            )
        res = self.ledger.reserve(
            ObservableUnits(requests=1, max_output_tokens=4096, wall_seconds=float(timeout)),
            role=role,
            purpose=label,
            task_id=task_id,
            round_index=round_index,
            replayed=True,
        )
        self.ledger.dispatch(res.reservation_id, model="replay/scripted", variant="deterministic")
        text, edited_files = self._handler(mission, context_dir, label, role, harvest)
        harvest_out: Path | None = None
        if harvest is not None:
            harvest_out = self.audit_dir / f"{_safe_label(label)}.workspace"
            if harvest_out.exists():
                shutil.rmtree(harvest_out)
            if context_dir is not None and (Path(context_dir) / "harness").is_dir():
                shutil.copytree(Path(context_dir) / "harness", harvest_out)
            else:
                harvest_out.mkdir(parents=True, exist_ok=True)
            for rel, content in (edited_files or {}).items():
                p = harvest_out / rel
                if content is None:
                    if p.is_file():
                        p.unlink()
                    continue
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
        self.ledger.finish(
            res.reservation_id,
            outcome=ReservationState.SETTLED,
            actual=ObservableUnits(requests=1, max_output_tokens=128, wall_seconds=0.01),
            copilot_cost_usd=self.cost_per_call,
            latency_s=0.01,
            verified_replayed=True,
        )
        return ProposerReply(
            label=label,
            text=text,
            ok=bool(text.strip()),
            cost_usd=None,
            wall_s=0.01,
            attempts=1,
            replayed=True,
            harvested_dir=harvest_out,
        )
