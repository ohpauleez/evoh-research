#!/usr/bin/env python3
"""Stdlib artifact validator & hygiene audit for `h1-h2-tier1-verified-suite-upgrade`."""
from __future__ import annotations

import argparse
import hashlib
import json
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM3_DIR = REPO_ROOT / "work" / "h1-h2-tier1-fixed-bank-study"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
DATA_DIR = ITEM_DIR / "data"
TOOLING_DIR = REPO_ROOT / "tooling"
VENV_PY = TOOLING_DIR / "h1-h2-feasibility" / ".venv" / "bin" / "python"
RUNS_TMP_ROOT = Path("/tmp/opencode/h1-h2-runs")

EVOH_AB_RE = re.compile(r"\b(evoh[-_]a|evoh[-_]b|prototypes/evoh-[ab])\b")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
SECRET_RE = re.compile(
    r"(AWS_SECRET_ACCESS_KEY\s*=|RUNPOD_API_KEY\s*=|VAST_API_KEY\s*=|"
    r"\bsk-[A-Za-z0-9_-]{20,}\b|\bghp_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b|"
    r"\bhf_[A-Za-z0-9]{20,}\b|Bearer\s+[0-9a-f]{32,})"
)


def chk(name: str, ok: bool, detail: Any = None) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify_self_hash(obj: dict[str, Any], key: str) -> bool:
    rec = obj.get(key)
    if not isinstance(rec, str) or len(rec) != 64:
        return False
    without = {k: v for k, v in obj.items() if k != key}
    calc = hashlib.sha256(json.dumps(without, sort_keys=True).encode("utf-8")).hexdigest()
    return calc == rec


def _du_bytes(path: Path) -> int:
    proc = subprocess.run(["du", "-sb", str(path)], capture_output=True, text=True, check=True)
    return int(proc.stdout.split()[0])


def _reconcile_v2_journal(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "reconciled_usd": 0.0, "unknown_topup_usd": 0.0, "total_committed_usd": 0.0}
    active: dict[str, float] = {}
    rec_usd = 0.0
    top_usd = 0.0
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        aid = str(r.get("attempt_id", ""))
        if r.get("kind") == "reserve":
            active[aid] = float(r.get("envelope_usd", 0.0))
        elif r.get("kind") == "settle":
            active.pop(aid, None)
            rec_usd += float(r.get("reconciled_usd", 0.0))
            if r.get("usage_reconciliation") == "unknown_partial":
                top_usd += float(r.get("unknown_topup_usd", 0.0))
    dangling = sum(active.values())
    return {
        "exists": True,
        "reconciled_usd": round(rec_usd, 6),
        "unknown_topup_usd": round(top_usd + dangling, 6),
        "dangling_reservations": len(active),
        "total_committed_usd": round(rec_usd + top_usd + dangling, 6),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Artifact validator for h1-h2-tier1-verified-suite-upgrade.")
    parser.add_argument("--mode", choices=("full", "step5-gate-pause"), default="full")
    args = parser.parse_args()
    checks: list[dict[str, Any]] = []

    # 1. Required JSON files & schemas + brief/handoff doc
    req_schemas = {
        "nagini-toolchain.json": "evoh.v2.nagini_toolchain/v1",
        "nagini-grader-tests.json": "evoh.v2.nagini_grader_tests/v1",
        "micro-probe-calibration.json": "evoh.v2.micro_probe/v1",
        "suite-v2-certification.json": "evoh.v2.suite_certification/v1",
        "archive-roundtrip.json": "evoh.v2.archive_roundtrip/v1",
        "dev-v2-calibration.json": "evoh.v2.dev_calibration/v1",
    }
    if args.mode == "full":
        req_schemas["protocol-spec-v2.json"] = "evoh.v2.protocol_spec/v1"
    parsed: dict[str, Any] = {}
    bad: list[str] = []
    for fname, exp in req_schemas.items():
        fp = DATA_DIR / fname
        if not fp.exists():
            bad.append(f"missing:{fname}")
            continue
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:
            bad.append(f"bad_json:{fname}:{exc}")
            continue
        parsed[fname] = obj
        if obj.get("schema") != exp:
            bad.append(f"bad_schema:{fname}:{obj.get('schema')}")
    req_doc = "handoff-to-item3.md" if args.mode == "full" else "calibration-gate-brief.md"
    if not (ITEM_DIR / req_doc).exists():
        bad.append(f"missing:{req_doc}")
    checks.append(chk("required_artifacts_and_schemas", not bad, {"mode": args.mode, "issues": bad}))

    # 2. Protocol seals (full mode) / archive-roundtrip seals (pause mode) + manifest self-hash + archive round-trip SHA-256
    manifest = json.loads((ITEM_DIR / "suite_v2" / "manifest.json").read_text(encoding="utf-8"))
    man_self_ok = verify_self_hash(manifest, "manifest_sha256")
    if args.mode == "full":
        ps2 = parsed.get("protocol-spec-v2.json", {})
        self_ok = verify_self_hash(ps2, "protocol_spec_v2_sha256")
        seal_mismatches = [
            rel for rel, exp in ps2.get("sealed_artifact_sha256", {}).items()
            if not (ITEM_DIR / rel).exists() or sha256_file(ITEM_DIR / rel) != exp
        ]
    else:
        art = parsed.get("archive-roundtrip.json", {})
        self_ok = bool(art.get("roundtrip_verification", {}).get("ok"))
        seal_mismatches = []
        for k in ("dev_archive", "heldout_archive"):
            info = art.get(k, {})
            rel = info.get("path", "")
            if not rel or not (ITEM_DIR / rel).exists() or sha256_file(ITEM_DIR / rel) != info.get("sha256"):
                seal_mismatches.append(rel or k)

    rt_mismatches: list[str] = []
    rt_checked = 0
    tmp = Path(tempfile.mkdtemp(prefix="v2_val_rt_", dir="/tmp/opencode"))
    try:
        subprocess.run(["tar", "--zstd", "-xf", str(ITEM_DIR / "suite-v2-dev.tar.zst"), "-C", str(tmp)], check=True)
        subprocess.run(["tar", "--zstd", "-xf", str(ITEM_DIR / "suite-v2-heldout.tar.zst"), "-C", str(tmp)], check=True)
        for ep in manifest["episodes"]:
            for rel, es in ep["starter_sha256"].items():
                fp = tmp / ep["starter_dir"] / rel
                if not fp.exists() or sha256_file(fp) != es:
                    rt_mismatches.append(f"{ep['episode_id']}:{rel}")
                rt_checked += 1
            for fk, hk in (("oracle_file", "oracle_sha256"), ("patch_file", "patch_sha256"), ("contract_harness_file", "contract_harness_sha256")):
                if ep.get(fk):
                    fp = tmp / ep[fk]
                    if not fp.exists() or sha256_file(fp) != ep[hk]:
                        rt_mismatches.append(f"{ep['episode_id']}:{fk}")
                    rt_checked += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    checks.append(
        chk(
            "protocol_seals_and_archive_roundtrip",
            self_ok and man_self_ok and not seal_mismatches and not rt_mismatches and rt_checked >= 550,
            {"mode": args.mode, "self_ok": self_ok, "man_self_ok": man_self_ok, "seal_mismatches": seal_mismatches, "rt_checked": rt_checked, "rt_mismatches": rt_mismatches[:10]},
        )
    )

    # 3. Suite certification, DEV calibration gate & spend journal (<= $10.00)
    cert = parsed.get("suite-v2-certification.json", {})
    cal = parsed.get("dev-v2-calibration.json", {})
    js = _reconcile_v2_journal(DATA_DIR / "spend-journal.jsonl")
    cert_ok = bool(cert.get("all_passed")) and cert.get("g_verify_gold_passed") == 108 and cert.get("g_diff_starter_rejected") == 108 and cert.get("g_mut_rejected") == 28
    gate = cal.get("admission_gate", {})
    if args.mode == "full":
        adm_ok = bool(gate.get("admitted"))
    else:
        nm_s = cal.get("no_memory_summaries", {})
        or_s = cal.get("oracle_diagnostic_summaries", {})
        adm_ok = (
            bool(gate.get("evaluated"))
            and nm_s.get("luna", {}).get("completed_valid") == 30
            and nm_s.get("sol", {}).get("completed_valid") == 30
            and nm_s.get("luna", {}).get("infra_errors") == 0
            and nm_s.get("sol", {}).get("infra_errors") == 0
            and or_s.get("luna", {}).get("total") == 10
            and or_s.get("sol", {}).get("total") == 10
            and (bool(gate.get("admitted")) is False and len(gate.get("reasons", [])) > 0)
        )
    spend_ok = js["exists"] and js["dangling_reservations"] == 0 and js["total_committed_usd"] <= 10.00 + 1e-6
    checks.append(
        chk(
            "certification_admission_and_budget",
            cert_ok and adm_ok and spend_ok,
            {"mode": args.mode, "cert_ok": cert_ok, "admission": gate, "spend_journal": js},
        )
    )

    # 4. Zero lingering working trees, zero HOLDOUT/VAULT IDs in DEV data, zero local 4B / headless runs
    lingering = [
        rel for rel in ("suite_v2/episodes", "suite_v2/oracles", "suite_v2/reference_patches", "suite_v2/families", "data/micro_probe")
        if (ITEM_DIR / rel).exists()
    ]
    ho_va_hits: list[str] = []
    forbid_exec: list[str] = []
    for fname in ("micro-probe-calibration.json", "dev-v2-calibration.json", "dev-v2_0-calibration-paused.json", "spend-journal.jsonl"):
        fp = DATA_DIR / fname
        if fp.exists():
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            if re.search(r"\bf[1-6]_(holdout|vault)_\d+", txt):
                ho_va_hits.append(fname)
            if '"local/Qwen/Qwen3-4B"' in txt or '"headless_cli_fallback"' in txt:
                forbid_exec.append(fname)
    checks.append(
        chk(
            "isolation_and_clean_working_trees",
            not lingering and not ho_va_hits and not forbid_exec,
            {"lingering": lingering, "ho_va_hits": ho_va_hits, "forbid_exec": forbid_exec},
        )
    )

    # 5. Item 2b / Item 3 immutability & Item 2b .venv intact
    g_2b = subprocess.run(["git", "diff", "--name-only", "--", "work/h1-h2-protocol-and-tier1-suite"], cwd=str(REPO_ROOT), capture_output=True, text=True)
    edited_2b = [l for l in g_2b.stdout.splitlines() if l.strip()]
    g_i3 = subprocess.run(["git", "diff", "--name-only", "--", "work/h1-h2-tier1-fixed-bank-study"], cwd=str(REPO_ROOT), capture_output=True, text=True)
    edited_i3 = [l for l in g_i3.stdout.splitlines() if l.strip()]
    i3_val_p = ITEM3_DIR / "data" / "validation.json"
    i3_val_ok = i3_val_p.exists() and bool(json.loads(i3_val_p.read_text(encoding="utf-8")).get("all_passed"))
    p_2b = subprocess.run(
        [str(VENV_PY), "-c", "import transformers, torch; assert transformers.__version__=='5.27.1' and torch.cuda.is_available(); print('OK')"],
        capture_output=True, text=True,
    )
    checks.append(
        chk(
            "upstream_immutability_and_rocm_venv",
            not edited_2b and not edited_i3 and i3_val_ok and p_2b.returncode == 0 and "OK" in p_2b.stdout,
            {"edited_2b": edited_2b, "edited_i3": edited_i3, "i3_val_ok": i3_val_ok, "venv_rc": p_2b.returncode},
        )
    )

    # 6. Python compile + live pytest + zero evoh-a/evoh-b imports
    py_files = sorted(p for p in ITEM_DIR.rglob("*.py") if "__pycache__" not in p.parts and "/data/runs/" not in str(p))
    comp_errs: list[str] = []
    evoh_hits: list[str] = []
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except Exception as exc:
            comp_errs.append(f"{pf.name}:{exc}")
        if pf.name != "validate-artifacts.py" and EVOH_AB_RE.search(pf.read_text(encoding="utf-8", errors="ignore")):
            evoh_hits.append(str(pf.relative_to(ITEM_DIR)))
    pt = subprocess.run(
        [str(VENV_PY), "-m", "pytest", "-q", "-p", "no:cacheprovider", str(ITEM_DIR / "tests" / "test_nagini_grader.py")],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=300,
    )
    checks.append(
        chk(
            "python_compile_pytest_and_isolation",
            not comp_errs and not evoh_hits and pt.returncode == 0,
            {"py_files": len(py_files), "comp_errs": comp_errs, "evoh_hits": evoh_hits, "pytest_rc": pt.returncode, "pytest_tail": (pt.stdout + pt.stderr).strip()[-250:]},
        )
    )

    # 7. Secret scan, leftover sandboxes, tooling < 100 GiB
    sec_hits: list[str] = []
    for sf in sorted(DATA_DIR.rglob("*")):
        if sf.is_file() and sf.name != "validation.json" and sf.stat().st_size < 8 * 1024 * 1024:
            if SECRET_RE.search(sf.read_text(encoding="utf-8", errors="ignore")):
                sec_hits.append(str(sf.relative_to(ITEM_DIR)))
    leftover = [str(p) for p in RUNS_TMP_ROOT.rglob("*")] if RUNS_TMP_ROOT.exists() else []
    tooling_gib = round(_du_bytes(TOOLING_DIR) / (1024.0**3), 4)
    checks.append(
        chk(
            "secrets_sandboxes_and_storage",
            not sec_hits and not leftover and tooling_gib < 100.0,
            {"sec_hits": sec_hits, "leftover": leftover, "tooling_gib": tooling_gib},
        )
    )

    # 8. Markdown links & git hygiene
    broken: list[str] = []
    for md in sorted(ITEM_DIR.glob("*.md")):
        for tgt in MD_LINK_RE.findall(md.read_text(encoding="utf-8")):
            if tgt.startswith(("http://", "https://", "mailto:", "#")):
                continue
            clean = tgt.split("#", 1)[0]
            if clean and not (md.parent / clean).resolve().exists():
                broken.append(f"{md.name}->{tgt}")
    gi_ok = (ITEM_DIR / ".gitignore").exists() and "/data/runs/" in (ITEM_DIR / ".gitignore").read_text(encoding="utf-8")
    gs = subprocess.run(["git", "status", "--short", "-uall", "--", "work/h1-h2-tier1-verified-suite-upgrade"], cwd=str(REPO_ROOT), capture_output=True, text=True)
    leaked = [l for l in gs.stdout.splitlines() if any(b in l for b in ("/data/runs/", "/episodes/", "/oracles/", "/families/", ".venv"))]
    gd = subprocess.run(["git", "diff", "--check", "--", "work/h1-h2-tier1-verified-suite-upgrade"], cwd=str(REPO_ROOT), capture_output=True, text=True)
    checks.append(
        chk(
            "markdown_links_and_git_hygiene",
            not broken and gi_ok and not leaked and gd.returncode == 0,
            {"broken": broken, "gi_ok": gi_ok, "leaked": leaked, "diff_rc": gd.returncode},
        )
    )

    all_passed = all(c["ok"] for c in checks)
    rep = {
        "schema": "evoh.v2.validation/v1",
        "mode": args.mode,
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_passed": all_passed,
        "passed_count": sum(1 for c in checks if c["ok"]),
        "total_checks": len(checks),
        "checks": checks,
    }
    (DATA_DIR / "validation.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    for c in checks:
        print(f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}", flush=True)
    print(f"Validation: {rep['passed_count']}/{rep['total_checks']} passed (all_passed={all_passed})", flush=True)
    if not all_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
