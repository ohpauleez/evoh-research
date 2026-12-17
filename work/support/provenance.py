"""Shared research evidence primitives: deterministic identities, atomic publication and bounded execution.

Domain adapters own semantics, accepted diagnostics, test policy and claim scope. This module does
not classify a failed candidate, rewrite historical evidence, or know any particular work item.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import zipfile


def sha(path):
    path = Path(path)
    if path.is_dir():
        tree = [(str(p.relative_to(path)), sha(p)) for p in sorted(path.rglob('*')) if p.is_file()]
        return hashlib.sha256(json.dumps(tree).encode()).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def bounded_process(argv, cwd, log, timeout, env):
    """Kill the process group on timeout and archive stdout/stderr without domain interpretation."""
    start = time.monotonic()
    with Path(log).open('w') as stream:
        proc = subprocess.Popen(['/usr/bin/time', '-v', *map(str, argv)], cwd=cwd, env=env,
                                stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            code = 124
    return code, round(time.monotonic() - start, 3)


def input_paths(root):
    """Common manifest closure for current research adapters; archived snapshots remain self-contained."""
    root = Path(root).resolve()
    names = ('pom.xml', 'Makefile', 'semantics.md', 'task-policy.json')
    result = {name: root/name for name in names if (root/name).is_file()}
    for path in list(root.glob('*.py')) + [p for d in ('src', 'test') for p in (root/d).rglob('*') if p.is_file() and p.suffix in ('.java', '.jml')]:
        result[str(path.relative_to(root))] = path
    shared = root/'support/provenance.py'
    if not shared.exists():
        shared = root.parent/'support/provenance.py'
    if shared.is_file():
        result['support/provenance.py'] = shared
        java_tools = shared.parent/'java_tools.py'
        if java_tools.is_file():
            result['support/java_tools.py'] = java_tools
    return dict(sorted(result.items()))


def input_files(root):
    return {name: sha(path) for name, path in input_paths(root).items()}


def check_edits(baseline, candidate, allowed):
    changes = {name for name in set(baseline) | set(candidate) if baseline.get(name) != candidate.get(name)}
    require(changes <= set(allowed), 'changed frozen collaborator/specification: '+str(sorted(changes-set(allowed))))
    return changes


def seal(directory):
    """Create an inventory; call only at publication, never during verification."""
    directory = Path(directory)
    manifest = {str(p.relative_to(directory)): sha(p) for p in sorted(directory.rglob('*'))
                if p.is_file() and p.name != 'evidence-manifest.json'}
    write(directory/'evidence-manifest.json', manifest)


def verify_seal(directory):
    directory = Path(directory)
    manifest = json.loads((directory/'evidence-manifest.json').read_text())
    files = {str(p.relative_to(directory)) for p in directory.rglob('*')
             if p.is_file() and p.name != 'evidence-manifest.json'}
    require(files == set(manifest), 'evidence inventory differs')
    for name, digest in manifest.items():
        require(sha(directory/name) == digest, 'evidence hash differs: '+name)


def tool_location(path, roots):
    """Return a logical location, or a privacy-safe sentinel requiring an explicit root.

    The external sentinel is not an artifact identity. Callers must still reject it or supply
    a logical root before verification; raw command logs and content digests remain intact.
    """
    path = Path(path).resolve()
    for role, root in roots.items():
        try:
            return dict(root=role, path=str(path.relative_to(Path(root).resolve())))
        except ValueError:
            continue
    return dict(root='external', path='<unmapped-tool>')


def archive_run(source, destination):
    """Byte-preserving deterministic archive; sealed payloads and inventories are never rewritten."""
    source, destination = Path(source), Path(destination)
    with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(source.rglob('*')):
            if path.is_file():
                info = zipfile.ZipInfo(str(Path(source.name)/path.relative_to(source)), (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                archive.writestr(info, path.read_bytes())
    return sha(destination)


def unpack_run(archive, destination):
    """Extract to a disposable directory, rejecting absolute/traversal archive entries."""
    destination = Path(destination)
    with zipfile.ZipFile(archive) as source:
        names = [Path(i.filename) for i in source.infolist()]
        require(all(not p.is_absolute() and '..' not in p.parts for p in names), 'unsafe archive path')
        roots = {p.parts[0] for p in names}
        require(len(roots) == 1, 'archive must contain one run')
        source.extractall(destination)
    return destination/next(iter(roots))
