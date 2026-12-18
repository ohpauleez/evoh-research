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
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field
import hashlib
import hmac
from itertools import combinations
import json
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
    return {"dev_methods": len(doc["dev"]["methods"]), "dev": dict(doc["dev"]["counts"]),
            "heldout_hashes": len(doc["heldout"]["hashes"]), "heldout": dict(doc["heldout"]["counts"]),
            "key_sha256": doc["key_sha256"][:12], "exclusions_sha256": doc["exclusions_sha256"][:12]}


@dataclass(frozen=True)
class TargetExclusion:
    """Target filter for `fault_inject` (`exclude=`): true for a method that is listed or whose keyed hash is."""

    plain: frozenset[str]
    hashed: frozenset[str]
    key: bytes = field(repr=False)

    def excludes_id(self, mid: str) -> bool:
        return mid in self.plain or keyed(self.key, "method", mid) in self.hashed

    def __call__(self, target: Any) -> bool:
        return self.excludes_id(method_id(target.file, target.method))


def load_exclusions(path: Path, *, key: bytes) -> TargetExclusion:
    """Load an exclusions document; refuses a document hashed under another key or altered after it was written."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("schema") != EXCLUSIONS_SCHEMA:
        raise ValueError(f"{Path(path).name}: not an {EXCLUSIONS_SCHEMA} document")
    if sha256_json({k: v for k, v in doc.items() if k != "exclusions_sha256"}) != doc.get("exclusions_sha256"):
        raise PoolCustodyError(f"{Path(path).name}: content does not match its exclusions_sha256")
    if doc.get("key_sha256") != key_digest(key):
        raise PoolCustodyError(f"{Path(path).name}: held-out hashes were made under another pool key")
    return TargetExclusion(frozenset(doc["dev"]["methods"]), frozenset(doc["heldout"]["hashes"]), key)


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


def generate_pool(
    private_dir: Path,
    *,
    generator: Any,
    exclusion: TargetExclusion,
    repo: Path,
    repository: str,
    module: str,
    library_name: str,
    targets: int,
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
) -> dict[str, Any]:
    """Fault injection into the private pool directory, every excluded method filtered out before any model call.

    Targets: `fault_inject.select_target_methods` at the repository's HEAD (seeded, `min_lines..max_lines`, at most
    `per_file` per file, None: no cap) with `exclusion` as its filter; `targets` larger than the eligible set selects
    all of it (reported: `eligible_targets`, `capped_at_eligible`). `run_fault_injection` re-applies the filter and
    skips targets already evaluated in this pool (`already_attempted`); a reply already paid for in this pool is
    replayed, never bought again (`replayed`). A spend cap (`SpendCapReached` from the generator) stops new model calls;
    the replies obtained so far are still evaluated and registered, so the pool stays usable and a later run continues
    with the targets the cap skipped. Returns counts, new task ids and cost only (C3); progress and the full supply
    summary stay in the private directory. With `evaluate`, the bundles are screened (`task_screen.screen_registry`)."""
    from .fault_inject import head_line_coverage, run_fault_injection, select_target_methods
    from .supply_common import MAX_MAVEN_PARALLEL, export_tree, resolve_sha
    from .task_screen import screen_registry
    from .tasks import discover_java_toolchain

    private = check_private_dir(private_dir, task_roots=task_roots)
    _private_mkdir(private)
    singles, supply, logs = (_private_mkdir(private / d) for d in (SINGLES_DIR, SUPPLY_DIR, LOGS_DIR))
    work = _private_mkdir(private / "tmp")
    before = set(_registry_latest(singles))
    log_path = logs / "generate.log"

    def progress(msg: str) -> None:
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n")

    excluded = 0

    def counted(t: Any) -> bool:
        nonlocal excluded
        hit = exclusion(t)
        excluded += hit
        return hit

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
        eligible = select_target_methods(head, module=module, seed=seed, limit=10**9, min_lines=min_lines,
                                         max_lines=max_lines, per_file=per_file if per_file is not None else 10**9,
                                         coverage=cov, min_coverage=min_coverage, exclude=counted)
    chosen = eligible[:max(0, targets)]
    replaying = ReplayFirstGenerator(generator, supply / "fault_replies.jsonl")
    res = run_fault_injection(
        replaying, Path(repo), repository=repository, module=module, library_name=library_name, out_root=singles,
        supply_dir=supply, targets=chosen, exclude=exclusion, evaluate=evaluate, executor_model=executor_model,
        toolchain=toolchain, work_root=work, progress=progress, gen_parallel=gen_parallel,
        max_parallel=max_parallel or MAX_MAVEN_PARALLEL,
    )
    sizes = {"targets_requested": targets, "eligible_targets": len(eligible), "selected": len(chosen),
             "capped_at_eligible": targets > len(eligible), "excluded_methods": excluded,
             "already_attempted": len(chosen) - int(res.get("targets") or 0), "replayed": replaying.replayed}
    n_logs = len(list(logs.glob("generate-*.json")))
    _write_json(logs / f"generate-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{n_logs:03d}.json", {**res, **sizes})
    screened = None
    if evaluate and (singles / "registry.jsonl").is_file():
        screened = sum(1 for r in screen_registry(singles) if r.eligible)
    after = _registry_latest(singles)
    keys = ("targets", "generated", "no_reply", "validated", "rejected", "rejected_by_reason", "spent_usd", "stopped",
            "evaluated", "generator_model", "head_sha")
    return {**sizes, **{k: res.get(k) for k in keys}, "new_task_ids": sorted(set(after) - before),
            "pool_validated": len(after), "pool_screen_eligible": screened}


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


def compose_pool(private_dir: Path, *, seed: str = DEFAULT_COMPOSE_SEED, pairs_per_triple: int = PAIRS_PER_TRIPLE,
                 parallel: int = 2, validate: Callable[[Path], CompositionValidationReport] = validate_composed_bundle,
                 task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Build each panel's composites under `COMPOSE_RULE` (C5); returns ids and counts.

    Every primitive is a constituent of at most one composite (and stays a single task). Constituents route through the
    pool's routing manifest (split PROSPECTIVE, `heldout_material`); composites are `learning_eligible: false`. The
    selection is a function of the keyed order and the validation outcomes; rejection details stay in the private
    `logs/compose.jsonl`, and logged outcomes are reused on a re-run."""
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


def verify_pool_archive(manifest_path: Path, archive_path: Path, *, extract_to: Path | None = None,
                        task_roots: Sequence[Path] = ()) -> dict[str, Any]:
    """Check an archive against its pool manifest: SHA-256 always; with `extract_to` (a private evaluation directory,
    refused like a pool directory inside the repository, a git work tree or a stream task root, C2), every row's
    content digest after a safe extraction."""
    from .block_stream import task_content_digest

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    out = {"manifest_ok": sha256_json(body) == manifest.get("manifest_sha256"),
           "archive_ok": _file_sha256(Path(archive_path)) == manifest["archive"]["sha256"]}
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
                         validate: Callable[[Path], CompositionValidationReport] = validate_composed_bundle,
                         addendum_id: str = "lid-eval-dev-composites-v1", created: str | None = None) -> dict[str, Any]:
    """Build `count` DEV 2-fault composites of DEV fault primitives (withheld from every stream) and their addendum.

    Pairs: disjoint from each other and from the existing DEV composites' constituents, of distinct groups, in keyed
    order (HMAC-SHA256(seed, ids)), accepted iff the composer's validation passes (real offline Maven, zero spend).
    Each composite is `learning_eligible: false`, `cg_role: unseen_combination` and carries `ancestry_group_ids`.
    The output set also lists the existing DEV composites, re-validated on temporary copies."""
    from .block_stream import task_content_digest
    from .config import load_config

    cfg = cfg if cfg is not None else load_config()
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
