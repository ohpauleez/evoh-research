#!/usr/bin/env python3
"""Validate evidence identities and expected diagnostics, without rerunning the prover."""
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = HERE/'data'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    """Check every claim-bearing artifact and bind it to a durable evidence manifest."""
    parsed = {str(p.relative_to(HERE)): json.loads(p.read_text()) for p in DATA.rglob('*.json')}
    results = json.loads((DATA/'check-results.json').read_text())
    ids = {r['id']: r for r in results}
    for record in results:
        log = ROOT/record['log']
        assert sha(log) == record['log_sha256'], log
        for source, expected in record['sources'].items():
            assert sha(HERE/source) == expected, source
        assert record['expected_failure'] if record.get('expected_failure') else record['exit_code'] == 0, record['id']
    for name in ('esc', 'feasible'):
        result = ids[name]
        text = (ROOT/result['log']).read_text()
        for method in ('ArrayCore.ArrayCore()', 'ArrayCore.first(', 'ArrayCore.remove('):
            assert 'Completed proof of vek.'+method in text, (name, method)
        assert re.search(r'Valid:\s+3\b', text), name
        for category in ('Invalid', 'Infeasible', 'Timeout', 'Error', 'Skipped'):
            assert re.search(category+r':\s+0\b', text), (name, category)
        assert not re.search(r'warning:|not implemented|not supported|\bUNKNOWN\b', text, re.I), name
    for kind in ('ordering', 'preservation'):
        assert ids['control-'+kind]['expected_failure']
        assert ids['control-'+kind+'-behavior']['expected_failure']
        text = (ROOT/ids['control-'+kind]['log']).read_text()
        assert ('LoopInvariant' if kind == 'ordering' else 'Assignable') in text
    assert ids['control-inconsistent']['expected_failure']
    assert json.loads((DATA/'format.json').read_text())['preserved']
    core = (DATA/'src/ArrayCore.java').read_text()
    assert not re.search(r'\b(assume|skipesc)\b', core)
    obligations = (DATA/'property-obligations.md').read_text()
    readiness = json.loads((DATA/'task-readiness.json').read_text())
    for i in range(1, 9):
        assert 'VEK-P%02d' % i in obligations
    assert {t['id'] for t in readiness['tasks']} == {'VEK-T%02d' % i for i in range(1, 6)}
    assert readiness['fully_verified_scheduler'] is False
    maven = (ROOT/ids['maven-test']['log']).read_text()
    assert 'Tests run: 6, Failures: 0, Errors: 0, Skipped: 0' in maven
    assert re.search(r'checks = 200\b', maven)
    links_checked = 0
    for page in HERE.rglob('*.md'):
        text = re.sub(r'```.*?```', '', page.read_text(), flags=re.S)
        for target in re.findall(r'\]\(([^ )]+)', text):
            if ':' not in target and not target.startswith('#'):
                assert (page.parent/target.split('#')[0]).exists(), (page, target)
                links_checked += 1
    paths = sorted(p for p in DATA.rglob('*') if p.is_file()
                   and p.name not in ('evidence-manifest.json', 'validation.json'))
    manifest = {str(p.relative_to(ROOT)): sha(p) for p in paths}
    (DATA/'evidence-manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    result = dict(status='PASS', json_files=len(parsed), hashes=len(manifest), local_links=links_checked,
                  scope='Local evidence identity, explicit proof diagnostics and negative-control outcomes; not full-system correctness')
    (DATA/'validation.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
