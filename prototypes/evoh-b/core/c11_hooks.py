"""C11 program hooks: programs the harness runs at kernel-defined points of an executor run (pre-Stage-B Q2a).

Stage A showed the executor rarely chooses programs. A hook makes the harness invoke one: the sidecar runs the
named tree program through the same runtime, broker, ledger, sandbox, envelope and oracle gating as an
`evoh_program` call, and shows its verified result to the executor in a bounded block after the history.

**Policy file** `policies/c11_hooks.json` (a tree component, delivered to `.evoh/policies/c11_hooks.json`), schema
`C11_HOOKS_SCHEMA` (`evoh.c11_hooks/v1`); H0p's seed policy (pre-Stage-B decision 2b: only the triage hook; the
finish hook never ran in H0p, which delivers no C10 policy, and editors may still add it with one)::

    {"schema": "evoh.c11_hooks/v1",
     "hooks": [{"name": "triage_on_test_failure", "program": "triage_build_log",
                "trigger": "test_command_failed", "max_per_run": 3}],
     "max_injected_chars": 4000}

- Top-level keys: exactly `schema` (required, this schema), `hooks` (required, a list of at most one hook per
  trigger) and `max_injected_chars` (optional, default `DEFAULT_MAX_INJECTED_CHARS`, kernel bounds
  `MAX_INJECTED_CHARS_BOUNDS`).
- A hook: `name` (`HOOK_NAME_RE`, unique), `program` (a program of the same tree, both files present),
  `trigger` (one of `TRIGGERS`), `max_per_run` (an integer within the trigger's kernel bounds) and optional
  `enabled` (bool, default true). Unknown keys, wrong types and out-of-bound values are errors, never clamps.
- The program must accept the trigger's inputs: it declares at least one of the trigger's primary inputs, every
  input it REQUIRES is one the trigger offers, and the declared type of each offered input matches.
- `validate_c11_hooks_policy` is THE validator: tree validation (`harness_tree.validate_evoh_b_extensions`),
  archive admission and the sidecar at start-up use it; an invalid document is refused as a whole (no hooks).

**Triggers** (kernel-defined; editors choose which program a trigger runs, never new kinds):

| Trigger | Fires when | Inputs the kernel derives |
|---|---|---|
| `test_command_failed` | the sidecar observed one of the executor's test or build commands fail (a `compile` or `tests` verification with status failed) and the kernel's parse of its output holds a failure that is not a start-state failure (below) | `log_path`: the full output OpenCode saved for that command (when it truncated it), else `log_text`: the observed output |
| `finish_requested` | the executor finished a turn (the session is about to go idle: OpenCode's `experimental.idle`), before the session goes idle and so before the C10 decision | `class_name` (qualified) / `method_name` as `name(parameter types)` (naming the edited overload) of a production Java method the executor's change edited (body or signature), derived deterministically from the diff between the start state (snapshotted when the sidecar starts) and the workspace, and `same_change: true` |

No `task_start` trigger is provided: nothing at task start is a kernel-derived program input that does not come
from the task text. A test failure passes ONE log (`log_path` when the program declares it and OpenCode saved the
full output, else `log_text`); a finish request passes all three inputs. Programs run against the executor's
current workspace, as `evoh_program` calls do (their context, e.g. triage's `failing_tests`, resolves from it).

**Start-state failures (decision 2a).** The launcher passes the start state's failing tests as the forced
`baseline_failing_tests`: the failing tests of the pristine T0 baseline, which runs the VISIBLE suite on the task's
start-state workspace (the executor's own start state; hidden reference tests live outside it). The set never
depends on which tests are hidden (that would reveal them); a baseline whose run includes a hidden-only test, or a set
larger than `MAX_BASELINE_FAILURES`, is not passed (`launcher.visible_start_state_failures`). A failure
record of a test in that set (`is_baseline_failure`) is a start-state failure: a failing command whose parsed
failures are all start-state failures does not fire the hook (`skipped`, `baseline_only`: no program run, no
invocation used); a triage block shows only the new records (the program still reads the whole log), and an answer
listing only start-state failures shows nothing (`completed`, reason `baseline_only`). Without the setting (a task
kind without a Maven T0 baseline, or an unusable one) every failure counts as new, and the events say so.

**Caps.** `max_per_run` bounds a hook's program invocations per run; an invocation is journaled
(`HOOKS_JOURNAL`, under the run's sidecar data root) before the program runs, so the cap holds across sidecar
restarts. A trigger without input, a cap reached or a missing program is a recorded skip. Hook sub-calls go through
the run's sub-call envelope and the session's program dollar cap like the executor's own calls; the launcher
enlarges the envelope by the tree's hook demand (`hook_subcall_demand`: each enabled hook's `max_per_run` x its
program's `max_sub_calls`, e.g. 3 x 12 = 36 for H0p's seed triage hook), on top of the executor's own program
sub-calls.

**Wall time.** Hooks run inside the executor's episode (the run's wall timeout applies to each `opencode run`
episode, a C10 continuation included). Each hook program run is bounded by `hook_timeout_s`: the least of the
program's contract `timeout_s`, `HOOK_MAX_WALL_S` and the episode's remaining wall time (the launcher's forced
`run_wall_s`, from the episode's first model request) minus `HOOK_WALL_MARGIN_S`; below `HOOK_MIN_WALL_S` the
invocation is a recorded skip (`no_time`). Hook wall seconds are part of the coverage telemetry (`program_coverage`).

**Output and placement.** Only a verified answer reaches the executor. An abstention or an answer without a record
(`no_answer`), an answer whose records are all start-state failures (`baseline_only`), an oracle-rejected answer
or an execution error is withheld and recorded. Hook lines are built ONLY from values the kernel recomputes, never
from the program's own text (a hook may run an editor-written program, and the oracles check claims and pointers,
not prose): a verified `build_log_triage` answer shows the kernel's parse of the log (`parse_build_log`: record
keys, categories, exception types, resolved pointers) for the new records it listed, and the sub-model's fault site
only as the kernel-listed candidate it chose (`fault_site_candidates`); a verified `java_entry_point` answer at the
finish request shows the related methods it lists as the kernel re-parses them at their verified pointers, with the
kernel's relation (`java_method_declarations`, `kernel_relation`), never a sub-model judgement (decision 2c: the
same-change flag is measured, not shown); another oracle's verified answer to a test failure shows only the
workspace lines the kernel verified, and at a finish request nothing (`KERNEL_VIEW_ORACLES`). Each hook keeps one
slot, rendered as whole lines in ONE block (`HOOK_BLOCK_KEY`, C12 section
`hooks`) placed after the conversation history (the per-turn state placement: the system prompt and history
stay a cacheable prefix), capped at `max_injected_chars` by C12 (omissions logged as C12 omissions) or, with
C12 off, by the hook mechanism itself. A test-failure slot is shown from the next model request until the next
test or build result; a finish slot from the next turn until the next finish request.

**C10 interaction (B-6).** The finish hook runs only when C10 is active for the run: C10 on and a valid C10 policy
delivered by the tree, as the launcher froze it (it then passes the forced setting `c10_active: true`); otherwise
the finish request is skipped (`no_c10_policy`: no program, no sub-calls, no start-state snapshot), since no
result could ever reach the executor. It runs inside the plugin's idle hook, so it completes before the
session goes idle, i.e. before the runner's C10 decision. It never sends a prompt and never changes the
decision: if C10 continues, the continuation is the session's next turn and its requests carry the finish
slot (the related methods with the kernel's relations and verified declarations); if C10 accepts or
declares an invalid delivery, the run ends and the slot is recorded but never shown. So hooks
never add a continuation beyond C10's own budget. The hook runs at most once per turn (a second idle without a
render in between is skipped), and a later finish request replaces a slot that was shown.

Hooks run only in controlled runs (the sidecar's forced settings), only for sessions with `evoh_program`
(programs on), only when the tree delivers a valid policy, and never with the forced setting `c11_hooks: false`
(the `h0p-nohooks` arm) or the stream mechanism `c11_hooks` off. The policy is the launcher's validated tree's: the
launcher passes its digest (`policy_sha256`) as the forced `c11_hooks_sha256` ("" when the tree has none), and the
sidecar refuses (hooks off, recorded) a delivered or pinned document with another digest, or a run without one.

**A program and its hook entries are one component** for ablation, add-one contrasts and harmful-component
stripping: when a program is removed or reverted, `repair_hooks_for_programs` reverts each hook entry that no
longer names an accepting program to the fallback tree's entry for the same trigger (when that one is valid), else
drops it, so the tree stays valid; each repair is recorded by the caller.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import difflib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .records import canonical_json, sha256_text

C11_HOOKS_SCHEMA = "evoh.c11_hooks/v1"
TREE_C11_HOOKS_REL = "policies/c11_hooks.json"
DELIVERED_C11_HOOKS_REL = Path(".evoh") / "policies" / "c11_hooks.json"
SEED_C11_HOOKS_PATH = Path(__file__).resolve().parents[1] / "policies" / "c11_hooks.json"
HOOK_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_PROGRAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")  # `programs.PROGRAM_NAME_RE`
MAX_INJECTED_CHARS_BOUNDS = (500, 6_000)
DEFAULT_MAX_INJECTED_CHARS = 4_000
POLICY_KEYS = frozenset({"schema", "hooks", "max_injected_chars"})
HOOK_KEYS = frozenset({"name", "program", "trigger", "max_per_run", "enabled"})
REQUIRED_HOOK_KEYS = ("name", "program", "trigger", "max_per_run")
# Run journal (sidecar data root): the pinned policy and every invocation, written before the program runs.
HOOKS_JOURNAL = "c11_hooks.jsonl"
HOOKS_BASELINE = "c11_hooks_baseline.json.gz"
JOURNAL_SCHEMA = "evoh.c11_hook_journal/v1"
BASELINE_SCHEMA = "evoh.c11_hooks_baseline/v1"
# The injected block (one per request, after the history).
HOOK_BLOCK_KEY = "evoh.c11_hooks"
HOOK_BLOCK_SECTION = "hooks"
HOOK_BLOCK_HEADER = "EvoH program hooks (the harness ran these C11 programs; pointers verified; 'sub-model' = unverified judgement):"
MAX_TRIAGE_LINES = 12
MAX_FINISH_ENTRIES = 12
MAX_POINTER_LINES = 8
# The oracle whose verified answer a trigger's hook block re-derives from kernel values (any other: pointers only at a
# test failure, nothing at a finish request).
KERNEL_VIEW_ORACLES: Mapping[str, str] = {"test_command_failed": "build_log_triage", "finish_requested": "java_entry_point"}
# Wall bound of one hook program run (seconds): at most HOOK_MAX_WALL_S, and the episode's remaining wall time minus
# HOOK_WALL_MARGIN_S; under HOOK_MIN_WALL_S the invocation is skipped (`hook_timeout_s`).
HOOK_MAX_WALL_S = 120.0
HOOK_WALL_MARGIN_S = 60.0
HOOK_MIN_WALL_S = 10.0
_TYPE_ALIASES = {"str": "string", "text": "string", "boolean": "bool", "file": "path"}


@dataclass(frozen=True)
class TriggerSpec:
    """A kernel-defined hook trigger: the inputs it offers (name -> declared type), the inputs of which a program
    must declare at least one, the kernel bounds of `max_per_run`, `condition`: when the trigger can fire at all
    (one line for the editor surface; empty when always), and `shows`: what its hook block can show (one line for the
    editor surface; the kernel view of `KERNEL_VIEW_ORACLES`)."""

    name: str
    offers: Mapping[str, str]
    needs_one_of: tuple[str, ...]
    max_per_run: tuple[int, int]
    summary: str
    condition: str = ""
    shows: str = ""


TRIGGERS: Mapping[str, TriggerSpec] = {
    "test_command_failed": TriggerSpec(
        "test_command_failed", {"log_path": "path", "log_text": "string"}, ("log_path", "log_text"), (1, 4),
        "the executor ran a test or build command that failed; inputs: the saved full output (log_path) or the "
        "observed output (log_text)",
        "fires only when the command's output holds a failure that was not already failing in the start state's "
        "visible test run; otherwise it is skipped (`baseline_only`)",
        shows="for a verified `build_log_triage` answer, the kernel's own parse of the log for the NEW records it lists "
              "(categories, exception types, frames, and the sub-model's fault site as the kernel-listed candidate it "
              "chose; start-state failures are left out); for another oracle only the workspace lines the kernel "
              "verified; never an abstention, nor the program's own text"),
    "finish_requested": TriggerSpec(
        "finish_requested", {"class_name": "string", "method_name": "string", "same_change": "bool"}, ("class_name",),
        (1, 2),
        "the executor finished a turn, before the C10 decision; inputs: a production Java method the change edited "
        "(class_name, method_name with its parameter types) and same_change=true; shown in the C10 continuation turn only",
        "runs only when the tree also delivers a C10 policy (`policies/c10_work.json`) and C10 is on, since only a C10 "
        "continuation can show its result; otherwise it is skipped (`no_c10_policy`)",
        shows="for a verified `java_entry_point` answer, the related methods it lists with the kernel's relation, as the "
              "kernel re-reads their declarations (never a sub-model judgement such as `lm_same_change`, never a "
              "completeness claim); nothing for another oracle; never the program's own text"),
}


@dataclass(frozen=True)
class HookSpec:
    name: str
    program: str
    trigger: str
    max_per_run: int
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class C11HooksPolicy:
    hooks: tuple[HookSpec, ...]
    max_injected_chars: int
    sha256: str

    def hook_for(self, trigger: str) -> HookSpec | None:
        """The enabled hook of `trigger` (at most one per trigger), or None."""
        return next((h for h in self.hooks if h.trigger == trigger and h.enabled), None)

    def enabled_hooks(self) -> tuple[HookSpec, ...]:
        return tuple(h for h in self.hooks if h.enabled)

    def to_dict(self) -> dict[str, Any]:
        return {"schema": C11_HOOKS_SCHEMA, "hooks": [h.to_dict() for h in self.hooks],
                "max_injected_chars": self.max_injected_chars, "sha256": self.sha256}


def _norm_type(t: Any) -> str:
    s = str(t or "").strip().lower()
    return _TYPE_ALIASES.get(s, s)


def _inputs_of(declared: Any) -> list[tuple[str, str, bool]]:
    """`(name, type, required)` of a program's declared inputs (`ProgramContract.inputs`, `InputField`s or mappings)."""
    out: list[tuple[str, str, bool]] = []
    for f in declared or ():
        if isinstance(f, Mapping):
            out.append((str(f.get("name") or ""), _norm_type(f.get("type")), bool(f.get("required"))))
        else:
            out.append((str(getattr(f, "name", "")), _norm_type(getattr(f, "type", "")), bool(getattr(f, "required", False))))
    return out


def program_accepts_trigger(declared: Any, trigger: str) -> list[str]:
    """Why a program with `declared` inputs cannot serve `trigger` (empty: it can)."""
    spec = TRIGGERS[trigger]
    inputs = _inputs_of(declared)
    names = {n for n, _t, _r in inputs}
    errs: list[str] = []
    if not names & set(spec.needs_one_of):
        errs.append(f"declares none of the trigger's inputs {list(spec.needs_one_of)}")
    for name, typ, required in inputs:
        if required and name not in spec.offers:
            errs.append(f"requires input {name!r}, which trigger {trigger!r} does not provide (it offers {sorted(spec.offers)})")
        if name in spec.offers and typ and typ != spec.offers[name]:
            errs.append(f"declares {name!r} as {typ!r}; trigger {trigger!r} provides a {spec.offers[name]!r}")
    return errs


def validate_c11_hooks_policy(doc: Any, *, programs: Mapping[str, Any]) -> list[str]:
    """THE C11 hooks schema: every problem in a hooks document (empty list: valid).

    `programs` maps each program of the tree (or each delivered program) to its declared inputs
    (`ProgramContract.inputs`); a hook may name only those programs, and each must accept its trigger's inputs
    (`program_accepts_trigger`). Rules: module docstring.
    """
    if not isinstance(doc, Mapping):
        return [f"C11 hooks policy must be a JSON object, got {type(doc).__name__}"]
    errs: list[str] = []
    for key in sorted(doc, key=str):
        if key not in POLICY_KEYS:
            errs.append(f"unknown key {key!r}; allowed: {sorted(POLICY_KEYS)}")
    if doc.get("schema") != C11_HOOKS_SCHEMA:
        errs.append(f"schema must be {C11_HOOKS_SCHEMA!r}, got {doc.get('schema')!r}")
    if "max_injected_chars" in doc:
        v = doc["max_injected_chars"]
        lo, hi = MAX_INJECTED_CHARS_BOUNDS
        if isinstance(v, bool) or not isinstance(v, int):
            errs.append(f"max_injected_chars must be an integer in [{lo}, {hi}], got {v!r}")
        elif not lo <= v <= hi:
            errs.append(f"max_injected_chars={v} is outside the kernel bounds [{lo}, {hi}]")
    hooks = doc.get("hooks")
    if not isinstance(hooks, list):
        errs.append(f"hooks must be a list, got {type(hooks).__name__}")
        return errs
    if len(hooks) > len(TRIGGERS):
        errs.append(f"at most {len(TRIGGERS)} hooks (one per trigger), got {len(hooks)}")
    names: set[str] = set()
    triggers: set[str] = set()
    for i, h in enumerate(hooks):
        where = f"hooks[{i}]"
        if not isinstance(h, Mapping):
            errs.append(f"{where} must be an object")
            continue
        for key in sorted(h, key=str):
            if key not in HOOK_KEYS:
                errs.append(f"{where}: unknown key {key!r}; allowed: {sorted(HOOK_KEYS)}")
        for key in REQUIRED_HOOK_KEYS:
            if key not in h:
                errs.append(f"{where}: missing {key!r}")
        name = h.get("name")
        if "name" in h:
            if not isinstance(name, str) or not HOOK_NAME_RE.match(name):
                errs.append(f"{where}: name must match {HOOK_NAME_RE.pattern}, got {name!r}")
            elif name in names:
                errs.append(f"{where}: duplicate hook name {name!r}")
            else:
                names.add(name)
        if "enabled" in h and not isinstance(h["enabled"], bool):
            errs.append(f"{where}: enabled must be a boolean, got {h['enabled']!r}")
        trig = h.get("trigger")
        spec = TRIGGERS.get(trig) if isinstance(trig, str) else None
        if "trigger" in h:
            if spec is None:
                errs.append(f"{where}: unknown trigger {trig!r}; kernel triggers: {sorted(TRIGGERS)}")
            elif trig in triggers:
                errs.append(f"{where}: a second hook for trigger {trig!r} (one hook per trigger)")
            else:
                triggers.add(trig)
        if "max_per_run" in h:
            v = h["max_per_run"]
            lo, hi = spec.max_per_run if spec is not None else (1, max(s.max_per_run[1] for s in TRIGGERS.values()))
            if isinstance(v, bool) or not isinstance(v, int):
                errs.append(f"{where}: max_per_run must be an integer in [{lo}, {hi}], got {v!r}")
            elif not lo <= v <= hi:
                errs.append(f"{where}: max_per_run={v} is outside the kernel bounds [{lo}, {hi}] of trigger {trig!r}")
        prog = h.get("program")
        if "program" in h:
            if not isinstance(prog, str) or not _PROGRAM_NAME_RE.match(prog):
                errs.append(f"{where}: program must be a program name, got {prog!r}")
            elif prog not in programs:
                errs.append(f"{where}: program {prog!r} is not in the tree (programs: {sorted(programs) or 'none'})")
            elif spec is not None:
                errs.extend(f"{where}: program {prog!r} {e}" for e in program_accepts_trigger(programs[prog], str(trig)))
    return errs


def policy_sha256(doc: Mapping[str, Any]) -> str:
    return sha256_text(canonical_json(doc))[:16]


def c11_hooks_policy_from_doc(doc: Any, *, programs: Mapping[str, Any]) -> C11HooksPolicy:
    """The policy a valid document describes; raises `ValueError` listing every problem (refused as a whole)."""
    errs = validate_c11_hooks_policy(doc, programs=programs)
    if errs:
        raise ValueError("invalid C11 hooks policy: " + "; ".join(errs))
    hooks = tuple(HookSpec(name=str(h["name"]), program=str(h["program"]), trigger=str(h["trigger"]),
                           max_per_run=int(h["max_per_run"]), enabled=bool(h.get("enabled", True))) for h in doc["hooks"])
    return C11HooksPolicy(hooks=hooks, max_injected_chars=int(doc.get("max_injected_chars", DEFAULT_MAX_INJECTED_CHARS)),
                          sha256=policy_sha256(doc))


def tree_program_inputs(tree: Mapping[str, str]) -> dict[str, Any]:
    """Declared inputs of every program of a tree with both files (`programs/<name>/program.py` + `PROGRAM.md`)."""
    from .programs import parse_program_contract

    names = sorted({rel.split("/")[1] for rel in tree if rel.startswith("programs/") and rel.count("/") == 2})
    out: dict[str, Any] = {}
    for name in names:
        md = tree.get(f"programs/{name}/PROGRAM.md")
        if md is None or f"programs/{name}/program.py" not in tree:
            continue
        out[name] = parse_program_contract(md, name=name)[0].inputs
    return out


def validate_c11_hooks_in_tree(tree: Mapping[str, str]) -> list[str]:
    """Problems of the tree's `policies/c11_hooks.json` against the tree's own programs (empty when absent or valid)."""
    body = tree.get(TREE_C11_HOOKS_REL)
    if body is None:
        return []
    try:
        doc = json.loads(body)
    except json.JSONDecodeError as exc:
        return [f"not valid JSON: {exc.msg} (line {exc.lineno})"]
    return validate_c11_hooks_policy(doc, programs=tree_program_inputs(tree))


def seed_c11_hooks_text() -> str:
    """The seed hooks policy (H0p's `policies/c11_hooks.json`)."""
    if not SEED_C11_HOOKS_PATH.is_file() or SEED_C11_HOOKS_PATH.is_symlink():
        raise FileNotFoundError(f"seed C11 hooks policy missing: {SEED_C11_HOOKS_PATH}")
    return SEED_C11_HOOKS_PATH.read_text(encoding="utf-8")


# ── run journal (cap authority and the pinned policy) ─────────────────────────────────────────


def read_hook_journal(path: Path) -> list[dict[str, Any]]:
    """Rows of a run's hooks journal (torn or foreign lines skipped)."""
    p = Path(path)
    if not p.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("schema") == JOURNAL_SCHEMA:
            rows.append(row)
    return rows


def append_hook_journal(path: Path, row: Mapping[str, Any]) -> None:
    """Append one row (owner-only, flushed and fsynced: an invocation is durable before its program runs)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema": JOURNAL_SCHEMA, **dict(row)}, sort_keys=True, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def pinned_policy_doc(rows: Sequence[Mapping[str, Any]]) -> tuple[Any, str] | None:
    """`(doc, sha256)` of the first policy the run pinned, or None."""
    for r in rows:
        if r.get("event") == "policy_pinned" and "doc" in r:
            return r["doc"], str(r.get("sha256") or "")
    return None


def invocation_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        if r.get("event") == "invoked" and isinstance(r.get("hook"), str):
            out[r["hook"]] = out.get(r["hook"], 0) + 1
    return out


# ── inputs the kernel derives ────────────────────────────────────────────────────────────────


def test_failure_offers(*, output: str, saved_outputs: Sequence[str]) -> dict[str, Any]:
    """What `test_command_failed` offers: the saved full output (when OpenCode saved one) and the observed output."""
    offers: dict[str, Any] = {}
    if saved_outputs:
        offers["log_path"] = str(saved_outputs[0])
    if output.strip():
        offers["log_text"] = output
    return offers


def program_args(trigger: str, offers: Mapping[str, Any], declared: Any) -> dict[str, Any]:
    """The program's arguments. `finish_requested`: every offered input (`class_name`, `method_name` as
    `name(parameter types)`, `same_change: true`). `test_command_failed`: ONE log, the saved full output when the
    program declares `log_path`, else the observed `log_text` (both when it requires `log_text`)."""
    if trigger != "test_command_failed":
        return {k: v for k, v in offers.items() if v is not None}
    inputs = _inputs_of(declared)
    names = {n for n, _t, _r in inputs}
    args = {k: v for k, v in offers.items() if k in names and v is not None}
    if "log_path" in args and ("log_text", "string", True) not in inputs:
        args.pop("log_text", None)
    return args


def hook_timeout_s(contract_timeout_s: float, *, remaining_s: float | None) -> float | None:
    """The wall bound of one hook program run: the least of the program's contract `timeout_s`, `HOOK_MAX_WALL_S` and
    the episode's remaining wall time (`remaining_s`, None when unknown) minus `HOOK_WALL_MARGIN_S`. None when that
    leaves less than `HOOK_MIN_WALL_S` (the invocation is skipped: `no_time`)."""
    bound = min(float(contract_timeout_s), HOOK_MAX_WALL_S)
    if remaining_s is not None:
        bound = min(bound, float(remaining_s) - HOOK_WALL_MARGIN_S)
    return round(bound, 3) if bound >= HOOK_MIN_WALL_S else None


# ── start-state failures (decision 2a) ───────────────────────────────────────────────────────

MAX_BASELINE_FAILURES = 5_000  # bound of the forced `baseline_failing_tests` list


def test_identity(test_id: Any) -> tuple[str, str] | None:
    """(outer class, method) of a test id as Surefire XML (`pkg.Class#method`), a console result line
    (`pkg.Class.method`) or a parameterized or JUnit 5 name (`method[1]`, `method()`) prints it; None without one."""
    s = str(test_id or "").strip()
    cls, sep, meth = s.rpartition("#") if "#" in s else s.rpartition(".")
    meth = re.split(r"[\[(]", meth, maxsplit=1)[0].strip()
    cls = cls.split("$")[0].strip()
    return (cls, meth) if sep and cls and meth else None


def baseline_identities(test_ids: Sequence[Any]) -> frozenset[tuple[str, str]]:
    """The start state's failing tests (the forced `baseline_failing_tests`) as `test_identity` keys."""
    return frozenset(k for k in map(test_identity, test_ids) if k is not None)


def is_baseline_failure(rec: Any, baseline: frozenset[tuple[str, str]]) -> bool:
    """Whether a parsed failure record (`programs.BuildFailureRecord`) is a start-state failure: a test record of a
    test in `baseline` (same class and method; the simple class when one side names no package). A compiler record
    never is (the start state compiles)."""
    if rec.kind != "test" or not baseline:
        return False
    key = test_identity(rec.test)
    if key is None:
        return False
    if key in baseline:
        return True
    cls, meth = key
    return any(m == meth and ("." not in c or "." not in cls) and c.rsplit(".", 1)[-1] == cls.rsplit(".", 1)[-1]
               for c, m in baseline)


def failure_counts(log_text: str, baseline: frozenset[tuple[str, str]]) -> tuple[int, int]:
    """(records, start-state failures) of the kernel's parse of a build log (`programs.parse_build_log`)."""
    from .programs import parse_build_log

    records = parse_build_log(log_text)
    return len(records), sum(1 for r in records if is_baseline_failure(r, baseline))


def param_types(params: str) -> list[str]:
    """Erased simple parameter types of a declaration's parameter list (`Map<K, V> m, final int... xs` ->
    `["Map", "int..."]`), the form `locate_entry_points` accepts in `method_name(types)` to name one overload."""
    s = str(params or "")
    while re.search(r"<[^<>]*>", s):
        s = re.sub(r"<[^<>]*>", "", s)
    s = re.sub(r"@[\w.$]+(?:\([^)]*\))?", " ", s)
    out: list[str] = []
    for part in s.split(","):
        toks = [t for t in part.replace("...", "... ").split() if t != "final"]
        if len(toks) < 2:
            continue
        typ = "".join(toks[:-1])
        varargs = typ.endswith("...")
        simple = re.split(r"[.$]", typ[:-3] if varargs else typ)[-1]
        out.append(simple + "[]" * toks[-1].count("[]") + ("..." if varargs else ""))
    return out


def finish_offers(target: "EditedMethod") -> dict[str, Any]:
    """What `finish_requested` offers for one edited method: the (qualified) class, the method with its parameter
    types (so the program compares related entry points with the edited overload) and `same_change: true`."""
    return {"class_name": target.class_name, "method_name": f"{target.method_name}({', '.join(param_types(target.params))})",
            "same_change": True}


def missing_required(declared: Any, args: Mapping[str, Any]) -> list[str]:
    """Inputs the program requires that this invocation cannot provide (the hook is then skipped: no input)."""
    return [n for n, _t, required in _inputs_of(declared) if required and n not in args]


def _is_test_path(rel: str) -> bool:
    p = "/" + rel
    return "/src/test/" in p or "/test/" in p


_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)


@dataclass(frozen=True)
class EditedMethod:
    """A production Java method the executor's change edited: its body (`body`) or its signature (`signature`)."""

    file: str
    line: int
    class_name: str  # fully qualified when the file declares a package
    simple_class: str
    method_name: str
    change: str
    params: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def edited_methods(baseline: Mapping[str, str], current: Mapping[str, str], *, max_files: int = 200) -> list[EditedMethod]:
    """The production Java methods edited between `baseline` (the start state) and `current` (rel path -> text).

    Deterministic, from the diff hunks and the Java change model: unified diffs of the changed non-test `.java` files
    (`difflib`, 3 lines of context) are parsed into hunks (`change_model.parse_unified_diff`); each added line is
    mapped onto the innermost method declaration enclosing it in the file AFTER the change, each removed line onto the
    one enclosing it BEFORE the change (`change_model.java_method_ranges`, file content, never hunk headers). A
    method counts when a changed line falls in its body (`body`) or on its declaration line (`signature`) and a
    method of that name existed in the start state (a new method does not count; a deleted one has nothing to
    check); constructors never count. Ordered by file and declaration line, one per (class, method name): the
    program's inputs name a method, not an overload.
    """
    from .change_model import java_method_ranges, parse_unified_diff, primary_class_name

    changed = [rel for rel in sorted(current) if rel.endswith(".java") and not _is_test_path(rel)
               and baseline.get(rel) != current[rel]][:max_files]
    if not changed:
        return []
    parts: list[str] = []
    for rel in changed:
        parts.extend(difflib.unified_diff((baseline.get(rel) or "").splitlines(), current[rel].splitlines(),
                                          fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=3))
    _files, hunks, _declared, _api = parse_unified_diff("\n".join(parts) + "\n")

    def enclosing(ranges: Sequence[Any], line: int) -> Any:
        inside = [r for r in ranges if r.decl_line <= line <= r.body_end]
        return min(inside, key=lambda r: (r.body_end - r.decl_line, r.decl_line)) if inside else None

    out: dict[tuple[str, str], EditedMethod] = {}
    for rel in changed:
        post, pre = current[rel], baseline.get(rel) or ""
        stem = Path(rel).stem
        simple = primary_class_name(post, file_stem=stem)
        post_r = java_method_ranges(post, file_path=rel, class_name=simple)
        pre_r = java_method_ranges(pre, file_path=rel, class_name=primary_class_name(pre, file_stem=stem)) if pre else []
        existed = {r.signature.method_name for r in pre_r}
        hits: dict[int, str] = {}  # post declaration line -> "signature" | "body"

        def note(r: Any, change: str) -> None:
            if r is not None and r.signature.return_type != "<init>" and r.signature.method_name not in ("", simple) \
                    and r.signature.method_name in existed:
                hits[r.decl_line] = "signature" if "signature" in (change, hits.get(r.decl_line)) else "body"

        for h in (h for h in hunks if h.file_path == rel):
            for no in h.added_line_numbers:
                r = enclosing(post_r, no)
                note(r, "signature" if r is not None and no == r.decl_line else "body")
            for no in h.removed_line_numbers:
                old = enclosing(pre_r, no)
                if old is None:
                    continue
                same = [r for r in post_r if r.signature.method_name == old.signature.method_name]
                match = next((r for r in same if r.signature.params == old.signature.params), same[0] if same else None)
                note(match, "signature" if no == old.decl_line else "body")
        pkg = _PACKAGE_RE.search(post)
        fq = f"{pkg.group(1)}.{simple}" if pkg else simple
        by_line = {r.decl_line: r for r in post_r}
        for line in sorted(hits):
            sig = by_line[line].signature
            if (fq, sig.method_name) not in out:
                out[(fq, sig.method_name)] = EditedMethod(rel, line, fq, simple, sig.method_name, hits[line],
                                                          " ".join(sig.params.split()))
    return list(out.values())


# ── rendering: kernel-recomputed values only (whole lines) ─────────────────────────────────────
#
# A hook line never carries the program's own text (its `summary`, `reason`, `fallback`, `exception`, `message`, an
# entry's `class_name` or `params`, ...): the oracles check claims and pointers, not prose, and a hook may run an
# editor-written program. Each line is recomputed by the kernel after the oracle accepted the answer.

_POINTER_RE = re.compile(r"[\w$./-]+:\d+")


def _clip(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _head(hook: HookSpec, command: str = "") -> str:
    return f"- {hook.program} (hook `{hook.name}`) after the failing command" + (f" `{_clip(command, 80)}`" if command else "")


def _simple_type(name: Any) -> str:
    """The simple name of a parsed Java type name (`java.lang.AssertionError` -> `AssertionError`), else ""."""
    simple = re.split(r"[.$]", str(name or ""))[-1]
    return simple if re.fullmatch(r"[A-Za-z_][\w]*", simple) else ""


def triage_lines(hook: HookSpec, output: Mapping[str, Any], *, workspace_root: Path, log_text: str, command: str = "",
                 locality: str = "bounded", baseline: frozenset[tuple[str, str]] = frozenset()
                 ) -> tuple[list[str], dict[str, int]]:
    """Lines for a VERIFIED `build_log_triage` answer, from the kernel's own parse of the log the program read
    (`log_text`, as `programs.program_log_text` loads it) and of the workspace, for the NEW records the answer listed
    (log order; a start-state failure, `is_baseline_failure` against `baseline`, is left out): record key, rule
    category (`build_failure_category`), exception type, the first production frame and the first test frame
    (`_record_resolution`), and the sub-model's fault site only as the kernel-listed candidate (`fault_site_candidates`,
    site and pointer) it chose; the defect grouping is recomputed from those choices (`group_defects`). Nothing else
    of the answer is read. Returns `(lines, counts)`: `counts` = `{listed, shown, baseline}` (records the answer
    listed, shown, left out as start-state failures); no lines when nothing new is listed."""
    from .programs import (MainDeclarationIndex, _first_by_site, _java_package_paths, _record_resolution,
                           build_failure_category, collect_java_sources, failing_tests_context, fault_site_candidates,
                           group_defects, java_source_index, parse_build_log)

    root = Path(workspace_root).resolve()
    records = parse_build_log(log_text)
    listed = [f for f in output.get("failures") or () if isinstance(f, Mapping)]
    lm_of = {str(f.get("key") or ""): f.get("lm_fault_site") for f in listed}
    answered = [r for r in records if r.key in lm_of]
    shown = [r for r in answered if not is_baseline_failure(r, baseline)]
    counts = {"listed": len(answered), "shown": len(shown), "baseline": len(answered) - len(shown)}
    if not shown:
        return [], counts

    def named(lm: Any) -> str:
        frame = lm.get("frame") if isinstance(lm, Mapping) and not lm.get("abstained") else None
        return frame if isinstance(frame, str) else ""

    index = java_source_index(root)
    packages = _java_package_paths(index)
    tests_ctx: Mapping[str, Any] = {}
    main: Any = None
    if any(r.kind == "test" and named(lm_of[r.key]) not in ("", "NONE") for r in shown[:MAX_TRIAGE_LINES]):
        tests_ctx = failing_tests_context(log_text, root, index=index, locality=locality)
        main = MainDeclarationIndex.build(collect_java_sources(root)[0])
    old = sum(1 for r in records if is_baseline_failure(r, baseline))
    new = [r for r in records if not is_baseline_failure(r, baseline)]
    tests = sum(1 for r in new if r.kind == "test")
    lines = [f"{_head(hook, command)}: {len(new)} new failure record(s) in the log ({tests} failing test(s), "
             f"{len(new) - tests} compiler error(s)), as the kernel parses them"
             + (f"; {old} test(s) already failing in the start state are not shown" if old else "") + ":"]
    sites: list[tuple[str, str | None, str | None]] = []
    for rec in shown[:MAX_TRIAGE_LINES]:
        cat = build_failure_category(rec)
        res = _record_resolution(rec, index, packages)
        if rec.kind == "compile":
            lines.append(f"  - [{cat}] {_clip(rec.key, 160)}" + (f" at {res['location']}" if res["location"] else ""))
            continue
        exc = _simple_type(rec.exception)
        bits = [f"  - [{cat}] {_clip(rec.key, 120)}" + (f": {exc}" if exc else "")]
        if res["fault"] is not None:
            bits.append(f"first production frame {res['fault'][0]} at {res['fault'][1]}")
        if res["test"] is not None:
            bits.append(f"test line {res['test'][1]}")
        choice = named(lm_of[rec.key])
        cand = None
        if choice == "NONE":
            bits.append("sub-model fault site: none of the kernel-listed candidates")
        elif choice and main is not None:
            first = _first_by_site(fault_site_candidates(rec, index, packages, main, tests_ctx.get(rec.key)))
            cand = first.get(choice)
            if cand is not None and (res["fault"] is None or cand["site"] != res["fault"][0]):
                bits.append(f"sub-model fault site {cand['site']} at {cand['pointer']} (its choice among {len(first)} "
                            "kernel-listed candidate(s))")
        sites.append((rec.key, cand["site"] if cand else None, cand["pointer"] if cand else None))
        lines.append("; ".join(bits))
    if len(shown) > MAX_TRIAGE_LINES:
        lines.append(f"  - ... {len(shown) - MAX_TRIAGE_LINES} more record(s)")
    if len(sites) > 1:
        defects = group_defects(sites)
        if len(defects) < len(sites):
            parts = [f"{d['id']}: {', '.join(_clip(k, 60) for k in d['records'][:4])}"
                     + (f" -> {d['fault_site']['frame']}" if d["fault_site"]["frame"] != "NONE" else "") for d in defects[:8]]
            lines.append(f"  - defects (grouped by the sub-model's fault sites, {len(defects)}): " + "; ".join(parts))
    return lines, counts


def pointer_lines(hook: HookSpec, pointers: Sequence[str], *, workspace_root: Path, oracle: str, command: str = "") -> list[str]:
    """Lines for a verified answer to a test failure under an oracle without a kernel view (`KERNEL_VIEW_ORACLES`):
    only the workspace lines the kernel verified (re-checked here), never the answer's text."""
    from .programs import verify_path_line_pointers

    good, _bad = verify_path_line_pointers([str(p) for p in pointers], Path(workspace_root))
    good = [p for p in dict.fromkeys(good) if _POINTER_RE.fullmatch(p)]
    if not good:
        return []
    return [f"{_head(hook, command)}: its answer passed the kernel check `{_clip(oracle, 40)}`; the workspace lines it names:",
            *(f"  - {p}" for p in good[:MAX_POINTER_LINES]),
            *([f"  - ... {len(good) - MAX_POINTER_LINES} more"] if len(good) > MAX_POINTER_LINES else [])]


def finish_lines(hook: HookSpec, output: Mapping[str, Any], *, target: EditedMethod, workspace_root: Path,
                 verified_pointers: Sequence[str]) -> list[str]:
    """Lines for a VERIFIED `java_entry_point` answer: the related methods it lists, each as the declaration the
    kernel re-parses at its verified pointer (a direct member of the edited method's class) with the KERNEL's relation
    (`kernel_relation`: overload, delegate, ...), its erased parameter types and declaration line, in file order. No
    sub-model judgement is shown (the same-change flag `lm_same_change` is measured, never shown: decision 2c), nor
    a completeness claim; never the edited method itself (the kernel's `same_change_target`, or the same name and
    parameter types), nor an unrelated declaration. Empty when nothing related is listed."""
    from .programs import java_method_declarations, kernel_relation, same_change_target

    root = Path(workspace_root).resolve()
    types = param_types(target.params)
    target_ptr = same_change_target(root, target.class_name, target.method_name, tuple(types))
    verified = {str(p) for p in verified_pointers}
    decls_of: dict[str, list[Any]] = {}
    rows: dict[tuple[str, int], str] = {}
    for e in output.get("entry_points") or ():
        if not isinstance(e, Mapping):
            continue
        ptr = str(e.get("pointer") or f"{e.get('file')}:{e.get('line')}")
        m = re.fullmatch(r"([^:]+):(\d+)", ptr)
        if ptr not in verified or m is None:
            continue
        path = (root / m.group(1)).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.suffix != ".java":
            continue
        rel, line = path.relative_to(root).as_posix(), int(m.group(2))
        if rel not in decls_of:
            decls_of[rel] = java_method_declarations(path.read_text(encoding="utf-8", errors="replace"))
        decls = decls_of[rel]
        hit = next((d for d in decls if d.name == e.get("method") and d.owner == target.simple_class
                    and d.start_line <= line <= d.name_line), None)
        if hit is None or f"{rel}:{hit.name_line}" == target_ptr or (hit.name == target.method_name and param_types(hit.params) == types):
            continue
        same = sum(1 for d in decls if d.name == target.method_name and d.owner == target.simple_class)
        relation = kernel_relation(hit, target.method_name, same)
        if relation in ("unrelated", "target"):
            continue
        rows.setdefault((rel, hit.name_line), f"  - {target.simple_class}.{hit.name}({', '.join(param_types(hit.params))}) "
                                              f"[{relation}] at {rel}:{hit.name_line}")
    if not rows:
        return []
    lines = [f"- {hook.program} (hook `{hook.name}`) checked {target.simple_class}.{target.method_name}({', '.join(types)}), "
             f"which your change edited: {len(rows)} related method(s) (the kernel's relations and declarations; not a "
             "judgement that they need the same change):"]
    lines.extend(rows[k] for k in sorted(rows)[:MAX_FINISH_ENTRIES])
    if len(rows) > MAX_FINISH_ENTRIES:
        lines.append(f"  - ... {len(rows) - MAX_FINISH_ENTRIES} more")
    return lines


def bound_lines(lines: Sequence[str], budget: int) -> tuple[list[str], int]:
    """Whole lines in order while they fit `budget` chars (joined with newlines); returns (kept, omitted count).
    A cut slot ends with a marker line when the marker fits."""
    def marker(k: int) -> str:
        return f"  - ... {k} line(s) omitted (hook bound {budget} chars)"

    kept: list[str] = []
    used = 0
    for i, line in enumerate(lines):
        add = len(line) + (1 if kept else 0)
        if used + add <= budget:
            kept.append(line)
            used += add
            continue
        omitted = len(lines) - i
        while kept and used + 1 + len(marker(omitted)) > budget:
            used -= len(kept.pop()) + (1 if kept else 0)
            omitted += 1
        if kept:
            kept.append(marker(omitted))
        return kept, omitted
    return kept, 0


# ── coverage telemetry ──────────────────────────────────────────────────────────────────────


def program_coverage(program_calls: Sequence[Mapping[str, Any]],
                     hook_events: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Per run: program calls the executor chose vs calls hooks made, their sub-calls dispatched / answered, and their
    wall seconds (each record's `wall_s`: the program run, kernel input loading included). A record without
    `invoked_by` (written before hooks existed) is an executor call. For hooks also (decision 2a): the failure records
    their verified answers listed, showed and left out as start-state failures (`hook_records`), and the triggers
    skipped because every failure was a start-state failure (`baseline_only`, from `hook_events`)."""
    out: dict[str, Any] = {"executor_calls": 0, "hook_calls": 0, "by_hook": {},
                           "executor_subcalls_dispatched": 0, "executor_subcalls_answered": 0,
                           "hook_subcalls_dispatched": 0, "hook_subcalls_answered": 0,
                           "executor_wall_s": 0.0, "hook_wall_s": 0.0,
                           "hook_records_listed": 0, "hook_records_shown": 0, "hook_records_baseline": 0,
                           "hook_skipped_baseline_only": 0}
    for c in program_calls:
        if not isinstance(c, Mapping):
            continue
        by = str(c.get("invoked_by") or "executor")
        side = "hook" if by.startswith("hook:") else "executor"
        out[f"{side}_calls"] += 1
        if side == "hook":
            name = by.split(":", 1)[1]
            out["by_hook"][name] = out["by_hook"].get(name, 0) + 1
            shown = c.get("hook_records") if isinstance(c.get("hook_records"), Mapping) else {}
            for k in ("listed", "shown", "baseline"):
                out[f"hook_records_{k}"] += int(shown.get(k) or 0)
        out[f"{side}_subcalls_dispatched"] += int(c.get("subcalls_dispatched") or 0)
        out[f"{side}_subcalls_answered"] += int(c.get("subcalls_answered") or 0)
        wall = c.get("wall_s")
        if isinstance(wall, (int, float)) and not isinstance(wall, bool):
            out[f"{side}_wall_s"] = round(out[f"{side}_wall_s"] + float(wall), 3)
    out["hook_skipped_baseline_only"] = sum(1 for e in hook_events if isinstance(e, Mapping) and e.get("event") == "skipped"
                                            and e.get("reason") == "baseline_only")
    return out


def enabled_triggers(tree: Mapping[str, str]) -> frozenset[str]:
    """The triggers of the enabled hooks of a tree's valid hooks policy (empty when absent or invalid)."""
    body = tree.get(TREE_C11_HOOKS_REL)
    if body is None or validate_c11_hooks_in_tree(tree):
        return frozenset()
    return frozenset(str(h["trigger"]) for h in json.loads(body)["hooks"] if h.get("enabled", True))


def hook_subcall_demand(tree: Mapping[str, str], *, c10_active: bool = True) -> int:
    """Upper bound of the sub-calls a tree's enabled hooks can make in one run (sum of `max_per_run` x the program's
    `max_sub_calls`); 0 without a valid policy. Without `c10_active` the finish hook never runs and is not counted.
    For sizing a run's sub-call envelope (`sidecar.plan_subcall_envelope`)."""
    from .programs import load_program_from_tree

    body = tree.get(TREE_C11_HOOKS_REL)
    if body is None or validate_c11_hooks_in_tree(tree):
        return 0
    doc = json.loads(body)
    total = 0
    for h in doc["hooks"]:
        if h.get("enabled", True) and (c10_active or h["trigger"] != "finish_requested"):
            total += int(h["max_per_run"]) * int(load_program_from_tree(tree, h["program"]).limits.max_sub_calls)
    return total


# ── a program and its hook entries are one component (ablation, add-one, harmful-component strip) ──────────────


def repair_hooks_for_programs(tree: dict[str, str], *, fallback: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Keep `tree`'s hooks policy valid after a program it names was removed or reverted (an ablation, an add-one
    contrast or a harmful-component strip changed `programs/<name>/` but not the policy). Each hook entry whose
    program is no longer in the tree, or no longer accepts its trigger's inputs, is reverted to `fallback`'s entry for
    the same trigger when that entry is valid in `tree`, else dropped; the rest of the document is kept. Mutates
    `tree` and returns one record per repaired entry (`{path, hook, trigger, program, action, reason[, to_program]}`)
    for the caller to log. Changes nothing (returns []) when the policy is absent or valid, or when the repaired
    document would still be invalid (it is invalid for another reason, which the caller's validation reports)."""
    body = tree.get(TREE_C11_HOOKS_REL)
    if body is None or not validate_c11_hooks_in_tree(tree):
        return []
    try:
        doc = json.loads(body)
    except json.JSONDecodeError:
        return []
    if not isinstance(doc, Mapping) or not isinstance(doc.get("hooks"), list):
        return []
    programs = tree_program_inputs(tree)

    def problem(h: Any) -> str:
        """Why an entry no longer names an accepting program ("" when it does, or is malformed in another way)."""
        if not isinstance(h, Mapping) or h.get("trigger") not in TRIGGERS:
            return ""
        prog = h.get("program")
        if not isinstance(prog, str) or not _PROGRAM_NAME_RE.match(prog):
            return ""
        if prog not in programs:
            return f"program {prog!r} is not in the tree"
        errs = program_accepts_trigger(programs[prog], str(h["trigger"]))
        return f"program {prog!r} {errs[0]}" if errs else ""

    fb: dict[str, Mapping[str, Any]] = {}
    try:
        fb_doc = json.loads((fallback or {}).get(TREE_C11_HOOKS_REL) or "null")
    except json.JSONDecodeError:
        fb_doc = None
    if isinstance(fb_doc, Mapping) and isinstance(fb_doc.get("hooks"), list):
        fb = {str(h.get("trigger")): h for h in fb_doc["hooks"] if isinstance(h, Mapping)}
    hooks: list[Any] = []
    notes: list[dict[str, Any]] = []
    for h in doc["hooks"]:
        why = problem(h)
        if not why:
            hooks.append(h)
            continue
        note = {"path": TREE_C11_HOOKS_REL, "hook": h.get("name"), "trigger": h["trigger"], "program": h["program"], "reason": why}
        alt = fb.get(str(h["trigger"]))
        if alt is not None and isinstance(alt.get("program"), str) and alt["program"] in programs and not problem(alt):
            hooks.append(dict(alt))
            notes.append({**note, "action": "reverted", "to_program": alt["program"]})
        else:
            notes.append({**note, "action": "dropped"})
    repaired = {**doc, "hooks": hooks}
    if not notes or validate_c11_hooks_policy(repaired, programs=programs):
        return []
    # Back to exactly the fallback's document: its text, so the component's content equals the fallback's.
    same = isinstance(fb_doc, Mapping) and canonical_json(repaired) == canonical_json(fb_doc)
    tree[TREE_C11_HOOKS_REL] = str((fallback or {})[TREE_C11_HOOKS_REL]) if same else json.dumps(repaired, indent=2) + "\n"
    return notes
