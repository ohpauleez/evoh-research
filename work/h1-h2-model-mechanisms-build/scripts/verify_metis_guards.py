#!/usr/bin/env python3
"""Verify all 9 hardened Metis-4B state-isolation, atomicity & lifecycle guards on transformers==5.27.1.

Directly exercises every Metis hazard raised across both adversarial reviews:
  1. Singleton committed state survives a batched (B=2) eval_frozen query via read-only broadcast
     without zeroing or mutating `_state` / `_key_state` (exact bit-for-bit tensor identity).
  2. Batched (B=2) query produces exact same recall ("ORION-7391") for both items in the batch.
  3. `generate(..., commit_memory=True)` raises ValueError.
  4. Wrong-shape snapshot raises ValueError and leaves live state bit-identical.
  5. Partial-key snapshot (`layer_3._key_state` alone, missing paired `_state` and other 7 layers)
     raises ValueError and leaves live state bit-identical.
  6. Mismatched-batch snapshot (canonical 16 keys with B=1 on `_state` and B=2 on `_key_state`)
     raises ValueError and leaves live state bit-identical.
  7. Conversion-failure staging atomicity: canonical 16-key payload containing a `meta` tensor
     fails during `.to(...)` staging BEFORE touching live memory, leaving live state bit-identical.
  8. Multi-batch (B=2) committed state rejects a mismatched batch-size (B=3) read with RuntimeError
     instead of silently wiping memory.
  9. `.train(True)` / `.eval()` propagates to non-submodule `backbone_decoder` wrappers AND `_apply()`
     moves live `_state` / `_key_state` tensors across `.to(torch.float16)` -> `.to(torch.bfloat16)`
     while preserving exact recall ("ORION-7391").
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import torch

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"
TOOLING_DIR = REPO_ROOT / "tooling" / "h1-h2-feasibility"
sys.path.insert(0, str(ITEM_DIR / "src"))

from metis_tf527 import load_metis_tf527


def _states_equal(model, expected: dict[int, tuple[torch.Tensor, torch.Tensor]]) -> bool:
    return all(
        torch.equal(model.model.metis_blocks[i].local_memory._state, st)
        and torch.equal(model.model.metis_blocks[i].local_memory._key_state, ks)
        for i, (st, ks) in expected.items()
    )


def main() -> None:
    os.environ["HF_HOME"] = str(TOOLING_DIR / "hf_cache")
    os.environ["TMPDIR"] = str(TOOLING_DIR / "tmp")
    os.environ["HF_HUB_OFFLINE"] = "1"
    device = "cuda:0"

    model, tok, _ = load_metis_tf527(device=device, dtype=torch.bfloat16, local_files_only=True)
    model.reset()
    model.set_mode("adapt")

    fact_text = tok.apply_chat_template(
        [
            {"role": "user", "content": "Please remember that the synthetic repository launch token is ORION-7391."},
            {"role": "assistant", "content": "Understood, I will remember that the synthetic repository launch token is ORION-7391."},
        ],
        tokenize=False, add_generation_prompt=False, enable_thinking=False,
    )
    q_text = tok.apply_chat_template(
        [{"role": "user", "content": "What synthetic repository launch token did I ask you to remember?"}],
        tokenize=False, add_generation_prompt=True, enable_thinking=False,
    )
    f_ids = tok.encode(fact_text, add_special_tokens=False, return_tensors="pt").to(device)
    q_ids = tok.encode(q_text, add_special_tokens=False, return_tensors="pt").to(device)

    model.commit_turn(f_ids)
    before_states = {
        i: (blk.local_memory._state.detach().clone(), blk.local_memory._key_state.detach().clone())
        for i, blk in enumerate(model.model.metis_blocks)
        if blk.local_memory is not None
    }

    # 1 & 2. Batched B=2 eval_frozen query on singleton committed state
    model.set_mode("eval_frozen")
    q_b2 = q_ids.repeat(2, 1)
    m_b2 = torch.ones_like(q_b2)
    with torch.no_grad():
        gen_b2 = model.generate(
            input_ids=q_b2,
            attention_mask=m_b2,
            max_new_tokens=20,
            do_sample=False,
            pad_token_id=tok.pad_token_id,
            eos_token_id=tok.eos_token_id,
        )
    ans0 = tok.decode(gen_b2[0, q_ids.shape[1] :], skip_special_tokens=True).strip()
    ans1 = tok.decode(gen_b2[1, q_ids.shape[1] :], skip_special_tokens=True).strip()
    state_intact_after_b2 = _states_equal(model, before_states)

    # 3. generate(commit_memory=True) raises ValueError
    gen_commit_blocked = False
    try:
        model.generate(input_ids=q_ids, attention_mask=torch.ones_like(q_ids), max_new_tokens=4, commit_memory=True)
    except ValueError:
        gen_commit_blocked = True

    # Build canonical 16-key CPU payload helper for restore atomicity tests
    canonical_cpu = {}
    for i, (st, ks) in before_states.items():
        canonical_cpu[f"layer_{i}._state"] = torch.zeros_like(st, device="cpu")
        canonical_cpu[f"layer_{i}._key_state"] = torch.zeros_like(ks, device="cpu")

    # 4. Bad-shape snapshot raises ValueError & leaves live state intact
    bad_shape_snap = TOOLING_DIR / "tmp" / "metis_bad_shape_test.pt"
    bad_shape_payload = dict(canonical_cpu)
    bad_shape_payload["layer_3._state"] = torch.zeros((1, 16, 16))
    torch.save(bad_shape_payload, bad_shape_snap)
    bad_shape_rejected = False
    try:
        model.restore_state(bad_shape_snap)
    except ValueError:
        bad_shape_rejected = True
    bad_shape_snap.unlink(missing_ok=True)
    state_intact_after_bad_shape = _states_equal(model, before_states)

    # 5. Partial-key snapshot (single _key_state without paired _state / other layers) rejected
    partial_snap = TOOLING_DIR / "tmp" / "metis_partial_snap_test.pt"
    torch.save({"layer_3._key_state": canonical_cpu["layer_3._key_state"]}, partial_snap)
    partial_snap_rejected = False
    try:
        model.restore_state(partial_snap)
    except ValueError:
        partial_snap_rejected = True
    partial_snap.unlink(missing_ok=True)
    state_intact_after_partial_snap = _states_equal(model, before_states)

    # 6. Mismatched batch size inside canonical 16-key snapshot rejected
    mismatch_b_snap = TOOLING_DIR / "tmp" / "metis_mismatch_batch_snap_test.pt"
    mismatch_b_payload = dict(canonical_cpu)
    mismatch_b_payload["layer_3._key_state"] = canonical_cpu["layer_3._key_state"].repeat(2, 1, 1)
    torch.save(mismatch_b_payload, mismatch_b_snap)
    mismatch_b_rejected = False
    try:
        model.restore_state(mismatch_b_snap)
    except ValueError:
        mismatch_b_rejected = True
    mismatch_b_snap.unlink(missing_ok=True)
    state_intact_after_mismatch_b = _states_equal(model, before_states)

    # 7. Conversion-failure staging atomicity: meta tensor in canonical 16-key payload
    meta_payload = dict(canonical_cpu)
    st_shape = canonical_cpu["layer_31._state"].shape
    meta_payload["layer_31._state"] = torch.empty(st_shape, device="meta", dtype=torch.bfloat16)
    meta_conversion_rejected = False
    try:
        model.restore_state_dict(meta_payload)
    except NotImplementedError:
        meta_conversion_rejected = True
    state_intact_after_meta_failure = _states_equal(model, before_states)

    # 8. Live _apply() test: cast model dtype BF16 -> FP16 -> BF16 while committed state is live
    model.to(dtype=torch.float16)
    all_states_fp16 = all(
        blk.local_memory._state.dtype == torch.float16 and blk.local_memory._key_state.dtype == torch.float16
        for blk in model.model.metis_blocks
        if blk.local_memory is not None
    )
    model.to(dtype=torch.bfloat16)
    all_states_bf16 = all(
        blk.local_memory._state.dtype == torch.bfloat16 and blk.local_memory._key_state.dtype == torch.bfloat16
        for blk in model.model.metis_blocks
        if blk.local_memory is not None
    )
    with torch.no_grad():
        gen_after_apply = model.generate(
            input_ids=q_ids,
            attention_mask=torch.ones_like(q_ids),
            max_new_tokens=20,
            do_sample=False,
            pad_token_id=tok.pad_token_id,
            eos_token_id=tok.eos_token_id,
        )
    ans_after_apply = tok.decode(gen_after_apply[0, q_ids.shape[1] :], skip_special_tokens=True).strip()
    apply_dtype_transfer_ok = all_states_fp16 and all_states_bf16 and ("ORION-7391" in ans_after_apply)

    # 9a. Mismatched multi-batch (B=2 state, B=3 query) raises RuntimeError
    model.set_mode("adapt")
    model.reset()
    model.commit_turn(f_ids.repeat(2, 1))
    model.set_mode("eval_frozen")
    mismatched_batch_blocked = False
    try:
        with torch.no_grad():
            _ = model(
                input_ids=q_ids.repeat(3, 1),
                attention_mask=torch.ones((3, q_ids.shape[1]), device=device, dtype=torch.long),
                use_cache=False,
                logits_to_keep=1,
            )
    except RuntimeError:
        mismatched_batch_blocked = True

    # 9b. .train(True) / .eval() propagates to backbone_decoder wrappers
    model.train(True)
    train_propagated = all(blk.backbone_decoder.training for blk in model.model.metis_blocks)
    model.eval()
    eval_propagated = all(not blk.backbone_decoder.training for blk in model.model.metis_blocks)

    all_ok = (
        state_intact_after_b2
        and ("ORION-7391" in ans0 and "ORION-7391" in ans1)
        and gen_commit_blocked
        and bad_shape_rejected
        and state_intact_after_bad_shape
        and partial_snap_rejected
        and state_intact_after_partial_snap
        and mismatch_b_rejected
        and state_intact_after_mismatch_b
        and meta_conversion_rejected
        and state_intact_after_meta_failure
        and apply_dtype_transfer_ok
        and mismatched_batch_blocked
        and train_propagated
        and eval_propagated
    )
    out = {
        "schema": "evoh.item2a.metis_guards/v2",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_guards_passed": all_ok,
        "singleton_state_intact_after_b2_eval_frozen_generate": state_intact_after_b2,
        "b2_answers": [ans0, ans1],
        "generate_commit_memory_blocked": gen_commit_blocked,
        "atomic_restore_bad_snapshot_rejected": bad_shape_rejected,
        "state_intact_after_bad_restore": state_intact_after_bad_shape,
        "atomic_restore_partial_key_rejected": partial_snap_rejected,
        "state_intact_after_partial_key_restore": state_intact_after_partial_snap,
        "atomic_restore_mismatched_batch_rejected": mismatch_b_rejected,
        "state_intact_after_mismatched_batch_restore": state_intact_after_mismatch_b,
        "atomic_restore_meta_conversion_failure_rejected": meta_conversion_rejected,
        "state_intact_after_meta_conversion_failure": state_intact_after_meta_failure,
        "apply_dtype_transfer_moved_state_and_recalled": apply_dtype_transfer_ok,
        "answer_after_apply_dtype_roundtrip": ans_after_apply,
        "mismatched_multibatch_read_blocked": mismatched_batch_blocked,
        "train_eval_propagated_to_wrappers": train_propagated and eval_propagated,
    }
    out_path = ITEM_DIR / "data" / "metis-guards.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    if not all_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
