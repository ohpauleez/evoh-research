"""Uniform module-wide Java comment treatment, independent of task/fault localization."""
import hashlib
import re
from pathlib import Path

VERSION = 'module-comments-v2'
NEUTRAL = '/* Intentional. */'
TOKENS = re.compile(r'"""(?:\\.|(?!""").)*"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*.*?\*/', re.S)


def is_license(value):
    return value.startswith(('/*', '//')) and any(s in value for s in ('Copyright', 'Licensed under', 'Licensed to', 'SPDX-License-Identifier'))


def licenses(text):
    return [token.group() for token in TOKENS.finditer(text) if is_license(token.group())]


def clean_text(text):
    """Preserve literals and exact license bytes; redact all other comments uniformly."""
    # Imports used exclusively by original Javadoc must remain used without leaking its prose.
    imported = re.findall(r'^import (?!static\s)([\w.]+);', text, re.M)
    references = ' '.join('{@link ' + name.rsplit('.', 1)[-1] + '}' for name in imported)
    def replace(match):
        value = match.group()
        if value.startswith(('/*', '//')) and not is_license(value):
            neutral = '/** Documentation. ' + references + ' */' if value.startswith('/**') else NEUTRAL
            return neutral + '\n' * value.count('\n')
        return value
    cleaned = TOKENS.sub(replace, text)
    assert licenses(cleaned) == licenses(text)
    return cleaned


def source_rows(folder, repo):
    module = 'gson/src/main/java' if repo == 'gson' else 'src/main/java'
    rows = []
    paths = set((folder / module).rglob('*.java')) | set((folder / module).rglob('*.java.in'))
    for path in sorted(paths):
        text = path.read_bytes().decode('utf-8')
        rows.append({'path': path.relative_to(folder).as_posix(),
                     'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                     'license_sha256': hashlib.sha256('\0'.join(licenses(text)).encode()).hexdigest()})
    return rows


def fingerprint(rows):
    digest = hashlib.sha256()
    for row in rows:
        path = row['path'].encode()
        digest.update(len(path).to_bytes(4, 'big') + path + bytes.fromhex(row['sha256']))
    return digest.hexdigest()


def apply_recipe(folder, repo):
    """Transform the entire main module identically, before applying any fault."""
    original = source_rows(folder, repo)
    for row in original:
        path = folder / row['path']
        path.write_bytes(clean_text(path.read_bytes().decode('utf-8')).encode('utf-8'))
    cleaned = source_rows(folder, repo)
    assert [r['license_sha256'] for r in original] == [r['license_sha256'] for r in cleaned]
    return {'version': VERSION, 'repository': repo, 'neutral_comment': NEUTRAL,
            'files': cleaned, 'tree_sha256': fingerprint(cleaned),
            'original_license_hashes': {r['path']: r['license_sha256'] for r in original}}
