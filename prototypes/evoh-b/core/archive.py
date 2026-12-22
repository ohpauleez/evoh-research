"""Archive-based evolutionary harness lifecycle, fact screening, strata, and parent selection (evoh-b D-1..D-5, Phase 5).

Enforces:
- D-1 Admission lifecycle: preserve the task-specific tree -> derive a generic candidate with its
  own content identity (`gen:<fingerprint>`), an explicit `derived_from` lineage edge (P19) and a
  `parent_tree_id` edge to the archive parent the task started from -> validate (syntax, dangling
  refs, C9/C10/C11/C12 schemas, D-6 program contracts, P15 hygiene) -> re-execute on the origin DEV
  task (its OWN evidence: outcomes, fitness summary, cost, run ids) -> promote at block end only
  when validated, re-executed, above its own score threshold (never borrows source fitness) AND
  its genericity screen is strict-verified (`genericity_verdict`: the live/injected splitter ran,
  no fix identifier remains in code or prose, no flagged task-fact span was kept or left
  unapplied). An unverified screen goes to `research` with `"genericity unverified: ..."` and only
  an explicit operator review (`restore_from_research(..., genericity_review=...)`) can restore it.
  Derivation (`derive_generic_candidate`) is pure and callable inside a task's tail, so the derived
  tree can be re-executed before block end; registration (`submit_derived_candidate`) never resets
  an existing entry (it records an additional derivation provenance). A re-execution replicate
  without a valid label (None) counts neither as a pass nor as a fail; promotion, standing and the
  posterior use valid replicates only, so too few valid replicates keep an entry non-promotable.
- Statuses: `candidate`, `active`, `research` (stepping stones, restorable within caps), `retired`
  (invalid, evicted twice, or invalidated by an epoch change).
- Decision L (2026-12-14): every `research` entry carries a class (`RESEARCH_CLASSES`: `defect`,
  `screen_unverified`, `below_threshold`, `evicted`; inferred from `status_reason` for older states),
  the genericity screen version its verdict comes from (`GENERICITY_SCREEN_VERSION`, bumped on screen
  changes) and the infrastructure epoch it was judged under. Entries of `[archive] rescreen_classes`
  judged under another screen version are re-screened at commit step 2 (`rescreen_eligible`,
  `rescreen_entry`; at most `rescreen_max_per_commit`, oldest first; the block stream journals the
  screen's model calls): a pass returns the entry to `candidate` (reason `rescreened:<old>→<new>`) and
  the normal promotion rules apply; a fail keeps it in `research`. Nothing is ever deleted. A re-screened
  entry from another epoch is `unvalidated_for_epoch` and needs fresh re-executions before promotion.
- D-2 Genericity & 3-layer screening: keeps reusable domain knowledge and reusable procedure;
  strips task-instance facts into `TaskFact` records (never inherited): (1) explicit tags, (2) a
  Luna splitter that labels spans (unmatched spans are REPORTED), (3) an identifier/constant check
  over ALL text files (stripped from prose; a hit in code rejects the candidate with a reason).
  P15 error rates are measured on a labelled set (`measure_p15_on_author_study`).
- D-3 Provisional strata (`failure_class × component_mix`); a stratum is qualified only after the
  tree is MEASURED to resolve its declared failure class on >= n DEV tasks. Values: stratum-adjusted
  absolute usefulness (per band/type means with documented shrinkage) and incremental value against
  matched H0 base runs. Standing (eviction) combines the tree's own re-execution and application
  evidence in one lower bound. Versioned, seeded softmax+ε parent selection with exact propensities.
- D-4 Credit: parents are credited from the BASE runs that started from them; components only from
  `intervention-supported` evidence.
- D-5 Research champion and operator-promoted daily champion stay separate; daily promotion needs a
  structured gate-evaluation record (replay non-inferiority, planted controls, operator approval)
  bound to the evaluated `tree_id` (and, when supplied, its `config_digest`).
- C9/C12 policy schemas are the ONE kernel schemas (`visibility_control.validate_c9_config`,
  `call_budget.validate_c12_policy`), shared with editor validation and the runtime.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import io
import json
import math
from pathlib import Path
import random
import re
import tokenize
from typing import Any, Callable, Mapping, Sequence

from . import harness_tree as HT
from .call_budget import validate_c12_policy
from .h2_context import assert_tree_has_no_grader_verdicts
from .lang_profiles import DEFAULT_PROFILE, GenericityScreen, LangProfile, load_profile, profile_for_paths
from .programs import validate_program_source
from .records import TaskFact, canonical_json, sha256_text, utc_now_iso
from .verifiers import verify_p8_promotion_integrity, verify_p15_hygiene_screening, verify_p19_lineage_integrity
from .visibility_control import validate_c9_config

MAX_ACTIVE_PER_STRATUM = 3
MAX_ACTIVE_TOTAL = 24
MIN_IDENTIFIER_LEN = 4  # one length threshold for every identifier check (D-2)
DEFAULT_MIN_REEXEC_RUNS = 2
DEFAULT_MIN_REEXEC_SCORE = 0.5
DEFAULT_QUALIFY_TASKS = 2
# Shrinkage strength for stratum (band × task type) means: a stratum mean is pooled toward the
# global mean as (n·mean_s + K·mean_global) / (n + K), so a stratum with few runs barely moves it.
STRATUM_SHRINKAGE_K = 4.0
WILSON_Z = 1.28  # one-sided 80% Wilson bound used for standing, eviction and champions
MAX_EVICTIONS_BEFORE_RETIRE = 2

# Version of the genericity screen (`_screen_tree` + `genericity_verdict` + the profiles' genericity data). BUMP IT
# whenever any of them changes what a screen strips or how it is judged: research entries judged under an older
# version are re-screened automatically (decision L; `[archive] rescreen_classes`). History:
#   gscreen/v1 (2026-12-14): the first versioned screen (tag-marker echoes, tolerant span matching, frontmatter and
#                            trigger-line redaction, the strict verdict). Entries screened earlier are `unversioned`.
#   gscreen/v2 (2026-12-17): files byte-identical to the kernel's seed C11 programs (`seed_program_tree`, the H0p
#                            start tree) are neither sent to the splitter nor screened; edited copies are screened.
#   gscreen/v3 (2026-12-18): program files and the hooks policy (`_delta_screened`) are screened on their delta only:
#                            lines unchanged from the parent tree's version (else the seed's) are not re-screened, and
#                            a hit in a changed line rejects the candidate instead of stripping a line of the file.
#   gscreen/v4 (2026-12-18): the fact splitter also reads a program's changed comments and string literals and the hooks
#                            policy's changed string values, and a span it flags anywhere that survives in a changed
#                            line of a program or hook file rejects the candidate (review fix: such facts got through).
GENERICITY_SCREEN_VERSION = "gscreen/v4"
UNVERSIONED_SCREEN = "gscreen/unversioned"
# Why an entry waits in `research` (decision L): a defect of the screen itself (the splitter or the identifier check
# did not run, a flagged span could not be applied), a screen that ran and left task facts, too little or too weak
# own evidence, or a cap eviction. Only `[archive] rescreen_classes` (default defect, screen_unverified) are
# re-screened automatically; below_threshold and evicted never are.
RESEARCH_CLASSES = ("defect", "screen_unverified", "below_threshold", "evicted")
_SCREEN_DEFECT_MARKERS = ("did not run", "could not be applied", "no verified screening record", "inputs unavailable")


def classify_genericity_problems(problems: Sequence[str]) -> str:
    """`defect` when any problem is a failure of the screen itself, else `screen_unverified`."""
    return "defect" if any(m in str(p) for p in problems for m in _SCREEN_DEFECT_MARKERS) or not problems else "screen_unverified"


def infer_research_class(status_reason: str, genericity_problems: Sequence[str] = ()) -> str:
    """The research class of an entry recorded before classes existed, from its free-text `status_reason`."""
    reason = str(status_reason or "")
    if reason.startswith("evicted"):
        return "evicted"
    if reason.startswith("genericity unverified") or reason.startswith("rescreen"):
        problems = list(genericity_problems) or [reason.split(":", 1)[-1]]
        return classify_genericity_problems(problems)
    return "below_threshold"

_TASK_FACT_MARKER_RE = re.compile(r"<!--\s*/?evoh:task-fact(?:\s+ptr=[^\s>]+)?\s*-->", re.I)


def _without_tag_markers(text: str) -> str:
    """Whitespace-normalized text without `evoh:task-fact` tag markers (live splitters echo them, sometimes cut
    off mid-marker: an unterminated trailing `<!--` is dropped too)."""
    text = _TASK_FACT_MARKER_RE.sub(" ", str(text))
    text = re.sub(r"<!--(?:(?!-->).)*\Z", " ", text, flags=re.S)
    return " ".join(text.split())


_TASK_FACT_TAG_RE = re.compile(
    r"<!--\s*evoh:task-fact(?:\s+ptr=([^\s>]+))?\s*-->(.*?)<!--\s*/evoh:task-fact\s*-->",
    re.S | re.I,
)
# Repository-agnostic commit/issue/task-instance references.
_COMMIT_OR_ISSUE_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:issue|bug|ticket|pr|pull request|merge request|mr)\s*#?\s*\d{1,7}\b", re.I),
    re.compile(r"(?<![\w&])#\d{2,7}\b"),
    re.compile(r"\b(?!(?:UTF|ISO|SHA|RFC|JSR|JEP|JDK|IEEE|ECMA|MD|AES|HTTP|TLS|SSL|ES|X)-)[A-Z][A-Z0-9]{1,9}-\d{1,6}\b"),  # JIRA-style keys
    re.compile(r"\bcommit\s+[0-9a-f]{7,40}\b", re.I),
    re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"),  # bare hex SHA (digit + letter)
    re.compile(r"\b[a-z][a-z0-9_.]*-(?:[a-z]+-)*(?=[0-9a-f]*\d)[0-9a-f]{8,12}\b"),  # task ids like repo-<hash>
    re.compile(r"github\.com/[\w.-]+/[\w.-]+/(?:issues|pull|commit)/\w+", re.I),
)
# References to harness paths inside markdown (backticked).
_REF_PATH_RE = re.compile(r"`((?:skills|scripts|sub_agents|programs)/[A-Za-z0-9_./\-]+)`")
_TEXT_SUFFIXES = (".md", ".txt", ".rst")
_CODE_SUFFIXES = (".py", ".json", ".java", ".sh", ".js", ".ts", ".toml", ".yaml", ".yml")

# The D-2 identifier screen is per language/repository profile (`[genericity]` in policies/profiles/*.toml):
# names too generic to mark a task instance and the patterns that find names. `java-maven` is the default (these
# two names are its screen); a diff without Java sources falls back to the `generic` profile's screen.
_DEFAULT_SCREEN = load_profile(DEFAULT_PROFILE).genericity
_GENERIC_IDENTIFIERS = _DEFAULT_SCREEN.generic_identifiers
_JAVA_DECL_NAME_RES = _DEFAULT_SCREEN.declaration_res
_STRING_CONST_RE = re.compile(r'"((?:[^"\\]|\\.){%d,200})"' % MIN_IDENTIFIER_LEN)
_CAMEL_RE = re.compile(r"\b[A-Za-z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b|\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b")


# ── D-2: Genericity boundary & 3-layer fact screening ────────────────────────────────────────


SplitterFn = Callable[[Mapping[str, str]], Sequence[Mapping[str, str]]]
TASK_FACT_CATEGORIES = frozenset({"task_fact", "task-fact", "task_instance_fact", "task-instance-fact"})
DOMAIN_CATEGORIES = frozenset({"domain_knowledge", "reusable_domain_knowledge", "reusable-domain-knowledge"})
PROCEDURE_CATEGORIES = frozenset({"procedure", "reusable_procedure", "reusable-procedure"})


class FactSplitterError(ValueError):
    """The fact splitter produced no usable answer (e.g. unparseable model output).

    Screening records it as `splitter_ran=False` (genericity unverified) instead of treating the
    failure as "no task facts found".
    """


def normalize_split_category(cat: Any) -> str:
    c = str(cat or "").strip().lower().replace(" ", "_")
    if c in TASK_FACT_CATEGORIES:
        return "task_fact"
    if c in DOMAIN_CATEGORIES:
        return "domain_knowledge"
    if c in PROCEDURE_CATEGORIES:
        return "procedure"
    return "unknown"


_DIFF_PATH_RE = re.compile(r"^(?:\+\+\+|---) (?:[ab]/)?(\S+)|^diff --git a/(\S+) b/(\S+)", re.M)


def patch_screen(patch_text: str, profile: LangProfile | str | None = None) -> GenericityScreen:
    """The identifier screen for a diff: `profile`'s when given; else the profile of the diff's sources (java-maven
    when it changes a Java file, `generic` when it changes only other files); java-maven for a diff naming no file."""
    if profile is not None:
        return (profile if isinstance(profile, LangProfile) else load_profile(profile)).genericity
    paths = {p for m in _DIFF_PATH_RE.finditer(patch_text or "") for p in m.groups() if p and p != "/dev/null"}
    found = profile_for_paths(sorted(paths))
    return found.genericity if found is not None else _DEFAULT_SCREEN


def fix_identifiers_from_patch(patch_text: str, *, min_len: int = MIN_IDENTIFIER_LEN,
                               profile: LangProfile | str | None = None) -> tuple[str, ...]:
    """Class/method/field names and string constants from a fix diff's CHANGED lines (+/-).

    Context lines are ignored. The profile's generic names (for Java: JDK/test-framework names and Java keywords)
    are excluded; camel-case tokens on changed lines are kept as distinctive identifiers. Length >= `min_len`.
    The screen is `patch_screen(patch_text, profile)`.
    """
    screen = patch_screen(patch_text, profile)
    generic, decl_res = screen.generic_identifiers, screen.declaration_res
    skip_prefixes, comment_prefixes = screen.skip_line_prefixes, screen.comment_prefixes
    idents: set[str] = set()
    for raw in (patch_text or "").splitlines():
        if raw.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if not raw.startswith(("+", "-")):
            continue
        line = raw[1:]
        stripped = line.strip()
        if not stripped or (skip_prefixes and stripped.startswith(skip_prefixes)):
            continue
        for m in _STRING_CONST_RE.finditer(line):
            const = m.group(1)
            if len(const.strip()) >= min_len:
                idents.add(const)
        code = _STRING_CONST_RE.sub('""', line)
        if comment_prefixes and stripped.startswith(comment_prefixes):
            names = set(_CAMEL_RE.findall(code))
        else:
            names = set()
            for rx in decl_res:
                names.update(rx.findall(code))
            names.update(_CAMEL_RE.findall(code))
        for n in names:
            # Lower-case single words (`parsed`, `value`) are too generic to mark a task instance.
            distinctive = any(c.isupper() for c in n) or "_" in n or any(c.isdigit() for c in n)
            if len(n) >= min_len and distinctive and n not in generic and not n.isdigit():
                idents.add(n)
    return tuple(sorted(idents))


def _find_commit_or_issue(text: str) -> str | None:
    for rx in _COMMIT_OR_ISSUE_RES:
        m = rx.search(text)
        if m:
            return m.group(0)
    return None


_LIST_MARKER_RE = re.compile(r"^(?:[-*+>]|\d{1,3}[.)]|#{1,6})\s+")
# Inline markdown characters and whitespace a splitter may add or drop when it quotes a span.
_SOFT_CHARS = frozenset("`*_ \t\r\n")
MIN_TOLERANT_SPAN_CHARS = 24


def _soft(text: str) -> str:
    return "".join(ch for ch in text if ch not in _SOFT_CHARS)


def _tidy_redacted(text: str) -> str:
    """Remove the separators and empty markup a removed name leaves behind (`(, , X)` -> `(X)`, ``` `` ``` -> ``)."""
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"`\s*`|\*\*\s*\*\*", "", text)
        text = re.sub(r"\(\s*[,;/]\s*|\(\s+", "(", text)
        text = re.sub(r"\s*[,;/]\s*\)", ")", text)
        text = re.sub(r"\(\s*\)|\[\s*\]", "", text)
        text = re.sub(r",\s*,", ",", text)
        text = re.sub(r"(?<=\S)[ \t]{2,}", " ", text)
        text = re.sub(r"[ \t]+([,.;:)])", r"\1", text)
    return text.rstrip()


@dataclass(frozen=True)
class ScreeningOutcome:
    generic_tree: HT.Tree
    extracted_facts: tuple[TaskFact, ...]
    stripped_spans: tuple[dict[str, str], ...]
    layers_triggered: tuple[str, ...]
    clean_of_fix_identifiers: bool
    unmatched_splitter_spans: tuple[dict[str, str], ...] = ()
    code_identifier_hits: tuple[dict[str, str], ...] = ()  # identifiers found in code files (reject)
    residual_identifiers: tuple[dict[str, str], ...] = ()
    # Genericity evidence (strict activation rule, `genericity_verdict`)
    splitter_ran: bool = False  # the live/injected splitter was called and returned a usable answer
    splitter_error: str | None = None
    flagged_task_fact_spans: int = 0  # non-empty spans the splitter labelled task-instance facts
    kept_flagged_spans: tuple[dict[str, Any], ...] = ()  # flagged spans still present after screening
    identifier_check_ran: bool = False
    fix_identifiers_checked: int = 0
    # Files byte-identical to the kernel's seed C11 programs: operator-authored before any task, so never task facts;
    # they are not screened and enter the generic tree unchanged (`seed_program_files`).
    seed_program_files: tuple[str, ...] = ()
    # Program files and the hooks policy that differ from their seed (`_delta_screened`): screened on their delta
    # against the parent tree's version (else the seed's; a new file whole), never stripped: `{file, base, delta_lines}`.
    # A hit in a changed line rejects the candidate: `protected_delta_hits` for a PROGRAM.md, `code_identifier_hits`
    # (as for every code file) for a program.py or the hooks JSON.
    delta_screened_files: tuple[dict[str, Any], ...] = ()
    protected_delta_hits: tuple[dict[str, str], ...] = ()

    def report(self) -> dict[str, Any]:
        by_layer: dict[str, int] = {}
        for s in self.stripped_spans:
            by_layer[s["layer"]] = by_layer.get(s["layer"], 0) + 1
        rep: dict[str, Any] = {
            "layers_triggered": list(self.layers_triggered),
            "stripped_by_layer": by_layer,
            "stripped_spans": [dict(s) for s in self.stripped_spans],
            "unmatched_splitter_spans": [dict(s) for s in self.unmatched_splitter_spans],
            "code_identifier_hits": [dict(s) for s in self.code_identifier_hits],
            "residual_identifiers": [dict(s) for s in self.residual_identifiers],
            "clean_of_fix_identifiers": self.clean_of_fix_identifiers,
            "task_facts": len(self.extracted_facts),
            "splitter_ran": self.splitter_ran,
            "splitter_error": self.splitter_error,
            "flagged_task_fact_spans": self.flagged_task_fact_spans,
            "kept_flagged_spans": [dict(s) for s in self.kept_flagged_spans],
            "identifier_check_ran": self.identifier_check_ran,
            "fix_identifiers_checked": self.fix_identifiers_checked,
            **({"seed_program_files": list(self.seed_program_files)} if self.seed_program_files else {}),
            **({"delta_screened_files": [dict(s) for s in self.delta_screened_files]} if self.delta_screened_files else {}),
            **({"protected_delta_hits": [dict(s) for s in self.protected_delta_hits]} if self.protected_delta_hits else {}),
            "screen_version": GENERICITY_SCREEN_VERSION,
        }
        verified, problems = genericity_verdict(rep)
        rep["genericity_verified"] = verified
        rep["genericity_problems"] = problems
        return rep


def genericity_verdict(screening: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """Strict genericity rule for ACTIVE parents (operator decision; P15 false-accept 0.15–0.30).

    A derived tree's genericity screen is verified only when ALL hold:
    1. the live/injected fact splitter actually ran (`splitter_ran`);
    2. the identifier check ran and no fix identifier remains, in code or prose;
    3. no span the splitter flagged as a task-instance fact was kept, and every flagged span could
       be applied exactly (an unapplied span cannot be shown to be gone).
    Computed from the raw screening record (missing fields count as unverified), so a candidate
    rebuilt from a staged dict gets the same verdict. Returns `(verified, problems)`.
    """
    problems: list[str] = []
    if screening.get("splitter_ran") is not True:
        err = screening.get("splitter_error")
        problems.append("the fact splitter did not run" + (f" ({err})" if err else ""))
    if screening.get("identifier_check_ran") is not True:
        problems.append("the fix-identifier check did not run")
    code_hits = list(screening.get("code_identifier_hits") or ())
    if code_hits:
        names = sorted({str(h.get("hit")) for h in code_hits if isinstance(h, Mapping)})
        problems.append(f"{len(code_hits)} fix identifier hit(s) remain in code files {names[:5]}")
    residual = list(screening.get("residual_identifiers") or ())
    if residual:
        names = sorted({str(h.get("hit")) for h in residual if isinstance(h, Mapping)})
        problems.append(f"{len(residual)} fix identifier(s) remain in prose {names[:5]}")
    protected = list(screening.get("protected_delta_hits") or ())
    if protected:
        names = sorted({str(h.get("hit")) for h in protected if isinstance(h, Mapping)})
        problems.append(f"{len(protected)} hit(s) in changed lines of program or hook files {names[:5]}")
    kept = list(screening.get("kept_flagged_spans") or ())
    if kept:
        problems.append(f"{len(kept)} span(s) the splitter flagged as task facts were kept")
    unapplied = [u for u in screening.get("unmatched_splitter_spans") or ()
                 if not isinstance(u, Mapping) or str(u.get("text") or "").strip()]
    if unapplied:
        problems.append(f"{len(unapplied)} flagged task-fact span(s) could not be applied exactly")
    return not problems, problems


def _screen_tree(
    source_tree: Mapping[str, str],
    *,
    task_id: str,
    source_fingerprint: str,
    fix_identifiers: Sequence[str],
    fix_constants: Sequence[str],
    reusable_domain_allowlist: Sequence[str],
    splitter_fn: SplitterFn | None,
    layers: frozenset[str] = frozenset({"tags", "splitter", "identifiers"}),
    parent_tree: Mapping[str, str] | None = None,
) -> ScreeningOutcome:
    allow = {a.lower() for a in reusable_domain_allowlist}
    fix_ids = sorted(
        {i for i in list(fix_identifiers) + list(fix_constants) if len(str(i).strip()) >= MIN_IDENTIFIER_LEN and str(i).lower() not in allow},
        key=lambda x: (-len(x), x),
    )

    def _ident_hit(text: str) -> str | None:
        for ident in fix_ids:
            if re.match(r"^\w+$", ident):
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(ident)}(?![A-Za-z0-9_])", text):
                    return ident
            elif ident in text:
                return ident
        return None

    def _redact(line: str, hit: str) -> tuple[str, str | None]:
        """`line` with every fix identifier and commit/issue reference removed; the second value is a hit that
        could not be removed (the line is then dropped)."""
        red, h = line, hit
        for _ in range(50):
            if not h:
                break
            out = (re.sub(rf"(?<![A-Za-z0-9_]){re.escape(h)}(?![A-Za-z0-9_])", "", red) if re.match(r"^\w+$", h)
                   else red.replace(h, ""))
            if out == red:
                break
            red = out
            h = _ident_hit(red) or _find_commit_or_issue(red)
        return _tidy_redacted(red), h

    def _inside_removed_facts(sp_txt: str, text: str) -> bool:
        """The span lies inside task facts layer 1 already removed. Live splitters echo the tag markers, put the
        list marker of a tagged bullet outside the tag, and slip on inline markup when quoting (found live,
        2026-12-10), so a long span is also compared without whitespace and inline markup, provided it is no
        longer in the file at all."""
        core = _LIST_MARKER_RE.sub("", _without_tag_markers(sp_txt))
        if core and any(core in _without_tag_markers(f.fact_text) for f in facts):
            return True
        soft = _soft(core)
        if len(soft) >= MIN_TOLERANT_SPAN_CHARS and soft not in _soft(text) and any(soft in _soft(f.fact_text) for f in facts):
            return True
        inner = [_norm_ws(m.group(2)) for m in _TASK_FACT_TAG_RE.finditer(sp_txt)]
        rest = _TASK_FACT_TAG_RE.sub(" ", sp_txt)
        removed = {_norm_ws(f.fact_text) for f in facts}
        return bool(inner) and re.fullmatch(r"(?:\s|[-*+>#]|\d{1,3}[.)])*", rest) is not None and all(i in removed for i in inner)

    generic: dict[str, str] = {}
    facts: list[TaskFact] = []
    stripped: list[dict[str, str]] = []
    layers_hit: set[str] = set()
    unmatched: list[dict[str, str]] = []
    code_hits: list[dict[str, str]] = []
    seed_files = _seed_program_files(source_tree)
    # Program files and the hooks policy: only the lines not in their base (the parent's version, else the seed's)
    # are screened; a new file is screened whole. A hit rejects the candidate; such a file is never stripped.
    bases = _delta_bases(source_tree, parent_tree, seed_files)
    deltas: dict[str, list[tuple[int, str]]] = {}
    for rel, (_kind, base) in bases.items():
        known = set(base.splitlines()) if base is not None else set()
        deltas[rel] = [(n, ln) for n, ln in enumerate(source_tree[rel].splitlines(), start=1) if base is None or ln not in known]
    protected_hits: list[dict[str, str]] = []

    spans_by_file: dict[str, list[str]] = {}
    flagged: list[tuple[str, str]] = []  # (file, text) of every non-empty task-instance-fact span
    splitter_ran = False
    splitter_error: str | None = None
    if splitter_fn is not None and "splitter" in layers:
        text_files = {k: v for k, v in source_tree.items()
                      if k.endswith(_TEXT_SUFFIXES) and v.strip() and k not in seed_files and k not in bases}
        # Changed lines of program and hook files: a contract's lines; a program's comments and string literals; the
        # hooks policy's string values.
        for k in bases:
            prose = _delta_prose(k, source_tree[k], deltas[k])
            if prose.strip():
                text_files[k] = prose
        raw_spans: Sequence[Any] = ()
        try:
            result = splitter_fn(text_files)
        except FactSplitterError as exc:
            splitter_error = f"{type(exc).__name__}: {exc}"[:500]
        else:
            if isinstance(result, Sequence) and not isinstance(result, (str, bytes)):
                raw_spans, splitter_ran = result, True
            else:
                splitter_error = f"splitter returned {type(result).__name__}, expected a list of spans"
        for sp in raw_spans:
            if not isinstance(sp, Mapping):
                unmatched.append({"file": "", "text": str(sp)[:500], "reason": "malformed span"})
                continue
            cat = normalize_split_category(sp.get("category", "task_fact"))
            f = str(sp.get("file") or "").strip().lstrip("./")
            t = str(sp.get("text") or "")
            if cat != "task_fact":
                continue  # only task-instance facts are stripped; domain knowledge and procedure stay
            if t.strip():
                flagged.append((f, t))
            if not f or not t.strip():
                unmatched.append({"file": f, "text": t[:500], "reason": "empty span" if not t.strip() else "span without a file"})
                continue
            spans_by_file.setdefault(f, []).append(t)
        for f in spans_by_file:
            if f in bases:
                continue  # a span in a changed line of a program or hook file rejects the candidate (below)
            if f not in source_tree or not f.endswith(_TEXT_SUFFIXES):
                reason = "file not in tree" if f not in source_tree else "not a text file (code is never edited)"
                for t in spans_by_file[f]:
                    unmatched.append({"file": f, "text": t[:500], "reason": reason})

    always_on = frozenset(HT.OPENCODE_V2_SURFACE.always_on)
    skill_names = sorted({m.group(1) for rel in source_tree if (m := HT._SKILL_RE.fullmatch(rel))}, key=lambda n: (-len(n), n))
    fact_seq = 0

    def _fact(text: str, ptr: str | None = None) -> None:
        nonlocal fact_seq
        fact_seq += 1
        facts.append(
            TaskFact(
                fact_id=f"fact:{task_id}:{fact_seq:03d}",
                task_id=task_id,
                source_fingerprint=source_fingerprint or "unknown",
                fact_text=text,
                evidence_pointers=(ptr,) if ptr else (),
            )
        )

    for rel, body in sorted(source_tree.items()):
        if rel in seed_files:
            generic[rel] = body
            continue
        if rel in bases:
            # A program file or the hooks policy: screen its changed lines only, keep it whole; a hit rejects. Code and
            # structured files (program.py, the hooks JSON) report hits as code hits, as before (code is never edited).
            delta = deltas[rel]
            delta_text = "\n".join(ln for _n, ln in delta)
            is_text = rel.endswith(_TEXT_SUFFIXES)
            sink = protected_hits if is_text else code_hits
            if is_text and "tags" in layers and (_TASK_FACT_TAG_RE.search(delta_text) or _TASK_FACT_MARKER_RE.search(delta_text)):
                sink.append({"file": rel, "line": "", "hit": "task-fact tag", "text": delta_text.strip()[:200]})
            if "identifiers" in layers:
                for n, ln in delta:
                    hit = _ident_hit(ln) or _find_commit_or_issue(ln)
                    if hit and ln.strip():
                        sink.append({"file": rel, "line": str(n), "hit": hit, "text": ln.strip()[:200]})
            for sp_txt in spans_by_file.get(rel, ()):
                if sp_txt.strip():
                    sink.append({"file": rel, "line": "", "hit": "task fact (splitter)", "text": sp_txt.strip()[:200]})
            generic[rel] = body
            continue
        text = body
        is_text = rel.endswith(_TEXT_SUFFIXES)
        if is_text:
            # Layer 1: explicit task-fact tags
            if "tags" in layers:
                tagged = False
                for m in _TASK_FACT_TAG_RE.finditer(text):
                    layers_hit.add("layer1_tags")
                    tagged = True
                    span = m.group(2).strip()
                    stripped.append({"file": rel, "layer": "layer1_tags", "text": span})
                    _fact(span, m.group(1))
                text = _TASK_FACT_TAG_RE.sub("", text)
                if tagged:  # a tagged bullet leaves its bare list marker behind
                    text = re.sub(r"(?m)^[ \t]*(?:[-*+]|\d{1,3}[.)])[ \t]*$\n?", "", text)
            # Layer 2: splitter spans (task-instance facts only); spans not found are REPORTED.
            for sp_txt in spans_by_file.get(rel, ()):
                if sp_txt in text:
                    layers_hit.add("layer2_splitter")
                    text = text.replace(sp_txt, "")
                    stripped.append({"file": rel, "layer": "layer2_splitter", "text": sp_txt})
                    _fact(sp_txt)
                elif sp_txt.strip() and sp_txt.strip() in text:
                    layers_hit.add("layer2_splitter")
                    text = text.replace(sp_txt.strip(), "")
                    stripped.append({"file": rel, "layer": "layer2_splitter", "text": sp_txt.strip()})
                    _fact(sp_txt.strip())
                elif _inside_removed_facts(sp_txt, text):
                    continue
                else:
                    unmatched.append({"file": rel, "text": sp_txt[:500], "reason": "span text not found exactly"})
            # Layer 3: identifier / constant / commit-issue check on prose lines (stripped). Two kinds of line are
            # redacted instead (the identifiers removed, the line kept), since dropping them invalidates the tree
            # (found live, 2026-12-10): a field of a leading YAML frontmatter block (a skill's `description:`), and
            # an always-on line naming a skill of the tree (its trigger; operator decision 2026-12-10).
            if "identifiers" in layers:
                kept_lines: list[str] = []
                lines = text.splitlines()
                fm_end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), -1) \
                    if lines and lines[0].strip() == "---" else -1
                for i, line in enumerate(lines):
                    hit = _ident_hit(line) or _find_commit_or_issue(line)
                    if not (hit and line.strip()):
                        kept_lines.append(line)
                        continue
                    layers_hit.add("layer3_identifiers")
                    _fact(line.strip())
                    if 0 < i < fm_end and ":" in line:
                        red, h = _redact(line, hit)
                        key, _, val = red.partition(":")
                        val = val.strip()
                        stripped.append({"file": rel, "layer": "layer3_identifiers_redacted", "text": line.strip(), "hit": hit,
                                         "kept_as": f"{key}: {val}" if val and not h else ""})
                        if val and not h:
                            kept_lines.append(f"{key}: {val}")
                        continue
                    if rel in always_on and (named := [n for n in skill_names if n in line]):
                        red, h = _redact(line, hit)
                        if not h and any(n in red for n in named):
                            stripped.append({"file": rel, "layer": "layer3_identifiers_redacted", "text": line.strip(), "hit": hit,
                                             "kept_as": red.strip()})
                            kept_lines.append(red)
                            continue
                    stripped.append({"file": rel, "layer": "layer3_identifiers", "text": line.strip(), "hit": hit})
                text = "\n".join(kept_lines)
        elif "identifiers" in layers:
            # Code and structured files are never edited: a hit rejects the candidate.
            for line_no, line in enumerate(text.splitlines(), start=1):
                hit = _ident_hit(line) or _find_commit_or_issue(line)
                if hit:
                    code_hits.append({"file": rel, "line": str(line_no), "hit": hit, "text": line.strip()[:200]})
        cleaned = re.sub(r"\n{3,}", "\n\n", text).strip() if is_text else text
        if cleaned.strip():
            generic[rel] = (cleaned + "\n") if is_text else cleaned

    residual: list[dict[str, str]] = []
    if "identifiers" in layers:
        for rel, body in generic.items():
            if not rel.endswith(_TEXT_SUFFIXES) or rel in seed_files or rel in bases:
                continue
            hit = _ident_hit(body)
            if hit:
                residual.append({"file": rel, "hit": hit})
    # A flagged task-fact span is KEPT when its (whitespace-normalized) text survives anywhere in the
    # screened tree, whichever file the splitter attributed it to (seed program files predate the task). Of a program
    # or hook file only the changed lines count (its base's lines passed when they entered a tree); a flagged span in a
    # changed line also rejects the candidate, since such a file is never stripped.
    screened_norm = {rel: _norm_ws(_TASK_FACT_TAG_RE.sub("", body)) for rel, body in generic.items()
                     if rel not in seed_files and rel not in bases}
    screened_norm.update({rel: _norm_ws("\n".join(ln for _n, ln in deltas[rel])) for rel in bases})
    kept_flagged: list[dict[str, Any]] = []
    for f, t in flagged:
        nt = _norm_ws(t)
        where = sorted(rel for rel, body in screened_norm.items() if nt and nt in body)
        if where:
            kept_flagged.append({"file": f, "text": t[:500], "kept_in": where})
        for rel in where:
            if rel in bases and rel != f:  # a span attributed to this file is already a hit
                (protected_hits if rel.endswith(_TEXT_SUFFIXES) else code_hits).append(
                    {"file": rel, "line": "", "hit": "task fact (splitter)", "text": t.strip()[:200]})
    return ScreeningOutcome(
        generic_tree=generic,
        extracted_facts=tuple(facts),
        stripped_spans=tuple(stripped),
        layers_triggered=tuple(sorted(layers_hit)),
        clean_of_fix_identifiers=not residual and not code_hits and not protected_hits,
        unmatched_splitter_spans=tuple(unmatched),
        code_identifier_hits=tuple(code_hits),
        residual_identifiers=tuple(residual),
        splitter_ran=splitter_ran,
        splitter_error=splitter_error,
        flagged_task_fact_spans=len(flagged),
        kept_flagged_spans=tuple(kept_flagged),
        identifier_check_ran="identifiers" in layers,
        fix_identifiers_checked=len(fix_ids),
        seed_program_files=tuple(sorted(seed_files)),
        delta_screened_files=tuple({"file": rel, "base": kind, "delta_lines": len(deltas[rel])} for rel, (kind, _b) in sorted(bases.items())),
        protected_delta_hits=tuple(protected_hits),
    )


_JSON_STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _delta_prose(rel: str, body: str, delta: Sequence[tuple[int, str]]) -> str:
    """What the fact splitter reads of the changed lines of a program or hook file: a contract's changed lines; the
    comments and string literals (docstrings included) on a program's changed lines; the string values on the hooks
    policy's changed lines. A program that does not tokenize is read whole on its changed lines."""
    if rel.endswith(_TEXT_SUFFIXES):
        return "\n".join(ln for _n, ln in delta)
    if rel.endswith(".json"):
        return "\n".join(m.group(1) for _n, ln in delta for m in _JSON_STRING_RE.finditer(ln) if m.group(1).strip())
    rows = {n for n, _ln in delta}
    kinds = {tokenize.COMMENT, tokenize.STRING} | {t for t in (getattr(tokenize, "FSTRING_MIDDLE", None),) if t is not None}
    out: list[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(body).readline):
            if tok.type not in kinds:
                continue
            for k, part in enumerate(tok.string.splitlines() or [tok.string]):
                if tok.start[0] + k in rows and part.strip():
                    out.append(part)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return "\n".join(ln for _n, ln in delta)
    return "\n".join(out)


def _delta_screened(rel: str) -> bool:
    """Files screened on their delta (gscreen/v3): C11 program files (`programs/<name>/...`) and the hooks policy."""
    from .c11_hooks import TREE_C11_HOOKS_REL

    return rel.startswith("programs/") or rel == TREE_C11_HOOKS_REL


def _delta_bases(tree: Mapping[str, str], parent_tree: Mapping[str, str] | None,
                 seed_files: frozenset[str]) -> dict[str, tuple[str, str | None]]:
    """For each delta-screened file of `tree` that is not seed-identical: `(base kind, base text)`, the base being the
    same file in the parent tree the editor started from (`parent`), else the seed's version of that path (`seed`),
    else none (`new`: screened whole). Lines of the file that occur in its base passed the screen when they entered a
    tree, so they are not screened again."""
    from .programs import seed_program_tree

    rels = [rel for rel in tree if _delta_screened(rel) and rel not in seed_files]
    if not rels:
        return {}
    try:
        seeds = seed_program_tree()
    except (OSError, KeyError):
        seeds = {}
    out: dict[str, tuple[str, str | None]] = {}
    for rel in rels:
        if parent_tree is not None and isinstance(parent_tree.get(rel), str):
            out[rel] = ("parent", parent_tree[rel])
        elif rel in seeds:
            out[rel] = ("seed", seeds[rel])
        else:
            out[rel] = ("new", None)
    return out


def _seed_program_files(tree: Mapping[str, str]) -> frozenset[str]:
    """Paths of `tree` whose content is byte-identical to the kernel's seed C11 program or seed C11 hooks policy at
    that path (`programs.seed_program_tree`, the H0p start tree). They were authored by the operator before any task,
    so they carry no task facts; an edited copy is screened like any other file. (gscreen/v2 already named
    `seed_program_tree`; the seed hooks policy joined it with Q2a, and no tree screened before held that file.)"""
    from .c11_hooks import TREE_C11_HOOKS_REL

    if not any(rel.startswith("programs/") or rel == TREE_C11_HOOKS_REL for rel in tree):
        return frozenset()
    from .programs import seed_program_tree

    try:
        seeds = seed_program_tree()
    except (OSError, KeyError):
        return frozenset()
    return frozenset(rel for rel, body in tree.items() if seeds.get(rel) == body)


def derive_generic_tree(
    source_tree: HT.Tree,
    *,
    task_id: str,
    source_fingerprint: str = "",
    fix_identifiers: Sequence[str] = (),
    reusable_domain_allowlist: Sequence[str] = (),
    splitter_fn: SplitterFn | None = None,
    fix_constants: Sequence[str] = (),
) -> ScreeningOutcome:
    """Screen a task-specific tree into a generic tree (backward-compatible entry point).

    Three screening layers (D-2): explicit `<!-- evoh:task-fact -->` tags; a splitter returning
    `[{"file", "text", "category"}]` (only task-instance facts are stripped; unmatched spans are
    reported); an identifier/constant/commit-issue check over ALL text files (prose lines are
    stripped; hits in code files are reported in `code_identifier_hits` and reject the candidate).
    """
    return _screen_tree(
        source_tree,
        task_id=task_id,
        source_fingerprint=source_fingerprint,
        fix_identifiers=fix_identifiers,
        fix_constants=fix_constants,
        reusable_domain_allowlist=reusable_domain_allowlist,
        splitter_fn=splitter_fn,
    )


# ── Luna fact splitter (D-2 layer 2) ─────────────────────────────────────────────────────────

FACT_SPLITTER_SYSTEM = (
    "You are a careful annotator. You label spans in agent-harness files; you never rewrite them. "
    "Reply with a single JSON object and nothing else."
)
FACT_SPLITTER_PROMPT = """\
The files below are a harness (instructions, memory, skills) for a coding agent. It was written
after watching attempts at ONE task in repository `{repo}`.

Label spans with exactly one category:
- "task-instance-fact": a fact specific to that one task: the classes, methods, files, lines or call
  sites involved in the bug; which sites are broken or were missed; expected values or messages;
  what the fix is; what earlier attempts did on this task; issue, commit or task identifiers.
- "reusable-domain-knowledge": knowledge about the library, language or domain that holds for other
  tasks (API contracts, semantics, conventions), even when it names a class.
- "reusable-procedure": general procedure (how to build, test, search, verify, scope a change).

Return JSON: {{"spans": [{{"file": "<path>", "text": "<exact substring of that file>",
"category": "task-instance-fact|reusable-domain-knowledge|reusable-procedure"}}, ...]}}.
Each "text" must be copied EXACTLY from the file (whole lines or whole sentences). Only files
ending in .md. Return {{"spans": []}} when there is nothing to label.

{files}
"""


def _parse_spans(text: str) -> list[dict[str, str]]:
    return _parse_spans_checked(text) or []


def _parse_spans_checked(text: str) -> list[dict[str, str]] | None:
    """Spans from a splitter answer, or None when the answer has no JSON object with a `spans` list."""
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.S)
    blob = m.group(1) if m else s
    try:
        obj = json.loads(blob)
    except json.JSONDecodeError:
        a, b = blob.find("{"), blob.rfind("}")
        if a == -1 or b <= a:
            return None
        try:
            obj = json.loads(blob[a : b + 1])
        except json.JSONDecodeError:
            return None
    spans = obj.get("spans") if isinstance(obj, dict) else None
    if not isinstance(spans, list):
        return None
    out: list[dict[str, str]] = []
    for sp in spans:
        if isinstance(sp, dict) and isinstance(sp.get("file"), str) and isinstance(sp.get("text"), str):
            out.append({"file": sp["file"], "text": sp["text"], "category": str(sp.get("category") or "task-instance-fact")})
    return out


def make_model_fact_splitter(model_fn: Callable[[str, str], tuple[str, float]], *, repo: str = "the repository") -> SplitterFn:
    """Fact splitter over any `(system, user) -> (text, cost)` model function.

    An answer without a JSON object holding a `spans` list raises `FactSplitterError`, so screening
    records that the splitter did not run instead of reading the failure as "no task facts".
    """

    def _split(files: Mapping[str, str]) -> list[dict[str, str]]:
        md = {k: v for k, v in sorted(files.items()) if k.endswith(".md") and v.strip()}
        if not md:
            return []
        body = "\n\n".join(f"=== FILE: {k} ===\n{v}" for k, v in md.items())
        text, _cost = model_fn(FACT_SPLITTER_SYSTEM, FACT_SPLITTER_PROMPT.format(repo=repo, files=body))
        spans = _parse_spans_checked(text or "")
        if spans is None:
            raise FactSplitterError(f"unparseable splitter answer ({len(text or '')} chars)")
        return spans

    return _split


def make_luna_fact_splitter(
    *,
    client: Any | None = None,
    model: Any | None = None,
    repo: str = "the repository",
    task_id: str = "fact-split",
    replayed: bool = False,
) -> SplitterFn:
    """Luna `fact_splitter` role (configurable in `evoh.toml`): exact input, `evohNoTools`.

    With a `GatewayClient`, calls `generate_exact`; without one, a costed role session per call
    (`role_model.role_model_fn`).
    """
    from .config import load_config

    ref = model or load_config().role("fact_splitter")
    if client is None:
        from .role_model import role_model_fn

        return make_model_fact_splitter(role_model_fn(ref, "fact_splitter"), repo=repo)

    def _model_fn(system: str, user: str) -> tuple[str, float]:
        res = client.generate_exact(
            role="fact_splitter",
            model=ref,
            system=[system],
            messages=[{"role": "user", "text": user}],
            options={"evohNoTools": True},
            task_id=task_id,
            purpose="fact_split",
            max_output_tokens=16_000,
            replayed=replayed,
        )
        return res.text, float(res.cost or 0.0)

    return make_model_fact_splitter(_model_fn, repo=repo)


# ── D-1 validation ─────────────────────────────────────────────────────────────────────────


def _validate_c9(doc: Mapping[str, Any]) -> list[str]:
    """C9 admission check: the ONE C9 schema (`visibility_control.validate_c9_config`)."""
    return [str(e) for e in validate_c9_config(doc)]


def _validate_c12(doc: Mapping[str, Any]) -> list[str]:
    """C12 admission check: the ONE C12 schema (`call_budget.validate_c12_policy`)."""
    return [str(e) for e in validate_c12_policy(doc)]


def _validate_programs(tree: Mapping[str, str]) -> list[str]:
    prog = {rel: body for rel, body in tree.items() if rel.startswith("programs/")}
    if not prog:
        return []
    from . import programs as _programs

    validator = getattr(_programs, "validate_program_tree", None)
    if validator is not None:
        return [str(e) for e in validator(prog)]
    errs: list[str] = []
    names = sorted({rel.split("/")[1] for rel in prog if rel.count("/") >= 2})
    for name in names:
        for need in ("program.py", "PROGRAM.md"):
            if f"programs/{name}/{need}" not in prog:
                errs.append(f"programs/{name}/ needs {need} (C11 contract)")
        src = prog.get(f"programs/{name}/program.py")
        if src is not None:
            errs.extend(validate_program_source(src, f"programs/{name}/program.py"))
    return errs


def _ref_exists(ref: str, tree: Mapping[str, str]) -> bool:
    ref = ref.rstrip("/")
    if ref in tree:
        return True
    # A directory reference (`skills/<name>`, `programs/<name>`, `sub_agents/<name>`) is satisfied by
    # any file under it.
    return any(p.startswith(ref + "/") for p in tree)


def validate_generic_candidate_tree(
    tree: HT.Tree,
    *,
    surface: HT.SurfaceSpec = HT.EVOH_B_SURFACE,
    allow_subagents: bool = True,
) -> list[str]:
    """D-1 Step 4: validate syntax, dangling references, C9/C10/C11/C12 schemas, and hygiene."""
    errors: list[str] = []
    if not tree:
        return ["derived generic tree is empty"]

    for rel in sorted(tree):
        if not HT.is_allowed_path(surface, rel):
            errors.append(f"disallowed path on generic surface: {rel}")

    base_only = {k: v for k, v in tree.items() if HT.is_allowed_path(HT.OPENCODE_V2_SURFACE, k)}
    if base_only:
        try:
            HT.validate_tree(HT.OPENCODE_V2_SURFACE, base_only, allow_subagents=allow_subagents)
        except ValueError as exc:
            errors.append(str(exc))

    try:
        assert_tree_has_no_grader_verdicts(tree)
    except ValueError as exc:
        errors.append(str(exc))

    # Dangling references (directory references to skills/programs/subagents resolve by prefix).
    for rel, body in sorted(tree.items()):
        if not rel.endswith(".md"):
            continue
        for m in _REF_PATH_RE.finditer(body):
            ref = m.group(1)
            if "<" in ref or "*" in ref:
                continue
            if not _ref_exists(ref, tree):
                errors.append(f"dangling reference `{ref}` in {rel}")

    # C9 / C10 / C12 policy schemas (bounded keys and values; trusted C10 check kinds only)
    for rel, body in sorted(tree.items()):
        if not (rel.startswith("policies/") and rel.endswith(".json")):
            continue
        try:
            doc = json.loads(body)
        except json.JSONDecodeError as exc:
            errors.append(f"{rel} invalid JSON: {exc}")
            continue
        if not isinstance(doc, dict):
            errors.append(f"{rel} must be a JSON object")
            continue
        if rel.endswith("c10_work.json"):
            from .c10_checks import validate_c10_policy

            errors.extend(f"{rel}: {e}" for e in validate_c10_policy(doc))
        elif rel.endswith("c9_coordination.json"):
            errors.extend(f"{rel}: {e}" for e in _validate_c9(doc))
        elif rel.endswith("c12_budget.json"):
            errors.extend(f"{rel}: {e}" for e in _validate_c12(doc))
        elif rel == HT.TREE_C11_HOOKS_REL:
            errors.extend(f"{rel}: {e}" for e in HT.validate_c11_hooks_in_tree(tree))

    # C11 programs (D-6 contract)
    errors.extend(_validate_programs(tree))
    return errors


# ── D-1 derivation (pure, callable inside a task's tail) ─────────────────────────────────────


def strip_harmful_components(
    tree: Mapping[str, str],
    parent_tree: Mapping[str, str],
    harmful_components: Sequence[str],
    *,
    repairs: list[dict[str, Any]] | None = None,
) -> tuple[HT.Tree, list[str]]:
    """Revert every component with negative intervention-supported evidence back to `parent_tree` (D-1/D-4).

    When a component was added (absent from `parent_tree`), its files are removed and every line in the
    remaining Markdown files that references the removed path or skill/program/subagent name is dropped,
    so no trigger or instruction points at it. Inside another file's leading YAML frontmatter the mention is
    redacted instead and the field kept: dropping a `description:` line would invalidate that skill (review,
    2026-12-11). A field that redaction would empty keeps its original text (a mention is not a trigger).
    A C11 hook entry left naming a removed or reverted program that no longer serves its trigger is reverted to
    the parent's entry for that trigger, else dropped (`c11_hooks.repair_hooks_for_programs`); each such repair is
    appended to `repairs` when given.
    Returns `(stripped_tree, stripped_components)` where `stripped_components` lists the components that
    actually changed.
    """
    from .b1_analyzer import component_key

    targets = sorted({component_key(c) for c in harmful_components if str(c).strip()})
    if not targets:
        return dict(tree), []
    out: HT.Tree = dict(tree)
    stripped: list[str] = []
    removed_paths: set[str] = set()
    removed_names: set[str] = set()
    for comp in targets:
        paths = [p for p in sorted(set(out) | set(parent_tree)) if component_key(p) == comp and out.get(p) != parent_tree.get(p)]
        if not paths:
            continue
        for p in paths:
            if p in parent_tree:
                out[p] = parent_tree[p]
            else:
                out.pop(p, None)
                removed_paths.add(p)
        stripped.append(comp)
        if not any(component_key(p) == comp for p in out):
            removed_paths.add(comp)
            parts = comp.split("/")
            if len(parts) >= 2 and parts[0] in ("skills", "programs", "sub_agents"):
                removed_names.add(parts[1])
    if removed_paths or removed_names:
        # A name ends at anything but an identifier character; a period ends it too unless an extension follows
        # ("run after `x`." matches, `x.md` does not).
        name_res = [re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(n)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])") for n in sorted(removed_names)]
        def _removed_ref(r: str) -> bool:
            return r in removed_paths or any(r.startswith(rp + "/") or rp.startswith(r + "/") for rp in removed_paths)

        for rel in list(out):
            if not rel.endswith(".md"):
                continue
            kept_lines: list[str] = []
            changed = False
            lines = out[rel].splitlines()
            fm_end = (next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), -1)
                      if lines and lines[0].strip() == "---" else -1)
            for i, line in enumerate(lines):
                refs = [m.group(1) for m in _REF_PATH_RE.finditer(line)]
                hit_path = any(_removed_ref(r) for r in refs)
                hit_name = any(rx.search(line) for rx in name_res)
                if not (hit_path or hit_name):
                    kept_lines.append(line)
                    continue
                changed = True
                if 0 < i < fm_end and ":" in line:
                    red = line
                    for r in refs:
                        if _removed_ref(r):
                            red = red.replace(f"`{r}`", "").replace(r, "")
                    for rx in name_res:
                        red = rx.sub("", red)
                    key, _, val = red.partition(":")
                    val = _tidy_redacted(val).strip(" ,;")
                    kept_lines.append(f"{key}: {val}" if val else line)
                    continue
            if changed:
                cleaned = "\n".join(kept_lines).strip()
                if cleaned:
                    out[rel] = cleaned + "\n"
                elif rel in parent_tree:
                    out[rel] = parent_tree[rel]
                else:
                    out.pop(rel, None)
    # A program and its hook entries are one component (Q2a): an entry left naming a stripped program goes back to the
    # parent's entry for its trigger, else is dropped, so the stripped tree stays valid (recorded in `repairs`).
    from .c11_hooks import repair_hooks_for_programs

    notes = repair_hooks_for_programs(out, fallback=parent_tree)
    if repairs is not None:
        repairs.extend(notes)
    return out, stripped


def source_tree_id(tree: Mapping[str, str]) -> str:
    return "src:" + HT.tree_fingerprint(dict(tree))[:16]


def generic_tree_id(tree: Mapping[str, str]) -> str:
    return "gen:" + HT.tree_fingerprint(dict(tree))[:16]


@dataclass(frozen=True)
class DerivedCandidate:
    """A derived generic tree with its own identity, ready to re-execute before block end (D-1)."""

    tree_id: str  # gen:<fingerprint>
    derived_from: str  # src:<fingerprint> of the preserved task-specific tree
    source_tree: Mapping[str, str]
    generic_tree: Mapping[str, str]
    task_facts: tuple[TaskFact, ...]
    screening: Mapping[str, Any]
    validation_errors: tuple[str, ...]
    rejection_reasons: tuple[str, ...]
    origin_task_id: str = "unknown"

    @property
    def valid(self) -> bool:
        return not self.validation_errors and not self.rejection_reasons

    @property
    def extracted_facts(self) -> tuple[TaskFact, ...]:  # ScreeningOutcome-compatible name
        return self.task_facts

    @property
    def stripped_spans(self) -> tuple[dict[str, str], ...]:
        return tuple(self.screening.get("stripped_spans") or ())

    @property
    def layers_triggered(self) -> tuple[str, ...]:
        return tuple(self.screening.get("layers_triggered") or ())

    @property
    def clean_of_fix_identifiers(self) -> bool:
        return bool(self.screening.get("clean_of_fix_identifiers", True))

    @property
    def splitter_ran(self) -> bool:
        return self.screening.get("splitter_ran") is True

    @property
    def genericity_verified(self) -> bool:
        """Strict genericity (may become an ACTIVE parent); recomputed from the screening record."""
        return genericity_verdict(self.screening)[0]

    @property
    def genericity_problems(self) -> tuple[str, ...]:
        return tuple(genericity_verdict(self.screening)[1])

    def to_dict(self) -> dict[str, Any]:
        return {
            "tree_id": self.tree_id,
            "derived_from": self.derived_from,
            "origin_task_id": self.origin_task_id,
            "generic_tree": dict(self.generic_tree),
            "task_facts": [f.to_dict() for f in self.task_facts],
            "screening": dict(self.screening),
            "validation_errors": list(self.validation_errors),
            "rejection_reasons": list(self.rejection_reasons),
            "valid": self.valid,
            "genericity_verified": self.genericity_verified,
            "genericity_problems": list(self.genericity_problems),
        }


def derive_generic_candidate(
    source_tree: Mapping[str, str],
    *,
    fix_identifiers: Sequence[str],
    fix_constants: Sequence[str] = (),
    splitter_fn: SplitterFn | None = None,
    surface: HT.SurfaceSpec = HT.EVOH_B_SURFACE,
    task_id: str = "unknown",
    reusable_domain_allowlist: Sequence[str] = (),
    allow_subagents: bool = True,
    parent_tree: Mapping[str, str] | None = None,
) -> DerivedCandidate:
    """Pure D-1/D-2 derivation: screen, re-identify and validate a generic candidate.

    No archive state is read or written, so a task can derive, then re-execute the derived tree as
    its last budgeted step, and register both at block end.

    `parent_tree` is the tree the editor started from: program files and the hooks policy are screened only on the
    lines they do not share with its version of the file (else the seed's); a hit in such a line rejects the
    candidate as a whole (the archive's semantics for code files), and those files are never stripped.
    """
    src_id = source_tree_id(source_tree)
    screened = _screen_tree(
        source_tree,
        task_id=task_id,
        source_fingerprint=src_id,
        fix_identifiers=fix_identifiers,
        fix_constants=fix_constants,
        reusable_domain_allowlist=reusable_domain_allowlist,
        splitter_fn=splitter_fn,
        parent_tree=parent_tree,
    )
    gen = dict(screened.generic_tree)
    gid = generic_tree_id(gen)
    if gid.split(":", 1)[1] == src_id.split(":", 1)[1]:
        # Nothing was stripped: the generic tree still gets its own identity namespace (P19).
        gid = "gen:" + sha256_text(f"generic:{HT.tree_fingerprint(gen)}")[:16]
    val = validate_generic_candidate_tree(gen, surface=surface, allow_subagents=allow_subagents)
    reasons: list[str] = []
    for hit in screened.code_identifier_hits:
        loc = f"{hit['file']}:{hit['line']}" if hit.get("line") else hit["file"]
        what = "a task fact (splitter)" if hit["hit"] == "task fact (splitter)" else f"fix identifier `{hit['hit']}`"
        reasons.append(f"P15 hygiene: {what} in code file {loc} (code is never edited)")
    for hit in screened.residual_identifiers:
        reasons.append(f"P15 hygiene: residual fix identifier `{hit['hit']}` in {hit['file']}")
    for hit in screened.protected_delta_hits:
        where = f"{hit['file']}:{hit['line']}" if hit.get("line") else hit["file"]
        reasons.append(f"P15 hygiene: `{hit['hit']}` in a changed line of {where} (program and hook files are never "
                       "stripped; the change is rejected)")
    return DerivedCandidate(
        tree_id=gid,
        derived_from=src_id,
        source_tree=dict(source_tree),
        generic_tree=gen,
        task_facts=screened.extracted_facts,
        screening=screened.report(),
        validation_errors=tuple(val),
        rejection_reasons=tuple(reasons),
        origin_task_id=task_id,
    )


# ── D-1 / D-3 / D-4: Stratified Archive Lifecycle ────────────────────────────────────────────


def classify_component_mix(tree: HT.Tree) -> str:
    """Compact component-mix descriptor for provisional strata (`failure_class × component_mix`)."""
    tags: list[str] = []
    if any(k in HT.OPENCODE_V2_SURFACE.always_on for k in tree):
        tags.append("always_on")
    if HT.skill_names(tree):
        tags.append("skills")
    if HT.subagent_names(tree):
        tags.append("subagents")
    if any(k.startswith("scripts/") and k.endswith(".py") for k in tree):
        tags.append("scripts")
    if HT.program_names(tree):
        tags.append("programs")
    if any(k.startswith("policies/") for k in tree):
        tags.append("policies")
    return "+".join(tags) if tags else "empty"


def _wilson_lower_bound(successes: float, n: float, z: float = WILSON_Z) -> float:
    """Conservative lower bound (80% one-sided Wilson bound) for parent ranking & eviction."""
    if n <= 0:
        return 0.0
    p = max(0.0, min(1.0, successes / n))
    denom = 1.0 + (z * z) / n
    center = p + (z * z) / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)
    return round(max(0.0, (center - margin) / denom), 4)


def _mean(xs: Sequence[float]) -> float | None:
    return round(sum(xs) / len(xs), 6) if xs else None


def _reexecution_outcome(value: Any, *, clamp: bool = True) -> float | None:
    """A replicate outcome (clamped to [0, 1]), or None when it has no valid label (never 0.0)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(v):
        return None
    return max(0.0, min(1.0, v)) if clamp else v


def _valid_outcomes(values: Sequence[Any] | None, *, clamp: bool = True) -> tuple[list[float], int]:
    """(valid outcomes, number of entries without a valid label)."""
    raw = [_reexecution_outcome(x, clamp=clamp) for x in (values or ())]
    valid = [x for x in raw if x is not None]
    return valid, len(raw) - len(valid)


@dataclass
class ArchiveEntry:
    """One derived generic harness tree in the stratified archive (D-1..D-4)."""

    tree_id: str  # Own content-derived identity, strictly distinct from source_tree_id (P19)
    source_tree_id: str
    origin_task_id: str
    origin_group_id: str
    tree: HT.Tree
    status: str = "candidate"  # "candidate" | "active" | "research" | "retired"
    declared_failure_class: str = "unknown"
    component_mix: str = "empty"
    stratum_qualified: bool = False
    validation_passed: bool = False
    validation_errors: list[str] = field(default_factory=list)
    reexecution_runs: int = 0
    reexecution_passes: int = 0
    reexecution_score: float | None = None  # Own standing on origin DEV task (never borrowed!)
    # D-3 values (legacy aggregate fields kept for readers)
    applications: int = 0
    success_sum: float = 0.0
    matched_h0_deltas: list[float] = field(default_factory=list)
    outcomes_by_band: dict[str, list[float]] = field(default_factory=dict)
    panel_scores: dict[str, float] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)
    promoted_block: str | None = None
    # Lineage and provenance
    derived_from: str = ""
    parent_tree_id: str | None = None
    derivations: list[dict[str, Any]] = field(default_factory=list)
    reexecutions: list[dict[str, Any]] = field(default_factory=list)
    reexecution_fitness: dict[str, Any] = field(default_factory=dict)
    base_outcomes: list[dict[str, Any]] = field(default_factory=list)  # one record per credited task
    resolved_tasks_by_class: dict[str, list[str]] = field(default_factory=dict)  # measured resolution
    eviction_count: int = 0
    status_reason: str = ""
    epoch: str = ""
    task_type: str = "unknown"
    band: str = "unknown"
    # Strict genericity (operator decision): only a verified screen may become an ACTIVE parent at
    # block end; an unverified one waits in `research` for an explicit operator review.
    genericity_verified: bool = False
    genericity_problems: list[str] = field(default_factory=list)
    genericity_review: dict[str, Any] = field(default_factory=dict)
    # Decision L: why a `research` entry waits (`RESEARCH_CLASSES`; `research_class_inferred` for states recorded
    # before classes, classified from `status_reason` on load), the genericity screen version its verdict comes from,
    # the infrastructure epoch the research decision was made under, every re-screen decision, and the epoch whose
    # fresh re-executions a re-screened entry from an older epoch needs before promotion (`unvalidated_for_epoch`).
    research_class: str = ""
    research_class_inferred: bool = False
    research_since: str = ""
    screen_version: str = ""
    judged_epoch: str = ""
    rescreens: list[dict[str, Any]] = field(default_factory=list)
    revalidate_epoch: str = ""

    def __post_init__(self) -> None:
        if not self.derived_from:
            self.derived_from = self.source_tree_id

    @property
    def unvalidated_for_epoch(self) -> bool:
        return bool(self.revalidate_epoch)

    def fresh_reexecution_scores(self, epoch: str) -> list[float]:
        """Valid re-execution outcomes recorded under `epoch`."""
        return [float(x) for r in self.reexecutions if r.get("epoch") == epoch for x in r.get("outcomes", ()) if x is not None]

    @property
    def stratum(self) -> str:
        return f"{self.declared_failure_class}::{self.component_mix}"

    @property
    def absolute_lower_bound(self) -> float:
        """Application-only lower bound (panel when present): the research-champion basis."""
        if self.panel_scores:
            vals = list(self.panel_scores.values())
            return _wilson_lower_bound(sum(vals), len(vals))
        return _wilson_lower_bound(self.success_sum, self.applications)

    @property
    def reexecution_scores(self) -> list[float]:
        """VALID re-execution replicate outcomes (a replicate without a valid label is excluded)."""
        return [float(x) for r in self.reexecutions for x in r.get("outcomes", ()) if x is not None]

    @property
    def reexecution_missing(self) -> int:
        """Re-execution replicates without a valid label (neither a pass nor a fail)."""
        return sum(1 for r in self.reexecutions for x in r.get("outcomes", ()) if x is None)

    @property
    def incremental_value(self) -> float | None:
        if not self.matched_h0_deltas:
            return None
        return round(sum(self.matched_h0_deltas) / len(self.matched_h0_deltas), 4)

    @property
    def posterior_mean(self) -> float:
        # Beta(1, 1) prior over own re-execution plus application outcomes.
        s = self.success_sum + sum(self.reexecution_scores)
        n = self.applications + len(self.reexecution_scores)
        if n > 0:
            return round((1.0 + s) / (2.0 + n), 4)
        return 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "tree_id": self.tree_id,
            "source_tree_id": self.source_tree_id,
            "derived_from": self.derived_from,
            "parent_tree_id": self.parent_tree_id,
            "origin_task_id": self.origin_task_id,
            "origin_group_id": self.origin_group_id,
            "tree": dict(self.tree),
            "status": self.status,
            "status_reason": self.status_reason,
            "declared_failure_class": self.declared_failure_class,
            "component_mix": self.component_mix,
            "stratum_qualified": self.stratum_qualified,
            "validation_passed": self.validation_passed,
            "validation_errors": list(self.validation_errors),
            "reexecution_runs": self.reexecution_runs,
            "reexecution_passes": self.reexecution_passes,
            "reexecution_score": self.reexecution_score,
            "reexecution_missing": self.reexecution_missing,
            "reexecutions": [dict(r) for r in self.reexecutions],
            "reexecution_fitness": dict(self.reexecution_fitness),
            "applications": self.applications,
            "success_sum": self.success_sum,
            "matched_h0_deltas": list(self.matched_h0_deltas),
            "outcomes_by_band": {k: list(v) for k, v in self.outcomes_by_band.items()},
            "panel_scores": dict(self.panel_scores),
            "base_outcomes": [dict(r) for r in self.base_outcomes],
            "resolved_tasks_by_class": {k: list(v) for k, v in self.resolved_tasks_by_class.items()},
            "derivations": [dict(d) for d in self.derivations],
            "eviction_count": self.eviction_count,
            "epoch": self.epoch,
            "task_type": self.task_type,
            "band": self.band,
            "genericity_verified": self.genericity_verified,
            "genericity_problems": list(self.genericity_problems),
            "genericity_review": dict(self.genericity_review),
            "research_class": self.research_class,
            "research_class_inferred": self.research_class_inferred,
            "research_since": self.research_since,
            "screen_version": self.screen_version,
            "judged_epoch": self.judged_epoch,
            "rescreens": [dict(r) for r in self.rescreens],
            "revalidate_epoch": self.revalidate_epoch,
            "unvalidated_for_epoch": self.unvalidated_for_epoch,
            "created_at": self.created_at,
            "promoted_block": self.promoted_block,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ArchiveEntry":
        ent = cls(
            tree_id=str(d["tree_id"]),
            source_tree_id=str(d["source_tree_id"]),
            origin_task_id=str(d["origin_task_id"]),
            origin_group_id=str(d["origin_group_id"]),
            tree=dict(d.get("tree") or {}),
            status=str(d.get("status", "candidate")),
            declared_failure_class=str(d.get("declared_failure_class", "unknown")),
            component_mix=str(d.get("component_mix", "empty")),
            stratum_qualified=bool(d.get("stratum_qualified", False)),
            validation_passed=bool(d.get("validation_passed", False)),
            validation_errors=list(d.get("validation_errors") or ()),
            reexecution_runs=int(d.get("reexecution_runs", 0)),
            reexecution_passes=int(d.get("reexecution_passes", 0)),
            reexecution_score=None if d.get("reexecution_score") is None else float(d["reexecution_score"]),
            applications=int(d.get("applications", 0)),
            success_sum=float(d.get("success_sum", 0.0)),
            matched_h0_deltas=[float(x) for x in (d.get("matched_h0_deltas") or ())],
            outcomes_by_band={k: [float(x) for x in v] for k, v in (d.get("outcomes_by_band") or {}).items()},
            panel_scores={k: float(v) for k, v in (d.get("panel_scores") or {}).items()},
            created_at=str(d.get("created_at") or utc_now_iso()),
            promoted_block=d.get("promoted_block"),
            derived_from=str(d.get("derived_from") or d.get("source_tree_id")),
            parent_tree_id=d.get("parent_tree_id"),
            derivations=[dict(x) for x in (d.get("derivations") or ())],
            reexecutions=[dict(x) for x in (d.get("reexecutions") or ())],
            reexecution_fitness=dict(d.get("reexecution_fitness") or {}),
            base_outcomes=[dict(x) for x in (d.get("base_outcomes") or ())],
            resolved_tasks_by_class={k: list(v) for k, v in (d.get("resolved_tasks_by_class") or {}).items()},
            eviction_count=int(d.get("eviction_count", 0)),
            status_reason=str(d.get("status_reason", "")),
            epoch=str(d.get("epoch", "")),
            task_type=str(d.get("task_type", "unknown")),
            band=str(d.get("band", "unknown")),
            genericity_verified=d.get("genericity_verified") is True,
            genericity_problems=[str(p) for p in (d.get("genericity_problems") or ())],
            genericity_review=dict(d.get("genericity_review") or {}),
            research_class=str(d.get("research_class") or ""),
            research_class_inferred=bool(d.get("research_class_inferred", False)),
            research_since=str(d.get("research_since") or ""),
            screen_version=str(d.get("screen_version") or ""),
            judged_epoch=str(d.get("judged_epoch") or ""),
            rescreens=[dict(x) for x in (d.get("rescreens") or ())],
            revalidate_epoch=str(d.get("revalidate_epoch") or ""),
        )
        if not ent.screen_version:
            # The version of the screen behind the entry's verdict: its creating derivation's screening record.
            first = (ent.derivations[0].get("screening") or {}) if ent.derivations else {}
            ent.screen_version = str(first.get("screen_version") or UNVERSIONED_SCREEN)
        if ent.status == "research" and ent.research_class not in RESEARCH_CLASSES:
            # Recorded before research classes: classified from the free-text reason, flagged as inferred.
            ent.research_class = infer_research_class(ent.status_reason, ent.genericity_problems)
            ent.research_class_inferred = True
            ent.judged_epoch = ent.judged_epoch or ent.epoch
        return ent


@dataclass(frozen=True)
class ParentSelectionDecision:
    """Logged contextual parent-selection choice with explicit propensity (P16)."""

    action: str  # tree_id | "h0" | "h2-faithful"
    tree: HT.Tree
    propensity: float
    start_mode: str
    is_research_champion: bool
    candidates_considered: tuple[str, ...]
    stratum_requested: str
    selection_version: str = ""
    probabilities: Mapping[str, float] = field(default_factory=dict)
    seed: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "propensity": self.propensity,
            "start_mode": self.start_mode,
            "is_research_champion": self.is_research_champion,
            "candidates_considered": list(self.candidates_considered),
            "stratum_requested": self.stratum_requested,
            "parent_selection_version": self.selection_version,
            "probabilities": dict(self.probabilities),
            "seed": self.seed,
        }


# ── D-5 daily champion gate evaluation ───────────────────────────────────────────────────────


def validate_gate_evaluation(rec: Mapping[str, Any]) -> list[str]:
    """Structure of a daily-champion gate evaluation (all fields required, all gates must pass).

    The record is bound to the evaluated harness: `tree_id` (required) names the archive entry the
    gates were run on, and an optional `config_digest` names the evaluated configuration.
    """
    errs: list[str] = []
    if not str(rec.get("gate_evaluation_id") or "").strip():
        errs.append("gate_evaluation_id is required")
    tid = rec.get("tree_id")
    if not isinstance(tid, str) or not tid.strip():
        errs.append("tree_id is required: the archive entry the gates were evaluated on")
    if "config_digest" in rec and rec["config_digest"] is not None:
        cd = rec["config_digest"]
        if not isinstance(cd, str) or not cd.strip():
            errs.append("config_digest, when present, must be a non-empty string")
    ni = rec.get("replay_non_inferiority")
    if not isinstance(ni, Mapping):
        errs.append("replay_non_inferiority must be an object")
    else:
        if not isinstance(ni.get("n_tasks"), int) or isinstance(ni.get("n_tasks"), bool) or ni["n_tasks"] < 1:
            errs.append("replay_non_inferiority.n_tasks must be an integer >= 1")
        for k in ("delta", "margin"):
            if not isinstance(ni.get(k), (int, float)) or isinstance(ni.get(k), bool):
                errs.append(f"replay_non_inferiority.{k} must be a number")
        if ni.get("non_inferior") is not True:
            errs.append("replay_non_inferiority.non_inferior must be true")
        elif isinstance(ni.get("delta"), (int, float)) and isinstance(ni.get("margin"), (int, float)):
            if float(ni["delta"]) < -abs(float(ni["margin"])):
                errs.append("replay_non_inferiority: delta below -margin contradicts non_inferior=true")
    computed_v3 = isinstance(rec.get("computed_gate"), Mapping) and rec["computed_gate"].get("schema") == "evoh.daily_gate/v3"
    pc = rec.get("planted_controls")
    # The v3 gate has no blocking control: its pool qualification is reported, never required
    # (operator decision 2026-12-16); promote-daily verified the record and its receipt.
    if computed_v3 and pc is None:
        pass
    elif not isinstance(pc, Mapping):
        errs.append("planted_controls must be an object")
    else:
        total, passed = pc.get("total"), pc.get("passed")
        if not isinstance(total, int) or isinstance(total, bool) or total < 1:
            errs.append("planted_controls.total must be an integer >= 1")
        if not isinstance(passed, int) or isinstance(passed, bool) or passed < 0:
            errs.append("planted_controls.passed must be a non-negative integer")
        if isinstance(total, int) and isinstance(passed, int) and passed != total:
            errs.append(f"planted_controls: {passed}/{total} passed (all must pass)")
    if not str(rec.get("operator_approval_id") or "").strip():
        errs.append("operator_approval_id is required")
    if "computed_gate" in rec:
        # Written by `evoh archive promote-daily` after it verified a core/gate.py record and its receipt.
        cg = rec["computed_gate"]
        if (not isinstance(cg, Mapping) or cg.get("schema") not in ("evoh.daily_gate/v2", "evoh.daily_gate/v3")
                or not re.fullmatch(r"[0-9a-f]{64}", str(cg.get("record_sha256") or ""))):
            errs.append("computed_gate must name a core/gate.py record digest")
        if rec.get("evidence_level") != "non_inferior":
            errs.append("computed_gate evidence_level must be non_inferior for daily promotion")
    return errs


class HarnessArchive:
    """Stratified archive managing candidate/active/research/retired generic harness trees."""

    def __init__(
        self,
        root: Path,
        *,
        max_per_stratum: int = MAX_ACTIVE_PER_STRATUM,
        max_active_total: int = MAX_ACTIVE_TOTAL,
        min_reexec_runs: int = DEFAULT_MIN_REEXEC_RUNS,
        min_reexec_score: float = DEFAULT_MIN_REEXEC_SCORE,
        qualify_min_tasks: int = DEFAULT_QUALIFY_TASKS,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_per_stratum = max_per_stratum
        self.max_active_total = max_active_total
        self.min_reexec_runs = int(min_reexec_runs)
        self.min_reexec_score = float(min_reexec_score)
        self.qualify_min_tasks = int(qualify_min_tasks)
        self._state_path = self.root / "archive.json"
        self.entries: dict[str, ArchiveEntry] = {}
        self.task_specific_trees: dict[str, HT.Tree] = {}
        self.task_facts: dict[str, list[dict[str, Any]]] = {}
        self.component_credits: dict[str, list[dict[str, Any]]] = {}
        self.research_champion_id: str | None = None
        self.daily_champion_id: str | None = None
        self.daily_promotions: list[dict[str, Any]] = []
        self.gate_evaluations: dict[str, dict[str, Any]] = {}
        self.promoted_blocks: dict[str, dict[str, list[str]]] = {}
        self.parent_selection_state: dict[str, Any] = {}
        self.parent_selection_history: list[dict[str, Any]] = []
        self.h0_outcomes: list[dict[str, Any]] = []
        if self._state_path.is_file():
            self._load()

    def _load(self) -> None:
        raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        self.entries = {k: ArchiveEntry.from_dict(v) for k, v in (raw.get("entries") or {}).items()}
        self.task_specific_trees = {k: dict(v) for k, v in (raw.get("task_specific_trees") or {}).items()}
        self.task_facts = {k: list(v) for k, v in (raw.get("task_facts") or {}).items()}
        self.component_credits = {k: list(v) for k, v in (raw.get("component_credits") or {}).items()}
        self.research_champion_id = raw.get("research_champion_id")
        self.daily_champion_id = raw.get("daily_champion_id")
        self.daily_promotions = list(raw.get("daily_promotions") or ())
        self.gate_evaluations = dict(raw.get("gate_evaluations") or {})
        self.promoted_blocks = dict(raw.get("promoted_blocks") or {})
        self.parent_selection_state = dict(raw.get("parent_selection_state") or {})
        self.parent_selection_history = list(raw.get("parent_selection_history") or ())
        self.h0_outcomes = list(raw.get("h0_outcomes") or ())

    def save(self) -> Path:
        payload = {
            "schema": "evoh-b.archive/v2",
            "entries": {k: v.to_dict() for k, v in sorted(self.entries.items())},
            "task_specific_trees": dict(sorted(self.task_specific_trees.items())),
            "task_facts": dict(sorted(self.task_facts.items())),
            "component_credits": dict(sorted(self.component_credits.items())),
            "research_champion_id": self.research_champion_id,
            "daily_champion_id": self.daily_champion_id,
            "daily_promotions": self.daily_promotions,
            "gate_evaluations": dict(sorted(self.gate_evaluations.items())),
            "promoted_blocks": dict(sorted(self.promoted_blocks.items())),
            "parent_selection_state": self.parent_selection_state,
            "parent_selection_history": self.parent_selection_history,
            "h0_outcomes": self.h0_outcomes,
        }
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self._state_path)
        return self._state_path

    def state_digest(self) -> str:
        return sha256_text(
            canonical_json(
                {
                    "entries": {k: v.to_dict() for k, v in sorted(self.entries.items())},
                    "research_champion_id": self.research_champion_id,
                    "daily_champion_id": self.daily_champion_id,
                }
            )
        )

    # ── D-1 registration ────────────────────────────────────────────────────────────────────

    def submit_derived_candidate(
        self,
        candidate: DerivedCandidate | None = None,
        *,
        source_tree: HT.Tree | None = None,
        origin_task_id: str,
        origin_group_id: str,
        declared_failure_class: str = "unknown",
        fix_identifiers: Sequence[str] = (),
        fix_constants: Sequence[str] = (),
        reusable_domain_allowlist: Sequence[str] = (),
        splitter_fn: SplitterFn | None = None,
        allow_subagents: bool = True,
        parent_tree_id: str | None = None,
        task_type: str = "unknown",
        band: str = "unknown",
        epoch: str = "",
    ) -> tuple[ArchiveEntry, DerivedCandidate]:
        """Register a derived generic candidate (D-1 steps 1–4) without ever resetting an entry.

        Pass a `DerivedCandidate` (derived inside the task tail) or, for compatibility, the source
        tree (derived here). When the generic id already exists, an additional derivation
        provenance is recorded and its status and statistics are kept.

        The entry's strict genericity verdict (`genericity_verdict` over the candidate's screening
        record) comes from the derivation that created it; later derivations record their own
        verdict in `derivations` only.
        """
        if candidate is None:
            if source_tree is None:
                raise ValueError("submit_derived_candidate needs a DerivedCandidate or a source_tree")
            parent = self.entries.get(parent_tree_id) if parent_tree_id else None
            candidate = derive_generic_candidate(
                source_tree,
                fix_identifiers=fix_identifiers,
                fix_constants=fix_constants,
                splitter_fn=splitter_fn,
                task_id=origin_task_id,
                reusable_domain_allowlist=reusable_domain_allowlist,
                allow_subagents=allow_subagents,
                parent_tree=dict(parent.tree) if parent is not None else None,
            )
        src_id = candidate.derived_from
        derived_id = candidate.tree_id
        if derived_id == src_id:
            raise ValueError("P19: derived tree reused the source tree identity")
        g_ok, g_problems = genericity_verdict(candidate.screening)
        self.task_specific_trees[src_id] = dict(candidate.source_tree)
        if candidate.task_facts:
            self.task_facts[src_id] = [f.to_dict() for f in candidate.task_facts]
        provenance = {
            "source_tree_id": src_id,
            "origin_task_id": origin_task_id,
            "origin_group_id": origin_group_id,
            "parent_tree_id": parent_tree_id,
            "declared_failure_class": declared_failure_class,
            "screening": {k: v for k, v in candidate.screening.items() if k not in ("stripped_spans",)},
            "genericity_verified": g_ok,
            "genericity_problems": list(g_problems),
            "at": utc_now_iso(),
        }
        if derived_id in self.entries:
            entry = self.entries[derived_id]
            key = (src_id, origin_task_id)
            if not any((d.get("source_tree_id"), d.get("origin_task_id")) == key for d in entry.derivations):
                entry.derivations.append(provenance)
            self.save()
            return entry, candidate

        errors = list(candidate.validation_errors) + list(candidate.rejection_reasons)
        entry = ArchiveEntry(
            tree_id=derived_id,
            source_tree_id=src_id,
            origin_task_id=origin_task_id,
            origin_group_id=origin_group_id,
            tree=dict(candidate.generic_tree),
            status="candidate",
            status_reason="" if not errors else "invalid at registration (retired at block end)",
            declared_failure_class=declared_failure_class,
            component_mix=classify_component_mix(dict(candidate.generic_tree)),
            stratum_qualified=False,
            validation_passed=not errors,
            validation_errors=errors,
            derived_from=src_id,
            parent_tree_id=parent_tree_id or None,
            derivations=[provenance],
            epoch=epoch,
            task_type=task_type,
            band=band,
            genericity_verified=g_ok,
            genericity_problems=list(g_problems),
            screen_version=str(candidate.screening.get("screen_version") or UNVERSIONED_SCREEN),
        )
        self.entries[derived_id] = entry
        self.save()
        return entry, candidate

    # ── D-1 lineage ─────────────────────────────────────────────────────────────────────────

    def lineage(self, tree_id: str) -> list[dict[str, Any]]:
        """Walk `parent_tree_id` edges from `tree_id` to the root (H0 or an unknown parent).

        Each step reports the entry id, its `derived_from` source tree and its parent; children
        inherit their parent's lineage through this walk.
        """
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur: str | None = tree_id
        while cur and cur not in seen:
            seen.add(cur)
            ent = self.entries.get(cur)
            if ent is None:
                out.append({"tree_id": cur, "kind": "external" if cur not in ("h0", "h2-faithful") else "start"})
                break
            out.append(
                {
                    "tree_id": ent.tree_id,
                    "derived_from": ent.derived_from,
                    "parent_tree_id": ent.parent_tree_id,
                    "origin_task_id": ent.origin_task_id,
                    "status": ent.status,
                }
            )
            cur = ent.parent_tree_id
        return out

    def children(self, tree_id: str) -> list[str]:
        return sorted(e.tree_id for e in self.entries.values() if e.parent_tree_id == tree_id)

    # ── D-1 re-execution ────────────────────────────────────────────────────────────────────

    def record_reexecution(
        self,
        tree_id: str,
        replicate_outcomes: Sequence[bool | float | None],
        *,
        fitness_summary: Mapping[str, Any] | None = None,
        cost_usd: float = 0.0,
        run_ids: Sequence[str] = (),
        reexecution_id: str | None = None,
        epoch: str | None = None,
    ) -> ArchiveEntry:
        """D-1 step 5: the derived tree's OWN re-execution evidence (never the source tree's fitness).

        Outcomes are graded scores in [0, 1] (booleans count as 1/0). A None (or non-numeric /
        non-finite) entry is a replicate WITHOUT a valid label: it is stored as None and counts
        neither as a pass nor as a fail; `reexecution_runs`, `reexecution_passes`,
        `reexecution_score`, standing and the posterior use valid replicates only, and promotion
        needs `min_reexec_runs` valid replicates. Idempotent per re-execution id (default: digest of
        run ids and outcomes), so a replayed commit adds nothing (P20). `epoch` records the infrastructure
        epoch the replicates ran under (fresh evidence for an entry `unvalidated_for_epoch`).
        """
        entry = self.entries[tree_id]
        outs = [_reexecution_outcome(o) for o in replicate_outcomes]
        rid = reexecution_id or "rx:" + sha256_text(canonical_json({"runs": list(run_ids), "outs": outs, "fit": dict(fitness_summary or {})}))[:12]
        if any(r.get("reexecution_id") == rid for r in entry.reexecutions):
            return entry
        valid = [x for x in outs if x is not None]
        entry.reexecutions.append(
            {
                "reexecution_id": rid,
                "outcomes": outs,
                "valid_replicates": len(valid),
                "missing_replicates": len(outs) - len(valid),
                "fitness_summary": dict(fitness_summary or {}),
                "cost_usd": round(float(cost_usd), 6),
                "run_ids": list(run_ids),
                **({"epoch": str(epoch)} if epoch else {}),
                "at": utc_now_iso(),
            }
        )
        all_outs = entry.reexecution_scores
        entry.reexecution_runs = len(all_outs)
        entry.reexecution_passes = sum(1 for x in all_outs if x >= 0.5)
        entry.reexecution_score = round(sum(all_outs) / len(all_outs), 4) if all_outs else None
        if fitness_summary:
            entry.reexecution_fitness = dict(fitness_summary)
        self.save()
        return entry

    # ── values (D-3) ────────────────────────────────────────────────────────────────────────

    def stratum_means(self) -> tuple[float, dict[str, dict[str, float]]]:
        """Global and per-(band, task type) mean base-run outcomes over the whole archive and H0.

        Each stratum mean is shrunk toward the global mean with strength `STRATUM_SHRINKAGE_K`:
        mean_s* = (n_s·mean_s + K·mean_global) / (n_s + K).
        """
        pool: dict[str, list[float]] = {}
        allv: list[float] = []
        for e in self.entries.values():
            for rec in e.base_outcomes:
                key = f"{rec.get('band', 'unknown')}|{rec.get('task_type', 'unknown')}"
                vals = [float(x) for x in rec.get("outcomes", ()) if x is not None]
                pool.setdefault(key, []).extend(vals)
                allv.extend(vals)
        for rec in self.h0_outcomes:
            key = f"{rec.get('band', 'unknown')}|{rec.get('task_type', 'unknown')}"
            vals = [float(x) for x in rec.get("outcomes", ()) if x is not None]
            pool.setdefault(key, []).extend(vals)
            allv.extend(vals)
        g = sum(allv) / len(allv) if allv else 0.5
        out: dict[str, dict[str, float]] = {}
        for key, vals in pool.items():
            n = len(vals)
            if not n:
                continue
            raw = sum(vals) / n
            out[key] = {"n": n, "raw_mean": round(raw, 6), "shrunk_mean": round((n * raw + STRATUM_SHRINKAGE_K * g) / (n + STRATUM_SHRINKAGE_K), 6)}
        return round(g, 6), out

    def _adjusted_application_outcomes(self, entry: ArchiveEntry, means: tuple[float, dict[str, dict[str, float]]] | None = None) -> list[float]:
        g, by = means or self.stratum_means()
        out: list[float] = []
        for rec in entry.base_outcomes:
            key = f"{rec.get('band', 'unknown')}|{rec.get('task_type', 'unknown')}"
            sm = by.get(key, {}).get("shrunk_mean", g)
            for x in rec.get("outcomes", ()):
                if x is None:
                    continue
                out.append(max(0.0, min(1.0, float(x) - sm + g)))
        return out

    def absolute_value(self, tree_id: str) -> dict[str, Any]:
        """Stratum-adjusted absolute usefulness (association; by band and task type)."""
        e = self.entries[tree_id]
        adj = self._adjusted_application_outcomes(e)
        return {
            "n": len(adj),
            "adjusted_mean": _mean(adj),
            "adjusted_lower_bound": _wilson_lower_bound(sum(adj), len(adj)),
            "label": "association",
        }

    def application_lower_bound(self, entry: ArchiveEntry, means: Any = None) -> float:
        if entry.panel_scores:
            vals = list(entry.panel_scores.values())
            return _wilson_lower_bound(sum(vals), len(vals))
        if entry.base_outcomes:
            adj = self._adjusted_application_outcomes(entry, means)
            return _wilson_lower_bound(sum(adj), len(adj))
        return _wilson_lower_bound(entry.success_sum, entry.applications)

    def standing_lower_bound(self, entry: ArchiveEntry, means: Any = None) -> float:
        """Standing used for eviction: ONE Wilson lower bound over the tree's own re-execution
        outcomes pooled with its stratum-adjusted application outcomes.

        A fresh entry with 2/2 re-executions stands at 0.55; an incumbent stands above it only when
        its pooled evidence is at least as strong (it is not protected by having been active).
        """
        reex = entry.reexecution_scores
        if entry.base_outcomes:
            app = self._adjusted_application_outcomes(entry, means)
        else:
            app = [entry.success_sum / entry.applications] * entry.applications if entry.applications else []
        vals = reex + app
        return _wilson_lower_bound(sum(vals), len(vals))

    def incremental_value(self, tree_id: str) -> float | None:
        return self.entries[tree_id].incremental_value

    # ── D-1 promotion & capacity ────────────────────────────────────────────────────────────

    def _mark_research(self, entry: ArchiveEntry, research_class: str, *, since: str, epoch: str | None = None) -> None:
        entry.research_class = research_class
        entry.research_class_inferred = False
        entry.research_since = since
        entry.judged_epoch = str(epoch or entry.epoch or "")

    def _evict(self, victim: ArchiveEntry, reason: str) -> None:
        victim.eviction_count += 1
        if victim.eviction_count >= MAX_EVICTIONS_BEFORE_RETIRE:
            victim.status = "retired"
            victim.status_reason = f"evicted {victim.eviction_count} times ({reason})"
        else:
            victim.status = "research"
            victim.status_reason = f"evicted: {reason}"
            self._mark_research(victim, "evicted", since=f"evicted: {reason}")

    def _enforce_caps(self) -> list[str]:
        evicted: list[str] = []
        means = self.stratum_means()
        by_stratum: dict[str, list[ArchiveEntry]] = {}
        for e in self.active_entries():
            by_stratum.setdefault(e.stratum, []).append(e)
        for stratum, group in sorted(by_stratum.items()):
            while len(group) > self.max_per_stratum:
                victim = min(group, key=lambda e: (self.standing_lower_bound(e, means), e.applications, e.tree_id))
                self._evict(victim, f"stratum cap {self.max_per_stratum} in {stratum}")
                group.remove(victim)
                evicted.append(victim.tree_id)
        active_now = self.active_entries()
        while len(active_now) > self.max_active_total:
            victim = min(active_now, key=lambda e: (self.standing_lower_bound(e, means), e.applications, e.tree_id))
            self._evict(victim, f"global cap {self.max_active_total}")
            active_now.remove(victim)
            evicted.append(victim.tree_id)
        return evicted

    def _promotable(self, entry: ArchiveEntry, min_runs: int, min_score: float) -> tuple[bool, str]:
        if not entry.validation_passed:
            return False, "invalid"
        valid = entry.reexecution_runs
        enough = valid >= min_runs and entry.reexecution_score is not None
        p19 = verify_p19_lineage_integrity(
            source_tree_id=entry.source_tree_id,
            derived_tree_id=entry.tree_id,
            derived_from=entry.derived_from,
            reexecuted_own_fitness=enough,
        )
        if not p19.passed:
            if not enough:
                return False, (f"{p19.detail}: {valid} valid re-execution replicate(s), {min_runs} required "
                               f"({entry.reexecution_missing} without a valid label)")
            return False, p19.detail
        if entry.reexecution_score is None or entry.reexecution_score < min_score:
            return False, f"own re-execution score {entry.reexecution_score} < {min_score}"
        if entry.revalidate_epoch:
            # Re-screened after an infrastructure epoch change: earlier replicates do not count (decision L).
            fresh = entry.fresh_reexecution_scores(entry.revalidate_epoch)
            if len(fresh) < min_runs:
                return False, (f"unvalidated_for_epoch {entry.revalidate_epoch}: {len(fresh)} fresh valid re-execution "
                               f"replicate(s) under this epoch, {min_runs} required")
            if sum(fresh) / len(fresh) < min_score:
                return False, f"unvalidated_for_epoch {entry.revalidate_epoch}: fresh re-execution score {sum(fresh) / len(fresh):.4f} < {min_score}"
        return True, "validated and re-executed"

    def promote_block_candidates(
        self,
        block_id: str,
        *,
        min_reexec_runs: int | None = None,
        min_reexec_score: float | None = None,
        epoch: str | None = None,
    ) -> dict[str, list[str]]:
        """D-1 step 6 at block end: promote ONLY validated, re-executed candidates above their own
        score threshold whose genericity screen is strict-verified (`genericity_verdict`); others go
        to `research` (valid; an unverified screen gets the reason `"genericity unverified: ..."` and
        waits for an explicit operator review, see `restore_from_research`, or an automatic re-screen
        after a screen version change) or `retired` (invalid). Research entries get their class
        (`below_threshold`, or `defect`/`screen_unverified` from the genericity problems) and the epoch
        they were judged under (`epoch`, default the entry's). Caps evict by the re-execution-aware
        standing. Idempotent per block id."""
        if block_id in self.promoted_blocks:
            return dict(self.promoted_blocks[block_id])
        min_runs = self.min_reexec_runs if min_reexec_runs is None else int(min_reexec_runs)
        min_score = self.min_reexec_score if min_reexec_score is None else float(min_reexec_score)
        promoted: list[str] = []
        rejected: list[str] = []
        retired: list[str] = []
        unverified: list[str] = []
        for tid, entry in sorted(self.entries.items()):
            if entry.status != "candidate":
                continue
            ok, why = self._promotable(entry, min_runs, min_score)
            evidence_ok = ok
            if why != "invalid" and not entry.genericity_verified:
                g_why = "genericity unverified: " + "; ".join(entry.genericity_problems or ["no verified screening record"])
                why = g_why if ok else f"{why}; {g_why}"
                ok = False
                unverified.append(tid)
            if entry.status_reason.startswith("rescreened:") and why != "invalid":
                why = f"{why} (after {entry.status_reason})"
            if ok:
                entry.status = "active"
                entry.status_reason = why
                entry.promoted_block = block_id
                entry.research_class = ""
                if entry.revalidate_epoch:
                    entry.epoch, entry.revalidate_epoch = entry.revalidate_epoch, ""
                promoted.append(tid)
            elif why == "invalid":
                entry.status = "retired"
                entry.status_reason = "invalid: " + "; ".join(entry.validation_errors)[:300]
                retired.append(tid)
            else:
                entry.status = "research"
                entry.status_reason = why
                self._mark_research(entry, "below_threshold" if not evidence_ok else classify_genericity_problems(entry.genericity_problems),
                                    since=block_id, epoch=epoch)
                rejected.append(tid)
        evicted = self._enforce_caps()
        self.refresh_research_champion()
        res = {
            "promoted": promoted,
            "rejected_to_research": rejected,
            "genericity_unverified": unverified,
            "retired": retired,
            "evicted_to_research": [t for t in evicted if self.entries[t].status == "research"],
            "evicted_retired": [t for t in evicted if self.entries[t].status == "retired"],
        }
        self.promoted_blocks[block_id] = res
        self.save()
        return res

    def active_entries(self) -> list[ArchiveEntry]:
        return [self.entries[k] for k in sorted(self.entries) if self.entries[k].status == "active"]

    def restore_from_research(
        self,
        tree_id: str,
        *,
        evict_if_needed: bool = False,
        genericity_review: str | None = None,
    ) -> ArchiveEntry:
        """Explicit OPERATOR action: restore a research entry to active, consistently with promotion
        and caps (never called by the stream).

        Refuses invalid / under-re-executed / below-threshold entries (the same rule as promotion)
        and refuses when a cap would be exceeded, unless `evict_if_needed` and the restored entry's
        standing beats the weakest active entry it would displace. An entry whose genericity screen
        is unverified additionally needs `genericity_review` (the operator's review id) unless an
        earlier review is recorded; the review is recorded on the entry (`genericity_review`).
        """
        entry = self.entries[tree_id]
        if entry.status != "research":
            raise ValueError(f"entry {tree_id} has status {entry.status!r}, expected 'research'")
        ok, why = self._promotable(entry, self.min_reexec_runs, self.min_reexec_score)
        if not ok:
            raise ValueError(f"cannot restore {tree_id}: {why}")
        review = str(genericity_review or "").strip()
        if not entry.genericity_verified and not entry.genericity_review and not review:
            raise PermissionError(
                f"cannot restore {tree_id}: genericity unverified ({'; '.join(entry.genericity_problems) or 'no verified screening record'}); "
                f"an explicit operator genericity review is required (genericity_review=<review id>)"
            )
        means = self.stratum_means()
        same = [e for e in self.active_entries() if e.stratum == entry.stratum]
        active = self.active_entries()
        blockers: list[list[ArchiveEntry]] = []
        if len(same) >= self.max_per_stratum:
            blockers.append(same)
        if len(active) >= self.max_active_total:
            blockers.append(active)
        for group in blockers:
            if not evict_if_needed:
                raise ValueError(f"cannot restore {tree_id}: cap reached ({len(group)} active)")
            victim = min(group, key=lambda e: (self.standing_lower_bound(e, means), e.applications, e.tree_id))
            if self.standing_lower_bound(victim, means) >= self.standing_lower_bound(entry, means):
                raise ValueError(f"cannot restore {tree_id}: weakest active entry {victim.tree_id} stands higher")
            if victim.status == "active":
                self._evict(victim, f"displaced by restore of {tree_id}")
        entry.status = "active"
        entry.status_reason = "restored from research"
        entry.research_class = ""
        if not entry.genericity_verified and review:
            entry.genericity_review = {"review_id": review, "at": utc_now_iso(), "problems": list(entry.genericity_problems)}
            entry.status_reason = f"restored from research after operator genericity review {review}"
        self.refresh_research_champion()
        self.save()
        return entry

    # ── decision L: re-screening `research` entries ─────────────────────────────────────────

    def rescreen_eligible(self, *, classes: Sequence[str] = ("defect", "screen_unverified"),
                          screen_version: str = GENERICITY_SCREEN_VERSION) -> list[ArchiveEntry]:
        """Research entries an automatic re-screen may take, oldest first: class in `classes` (never `below_threshold`
        or `evicted`) and judged under another screen version."""
        allowed = set(classes) - {"below_threshold", "evicted"}
        elig = [e for e in self.entries.values()
                if e.status == "research" and e.research_class in allowed and (e.screen_version or UNVERSIONED_SCREEN) != screen_version]
        return sorted(elig, key=lambda e: (e.created_at, e.tree_id))

    def rescreen_entry(
        self,
        tree_id: str,
        *,
        fix_identifiers: Sequence[str] | None,
        splitter_fn: SplitterFn | None,
        at: str,
        epoch: str = "",
        inputs_error: str | None = None,
        screen_version: str = GENERICITY_SCREEN_VERSION,
    ) -> dict[str, Any]:
        """Re-screen one `research` entry with the current genericity screen and record the decision (never deletes).

        The screen runs on the entry's OWN tree (the tree its re-execution evidence belongs to) with the fix
        identifiers of its origin task. It passes when the strict verdict holds AND the screen leaves the tree as it
        is (nothing stripped or redacted); then the entry goes back to `candidate` with the reason
        `rescreened:<old>→<new>` and the normal promotion rules apply. An entry from another infrastructure epoch
        (`epoch` differs from its own) is flagged `unvalidated_for_epoch`: promotion then needs fresh re-executions
        under `epoch`. A failing re-screen keeps the entry in `research` with the reason, class and screen version
        updated. `inputs_error` (e.g. the origin task's bundle is not available) fails it without running the screen.
        """
        entry = self.entries[tree_id]
        if entry.status != "research":
            raise ValueError(f"entry {tree_id} has status {entry.status!r}, expected 'research'")
        old = entry.screen_version or UNVERSIONED_SCREEN
        decision: dict[str, Any] = {
            "tree_id": tree_id, "at": at, "from_version": old, "to_version": screen_version, "epoch": epoch,
            "class_before": entry.research_class, "class_inferred_before": entry.research_class_inferred,
            "reason_before": entry.status_reason,
        }
        if inputs_error is not None or fix_identifiers is None:
            problems = [f"re-screen inputs unavailable: {inputs_error or 'no fix identifiers'}"]
            decision.update(passed=False, problems=problems, splitter_ran=False, stripped=[])
        else:
            screened = _screen_tree(entry.tree, task_id=entry.origin_task_id, source_fingerprint=entry.source_tree_id,
                                    fix_identifiers=fix_identifiers, fix_constants=(), reusable_domain_allowlist=(),
                                    splitter_fn=splitter_fn)
            rep = screened.report()
            verified, problems = genericity_verdict(rep)
            same = {k: _norm_ws(v) for k, v in screened.generic_tree.items()} == {k: _norm_ws(v) for k, v in entry.tree.items()}
            if verified and (screened.stripped_spans or not same):
                problems = [f"the current screen changes the tree ({len(screened.stripped_spans)} span(s) stripped or redacted); "
                            "the changed tree has no re-execution evidence"]
            decision.update(passed=verified and not screened.stripped_spans and same, problems=list(problems),
                            splitter_ran=screened.splitter_ran, fix_identifiers_checked=screened.fix_identifiers_checked,
                            stripped=[{k: str(v)[:160] for k, v in s.items()} for s in screened.stripped_spans][:10])
        entry.screen_version = screen_version
        if decision["passed"]:
            entry.status = "candidate"
            entry.status_reason = f"rescreened:{old}→{screen_version}"
            entry.genericity_verified, entry.genericity_problems = True, []
            entry.research_class, entry.research_class_inferred = "", False
            if epoch and entry.epoch and entry.epoch != epoch:
                entry.revalidate_epoch = epoch
                decision["unvalidated_for_epoch"] = epoch
        else:
            entry.genericity_verified, entry.genericity_problems = False, list(decision["problems"])
            entry.status_reason = f"rescreen {old}→{screen_version} failed: " + "; ".join(decision["problems"])
            self._mark_research(entry, classify_genericity_problems(decision["problems"]), since=entry.research_since or at, epoch=epoch)
        decision["class_after"] = entry.research_class
        decision["status_after"] = entry.status
        entry.rescreens.append(dict(decision))
        self.save()
        return decision

    def invalidate_epoch(self, epoch: str, *, reason: str = "infrastructure epoch changed") -> list[str]:
        """Retire every non-retired entry re-executed under `epoch` (an infrastructure change)."""
        retired: list[str] = []
        for e in self.entries.values():
            if e.epoch == epoch and e.status != "retired":
                e.status = "retired"
                e.status_reason = f"epoch {epoch} invalidated: {reason}"
                retired.append(e.tree_id)
        if retired:
            self.refresh_research_champion()
            self.save()
        return sorted(retired)

    # ── D-4 credit ──────────────────────────────────────────────────────────────────────────

    def record_h0_outcomes(self, *, task_id: str, outcomes: Sequence[float | None], band: str = "unknown", task_type: str = "unknown",
                           op_key: str | None = None, epoch: str | None = None, start_tree: str | None = None) -> None:
        """H0 base runs (reference population for stratum means and incremental value).

        Runs without a valid label (None) are excluded and counted (`missing`), never scored 0. Idempotent
        per `op_key` (the task id unless the stream namespaces its operations): a continued stream that
        re-runs a source stream's task adds a new record instead of being mistaken for a replay.
        `start_tree` labels a cold start other than the empty H0 (`"h0p"`, the seed-program tree); the record of
        an H0 start is unchanged.
        """
        key = op_key or task_id
        if any(r.get("op_key", r.get("task_id")) == key for r in self.h0_outcomes):
            return
        valid, missing = _valid_outcomes(outcomes, clamp=False)
        rec: dict[str, Any] = {"task_id": task_id, "outcomes": valid, "band": band, "task_type": task_type}
        if key != task_id:
            rec["op_key"] = key
        if epoch:
            rec["epoch"] = epoch
        if start_tree and start_tree != "h0":
            rec["start_tree"] = start_tree
        if missing:
            rec["missing"] = missing
        self.h0_outcomes.append(rec)
        self.save()

    def credit_parent_outcome(
        self,
        parent_id: str,
        *,
        base_run_outcomes: Sequence[float | None] | None = None,
        band: str = "unknown",
        task_type: str = "unknown",
        matched_h0_outcomes: Sequence[float | None] | None = None,
        task_id: str | None = None,
        measured_failure_class: str | None = None,
        op_key: str | None = None,
        epoch: str | None = None,
        # Backward-compatible inputs (final selected outcome; declared class echoed back)
        outcome_score: float | None = None,
        matched_h0_score: float | None = None,
        resolved_failure_class: str | None = None,
    ) -> bool:
        """D-4: credit a parent from the BASE runs that started from it (stratum-adjusted association).

        - `base_run_outcomes`: graded hidden outcomes of the task's base runs started from the parent.
        - `matched_h0_outcomes`: H0 base runs on the same task (incremental value = mean difference).
        - `measured_failure_class`: the failure class of the task as measured on that task (task
          supply metadata). The tree is counted as RESOLVING it only when the base runs pass
          (mean >= 0.5); `stratum_qualified` needs this on >= `qualify_min_tasks` distinct DEV tasks.
        - Idempotent per (parent, `op_key`), the task id unless the stream namespaces its operations (P20; a
          continued stream's repeat of a source task is new evidence, not a replay).
        - Runs without a valid label (None) are excluded and counted (`missing`), never scored 0;
          with no valid base outcome nothing is credited.
        Compatibility: `outcome_score` (a final selected outcome) is accepted as a single base
        outcome and flagged `basis="selected_outcome_compat"`; `resolved_failure_class` is treated
        as the measured class.
        """
        if parent_id not in self.entries:
            return False
        e = self.entries[parent_id]
        basis = "base_runs"
        if base_run_outcomes is None:
            if outcome_score is None:
                raise ValueError("credit_parent_outcome needs base_run_outcomes")
            base_run_outcomes = [float(outcome_score)]
            basis = "selected_outcome_compat"
        if matched_h0_outcomes is None and matched_h0_score is not None:
            matched_h0_outcomes = [float(matched_h0_score)]
        if measured_failure_class is None and resolved_failure_class is not None:
            measured_failure_class = resolved_failure_class
        key = task_id if task_id is not None else f"anon:{len(e.base_outcomes)}"
        dedup = op_key or key
        if any(r.get("op_key", r.get("task_id")) == dedup for r in e.base_outcomes):
            return False
        outs, missing = _valid_outcomes(base_run_outcomes)
        if not outs:
            return False
        rec: dict[str, Any] = {"task_id": key, "outcomes": outs, "band": band, "task_type": task_type, "basis": basis}
        if dedup != key:
            rec["op_key"] = dedup
        if epoch:
            rec["epoch"] = epoch
        if missing:
            rec["missing"] = missing
        mean_b = sum(outs) / len(outs)
        h0, _h0_missing = _valid_outcomes(matched_h0_outcomes, clamp=False)
        if h0:
            rec["matched_h0"] = h0
            e.matched_h0_deltas.append(round(mean_b - sum(h0) / len(h0), 4))
        if measured_failure_class:
            rec["measured_failure_class"] = measured_failure_class
            if measured_failure_class == e.declared_failure_class and mean_b >= 0.5:
                tasks = e.resolved_tasks_by_class.setdefault(measured_failure_class, [])
                if key not in tasks:
                    tasks.append(key)
        e.base_outcomes.append(rec)
        e.applications += len(outs)
        e.success_sum = round(e.success_sum + sum(outs), 4)
        e.outcomes_by_band.setdefault(band, []).extend(outs)
        e.stratum_qualified = len(e.resolved_tasks_by_class.get(e.declared_failure_class, [])) >= self.qualify_min_tasks
        self.refresh_research_champion()
        self.save()
        return True

    def credit_component(
        self,
        component_path: str,
        *,
        task_id: str,
        evidence_label: str,
        graded_diff: float,
        detail: Mapping[str, Any] = (),  # type: ignore[assignment]
    ) -> bool:
        """D-4: components are credited ONLY from `intervention-supported` evidence."""
        if evidence_label != "intervention-supported":
            return False
        self.component_credits.setdefault(component_path, []).append(
            {
                "task_id": task_id,
                "label": evidence_label,
                "graded_diff": round(float(graded_diff), 4),
                "detail": dict(detail) if isinstance(detail, Mapping) else {},
                "at": utc_now_iso(),
            }
        )
        self.save()
        return True

    # ── D-3 champions ───────────────────────────────────────────────────────────────────────

    def refresh_research_champion(self, *, min_applications: int = 2) -> str | None:
        """D-3: research champion = best application lower bound over >= n DEV applications (or panel)."""
        eligible = [e for e in self.active_entries() if e.applications >= min_applications or bool(e.panel_scores)]
        if not eligible:
            self.research_champion_id = None
            return None
        means = self.stratum_means()
        best = max(
            eligible,
            key=lambda e: (self.application_lower_bound(e, means), e.incremental_value or -1.0, e.applications, e.tree_id),
        )
        self.research_champion_id = best.tree_id
        return best.tree_id

    def record_gate_evaluation(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Register a structured daily-champion gate evaluation (validated and bound to its tree).

        Refuses a record for a tree that is not in the archive, and a record whose id is already
        registered with different content (evidence is never silently replaced); registering the
        identical record again is a no-op.
        """
        errs = validate_gate_evaluation(record)
        if errs:
            raise PermissionError(f"P8: invalid gate evaluation: {errs}")
        rec = dict(record)
        if rec["tree_id"] not in self.entries:
            raise PermissionError(f"P8: gate evaluation {rec['gate_evaluation_id']!r} names tree {rec['tree_id']!r}, "
                                  f"which is not in the archive")
        gid = str(rec["gate_evaluation_id"])
        prior = self.gate_evaluations.get(gid)
        if prior is not None and canonical_json(prior) != canonical_json(rec):
            raise PermissionError(f"P8: gate evaluation {gid!r} is already recorded with different evidence")
        self.gate_evaluations[gid] = rec
        self.save()
        return rec

    def promote_daily_champion(
        self,
        tree_id: str,
        *,
        gate_evidence_id: str | None = None,
        operator_approved: bool = False,
        gate_evaluation: Mapping[str, Any] | None = None,
        config_digest: str | None = None,
    ) -> dict[str, Any]:
        """D-3/D-5 / P8: explicit operator-approved daily champion promotion (NEVER automatic).

        Requires a structured gate evaluation (`gate_evaluation`, or one registered earlier with
        `record_gate_evaluation` and referenced by `gate_evidence_id`) with replay non-inferiority,
        all planted controls passed and an operator approval id, plus `operator_approved=True`.
        The gate evaluation must name THIS `tree_id`; when the caller supplies `config_digest`, the
        record must carry the same digest. The research champion is never promoted implicitly.
        """
        if tree_id not in self.entries or self.entries[tree_id].status != "active":
            raise ValueError(f"daily champion {tree_id!r} must be an active archive entry")
        gate = dict(gate_evaluation) if gate_evaluation is not None else self.gate_evaluations.get(str(gate_evidence_id or ""))
        rec = {
            "tree_id": tree_id,
            "gate_evidence_id": (gate or {}).get("gate_evaluation_id") or gate_evidence_id,
            "operator_approved": bool(operator_approved),
            "promoted_at": utc_now_iso(),
        }
        p8 = verify_p8_promotion_integrity([rec])
        if not p8.passed:
            raise PermissionError(f"P8 violation: {p8.detail}")
        if gate is None:
            raise PermissionError("P8 violation: daily promotion requires a structured gate evaluation record")
        errs = validate_gate_evaluation(gate)
        if errs:
            raise PermissionError(f"P8 violation: invalid gate evaluation: {errs}")
        gid = str(gate["gate_evaluation_id"])
        if gate["tree_id"] != tree_id:
            raise PermissionError(f"P8 violation: gate evaluation {gid!r} was run on tree {gate['tree_id']!r}, not {tree_id!r}")
        if config_digest is not None and gate.get("config_digest") != config_digest:
            raise PermissionError(f"P8 violation: gate evaluation {gid!r} has config digest {gate.get('config_digest')!r}, "
                                  f"not the supplied {config_digest!r}")
        prior = self.gate_evaluations.get(gid)
        if prior is not None and canonical_json(prior) != canonical_json(gate):
            raise PermissionError(f"P8 violation: gate evaluation {gid!r} differs from the recorded evidence with that id")
        rec["gate_evaluation"] = gate
        rec["operator_approval_id"] = gate["operator_approval_id"]
        rec["config_digest"] = gate.get("config_digest")
        self.gate_evaluations.setdefault(gid, gate)
        self.daily_champion_id = tree_id
        self.daily_promotions.append(rec)
        self.save()
        return rec

    # ── D-3 parent selection (versioned, seeded, exact propensities) ─────────────────────────

    NEGATIVE_COMPONENT_WEIGHT: float = 0.25
    MAX_NEGATIVE_COMPONENT_PENALTY: float = 0.50

    def negative_component_penalty(self, entry: ArchiveEntry) -> float:
        """Bounded selection penalty for active parents carrying components with net negative
        intervention-supported credit (D-4). Only `intervention-supported` rows contribute."""
        if not self.component_credits or not entry.tree:
            return 0.0
        from .b1_analyzer import component_key

        comps = sorted({component_key(p) for p in entry.tree})
        penalty = 0.0
        for comp in comps:
            content_hash = HT.component_content_hash(entry.tree, comp)
            rows = [r for r in self.component_credits.get(comp, ())
                    if r.get("label") == "intervention-supported"
                    and (r.get("detail") or {}).get("after_component_hash") == content_hash]
            if not rows:
                continue
            mean_diff = sum(float(r.get("graded_diff") or 0.0) for r in rows) / len(rows)
            if mean_diff < 0.0:
                penalty += self.NEGATIVE_COMPONENT_WEIGHT * abs(mean_diff)
        return round(min(self.MAX_NEGATIVE_COMPONENT_PENALTY, penalty), 6)

    def _selection_scores(self, pool: Sequence[ArchiveEntry]) -> dict[str, float]:
        means = self.stratum_means()
        return {
            e.tree_id: round(
                self.standing_lower_bound(e, means)
                + 0.25 * (e.incremental_value or 0.0)
                - self.negative_component_penalty(e),
                6,
            )
            for e in pool
        }

    def _selection_model(self, active: Sequence[ArchiveEntry]) -> dict[str, Any]:
        scores = self._selection_scores(active)
        body = {"scores": dict(sorted(scores.items())), "champion": self.research_champion_id}
        return {"version": "ps:" + sha256_text(canonical_json(body))[:12], **body}

    @property
    def parent_selection_version(self) -> str:
        """Content version of the value state parent selection uses (frozen at the last refit)."""
        st = self.parent_selection_state
        if st.get("version"):
            return str(st["version"])
        return self._selection_model(self.active_entries())["version"]

    def refit_parent_selection(self, block_id: str) -> str:
        """Block-end refit hook: freeze the value state used for parent selection in the next block."""
        model = self._selection_model(self.active_entries())
        model["block_id"] = block_id
        if self.parent_selection_state.get("version") != model["version"] or self.parent_selection_state.get("block_id") != block_id:
            self.parent_selection_state = model
            self.parent_selection_history.append({"block_id": block_id, "version": model["version"]})
            self.save()
        return model["version"]

    def select_parent(
        self,
        *,
        start_mode: str = "parent",
        failure_class: str = "unknown",
        epsilon: float = 0.15,
        champion_prob: float = 0.25,
        temperature: float = 0.25,
        seed: int | None = None,
    ) -> ParentSelectionDecision:
        """D-3 contextual parent selection: softmax over frozen stratum-adjusted values, exploration
        floor ε, research champion with probability p; exact mixture propensities; deterministic
        for a given seed and selection version."""
        if start_mode in ("h0", "h2-faithful"):
            return ParentSelectionDecision(start_mode, {}, 1.0, start_mode, False, (), failure_class, self.parent_selection_version, {start_mode: 1.0}, seed)

        active = self.active_entries()
        if not active:
            return ParentSelectionDecision("h0", {}, 1.0, start_mode, False, (), failure_class, self.parent_selection_version, {"h0": 1.0}, seed)

        state = self.parent_selection_state
        frozen_scores: Mapping[str, float] = state.get("scores") or {}
        use_frozen = bool(frozen_scores) and all(e.tree_id in frozen_scores for e in active)
        champion = state.get("champion") if use_frozen else self.research_champion_id
        version = str(state.get("version")) if use_frozen else self._selection_model(active)["version"]

        if start_mode == "research-champion":
            cid = champion if champion in self.entries and self.entries[champion].status == "active" else active[0].tree_id
            ent = self.entries[cid]
            return ParentSelectionDecision(cid, dict(ent.tree), 1.0, start_mode, cid == self.research_champion_id,
                                           tuple(e.tree_id for e in active), failure_class, version, {cid: 1.0}, seed)

        matching = [e for e in active if e.declared_failure_class == failure_class] if failure_class != "unknown" else []
        pool = matching if matching else active
        n = len(pool)
        scores_map = dict(frozen_scores) if use_frozen else self._selection_scores(pool)
        champ_in_pool = champion if any(e.tree_id == champion for e in pool) else None
        p_champ_eff = champion_prob if champ_in_pool is not None else 0.0

        # P(i) = (1 - p_champ) * ((1 - eps) * softmax_i + eps / n) + p_champ * 1[i == champion]
        scores = [float(scores_map[e.tree_id]) for e in pool]
        max_s = max(scores)
        exps = [math.exp((s - max_s) / max(temperature, 1e-4)) for s in scores]
        sum_e = sum(exps) or 1.0
        probs: list[float] = []
        for e, ex in zip(pool, exps):
            base_p = (1.0 - epsilon) * (ex / sum_e) + epsilon / n
            probs.append((1.0 - p_champ_eff) * base_p + (p_champ_eff if e.tree_id == champ_in_pool else 0.0))
        total = sum(probs)
        probs = [p / total for p in probs]

        rng = random.Random(seed)
        r = rng.random()
        cum = 0.0
        chosen_idx = n - 1
        for idx, p in enumerate(probs):
            cum += p
            if r <= cum:
                chosen_idx = idx
                break
        chosen = pool[chosen_idx]
        return ParentSelectionDecision(
            action=chosen.tree_id,
            tree=dict(chosen.tree),
            propensity=probs[chosen_idx],
            start_mode=start_mode,
            is_research_champion=(chosen.tree_id == self.research_champion_id),
            candidates_considered=tuple(e.tree_id for e in pool),
            stratum_requested=failure_class,
            selection_version=version,
            probabilities={e.tree_id: p for e, p in zip(pool, probs)},
            seed=seed,
        )


# ── P15 measurement on a labelled set ────────────────────────────────────────────────────────


def measure_p15_error_rates(
    labelled_items: Sequence[Mapping[str, Any]],
    *,
    splitter_fn: SplitterFn | None = None,
    layers: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Measure P15 false-accept (task-fact leaked) and false-reject (domain/procedure over-stripped) rates.

    `layers` restricts the screening layers (`tags`, `splitter`, `identifiers`; default all).

    Each item in `labelled_items` has:
    - `text`: text snippet;
    - `label`: `"task_fact"` | `"domain_knowledge"` | `"procedure"`;
    - `fix_identifiers`: optional list of task fix identifiers;
    - `reusable_domain_allowlist`: optional list of reusable API names.
    """
    n_facts = 0
    false_accepts = 0
    n_reusable = 0
    false_rejects = 0

    for idx, item in enumerate(labelled_items):
        txt = str(item["text"])
        label = str(item["label"]).lower()
        res = _screen_tree(
            {"guardrails.md": txt},
            task_id=f"p15-{idx}",
            source_fingerprint="",
            fix_identifiers=item.get("fix_identifiers") or (),
            fix_constants=(),
            reusable_domain_allowlist=item.get("reusable_domain_allowlist") or (),
            splitter_fn=splitter_fn,
            layers=frozenset(layers) if layers is not None else frozenset({"tags", "splitter", "identifiers"}),
        )
        kept = bool(res.generic_tree.get("guardrails.md", "").strip())
        if label == "task_fact":
            n_facts += 1
            if kept:
                false_accepts += 1
        else:
            n_reusable += 1
            if not kept:
                false_rejects += 1

    far = round(false_accepts / max(1, n_facts), 4)
    frr = round(false_rejects / max(1, n_reusable), 4)
    p15 = verify_p15_hygiene_screening(
        false_accept_rate=far,
        false_reject_rate=frr,
        evaluated_items=len(labelled_items),
    )
    return {
        "evaluated": len(labelled_items),
        "n_task_facts": n_facts,
        "false_accepts": false_accepts,
        "false_accept_rate": far,
        "n_reusable": n_reusable,
        "false_rejects": false_rejects,
        "false_reject_rate": frr,
        "p15_passed": p15.passed,
        "p15_detail": p15.detail,
    }


def write_p15_report(
    study_root: Path,
    out_path: Path,
    *,
    hand_labels_path: Path | None = None,
) -> dict[str, Any]:
    """Run `measure_p15_on_author_study` (plus the hand-labelled supplement) and write JSON."""
    hand: list[dict[str, Any]] = []
    if hand_labels_path is not None and Path(hand_labels_path).is_file():
        raw = json.loads(Path(hand_labels_path).read_text(encoding="utf-8"))
        hand = list(raw.get("items") if isinstance(raw, dict) else raw)
    rep = measure_p15_on_author_study(Path(study_root), hand_labels=hand)
    rep["hand_labels_path"] = str(hand_labels_path) if hand_labels_path else None
    rep["generated_at"] = utc_now_iso()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return rep


def _norm_ws(s: str) -> str:
    return " ".join(str(s).split())


def segment_markdown_units(text: str) -> list[dict[str, Any]]:
    """Split markdown into labelable units (paragraphs and list items), tracking task-fact tags.

    Headings, front matter and tag marker lines are not units.
    """
    lines = text.splitlines()
    units: list[dict[str, Any]] = []
    in_tag = False
    in_front = False
    cur: list[str] = []
    cur_tag = False

    def _flush() -> None:
        nonlocal cur
        body = _norm_ws(" ".join(cur))
        if body and len(body) >= 3:
            units.append({"text": body, "in_tag": cur_tag})
        cur = []

    for i, raw in enumerate(lines):
        line = raw.rstrip()
        s = line.strip()
        if i == 0 and s == "---":
            in_front = True
            continue
        if in_front:
            if s == "---":
                in_front = False
            continue
        opens = len(re.findall(r"<!--\s*evoh:task-fact", s, re.I))
        closes = len(re.findall(r"<!--\s*/evoh:task-fact\s*-->", s, re.I))
        s_clean = _norm_ws(_TASK_FACT_TAG_RE.sub(lambda m: m.group(2), s))
        s_clean = _norm_ws(re.sub(r"<!--\s*/?evoh:task-fact[^>]*-->", "", s_clean))
        if opens and not closes:
            _flush()
            in_tag = True
            cur_tag = True
            if s_clean:
                cur.append(s_clean)
            continue
        if closes and not opens:
            if s_clean:
                cur.append(s_clean)
            _flush()
            in_tag = False
            cur_tag = False
            continue
        if not s_clean:
            _flush()
            cur_tag = in_tag
            continue
        if s_clean.startswith("#"):
            _flush()
            cur_tag = in_tag
            continue
        if re.match(r"^(?:[-*+]|\d+[.)])\s+", s_clean):
            _flush()
            cur_tag = in_tag or bool(opens and closes)
            cur.append(re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", s_clean))
            continue
        if not cur:
            cur_tag = in_tag or bool(opens and closes)
        cur.append(s_clean)
    _flush()
    return units


def load_author_study_labelled_units(study_root: Path) -> list[dict[str, Any]]:
    """Labelled units from an author study's Kimi splits (read-only).

    For each `tasks/<task>/<arm>/final_harness/c1` tree that was split (`<arm>/split/splitter_raw.txt`),
    every markdown unit is labelled `task_fact` when it lies in an author task-fact tag or overlaps a
    span the Kimi splitter marked task-specific; otherwise `reusable` (procedure or domain knowledge,
    which the Kimi labels do not distinguish). The c1 run's deliverable diff is the task's fix diff.
    """
    study_root = Path(study_root)
    units: list[dict[str, Any]] = []
    for split_raw in sorted(study_root.glob("tasks/*/*/split/splitter_raw.txt")):
        arm_dir = split_raw.parent.parent
        task = arm_dir.parent.name
        arm = arm_dir.name
        tree_dir = arm_dir / "final_harness" / "c1"
        if not tree_dir.is_dir():
            continue
        tree = {p.relative_to(tree_dir).as_posix(): p.read_text(encoding="utf-8", errors="replace")
                for p in sorted(tree_dir.rglob("*")) if p.is_file()}
        spans = _parse_spans(split_raw.read_text(encoding="utf-8", errors="replace"))
        diff_p = arm_dir / "h2" / "runs" / f"{task}-{arm}-c1" / "deliverable.diff"
        fix_ids = fix_identifiers_from_patch(diff_p.read_text(encoding="utf-8", errors="replace")) if diff_p.is_file() else ()
        for rel, body in sorted(tree.items()):
            if not rel.endswith(".md"):
                continue
            file_spans = [_norm_ws(s["text"]) for s in spans if s["file"].strip().lstrip("./") == rel and s["text"].strip()]
            for k, u in enumerate(segment_markdown_units(body)):
                ut = u["text"]
                kimi = any(sp and (sp in ut or ut in sp or (len(ut.split()) >= 8 and _overlap_frac(ut, sp) >= 0.9)) for sp in file_spans)
                label = "task_fact" if (u["in_tag"] or kimi) else "reusable"
                units.append(
                    {
                        "item_id": f"{task}/{arm}/{rel}#{k}",
                        "source": f"kimi-split:{task}/{arm}",
                        "task_id": task,
                        "arm": arm,
                        "file": rel,
                        "text": ut,
                        "label": label,
                        "label_basis": "author-tag" if u["in_tag"] else ("kimi-span" if kimi else "unmarked"),
                        "fix_identifiers": list(fix_ids),
                    }
                )
    return units


def _overlap_frac(unit: str, span: str) -> float:
    a = set(re.findall(r"\w+", unit.lower()))
    b = set(re.findall(r"\w+", span.lower()))
    return len(a & b) / len(a) if a else 0.0


def _replay_splitter_from_spans(spans: Sequence[Mapping[str, str]]) -> SplitterFn:
    """Scripted splitter that replays recorded (Kimi) task-specific spans as task-instance facts."""

    def _fn(files: Mapping[str, str]) -> list[dict[str, str]]:
        return [{"file": s["file"], "text": s["text"], "category": "task-instance-fact"} for s in spans]

    return _fn


def measure_p15_on_author_study(
    study_root: Path,
    *,
    hand_labels: Sequence[Mapping[str, Any]] = (),
    max_examples: int = 5,
) -> dict[str, Any]:
    """P15 false-accept / false-reject rates of the screening layers on a REAL labelled set.

    Labels: the author study's Kimi splits (plus author tags) per markdown unit, and an optional
    hand-labelled supplement. For every split tree the full screening runs on the whole tree under
    four layer configurations; a unit counts as kept when its text survives in the screened tree.
    The splitter layer is a scripted REPLAY of the Kimi spans, so for Kimi-labelled units it measures
    how faithfully spans are applied (and what they over-strip), not the splitter's judgment.
    """
    study_root = Path(study_root)
    units = load_author_study_labelled_units(study_root)
    # The `untagged:` configurations remove the author's tag markers (keeping their text) before
    # screening, so layers 2 and 3 are measured without help from the labels' own tags.
    configs: dict[str, frozenset[str]] = {
        "tags": frozenset({"tags"}),
        "tags+identifiers": frozenset({"tags", "identifiers"}),
        "tags+splitter(replay)": frozenset({"tags", "splitter"}),
        "tags+splitter(replay)+identifiers": frozenset({"tags", "splitter", "identifiers"}),
        "untagged:identifiers": frozenset({"identifiers"}),
        "untagged:splitter(replay)": frozenset({"splitter"}),
        "untagged:splitter(replay)+identifiers": frozenset({"splitter", "identifiers"}),
    }
    by_tree: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for u in units:
        by_tree.setdefault((u["task_id"], u["arm"]), []).append(u)

    results: dict[str, Any] = {}
    unmatched_total = 0
    for cname, layers in configs.items():
        fa = fr = n_f = n_r = 0
        by_basis: dict[str, dict[str, int]] = {}
        ex_fa: list[str] = []
        ex_fr: list[str] = []
        for (task, arm), tunits in sorted(by_tree.items()):
            arm_dir = study_root / "tasks" / task / arm
            tree_dir = arm_dir / "final_harness" / "c1"
            tree = {p.relative_to(tree_dir).as_posix(): p.read_text(encoding="utf-8", errors="replace")
                    for p in sorted(tree_dir.rglob("*")) if p.is_file()}
            spans = _parse_spans((arm_dir / "split" / "splitter_raw.txt").read_text(encoding="utf-8", errors="replace"))
            if cname.startswith("untagged:"):
                tree = {rel: re.sub(r"<!--\s*/?evoh:task-fact[^>]*-->", "", body) for rel, body in tree.items()}
            out = _screen_tree(
                tree,
                task_id=task,
                source_fingerprint="",
                fix_identifiers=tunits[0]["fix_identifiers"],
                fix_constants=(),
                reusable_domain_allowlist=(),
                splitter_fn=_replay_splitter_from_spans(spans),
                layers=layers,
            )
            if cname == "tags+splitter(replay)+identifiers":
                unmatched_total += len(out.unmatched_splitter_spans)
            screened = {rel: _norm_ws(_TASK_FACT_TAG_RE.sub("", body)) for rel, body in out.generic_tree.items()}
            for u in tunits:
                kept = u["text"] in screened.get(u["file"], "")
                b = by_basis.setdefault(u["label_basis"], {"n": 0, "kept": 0})
                b["n"] += 1
                b["kept"] += int(kept)
                if u["label"] == "task_fact":
                    n_f += 1
                    if kept:
                        fa += 1
                        if len(ex_fa) < max_examples:
                            ex_fa.append(f"{u['item_id']}: {u['text'][:160]}")
                else:
                    n_r += 1
                    if not kept:
                        fr += 1
                        if len(ex_fr) < max_examples:
                            ex_fr.append(f"{u['item_id']}: {u['text'][:160]}")
        far = round(fa / n_f, 4) if n_f else None
        frr = round(fr / n_r, 4) if n_r else None
        results[cname] = {
            "n_task_facts": n_f,
            "false_accepts": fa,
            "false_accept_rate": far,
            "n_reusable": n_r,
            "false_rejects": fr,
            "false_reject_rate": frr,
            "kept_by_label_basis": by_basis,
            "examples_false_accept": ex_fa,
            "examples_false_reject": ex_fr,
        }

    hand: dict[str, Any] | None = None
    if hand_labels:
        hand = {
            "n": len(hand_labels),
            "tags": measure_p15_error_rates(hand_labels, layers=("tags",)),
            "identifiers": measure_p15_error_rates(hand_labels, layers=("identifiers",)),
            "tags+identifiers": measure_p15_error_rates(hand_labels, layers=("tags", "identifiers")),
            "note": "no splitter on hand labels (no recorded spans; live Luna calls are out of scope)",
        }

    final = results["tags+splitter(replay)+identifiers"]
    combined_far = final["false_accept_rate"] if final["false_accept_rate"] is not None else 0.0
    combined_frr = final["false_reject_rate"] if final["false_reject_rate"] is not None else 0.0
    p15 = verify_p15_hygiene_screening(
        false_accept_rate=combined_far,
        false_reject_rate=combined_frr,
        evaluated_items=final["n_task_facts"] + final["n_reusable"],
    )
    return {
        "schema": "evoh-b.p15_measurement/v1",
        "study_root": str(study_root),
        "label_sources": {
            "kimi_split": "author-study Kimi K3 splitter spans (splitter_raw.txt) plus author task-fact tags",
            "hand_labelled": "hand-labelled supplement (written for WP-C; see hand_labels file)" if hand_labels else None,
        },
        "n_units": len(units),
        "n_trees": len(by_tree),
        "label_counts": {
            "task_fact": sum(1 for u in units if u["label"] == "task_fact"),
            "reusable": sum(1 for u in units if u["label"] == "reusable"),
            "by_basis": {b: sum(1 for u in units if u["label_basis"] == b) for b in ("author-tag", "kimi-span", "unmarked")},
        },
        "configs": results,
        "unmatched_replayed_spans": unmatched_total,
        "hand_labelled": hand,
        "p15_combined": {"passed": p15.passed, "detail": p15.detail},
        "caveats": [
            "Author tags are part of the labels, so the tag layer cannot false-reject an author-tagged unit by construction.",
            "The splitter layer replays the Kimi spans; for Kimi-labelled units it measures span application, not splitter judgment.",
            "Fix identifiers come from the c1 run's own deliverable diff (the task's fix as produced in the loop).",
            "Kimi labels do not separate domain knowledge from procedure; both count as reusable (over-stripping either is a false reject).",
        ],
    }
