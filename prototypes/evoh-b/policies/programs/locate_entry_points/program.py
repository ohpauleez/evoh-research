"""Seed C11 LM program: `locate_entry_points` (evoh-b D-6).

Deterministically enumerates the entry points related to a named Java class (and optionally a
method): the target, its overloads, methods in the same class that delegate to it, and name
siblings. Aimed at the partial-fix failure class (one overload fixed, a sibling or delegate left
broken). Optionally asks a sub-model to classify each candidate's relation; that answer is
returned as `lm_relation` (with its call index `lm_call`) and checked by the kernel oracle, never
trusted for the entry itself. With `context["locality"] == "unbounded"` (the LID-5 ablation) each
sub-call gets the candidate's whole source file instead of its body; the question is the same.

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
        if not tail:
            continue
        body = ""
        if tail.group(2) == "{":
            b_open = p_close + 1 + tail.end() - 1
            b_close = _close(code, b_open, "{", "}")
            body = code[b_open:b_close + 1] if b_close > 0 else code[b_open:]
        lead = len(code[cut + 1:m.start()]) - len(code[cut + 1:m.start()].lstrip())
        found.append({
            "name": name,
            "line": code.count("\n", 0, m.start()) + 1,
            "start_line": code.count("\n", 0, cut + 1 + lead) + 1,
            "depth": code.count("{", 0, m.start()) - code.count("}", 0, m.start()),
            "pos": m.start(),
            "modifiers": " ".join(mods),
            "params": " ".join(text[m.end():p_close].split()),
            "body": body,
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
    """Main-source files for the class: exact `<Class>.java` (or a fully qualified path suffix)."""
    q = class_name.strip()
    simple = q.split(".")[-1].split("$")[0]
    want_suffix = "/" + q.replace(".", "/") + ".java" if "." in q else None
    hits = []
    for rel in sorted(files):
        if "/src/test/" in "/" + rel or "/test/" in "/" + rel:
            continue
        base = rel.rsplit("/", 1)[-1]
        if want_suffix is not None:
            if ("/" + rel).endswith(want_suffix):
                hits.append(rel)
        elif base == simple + ".java":
            hits.append(rel)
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


def run(args, context, llm_query):
    class_name = str(args.get("class_name") or "").strip()
    method = str(args.get("method_name") or "").strip()
    classify = bool(args.get("classify_with_lm", False))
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
        return {"abstained": True, "reason": f"no main source file {class_name.split('.')[-1]}.java in the indexed sources",
                "fallback": f"find . -name '{class_name.split('.')[-1]}.java'", "entry_points": [], "pointers": []}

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
                "pointer": f"{rel}:{d['line']}", "_body": d["body"], "_depth": d["depth"],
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
    entries = entries[:MAX_ENTRIES]

    sub_calls = 0
    if classify and method:
        budget = int(limits.get("max_sub_calls", 0))
        fan_out = max(1, int(limits.get("max_fan_out", 1)))
        # Locality (LID-5): "bounded" sends the candidate's body (cut to 1500 chars); "unbounded" sends the
        # candidate's whole source file instead, within the run's declared input bound. Same question.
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
                if unbounded:
                    source = "Source file {} (whole file):\n".format(e["file"]) + files.get(e["file"], "")
                    source = source[:max(0, bound - len(head) - len(tail))]
                else:
                    source = "Candidate body:\n" + e["_body"][:1500]
                prompts.append(head + source + tail)
            replies = llm_query_batched(prompts) if len(prompts) > 1 else [llm_query(prompts[0])]
            for e, reply in zip(batch, replies):
                word = re.search(r"\b(OVERLOAD|DELEGATE|SIBLING|UNRELATED)\b", str(reply).upper())
                # "error": the sub-call returned no answer (refused by the budget, failed); "unparsed": it
                # answered outside the contract. Only answers are checked by the kernel oracle (LID b).
                e["lm_relation"] = ("error" if str(reply).startswith("Error:")
                                    else word.group(1).lower() if word else "unparsed")
                e["lm_call"] = sub_calls  # this sub-call's index in the program's call order
                sub_calls += 1

    for e in entries:
        e.pop("_body", None)
        e.pop("_depth", None)
    rels = sorted({e["relation"] for e in entries})
    result = {
        "abstained": False,
        "summary": "{} entry point(s) for {}{} in {} ({}).".format(
            len(entries), class_name, ("." + method) if method else "", ", ".join(targets), ", ".join(rels)),
        "entry_points": entries,
        "pointers": [e["pointer"] for e in entries],
        "sub_calls": sub_calls,
    }
    # Stay within the declared output bound: drop the lowest-priority entries first.
    cap = int(limits.get("max_output_chars", 4000))
    while len(entries) > 1 and len(json.dumps(result)) > cap:
        entries.pop()
        result["pointers"] = [e["pointer"] for e in entries]
        result["omitted_entries"] = result.get("omitted_entries", 0) + 1
    return result
