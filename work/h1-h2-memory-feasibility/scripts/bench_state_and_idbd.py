#!/usr/bin/env python3
"""Step 4.4: Family 2 (Metis-4B native state), Family 3 (MEM1 <IS> overhead), and Family 4 (NetworkIDBD + Continual Backprop) probes on local WSL2 ROCm."""
from __future__ import annotations

import gc
import json
import math
import os
import time
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer


def read_vm_hwm_mb() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def probe_metis_4b() -> dict:
    """Live local ROCm probe of IAAR-Shanghai/Metis-4B native dynamic memory state."""
    repo_id = "IAAR-Shanghai/Metis-4B"
    device = "cuda:0"
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()

    rec: dict = {
        "repo_id": repo_id,
        "family": "2_native_dynamic_state",
        "license_note": "Weights: Apache-2.0; MemTensor/Metis repo code: PolyForm Noncommercial 1.0.0",
        "size_note": "4.97B total params (Qwen3.5-4B text backbone + 80 Metis block tensors); slightly exceeds strict 4.0B cap and exceeds <=1B ideal.",
    }
    try:
        # Record transformers 5.27.1 vs Metis's pinned transformers==5.4.0 API drift:
        # Qwen3_5ModelOutputWithPast was unified into BaseModelOutputWithPast in newer transformers 5.x.
        import transformers.models.qwen3_5.modeling_qwen3_5 as _q35_mod
        shim_applied = False
        if not hasattr(_q35_mod, "Qwen3_5ModelOutputWithPast"):
            _q35_mod.Qwen3_5ModelOutputWithPast = _q35_mod.BaseModelOutputWithPast
            shim_applied = True
        rec["transformers_5_27_compat_shim"] = (
            "Aliased transformers.models.qwen3_5.modeling_qwen3_5.Qwen3_5ModelOutputWithPast = BaseModelOutputWithPast "
            "(upstream Metis environment.yml pins transformers==5.4.0; bare transformers 5.27.1 raises ImportError)."
            if shim_applied
            else "none_needed"
        )

        t0 = time.perf_counter()
        tok = AutoTokenizer.from_pretrained(repo_id, trust_remote_code=True)
        if tok.pad_token_id is None:
            tok.pad_token = tok.eos_token
        model = AutoModelForCausalLM.from_pretrained(
            repo_id,
            dtype=torch.bfloat16,
            low_cpu_mem_usage=True,
            trust_remote_code=True,
        ).to(device)
        model.eval()
        torch.cuda.synchronize()
        load_s = time.perf_counter() - t0
        n_params = sum(p.numel() for p in model.parameters())
        vram_loaded = torch.cuda.memory_allocated() / (1024**3)

        # Reset native memory state
        t_reset0 = time.perf_counter()
        model.reset()
        torch.cuda.synchronize()
        reset_s = time.perf_counter() - t_reset0

        # Commit a synthetic fact turn via forward pass (gradient-free, weights frozen)
        fact_msgs = [
            {"role": "user", "content": "Please remember that the synthetic repository launch token is ORION-7391."},
            {"role": "assistant", "content": "Understood, I will remember that the synthetic repository launch token is ORION-7391."},
        ]
        try:
            fact_text = tok.apply_chat_template(fact_msgs, tokenize=False, add_generation_prompt=False, enable_thinking=False)
        except TypeError:
            fact_text = tok.apply_chat_template(fact_msgs, tokenize=False, add_generation_prompt=False)
        fact_ids = tok.encode(fact_text, add_special_tokens=False, return_tensors="pt").to(device)
        fact_mask = torch.ones_like(fact_ids, device=device)

        t_commit0 = time.perf_counter()
        with torch.no_grad():
            _ = model(input_ids=fact_ids, attention_mask=fact_mask, commit_memory=True, use_cache=False, logits_to_keep=1)
        torch.cuda.synchronize()
        commit_s = time.perf_counter() - t_commit0

        # Inspect internal local_memory state tensors and measure snapshot/restore cost
        state_tensors: dict[str, torch.Tensor] = {}
        metis_blocks = getattr(getattr(model, "model", model), "metis_blocks", [])
        active_mem_layers = 0
        for idx, blk in enumerate(metis_blocks):
            lm = getattr(blk, "local_memory", None)
            if lm is None:
                continue
            found_any = False
            for attr in ("_state", "_key_state", "state", "memory_state"):
                val = getattr(lm, attr, None)
                if isinstance(val, torch.Tensor):
                    state_tensors[f"layer_{idx}.{attr}"] = val.detach().clone().cpu()
                    found_any = True
            if found_any:
                active_mem_layers += 1

        snap_path = Path("tooling/h1-h2-feasibility/tmp/metis_state_snapshot.pt")
        t_snap0 = time.perf_counter()
        torch.save(state_tensors, snap_path)
        snap_save_s = time.perf_counter() - t_snap0
        snap_bytes = snap_path.stat().st_size if snap_path.exists() else 0
        raw_tensor_bytes = sum(t.numel() * t.element_size() for t in state_tensors.values())

        # Query WITHOUT replaying the fact text
        q_msgs = [{"role": "user", "content": "What synthetic repository launch token did I ask you to remember?"}]
        try:
            q_text = tok.apply_chat_template(q_msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False)
        except TypeError:
            q_text = tok.apply_chat_template(q_msgs, tokenize=False, add_generation_prompt=True)
        q_ids = tok.encode(q_text, add_special_tokens=False, return_tensors="pt").to(device)
        q_mask = torch.ones_like(q_ids, device=device)

        t_query0 = time.perf_counter()
        with torch.no_grad():
            gen = model.generate(
                input_ids=q_ids,
                attention_mask=q_mask,
                max_new_tokens=32,
                do_sample=False,
                pad_token_id=tok.pad_token_id,
                eos_token_id=tok.eos_token_id,
            )
        torch.cuda.synchronize()
        query_s = time.perf_counter() - t_query0
        answer_with_mem = tok.decode(gen[0, q_ids.shape[1] :], skip_special_tokens=True).strip()

        # Verify reset clears memory & restore brings it back
        model.reset()
        with torch.no_grad():
            gen_reset = model.generate(
                input_ids=q_ids,
                attention_mask=q_mask,
                max_new_tokens=32,
                do_sample=False,
                pad_token_id=tok.pad_token_id,
                eos_token_id=tok.eos_token_id,
            )
        answer_after_reset = tok.decode(gen_reset[0, q_ids.shape[1] :], skip_special_tokens=True).strip()

        t_rest0 = time.perf_counter()
        loaded_state = torch.load(snap_path, map_location=device, weights_only=True)
        for key, tensor in loaded_state.items():
            layer_str, attr = key.split(".", 1)
            layer_idx = int(layer_str.split("_")[1])
            setattr(metis_blocks[layer_idx].local_memory, attr, tensor.to(device))
        torch.cuda.synchronize()
        snap_restore_s = time.perf_counter() - t_rest0

        with torch.no_grad():
            gen_restored = model.generate(
                input_ids=q_ids,
                attention_mask=q_mask,
                max_new_tokens=32,
                do_sample=False,
                pad_token_id=tok.pad_token_id,
                eos_token_id=tok.eos_token_id,
            )
        answer_after_restore = tok.decode(gen_restored[0, q_ids.shape[1] :], skip_special_tokens=True).strip()

        snap_path.unlink(missing_ok=True)
        rec.update({
            "status": "ok",
            "param_count": n_params,
            "param_count_b": round(n_params / 1e9, 3),
            "load_s": round(load_s, 3),
            "vram_after_load_gib": round(vram_loaded, 3),
            "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 3),
            "peak_host_ram_vmhwm_mib": read_vm_hwm_mb(),
            "reset_s": round(reset_s, 5),
            "commit_tokens": int(fact_ids.shape[1]),
            "commit_forward_s": round(commit_s, 4),
            "query_generate_s": round(query_s, 4),
            "active_metis_memory_layers": active_mem_layers,
            "state_tensor_count": len(state_tensors),
            "state_tensor_shapes_sample": {k: list(v.shape) for k, v in list(state_tensors.items())[:4]},
            "state_raw_mib": round(raw_tensor_bytes / (1024**2), 3),
            "state_snapshot_disk_mib": round(snap_bytes / (1024**2), 3),
            "snapshot_save_s": round(snap_save_s, 4),
            "snapshot_restore_s": round(snap_restore_s, 4),
            "mechanical_sanity_check_not_h2_efficacy": {
                "planted_token": "ORION-7391",
                "recalled_after_commit": "ORION-7391" in answer_with_mem,
                "absent_after_reset": "ORION-7391" not in answer_after_reset,
                "recalled_after_restore": "ORION-7391" in answer_after_restore,
                "answer_with_mem": answer_with_mem[:120],
                "answer_after_reset": answer_after_reset[:120],
                "answer_after_restore": answer_after_restore[:120],
            },
        })
        del model, tok
    except Exception as exc:
        rec["status"] = "error"
        rec["error"] = repr(exc)[:1200]
        rec["peak_vram_allocated_gib"] = round(torch.cuda.max_memory_allocated() / (1024**3), 3)
        rec["peak_host_ram_vmhwm_mib"] = read_vm_hwm_mb()

    gc.collect()
    torch.cuda.empty_cache()
    return rec


def probe_mem1_compact_state_overhead() -> dict:
    """Family 3 (MEM1): Measure turn-by-turn compact <IS> state overhead on a <=1B model (proxy; RL training gap documented)."""
    repo_id = "Qwen/Qwen3-0.6B"
    device = "cuda:0"
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()

    tok = AutoTokenizer.from_pretrained(repo_id)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(repo_id, dtype=torch.bfloat16, low_cpu_mem_usage=True).to(device)
    model.eval()

    is_state = "<IS>Repo: gson-fork. Known rules: none yet.</IS>"
    full_hist = ""
    turns_compact = []
    turns_full = []
    for t in range(1, 9):
        obs = (
            f"Turn {t} observation: File JsonReader_{t}.java failed test_strict_zero_{t} "
            f"because leading zero check triggered at line {100 + t * 7}; patch added guard_flag_{t}=True. "
        ) * 3
        prompt_c = f"{is_state}\nNew observation: {obs}\nUpdate compact <IS> state (<=80 words):"
        ids_c = tok(prompt_c, return_tensors="pt").to(device)
        t0 = time.perf_counter()
        with torch.no_grad():
            out_c = model.generate(**ids_c, max_new_tokens=64, do_sample=False, pad_token_id=tok.pad_token_id)
        torch.cuda.synchronize()
        dt_c = time.perf_counter() - t0
        new_is = tok.decode(out_c[0, ids_c["input_ids"].shape[1] :], skip_special_tokens=True).strip()
        is_state = f"<IS>{new_is[:320]}</IS>"
        turns_compact.append({"turn": t, "input_tokens": int(ids_c["input_ids"].shape[1]), "latency_s": round(dt_c, 4)})

        full_hist += f"\n{obs}"
        prompt_f = f"History:{full_hist}\nSummarize current status:"
        ids_f = tok(prompt_f, return_tensors="pt").to(device)
        t1 = time.perf_counter()
        with torch.no_grad():
            _ = model.generate(**ids_f, max_new_tokens=64, do_sample=False, pad_token_id=tok.pad_token_id)
        torch.cuda.synchronize()
        dt_f = time.perf_counter() - t1
        turns_full.append({"turn": t, "input_tokens": int(ids_f["input_ids"].shape[1]), "latency_s": round(dt_f, 4)})

    rec = {
        "family": "3_compact_context_state",
        "status": "ok_overhead_proxy",
        "base_model_used": repo_id,
        "released_checkpoint_note": (
            "Official MEM1 checkpoint (Mem-Lab/Qwen2.5-7B-RL-RAG-Q2-EM-Release) is 7.6B FP32 (30.48 GB), "
            "exceeding the <=4B memory-model cap; RL updater training requires veRL PPO + flash-attn on Cloud CUDA."
        ),
        "compact_state_turns": turns_compact,
        "full_history_turns": turns_full,
        "turn8_input_token_ratio_compact_vs_full": round(
            turns_compact[-1]["input_tokens"] / max(turns_full[-1]["input_tokens"], 1), 3
        ),
        "mean_compact_update_s": round(sum(x["latency_s"] for x in turns_compact) / len(turns_compact), 4),
        "peak_vram_allocated_gib": round(torch.cuda.max_memory_allocated() / (1024**3), 3),
        "peak_host_ram_vmhwm_mib": read_vm_hwm_mb(),
    }
    del model, tok
    gc.collect()
    torch.cuda.empty_cache()
    return rec


class MemoryAdapterHead(nn.Module):
    """Lightweight 2-layer memory adapter head (~262K params) matching LoRA rank-16 per-layer scale."""

    def __init__(self, d_in: int = 256, d_hid: int = 512, d_out: int = 256) -> None:
        super().__init__()
        self.fc1 = nn.Linear(d_in, d_hid, bias=False)
        self.fc2 = nn.Linear(d_hid, d_out, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = F.relu(self.fc1(x))
        return self.fc2(h), h


def probe_networkidbd_and_cbp() -> dict:
    """Family 4: Standalone PyTorch NetworkIDBD (meta step-size) + Dohare Continual Backprop mechanical probe."""
    device = "cuda:0"
    torch.manual_seed(42)
    d_in, d_hid, d_out = 256, 512, 256
    n_steps = 600
    shift_every = 200

    # Synthetic non-stationary stream: 32 signal features + 224 noisy distractors; target linear map shifts every 200 steps
    regimes = [torch.randn(32, d_out, device=device) / math.sqrt(32) for _ in range(3)]
    xs = torch.randn(n_steps, 1, d_in, device=device) * 0.5
    ys = []
    for t in range(n_steps):
        w_true = regimes[t // shift_every]
        y_clean = xs[t, :, :32] @ w_true
        ys.append(y_clean + 0.05 * torch.randn_like(y_clean))
    ys_t = torch.stack(ys, dim=0)  # [n_steps, 1, d_out]

    def run_variant(mode: str) -> dict:
        torch.manual_seed(123)
        net = MemoryAdapterHead(d_in, d_hid, d_out).to(device)
        param_bytes = sum(p.numel() * p.element_size() for p in net.parameters())
        params = list(net.parameters())

        opt = None
        if mode == "sgd":
            opt = torch.optim.SGD(params, lr=0.05)
            state_bytes = 0
        elif mode == "adamw":
            opt = torch.optim.AdamW(params, lr=3e-3, weight_decay=1e-4)
            state_bytes = param_bytes * 2  # m, v
        else:
            # NetworkIDBD-style per-parameter log step-size beta_i + sensitivity trace h_i
            betas = [torch.full_like(p, math.log(0.02)) for p in params]
            h_traces = [torch.zeros_like(p) for p in params]
            meta_lr = 50.0  # scaled to O(1/d_out) MSE gradient magnitude for mechanical adaptation check
            beta_min, beta_max = math.log(1e-5), math.log(0.25)
            state_bytes = param_bytes * 2
            # Dohare continual-backprop utility & age trackers on hidden units (only when cbp enabled)
            use_cbp = mode == "networkidbd_cbp"
            if use_cbp:
                unit_util = torch.zeros(d_hid, device=device)
                unit_age = torch.zeros(d_hid, device=device)
                repl_accum = 0.0
                repl_count = 0
                state_bytes += (unit_util.numel() + unit_age.numel()) * 4

        losses = []
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        for t in range(n_steps):
            x, y = xs[t], ys_t[t]
            pred, h_act = net(x)
            loss = F.mse_loss(pred, y)
            losses.append(float(loss.item()))

            if mode in ("sgd", "adamw"):
                opt.zero_grad()
                loss.backward()
                opt.step()
            else:
                net.zero_grad()
                loss.backward()
                with torch.no_grad():
                    for idx, p in enumerate(params):
                        g = p.grad
                        if g is None:
                            continue
                        # Meta-update log step-size beta using alignment between current grad and eligibility trace h
                        # (-g * h > 0 when previous step direction aligned with current descent direction)
                        betas[idx].add_(-meta_lr * (g * h_traces[idx])).clamp_(beta_min, beta_max)
                        alpha = torch.exp(betas[idx])
                        p.add_(-alpha * g)
                        # Decaying sensitivity trace update (bounded for stability)
                        decay = torch.clamp(1.0 - alpha * (g * g), min=0.0, max=0.99)
                        h_traces[idx].mul_(decay).add_(-alpha * g)

                    if mode == "networkidbd_cbp":
                        out_w_norm = net.fc2.weight.abs().sum(dim=0)
                        inst_u = h_act.abs().squeeze(0) * out_w_norm
                        unit_util.mul_(0.99).add_(0.01 * inst_u)
                        unit_age.add_(1.0)
                        mature = unit_age > 50
                        n_mat = int(mature.sum().item())
                        repl_accum += n_mat * 0.002
                        if repl_accum >= 1.0 and n_mat > 0:
                            masked_u = torch.where(mature, unit_util, torch.tensor(float("inf"), device=device))
                            r_idx = int(torch.argmin(masked_u).item())
                            bound = 1.0 / math.sqrt(d_in)
                            net.fc1.weight[r_idx].uniform_(-bound, bound)
                            net.fc2.weight[:, r_idx].zero_()
                            betas[0][r_idx].fill_(math.log(0.02))
                            betas[1][:, r_idx].fill_(math.log(0.02))
                            h_traces[0][r_idx].zero_()
                            h_traces[1][:, r_idx].zero_()
                            unit_util[r_idx] = 0.0
                            unit_age[r_idx] = 0.0
                            repl_accum -= 1.0
                            repl_count += 1
        torch.cuda.synchronize()
        dt = time.perf_counter() - t0

        # Measure per-regime tail MSE (last 50 steps of each 200-step regime)
        regime_tail_mse = [
            round(sum(losses[r * shift_every + 150 : (r + 1) * shift_every]) / 50.0, 5) for r in range(3)
        ]
        res = {
            "mode": mode,
            "param_count": sum(p.numel() for p in params),
            "param_mib": round(param_bytes / (1024**2), 3),
            "optimizer_state_mib": round(state_bytes / (1024**2), 3),
            "state_overhead_multiplier": round(state_bytes / max(param_bytes, 1), 2),
            "total_steps": n_steps,
            "wall_s": round(dt, 4),
            "ms_per_step": round(dt * 1000.0 / n_steps, 3),
            "regime_tail_mse": regime_tail_mse,
        }
        if mode in ("networkidbd", "networkidbd_cbp"):
            # Check whether NetworkIDBD assigned higher mean step-size to signal cols (0:32) vs noise cols (32:256)
            alpha_fc1 = torch.exp(betas[0])
            res["mean_alpha_signal_cols"] = round(float(alpha_fc1[:, :32].mean().item()), 5)
            res["mean_alpha_noise_cols"] = round(float(alpha_fc1[:, 32:].mean().item()), 5)
            res["signal_to_noise_alpha_ratio"] = round(
                res["mean_alpha_signal_cols"] / max(res["mean_alpha_noise_cols"], 1e-9), 3
            )
        if mode == "networkidbd_cbp":
            res["cbp_units_reinitialized"] = repl_count
        return res

    variants = [run_variant(m) for m in ("sgd", "adamw", "networkidbd", "networkidbd_cbp")]
    return {
        "family": "4_online_continual_plasticity",
        "status": "ok_mechanical_probe",
        "note": (
            "Standalone pure-PyTorch IDBD-family meta-step-size + Dohare continual-backprop probe on a 262K-param adapter head "
            "(Oak Lab has not published official NetworkIDBD equations/code). Mechanical overhead & shift-tracking probe only, not H1/H2 agent efficacy."
        ),
        "variants": variants,
        "peak_host_ram_vmhwm_mib": read_vm_hwm_mb(),
    }


def main() -> None:
    out_path = Path("work/h1-h2-memory-feasibility/data/benchmarks/state-and-idbd.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print("=== Probing Family 2: IAAR-Shanghai/Metis-4B on local ROCm ===", flush=True)
    metis_res = probe_metis_4b()
    print(json.dumps(metis_res, indent=2), flush=True)

    print("=== Probing Family 3: MEM1 compact <IS> state overhead ===", flush=True)
    mem1_res = probe_mem1_compact_state_overhead()
    print(json.dumps(mem1_res, indent=2), flush=True)

    print("=== Probing Family 4: NetworkIDBD + Continual Backprop ===", flush=True)
    idbd_res = probe_networkidbd_and_cbp()
    print(json.dumps(idbd_res, indent=2), flush=True)

    payload = {
        "schema": "evoh.h1_h2_state_and_idbd_bench/v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "device": "AMD Radeon RX 7900 XTX (gfx1100, WSL2 ROCm 10.2.0)",
        "metis_native_state": metis_res,
        "mem1_compact_state": mem1_res,
        "networkidbd_continual": idbd_res,
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
