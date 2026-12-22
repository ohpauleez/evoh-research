"""Multi-fault compositional tasks: composer and validator (evoh-b Tier E, Phase 1; lid-eval P2).

Two or three validated single-fault tasks ("known primitives") in different methods are joined into one
task ("unseen combination"). Split integrity (docs/evoh_prototypeB.md Tier E):

- every constituent must be listed in the frozen manifest (plus forced-DEV addenda) with the split
  and group it declares; all constituents must share ONE split;
- for learning use that split must be DEV. HOLDOUT/VAULT/PROSPECTIVE compositions are only built with
  `heldout_material=True`; they keep the constituents' split and `learning_eligible=False`, are never
  written to a forced-DEV addendum, and `p_assign.resolve_task_splits` refuses them on learning arms;
- the composed task's group carries every constituent's group (`constituent_groups`, the addendum's
  `ancestry_group_ids`), so it resolves to the constituents' split, never to an "unlisted DEV".

Validation (all required):
1. the combined faulty start fails the hidden tests of EVERY constituent (and nothing else);
2. every partial repair (each non-empty proper subset of the constituents' fixes applied) still fails:
   the fixed constituents' hidden tests pass and each unfixed constituent's still fail, with no other
   failure (two constituents: the two single-fix repairs; three: the three single and three double fixes);
3. the complete repair passes the union of hidden tests;
4. preservation (no failures beyond the recorded pre-existing ones on the complete repair's full module
   suite) and a non-circular brief check: the brief must show, for each constituent, symptom lines
   taken from that constituent's recorded Maven failure output, and must not contain hidden test names
   or identifiers that only the fix introduces.

The Maven builder (`compose_fault_bundles`, two constituents: `compose_fault_tasks`) joins validated
single-fault bundles of one repository (the pairs come from a pairs file, `load_pairs`) into a
`PreparedJavaTask`-compatible bundle; the validator (`validate_composed_bundle`) runs real offline Maven
builds inside the sandbox. The manifest that routes the constituents is the configured one
(`[paths].manifests`) unless a caller passes another.

Per-constituent scoring: `composition.json` maps each constituent to its hidden tests
(`constituent_hidden_tests`; bundles of composer v1 carry the same map as `hidden_failing_tests`), and
`constituent_outcomes` turns one hidden evaluation of the composite into a repair outcome per constituent.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from itertools import combinations
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable, Mapping, Sequence

from .p_assign import SplitRoutingError, load_frozen_manifest
from .records import SplitKind, sha256_text

KNOWN_PRIMITIVE = "known_primitive"
UNSEEN_COMBINATION = "unseen_combination"
# v2: two or three constituents, `constituent_hidden_tests`/`constituent_test_classes`/`constituent_test_files` in
# composition.json, faults transplanted from the constituents' start states, class-level test removals carried into
# the start state. v1 bundles stay readable; for constituents whose fault patch applies strictly, v1 and v2 build
# byte-identical workspaces, hidden patches and briefs.
COMPOSER_VERSION = "evoh-b.compose.v2"
PAIRS_SCHEMA = "evoh-b.composed_pairs/v1"
MAX_CONSTITUENTS = 3
_COUNT_WORDS = {2: "Two", 3: "Three"}


class _ConfiguredManifest:
    def __repr__(self) -> str:
        return "<configured manifest>"


# `manifest_path` default: the configured frozen manifest (`p_assign.default_manifest_path`); None skips the check.
CONFIGURED_MANIFEST: Any = _ConfiguredManifest()


def _manifest_index(manifest_path: Any) -> Mapping[str, Any]:
    return load_frozen_manifest(None if manifest_path is CONFIGURED_MANIFEST else manifest_path)


def load_pairs(path: Path) -> list[tuple[str, str]]:
    """The `(task_a, task_b)` pairs of a pairs file (`{"schema": "evoh-b.composed_pairs/v1", "pairs": [...]}`).

    Each pair names two validated single-fault primitives in different files and methods with disjoint hidden
    test files; a pair is `[a, b]` or `{"tasks": [a, b], "note": ...}`."""
    from .study_spec import load_spec, require

    spec = load_spec(path, PAIRS_SCHEMA)
    out: list[tuple[str, str]] = []
    for row in require(spec, "pairs"):
        ids = row.get("tasks") if isinstance(row, Mapping) else row
        if not isinstance(ids, (list, tuple)) or len(ids) != 2:
            raise ValueError(f"{path}: a pair names exactly two task ids, got {row!r}")
        out.append((str(ids[0]), str(ids[1])))
    return out


@dataclass(frozen=True)
class SingleFaultSpec:
    """Minimal representation of a validated single-fault primitive for composition."""

    task_id: str
    group_id: str
    split: SplitKind
    target_file: str
    target_method: str
    clean_text: str  # method/file text without fault
    faulty_text: str  # method/file text with fault applied (or patch snippet)
    symptom_brief: str
    forbidden_leak_tokens: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    cg_role: str = KNOWN_PRIMITIVE


@dataclass(frozen=True)
class ComposedTask:
    """Two-fault compositional task tracking constituent ancestry and split integrity."""

    task_id: str
    group_id: str
    split: SplitKind
    constituents: tuple[str, str]
    constituent_groups: tuple[str, str]
    target_methods: tuple[str, str]
    brief_text: str
    workspace_dir: Path
    repair_a_files: Mapping[str, str]  # relative path -> content with A fixed, B faulty
    repair_b_files: Mapping[str, str]  # relative path -> content with B fixed, A faulty
    complete_repair_files: Mapping[str, str]  # relative path -> content with A + B fixed
    metadata: Mapping[str, Any] = field(default_factory=dict)
    learning_eligible: bool = True
    cg_role: str = UNSEEN_COMBINATION

    @property
    def ancestry_group_ids(self) -> tuple[str, ...]:
        return tuple(self.constituent_groups)


@dataclass(frozen=True)
class CompositionValidationReport:
    """Result of the Tier E compositional task validator.

    `partial_repairs` maps each partial repair (the `+`-joined ids of the fixed constituents) to whether it
    still fails as required. With two constituents `partial_a_fails`/`partial_b_fails` are the repairs of the
    first and second constituent; with three, both are `all(partial_repairs.values())`.
    """

    task_id: str
    valid: bool
    combined_faulty_fails: bool
    partial_a_fails: bool
    partial_b_fails: bool
    complete_repair_passes: bool
    preservation_ok: bool
    brief_comprehensible: bool
    reasons: tuple[str, ...] = ()
    evidence: Mapping[str, Any] = field(default_factory=dict)
    constituents: tuple[str, ...] = ()
    partial_repairs: Mapping[str, bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def check_composition_splits(
    constituents: Sequence[tuple[str, str, SplitKind]],
    *,
    manifest_path: Any = CONFIGURED_MANIFEST,
    heldout_material: bool = False,
) -> SplitKind:
    """Return the shared split of `(task_id, group_id, declared split)` constituents or raise.

    With a manifest (the default), each constituent must be listed with the declared split AND group.
    The split must be shared and, unless `heldout_material`, DEV.
    """
    if len({tid for tid, _, _ in constituents}) != len(constituents):
        raise ValueError("cannot compose a fault with itself")
    if manifest_path is not None:
        index = _manifest_index(manifest_path)
        for tid, gid, split in constituents:
            info = index.get(tid)
            if info is None:
                raise SplitRoutingError(f"constituent {tid!r} is not in the frozen manifest; refusing to compose")
            if info.split != split or info.group_id != gid:
                raise SplitRoutingError(
                    f"manifest mismatch for {tid}: declared ({gid}, {split.value}) != manifest ({info.group_id}, {info.split.value})"
                )
    splits = {split for _, _, split in constituents}
    if len(splits) != 1:
        raise SplitRoutingError(
            "cannot cross a split boundary in a composition: "
            + ", ".join(f"{tid} ({split.value})" for tid, _, split in constituents)
        )
    split = next(iter(splits))
    if split != SplitKind.DEV and not heldout_material:
        raise SplitRoutingError(
            f"composition of {split.value} constituents refused: only DEV compositions serve learning arms "
            "(pass heldout_material=True to build held-out evaluation material)"
        )
    return split


def _apply_file_overrides(base_dir: Path, overrides: Mapping[str, str], dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(base_dir, dest, ignore=shutil.ignore_patterns(".git", "target", "out"))
    for rel, content in overrides.items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return dest


def _apply_two_faults_to_same_file(clean: str, fault_a: str, fault_b: str) -> tuple[str, str, str]:
    """Merge two disjoint edits on the same file via line-level 3-way merge (`git merge-file`)."""
    tmp = Path(tempfile.mkdtemp(prefix="evoh-compose-merge-"))
    try:
        base_p = tmp / "base.txt"
        a_p = tmp / "a.txt"
        b_p = tmp / "b.txt"
        base_p.write_text(clean, encoding="utf-8")
        a_p.write_text(fault_a, encoding="utf-8")
        b_p.write_text(fault_b, encoding="utf-8")
        merged = tmp / "merged.txt"
        shutil.copy2(a_p, merged)
        proc = subprocess.run(
            ["git", "merge-file", "-p", str(merged), str(base_p), str(b_p)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise ValueError("faults conflict on overlapping lines; cannot compose cleanly")
        combined = proc.stdout
        # repair A only => fault B remains; repair B only => fault A remains
        return combined, fault_b, fault_a
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def composed_identity(*task_ids: str) -> tuple[str, str]:
    """`(task_id, group_id)` of a composition (order-independent)."""
    digest = sha256_text("+".join(sorted(task_ids)))[:10]
    return f"composed-{digest}", f"add-composed-{digest}"


def compose_multi_fault_task(
    fault_a: SingleFaultSpec,
    fault_b: SingleFaultSpec,
    *,
    clean_workspace_dir: Path,
    out_dir: Path,
    manifest_path: Any = CONFIGURED_MANIFEST,
    heldout_material: bool = False,
) -> ComposedTask:
    """Join two validated single faults in different methods within the same split (see module doc)."""
    if fault_a.task_id == fault_b.task_id:
        raise ValueError("cannot compose a fault with itself")
    if fault_a.target_file == fault_b.target_file and fault_a.target_method == fault_b.target_method:
        raise ValueError(
            f"compositional tasks require distinct target methods, both target {fault_a.target_file}:{fault_a.target_method}"
        )
    split = check_composition_splits(
        [(f.task_id, f.group_id, f.split) for f in (fault_a, fault_b)],
        manifest_path=manifest_path,
        heldout_material=heldout_material,
    )
    task_id, group_id = composed_identity(fault_a.task_id, fault_b.task_id)
    out_dir = Path(out_dir)
    ws_dir = out_dir / "workspace"

    if fault_a.target_file == fault_b.target_file:
        combined, only_b_faulty, only_a_faulty = _apply_two_faults_to_same_file(
            fault_a.clean_text, fault_a.faulty_text, fault_b.faulty_text
        )
        start_overrides = {fault_a.target_file: combined}
        repair_a_overrides = {fault_a.target_file: only_b_faulty}
        repair_b_overrides = {fault_a.target_file: only_a_faulty}
        complete_overrides = {fault_a.target_file: fault_a.clean_text}
    else:
        start_overrides = {
            fault_a.target_file: fault_a.faulty_text,
            fault_b.target_file: fault_b.faulty_text,
        }
        repair_a_overrides = {
            fault_a.target_file: fault_a.clean_text,
            fault_b.target_file: fault_b.faulty_text,
        }
        repair_b_overrides = {
            fault_a.target_file: fault_a.faulty_text,
            fault_b.target_file: fault_b.clean_text,
        }
        complete_overrides = {
            fault_a.target_file: fault_a.clean_text,
            fault_b.target_file: fault_b.clean_text,
        }

    _apply_file_overrides(Path(clean_workspace_dir), start_overrides, ws_dir)
    brief = (
        "# Issue Report\n\n"
        "Two distinct behavioral defects have been reported in this repository. "
        "Resolve both issues while preserving all existing behavior:\n\n"
        f"## Issue 1\n{fault_a.symptom_brief.strip()}\n\n"
        f"## Issue 2\n{fault_b.symptom_brief.strip()}\n"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "brief.md").write_text(brief, encoding="utf-8")
    meta = {
        "task_id": task_id,
        "group_id": group_id,
        "split": split.value,
        "learning_eligible": split == SplitKind.DEV and not heldout_material,
        "cg_role": UNSEEN_COMBINATION,
        "constituents": [fault_a.task_id, fault_b.task_id],
        "constituent_roles": {fault_a.task_id: KNOWN_PRIMITIVE, fault_b.task_id: KNOWN_PRIMITIVE},
        "constituent_groups": [fault_a.group_id, fault_b.group_id],
        "target_methods": [f"{fault_a.target_file}:{fault_a.target_method}", f"{fault_b.target_file}:{fault_b.target_method}"],
    }
    (out_dir / "composition.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    return ComposedTask(
        task_id=task_id,
        group_id=group_id,
        split=split,
        constituents=(fault_a.task_id, fault_b.task_id),
        constituent_groups=(fault_a.group_id, fault_b.group_id),
        target_methods=(
            f"{fault_a.target_file}:{fault_a.target_method}",
            f"{fault_b.target_file}:{fault_b.target_method}",
        ),
        brief_text=brief,
        workspace_dir=ws_dir,
        repair_a_files=repair_a_overrides,
        repair_b_files=repair_b_overrides,
        complete_repair_files=complete_overrides,
        metadata=meta,
        learning_eligible=bool(meta["learning_eligible"]),
    )


# ── Brief comprehensibility (non-circular) ───────────────────────────────────────────────────

_JAVA_WORDS = frozenset(
    "abstract assert boolean break byte case catch char class const continue default double else enum extends final "
    "finally float for goto implements import instanceof int interface long native new null package private protected "
    "public return short static strictfp super switch synchronized this throw throws transient true false try void "
    "volatile while var record yield".split()
)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def symptom_lines_from_failure_output(output: str, *, exclude: Sequence[str] = ()) -> list[str]:
    """Assertion/diagnostic message lines of a recorded Maven failure (not build chatter, stack
    frames, or lines naming a hidden test)."""
    out: list[str] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or line.startswith(("[", "at ", "See ", "...")) or raw.startswith("\tat "):
            continue
        if re.match(r"^Tests run:|^Running |^Results", line):
            continue
        if any(x and x in line for x in exclude):
            continue
        if len(_norm(line)) >= 8 and _norm(line) not in out:
            out.append(_norm(line))
    return out


def fix_identifiers(fix_patch: str) -> list[str]:
    """Identifiers (>= 4 chars, not Java keywords) that the fix's added lines introduce."""
    added, removed = [], []
    for line in fix_patch.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    ident = lambda text: set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", re.sub(r'"(?:\\.|[^"\\])*"', "", text)))  # noqa: E731
    return sorted(t for t in ident("\n".join(added)) - ident("\n".join(removed)) if t.lower() not in _JAVA_WORDS)


def hidden_test_names(hidden_failing_tests: Sequence[str]) -> list[str]:
    """Simple class names and method names (parameter suffix stripped) of hidden tests."""
    names: set[str] = set()
    for tid in hidden_failing_tests:
        cls, _, meth = str(tid).partition("#")
        names.add(cls.rsplit(".", 1)[-1])
        if meth:
            names.add(re.sub(r"\[.*$", "", meth))
    return sorted(n for n in names if len(n) >= 4)


def check_composed_brief(
    brief: str,
    *,
    constituent_symptoms: Mapping[str, Sequence[str]],
    forbidden_tokens: Sequence[str] = (),
) -> tuple[bool, list[str]]:
    """Each constituent must be represented by >= 1 of ITS recorded symptom lines (from Maven output,
    not from a brief template); no forbidden token (hidden test names, fix-only identifiers) may appear."""
    reasons: list[str] = []
    nb = _norm(brief)
    if len(nb) < 60:
        reasons.append("brief too short")
    for tid, lines in constituent_symptoms.items():
        usable = [l for l in lines if len(l) >= 8]
        if not usable:
            reasons.append(f"no recorded symptom lines for {tid}")
        elif not any(l in nb for l in usable):
            reasons.append(f"brief does not show any recorded symptom of {tid}")
    for tok in forbidden_tokens:
        if len(tok) >= 4 and re.search(r"(?<![A-Za-z0-9_])" + re.escape(tok) + r"(?![A-Za-z0-9_])", brief):
            reasons.append(f"brief leaks hidden/fix identifier {tok!r}")
    return (not reasons), reasons


def check_brief_comprehensibility(
    brief: str,
    *,
    symptom_a: str,
    symptom_b: str,
    forbidden_tokens: Sequence[str] = (),
) -> tuple[bool, list[str]]:
    """Generic variant for `SingleFaultSpec`s whose symptoms are given as text: both issue sections,
    each symptom's distinctive lines present, no forbidden token."""
    reasons: list[str] = []
    if "## Issue 1" not in brief or "## Issue 2" not in brief:
        reasons.append("brief missing both issue sections")
    ok, more = check_composed_brief(
        brief,
        constituent_symptoms={"a": symptom_lines_from_failure_output(symptom_a), "b": symptom_lines_from_failure_output(symptom_b)},
        forbidden_tokens=forbidden_tokens,
    )
    reasons += more
    return (not reasons), reasons


def validate_composed_task(
    composed: ComposedTask,
    *,
    fault_a: SingleFaultSpec,
    fault_b: SingleFaultSpec,
    check_a_fn: Callable[[Path], bool],
    check_b_fn: Callable[[Path], bool],
    preservation_fn: Callable[[Path], bool],
) -> CompositionValidationReport:
    """Validate all 5 Tier E requirements on a composed multi-fault task (generic checks)."""
    reasons: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix=f"evoh-val-{composed.task_id}-"))
    try:
        start_a = check_a_fn(composed.workspace_dir)
        start_b = check_b_fn(composed.workspace_dir)
        combined_faulty_fails = (not start_a) and (not start_b)
        if not combined_faulty_fails:
            reasons.append(f"combined start did not fail both checks (a={start_a}, b={start_b})")

        dir_a = _apply_file_overrides(composed.workspace_dir, composed.repair_a_files, tmp / "partial_a")
        pa_a, pa_b = check_a_fn(dir_a), check_b_fn(dir_a)
        partial_a_fails = pa_a and (not pa_b)
        if not partial_a_fails:
            reasons.append(f"partial repair A invalid (check_a={pa_a}, check_b={pa_b})")

        dir_b = _apply_file_overrides(composed.workspace_dir, composed.repair_b_files, tmp / "partial_b")
        pb_a, pb_b = check_a_fn(dir_b), check_b_fn(dir_b)
        partial_b_fails = (not pb_a) and pb_b
        if not partial_b_fails:
            reasons.append(f"partial repair B invalid (check_a={pb_a}, check_b={pb_b})")

        dir_both = _apply_file_overrides(composed.workspace_dir, composed.complete_repair_files, tmp / "complete")
        cb_a, cb_b = check_a_fn(dir_both), check_b_fn(dir_both)
        complete_passes = cb_a and cb_b
        if not complete_passes:
            reasons.append(f"complete repair failed (check_a={cb_a}, check_b={cb_b})")

        pres_ok = bool(preservation_fn(dir_both))
        if not pres_ok:
            reasons.append("preservation checks failed on complete repair")

        forbidden = (*fault_a.forbidden_leak_tokens, *fault_b.forbidden_leak_tokens)
        brief_ok, brief_reasons = check_brief_comprehensibility(
            composed.brief_text,
            symptom_a=fault_a.symptom_brief,
            symptom_b=fault_b.symptom_brief,
            forbidden_tokens=forbidden,
        )
        reasons.extend(brief_reasons)

        valid = combined_faulty_fails and partial_a_fails and partial_b_fails and complete_passes and pres_ok and brief_ok
        return CompositionValidationReport(
            task_id=composed.task_id,
            valid=valid,
            combined_faulty_fails=combined_faulty_fails,
            partial_a_fails=partial_a_fails,
            partial_b_fails=partial_b_fails,
            complete_repair_passes=complete_passes,
            preservation_ok=pres_ok,
            brief_comprehensible=brief_ok,
            reasons=tuple(reasons),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── Single-fault Maven bundles → PreparedJavaTask-compatible composed bundles ─────────────────


@dataclass(frozen=True)
class FaultPrimitive:
    """A validated single-fault Maven bundle (`core/fault_inject.py`)."""

    bundle_dir: Path
    task_id: str
    repository: str
    group_id: str
    split: SplitKind
    target_file: str
    target_method: str
    main_files: tuple[str, ...]
    reference_test_files: tuple[str, ...]
    reference_test_classes: tuple[str, ...]
    hidden_failing_tests: tuple[str, ...]
    fault_patch: str
    fix_patch: str
    tests_patch: str
    brief_hard: str
    failure_excerpt: str
    baseline_failing: tuple[str, ...]
    meta: Mapping[str, Any]

    @property
    def symptom_lines(self) -> list[str]:
        return symptom_lines_from_failure_output(self.failure_excerpt, exclude=hidden_test_names(self.hidden_failing_tests))

    @property
    def forbidden_tokens(self) -> list[str]:
        """Hidden test names plus fix-only identifiers that are not part of the observed symptom."""
        symptom_text = "\n".join(self.symptom_lines)
        fix_only = [t for t in fix_identifiers(self.fix_patch) if t not in symptom_text]
        return sorted(set(hidden_test_names(self.hidden_failing_tests)) | set(fix_only))


def _routed(bundle_dir: Path, manifest_path: Any) -> Any:
    """The manifest entry of the bundle's task (its directory name), checked before any bundle file is read."""
    tid = Path(bundle_dir).name
    info = _manifest_index(manifest_path).get(tid)
    if info is None:
        raise SplitRoutingError(f"constituent {tid!r} is not in the frozen manifest")
    return info


def load_fault_primitive(bundle_dir: Path, *, manifest_path: Any = CONFIGURED_MANIFEST) -> FaultPrimitive:
    """Load a single-fault bundle; its group and split come from the frozen manifest (fail closed)."""
    from .tasks import PreparedJavaTask

    info = _routed(bundle_dir, manifest_path)
    pt = PreparedJavaTask.load(Path(bundle_dir))
    if pt.task_id != Path(bundle_dir).name:
        raise ValueError(f"{bundle_dir}: bundle directory and task id {pt.task_id!r} differ")
    vs = dict(pt.validation_summary)
    target = vs.get("target") or {}
    if not target.get("file") or not target.get("method"):
        raise ValueError(f"{pt.task_id}: not a single-fault bundle (no validation_summary.target)")
    if not pt.repository:
        raise ValueError(f"{pt.task_id}: the bundle names no repository")
    hidden = Path(pt.hidden_dir)
    baseline_failing: set[str] = set()
    for p in sorted((Path(pt.bundle_dir) / "t0_baseline").glob("*.json")):
        baseline_failing |= set(json.loads(p.read_text(encoding="utf-8")).get("failing_tests") or ())
    return FaultPrimitive(
        bundle_dir=Path(pt.bundle_dir),
        task_id=pt.task_id,
        repository=str(pt.repository),
        group_id=info.group_id,
        split=info.split,
        target_file=str(target["file"]),
        target_method=str(target["method"]),
        main_files=tuple(pt.main_files),
        reference_test_files=tuple(pt.reference_test_files),
        reference_test_classes=tuple(pt.reference_test_classes),
        hidden_failing_tests=tuple(vs.get("hidden_failing_tests") or ()),
        fault_patch=(hidden / "fault.patch").read_text(encoding="utf-8"),
        fix_patch=(hidden / "reference_fix.patch").read_text(encoding="utf-8"),
        tests_patch=Path(pt.reference_patch_path).read_text(encoding="utf-8"),
        brief_hard=Path(pt.brief_hard_path).read_text(encoding="utf-8"),
        failure_excerpt=pt.parent_failure_excerpt,
        baseline_failing=tuple(sorted(baseline_failing)),
        meta=pt.to_dict(),
    )


def _observed_block(brief: str) -> str:
    m = re.search(r"## Observed Failing Behavior\s*\n(```.*?```)", brief, re.S)
    if m is None:
        raise ValueError("constituent brief has no 'Observed Failing Behavior' block")
    return m.group(1)


def _environment_tail(brief: str) -> str:
    i = brief.find("## Environment")
    return brief[i:] if i >= 0 else ""


def compose_fault_brief(*prims: FaultPrimitive) -> str:
    """The symptom-only brief of a composition: each constituent's observed failing behaviour, in order."""
    if not 2 <= len(prims) <= MAX_CONSTITUENTS:
        raise ValueError(f"a composition has 2..{MAX_CONSTITUENTS} constituents, got {len(prims)}")
    if len(prims) == 2:
        ask = "Resolve both; a fix for only one of them is incomplete."
    else:
        ask = f"Resolve all {_COUNT_WORDS[len(prims)].lower()}; a fix for only some of them is incomplete."
    issues = "".join(f"## Issue {i}: Observed Failing Behavior\n" + _observed_block(p.brief_hard) + "\n\n"
                     for i, p in enumerate(prims, 1))
    return (
        "# Task (symptom-only)\n\n"
        f"Repository: `{prims[0].repository}`\n\n"
        f"{_COUNT_WORDS[len(prims)]} independent defects have been reported. Each issue below shows the failing "
        f"behaviour observed for it. {ask}\n\n" + issues + _environment_tail(prims[0].brief_hard)
    )


def constituent_problems(prims: Sequence[FaultPrimitive]) -> list[str]:
    """Why these primitives cannot be composed (empty when they can): the composer's structural rules.

    One repository, one base commit, distinct groups and target methods, disjoint main files and disjoint
    hidden test files (so every hidden test patch applies together). Splits are checked separately
    (`check_composition_splits`). Messages may name files: callers handling held-out material keep them private.
    """
    problems: list[str] = []
    if not 2 <= len(prims) <= MAX_CONSTITUENTS:
        problems.append(f"a composition has 2..{MAX_CONSTITUENTS} constituents, got {len(prims)}")
    if len({p.task_id for p in prims}) != len(prims):
        problems.append("cannot compose a fault with itself")
    for a, b in combinations(prims, 2):
        if a.repository != b.repository:
            problems.append(f"constituents come from different repositories ({a.repository!r}, {b.repository!r})")
        if a.group_id == b.group_id:
            problems.append(f"constituents {a.task_id} and {b.task_id} share the group {a.group_id}")
        if (a.target_file, a.target_method) == (b.target_file, b.target_method):
            problems.append("constituents target the same method")
        if set(a.main_files) & set(b.main_files):
            problems.append(f"constituents share main files {sorted(set(a.main_files) & set(b.main_files))}")
        if set(a.reference_test_files) & set(b.reference_test_files):
            problems.append("constituents share hidden test files; their reference test patches would conflict")
        if a.meta.get("parent_sha") != b.meta.get("parent_sha"):
            problems.append("constituents were generated from different base commits")
    return list(dict.fromkeys(problems))


def composition_brief_problems(prims: Sequence[FaultPrimitive]) -> list[str]:
    """The brief check of `validate_composed_bundle`, without building or running anything: the composed brief must show
    each constituent's recorded symptom lines and no constituent's hidden test name or fix-only identifier. A non-empty
    result means the composite would fail validation whatever Maven says (messages name tokens: keep them private)."""
    ordered = sorted(prims, key=lambda p: p.task_id)
    try:
        brief = compose_fault_brief(*ordered)
    except ValueError as exc:
        return [str(exc)]
    _, reasons = check_composed_brief(
        brief,
        constituent_symptoms={p.task_id: p.symptom_lines for p in ordered},
        forbidden_tokens=sorted(set().union(*(p.forbidden_tokens for p in ordered))),
    )
    return reasons


def _transplant_fault(p: FaultPrimitive, ws: Path) -> None:
    """Carry constituent `p`'s fault into the composite start state `ws` by copying its faulty main files.

    `hidden/fault.patch` keeps the generator's raw diff, which may only apply leniently (`--recount`, whitespace
    tolerance); the constituent's start state holds the fault exactly. The copy is checked first: `p`'s reference fix
    must turn each of its start main files into the base state's version, so the complete repair of the composite
    restores the shared parent commit."""
    from .artifacts import apply_patch_text

    with tempfile.TemporaryDirectory(prefix="evoh-compose-fault-") as tmp:
        probe = Path(tmp)
        for rel in p.main_files:
            src = p.bundle_dir / "workspace" / rel
            if not src.is_file():
                raise ValueError(f"{p.task_id}: a main file is missing from its start state")
            (probe / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, probe / rel)
        ok, err = apply_patch_text(probe, p.fix_patch)
        if not ok:
            raise ValueError(f"the reference fix of {p.task_id} does not apply to its own start state: {err}")
        for rel in p.main_files:
            base = ws / rel
            if not base.is_file() or base.read_bytes() != (probe / rel).read_bytes():
                raise ValueError(f"the fault of {p.task_id} does not fit the base start state (its fixed main file differs)")
    for rel in p.main_files:
        shutil.copyfile(p.bundle_dir / "workspace" / rel, ws / rel)


def compose_fault_tasks(
    bundle_a: Path,
    bundle_b: Path,
    out_root: Path,
    *,
    manifest_path: Any = CONFIGURED_MANIFEST,
    heldout_material: bool = False,
    learning_eligible: bool | None = None,
) -> Path:
    """Compose two validated single-fault bundles of one repository (`compose_fault_bundles`)."""
    return compose_fault_bundles((bundle_a, bundle_b), out_root, manifest_path=manifest_path,
                                 heldout_material=heldout_material, learning_eligible=learning_eligible)


def compose_fault_bundles(
    bundles: Sequence[Path],
    out_root: Path,
    *,
    manifest_path: Any = CONFIGURED_MANIFEST,
    heldout_material: bool = False,
    learning_eligible: bool | None = None,
) -> Path:
    """Compose 2..`MAX_CONSTITUENTS` validated single-fault bundles into a `PreparedJavaTask`-compatible bundle.

    Requirements: one shared split per manifest (DEV, unless `heldout_material`), checked from the bundle directory
    names before any bundle file is read; the structural rules of `constituent_problems` (one repository, which names
    the composed task `<repository>-composed-*`). Constituents are ordered by task id; the start workspace is the
    first one's start state plus every other constituent's faulty main files (`_transplant_fault`) and test removals
    (a test file a constituent removed whole is absent). `learning_eligible` can only lower the split's eligibility
    (False: evaluation-only DEV material, withheld from streams); held-out material is never learning-eligible.
    """
    from .signals import workspace_source_fingerprint

    paths = [Path(b) for b in bundles]
    if not 2 <= len(paths) <= MAX_CONSTITUENTS:
        raise ValueError(f"a composition has 2..{MAX_CONSTITUENTS} constituents, got {len(paths)}")
    if len({p.name for p in paths}) != len(paths):
        raise ValueError("cannot compose a fault with itself")
    if manifest_path is not None:
        infos = [_routed(p, manifest_path) for p in paths]
        check_composition_splits([(p.name, i.group_id, i.split) for p, i in zip(paths, infos)],
                                 manifest_path=manifest_path, heldout_material=heldout_material)
    prims = [load_fault_primitive(p, manifest_path=manifest_path) for p in paths]
    problems = constituent_problems(prims)
    if problems:
        raise ValueError("; ".join(problems))
    split = check_composition_splits(
        [(p.task_id, p.group_id, p.split) for p in prims],
        manifest_path=manifest_path,
        heldout_material=heldout_material,
    )
    ordered = sorted(prims, key=lambda p: p.task_id)
    first, rest = ordered[0], ordered[1:]
    task_id, group_id = composed_identity(*(p.task_id for p in ordered))
    task_id = f"{first.repository}-{task_id}"
    eligible = split == SplitKind.DEV and not heldout_material and learning_eligible is not False
    bundle = Path(out_root) / task_id
    if bundle.exists():
        shutil.rmtree(bundle)
    ws = bundle / "workspace"
    shutil.copytree(first.bundle_dir / "workspace", ws, ignore=shutil.ignore_patterns(".git", "target"))
    for p in rest:
        _transplant_fault(p, ws)
        for rel in p.reference_test_files:
            src = p.bundle_dir / "workspace" / rel
            if src.is_file():
                (ws / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, ws / rel)
            else:  # removed at class level in that constituent's start state
                (ws / rel).unlink(missing_ok=True)

    hidden = bundle / "hidden"
    hidden.mkdir(parents=True)
    (hidden / "reference_tests.patch").write_text("".join(p.tests_patch for p in ordered), encoding="utf-8")
    (hidden / "reference_fix.patch").write_text("".join(p.fix_patch for p in ordered), encoding="utf-8")
    (hidden / "fault.patch").write_text("".join(p.fault_patch for p in ordered), encoding="utf-8")
    for p in ordered:
        cdir = hidden / "constituents" / p.task_id
        cdir.mkdir(parents=True)
        (cdir / "reference_fix.patch").write_text(p.fix_patch, encoding="utf-8")
        (cdir / "reference_tests.patch").write_text(p.tests_patch, encoding="utf-8")
    # No `t0_baseline/` is copied: a T0 baseline is keyed by the start state's source fingerprint, and
    # the composed start differs from every constituent's. Pre-existing failures go to composition.json.

    brief = compose_fault_brief(*ordered)
    (bundle / "brief_hard.md").write_text(brief, encoding="utf-8")
    (bundle / "brief_easy.md").write_text(brief, encoding="utf-8")
    hidden_tests = {p.task_id: list(p.hidden_failing_tests) for p in ordered}
    composition = {
        "composer_version": COMPOSER_VERSION,
        "task_id": task_id,
        "group_id": group_id,
        "split": split.value,
        "learning_eligible": eligible,
        "cg_role": UNSEEN_COMBINATION,
        "constituents": [p.task_id for p in ordered],
        "constituent_roles": {p.task_id: KNOWN_PRIMITIVE for p in ordered},
        "constituent_groups": [p.group_id for p in ordered],
        "target_methods": [f"{p.target_file}:{p.target_method}" for p in ordered],
        # Each constituent's recorded target (file, method, signature, start and end lines at the base commit).
        "constituent_targets": {p.task_id: dict((p.meta.get("validation_summary") or {}).get("target") or {}) for p in ordered},
        "hidden_failing_tests": hidden_tests,
        "constituent_hidden_tests": hidden_tests,
        "constituent_test_classes": {p.task_id: sorted(p.reference_test_classes) for p in ordered},
        "constituent_test_files": {p.task_id: sorted(p.reference_test_files) for p in ordered},
        "symptom_lines": {p.task_id: p.symptom_lines for p in ordered},
        "forbidden_tokens": sorted(set().union(*(p.forbidden_tokens for p in ordered))),
        "baseline_failing_tests": sorted(set().union(*(p.baseline_failing for p in ordered))),
    }
    (hidden / "composition.json").write_text(json.dumps(composition, indent=1) + "\n", encoding="utf-8")
    bdir = bundle.resolve()
    meta = {
        "task_id": task_id,
        "repository": first.repository,
        "commit_sha": str(first.meta.get("commit_sha")),
        "parent_sha": str(first.meta.get("parent_sha")),
        "timestamp": max(str(p.meta.get("timestamp")) for p in ordered),
        "bundle_dir": str(bdir),
        "workspace_dir": str(bdir / "workspace"),
        "hidden_dir": str(bdir / "hidden"),
        "reference_patch_path": str(bdir / "hidden" / "reference_tests.patch"),
        "reference_test_files": sorted(set().union(*(p.reference_test_files for p in ordered))),
        "reference_test_classes": sorted(set().union(*(p.reference_test_classes for p in ordered))),
        "main_files": sorted(set().union(*(p.main_files for p in ordered))),
        "maven_module": first.meta.get("maven_module"),
        "start_source_fingerprint": workspace_source_fingerprint(ws),
        "brief_easy_path": str(bdir / "brief_easy.md"),
        "brief_hard_path": str(bdir / "brief_hard.md"),
        "parent_failure_excerpt": "\n".join(p.failure_excerpt for p in ordered),
        "validation_summary": {
            "validated": False,
            "validator_version": COMPOSER_VERSION,
            "source": "composed",
            "stratum": "composed",
            "cg_role": UNSEEN_COMBINATION,
            "hidden_failing_tests": sorted(set().union(*(p.hidden_failing_tests for p in ordered))),
            "composition": {k: composition[k] for k in ("constituents", "constituent_roles", "constituent_groups", "target_methods",
                                                        "constituent_targets", "learning_eligible")},
            "bug_description": f"{_COUNT_WORDS[len(ordered)].lower()} independent single-method faults (see constituents)",
        },
    }
    (bundle / "task_meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    return bundle


# ── Per-constituent hidden tests and outcomes ───────────────────────────────────────────────────


def _outer_class(test_id: str) -> str:
    return str(test_id).partition("#")[0].split("$", 1)[0]


def constituent_hidden_tests(composition: Mapping[str, Any]) -> dict[str, list[str]]:
    """`{constituent task id: [hidden (fail-to-pass) test ids]}` of a `composition.json`.

    Composer v2 writes `constituent_hidden_tests`; v1 bundles carry the same map as `hidden_failing_tests`
    (each constituent's tests failing on its own start state). Every constituent must map to at least one test.
    """
    raw = composition.get("constituent_hidden_tests") or composition.get("hidden_failing_tests")
    if not isinstance(raw, Mapping):
        raise ValueError("composition has no per-constituent hidden-test map")
    cids = [str(c) for c in composition.get("constituents") or raw]
    out: dict[str, list[str]] = {}
    for cid in cids:
        tests = sorted(str(t) for t in raw.get(cid) or ())
        if not tests:
            raise ValueError(f"composition maps no hidden test to constituent {cid}")
        out[cid] = tests
    if set(raw) - set(cids):
        raise ValueError("composition maps hidden tests to tasks that are not its constituents")
    return out


def constituent_test_classes(composition: Mapping[str, Any]) -> dict[str, list[str]]:
    """`{constituent: [hidden test classes]}`: recorded (v2), else the top-level classes of its hidden tests (each
    removed test class holds at least one of the constituent's failing tests, `fault_inject.plan_test_removal`)."""
    recorded = composition.get("constituent_test_classes")
    tests = constituent_hidden_tests(composition)
    if isinstance(recorded, Mapping):
        return {cid: sorted(str(c) for c in recorded.get(cid) or ()) for cid in tests}
    return {cid: sorted({_outer_class(t) for t in ts}) for cid, ts in tests.items()}


def constituent_outcomes(composition: Mapping[str, Any], hidden_details: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-constituent repair outcome of one hidden evaluation of a composite.

    `hidden_details` is `tasks.hidden_outcome_details` of the composite's hidden run (the hidden signal's first
    finding, with `per_test` and the `p2p_regressions` list; `pilot.hidden_details` strips both and is refused).
    For each constituent c with hidden tests T_c: `f2p_total` = |T_c|; `f2p_passed` = tests of T_c whose
    per-test class is `passed`; `full` = all of T_c passed and no pass-to-pass regression in c's hidden test
    classes (a regression no constituent's classes claim counts against every constituent).
    A run that is not evaluable (patch not applied, timeout) gives `f2p_passed` and `full` None: missing,
    never 0. Hidden tests that did not compile on the candidate fail every constituent.
    """
    tests = constituent_hidden_tests(composition)
    if not hidden_details.get("evaluable", False):
        return {cid: {"f2p_passed": None, "f2p_total": len(ts), "full": None} for cid, ts in tests.items()}
    per_test = hidden_details.get("per_test")
    regressions = hidden_details.get("p2p_regressions", [])
    if per_test is None:
        if set((hidden_details.get("classes") or {})) == {"compile_error"} and not hidden_details.get("f2p_passed"):
            return {cid: {"f2p_passed": 0, "f2p_total": len(ts), "full": False} for cid, ts in tests.items()}
        raise ValueError("hidden details carry no per_test outcomes: pass tasks.hidden_outcome_details, not pilot.hidden_details")
    if not isinstance(regressions, (list, tuple)):
        raise ValueError("hidden details carry a regression count, not the regression ids: pass tasks.hidden_outcome_details")
    union = set().union(*map(set, tests.values()))
    if union - set(per_test):
        raise ValueError(f"{len(union - set(per_test))} constituent hidden test(s) missing from the composite's per-test outcomes")
    classes = constituent_test_classes(composition)
    claimed = set().union(*map(set, classes.values()))
    unclaimed = any(_outer_class(t) not in claimed for t in regressions)
    out: dict[str, dict[str, Any]] = {}
    for cid, ts in tests.items():
        passed = sum(1 for t in ts if per_test.get(t) == "passed")
        own = any(_outer_class(t) in set(classes[cid]) for t in regressions)
        out[cid] = {"f2p_passed": passed, "f2p_total": len(ts), "full": passed == len(ts) and not own and not unclaimed}
    return out


def _hidden_run(task: Any, ws: Path, *, timeout_s: float, toolchain: Any = None) -> dict[str, Any]:
    from .task_spec import sandboxed_hidden_reference_tests

    out = sandboxed_hidden_reference_tests(task, ws, timeout_s=timeout_s, toolchain=toolchain)
    out.pop("output", None)
    out["status"] = out["status"].value
    return out


def _subset_key(cids: Sequence[str]) -> str:
    return "+".join(sorted(cids))


def validate_composed_bundle(bundle_dir: Path, *, timeout_s: float = 900.0, full_suite_timeout_s: float = 1500.0,
                             toolchain: Any = None) -> CompositionValidationReport:
    """Run the validation of a composed Maven bundle (2 or 3 constituents) with real offline Maven (sandboxed).

    Hidden runs: the start state, every partial repair (each non-empty proper subset of the constituents'
    reference fixes) and the complete repair; then the complete repair's full module suite (preservation). Every run
    uses `toolchain` (JDK, Maven, answer-free repository; a command passes its `--config` toolchain), else the
    toolchain `tasks.discover_java_toolchain` finds under the default configuration."""
    from .artifacts import apply_patch_text
    from .signals import copy_workspace, reset_test_sources
    from .task_spec import run_sandboxed_maven
    from .tasks import PreparedJavaTask

    task = PreparedJavaTask.load(Path(bundle_dir))
    comp = json.loads((Path(task.hidden_dir) / "composition.json").read_text(encoding="utf-8"))
    cids = [str(c) for c in comp["constituents"]]
    if not 2 <= len(cids) <= MAX_CONSTITUENTS:
        raise ValueError(f"{task.task_id}: a composition has 2..{MAX_CONSTITUENTS} constituents, got {len(cids)}")
    f2p = {k: set(v) for k, v in constituent_hidden_tests(comp).items()}
    union = set().union(*f2p.values())
    fixes = {c: (Path(task.hidden_dir) / "constituents" / c / "reference_fix.patch").read_text(encoding="utf-8") for c in cids}
    reasons: list[str] = []
    evidence: dict[str, Any] = {}
    tmp = Path(tempfile.mkdtemp(prefix="evoh-compval-"))
    try:

        def state(name: str, patches: Sequence[str]) -> Path:
            ws = copy_workspace(task.workspace_dir, tmp / name)
            for p in patches:
                ok, err = apply_patch_text(ws, p)
                if not ok:
                    raise ValueError(f"{name}: fix does not apply: {err}")
            return ws

        def failing_f2p(run: Mapping[str, Any], cid: str) -> set[str]:
            return set(run.get("failing", ())) & f2p[cid]

        start = _hidden_run(task, state("start", ()), timeout_s=timeout_s, toolchain=toolchain)
        evidence["start"] = start
        collateral = sorted(set(start.get("failing", ())) - union)
        combined = all(failing_f2p(start, c) for c in cids) and not collateral
        if not combined:
            reasons.append("combined start must fail every constituent only ("
                           + ", ".join(f"{c}={sorted(failing_f2p(start, c))}" for c in cids) + f", collateral={collateral})")

        partial_repairs: dict[str, bool] = {}
        partial_runs: dict[str, Any] = {}
        for k in range(1, len(cids)):
            for n, fixed in enumerate(combinations(cids, k)):
                unfixed = [c for c in cids if c not in fixed]
                run = _hidden_run(task, state(f"partial_{k}_{n}", [fixes[c] for c in fixed]), timeout_s=timeout_s,
                                  toolchain=toolchain)
                key = _subset_key(fixed)
                partial_runs[key] = run
                extra = set(run.get("failing", ())) - set().union(*(f2p[c] for c in unfixed))
                ok = (run["status"] != "passed" and not any(failing_f2p(run, c) for c in fixed)
                      and all(failing_f2p(run, c) for c in unfixed) and not extra)
                partial_repairs[key] = ok
                if not ok:
                    reasons.append(f"partial repair {key} must fix it and still fail {'+'.join(unfixed)} only: {run['summary']}")
        evidence["partials"] = partial_runs
        if len(cids) == 2:
            evidence["partial_a"], evidence["partial_b"] = partial_runs[cids[0]], partial_runs[cids[1]]
            partial_a_fails, partial_b_fails = partial_repairs[cids[0]], partial_repairs[cids[1]]
        else:
            partial_a_fails = partial_b_fails = all(partial_repairs.values())

        complete_ws = state("complete", [fixes[c] for c in cids])
        comp_run = _hidden_run(task, complete_ws, timeout_s=timeout_s, toolchain=toolchain)
        evidence["complete"] = comp_run
        complete_passes = comp_run["status"] == "passed"
        if not complete_passes:
            reasons.append(f"complete repair must pass the union of hidden tests: {comp_run['summary']}")

        # Preservation: the complete repair's FULL module suite (hidden tests applied) fails nothing
        # beyond the recorded pre-existing failures of the start-state baseline.
        full = copy_workspace(complete_ws, tmp / "complete_full")
        reset_test_sources(full, task.workspace_dir)
        ok, err = apply_patch_text(full, Path(task.reference_patch_path).read_text(encoding="utf-8"))
        if not ok:
            raise ValueError(f"hidden tests do not apply for the preservation run: {err}")
        run = run_sandboxed_maven(full, ["test"], module=task.maven_module, timeout_s=full_suite_timeout_s,
                                  toolchain=toolchain)
        pre_existing = set(comp.get("baseline_failing_tests") or ())
        unexpected = sorted(set(run.report.failing) - pre_existing)
        evidence["preservation"] = {
            "exit_code": run.exit_code,
            "timed_out": run.timed_out,
            "tests_run": run.report.tests_run,
            "failing": sorted(run.report.failing),
            "pre_existing": sorted(pre_existing),
            "unexpected": unexpected,
        }
        preservation_ok = not run.timed_out and run.exit_code == 0 and run.report.tests_run > 0 and not unexpected
        if not preservation_ok:
            reasons.append(f"preservation failed: unexpected failures {unexpected[:5]} (exit {run.exit_code})")

        brief = Path(task.brief_hard_path).read_text(encoding="utf-8")
        brief_ok, brief_reasons = check_composed_brief(
            brief, constituent_symptoms=comp["symptom_lines"], forbidden_tokens=comp["forbidden_tokens"]
        )
        reasons += brief_reasons
        evidence["brief"] = {"ok": brief_ok, "forbidden_tokens": comp["forbidden_tokens"]}
        valid = combined and all(partial_repairs.values()) and complete_passes and preservation_ok and brief_ok
        return CompositionValidationReport(
            task_id=task.task_id,
            valid=valid,
            combined_faulty_fails=combined,
            partial_a_fails=partial_a_fails,
            partial_b_fails=partial_b_fails,
            complete_repair_passes=complete_passes,
            preservation_ok=preservation_ok,
            brief_comprehensible=brief_ok,
            reasons=tuple(reasons),
            evidence=evidence,
            constituents=tuple(cids),
            partial_repairs=partial_repairs,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def record_validation(bundle_dir: Path, report: CompositionValidationReport) -> Path:
    """Write `validation.json` into the bundle and mark `validation_summary.validated`."""
    bundle_dir = Path(bundle_dir)
    (bundle_dir / "validation.json").write_text(json.dumps(report.to_dict(), indent=1, default=str) + "\n", encoding="utf-8")
    meta_path = bundle_dir / "task_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["validation_summary"]["validated"] = bool(report.valid)
    meta_path.write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    return bundle_dir / "validation.json"
