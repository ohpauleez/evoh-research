#!/usr/bin/env python3
"""Step 5: Faithful 4B MEM1 multi-turn RL remote entrypoint for RunPod CUDA (Qwen/Qwen3-4B).

Hardened after cross-model adversarial review:
  - Uses exact stored rollout token IDs + TagStoppingCriteria (zero decode/re-encode mismatch).
  - Exact tokenwise Schulman KL `mean_k(exp(d_k) - d_k - 1)` applied across all trajectories.
  - On-policy unmodified sampling (temperature=1.0, top_p=1.0) matching differentiated policy.
  - Strict exact-match `p == g` outcome-only reward (zero substring matching, zero format penalty).
  - Harder K in {3, 4} training mix (max_turns=6) to maximize non-zero group advantage density.
  - Adaptive eval output caps (128 tok/turn for K<=4, 192 tok/turn for K=8) + per-task records.
  - External <IS> compressor eval with untrained-base compressor control over 6 obs/task (4 target + 2 distractors).
  - Explicit use_kernels=False for transformers==5.27.1 CUDA compatibility without untrusted hub kernels.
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


SCRIPT_DIR = Path(__file__).resolve().parent
for candidate in (SCRIPT_DIR, SCRIPT_DIR.parent / "src"):
    if (candidate / "mem1_env.py").exists():
        sys.path.insert(0, str(candidate))
        break

from mem1_env import build_mem1_dataset
from mem1_grpo import (
    evaluate_external_is_compressor,
    evaluate_mem1_by_k,
    grpo_update_step,
    rollout_batch,
    verify_unwarped_sampling_config,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Local 1-step dry-run on cached 0.5B.")
    parser.add_argument("--model-id", default="Qwen/Qwen3-4B")
    parser.add_argument("--output-dir", type=Path, default=Path("/workspace/outputs"))
    parser.add_argument("--n-steps", type=int, default=40)
    parser.add_argument("--prompts-per-step", type=int, default=4)
    parser.add_argument("--group-size", type=int, default=4)
    parser.add_argument("--max-turns", type=int, default=6)
    parser.add_argument("--max-new-tokens", type=int, default=128)
    parser.add_argument("--max-new-tokens-k8", type=int, default=192)
    parser.add_argument("--eval-batch-size", type=int, default=12)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--kl-beta", type=float, default=0.02)
    parser.add_argument("--max-wall-s", type=int, default=4800)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    if args.dry_run:
        repo_root = SCRIPT_DIR.parents[2]
        tooling_dir = repo_root / "tooling" / "h1-h2-feasibility"
        os.environ["HF_HOME"] = str(tooling_dir / "hf_cache")
        os.environ["TMPDIR"] = str(tooling_dir / "tmp")
        model_id = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
        tmp_dir = tooling_dir / "tmp"
        local_only = True
    else:
        os.environ.setdefault("HF_HOME", "/workspace/hf-cache")
        os.environ.setdefault("TMPDIR", "/workspace/tmp")
        os.environ.setdefault("USE_HUB_KERNELS", "0")
        Path(os.environ["HF_HOME"]).mkdir(parents=True, exist_ok=True)
        Path(os.environ["TMPDIR"]).mkdir(parents=True, exist_ok=True)
        model_id = args.model_id
        tmp_dir = Path(os.environ["TMPDIR"])
        local_only = False

    import transformers

    assert transformers.__version__ == "5.27.1", f"Expected transformers==5.27.1, got {transformers.__version__}"
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(args.seed)
    random.seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()

    t_all = time.perf_counter()
    print(f"=== Step 5 (Re-Qualified): MEM1 4B Remote ({model_id}, device={device}, dry_run={args.dry_run}) ===", flush=True)

    # Train 4B on harder K in {3, 4} tasks to avoid K=2 ceiling saturation
    ds = build_mem1_dataset(
        seed=args.seed,
        n_train=400,
        n_eval_per_k=2 if args.dry_run else 12,
        eval_ks=(2, 4, 8),
        train_ks=(3, 4),
    )
    train_tasks = ds["train"]
    eval_by_k = ds["eval_by_k"]
    comp_tasks = ds["compressor_k4"][:2] if args.dry_run else ds["compressor_k4"]

    tok = AutoTokenizer.from_pretrained(model_id, local_files_only=local_only)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    base_model = AutoModelForCausalLM.from_pretrained(
        model_id,
        dtype=torch.bfloat16,
        local_files_only=local_only,
        use_kernels=False,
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

    print("[1/4] Pre-training eval (base model, unpruned full-history vs MEM1-pruned, strict p==g EM)...", flush=True)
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
    prompts_per_step = 2 if args.dry_run else args.prompts_per_step
    print(
        f"[2/4] Running up to {n_steps} on-policy GRPO+LoRA steps (K in {{3,4}}, P={prompts_per_step}, G={args.group_size}, exact tokenwise KL)...",
        flush=True,
    )
    optimizer = torch.optim.AdamW(
        [p for p in peft_model.parameters() if p.requires_grad],
        lr=args.lr,
        weight_decay=0.0,
    )
    rng = random.Random(args.seed + 11)
    train_log: list[dict[str, Any]] = []
    t_train0 = time.perf_counter()
    stopped_by_wall_guard = False

    for step in range(1, n_steps + 1):
        if not args.dry_run and (time.perf_counter() - t_all) >= args.max_wall_s:
            print(f"  Wall-clock guard reached ({args.max_wall_s}s) at step {step}; finishing cleanly.", flush=True)
            stopped_by_wall_guard = True
            break
        t_s0 = time.perf_counter()
        step_tasks = rng.sample(train_tasks, prompts_per_step)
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
            for g in range(prompts_per_step)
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

    if torch.cuda.is_available():
        torch.cuda.synchronize()
    train_wall_s = round(time.perf_counter() - t_train0, 2)

    print("[3/4] Post-training eval (MEM1-LoRA across K in {2, 4, 8}, strict p==g EM)...", flush=True)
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
        tmp_dir=tmp_dir,
        max_is_tokens=192,
    )
    print(
        f"  Compressor: no_mem={comp_eval['no_memory_sub_accuracy']} "
        f"untrained_<IS>={comp_eval['untrained_base_is_sub_accuracy']} "
        f"trained_<IS>={comp_eval['trained_mem1_is_sub_accuracy']} "
        f"raw={comp_eval['unpruned_raw_sub_accuracy']} "
        f"tok_ratio={comp_eval['token_compression_ratio']}",
        flush=True,
    )

    if args.dry_run:
        print("Step 5 run_mem1_4b_remote.py --dry-run PASSED! (0 extra downloads, /workspace untouched)")
        return

    args.output_dir.mkdir(parents=True, exist_ok=True)
    adapter_dir = args.output_dir / "qwen3-4b-runpod-lora"
    adapter_dir.mkdir(parents=True, exist_ok=True)
    peft_model.save_pretrained(str(adapter_dir))
    adapter_file = adapter_dir / "adapter_model.safetensors"
    adapter_sha256 = hashlib.sha256(adapter_file.read_bytes()).hexdigest()

    peak_token_ratios: dict[str, float] = {}
    for k_str in ("2", "4", "8"):
        full_pk = pre_full["by_k"][k_str]["mean_peak_prompt_tokens"]
        mem1_pk = post_pruned["by_k"][k_str]["mean_peak_prompt_tokens"]
        peak_token_ratios[f"k{k_str}_mem1_vs_full_ratio"] = round(
            mem1_pk / max(full_pk, 1.0), 4
        )

    payload = {
        "schema": "evoh.item2a.mem1_runpod_4b/v2",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_id": model_id,
        "enable_thinking": False,
        "transformers_version": transformers.__version__,
        "device": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
        "total_params": total_params,
        "trainable_lora_params": trainable_params,
        "hyperparams": {
            "train_ks": [3, 4],
            "n_steps_target": n_steps,
            "n_steps_completed": len(train_log),
            "active_steps_count": sum(1 for r in train_log if r["active_trajs"] > 0),
            "stopped_by_wall_guard": stopped_by_wall_guard,
            "prompts_per_step": prompts_per_step,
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
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 4) if torch.cuda.is_available() else 0.0,
        "adapter_artifact": {
            "remote_dir": str(adapter_dir),
            "remote_safetensors_path": str(adapter_file),
            "safetensors_bytes": adapter_file.stat().st_size,
            "sha256": adapter_sha256,
        },
        "pre_training_full_history": pre_full,
        "pre_training_mem1_pruned": pre_pruned,
        "post_training_mem1_pruned": post_pruned,
        "accuracy_delta_vs_untrained_pruned": round(
            post_pruned["overall_sub_accuracy"] - pre_pruned["overall_sub_accuracy"], 4
        ),
        "em_delta_vs_untrained_pruned": round(
            post_pruned["overall_exact_match"] - pre_pruned["overall_exact_match"], 4
        ),
        "peak_prompt_token_ratios": peak_token_ratios,
        "external_is_compressor_eval": comp_eval,
        "training_curve": train_log,
    }
    out_path = args.output_dir / "mem1-4b-runpod.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"DONE -> {out_path} (sha256={adapter_sha256})", flush=True)


if __name__ == "__main__":
    main()
