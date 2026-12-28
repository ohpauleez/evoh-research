"""H2 Adaptive-Model Memory-Service backends natively on transformers==5.27.1:
  - Family 1: MeMoLoRABackend (memo_lora_0.5b / 1.5b) & SleepReplayBackend (sleep_replay_0.5b)
  - Family 2: Metis4BBackend (metis_4b wrapping Item 2a src/metis_tf527.py)
  - Family 3: MEM1Backend (mem1_4b / mem1_1.5b wrapping Item 2a src/mem1_grpo.py w/ lazy GPU load & 0-VRAM frozen query)
  - Family 4: NetworkIDBDGatingBackend (networkidbd_gating wrapping Item 2a src/network_idbd.py)
"""
from __future__ import annotations

import gc
import hashlib
import json
import os
import random
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import torch

from memory_service.base import (
    MemoryBackend,
    approx_token_count,
    capture_rng_state,
    dir_size_bytes,
    load_and_verify_manifest,
    prepare_bundle_dir,
    restore_rng_state,
    seal_manifest,
    sha256_bytes,
    sha256_file,
    truncate_to_tokens,
)
from memory_service.schemas import (
    AdaptationPausedError,
    ComputeBudget,
    ConsolidateReceipt,
    EpisodeRecord,
    MemoryMode,
    ModeReceipt,
    QueryRequest,
    QueryResponse,
    ResetReceipt,
    ResetScope,
    RestoreReceipt,
    RetrievalDecision,
    SnapshotManifest,
    WriteReceipt,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
ITEM2A_DIR = REPO_ROOT / "work" / "h1-h2-model-mechanisms-build"
ITEM2A_SRC = ITEM2A_DIR / "src"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"

if str(ITEM2A_SRC) not in sys.path:
    sys.path.insert(0, str(ITEM2A_SRC))

os.environ.setdefault("HF_HOME", str(FEAS_TOOLING / "hf_cache"))
os.environ.setdefault("TMPDIR", str(FEAS_TOOLING / "tmp"))

TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


def _update_peak_vram(ledger: Any) -> None:
    if torch.cuda.is_available():
        vram = round(torch.cuda.max_memory_allocated() / (1024**3), 4)
        ledger.peak_vram_gib = max(ledger.peak_vram_gib, vram)


def _signed_hash_features(
    query_text: str,
    candidate_text: str,
    family_match: bool,
    era_match: bool,
    recency: float,
    dim: int = 256,
) -> list[float]:
    vec = [0.0] * dim
    q_toks = [t.lower() for t in TOKEN_RE.findall(query_text)]
    c_toks = [t.lower() for t in TOKEN_RE.findall(candidate_text)]
    q_set, c_set = set(q_toks), set(c_toks)
    shared = sorted(q_set & c_set)

    # First 8 slots: explicit dense structural features
    vec[0] = 1.0 if family_match else -1.0
    vec[1] = 1.0 if era_match else -1.0
    vec[2] = float(max(0.0, min(1.0, recency)))
    vec[3] = float(len(shared)) / float(max(len(q_set), 1))
    vec[4] = float(len(shared)) / float(max(len(c_set), 1))
    vec[5] = 1.0 if "[AUTHORITATIVE" in candidate_text or "[FACT" in candidate_text else 0.0
    vec[6] = 1.0 if "[CAUTION" in candidate_text else 0.0
    vec[7] = 1.0

    # Remaining 248 slots: deterministic signed hashing of shared & candidate n-grams
    for prefix, toks, weight in (("sh:", shared, 1.0), ("q:", sorted(q_set)[:24], 0.35), ("c:", sorted(c_set)[:24], 0.35)):
        for tok in toks:
            h = int(hashlib.blake2b(f"{prefix}{tok}".encode("utf-8"), digest_size=8).hexdigest(), 16)
            slot = 8 + (h % (dim - 8))
            sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
            vec[slot] += sign * weight
    # L2 normalize for stable scalar NetworkIDBD updates
    norm = sum(v * v for v in vec) ** 0.5
    if norm > 1e-8:
        vec = [round(v / norm, 6) for v in vec]
    return vec


class MeMoLoRABackend(MemoryBackend):
    """Family 1: Answer-token-masked PEFT LoRA memory model with 3-stage active interrogation & full continuation snapshots."""

    def __init__(
        self,
        *,
        model_id: str = "Qwen/Qwen2.5-Coder-0.5B-Instruct",
        backend_name: str = "memo_lora_0.5b",
        device: str = "cuda:0",
        lora_r: int = 16,
        lr: float = 3e-4,
        shrink_perturb: float = 0.0,
        local_files_only: bool = True,
    ) -> None:
        self.backend_name = backend_name
        super().__init__()
        self.model_id = model_id
        self.device = device
        self.lora_r = int(lora_r)
        self.lr = float(lr)
        self.shrink_perturb = float(shrink_perturb)
        self.local_files_only = local_files_only

        self._tok: Any = None
        self._model: Any = None
        self._optimizer: torch.optim.AdamW | None = None
        self._pending_qa: list[dict[str, Any]] = []
        self._all_qa: list[dict[str, Any]] = []
        self._provenance: list[str] = []
        self._step_count: int = 0
        self._init_adapter_state: dict[str, torch.Tensor] | None = None

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from peft import LoraConfig, get_peft_model
        from transformers import AutoModelForCausalLM, AutoTokenizer

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        self._tok = AutoTokenizer.from_pretrained(self.model_id, local_files_only=self.local_files_only)
        if self._tok.pad_token_id is None:
            self._tok.pad_token = self._tok.eos_token
        base = AutoModelForCausalLM.from_pretrained(
            self.model_id, dtype=torch.bfloat16, local_files_only=self.local_files_only
        ).to(self.device)
        cfg = LoraConfig(
            r=self.lora_r,
            lora_alpha=self.lora_r * 2,
            lora_dropout=0.0,
            bias="none",
            task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
        )
        self._model = get_peft_model(base, cfg)
        self._init_adapter_state = {
            k: v.detach().cpu().clone()
            for k, v in self._model.state_dict().items()
            if "lora_" in k
        }
        self._optimizer = torch.optim.AdamW(
            [p for p in self._model.parameters() if p.requires_grad], lr=self.lr, weight_decay=0.0
        )
        _update_peak_vram(self._ledger)

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        t0 = time.perf_counter()
        added: list[str] = []
        for idx, qp in enumerate(episode.qa_pairs):
            entry = {
                "id": f"{episode.episode_id}:qa:{idx}",
                "episode_id": episode.episode_id,
                "family": episode.family,
                "era": qp.era or episode.era,
                "question": qp.question,
                "answer": qp.answer,
                "fact_id": qp.fact_id,
            }
            self._pending_qa.append(entry)
            self._all_qa.append(entry)
            added.append(entry["id"])
        self._provenance.extend(added)
        self._ledger.writes += 1
        return WriteReceipt(
            episode_id=episode.episode_id,
            backend=self.backend_name,
            records_ingested=len(added),
            latency_s=round(time.perf_counter() - t0, 5),
            provenance_ids=added,
        )

    def _select_training_batch(self, budget: ComputeBudget) -> list[dict[str, Any]]:
        items = list(self._pending_qa)
        self._pending_qa = []
        return items

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        t0 = time.perf_counter()
        train_items = self._select_training_batch(budget)
        if not train_items:
            self._ledger.consolidations += 1
            return ConsolidateReceipt(backend=self.backend_name, steps_run=0, epochs_run=0, latency_s=0.0)

        self._ensure_loaded()
        assert self._model is not None and self._tok is not None and self._optimizer is not None
        self._model.train()

        if self.shrink_perturb > 0.0:
            with torch.no_grad():
                for p in self._model.parameters():
                    if p.requires_grad:
                        p.mul_(1.0 - self.shrink_perturb).add_(torch.randn_like(p) * (self.shrink_perturb * 0.01))

        rng = random.Random(budget.seed + self._step_count)
        steps_run = 0
        epochs_run = 0
        final_loss: float | None = None

        for _ep in range(budget.max_epochs):
            if time.perf_counter() - t0 >= budget.max_wall_s or steps_run >= budget.max_steps:
                break
            order = list(range(len(train_items)))
            rng.shuffle(order)
            for start in range(0, len(order), budget.batch_size):
                if time.perf_counter() - t0 >= budget.max_wall_s or steps_run >= budget.max_steps:
                    break
                chunk = [train_items[i] for i in order[start : start + budget.batch_size]]
                input_ids_list: list[list[int]] = []
                labels_list: list[list[int]] = []
                for it in chunk:
                    p_ids = self._tok.encode(f"Question: {it['question']}\nAnswer: ", add_special_tokens=False)
                    a_ids = self._tok.encode(f"{it['answer']}{self._tok.eos_token}", add_special_tokens=False)
                    full = (p_ids + a_ids)[:384]
                    lbl = ([-100] * len(p_ids) + a_ids)[:384]
                    input_ids_list.append(full)
                    labels_list.append(lbl)
                max_len = max(len(x) for x in input_ids_list)
                pad_id = self._tok.pad_token_id
                inp = torch.tensor(
                    [x + [pad_id] * (max_len - len(x)) for x in input_ids_list], dtype=torch.long, device=self.device
                )
                attn = torch.tensor(
                    [[1] * len(x) + [0] * (max_len - len(x)) for x in input_ids_list], dtype=torch.long, device=self.device
                )
                lbl_t = torch.tensor(
                    [l + [-100] * (max_len - len(l)) for l in labels_list], dtype=torch.long, device=self.device
                )
                self._optimizer.zero_grad()
                out = self._model(input_ids=inp, attention_mask=attn, labels=lbl_t, use_cache=False)
                out.loss.backward()
                torch.nn.utils.clip_grad_norm_(
                    [p for p in self._model.parameters() if p.requires_grad], 1.0
                )
                self._optimizer.step()
                final_loss = round(float(out.loss.detach().item()), 6)
                steps_run += 1
                self._step_count += 1
            epochs_run += 1

        if torch.cuda.is_available():
            torch.cuda.synchronize()
        wall_s = time.perf_counter() - t0
        self._ledger.consolidations += 1
        self._ledger.local_gpu_s += wall_s
        _update_peak_vram(self._ledger)
        return ConsolidateReceipt(
            backend=self.backend_name,
            steps_run=steps_run,
            epochs_run=epochs_run,
            latency_s=round(wall_s, 4),
            final_loss=final_loss,
            detail={"items_trained": len(train_items), "total_step_count": self._step_count},
        )

    def _build_stage_prompt(self, req: QueryRequest) -> str:
        fam = req.family or "general"
        era = str(req.metadata.get("era", "current"))
        prior = str(req.metadata.get("prior_recall", "")).strip()
        if req.stage == "retrieve":
            return (
                f"Question: [{fam} {era}] Recall the stored authoritative rules, conventions, and verified fixes "
                f"relevant to: {req.query_text}\nAnswer: "
            )
        if req.stage == "verify":
            return (
                f"Question: [{fam} {era}] Verify whether the recalled candidate applies to era {era} "
                f"without stale v1 assumptions. Candidate: {prior[:240]} | Task: {req.query_text}\nAnswer: "
            )
        if req.stage == "apply":
            return (
                f"Question: [{fam} {era}] Provide a concise actionable patch checklist for: {req.query_text} "
                f"(verified context: {prior[:240]})\nAnswer: "
            )
        return f"Question: [{fam} {era}] {req.query_text}\nAnswer: "

    @torch.no_grad()
    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        if not self._all_qa and self._step_count == 0:
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5),
                abstained=True, backend_meta={"backend": self.backend_name, "stage": req.stage, "empty_memory": True},
            )
        self._ensure_loaded()
        assert self._model is not None and self._tok is not None
        self._model.eval()
        prompt = self._build_stage_prompt(req)
        enc = self._tok(prompt, return_tensors="pt", truncation=True, max_length=768, add_special_tokens=False).to(self.device)
        max_new = min(req.max_tokens, 192)
        gen = self._model.generate(
            input_ids=enc["input_ids"],
            attention_mask=enc["attention_mask"],
            max_new_tokens=max_new,
            do_sample=False,
            pad_token_id=self._tok.pad_token_id,
            eos_token_id=self._tok.eos_token_id,
        )
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        out_ids = gen[0, enc["input_ids"].shape[1] :]
        text = self._tok.decode(out_ids, skip_special_tokens=True).strip()
        payload, tok_cnt = truncate_to_tokens(text, req.max_tokens)
        wall_s = time.perf_counter() - t0
        self._ledger.local_gpu_s += wall_s
        self._ledger.query_input_tokens += int(enc["input_ids"].shape[1])
        self._ledger.query_output_tokens += int(out_ids.shape[0])
        _update_peak_vram(self._ledger)
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=self._provenance[-8:],
            latency_s=round(wall_s, 4),
            abstained=tok_cnt == 0,
            backend_meta={"backend": self.backend_name, "stage": req.stage, "step_count": self._step_count},
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        self._pending_qa = []
        self._all_qa = []
        self._provenance = []
        self._step_count = 0
        if self._model is not None and self._init_adapter_state is not None:
            with torch.no_grad():
                sd = self._model.state_dict()
                for k, v in self._init_adapter_state.items():
                    sd[k].copy_(v.to(device=sd[k].device, dtype=sd[k].dtype))
            self._optimizer = torch.optim.AdamW(
                [p for p in self._model.parameters() if p.requires_grad], lr=self.lr, weight_decay=0.0
            )
        return ResetReceipt(
            backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(f"{self.backend_name}:clean".encode("utf-8"))
        )

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        has_model = self._model is not None
        if has_model:
            adapter_dir = bdir / "adapter"
            self._model.save_pretrained(str(adapter_dir))
            assert self._optimizer is not None
            torch.save(self._optimizer.state_dict(), bdir / "optimizer.pt")
        state = {
            "has_model": has_model,
            "model_id": self.model_id,
            "lora_r": self.lora_r,
            "lr": self.lr,
            "shrink_perturb": self.shrink_perturb,
            "pending_qa": self._pending_qa,
            "all_qa": self._all_qa,
            "provenance": self._provenance,
            "step_count": self._step_count,
            "rng": capture_rng_state(include_torch=True),
        }
        (bdir / "continuation_state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
        manifest = SnapshotManifest(
            backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir),
            extra_meta={"has_model": has_model, "step_count": self._step_count},
        )
        manifest, _ = seal_manifest(manifest, bdir)
        self._ledger.storage_bytes = dir_size_bytes(bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        state = json.loads((bdir / "continuation_state.json").read_text(encoding="utf-8"))
        if state["has_model"]:
            self._ensure_loaded()
            assert self._model is not None and self._optimizer is not None
            from safetensors.torch import load_file

            adapter_file = bdir / "adapter" / "adapter_model.safetensors"
            loaded_w = load_file(str(adapter_file), device="cpu")
            # Stage all weights before mutating
            sd = self._model.state_dict()
            staged: list[tuple[str, torch.Tensor]] = []
            for k, v in loaded_w.items():
                # PEFT saves without `.default.` prefix on adapter_model.safetensors; map cleanly
                target_k = k if k in sd else k.replace(".lora_A.weight", ".lora_A.default.weight").replace(".lora_B.weight", ".lora_B.default.weight")
                if target_k not in sd:
                    raise ValueError(f"Unexpected LoRA weight key in snapshot: {k}")
                staged.append((target_k, v.to(device=sd[target_k].device, dtype=sd[target_k].dtype)))
            opt_sd = torch.load(bdir / "optimizer.pt", map_location="cpu", weights_only=True)
            with torch.no_grad():
                for tk, tv in staged:
                    sd[tk].copy_(tv)
            self._optimizer.load_state_dict(opt_sd)
        else:
            self.reset("full")
        self._pending_qa = list(state["pending_qa"])
        self._all_qa = list(state["all_qa"])
        self._provenance = list(state["provenance"])
        self._step_count = int(state["step_count"])
        restore_rng_state(state.get("rng", {}), include_torch=True)
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name, tag=manifest.tag, mode=self._mode, manifest_sha256=manifest.manifest_sha256, restored_files=len(manifest.files)
        )

    def shutdown(self) -> None:
        self._model = None
        self._optimizer = None
        self._tok = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


class SleepReplayBackend(MeMoLoRABackend):
    """Family 1b: Offline mixed old+new replay consolidation on 0.5B PEFT LoRA."""

    def __init__(self, *, model_id: str = "Qwen/Qwen2.5-Coder-0.5B-Instruct", **kwargs: Any) -> None:
        super().__init__(model_id=model_id, backend_name="sleep_replay_0.5b", **kwargs)

    def _select_training_batch(self, budget: ComputeBudget) -> list[dict[str, Any]]:
        new_items = list(self._pending_qa)
        self._pending_qa = []
        if not new_items:
            return []
        new_ids = {x["id"] for x in new_items}
        old_pool = [x for x in self._all_qa if x["id"] not in new_ids]
        if old_pool and budget.replay_ratio > 0.0:
            n_old = max(1, int(round(len(new_items) * budget.replay_ratio / max(1.0 - budget.replay_ratio, 0.1))))
            n_old = min(n_old, len(old_pool))
            rng = random.Random(budget.seed + self._step_count + 997)
            replay_sample = rng.sample(old_pool, k=n_old)
            return new_items + replay_sample
        return new_items


class Metis4BBackend(MemoryBackend):
    """Family 2: Native dynamic memory state wrapping verified Item 2a src/metis_tf527.py."""

    backend_name = "metis_4b"
    code_license = "PolyForm-Noncommercial-1.0.0 (research-only; weights Apache-2.0)"

    def __init__(self, *, device: str = "cuda:0", local_files_only: bool = True) -> None:
        super().__init__()
        self.device = device
        self.local_files_only = local_files_only
        self._model: Any = None
        self._tok: Any = None
        self._provenance: list[str] = []
        self._has_committed_state: bool = False

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from metis_tf527 import load_metis_tf527

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        model, tok, _report = load_metis_tf527(
            device=self.device, dtype=torch.bfloat16, local_files_only=self.local_files_only
        )
        self._model = model
        self._tok = tok
        self._model.set_mode(self._mode)
        _update_peak_vram(self._ledger)

    def set_mode(self, mode: MemoryMode) -> ModeReceipt:
        rec = super().set_mode(mode)
        if self._model is not None:
            self._model.set_mode(mode)
        return rec

    def _serialize_episode_turn(self, ep: EpisodeRecord) -> str:
        assert self._tok is not None
        lines: list[str] = []
        fact_texts: set[str] = set()
        for f in ep.facts:
            txt = f.content.strip()
            if txt:
                lines.append(txt)
                fact_texts.add(txt)
        if ep.outcome_passed and ep.rem_phases is not None:
            fix = ep.rem_phases.fix.strip()
            if fix and fix not in fact_texts:
                lines.append(f"Fix for {ep.family} ({ep.era}): {ep.rem_phases.localize} -> {fix}")
        elif ep.diff_summary and ep.outcome_passed and ep.diff_summary.strip() not in fact_texts:
            lines.append(f"Change ({ep.family} {ep.era}): {ep.diff_summary.strip()}")
        summary = " ".join(lines) or f"Episode {ep.episode_id} ({ep.family} {ep.era}): {ep.task_brief[:200]}"
        return self._tok.apply_chat_template(
            [
                {"role": "user", "content": f"Please remember that {summary}"},
                {"role": "assistant", "content": f"Understood, I will remember that {summary}"},
            ],
            tokenize=False,
            add_generation_prompt=False,
            enable_thinking=False,
        )

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        self._ensure_loaded()
        assert self._model is not None and self._tok is not None
        t0 = time.perf_counter()
        turn_text = self._serialize_episode_turn(episode)
        ids = self._tok.encode(turn_text, add_special_tokens=False, return_tensors="pt")[:, :512].to(self.device)
        try:
            self._model.commit_turn(ids)
        except RuntimeError as exc:
            raise AdaptationPausedError(str(exc)) from exc
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        wall_s = time.perf_counter() - t0
        self._has_committed_state = True
        pid = f"metis:{episode.episode_id}"
        self._provenance.append(pid)
        self._ledger.writes += 1
        self._ledger.local_gpu_s += wall_s
        _update_peak_vram(self._ledger)
        return WriteReceipt(
            episode_id=episode.episode_id,
            backend=self.backend_name,
            records_ingested=1,
            latency_s=round(wall_s, 4),
            provenance_ids=[pid],
        )

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        self._ledger.consolidations += 1
        return ConsolidateReceipt(backend=self.backend_name, detail={"status": "noop_online_native_state"})

    @torch.no_grad()
    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        if not self._has_committed_state:
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5),
                abstained=True, backend_meta={"backend": self.backend_name, "has_committed_state": False},
            )
        self._ensure_loaded()
        assert self._model is not None and self._tok is not None
        q_prompt = self._tok.apply_chat_template(
            [{"role": "user", "content": f"Recall any remembered rules or fixes relevant to: {req.query_text}"}],
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        q_ids = self._tok.encode(q_prompt, add_special_tokens=False, return_tensors="pt")[:, :512].to(self.device)
        max_new = min(req.max_tokens, 96)
        gen = self._model.generate(
            input_ids=q_ids,
            attention_mask=torch.ones_like(q_ids),
            max_new_tokens=max_new,
            do_sample=False,
            pad_token_id=self._tok.pad_token_id,
            eos_token_id=self._tok.eos_token_id,
        )
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        out_ids = gen[0, q_ids.shape[1] :]
        text = self._tok.decode(out_ids, skip_special_tokens=True).strip()
        payload, tok_cnt = truncate_to_tokens(text, req.max_tokens)
        wall_s = time.perf_counter() - t0
        self._ledger.local_gpu_s += wall_s
        self._ledger.query_input_tokens += int(q_ids.shape[1])
        self._ledger.query_output_tokens += int(out_ids.shape[0])
        _update_peak_vram(self._ledger)
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=self._provenance[-8:],
            latency_s=round(wall_s, 4),
            abstained=tok_cnt == 0,
            backend_meta={"backend": self.backend_name, "has_committed_state": True, "code_license": self.code_license},
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        if self._model is not None:
            self._model.reset()
        self._provenance = []
        self._has_committed_state = False
        return ResetReceipt(backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(b"metis_4b:empty"))

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        has_state = False
        if self._model is not None and self._has_committed_state:
            info = self._model.inspect_memory_state()
            if info["state_tensor_count"] == 16:
                self._model.snapshot_state(bdir / "metis_state.pt")
                has_state = True
        meta = {
            "has_committed_state": has_state,
            "provenance": self._provenance,
            "rng": capture_rng_state(include_torch=True),
        }
        (bdir / "metis_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        manifest = SnapshotManifest(
            backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir),
            extra_meta={"has_committed_state": has_state},
        )
        manifest, _ = seal_manifest(manifest, bdir)
        self._ledger.storage_bytes = dir_size_bytes(bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        meta = json.loads((bdir / "metis_meta.json").read_text(encoding="utf-8"))
        has_state = bool(meta["has_committed_state"])
        if has_state:
            self._ensure_loaded()
            assert self._model is not None
            self._model.restore_state(bdir / "metis_state.pt")
        elif self._model is not None:
            self._model.reset()
        self._has_committed_state = has_state
        self._provenance = list(meta["provenance"])
        restore_rng_state(meta.get("rng", {}), include_torch=True)
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name, tag=manifest.tag, mode=self._mode, manifest_sha256=manifest.manifest_sha256, restored_files=len(manifest.files)
        )

    def shutdown(self) -> None:
        self._model = None
        self._tok = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


class MEM1Backend(MemoryBackend):
    """Family 3: Compact <IS> state wrapping verified Item 2a MEM1MemoryService.
    Uses lazy GPU loading for adapt writes and explicitly unloads GPU weights on eval_frozen (0.0 GiB VRAM queries!)."""

    def __init__(
        self,
        *,
        variant: str = "4b",
        device: str = "cuda:0",
        max_is_tokens: int = 192,
        local_files_only: bool = True,
    ) -> None:
        if variant not in ("4b", "1.5b"):
            raise ValueError(f"MEM1 variant must be '4b' or '1.5b', got {variant!r}")
        self.variant = variant
        self.backend_name = f"mem1_{variant}"
        super().__init__()
        self.device = device
        self.max_is_tokens = max(192, int(max_is_tokens))
        self.local_files_only = local_files_only

        item2a_summary = json.loads((ITEM2A_DIR / "data" / "readiness-summary.json").read_text(encoding="utf-8"))
        if variant == "4b":
            self.base_model_id = "Qwen/Qwen3-4B"
            self.adapter_dir = FEAS_TOOLING / "item2a_artifacts" / "mem1" / "qwen3-4b-runpod-lora"
            self.expected_adapter_sha256 = item2a_summary["mechanisms"]["mem1_4b_runpod_h100"]["adapter_sha256"]
        else:
            self.base_model_id = "Qwen/Qwen2.5-Coder-1.5B-Instruct"
            self.adapter_dir = FEAS_TOOLING / "item2a_artifacts" / "mem1" / "qwen25-1.5b-grpo-lora"
            self.expected_adapter_sha256 = item2a_summary["mechanisms"]["mem1_1.5b_local_rocm"]["adapter_sha256"]

        # Verify adapter SHA-256 up front at init
        adapter_file = self.adapter_dir / "adapter_model.safetensors"
        if not adapter_file.exists():
            raise FileNotFoundError(f"Missing verified Item 2a MEM1 adapter: {adapter_file}")
        actual_sha = sha256_file(adapter_file)
        if actual_sha != self.expected_adapter_sha256:
            raise ValueError(f"MEM1 adapter SHA-256 mismatch: {actual_sha} != {self.expected_adapter_sha256}")

        # CPU-resident <IS> state + provenance (zero VRAM required during eval_frozen!)
        self._state_is: str = ""
        self._provenance: list[str] = []
        self._service: Any = None
        self._model: Any = None
        self._tok: Any = None

    def _ensure_gpu_service(self) -> None:
        if self._service is not None:
            return
        from peft import PeftModel
        from transformers import AutoModelForCausalLM, AutoTokenizer
        from mem1_grpo import MEM1MemoryService

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        tok = AutoTokenizer.from_pretrained(self.base_model_id, local_files_only=self.local_files_only)
        if tok.pad_token_id is None:
            tok.pad_token = tok.eos_token
        base = AutoModelForCausalLM.from_pretrained(
            self.base_model_id, dtype=torch.bfloat16, local_files_only=self.local_files_only
        ).to(self.device)
        peft_m = PeftModel.from_pretrained(base, str(self.adapter_dir))
        peft_m.eval()
        svc = MEM1MemoryService(peft_m, tok, device=self.device, max_is_tokens=self.max_is_tokens)
        svc._state_is = self._state_is
        svc.set_mode(self._mode)
        self._tok = tok
        self._model = peft_m
        self._service = svc
        _update_peak_vram(self._ledger)

    def _unload_gpu_service(self) -> None:
        if self._service is not None:
            self._state_is = self._service._state_is
        self._service = None
        self._model = None
        self._tok = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def set_mode(self, mode: MemoryMode) -> ModeReceipt:
        rec = super().set_mode(mode)
        if self._service is not None:
            self._service.set_mode(mode)
        if mode == "eval_frozen":
            # Explicitly release 4B/1.5B GPU compressor so frozen query uses guaranteed 0.0 GiB VRAM!
            self._unload_gpu_service()
        return rec

    def _format_observation(self, ep: EpisodeRecord) -> str:
        parts: list[str] = []
        for f in ep.facts:
            parts.append(f"{ep.family}.{f.fact_id}(v{f.version})={f.content}")
        if ep.outcome_passed and ep.rem_phases is not None:
            parts.append(f"{ep.family}.{ep.task_id}: {ep.rem_phases.fix[:220]}")
        elif ep.failure_warning is not None:
            parts.append(f"{ep.family}.caution: avoid {ep.failure_warning.failure_signature[:140]}")
        return " ; ".join(parts) or f"{ep.family}({ep.era}): {ep.task_brief[:200]}"

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        self._ensure_gpu_service()
        assert self._service is not None
        t0 = time.perf_counter()
        obs = self._format_observation(episode)
        try:
            new_is = self._service.write(obs)
        except RuntimeError as exc:
            raise AdaptationPausedError(str(exc)) from exc
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        wall_s = time.perf_counter() - t0
        self._state_is = new_is
        pid = f"mem1_{self.variant}:{episode.episode_id}"
        self._provenance.append(pid)
        self._ledger.writes += 1
        self._ledger.local_gpu_s += wall_s
        self._ledger.storage_bytes = len(self._state_is.encode("utf-8"))
        _update_peak_vram(self._ledger)
        return WriteReceipt(
            episode_id=episode.episode_id,
            backend=self.backend_name,
            records_ingested=1,
            latency_s=round(wall_s, 4),
            provenance_ids=[pid],
            detail={"is_chars": len(self._state_is)},
        )

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        if self._service is not None:
            try:
                self._service.consolidate()
            except RuntimeError as exc:
                raise AdaptationPausedError(str(exc)) from exc
        self._ledger.consolidations += 1
        return ConsolidateReceipt(backend=self.backend_name, detail={"status": "noop_online_is_state"})

    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        # Strictly CPU-resident lookup (0.0 GiB VRAM required in eval_frozen!)
        if not self._state_is.strip():
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5),
                abstained=True, backend_meta={"backend": self.backend_name, "gpu_loaded": self._model is not None},
            )
        payload, tok_cnt = truncate_to_tokens(self._state_is, req.max_tokens)
        self._ledger.query_output_tokens += tok_cnt
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=self._provenance[-8:],
            latency_s=round(time.perf_counter() - t0, 5),
            abstained=tok_cnt == 0,
            backend_meta={
                "backend": self.backend_name,
                "gpu_loaded": self._model is not None,
                "adapter_sha256": self.expected_adapter_sha256,
            },
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        self._state_is = ""
        self._provenance = []
        if self._service is not None:
            self._service.reset()
        self._ledger.storage_bytes = 0
        return ResetReceipt(
            backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(f"{self.backend_name}:empty".encode("utf-8"))
        )

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        obj = {
            "variant": self.variant,
            "state_is": self._state_is,
            "max_is_tokens": self.max_is_tokens,
            "provenance": self._provenance,
            "adapter_sha256": self.expected_adapter_sha256,
        }
        (bdir / "mem1_state.json").write_text(json.dumps(obj, indent=2), encoding="utf-8")
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        self._ledger.storage_bytes = dir_size_bytes(bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        obj = json.loads((bdir / "mem1_state.json").read_text(encoding="utf-8"))
        self._state_is = str(obj["state_is"])
        self.max_is_tokens = int(obj["max_is_tokens"])
        self._provenance = list(obj["provenance"])
        if self._service is not None:
            self._service._state_is = self._state_is
            self._service.max_is_tokens = self.max_is_tokens
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name, tag=manifest.tag, mode=self._mode, manifest_sha256=manifest.manifest_sha256, restored_files=len(manifest.files)
        )

    def shutdown(self) -> None:
        self._unload_gpu_service()


class NetworkIDBDGatingBackend(MemoryBackend):
    """Family 4: Faithful ScalarNetworkIDBD + verbatim Dohare Eq. (1) CBP memory gating head
    over a bitemporal candidate pool with immutable RetrievalDecision supervision & complete continuation snapshots."""

    backend_name = "networkidbd_gating"

    def __init__(
        self,
        *,
        device: str = "cuda:0",
        in_dim: int = 256,
        hidden_dim: int = 512,
        top_k: int = 4,
        abstain_threshold: float = 0.0,
        seed: int = 42,
    ) -> None:
        super().__init__()
        from network_idbd import ContinualBackpropHook, MemoryGatingHead, ScalarNetworkIDBD

        self.device = device if torch.cuda.is_available() else "cpu"
        self.in_dim = int(in_dim)
        self.hidden_dim = int(hidden_dim)
        self.top_k = int(top_k)
        self.abstain_threshold = float(abstain_threshold)
        self.seed = int(seed)
        self._candidates: list[dict[str, Any]] = []
        self._decision_counter: int = 0

        torch.manual_seed(self.seed)
        self._head = MemoryGatingHead(in_dim=self.in_dim, hidden_dim=self.hidden_dim, in_init_bound=0.01, zero_out=True).to(self.device)
        self._opt = ScalarNetworkIDBD(
            [self._head.fc1.weight, self._head.fc1.bias, self._head.fc2.weight],
            alpha_init=1e-4,
            theta=0.25,
            tau=20.0,
            decay_eps=0.9995,
            overshoot_eta=0.5,
        )
        self._cbp = ContinualBackpropHook(
            self._head.fc1, self._head.fc2, decay=0.99, maturity_threshold=50, replacement_rate=1e-3, init_bound=0.01
        )
        self._ledger.extra["trial_b_note"] = (
            "Unpreconditioned NormalizedMetaStepLoRAOptimizer rejected in Item 2a Trial B; "
            "Family 4 uses promoted ScalarNetworkIDBD + verbatim Dohare Eq. (1) CBP gating head."
        )

    def _step_idbd(self, feat_vec: list[float], target: float) -> float:
        t0 = time.perf_counter()
        x = torch.tensor(feat_vec, dtype=torch.float32, device=self.device)
        y = torch.tensor(float(target), dtype=torch.float32, device=self.device)
        y_hat = self._head(x)
        delta = self._opt.step(y_hat, y)
        if self._head.last_hidden is not None:
            self._cbp.update_and_reinit(self._head.last_hidden, idbd_opt=self._opt, in_w_idx=0, out_w_idx=2, in_b_idx=1)
        if self.device.startswith("cuda"):
            torch.cuda.synchronize()
        self._ledger.local_gpu_s += time.perf_counter() - t0
        return float(delta)

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        t0 = time.perf_counter()
        prov: list[str] = []

        # 1. Supervise gating head strictly on immutable retrieval-time feature vectors!
        updates_run = 0
        if episode.retrieval_decisions:
            target = 1.0 if episode.outcome_passed else -1.0
            for dec in episode.retrieval_decisions:
                if dec.selected:
                    self._step_idbd(dec.feature_vector_256, target)
                    updates_run += 1

        # 2. Ingest new bitemporal candidates & perform deterministic positive/negative seeding updates
        new_cands: list[dict[str, Any]] = []
        for f in episode.facts:
            if f.supersedes_id:
                for c in self._candidates:
                    if c.get("fact_id") == f.supersedes_id:
                        c["superseded"] = True
            cid = f"idbd:fact:{f.fact_id}:v{f.version}"
            new_cands.append(
                {
                    "candidate_id": cid,
                    "version": f.version,
                    "family": episode.family,
                    "era": episode.era,
                    "fact_id": f.fact_id,
                    "step_index": episode.step_index,
                    "superseded": False,
                    "text": f"[AUTHORITATIVE {episode.family} {episode.era} {f.fact_id} v{f.version}] {f.content}",
                }
            )
            prov.append(cid)

        if episode.outcome_passed and episode.rem_phases is not None:
            cid = f"idbd:rem:{episode.episode_id}"
            new_cands.append(
                {
                    "candidate_id": cid,
                    "version": 1,
                    "family": episode.family,
                    "era": episode.era,
                    "fact_id": None,
                    "step_index": episode.step_index,
                    "superseded": False,
                    "text": f"[REM {episode.family} {episode.era}] {episode.rem_phases.localize} -> {episode.rem_phases.fix}",
                }
            )
            prov.append(cid)
        elif episode.failure_warning is not None:
            cid = f"idbd:caution:{episode.episode_id}"
            new_cands.append(
                {
                    "candidate_id": cid,
                    "version": 1,
                    "family": episode.family,
                    "era": episode.era,
                    "fact_id": None,
                    "step_index": episode.step_index,
                    "superseded": False,
                    "text": f"[CAUTION {episode.family} {episode.era}] Avoid: {episode.failure_warning.failure_signature}",
                }
            )
            prov.append(cid)

        # Deterministic fixed-bank seeding supervision when no retrieval_decisions were attached
        if not episode.retrieval_decisions and new_cands:
            for c in new_cands:
                pos_x = _signed_hash_features(episode.task_brief or c["text"], c["text"], True, True, 1.0, self.in_dim)
                self._step_idbd(pos_x, 1.0 if "[CAUTION" not in c["text"] else -0.5)
                updates_run += 1
                neg_x = _signed_hash_features("unrelated_other_family_query", c["text"], False, False, 0.1, self.in_dim)
                self._step_idbd(neg_x, -1.0)
                updates_run += 1

        self._candidates.extend(new_cands)
        self._ledger.writes += 1
        _update_peak_vram(self._ledger)
        return WriteReceipt(
            episode_id=episode.episode_id,
            backend=self.backend_name,
            records_ingested=len(new_cands),
            latency_s=round(time.perf_counter() - t0, 5),
            provenance_ids=prov,
            detail={"idbd_updates": updates_run, "step_count": self._opt.step_count},
        )

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        self._ledger.consolidations += 1
        return ConsolidateReceipt(
            backend=self.backend_name,
            detail={"status": "online_idbd_step_per_write", "step_count": self._opt.step_count, "cbp_reinit": self._cbp.total_reinitialized},
        )

    @torch.no_grad()
    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        active = [c for c in self._candidates if not c.get("superseded", False)]
        if not active:
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5),
                abstained=True, backend_meta={"backend": self.backend_name, "retrieval_decisions": []},
            )
        max_step = max(c["step_index"] for c in active) or 1
        req_era = str(req.metadata.get("era", ""))
        scored: list[tuple[float, dict[str, Any], list[float]]] = []
        self._head.eval()
        for c in active:
            fam_m = bool(req.family and c["family"] == req.family)
            era_m = bool(not req_era or c["era"] == req_era)
            recency = float(c["step_index"]) / float(max_step)
            feat = _signed_hash_features(req.query_text, c["text"], fam_m, era_m, recency, self.in_dim)
            x = torch.tensor(feat, dtype=torch.float32, device=self.device)
            pred = float(self._head(x).item())
            scored.append((pred, c, feat))
        scored.sort(key=lambda s: (-s[0], -s[1]["step_index"], s[1]["candidate_id"]))

        if scored[0][0] < self.abstain_threshold:
            decisions = []
            for pred, c, feat in scored[: self.top_k]:
                self._decision_counter += 1
                decisions.append(
                    RetrievalDecision(
                        decision_id=f"dec_{self._decision_counter:06d}",
                        query_text=req.query_text[:240],
                        candidate_id=c["candidate_id"],
                        candidate_version=int(c["version"]),
                        stage=req.stage,
                        feature_vector_256=feat,
                        predicted_score=round(pred, 6),
                        selected=False,
                    ).model_dump(mode="json")
                )
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5),
                abstained=True, backend_meta={"backend": self.backend_name, "retrieval_decisions": decisions},
            )

        chosen = scored[: self.top_k]
        decisions = []
        for pred, c, feat in chosen:
            self._decision_counter += 1
            decisions.append(
                RetrievalDecision(
                    decision_id=f"dec_{self._decision_counter:06d}",
                    query_text=req.query_text[:240],
                    candidate_id=c["candidate_id"],
                    candidate_version=int(c["version"]),
                    stage=req.stage,
                    feature_vector_256=feat,
                    predicted_score=round(pred, 6),
                    selected=True,
                ).model_dump(mode="json")
            )
        payload, tok_cnt = truncate_to_tokens("\n".join(c["text"] for _, c, _ in chosen), req.max_tokens)
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=[c["candidate_id"] for _, c, _ in chosen],
            latency_s=round(time.perf_counter() - t0, 5),
            abstained=tok_cnt == 0,
            backend_meta={
                "backend": self.backend_name,
                "step_count": self._opt.step_count,
                "cbp_reinitialized": self._cbp.total_reinitialized,
                "retrieval_decisions": decisions,
            },
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        from network_idbd import ContinualBackpropHook, MemoryGatingHead, ScalarNetworkIDBD

        self._candidates = []
        self._decision_counter = 0
        torch.manual_seed(self.seed)
        self._head = MemoryGatingHead(in_dim=self.in_dim, hidden_dim=self.hidden_dim, in_init_bound=0.01, zero_out=True).to(self.device)
        self._opt = ScalarNetworkIDBD(
            [self._head.fc1.weight, self._head.fc1.bias, self._head.fc2.weight],
            alpha_init=1e-4, theta=0.25, tau=20.0, decay_eps=0.9995, overshoot_eta=0.5,
        )
        self._cbp = ContinualBackpropHook(
            self._head.fc1, self._head.fc2, decay=0.99, maturity_threshold=50, replacement_rate=1e-3, init_bound=0.01
        )
        return ResetReceipt(backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(b"networkidbd_gating:empty"))

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        torch.save(
            {
                "head_state": {k: v.detach().cpu() for k, v in self._head.state_dict().items()},
                "idbd_beta": [t.detach().cpu() for t in self._opt.beta],
                "idbd_h": [t.detach().cpu() for t in self._opt.h],
                "idbd_v": [t.detach().cpu() for t in self._opt.v],
                "cbp_age": self._cbp.age.detach().cpu(),
                "cbp_utility": self._cbp.utility.detach().cpu(),
            },
            bdir / "idbd_tensors.pt",
        )
        meta = {
            "in_dim": self.in_dim,
            "hidden_dim": self.hidden_dim,
            "top_k": self.top_k,
            "abstain_threshold": self.abstain_threshold,
            "seed": self.seed,
            "decision_counter": self._decision_counter,
            "idbd_step_count": self._opt.step_count,
            "cbp_units_to_replace": self._cbp.units_to_replace,
            "cbp_total_reinitialized": self._cbp.total_reinitialized,
            "candidates": self._candidates,
            "rng": capture_rng_state(include_torch=True),
        }
        (bdir / "idbd_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        self._ledger.storage_bytes = dir_size_bytes(bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        meta = json.loads((bdir / "idbd_meta.json").read_text(encoding="utf-8"))
        tensors = torch.load(bdir / "idbd_tensors.pt", map_location="cpu", weights_only=True)

        # Stage all conversions before mutating live state
        staged_head = {k: v.to(device=self.device) for k, v in tensors["head_state"].items()}
        staged_beta = [t.to(device=self.device, dtype=torch.float32) for t in tensors["idbd_beta"]]
        staged_h = [t.to(device=self.device, dtype=torch.float32) for t in tensors["idbd_h"]]
        staged_v = [t.to(device=self.device, dtype=torch.float32) for t in tensors["idbd_v"]]
        staged_age = tensors["cbp_age"].to(device=self.device, dtype=torch.long)
        staged_util = tensors["cbp_utility"].to(device=self.device, dtype=torch.float32)

        self._head.load_state_dict(staged_head)
        for i in range(len(self._opt.beta)):
            self._opt.beta[i].copy_(staged_beta[i])
            self._opt.h[i].copy_(staged_h[i])
            self._opt.v[i].copy_(staged_v[i])
        self._opt.step_count = int(meta["idbd_step_count"])
        self._cbp.age.copy_(staged_age)
        self._cbp.utility.copy_(staged_util)
        self._cbp.units_to_replace = float(meta["cbp_units_to_replace"])
        self._cbp.total_reinitialized = int(meta["cbp_total_reinitialized"])
        self._candidates = list(meta["candidates"])
        self._decision_counter = int(meta["decision_counter"])
        restore_rng_state(meta.get("rng", {}), include_torch=True)
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name, tag=manifest.tag, mode=self._mode, manifest_sha256=manifest.manifest_sha256, restored_files=len(manifest.files)
        )

    def shutdown(self) -> None:
        self._head = None  # type: ignore[assignment]
        self._opt = None  # type: ignore[assignment]
        self._cbp = None  # type: ignore[assignment]
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
