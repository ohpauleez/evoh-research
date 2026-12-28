#!/usr/bin/env python3
"""Step 7: Stdlib-only artifact, hash, link, syntax, secret, and scoped git validator for h1-h2-memory-feasibility."""
from __future__ import annotations

import hashlib
import json
import py_compile
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK_DIR = ROOT / "work" / "h1-h2-memory-feasibility"
PAPERS_DIR = ROOT / "references" / "papers" / "h1-h2-memory"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_json_files() -> dict:
    json_paths = sorted(WORK_DIR.glob("data/**/*.json")) + [PAPERS_DIR / "manifest.json"]
    required = [
        WORK_DIR / "data" / "environment.json",
        WORK_DIR / "data" / "mechanism-audit.json",
        WORK_DIR / "data" / "candidate-models.json",
        WORK_DIR / "data" / "benchmarks" / "rocm-probe.json",
        WORK_DIR / "data" / "benchmarks" / "serving.json",
        WORK_DIR / "data" / "benchmarks" / "memo-lora.json",
        WORK_DIR / "data" / "benchmarks" / "state-and-idbd.json",
        WORK_DIR / "data" / "cloud-runs.json",
        WORK_DIR / "data" / "cloud-pricing.json",
        WORK_DIR / "data" / "provider-pricing.json",
        WORK_DIR / "data" / "cost-scenarios.json",
        WORK_DIR / "data" / "feasibility-matrix.json",
        PAPERS_DIR / "manifest.json",
    ]
    missing = [str(p.relative_to(ROOT)) for p in required if not p.is_file()]
    errors = []
    checked = 0
    for p in json_paths:
        if p.name == "validation.json":
            continue
        try:
            json.loads(p.read_text(encoding="utf-8"))
            checked += 1
        except Exception as exc:
            errors.append({"path": str(p.relative_to(ROOT)), "error": str(exc)})
    return {"pass": not missing and not errors, "checked_count": checked, "missing": missing, "errors": errors}


def check_manifest_hashes() -> dict:
    manifest = json.loads((PAPERS_DIR / "manifest.json").read_text(encoding="utf-8"))
    verified = 0
    mismatches = []
    missing_tracked = []
    for rec in manifest.get("papers", []):
        for key_p, key_h in (("pdf_path", "pdf_sha256"), ("txt_path", "txt_sha256")):
            rel = rec.get(key_p)
            exp = rec.get(key_h)
            if rel and exp:
                p = ROOT / rel
                if p.is_file():
                    got = sha256_file(p)
                    if got != exp:
                        mismatches.append({"path": rel, "expected": exp, "got": got})
                    else:
                        verified += 1
    for snap in manifest.get("snapshots", []):
        rel = snap.get("path")
        exp = snap.get("sha256")
        p = ROOT / rel
        if not p.is_file():
            missing_tracked.append(rel)
        else:
            got = sha256_file(p)
            if got != exp:
                mismatches.append({"path": rel, "expected": exp, "got": got})
            else:
                verified += 1
    return {
        "pass": not mismatches and not missing_tracked and verified > 0,
        "verified_hashes": verified,
        "mismatches": mismatches,
        "missing_tracked_snapshots": missing_tracked,
    }


def check_coverage() -> dict:
    audit = json.loads((WORK_DIR / "data" / "mechanism-audit.json").read_text(encoding="utf-8"))
    cands = json.loads((WORK_DIR / "data" / "candidate-models.json").read_text(encoding="utf-8"))
    matrix = json.loads((WORK_DIR / "data" / "feasibility-matrix.json").read_text(encoding="utf-8"))
    serving = json.loads((WORK_DIR / "data" / "benchmarks" / "serving.json").read_text(encoding="utf-8"))

    families_present = {m["family"] for m in audit.get("h2_adaptive_memory_families", [])}
    required_families = {
        "1_gradient_parametric",
        "2_native_dynamic_state",
        "3_compact_context_state",
        "4_online_continual_plasticity",
    }
    baselines_present = {b["id"] for b in audit.get("mandatory_nonparametric_and_h1_baselines", [])}
    required_baselines = {
        "no-memory",
        "equal-compute-inference",
        "episodic-rag",
        "structured-procedural-docs",
    }
    exec_ids = {e["id"] for e in cands.get("executive_and_specialist_candidates", [])}
    required_models = {"muse-glimmer-1.5-30b", "dr-tulu2-4b", "nemotron-dory2.0-4b"}
    has_sub1b_mem = any(m.get("fits_1b_ideal") is True for m in cands.get("memory_model_candidates", []))
    has_coresidency = (
        serving.get("coresidency_and_swap", {}).get("coresident_4b_plus_0.5b", {}).get("status") == "ok"
        and serving.get("coresidency_and_swap", {}).get("sequential_swap", {}).get("status") == "ok"
    )
    matrix_ids = {m["id"] for m in matrix.get("mechanisms", [])}

    missing_families = sorted(required_families - families_present)
    missing_baselines = sorted(required_baselines - baselines_present)
    missing_models = sorted(required_models - exec_ids)
    return {
        "pass": (
            not missing_families
            and not missing_baselines
            and not missing_models
            and has_sub1b_mem
            and has_coresidency
            and len(matrix_ids) >= 10
        ),
        "missing_h2_families": missing_families,
        "missing_baselines": missing_baselines,
        "missing_required_models": missing_models,
        "has_sub1b_memory_candidates": has_sub1b_mem,
        "has_coresidency_and_swap_evidence": has_coresidency,
        "matrix_mechanism_count": len(matrix_ids),
    }


def check_markdown_links() -> dict:
    md_files = sorted(WORK_DIR.glob("*.md")) + sorted(WORK_DIR.glob("data/*.md")) + [PAPERS_DIR / "README.md"]
    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    broken = []
    checked = 0
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        # Strip fenced code blocks
        cleaned = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        for m in link_re.finditer(cleaned):
            raw = m.group(1).strip()
            if raw.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target_part = raw.split("#", 1)[0]
            if not target_part:
                continue
            checked += 1
            resolved = (md.parent / target_part).resolve()
            if not resolved.exists():
                broken.append({"source": str(md.relative_to(ROOT)), "link": raw})
    return {"pass": not broken, "checked_links": checked, "broken": broken}


def check_python_syntax() -> dict:
    scripts = sorted(WORK_DIR.glob("scripts/*.py")) + [WORK_DIR / "validate-artifacts.py"]
    errors = []
    for sp in scripts:
        try:
            py_compile.compile(str(sp), doraise=True)
        except Exception as exc:
            errors.append({"script": str(sp.relative_to(ROOT)), "error": str(exc)})
    return {"pass": not errors and len(scripts) >= 5, "checked_scripts": len(scripts), "errors": errors}


def check_secrets() -> dict:
    # Anchored token-shape patterns (avoid false positives on paths like hf_cache or words like task-/disk-)
    patterns = [
        ("aws_secret_key", re.compile(r"AWS_SECRET_ACCESS_KEY\s*=\s*\S+")),
        ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
        ("runpod_key", re.compile(r"RUNPOD_API_KEY\s*=\s*['\"]?[A-Za-z0-9_\-]{12,}")),
        ("vast_key", re.compile(r"VAST_API_KEY\s*=\s*['\"]?[A-Za-z0-9_\-]{12,}")),
        ("openai_anthropic_sk", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b")),
        ("github_pat", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
        ("hf_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ]
    scan_files = (
        sorted(WORK_DIR.glob("data/**/*.json"))
        + sorted(WORK_DIR.glob("data/logs/*.txt"))
        + sorted(WORK_DIR.glob("*.md"))
        + sorted(WORK_DIR.glob("data/*.md"))
    )
    hits = []
    for fp in scan_files:
        if fp.name == "validation.json":
            continue
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for pname, rx in patterns:
            if rx.search(txt):
                hits.append({"file": str(fp.relative_to(ROOT)), "pattern": pname})
    return {"pass": not hits, "scanned_files": len(scan_files), "hits": hits}


def check_git_cleanliness() -> dict:
    ignore_ok = subprocess.run(
        ["git", "check-ignore", "-q", "tooling/h1-h2-feasibility"], cwd=ROOT
    ).returncode == 0
    diff_chk = subprocess.run(
        ["git", "diff", "--check", "--", "work/h1-h2-memory-feasibility", "references/papers/h1-h2-memory"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    status_proc = subprocess.run(
        [
            "git",
            "status",
            "--short",
            "-uall",
            "--",
            "work/h1-h2-memory-feasibility",
            "references/papers/h1-h2-memory",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    forbidden_exts = (".pdf", ".safetensors", ".gguf", ".bin", ".pt", ".whl")
    forbidden_hits = []
    for line in status_proc.stdout.splitlines():
        rel = line[3:].strip()
        if rel.endswith(forbidden_exts) or "/.venv/" in rel or rel.endswith(".venv"):
            forbidden_hits.append(rel)

    # Also verify tooling storage stays below operator's 100 GB hard cap
    du_proc = subprocess.run(["du", "-sb", str(ROOT / "tooling" / "h1-h2-feasibility")], capture_output=True, text=True)
    tooling_gb = round(int(du_proc.stdout.split()[0]) / (1024**3), 2) if du_proc.returncode == 0 else None

    return {
        "pass": ignore_ok and diff_chk.returncode == 0 and not forbidden_hits and (tooling_gb is None or tooling_gb < 100.0),
        "tooling_gitignored": ignore_ok,
        "git_diff_check_ok": diff_chk.returncode == 0,
        "git_diff_check_output": diff_chk.stdout.strip(),
        "forbidden_unignored_files": forbidden_hits,
        "tooling_storage_gib": tooling_gb,
        "under_100gb_cap": (tooling_gb is not None and tooling_gb < 100.0),
    }


def main() -> int:
    checks = {
        "json_validity": check_json_files(),
        "manifest_sha256": check_manifest_hashes(),
        "scope_coverage": check_coverage(),
        "markdown_links": check_markdown_links(),
        "python_syntax": check_python_syntax(),
        "secret_scan": check_secrets(),
        "scoped_git_and_storage": check_git_cleanliness(),
    }
    all_pass = all(c["pass"] for c in checks.values())
    report = {"schema": "evoh.h1_h2_validation/v1", "overall_pass": all_pass, "checks": checks}
    out_path = WORK_DIR / "data" / "validation.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
