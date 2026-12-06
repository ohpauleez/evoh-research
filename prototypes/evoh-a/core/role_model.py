"""Batch model calls as costed OpenCode role sessions (exact input, no tools), outside any executor run.

Used by harness-side model work that is not part of a run: experience distillation in the P-track
studies and the P3 model workers (test-writer, reviewer). Each call starts a private OpenCode service
with the EvoH plugin in `record` mode, so the request is captured and its provider cost is reported
like every other model call. A call takes a few seconds of service start-up, which is small next to
the runs these calls follow.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Any, Callable, Mapping

from .config import ModelRef

ModelFn = Callable[[str, str], tuple[str, float]]


def role_model_fn(model: ModelRef, role: str, *, timeout_s: float = 1500.0, seed_copilot: bool = True,
                  custom_providers: Mapping[str, Any] | None = None, ledger: Any | None = None) -> ModelFn:
    """`(system, user) -> (text, cost_usd)` through a fresh role session per call."""
    from .gateway import OpenCodeGatewayService

    def fn(system: str, user: str) -> tuple[str, float]:
        with tempfile.TemporaryDirectory(prefix=f"evoh-{role}-", dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None) as td:
            svc = OpenCodeGatewayService(workspace_dir=Path(td) / "ws", state_root=Path(td) / "state", model=model,
                                         plugin_mode="record", seed_copilot=seed_copilot, custom_providers=custom_providers)
            with svc as client:
                if ledger is not None:
                    client.ledger = ledger
                # Text-only: offered tools, a model can answer with a tool call and no text.
                res = client.generate_exact(role=role, model=model, system=[system], messages=[{"role": "user", "text": user}],
                                            purpose=role, timeout_s=timeout_s, max_output_tokens=16_000,
                                            options={"evohNoTools": True})
        return res.text, float(res.cost or 0.0)

    return fn
