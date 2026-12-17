"""P1 minimal-goal gates (full-p-plan §8.1 P1), zero spend: real OpenCode + plugin + sidecar, mock provider.

- **Capture:** many sessions in an opted-in repository (some opted out per session) and an opted-out
  repository. Gate: >= 99% of completed opted-in sessions captured, 0 captures of opted-out sessions.
- **Splits:** every capture's split equals the keyed HMAC assignment recomputed from the secret, and
  `splits.jsonl` recorded it at capture time (before any learner can read the capture).
- **Reset:** `evoh daily reset` leaves no repository data (only the install backup when installed)
  and leaves other repositories untouched.
- **Redaction:** the planted-secret corpus report (`work/evoh-p-track/p1/redaction_report.json`,
  written by `tests/test_redaction.py`): 0 unredacted secrets over >= 50 types; false-positive rate.
- **P6 and latency:** the qualification spikes, re-run (`qualify_p.q_p6_equality`, `q_latency`).

The one-week daily-use goal is the operator's; it is not something a test can stand in for.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from typing import Any, Mapping, Sequence

from .daily import RepoData, capture_split, load_or_create_secret, reset
from .mock_provider import MockProvider, ScriptedResponder, Step
from .qualify_p import _episode, _fresh, _service, _workspace, q_latency, q_p6_equality, MODEL

REPO_ROOT = Path(__file__).resolve().parents[3]
REDACTION_REPORT = REPO_ROOT / "work" / "evoh-p-track" / "p1" / "redaction_report.json"


def _wait_captures(data: RepoData, sessions: Sequence[str], timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not all(data.capture_revisions(s) for s in sessions):
        time.sleep(0.5)


def g_capture_and_splits(base: Path, *, sessions_in: int = 30, sessions_opted_out: int = 6, sessions_repo_out: int = 6) -> dict[str, Any]:
    root = _fresh(base, "capture")
    ws_in = _workspace(root / "in", config='[daily]\nprofile = "evoh-observe"\ncapture = true\n')
    ws_out = _workspace(root / "out", config='[daily]\nprofile = "evoh-observe"\ncapture = false\n')
    secret_path = root / "in" / "secret"
    # Every opted-in session runs one shell call (with a planted secret) and a final answer.
    steps: list[Step] = []
    for i in range(sessions_in + sessions_opted_out):
        steps += [Step("tool", tool="shell", args={"command": f"echo session {i}; echo AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCY{i:010d}",
                                                   "description": "echo"}), Step("text", f"Done {i}.")]
    captured_in: list[str] = []
    opted_out_ids: list[str] = []
    with MockProvider(ScriptedResponder(steps)) as mock:
        svc = _service(root / "in", ws_in, mock, features={"idleMinutes": 0.02})
        with svc as client:
            for i in range(sessions_in + sessions_opted_out):
                sid = client.create_session(title=f"s{i}", model=MODEL, agent="build")
                if i >= sessions_in:
                    client.rpc("setSession", {"sessionID": sid, "capture": False})
                    opted_out_ids.append(sid)
                else:
                    captured_in.append(sid)
                _episode(svc, client, root / "in" / f"ep{i}", f"Task {i}: run the command.", session_id=sid)
            data_in = RepoData(ws_in, root / "in" / "data")
            _wait_captures(data_in, captured_in, 60)
            time.sleep(3)
    with MockProvider(ScriptedResponder([])) as mock:
        svc = _service(root / "out", ws_out, mock, features={"idleMinutes": 0.02})
        repo_out_ids = []
        with svc as client:
            for i in range(sessions_repo_out):
                ep = _episode(svc, client, root / "out" / f"ep{i}", f"Other repo task {i}.")
                repo_out_ids.append(ep.session_id)
            time.sleep(5)
    data_out = RepoData(ws_out, root / "out" / "data")
    got_in = [s for s in captured_in if data_in.capture_revisions(s)]
    leaked_out = [s for s in opted_out_ids if data_in.capture_revisions(s)] + [s for s in repo_out_ids if data_out.capture_revisions(s)]
    secret = load_or_create_secret(secret_path)
    split_rows = {r["session_id"]: r for r in _splits(data_in)}
    split_ok, split_recorded_first, secrets_leaked = [], [], 0
    for sid in got_in:
        revs = data_in.capture_revisions(sid)
        first = data_in.read_capture(revs[0])
        expected = capture_split(secret, data_in.key, sid).value
        split_ok.append(first.get("split") == expected and split_rows.get(sid, {}).get("split") == expected)
        row_at = float(split_rows.get(sid, {}).get("at") or split_rows.get(sid, {}).get("assigned_at") or 0)
        cap_at = float(first.get("captured_at") or first.get("at") or 0)
        split_recorded_first.append(bool(row_at) and (not cap_at or row_at <= cap_at + 1e-6))
        secrets_leaked += sum("wJalrXUtnFEMI/K7MDENG" in json.dumps(data_in.read_capture(r)) for r in revs)
    rate = len(got_in) / len(captured_in) if captured_in else 0.0
    checks = {
        "capture_rate_ge_99pct": rate >= 0.99,
        "zero_opted_out_captures": not leaked_out,
        "splits_match_keyed_assignment": all(split_ok) and len(split_ok) == len(got_in),
        "splits_recorded_at_capture": all(split_recorded_first),
        "no_planted_secret_in_captures": secrets_leaked == 0,
    }
    return {"item": "capture + splits", "pass": all(checks.values()), "checks": checks, "opted_in_sessions": len(captured_in),
            "captured": len(got_in), "capture_rate": round(rate, 4), "opted_out_sessions": len(opted_out_ids) + len(repo_out_ids),
            "opted_out_captured": len(leaked_out),
            "split_counts": {k: sum(1 for r in split_rows.values() if r.get("split") == k) for k in ("DEV", "HOLDOUT", "VAULT")},
            "_repo": str(ws_in), "_data_root": str(root / "in" / "data"), "_other_repo": str(ws_out), "_other_data_root": str(root / "out" / "data")}


def _splits(data: RepoData) -> list[dict[str, Any]]:
    p = data.root / "splits.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.is_file() else []


def g_reset(capture_result: Mapping[str, Any]) -> dict[str, Any]:
    repo, data_root = Path(capture_result["_repo"]), Path(capture_result["_data_root"])
    data = RepoData(repo, data_root)
    before = sorted(p.relative_to(data.root).as_posix() for p in data.root.rglob("*")) if data.root.exists() else []
    # A second repository's data under the same data root must survive.
    other = RepoData(Path(capture_result["_other_repo"]), data_root).ensure()
    (other.root / "sessions" / "keep.json").write_text("{}")
    res = reset(repo, data_root=data_root)
    left = sorted(p.relative_to(data.root).as_posix() for p in data.root.rglob("*")) if data.root.exists() else []
    checks = {
        "had_data": bool(before),
        "deleted": res.get("deleted") is True,
        "no_repository_data_left": all(x == "install_backup.json" for x in left),
        "other_repository_untouched": (other.root / "sessions" / "keep.json").is_file(),
    }
    return {"item": "reset", "pass": all(checks.values()), "checks": checks, "files_before": len(before), "left": left}


def g_redaction(report: Path = REDACTION_REPORT) -> dict[str, Any]:
    if not report.is_file():
        return {"item": "redaction corpus", "pass": False, "checks": {"report_present": False}}
    d = json.loads(report.read_text(encoding="utf-8"))
    sc, fp = d.get("secret_corpus") or {}, d.get("benign_false_positives") or {}
    checks = {
        "report_present": True,
        "ge_50_secret_types": int(sc.get("secret_types") or 0) >= 50,
        "zero_unredacted": sc.get("unredacted") == 0,
        "denylist_all_dropped": (d.get("denylist") or {}).get("all_dropped") is True,
        "fail_closed_cases": len(d.get("fail_closed") or ()) >= 3,
    }
    return {"item": "redaction corpus", "pass": all(checks.values()), "checks": checks, "secret_types": sc.get("secret_types"),
            "planted": sc.get("planted_secrets"), "unredacted": sc.get("unredacted"),
            "false_positives": {k: fp.get(k) for k in ("files", "mb", "redactions", "redactions_per_mb", "file_fp_rate")}}


def run_gates(out: Path, *, work: Path) -> dict[str, Any]:
    work.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}
    t0 = time.monotonic()
    cap = g_capture_and_splits(work)
    results["capture_and_splits"] = {k: v for k, v in cap.items() if not k.startswith("_")}
    results["reset"] = g_reset(cap)
    results["redaction"] = g_redaction()
    results["p6_equality"] = q_p6_equality(work)
    results["latency"] = q_latency(work)
    results["daily_use_week"] = {"item": "one week of daily use", "pass": None, "note": "operator-run; not testable here"}
    results["summary"] = {"automated_gates_pass": all(r.get("pass") for k, r in results.items() if k != "daily_use_week"),
                          "wall_s": round(time.monotonic() - t0, 1)}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=1, default=str) + "\n", encoding="utf-8")
    return results


def main(argv: Sequence[str] | None = None) -> int:
    from .paths import tmp_root

    ap = argparse.ArgumentParser(prog="python -m core.p1_gates")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "work" / "evoh-p-track" / "p1" / "p1_gates.json")
    ap.add_argument("--work", type=Path, default=None)
    a = ap.parse_args(argv)
    res = run_gates(a.out, work=a.work if a.work is not None else tmp_root() / "p1-gates")
    print(json.dumps({k: v.get("pass") if isinstance(v, dict) else v for k, v in res.items()}, indent=1))
    return 0 if res["summary"]["automated_gates_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
