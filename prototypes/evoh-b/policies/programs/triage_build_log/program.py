"""Seed C11 LM program: `triage_build_log` (evoh-b D-6).

Deterministically parses a failed Maven / Surefire / javac log into failure records: each compiler
error with its workspace `file:line`, and each failing test with its exception, the first frame in
production code (the usual fault site) and the first frame in test code. Every pointer is a workspace
line the log itself names. A sub-model classifies each record (a category from a fixed label set, and
the first production frame); its answers are returned as `lm_category` / `lm_fault_frame` and checked
by the kernel against rule-based labels, never trusted for the record itself. With
`context["locality"] == "unbounded"` (the LID-5 ablation) each sub-call gets the whole log instead of
the record's own lines; the question is the same.

Runs inside the sandboxed worker: reads only `args`, `context["artifacts"]` and `context["index"]`.
"""
import json
import re

CATEGORIES = ("COMPILE_ERROR", "ASSERTION_FAILURE", "EXCEPTION", "TIMEOUT", "OTHER")
ASSERTION_TYPES = {"AssertionError", "AssertionFailedError", "ComparisonFailure", "AssertionErrorWithFacts",
                   "MultipleFailuresError", "ArrayComparisonFailure"}
TIMEOUT_TYPES = {"TestTimedOutException", "TimeoutException"}
MAX_FAILURES = 12
SLICE_LINES = 24
SLICE_CHARS = 3000

QNAME = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+"
LOG_PREFIX = re.compile(r"^\[(?:ERROR|INFO|WARNING|WARN|DEBUG)\]")
HEADERS = (
    re.compile(r"^(?:\[ERROR\]\s+)?(" + QNAME + r")\.([A-Za-z_$][\w$]*)(?:\[[^\]]*\])?\s+--\s+Time elapsed\b.*?<<<\s*(FAILURE|ERROR)!"),
    re.compile(r"^(?:\[ERROR\]\s+)?([A-Za-z_$][\w$]*)(?:\[[^\]]*\])?\((" + QNAME + r")\)\s+Time elapsed\b.*?<<<\s*(FAILURE|ERROR)!"),
)
COMPILE = (
    re.compile(r"^(?:\[ERROR\]\s+)?([^\s\[\]:][^\[\]:]*?\.java):\[(\d+),(\d+)\]\s*(.*)$"),
    re.compile(r"^([^\s\[\]:][^\[\]:]*?\.java):(\d+):\s*error:\s*(.*)$"),
)
DETAIL = re.compile(r"^(?:\[ERROR\])?\s+(symbol|location|required|found|reason)\s*:\s*(.*)$")
FRAME = re.compile(r"^\s*at\s+([^\s(]+)\(([^)]*)\)")
EXCEPTION = re.compile(r"^(?:Caused by:\s*)?(" + QNAME + r")(?::\s?(.*))?$")


def _header(line):
    """(class, method, marker) of a Surefire result line, else None."""
    m = HEADERS[0].match(line)
    if m:
        return m.group(1), m.group(2), m.group(3)
    m = HEADERS[1].match(line)
    if m:
        return m.group(2), m.group(1), m.group(3)
    return None


def _frame(line):
    m = FRAME.match(line)
    if not m:
        return None
    target = m.group(1).rsplit("/", 1)[-1]
    cls, _, method = target.rpartition(".")
    if not cls or not method:
        return None
    sm = re.match(r"^\s*([\w$]+\.java)(?::(\d+))?\s*$", m.group(2))
    return {"cls": cls, "method": method, "file": sm.group(1) if sm else None,
            "line": int(sm.group(2)) if sm and sm.group(2) else None}


def _parse(lines):
    """Failure records in log order, unique by key (Maven repeats compiler errors; the first is kept)."""
    records = []
    seen = set()
    i = 0
    while i < len(lines):
        head = _header(lines[i])
        if head:
            cls, method, marker = head
            j = i + 1
            msg = []
            frames = []
            while j < len(lines):
                s = lines[j]
                if not s.strip() or LOG_PREFIX.match(s) or _header(s) or s.lstrip().startswith("Tests run:"):
                    break
                fr = _frame(s)
                if fr:
                    frames.append(fr)
                elif not frames:
                    msg.append(s)
                j += 1
            em = EXCEPTION.match(msg[0].strip()) if msg else None
            text = "\n".join(([em.group(2) or ""] if em else msg[:1]) + msg[1:]).strip()
            key = "test:{}#{}".format(cls, method)
            if key not in seen:
                seen.add(key)
                records.append({"key": key, "kind": "test", "test": "{}#{}".format(cls, method), "marker": marker,
                                "exception": em.group(1) if em else "", "message": text, "frames": frames,
                                "first": i, "end": j})
            i = j
            continue
        cm = COMPILE[0].match(lines[i])
        col = 0
        if cm:
            path, line, col, msg0 = cm.group(1), int(cm.group(2)), int(cm.group(3)), cm.group(4)
        else:
            cm = COMPILE[1].match(lines[i])
            if cm:
                path, line, msg0 = cm.group(1), int(cm.group(2)), cm.group(3)
        if cm:
            j = i + 1
            details = []
            while j < len(lines) and len(details) < 4:
                dm = DETAIL.match(lines[j])
                if not dm:
                    break
                details.append("{}: {}".format(dm.group(1), dm.group(2).strip()))
                j += 1
            key = "compile:{}:{}:{}".format(path.strip(), line, col)
            if key not in seen:
                seen.add(key)
                records.append({"key": key, "kind": "compile", "path": path.strip(), "line": line, "col": col,
                                "message": "\n".join([msg0.strip()] + details), "first": i, "end": j})
            i = j
            continue
        i += 1
    return records


def _category(rec):
    if rec["kind"] == "compile":
        return "COMPILE_ERROR"
    simple = re.split(r"[.$]", rec["exception"])[-1] if rec["exception"] else ""
    if not simple:
        return "OTHER"
    if simple in ASSERTION_TYPES:
        return "ASSERTION_FAILURE"
    return "TIMEOUT" if simple in TIMEOUT_TYPES else "EXCEPTION"


def _packages(index):
    """`<package path>/<File>.java` -> [(path, "main"|"test")] over the Maven source roots, sorted by path."""
    out = {}
    for rel in sorted(index):
        probe = "/" + rel
        for marker, role in (("/src/main/java/", "main"), ("/src/test/java/", "test")):
            k = probe.find(marker)
            if k >= 0:
                out.setdefault(probe[k + len(marker):], []).append((rel, role))
                break
    return out


def _source(cls, file_name, packages):
    outer = cls.split("$", 1)[0]
    pkg, _, simple = outer.rpartition(".")
    fname = file_name or simple + ".java"
    hits = packages.get((pkg.replace(".", "/") + "/" + fname) if pkg else fname) or []
    return hits[0] if hits else None


def _suffix(path, index):
    """The longest workspace path the printed (often absolute) path ends with."""
    probe = "/" + path.strip().replace("\\", "/").lstrip("/")
    best = None
    for rel in index:
        if probe.endswith("/" + rel) and (best is None or len(rel) > len(best)):
            best = rel
    return best


def _resolve(rec, index, packages):
    """location (compiler), fault (first production frame) and test (first test frame) of a record."""
    out = {"location": None, "fault": None, "test": None}
    if rec["kind"] == "compile":
        rel = _suffix(rec["path"], index)
        if rel and 1 <= rec["line"] <= index.get(rel, 0):
            out["location"] = "{}:{}".format(rel, rec["line"])
        return out
    for f in rec["frames"]:
        src = _source(f["cls"], f["file"], packages)
        if src is None or f["line"] is None or not 1 <= f["line"] <= index.get(src[0], 0):
            continue
        hit = {"frame": "{}.{}".format(f["cls"].rpartition(".")[2], f["method"]), "pointer": "{}:{}".format(src[0], f["line"])}
        if src[1] == "main" and out["fault"] is None:
            out["fault"] = hit
        elif src[1] == "test" and out["test"] is None:
            out["test"] = hit
    return out


def _field(reply, name):
    m = re.search(r"(?im)^[\s*_`>-]*" + name + r"[\s*_`]*:\s*(.*?)\s*$", reply)
    return m.group(1).strip().strip("`*_").strip() if m else None


def _lm_category(reply):
    v = re.sub(r"[^A-Z_]", "", (_field(reply, "CATEGORY") or "").upper().replace(" ", "_"))
    return v if v in CATEGORIES else "unparsed"


def _lm_frame(reply):
    v = _field(reply, "FRAME")
    if v is None:
        return "unparsed"
    v = re.sub(r"^at\s+", "", v.strip("`"), flags=re.I).split("(")[0].strip().rstrip(".")
    if v.upper() in ("NONE", "N/A", "NULL", "-"):
        return "NONE"
    parts = [p for p in v.rsplit("/", 1)[-1].split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else "unparsed"


def _display(rec):
    if rec["kind"] == "test":
        return rec["test"]
    return "{}:[{},{}]".format(rec["path"], rec["line"], rec["col"])


def _prompt(rec, lines, text, unbounded, bound):
    tail = "\n\nAnswer for the failure {}.".format(_display(rec))
    if unbounded:
        head = "Build log (whole):\n"
        room = max(0, bound - len(head) - len(tail))
        if len(text) <= room:
            body = text
        else:  # the whole log does not fit the declared bound: the largest window around the record
            start = len("\n".join(lines[:rec["first"]]))
            lo = max(0, min(start - room // 2, len(text) - room))
            body = text[lo:lo + room]
        return head + body + tail
    record = "\n".join(lines[rec["first"]:min(rec["end"], rec["first"] + SLICE_LINES)])[:SLICE_CHARS]
    return "Failure record:\n" + record + tail


def _pointers(failures):
    out = []
    for f in failures:
        for p in (f.get("location"), (f.get("fault_frame") or {}).get("pointer"), (f.get("test_frame") or {}).get("pointer")):
            if p and p not in out:
                out.append(p)
    return out


def run(args, context, llm_query):
    limits = context.get("limits") or {}
    files = context.get("files") or {}
    index = context.get("index") or {rel: len(str(t).splitlines()) for rel, t in files.items()}
    artifacts = context.get("artifacts") or {}
    use_lm = args.get("use_lm", True) is not False
    fallback = "read the log around its [ERROR] lines and the files they name"

    if args.get("log_path"):
        art = artifacts.get("log_path") or {}
        if not isinstance(art.get("text"), str):
            return {"abstained": True, "reason": "log_path could not be loaded: {}".format(art.get("error") or "not provided by the kernel"),
                    "fallback": fallback, "failures": [], "pointers": []}
        text = art["text"]
    elif isinstance(args.get("log_text"), str) and args["log_text"].strip():
        text = args["log_text"]
    else:
        return {"abstained": True, "reason": "log_path or log_text is required", "fallback": fallback,
                "failures": [], "pointers": []}

    lines = text.splitlines()
    records = _parse(lines)
    if not records:
        return {"abstained": True, "reason": "no failure record (javac error or Surefire failure line) in the log",
                "fallback": fallback, "failures": [], "pointers": []}
    packages = _packages(index)
    failures = []
    for rec in records[:MAX_FAILURES]:
        res = _resolve(rec, index, packages)
        f = {"key": rec["key"], "kind": rec["kind"], "category": _category(rec), "message": rec["message"].split("\n")[0][:200]}
        if rec["kind"] == "test":
            f.update({"test": rec["test"], "exception": rec["exception"], "fault_frame": res["fault"], "test_frame": res["test"]})
        else:
            f["location"] = res["location"]
            if "\n" in rec["message"]:
                f["details"] = rec["message"].split("\n", 1)[1][:200]
        failures.append(f)

    lm_calls = []
    if use_lm:
        budget = int(limits.get("max_sub_calls", 0))
        fan_out = max(1, int(limits.get("max_fan_out", 1)))
        unbounded = context.get("locality") == "unbounded"
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 12000)
        by_key = {r["key"]: r for r in records}
        pending = failures[:budget]
        for start in range(0, len(pending), fan_out):
            batch = pending[start:start + fan_out]
            prompts = [_prompt(by_key[f["key"]], lines, text, unbounded, bound) for f in batch]
            replies = llm_query_batched(prompts) if len(prompts) > 1 else [llm_query(prompts[0])]
            for f, reply in zip(batch, replies):
                reply = str(reply)
                lm_calls.append({"call": len(lm_calls), "item": f["key"]})
                if reply.startswith("Error:"):
                    f["lm_category"] = "error"
                    continue
                f["lm_category"] = _lm_category(reply)
                if f["kind"] == "test":
                    f["lm_fault_frame"] = _lm_frame(reply)

    result = {
        "abstained": False,
        "summary": "{} failure record(s): {} compiler error(s), {} failing test(s); {} with a production-code frame.".format(
            len(records), sum(1 for r in records if r["kind"] == "compile"), sum(1 for r in records if r["kind"] == "test"),
            sum(1 for f in failures if f.get("fault_frame"))),
        "failures": failures,
        "pointers": _pointers(failures),
        "lm_calls": lm_calls,
        "sub_calls": len(lm_calls),
    }
    if len(records) > len(failures):
        result["omitted_failures"] = len(records) - len(failures)
    # Stay within the declared output bound: drop the last records first.
    cap = int(limits.get("max_output_chars", 6000))
    while len(failures) > 1 and len(json.dumps(result)) > cap:
        failures.pop()
        result["pointers"] = _pointers(failures)
        result["omitted_failures"] = len(records) - len(failures)
    if not result["pointers"]:
        result.update({"abstained": True, "reason": "no failure names a workspace source line", "fallback": fallback})
    return result
