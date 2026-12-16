"""Task adapters: the seam between the stream's executor path and a task kind (evoh-b, launcher seam).

The OpenCode episode (fresh workspace, harness install, gateway, C10 continuations, diff and trajectory) is shared
by every kind: `launcher.JavaOpencodeLauncher` runs it and asks the task kind for the parts that differ. A
`TaskAdapter` supplies, per task:

- the task view the runner and the launcher read (`task`: a `PreparedJavaTask` for Maven bundles, a `TaskView`
  otherwise), its language/repository profile and its content digest;
- the executor brief (`brief`), the editor-shell settings (`editor_shell_kwargs`), the C10 task kind and the
  change-model kind;
- `launch`: None for Maven bundles (the launcher's own Maven path: pristine T0 baseline, assessment protocol v2,
  hidden reference tests, exactly as before), else a `SpecLaunchAdapter` around the task's assessor (executor
  environment, baseline, T0 assessment, hidden evaluation and graded outcome, C10 context, fitness gate results);
- the fix patch for D-2 screening (`fix_patch`), the failure class (`failure_class`), registry-row fields and the
  mechanisms that do not apply to the kind (`not_applicable`).

Kinds: Maven bundles (`maven`, `composed_maven`, `logprof`: `task_meta.json`), command tasks (`task.json` of schema
`evoh.task/v1`, `CommandTaskAssessor`), VEK (`evoh-b.vek_bundle/v1`, `VekOpenJmlAssessor`) and frontier bundles
(`evoh-b.frontier_bundle/v1`, `FrontierScriptAssessor`). VEK and frontier tasks need their tools at the configured
locations (`task_spec.configured_tool_paths`); without them a stream skips them as `tool-unavailable`.

Mechanisms that need Java/Maven and are recorded `not_applicable` for the other kinds: the Maven T0 protocol (Error
Prone, regression baseline), candidate-independent tests and probes, the Java change model (a diff-level model takes
its place), the editor's Maven `run-tests`/`run-probes` (the task's public checks take `run-tests`' place), the
Maven-only T1 fitness features and the Maven C10 check kinds (`command` runs the task's public checks).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from .records import EvidenceClass, SignalRecord, SignalStatus, SignalTag, SplitKind, sha256_text
from .task_spec import (
    COMMAND_ASSESSOR_VERSION,
    COMMAND_TASK_FILE,
    COMMAND_TASK_SCHEMA,
    COMMAND_TASK_TYPE,
    AssessmentResult,
    CommandRun,
    CommandTaskAssessor,
    CommandTaskError,
    TaskSpec,
    command_task_digest,
    configured_tool_paths,
    load_command_task,
    read_command_task,
    task_tool_problems,
)

MAVEN_TASK_TYPES = ("maven", "composed_maven", "logprof")
VEK_SCHEMA = "evoh-b.vek_bundle/v1"
FRONTIER_SCHEMA = "evoh-b.frontier_bundle/v1"
TASKSPEC_SCHEMAS: Mapping[str, str] = {COMMAND_TASK_SCHEMA: COMMAND_TASK_TYPE, VEK_SCHEMA: "vek_openjml",
                                       FRONTIER_SCHEMA: "frontier_script"}
NOT_APPLICABLE = "not_applicable"


class UnsupportedTaskType(ValueError):
    """The stream runner refuses task kinds it cannot execute faithfully."""


# ── Bundle classification (stream discovery) ─────────────────────────────────────────────────


@dataclass(frozen=True)
class BundleInfo:
    """What stream discovery needs of a DEV bundle (read only after the manifests routed it to DEV)."""

    task_type: str | None  # None: not runnable (see `skip_reason`)
    repository: str = ""
    task_time: float = float("inf")
    meta: Mapping[str, Any] = field(default_factory=dict)  # the profile-selection metadata
    failure_class: str = "unknown"
    band: str = ""
    skip_reason: str = ""  # "unsupported-kind" | "invalid-task" | "tool-unavailable"
    skip_detail: str = ""
    workspace: Path | None = None  # the start state, for profile detection by marker files (TaskSpec kinds)


def _iso_time(raw: Any) -> float:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(raw or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("inf")


def classify_bundle(bundle: Path, *, tools: Mapping[str, Path | None] | None = None) -> BundleInfo:
    """The kind of a task bundle from its marker file: `task_meta.json` (a Maven bundle) or `task.json` (a TaskSpec
    bundle: command, VEK or frontier, by schema). TaskSpec kinds whose tools are missing are `tool-unavailable`."""
    from .task_spec import maven_bundle_kind

    bundle = Path(bundle)
    meta_path, spec_path = bundle / "task_meta.json", bundle / COMMAND_TASK_FILE
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        kind = maven_bundle_kind(meta.get("validation_summary") or {})
        raw = (meta.get("validation_summary") or {}).get("fix_timestamp") or meta.get("timestamp") or ""
        return BundleInfo(kind, str(meta.get("repository") or ""), _iso_time(raw), {**meta, "task_type": kind})
    if not spec_path.is_file():
        return BundleInfo(None, skip_reason="unsupported-kind",
                          skip_detail="not a task bundle (no task_meta.json or task.json)")
    try:
        doc = json.loads(spec_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return BundleInfo(None, skip_reason="invalid-task", skip_detail=f"task.json is not JSON: {exc.msg}")
    schema = str(doc.get("schema") or "") if isinstance(doc, dict) else ""
    kind = TASKSPEC_SCHEMAS.get(schema)
    if kind is None:
        return BundleInfo(None, skip_reason="unsupported-kind", skip_detail=f"task.json schema {schema!r} is not a known task kind")
    if kind == COMMAND_TASK_TYPE:
        try:
            d = read_command_task(bundle)
        except CommandTaskError as exc:
            return BundleInfo(None, skip_reason="invalid-task", skip_detail=str(exc)[:300])
        meta = {"task_type": kind, "profile": d["profile"], **({"profile_overrides": d["profile_overrides"]}
                                                               if d.get("profile_overrides") else {})}
        return BundleInfo(kind, d["repository"], _iso_time(d["task_time"]), meta, d["failure_class"], d["band"],
                          workspace=Path(d["workspace_dir"]))
    tools = tools if tools is not None else configured_tool_paths()
    problems = task_tool_problems(kind, tools, frontier_task=str(doc.get("frontier_task") or ""))
    if problems:
        return BundleInfo(None, skip_reason="tool-unavailable", skip_detail="; ".join(problems)[:300])
    repo = "verified-event-kernel" if kind == "vek_openjml" else "capability-frontier"
    return BundleInfo(kind, repo, _iso_time(doc.get("task_time")), {"task_type": kind, "profile": doc.get("profile") or ""},
                      band=str(doc.get("band") or ""), workspace=bundle / str(doc.get("public_dir") or "public"))


def taskspec_content_digest(bundle: Path) -> str:
    """Content digest of a `task.json` bundle: command bundles by `command_task_digest`; VEK and frontier bundles over
    the bundle directory plus (VEK) the shared evaluator directory, with the assessor kind."""
    bundle = Path(bundle)
    doc = json.loads((bundle / COMMAND_TASK_FILE).read_text(encoding="utf-8"))
    if doc.get("schema") == COMMAND_TASK_SCHEMA:
        return command_task_digest(bundle)
    h = hashlib.sha256(f"taskspec:{doc.get('schema')}\0".encode())
    roots = [("B", bundle)]
    if doc.get("schema") == VEK_SCHEMA:
        roots.append(("E", (bundle / str(doc.get("evaluator_dir") or "../evaluator")).resolve()))
    for label, root in roots:
        h.update(label.encode() + b"\0")
        for p in sorted(root.rglob("*")) if root.is_dir() else []:
            rel = p.relative_to(root)
            if any(part in ("target", "out", "__pycache__", ".git", "hidden_eval_logs", "t0_baseline") for part in rel.parts):
                continue
            if p.is_symlink():
                h.update(b"L" + str(rel).encode() + b"\0" + os.readlink(p).encode() + b"\0")
            elif p.is_file():
                h.update(b"F" + str(rel).encode() + b"\0" + p.read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()


# ── Task views ───────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TaskView:
    """What the runner and the launcher read of a non-Maven task (the attributes they read of a `PreparedJavaTask`)."""

    task_id: str
    repository: str
    bundle_dir: Path
    workspace_dir: Path
    hidden_dir: Path
    brief_hard_path: Path
    brief_easy_path: Path
    reference_patch_path: Path
    start_source_fingerprint: str
    maven_module: str | None = None
    parent_sha: str | None = None
    main_files: tuple[str, ...] = ()
    reference_test_classes: tuple[str, ...] = ()
    validation_summary: Mapping[str, Any] = field(default_factory=dict)


def _files_of_patch(patch: str) -> set[str]:
    return {m for m in re.findall(r"^\+\+\+ b/(\S+)", patch or "", re.M)} | \
        {m for m in re.findall(r"^--- a/(\S+)", patch or "", re.M)}


def generic_failure_class(*, full_pass: bool | None, t0_passed: bool | None, run_dir: Path, reference_patch: str) -> str:
    """How a run ended, from its T0 and acceptance outcome (any language): `passed`, `t0_failed`, `no_change`, and,
    when the bundle has a reference fix, `misplaced` / `partial` / `wrong_fix` by the files the fix and the run
    changed; `unknown` otherwise (no reference fix: the location of a miss cannot be judged)."""
    if full_pass is None:
        return "unknown"
    if full_pass:
        return "passed"
    if not t0_passed:
        return "t0_failed"
    got_p = Path(run_dir) / "deliverable.diff"
    got = _files_of_patch(got_p.read_text(encoding="utf-8", errors="replace")) if got_p.is_file() else set()
    if not got:
        return "no_change"
    ref = _files_of_patch(reference_patch)
    if not ref:
        return "unknown"
    if ref <= got:
        return "wrong_fix"
    return "partial" if ref & got else "misplaced"


def _editable_match(rel: str, patterns: Sequence[str]) -> bool:
    for p in patterns:
        p = p.strip().removeprefix("./")
        if not p:
            continue
        if p.endswith("/") and rel.startswith(p):
            return True
        if any(c in p for c in "*?[") and fnmatch.fnmatch(rel, p):
            return True
        if rel == p.rstrip("/") or rel.startswith(p.rstrip("/") + "/"):
            return True
    return False


_DEFAULT_BUILD_PATHS = ("pom.xml", ".mvn/", "mvnw", "mvnw.cmd", "Makefile", "GNUmakefile", "CMakeLists.txt", "CMakePresets.json",
                        "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", ".npmrc", "Cargo.toml", "Cargo.lock",
                        "go.mod", "go.sum", "pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "uv.lock",
                        "Pipfile", "Pipfile.lock", "tox.ini", "pytest.ini", ".pytest.ini", "conftest.py", "noxfile.py",
                        "jest.config.*", "vitest.config.*", "vitest.workspace.*", "tsconfig*.json",
                        "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
                        "gradle.properties", "gradle/", "gradlew", "gradlew.bat",
                        "BUILD", "BUILD.bazel", "WORKSPACE", "WORKSPACE.bazel", "MODULE.bazel", "*.bzl", ".bazelrc", ".bazelversion",
                        "Dockerfile*", "compose*.yml", "compose*.yaml", ".github/",
                        ".gitlab-ci.yml", ".circleci/", "Jenkinsfile", ".travis.yml", "azure-pipelines.yml")


def command_build_paths(profile: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*_DEFAULT_BUILD_PATHS, *getattr(getattr(profile, "build", None), "build_files", ()))))


def _build_path(rel: str, patterns: Sequence[str]) -> bool:
    return any(_editable_match(rel, patterns) for rel in (rel, *[str(p) for p in Path(rel).parents if str(p) != "."])) or any(
        fnmatch.fnmatch(rel, "*/" + p.rstrip("/")) or (p.endswith("/") and ("/" + p) in ("/" + rel)) for p in patterns)


def _build_states(root: Path, patterns: Sequence[str]) -> dict[str, str]:
    """Byte/link/mode states for the edit guard (text snapshots are insufficient).

    This never follows candidate links. Unreadable/oversized protected files are
    distinct between the two roots, so uncertainty cannot silently grant an edit.
    """
    from .kernel_sandbox import read_output_bytes

    states = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [n for n in dirs if n not in (".git", ".opencode", "target", "__pycache__")]
        for name in [*names, *(n for n in dirs if (Path(directory) / n).is_symlink())]:
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            if not _build_path(rel, patterns):
                continue
            if path.is_symlink():
                states[rel] = "link:" + os.readlink(path)
            else:
                data = read_output_bytes(root, path, limit=64 << 20)
                states[rel] = ("unreadable:" + str(root / rel)) if data is None else (
                    str(path.stat().st_mode) + ":" + hashlib.sha256(data).hexdigest())
    return states


def _unified(old: str, new: str, rel: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), f"a/{rel}", f"b/{rel}"))


# ── Launch adapter for TaskSpec kinds ────────────────────────────────────────────────────────


@dataclass
class SpecLaunchAdapter:
    """The task-kind half of one executor rollout for a TaskSpec task (command, VEK, frontier): the launcher calls
    `ensure_baseline`, `executor_env`, `assess` (T0), `evaluate_hidden` (D-class outcome) and `c10_kwargs`.

    T0 is the assessor's public assessment of a clean copy of the candidate (no `.git`, no harness files), plus the
    task's editable-path rule (a change outside it is a forbidden edit and fails T0). The hidden evaluation's graded
    outcome is carried as `f2p_passed / f2p_total` of the hidden signal (an acceptance score passed/total; 1/1 or
    0/1 for pass/fail assessors); a hidden evaluation that could not grade records no findings (graded outcome None,
    never 0)."""

    spec: TaskSpec
    assessor: Any
    kind: str
    profile: Any
    toolchain: Any = None
    tools: Mapping[str, Path | None] = field(default_factory=dict)
    lane_extra: tuple[str, ...] = ()
    public_results: dict[str, AssessmentResult] = field(default_factory=dict)
    lane_results: dict[str, AssessmentResult] = field(default_factory=dict)
    _baseline: dict[str, Any] | None = field(default=None, init=False, repr=False)

    # -- baseline and environment ------------------------------------------------------------

    def ensure_baseline(self, launcher: Any) -> dict[str, Any]:
        """Command tasks: the public checks on the pristine start state, once (disk-cached by content); other kinds
        have no regression baseline."""
        if self._baseline is not None:
            return self._baseline
        if self.kind != COMMAND_TASK_TYPE:
            self._baseline = {"kind": self.kind, "checks": [], "note": "no regression baseline for this task kind"}
            return self._baseline
        digest = command_task_digest(Path(self.spec.hidden.extra["bundle_dir"])) if self.spec.hidden else "none"
        cache = Path(launcher.baseline_cache()) / f"command-baseline-{digest.split(':')[-1][:16]}.json"
        if cache.is_file():
            self._baseline = json.loads(cache.read_text(encoding="utf-8"))
            return self._baseline
        runs = self.assessor.run_checks(self.spec, self.spec.public.workspace_dir)
        self._baseline = {"kind": self.kind, "digest": digest, "checks": [r.record(tail=600) for r in runs]}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(self._baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return self._baseline

    def executor_env(self, launcher: Any, m2_dir: Path) -> dict[str, str]:
        from .paths import tmp_root

        tmp = tmp_root()
        tmp.mkdir(parents=True, exist_ok=True)
        env = {"TMPDIR": str(tmp)}
        tc = self.toolchain or getattr(launcher, "toolchain", None)
        if getattr(getattr(self.profile, "build", None), "tool", "") == "maven" and tc is not None:
            env.update({"JAVA_HOME": str(tc.java_home),
                        "PATH": f"{tc.mvn_bin.parent}:{tc.java_home / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                        "MAVEN_ARGS": tc.executor_maven_args(m2_dir), "MAVEN_OPTS": "-Xmx2g"})
        elif self.kind in ("vek_openjml", "frontier_script"):
            jh = self.tools.get("java_home")
            if jh is not None:
                env.update({"JAVA_HOME": str(jh), "PATH": f"{Path(jh) / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}"})
            if self.tools.get("openjml_home") is not None:
                env["OPENJML_HOME"] = str(self.tools["openjml_home"])
        return env

    def executor_permissions(self, permissions: Sequence[Mapping[str, str]]) -> tuple[Mapping[str, str], ...]:
        """The task rule controls both OpenCode edits and the post-run T0 edit guard."""
        if self.kind != COMMAND_TASK_TYPE:
            return tuple(permissions)
        paths = command_build_paths(self.profile)
        resources = {r for p in paths for r in (p.rstrip("/") + ("/*" if p.endswith("/") else ""),
                                                   "*/" + p.rstrip("/") + ("/*" if p.endswith("/") else ""))}
        base = tuple(p for p in permissions if not (p.get("action") == "edit" and p.get("effect") == "deny"
                                                    and p.get("resource") in resources))
        if self.spec.metadata.get("allow_build_edits"):
            return base
        return (*base, *({"action": "edit", "resource": r, "effect": "deny"} for r in sorted(resources)))

    def collect_deliverable(self, work: Path, diff: str) -> tuple[bool, str, str]:
        """Return (delivered, selection text, kind); reports must be new/changed plain files."""
        from .kernel_sandbox import read_output_bytes

        mode = self.spec.metadata.get("deliverable", "diff") if self.kind == COMMAND_TASK_TYPE else "diff"
        data = read_output_bytes(work, work / "EVOH_REPORT.md", limit=1 << 20)
        before = read_output_bytes(self.spec.public.workspace_dir, self.spec.public.workspace_dir / "EVOH_REPORT.md", limit=1 << 20)
        report = data.decode("utf-8", "replace") if data and data != before else ""
        if mode in ("report", "either") and report.strip():
            return True, report, "report"
        if mode in ("diff", "either") and diff.strip():
            return True, diff, "diff"
        return False, "", mode

    # -- T0 -----------------------------------------------------------------------------------

    def _lane_flags(self, changed: Sequence[str]) -> list[str]:
        allowed = tuple(self.spec.public.editable_paths) + tuple(self.lane_extra)
        flags = [f"outside editable paths: {rel}" for rel in changed if self.spec.public.editable_paths
                 and not (rel == "EVOH_REPORT.md" and self.spec.metadata.get("deliverable") in ("report", "either"))
                 and not _editable_match(rel, allowed)]
        if self.kind == COMMAND_TASK_TYPE and not self.spec.metadata.get("allow_build_edits"):
            flags += [f"build/CI configuration edit: {rel}" for rel in changed if _build_path(rel, command_build_paths(self.profile))]
        return flags

    def _clean_copy(self, ws_dir: Path, dest: Path) -> Path:
        from .signals import copy_workspace

        return copy_workspace(Path(ws_dir), dest)

    def assess(self, launcher: Any, ws_dir: Path, *, run_id: str, run_dir: Path, baseline_files: Mapping[str, str],
               candidate_files: Mapping[str, str]) -> Any:
        from .signals import AssessmentOutcome, mandatory_gate, workspace_source_fingerprint

        changed = sorted(k for k in set(baseline_files) | set(candidate_files) if baseline_files.get(k) != candidate_files.get(k))
        build_changes: set[str] = set()
        has_setup = bool((self.spec.metadata.get("environment") or {}).get("setup"))
        if self.kind == COMMAND_TASK_TYPE and (has_setup or not self.spec.metadata.get("allow_build_edits")):
            before = _build_states(self.spec.public.workspace_dir, command_build_paths(self.profile))
            after = _build_states(Path(ws_dir), command_build_paths(self.profile))
            build_changes = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
            if not self.spec.metadata.get("allow_build_edits"):
                changed = sorted(set(changed) | build_changes)
        flags = self._lane_flags(changed)
        tmp = Path(tempfile.mkdtemp(prefix="evoh-spec-t0-"))
        try:
            res = self.assessor.assess_public(self.spec, self._clean_copy(ws_dir, tmp / "cand"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.public_results[run_id] = res
        self.lane_results[run_id] = AssessmentResult(
            self.spec.task_id, f"{self.kind}:edit_lane", "public", SignalStatus.FAILED if flags else SignalStatus.PASSED,
            "invalid_edit" if flags else "lane_ok", edit_guard_valid=not flags, edit_guard_reasons=tuple(flags))
        src_fp = workspace_source_fingerprint(Path(ws_dir))
        checks = list((res.details or {}).get("checks") or ()) if self.kind == COMMAND_TASK_TYPE else [
            {"name": "public_check", "command": " ".join(self.spec.public.public_check_cmd), "mandatory": True,
             "status": res.status.value, "exit_code": (res.commands[0].get("exit_code") if res.commands else None),
             "timed_out": False, "infrastructure": res.status == SignalStatus.INCONCLUSIVE, "wall_s": 0.0,
             "tail": str((res.details or {}).get("tail") or "")[-1500:], "verdict": res.verdict}]
        base = {c["name"]: c["status"] for c in (self.ensure_baseline(launcher).get("checks") or ())}
        regressions = tuple(f"{c['name']}" for c in checks if base.get(c["name"]) == "passed" and c["status"] == "failed")
        signals = tuple(self._check_signal(run_id, c, src_fp) for c in checks)
        statuses = [SignalStatus(c["status"]) for c in checks if c.get("mandatory", True)]
        if self.kind == COMMAND_TASK_TYPE:
            passed = mandatory_gate(statuses, forbidden=bool(flags))
        else:
            passed = mandatory_gate([res.status], forbidden=bool(flags))
        md = self._checks_md(checks, passed, flags, regressions)
        summary = {"kind": self.kind, "verdict": res.verdict, "checks": {c["name"]: c["status"] for c in checks},
                   "edit_lane": "violated" if flags else "ok"}
        if has_setup and build_changes:
            # Setup never re-runs on a candidate: changed setup inputs are graded against the start state's layer.
            summary["setup_inputs_changed"] = sorted(build_changes)[:20]
            md += ("- Setup inputs changed (" + ", ".join(f"`{p}`" for p in sorted(build_changes)[:5])
                   + "); checks used the setup layer built from the start state\n")
        return AssessmentOutcome(
            protocol_version=getattr(self.assessor, "version", f"{self.kind}-assessor"),
            run_id=run_id, source_fingerprint=src_fp, dependency_fingerprint="", mandatory_passed=passed,
            signals=signals, forbidden_edit_flags=tuple(flags),
            summary=summary,
            regressions=regressions, candidate_tests_status=SignalStatus.NOT_RUN.value, changed_files=tuple(changed),
            checks_md=md)

    def _check_signal(self, run_id: str, c: Mapping[str, Any], src_fp: str) -> SignalRecord:
        name = str(c["name"])
        return SignalRecord(
            signal_id=f"sig:{run_id}:check:{name}:{sha256_text(f'{run_id}:{src_fp}:{name}')[:8]}",
            run_id=run_id, signal_kind=f"public_check:{c['name']}", producer=f"evoh.{self.kind}-assessor",
            producer_version=str(getattr(self.assessor, "version", "1")), command=str(c.get("command") or ""),
            config_hash=sha256_text(str(c.get("command") or ""))[:16], source_fingerprint=src_fp, dependency_fingerprint="",
            coverage="public_check", status=SignalStatus(c["status"]), tag=SignalTag.PROJECT_CONFIGURED,
            evidence_class=EvidenceClass.T0,
            findings=({k: c.get(k) for k in ("name", "mandatory", "exit_code", "timed_out", "infrastructure", "wall_s")},),
            summary=f"{c['name']}: {c['status']} (exit {c.get('exit_code')})", recorded_at=time.time())

    @staticmethod
    def _checks_md(checks: Sequence[Mapping[str, Any]], passed: bool | None, flags: Sequence[str],
                   regressions: Sequence[str]) -> str:
        gate = {True: "passed", False: "failed", None: "inconclusive"}[passed]
        lines = ["### T0 checks (the task's public checks)", f"- Mandatory gate: **{gate}** (mandatory public checks + no edits "
                 "outside the editable paths)"]
        for c in checks:
            kind = "mandatory" if c.get("mandatory", True) else "advisory"
            extra = " (could not run)" if c.get("infrastructure") else " (timed out)" if c.get("timed_out") else ""
            lines.append(f"- `{c.get('command')}` ({c['name']}, {kind}): {c['status']}, exit {c.get('exit_code')}{extra}")
        if regressions:
            lines.append("- Checks that passed on the start state and fail now: " + ", ".join(f"`{r}`" for r in regressions))
        lines += [f"- Forbidden edit: {f}" for f in list(flags)[:10]]
        for c in checks:
            if c["status"] != "passed" and c.get("tail"):
                lines += ["", f"#### `{c['name']}` output (tail)", "```", str(c["tail"])[-1200:].rstrip(), "```"]
        return "\n".join(lines) + "\n"

    def assessor_results(self, run_id: str) -> dict[str, Any]:
        """Trusted task-type gate inputs for Fitness v2 (`fitness.task_gate_names`): the public check, and for VEK the
        public OpenJML check and the edit lane. Never a hidden result."""
        res = self.public_results.get(run_id)
        lane = self.lane_results.get(run_id)
        if res is None:
            return {}
        if self.kind == "frontier_script":
            out: dict[str, Any] = {"public_check": res}
            if str(self.spec.metadata.get("frontier_task")) == "JML1":
                out.update(openjml_esc=res, openjml_feasibility=res)
            if lane is not None:
                out["edit_guard"] = lane
            return out
        if self.kind == "vek_openjml":
            return {"openjml_esc": res, "openjml_feasibility": res, **({"edit_guard": lane} if lane is not None else {})}
        return {}

    # -- hidden evaluation ----------------------------------------------------------------------

    def evaluate_hidden(self, launcher: Any, ws_dir: Path, *, run_id: str, split: SplitKind, log_dir: Path | None) -> SignalRecord:
        from .signals import workspace_source_fingerprint
        from .tasks import split_to_hidden_evidence_class

        src_fp = workspace_source_fingerprint(Path(ws_dir))
        tmp = Path(tempfile.mkdtemp(prefix="evoh-spec-hidden-"))
        try:
            res = self.assessor.assess_hidden(self.spec, self._clean_copy(ws_dir, tmp / "cand"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        details = dict(res.details or {})
        if self.kind == COMMAND_TASK_TYPE:
            score = details.get("score")
            total = details.get("total") or 1
            passed = details.get("passed") or 0
            basis = f"acceptance:{details.get('score_mode')}"
        else:
            score = None if res.status == SignalStatus.INCONCLUSIVE else (1.0 if res.status == SignalStatus.PASSED else 0.0)
            total, passed, basis = 1, int(res.status == SignalStatus.PASSED), f"assessor:{res.assessor}"
        findings: tuple[dict[str, Any], ...] = ()
        if score is not None:
            findings = ({"f2p_basis": basis, "f2p_total": int(total), "f2p_passed": int(passed), "behavior_ok": int(passed),
                         "classes": {res.verdict: 1}, "p2p_regressions": [], "evaluable": True, "score": float(score),
                         "verdict": res.verdict, **{k: details[k] for k in ("metric", "median", "aggregation", "trials", "skipped")
                                                   if k in details}},)
        sid = f"sig:{run_id}:hidden_spec:{sha256_text(f'{run_id}:{src_fp}')[:8]}"
        raw_log: str | None = None
        if log_dir is not None:
            log_dir = Path(log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            lp = log_dir / f"{sid.replace(':', '_')}.json"
            lp.write_text(json.dumps(res.to_dict(), indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
            raw_log = str(lp)
        return SignalRecord(
            signal_id=sid, run_id=run_id, signal_kind="hidden_acceptance" if self.kind == COMMAND_TASK_TYPE else "hidden_assessor",
            producer=f"evoh.{self.kind}-assessor", producer_version=str(getattr(self.assessor, "version", "1")),
            command=self.kind, config_hash=sha256_text(json.dumps(dict(self.spec.hidden.extra) if self.spec.hidden else {},
                                                                     sort_keys=True, default=str))[:16],
            source_fingerprint=src_fp, dependency_fingerprint="", coverage=f"hidden:{self.kind}", status=res.status,
            tag=SignalTag.HARNESS_ADDED, evidence_class=split_to_hidden_evidence_class(split), raw_log_path=raw_log,
            findings=findings, summary=f"{res.verdict}: score={score}", recorded_at=time.time())

    # -- C10 --------------------------------------------------------------------------------------

    def c10_kwargs(self, launcher: Any, ws_dir: Path) -> dict[str, Any]:
        """C10 context: no Maven module or test baseline; command tasks check `command` requirements by running the
        task's public checks on a sandboxed copy of the current workspace."""
        out: dict[str, Any] = {"module": None, "baseline_failing": None}
        if self.kind != COMMAND_TASK_TYPE:
            return out
        checks = {c["name"]: c["command"] for c in self.spec.metadata.get("checks") or ()}
        mandatory = [c["name"] for c in self.spec.metadata.get("checks") or () if c.get("mandatory", True)]

        def runner(target: str) -> tuple[SignalStatus, dict[str, Any]]:
            names = [target] if target else mandatory
            if target and target not in checks:
                return SignalStatus.INCONCLUSIVE, {"error": f"no public check named {target!r}"}
            tmp = Path(tempfile.mkdtemp(prefix="evoh-c10-cmd-"))
            try:
                runs: list[CommandRun] = self.assessor.run_checks(self.spec, self._clean_copy(ws_dir, tmp / "cand"), names=names)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            status = CommandTaskAssessor.public_status([CommandRun(**{**r.__dict__, "mandatory": True}) for r in runs]) \
                if runs else SignalStatus.PASSED
            return status, {"checks": [r.record(tail=0) for r in runs]}

        out.update(command_runner=runner, command_checks=checks)
        return out


# ── Task adapters ────────────────────────────────────────────────────────────────────────────


@dataclass
class TaskAdapter:
    """One task of a stream, any kind (see the module docstring)."""

    kind: str
    task: Any  # PreparedJavaTask | TaskView
    profile: Any  # lang_profiles.LangProfile
    spec: TaskSpec | None = None
    launch: SpecLaunchAdapter | None = None
    bundle_dir: Path | None = None

    @property
    def java(self) -> bool:
        """Java/Maven-only mechanisms apply (Maven bundles)."""
        return self.kind in MAVEN_TASK_TYPES

    @property
    def c10_task_kind(self) -> str:
        if self.kind == "frontier_script" and self.spec is not None and str(self.spec.metadata.get("frontier_task")) == "JML1":
            return "frontier_jml"
        return self.kind

    @property
    def change_model_kind(self) -> str:
        """`java` (methods, entry points, API delta) for Java code, else the diff-level model."""
        if self.java or self.kind in ("vek_openjml", "frontier_script") or getattr(self.profile, "language", "") == "java":
            return "java"
        return "diff"

    @property
    def applicable_features(self) -> tuple[str, ...] | None:
        return tuple(self.spec.public.applicable_features) if self.spec is not None and not self.java else None

    @property
    def outcome_label(self) -> str:
        return "fail-to-pass fraction" if self.java else ("acceptance score" if self.kind == COMMAND_TASK_TYPE else "assessor outcome")

    def content_digest(self) -> str:
        from .block_stream import task_content_digest

        return task_content_digest(Path(self.bundle_dir or self.task.bundle_dir))

    def brief(self, presentation: str = "hard") -> str:
        if self.java:
            path = self.task.brief_hard_path if presentation == "hard" else self.task.brief_easy_path
            return Path(path).read_text(encoding="utf-8")
        assert self.spec is not None
        if self.kind != COMMAND_TASK_TYPE:
            return self.spec.public.brief_text
        return command_brief(self.spec, self.profile)

    def editor_shell_kwargs(self) -> dict[str, Any]:
        if self.java:
            return {"maven_module": self.task.maven_module}
        cmds = tuple(c["command"] for c in (self.spec.metadata.get("checks") or ())) if self.spec is not None else ()
        if not cmds and self.spec is not None:
            cmds = (" ".join(self.spec.public.public_check_cmd),) if self.spec.public.public_check_cmd else ()
        return {"check_commands": cmds, "probes_applicable": False}

    def env_hashes(self) -> dict[str, str]:
        if self.java:
            return {"jdk": "21"}
        return {"profile": f"{self.profile.name}:{self.profile.digest()[:12]}", "assessor": self.kind,
                **({"environment": str(self.spec.metadata["environment_digest"])}
                   if self.spec is not None and self.spec.metadata.get("environment_digest") else {})}

    def fix_patch(self, chosen_diff: str = "") -> tuple[str, str]:
        """`(patch, source)` for D-2's fix-identifier screen: Maven bundles their reference fix (`reference_fix`, else the
        hidden test patch, `reference_tests`); TaskSpec kinds a reference fix when the bundle has one (command:
        `<bundle>/reference_fix.patch`; VEK and frontier: the reference implementation against the start state), else
        the selected run's own diff (`selected_diff`, the screen then runs on the diff only), else nothing (`none`)."""
        if self.java:
            from .evo_runner import fix_patch_text

            text = fix_patch_text(self.task)
            if not text:
                return "", "none"
            return text, "reference_fix" if (Path(self.task.hidden_dir) / "reference_fix.patch").is_file() else "reference_tests"
        ref = self._reference_fix()
        if ref.strip():
            return ref, "reference_fix"
        if self.spec is not None and self.spec.metadata.get("deliverable") in ("report", "either") and not re.search(
                r"(?m)^(?:diff --git |--- a/)", chosen_diff):
            return "", "none"  # a report is selectable, but is not a patch for D-2 identifier screening
        if chosen_diff.strip() and not chosen_diff.startswith("(no code diff produced)"):
            return chosen_diff, "selected_diff"
        return "", "none"

    def _reference_fix(self) -> str:
        if self.spec is None:
            return ""
        if self.kind == COMMAND_TASK_TYPE:
            p = Path(self.task.bundle_dir) / "reference_fix.patch"
            return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        hid = self.spec.hidden
        pub = Path(self.spec.public.workspace_dir)
        pairs: list[tuple[Path, Path, str]] = []
        if self.kind == "vek_openjml" and hid is not None and hid.evaluator_dir is not None:
            pairs = [(pub / rel, Path(hid.evaluator_dir) / rel, rel) for rel in self.spec.public.editable_paths]
        elif self.kind == "frontier_script" and hid is not None and hid.reference_dir is not None:
            rel = str(self.spec.metadata.get("target_file") or "")
            pairs = [(pub / rel, Path(hid.reference_dir) / rel, rel)] if rel else []
        return "".join(_unified(a.read_text(encoding="utf-8", errors="replace"), b.read_text(encoding="utf-8", errors="replace"), rel)
                       for a, b, rel in pairs if a.is_file() and b.is_file())

    def failure_class(self, *, full_pass: bool | None, t0_passed: bool | None, run_dir: Path) -> str:
        if self.java:
            from .p_studies import failure_class

            return failure_class({"full_pass": full_pass, "t0_passed": t0_passed}, run_dir, Path(self.task.bundle_dir))
        return generic_failure_class(full_pass=full_pass, t0_passed=t0_passed, run_dir=run_dir, reference_patch=self._reference_fix())

    def not_applicable(self) -> dict[str, str]:
        """Mechanisms that do not apply to this task kind, with the reason (empty for Maven bundles)."""
        if self.java:
            return {}
        why = f"{self.kind} task (profile {self.profile.name})"
        return {
            "t0_maven_protocol": f"{NOT_APPLICABLE}: {why}; T0 is the task's public checks",
            "candidate_independent_tests": f"{NOT_APPLICABLE}: {why}; reproduction, preservation and entry-point tests are "
                                           "written and run for Java/Maven tasks only",
            "java_change_model": f"{NOT_APPLICABLE}: {why}; B1 uses the {self.change_model_kind} change model",
            "editor_run_probes": f"{NOT_APPLICABLE}: {why}; `run-tests` runs the task's public checks",
            "maven_t1_features": f"{NOT_APPLICABLE}: {why}",
            "c10_maven_checks": f"{NOT_APPLICABLE}: {why}; C10 kind for this task: {self.c10_task_kind}",
        }

    def record(self) -> dict[str, Any]:
        """Per-task facts for telemetry and the stream record."""
        out = {"kind": self.kind, "profile": self.profile.name, "profile_digest": self.profile.digest()[:16],
               "repository": self.task.repository}
        if not self.java:
            out["assessor"] = getattr(self.launch.assessor, "version", self.kind) if self.launch is not None else self.kind
            if self.spec is not None and self.kind == COMMAND_TASK_TYPE:
                out.update(deliverable=self.spec.metadata.get("deliverable", "diff"),
                           environment_digest=self.spec.metadata.get("environment_digest"),
                           allow_build_edits=bool(self.spec.metadata.get("allow_build_edits")))
        return out

    def registry_fields(self) -> dict[str, Any]:
        """Extra registry-row metadata for non-Maven kinds (Maven rows stay as they were)."""
        if self.java:
            return {}
        return {"task_kind": self.kind, "profile": self.profile.name}


def command_brief(spec: TaskSpec, profile: Any) -> str:
    """The executor brief of a command task: the user's brief, its public checks, the profile's environment section
    and rules, and the editable paths. Nothing about the acceptance."""
    lines = [spec.public.brief_text.rstrip(), "", "## Checks", "",
             "Run these from the repository root; the mandatory ones must pass when you finish:", ""]
    for c in spec.metadata.get("checks") or ():
        lines.append(f"- `{c['command']}`" + (" (mandatory)" if c.get("mandatory", True) else " (advisory)"))
    env = repo_environment_section(profile).strip()
    if env:
        lines += ["", env]
    if getattr(profile, "brief_rules", ""):
        rules = profile.brief_rules.strip()
        if spec.metadata.get("allow_build_edits"):
            # The stock profile rule has this exact suffix; explicit custom rules
            # replace it in profile_for_task and remain the operator's authority.
            rules = rules.replace(" and do not edit build or CI configuration", "")
            rules = rules.replace(" and do not edit build files (`pom.xml`, `.mvn/`)", "")
        lines += ["", "## Rules", "", rules]
    if spec.metadata.get("allow_build_edits"):
        lines += ["", "Build and CI configuration edits are permitted for this task."]
    elif isinstance(brief_override := (spec.metadata.get("profile_overrides") or {}).get("brief"), dict) and brief_override.get("rules"):
        # Custom rules replace the profile's wording but not the enforced default (allow_build_edits lifts it).
        lines += ["", "Build and CI configuration edits are not permitted for this task (enforced)."]
    if spec.metadata.get("deliverable", "diff") != "diff":
        lines += ["", "## Deliverable", "", "Write your report to `EVOH_REPORT.md`. " + (
            "A repository diff is also acceptable." if spec.metadata.get("deliverable") == "either" else "A report is required.")]
    if spec.metadata.get("environment"):
        lines += ["", "Grading uses the declared task environment; your own shell still runs on the host. "
                  "A host-shell check is not proof that the isolated grading check passes."]
    if spec.public.editable_paths:
        lines += ["", "Edit only these paths: " + ", ".join(f"`{p}`" for p in spec.public.editable_paths) + "."]
    return "\n".join(lines).rstrip() + "\n"


_WHOLE_REPO = {"module_flag": "", "module_scope": "", "module": ""}


def repo_command(profile: Any, kind: str, *, test: str = "SomeTest") -> str:
    """The profile's `build`/`test`/`targeted_test` command for the whole repository (no module selection: a command
    task names no module), "" when the profile has none."""
    raw = {"build": profile.build.build_command, "test": profile.build.test_command,
           "targeted_test": profile.build.targeted_test_command}[kind]
    return " ".join(raw.format(**_WHOLE_REPO, test=test).split()) if raw else ""


def repo_environment_section(profile: Any) -> str:
    """The profile's brief environment section for the whole repository (see `repo_command`)."""
    cmds = [f"build: `{c}`" for c in (repo_command(profile, "build"),) if c]
    cmds += [f"tests: `{c}`" for c in (repo_command(profile, "test"),) if c]
    return profile.brief_environment.format(**_WHOLE_REPO, commands=f" ({'; '.join(cmds)})" if cmds else "")


def _command_view(spec: TaskSpec) -> TaskView:
    from .signals import workspace_source_fingerprint

    bundle = Path(str(spec.metadata["bundle_dir"]))
    doc = json.loads((bundle / COMMAND_TASK_FILE).read_text(encoding="utf-8"))
    brief = bundle / str(doc["brief"])
    return TaskView(task_id=spec.task_id, repository=spec.repository, bundle_dir=bundle, workspace_dir=spec.public.workspace_dir,
                    hidden_dir=bundle / "hidden", brief_hard_path=brief, brief_easy_path=brief,
                    reference_patch_path=bundle / "reference_fix.patch",
                    start_source_fingerprint=workspace_source_fingerprint(spec.public.workspace_dir))


def _spec_view(spec: TaskSpec, bundle: Path) -> TaskView:
    from .signals import workspace_source_fingerprint

    return TaskView(task_id=spec.task_id, repository=spec.repository, bundle_dir=Path(bundle), workspace_dir=spec.public.workspace_dir,
                    hidden_dir=Path(bundle) / "hidden", brief_hard_path=Path(bundle) / COMMAND_TASK_FILE,
                    brief_easy_path=Path(bundle) / COMMAND_TASK_FILE, reference_patch_path=Path(bundle) / "reference_fix.patch",
                    start_source_fingerprint=workspace_source_fingerprint(spec.public.workspace_dir))


def load_task_adapter(t: Any, *, config: Any = None, toolchain: Any = None,
                      tools: Mapping[str, Path | None] | None = None) -> TaskAdapter:
    """The adapter of a stream task (`BlockTaskInput`: `payload["bundle"]`, `task_type`, `group_id`, `split`).

    Raises `UnsupportedTaskType` for a bundle the stream cannot run (no known marker file, a kind other than the
    recorded one, or a TaskSpec kind whose tools are not configured)."""
    from .lang_profiles import profile_for_task

    bundle = Path(str((t.payload or {}).get("bundle") or ""))
    if not bundle.is_dir():
        raise UnsupportedTaskType(f"{t.task_id}: no task bundle at {bundle}")
    if (bundle / "task_meta.json").is_file():
        if t.task_type not in MAVEN_TASK_TYPES:
            raise UnsupportedTaskType(f"{t.task_id}: a Maven bundle recorded as task type {t.task_type!r}")
        from .tasks import PreparedJavaTask

        task = PreparedJavaTask.load(bundle)
        meta = {**json.loads((bundle / "task_meta.json").read_text(encoding="utf-8")), "task_type": t.task_type}
        return TaskAdapter(t.task_type, task, profile_for_task(meta, config=config), bundle_dir=bundle)
    if not (bundle / COMMAND_TASK_FILE).is_file():
        raise UnsupportedTaskType(f"{t.task_id}: task type {t.task_type!r} is not executed by the stream runner (no task_meta.json "
                                  f"or task.json bundle; known kinds: {', '.join((*MAVEN_TASK_TYPES, *TASKSPEC_SCHEMAS.values()))})")
    doc = json.loads((bundle / COMMAND_TASK_FILE).read_text(encoding="utf-8"))
    kind = TASKSPEC_SCHEMAS.get(str(doc.get("schema") or ""))
    if kind is None or kind != t.task_type:
        raise UnsupportedTaskType(f"{t.task_id}: bundle schema {doc.get('schema')!r} is not the recorded task type {t.task_type!r}")
    if kind == COMMAND_TASK_TYPE:
        spec = load_command_task(bundle, group_id=str(t.group_id or ""), split=t.split)
        profile = profile_for_task(spec.metadata, config=config, workspace=spec.public.workspace_dir)
        assessor = CommandTaskAssessor(profile=profile, toolchain=toolchain, config=config)
        launch = SpecLaunchAdapter(spec, assessor, kind, profile, toolchain=toolchain)
        return TaskAdapter(kind, _command_view(spec), profile, spec, launch, bundle)
    tools = dict(tools if tools is not None else configured_tool_paths(config))
    problems = task_tool_problems(kind, tools, frontier_task=str(doc.get("frontier_task") or ""))
    if problems:
        raise UnsupportedTaskType(f"{t.task_id}: tool-unavailable: {'; '.join(problems)}")
    from .task_spec import FrontierScriptAssessor, VekOpenJmlAssessor

    if kind == "vek_openjml":
        from .vek_tasks import load_vek_bundle

        spec = load_vek_bundle(bundle, meta=doc)
        assessor: Any = VekOpenJmlAssessor(openjml_home=tools["openjml_home"], java_home=tools["java_home"],
                                           m2_cache=tools["vek_m2_repo"])
        lane_extra: tuple[str, ...] = ("agent-tests/",)
    else:
        from .frontier_tasks import load_frontier_bundle

        spec = load_frontier_bundle(bundle, meta=doc)
        assessor = FrontierScriptAssessor(java_home=tools["java_home"], **({"openjml_home": tools["openjml_home"]}
                                                                           if tools.get("openjml_home") else {}))
        lane_extra = ()
    if spec.task_id != bundle.name or spec.split != SplitKind.DEV:
        raise UnsupportedTaskType(f"{t.task_id}: bundle {bundle.name} records task {spec.task_id} ({spec.split.value})")
    profile = profile_for_task({"task_type": kind, "profile": doc.get("profile") or ""}, config=config,
                               workspace=spec.public.workspace_dir)
    launch = SpecLaunchAdapter(spec, assessor, kind, profile, toolchain=toolchain, tools=tools, lane_extra=lane_extra)
    return TaskAdapter(kind, _spec_view(spec, bundle), profile, spec, launch, bundle)


def task_profile_payload(info: BundleInfo, *, config: Any = None, profile_cfg: Mapping[str, Any] | None = None) -> dict[str, str]:
    """`{"profile", "profile_digest"}` for a task's stream payload when its profile is not the plain built-in default
    (Maven tasks without overrides keep their records unchanged), else {}."""
    from .lang_profiles import DEFAULT_PROFILE, load_profile, profile_for_task

    prof = profile_for_task(dict(info.meta), config=config, profile_cfg=profile_cfg, workspace=info.workspace)
    if prof.name == DEFAULT_PROFILE and prof.digest() == load_profile(DEFAULT_PROFILE).digest():
        return {}
    return {"profile": prof.name, "profile_digest": prof.digest()[:16]}


def public_runner_exec_scope(task: Any, profile: Any, *, recorded_scope: str | None = None,
                             forced_scope: str | None = None) -> str:
    """Executor scope for a new task, using only its public checks/start markers.

    Explicit historical scopes win without opening any bundle. Non-generic
    profiles retain their language authority. A generic command task must have
    been routed to DEV before its declaration is opened; inference parses check
    commands but never runs them, setup, acceptance or a model. Conflicting or
    partly unknown check languages stay generic rather than choosing the first.
    Stream callers must preserve recorded identity scopes before invoking this
    helper: inference is for a new empty learner, not an implicit migration.
    """
    from .lang_profiles import exec_scope, load_profile

    if recorded_scope is not None or forced_scope is not None:
        return exec_scope(profile, recorded_scope=recorded_scope, forced_scope=forced_scope)
    if isinstance(profile, str):
        profile = load_profile(profile)
    default = exec_scope(profile)
    if getattr(profile, "language", "generic") != "generic" or getattr(task, "task_type", "") != COMMAND_TASK_TYPE:
        return default
    if getattr(task, "split", None) != SplitKind.DEV:
        raise UnsupportedTaskType("public runner scope inference requires a DEV-routed task; bundle was not opened")
    raw_bundle = (getattr(task, "payload", None) or {}).get("bundle")
    if not raw_bundle:
        raise UnsupportedTaskType("public runner scope inference requires a command task bundle")
    doc = read_command_task(Path(raw_bundle))
    commands = [c.command for c in doc["checks"]]
    scopes = {exec_scope(profile, workspace=Path(doc["workspace_dir"]), runner=command) for command in commands}
    if not scopes:
        return exec_scope(profile, workspace=Path(doc["workspace_dir"]))
    return next(iter(scopes)) if len(scopes) == 1 else default


CheckRunner = Callable[[str], tuple[SignalStatus, Mapping[str, Any]]]
