"""C12 per-call budget: caps, logged omissions and per-call composition telemetry (evoh-b §B-7).

This is the ONE implementation of C12 enforcement. The sidecar applies it in its context-render path
(the blocks the plugin's `context` hook appends), so every executor request is capped:

- rendered state (per-turn Belief/Progress views): `max_state_chars`;
- lessons (memory and experience blocks): `max_lessons_chars`, kept or dropped as WHOLE lessons
  (a lesson that does not fit is skipped and the next one tried; the block never renders empty
  because one lesson is too long);
- C11 program listing: `max_programs_chars`, whole lines;
- always-on harness text (everything evoh places in the system prompt): `max_always_on_chars`
  (24,000 as in Harness2; the delivered AGENTS.md body is validated against the same cap at tree
  validation, elsewhere);
- the C11 hooks block (`core.c11_hooks`, section `hooks`, after the history): the hooks policy's
  `max_injected_chars`, passed as an extra kernel section (`extra_caps`), whole lines.

Every cut is returned as an `OmissionRecord` (section, block key, chars and items cut) so the caller
can log it; nothing is truncated silently. Session-constant blocks (memory, experience, programs)
are enforced once when prepared and reused verbatim, which keeps the system-prompt prefix
cacheable; per-turn state goes after the history (tail placement) by default.

The policy comes from a delivered `.evoh/policies/c12_budget.json` when present, else the
`[c12_per_call_budget]` table of `policies/c9_c12_defaults.toml` (the kernel defaults).

The C12 schema is defined ONCE here (`validate_c12_policy`) and used by editor validation
(`harness_tree`), archive admission (`archive`), delivery and the runtime: unknown keys (including
the legacy `max_lesson_chars`/`max_program_listing_chars`), non-integers and out-of-bound values are
errors, never silent clamps. A delivered document that fails the schema is refused AS A WHOLE: the
kernel defaults are used and the refusal is recorded in the provenance's `errors` (never a
partially-applied document). A valid document sets exactly the keys it names; absent keys keep the
kernel defaults.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import tomllib
from typing import Any, Mapping, Sequence

DEFAULT_ALWAYS_ON_CAP = 24_000
DEFAULT_STATE_CAP = 2_000
DEFAULT_LESSONS_CAP = 4_000
DEFAULT_PROGRAMS_CAP = 2_000
DEFAULT_C9_C12_TOML = Path(__file__).resolve().parents[1] / "policies" / "c9_c12_defaults.toml"
DELIVERED_C12_REL = Path(".evoh") / "policies" / "c12_budget.json"
TREE_C12_REL = "policies/c12_budget.json"
C12_SCHEMA_VERSION = "c12-schema/v2"

# Kernel bounds: (min, max) for every editable cap. These keys are the complete C12 schema.
C12_BOUNDS: Mapping[str, tuple[int, int]] = {
    "max_always_on_chars": (500, DEFAULT_ALWAYS_ON_CAP),
    "max_state_chars": (200, 8_000),
    "max_lessons_chars": (200, 12_000),
    "max_programs_chars": (200, 6_000),
    "compaction_trigger_chars": (20_000, 400_000),
}
_C12_RENAMED: Mapping[str, str] = {
    "max_lesson_chars": "max_lessons_chars",
    "max_program_listing_chars": "max_programs_chars",
}
SECTIONS = ("always_on", "state", "lessons", "programs")


def validate_c12_policy(doc: Any) -> list[str]:
    """THE C12 schema: every problem in a C12 budget document (empty list: valid).

    Keys (all optional; an absent key keeps the kernel default): exactly those of `C12_BOUNDS`, each
    an integer (not a bool, not a float) within its kernel bounds.
    """
    if not isinstance(doc, Mapping):
        return [f"C12 policy must be a JSON object, got {type(doc).__name__}"]
    errs: list[str] = []
    for key in sorted(doc, key=str):
        if key in C12_BOUNDS:
            continue
        if key in _C12_RENAMED:
            errs.append(f"unknown key {key!r} (renamed: use {_C12_RENAMED[key]!r})")
        else:
            errs.append(f"unknown key {key!r}; allowed: {sorted(C12_BOUNDS)}")
    for key, (lo, hi) in C12_BOUNDS.items():
        if key not in doc:
            continue
        val = doc[key]
        if isinstance(val, bool) or not isinstance(val, int):
            errs.append(f"{key} must be an integer in [{lo}, {hi}], got {val!r}")
        elif not lo <= val <= hi:
            errs.append(f"{key}={val} is outside the kernel bounds [{lo}, {hi}]")
    return errs


@dataclass(frozen=True)
class C12BudgetPolicy:
    max_always_on_chars: int = DEFAULT_ALWAYS_ON_CAP
    max_state_chars: int = DEFAULT_STATE_CAP
    max_lessons_chars: int = DEFAULT_LESSONS_CAP
    max_programs_chars: int = DEFAULT_PROGRAMS_CAP
    compaction_trigger_chars: int = 120_000

    @classmethod
    def from_dict(cls, d: Mapping[str, Any], *, warnings: list[str] | None = None) -> "C12BudgetPolicy":
        """LENIENT clamp for kernel-owned configuration only (e.g. `bpe_se.PerCallBudgetPolicy`).

        Never use it for delivered or editor-written documents: those go through
        `validate_c12_policy` / `c12_policy_from_mapping`, which refuse instead of clamping.
        """
        base = asdict(cls())
        out: dict[str, int] = {}
        for key, (lo, hi) in C12_BOUNDS.items():
            raw = d.get(key, base[key])
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                if warnings is not None and key in d:
                    warnings.append(f"c12: ignored {key}={raw!r} (expected a number)")
                raw = base[key]
            val = int(raw)
            if not lo <= val <= hi and warnings is not None:
                warnings.append(f"c12: {key}={val} clamped to [{lo}, {hi}]")
            out[key] = min(hi, max(lo, val))
        if warnings is not None:
            for key in d:
                if key not in C12_BOUNDS:
                    warnings.append(f"c12: ignored unknown key {key!r}")
        return cls(**out)

    def cap(self, section: str) -> int:
        return {
            "always_on": self.max_always_on_chars,
            "state": self.max_state_chars,
            "lessons": self.max_lessons_chars,
            "programs": self.max_programs_chars,
        }[section]

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def kernel_default_c12_policy(defaults_toml: Path = DEFAULT_C9_C12_TOML) -> C12BudgetPolicy:
    """The kernel-default C12 policy (what the sidecar enforces when no valid policy is delivered)."""
    return _load_default_c12(defaults_toml)[0]


def c12_policy_from_mapping(doc: Mapping[str, Any], *, base: C12BudgetPolicy | None = None) -> C12BudgetPolicy:
    """Interpret a C12 document: exactly the keys `validate_c12_policy` accepts, verbatim.

    Absent keys keep `base` (default: `kernel_default_c12_policy()`). Raises `ValueError`
    (listing every problem) for an invalid document.
    """
    errs = validate_c12_policy(doc)
    if errs:
        raise ValueError("invalid C12 policy: " + "; ".join(errs))
    vals = asdict(base if base is not None else kernel_default_c12_policy())
    vals.update({k: int(doc[k]) for k in C12_BOUNDS if k in doc})
    return C12BudgetPolicy(**vals)


def c12_policy_from_tree(tree: Mapping[str, str], *, base: C12BudgetPolicy | None = None) -> C12BudgetPolicy | None:
    """The C12 policy a harness tree carries (`policies/c12_budget.json`), or None when absent.

    Absent keys keep `base` (default: `kernel_default_c12_policy()`).
    Raises `ValueError` when the document is not JSON, not an object, or fails `validate_c12_policy`.
    """
    body = tree.get(TREE_C12_REL)
    if body is None:
        return None
    try:
        doc = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid C12 policy: {TREE_C12_REL} is not valid JSON: {exc.msg} (line {exc.lineno})") from exc
    return c12_policy_from_mapping(doc, base=base)


def _load_default_c12(defaults_toml: Path) -> tuple[C12BudgetPolicy, list[str], list[str]]:
    """Kernel defaults: the C12 keys of the `[c12_per_call_budget]` table (the table is shared with
    `bpe_se.DeclarativePolicies`, so its other keys are not C12 keys and are not read here).
    Returns `(policy, warnings, errors)`; an invalid table falls back to the built-in caps."""
    try:
        raw = tomllib.loads(Path(defaults_toml).read_text(encoding="utf-8")).get("c12_per_call_budget", {})
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return C12BudgetPolicy(), [f"c12: defaults unreadable ({exc}); using built-in caps"], []
    if not isinstance(raw, Mapping):
        return C12BudgetPolicy(), [], ["c12: [c12_per_call_budget] is not a table; using built-in caps"]
    table = {k: v for k, v in raw.items() if k in C12_BOUNDS}
    errs = validate_c12_policy(table)
    if errs:
        return C12BudgetPolicy(), [], [f"c12: defaults table refused ({e}); using built-in caps" for e in errs]
    return c12_policy_from_mapping(table, base=C12BudgetPolicy()), [], []


def load_c12_policy(workspace: Path | None = None, *, defaults_toml: Path = DEFAULT_C9_C12_TOML) -> tuple[C12BudgetPolicy, dict[str, Any]]:
    """`(policy, provenance)`: the delivered `.evoh/policies/c12_budget.json` if present and valid,
    else the kernel defaults.

    A delivered document that is unreadable or fails `validate_c12_policy` is refused as a whole:
    the kernel defaults are returned with `source="defaults"`, `rejected=True` and every problem in
    `errors`. A valid delivered document sets exactly the keys it names over the kernel defaults.
    """
    defaults, warnings, errors = _load_default_c12(defaults_toml)
    prov: dict[str, Any] = {"source": "defaults", "path": str(defaults_toml), "schema": C12_SCHEMA_VERSION,
                            "warnings": warnings, "errors": errors, "rejected": False}
    if workspace is None:
        return defaults, prov
    path = Path(workspace) / DELIVERED_C12_REL
    if not path.is_file():
        return defaults, prov
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems = [f"unreadable: {type(exc).__name__}: {exc}"]
    else:
        problems = validate_c12_policy(doc)
    if not problems:
        return c12_policy_from_mapping(doc, base=defaults), {**prov, "source": "delivered", "path": str(path)}
    refused = [f"c12: delivered policy {path} refused ({p}); kernel defaults used" for p in problems]
    return defaults, {**prov, "errors": errors + refused, "rejected": True, "rejected_path": str(path)}


@dataclass(frozen=True)
class OmissionRecord:
    section: str
    original_chars: int
    kept_chars: int
    omitted_chars: int
    reason: str
    key: str = ""
    items_omitted: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BudgetBlock:
    """One block to place in a request. With `items`, the text is `header` + the items, one per line,
    and items are kept or dropped whole; without, `text` is trimmed with a visible marker."""

    key: str
    section: str  # "always_on" | "state" | "lessons" | "programs"
    placement: str  # "system" | "tail"
    text: str = ""
    header: str = ""
    items: tuple[str, ...] = ()

    def render(self, items: Sequence[str] | None = None) -> str:
        its = self.items if items is None else items
        if not self.items:
            return self.text
        if not its:
            return ""
        return "\n".join([self.header, *its]) if self.header else "\n".join(its)


@dataclass(frozen=True)
class BudgetedBlocks:
    blocks: tuple[dict[str, str], ...]  # {"key", "text", "placement"} in input order, empty ones dropped
    omissions: tuple[OmissionRecord, ...]
    composition: Mapping[str, Any]
    kept_items: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # per item block: items kept

    def to_dict(self) -> dict[str, Any]:
        return {"blocks": [dict(b) for b in self.blocks], "omissions": [o.to_dict() for o in self.omissions],
                "composition": dict(self.composition)}


def _trim_text(text: str, cap: int, section: str, key: str) -> tuple[str, OmissionRecord | None]:
    if len(text) <= cap:
        return text, None
    marker = f"\n...[C12 omitted {len(text) - cap} chars from {section}]"
    keep = max(0, cap - len(marker))
    trimmed = text[:keep] + marker if cap >= len(marker) else text[:cap]
    return trimmed, OmissionRecord(section, len(text), len(trimmed), len(text) - len(trimmed),
                                   f"exceeded {section} cap ({cap} chars)", key)


def _fit_items(block: BudgetBlock, budget: int) -> tuple[tuple[str, ...], OmissionRecord | None]:
    """Whole items in order while they fit; a too-long item is skipped and the next one tried."""
    kept: list[str] = []
    used = len(block.header) if block.header else 0
    dropped = 0
    dropped_chars = 0
    for it in block.items:
        add = len(it) + (1 if (kept or block.header) else 0)
        if used + add <= budget:
            kept.append(it)
            used += add
        else:
            dropped += 1
            dropped_chars += len(it)
    if not kept:  # the header alone is not worth rendering
        used = 0
    if not dropped:
        return tuple(kept), None
    original = len(block.render())
    return tuple(kept), OmissionRecord(block.section, original, used, original - used,
                                       f"{dropped} whole item(s) did not fit the {block.section} cap ({budget} chars)",
                                       block.key, dropped)


def enforce_block_budget(
    blocks: Sequence[BudgetBlock],
    policy: C12BudgetPolicy | None = None,
    *,
    history_chars: int = 0,
    extra_caps: Mapping[str, int] | None = None,
) -> BudgetedBlocks:
    """Apply section caps, then the always-on cap over everything placed in the system prompt.

    Section caps are shared by all blocks of a section (in order). The always-on pass trims system
    blocks from the last one backwards (state and program listings before lessons before always-on
    text), so the earliest, most stable system text is kept. `extra_caps` adds kernel sections beyond the
    C12 schema with their caps (the C11 hooks block: section `hooks`, capped by the hooks policy's
    `max_injected_chars`); each reports `<section>_chars` in the composition and its cuts as omissions.
    """
    pol = policy or C12BudgetPolicy()
    extra = {str(k): int(v) for k, v in (extra_caps or {}).items() if k not in SECTIONS}
    sections = (*SECTIONS, *extra)

    def cap(section: str) -> int:
        return extra[section] if section in extra else pol.cap(section)

    omissions: list[OmissionRecord] = []
    texts: list[str] = []
    kept_items: dict[str, tuple[str, ...]] = {}
    used: dict[str, int] = {s: 0 for s in sections}
    for b in blocks:
        if b.section not in sections:
            raise ValueError(f"unknown C12 section {b.section!r}")
        remaining = max(0, cap(b.section) - used[b.section])
        if b.items:
            its, om = _fit_items(b, remaining)
            text = b.render(its)
            kept_items[b.key] = its
        else:
            if b.text and remaining == 0:
                text, om = "", OmissionRecord(b.section, len(b.text), 0, len(b.text),
                                              f"{b.section} cap ({cap(b.section)} chars) already used", b.key)
            else:
                text, om = _trim_text(b.text, remaining, b.section, b.key)
        if om is not None:
            omissions.append(om)
        used[b.section] += len(text)
        texts.append(text)

    # Always-on pass: everything evoh places in the system prompt.
    priority = {"state": 0, "programs": 1, "lessons": 2, "always_on": 3}
    sys_idx = [i for i, b in enumerate(blocks) if b.placement == "system" and texts[i]]
    total_sys = sum(len(texts[i]) for i in sys_idx)
    if total_sys > pol.max_always_on_chars:
        excess = total_sys - pol.max_always_on_chars
        for i in sorted(sys_idx, key=lambda i: (priority.get(blocks[i].section, 0), -i)):
            if excess <= 0:
                break
            b, t = blocks[i], texts[i]
            new_len = max(0, len(t) - excess)
            dropped_items = 0
            if b.items:
                before = kept_items.get(b.key, ())
                its, _ = _fit_items(BudgetBlock(b.key, b.section, b.placement, header=b.header, items=before), new_len)
                new_t = b.render(its)
                kept_items[b.key] = its
                dropped_items = len(before) - len(its)
            else:
                new_t, _ = _trim_text(t, new_len, "always_on", b.key) if new_len > 0 else ("", None)
            omissions.append(OmissionRecord("always_on", len(t), len(new_t), len(t) - len(new_t),
                                            f"system-prompt text exceeded the always-on cap ({pol.max_always_on_chars} chars)",
                                            b.key, dropped_items))
            excess -= len(t) - len(new_t)
            texts[i] = new_t

    out = tuple({"key": b.key, "text": t, "placement": b.placement} for b, t in zip(blocks, texts) if t)
    by_section = {s: sum(len(t) for b, t in zip(blocks, texts) if b.section == s) for s in sections}
    system_chars = sum(len(t) for b, t in zip(blocks, texts) if b.placement == "system")
    tail_chars = sum(len(t) for b, t in zip(blocks, texts) if b.placement != "system")
    comp = {
        "always_on_chars": system_chars,
        "state_chars": by_section["state"],
        "lessons_chars": by_section["lessons"],
        "programs_chars": by_section["programs"],
        **{f"{s}_chars": by_section[s] for s in extra},
        "tail_chars": tail_chars,
        "history_chars": int(history_chars),
        "total_injected_chars": system_chars + tail_chars,
        "compaction_recommended": int(history_chars) >= pol.compaction_trigger_chars,
        "omission_count": len(omissions),
        "omitted_chars": sum(o.omitted_chars for o in omissions),
        "caps": {**pol.to_dict(), **{f"max_{s}_chars": c for s, c in extra.items()}},
    }
    return BudgetedBlocks(out, tuple(omissions), comp, kept_items)


@dataclass(frozen=True)
class EnforcedContextPayload:
    always_on_text: str
    state_text: str
    lessons_text: str
    programs_text: str
    omissions: tuple[OmissionRecord, ...]
    composition: Mapping[str, Any]
    cache_prefix_preserved: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "always_on_chars": len(self.always_on_text),
            "state_chars": len(self.state_text),
            "lessons_chars": len(self.lessons_text),
            "programs_chars": len(self.programs_text),
            "omissions": [asdict(o) for o in self.omissions],
            "composition": dict(self.composition),
            "cache_prefix_preserved": self.cache_prefix_preserved,
        }


def enforce_c12_call_budget(
    *,
    always_on_text: str = "",
    state_text: str = "",
    lessons_text: str = "",
    programs_text: str = "",
    history_chars: int = 0,
    policy: C12BudgetPolicy | None = None,
) -> EnforcedContextPayload:
    """Four-text form of `enforce_block_budget` (always-on, lessons and programs in the system prompt,
    state in the tail). Text blocks are trimmed with a visible marker."""
    blocks = [
        BudgetBlock("always_on", "always_on", "system", always_on_text),
        BudgetBlock("state", "state", "tail", state_text),
        BudgetBlock("lessons", "lessons", "system", lessons_text),
        BudgetBlock("programs", "programs", "system", programs_text),
    ]
    res = enforce_block_budget(blocks, policy, history_chars=history_chars)
    got = {b["key"]: b["text"] for b in res.blocks}
    return EnforcedContextPayload(
        always_on_text=got.get("always_on", ""),
        state_text=got.get("state", ""),
        lessons_text=got.get("lessons", ""),
        programs_text=got.get("programs", ""),
        omissions=res.omissions,
        composition=res.composition,
        cache_prefix_preserved=True,
    )
