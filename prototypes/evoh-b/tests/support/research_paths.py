"""Locations of the recorded research data the Tier E tests read (never defaults of the harness code)."""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
WORK = REPO_ROOT / "work"
FRONTIER_ROOT = WORK / "capability-frontier-calibration"
VEK_ROOT = WORK / "verified-event-kernel-stateful-calibration"
CON1_AUDIT_ROOT = WORK / "concurrency-grader-audit"
CON1_V2_GRADER_DIR = CON1_AUDIT_ROOT / "graders" / "CON1-v2"
VEK_BUNDLES = WORK / "evoh-b" / "tasks" / "vek"
