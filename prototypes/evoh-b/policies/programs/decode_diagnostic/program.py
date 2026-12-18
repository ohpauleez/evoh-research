"""Seed C11 LM program: `decode_diagnostic` (evoh-b D-6).

Deterministically decodes ONE compiler or test diagnostic into structured fields (exception type,
expected and actual values of an assertion, the missing symbol of a compiler error) and points at the
workspace line it names (the compiler location, else its first frame in a workspace source). A
sub-model extracts the same fields from a bounded slice (the message head plus a few numbered source
lines around that location); its answer is returned as `lm_fields` and checked by the kernel against
its own exact extraction, never trusted for the fields themselves. With `context["locality"] ==
"unbounded"` (the LID-5 ablation) the sub-call gets the whole message and the whole source file
instead; the question is the same.

Runs inside the sandboxed worker: reads only `args`, `context["files"]` and `context["index"]`.
"""
import re

ASSERTION_TYPES = {"AssertionError", "AssertionFailedError", "ComparisonFailure", "AssertionErrorWithFacts",
                   "MultipleFailuresError", "ArrayComparisonFailure"}
QNAME = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+"
COMPILE = (
    re.compile(r"^(?:\[ERROR\]\s+)?([^\s\[\]:][^\[\]:]*?\.java):\[(\d+),(\d+)\]\s*(.*)$"),
    re.compile(r"^([^\s\[\]:][^\[\]:]*?\.java):(\d+):\s*error:\s*(.*)$"),
)
DETAIL = re.compile(r"^(?:\[ERROR\])?\s+(symbol|location|required|found|reason)\s*:\s*(.*)$")
FRAME = re.compile(r"^\s*at\s+([^\s(]+)\(([^)]*)\)")
EXCEPTION = re.compile(r"^(?:Caused by:\s*)?(" + QNAME + r")(?::\s?(.*))?$")
RESULT_LINE = re.compile(r"Time elapsed\b.*<<<\s*(FAILURE|ERROR)!")
HEAD_CHARS = 1500
CONTEXT_LINES = 3


def _frame(line):
    m = FRAME.match(line)
    if not m:
        return None
    cls, _, method = m.group(1).rsplit("/", 1)[-1].rpartition(".")
    if not cls or not method:
        return None
    sm = re.match(r"^\s*([\w$]+\.java)(?::(\d+))?\s*$", m.group(2))
    return {"cls": cls, "method": method, "file": sm.group(1) if sm else None,
            "line": int(sm.group(2)) if sm and sm.group(2) else None}


def _expected_actual(text):
    for rx in (r"expected:<(.*?)> but was:<(.*?)>(?=\s*$)", r"expected: <(.*?)> but was: <(.*?)>(?=\s*$)"):
        m = re.search(rx, text, re.S | re.M)
        if m:
            return m.group(1), m.group(2)
    e = re.search(r"(?im)^\s*expected\s*:\s?(.*?)\s*$", text)
    a = re.search(r"(?im)^\s*but was\s*:\s?(.*?)\s*$", text)
    if e and a and a.start() > e.start():
        return e.group(1), a.group(1)
    return None


def _decode(message):
    """(kind, fields, compiler (path, line) or None, frames)."""
    lines = message.splitlines()
    frames = [f for f in (_frame(ln) for ln in lines) if f]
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
    body = [ln for ln in lines if not _frame(ln) and not RESULT_LINE.search(ln) and not re.match(r"^\s*\.\.\. \d+ more", ln)]
    em = None
    for ln in body:
        em = EXCEPTION.match(ln.strip())
        if em:
            break
    fields = {"exception": em.group(1)} if em else {}
    if em and em.group(2):
        fields["message"] = em.group(2)[:300]
    ea = _expected_actual("\n".join(body))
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
    location = "{}:{}".format(where[0], where[1]) if where else None
    result = {"abstained": False, "kind": kind, "fields": fields, "location": location,
              "pointers": [location] if location else [], "lm_calls": [], "sub_calls": 0}

    if args.get("use_lm", True) is not False and int(limits.get("max_sub_calls", 0)) >= 1:
        unbounded = context.get("locality") == "unbounded"
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 8000)
        tail = "\n\nExtract the fields of this diagnostic."
        source = files.get(where[0]) if where else None
        if unbounded:
            prompt = "Diagnostic:\n" + message
            if source is not None:
                prompt += "\n\nSource file {} (whole file):\n".format(where[0]) + _numbered(source, 1, len(source.splitlines()))
            prompt = prompt[:max(0, bound - len(tail))] + tail
        else:
            prompt = "Diagnostic:\n" + message[:HEAD_CHARS]
            if source is not None:
                prompt += "\n\nSource around {}:\n".format(location) + _numbered(
                    source, where[1] - CONTEXT_LINES, where[1] + CONTEXT_LINES)
            prompt = prompt[:max(0, bound - len(tail))] + tail
        reply = str(llm_query(prompt))
        result["lm_calls"] = [{"call": 0, "item": "message"}]
        result["sub_calls"] = 1
        if reply.startswith("Error:"):
            result["lm_fields"] = "error"
        else:
            result["lm_fields"] = {k: _field(reply, k.upper()) for k in ("expected", "actual", "symbol")}
            if fields.get("expected") is None and fields.get("symbol") is None:
                result["lm_note"] = "unverified sub-model extraction: no deterministic field was found in this diagnostic"

    result["summary"] = "{} diagnostic{}{}.".format(
        kind, " at " + location if location else "",
        "".join(", {} {}".format(k, str(fields[k])[:60]) for k in ("exception", "expected", "actual", "symbol") if k in fields))
    if not location:
        result.update({"abstained": True, "reason": "the diagnostic names no workspace source line", "fallback": fallback})
    return result
