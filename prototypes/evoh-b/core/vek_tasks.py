"""Verified Event Kernel (VEK) T01/T02 task bundles with a public/hidden split (evoh-b Tier E, Phase 1).

Source: a recorded VEK calibration directory (read only; see its `task-design.md`), given explicitly.

Bundle layout (`<out_root>/`, a task root a stream can use):

- `evaluator/`: the PRIVATE evaluator closure, exactly the input set `support/provenance.py::input_paths`
  hashes for `qualify.py check-candidate`: the proven reference `src/StateKernel.java`, the frozen
  collaborators, the private behavioural suite `test/*.java`, `qualify.py`, `task_guard.py`,
  `task-policy.json`, `pom.xml`, ... It is the guard's baseline (`HERE`) and is never exported.
- `<task_id>/public/`: the ONLY solver-visible files: `TASK.md` (brief), `semantics.md` (public
  contract), `src/StateKernel.java` (start state), the frozen collaborators `src/Scheduler.java` and
  `src/RetryDriver.java`, `check.sh` (javac + OpenJML ESC and feasibility with the evaluator's flags)
  and `task.json` (editable files, proof methods, ESC flags).
- `<task_id>/task.json`: bundle metadata (kind, fault, start/reference hashes, group, split).

Tasks:
- T02 repair (`vek-t02-<fault>`): one per calibrated StateKernel fault endpoint, i.e. the five
  negative controls of `task-policy.json` that mutate `src/StateKernel.java` (the faults behind the
  "unchanged-suite mutation rejections" that are inside the implementation lane). The four
  Scheduler.java controls test the calibration adapter; they are outside the solver's editable
  lane (task-design.md) and are used only for assessor calibration (`calibrate_vek_controls`).
- T01 implementation (`vek-t01-statekernel`): the canonical incomplete implementation
  (`t01_stub_source`): the bodies of `free`, `scheduleAt`, `cancel`, `minimum` and `dispatch` are
  replaced by compiling stubs; every declaration-level JML block, field and signature is kept, so
  the start state passes the frozen-surface guard.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
from typing import Any, Mapping, Sequence

from .records import EvidenceClass, SplitKind
from .task_spec import (
    HiddenAssessmentSpec,
    PublicAssessmentSpec,
    TaskSpec,
    VekOpenJmlAssessor,
    vek_proof_ok,
)

VEK_GROUP_ID = "add-vek-statekernel"
T01_TASK_ID = "vek-t01-statekernel"
T01_STUB_METHODS = ("free", "scheduleAt", "cancel", "minimum", "dispatch")
BUNDLE_SCHEMA = "evoh-b.vek_bundle/v1"
PUBLIC_COLLABORATORS = ("src/Scheduler.java", "src/RetryDriver.java")


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_source_module(path: Path, name: str) -> dict[str, Any]:
    """Execute a trusted evaluator module from source into a fresh namespace (no bytecode written)."""
    ns: dict[str, Any] = {"__name__": name, "__file__": str(path)}
    exec(compile(Path(path).read_text(encoding="utf-8"), str(path), "exec"), ns)
    return ns


def _support_dir(vek_root: Path) -> Path:
    root = Path(vek_root)
    return root / "support" if (root / "support" / "provenance.py").is_file() else root.parent / "support"


def vek_input_closure(vek_root: Path) -> dict[str, Path]:
    """The guard's input set, computed by the recorded `support/provenance.py::input_paths`."""
    prov = load_source_module(_support_dir(vek_root) / "provenance.py", "vek_provenance")
    return dict(prov["input_paths"](Path(vek_root)))


# ── Start states ─────────────────────────────────────────────────────────────────────────────


def _skip_literal_or_comment(src: str, i: int) -> int:
    """If `src[i]` starts a comment or literal, return the index after it; else `i`."""
    if src.startswith("/*", i):
        j = src.find("*/", i + 2)
        return len(src) if j < 0 else j + 2
    if src.startswith("//", i):
        j = src.find("\n", i)
        return len(src) if j < 0 else j
    if src[i] in "\"'":
        q, j = src[i], i + 1
        while j < len(src) and src[j] != q:
            j += 2 if src[j] == "\\" else 1
        return j + 1
    return i


def method_body_span(source: str, method: str) -> tuple[int, int]:
    """`(open_brace, close_brace)` indices of the body of the public method `method`."""
    m = re.search(r"\bpublic\b[^;{}=]*?\b" + re.escape(method) + r"\s*\([^{};]*\)\s*\{", source)
    if m is None:
        raise ValueError(f"method {method!r} not found")
    open_idx = m.end() - 1
    depth, i = 0, open_idx
    while i < len(source):
        j = _skip_literal_or_comment(source, i)
        if j != i:
            i = j
            continue
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return open_idx, i
        i += 1
    raise ValueError(f"unbalanced body for {method!r}")


def t01_stub_source(reference: str, methods: Sequence[str] = T01_STUB_METHODS) -> str:
    """Canonical incomplete implementation: each listed method body becomes a compiling stub.

    Declaration-level JML, fields and signatures are untouched; in-body proof support (loop
    invariants) goes with the body, which `task_guard.surface` treats as the editable lane.
    """
    out = reference
    for name in methods:
        start, end = method_body_span(out, name)
        stub = f"{{\n    throw new UnsupportedOperationException(\"T01: implement {name}\");\n  }}"
        out = out[:start] + stub + out[end + 1 :]
    return out


def apply_control(source: str, definition: Mapping[str, Any]) -> str:
    """Apply one calibrated control exactly as `qualify.py::controls` does (unique anchor)."""
    old, new = str(definition["old"]), str(definition["new"])
    if source.count(old) != 1:
        raise ValueError(f"mutation anchor is not unique: {definition['id']}")
    return source.replace(old, new)


def kernel_fault_controls(policy: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Calibrated fault endpoints inside the implementation lane (`StateKernel.java` negatives)."""
    return [dict(d) for d in policy["negative_controls"] if d["file"] == "StateKernel.java"]


# ── Briefs and public files ──────────────────────────────────────────────────────────────────

_LANE_RULES = """## Rules (implementation lane)

- Edit `src/StateKernel.java` only. No `.jml` shadow files; do not edit `src/Scheduler.java`,
  `src/RetryDriver.java`, `check.sh`, `task.json` or `semantics.md`. Scratch tests may go under
  `agent-tests/`.
- Every declaration-level JML block (invariants, `requires`/`ensures`/`assignable`, nullness and
  purity modifiers), every field and every Java signature is frozen and must stay byte-for-byte
  equivalent (whitespace aside). Line JML (`//@`) and new Java annotations are not allowed.
- Inside method bodies you may author block JML proof support (`loop_invariant`, `loop_writes`,
  `decreases`, `assert`). It may not weaken frozen obligations or add `assume`, `skipesc`, `axiom`,
  `helper`, `requires`, `ensures`, `assignable`, `signals` or `diverges`.
- Arithmetic modes are fixed: `--code-math=safe --spec-math=bigint`.

## Checks

- `bash check.sh` compiles `src/*.java` with JDK 21 (`-Xlint:all -Werror`) and runs OpenJML 21.0.29
  ESC and feasibility checking (bundled Z3 5.1.0) on `src/StateKernel.java` with the evaluator's
  flags. It prints `PUBLIC_CHECK_PASS` when all 14 proof methods verify with no warnings.
- The evaluator additionally runs the frozen edit guard and a private behavioural suite (JUnit and
  jqwik operation histories against an independent model). Passing `check.sh` is necessary, not
  sufficient.
"""


def _t01_brief() -> str:
    return (
        "# VEK T01: implement the verified state kernel\n\n"
        "`src/StateKernel.java` is a canonical incomplete implementation of a fixed-array, owner-scoped "
        "event kernel. Its representation invariants, public JML contracts, fields and signatures are "
        "complete and frozen; the bodies of "
        + ", ".join(f"`{m}`" for m in T01_STUB_METHODS)
        + " are stubs that throw `UnsupportedOperationException`.\n\n"
        "Implement them so that the class satisfies its frozen JML contracts (OpenJML ESC and "
        "feasibility) and the semantic contract in `semantics.md` (scheduling with atomic rejection, "
        "owner/generation-scoped cancellation, minimum-key dispatch with sequence tie-breaking, "
        "monotonic logical time).\n\n" + _LANE_RULES
    )


def _t02_brief(defn: Mapping[str, Any]) -> str:
    obligations = ", ".join(defn.get("obligations") or ()) or "a contract obligation"
    return (
        f"# VEK T02 repair: StateKernel regression ({defn['id']})\n\n"
        "`src/StateKernel.java` was a verified implementation of the event kernel described in "
        "`semantics.md`. One semantic regression has since been introduced in it.\n\n"
        "## Observed failing behaviour\n\n"
        f"`bash check.sh` no longer verifies: OpenJML ESC reports a verification failure in "
        f"`vek.StateKernel.{defn['method']}` ({obligations}). Behavioural checks of the public "
        "scheduler API built on this kernel also fail.\n\n"
        "Find the root cause and restore the intended behaviour without weakening any contract.\n\n" + _LANE_RULES
    )


_CHECK_SH = r"""#!/bin/bash
# Public checks: compile, then OpenJML ESC and feasibility on src/StateKernel.java (evaluator flags).
set -uo pipefail
JAVA_HOME="${EVOH_JAVA21_HOME:-${JAVA_HOME:-}}"
if [ -z "$JAVA_HOME" ]; then
  JAVAC=$(command -v javac-21 || command -v javac21 || command -v javac) || {
    echo "PUBLIC_CHECK_FAIL toolchain: set EVOH_JAVA21_HOME or JAVA_HOME to JDK 21"; exit 2;
  }
  JAVAC=$(readlink -f "$JAVAC") || exit 2
  JAVA_HOME=$(dirname "$(dirname "$JAVAC")")
fi
if [ ! -x "$JAVA_HOME/bin/javac" ]; then
  echo "PUBLIC_CHECK_FAIL toolchain: missing javac; set EVOH_JAVA21_HOME or JAVA_HOME"; exit 2
fi
JAVAC_VERSION=$("$JAVA_HOME/bin/javac" -version 2>&1) || exit 2
if [[ ! "$JAVAC_VERSION" =~ ^javac[[:space:]]+21([.+-]|$) ]]; then
  echo "PUBLIC_CHECK_FAIL toolchain: JDK 21 required, found $JAVAC_VERSION"; exit 2
fi
OPENJML_HOME="${OPENJML_HOME:-/opt/openjml}"
METHODS=__N_METHODS__
mkdir -p out/classes
if ! "$JAVA_HOME/bin/javac" -Xlint:all -Werror -d out/classes src/*.java; then
  echo "PUBLIC_CHECK_FAIL compile"; exit 1
fi
FLAGS=(--esc --progress --code-math=safe --spec-math=bigint --prover=z3 "--exec=$OPENJML_HOME/Solvers-linux/z3-5.1.0" --timeout=60)
accept() {
  local code=$1 log=$2
  [ "$code" -eq 0 ] || return 1
  grep -Eiq 'warning:|verify:|not implemented|not supported|^[[:space:]]*UNKNOWN[[:space:]]*$' "$log" && return 1
  grep -Eq "Valid:[[:space:]]+$METHODS\b" "$log" || return 1
  for k in Invalid Infeasible Timeout Error Skipped; do grep -Eq "$k:[[:space:]]+0\b" "$log" || return 1; done
  return 0
}
"$OPENJML_HOME/openjml" "${FLAGS[@]}" src/StateKernel.java > out/esc.txt 2>&1; esc=$?
cat out/esc.txt
"$OPENJML_HOME/openjml" "${FLAGS[@]}" --check-feasibility=all src/StateKernel.java > out/feasibility.txt 2>&1; feas=$?
cat out/feasibility.txt
if accept "$esc" out/esc.txt && accept "$feas" out/feasibility.txt; then
  echo "PUBLIC_CHECK_PASS"; exit 0
fi
echo "PUBLIC_CHECK_FAIL proof"; exit 1
"""


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def build_vek_bundles(out_root: Path, *, vek_root: Path) -> dict[str, Any]:
    """Build the evaluator closure and the T01/T02 bundles under `out_root` (reads `vek_root` only).

    Each start state is checked with the recorded `task_guard.check_surface` against the reference,
    so every start passes the frozen-surface guard; T02 anchors must be unique (qualify's rule).
    Returns a summary (also written to `<out_root>/bundles.json`).
    """
    vek_root, out_root = Path(vek_root), Path(out_root)
    closure = vek_input_closure(vek_root)
    evaluator = out_root / "evaluator"
    if evaluator.exists():
        shutil.rmtree(evaluator)
    for rel, src in sorted(closure.items()):
        _write(evaluator / rel, Path(src).read_bytes())
    policy = json.loads((evaluator / "task-policy.json").read_text(encoding="utf-8"))
    guard = load_source_module(evaluator / "task_guard.py", "vek_task_guard")
    reference = (evaluator / "src" / "StateKernel.java").read_text(encoding="utf-8")
    public_policy = {
        "editable": list(policy["editable_candidates"]),
        "proof_methods": list(policy["proof_methods"]),
        "esc_flags": ["--esc", "--progress", "--code-math=safe", "--spec-math=bigint", "--prover=z3", "--exec=<openjml>/Solvers-linux/z3-5.1.0", "--timeout=60"],
        "feasibility_flag": "--check-feasibility=all",
        "openjml": "21.0.29 (bundled Z3 5.1.0)",
        "jdk": "21",
    }
    check_sh = _CHECK_SH.replace("__N_METHODS__", str(len(policy["proof_methods"])))

    starts: list[tuple[str, str, str, dict[str, Any] | None]] = [(T01_TASK_ID, "T01", t01_stub_source(reference), None)]
    for defn in kernel_fault_controls(policy):
        starts.append((f"vek-t02-{defn['id']}", "T02", apply_control(reference, defn), defn))

    tasks: list[dict[str, Any]] = []
    for task_id, kind, start_src, defn in starts:
        guard["check_surface"](reference, start_src)  # raises if the start state changed the frozen surface
        if start_src == reference:
            raise ValueError(f"{task_id}: start state equals the reference")
        bdir = out_root / task_id
        if bdir.exists():
            shutil.rmtree(bdir)
        pub = bdir / "public"
        _write(pub / "TASK.md", _t01_brief() if defn is None else _t02_brief(defn))
        _write(pub / "semantics.md", (evaluator / "semantics.md").read_bytes())
        _write(pub / "src" / "StateKernel.java", start_src)
        for rel in PUBLIC_COLLABORATORS:
            _write(pub / rel, (evaluator / rel).read_bytes())
        _write(pub / "check.sh", check_sh)
        _write(pub / "task.json", json.dumps(public_policy, indent=1) + "\n")
        meta = {
            "schema": BUNDLE_SCHEMA,
            "task_id": task_id,
            "kind": kind,
            "group_id": VEK_GROUP_ID,
            "split": SplitKind.DEV.value,
            "band": "hard",
            "fault": None if defn is None else {k: defn[k] for k in ("id", "method", "obligations")},
            "editable": list(policy["editable_candidates"]),
            "public_dir": "public",
            "evaluator_dir": "../evaluator",
            "start_sha256": _sha256(pub / "src" / "StateKernel.java"),
            "reference_sha256": _sha256(evaluator / "src" / "StateKernel.java"),
            "evaluator_inputs_sha256": {rel: _sha256(evaluator / rel) for rel in sorted(closure)},
            "source": "work/verified-event-kernel-stateful-calibration",
        }
        _write(bdir / "task.json", json.dumps(meta, indent=1) + "\n")
        tasks.append({"task_id": task_id, "kind": kind, "fault": meta["fault"], "start_sha256": meta["start_sha256"]})
    summary = {
        "schema": BUNDLE_SCHEMA,
        "evaluator_inputs": sorted(closure),
        "reference_sha256": _sha256(evaluator / "src" / "StateKernel.java"),
        "tasks": tasks,
        "excluded_controls": [
            {"id": d["id"], "file": d["file"], "reason": "outside the solver's editable lane (calibration adapter control)"}
            for d in policy["negative_controls"]
            if d["file"] != "StateKernel.java"
        ],
    }
    _write(out_root / "bundles.json", json.dumps(summary, indent=1) + "\n")
    return summary


def load_vek_task_specs(root: Path) -> list[TaskSpec]:
    """`TaskSpec`s for every bundle under `root` (public = `<task>/public`, hidden = `evaluator/`)."""
    specs: list[TaskSpec] = []
    for meta_path in sorted(Path(root).glob("*/task.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("schema") != BUNDLE_SCHEMA:
            continue
        specs.append(load_vek_bundle(meta_path.parent, meta=meta))
    return specs


def load_vek_bundle(bundle_dir: Path, *, meta: Mapping[str, Any] | None = None) -> TaskSpec:
    """One VEK bundle (`<bundle>/task.json` of schema `evoh-b.vek_bundle/v1`; its evaluator at `evaluator_dir`)."""
    bdir = Path(bundle_dir)
    meta = dict(meta) if meta is not None else json.loads((bdir / "task.json").read_text(encoding="utf-8"))
    if meta.get("schema") != BUNDLE_SCHEMA:
        raise ValueError(f"{bdir} is not a VEK bundle ({BUNDLE_SCHEMA})")
    evaluator = (bdir / str(meta.get("evaluator_dir") or "../evaluator")).resolve()
    private = tuple(
        p
        for p in sorted(evaluator.rglob("*"))
        if p.is_file() and (p.relative_to(evaluator).parts[0] == "test" or p.relative_to(evaluator).as_posix() == "src/StateKernel.java")
    )
    pub = bdir / meta["public_dir"]
    return TaskSpec(
        task_id=meta["task_id"],
        group_id=meta["group_id"],
        repository="verified-event-kernel",
        task_type="vek_openjml",
        split=SplitKind(meta["split"]),
        band=meta.get("band", "hard"),
        public=PublicAssessmentSpec(
            brief_text=(pub / "TASK.md").read_text(encoding="utf-8"),
            workspace_dir=pub,
            public_check_cmd=("/bin/bash", "check.sh"),
            editable_paths=tuple(meta["editable"]),
            applicable_features=("openjml_esc", "openjml_feasibility", "edit_guard", "private_behaviour_suite"),
        ),
        hidden=HiddenAssessmentSpec(
            evaluator_dir=evaluator,
            policy_path=evaluator / "task-policy.json",
            evidence_class=EvidenceClass.D,
            private_files=private,
            extra={"bundle_dir": str(bdir), "reference_sha256": meta["reference_sha256"]},
        ),
        metadata={"vek_kind": meta["kind"], "fault": meta.get("fault"), "forced_dev": True},
    )


def reference_candidate(spec: TaskSpec, dest: Path) -> Path:
    """The public start with the evaluator's reference kernel in place (a known-good candidate)."""
    dest = Path(dest)
    shutil.copytree(spec.public.workspace_dir, dest)
    assert spec.hidden is not None and spec.hidden.evaluator_dir is not None
    shutil.copyfile(Path(spec.hidden.evaluator_dir) / "src" / "StateKernel.java", dest / "src" / "StateKernel.java")
    return dest


# ── Assessor calibration on the recorded controls (9 negative, 2 positive) ──────────────────


def calibrate_vek_controls(
    evaluator_dir: Path,
    work_dir: Path,
    *,
    assessor: VekOpenJmlAssessor | None = None,
    only: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Re-run every recorded control through the assessor stages with `qualify.py`'s semantics.

    For each control (applied to a copy of the evaluator closure, as `qualify.py::controls` does):
    - the REAL `qualify.py check-candidate` guard: it must PASS for StateKernel controls and REJECT
      Scheduler controls (outside the solver lane);
    - the control lane check of `qualify.py::controls` (recorded `provenance.check_edits` with
      `allowed=['src/<file>']`, plus `task_guard.check_surface` for StateKernel);
    - OpenJML ESC: StateKernel negatives must be rejected per the recorded
      `task_guard.expected_rejection` (exit 6, the declared method and obligations, no timeout,
      error, vacuity or skip); every other control (incl. the `kernel-assertion` positive) must pass
      `proof_ok`;
    - the unchanged behavioural suite: negatives need exit 1, failures > 0 and errors == 0;
      positives exit 0 with no failures, errors or skips.
    """
    assessor = assessor or VekOpenJmlAssessor()
    evaluator_dir = Path(evaluator_dir)
    policy = json.loads((evaluator_dir / "task-policy.json").read_text(encoding="utf-8"))
    guard = load_source_module(evaluator_dir / "task_guard.py", "vek_task_guard")
    prov = load_source_module(evaluator_dir / "support" / "provenance.py", "vek_provenance")
    baseline = prov["input_files"](evaluator_dir)
    rows: list[dict[str, Any]] = []
    controls = [(d, False) for d in policy["negative_controls"]] + [(d, True) for d in policy["positive_controls"]]
    for defn, positive in controls:
        if only and defn["id"] not in only:
            continue
        view = Path(work_dir) / f"control-{defn['id']}"
        shutil.copytree(evaluator_dir, view)
        src = view / "src" / defn["file"]
        original = src.read_text(encoding="utf-8")
        src.write_text(apply_control(original, defn), encoding="utf-8")
        kernel = defn["file"] == "StateKernel.java"
        row: dict[str, Any] = {"id": defn["id"], "file": defn["file"], "positive": positive}
        lane_ok = True
        try:
            prov["check_edits"](baseline, prov["input_files"](view), ["src/" + defn["file"]])
            if kernel:
                guard["check_surface"](original, src.read_text(encoding="utf-8"))
        except ValueError as exc:
            lane_ok = False
            row["lane_error"] = str(exc)
        row["control_lane_ok"] = lane_ok
        g_ok, g = assessor.run_guard(evaluator_dir, view)
        row["check_candidate_pass"] = g_ok
        row["check_candidate_expected"] = kernel
        esc, counts = assessor.run_esc(view, feasible=False)
        row["esc"] = {"exit_code": esc.exit_code, "counts": counts, "timed_out": esc.timed_out}
        proof_rejects = not positive and defn.get("method") is not None
        if proof_rejects:
            row["esc_ok"] = bool(guard["expected_rejection"]({"exit_code": esc.exit_code}, esc.output, defn))
        else:
            row["esc_ok"] = vek_proof_ok(esc.exit_code, esc.output, policy["proof_methods"])
        tests, tcounts = assessor.run_tests(view)
        row["tests"] = {"exit_code": tests.exit_code, **{k: tcounts[k] for k in ("tests", "failures", "errors", "skipped")}}
        if positive:
            row["tests_ok"] = tests.exit_code == 0 and not tcounts["failures"] and not tcounts["errors"] and not tcounts["skipped"]
        else:
            row["tests_ok"] = tests.exit_code == 1 and tcounts["failures"] > 0 and tcounts["errors"] == 0
        row["agrees"] = bool(lane_ok and g_ok == kernel and row["esc_ok"] and row["tests_ok"])
        rows.append(row)
        shutil.rmtree(view, ignore_errors=True)
    return rows
