#!/usr/bin/env python3
"""Step 4: Faithful local RX 7900 XTX ROCm MEM1 multi-turn RL (1.5B: Qwen/Qwen2.5-Coder-1.5B-Instruct).

Standardized on transformers==5.27.1 + peft.
Runs:
  1. Pre-training batched evaluation of untrained Qwen2.5-Coder-1.5B-Instruct in BOTH
     (a) unpruned full-history mode and (b) MEM1-pruned mode across 36 held-out K in {2, 4, 8} tasks.
  2. Bounded batched multi-turn GRPO + LoRA training (exact per-turn pruned-context log-prob/KL via
     PEFT disable_adapter(), <info> state_masking, outcome-only reward per Appendix A.4.1 & D.2).
  3. Post-training batched evaluation of MEM1-1.5B-LoRA across the identical 36 held-out tasks.
  4. Concrete external <IS> state-compressor evaluation on 24 held-out K=4 tasks behind the
     8-operation MEM1MemoryService adapter.

Use --dry-run for a fast 1-step local pipeline check before running the full 40-step training run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import torch
from peft import LoraConfig, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"
TOOLING_DIR = REPO_ROOT / "tooling" / "h1-h2-feasibility"
sys.path.insert(0, str(ITEM_DIR / "src"))

from mem1_env import build_mem1_dataset
from mem1_grpo import (
    evaluate_external_is_compressor,
    evaluate_mem1_by_k,
    grpo_update_step,
    rollout_batch,
    verify_unwarped_sampling_config,
)


MODEL_ID = "Qwen/Qwen2.5-Coder-1.5B-Instruct"


def read_vm_hwm_mib() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Fast 1-step pipeline verification only.")
    parser.add_argument("--model-id", default=MODEL_ID)
    parser.add_argument("--n-steps", type=int, default=40)
    parser.add_argument("--prompts-per-step", type=int, default=2)
    parser.add_argument("--group-size", type=int, default=4)
    parser.add_argument("--max-turns", type=int, default=5)
    parser.add_argument("--max-new-tokens", type=int, default=128)
    parser.add_argument("--max-new-tokens-k8", type=int, default=192)
    parser.add_argument("--eval-batch-size", type=int, default=12)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--kl-beta", type=float, default=0.02)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    os.environ["HF_HOME"] = str(TOOLING_DIR / "hf_cache")
    os.environ["TMPDIR"] = str(TOOLING_DIR / "tmp")
    import transformers

    assert transformers.__version__ == "5.27.1", f"Expected 5.27.1, got {transformers.__version__}"
    device = "cuda:0"
    torch.manual_seed(args.seed)
    random.seed(args.seed)
    torch.cuda.reset_peak_memory_stats()

    model_id = "Qwen/Qwen2.5-Coder-0.5B-Instruct" if args.dry_run else args.model_id
    print(f"=== Step 4: MEM1 Local ROCm GRPO+LoRA ({model_id}, dry_run={args.dry_run}) ===", flush=True)
    t_all = time.perf_counter()

    ds = build_mem1_dataset(
        seed=args.seed,
        n_train=400,
        n_eval_per_k=2 if args.dry_run else 12,
        eval_ks=(2, 4, 8),
    )
    train_tasks = ds["train"]
    eval_by_k = ds["eval_by_k"]
    comp_tasks = ds["compressor_k4"][:2] if args.dry_run else ds["compressor_k4"]

    # Download/load strictly into tooling/h1-h2-feasibility/hf_cache
    tok = AutoTokenizer.from_pretrained(model_id, local_files_only=args.dry_run)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    base_model = AutoModelForCausalLM.from_pretrained(
        model_id,
        dtype=torch.bfloat16,
        local_files_only=args.dry_run,
    ).to(device)

    lora_cfg = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.0,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
    )
    peft_model = get_peft_model(base_model, lora_cfg)
    resolved_sampling_cfg = verify_unwarped_sampling_config(
        peft_model, tok, max_new_tokens=args.max_new_tokens
    )
    print(f"  Verified unwarped sampling config: {resolved_sampling_cfg}", flush=True)
    trainable_params = sum(p.numel() for p in peft_model.parameters() if p.requires_grad)
    total_params = sum(p.numel() for p in peft_model.parameters())

    print("[1/4] Pre-training eval (base model, unpruned full-history vs MEM1-pruned)...", flush=True)
    with peft_model.disable_adapter():
        pre_full = evaluate_mem1_by_k(
            peft_model, tok, eval_by_k, device=device, pruned=False,
            max_new_tokens_per_turn=args.max_new_tokens,
            max_new_tokens_k8=args.max_new_tokens_k8,
            eval_batch_size=args.eval_batch_size,
        )
        pre_pruned = evaluate_mem1_by_k(
            peft_model, tok, eval_by_k, device=device, pruned=True,
            max_new_tokens_per_turn=args.max_new_tokens,
            max_new_tokens_k8=args.max_new_tokens_k8,
            eval_batch_size=args.eval_batch_size,
        )
    print(
        f"  Pre-train full_hist sub_acc={pre_full['overall_sub_accuracy']} em={pre_full['overall_exact_match']} | "
        f"MEM1-pruned sub_acc={pre_pruned['overall_sub_accuracy']} em={pre_pruned['overall_exact_match']}",
        flush=True,
    )

    n_steps = 1 if args.dry_run else args.n_steps
    print(f"[2/4] Running {n_steps} batched multi-turn GRPO+LoRA steps (P={args.prompts_per_step}, G={args.group_size})...", flush=True)
    optimizer = torch.optim.AdamW(
        [p for p in peft_model.parameters() if p.requires_grad],
        lr=args.lr,
        weight_decay=0.0,
    )
    rng = random.Random(args.seed + 11)
    train_log: list[dict[str, Any]] = []
    t_train0 = time.perf_counter()

    for step in range(1, n_steps + 1):
        t_s0 = time.perf_counter()
        step_tasks = rng.sample(train_tasks, args.prompts_per_step)
        repeated_tasks = [t for t in step_tasks for _ in range(args.group_size)]
        trajs = rollout_batch(
            peft_model,
            tok,
            repeated_tasks,
            device=device,
            pruned=True,
            max_turns=args.max_turns,
            max_new_tokens_per_turn=args.max_new_tokens,
            do_sample=True,
            temperature=1.0,
            top_p=1.0,
        )
        groups = [
            trajs[g * args.group_size : (g + 1) * args.group_size]
            for g in range(args.prompts_per_step)
        ]
        upd = grpo_update_step(
            peft_model, tok, optimizer, groups, device=device, kl_beta=args.kl_beta
        )
        upd["step"] = step
        upd["step_s"] = round(time.perf_counter() - t_s0, 3)
        train_log.append(upd)
        if step == 1 or step % 5 == 0 or step == n_steps:
            print(
                f"  step {step:02d}/{n_steps} | r={upd['mean_reward']:.3f} em={upd['exact_match']:.3f} "
                f"xml={upd['valid_xml_rate']:.3f} tok_kl={upd['mean_tokenwise_kl']:.5f} active={upd['active_trajs']} ({upd['step_s']}s)",
                flush=True,
            )
    torch.cuda.synchronize()
    train_wall_s = round(time.perf_counter() - t_train0, 2)

    print("[3/4] Post-training eval (MEM1-LoRA across K in {2, 4, 8})...", flush=True)
    post_pruned = evaluate_mem1_by_k(
        peft_model, tok, eval_by_k, device=device, pruned=True,
        max_new_tokens_per_turn=args.max_new_tokens,
        max_new_tokens_k8=args.max_new_tokens_k8,
        eval_batch_size=args.eval_batch_size,
    )
    print(
        f"  Post-train MEM1-pruned sub_acc={post_pruned['overall_sub_accuracy']} em={post_pruned['overall_exact_match']}",
        flush=True,
    )

    print(f"[4/4] External <IS> state-compressor eval ({len(comp_tasks)} K=4 tasks, 6 obs/task, w/ untrained control)...", flush=True)
    comp_eval = evaluate_external_is_compressor(
        peft_model,
        tok,
        comp_tasks,
        device=device,
        tmp_dir=TOOLING_DIR / "tmp",
        max_is_tokens=192,
    )
    print(
        f"  Compressor: no_mem={comp_eval['no_memory_sub_accuracy']} "
        f"untrained_<IS>={comp_eval['untrained_base_is_sub_accuracy']} "
        f"trained_<IS>={comp_eval['trained_mem1_is_sub_accuracy']} "
        f"raw={comp_eval['unpruned_raw_sub_accuracy']} "
        f"tok_ratio={comp_eval['token_compression_ratio']} "
        f"checks={comp_eval['contract_checks']}",
        flush=True,
    )

    if args.dry_run:
        print("Step 4 local MEM1 --dry-run PASSED!")
        return

    adapter_dir = TOOLING_DIR / "item2a_artifacts" / "mem1" / "qwen25-1.5b-grpo-lora"
    adapter_dir.mkdir(parents=True, exist_ok=True)
    peft_model.save_pretrained(str(adapter_dir))
    adapter_file = adapter_dir / "adapter_model.safetensors"
    adapter_sha256 = hashlib.sha256(adapter_file.read_bytes()).hexdigest()

    # Compute peak prompt-token reduction ratios vs unpruned full-history by K
    peak_token_ratios: dict[str, float] = {}
    for k_str in ("2", "4", "8"):
        full_pk = pre_full["by_k"][k_str]["mean_peak_prompt_tokens"]
        mem1_pk = post_pruned["by_k"][k_str]["mean_peak_prompt_tokens"]
        peak_token_ratios[f"k{k_str}_mem1_vs_full_ratio"] = round(
            mem1_pk / max(full_pk, 1.0), 4
        )

    payload = {
        "schema": "evoh.item2a.mem1_local_1.5b/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_id": model_id,
        "transformers_version": transformers.__version__,
        "device": torch.cuda.get_device_name(0),
        "total_params": total_params,
        "trainable_lora_params": trainable_params,
        "hyperparams": {
            "n_steps": n_steps,
            "prompts_per_step": args.prompts_per_step,
            "group_size": args.group_size,
            "max_turns": args.max_turns,
            "max_new_tokens_per_turn": args.max_new_tokens,
            "max_new_tokens_k8": args.max_new_tokens_k8,
            "temperature": 1.0,
            "top_p": 1.0,
            "top_k": 0,
            "repetition_penalty": 1.0,
            "resolved_sampling_config": resolved_sampling_cfg,
            "lr": args.lr,
            "kl_beta": args.kl_beta,
            "lora_r": 16,
            "rl_objective": "on_policy_single_step_grpo_with_clipped_tokenwise_schulman_kl_clamp10",
            "reward_mode": "outcome_only_strict_exact_match_no_substring_appendix_d2",
        },
        "train_wall_s": train_wall_s,
        "total_wall_s": round(time.perf_counter() - t_all, 2),
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 4),
        "peak_host_ram_vmhwm_mib": read_vm_hwm_mib(),
        "adapter_artifact": {
            "dir": str(adapter_dir),
            "safetensors_path": str(adapter_file),
            "safetensors_bytes": adapter_file.stat().st_size,
            "sha256": adapter_sha256,
        },
        "pre_training_full_history": pre_full,
        "pre_training_mem1_pruned": pre_pruned,
        "post_training_mem1_pruned": post_pruned,
        "accuracy_delta_vs_untrained_pruned": round(
            post_pruned["overall_sub_accuracy"] - pre_pruned["overall_sub_accuracy"], 4
        ),
        "peak_prompt_token_ratios": peak_token_ratios,
        "external_is_compressor_eval": comp_eval,
        "training_curve": train_log,
    }
    out_path = ITEM_DIR / "data" / "mem1-1.5b-local.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved Step 4 results -> {out_path} ({payload['total_wall_s']}s)", flush=True)


if __name__ == "__main__":
    main()
