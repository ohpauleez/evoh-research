#!/usr/bin/env python3
"""Step 3 verification runner: builds & tests strict TS OpenCode V2 plugin (`tsc --strict` + `node --test`)
and runs pytest isolation/adversarial-grader/fallback/H1-budget tests, saving `data/plugin-and-driver-tests.json`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
PLUGIN_DIR = ITEM2B_DIR / "plugin"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"


def main() -> None:
    t0 = time.perf_counter()
    env = os.environ.copy()
    env["NPM_CONFIG_CACHE"] = str((FEAS_TOOLING / "tmp" / "npm_cache").resolve())
    env["TMPDIR"] = str((FEAS_TOOLING / "tmp").resolve())

    print("=== Step 3: OpenCode V2 Plugin Build/Test & Isolation/Grader Verification ===", flush=True)
    ts_chk = subprocess.run(["npm", "--prefix", str(PLUGIN_DIR), "run", "check"], env=env, capture_output=True, text=True)
    print(ts_chk.stdout, ts_chk.stderr, flush=True)
    ts_test = subprocess.run(["npm", "--prefix", str(PLUGIN_DIR), "test"], env=env, capture_output=True, text=True)
    print(ts_test.stdout, ts_test.stderr, flush=True)

    py_test = subprocess.run(
        [sys.executable, "-m", "pytest", "-v", str(ITEM2B_DIR / "tests" / "test_isolation_and_driver.py")],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    print(py_test.stdout, py_test.stderr, flush=True)

    dist_js = PLUGIN_DIR / "dist" / "index.js"
    pkg_lock = PLUGIN_DIR / "package-lock.json"
    pkg_json = json.loads((PLUGIN_DIR / "package.json").read_text(encoding="utf-8"))
    all_ok = (
        ts_chk.returncode == 0
        and ts_test.returncode == 0
        and py_test.returncode == 0
        and dist_js.exists()
        and pkg_lock.exists()
    )
    report = {
        "schema": "evoh.item2b.plugin_and_driver_tests/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "all_passed": all_ok,
        "total_wall_s": round(time.perf_counter() - t0, 2),
        "opencode_plugin_version_pinned": pkg_json["dependencies"]["@opencode/plugin"],
        "network_mode": "online_logged",
        "checks": {
            "tsc_strict_check_passed": ts_chk.returncode == 0,
            "node_plugin_unit_tests_passed": ts_test.returncode == 0,
            "dist_index_js_present": dist_js.exists(),
            "package_lock_present": pkg_lock.exists(),
            "pytest_isolation_grader_fallback_passed": py_test.returncode == 0,
        },
    }
    out_path = ITEM2B_DIR / "data" / "plugin-and-driver-tests.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    if not all_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
