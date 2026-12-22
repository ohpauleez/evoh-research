"""Seed C11 LM program: `locate_entry_points`.

Deterministically enumerates the entry points related to a named Java class (and optionally a
method): the target, its overloads, methods in the same class that delegate to it, and name
siblings. Aimed at the partial-fix failure class (one overload fixed, a sibling or delegate left
broken). Optionally asks a sub-model to classify each candidate's relation; that answer is
returned as `lm_relation` (with its call index `lm_call`) and checked by the kernel oracle, never
trusted for the entry itself. The sub-model's answers (`lm_relation`, `lm_same_change`) are for
measurement: the kernel shows the caller only the entry points, their relations and pointers. With
`context["locality"] == "unbounded"` (a run setting) each sub-call gets the bounded input and then the
candidate's whole source file; the question is the same.

Runs inside the sandboxed worker: only `context["files"]` (the workspace's Java sources) is read.
"""
import json
import re

_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "try", "else", "return", "new", "throw", "do", "case", "default",
    "synchronized", "assert", "break", "continue", "instanceof", "this", "super", "class", "interface", "enum",
    "record", "import", "package", "goto", "const", "finally", "yield", "var",
}
_MODIFIERS = {
    "public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
    "strictfp", "transient", "volatile", "sealed", "non-sealed",
}
_RELATIONS = ("target", "overload", "delegate", "sibling", "unrelated")
MAX_ENTRIES = 40
BODY_CHARS = 1500


def _blank(text, start, end, out):
    for k in range(start, end):
        if out[k] != "\n":
            out[k] = " "


def _strip_comments_and_strings(text):
    """Same length as `text`, newlines kept; comments and literal contents become spaces."""
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "//":
            j = text.find("\n", i)
            j = n if j < 0 else j
            _blank(text, i, j, out)
            i = j
        elif two == "/*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            _blank(text, i, j, out)
            i = j
        elif text[i] in "\"'":
            q = text[i]
            j = i + 1
            while j < n and text[j] != q and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            _blank(text, i + 1, min(j, n), out)
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _close(s, i, op, cl):
    depth = 0
    for k in range(i, len(s)):
        ch = s[k]
        if ch == op:
            depth += 1
        elif ch == cl:
            depth -= 1
            if depth == 0:
                return k
    return -1


def _code(text):
    """Comments, literals and annotation arguments blanked (offsets and newlines kept)."""
    code = list(_strip_comments_and_strings(text))
    joined = "".join(code)
    for m in re.finditer(r"@[\w.$]+\s*\(", joined):
        end = _close(joined, m.end() - 1, "(", ")")
        for k in range(m.end(), end if end >= 0 else len(joined)):
            if code[k] != "\n":
                code[k] = " "
    return "".join(code)


def _declarations(text):
    """Method declarations as dicts {name, line, start_line, modifiers, params, body}; signatures may span lines."""
    code = _code(text)
    found = []
    for m in re.finditer(r"([A-Za-z_$][\w$]*)\s*\(", code):
        name = m.group(1)
        if name in _KEYWORDS:
            continue
        back = m.start() - 1
        while back >= 0 and code[back].isspace():
            back -= 1
        if back >= 0 and (code[back].isalnum() or code[back] in "_$.") and back == m.start() - 1:
            continue
        if back >= 0 and code[back] == ".":
            continue
        cut = max(code.rfind(";", 0, m.start()), code.rfind("{", 0, m.start()), code.rfind("}", 0, m.start()))
        head = code[cut + 1:m.start()]
        head = re.sub(r"@[\w.$]+(\s*\((?:[^()]|\([^()]*\))*\))?", " ", head)
        prev = None
        while prev != head:
            prev = head
            head = re.sub(r"<[^<>]*>", " ", head)
        words = head.replace("[", " ").replace("]", " ").split()
        if not words or not all(re.match(r"^[\w$.]+$", w) for w in words):
            continue
        mods, rtype = words[:-1], words[-1]
        if rtype in _KEYWORDS or rtype in _MODIFIERS or any(w not in _MODIFIERS for w in mods):
            continue
        p_close = _close(code, m.end() - 1, "(", ")")
        if p_close < 0:
            continue
        tail = re.match(r"\s*(throws\s+[\w$.<>,\s]+?)?\s*([{;])", code[p_close + 1:])
        # An annotation element may carry a default value before its `;` (`boolean nullSafe() default true;`; as the
        # kernel's parser, not an array value in braces).
        tail = tail or re.match(r"\s*()default\b[^;{}]*(;)", code[p_close + 1:])
        if not tail:
            continue
        body = ""
        end = p_close + 1 + tail.end()
        if tail.group(2) == "{":
            b_open = p_close + 1 + tail.end() - 1
            b_close = _close(code, b_open, "{", "}")
            body = code[b_open:b_close + 1] if b_close > 0 else code[b_open:]
            end = b_close + 1 if b_close > 0 else len(code)
        lead = len(code[cut + 1:m.start()]) - len(code[cut + 1:m.start()].lstrip())
        found.append({
            "name": name,
            "line": code.count("\n", 0, m.start()) + 1,
            "start_line": code.count("\n", 0, cut + 1 + lead) + 1,
            "depth": code.count("{", 0, m.start()) - code.count("}", 0, m.start()),
            "pos": m.start(),
            "modifiers": " ".join(mods),
            "params": " ".join(text[m.end():p_close].split()),
            "types": _param_types(code[m.end():p_close]),
            "body": body,
            "source": text[cut + 1 + lead:end],  # the declaration as written: signature and body
        })
    return found


def _type_body(text, type_name):
    """(open, close, kind, depth) of the body of the type declared as `type_name` in `text`, else None."""
    code = _code(text)
    m = re.search(r"\b(class|interface|enum|record)\s+" + re.escape(type_name) + r"\b[^;{}]*\{", code)
    if not m:
        return None
    opening = m.end() - 1
    closing = _close(code, opening, "{", "}")
    return opening, closing if closing >= 0 else len(code), m.group(1), code.count("{", 0, opening) - code.count("}", 0, opening)


def _direct_members(text, type_name):
    """Declarations that are direct members of the named type (nested and anonymous classes excluded)."""
    body = _type_body(text, type_name)
    if body is None:
        return [], ""
    opening, closing, kind, depth = body
    return [d for d in _declarations(text) if opening < d["pos"] < closing and d["depth"] == depth + 1], kind


def _class_files(files, class_name):
    """Main-source files for the class: exact `<Class>.java` (or a fully qualified path suffix). A nested type is in
    its outer type's file: `Outer$Inner`, `pkg.Outer$Inner` and `pkg.Outer.Inner` resolve to `Outer.java` (in `pkg`),
    which must declare every type of the chain."""
    q = class_name.strip()
    parts = q.split(".")
    hits = []
    # A qualified name: the longest package first (`pkg.Type` is the type's own file), then each shorter one, whose
    # remaining segments name a nested type (`pkg.Outer.Inner`).
    for cut in range(len(parts) - 1, 0 if "." in q else -1, -1):
        chain = [c for seg in parts[cut:] for c in seg.split("$")]
        simple = chain[0]
        want_suffix = "/" + "/".join(parts[:cut] + [simple]) + ".java" if cut else None
        for rel in sorted(files):
            if "/src/test/" in "/" + rel or "/test/" in "/" + rel:
                continue
            base = rel.rsplit("/", 1)[-1]
            if want_suffix is not None:
                if ("/" + rel).endswith(want_suffix):
                    hits.append(rel)
            elif base == simple + ".java":
                hits.append(rel)
        hits = [rel for rel in hits if len(chain) == 1 or all(_type_body(files[rel], c) for c in chain)]
        if hits:
            break
    return hits


def _relation(decl, method, same_name_count):
    if not method:
        return "public_entry"
    if decl["name"] == method:
        return "overload" if same_name_count > 1 else "target"
    if re.search(r"\b" + re.escape(method) + r"\s*\(", decl["body"]):
        return "delegate"
    if len(method) >= 4 and (decl["name"].startswith(method[:4]) or method.startswith(decl["name"][:4])):
        return "sibling"
    return "unrelated"


def _strip_generics(s):
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"<[^<>]*>", " ", s)
    return s


def _simple_type(t):
    t = re.sub(r"<.*>", "", t.strip()).replace("...", "[]")
    dims = t.count("[]")
    return re.split(r"[.$/]", t.replace("[]", "").strip())[-1] + "[]" * dims


def _param_types(params):
    """Erased simple parameter types of a declaration's (masked) parameter list."""
    out = []
    for part in re.sub(r"@[\w.$]+", " ", _strip_generics(params)).split(","):
        toks = [t for t in part.replace("...", "[] ").split() if t != "final"]
        if len(toks) >= 2:
            out.append(_simple_type("".join(toks[:-1]) + "[]" * toks[-1].count("[]")))
    return out


def _params_match(decl, given):
    if len(decl) != len(given):
        return False
    for d, g in zip(decl, given):
        if d.count("[]") != g.count("[]"):
            return False
        if d.replace("[]", "") != g.replace("[]", "") and not re.fullmatch(r"[A-Z][0-9]?", d.replace("[]", "")):
            return False
    return True


def _target_args(args):
    """(class name, method, parameter types or None): `Class#method` and `method(types)` are accepted."""
    cls = str(args.get("class_name") or "").strip()
    method = str(args.get("method_name") or "").strip()
    if "#" in cls:
        cls, _, rest = cls.partition("#")
        cls = cls.strip()
        method = method or rest.strip()
    params = None
    m = re.fullmatch(r"([A-Za-z_$][\w$]*)\s*\((.*)\)", method, re.S)
    if m:
        method = m.group(1)
        params = []
        for part in _strip_generics(m.group(2)).split(","):
            toks = [t for t in re.sub(r"@[\w.$]+", " ", part).replace("...", "[] ").split() if t != "final"]
            if toks:
                params.append(_simple_type("".join(toks[:-1]) if len(toks) > 1 and not toks[-1].startswith("[") else "".join(toks)))
    return cls, method, params


def _same_change_answer(reply):
    if reply.startswith("Error:"):
        return "error"
    m = re.search(r"(?im)^[\s*_`>-]*SAME_CHANGE[\s*_`]*:\s*(.*?)\s*$", reply)
    v = m.group(1).strip().strip("`*_").strip() if m else reply
    word = re.match(r"^[^A-Za-z]*([A-Za-z]+)", v)
    w = word.group(1).lower() if word else ""
    return w if w in ("yes", "no") else "unparsed"


def _ask(prompts, llm_query):
    """One reply per prompt: concurrent (`llm_query_batched`, at most `max_fan_out`) where the runtime offers it, else
    one by one (a host that runs the program with `llm_query` only)."""
    if len(prompts) == 1:
        return [llm_query(prompts[0])]
    try:
        return llm_query_batched(prompts)
    except NameError:
        return [llm_query(p) for p in prompts]


def _same_change_calls(entries, class_name, method, params, classify, files, limits, context, llm_query):
    """One sub-call per non-target candidate (at most `max_sub_calls`, in entry order): does it need the same change
    as the target? With `classify_with_lm` the same call also asks the relation. Returns (sub-calls, output notes)."""
    type_name = class_name.split(".")[-1].split("$")[-1]
    named = sorted((e for e in entries if e["method"] == method), key=lambda e: (e["file"], e["line"]))
    target = next((e for e in named if params is None or _params_match(e["_types"], params)), None)
    if target is None:
        return 0, {"same_change_note": "no declaration of {}({}) in {}: no same-change question".format(
            method, ", ".join(params or ()), class_name)}
    notes = {"same_change_target": {"method": method, "params": target["_params"][:80], "pointer": target["pointer"]}}
    candidates = [e for e in entries if e is not target]
    budget = int(limits.get("max_sub_calls", 0))
    fan_out = max(1, int(limits.get("max_fan_out", 1)))
    if len(candidates) > budget:
        notes["same_change_omitted"] = len(candidates) - budget
    unbounded = context.get("locality") == "unbounded"
    bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 12000)
    head_t = "Target method (being changed): {}.{}({}) declared in {}\n".format(
        type_name, method, target["_params"], target["pointer"])
    question = "\nDoes the candidate need the same change as the target? Reply SAME_CHANGE: YES or NO."
    if classify:
        question += "\nAlso reply RELATION: OVERLOAD, DELEGATE, SIBLING or UNRELATED."
    pending = candidates[:budget]
    calls = 0
    for start in range(0, len(pending), fan_out):
        batch = pending[start:start + fan_out]
        prompts = []
        for e in batch:
            head = head_t + "Candidate: {}({}) declared in {}\n".format(e["method"], e["_params"], e["pointer"])
            body = "Target:\n{}\n\nCandidate:\n{}".format(target["_source"][:BODY_CHARS], e["_source"][:BODY_CHARS])
            if unbounded:
                # Unbounded: the two declarations, then the whole relevant file(s); the question is the same.
                rest = "\n\nSource file {} (whole file):\n{}".format(e["file"], files.get(e["file"], ""))
                if target["file"] != e["file"]:
                    rest += "\n\nSource file {} (whole file):\n{}".format(target["file"], files.get(target["file"], ""))
                body += rest[:max(0, bound - len(head) - len(question) - 1 - len(body))]
            prompts.append(head + "\n" + body + "\n" + question)
        replies = _ask(prompts, llm_query)
        for e, reply in zip(batch, replies):
            reply = str(reply)
            e["lm_same_change"] = _same_change_answer(reply)
            if classify:
                word = re.search(r"\b(OVERLOAD|DELEGATE|SIBLING|UNRELATED)\b", reply.upper())
                e["lm_relation"] = "error" if reply.startswith("Error:") else word.group(1).lower() if word else "unparsed"
            e["lm_call"] = calls
            calls += 1
    return calls, notes


def run(args, context, llm_query):
    class_name, method, params = _target_args(args)
    classify = bool(args.get("classify_with_lm", False))
    # Same change: default on when the method is known; a relation-only request (`classify_with_lm` without
    # `same_change`) keeps the relation question alone.
    same_change = bool(method) and (args.get("same_change") is True or (args.get("same_change") is None and not classify))
    files = context.get("files") or {}
    limits = context.get("limits") or {}

    if not class_name:
        return {"abstained": True, "reason": "class_name is required (method_name is optional)",
                "fallback": "grep -rn '<method>(' over src/main", "entry_points": [], "pointers": []}
    if not any(str(rel).endswith(".java") for rel in files):
        return {"abstained": True, "reason": "no Java main sources are indexed: this program applies to Java/Maven only",
                "fallback": "search the sources directly", "entry_points": [], "pointers": []}
    targets = _class_files(files, class_name)
    if not targets:
        return {"abstained": True, "reason": f"no main source file declares {class_name} in the indexed sources",
                "fallback": "grep -rnE '(class|interface|enum|record) {}\\b' over src/main".format(
                    re.split(r"[.$]", class_name)[-1]), "entry_points": [], "pointers": []}

    entries = []
    type_name = class_name.split(".")[-1].split("$")[-1]  # `Outer$Inner` names the nested type Inner in Outer.java
    for rel in targets:
        decls, kind = _direct_members(files[rel], type_name)
        same = sum(1 for d in decls if d["name"] == method) if method else 0
        for d in decls:
            relation = _relation(d, method, same)
            if relation == "unrelated":
                continue
            visible = re.search(r"\b(public|protected)\b", d["modifiers"]) or (
                kind == "interface" and not re.search(r"\bprivate\b", d["modifiers"]))
            if relation == "public_entry" and not visible:
                continue
            entries.append({
                "file": rel, "line": d["line"], "class_name": class_name.split(".")[-1], "method": d["name"],
                "modifiers": d["modifiers"], "params": d["params"][:80], "relation": relation,
                "pointer": f"{rel}:{d['line']}", "_body": d["body"], "_depth": d["depth"], "_source": d["source"],
                "_types": d["types"], "_params": d["params"],
            })

    if method and not any(e["method"] == method for e in entries):
        return {"abstained": True, "reason": f"{class_name}.{method} is not declared in {', '.join(targets)}",
                "fallback": f"grep -rn '{method}(' over src/main", "entry_points": [], "pointers": []}
    if not entries:
        return {"abstained": True, "reason": f"no public or protected methods in {', '.join(targets)}",
                "fallback": "read the class directly", "entry_points": [], "pointers": []}

    # Only direct members of the named type are listed (nested types are named on their own: `Outer$Inner`).
    order = {"target": 0, "overload": 0, "delegate": 1, "sibling": 2, "public_entry": 3}
    entries.sort(key=lambda e: (order.get(e["relation"], 9), e["_depth"] > 1, e["file"], e["line"]))
    total = len(entries)  # every related entry point, before the cut to MAX_ENTRIES and the output bound
    entries = entries[:MAX_ENTRIES]

    sub_calls = 0
    notes = {}
    if same_change:
        sub_calls, notes = _same_change_calls(entries, class_name, method, params, classify, files, limits, context, llm_query)
    elif classify and method:
        budget = int(limits.get("max_sub_calls", 0))
        fan_out = max(1, int(limits.get("max_fan_out", 1)))
        # Locality: "bounded" sends the candidate's body (cut to 1500 chars); "unbounded" sends that and then the
        # candidate's whole source file, within the run's declared input bound. Same question.
        unbounded = context.get("locality") == "unbounded"
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 12000)
        pending = [e for e in entries if e["relation"] != "target"][:budget]
        for start in range(0, len(pending), fan_out):
            batch = pending[start:start + fan_out]
            prompts = []
            for e in batch:
                head = "Target method: {}.{}\nCandidate: {}({}) declared in {}\n".format(
                    class_name, method, e["method"], e["params"], e["pointer"])
                tail = "\nAnswer with exactly one word: OVERLOAD, DELEGATE, SIBLING or UNRELATED."
                source = "Candidate body:\n" + e["_body"][:1500]
                if unbounded:  # the candidate's body, then its whole file
                    rest = "\n\nSource file {} (whole file):\n".format(e["file"]) + files.get(e["file"], "")
                    source += rest[:max(0, bound - len(head) - len(tail) - len(source))]
                prompts.append(head + source + tail)
            replies = llm_query_batched(prompts) if len(prompts) > 1 else [llm_query(prompts[0])]
            for e, reply in zip(batch, replies):
                word = re.search(r"\b(OVERLOAD|DELEGATE|SIBLING|UNRELATED)\b", str(reply).upper())
                # "error": the sub-call returned no answer (refused by the budget, failed); "unparsed": it
                # answered outside the contract. Only answers are checked by the kernel oracle.
                e["lm_relation"] = ("error" if str(reply).startswith("Error:")
                                    else word.group(1).lower() if word else "unparsed")
                e["lm_call"] = sub_calls  # this sub-call's index in the program's call order
                sub_calls += 1

    for e in entries:
        e.pop("_body", None)
        e.pop("_depth", None)
        for k in ("_source", "_types", "_params"):
            e.pop(k, None)
    result = {"abstained": False, "summary": "", "entry_points": entries, "pointers": [], "sub_calls": sub_calls,
              "omitted_entries": 0}
    result.update(notes)

    def count():
        # Written after every cut: the entry points shown of all related ones, and how many are not shown.
        result["pointers"] = [e["pointer"] for e in entries]
        result["omitted_entries"] = total - len(entries)
        result["summary"] = "{} of {} entry point(s) shown for {}{} in {} ({}).".format(
            len(entries), total, class_name, ("." + method) if method else "", ", ".join(targets),
            ", ".join(sorted({e["relation"] for e in entries})))

    count()
    # Stay within the declared output bound: drop the lowest-priority entries first.
    cap = int(limits.get("max_output_chars", 4000))
    while len(entries) > 1 and len(json.dumps(result)) > cap:
        entries.pop()
        count()
    return result
