"""Multi-fault compositional tasks: composer and 5-point validator (evoh-b Tier E, Phase 1).

Two validated single-fault tasks ("known primitives") in different methods are joined into one
task ("unseen combination"). Split integrity (docs/evoh_prototypeB.md Tier E):

- every constituent must be listed in the frozen manifest (plus forced-DEV addenda) with the split
  and group it declares; all constituents must share ONE split;
- for learning use that split must be DEV. HOLDOUT/VAULT compositions are only built with
  `heldout_material=True`; they keep the constituents' split and `learning_eligible=False`, are never
  written to a forced-DEV addendum, and `p_assign.resolve_task_splits` refuses them on learning arms;
- the composed task's group carries both constituents' groups (`constituent_groups`, the addendum's
  `ancestry_group_ids`), so it resolves to the constituents' split, never to an "unlisted DEV".

Validation (all five required):
1. the combined faulty start fails the hidden tests of BOTH constituents (and nothing else);
2./3. each partial repair (one constituent's fix applied) still fails, on the other constituent;
4. the complete repair passes the union of hidden tests;
5. preservation (no failures beyond the recorded pre-existing ones on the complete repair's full module
   suite) and a non-circular brief check: the brief must show, for each constituent, symptom lines
   taken from that constituent's recorded Maven failure output, and must not contain hidden test names
   or identifiers that only the fix introduces.

The Maven builder (`compose_fault_tasks`) joins two validated single-fault bundles of one repository (the
pairs come from a pairs file, `load_pairs`) into a `PreparedJavaTask`-compatible bundle; the validator
(`validate_composed_bundle`) runs real offline Maven builds inside the sandbox. The manifest that routes the
constituents is the configured one (`[paths].manifests`) unless a caller passes another.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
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
COMPOSER_VERSION = "evoh-b.compose.v1"
PAIRS_SCHEMA = "evoh-b.composed_pairs/v1"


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
    """Result of the 5-point Tier E compositional task validator."""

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


def composed_identity(task_a: str, task_b: str) -> tuple[str, str]:
    """`(task_id, group_id)` of a composition (order-independent)."""
    digest = sha256_text("+".join(sorted((task_a, task_b))))[:10]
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


def compose_fault_brief(a: FaultPrimitive, b: FaultPrimitive) -> str:
    return (
        "# Task (symptom-only)\n\n"
        f"Repository: `{a.repository}`\n\n"
        "Two independent defects have been reported. Each issue below shows the failing behaviour observed "
        "for it. Resolve both; a fix for only one of them is incomplete.\n\n"
        "## Issue 1: Observed Failing Behavior\n" + _observed_block(a.brief_hard) + "\n\n"
        "## Issue 2: Observed Failing Behavior\n" + _observed_block(b.brief_hard) + "\n\n" + _environment_tail(a.brief_hard)
    )


def compose_fault_tasks(
    bundle_a: Path,
    bundle_b: Path,
    out_root: Path,
    *,
    manifest_path: Any = CONFIGURED_MANIFEST,
    heldout_material: bool = False,
) -> Path:
    """Compose two validated single-fault bundles of one repository into a `PreparedJavaTask`-compatible bundle.

    Requirements: same (DEV, unless `heldout_material`) split per manifest, checked from the bundle directory
    names before any bundle file is read; one repository (it names the composed task, `<repository>-composed-*`);
    different target methods, disjoint main files and disjoint hidden test files (so both hidden test patches
    apply together). The start workspace is A's start state plus B's fault and B's test removals.
    """
    from .artifacts import apply_patch_text
    from .signals import workspace_source_fingerprint

    if manifest_path is not None:
        ia, ib = _routed(bundle_a, manifest_path), _routed(bundle_b, manifest_path)
        check_composition_splits([(Path(bundle_a).name, ia.group_id, ia.split), (Path(bundle_b).name, ib.group_id, ib.split)],
                                 manifest_path=manifest_path, heldout_material=heldout_material)
    a = load_fault_primitive(bundle_a, manifest_path=manifest_path)
    b = load_fault_primitive(bundle_b, manifest_path=manifest_path)
    if a.repository != b.repository:
        raise ValueError(f"constituents come from different repositories ({a.repository!r}, {b.repository!r})")
    if (a.target_file, a.target_method) == (b.target_file, b.target_method):
        raise ValueError("constituents target the same method")
    if set(a.main_files) & set(b.main_files):
        raise ValueError(f"constituents share main files {sorted(set(a.main_files) & set(b.main_files))}")
    if set(a.reference_test_files) & set(b.reference_test_files):
        raise ValueError("constituents share hidden test files; their reference test patches would conflict")
    split = check_composition_splits(
        [(a.task_id, a.group_id, a.split), (b.task_id, b.group_id, b.split)],
        manifest_path=manifest_path,
        heldout_material=heldout_material,
    )
    if a.meta.get("parent_sha") != b.meta.get("parent_sha"):
        raise ValueError("constituents were generated from different base commits")
    first, second = sorted((a, b), key=lambda p: p.task_id)
    task_id, group_id = composed_identity(a.task_id, b.task_id)
    task_id = f"{a.repository}-{task_id}"
    bundle = Path(out_root) / task_id
    if bundle.exists():
        shutil.rmtree(bundle)
    ws = bundle / "workspace"
    shutil.copytree(first.bundle_dir / "workspace", ws, ignore=shutil.ignore_patterns(".git", "target"))
    ok, err = apply_patch_text(ws, second.fault_patch)
    if not ok:
        raise ValueError(f"fault of {second.task_id} does not apply to {first.task_id}'s start state: {err}")
    for rel in second.reference_test_files:
        shutil.copyfile(second.bundle_dir / "workspace" / rel, ws / rel)

    hidden = bundle / "hidden"
    hidden.mkdir(parents=True)
    (hidden / "reference_tests.patch").write_text(first.tests_patch + second.tests_patch, encoding="utf-8")
    (hidden / "reference_fix.patch").write_text(first.fix_patch + second.fix_patch, encoding="utf-8")
    (hidden / "fault.patch").write_text(first.fault_patch + second.fault_patch, encoding="utf-8")
    for p in (first, second):
        cdir = hidden / "constituents" / p.task_id
        cdir.mkdir(parents=True)
        (cdir / "reference_fix.patch").write_text(p.fix_patch, encoding="utf-8")
        (cdir / "reference_tests.patch").write_text(p.tests_patch, encoding="utf-8")
    # No `t0_baseline/` is copied: a T0 baseline is keyed by the start state's source fingerprint, and
    # the composed start differs from both constituents'. Pre-existing failures go to composition.json.

    brief = compose_fault_brief(first, second)
    (bundle / "brief_hard.md").write_text(brief, encoding="utf-8")
    (bundle / "brief_easy.md").write_text(brief, encoding="utf-8")
    composition = {
        "composer_version": COMPOSER_VERSION,
        "task_id": task_id,
        "group_id": group_id,
        "split": split.value,
        "learning_eligible": split == SplitKind.DEV and not heldout_material,
        "cg_role": UNSEEN_COMBINATION,
        "constituents": [first.task_id, second.task_id],
        "constituent_roles": {first.task_id: KNOWN_PRIMITIVE, second.task_id: KNOWN_PRIMITIVE},
        "constituent_groups": [first.group_id, second.group_id],
        "target_methods": [f"{p.target_file}:{p.target_method}" for p in (first, second)],
        "hidden_failing_tests": {p.task_id: list(p.hidden_failing_tests) for p in (first, second)},
        "symptom_lines": {p.task_id: p.symptom_lines for p in (first, second)},
        "forbidden_tokens": sorted(set(first.forbidden_tokens) | set(second.forbidden_tokens)),
        "baseline_failing_tests": sorted(set(first.baseline_failing) | set(second.baseline_failing)),
    }
    (hidden / "composition.json").write_text(json.dumps(composition, indent=1) + "\n", encoding="utf-8")
    bdir = bundle.resolve()
    meta = {
        "task_id": task_id,
        "repository": first.repository,
        "commit_sha": str(first.meta.get("commit_sha")),
        "parent_sha": str(first.meta.get("parent_sha")),
        "timestamp": max(str(first.meta.get("timestamp")), str(second.meta.get("timestamp"))),
        "bundle_dir": str(bdir),
        "workspace_dir": str(bdir / "workspace"),
        "hidden_dir": str(bdir / "hidden"),
        "reference_patch_path": str(bdir / "hidden" / "reference_tests.patch"),
        "reference_test_files": sorted(set(first.reference_test_files) | set(second.reference_test_files)),
        "reference_test_classes": sorted(set(first.reference_test_classes) | set(second.reference_test_classes)),
        "main_files": sorted(set(first.main_files) | set(second.main_files)),
        "maven_module": first.meta.get("maven_module"),
        "start_source_fingerprint": workspace_source_fingerprint(ws),
        "brief_easy_path": str(bdir / "brief_easy.md"),
        "brief_hard_path": str(bdir / "brief_hard.md"),
        "parent_failure_excerpt": first.failure_excerpt + "\n" + second.failure_excerpt,
        "validation_summary": {
            "validated": False,
            "validator_version": COMPOSER_VERSION,
            "source": "composed",
            "stratum": "composed",
            "cg_role": UNSEEN_COMBINATION,
            "hidden_failing_tests": sorted(set(first.hidden_failing_tests) | set(second.hidden_failing_tests)),
            "composition": {k: composition[k] for k in ("constituents", "constituent_roles", "constituent_groups", "target_methods", "learning_eligible")},
            "bug_description": "two independent single-method faults (see constituents)",
        },
    }
    (bundle / "task_meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    return bundle


def _hidden_run(task: Any, ws: Path, *, timeout_s: float) -> dict[str, Any]:
    from .task_spec import sandboxed_hidden_reference_tests

    out = sandboxed_hidden_reference_tests(task, ws, timeout_s=timeout_s)
    out.pop("output", None)
    out["status"] = out["status"].value
    return out


def validate_composed_bundle(bundle_dir: Path, *, timeout_s: float = 900.0, full_suite_timeout_s: float = 1500.0) -> CompositionValidationReport:
    """Run the 5-point validation of a composed Maven bundle with real offline Maven (sandboxed)."""
    from .artifacts import apply_patch_text
    from .signals import copy_workspace, reset_test_sources
    from .task_spec import run_sandboxed_maven
    from .tasks import PreparedJavaTask

    task = PreparedJavaTask.load(Path(bundle_dir))
    comp = json.loads((Path(task.hidden_dir) / "composition.json").read_text(encoding="utf-8"))
    a_id, b_id = comp["constituents"]
    f2p = {k: set(v) for k, v in comp["hidden_failing_tests"].items()}
    union = f2p[a_id] | f2p[b_id]
    fixes = {c: (Path(task.hidden_dir) / "constituents" / c / "reference_fix.patch").read_text(encoding="utf-8") for c in (a_id, b_id)}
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

        start = _hidden_run(task, state("start", ()), timeout_s=timeout_s)
        evidence["start"] = start
        collateral = sorted(set(start.get("failing", ())) - union)
        combined = bool(failing_f2p(start, a_id)) and bool(failing_f2p(start, b_id)) and not collateral
        if not combined:
            reasons.append(f"combined start must fail both constituents only (a={sorted(failing_f2p(start, a_id))}, b={sorted(failing_f2p(start, b_id))}, collateral={collateral})")

        pa = _hidden_run(task, state("partial_a", (fixes[a_id],)), timeout_s=timeout_s)
        pb = _hidden_run(task, state("partial_b", (fixes[b_id],)), timeout_s=timeout_s)
        evidence["partial_a"], evidence["partial_b"] = pa, pb
        partial_a_fails = pa["status"] != "passed" and not failing_f2p(pa, a_id) and bool(failing_f2p(pa, b_id))
        partial_b_fails = pb["status"] != "passed" and not failing_f2p(pb, b_id) and bool(failing_f2p(pb, a_id))
        if not partial_a_fails:
            reasons.append(f"partial repair {a_id} must fix it and still fail {b_id}: {pa['summary']}")
        if not partial_b_fails:
            reasons.append(f"partial repair {b_id} must fix it and still fail {a_id}: {pb['summary']}")

        complete_ws = state("complete", (fixes[a_id], fixes[b_id]))
        comp_run = _hidden_run(task, complete_ws, timeout_s=timeout_s)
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
        run = run_sandboxed_maven(full, ["test"], module=task.maven_module, timeout_s=full_suite_timeout_s)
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
        valid = combined and partial_a_fails and partial_b_fails and complete_passes and preservation_ok and brief_ok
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
