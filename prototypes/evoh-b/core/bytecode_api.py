"""Bytecode API/ABI delta and override completeness (P3 T1 worker, full-p-plan §5.1).

Why bytecode and not source: binary compatibility (JLS ch. 13) is a property of class files.
`javap -p -s` on the shared `BuildCache` builds of the task start state and the candidate gives an
exact member model (erased descriptors, real access flags as javap prints them) without a Java
parser. One batched javap call covers a whole module in well under a second, so the worker models
every class of the module and can follow subtypes of the changed classes.

What it reports:

- `bytecode_api_delta`: class- and member-level changes (added, removed, descriptor changed,
  static<->instance, visibility up/down, `final`/`abstract` added/removed, supertypes), each
  classified `breaking` or `compatible` following JLS ch. 13 and marked with whether it touches
  accessible API (`public`/`protected` member of a `public` class) in an exported package. When the
  module has a `module-info.java`, only its unqualified `exports` count as exported (Gson's own
  japicmp configuration likewise excludes `com.google.gson.internal`). The signal FAILS when any
  breaking change touches exported API; internal breaking changes are reported but do not fail it.
- `override_completeness`: a *delegating subclass* S of an in-module class B is one that, in the
  base build, overrides at least `MIN_DELEGATED_FRACTION` of the (at least
  `MIN_DELEGATED_METHODS`) concrete overridable (`public`/`protected`, non-static, non-final)
  methods B declares. Such subclasses wrap or replace B's state (Gson's `JsonTreeWriter`/
  `JsonTreeReader`), so any method of B that S does not redeclare silently runs B's code on state
  S never initialised. In the candidate the rule flags (a) every overridable public/protected
  method of B that S does not override, and (b) every public/protected static or final method
  *added* to B that S does not redeclare. Methods S already left alone in the base build are
  exempt: they are the analogue of the ignore list in Gson's `JsonTreeWriterTest#testOverrides`
  (`isLenient()` plus final configuration accessors). (b) follows that test's
  `MoreAsserts.assertOverridesMethods`, which checks `getDeclaredMethods()` and therefore also
  sees new static and final methods: the recorded regression is candidates adding
  `public static boolean isValidJsonNumber(String)` to `JsonWriter`.

`change_model` returns the same facts as a JSON-ready dict for the B1 analyzer.

Compiler-generated members (names containing `$`: lambdas, `access$NNN`, `$VALUES`, `this$0`) and
anonymous/local classes (`Outer$1`, `Outer$1Local`) are excluded: their names are allocation
order, not API, and shift with unrelated edits. Bridge methods are kept: old binaries link
against them, so their removal is a real binary change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Iterable, Literal, Sequence

from .records import SignalStatus
from .t1_base import (
    BuildCache,
    BuiltWorkspace,
    Dispatch,
    T1Context,
    T1Result,
    WorkerKind,
    java_class_of_source,
    make_t1_signal,
    run_javap_sandboxed,
)

VISIBILITY_RANK = {"private": 0, "package": 1, "protected": 2, "public": 3}
_MODIFIERS = frozenset(
    {
        "public", "protected", "private", "static", "final", "abstract", "synchronized", "native",
        "transient", "volatile", "strictfp", "default", "sealed", "non-sealed",
    }
)
_CLASS_HEADER_RE = re.compile(
    r"^(?P<mods>(?:[\w-]+ )*?)(?P<kind>class|interface) (?P<name>[\w.$]+)"
    r"(?: extends (?P<ext>[^{]*?))?(?: implements (?P<impl>[^{]*?))?\s*\{$"
)
_LINE_ENTRY_RE = re.compile(r"^\s+line (\d+): \d+$")
# Calibrated on the Gson base build: JsonTreeReader overrides 19/19 and JsonTreeWriter 16/17 of
# their superclass's concrete overridable methods (JsonTreeWriter leaves `isLenient()`, which
# `testOverrides` ignores); the next closest pairs, JsonArray/JsonPrimitive -> JsonElement, have 12/21.
MIN_DELEGATED_METHODS = 3
MIN_DELEGATED_FRACTION = 0.8
JAVAP_BATCH = 300


# --------------------------------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MemberModel:
    kind: Literal["field", "method", "constructor"]
    name: str
    descriptor: str
    visibility: str  # public | protected | package | private
    static: bool = False
    final: bool = False
    abstract: bool = False
    default: bool = False  # interface default method
    lines: tuple[int, ...] = ()  # LineNumberTable lines (only when parsed from `javap -l`)

    @property
    def key(self) -> str:
        """Identity across builds: fields by name, methods and constructors by name + descriptor."""
        return f"field {self.name}" if self.kind == "field" else f"{self.name}{self.descriptor}"

    @property
    def params(self) -> str:
        """`name(params)` without the return type: what overriding matches on."""
        return f"{self.name}{self.descriptor.split(')', 1)[0]})" if self.kind != "field" else self.name

    @property
    def synthetic(self) -> bool:
        return "$" in self.name

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "descriptor": self.descriptor,
            "visibility": self.visibility,
            "static": self.static,
            "final": self.final,
            "abstract": self.abstract,
            "default": self.default,
        }


@dataclass(frozen=True)
class ClassModel:
    name: str  # binary name, e.g. com.google.gson.Gson$FutureTypeAdapter
    kind: Literal["class", "interface"]
    visibility: str  # public | package (class-file access; nested private/protected map here)
    final: bool
    abstract: bool
    superclass: str | None
    interfaces: tuple[str, ...]
    members: tuple[MemberModel, ...]
    source_file: str | None = None

    @property
    def package(self) -> str:
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""

    @property
    def anonymous_or_local(self) -> bool:
        return any(seg[:1].isdigit() for seg in self.name.rsplit(".", 1)[-1].split("$")[1:])

    @property
    def annotation(self) -> bool:
        return self.kind == "interface" and "java.lang.annotation.Annotation" in self.interfaces

    def member_map(self) -> dict[str, MemberModel]:
        return {m.key: m for m in self.members if not m.synthetic}

    def summary(self) -> dict[str, Any]:
        return {
            "kind": "annotation" if self.annotation else self.kind,
            "visibility": self.visibility,
            "final": self.final,
            "abstract": self.abstract,
            "superclass": self.superclass,
            "interfaces": list(self.interfaces),
            "source_file": self.source_file,
        }


ModuleModel = dict[str, ClassModel]


def _strip_generics(text: str) -> str:
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _split_types(text: str | None) -> tuple[str, ...]:
    return tuple(t.strip() for t in (text or "").split(",") if t.strip())


def _visibility(mods: Iterable[str]) -> str:
    for v in ("public", "protected", "private"):
        if v in mods:
            return v
    return "package"


def _parse_member(line: str, class_name: str, in_interface: bool) -> MemberModel | None:
    text = _strip_generics(line.strip().rstrip(";"))
    if text.startswith("static {}"):
        return None
    head = text.split(" throws ", 1)[0]
    if "(" in head:
        before = head.split("(", 1)[0].split()
        mods = [t for t in before if t in _MODIFIERS]
        name = before[-1] if before else ""
        kind: Literal["field", "method", "constructor"] = "constructor" if name == class_name else "method"
        if kind == "constructor":
            name = "<init>"
    else:
        toks = head.split()
        mods = [t for t in toks if t in _MODIFIERS]
        name = toks[-1] if toks else ""
        kind = "field"
    if not name:
        return None
    return MemberModel(
        kind=kind,
        name=name,
        descriptor="",
        visibility=_visibility(mods),
        static="static" in mods,
        final="final" in mods,
        abstract="abstract" in mods or (in_interface and kind == "method" and "static" not in mods and "default" not in mods and "private" not in mods),
        default="default" in mods,
    )


def parse_javap(text: str) -> ModuleModel:
    """Parse `javap -p -s [-l]` output for one or more classes into `ClassModel`s."""
    out: ModuleModel = {}
    source: str | None = None
    cls: dict[str, Any] | None = None
    members: list[MemberModel] = []
    pending: MemberModel | None = None
    lines: list[int] = []
    in_lines = False

    def flush_member() -> None:
        nonlocal pending, lines
        if pending is not None:
            members.append(MemberModel(**{**pending.__dict__, "lines": tuple(sorted(set(lines)))}))
        pending, lines = None, []

    for raw in text.splitlines():
        if raw.startswith("Compiled from "):
            m = re.match(r'Compiled from "(.*)"', raw)
            source = m.group(1) if m else None
            continue
        if cls is None:
            m = _CLASS_HEADER_RE.match(_strip_generics(raw).rstrip() if "<" in raw else raw.rstrip())
            if m:
                mods = m.group("mods").split()
                kind = m.group("kind")
                ext = _split_types(m.group("ext"))
                cls = {
                    "name": m.group("name"),
                    "kind": kind,
                    "visibility": "public" if "public" in mods else "package",
                    "final": "final" in mods,
                    "abstract": "abstract" in mods or kind == "interface",
                    "superclass": (ext[0] if ext else "java.lang.Object") if kind == "class" else None,
                    "interfaces": ext if kind == "interface" else _split_types(m.group("impl")),
                    "source_file": source,
                }
                members = []
            continue
        if raw.startswith("}"):
            flush_member()
            if "-" not in cls["name"]:  # package-info / module-info
                out[cls["name"]] = ClassModel(members=tuple(members), **cls)
            cls, source, in_lines = None, None, False
            continue
        stripped = raw.strip()
        if not stripped:
            in_lines = False
            continue
        if raw.startswith("  ") and not raw.startswith("    "):
            flush_member()
            in_lines = False
            pending = _parse_member(raw, cls["name"], cls["kind"] == "interface")
            continue
        if pending is None:
            continue
        if stripped.startswith("descriptor:"):
            desc = stripped.split(":", 1)[1].strip()
            pending = MemberModel(**{**pending.__dict__, "descriptor": desc})
        elif stripped == "LineNumberTable:":
            in_lines = True
        elif in_lines:
            m = _LINE_ENTRY_RE.match(raw)
            if m:
                lines.append(int(m.group(1)))
            else:
                in_lines = False
    return out


def list_classes(classes_dir: Path) -> list[str]:
    root = Path(classes_dir)
    names = []
    for p in sorted(root.rglob("*.class")):
        rel = p.relative_to(root).with_suffix("").as_posix()
        if rel.endswith(("module-info", "package-info")):
            continue
        names.append(rel.replace("/", "."))
    return names


def run_javap(
    java_home: Path,
    classes_dir: Path,
    class_names: Sequence[str] | None = None,
    *,
    line_tables: bool = False,
    timeout_s: float = 120.0,
    batch: int = JAVAP_BATCH,
) -> tuple[ModuleModel, list[str]]:
    """`javap -p -s [-l]` over `class_names` (default: every class under `classes_dir`), batched.

    Returns the parsed model and the commands that ran.
    """
    javap = Path(java_home) / "bin" / "javap"
    names = list(class_names) if class_names is not None else list_classes(classes_dir)
    model: ModuleModel = {}
    cmds: list[str] = []
    flags = ["-p", "-s"] + (["-l"] if line_tables else [])
    for i in range(0, len(names), batch):
        chunk = names[i : i + batch]
        cmd = [str(javap), *flags, "-cp", str(classes_dir), *chunk]
        cmds.append(" ".join([str(javap), *flags, "-cp", str(classes_dir), f"<{len(chunk)} classes>"]))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        model.update(parse_javap(proc.stdout))
    return model, cmds


def exported_packages(module_src_main_java: Path) -> frozenset[str] | None:
    """Unqualified `exports` of `module-info.java`, or None when there is none (all exported)."""
    mi = Path(module_src_main_java) / "module-info.java"
    if not mi.is_file():
        return None
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", mi.read_text(encoding="utf-8", errors="replace"), flags=re.S)
    return frozenset(re.findall(r"\bexports\s+([\w.]+)\s*;", text))


def classes_of_sources(model: ModuleModel, source_paths: Iterable[str]) -> set[str]:
    """Binary names of every class compiled from the given `src/main/java` (or test) files."""
    wanted: set[tuple[str, str]] = set()
    for p in source_paths:
        fq = java_class_of_source(p)
        if fq:
            pkg = fq.rsplit(".", 1)[0] if "." in fq else ""
            wanted.add((pkg, Path(p).name))
    return {n for n, c in model.items() if (c.package, c.source_file) in wanted}


def supertypes(model: ModuleModel, name: str) -> set[str]:
    """All supertypes of `name` reachable through the model (external types are leaves)."""
    seen: set[str] = set()
    stack = [name]
    while stack:
        c = model.get(stack.pop())
        if c is None:
            continue
        for s in ([c.superclass] if c.superclass else []) + list(c.interfaces):
            if s not in seen:
                seen.add(s)
                stack.append(s)
    return seen


def subtypes(model: ModuleModel, roots: Iterable[str]) -> set[str]:
    """Transitive in-module subclasses and implementors of `roots` (roots excluded)."""
    roots = set(roots)
    return {n for n in model if n not in roots and supertypes(model, n) & roots}


# --------------------------------------------------------------------------------------------------
# API delta
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ApiChange:
    cls: str
    member: str  # "" for class-level changes; else `MemberModel.key`
    change: str
    compat: Literal["breaking", "compatible"]
    api: bool  # touches accessible API (public/protected member of a public class)
    exported: bool  # class is in an exported package
    detail: str = ""
    jls: str = ""

    @property
    def counts_as_breaking(self) -> bool:
        return self.compat == "breaking" and self.api and self.exported

    def to_dict(self) -> dict[str, Any]:
        return {
            "class": self.cls,
            "member": self.member,
            "change": self.change,
            "compat": self.compat,
            "api": self.api,
            "exported": self.exported,
            "detail": self.detail,
            "jls": self.jls,
        }


def _member_api(c: ClassModel, m: MemberModel) -> bool:
    if c.visibility != "public":
        return False
    if m.visibility == "public":
        return True
    return m.visibility == "protected" and not c.final


def _overridable(c: ClassModel, m: MemberModel) -> bool:
    return m.kind == "method" and not m.static and not m.final and not c.final and m.visibility != "private"


def diff_class(
    base: ClassModel | None,
    cand: ClassModel | None,
    *,
    base_model: ModuleModel,
    cand_model: ModuleModel,
    exported: bool,
) -> list[ApiChange]:
    """JLS ch. 13 classification of every change between two versions of one class."""
    out: list[ApiChange] = []
    name = (cand or base).name  # type: ignore[union-attr]

    def add(member: str, change: str, breaking: bool, api: bool, detail: str, jls: str) -> None:
        out.append(ApiChange(name, member, change, "breaking" if breaking else "compatible", api, exported, detail, jls))

    if base is None and cand is not None:
        add("", "class_added", False, cand.visibility == "public", f"{cand.kind} added", "13.4.1")
        return out
    if cand is None and base is not None:
        api = base.visibility == "public"
        add("", "class_removed", api, api, f"{base.kind} removed", "13.4.1")
        return out
    assert base is not None and cand is not None
    capi = base.visibility == "public"

    if base.kind != cand.kind:
        add("", "class_kind_changed", capi, capi, f"{base.kind} -> {cand.kind}", "13.4.1/13.5.1")
    if VISIBILITY_RANK[cand.visibility] < VISIBILITY_RANK[base.visibility]:
        add("", "class_visibility_decreased", capi, capi, f"{base.visibility} -> {cand.visibility}", "13.4.3")
    elif VISIBILITY_RANK[cand.visibility] > VISIBILITY_RANK[base.visibility]:
        add("", "class_visibility_increased", False, True, f"{base.visibility} -> {cand.visibility}", "13.4.3")
    if cand.final and not base.final:
        add("", "class_final_added", capi, capi, "class made final", "13.4.2")
    elif base.final and not cand.final:
        add("", "class_final_removed", False, capi, "class no longer final", "13.4.2")
    if base.kind == cand.kind == "class":
        if cand.abstract and not base.abstract:
            add("", "class_abstract_added", capi, capi, "class made abstract", "13.4.1")
        elif base.abstract and not cand.abstract:
            add("", "class_abstract_removed", False, capi, "class no longer abstract", "13.4.1")
    if base.superclass != cand.superclass:
        still = base.superclass in supertypes(cand_model, name) if base.superclass else True
        add(
            "", "superclass_changed", capi and not still, capi,
            f"{base.superclass} -> {cand.superclass}" + ("" if still else " (old superclass no longer a supertype)"),
            "13.4.4",
        )
    cand_supers = supertypes(cand_model, name)
    for i in sorted(set(base.interfaces) - set(cand.interfaces)):
        still = i in cand_supers
        add("", "interface_removed", capi and not still, capi, i + (" (still inherited)" if still else ""), "13.4.4")
    for i in sorted(set(cand.interfaces) - set(base.interfaces)):
        add("", "interface_added", False, capi, i, "13.4.4")

    bm, cm = base.member_map(), cand.member_map()
    removed = {k: m for k, m in bm.items() if k not in cm}
    added = {k: m for k, m in cm.items() if k not in bm}

    # A removed and an added member with the same name and no other overloads changed: one
    # descriptor change (e.g. a parameter or field type), not an unrelated removal plus addition.
    paired: set[str] = set()
    for kind in ("field", "method", "constructor"):
        by_name_r: dict[str, list[MemberModel]] = {}
        by_name_a: dict[str, list[MemberModel]] = {}
        for m in removed.values():
            if m.kind == kind:
                by_name_r.setdefault(m.name, []).append(m)
        for m in added.values():
            if m.kind == kind:
                by_name_a.setdefault(m.name, []).append(m)
        for nm, rs in by_name_r.items():
            as_ = by_name_a.get(nm, [])
            if len(rs) == 1 and len(as_) == 1:
                r, a = rs[0], as_[0]
                api = _member_api(base, r)
                add(
                    r.key, "field_type_changed" if kind == "field" else "descriptor_changed", api, api,
                    f"{r.descriptor} -> {a.descriptor}", "13.4.9" if kind == "field" else "13.4.12/13.4.14",
                )
                paired.update({r.key, a.key})

    for k, m in sorted(removed.items()):
        if k in paired:
            continue
        api = _member_api(base, m)
        add(k, f"{m.kind}_removed", api, api, f"{m.visibility} {m.kind} removed", "13.4.8" if m.kind == "field" else "13.4.12")
    for k, m in sorted(added.items()):
        if k in paired:
            continue
        api = _member_api(cand, m)
        if m.kind == "method" and m.abstract and (cand.kind == "interface" or not cand.final) and api:
            # JLS 13.5.3 deems this binary compatible for interfaces, but every existing
            # implementor then fails at the call (AbstractMethodError) and no longer compiles.
            add(k, "abstract_method_added", True, api, "abstract method added to an extendable type", "13.4.16/13.5.3")
        else:
            add(k, f"{m.kind}_added", False, api, f"{m.visibility} {m.kind} added", "13.4.12" if m.kind != "field" else "13.4.8")

    for k in sorted(set(bm) & set(cm)):
        b, c = bm[k], cm[k]
        api = _member_api(base, b)
        rb, rc = VISIBILITY_RANK[b.visibility], VISIBILITY_RANK[c.visibility]
        if rc < rb:
            add(k, "visibility_decreased", api, api, f"{b.visibility} -> {c.visibility}", "13.4.7")
        elif rc > rb:
            add(k, "visibility_increased", False, api or _member_api(cand, c), f"{b.visibility} -> {c.visibility}", "13.4.7")
        if b.static != c.static:
            add(
                k, "static_to_instance" if b.static else "instance_to_static", api, api,
                "static -> instance" if b.static else "instance -> static", "13.4.10" if b.kind == "field" else "13.4.19",
            )
        if c.final and not b.final:
            if b.kind == "field":
                add(k, "final_added", api, api, "field made final", "13.4.9")
            else:
                breaks = api and _overridable(base, b)
                add(k, "final_added", breaks, api, "method made final" + ("" if breaks else " (was not overridable)"), "13.4.17")
        elif b.final and not c.final:
            add(k, "final_removed", False, api, f"{b.kind} no longer final", "13.4.9" if b.kind == "field" else "13.4.17")
        if b.kind == "method" and c.abstract and not b.abstract:
            add(k, "abstract_added", api, api, "method made abstract", "13.4.16")
        elif b.kind == "method" and b.abstract and not c.abstract:
            add(k, "abstract_removed", False, api, "method no longer abstract", "13.4.16")
    return out


def diff_models(
    base_model: ModuleModel,
    cand_model: ModuleModel,
    classes: Iterable[str],
    exported: frozenset[str] | None,
) -> list[ApiChange]:
    out: list[ApiChange] = []
    for name in sorted(set(classes)):
        b, c = base_model.get(name), cand_model.get(name)
        ref = c or b
        if ref is None or ref.anonymous_or_local:
            continue
        exp = exported is None or ref.package in exported
        out.extend(diff_class(b, c, base_model=base_model, cand_model=cand_model, exported=exp))
    return out


# --------------------------------------------------------------------------------------------------
# Override completeness
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OverrideFinding:
    subclass: str
    superclass: str
    method: str  # name(params)
    descriptor: str
    reason: Literal["not_overridden", "new_static_not_redeclared", "new_final_not_redeclared"]
    added_in_candidate: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "subclass": self.subclass,
            "superclass": self.superclass,
            "method": self.method,
            "descriptor": self.descriptor,
            "reason": self.reason,
            "added_in_candidate": self.added_in_candidate,
        }


def _accessible_methods(c: ClassModel) -> list[MemberModel]:
    return [
        m for m in c.members
        if m.kind == "method" and not m.synthetic and m.visibility in ("public", "protected")
    ]


@dataclass(frozen=True)
class DelegatingPair:
    subclass: str
    superclass: str
    required: int  # concrete overridable public/protected methods of the superclass (base build)
    overridden: int
    exempt: tuple[str, ...]  # required methods the subclass already did not override in the base

    def to_dict(self) -> dict[str, Any]:
        return {
            "subclass": self.subclass,
            "superclass": self.superclass,
            "base_required": self.required,
            "base_overridden": self.overridden,
            "base_exempt": list(self.exempt),
        }


def delegating_pairs(
    model: ModuleModel,
    *,
    min_methods: int = MIN_DELEGATED_METHODS,
    min_fraction: float = MIN_DELEGATED_FRACTION,
) -> list[DelegatingPair]:
    """Every in-module subclass that overrides at least `min_fraction` of the (at least
    `min_methods`) concrete overridable public/protected methods its superclass declares."""
    out: list[DelegatingPair] = []
    for s in sorted(model.values(), key=lambda c: c.name):
        if s.kind != "class" or s.anonymous_or_local or not s.superclass:
            continue
        b = model.get(s.superclass)
        if b is None or b.kind != "class" or b.final:
            continue
        required = {m.params for m in _accessible_methods(b) if _overridable(b, m) and not m.abstract}
        if len(required) < min_methods:
            continue
        declared = {m.params for m in s.members if m.kind == "method"}
        hit = required & declared
        if len(hit) >= min_fraction * len(required):
            out.append(DelegatingPair(s.name, b.name, len(required), len(hit), tuple(sorted(required - declared))))
    return out


def override_completeness(
    base_model: ModuleModel,
    cand_model: ModuleModel,
    *,
    focus: Iterable[str] | None = None,
    min_methods: int = MIN_DELEGATED_METHODS,
    min_fraction: float = MIN_DELEGATED_FRACTION,
) -> tuple[list[dict[str, Any]], list[OverrideFinding]]:
    """Check delegating pairs found in the base build against the candidate build.

    `focus` limits the check to pairs whose subclass or superclass is in it (the changed classes).
    Methods the subclass already left alone in the base (`exempt`) are not findings. Returns
    (pairs checked, findings).
    """
    focus_set = set(focus) if focus is not None else None
    pairs: list[dict[str, Any]] = []
    findings: list[OverrideFinding] = []
    for pair in delegating_pairs(base_model, min_methods=min_methods, min_fraction=min_fraction):
        sub, sup = pair.subclass, pair.superclass
        if focus_set is not None and not ({sub, sup} & focus_set):
            continue
        cs, cb, bb = cand_model.get(sub), cand_model.get(sup), base_model[sup]
        entry: dict[str, Any] = pair.to_dict()
        if cs is None or cb is None or cs.superclass != sup:
            entry["status"] = "pair_gone_in_candidate"
            pairs.append(entry)
            continue
        base_params = {m.params for m in _accessible_methods(bb)}
        declared = {m.params for m in cs.members if m.kind == "method"} | set(pair.exempt)
        n_before = len(findings)
        for m in sorted(_accessible_methods(cb), key=lambda m: m.key):
            if m.params in declared:
                continue
            new = m.params not in base_params
            if _overridable(cb, m):
                findings.append(OverrideFinding(sub, sup, m.params, m.descriptor, "not_overridden", new))
            elif new:
                reason = "new_static_not_redeclared" if m.static else "new_final_not_redeclared"
                findings.append(OverrideFinding(sub, sup, m.params, m.descriptor, reason, True))  # type: ignore[arg-type]
        entry["status"] = "incomplete" if len(findings) > n_before else "complete"
        pairs.append(entry)
    return pairs, findings


# --------------------------------------------------------------------------------------------------
# Change model (for B1) and worker
# --------------------------------------------------------------------------------------------------


@dataclass
class BytecodeAnalysis:
    changed_classes: list[str]
    analyzed_classes: list[str]
    changes: list[ApiChange]
    pairs: list[dict[str, Any]]
    findings: list[OverrideFinding]
    exported: frozenset[str] | None
    base_model: ModuleModel = field(repr=False, default_factory=dict)
    cand_model: ModuleModel = field(repr=False, default_factory=dict)


def analyze_models(
    base_model: ModuleModel,
    cand_model: ModuleModel,
    changed_main_files: Sequence[str],
    *,
    exported: frozenset[str] | None = None,
    min_methods: int = MIN_DELEGATED_METHODS,
    min_fraction: float = MIN_DELEGATED_FRACTION,
) -> BytecodeAnalysis:
    changed = classes_of_sources(cand_model, changed_main_files) | classes_of_sources(base_model, changed_main_files)
    changed = {c for c in changed if not (cand_model.get(c) or base_model[c]).anonymous_or_local}
    analyzed = changed | subtypes(cand_model, changed) | subtypes(base_model, changed)
    analyzed = {c for c in analyzed if not (cand_model.get(c) or base_model[c]).anonymous_or_local}
    changes = diff_models(base_model, cand_model, analyzed, exported)
    pairs, findings = override_completeness(
        base_model, cand_model, focus=analyzed, min_methods=min_methods, min_fraction=min_fraction
    )
    return BytecodeAnalysis(
        changed_classes=sorted(changed),
        analyzed_classes=sorted(analyzed),
        changes=changes,
        pairs=pairs,
        findings=findings,
        exported=exported,
        base_model=base_model,
        cand_model=cand_model,
    )


def _counts(changes: Sequence[ApiChange]) -> dict[str, int]:
    def n(pred: Any) -> int:
        return sum(1 for c in changes if pred(c))

    return {
        "changes": len(changes),
        "breaking_exported_api": n(lambda c: c.counts_as_breaking),
        "breaking_any": n(lambda c: c.compat == "breaking"),
        "added": n(lambda c: c.change.endswith("_added") and c.change not in ("final_added", "abstract_added", "class_final_added", "class_abstract_added", "interface_added")),
        "removed": n(lambda c: c.change.endswith("_removed") and c.change not in ("final_removed", "abstract_removed", "class_final_removed", "class_abstract_removed", "interface_removed")),
        "descriptor_changed": n(lambda c: c.change in ("descriptor_changed", "field_type_changed")),
        "static_flips": n(lambda c: c.change in ("static_to_instance", "instance_to_static")),
        "visibility_increased": n(lambda c: c.change.endswith("visibility_increased")),
        "visibility_decreased": n(lambda c: c.change.endswith("visibility_decreased")),
        "final_added": n(lambda c: c.change in ("final_added", "class_final_added")),
        "final_removed": n(lambda c: c.change in ("final_removed", "class_final_removed")),
    }


def change_model_dict(analysis: BytecodeAnalysis, changed_main_files: Sequence[str] = ()) -> dict[str, Any]:
    """JSON-ready change model (schema `evoh.bytecode_change_model.v1`) for the B1 analyzer."""
    classes: dict[str, Any] = {}
    by_class: dict[str, list[dict[str, Any]]] = {}
    for c in analysis.changes:
        by_class.setdefault(c.cls, []).append(c.to_dict())
    for name in analysis.analyzed_classes:
        b, c = analysis.base_model.get(name), analysis.cand_model.get(name)
        status = "added" if b is None else "removed" if c is None else ("changed" if by_class.get(name) else "unchanged")
        classes[name] = {
            "status": status,
            "changed_source": name in analysis.changed_classes,
            "base": b.summary() if b else None,
            "candidate": c.summary() if c else None,
            "changes": by_class.get(name, []),
        }
    return {
        "schema": "evoh.bytecode_change_model.v1",
        "changed_main_files": list(changed_main_files),
        "exported_packages": sorted(analysis.exported) if analysis.exported is not None else None,
        "changed_classes": analysis.changed_classes,
        "analyzed_classes": analysis.analyzed_classes,
        "counts": _counts(analysis.changes),
        "classes": classes,
        "override_completeness": {
            "pairs": analysis.pairs,
            "findings": [f.to_dict() for f in analysis.findings],
        },
    }


class BytecodeApiWorker:
    """Always-on deterministic worker: `bytecode_api_delta` and `override_completeness` signals."""

    name = "bytecode_api"
    version = "1.0"
    kind = WorkerKind.DETERMINISTIC
    dispatch = Dispatch.ALWAYS

    def __init__(
        self,
        build_cache: BuildCache | None = None,
        *,
        min_delegated_methods: int = MIN_DELEGATED_METHODS,
        min_delegated_fraction: float = MIN_DELEGATED_FRACTION,
        javap_timeout_s: float = 120.0,
    ) -> None:
        self.build_cache = build_cache
        self.min_delegated_methods = min_delegated_methods
        self.min_delegated_fraction = min_delegated_fraction
        self.javap_timeout_s = javap_timeout_s

    def applicable(self, ctx: T1Context) -> bool:
        return bool(ctx.changed_main_files)

    def _cache(self, ctx: T1Context) -> BuildCache:
        return self.build_cache or BuildCache(Path(ctx.work_dir) / "build-cache", ctx.toolchain)

    def _config(self) -> dict[str, Any]:
        return {
            "worker": self.name,
            "version": self.version,
            "javap": "-p -s",
            "min_delegated_methods": self.min_delegated_methods,
            "min_delegated_fraction": self.min_delegated_fraction,
            "fail_on": "breaking change to exported accessible API",
        }

    def analyze(self, ctx: T1Context) -> tuple[BytecodeAnalysis | None, dict[str, Any]]:
        """Build (via the cache) and model base and candidate. Returns (analysis, meta)."""
        cache = self._cache(ctx)
        t0 = time.monotonic()
        base = cache.get(ctx.base_workspace, ctx.maven_module)
        cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
        meta: dict[str, Any] = {
            "build_seconds": round(time.monotonic() - t0, 3),
            "base_build": _build_meta(base),
            "candidate_build": _build_meta(cand),
        }
        if not (base.ok and cand.ok):
            return None, meta
        t1 = time.monotonic()
        jh = ctx.toolchain.java_home
        # Candidate build output is untrusted: javap runs in the kernel sandbox.
        base_model, cmds = run_javap_sandboxed(jh, base.classes_dir, timeout_s=self.javap_timeout_s)
        cand_model, cmds2 = run_javap_sandboxed(jh, cand.classes_dir, timeout_s=self.javap_timeout_s)
        meta["javap_commands"] = cmds + cmds2
        mod_src = Path(ctx.candidate_workspace) / (ctx.maven_module or "") / "src" / "main" / "java"
        exported = exported_packages(mod_src)
        analysis = analyze_models(
            base_model, cand_model, ctx.changed_main_files, exported=exported,
            min_methods=self.min_delegated_methods, min_fraction=self.min_delegated_fraction,
        )
        meta["analysis_seconds"] = round(time.monotonic() - t1, 3)
        return analysis, meta

    def change_model(self, ctx: T1Context) -> dict[str, Any]:
        analysis, meta = self.analyze(ctx)
        if analysis is None:
            return {"schema": "evoh.bytecode_change_model.v1", "error": "build failed", **meta}
        return change_model_dict(analysis, ctx.changed_main_files)

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        if not self.applicable(ctx):
            return T1Result(self.name, "skipped", detail="no changed main sources")
        config = self._config()
        try:
            analysis, meta = self.analyze(ctx)
        except Exception as exc:  # noqa: BLE001 - fail open (full-p-plan §3.3)
            return T1Result(self.name, "error", wall_seconds=round(time.monotonic() - t0, 3), detail=f"{type(exc).__name__}: {exc}")
        out_dir = Path(ctx.work_dir) / self.name
        out_dir.mkdir(parents=True, exist_ok=True)
        common = dict(producer=f"evoh-{self.name}", producer_version=self.version, config=config)
        if analysis is None:
            which = "base" if not meta["base_build"]["ok"] else "candidate"
            log = meta[f"{which}_build"]["log_path"]
            sigs = tuple(
                make_t1_signal(
                    ctx, signal_kind=kind, status=SignalStatus.INCONCLUSIVE, command="mvn -o test-compile; javap -p -s",
                    coverage="none: build failed", summary=f"{which} build failed", raw_log_path=log, **common,
                )
                for kind in ("bytecode_api_delta", "override_completeness")
            )
            return T1Result(self.name, "ok", sigs, wall_seconds=round(time.monotonic() - t0, 3), detail=f"{which} build failed")
        model = change_model_dict(analysis, ctx.changed_main_files)
        model_path = out_dir / "change_model.json"
        model_path.write_text(json.dumps(model, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        counts = model["counts"]
        breaking = [c for c in analysis.changes if c.counts_as_breaking]
        ordered = sorted(analysis.changes, key=lambda c: (not c.counts_as_breaking, c.compat != "breaking", c.cls, c.member))
        cmd = "javap -p -s (base and candidate BuildCache builds)"
        delta_summary = (
            f"classes={len(analysis.analyzed_classes)} changes={counts['changes']} "
            f"breaking_exported={counts['breaking_exported_api']} breaking_any={counts['breaking_any']} "
            f"added={counts['added']} removed={counts['removed']} descriptor_changed={counts['descriptor_changed']} "
            f"static_flips={counts['static_flips']} vis+={counts['visibility_increased']} vis-={counts['visibility_decreased']} "
            f"final+={counts['final_added']} final-={counts['final_removed']}"
        )
        if breaking:
            delta_summary += "; first: " + "; ".join(f"{c.cls}#{c.member or '<class>'} {c.change}" for c in breaking[:3])
        delta = make_t1_signal(
            ctx, signal_kind="bytecode_api_delta",
            status=SignalStatus.FAILED if breaking else SignalStatus.PASSED,
            command=cmd, coverage=f"{len(analysis.analyzed_classes)} classes (changed + in-module subtypes)",
            findings=[c.to_dict() for c in ordered], summary=delta_summary, raw_log_path=model_path, **common,
        )
        inc = [p for p in analysis.pairs if p.get("status") == "incomplete"]
        ov_summary = f"delegating_pairs={len(analysis.pairs)} incomplete={len(inc)} findings={len(analysis.findings)}"
        if analysis.findings:
            ov_summary += "; " + "; ".join(
                f"{f.subclass.rsplit('.', 1)[-1]} lacks {f.superclass.rsplit('.', 1)[-1]}#{f.method} ({f.reason})"
                for f in analysis.findings[:3]
            )
        pair_names = ", ".join(
            f"{p['subclass'].rsplit('.', 1)[-1]}->{p['superclass'].rsplit('.', 1)[-1]}" for p in analysis.pairs
        )
        override = make_t1_signal(
            ctx, signal_kind="override_completeness",
            status=SignalStatus.FAILED if analysis.findings else SignalStatus.PASSED,
            command=cmd,
            coverage=f"{len(analysis.pairs)} delegating subclass pairs touching changed classes"
            + (f" ({pair_names})" if pair_names else ""),
            findings=[f.to_dict() for f in analysis.findings],
            summary=ov_summary, raw_log_path=model_path, **common,
        )
        detail = f"build {meta['build_seconds']}s, analysis {meta['analysis_seconds']}s"
        return T1Result(
            self.name, "ok", (delta, override), wall_seconds=round(time.monotonic() - t0, 3), detail=detail,
            artifacts={"change_model": str(model_path)},
        )


def _build_meta(b: BuiltWorkspace) -> dict[str, Any]:
    return {"ok": b.ok, "wall_seconds": b.wall_seconds, "log_path": str(b.log_path), "source_fingerprint": b.source_fingerprint}
