"""Registry of all non-parametric and H2 adaptive-model Memory-Service backends."""
from __future__ import annotations

from typing import Any

from memory_service.base import MemoryBackend


def create_backend(name: str, **kwargs: Any) -> MemoryBackend:
    from memory_service.backends.adaptive import (
        MEM1Backend,
        MeMoLoRABackend,
        Metis4BBackend,
        NetworkIDBDGatingBackend,
        SleepReplayBackend,
    )
    from memory_service.backends.nonparametric import (
        EpisodicRAGBackend,
        NoMemoryBackend,
        OracleDevOnlyBackend,
        ShuffledExperienceBackend,
        StructuredProceduralDocsBackend,
    )

    if name == "no_memory":
        return NoMemoryBackend()
    if name == "episodic_rag":
        return EpisodicRAGBackend(**kwargs)
    if name == "structured_procedural_docs":
        return StructuredProceduralDocsBackend(**kwargs)
    if name == "shuffled_experience":
        return ShuffledExperienceBackend(**kwargs)
    if name == "oracle_dev_only":
        return OracleDevOnlyBackend(**kwargs)
    if name == "memo_lora_0.5b":
        return MeMoLoRABackend(model_id="Qwen/Qwen2.5-Coder-0.5B-Instruct", backend_name="memo_lora_0.5b", **kwargs)
    if name == "memo_lora_1.5b":
        return MeMoLoRABackend(model_id="Qwen/Qwen2.5-Coder-1.5B-Instruct", backend_name="memo_lora_1.5b", **kwargs)
    if name == "sleep_replay_0.5b":
        return SleepReplayBackend(model_id="Qwen/Qwen2.5-Coder-0.5B-Instruct", **kwargs)
    if name == "metis_4b":
        return Metis4BBackend(**kwargs)
    if name == "mem1_4b":
        return MEM1Backend(variant="4b", **kwargs)
    if name == "mem1_1.5b":
        return MEM1Backend(variant="1.5b", **kwargs)
    if name == "networkidbd_gating":
        return NetworkIDBDGatingBackend(**kwargs)
    raise ValueError(f"Unknown memory backend: {name!r}")
