"""Non-parametric & diagnostic Memory-Service backends (no_memory, BM25+BGE episodic_rag,
REM/ExpeL/ACE structured_procedural_docs, shuffled_experience, oracle_dev_only)."""
from __future__ import annotations

import gc
import json
import math
import random
import re
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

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
    truncate_to_tokens,
)
from memory_service.schemas import (
    ComputeBudget,
    ConsolidateReceipt,
    EpisodeRecord,
    QueryRequest,
    QueryResponse,
    ResetReceipt,
    ResetScope,
    RestoreReceipt,
    SnapshotManifest,
    SplitIsolationError,
    WriteReceipt,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_DEV_HINTS_PATH = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite" / "suite" / "dev_oracle_hints.json"
TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in TOKEN_RE.findall(text)]


class _BGEDenseEncoder:
    """Pinned MIT BAAI/bge-small-en-v1.5 CLS-pooled L2-normalized 384-dim dense encoder on transformers==5.27.1."""

    def __init__(self, device: str = "cpu", local_files_only: bool = True) -> None:
        self.model_id = "BAAI/bge-small-en-v1.5"
        self.device = device
        self.local_files_only = local_files_only
        self._tok: Any = None
        self._model: Any = None

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoModel, AutoTokenizer

        self._tok = AutoTokenizer.from_pretrained(self.model_id, local_files_only=self.local_files_only)
        self._model = AutoModel.from_pretrained(
            self.model_id, dtype=torch.float32, local_files_only=self.local_files_only
        ).to(self.device)
        self._model.eval()

    def encode(self, texts: list[str]) -> tuple[np.ndarray, int, float]:
        if not texts:
            return np.zeros((0, 384), dtype=np.float32), 0, 0.0
        import torch
        import torch.nn.functional as F

        self._ensure_loaded()
        t0 = time.perf_counter()
        with torch.no_grad():
            enc = self._tok(
                texts, padding=True, truncation=True, max_length=256, return_tensors="pt"
            ).to(self.device)
            n_tok = int(enc["attention_mask"].sum().item())
            out = self._model(**enc)
            cls_emb = F.normalize(out.last_hidden_state[:, 0, :].float(), p=2, dim=-1)
            arr = cls_emb.detach().cpu().numpy().astype(np.float32)
        if self.device.startswith("cuda"):
            torch.cuda.synchronize()
        return arr, n_tok, time.perf_counter() - t0

    def unload(self) -> None:
        if self._model is not None:
            import torch

            self._model = None
            self._tok = None
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()


class NoMemoryBackend(MemoryBackend):
    backend_name = "no_memory"

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        self._ledger.writes += 1
        return WriteReceipt(episode_id=episode.episode_id, backend=self.backend_name, records_ingested=0)

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        self._ledger.consolidations += 1
        return ConsolidateReceipt(backend=self.backend_name, detail={"status": "noop"})

    def query(self, req: QueryRequest) -> QueryResponse:
        self._ledger.queries += 1
        return QueryResponse(
            text_payload="",
            token_count=0,
            provenance_ids=[],
            latency_s=0.0,
            abstained=True,
            backend_meta={"backend": self.backend_name},
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        return ResetReceipt(
            backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(b"no_memory:empty")
        )

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        (bdir / "state.json").write_text(json.dumps({"mode": self._mode}), encoding="utf-8")
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, _ = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name,
            tag=manifest.tag,
            mode=self._mode,
            manifest_sha256=manifest.manifest_sha256,
            restored_files=len(manifest.files),
        )


class EpisodicRAGBackend(MemoryBackend):
    """Bitemporal SQLite store with BM25 + MIT BAAI/bge-small-en-v1.5 dense RRF(k=60) retrieval."""

    backend_name = "episodic_rag"

    def __init__(
        self,
        *,
        bitemporal_mode: str = "latest_authoritative",
        lexical_only: bool = False,
        top_k: int = 4,
        encoder_device: str = "cpu",
        local_files_only: bool = True,
    ) -> None:
        super().__init__()
        if bitemporal_mode not in ("chronological", "latest_authoritative"):
            raise ValueError(f"Unsupported bitemporal_mode: {bitemporal_mode!r}")
        self.bitemporal_mode = bitemporal_mode
        self.lexical_only = bool(lexical_only)
        self.top_k = int(top_k)
        self._encoder = _BGEDenseEncoder(device=encoder_device, local_files_only=local_files_only)
        self._tmpdir = Path(tempfile.mkdtemp(prefix="evoh_rag_"))
        self._db_path = self._tmpdir / "episodic.sqlite"
        self._embeddings: np.ndarray = np.zeros((0, 384), dtype=np.float32)
        self._emb_ids: list[str] = []
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    episode_id TEXT NOT NULL,
                    family TEXT NOT NULL,
                    era TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    fact_id TEXT,
                    version INTEGER NOT NULL,
                    supersedes_id TEXT,
                    superseded INTEGER NOT NULL DEFAULT 0,
                    authoritative INTEGER NOT NULL DEFAULT 0,
                    outcome_passed INTEGER NOT NULL DEFAULT 0,
                    text TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _format_doc_rows(self, ep: EpisodeRecord) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for idx, f in enumerate(ep.facts):
            doc_id = f"{ep.episode_id}:fact:{f.fact_id}:v{f.version}:{idx}"
            rows.append(
                {
                    "doc_id": doc_id,
                    "episode_id": ep.episode_id,
                    "family": ep.family,
                    "era": ep.era,
                    "step_index": ep.step_index,
                    "fact_id": f.fact_id,
                    "version": f.version,
                    "supersedes_id": f.supersedes_id,
                    "authoritative": int(f.authoritative),
                    "outcome_passed": int(ep.outcome_passed),
                    "text": f"[FACT {ep.family} {ep.era} {f.fact_id} v{f.version}] {f.content}",
                }
            )
        if ep.outcome_passed and ep.rem_phases is not None:
            text = (
                f"[EPISODE {ep.family} {ep.era} {ep.task_id}] "
                f"Localize: {ep.rem_phases.localize} | "
                f"Understand: {ep.rem_phases.understand} | "
                f"Fix: {ep.rem_phases.fix}"
            )
            rows.append(
                {
                    "doc_id": f"{ep.episode_id}:rem",
                    "episode_id": ep.episode_id,
                    "family": ep.family,
                    "era": ep.era,
                    "step_index": ep.step_index,
                    "fact_id": None,
                    "version": 1,
                    "supersedes_id": None,
                    "authoritative": 0,
                    "outcome_passed": 1,
                    "text": text,
                }
            )
        elif ep.failure_warning is not None:
            text = (
                f"[CAUTION {ep.family} {ep.era} {ep.task_id}] "
                f"Avoid failing pattern: {ep.failure_warning.failure_signature} | "
                f"Attempted: {ep.failure_warning.attempted_diff_summary}"
            )
            rows.append(
                {
                    "doc_id": f"{ep.episode_id}:caution",
                    "episode_id": ep.episode_id,
                    "family": ep.family,
                    "era": ep.era,
                    "step_index": ep.step_index,
                    "fact_id": None,
                    "version": 1,
                    "supersedes_id": None,
                    "authoritative": 0,
                    "outcome_passed": 0,
                    "text": text,
                }
            )
        elif ep.trace_text or ep.diff_summary:
            text = f"[TRACE {ep.family} {ep.era} {ep.task_id}] {ep.task_brief[:180]} | {ep.diff_summary[:260]}"
            rows.append(
                {
                    "doc_id": f"{ep.episode_id}:trace",
                    "episode_id": ep.episode_id,
                    "family": ep.family,
                    "era": ep.era,
                    "step_index": ep.step_index,
                    "fact_id": None,
                    "version": 1,
                    "supersedes_id": None,
                    "authoritative": 0,
                    "outcome_passed": int(ep.outcome_passed),
                    "text": text,
                }
            )
        return rows

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        t0 = time.perf_counter()
        rows = self._format_doc_rows(episode)
        conn = sqlite3.connect(self._db_path)
        try:
            for r in rows:
                if r["supersedes_id"]:
                    conn.execute(
                        "UPDATE documents SET superseded = 1 WHERE fact_id = ?",
                        (r["supersedes_id"],),
                    )
                if r["fact_id"] and r["version"] > 1:
                    conn.execute(
                        "UPDATE documents SET superseded = 1 WHERE fact_id = ? AND version < ?",
                        (r["fact_id"], r["version"]),
                    )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO documents
                    (doc_id, episode_id, family, era, step_index, fact_id, version, supersedes_id, superseded, authoritative, outcome_passed, text)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    """,
                    (
                        r["doc_id"], r["episode_id"], r["family"], r["era"], r["step_index"],
                        r["fact_id"], r["version"], r["supersedes_id"], r["authoritative"],
                        r["outcome_passed"], r["text"],
                    ),
                )
            conn.commit()
        finally:
            conn.close()

        if not self.lexical_only and rows:
            texts = [r["text"] for r in rows]
            embs, n_tok, enc_s = self._encoder.encode(texts)
            self._ledger.embed_tokens += n_tok
            if self._encoder.device.startswith("cuda"):
                self._ledger.local_gpu_s += enc_s
            id_to_idx = {did: i for i, did in enumerate(self._emb_ids)}
            new_vecs: list[np.ndarray] = []
            for r, vec in zip(rows, embs):
                did = r["doc_id"]
                if did in id_to_idx:
                    self._embeddings[id_to_idx[did]] = vec
                else:
                    self._emb_ids.append(did)
                    new_vecs.append(vec.reshape(1, -1))
            if new_vecs:
                block = np.vstack(new_vecs)
                self._embeddings = np.vstack([self._embeddings, block]) if len(self._embeddings) else block

        self._ledger.writes += 1
        self._ledger.storage_bytes = dir_size_bytes(self._tmpdir) + self._embeddings.nbytes
        return WriteReceipt(
            episode_id=episode.episode_id,
            backend=self.backend_name,
            records_ingested=len(rows),
            latency_s=round(time.perf_counter() - t0, 5),
            provenance_ids=[r["doc_id"] for r in rows],
        )

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        self._ledger.consolidations += 1
        return ConsolidateReceipt(backend=self.backend_name, detail={"status": "noop_online_index"})

    def _bm25_scores(self, query: str, docs: list[tuple[str, str]]) -> dict[str, float]:
        q_toks = _tokenize(query)
        if not q_toks or not docs:
            return {did: 0.0 for did, _ in docs}
        doc_toks = [(did, _tokenize(txt)) for did, txt in docs]
        n_docs = len(doc_toks)
        avgdl = sum(len(t) for _, t in doc_toks) / max(n_docs, 1)
        df: Counter[str] = Counter()
        for _, toks in doc_toks:
            for tok in set(toks):
                df[tok] += 1
        k1, b = 1.5, 0.75
        scores: dict[str, float] = {}
        for did, toks in doc_toks:
            tf = Counter(toks)
            dl = len(toks)
            s = 0.0
            for qt in q_toks:
                f = tf.get(qt, 0)
                if f == 0:
                    continue
                idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                s += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / max(avgdl, 1.0)))
            scores[did] = s
        return scores

    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        conn = sqlite3.connect(self._db_path)
        try:
            if self.bitemporal_mode == "latest_authoritative":
                rows = conn.execute(
                    "SELECT doc_id, family, era, step_index, text FROM documents WHERE superseded = 0 ORDER BY step_index ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT doc_id, family, era, step_index, text FROM documents ORDER BY step_index ASC"
                ).fetchall()
        finally:
            conn.close()

        if not rows:
            return QueryResponse(
                text_payload="",
                token_count=0,
                provenance_ids=[],
                latency_s=round(time.perf_counter() - t0, 5),
                abstained=True,
                backend_meta={"backend": self.backend_name, "bitemporal_mode": self.bitemporal_mode},
            )

        bm25 = self._bm25_scores(req.query_text, [(r[0], r[4]) for r in rows])
        bm25_order = sorted(rows, key=lambda r: (-bm25[r[0]], -r[3], r[0]))
        bm25_rank = {r[0]: idx + 1 for idx, r in enumerate(bm25_order)}

        dense_rank: dict[str, int] = {}
        if not self.lexical_only and len(self._emb_ids) > 0:
            q_emb, n_tok, enc_s = self._encoder.encode([req.query_text])
            self._ledger.embed_tokens += n_tok
            if self._encoder.device.startswith("cuda"):
                self._ledger.local_gpu_s += enc_s
            id_to_idx = {did: i for i, did in enumerate(self._emb_ids)}
            dense_scores: dict[str, float] = {}
            for r in rows:
                idx = id_to_idx.get(r[0])
                dense_scores[r[0]] = float(self._embeddings[idx] @ q_emb[0]) if idx is not None else -1.0
            dense_order = sorted(rows, key=lambda r: (-dense_scores[r[0]], -r[3], r[0]))
            dense_rank = {r[0]: idx + 1 for idx, r in enumerate(dense_order)}

        rrf_k = 60.0
        fused: list[tuple[float, tuple[Any, ...]]] = []
        for r in rows:
            did = r[0]
            score = 1.0 / (rrf_k + bm25_rank[did])
            if dense_rank:
                score += 1.0 / (rrf_k + dense_rank[did])
            if req.family and r[1] == req.family:
                score += 0.005
            fused.append((score, r))
        fused.sort(key=lambda item: (-item[0], -item[1][3], item[1][0]))
        chosen = [r for _, r in fused[: self.top_k]]

        combined = "\n".join(r[4] for r in chosen)
        payload, tok_cnt = truncate_to_tokens(combined, req.max_tokens)
        self._ledger.query_input_tokens += approx_token_count(req.query_text)
        self._ledger.query_output_tokens += tok_cnt
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=[r[0] for r in chosen],
            latency_s=round(time.perf_counter() - t0, 5),
            abstained=tok_cnt == 0,
            backend_meta={
                "backend": self.backend_name,
                "bitemporal_mode": self.bitemporal_mode,
                "lexical_only": self.lexical_only,
                "dense_model": None if self.lexical_only else self._encoder.model_id,
                "n_candidates": len(rows),
            },
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute("DELETE FROM documents")
            conn.commit()
        finally:
            conn.close()
        self._embeddings = np.zeros((0, 384), dtype=np.float32)
        self._emb_ids = []
        return ResetReceipt(
            backend=self.backend_name,
            scope=scope,
            baseline_sha256=sha256_bytes(f"episodic_rag:empty:{self.bitemporal_mode}".encode("utf-8")),
        )

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        shutil.copy2(self._db_path, bdir / "episodic.sqlite")
        np.save(bdir / "embeddings.npy", self._embeddings)
        meta = {
            "emb_ids": self._emb_ids,
            "bitemporal_mode": self.bitemporal_mode,
            "lexical_only": self.lexical_only,
            "top_k": self.top_k,
            "rng": capture_rng_state(include_torch=False),
        }
        (bdir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        meta = json.loads((bdir / "meta.json").read_text(encoding="utf-8"))
        embs = np.load(bdir / "embeddings.npy").astype(np.float32)
        # Stage file copy before replacing live state
        tmp_db = self._tmpdir / "episodic.sqlite.staged"
        shutil.copy2(bdir / "episodic.sqlite", tmp_db)
        tmp_db.replace(self._db_path)
        self._embeddings = embs
        self._emb_ids = list(meta["emb_ids"])
        self.bitemporal_mode = str(meta["bitemporal_mode"])
        self.lexical_only = bool(meta["lexical_only"])
        self.top_k = int(meta["top_k"])
        restore_rng_state(meta.get("rng", {}), include_torch=False)
        self.set_mode(manifest.mode)
        self._ledger.storage_bytes = dir_size_bytes(self._tmpdir) + self._embeddings.nbytes
        return RestoreReceipt(
            backend=self.backend_name,
            tag=manifest.tag,
            mode=self._mode,
            manifest_sha256=manifest.manifest_sha256,
            restored_files=len(manifest.files),
        )

    def shutdown(self) -> None:
        self._encoder.unload()
        shutil.rmtree(self._tmpdir, ignore_errors=True)


class StructuredProceduralDocsBackend(MemoryBackend):
    """REM 4-phase procedural documents + ExpeL/ACE incremental playbook with bitemporal supersession."""

    backend_name = "structured_procedural_docs"

    def __init__(self, max_docs_per_query: int = 4) -> None:
        super().__init__()
        self.max_docs_per_query = int(max_docs_per_query)
        self._facts: dict[str, dict[str, Any]] = {}
        self._procedures: list[dict[str, Any]] = []
        self._cautions: list[dict[str, Any]] = []

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        t0 = time.perf_counter()
        prov: list[str] = []
        for f in episode.facts:
            if f.supersedes_id and f.supersedes_id in self._facts:
                self._facts[f.supersedes_id]["superseded_by"] = f.fact_id
            key = f.fact_id
            prev = self._facts.get(key)
            if prev is not None and prev["version"] < f.version:
                prev["superseded_by"] = f"{f.fact_id}@v{f.version}"
            self._facts[key] = {
                "fact_id": f.fact_id,
                "version": f.version,
                "family": episode.family,
                "era": episode.era,
                "content": f.content,
                "step_index": episode.step_index,
                "superseded_by": None,
                "episode_id": episode.episode_id,
            }
            prov.append(f"fact:{f.fact_id}:v{f.version}")

        if episode.outcome_passed and episode.rem_phases is not None:
            pid = f"rem:{episode.episode_id}"
            doc = {
                "doc_id": pid,
                "family": episode.family,
                "era": episode.era,
                "task_id": episode.task_id,
                "step_index": episode.step_index,
                "localize": episode.rem_phases.localize,
                "understand": episode.rem_phases.understand,
                "fix": episode.rem_phases.fix,
                "verify": episode.rem_phases.verify,
            }
            # ACE deduplication: replace identical (family, era, localize) entry
            self._procedures = [
                p for p in self._procedures
                if not (p["family"] == doc["family"] and p["era"] == doc["era"] and p["localize"] == doc["localize"])
            ]
            self._procedures.append(doc)
            prov.append(pid)
        elif episode.failure_warning is not None:
            cid = f"caution:{episode.episode_id}"
            self._cautions.append(
                {
                    "doc_id": cid,
                    "family": episode.family,
                    "era": episode.era,
                    "step_index": episode.step_index,
                    "failure_signature": episode.failure_warning.failure_signature,
                    "attempted_diff_summary": episode.failure_warning.attempted_diff_summary,
                }
            )
            prov.append(cid)

        self._ledger.writes += 1
        self._ledger.storage_bytes = len(
            json.dumps({"facts": self._facts, "procedures": self._procedures, "cautions": self._cautions}).encode("utf-8")
        )
        return WriteReceipt(
            episode_id=episode.episode_id,
            backend=self.backend_name,
            records_ingested=len(prov),
            latency_s=round(time.perf_counter() - t0, 5),
            provenance_ids=prov,
        )

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        # Prune duplicate cautions per (family, failure_signature)
        seen: set[tuple[str, str]] = set()
        deduped: list[dict[str, Any]] = []
        for c in reversed(self._cautions):
            k = (c["family"], c["failure_signature"])
            if k not in seen:
                seen.add(k)
                deduped.append(c)
        self._cautions = list(reversed(deduped))
        self._ledger.consolidations += 1
        return ConsolidateReceipt(
            backend=self.backend_name,
            steps_run=1,
            detail={"active_facts": sum(1 for f in self._facts.values() if f["superseded_by"] is None), "procedures": len(self._procedures)},
        )

    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        q_toks = set(_tokenize(req.query_text))
        sections: list[tuple[float, str, str]] = []

        for f in self._facts.values():
            if f["superseded_by"] is not None:
                continue
            overlap = len(q_toks & set(_tokenize(f["content"] + " " + f["family"] + " " + f["fact_id"])))
            fam_boost = 5.0 if (req.family and f["family"] == req.family) else 0.0
            score = fam_boost + overlap + 2.0  # prioritize authoritative active facts
            sections.append(
                (score, f"fact:{f['fact_id']}:v{f['version']}", f"[AUTHORITATIVE {f['family']} {f['era']} {f['fact_id']} v{f['version']}] {f['content']}")
            )

        for p in self._procedures:
            txt = f"{p['family']} {p['era']} {p['localize']} {p['understand']} {p['fix']}"
            overlap = len(q_toks & set(_tokenize(txt)))
            fam_boost = 4.0 if (req.family and p["family"] == req.family) else 0.0
            score = fam_boost + overlap
            body = (
                f"[REM {p['family']} {p['era']}] "
                f"Localize: {p['localize']} | Understand: {p['understand']} | "
                f"Fix: {p['fix']} | Verify: {p['verify']}"
            )
            sections.append((score, p["doc_id"], body))

        for c in self._cautions:
            overlap = len(q_toks & set(_tokenize(c["family"] + " " + c["failure_signature"])))
            fam_boost = 1.5 if (req.family and c["family"] == req.family) else 0.0
            score = fam_boost + overlap
            body = f"[CAUTION {c['family']} {c['era']}] Prior failure: {c['failure_signature']}"
            sections.append((score, c["doc_id"], body))

        if not sections:
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5), abstained=True,
                backend_meta={"backend": self.backend_name},
            )

        sections.sort(key=lambda x: (-x[0], x[1]))
        chosen = sections[: self.max_docs_per_query]
        payload, tok_cnt = truncate_to_tokens("\n".join(x[2] for x in chosen), req.max_tokens)
        self._ledger.query_input_tokens += approx_token_count(req.query_text)
        self._ledger.query_output_tokens += tok_cnt
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=[x[1] for x in chosen],
            latency_s=round(time.perf_counter() - t0, 5),
            abstained=tok_cnt == 0,
            backend_meta={"backend": self.backend_name, "active_facts": sum(1 for f in self._facts.values() if f["superseded_by"] is None)},
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        self._facts = {}
        self._procedures = []
        self._cautions = []
        self._ledger.storage_bytes = 0
        return ResetReceipt(
            backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(b"structured_procedural_docs:empty")
        )

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        state = {
            "facts": self._facts,
            "procedures": self._procedures,
            "cautions": self._cautions,
            "max_docs_per_query": self.max_docs_per_query,
            "rng": capture_rng_state(include_torch=False),
        }
        (bdir / "docs_state.json").write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        state = json.loads((bdir / "docs_state.json").read_text(encoding="utf-8"))
        self._facts = dict(state["facts"])
        self._procedures = list(state["procedures"])
        self._cautions = list(state["cautions"])
        self.max_docs_per_query = int(state["max_docs_per_query"])
        restore_rng_state(state.get("rng", {}), include_torch=False)
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name,
            tag=manifest.tag,
            mode=self._mode,
            manifest_sha256=manifest.manifest_sha256,
            restored_files=len(manifest.files),
        )


class ShuffledExperienceBackend(MemoryBackend):
    """Relevance diagnostic control: deterministically returns experience from mismatched/permuted episodes."""

    backend_name = "shuffled_experience"

    def __init__(self, seed: int = 777) -> None:
        super().__init__()
        self.seed = int(seed)
        self._inner = StructuredProceduralDocsBackend()
        self._entries: list[tuple[str, str, str]] = []  # (prov_id, family, text)

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        rec = self._inner.write(episode)
        if episode.outcome_passed and episode.rem_phases is not None:
            self._entries.append(
                (f"shuf:{episode.episode_id}", episode.family, f"[SHUFFLED {episode.family}] {episode.rem_phases.fix}")
            )
        elif episode.facts:
            self._entries.append(
                (f"shuf:{episode.episode_id}", episode.family, f"[SHUFFLED {episode.family}] {episode.facts[0].content}")
            )
        self._ledger.writes += 1
        return WriteReceipt(
            episode_id=episode.episode_id, backend=self.backend_name, records_ingested=rec.records_ingested, provenance_ids=rec.provenance_ids
        )

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        self._ledger.consolidations += 1
        return ConsolidateReceipt(backend=self.backend_name, detail={"entries": len(self._entries)})

    def query(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self._ledger.queries += 1
        if not self._entries:
            return QueryResponse(text_payload="", token_count=0, provenance_ids=[], latency_s=0.0, abstained=True, backend_meta={"backend": self.backend_name})
        mismatched = [e for e in self._entries if not req.family or e[1] != req.family]
        pool = mismatched if mismatched else self._entries
        rng = random.Random(f"{self.seed}:{req.task_id}:{req.query_text[:32]}")
        chosen = rng.sample(pool, k=min(2, len(pool)))
        payload, tok_cnt = truncate_to_tokens("\n".join(c[2] for c in chosen), req.max_tokens)
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=[c[0] for c in chosen],
            latency_s=round(time.perf_counter() - t0, 5),
            abstained=tok_cnt == 0,
            backend_meta={"backend": self.backend_name, "seed": self.seed},
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        self._inner.reset(scope)
        self._entries = []
        return ResetReceipt(backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(b"shuffled:empty"))

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        (bdir / "shuffled.json").write_text(
            json.dumps({"seed": self.seed, "entries": self._entries}, indent=2), encoding="utf-8"
        )
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        obj = json.loads((bdir / "shuffled.json").read_text(encoding="utf-8"))
        self.seed = int(obj["seed"])
        self._entries = [tuple(x) for x in obj["entries"]]
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name, tag=manifest.tag, mode=self._mode, manifest_sha256=manifest.manifest_sha256, restored_files=len(manifest.files)
        )


class OracleDevOnlyBackend(MemoryBackend):
    """DEV-only diagnostic oracle backend; strictly refuses HOLDOUT and VAULT with HTTP 403."""

    backend_name = "oracle_dev_only"

    def __init__(self, hints_path: str | Path | None = None) -> None:
        super().__init__()
        self.hints_path = Path(hints_path) if hints_path is not None else DEFAULT_DEV_HINTS_PATH
        self._hints: dict[str, str] = {}
        self._load_hints()

    def _load_hints(self) -> None:
        if not self.hints_path.exists():
            self._hints = {}
            return
        raw = json.loads(self.hints_path.read_text(encoding="utf-8"))
        hints_obj = raw.get("hints", raw) if isinstance(raw, dict) else {}
        self._hints = {str(k): str(v) for k, v in hints_obj.items()}

    def write(self, episode: EpisodeRecord) -> WriteReceipt:
        self._require_adapt("write")
        self._ledger.writes += 1
        return WriteReceipt(episode_id=episode.episode_id, backend=self.backend_name, records_ingested=0)

    def consolidate(self, budget: ComputeBudget) -> ConsolidateReceipt:
        self._require_adapt("consolidate")
        self._ledger.consolidations += 1
        return ConsolidateReceipt(backend=self.backend_name, detail={"status": "noop_dev_oracle"})

    def query(self, req: QueryRequest) -> QueryResponse:
        if req.split != "DEV":
            raise SplitIsolationError(
                f"oracle_dev_only is strictly restricted to split='DEV'; refused split={req.split!r} for task={req.task_id!r}."
            )
        t0 = time.perf_counter()
        self._ledger.queries += 1
        hint = self._hints.get(req.task_id, "")
        if not hint:
            return QueryResponse(
                text_payload="", token_count=0, provenance_ids=[], latency_s=round(time.perf_counter() - t0, 5), abstained=True,
                backend_meta={"backend": self.backend_name, "hint_found": False},
            )
        payload, tok_cnt = truncate_to_tokens(f"[DEV_ORACLE_HINT {req.task_id}] {hint}", req.max_tokens)
        return QueryResponse(
            text_payload=payload,
            token_count=tok_cnt,
            provenance_ids=[f"oracle_dev:{req.task_id}"],
            latency_s=round(time.perf_counter() - t0, 5),
            abstained=False,
            backend_meta={"backend": self.backend_name, "hint_found": True},
        )

    def reset(self, scope: ResetScope = "full") -> ResetReceipt:
        self._load_hints()
        return ResetReceipt(backend=self.backend_name, scope=scope, baseline_sha256=sha256_bytes(b"oracle_dev_only:base"))

    def snapshot(self, tag: str, out_dir: str) -> SnapshotManifest:
        bdir = prepare_bundle_dir(out_dir, tag)
        (bdir / "oracle_meta.json").write_text(json.dumps({"hints_path": str(self.hints_path)}), encoding="utf-8")
        manifest = SnapshotManifest(backend=self.backend_name, tag=tag, mode=self._mode, bundle_dir=str(bdir))
        manifest, _ = seal_manifest(manifest, bdir)
        return manifest

    def restore(self, manifest_path: str, expected_sha256: str | None = None) -> RestoreReceipt:
        manifest, bdir = load_and_verify_manifest(manifest_path, self.backend_name, expected_sha256)
        obj = json.loads((bdir / "oracle_meta.json").read_text(encoding="utf-8"))
        self.hints_path = Path(obj["hints_path"])
        self._load_hints()
        self.set_mode(manifest.mode)
        return RestoreReceipt(
            backend=self.backend_name, tag=manifest.tag, mode=self._mode, manifest_sha256=manifest.manifest_sha256, restored_files=len(manifest.files)
        )
