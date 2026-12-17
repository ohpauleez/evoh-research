#!/usr/bin/env python3
"""Independently reopen public archives and reject private transport metadata.

This checker deliberately does not call the sanitizer or its traversal functions.
It shares only the declared policy and canonical content-type validator.
"""
from __future__ import annotations

import argparse
from collections import Counter
import io
import hashlib
import json
import lzma
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

from publication_privacy import HEADER_FIELDS, MAX_BYTES, MAX_DEPTH, MAX_TOTAL_BYTES, POLICY_VERSION, PUBLIC_FIXTURES, TEXT_SUFFIXES, canonical_content_type

HOST_PATH = re.compile(
    r"/(?:home|Users)/(?!solver(?:/|\b)|ci(?:/|\b)|\.m2(?:/|\b))[^/\s\"'<>\\:;,()\[\]{}]+"
    r"|/root(?:/|\b)|/(?:mnt|media|Volumes)/[^\s\"'<>\\]+"
    r"|/(?:tmp|var/tmp|run/user/\d+)/(?!maven-home(?:/|\b))[^/\s\"'<>\\:;,()\[\]{}]+"
    r"|%2[fF](?:home|Users|users)%2[fF]"
    r"|(?<!\w)[A-Za-z]:[\\/][^\s\"'<>]+|\\\\[A-Za-z0-9][A-Za-z0-9._-]*\\(?!\\)[A-Za-z0-9$][^\s\"'<>|;,]*"
)
PRIVATE_HTTP = re.compile(
    r"(?im)^[\x00-\x08\x0b\x0c\x0e-\x1f \t]*(?:[<>] )?(authorization|proxy-authorization|cookie|set-cookie|x-[\w-]+|"
    r"traceparent|tracestate|baggage|user-agent|host|server|location|forwarded|link|etag|api-key|apikey|access-token|private-token):\s*[^\r\n]+"
)
EMBEDDED_HEADERS = re.compile(r'''(?i)(["'])(?:headers|request_?headers|response_?headers)\1\s*:\s*''')
PRIVATE_FIELD = re.compile(r"(?i)^(?:x-(?:quota-snapshot|copilot|github|opencode|session|interaction)[\w-]*|authorization|proxy-authorization|cookie|set-cookie|traceparent|tracestate|baggage|api-key|apikey|access-token|private-token)$")


class CheckError(ValueError):
    pass


def _unique_pairs(pairs):
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise CheckError("duplicate JSON key")
    return dict(pairs)


def _json(text):
    return json.loads(text, object_pairs_hook=_unique_pairs)


def _research_run_rows(value):
    expected = {"run_id", "label", "ok", "delivered", "steps", "t0_mandatory_passed", "wall_seconds", "forbidden_edit_flags"}
    if not isinstance(value, list) or not value:
        return False
    for row in value:
        if not isinstance(row, dict) or set(row) != expected:
            return False
        if not all(isinstance(row[k], str) for k in ("run_id", "label")) or not all(isinstance(row[k], bool) for k in ("ok", "delivered")):
            return False
        if not isinstance(row['steps'], int) or not isinstance(row['wall_seconds'], (int, float)) or row['t0_mandatory_passed'] not in (True, False, None):
            return False
        if not isinstance(row['forbidden_edit_flags'], list) or not all(isinstance(x, str) for x in row['forbidden_edit_flags']):
            return False
    return True


def inspect_headers(value: object, counts: Counter) -> None:
    if not isinstance(value, dict):
        raise CheckError("noncanonical transport headers")
    for key, item in value.items():
        if key != "content-type":
            raise CheckError("disallowed transport header")
        if canonical_content_type(item) != item:
            raise CheckError("noncanonical content-type")
    counts["header_maps_checked"] += 1


def inspect_value(value: object, counts: Counter, depth: int, *, stream: bool = True) -> None:
    if depth > MAX_DEPTH:
        raise CheckError("document depth limit")
    # Container nesting (including Gson's intentionally deep numeric arrays)
    # does not consume Python recursion. The bound is on embedded encodings.
    pending = [value]
    visited = 0
    while pending:
        value = pending.pop()
        visited += 1
        if visited > 2_000_000:
            raise CheckError("structured value count limit")
        if isinstance(value, dict):
            for key, item in value.items():
                if PRIVATE_FIELD.fullmatch(key):
                    raise CheckError("flattened private capture metadata remains")
                inspect_text(key, counts, depth + 1, stream=stream)
                if key.lower() in HEADER_FIELDS and not (_research_run_rows(item) and value.get('kind') not in {'http.request', 'http.response'}):
                    inspect_headers(item, counts)
                    if value.get("kind") == "http.request" and item:
                        raise CheckError("request transport headers retained")
                else:
                    pending.append(item)
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str):
            inspect_text(value, counts, depth + 1, stream=stream)


def inspect_text(text: str, counts: Counter, depth: int, *, stream: bool = True) -> None:
    if depth > MAX_DEPTH:
        raise CheckError("embedded document depth limit")
    if not any(char in text for char in ('"', "'", '{', '[', ':', '/', '\\', '%')):
        return
    if stream and text.lstrip('\ufeff \t\r\n').startswith(('data:', 'event:', 'id:', ':')) and re.search(r'(?:^|[\r\n\ufeff])data:', text):
        _inspect_sse(text, counts, depth)
        return
    # A heartbeat/comment-only body need not contain a data event. Inspect its
    # comment payload too; unsupported private fragments must not pass as prose.
    if text.lstrip().startswith(':'):
        for line in text.splitlines():
            if line.startswith(':'):
                inspect_text(line[1:].removeprefix(' '), counts, depth + 1, stream=False)
    stripped = text.strip()
    if stripped.startswith(("{", "[", '"')):
        try:
            nested = _json(text)
        except CheckError:
            raise
        except ValueError:
            nested = None
        if isinstance(nested, (dict, list, str)):
            inspect_value(nested, counts, depth + 1, stream=stream)
            return
    private_candidates = ("headers", "authorization", "cookie", "x-quota", "x-copilot", "x-github",
                          "x-opencode", "x-session", "x-interaction", "traceparent", "tracestate", "baggage",
                          "api-key", "apikey", "access-token", "private-token")
    if any(word in text.lower() for word in private_candidates) or "\\u" in text or HOST_PATH.search(text):
        decoder = json.JSONDecoder(object_pairs_hook=_unique_pairs)
        covered_until = 0
        for match in re.finditer(r"[\{\[]", text):
            if match.start() < covered_until:
                continue
            try:
                value, size = decoder.raw_decode(text[match.start():])
            except CheckError:
                raise
            except ValueError:
                continue
            inspect_text(text[covered_until:match.start()], counts, depth + 1, stream=stream)
            covered_until = match.start() + size
            inspect_value(value, counts, depth + 1, stream=stream)
        if covered_until:
            inspect_text(text[covered_until:], counts, depth + 1, stream=stream)
            return
    if HOST_PATH.search(text):
        raise CheckError("host-specific path remains")
    decoder = json.JSONDecoder(object_pairs_hook=_unique_pairs)
    for match in EMBEDDED_HEADERS.finditer(text):
        try:
            item, _ = decoder.raw_decode(text[match.end():])
        except CheckError:
            raise
        except ValueError as exc:
            raise CheckError("uninspectable embedded header object") from exc
        if _research_run_rows(item):
            inspect_value(item, counts, depth + 1, stream=stream)
        else:
            inspect_headers(item, counts)
    in_http = False
    for line in text.splitlines():
        if re.match(r'^(?:[<>] )?(?:HTTP/\d(?:\.\d)?\s+\d{3}|(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\S+\s+HTTP/)', line):
            in_http = True
        elif not line.strip('<> '):
            in_http = False
        found = PRIVATE_HTTP.match(line)
        if found:
            value = line.split(':', 1)[1].strip()
            if not in_http and re.fullmatch(r'(?:string|number|boolean|unknown|any)[;,]?', value):
                continue
            if not in_http and found.group(1).lower() == 'location' and re.fullmatch(
                r'''["'](?:/|\$\{[A-Z_]+\}/)[^"'\r\n]+:\d+:\d+["'],?''', value
            ):
                continue
            if not in_http and found.group(1).lower() == 'location' and re.fullmatch(
                r'(?:class|interface|enum|record|variable|method|package)\s+[A-Za-z_$][\w.$<>\[\], ()?]*', value
            ):
                continue
            raise CheckError("private raw HTTP headers remain")
    if "data: " in text:
        for line in text.splitlines():
            if line.startswith("data: ") and line[6:].lstrip().startswith(("{", "[")):
                inspect_text(line[6:], counts, depth + 1, stream=stream)


def _inspect_sse(text: str, counts: Counter, depth: int) -> None:
    """Independently require canonical, coalesced streams, then inspect events."""
    text = text.removeprefix('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    nonempty = Counter()
    response_text = {}
    response_done = {}
    for block in re.split(r'\r?\n\r?\n', text):
        for line in block.splitlines():
            if line.startswith(':'):
                inspect_text(line[1:].removeprefix(' '), counts, depth + 1, stream=False)
            elif line.startswith(('id:', 'event:')):
                if HOST_PATH.search(line):
                    raise CheckError('private path in stream control field')
            elif line.startswith('retry:') and not line[6:].strip().isdigit():
                raise CheckError('invalid stream retry field')
            elif line and not line.startswith(('data:', 'retry:')):
                raise CheckError('unsupported stream control field')
        data = '\n'.join(line[5:].lstrip(' ') for line in block.splitlines() if line.startswith('data:'))
        if not data or data == '[DONE]':
            continue
        try:
            event = _json(data)
        except CheckError:
            raise
        except ValueError:
            if data != '<redacted:uninspectable_stream_fragment>':
                raise CheckError('unsupported opaque stream payload')
            continue
        if not isinstance(event, dict):
            raise CheckError('unsupported scalar/array stream payload')
        fields = []
        if isinstance(event, dict):
            for position, choice in enumerate(event.get('choices') or []):
                if not isinstance(choice, dict):
                    raise CheckError('unsupported provider choice')
                if isinstance(choice.get('text'), str):
                    fields.append((('completion', choice.get('index', position)), choice['text']))
                delta = choice.get('delta') if isinstance(choice, dict) else None
                if not isinstance(delta, dict):
                    if delta is not None:
                        raise CheckError('unsupported provider choice delta')
                    continue
                idx = choice.get('index', position)
                if any(k not in {'role', 'content', 'refusal', 'reasoning_content', 'reasoning', 'reasoning_text', 'function_call', 'tool_calls'}
                       and v is not None for k, v in delta.items()):
                    raise CheckError('unsupported choice-delta field/channel')
                for field in ('content', 'refusal', 'reasoning_content', 'reasoning', 'reasoning_text'):
                    if isinstance(delta.get(field), str):
                        fields.append((('choice', idx, field), delta[field]))
                    elif delta.get(field) is not None:
                        raise CheckError('unsupported structured choice text fragment')
                legacy = delta.get('function_call')
                if isinstance(legacy, dict) and isinstance(legacy.get('arguments'), str):
                    fields.append((('choice', idx, 'legacy_arguments'), legacy['arguments']))
                for pos, tool in enumerate(delta.get('tool_calls') or []):
                    if isinstance(tool, dict) and isinstance(tool.get('function'), dict) and isinstance(tool['function'].get('arguments'), str):
                        fields.append((('choice', idx, 'tool', tool.get('index', pos)), tool['function']['arguments']))
                    elif isinstance(tool, dict) and isinstance(tool.get('custom'), dict) and isinstance(tool['custom'].get('input'), str):
                        fields.append((('choice', idx, 'custom', tool.get('index', pos)), tool['custom']['input']))
            typ = event.get('type', '')
            if typ == 'content_block_delta' and isinstance(event.get('delta'), dict):
                for name in ('text', 'partial_json', 'thinking'):
                    if isinstance(event['delta'].get(name), str):
                        fields.append((('anthropic', event.get('index', 0), name), event['delta'][name]))
            elif typ in {'response.output_text.delta', 'response.function_call_arguments.delta', 'response.reasoning_text.delta',
                         'response.reasoning_summary_text.delta', 'response.refusal.delta', 'response.custom_tool_call_input.delta'} and isinstance(event.get('delta'), str):
                key = ('responses', typ, event.get('item_id', event.get('output_index', 0)), event.get('content_index', 0), event.get('summary_index', 0))
                fields.append((key, event['delta']))
                response_text.setdefault(key, []).append(event['delta'])
            elif isinstance(typ, str) and typ.endswith('.delta') and isinstance(event.get('delta'), str):
                raise CheckError('unsupported non-text provider stream delta')
            if isinstance(typ, str) and typ.startswith('response.') and typ.endswith('.done'):
                completed = next((event[k] for k in ('text', 'arguments', 'input', 'refusal') if isinstance(event.get(k), str)), None)
                if completed is not None:
                    key = ('responses', typ.removesuffix('.done')+'.delta', event.get('item_id', event.get('output_index', 0)), event.get('content_index', 0), event.get('summary_index', 0))
                    response_done[key] = completed
            for position, candidate in enumerate(event.get('candidates') or []):
                if isinstance(candidate, dict) and isinstance(candidate.get('content'), dict):
                    for part_index, part in enumerate(candidate['content'].get('parts') or []):
                        if isinstance(part, dict) and isinstance(part.get('text'), str):
                            fields.append((('gemini', candidate.get('index', position), part_index, bool(part.get('thought', False))), part['text']))
        for key, fragment in fields:
            nonempty[key] += bool(fragment)
        inspect_value(event, counts, depth + 1, stream=False)
        counts['stream_events_checked'] += 1
    if any(n > 1 for n in nonempty.values()):
        raise CheckError('uncoalesced stream text can hide split private data')
    for key, fragments in response_text.items():
        if key in response_done and ''.join(fragments) != response_done[key]:
            # Some providers canonicalize final tool input. Do not repair or
            # reject a recorded provider discrepancy as if it were a new run.
            counts['stream_completed_text_disagreements'] += 1


def inspect_bytes(raw: bytes, name: str, counts: Counter, depth: int = 0) -> None:
    if depth > MAX_DEPTH or len(raw) > MAX_BYTES:
        raise CheckError("artifact size/depth limit")
    counts["members_checked"] += 1
    counts["bytes_inspected"] += len(raw)
    if counts["members_checked"] > 500_000 or counts["bytes_inspected"] > MAX_TOTAL_BYTES:
        raise CheckError("aggregate export expansion limit")
    if hashlib.sha256(raw).hexdigest() in PUBLIC_FIXTURES:
        counts["public_dependency_fixtures_verified"] += 1
        return
    if raw.startswith(b"\xfd7zXZ\x00"):
        with lzma.LZMAFile(io.BytesIO(raw)) as stream:
            decoded = stream.read(MAX_BYTES + 1)
        inspect_bytes(decoded, name.removesuffix(".xz"), counts, depth + 1)
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CheckError("unsupported binary release artifact") from exc
    if "\x00" in text and PurePosixPath(name).suffix.lower() not in TEXT_SUFFIXES:
        raise CheckError("unsupported binary release artifact")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".json":
        inspect_value(_json(text), counts, 0)
    elif suffix == ".jsonl":
        for line in text.splitlines():
            if line.strip():
                inspect_value(_json(line), counts, 0)
    else:
        inspect_text(text, counts, 0)


def check_archive(path: Path) -> dict:
    counts = Counter()
    names = set()
    with path.open("rb") as source:
        decoder = subprocess.Popen(["zstd", "-dc"], stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with tarfile.open(fileobj=decoder.stdout, mode="r|") as archive:
                for member in archive:
                    p = PurePosixPath(member.name)
                    if p.is_absolute() or ".." in p.parts or "\\" in member.name or member.name in names:
                        raise CheckError("unsafe/duplicate archive member")
                    names.add(member.name)
                    if HOST_PATH.search("/" + member.name):
                        raise CheckError("host path in archive member name")
                    # tarfile emits a PAX path for long names even when input
                    # metadata was cleared. It must name this same safe member.
                    pax = member.pax_headers
                    safe_pax = set(pax) <= {"path"} and (
                        "path" not in pax or pax["path"].rstrip("/") == member.name.rstrip("/")
                    )
                    if member.uid or member.gid or member.uname or member.gname or not safe_pax or member.mode & ~0o777:
                        raise CheckError("noncanonical archive owner/extended metadata")
                    if member.isfile():
                        if member.size > MAX_BYTES:
                            raise CheckError("archive member size limit")
                        try:
                            inspect_bytes(archive.extractfile(member).read(), member.name, counts)
                        except (ValueError, lzma.LZMAError) as exc:
                            # Do not echo possibly private member names or exception values.
                            raise CheckError(f"{path.name}: member {len(names)}: {type(exc).__name__}: {exc}" if isinstance(exc, CheckError)
                                             else f"{path.name}: member {len(names)}: invalid structured/compressed data") from exc
                    elif not member.isdir():
                        raise CheckError("links/special archive members")
            decoder.stdout.read()
            if decoder.wait():
                raise CheckError("archive decompression failed")
        finally:
            if decoder.poll() is None:
                decoder.terminate()
            decoder.wait()
            decoder.stdout.close()
            decoder.stderr.close()
    return {"name": path.name, "policy": POLICY_VERSION, "complete": True, "counts": dict(counts)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.archives:
        print(json.dumps(check_archive(path)), flush=True)


if __name__ == "__main__":
    main()
