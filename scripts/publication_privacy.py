"""Pure transformations for public research exports, never live provider traffic.

Original usage, timing and request-size measurements remain observations of the
private experiment. Export checksums describe the transformed bytes instead.
"""
from __future__ import annotations

from collections import Counter
import io
import hashlib
import json
import lzma
from pathlib import PurePosixPath
import re

POLICY_VERSION = "evoh.publication/v1"
MAX_BYTES = 512 * 1024 * 1024
MAX_DEPTH = 24
MAX_TOTAL_BYTES = 64 * 1024 * 1024 * 1024
MEDIA_TYPES = frozenset({"application/json", "text/event-stream", "text/plain",
                         "application/problem+json", "application/octet-stream"})
HEADER_FIELDS = frozenset({"headers", "requestheaders", "responseheaders",
                           "request_headers", "response_headers"})
# Byte-identical public Gson benchmark input from the pinned submodule. This is
# dependency data, not a capture. No suffix-based binary exemption is permitted.
PUBLIC_FIXTURES = frozenset({"850ffdfeb2bc5a6c2d99226afd3c4e25f8f5dfce723f95ae82ecbf46c73c66d7"})
TEXT_SUFFIXES = frozenset({".txt", ".log", ".out", ".md", ".java", ".py", ".patch", ".diff", ".xml", ".csv", ".sh"})
TEXT_STREAM_TYPES = frozenset({'response.output_text.delta', 'response.function_call_arguments.delta',
                               'response.reasoning_text.delta', 'response.reasoning_summary_text.delta',
                               'response.refusal.delta', 'response.custom_tool_call_input.delta'})
RUN_SUMMARY_FIELDS = frozenset({"run_id", "label", "ok", "delivered", "steps",
                                "t0_mandatory_passed", "wall_seconds", "forbidden_edit_flags"})
SENSITIVE_HEADER = re.compile(
    r"(?i)^(?:authorization|proxy-authorization|cookie|set-cookie|user-agent|host|server|"
    r"x-[\w-]+|traceparent|tracestate|baggage|forwarded|location|link|etag|api-key|apikey|access-token|private-token)$"
)
# A backtick ends a path: Markdown code spans quote paths.
_HOME = re.compile(r"/(?:home|Users)/([^/\s\"'`<>\\:;,()\[\]{}]+)")
_REPO = re.compile(r"/(?:home|Users)/[^/\s\"'`<>\\]+/(?:[^/\s\"'`<>\\]+/)*?evoh(?:-research)?(?=/|[\s\"'`<>\\:;,()\[\]{}]|$)")
_ROOT_HOME = re.compile(r"/root(?=/|[\s\"'`<>:;,()\[\]{}]|$)")
_HOST_TEMP = re.compile(r"/(?:tmp|var/tmp|run/user/\d+)/(?!maven-home(?:/|\b))[^/\s\"'`<>\\:;,()\[\]{}]+(?=/|[\s\"'`<>\\:;,()\[\]{}]|$)")
_HOST_MOUNT = re.compile(r"/(?:mnt|media|Volumes)/[^\s\"'`<>\\:;,()\[\]{}]+")
_WINDOWS = re.compile(r"(?<!\w)[A-Za-z]:[\\/][^\s\"'`<>|;,\r\n]+")
# A share path is \\server\share. Escaped source text has the same shape ("\\u123\u0664", "\\n\n" in Java and JSON
# strings), so a server that is a single character or a Unicode escape (u + hex digits) is not a share.
_UNC = re.compile(r"\\\\(?!(?:u[0-9A-Fa-f]*|[A-Za-z0-9])\\)[A-Za-z0-9][A-Za-z0-9._-]*\\(?!\\)[A-Za-z0-9$][^\s\"'`<>|;,\r\n]*")
_HEADER_OBJECT = re.compile(r'''(?i)(["'])(?:headers|request_?headers|response_?headers)\1\s*:\s*''')
PRIVATE_CAPTURE_KEY = re.compile(
    r"(?i)^(?:x-(?:quota-snapshot|copilot|github|opencode|session|interaction)[\w-]*|"
    r"authorization|proxy-authorization|cookie|set-cookie|traceparent|tracestate|baggage|api-key|apikey|access-token|private-token)$"
)
_HTTP_START = re.compile(r"^(?:[<>] )?(?:HTTP/\d(?:\.\d)?\s+\d{3}|(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\S+\s+HTTP/)")
_HEADER_LINE = re.compile(r"^[\x00-\x08\x0b\x0c\x0e-\x1f \t]*(?:[<>] )?([!#$%&'*+.^_`|~0-9A-Za-z-]+):\s*(.*)$")
_ENCODED_HOME = re.compile(r"(?i)%2f(?:home|users)%2f(?:(?!%2f)[A-Za-z0-9._~%-])+")
_JSON_FRAGMENT = re.compile(r"[\{\[]")


class PublicationError(ValueError):
    """An export cannot be inspected or transformed safely."""


def unique_json_pairs(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise PublicationError("duplicate JSON key")
        result[key] = value
    return result


def load_json(text: str) -> object:
    return json.loads(text, object_pairs_hook=unique_json_pairs)


def is_run_summaries(value: object) -> bool:
    """The B1 tool's run 'headers' are research summaries, not HTTP metadata."""
    return isinstance(value, list) and bool(value) and all(
        isinstance(row, dict) and set(row) == RUN_SUMMARY_FIELDS and
        isinstance(row["run_id"], str) and isinstance(row["label"], str) and
        isinstance(row["ok"], bool) and isinstance(row["delivered"], bool) and
        isinstance(row["steps"], int) and isinstance(row["wall_seconds"], (int, float)) and
        row["t0_mandatory_passed"] in (True, False, None) and
        isinstance(row["forbidden_edit_flags"], list) and all(isinstance(x, str) for x in row["forbidden_edit_flags"])
        for row in value
    )


def _needs_privacy_transform(text: str) -> bool:
    low = text.lower()
    return normalize_paths(text) != text or "\\u" in text or any(
        word in low for word in ("headers", "authorization", "cookie", "x-quota", "x-copilot",
                                 "x-github", "x-opencode", "x-session", "x-interaction", "traceparent", "tracestate", "baggage",
                                 "api-key", "apikey", "access-token", "private-token", "location:", "forwarded:",
                                 "user-agent:", "host:", "server:", "link:", "etag:")
    )


def canonical_content_type(value: object) -> str:
    if not isinstance(value, str) or any(c in value for c in "\r\n\x00"):
        raise PublicationError("invalid content-type")
    pieces = [p.strip().lower() for p in value.split(";")]
    if pieces[0] not in MEDIA_TYPES:
        raise PublicationError("unapproved content-type")
    charset = False
    for parameter in pieces[1:]:
        if not parameter:
            continue
        if parameter.replace('"', '').replace("'", "").replace(" ", "") in {
            "charset=utf-8", "charset=utf8", "charset=us-ascii",
        }:
            charset = True
        # Nonessential parameters can carry account/host identifiers: discard.
    return pieces[0] + ("; charset=utf-8" if charset else "")


def public_headers(value: object, counts: Counter | None = None) -> dict[str, str]:
    """Keep only validated replay-relevant content type; unknown names are private."""
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, list) and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in value):
        pairs = value
    else:
        raise PublicationError("invalid transport header container")
    result: dict[str, str] = {}
    for key, item in pairs:
        if not isinstance(key, str):
            raise PublicationError("invalid transport header name")
        name = key.strip().lower()
        if name == "content-type":
            canonical = canonical_content_type(item)
            if name in result:
                raise PublicationError("duplicate content-type")
            result[name] = canonical
        elif counts is not None:
            # Names are protocol metadata; values are never included in reports.
            counts["headers_removed"] += 1
    return result


def normalize_paths(text: str, counts: Counter | None = None) -> str:
    """Replace host roots, not OS/sandbox destinations, without filesystem lookups."""
    if '/' not in text and '\\' not in text and '%' not in text:
        return text
    original = text
    # Replace only the encoded private root. Decoding an entire document/URI
    # would corrupt escaped quotes and reserved URL characters.
    text = _ENCODED_HOME.sub("${HOME}", text)
    text = _REPO.sub("${REPO_ROOT}", text)

    def home(match: re.Match[str]) -> str:
        # Declared sandbox homes are protocol locations, not the operator's home.
        if match.group(1) in {"solver", "ci", ".m2"}:
            return match.group()
        return "${HOME}"

    text = _HOME.sub(home, text)
    text = _ROOT_HOME.sub("${HOME}", text)
    text = _HOST_TEMP.sub("${TMP_ROOT}", text)
    text = _HOST_MOUNT.sub("${HOST_PATH}", text)
    text = _WINDOWS.sub("${HOST_PATH}", text)
    text = _UNC.sub("${HOST_PATH}", text)
    if counts is not None and text != original:
        counts["path_strings_normalized"] += 1
    return text


def _http_blocks(text: str, counts: Counter) -> str:
    lines = text.splitlines(keepends=True)
    in_headers = False
    removed = False
    result = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if _HTTP_START.match(stripped):
            in_headers = True
            removed = False
            result.append(line)
            continue
        if in_headers and not stripped.strip("<> "):
            in_headers = False
            removed = False
            result.append(line)
            continue
        if stripped.startswith((" ", "\t")) and removed:
            counts["header_continuations_removed"] += 1
            continue
        match = _HEADER_LINE.match(stripped)
        if match and not in_headers and re.fullmatch(r"(?:string|number|boolean|unknown|any)[;,]?", match.group(2).strip()):
            # Public tool-signature text, e.g. '  server: string;'. Not an HTTP
            # header value. Inside an actual HTTP block the allowlist still wins.
            result.append(line)
            removed = False
            continue
        if match and not in_headers and match.group(1).lower() == 'location' and re.fullmatch(
            r'''["'](?:/|\$\{[A-Z_]+\}/)[^"'\r\n]+:\d+:\d+["'],?''', match.group(2).strip()
        ):
            # Node's test reporter prints quoted source locations. This is
            # outcome-bearing test evidence, not an HTTP redirect header.
            result.append(line)
            removed = False
            continue
        if match and not in_headers and match.group(1).lower() == 'location' and re.fullmatch(
            r'(?:class|interface|enum|record|variable|method|package)\s+[A-Za-z_$][\w.$<>\[\], ()?]*', match.group(2).strip()
        ):
            # javac's 'location: class ...' diagnostic is not an HTTP URI.
            result.append(line)
            removed = False
            continue
        if match and (in_headers or SENSITIVE_HEADER.fullmatch(match.group(1))):
            safe = public_headers({match.group(1): match.group(2)}, counts)
            removed = not safe
            if safe:
                result.append("content-type: " + safe["content-type"] + "\n")
        else:
            if in_headers:
                raise PublicationError("malformed or folded HTTP header block")
            removed = False
            result.append(line)
    return "".join(result)


def _sanitize_sse(text: str, counts: Counter, depth: int) -> str:
    """Coalesce provider delta groups before examining their logical contents.

    Keep event order and non-text fields (usage, IDs, finish reasons). Put each
    group's sanitized concatenation in its first event and clear later fragments.
    Never normalize partial strings such as '/home/ex' + 'ample/project'.
    """
    text = text.removeprefix('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    records = []
    groups = {}
    for block in re.split(r'\r?\n\r?\n', text):
        if not block:
            continue
        lines = []
        for line in block.splitlines():
            if line.startswith(':'):
                original_comment = line[1:].removeprefix(' ')
                comment = sanitize_text(original_comment, counts, depth + 1, stream=False)
                lines.append(line if comment == original_comment else ': ' + (comment or '<redacted:private_comment>'))
            elif line.startswith(('id:', 'event:')):
                if normalize_paths(line) != line:
                    raise PublicationError('private path in stream identity/control field')
                lines.append(line)
            elif line.startswith('retry:'):
                if line[6:].strip().isdigit():
                    lines.append(line)
                else:
                    counts['unknown_stream_control_lines_removed'] += 1
            elif line.startswith('data:') or not line:
                lines.append(line)
            else:
                counts['unknown_stream_control_lines_removed'] += 1
        data = [line[5:].removeprefix(' ') for line in lines if line.startswith('data:')]
        if not data:
            records.append((lines, None, False))
            continue
        payload = '\n'.join(data)
        if payload == '[DONE]':
            records.append((lines, payload, False))
            continue
        if not payload.strip():
            # An empty SSE frame contains no fragment to combine or disclose.
            # Capture previews can end immediately after the 'data:' prefix.
            records.append((lines, payload, True))
            continue
        try:
            value = load_json(payload)
        except PublicationError:
            raise
        except ValueError:
            if payload.lstrip().startswith(('{', '[')):
                payload = '<redacted:uninspectable_stream_fragment>'
                counts['uninspectable_stream_fragments_redacted'] += 1
            elif payload != '<redacted:uninspectable_stream_fragment>':
                raise PublicationError('unsupported opaque stream payload')
            records.append((lines, payload, True))
            continue
        if not isinstance(value, dict):
            raise PublicationError('unsupported scalar/array stream payload')
        records.append((lines, value, False))
        if not isinstance(value, dict):
            continue
        for i, choice in enumerate(value.get('choices') or []):
            if not isinstance(choice, dict):
                raise PublicationError('unsupported provider choice')
            if isinstance(choice.get('text'), str):
                groups.setdefault(('completion', choice.get('index', i)), []).append((choice, 'text'))
            if not isinstance(choice.get('delta'), dict):
                if choice.get('delta') is not None:
                    raise PublicationError('unsupported provider choice delta')
                continue
            delta = choice['delta'];index = choice.get('index', i)
            allowed = {'role', 'content', 'refusal', 'reasoning_content', 'reasoning', 'reasoning_text', 'function_call', 'tool_calls'}
            if any(key not in allowed and item is not None for key, item in delta.items()):
                raise PublicationError('unsupported choice-delta field/channel')
            for name in ('content', 'refusal', 'reasoning_content', 'reasoning', 'reasoning_text'):
                if isinstance(delta.get(name), str):
                    groups.setdefault(('choice', index, name), []).append((delta, name))
                elif delta.get(name) is not None:
                    raise PublicationError('unsupported structured choice text fragment')
            if isinstance(delta.get('function_call'), dict) and isinstance(delta['function_call'].get('arguments'), str):
                groups.setdefault(('choice', index, 'legacy_arguments'), []).append((delta['function_call'], 'arguments'))
            for j, tool in enumerate(delta.get('tool_calls') or []):
                if isinstance(tool, dict) and isinstance(tool.get('function'), dict):
                    function = tool['function']
                    if isinstance(function.get('arguments'), str):
                        groups.setdefault(('choice', index, 'tool', tool.get('index', j)), []).append((function, 'arguments'))
                elif isinstance(tool, dict) and isinstance(tool.get('custom'), dict) and isinstance(tool['custom'].get('input'), str):
                    groups.setdefault(('choice', index, 'custom', tool.get('index', j)), []).append((tool['custom'], 'input'))
        kind = str(value.get('type') or '')
        delta = value.get('delta')
        if kind == 'content_block_delta' and isinstance(delta, dict):
            for key in ('text', 'partial_json', 'thinking'):
                if isinstance(delta.get(key), str):
                    groups.setdefault(('anthropic', value.get('index', 0), key), []).append((delta, key))
        elif kind in TEXT_STREAM_TYPES and isinstance(delta, str):
            groups.setdefault(('responses', kind, value.get('item_id', value.get('output_index', 0)),
                               value.get('content_index', 0), value.get('summary_index', 0)), []).append((value, 'delta'))
        elif kind.endswith('.delta') and isinstance(delta, str):
            raise PublicationError('unsupported non-text provider stream delta')
        for i, candidate in enumerate(value.get('candidates') or []):
            if isinstance(candidate, dict) and isinstance(candidate.get('content'), dict):
                for j, part in enumerate(candidate['content'].get('parts') or []):
                    if isinstance(part, dict) and isinstance(part.get('text'), str):
                        groups.setdefault(('gemini', candidate.get('index', i), j, bool(part.get('thought', False))), []).append((part, 'text'))
    for references in groups.values():
        joined = ''.join(container[key] for container, key in references)
        clean = sanitize_text(joined, counts, depth + 1, stream=False)
        for i, (container, key) in enumerate(references):
            container[key] = clean if i == 0 else ''
        counts['stream_delta_groups_coalesced'] += 1
    output = []
    for lines, value, opaque in records:
        if value is None:
            output.append('\n'.join(lines))
            continue
        if value == '[DONE]':
            payload = '[DONE]'
        elif opaque:
            payload = value
        else:
            value = sanitize_object(value, counts, depth + 1, stream=False)
            payload = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        new_lines = [];written = False
        for line in lines:
            if line.startswith('data:'):
                if not written:
                    new_lines.extend('data: ' + item for item in payload.split('\n'))
                    written = True
            else:
                new_lines.append(line)
        output.append('\n'.join(new_lines))
    return '\n\n'.join(output) + '\n\n'


def sanitize_text(text: str, counts: Counter, depth: int = 0, *, stream: bool = True) -> str:
    if depth > MAX_DEPTH:
        raise PublicationError("embedded document depth limit")
    if stream and text.lstrip('\ufeff \t\r\n').startswith(('data:', 'event:', 'id:', ':')) and re.search(r'(?:^|[\r\n\ufeff])data:', text):
        return _sanitize_sse(text, counts, depth)
    stripped = text.strip()
    if stripped.startswith(("{", "[", '"')):
        try:
            nested = load_json(text)
        except PublicationError:
            raise
        except (ValueError, RecursionError):
            nested = None
        if isinstance(nested, (dict, list, str)):
            if not _needs_privacy_transform(text):
                return text
            clean = sanitize_object(nested, counts, depth + 1, stream=stream)
            return text if clean == nested else json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    # Decode embedded JSON objects as objects, including Unicode-escaped key
    # spellings. Matching only the literal spelling of 'headers' is insufficient.
    fragment_paths_normalized = False
    if _needs_privacy_transform(text):
        decoder = json.JSONDecoder(object_pairs_hook=unique_json_pairs)
        parts = []
        covered_until = 0
        for match in _JSON_FRAGMENT.finditer(text):
            if match.start() < covered_until:
                continue
            try:
                value, size = decoder.raw_decode(text[match.start():])
            except PublicationError:
                raise
            except (ValueError, RecursionError):
                continue
            parts.append(normalize_paths(text[covered_until:match.start()], counts))
            covered_until = match.start() + size
            fragment = text[match.start():covered_until]
            clean = sanitize_object(value, counts, depth + 1, stream=stream) if _needs_privacy_transform(fragment) else value
            parts.append(text[match.start():covered_until] if clean == value else json.dumps(clean, ensure_ascii=False, separators=(",", ":")))
        if covered_until:
            parts.append(normalize_paths(text[covered_until:], counts))
            text = ''.join(parts)
            fragment_paths_normalized = True
    # JSON capture objects also occur inside surrounding log/error prose.
    if "headers" in text.lower():
        decoder = json.JSONDecoder(object_pairs_hook=unique_json_pairs)
        edits = []
        covered_until = 0
        for match in _HEADER_OBJECT.finditer(text):
            if match.start() < covered_until:
                continue
            try:
                value, size = decoder.raw_decode(text[match.end():])
            except PublicationError:
                raise
            except (ValueError, RecursionError):
                # This is free text (not a parsed transport-header field), for
                # example a model's source-code suggestion using base_headers.
                # Do not retain an uninspectable private expression or guess its
                # extent. Drop this string, explicitly recording the omission.
                counts["uninspectable_header_text_fields_redacted"] += 1
                return "<redacted:uninspectable_header_fragment>"
            if isinstance(value, (dict, list)):
                if is_run_summaries(value):
                    continue
                clean = public_headers(value, counts)
                covered_until = match.end() + size
                if clean != value:
                    edits.append((match.end(), match.end() + size, json.dumps(clean, separators=(",", ":"))))
        for start, end, replacement in reversed(edits):
            text = text[:start] + replacement + text[end:]
    if "HTTP/" in text or any(word in text.lower() for word in (
        "authorization:", "cookie:", "x-", "user-agent:", "location:", "forwarded:",
        "host:", "server:", "traceparent:", "tracestate:", "baggage:", "link:", "etag:",
        "api-key:", "apikey:", "access-token:", "private-token:",
    )):
        text = _http_blocks(text, counts)
    if "data: " in text:
        lines = []
        for line in text.splitlines(keepends=True):
            if line.startswith("data: ") and line[6:].lstrip().startswith(("{", "[")):
                ending = "\n" if line.endswith("\n") else ""
                line = "data: " + sanitize_text(line[6:].rstrip("\r\n"), counts, depth + 1, stream=stream) + ending
            lines.append(line)
        text = "".join(lines)
    return text if fragment_paths_normalized else normalize_paths(text, counts)


def sanitize_object(value: object, counts: Counter, depth: int = 0, *, stream: bool = True) -> object:
    if depth > MAX_DEPTH:
        raise PublicationError("document depth limit")
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if PRIVATE_CAPTURE_KEY.fullmatch(key):
                counts["private_metadata_fields_removed"] += 1
                continue
            clean_key = normalize_paths(key, counts)
            if clean_key in result:
                raise PublicationError("normalized dictionary key collision")
            if key.lower() in HEADER_FIELDS and not (is_run_summaries(item) and value.get("kind") not in {"http.request", "http.response"}):
                if item is None or item in ("<redacted>", "<not archived>"):
                    clean = {}
                else:
                    clean = public_headers(item, counts)
                if str(value.get("kind", "")).lower() == "http.request":
                    clean = {}
            else:
                clean = sanitize_object(item, counts, depth + 1, stream=stream)
            result[clean_key] = clean
        return result
    if isinstance(value, list):
        return [sanitize_object(item, counts, depth + 1, stream=stream) for item in value]
    if isinstance(value, str):
        return sanitize_text(value, counts, depth + 1, stream=stream)
    return value


def sanitize_bytes(raw: bytes, name: str, counts: Counter, depth: int = 0) -> bytes:
    if len(raw) > MAX_BYTES or depth > MAX_DEPTH:
        raise PublicationError("artifact size/depth limit")
    counts["members_checked"] += 1
    counts["bytes_inspected"] += len(raw)
    if counts["members_checked"] > 500_000 or counts["bytes_inspected"] > MAX_TOTAL_BYTES:
        raise PublicationError("aggregate export expansion limit")
    if hashlib.sha256(raw).hexdigest() in PUBLIC_FIXTURES:
        counts["public_dependency_fixtures_verified"] += 1
        return raw
    if raw.startswith(b"\xfd7zXZ\x00"):
        try:
            with lzma.LZMAFile(io.BytesIO(raw)) as stream:
                plain = stream.read(MAX_BYTES + 1)
            if len(plain) > MAX_BYTES:
                raise PublicationError("expanded artifact size limit")
        except lzma.LZMAError as exc:
            raise PublicationError("invalid xz artifact") from exc
        clean = sanitize_bytes(plain, name.removesuffix(".xz"), counts, depth + 1)
        return raw if clean == plain else lzma.compress(clean, preset=6)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PublicationError("unsupported binary release artifact") from exc
    if "\x00" in text and PurePosixPath(name).suffix.lower() not in TEXT_SUFFIXES:
        raise PublicationError("unsupported binary release artifact")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in {".json", ".jsonl"}:
        try:
            if suffix == ".json":
                value = load_json(text)
                clean = sanitize_object(value, counts)
                if clean == value:
                    return raw
                return (json.dumps(clean, indent=1, ensure_ascii=False) + "\n").encode()
            lines = []
            changed = False
            for line in text.splitlines(keepends=True):
                if not line.strip():
                    lines.append(line)
                    continue
                value = load_json(line)
                clean = sanitize_object(value, counts)
                changed |= clean != value
                lines.append(line if clean == value else json.dumps(clean, ensure_ascii=False, separators=(",", ":")) + "\n")
            return "".join(lines).encode() if changed else raw
        except (ValueError, RecursionError) as exc:
            raise PublicationError("invalid structured artifact") from exc
    return sanitize_text(text, counts).encode()


def safe_member_name(name: str) -> str:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or "\x00" in name:
        raise PublicationError("unsafe archive member")
    return name
