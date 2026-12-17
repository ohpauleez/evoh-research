"""P2 belief-accuracy check on recorded executor traces (full-p-plan §8.1 P2; property P14).

For each recorded run, the trace is replayed on a real directory: the task start state plus every
recorded edit (`patch` tool diffs, `write` contents, `edit` replacements), in order. Shell calls are
fed to `ExecutorSession.observe_tool` exactly as the plugin forwards them live, with the real
`source_state` fingerprint, so Belief is computed by the production code path.

Two checks:

- **Accuracy:** at sampled verification states, the workspace is copied and the verification is
  re-executed in a harness sandbox (offline Maven, fresh Surefire XML, exit status of
  `compile`/`test-compile`). That outcome is the ground truth; it shares no code with Belief's
  output parser. Belief must match in >= 95% of states with a conclusive ground truth.
- **Staleness (P14):** after every replayed edit that touches a source or build file, every
  earlier Belief entry must read `stale`.

A replay is trusted only up to the first step it cannot reproduce (Code Mode `execute`, a shell
command that writes files, an edit that does not apply), and only for runs whose fully replayed
tree equals the run's recorded final workspace; other runs are reported, not scored.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
from pathlib import Path
import random
import re
import shutil
from typing import Any, Mapping, Sequence

from .artifacts import materialize_run_workspace
from .bpe_se import VisibilityArm
from .executor_state import EDIT_TOOLS, SHELL_TOOLS, ExecutorSession
from .profiles import Profile, SessionSettings
from .paths import tmp_root
from .records import SignalStatus

_SHELL_WRITES = re.compile(
    r"sed\s+-i|\bperl\s+-[a-z]*i|(?<![<>&\d])>{1,2}\s*(?!/dev/null|&)\S|\btee\b|\bgit\s+(?:apply|checkout|restore|stash|reset|am|cherry-pick|revert|clean)\b"
    r"|\bpatch\s|\b(?:cp|mv|rm|touch|truncate|install)\s|\bwrite_text\b|open\([^)]*['\"][wa]"
)
_SKIP = {".git", "target", ".opencode", "__pycache__", ".evoh"}
_TRACKED_SUFFIXES = {".java", ".xml", ".properties", ".kt", ".gradle"}


@dataclass
class Step:
    index: int
    tool: str
    status: str
    input: Mapping[str, Any]
    output: str
    metadata: Mapping[str, Any]


def load_steps(run_dir: Path) -> list[Step]:
    steps: list[Step] = []
    path = Path(run_dir) / "episode" / "stdout.jsonl"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") != "tool_use":
            continue
        p = e.get("part") or {}
        st = p.get("state") or {}
        steps.append(Step(len(steps), str(p.get("tool") or ""), str(st.get("status") or ""), st.get("input") or {},
                          str(st.get("output") or ""), st.get("metadata") or {}))
    return steps


def _rel(path: str, root: str) -> str | None:
    if not path:
        return None
    if path.startswith(root.rstrip("/") + "/"):
        return path[len(root.rstrip("/")) + 1:]
    return None if path.startswith("/") else path


def _find(lines: list[str], old: list[str], start: int, eof: bool) -> int:
    """Index of `old` in `lines` at or after `start`: exact, then ignoring trailing, then all outer whitespace."""
    n = len(old)
    for norm in (lambda x: x, str.rstrip, str.strip):
        want = [norm(x) for x in old]
        rng = [len(lines) - n] if eof and len(lines) >= n else range(start, len(lines) - n + 1)
        for i in rng:
            if i >= start and [norm(x) for x in lines[i:i + n]] == want:
                return i
    return -1


def apply_codex_patch(ws: Path, patch_text: str, recorded_root: str) -> tuple[bool, list[str]]:
    """Apply an OpenCode `patch` tool input (`*** Begin Patch` format) to `ws`."""
    if "*** Begin Patch" not in patch_text:
        return False, []
    body = patch_text.split("*** Begin Patch", 1)[1].split("*** End Patch", 1)[0]
    ops: list[tuple[str, str, list[str]]] = []
    for ln in body.splitlines():
        m = re.match(r"^\*\*\* (Add|Update|Delete) File: (.+)$", ln)
        if m:
            ops.append((m.group(1), m.group(2).strip(), []))
        elif ops:
            ops[-1][2].append(ln)
    touched: list[str] = []
    for kind, path, lines in ops:
        rel = _rel(path, recorded_root)
        if rel is None:
            continue
        touched.append(rel)
        p = ws / rel
        if kind == "Delete":
            if p.is_file():
                p.unlink()
            continue
        if kind == "Add":
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(l[1:] if l.startswith("+") else l for l in lines) + "\n", encoding="utf-8")
            continue
        move_to = None
        if lines and lines[0].startswith("*** Move to: "):
            move_to = _rel(lines[0][len("*** Move to: "):].strip(), recorded_root)
            lines = lines[1:]
        if not p.is_file():
            return False, touched
        text = p.read_text(encoding="utf-8")
        trailing_nl = text.endswith("\n")
        cur = text.split("\n")
        if trailing_nl:
            cur = cur[:-1]
        chunks: list[tuple[str, list[str], bool]] = []
        for ln in lines:
            if ln.startswith("@@"):
                chunks.append((ln[2:].strip(), [], False))
            elif ln.strip() == "*** End of File":
                if chunks:
                    chunks[-1] = (chunks[-1][0], chunks[-1][1], True)
            else:
                if not chunks:
                    chunks.append(("", [], False))
                chunks[-1][1].append(ln)
        pos = 0
        for header, chunk, eof in chunks:
            if header:
                h = next((i for i in range(pos, len(cur)) if cur[i].strip() == header.strip()), -1)
                if h >= 0:
                    pos = h + 1
            old = [l[1:] if l[:1] in (" ", "-") else l for l in chunk if not l.startswith("+")]
            new = [l[1:] if l[:1] in (" ", "+") else l for l in chunk if not l.startswith("-")]
            while old and new and old[-1] == "" and new[-1] == "":  # trailing blank separators
                old, new = old[:-1], new[:-1]
            if not old:
                at = len(cur) if eof or not header else pos
                cur[at:at] = new
                pos = at + len(new)
                continue
            i = _find(cur, old, pos, eof)
            if i < 0:
                i = _find(cur, old, 0, eof)
            if i < 0:
                return False, touched
            cur[i:i + len(old)] = new
            pos = i + len(new)
        out = "\n".join(cur) + ("\n" if trailing_nl else "")
        dest = ws / move_to if move_to else p
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(out, encoding="utf-8")
        if move_to:
            p.unlink()
            touched.append(move_to)
    return True, touched


def apply_step(ws: Path, step: Step, recorded_root: str) -> tuple[bool, list[str]]:
    """Apply one edit step to `ws`. Returns (reproduced, touched repo-relative paths)."""
    name = step.tool.split(".")[-1].lower()
    if step.status != "completed":
        return True, []
    if name == "write":
        rel = _rel(str(step.input.get("path") or step.input.get("filePath") or ""), recorded_root)
        if rel is None:
            return True, []  # outside the workspace
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(step.input.get("content") or ""), encoding="utf-8")
        return True, [rel]
    if name == "edit":
        rel = _rel(str(step.input.get("path") or step.input.get("filePath") or ""), recorded_root)
        if rel is None:
            return True, []
        p = ws / rel
        old, new = str(step.input.get("oldString") or ""), str(step.input.get("newString") or "")
        if not p.is_file():
            if old:
                return False, [rel]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(new, encoding="utf-8")
            return True, [rel]
        text = p.read_text(encoding="utf-8")
        if old not in text:
            return False, [rel]
        p.write_text(text.replace(old, new) if step.input.get("replaceAll") else text.replace(old, new, 1), encoding="utf-8")
        return True, [rel]
    if name in ("patch", "apply_patch"):
        # The tool's own input is exact; its metadata diffs are display-trimmed (common indent removed).
        return apply_codex_patch(ws, str(step.input.get("patchText") or ""), recorded_root)
    if name in SHELL_TOOLS:
        cmd = str(step.input.get("command") or "")
        return (not _SHELL_WRITES.search(cmd)), []
    if name == "execute":
        return False, []
    return True, []


def _tree(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for p in sorted(Path(root).rglob("*")):
        if not p.is_file() or any(part in _SKIP for part in p.relative_to(root).parts):
            continue
        if p.suffix in _TRACKED_SUFFIXES:
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


@dataclass
class Replay:
    run_id: str
    steps: int
    reproducible_until: int  # index of the first step that could not be reproduced (== steps if none)
    final_matches: bool
    checked: list[dict[str, Any]] = field(default_factory=list)  # verification states with Belief statuses
    stale_checks: list[dict[str, Any]] = field(default_factory=list)
    snapshots: dict[int, Path] = field(default_factory=dict)
    error: str = ""


def _settings() -> SessionSettings:
    return SessionSettings(Profile("evoh-views"), False, VisibilityArm("hybrid"), forced=True)


def replay_run(run_dir: Path, task_ws: Path, work: Path, *, snapshot_at: Sequence[int] = ()) -> Replay:
    """Replay a recorded run's edits and shell calls; snapshot the workspace before the given steps."""
    run_dir, work = Path(run_dir), Path(work)
    env = json.loads((run_dir / "executor_env.json").read_text(encoding="utf-8"))
    root = str(env.get("workspace_dir") or "")
    steps = load_steps(run_dir)
    ws = work / "replay"
    if ws.exists():
        shutil.rmtree(ws)
    shutil.copytree(task_ws, ws, symlinks=True, ignore=shutil.ignore_patterns(*_SKIP))
    sess = ExecutorSession(session_id=run_dir.name, root=ws, settings=_settings(), root_aliases=[root] if root else [])  # recorded workdir aliases the replay root
    rep = Replay(run_dir.name, len(steps), len(steps), False)
    want = set(snapshot_at)
    for st in steps:
        name = st.tool.split(".")[-1].lower()
        if st.index in want and st.index < rep.reproducible_until:
            snap = work / f"state{st.index:04d}"
            if snap.exists():
                shutil.rmtree(snap)
            shutil.copytree(ws, snap, symlinks=True, ignore=shutil.ignore_patterns(*_SKIP))
            rep.snapshots[st.index] = snap
        ok, touched = apply_step(ws, st, root)
        if not ok and rep.reproducible_until == len(steps):
            rep.reproducible_until = st.index
        if name in EDIT_TOOLS or name in ("patch", "apply_patch"):
            # Forward edits the way the plugin does, then check P14 against the real fingerprint.
            sess.observe_tool(tool=st.tool, status=st.status, tool_input=st.input, output=st.output, metadata=st.metadata)
            if touched and st.index < rep.reproducible_until and any(Path(t).suffix in _TRACKED_SUFFIXES for t in touched):
                state = sess.current_state()
                for kind in ("compile", "tests"):
                    status, entry = sess.belief_status(kind, state)
                    if entry is not None:
                        rep.stale_checks.append({"step": st.index, "kind": kind, "status": status.value, "ok": status == SignalStatus.STALE})
        elif name in SHELL_TOOLS:
            ids = sess.observe_tool(tool=st.tool, status=st.status, tool_input=st.input, output=st.output, metadata=st.metadata)
            if ids:
                state = sess.current_state()
                rep.checked.append({
                    "step": st.index, "command": str(st.input.get("command") or "")[:400],
                    "belief": {k: sess.belief_status(k, state)[0].value for k in ("compile", "tests") if any(i.startswith(f"belief:{k}:") for i in ids)},
                    "reproducible": st.index < rep.reproducible_until,
                })
    try:
        final = materialize_run_workspace(run_dir, task_ws, work / "final")
        rep.final_matches = _tree(final) == _tree(ws)
    except ValueError as exc:
        rep.error = str(exc)[:300]
    return rep


# --------------------------------------------------------------------------------------------------
# Ground truth by re-execution
# --------------------------------------------------------------------------------------------------

_DTEST = re.compile(r"-Dtest=(?:'([^']+)'|\"([^\"]+)\"|(\S+))")
_PL = re.compile(r"(?:-pl|--projects)\s+(\S+)")


def oracle(state_ws: Path, command: str, kinds: Sequence[str], *, module: str | None, work: Path, timeout_s: float = 900.0) -> dict[str, str]:
    """Re-run the verification on `state_ws` in a sandbox copy; statuses from exit codes and Surefire XML."""
    from .signals import copy_workspace, run_maven
    from .tasks import discover_java_toolchain

    tc = discover_java_toolchain()
    m = _PL.search(command)
    mod = (m.group(1) if m else None) or module
    settings = tc.maven_settings(mod)
    out: dict[str, str] = {}
    if "compile" in kinds:
        ws = copy_workspace(state_ws, work / "c", include_git=False)
        main_only = re.search(r"(?:^|\s)compile(?:\s|$)", command) and not re.search(r"test-compile|\btest\b|verify|install|package", command)
        run = run_maven(ws, settings, ["compile" if main_only else "test-compile"], local_repo=work / "m2", timeout_s=timeout_s,
                        log_path=work / "compile.log")
        out["compile"] = "inconclusive" if run.timed_out else ("passed" if run.exit_code == 0 else "failed")
        shutil.rmtree(ws, ignore_errors=True)
    if "tests" in kinds:
        ws = copy_workspace(state_ws, work / "t", include_git=False)
        d = _DTEST.search(command)
        sel = next((g for g in d.groups() if g), None) if d else None
        run = run_maven(ws, settings, ["test"], local_repo=work / "m2", test_classes=[sel] if sel else None, timeout_s=timeout_s,
                        log_path=work / "tests.log")
        rep = run.report
        if run.timed_out:
            out["tests"] = "inconclusive"
        elif rep.tests_run > 0:
            out["tests"] = "failed" if rep.failing else "passed"
        else:
            out["tests"] = "inconclusive"  # nothing ran (compile failure or no matching tests)
        shutil.rmtree(ws, ignore_errors=True)
    return out


def _sample(replays: Mapping[str, list[dict[str, Any]]], per_run: int, total: int, seed: int) -> dict[str, list[int]]:
    rng = random.Random(seed)
    picks: dict[str, list[int]] = {}
    for rid in sorted(replays):
        states = replays[rid]
        if not states:
            continue
        chosen = [states[-1]["step"]]  # the run's final verification state
        rest = [s["step"] for s in states[:-1]]
        rng.shuffle(rest)
        chosen += rest[: max(0, per_run - 1)]
        picks[rid] = sorted(chosen)
    flat = [(r, s) for r, ss in picks.items() for s in ss]
    rng.shuffle(flat)
    keep = set(flat[:total])
    return {r: [s for s in ss if (r, s) in keep] for r, ss in picks.items() if any((r, s) in keep for s in ss)}


def belief_check(run_dirs: Sequence[Path], tasks_root: Path, out_dir: Path, *, per_run: int = 2, max_states: int = 60,
                 parallel: int = 3, seed: int = 3, run_oracle: bool = True, scratch: Path | None = None) -> dict[str, Any]:
    """Results go to `out_dir/belief_check.json`; replays and Maven sandboxes use `scratch` (outside the repository)."""
    import tempfile

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if scratch is not None:
        scratch_root = Path(scratch)
    else:
        base_tmp = tmp_root()
        base_tmp.mkdir(parents=True, exist_ok=True)
        scratch_root = Path(tempfile.mkdtemp(prefix="evoh-belief-", dir=base_tmp))

    def task_ws(run_dir: Path) -> tuple[Path, str | None]:
        tid = "-".join(Path(run_dir).name.split("-")[:2])
        meta = json.loads((Path(tasks_root) / tid / "task_meta.json").read_text(encoding="utf-8"))
        return Path(tasks_root) / tid / "workspace", meta.get("maven_module")

    # Pass 1: replay everything (cheap), collect verification states and P14 checks.
    first: dict[str, Replay] = {}
    for rd in run_dirs:
        ws, _ = task_ws(rd)
        try:
            first[str(rd)] = replay_run(rd, ws, scratch_root / Path(rd).name)
        except Exception as exc:  # unreadable traces are reported
            first[str(rd)] = Replay(Path(rd).name, 0, 0, False, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        shutil.rmtree(scratch_root / Path(rd).name, ignore_errors=True)
    usable = {k: [c for c in r.checked if c["reproducible"]] for k, r in first.items() if r.final_matches}
    picks = _sample(usable, per_run, max_states, seed)

    rows: list[dict[str, Any]] = []

    def check(rd_key: str) -> list[dict[str, Any]]:
        rd = Path(rd_key)
        ws, module = task_ws(rd)
        work = scratch_root / rd.name
        rep = replay_run(rd, ws, work, snapshot_at=picks[rd_key])
        found = []
        for c in rep.checked:
            if c["step"] not in picks[rd_key] or c["step"] not in rep.snapshots:
                continue
            truth = oracle(rep.snapshots[c["step"]], c["command"], list(c["belief"]), module=module, work=work / f"o{c['step']}") if run_oracle else {}
            for kind, belief in c["belief"].items():
                t = truth.get(kind)
                found.append({"run_id": rd.name, "step": c["step"], "kind": kind, "command": c["command"], "belief": belief,
                              "truth": t, "match": (belief == t) if t in ("passed", "failed") else None})
        shutil.rmtree(work, ignore_errors=True)
        return found

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        for got in pool.map(check, sorted(picks)):
            rows.extend(got)

    conclusive = [r for r in rows if r["match"] is not None]
    stale = [s for r in first.values() for s in r.stale_checks]
    summary = {
        "runs": len(first),
        "runs_replayed_exactly": sum(1 for r in first.values() if r.final_matches),
        "verification_states": sum(len(r.checked) for r in first.values()),
        "states_checked": len(rows),
        "states_conclusive": len(conclusive),
        "accuracy": round(sum(r["match"] for r in conclusive) / len(conclusive), 4) if conclusive else None,
        "accuracy_by_kind": {k: round(sum(r["match"] for r in conclusive if r["kind"] == k) / n, 4)
                             for k in ("compile", "tests") if (n := sum(1 for r in conclusive if r["kind"] == k))},
        "p14_edit_checks": len(stale),
        "p14_stale_rate": round(sum(s["ok"] for s in stale) / len(stale), 4) if stale else None,
        "mismatches": [r for r in conclusive if not r["match"]][:20],
        "gate": {"accuracy_min": 0.95, "p14_required": 1.0},
    }
    summary["passed"] = bool(summary["accuracy"] is not None and summary["accuracy"] >= 0.95 and summary["p14_stale_rate"] == 1.0)
    result = {"summary": summary, "rows": rows,
              "runs": [{"run_id": r.run_id, "steps": r.steps, "reproducible_until": r.reproducible_until,
                        "final_matches": r.final_matches, "states": len(r.checked), "error": r.error} for r in first.values()]}
    (out_dir / "belief_check.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    shutil.rmtree(scratch_root, ignore_errors=True)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.belief_check")
    ap.add_argument("--study-roots", nargs="+", required=True, type=Path)
    ap.add_argument("--tasks-root", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--per-run", type=int, default=2)
    ap.add_argument("--max-states", type=int, default=60)
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--no-oracle", action="store_true", help="Replay and P14 only (no Maven re-execution)")
    a = ap.parse_args(argv)
    run_dirs = sorted({p.parent for r in a.study_roots for p in Path(r).rglob("executor_env.json")
                       if (p.parent / "episode" / "stdout.jsonl").is_file()})
    res = belief_check(run_dirs, a.tasks_root, a.out, per_run=a.per_run, max_states=a.max_states, parallel=a.parallel,
                       run_oracle=not a.no_oracle)
    print(json.dumps({k: v for k, v in res["summary"].items() if k != "mismatches"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
