"""Seed C11 LM program: `decode_diagnostic`.

Deterministically decodes ONE compiler or test diagnostic (its first failure, when it holds several)
into structured fields (exception type, expected and actual values of an assertion, the missing symbol
of a compiler error) and, as a separate claim, points at the workspace line it names (the compiler
location, else its first frame in a workspace source; `pointer: null` when it names none, which is
not an abstention). Frames are read anywhere in a line, so traces pasted as one line still resolve.
A sub-model extracts the same fields from a bounded slice (the message head plus a few numbered
source lines around that location); its answer is returned as `lm_fields` and checked by the kernel
against its own exact extraction, never trusted for the fields themselves. With
`context["locality"] == "unbounded"` (a run setting) the sub-call gets the bounded slice and then the whole
message and the whole source file; the question is the same.

Runs inside the sandboxed worker: reads only `args`, `context["files"]` and `context["index"]`.
"""
import re

ASSERTION_TYPES = {"AssertionError", "AssertionFailedError", "ComparisonFailure", "AssertionErrorWithFacts",
                   "MultipleFailuresError", "ArrayComparisonFailure"}
COMPILE = (
    re.compile(r"^(?:\[ERROR\]\s+)?([^\s\[\]:<][^\[\]:]*?\.java|<[^<>\n]+>):\[(\d+),(\d+)\]\s*(.*)$"),
    re.compile(r"^([^\s\[\]:][^\[\]:]*?\.java):(\d+):\s*error:\s*(.*)$"),
)
DETAIL = re.compile(r"^(?:\[ERROR\])?\s+(symbol|location|required|found|reason)\s*:\s*(.*)$")
# Frames anywhere in a line: executors often paste a trace joined into one line.
FRAME = re.compile(r"(?:^|\s)at\s+([^\s(]+)\(([^)]*)\)")
# An exception type where Java prints one: at a line start, after a Surefire result marker, after `Caused by:`.
EXCEPTION = re.compile(r"(?:^|<<<\s*(?:FAILURE|ERROR)!\s*|Caused by:\s*)((?:[a-z_$][\w$]*\.)+[A-Z][\w$]*)(?=:|\s+at\s|\s*$)")
RESULT = re.compile(r"<<<\s*(?:FAILURE|ERROR)!")
EXPECTED_ACTUAL = (
    re.compile(r"expected:<(.*?)> but was:<(.*?)>(?=\s*$)", re.S | re.M),  # JUnit 4
    re.compile(r"expected: <(.*?)> but was: <(.*?)>(?=\s*$)", re.S | re.M),  # JUnit 5
    re.compile(r"expected(?: to contain)?\s*: (.+?)\s+but was\s*: (.*?)\s*$", re.M),  # Truth / AssertJ on one line
    re.compile(r"expected ([\w$.]+) to be thrown, but (nothing was thrown)"),  # assertThrows
)
HEAD_CHARS = 1500
CONTEXT_LINES = 3


def _frames(line):
    out = []
    for m in FRAME.finditer(line):
        cls, _, method = m.group(1).rsplit("/", 1)[-1].rpartition(".")
        if not cls or not method:
            continue
        sm = re.match(r"^\s*([\w$]+\.java)(?::(\d+))?\s*$", m.group(2))
        out.append({"cls": cls, "method": method, "file": sm.group(1) if sm else None,
                    "line": int(sm.group(2)) if sm and sm.group(2) else None})
    return out


def _first_failure(lines):
    """A message with several Surefire results is read up to its second result line."""
    marks = [i for i, ln in enumerate(lines) if RESULT.search(ln)]
    return lines[:marks[1]] if len(marks) > 1 else lines


def _no_frames(line):
    m = FRAME.search(line)
    return line if m is None else line[:m.start()].rstrip()


def _expected_actual(text):
    """The pair found earliest in the text (ties: the order of EXPECTED_ACTUAL, then the two-line form)."""
    found = []
    for rank, rx in enumerate(EXPECTED_ACTUAL):
        m = rx.search(text)
        if m:
            found.append((m.start(), rank, m.group(1), m.group(2)))
    e = re.search(r"(?im)^\s*expected(?: to contain)?\s*:\s?(.*?)\s*$", text)
    a = re.search(r"(?im)^\s*but was\s*:\s?(.*?)\s*$", text[e.end():]) if e else None
    if e and a:
        found.append((e.start(), len(EXPECTED_ACTUAL), e.group(1), a.group(1)))
    if not found:
        return None
    best = min(found)
    return best[2], best[3]


def _decode(message):
    """(kind, fields, compiler (path, line) or None, frames) of the message's first failure."""
    lines = _first_failure(message.splitlines())
    frames = [f for ln in lines for f in _frames(ln)]
    for i, ln in enumerate(lines):
        s = ln.strip()
        cm = COMPILE[0].match(s) or COMPILE[1].match(s)
        if not cm:
            continue
        fields = {"message": cm.group(len(cm.groups())).strip()}
        for rest in lines[i + 1:i + 6]:
            dm = DETAIL.match(rest)
            if not dm:
                break
            key, val = dm.group(1), dm.group(2).strip()
            if key == "symbol":
                sm = re.match(r"^(?:(class|interface|enum|record|method|variable|constructor|field|package)\s+)?([A-Za-z_$][\w$.]*)", val)
                if sm:
                    fields["symbol"] = sm.group(2)
                    fields["symbol_kind"] = sm.group(1) or ""
            elif key == "location":
                fields["where"] = val
        it = re.search(r"incompatible types:\s*(.+?)\s+cannot be converted to\s+(.+?)\s*$", fields["message"])
        if it:
            fields["actual"], fields["expected"] = it.group(1), it.group(2)
        return "compiler", fields, (cm.group(1).strip(), int(cm.group(2))), frames
    fields = {}
    em = None
    for ln in lines:
        em = EXCEPTION.search(ln.strip())
        if em:
            fields["exception"] = em.group(1)
            rest = _no_frames(ln.strip()[em.end():]).lstrip(":").strip()
            if rest:
                fields["message"] = rest[:300]
            break
    ea = _expected_actual("\n".join(_no_frames(ln) for ln in lines))
    if ea:
        fields["expected"], fields["actual"] = ea
    simple = re.split(r"[.$]", fields.get("exception", ""))[-1]
    kind = "assertion" if ea or simple in ASSERTION_TYPES else ("exception" if em else "unknown")
    return kind, fields, None, frames


def _packages(index):
    out = {}
    for rel in sorted(index):
        probe = "/" + rel
        for marker, role in (("/src/main/java/", "main"), ("/src/test/java/", "test")):
            k = probe.find(marker)
            if k >= 0:
                out.setdefault(probe[k + len(marker):], []).append((rel, role))
                break
    return out


def _locate(compiler, frames, index):
    """(relative path, line) of the diagnostic: the compiler location, else its first frame in a workspace source."""
    if compiler:
        probe = "/" + compiler[0].replace("\\", "/").lstrip("/")
        best = None
        for rel in index:
            if probe.endswith("/" + rel) and (best is None or len(rel) > len(best)):
                best = rel
        if best and 1 <= compiler[1] <= index.get(best, 0):
            return best, compiler[1]
    packages = _packages(index)
    for f in frames:
        outer = f["cls"].split("$", 1)[0]
        pkg, _, simple = outer.rpartition(".")
        fname = f["file"] or simple + ".java"
        hits = packages.get((pkg.replace(".", "/") + "/" + fname) if pkg else fname) or []
        if hits and f["line"] is not None and 1 <= f["line"] <= index.get(hits[0][0], 0):
            return hits[0][0], f["line"]
    return None


def _numbered(text, lo, hi):
    lines = text.splitlines()
    lo, hi = max(1, lo), min(len(lines), hi)
    return "\n".join("{}: {}".format(n, lines[n - 1]) for n in range(lo, hi + 1))


def _field(reply, name):
    m = re.search(r"(?im)^[\s*_`>-]*" + name + r"[\s*_`]*:\s*(.*?)\s*$", reply)
    return m.group(1).strip().strip("`*_").strip() if m else None


def run(args, context, llm_query):
    limits = context.get("limits") or {}
    files = context.get("files") or {}
    index = context.get("index") or {rel: len(str(t).splitlines()) for rel, t in files.items()}
    message = args.get("message")
    fallback = "read the message and the file and line it names directly"
    if not isinstance(message, str) or not message.strip():
        return {"abstained": True, "reason": "message (one compiler or test diagnostic) is required", "fallback": fallback,
                "pointers": []}

    kind, fields, compiler, frames = _decode(message)
    where = _locate(compiler, frames, index)
    pointer = "{}:{}".format(where[0], where[1]) if where else None
    decisive = [k for k in ("exception", "expected", "actual", "symbol") if k in fields]
    if kind == "compiler":
        decisive.append("message")
    if not pointer and not decisive:
        return {"abstained": True, "reason": "neither a field nor a workspace source line could be decoded from the message",
                "fallback": fallback, "kind": kind, "fields": fields, "pointer": None, "pointer_resolved": False,
                "pointers": []}
    # Two separate claims: the decoded fields, and the workspace line (null when the message names none).
    result = {"abstained": False, "kind": kind, "fields": fields, "pointer": pointer, "pointer_resolved": pointer is not None,
              "pointers": [pointer] if pointer else [], "lm_calls": [], "sub_calls": 0}
    if not pointer:
        result["pointer_note"] = "the diagnostic names no workspace source line; read the file it is about directly"

    if args.get("use_lm", True) is not False and int(limits.get("max_sub_calls", 0)) >= 1:
        unbounded = context.get("locality") == "unbounded"
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 8000)
        tail = "\n\nExtract the fields of this diagnostic."
        source = files.get(where[0]) if where else None
        prompt = "Diagnostic:\n" + message[:HEAD_CHARS]
        if source is not None:
            prompt += "\n\nSource around {}:\n".format(pointer) + _numbered(
                source, where[1] - CONTEXT_LINES, where[1] + CONTEXT_LINES)
        if unbounded:  # the bounded input, then the whole message and the whole source file
            rest = ("\n\nWhole diagnostic:\n" + message) if len(message) > HEAD_CHARS else ""
            if source is not None:
                rest += "\n\nSource file {} (whole file):\n".format(where[0]) + _numbered(source, 1, len(source.splitlines()))
            prompt += rest[:max(0, bound - len(tail) - len(prompt))]
        prompt = prompt[:max(0, bound - len(tail))] + tail
        reply = str(llm_query(prompt))
        result["lm_calls"] = [{"call": 0, "item": "message"}]
        result["sub_calls"] = 1
        if reply.startswith("Error:"):
            result["lm_fields"] = "error"
        else:
            result["lm_fields"] = {k: _field(reply, k.upper()) for k in ("exception", "expected", "actual", "symbol")}
            if not decisive or decisive == ["message"]:
                result["lm_note"] = "unverified sub-model extraction: no deterministic field was found in this diagnostic"

    result["summary"] = "{} diagnostic{}{}.".format(
        kind, " at " + pointer if pointer else " (no workspace line)",
        "".join(", {} {}".format(k, str(fields[k])[:60]) for k in ("exception", "expected", "actual", "symbol") if k in fields))
    return result
