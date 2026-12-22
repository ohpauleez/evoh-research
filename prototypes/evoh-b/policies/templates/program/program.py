"""C11 LM program TEMPLATE (evoh-b D-6): copy this directory to `context/harness/programs/<name>/` and adapt it.

The shape every program follows:

1. Read only `args` and `context` (`context["files"]`: the declared Java sources as text; `context["index"]`: every
   Java source path with its line count; `context["artifacts"][<input>]`: each `path`-typed input the kernel loaded;
   `context["limits"]`, `context["locality"]`, `context["input_bound_chars"]`). No files, network or processes:
   the program runs in a sandbox and only allowed imports load (`re`, `json`, `collections`, ...).
2. Do the deterministic part first and point at evidence: every claim carries a `path:line` pointer the kernel
   oracle checks against the workspace.
3. Ask the sub-model only a bounded, semantic question the deterministic part cannot answer, with a slice of the
   input (at most `context["input_bound_chars"]` characters), and parse a fixed reply format. The answer is a
   suggestion, never a fact: keep it apart from the verified claims and restrict it to options the program offered.
4. Abstain (`abstained: true`, a `reason`, a `fallback`) when the input is missing or nothing verifiable was found.

This example finds the lines of one Java identifier and, with a `question`, asks the sub-model which of them answer
it. Replace the logic, the inputs and the sub-call question with your own; keep the shape.
"""
import re

MAX_MATCHES = 8  # bounded output: at most this many evidence lines
CONTEXT_LINES = 1  # source lines shown on each side of a match in the sub-call (bounded locality)
IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]{0,99}$")


def _matches(files, symbol):
    """`(path, line number, line text)` of every line naming `symbol` as a whole word, in path order."""
    word = re.compile(r"(?<![A-Za-z0-9_$])" + re.escape(symbol) + r"(?![A-Za-z0-9_$])")
    out = []
    for path in sorted(files):
        for n, line in enumerate(str(files[path]).splitlines(), start=1):
            if word.search(line):
                out.append((path, n, line.strip()[:200]))
                if len(out) >= MAX_MATCHES:
                    return out
    return out


def _snippet(text, line, radius):
    lines = str(text).splitlines()
    lo, hi = max(1, line - radius), min(len(lines), line + radius)
    return "\n".join("{}: {}".format(n, lines[n - 1]) for n in range(lo, hi + 1))


def _relevant(reply, count):
    """Candidate numbers from a `RELEVANT: 1, 3` (or `RELEVANT: NONE`) reply line; None when the reply has no such line."""
    m = re.search(r"(?im)^[\s*_`>-]*RELEVANT[\s*_`]*:\s*(.*?)\s*$", reply)
    if not m:
        return None
    if m.group(1).strip().upper() in ("NONE", "N/A", "-"):
        return []
    picked = []
    for tok in re.findall(r"\d+", m.group(1)):
        k = int(tok)
        if 1 <= k <= count and k not in picked:
            picked.append(k)
    return picked


def run(args, context, llm_query):
    files = context.get("files") or {}
    limits = context.get("limits") or {}
    fallback = "search the workspace for the identifier and read the lines it names"
    symbol = str(args.get("symbol") or "").strip()
    if not IDENT.match(symbol):
        return {"abstained": True, "reason": "symbol (one Java identifier) is required", "fallback": fallback, "pointers": []}

    found = _matches(files, symbol)
    matches = [{"pointer": "{}:{}".format(p, n), "line": text} for p, n, text in found]
    result = {"abstained": False, "symbol": symbol, "matches": matches, "pointers": [m["pointer"] for m in matches],
              "truncated": len(found) >= MAX_MATCHES, "lm_calls": [], "sub_calls": 0}
    if not found:
        result.update({"abstained": True, "reason": "no line of the workspace names {}".format(symbol), "fallback": fallback})
        return result

    question = str(args.get("question") or "").strip()
    if question and args.get("use_lm", True) is not False and int(limits.get("max_sub_calls", 0)) >= 1:
        bound = int(context.get("input_bound_chars") or limits.get("max_input_chars") or 6000)
        radius = 1000 if context.get("locality") == "unbounded" else CONTEXT_LINES
        tail = "\n\nQuestion about `{}`: {}\nWhich candidates answer it?".format(symbol, question[:500])
        parts = []
        for i, (path, n, _text) in enumerate(found, start=1):
            parts.append("Candidate {} ({}:{}):\n{}".format(i, path, n, _snippet(files[path], n, radius)))
        prompt = "\n\n".join(parts)[:max(0, bound - len(tail))] + tail
        reply = str(llm_query(prompt))
        result["lm_calls"] = [{"call": 0, "item": symbol}]
        result["sub_calls"] = 1
        picked = None if reply.startswith("Error:") else _relevant(reply, len(found))
        # The sub-model's answer is an unverified suggestion: only pointers the program itself offered.
        result["lm_relevant"] = "error" if picked is None else [matches[k - 1]["pointer"] for k in picked]

    result["summary"] = "{} line(s) name {}{}.".format(len(found), symbol, " (first {} shown)".format(MAX_MATCHES)
                                                         if result["truncated"] else "")
    return result
