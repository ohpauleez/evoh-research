"""Pilot B guards while running (README "Guards while running"); content-free output (counts and seconds only).

    python3 ../../work/evoh-b/lid-eval/pilot-b/guards.py            # both checks; exit 1 when A2 should pause

- wall-cap: the share of completed A1 + A2 runs stopped at the executor's wall cap (`stop=wall_cap` in the row's
  status detail or episode error); pause A2 above 10%.
- hard-singles wall: the median wall time of the 5 hard DEV singles' runs in A1 + A2 against Stage A′'s
  (`aprime-a3-dev`, the same tasks); pause A2 above 1.5x.
"""
from __future__ import annotations

import json
from pathlib import Path
import statistics
import sys

PRIV = Path.home() / "scratch" / "evoh-lid-eval-private"
PILOT_B = PRIV / "pilot-b"
BASELINE = PRIV / "stage-a-prime" / "a3-dev" / "runs.jsonl"
HARD_SINGLES = {"gson-fault-6e19b3708e", "gson-fault-b16a9bedb5", "gson-fault-6294a2d4a6", "gson-raf-1471917391",
                "gson-raf-58d1a9f0eb"}
MAX_WALL_CAPPED_SHARE = 0.10
MAX_WALL_RATIO = 1.5


def rows(path: Path) -> list[dict]:
    """The last row per unit (a torn last line is skipped)."""
    out: dict[str, dict] = {}
    if not path.is_file():
        return []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        out[str(r.get("unit_key"))] = r
    return list(out.values())


def main() -> int:
    runs = [r for step in ("a1", "a2") for r in rows(PILOT_B / step / "runs.jsonl") if r.get("status") == "completed"]
    capped = sum(1 for r in runs if "stop=wall_cap" in f"{r.get('status_detail') or ''} {r.get('episode_error') or ''}")
    share = capped / len(runs) if runs else 0.0
    hard = [float(r["wall_s"]) for r in runs if r.get("task_id") in HARD_SINGLES and r.get("wall_s")]
    base = [float(r["wall_s"]) for r in rows(BASELINE) if r.get("task_id") in HARD_SINGLES and r.get("wall_s")
            and r.get("status") == "completed"]
    med, ref = (statistics.median(hard) if hard else None), (statistics.median(base) if base else None)
    ratio = med / ref if med is not None and ref else None
    pause = share > MAX_WALL_CAPPED_SHARE or (ratio is not None and ratio > MAX_WALL_RATIO)
    print(json.dumps({"completed_runs": len(runs), "wall_capped": capped, "wall_capped_share": round(share, 3),
                      "hard_singles_runs": len(hard), "hard_singles_median_wall_s": med and round(med, 1),
                      "stage_a_prime_median_wall_s": ref and round(ref, 1), "wall_ratio": ratio and round(ratio, 2),
                      "pause_a2": pause}))
    return 1 if pause else 0


if __name__ == "__main__":
    sys.exit(main())
