"""Secret redaction for daily-session captures (full-p-plan §7.2). Fails closed.

Capture runs redaction *before* anything is written. The only entry point the capture code needs
is `redact_capture(obj) -> RedactionOutcome`: when `ok` is False the caller stores nothing (§3.3,
"fail closed for privacy"). Failure means a detector raised, the input held something other than
JSON-shaped data (dict with str keys, list, str, int, float, bool, None), the structure was cyclic
or too deep, or a second detector pass still found secrets.

Three layers:

1. **Path denylist.** A record that reads, writes, edits or greps a sensitive path (`.env*`, key
   stores, `id_rsa*`, `.npmrc`, `.aws/credentials`, service-account JSON, ...) is filtered field by
   field: its ids and EvoH structural fields (`event_id`, `kind`, `scope`, `status`, counts,
   timestamps), path keys and one-line verification summaries stay; shell commands keep the runner
   and flags with each denylisted path replaced by `<sensitive-path>` (a command that can carry the
   file's content, such as a redirect into it or a heredoc, is dropped); every other string becomes
   `<dropped:sensitive_path>`. Patches/diffs that touch such a path lose those sections' bodies.
2. **Sensitive keys.** In structured records, string values under keys such as `Authorization`,
   `Cookie`, `password`, `client_secret` or `x-api-key` are replaced whole.
3. **Text detectors.** Named regular-expression detectors (vendor token formats, PEM blocks, JWTs,
   connection strings, headers, CLI flags, assignments in code/config, high-entropy values in
   secret contexts) replace only the secret part with `<redacted:NAME>`, so surrounding structure
   stays readable. Dict keys are scanned too, since a key can itself carry a value.

The report counts redactions per detector and per JSON path. It never holds secret values, their
hashes, or the denylisted file names (only the denylist rule that fired).

High-entropy threshold (detector `high_entropy_secret_context`): a value of >= 16 characters from
the base64/base62/URL-safe alphabet, assigned to a key in a secret-ish context (key, secret, token,
auth, cred, sig, salt, hmac, cookie, session, pass, private, nonce, seed, ...), with at least one
digit and one letter, and Shannon entropy >= 3.5 bits/char (>= 3.0 for pure hex values of >= 32
characters; random hex tops out at 4.0). Dotted identifiers, paths and URLs are never counted.
"""
from __future__ import annotations

import base64
import binascii
from collections import Counter
from dataclasses import dataclass, field
import fnmatch
import json
import math
import re
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

REDACTOR_VERSION = "evoh.redaction.v1"
MAX_DEPTH = 256
_MAX_PASSES = 3


class RedactionError(Exception):
    """Redaction could not be completed; the caller must store nothing."""


def placeholder(name: str) -> str:
    return f"<redacted:{name}>"


DROPPED = "<dropped:sensitive_path>"


def _has_marker(s: str) -> bool:
    return "<redacted:" in s or "<dropped:" in s


# --------------------------------------------------------------------------------------------------
# Value heuristics
# --------------------------------------------------------------------------------------------------


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in Counter(s).values())


_PLACEHOLDER_RE = re.compile(
    r"""(?ix)^(?:
        \$\{[^}]*\}? | \$\([^)]*\)? | \$[A-Za-z_][A-Za-z0-9_]* | %\(?[\w.]*\)?s? | %[A-Za-z_]+% |
        \{\{.*\}\}? | \{[A-Za-z_][\w.]*\} | <[^<>]*> | \[[A-Za-z_ -]+\] | \#\{[^}]*\}? |
        \*{3,} | x{3,} | \.{3,} | _{3,} | -{3,} |
        (?:your|my|the|insert|enter|replace)[-_ ]?.*(?:here|key|token|secret|password)s? |
        (?:redacted|masked|hidden|placeholder|example|sample|dummy|todo|tbd|none|null|nil|
           undefined|true|false|yes|no|on|off|empty|string|str|bytes|optional|
           change[-_]?me|password|passwd|secret|token|api[-_]?key)
    )$"""
)


def is_placeholder_value(v: str) -> bool:
    """Template variables, masks and keywords that never carry a secret themselves."""
    s = v.strip().strip("\"'`")
    return not s or _has_marker(s) or bool(_PLACEHOLDER_RE.match(s))


def _has_digit(s: str) -> bool:
    return any(c.isdigit() for c in s)


def _has_alpha(s: str) -> bool:
    return any(c.isalpha() for c in s)


def is_tokenish(v: str, *, min_len: int = 8) -> bool:
    """Random-looking credential material: no spaces, letters and digits, not a dotted identifier."""
    if len(v) < min_len or any(c.isspace() for c in v) or is_placeholder_value(v):
        return False
    if _DOTTED_IDENT_RE.match(v) or _PATHLIKE_RE.match(v) or "://" in v:
        return False
    if _has_digit(v) and _has_alpha(v):
        return True
    return len(v) >= 16 and shannon_entropy(v) >= 3.5 and any(c.isupper() for c in v) and any(c.islower() for c in v)


_DOTTED_IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+(?:\(\))?$")
_PATHLIKE_RE = re.compile(r"^(?:~?/|\.{1,2}/|[A-Za-z]:\\)[\w.\-/\\]*$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def is_high_entropy(v: str) -> bool:
    if len(v) < 16 or not (_has_digit(v) and _has_alpha(v)):
        return False
    if _DOTTED_IDENT_RE.match(v) or _PATHLIKE_RE.match(v):
        return False
    if _HEX_RE.match(v):
        return len(v) >= 32 and shannon_entropy(v) >= 3.0
    return shannon_entropy(v) >= 3.5


def _b64_userpass(v: str) -> bool:
    """`v` is base64 of printable `user:password` (Basic auth, Docker `auth`)."""
    try:
        raw = base64.b64decode(v + "=" * (-len(v) % 4), validate=True)
        text = raw.decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False
    return ":" in text and text.isprintable() and len(text) >= 3


# --------------------------------------------------------------------------------------------------
# Key names
# --------------------------------------------------------------------------------------------------

_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_STRONG_WORDS = frozenset({"password", "passwd", "pwd", "passphrase", "passcode", "secret", "secrets", "credential", "credentials"})
_WEAK_WORDS = frozenset({"token", "apikey", "authtoken", "accesstoken", "dsn"})
_STRONG_PAIRS = frozenset(
    {
        ("private", "key"), ("secret", "key"), ("client", "secret"), ("signing", "key"),
        ("encryption", "key"), ("master", "key"), ("consumer", "secret"), ("app", "secret"),
        ("webhook", "secret"), ("shared", "secret"), ("access", "key"), ("api", "key"),
        ("api", "secret"), ("auth", "key"), ("session", "key"), ("license", "key"),
    }
)
# Keys whose last word marks metadata about a secret, not the secret itself.
_EXCLUDED_LAST = frozenset(
    {
        "id", "ids", "name", "names", "type", "types", "kind", "path", "paths", "file", "files",
        "dir", "url", "uri", "endpoint", "header", "headers", "prefix", "suffix", "field", "fields",
        "param", "params", "label", "length", "len", "size", "count", "counts", "index", "policy",
        "format", "pattern", "regex", "regexp", "mode", "enabled", "required", "expiry", "expires",
        "expiration", "expired", "ttl", "timeout", "provider", "hint", "prompt", "title", "placeholder",
        "message", "msg", "error", "errors", "location", "env", "var", "variable", "ref", "source",
        "strategy", "tokens", "manager", "service", "factory", "class", "helper", "util", "utils",
        "store", "storage", "valid", "validator", "validation", "check", "length", "min", "max",
        "rotation", "version", "algorithm", "alg", "encoding", "charset", "reset", "changed",
        "description", "desc", "doc", "docs", "text", "label", "spec", "specs", "schema", "test",
        "tests", "mock", "stub", "parser", "reader", "writer", "adapter", "builder", "set", "get",
        "is", "has", "visible", "visibility", "len", "field", "column", "col", "attr", "attribute",
        "start", "end", "pos", "position", "offset", "line", "lines", "char", "chars", "stack",
        "queue", "list", "map", "cache", "buffer", "kinds", "used", "usage", "limit", "limits",
    }
)
_EXCLUDED_FIRST = frozenset(
    {"cache", "sort", "primary", "foreign", "partition", "lookup", "map", "row", "object", "group",
     "public", "publishable", "i18n", "translation", "message", "routing", "idempotency", "dedup",
     "dedupe", "json", "next", "peek", "peeked", "last", "prev", "previous", "current", "expected",
     "actual", "num", "max", "min", "total", "input", "output", "reasoning", "cached", "prompt",
     "completion", "is", "has", "get", "on", "handle", "parse", "read",
     "write", "skip", "begin", "end", "close", "open"}
)
_SHELL_VARS = frozenset({"pwd", "oldpwd"})


def key_words(key: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(key)]


def key_class(key: str) -> str | None:
    """`strong` (password-like: any value is secret), `weak` (token-like: random values only),
    `header` (Authorization/Cookie/API-key headers: whole value), or None."""
    norm = re.sub(r"[^a-z0-9]", "", key.lower())
    if norm in _HEADER_KEYS:
        return "header"
    if norm in _SHELL_VARS:
        return None
    words = key_words(key)
    while words and (words[-1].isdigit() or len(words[-1]) == 1):
        words.pop()
    if not words:
        return None
    if words[-1] in _EXCLUDED_LAST or (len(words) > 1 and words[0] in _EXCLUDED_FIRST and words[-1] not in _STRONG_WORDS):
        return None
    # The secret word must be among the last two words (`dbPassword`, `password_hash`), not a
    # qualifier deep in a dotted chain (`TypeTokenTest.class.getDeclaredMethod`).
    tail, tail3 = words[-2:], words[-3:]
    strong = (
        any(w in _STRONG_WORDS for w in tail)
        or words[-1] == "pass"
        or any(p in _STRONG_PAIRS for p in zip(tail3, tail3[1:]))
    )
    if strong:
        return "strong"
    if any(w in _WEAK_WORDS for w in tail) or norm in {"apikey", "authtoken", "accesstoken", "refreshtoken", "idtoken"}:
        return "weak"
    if words[-1] == "auth" and len(words) <= 2:
        return "weak"
    return None


_HEADER_KEYS = frozenset(
    {
        "authorization", "proxyauthorization", "cookie", "setcookie", "xapikey", "apikey", "xauthtoken",
        "xaccesstoken", "privatetoken", "xgoogapikey", "ocpapimsubscriptionkey", "xfunctionskey",
        "xamzsecuritytoken", "xvaulttoken", "xgitlabtoken", "xgithubtoken", "xshopifyaccesstoken",
        "xapitoken", "xauthkey", "ddapikey", "ddapplicationkey",
    }
)


# --------------------------------------------------------------------------------------------------
# Detectors
# --------------------------------------------------------------------------------------------------


Validator = Callable[["re.Match[str]", str], bool]


@dataclass(frozen=True)
class Detector:
    """A named pattern; `groups` lists the candidate secret groups (the first that matched is
    replaced, the rest of the match is kept). `hints` are lowercase literals of which at least one
    must occur in the lowercased text for the pattern to run (a necessary condition, for speed).

    With an `anchor` (the key keyword), the pattern is only tried at the start of the token that
    holds each anchor occurrence (or at a quote just before it). The key patterns forbid starting
    inside a token, so this finds the same matches as a full scan, without trying every word.
    """

    name: str
    pattern: re.Pattern[str]
    groups: tuple[str | int, ...] = (0,)
    hints: tuple[str, ...] = ()
    validate: Validator | None = None
    description: str = ""
    anchor: re.Pattern[str] | None = None

    def secret_span(self, m: re.Match[str]) -> tuple[int, int] | None:
        for g in self.groups:
            if m.group(g) is not None:
                return m.span(g)
        return None

    def matches(self, text: str) -> Iterator[re.Match[str]]:
        if self.anchor is None:
            yield from self.pattern.finditer(text)
            return
        done = 0
        tried: set[int] = set()
        low = text.lower()
        # Anchors are lowercase patterns: scanning the lowercased text is several times faster
        # than an IGNORECASE scan; offsets only line up when lowercasing kept the length.
        anchors = self.anchor.finditer(low) if len(low) == len(text) else re.finditer(self.anchor.pattern, text, re.IGNORECASE)
        for a in anchors:
            if a.start() < done:
                continue
            start = a.start()
            while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "_$@.-"):
                start -= 1
            starts = [start]
            if start > 0 and text[start - 1] in "\"'`":
                q = start - 1
                starts.insert(0, q - 1 if q > 0 and text[q - 1] == "\\" else q)
            for s in starts:
                if s < done or s in tried:
                    continue
                tried.add(s)
                m = self.pattern.match(text, s)
                if m is not None and m.end() > a.start():
                    yield m
                    done = m.end()
                    break

    def apply(self, text: str, counts: Counter[str]) -> str:
        out: list[str] = []
        last = 0
        for m in self.matches(text):
            span = self.secret_span(m)
            if span is None or span[0] == span[1]:
                continue
            secret = text[span[0] : span[1]]
            if _has_marker(secret) or (self.validate is not None and not self.validate(m, secret)):
                continue
            counts[self.name] += 1
            out.append(text[last : span[0]])
            out.append(placeholder(self.name))
            last = span[1]
        if not out:
            return text
        out.append(text[last:])
        return "".join(out)


def _v_not_placeholder(m: re.Match[str], s: str) -> bool:
    return not is_placeholder_value(s)


def _v_tokenish(m: re.Match[str], s: str) -> bool:
    return is_tokenish(s)


def _v_digit(m: re.Match[str], s: str) -> bool:
    return _has_digit(s)


def _v_mixed(m: re.Match[str], s: str) -> bool:
    return _has_digit(s) and _has_alpha(s)


def _v_sk(m: re.Match[str], s: str) -> bool:
    body = s.split("-", 1)[-1]
    return sum(c.isdigit() for c in body) >= 2 and sum(c.isalpha() for c in body) >= 4


def _v_url_password(m: re.Match[str], s: str) -> bool:
    if is_placeholder_value(s):
        return False
    user = m.group("u") or ""
    # `host:8080@...` is not a credential
    return not (s.isdigit() and "." in user)


def _v_auth_header(m: re.Match[str], s: str) -> bool:
    if is_placeholder_value(s) or "(" in s:
        return False
    return bool(m.group("scheme")) or is_tokenish(s, min_len=6)


def _v_cookie(m: re.Match[str], s: str) -> bool:
    return "=" in s and not is_placeholder_value(s)


def _v_basic(m: re.Match[str], s: str) -> bool:
    return _b64_userpass(s)


def _v_docker_auth(m: re.Match[str], s: str) -> bool:
    return _b64_userpass(s) or is_tokenish(s)


_SETTER_RE = re.compile(r"(?i)^(?:set|with|put|use|add|init|login|auth\w*|password|passwd|secret|token|api_?key|credentials?)")


def _v_key_value(strong_any: bool) -> Validator:
    def _v(m: re.Match[str], s: str) -> bool:
        cls = key_class(m.group("key"))
        if cls is None or is_placeholder_value(s):
            return False
        # `x.setPassword("...")` and `.password("...")` carry a value; `readPassword("Prompt: ")` does not.
        if m.groupdict().get("sep") == "(" and not _SETTER_RE.match(m.group("key").rsplit(".", 1)[-1]):
            return False
        if cls in ("strong", "header") and strong_any:
            if any(c.isspace() for c in s.strip()):
                return "phrase" in m.group("key").lower()
            return len(s) >= 3
        return is_tokenish(s)

    return _v


_CONFIG_REJECT_END = (";", ",", "{", "(", "[", "\\")
_TYPE_NAMES = frozenset({"string", "str", "int", "integer", "chararray", "char[]", "bytearray", "bytes", "secretkey", "any", "object"})


def _v_config_line(m: re.Match[str], s: str) -> bool:
    key = m.group("key")
    cls = key_class(key)
    if cls is None or is_placeholder_value(s):
        return False
    if "(" in s or ")" in s or s.endswith(_CONFIG_REJECT_END) or s[:1] in "|>&*!" or s.lower() in _TYPE_NAMES:
        return False
    env_style = key.isupper() or "." in key or "-" in key or m.group("kq") or m.group("sep") == ":"
    ident = re.fullmatch(r"[A-Za-z_][A-Za-z_]*", s) is not None
    if cls in ("strong", "header"):
        if ident and not env_style:
            return False
        return len(s) >= 3
    return is_tokenish(s) or (env_style and len(s) >= 8 and not ident)


def _v_inline(m: re.Match[str], s: str) -> bool:
    key = m.group("key")
    cls = key_class(key)
    if cls is None or is_placeholder_value(s) or s.lower() in _TYPE_NAMES or s.startswith(("//", "http")):
        return False
    if _DOTTED_IDENT_RE.match(s) or _PATHLIKE_RE.match(s) or s.isdigit() and len(s) < 4:
        return False
    if cls in ("strong", "header"):
        return bool(re.search(r"[\d!*+^~%@#$]", s)) or (key.isupper() and len(s) >= 6)
    return is_tokenish(s)


_CTX_WORDS = frozenset(
    {"key", "keys", "secret", "secrets", "token", "auth", "cred", "creds", "credential", "credentials", "sig", "signature",
     "salt", "hmac", "cookie", "session", "pass", "passwd", "password", "private", "bearer", "access", "nonce", "otp",
     "seed", "apikey", "passphrase"}
)


def _v_entropy_context(m: re.Match[str], s: str) -> bool:
    key = m.group("key")
    words = key_words(key)
    if not words or words[-1] in _EXCLUDED_LAST or words[0] in _EXCLUDED_FIRST:
        return False
    if not any(w in _CTX_WORDS or w.endswith(("auth", "key", "token", "secret", "seed", "salt")) for w in words):
        return False  # the context word must be a word of the key (`author` is not `auth`)
    if "://" in s or "@" in s:
        return False
    return is_high_entropy(s)


def _v_xml(m: re.Match[str], s: str) -> bool:
    return key_class(m.group("key")) is not None and not is_placeholder_value(s.strip()) and len(s.strip()) >= 3


def _v_flag(m: re.Match[str], s: str) -> bool:
    return not is_placeholder_value(s) and s[:1] not in "-<>|$" and s.lower() != "stdin"


def _v_param(m: re.Match[str], s: str) -> bool:
    return not is_placeholder_value(s) and "(" not in s and ")" not in s


_PEM_BODY = r"(?:(?!-----)[A-Za-z0-9+/=\s:,.()@#_\-]|\\+[nrt])*"
_SEP = r"(?:=>|:=|===?|!==?|\?\?=|\|\|=|[:=])"
_KEYWORD = (
    r"(?:pass|pwd|secret|token|api[_.\-]?key|apikey|access[_.\-]?key|private[_.\-]?key|credential|"
    r"auth|signing[_.\-]?key|encryption[_.\-]?key|master[_.\-]?key|session[_.\-]?key|license[_.\-]?key|dsn)"
)
_CTX_WORD = r"(?:key|secret|token|auth|cred|sig|signature|salt|hmac|cookie|session|pass|private|bearer|access|nonce|otp|seed)"
_SECRET_HINTS = ("pass", "pwd", "secret", "token", "key", "credential", "auth", "dsn")


def _d(
    name: str,
    pattern: str,
    *,
    groups: Sequence[str | int] = ("s",),
    hints: Sequence[str] = (),
    validate: Validator | None = None,
    description: str = "",
    anchor: str | None = None,
) -> Detector:
    return Detector(
        name, re.compile(pattern), tuple(groups), tuple(hints), validate, description,
        re.compile(anchor) if anchor else None,
    )


DEFAULT_DETECTORS: tuple[Detector, ...] = (
    # Multi-line blocks first, so their bodies never feed later detectors.
    _d(
        "private_key",
        r"-----BEGIN (?P<kind>[A-Z0-9 ]{0,40}?)PRIVATE KEY(?: BLOCK)?-----"
        r"(?:(?P<s1>[\s\S]{1,20000}?)-----END [A-Z0-9 ]{0,40}?PRIVATE KEY(?: BLOCK)?-----|(?P<s2>" + _PEM_BODY + r"))",
        groups=("s1", "s2"), hints=("private key",), validate=lambda m, s: bool(s.strip()),
        description="PEM private key blocks (RSA/EC/DSA/OPENSSH/ENCRYPTED/PKCS8/PGP), raw or with escaped \\n",
    ),
    _d("putty_private_key", r"(?m)^Private-Lines:[ \t]*\d+[ \t]*\r?\n(?P<s>(?:[ \t]*[A-Za-z0-9+/=]+[ \t]*(?:\r?\n|$))+)", hints=("private-lines",)),
    # Vendor formats (self-identifying prefixes).
    _d("aws_secret_access_key", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b[\"']?[ \t]*[,;|:\t ][ \t]*[\"']?(?P<s>[A-Za-z0-9/+]{40})(?![A-Za-z0-9/+=])", hints=("akia", "asia"), validate=_v_mixed),
    _d(
        "aws_secret_access_key",
        r"(?i)(?:aws[_.\-]?secret[_.\-]?(?:access[_.\-]?)?key|secret[_.\-]?access[_.\-]?key|aws[_.\-]?secret)[\"'`]?\]?\s*(?:=>|:=|[:=])\s*[\"'`]?(?P<s>[A-Za-z0-9/+]{40})(?![A-Za-z0-9/+=])",
        hints=("secret",),
    ),
    _d("aws_session_token", r"(?i)(?:aws[_.\-]?session[_.\-]?token|x-amz-security-token|session[_.\-]?token)[\"'`]?\s*(?:=>|:=|[:=])\s*[\"'`]?(?P<s>[A-Za-z0-9/+=]{40,})", hints=("token",)),
    _d("aws_access_key_id", r"\b(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|AROA|APKA|ASCA)[A-Z0-9]{16}\b", groups=(0,), hints=("akia", "asia", "abia", "acca", "agpa", "aida", "aipa", "anpa", "anva", "aroa", "apka", "asca"), validate=_v_digit),
    _d("github_token", r"\bgh[pousr]_[A-Za-z0-9]{36,255}\b", groups=(0,), hints=("ghp_", "gho_", "ghu_", "ghs_", "ghr_")),
    _d("github_fine_grained_pat", r"\bgithub_pat_[A-Za-z0-9_]{22,255}", groups=(0,), hints=("github_pat_",)),
    _d("gitlab_token", r"\bgl(?:pat|dt|rt|ptt|ft|cbt|imt|oas|soat|agent|wt)-[A-Za-z0-9_\-]{20,}", groups=(0,), hints=("glpat-", "gldt-", "glrt-", "glptt-", "glft-", "glcbt-", "glimt-", "gloas-", "glsoat-", "glagent-", "glwt-")),
    _d("gitlab_runner_registration_token", r"\bGR1348941[A-Za-z0-9_\-]{20,}", groups=(0,), hints=("gr1348941",)),
    _d("slack_token", r"\bxox[abposre]-[A-Za-z0-9\-]{10,}|\bxapp-\d-[A-Za-z0-9\-]{20,}", groups=(0,), hints=("xox", "xapp-")),
    _d("slack_webhook", r"(?i)https?://hooks\.slack\.com/(?:services|workflows|triggers)/(?P<s>[A-Za-z0-9/_\-]{20,})", hints=("hooks.slack.com",)),
    _d("discord_webhook", r"(?i)https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/(?P<s>[A-Za-z0-9_\-]{30,})", hints=("discord",)),
    _d("stripe_key", r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}", groups=(0,), hints=("sk_live_", "sk_test_", "rk_live_", "rk_test_")),
    _d("stripe_webhook_secret", r"\bwhsec_[A-Za-z0-9+/=]{24,}", groups=(0,), hints=("whsec_",)),
    _d("anthropic_api_key", r"\bsk-ant-[A-Za-z0-9_\-]{20,}", groups=(0,), hints=("sk-ant-",)),
    _d("openrouter_api_key", r"\bsk-or-v1-[A-Za-z0-9]{32,}", groups=(0,), hints=("sk-or-",)),
    _d("openai_api_key", r"\bsk-(?:proj-|svcacct-|admin-|None-)?[A-Za-z0-9_\-]{20,}", groups=(0,), hints=("sk-",), validate=_v_sk),
    _d("sendgrid_api_key", r"\bSG\.[A-Za-z0-9_\-]{16,32}\.[A-Za-z0-9_\-]{16,64}", groups=(0,), hints=("sg.",)),
    _d("twilio_api_key", r"\bSK[0-9a-fA-F]{32}\b", groups=(0,), hints=("sk",), validate=_v_mixed),
    _d("npm_token", r"\bnpm_[A-Za-z0-9]{36}\b", groups=(0,), hints=("npm_",)),
    _d("pypi_token", r"\bpypi-[A-Za-z0-9_\-]{50,}", groups=(0,), hints=("pypi-",)),
    _d("dockerhub_token", r"\bdckr_(?:pat|oat)_[A-Za-z0-9_\-]{20,}", groups=(0,), hints=("dckr_",)),
    _d("huggingface_token", r"\bhf_[A-Za-z0-9]{30,}\b", groups=(0,), hints=("hf_",), validate=_v_mixed),
    _d("gcp_api_key", r"\bAIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])", groups=(0,), hints=("aiza",)),
    _d("gcp_oauth_client_secret", r"\bGOCSPX-[A-Za-z0-9_\-]{24,}", groups=(0,), hints=("gocspx-",)),
    _d("gcp_access_token", r"\bya29\.[0-9A-Za-z_\-]{20,}", groups=(0,), hints=("ya29.",)),
    _d("gcp_service_account_key_id", r"\"private_key_id\"\s*:\s*\"(?P<s>[0-9a-f]{32,})\"", hints=("private_key_id",)),
    _d("azure_ad_client_secret", r"(?<![A-Za-z0-9_~.\-])[A-Za-z0-9_~.\-]{3}\dQ~[A-Za-z0-9_~.\-]{31,34}(?![A-Za-z0-9_~.\-])", groups=(0,), hints=("q~",)),
    _d("azure_storage_key", r"(?i)\b(?:AccountKey|SharedAccessKey|SharedSecret)\s*=\s*(?P<s>[A-Za-z0-9+/]{20,}={0,2})", hints=("accountkey", "sharedaccesskey", "sharedsecret")),
    _d("signed_url_signature", r"(?i)[?&](?:sig|signature|x-amz-signature|x-goog-signature|x-amz-security-token)=(?P<s>[A-Za-z0-9%+/=_\-.]{16,})", hints=("sig=", "signature=", "security-token=")),
    _d("shopify_token", r"\bshp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}\b", groups=(0,), hints=("shpat_", "shpca_", "shppa_", "shpss_")),
    _d("digitalocean_token", r"\bdo[por]_v1_[a-f0-9]{64}\b", groups=(0,), hints=("_v1_",)),
    _d("databricks_token", r"\bdapi[a-f0-9]{32}(?:-\d+)?\b", groups=(0,), hints=("dapi",), validate=_v_mixed),
    _d("atlassian_api_token", r"\bATATT3[A-Za-z0-9_\-=]{50,}", groups=(0,), hints=("atatt3",)),
    _d("linear_api_key", r"\blin_(?:api|oauth)_[A-Za-z0-9]{40}\b", groups=(0,), hints=("lin_api_", "lin_oauth_")),
    _d("postman_api_key", r"\bPMAK-[a-f0-9]{24}-[a-f0-9]{34}\b", groups=(0,), hints=("pmak-",)),
    _d("vault_token", r"\bhv[sbr]\.[A-Za-z0-9_\-]{24,}", groups=(0,), hints=("hvs.", "hvb.", "hvr.")),
    _d("grafana_token", r"\bgl(?:c|sa)_[A-Za-z0-9+/_\-]{32,}={0,2}", groups=(0,), hints=("glc_", "glsa_")),
    _d("mailgun_api_key", r"\bkey-[0-9a-f]{32}\b", groups=(0,), hints=("key-",), validate=_v_mixed),
    _d("telegram_bot_token", r"\b\d{8,10}:AA[A-Za-z0-9_\-]{33}\b", groups=(0,), hints=(":aa",)),
    _d("new_relic_key", r"\bNRAK-[A-Z0-9]{27}\b", groups=(0,), hints=("nrak-",)),
    _d("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*", groups=(0,), hints=("eyj",)),
    # Credentials in URLs and connection strings.
    _d("url_credentials", r"\b[A-Za-z][A-Za-z0-9+.\-]{1,30}://(?P<u>[^\s:/?#@\"'<>\[\]\\]*):(?P<s>[^\s/?#@\"'<>\\]+)@(?=[^\s/?#@\"'<>\\])", hints=("://",), validate=_v_url_password),
    _d(
        "connection_string_secret",
        r"(?i)[?&;](?:password|pwd|passwd|pass|sslpassword|truststorepassword|keystorepassword|access_token|auth_token|api_key|apikey|token|client_secret|secret)=(?P<s>[^&;\s\"'#<>\\]+)",
        hints=("pass", "pwd", "token", "key", "secret"), validate=_v_param,
    ),
    # Headers and command lines.
    _d(
        "authorization_header",
        r"(?i)\b(?:proxy-)?authorization\b[\"']?\s*[:=]\s*[\"']?(?:(?P<scheme>bearer|basic|token|digest|negotiate|ntlm|apikey|api-key|sso-key|aws4-hmac-sha256|hmac|jwt|key)\s+)?(?P<s>[^\s\"'\\]{6,}(?:[ \t]*,[ \t]*\w+=[^\s,\"'\\]+)*)",
        hints=("authorization",), validate=_v_auth_header,
    ),
    _d("bearer_token", r"(?i)\bbearer\s+(?P<s>[A-Za-z0-9\-._~+/]{16,}=*)", hints=("bearer",), validate=_v_tokenish),
    _d("basic_auth_credentials", r"(?i)\bbasic\s+(?P<s>[A-Za-z0-9+/]{8,}={0,2})(?![A-Za-z0-9+/=])", hints=("basic",), validate=_v_basic),
    _d(
        "api_key_header",
        r"(?i)\b(?:x-api-key|api-key|x-auth-token|x-access-token|private-token|x-goog-api-key|ocp-apim-subscription-key|x-functions-key|x-vault-token|x-gitlab-token|x-github-token|x-shopify-access-token|x-figma-token|x-apikey|x-api-token|x-auth-key|dd-api-key|dd-application-key)[\"']?\s*:\s*[\"']?(?P<s>[^\s\"'\\,;]{6,})",
        hints=("api-key", "-token", "apikey", "auth-key", "subscription-key", "functions-key", "api-token", "application-key"), validate=_v_not_placeholder,
    ),
    _d("cookie_header", r"(?i)(?:^|[\s\"'{,])(?:set-)?cookie[\"']?\s*:\s*[\"']?(?P<s>[^\r\n\"'\\]{4,})", hints=("cookie",), validate=_v_cookie),
    _d("cli_user_credentials", r"(?:^|\s)(?:-u|--user|--proxy-user)\s*[\"']?[^\s:\"'-][^\s:\"']*:(?P<s>[^\s\"']+)", hints=("-u", "--user", "--proxy-user"), validate=_v_flag),
    _d(
        "cli_secret_flag",
        r"(?i)(?:^|\s)--?(?:password|passwd|pass|token|api-key|apikey|api_key|access-token|auth-token|secret|client-secret|secret-key|storepass|keypass|srcstorepass|deststorepass|passin|passout|with-token|oauth2-bearer|registry-password|docker-password|db-password)(?:=|\s+)(?:pass:)?[\"']?(?P<s>[^\s\"']+)",
        hints=("pass", "token", "key", "secret", "bearer"), validate=_v_flag,
    ),
    _d("mysql_password_flag", r"(?i)\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n]*?\s-p(?P<s>[^\s\"']{3,})", hints=("mysql", "mariadb"), validate=_v_flag),
    _d("sshpass_password", r"\bsshpass\s+-p\s*[\"']?(?P<s>[^\s\"']+)", hints=("sshpass",), validate=_v_flag),
    _d("jvm_property_secret", r"(?i)(?:^|\s)-D[\w.\-]*(?:password|passphrase|secret|token|apikey|api\.key|credentials?)[\w.\-]*=[\"']?(?P<s>[^\s\"']+)", hints=("-d",), validate=_v_flag),
    _d("npmrc_auth", r"(?i)(?:^|[\s:])(?:_authToken|_auth|_password)\s*=\s*[\"']?(?P<s>[^\s\"']+)", hints=("_auth", "_password"), validate=_v_not_placeholder),
    _d("docker_config_auth", r"\"(?:auth|identitytoken|registrytoken)\"\s*:\s*\"(?P<s>[A-Za-z0-9+/=_\-.]{8,})\"", hints=('"auth"', '"identitytoken"', '"registrytoken"'), validate=_v_docker_auth),
    # Assignments in code, config and markup.
    _d(
        "xml_secret_element",
        r"(?i)<(?P<key>[\w:.\-]*?(?:pass|secret|token|apikey|api-key|api_key|privatekey|private-key|credential)[\w.\-]*)(?:\s[^<>]*)?>(?P<s>[^<]{1,1024})</(?P=key)\s*>",
        hints=("pass", "secret", "token", "key", "credential"), validate=_v_xml,
    ),
    _d(
        "secret_assignment",
        r"(?i)(?<![\w$@.\-])(?P<oq>\\?[\"'`])?(?P<key>(?:[A-Za-z_$@][\w.\-$]*?)?" + _KEYWORD + r"[\w.\-]*)\\?[\"'`]?\]?[ \t]*(?P<sep>" + _SEP + r"|\(|(?(oq),|(?!)))[ \t]*\\?(?P<q>[\"'`])(?P<s>[^\"'`\\\r\n]{1,512})\\?(?P=q)",
        hints=_SECRET_HINTS, validate=_v_key_value(True),
        description="quoted values assigned to secret-named keys (Java/Kotlin/Python/JS/Go/JSON/YAML/TOML, setters, put/setProperty)",
        anchor=_KEYWORD,
    ),
    _d(
        "secret_config_value",
        r"(?im)^[ \t]*(?:-[ \t]+)?(?:export[ \t]+|set[ \t]+|setx[ \t]+|\$env:)?(?P<kq>[\"']?)(?P<key>(?:[A-Za-z_][\w.\-]*?)?" + _KEYWORD + r"[\w.\-]*)(?P=kq)[ \t]*(?P<sep>[=:])[ \t]*(?P<s>[^\s\"'`]+?),?[ \t]*(?:[ \t]#.*|[ \t];.*)?$",
        hints=_SECRET_HINTS, validate=_v_config_line,
        description="unquoted KEY=VALUE / key: value lines (.env, properties, YAML, TOML, shell export)",
    ),
    _d(
        "inline_secret_assignment",
        r"(?i)(?<![\w$@.\-])(?P<key>(?:[A-Za-z_][\w.\-]*?)?" + _KEYWORD + r"[\w.\-]*)[ \t]*(?P<sep>=|:(?=[\s\"'`]))[ \t]*(?P<s>[^\s\"'`\\,;&<>(){}\[\]|]{3,})",
        hints=_SECRET_HINTS, validate=lambda m, s: _v_inline(m, s),
        description="mid-line key=value / key: value (log lines, JSON-encoded tool input)",
        anchor=_KEYWORD,
    ),
    _d(
        "high_entropy_secret_context",
        r"(?i)(?<![\w$@.\-])(?P<oq>[\"'`])?(?P<key>(?:[A-Za-z_][\w.\-]*?)?" + _CTX_WORD + r"[\w.\-]*)[\"'`]?\]?[ \t]*(?:=>|:=|=|:(?=[\s\"'`])|(?(oq),|(?!)))[ \t]*[\"'`]?(?P<s>[A-Za-z0-9+/=_\-.~]{16,})",
        hints=("key", "secret", "token", "auth", "cred", "sig", "salt", "hmac", "cookie", "session", "pass", "private", "bearer", "access", "nonce", "otp", "seed"),
        validate=_v_entropy_context,
        anchor=_CTX_WORD,
    ),
)

DETECTOR_NAMES: tuple[str, ...] = tuple(dict.fromkeys(d.name for d in DEFAULT_DETECTORS))


# --------------------------------------------------------------------------------------------------
# Path denylist
# --------------------------------------------------------------------------------------------------

_DENY_BASENAME: tuple[tuple[str, str], ...] = (
    ("env_file", ".env"), ("env_file", ".env.*"), ("env_file", "*.env"), ("env_file", ".envrc"),
    ("key_file", "*.pem"), ("key_file", "*.key"), ("key_file", "*.p8"), ("key_file", "*.ppk"),
    ("keystore", "*.p12"), ("keystore", "*.pfx"), ("keystore", "*.jks"), ("keystore", "*.keystore"),
    ("keystore", "*.bks"), ("keystore", "*.keytab"), ("keystore", "*.kdbx"), ("keystore", "keystore.properties"),
    ("ssh_key", "id_rsa*"), ("ssh_key", "id_dsa*"), ("ssh_key", "id_ecdsa*"), ("ssh_key", "id_ed25519*"),
    ("credentials_file", ".npmrc"), ("credentials_file", ".pypirc"), ("credentials_file", ".netrc"),
    ("credentials_file", "_netrc"), ("credentials_file", ".git-credentials"), ("credentials_file", ".pgpass"),
    ("credentials_file", ".my.cnf"), ("credentials_file", ".htpasswd"), ("credentials_file", ".boto"),
    ("credentials_file", ".s3cfg"), ("credentials_file", ".dockercfg"), ("credentials_file", ".vault-token"),
    ("credentials_file", "settings-security.xml"),
    ("cloud_credentials", "credentials.json"), ("cloud_credentials", "client_secret*.json"),
    ("cloud_credentials", "service-account*.json"), ("cloud_credentials", "service_account*.json"),
    ("cloud_credentials", "*serviceaccount*.json"), ("cloud_credentials", "*-sa-key*.json"),
    ("cloud_credentials", "application_default_credentials.json"),
    ("cloud_credentials", "kubeconfig"), ("cloud_credentials", "*.kubeconfig"),
    ("cloud_credentials", "kubeconfig*"), ("cloud_credentials", "*kubeconfig*.y*ml"),
    ("credentials_file", "gradle.properties"), ("credentials_file", ".dockerconfigjson"),
    ("credentials_file", "*.dockercfg"),
    ("secrets_file", "secrets.*"), ("secrets_file", "secret.*"), ("secrets_file", "*.secrets"),
    ("secrets_file", "*secrets*.y*ml"),
    ("terraform_state", "*.tfstate"), ("terraform_state", "*.tfstate.backup"), ("terraform_state", "*.tfvars"),
)
_DENY_SUFFIX: tuple[tuple[str, str], ...] = (
    ("cloud_credentials", ".aws/credentials"), ("cloud_credentials", ".aws/config"),
    ("credentials_file", ".docker/config.json"), ("cloud_credentials", ".kube/config"),
    ("credentials_file", ".m2/settings.xml"), ("credentials_file", ".gradle/gradle.properties"),
    ("credentials_file", "ci/settings.xml"), ("credentials_file", ".mvn/settings.xml"),
    ("credentials_file", ".config/gh/hosts.yml"), ("credentials_file", ".cargo/credentials"),
    ("credentials_file", ".cargo/credentials.toml"), ("credentials_file", ".gem/credentials"),
    ("credentials_file", ".composer/auth.json"), ("cloud_credentials", ".config/gcloud/credentials.db"),
)
_DENY_DIRS: tuple[tuple[str, str], ...] = (("ssh_key", ".ssh"), ("gnupg", ".gnupg"))
# Cheap pre-check: every denylist rule contains at least one of these (lowercase) literals.
_DENY_HINT_RE = re.compile(
    r"\.env|\.pem|\.key|\.p8|\.ppk|\.p12|\.pfx|\.jks|keystore|\.bks|\.keytab|\.kdbx|id_rsa|id_dsa|id_ecdsa|"
    r"id_ed25519|npmrc|pypirc|netrc|git-credentials|pgpass|my\.cnf|htpasswd|\.boto|s3cfg|dockercfg|"
    r"vault-token|settings-security|credentials|client_secret|service.?account|-sa-key|secret|tfstate|"
    r"tfvars|kubeconfig|gradle\.properties|dockerconfigjson|"
    r"ci/settings\.xml|\.mvn/|\.aws/|\.docker/|\.kube/|\.m2/|\.gradle/|gh/hosts|\.cargo/|\.gem/|\.composer/|gcloud|\.ssh|\.gnupg",
    re.IGNORECASE,
)


def sensitive_path_reason(path: str) -> str | None:
    """The denylist rule a path matches (`env_file`, `ssh_key`, ...), or None."""
    p = path.strip().strip("\"'`").replace("\\", "/")
    # Normalize lexical dot segments without consulting the filesystem (also used for
    # tool records referring to files which no longer exist).
    parts: list[str] = []
    for part in p.split("/"):
        if part in ("", "."):
            continue
        if part == ".." and parts and parts[-1] != "..":
            parts.pop()
        else:
            parts.append(part)
    p = "/".join(parts)
    if not p or not _DENY_HINT_RE.search(p):
        return None
    p = p.rstrip("/")
    low = p.lower()
    base = low.rsplit("/", 1)[-1]
    for reason, pat in _DENY_BASENAME:
        if fnmatch.fnmatchcase(base, pat):
            return reason
    for reason, suffix in _DENY_SUFFIX:
        if low == suffix or low.endswith("/" + suffix):
            return reason
    parts = low.split("/")
    for reason, d in _DENY_DIRS:
        if d in parts[:-1] or (parts and parts[-1] == d):
            return reason
    return None


_CMD_SPLIT_RE = re.compile(r"[\s'\"`;|&<>()=,]+")


def command_sensitive_reason(command: str) -> str | None:
    if not _DENY_HINT_RE.search(command.replace("\\", "/")):
        return None
    for tok in _CMD_SPLIT_RE.split(command):
        if tok and not tok.startswith("-"):
            r = sensitive_path_reason(tok)
            if r:
                return r
    return None


SENSITIVE_PATH = "<sensitive-path>"
_CMD_TOKEN_RE = re.compile(r"[^\s'\"`;|&<>()=,]+")
_REDIRECT_TARGET_RE = re.compile(r">>?\|?[ \t]*(?P<t>[^\s;&|<>()]+)")
_SEGMENT_SPLIT_RE = re.compile(r"\|\|?|&&|;")
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Programs whose own arguments can carry the content written to (or decoded from) a file.
_CONTENT_PROGRAMS = frozenset({
    "sed", "awk", "gawk", "tee", "dd", "printf", "echo", "openssl", "gpg", "ex", "vim", "vi", "ed", "jq", "yq",
    "envsubst", "install",
})
_INTERPRETERS = frozenset({"python", "node", "ruby", "perl", "bash", "sh", "zsh", "deno", "bun", "pwsh"})
_INLINE_FLAG_RE = re.compile(r"^-[A-Za-z]*[ceE][A-Za-z]*$|^--(?:eval|command|print)(?:=|$)")


def command_writes_sensitive(command: str) -> bool:
    """A command whose text may hold the content of a denylisted file: a heredoc, a multi-line script,
    a redirect into the file, or a content-carrying program (`sed -i`, `tee`, `python -c`) touching it."""
    if "\n" in command.strip() or "<<" in command:
        return True
    for m in _REDIRECT_TARGET_RE.finditer(command):
        if sensitive_path_reason(m.group("t").strip("\"'`")):
            return True
    for segment in _SEGMENT_SPLIT_RE.split(command):
        words = [w for w in segment.split() if not _ASSIGNMENT_RE.match(w)]
        while words and words[0] in ("sudo", "env", "command", "exec", "nice", "time", "xargs"):
            words.pop(0)
        if not words or not command_sensitive_reason(segment):
            continue
        program = re.sub(r"[\d.]+$", "", words[0].strip("\"'`").rsplit("/", 1)[-1])
        if program in _CONTENT_PROGRAMS or (program in _INTERPRETERS and any(_INLINE_FLAG_RE.match(w) for w in words[1:])):
            return True
    return False


def redact_command_paths(command: str) -> tuple[str, int]:
    """Replace each denylisted path token in a shell command with `<sensitive-path>`, keeping the
    runner and its flags (`mvn -s ci/settings.xml test` -> `mvn -s <sensitive-path> test`)."""
    if not _DENY_HINT_RE.search(command.replace("\\", "/")):
        return command, 0
    out: list[str] = []
    last = n = 0
    for m in _CMD_TOKEN_RE.finditer(command):
        tok = m.group(0)
        if tok.startswith("-") or not sensitive_path_reason(tok):
            continue
        out.append(command[last:m.start()])
        out.append(SENSITIVE_PATH)
        last = m.end()
        n += 1
    out.append(command[last:])
    return "".join(out), n


_DIFF_HEADER_RE = re.compile(
    r"^(?:diff --git a/(?P<g>\S+) b/(?P<g2>\S+)|\+\+\+ (?:b/)?(?P<plus>[^\t\r\n]+)|--- (?:a/)?(?P<minus>[^\t\r\n]+)|"
    r"\*\*\* (?:Update|Add|Delete) File: (?P<apply>[^\r\n]+)|\*\*\* Move to: (?P<move>[^\r\n]+)|Index: (?P<idx>[^\r\n]+))$"
)


def drop_sensitive_diff_sections(text: str) -> tuple[str, int]:
    """Replace the bodies of diff/patch sections that touch denylisted paths (headers are kept)."""
    if ("diff --git" not in text and "*** " not in text and "+++ " not in text and "Index: " not in text) or not _DENY_HINT_RE.search(text.replace("\\", "/")):
        return text, 0
    out: list[str] = []
    dropping = False
    dropped = 0
    for line in text.splitlines(keepends=True):
        m = _DIFF_HEADER_RE.match(line.rstrip("\r\n"))
        if m:
            path = next((v for v in m.groupdict().values() if v), "")
            reason = None if path == "/dev/null" else sensitive_path_reason(path)
            if reason:
                if not dropping:
                    dropped += 1
                dropping = True
                out.append(line)
                continue
            if m.group("g") or m.group("apply") or m.group("idx") or (m.group("minus") and not dropping):
                dropping = False
            out.append(line)
            continue
        if dropping:
            if not out or out[-1] != DROPPED + "\n":
                out.append(DROPPED + "\n")
            continue
        out.append(line)
    return "".join(out), dropped


_READ_HEADER_RE = re.compile(r"^(?:Read file|<path>)\s*(?P<p>[^\s,<]+)")


# --------------------------------------------------------------------------------------------------
# Report and outcome
# --------------------------------------------------------------------------------------------------


@dataclass
class RedactionReport:
    version: str = REDACTOR_VERSION
    counts: Counter[str] = field(default_factory=Counter)  # detector -> replacements
    by_path: dict[str, dict[str, int]] = field(default_factory=dict)  # JSON path -> detector -> n
    dropped: dict[str, str] = field(default_factory=dict)  # JSON path -> denylist rule
    dropped_strings: int = 0
    strings_scanned: int = 0
    chars_scanned: int = 0

    @property
    def total(self) -> int:
        return sum(self.counts.values()) + self.dropped_strings

    def add(self, path: str, counts: Mapping[str, int]) -> None:
        if not counts:
            return
        self.counts.update(counts)
        slot = self.by_path.setdefault(path, {})
        for k, v in counts.items():
            slot[k] = slot.get(k, 0) + v

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "total": self.total,
            "counts": dict(sorted(self.counts.items())),
            "by_path": {p: dict(sorted(c.items())) for p, c in sorted(self.by_path.items())},
            "dropped": dict(sorted(self.dropped.items())),
            "dropped_strings": self.dropped_strings,
            "strings_scanned": self.strings_scanned,
            "chars_scanned": self.chars_scanned,
        }


@dataclass(frozen=True)
class RedactionOutcome:
    ok: bool
    value: Any  # None when not ok: store nothing
    report: dict[str, Any] | None  # `RedactionReport.to_dict()`; stored with the capture
    error: str = ""  # exception type and a content-free reason


# --------------------------------------------------------------------------------------------------
# Text and structure
# --------------------------------------------------------------------------------------------------


class Redactor:
    def __init__(self, detectors: Sequence[Detector] = DEFAULT_DETECTORS) -> None:
        self.detectors = tuple(detectors)
        self._hints = tuple(sorted({h for d in self.detectors for h in d.hints}))

    def _pass(self, text: str, counts: Counter[str]) -> str:
        low = text.lower()
        present = {h for h in self._hints if h in low}
        for det in self.detectors:
            if det.hints and present.isdisjoint(det.hints):
                continue
            new = det.apply(text, counts)
            if new != text:
                text = new
                low = text.lower()
                present = {h for h in self._hints if h in low}
        return text

    def redact_text(self, text: str, report: RedactionReport | None = None, path: str = "$") -> str:
        report = report if report is not None else RedactionReport()
        report.strings_scanned += 1
        report.chars_scanned += len(text)
        counts: Counter[str] = Counter()
        head = text.lstrip()[:300]
        rm = _READ_HEADER_RE.match(head)
        if rm and sensitive_path_reason(rm.group("p")):
            report.dropped[path] = sensitive_path_reason(rm.group("p")) or "sensitive_path"
            report.dropped_strings += 1
            return DROPPED
        text, n = drop_sensitive_diff_sections(text)
        if n:
            report.dropped[path] = "diff_section"
            report.dropped_strings += n
        for i in range(_MAX_PASSES):
            before = sum(counts.values())
            text = self._pass(text, counts)
            if sum(counts.values()) == before:
                break
        else:
            raise RedactionError(f"detectors did not converge at {path}")
        report.add(path, counts)
        return text

    def redact_value(self, obj: Any, report: RedactionReport, path: str = "$", depth: int = 0, stack: set[int] | None = None) -> Any:
        stack = set() if stack is None else stack
        if depth > MAX_DEPTH:
            raise RedactionError(f"structure deeper than {MAX_DEPTH} at {path}")
        if isinstance(obj, str):
            return self.redact_text(obj, report, path)
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, (dict, list, tuple)):
            if id(obj) in stack:
                raise RedactionError(f"cyclic structure at {path}")
            stack.add(id(obj))
            try:
                if isinstance(obj, dict):
                    return self._redact_dict(obj, report, path, depth, stack)
                return [self.redact_value(v, report, f"{path}[{i}]", depth + 1, stack) for i, v in enumerate(obj)]
            finally:
                stack.discard(id(obj))
        raise RedactionError(f"untraversable value of type {type(obj).__name__} at {path}")

    def _redact_dict(self, obj: Mapping[Any, Any], report: RedactionReport, path: str, depth: int, stack: set[int]) -> dict[str, Any]:
        reason = record_sensitive_reason(obj)
        if reason:
            report.dropped[path] = reason
            dropped: dict[str, Any] = {}
            for k, v in obj.items():
                if not isinstance(k, str):
                    raise RedactionError(f"non-string key of type {type(k).__name__} at {path}")
                rk = self.redact_text(k, report, f"{path}.<key>") if k else k
                while rk in dropped:
                    rk += "#"
                dropped[rk] = self._drop(v, report, depth + 1, stack, k, f"{path}.{rk}")
            return dropped
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if not isinstance(k, str):
                raise RedactionError(f"non-string key of type {type(k).__name__} at {path}")
            rk = self.redact_text(k, report, f"{path}.<key>") if k else k
            while rk in out:
                rk += "#"
            child = f"{path}.{rk}"
            cls = key_class(k)
            if isinstance(v, str) and cls is not None and self._sensitive_field(cls, v):
                report.add(child, {"sensitive_field": 1})
                report.strings_scanned += 1
                report.chars_scanned += len(v)
                out[rk] = placeholder("sensitive_field")
                continue
            out[rk] = self.redact_value(v, report, child, depth + 1, stack)
        return out

    def _drop(self, obj: Any, report: RedactionReport, depth: int, stack: set[int], key: str | None = None,
              path: str = "$") -> Any:
        """Field-level filter for a record that refers to a denylisted path (fail closed per field).

        Kept: EvoH structural fields whose values have an id or vocabulary shape (`event_id`, `kind`,
        `scope`, `status`, ...), numbers and booleans, path fields, EvoH-derived one-line summaries, and
        shell commands with each denylisted path replaced by `<sensitive-path>` (a command that can hold
        the file's content, such as a redirect into it or a heredoc, is dropped). Every other string
        (tool output, file content, free text, unknown fields) becomes `<dropped:sensitive_path>`.
        """
        if depth > MAX_DEPTH:
            raise RedactionError(f"structure deeper than {MAX_DEPTH}")
        if isinstance(obj, str):
            return self._drop_string(obj, report, key, path)
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, (dict, list, tuple)):
            if id(obj) in stack:
                raise RedactionError("cyclic structure")
            stack.add(id(obj))
            try:
                if isinstance(obj, dict):
                    out: dict[str, Any] = {}
                    for k, v in obj.items():
                        if not isinstance(k, str):
                            raise RedactionError(f"non-string key of type {type(k).__name__}")
                        rk = self.redact_text(k, report, "$.<dropped-key>") if k else k
                        while rk in out:
                            rk += "#"
                        out[rk] = self._drop(v, report, depth + 1, stack, k, f"{path}.{rk}")
                    return out
                # List items inherit their key: `failing` names, `paths` lists.
                return [self._drop(v, report, depth + 1, stack, key, f"{path}[{i}]") for i, v in enumerate(obj)]
            finally:
                stack.discard(id(obj))
        raise RedactionError(f"untraversable value of type {type(obj).__name__}")

    def _drop_string(self, value: str, report: RedactionReport, key: str | None, path: str) -> str:
        if not value:
            return value
        nk = _norm_key(key) if key is not None else ""
        if nk in _COMMAND_KEYS and not _has_secretish_content(value) and not command_writes_sensitive(value):
            text, n = redact_command_paths(value)
            if n:
                report.add(path, {"sensitive_path": n})
            return self.redact_text(text, report, path)
        if nk in _PATCH_KEYS:
            return self.redact_text(value, report, path)
        if (nk in _PATH_KEYS or nk in _PATH_LIST_KEYS) and not _has_secretish_content(value):
            return self.redact_text(value, report, path)
        if nk in _STRUCTURAL_KEYS and _STRUCTURAL_VALUE_RE.match(value):
            return self.redact_text(value, report, path)
        if nk in _DERIVED_KEYS and len(value) <= 500 and "\n" not in value and "\r" not in value:
            text, n = redact_command_paths(value)
            if n:
                report.add(path, {"sensitive_path": n})
            return self.redact_text(text, report, path)
        report.dropped_strings += 1
        return DROPPED

    @staticmethod
    def _sensitive_field(cls: str, v: str) -> bool:
        if is_placeholder_value(v):
            return False
        if cls in ("strong", "header"):
            return len(v.strip()) >= 3
        return is_tokenish(v) or len(v) >= 20 and not any(c.isspace() for c in v)


_PATH_KEYS = frozenset({"path", "filepath", "filename", "file", "notebookpath", "targetfile", "sourcefile", "uri", "fspath", "absolutepath"})
_PATH_LIST_KEYS = frozenset({"paths", "files", "filepaths"})
_COMMAND_KEYS = frozenset({"command", "cmd", "script"})
_PATCH_KEYS = frozenset({"patchtext", "patch", "diff"})
# Under a denylisted record: EvoH-derived fields with id/vocabulary values (normalized key names).
_STRUCTURAL_KEYS = frozenset({
    "tool", "status", "type", "id", "callid", "partid", "messageid", "sessionid", "time", "start", "end", "timestamp",
    "exit", "truncated", "eventid", "entryid", "noteid", "subgoalid", "kind", "scope", "module", "trusted",
    "verificationstatus", "revision", "schema", "statefp", "at", "phase", "role", "split", "block", "via", "itemid",
})
_STRUCTURAL_VALUE_RE = re.compile(r"^[A-Za-z0-9_.:#@/+\-]{1,200}$")
# EvoH-derived one-line text (verification summaries, selectors): kept with path replacement and detectors.
_DERIVED_KEYS = frozenset({"summary", "verificationsummary", "untrustedreason", "testselector", "coverage", "failing"})


def _norm_key(k: str) -> str:
    return re.sub(r"[^a-z0-9]", "", k.lower())


def _own_sensitive_reason(d: Mapping[Any, Any]) -> str | None:
    for k, v in d.items():
        if not isinstance(k, str):
            continue
        nk = _norm_key(k)
        if nk in _PATH_KEYS and isinstance(v, str):
            r = sensitive_path_reason(v)
            if r:
                return r
        elif nk in _PATH_LIST_KEYS and isinstance(v, list):
            for item in v:
                if isinstance(item, str) and sensitive_path_reason(item):
                    return sensitive_path_reason(item)
        elif nk in _COMMAND_KEYS and isinstance(v, str):
            r = command_sensitive_reason(v)
            if r:
                return r
        elif nk in _PATCH_KEYS and isinstance(v, str):
            if drop_sensitive_diff_sections(v)[1]:
                return "diff_section"
    return None


def record_sensitive_reason(d: Mapping[Any, Any]) -> str | None:
    """A tool record (`{input: {path: ...}, output: ...}`, or the input itself) that refers to a
    denylisted path. Checked on the record and on its `input`/`args`/`rawInput`."""
    r = _own_sensitive_reason(d)
    if r:
        return r
    for k, v in d.items():
        if not isinstance(k, str):
            continue
        nk = _norm_key(k)
        if nk in ("input", "args", "arguments", "params", "parameters") and isinstance(v, Mapping):
            r = _own_sensitive_reason(v)
            if r:
                return r
        elif nk in ("rawinput", "arguments", "args") and isinstance(v, str) and _DENY_HINT_RE.search(v.replace("\\", "/")):
            try:
                parsed = json.loads(v)
            except ValueError:
                parsed = None
            if isinstance(parsed, Mapping):
                r = _own_sensitive_reason(parsed)
            else:
                r = command_sensitive_reason(v)
            if r:
                return r
    return None


def _has_secretish_content(s: str) -> bool:
    return len(s) > 512 or "\n" in s


_DEFAULT = Redactor()


def redact_text(text: str, *, detectors: Sequence[Detector] | None = None) -> tuple[str, RedactionReport]:
    """Redact one string. Raises `RedactionError` (or the detector's own exception) on failure."""
    r = _DEFAULT if detectors is None else Redactor(detectors)
    report = RedactionReport()
    return r.redact_text(text, report), report


def redact_capture(obj: Any, *, detectors: Sequence[Detector] | None = None, sensitive: str | None = None) -> RedactionOutcome:
    """Redact a capture record (JSON-shaped value or text). Never raises: on any failure the outcome
    has `ok=False` and `value=None`, and the caller stores nothing.

    `sensitive` (a denylist rule) filters `obj` as part of a record that refers to a denylisted path,
    for callers that redact such a record one field at a time."""
    r = _DEFAULT if detectors is None else Redactor(detectors)
    report = RedactionReport()
    try:
        if sensitive:
            report.dropped["$"] = str(sensitive)
            value = r._drop(obj, report, 0, set())
        else:
            value = r.redact_value(obj, report)
    except RedactionError as exc:
        # Internal diagnostics can contain a JSON path, whose keys are user content.
        reason = "detectors did not converge" if str(exc).startswith("detectors did not converge at ") else "invalid structure"
        return RedactionOutcome(False, None, None, f"RedactionError: {reason}")
    except Exception as exc:  # fail closed on detector bugs; the message may quote content
        return RedactionOutcome(False, None, None, f"{type(exc).__name__} during redaction")
    return RedactionOutcome(True, value, report.to_dict())


def redact_records(records: Iterable[Any], *, detectors: Sequence[Detector] | None = None) -> RedactionOutcome:
    """Redact an event stream as one unit: one failing record fails the whole capture."""
    try:
        items = list(records)
    except Exception as exc:
        return RedactionOutcome(False, None, None, f"{type(exc).__name__} while reading records")
    return redact_capture(items, detectors=detectors)
