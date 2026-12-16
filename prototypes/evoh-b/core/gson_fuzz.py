"""Gson differential behaviour fuzzing: a deterministic P3 T1 worker (full-p-plan §5.1).

Unit tests only exercise what their authors thought of. This worker asks a different question:
on the same seeded inputs, does the candidate's Gson behave like the task start state? It builds
both workspaces (`BuildCache`), compiles one harness-owned driver (`core/java/GsonFuzzDriver.java`)
against each build's classes, runs the same case file through both, and compares normalized
outcomes (a canonical value rendering, or exception classes plus a coarse message class).

- Inputs are grammar-generated JSON (strict and lenient syntax), type-shaped JSON for data binding,
  number/string/date texts, and mutations of all of them; seeded, so a task's candidates all see
  the same cases.
- Changed production classes map to entry-point groups (JsonReader -> reader/tree/binding ops,
  JsonWriter -> writer ops, TypeAdapters -> type adapters, ...). Unknown classes fall back to the
  general set; a share of every run always goes to the general set.
- A delta is a behaviour change, not necessarily a defect: bug-fix tasks are expected to change
  behaviour, refactors are not. Status is FAILED if any delta, PASSED if none, INCONCLUSIVE when a
  build or the driver fails (or too few cases ran). Up to N examples are reduced (chunk deletion,
  a few batched rounds through both builds) before reporting.
- Time is bounded: case count, input size, a per-case timeout, and a wall budget for the fuzz
  runs (builds are cached and reported separately).
- The driver is compiled against, and runs, candidate classes: `javac` and every driver JVM run in
  the kernel sandbox (`core/kernel_sandbox.py`) with the builds read-only and a private output
  directory per run.
- Library-specific: the worker is registered only when a calibration asks for it
  (`t1_calibration.LIBRARY_WORKERS`, `evoh t1-calibrate --with-worker gson_diff_fuzz`), and even then
  it runs only on candidates that change Gson production classes of a Gson workspace (`applicable`).
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import time
from typing import Any, Iterable, Mapping, Sequence

from .kernel_sandbox import KernelSandboxUnavailable, copy_output_file, run_untrusted
from .records import SignalStatus
from .t1_base import (
    BuildCache,
    BuiltWorkspace,
    Dispatch,
    T1Context,
    T1Result,
    WorkerKind,
    java_class_of_source,
    jdk_env,
    make_t1_signal,
)

WORKER_NAME = "gson_diff_fuzz"
WORKER_VERSION = "1.0"
SIGNAL_KIND = "gson_diff_fuzz"
DRIVER_SOURCE = Path(__file__).resolve().parent / "java" / "GsonFuzzDriver.java"
JAVA_PROPS = ("-Duser.timezone=UTC", "-Duser.language=en", "-Duser.country=US", "-Dfile.encoding=UTF-8")


@dataclass(frozen=True)
class FuzzConfig:
    seed: int = 0
    max_cases: int = 6000
    max_input_len: int = 2048
    general_share: float = 0.15  # of max_cases, always spent on the general entry-point set
    time_budget_s: float = 30.0  # per driver run (base and candidate run in parallel)
    case_timeout_ms: int = 2000
    max_examples: int = 10
    minimize_examples: int = 10
    minimize_rounds: int = 8
    minimize_candidates: int = 40
    minimize_budget_s: float = 10.0
    min_compared_fraction: float = 0.5
    javac_release: str = "11"
    jvm_args: tuple[str, ...] = ("-Xss8m", "-Xmx512m", "-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1")


# --------------------------------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OpSpec:
    name: str
    kind: str  # json | number | string | date | millis
    groups: frozenset[str]
    type_name: str = ""  # Java type for data-binding ops (drives shaped inputs)


def _ops() -> dict[str, OpSpec]:
    ops: dict[str, OpSpec] = {}

    def add(name: str, kind: str, *groups: str, type_name: str = "") -> None:
        prev = ops.get(name)
        g = frozenset(groups) | (prev.groups if prev else frozenset())
        ops[name] = OpSpec(name, kind, g, type_name)

    for st in ("lenient", "legacy", "strict"):
        add(f"rd.tok.{st}", "json", "reader")
        add(f"rd.path.{st}", "json", "reader")
    for st in ("lenient", "strict"):
        for n in ("2", "3"):
            add(f"rd.skip.{n}.{st}", "json", "reader")
        for mode in ("double", "long", "int"):
            add(f"rd.num.{mode}.{st}", "json", "reader", "numbers")
    for combo in (
        "strict.compact.nonulls.nohtml.lazy",
        "lenient.pretty.nulls.html.lazy",
        "legacy.compact.nulls.html.raw",
        "lenient.compact.nonulls.nohtml.dbl",
        "strict.compact.nulls.nohtml.lng",
    ):
        add(f"wr.copy.{combo}", "json", "writer")
    for st in ("strict", "lenient", "legacy"):
        add(f"wr.num.{st}", "number", "writer", "numbers")
    for h in ("html", "nohtml"):
        add(f"wr.str.{h}", "string", "writer")
    for st, nulls in (("strict", "nulls"), ("lenient", "nonulls")):
        add(f"tw.copy.{st}.{nulls}", "json", "tree_writer")
    for st in ("strict", "lenient"):
        add(f"tw.num.{st}", "number", "tree_writer", "numbers")
    for name in ("tr.parse", "tr.strict", "tr.stream"):
        add(name, "json", "tree")
    add("tr.reader", "json", "tree_reader")
    for mode in ("double", "long"):
        add(f"tr.readnum.{mode}", "json", "tree_reader", "numbers")
    add("pr", "number", "primitive", "numbers")

    core_types = ("Object", "String", "int", "Integer", "long", "double", "Double", "boolean", "BigDecimal",
                  "BigInteger", "Number", "Map<String,Object>", "List<Object>", "Pojo", "JsonElement")
    for t in core_types:
        add(f"gs.from.def.{t}", "json", "binding", type_name=t)
    for cfg in ("len", "str"):
        for t in ("Object", "Map<String,Object>", "List<Object>", "Pojo", "JsonElement", "String", "double"):
            add(f"gs.from.{cfg}.{t}", "json", "binding", type_name=t)
    for cfg in ("lazy", "bigd", "lod"):
        for t in ("Object", "Number", "List<Object>", "Map<String,Object>"):
            add(f"gs.from.{cfg}.{t}", "json", "numbers", type_name=t)
    for cfg in ("def", "spec", "lstr"):
        add(f"gs.num.{cfg}", "number", "numbers", "typeadapters", "binding_out")
    for t in ("float", "short", "byte", "char", "Character", "LazilyParsedNumber"):
        add(f"gs.from.def.{t}", "json", "numbers", "typeadapters", type_name=t)
    collection_types = (
        "int[]", "long[]", "double[]", "boolean[]", "char[]", "byte[]", "String[]", "Object[]", "int[][]",
        "List<Integer>", "List<Long>", "List<String>", "Set<String>", "Queue<Integer>", "LinkedList<Double>",
        "ArrayDeque<String>", "Collection<BigDecimal>", "Map<String,Integer>", "Map<Integer,String>",
        "Map<Double,String>", "Map<Boolean,Long>", "SortedMap<String,Integer>", "Map<String,List<Double>>",
        "Map<List<Integer>,String>", "List<Map<String,Long>>", "Pojo[]",
    )
    for t in collection_types:
        add(f"gs.from.def.{t}", "json", "collections", type_name=t)
    for cfg in ("def", "cmk"):
        for t in ("int[]", "List<Integer>", "Map<String,Integer>", "Map<Integer,String>", "Map<List<Integer>,String>", "String[]", "Object[]"):
            add(f"gs.rt.{cfg}.{t}", "json", "collections", "binding_out", type_name=t)
    adapter_types = ("AtomicInteger", "AtomicLong", "AtomicBoolean", "AtomicIntegerArray", "AtomicLongArray", "BitSet",
                     "UUID", "Currency", "Locale", "URI", "URL", "StringBuilder", "StringBuffer", "Calendar", "Color",
                     "Character", "short", "byte", "float", "char", "Integer", "long", "boolean", "String", "BigDecimal", "BigInteger")
    for t in adapter_types:
        add(f"gs.from.def.{t}", "json", "typeadapters", type_name=t)
    for t in ("AtomicIntegerArray", "BitSet", "Calendar", "Locale", "URI", "URL", "UUID", "Currency", "Color", "char", "short", "float"):
        add(f"gs.rt.def.{t}", "json", "typeadapters", "binding_out", type_name=t)
    for t in ("int", "short", "byte", "Integer", "long", "double", "float", "Number", "BigDecimal", "boolean", "char", "String"):
        add(f"gs.tree.def.{t}", "json", "typeadapters", "binding_tree", type_name=t)
    for cfg in ("def", "nohtml"):
        add(f"gs.str.{cfg}", "string", "typeadapters", "binding_out")
    for cfg in ("def", "pretty", "nohtml", "spec", "lstr"):
        for t in ("Object", "Map<String,Object>", "List<Object>", "Pojo", "Double", "double[]", "String", "long"):
            add(f"gs.rt.{cfg}.{t}", "json", "binding_out", type_name=t)
    for t in ("Object", "JsonElement", "Pojo", "List<Object>", "Map<String,Object>", "Holder"):
        add(f"gs.tree.def.{t}", "json", "binding_tree", type_name=t)
    for cfg in ("def", "len", "str"):
        add(f"gs.holder.{cfg}", "json", "treeadapter", type_name="Holder")
    add("gs.from.def.List<Holder>", "json", "treeadapter", type_name="List<Holder>")
    for api in ("parser", "object", "element", "holder", "adapter", "elemadapter", "stream", "pojo"):
        add(f"io.{api}", "json", "io")
    for api in ("holder", "adapter"):
        add(f"io.{api}", "json", "treeadapter")
    add("dt.iso", "date", "dates")
    for cfg in ("def", "date"):
        add(f"dt.gson.{cfg}", "date", "dates")
        add(f"dt.millis.{cfg}", "millis", "dates")
        add(f"gs.from.{cfg}.Date", "json", "dates", type_name="Date")
    for name in ("gs.from.def.Pojo", "gs.from.len.Pojo", "gs.rt.def.Pojo", "gs.rt.pretty.Pojo", "gs.from.def.Pojo[]", "gs.tree.def.Pojo", "io.pojo"):
        add(name, ops[name].kind if name in ops else "json", "reflective", type_name=ops[name].type_name if name in ops else "Pojo")
    return ops


OPS: dict[str, OpSpec] = _ops()
ALL_GROUPS: frozenset[str] = frozenset(g for op in OPS.values() for g in op.groups)

# Changed production class -> entry-point groups. Prefix rules (ending in ".") match packages.
_P = "com.google.gson."
CLASS_GROUPS: dict[str, tuple[str, ...]] = {
    _P + "stream.JsonReader": ("reader", "tree", "binding", "numbers", "io"),
    _P + "stream.JsonWriter": ("writer", "binding_out", "tree_writer"),
    _P + "stream.JsonScope": ("reader", "writer"),
    _P + "stream.JsonToken": ("reader", "tree_reader"),
    _P + "stream.MalformedJsonException": ("reader", "tree"),
    _P + "JsonParser": ("tree", "io"),
    _P + "JsonStreamParser": ("tree", "io"),
    _P + "JsonElement": ("tree", "tree_reader", "binding_tree", "primitive"),
    _P + "JsonObject": ("tree", "tree_reader", "binding_tree"),
    _P + "JsonArray": ("tree", "tree_reader", "binding_tree"),
    _P + "JsonNull": ("tree", "binding_tree"),
    _P + "JsonPrimitive": ("primitive", "tree", "binding_tree"),
    _P + "internal.bind.JsonTreeWriter": ("tree_writer", "binding_tree"),
    _P + "internal.bind.JsonTreeReader": ("tree_reader", "binding_tree"),
    _P + "internal.bind.JsonElementTypeAdapter": ("tree", "binding_tree", "io"),
    _P + "internal.bind.TypeAdapters": ("typeadapters", "binding", "binding_out", "binding_tree", "numbers"),
    _P + "internal.bind.ArrayTypeAdapter": ("collections", "binding_out"),
    _P + "internal.bind.CollectionTypeAdapterFactory": ("collections", "binding_out"),
    _P + "internal.bind.MapTypeAdapterFactory": ("collections", "binding_out"),
    _P + "internal.bind.ObjectTypeAdapter": ("numbers", "binding", "binding_out"),
    _P + "internal.bind.NumberTypeAdapter": ("numbers", "binding"),
    _P + "internal.LazilyParsedNumber": ("numbers", "primitive", "tree_writer"),
    _P + "internal.NumberLimits": ("numbers", "reader", "primitive"),
    _P + "ToNumberPolicy": ("numbers",),
    _P + "internal.bind.DefaultDateTypeAdapter": ("dates",),
    _P + "internal.bind.util.ISO8601Utils": ("dates",),
    _P + "internal.sql.": ("dates",),
    _P + "internal.PreJava9DateFormatProvider": ("dates",),
    _P + "internal.bind.TreeTypeAdapter": ("treeadapter", "io"),
    _P + "internal.Streams": ("io", "tree", "treeadapter"),
    _P + "internal.bind.ReflectiveTypeAdapterFactory": ("reflective", "binding"),
    _P + "internal.bind.TypeAdapterRuntimeTypeWrapper": ("reflective", "binding_out", "collections"),
    _P + "internal.ConstructorConstructor": ("reflective", "collections"),
    _P + "internal.LinkedTreeMap": ("binding", "numbers", "tree"),
    _P + "internal.bind.EnumTypeAdapter": ("typeadapters",),
    _P + "internal.Primitives": ("typeadapters", "binding"),
    _P + "internal.GsonTypes": ("collections", "binding"),
    _P + "internal.Excluder": ("reflective",),
    _P + "FieldNamingPolicy": ("reflective",),
    _P + "LongSerializationPolicy": ("numbers", "binding_out"),
    _P + "FormattingStyle": ("writer", "binding_out"),
    _P + "Strictness": ("reader", "writer", "binding"),
}


PRIMARY_WEIGHT = 3.0


def groups_for_classes(classes: Iterable[str]) -> tuple[dict[str, float], tuple[str, ...]]:
    """(group -> weight, unmapped classes). A class's first group is its primary entry point and
    weighs `PRIMARY_WEIGHT`; no mapped class at all means the general set (every group, weight 1)."""
    groups: dict[str, float] = {}
    unmapped: list[str] = []
    for cls in classes:
        outer = cls.split("$", 1)[0]
        hit = CLASS_GROUPS.get(outer)
        if hit is None:
            hit = next((g for k, g in CLASS_GROUPS.items() if k.endswith(".") and outer.startswith(k)), None)
        if hit is None:
            unmapped.append(cls)
            continue
        for i, g in enumerate(hit):
            groups[g] = max(groups.get(g, 0.0), PRIMARY_WEIGHT if i == 0 else 1.0)
    if not groups:
        return {g: 1.0 for g in sorted(ALL_GROUPS)}, tuple(unmapped)
    return groups, tuple(unmapped)


# --------------------------------------------------------------------------------------------------
# Input generation
# --------------------------------------------------------------------------------------------------

EDGE_NUMBERS: tuple[str, ...] = (
    "0", "-0", "1", "-1", "0.0", "-0.0", "1.0", "1.5", "-2.25", "3.141592653589793", "10", "100", "007", "-01",
    "00.5", ".5", "1.", "+1", "1e5", "1E5", "1e+5", "1e-7", "2.5E-3", "1e309", "-1e309", "1e-400", "4.9E-324",
    "1.7976931348623157E308", "2147483647", "2147483648", "-2147483648", "-2147483649", "9223372036854775807",
    "9223372036854775808", "-9223372036854775808", "-9223372036854775809", "18446744073709551616",
    "123456789012345678901234567890", "0.1000000000000000055511151231257827", "1e10000", "0e0", "0x1F",
    "NaN", "-NaN", "Infinity", "-Infinity", "+Infinity", "1_000", "1e", "1e+", "-", "--1", " 1 ", "1 2", "",
    "127", "128", "-129", "32767", "32768", "65535", "1.0E7", "12345678.9", "1.0e-5", "9007199254740993",
)
_STR_CHARS = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.,:;!?/" * 3
    + "\"\\'<>&=\t\n\r\b\f\u0000\u001f\u007f\u00e9\u2028\u2029\ufeff\U0001f600\u4e2d"
)
_ESCAPES = ("\\n", "\\t", "\\\"", "\\\\", "\\/", "\\b", "\\f", "\\r", "\\u0041", "\\u00e9", "\\u2028", "\\ud83d\\ude00",
            "\\ud800", "\\udc00", "\\u12", "\\x41", "\\'", "\\u0000")
DATE_SEEDS: tuple[str, ...] = (
    "2026-12-05", "2026-12-05T10:15:30", "2026-12-05T10:15:30Z", "2026-12-05T10:15:30.123Z",
    "2026-12-05T10:15:30+01:00", "2026-12-05T10:15:30-08:00", "2026-12-05T10:15:30+0100", "2026-12-05T10:15:30+01",
    "2026-12-05T10:15:30.123456789Z", "2026-12-05T10:15Z", "2026-12-05T10Z", "20261205T101530Z", "2026-12-05T10:15:30z",
    "2026-12-05T10:15:30+25:00", "2026-12-05T10:15:30+01:60", "2026-12-05T10:15:30-00:00", "2026-12-05T10:15:30+00",
    "2026-13-01", "2026-02-30", "2026-12-05T24:00:00Z", "2026-12-05T10:15:60Z", "0000-01-01T00:00:00Z",
    "-0001-01-01", "2026-12-05T10:15:30.Z", "2026-12-05T10:15:30.1234+05:30", "2026-12-05 10:15:30", "Dec 5, 2026",
    "Dec 5, 2026, 10:15:30\u202fAM", "Dec 5, 2026 10:15:30 AM", "2026-12-05T10:15:30GMT", "", "x", "2026", "2026-12",
)
MILLIS_SEEDS: tuple[str, ...] = ("0", "-1", "1796470235009", "253402300799999", "-62135596800000", "9223372036854775807", "-9223372036854775808", "1e3", "x")
STRING_SEEDS: tuple[str, ...] = ("", " ", "a", "<script>&amp;'\"", "\u2028\u2029", "\u0000", "\\", "\ud800", "\udc00x", "\U0001f600", "=", "null", "true", "1", "</", "\t\n\r", "é" * 40)
JSON_SEEDS: tuple[str, ...] = (
    "", " ", "null", "true", "false", "0", "-0", "1.5", "\"\"", "\"a\"", "[]", "{}", "[[]]", "{\"a\":{}}", "[1,2,3]",
    "{\"a\":1,\"b\":[true,false,null],\"c\":\"x\"}", "{\"a\":1,\"a\":2}", "[1e309]", "[-0.0]", "[9223372036854775808]",
    "[\"\\u2028\\u2029\"]", "[\"\\ud800\"]", "{\"\":\"\"}", "[1,]", "[,1]", "[1,,2]", "{\"a\":1,}", "{a:1}", "{'a':'b'}",
    "{\"a\"=1}", "{\"a\"=>1}", "[1;2]", "{\"a\":1;\"b\":2}", "[NaN, Infinity, -Infinity]", ")]}'\n[1]", "\ufeff[1]",
    "// c\n[1]", "# c\n[1]", "/* c */[1]", "[1] [2]", "1 2", "\"a\" \"b\"", "[\"a\\x\"]", "[tru]", "[nul]", "[01]",
    "{\"a\":}", "{\"a\"}", "[", "]", "{", "}", "\"unterminated", "[\"\t\"]", "'single'", "unquoted", "[\"a\"\n,\"b\"]",
    "[" * 255 + "]" * 255, "[" * 256 + "]" * 256, "{\"a\":" * 300 + "1" + "}" * 300, "[" * 40 + "1" + "]" * 40,
    "{\"a\":1,\"b\":2,\"c\":3,\"d\":4,\"e\":5,\"f\":6,\"g\":7,\"h\":8,\"i\":9,\"j\":10,\"k\":11,\"l\":12}",
)


def _rand_string(rng: random.Random, max_len: int = 12) -> str:
    return "".join(rng.choice(_STR_CHARS) for _ in range(rng.randint(0, max_len)))


class JsonGen:
    """Seeded grammar-based JSON generator; `lenient` adds Gson's lenient syntax extensions."""

    def __init__(self, rng: random.Random, *, lenient: bool = False, max_depth: int = 6) -> None:
        self.rng = rng
        self.lenient = lenient
        self.max_depth = max_depth

    def ws(self) -> str:
        r = self.rng.random()
        if r < 0.7:
            return ""
        if self.lenient and r > 0.97:
            return self.rng.choice(("/* c */", "// c\n", "# c\n"))
        return self.rng.choice((" ", "\n", "\t", "\r\n", "  "))

    def number(self) -> str:
        r = self.rng.random()
        if r < 0.35:
            n = self.rng.choice(EDGE_NUMBERS)
            if n.strip() and (self.lenient or re.fullmatch(r"-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?", n)):
                return n
        if r < 0.6:
            return str(self.rng.randint(-1000, 1000))
        if r < 0.75:
            return str(self.rng.randint(-(2**70), 2**70))
        if r < 0.9:
            return repr(self.rng.uniform(-1e6, 1e6))
        return f"{self.rng.randint(1, 9)}.{self.rng.randint(0, 999)}e{self.rng.choice(('', '+', '-'))}{self.rng.randint(0, 400)}"

    def string_body(self) -> str:
        parts = []
        for _ in range(self.rng.randint(0, 6)):
            if self.rng.random() < 0.25:
                parts.append(self.rng.choice(_ESCAPES))
            else:
                c = self.rng.choice(_STR_CHARS)
                parts.append({"\"": "\\\"", "\\": "\\\\"}.get(c, c) if self.rng.random() < 0.9 or c not in "\"\\" else c)
        return "".join(parts)

    def string(self) -> str:
        if self.lenient and self.rng.random() < 0.2:
            return "'" + self.string_body().replace("'", "") + "'"
        if self.lenient and self.rng.random() < 0.1:
            return self.rng.choice(("abc", "x1", "key", "true_", "nulls", "a.b", "-", "1a"))
        return '"' + self.string_body() + '"'

    def name(self) -> str:
        if self.lenient and self.rng.random() < 0.2:
            return self.rng.choice(("a", "b", "key", "x_1", "'q'"))
        return '"' + self.rng.choice(("a", "b", "c", "", "a", "name", "\\u0061", "h", "f", "g", "m")) + '"'

    def value(self, depth: int = 0) -> str:
        r = self.rng.random()
        container = 0.45 if depth < self.max_depth else 0.0
        if r < container / 2:
            return self.array(depth)
        if r < container:
            return self.obj(depth)
        r = self.rng.random()
        if r < 0.35:
            return self.number()
        if r < 0.7:
            return self.string()
        if self.lenient and r < 0.75:
            return self.rng.choice(("NaN", "Infinity", "-Infinity"))
        return self.rng.choice(("true", "false", "null"))

    def array(self, depth: int) -> str:
        items = [self.ws() + self.value(depth + 1) + self.ws() for _ in range(self.rng.randint(0, 5))]
        sep = ";" if self.lenient and self.rng.random() < 0.15 else ","
        body = sep.join(items)
        if self.lenient and self.rng.random() < 0.15:
            body += ","
        return "[" + body + "]"

    def obj(self, depth: int) -> str:
        members = []
        for _ in range(self.rng.randint(0, 5)):
            colon = self.rng.choice(("=", "=>")) if self.lenient and self.rng.random() < 0.15 else ":"
            members.append(self.ws() + self.name() + self.ws() + colon + self.ws() + self.value(depth + 1))
        sep = ";" if self.lenient and self.rng.random() < 0.15 else ","
        return "{" + sep.join(members) + "}"

    def document(self) -> str:
        doc = self.ws() + self.value(0) + self.ws()
        if self.lenient:
            r = self.rng.random()
            if r < 0.05:
                doc = ")]}'\n" + doc
            elif r < 0.1:
                doc = doc + " " + self.value(1)
            elif r < 0.13:
                doc = "\ufeff" + doc
        return doc


_MUTATION_CHARS = "{}[],:\"'\\/#=;nNtfeE.-+0123456789 \n\u0000\u2028a"


def mutate(rng: random.Random, text: str, max_len: int) -> str:
    """1-3 random mutations: delete/insert/replace/duplicate/truncate/swap/wrap/number edge."""
    s = text
    for _ in range(rng.randint(1, 3)):
        n = len(s)
        op = rng.randrange(9)
        i = rng.randint(0, n) if n else 0
        if op == 0 and n:
            s = s[: min(i, n - 1)] + s[min(i, n - 1) + 1 :]
        elif op == 1:
            s = s[:i] + rng.choice(_MUTATION_CHARS) + s[i:]
        elif op == 2 and n:
            j = min(i, n - 1)
            s = s[:j] + rng.choice(_MUTATION_CHARS) + s[j + 1 :]
        elif op == 3 and n:
            j = rng.randint(i, min(n, i + 16))
            s = s[:j] + s[i:j] + s[j:]
        elif op == 4 and n:
            s = s[: rng.randint(0, n)]
        elif op == 5 and n > 1:
            j = rng.randint(0, n - 2)
            s = s[:j] + s[j + 1] + s[j] + s[j + 2 :]
        elif op == 6:
            k = rng.choice((1, 2, 5, 60, 254, 256))
            s = "[" * k + s + "]" * k
        elif op == 7:
            m = re.search(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", s[i:])
            if m:
                a, b = i + m.start(), i + m.end()
                s = s[:a] + rng.choice(EDGE_NUMBERS) + s[b:]
        else:
            s = s.replace('"', "'", 1) if rng.random() < 0.5 else s + rng.choice((" x", ",", "]", "}", " 1", "/*"))
    return s[:max_len]


def _scalar_for(t: str, rng: random.Random, g: JsonGen) -> str:
    if t in ("int", "Integer", "long", "short", "byte", "double", "Double", "float", "BigDecimal", "BigInteger", "Number",
             "LazilyParsedNumber", "AtomicInteger", "AtomicLong"):
        r = rng.random()
        if r < 0.15:
            return '"' + g.number() + '"'
        return g.number()
    if t in ("boolean", "AtomicBoolean"):
        return rng.choice(("true", "false", '"true"', '"FALSE"', "1", "0", '"yes"', "null"))
    if t in ("char", "Character"):
        return rng.choice(('"a"', '""', '"ab"', '"\\u00e9"', "1", '"\\ud83d\\ude00"', "null", '"\\n"'))
    if t == "UUID":
        return rng.choice(('"123e4567-e89b-12d3-a456-426614174000"', '"0-0-0-0-0"', '"x"', '"123e4567e89b12d3a456426614174000"', "1"))
    if t == "Currency":
        return rng.choice(('"USD"', '"EUR"', '"XYZ"', '"usd"', '""', "1"))
    if t == "Locale":
        return rng.choice(('"en_US"', '"de"', '"en_US_POSIX"', '"zh_CN_#Hans"', '""', '"_US"', '"en__var"', "1"))
    if t in ("URI", "URL"):
        return rng.choice(('"http://example.com/a?b=1#c"', '"null"', "null", '"not a url"', '"mailto:a@b.c"', '"file:///tmp/x"', '"http://[::1]:80/"', '""', '"http://exa mple.com"', "1"))
    if t == "Color":
        return rng.choice(('"RED"', '"blue"', '"BLUE"', '"purple"', "1", "null", '"GREEN"'))
    if t == "Date":
        return '"' + rng.choice(DATE_SEEDS) + '"' if rng.random() < 0.9 else str(rng.randint(-10**12, 10**13))
    if t == "Calendar":
        fields = ["year", "month", "dayOfMonth", "hourOfDay", "minute", "second"]
        rng.shuffle(fields)
        return "{" + ",".join(f'"{f}":{rng.randint(-1, 2030)}' for f in fields[: rng.randint(0, 6)]) + "}"
    if t in ("String", "StringBuilder", "StringBuffer"):
        return rng.choice((g.string(), g.number(), "true", "null"))
    return g.value(1)


_TYPE_ARGS_RE = re.compile(r"^([\w.]+)<(.*)>$")


def _split_args(s: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for c in s:
        if c == "," and depth == 0:
            out.append(cur)
            cur = ""
            continue
        depth += c == "<"
        depth -= c == ">"
        cur += c
    out.append(cur)
    return out


def shaped_json(t: str, rng: random.Random, g: JsonGen, depth: int = 0) -> str:
    """A JSON text roughly of Java type `t` (with occasional wrong-typed parts)."""
    if depth > 4 or rng.random() < 0.06:
        return g.value(2)
    if t.endswith("[]"):
        el = t[:-2]
        return "[" + ",".join(shaped_json(el, rng, g, depth + 1) for _ in range(rng.randint(0, 5))) + "]"
    m = _TYPE_ARGS_RE.match(t)
    if m:
        raw, args = m.group(1), _split_args(m.group(2))
        if raw.endswith("Map"):
            k, v = args
            if k == "String" or rng.random() < 0.3:
                keys = {"Integer": ("1", "-2", "007", "x", "1.0"), "Double": ("1.5", "1", "NaN", "x"), "Boolean": ("true", "false", "TRUE", "1")}.get(k, ("a", "b", "", "a", "1"))
                items = [f'"{rng.choice(keys)}":{shaped_json(v, rng, g, depth + 1)}' for _ in range(rng.randint(0, 4))]
                return "{" + ",".join(items) + "}"
            pairs = [f"[{shaped_json(k, rng, g, depth + 1)},{shaped_json(v, rng, g, depth + 1)}]" for _ in range(rng.randint(0, 3))]
            return "[" + ",".join(pairs) + "]"
        el = args[0]
        return "[" + ",".join(shaped_json(el, rng, g, depth + 1) for _ in range(rng.randint(0, 5))) + "]"
    if t == "Pojo":
        fields = {"a": "int", "b": "long", "c": "double", "d": "String", "e": "Integer", "f": "List<Integer>",
                  "g": "Map<String,Double>", "h": "Pojo", "i": "boolean", "j": "BigDecimal", "k": "char", "l": "int[]", "m": "Color"}
        names = list(fields)
        rng.shuffle(names)
        items = [f'"{n}":{shaped_json(fields[n], rng, g, depth + 1)}' for n in names[: rng.randint(0, 6)]]
        if rng.random() < 0.15:
            items.append(f'"zz":{g.value(2)}')
        return "{" + ",".join(items) + "}"
    if t == "Holder":
        return rng.choice(('{"fail":1}', g.value(1), "null", '"h"'))
    if t in ("AtomicIntegerArray", "AtomicLongArray"):
        return "[" + ",".join(g.number() for _ in range(rng.randint(0, 4))) + "]"
    if t == "BitSet":
        return "[" + ",".join(rng.choice(("0", "1", "true", "false", '"1"', "2", "null")) for _ in range(rng.randint(0, 6))) + "]"
    if t in ("Object", "JsonElement", "JsonObject", "JsonArray", "JsonPrimitive"):
        return g.value(depth)
    return _scalar_for(t, rng, g)


def _gen_input(op: OpSpec, rng: random.Random, cfg: FuzzConfig) -> str:
    lenient = rng.random() < 0.35
    g = JsonGen(rng, lenient=lenient)
    r = rng.random()
    if op.kind == "json":
        base = shaped_json(op.type_name, rng, g) if op.type_name and r < 0.75 else g.document()
        return mutate(rng, base, cfg.max_input_len) if rng.random() < 0.4 else base[: cfg.max_input_len]
    if op.kind == "number":
        base = rng.choice(EDGE_NUMBERS) if r < 0.4 else JsonGen(rng, lenient=True).number()
        return mutate(rng, base, 64) if rng.random() < 0.3 else base
    if op.kind == "string":
        return _rand_string(rng, 24)
    if op.kind == "date":
        base = rng.choice(DATE_SEEDS)
        return mutate(rng, base, 64) if rng.random() < 0.5 else base
    if op.kind == "millis":
        return rng.choice(MILLIS_SEEDS) if r < 0.3 else str(rng.randint(-(2**45), 2**45))
    raise ValueError(op.kind)


def _seeds(op: OpSpec) -> tuple[str, ...]:
    return {"json": JSON_SEEDS, "number": EDGE_NUMBERS, "string": STRING_SEEDS, "date": DATE_SEEDS, "millis": MILLIS_SEEDS}[op.kind]


@dataclass(frozen=True)
class FuzzCase:
    case_id: str
    op: str
    input: str


def _allocate(weights: Mapping[str, float], n: int) -> Counter[str]:
    """Largest-remainder split of `n` cases over ops in proportion to their weights."""
    out: Counter[str] = Counter()
    total = sum(weights.values())
    if n <= 0 or total <= 0:
        return out
    exact = {op: n * w / total for op, w in weights.items()}
    for op, x in exact.items():
        out[op] = int(x)
    rest = n - sum(out.values())
    for op in sorted(exact, key=lambda o: (-(exact[o] - int(exact[o])), o))[:rest]:
        out[op] += 1
    return out


def plan_cases(groups: Mapping[str, float] | Iterable[str], cfg: FuzzConfig = FuzzConfig()) -> list[FuzzCase]:
    """Deterministic case list: `general_share` of `max_cases` over every op, the rest over the ops
    of `groups` (weighted by their best group weight); seeds first, then generated and mutated
    inputs; ops interleaved round-robin so a deadline cut never starves an op."""
    weights = dict(groups) if isinstance(groups, Mapping) else {g: 1.0 for g in groups}
    mapped = {n: max(weights.get(g, 0.0) for g in o.groups) for n, o in OPS.items() if o.groups & weights.keys()}
    general = set(weights) == set(ALL_GROUPS) and len(set(weights.values())) == 1
    n_general = cfg.max_cases if general or not mapped else int(round(cfg.max_cases * cfg.general_share))
    budget = _allocate({n: 1.0 for n in OPS}, n_general) + _allocate(mapped, cfg.max_cases - n_general)
    per_op: dict[str, list[str]] = {}
    for name in sorted(budget):
        op = OPS[name]
        k = budget[name]
        rng = random.Random(f"{cfg.seed}:{name}")
        seeds = list(_seeds(op))
        rng.shuffle(seeds)
        inputs: list[str] = []
        seen: set[str] = set()
        for s in seeds[: max(1, k // 3)]:
            if s not in seen and len(inputs) < k:
                inputs.append(s)
                seen.add(s)
        tries = 0
        while len(inputs) < k and tries < 20 * k:
            tries += 1
            s = _gen_input(op, rng, cfg)
            if s not in seen:
                inputs.append(s)
                seen.add(s)
        per_op[name] = inputs
    cases: list[FuzzCase] = []
    names = sorted(per_op)
    idx = 0
    while any(per_op.values()):
        for name in names:
            if per_op[name]:
                cases.append(FuzzCase(f"{idx:06d}", name, per_op[name].pop(0)))
                idx += 1
    return cases


def encode_input(s: str) -> str:
    return s.encode("utf-16-be", "surrogatepass").hex()


def write_cases(cases: Sequence[FuzzCase], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(f"{c.case_id}\t{c.op}\t{encode_input(c.input)}\n")
    return path


# --------------------------------------------------------------------------------------------------
# Outcomes
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    kind: str  # V value | P partial value then error | E error | T timeout
    value: str = ""
    error: str = ""

    @property
    def exception_chain(self) -> str:
        return self.error.split("|", 1)[0]

    @property
    def message(self) -> str:
        return self.error.split("|", 1)[1] if "|" in self.error else ""

    def normalized(self) -> tuple[str, str, str, str]:
        return (self.kind, self.value, self.exception_chain, coarse_message(self.message) if self.error else "")

    def render(self) -> str:
        """Display form (raw message; comparisons use `normalized()`)."""
        if self.kind == "T":
            return "timeout"
        if self.kind == "V":
            return self.value
        return (f"{self.value} !! " if self.value else "") + f"{self.exception_chain}: {self.message}"


def diff_window(a: str, b: str, limit: int) -> tuple[str, str]:
    """Both strings cut to the same `limit`-wide window, starting shortly before their first
    difference, so long renderings still show what changed."""
    if len(a) <= limit and len(b) <= limit:
        return a, b
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    start = max(0, i - limit // 4)

    def cut(s: str) -> str:
        return ("…" if start else "") + s[start : start + limit] + (f"…(+{len(s) - start - limit})" if start + limit < len(s) else "")

    return cut(a), cut(b)


_MSG_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"See https?://\S+"), ""),
    (re.compile(r"\s*at line \d+ column \d+ path \S*"), ""),
    (re.compile(r";?\s*at path \S*"), ""),
    (re.compile(r"\bpath \$\S*"), "path"),
    # "Expected a long but was <value>" (unquoted); token names (BEGIN_OBJECT, STRING) are kept
    (re.compile(r"(but was) (?![A-Z_]{3,}\b).*"), r"\1 <v>"),
    (re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|\[[^\]]*\]"), "<v>"),
    (re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"), "#"),
)


def coarse_message(msg: str, words: int = 8) -> str:
    """Message class: locations, paths, quoted values and numbers removed; first `words` words."""
    m = msg or ""
    for rx, rep in _MSG_RULES:
        m = rx.sub(rep, m)
    return " ".join(m.lower().split()[:words])


def parse_driver_output(text: str) -> tuple[dict[str, Outcome], str]:
    """(outcomes by case id, end marker: `end` | `deadline` | `too-many-timeouts` | `missing`)."""
    out: dict[str, Outcome] = {}
    marker = "missing"
    for line in text.splitlines():
        if line.startswith("#"):
            marker = line[1:].strip()
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            continue
        out[parts[0]] = Outcome(parts[1], parts[2], parts[3])
    return out, marker


def classify_delta(base: Outcome, cand: Outcome) -> str | None:
    if base.normalized() == cand.normalized():
        return None
    if "T" in (base.kind, cand.kind):
        return "timeout"
    if base.kind == "V" and cand.kind == "V":
        return "value_changed"
    if base.kind == "V":
        return "value_to_exception"
    if cand.kind == "V":
        return "exception_to_value"
    if base.value != cand.value:
        return "value_changed" if base.kind == cand.kind == "P" else "partial_changed"
    if base.exception_chain != cand.exception_chain:
        return "exception_changed"
    return "message_changed"


@dataclass(frozen=True)
class Delta:
    case: FuzzCase
    base: Outcome
    candidate: Outcome
    category: str
    original_len: int | None = None

    def to_dict(self, limit: int = 400) -> dict[str, Any]:
        inp = self.case.input
        base, cand = diff_window(self.base.render(), self.candidate.render(), limit)
        return {
            "op": self.case.op,
            "category": self.category,
            "input": inp if len(inp) <= limit else inp[:limit] + f"…(+{len(inp) - limit})",
            "input_len": len(inp),
            "minimized_from_len": self.original_len,
            "base": base,
            "candidate": cand,
        }


def compare_outcomes(cases: Sequence[FuzzCase], base: Mapping[str, Outcome], cand: Mapping[str, Outcome]) -> tuple[list[Delta], int]:
    deltas: list[Delta] = []
    compared = 0
    for c in cases:
        b, k = base.get(c.case_id), cand.get(c.case_id)
        if b is None or k is None:
            continue
        compared += 1
        cat = classify_delta(b, k)
        if cat:
            deltas.append(Delta(c, b, k, cat))
    return deltas, compared


def select_examples(deltas: Sequence[Delta], n: int) -> list[Delta]:
    """Shortest input per op first (ops with most deltas first), then the next shortest overall."""
    by_op: dict[str, list[Delta]] = {}
    for d in deltas:
        by_op.setdefault(d.case.op, []).append(d)
    for lst in by_op.values():
        lst.sort(key=lambda d: (len(d.case.input), d.case.case_id))
    order = sorted(by_op, key=lambda op: (-len(by_op[op]), op))
    picked: list[Delta] = []
    rank = 0
    while len(picked) < n and any(rank < len(by_op[op]) for op in order):
        for op in order:
            if rank < len(by_op[op]) and len(picked) < n:
                picked.append(by_op[op][rank])
        rank += 1
    return picked


def reductions(s: str, limit: int) -> list[str]:
    """Chunk deletions, largest chunks first (one ddmin level per chunk size), deduplicated."""
    out: list[str] = []
    seen = {s}
    chunk = max(1, len(s) // 2)
    while chunk >= 1 and len(out) < limit:
        for start in range(0, len(s), chunk):
            r = s[:start] + s[start + chunk :]
            if r not in seen:
                seen.add(r)
                out.append(r)
                if len(out) >= limit:
                    break
        if chunk == 1:
            break
        chunk //= 2
    return out


# --------------------------------------------------------------------------------------------------
# Running the driver
# --------------------------------------------------------------------------------------------------


@dataclass
class DriverBuild:
    label: str
    build: BuiltWorkspace
    driver_dir: Path
    ok: bool
    log: str = ""
    seconds: float = 0.0


def driver_sha() -> str:
    return hashlib.sha256(DRIVER_SOURCE.read_bytes()).hexdigest()


def compile_driver(java_home: Path, classes_dir: Path, out_dir: Path, *, release: str = "11", src_dir: Path) -> tuple[bool, str, float]:
    """Write the harness-owned driver into `src_dir` and compile it against `classes_dir` (kernel sandbox:
    javac may load annotation processors from the candidate's classes)."""
    t0 = time.monotonic()
    src_dir.mkdir(parents=True, exist_ok=True)
    src = src_dir / DRIVER_SOURCE.name
    shutil.copyfile(DRIVER_SOURCE, src)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    cmd = [str(Path(java_home) / "bin" / "javac"), "--release", release, "-nowarn", "-encoding", "UTF-8",
           "-cp", str(classes_dir), "-d", str(out_dir), str(src)]
    res = run_untrusted(cmd, cwd=out_dir, writable=[out_dir], readonly=[Path(classes_dir), src_dir, Path(java_home)],
                        env=jdk_env(Path(java_home)), timeout_s=180)
    if res.timed_out:
        return False, "javac timed out", time.monotonic() - t0
    return res.exit_code == 0, res.output[-4000:], round(time.monotonic() - t0, 3)


def _java_cmd(java_home: Path, cfg: FuzzConfig, driver_dir: Path, classes_dir: Path, cases: Path, out: Path, budget_s: float) -> list[str]:
    return [
        str(Path(java_home) / "bin" / "java"), *cfg.jvm_args, *JAVA_PROPS,
        "-cp", f"{driver_dir}{os.pathsep}{classes_dir}", "GsonFuzzDriver",
        str(cases), str(out), str(int(budget_s * 1000)), str(cfg.case_timeout_ms),
    ]


@dataclass(frozen=True)
class DriverRun:
    outcomes: dict[str, Outcome]
    marker: str
    exit_code: int
    seconds: float
    stderr: str


def run_drivers(
    java_home: Path, cfg: FuzzConfig, builds: Sequence[DriverBuild], cases_path: Path, out_dir: Path, tag: str, budget_s: float
) -> list[DriverRun]:
    """Run the driver once per build, concurrently, on the same case file, each in its own kernel
    sandbox: the builds and the case file are read-only, the run writes only to a private directory."""
    t0 = time.monotonic()

    def one(b: DriverBuild) -> DriverRun:
        out = out_dir / f"{tag}.{b.label}.tsv"
        err = out_dir / f"{tag}.{b.label}.stderr"
        box = out_dir / f"{tag}.{b.label}.d"
        shutil.rmtree(box, ignore_errors=True)
        box.mkdir(parents=True)
        out.unlink(missing_ok=True)
        cmd = _java_cmd(java_home, cfg, b.driver_dir, b.build.classes_dir, cases_path, box / out.name, budget_s)
        try:
            # the driver stops itself at its deadline; the kill is only for a wedged JVM
            res = run_untrusted(cmd, cwd=box, writable=[box], readonly=[b.driver_dir, b.build.classes_dir, cases_path, Path(java_home)],
                                env=jdk_env(Path(java_home)), timeout_s=max(1.0, budget_s + 10.0))
            copy_output_file(box, box / out.name, out)
        finally:
            shutil.rmtree(box, ignore_errors=True)
        err.write_text(res.output, encoding="utf-8")
        text = out.read_text(encoding="utf-8", errors="replace") if out.is_file() else ""
        outcomes, marker = parse_driver_output(text)
        return DriverRun(outcomes, marker, res.exit_code, round(time.monotonic() - t0, 3), res.output[-2000:])

    with ThreadPoolExecutor(max_workers=max(1, len(builds))) as pool:
        return list(pool.map(one, builds))


# --------------------------------------------------------------------------------------------------
# Worker
# --------------------------------------------------------------------------------------------------


def _is_gson(ws: Path, module: str | None) -> bool:
    root = Path(ws) / module if module else Path(ws)
    return (root / "src" / "main" / "java" / "com" / "google" / "gson" / "Gson.java").is_file()


class GsonDiffFuzzWorker:
    """T1 worker: seeded differential fuzzing of Gson's public entry points, base vs candidate.

    Pass the run's shared `BuildCache`; without one, builds go to `ctx.work_dir/builds` and the
    task's base build is not reused across runs.
    """

    name = WORKER_NAME
    version = WORKER_VERSION
    kind = WorkerKind.DETERMINISTIC
    dispatch = Dispatch.ALWAYS

    def __init__(self, build_cache: BuildCache | None = None, config: FuzzConfig | None = None) -> None:
        self.build_cache = build_cache
        self.config = config or FuzzConfig()

    def applicable(self, ctx: T1Context) -> bool:
        mains = [f for f in ctx.changed_main_files if (java_class_of_source(f) or "").startswith("com.google.gson.")]
        return bool(mains) and _is_gson(ctx.base_workspace, ctx.maven_module)

    def changed_classes(self, ctx: T1Context) -> tuple[str, ...]:
        return tuple(sorted({c for f in ctx.changed_main_files if (c := java_class_of_source(f))}))

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        try:
            return self._run(ctx, t0)
        except KernelSandboxUnavailable:
            raise  # fail closed: a missing sandbox is never an inconclusive signal
        except Exception as exc:  # the worker fails open: an inconclusive signal, never a crash
            sig = self._signal(ctx, SignalStatus.INCONCLUSIVE, {}, f"worker error: {type(exc).__name__}: {exc}"[:500], "none", ())
            return T1Result(self.name, "error", (sig,), round(time.monotonic() - t0, 3), detail=f"{type(exc).__name__}: {exc}"[:500])

    def _signal(self, ctx: T1Context, status: SignalStatus, config: Mapping[str, Any], summary: str, coverage: str,
                findings: Sequence[Mapping[str, Any]], raw_log: Path | None = None) -> Any:
        return make_t1_signal(
            ctx, producer=f"evoh.t1.{self.name}", producer_version=self.version, signal_kind=SIGNAL_KIND, status=status,
            command=f"java GsonFuzzDriver (seed={self.config.seed}, cases<={self.config.max_cases})", config=dict(config),
            coverage=coverage, findings=findings, summary=summary, raw_log_path=raw_log,
        )

    def _run(self, ctx: T1Context, t0: float) -> T1Result:
        cfg = self.config
        work = Path(ctx.work_dir) / "gson_fuzz"
        work.mkdir(parents=True, exist_ok=True)
        cache = self.build_cache or BuildCache(Path(ctx.work_dir) / "builds", ctx.toolchain)
        classes = self.changed_classes(ctx)
        groups, unmapped = groups_for_classes(classes)
        config = {
            "worker": self.name, "version": self.version, "driver_sha256": driver_sha(), **asdict(cfg),
            "groups": dict(sorted(groups.items())), "changed_classes": list(classes),
        }
        timings: dict[str, float] = {}

        tb = time.monotonic()
        base = cache.get(ctx.base_workspace, ctx.maven_module)
        cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
        timings["builds"] = round(time.monotonic() - tb, 3)
        timings["base_build_recorded"] = base.wall_seconds
        timings["candidate_build_recorded"] = cand.wall_seconds

        def inconclusive(reason: str) -> T1Result:
            sig = self._signal(ctx, SignalStatus.INCONCLUSIVE, config, reason, "none", ())
            report = {"status": "inconclusive", "reason": reason, "timings": timings, "config": config}
            (work / "report.json").write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
            return T1Result(self.name, "ok", (sig,), round(time.monotonic() - t0, 3), detail=reason,
                            artifacts={"report": str(work / "report.json")})

        if not base.ok:
            return inconclusive(f"base build failed ({base.log_path})")
        if not cand.ok:
            return inconclusive(f"candidate build failed ({cand.log_path})")

        tj = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {
                label: pool.submit(compile_driver, ctx.toolchain.java_home, b.classes_dir, work / f"driver-{label}",
                                   release=cfg.javac_release, src_dir=work / f"driver-src-{label}")
                for label, b in (("base", base), ("candidate", cand))
            }
            drivers = [
                DriverBuild(label, b, work / f"driver-{label}", *futures[label].result())
                for label, b in (("base", base), ("candidate", cand))
            ]
        timings["javac"] = round(time.monotonic() - tj, 3)
        for d in drivers:
            if not d.ok:
                (work / f"javac-{d.label}.log").write_text(d.log, encoding="utf-8")
                return inconclusive(f"driver does not compile against the {d.label} build (public API change?): {d.log[-300:]}")

        cases = plan_cases(groups, cfg)
        cases_path = write_cases(cases, work / "cases.tsv")
        tr = time.monotonic()
        runs = run_drivers(ctx.toolchain.java_home, cfg, drivers, cases_path, work, "fuzz", cfg.time_budget_s)
        timings["fuzz_run"] = round(time.monotonic() - tr, 3)
        for d, r in zip(drivers, runs):
            if r.marker == "missing" or (r.exit_code != 0 and r.marker != "end"):
                return inconclusive(f"{d.label} driver crashed (exit {r.exit_code}, marker {r.marker}): {r.stderr[-300:]}")
        deltas, compared = compare_outcomes(cases, runs[0].outcomes, runs[1].outcomes)

        examples = select_examples(deltas, cfg.max_examples)
        if examples and cfg.minimize_examples and cfg.minimize_rounds:
            tm = time.monotonic()
            examples = self._minimize(ctx, drivers, examples, work)
            timings["minimize"] = round(time.monotonic() - tm, 3)

        by_op = Counter(d.case.op for d in deltas)
        by_cat = Counter(d.category for d in deltas)
        if deltas:
            status = SignalStatus.FAILED
        elif compared < cfg.min_compared_fraction * len(cases):
            status = SignalStatus.INCONCLUSIVE
        else:
            status = SignalStatus.PASSED
        coverage = f"{compared}/{len(cases)} cases over {len({c.op for c in cases})} entry points; groups={','.join(sorted(groups))}"
        if deltas:
            top = ", ".join(f"{op}={n}" for op, n in by_op.most_common(5))
            summary = f"{len(deltas)} behaviour deltas in {compared} compared cases ({dict(by_cat)}); top ops: {top}"
        else:
            summary = f"no behaviour deltas in {compared}/{len(cases)} cases"
        if status == SignalStatus.INCONCLUSIVE:
            summary += f" (only {compared}/{len(cases)} cases ran: markers {runs[0].marker}/{runs[1].marker})"
        findings: list[dict[str, Any]] = [{"kind": "counts", "by_op": dict(by_op.most_common()), "by_category": dict(by_cat), "compared": compared, "cases": len(cases)}]
        findings += [{"kind": "example", **e.to_dict()} for e in examples]
        timings["total"] = round(time.monotonic() - t0, 3)
        report = {
            "status": status.value,
            "summary": summary,
            "changed_classes": list(classes),
            "unmapped_classes": list(unmapped),
            "groups": dict(sorted(groups.items())),
            "cases": len(cases),
            "compared": compared,
            "markers": {"base": runs[0].marker, "candidate": runs[1].marker},
            "deltas": len(deltas),
            "by_op": dict(by_op.most_common()),
            "by_category": dict(by_cat),
            "examples": [e.to_dict() for e in examples],
            "all_delta_case_ids": [d.case.case_id for d in deltas[:2000]],
            "timings": timings,
            "config": config,
        }
        report_path = work / "report.json"
        report_path.write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
        sig = self._signal(ctx, status, config, summary, coverage, findings, report_path)
        return T1Result(
            self.name, "ok", (sig,), timings["total"], detail=summary,
            artifacts={"report": str(report_path), "cases": str(cases_path), "base_out": str(work / "fuzz.base.tsv"), "candidate_out": str(work / "fuzz.candidate.tsv")},
        )

    def _minimize(self, ctx: T1Context, drivers: Sequence[DriverBuild], examples: list[Delta], work: Path) -> list[Delta]:
        """Batched chunk-deletion reduction of the first `minimize_examples` examples: each round
        runs every candidate reduction through both builds at once and keeps, per example, the
        shortest reduction that still shows a delta of the same category."""
        cfg = self.config
        t0 = time.monotonic()
        current = list(examples)
        originals = {i: len(d.case.input) for i, d in enumerate(current)}
        for rnd in range(cfg.minimize_rounds):
            remaining = cfg.minimize_budget_s - (time.monotonic() - t0)
            if remaining < 2.0:
                break
            batch: list[FuzzCase] = []
            owner: dict[str, int] = {}
            for i, d in enumerate(current[: cfg.minimize_examples]):
                for r in reductions(d.case.input, cfg.minimize_candidates):
                    cid = f"m{rnd}-{i}-{len(batch)}"
                    batch.append(FuzzCase(cid, d.case.op, r))
                    owner[cid] = i
            if not batch:
                break
            path = write_cases(batch, work / f"minimize-{rnd}.tsv")
            runs = run_drivers(ctx.toolchain.java_home, cfg, drivers, path, work, f"minimize-{rnd}", min(remaining, cfg.time_budget_s))
            improved = False
            for c in batch:
                b, k = runs[0].outcomes.get(c.case_id), runs[1].outcomes.get(c.case_id)
                if b is None or k is None:
                    continue
                i = owner[c.case_id]
                cat = classify_delta(b, k)
                if cat == current[i].category and len(c.input) < len(current[i].case.input):
                    current[i] = Delta(FuzzCase(current[i].case.case_id, c.op, c.input), b, k, cat)
                    improved = True
            if not improved:
                break
        return [
            Delta(d.case, d.base, d.candidate, d.category, originals[i] if len(d.case.input) != originals[i] else None)
            for i, d in enumerate(current)
        ]


# --------------------------------------------------------------------------------------------------
# Recorded runs (calibration convenience)
# --------------------------------------------------------------------------------------------------


def recorded_run_context(
    run_dir: Path, *, tasks_root: Path, work_dir: Path, toolchain: Any, label: str = "recorded"
) -> T1Context:
    """A `T1Context` for a recorded executor run: the task start state from `tasks_root/<task-id>`
    (task id = first two `-`-separated parts of the run id) and the candidate rebuilt from the
    run's `workspace.patch` (else `deliverable.diff`)."""
    from .recorded_runs import load_recorded_run
    from .signals import is_harness_injected_path

    run_dir = Path(run_dir)
    run_id = run_dir.name
    task_id = "-".join(run_id.split("-")[:2])
    bundle = Path(tasks_root) / task_id
    task_ws = bundle / "workspace"
    rec = load_recorded_run(run_dir, label=label)
    dest = Path(work_dir) / "candidate-ws"
    cand = rec.materialize_workspace(task_ws, dest) if not rec.workspace_available() else rec.workspace_dir
    patch = rec.workspace_patch.read_text(encoding="utf-8", errors="replace") if rec.workspace_patch else rec.view.deliverable_text
    module = None
    meta = bundle / "task_meta.json"
    if meta.is_file():
        module = json.loads(meta.read_text(encoding="utf-8")).get("maven_module")
    brief = bundle / "brief_easy.md"
    return T1Context(
        run_id=run_id,
        task_id=task_id,
        base_workspace=task_ws,
        candidate_workspace=Path(cand),
        diff_text=patch,
        changed_files=tuple(f for f in rec.view.changed_files if not is_harness_injected_path(f)),
        maven_module=module,
        toolchain=toolchain,
        work_dir=Path(work_dir),
        brief_text=brief.read_text(encoding="utf-8") if brief.is_file() else "",
    )
