"""Program probe mode (`evoh eval probe`): C11 programs as deterministic roots on fixed inputs from every task (C2-P).

Condition 2 of the LID hypothesis (sub-calls stay reliable on new inputs) is measured here independently of whether an
executor chooses to call a program (`work/evoh-b/lid-eval/pre-stage-b-plan.md` §1, package Q3). The kernel derives
inputs from each task once, then runs each program through the real `ProgramRuntime` (Bubblewrap sandbox, broker,
oracle gating) with the stream's `program_sub` model, in each locality (`context["locality"]`) and replicate (fresh
sub-calls each), against a private copy of the task's start state. Every sub-call and its checks are recorded.

Inputs (kernel-derived, deterministic, written once per task and source under `OUT/private/inputs/`):

- `hidden_log` (measurement-only; never shown to any executor): the task's hidden reference tests run on its start
  state inside the kernel sandbox (`tasks.evaluate_hidden_reference_tests`, the stream's own hidden evaluation); the
  full Maven/Surefire output is kept privately. A composite's log holds every constituent's failures.
- `public_probe` (realism subset): the Sol reproduction probes written from the brief (`symptom_probe.write_probes`, the
  stream's candidate-independent probe writer, role `probe_writer`) and run on the start state; a DEV task's suite
  cached by a stream (`<stream>/cit/<task>/suite.json`, same start fingerprint) is reused without a model call. Up to
  `caps.triage_logs` reproducing readings' failing logs are used.

From the logs (`programs.parse_build_log`, the kernel's triage parse; records in log order, deduplicated by key) and,
for the fix targets, the task's reference fix:

| program | input | slots per task and source |
|---|---|---|
| `triage_build_log` | `{log_text, use_lm: true}`; a log longer than the program's `max_input_chars` is passed as `log_path` (the same text in the private workspace copy) | hidden_log 1; public_probe `caps.triage_logs` (2) |
| `decode_diagnostic` | `{message, use_lm: true}`: one failure record's own log lines (distinct texts), cut at a line to the program's input limit | `caps.decode_messages` (4) |
| `locate_entry_points` | `{class_name, method_name: "name(param types)", same_change: true}` from two derivations (`locate_input_source`): `fix_target`, the methods the reference fix touches in the start state (measurement-only: a correct edit at the finish hook; a composite's per constituent, from its own fix; the validated target method first, then hunk order; the labeller's own reading, `lid_label.touched_declarations`, so derivation and labelling agree; constructors and methods of anonymous classes skipped), and `rule_top`, the triage rule's top-ranked fault-site candidate per distinct failure record (`programs.fault_site_candidates`' first option, ranked as the triage oracle ranks it on the tree triage runs on: production frames, then methods the failing test code calls) | hidden_log `caps.locate_fix_targets` (2) per constituent, then `caps.locate_rule_top` (default 0: off, science review M3; a spec may enable it); public_probe `caps.locate_rule_top` |
| `profile_hotspots` | `{profile_path, use_lm: true}`: profile recordings (`*.jfr`) of the start state | hidden_log `caps.profiles` (1); public_probe none |

When a task has more records than slots, the slots are spread evenly over the records in log order (constituents of
a composite are grouped by test class in the log, so a spread reaches each of them). A slot without an input is a
`skipped` row with a content-free reason (also: not a Maven task, no reference fix, no profile recording, no
reproducing probe). Every input records where it came from (`input_origin`: `log`, `failure_record`, `fix_target`,
`rule_top`, `profile_recording`).

Workspaces: triage reads the failing test methods its log names from the workspace's test roots (Q1's
`failing_tests` context), so it runs on the input source's test tree (`test_sources`): the start state with the hidden
reference tests applied as the hidden run applied them (`hidden`), or with the probe suite placed (`public_probe`).
Every other program runs on the start state, as an executor's workspace would be. Test trees are measurement-only: a
probe directory is private and no executor exists in probe mode; sub-call prompts holding hidden test code stay in the
private record. `replicates_by_program` gives a program its own replicate count, on every task or (`replicates_scope:
composite_clusters`) on the composites and their constituents only (the spec builder's default: triage at 4 there).

Timeouts: a unit runs with the program's declared `timeout_s` times its locality's factor, `bounded_timeout_factor` or
`unbounded_timeout_factor` (both 3 by default and written out by the spec builder, so both localities get the same
generous deadline: pre-Stage-B decision 3, deadline refusals must not confound LID-5). The factor sets the program's
wall limit, the sub-call deadline and the per-call timeout. A spec without `bounded_timeout_factor` (written before
the field existed) keeps its recorded behaviour, factor 1 for bounded units. Rows record the unit's `timeout_s` and the
sub-calls the broker refused undispatched past that deadline (`subcalls_refused_deadline`).

Critical properties (tests in `tests/test_lid_probe.py` fail without the guard):

- **P1 custody and exposure, exactly as `evoh eval`** (`frozen_eval`): routing fails closed; VAULT never; HOLDOUT, the
  confirmatory panel and evaluation-only DEV tasks only for a confirmatory spec with the frozen analysis hash;
  pilot-development DEV composites (`cg_role: pilot_development`) only under purpose pilot or reference; every
  unit of a non-DEV, evaluation-only or pilot-development task is an exposure row (fsynced) before it runs (its
  derivation included); the
  output directory is always private (outside the repository and every git work tree, or in a persistent private
  directory of one, `frozen_eval.persistent_private_dir_ok`; never under a task root),
  because it holds hidden-test logs and model answers; PROSPECTIVE bundles never lie in a git work tree.
- **P2 no learning, no state change.** Nothing learns; a state-version program source is read from a private copy and
  verified byte-identical before and after (`StateVersionModified`).
- **P3 reproducible logged schedule.** Every unit is fixed by the spec before anything runs (slots are declared caps,
  not counts of held-out content) and written to `schedule.jsonl` in a seeded task-major order (tasks shuffled; within
  a task, blocks of (source, program, slot, replicate) shuffled; localities shuffled within a block); a resume verifies
  it. A task's inputs are derived once and reused by every replicate and locality (and on resume).
- **P4 infrastructure is missing, never 0.** A derivation that fails (hidden run inconclusive, Maven or sandbox
  failure), a sandbox worker failure or a sub-call transport failure is `infra_error`; an unavailable sandbox, a
  provider-credential failure and a stop request leave the unit pending and stop the run.
- **P5 spend.** The spend guard is consulted before every unit, every derivation, every Sol probe-writer call and every
  sub-call; a refused sub-call makes its unit `spend_capped` (its partial result discarded) and stops the run; a rerun
  resumes. A free-disk preflight (`[runtime] min_free_disk_gb`) runs before every unit.
- **P6 content-free rows.** `probe_runs.jsonl` rows have exactly `PROBE_ROW_FIELDS`: ids, counts, labels and booleans,
  sub-call checks reduced to `PROBE_CHECK_KEYS`. Program outputs, items, model answers, rule answers, test ids, inputs
  and logs stay in the private record (`private_record`), for analysis-time labelling only.

Outputs: `probe_runs.jsonl` (`evoh.probe_run/v1`, one row per unit attempt; the last row per `unit_key` is the unit's
state), `schedule.jsonl`, `derivations.jsonl` (content-free), `probe.json` (identity, digests, totals; never outcomes),
`summary.md` (counts and costs only; no accuracy), `private/` (0700).
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import random
import re
import socket
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .config import ModelRef, ResolvedConfig
from .ledger import BudgetExceededError, SpendCapReached
from .records import SplitKind
from . import frozen_eval as FE
from .frozen_eval import (
    EvalSpecError,
    EvalTask,
    ExposureLog,
    ExposureRequest,
    StateVersionModified,
    TreeSource,
    _atomic_write_json,
    _digest,
    _flock,
    _now_iso,
    _rmtree,
    _slug,
    append_jsonl_durable,
    read_jsonl,
)

PROBE_SPEC_SCHEMA = "evoh.probe_spec/v1"
PROBE_RUN_SCHEMA = "evoh.probe_run/v1"
PROBE_SCHEDULE_SCHEMA = "evoh.probe_schedule/v1"
PROBE_RECORD_SCHEMA = "evoh.probe_record/v1"
PROBE_DERIVATION_SCHEMA = "evoh.probe_derivation/v1"
PROBE_PRIVATE_SCHEMA = "evoh.probe_private/v1"
PROBE_DESIGN = "task-major-randomized-blocks"

INPUT_SOURCES = ("hidden_log", "public_probe")
TRIAGE, DECODE, LOCATE, PROFILE = "triage_build_log", "decode_diagnostic", "locate_entry_points", "profile_hotspots"
PROBE_PROGRAMS = (TRIAGE, DECODE, LOCATE, PROFILE)  # the programs whose inputs the kernel derives
# `locate_fix_targets` is per constituent (a single task has one), hidden_log only; `locate_rule_top` is per task and
# off by default (science review M3: when the rule's candidate is not a fault site, "does it need the same change as
# the target" has no meaningful truth; a spec may still enable it, and rows record `locate_input_source`).
DEFAULT_CAPS: Mapping[str, int] = {"triage_logs": 2, "decode_messages": 4, "locate_fix_targets": 2, "locate_rule_top": 0,
                                   "profiles": 1}
MAX_CAP = 20
DEFAULT_REPLICATES = 2
# The Stage A' design: triage at r = 4 on the composites and their constituents (the spec builder's default).
DEFAULT_REPLICATES_BY_PROGRAM: Mapping[str, int] = {TRIAGE: 4}
DEFAULT_HIDDEN_TIMEOUT_S = 900
# Unbounded units run with the program's declared `timeout_s` times this factor (science review H4: whole-file prompts
# take longer, and a sub-call past the program's deadline is refused undispatched). Declared in the spec; rows record
# each unit's `timeout_s`.
DEFAULT_UNBOUNDED_TIMEOUT_FACTOR = 3
# Bounded units get the same generous deadline (decision 3): the spec builder writes this factor. A spec without the field
# predates it and keeps its recorded behaviour on resume (`LEGACY_BOUNDED_TIMEOUT_FACTOR`).
DEFAULT_BOUNDED_TIMEOUT_FACTOR = 3
LEGACY_BOUNDED_TIMEOUT_FACTOR = 1
MAX_TIMEOUT_FACTOR = 10
# Content-free counts Q1's triage program reports in its output; row fields of triage units (null otherwise).
TRIAGE_COUNT_FIELDS = ("records_total", "records_asked", "omitted_failures", "test_classes_total", "test_classes_asked")
# The broker's refusal of a sub-call past the program's declared wall-time limit (`rlm_runtime.GatewaySubCallBridge`).
DEADLINE_REFUSAL = "the declared wall-time limit has passed"
DEFAULT_PROBE_ATTEMPTS = 1  # Sol probe-writer attempts per task (`write_probes`); each attempt is a paid session
PROBE_STATUSES = ("completed", "abstained", "infra_error", "skipped", "refused", "spend_capped")
TERMINAL_STATUSES = frozenset({"completed", "abstained", "infra_error", "skipped", "refused"})
PROGRAM_OUTCOMES = ("accepted", "abstained", "oracle_rejected", "failed")
# The two locate-input derivations (`locate_input_source`): the methods the reference fix touches (measurement-only:
# a correct edit at the finish hook) and the triage rule's top-ranked fault-site candidate of a failure record.
LOCATE_FIX_TARGET, LOCATE_RULE_TOP = "fix_target", "rule_top"
LOCATE_INPUT_SOURCES = (LOCATE_FIX_TARGET, LOCATE_RULE_TOP)
# Where an input came from (`input_origin`): the whole log (triage), one failure record (decode), a locate derivation
# (`fix_target` | `rule_top`), a profile recording.
ORIGIN_LOG, ORIGIN_RECORD, ORIGIN_PROFILE = "log", "failure_record", "profile_recording"
# Programs that run on the input source's test tree (`test_sources`): triage reads the failing test methods its log
# names from the workspace's test roots (Q1's `failing_tests` context), so it runs on the start state with the hidden
# reference tests applied (hidden_log) or with the probe suite applied (public_probe). Every other program runs on the
# start state, as an executor's workspace would be.
TEST_TREE_PROGRAMS = frozenset({TRIAGE})
TEST_SOURCES = {"hidden_log": "hidden", "public_probe": "public_probe"}
REPLICATE_SCOPES = ("all", "composite_clusters")  # where `replicates_by_program` applies
MAX_REPLICATES = 10
# A probe row keeps a sub-call check as an executor-run row does (`frozen_eval.SUBCALL_CHECK_KEYS`, which carries Q1's
# `semantic` / `semantic_kind`): never the item, the ground truth, the model's or the rule's answer, the test id, the
# target or the input digest. Row `checks` are the private record's `result.subcall_checks` (the mappings among them)
# reduced in the same order, so `lid_eval.check_ids` gives both the same ids.
PROBE_CHECK_KEYS = FE.SUBCALL_CHECK_KEYS
# `evoh.probe_run/v1`: every row has exactly these fields (checked on write). Ids, labels, counts and booleans only.
PROBE_ROW_FIELDS = (
    # the unit and its place in the schedule
    "schema", "eval_id", "purpose", "unit_key", "schedule_index", "block_index", "position_in_block", "propensity",
    "task_id", "group_id", "lineage_group_ids", "split", "panel", "kind", "constituents", "evaluation_only",
    "pilot_development", "cg_role",
    "program", "program_hash", "program_source", "tree_id", "tree_fingerprint",
    "locality", "timeout_s", "input_source", "input_index", "input_form", "input_origin", "locate_input_source",
    "input_chars", "test_sources", "replicate", "attempt", "run_id",
    # status and the program's outcome (P4: infra_error is missing, never 0)
    "status", "status_detail", "program_outcome", "accepted", "abstained", "oracle_verified", "oracle_kind",
    # sub-calls (from the host broker) and their checks
    "subcalls_dispatched", "subcalls_answered", "subcalls_refused", "subcalls_refused_deadline", "checks",
    "checks_linked", "checks_semantic",
    # triage units only (null otherwise): what Q1's triage reports it saw and asked about
    *TRIAGE_COUNT_FIELDS,
    "sub_call_model", "cost_usd", "cost_unknown_calls", "wall_s", "limit_violations",
    # where the content lives, and provenance
    "private_record", "infra_epoch", "started_at", "finished_at", "recorded_at",
)
OPERATIONAL_SPEC_KEYS = FE.OPERATIONAL_SPEC_KEYS
_SYNTHETIC_METHOD = re.compile(r"^(lambda\$|access\$|<)")
_ANONYMOUS_CLASS = re.compile(r"\$\d+(\$|$)")
_PROFILE_SUFFIXES = (".jfr",)
_PROFILE_SKIP_DIRS = frozenset({".git", "target", "src", "node_modules", ".evoh", ".opencode", "build"})


# ── spec ─────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ProbeSpec:
    eval_id: str
    purpose: str
    confirmatory: bool
    analysis_code_sha256: str | None
    seed: int
    replicates: int
    tasks: tuple[EvalTask, ...]
    programs: tuple[str, ...]
    program_source: TreeSource
    localities: tuple[str, ...]
    input_sources: tuple[str, ...]
    caps: Mapping[str, int]
    digest: str
    cache_roots: tuple[Path, ...] = ()
    probe_attempts: int = DEFAULT_PROBE_ATTEMPTS
    hidden_timeout_s: int = DEFAULT_HIDDEN_TIMEOUT_S
    replicates_by_program: Mapping[str, int] = field(default_factory=dict)  # program -> replicates (override)
    replicates_scope: str = "all"  # "all" | "composite_clusters" (composites and their constituents)
    unbounded_timeout_factor: float = DEFAULT_UNBOUNDED_TIMEOUT_FACTOR
    bounded_timeout_factor: float = LEGACY_BOUNDED_TIMEOUT_FACTOR  # the spec's value; absent: 1 (written before the field)
    cap_usd: float | None = None
    margin_usd: float | None = None
    parallel: int | None = None
    exposure_log: Path | None = None
    manifests: tuple[Path, ...] = ()
    pool_manifests: tuple[Path, ...] | None = None
    heldout_exposure: tuple[Path, ...] = ()
    source: Path | None = None

    def locate_layout(self, source: str, constituents: int = 1) -> list[str]:
        """The declared locate slots of a task, in slot order, as their `locate_input_source`: on hidden_log
        `caps.locate_fix_targets` per constituent (constituent `j` at `[j * cap, (j + 1) * cap)`), then
        `caps.locate_rule_top`; on public_probe the rule's only (a fix target does not depend on the log)."""
        fix = int(self.caps["locate_fix_targets"]) * max(1, int(constituents)) if source == "hidden_log" else 0
        return [LOCATE_FIX_TARGET] * fix + [LOCATE_RULE_TOP] * int(self.caps["locate_rule_top"])

    def slots(self, source: str, program: str, constituents: int = 1) -> int:
        """Declared input slots of a task with `constituents` constituents for (source, program): fixed by the spec and
        the task's declared composition before anything runs (P3)."""
        if program == TRIAGE:
            return 1 if source == "hidden_log" else int(self.caps["triage_logs"])
        if program == DECODE:
            return int(self.caps["decode_messages"])
        if program == LOCATE:
            return len(self.locate_layout(source, constituents))
        return int(self.caps["profiles"]) if source == "hidden_log" else 0

    def timeout_s(self, declared: float, locality: str) -> float:
        """A unit's wall-time limit: the program's declared `timeout_s` times its locality's factor
        (`unbounded_timeout_factor` or `bounded_timeout_factor`)."""
        factor = self.unbounded_timeout_factor if locality == "unbounded" else self.bounded_timeout_factor
        return float(declared) * float(factor)

    def replicates_for(self, program: str, *, in_cluster: bool) -> int:
        """A program's replicates: its `replicates_by_program` override where the scope applies (every task, or the
        composite clusters: composites and their constituents), else `replicates`."""
        n = self.replicates_by_program.get(program)
        if n is not None and (self.replicates_scope == "all" or in_cluster):
            return int(n)
        return int(self.replicates)


def constituent_count(task: EvalTask) -> int:
    """A task's declared constituents (its manifest row's `constituents`; a single task has one)."""
    return max(1, len(task.constituents))


def _parse_program_source(raw: Any, base: Path, errs: list[str]) -> TreeSource:
    if raw in (None, "seed", "h0p"):
        return TreeSource(kind="h0p")
    if isinstance(raw, Mapping):
        return FE._parse_tree(raw, base, errs, "program_source")
    errs.append(f"program_source must be 'seed' or a state version / tree file ({{\"state\": ...}} or {{\"file\": ...}}), "
                f"got {raw!r}")
    return TreeSource(kind="h0p")


def _names(raw: Any, allowed: Sequence[str], default: Sequence[str], key: str, errs: list[str]) -> tuple[str, ...]:
    if raw is None:
        return tuple(default)
    if not isinstance(raw, list) or not raw or not all(isinstance(x, str) for x in raw):
        errs.append(f"{key} must be a non-empty list of names from {list(allowed)}")
        return tuple(default)
    bad = sorted(set(raw) - set(allowed))
    if bad:
        errs.append(f"{key}: unknown {bad} (known: {list(allowed)})")
    if len(set(raw)) != len(raw):
        errs.append(f"{key}: duplicates")
    return tuple(dict.fromkeys(x for x in raw if x in allowed))


def parse_probe_spec(doc: Mapping[str, Any], *, base_dir: Path, source: Path | None = None) -> ProbeSpec:
    """Validate an `evoh.probe_spec/v1` document (pure: no file is read). Raises `EvalSpecError` listing every problem.

    Tasks are `evoh eval` task rows; `programs` default the four probe programs; `program_source` is `seed` (H0p's seed
    programs, `core.programs.seed_program_tree`) or a state version / tree file as eval arms take them; `localities`
    default both; `input_sources` default `["hidden_log"]`; `replicates` default 2; `caps` override `DEFAULT_CAPS`."""
    errs: list[str] = []
    if not isinstance(doc, Mapping):
        raise EvalSpecError("the probe spec is not a JSON object")
    if doc.get("schema") != PROBE_SPEC_SCHEMA:
        errs.append(f"schema must be {PROBE_SPEC_SCHEMA!r}, got {doc.get('schema')!r}")
    known = {"schema", "eval_id", "purpose", "confirmatory", "analysis_code_sha256", "seed", "replicates", "tasks",
             "programs", "program_source", "localities", "input_sources", "caps", "public_probe", "hidden_timeout_s",
             "replicates_by_program", "replicates_scope", "unbounded_timeout_factor", "bounded_timeout_factor",
             "cap_usd", "margin_usd", "parallel", "exposure_log", "manifests", "pool_manifests", "heldout_exposure",
             "note", "built_by"}
    for key in sorted(set(doc) - known):
        errs.append(f"unknown probe spec field {key!r}")
    base = Path(base_dir)
    purpose = str(doc.get("purpose") or "")
    if purpose not in FE.PURPOSES:
        errs.append(f"purpose must be one of {list(FE.PURPOSES)}, got {purpose!r}")
    confirmatory = doc.get("confirmatory", False)
    if not isinstance(confirmatory, bool):
        errs.append("confirmatory must be true or false")
        confirmatory = False
    code_hash = doc.get("analysis_code_sha256")
    if code_hash is not None and not (isinstance(code_hash, str) and FE._SHA256_RE.fullmatch(code_hash)):
        errs.append("analysis_code_sha256 must be 64 lowercase hex characters")
        code_hash = None
    if (purpose == "confirmatory") != bool(confirmatory):
        errs.append("purpose 'confirmatory' and confirmatory: true go together")
    if confirmatory and not code_hash:
        errs.append("a confirmatory probe evaluation needs analysis_code_sha256 (the recorded hash of the analysis code)")
    seed, reps = doc.get("seed", 0), doc.get("replicates", DEFAULT_REPLICATES)
    if isinstance(seed, bool) or not isinstance(seed, int):
        errs.append("seed must be an integer")
        seed = 0
    if isinstance(reps, bool) or not isinstance(reps, int) or reps < 1:
        errs.append("replicates must be an integer >= 1")
        reps = DEFAULT_REPLICATES
    tasks = [t for i, raw in enumerate(doc.get("tasks") or ()) if (t := FE._parse_task(raw, base, errs, i)) is not None]
    if not doc.get("tasks"):
        errs.append("tasks: at least one task is required")
    ids = [t.task_id for t in tasks]
    dups = sorted({x for x in ids if ids.count(x) > 1})
    if dups:
        errs.append(f"duplicate task ids: {dups}")
    programs = _names(doc.get("programs"), PROBE_PROGRAMS, PROBE_PROGRAMS, "programs", errs)
    localities = _names(doc.get("localities"), FE.PROGRAM_LOCALITIES, FE.PROGRAM_LOCALITIES, "localities", errs)
    sources = _names(doc.get("input_sources"), INPUT_SOURCES, ("hidden_log",), "input_sources", errs)
    tree = _parse_program_source(doc.get("program_source"), base, errs)
    caps = dict(DEFAULT_CAPS)
    raw_caps = doc.get("caps") or {}
    if not isinstance(raw_caps, Mapping):
        errs.append("caps must be an object")
        raw_caps = {}
    for k, v in raw_caps.items():
        if k not in DEFAULT_CAPS:
            errs.append(f"caps: unknown key {k!r} (known: {sorted(DEFAULT_CAPS)})")
        elif isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_CAP:
            errs.append(f"caps.{k} must be an integer in 0..{MAX_CAP}")
        else:
            caps[k] = int(v)
    pp = doc.get("public_probe") or {}
    if not isinstance(pp, Mapping) or set(pp) - {"cache_roots", "attempts"}:
        errs.append("public_probe may only set cache_roots and attempts")
        pp = {}
    roots = pp.get("cache_roots") or []
    if not isinstance(roots, list) or not all(isinstance(r, str) and r for r in roots):
        errs.append("public_probe.cache_roots must be a list of paths")
        roots = []
    attempts = pp.get("attempts", DEFAULT_PROBE_ATTEMPTS)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= 3:
        errs.append("public_probe.attempts must be 1, 2 or 3")
        attempts = DEFAULT_PROBE_ATTEMPTS
    hidden_timeout = doc.get("hidden_timeout_s", DEFAULT_HIDDEN_TIMEOUT_S)
    if isinstance(hidden_timeout, bool) or not isinstance(hidden_timeout, int) or hidden_timeout < 60:
        errs.append("hidden_timeout_s must be an integer >= 60")
        hidden_timeout = DEFAULT_HIDDEN_TIMEOUT_S
    by_program = doc.get("replicates_by_program") or {}
    if not isinstance(by_program, Mapping):
        errs.append("replicates_by_program must be an object {program: replicates}")
        by_program = {}
    for p, n in by_program.items():
        if p not in programs:
            errs.append(f"replicates_by_program: {p!r} is not one of this spec's programs {list(programs)}")
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_REPLICATES:
            errs.append(f"replicates_by_program.{p} must be an integer in 1..{MAX_REPLICATES}")
    scope = doc.get("replicates_scope", "all")
    if scope not in REPLICATE_SCOPES:
        errs.append(f"replicates_scope must be one of {list(REPLICATE_SCOPES)}, got {scope!r}")
        scope = "all"
    factors: dict[str, float] = {}
    for key, absent in (("unbounded_timeout_factor", DEFAULT_UNBOUNDED_TIMEOUT_FACTOR),
                        ("bounded_timeout_factor", LEGACY_BOUNDED_TIMEOUT_FACTOR)):
        value = doc.get(key, absent)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= MAX_TIMEOUT_FACTOR:
            errs.append(f"{key} must be a number in 1..{MAX_TIMEOUT_FACTOR}")
            value = absent
        factors[key] = float(value)
    for key in ("cap_usd", "margin_usd"):
        v = doc.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            errs.append(f"{key} must be a non-negative number")
    parallel = doc.get("parallel")
    if parallel is not None and (isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1):
        errs.append("parallel must be an integer >= 1")
    for key in ("manifests", "pool_manifests", "heldout_exposure"):
        v = doc.get(key)
        if v is not None and (not isinstance(v, list) or not all(isinstance(p, str) and p for p in v)):
            errs.append(f"{key} must be a list of paths")
    if doc.get("exposure_log") is not None and not (isinstance(doc["exposure_log"], str) and doc["exposure_log"]):
        errs.append("exposure_log must be a path")
    if errs:
        raise EvalSpecError("probe spec refused:\n- " + "\n- ".join(errs))
    digest = FE.spec_digest(doc)
    eval_id = str(doc.get("eval_id") or f"probe-{digest[:12]}")
    if not FE._NAME_RE.fullmatch(eval_id):
        raise EvalSpecError(f"probe spec refused:\n- eval_id {eval_id!r} must match {FE._NAME_RE.pattern}")
    pool = doc.get("pool_manifests")
    return ProbeSpec(
        eval_id=eval_id, purpose=purpose, confirmatory=bool(confirmatory), analysis_code_sha256=code_hash, seed=int(seed),
        replicates=int(reps), tasks=tuple(tasks), programs=programs, program_source=tree, localities=localities,
        input_sources=sources, caps=caps, digest=digest, cache_roots=tuple(FE._path(r, base) for r in roots),
        probe_attempts=int(attempts), hidden_timeout_s=int(hidden_timeout),
        replicates_by_program={str(p): int(n) for p, n in by_program.items()}, replicates_scope=str(scope),
        unbounded_timeout_factor=factors["unbounded_timeout_factor"],
        bounded_timeout_factor=factors["bounded_timeout_factor"],
        cap_usd=float(doc["cap_usd"]) if doc.get("cap_usd") is not None else None,
        margin_usd=float(doc["margin_usd"]) if doc.get("margin_usd") is not None else None,
        parallel=int(parallel) if parallel is not None else None,
        exposure_log=FE._path(doc["exposure_log"], base) if doc.get("exposure_log") else None,
        manifests=tuple(FE._path(p, base) for p in doc.get("manifests") or ()),
        pool_manifests=None if pool is None else tuple(FE._path(p, base) for p in pool),
        heldout_exposure=tuple(FE._path(p, base) for p in doc.get("heldout_exposure") or ()), source=source,
    )


def load_probe_spec(path: Path) -> tuple[dict[str, Any], ProbeSpec]:
    p = Path(path).resolve()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalSpecError(f"cannot read the probe spec {p}: {exc}") from None
    return doc, parse_probe_spec(doc, base_dir=p.parent, source=p)


# ── schedule (P3) ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ProbeUnit:
    index: int
    task_id: str
    source: str
    program: str
    slot: int
    locality: str
    replicate: int
    block_index: int
    position_in_block: int
    propensity: float = 1.0  # complete design: every unit is run

    @property
    def key(self) -> str:
        return probe_unit_key(self.task_id, self.source, self.program, self.slot, self.locality, self.replicate)

    def to_row(self, *, eval_id: str, seed: int) -> dict[str, Any]:
        return {"schema": PROBE_SCHEDULE_SCHEMA, "eval_id": eval_id, "index": self.index, "unit_key": self.key,
                "task_id": self.task_id, "input_source": self.source, "program": self.program, "input_index": self.slot,
                "locality": self.locality, "replicate": self.replicate, "block_index": self.block_index,
                "position_in_block": self.position_in_block, "propensity": self.propensity, "design": PROBE_DESIGN,
                "seed": seed}


def probe_unit_key(task_id: str, source: str, program: str, slot: int, locality: str, replicate: int) -> str:
    return f"{task_id}|{source}|{program}|i{slot}|{locality}|r{replicate}"


def build_probe_schedule(task_ids: Sequence[str], *, sources: Sequence[str], programs: Sequence[str],
                         slots: Callable[[str, str, str], int], localities: Sequence[str], replicates: int,
                         seed: int, reps_for: Callable[[str, str], int] | None = None) -> list[ProbeUnit]:
    """The probe order, reproducible from the seed and the declared unit set (nothing derived from a task's content
    enters it: `slots(task, source, program)` are the spec's caps times the task's declared constituents).

    Task-major (a task's units run together, so one start-state copy and one derivation serve them): tasks in a seeded
    random order; within a task, blocks of (source, program, slot, replicate) in a seeded random order; the localities
    shuffled within each block, so the locality contrast meets the same input at nearly the same time. `reps_for(task,
    program)` overrides `replicates` (`replicates_by_program`); without overrides the schedule is the plain design."""
    tasks = sorted(set(task_ids))
    srcs, progs, locs = sorted(set(sources)), sorted(set(programs)), sorted(set(localities))
    reps = {(t, p): int(reps_for(t, p)) if reps_for is not None else int(replicates) for t in tasks for p in progs}
    key: dict[str, Any] = {"design": PROBE_DESIGN, "seed": int(seed), "tasks": tasks, "sources": srcs, "programs": progs,
                           "localities": locs, "replicates": int(replicates),
                           "slots": {f"{t}|{s}:{p}": int(slots(t, s, p)) for t in tasks for s in srcs for p in progs}}
    overrides = {f"{t}|{p}": n for (t, p), n in sorted(reps.items()) if n != int(replicates)}
    if overrides:
        key["replicates_by_task_program"] = overrides
    rng = random.Random(int(_digest(key)[:16], 16))
    order = list(tasks)
    rng.shuffle(order)
    out: list[ProbeUnit] = []
    block = 0
    for tid in order:
        blocks = [(s, p, i, r) for s in srcs for p in progs for i in range(int(slots(tid, s, p)))
                  for r in range(1, reps[(tid, p)] + 1)]
        rng.shuffle(blocks)
        for s, p, i, r in blocks:
            loc_order = list(locs)
            rng.shuffle(loc_order)
            for pos, loc in enumerate(loc_order):
                out.append(ProbeUnit(len(out), tid, s, p, i, loc, r, block, pos))
            block += 1
    return out


# ── input derivation ─────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ProbeInput:
    """One derived program input (private: `args` may carry held-out text)."""

    program: str
    index: int
    args: Mapping[str, Any]
    input_form: str  # "log_text" | "log_path" | "message" | "method" | "profile_path"
    input_chars: int
    files: Mapping[str, str] = field(default_factory=dict)  # workspace-relative path -> private file to place there
    meta: Mapping[str, Any] = field(default_factory=dict)  # record keys, log index, truncation (private)

    def to_dict(self) -> dict[str, Any]:
        return {"program": self.program, "index": self.index, "args": dict(self.args), "input_form": self.input_form,
                "input_chars": self.input_chars, "files": dict(self.files), "meta": dict(self.meta)}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ProbeInput":
        return cls(program=str(d["program"]), index=int(d["index"]), args=dict(d["args"]), input_form=str(d["input_form"]),
                   input_chars=int(d["input_chars"]), files=dict(d.get("files") or {}), meta=dict(d.get("meta") or {}))


@dataclass
class Derived:
    """A task's inputs for one source: what each program gets, or why it gets nothing (content-free reasons)."""

    task_id: str
    source: str
    status: str  # "ok" | "infra_error"
    detail: str | None = None
    inputs: dict[str, list[ProbeInput]] = field(default_factory=dict)
    unavailable: dict[str, str] = field(default_factory=dict)  # program -> why it has no input
    logs: list[str] = field(default_factory=list)  # private log paths
    cost_usd: float = 0.0
    wall_s: float = 0.0
    origin: str = ""  # hidden_log: "hidden_run"; public_probe: "cache" | "written"
    # public_probe: the probe suite's test sources (workspace-relative path -> private copy) of the triage test tree
    test_files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"schema": "evoh.probe_inputs/v1", "task_id": self.task_id, "source": self.source, "status": self.status,
                "detail": self.detail, "test_files": dict(self.test_files),
                "inputs": {p: [i.to_dict() for i in v] for p, v in self.inputs.items()},
                "unavailable": dict(self.unavailable), "logs": list(self.logs), "cost_usd": self.cost_usd,
                "wall_s": self.wall_s, "origin": self.origin}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Derived":
        return cls(task_id=str(d["task_id"]), source=str(d["source"]), status=str(d["status"]), detail=d.get("detail"),
                   inputs={p: [ProbeInput.from_dict(i) for i in v] for p, v in (d.get("inputs") or {}).items()},
                   unavailable=dict(d.get("unavailable") or {}), logs=list(d.get("logs") or ()),
                   cost_usd=float(d.get("cost_usd") or 0.0), wall_s=float(d.get("wall_s") or 0.0), origin=str(d.get("origin") or ""),
                   test_files=dict(d.get("test_files") or {}))

    def counts(self) -> dict[str, int]:
        return {p: len(v) for p, v in sorted(self.inputs.items())}

    def locate_counts(self) -> dict[str, int]:
        """Locate inputs per `locate_input_source` (content-free)."""
        got = Counter(str(i.meta.get("locate_input_source")) for i in self.inputs.get(LOCATE) or ())
        return {k: int(got.get(k, 0)) for k in LOCATE_INPUT_SOURCES}


def spread(n: int, cap: int) -> list[int]:
    """`cap` indices spread evenly over `range(n)` (all of them when `n <= cap`), in order."""
    if cap <= 0:
        return []
    if n <= cap:
        return list(range(n))
    return [(i * n) // cap for i in range(cap)]


def _record_text(lines: Sequence[str], rec: Any) -> str:
    return "\n".join(lines[max(0, rec.first_line - 1): rec.last_line]).strip("\n")


def _fit_lines(text: str, make_args: Callable[[str], Mapping[str, Any]], budget: int) -> tuple[dict[str, Any], bool]:
    """`make_args(text)` cut at line boundaries (then characters) until its JSON fits `budget` chars."""
    args = dict(make_args(text))
    if len(json.dumps(args, default=str)) <= budget:
        return args, False
    lines = text.splitlines()
    while len(lines) > 1:
        lines.pop()
        args = dict(make_args("\n".join(lines)))
        if len(json.dumps(args, default=str)) <= budget:
            return args, True
    cut = "\n".join(lines)
    while cut and len(json.dumps(dict(make_args(cut)), default=str)) > budget:
        cut = cut[: max(0, len(cut) - max(64, len(cut) // 8))]
    return dict(make_args(cut)), True


def _locatable(cls: str, method: str) -> tuple[str, str] | None:
    """A stack frame's or fault-site candidate's `(class, method)` as `locate_entry_points` takes them, or None when no
    named method declaration holds it (an accessor, an initializer, a constructor (`<init>` or the type's own name:
    locate needs a method), an anonymous class): a lambda body is its enclosing method (as the labeller's
    `lid_label.site_key` reads it). The class keeps its `$` nesting; `locate_class_name` gives the spelling to pass."""
    lam = re.fullmatch(r"lambda\$(.+?)\$\d+", method or "")
    if lam:
        method = lam.group(1)
    if not method or method in ("static", "new") or _SYNTHETIC_METHOD.match(method) or _ANONYMOUS_CLASS.search(cls) \
            or cls.endswith("$anon") or method == re.split(r"[.$]", cls)[-1]:  # `$anon`: no named owner
        return None
    return cls, method


_TYPE_DECL = re.compile(r"\b(class|interface|enum|record)\s+([\w$]+)[^;{}]*\{")  # as `lid_label.java_members` reads types


def locate_class_name(text: str, line: int, innermost: str) -> str:
    """The class name `locate_entry_points` resolves for the method declared at `line` of a Java source whose innermost
    enclosing named type is `innermost`: `pkg.Type` for a top-level type, the nesting chain `pkg.Outer$Inner` (the
    binary name) for a nested one. Falls back to `pkg.<innermost>` when the chain cannot be read."""
    from .programs import _mask_annotation_args, _mask_java, _match_close

    masked = _mask_annotation_args(_mask_java(text))
    enclosing: list[tuple[int, str]] = []
    for m in _TYPE_DECL.finditer(masked):
        start = m.end() - 1
        end = _match_close(masked, start, "{", "}")
        first, last = masked.count("\n", 0, m.start()) + 1, masked.count("\n", 0, end) + 1 if end >= 0 else 0
        if end >= 0 and first <= line <= last:
            enclosing.append((start, m.group(2)))
    chain = [name for _, name in sorted(enclosing)]  # outermost first (by where each body opens)
    pkg = _java_package(text)
    name = "$".join(chain) if chain and chain[-1] == innermost else innermost
    return f"{pkg}.{name}" if pkg else name


# ── locate inputs: the reference fix's methods and the triage rule's top candidates ──────────


@dataclass(frozen=True)
class LocateCandidate:
    """One `locate_entry_points` input: the class (`pkg.Type`), the method (`name(param types)` when its declaration is
    found, else `name`) and its derivation (`source`: `fix_target` | `rule_top`). Private: the failure record or the
    constituent it came from, and the declaration's pointer."""

    class_name: str
    method_name: str
    source: str
    record: str = ""
    constituent: str = ""
    pointer: str = ""
    via: str = ""  # rule_top: how the rule found it (`frame`, `line_call`, `body_call`, `hop`)


def method_signature(text: str, *, method: str, owner: str, line: int | None) -> str:
    """`name(T1, T2)` (erased simple parameter types, as `locate_entry_points` reads them) of the declaration of `method`
    in `owner` that contains `line`, else the plain `name`."""
    from .programs import _decl_param_types, java_method_declarations

    if line is None:
        return method
    best = None
    for d in java_method_declarations(text):
        end = d.end_line or d.name_line
        if d.name != method or not d.start_line <= line <= max(end, d.name_line) or (d.owner and d.owner != owner):
            continue
        if best is None or d.start_line > best.start_line:  # the innermost declaration holding the line
            best = d
    return f"{method}({', '.join(_decl_param_types(best.params))})" if best is not None else method


def _java_package(text: str) -> str:
    from .programs import _mask_java

    m = re.search(r"\bpackage\s+([\w.]+)\s*;", _mask_java(text))
    return m.group(1) if m else ""


def fix_target_candidates(patch_text: str, workspace: Path, *, constituent: str,
                          target: tuple[str, str, int | None] | None = None) -> list[LocateCandidate]:
    """One reference fix's touched methods as locate inputs (measurement-only: a correct edit at the finish hook):
    the validated target method first (`(path, method, line or None)`: a task's `validation_summary.target`, a
    composite's `target_methods` entry), then the labeller's own reading of the fix (`lid_label.touched_declarations`,
    hunk order), so derivation and labelling agree by construction. Constructors and methods of anonymous classes are
    not locate targets (`locate_entry_points` takes a named type's method). Distinct by (class, method)."""
    from . import lid_label as LL

    ws = Path(workspace)
    texts: dict[str, str | None] = {}

    def text_of(rel: str) -> str | None:
        if rel not in texts:
            f = ws / rel
            texts[rel] = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else None
        return texts[rel]

    touched = [(d.path, d.member) for d in LL.touched_declarations(patch_text, ws)]
    ordered: list[tuple[str, Any]] = []
    if target is not None:
        rel, name, line = target
        text = text_of(rel)
        named = [m for m in (LL.java_members(text) if text is not None else ()) if m.name == name and
                 (line is None or m.start <= line <= m.end)]
        hit = [m for m in named if (rel, m) in touched]
        ordered += [(rel, m) for m in (hit or named)[:1]]
    out: list[LocateCandidate] = []
    seen: set[tuple[str, str]] = set()
    for rel, m in ordered + touched:
        if m.constructor or not m.direct_owner:
            continue
        text = text_of(rel)
        cls = locate_class_name(text, m.name_line, m.owner) if text is not None else m.owner  # `pkg.Outer$Inner` if nested
        sig = f"{m.name}({', '.join(m.params)})"
        if (cls, sig) not in seen:
            seen.add((cls, sig))
            out.append(LocateCandidate(cls, sig, LOCATE_FIX_TARGET, constituent=constituent,
                                       pointer=f"{rel}:{m.name_line}"))
    return out


def task_fix_targets(bundle: Path, workspace: Path, *, task_id: str,
                     constituents: Sequence[str]) -> list[tuple[str, list[LocateCandidate], str | None]]:
    """Per constituent of a task (a single task: itself), `(constituent, fix targets, why none)` from its own reference
    fix: `hidden/reference_fix.patch` and `task_meta.json`'s `validation_summary.target`; a composite's
    `hidden/constituents/<id>/reference_fix.patch` and `composition.json`'s `target_methods`, in the task's
    `constituents` order (the composition's when the task row names none). Measurement-only (kernel-side)."""
    hidden = Path(bundle) / "hidden"
    comp_path = hidden / "composition.json"
    out: list[tuple[str, list[LocateCandidate], str | None]] = []
    if comp_path.is_file():
        comp = json.loads(comp_path.read_text(encoding="utf-8"))
        order = [str(c) for c in comp.get("constituents") or ()]
        targets = list(comp.get("target_methods") or ())
        for cid in (list(constituents) or order):
            fix = hidden / "constituents" / cid / "reference_fix.patch"
            if not fix.is_file():
                out.append((cid, [], "no reference fix of the constituent"))
                continue
            j = order.index(cid) if cid in order else -1
            raw = str(targets[j]) if 0 <= j < len(targets) else ""
            path, _, meth = raw.rpartition(":")
            found = fix_target_candidates(fix.read_text(encoding="utf-8", errors="replace"), workspace, constituent=cid,
                                          target=(path, meth, None) if path and meth else None)
            out.append((cid, found, None if found else "no method of the reference fix to locate"))
        return out
    fix = hidden / "reference_fix.patch"
    if not fix.is_file():
        return [(task_id, [], "no reference fix in the bundle")]
    meta_path = Path(bundle) / "task_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    t = (meta.get("validation_summary") or {}).get("target") or {}
    line = t.get("start_line") if isinstance(t.get("start_line"), int) else None
    target = (str(t["file"]), str(t["method"]), line) if t.get("file") and t.get("method") else None
    found = fix_target_candidates(fix.read_text(encoding="utf-8", errors="replace"), workspace, constituent=task_id,
                                  target=target)
    return [(task_id, found, None if found else "no method of the reference fix to locate")]


def rule_top_candidates(logs: Sequence[str], workspace: Path) -> list[LocateCandidate]:
    """Per test record (log order, deduplicated by key), the triage rule's top-ranked fault-site candidate as a locate
    input: `programs.fault_site_candidates`' first option, ranked as the triage oracle ranks it (the record's
    production frames, then the production methods its failing statements, its test method and their bodies call) on
    `workspace`, the tree triage runs on (the input source's test tree: the failing tests' code is read from it), with
    the production declaration index of its sources. A frame candidate keeps the parameter types of the declaration
    holding its line; a called method its own when its type declares no overload of it, else the plain name. A
    candidate with no named declaration (an anonymous class, an accessor, an initializer) gives none. Distinct by
    (class, method)."""
    from .programs import (MainDeclarationIndex, _decl_param_types, _java_package_paths, collect_java_sources,
                           failing_tests_context, fault_site_candidates, java_method_declarations, java_source_index,
                           parse_build_log)

    root = Path(workspace)
    index = java_source_index(root)
    packages = _java_package_paths(index)
    main = MainDeclarationIndex.build(collect_java_sources(root)[0])
    texts: dict[str, str] = {}
    out: list[LocateCandidate] = []
    records: set[str] = set()
    seen: set[tuple[str, str]] = set()
    for log in logs:
        tests = failing_tests_context(log, root, index=index)
        for rec in parse_build_log(log):
            if rec.kind != "test" or rec.key in records:
                continue
            records.add(rec.key)
            cands = fault_site_candidates(rec, index, packages, main, tests.get(rec.key))
            if not cands:
                continue
            top = cands[0]
            label, _, method = str(top["site"]).rpartition(".")
            named = _locatable(label, method)
            rel, _, line = str(top["pointer"]).rpartition(":")
            if named is None or not rel or not line.isdigit():
                continue
            owner, method = re.split(r"[.$]", named[0])[-1], named[1]
            if rel not in texts:
                texts[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")
            text = texts[rel]
            if top.get("via") == "frame":  # the frame's own line: the declaration holding it
                sig = method_signature(text, method=method, owner=owner, line=int(line))
            else:  # a called method (overloads collapsed by the rule): its types when it has no overload
                decls = [d for d in java_method_declarations(text) if d.name == method and d.owner in ("", owner)]
                sig = f"{method}({', '.join(_decl_param_types(decls[0].params))})" if len(decls) == 1 else method
            cls = locate_class_name(text, int(line), owner)  # the declaration's line: `pkg.Outer$Inner` if nested
            if (cls, sig) not in seen:
                seen.add((cls, sig))
                out.append(LocateCandidate(cls, sig, LOCATE_RULE_TOP, record=rec.key, pointer=str(top["pointer"]),
                                           via=str(top.get("via") or "")))
    return out


def _locate_input(index: int, c: LocateCandidate) -> ProbeInput:
    args = {"class_name": c.class_name, "method_name": c.method_name, "same_change": True}
    return ProbeInput(LOCATE, index, args, "method", len(c.class_name) + len(c.method_name),
                      meta={"origin": c.source, "locate_input_source": c.source, "record": c.record,
                            "constituent": c.constituent, "pointer": c.pointer, "via": c.via})


def derive_fix_targets(d: Derived, *, bundle: Path, workspace: Path, task_id: str, constituents: Sequence[str],
                       cap: int) -> None:
    """`fix_target` locate inputs at slots `[j * cap, (j + 1) * cap)` of constituent `j` (the first `cap` of each), for
    the task's declared constituents only (`constituent_count`: the slots are declared before anything runs)."""
    if cap <= 0:
        return
    why: list[str] = []
    per = task_fix_targets(bundle, workspace, task_id=task_id, constituents=constituents)
    for j, (_cid, found, reason) in enumerate(per[:max(1, len(constituents))]):
        for k, c in enumerate(found[:cap]):
            d.inputs.setdefault(LOCATE, []).append(_locate_input(j * cap + k, c))
        if reason or len(found) < cap:
            why.append(reason or "the reference fix touches fewer locatable methods than the declared slots")
    if why:
        d.unavailable[f"{LOCATE}:{LOCATE_FIX_TARGET}"] = "; ".join(sorted(set(why)))
    d.inputs.get(LOCATE, []).sort(key=lambda i: i.index)


def profile_artifacts(workspace: Path, *, max_depth: int = 3) -> list[str]:
    """Workspace-relative profile recordings (`*.jfr`) of the start state, sorted; build, source and VCS dirs skipped."""
    root = Path(workspace)
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(d for d in dirnames if d not in _PROFILE_SKIP_DIRS and len(rel_dir.parts) < max_depth)
        out += [(rel_dir / n).as_posix() for n in filenames if n.endswith(_PROFILE_SUFFIXES)]
    return sorted(out)


def derive_from_logs(*, task_id: str, source: str, logs: Sequence[Path], workspace: Path,
                     limits: Mapping[str, Any], programs: Sequence[str], slots: Callable[[str], int],
                     maven: bool = True, locate_offset: int = 0, test_tree: Path | None = None) -> Derived:
    """The program inputs of one task and source from its failing logs (deterministic; see the module docstring).

    `limits` maps a program to its `max_input_chars` (the args budget); `slots(program)` is the declared slot count
    (for locate: the `rule_top` slots, which start at slot `locate_offset`, after the fix targets). The rule's
    candidates are ranked on `test_tree` (the tree triage runs on; default `workspace`). Every input records its
    `origin`."""
    from .programs import parse_build_log

    d = Derived(task_id=task_id, source=source, status="ok", logs=[str(p) for p in logs])
    if not maven:
        for p in programs:
            d.unavailable[p] = "not a Maven task: probe inputs are derived from Maven/Surefire logs"
        return d
    texts = [Path(p).read_text(encoding="utf-8", errors="replace") for p in logs]
    records: list[tuple[int, Any]] = []
    seen: set[str] = set()
    with_records: list[int] = []
    for li, text in enumerate(texts):
        parsed = parse_build_log(text)
        if parsed:
            with_records.append(li)
        for rec in parsed:
            if rec.key not in seen:
                seen.add(rec.key)
                records.append((li, rec))
    if TRIAGE in programs:
        budget = int(limits[TRIAGE])
        for i in (with_records[k] for k in spread(len(with_records), slots(TRIAGE))):
            text = texts[i]
            args: dict[str, Any] = {"log_text": text, "use_lm": True}
            meta = {"log_index": i, "origin": ORIGIN_LOG}
            if len(json.dumps(args)) <= budget:
                d.inputs.setdefault(TRIAGE, []).append(ProbeInput(TRIAGE, len(d.inputs.get(TRIAGE, [])), args, "log_text",
                                                                  len(text), meta=meta))
            else:  # the same text, by path in the private workspace copy (the kernel loads it as an artifact)
                rel = f"evoh-probe-inputs/{source}-{i}.log"
                d.inputs.setdefault(TRIAGE, []).append(ProbeInput(TRIAGE, len(d.inputs.get(TRIAGE, [])),
                                                                  {"log_path": rel, "use_lm": True}, "log_path", len(text),
                                                                  files={rel: str(logs[i])}, meta=meta))
        if TRIAGE not in d.inputs:
            d.unavailable[TRIAGE] = "no failure record the kernel parses in the log"
    if DECODE in programs:
        budget = int(limits[DECODE])
        lines_of = [t.splitlines() for t in texts]
        msgs: list[tuple[str, str]] = []
        texts_seen: set[str] = set()
        for li, rec in records:
            msg = _record_text(lines_of[li], rec)
            if msg and msg not in texts_seen:
                texts_seen.add(msg)
                msgs.append((msg, rec.key))
        for j, i in enumerate(spread(len(msgs), slots(DECODE))):
            msg, key = msgs[i]
            args, cut = _fit_lines(msg, lambda m: {"message": m, "use_lm": True}, budget)
            d.inputs.setdefault(DECODE, []).append(ProbeInput(DECODE, j, args, "message", len(args["message"]),
                                                              meta={"record": key, "truncated": cut, "origin": ORIGIN_RECORD}))
        if DECODE not in d.inputs:
            d.unavailable[DECODE] = "no failure record in the log"
    if LOCATE in programs:
        found = rule_top_candidates(texts, Path(test_tree or workspace))
        for j, i in enumerate(spread(len(found), slots(LOCATE))):
            d.inputs.setdefault(LOCATE, []).append(_locate_input(locate_offset + j, found[i]))
        if not found:
            d.unavailable[f"{LOCATE}:{LOCATE_RULE_TOP}"] = "no failure record whose top-ranked fault site is a method"
    return d


def derive_profiles(d: Derived, workspace: Path, *, slots: int) -> None:
    """Profile inputs (hidden_log source only): the start state's profile recordings."""
    found = profile_artifacts(workspace)
    for j, i in enumerate(spread(len(found), slots)):
        d.inputs.setdefault(PROFILE, []).append(ProbeInput(PROFILE, j, {"profile_path": found[i], "use_lm": True},
                                                           "profile_path", 0, meta={"path": found[i],
                                                                                    "origin": ORIGIN_PROFILE}))
    if PROFILE not in d.inputs:
        d.unavailable[PROFILE] = "no profile recording in the start state"


# ── logs from the hidden tests and from public probes ────────────────────────────────────────


@dataclass(frozen=True)
class LogSet:
    """Failing logs of one task and source (private paths), or why there are none."""

    status: str  # "ok" | "none" | "infra_error"
    logs: tuple[Path, ...] = ()
    detail: str | None = None
    cost_usd: float = 0.0
    origin: str = ""
    # public_probe: the probe suite as `(workspace-relative path, private copy)`: the triage test tree's test sources
    test_files: tuple[tuple[str, Path], ...] = ()


@dataclass
class TaskCtx:
    task: EvalTask
    adapter: Any
    private_dir: Path  # OUT/private/inputs/<task>/<source>
    toolchain: Any
    timeout_s: int
    attempts: int
    cache_roots: tuple[Path, ...]
    guard: Callable[[str, str], None]
    proposer_factory: Callable[[Path], Any] | None
    caps: Mapping[str, int]


def hidden_log(ctx: TaskCtx) -> LogSet:
    """The hidden reference tests on the start state, in the kernel sandbox (the stream's hidden evaluation,
    `tasks.evaluate_hidden_reference_tests`); the full output is kept under `ctx.private_dir`."""
    from .records import SignalStatus
    from .tasks import evaluate_hidden_reference_tests

    task = ctx.adapter.task
    sig = evaluate_hidden_reference_tests(task, Path(task.workspace_dir), run_id=f"probe-{_slug(ctx.task.task_id)}",
                                          split=ctx.task.split, toolchain=ctx.toolchain, log_dir=ctx.private_dir,
                                          timeout_s=float(ctx.timeout_s))
    finding = dict(sig.findings[0]) if sig.findings else {}
    if sig.status == SignalStatus.INCONCLUSIVE or not finding.get("evaluable", False) or not sig.raw_log_path:
        return LogSet("infra_error", detail="the hidden run on the start state was inconclusive or not evaluable",
                      origin="hidden_run")
    return LogSet("ok", (Path(sig.raw_log_path),), origin="hidden_run")


def apply_hidden_tests(adapter: Any, dest: Path) -> None:
    """`dest` = the start state with the task's hidden reference test sources applied (the patch the stream's hidden
    evaluation applies, `tasks.evaluate_hidden_reference_tests`; `git apply` inside the kernel sandbox).
    Measurement-only: a probe directory is private and no executor runs in probe mode."""
    from .signals import copy_workspace
    from .tasks import sandboxed_git_apply

    task = adapter.task
    if not getattr(adapter, "java", True):
        raise ValueError("hidden test sources are applied to Maven tasks only")
    copy_workspace(Path(task.workspace_dir), Path(dest), include_git=True)
    ok, _output = sandboxed_git_apply(Path(dest), Path(task.reference_patch_path))
    if not ok:
        raise RuntimeError("the hidden reference test patch does not apply to the start state")
    _rmtree(Path(dest) / ".git")  # as the start-state copy: sources only


def find_cached_suite(cache_roots: Sequence[Path], task_id: str, start_fingerprint: str) -> Any | None:
    """A stream's cached candidate-independent suite of the task (`<root>/<task>/suite.json`) built on this start state."""
    from .candidate_tests import CandidateTestSuite

    for root in cache_roots:
        p = Path(root) / _slug(task_id) / "suite.json"
        if not p.is_file():
            continue
        try:
            suite = CandidateTestSuite.load(p)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if suite.task_id == task_id and suite.start_source_fingerprint == start_fingerprint and suite.probe_set:
            return suite
    return None


def public_probe_logs(ctx: TaskCtx) -> LogSet:
    """Failing logs of Sol reproduction probes on the start state: a DEV task's cached suite (re-run on the start
    state, no model call), else written now (`symptom_probe.write_probes`, `ctx.attempts` attempts, each probe-writer
    call authorized by the spend guard). Up to `caps.triage_logs` reproducing readings, in reading-id order. The
    suite (the scoring readings' test sources) is kept privately for the triage test tree (`LogSet.test_files`)."""
    from .symptom_probe import ProbeSet, run_reading, write_probes

    task = ctx.adapter.task
    cap = int(ctx.caps["triage_logs"])
    cached = (find_cached_suite(ctx.cache_roots, ctx.task.task_id, str(task.start_source_fingerprint))
              if not ctx.task.logged else None)  # ordinary DEV tasks only (never an exposure)
    logs: list[Path] = []
    readings: list[Any] = []
    if cached is not None:
        readings = sorted(ProbeSet.from_dict(cached.probe_set).scoring_readings(), key=lambda r: r.reading_id)
        for r in readings:
            if len(logs) >= cap:
                break
            path = ctx.private_dir / "logs" / f"{_slug(r.reading_id)}.start.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            run = run_reading(task, Path(task.workspace_dir), r, toolchain=ctx.toolchain, log_path=path)
            if run.status in ("failed", "compile_error") and path.is_file():
                logs.append(path)
        origin, cost = "cache", 0.0
    else:
        if ctx.proposer_factory is None:
            return LogSet("none", detail="no probe writer configured", origin="written")
        writer_dir = ctx.private_dir / "writer"
        ps = write_probes(task, ctx.proposer_factory(ctx.private_dir / "writer_audit"), writer_dir,
                          brief=ctx.adapter.brief("hard"), attempts=ctx.attempts, toolchain=ctx.toolchain)
        _rmtree(writer_dir / "context")  # the source copy the writer saw (kept: probes, logs, probe_set.json)
        readings = sorted(ps.scoring_readings(), key=lambda r: r.reading_id)
        for r in readings[:cap]:
            path = writer_dir / "logs" / f"{r.reading_id}.parent.log"
            if path.is_file():
                logs.append(path)
        origin, cost = "written", float(ps.cost_usd or 0.0)
    if not logs:
        return LogSet("none", detail="no reproduction probe reproduced the symptom on the start state", cost_usd=cost,
                      origin=origin)
    return LogSet("ok", tuple(logs), cost_usd=cost, origin=origin, test_files=probe_suite_files(readings, ctx.private_dir))


def probe_suite_files(readings: Sequence[Any], private_dir: Path) -> tuple[tuple[str, Path], ...]:
    """The readings' test sources, copied under `private_dir/test_tree/` (the first reading of a path wins)."""
    out: dict[str, Path] = {}
    for r in readings:
        rel = str(getattr(r, "rel_path", "") or "")
        if not rel or rel in out or Path(rel).is_absolute() or ".." in Path(rel).parts:
            continue
        dest = Path(private_dir) / "test_tree" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(str(r.source), encoding="utf-8")
        out[rel] = dest
    return tuple(out.items())


# ── sub-call client (spend guard, accounting, private transcript) ────────────────────────────


def with_timeout(spec: Any, timeout_s: float) -> Any:
    """`spec` with its declared `timeout_s` replaced (the program's text and content hash unchanged): the runtime's
    worker timeout, sub-call deadline and wall check follow it."""
    from dataclasses import replace

    if spec.contract is None or float(spec.limits.timeout_s) == float(timeout_s):
        return spec
    return replace(spec, contract=replace(spec.contract, limits=replace(spec.contract.limits, timeout_s=float(timeout_s))))


class DeadlineCounter:
    """A unit's sub-call bridge as the runtime sees it: delegates everything, and counts the sub-calls the broker
    refused undispatched because the program's declared wall-time limit had passed (`subcalls_refused_deadline`)."""

    def __init__(self, inner: Any, counts: list[int] | None = None) -> None:
        self._inner = inner
        self._counts = counts if counts is not None else [0]

    @property
    def refused(self) -> int:
        return self._counts[0]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def scoped(self, **kw: Any) -> "DeadlineCounter":
        return DeadlineCounter(self._inner.scoped(**kw), self._counts)

    def invoke(self, prompt: str, *, rollout_id: str = "default") -> dict[str, Any]:
        res = self._inner.invoke(prompt, rollout_id=rollout_id)
        if isinstance(res, Mapping) and res.get("budget_exceeded") and DEADLINE_REFUSAL in str(res.get("error") or ""):
            self._counts[0] += 1
        return res

    def invoke_batched(self, prompts: Sequence[str], *, rollout_id: str = "default") -> dict[str, Any]:
        """As `GatewaySubCallBridge.invoke_batched`, through `invoke` (so every refusal is counted)."""
        out: list[str] = []
        for p in prompts:
            res = self.invoke(str(p), rollout_id=rollout_id)
            out.append(f"Error: {res['error']}" if res.get("error") else str(res.get("response", "")))
        return {"responses": out}


class UnitClient:
    """The sub-call gateway of one unit: wraps the thread's `GatewayClient` (or a test fake) like the sidecar's
    program lane wraps the plugin call (`sidecar._program_run`): the spend guard before every sub-call (a refusal is a
    refused sub-call: `BudgetExceededError`, and the unit is spend-capped), the input cut to the locality's bound, calls
    serialized per client, costs summed, and every prompt and reply kept for the private record. A transport failure,
    a provider-credential failure and a stop request are recorded for the unit's classification."""

    def __init__(self, inner: Any, *, guard: Callable[[str, str], None], label: str, input_bound: int,
                 lock: threading.Lock) -> None:
        self.inner = inner
        self.guard = guard
        self.label = label
        self.input_bound = int(input_bound)
        self.lock = lock
        self.calls: list[dict[str, Any]] = []
        self.capped = False
        self.auth: BaseException | None = None
        self.shutdown = False
        self.transport_errors = 0
        self.cost_known = 0.0
        self.cost_unknown = 0

    def generate_exact(self, **kw: Any) -> Any:
        from .gateway import GatewayShutdown, ProviderAuthError

        try:
            self.guard("probe_subcall", self.label)
        except SpendCapReached as exc:
            self.capped = True
            raise BudgetExceededError(f"sub-call refused: the probe spend cap ({exc})") from None
        msgs = [{"role": str(m["role"]), "text": str(m["text"])[: self.input_bound] if self.input_bound else str(m["text"])}
                for m in kw.get("messages") or ()]
        rec: dict[str, Any] = {"prompt": "\n".join(m["text"] for m in msgs), "reply": None, "cost_usd": None, "error": None}
        try:
            with self.lock:
                res = self.inner.generate_exact(**{**kw, "messages": msgs})
        except ProviderAuthError as exc:
            self.auth = exc
            rec["error"] = type(exc).__name__
            self.calls.append(rec)
            raise
        except GatewayShutdown:
            self.shutdown = True
            raise
        except BudgetExceededError:
            self.capped = True
            raise
        except Exception as exc:  # noqa: BLE001 - a transport failure: the unit is infrastructure-missing
            self.transport_errors += 1
            self.cost_unknown += 1  # it may still have been billed
            rec["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            self.calls.append(rec)
            raise
        cost = getattr(res, "cost", None)
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
            self.cost_known += float(cost)
        else:
            self.cost_unknown += 1
        rec.update(reply=str(getattr(res, "text", "") or ""), cost_usd=cost)
        self.calls.append(rec)
        return res


class ServicePool:
    """One private OpenCode gateway service per worker thread (sub-calls in record mode, costed in the ledger)."""

    def __init__(self, *, root: Path, model: ModelRef, ledger: Any, custom_providers: Mapping[str, Any] | None,
                 seed_copilot: bool) -> None:
        self.root = Path(root)
        self.model = model
        self.ledger = ledger
        self.custom_providers = custom_providers
        self.seed_copilot = seed_copilot
        self._local = threading.local()
        self._services: list[Any] = []
        self._lock = threading.Lock()

    def client(self) -> Any:
        client = getattr(self._local, "client", None)
        if client is None:
            from .gateway import OpenCodeGatewayService

            with self._lock:
                n = len(self._services)
            d = self.root / f"svc-{n}-{threading.get_ident()}"
            svc = OpenCodeGatewayService(workspace_dir=d / "ws", state_root=d / "state", model=self.model,
                                         plugin_mode="record", seed_copilot=self.seed_copilot,
                                         custom_providers=self.custom_providers)
            client = svc.start()
            client.ledger = self.ledger
            with self._lock:
                self._services.append(svc)
            self._local.client = client
        return client

    def close(self) -> None:
        with self._lock:
            services, self._services = list(self._services), []
        for svc in services:
            try:
                svc.stop()
            except Exception:  # noqa: BLE001 - best effort at shutdown
                pass


# ── plan ─────────────────────────────────────────────────────────────────────────────────────


@dataclass
class ProbePlan:
    spec: ProbeSpec
    out_dir: Path
    tasks: dict[str, EvalTask]
    schedule: list[ProbeUnit]
    exposure: ExposureLog
    flagged_sources: tuple[str, ...]
    views: Any
    program_tree: Any  # frozen_eval.ResolvedArm of the program source
    program_specs: dict[str, Any]  # name -> programs.ProgramSpec
    sub_model: ModelRef
    analysis_check: Mapping[str, Any] | None = None

    @property
    def state_versions(self) -> dict[str, Any]:
        return dict(self.views.views)

    def exposure_request(self, unit: ProbeUnit, run_id: str = "") -> ExposureRequest:
        t, s = self.tasks[unit.task_id], self.spec
        return ExposureRequest(eval_id=s.eval_id, purpose=s.purpose, confirmatory=s.confirmatory,
                               analysis_code_sha256=s.analysis_code_sha256, task_id=t.task_id, group_id=t.group_id,
                               lineage_group_ids=t.lineage_group_ids or (t.group_id,), split=t.split, panel=t.panel,
                               arm=f"probe:{unit.source}:{unit.program}:{unit.locality}", replicate=unit.replicate,
                               unit_key=unit.key, run_id=run_id, spec_digest=s.digest, evaluation_only=t.evaluation_only,
                               out_dir=str(self.out_dir), kind=t.kind, pilot_development=t.pilot_development)

    def timeouts(self) -> dict[str, dict[str, float]]:
        """Each program's declared wall-time limit per locality (`ProbeSpec.timeout_s`)."""
        return {name: {loc: self.spec.timeout_s(ps.limits.timeout_s, loc) for loc in self.spec.localities}
                for name, ps in sorted(self.program_specs.items())}

    def program_identity(self) -> dict[str, Any]:
        tree = self.program_tree
        return {"program_source": tree.tree_source, "tree_id": tree.tree_id, "tree_fingerprint": tree.fingerprint,
                "programs": {n: p.content_hash for n, p in sorted(self.program_specs.items())},
                "state_version": str(tree.state.source) if tree.state is not None else None}

    def describe(self) -> dict[str, Any]:
        s = self.spec
        rows = self.exposure.rows()
        first = {}
        for u in self.schedule:
            first.setdefault(u.task_id, u)
        refused = Counter(why for u in first.values() if (why := self.exposure.decide(self.exposure_request(u), rows)))
        return {
            "eval_id": s.eval_id, "purpose": s.purpose, "confirmatory": s.confirmatory, "spec_digest": s.digest,
            "out_dir": str(self.out_dir), "units": len(self.schedule), "replicates": s.replicates, "seed": s.seed,
            "programs": list(s.programs), "localities": list(s.localities), "input_sources": list(s.input_sources),
            "caps": dict(s.caps),
            # declared slots of a single task (a composite's locate slots add `caps.locate_fix_targets` per constituent)
            "slots": {f"{src}:{p}": s.slots(src, p) for src in s.input_sources for p in s.programs},
            "units_by_program": dict(Counter(u.program for u in self.schedule)),
            "locate_input_sources": list(LOCATE_INPUT_SOURCES),
            "test_trees": {src: f"start+{TEST_SOURCES[src]}_tests" for src in s.input_sources},
            "test_tree_programs": sorted(TEST_TREE_PROGRAMS),
            "replicates_by_program": dict(s.replicates_by_program), "replicates_scope": s.replicates_scope,
            "composite_clusters": len(composite_clusters(list(self.tasks.values()))),
            "timeouts_s": self.timeouts(), "unbounded_timeout_factor": s.unbounded_timeout_factor,
            "bounded_timeout_factor": s.bounded_timeout_factor,
            "tasks": {"total": len(self.tasks), "by_split": dict(Counter(t.split.value for t in self.tasks.values())),
                      "by_panel": dict(Counter(str(t.panel) for t in self.tasks.values())),
                      "by_kind": dict(Counter(t.kind for t in self.tasks.values())),
                      "evaluation_only": sum(1 for t in self.tasks.values() if t.evaluation_only),
                      "pilot_development": sum(1 for t in self.tasks.values() if t.pilot_development)},
            "program_source": self.program_identity(), "sub_call_model": self.sub_model.canonical,
            "exposure_log": str(self.exposure.path), "analysis_code_check": self.analysis_check,
            "state_versions": {k: v.digest_before for k, v in self.state_versions.items()},
            "exposure_refusals_preview": {"tasks": sum(refused.values()), "by_reason": dict(refused)},
        }


def composite_clusters(tasks: Sequence[EvalTask]) -> frozenset[str]:
    """Task ids of the spec's composite clusters: every composite task and every spec task that is one of their
    constituents (by routed task id). `replicates_scope: composite_clusters` applies the overrides there."""
    ids = {t.task_id for t in tasks}
    out = {t.task_id for t in tasks if t.kind.startswith("composite") or t.constituents}
    out |= {c for t in tasks for c in t.constituents if c in ids and c != t.task_id}
    return frozenset(out)


def plan_probe(spec: ProbeSpec, out_dir: Path, *, config: ResolvedConfig, views_root: Path, mock: bool = False,
               sub_model: ModelRef | None = None, freeze_path: Path | None = None) -> ProbePlan:
    """Validate, route and resolve a probe evaluation (nothing runs or is logged). Fails closed before anything is
    written: routing, the analysis freeze, custody (always a private output directory), the program source and every
    program's contract."""
    from .programs import load_program_from_tree, validate_program_contract

    freeze_path = Path(freeze_path) if freeze_path is not None else FE.DEFAULT_FREEZE_PATH
    out = Path(out_dir).resolve()
    FE.check_out_dir(out)
    paths = config.section("paths")
    log_path = FE.configured_exposure_log(config)
    if spec.exposure_log is not None and Path(spec.exposure_log).resolve() != log_path:
        raise EvalSpecError(f"exposure_log {spec.exposure_log} is not the configured exposure log {log_path} "
                            "([paths] eval_exposure_log): every evaluation appends to the one log")
    manifests = list(dict.fromkeys(Path(p).resolve() for p in [*(paths.get("manifests") or ()), *spec.manifests]))
    if spec.pool_manifests is not None:
        pools = list(spec.pool_manifests)
    else:
        pools = [FE.DEFAULT_POOL_MANIFEST] if FE.DEFAULT_POOL_MANIFEST.is_file() else []
    for p in pools:
        if not Path(p).is_file():
            raise EvalSpecError(f"pool manifest {p} does not exist")
    tasks = FE.route_tasks(spec.tasks, manifests=manifests, pool_manifests=pools)
    if mock:
        held = sorted(t.task_id for t in tasks if t.logged)
        if held:
            raise EvalSpecError(f"--mock rehearses ordinary DEV tasks only; these would spend exposures: {held}")
    FE.pilot_development_check(spec.purpose, spec.confirmatory, tasks)  # pilot or reference only, never confirmatory
    analysis_check = FE.analysis_code_check(spec, tasks, freeze_path)  # type: ignore[arg-type]
    missing = sorted(t.task_id for t in tasks if not t.bundle.is_dir())
    if missing:
        raise EvalSpecError(f"task bundles not found: {missing}")
    for t in tasks:
        if FE._within(out, t.bundle):
            raise EvalSpecError(f"output directory {out} lies inside the task bundle of {t.task_id}")
    FE.check_custody(Path(out_dir).expanduser(), tasks, task_roots=[Path(r) for r in paths.get("task_roots") or ()],
                     require_private=True)
    flag_files = [Path(paths["heldout_exposure"])] if paths.get("heldout_exposure") else []
    flag_files += [p for p in spec.heldout_exposure if p not in flag_files]
    flagged = FE.load_flagged_groups(flag_files)
    views = FE._StateViews(views_root)
    tree = FE.resolve_arm(FE.EvalArm(name="probe-programs", tree=spec.program_source), views=views,
                          mechanisms={"c11_programs": True})
    specs: dict[str, Any] = {}
    for name in spec.programs:
        try:
            ps = load_program_from_tree(tree.tree, name)
        except KeyError:
            raise EvalSpecError(f"program {name} is not in the program source ({tree.tree_source})") from None
        errs = validate_program_contract(ps)
        if errs:
            raise EvalSpecError(f"program {name} ({tree.tree_source}) has an invalid contract: {'; '.join(errs[:4])}")
        specs[name] = ps
    clusters = composite_clusters(tasks)
    by_id = {t.task_id: t for t in tasks}
    schedule = build_probe_schedule([t.task_id for t in tasks], sources=spec.input_sources, programs=spec.programs,
                                    slots=lambda t, s, p: spec.slots(s, p, constituent_count(by_id[t])),
                                    localities=spec.localities, replicates=spec.replicates, seed=spec.seed,
                                    reps_for=lambda t, p: spec.replicates_for(p, in_cluster=t in clusters))
    if sub_model is None:
        try:
            sub_model = config.role("program_sub")
        except Exception as exc:  # noqa: BLE001 - ConfigError: no silent substitution
            raise EvalSpecError(f"the role map has no program_sub model: {exc}") from None
    return ProbePlan(spec=spec, out_dir=out, tasks={t.task_id: t for t in tasks}, schedule=schedule,
                     exposure=ExposureLog(log_path, flagged_groups=flagged, freeze_path=freeze_path),
                     flagged_sources=tuple(str(p) for p in flag_files), views=views, program_tree=tree,
                     program_specs=specs, sub_model=sub_model, analysis_check=analysis_check)


# ── runner ───────────────────────────────────────────────────────────────────────────────────


@dataclass
class ProbeDeps:
    """What a probe evaluation talks to (injectable: live, `--mock`, or fakes in tests)."""

    ledger: Any
    guard: Callable[[str, str], None]  # the spend guard; raises SpendCapReached
    client_factory: Callable[[], Any]  # the calling thread's gateway client (`generate_exact`)
    toolchain: Any = None
    runtime: Any = None  # `programs.ProgramRuntime` (default) or a fake with `execute(...)`
    hidden_runner: Callable[[TaskCtx], LogSet] | None = None  # default `hidden_log`
    public_runner: Callable[[TaskCtx], LogSet] | None = None  # default `public_probe_logs`
    proposer_factory: Callable[[Path], Any] | None = None  # the Sol probe writer (live: a `GatewayProposer`)
    adapter_loader: Callable[[EvalTask], Any] | None = None
    apply_hidden: Callable[[Any, Path], None] | None = None  # (adapter, dest): default `apply_hidden_tests`
    stop_event: threading.Event | None = None
    mode: str = "live"  # "live" | "mock" | "test"
    infra_epoch: str = ""
    infra_identity: Mapping[str, Any] = field(default_factory=dict)
    config_digest: str = ""
    config_sources: Sequence[str] = ()
    cap_usd: float | None = None
    margin_usd: float | None = None
    progress: Callable[[Mapping[str, Any]], None] | None = None
    min_free_disk_gb: float | None = None


@dataclass
class ProbeResult:
    # "complete" | "incomplete" | "spend_capped" | "interrupted" | "provider_auth" | "sandbox_unavailable" | "crashed"
    # | "state_modified" | "disk_low"
    status: str
    exit_code: int
    totals: dict[str, Any]
    record: dict[str, Any]


def final_probe_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The last row per `unit_key` (a unit's current state)."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("schema") == PROBE_RUN_SCHEMA and r.get("unit_key"):
            out[str(r["unit_key"])] = dict(r)
    return out


def reduce_probe_check(check: Mapping[str, Any], *, locality: str | None) -> dict[str, Any]:
    """One sub-call check as a probe row keeps it (`PROBE_CHECK_KEYS`, the executor-run rows' reduction)."""
    return FE.reduce_subcall_check(check, locality=locality)


# How a program failure is named in a row: the runtime's own phrases, else an exception type, never the error text
# (a program's error may quote its input).
_FAILURE_PHRASES = (("program result is not JSON", "result_not_json"), ("program result must be", "result_not_object"),
                    ("program produced no answer", "no_answer"), ("wall ", "wall_timeout"), ("no kernel oracle", "no_oracle"),
                    ("contract validation failed", "invalid_contract"), ("program args must be", "args_too_large"),
                    ("program_locality must be", "bad_locality"))
_EXCEPTION_TYPE = re.compile(r"^(?:Traceback .*?\n.*\n)?([A-Z][A-Za-z0-9_]{0,40}(?:Error|Exception|Interrupt|Exit))\b", re.S)


def program_failure_kind(error: str) -> str:
    """A content-free name for a program failure (`ProgramResult.error`)."""
    err = str(error or "")
    for phrase, kind in _FAILURE_PHRASES:
        if err.startswith(phrase):
            return kind
    m = _EXCEPTION_TYPE.match(err.strip())
    return m.group(1) if m else "error"


class ProbeEvaluation:
    """Runs a `ProbePlan`'s schedule with the critical properties P1-P6 of the module docstring."""

    def __init__(self, plan: ProbePlan, deps: ProbeDeps) -> None:
        self.plan = plan
        self.deps = deps
        self.out = plan.out_dir
        self.private = self.out / "private"
        self.ws_root = self.out / "ws"
        self._row_lock = threading.Lock()
        self._task_locks: dict[str, threading.Lock] = {}
        self._derive_locks: dict[tuple[str, str], threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._client_locks: dict[int, threading.Lock] = {}
        self._derived: dict[tuple[str, str], Derived] = {}
        self._adapters: dict[str, Any] = {}
        self._digests: dict[str, str] = {}
        self._bundle_refusals: dict[str, str] = {}
        self._tree_failures: dict[tuple[str, str], BaseException] = {}  # a test tree that failed: not rebuilt this run
        self._remaining: Counter[str] = Counter()
        self._fatal: tuple[str, str] | None = None
        self._dispatched = 0

    # paths and records

    @property
    def runs_path(self) -> Path:
        return self.out / "probe_runs.jsonl"

    @property
    def schedule_path(self) -> Path:
        return self.out / "schedule.jsonl"

    @property
    def record_path(self) -> Path:
        return self.out / "probe.json"

    @property
    def derivations_path(self) -> Path:
        return self.out / "derivations.jsonl"

    def disk_paths(self) -> list[Path]:
        import tempfile

        return [self.out, self.ws_root, Path(tempfile.gettempdir())]

    def _schedule_rows(self) -> list[dict[str, Any]]:
        return [u.to_row(eval_id=self.plan.spec.eval_id, seed=self.plan.spec.seed) for u in self.plan.schedule]

    def _lock(self, table: dict[Any, threading.Lock], key: Any) -> threading.Lock:
        with self._locks_guard:
            return table.setdefault(key, threading.Lock())

    def _identity(self) -> dict[str, Any]:
        from .infra_identity import evaluation_code_sha256, harness_sha256

        spec, plan = self.plan.spec, self.plan
        try:
            from .runs import code_identity

            code_rev = code_identity()[0]
        except Exception:  # noqa: BLE001 - the digests identify the code anyway
            code_rev = "unknown"
        return {
            "schema": PROBE_RECORD_SCHEMA, "eval_id": spec.eval_id, "purpose": spec.purpose,
            "confirmatory": spec.confirmatory, "analysis_code_sha256": spec.analysis_code_sha256, "spec_digest": spec.digest,
            "spec_path": str(spec.source) if spec.source else None, "out_dir": str(self.out), "mode": self.deps.mode,
            "code": {"harness_sha256": harness_sha256(), "evaluation_code_sha256": evaluation_code_sha256(),
                     "code_rev": code_rev},
            "infra_epoch": self.deps.infra_epoch, "infra_identity": dict(self.deps.infra_identity),
            "config_digest": self.deps.config_digest, "config_sources": list(self.deps.config_sources),
            "sub_call_model": plan.sub_model.canonical, "program_source": plan.program_identity(),
            "programs": list(spec.programs), "localities": list(spec.localities), "input_sources": list(spec.input_sources),
            "caps": dict(spec.caps), "locate_input_sources": list(LOCATE_INPUT_SOURCES),
            "replicates_by_program": dict(spec.replicates_by_program), "replicates_scope": spec.replicates_scope,
            "unbounded_timeout_factor": spec.unbounded_timeout_factor,
            "bounded_timeout_factor": spec.bounded_timeout_factor, "timeouts_s": plan.timeouts(),
            # What the programs ran against (measurement-only copies under `ws/`): the test-tree programs on the input
            # source's test tree, every other program on the start state.
            "test_trees": {s: f"start+{TEST_SOURCES[s]}_tests" for s in spec.input_sources},
            "test_tree_programs": sorted(TEST_TREE_PROGRAMS),
            "cap_usd": self.deps.cap_usd, "margin_usd": self.deps.margin_usd,
            "exposure_log": str(plan.exposure.path), "flagged_group_sources": list(plan.flagged_sources),
            "analysis_code_check": plan.analysis_check,
            "schedule": {"design": PROBE_DESIGN, "seed": spec.seed, "replicates": spec.replicates,
                         "units": len(plan.schedule), "digest": _digest(self._schedule_rows()), "path": str(self.schedule_path),
                         # each locality's wall limits (never part of the schedule rows or their digest)
                         "timeout_factors": {"bounded": spec.bounded_timeout_factor,
                                             "unbounded": spec.unbounded_timeout_factor}},
            "tasks": {t.task_id: {"split": t.split.value, "group_id": t.group_id, "panel": t.panel, "kind": t.kind,
                                  "constituents": list(t.constituents)} for t in plan.tasks.values()},
        }

    def _prepare(self) -> dict[str, Any]:
        """Check a resume against the first invocation; write the schedule before any unit runs (P3)."""
        spec = self.plan.spec
        prior = json.loads(self.record_path.read_text(encoding="utf-8")) if self.record_path.is_file() else None
        ident = self._identity()
        states = {k: v.digest_before for k, v in self.plan.state_versions.items()}
        if prior is not None:
            if spec.confirmatory or prior.get("confirmatory"):
                if prior.get("analysis_code_sha256") != spec.analysis_code_sha256:
                    raise EvalSpecError(f"confirmatory probe evaluation {prior.get('eval_id')}: analysis_code_sha256 changed "
                                        "since it began; refusing")
                if prior.get("infra_epoch") != self.deps.infra_epoch:
                    raise EvalSpecError(f"confirmatory probe evaluation {prior.get('eval_id')} began under infra epoch "
                                        f"{prior.get('infra_epoch')}, not {self.deps.infra_epoch}; refusing to resume it")
                if (prior.get("code") or {}).get("evaluation_code_sha256") != ident["code"]["evaluation_code_sha256"]:
                    raise EvalSpecError(f"confirmatory probe evaluation {prior.get('eval_id')}: the evaluation code changed "
                                        "since it began; refusing to resume it")
            if prior.get("spec_digest") != spec.digest or prior.get("eval_id") != spec.eval_id:
                raise EvalSpecError(f"{self.out} holds probe evaluation {prior.get('eval_id')} of another spec; refusing")
            for key, what in (("mode", "mode"), ("config_digest", "resolved configuration"),
                              ("sub_call_model", "sub-call model"), ("program_source", "program source (tree or programs)")):
                if prior.get(key) != json.loads(json.dumps(ident[key], default=str)):
                    raise EvalSpecError(f"the {what} differs from the first invocation's "
                                        f"({str(prior.get(key))[:200]} -> {str(ident[key])[:200]}); refusing to resume")
            for path, d in states.items():
                before = ((prior.get("state_versions") or {}).get(path) or {}).get("digest_before")
                if before is not None and before != d:
                    raise StateVersionModified(f"state version {path} changed since this probe evaluation began")
        rows = self._schedule_rows()
        if self.schedule_path.is_file():
            if read_jsonl(self.schedule_path) != json.loads(json.dumps(rows)):
                raise EvalSpecError(f"{self.schedule_path} differs from the schedule this spec and seed produce; refusing")
        else:
            from .durable import atomic_write_text

            atomic_write_text(self.schedule_path, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
        record = dict(prior or {})
        now = _now_iso()
        first = {k: prior[k] for k in ("code", "infra_epoch", "infra_identity", "config_digest", "config_sources")
                 if prior is not None and k in prior}
        record.update({**ident, **first})
        record["infra_epochs"] = [e for e in dict.fromkeys([*(prior or {}).get("infra_epochs", ()), record["infra_epoch"],
                                                            self.deps.infra_epoch]) if e]
        record.setdefault("created_at", now)
        record["state_versions"] = {p: {"digest_before": d} for p, d in states.items()}
        record["invocations"] = [*list(record.get("invocations") or ()), {
            "started_at": now, "pid": os.getpid(), "host": socket.gethostname(), "mode": self.deps.mode,
            "infra_epoch": self.deps.infra_epoch, "code": ident["code"], "config_digest": self.deps.config_digest}]
        record.update(status="running", updated_at=now)
        _atomic_write_json(self.record_path, record)
        return record

    def _write_row(self, row: Mapping[str, Any]) -> None:
        if set(row) != set(PROBE_ROW_FIELDS):
            raise AssertionError(f"probe row fields differ from {PROBE_RUN_SCHEMA}: {sorted(set(row) ^ set(PROBE_ROW_FIELDS))}")
        # Fixed vocabularies the analysis reads (`program_outcome` by split, science review H1).
        if row["status"] not in PROBE_STATUSES or row["program_outcome"] not in (*PROGRAM_OUTCOMES, None) or \
                (row["program_outcome"] is None) != (row["status"] not in ("completed", "abstained")):
            raise AssertionError(f"probe row status {row['status']!r} / program_outcome {row['program_outcome']!r} "
                                 f"outside the fixed vocabulary")
        with self._row_lock:
            append_jsonl_durable(self.runs_path, row)

    # the run loop

    def run(self, *, parallel: int = 1, retry_infra: bool = False) -> ProbeResult:
        self.out.mkdir(parents=True, exist_ok=True)
        self.private.mkdir(parents=True, exist_ok=True)
        os.chmod(self.private, 0o700)
        with _flock(self.out / "probe.lock", blocking=False):
            record = self._prepare()
            current = final_probe_rows(read_jsonl(self.runs_path))
            terminal = TERMINAL_STATUSES - ({"infra_error"} if retry_infra else set())
            pending = [u for u in self.plan.schedule if current.get(u.key, {}).get("status") not in terminal]
            self._remaining = Counter(u.task_id for u in pending)
            stop_reason: str | None = None
            slots = threading.BoundedSemaphore(max(1, int(parallel)))
            futures: list[Future[None]] = []
            try:
                with ThreadPoolExecutor(max_workers=max(1, int(parallel)), thread_name_prefix="evoh-probe") as pool:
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
                        disk = FE.low_disk(self.disk_paths(), self.deps.min_free_disk_gb)
                        if disk is not None:
                            slots.release()
                            stop_reason, self._fatal = "disk_low", self._fatal or ("disk_low", disk)
                            break
                        try:
                            self.deps.guard("probe_unit", unit.key)  # P5: before every dispatch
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
            finally:
                for tid in list(self._adapters):
                    self._cleanup_task(tid, force=True)
            if stop_reason is None and self._fatal is not None:
                stop_reason = self._fatal[0]
            result = self._finish(record, stop_reason)
            if errors:
                raise errors[0]
            return result

    def _report_progress(self, pending: int) -> None:
        if self.deps.progress is not None:
            try:
                self.deps.progress({"eval_units_planned": len(self.plan.schedule), "eval_units_pending_at_start": pending,
                                    "eval_units_dispatched": self._dispatched})
            except Exception:  # noqa: BLE001 - progress never fails the evaluation
                pass

    def _run_id(self, unit: ProbeUnit, attempt: int) -> str:
        return (f"{_slug(unit.task_id)}-{unit.source}-{unit.program}-i{unit.slot}-{unit.locality}-r{unit.replicate}"
                f"-a{attempt}")

    def _unit_dir(self) -> Path:
        return self.private / "units"

    def _dispatch(self, pool: ThreadPoolExecutor, unit: ProbeUnit, slots: threading.BoundedSemaphore) -> Future[None] | None:
        """Admit one unit (bundle check, exposure row before anything runs, its derivation included) and submit it."""
        task = self.plan.tasks[unit.task_id]
        attempt = 1
        while (self._unit_dir() / f"{self._run_id(unit, attempt)}.json").exists() or \
                (self._unit_dir() / f"{self._run_id(unit, attempt)}.taken").exists():
            attempt += 1
        run_id = self._run_id(unit, attempt)
        why = self._bundle_check(task)
        if why is None:
            why = self.plan.exposure.admit(self.plan.exposure_request(unit, run_id))  # P1: durable row first
        if why is not None:
            self._write_row(self._row(unit, status="refused", detail=why, attempt=attempt))
            self._done(unit.task_id)
            return None
        self._unit_dir().mkdir(parents=True, exist_ok=True)
        (self._unit_dir() / f"{run_id}.taken").write_text("", encoding="utf-8")  # the attempt is taken
        self._dispatched += 1

        def job() -> None:
            try:
                self._run_unit(unit, run_id, attempt)
            except BaseException as exc:
                self._fatal = self._fatal or ("crashed", f"{type(exc).__name__}: {str(exc)[:300]}")
                raise
            finally:
                self._done(unit.task_id)
                slots.release()

        return pool.submit(job)

    def _done(self, task_id: str) -> None:
        with self._locks_guard:
            self._remaining[task_id] -= 1
            last = self._remaining[task_id] <= 0
        if last:
            self._cleanup_task(task_id)

    def _cleanup_task(self, task_id: str, *, force: bool = False) -> None:
        """Remove a task's start-state copy once its units of this invocation are done (`EVOH_EVAL_KEEP_WORKSPACES=1`
        keeps it); its inputs stay private for a resume."""
        if os.environ.get("EVOH_EVAL_KEEP_WORKSPACES"):
            return
        with self._lock(self._task_locks, task_id):
            if force or self._remaining[task_id] <= 0:
                _rmtree(self.ws_root / _slug(task_id))

    def _bundle_check(self, task: EvalTask) -> str | None:
        """As `evoh eval`: a pool task's bundle must be the sealed one, and a bundle may not change mid-evaluation."""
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

    # derivation (once per task and source)

    def _adapter(self, task: EvalTask) -> Any:
        with self._lock(self._task_locks, f"adapter:{task.task_id}"):
            if task.task_id not in self._adapters:
                if self.deps.adapter_loader is not None:
                    self._adapters[task.task_id] = self.deps.adapter_loader(task)
                else:
                    from types import SimpleNamespace

                    from .task_adapters import classify_bundle, load_task_adapter

                    info = classify_bundle(task.bundle)
                    if info.task_type is None:
                        raise ValueError(f"{task.task_id}: {info.skip_reason}")
                    t = SimpleNamespace(task_id=task.task_id, group_id=task.group_id, split=task.split,
                                        task_type=info.task_type, payload={"bundle": str(task.bundle)})
                    self._adapters[task.task_id] = load_task_adapter(t, toolchain=self.deps.toolchain)
            return self._adapters[task.task_id]

    def _inputs_dir(self, task_id: str, source: str) -> Path:
        return self.private / "inputs" / _slug(task_id) / source

    def _workspace(self, task: EvalTask, *, tree: str = "start", test_files: Mapping[str, str] | None = None) -> Path:
        """A private copy of the task's start state (`start`, no `.git`), or a test tree (measurement-only; no executor
        exists in probe mode): the start state with the hidden reference tests applied (`hidden`, as the hidden run
        applied them) or with the probe suite placed (`public_probe`, `test_files`). Built atomically, re-made when a
        resume needs it."""
        from .kernel_sandbox import KernelSandboxUnavailable
        from .signals import copy_workspace

        base = self.ws_root / _slug(task.task_id)
        ws = base / tree
        with self._lock(self._task_locks, task.task_id):
            if (failed := self._tree_failures.get((task.task_id, tree))) is not None:
                raise failed
            if not ws.is_dir():
                adapter = self._adapter(task)
                partial = base / f".{tree}.partial"
                _rmtree(partial)
                partial.parent.mkdir(parents=True, exist_ok=True)
                if tree == "hidden":
                    try:
                        (self.deps.apply_hidden or apply_hidden_tests)(adapter, partial)
                    except KernelSandboxUnavailable:
                        raise
                    except Exception as exc:
                        self._tree_failures[(task.task_id, tree)] = exc
                        raise
                else:
                    copy_workspace(Path(adapter.task.workspace_dir), partial, include_git=False)
                    for rel, src in sorted((test_files or {}).items()) if tree == "public_probe" else ():
                        dest = partial / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(Path(src).read_text(encoding="utf-8"), encoding="utf-8")
                partial.rename(ws)
        return ws

    def _derive(self, task: EvalTask, source: str) -> Derived:
        """The task's inputs for `source`: from the private inputs record when a previous invocation derived them, else
        derived now (spend guard first). A failed derivation is kept for this invocation only (a retry re-derives)."""
        key = (task.task_id, source)
        with self._lock(self._derive_locks, key):
            if key in self._derived:
                return self._derived[key]
            path = self._inputs_dir(*key) / "inputs.json"
            if path.is_file():
                d = Derived.from_dict(json.loads(path.read_text(encoding="utf-8")))
                self._derived[key] = d
                return d
            self.deps.guard("probe_derive", f"{task.task_id}|{source}")  # SpendCapReached propagates (P5)
            started = time.time()
            d = self._derive_now(task, source)
            d.wall_s = round(time.time() - started, 3)
            if d.status == "ok":
                _atomic_write_json(path, d.to_dict())
            self._derived[key] = d
            append_jsonl_durable(self.derivations_path, {
                "schema": PROBE_DERIVATION_SCHEMA, "eval_id": self.plan.spec.eval_id, "task_id": task.task_id,
                "input_source": source, "status": d.status, "detail": d.detail, "origin": d.origin,
                "logs": len(d.logs), "inputs": d.counts(), "locate_inputs": d.locate_counts(),
                "test_files": len(d.test_files), "unavailable": dict(d.unavailable), "cost_usd": d.cost_usd,
                "wall_s": d.wall_s, "private": str(path) if d.status == "ok" else None, "recorded_at": _now_iso()})
            return d

    def _derive_now(self, task: EvalTask, source: str) -> Derived:
        from .gateway import GatewayShutdown, ProviderAuthError
        from .kernel_sandbox import KernelSandboxUnavailable

        spec = self.plan.spec
        priv = self._inputs_dir(task.task_id, source)
        priv.mkdir(parents=True, exist_ok=True)
        n = constituent_count(task)
        programs = [p for p in spec.programs if spec.slots(source, p, n) > 0]
        limits = {p: int(s.limits.max_input_chars) for p, s in self.plan.program_specs.items()}
        log_programs = [p for p in programs if p != PROFILE]
        layout = spec.locate_layout(source, n)
        fix_slots = layout.count(LOCATE_FIX_TARGET)

        def log_slots(p: str) -> int:  # locate: the rule's slots (after the fix targets)
            return layout.count(LOCATE_RULE_TOP) if p == LOCATE else spec.slots(source, p, n)

        try:
            adapter = self._adapter(task)
            ctx = TaskCtx(task=task, adapter=adapter, private_dir=priv, toolchain=self.deps.toolchain,
                          timeout_s=spec.hidden_timeout_s, attempts=spec.probe_attempts, cache_roots=spec.cache_roots,
                          guard=self.deps.guard, proposer_factory=self.deps.proposer_factory, caps=spec.caps)
            maven = bool(getattr(adapter, "java", True))
            ws = self._workspace(task)
            if not maven:
                return derive_from_logs(task_id=task.task_id, source=source, logs=(), workspace=ws, limits={},
                                        programs=programs, slots=log_slots, maven=False)
            runner = (self.deps.hidden_runner or hidden_log) if source == "hidden_log" else \
                (self.deps.public_runner or public_probe_logs)
            logset = runner(ctx)
            if logset.status == "infra_error":
                return Derived(task.task_id, source, "infra_error", detail=logset.detail, cost_usd=logset.cost_usd,
                               origin=logset.origin)
            if logset.status == "none":
                d = Derived(task.task_id, source, "ok", cost_usd=logset.cost_usd, origin=logset.origin)
                for p in log_programs:
                    d.unavailable[f"{LOCATE}:{LOCATE_RULE_TOP}" if p == LOCATE else p] = str(logset.detail or "no failing log")
            else:
                # The rule ranks fault sites with the failing tests' code: on the tree triage runs on (measurement-only).
                tree, tree_error = None, None
                test_files = {rel: str(path) for rel, path in logset.test_files}
                if LOCATE in log_programs and log_slots(LOCATE) > 0:
                    try:
                        tree = self._workspace(task, tree=TEST_SOURCES[source], test_files=test_files)
                    except KernelSandboxUnavailable:
                        raise
                    except Exception as exc:  # noqa: BLE001 - no rule candidates; the triage units meet the same failure
                        tree_error = f"the {TEST_SOURCES[source]} test tree could not be built ({type(exc).__name__})"
                d = derive_from_logs(task_id=task.task_id, source=source, logs=logset.logs, workspace=ws, limits=limits,
                                     programs=[p for p in log_programs if not (p == LOCATE and tree_error)],
                                     slots=log_slots, locate_offset=fix_slots, test_tree=tree)
                if tree_error:
                    d.unavailable[f"{LOCATE}:{LOCATE_RULE_TOP}"] = tree_error
                d.cost_usd, d.origin = logset.cost_usd, logset.origin
            d.test_files = {rel: str(path) for rel, path in logset.test_files}
            if LOCATE in programs and fix_slots:
                derive_fix_targets(d, bundle=task.bundle, workspace=ws, task_id=task.task_id,
                                   constituents=task.constituents, cap=int(spec.caps["locate_fix_targets"]))
            if PROFILE in programs:
                derive_profiles(d, ws, slots=spec.slots(source, PROFILE, n))
            return d
        except (SpendCapReached, ProviderAuthError, KernelSandboxUnavailable, GatewayShutdown):
            raise
        except Exception as exc:  # noqa: BLE001 - an infrastructure failure of the derivation: its units are missing
            (priv / "derivation_error.txt").write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
            return Derived(task.task_id, source, "infra_error", detail=f"input derivation failed ({type(exc).__name__})")

    # one unit

    def _run_unit(self, unit: ProbeUnit, run_id: str, attempt: int) -> None:
        from .gateway import GatewayShutdown, ProviderAuthError
        from .kernel_sandbox import KernelSandboxUnavailable

        task = self.plan.tasks[unit.task_id]
        started = time.time()
        try:
            derived = self._derive(task, unit.source)
        except SpendCapReached as exc:
            self._fatal = self._fatal or ("spend_capped", type(exc).__name__)
            self._write_row(self._row(unit, status="spend_capped", detail="the spend cap refused the input derivation",
                                      run_id=run_id, attempt=attempt, started=started))
            return
        except ProviderAuthError as exc:
            self._fatal = self._fatal or ("provider_auth", f"{type(exc).__name__}: {str(exc)[:300]}")
            return
        except KernelSandboxUnavailable as exc:
            self._fatal = self._fatal or ("sandbox_unavailable", type(exc).__name__)
            return
        except GatewayShutdown:
            return
        if derived.status != "ok":
            self._write_row(self._row(unit, status="infra_error", detail=derived.detail or "input derivation failed",
                                      run_id=run_id, attempt=attempt, wall_s=round(time.time() - started, 3),
                                      started=started))
            return
        inputs = derived.inputs.get(unit.program) or []
        inp = next((i for i in inputs if i.index == unit.slot), None)
        if inp is None:
            kind = self._locate_input_source(unit)
            why = (derived.unavailable.get(f"{unit.program}:{kind}") if kind else None) or \
                derived.unavailable.get(unit.program) or f"no input at slot {unit.slot} ({len(inputs)} derived)"
            self._write_row(self._row(unit, status="skipped", detail=why, run_id=run_id, attempt=attempt, started=started))
            return
        self._execute(unit, run_id, attempt, inp, derived, started)

    def _locate_input_source(self, unit: ProbeUnit) -> str | None:
        """A locate slot's declared derivation (`ProbeSpec.locate_layout`); None for other programs."""
        if unit.program != LOCATE:
            return None
        layout = self.plan.spec.locate_layout(unit.source, constituent_count(self.plan.tasks[unit.task_id]))
        return layout[unit.slot] if 0 <= unit.slot < len(layout) else None

    def _test_sources(self, unit: ProbeUnit) -> str | None:
        """The test tree a unit's program runs on (`TEST_SOURCES`), or None (the start state)."""
        return TEST_SOURCES[unit.source] if unit.program in TEST_TREE_PROGRAMS else None

    def _execute(self, unit: ProbeUnit, run_id: str, attempt: int, inp: ProbeInput, derived: Derived,
                 started: float) -> None:
        from .kernel_sandbox import KernelSandboxUnavailable
        from .programs import CHARS_PER_TOKEN, ProgramRuntime, locality_input_bound, program_provider_output_limit
        from .rlm_runtime import GatewaySubCallBridge

        task = self.plan.tasks[unit.task_id]
        spec = self.plan.program_specs[unit.program]
        tests = self._test_sources(unit)  # triage runs on the source's test tree (Q1's `failing_tests` context)
        try:
            ws = self._workspace(task, tree=tests or "start", test_files=derived.test_files)
        except KernelSandboxUnavailable as exc:
            self._fatal = self._fatal or ("sandbox_unavailable", type(exc).__name__)
            return
        except Exception as exc:  # noqa: BLE001 - the workspace (a test tree) could not be built: infrastructure
            self._write_row(self._row(unit, status="infra_error", run_id=run_id, attempt=attempt, started=started,
                                      detail=f"the {tests or 'start'} workspace could not be built ({type(exc).__name__})"))
            return
        for rel, src in inp.files.items():
            dest = ws / rel
            if not dest.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(Path(src).read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
        timeout = self.plan.spec.timeout_s(spec.limits.timeout_s, unit.locality)
        spec = with_timeout(spec, timeout)  # the unit's declared limit (unbounded: x unbounded_timeout_factor)
        lim = spec.limits
        bound = locality_input_bound(lim, unit.locality)
        client = UnitClient(self.deps.client_factory(), guard=self.deps.guard, label=unit.key, input_bound=bound,
                            lock=self._lock(self._client_locks, threading.get_ident()))
        bridge = GatewaySubCallBridge(
            ledger=self.deps.ledger, model=self.plan.sub_model, role="program_sub", task_id=unit.task_id,
            max_sub_calls=lim.max_sub_calls, max_output_tokens_per_call=program_provider_output_limit(lim),
            per_call_timeout_s=float(lim.timeout_s), gateway_client=client,
            system_prompt=(spec.contract.sub_call_contract.strip() if spec.contract else "") or "C11 program sub-call.",
            replayed=False, max_response_chars=lim.max_tokens_per_call * CHARS_PER_TOKEN)
        runtime = self.deps.runtime or ProgramRuntime()
        deadline = DeadlineCounter(bridge)
        error_text = ""
        try:
            res = runtime.execute(spec, args=dict(inp.args), workspace_root=ws, bridge=deadline, rollout_id=run_id,
                                  locality=unit.locality)
        except Exception as exc:  # noqa: BLE001 - the runtime itself failed (not the program): infrastructure
            res, error_text = None, f"{type(exc).__name__}: {exc}"
        if client.auth is not None:
            self._fatal = self._fatal or ("provider_auth", f"{type(client.auth).__name__}: {str(client.auth)[:300]}")
            return
        if client.shutdown or (self.deps.stop_event is not None and self.deps.stop_event.is_set()):
            return  # torn down by the stop request: pending
        err = str(getattr(res, "error", "") or error_text)
        if res is not None and (getattr(res, "sandboxed", True) is False or err.startswith("sandbox unavailable:")):
            self._fatal = self._fatal or ("sandbox_unavailable", "the program sandbox is unavailable")
            return  # fail closed: no score, no missing label; the unit stays pending
        private = self._write_private(unit, run_id, inp, derived, res, client, err)
        row = self._row(unit, status="completed", detail=None, run_id=run_id, attempt=attempt,
                        wall_s=round(time.time() - started, 3), started=started)
        row.update(program_hash=spec.content_hash, input_form=inp.input_form, input_origin=FE._label(inp.meta.get("origin")),
                   input_chars=inp.input_chars, subcalls_refused_deadline=deadline.refused,
                   private_record=str(private), cost_usd=round(client.cost_known, 6) if client.calls else 0.0,
                   cost_unknown_calls=client.cost_unknown)
        if client.capped:
            self._fatal = self._fatal or ("spend_capped", "the spend cap refused a sub-call")
            row.update(status="spend_capped", status_detail="the spend cap refused a sub-call: the partial result is discarded")
            self._write_row(row)
            return
        if res is None:
            row.update(status="infra_error", status_detail=f"the program runtime failed ({error_text.split(':', 1)[0]})")
            self._write_row(row)
            return
        counts = dict(getattr(res, "subcall_counts", {}) or {})
        checks = [reduce_probe_check(c, locality=unit.locality) for c in res.subcall_checks if isinstance(c, Mapping)]
        outcome = ("failed" if not res.ok else "abstained" if res.abstained else "accepted" if res.accepted
                   else "oracle_rejected")
        row.update(program_outcome=outcome, accepted=bool(res.accepted), abstained=bool(res.abstained),
                   oracle_verified=res.oracle_verified if isinstance(res.oracle_verified, bool) else None,
                   oracle_kind=FE._label(res.oracle_kind), subcalls_dispatched=FE._count(counts.get("subcalls_dispatched")),
                   subcalls_answered=FE._count(counts.get("subcalls_answered")),
                   subcalls_refused=FE._count(counts.get("subcalls_refused")), checks=checks,
                   checks_linked=sum(1 for c in checks if c["linked"]),
                   checks_semantic=sum(1 for c in checks if c["semantic"] is True),
                   limit_violations=len(getattr(res, "limit_violations", ()) or ()),
                   wall_s=float(res.wall_s) if isinstance(getattr(res, "wall_s", None), (int, float)) else row["wall_s"])
        if unit.program == TRIAGE:  # what the triage program reports it saw and asked about (counts only)
            out = res.output if isinstance(getattr(res, "output", None), Mapping) else {}
            row.update({k: FE._count(out.get(k)) for k in TRIAGE_COUNT_FIELDS})
        missing = dict(program_outcome=None, accepted=None, abstained=None, oracle_verified=None)  # P4: no outcome
        if client.transport_errors:
            row.update(status="infra_error", **missing,
                       status_detail=f"{client.transport_errors} sub-call(s) failed in transport: missing, never 0")
        elif not res.ok and err.startswith("sandbox unavailable or failed"):
            row.update(status="infra_error", status_detail="the program sandbox failed: missing, never 0", **missing)
        elif res.ok and res.abstained:
            row["status"] = "abstained"
        elif not res.ok:
            row["status_detail"] = f"the program failed on this input ({program_failure_kind(err)})"
        self._write_row(row)

    def _write_private(self, unit: ProbeUnit, run_id: str, inp: ProbeInput, derived: Derived, res: Any,
                       client: UnitClient, error: str) -> Path:
        """Everything a row leaves out (analysis-time labelling only): the input, the full program result (outputs,
        items, model and rule answers, ground truth), every sub-call's prompt and reply, the error text."""
        d = self._unit_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{run_id}.json"
        result = res.to_dict() if hasattr(res, "to_dict") else (dict(res.__dict__) if res is not None else None)
        _atomic_write_json(path, {
            "schema": PROBE_PRIVATE_SCHEMA, "unit_key": unit.key, "run_id": run_id, "task_id": unit.task_id,
            "input_source": unit.source, "program": unit.program, "locality": unit.locality, "replicate": unit.replicate,
            "input": inp.to_dict(), "derivation": str(self._inputs_dir(unit.task_id, unit.source) / "inputs.json"),
            "logs": list(derived.logs), "result": result, "subcalls": list(client.calls), "error": error,
            "recorded_at": _now_iso()})
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path

    def _row(self, unit: ProbeUnit, *, status: str, detail: str | None, run_id: str | None = None,
             attempt: int | None = None, wall_s: float | None = None, started: float | None = None) -> dict[str, Any]:
        task, spec, tree = self.plan.tasks[unit.task_id], self.plan.spec, self.plan.program_tree
        prog = self.plan.program_specs.get(unit.program)
        return {
            **dict.fromkeys(PROBE_ROW_FIELDS),
            "schema": PROBE_RUN_SCHEMA, "eval_id": spec.eval_id, "purpose": spec.purpose, "unit_key": unit.key,
            "schedule_index": unit.index, "block_index": unit.block_index, "position_in_block": unit.position_in_block,
            "propensity": unit.propensity, "task_id": task.task_id, "group_id": task.group_id,
            "lineage_group_ids": list(task.lineage_group_ids), "split": task.split.value, "panel": task.panel,
            "kind": task.kind, "constituents": list(task.constituents), "evaluation_only": task.evaluation_only,
            "pilot_development": task.pilot_development, "cg_role": FE._label(task.cg_role),
            "program": unit.program, "program_hash": prog.content_hash if prog is not None else None,
            "program_source": tree.tree_source, "tree_id": tree.tree_id, "tree_fingerprint": tree.fingerprint,
            "locality": unit.locality, "input_source": unit.source, "input_index": unit.slot, "replicate": unit.replicate,
            "timeout_s": (self.plan.spec.timeout_s(prog.limits.timeout_s, unit.locality) if prog is not None else None),
            "locate_input_source": self._locate_input_source(unit), "test_sources": self._test_sources(unit),
            "attempt": attempt, "run_id": run_id, "status": status, "status_detail": detail, "checks": [],
            "sub_call_model": self.plan.sub_model.canonical, "cost_unknown_calls": 0, "wall_s": wall_s,
            "infra_epoch": self.deps.infra_epoch, "started_at": _now_iso(started) if started is not None else None,
            "finished_at": _now_iso(), "recorded_at": _now_iso(),
        }

    # the end of an invocation

    def _finish(self, record: dict[str, Any], stop_reason: str | None) -> ProbeResult:
        from .runs import EXIT_DISK_LOW, EXIT_FAILED, EXIT_OK, EXIT_PROVIDER_AUTH, EXIT_REFUSED, EXIT_SPEND_CAP

        modified: list[str] = []
        states = dict(record.get("state_versions") or {})
        for path, sv in self.plan.state_versions.items():
            after = FE.state_tree_digest(sv.source)
            ok = after == states.get(path, {}).get("digest_before", sv.digest_before)
            states[path] = {**states.get(path, {}), "digest_after": after, "verified": ok}
            if not ok:
                modified.append(path)
        rows = final_probe_rows(read_jsonl(self.runs_path))
        totals = self.totals(rows)
        status = stop_reason or ("complete" if not totals["pending"] else "incomplete")
        if modified:
            status = "state_modified"
        exit_code = {"complete": EXIT_REFUSED if totals["refused"] else EXIT_OK, "spend_capped": EXIT_SPEND_CAP,
                     "provider_auth": EXIT_PROVIDER_AUTH,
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
        record.update(state_versions=states, totals=totals, by_program=self.by_program(rows), spent_usd=spent,
                      status=status, exit_code=exit_code, updated_at=now, invocations=inv)
        _atomic_write_json(self.record_path, record)
        from .durable import atomic_write_text

        atomic_write_text(self.out / "summary.md", render_probe_summary(record))
        if modified:
            raise StateVersionModified(f"state version(s) changed during the probe evaluation: {modified}")
        return ProbeResult(status=status, exit_code=exit_code, totals=totals, record=record)

    def totals(self, rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        counts = {s: 0 for s in PROBE_STATUSES}
        for u in self.plan.schedule:
            st = (rows.get(u.key) or {}).get("status")
            if st in counts:
                counts[st] += 1
        done = sum(counts[s] for s in TERMINAL_STATUSES)
        ran = counts["completed"] + counts["abstained"] + counts["infra_error"]
        return {"planned": len(self.plan.schedule), **counts, "pending": len(self.plan.schedule) - done,
                "infra_error_rate": round(counts["infra_error"] / max(1, ran), 4)}

    def by_program(self, rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        """Counts per (source, program, locality): units by status, sub-calls, checks and cost. No accuracy (the
        summary stays feasibility-only; outcomes are for the analysis)."""
        out: dict[str, Any] = {}
        for u in self.plan.schedule:
            key = f"{u.source}|{u.program}|{u.locality}"
            b = out.setdefault(key, {"planned": 0, **{s: 0 for s in PROBE_STATUSES}, "subcalls_dispatched": 0,
                                     "subcalls_answered": 0, "checks": 0, "checks_linked": 0, "cost_usd": 0.0})
            b["planned"] += 1
            r = rows.get(u.key)
            if r is None:
                continue
            if r.get("status") in b:
                b[r["status"]] += 1
            b["subcalls_dispatched"] += int(r.get("subcalls_dispatched") or 0)
            b["subcalls_answered"] += int(r.get("subcalls_answered") or 0)
            b["checks"] += len(r.get("checks") or ())
            b["checks_linked"] += int(r.get("checks_linked") or 0)
            b["cost_usd"] = round(b["cost_usd"] + float(r.get("cost_usd") or 0.0), 6)
        return dict(sorted(out.items()))


def render_probe_summary(record: Mapping[str, Any]) -> str:
    """`summary.md`: units by status, sub-calls, checks and cost per (source, program, locality). Never an accuracy."""
    t = record.get("totals") or {}
    lines = [f"# Probe evaluation `{record.get('eval_id')}`", "",
             f"- purpose: {record.get('purpose')}; status: {record.get('status')}; mode: {record.get('mode')}",
             f"- units: {t.get('planned')} planned; completed {t.get('completed')}, abstained {t.get('abstained')}, "
             f"skipped {t.get('skipped')}, infra_error {t.get('infra_error')}, refused {t.get('refused')}, spend_capped "
             f"{t.get('spend_capped')}, pending {t.get('pending')}",
             f"- infrastructure-failure rate (of units that ran): {t.get('infra_error_rate')}",
             f"- spend against the cap: {record.get('spent_usd')} USD (cap {record.get('cap_usd')}); sub-call model "
             f"`{record.get('sub_call_model')}`; infra epoch `{record.get('infra_epoch')}`", "",
             "| source | program | locality | planned | completed | abstained | skipped | infra_error | refused | "
             "sub-calls dispatched | answered | checks | linked | cost (USD) |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key, b in (record.get("by_program") or {}).items():
        src, prog, loc = key.split("|")
        lines.append(f"| {src} | {prog} | {loc} | {b['planned']} | {b['completed']} | {b['abstained']} | {b['skipped']} "
                     f"| {b['infra_error']} | {b['refused']} | {b['subcalls_dispatched']} | {b['subcalls_answered']} "
                     f"| {b['checks']} | {b['checks_linked']} | {b['cost_usd']:.4f} |")
    lines += ["", "Counts only: sub-call accuracy is computed by the analysis from `probe_runs.jsonl` (kernel checks) and "
                  "the private records (analysis-time labels), never here."]
    return "\n".join(lines) + "\n"


# ── spec builder (`evoh eval probe spec`) ────────────────────────────────────────────────────


def default_cache_roots() -> list[Path]:
    """The lid-eval streams' candidate-independent suite caches (`work/evoh-b/lid-eval/streams/*/cit`)."""
    base = FE.REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "streams"
    return sorted(p for p in base.glob("*/cit") if p.is_dir()) if base.is_dir() else []


def build_probe_spec(*, task_ids: Sequence[str] | None, source: str, manifests: Sequence[Path],
                     pool_manifests: Sequence[Path], task_roots: Sequence[Path], purpose: str, replicates: int, seed: int,
                     programs: Sequence[str] = (), localities: Sequence[str] = (), input_sources: Sequence[str] = (),
                     program_source: Any = "seed", caps: Mapping[str, int] | None = None,
                     cache_roots: Sequence[Path] | None = None, attempts: int | None = None,
                     replicates_by_program: Mapping[str, int] | None = None, replicates_scope: str | None = None,
                     unbounded_timeout_factor: float | None = None, bounded_timeout_factor: float | None = None,
                     splits: Sequence[str] = (), panels: Sequence[str] = (), kinds: Sequence[str] = (),
                     confirmatory: bool = False, analysis_code_sha256: str | None = None, eval_id: str | None = None,
                     limit: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """A probe spec with the task rows `evoh eval spec` builds (`frozen_eval.build_spec`). Returns `(spec, report)`.

    `replicates_by_program` None is the Stage A' design (`DEFAULT_REPLICATES_BY_PROGRAM` on the composite clusters, for
    the spec's programs); `{}` declares no override."""
    base, report = FE.build_spec(task_ids=task_ids, source=source, manifests=manifests, pool_manifests=pool_manifests,
                                 task_roots=task_roots, arms=(), purpose=purpose, replicates=replicates, seed=seed,
                                 splits=splits, panels=panels, kinds=kinds, confirmatory=confirmatory,
                                 analysis_code_sha256=analysis_code_sha256, limit=limit, probe_mode=True)
    spec: dict[str, Any] = {"schema": PROBE_SPEC_SCHEMA, "purpose": purpose, "confirmatory": bool(confirmatory),
                            "analysis_code_sha256": analysis_code_sha256, "seed": int(seed), "replicates": int(replicates),
                            "tasks": base["tasks"], "program_source": program_source,
                            "programs": list(programs or PROBE_PROGRAMS), "localities": list(localities or FE.PROGRAM_LOCALITIES),
                            "input_sources": list(input_sources or ("hidden_log",)), "caps": {**DEFAULT_CAPS, **dict(caps or {})},
                            "built_by": base["built_by"]}
    if "public_probe" in spec["input_sources"]:
        roots = list(cache_roots) if cache_roots is not None else default_cache_roots()
        spec["public_probe"] = {"cache_roots": [str(Path(r).resolve()) for r in roots],
                                "attempts": int(attempts or DEFAULT_PROBE_ATTEMPTS)}
    # declared, not implied: both localities get the same generous deadline (decision 3)
    spec["unbounded_timeout_factor"] = (unbounded_timeout_factor if unbounded_timeout_factor is not None
                                        else DEFAULT_UNBOUNDED_TIMEOUT_FACTOR)
    spec["bounded_timeout_factor"] = (bounded_timeout_factor if bounded_timeout_factor is not None
                                      else DEFAULT_BOUNDED_TIMEOUT_FACTOR)
    if replicates_by_program is None:
        replicates_by_program = {p: n for p, n in DEFAULT_REPLICATES_BY_PROGRAM.items() if p in spec["programs"]}
        replicates_scope = replicates_scope or "composite_clusters"
    if replicates_by_program:
        spec["replicates_by_program"] = dict(replicates_by_program)
        spec["replicates_scope"] = replicates_scope or "all"
    if eval_id:
        spec["eval_id"] = eval_id
    return spec, report
