"""Batch model calls as costed OpenCode role sessions (exact input, no tools), outside any executor run.

Used by harness-side model work that is not part of a run: experience distillation in the P-track
studies and the P3 model workers (test-writer, reviewer). Each call starts a private OpenCode service
with the EvoH plugin in `record` mode, so the request is captured and its provider cost is reported
like every other model call. A call takes a few seconds of service start-up, which is small next to
the runs these calls follow.

Accounting: with a `ledger`, every call is reserved and settled in it under `task_id` /
`round_index` (defaults given here, overridable per call), so role work is part of the task's cost.
`max_output_tokens` is both the ledger reservation and the provider request's output limit.
`before_call` (e.g. the stream's `SpendGuard`, `(kind, label) -> None`) authorizes each call before
anything starts; it raises (`SpendCapReached`) to refuse it. A call whose cost the provider does not
report stays unknown in the ledger, where the spend guard charges it its unknown-cost allowance.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Any, Callable, Mapping

from .config import ModelRef
from .paths import tmp_root

ModelFn = Callable[[str, str], tuple[str, float]]


def role_model_fn(model: ModelRef, role: str, *, timeout_s: float = 1500.0, seed_copilot: bool = True,
                  custom_providers: Mapping[str, Any] | None = None, ledger: Any | None = None,
                  task_id: str = "adhoc", round_index: int | None = None, max_output_tokens: int = 16_000,
                  before_call: Callable[[str, str], None] | None = None, cfg: Any | None = None) -> ModelFn:
    """`(system, user) -> (text, cost_usd)` through a fresh role session per call.

    The returned function also accepts keyword overrides `task_id=` and `round_index=` for one call.
    The returned cost is `0.0` when the provider reported none; the ledger record keeps it unknown (`None`).
    `cfg` pins the scratch configuration for callers with an explicitly resolved command configuration.
    """
    from .gateway import OpenCodeGatewayService

    default_task, default_round = task_id, round_index

    def fn(system: str, user: str, *, task_id: str | None = None, round_index: int | None = None) -> tuple[str, float]:
        if before_call is not None:  # refuse before a service is even started
            before_call("model_call", f"{role}:{task_id if task_id is not None else default_task}")
        scratch = tmp_root(cfg)
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"evoh-{role}-", dir=scratch) as td:
            svc = OpenCodeGatewayService(workspace_dir=Path(td) / "ws", state_root=Path(td) / "state", model=model,
                                         plugin_mode="record", seed_copilot=seed_copilot, custom_providers=custom_providers)
            with svc as client:
                if ledger is not None:
                    client.ledger = ledger
                # Text-only: offered tools, a model can answer with a tool call and no text.
                res = client.generate_exact(role=role, model=model, system=[system], messages=[{"role": "user", "text": user}],
                                            purpose=role, timeout_s=timeout_s, max_output_tokens=max_output_tokens,
                                            options={"evohNoTools": True},
                                            task_id=task_id if task_id is not None else default_task,
                                            round_index=round_index if round_index is not None else default_round)
        return res.text, float(res.cost or 0.0)

    return fn
