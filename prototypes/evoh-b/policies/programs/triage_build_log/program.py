"""Seed C11 LM program: `triage_build_log`.

Deterministically parses a failed Maven / Surefire / javac log into failure records: each compiler
error with its workspace `file:line`, and each failing test with its exception, its production stack
frames and the first frame in test code. For each failing test it ranks fault-site candidates
(`candidates`, at most 8, unique by method, each with its provenance `via`): the production stack
frames (top first), then the production methods called in the failing test statements, then those
called in the failing test method, then one call-graph hop from those. A called name resolves to the
production declarations of that name whose class the test file (for the hop, the calling method's
file) names. The failing tests' code is the kernel's `failing_tests` context (only the test methods
the log names, read from the run workspace's test roots). The rule-based fault site is the first
candidate (`rule_fault_site`; the pre-Q1b first-frame rule is `rule_fault_site_frame`). For each
failing test with candidates, one bounded sub-call (that failure only: its head, failing statements,
test method and each candidate's code) asks which candidate is the most likely fault site, or NONE,
plus the failure's category; the answer is `lm_fault_site` (a listed candidate, NONE, or an
abstention when the answer names none). The failing tests are then grouped into defects by fault
site, deterministically: `defects` by the sub-model's sites, `rule_defects` by the rule's. With
`context["locality"] == "unbounded"` (a run setting) each sub-call gets the bounded input and then the
whole log, the whole test file and the candidates' whole files; the question and the candidates are the same.
Records are listed and asked round robin across test classes; the output bound is kept by listing fewer
candidates per record before any record is dropped.

Runs inside the sandboxed worker: reads only `args`, `context["artifacts"]`, `context["files"]`,
`context["index"]` and `context["failing_tests"]`.
"""
import json
import re

CATEGORIES = ("COMPILE_ERROR", "ASSERTION_FAILURE", "EXCEPTION", "TIMEOUT", "OTHER")
ASSERTION_TYPES = {"AssertionError", "AssertionFailedError", "ComparisonFailure", "AssertionErrorWithFacts",
                   "MultipleFailuresError", "ArrayComparisonFailure"}
TIMEOUT_TYPES = {"TestTimedOutException", "TimeoutException"}
MAX_FAILURES = 12
MAX_LISTED_FRAMES = 8
MAX_CANDIDATES = 8
MESSAGE_CHARS = 300
TEST_METHOD_CHARS = 2000
CANDIDATE_CHARS = 600
CANDIDATE_CODE_CHARS = 4800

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
    """location (compiler), test (first test frame) and listed (production frames: the fault-site options) of a
    record. `listed` holds (Class.method, pointer) unique by Class.method, top of the stack first, at most
    MAX_LISTED_FRAMES; its first frame is the rule-based fault site."""
    out = {"location": None, "test": None, "listed": []}
    if rec["kind"] == "compile":
        rel = _suffix(rec["path"], index)
        if rel and 1 <= rec["line"] <= index.get(rel, 0):
            out["location"] = "{}:{}".format(rel, rec["line"])
        return out
    seen = set()
    for f in rec["frames"]:
        src = _source(f["cls"], f["file"], packages)
        if src is None or f["line"] is None or not 1 <= f["line"] <= index.get(src[0], 0):
            continue
        label = "{}.{}".format(f["cls"].rpartition(".")[2], f["method"])
        pointer = "{}:{}".format(src[0], f["line"])
        if src[1] == "main" and label not in seen and len(out["listed"]) < MAX_LISTED_FRAMES:
            seen.add(label)
            out["listed"].append((label, pointer))
        elif src[1] == "test" and out["test"] is None:
            out["test"] = {"frame": label, "pointer": pointer}
    return out


def _field(reply, name):
    m = re.search(r"(?im)^[\s*_`>-]*" + name + r"[\s*_`]*:\s*(.*?)\s*$", reply)
    return m.group(1).strip().strip("`*_").strip() if m else None


def _lm_category(reply):
    v = re.sub(r"[^A-Z_]", "", (_field(reply, "CATEGORY") or "").upper().replace(" ", "_"))
    return v if v in CATEGORIES else "unparsed"


# ---- Java source reading: comments and literals masked, method declarations, called names ----------------------

KEYWORDS = {
    "if", "for", "while", "switch", "catch", "try", "else", "return", "new", "throw", "do", "case", "default",
    "synchronized", "assert", "break", "continue", "instanceof", "this", "super", "class", "interface", "enum",
    "record", "import", "package", "goto", "const", "finally", "yield", "var",
}
MODIFIERS = {
    "public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
    "strictfp", "transient", "volatile", "sealed", "non-sealed",
}
CALL = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _mask(text):
    """Comments and string/char literal contents replaced by spaces; offsets and newlines kept."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j == -1 else j + 3
            for k in range(i + 3, max(i + 3, j - 3)):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif c in ('"', "'"):
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _close(s, i, op, cl):
    depth = 0
    for k in range(i, len(s)):
        if s[k] == op:
            depth += 1
        elif s[k] == cl:
            depth -= 1
            if depth == 0:
                return k
    return -1


def _generics(s):
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"<[^<>]*>", " ", s)
    return s


def _mask_annotations(masked):
    out = list(masked)
    for m in re.finditer(r"@[\w.$]+\s*\(", masked):
        end = _close(masked, m.end() - 1, "(", ")")
        for k in range(m.end(), end if end >= 0 else len(masked)):
            if out[k] != "\n":
                out[k] = " "
    return "".join(out)


def _decls(text):
    """Method declarations: {name, name_line, start_line, end_line, owner, body}; `owner` is the named type the method
    is a direct member of ("" in an anonymous class), `body` the masked body."""
    masked = _mask_annotations(_mask(text))
    owners = []
    for tm in re.finditer(r"\b(class|interface|enum|record)\s+([\w$]+)[^;{}]*\{", masked):
        opening = tm.end() - 1
        closing = _close(masked, opening, "{", "}")
        if closing >= 0:
            owners.append((opening, closing, tm.group(2)))
    out = []
    for m in re.finditer(r"\b([A-Za-z_$][\w$]*)\s*\(", masked):
        name = m.group(1)
        if name in KEYWORDS:
            continue
        back = m.start() - 1
        while back >= 0 and masked[back].isspace():
            back -= 1
        if back >= 0 and masked[back] in ".$":
            continue
        seg = max(masked.rfind(";", 0, m.start()), masked.rfind("{", 0, m.start()), masked.rfind("}", 0, m.start())) + 1
        prefix = masked[seg:m.start()]
        cleaned = re.sub(r"@[\w.$]+(\s*\([^()]*(\([^()]*\)[^()]*)*\))?", " ", prefix)
        toks = _generics(cleaned).replace("[", " ").replace("]", " ").split()
        if not toks or any(t in ("=", "->", "(", ")", "?", ":", "+", "-", "!", ".", ",", "&&", "||") for t in toks):
            continue
        if any(not re.match(r"^[\w$.]+$", t) for t in toks):
            continue
        if toks[-1] in KEYWORDS or toks[-1] in MODIFIERS or any(t not in MODIFIERS for t in toks[:-1]):
            continue
        p_open = m.end() - 1
        p_close = _close(masked, p_open, "(", ")")
        if p_close < 0:
            continue
        rest = masked[p_close + 1:]
        tail = re.match(r"\s*(?:throws\s+[\w$.<>,\s]+?)?\s*([{;])", rest)
        body = ""
        if not tail:
            dm = re.match(r"\s*default\b[^;{}]*;", rest)
            if not dm:
                continue
            end = p_close + dm.end()
        else:
            end = p_close + tail.end()
            if tail.group(1) == "{":
                b_open = p_close + 1 + tail.end() - 1
                b_close = _close(masked, b_open, "{", "}")
                body = masked[b_open:b_close + 1] if b_close > 0 else masked[b_open:]
                end = b_close if b_close > 0 else len(masked) - 1
        start = seg + len(prefix) - len(prefix.lstrip())
        owner = next((o for o in reversed(owners) if o[0] < m.start() < o[1]), None)
        direct = bool(owner and masked.count("{", 0, m.start()) - masked.count("}", 0, m.start())
                      == masked.count("{", 0, owner[0]) - masked.count("}", 0, owner[0]) + 1)
        out.append({"name": name, "name_line": masked.count("\n", 0, m.start()) + 1,
                    "start_line": masked.count("\n", 0, start) + 1, "end_line": masked.count("\n", 0, end) + 1,
                    "owner": owner[2] if owner and direct else "", "body": body})
    return out


def _calls(code):
    """Names called in Java code, in order of first occurrence (keywords, `new X(` and `@X(` skipped)."""
    masked = _mask(code)
    out = []
    for m in CALL.finditer(masked):
        name = m.group(1)
        if name in KEYWORDS or name in out:
            continue
        before = masked[max(0, m.start() - 24):m.start()]
        if re.search(r"(?:^|[^\w$])new\s*$", before) or before.endswith("@"):
            continue
        out.append(name)
    return out


def _types(masked):
    return {t for t in IDENT.findall(masked) if t[0].isupper()}


def _main_index(files):
    """Production declarations by name (overloads collapsed into (file, owner, name)) with each one's first
    declaration line and span, its masked bodies, and each file's type-like names and declarations."""
    idx = {"by_name": {}, "line": {}, "span": {}, "bodies": {}, "types": {}, "decls": {}}
    for rel in sorted(files):
        if "/src/main/java/" not in "/" + rel:
            continue
        text = str(files[rel])
        idx["types"][rel] = _types(_mask(text))
        decls = sorted(_decls(text), key=lambda d: d["name_line"])
        idx["decls"][rel] = decls
        for d in decls:
            ident = (rel, d["owner"], d["name"])
            if ident not in idx["line"]:
                idx["line"][ident] = d["name_line"]
                idx["span"][ident] = (d["start_line"], d["end_line"])
                idx["by_name"].setdefault(d["name"], []).append(ident)
            idx["bodies"].setdefault(ident, []).append(d["body"])
    for name in idx["by_name"]:
        idx["by_name"][name] = sorted(idx["by_name"][name])
    return idx


def _label(ident):
    rel, owner, name = ident
    return "{}.{}".format(owner, name) if owner else "{}$anon.{}".format(rel.rsplit("/", 1)[-1][:-len(".java")], name)


def _identity(label, pointer):
    """The method a candidate names, however it was found: `<file>#<owner>.<method>`."""
    cls, _, meth = str(label).rpartition(".")
    seg = cls.split("$")[-1]
    owner = "" if seg.isdigit() or seg == "anon" else seg
    lam = re.fullmatch(r"lambda\$([\w]+?)\$\d+", meth)
    return "{}#{}.{}".format(str(pointer or "").rpartition(":")[0], owner, lam.group(1) if lam else meth)


def _named_in(ident, names):
    return ident[1] in names or ident[0].rsplit("/", 1)[-1][:-len(".java")] in names


def _candidates(listed, ctx, idx):
    """Fault-site options in rank order, unique by method, at most MAX_CANDIDATES: the stack's production frames,
    then production methods called in the failing statements, then in the failing test method, then one hop (the
    methods those call). A called name resolves to every production declaration of that name whose class the test
    file (or, for the hop, the calling method's file) names; a name's declarations in path order."""
    out = []
    seen = set()

    def add(site, pointer, via):
        ident = _identity(site, pointer)
        if ident not in seen and len(out) < MAX_CANDIDATES:
            seen.add(ident)
            out.append({"site": site, "pointer": pointer, "via": via})

    for label, pointer in listed:
        add(label, pointer, "frame")
    ctx = ctx if isinstance(ctx, dict) else {}
    names = set(str(t) for t in ctx.get("named_types") or ())
    method = ctx.get("method") if isinstance(ctx.get("method"), dict) else {}
    called = []
    for via, fragments in (("line_call", [str(s.get("text") or "") for s in ctx.get("statements") or () if isinstance(s, dict)]),
                           ("body_call", [str(method.get("text") or "")])):
        for name in _calls("\n".join(fragments)):
            for ident in idx["by_name"].get(name, ()):
                if _named_in(ident, names):
                    add(_label(ident), "{}:{}".format(ident[0], idx["line"][ident]), via)
                    if ident not in called:
                        called.append(ident)
    for caller in called:
        if len(out) >= MAX_CANDIDATES:
            break
        local = idx["types"].get(caller[0], set())
        for body in idx["bodies"].get(caller, ()):
            for name in _calls(body):
                for ident in idx["by_name"].get(name, ()):
                    if _named_in(ident, local):
                        add(_label(ident), "{}:{}".format(ident[0], idx["line"][ident]), "hop")
    return out


# ---- the fault-site question ------------------------------------------------------------------------------------

def _lm_site(reply, cands):
    """The FAULT_SITE answer: a listed candidate's site, NONE, or None (unparsed, or not a listed candidate)."""
    v = _field(reply, "FAULT_SITE")
    if v is None:
        return None
    v = re.sub(r"^at\s+", "", v, flags=re.I)
    num = re.fullmatch(r"(\d+)[.)]?", v)
    labels = [c["site"] for c in cands]
    if num:
        n = int(num.group(1))
        return labels[n - 1] if 1 <= n <= len(labels) else None
    v = re.sub(r"^\d+[.)]\s*", "", v).split("(")[0].strip()
    v = (v.split() or [""])[0].rstrip(".")
    if v.upper() in ("NONE", "N/A", "NULL", "-"):
        return "NONE"
    parts = [p for p in v.rsplit("/", 1)[-1].split(".") if p]
    label = ".".join(parts[-2:]) if len(parts) >= 2 else v
    return label if label in labels else None


def _display(rec):
    if rec["kind"] == "test":
        return rec["test"]
    return "{}:[{},{}]".format(rec["path"], rec["line"], rec["col"])


def _excerpt(c, files, idx):
    """A candidate's code for the bounded prompt: its declaration (a frame: the frame line, then the declaration
    around it), at most CANDIDATE_CHARS."""
    rel, _, line = c["pointer"].rpartition(":")
    lines = str(files.get(rel) or "").splitlines()
    n = int(line)
    head = ""
    if c["via"] == "frame":
        head = "line {}: {}\n".format(n, lines[n - 1].strip() if 0 < n <= len(lines) else "")
        around = [d for d in idx["decls"].get(rel, ()) if d["start_line"] <= n <= d["end_line"]]
        inner = max(around, key=lambda d: d["start_line"]) if around else None
        span = (inner["start_line"], inner["end_line"]) if inner else None
    else:
        span = next((idx["span"][k] for k in idx["by_name"].get(c["site"].rpartition(".")[2], ())
                     if k[0] == rel and idx["line"][k] == n), None)
    body = "\n".join(lines[span[0] - 1:span[1]]) if span else ""
    text = head + body
    return text if len(text) <= CANDIDATE_CHARS else text[:CANDIDATE_CHARS - 1] + "…"


def _question(rec, cands):
    rows = ["{}. {} [{}] ({})".format(i, c["site"], c["via"], c["pointer"]) for i, c in enumerate(cands, 1)]
    return "\n\nCandidate fault sites:\n" + "\n".join(rows) + "\n\nAnswer for the failure {}.".format(_display(rec))


def _prompt(rec, cands, ctx, files, idx, lines, text, unbounded, bound, bounded_bound):
    """One failure only; the question (the numbered candidates and the failure named) is the same in both modes.
    Bounded: the failure's head, its failing statements, its test method and each candidate's code, capped. Unbounded:
    all of that, then the whole log (a window around the record when it does not fit), the whole test file and the
    whole files of the candidates, within the declared bound: a superset of the bounded input."""
    tail = _question(rec, cands)
    ctx = ctx if isinstance(ctx, dict) else {}
    body = _bounded_body(rec, cands, ctx, files, idx)[:max(0, bounded_bound - len(tail))]
    if not unbounded:
        return body + tail
    room = max(0, bound - len(tail) - len(body))
    head = "\n\nBuild log (whole):\n"
    log = text
    if len(head) + len(log) > room:  # the largest window around the record that leaves room for nothing else
        head = "\n\nBuild log (window around the failure):\n"
        start = len("\n".join(lines[:rec["first"]]))
        width = max(0, room - len(head))
        lo = max(0, min(start - width // 2, len(text) - width))
        log = text[lo:lo + width]
    rest = head + log
    if ctx.get("file_text"):
        rest += "\n\nTest file {} (whole file):\n{}".format(ctx.get("test_file"), ctx["file_text"])
    for rel in dict.fromkeys(c["pointer"].rpartition(":")[0] for c in cands):
        rest += "\n\nSource file {} (whole file):\n{}".format(rel, files.get(rel, ""))
    return body + rest[:room] + tail


def _bounded_body(rec, cands, ctx, files, idx):
    exc = rec["exception"] or "(no exception type shown)"
    msg = rec["message"].strip()[:MESSAGE_CHARS]
    parts = ["Failure record:\nFailing test: {} ({})\nException: {}{}".format(rec["test"], rec["marker"], exc, ": " + msg if msg else "")]
    stmts = [s for s in ctx.get("statements") or () if isinstance(s, dict)]
    if stmts:
        parts.append("Failing test statements:\n" + "\n".join("{}:{}:\n{}".format(s.get("file"), s.get("line"), s.get("text")) for s in stmts))
    method = ctx.get("method") if isinstance(ctx.get("method"), dict) else None
    if method:
        mt = str(method.get("text") or "")
        parts.append("Failing test method ({}:{}):\n{}".format(ctx.get("test_file"), method.get("start_line"),
                                                                 mt if len(mt) <= TEST_METHOD_CHARS else mt[:TEST_METHOD_CHARS - 1] + "…"))
    code = "\n".join("{}. {} ({}):\n{}".format(i, c["site"], c["pointer"], _excerpt(c, files, idx)) for i, c in enumerate(cands, 1))
    parts.append("Candidate code:\n" + code[:CANDIDATE_CODE_CHARS])
    return "\n\n".join(parts)


def _site(cands, label):
    c = next((c for c in cands if c["site"] == label), None)
    return {"frame": c["site"], "pointer": c["pointer"], "via": c["via"]} if c else {"frame": "NONE", "pointer": None}


def _defects(sites):
    """Records grouped by fault site, the same method (record order; a record without a site is a defect of its own)."""
    out = []
    by_site = {}
    for key, frame, pointer in sites:
        named = bool(frame) and frame != "NONE"
        ident = _identity(frame, pointer) if named else ""
        if named and ident in by_site:
            by_site[ident]["records"].append(key)
            continue
        d = {"id": "D{}".format(len(out) + 1), "records": [key],
             "fault_site": {"frame": frame if named else "NONE", "pointer": pointer if named else None}}
        if named:
            by_site[ident] = d
        out.append(d)
    return out


def _pointers(failures):
    out = []
    for f in failures:
        for p in (f.get("location"), (f.get("rule_fault_site") or {}).get("pointer"),
                  (f.get("rule_fault_site_frame") or {}).get("pointer"), (f.get("lm_fault_site") or {}).get("pointer"),
                  (f.get("test_frame") or {}).get("pointer")):
            if p and p not in out:
                out.append(p)
    return out


def _group(rec):
    return "test:" + rec["test"].partition("#")[0] if rec["kind"] == "test" else "compile:" + rec["path"]


def _round_robin(records):
    """Records in the order they are listed and asked: round robin across test classes (a compiler error: its file),
    in order of first appearance, each class's records in log order."""
    groups = {}
    for r in records:
        groups.setdefault(_group(r), []).append(r)
    out = []
    for i in range(max([len(g) for g in groups.values()] or [0])):
        out.extend(g[i] for g in groups.values() if i < len(g))
    return out


def _finish(result, failures, records):
    tests = [f for f in failures if f["kind"] == "test"]
    asked = list(dict.fromkeys(c["item"] for c in result["lm_calls"]))
    classes = {r["key"]: r["test"].partition("#")[0] for r in records if r["kind"] == "test"}
    result.update({"records_total": len(records), "records_asked": len(asked),
                   "test_classes_total": len(set(classes.values())),
                   "test_classes_asked": len({classes[k] for k in asked if k in classes})})
    result["failures"] = failures
    result["pointers"] = _pointers(failures)
    result["defects"] = _defects([(f["key"], (f.get("lm_fault_site") or {}).get("frame"),
                                   (f.get("lm_fault_site") or {}).get("pointer")) for f in tests])
    result["rule_defects"] = _defects([(f["key"], f["rule_fault_site"]["frame"], f["rule_fault_site"]["pointer"])
                                       for f in tests])
    result["summary"] = "{} failure record(s): {} compiler error(s), {} failing test(s){}.".format(
        len(records), sum(1 for r in records if r["kind"] == "compile"), sum(1 for r in records if r["kind"] == "test"),
        "; {} defect(s) by the sub-model's fault sites, {} by the rule's (the first candidate)".format(
            len(result["defects"]), len(result["rule_defects"])) if tests else "")
    if len(records) > len(failures):
        result["omitted_failures"] = len(records) - len(failures)


def _ask(prompts, llm_query):
    if len(prompts) == 1:
        return [llm_query(prompts[0])]
    try:
        return llm_query_batched(prompts)
    except NameError:  # a host that offers `llm_query` only
        return [llm_query(p) for p in prompts]


def run(args, context, llm_query):
    limits = context.get("limits") or {}
    files = context.get("files") or {}
    index = context.get("index") or {rel: len(str(t).splitlines()) for rel, t in files.items()}
    artifacts = context.get("artifacts") or {}
    failing_tests = context.get("failing_tests") or {}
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
    idx = _main_index(files) if any(r["kind"] == "test" for r in records) else None
    failures = []
    cands_of = {}
    order = _round_robin(records)
    chosen = order[:MAX_FAILURES]  # every test class served before any gets a second record
    for rec in sorted(chosen, key=lambda r: r["first"]):
        res = _resolve(rec, index, packages)
        f = {"key": rec["key"], "kind": rec["kind"], "category": _category(rec), "message": rec["message"].split("\n")[0][:200]}
        if rec["kind"] == "test":
            cands = _candidates(res["listed"], failing_tests.get(rec["key"]), idx)
            cands_of[rec["key"]] = cands
            frame0 = res["listed"][0] if res["listed"] else None
            f.update({"test": rec["test"], "exception": rec["exception"], "test_frame": res["test"],
                      "listed_frames": [label for label, _ in res["listed"]], "candidates": cands,
                      "rule_fault_site": _site(cands, cands[0]["site"] if cands else "NONE"),
                      "rule_fault_site_frame": {"frame": frame0[0], "pointer": frame0[1]} if frame0 else {"frame": "NONE", "pointer": None}})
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
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 16000)
        by_key = {r["key"]: r for r in records}
        bounded_bound = int(limits.get("max_input_chars") or 16000)
        # One fault-site question per listed failing test with at least one candidate, in round-robin order.
        by_failure = {f["key"]: f for f in failures}
        pending = [by_failure[r["key"]] for r in chosen if r["kind"] == "test" and cands_of[r["key"]]][:budget]
        for start in range(0, len(pending), fan_out):
            batch = pending[start:start + fan_out]
            prompts = [_prompt(by_key[f["key"]], cands_of[f["key"]], failing_tests.get(f["key"]), files, idx, lines, text,
                               unbounded, bound, bounded_bound) for f in batch]
            replies = _ask(prompts, llm_query)
            for f, reply in zip(batch, replies):
                reply = str(reply)
                call = len(lm_calls)
                lm_calls.append({"call": call, "item": f["key"]})
                if reply.startswith("Error:"):
                    f["lm_category"] = "error"
                    f["lm_fault_site"] = {"frame": None, "pointer": None, "abstained": True, "reason": "no answer",
                                          "lm_call": call}
                    continue
                f["lm_category"] = _lm_category(reply)
                site = _lm_site(reply, cands_of[f["key"]])
                if site is None:
                    f["lm_fault_site"] = {"frame": None, "pointer": None, "abstained": True,
                                          "reason": "the answer names no listed candidate", "lm_call": call}
                else:
                    f["lm_fault_site"] = dict(_site(cands_of[f["key"]], site), lm_call=call)

    result = {"abstained": False, "summary": "", "lm_calls": lm_calls, "sub_calls": len(lm_calls)}
    _finish(result, failures, records)
    # Stay within the declared output bound: list fewer candidates per record first (the first ones, counting the
    # rest), then leave out the frame lists and shorten the messages, and drop records (the last in round-robin order)
    # only when that is still too much.
    cap = int(limits.get("max_output_chars", 20000))
    for k in (4, 2, 1):
        if len(json.dumps(result)) <= cap:
            break
        for f in failures:
            full = cands_of.get(f["key"]) or []
            if f["kind"] == "test" and len(full) > k:
                f["candidates"], f["candidates_omitted"] = full[:k], len(full) - k
        _finish(result, failures, records)
    if len(json.dumps(result)) > cap:  # then the frame list (the candidates name the frames) and the message excerpts
        for f in failures:
            f.pop("listed_frames", None)
            for k in ("message", "details"):
                if len(f.get(k) or "") > 80:
                    f[k] = f[k][:79] + "…"
        _finish(result, failures, records)
    rank = {r["key"]: i for i, r in enumerate(order)}
    while len(failures) > 1 and len(json.dumps(result)) > cap:
        failures.remove(max(failures, key=lambda f: rank[f["key"]]))
        _finish(result, failures, records)
    if not result["pointers"]:
        result.update({"abstained": True, "reason": "no failure names a workspace source line", "fallback": fallback})
    return result
