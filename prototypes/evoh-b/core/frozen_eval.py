"""Frozen evaluation runner (`evoh eval`): executor-only runs of frozen trees on DEV and held-out tasks.

The final evaluation of Prototype B (`work/evoh-b/lid-eval/README.md`, P1) runs fixed harness trees (H0, the
seed-program tree H0p, a frozen state version's research champion or any archived tree, a tree file) on DEV,
HOLDOUT and PROSPECTIVE tasks with learning paused. Stage A needs one mode, `executor`: one launcher run per
(task, arm, replicate) unit with the executor configuration the stream's main arm uses for its base runs (the
`[stream]` executor variant, step cap and timeout, C10 from the tree, C12, sidecar features, program sub-call
models from the role map, the frozen bank read-only when the arm shows lessons), hidden evaluation under the
task's own split (V for HOLDOUT, F for PROSPECTIVE). Other modes (best-of-n, prep, paused recursion) are refused
until they exist (`EvalArm.mode`).

Critical properties (each has a test in `tests/test_frozen_eval.py` that fails without its guard):

- **E1 nothing learns.** The runner owns no learner: it never builds a stream runner, a task runner, a commit,
  a bank, library or archive writer. State is read from private copies of a published version (`_StateViews`);
  the bank reaches the sidecar as a per-run private copy with `exec_readonly`, and a run that writes into its
  copy is recorded (`bank_view_written`). An output directory inside a stream directory or a state version is
  refused, so no stream can pick up an evaluation run.
- **E2 frozen state.** Every referenced state version is digested (`state_tree_digest`: names, modes, bytes)
  before planning and after the run; a difference raises `StateVersionModified`. A resume refuses a version
  whose digest differs from the one recorded by the first invocation.
- **E3 exposure.** VAULT is refused outright. Before a run of a non-DEV or an evaluation-only DEV task (a composite or a
  `learning_eligible: false` row) starts, `ExposureLog.admit` appends a durable exposure row to the configuration's one
  exposure log (`[paths] eval_exposure_log`; fsynced, under a lock, check and append in one critical section) or
  refuses the unit. The rules apply to a task's lineage groups (its own and, for a composite, its constituents'):
  groups flagged in the held-out exposure record are refused, a HOLDOUT group serves at most `MAX_HOLDOUT_EVALUATIONS`
  distinct evaluation ids (ExposureLedger semantics), and an evaluation id is bound to one spec digest and one output
  directory. Declared splits, groups and panels must agree with the split manifests and pool manifests (routing fails
  closed: an unlisted task is refused).
- **Freeze.** HOLDOUT tasks, the `confirmatory` PROSPECTIVE panel and evaluation-only DEV tasks open only for a
  confirmatory spec whose `analysis_code_sha256` equals the hash frozen in `protocol/freeze.json` (`analysis_code_check`
  before planning, `exposure_decision` again at every admission); without a freeze record they are refused.
- **Pilot development.** A DEV composite whose manifest row has `cg_role: pilot_development` (pilot B's triples) is
  development material, not evaluation material: it is not evaluation-only and runs only under purpose `pilot` or
  `reference` (never in a confirmatory spec), with every run an exposure row and a private output directory, as for a
  held-out task. Streams keep withholding it (`learning_eligible: false`, `composed`; `heldout_pool`); rows mark it
  `pilot_development` so no confirmatory analysis counts it.
- **Custody.** With held-out or evaluation-only tasks the output directory must be private (outside the repository
  and every git work tree, or in a persistent private directory of one (`persistent_private_dir_ok`); never under a
  stream task root) and PROSPECTIVE bundles never lie in a git work tree
  (`check_custody`). Rows keep no held-out content: sub-call checks are reduced to `SUBCALL_CHECK_KEYS`.
- **E4 schedule.** The (task, arm, replicate) order is a seeded randomized complete-block design (blocks of one
  task and replicate in random order, arms shuffled within each block), reproducible from the seed and written
  to `schedule.jsonl` with each unit's assignment probability before any run; a resume verifies it.
- **E5 outcomes by the stream's rules; infrastructure is missing, never 0.** `graded_outcome` and `full_pass` are the
  stream's own (`evo_runner.graded_outcome`, `_full_pass`) on the run, and a rollout that raised is recorded as the
  stream records it (`recursion_v2._roll`): an errored episode (a non-zero exit or a wall-cap stop) scores as the
  stream scores it, 0, with no full pass and no repaired constituent, so an arm cannot hide failures as missing data.
  Status `infra_error` (outcome null) is the stream's infrastructure failure, an `infra_error: ` setup failure, and
  every failure before the rollout starts (adapter, launcher, T0 baseline, bank copy, materialising the tree). An
  unavailable kernel sandbox fails closed: no score, the unit stays pending and the evaluation stops.
- **E6 spend.** The spend guard (`pilot.SpendGuard` over the evaluation's journaled ledger) is consulted before
  every dispatch; a capped evaluation stops cleanly and a rerun with the same spec and output directory resumes,
  skipping units whose last row is terminal (idempotent by unit key). A resume must run the same spec (operational
  keys aside), mode (live or mock), executor configuration, configuration digest, schedule and arms as first resolved
  (frozen in `eval.json`); the first invocation's code and infra identity stay the record's, and a changed infra
  epoch is listed (each row carries its own). A confirmatory evaluation refuses a resume under another infra epoch or
  analysis-code hash. A free-disk preflight (`[runtime] min_free_disk_gb`, default 4 GiB) before every dispatch stops
  the evaluation cleanly (`disk_low`, the unit stays pending) when the evaluation, workspace or temporary filesystem
  runs low.

Hooks and coverage: an arm's `hooks` (default `[mechanisms] c11_hooks`, on) runs the harness-driven program hooks when
programs are on and its tree delivers `policies/c11_hooks.json` (package Q2a; part of H0p); `hooks: false` sets the
forced setting `c11_hooks: false` as the stream's main arm does with the mechanism off (arm `h0p-nohooks`). Each row
keeps who invoked each program call (`invoked_by`: `executor` or `hook:<name>`) and the counts
`program_calls_executor` / `program_calls_hook` (descriptive LID coverage).

Executor settings equal the stream main arm's for the same inputs (differential tests against
`evo_runner.EvoTaskRunner`), with one intended difference: a frozen evaluation shows every retrieved lesson (the
stream's randomized lesson inclusion, `[mechanisms] lesson_randomization`, is a learning-stream design).

Outputs in the output directory: `runs.jsonl` (`evoh.eval_run/v1`, exactly `RUN_ROW_FIELDS`, one row per unit attempt;
the last row per `unit_key` is the unit's state, see `final_rows`), `schedule.jsonl`, `eval.json` (spec digest, code
version, infra epoch, config digest, state digests, totals; never outcomes), `summary.md` (counts and costs per arm;
outcomes per arm only when the evaluation is not confirmatory: confirmatory outcomes live in `runs.jsonl` only).
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import socket
import stat
import subprocess
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import harness_tree as HT
from .config import DEFAULT_MECHANISMS, ModelRef, ResolvedConfig
from .ledger import BudgetExceededError, SpendCapReached
from .records import SplitKind, canonical_json, sha256_text
from .registry import REPO_ROOT
from .substrate_v2 import Install, RunView
from .visibility_control import VISIBILITY_ARMS, arm_to_executor_settings

SPEC_SCHEMA = "evoh.eval_spec/v1"
RUN_SCHEMA = "evoh.eval_run/v1"
SCHEDULE_SCHEMA = "evoh.eval_schedule/v1"
EXPOSURE_SCHEMA = "evoh.eval_exposure/v1"
RECORD_SCHEMA = "evoh.eval_record/v1"
POOL_MANIFEST_SCHEMA = "evoh.pool_manifest/v1"

PURPOSES = ("screening", "reference", "pilot", "checkpoint", "confirmatory")
EVAL_SPLITS = (SplitKind.DEV, SplitKind.HOLDOUT, SplitKind.PROSPECTIVE)
ARM_MODES = ("executor",)  # later: best-of-n with Fitness v2 + selector, prep, paused recursion
PROGRAM_LOCALITIES = ("bounded", "unbounded")
TREE_KEYWORDS = ("h0", "h0p")
SELECT_CHAMPION = "research-champion"
DESIGN = "randomized-complete-block"
STATUSES = ("completed", "infra_error", "refused", "spend_capped")
TERMINAL_STATUSES = frozenset({"completed", "infra_error", "refused"})
MAX_HOLDOUT_EVALUATIONS = 3  # ExposureLedger: a HOLDOUT group serves at most 3 decisions
CONFIRMATORY_PANEL = "confirmatory"
PILOT_PANEL = "pilot"
# A sealed pool panel measured by probe mode only (`evoh eval probe`): opened like the confirmatory panel (a confirmatory
# spec with the frozen analysis hash), never by an executor arm.
PROBE_ONLY_PANEL = "probe_only"
PROBE_ARM_PREFIX = "probe:"  # exposure-row arms of probe mode (`lid_probe`); reserved: no evaluation arm is named so
UNSEEN_COMBINATION = "unseen_combination"  # the composer's `cg_role` of a composite (`compositional_tasks`; pinned by a test)
# `cg_role` of a DEV composite built as pilot development material (pilot B): not evaluation-only, runs only under these
# purposes (never confirmatory), every run logged as an exposure, outputs private.
PILOT_DEVELOPMENT = "pilot_development"
PILOT_DEVELOPMENT_PURPOSES = ("pilot", "reference")
DEFAULT_MARGIN_USD = 0.25  # one unknown-cost allowance: in-flight runs are already charged by the guard
DEFAULT_MOCK_CAP_USD = 25.0
# Research defaults (the plan's evidence directory); `[paths] eval_exposure_log` overrides the log (a spec may only name
# the configured one).
DEFAULT_EXPOSURE_LOG = REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "assignment" / "exposures.jsonl"
DEFAULT_POOL_MANIFEST = REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "assignment" / "pool-manifest.json"
# The analysis package's freeze record (`core.lid_eval_analysis.FREEZE_PATH`; pinned by a test).
DEFAULT_FREEZE_PATH = REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "protocol" / "freeze.json"
# How fast or how far an evaluation runs, never what it measures: outside the spec digest, so a resume may change them.
OPERATIONAL_SPEC_KEYS = frozenset({"cap_usd", "margin_usd", "parallel"})
# Executor-side sub-call models come from the role map, never from the sidecar's own config (as in the stream).
PROGRAM_ROLE_KEYS = (("program_sub_model", "program_sub"), ("rlm_root_model", "rlm_root"), ("rlm_sub_model", "rlm_sub"),
                     ("distill_model", "reflector"))
# What a row keeps of a sidecar program-call record: names, hashes, acceptance and oracle results, never claims,
# arguments or error text (held-out content could appear there). Each row call also has `failed`,
# `subcalls_dispatched`, `subcalls_answered` and `subcall_checks` (each reduced to `SUBCALL_CHECK_KEYS`).
PROGRAM_CALL_KEYS = ("call", "program", "program_hash", "source", "accepted", "abstained", "oracle_rejected",
                     "oracle_verified", "oracle_kind", "sub_calls", "cost_usd", "cost_unknown_calls",
                     "refused_sub_calls", "sub_call_model", "wall_s", "limit_violations", "locality", "program_locality",
                     "sandboxed", "invoked_by")
# Who invoked a program call (package Q2a): the executor's own `evoh_program` call or a harness hook (`hook:<name>`).
INVOKED_BY_EXECUTOR = "executor"
_INVOKED_BY_RE = re.compile(r"^(executor|hook:[A-Za-z0-9][A-Za-z0-9_.:+-]{0,58})$")
# What a row keeps of one sub-call check: never the item, the ground truth, the model's answer, the input digest or a
# semantic check's private fields (`rule_answer`, `test_id`, `target`). `semantic` / `semantic_kind` (Q1: `fault_site`,
# `same_change`) mark the checks labelled at analysis time; the `prompt_*` flags (Q1) say what the sub-call's prompt
# held: a superset of the bounded prompt, a windowed log, whole sources (booleans, for the locality contrast).
SUBCALL_PROMPT_FLAGS = ("prompt_superset", "prompt_log_windowed", "prompt_sources_included")
SUBCALL_CHECK_KEYS = ("program_name", "sub_call", "oracle_kind", "oracle_passed", "passed", "linked", "input_chars",
                      "locality", "semantic", "semantic_kind", *SUBCALL_PROMPT_FLAGS)
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$")
_KIND_RE = re.compile(r"^(single|composite([2-9]))$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# `evoh.eval_run/v1`: every row has exactly these fields (checked on write). Outcome, cost and run fields are null
# for `refused` and `spend_capped` rows and for runs that never produced a result.
RUN_ROW_FIELDS = (
    # identity of the unit and its place in the schedule
    "schema", "eval_id", "purpose", "unit_key", "schedule_index", "block_index", "position_in_block", "propensity",
    "task_id", "group_id", "lineage_group_ids", "split", "panel", "kind", "constituents", "task_purpose",
    "arm", "arm_mode", "replicate", "attempt", "run_id", "run_dir",
    # status and outcome (E5: infra_error and unsettled labels are null, never 0)
    "status", "status_detail", "label_settled", "graded_outcome", "full_pass", "t0_passed", "f2p_fraction",
    "p2p_regressions", "hidden_status", "hidden_evidence_class", "constituent_outcomes", "constituent_outcomes_note",
    # cost and effort
    "cost_usd", "cost_unknown_calls", "executor_cost_usd", "wall_s", "steps", "delivered", "episode_error",
    # artifacts LID reads, program calls (with their coverage: executor-chosen vs hook-driven) and executor settings
    "trajectory_path", "episode_stream_path", "program_calls", "program_calls_executor", "program_calls_hook",
    "executor_settings", "c10_decision",
    # the arm as run
    "visibility_arm", "stock", "programs", "program_locality", "hooks", "bank", "bank_view_written", "tree_id",
    "tree_fingerprint", "tree_source", "state_version", "identity_stamp", "infra_epoch", "bundle_digest",
    # pilot-development material (rows the analysis excludes by `cg_role`, whatever their purpose)
    "learning_eligible", "pilot_development", "cg_role", "started_at", "finished_at", "recorded_at",
)


class EvalSpecError(ValueError):
    """The evaluation spec (or its routing, trees or state versions) is refused; nothing ran."""


class StateVersionModified(RuntimeError):
    """A referenced state version is not byte-identical to the digest taken before the evaluation (E2)."""


class EvalLocked(RuntimeError):
    """Another process owns this evaluation directory."""


def _now_iso(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if t is None else t))


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text))


def _digest(obj: Any) -> str:
    return sha256_text(canonical_json(obj))


# ── durable files ────────────────────────────────────────────────────────────────────────────


def _fsync_dir(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class TornJsonlError(EvalSpecError):
    """A JSONL file holds an unparsable line that is not its last one (corruption, not a crash's torn tail)."""


def append_jsonl_durable(path: Path, row: Mapping[str, Any]) -> None:
    """Append one JSON line and fsync it (and the directory when the file is new) before returning.

    A torn final line left by a crash (bytes after the last newline) is cut off first: that write never completed, and
    appending after it would turn it into a corrupt middle line. Callers serialize appends (a lock per file)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    created = not path.exists()
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size > 0 and os.pread(fd, 1, size - 1) != b"\n":
            keep = size  # scan back to the last newline; everything after it is the torn line
            while keep > 0:
                start = max(0, keep - (1 << 16))
                cut = os.pread(fd, keep - start, start).rfind(b"\n")
                if cut >= 0:
                    keep = start + cut + 1
                    break
                keep = start
            os.ftruncate(fd, keep)
            size = keep
        data = memoryview((json.dumps(dict(row), sort_keys=True, default=str, allow_nan=False) + "\n").encode())
        off = size
        while data:
            n = os.pwrite(fd, data, off)
            data, off = data[n:], off + n
        os.fsync(fd)
    finally:
        os.close(fd)
    if created:
        _fsync_dir(path.parent)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Rows of a JSONL file (none when absent). An unparsable final line (a crash's torn tail) is skipped; an
    unparsable line before the last one raises `TornJsonlError` (corruption is never read past silently)."""
    p = Path(path)
    if not p.is_file():
        return []
    lines = [ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    rows: list[dict[str, Any]] = []
    for i, line in enumerate(lines):
        try:
            row = json.loads(line)
        except ValueError:
            if i == len(lines) - 1:
                continue
            raise TornJsonlError(f"{p}: line {i + 1} of {len(lines)} is not JSON (corruption before the last line)") from None
        if isinstance(row, dict):
            rows.append(row)
    return rows


@contextmanager
def _flock(path: Path, *, blocking: bool = True) -> Iterator[None]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise EvalLocked(f"{path} is held by another process") from None
        yield
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, obj: Any) -> None:
    from .durable import atomic_write_json

    atomic_write_json(Path(path), obj)


def state_tree_digest(root: Path) -> str:
    """Digest of a directory tree: every entry's relative path, type, permission bits and bytes (symlinks by target).

    Two trees have the same digest iff they are byte-identical with the same names and modes (E2)."""
    root = Path(root)
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        d = Path(dirpath)
        rel_d = d.relative_to(root).as_posix()
        h.update(b"D" + rel_d.encode() + b"\0" + oct(stat.S_IMODE(os.lstat(d).st_mode)).encode() + b"\0")
        for name in sorted(filenames):
            p = d / name
            rel = p.relative_to(root).as_posix().encode()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                h.update(b"L" + rel + b"\0" + os.readlink(p).encode() + b"\0")
                continue
            h.update(b"F" + rel + b"\0" + oct(stat.S_IMODE(st.st_mode)).encode() + b"\0")
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            h.update(b"\0")
    return "sha256:" + h.hexdigest()


# ── spec ─────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class EvalTask:
    """One task row of a spec (after routing: split, group, lineage groups and panel are authoritative)."""

    task_id: str
    bundle: Path
    split: SplitKind
    group_id: str = ""
    panel: str | None = None
    kind: str = "single"
    constituents: tuple[str, ...] = ()
    purpose: str = ""
    lineage_group_ids: tuple[str, ...] = ()
    sealed_digest: str | None = None  # the pool manifest's content digest: the bundle run must be the sealed one
    # A DEV task that is evaluation material, never learning material: its manifest row says `learning_eligible: false`,
    # or it is a composite (declared constituents, an `unseen_combination`, constituent ancestry or a `composed` source).
    evaluation_only: bool = False
    # A DEV row with `cg_role: pilot_development`: development material (purposes `PILOT_DEVELOPMENT_PURPOSES` only),
    # logged as an exposure, never evaluation-only and never in a confirmatory spec.
    pilot_development: bool = False
    cg_role: str = ""  # the split manifests' composite role (`unseen_combination`, `pilot_development`, ...), "" if none

    @property
    def logged(self) -> bool:
        """Whether a run of this task is an exposure row (non-DEV, evaluation-only or pilot-development)."""
        return self.split != SplitKind.DEV or self.evaluation_only or self.pilot_development


@dataclass(frozen=True)
class TreeSource:
    """`h0`, `h0p`, a published state version with a selection (`research-champion` or a tree id), or a tree file."""

    kind: str  # "h0" | "h0p" | "state" | "file"
    state: Path | None = None
    select: str = SELECT_CHAMPION
    fallback: str | None = None  # state without an active archive entry: "h0" | "h0p" (default: the stream's start tree)
    file: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        if self.kind in TREE_KEYWORDS:
            return {"kind": self.kind}
        if self.kind == "file":
            return {"kind": "file", "file": str(self.file)}
        return {"kind": "state", "state": str(self.state), "select": self.select, "fallback": self.fallback}


@dataclass(frozen=True)
class EvalArm:
    name: str
    tree: TreeSource
    mode: str = "executor"
    stock: bool = False
    programs: bool | None = None  # None: on iff the tree delivers programs (and `[mechanisms] c11_programs`)
    program_locality: str = "bounded"
    visibility_arm: str = "none"
    bank: bool = False
    strip_programs: bool = False
    c10: bool | None = None  # None: `[mechanisms] c10_required_checks`
    c12: bool | None = None  # None: `[mechanisms] c12_call_budget`
    # Harness-driven program hooks (`HOOKS_POLICY_PATH`, package Q2a). None: `[mechanisms] c11_hooks` (default on); they
    # run when programs are on and the tree delivers the hooks policy. False: the executor gets `c11_hooks: false`.
    hooks: bool | None = None
    replicates: int | None = None  # None: the spec's `replicates`


@dataclass(frozen=True)
class EvalSpec:
    eval_id: str
    purpose: str
    confirmatory: bool
    analysis_code_sha256: str | None
    seed: int
    replicates: int
    tasks: tuple[EvalTask, ...]
    arms: tuple[EvalArm, ...]
    digest: str
    cap_usd: float | None = None
    margin_usd: float | None = None
    parallel: int | None = None
    exposure_log: Path | None = None
    manifests: tuple[Path, ...] = ()
    pool_manifests: tuple[Path, ...] | None = None  # None: the default pool manifest when it exists
    heldout_exposure: tuple[Path, ...] = ()
    executor: Mapping[str, Any] = field(default_factory=dict)
    source: Path | None = None


def spec_digest(doc: Mapping[str, Any]) -> str:
    """Digest of a spec without its operational keys (`OPERATIONAL_SPEC_KEYS`)."""
    return _digest({k: v for k, v in doc.items() if k not in OPERATIONAL_SPEC_KEYS})


def _path(value: Any, base: Path) -> Path:
    p = Path(str(value)).expanduser()
    return p if p.is_absolute() else (base / p)


def _bool(raw: Mapping[str, Any], key: str, default: bool | None, errs: list[str], where: str) -> bool | None:
    v = raw.get(key, default)
    if v is not None and not isinstance(v, bool):
        errs.append(f"{where}: {key} must be true or false, got {v!r}")
        return default
    return v


def _parse_tree(raw: Any, base: Path, errs: list[str], where: str) -> TreeSource:
    if isinstance(raw, str):
        if raw in TREE_KEYWORDS:
            return TreeSource(kind=raw)
        errs.append(f"{where}: tree {raw!r} is not h0, h0p, {{\"state\": ...}} or {{\"file\": ...}}")
        return TreeSource(kind="h0")
    if isinstance(raw, Mapping) and "state" in raw and "file" not in raw:
        for key in sorted(set(raw) - {"state", "select", "fallback"}):
            errs.append(f"{where}: unknown tree field {key!r}")
        select = str(raw.get("select") or SELECT_CHAMPION)
        fallback = raw.get("fallback")
        if fallback is not None and fallback not in TREE_KEYWORDS:
            errs.append(f"{where}: tree fallback must be h0 or h0p, got {fallback!r}")
            fallback = None
        if select != SELECT_CHAMPION and not select.startswith("gen:"):
            errs.append(f"{where}: tree select must be {SELECT_CHAMPION!r} or an archive tree id (gen:...), got {select!r}")
        return TreeSource(kind="state", state=_path(raw["state"], base), select=select, fallback=fallback)
    if isinstance(raw, Mapping) and "file" in raw and "state" not in raw:
        for key in sorted(set(raw) - {"file"}):
            errs.append(f"{where}: unknown tree field {key!r}")
        return TreeSource(kind="file", file=_path(raw["file"], base))
    errs.append(f"{where}: tree must be h0, h0p, {{\"state\": ..., \"select\": ...}} or {{\"file\": ...}}, got {raw!r}")
    return TreeSource(kind="h0")


def _parse_arm(raw: Any, base: Path, errs: list[str], i: int) -> EvalArm | None:
    if not isinstance(raw, Mapping):
        errs.append(f"arms[{i}]: not an object")
        return None
    name = str(raw.get("name") or "")
    where = f"arm {name or i!r}"
    if not _NAME_RE.fullmatch(name):
        errs.append(f"arms[{i}]: name {name!r} must match {_NAME_RE.pattern}")
    elif name.startswith(PROBE_ARM_PREFIX):
        errs.append(f"arms[{i}]: name {name!r}: the prefix {PROBE_ARM_PREFIX!r} is reserved for probe mode")
    known = {"name", "mode", "tree", "stock", "programs", "program_locality", "visibility_arm", "bank", "strip_programs",
             "c10", "c12", "hooks", "replicates", "note"}
    for key in sorted(set(raw) - known):
        errs.append(f"{where}: unknown field {key!r}")
    mode = str(raw.get("mode") or "executor")
    if mode not in ARM_MODES:
        errs.append(f"{where}: mode {mode!r} is not implemented (implemented: {list(ARM_MODES)})")
    tree = _parse_tree(raw.get("tree", "h0"), base, errs, where)
    locality = str(raw.get("program_locality") or "bounded")
    if locality not in PROGRAM_LOCALITIES:
        errs.append(f"{where}: program_locality must be one of {list(PROGRAM_LOCALITIES)}, got {locality!r}")
    vis = str(raw.get("visibility_arm") or "none")
    if vis not in VISIBILITY_ARMS:
        errs.append(f"{where}: visibility_arm must be one of {list(VISIBILITY_ARMS)}, got {vis!r}")
    reps = raw.get("replicates")
    if reps is not None and (isinstance(reps, bool) or not isinstance(reps, int) or reps < 1):
        errs.append(f"{where}: replicates must be an integer >= 1")
        reps = None
    arm = EvalArm(
        name=name, tree=tree, mode=mode, stock=bool(_bool(raw, "stock", False, errs, where)),
        programs=_bool(raw, "programs", None, errs, where), program_locality=locality, visibility_arm=vis,
        bank=bool(_bool(raw, "bank", False, errs, where)), strip_programs=bool(_bool(raw, "strip_programs", False, errs, where)),
        c10=_bool(raw, "c10", None, errs, where), c12=_bool(raw, "c12", None, errs, where),
        hooks=_bool(raw, "hooks", None, errs, where), replicates=reps,
    )
    if arm.stock and (tree.kind != "h0" or arm.programs or arm.bank or vis != "none" or arm.strip_programs
                      or locality != "bounded" or arm.c10 or arm.c12 or arm.hooks):
        errs.append(f"{where}: a stock arm runs stock OpenCode on H0 (tree h0, no programs, hooks, bank or visibility arm)")
    if arm.bank and tree.kind != "state":
        errs.append(f"{where}: bank: true needs a state-version tree (the bank is the version's frozen bank)")
    lessons = vis in ("lessons", "view+lessons")
    if lessons and not arm.bank:
        errs.append(f"{where}: visibility_arm {vis!r} shows lessons and needs bank: true")
    if arm.bank and not lessons:
        errs.append(f"{where}: bank: true has no effect unless visibility_arm shows lessons (lessons, view+lessons)")
    if locality == "unbounded" and arm.programs is False:
        errs.append(f"{where}: program_locality 'unbounded' needs programs on")
    return arm


def _parse_task(raw: Any, base: Path, errs: list[str], i: int) -> EvalTask | None:
    if not isinstance(raw, Mapping):
        errs.append(f"tasks[{i}]: not an object")
        return None
    tid = str(raw.get("task_id") or "")
    where = f"task {tid or i!r}"
    if not tid or "/" in tid or tid in (".", ".."):
        errs.append(f"tasks[{i}]: task_id {tid!r} is not a plain task id")
        return None
    known = {"task_id", "bundle", "split", "group_id", "panel", "kind", "constituents", "purpose", "note"}
    for key in sorted(set(raw) - known):
        errs.append(f"{where}: unknown field {key!r}")
    split_raw = str(raw.get("split") or "")
    if split_raw == SplitKind.VAULT.value:
        errs.append(f"{where}: VAULT tasks are never evaluated (refused outright)")
        return None
    try:
        split = SplitKind(split_raw)
    except ValueError:
        errs.append(f"{where}: split must be one of {[s.value for s in EVAL_SPLITS]}, got {split_raw!r}")
        return None
    if split not in EVAL_SPLITS:
        errs.append(f"{where}: split {split.value} is not evaluated (DEV, HOLDOUT, PROSPECTIVE only)")
        return None
    if not raw.get("bundle"):
        errs.append(f"{where}: bundle is required")
        return None
    cons = raw.get("constituents") or []
    if not isinstance(cons, list) or not all(isinstance(c, str) and c for c in cons):
        errs.append(f"{where}: constituents must be a list of task ids")
        cons = []
    kind = raw.get("kind")
    if kind is not None:
        m = _KIND_RE.fullmatch(str(kind))
        if m is None:
            errs.append(f"{where}: kind must be single or compositeN (N >= 2), got {kind!r}")
        elif m.group(2) and len(cons) != int(m.group(2)):
            errs.append(f"{where}: kind {kind} needs {m.group(2)} constituents, got {len(cons)}")
        elif not m.group(2) and cons and cons != [tid]:
            errs.append(f"{where}: a single task has no constituents other than itself")
    panel = raw.get("panel")
    return EvalTask(task_id=tid, bundle=_path(raw["bundle"], base), split=split, group_id=str(raw.get("group_id") or ""),
                    panel=str(panel) if panel not in (None, "") else None,
                    kind=str(kind) if kind is not None else "", constituents=tuple(cons),
                    purpose=str(raw.get("purpose") or ""))


def parse_spec(doc: Mapping[str, Any], *, base_dir: Path, source: Path | None = None) -> EvalSpec:
    """Validate an `evoh.eval_spec/v1` document (pure: no file is read). Raises `EvalSpecError` listing every problem.

    Relative paths (bundles, tree files and state versions, manifests, the exposure log) are relative to `base_dir`
    (the spec file's directory)."""
    errs: list[str] = []
    if not isinstance(doc, Mapping):
        raise EvalSpecError("the spec is not a JSON object")
    if doc.get("schema") != SPEC_SCHEMA:
        errs.append(f"schema must be {SPEC_SCHEMA!r}, got {doc.get('schema')!r}")
    known = {"schema", "eval_id", "purpose", "confirmatory", "analysis_code_sha256", "seed", "replicates", "tasks", "arms",
             "cap_usd", "margin_usd", "parallel", "exposure_log", "manifests", "pool_manifests", "heldout_exposure",
             "executor", "note", "built_by"}
    for key in sorted(set(doc) - known):
        errs.append(f"unknown spec field {key!r}")
    base = Path(base_dir)
    purpose = str(doc.get("purpose") or "")
    if purpose not in PURPOSES:
        errs.append(f"purpose must be one of {list(PURPOSES)}, got {purpose!r}")
    confirmatory = doc.get("confirmatory", False)
    if not isinstance(confirmatory, bool):
        errs.append("confirmatory must be true or false")
        confirmatory = False
    code_hash = doc.get("analysis_code_sha256")
    if code_hash is not None and not (isinstance(code_hash, str) and _SHA256_RE.fullmatch(code_hash)):
        errs.append("analysis_code_sha256 must be 64 lowercase hex characters")
        code_hash = None
    if (purpose == "confirmatory") != bool(confirmatory):
        errs.append("purpose 'confirmatory' and confirmatory: true go together")
    if confirmatory and not code_hash:
        errs.append("a confirmatory evaluation needs analysis_code_sha256 (the recorded hash of the analysis code)")
    seed, reps = doc.get("seed", 0), doc.get("replicates", 1)
    if isinstance(seed, bool) or not isinstance(seed, int):
        errs.append("seed must be an integer")
        seed = 0
    if isinstance(reps, bool) or not isinstance(reps, int) or reps < 1:
        errs.append("replicates must be an integer >= 1")
        reps = 1
    tasks = [t for i, raw in enumerate(doc.get("tasks") or ()) if (t := _parse_task(raw, base, errs, i)) is not None]
    arms = [a for i, raw in enumerate(doc.get("arms") or ()) if (a := _parse_arm(raw, base, errs, i)) is not None]
    if not doc.get("tasks"):
        errs.append("tasks: at least one task is required")
    if not doc.get("arms"):
        errs.append("arms: at least one arm is required")
    for label, ids in (("task", [t.task_id for t in tasks]), ("arm", [a.name for a in arms])):
        dups = sorted({x for x in ids if ids.count(x) > 1})
        if dups:
            errs.append(f"duplicate {label} ids: {dups}")
    cap = doc.get("cap_usd")
    margin = doc.get("margin_usd")
    parallel = doc.get("parallel")
    for key, v in (("cap_usd", cap), ("margin_usd", margin)):
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            errs.append(f"{key} must be a non-negative number")
    if parallel is not None and (isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1):
        errs.append("parallel must be an integer >= 1")
    executor = doc.get("executor") or {}
    if not isinstance(executor, Mapping) or set(executor) - {"variant", "step_cap", "rollout_timeout_s"}:
        errs.append("executor may only override variant, step_cap and rollout_timeout_s")
        executor = {}
    for key in ("step_cap", "rollout_timeout_s"):
        v = executor.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
            errs.append(f"executor.{key} must be a positive integer")
    if executor.get("variant") is not None and not isinstance(executor.get("variant"), str):
        errs.append("executor.variant must be a string ('' keeps the executor role's own variant)")
    for key in ("manifests", "pool_manifests", "heldout_exposure"):
        v = doc.get(key)
        if v is not None and (not isinstance(v, list) or not all(isinstance(p, str) and p for p in v)):
            errs.append(f"{key} must be a list of paths")
    if doc.get("exposure_log") is not None and not (isinstance(doc["exposure_log"], str) and doc["exposure_log"]):
        errs.append("exposure_log must be a path")
    pool = doc.get("pool_manifests")
    if errs:
        raise EvalSpecError("evaluation spec refused:\n- " + "\n- ".join(errs))
    digest = spec_digest(doc)
    eval_id = str(doc.get("eval_id") or f"eval-{digest[:12]}")
    if not _NAME_RE.fullmatch(eval_id):
        raise EvalSpecError(f"evaluation spec refused:\n- eval_id {eval_id!r} must match {_NAME_RE.pattern}")
    return EvalSpec(
        eval_id=eval_id, purpose=purpose, confirmatory=bool(confirmatory), analysis_code_sha256=code_hash,
        seed=int(seed), replicates=int(reps), tasks=tuple(tasks), arms=tuple(arms), digest=digest,
        cap_usd=float(cap) if cap is not None else None, margin_usd=float(margin) if margin is not None else None,
        parallel=int(parallel) if parallel is not None else None,
        exposure_log=_path(doc["exposure_log"], base) if doc.get("exposure_log") else None,
        manifests=tuple(_path(p, base) for p in doc.get("manifests") or ()),
        pool_manifests=None if pool is None else tuple(_path(p, base) for p in pool),
        heldout_exposure=tuple(_path(p, base) for p in doc.get("heldout_exposure") or ()),
        executor=dict(executor), source=source,
    )


def load_spec(path: Path) -> tuple[dict[str, Any], EvalSpec]:
    p = Path(path).resolve()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalSpecError(f"cannot read the spec {p}: {exc}") from None
    return doc, parse_spec(doc, base_dir=p.parent, source=p)


# ── routing ──────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PoolRow:
    task_id: str
    split: SplitKind
    group_id: str
    panel: str | None
    kind: str | None
    constituents: tuple[str, ...]
    constituent_groups: tuple[str, ...]
    content_digest: str | None = None  # `block_stream.task_content_digest` of the sealed bundle
    bundle_relpath: str | None = None  # the bundle's place in the extracted pool archive


def load_pool_manifest(path: Path) -> dict[str, PoolRow]:
    """Routing rows of an `evoh.pool_manifest/v1` (ids, split, group, panel, kind, constituents, digests; never contents).

    Rows are read from `rows` (P2's sealed manifest) or `tasks` (a list of objects with `task_id`, or an object keyed by
    task id); a row without a split is PROSPECTIVE (the pool's split), without a group its own group `pool:<task_id>`.
    Constituent groups come from `ancestry_group_ids` (or `constituent_groups`)."""
    p = Path(path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalSpecError(f"pool manifest {p}: {exc}") from None
    if not isinstance(doc, Mapping) or doc.get("schema") != POOL_MANIFEST_SCHEMA:
        raise EvalSpecError(f"pool manifest {p}: schema is not {POOL_MANIFEST_SCHEMA!r}")
    raw = doc.get("rows", doc.get("tasks"))
    if isinstance(raw, Mapping):
        items = [{"task_id": k, **dict(v)} for k, v in raw.items() if isinstance(v, Mapping)]
    elif isinstance(raw, list):
        items = [dict(r) for r in raw if isinstance(r, Mapping)]
    else:
        raise EvalSpecError(f"pool manifest {p}: no `rows`")
    out: dict[str, PoolRow] = {}
    for r in items:
        tid = str(r.get("task_id") or "")
        if not tid:
            raise EvalSpecError(f"pool manifest {p}: a row without task_id")
        try:
            split = SplitKind(str(r.get("split") or SplitKind.PROSPECTIVE.value))
        except ValueError:
            raise EvalSpecError(f"pool manifest {p}: {tid} has an unknown split {r.get('split')!r}") from None
        cons = tuple(str(c) for c in r.get("constituents") or ())
        kind = r.get("kind")
        groups = r.get("ancestry_group_ids") or r.get("constituent_groups") or ()
        out[tid] = PoolRow(tid, split, str(r.get("group_id") or f"pool:{tid}"), str(r["panel"]) if r.get("panel") else None,
                           str(kind) if kind else None, cons, tuple(str(g) for g in groups),
                           str(r["content_digest"]) if r.get("content_digest") else None,
                           str(r["bundle_relpath"]) if r.get("bundle_relpath") else None)
    return out


def learning_ineligible_ids(manifests: Sequence[Path]) -> set[str]:
    """Task ids whose manifest or addendum row says `learning_eligible: false` (as `heldout_pool.learning_ineligible_ids`
    reads them; equality is tested)."""
    out: set[str] = set()
    for p in manifests:
        try:
            doc = json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise EvalSpecError(f"split manifest {p}: {exc}") from None
        for row in (doc.get("assignments") or doc.get("rows") or ()) if isinstance(doc, Mapping) else ():
            if isinstance(row, Mapping) and row.get("learning_eligible") is False:
                out |= {str(t) for t in row.get("task_ids") or ([row["task_id"]] if row.get("task_id") else [])}
    return out


def route_tasks(tasks: Sequence[EvalTask], *, manifests: Sequence[Path], pool_manifests: Sequence[Path]) -> list[EvalTask]:
    """Each task with its authoritative split, group, lineage groups, panel, kind and constituents (fails closed).

    Sources: the split manifests (frozen manifest, forced-DEV addenda, user manifests; `user_manifest.
    load_split_index`) and the pool manifests. A task neither lists is refused; so is any disagreement between a
    declared value and its source, a task excluded by a manifest, a VAULT task, and a PROSPECTIVE task without a
    pool-manifest panel. DEV composites and rows with `learning_eligible: false` are marked `evaluation_only`. No
    bundle is opened."""
    from .user_manifest import load_split_index

    errs: list[str] = []
    index = None
    if manifests:
        try:
            index = load_split_index(manifests)
        except (ValueError, OSError) as exc:
            raise EvalSpecError(f"split manifests: {exc}") from None
    ineligible = learning_ineligible_ids(manifests)
    own_splits = index.own_group_splits() if index is not None else {}
    pool: dict[str, PoolRow] = {}
    for pm in pool_manifests:
        for tid, row in load_pool_manifest(pm).items():
            if tid in pool and pool[tid] != row:
                errs.append(f"{tid}: listed differently by two pool manifests")
            pool[tid] = row
    out: list[EvalTask] = []
    for t in tasks:
        info = index.get(t.task_id) if index is not None else None
        prow = pool.get(t.task_id)
        if index is not None and t.task_id in index.excluded:
            errs.append(f"{t.task_id}: excluded by a manifest ({index.excluded[t.task_id][:120]})")
            continue
        if info is None and prow is None:
            errs.append(f"{t.task_id}: no split manifest or pool manifest lists it (routing fails closed)")
            continue
        if info is not None and prow is not None and (info.split, info.group_id) != (prow.split, prow.group_id):
            errs.append(f"{t.task_id}: the split manifests ({info.split.value}, {info.group_id}) and the pool manifest "
                        f"({prow.split.value}, {prow.group_id}) disagree")
            continue
        split = info.split if info is not None else prow.split  # type: ignore[union-attr]
        group = info.group_id if info is not None else prow.group_id  # type: ignore[union-attr]
        # A composite's lineage: its own group, its constituents' groups as recorded, and the groups of its constituents'
        # own routing rows (so flags and the HOLDOUT cap reach a composite of flagged or exposed primitives).
        cons_ids = (prow.constituents if prow is not None and prow.constituents else tuple(t.constituents))
        cons_groups = [g for c in cons_ids for g in ((pool[c].group_id,) if c in pool else
                                                     (index.get(c).lineage_group_ids if index is not None and index.get(c) else ()))]
        lineage = tuple(dict.fromkeys([*(info.lineage_group_ids if info is not None else (group,)),
                                       *(prow.constituent_groups if prow is not None else ()), *cons_groups]))
        if split == SplitKind.VAULT:
            errs.append(f"{t.task_id}: VAULT (per the manifests) is never evaluated")
            continue
        if split != t.split:
            errs.append(f"{t.task_id}: declared {t.split.value} but routed {split.value}")
            continue
        if t.group_id and t.group_id != group:
            errs.append(f"{t.task_id}: declared group {t.group_id} but routed {group}")
            continue
        panel = t.panel
        if prow is not None and prow.panel is not None:
            if t.panel is not None and t.panel != prow.panel:
                errs.append(f"{t.task_id}: declared panel {t.panel} but the pool manifest says {prow.panel}")
                continue
            panel = prow.panel
        elif split == SplitKind.PROSPECTIVE:
            errs.append(f"{t.task_id}: a PROSPECTIVE task needs its panel from the pool manifest")
            continue
        kind, cons = t.kind, t.constituents
        if prow is not None and prow.kind is not None:
            if kind and kind != prow.kind:
                errs.append(f"{t.task_id}: declared kind {kind} but the pool manifest says {prow.kind}")
                continue
            kind = prow.kind
        if prow is not None and prow.constituents:
            if cons and tuple(cons) != prow.constituents:
                errs.append(f"{t.task_id}: declared constituents differ from the pool manifest")
                continue
            cons = prow.constituents
        kind = kind or ("single" if not cons else f"composite{len(cons)}")
        m = _KIND_RE.fullmatch(kind)
        if m is None or (m.group(2) and len(cons) != int(m.group(2))):
            errs.append(f"{t.task_id}: kind {kind} does not match its {len(cons)} constituents")
            continue
        # A DEV row the manifests mark pilot development (`cg_role: pilot_development`): development material, not
        # evaluation material (its purposes are restricted at planning and admission; streams still withhold it). Only
        # when every document listing the task agrees (`load_split_index` refuses any disagreement), its rows say
        # `learning_eligible: false`, it is a composite, and every lineage group is a DEV group of the manifests (none
        # held out, none unknown). Otherwise the role fails closed: evaluation material.
        pilot_development = (split == SplitKind.DEV and info is not None and info.cg_role == PILOT_DEVELOPMENT
                             and prow is None and index is not None and index.learning_eligible.get(t.task_id) is False
                             and t.task_id in ineligible and bool(cons) and kind.startswith("composite")
                             and all(own_splits.get(g) == SplitKind.DEV for g in lineage))
        # P2's stream rule (`heldout_pool.stream_withheld_reason`) plus any declared composite: evaluation material only.
        evaluation_only = split == SplitKind.DEV and not pilot_development and (
            t.task_id in ineligible or bool(cons)
            or (info is not None and (info.cg_role in (UNSEEN_COMBINATION, PILOT_DEVELOPMENT) or bool(info.ancestry_group_ids)
                                      or info.source == "composed")))
        out.append(EvalTask(task_id=t.task_id, bundle=t.bundle, split=split, group_id=group, panel=panel, kind=kind,
                            constituents=tuple(cons), purpose=t.purpose, lineage_group_ids=lineage,
                            sealed_digest=prow.content_digest if prow is not None else None, evaluation_only=evaluation_only,
                            pilot_development=pilot_development, cg_role=str(info.cg_role or "") if info is not None else ""))
    if errs:
        raise EvalSpecError("task routing refused:\n- " + "\n- ".join(errs))
    return out


# ── schedule (E4) ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ScheduleUnit:
    index: int
    task_id: str
    arm: str
    replicate: int
    block_index: int
    position_in_block: int
    propensity: float = 1.0  # complete crossover: every (task, arm, replicate) unit is run

    @property
    def key(self) -> str:
        return unit_key(self.task_id, self.arm, self.replicate)

    def to_row(self, *, eval_id: str, seed: int) -> dict[str, Any]:
        return {"schema": SCHEDULE_SCHEMA, "eval_id": eval_id, "index": self.index, "unit_key": self.key,
                "task_id": self.task_id, "arm": self.arm, "replicate": self.replicate, "block_index": self.block_index,
                "position_in_block": self.position_in_block, "propensity": self.propensity, "design": DESIGN, "seed": seed}


def unit_key(task_id: str, arm: str, replicate: int) -> str:
    return f"{task_id}|{arm}|r{replicate}"


def build_schedule(task_ids: Sequence[str], arms: Sequence[str], replicates: int, seed: int,
                   arm_replicates: Mapping[str, int] | None = None) -> list[ScheduleUnit]:
    """The evaluation order: a randomized complete-block design, reproducible from `seed` and the unit set.

    A block is one (task, replicate); blocks run in a seeded random order and the arms are shuffled within each
    block, so every arm meets the same tasks at nearly the same time (provider drift hits all arms alike). Every
    unit is run (complete crossover), so each unit's assignment probability is 1. `arm_replicates` gives an arm its own
    replicate count (an arm's own `replicates`): replicate block r holds the arms with at least r replicates. With
    every arm at `replicates` the schedule is the plain design (unchanged)."""
    tasks, names = sorted(set(task_ids)), sorted(set(arms))
    reps = {a: int((arm_replicates or {}).get(a) or replicates) for a in names}
    uniform = all(r == int(replicates) for r in reps.values())
    key: dict[str, Any] = {"design": DESIGN, "seed": int(seed), "tasks": tasks, "arms": names, "replicates": int(replicates)}
    if not uniform:
        key["arm_replicates"] = dict(sorted(reps.items()))
    rng = random.Random(int(_digest(key)[:16], 16))
    top = max(reps.values(), default=int(replicates))
    blocks = [(t, r) for t in tasks for r in range(1, top + 1)]
    rng.shuffle(blocks)
    out: list[ScheduleUnit] = []
    for b, (tid, rep) in enumerate(blocks):
        order = [a for a in names if reps[a] >= rep]
        rng.shuffle(order)
        for pos, arm in enumerate(order):
            out.append(ScheduleUnit(len(out), tid, arm, rep, b, pos))
    return out


# ── exposure (E3) ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ExposureRequest:
    eval_id: str
    purpose: str
    confirmatory: bool
    analysis_code_sha256: str | None
    task_id: str
    group_id: str
    lineage_group_ids: tuple[str, ...]
    split: SplitKind
    panel: str | None
    arm: str
    replicate: int
    unit_key: str
    run_id: str
    spec_digest: str
    evaluation_only: bool = False  # a DEV composite or `learning_eligible: false` row: logged like held-out tasks
    out_dir: str = ""  # the evaluation's output directory: an evaluation id runs in one directory
    kind: str = "single"  # `single` or `composite<k>` (the analysis excludes DEV composites exposed before the freeze)
    pilot_development: bool = False  # a `cg_role: pilot_development` DEV row: logged; purposes pilot/reference only

    @property
    def logged(self) -> bool:
        """Whether the run is an exposure: every non-DEV run, and every run of an evaluation-only or pilot-development
        DEV task."""
        return self.split != SplitKind.DEV or self.evaluation_only or self.pilot_development

    @property
    def protected(self) -> str | None:
        """Why the task opens only after the analysis freeze, or None (`task_protection`)."""
        return task_protection(self.split, self.panel, self.evaluation_only)

    def row(self) -> dict[str, Any]:
        now = time.time()
        return {"schema": EXPOSURE_SCHEMA, "at": _now_iso(now), "at_epoch": now, "eval_id": self.eval_id,
                "purpose": self.purpose, "confirmatory": self.confirmatory, "analysis_code_sha256": self.analysis_code_sha256,
                "task_id": self.task_id, "group_id": self.group_id, "lineage_group_ids": list(self.lineage_group_ids),
                "split": self.split.value, "panel": self.panel, "kind": self.kind, "evaluation_only": self.evaluation_only,
                "pilot_development": self.pilot_development, "arm": self.arm, "replicate": self.replicate, "unit_key": self.unit_key, "run_id": self.run_id,
                "spec_digest": self.spec_digest, "out_dir": self.out_dir, "host": socket.gethostname(), "pid": os.getpid()}


def read_frozen_hash(freeze_path: Path | None) -> str | None:
    """The analysis-code hash frozen by the analysis package (`evoh lid-eval freeze`: `protocol/freeze.json`), or None
    when there is no freeze record. A record without a hash is an error."""
    if freeze_path is None or not Path(freeze_path).is_file():
        return None
    try:
        frozen = json.loads(Path(freeze_path).read_text(encoding="utf-8")).get("analysis_code_sha256")
    except (OSError, ValueError, AttributeError) as exc:
        raise EvalSpecError(f"freeze record {freeze_path}: {exc}") from None
    if not (isinstance(frozen, str) and _SHA256_RE.fullmatch(frozen)):
        raise EvalSpecError(f"freeze record {freeze_path} holds no analysis_code_sha256")
    return frozen


def exposure_decision(req: ExposureRequest, prior: Sequence[Mapping[str, Any]], *, flagged_groups: frozenset[str],
                      frozen_sha256: str | None = None, max_holdout_evaluations: int = MAX_HOLDOUT_EVALUATIONS) -> str | None:
    """None when the run may start, else why it is refused (pure; `prior` are the exposure-log rows).

    VAULT never. Runs that are not exposures (`req.logged` false: ordinary DEV tasks) pass. Otherwise: an evaluation
    id names one spec and one output directory (a reused id with another spec digest or directory is refused); a
    flagged lineage group never; a protected task (HOLDOUT, the confirmatory panel, an evaluation-only DEV task) only
    for a confirmatory spec whose analysis-code hash equals the frozen one (`frozen_sha256`; none frozen: refused); a
    PROSPECTIVE task needs a panel; a HOLDOUT lineage group serves at most `max_holdout_evaluations` distinct
    evaluation ids (this evaluation counts once however many of its units use the group)."""
    if req.split == SplitKind.VAULT:
        return "VAULT tasks are never evaluated"
    if not req.logged:
        return None
    same_id = [r for r in prior if str(r.get("eval_id")) == req.eval_id]
    if {str(r.get("spec_digest")) for r in same_id} - {req.spec_digest}:
        return f"evaluation id {req.eval_id} already names another spec in the exposure log (an id is bound to one spec)"
    if {str(r.get("out_dir")) for r in same_id if r.get("out_dir")} - {req.out_dir}:
        return (f"evaluation id {req.eval_id} already ran in another output directory (an id is bound to one directory; "
                "resume it there)")
    flagged = sorted(set(req.lineage_group_ids) & set(flagged_groups))
    if flagged:
        return f"group(s) {flagged} are flagged in the held-out exposure record (exposed outside an evaluation)"
    if req.protected is not None:
        if frozen_sha256 is None:
            return f"{req.protected} opens only after the analysis freeze (no freeze record)"
        if not (req.confirmatory and req.analysis_code_sha256 == frozen_sha256):
            return f"{req.protected} opens only for a confirmatory spec whose analysis_code_sha256 equals the frozen hash"
    if req.pilot_development and (req.confirmatory or req.purpose not in PILOT_DEVELOPMENT_PURPOSES):
        return (f"a pilot-development task runs only under purpose {' or '.join(PILOT_DEVELOPMENT_PURPOSES)} "
                "(never in a confirmatory evaluation)")
    if req.split == SplitKind.PROSPECTIVE and not req.panel:
        return "a PROSPECTIVE task needs a panel"
    if req.panel == PROBE_ONLY_PANEL and not req.arm.startswith(PROBE_ARM_PREFIX):
        return "a probe-only-panel task is measured by probe mode only (no executor arm runs it)"
    if req.split == SplitKind.HOLDOUT:
        for gid in req.lineage_group_ids:
            ids = {str(r.get("eval_id")) for r in prior
                   if gid in (r.get("lineage_group_ids") or [r.get("group_id")]) and r.get("eval_id")}
            if req.eval_id not in ids and len(ids) >= max_holdout_evaluations:
                return (f"HOLDOUT group {gid} already served {len(ids)} evaluations (at most {max_holdout_evaluations}; "
                        "ExposureLedger semantics)")
    return None


class ExposureLog:
    """The append-only exposure log: check-and-append under one lock, fsynced before the run starts (E3). The frozen
    analysis-code hash is read from `freeze_path` inside the lock, at every admission."""

    def __init__(self, path: Path, *, flagged_groups: frozenset[str] = frozenset(), freeze_path: Path | None = None,
                 max_holdout_evaluations: int = MAX_HOLDOUT_EVALUATIONS) -> None:
        self.path = Path(path)
        self.flagged_groups = frozenset(flagged_groups)
        self.freeze_path = Path(freeze_path) if freeze_path is not None else None
        self.max_holdout_evaluations = int(max_holdout_evaluations)

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    def rows(self) -> list[dict[str, Any]]:
        return read_jsonl(self.path)

    def decide(self, req: ExposureRequest, prior: Sequence[Mapping[str, Any]] | None = None) -> str | None:
        return exposure_decision(req, self.rows() if prior is None else prior, flagged_groups=self.flagged_groups,
                                 frozen_sha256=read_frozen_hash(self.freeze_path),
                                 max_holdout_evaluations=self.max_holdout_evaluations)

    def admit(self, req: ExposureRequest) -> str | None:
        """Refusal reason, or None after the exposure row is durably appended (ordinary DEV runs are not logged)."""
        if req.split != SplitKind.VAULT and not req.logged:
            return None
        with _flock(self.lock_path):
            why = self.decide(req)
            if why is None:
                append_jsonl_durable(self.path, req.row())
            return why


def load_flagged_groups(paths: Sequence[Path]) -> frozenset[str]:
    """Union of the groups flagged in `evoh.heldout_exposure/v1` records (a missing file is an error)."""
    from .assignment import load_heldout_exposure_flags

    out: set[str] = set()
    for p in paths:
        try:
            out |= load_heldout_exposure_flags(Path(p))
        except (OSError, ValueError) as exc:
            raise EvalSpecError(f"held-out exposure record {p}: {exc}") from None
    return frozenset(out)


# ── executor configuration (the stream's, see `evo_runner.EvoTaskRunner._launcher` and `_main_body`) ──


@dataclass(frozen=True)
class BankView:
    """A frozen experience bank for the sidecar (copied per run; the sidecar reads it with `exec_readonly`)."""

    path: Path
    scope: str
    snapshot_id: str


def executor_forced_settings(*, visibility_arm: str, programs: bool, c12: bool, roles: Mapping[str, ModelRef],
                             seed_programs: bool = False, bank: BankView | None = None,
                             program_locality: str = "bounded", hooks_off: bool = False) -> dict[str, Any]:
    """The sidecar's forced settings of one executor run, as the stream's main arm builds them (`settings_fn` in
    `evo_runner.EvoTaskRunner._main_body`; equivalence is tested): the visibility arm's profile (`+programs` when
    programs are on), C12, the seed-program fallback, executor-side sub-call models from the role map, and the
    frozen bank read-only when the arm shows lessons. `program_locality` is set only for the ablation
    (`unbounded`); the stream runs the bounded default. `hooks_off` (a tree that delivers the hooks policy run with
    hooks disabled, the `h0p-nohooks` arm) sets `c11_hooks: false`; hooks on is the sidecar's default and sets
    nothing. A frozen evaluation never randomizes lesson inclusion (`[mechanisms] lesson_randomization` is a
    learning-stream design): every retrieved lesson is shown."""
    if program_locality not in PROGRAM_LOCALITIES:
        raise ValueError(f"program_locality must be one of {PROGRAM_LOCALITIES}")
    s = arm_to_executor_settings(visibility_arm, programs=programs)
    out: dict[str, Any] = dict(s["forced"])
    out["c12"] = bool(c12)
    if programs and seed_programs:
        out["seed_programs"] = True
    for key, role in PROGRAM_ROLE_KEYS:
        if role in roles:
            out[key] = roles[role].canonical
    if s["requires_exec_store"] and bank is not None:
        out.update(execStore=str(Path(bank.path).resolve()), execScope=bank.scope, execSnapshot=bank.snapshot_id,
                   exec_readonly=True)
    if program_locality != "bounded":
        out["program_locality"] = program_locality
    if hooks_off:
        out["c11_hooks"] = False
    return out


def executor_plugin_options(run_dir: Path, workspace_root: Path) -> dict[str, Any]:
    """The plugin options of a features-on executor run (`base_options` in `EvoTaskRunner._launcher`)."""
    from .evo_runner import EVOH_CMD

    return {"features": True, "evohCommand": str(EVOH_CMD), "dataRoot": str(Path(run_dir).resolve() / "evoh"),
            "secretPath": str(Path(workspace_root).resolve() / "secret"), "persist": True}


@dataclass(frozen=True)
class ExecutorConfig:
    """The executor of every unit: the stream's main-arm base-run configuration (`_run_owned_stream`)."""

    model: ModelRef  # the executor role with the stream's variant (mock/replay providers keep theirs)
    roles: Mapping[str, ModelRef]
    step_cap: int = 128
    rollout_timeout_s: int = 1500
    plugin_mode: str = "record"
    seed_copilot: bool = True
    custom_providers: Mapping[str, Any] | None = None
    thinking: bool = True
    allow_subagents: bool = True
    presentation: str = "hard"

    def to_dict(self) -> dict[str, Any]:
        return {"model": self.model.canonical, "roles": {k: v.canonical for k, v in sorted(self.roles.items())},
                "step_cap": self.step_cap, "rollout_timeout_s": self.rollout_timeout_s, "plugin_mode": self.plugin_mode,
                "thinking": self.thinking, "allow_subagents": self.allow_subagents, "presentation": self.presentation}


def stream_executor_config(cfg: ResolvedConfig, *, mock: bool = False, custom_providers: Mapping[str, Any] | None = None,
                           overrides: Mapping[str, Any] | None = None) -> ExecutorConfig:
    """The stream's executor configuration from `[stream]` (variant, step cap, rollout timeout; `overrides` from the
    spec's `executor` block win) and the role map; `mock` maps every role to the local mock model (`--mock`)."""
    st = cfg.section("stream")
    ov = dict(overrides or {})
    roles = dict(cfg.roles)
    if mock:
        from .mock_provider import MODEL_ID, PROVIDER_ID

        roles = {k: ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID) for k in roles}
    variant = str(ov.get("variant", st.get("executor_variant")) or "") or None
    base = roles["executor"]
    model = base
    if not mock and variant and base.provider_id not in ("evoh-mock", "evoh-replay"):
        model = ModelRef(provider_id=base.provider_id, model_id=base.model_id, variant=variant)
    return ExecutorConfig(model=model, roles=roles, step_cap=int(ov.get("step_cap", st.get("step_cap", 128))),
                          rollout_timeout_s=int(ov.get("rollout_timeout_s", st.get("rollout_timeout_s", 1500))),
                          seed_copilot=not mock, custom_providers=custom_providers)


def seed_program_tree() -> dict[str, str]:
    """H0p: H0 plus the seed C11 programs as tree components (`core.programs.seed_program_tree`, package P3)."""
    try:
        from .programs import seed_program_tree as _seed
    except ImportError as exc:
        raise EvalSpecError("tree 'h0p' needs core.programs.seed_program_tree (C11 readiness, package P3), which this "
                            "checkout does not provide") from exc
    tree = _seed()
    if not isinstance(tree, Mapping) or not any(str(k).startswith("programs/") for k in tree):
        raise EvalSpecError("core.programs.seed_program_tree() returned no programs/ components")
    return {str(k): str(v) for k, v in tree.items()}


def program_locality_supported() -> bool:
    """Whether the executor sidecar interprets the forced setting `program_locality` (package P3: `core.programs.
    LOCALITY_MODES` and the sidecar reading the setting). Without it the locality ablation would silently run bounded
    programs, so `unbounded` arms are refused."""
    try:
        from .programs import LOCALITY_MODES
    except ImportError:
        return False
    try:
        sidecar = Path(__file__).with_name("sidecar.py").read_text(encoding="utf-8")
    except OSError:
        return False
    return "unbounded" in LOCALITY_MODES and "program_locality" in sidecar


# The C11 hooks policy a tree delivers (package Q2a: harness-driven program hooks, part of H0p).
HOOKS_POLICY_PATH = "policies/c11_hooks.json"
HOOKS_SETTING = "c11_hooks"


def hooks_supported() -> bool:
    """Whether the executor sidecar honours the forced setting `c11_hooks: false` (package Q2a), checked by behaviour
    (fail closed): a throwaway controlled-run sidecar on a private directory that delivers the seed programs and hooks
    policy, with the forced settings a launcher passes (`c11_hooks_sha256`, the validated policy's digest), reports its
    hooks `disabled` with the setting and loads the policy without it, and the run's sub-call envelope
    (`sidecar.plan_subcall_envelope`) leaves the hooks' demand out with the setting. Without this, `hooks: false`
    would silently leave hooks on, so such an arm is refused."""
    import tempfile

    try:
        from .c11_hooks import DELIVERED_C11_HOOKS_REL, policy_sha256
        from .sidecar import SidecarApp, plan_subcall_envelope

        tree = seed_program_tree()
        if HOOKS_POLICY_PATH not in tree or Path(".evoh", HOOKS_POLICY_PATH) != Path(DELIVERED_C11_HOOKS_REL):
            return False
        base: dict[str, Any] = {"profile": "stock+programs",
                                "c11_hooks_sha256": policy_sha256(json.loads(tree[HOOKS_POLICY_PATH]))}

        def provenance(forced: Mapping[str, Any]) -> str:
            with tempfile.TemporaryDirectory(prefix="evoh-hooks-check-") as d:
                ws = Path(d) / "ws"
                for rel, text in tree.items():
                    f = ws / ".evoh" / rel
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(text, encoding="utf-8")
                app = SidecarApp(directory=ws, data_root=Path(d) / "data", secret_path=Path(d) / "secret",
                                 forced=dict(forced))
                try:
                    return str((app.hooks_provenance or {}).get("source"))
                finally:
                    app.close()

        if provenance({**base, HOOKS_SETTING: False}) != "disabled" or provenance(base) != "delivered":
            return False
        off = plan_subcall_envelope({**base, HOOKS_SETTING: False}, hook_sub_calls=7)["requests"]
        on = plan_subcall_envelope(base, hook_sub_calls=7)["requests"]
        return off == plan_subcall_envelope(base)["requests"] and on > off
    except Exception:  # noqa: BLE001 - any failure of the check: unsupported (fail closed)
        return False


# ── frozen state versions (E1, E2) ───────────────────────────────────────────────────────────


@dataclass
class StateView:
    """A private copy of one published state version and what the evaluation reads from it."""

    source: Path  # the published version (never opened for writing)
    view: Path  # the private copy everything is read from
    digest_before: str
    commit: Mapping[str, Any]
    identity: Mapping[str, Any]

    @property
    def bank_dir(self) -> Path:
        return self.view / "experience_bank"

    @property
    def exec_scope(self) -> str:
        from .block_stream import EXEC_SCOPE

        return str(self.identity.get("exec_scope") or EXEC_SCOPE)

    @property
    def start_tree(self) -> str:
        """The stream's start tree (`[stream] start_tree`, H0 for streams before it existed)."""
        st = ((self.identity.get("settings") or {}).get("stream") or {}) if isinstance(self.identity, Mapping) else {}
        return str(self.identity.get("start_tree") or st.get("start_tree") or "h0")

    @property
    def infra_epoch(self) -> str | None:
        return str(self.identity.get("infra_epoch") or self.commit.get("infra_epoch") or "") or None


class _StateViews:
    """Private read-only copies of published state versions under `root` (one per version, rebuilt per invocation)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.views: dict[str, StateView] = {}

    def get(self, version: Path) -> StateView:
        from .block_stream import StreamDefinitionError, inspect_published_state

        src = Path(version).resolve()
        key = str(src)
        if key in self.views:
            return self.views[key]
        try:
            info = inspect_published_state(src)
        except StreamDefinitionError as exc:
            raise EvalSpecError(f"state version {src}: {exc}") from None
        if src.parent.name != "state" or not (src.parent / "CURRENT").is_file():
            raise EvalSpecError(f"state version {src}: not a published version under <stream>/state/")
        digest = state_tree_digest(src)
        view = self.root / f"{_slug(src.parent.parent.name)}-{src.name}-{digest.split(':')[-1][:12]}"
        if view.exists():
            _rmtree(view)
        view.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, view, symlinks=True)
        if state_tree_digest(view) != digest:
            raise StateVersionModified(f"state version {src} changed while it was copied")
        stream_json = Path(info["source_stream_dir"]) / "stream.json" if info.get("source_stream_dir") else None
        ident: Mapping[str, Any] = {}
        if stream_json is not None and stream_json.is_file():
            ident = dict(json.loads(stream_json.read_text(encoding="utf-8")).get("identity") or {})
        commit = json.loads((view / "commit.json").read_text(encoding="utf-8"))
        sv = StateView(source=src, view=view, digest_before=digest, commit=commit, identity=ident)
        self.views[key] = sv
        return sv


def _rmtree(path: Path) -> None:
    """Remove a private copy, also when it carries read-only directories copied from a version (never follows links)."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return
    for dirpath, dirnames, _ in os.walk(path, followlinks=False):
        for d in (dirpath, *(os.path.join(dirpath, n) for n in dirnames)):
            if not os.path.islink(d):
                try:
                    os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) | stat.S_IRWXU)
                except OSError:
                    pass
    shutil.rmtree(path)


# ── arms ─────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ResolvedArm:
    arm: EvalArm
    tree: Mapping[str, str]
    tree_id: str
    tree_source: str
    fingerprint: str
    programs: bool  # the executor gets the programs profile (`arm.programs` and the tree delivers programs)
    c10: bool
    c12: bool
    state: StateView | None = None
    bank: BankView | None = None  # the view's bank (copied per run)
    parent_selection_version: str = "eval:none"
    entry_status: str | None = None
    hooks: bool = False  # harness-driven program hooks run (programs on, the policy delivered, hooks requested)
    hooks_delivered: bool = False  # the tree delivers `HOOKS_POLICY_PATH`
    hooks_requested: bool = True  # the arm's `hooks`, else `[mechanisms] c11_hooks`

    @property
    def hooks_off(self) -> bool:
        """The executor gets `c11_hooks: false`: programs on and hooks not requested (the stream's rule)."""
        return self.programs and not self.hooks_requested and not self.arm.stock

    @property
    def features(self) -> bool:
        return not self.arm.stock

    @property
    def surface(self) -> HT.SurfaceSpec:
        return HT.OPENCODE_V2_SURFACE if self.arm.stock else HT.EVOH_B_SURFACE

    def to_dict(self) -> dict[str, Any]:
        st = self.state
        return {
            "mode": self.arm.mode, "tree": self.arm.tree.to_dict(), "tree_id": self.tree_id, "tree_source": self.tree_source,
            "tree_fingerprint": self.fingerprint, "stock": self.arm.stock, "programs": self.programs,
            "program_locality": self.arm.program_locality, "visibility_arm": self.arm.visibility_arm, "bank": self.bank is not None,
            "bank_snapshot_id": self.bank.snapshot_id if self.bank is not None else None, "strip_programs": self.arm.strip_programs,
            "c10": self.c10, "c12": self.c12, "hooks": self.hooks, "hooks_delivered": self.hooks_delivered,
            "hooks_requested": self.hooks_requested,
            "replicates": self.arm.replicates, "state_version": str(st.source) if st is not None else None,
            "state_infra_epoch": st.infra_epoch if st is not None else None, "parent_selection_version": self.parent_selection_version,
            "archive_entry_status": self.entry_status,
        }


def _load_tree_file(path: Path) -> dict[str, str]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalSpecError(f"tree file {path}: {exc}") from None
    tree = doc.get("tree") if isinstance(doc, Mapping) and isinstance(doc.get("tree"), Mapping) else doc
    if not isinstance(tree, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in tree.items()):
        raise EvalSpecError(f"tree file {path}: not a harness tree ({{path: content}} or {{\"tree\": {{...}}}})")
    return dict(tree)


def resolve_arm(arm: EvalArm, *, views: _StateViews, mechanisms: Mapping[str, bool]) -> ResolvedArm:
    """The arm's frozen tree (read from private copies), its executor switches and its bank view."""
    on = {**DEFAULT_MECHANISMS, **dict(mechanisms)}
    state: StateView | None = None
    psv, entry_status = "eval:none", None
    src = arm.tree
    if src.kind == "h0":
        tree: dict[str, str] = {}
        tree_id, tree_source = "h0", "h0"
    elif src.kind == "h0p":
        tree = seed_program_tree()
        tree_id, tree_source = "h0p", "core.programs.seed_program_tree"
    elif src.kind == "file":
        tree = _load_tree_file(src.file)  # type: ignore[arg-type]
        tree_id, tree_source = "file:" + HT.tree_fingerprint(tree)[:12], f"file:{src.file}"
    else:
        from .archive import HarnessArchive

        state = views.get(src.state)  # type: ignore[arg-type]
        archive = HarnessArchive(state.view / "archive")
        psv = archive.parent_selection_version
        if src.select == SELECT_CHAMPION:
            pdec = archive.select_parent(start_mode=SELECT_CHAMPION, seed=0)
            if pdec.action.startswith("gen:"):
                tree, tree_id = dict(pdec.tree), pdec.action
                entry_status = archive.entries[pdec.action].status
                tree_source = f"state:{state.source.name}:research-champion"
            else:  # no active entry: the stream's own start tree
                start = src.fallback or state.start_tree
                if start not in TREE_KEYWORDS:
                    raise EvalSpecError(f"arm {arm.name}: the stream's start tree {start!r} is not h0 or h0p")
                tree = seed_program_tree() if start == "h0p" else {}
                tree_id, tree_source = start, f"state:{state.source.name}:no-active-entry:{start}"
        else:
            entry = archive.entries.get(src.select)
            if entry is None:
                raise EvalSpecError(f"arm {arm.name}: tree {src.select} is not in {state.source}'s archive")
            tree, tree_id, entry_status = dict(entry.tree), src.select, entry.status
            tree_source = f"state:{state.source.name}:{src.select}"
    if arm.strip_programs:
        # A tree without programs cannot keep a hooks policy (its hooks name the stripped programs).
        tree = {k: v for k, v in tree.items() if not k.startswith("programs/") and k != HOOKS_POLICY_PATH}
        tree_source += "+strip_programs"
    delivered = any(k.startswith("programs/") for k in tree)
    if arm.programs is True and not delivered:
        raise EvalSpecError(f"arm {arm.name}: programs: true but its tree ({tree_id}) delivers no programs")
    programs = (on.get("c11_programs", True) if arm.programs is None else bool(arm.programs)) and delivered and not arm.stock
    if arm.program_locality != "bounded":
        if not programs:
            raise EvalSpecError(f"arm {arm.name}: program_locality {arm.program_locality!r} needs programs on")
        if not program_locality_supported():
            raise EvalSpecError(f"arm {arm.name}: the executor sidecar does not interpret program_locality (package P3); "
                                "the locality ablation would silently run bounded programs")
    if arm.stock and tree:
        raise EvalSpecError(f"arm {arm.name}: a stock arm runs H0")
    hooks_delivered = HOOKS_POLICY_PATH in tree and not arm.stock
    # Requested as the stream requests them (`[mechanisms] c11_hooks`, default on) unless the arm says otherwise. The
    # sidecar runs hooks only with programs on and a delivered policy; with programs on and hooks not requested the
    # executor gets `c11_hooks: false`, as the stream's main arm does (`evo_runner`, `--off c11_hooks`).
    hooks_requested = bool(on.get("c11_hooks", True)) if arm.hooks is None else bool(arm.hooks)
    if arm.hooks is True and not (hooks_delivered and programs):
        raise EvalSpecError(f"arm {arm.name}: hooks: true needs programs on and a tree that delivers {HOOKS_POLICY_PATH} "
                            f"(tree {tree_id}: policy {'present' if hooks_delivered else 'absent'}, programs {programs})")
    hooks = programs and hooks_delivered and hooks_requested
    if programs and not hooks_requested and not hooks_supported():
        raise EvalSpecError(f"arm {arm.name}: the executor sidecar does not interpret {HOOKS_SETTING} (package Q2a); "
                            "an arm without hooks would silently run them")
    bank = None
    if arm.bank:
        assert state is not None
        if not state.bank_dir.is_dir():
            raise EvalSpecError(f"arm {arm.name}: {state.source} has no experience_bank")
        bank = BankView(path=state.bank_dir, scope=state.exec_scope, snapshot_id=str(state.commit.get("bank_snapshot_id") or ""))
    surface = HT.OPENCODE_V2_SURFACE if arm.stock else HT.EVOH_B_SURFACE
    check = dict(tree)
    HT.autotrigger(surface, check)
    try:
        HT.validate_tree(surface, check, allow_subagents=True)
    except ValueError as exc:
        raise EvalSpecError(f"arm {arm.name}: tree {tree_id} is not a valid harness: {str(exc)[:600]}") from None
    return ResolvedArm(
        arm=arm, tree=tree, tree_id=tree_id, tree_source=tree_source, fingerprint=HT.tree_fingerprint(dict(tree)),
        programs=programs, c10=False if arm.stock else bool(on.get("c10_required_checks", True) if arm.c10 is None else arm.c10),
        c12=False if arm.stock else bool(on.get("c12_call_budget", True) if arm.c12 is None else arm.c12),
        state=state, bank=bank, parent_selection_version=psv, entry_status=entry_status, hooks=hooks,
        hooks_delivered=hooks_delivered, hooks_requested=hooks_requested,
    )


# ── plan ─────────────────────────────────────────────────────────────────────────────────────


@dataclass
class EvalPlan:
    spec: EvalSpec
    out_dir: Path
    tasks: dict[str, EvalTask]
    arms: dict[str, ResolvedArm]
    schedule: list[ScheduleUnit]
    exposure: ExposureLog
    flagged_sources: tuple[str, ...]
    executor: ExecutorConfig
    views: _StateViews
    mechanisms: Mapping[str, bool]
    analysis_check: Mapping[str, Any] | None = None  # a confirmatory spec's hash against `protocol/freeze.json`

    @property
    def state_versions(self) -> dict[str, StateView]:
        return dict(self.views.views)

    def exposure_request(self, unit: ScheduleUnit, run_id: str = "") -> ExposureRequest:
        t, s = self.tasks[unit.task_id], self.spec
        return ExposureRequest(eval_id=s.eval_id, purpose=s.purpose, confirmatory=s.confirmatory,
                               analysis_code_sha256=s.analysis_code_sha256, task_id=t.task_id, group_id=t.group_id,
                               lineage_group_ids=t.lineage_group_ids or (t.group_id,), split=t.split, panel=t.panel,
                               arm=unit.arm, replicate=unit.replicate, unit_key=unit.key, run_id=run_id, spec_digest=s.digest,
                               evaluation_only=t.evaluation_only, out_dir=str(self.out_dir), kind=t.kind,
                               pilot_development=t.pilot_development)

    def preview_refusals(self) -> dict[str, str]:
        """`unit_key -> reason` for the units the exposure rules would refuse now (nothing is written)."""
        rows = self.exposure.rows()
        out: dict[str, str] = {}
        for u in self.schedule:
            why = self.exposure.decide(self.exposure_request(u), rows)
            if why is not None:
                out[u.key] = why
        return out

    def describe(self) -> dict[str, Any]:
        from collections import Counter

        s = self.spec
        refusals = self.preview_refusals()
        return {
            "eval_id": s.eval_id, "purpose": s.purpose, "confirmatory": s.confirmatory, "spec_digest": s.digest,
            "out_dir": str(self.out_dir), "units": len(self.schedule), "replicates": s.replicates, "seed": s.seed,
            "tasks": {"total": len(self.tasks), "by_split": dict(Counter(t.split.value for t in self.tasks.values())),
                      "by_panel": dict(Counter(str(t.panel) for t in self.tasks.values())),
                      "by_kind": dict(Counter(t.kind for t in self.tasks.values())),
                      "evaluation_only": sum(1 for t in self.tasks.values() if t.evaluation_only),
                      "pilot_development": sum(1 for t in self.tasks.values() if t.pilot_development)},
            "arms": {n: a.to_dict() for n, a in self.arms.items()},
            "executor": self.executor.to_dict(), "exposure_log": str(self.exposure.path),
            "flagged_group_sources": list(self.flagged_sources),
            "state_versions": {k: v.digest_before for k, v in self.state_versions.items()},
            "analysis_code_check": self.analysis_check,
            "exposure_refusals_preview": {"units": len(refusals), "by_reason": dict(Counter(refusals.values()))},
        }


def task_protection(split: SplitKind, panel: str | None, evaluation_only: bool) -> str | None:
    """Why a task opens only after the analysis freeze (HOLDOUT, the confirmatory panel, an evaluation-only DEV task),
    or None. Such a task runs only in a confirmatory evaluation whose analysis-code hash equals the frozen one."""
    if split == SplitKind.HOLDOUT:
        return "a HOLDOUT task"
    if panel == PROBE_ONLY_PANEL:
        return "a probe-only-panel task"
    if split == SplitKind.PROSPECTIVE and panel != PILOT_PANEL:  # fail closed: only the pilot panel opens before
        return "a confirmatory-panel task" if panel == CONFIRMATORY_PANEL else "a PROSPECTIVE task outside the pilot panel"
    if split == SplitKind.DEV and evaluation_only:
        return "an evaluation-only DEV task"
    return None


def pilot_development_check(purpose: str, confirmatory: bool, tasks: Sequence[EvalTask]) -> None:
    """Pilot-development DEV tasks (`cg_role: pilot_development`) run only under purpose `pilot` or `reference`, never in
    a confirmatory evaluation; raises `EvalSpecError` otherwise (also checked at every admission)."""
    dev = sorted(t.task_id for t in tasks if t.pilot_development)
    if dev and (confirmatory or purpose not in PILOT_DEVELOPMENT_PURPOSES):
        raise EvalSpecError(f"{len(dev)} pilot-development task(s) run only under purpose "
                            f"{' or '.join(PILOT_DEVELOPMENT_PURPOSES)}, never in a confirmatory evaluation "
                            f"(purpose {purpose!r}): {dev[:10]}")


def analysis_code_check(spec: EvalSpec, tasks: Sequence[EvalTask], freeze_path: Path) -> dict[str, Any] | None:
    """Fail closed before the analysis freeze (`evoh lid-eval freeze` writes `protocol/freeze.json`;
    `lid_eval_analysis.analysis_code_sha256()` defines the hash).

    A confirmatory spec needs the freeze record and its `analysis_code_sha256` must equal the frozen hash; a spec that
    touches a protected task (`task_protection`) must be confirmatory. Returns the verified check (None for other
    purposes); raises `EvalSpecError` otherwise."""
    protected = [f"{t.task_id} ({why})" for t in tasks if (why := task_protection(t.split, t.panel, t.evaluation_only))]
    if protected and not spec.confirmatory:
        raise EvalSpecError(f"{len(protected)} task(s) open only for a confirmatory evaluation after the analysis freeze "
                            f"(purpose {spec.purpose!r}): {protected[:10]}")
    if not spec.confirmatory:
        return None
    frozen = read_frozen_hash(freeze_path)
    if frozen is None:
        raise EvalSpecError(f"a confirmatory evaluation needs the analysis freeze record {freeze_path} (none exists)")
    if frozen != spec.analysis_code_sha256:
        raise EvalSpecError(f"analysis_code_sha256 {str(spec.analysis_code_sha256)[:12]} differs from the frozen "
                            f"{frozen[:12]} in {freeze_path}; refusing a confirmatory evaluation")
    return {"status": "verified", "freeze_path": str(freeze_path), "frozen_sha256": frozen}


def git_work_tree(path: Path) -> Path | None:
    """The git work tree holding `path` (from its nearest existing ancestor: `git rev-parse --show-toplevel`, else a
    `.git` entry in an ancestor when git cannot answer), or None."""
    p = Path(path).expanduser().resolve()
    while not p.exists() and p != p.parent:
        p = p.parent
    if p.is_file():
        p = p.parent
    try:
        r = subprocess.run(["git", "-C", str(p), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return next((q for q in (p, *p.parents) if (q / ".git").exists()), None)


def _git_in(tree: Path, *args: str, literal: bool = False, stdin: str | None = None,
            ) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(["git", *(["--literal-pathspecs"] if literal else []), "-C", str(tree), *args],
                              input=stdin, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None


def _not_ignored_by_committed_rule(tree: Path, rel: str) -> str | None:
    """Why `rel` (relative to the work tree `tree`) is not ignored by a rule of a `.gitignore` committed in HEAD, or
    None when it is."""
    r = _git_in(tree, "check-ignore", "--no-index", "-v", "-z", "--stdin", stdin=rel + "\0")
    fields = r.stdout.split("\0") if r is not None and r.returncode == 0 else []
    if len(fields) < 4 or fields[2].startswith("!"):
        return f"{rel} is not git-ignored"
    source, pattern = fields[0], fields[2]
    if Path(source).is_absolute() or Path(source).name != ".gitignore":
        return f"{rel} is ignored only by {source}, not by a committed .gitignore rule"
    head = _git_in(tree, "show", f"HEAD:{source}")
    if head is None or head.returncode != 0 or pattern not in {ln.strip() for ln in head.stdout.splitlines()}:
        return f"{rel} is ignored by the uncommitted rule {pattern!r} of {source}; commit it first"
    return None


def persistent_private_dir_ok(path: Path) -> tuple[bool, str]:
    """Whether `path` (a directory, perhaps not yet made) lies in a persistent private directory of a git work tree:
    the outermost git-ignored directory on its way down from the work tree root, which must exist, be owner-only
    (0700, owned by this user) and hold no tracked file; that directory, `path` and a would-be file in `path` must be
    ignored by a rule of a `.gitignore` committed in HEAD (`.git/info/exclude` or a global excludes file is not
    enough); no directory between the work tree root and `path` may be a symlink. Returns (ok, reason)."""
    p = Path(os.path.abspath(Path(path).expanduser()))
    tree = git_work_tree(p)
    if tree is None:
        return False, "not inside a git work tree"
    top = next((q for q in (p, *p.parents) if q.exists() and q.resolve() == tree), None)
    if top is None or (top.is_symlink() and _within(top.parent, tree)):
        return False, f"a symlink leads into the work tree {tree}"
    rel = p.relative_to(top)
    if not rel.parts:
        return False, f"{p} is the work tree root"
    chain = [top.joinpath(*rel.parts[:i]) for i in range(1, len(rel.parts) + 1)]
    link = next((q for q in chain if q.is_symlink()), None)
    if link is not None:
        return False, f"{link} is a symlink"
    anchor = None
    for q in chain:
        r = _git_in(tree, "check-ignore", "--no-index", "-q", "--", q.relative_to(top).as_posix())
        if r is None or r.returncode not in (0, 1):
            return False, "git check-ignore failed"
        if r.returncode == 0:
            anchor = q
            break
    if anchor is None:
        return False, f"{rel.as_posix()} is not git-ignored"
    anchor_rel = anchor.relative_to(top).as_posix()
    tracked = _git_in(tree, "ls-files", "--", anchor_rel, literal=True)
    if tracked is None or tracked.returncode != 0:
        return False, "git ls-files failed"
    if tracked.stdout.strip():
        return False, f"{anchor_rel} holds tracked files"
    for q in dict.fromkeys((anchor_rel, rel.as_posix(), f"{rel.as_posix()}/.evoh-custody-probe")):
        why = _not_ignored_by_committed_rule(tree, q)
        if why is not None:
            return False, why
    try:
        st = os.lstat(anchor)
    except OSError:
        return False, f"{anchor} does not exist (make it with mkdir -m 700)"
    if not stat.S_ISDIR(st.st_mode):
        return False, f"{anchor} is not a directory"
    if stat.S_IMODE(st.st_mode) != 0o700:
        return False, f"{anchor} has mode {stat.S_IMODE(st.st_mode):o}, not 700 (owner-only)"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False, f"{anchor} is not owned by this user"
    if p.exists() and not p.is_dir():
        return False, f"{p} is not a directory"
    return True, f"in the persistent private directory {anchor}"


def _within(path: Path, root: Path) -> bool:
    p, r = Path(path).resolve(), Path(root).resolve()
    return p == r or r in p.parents


def check_custody(out: Path, tasks: Sequence[EvalTask], *, task_roots: Sequence[Path], require_private: bool = False) -> None:
    """Where outputs and bundles may live. An output directory is never under a stream task root; with any non-DEV or
    evaluation-only task (or `require_private`: probe mode keeps hidden-test logs) it must be private: outside the
    repository and every git work tree, with executor workspaces inside it (no enclosing `.opencode/` that would
    relocate them); or in a persistent private directory of a git work tree (`persistent_private_dir_ok`), whose
    executor workspaces may be relocated only to a place that is itself outside the repository, every git work tree
    and every stream task root. PROSPECTIVE bundles never lie in a git work tree (extracted HOLDOUT bundles may stay
    where the operator keeps them)."""
    from .launcher import ensure_outside_repo_workspace_root

    for root in task_roots:
        if _within(out, root):
            raise EvalSpecError(f"output directory {out} lies under the stream task root {root}; refusing")
    sensitive = sorted(t.task_id for t in tasks if t.logged)
    if sensitive or require_private:
        why = (f"the spec has held-out, evaluation-only or pilot-development tasks ({len(sensitive)})" if sensitive else
               "probe mode keeps hidden-test logs and sub-call answers") + ": outputs must live in a private directory"
        in_repo, tree = _within(out, REPO_ROOT), git_work_tree(out)
        persistent = False
        if in_repo or tree is not None:
            persistent, reason = persistent_private_dir_ok(out)
            if not persistent and in_repo:
                raise EvalSpecError(f"output directory {out} lies in the repository; {why} (not a persistent private "
                                    f"directory: {reason})")
            if not persistent:
                raise EvalSpecError(f"output directory {out} lies in the git work tree {tree}; {why} (not a persistent "
                                    f"private directory: {reason})")
        try:
            ws = ensure_outside_repo_workspace_root(out / "ws")
            relocated = ws != (out / "ws").resolve()
        except ValueError:
            ws, relocated = None, True
        if relocated and not (persistent and ws is not None and not _within(ws, REPO_ROOT) and git_work_tree(ws) is None
                              and not any(_within(ws, root) for root in task_roots)):
            raise EvalSpecError(f"output directory {out} has an enclosing .opencode/ directory, so executor workspaces "
                                f"would move outside it; {why}")
    for t in tasks:
        if t.split == SplitKind.PROSPECTIVE and (tree := git_work_tree(t.bundle)) is not None:
            raise EvalSpecError(f"the PROSPECTIVE bundle of {t.task_id} lies in the git work tree {tree}; sealed pool bundles "
                                "are extracted only into a private directory")


def check_out_dir(out_dir: Path) -> None:
    """Refuse an output directory inside a stream directory or a state version (E1: no stream sees an eval run)."""
    out = Path(out_dir).resolve()
    for p in (out, *out.parents):
        if (p / "stream.json").is_file() or (p / "state" / "CURRENT").is_file() or (p.parent.name == "state" and (p / "commit.json").is_file()):
            raise EvalSpecError(f"output directory {out} lies inside a stream or state version ({p}); refusing")


def configured_exposure_log(config: ResolvedConfig) -> Path:
    """The one exposure log: `[paths] eval_exposure_log`, else the research default (`DEFAULT_EXPOSURE_LOG`)."""
    raw = config.section("paths").get("eval_exposure_log")
    return Path(raw).resolve() if raw else DEFAULT_EXPOSURE_LOG.resolve()


# ── free-disk preflight ──────────────────────────────────────────────────────────────────────

DEFAULT_MIN_FREE_DISK_GB = 4.0  # `config.DEFAULT_MIN_FREE_DISK_GB` (`[runtime] min_free_disk_gb`, the streams' key)


def configured_min_free_disk_gb(config: ResolvedConfig) -> float:
    """The free-disk floor in GiB: `[runtime] min_free_disk_gb` as the streams read it (`config.min_free_disk_gb`,
    default 4; 0 turns the preflight off)."""
    from .config import ConfigError, min_free_disk_gb

    try:
        return float(min_free_disk_gb(config))
    except ConfigError as exc:
        raise EvalSpecError(str(exc)) from None


def low_disk(paths: Sequence[Path], floor_gb: float | None) -> str | None:
    """Why no new unit may start (a filesystem holding `paths` has less than `floor_gb` GiB free), else None: the
    streams' own check (`block_stream.disk_check`, each filesystem once)."""
    if not floor_gb:
        return None
    from .block_stream import disk_check

    check = disk_check(list(paths), float(floor_gb))
    return None if check["ok"] else str(check["reason"]).replace("no task is dispatched", "no unit is dispatched")


def plan_evaluation(spec: EvalSpec, out_dir: Path, *, config: ResolvedConfig, views_root: Path,
                    executor: ExecutorConfig, mock: bool = False, freeze_path: Path | None = None) -> EvalPlan:
    """Validate, route and resolve an evaluation (no run, nothing appended to the exposure log). Fails closed before
    anything is written: routing, the analysis freeze (`analysis_code_check`), output custody (`check_custody`), arms."""
    freeze_path = Path(freeze_path) if freeze_path is not None else DEFAULT_FREEZE_PATH
    out = Path(out_dir).resolve()
    check_out_dir(out)
    paths = config.section("paths")
    log_path = configured_exposure_log(config)
    if spec.exposure_log is not None and Path(spec.exposure_log).resolve() != log_path:
        raise EvalSpecError(f"exposure_log {spec.exposure_log} is not the configured exposure log {log_path} "
                            "([paths] eval_exposure_log): every evaluation appends to the one log")
    manifests = list(dict.fromkeys(Path(p).resolve() for p in [*(paths.get("manifests") or ()), *spec.manifests]))
    if spec.pool_manifests is not None:
        pools = list(spec.pool_manifests)
    else:
        pools = [DEFAULT_POOL_MANIFEST] if DEFAULT_POOL_MANIFEST.is_file() else []
    for p in pools:
        if not Path(p).is_file():
            raise EvalSpecError(f"pool manifest {p} does not exist")
    tasks = route_tasks(spec.tasks, manifests=manifests, pool_manifests=pools)
    probe_only = sorted(t.task_id for t in tasks if t.panel == PROBE_ONLY_PANEL)
    if probe_only:
        raise EvalSpecError(f"{len(probe_only)} probe-only-panel task(s) are measured by probe mode only (`evoh eval "
                            f"probe`); no executor arm runs them: {probe_only[:10]}")
    if mock:
        held = sorted(t.task_id for t in tasks if t.logged)
        if held:
            raise EvalSpecError(f"--mock rehearses ordinary DEV tasks only; these would spend exposures: {held}")
    pilot_development_check(spec.purpose, spec.confirmatory, tasks)
    analysis_check = analysis_code_check(spec, tasks, freeze_path)
    missing = sorted(t.task_id for t in tasks if not t.bundle.is_dir())
    if missing:
        raise EvalSpecError(f"task bundles not found: {missing}")
    for t in tasks:
        if _within(out, t.bundle):
            raise EvalSpecError(f"output directory {out} lies inside the task bundle of {t.task_id}")
    check_custody(Path(out_dir).expanduser(), tasks, task_roots=[Path(r) for r in paths.get("task_roots") or ()])
    flag_files = [Path(paths["heldout_exposure"])] if paths.get("heldout_exposure") else []
    flag_files += [p for p in spec.heldout_exposure if p not in flag_files]
    flagged = load_flagged_groups(flag_files)
    views = _StateViews(views_root)
    arms = {a.name: resolve_arm(a, views=views, mechanisms=config.mechanisms) for a in spec.arms}
    schedule = build_schedule([t.task_id for t in tasks], list(arms), spec.replicates, spec.seed,
                              arm_replicates={a.name: a.replicates for a in spec.arms if a.replicates is not None})
    return EvalPlan(spec=spec, out_dir=out, tasks={t.task_id: t for t in tasks}, arms=arms, schedule=schedule,
                    exposure=ExposureLog(log_path, flagged_groups=flagged, freeze_path=freeze_path),
                    flagged_sources=tuple(str(p) for p in flag_files), executor=executor, views=views,
                    mechanisms=dict(config.mechanisms), analysis_check=analysis_check)


# ── outcomes (E5) ────────────────────────────────────────────────────────────────────────────


@dataclass
class RunOutcome:
    status: str  # "completed" | "infra_error"
    detail: str | None = None
    graded_outcome: float | None = None
    full_pass: bool | None = None
    label_settled: bool = False
    errored: bool = False  # the rollout errored or was not ok (scored 0, no full pass)
    t0_passed: bool | None = None
    f2p_fraction: float | None = None
    p2p_regressions: int | None = None
    hidden_status: str | None = None
    hidden_evidence_class: str | None = None
    finding: Mapping[str, Any] | None = None  # the raw hidden finding (constituent scoring only; never written)


def exception_run_view(exc: BaseException, *, run_id: str, run_dir: Path, tree: Mapping[str, str],
                       before_rollout: bool = False) -> RunView:
    """The run the stream records when a rollout raises (`recursion_v2._roll`): not ok, nothing delivered, and the error
    `<type>: <message>`, prefixed `infra_error: ` when the exception declares `infra_error` (a declared task setup
    that failed on the start state). The stream scores it 0, or None (missing) for `infra_error`.

    `before_rollout`: the failure came before the rollout started (adapter load, launcher construction, the T0
    baseline, the bank copy, materialising the tree): always `infra_error: ` (missing), never the arm's 0."""
    from .recursion_v2 import INFRA_ERROR_PREFIX

    infra = INFRA_ERROR_PREFIX if before_rollout or getattr(exc, "infra_error", False) else ""
    return RunView(label=run_id, run_id=run_id, run_dir=Path(run_dir), ok=False, delivered=False,
                   harness_fingerprint=HT.tree_fingerprint(dict(tree)), error=f"{infra}{type(exc).__name__}: {exc}"[:600])


def safe_error(error: str) -> str | None:
    """A run error as rows may carry it: an episode's stop and exit (`episode stop=... exit=...`), else only the
    exception type (an exception message may quote held-out output; the full text stays in `eval_error.txt`)."""
    from .recursion_v2 import INFRA_ERROR_PREFIX

    err = str(error or "")
    if not err:
        return None
    if err.startswith("episode stop="):
        return err[:120]
    prefix = INFRA_ERROR_PREFIX if err.startswith(INFRA_ERROR_PREFIX) else ""
    return prefix + err[len(prefix):].split(":", 1)[0].strip()[:80]


class _NoLauncher:
    """Result maps of a launcher that was never built (a setup error before it existed)."""

    hidden_signals_by_run: Mapping[str, Any] = {}
    signals_by_run: Mapping[str, Any] = {}
    adapter = None


def classify_run(launcher: Any, rv: RunView) -> RunOutcome:
    """Status and outcome of one finished rollout by the stream's own rules (single source of truth, so evaluation rows
    compare with stream and DEV reference runs and an arm that fails its runs more often scores that as 0).

    `graded_outcome` is `evo_runner.graded_outcome` on the run, unchanged: an errored or not-ok rollout is 0 (a
    wall-cap stop and a non-zero executor exit included), T0 not passed is 0 for Maven tasks, and only what the
    stream's function returns as None is missing (no hidden outcome; T0 inconclusive on a TaskSpec task; an
    `infra_error: ` setup failure). `full_pass` agrees with it: False for an errored or not-ok rollout (the rollout
    failed, whatever its workspace holds), None for `infra_error`, else `evo_runner._full_pass`. Status `infra_error`
    is exactly the stream's infrastructure failure (the `infra_error: ` run error); every other finished rollout is
    `completed`. `status_detail` carries the diagnostics (the episode's stop and exit; at a wall-cap stop, what the
    workspace it left would score)."""
    from dataclasses import replace

    from .evo_runner import _full_pass, graded_outcome
    from .pilot import hidden_details
    from .recursion_v2 import INFRA_ERROR_PREFIX

    launcher = launcher if launcher is not None else _NoLauncher()
    err = str(rv.error or "")
    q = graded_outcome(launcher, rv)
    if err.startswith(INFRA_ERROR_PREFIX):
        assert q is None  # the stream's rule: a failed task setup is missing, never the candidate's 0
        return RunOutcome(status="infra_error", detail=f"infrastructure ({safe_error(err)}): missing by the stream rule")
    errored = bool(err) or not rv.ok
    sig = getattr(launcher, "hidden_signals_by_run", {}).get(rv.run_id)
    finding = dict(sig.findings[0]) if sig is not None and sig.findings else None
    hd = hidden_details(launcher, rv.run_id)
    out = RunOutcome(status="completed", graded_outcome=q, full_pass=False if errored else _full_pass(launcher, rv),
                     label_settled=q is not None, errored=errored, t0_passed=rv.t0_mandatory_passed,
                     f2p_fraction=hd.get("f2p_fraction"), p2p_regressions=hd.get("p2p_regressions"),
                     hidden_status=sig.status.value if sig is not None else None,
                     hidden_evidence_class=sig.evidence_class.value if sig is not None else None, finding=finding)
    notes: list[str] = []
    if errored:
        notes.append(f"{safe_error(err) or 'the episode did not run'}: {q} and no full pass by the stream rule "
                     "(a failed rollout is 0)")
        if rv.ok and "stop=wall_cap" in err:
            left = graded_outcome(launcher, replace(rv, error=""))
            notes.append(f"the workspace left at the wall cap would score {left} (full pass {_full_pass(launcher, rv)})")
    elif q is None:
        notes.append("no settled label: the stream's graded outcome is None (no hidden outcome)")
    else:
        if rv.t0_mandatory_passed is not True:
            notes.append(f"T0 {'inconclusive' if rv.t0_mandatory_passed is None else 'failed'}: {q} by the stream rule")
        if sig is not None and (sig.status.value == "inconclusive" or (finding or {}).get("evaluable") is False):
            notes.append("hidden evaluation inconclusive or not evaluable: scored by the stream rule")
    out.detail = "; ".join(notes) or None
    return out


def constituent_outcomes_for(task: EvalTask, outcome: RunOutcome) -> tuple[Any, str | None]:
    """Per-constituent repair of a composite (`core.compositional_tasks.constituent_outcomes`, package P2: counts and a
    full-repair flag per constituent, no test ids) from the raw hidden finding, or `(None, note)`.

    Consistent with the run's own outcome: None for an infrastructure failure or an unsettled run; for an errored
    rollout (scored 0 by the stream rule) every constituent is unrepaired (`full` False, `f2p_passed` 0, the totals
    P2 gives when the finding allows it)."""
    if task.kind == "single":
        return None, None
    if outcome.status != "completed" or not outcome.label_settled:
        return None, "no settled outcome"
    try:
        from .compositional_tasks import constituent_outcomes
    except ImportError:
        constituent_outcomes = None  # type: ignore[assignment]
    scored: dict[str, Any] | None = None
    note: str | None = None
    comp = Path(task.bundle) / "hidden" / "composition.json"
    if constituent_outcomes is None:
        note = "core.compositional_tasks.constituent_outcomes unavailable (package P2)"
    elif outcome.finding is None:
        note = "no hidden finding"
    elif not comp.is_file():
        note = "the bundle has no hidden/composition.json"
    else:
        try:
            scored = dict(constituent_outcomes(json.loads(comp.read_text(encoding="utf-8")), dict(outcome.finding)))
        except Exception as exc:  # noqa: BLE001 - recorded as missing, the run's own outcome stands
            note = f"constituent_outcomes failed ({type(exc).__name__})"
    if outcome.errored:
        totals = {c: (scored or {}).get(c, {}).get("f2p_total") for c in task.constituents}
        return ({c: {"f2p_passed": 0, "f2p_total": totals[c], "full": False} for c in task.constituents},
                "errored rollout: every constituent unrepaired by the stream rule")
    return scored, note


def _label(value: Any) -> str | None:
    """A name-like value (program name, oracle kind, locality) as rows may carry it, else None (never free text)."""
    return value if isinstance(value, str) and _LABEL_RE.fullmatch(value) else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def reduce_subcall_check(check: Mapping[str, Any], *, locality: str | None) -> dict[str, Any]:
    """One sub-call check as a row keeps it (`SUBCALL_CHECK_KEYS`): who asked (`program_name`, `sub_call`), the check
    kind and its verdict (`oracle_passed`, `passed`), whether it is tied to a sub-call input (`linked`: the kernel's
    own `linked` when recorded, else a non-empty input digest), the input size, the locality and whether it is a
    semantic check (`semantic`, `semantic_kind`). Never the item, the ground truth, the model's or the rule's answer,
    the test id, the target or the input digest."""
    linked = check.get("linked")
    semantic = check.get("semantic")
    return {
        "program_name": _label(check.get("program_name")),
        "sub_call": _count(check.get("sub_call")),
        "oracle_kind": _label(check.get("oracle_kind")),
        "oracle_passed": check.get("oracle_passed") if isinstance(check.get("oracle_passed"), bool) else None,
        "passed": check.get("passed") if isinstance(check.get("passed"), bool) else None,
        "linked": linked if isinstance(linked, bool) else bool(check.get("input_digest")),
        "input_chars": _count(check.get("input_chars")),
        "locality": _label(check.get("locality")) or locality,
        "semantic": semantic if isinstance(semantic, bool) else None,
        "semantic_kind": _label(check.get("semantic_kind")),
        **{k: check.get(k) if isinstance(check.get(k), bool) else None for k in SUBCALL_PROMPT_FLAGS},
    }


def _subcall_tally(call: Mapping[str, Any], key: str, flag: str) -> int | None:
    """Sub-calls of one program call the host broker `dispatched` / `answered`: the call's own count when recorded,
    else the `subcall_inputs` records with that flag, else None."""
    if _count(call.get(key)) is not None:
        return int(call[key])
    inputs = call.get("subcall_inputs")
    if isinstance(inputs, list) and inputs and all(isinstance(r, Mapping) and isinstance(r.get(flag), bool) for r in inputs):
        return sum(1 for r in inputs if r[flag])
    return None


def program_calls_of(run_dir: Path, *, locality: str) -> list[dict[str, Any]]:
    """The run's C11 program calls from its sidecar session record: `PROGRAM_CALL_KEYS` (`invoked_by` only as
    `executor` or `hook:<name>`, else null), `failed`, the sub-calls dispatched and answered, and each sub-call check
    reduced to `SUBCALL_CHECK_KEYS`."""
    from .p_studies import _sidecar_session

    out = []
    for call in _sidecar_session(Path(run_dir)).get("program_calls") or ():
        if not isinstance(call, Mapping):
            continue
        row = {k: call[k] for k in PROGRAM_CALL_KEYS if k in call}
        if "invoked_by" in row:
            row["invoked_by"] = row["invoked_by"] if isinstance(row["invoked_by"], str) and _INVOKED_BY_RE.fullmatch(
                row["invoked_by"]) else None
        row.setdefault("locality", locality)
        row["failed"] = bool(call.get("error"))
        row["subcalls_dispatched"] = _subcall_tally(call, "subcalls_dispatched", "dispatched")
        row["subcalls_answered"] = _subcall_tally(call, "subcalls_answered", "answered")
        row["subcall_checks"] = [reduce_subcall_check(c, locality=_label(row.get("locality")))
                                 for c in call.get("subcall_checks") or () if isinstance(c, Mapping)]
        out.append(row)
    return out


def program_call_coverage(calls: Sequence[Mapping[str, Any]], *, hooks: bool) -> tuple[int | None, int | None]:
    """`(executor-chosen, hook-driven)` program calls of one run (LID coverage, descriptive).

    A call is hook-driven when its `invoked_by` is `hook:<name>` and executor-chosen when it is `executor`. A call
    without a valid `invoked_by` is executor-chosen only when the arm runs no hooks (then nothing else can invoke a
    program); with hooks on it cannot be attributed, and both counts are null rather than a guess."""
    executor = hook = 0
    for c in calls:
        by = c.get("invoked_by")
        if by == INVOKED_BY_EXECUTOR:
            executor += 1
        elif isinstance(by, str) and by.startswith("hook:"):
            hook += 1
        elif hooks:
            return None, None
        else:
            executor += 1
    return executor, hook


def run_cost(ledger: Any, run_id: str) -> tuple[float | None, int]:
    """Known dollars and unknown-cost calls of one run in the ledger (episode, C10 continuations, sidecar envelope)."""
    known: list[float] = []
    unknown = 0
    for r in ledger.records() if ledger is not None else ():
        rid = str(r.get("run_id") or "")
        if not (rid == run_id or rid.startswith(run_id + "-c10-")) or r.get("replayed") or r.get("role") == "task_envelope":
            continue
        if r.get("copilot_cost_usd") is not None:
            known.append(float(r["copilot_cost_usd"]))
        elif r.get("state") in ("dispatched", "settled", "failed", "unknown"):
            unknown += 1
        unknown += int(r.get("unknown_cost_calls") or 0)
    return (round(sum(known), 6) if known else (0.0 if not unknown else None)), unknown


# ── runner ───────────────────────────────────────────────────────────────────────────────────


LauncherFactory = Callable[..., Any]


@dataclass
class EvalDeps:
    """What an evaluation talks to (injectable: live, `--mock`, or fakes in tests)."""

    ledger: Any
    guard: Callable[[str, str], None]  # the spend guard; raises SpendCapReached
    toolchain: Any = None
    # Seam for fast tests: `(task=, adapter=, arm=, split=, settings_fn=, c10=, features=, workspace_root=) -> launcher`;
    # the launcher behaves like `JavaOpencodeLauncher` (callable, result maps).
    launcher_factory: LauncherFactory | None = None
    launcher_extra: Mapping[str, Any] = field(default_factory=dict)
    stop_event: threading.Event | None = None
    mode: str = "live"  # "live" | "mock" | "test"
    infra_epoch: str = ""
    infra_identity: Mapping[str, Any] = field(default_factory=dict)
    config_digest: str = ""
    config_sources: Sequence[str] = ()
    cap_usd: float | None = None
    margin_usd: float | None = None
    progress: Callable[[Mapping[str, Any]], None] | None = None
    min_free_disk_gb: float | None = None  # the free-disk preflight before every dispatch (None or 0: off)


@dataclass
class EvalResult:
    # "complete" | "incomplete" | "spend_capped" | "budget_exhausted" | "interrupted" | "provider_auth" |
    # "sandbox_unavailable" | "crashed" | "state_modified" | "disk_low"
    status: str
    exit_code: int
    totals: dict[str, Any]
    record: dict[str, Any]


def final_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The last row per `unit_key` (a unit's current state; earlier rows are superseded attempts)."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("schema") == RUN_SCHEMA and r.get("unit_key"):
            out[str(r["unit_key"])] = dict(r)
    return out


class FrozenEvaluation:
    """Runs an `EvalPlan`'s schedule, executor-only, with the critical properties of the module docstring."""

    def __init__(self, plan: EvalPlan, deps: EvalDeps) -> None:
        self.plan = plan
        self.deps = deps
        self.out = plan.out_dir
        self.runs_root = self.out / "runs"
        self.work_root = self.out / "work"
        from .launcher import ensure_outside_repo_workspace_root

        self.ws_root = ensure_outside_repo_workspace_root(self.out / "ws")
        self._row_lock = threading.Lock()
        self._guard_lock = threading.Lock()
        self._baseline_locks: dict[str, threading.Lock] = {}
        self._digests: dict[str, str] = {}
        self._bundle_refusals: dict[str, str] = {}
        self._fatal: tuple[str, str] | None = None
        self._dispatched = 0

    # paths and records

    @property
    def runs_path(self) -> Path:
        return self.out / "runs.jsonl"

    @property
    def schedule_path(self) -> Path:
        return self.out / "schedule.jsonl"

    @property
    def record_path(self) -> Path:
        return self.out / "eval.json"

    def _schedule_rows(self) -> list[dict[str, Any]]:
        return [u.to_row(eval_id=self.plan.spec.eval_id, seed=self.plan.spec.seed) for u in self.plan.schedule]

    def disk_paths(self) -> list[Path]:
        """The filesystems a unit writes to: the evaluation directory, the executor workspaces and the temporary
        directory (Maven and sandbox scratch)."""
        import tempfile

        return [self.out, self.ws_root, Path(tempfile.gettempdir())]

    def _prepare(self) -> dict[str, Any]:
        """Check a resume against the first invocation (spec, mode, executor, schedule, trees, state digests); write the
        schedule before any run (E4). The first invocation's code and infra identity stay the record's; every later
        invocation records its own, and a changed infra epoch is listed (`infra_epochs`; rows carry their own)."""
        spec = self.plan.spec
        prior = json.loads(self.record_path.read_text(encoding="utf-8")) if self.record_path.is_file() else None
        arms = {n: a.to_dict() for n, a in self.plan.arms.items()}
        states = {k: v.digest_before for k, v in self.plan.state_versions.items()}
        ident = self._identity_record(arms)
        if prior is not None:
            if spec.confirmatory or prior.get("confirmatory"):
                # A confirmatory evaluation is pinned: its analysis code and its infrastructure epoch never change.
                if prior.get("analysis_code_sha256") != spec.analysis_code_sha256:
                    raise EvalSpecError(f"confirmatory evaluation {prior.get('eval_id')}: analysis_code_sha256 changed since "
                                        f"it began ({str(prior.get('analysis_code_sha256'))[:12]} -> "
                                        f"{str(spec.analysis_code_sha256)[:12]}); refusing")
                if prior.get("infra_epoch") != self.deps.infra_epoch:
                    raise EvalSpecError(f"confirmatory evaluation {prior.get('eval_id')} began under infra epoch "
                                        f"{prior.get('infra_epoch')}, not {self.deps.infra_epoch} (code, roles, toolchain or "
                                        "assessment changed); refusing to resume it")
                # The evaluation modules are outside the stream epoch (infra_identity.HARNESS_DIGEST_EXCLUDED).
                prior_eval_code = (prior.get("code") or {}).get("evaluation_code_sha256")
                if prior_eval_code != ident["code"]["evaluation_code_sha256"]:
                    raise EvalSpecError(f"confirmatory evaluation {prior.get('eval_id')}: the evaluation code changed since it "
                                        f"began ({str(prior_eval_code)[:12]} -> "
                                        f"{ident['code']['evaluation_code_sha256'][:12]}); refusing to resume it")
            if prior.get("spec_digest") != spec.digest or prior.get("eval_id") != spec.eval_id:
                raise EvalSpecError(f"{self.out} holds evaluation {prior.get('eval_id')} of another spec "
                                    f"({str(prior.get('spec_digest'))[:12]} != {spec.digest[:12]}); refusing")
            if prior.get("mode") != self.deps.mode:
                raise EvalSpecError(f"{self.out} ran in mode {prior.get('mode')!r}; a {self.deps.mode!r} resume would mix "
                                    "them in one evaluation; refusing")
            if prior.get("executor") != ident["executor"]:
                raise EvalSpecError("the executor configuration differs from the first invocation's ([stream] settings or "
                                    f"roles changed): {prior.get('executor')} != {ident['executor']}; refusing")
            if prior.get("config_digest") != self.deps.config_digest:
                raise EvalSpecError(f"the resolved configuration differs from the first invocation's (config digest "
                                    f"{str(prior.get('config_digest'))[:12]} -> {self.deps.config_digest[:12]}: mechanisms, "
                                    "roles, paths or settings changed); refusing to resume")
            # The arms as first resolved (tree, programs, c10, c12, locality, visibility, bank and snapshot, stock,
            # strip_programs) are frozen in eval.json: a resume under other mechanisms or another state is refused.
            was_arms = prior.get("arms") or {}
            now_arms = json.loads(json.dumps(arms, sort_keys=True, default=str))
            if set(was_arms) != set(now_arms):
                raise EvalSpecError(f"the arms differ from the first invocation's ({sorted(was_arms)} -> {sorted(now_arms)})")
            for name, a in now_arms.items():
                was = was_arms.get(name) or {}
                diff = sorted(k for k in set(was) | set(a) if was.get(k) != a.get(k))
                if diff:
                    raise EvalSpecError(f"arm {name} resolves differently than in the first invocation: "
                                        + ", ".join(f"{k} {was.get(k)!r} -> {a.get(k)!r}" for k in diff)[:600] + "; refusing")
            for path, d in states.items():
                before = ((prior.get("state_versions") or {}).get(path) or {}).get("digest_before")
                if before is not None and before != d:
                    raise StateVersionModified(f"state version {path} changed since this evaluation began "
                                               f"({before[:19]} -> {d[:19]})")
        rows = self._schedule_rows()
        if self.schedule_path.is_file():
            if read_jsonl(self.schedule_path) != json.loads(json.dumps(rows)):
                raise EvalSpecError(f"{self.schedule_path} differs from the schedule this spec and seed produce; refusing")
        else:
            from .durable import atomic_write_text

            atomic_write_text(self.schedule_path, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
        record = dict(prior or {})
        now = _now_iso()
        first = {k: prior[k] for k in ("code", "infra_epoch", "infra_identity", "arms", "config_digest", "config_sources")
                 if prior is not None and k in prior}
        record.update({**ident, **first})
        record["infra_epochs"] = [e for e in dict.fromkeys([*(prior or {}).get("infra_epochs", ()), record["infra_epoch"],
                                                            self.deps.infra_epoch]) if e]
        record.setdefault("created_at", now)
        # Equal to the prior digests (checked above); the first invocation's are the reference.
        record["state_versions"] = {p: {"digest_before": d} for p, d in states.items()}
        record["invocations"] = [*list(record.get("invocations") or ()), {
            "started_at": now, "pid": os.getpid(), "host": socket.gethostname(), "mode": self.deps.mode,
            "infra_epoch": self.deps.infra_epoch, "code": ident["code"], "config_digest": self.deps.config_digest}]
        record.update(status="running", updated_at=now)
        _atomic_write_json(self.record_path, record)
        return record

    def _identity_record(self, arms: Mapping[str, Any]) -> dict[str, Any]:
        from .infra_identity import evaluation_code_sha256, harness_sha256

        spec, plan = self.plan.spec, self.plan
        try:
            from .runs import code_identity

            code_rev = code_identity()[0]
        except Exception:  # noqa: BLE001 - the harness digest below identifies the code anyway
            code_rev = "unknown"
        sched_digest = _digest(self._schedule_rows())
        return {
            "schema": RECORD_SCHEMA, "eval_id": spec.eval_id, "purpose": spec.purpose, "confirmatory": spec.confirmatory,
            "analysis_code_sha256": spec.analysis_code_sha256, "spec_digest": spec.digest,
            "spec_path": str(spec.source) if spec.source else None, "out_dir": str(self.out), "mode": self.deps.mode,
            "code": {"harness_sha256": harness_sha256(), "evaluation_code_sha256": evaluation_code_sha256(),
                     "code_rev": code_rev},
            "infra_epoch": self.deps.infra_epoch, "infra_identity": dict(self.deps.infra_identity),
            "config_digest": self.deps.config_digest, "config_sources": list(self.deps.config_sources),
            "executor": plan.executor.to_dict(), "cap_usd": self.deps.cap_usd, "margin_usd": self.deps.margin_usd,
            "exposure_log": str(plan.exposure.path), "flagged_group_sources": list(plan.flagged_sources),
            "analysis_code_check": plan.analysis_check,
            "schedule": {"design": DESIGN, "seed": spec.seed, "replicates": spec.replicates, "units": len(plan.schedule),
                         "digest": sched_digest, "path": str(self.schedule_path)},
            "arms": dict(arms), "workspace_root": str(self.ws_root),
            "tasks": {t.task_id: {"split": t.split.value, "group_id": t.group_id, "panel": t.panel, "kind": t.kind,
                                  "constituents": list(t.constituents),
                                  **({"pilot_development": True} if t.pilot_development else {})}
                      for t in plan.tasks.values()},
        }

    def _write_row(self, row: Mapping[str, Any]) -> None:
        if set(row) != set(RUN_ROW_FIELDS):
            raise AssertionError(f"run row fields differ from {RUN_SCHEMA}: {sorted(set(row) ^ set(RUN_ROW_FIELDS))}")
        with self._row_lock:
            append_jsonl_durable(self.runs_path, row)

    # the run loop

    def run(self, *, parallel: int = 1, retry_infra: bool = False) -> EvalResult:
        self.out.mkdir(parents=True, exist_ok=True)
        with _flock(self.out / "eval.lock", blocking=False):
            record = self._prepare()
            current = final_rows(read_jsonl(self.runs_path))
            terminal = TERMINAL_STATUSES - ({"infra_error"} if retry_infra else set())
            pending = [u for u in self.plan.schedule if current.get(u.key, {}).get("status") not in terminal]
            stop_reason: str | None = None
            slots = threading.BoundedSemaphore(max(1, int(parallel)))
            futures: list[Future[None]] = []
            with ThreadPoolExecutor(max_workers=max(1, int(parallel)), thread_name_prefix="evoh-eval") as pool:
                for unit in pending:
                    slots.acquire()
                    if self._fatal is not None:
                        slots.release()
                        stop_reason = self._fatal[0]
                        break
                    if self.deps.stop_event is not None and self.deps.stop_event.is_set():
                        slots.release()
                        stop_reason = "interrupted"
                        break
                    disk = low_disk(self.disk_paths(), self.deps.min_free_disk_gb)
                    if disk is not None:  # stop cleanly: the unit stays pending, a resume continues it
                        slots.release()
                        stop_reason, self._fatal = "disk_low", self._fatal or ("disk_low", disk)
                        break
                    try:
                        self.deps.guard("eval_unit", unit.key)  # E6: before every dispatch
                    except SpendCapReached as exc:
                        self._write_row(self._row(unit, status="spend_capped", detail=str(exc)[:300]))
                        slots.release()
                        stop_reason = "spend_capped"
                        break
                    try:
                        fut = self._dispatch(pool, unit, slots)
                    except BaseException:
                        slots.release()
                        raise
                    if fut is None:
                        slots.release()
                    else:
                        futures.append(fut)
                    self._report_progress(len(pending))
            errors = [e for f in futures if (e := f.exception()) is not None]
            if stop_reason is None and self._fatal is not None:
                stop_reason = self._fatal[0]
            result = self._finish(record, stop_reason)
            if errors:
                raise errors[0]
            return result

    def _dispatch(self, pool: ThreadPoolExecutor, unit: ScheduleUnit, slots: threading.BoundedSemaphore) -> Future[None] | None:
        """Admit one unit (bundle check, exposure row) and submit it; None when it was refused (row written)."""
        task = self.plan.tasks[unit.task_id]
        attempt = 1
        while (self.runs_root / self._run_id(unit, attempt)).exists():
            attempt += 1
        run_id = self._run_id(unit, attempt)
        why = self._bundle_check(task)
        if why is None:
            why = self.plan.exposure.admit(self.plan.exposure_request(unit, run_id))  # E3: durable row before the run
        if why is not None:
            self._write_row(self._row(unit, status="refused", detail=why, run_id=None, attempt=attempt))
            return None
        (self.runs_root / run_id).mkdir(parents=True)  # the attempt is taken: a resume numbers the next one
        self._dispatched += 1

        def job() -> None:
            try:
                self._run_unit(unit, run_id, attempt)
            except BaseException as exc:  # a defect: stop dispatching, keep the unit pending, re-raise after the records
                self._fatal = self._fatal or ("crashed", f"{type(exc).__name__}: {str(exc)[:300]}")
                raise
            finally:
                slots.release()

        return pool.submit(job)

    def _bundle_check(self, task: EvalTask) -> str | None:
        """The bundle's content digest, recorded at its first use: a pool task's must equal its sealed digest, and a
        later change refuses the task's remaining units."""
        from .block_stream import task_content_digest

        if task.task_id in self._bundle_refusals:
            return self._bundle_refusals[task.task_id]
        if task.task_id not in self._digests:
            path = self.out / "bundles.json"
            recorded = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            now = task_content_digest(task.bundle)
            why = None
            if task.sealed_digest is not None and now != task.sealed_digest:
                why = f"the bundle of {task.task_id} is not the sealed one (its digest differs from the pool manifest's)"
            elif task.task_id in recorded and recorded[task.task_id] != now:
                why = f"the bundle of {task.task_id} changed since this evaluation first ran it"
            if why is not None:
                self._bundle_refusals[task.task_id] = why
                return why
            if task.task_id not in recorded:
                recorded[task.task_id] = now
                _atomic_write_json(path, recorded)
            self._digests[task.task_id] = now
        return None

    @staticmethod
    def _run_id(unit: ScheduleUnit, attempt: int) -> str:
        return f"{_slug(unit.task_id)}-{_slug(unit.arm)}-r{unit.replicate}-a{attempt}"

    def _report_progress(self, pending: int) -> None:
        if self.deps.progress is not None:
            try:
                self.deps.progress({"eval_units_planned": len(self.plan.schedule), "eval_units_pending_at_start": pending,
                                    "eval_units_dispatched": self._dispatched})
            except Exception:  # noqa: BLE001 - progress never fails the evaluation
                pass

    def _adapter(self, task: EvalTask) -> Any:
        from types import SimpleNamespace

        from .task_adapters import classify_bundle, load_task_adapter

        info = classify_bundle(task.bundle)
        if info.task_type is None:
            raise ValueError(f"{task.task_id}: {info.skip_reason}: {info.skip_detail}")
        t = SimpleNamespace(task_id=task.task_id, group_id=task.group_id, split=task.split, task_type=info.task_type,
                            payload={"bundle": str(task.bundle)})
        return load_task_adapter(t, toolchain=self.deps.toolchain)

    def _settings_fn(self, arm: ResolvedArm, bank: BankView | None) -> Callable[[Path, Install], Mapping[str, Any]] | None:
        if not arm.features:
            return None
        roles = self.plan.executor.roles

        def settings_fn(run_dir: Path, install: Install) -> Mapping[str, Any]:
            delivered = any(p.startswith("programs/") for p in install.tree)
            return executor_forced_settings(visibility_arm=arm.arm.visibility_arm, programs=arm.programs and delivered,
                                            c12=arm.c12, roles=roles, bank=bank, program_locality=arm.arm.program_locality,
                                            hooks_off=arm.hooks_off)

        return settings_fn

    def build_launcher(self, *, task: EvalTask, adapter: Any, arm: ResolvedArm, bank: BankView | None, unit_ws: Path) -> Any:
        """One unit's launcher, configured as `EvoTaskRunner._launcher` configures the main arm's (differential test),
        with the task's own split for the hidden evaluation."""
        settings_fn = self._settings_fn(arm, bank)
        if self.deps.launcher_factory is not None:
            return self.deps.launcher_factory(task=adapter.task, adapter=adapter, arm=arm.arm.name, split=task.split,
                                              settings_fn=settings_fn, c10=arm.c10, features=arm.features,
                                              workspace_root=unit_ws)
        from .evo_runner import _toolchain_for
        from .gateway import executor_protected_permissions
        from .launcher import JavaOpencodeLauncher

        ex = self.plan.executor
        features = arm.features

        def base_options(run_dir: Path) -> dict[str, Any]:
            return executor_plugin_options(run_dir, unit_ws) if features else {}

        return JavaOpencodeLauncher(
            task=adapter.task,
            task_brief=adapter.brief(ex.presentation),
            model=ex.model,
            ledger=self.deps.ledger,
            toolchain=self.deps.toolchain or _toolchain_for(adapter),
            plugin_mode=ex.plugin_mode,
            seed_copilot=ex.seed_copilot,
            custom_providers=ex.custom_providers,
            split=task.split,
            evaluate_hidden=True,
            step_cap=ex.step_cap,
            wall_timeout_s=ex.rollout_timeout_s,
            workspace_root=unit_ws,
            baseline_cache_dir=self.ws_root / "t0_baseline" / _slug(task.task_id),
            # Hidden-evaluation logs stay outside the repository and every task bundle, like the stream's.
            hidden_log_dir=self.ws_root / "hidden_eval_logs" / _slug(task.task_id),
            plugin_options_extra=base_options,
            executor_settings_fn=settings_fn,
            c10_enabled=arm.c10,
            task_kind=adapter.c10_task_kind,
            thinking=ex.thinking,
            replayed=False,
            allow_subagents=ex.allow_subagents,
            adapter=adapter.launch,
            **({} if adapter.launch is None else
               {"extra_permissions": executor_protected_permissions(tuple(adapter.profile.build.build_files))}),
            **dict(self.deps.launcher_extra),
        )

    def _run_unit(self, unit: ScheduleUnit, run_id: str, attempt: int) -> None:
        from .gateway import GatewayShutdown, ProviderAuthError
        from .kernel_sandbox import KernelSandboxUnavailable
        from .substrate_v2 import OpencodeV2Substrate

        task, arm = self.plan.tasks[unit.task_id], self.plan.arms[unit.arm]
        work = self.work_root / run_id
        work.mkdir(parents=True, exist_ok=True)
        started = time.time()
        launcher: Any = None
        rv: RunView
        bank_copy: BankView | None = None
        unit_ws: Path | None = None
        raised = False
        in_rollout = False  # failures before the rollout starts are infrastructure (missing), never the arm's 0
        try:
            if arm.bank is not None:
                # A per-run private copy (E1): nothing the run or its sidecar does reaches the version or another run.
                dest = work / "state_view" / "experience_bank"
                shutil.copytree(arm.bank.path, dest, symlinks=True)
                bank_copy = BankView(path=dest, scope=arm.bank.scope, snapshot_id=arm.bank.snapshot_id)
            adapter = self._adapter(task)
            unit_ws = self.ws_root / _slug(unit.arm) / _slug(task.task_id) / f"r{unit.replicate}-a{attempt}"
            launcher = self.build_launcher(task=task, adapter=adapter, arm=arm, bank=bank_copy, unit_ws=unit_ws)
            if hasattr(launcher, "ensure_baseline"):
                with self._guard_lock:
                    lock = self._baseline_locks.setdefault(task.task_id, threading.Lock())
                with lock:  # one pristine T0 baseline per task, shared by its arms
                    launcher.ensure_baseline()
            substrate = OpencodeV2Substrate(launcher=launcher, staging_root=work / "staging", surface=arm.surface)
            install = substrate.materialise(dict(arm.tree), label=_slug(unit.arm), allow_subagents=self.plan.executor.allow_subagents)
            in_rollout = True
            rv = substrate.execute(task.task_id, install, [run_id], runs_root=self.runs_root,
                                   timeout=self.plan.executor.rollout_timeout_s)[0]
        except ProviderAuthError as exc:
            self._fatal = ("provider_auth", f"{type(exc).__name__}: {str(exc)[:300]}")
            return  # no row: the unit stays pending
        except GatewayShutdown:
            return  # interrupted: pending
        except (BudgetExceededError, SpendCapReached) as exc:
            self._fatal = ("budget_exhausted", f"{type(exc).__name__}: {str(exc)[:300]}")
            self._write_row(self._row(unit, status="spend_capped", detail=f"{type(exc).__name__} at dispatch", run_id=run_id,
                                      attempt=attempt))
            return
        except KernelSandboxUnavailable as exc:
            # Fail closed, as the stream's fitness and reflection paths do: candidate code never runs unsandboxed. No
            # score and no missing label (neither a 0 nor a gap an arm could be blamed or hide behind): the unit stays
            # pending and nothing more is dispatched until the host has a working sandbox.
            self._private_error(run_id, exc)
            self._fatal = self._fatal or ("sandbox_unavailable", type(exc).__name__)
            return
        except Exception as exc:  # noqa: BLE001 - recorded as the stream records a rollout that raised (`_roll`)
            self._private_error(run_id, exc)
            rv = exception_run_view(exc, run_id=run_id, run_dir=self.runs_root / run_id, tree=arm.tree,
                                    before_rollout=not in_rollout)
            raised = True
        if (raised or rv.error or not rv.ok) and self.deps.stop_event is not None and self.deps.stop_event.is_set():
            return  # a run torn down by the stop request is pending: neither its 0 nor a missing label
        outcome = classify_run(launcher, rv)
        bank_written = None
        if bank_copy is not None and arm.bank is not None:
            bank_written = state_tree_digest(bank_copy.path) != state_tree_digest(arm.bank.path)
            if not bank_written:
                _rmtree(bank_copy.path.parent)
        cons, cons_note = constituent_outcomes_for(task, outcome)
        row = self._row(unit, status=outcome.status, detail=outcome.detail, run_id=run_id, attempt=attempt)
        stamp = self._stamp(arm, unit)
        cost, unknown = run_cost(self.deps.ledger, run_id)
        stream_path = Path(rv.run_dir) / "episode" / "stdout.jsonl"
        calls = program_calls_of(self.runs_root / run_id, locality=arm.arm.program_locality)
        by_executor, by_hook = program_call_coverage(calls, hooks=arm.hooks)
        row.update(
            graded_outcome=outcome.graded_outcome, full_pass=outcome.full_pass, label_settled=outcome.label_settled,
            t0_passed=outcome.t0_passed, f2p_fraction=outcome.f2p_fraction, p2p_regressions=outcome.p2p_regressions,
            hidden_status=outcome.hidden_status, hidden_evidence_class=outcome.hidden_evidence_class,
            constituent_outcomes=cons, constituent_outcomes_note=cons_note,
            cost_usd=cost, cost_unknown_calls=unknown,
            executor_cost_usd=None if raised else rv.cost_usd,
            wall_s=round(time.time() - started, 3) if raised else rv.wall_seconds,
            steps=None if raised else rv.steps, delivered=rv.delivered, episode_error=safe_error(rv.error),
            trajectory_path=str(rv.trajectory_path) if rv.trajectory_path else None,
            episode_stream_path=str(stream_path) if stream_path.is_file() else None,
            program_calls=calls, program_calls_executor=by_executor, program_calls_hook=by_hook,
            executor_settings=dict(rv.executor_settings), c10_decision=(rv.c10 or {}).get("decision"),
            bank_view_written=bank_written, identity_stamp=stamp, bundle_digest=self._digests.get(task.task_id),
            started_at=_now_iso(started), finished_at=_now_iso(),
        )
        if (self.runs_root / run_id).is_dir():
            _atomic_write_json(self.runs_root / run_id / "identity_stamp.json", stamp)
        self._write_row(row)
        # Once its row is written the unit's workspace (a repository copy plus build output) is not needed: outcomes,
        # trajectories and the deliverable are in the run directory. Kept, they filled the host's 16 GB tmpfs during
        # Stage A (2026-12-18). EVOH_EVAL_KEEP_WORKSPACES=1 keeps them for debugging.
        if unit_ws is not None and not os.environ.get("EVOH_EVAL_KEEP_WORKSPACES"):
            _rmtree(unit_ws)

    def _private_error(self, run_id: str, exc: BaseException) -> None:
        """The full error text stays next to the run (it may quote held-out output); rows carry its type only."""
        try:
            d = self.runs_root / run_id
            d.mkdir(parents=True, exist_ok=True)
            (d / "eval_error.txt").write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
        except OSError:
            pass

    def _stamp(self, arm: ResolvedArm, unit: ScheduleUnit) -> dict[str, Any]:
        from .block_stream import IdentityStamp, tree_policy_versions

        pv = tree_policy_versions(dict(arm.tree))
        return IdentityStamp(
            infra_epoch=self.deps.infra_epoch or "epoch:unknown",
            parent_tree_id=arm.tree_id,
            candidate_tree_id="tree:" + arm.fingerprint[:16],
            store_snapshot_id=(arm.bank.snapshot_id or "none") if arm.bank is not None else "none",
            fitness_version="eval:none",
            visibility_policy_version=f"eval:fixed:{arm.arm.visibility_arm}" if arm.features else "stock:none",
            parent_selection_version=arm.parent_selection_version,
            b3_policy_version="eval:none",
            c9_schema_version=pv["c9_schema_version"],
            c10_schema_version=pv["c10_schema_version"] if arm.c10 else "c10:off",
            c11_program_hashes=pv["c11_program_hashes"],
            randomized_action=f"eval-arm:{arm.arm.name}",
            propensity=float(unit.propensity),
        ).to_dict()

    def _row(self, unit: ScheduleUnit, *, status: str, detail: str | None, run_id: str | None = None,
             attempt: int | None = None) -> dict[str, Any]:
        task, arm, spec = self.plan.tasks[unit.task_id], self.plan.arms[unit.arm], self.plan.spec
        return {
            **dict.fromkeys(RUN_ROW_FIELDS),
            "schema": RUN_SCHEMA, "eval_id": spec.eval_id, "purpose": spec.purpose, "unit_key": unit.key,
            "schedule_index": unit.index, "block_index": unit.block_index, "position_in_block": unit.position_in_block,
            "propensity": unit.propensity, "task_id": task.task_id, "group_id": task.group_id,
            "lineage_group_ids": list(task.lineage_group_ids), "split": task.split.value, "panel": task.panel,
            "kind": task.kind, "constituents": list(task.constituents), "task_purpose": task.purpose,
            "arm": unit.arm, "arm_mode": arm.arm.mode, "replicate": unit.replicate, "attempt": attempt,
            "run_id": run_id, "run_dir": str(self.runs_root / run_id) if run_id else None,
            "status": status, "status_detail": detail, "label_settled": False, "cost_unknown_calls": 0,
            "program_calls": [], "executor_settings": {},
            "visibility_arm": arm.arm.visibility_arm if arm.features else None, "stock": arm.arm.stock,
            "programs": arm.programs, "program_locality": arm.arm.program_locality, "hooks": arm.hooks,
            "bank": arm.bank is not None,
            "tree_id": arm.tree_id, "tree_fingerprint": arm.fingerprint, "tree_source": arm.tree_source,
            "state_version": str(arm.state.source) if arm.state is not None else None,
            "infra_epoch": self.deps.infra_epoch, "learning_eligible": False,
            "pilot_development": task.pilot_development, "cg_role": _label(task.cg_role), "recorded_at": _now_iso(),
        }

    def _finish(self, record: dict[str, Any], stop_reason: str | None) -> EvalResult:
        from .runs import EXIT_DISK_LOW, EXIT_FAILED, EXIT_OK, EXIT_PROVIDER_AUTH, EXIT_REFUSED, EXIT_SPEND_CAP

        # E2: every referenced version is still byte-identical.
        modified: list[str] = []
        states = dict(record.get("state_versions") or {})
        for path, sv in self.plan.state_versions.items():
            after = state_tree_digest(sv.source)
            ok = after == states.get(path, {}).get("digest_before", sv.digest_before)
            states[path] = {**states.get(path, {}), "digest_after": after, "verified": ok}
            if not ok:
                modified.append(path)
        rows = final_rows(read_jsonl(self.runs_path))
        totals = self.totals(rows)
        status = stop_reason or ("complete" if not totals["pending"] else "incomplete")
        if modified:
            status = "state_modified"
        exit_code = {"complete": EXIT_REFUSED if totals["refused"] else EXIT_OK, "spend_capped": EXIT_SPEND_CAP,
                     "budget_exhausted": EXIT_SPEND_CAP, "provider_auth": EXIT_PROVIDER_AUTH,
                     "interrupted": 128 + int(getattr(self.deps.stop_event, "signum", 0) or 15),
                     "incomplete": EXIT_FAILED, "crashed": EXIT_FAILED, "sandbox_unavailable": EXIT_FAILED,
                     "state_modified": EXIT_FAILED, "disk_low": EXIT_DISK_LOW}[status]
        spent = None
        if hasattr(self.deps.guard, "spent"):
            try:
                spent = float(self.deps.guard.spent())  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                spent = None
        now = _now_iso()
        inv = list(record.get("invocations") or ())
        if inv:
            inv[-1] = {**inv[-1], "finished_at": now, "status": status, "units_dispatched": self._dispatched,
                       **({"fatal": self._fatal[1]} if self._fatal else {})}
        record.update(state_versions=states, totals=totals, by_arm=self.by_arm(rows), spent_usd=spent, status=status,
                      exit_code=exit_code, updated_at=now, invocations=inv)
        _atomic_write_json(self.record_path, record)
        from .durable import atomic_write_text

        atomic_write_text(self.out / "summary.md", render_summary(record, rows, blind=self.plan.spec.confirmatory))
        if modified:
            raise StateVersionModified(f"state version(s) changed during the evaluation: {modified}")
        return EvalResult(status=status, exit_code=exit_code, totals=totals, record=record)

    def totals(self, rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        counts = {s: 0 for s in STATUSES}
        for u in self.plan.schedule:
            st = (rows.get(u.key) or {}).get("status")
            if st in counts:
                counts[st] += 1
        done = sum(counts[s] for s in TERMINAL_STATUSES)
        return {"planned": len(self.plan.schedule), **counts, "pending": len(self.plan.schedule) - done,
                "infra_error_rate": round(counts["infra_error"] / max(1, counts["completed"] + counts["infra_error"]), 4)}

    def by_arm(self, rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in self.plan.arms:
            units = [u for u in self.plan.schedule if u.arm == name]
            rs = [rows[u.key] for u in units if u.key in rows]
            counts = {s: sum(1 for r in rs if r.get("status") == s) for s in STATUSES}
            out[name] = {"planned": len(units), **counts, "pending": len(units) - sum(counts[s] for s in TERMINAL_STATUSES),
                         "cost_usd": round(sum(float(r.get("cost_usd") or 0.0) for r in rs), 6),
                         "cost_unknown_calls": sum(int(r.get("cost_unknown_calls") or 0) for r in rs)}
        return out


def render_summary(record: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]], *, blind: bool) -> str:
    """`summary.md`: counts and costs per arm; outcomes per arm only when the evaluation is not confirmatory."""
    t = record.get("totals") or {}
    lines = [f"# Frozen evaluation `{record.get('eval_id')}`", "",
             f"- purpose: {record.get('purpose')}{' (confirmatory)' if record.get('confirmatory') else ''}; "
             f"status: {record.get('status')}; mode: {record.get('mode')}",
             f"- units: {t.get('planned')} planned; completed {t.get('completed')}, infra_error {t.get('infra_error')}, "
             f"refused {t.get('refused')}, spend_capped {t.get('spend_capped')}, pending {t.get('pending')}",
             f"- infrastructure-failure rate (of runs): {t.get('infra_error_rate')}",
             f"- spend against the cap: {record.get('spent_usd')} USD (cap {record.get('cap_usd')}); infra epoch "
             f"`{record.get('infra_epoch')}`", ""]
    if len(record.get("infra_epochs") or ()) > 1:
        lines[-1:-1] = [f"- the infra epoch changed between invocations: {record['infra_epochs']} (each row carries its own)"]
    head = "| arm | planned | completed | infra_error | refused | spend_capped | pending | cost (USD) | unknown-cost calls |"
    if not blind:
        head += " settled | mean graded | full-pass rate |"
    lines += [head, "|" + "---|" * (head.count("|") - 1)]
    for name, a in sorted((record.get("by_arm") or {}).items()):
        line = (f"| {name} | {a['planned']} | {a['completed']} | {a['infra_error']} | {a['refused']} | {a['spend_capped']} "
                f"| {a['pending']} | {a['cost_usd']:.4f} | {a['cost_unknown_calls']} |")
        if not blind:
            settled = [r for r in rows.values() if r.get("arm") == name and r.get("status") == "completed"
                       and r.get("graded_outcome") is not None]
            fps = [r for r in settled if r.get("full_pass") is not None]
            mean = f"{sum(float(r['graded_outcome']) for r in settled) / len(settled):.3f}" if settled else "n/a"
            fp = f"{sum(1 for r in fps if r['full_pass']) / len(fps):.3f}" if fps else "n/a"
            line += f" {len(settled)} | {mean} | {fp} |"
        lines.append(line)
    lines.append("")
    if blind:
        lines.append("Outcomes are blinded for a confirmatory evaluation: they are recorded in `runs.jsonl` only.")
    else:
        lines.append("Outcomes: the stream's T0-gated graded outcome and full pass (an errored run is 0) over runs with a "
                     "settled label; infrastructure failures are missing, never 0. Descriptive only (no inference).")
    return "\n".join(lines) + "\n"


# ── spec builder (`evoh eval spec`) ──────────────────────────────────────────────────────────

_BASE_ARMS: Mapping[str, Mapping[str, Any]] = {
    "stock": {"name": "stock", "tree": "h0", "stock": True},
    "h0": {"name": "h0", "tree": "h0", "programs": False, "visibility_arm": "none"},
    # H0p: the seed programs plus the harness-driven hooks policy (both part of `seed_program_tree`, packages P3/Q2a).
    "h0p": {"name": "h0p", "tree": "h0p", "programs": True, "hooks": True, "visibility_arm": "none"},
    "h0p-nohooks": {"name": "h0p-nohooks", "tree": "h0p", "programs": True, "hooks": False, "visibility_arm": "none"},
    "h0p-unbounded": {"name": "h0p-unbounded", "tree": "h0p", "programs": True, "hooks": True,
                      "program_locality": "unbounded", "visibility_arm": "none"},
}
# Stage A: A3 screening (stock), A4 DEV reference runs (h0, h0p, h0p-unbounded), A5 LID pilot (all four). Stage A':
# A'3 DEV reference runs on the new epoch (`dev-reference-v2`: h0p r = 2, h0p-nohooks r = 1, h0 r = 1).
ARM_PRESETS: Mapping[str, tuple[Mapping[str, Any], ...]] = {
    **{name: (arm,) for name, arm in _BASE_ARMS.items()},
    "screening": (_BASE_ARMS["stock"],),
    "dev-reference": (_BASE_ARMS["h0"], _BASE_ARMS["h0p"], _BASE_ARMS["h0p-unbounded"]),
    "dev-reference-v2": ({**_BASE_ARMS["h0p"], "replicates": 2}, {**_BASE_ARMS["h0p-nohooks"], "replicates": 1},
                         {**_BASE_ARMS["h0"], "replicates": 1}),
    "lid-pilot": (_BASE_ARMS["stock"], _BASE_ARMS["h0"], _BASE_ARMS["h0p"], _BASE_ARMS["h0p-unbounded"]),
}


def load_arms(preset_or_path: str) -> list[dict[str, Any]]:
    """Arms from a preset name (`ARM_PRESETS`) or a JSON file (`{"arms": [...]}` or a list)."""
    if preset_or_path in ARM_PRESETS:
        return [dict(a) for a in ARM_PRESETS[preset_or_path]]
    p = Path(preset_or_path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalSpecError(f"arms {preset_or_path!r}: not a preset ({sorted(ARM_PRESETS)}) or a readable JSON file: {exc}") from None
    arms = doc.get("arms") if isinstance(doc, Mapping) else doc
    if not isinstance(arms, list):
        raise EvalSpecError(f"arms file {p}: expected {{\"arms\": [...]}} or a list")
    return [dict(a) for a in arms]


def _dev_composition(bundle: Path) -> tuple[str, ...]:
    """Constituents of a DEV composed bundle (DEV bundles may be read; held-out ones never are)."""
    meta = bundle / "task_meta.json"
    if not meta.is_file():
        return ()
    comp = ((json.loads(meta.read_text(encoding="utf-8")).get("validation_summary") or {}).get("composition") or {})
    return tuple(str(c) for c in comp.get("constituents") or ())


def build_spec(*, task_ids: Sequence[str] | None, source: str, manifests: Sequence[Path], pool_manifests: Sequence[Path],
               task_roots: Sequence[Path], arms: Sequence[Mapping[str, Any]], purpose: str, replicates: int, seed: int,
               splits: Sequence[str] = (), panels: Sequence[str] = (), kinds: Sequence[str] = (),
               confirmatory: bool = False, analysis_code_sha256: str | None = None, eval_id: str | None = None,
               exposure_log: str | None = None, limit: int | None = None,
               probe_mode: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """A spec from manifest rows (`source="manifests"`), pool rows (`"pool"`) or an explicit id list (`"tasks"`),
    filtered by split, panel and kind. Bundles are located under `task_roots` by a pool row's `bundle_relpath` (the
    extracted pool archive), else by directory name; only DEV bundles are read (a composed bundle's constituents).
    VAULT rows never enter a spec; `probe_only` panel rows only a probe spec (`probe_mode`). Returns `(spec, report)`;
    the report names skipped tasks with reasons (ids and counts only)."""
    from .user_manifest import load_split_index

    index = load_split_index(manifests) if manifests else None
    pool: dict[str, PoolRow] = {}
    for pm in pool_manifests:
        pool.update(load_pool_manifest(pm))
    if source == "tasks":
        ids = list(dict.fromkeys(task_ids or ()))
        if not ids:
            raise EvalSpecError("--from tasks needs task ids (--task or --tasks-file)")
    elif source == "pool":
        ids = sorted(pool)
    elif source == "manifests":
        if index is None:
            raise EvalSpecError("--from manifests needs split manifests")
        ids = sorted(index.infos)
    else:
        raise EvalSpecError(f"unknown source {source!r}")
    skipped: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    for tid in ids:
        info = index.get(tid) if index is not None else None
        prow = pool.get(tid)
        if info is None and prow is None:
            skipped[tid] = "not listed"
            continue
        split = info.split if info is not None else prow.split  # type: ignore[union-attr]
        if split == SplitKind.VAULT or split not in EVAL_SPLITS:
            skipped[tid] = f"{split.value} is never evaluated"
            continue
        group = info.group_id if info is not None else prow.group_id  # type: ignore[union-attr]
        panel = prow.panel if prow is not None else None
        if panel == PROBE_ONLY_PANEL and not probe_mode:
            skipped[tid] = "probe-only panel (measured by probe mode only)"
            continue
        rels = [prow.bundle_relpath] if prow is not None and prow.bundle_relpath else []
        bundle = next((Path(r) / rel for r in task_roots for rel in (*rels, tid) if (Path(r) / rel).is_dir()), None)
        if bundle is None:
            skipped[tid] = "no bundle under the task roots"
            continue
        cons = prow.constituents if prow is not None and prow.constituents else (
            _dev_composition(bundle) if split == SplitKind.DEV else ())
        kind = (prow.kind if prow is not None and prow.kind else None) or ("single" if not cons else f"composite{len(cons)}")
        if splits and split.value not in splits:
            continue
        if panels and str(panel) not in panels:
            continue
        if kinds and kind not in kinds:
            continue
        rows.append({"task_id": tid, "bundle": str(bundle.resolve()), "split": split.value, "group_id": group,
                     "panel": panel, "kind": kind, "constituents": list(cons), "purpose": purpose})
    if limit:
        rows = rows[: int(limit)]
    spec: dict[str, Any] = {"schema": SPEC_SCHEMA, "purpose": purpose, "confirmatory": bool(confirmatory),
                            "analysis_code_sha256": analysis_code_sha256, "seed": int(seed), "replicates": int(replicates),
                            "tasks": rows, "arms": [dict(a) for a in arms],
                            "built_by": {"source": source, "manifests": [str(p) for p in manifests],
                                         "pool_manifests": [str(p) for p in pool_manifests],
                                         "filters": {"split": list(splits), "panel": list(panels), "kind": list(kinds)}}}
    if eval_id:
        spec["eval_id"] = eval_id
    if exposure_log:
        spec["exposure_log"] = exposure_log
    from collections import Counter

    report = {"tasks": len(rows), "by_split": dict(Counter(r["split"] for r in rows)),
              "by_kind": dict(Counter(r["kind"] for r in rows)), "skipped": dict(sorted(skipped.items()))}
    return spec, report
