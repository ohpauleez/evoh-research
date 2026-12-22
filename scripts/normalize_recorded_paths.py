#!/usr/bin/env python3
"""Normalize current tracked evidence paths, not Git history or active source.

Runtime path resolution is fixed in the maintained source. Recorded observations
use logical roots; they are not re-measured experiments. Originals are backed up
outside the repository before an explicit --apply operation.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import gzip
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import zipfile

from publication_privacy import MAX_BYTES, MAX_DEPTH, PublicationError, load_json, normalize_paths, safe_member_name

_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_ROOT_MARKER = re.compile(r"\$\{(HOME|REPO_ROOT|TMP_ROOT|HOST_PATH)\}")
_AUDITED_CACHES = {
    "20261201T113204Z-9095371e/inputs/__pycache__/qualify.cpython-312.pyc": "1aa7670d74abed3beee64ebaa11e249d09010cdee6eb9c23a190dba37facefd3",
    "20261201T113204Z-9095371e/inputs/__pycache__/verify.cpython-312.pyc": "172963a2da4613097107dd788ccddfcd220f0ebade3ae70bee68b94334816d20",
}


def json_paths(text: str) -> str:
    """Preserve formatting and all non-path tokens in recorded observations."""
    def replace(match):
        value = load_json(match.group())
        clean = embedded_paths(value)
        return match.group() if clean == value else json.dumps(clean, ensure_ascii=False)
    return _JSON_STRING.sub(replace, text)


def embedded_paths(text: str, depth: int = 0) -> str:
    if depth > MAX_DEPTH:
        raise PublicationError("embedded evidence depth limit")
    if normalize_paths(text) == text and "\\u" not in text:
        return text
    if text.strip().startswith(("{", "[", '"')):
        try:
            value = load_json(text)
        except PublicationError:
            raise
        except ValueError:
            value = None
        if isinstance(value, (dict, list, str)):
            clean = path_object(value, depth + 1)
            return text if value == clean else json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if normalize_paths(text) != text or "\\u" in text:
        decoder = json.JSONDecoder(object_pairs_hook=lambda pairs: _unique_pairs(pairs))
        parts = []
        cursor = 0
        for match in re.finditer(r"[\{\[]", text):
            if match.start() < cursor:
                continue
            try:
                value, size = decoder.raw_decode(text[match.start():])
            except PublicationError:
                raise
            except ValueError:
                continue
            parts.append(normalize_paths(text[cursor:match.start()]))
            fragment = text[match.start():match.start()+size]
            clean = path_object(value, depth + 1) if normalize_paths(fragment) != fragment or "\\u" in fragment else value
            parts.append(text[match.start():match.start()+size] if value == clean else json.dumps(clean, ensure_ascii=False, separators=(",", ":")))
            cursor = match.start() + size
        if cursor:
            parts.append(normalize_paths(text[cursor:]))
            return ''.join(parts)
    return normalize_paths(text)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PublicationError("duplicate evidence JSON key")
        result[key] = value
    return result


def path_object(value, depth=0):
    if depth > MAX_DEPTH:
        raise PublicationError("evidence depth limit")
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            key = normalize_paths(key)
            if key in result:
                raise PublicationError("normalized evidence key collision")
            result[key] = path_object(item, depth + 1)
        return result
    if isinstance(value, list):
        return [path_object(item, depth + 1) for item in value]
    if isinstance(value, str):
        return embedded_paths(value, depth + 1)
    return value


def python_snapshot(text: str) -> str:
    """Keep recorded source parseable, and whole host-home literals executable."""
    tree = ast.parse(text)
    has_path = any(isinstance(n, ast.ImportFrom) and n.module == "pathlib" and
                   any(a.name == "Path" and a.asname is None for a in n.names) for n in tree.body)
    path_expr = "Path" if has_path else "__import__('pathlib').Path"
    roots = {
        "HOME": f"{path_expr}.home()",
        "TMP_ROOT": f"{path_expr}(__import__('os').environ.get('EVOH_TMP_ROOT') or __import__('tempfile').gettempdir())",
        "REPO_ROOT": f"{path_expr}(__import__('os').environ['EVOH_REPO_ROOT']) if 'EVOH_REPO_ROOT' in __import__('os').environ else next(p for p in {path_expr}(__file__).resolve().parents if (p / '.git').exists())",
        "HOST_PATH": f"{path_expr}(__import__('os').environ['EVOH_HOST_PATH'])",
    }
    changed = False

    class Portable(ast.NodeTransformer):
        def visit_JoinedStr(self, node):
            nonlocal changed
            values = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    clean = normalize_paths(value.value)
                    cursor = 0
                    for marker in _ROOT_MARKER.finditer(clean):
                        if marker.start() > cursor:
                            values.append(ast.Constant(clean[cursor:marker.start()]))
                        expression = ast.parse(roots[marker.group(1)], mode='eval').body
                        values.append(ast.FormattedValue(expression, -1))
                        cursor = marker.end()
                    if cursor:
                        changed = True
                        if cursor < len(clean):
                            values.append(ast.Constant(clean[cursor:]))
                    else:
                        values.append(value)
                elif isinstance(value, ast.FormattedValue):
                    values.append(self.visit(value))
            node.values = values
            return node

        def visit_Constant(self, node):
            nonlocal changed
            if not isinstance(node.value, str):
                return node
            old = node.value
            clean = normalize_paths(old)
            marker = _ROOT_MARKER.match(clean)
            if clean == old and not marker:
                return node
            changed = True
            if marker and not any(c in clean for c in "\n\r\t "):
                suffix = clean[marker.end():].lstrip("/")
                base = roots[marker.group(1)]
                expr = f"str(({base}) / {suffix!r})" if suffix else f"str({base})"
                return ast.copy_location(ast.parse(expr, mode="eval").body, node)
            return ast.copy_location(ast.Constant(clean), node)

    tree = Portable().visit(tree)
    if not changed:
        return text
    ast.fix_missing_locations(tree)
    result = ast.unparse(tree) + "\n"
    ast.parse(result)
    return result


# Task bundles (a directory holding `task_meta.json`) carry task content beside their metadata: the start workspace
# (upstream source and tests), the hidden tests, fault and reference patches, and the briefs. Task content is never
# path-normalized (its string escapes and upstream examples are not host paths); only metadata and logs are.
_TASK_CONTENT_DIRS = frozenset({"workspace", "hidden"})
_TASK_CONTENT_FILES = frozenset({"brief_easy.md", "brief_hard.md"})


def task_content_members(names) -> set[str]:
    """The archive members that are task content of a bundle in the same archive."""
    names = list(names)
    roots = {n.rsplit("/", 1)[0] if "/" in n else "" for n in names if n.rsplit("/", 1)[-1] == "task_meta.json"}
    content = set()
    for name in names:
        parts = name.split("/")
        for i in range(len(parts)):
            if "/".join(parts[:i]) in roots:
                rest = parts[i:]
                if (rest[0] in _TASK_CONTENT_DIRS and len(rest) > 1) or (len(rest) == 1 and rest[0] in _TASK_CONTENT_FILES):
                    content.add(name)
                break
    return content


def normalize_bytes(raw: bytes, name: str, depth: int = 0) -> bytes:
    if len(raw) > MAX_BYTES or depth > MAX_DEPTH:
        raise PublicationError("evidence expansion limit")
    if raw.startswith(b"\xfd7zXZ\x00"):
        with lzma.LZMAFile(io.BytesIO(raw)) as stream:
            plain = stream.read(MAX_BYTES + 1)
        clean = normalize_bytes(plain, name.removesuffix(".xz"), depth + 1)
        return raw if plain == clean else lzma.compress(clean, preset=6)
    if raw.startswith(b"\x28\xb5\x2f\xfd"):
        plain = subprocess.check_output(["zstd", "-dc"], input=raw)
        clean = normalize_bytes(plain, name.removesuffix(".zst"), depth + 1)
        return raw if plain == clean else subprocess.check_output(["zstd", "-q", "-10", "-c"], input=clean)
    if raw.startswith(b"\x1f\x8b"):
        plain = gzip.decompress(raw)
        clean = normalize_bytes(plain, name.removesuffix(".gz"), depth + 1)
        return raw if plain == clean else gzip.compress(clean, mtime=0)
    if raw[257:262] == b"ustar":
        changed = False
        out = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source, tarfile.open(fileobj=out, mode="w") as dest:
            names = set()
            content = task_content_members(source.getnames())
            for member in source:
                safe_member_name(member.name)
                if member.name in names:
                    raise PublicationError("duplicate evidence member")
                names.add(member.name)
                if member.isfile():
                    body = source.extractfile(member).read()
                    clean = body if member.name in content else normalize_bytes(body, member.name, depth + 1)
                    changed |= clean != body
                    member.size = len(clean)
                    dest.addfile(member, io.BytesIO(clean))
                elif member.isdir():
                    dest.addfile(member)
                else:
                    raise PublicationError("evidence links require review")
        return out.getvalue() if changed else raw
    if raw.startswith(b"PK\x03\x04"):
        # Vendored upstream JAR binaries are not rewritten as evidence.
        if name.endswith(".jar"):
            return raw
        changed = False
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(out, "w") as dest:
            names = set()
            available = set(source.namelist())
            for info in source.infolist():
                safe_member_name(info.filename)
                if info.filename in names or info.flag_bits & 1:
                    raise PublicationError("duplicate/encrypted evidence member")
                names.add(info.filename)
                if info.filename in _AUDITED_CACHES:
                    parent, filename = info.filename.split("/__pycache__/", 1)
                    corresponding_source = parent + "/" + filename.split(".cpython-", 1)[0] + ".py"
                    if corresponding_source not in available or hashlib.sha256(source.read(info)).hexdigest() != _AUDITED_CACHES[info.filename]:
                        raise PublicationError("bytecode cache has no source for public reconstruction")
                    # Rebuildable interpreter caches embed co_filename. Keep
                    # their source and private originals, not host-specific pyc.
                    changed = True
                    continue
                body = source.read(info)
                clean = normalize_bytes(body, info.filename, depth + 1) if not info.is_dir() else body
                changed |= clean != body
                dest.writestr(info, clean)
        return out.getvalue() if changed else raw
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        if b"/home/" in raw or b"/Users/" in raw:
            raise PublicationError("binary evidence contains host-path candidate")
        return raw
    if "\x00" in text and Path(name).suffix not in {".txt", ".log"}:
        if b"/home/" in raw or b"/Users/" in raw:
            raise PublicationError("binary evidence contains host-path candidate")
        return raw
    suffix = Path(name).suffix
    if normalize_paths(text) == text and "\\u" not in text and not _ROOT_MARKER.search(text):
        return raw
    if suffix == ".py":
        return python_snapshot(text).encode()
    if suffix == ".json":
        value = load_json(text)
        clean = path_object(value)
        if value == clean:
            return raw
        result = json_paths(text)
        if load_json(result) != clean:
            raise PublicationError("path-only JSON transformation mismatch")
        return result.encode()
    if suffix == ".jsonl":
        lines = []
        for line in text.splitlines(keepends=True):
            if not line.strip():
                lines.append(line)
                continue
            try:
                value = load_json(line)
            except PublicationError:
                raise
            except ValueError:
                # Some failure evidence deliberately contains a non-JSON
                # '[not captured]' receipt. Preserve that original fact.
                lines.append(normalize_paths(line))
                continue
            clean = path_object(value)
            result = line if value == clean else json_paths(line)
            if load_json(result) != clean:
                raise PublicationError("path-only JSONL transformation mismatch")
            lines.append(result)
        return "".join(lines).encode()
    return embedded_paths(text).encode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = args.repo.resolve()
    backup = args.backup.resolve()
    if root == backup or root in backup.parents:
        parser.error("backup must be outside repository")
    backup.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup.chmod(0o700)
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "work", "docs"], cwd=root).decode().split("\0")
    report_path = backup / ("applied-report.json" if args.apply else "inventory-report.json")
    previous = json.loads(report_path.read_text()) if args.apply and report_path.exists() else None
    report = {"scope": "current tracked evidence only; history unchanged", "applied": args.apply,
              "files": list(previous["files"]) if previous else []}
    changed_now = 0
    reported = {entry['path'] for entry in report['files']}
    for relative in filter(None, paths):
        path = root / relative
        if not path.is_file() or path.is_symlink():
            continue
        # Active Python is maintained separately, never replaced with display roots.
        if path.suffix == ".py" and "/data/" not in relative:
            continue
        raw = path.read_bytes()
        clean = normalize_bytes(raw, relative)
        if raw == clean:
            saved = backup / relative
            if args.apply and relative not in reported and saved.is_file() and saved.read_bytes() != raw:
                report['files'].append({'path': relative, 'original_sha256': hashlib.sha256(saved.read_bytes()).hexdigest(),
                                        'public_sha256': hashlib.sha256(raw).hexdigest()})
                reported.add(relative)
            continue
        entry = {"path": relative, "original_sha256": hashlib.sha256(raw).hexdigest(),
                 "public_sha256": hashlib.sha256(clean).hexdigest()}
        if args.apply:
            saved = backup / relative
            saved.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            if saved.exists():
                if saved.read_bytes() != raw:
                    raise PublicationError("backup exists; refusing to overwrite originals")
            else:
                with saved.open('xb') as stream:
                    stream.write(raw)
            saved.chmod(0o600)
            fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.privacy-part', dir=path.parent)
            temporary = Path(name)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(clean)
                temporary.chmod(path.stat().st_mode)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        report["files"].append(entry)
        reported.add(relative)
        changed_now += 1
    backup.mkdir(mode=0o700, parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"files_changed": changed_now, "total_reported": len(report["files"]), "applied": args.apply}))


if __name__ == "__main__":
    main()
