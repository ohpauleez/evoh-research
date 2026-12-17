"""Read-only qualification verification; never refresh hashes or bless current bytes."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
HERE = Path(__file__).resolve().parent
SUPPORT = HERE / 'support' if (HERE / 'support/provenance.py').is_file() else HERE.parent / 'support'
sys.path.insert(0, str(SUPPORT))
from provenance import sha, require, verify_seal, input_files as current_inputs, check_edits, unpack_run
from task_guard import check_surface, expected_rejection

def input_files(root):
    paths = [root / name for name in ('pom.xml', 'Makefile', 'semantics.md', 'data/format.json', 'data/format.txt')]
    paths += list(root.glob('*.py')) + list((root / 'src').glob('*.java')) + list((root / 'test').glob('*.java'))
    return {str(p.relative_to(root)): sha(p) for p in sorted(paths) if p.is_file()}

def proof_valid(record, text, methods=None):
    require(record['exit_code'] == 0, 'nonzero proof exit')
    require(not re.search('warning:|verify:|not implemented|not supported|^\\s*UNKNOWN\\s*$|(?:status|result|answer)\\s*(?:is|:|=)\\s*unknown\\b', text, re.I | re.M), 'unresolved proof diagnostic')
    methods = methods or ('StateKernel(', 'scheduleAt(', 'cancel(', 'dispatch(', 'minimum(', 'free(')
    for method in methods:
        require(any(('Completed proof of vek.StateKernel.' + method in line and 'no warnings' in line for line in text.splitlines())), 'missing method ' + method)
    require(re.search('Valid:\\s+' + str(len(methods)) + '\\b', text), 'wrong valid method count')
    for key in ('Invalid', 'Infeasible', 'Timeout', 'Error', 'Skipped'):
        require(re.search(key + ':\\s+0\\b', text), 'nonzero/missing ' + key)

def formatter_receipt(run):
    path = run / 'formatter.json'
    if not path.is_file():
        path = run / 'inputs/data/format.json'
    return json.loads(path.read_text())

def verify_run(run, current=None, allow_unsealed=False, require_integrity=True, tool_roots=None):
    """Inspect an existing run, binding reports, diagnostics and the complete input closure."""
    outcome = json.loads((run / 'outcome.json').read_text())
    if outcome.get('schema_version') == 2:
        return verify_v2(run, outcome, current, require_integrity, tool_roots)
    require(outcome['status'] == 'PASS', 'run is not PASS')
    require(outcome['run_id'] == run.name, 'run identity differs')
    if not allow_unsealed:
        manifest = json.loads((run / 'evidence-manifest.json').read_text())
        files = {str(p.relative_to(run)) for p in run.rglob('*') if p.is_file() and p.name != 'evidence-manifest.json'}
        require(files == set(manifest), 'evidence inventory differs')
        for name, digest in manifest.items():
            require(sha(run / name) == digest, 'evidence hash differs: ' + name)
    identity = json.loads((run / 'input-manifest.json').read_text())
    require(input_files(run / 'inputs') == identity, 'frozen input hashes differ')
    if current is not None:
        require(input_files(current) == identity, 'current input hashes differ')
    receipt = formatter_receipt(run)
    require(receipt['exit_code'] == 0 and receipt['preserved'] and (receipt['before'] == receipt['after']), 'formatter failed/changed JML')
    require(not re.search('\\b(assume|skipesc|axiom)\\b', (run / 'inputs/src/StateKernel.java').read_text()), 'unapproved proof escape')
    commands = {r['id']: r for r in outcome['commands']}
    require(len(commands) == len(outcome['commands']), 'duplicate command IDs')
    for record in commands.values():
        require(record['status'] == 'FINISHED', 'unfinished command')
        require(record['input_manifest_sha256'] == sha(run / 'input-manifest.json'), 'command input binding differs')
        require(sha(run / record['log']) == record['log_sha256'], 'command log differs')
        for name, digest in record['actual_inputs'].items():
            require(sha(run / name) == digest, 'actual command input differs')
    if require_integrity:
        require(commands['evidence-controls']['exit_code'] == 0, 'evidence controls failed')
        require(commands['javac25']['exit_code'] == 0 and commands['java25']['exit_code'] == 0, 'compatibility failed')
    tools = json.loads((run / 'toolchain.json').read_text())
    if current is not None:
        for name, digest in tools['artifacts'].items():
            require(sha(name) == digest, 'tool artifact changed: ' + name)
        spec_root = Path(tools['spec_root'])
        specs = {str(p.relative_to(spec_root.parent)): sha(p) for p in sorted(spec_root.rglob('*')) if p.is_file()}
        require(specs == tools['specs'], 'bundled specifications changed')
    for name in ('esc', 'feasible'):
        proof_valid(commands[name], (run / commands[name]['log']).read_text())
    baseline = commands['baseline-test']
    require(baseline['exit_code'] == 0 and baseline['tests'] >= 7 and (not any((baseline[k] for k in ('failures', 'errors', 'skipped')))), 'baseline suite not successful')
    text = (run / baseline['log']).read_text()
    require(re.search('checks = 200\\b', text), 'jqwik property absent/incomplete')
    suites = [ET.parse(p).getroot() for p in (run / 'baseline-test-reports').glob('*.xml')]
    require(sum((int(s.get('tests', '0')) for s in suites)) == baseline['tests'], 'test XML count differs')
    for field in ('failures', 'errors', 'skipped'):
        require(sum((int(s.get(field, '0')) for s in suites)) == 0, 'nonzero baseline ' + field)
    coverage = json.loads((run / 'baseline-test-reports/coverage.json').read_text())
    for key in ('schedule.ACCEPTED', 'schedule.INVALID_TIME', 'schedule.CAPACITY', 'schedule.EXHAUSTED', 'cancel.true', 'cancel.false', 'dispatch.empty', 'dispatch.delivered', 'run.EMPTY', 'run.HORIZON', 'run.STEP_LIMIT', 'run.INVALID', 'reuse.stale', 'retirement.reuse-other', 'ordering.equal-time', 'handle.foreign', 'handle.future-or-malformed'):
        require(coverage.get(key, 0) > 0, 'uncovered transition ' + key)
    require(coverage.get('history.completed') == 200, 'history count differs')
    controls = json.loads((run / 'sensitivity.json').read_text())
    require({c['id'] for c in controls} == {'ordering', 'generation', 'owner', 'atomicity', 'preservation', 'horizon', 'zero-steps', 'stop-precedence'}, 'mutant set differs')
    for control in controls:
        label = control['id']
        candidate = run / 'mutants' / label
        for name, digest in identity.items():
            if name != control['file']:
                require(sha(candidate / name) == digest, 'changed grader/config in ' + label)
        baseline_source = (run / 'inputs' / control['file']).read_text()
        require(baseline_source.count(control['old']) == 1, 'nonunique mutation anchor')
        require((candidate / control['file']).read_text() == baseline_source.replace(control['old'], control['new']), 'mutation definition differs')
        require(sha(candidate / control['file']) == control['mutant_sha256'], 'mutant hash differs')
        record = commands[label + '-test']
        require(record['exit_code'] == 1 and record['failures'] > 0 and (record['errors'] == 0) and (record['tests'] >= 7), 'no unchanged-suite assertion rejection: ' + label)
        proof = commands[label + '-esc']
        log = (run / proof['log']).read_text()
        if control['esc'] == 'rejected':
            require(proof['exit_code'] == 6 and 'verify:' in log and ('assertion' in log), 'no semantic proof rejection')
        else:
            proof_valid(proof, log)
    return dict(status='PASS', run_id=outcome['run_id'], tests=baseline['tests'], mutants=len(controls), coverage=coverage)

def verify_v2(run, outcome, current, require_integrity, tool_roots):
    """Portable artifact verification; live tools are an explicit additional check."""
    require(outcome['status'] == 'PASS' and outcome['run_id'] == run.name, 'run is not terminal PASS')
    verify_seal(run)
    identity = json.loads((run / 'input-manifest.json').read_text())
    require(current_inputs(run / 'inputs') == identity, 'frozen input hashes differ')
    if current is not None:
        require(current_inputs(current) == json.loads((run / 'working-input-manifest.json').read_text()), 'current input hashes differ')
    policy = json.loads((run / 'inputs/task-policy.json').read_text())
    receipt = json.loads((run / 'formatter.json').read_text())
    require(receipt['exit_code'] == 0 and receipt['preserved'] and (receipt['before'] == receipt['after']), 'formatter failed/changed JML')
    require(not re.search('\\b(assume|skipesc|axiom)\\b', (run / 'inputs/src/StateKernel.java').read_text()), 'unapproved proof escape')
    commands = {r['id']: r for r in outcome['commands']}
    require(len(commands) == len(outcome['commands']), 'duplicate command IDs')
    for r in commands.values():
        require(r['status'] == 'FINISHED', 'unfinished command')
        require(r['input_manifest_sha256'] == sha(run / 'input-manifest.json'), 'command input binding differs')
        require(sha(run / r['log']) == r['log_sha256'], 'command log differs')
        for name, digest in r['actual_inputs'].items():
            require(sha(run / name) == digest, 'actual command input differs')
    if require_integrity:
        require(commands['evidence-controls']['exit_code'] == 0, 'evidence controls failed')
        require(commands['javac25']['exit_code'] == 0 and commands['java25']['exit_code'] == 0, 'compatibility failed')
    tools = json.loads((run / 'toolchain.json').read_text())
    if tool_roots is not None:
        for artifact in tools['artifacts']:
            where = artifact['location']
            require(where['root'] in tool_roots, 'missing logical tool root ' + where['root'])
            require(sha(Path(tool_roots[where['root']]) / where['path']) == artifact['sha256'], 'tool artifact changed: ' + str(where))
        root = Path(tool_roots['jml']) / 'specs'
        require({str(p.relative_to(root.parent)): sha(p) for p in sorted(root.rglob('*')) if p.is_file()} == tools['specs'], 'bundled specifications changed')
    for name in ('esc', 'feasible'):
        proof_valid(commands[name], (run / commands[name]['log']).read_text(), policy['proof_methods'])

    def tests(name, passing):
        r = commands[name]
        suites = [ET.parse(p).getroot() for p in (run / (name + '-reports')).glob('*.xml')]
        totals = {key: sum((int(s.get(key, '0')) for s in suites)) for key in ('tests', 'failures', 'errors', 'skipped')}
        require(all((r[k] == value for k, value in totals.items())), 'test XML metadata differs: ' + name)
        require(r['tests'] >= policy['minimum_tests'] and r['errors'] == 0 and (r['skipped'] == 0), 'empty/incomplete/error suite: ' + name)
        require(r['exit_code'] == (0 if passing else 1), 'test exit differs: ' + name)
        require(r['failures'] == 0 if passing else r['failures'] > 0, 'unexpected assertion outcomes: ' + name)
        return r
    baseline = tests('baseline-test', True)
    text = (run / baseline['log']).read_text()
    require(len(re.findall('checks = 200\\b', text)) == 2, 'active/lifecycle properties absent/incomplete')
    coverage = json.loads((run / 'baseline-test-reports/coverage.json').read_text())
    for stream in ('active', 'lifecycle'):
        require(coverage.get(stream + '.history.completed') == 200, 'history count differs: ' + stream)
        capacities = {k for k, v in coverage.items() if k.startswith(stream + '.capacity.') and v > 0}
        require(len(capacities) >= 2, 'capacity not varied: ' + stream)
        for key in ('schedule.ACCEPTED', 'cancel.true', 'cancel.false', 'dispatch.delivered'):
            require(coverage.get(stream + '.' + key, 0) > 0, 'unobserved generated transition ' + stream + '.' + key)
    require(coverage.get('lifecycle.schedule.EXHAUSTED', 0) > 0, 'no generated exhaustion')
    for key in ('scenario.retirement.reuse-other', 'scenario.retirement.pending-interaction', 'scenario.reuse.stale', 'scenario.ordering.equal-time', 'scenario.handle.foreign', 'scenario.handle.future-or-malformed'):
        require(coverage.get(key, 0) > 0, 'missing example obligation ' + key)
    controls = json.loads((run / 'sensitivity.json').read_text())
    definitions = policy['negative_controls'] + policy['positive_controls']
    require({c['id'] for c in controls} == {d['id'] for d in definitions}, 'control set differs')
    for c in controls:
        definition = next((d for d in definitions if d['id'] == c['id']))
        require(c['expected'] == definition, 'control differs from frozen policy')
        source = run / 'mutants' / c['id'] / c['file']
        original = (run / 'inputs' / c['file']).read_text()
        require(original.count(c['old']) == 1, 'nonunique mutation anchor')
        require(source.read_text() == original.replace(c['old'], c['new']), 'mutation definition differs')
        if c['file'] == 'src/StateKernel.java':
            check_surface(original, source.read_text())
        require(sha(source) == c['mutant_sha256'], 'mutant bytes differ')
        expected = dict(identity, **{c['file']: sha(source)})
        for suffix in ('-test', '-esc'):
            require(commands[c['id'] + suffix]['effective_inputs'] == expected, 'candidate compiled/proved with wrong input closure')
            check_edits(identity, commands[c['id'] + suffix]['effective_inputs'], [c['file']])
        tests(c['id'] + '-test', c['positive'])
        proof = commands[c['id'] + '-esc']
        log = (run / proof['log']).read_text()
        if not c['positive'] and definition['method'] is not None:
            require(expected_rejection(proof, log, definition), 'wrong/mixed proof failure obligation or method')
        else:
            proof_valid(proof, log, policy['proof_methods'])
    return dict(status='PASS', schema_version=2, run_id=outcome['run_id'], tests=baseline['tests'], mutants=sum((not c['positive'] for c in controls)), positives=sum((c['positive'] for c in controls)), tools_checked=tool_roots is not None, coverage=coverage)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run')
    parser.add_argument('--archive', help='verify a byte-preserving historical run archive')
    parser.add_argument('--historical', action='store_true')
    parser.add_argument('--tools', action='store_true', help='also compare live tool binaries/specifications')
    parser.add_argument('--tool-root', action='append', default=[], metavar='ROLE=PATH')
    args = parser.parse_args()
    if args.archive:
        require(not args.tools and (not args.run), 'archive mode is artifact-only; choose run/tool verification separately')
        with tempfile.TemporaryDirectory(prefix='vek-verify-', dir=str(Path(__import__('os').environ.get('EVOH_TMP_ROOT') or __import__('tempfile').gettempdir()))) as directory:
            run = unpack_run(args.archive, directory)
            print(json.dumps(verify_run(run), indent=2))
        return
    latest = json.loads((HERE / 'data/latest.json').read_text())
    if args.run is None:
        require(latest['status'] == 'PASS', 'latest attempt did not pass')
    run = HERE / 'data/runs' / (args.run or latest['run_id'])
    roots = None
    if args.tools:
        repo = HERE.parents[1]
        roots = dict(jml=Path(os.environ.get('OPENJML_HOME', str(repo / '.opencode/tooling/vek/openjml'))), java21=Path(os.environ.get('JAVA_HOME', '/usr/lib/jvm/java-21-openjdk-amd64')), java25=Path(os.environ.get('JAVA25_HOME', '/usr/lib/jvm/java-25-openjdk-amd64')), cache=Path(os.environ.get('MAVEN_REPO', str(repo / '.opencode/tooling/vek/m2'))), maven=Path(shutil.which('mvn')).resolve().parent.parent)
        roots.update(dict((value.split('=', 1) for value in args.tool_root)))
    print(json.dumps(verify_run(run, current=None if args.historical else HERE, tool_roots=roots), indent=2))
if __name__ == '__main__':
    main()
