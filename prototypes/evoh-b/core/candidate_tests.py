"""Candidate-independent tests (evoh-b §B-1): written once per task from the brief and the start state only.

They exist before any candidate does, so they cannot endorse a candidate's own mistake:

- **Reproduction probes**: one class per plausible reading of the brief, written by the existing probe writer
  (Sol, `symptom_probe.write_probes`) and mechanically validated to reproduce the reported symptom on the start
  state.
- **Preservation tests**: written by the test-writer in START-STATE mode (Luna,
  `t1_model_workers.StartStatePreservationWriter`); a method is kept only if it passes on the base.
- **Entry-point reproductions**: the API named in the brief is resolved to its exact `<Class>.java` main source
  file(s); its sibling, overloaded and delegating entry points are enumerated deterministically
  (`change_model.locate_entry_points_in_source`), and one reproduction per entry point is written by the Luna
  writer and validated on the start state exactly like a probe.

`CandidateTestSuite.score(workspace)` runs every validated test against a candidate workspace offline (Maven, the
candidate's test sources reset to the start state) and returns per-test results with unknowns kept apart from
failures. Valid readings are per task; the suite's `valid_readings()` feed the probe dominance gate.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping

from .change_model import locate_entry_points_in_source
from .fitness import PROBE_FAIL, PROBE_PASS, PROBE_UNKNOWN, normalize_probe_status
from .symptom_probe import ProbeSet, Reading, check_reproduction, parse_symptom, run_reading, run_test_class, write_probes
from .t1_model_workers import ModelFn, StartStatePreservationWriter, test_source_rel_path, write_entry_point_reproduction
from .tasks import JavaToolchain, PreparedJavaTask, discover_java_toolchain

CANDIDATE_TESTS_VERSION = "evoh.cit.v1"
MAX_ENTRY_POINTS = 6
_RELATION_ORDER = {"target": 0, "overload": 1, "delegate": 2, "sibling": 3}
_NOT_METHODS = frozenset({"if", "for", "while", "switch", "catch", "new", "return", "assert", "synchronized", "super", "this"})


# ── Named API and entry points ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class NamedApi:
    classes: tuple[str, ...]  # simple class names named by the brief
    methods: tuple[str, ...]  # method names named by the brief
    files: tuple[str, ...]  # repo-relative main source files (exact `<Class>.java`)

    def to_dict(self) -> dict[str, Any]:
        return {k: list(v) for k, v in asdict(self).items()}


def _is_main_source(rel: str) -> bool:
    return "/src/main/java/" in f"/{rel}" and "/src/test/" not in f"/{rel}"


def _class_files(root: Path, cls: str) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob(f"{cls}.java") if _is_main_source(p.relative_to(root).as_posix()))


def _declaring_files(root: Path, method: str) -> list[str]:
    decl = re.compile(rf"^\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:(?:public|protected)\s+)(?:(?:static|final|synchronized|abstract|default)\s+)*"
                      rf"(?:<[^>]+>\s+)?[\w$.<>?,\[\]\s]+?\s+{re.escape(method)}\s*\(", re.M)
    out = []
    for p in sorted(root.rglob("*.java")):
        rel = p.relative_to(root).as_posix()
        if _is_main_source(rel) and decl.search(p.read_text(encoding="utf-8", errors="replace")):
            out.append(rel)
    return out


_FRAME = re.compile(r"^\s*at\s+((?:[a-z_]\w*\.)+)([A-Z][\w$]*)\.([\w$]+)\(", re.M)


def parse_named_api(brief: str, source_root: Path) -> NamedApi:
    """The API the brief names: compile diagnostics' `symbol: method m(...)` / `location: class C`; in a
    test-failure report, qualified class names, `m(...)` calls in the failure text that the main sources declare,
    and the outermost library stack frame of each failure (the entry point the hidden test called)."""
    root = Path(source_root)
    sym = parse_symptom(brief)
    classes: list[str] = []
    methods: list[str] = []
    if sym.kind == "compile":
        for d in sym.diags:
            m = re.match(r"method\s+(\w+)", d.symbol)
            if m:
                methods.append(m.group(1))
            loc = re.match(r"(?:class|interface|enum|record)\s+([\w.$]+)", d.location)
            if loc:
                classes.append(loc.group(1).split(".")[-1].split("$")[0])
    else:
        for block in sym.blocks or (sym.raw,):
            frames = [(m.group(2).split("$")[0], m.group(3)) for m in _FRAME.finditer(block)]
            frames = [(c, meth) for c, meth in frames if _class_files(root, c) and not meth.startswith(("lambda$", "<"))]
            if frames:
                classes.append(frames[-1][0])
                methods.append(frames[-1][1])
    content = "\n".join(ln for ln in sym.raw.splitlines() if not re.match(r"\s*at\s", ln))
    for m in re.finditer(r"\b(?:[a-z_]\w*\.)+([A-Z]\w*)\b", content):
        name = m.group(1)
        if not name.endswith(("Exception", "Error")) and not name.lower().startswith("hiddentest") and _class_files(root, name):
            classes.append(name)
    if sym.kind != "compile":
        for m in re.finditer(r"\b([a-z][A-Za-z0-9_]*)\s*\(", content):
            name = m.group(1)
            if name not in _NOT_METHODS and not name.lower().startswith(("hiddentest", "test")) and _declaring_files(root, name):
                methods.append(name)
    classes = list(dict.fromkeys(classes))
    methods = list(dict.fromkeys(methods))
    files: list[str] = []
    for cls in classes:
        files.extend(_class_files(root, cls))
    for meth in methods:
        decl = _declaring_files(root, meth)
        if not any(f in decl for f in files):
            files.extend(decl[:3])
    return NamedApi(tuple(classes), tuple(methods), tuple(dict.fromkeys(files)))


def enumerate_entry_points(source_root: Path, api: NamedApi, *, limit: int = MAX_ENTRY_POINTS) -> list[dict[str, Any]]:
    """Deterministic target, overloaded, delegating and sibling entry points of the named API (exact
    `<Class>.java` files only), ordered by relation then line; empty when the brief names no method."""
    if not api.methods:
        return []
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for rel in api.files:
        for ep in locate_entry_points_in_source(Path(source_root), target_class=Path(rel).stem,
                                                target_methods=list(api.methods), file_paths=[rel]):
            out.setdefault((ep.file_path, ep.method_name, ep.params), asdict(ep))
    ordered = sorted(out.values(), key=lambda e: (_RELATION_ORDER.get(e["relation"], 9), e["file_path"], e["line"]))
    return ordered[:limit]


def _package_of(rel: str) -> str:
    parts = rel.split("/src/main/java/", 1)
    return parts[1].rsplit("/", 1)[0].replace("/", ".") if len(parts) == 2 and "/" in parts[1] else ""


# ── Suite ─────────────────────────────────────────────────────────────────────────────────────


@dataclass
class CandidateTest:
    test_id: str  # reading id (probe "a1r1", entry point "ep1") or "keep:<method>"
    kind: str  # "reproduction" | "entry_point" | "preservation"
    class_fqn: str
    rel_path: str
    source: str
    description: str
    valid: bool
    exact: bool = False
    base_status: str = ""
    base_detail: str = ""
    method: str | None = None
    entry_point: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CandidateTestResults:
    task_id: str
    workspace: str
    valid_readings: tuple[str, ...]
    readings: Mapping[str, str]  # test id -> pass / fail / unknown (never a failure for infrastructure errors)
    per_test: Mapping[str, Mapping[str, Any]]
    unknown: tuple[str, ...]

    @property
    def passed(self) -> tuple[str, ...]:
        return tuple(sorted(k for k, v in self.readings.items() if v == PROBE_PASS))

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(sorted(k for k, v in self.readings.items() if v == PROBE_FAIL))

    @property
    def preservation_failures(self) -> tuple[str, ...]:
        return tuple(k for k in self.failed if k.startswith("keep:"))

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "workspace": self.workspace, "valid_readings": list(self.valid_readings),
                "readings": dict(self.readings), "per_test": {k: dict(v) for k, v in self.per_test.items()},
                "unknown": list(self.unknown)}


@dataclass
class CandidateTestSuite:
    task_id: str
    bundle_dir: str
    start_source_fingerprint: str
    named_api: dict[str, Any] = field(default_factory=dict)
    entry_points: list[dict[str, Any]] = field(default_factory=list)
    tests: list[CandidateTest] = field(default_factory=list)
    probe_set: dict[str, Any] | None = None
    cost_usd: float = 0.0
    notes: list[str] = field(default_factory=list)
    version: str = CANDIDATE_TESTS_VERSION

    def valid_tests(self, *, include_preservation: bool = True) -> list[CandidateTest]:
        return [t for t in self.tests if t.valid and (include_preservation or t.kind != "preservation")]

    def valid_readings(self, *, include_preservation: bool = True) -> frozenset[str]:
        """Hard dominance uses reproduction/preservation tests only (selection audit, 2026-12-11).

        Entry-point tests remain scored and described, but start-state failure does not establish
        their semantic correctness. In particular, they must not eliminate correct candidates.
        """
        return frozenset(t.test_id for t in self.valid_tests(include_preservation=include_preservation)
                         if t.kind in ("reproduction", "preservation"))

    def descriptions(self) -> dict[str, str]:
        return {t.test_id: t.description for t in self.tests if t.valid}

    def task(self) -> PreparedJavaTask:
        return PreparedJavaTask.load(Path(self.bundle_dir))

    def score(
        self,
        workspace_dir: Path,
        *,
        task: PreparedJavaTask | None = None,
        toolchain: JavaToolchain | None = None,
        workers: int = 4,
        log_dir: Path | None = None,
        timeout_s: float = 300.0,
    ) -> CandidateTestResults:
        """Run every validated test against a candidate workspace (its test sources reset to the start state)."""
        tk = task or self.task()
        tc = toolchain or discover_java_toolchain()
        jobs: dict[tuple[str, str], list[CandidateTest]] = {}
        sources: dict[tuple[str, str], str] = {}
        for t in self.valid_tests():
            key = (t.class_fqn, t.rel_path)
            jobs.setdefault(key, []).append(t)
            sources[key] = t.source

        def one(key: tuple[str, str]) -> tuple[tuple[str, str], Any]:
            fqn, rel = key
            log = (Path(log_dir) / f"{fqn.rsplit('.', 1)[-1]}.log") if log_dir else None
            return key, run_test_class(tk, Path(workspace_dir), class_fqn=fqn, rel_path=rel, source=sources[key],
                                       toolchain=tc, timeout_s=timeout_s, log_path=log)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            runs = dict(pool.map(one, sorted(jobs)))
        readings: dict[str, str] = {}
        per: dict[str, dict[str, Any]] = {}
        for key, tests in jobs.items():
            cr = runs[key]
            for t in tests:
                raw = cr.method_status(t.method) if t.method else cr.run.status
                status = normalize_probe_status(raw)
                readings[t.test_id] = status
                per[t.test_id] = {"kind": t.kind, "status": status, "raw_status": raw, "detail": cr.run.detail[:600]}
        return CandidateTestResults(
            task_id=self.task_id,
            workspace=str(workspace_dir),
            valid_readings=tuple(sorted(self.valid_readings())),
            readings=readings,
            per_test=per,
            unknown=tuple(sorted(k for k, v in readings.items() if v == PROBE_UNKNOWN)),
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["tests"] = [t.to_dict() for t in self.tests]
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "CandidateTestSuite":
        s = cls(**{k: v for k, v in d.items() if k != "tests"})
        s.tests = [CandidateTest(**t) for t in d.get("tests") or ()]
        return s

    def save(self, path: Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: Path) -> "CandidateTestSuite":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass
class CandidateTestWriters:
    """Model functions for the suite: the Sol probe writer (an `ImproverProposer` with role `probe_writer`) and
    the Luna start-state test writer (`(system, user) -> (text, cost)`, role `preservation_test_writer`)."""

    probe_proposer: Any | None
    preservation_fn: ModelFn | None
    entry_point_fn: ModelFn | None
    test_writer_model: str = "scripted"


def live_writers(
    *,
    ledger: Any,
    audit_dir: Path,
    repo_config: Path | None = None,
    before_call: Callable[[str, str], None] | None = None,
) -> CandidateTestWriters:
    """Real writers through the existing gateway role-call patterns (no call is made here):
    the probe writer as in `probe_eval` (record-mode `GatewayProposer`, role `probe_writer`), and the
    preservation/entry-point writer as an exact-input `role_model_fn` session with `evohNoTools`."""
    from .config import load_config
    from .improver_adapter import GatewayProposer
    from .role_model import role_model_fn

    roles = dict(load_config(Path(repo_config) if repo_config else None).roles)
    proposer = GatewayProposer(service=None, client=None, role_models=roles, ledger=ledger, audit_dir=Path(audit_dir) / "probe_writer",
                               plugin_mode="record", seed_copilot=True, before_call=before_call, label_prefix="cit.")
    writer = roles["preservation_test_writer"]
    fn = role_model_fn(writer, "preservation_test_writer", ledger=ledger)
    return CandidateTestWriters(proposer, fn, fn, writer.canonical)


def build_candidate_test_suite(
    task: PreparedJavaTask,
    *,
    out_dir: Path,
    writers: CandidateTestWriters,
    brief: str | None = None,
    toolchain: JavaToolchain | None = None,
    probe_attempts: int = 3,
    max_entry_points: int = MAX_ENTRY_POINTS,
    workers: int = 3,
) -> CandidateTestSuite:
    """Build and validate the task's candidate-independent tests from the brief and the start state only."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tc = toolchain or discover_java_toolchain()
    text = brief if brief is not None else Path(task.brief_hard_path).read_text(encoding="utf-8")
    symptom = parse_symptom(text)
    root = Path(task.workspace_dir)
    suite = CandidateTestSuite(task.task_id, str(task.bundle_dir), task.start_source_fingerprint)

    # 1. Reproduction probes (Sol), validated on the start state by `write_probes`.
    probes: ProbeSet | None = None
    if writers.probe_proposer is not None:
        probes = write_probes(task, writers.probe_proposer, out / "probes", brief=text, attempts=probe_attempts, toolchain=tc, workers=workers)
        suite.probe_set = probes.to_dict()
        suite.cost_usd += probes.cost_usd
        scoring = {r.reading_id for r in probes.scoring_readings()}
        for r in probes.readings:
            suite.tests.append(CandidateTest(r.reading_id, "reproduction", r.class_fqn, r.rel_path, r.source, r.description,
                                             valid=r.reading_id in scoring, exact=r.exact, base_status=r.parent_status,
                                             base_detail=r.parent_detail[:600]))
        if not scoring:
            suite.notes.append(f"no probe reading reproduced the symptom ({probes.error or 'none written'})")
    else:
        suite.notes.append("no probe writer supplied: reproduction probes skipped")

    # 2. Named API, entry points and their start-state sources (never hidden material).
    api = parse_named_api(text, root)
    suite.named_api = api.to_dict()
    eps = enumerate_entry_points(root, api, limit=max_entry_points)
    suite.entry_points = eps
    api_sources = {rel: (root / rel).read_text(encoding="utf-8", errors="replace") for rel in api.files}
    leaked = [rel for rel in api_sources if any(m in rel.lower() for m in ("hidden", "reference_tests", "task_meta"))]
    if leaked:
        raise ValueError(f"candidate-independent test writer would see answer-key paths: {leaked}")
    if not api.files:
        suite.notes.append("the brief names no API resolvable to a main source file: no preservation or entry-point tests")
    elif not eps:
        suite.notes.append(f"no entry point found for {list(api.methods) or 'an unnamed method'} in {list(api.files)}")
    module = task.maven_module

    # 3. Preservation tests (Luna, start-state mode): kept only if they pass on the base.
    if writers.preservation_fn is not None and api.files:
        pkg = _package_of(api.files[0])
        pw = StartStatePreservationWriter(writers.preservation_fn, model=writers.test_writer_model)
        res = pw.write(task_workspace=root, maven_module=module, toolchain=tc, brief=text, api_sources=api_sources,
                       package=pkg, work_dir=out / "preservation")
        suite.cost_usd += res.cost_usd
        for meth in res.valid_methods:
            suite.tests.append(CandidateTest(f"keep:{meth}", "preservation", res.class_fqn, res.rel_path, res.code,
                                             f"preservation {meth}", valid=True, base_status="passed", method=meth))
        for meth in res.invalid_methods:
            suite.tests.append(CandidateTest(f"keep:{meth}", "preservation", res.class_fqn, res.rel_path, res.code,
                                             f"preservation {meth} (failed on the base: dropped)", valid=False,
                                             base_status="failed", method=meth))
        if not res.valid:
            suite.notes.append(f"no preservation method passed on the base ({'; '.join(res.compile_errors)[:300]})")

    # 4. Entry-point reproductions (Luna), validated on the start state exactly like probes.
    if writers.entry_point_fn is not None and eps:
        example = next((t.source for t in suite.tests if t.kind == "reproduction" and t.valid), None)
        readings: list[tuple[Reading, dict[str, Any]]] = []
        for i, ep in enumerate(eps, start=1):
            pkg = _package_of(ep["file_path"])
            cls = f"EvohEntry{i}Test"
            code, cost = write_entry_point_reproduction(writers.entry_point_fn, brief=text, entry_point=ep,
                                                        api_source=api_sources.get(ep["file_path"], ""), package=pkg,
                                                        class_name=cls, example_probe=example, task_workspace=root,
                                                        maven_module=module)
            suite.cost_usd += cost
            desc = (f"{ep['relation']} entry point {'static ' if ep.get('is_static') else ''}"
                    f"{ep['class_name']}.{ep['method_name']}({ep['params']})")
            readings.append((Reading(f"ep{i}", f"{pkg}.{cls}" if pkg else cls, test_source_rel_path(module, pkg, cls), code, desc), ep))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            runs = list(pool.map(lambda r: run_reading(task, root, r[0], toolchain=tc, log_path=out / "logs" / f"{r[0].reading_id}.base.log"), readings))
        for (r, ep), run in zip(readings, runs):
            valid, exact, _, why = check_reproduction(symptom, run)
            suite.tests.append(CandidateTest(r.reading_id, "entry_point", r.class_fqn, r.rel_path, r.source, r.description,
                                             valid=valid, exact=exact, base_status=run.status,
                                             base_detail=(run.detail if valid else f"{why} | {run.detail}")[:600], entry_point=ep))
    suite.cost_usd = round(suite.cost_usd, 6)
    suite.save(out / "candidate_tests.json")
    return suite
