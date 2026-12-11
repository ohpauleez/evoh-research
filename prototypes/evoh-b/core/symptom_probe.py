"""Symptom-reproduction probes: answer-free behavioral evidence for selection (§9.3 T0-grounding).

The label-free selector adopted plausible but wrong candidates in the author study (an instance
method where the reported call was static; a fix scoped too narrowly for the reported comparison).
Both errors are visible from the task statement alone, if one executes it: the brief shows the exact
failure the hidden tests produce. A probe turns that statement into something runnable.

1. A probe writer (a file-reading session on the brief and the start-state sources only) writes one
   JUnit class per plausible *reading* of the symptom -- e.g. a static call and an instance call
   when `location: class T` does not settle which, or one comparand type per type the printed value
   is consistent with.
2. Each reading is validated mechanically on the unmodified repository: it must fail with the
   brief's symptom (the same javac diagnostic: message, symbol and location; or a test failure
   whose distinctive tokens -- exception types, numbers, messages -- match the reported one).
   Mismatches go back to the writer with the actual output (up to `attempts` sessions).
3. Valid readings run against each candidate's production code (its test sources reset to the
   start state). Each reading compiles and runs in isolation: with `-Xlint:all` and
   `failOnWarning`, a reading that does not fit a candidate's API is a compile error that would
   otherwise sink every other reading.

A candidate's probe score is the share of readings it passes, computed over the readings that
reproduce the symptom exactly (diagnostic line and column, or every distinctive token) when there
are any, else over all valid readings. Probes never see hidden tests, the reference patch or any
run's outcome; they are T1 evidence (harness-computed) for improver-side selection.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Mapping

from . import h2_context as C
from .signals import copy_workspace, reset_test_sources, run_maven, write_plain_file
from .tasks import JavaToolchain, PreparedJavaTask, discover_java_toolchain

PROBE_VERSION = "evoh.probe.v1"


# ── Symptom parsing ───────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CompileDiag:
    message: str
    symbol: str = ""
    location: str = ""
    line: int | None = None
    col: int | None = None


@dataclass(frozen=True)
class Symptom:
    kind: str  # "compile" | "test"
    raw: str
    diags: tuple[CompileDiag, ...] = ()
    blocks: tuple[str, ...] = ()  # one per reported failing test


_DIAG_HEAD = re.compile(r"\[(\d+),(\d+)\]\s+(.+?)\s*$")
_TEST_HEAD = re.compile(r"^\S*[Hh]idden[Tt]est[^\n<]*<<<\s*(FAILURE|ERROR)!?", re.M)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def parse_compile_diags(text: str) -> list[CompileDiag]:
    """javac diagnostics (`...:[line,col] message` + `symbol:` / `location:` lines)."""
    out: list[CompileDiag] = []
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        m = _DIAG_HEAD.search(ln)
        if not m:
            continue
        symbol = location = ""
        for nxt in lines[i + 1 : i + 5]:
            s = re.sub(r"^\[ERROR\]\s*", "", nxt).strip()
            if s.startswith("symbol:"):
                symbol = _norm(s[len("symbol:") :])
            elif s.startswith("location:"):
                location = _norm(s[len("location:") :])
            elif _DIAG_HEAD.search(nxt):
                break
        out.append(CompileDiag(message=_norm(m.group(3)), symbol=symbol, location=location, line=int(m.group(1)), col=int(m.group(2))))
    return out


def parse_symptom(brief: str) -> Symptom:
    m = re.search(r"## Observed Failing Behavior\s*```(?:\w+)?\n(.*?)```", brief, re.S)
    raw = m.group(1) if m else brief
    if "COMPILATION ERROR" in raw or _DIAG_HEAD.search(raw):
        return Symptom(kind="compile", raw=raw, diags=tuple(parse_compile_diags(raw)))
    heads = list(_TEST_HEAD.finditer(raw))
    blocks: list[str] = []
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(raw)
        body = raw[h.end() : end].strip()
        if body:
            blocks.append(body)
    if not blocks and raw.strip():
        blocks = [raw.strip()]
    return Symptom(kind="test", raw=raw, blocks=tuple(blocks))


_FRAME = re.compile(r"^\s*at\s|Testing framework|frames collapsed", re.I)
_DISTINCT = re.compile(
    r"\b(?:[a-z_][\w]*\.)+[A-Z]\w*(?:Exception|Error)\b"  # qualified exception type
    r"|\b[A-Z]\w*(?:Exception|Error)\b"  # simple exception type
    r"|-?\d[\d.,E+-]{3,}"  # numbers with 4+ characters
    r"|\"[^\"]{3,}\""  # quoted strings
)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")


def _content(block: str) -> str:
    return "\n".join(ln for ln in block.splitlines() if not _FRAME.search(ln))


def _tokens(text: str) -> tuple[set[str], set[str]]:
    content = _content(text)
    distinct = {t.strip('"').split(".")[-1] if "Exception" in t or "Error" in t else t.strip('"') for t in _DISTINCT.findall(content)}
    words = {w.lower() for w in _WORD.findall(content)} - {"hiddentest", "the", "and", "was", "but"}
    return distinct, words


def block_match(block: str, failure_text: str) -> tuple[float, bool]:
    """(score, exact) of one reported failure block against one probe failure text."""
    bd, bw = _tokens(block)
    _, fw = _tokens(failure_text)
    fd_text = _content(failure_text)
    d_hit = sum(1 for t in bd if t in fd_text) / len(bd) if bd else 1.0
    w_hit = len(bw & fw) / len(bw) if bw else 1.0
    score = round(0.6 * d_hit + 0.4 * w_hit, 4)
    return score, d_hit == 1.0 and w_hit >= 0.8


# ── Readings, outcomes and probe sets ─────────────────────────────────────────────────────────


@dataclass
class Reading:
    reading_id: str
    class_fqn: str
    rel_path: str
    source: str
    description: str
    valid: bool = False
    exact: bool = False
    match_score: float = 0.0
    parent_status: str = ""
    parent_detail: str = ""


@dataclass
class ProbeSet:
    task_id: str
    version: str = PROBE_VERSION
    symptom_kind: str = ""
    readings: list[Reading] = field(default_factory=list)  # the best attempt's complete set
    history: list[Reading] = field(default_factory=list)  # every reading of every attempt (audit)
    attempts: int = 0
    cost_usd: float = 0.0
    error: str = ""

    def valid_readings(self) -> list[Reading]:
        return [r for r in self.readings if r.valid]

    def scoring_readings(self) -> list[Reading]:
        exact = [r for r in self.readings if r.valid and r.exact]
        return exact or self.valid_readings()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ProbeSet":
        ps = cls(**{k: v for k, v in d.items() if k not in ("readings", "history")})
        ps.readings = [Reading(**r) for r in d.get("readings") or ()]
        ps.history = [Reading(**r) for r in d.get("history") or ()]
        return ps


@dataclass(frozen=True)
class ProbeRun:
    status: str  # passed | failed | compile_error | error | timeout
    detail: str
    output_tail: str = ""
    diags: tuple[CompileDiag, ...] = ()


@dataclass(frozen=True)
class ClassRun:
    """One generated test class run against a workspace: the class-level `ProbeRun` plus per-method outcomes."""

    run: ProbeRun
    test_ids: tuple[str, ...] = ()  # `Class#method` ids of the class that ran
    failing: tuple[str, ...] = ()
    details: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    skipped: tuple[str, ...] = ()

    def method_status(self, method: str) -> str:
        """passed | failed | compile_error | error | timeout | skipped | not_run for one method of the class."""
        if self.run.status in ("compile_error", "timeout", "error"):
            return self.run.status
        ids = [t for t in self.test_ids if t.split("#", 1)[-1] == method]
        if not ids:
            return "not_run"
        if any(t in self.failing for t in ids):
            return "failed"
        return "skipped" if all(t in self.skipped for t in ids) else "passed"


def _probe_errors(output: str, rel_path: str) -> list[CompileDiag]:
    name = Path(rel_path).name
    blocks: list[str] = []
    lines = output.splitlines()
    for i, ln in enumerate(lines):
        if name in ln and _DIAG_HEAD.search(ln):
            blocks.append("\n".join(lines[i : i + 4]))
    return parse_compile_diags("\n".join(blocks))


def run_test_class(
    task: PreparedJavaTask,
    workspace: Path,
    *,
    class_fqn: str,
    rel_path: str,
    source: str,
    toolchain: JavaToolchain | None = None,
    timeout_s: float = 300.0,
    log_path: Path | None = None,
) -> ClassRun:
    """Compile and run one test class against `workspace`'s production code (test sources reset to the
    task's start state, so a candidate's own test edits never interfere). Maven runs in the kernel sandbox."""
    tc = toolchain or discover_java_toolchain()
    tmp = Path(tempfile.mkdtemp(prefix="evoh-probe-"))
    try:
        ws = copy_workspace(workspace, tmp / "ws", include_git=False)
        reset_test_sources(ws, task.workspace_dir)
        write_plain_file(ws, rel_path, source)
        run = run_maven(
            ws,
            tc.maven_settings(task.maven_module),
            ["test"],
            local_repo=tmp / "m2",
            test_classes=[class_fqn],
            timeout_s=timeout_s,
            log_path=log_path,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tail = run.output[-6000:]
    if run.timed_out:
        return ClassRun(ProbeRun("timeout", "probe timed out", tail))
    diags = _probe_errors(run.output, rel_path)
    if diags or ("COMPILATION ERROR" in run.output and run.report.tests_run == 0):
        d = diags[0] if diags else None
        detail = f"[{d.line},{d.col}] {d.message}; symbol: {d.symbol}; location: {d.location}" if d else "compilation failed"
        return ClassRun(ProbeRun("compile_error", detail, tail, tuple(diags)))
    rep = run.report
    own = rep.restricted_to([class_fqn])
    per = (tuple(sorted(own.test_ids)), tuple(sorted(own.failing)), {k: dict(v) for k, v in own.details.items()},
           tuple(sorted(own.skipped)))
    if rep.tests_run == 0:
        return ClassRun(ProbeRun("error", f"no test ran (exit {run.exit_code})", tail), *per)
    if rep.failing:
        tid = sorted(rep.failing)[0]
        det = rep.details.get(tid, {})
        msg = f"{det.get('type', '')}: {det.get('message', '')}\n{det.get('trace', '')[:3000]}"
        return ClassRun(ProbeRun("failed", msg.strip(), tail), *per)
    return ClassRun(ProbeRun("passed", f"{rep.tests_run} test(s) passed", tail), *per)


def run_reading(
    task: PreparedJavaTask,
    workspace: Path,
    reading: Reading,
    *,
    toolchain: JavaToolchain | None = None,
    timeout_s: float = 300.0,
    log_path: Path | None = None,
) -> ProbeRun:
    """Compile and run one reading against `workspace`'s production code (test sources reset)."""
    return run_test_class(
        task, workspace, class_fqn=reading.class_fqn, rel_path=reading.rel_path, source=reading.source,
        toolchain=toolchain, timeout_s=timeout_s, log_path=log_path,
    ).run


def check_reproduction(symptom: Symptom, run: ProbeRun) -> tuple[bool, bool, float, str]:
    """Does a parent run of a reading reproduce the reported symptom? (valid, exact, score, why)."""
    if symptom.kind == "compile":
        if run.status != "compile_error":
            return False, False, 0.0, f"expected a compile error, got {run.status}: {run.detail[:300]}"
        g = run.diags[0] if run.diags else None
        best = (False, False, 0.0, "")
        for want in symptom.diags:
            if g is None:
                break
            same = (
                _norm(g.message) == _norm(want.message)
                and _norm(g.symbol) == _norm(want.symbol)
                and _norm(g.location) == _norm(want.location)
            )
            exact = same and g.line == want.line and g.col == want.col
            if same:
                return True, exact, 1.0, "" if exact else (
                    f"diagnostic matches but at [{g.line},{g.col}] instead of [{want.line},{want.col}]"
                )
            best = (False, False, 0.0, f"got `{run.detail}`; want `[{want.line},{want.col}] {want.message}; symbol: {want.symbol}; location: {want.location}`")
        return best if best[3] else (False, False, 0.0, f"unparsed compile error: {run.detail[:300]}")
    if run.status != "failed":
        return False, False, 0.0, f"expected a test failure, got {run.status}: {run.detail[:300]}"
    scored = [block_match(b, run.detail) for b in symptom.blocks] or [(0.0, False)]
    score, exact = max(scored)
    return score >= 0.75, exact, score, "" if score >= 0.75 else (
        f"failure does not match the reported symptom (score {score}); got: {run.detail[:500]}"
    )


# ── Probe writer ──────────────────────────────────────────────────────────────────────────────

PROBE_JOB = """\
# JOB: TURN THE REPORTED FAILURE INTO RUNNABLE PROBE TESTS

`context/task.md` is a bug report for the repository in `context/source/` at its current state. Its
"Observed Failing Behavior" block is the exact output of tests you cannot see. Write JUnit test
classes that reproduce that output on the unmodified repository: the same compiler diagnostic
(message, `symbol:` and `location:` lines, and ideally the same `[line,column]`), or the same test
failure (same exception types, values and message text).

The report often leaves something open: whether a missing method is called statically or on an
instance, the runtime type of a printed value, which entry point was used. Do not guess. Write ONE
CLASS PER PLAUSIBLE READING that is consistent with the report, each reproducing it on its own.
Readings that cannot reproduce the exact reported text are not plausible; leave them out.

Rules:
- Use the repository's existing test style and libraries (look at neighbouring tests in
  `context/source/`). Each class must compile on its own against the repository; with the build's
  `-Xlint:all` and `failOnWarning`, avoid anything that warns.
- Apart from the reported failure, each probe must be clean once the code it needs exists: the
  build may run static analysis (e.g. Error Prone) that rejects discarded return values. Use every
  value a call returns -- assign it and assert on it (e.g. `assertThat(result).isNotNull()`).
- Assert the behavior the report implies the test expected (e.g. `isNotEqualTo`, `assertThrows`
  with the expected exception type), so a correct fix makes the probe pass. Do not assert anything
  the report does not show. Never use `fail(...)` or assert the failure text itself.
- Do not change or fix production code. You cannot run anything; your probes will be compiled and
  run for you and the results sent back.
- Class names `EvohProbe1Test`, `EvohProbe2Test`, ... in a package and directory where existing tests
  live.

Write each class to `output/probes/<ClassName>.java` and a manifest to `output/probes.json`:

```json
[{"class": "com.example.EvohProbe1Test",
  "path": "<module>/src/test/java/com/example/EvohProbe1Test.java",
  "reading": "one sentence: what this reading assumes"}]
```

Reply with a short summary of the readings.
"""


def _parse_manifest(harvest: Path) -> list[dict[str, str]]:
    man = harvest / "probes.json"
    if not man.is_file():
        return []
    try:
        data = json.loads(man.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", man.read_text(encoding="utf-8"), re.S)
        data = json.loads(m.group(0)) if m else []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def write_probes(
    task: PreparedJavaTask,
    proposer: Any,
    out_dir: Path,
    *,
    brief: str,
    attempts: int = 3,
    toolchain: JavaToolchain | None = None,
    workers: int = 3,
) -> ProbeSet:
    """Writer session(s) + mechanical validation on the start state, with feedback."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tc = toolchain or discover_java_toolchain()
    symptom = parse_symptom(brief)
    ps = ProbeSet(task_id=task.task_id, symptom_kind=symptom.kind)
    ctx = out_dir / "context"
    if ctx.exists():
        shutil.rmtree(ctx)
    ctx.mkdir(parents=True)
    (ctx / "task.md").write_text(brief, encoding="utf-8")
    C.copy_source(task.workspace_dir, ctx)
    C.assert_no_leak_paths(ctx, C.LEAK_GLOBS)
    feedback = ""
    best: list[Reading] = []

    def rank(rs: list[Reading]) -> tuple[int, int]:
        return (sum(1 for r in rs if r.valid and r.exact), sum(1 for r in rs if r.valid))

    for attempt in range(1, attempts + 1):
        ps.attempts = attempt
        mission = PROBE_JOB + "\n\n# YOUR EVIDENCE\n\n`context/task.md`, `context/source/`.\n" + feedback
        reply = proposer.call(
            mission, ctx, f"probe.{task.task_id}.a{attempt}", role="probe_writer", harvest="output", task_id=task.task_id
        )
        ps.cost_usd = round(ps.cost_usd + float(reply.cost_usd or 0.0), 6)
        harvest = reply.harvested_dir
        entries = _parse_manifest(harvest) if harvest else []
        fresh: list[Reading] = []
        for i, e in enumerate(entries, start=1):
            fqn, rel = str(e.get("class", "")), str(e.get("path", ""))
            src_file = harvest / "probes" / f"{fqn.rsplit('.', 1)[-1]}.java" if harvest else None
            if not fqn or not rel or src_file is None or not src_file.is_file():
                continue
            fresh.append(
                Reading(
                    reading_id=f"a{attempt}r{i}",
                    class_fqn=fqn,
                    rel_path=rel,
                    source=src_file.read_text(encoding="utf-8"),
                    description=str(e.get("reading", ""))[:400],
                )
            )
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            runs = list(
                pool.map(
                    lambda r: run_reading(task, task.workspace_dir, r, toolchain=tc, log_path=out_dir / "logs" / f"{r.reading_id}.parent.log"),
                    fresh,
                )
            )
        problems: list[str] = []
        for r, run in zip(fresh, runs):
            valid, exact, score, why = check_reproduction(symptom, run)
            r.valid, r.exact, r.match_score = valid, exact, score
            r.parent_status, r.parent_detail = run.status, run.detail[:1500]
            ps.history.append(r)
            problems.append(
                f"## `{r.class_fqn}` ({r.description})\n"
                + ("REPRODUCES the report" + (" exactly." if exact else f" (not exactly: {why}).") if valid else f"DOES NOT reproduce the report: {why}")
                + f"\n\nOn the unmodified repository: {run.status}\n```\n{run.detail[:1200]}\n```\n"
            )
        if not entries:
            problems.append("No readable `output/probes.json` with matching `output/probes/<Class>.java` files was found.")
        if rank(fresh) > rank(best):
            best = fresh
        # Done when every reading of this attempt reproduces the report exactly.
        if fresh and all(r.valid and r.exact for r in fresh):
            break
        feedback = (
            "\n# RESULTS OF YOUR PREVIOUS PROBES\n\nKeep readings that reproduce the report; fix or drop the "
            "others; add any plausible reading you missed. Write the COMPLETE set again.\n\n" + "\n".join(problems)
        )
    ps.readings = best
    if not ps.valid_readings():
        ps.error = "no reading reproduced the reported symptom"
    (out_dir / "probe_set.json").write_text(json.dumps(ps.to_dict(), indent=2) + "\n", encoding="utf-8")
    return ps


# ── Evaluating candidates ─────────────────────────────────────────────────────────────────────


def evaluate_candidates(
    task: PreparedJavaTask,
    probes: ProbeSet,
    workspaces: Mapping[str, Path],
    *,
    toolchain: JavaToolchain | None = None,
    workers: int = 4,
    log_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """label → {"score", "passed", "n", "readings": {reading_id: status/detail}}."""
    tc = toolchain or discover_java_toolchain()
    readings = probes.scoring_readings()
    jobs = [(lbl, ws, r) for lbl, ws in workspaces.items() for r in readings]

    def one(job: tuple[str, Path, Reading]) -> tuple[str, str, ProbeRun]:
        lbl, ws, r = job
        log = (Path(log_dir) / f"{lbl}.{r.reading_id}.log") if log_dir else None
        return lbl, r.reading_id, run_reading(task, ws, r, toolchain=tc, log_path=log)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(one, jobs))
    out: dict[str, dict[str, Any]] = {lbl: {"readings": {}} for lbl in workspaces}
    for lbl, rid, run in results:
        out[lbl]["readings"][rid] = {"status": run.status, "detail": run.detail[:600]}
    for lbl, d in out.items():
        n = len(readings)
        passed = sum(1 for v in d["readings"].values() if v["status"] == "passed")
        d.update({"n": n, "passed": passed, "score": round(passed / n, 4) if n else None})
    return out


def render_probe_evidence(probes: ProbeSet, result: Mapping[str, Any]) -> str:
    """`probe.md` for one candidate's selection evidence directory."""
    by_id = {r.reading_id: r for r in probes.scoring_readings()}
    lines = [
        "# Reproduction probes",
        "",
        "Tests written from the task statement alone (no access to the real tests). Each one",
        "reproduces the reported failure on the unmodified repository; each assumes one reading",
        "of what the report leaves open. A correct change should make every plausible reading pass.",
        "",
        f"This candidate passes {result.get('passed')} of {result.get('n')}.",
        "",
    ]
    for rid, v in sorted((result.get("readings") or {}).items()):
        r = by_id.get(rid)
        lines.append(f"- {r.description if r else rid}: **{v['status']}**")
        if v["status"] != "passed":
            lines.append(f"  - `{_norm(v['detail'])[:300]}`")
    return "\n".join(lines) + "\n"
