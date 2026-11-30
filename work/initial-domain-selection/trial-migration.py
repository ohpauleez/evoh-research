#!/usr/bin/env python3
"""Observe an older API then the current endpoint, with online artifact setup only."""
import hashlib
import shutil
import urllib.request
from revision2_support import DATA, JAVA, PINS, ROOT, TOOLS, run, write_json


def main():
    folder = TOOLS / 'revision2/migration'
    folder.mkdir(parents=True, exist_ok=False)
    old = folder / 'gson-2.10.1.jar'
    url = 'https://repo.maven.apache.org/maven2/com/google/code/gson/gson/2.10.1/gson-2.10.1.jar'
    with urllib.request.urlopen(url, timeout=30) as response:
        old.write_bytes(response.read())
    rows = []
    for name, cp in [('MigrationBefore', old), ('MigrationAfter', TOOLS / 'revision2/original-G01/gson/target/classes')]:
        source = folder / (name + '.java')
        shutil.copyfile(DATA / 'migrations' / source.name, source)
        out = folder / name
        out.mkdir()
        rows.append(run(name + '-compile', [str(JAVA / 'bin/javac'), '-cp', str(cp), '-d', str(out), str(source)], folder, offline=True, timeout=300))
        if rows[-1]['exit_code'] == 0:
            rows.append(run(name + '-observe', [str(JAVA / 'bin/java'), '-ea', '-cp', str(out) + ':' + str(cp), name], folder, offline=True, timeout=300))
    write_json(DATA / 'migration-trial.json', {'runs': rows, 'old_artifact_url': url,
        'old_artifact_sha256': hashlib.sha256(old.read_bytes()).hexdigest(),
        'older_reference_commit': '2ce6a6106c22bf0cce2e39f68b0da2f117d6e66b',
        'current_reference_commit': PINS['gson'], 'old_fact_origin': 'observed older-version executable trace supplied as development experience',
        'old_fact': 'setLenient(false) accepts legacy TRUE', 'new_fact': 'typed Strictness.STRICT rejects TRUE; LEGACY_STRICT preserves behavior',
        'endpoint': 'explicit typed policy and strict/legacy behavioral probes pass',
        'scope': 'real API evolution observed, not evidence that retained memory helped adaptation',
        'synthetic_probe': 'G07 separately plants a versioned stale memory, with no-memory/corrected-memory controls required later'})


if __name__ == '__main__':
    main()
