"""Standalone transformers==5.27.1 compatibility port for IAAR-Shanghai/Metis-4B.

Attribution & License Notice:
- Architecture and memory-block adaptation derived from IAAR-Shanghai/Metis-4B
  (MemTensor/Metis), whose modeling code is licensed under PolyForm Noncommercial 1.0.0
  and whose model weights are licensed under Apache-2.0.
- Original upstream code pinned transformers==5.4.0. This module ports all six verified
  transformers==5.27.1 Qwen3_5 API changes cleanly without modifying HF cache files or
  relying on a transformers==5.4.0 overlay at runtime:
    1. Qwen3_5ModelOutputWithPast -> BaseModelOutputWithPast (cache= field)
    2. Qwen3_5DecoderLayer.layer_type -> block_type (eliminates 240 phantom linear-layer blocks)
    3. Qwen3_5TextModel._update_linear_attn_mask -> create_recurrent_attention_mask
    4. create_causal_mask(..., cache=cache) signature (dropping cache_position)
    5. Qwen3_5DynamicCache -> DynamicCache(config=text_config), cache= kwarg on linear_attn
    6. Exact 507-key safetensor prefix remapping with strict 0 missing / 0 unexpected check
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from typing import Any, Callable

import torch
import torch.nn as nn
import torch.nn.functional as F
from huggingface_hub import hf_hub_download
from safetensors.torch import load_file as safetensors_load_file
from transformers import (
    AutoConfig,
    AutoTokenizer,
    Cache,
    DynamicCache,
    GenerationMixin,
    GradientCheckpointingLayer,
    PretrainedConfig,
    PreTrainedModel,
)
from transformers.masking_utils import create_causal_mask, create_recurrent_attention_mask
from transformers.modeling_outputs import BaseModelOutputWithPast, CausalLMOutputWithPast
from transformers.modeling_utils import ALL_ATTENTION_FUNCTIONS
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5TextModel,
    Qwen3_5TextRotaryEmbedding,
    apply_rotary_pos_emb,
    eager_attention_forward,
)
from transformers.utils import TransformersKwargs
from transformers.utils.generic import merge_with_config_defaults
from transformers.utils.output_capturing import capture_outputs
from typing_extensions import Unpack


def _load_module_from_file(module_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {file_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _resolve_metis_snapshot(repo_id: str, local_files_only: bool = True) -> Path:
    cfg_path = Path(
        hf_hub_download(
            repo_id=repo_id,
            filename="config.json",
            local_files_only=local_files_only,
        )
    )
    return cfg_path.parent


def _resolve_metis_module_file(snap_dir: Path, filename: str) -> Path:
    direct = snap_dir / filename
    if direct.exists():
        return direct
    commit = snap_dir.name
    hf_home = Path(os.environ.get("HF_HOME", str(snap_dir.parents[3])))
    mod_candidates = list(hf_home.glob(f"modules/transformers_modules/**/*/{commit}/{filename}"))
    if mod_candidates:
        return mod_candidates[0]
    raise FileNotFoundError(f"Could not find Metis module {filename} under {snap_dir} or {hf_home}")


class MetisConfig527(PretrainedConfig):
    """transformers==5.27.1-compatible MetisConfig exposing text_config & layer_types."""

    model_type = "metis"

    def __init__(
        self,
        backbone_meta: dict | None = None,
        backbone_configs: Any = None,
        memory_configs: dict | None = None,
        **kwargs,
    ):
        self.backbone_meta = backbone_meta or {
            "backbone_type": "Qwen3_5",
            "backbone_path": "",
        }
        if backbone_configs is not None:
            if isinstance(backbone_configs, dict) and "model_type" in backbone_configs:
                cfg = dict(backbone_configs)
                model_type = cfg.pop("model_type")
                backbone_configs = AutoConfig.for_model(model_type, **cfg)
            self.backbone_configs = backbone_configs
        else:
            backbone_path = self.backbone_meta.get("backbone_path", "")
            self.backbone_configs = (
                AutoConfig.from_pretrained(backbone_path) if backbone_path else None
            )
        super().__init__(**kwargs)

        self.memory_configs = memory_configs or {
            "metis_block_type": "NormedReweightLearnedQueryMetisBlock",
            "metis_hyper_memory_type": "StraightThroughAlphaTopPGatedDeltaRuleMetisHyperMemory",
            "metis_local_memory_type": "NormalizedDeltaNetMetisLocalMemory",
            "metis_reweight_gamma": 0.9,
            "commit_hidden_offset": 0,
        }

        if self.backbone_configs is not None:
            text_cfg = getattr(self.backbone_configs, "text_config", self.backbone_configs)
            self.num_hidden_layers = text_cfg.num_hidden_layers
            self.num_attention_heads = text_cfg.num_attention_heads
            self.hidden_size = text_cfg.hidden_size
            self.bos_token_id = text_cfg.bos_token_id
            self.eos_token_id = text_cfg.eos_token_id
            self.pad_token_id = text_cfg.pad_token_id
            if hasattr(text_cfg, "layer_types"):
                self.layer_types = list(text_cfg.layer_types)

    def get_text_config(self, decoder: bool = False, encoder: bool = False):
        bb = getattr(self, "backbone_configs", None)
        if bb is not None:
            return getattr(bb, "text_config", bb)
        return self


class Qwen3_5DecoderLayerForMetis527(nn.Module):
    """Metis decoder-layer wrapper ported to transformers==5.27.1 Qwen3_5DecoderLayer."""

    def __init__(self, config: MetisConfig527, raw_decoder: nn.Module):
        super().__init__()
        self.config = config
        self._raw_decoder_ref = [raw_decoder]

    @property
    def raw_decoder(self) -> nn.Module:
        return self._raw_decoder_ref[0]

    @property
    def block_type(self) -> str:
        return getattr(
            self.raw_decoder,
            "block_type",
            getattr(self.raw_decoder, "layer_type", "full_attention"),
        )

    def before_mixin(
        self,
        hidden_states: torch.Tensor,
        position_embeddings: tuple[torch.Tensor, torch.Tensor],
        attention_mask: torch.Tensor | None = None,
        position_ids: torch.LongTensor | None = None,
        cache: Cache | None = None,
        past_key_values: Cache | None = None,
        **kwargs: Unpack[TransformersKwargs],
    ):
        if self.block_type == "linear_attention":
            return None, None, None, None

        active_cache = cache if cache is not None else past_key_values
        self_attn = self.raw_decoder.self_attn

        residual = hidden_states
        hidden_states = self.raw_decoder.input_layernorm(hidden_states)

        input_shape = hidden_states.shape[:-1]
        hidden_shape = (*input_shape, -1, self_attn.head_dim)

        query_states, gate = torch.chunk(
            self_attn.q_proj(hidden_states).view(*input_shape, -1, self_attn.head_dim * 2),
            2,
            dim=-1,
        )
        gate = gate.reshape(*input_shape, -1)

        query_states = self_attn.q_norm(query_states.view(hidden_shape)).transpose(1, 2)
        key_states = self_attn.k_norm(self_attn.k_proj(hidden_states).view(hidden_shape)).transpose(1, 2)
        value_states = self_attn.v_proj(hidden_states).view(hidden_shape).transpose(1, 2)

        memory_for_query = query_states.clone()

        cos, sin = position_embeddings
        query_states, key_states = apply_rotary_pos_emb(query_states, key_states, cos, sin)

        if active_cache is not None:
            key_states, value_states = active_cache.update(
                key_states, value_states, self_attn.layer_idx, kwargs=kwargs
            )

        attn_impl = getattr(self_attn.config, "_attn_implementation", None) or "sdpa"
        attention_interface: Callable = ALL_ATTENTION_FUNCTIONS.get_interface(
            attn_impl, eager_attention_forward
        )

        attn_output, _attn_weights = attention_interface(
            self_attn,
            query_states,
            key_states,
            value_states,
            attention_mask,
            dropout=0.0 if not self.training else self_attn.attention_dropout,
            scaling=self_attn.scaling,
            **kwargs,
        )

        attn_output = attn_output.reshape(*input_shape, -1).contiguous()
        attn_output = attn_output * torch.sigmoid(gate)
        attn_output = self_attn.o_proj(attn_output)
        return memory_for_query, attn_output, {"residual": residual}, self_attn.o_proj

    def after_mixin(
        self,
        memory_carrier: torch.Tensor | None,
        cache_dict: dict[str, torch.Tensor] | None,
        hidden_states: torch.Tensor,
        position_embeddings: tuple[torch.Tensor, torch.Tensor],
        attention_mask: torch.Tensor | None = None,
        position_ids: torch.LongTensor | None = None,
        cache: Cache | None = None,
        past_key_values: Cache | None = None,
        **kwargs: Unpack[TransformersKwargs],
    ) -> torch.Tensor:
        active_cache = cache if cache is not None else past_key_values

        if self.block_type == "linear_attention":
            residual = hidden_states
            hidden_states = self.raw_decoder.input_layernorm(hidden_states)
            hidden_states = self.raw_decoder.linear_attn(
                hidden_states=hidden_states,
                cache=active_cache,
                attention_mask=attention_mask,
                **kwargs,
            )
        else:
            assert cache_dict is not None and memory_carrier is not None
            residual = cache_dict["residual"]
            hidden_states = memory_carrier

        hidden_states = residual + hidden_states
        residual = hidden_states
        hidden_states = self.raw_decoder.post_attention_layernorm(hidden_states)
        hidden_states = self.raw_decoder.mlp(hidden_states)
        return residual + hidden_states


class NonMemoryMetisBlock527(GradientCheckpointingLayer):
    """Pass-through block for linear-attention layers (no Metis local/hyper memory)."""

    def __init__(self, config: MetisConfig527, layer_idx: int, raw_decoder: nn.Module):
        super().__init__()
        self.config = config
        self.layer_idx = layer_idx
        self.local_memory = None
        self.hyper_memory = None
        self._backbone_decoder_ref = [Qwen3_5DecoderLayerForMetis527(config, raw_decoder)]

    @property
    def backbone_decoder(self) -> Qwen3_5DecoderLayerForMetis527:
        return self._backbone_decoder_ref[0]

    def forward(self, hidden_states: torch.Tensor, **kwargs) -> torch.Tensor:
        _, memory_carrier_before_mixin, cache_dict, _ = self.backbone_decoder.before_mixin(
            hidden_states, **kwargs
        )
        return self.backbone_decoder.after_mixin(
            memory_carrier_before_mixin, cache_dict, hidden_states, **kwargs
        )


class NormedReweightLearnedQueryMetisBlock527(GradientCheckpointingLayer):
    """Full-attention Metis block matching Metis-4B's NormedReweightLearnedQueryMetisBlock."""

    def __init__(
        self,
        config: MetisConfig527,
        layer_idx: int,
        raw_decoder: nn.Module,
        local_memory: nn.Module,
        hyper_memory: nn.Module,
    ):
        super().__init__()
        self.config = config
        self.layer_idx = layer_idx
        self.local_memory = local_memory
        self.hyper_memory = hyper_memory
        self._backbone_decoder_ref = [Qwen3_5DecoderLayerForMetis527(config, raw_decoder)]
        self.hyper_memory.register_raw_decoder(self._backbone_decoder_ref)

        text_cfg = config.get_text_config()
        hidden_dim = text_cfg.hidden_size
        self.query_num_heads = text_cfg.num_attention_heads
        self.query_head_dim = getattr(text_cfg, "head_dim", hidden_dim // self.query_num_heads)
        mem_dim = self.query_num_heads * self.query_head_dim

        ln = raw_decoder.input_layernorm
        norm_cls = type(ln)
        eps = getattr(ln, "variance_epsilon", getattr(ln, "eps", 1e-6))
        self.mem_norm = norm_cls(mem_dim, eps=eps)
        init_val = float(config.memory_configs.get("mem_norm_init", 1.0))
        if hasattr(self.mem_norm, "weight") and init_val != 1.0:
            with torch.no_grad():
                self.mem_norm.weight.fill_(init_val)

        self.gamma = float(config.memory_configs.get("metis_reweight_gamma", 0.5))

        self_attn = getattr(raw_decoder, "self_attn", None)
        q_proj = getattr(self_attn, "q_proj", None) if self_attn is not None else None
        has_q_bias = q_proj is not None and getattr(q_proj, "bias", None) is not None
        self.query_proj = nn.Linear(hidden_dim, mem_dim, bias=has_q_bias)
        q_ln = getattr(self_attn, "q_norm", None) or raw_decoder.input_layernorm
        q_eps = getattr(q_ln, "variance_epsilon", getattr(q_ln, "eps", 1e-6))
        self.query_norm = type(q_ln)(self.query_head_dim, eps=q_eps)

    @property
    def backbone_decoder(self) -> Qwen3_5DecoderLayerForMetis527:
        return self._backbone_decoder_ref[0]

    def _make_learned_query(self, hidden_states: torch.Tensor) -> torch.Tensor:
        input_shape = hidden_states.shape[:-1]
        query_for_memory = self.query_proj(hidden_states).view(
            *input_shape, self.query_num_heads, self.query_head_dim
        )
        return self.query_norm(query_for_memory).transpose(1, 2).contiguous()

    def _safe_read_memory(self, query_for_memory: torch.Tensor) -> torch.Tensor:
        """Read local memory safely without silently wiping committed state on batch-size change."""
        lm = self.local_memory
        bsz = query_for_memory.shape[0]
        cur_state = getattr(lm, "_state", None)
        cur_key = getattr(lm, "_key_state", None)
        eval_frozen = bool(getattr(self, "_eval_frozen_flag", False))

        if cur_state is None:
            # Never allocate mutable state during read-only / eval_frozen reads; return zero readout.
            if eval_frozen:
                q_flat_shape = (bsz, query_for_memory.shape[2], lm.q_dim)
                return torch.zeros(
                    q_flat_shape,
                    device=query_for_memory.device,
                    dtype=query_for_memory.dtype,
                )
            return lm.read(query_for_memory)

        if cur_state.shape[0] == bsz:
            return lm.read(query_for_memory)

        if cur_state.shape[0] == 1:
            # Read-only broadcast of singleton committed state across batch/beams without mutating _state.
            q_normed = F.normalize(query_for_memory, dim=-1)
            q_flat = q_normed.transpose(1, 2).reshape(bsz, query_for_memory.shape[2], -1)
            state_b = cur_state.expand(bsz, -1, -1)
            key_b = cur_key.expand(bsz, -1, -1) if cur_key is not None else None
            if lm.num_kv_groups > 1:
                q_2d = q_flat.view(bsz, query_for_memory.shape[2] * lm.num_kv_groups, lm.kv_dim)
                out_2d = torch.matmul(q_2d, state_b)
                if key_b is not None:
                    out_2d = out_2d / (torch.matmul(q_2d, key_b) + 1.0)
                return out_2d.view(bsz, query_for_memory.shape[2], lm.q_dim).contiguous()
            out = torch.matmul(q_flat, state_b)
            if key_b is not None:
                out = out / (torch.matmul(q_flat, key_b) + 1.0)
            return out.contiguous()

        raise RuntimeError(
            f"Metis batch-size mismatch during memory read: committed state has batch={cur_state.shape[0]} "
            f"but query has batch={bsz}. Refusing to silently overwrite committed memory state."
        )

    def forward(self, hidden_states: torch.Tensor, **kwargs) -> torch.Tensor:
        query_for_memory, memory_carrier_before_mixin, cache_dict, o_proj_weight = (
            self.backbone_decoder.before_mixin(hidden_states, **kwargs)
        )
        if query_for_memory is None:
            return self.backbone_decoder.after_mixin(
                memory_carrier_before_mixin, cache_dict, hidden_states, **kwargs
            )
        query_for_memory = self._make_learned_query(hidden_states)
        normed_mem = self.mem_norm(self._safe_read_memory(query_for_memory))
        memory_branch = o_proj_weight(normed_mem)
        memory_carrier_after_mixin = (
            self.gamma * memory_carrier_before_mixin + (1.0 - self.gamma) * memory_branch
        )
        return self.backbone_decoder.after_mixin(
            memory_carrier_after_mixin, cache_dict, hidden_states, **kwargs
        )


class Qwen3_5CausalLMForMetis527(nn.Module):
    """Qwen3.5 text backbone wrapper ported to transformers==5.27.1."""

    def __init__(self, config: MetisConfig527):
        super().__init__()
        self.config = config
        text_cfg = config.get_text_config()
        if getattr(text_cfg, "_attn_implementation", None) is None:
            text_cfg._attn_implementation = "sdpa"
        self.model = Qwen3_5TextModel(text_cfg)
        self.vocab_size = text_cfg.vocab_size
        self.lm_head = nn.Linear(text_cfg.hidden_size, text_cfg.vocab_size, bias=False)
        self._metis_blocks_ref: list[nn.Module] = []

    def register_metis_blocks(self, metis_blocks: nn.ModuleList) -> None:
        self._metis_blocks_ref = list(metis_blocks)

    def get_decoder_layer_by_id(self, layer_id: int) -> nn.Module:
        return self.model.layers[layer_id]

    @merge_with_config_defaults
    @capture_outputs
    def forward_with_memory(
        self,
        input_ids: torch.LongTensor | None = None,
        attention_mask: torch.Tensor | None = None,
        position_ids: torch.LongTensor | None = None,
        cache: Cache | None = None,
        past_key_values: Cache | None = None,
        inputs_embeds: torch.FloatTensor | None = None,
        use_cache: bool | None = None,
        **kwargs: Unpack[TransformersKwargs],
    ) -> BaseModelOutputWithPast:
        if (input_ids is None) ^ (inputs_embeds is not None):
            raise ValueError("You must specify exactly one of input_ids or inputs_embeds")

        if inputs_embeds is None:
            inputs_embeds = self.model.embed_tokens(input_ids)

        if cache is None and past_key_values is not None:
            cache = past_key_values

        if use_cache and cache is None:
            cache = DynamicCache(config=self.model.config)

        # Remove legacy kwargs not consumed by transformers==5.27.1 attention layers.
        kwargs.pop("cache_position", None)
        output_hidden_states = bool(
            kwargs.pop("output_hidden_states", self.config.output_hidden_states)
        )

        # mrope: 4 rows for text, temporal, height, width (matching Qwen3_5TextModel.forward)
        if position_ids is None:
            past_seen_tokens = cache.get_seq_length() if cache is not None else 0
            position_ids = (
                torch.arange(inputs_embeds.shape[1], device=inputs_embeds.device) + past_seen_tokens
            )
            position_ids = position_ids.view(1, 1, -1).expand(4, inputs_embeds.shape[0], -1)
        elif position_ids.ndim == 2:
            position_ids = position_ids[None, ...].expand(4, position_ids.shape[0], -1)

        if position_ids.ndim == 3 and position_ids.shape[0] == 4:
            text_position_ids = position_ids[0]
            rotary_position_ids = position_ids[1:]
        else:
            text_position_ids = None
            rotary_position_ids = position_ids

        if not isinstance(causal_mask_mapping := attention_mask, dict):
            mask_kwargs = {
                "config": self.model.config,
                "inputs_embeds": inputs_embeds,
                "attention_mask": attention_mask,
                "cache": cache,
                "position_ids": text_position_ids,
            }
            causal_mask_mapping = {
                "full_attention": create_causal_mask(**mask_kwargs),
                "linear_attention": create_recurrent_attention_mask(**mask_kwargs),
            }

        all_hidden_states: tuple[torch.Tensor, ...] | None = () if output_hidden_states else None
        hidden_states = inputs_embeds
        position_embeddings = self.model.rotary_emb(hidden_states, rotary_position_ids)

        for layer_idx, decoder_layer in enumerate(
            self.model.layers[: self.model.config.num_hidden_layers]
        ):
            layer_type = getattr(
                decoder_layer, "block_type", self.model.config.layer_types[layer_idx]
            )
            layer_mask = causal_mask_mapping[layer_type]

            if output_hidden_states and all_hidden_states is not None:
                all_hidden_states += (hidden_states,)

            hidden_states = self._metis_blocks_ref[layer_idx](
                hidden_states,
                position_embeddings=position_embeddings,
                attention_mask=layer_mask,
                position_ids=text_position_ids,
                cache=cache,
                use_cache=use_cache,
                **kwargs,
            )

        hidden_states = self.model.norm(hidden_states)
        if output_hidden_states and all_hidden_states is not None:
            all_hidden_states += (hidden_states,)

        return BaseModelOutputWithPast(
            last_hidden_state=hidden_states,
            cache=cache,
            hidden_states=all_hidden_states,
        )


class MetisPreTrainedModel527(PreTrainedModel):
    config_class = MetisConfig527
    base_model_prefix = "model"
    supports_gradient_checkpointing = True
    _no_split_modules = ["NormedReweightLearnedQueryMetisBlock527", "NonMemoryMetisBlock527"]
    _skip_keys_device_placement = "cache"
    _tied_weights_keys = []


class MetisModel527(MetisPreTrainedModel527):
    def __init__(
        self,
        config: MetisConfig527,
        local_memory_factory: Callable[[MetisConfig527], nn.Module],
        hyper_memory_factory: Callable[[MetisConfig527], nn.Module],
    ):
        super().__init__(config)
        self.metis_backbone = Qwen3_5CausalLMForMetis527(config)
        blocks: list[nn.Module] = []
        for i in range(self.metis_backbone.model.config.num_hidden_layers):
            raw_decoder = self.metis_backbone.get_decoder_layer_by_id(i)
            block_type = getattr(
                raw_decoder, "block_type", getattr(raw_decoder, "layer_type", "full_attention")
            )
            if block_type == "linear_attention":
                blocks.append(NonMemoryMetisBlock527(config, i, raw_decoder))
            else:
                block_name = config.memory_configs.get(
                    "metis_block_type", "NormedReweightLearnedQueryMetisBlock"
                )
                if block_name != "NormedReweightLearnedQueryMetisBlock":
                    raise NotImplementedError(
                        f"MetisModel527 currently implements NormedReweightLearnedQueryMetisBlock, got {block_name!r}"
                    )
                blocks.append(
                    NormedReweightLearnedQueryMetisBlock527(
                        config,
                        i,
                        raw_decoder,
                        local_memory=local_memory_factory(config),
                        hyper_memory=hyper_memory_factory(config),
                    )
                )
        self.metis_blocks = nn.ModuleList(blocks)
        self.metis_backbone.register_metis_blocks(self.metis_blocks)

    def forward(self, **kwargs) -> BaseModelOutputWithPast:
        return self.metis_backbone.forward_with_memory(**kwargs)


class MetisForCausalLM527(MetisPreTrainedModel527, GenerationMixin):
    """transformers==5.27.1 Metis-4B CausalLM with clean Memory-Service lifecycle helpers."""

    def __init__(
        self,
        config: MetisConfig527,
        local_memory_factory: Callable[[MetisConfig527], nn.Module],
        hyper_memory_factory: Callable[[MetisConfig527], nn.Module],
    ):
        super().__init__(config)
        self.model = MetisModel527(config, local_memory_factory, hyper_memory_factory)
        self._memory_mode: str = "adapt"  # "adapt" | "eval_frozen"

    @property
    def memory_mode(self) -> str:
        return self._memory_mode

    def set_mode(self, mode: str) -> None:
        if mode not in ("adapt", "eval_frozen"):
            raise ValueError(f"mode must be 'adapt' or 'eval_frozen', got {mode!r}")
        self._memory_mode = mode
        is_frozen = mode == "eval_frozen"
        for blk in self.model.metis_blocks:
            blk._eval_frozen_flag = is_frozen

    def train(self, mode: bool = True):
        super().train(mode)
        # Propagate training flag into non-submodule decoder wrapper references.
        for blk in self.model.metis_blocks:
            if hasattr(blk, "backbone_decoder"):
                blk.backbone_decoder.training = mode
        return self

    def _apply(self, fn):
        super()._apply(fn)
        # Keep committed native memory state tensors synchronized with device/dtype transfers.
        if hasattr(self, "model") and hasattr(self.model, "metis_blocks"):
            for blk in self.model.metis_blocks:
                lm = getattr(blk, "local_memory", None)
                if lm is None:
                    continue
                for attr in ("_state", "_key_state"):
                    val = getattr(lm, attr, None)
                    if isinstance(val, torch.Tensor):
                        setattr(lm, attr, fn(val))
        return self

    def generate(self, *args, **kwargs):
        if kwargs.get("commit_memory", False):
            raise ValueError(
                "commit_memory=True is forbidden inside generate() because incremental decode steps "
                "would corrupt turn memory; call commit_turn() once on the completed turn."
            )
        return super().generate(*args, **kwargs)

    @torch.no_grad()
    def reset(self) -> None:
        for layer in self.model.metis_blocks:
            if layer.local_memory is None:
                continue
            layer.local_memory.reset()

    reset_memory = reset

    def _commit_memory(self, outputs: BaseModelOutputWithPast, attention_mask=None) -> None:
        if self._memory_mode == "eval_frozen":
            raise RuntimeError(
                "MetisForCausalLM527 is in 'eval_frozen' mode; memory commits are blocked."
            )
        offset = self.config.memory_configs.get("commit_hidden_offset", 0)
        if offset not in (0, 1):
            raise ValueError(f"commit_hidden_offset must be 0 or 1, got {offset!r}")
        all_hidden = outputs.hidden_states
        assert all_hidden is not None, "output_hidden_states must be True when committing memory"
        for k, layer in enumerate(self.model.metis_blocks):
            if layer.local_memory is None:
                continue
            layer_h = all_hidden[k + offset]
            layer.hyper_memory.update_local_memory(
                layer_h, layer.local_memory, attention_mask=attention_mask
            )

    @torch.no_grad()
    def commit_turn(
        self,
        input_ids: torch.LongTensor,
        attention_mask: torch.Tensor | None = None,
    ) -> CausalLMOutputWithPast:
        if self._memory_mode == "eval_frozen":
            raise RuntimeError(
                "MetisForCausalLM527 is in 'eval_frozen' mode; commit_turn() is blocked."
            )
        if attention_mask is None:
            attention_mask = torch.ones_like(input_ids, device=input_ids.device)
        return self.forward(
            input_ids=input_ids,
            attention_mask=attention_mask,
            commit_memory=True,
            use_cache=False,
            logits_to_keep=1,
        )

    def inspect_memory_state(self) -> dict[str, Any]:
        tensors: dict[str, list[int]] = {}
        raw_bytes = 0
        active_layers: list[int] = []
        for idx, blk in enumerate(self.model.metis_blocks):
            lm = getattr(blk, "local_memory", None)
            if lm is None:
                continue
            layer_has = False
            for attr in ("_state", "_key_state"):
                val = getattr(lm, attr, None)
                if isinstance(val, torch.Tensor):
                    tensors[f"layer_{idx}.{attr}"] = list(val.shape)
                    raw_bytes += val.numel() * val.element_size()
                    layer_has = True
            if layer_has:
                active_layers.append(idx)
        return {
            "active_metis_memory_layers": len(active_layers),
            "active_layer_indices": active_layers,
            "state_tensor_count": len(tensors),
            "state_tensor_shapes": tensors,
            "state_raw_bytes": raw_bytes,
            "state_raw_mib": round(raw_bytes / (1024.0 * 1024.0), 4),
        }

    @torch.no_grad()
    def snapshot_state(self, path: str | Path) -> dict[str, Any]:
        """Serialize ONLY writable internal tensors `_state` and `_key_state` (never read-only `state`)."""
        snap_path = Path(path)
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, torch.Tensor] = {}
        for idx, blk in enumerate(self.model.metis_blocks):
            lm = getattr(blk, "local_memory", None)
            if lm is None:
                continue
            for attr in ("_state", "_key_state"):
                val = getattr(lm, attr, None)
                if isinstance(val, torch.Tensor):
                    payload[f"layer_{idx}.{attr}"] = val.detach().clone().cpu()
        torch.save(payload, snap_path)
        raw_bytes = snap_path.read_bytes()
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        sha_path = Path(f"{snap_path}.sha256")
        sha_path.write_text(f"{sha256_hex}  {snap_path.name}\n", encoding="utf-8")
        return {
            "path": str(snap_path),
            "sha256": sha256_hex,
            "disk_bytes": len(raw_bytes),
            "disk_mib": round(len(raw_bytes) / (1024.0 * 1024.0), 4),
            "tensor_count": len(payload),
            "keys": sorted(payload.keys()),
        }

    @torch.no_grad()
    def restore_state_dict(self, loaded: dict[str, torch.Tensor]) -> dict[str, Any]:
        """Atomically validate full canonical 16-key schema, consistent batch size, and stage all
        device/dtype conversions BEFORE mutating any live `_state` / `_key_state` tensor."""
        if not isinstance(loaded, dict) or not loaded:
            raise ValueError("Snapshot payload must be a non-empty tensor dict")

        device = next(self.parameters()).device
        dtype = next(self.parameters()).dtype

        expected_keys: set[str] = set()
        for layer_idx, blk in enumerate(self.model.metis_blocks):
            if blk.local_memory is not None:
                expected_keys.add(f"layer_{layer_idx}._state")
                expected_keys.add(f"layer_{layer_idx}._key_state")

        actual_keys = set(loaded.keys())
        missing = sorted(expected_keys - actual_keys)
        unexpected = sorted(actual_keys - expected_keys)
        if missing or unexpected:
            raise ValueError(
                f"Snapshot key schema mismatch: missing={missing}, unexpected={unexpected} "
                f"(must contain all {len(expected_keys)} paired _state/_key_state tensors)"
            )

        # Phase 1: Validate every key, trailing shape, consistent batch size, AND stage .to() conversion
        # before resetting or touching any live memory state.
        staged_converted: list[tuple[int, str, torch.Tensor]] = []
        batch_size: int | None = None
        for key in sorted(expected_keys):
            tensor = loaded[key]
            layer_str, attr = key.split(".", 1)
            layer_idx = int(layer_str.split("_", 1)[1])
            lm = self.model.metis_blocks[layer_idx].local_memory
            if not isinstance(tensor, torch.Tensor) or tensor.ndim != 3:
                raise ValueError(
                    f"Expected 3D tensor for {key}, got {type(tensor)} shape={getattr(tensor, 'shape', None)}"
                )
            if tensor.shape[0] < 1:
                raise ValueError(f"Invalid batch dimension for {key}: {tuple(tensor.shape)}")
            if batch_size is None:
                batch_size = int(tensor.shape[0])
            elif int(tensor.shape[0]) != batch_size:
                raise ValueError(
                    f"Inconsistent batch size across snapshot tensors: expected B={batch_size}, "
                    f"got B={int(tensor.shape[0])} for {key}"
                )
            expected_tail = (lm.kv_dim, lm.kv_dim) if attr == "_state" else (lm.kv_dim, 1)
            if tuple(tensor.shape[1:]) != expected_tail:
                raise ValueError(
                    f"Shape mismatch for {key}: expected (*, {expected_tail}), got {tuple(tensor.shape)}"
                )
            # Stage conversion BEFORE touching live memory (meta tensors / OOM fail cleanly here)
            converted = tensor.detach().to(device=device, dtype=dtype).clone()
            staged_converted.append((layer_idx, attr, converted))

        # Phase 2: Atomic swap after full validation and conversion succeed.
        self.reset()
        restored_keys: list[str] = []
        for layer_idx, attr, converted in staged_converted:
            lm = self.model.metis_blocks[layer_idx].local_memory
            setattr(lm, attr, converted)
            restored_keys.append(f"layer_{layer_idx}.{attr}")
        return {
            "restored_tensor_count": len(restored_keys),
            "restored_batch_size": batch_size,
            "restored_keys": sorted(restored_keys),
        }

    def restore_state(
        self, path: str | Path, expected_sha256: str | None = None
    ) -> dict[str, Any]:
        """Atomically verify SHA-256 + canonical schema + conversion staging before mutating live state."""
        snap_path = Path(path)
        actual_sha256 = hashlib.sha256(snap_path.read_bytes()).hexdigest()
        if expected_sha256 is not None and actual_sha256 != expected_sha256:
            raise ValueError(
                f"Snapshot SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}"
            )
        loaded: dict[str, torch.Tensor] = torch.load(
            snap_path, map_location="cpu", weights_only=True
        )
        res = self.restore_state_dict(loaded)
        return {
            "path": str(snap_path),
            "sha256": actual_sha256,
            **res,
        }

    def forward(
        self,
        input_ids: torch.LongTensor | None = None,
        attention_mask: torch.Tensor | None = None,
        position_ids: torch.LongTensor | None = None,
        cache: Cache | None = None,
        past_key_values: Cache | None = None,
        inputs_embeds: torch.FloatTensor | None = None,
        labels: torch.LongTensor | None = None,
        use_cache: bool | None = None,
        logits_to_keep: int | torch.Tensor = 0,
        commit_memory: bool = False,
        attention_mask_1d: torch.Tensor | None = None,
        **kwargs,
    ) -> CausalLMOutputWithPast:
        if commit_memory and self._memory_mode == "eval_frozen":
            raise RuntimeError(
                "MetisForCausalLM527 is in 'eval_frozen' mode; commit_memory=True is blocked."
            )
        if commit_memory:
            kwargs["output_hidden_states"] = True

        outputs: BaseModelOutputWithPast = self.model(
            input_ids=input_ids,
            attention_mask=attention_mask,
            position_ids=position_ids,
            cache=cache,
            past_key_values=past_key_values,
            inputs_embeds=inputs_embeds,
            use_cache=use_cache,
            **kwargs,
        )

        hidden_states = outputs.last_hidden_state
        slice_indices = (
            slice(-logits_to_keep, None) if isinstance(logits_to_keep, int) else logits_to_keep
        )
        logits = self.model.metis_backbone.lm_head(hidden_states[:, slice_indices, :])

        loss = None
        if labels is not None:
            shift_logits = logits[..., :-1, :].contiguous()
            shift_labels = labels[..., 1:].contiguous()
            loss = F.cross_entropy(
                shift_logits.view(-1, shift_logits.size(-1)),
                shift_labels.view(-1),
                ignore_index=-100,
            )

        if commit_memory:
            mask_1d = attention_mask_1d
            if mask_1d is None and attention_mask is not None and attention_mask.ndim == 2:
                mask_1d = attention_mask
            self._commit_memory(outputs, attention_mask=mask_1d)

        return CausalLMOutputWithPast(
            loss=loss,
            logits=logits,
            cache=outputs.cache,
            hidden_states=outputs.hidden_states,
            attentions=outputs.attentions,
        )


def remap_metis_key(key: str) -> str:
    """Remap IAAR-Shanghai/Metis-4B checkpoint key prefixes onto MetisForCausalLM527."""
    if key == "model.language_model.metis_backbone.lm_head.weight":
        return "model.metis_backbone.lm_head.weight"
    prefix_backbone = "model.language_model.metis_backbone.model.language_model."
    if key.startswith(prefix_backbone):
        return "model.metis_backbone.model." + key[len(prefix_backbone) :]
    prefix_blocks = "model.language_model.metis_blocks."
    if key.startswith(prefix_blocks):
        return "model.metis_blocks." + key[len(prefix_blocks) :]
    return key


def load_metis_tf527(
    repo_id: str = "IAAR-Shanghai/Metis-4B",
    device: str = "cuda:0",
    dtype: torch.dtype = torch.bfloat16,
    local_files_only: bool = True,
) -> tuple[MetisForCausalLM527, Any, dict[str, Any]]:
    """Load IAAR-Shanghai/Metis-4B natively under transformers==5.27.1 with strict key parity."""
    snap_dir = _resolve_metis_snapshot(repo_id=repo_id, local_files_only=local_files_only)
    cfg_dict = json.loads((snap_dir / "config.json").read_text(encoding="utf-8"))
    cfg_dict.pop("architectures", None)
    cfg_dict.pop("auto_map", None)
    cfg_dict.pop("transformers_version", None)
    config = MetisConfig527(**cfg_dict)

    local_mem_mod = _load_module_from_file(
        "metis_local_memory_upstream", _resolve_metis_module_file(snap_dir, "metis_local_memory.py")
    )
    hyper_mem_mod = _load_module_from_file(
        "metis_hyper_memory_upstream", _resolve_metis_module_file(snap_dir, "metis_hyper_memory.py")
    )

    tokenizer = AutoTokenizer.from_pretrained(
        str(snap_dir), trust_remote_code=False, local_files_only=True
    )
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    # Construct model directly on meta device to avoid allocating random FP32 weights in host RAM.
    with torch.device("meta"):
        model = MetisForCausalLM527(
            config,
            local_memory_factory=local_mem_mod.create_metis_local_memory,
            hyper_memory_factory=hyper_mem_mod.create_metis_hyper_memory,
        )

    expected_keys = set(model.state_dict().keys())
    shard_files = sorted(snap_dir.glob("*.safetensors"))
    if not shard_files:
        raise FileNotFoundError(f"No .safetensors shards found in {snap_dir}")

    remapped_state: dict[str, torch.Tensor] = {}
    raw_key_count = 0
    for shard in shard_files:
        shard_tensors = safetensors_load_file(str(shard), device="cpu")
        for raw_k, tensor in shard_tensors.items():
            raw_key_count += 1
            new_k = remap_metis_key(raw_k)
            if new_k in remapped_state:
                raise ValueError(f"Duplicate remapped key: {new_k}")
            remapped_state[new_k] = tensor.to(dtype=dtype)

    missing_keys = sorted(expected_keys - set(remapped_state.keys()))
    unexpected_keys = sorted(set(remapped_state.keys()) - expected_keys)
    if missing_keys or unexpected_keys:
        raise RuntimeError(
            f"Strict Metis-4B key parity failed: missing={len(missing_keys)} ({missing_keys[:5]}), "
            f"unexpected={len(unexpected_keys)} ({unexpected_keys[:5]})"
        )

    # assign=True replaces meta tensors with real loaded tensors without doubling RAM.
    load_res = model.load_state_dict(remapped_state, strict=True, assign=True)
    assert not load_res.missing_keys and not load_res.unexpected_keys

    # Re-materialize non-persistent rotary buffers that lived on meta device.
    model.model.metis_backbone.model.rotary_emb = Qwen3_5TextRotaryEmbedding(
        config=model.model.metis_backbone.model.config
    )

    remaining_meta = [
        name for name, buf in model.named_buffers() if buf.is_meta
    ] + [
        name for name, param in model.named_parameters() if param.is_meta
    ]
    if remaining_meta:
        raise RuntimeError(f"Unmaterialized meta tensors remain: {remaining_meta[:10]}")

    model = model.to(device=device)
    model.eval()

    active_mem_blocks = [
        i for i, b in enumerate(model.model.metis_blocks) if b.local_memory is not None
    ]
    report = {
        "repo_id": repo_id,
        "snapshot_dir": str(snap_dir),
        "raw_checkpoint_keys": raw_key_count,
        "model_state_dict_keys": len(expected_keys),
        "missing_keys": len(missing_keys),
        "unexpected_keys": len(unexpected_keys),
        "active_memory_layer_indices": active_mem_blocks,
        "active_memory_layer_count": len(active_mem_blocks),
        "param_count": sum(p.numel() for p in model.parameters()),
    }
    return model, tokenizer, report
