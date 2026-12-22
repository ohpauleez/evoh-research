"""Seed C11 LM program: `profile_hotspots`.

Deterministically ranks the project's methods in a CPU profile by project self time (each sample
credited to its topmost frame in the production sources: the method's own code and the library code it
calls; a JFR recording the kernel converts to execution-sample stacks, `jfr print` output, collapsed
stacks or a hot-method table) and points at each hot method's declaration and its most sampled line in
the production sources. A sub-model maps each hot frame to its declaration from a bounded slice (the numbered
signatures of the same-named methods of its class); its answer is returned as `lm_declaration` and
checked by the kernel against its own Java re-parse, never trusted for the pointer. With
`context["locality"] == "unbounded"` (a run setting) the sub-call gets the bounded input and then the whole
numbered source file; the question is the same.

Runs inside the sandboxed worker: reads only `args`, `context["artifacts"]`, `context["files"]` and
`context["index"]`.
"""
import json
import re

DEFAULT_TOP = 5
MAX_TOP = 10
MAX_CANDIDATES = 8
FRAME = re.compile(r"^([A-Za-z_$][\w$]*(?:[./][A-Za-z_$][\w$]*)*)\.([A-Za-z_$<][\w$<>]*)(?:\(([^)]*)\))?(?:\s+line:\s*(\d+))?")
KEYWORDS = {
    "if", "for", "while", "switch", "catch", "try", "else", "return", "new", "throw", "do", "case", "default",
    "synchronized", "assert", "break", "continue", "instanceof", "this", "super", "class", "interface", "enum",
    "record", "import", "package", "goto", "const", "finally", "yield", "var",
}
MODIFIERS = {
    "public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
    "strictfp", "transient", "volatile", "sealed", "non-sealed",
}


# ---- profiles --------------------------------------------------------------------------------------

def _simple_type(t):
    t = re.sub(r"<.*>", "", t.strip()).replace("...", "[]")
    dims = t.count("[]")
    return re.split(r"[.$/]", t.replace("[]", "").strip())[-1] + "[]" * dims


def _frame(text):
    t = re.sub(r"_\[[a-z0-9]\]$", "", text.strip())
    m = FRAME.match(t)
    if not m:
        return None
    params = None if m.group(3) is None else tuple(_simple_type(p) for p in m.group(3).split(",") if p.strip())
    cls = m.group(1).replace("/", ".")
    key = "{}.{}".format(cls, m.group(2)) + ("" if params is None else "({})".format(", ".join(params)))
    return {"cls": cls, "method": m.group(2), "params": params, "line": int(m.group(4)) if m.group(4) else None, "key": key}


def _stacks(text):
    """[(count, frames top first)] and the format: evoh-stacks, jfr-print, hot-methods or collapsed."""
    stacks = []
    fmt = ""
    lines = text.splitlines()
    event = ""
    i = 0
    while i < len(lines):
        s = lines[i]
        st = s.strip()
        if not st or st.startswith("#"):
            i += 1
            continue
        em = re.match(r"^([\w.]+)\s*\{$", st)
        if em:
            event = em.group(1)
            i += 1
            continue
        if st.startswith("stackTrace = ["):
            j = i + 1
            frames = []
            while j < len(lines) and lines[j].strip() != "]":
                f = _frame(lines[j])
                if f:
                    frames.append(f)
                j += 1
            if frames and event in ("", "jdk.ExecutionSample"):
                stacks.append((1, frames))
                fmt = fmt or "jfr-print"
            i = j + 1
            continue
        m = re.match(r"^(\d+)\t(.+)$", s)
        if m:
            frames = [f for f in (_frame(p) for p in m.group(2).split(" <- ")) if f]
            if frames:
                stacks.append((int(m.group(1)), frames))
                fmt = fmt or "evoh-stacks"
            i += 1
            continue
        m = re.match(r"^\s*(\d+)\s+(\S.*\))\s*$", s)
        row = (m.group(1), m.group(2)) if m else None
        if row is None:
            m = re.match(r"^(\S.*\))\s+(\d+)\s+[\d.]+%\s*$", s)
            row = (m.group(2), m.group(1)) if m else None
        if row is not None:
            f = _frame(row[1])
            if f:
                stacks.append((int(row[0]), [f]))
                fmt = fmt or "hot-methods"
            i += 1
            continue
        m = re.match(r"^(\S+(?:;\S+)*)\s+(\d+)$", st)
        if m:
            frames = [f for f in (_frame(p) for p in reversed(m.group(1).split(";"))) if f]
            if frames:
                stacks.append((int(m.group(2)), frames))
                fmt = fmt or "collapsed"
        i += 1
    return stacks, fmt


def _rank(stacks, is_project):
    """Project self time: each stack's count goes to its topmost project frame (the first frame, top first, in the
    production sources), with that frame's line; also the self samples of every top frame."""
    samples = {}
    lines = {}
    first = {}
    self_samples = {}
    total = 0
    for n, frames in stacks:
        total += n
        top = frames[0]["key"]
        self_samples[top] = self_samples.get(top, 0) + n
        f = None
        for fr in frames:
            if is_project(fr["cls"]):
                f = fr
                break
        if f is None:
            continue
        samples[f["key"]] = samples.get(f["key"], 0) + n
        first.setdefault(f["key"], f)
        if f["line"] is not None:
            per = lines.setdefault(f["key"], {})
            per[f["line"]] = per.get(f["line"], 0) + n
    ranked = []
    for key, n in samples.items():
        per = lines.get(key)
        hot = min(per, key=lambda ln: (-per[ln], ln)) if per else None
        ranked.append(dict(first[key], samples=n, hot_line=hot))
    ranked.sort(key=lambda h: (-h["samples"], h["key"]))
    return ranked, total, self_samples


# ---- sources ---------------------------------------------------------------------------------------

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


def _source(cls, packages):
    outer = cls.split("$", 1)[0]
    pkg, _, simple = outer.rpartition(".")
    hits = packages.get((pkg.replace(".", "/") + "/" if pkg else "") + simple + ".java") or []
    return hits[0] if hits else None


def _blank(out, start, end):
    for k in range(start, end):
        if out[k] != "\n":
            out[k] = " "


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


def _code(text):
    """Comments, literals and annotation arguments blanked (offsets and newlines kept)."""
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "//":
            j = text.find("\n", i)
            j = n if j < 0 else j
            _blank(out, i, j)
            i = j
        elif two == "/*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            _blank(out, i, j)
            i = j
        elif text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j < 0 else j + 3
            _blank(out, i + 3, max(i + 3, j - 3))
            i = j
        elif text[i] in "\"'":
            q = text[i]
            j = i + 1
            while j < n and text[j] != q and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            _blank(out, i + 1, min(j, n))
            i = j + 1
        else:
            i += 1
    joined = "".join(out)
    for m in re.finditer(r"@[\w.$]+\s*\(", joined):
        end = _close(joined, m.end() - 1, "(", ")")
        _blank(out, m.end(), end if end >= 0 else len(joined))
    return "".join(out)


def _strip_generics(s):
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"<[^<>]*>", " ", s)
    return s


def _param_types(params):
    p = re.sub(r"@[\w.$]+", " ", _strip_generics(params))
    out = []
    for part in p.split(","):
        toks = [t for t in part.replace("...", "[] ").split() if t != "final"]
        if len(toks) >= 2:
            out.append(_simple_type("".join(toks[:-1]) + "[]" * toks[-1].count("[]")))
    return tuple(out)


def _members(text, owner):
    """Method declarations that are direct members of the type named `owner`: {name, line, start, end, params}."""
    code = _code(text)
    tm = re.search(r"\b(class|interface|enum|record)\s+" + re.escape(owner) + r"\b[^;{}]*\{", code)
    if not tm:
        return []
    t_open = tm.end() - 1
    t_close = _close(code, t_open, "{", "}")
    t_close = len(code) if t_close < 0 else t_close
    depth = code.count("{", 0, t_open) - code.count("}", 0, t_open)
    found = []
    for m in re.finditer(r"([A-Za-z_$][\w$]*)\s*\(", code[:t_close]):
        if m.start() <= t_open or m.group(1) in KEYWORDS:
            continue
        back = m.start() - 1
        while back >= 0 and code[back].isspace():
            back -= 1
        if back >= 0 and code[back] in ".$":
            continue
        if code.count("{", 0, m.start()) - code.count("}", 0, m.start()) != depth + 1:
            continue
        cut = max(code.rfind(";", 0, m.start()), code.rfind("{", 0, m.start()), code.rfind("}", 0, m.start()))
        head = re.sub(r"@[\w.$]+(\s*\((?:[^()]|\([^()]*\))*\))?", " ", code[cut + 1:m.start()])
        words = _strip_generics(head).replace("[", " ").replace("]", " ").split()
        if not words or not all(re.match(r"^[\w$.]+$", w) for w in words):
            continue
        if words[-1] in KEYWORDS or words[-1] in MODIFIERS or any(w not in MODIFIERS for w in words[:-1]):
            continue
        p_close = _close(code, m.end() - 1, "(", ")")
        if p_close < 0:
            continue
        tail = re.match(r"\s*(?:throws\s+[\w$.<>,\s]+?)?\s*([{;])", code[p_close + 1:])
        if tail:
            end = p_close + tail.end()
            if tail.group(1) == "{":
                b_close = _close(code, end, "{", "}")
                end = b_close if b_close > 0 else len(code) - 1
        else:
            dm = re.match(r"\s*default\b[^;{}]*;", code[p_close + 1:])
            if not dm:
                continue
            end = p_close + dm.end()
        lead = len(code[cut + 1:m.start()]) - len(code[cut + 1:m.start()].lstrip())
        found.append({"name": m.group(1), "line": code.count("\n", 0, m.start()) + 1,
                      "start": code.count("\n", 0, cut + 1 + lead) + 1, "end": code.count("\n", 0, end) + 1,
                      "params": _param_types(code[m.end():p_close])})
    return found


def _params_match(decl, frame):
    if len(decl) != len(frame):
        return False
    for d, f in zip(decl, frame):
        if d.count("[]") != f.count("[]"):
            return False
        db, fb = d.replace("[]", ""), f.replace("[]", "")
        if db != fb and not re.match(r"^[A-Z][0-9]?$", db):
            return False
    return True


def _numbered(lines, lo, hi):
    return "\n".join("{}: {}".format(n, lines[n - 1]) for n in range(max(1, lo), min(len(lines), hi) + 1))


def _field(reply, name):
    m = re.search(r"(?im)^[\s*_`>-]*" + name + r"[\s*_`]*:\s*(.*?)\s*$", reply)
    return m.group(1).strip().strip("`*_").strip() if m else None


def run(args, context, llm_query):
    limits = context.get("limits") or {}
    files = context.get("files") or {}
    index = context.get("index") or {rel: len(str(t).splitlines()) for rel, t in files.items()}
    artifacts = context.get("artifacts") or {}
    fallback = "open the profile with `jfr view hot-methods <file>` (or `jfr print --events jdk.ExecutionSample`) and read the hot methods"
    if args.get("profile_path"):
        art = artifacts.get("profile_path") or {}
        if not isinstance(art.get("text"), str):
            return {"abstained": True, "reason": "profile_path could not be loaded: {}".format(art.get("error") or "not provided by the kernel"),
                    "fallback": fallback, "hotspots": [], "pointers": []}
        text = art["text"]
    elif isinstance(args.get("profile_text"), str) and args["profile_text"].strip():
        text = args["profile_text"]
    else:
        return {"abstained": True, "reason": "profile_path or profile_text is required", "fallback": fallback,
                "hotspots": [], "pointers": []}
    try:
        top = max(1, min(MAX_TOP, int(args.get("top") or DEFAULT_TOP)))
    except (TypeError, ValueError):
        top = DEFAULT_TOP

    stacks, fmt = _stacks(text)
    if not stacks:
        return {"abstained": True, "reason": "no stack or hot-method sample was recognized in the profile", "fallback": fallback,
                "hotspots": [], "pointers": []}
    packages = _packages(index)

    def is_project(cls):
        src = _source(cls, packages)
        return src is not None and src[1] == "main"

    ranked, total, self_samples = _rank(stacks, is_project)
    project = [dict(h, file=_source(h["cls"], packages)[0]) for h in ranked]
    top_frames = [{"frame": k, "samples": n} for k, n in sorted(self_samples.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    if not project:
        return {"abstained": True, "reason": "no sampled method belongs to the workspace's production sources",
                "fallback": fallback, "format": fmt, "total_samples": total, "top_frames": top_frames,
                "hotspots": [], "pointers": []}

    hotspots = []
    cache = {}
    for h in project[:top]:
        entry = {"method": h["key"], "samples": h["samples"], "share": round(h["samples"] / total, 4) if total else 0.0,
                 "file": h["file"], "declaration": None, "hot_line": None}
        owner = h["cls"].rsplit("$", 1)[-1] if "$" in h["cls"] else h["cls"].rpartition(".")[2]
        cands = []
        if owner and not owner[0].isdigit() and not h["method"].startswith(("<", "lambda$")):
            key = (h["file"], owner)
            if key not in cache:
                cache[key] = _members(str(files.get(h["file"], "")), owner)
            cands = [d for d in cache[key] if d["name"] == h["method"]]
        matches = cands if h["params"] is None else [d for d in cands if _params_match(d["params"], h["params"])]
        if len(matches) == 1:
            d = matches[0]
            entry["declaration"] = "{}:{}".format(h["file"], d["line"])
            if h["hot_line"] is not None and d["start"] <= h["hot_line"] <= d["end"]:
                entry["hot_line"] = "{}:{}".format(h["file"], h["hot_line"])
        entry["_candidates"] = cands
        entry["_frame"] = h
        hotspots.append(entry)

    lm_calls = []
    if args.get("use_lm", True) is not False:
        budget = int(limits.get("max_sub_calls", 0))
        fan_out = max(1, int(limits.get("max_fan_out", 1)))
        unbounded = context.get("locality") == "unbounded"
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 12000)
        pending = [e for e in hotspots if e["_candidates"]][:budget]
        tail = "\n\nWhich line declares the method of this hot frame?"
        for start in range(0, len(pending), fan_out):
            batch = pending[start:start + fan_out]
            prompts = []
            for e in batch:
                h = e["_frame"]
                src_lines = str(files.get(e["file"], "")).splitlines()
                head = "Hot frame: {}\nMost sampled line: {}\n".format(h["key"], h["hot_line"] if h["hot_line"] is not None else "unknown")
                body = "Declarations named {} in {}:\n".format(h["method"], e["file"]) + "\n...\n".join(
                    _numbered(src_lines, d["start"], max(d["line"], d["start"]) + 1) for d in e["_candidates"][:MAX_CANDIDATES])
                if unbounded:  # the bounded input, then the whole numbered source file
                    rest = "\n\nSource file {} (whole file):\n".format(e["file"]) + _numbered(src_lines, 1, len(src_lines))
                    body += rest[:max(0, bound - len(tail) - len(head) - len(body))]
                prompts.append((head + body)[:max(0, bound - len(tail))] + tail)
            replies = llm_query_batched(prompts) if len(prompts) > 1 else [llm_query(prompts[0])]
            for e, reply in zip(batch, replies):
                reply = str(reply)
                lm_calls.append({"call": len(lm_calls), "item": e["method"]})
                if reply.startswith("Error:"):
                    e["lm_declaration"] = "error"
                    continue
                m = re.match(r"^(\d+|NONE)\b", (_field(reply, "LINE") or "").strip(), re.I)
                e["lm_declaration"] = m.group(1).upper() if m else "unparsed"

    for e in hotspots:
        e.pop("_candidates", None)
        e.pop("_frame", None)
    pointers = []
    for e in hotspots:
        for p in (e["declaration"], e["hot_line"]):
            if p and p not in pointers:
                pointers.append(p)
    result = {
        "abstained": False,
        "summary": "{} samples ({}); top project method {} ({} samples).".format(total, fmt, hotspots[0]["method"], hotspots[0]["samples"]),
        "format": fmt, "total_samples": total, "top_frames": top_frames,
        "hotspots": hotspots, "pointers": pointers, "lm_calls": lm_calls, "sub_calls": len(lm_calls),
    }
    cap = int(limits.get("max_output_chars", 5000))
    while len(json.dumps(result)) > cap and result["top_frames"]:
        result["top_frames"].pop()
    while len(hotspots) > 1 and len(json.dumps(result)) > cap:
        hotspots.pop()
        result["pointers"] = [p for e in hotspots for p in (e["declaration"], e["hot_line"]) if p]
    if not pointers:
        result.update({"abstained": True, "reason": "no hot method resolves to a single declaration in the sources",
                       "fallback": fallback})
    return result
