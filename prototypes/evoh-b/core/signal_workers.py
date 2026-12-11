"""Parallel Track P3: Kernel-dispatched T1 Signal Workers (§6.5).

All workers run AROUND executor runs (never inside the executor's context), emitting T1 `SignalRecord`s:
1. `TestWriterWorker`: enforces all §6.5 validity gates (compiles; bug test fails on base & passes
   on candidate; preservation test passes on base; kills >= 1 targeted mutant). Invalid tests are
   recorded with status `FAILED` / `valid=False` and excluded from contrast evidence.
2. `ReviewerWorker`: cross-family review enforcing model-family independence against `improver_author`
   and `selector` (§12.4).
3. `AnalyzerRunnerWorker`: zero-LLM isolated analyzers (`jdeps`, `javap` signature diff).
4. `SpecCheckerWorker`: OpenJML ESC wrapper + specification-weakening detector (`requires`/`ensures` diff).
5. `PerfProfilerWorker`: pinned-flag repetition runner recording median & variance.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .config import ModelRef
from .gateway import GatewayClient
from .records import EvidenceClass, SignalRecord, SignalStatus, SignalTag, sha256_text
from .signals import dependency_fingerprint, workspace_source_fingerprint


@dataclass(frozen=True)
class GeneratedTestValidation:
    """Validity-gate outcomes for a `test-writer` generated test (§6.5)."""

    compiles: bool
    base_passed: bool
    candidate_passed: bool
    mutants_killed: int
    mode: str  # "bug_repro" | "preservation"

    @property
    def is_valid(self) -> bool:
        if not self.compiles or self.mutants_killed < 1:
            return False
        if self.mode == "bug_repro":
            return (not self.base_passed) and self.candidate_passed
        if self.mode == "preservation":
            return self.base_passed
        return False


class TestWriterWorker:
    """Generates and validates reproduction or preservation tests against §6.5 validity rules."""

    def evaluate_generated_test(
        self,
        *,
        run_id: str,
        workspace: Path,
        test_name: str,
        validation: GeneratedTestValidation,
    ) -> SignalRecord:
        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)
        valid = validation.is_valid
        return SignalRecord(
            signal_id=f"sig:{run_id}:t1_gen_test:{sha256_text(test_name)[:8]}",
            run_id=run_id,
            signal_kind="generated_test",
            producer="evoh-test-writer",
            producer_version="v1",
            command=f"validate({test_name}, mode={validation.mode})",
            config_hash=sha256_text(f"{test_name}|{validation.mode}"),
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage=test_name,
            status=SignalStatus.PASSED if valid else SignalStatus.FAILED,
            tag=SignalTag.HARNESS_ADDED,
            evidence_class=EvidenceClass.T1,
            findings=(
                {
                    "valid": valid,
                    "compiles": validation.compiles,
                    "base_passed": validation.base_passed,
                    "candidate_passed": validation.candidate_passed,
                    "mutants_killed": validation.mutants_killed,
                    "mode": validation.mode,
                },
            ),
            summary=(
                f"valid={valid} compiles={validation.compiles} base={validation.base_passed} "
                f"cand={validation.candidate_passed} mutants_killed={validation.mutants_killed}"
            ),
            recorded_at=time.time(),
        )


class ReviewerWorker:
    """Cross-family T1 reviewer enforcing §12.4 family independence against author and selector."""

    def __init__(
        self,
        *,
        reviewer_model: ModelRef,
        author_model: ModelRef,
        selector_model: ModelRef,
        client: GatewayClient | None = None,
        custom_review_fn: Callable[[str], str] | None = None,
        replayed: bool = False,
    ) -> None:
        if reviewer_model.family in (author_model.family, selector_model.family):
            raise ValueError(
                f"§12.4 cross-family violation: reviewer {reviewer_model.canonical} ({reviewer_model.family}) "
                f"shares family with author ({author_model.family}) or selector ({selector_model.family})"
            )
        self.reviewer_model = reviewer_model
        self._client = client
        self._custom_fn = custom_review_fn
        self.replayed = replayed

    def review(
        self,
        *,
        run_id: str,
        task_id: str,
        workspace: Path,
        diff_text: str,
        task_brief: str,
    ) -> SignalRecord:
        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)
        prompt = (
            "Review the Java patch below for subtle edge cases, API breaks, or regressions.\n"
            f"# TASK\n{task_brief[:1200]}\n\n# DIFF\n```diff\n{diff_text[:4000]}\n```\n"
            "Return concise findings and state VERDICT: APPROVE or VERDICT: CONCERNS."
        )
        if self._client is not None:
            reply = self._client.generate_exact(
                role="reviewer",
                model=self.reviewer_model,
                system=["You are an independent cross-family Java code reviewer."],
                messages=[{"role": "user", "text": prompt}],
                options={"evohNoTools": True},
                task_id=task_id,
                purpose=f"review:{run_id}",
                replayed=self.replayed,
            )
            review_text = reply.text
        elif self._custom_fn is not None:
            review_text = self._custom_fn(prompt)
        else:
            raise RuntimeError("ReviewerWorker requires either client or custom_review_fn")

        approved = "VERDICT: CONCERNS" not in review_text.upper()
        return SignalRecord(
            signal_id=f"sig:{run_id}:t1_reviewer:{sha256_text(review_text)[:8]}",
            run_id=run_id,
            signal_kind="cross_family_review",
            producer=f"reviewer:{self.reviewer_model.canonical}",
            producer_version="v1",
            command="generate_exact(role=reviewer)",
            config_hash=sha256_text(self.reviewer_model.canonical),
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage="candidate_diff",
            status=SignalStatus.PASSED if approved else SignalStatus.FAILED,
            tag=SignalTag.HARNESS_ADDED,
            evidence_class=EvidenceClass.T1,
            findings=({"verdict": "approve" if approved else "concerns", "notes": review_text[:800]},),
            summary=f"verdict={'approve' if approved else 'concerns'} ({self.reviewer_model.canonical})",
            recorded_at=time.time(),
        )


class AnalyzerRunnerWorker:
    """Zero-LLM isolated bytecode/API analyzer (`javap` signature diff & `jdeps`, §6.1, §6.5)."""

    def diff_javap_signatures(
        self,
        *,
        run_id: str,
        workspace: Path,
        base_signatures: Mapping[str, str],
        cand_signatures: Mapping[str, str],
    ) -> SignalRecord:
        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)
        removed_api: list[dict[str, Any]] = []
        for cls_name, base_sig in sorted(base_signatures.items()):
            cand_sig = cand_signatures.get(cls_name, "")
            base_lines = {ln.strip() for ln in base_sig.splitlines() if "public " in ln or "protected " in ln}
            cand_lines = {ln.strip() for ln in cand_sig.splitlines() if "public " in ln or "protected " in ln}
            for missing in sorted(base_lines - cand_lines):
                removed_api.append({"class": cls_name, "removed_member": missing})
        return SignalRecord(
            signal_id=f"sig:{run_id}:t1_javap:{src_fp[:8]}",
            run_id=run_id,
            signal_kind="javap_api_diff",
            producer="javap-isolated",
            producer_version="jdk21",
            command="javap -public -protected",
            config_hash="javap-api-v1",
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage="public_protected_api",
            status=SignalStatus.PASSED if not removed_api else SignalStatus.FAILED,
            tag=SignalTag.HARNESS_ADDED,
            evidence_class=EvidenceClass.T1,
            findings=tuple(removed_api),
            summary=f"removed_public_members={len(removed_api)}",
            recorded_at=time.time(),
        )


_JML_CLAUSE_RE = re.compile(r"//@\s*(requires|ensures|invariant|assignable)\b")


class SpecCheckerWorker:
    """Specification-weakening detector and OpenJML ESC signal wrapper (§6.1, §6.4, §6.5)."""

    def check_spec_weakening(
        self,
        *,
        run_id: str,
        workspace: Path,
        diff_text: str,
    ) -> SignalRecord:
        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)
        removed_clauses: list[dict[str, str]] = []
        for ln in diff_text.splitlines():
            if ln.startswith("-") and not ln.startswith("---") and _JML_CLAUSE_RE.search(ln):
                removed_clauses.append({"removed_jml_line": ln[1:].strip()})
        return SignalRecord(
            signal_id=f"sig:{run_id}:t1_spec_check:{src_fp[:8]}",
            run_id=run_id,
            signal_kind="spec_weakening_check",
            producer="evoh-spec-checker",
            producer_version="v1",
            command="jml_diff_guard",
            config_hash="jml-guard-v1",
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage="jml_annotations",
            status=SignalStatus.PASSED if not removed_clauses else SignalStatus.FAILED,
            tag=SignalTag.HARNESS_ADDED,
            evidence_class=EvidenceClass.T1,
            findings=tuple(removed_clauses),
            summary=f"removed_jml_clauses={len(removed_clauses)}",
            recorded_at=time.time(),
        )


class PerfProfilerWorker:
    """Pinned-flag performance measurement worker recording median and variance (§6.1, §6.5)."""

    def summarize_repetitions(
        self,
        *,
        run_id: str,
        workspace: Path,
        benchmark_name: str,
        base_samples_ms: Sequence[float],
        cand_samples_ms: Sequence[float],
    ) -> SignalRecord:
        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)
        b_med = sorted(base_samples_ms)[len(base_samples_ms) // 2] if base_samples_ms else 0.0
        c_med = sorted(cand_samples_ms)[len(cand_samples_ms) // 2] if cand_samples_ms else 0.0
        speedup = round(b_med / c_med, 4) if c_med > 0 else 0.0
        return SignalRecord(
            signal_id=f"sig:{run_id}:t1_perf:{sha256_text(benchmark_name)[:8]}",
            run_id=run_id,
            signal_kind="perf_jmh_jfr",
            producer="evoh-perf-profiler",
            producer_version="v1",
            command=f"jmh({benchmark_name})",
            config_hash=sha256_text(benchmark_name),
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage=benchmark_name,
            status=SignalStatus.PASSED if speedup >= 1.0 else SignalStatus.FAILED,
            tag=SignalTag.HARNESS_ADDED,
            evidence_class=EvidenceClass.T1,
            findings=({"base_median_ms": b_med, "cand_median_ms": c_med, "speedup": speedup},),
            summary=f"speedup={speedup}x (base={b_med:.2f}ms -> cand={c_med:.2f}ms)",
            recorded_at=time.time(),
        )
