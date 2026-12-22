"""Task supply for the evoh-b final evaluation (work/evoh-b/lid-eval, package P2): a sealed prospective pool of
fresh single faults and their 2- and 3-fault composites, DEV composites of streamed primitives, and the filter
that keeps every composite out of the learning streams.

Pool pipeline (one `evoh pool` command each, `core/pool_cli.py`):

1. `exclusions`: every production method that a manifest task touches (DEV, HOLDOUT, VAULT, screen-excluded: fault
   targets, the methods the reference fixes of raf/mined/logprof tasks change, composite targets) or that an earlier
   fault candidate targeted. Methods are `relative_file#method` identifiers. DEV methods are listed plainly;
   methods of held-out and excluded tasks are only ever keyed hashes (`heldout_exclusion_hashes`).
2. `generate`: seeded target selection at the pinned HEAD with that exclusion as its filter, then
   `fault_inject.run_fault_injection` on those targets into a private directory (dry run unless `--live`, which needs a
   spend cap). Bundles are validated, screened single faults of split PROSPECTIVE.
3. `assign-panels`: primitives grouped by target method (group ids keyed by the pool key), groups ranked by
   HMAC-SHA256(declared seed, group id) and taken into the pilot panel until it holds `pilot_share` of the singles;
   the rest is the confirmatory panel.
4. `compose`: within each panel, every primitive in at most one composite (pair or triple). The panel's composable
   primitives (those with at least one structurally composable partner) set the plan (`composite_plan`: one triple
   per three pairs, at least one triple once three primitives are composable); triples are chosen first, greedily in
   keyed-hash order among candidates the composer's validation accepts, then a maximum set of disjoint valid pairs on
   the remaining primitives (`max_valid_matching`). Every primitive also stays a single task. `plan` estimates the
   counts beforehand (`plan_pool` for N singles, `plan_from_pool` for an assigned pool; no Maven).
5. `seal`: the pool manifest (`evoh.pool_manifest/v1`: ids, groups, panels, kinds, constituents, digests; never
   contents), a deterministic zstd tar of the bundles with its SHA-256, and a README stub of counts.

Probe-only panel (`panel: probe_only`, LID-2 design S2): fresh single faults measured in probe mode only, never in an
executor run, in their own private directory (`pool.json` marks it; panel, compose and the main seal refuse it):

1. `exclusions --prior-pool-manifest M --prior-pool-dir D` (with `--extend BASE`, the sealed pool's own generation
   exclusions): the base plus keyed hashes of every method a sealed pool task touches (`prior_pool_tasks`) and of
   every other target its generation, or another generation directory given (`--prior-attempts-dir`: abandoned
   attempts, model probes), attempted (`prior_pool_attempted`; `--allow-reattempts` lifts only these).
2. `generate --panel probe_only --count N`: one target per method id (overloads share one), generated in batches of
   ceil(missing / keep rate) until N screen-eligible singles exist, the targets run out or the spend cap stops it.
   `--dry-run` reports eligible counts and the estimate only (no directory, no call).
3. `compose --panel probe_only` (optional): a maximum set of disjoint validated pairs of the seal's selection
   (`PROBE_COMPOSE_RULE`); a pair's lineage is its two singles' groups (one cluster). `plan --panel probe_only` counts
   them without Maven.
4. `seal --panel probe_only`: the first N singles by HMAC-SHA256(seed, group id), each its own group, re-checked
   against the exclusions, and the pairs built on exactly that selection, into a separate manifest (`addendum_of`
   names the sealed main manifest and archive by digest; the main manifest is never rewritten) and archive.
   `verify --base-manifest` checks the link and the rows.

Critical properties (each has a test in `tests/test_heldout_pool.py`):

- C1 custody of held-out material: non-DEV and screen-excluded bundles, held-out archives (streamed in memory, never
  extracted) and held-out supply logs are read only inside `heldout_exclusion_hashes`, after the manifests routed
  them; it returns HMAC-SHA256 hashes under a local key kept outside the repository (only the key's SHA-256 is
  recorded) and counts, never names. `dev_exclusions` never opens a non-DEV bundle.
- C2 pool bundles are written only to a private directory outside the repository, any git work tree and every
  configured stream task root (`check_private_dir`).
- C3 what a pool step prints or writes outside the private directory carries no contents: ids, counts, costs, digests
  and booleans (no brief, diff, test, method or file name).
- C4 panels are a pure function of the declared seed and the keyed group ids, never of outcomes.
- C5 a composite is sealed only if it passed the composer's validation (every constituent fails at the start, every
  partial repair still fails, the complete repair passes, preservation, brief); constituents share the split
  PROSPECTIVE, composites are `learning_eligible: false`, and no primitive is a constituent of two composites (the
  analysis clusters a composite with its constituents; shared primitives would merge clusters).
- C6 composites (DEV and PROSPECTIVE) never enter a learning stream (`stream_withheld_reason`,
  `filter_stream_supply`).
- C7 a probe-only single targets no method that any DEV, held-out, VAULT, excluded or sealed-pool task touches or the
  sealed pool's generation attempted; the generation log names task ids and keyed target tokens, never a target,
  file, test or provider message (`mask_progress`).
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field
import functools
import hashlib
import hmac
from itertools import combinations, takewhile
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping, Sequence

from .compositional_tasks import (
    KNOWN_PRIMITIVE,
    UNSEEN_COMBINATION,
    CompositionValidationReport,
    FaultPrimitive,
    compose_fault_bundles,
    constituent_hidden_tests,
    constituent_problems,
    load_fault_primitive,
    record_validation,
    validate_composed_bundle,
)
from .mining import extract_touched_methods
from .p_assign import SplitRoutingError, build_forced_dev_addendum
from .paths import data_home
from .records import SplitKind, sha256_json
from .supply_common import REPO_ROOT, git, java_methods

EXCLUSIONS_SCHEMA = "evoh.pool_exclusions/v1"
PANELS_SCHEMA = "evoh.pool_panels/v1"
COMPOSITES_SCHEMA = "evoh.pool_composites/v1"
POOL_MANIFEST_SCHEMA = "evoh.pool_manifest/v1"
DEV_COMPOSITES_SCHEMA = "evoh.dev_composites/v1"
ROUTING_PROTOCOL = "evoh.lid-eval.pool-routing.v1"
METHOD_ID_FORMAT = "relative_file#method"
HMAC_RULE = "HMAC-SHA256(key, 'method' NUL relative_file#method)"

SINGLE, COMPOSITE2, COMPOSITE3 = "single", "composite2", "composite3"
KINDS = (SINGLE, COMPOSITE2, COMPOSITE3)
PILOT, CONFIRMATORY = "pilot", "confirmatory"
PANELS = (PILOT, CONFIRMATORY)
DEFAULT_PANEL_SEED = "evoh-b.lid-eval.panels.v1"
DEFAULT_COMPOSE_SEED = "evoh-b.lid-eval.compose.v1"
DEFAULT_DEV_COMPOSE_SEED = "evoh-b.lid-eval.dev-composites.v1"
DEFAULT_FAULT_SEED = "evoh-b.lid-eval.faults.v1"
DEFAULT_PILOT_SHARE = 0.25
# The probe-only panel (`frozen_eval.PROBE_ONLY_PANEL`): measured in probe mode only, its own private pool directory.
PROBE_ONLY = "probe_only"
PROBE_POOL_FILE, PROBE_POOL_SCHEMA = "pool.json", "evoh.probe_pool/v1"
DEFAULT_PROBE_SEED = "evoh-b.lid-eval.probe-panel.v1"
PRIOR_TASKS, PRIOR_ATTEMPTED = "prior_pool_tasks", "prior_pool_attempted"
# Declared composite mix: about one triple per three pairs (a block of 3 pairs + 1 triple uses 9 primitives).
PAIRS_PER_TRIPLE = 3

SINGLES_DIR, SUPPLY_DIR, COMPOSITES_DIR, LOGS_DIR = "singles", "supply", "composites", "logs"
PANELS_FILE, ROUTING_FILE, COMPOSITES_INDEX = "panels.json", "routing-manifest.json", "index.json"
ATTEMPTS_FILE, STAGING_DIR = "attempts.jsonl", ".staging"
# Never archived: nested git metadata (recreated on copy), build output, run-time hidden-evaluation logs, caches.
_ARCHIVE_SKIP = frozenset({".git", "target", "hidden_eval_logs", "__pycache__"})
_NON_MAVEN_SOURCES = frozenset({"vek", "frontier"})  # TaskSpec kinds: no production methods of the target repository
_PATCHES = ("reference_fix.patch", "injection.patch", "fault.patch")


class PoolCustodyError(RuntimeError):
    """A pool step would break custody (an output location, a key, a sealed artifact)."""


class ExclusionEvidenceMissing(RuntimeError):
    """The touched methods of a task cannot be determined: exclusions fail closed."""


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _half_up(x: float) -> int:
    """`x` rounded half up (`round` rounds half to even)."""
    return int(x + 0.5)


def _write_json(path: Path, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _jsonl(path: Path | bytes) -> Iterator[dict[str, Any]]:
    text = path.decode("utf-8", errors="replace") if isinstance(path, bytes) else Path(path).read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            yield row


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Locations and keys ──────────────────────────────────────────────────────────────────────


def _real(path: Path) -> Path:
    """`path` with every existing component resolved (symlinks followed); missing tail components appended."""
    p = Path(path).expanduser().absolute()
    missing: list[str] = []
    while not p.exists() and p != p.parent:
        missing.append(p.name)
        p = p.parent
    return Path(os.path.realpath(p)).joinpath(*reversed(missing))


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _git_work_tree(path: Path) -> Path | None:
    for anc in (path, *path.parents):
        if (anc / ".git").exists():
            return anc
    return None


def check_private_dir(path: Path, *, task_roots: Sequence[Path] = (), repo_roots: Sequence[Path] = (REPO_ROOT,)) -> Path:
    """The resolved private pool directory, or `PoolCustodyError` (C2).

    Refused: a path inside the repository (`repo_roots`), inside any git work tree, or inside (or equal to) a
    configured stream task root. Nothing is created here."""
    real = _real(Path(path))
    for root in repo_roots:
        if _within(real, _real(Path(root))):
            raise PoolCustodyError("the pool directory must be outside the repository")
    if _git_work_tree(real) is not None:
        raise PoolCustodyError("the pool directory must be outside every git work tree")
    for root in task_roots:
        if _within(real, _real(Path(root))):
            raise PoolCustodyError("the pool directory must be outside every configured stream task root")
    return real


def _private_mkdir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def default_key_path() -> Path:
    """The pool key: `$XDG_DATA_HOME/evoh/lid-eval/pool.key` (created on first use, owner-only)."""
    return data_home() / "evoh" / "lid-eval" / "pool.key"


def load_pool_key(path: Path | None = None, *, create: bool = True) -> bytes:
    """The local pool key (HMAC key of held-out exclusions and pool group ids); never inside the repository.

    Custody is detective (as for the assignment secret): only its SHA-256 is recorded anywhere."""
    from .daily import load_or_create_secret

    p = Path(path) if path is not None else default_key_path()
    if _within(_real(p), _real(REPO_ROOT)) or _git_work_tree(_real(p)) is not None:
        raise PoolCustodyError("the pool key must live outside the repository and every git work tree")
    if not p.is_file() and not create:
        raise FileNotFoundError(f"pool key not found: {p}")
    return load_or_create_secret(p)


def key_digest(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()


def keyed(key: bytes, domain: str, text: str) -> str:
    """HMAC-SHA256 of `domain NUL text` under `key` (hex)."""
    return hmac.new(key, domain.encode("utf-8") + b"\0" + text.encode("utf-8"), hashlib.sha256).hexdigest()


def _rank(seed: str, text: str) -> str:
    """Keyed rank of `text` under a declared (public) seed."""
    return hmac.new(seed.encode("utf-8"), text.encode("utf-8"), hashlib.sha256).hexdigest()


# ── Touched methods ─────────────────────────────────────────────────────────────────────────


def method_id(file: str, method: str) -> str:
    return f"{file}#{method}"


def normalize_method_id(raw: Any) -> str | None:
    """`file#method` from `file#method`, `file#method@line` (fault targets) or `file:method` (composition targets)."""
    s = str(raw or "").strip()
    if "#" in s:
        file, _, rest = s.partition("#")
    elif ":" in s:
        file, _, rest = s.rpartition(":")
    else:
        return None
    name = rest.split("@", 1)[0].strip()
    return method_id(file.strip(), name) if file.strip() and name else None


def _is_main_java(rel: str) -> bool:
    return "/src/main/java/" in f"/{rel}" and rel.endswith(".java")


def _as_list(v: Any) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    if isinstance(v, str) and v.startswith("["):
        try:
            return [str(x) for x in json.loads(v.replace("'", '"'))]
        except json.JSONDecodeError:
            return []
    return []


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class FileChange:
    """The changed lines of one file in a unified diff (old side: removed lines and insertion points)."""

    old_path: str | None
    new_path: str | None
    old_lines: set[int] = field(default_factory=set)
    new_lines: set[int] = field(default_factory=set)


def _diff_path(raw: str, prefix: str) -> str | None:
    p = raw.split("\t", 1)[0].strip()
    if p == "/dev/null":
        return None
    return p[len(prefix):] if p.startswith(prefix) else p


def patch_changes(patch_text: str) -> list[FileChange]:
    """Per-file changed lines of a unified (git) diff; hunk line counts delimit hunks, so content lines that look
    like headers are read as content."""
    out: list[FileChange] = []
    cur: FileChange | None = None
    old_path: str | None = None
    old = new = rem_old = rem_new = 0
    for ln in patch_text.splitlines():
        if cur is not None and (rem_old > 0 or rem_new > 0):
            tag = ln[:1]
            if tag == "\\":
                continue
            if tag == "-":
                cur.old_lines.add(old)
                old += 1
                rem_old -= 1
            elif tag == "+":
                cur.new_lines.add(new)
                cur.old_lines.add(max(old, 1))
                new += 1
                rem_new -= 1
            else:
                old += 1
                new += 1
                rem_old -= 1
                rem_new -= 1
            continue
        if ln.startswith("--- "):
            old_path = _diff_path(ln[4:], "a/")
        elif ln.startswith("+++ "):
            cur = FileChange(old_path, _diff_path(ln[4:], "b/"))
            out.append(cur)
        elif (m := _HUNK_RE.match(ln)) and cur is not None:
            old, rem_old = int(m.group(1)), int(m.group(2)) if m.group(2) is not None else 1
            new, rem_new = int(m.group(3)), int(m.group(4)) if m.group(4) is not None else 1
    return out


def methods_at_lines(source: str, lines: Iterable[int]) -> set[str]:
    """Names of the top-level-type methods (annotations and comments included) that contain any of `lines`."""
    wanted = sorted(set(lines))
    spans = [(source.count("\n", 0, jm.decl_start) + 1, source.count("\n", 0, jm.body_close) + 1, jm.name)
             for jm in java_methods(source)]
    return {name for a, b, name in spans if any(a <= n <= b for n in wanted)}


Reader = Callable[[str], "str | None"]


def patch_touched_methods(patch_text: str, *, pre: Reader | None, post: Reader | None) -> set[str]:
    """`file#method` ids of production Java methods a patch changes.

    Precise part: old-side lines mapped onto the methods of the pre-image (`pre(rel)`), new-side lines onto the
    post-image (`post(rel)`). Heuristic part (`mining.extract_touched_methods`): hunk-header and declaration names,
    which also catches methods a fix adds. A reader that cannot supply a changed file fails closed."""
    out = set(extract_touched_methods(patch_text))
    for ch in patch_changes(patch_text):
        for path, lines, reader in ((ch.old_path, ch.old_lines, pre), (ch.new_path, ch.new_lines, post)):
            if not path or reader is None or not lines or not _is_main_java(path):
                continue
            text = reader(path)
            if text is None:
                raise ExclusionEvidenceMissing("a patched production file is missing from its bundle or commit")
            out |= {method_id(path, name) for name in methods_at_lines(text, lines)}
    return {m for m in out if _is_main_java(m.partition("#")[0])}


def meta_touched_methods(meta: Mapping[str, Any]) -> set[str]:
    """Methods recorded in task metadata: the fault target, `touched_methods`, composition targets."""
    vs = meta.get("validation_summary") or {}
    out: set[str] = set()
    target = vs.get("target") or {}
    if isinstance(target, Mapping) and target.get("file") and target.get("method"):
        out.add(method_id(str(target["file"]), str(target["method"])))
    comp = vs.get("composition") or {}
    for raw in _as_list(vs.get("touched_methods")) + _as_list(comp.get("target_methods") if isinstance(comp, Mapping) else None):
        mid = normalize_method_id(raw)
        if mid and _is_main_java(mid.partition("#")[0]):
            out.add(mid)
    return out


def _git_show(repo: Path, sha: str, rel: str) -> str | None:
    proc = subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{rel}"], capture_output=True)
    return proc.stdout.decode("utf-8", errors="replace") if proc.returncode == 0 else None


def commit_touched_methods(repo: Path, parent_sha: str, commit_sha: str) -> set[str]:
    """Methods a commit changes (`parent..commit`), from the source repository."""
    try:
        diff = git(repo, "diff", "--no-color", "--no-ext-diff", "-U3", parent_sha, commit_sha)
    except RuntimeError as exc:
        raise ExclusionEvidenceMissing(f"commit not available in the source repository: {str(exc)[:120]}") from exc
    return patch_touched_methods(diff, pre=lambda rel: _git_show(repo, parent_sha, rel),
                                 post=lambda rel: _git_show(repo, commit_sha, rel))


class _DirView:
    """A task bundle on disk."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def read(self, rel: str) -> str | None:
        p = self.root / rel
        return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None


class _MemView:
    """A task bundle's members streamed from an archive (never written to disk)."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, rel: str) -> str | None:
        data = self.files.get(rel)
        return data.decode("utf-8", errors="replace") if data is not None else None


def bundle_touched_methods(view: Any, *, repo: Path | None) -> set[str]:
    """Every production method a task bundle touches (`view.read(rel)` reads a bundle file).

    Recorded metadata (`meta_touched_methods`), the reference fix mapped onto the start workspace (its pre-image), the
    injection patch mapped onto the start workspace (its post-image), and hunk-header names of the fault patch (the
    generator's raw diff, whose line numbers may be off); a bundle without a reference fix (a mined task) is read from
    its fix commit in `repo`, and fails closed without it."""
    raw = view.read("task_meta.json")
    if raw is None:
        raise ExclusionEvidenceMissing("bundle has no task_meta.json")
    meta = json.loads(raw)
    out = meta_touched_methods(meta)
    start = lambda rel: view.read(f"workspace/{rel}")  # noqa: E731
    fix = view.read("hidden/reference_fix.patch")
    if fix is not None:
        out |= patch_touched_methods(fix, pre=start, post=None)
    injection = view.read("hidden/injection.patch")
    if injection is not None:
        out |= patch_touched_methods(injection, pre=None, post=start)
    fault = view.read("hidden/fault.patch")
    if fault is not None:
        out |= patch_touched_methods(fault, pre=None, post=None)
    if fix is None:
        parent, commit = str(meta.get("parent_sha") or ""), str(meta.get("commit_sha") or "")
        if repo is None or not parent or not commit:
            raise ExclusionEvidenceMissing("bundle has no reference fix; its fix commit needs the source repository (--repo)")
        out |= commit_touched_methods(Path(repo), parent, commit)
    return out


def _row_methods(row: Mapping[str, Any]) -> set[str]:
    """Methods of a supply-log row (`target`) or a registry row (task metadata)."""
    out = meta_touched_methods(row)
    mid = normalize_method_id(row.get("target"))
    if mid:
        out.add(mid)
    return out


def _find_bundle(task_roots: Sequence[Path], task_id: str) -> Path | None:
    for root in task_roots:
        p = Path(root) / task_id
        if p.is_dir():
            return p
    return None


# ── Exclusions ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ExclusionSources:
    """Where exclusions come from. Manifests route every task before any bundle is read; `supply_logs` are
    DEV-readable candidate logs (rows of held-out tasks in them are hashed, never listed); `heldout_supply_logs`
    and `heldout_archives` are held-out material, read only by `heldout_exclusion_hashes`."""

    manifests: tuple[Path, ...]
    task_roots: tuple[Path, ...]
    repo: Path | None = None
    supply_logs: tuple[Path, ...] = ()
    heldout_supply_logs: tuple[Path, ...] = ()
    heldout_archives: tuple[Path, ...] = ()


def _split_index(manifests: Sequence[Path]) -> Any:
    from .user_manifest import load_split_index

    return load_split_index(manifests)


def _is_dev(index: Any, task_id: str) -> bool:
    info = index.get(task_id)
    return info is not None and info.split == SplitKind.DEV and task_id not in index.excluded


def dev_exclusions(src: ExclusionSources) -> tuple[set[str], dict[str, int]]:
    """Plain `file#method` ids touched by DEV tasks, plus earlier fault targets of DEV-readable supply logs.

    Only bundles the manifests route to DEV are opened; DEV tasks of TaskSpec kinds (VEK, frontier) touch no
    production method of the repository. A DEV task without a bundle fails closed."""
    index = _split_index(src.manifests)
    methods: set[str] = set()
    counts: Counter[str] = Counter()
    missing: list[str] = []
    for tid in sorted(index.infos):
        if not _is_dev(index, tid):
            continue
        bundle = _find_bundle(src.task_roots, tid)
        if bundle is None:
            if index.get(tid).source in _NON_MAVEN_SOURCES:
                counts["dev_tasks_non_maven"] += 1
            else:
                missing.append(tid)
            continue
        if not (bundle / "task_meta.json").is_file():
            counts["dev_tasks_non_maven"] += 1
            continue
        methods |= bundle_touched_methods(_DirView(bundle), repo=src.repo)
        counts["dev_tasks_read"] += 1
    if missing:
        raise ExclusionEvidenceMissing(f"{len(missing)} DEV task(s) have no bundle under the task roots: {missing[:5]}")
    for log in src.supply_logs:
        for row in _jsonl(Path(log)):
            tid = str(row.get("task_id") or "")
            if tid and (tid in index.excluded or (index.get(tid) is not None and not _is_dev(index, tid))):
                counts["supply_rows_hashed"] += 1  # a held-out or excluded task's row: hashed, never listed
                continue
            methods |= _row_methods(row)
            counts["supply_rows_listed"] += 1
    counts["dev_methods"] = len(methods)
    return methods, dict(sorted(counts.items()))


@contextlib.contextmanager
def _tar_stream(path: Path) -> Iterator[tarfile.TarFile]:
    """A streaming tar reader (`.tar.zst` through the zstd CLI, which also handles the archives' 128 MiB window)."""
    path = Path(path)
    if not path.name.endswith(".zst"):
        with tarfile.open(path, mode="r|*") as tf:
            yield tf
        return
    proc = subprocess.Popen(["zstd", "-dc", "--long=27", "-q", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdout is not None
    ok = False
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            yield tf
        proc.stdout.read()
        ok = True
    finally:
        proc.stdout.close()
        rc = proc.wait()
        if ok and rc != 0:
            raise RuntimeError(f"cannot decompress archive {path.name} (zstd exit {rc})")


def _archive_member_wanted(rest: Sequence[str]) -> bool:
    if tuple(rest) == ("task_meta.json",):
        return True
    if len(rest) == 2 and rest[0] == "hidden" and rest[1] in _PATCHES:
        return True
    return len(rest) >= 2 and rest[0] == "workspace" and _is_main_java("/".join(rest[1:]))


def _archive_material(archive: Path, wanted: Collection[str]) -> tuple[dict[str, _MemView], list[dict[str, Any]]]:
    """Bundles of `wanted` tasks (metadata, patches, start-state production sources) and held-out rows (registry rows
    of `wanted` tasks, every `supply/heldout/*.jsonl` row), read from a tar stream in memory."""
    views: dict[str, _MemView] = {}
    rows: list[dict[str, Any]] = []
    with _tar_stream(archive) as tf:
        for member in tf:
            if not member.isfile():
                continue
            parts = PurePosixPath(member.name.removeprefix("./")).parts
            if "tasks" in parts:
                rest = parts[parts.index("tasks") + 1:]
                if rest == ("registry.jsonl",):
                    fh = tf.extractfile(member)
                    rows += [r for r in _jsonl(fh.read() if fh else b"") if str(r.get("task_id")) in wanted]
                elif len(rest) >= 2 and rest[0] in wanted and _archive_member_wanted(rest[1:]):
                    fh = tf.extractfile(member)
                    views.setdefault(rest[0], _MemView()).files["/".join(rest[1:])] = fh.read() if fh else b""
            elif "supply" in parts and "heldout" in parts and parts[-1].endswith(".jsonl"):
                fh = tf.extractfile(member)
                rows += list(_jsonl(fh.read() if fh else b""))
    return views, rows


@dataclass(frozen=True)
class HeldoutHashes:
    """Keyed hashes of held-out and excluded tasks' methods, with counts only."""

    hashes: frozenset[str]
    tasks: int
    tasks_resolved: int
    rows: int

    def counts(self) -> dict[str, int]:
        return {"tasks": self.tasks, "tasks_resolved": self.tasks_resolved, "rows": self.rows, "hashes": len(self.hashes)}


def heldout_exclusion_hashes(src: ExclusionSources, *, key: bytes) -> HeldoutHashes:
    """Keyed hashes (`HMAC_RULE`) of every method touched by a HOLDOUT, VAULT, PROSPECTIVE or screen-excluded task (C1).

    This is the only reader of held-out material in this package, and it is mechanical: bundles under the task roots
    (by name, after routing), held-out archives streamed in memory (never extracted), held-out supply logs, and the
    rows of DEV-readable supply logs that belong to those tasks. Nothing but hashes and counts leaves the function.
    A held-out or excluded task with no readable material anywhere fails closed (count only)."""
    index = _split_index(src.manifests)
    wanted = {tid for tid, info in index.infos.items() if info.split != SplitKind.DEV} | set(index.excluded)
    try:
        return _heldout_hashes(src, index, wanted, key)
    except ExclusionEvidenceMissing as exc:  # messages here are generic or counts; drop any chained traceback
        raise ExclusionEvidenceMissing(str(exc)) from None
    except Exception as exc:  # never let a message or chained traceback carry held-out content
        raise ExclusionEvidenceMissing(f"{type(exc).__name__} while reading held-out material") from None


def _heldout_hashes(src: ExclusionSources, index: Any, wanted: set[str], key: bytes) -> HeldoutHashes:
    hashes: set[str] = set()
    resolved: set[str] = set()
    rows = 0

    def take(methods: Iterable[str]) -> None:
        hashes.update(keyed(key, "method", m) for m in methods)

    for tid in sorted(wanted):
        bundle = _find_bundle(src.task_roots, tid)
        if bundle is not None and (bundle / "task_meta.json").is_file():
            take(bundle_touched_methods(_DirView(bundle), repo=src.repo))
            resolved.add(tid)
    for archive in src.heldout_archives:
        views, arch_rows = _archive_material(Path(archive), wanted)
        for tid, view in sorted(views.items()):
            if view.read("task_meta.json") is not None:
                take(bundle_touched_methods(view, repo=src.repo))
                resolved.add(tid)
        for row in arch_rows:
            found = _row_methods(row)
            take(found)
            rows += 1
            if found and str(row.get("task_id")) in wanted:
                resolved.add(str(row.get("task_id")))
    for log in src.heldout_supply_logs:
        for row in _jsonl(Path(log)):
            found = _row_methods(row)
            take(found)
            rows += 1
            if found and str(row.get("task_id")) in wanted:
                resolved.add(str(row.get("task_id")))
    for log in src.supply_logs:
        for row in _jsonl(Path(log)):
            if str(row.get("task_id") or "") in wanted:
                found = _row_methods(row)
                take(found)
                rows += 1
                if found:
                    resolved.add(str(row.get("task_id")))
    missing = len(wanted - resolved)
    if missing:
        raise ExclusionEvidenceMissing(f"{missing} held-out or excluded task(s) have no readable material in the given "
                                       "task roots, archives and supply logs")
    return HeldoutHashes(frozenset(hashes), len(wanted), len(resolved), rows)


def build_exclusions(src: ExclusionSources, *, key: bytes, created: str | None = None) -> dict[str, Any]:
    """The `evoh.pool_exclusions/v1` document: plain DEV method ids, keyed hashes of the rest, counts (C1, C3)."""
    plain, dev_counts = dev_exclusions(src)
    held = heldout_exclusion_hashes(src, key=key)
    doc: dict[str, Any] = {
        "schema": EXCLUSIONS_SCHEMA,
        "created": created or _today(),
        "method_id": METHOD_ID_FORMAT,
        "manifests": [{"name": Path(p).name, "sha256": _file_sha256(Path(p))} for p in src.manifests],
        "key_sha256": key_digest(key),
        "hmac": HMAC_RULE,
        "dev": {"methods": sorted(plain), "counts": dev_counts},
        "heldout": {"hashes": sorted(held.hashes), "counts": held.counts()},
    }
    doc["exclusions_sha256"] = sha256_json(doc)
    return doc


def exclusions_summary(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Counts only (what `evoh pool exclusions` prints)."""
    out = {"dev_methods": len(doc["dev"]["methods"]), "dev": dict(doc["dev"]["counts"]),
           "heldout_hashes": len(doc["heldout"]["hashes"]), "heldout": dict(doc["heldout"]["counts"]),
           "key_sha256": doc["key_sha256"][:12], "exclusions_sha256": doc["exclusions_sha256"][:12]}
    prior = doc.get("prior_pool")
    if prior:
        out.update({PRIOR_TASKS: len(prior["tasks"]["hashes"]), PRIOR_ATTEMPTED: len(prior["attempted"]["hashes"]),
                    "prior_pool": dict(prior["counts"]), "prior_pool_manifest_sha256": prior["manifest"]["manifest_sha256"][:16]})
        if doc.get("extends"):
            out["extends_exclusions_sha256"] = str(doc["extends"]["exclusions_sha256"])[:12]
    return out


@dataclass(frozen=True)
class TargetExclusion:
    """Target filter for `fault_inject` (`exclude=`): true for a method that is listed or whose keyed hash is.

    `tiers` are further keyed-hash categories in order (a sealed pool's tasks, then its other attempts); `dropped`
    names categories of the document deliberately left out; `digest` is the document's `exclusions_sha256`."""

    plain: frozenset[str]
    hashed: frozenset[str]
    key: bytes = field(repr=False)
    tiers: tuple[tuple[str, frozenset[str]], ...] = ()
    digest: str = ""
    dropped: tuple[str, ...] = ()

    def categories(self) -> tuple[str, ...]:
        return ("dev", "heldout", *(name for name, _ in self.tiers), *self.dropped)

    def category_of(self, mid: str) -> str | None:
        """Which category excludes method id `mid` (the first that lists it), or None."""
        if mid in self.plain:
            return "dev"
        h = keyed(self.key, "method", mid)
        if h in self.hashed:
            return "heldout"
        return next((name for name, hashes in self.tiers if h in hashes), None)

    def excludes_id(self, mid: str) -> bool:
        return self.category_of(mid) is not None

    def __call__(self, target: Any) -> bool:
        return self.excludes_id(method_id(target.file, target.method))


def _check_exclusions_doc(doc: Mapping[str, Any], *, key: bytes, name: str) -> None:
    if doc.get("schema") != EXCLUSIONS_SCHEMA:
        raise ValueError(f"{name}: not an {EXCLUSIONS_SCHEMA} document")
    if sha256_json({k: v for k, v in doc.items() if k != "exclusions_sha256"}) != doc.get("exclusions_sha256"):
        raise PoolCustodyError(f"{name}: content does not match its exclusions_sha256")
    if doc.get("key_sha256") != key_digest(key):
        raise PoolCustodyError(f"{name}: held-out hashes were made under another pool key")


def load_exclusions(path: Path, *, key: bytes, allow_reattempts: bool = False) -> TargetExclusion:
    """Load an exclusions document; refuses a document hashed under another key or altered after it was written.

    A document extended with a sealed pool (`prior_pool`) also excludes that pool's task methods and, unless
    `allow_reattempts`, the other targets its generation attempted."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    _check_exclusions_doc(doc, key=key, name=Path(path).name)
    tiers: list[tuple[str, frozenset[str]]] = []
    dropped: list[str] = []
    prior = doc.get("prior_pool")
    if prior:
        tiers.append((PRIOR_TASKS, frozenset(prior["tasks"]["hashes"])))
        if allow_reattempts:
            dropped.append(PRIOR_ATTEMPTED)
        else:
            tiers.append((PRIOR_ATTEMPTED, frozenset(prior["attempted"]["hashes"])))
    return TargetExclusion(frozenset(doc["dev"]["methods"]), frozenset(doc["heldout"]["hashes"]), key, tuple(tiers),
                           str(doc["exclusions_sha256"]), tuple(dropped))


# ── A sealed pool as an exclusion source (for a later, separate panel) ──────────────────────


@dataclass(frozen=True)
class PriorPoolHashes:
    """Keyed hashes of a sealed pool's methods: those its tasks touch, and the other targets its generation attempted
    (supply logs and dry-run prompts of the private pool directory). Counts and digests only."""

    tasks: frozenset[str]
    attempted: frozenset[str]
    singles: int
    composites: int
    supply_rows: int
    manifest: Mapping[str, Any] = field(default_factory=dict)
    generation: Mapping[str, Any] = field(default_factory=dict)
    source: str = ""
    extra_attempted: frozenset[str] = frozenset()  # targets of other generation directories (`attempt_dirs`)
    attempt_dirs: int = 0
    attempt_dir_rows: int = 0

    def counts(self) -> dict[str, int]:
        return {"singles": self.singles, "composites": self.composites, "task_methods": len(self.tasks),
                "attempted_methods": len(self.attempted), "supply_rows": self.supply_rows,
                "attempt_dirs": self.attempt_dirs, "attempt_dir_rows": self.attempt_dir_rows,
                "attempt_dir_methods": len(self.extra_attempted)}


def _pool_archive_views(archive: Path, rel_of: Mapping[str, str]) -> dict[str, _MemView]:
    """Bundles of a sealed pool archive (`<kind dir>/<task id>/...`, metadata, patches, start-state production
    sources), read from a tar stream in memory and keyed by task id."""
    views: dict[str, _MemView] = {}
    with _tar_stream(archive) as tf:
        for member in tf:
            if not member.isfile():
                continue
            parts = PurePosixPath(member.name.removeprefix("./")).parts
            tid = rel_of.get("/".join(parts[:2])) if len(parts) > 2 else None
            if tid and _archive_member_wanted(parts[2:]):
                fh = tf.extractfile(member)
                views.setdefault(tid, _MemView()).files["/".join(parts[2:])] = fh.read() if fh else b""
    return {t: v for t, v in views.items() if v.read("task_meta.json") is not None}


_TARGET_TOKEN = re.compile(r"([\w$./-]*/src/main/java/[\w$./-]+\.java)#([A-Za-z_$][\w$]*)")
_ATTEMPT_ROW_LOGS = frozenset({"fault_candidates.jsonl", "fault_replies.jsonl", "registry.jsonl", "rejected.jsonl"})
_ATTEMPT_SKIP_DIRS = frozenset({"tmp", "head_baseline", COMPOSITES_DIR, STAGING_DIR, "hidden_eval_logs", ".git"})


def _attempted_targets(root: Path) -> tuple[set[str], int]:
    """Method ids of every target a generation directory (or a tree of them) records, and the rows and lines read:
    supply logs, registry and rejection rows (`target` and touched methods), dry-run prompts, and production method
    ids named in its text logs (`*.log`: a failed call is recorded nowhere else). Bundles, build and scratch
    directories are not read."""
    found: set[str] = set()
    rows = 0
    for here, dirs, files in os.walk(Path(root)):
        if "task_meta.json" in files:  # a task bundle: its registry row is read instead
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in _ATTEMPT_SKIP_DIRS)
        for name in sorted(files):
            path = Path(here) / name
            if name in _ATTEMPT_ROW_LOGS:
                for row in _jsonl(path):
                    rows += 1
                    found |= _row_methods(row)
            elif Path(here).name == "fault_prompts" and name.endswith(".json"):
                target = json.loads(path.read_text(encoding="utf-8")).get("target")
                rows += 1
                if isinstance(target, Mapping) and target.get("file") and target.get("method"):
                    found.add(method_id(str(target["file"]), str(target["method"])))
            elif name.endswith(".log"):
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    rows += 1
                    found.update(method_id(f.lstrip("./"), m) for f, m in _TARGET_TOKEN.findall(line))
    return found, rows


def prior_pool_hashes(manifest_path: Path, *, key: bytes, pool_dir: Path | None = None, archive: Path | None = None,
                      attempt_dirs: Sequence[Path] = ()) -> PriorPoolHashes:
    """Keyed hashes of a sealed main pool's methods (C1, C7): every method its tasks (singles and composites) touch,
    from the sealed `archive` (streamed in memory, checked against the manifest's SHA-256) or else the private
    `pool_dir`; with `pool_dir`, also every other target its generation attempted (`_attempted_targets`), and the
    targets of other generation directories (`attempt_dirs`: abandoned attempts, model probes). Mechanical: nothing
    but hashes and counts leaves the function, and a task without a readable bundle fails closed (counts only)."""
    if pool_dir is None and archive is None:
        raise ValueError("a sealed pool is read from its private directory or its sealed archive")
    doc = _load_main_manifest(Path(manifest_path))
    missing_dirs = sum(1 for d in attempt_dirs if not Path(d).is_dir())
    if missing_dirs:
        raise ExclusionEvidenceMissing(f"{missing_dirs} attempt director(y/ies) not found")
    try:
        return _prior_pool_hashes(doc, Path(manifest_path).name, key=key, pool_dir=pool_dir, archive=archive,
                                  attempt_dirs=attempt_dirs)
    except (ExclusionEvidenceMissing, PoolCustodyError) as exc:  # counts or generic messages; drop chained tracebacks
        raise type(exc)(str(exc)) from None
    except Exception as exc:  # never let a message or chained traceback carry pool content
        raise ExclusionEvidenceMissing(f"{type(exc).__name__} while reading the sealed pool") from None


def _prior_pool_hashes(doc: Mapping[str, Any], name: str, *, key: bytes, pool_dir: Path | None,
                       archive: Path | None, attempt_dirs: Sequence[Path]) -> PriorPoolHashes:
    rows = list(doc["rows"])
    rel_of = {str(r["bundle_relpath"]): str(r["task_id"]) for r in rows}
    if archive is not None:
        if _file_sha256(Path(archive)) != doc["archive"]["sha256"]:
            raise PoolCustodyError("the archive does not match the pool manifest's SHA-256")
        views: Mapping[str, Any] = _pool_archive_views(Path(archive), rel_of)
    else:
        root = Path(pool_dir)  # type: ignore[arg-type]
        views = {tid: _DirView(root / rel) for rel, tid in rel_of.items() if (root / rel / "task_meta.json").is_file()}
    missing = [r for r in rows if str(r["task_id"]) not in views]
    if missing:
        n_single = sum(1 for r in missing if r.get("kind") == SINGLE)
        raise ExclusionEvidenceMissing(f"{n_single} single(s) and {len(missing) - n_single} composite(s) of the sealed "
                                       "pool have no readable bundle")
    tasks: set[str] = set()
    for tid in sorted(views):
        tasks.update(keyed(key, "method", m) for m in bundle_touched_methods(views[tid], repo=None))
    attempted: set[str] = set()
    supply_rows = 0
    if pool_dir is not None:
        found, supply_rows = _attempted_targets(Path(pool_dir))
        attempted = {keyed(key, "method", m) for m in found} - tasks
    extra: set[str] = set()
    extra_rows = 0
    for d in attempt_dirs:
        found, n = _attempted_targets(Path(d))
        extra.update(keyed(key, "method", m) for m in found)
        extra_rows += n
    gen = doc.get("generation") or {}
    singles = sum(1 for r in rows if r.get("kind") == SINGLE)
    generation = {"targets": int(gen.get("targets") or 0), "validated": int(gen.get("validated") or 0),
                  "screen_eligible_singles": singles, "spent_usd": float(gen.get("spent_usd") or 0.0),
                  "generator_models": list(gen.get("generator_models") or ())}
    return PriorPoolHashes(frozenset(tasks), frozenset(attempted), singles, len(rows) - singles, supply_rows,
                           manifest={"name": name, "manifest_sha256": doc["manifest_sha256"],
                                     "archive_sha256": doc["archive"]["sha256"]},
                           generation=generation,
                           source="+".join(s for s, v in (("archive", archive), ("pool_dir", pool_dir)) if v is not None),
                           extra_attempted=frozenset(extra - tasks), attempt_dirs=len(attempt_dirs),
                           attempt_dir_rows=extra_rows)


def manifests_not_in(doc: Mapping[str, Any], manifests: Sequence[Path]) -> list[str]:
    """Names of `manifests` whose (name, SHA-256) the exclusions document `doc` was not built from."""
    recorded = {(str(m.get("name")), str(m.get("sha256"))) for m in doc.get("manifests") or ()}
    return [Path(p).name for p in manifests if (Path(p).name, _file_sha256(Path(p))) not in recorded]


def extend_exclusions(base: Mapping[str, Any], *, key: bytes, prior: PriorPoolHashes, base_name: str = "",
                      created: str | None = None) -> dict[str, Any]:
    """`base` (an exclusions document, e.g. the sealed pool's own generation exclusions) plus the sealed pool's
    keyed hashes (`prior_pool`: tasks, attempts, counts, the pool's generation totals and its manifest digests)."""
    _check_exclusions_doc(base, key=key, name=base_name or "base exclusions")
    if base.get("prior_pool"):
        raise PoolCustodyError(f"{base_name or 'base exclusions'}: already extended with a sealed pool")
    doc = {k: v for k, v in base.items() if k != "exclusions_sha256"}
    doc["created"] = created or _today()
    doc["extends"] = {"name": base_name, "exclusions_sha256": base["exclusions_sha256"]}
    # How many targets of the other generation directories no other category already excludes (count only).
    covered = set(prior.tasks) | set(prior.attempted) | set(base["heldout"]["hashes"]) | \
        {keyed(key, "method", m) for m in base["dev"]["methods"]}
    counts = {**prior.counts(), "attempt_dir_methods_not_otherwise_excluded": len(prior.extra_attempted - covered)}
    doc["prior_pool"] = {
        "manifest": dict(prior.manifest),
        "source": prior.source,
        "counts": counts,
        "generation": dict(prior.generation),
        "rule": "tasks: every method a sealed pool task touches; attempted: every other target its generation, or another "
                "generation directory given (abandoned attempts, model probes), attempted",
        "tasks": {"hashes": sorted(prior.tasks)},
        "attempted": {"hashes": sorted(prior.attempted | prior.extra_attempted)},
    }
    doc["exclusions_sha256"] = sha256_json(doc)
    return doc


def prior_generation_rates(doc: Mapping[str, Any]) -> dict[str, float] | None:
    """Keep rate (screen-eligible singles per attempted target) and cost per attempted target of the sealed pool's
    generation, from an extended exclusions document; None without one."""
    gen = (doc.get("prior_pool") or {}).get("generation") or {}
    targets = int(gen.get("targets") or 0)
    if targets <= 0:
        return None
    return {"keep_rate": int(gen.get("screen_eligible_singles") or 0) / targets,
            "cost_per_target_usd": float(gen.get("spent_usd") or 0.0) / targets, "targets": targets,
            "screen_eligible_singles": int(gen.get("screen_eligible_singles") or 0)}


# ── Generation ──────────────────────────────────────────────────────────────────────────────


def _registry_latest(root: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    reg = Path(root) / "registry.jsonl"
    if reg.is_file():
        for row in _jsonl(reg):
            out[str(row.get("task_id"))] = row
    return out


def pool_singles(private: Path) -> list[dict[str, Any]]:
    """Validated, screen-eligible single faults of the pool from registry metadata only: `{task_id, main_files,
    group_key}`, where the group key is the target method (`file#method`; tasks on one method form one group, the
    frozen manifest's "same method" rule) or, without a recorded target, the main files."""
    singles = Path(private) / SINGLES_DIR
    screen = {str(r.get("task_id")): bool(r.get("eligible")) for r in _jsonl(singles / "screen.jsonl")} \
        if (singles / "screen.jsonl").is_file() else {}
    out = []
    for tid, row in sorted(_registry_latest(singles).items()):
        if screen.get(tid) and (singles / tid / "task_meta.json").is_file():
            files = sorted(str(f) for f in row.get("main_files") or ())
            target = (row.get("validation_summary") or {}).get("target") or {}
            if target.get("file") and target.get("method"):
                key = method_id(str(target["file"]), str(target["method"]))
            else:
                key = "\n".join(files)
            if not key:
                raise ValueError("a single fault without a target method or main file cannot be grouped")
            out.append({"task_id": tid, "main_files": files, "group_key": key})
    return out


_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._-]+-fault-[0-9a-f]{6,64}$")
_CODE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_SAFE_PROGRESS = (re.compile(r"^skipping \d+ targets already in fault_candidates\.jsonl$"),)
_CAP_MESSAGE = re.compile(r"^fault injection spend cap(?: \$[0-9.]+)? reached \(spent \$[0-9.]+\)$")
_GENERATED = re.compile(r"^generated \(\$[0-9.]+, [0-9.]+s\)$")
_ERROR_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def target_token(key: bytes, target_id: str) -> str:
    """A target's name in progress lines: a keyed hash (the private supply logs map it back)."""
    return "target:" + keyed(key, "target", target_id)[:10]


def mask_stopped(message: str) -> str:
    """A stop reason as printed: the spend-cap message (amounts only) or `<masked>`."""
    return message if not message or _CAP_MESSAGE.match(message) else "<masked>"


def mask_progress(line: str, masks: Mapping[str, str]) -> str:
    """A `run_fault_injection` progress line as the pool's generation log keeps it (C7): the subject is a task id or a
    target token (`masks`: target id -> token; an unknown target is `target:masked`), followed by outcome codes,
    cost and time; error types without messages; stop reasons only as the spend-cap message. Anything else is masked."""
    line = line.rstrip()
    if any(p.match(line) for p in _SAFE_PROGRESS):
        return line
    if line.startswith("stopped: "):
        return "stopped: " + mask_stopped(line[len("stopped: "):])
    head, sep, rest = line.partition(": ")
    if not sep:
        return "<progress line masked>"
    if head in masks:
        who = masks[head]
    elif _TASK_ID_RE.match(head):
        who = head
    elif "#" in head or "/" in head:
        who = "target:masked"
    else:
        return "<progress line masked>"
    rest = rest.strip()
    if rest.startswith("generated"):
        return f"{who}: {rest}" if _GENERATED.match(rest) else f"{who}: generated"
    if rest.startswith("error: "):
        etype = rest[len("error: "):].split(":", 1)[0].strip()
        return f"{who}: error {etype}" if _ERROR_TYPE.match(etype) else f"{who}: error"
    codes = list(takewhile(_CODE_RE.match, rest.split()[:3]))
    return f"{who}: {' '.join(codes)}" if codes else f"{who}: <masked>"


def target_supply(head: Path, *, module: str, seed: str, exclusion: TargetExclusion, min_lines: int, max_lines: int,
                  per_file: int | None = None, coverage: Any = None, min_coverage: float = 0.0,
                  one_per_method: bool = False) -> tuple[list[Any], dict[str, Any]]:
    """The eligible targets at HEAD in seeded rank order, and their counts (no names).

    As `fault_inject.select_target_methods`: line and coverage filters, the exclusion, then at most `per_file` per file
    (None: no cap). With `one_per_method`, a method id (overloads share one) yields one target, the first in rank
    order, and the counts are method ids. `excluded_by` counts per exclusion category (the first that lists it)."""
    from .fault_inject import select_target_methods

    ranked = select_target_methods(head, module=module, seed=seed, limit=10**9, min_lines=min_lines, max_lines=max_lines,
                                   per_file=10**9, coverage=coverage, min_coverage=min_coverage)
    excluded_by: Counter[str] = Counter()
    seen: set[str] = set()
    kept: list[Any] = []
    for t in ranked:
        mid = method_id(t.file, t.method)
        if one_per_method:
            if mid in seen:
                continue
            seen.add(mid)
        cat = exclusion.category_of(mid)
        if cat is not None:
            excluded_by[cat] += 1
            continue
        kept.append(t)
    per: Counter[str] = Counter()
    eligible: list[Any] = []
    for t in kept:
        if per_file is not None and per[t.file] >= per_file:
            continue
        per[t.file] += 1
        eligible.append(t)
    stats = {"candidate_targets": len(ranked), "candidate_methods": len({method_id(t.file, t.method) for t in ranked}),
             "excluded_by": {c: excluded_by[c] for c in exclusion.categories()}, "eligible_targets": len(eligible)}
    return eligible, stats


def _probe_marker(private: Path) -> dict[str, Any] | None:
    path = Path(private) / PROBE_POOL_FILE
    if not path.is_file():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    return doc if doc.get("panel") == PROBE_ONLY else None


def _check_pool_kind(private: Path, *, probe: bool) -> None:
    """A probe-only panel and a main pool never share a directory."""
    marker = _probe_marker(private)
    if probe and marker is None and ((private / SINGLES_DIR).is_dir() or (private / PANELS_FILE).is_file()):
        raise PoolCustodyError("this directory holds a main pool: a probe-only panel needs its own new directory")
    if not probe and marker is not None:
        raise PoolCustodyError("this directory is a probe-only pool: main-pool generation needs its own directory")


def _screen_eligible(singles: Path) -> int:
    from .task_screen import screen_registry

    return sum(1 for r in screen_registry(singles) if r.eligible) if (singles / "registry.jsonl").is_file() else 0


def _ceil_div(n: int, rate: float) -> int:
    """Targets expected to yield `n` kept tasks at `rate` (ceil, robust to float error)."""
    return max(0, math.ceil(n / rate - 1e-9))


def probe_estimate(*, count: int, have: int, eligible: int, keep_rate: float, cost_per_target: float) -> dict[str, Any]:
    """Targets and cost expected for `count` probe singles (`have` already in the pool) at `keep_rate`."""
    needed = _ceil_div(max(0, count - have), keep_rate)
    return {"requested_singles": count, "pool_screen_eligible": have, "keep_rate": round(keep_rate, 4),
            "estimated_targets_needed": needed, "feasible": eligible >= needed,
            "expected_singles_from_all_eligible": have + int(eligible * keep_rate),
            "cost_per_target_usd": round(cost_per_target, 4), "estimated_cost_usd": round(needed * cost_per_target, 2)}


def dry_run_supply(private_dir: Path, *, exclusion: TargetExclusion, repo: Path, module: str, seed: str = DEFAULT_FAULT_SEED,
                   per_file: int | None = None, min_lines: int = 5, max_lines: int = 60, min_coverage: float = 0.0,
                   toolchain: Any = None, task_roots: Sequence[Path] = (), one_per_method: bool = False) -> dict[str, Any]:
    """Counts only, nothing written and no model call: candidate and eligible targets at HEAD after the exclusions,
    per exclusion category, and what an existing pool in `private_dir` already holds (`already_attempted` eligible
    targets, `pool_screen_eligible` singles). The directory's location is checked (C2), never created."""
    from .fault_inject import _done_targets, head_line_coverage
    from .supply_common import export_tree, resolve_sha
    from .tasks import discover_java_toolchain

    private = check_private_dir(private_dir, task_roots=task_roots)
    head_sha = resolve_sha(Path(repo))
    with tempfile.TemporaryDirectory(prefix="evoh-pool-dry-") as tmp:
        head = Path(tmp) / "head"
        export_tree(Path(repo), head_sha, head)
        cov = None
        if min_coverage > 0:
            cov = head_line_coverage(head, toolchain or discover_java_toolchain(), module, Path(tmp) / "cov", head_sha=head_sha)
        eligible, stats = target_supply(head, module=module, seed=seed, exclusion=exclusion, min_lines=min_lines,
                                        max_lines=max_lines, per_file=per_file, coverage=cov, min_coverage=min_coverage,
                                        one_per_method=one_per_method)
    done = _done_targets(private / SUPPLY_DIR / "fault_candidates.jsonl")
    have = len([r for r in _jsonl(private / SINGLES_DIR / "screen.jsonl") if r.get("eligible")]) \
        if (private / SINGLES_DIR / "screen.jsonl").is_file() else 0
    return {"head_sha": head_sha, "module": module,
            "filters": {"min_lines": min_lines, "max_lines": max_lines, "per_file": per_file, "min_coverage": min_coverage,
                        "one_target_per_method": one_per_method},
            **stats, "already_attempted": sum(1 for t in eligible if t.target_id in done), "pool_screen_eligible": have}


def generate_pool(
    private_dir: Path,
    *,
    generator: Any,
    exclusion: TargetExclusion,
    repo: Path,
    repository: str,
    module: str,
    library_name: str,
    targets: int | None = None,
    task_roots: Sequence[Path] = (),
    seed: str = DEFAULT_FAULT_SEED,
    per_file: int | None = None,
    min_lines: int = 5,
    max_lines: int = 60,
    min_coverage: float = 0.0,
    evaluate: bool = True,
    executor_model: str | None = None,
    toolchain: Any = None,
    gen_parallel: int = 1,
    max_parallel: int | None = None,
    panel: str | None = None,
    count: int | None = None,
    keep_rate: float | None = None,
) -> dict[str, Any]:
    """Fault injection into the private pool directory, every excluded method filtered out before any model call.

    Targets: `fault_inject.select_target_methods` at the repository's HEAD (seeded, `min_lines..max_lines`, at most
    `per_file` per file, None: no cap) with `exclusion` as its filter; `targets` larger than the eligible set selects
    all of it (reported: `eligible_targets`, `capped_at_eligible`). `run_fault_injection` re-applies the filter and
    skips targets already evaluated in this pool (`already_attempted`); a reply already paid for in this pool is
    replayed, never bought again (`replayed`). A spend cap (`SpendCapReached` from the generator) stops new model calls;
    the replies obtained so far are still evaluated and registered, so the pool stays usable and a later run continues
    with the targets the cap skipped. Returns counts, new task ids and cost only (C3); progress (masked,
    `mask_progress`) and the full supply summary stay in the private directory. With `evaluate`, the bundles are
    screened (`task_screen.screen_registry`).

    `panel=PROBE_ONLY` (instead of `targets`): a probe-only pool of singles in its own directory (`pool.json`), one
    target per method id, generated in batches of ceil(missing / `keep_rate`) eligible targets not yet evaluated until
    `count` singles are screen-eligible, the targets run out (`exhausted`) or the spend cap stops it."""
    from .fault_inject import _done_targets, head_line_coverage, run_fault_injection
    from .supply_common import MAX_MAVEN_PARALLEL, export_tree, resolve_sha
    from .tasks import discover_java_toolchain

    if panel not in (None, PROBE_ONLY):
        raise ValueError(f"unknown pool panel {panel!r} (generation knows the main pool and {PROBE_ONLY!r})")
    probe = panel == PROBE_ONLY
    if probe and (targets is not None or not count or count < 1 or keep_rate is None or not 0 < keep_rate <= 1):
        raise ValueError("a probe-only panel takes count >= 1 and 0 < keep_rate <= 1, not targets")
    if not probe and targets is None:
        raise ValueError("main-pool generation takes targets")
    private = check_private_dir(private_dir, task_roots=task_roots)
    _check_pool_kind(private, probe=probe)
    _private_mkdir(private)
    singles, supply, logs = (_private_mkdir(private / d) for d in (SINGLES_DIR, SUPPLY_DIR, LOGS_DIR))
    work = _private_mkdir(private / "tmp")
    before = set(_registry_latest(singles))
    log_path = logs / "generate.log"
    masks: dict[str, str] = {}

    def progress(msg: str) -> None:
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {mask_progress(msg, masks)}\n")

    head_sha = resolve_sha(Path(repo))
    with tempfile.TemporaryDirectory(prefix="evoh-pool-head-", dir=work) as tmp:
        head = Path(tmp) / "head"
        export_tree(Path(repo), head_sha, head)
        cov = None
        if min_coverage > 0:
            cov = head_line_coverage(head, toolchain or discover_java_toolchain(), module, Path(tmp) / "cov",
                                     cache_path=supply / "head_coverage.json", head_sha=head_sha)
        # The seeded ranking with the per-file cap is prefix-stable: the first `targets` of the full list are the
        # selection with `limit=targets`.
        eligible, supply_stats = target_supply(head, module=module, seed=seed, exclusion=exclusion, min_lines=min_lines,
                                               max_lines=max_lines, per_file=per_file, coverage=cov,
                                               min_coverage=min_coverage, one_per_method=probe)
    replaying = ReplayFirstGenerator(generator, supply / "fault_replies.jsonl")
    runs: list[dict[str, Any]] = []

    def run(chosen: Sequence[Any]) -> dict[str, Any]:
        masks.update({t.target_id: target_token(exclusion.key, t.target_id) for t in chosen})
        spent_before = replaying.spent_usd
        res = run_fault_injection(
            replaying, Path(repo), repository=repository, module=module, library_name=library_name, out_root=singles,
            supply_dir=supply, targets=chosen, exclude=exclusion, evaluate=evaluate, executor_model=executor_model,
            toolchain=toolchain, work_root=work, progress=progress, gen_parallel=gen_parallel,
            max_parallel=max_parallel or MAX_MAVEN_PARALLEL,
        )
        # This run's spend (a probe generator serves several batches) and a stop reason that names nothing.
        res = {**res, "spent_usd": round(replaying.spent_usd - spent_before, 4), "stopped": mask_stopped(str(res.get("stopped") or ""))}
        runs.append(res)
        return res

    def log_run(res: Mapping[str, Any], sizes: Mapping[str, Any]) -> None:
        n_logs = len(list(logs.glob("generate-*.json")))
        _write_json(logs / f"generate-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{n_logs:03d}.json", {**res, **sizes})

    if not probe:
        chosen = eligible[:max(0, int(targets or 0))]
        res = run(chosen)
        sizes: dict[str, Any] = {"targets_requested": targets, "eligible_targets": len(eligible), "selected": len(chosen),
                                 "capped_at_eligible": int(targets or 0) > len(eligible),
                                 "excluded_methods": sum(supply_stats["excluded_by"].values()),
                                 "already_attempted": len(chosen) - int(res.get("targets") or 0), "replayed": replaying.replayed}
        log_run(res, sizes)
        screened = _screen_eligible(singles) if evaluate else None
    else:
        marker = _probe_marker(private) or {"schema": PROBE_POOL_SCHEMA, "panel": PROBE_ONLY, "kind": SINGLE,
                                            "learning_eligible": False, "created": _today(), "runs": []}
        marker["count"] = count
        marker["runs"].append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "count": count,
                               "keep_rate": keep_rate, "target_seed": seed, "head_sha": head_sha, "module": module,
                               "filters": {"min_lines": min_lines, "max_lines": max_lines, "per_file": per_file,
                                           "min_coverage": min_coverage, "one_target_per_method": True},
                               "exclusions_sha256": exclusion.digest, "exclusion_categories": list(exclusion.categories()),
                               "dropped_categories": list(exclusion.dropped)})
        _write_json(private / PROBE_POOL_FILE, marker)
        done = _done_targets(supply / "fault_candidates.jsonl")
        already = sum(1 for t in eligible if t.target_id in done)
        picked: set[str] = set()
        screened = _screen_eligible(singles)
        exhausted = False
        while evaluate and screened < count:
            todo = [t for t in eligible if t.target_id not in done and t.target_id not in picked]
            if not todo:
                exhausted = True
                break
            batch = todo[:_ceil_div(count - screened, keep_rate)]
            picked.update(t.target_id for t in batch)
            res = run(batch)
            screened = _screen_eligible(singles)
            log_run(res, {"panel": PROBE_ONLY, "count": count, "keep_rate": keep_rate, "batch": len(runs),
                          "selected": len(batch), "eligible_targets": len(eligible), "pool_screen_eligible": screened})
            if res.get("stopped"):
                break
        sizes = {"panel": PROBE_ONLY, "count": count, "keep_rate": keep_rate, **supply_stats, "batches": len(runs),
                 "selected": len(picked), "already_attempted": already, "replayed": replaying.replayed,
                 "exhausted": exhausted, "reached": screened >= count}
    after = _registry_latest(singles)
    total = {k: sum(int(r.get(k) or 0) for r in runs) for k in ("targets", "generated", "no_reply", "validated", "rejected")}
    reasons: Counter[str] = Counter()
    for r in runs:
        reasons.update(r.get("rejected_by_reason") or {})
    last = runs[-1] if runs else {}
    return {**sizes, **total, "rejected_by_reason": dict(sorted(reasons.items())),
            "spent_usd": round(sum(float(r.get("spent_usd") or 0.0) for r in runs), 4),
            "stopped": next((str(r["stopped"]) for r in runs if r.get("stopped")), ""), "evaluated": evaluate,
            "generator_model": last.get("generator_model", getattr(getattr(generator, "model", None), "canonical", None)),
            "head_sha": head_sha, "new_task_ids": sorted(set(after) - before), "pool_validated": len(after),
            "pool_screen_eligible": screened}


class ReplayFirstGenerator:
    """A fault generator that answers a target from a reply this pool already paid for (`supply/fault_replies.jsonl`,
    the first non-empty reply per target) before asking `inner`: a run stopped between a paid reply and its evaluation
    never buys the reply again. Spend and the model are `inner`'s."""

    def __init__(self, inner: Any, replies_log: Path) -> None:
        self.inner = inner
        self.model = inner.model
        self.replayed = 0
        self._lock = threading.Lock()
        self._stored: dict[str, dict[str, Any]] = {}
        if Path(replies_log).is_file():
            for row in _jsonl(Path(replies_log)):
                if row.get("target") and str(row.get("text") or "").strip():
                    self._stored.setdefault(str(row["target"]), row)

    @property
    def spent_usd(self) -> float:
        return float(getattr(self.inner, "spent_usd", 0.0))

    def generate(self, target: Any, system: Sequence[str], user: str) -> Any:
        from .fault_inject import FaultReply

        row = self._stored.get(target.target_id)
        if row is None:
            return self.inner.generate(target, system, user)
        with self._lock:
            self.replayed += 1
        return FaultReply(text=str(row["text"]), model=str(row.get("model") or self.model.canonical), cost_usd=0.0,
                          replayed=True)


@contextlib.contextmanager
def live_fault_generator(cfg: Any, *, model: str, cap_usd: float, slots: int = 4,
                         assumed_cost_per_call_usd: float = 0.25) -> Iterator[Any]:
    """`GatewayFaultGenerator` through a private OpenCode gateway, under a dollar cap (as `fault_inject.main --live`).

    The gateway state (seeded provider credential) lives under the configured scratch root, never in the repository."""
    from .config import ModelRef
    from .fault_inject import GatewayFaultGenerator
    from .gateway import OpenCodeGatewayService
    from .paths import tmp_root

    if cap_usd <= 0:
        raise ValueError("a live generation needs a positive spend cap")
    scratch = tmp_root(cfg)
    scratch.mkdir(parents=True, exist_ok=True)
    role_root = Path(tempfile.mkdtemp(prefix="evoh-pool-gateway-", dir=scratch))
    try:
        with OpenCodeGatewayService(
            workspace_dir=role_root / "ws",
            state_root=role_root / "state",
            model=ModelRef.parse(model),
            plugin_mode="record",
            seed_copilot=True,
            extra_permissions=(
                {"action": "shell", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "*", "effect": "deny"},
            ),
        ) as client:
            yield GatewayFaultGenerator(client, model=model, max_spend_usd=cap_usd, slots=slots,
                                        assumed_cost_per_call_usd=assumed_cost_per_call_usd)
    finally:
        shutil.rmtree(role_root, ignore_errors=True)


# ── Panels ──────────────────────────────────────────────────────────────────────────────────


def _existing_private(private_dir: Path, task_roots: Sequence[Path] = ()) -> Path:
    private = check_private_dir(private_dir, task_roots=task_roots)
    if _probe_marker(private) is not None:
        raise PoolCustodyError("this directory is a probe-only pool (singles only, no panels or composites): seal it "
                               "with `evoh pool seal --panel probe_only`")
    if not (private / SINGLES_DIR).is_dir():
        raise FileNotFoundError("no pool in this directory (run `evoh pool generate` first)")
    return private


def pilot_target(n_singles: int, pilot_share: float = DEFAULT_PILOT_SHARE) -> int:
    """Pilot panel size for `n_singles` singles: `pilot_share * n_singles` rounded half up (whole groups may overshoot)."""
    return _half_up(pilot_share * n_singles)


def panel_assignment(singles: Sequence[Mapping[str, Any]], *, key: bytes, seed: str = DEFAULT_PANEL_SEED,
                     pilot_share: float = DEFAULT_PILOT_SHARE) -> dict[str, Any]:
    """Panels of the pool's single faults (C4): a pure function of the primitive groups, the pool key and the seed.

    Primitives sharing a group key (the target method, `pool_singles`) form one group; its id is a keyed hash of
    that key under the pool key, so ids name no method or file. Groups are ranked by HMAC-SHA256(seed, group id) and
    enter the pilot panel in rank order until it holds `pilot_target(singles, pilot_share)` tasks; the other groups are
    confirmatory. Nothing else is read, in particular no outcome."""
    if not 0.0 <= pilot_share <= 1.0:
        raise ValueError("pilot_share must be in [0, 1]")
    groups: dict[str, list[str]] = {}
    for s in singles:
        gkey = str(s.get("group_key") or "")
        if not gkey:
            raise ValueError("a single fault without a group key cannot be grouped")
        groups.setdefault("pgrp-" + keyed(key, "group", gkey)[:12], []).append(str(s["task_id"]))
    target = pilot_target(sum(len(v) for v in groups.values()), pilot_share)
    panel_of: dict[str, str] = {}
    n_pilot = 0
    for gid in sorted(groups, key=lambda g: (_rank(seed, g), g)):
        pilot = n_pilot < target
        panel_of[gid] = PILOT if pilot else CONFIRMATORY
        n_pilot += len(groups[gid]) if pilot else 0
    doc = {
        "schema": PANELS_SCHEMA,
        "seed": seed,
        "pilot_share": pilot_share,
        "rule": "target-method groups ranked by HMAC-SHA256(seed, group_id); pilot until pilot_share * singles "
                "(rounded half up) tasks",
        "key_sha256": key_digest(key),
        "groups": {gid: {"panel": panel_of[gid], "task_ids": sorted(ids)} for gid, ids in sorted(groups.items())},
        "tasks": {tid: {"group_id": gid, "panel": panel_of[gid]} for gid, ids in groups.items() for tid in ids},
    }
    doc["tasks"] = dict(sorted(doc["tasks"].items()))
    doc["counts"] = {p: {"groups": sum(1 for g in doc["groups"].values() if g["panel"] == p),
                         "tasks": sum(1 for t in doc["tasks"].values() if t["panel"] == p)} for p in PANELS}
    return doc


def routing_manifest(panels: Mapping[str, Any]) -> dict[str, Any]:
    """A frozen-manifest-shaped routing file for the composer: every pool group, split PROSPECTIVE."""
    rows = [{"group_id": gid, "source": "fault", "band": "unknown", "task_ids": list(g["task_ids"]),
             "split": SplitKind.PROSPECTIVE.value, "reason": f"prospective pool, {g['panel']} panel", "representative_time": ""}
            for gid, g in sorted(panels["groups"].items())]
    body: dict[str, Any] = {"protocol_id": ROUTING_PROTOCOL, "rules": {"forced_dev": {}}, "assignments": rows, "excluded": []}
    body["manifest_sha256"] = sha256_json(body)
    return body


def assign_panels(private_dir: Path, *, key: bytes, seed: str = DEFAULT_PANEL_SEED, pilot_share: float = DEFAULT_PILOT_SHARE,
                  force: bool = False, task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Write `panels.json` and `routing-manifest.json` into the pool; returns counts. Re-running on the same singles
    reproduces the same files; other singles need `force`, refused once composites exist."""
    private = _existing_private(private_dir, task_roots)
    singles = pool_singles(private)
    if not singles:
        raise ValueError("no validated, screen-eligible single faults in the pool")
    doc = panel_assignment(singles, key=key, seed=seed, pilot_share=pilot_share)
    path = private / PANELS_FILE
    if path.is_file():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old != doc:
            if not force:
                raise PoolCustodyError("panels already assigned with other singles, seed or key; --force reassigns")
            if (private / COMPOSITES_DIR / COMPOSITES_INDEX).is_file():
                raise PoolCustodyError("composites were built on the current panels: remove the composites first")
    _write_json(path, doc)
    _write_json(private / ROUTING_FILE, routing_manifest(doc))
    return {"seed": seed, "pilot_share": pilot_share, "counts": doc["counts"], "panels_sha256": sha256_json(doc)[:12]}


# ── Composition (keyed greedy selection of validated, disjoint composites) ─────────────────


@dataclass(frozen=True)
class Candidate:
    kind: str  # composite2 | composite3
    panel: str
    ids: tuple[str, ...]  # sorted constituent task ids
    rank: str

    @property
    def key(self) -> str:
        return f"{self.kind}:{'+'.join(self.ids)}"


@dataclass(frozen=True)
class Outcome:
    valid: bool
    task_id: str = ""
    stage: str = "validate"  # "compose" when the composer refused the candidate
    checks: Mapping[str, bool] = field(default_factory=dict)


def candidate_composites(prims: Sequence[FaultPrimitive], *, kind: str, panel: str, seed: str,
                         check_brief: bool = True) -> list[Candidate]:
    """Every composable 2- or 3-subset of `prims`, in keyed rank order (HMAC-SHA256(seed, panel NUL kind NUL ids)).

    Composable: the composer's structural rules hold for every pair (`constituent_problems`) and, with `check_brief`,
    the composed brief passes the validator's brief check (`composition_brief_problems`), so no candidate is built or
    run with Maven only to fail on its brief."""
    from .compositional_tasks import composition_brief_problems

    n = {COMPOSITE2: 2, COMPOSITE3: 3}[kind]
    by_id = {p.task_id: p for p in prims}
    ok_pairs = {frozenset((a.task_id, b.task_id)) for a, b in combinations(prims, 2)
                if not constituent_problems([a, b]) and not (check_brief and composition_brief_problems([a, b]))}
    out = []
    for combo in combinations(sorted(by_id), n):
        if not all(frozenset(pair) in ok_pairs for pair in combinations(combo, 2)):
            continue
        if n > 2 and check_brief and composition_brief_problems([by_id[t] for t in combo]):
            continue
        out.append(Candidate(kind, panel, combo, _rank(seed, f"{panel}\0{kind}\0{'+'.join(combo)}")))
    return sorted(out, key=lambda c: (c.rank, c.key))


def composite_plan(n: int, *, pairs_per_triple: int = PAIRS_PER_TRIPLE) -> tuple[int, int]:
    """`(pairs, triples)` planned for `n` composable primitives of one panel, every primitive in at most one composite.

    The declared mix is one triple per `pairs_per_triple` pairs: a block of `pairs_per_triple` pairs and one triple uses
    `2 * pairs_per_triple + 3` primitives, so `triples = round_half_up(n / (2 * pairs_per_triple + 3))`, at least one
    once three primitives are composable; the remaining primitives are paired (`pairs = (n - 3 * triples) // 2`), which
    leaves at most one primitive out. Upper bound: the built counts also depend on validation."""
    if n < 2:
        return 0, 0
    if n < 3:
        return 1, 0
    triples = max(1, _half_up(n / (2 * pairs_per_triple + 3)))
    return (n - 3 * triples) // 2, triples


def plan_pool(n_singles: int, *, pilot_share: float = DEFAULT_PILOT_SHARE, pairs_per_triple: int = PAIRS_PER_TRIPLE) -> dict[str, Any]:
    """Dry estimate for `n_singles` validated singles: planned singles, pairs and triples per panel and in total.

    Assumes one single per group (the pilot panel then holds `pilot_target` singles) and that every single is
    composable and every planned composite validates; the built counts can only be lower."""
    pilot = pilot_target(n_singles, pilot_share)
    out: dict[str, Any] = {}
    for panel, n in ((PILOT, pilot), (CONFIRMATORY, n_singles - pilot)):
        pairs, triples = composite_plan(n, pairs_per_triple=pairs_per_triple)
        out[panel] = {"singles": n, "pairs": pairs, "triples": triples, "uncomposed": n - 2 * pairs - 3 * triples,
                      "tasks": n + pairs + triples}
    out["total"] = {k: out[PILOT][k] + out[CONFIRMATORY][k] for k in ("singles", "pairs", "triples", "uncomposed", "tasks")}
    out["rule"] = {"pilot_share": pilot_share, "pairs_per_triple": pairs_per_triple,
                   "assumes": "one single per group; every single composable; every planned composite valid (upper bound)"}
    return out


def max_matching(vertices: Sequence[str], edges: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """A maximum-cardinality matching of an undirected graph (Edmonds' blossom algorithm, O(V^3)), deterministic.

    It starts from the greedy matching over `edges` in their order, then searches an augmenting path from each free
    vertex in `vertices` order (neighbours in edge order), contracting odd cycles (blossoms). One pass suffices: a
    vertex without an augmenting path keeps none after later augmentations. Pairs are returned in `vertices` order."""
    idx = {v: i for i, v in enumerate(vertices)}
    n = len(vertices)
    adj: list[list[int]] = [[] for _ in range(n)]
    for a, b in edges:
        i, j = idx[a], idx[b]
        if i != j and j not in adj[i]:
            adj[i].append(j)
            adj[j].append(i)
    match = [-1] * n
    for a, b in edges:
        i, j = idx[a], idx[b]
        if i != j and match[i] == -1 and match[j] == -1:
            match[i], match[j] = j, i

    def augmenting_path(root: int) -> tuple[int, list[int]]:
        used = [False] * n
        parent = [-1] * n
        base = list(range(n))
        used[root] = True
        queue = [root]

        def lca(a: int, b: int) -> int:
            seen = [False] * n
            while True:
                a = base[a]
                seen[a] = True
                if match[a] == -1:
                    break
                a = parent[match[a]]
            while True:
                b = base[b]
                if seen[b]:
                    return b
                b = parent[match[b]]

        def mark_path(v: int, b: int, child: int, blossom: list[bool]) -> None:
            while base[v] != b:
                blossom[base[v]] = blossom[base[match[v]]] = True
                parent[v] = child
                child = match[v]
                v = parent[match[v]]

        head = 0
        while head < len(queue):
            v = queue[head]
            head += 1
            for to in adj[v]:
                if base[v] == base[to] or match[v] == to:
                    continue
                if to == root or (match[to] != -1 and parent[match[to]] != -1):
                    cur = lca(v, to)
                    blossom = [False] * n
                    mark_path(v, cur, to, blossom)
                    mark_path(to, cur, v, blossom)
                    for i in range(n):
                        if blossom[base[i]]:
                            base[i] = cur
                            if not used[i]:
                                used[i] = True
                                queue.append(i)
                elif parent[to] == -1:
                    parent[to] = v
                    if match[to] == -1:
                        return to, parent
                    used[match[to]] = True
                    queue.append(match[to])
        return -1, parent

    for root in range(n):
        if match[root] != -1 or not adj[root]:
            continue
        end, parent = augmenting_path(root)
        while end != -1:  # flip the path's edges
            prev = parent[end]
            nxt = match[prev]
            match[end], match[prev] = prev, end
            end = nxt
    return [(vertices[i], vertices[j]) for i, j in enumerate(match) if j > i]


def max_valid_matching(vertices: Sequence[str], cands: Sequence[Candidate], evaluate: Callable[[Candidate], Outcome], *,
                       parallel: int = 1,
                       known: Mapping[str, Outcome] | None = None) -> tuple[list[tuple[Candidate, Outcome]], dict[str, Outcome]]:
    """A maximum set of disjoint valid pair candidates, validating only pairs a maximum matching proposes.

    Loop: take a maximum matching (`max_matching`, vertices and candidates in keyed order) over the candidates not yet
    found invalid; validate its unvalidated pairs (all of them, in parallel); stop when every pair of the matching is
    valid, else drop the invalid ones and repeat. The result is a maximum matching of the valid pairs: it is valid,
    and maximum over a graph that contains every valid pair. `known` outcomes answer validations without running them
    but never skip a step, so the selection is a function of the keyed order and each candidate's validity only: not of
    `parallel`, and not of how much an interrupted earlier run had validated."""
    outcomes: dict[str, Outcome] = dict(known or {})
    by_ids = {c.ids: c for c in cands}
    invalid: set[str] = set()
    while True:
        live = [c for c in cands if c.key not in invalid]
        pairs = max_matching(vertices, [c.ids for c in live])
        chosen = sorted((by_ids[tuple(sorted(p))] for p in pairs), key=lambda c: (c.rank, c.key))
        todo = [c for c in chosen if c.key not in outcomes]
        if parallel > 1 and len(todo) > 1:
            with ThreadPoolExecutor(max_workers=parallel) as pool:
                for c, o in zip(todo, pool.map(evaluate, todo)):
                    outcomes[c.key] = o
        else:
            for c in todo:
                outcomes[c.key] = evaluate(c)
        bad = {c.key for c in chosen if not outcomes[c.key].valid}
        if not bad:
            return [(c, outcomes[c.key]) for c in chosen], outcomes
        invalid |= bad


def select_disjoint(cands: Sequence[Candidate], want: int, evaluate: Callable[[Candidate], Outcome], *,
                    used: Collection[str] = (), parallel: int = 1,
                    known: Mapping[str, Outcome] | None = None) -> tuple[list[tuple[Candidate, Outcome]], dict[str, Outcome]]:
    """Greedy disjoint selection in rank order: accept a candidate iff it is valid and shares no constituent with an
    accepted one (or `used`), until `want` are accepted.

    Candidates are evaluated in batches of `parallel` (the next ones that do not clash with `used`), then accepted in
    rank order, so the result equals the sequential greedy for any `parallel`; a batch may evaluate candidates the
    sequential greedy never reaches. `known` outcomes are reused instead of evaluated."""
    taken = set(used)
    outcomes: dict[str, Outcome] = dict(known or {})
    accepted: list[tuple[Candidate, Outcome]] = []
    i = 0
    while len(accepted) < want and i < len(cands):
        batch: list[Candidate] = []
        while i < len(cands) and len(batch) < max(1, parallel):
            c = cands[i]
            i += 1
            if taken.isdisjoint(c.ids):
                batch.append(c)
        todo = [c for c in batch if c.key not in outcomes]
        if parallel > 1 and len(todo) > 1:
            with ThreadPoolExecutor(max_workers=parallel) as pool:
                for c, o in zip(todo, pool.map(evaluate, todo)):
                    outcomes[c.key] = o
        else:
            for c in todo:
                outcomes[c.key] = evaluate(c)
        for c in batch:
            if len(accepted) >= want:
                break
            if taken.isdisjoint(c.ids) and outcomes[c.key].valid:
                accepted.append((c, outcomes[c.key]))
                taken.update(c.ids)
    return accepted, outcomes


def _checks(rep: CompositionValidationReport) -> dict[str, bool]:
    return {"combined_faulty_fails": rep.combined_faulty_fails, "partial_repairs_fail": all(rep.partial_repairs.values())
            if rep.partial_repairs else rep.partial_a_fails and rep.partial_b_fails,
            "complete_repair_passes": rep.complete_repair_passes, "preservation_ok": rep.preservation_ok,
            "brief_comprehensible": rep.brief_comprehensible}


def _staging_dir(root: Path, c: Candidate) -> Path:
    return root / STAGING_DIR / hashlib.sha256(c.key.encode()).hexdigest()[:16]


class _CompositeEvaluator:
    """Compose + validate one candidate into a staging directory, with a persistent outcome log (resumable)."""

    def __init__(self, root: Path, locate: Callable[[str], Path], *, manifest_path: Any, heldout_material: bool,
                 validate: Callable[[Path], CompositionValidationReport], private_log: Path | None = None) -> None:
        self.root, self.locate = Path(root), locate
        self.manifest_path, self.heldout_material, self.validate = manifest_path, heldout_material, validate
        self.private_log = private_log
        self.attempts = self.root / ATTEMPTS_FILE
        self._lock = threading.Lock()

    def known(self) -> dict[str, Outcome]:
        """Logged validation outcomes (the latest per candidate), reused as answers. Composer refusals are cheap and
        recomputed. A reused valid outcome whose bundle is gone is rebuilt only if the candidate is accepted
        (`publish`)."""
        out: dict[str, Outcome] = {}
        if self.attempts.is_file():
            for row in _jsonl(self.attempts):
                o = Outcome(bool(row["valid"]), str(row.get("task_id") or ""), str(row.get("stage") or ""), dict(row.get("checks") or {}))
                if o.stage == "validate":
                    out[str(row["key"])] = o
        return out

    def __call__(self, c: Candidate) -> Outcome:
        stage = _staging_dir(self.root, c)
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        try:
            bundle = compose_fault_bundles([self.locate(t) for t in c.ids], stage, manifest_path=self.manifest_path,
                                           heldout_material=self.heldout_material, learning_eligible=False)
        except (ValueError, SplitRoutingError, OSError) as exc:
            o = Outcome(False, "", "compose", {})
            self._log(c, o, stage, f"{type(exc).__name__}: {exc}")
            shutil.rmtree(stage, ignore_errors=True)
            return o
        rep = self.validate(bundle)
        record_validation(bundle, rep)
        o = Outcome(bool(rep.valid), bundle.name, "validate", _checks(rep))
        self._log(c, o, stage, "; ".join(rep.reasons))
        if not o.valid:
            shutil.rmtree(stage, ignore_errors=True)
        return o

    def _log(self, c: Candidate, o: Outcome, stage: Path, detail: str) -> None:
        row = {"key": c.key, "kind": c.kind, "panel": c.panel, "constituents": list(c.ids), "valid": o.valid,
               "task_id": o.task_id, "stage": o.stage, "checks": dict(o.checks), "staging": stage.name}
        with self._lock:
            with self.attempts.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            if self.private_log is not None and detail:
                with self.private_log.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"key": c.key, "detail": detail[:2000]}) + "\n")

    def publish(self, c: Candidate, o: Outcome) -> Path:
        """The accepted candidate's bundle at `<root>/<task id>`: kept if there, else moved from staging, else rebuilt
        and validated again (its earlier bundle was cleared); a rebuild that no longer validates is refused."""
        final = self.root / o.task_id
        staged = _staging_dir(self.root, c) / o.task_id
        if not staged.is_dir() and not (final / "validation.json").is_file():
            again = self(c)
            if not again.valid or again.task_id != o.task_id:
                raise PoolCustodyError(f"accepted composite {o.task_id} no longer validates when rebuilt")
        if staged.is_dir():
            shutil.rmtree(final, ignore_errors=True)
            shutil.move(str(staged), str(final))
            _relocate_meta(final)
        if not (final / "validation.json").is_file():
            raise FileNotFoundError(f"accepted composite {o.task_id} has no validated bundle")
        return final

    def clear_staging(self) -> None:
        shutil.rmtree(self.root / STAGING_DIR, ignore_errors=True)


def _relocate_meta(bundle: Path) -> None:
    """Rewrite the absolute paths of a moved bundle's `task_meta.json` to its new location."""
    from .tasks import relocate_task_meta

    path = bundle / "task_meta.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(relocate_task_meta(meta, bundle.resolve()), indent=1) + "\n", encoding="utf-8")


def _attempt_counts(path: Path) -> tuple[int, int]:
    """(candidates evaluated, candidates whose latest outcome is a rejection) of an outcome log."""
    latest = {str(r["key"]): bool(r["valid"]) for r in _jsonl(path)} if Path(path).is_file() else {}
    return len(latest), sum(1 for ok in latest.values() if not ok)


COMPOSE_RULE = ("per panel, every primitive in at most one composite: composite_plan(composable primitives) sets the "
                "triples (one per pairs_per_triple pairs, at least one once three are composable); triples first, greedily "
                "in HMAC-SHA256(seed, panel NUL kind NUL ids) order among valid disjoint candidates; then a maximum set of "
                "disjoint valid pairs on the remaining primitives (max_valid_matching, keyed order)")


def _panel_composites(prims: Sequence[FaultPrimitive], *, panel: str, seed: str, pairs_per_triple: int, evaluate: Any,
                      parallel: int, known: dict[str, Outcome]) -> tuple[list[tuple[Candidate, Outcome]], dict[str, Any]]:
    """One panel's composites under `COMPOSE_RULE`, and its counts (primitives, composable, planned, built)."""
    pair_cands = candidate_composites(prims, kind=COMPOSITE2, panel=panel, seed=seed)
    composable = sorted({t for c in pair_cands for t in c.ids})
    plan_pairs, plan_triples = composite_plan(len(composable), pairs_per_triple=pairs_per_triple)
    triple_cands = candidate_composites([p for p in prims if p.task_id in set(composable)], kind=COMPOSITE3, panel=panel,
                                        seed=seed)
    triples, outcomes = select_disjoint(triple_cands, plan_triples, evaluate, parallel=parallel, known=known)
    known.update(outcomes)
    used = {t for c, _ in triples for t in c.ids}
    rest = [c for c in pair_cands if used.isdisjoint(c.ids)]
    vertices = sorted({t for c in rest for t in c.ids}, key=lambda t: (_rank(seed, f"{panel}\0vertex\0{t}"), t))
    pairs, outcomes = max_valid_matching(vertices, rest, evaluate, parallel=parallel, known=known)
    known.update(outcomes)
    accepted = [*triples, *pairs]
    stats = {"primitives": len(prims), "composable": len(composable),
             "planned": {COMPOSITE2: plan_pairs, COMPOSITE3: plan_triples},
             "built": {COMPOSITE2: len(pairs), COMPOSITE3: len(triples)},
             "uncomposed": len(prims) - sum(len(c.ids) for c, _ in accepted)}
    return accepted, stats


def _maven_validator(toolchain: Any) -> Callable[[Path], CompositionValidationReport]:
    """The composer's sandboxed Maven validation bound to one toolchain (JDK, Maven, answer-free repository)."""
    return functools.partial(validate_composed_bundle, toolchain=toolchain)


def compose_pool(private_dir: Path, *, seed: str = DEFAULT_COMPOSE_SEED, pairs_per_triple: int = PAIRS_PER_TRIPLE,
                 parallel: int = 2, validate: Callable[[Path], CompositionValidationReport] | None = None,
                 toolchain: Any = None, task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Build each panel's composites under `COMPOSE_RULE` (C5); returns ids and counts.

    Every primitive is a constituent of at most one composite (and stays a single task). Constituents route through the
    pool's routing manifest (split PROSPECTIVE, `heldout_material`); composites are `learning_eligible: false`. The
    selection is a function of the keyed order and the validation outcomes; rejection details stay in the private
    `logs/compose.jsonl`, and logged outcomes are reused on a re-run. `validate` defaults to the composer's Maven
    validation with `toolchain` (the command's configured toolchain; None: the default configuration's)."""
    validate = validate if validate is not None else _maven_validator(toolchain)
    private = _existing_private(private_dir, task_roots)
    panels = json.loads((private / PANELS_FILE).read_text(encoding="utf-8"))
    routing = private / ROUTING_FILE
    root = _private_mkdir(private / COMPOSITES_DIR)
    singles = private / SINGLES_DIR
    ev = _CompositeEvaluator(root, lambda t: singles / t, manifest_path=routing, heldout_material=True,
                             validate=validate, private_log=_private_mkdir(private / LOGS_DIR) / "compose.jsonl")
    known = ev.known()
    rows: list[dict[str, Any]] = []
    panel_stats: dict[str, Any] = {}
    for panel in PANELS:
        ids = sorted(t for t, info in panels["tasks"].items() if info["panel"] == panel)
        prims = [load_fault_primitive(singles / t, manifest_path=routing) for t in ids]
        accepted, panel_stats[panel] = _panel_composites(prims, panel=panel, seed=seed, pairs_per_triple=pairs_per_triple,
                                                         evaluate=ev, parallel=parallel, known=known)
        for c, o in accepted:
            bundle = ev.publish(c, o)
            comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
            rows.append({"task_id": o.task_id, "kind": c.kind, "panel": panel, "constituents": list(comp["constituents"]),
                         "group_id": comp["group_id"], "ancestry_group_ids": list(comp["constituent_groups"]),
                         "checks": dict(o.checks)})
    assert_disjoint_composites(rows)
    ev.clear_staging()
    accepted_ids = {r["task_id"] for r in rows}
    for stale in sorted(p for p in root.iterdir() if p.is_dir() and p.name not in accepted_ids and p.name != STAGING_DIR):
        shutil.rmtree(stale)  # composites of an earlier selection that this one no longer accepts
    attempts, rejected = _attempt_counts(ev.attempts)
    doc = {"schema": COMPOSITES_SCHEMA, "seed": seed, "rule": {"pairs_per_triple": pairs_per_triple, "text": COMPOSE_RULE},
           "panels": panel_stats, "composites": rows, "attempts": attempts, "rejected": rejected}
    _write_json(root / COMPOSITES_INDEX, doc)
    counts = {p: {k: sum(1 for r in rows if r["panel"] == p and r["kind"] == k) for k in (COMPOSITE2, COMPOSITE3)} for p in PANELS}
    return {"counts": counts, "panels": panel_stats, "attempts": attempts, "rejected": rejected,
            "composites": [{k: r[k] for k in ("task_id", "kind", "panel", "constituents")} for r in rows]}


def assert_disjoint_composites(composites: Iterable[Mapping[str, Any]]) -> None:
    """`PoolCustodyError` unless every primitive is a constituent of at most one composite (C5)."""
    owner: dict[str, str] = {}
    for c in composites:
        for t in c["constituents"]:
            if t in owner:
                raise PoolCustodyError(f"primitive {t} is a constituent of more than one composite "
                                       f"({owner[t]}, {c['task_id']})")
            owner[t] = str(c["task_id"])


def plan_from_pool(private_dir: Path, *, seed: str = DEFAULT_COMPOSE_SEED, pairs_per_triple: int = PAIRS_PER_TRIPLE,
                   task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Dry estimate on an assigned pool, before composing (no Maven): per panel the singles, the composable primitives,
    the planned pairs and triples, and the composites `COMPOSE_RULE` would build if every candidate validated."""
    private = _existing_private(private_dir, task_roots)
    panels = json.loads((private / PANELS_FILE).read_text(encoding="utf-8"))
    routing = private / ROUTING_FILE
    out: dict[str, Any] = {}

    def always_valid(c: Candidate) -> Outcome:
        return Outcome(True, c.key)

    for panel in PANELS:
        ids = sorted(t for t, info in panels["tasks"].items() if info["panel"] == panel)
        prims = [load_fault_primitive(private / SINGLES_DIR / t, manifest_path=routing) for t in ids]
        _, stats = _panel_composites(prims, panel=panel, seed=seed, pairs_per_triple=pairs_per_triple,
                                     evaluate=always_valid, parallel=1, known={})
        out[panel] = {"singles": stats["primitives"], "composable": stats["composable"], "planned": stats["planned"],
                      "if_all_valid": stats["built"], "uncomposed_if_all_valid": stats["uncomposed"]}
    out["rule"] = {"pairs_per_triple": pairs_per_triple, "seed": seed}
    return out


# ── Seal ────────────────────────────────────────────────────────────────────────────────────


def _walk_sorted(root: Path) -> Iterator[Path]:
    yield root
    if root.is_symlink() or not root.is_dir():
        return
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if child.name in _ARCHIVE_SKIP or child.suffix == ".pyc":
            continue
        yield from _walk_sorted(child)


def write_pool_archive(entries: Sequence[tuple[str, Path]], out: Path, *, level: int = 10) -> tuple[str, int]:
    """A deterministic zstd-compressed tar of bundle directories (`(archive path, directory)`), sorted, with zeroed
    owners and times; returns its SHA-256 and size. `.git`, build output and hidden-evaluation logs are left out."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".partial")
    with tmp.open("wb") as fh:
        proc = subprocess.Popen(["zstd", "-q", f"-{level}", "--long=27", "-T1", "-c"], stdin=subprocess.PIPE, stdout=fh)
        assert proc.stdin is not None
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|", format=tarfile.PAX_FORMAT) as tf:
                for arc, root in sorted(entries):
                    for path in _walk_sorted(Path(root)):
                        rel = path.relative_to(root).as_posix()
                        ti = tarfile.TarInfo(arc if rel == "." else f"{arc}/{rel}")
                        ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = 0, 0, 0, "", ""
                        if path.is_symlink():
                            ti.type, ti.linkname, ti.mode = tarfile.SYMTYPE, os.readlink(path), 0o777
                            tf.addfile(ti)
                        elif path.is_dir():
                            ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                            tf.addfile(ti)
                        elif path.is_file():
                            ti.size = path.stat().st_size
                            ti.mode = 0o755 if os.access(path, os.X_OK) else 0o644
                            with path.open("rb") as src:
                                tf.addfile(ti, src)
        finally:
            proc.stdin.close()
            rc = proc.wait()
    if rc != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"zstd failed with exit {rc}")
    sha = _file_sha256(tmp)
    size = tmp.stat().st_size
    os.replace(tmp, out)
    return sha, size


def pool_rows(private: Path) -> list[dict[str, Any]]:
    """The pool manifest rows (ids, groups, panels, kinds, constituents, digests; no contents). Refuses a composite that
    is not validated, learning-eligible, not PROSPECTIVE or across panels, and a primitive in two composites (C5)."""
    from .block_stream import task_content_digest

    panels = json.loads((private / PANELS_FILE).read_text(encoding="utf-8"))
    index_path = private / COMPOSITES_DIR / COMPOSITES_INDEX
    comps = json.loads(index_path.read_text(encoding="utf-8"))["composites"] if index_path.is_file() else []
    assert_disjoint_composites(comps)
    rows: list[dict[str, Any]] = []
    for tid, info in sorted(panels["tasks"].items()):
        bundle = private / SINGLES_DIR / tid
        rows.append({"task_id": tid, "group_id": info["group_id"], "split": SplitKind.PROSPECTIVE.value, "panel": info["panel"],
                     "kind": SINGLE, "constituents": [], "cg_role": KNOWN_PRIMITIVE,
                     "bundle_relpath": f"{SINGLES_DIR}/{tid}", "content_digest": task_content_digest(bundle),
                     "learning_eligible": False})
    for c in sorted(comps, key=lambda r: (r["panel"], r["kind"], r["task_id"])):
        bundle = private / COMPOSITES_DIR / c["task_id"]
        val = json.loads((bundle / "validation.json").read_text(encoding="utf-8"))
        comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
        if not val.get("valid") or comp.get("learning_eligible") or comp.get("split") != SplitKind.PROSPECTIVE.value:
            raise PoolCustodyError(f"composite {c['task_id']} is not a validated, evaluation-only PROSPECTIVE composite")
        if list(comp["constituents"]) != list(c["constituents"]):
            raise PoolCustodyError(f"composite {c['task_id']} does not match its index row")
        if any(panels["tasks"].get(t, {}).get("panel") != c["panel"] for t in c["constituents"]):
            raise PoolCustodyError(f"composite {c['task_id']} mixes panels")
        rows.append({"task_id": c["task_id"], "group_id": c["group_id"], "split": SplitKind.PROSPECTIVE.value,
                     "panel": c["panel"], "kind": c["kind"], "constituents": list(c["constituents"]),
                     "cg_role": UNSEEN_COMBINATION, "bundle_relpath": f"{COMPOSITES_DIR}/{c['task_id']}",
                     "content_digest": task_content_digest(bundle), "learning_eligible": False,
                     "ancestry_group_ids": list(c["ancestry_group_ids"])})
    return rows


def generation_provenance(private: Path) -> dict[str, Any]:
    """Totals over the pool's generation runs (`logs/generate-*.json`): models, base commit, counts and spend."""
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((Path(private) / LOGS_DIR).glob("generate-*.json"))]
    return {
        "runs": len(runs),
        "evaluated_runs": sum(1 for r in runs if r.get("evaluated")),
        "generator_models": sorted({str(r.get("generator_model")) for r in runs if r.get("generator_model")}),
        "executor_families": sorted({str(r.get("executor_family")) for r in runs if r.get("executor_family")}),
        "head_shas": sorted({str(r.get("head_sha")) for r in runs if r.get("head_sha")}),
        "targets": sum(int(r.get("targets") or 0) for r in runs),
        "validated": sum(int(r.get("validated") or 0) for r in runs),
        "spent_usd": round(sum(float(r.get("spent_usd") or 0.0) for r in runs), 4),
    }


def seal_pool(private_dir: Path, *, manifest_out: Path, archive_out: Path, readme_out: Path | None = None,
              created: str | None = None, task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Write the pool manifest, the bundle archive (and `<archive>.sha256`) and a README stub of counts.

    A sealed manifest or archive is never overwritten. Returns counts and the archive digest (C3)."""
    private = _existing_private(private_dir, task_roots)
    manifest_out, archive_out = Path(manifest_out), Path(archive_out)
    readme_out = Path(readme_out) if readme_out is not None else manifest_out.with_name("pool-README.md")
    for p in (manifest_out, archive_out, readme_out):
        if p.exists():
            raise PoolCustodyError(f"{p.name} exists: sealed pool artifacts are never overwritten")
        if _within(_real(p), private):
            raise PoolCustodyError("sealed artifacts go outside the private pool directory")
    panels = json.loads((private / PANELS_FILE).read_text(encoding="utf-8"))
    rows = pool_rows(private)
    sha, size = write_pool_archive([(r["bundle_relpath"], private / r["bundle_relpath"]) for r in rows], archive_out)
    archive_out.with_name(archive_out.name + ".sha256").write_text(f"{sha}  {archive_out.name}\n", encoding="utf-8")
    comps_path = private / COMPOSITES_DIR / COMPOSITES_INDEX
    comps = json.loads(comps_path.read_text(encoding="utf-8")) if comps_path.is_file() else {}
    counts = {p: {k: sum(1 for r in rows if r["panel"] == p and r["kind"] == k) for k in KINDS} for p in PANELS}
    manifest: dict[str, Any] = {
        "schema": POOL_MANIFEST_SCHEMA,
        "created": created or _today(),
        "split": SplitKind.PROSPECTIVE.value,
        "note": "Sealed prospective pool (lid-eval P2): ids, groups, panels, kinds and digests only. The bundles are in the "
                "archive; extract it only to evaluate, never where an agent under development can read it.",
        "panel_rule": {"seed": panels["seed"], "pilot_share": panels["pilot_share"], "rule": panels["rule"],
                       "key_sha256": panels["key_sha256"]},
        "compose_rule": {"seed": comps.get("seed"), "pairs_per_triple": (comps.get("rule") or {}).get("pairs_per_triple"),
                         "rule": (comps.get("rule") or {}).get("text") or COMPOSE_RULE, "panels": comps.get("panels"),
                         "attempts": comps.get("attempts"), "rejected": comps.get("rejected")},
        "generation": generation_provenance(private),
        "archive": {"name": archive_out.name, "sha256": sha, "bytes": size, "format": "tar+zstd (--long=27)"},
        "counts": counts,
        "rows": rows,
    }
    manifest["manifest_sha256"] = sha256_json(manifest)
    _write_json(manifest_out, manifest)
    lines = [
        "# Sealed prospective pool (lid-eval P2)", "",
        f"Created {manifest['created']}. Manifest `{manifest_out.name}` (`{POOL_MANIFEST_SCHEMA}`, sha256 "
        f"`{manifest['manifest_sha256'][:16]}`); archive `{archive_out.name}` (sha256 `{sha}`, {size} bytes).", "",
        "| Panel | Single | 2-fault | 3-fault |", "|---|---:|---:|---:|",
        *[f"| {p} | {counts[p][SINGLE]} | {counts[p][COMPOSITE2]} | {counts[p][COMPOSITE3]} |" for p in PANELS], "",
        "Split PROSPECTIVE; every row is `learning_eligible: false`. The archive holds task contents: extract it only "
        "to evaluate (an exposure row per run), never where a development agent can read it. The confirmatory panel "
        "stays unopened until the final evaluation; the pilot panel never merges into it.", "",
    ]
    readme_out.write_text("\n".join(lines), encoding="utf-8")
    return {"manifest": manifest_out.name, "manifest_sha256": manifest["manifest_sha256"][:16], "archive": archive_out.name,
            "archive_sha256": sha, "archive_bytes": size, "counts": counts}


def _load_main_manifest(path: Path) -> dict[str, Any]:
    """A sealed main pool manifest whose content matches its digest, or `PoolCustodyError`."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("schema") != POOL_MANIFEST_SCHEMA or doc.get("addendum_of") or not isinstance(doc.get("rows"), list):
        raise PoolCustodyError(f"{Path(path).name}: not a sealed main pool manifest")
    if sha256_json({k: v for k, v in doc.items() if k != "manifest_sha256"}) != doc.get("manifest_sha256"):
        raise PoolCustodyError(f"{Path(path).name}: content does not match its manifest_sha256")
    return doc


def _addendum_matches(addendum: Mapping[str, Any], base_path: Path) -> bool:
    """The addendum names this main manifest and archive by digest, and shares no task or group id with it."""
    try:
        base = _load_main_manifest(base_path)
    except (PoolCustodyError, OSError, ValueError):
        return False
    link = addendum.get("addendum_of") or {}
    rows = addendum.get("rows") or []
    return (link.get("manifest_sha256") == base["manifest_sha256"] and link.get("archive_sha256") == base["archive"]["sha256"]
            and not {r["task_id"] for r in rows} & {r["task_id"] for r in base["rows"]}
            and not {r["group_id"] for r in rows} & {r["group_id"] for r in base["rows"]})


def _probe_rows_ok(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Probe-only rows: PROSPECTIVE rows of the probe panel, not learning-eligible; singles each their own group; pairs
    of two singles of the manifest, every single in at most one pair, whose lineage is exactly their singles' groups
    (one cluster per pair with its constituents)."""
    singles = {r["task_id"]: r for r in rows if r.get("kind") == SINGLE}
    pairs = [r for r in rows if r.get("kind") == COMPOSITE2]
    used = [t for r in pairs for t in r.get("constituents") or ()]
    groups = [r["group_id"] for r in rows]
    return (bool(singles) and len(singles) + len(pairs) == len(rows) == len({r["task_id"] for r in rows})
            and len(set(groups)) == len(groups) and len(used) == len(set(used))
            and all(r.get("panel") == PROBE_ONLY and r.get("learning_eligible") is False
                    and r.get("split") == SplitKind.PROSPECTIVE.value for r in rows)
            and not any(r.get("constituents") for r in singles.values())
            and all(len(r["constituents"]) == 2 and all(c in singles for c in r["constituents"])
                    and list(r.get("ancestry_group_ids") or ()) == [singles[c]["group_id"] for c in r["constituents"]]
                    for r in pairs))


PROBE_SELECTION_RULE = ("one target per method id, each single its own group (HMAC of the target method under the pool "
                        "key); the first `count` screen-eligible singles by HMAC-SHA256(seed, group_id)")
PROBE_COMPOSE_RULE = ("probe-only panel, pairs only, every selected single in at most one pair: a maximum set of disjoint "
                      "valid pairs of the selection (max_valid_matching, HMAC-SHA256(seed, panel NUL kind NUL ids) order); "
                      "a pair's lineage is its two singles' groups, so the analysis clusters it with them")


def probe_selection(private: Path, *, key: bytes, count: int | None = None,
                    seed: str = DEFAULT_PROBE_SEED) -> tuple[list[dict[str, Any]], int, int]:
    """The singles a probe-only seal takes (`PROBE_SELECTION_RULE`), with their keyed group ids; the screen-eligible
    singles available; the count (default: the generation's). Refused: a single without a recorded target or sharing
    one, and fewer singles than the count."""
    marker = _probe_marker(private)
    if marker is None:
        raise PoolCustodyError("not a probe-only pool (`evoh pool generate --panel probe_only` writes pool.json)")
    want = int(count if count is not None else marker.get("count") or 0)
    if want < 1:
        raise ValueError("a probe-only panel seals at least one single")
    singles = pool_singles(private)
    if any("#" not in s["group_key"] for s in singles):
        raise PoolCustodyError("a probe single without a recorded target method cannot be its own group")
    if len({s["group_key"] for s in singles}) != len(singles):
        raise PoolCustodyError("two probe singles share a target method")
    for s in singles:
        s["group_id"] = "pgrp-" + keyed(key, "group", s["group_key"])[:12]
    chosen = sorted(singles, key=lambda s: (_rank(seed, s["group_id"]), s["group_id"]))[:want]
    if len(chosen) < want:
        raise PoolCustodyError(f"{len(singles)} screen-eligible probe single(s) for a panel of {want}: generate more, or "
                               "seal fewer with --count")
    return sorted(chosen, key=lambda s: s["task_id"]), len(singles), want


def _selection_record(chosen: Sequence[Mapping[str, Any]], *, seed: str, count: int) -> dict[str, Any]:
    return {"seed": seed, "count": count, "task_ids_sha256": sha256_json(sorted(s["task_id"] for s in chosen))}


def target_lines(target: Any) -> tuple[int, int] | None:
    """`(start_line, end_line)` of a recorded fault target (`validation_summary.target`, a composition's
    `constituent_targets` entry), or None when either is missing or not a line range."""
    if not isinstance(target, Mapping):
        return None
    start, end = target.get("start_line"), target.get("end_line")
    ok = all(isinstance(v, int) and not isinstance(v, bool) for v in (start, end)) and 1 <= start <= end  # type: ignore[operator]
    return (int(start), int(end)) if ok else None  # type: ignore[arg-type]


def _same_target(a: Any, b: Any) -> bool:
    return isinstance(a, Mapping) and isinstance(b, Mapping) and target_lines(a) is not None and \
        all(a.get(k) == b.get(k) for k in ("file", "method", "start_line", "end_line"))


def _bundle_target(bundle: Path) -> Any:
    meta = json.loads((Path(bundle) / "task_meta.json").read_text(encoding="utf-8"))
    return (meta.get("validation_summary") or {}).get("target")


def compose_probe_pool(private_dir: Path, *, key: bytes, count: int | None = None, selection_seed: str = DEFAULT_PROBE_SEED,
                       seed: str = DEFAULT_COMPOSE_SEED, parallel: int = 2,
                       validate: Callable[[Path], CompositionValidationReport] | None = None, toolchain: Any = None,
                       dry: bool = False, task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Pairs of a probe-only pool's selected singles under `PROBE_COMPOSE_RULE` (C5, C7); returns ids and counts.

    The selection is the seal's (`probe_selection`: same count and seed), routed as split PROSPECTIVE, panel
    probe_only, each single its own group; pairs are `learning_eligible: false`, validated by the composer's sandboxed
    Maven validation with `toolchain` (the command's configured toolchain). `dry`: the counts if every structurally
    composable candidate validated (no Maven, nothing written). Rejection details stay in the private
    `logs/compose.jsonl`; logged outcomes are reused on a re-run."""
    private = check_private_dir(private_dir, task_roots=task_roots)
    chosen, available, want = probe_selection(private, key=key, count=count, seed=selection_seed)
    routing_doc = routing_manifest({"groups": {s["group_id"]: {"panel": PROBE_ONLY, "task_ids": [s["task_id"]]}
                                               for s in chosen}})
    singles = private / SINGLES_DIR

    def match(routing: Path, evaluate: Any, known: dict[str, Outcome]) -> tuple[list[tuple[Candidate, Outcome]], int]:
        prims = [load_fault_primitive(singles / s["task_id"], manifest_path=routing) for s in chosen]
        cands = candidate_composites(prims, kind=COMPOSITE2, panel=PROBE_ONLY, seed=seed)
        composable = sorted({t for c in cands for t in c.ids})
        vertices = sorted(composable, key=lambda t: (_rank(seed, f"{PROBE_ONLY}\0vertex\0{t}"), t))
        pairs, _ = max_valid_matching(vertices, cands, evaluate, parallel=parallel, known=known)
        return pairs, len(composable)

    stats_base = {"singles": want, "available": available, "planned": {COMPOSITE2: want // 2}}
    if dry:
        with tempfile.TemporaryDirectory(prefix="evoh-probe-plan-") as tmp:
            routing = _write_json(Path(tmp) / ROUTING_FILE, routing_doc)
            pairs, composable = match(routing, lambda c: Outcome(True, c.key), {})
        return {**stats_base, "composable": composable, "if_all_valid": {COMPOSITE2: len(pairs)},
                "uncomposed_if_all_valid": want - 2 * len(pairs), "rule": {"seed": seed, "selection_seed": selection_seed}}
    routing = _write_json(private / ROUTING_FILE, routing_doc)
    root = _private_mkdir(private / COMPOSITES_DIR)
    ev = _CompositeEvaluator(root, lambda t: singles / t, manifest_path=routing, heldout_material=True,
                             validate=validate if validate is not None else _maven_validator(toolchain),
                             private_log=_private_mkdir(private / LOGS_DIR) / "compose.jsonl")
    pairs, composable = match(routing, ev, ev.known())
    rows: list[dict[str, Any]] = []
    for c, o in pairs:
        bundle = ev.publish(c, o)
        comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
        rows.append({"task_id": o.task_id, "kind": COMPOSITE2, "panel": PROBE_ONLY, "constituents": list(comp["constituents"]),
                     "group_id": comp["group_id"], "ancestry_group_ids": list(comp["constituent_groups"]),
                     "checks": dict(o.checks)})
    assert_disjoint_composites(rows)
    ev.clear_staging()
    accepted = {r["task_id"] for r in rows}
    for stale in sorted(p for p in root.iterdir() if p.is_dir() and p.name not in accepted and p.name != STAGING_DIR):
        shutil.rmtree(stale)  # pairs of an earlier selection that this one no longer accepts
    attempts, rejected = _attempt_counts(ev.attempts)
    stats = {**stats_base, "composable": composable, "built": {COMPOSITE2: len(rows)}, "uncomposed": want - 2 * len(rows)}
    doc = {"schema": COMPOSITES_SCHEMA, "panel": PROBE_ONLY, "seed": seed,
           "selection": _selection_record(chosen, seed=selection_seed, count=want),
           "rule": {"text": PROBE_COMPOSE_RULE}, "panels": {PROBE_ONLY: stats}, "composites": rows,
           "attempts": attempts, "rejected": rejected}
    _write_json(root / COMPOSITES_INDEX, doc)
    return {"counts": {PROBE_ONLY: {COMPOSITE2: len(rows)}}, "panels": {PROBE_ONLY: stats}, "attempts": attempts,
            "rejected": rejected, "composites": [{k: r[k] for k in ("task_id", "kind", "panel", "constituents")} for r in rows]}


def _probe_pair_rows(private: Path, chosen: Sequence[Mapping[str, Any]], *, selection_seed: str,
                     count: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The manifest rows of a probe pool's pairs (none without `compose --panel probe_only`) and its compose record.
    Refuses pairs built on another selection, unvalidated or learning-eligible ones, a single in two pairs, and a pair
    whose composition record (`hidden/composition.json` and its `task_meta.json` copy) lacks a constituent's target
    with its start and end lines."""
    from .block_stream import task_content_digest

    index_path = private / COMPOSITES_DIR / COMPOSITES_INDEX
    if not index_path.is_file():
        return [], {}
    idx = json.loads(index_path.read_text(encoding="utf-8"))
    if idx.get("panel") != PROBE_ONLY or idx.get("selection") != _selection_record(chosen, seed=selection_seed, count=count):
        raise PoolCustodyError("the probe pairs were built on another selection (count or seed): re-run "
                               "`evoh pool compose --panel probe_only` with the seal's --count")
    comps = list(idx["composites"])
    assert_disjoint_composites(comps)
    group_of = {s["task_id"]: s["group_id"] for s in chosen}
    rows = []
    for c in sorted(comps, key=lambda r: r["task_id"]):
        bundle = private / COMPOSITES_DIR / c["task_id"]
        val = json.loads((bundle / "validation.json").read_text(encoding="utf-8"))
        comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
        if not val.get("valid") or comp.get("learning_eligible") or comp.get("split") != SplitKind.PROSPECTIVE.value:
            raise PoolCustodyError(f"pair {c['task_id']} is not a validated, evaluation-only PROSPECTIVE composite")
        cons = list(comp["constituents"])
        if cons != list(c["constituents"]) or len(cons) != 2 or any(t not in group_of for t in cons) or \
                list(comp["constituent_groups"]) != [group_of[t] for t in cons]:
            raise PoolCustodyError(f"pair {c['task_id']} does not match its index row or the sealed singles")
        meta_comp = (json.loads((bundle / "task_meta.json").read_text(encoding="utf-8")).get("validation_summary") or {}) \
            .get("composition") or {}
        for record in (comp.get("constituent_targets") or {}, meta_comp.get("constituent_targets") or {}):
            if not all(_same_target(record.get(t), _bundle_target(private / SINGLES_DIR / t)) for t in cons):
                raise PoolCustodyError(f"pair {c['task_id']} does not record its constituents' targets with start and end "
                                       "lines (composition `constituent_targets`): re-run `evoh pool compose --panel "
                                       "probe_only`")
        rows.append({"task_id": c["task_id"], "group_id": comp["group_id"], "split": SplitKind.PROSPECTIVE.value,
                     "panel": PROBE_ONLY, "kind": COMPOSITE2, "constituents": cons, "cg_role": UNSEEN_COMBINATION,
                     "bundle_relpath": f"{COMPOSITES_DIR}/{c['task_id']}", "content_digest": task_content_digest(bundle),
                     "learning_eligible": False, "ancestry_group_ids": [group_of[t] for t in cons]})
    rule = {"seed": idx.get("seed"), "rule": (idx.get("rule") or {}).get("text") or PROBE_COMPOSE_RULE,
            "panels": idx.get("panels"), "attempts": idx.get("attempts"), "rejected": idx.get("rejected")}
    return rows, rule


def seal_probe_pool(private_dir: Path, *, key: bytes, exclusions: Path, base_manifest: Path, manifest_out: Path,
                    archive_out: Path, readme_out: Path | None = None, count: int | None = None,
                    seed: str = DEFAULT_PROBE_SEED, created: str | None = None,
                    task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Seal a probe-only pool as a separate manifest, archive (and `<archive>.sha256`) and README stub (C3, C7).

    The manifest (`evoh.pool_manifest/v1`, `panel: probe_only`) names the sealed main manifest and archive by digest
    (`addendum_of`) and never rewrites them; probe and analysis read both (`pool_manifests`). Its rows are PROSPECTIVE
    singles, `learning_eligible: false`, each its own group: the first `count` (default: the generation's) screen-
    eligible singles by keyed rank (`PROBE_SELECTION_RULE`), and the pairs `compose --panel probe_only` built on exactly
    that selection (kind composite2, lineage = their singles' groups). Refused: fewer singles than `count`; a single
    without a recorded target, sharing one, or without its target's start and end lines (`target_lines`; a pair: its
    composition record's `constituent_targets`); a target the exclusions list (re-checked here); exclusions that do not
    cover this main manifest or differ from the generation's; pairs of another selection; a task or group id of the
    main pool; existing outputs."""
    from .block_stream import task_content_digest

    private = check_private_dir(private_dir, task_roots=task_roots)
    marker = _probe_marker(private)
    if marker is None:
        raise PoolCustodyError("not a probe-only pool (`evoh pool generate --panel probe_only` writes pool.json)")
    manifest_out, archive_out = Path(manifest_out), Path(archive_out)
    readme_out = Path(readme_out) if readme_out is not None else \
        manifest_out.with_name(manifest_out.name.removesuffix(".json").removesuffix("-manifest") + "-README.md")
    for p in (manifest_out, archive_out, readme_out):
        if p.exists():
            raise PoolCustodyError(f"{p.name} exists: sealed pool artifacts are never overwritten")
        if _within(_real(p), private):
            raise PoolCustodyError("sealed artifacts go outside the private pool directory")
    base = _load_main_manifest(Path(base_manifest))
    runs = list(marker.get("runs") or ())
    reattempts = any(PRIOR_ATTEMPTED in (r.get("dropped_categories") or ()) for r in runs)
    ex = load_exclusions(Path(exclusions), key=key, allow_reattempts=reattempts)
    chosen, available, want = probe_selection(private, key=key, count=count, seed=seed)
    no_lines = sum(1 for s in chosen if target_lines(_bundle_target(private / SINGLES_DIR / s["task_id"])) is None)
    if no_lines:
        raise PoolCustodyError(f"{no_lines} probe single(s) record no target start and end lines "
                               "(`validation_summary.target`)")
    clash = Counter(c for c in (ex.category_of(s["group_key"]) for s in chosen) if c)
    if clash:
        raise PoolCustodyError(f"{sum(clash.values())} probe single(s) target a method another task already used "
                               f"({dict(sorted(clash.items()))})")
    exdoc = json.loads(Path(exclusions).read_text(encoding="utf-8"))
    if ((exdoc.get("prior_pool") or {}).get("manifest") or {}).get("manifest_sha256") != base["manifest_sha256"]:
        raise PoolCustodyError("the exclusions do not cover this sealed main pool (`evoh pool exclusions "
                               "--prior-pool-manifest`)")
    if any(r.get("exclusions_sha256") != ex.digest for r in runs):
        raise PoolCustodyError("the probe pool was generated under other exclusions than these")
    pair_rows, compose_rule = _probe_pair_rows(private, chosen, selection_seed=seed, count=want)
    rows = [{"task_id": s["task_id"], "group_id": s["group_id"], "split": SplitKind.PROSPECTIVE.value, "panel": PROBE_ONLY,
             "kind": SINGLE, "constituents": [], "cg_role": KNOWN_PRIMITIVE, "bundle_relpath": f"{SINGLES_DIR}/{s['task_id']}",
             "content_digest": task_content_digest(private / SINGLES_DIR / s["task_id"]), "learning_eligible": False}
            for s in chosen] + pair_rows
    if {r["task_id"] for r in rows} & {r["task_id"] for r in base["rows"]} or \
            {r["group_id"] for r in rows} & {r["group_id"] for r in base["rows"]}:
        raise PoolCustodyError("a probe task shares a task or group id with the sealed main pool")
    if not _probe_rows_ok(rows):
        raise PoolCustodyError("the probe rows break the probe-only panel's rules")
    sha, size = write_pool_archive([(r["bundle_relpath"], private / r["bundle_relpath"]) for r in rows], archive_out)
    archive_out.with_name(archive_out.name + ".sha256").write_text(f"{sha}  {archive_out.name}\n", encoding="utf-8")
    counts = {PROBE_ONLY: {SINGLE: len(chosen), COMPOSITE2: len(pair_rows)}}
    manifest: dict[str, Any] = {
        "schema": POOL_MANIFEST_SCHEMA,
        "created": created or _today(),
        "split": SplitKind.PROSPECTIVE.value,
        "panel": PROBE_ONLY,
        "note": "Probe-only held-out panel (lid-eval): fresh single faults and pairs of them, measured in probe mode only, "
                "never in an executor run; ids, groups and digests only. Extract the archive only to evaluate, never "
                "where an agent under development can read it.",
        "addendum_of": {"name": Path(base_manifest).name, "manifest_sha256": base["manifest_sha256"],
                        "archive_sha256": base["archive"]["sha256"]},
        "panel_rule": {"rule": PROBE_SELECTION_RULE, "seed": seed, "count": want, "available": available,
                       "surplus": available - want, "key_sha256": key_digest(key)},
        "exclusions": {"name": Path(exclusions).name, "exclusions_sha256": ex.digest, "categories": list(ex.categories()),
                       "reattempts_allowed": reattempts},
        "generation": {**generation_provenance(private), "batches": len(list((private / LOGS_DIR).glob("generate-*.json"))),
                       "target_runs": [{k: r.get(k) for k in ("count", "keep_rate", "target_seed", "head_sha", "module",
                                                              "filters")} for r in runs]},
        "archive": {"name": archive_out.name, "sha256": sha, "bytes": size, "format": "tar+zstd (--long=27)"},
        "counts": counts,
        "rows": rows,
    }
    if compose_rule:
        manifest["compose_rule"] = compose_rule
    manifest["manifest_sha256"] = sha256_json(manifest)
    _write_json(manifest_out, manifest)
    lines = [
        "# Sealed probe-only panel (lid-eval)", "",
        f"Created {manifest['created']}. Manifest `{manifest_out.name}` (`{POOL_MANIFEST_SCHEMA}`, panel `{PROBE_ONLY}`, "
        f"sha256 `{manifest['manifest_sha256'][:16]}`); archive `{archive_out.name}` (sha256 `{sha}`, {size} bytes). "
        f"Addendum of `{Path(base_manifest).name}` (sha256 `{base['manifest_sha256'][:16]}`), which is unchanged.", "",
        f"{len(chosen)} single faults, each its own group, and {len(pair_rows)} disjoint pairs of them (a pair is one cluster "
        "with its two singles); split PROSPECTIVE, `learning_eligible: false`; measured in probe mode only, never in an "
        "executor run. List both manifests as the evaluation's `pool_manifests`. Extract the archive only to evaluate, "
        "never where a development agent can read it.", "",
    ]
    readme_out.write_text("\n".join(lines), encoding="utf-8")
    return {"manifest": manifest_out.name, "manifest_sha256": manifest["manifest_sha256"][:16], "archive": archive_out.name,
            "archive_sha256": sha, "archive_bytes": size, "counts": counts, "available": available,
            "surplus": available - want, "addendum_of": manifest["addendum_of"]["name"]}


def verify_pool_archive(manifest_path: Path, archive_path: Path, *, extract_to: Path | None = None,
                        task_roots: Sequence[Path] = (), base_manifest: Path | None = None) -> dict[str, Any]:
    """Check an archive against its pool manifest: SHA-256 always; with `extract_to` (a private evaluation directory,
    refused like a pool directory inside the repository, a git work tree or a stream task root, C2), every row's
    content digest after a safe extraction. A probe-only addendum is also checked against the main manifest it names
    (`base_manifest`; `addendum_ok`) and for its row rules (`rows_ok`)."""
    from .block_stream import task_content_digest

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    out = {"manifest_ok": sha256_json(body) == manifest.get("manifest_sha256"),
           "archive_ok": _file_sha256(Path(archive_path)) == manifest["archive"]["sha256"]}
    if manifest.get("addendum_of") is not None:
        out["addendum_ok"] = base_manifest is not None and _addendum_matches(manifest, Path(base_manifest))
    if manifest.get("panel") == PROBE_ONLY:
        out["rows_ok"] = _probe_rows_ok(manifest["rows"])
    if extract_to is not None:
        if not out["archive_ok"]:
            raise PoolCustodyError("the archive does not match its manifest's SHA-256; not extracted")
        dest = _private_mkdir(check_private_dir(Path(extract_to), task_roots=task_roots))
        with _tar_stream(Path(archive_path)) as tf:
            tf.extractall(dest, filter="data")
        bad = [r["task_id"] for r in manifest["rows"] if task_content_digest(dest / r["bundle_relpath"]) != r["content_digest"]]
        out["digests_ok"] = not bad
        out["digest_mismatches"] = len(bad)
    return out


# ── DEV composites ──────────────────────────────────────────────────────────────────────────


def _rel_to_repo(path: Path) -> str:
    real = _real(Path(path))
    return real.relative_to(_real(REPO_ROOT)).as_posix() if _within(real, _real(REPO_ROOT)) else str(real)


def _configured(cfg: Any) -> tuple[list[Path], list[Path]]:
    paths = cfg.section("paths")
    manifests = [Path(str(p)) for p in paths.get("manifests") or () if str(p)]
    roots = [Path(str(p)) for p in paths.get("task_roots") or () if str(p)]
    if not manifests:
        raise SplitRoutingError("no split manifests configured ([paths].manifests); routing fails closed")
    return manifests, roots


def existing_dev_composites(task_roots: Sequence[Path], index: Any) -> list[Path]:
    """DEV composite bundles already under the task roots (routed by the manifests before any file is read)."""
    out: list[Path] = []
    seen: set[str] = set()
    for root in task_roots:
        if not Path(root).is_dir():
            continue
        for bundle in sorted(p for p in Path(root).iterdir() if p.is_dir()):
            info = index.get(bundle.name)
            if bundle.name in seen or info is None or info.split != SplitKind.DEV or bundle.name in index.excluded:
                continue
            if (info.cg_role == UNSEEN_COMBINATION or info.source == "composed") and (bundle / "hidden" / "composition.json").is_file():
                out.append(bundle)
                seen.add(bundle.name)
    return out


def dev_fault_primitives(task_roots: Sequence[Path], index: Any, *, manifest_path: Path) -> list[FaultPrimitive]:
    """DEV single-fault primitives under the task roots (manifest DEV, not screen-excluded, not composites)."""
    out: list[FaultPrimitive] = []
    seen: set[str] = set()
    for root in task_roots:
        if not Path(root).is_dir():
            continue
        for bundle in sorted(p for p in Path(root).iterdir() if p.is_dir()):
            tid = bundle.name
            if tid in seen or not _is_dev(index, tid) or index.get(tid).ancestry_group_ids:
                continue
            meta_path = bundle / "task_meta.json"
            if not meta_path.is_file():
                continue
            vs = json.loads(meta_path.read_text(encoding="utf-8")).get("validation_summary") or {}
            if not (vs.get("target") or {}).get("method") or vs.get("composition"):
                continue
            out.append(load_fault_primitive(bundle, manifest_path=manifest_path))
            seen.add(tid)
    return out


def build_dev_composites(out_dir: Path, *, count: int, addendum_path: Path, cfg: Any = None,
                         seed: str = DEFAULT_DEV_COMPOSE_SEED, parallel: int = 2, revalidate_existing: bool = True,
                         validate: Callable[[Path], CompositionValidationReport] | None = None,
                         addendum_id: str = "lid-eval-dev-composites-v1", created: str | None = None) -> dict[str, Any]:
    """Build `count` DEV 2-fault composites of DEV fault primitives (withheld from every stream) and their addendum.

    Pairs: disjoint from each other and from the existing DEV composites' constituents, of distinct groups, in keyed
    order (HMAC-SHA256(seed, ids)), accepted iff the composer's validation passes (real offline Maven, zero spend).
    Each composite is `learning_eligible: false`, `cg_role: unseen_combination` and carries `ancestry_group_ids`.
    The output set also lists the existing DEV composites, re-validated on temporary copies. `validate` defaults to
    the composer's Maven validation with `cfg`'s toolchain."""
    from .block_stream import task_content_digest
    from .config import load_config
    from .study_spec import toolchain_from_config

    cfg = cfg if cfg is not None else load_config()
    validate = validate if validate is not None else _maven_validator(toolchain_from_config(cfg))
    manifests, task_roots = _configured(cfg)
    out = Path(out_dir)
    for root in task_roots:
        if _within(_real(out), _real(root)):
            raise PoolCustodyError("DEV composites must not be written into a stream task root")
    out.mkdir(parents=True, exist_ok=True)
    index = _split_index(manifests)
    frozen = manifests[0]
    existing = existing_dev_composites(task_roots, index)
    used = {c for b in existing for c in json.loads((b / "hidden" / "composition.json").read_text(encoding="utf-8"))["constituents"]}
    prims = [p for p in dev_fault_primitives(task_roots, index, manifest_path=frozen) if p.task_id not in used]
    cands = candidate_composites(prims, kind=COMPOSITE2, panel="dev", seed=seed)
    bundles = {p.task_id: p.bundle_dir for p in prims}
    ev = _CompositeEvaluator(out, bundles.__getitem__, manifest_path=frozen, heldout_material=False, validate=validate,
                             private_log=out / "compose-log.jsonl")
    accepted, _ = select_disjoint(cands, count, ev, used=used, parallel=parallel, known=ev.known())
    rows: list[dict[str, Any]] = []
    for c, o in accepted:
        bundle = ev.publish(c, o)
        rows.append(_dev_row(bundle, origin="built", valid=True, checks=o.checks, digest=task_content_digest(bundle)))
    ev.clear_staging()
    keep = {r["task_id"] for r in rows}
    for stale in sorted(p for p in out.iterdir() if p.is_dir() and (p / "hidden" / "composition.json").is_file() and p.name not in keep):
        shutil.rmtree(stale)
    for bundle in existing:
        if revalidate_existing:
            with tempfile.TemporaryDirectory(prefix="evoh-devcomp-") as tmp:
                copy = Path(tmp) / bundle.name
                shutil.copytree(bundle, copy, ignore=shutil.ignore_patterns(".git", "target", "hidden_eval_logs"))
                rep = validate(copy)
            valid, checks = bool(rep.valid), _checks(rep)
        else:
            rec = json.loads((bundle / "validation.json").read_text(encoding="utf-8")) if (bundle / "validation.json").is_file() else {}
            valid, checks = bool(rec.get("valid")), {}
        rows.append(_dev_row(bundle, origin="existing", valid=valid, checks=checks, digest=task_content_digest(bundle),
                             addendum=index.get(bundle.name).addendum or index.origin.get(bundle.name, "")))
    addendum_rows = [{"group_id": r["group_id"], "source": "composed", "band": "uncalibrated", "task_ids": [r["task_id"]],
                      "ancestry_group_ids": r["constituent_groups"], "cg_role": UNSEEN_COMBINATION,
                      "reason": "forced DEV: composition of DEV primitives; evaluation-only, withheld from every stream"}
                     for r in rows if r["origin"] == "built"]
    addendum = None
    if addendum_rows:
        doc = build_forced_dev_addendum(addendum_rows, manifest_path=frozen, created=created or _today(),
                                        note=f"{addendum_id}: DEV 2-fault composites of DEV fault primitives (lid-eval P2). "
                                             "learning_eligible false: evaluation-only, withheld from every stream.",
                                        replaces=Path(addendum_path) if Path(addendum_path).exists() else None)
        digests = {r["task_id"]: r["content_digest"] for r in rows}
        for row in doc["assignments"]:
            row["learning_eligible"] = False
            row["content_digest"] = digests[row["task_ids"][0]]
        doc["addendum_id"] = addendum_id
        addendum = _write_json(Path(addendum_path), doc)
        for r in rows:
            if r["origin"] == "built":
                r["addendum"] = addendum.name
    attempts, rejected = _attempt_counts(ev.attempts)
    index_doc = {"schema": DEV_COMPOSITES_SCHEMA, "created": created or _today(), "seed": seed, "requested": count,
                 "addendum": addendum.name if addendum else None, "composites": rows,
                 "candidates": len(cands), "attempts": attempts, "rejected": rejected}
    _write_json(out / "dev-composites.json", index_doc)

    def brief(r: Mapping[str, Any]) -> dict[str, Any]:
        return {"task_id": r["task_id"], "constituents": r["constituents"], "valid": r["valid"]}

    return {"built": [brief(r) for r in rows if r["origin"] == "built"],
            "existing": [brief(r) for r in rows if r["origin"] == "existing"],
            "requested": count, "candidates": len(cands), "attempts": attempts, "rejected": rejected,
            "addendum": str(addendum) if addendum else None}


def _dev_row(bundle: Path, *, origin: str, valid: bool, checks: Mapping[str, bool], digest: str, addendum: str = "") -> dict[str, Any]:
    comp = json.loads((bundle / "hidden" / "composition.json").read_text(encoding="utf-8"))
    return {"task_id": bundle.name, "origin": origin, "bundle": _rel_to_repo(bundle), "group_id": comp["group_id"],
            "split": comp["split"], "kind": COMPOSITE2 if len(comp["constituents"]) == 2 else COMPOSITE3,
            "cg_role": UNSEEN_COMBINATION, "recorded_learning_eligible": bool(comp.get("learning_eligible")),
            "stream_withheld": True, "constituents": list(comp["constituents"]),
            "constituent_groups": list(comp["constituent_groups"]),
            "constituent_hidden_tests": constituent_hidden_tests(comp), "content_digest": digest, "valid": valid,
            "checks": dict(checks), "addendum": Path(addendum).name if addendum else ""}


# ── Streams never run composites (C6) ───────────────────────────────────────────────────────

SKIP_WITHHELD = "withheld-composite"


def learning_ineligible_ids(manifests: Sequence[Path]) -> set[str]:
    """Task ids whose manifest or addendum row says `learning_eligible: false`."""
    out: set[str] = set()
    for p in manifests:
        doc = json.loads(Path(p).read_text(encoding="utf-8"))
        for row in doc.get("assignments") or doc.get("rows") or ():
            if isinstance(row, Mapping) and row.get("learning_eligible") is False:
                out |= {str(t) for t in row.get("task_ids") or ([row["task_id"]] if row.get("task_id") else [])}
    return out


def stream_withheld_reason(info: Any, *, learning_ineligible: Collection[str] = ()) -> str:
    """Why a DEV task must never enter a learning stream ('' when it may): composites (any `unseen_combination`,
    constituent ancestry or `composed` source) and rows marked `learning_eligible: false`."""
    if info.task_id in learning_ineligible:
        return "learning_eligible false in its manifest row: evaluation-only"
    if info.cg_role == UNSEEN_COMBINATION or info.ancestry_group_ids or info.source == "composed":
        return "composite (unseen_combination): withheld from every stream"
    return ""


def filter_stream_supply(supply: Any, manifests: Sequence[Path]) -> Any:
    """`evoh_b_cli.TaskSupply` without withheld tasks (moved to `skipped` with reason `withheld-composite`)."""
    index = _split_index(manifests)
    ineligible = learning_ineligible_ids(manifests)
    keep = []
    for task in supply.tasks:
        info = index.get(task.task_id)
        why = stream_withheld_reason(info, learning_ineligible=ineligible) if info is not None else "not routed by the manifests"
        if why:
            supply.skipped.append({"task_id": task.task_id, "reason": SKIP_WITHHELD, "detail": why,
                                   "root": str(Path(str((task.payload or {}).get("bundle", ""))).parent)})
        else:
            keep.append(task)
    supply.tasks = keep
    return supply
