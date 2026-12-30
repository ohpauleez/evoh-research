#!/usr/bin/env python3
"""Step 1: Qualify isolated `nagini==1.3.1` + bundled Z3 4.8.7 + OpenJDK 17 + `bwrap`
with positive, negative, raw-TypeError, and AST-erased `pytest` controls."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
TOOLING_DIR = REPO_ROOT / "tooling"
FEAS_TOOLING = TOOLING_DIR / "h1-h2-feasibility"
NAGINI_VENV = FEAS_TOOLING / "toolchains" / "nagini-venv"
JAVA17_HOME = Path("/usr/lib/jvm/java-17-openjdk-amd64")

sys.path.insert(0, str(ITEM2B_DIR / "src"))
sys.path.insert(0, str(ITEM_DIR / "src"))

from harness.sandbox import run_in_bwrap  # noqa: E402
from nagini_runtime_strip import copy_erased_package_tree  # noqa: E402

POSITIVE_MODULE_SRC = """from typing import List
from nagini_contracts.contracts import *


@Ghost
def _ghost_nonneg_lemma(n: int) -> None:
    Requires(n >= 0)
    Ensures(n >= 0)
    Assert(n >= 0)


def count_positive(xs: List[int]) -> int:
    Requires(Acc(list_pred(xs)))
    Ensures(Acc(list_pred(xs)))
    Ensures(len(xs) == Old(len(xs)))
    Ensures(Result() >= 0 and Result() <= len(xs))
    count = 0
    i = 0
    n = len(xs)
    while i < n:
        Invariant(Acc(list_pred(xs)))
        Invariant(n == len(xs))
        Invariant(0 <= i and i <= n)
        Invariant(0 <= count and count <= i)
        Invariant(len(ToSeq(xs)) == n)
        if xs[i] > 0:
            count += 1
        i += 1
    _ghost_nonneg_lemma(count)
    return count
"""

NEGATIVE_MODULE_SRC = """from typing import List
from nagini_contracts.contracts import *


def count_positive_broken(xs: List[int]) -> int:
    Requires(Acc(list_pred(xs)))
    Ensures(Acc(list_pred(xs)))
    Ensures(Result() >= 0 and Result() <= len(xs))
    count = 0
    i = 0
    while i < len(xs):
        if xs[i] > 0:
            count += 2
        i += 1
    return count
"""

TEST_SRC = """from smoke_pkg.mod import count_positive

def test_count_positive_basic() -> None:
    assert count_positive([-3, 0, 1, 5, -1, 2]) == 3

def test_count_positive_empty() -> None:
    assert count_positive([]) == 0
"""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _mem_available_gib() -> float:
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return round(int(line.split()[1]) / (1024.0 * 1024.0), 4)
    return 0.0


def _du_bytes(path: Path) -> int:
    proc = subprocess.run(["du", "-sb", str(path)], capture_output=True, text=True, check=True)
    return int(proc.stdout.split()[0])


def main() -> None:
    log_lines: list[str] = []

    def log(msg: str) -> None:
        print(msg, flush=True)
        log_lines.append(msg)

    log("=== Step 1: Nagini 1.3.1 Toolchain & bwrap Qualification ===")
    nagini_bin = NAGINI_VENV / "bin" / "nagini"
    nagini_py = NAGINI_VENV / "bin" / "python"
    z3_candidates = [
        NAGINI_VENV / "bin" / "z3",
        *sorted((NAGINI_VENV / "lib").rglob("z3/bin/z3")),
    ]
    z3_bin = next((p for p in z3_candidates if p.exists() and os.access(p, os.X_OK)), None)
    assert nagini_bin.exists(), f"Missing nagini bin: {nagini_bin}"
    assert z3_bin is not None, f"Missing bundled z3 binary under {NAGINI_VENV}"
    assert JAVA17_HOME.exists(), f"Missing OpenJDK 17 at {JAVA17_HOME}"

    z3_ver_proc = subprocess.run([str(z3_bin), "--version"], capture_output=True, text=True, check=True)
    z3_ver = z3_ver_proc.stdout.strip()
    z3_sha = sha256_file(z3_bin)

    backends_proc = subprocess.run(
        [str(nagini_py), "-c", "import os, nagini_translation.resources as r; d=os.path.join(os.path.dirname(r.__file__),'backends'); print(d); print('\\n'.join(sorted(os.listdir(d))))"],
        capture_output=True,
        text=True,
        check=True,
    )
    b_lines = [l.strip() for l in backends_proc.stdout.splitlines() if l.strip()]
    backends_dir = b_lines[0]
    backend_jars = [x for x in b_lines[1:] if x.endswith(".jar")]
    log(f"Nagini: {nagini_bin} | Z3: {z3_bin} ({z3_ver}) | Viper JARs: {backend_jars}")

    tmp_root = Path(tempfile.mkdtemp(prefix="evoh_nagini_step1_", dir="/tmp/opencode"))
    try:
        ws = tmp_root / "ws"
        (ws / "smoke_pkg").mkdir(parents=True)
        (ws / "smoke_pkg" / "__init__.py").write_text("", encoding="utf-8")
        pos_file = ws / "smoke_pkg" / "mod.py"
        neg_file = ws / "smoke_pkg" / "broken.py"
        pos_file.write_text(POSITIVE_MODULE_SRC, encoding="utf-8")
        neg_file.write_text(NEGATIVE_MODULE_SRC, encoding="utf-8")
        (ws / "test_smoke.py").write_text(TEST_SRC, encoding="utf-8")

        # 1. Direct Nagini positive check
        env_direct = os.environ.copy()
        env_direct["JAVA_HOME"] = str(JAVA17_HOME)
        t0 = time.perf_counter()
        p_direct = subprocess.run(
            [str(nagini_bin), "--verifier=silicon", f"--z3={z3_bin}", str(pos_file)],
            cwd=str(ws),
            env=env_direct,
            capture_output=True,
            text=True,
            timeout=90.0,
        )
        direct_s = round(time.perf_counter() - t0, 3)
        direct_out = (p_direct.stdout + "\n" + p_direct.stderr).strip()
        direct_ok = p_direct.returncode == 0 and "Verification successful" in direct_out and "Verification failed" not in direct_out
        log(f"Direct positive Nagini: ok={direct_ok} rc={p_direct.returncode} wall={direct_s}s")
        if not direct_ok:
            log(direct_out[-1200:])

        # 2. bwrap Nagini positive check
        abs_nag = os.path.abspath(str(nagini_bin))
        abs_z3 = os.path.abspath(str(z3_bin))
        abs_py = os.path.abspath(str(nagini_py))
        t1 = time.perf_counter()
        b_pos = run_in_bwrap(
            f"JAVA_HOME='{JAVA17_HOME}' MYPYPATH=/workspace '{abs_nag}' --verifier=silicon --z3='{abs_z3}' /workspace/smoke_pkg/mod.py",
            ws,
            timeout_s=90.0,
            venv_dir=NAGINI_VENV,
        )
        bwrap_pos_s = round(time.perf_counter() - t1, 3)
        b_pos_out = (b_pos["stdout"] + "\n" + b_pos["stderr"]).strip()
        bwrap_pos_ok = b_pos["returncode"] == 0 and "Verification successful" in b_pos_out and "Verification failed" not in b_pos_out
        log(f"bwrap positive Nagini: ok={bwrap_pos_ok} rc={b_pos['returncode']} wall={bwrap_pos_s}s")
        if not bwrap_pos_ok:
            log(b_pos_out[-1200:])

        # 3. bwrap Nagini negative check (must FAIL!)
        t2 = time.perf_counter()
        b_neg = run_in_bwrap(
            f"JAVA_HOME='{JAVA17_HOME}' MYPYPATH=/workspace '{abs_nag}' --verifier=silicon --z3='{abs_z3}' /workspace/smoke_pkg/broken.py",
            ws,
            timeout_s=90.0,
            venv_dir=NAGINI_VENV,
        )
        bwrap_neg_s = round(time.perf_counter() - t2, 3)
        b_neg_out = (b_neg["stdout"] + "\n" + b_neg["stderr"]).strip()
        bwrap_neg_ok = (b_neg["returncode"] != 0 or "Verification failed" in b_neg_out) and "Verification successful" not in b_neg_out
        log(f"bwrap negative Nagini (must fail): ok={bwrap_neg_ok} rc={b_neg['returncode']} wall={bwrap_neg_s}s")

        # 4. Raw runtime control (confirm raw Nagini annotations crash pytest with TypeError!)
        b_raw_pt = run_in_bwrap(
            f"PYTHONPATH=/workspace '{abs_py}' -m pytest -q -p no:cacheprovider /workspace/test_smoke.py",
            ws,
            timeout_s=30.0,
            venv_dir=NAGINI_VENV,
        )
        raw_out = (b_raw_pt["stdout"] + "\n" + b_raw_pt["stderr"]).strip()
        raw_crashes_as_expected = b_raw_pt["returncode"] != 0 and ("TypeError" in raw_out or "NotImplementedError" in raw_out)
        log(f"Raw un-erased pytest crashes as expected: ok={raw_crashes_as_expected} rc={b_raw_pt['returncode']}")

        # 5. AST-erased pytest control inside bwrap (must PASS!)
        ws_erased = tmp_root / "ws_erased"
        ws_erased.mkdir(parents=True)
        prov = copy_erased_package_tree(ws, ws_erased, ["smoke_pkg/**/*.py"])
        shutil.copy2(ws / "test_smoke.py", ws_erased / "test_smoke.py")
        b_erased_pt = run_in_bwrap(
            f"PYTHONPATH=/workspace '{abs_py}' -m pytest -q -p no:cacheprovider /workspace/test_smoke.py",
            ws_erased,
            timeout_s=30.0,
            venv_dir=NAGINI_VENV,
        )
        erased_out = (b_erased_pt["stdout"] + "\n" + b_erased_pt["stderr"]).strip()
        erased_pt_ok = b_erased_pt["returncode"] == 0 and "2 passed" in erased_out
        log(f"AST-erased pytest inside bwrap: ok={erased_pt_ok} rc={b_erased_pt['returncode']} ({erased_out.splitlines()[-1] if erased_out else ''})")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    # 6. Verify Item 2b .venv untouched & resources
    item2b_py = FEAS_TOOLING / ".venv" / "bin" / "python"
    p_2b = subprocess.run(
        [str(item2b_py), "-c", "import transformers, torch; print(transformers.__version__, torch.cuda.is_available())"],
        capture_output=True,
        text=True,
        check=True,
    )
    item2b_intact = "5.27.1 True" in p_2b.stdout

    tooling_bytes = _du_bytes(TOOLING_DIR)
    tooling_gib = round(tooling_bytes / (1024.0**3), 4)
    nagini_venv_mib = round(_du_bytes(NAGINI_VENV) / (1024.0**2), 2)
    mem_avail_gib = _mem_available_gib()

    all_passed = all(
        [
            direct_ok,
            bwrap_pos_ok,
            bwrap_neg_ok,
            raw_crashes_as_expected,
            erased_pt_ok,
            item2b_intact,
            tooling_gib < 100.0,
            mem_avail_gib >= 2.0,
            len(backend_jars) >= 1,
        ]
    )

    report = {
        "schema": "evoh.v2.nagini_toolchain/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_passed": all_passed,
        "nagini_version": "1.3.1",
        "nagini_license": "MPL-2.0",
        "nagini_venv_rel": str(NAGINI_VENV.relative_to(REPO_ROOT)),
        "nagini_venv_mib": nagini_venv_mib,
        "java17_home": str(JAVA17_HOME),
        "bundled_z3_rel": str(z3_bin.relative_to(REPO_ROOT)),
        "bundled_z3_version": z3_ver,
        "bundled_z3_sha256": z3_sha,
        "viper_backend_jars": backend_jars,
        "controls": {
            "direct_positive_ok": direct_ok,
            "direct_positive_wall_s": direct_s,
            "bwrap_positive_ok": bwrap_pos_ok,
            "bwrap_positive_wall_s": bwrap_pos_s,
            "bwrap_negative_ok": bwrap_neg_ok,
            "bwrap_negative_wall_s": bwrap_neg_s,
            "raw_pytest_crashes_as_expected": raw_crashes_as_expected,
            "ast_erased_pytest_bwrap_ok": erased_pt_ok,
            "erased_provenance_files": len(prov),
        },
        "item2b_venv_intact": item2b_intact,
        "resources": {
            "tooling_bytes": tooling_bytes,
            "tooling_gib": tooling_gib,
            "tooling_cap_gib": 100.0,
            "mem_available_gib": mem_avail_gib,
        },
    }
    (ITEM_DIR / "data" / "logs").mkdir(parents=True, exist_ok=True)
    (ITEM_DIR / "data" / "nagini-toolchain.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (ITEM_DIR / "data" / "logs" / "step1-nagini-qual.txt").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    log(
        f"Step 1 summary: all_passed={all_passed} nagini_venv={nagini_venv_mib} MiB "
        f"tooling={tooling_gib:.3f} GiB (<100) MemAvailable={mem_avail_gib:.3f} GiB"
    )
    if not all_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
