"""Faithful pure-PyTorch MEM1 multi-turn RL (on-policy GRPO) + LoRA trainer and prototype 8-op Memory-Service adapter.

Standardized on transformers==5.27.1 + peft.
Key design & faithfulness points (arXiv:2506.15841v2, hardened after cross-model adversarial review):
  1. Exact per-turn pruned-context token-ID conditioning (§3.2):
     Rollout stores the EXACT prompt token IDs fed to `generate()` and the EXACT generated response
     token IDs up through the first `</query>` or `</answer>` stop tag (no decode/re-encode drift),
     summing policy gradient & KL strictly over agent-generated turn tokens while masking all prompt
     and `<info>` observation tokens (`state_masking`).
  2. Exact tokenwise Schulman KL estimator:
     `kl_per_token = exp(ref_lp_k - pol_lp_k) - (ref_lp_k - pol_lp_k) - 1` computed elementwise per
     token BEFORE averaging (`mean_k(kl_per_token)`), using PEFT `disable_adapter()` as the frozen
     reference policy (zero extra model VRAM), and applied across all batch trajectories even when
     group advantage variance is zero.
  3. On-policy single-step group-standardized policy gradient (GRPO):
     Rollouts sample from the unmodified policy (`temperature=1.0, top_p=1.0`) so behavior and
     differentiated policies match exactly for single-update on-policy steps.
  4. Outcome-only strict exact-match reward (Appendix A.4.1 & D.2): strict `p == g` equality per
     sub-objective (zero substring matching, zero XML format penalty).
  5. Prototype `MEM1MemoryService` implementing all 8 contract method names (`write`, `consolidate`,
     `query`, `set_mode`, `reset`, `snapshot`, `restore`, `cost_telemetry`) with `eval_frozen` write/
     consolidate blocking and reset-scoped telemetry (full bitemporal provenance belongs to Item 2b).
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
from transformers import StoppingCriteria, StoppingCriteriaList

from mem1_env import (
    FULL_HISTORY_SYSTEM_PROMPT,
    MEM1_SYSTEM_PROMPT,
    MultiObjectiveTask,
    TAG_IS_RE,
    build_turn_context_text,
    parse_agent_turn,
    score_mem1_outcome,
)


def apply_chat_no_think(tokenizer: Any, system_prompt: str, user_content: str) -> str:
    """Format a chat prompt with explicit enable_thinking=False when supported (e.g. Qwen3)."""
    msgs = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    try:
        return tokenizer.apply_chat_template(
            msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
    except TypeError:
        return tokenizer.apply_chat_template(
            msgs, tokenize=False, add_generation_prompt=True
        )


def _find_stop_token_end(
    tokenizer: Any,
    gen_token_ids: list[int],
    eos_token_id: int | None,
) -> tuple[list[int], str]:
    """Slice exact generated token IDs cleanly at first </query>, </answer>, or EOS."""
    trimmed_ids: list[int] = []
    for tid in gen_token_ids:
        if eos_token_id is not None and tid == eos_token_id:
            break
        trimmed_ids.append(tid)
        # Check incrementally only when closing angle bracket token could appear
        txt = tokenizer.decode(trimmed_ids, skip_special_tokens=True)
        if "</query>" in txt or "</answer>" in txt:
            return trimmed_ids, txt.strip()
    return trimmed_ids, tokenizer.decode(trimmed_ids, skip_special_tokens=True).strip()


class TagStoppingCriteria(StoppingCriteria):
    """Stop batched generation once every sequence emits </query>, </answer>, or EOS."""

    def __init__(self, tokenizer: Any, prompt_len: int, eos_token_id: int | None) -> None:
        self.tokenizer = tokenizer
        self.prompt_len = int(prompt_len)
        self.eos_token_id = eos_token_id
        self.done: list[bool] | None = None

    def __call__(self, input_ids: torch.LongTensor, scores: torch.FloatTensor, **kwargs) -> bool:
        bsz = input_ids.shape[0]
        if self.done is None or len(self.done) != bsz:
            self.done = [False] * bsz
        for i in range(bsz):
            if self.done[i]:
                continue
            last_tok = int(input_ids[i, -1].item())
            if self.eos_token_id is not None and last_tok == self.eos_token_id:
                self.done[i] = True
                continue
            # Decode only the tail window for fast tag detection
            tail_start = max(self.prompt_len, input_ids.shape[1] - 12)
            tail_txt = self.tokenizer.decode(input_ids[i, tail_start:].tolist(), skip_special_tokens=True)
            if "</query>" in tail_txt or "</answer>" in tail_txt:
                self.done[i] = True
        return all(self.done)


@dataclass
class TurnRecord:
    prompt_token_ids: list[int]
    response_token_ids: list[int]
    response_text: str
    prompt_tokens: int
    response_tokens: int
    parsed: dict[str, Any]


@dataclass
class Trajectory:
    task: MultiObjectiveTask
    pruned: bool
    turns: list[TurnRecord] = field(default_factory=list)
    final_answer: str | None = None
    reward_info: dict[str, float] = field(default_factory=dict)
    peak_prompt_tokens: int = 0
    total_generated_tokens: int = 0
    valid_xml_turns: int = 0


def build_clean_generation_config(
    tokenizer: Any,
    max_new_tokens: int,
    do_sample: bool,
    temperature: float = 1.0,
    top_p: float = 1.0,
) -> Any:
    """Build a fresh HF GenerationConfig neutralizing inherited model defaults (top_k, repetition_penalty, etc.)."""
    from transformers import GenerationConfig

    if do_sample:
        return GenerationConfig(
            do_sample=True,
            max_new_tokens=max_new_tokens,
            temperature=temperature,
            top_p=top_p,
            top_k=0,
            typical_p=1.0,
            min_p=None,
            epsilon_cutoff=0.0,
            eta_cutoff=0.0,
            repetition_penalty=1.0,
            encoder_repetition_penalty=1.0,
            no_repeat_ngram_size=0,
            diversity_penalty=0.0,
            renormalize_logits=False,
            pad_token_id=tokenizer.pad_token_id,
            eos_token_id=tokenizer.eos_token_id,
        )
    return GenerationConfig(
        do_sample=False,
        max_new_tokens=max_new_tokens,
        pad_token_id=tokenizer.pad_token_id,
        eos_token_id=tokenizer.eos_token_id,
    )


def verify_unwarped_sampling_config(
    model: Any,
    tokenizer: Any,
    max_new_tokens: int = 128,
) -> dict[str, Any]:
    """Assert that HF's resolved logits processor list for training rollouts is completely empty."""
    gen_cfg = build_clean_generation_config(
        tokenizer, max_new_tokens=max_new_tokens, do_sample=True, temperature=1.0, top_p=1.0
    )
    base_m = model.get_base_model() if hasattr(model, "get_base_model") else model
    gc_prepared, _ = base_m._prepare_generation_config(gen_cfg)
    dummy = torch.zeros((1, 4), dtype=torch.long)
    lp = base_m._get_logits_processor(
        generation_config=gc_prepared,
        input_ids_seq_length=4,
        encoder_input_ids=dummy,
        prefix_allowed_tokens_fn=None,
        logits_processor=[],
    )
    proc_names = [type(p).__name__ for p in lp]
    if proc_names:
        raise RuntimeError(
            f"Unintended logits processors remain during training rollouts: {proc_names}"
        )
    return {
        "do_sample": bool(gc_prepared.do_sample),
        "temperature": float(gc_prepared.temperature),
        "top_p": float(gc_prepared.top_p),
        "top_k": int(gc_prepared.top_k),
        "repetition_penalty": float(gc_prepared.repetition_penalty),
        "active_logits_processors": proc_names,
        "behavior_matches_raw_softmax": len(proc_names) == 0,
    }


@torch.no_grad()
def rollout_batch(
    model: Any,
    tokenizer: Any,
    tasks: list[MultiObjectiveTask],
    device: str,
    pruned: bool = True,
    max_turns: int = 6,
    max_new_tokens_per_turn: int = 128,
    do_sample: bool = True,
    temperature: float = 1.0,
    top_p: float = 1.0,
) -> list[Trajectory]:
    """Run batched multi-turn MEM1 (or unpruned full-history) rollouts storing exact token IDs."""
    model.eval()
    prev_side = tokenizer.padding_side
    tokenizer.padding_side = "left"
    sys_prompt = MEM1_SYSTEM_PROMPT if pruned else FULL_HISTORY_SYSTEM_PROMPT

    n = len(tasks)
    trajs = [Trajectory(task=t, pruned=pruned) for t in tasks]
    active_indices = list(range(n))
    last_agent: list[str | None] = [None] * n
    last_info: list[str | None] = [None] * n
    full_hist: list[list[str]] = [[] for _ in range(n)]

    for turn_idx in range(max_turns):
        if not active_indices:
            break
        prompts = []
        for i in active_indices:
            ctx = build_turn_context_text(
                tasks[i],
                pruned=pruned,
                last_agent_turn=last_agent[i],
                last_info_block=last_info[i],
                full_history_blocks=full_hist[i],
            )
            if turn_idx == max_turns - 1:
                ctx += "\n\n[FINAL TURN: You have 0 lookups left. Output <IS>...</IS><answer>...</answer> now.]"
            prompts.append(apply_chat_no_think(tokenizer, sys_prompt, ctx))

        enc = tokenizer(
            prompts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=2048,
            add_special_tokens=False,
        ).to(device)
        padded_len = enc["input_ids"].shape[1]

        stop_criteria = StoppingCriteriaList(
            [TagStoppingCriteria(tokenizer, padded_len, tokenizer.eos_token_id)]
        )
        gen_cfg = build_clean_generation_config(
            tokenizer=tokenizer,
            max_new_tokens=max_new_tokens_per_turn,
            do_sample=do_sample,
            temperature=temperature,
            top_p=top_p,
        )
        gen_kwargs: dict[str, Any] = {
            "input_ids": enc["input_ids"],
            "attention_mask": enc["attention_mask"],
            "generation_config": gen_cfg,
            "stopping_criteria": stop_criteria,
        }

        gen_ids = model.generate(**gen_kwargs)

        next_active: list[int] = []
        for pos, i in enumerate(active_indices):
            # Extract EXACT non-padded prompt IDs actually fed into generate()
            mask_row = enc["attention_mask"][pos]
            p_ids = enc["input_ids"][pos][mask_row == 1].tolist()
            raw_gen_ids = gen_ids[pos, padded_len:].tolist()
            r_ids, resp_text = _find_stop_token_end(tokenizer, raw_gen_ids, tokenizer.eos_token_id)
            p_len = len(p_ids)
            r_len = len(r_ids)
            parsed = parse_agent_turn(resp_text)

            trajs[i].turns.append(
                TurnRecord(
                    prompt_token_ids=p_ids,
                    response_token_ids=r_ids,
                    response_text=resp_text,
                    prompt_tokens=p_len,
                    response_tokens=r_len,
                    parsed=parsed,
                )
            )
            trajs[i].peak_prompt_tokens = max(trajs[i].peak_prompt_tokens, p_len)
            trajs[i].total_generated_tokens += r_len
            if parsed["valid_xml"]:
                trajs[i].valid_xml_turns += 1

            if parsed["action"] == "answer":
                trajs[i].final_answer = parsed["answer_text"]
                continue

            if parsed["action"] == "query" and turn_idx < max_turns - 1:
                doc = tasks[i].search(parsed["query_text"])
                rem = max_turns - turn_idx - 1
                info_block = f"<info>You have {rem} turns left. {doc}</info>"
                last_agent[i] = resp_text
                last_info[i] = info_block
                full_hist[i].append(resp_text)
                full_hist[i].append(info_block)
                next_active.append(i)
            elif turn_idx < max_turns - 1:
                rem = max_turns - turn_idx - 1
                info_block = (
                    f"<info>You have {rem} turns left. Use <IS>...</IS><query>entity</query> "
                    "or <IS>...</IS><answer>...</answer>.</info>"
                )
                last_agent[i] = resp_text
                last_info[i] = info_block
                full_hist[i].append(resp_text)
                full_hist[i].append(info_block)
                next_active.append(i)

        active_indices = next_active

    tokenizer.padding_side = prev_side
    for tr in trajs:
        tr.reward_info = score_mem1_outcome(tr.final_answer, tr.task.gold_answers)
    return trajs


def _turn_token_logprobs(
    model: Any,
    prompt_token_ids: list[int],
    response_token_ids: list[int],
    device: str,
) -> torch.Tensor:
    """Compute exact per-token log-probabilities strictly over agent-generated response token IDs (state_masking)."""
    if not response_token_ids or not prompt_token_ids:
        return torch.empty((0,), device=device, dtype=torch.float32)
    full_ids = prompt_token_ids + response_token_ids
    inp = torch.tensor([full_ids], dtype=torch.long, device=device)
    out = model(input_ids=inp, use_cache=False)
    p_len = len(prompt_token_ids)
    logits = out.logits[0, p_len - 1 : len(full_ids) - 1, :].float()
    target = torch.tensor(response_token_ids, dtype=torch.long, device=device)
    log_probs = F.log_softmax(logits, dim=-1)
    return log_probs.gather(dim=-1, index=target.unsqueeze(-1)).squeeze(-1)


def tokenwise_schulman_kl(
    ref_token_lp: torch.Tensor, pol_token_lp: torch.Tensor, clamp_abs: float = 10.0
) -> torch.Tensor:
    """Clipped tokenwise non-negative Schulman KL estimator: mean_k(exp(d_k) - d_k - 1), d_k = clamp(ref_k - pol_k, -10, 10)."""
    log_ratio = torch.clamp(ref_token_lp - pol_token_lp, min=-clamp_abs, max=clamp_abs)
    return (torch.exp(log_ratio) - log_ratio - 1.0).mean()


def grpo_update_step(
    peft_model: Any,
    tokenizer: Any,
    optimizer: torch.optim.Optimizer,
    trajs_by_group: list[list[Trajectory]],
    device: str,
    kl_beta: float = 0.02,
    grad_clip: float = 1.0,
) -> dict[str, float]:
    """Perform one on-policy group-standardized RL (single-step GRPO) update with exact tokenwise KL.

    - Uses exact stored rollout token IDs (zero decode/re-encode mismatch) with `<info>` `state_masking`.
    - Computes exact tokenwise Schulman KL `mean_k(exp(d_k) - d_k - 1)` against frozen reference policy
      (`peft_model.disable_adapter()`) across ALL valid trajectories in the batch (including zero-advantage
      groups so KL regularization remains active), and applies `-adv * mean_k(pol_lp_k)` where `|adv| > 0`.
    """
    peft_model.train()
    optimizer.zero_grad()

    all_rewards: list[float] = []
    all_ems: list[float] = []
    valid_xml_rates: list[float] = []
    batch_items: list[tuple[Trajectory, float]] = []
    active_count = 0

    for group in trajs_by_group:
        rs = [tr.reward_info["reward"] for tr in group]
        all_rewards.extend(rs)
        all_ems.extend(tr.reward_info["exact_match"] for tr in group)
        for tr in group:
            valid_xml_rates.append(tr.valid_xml_turns / float(max(len(tr.turns), 1)))
        mean_r = sum(rs) / float(len(rs))
        var_r = sum((r - mean_r) ** 2 for r in rs) / float(len(rs))
        std_r = math.sqrt(var_r)
        for tr, r in zip(group, rs):
            adv = (r - mean_r) / (std_r + 1e-6) if std_r >= 1e-6 else 0.0
            if abs(adv) > 1e-6:
                active_count += 1
            batch_items.append((tr, adv))

    total_turns_updated = 0
    total_tokens_updated = 0
    clipped_tokens_count = 0
    max_abs_log_ratio = 0.0
    pg_loss_accum = 0.0
    kl_accum = 0.0
    had_grad = False

    norm_denom = float(max(len(batch_items), 1))
    for tr, adv in batch_items:
        non_empty_turns = [t for t in tr.turns if t.response_token_ids]
        if not non_empty_turns:
            continue
        # Only skip backprop on zero-advantage turns if kl_beta == 0
        if abs(adv) <= 1e-6 and kl_beta <= 0.0:
            continue
        turn_scale = norm_denom * float(len(non_empty_turns))
        for turn in non_empty_turns:
            with torch.no_grad():
                with peft_model.disable_adapter():
                    ref_tok_lp = _turn_token_logprobs(
                        peft_model, turn.prompt_token_ids, turn.response_token_ids, device
                    )
            if ref_tok_lp.numel() == 0:
                continue
            pol_tok_lp = _turn_token_logprobs(
                peft_model, turn.prompt_token_ids, turn.response_token_ids, device
            )
            with torch.no_grad():
                abs_diff = (ref_tok_lp - pol_tok_lp.detach()).abs()
                turn_max = float(abs_diff.max().item())
                if turn_max > max_abs_log_ratio:
                    max_abs_log_ratio = turn_max
                clipped_tokens_count += int((abs_diff > 10.0).sum().item())
            kl_est = tokenwise_schulman_kl(ref_tok_lp, pol_tok_lp)
            pg_term = (-adv * pol_tok_lp.mean()) if abs(adv) > 1e-6 else torch.tensor(0.0, device=device)
            turn_loss = (pg_term + kl_beta * kl_est) / turn_scale
            turn_loss.backward()
            had_grad = True

            pg_loss_accum += float(pg_term.detach().item())
            kl_accum += float(kl_est.detach().item())
            total_turns_updated += 1
            total_tokens_updated += int(pol_tok_lp.numel())

    if had_grad:
        torch.nn.utils.clip_grad_norm_(
            [p for p in peft_model.parameters() if p.requires_grad], grad_clip
        )
        optimizer.step()

    return {
        "mean_reward": round(sum(all_rewards) / float(max(len(all_rewards), 1)), 4),
        "exact_match": round(sum(all_ems) / float(max(len(all_ems), 1)), 4),
        "valid_xml_rate": round(sum(valid_xml_rates) / float(max(len(valid_xml_rates), 1)), 4),
        "active_trajs": active_count,
        "turns_updated": total_turns_updated,
        "tokens_updated": total_tokens_updated,
        "max_abs_log_ratio": round(max_abs_log_ratio, 5),
        "kl_clip_fraction": round(clipped_tokens_count / float(max(total_tokens_updated, 1)), 6),
        "mean_pg_loss": round(pg_loss_accum / float(max(total_turns_updated, 1)), 5),
        "mean_tokenwise_kl": round(kl_accum / float(max(total_turns_updated, 1)), 5),
    }


@torch.no_grad()
def evaluate_mem1_by_k(
    model: Any,
    tokenizer: Any,
    eval_by_k: dict[int, list[MultiObjectiveTask]],
    device: str,
    pruned: bool = True,
    max_new_tokens_per_turn: int = 128,
    max_new_tokens_k8: int = 192,
    eval_batch_size: int = 12,
) -> dict[str, Any]:
    """Evaluate policy across K in {2, 4, 8} with strict exact-match scoring and per-task records."""
    by_k: dict[str, Any] = {}
    all_rewards: list[float] = []
    all_ems: list[float] = []
    per_task_records: list[dict[str, Any]] = []

    for k, tasks in sorted(eval_by_k.items()):
        max_turns = k + 2
        tok_cap = max_new_tokens_k8 if k >= 8 else max_new_tokens_per_turn
        trajs: list[Trajectory] = []
        for start in range(0, len(tasks), eval_batch_size):
            batch = tasks[start : start + eval_batch_size]
            trajs.extend(
                rollout_batch(
                    model,
                    tokenizer,
                    batch,
                    device=device,
                    pruned=pruned,
                    max_turns=max_turns,
                    max_new_tokens_per_turn=tok_cap,
                    do_sample=False,
                )
            )
        rs = [tr.reward_info["reward"] for tr in trajs]
        ems = [tr.reward_info["exact_match"] for tr in trajs]
        peaks = [tr.peak_prompt_tokens for tr in trajs]
        xml_rates = [tr.valid_xml_turns / float(max(len(tr.turns), 1)) for tr in trajs]
        mean_turns = sum(len(tr.turns) for tr in trajs) / float(max(len(trajs), 1))
        all_rewards.extend(rs)
        all_ems.extend(ems)

        for tr in trajs:
            per_task_records.append(
                {
                    "task_id": tr.task.task_id,
                    "k": k,
                    "gold_answers": tr.task.gold_answers,
                    "final_answer": tr.final_answer,
                    "sub_accuracy": round(tr.reward_info["sub_accuracy"], 4),
                    "exact_match": tr.reward_info["exact_match"],
                    "valid_xml_rate": round(tr.valid_xml_turns / float(max(len(tr.turns), 1)), 4),
                    "turns": len(tr.turns),
                    "peak_prompt_tokens": tr.peak_prompt_tokens,
                }
            )

        by_k[str(k)] = {
            "n_tasks": len(trajs),
            "max_new_tokens_per_turn": tok_cap,
            "sub_accuracy": round(sum(rs) / float(max(len(rs), 1)), 4),
            "exact_match": round(sum(ems) / float(max(len(ems), 1)), 4),
            "valid_xml_rate": round(sum(xml_rates) / float(max(len(xml_rates), 1)), 4),
            "mean_turns": round(mean_turns, 3),
            "mean_peak_prompt_tokens": round(sum(peaks) / float(max(len(peaks), 1)), 2),
            "max_peak_prompt_tokens": max(peaks) if peaks else 0,
        }

    return {
        "pruned": pruned,
        "scoring": "strict_exact_match_no_substring",
        "overall_sub_accuracy": round(sum(all_rewards) / float(max(len(all_rewards), 1)), 4),
        "overall_exact_match": round(sum(all_ems) / float(max(len(all_ems), 1)), 4),
        "by_k": by_k,
        "per_task_records": per_task_records,
    }


class MEM1MemoryService:
    """Prototype 8-operation Memory-Service adapter wrapping a MEM1 <IS> state compressor.

    Note: Prototype mechanism-stage adapter implementing all 8 operation names with `eval_frozen`
    guards on both `write()` and `consolidate()`, SHA-256 snapshot/restore (persisting `max_is_tokens`),
    and reset-scoped telemetry. Full bitemporal provenance & JSON-RPC sidecar framing belong to Item 2b.
    """

    def __init__(
        self,
        model: Any,
        tokenizer: Any,
        device: str,
        max_is_tokens: int = 192,
    ) -> None:
        self.model = model
        self.tokenizer = tokenizer
        self.device = device
        self.max_is_tokens = int(max_is_tokens)
        self._mode: str = "adapt"
        self._state_is: str = ""
        self._writes: int = 0
        self._queries: int = 0
        self._write_s: float = 0.0
        self._write_tokens_in: int = 0
        self._write_tokens_out: int = 0

    def set_mode(self, mode: str) -> None:
        if mode not in ("adapt", "eval_frozen"):
            raise ValueError(f"mode must be 'adapt' or 'eval_frozen', got {mode!r}")
        self._mode = mode

    def reset(self) -> None:
        self._state_is = ""
        self._writes = 0
        self._queries = 0
        self._write_s = 0.0
        self._write_tokens_in = 0
        self._write_tokens_out = 0

    def consolidate(self) -> dict[str, Any]:
        """No-op for MEM1 compact context state; still enforces eval_frozen guard."""
        if self._mode == "eval_frozen":
            raise RuntimeError("MEM1MemoryService is in 'eval_frozen' mode; consolidate() is blocked.")
        return {"status": "noop_online_consolidation", "state_chars": len(self._state_is)}

    @torch.no_grad()
    def write(self, observation: str) -> str:
        if self._mode == "eval_frozen":
            raise RuntimeError("MEM1MemoryService is in 'eval_frozen' mode; write() is blocked.")
        t0 = time.perf_counter()
        self.model.eval()
        sys_p = (
            "You are a compact state compressor. Merge the previous <IS> memory and the new <info> "
            "observation into ONE updated concise <IS>...</IS> preserving ALL key=value facts."
        )
        prev_block = f"<IS>{self._state_is}</IS>\n" if self._state_is else "<IS>empty</IS>\n"
        user_p = f"{prev_block}<info>{observation}</info>\nWrite ONLY the updated <IS>...</IS> block:"
        prompt = apply_chat_no_think(self.tokenizer, sys_p, user_p)
        enc = self.tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(self.device)
        gen = self.model.generate(
            input_ids=enc["input_ids"],
            attention_mask=enc["attention_mask"],
            max_new_tokens=self.max_is_tokens,
            do_sample=False,
            pad_token_id=self.tokenizer.pad_token_id,
            eos_token_id=self.tokenizer.eos_token_id,
        )
        out_ids = gen[0, enc["input_ids"].shape[1] :]
        raw = self.tokenizer.decode(out_ids, skip_special_tokens=True).strip()
        m = TAG_IS_RE.search(raw)
        new_is = m.group(1).strip() if m else raw
        is_ids = self.tokenizer.encode(new_is, add_special_tokens=False)[: self.max_is_tokens]
        self._state_is = self.tokenizer.decode(is_ids, skip_special_tokens=True).strip()
        self._writes += 1
        self._write_s += time.perf_counter() - t0
        self._write_tokens_in += int(enc["input_ids"].shape[1])
        self._write_tokens_out += int(out_ids.shape[0])
        return self._state_is

    def query(self, prompt: str = "") -> str:
        self._queries += 1
        return self._state_is

    def snapshot(self, path: str | Path) -> dict[str, Any]:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        blob = json.dumps({"state_is": self._state_is, "max_is_tokens": self.max_is_tokens}).encode("utf-8")
        p.write_bytes(blob)
        sha = hashlib.sha256(blob).hexdigest()
        return {"path": str(p), "sha256": sha, "bytes": len(blob)}

    def restore(self, path: str | Path, expected_sha256: str | None = None) -> dict[str, Any]:
        p = Path(path)
        blob = p.read_bytes()
        sha = hashlib.sha256(blob).hexdigest()
        if expected_sha256 is not None and sha != expected_sha256:
            raise ValueError(f"Snapshot SHA-256 mismatch: {sha} != {expected_sha256}")
        obj = json.loads(blob.decode("utf-8"))
        self._state_is = str(obj["state_is"])
        self.max_is_tokens = int(obj["max_is_tokens"])
        return {"path": str(p), "sha256": sha, "restored_chars": len(self._state_is)}

    def cost_telemetry(self) -> dict[str, Any]:
        is_tokens = len(self.tokenizer.encode(self._state_is, add_special_tokens=False)) if self._state_is else 0
        return {
            "mode": self._mode,
            "writes": self._writes,
            "queries": self._queries,
            "total_write_s": round(self._write_s, 4),
            "write_tokens_in": self._write_tokens_in,
            "write_tokens_out": self._write_tokens_out,
            "current_is_tokens": is_tokens,
        }


@torch.no_grad()
def evaluate_external_is_compressor(
    peft_model: Any,
    tokenizer: Any,
    tasks: list[MultiObjectiveTask],
    device: str,
    tmp_dir: Path,
    max_is_tokens: int = 192,
) -> dict[str, Any]:
    """Evaluate external <IS> state compression behind prototype 8-op MEM1MemoryService.

    Feeds 6 sequential observations per task (4 target docs + 2 distractors) and evaluates a frozen
    downstream reader (base model via `disable_adapter()`) under FOUR conditions:
      (i) no memory,
      (ii) UNTRAINED base-model `<IS>` compressor control (isolates RL contribution!),
      (iii) TRAINED MEM1-LoRA `<IS>` compressor,
      (iv) unpruned raw 6 observations.
    """
    svc = MEM1MemoryService(peft_model, tokenizer, device=device, max_is_tokens=max_is_tokens)
    eval_frozen_blocked_write = False
    eval_frozen_blocked_consolidate = False
    snapshot_roundtrip_ok = True
    consolidate_ok = False

    def ask_frozen_reader(task: MultiObjectiveTask, mem_context: str | None) -> dict[str, float]:
        sys_p = (
            "Answer all workspace questions in order using ONLY the provided memory context, "
            "formatted as exact values separated by semicolons inside <answer>v1; v2; v3; v4</answer>. "
            "Example: <answer>4040; FLAG_X_11; 250ms; sqlite-v2</answer>. Output ONLY <answer>...</answer>."
        )
        u_p = task.format_user_prompt()
        if mem_context:
            u_p = f"Memory context:\n{mem_context}\n\n{u_p}"
        prompt = apply_chat_no_think(tokenizer, sys_p, u_p)
        enc = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(device)
        with peft_model.disable_adapter():
            gen = peft_model.generate(
                input_ids=enc["input_ids"],
                attention_mask=enc["attention_mask"],
                max_new_tokens=64,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
                eos_token_id=tokenizer.eos_token_id,
            )
        ans_raw = tokenizer.decode(gen[0, enc["input_ids"].shape[1] :], skip_special_tokens=True).strip()
        parsed = parse_agent_turn(ans_raw)
        ans_text = parsed.get("answer_text") if parsed["action"] == "answer" else ans_raw
        return score_mem1_outcome(ans_text, task.gold_answers)

    no_mem_scores: list[float] = []
    untrained_comp_scores: list[float] = []
    trained_comp_scores: list[float] = []
    raw_scores: list[float] = []
    untrained_tokens: list[int] = []
    trained_tokens: list[int] = []
    raw_tokens: list[int] = []
    total_trained_write_s = 0.0

    snap_file = tmp_dir / "mem1_svc_snap_check.json"
    for idx, task in enumerate(tasks):
        obs_list = [task.kb_docs[e] for e in task.target_entities] + [
            d_doc for _, d_doc in task.distractor_docs[:2]
        ]
        raw_str = "\n".join(obs_list)
        raw_tokens.append(len(tokenizer.encode(raw_str, add_special_tokens=False)))

        # (ii) Untrained base-model compressor control
        svc.set_mode("adapt")
        svc.reset()
        with peft_model.disable_adapter():
            for obs in obs_list:
                svc.write(obs)
        untrained_is = svc.query()
        untrained_tokens.append(len(tokenizer.encode(untrained_is, add_special_tokens=False)))

        # (iii) Trained MEM1-LoRA compressor
        svc.set_mode("adapt")
        svc.reset()
        for obs in obs_list:
            svc.write(obs)
        total_trained_write_s += svc.cost_telemetry()["total_write_s"]

        if idx == 0:
            c_res = svc.consolidate()
            consolidate_ok = c_res["status"] == "noop_online_consolidation"
            snap_meta = svc.snapshot(snap_file)
            saved_is = svc.query()
            svc.reset()
            svc.restore(snap_file, expected_sha256=snap_meta["sha256"])
            snapshot_roundtrip_ok = svc.query() == saved_is
            snap_file.unlink(missing_ok=True)
            svc.set_mode("eval_frozen")
            try:
                svc.write("should fail")
            except RuntimeError:
                eval_frozen_blocked_write = True
            try:
                svc.consolidate()
            except RuntimeError:
                eval_frozen_blocked_consolidate = True
        else:
            svc.set_mode("eval_frozen")

        trained_is = svc.query()
        trained_tokens.append(len(tokenizer.encode(trained_is, add_special_tokens=False)))

        no_mem_scores.append(ask_frozen_reader(task, None)["sub_accuracy"])
        untrained_comp_scores.append(ask_frozen_reader(task, untrained_is)["sub_accuracy"])
        trained_comp_scores.append(ask_frozen_reader(task, trained_is)["sub_accuracy"])
        raw_scores.append(ask_frozen_reader(task, raw_str)["sub_accuracy"])

    n_t = float(max(len(tasks), 1))
    return {
        "n_tasks": len(tasks),
        "observations_per_task": 6,
        "observations_composition": "4_target_docs_plus_2_distractors",
        "scoring": "strict_exact_match_no_substring",
        "max_is_tokens": max_is_tokens,
        "contract_checks": {
            "eval_frozen_blocked_write": eval_frozen_blocked_write,
            "eval_frozen_blocked_consolidate": eval_frozen_blocked_consolidate,
            "snapshot_restore_roundtrip_ok": snapshot_roundtrip_ok,
            "consolidate_noop_ok": consolidate_ok,
        },
        "no_memory_sub_accuracy": round(sum(no_mem_scores) / n_t, 4),
        "untrained_base_is_sub_accuracy": round(sum(untrained_comp_scores) / n_t, 4),
        "trained_mem1_is_sub_accuracy": round(sum(trained_comp_scores) / n_t, 4),
        "rl_compressor_gain_vs_untrained": round(
            (sum(trained_comp_scores) - sum(untrained_comp_scores)) / n_t, 4
        ),
        "unpruned_raw_sub_accuracy": round(sum(raw_scores) / n_t, 4),
        "mean_untrained_is_tokens": round(sum(untrained_tokens) / n_t, 2),
        "mean_trained_is_tokens": round(sum(trained_tokens) / n_t, 2),
        "mean_raw_obs_tokens": round(sum(raw_tokens) / n_t, 2),
        "token_compression_ratio": round(sum(trained_tokens) / float(max(sum(raw_tokens), 1)), 4),
        "total_trained_write_s": round(total_trained_write_s, 3),
        "mean_write_s_per_task_6_obs": round(total_trained_write_s / n_t, 3),
    }
