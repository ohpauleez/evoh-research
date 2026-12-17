#!/usr/bin/env python3
"""Run-scoped, fail-closed stateful calibration; every attempt keeps its actual inputs."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOOLS = ROOT / '.opencode/tooling/vek-stateful'
JML = Path(os.environ.get('OPENJML_HOME', str(ROOT / '.opencode/tooling/vek/openjml')))
CACHE = Path(os.environ.get('MAVEN_REPO', str(ROOT / '.opencode/tooling/vek/m2')))
SUPPORT = HERE/'support' if (HERE/'support/provenance.py').is_file() else HERE.parent/'support'
sys.path.insert(0, str(SUPPORT))
from provenance import sha, write, input_paths, input_files, bounded_process, seal, tool_location, check_edits
from java_tools import jdk_home, validate_jdk
from task_guard import check_surface, expected_rejection

JAVA = jdk_home(21)
JAVA25 = jdk_home(25, env_vars=('JAVA25_HOME',))


inputs = input_files


def format_sources(attempt, working=False):
    """Qualification formats only staged inputs; explicit format is the sole working-tree writer."""
    validate_jdk(JAVA, 21)
    root = HERE if working else attempt.snapshot
    sources = sorted((root/'src').glob('*.java')) + sorted((root/'test').glob('*.java'))
    def annotations():
        return {str(p.relative_to(root)): [re.sub(r'\s+', '', a) for a in re.findall(r'/\*@.*?@\*/', p.read_text(), re.S)] for p in sources}
    before = annotations()
    jar = ROOT/'.opencode/tooling/vek/google-java-format-1.25.2.jar'
    command = [str(JAVA/'bin/java'), '-Xmx2g', '-jar', str(jar), '--replace', *map(str, sources)]
    code = None
    error = None
    originals = {str(p.relative_to(root)): p.read_bytes() for p in sources}
    try:
        with (attempt.path/'formatter.txt').open('w') as stream:
            code = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=300).returncode
        if code:
            raise RuntimeError('Formatter returned '+str(code))
    except BaseException as exc:
        error = type(exc).__name__+': '+str(exc)
        raise
    finally:
        after = annotations()
        receipt = dict(argv=command, jar_sha256=sha(jar) if jar.is_file() else None, exit_code=code,
                       error=error, before=before, after=after, preserved=before==after)
        write(attempt.path/'formatter.json', receipt)
        for name, content in originals.items():
            if (root/name).read_bytes() != content:
                target = attempt.path/'preformat'/name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
    if before != after:
        raise RuntimeError('Formatter changed active JML')


class Run:
    """One unique execution; snapshots and outputs are never reused by a later attempt."""
    def __init__(self):
        self.id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
        self.path = HERE / 'data/runs' / self.id
        self.work = TOOLS / self.id
        self.snapshot = self.path / 'inputs'
        self.records = []
        self.result = dict(schema_version=2, run_id=self.id, status='RUNNING', commands=self.records)
        self.identity = {}

    def begin(self):
        """Invalidate previous PASS before formatting, setup, copying or tool access."""
        (HERE/'data').mkdir(parents=True, exist_ok=True)
        write(HERE / 'data/latest.json', dict(run_id=self.id, status='RUNNING'))
        self.path.mkdir(parents=True)
        write(self.path / 'outcome.json', self.result)

    def freeze(self):
        """All fallible work-directory and input initialization is inside main's error boundary."""
        self.work.mkdir(parents=True)
        self.snapshot.mkdir()
        self.raw_identity = inputs(HERE)
        write(self.path/'working-input-manifest.json', self.raw_identity)
        for name, source in input_paths(HERE).items():
            target = self.snapshot / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)

    def command(self, name, argv, cwd=None, timeout=300, heap='2g', actual_inputs=None, candidate_root=None):
        """Bind complete baseline inputs plus actual overlay files before/after execution."""
        assert not any(c['id'] == name for c in self.records), name
        argv = [str(x) for x in argv]
        log = self.path / (name + '.txt')
        overlays = {str(p.relative_to(self.path)): sha(p) for p in (actual_inputs or [])}
        record = dict(id=name, argv=argv, cwd=str(cwd or self.snapshot), timeout=timeout,
                      heap=heap, input_manifest_sha256=sha(self.path / 'input-manifest.json'),
                      actual_inputs=overlays, log=log.name, status='RUNNING')
        candidate_before = inputs(candidate_root) if candidate_root else None
        if candidate_root:
            record['effective_inputs'] = candidate_before
        self.records.append(record)
        write(self.path / 'outcome.json', self.result)
        env = dict(os.environ, JAVA_HOME=str(JAVA), JAVA_TOOL_OPTIONS='-Xmx' + heap,
                   PYTHONDONTWRITEBYTECODE='1')
        code, elapsed = bounded_process(argv, cwd or self.snapshot, log, timeout, env)
        record.update(exit_code=code, seconds=elapsed, status='FINISHED', log_sha256=sha(log))
        if inputs(self.snapshot) != self.identity or any(sha(self.path / p) != h for p, h in overlays.items()):
            raise RuntimeError('Execution changed frozen inputs: ' + name)
        if candidate_root and inputs(candidate_root) != candidate_before:
            raise RuntimeError('Candidate altered grader/input closure')
        write(self.path / 'outcome.json', self.result)
        print(self.id, name, code, record['seconds'], flush=True)
        return record, log.read_text()

    def proof(self, name, source=None, feasible=False, candidate_root=None, archived=None):
        source = source or self.snapshot / 'src/StateKernel.java'
        record, text = self.command(name, [JML/'openjml', '--esc', '--progress', '--code-math=safe',
            '--spec-math=bigint', '--prover=z3', '--exec='+str(JML/'Solvers-linux/z3-5.1.0'),
            '--timeout=60', *(['--check-feasibility=all'] if feasible else []), source], actual_inputs=[archived or source], candidate_root=candidate_root)
        return record, text

    def toolchain(self):
        """Record actual executables/runtime/spec artifacts, not just configured version strings."""
        validate_jdk(JAVA, 21)
        validate_jdk(JAVA25, 25)
        paths = [JML/'openjml', JML/'jdk/modules/jdk.compiler', JML/'jdk/modules/java.base',
                 JML/'libs/jSMTLIB.jar', JML/'jdk/bin/java', JML/'Solvers-linux/z3-5.1.0',
                 JAVA/'bin/javac', JAVA/'lib/modules', JAVA25/'bin/java', JAVA25/'lib/modules',
                 Path(shutil.which('mvn'))]
        tools = {str(p): sha(p) for p in paths}
        tools.update({str(p): sha(p) for p in sorted(CACHE.rglob('*.jar'))})
        specs = {str(p.relative_to(JML)): sha(p) for p in sorted((JML/'specs').rglob('*')) if p.is_file()}
        for name, argv in [('java21-version', [JAVA/'bin/java', '-version']),
                           ('java25-version', [JAVA25/'bin/java', '-version']),
                           ('openjml-version', [JML/'openjml', '--version']),
                           ('solver-version', [JML/'Solvers-linux/z3-5.1.0', '-version']),
                           ('maven-version', ['mvn', '-version'])]:
            record, _ = self.command(name, argv)
            if record['exit_code']: raise RuntimeError('Tool version probe failed')
        self.tool_roots = dict(jml=JML, java21=JAVA, java25=JAVA25, cache=CACHE,
                              maven=Path(shutil.which('mvn')).resolve().parent.parent)
        artifacts = [dict(location=tool_location(path, self.tool_roots), sha256=digest) for path, digest in tools.items()]
        if any(a['location']['root'] == 'external' for a in artifacts):
            raise RuntimeError('Tool artifact lacks a logical root')
        write(self.path/'toolchain.json', dict(artifacts=artifacts, specs=specs,
              openjml_release='21.0.29', release_url='https://github.com/OpenJML/OpenJML/releases/tag/21.0.29',
              solver='bundled Z3 5.1.0', code_math='safe', spec_math='bigint',
              setup='Reuses checksum-pinned public tool installation from the prior feasibility gate; no gate files modified'))

    def compatibility(self):
        validate_jdk(JAVA25, 25)
        out = self.work/'java25'
        out.mkdir()
        sources = list((self.snapshot/'src').glob('*.java')) + [self.snapshot/'test/Compatibility.java']
        for name, argv in [('javac25', [JAVA25/'bin/javac', '-Xlint:all', '-Werror', '-d', out, *sources]),
                           ('java25', [JAVA25/'bin/java', '-ea', '-cp', out, 'vek.Compatibility'])]:
            record, _ = self.command(name, argv)
            if record['exit_code']: raise RuntimeError('JDK 25 compatibility failed')

    def tests(self, name, root=None, java=JAVA, archived=None):
        """Use a fresh build directory; archive actual grader reports and changed inputs."""
        root = root or self.snapshot
        build = self.work / name
        changed = [archived] if archived else []
        record, text = self.command(name, ['mvn', '-B', '-ntp', '-o',
            '-Dmaven.repo.local='+str(CACHE), '-Dbuild.dir='+str(build),
            '-Dmaven.compiler.fork=true', '-Dmaven.compiler.executable='+str(java/'bin/javac'), 'test'],
            cwd=root, timeout=900, heap='4g', actual_inputs=changed, candidate_root=root)
        reports = self.path / (name+'-reports')
        reports.mkdir()
        for source in sorted((build/'surefire-reports').glob('*.xml')):
            shutil.copyfile(source, reports/source.name)
        if (build/'coverage.json').is_file():
            shutil.copyfile(build/'coverage.json', reports/'coverage.json')
        suites = [ET.parse(p).getroot() for p in reports.glob('*.xml')]
        record['tests'] = sum(int(s.get('tests', '0')) for s in suites)
        record['failures'] = sum(int(s.get('failures', '0')) for s in suites)
        record['errors'] = sum(int(s.get('errors', '0')) for s in suites)
        record['skipped'] = sum(int(s.get('skipped', '0')) for s in suites)
        record['failed_cases'] = [dict(name=c.get('classname', '')+'.'+c.get('name', ''),
             type=f.get('type', ''), message=f.get('message', '')) for s in suites for c in s.findall('testcase') for f in c.findall('failure')]
        return record, text

    def controls(self):
        """Apply one named semantic fault; never alter grader or baseline domain contracts."""
        policy = json.loads((self.snapshot/'task-policy.json').read_text())
        sensitivity = []
        for definition in policy['negative_controls'] + policy['positive_controls']:
            label, filename, old, new = (definition[k] for k in ('id', 'file', 'old', 'new'))
            positive = definition in policy['positive_controls']
            proof_rejects = not positive and definition['method'] is not None
            root = self.work/'mutants'/label
            shutil.copytree(self.snapshot, root)
            source = root/'src'/filename
            original = source.read_text()
            if original.count(old) != 1:
                raise RuntimeError('Mutation anchor is not unique: '+label)
            source.write_text(original.replace(old, new))
            if filename == 'StateKernel.java':
                check_surface(original, source.read_text())
            archived = self.path/'mutants'/label/'src'/filename
            archived.parent.mkdir(parents=True)
            shutil.copyfile(source, archived)
            check_edits(self.identity, inputs(root), ['src/'+filename])
            proof, text = self.proof(label+'-esc', root/'src/StateKernel.java', candidate_root=root,
                                    archived=archived)
            rejected = expected_rejection(proof, text, definition) if proof_rejects else False
            if rejected != proof_rejects or (not proof_rejects and not proof_ok(proof, text)):
                raise RuntimeError('Unexpected proof outcome: '+label)
            test, text = self.tests(label+'-test', root, archived=archived)
            if positive and (test['exit_code'] or test['failures'] or test['errors'] or test['skipped']):
                raise RuntimeError('Behavior-preserving control rejected: '+label)
            if not positive and (test['exit_code'] != 1 or test['failures'] == 0 or test['errors'] != 0):
                raise RuntimeError('Mutant not rejected by assertions in unchanged suite: '+label)
            # Confirm graders and semantic requirements remain byte-identical.
            check_edits(self.identity, inputs(root), ['src/'+filename])
            sensitivity.append(dict(id=label, file='src/'+filename, old=old, new=new,
                baseline_sha256=sha(self.snapshot/'src'/filename), mutant_sha256=sha(source),
                esc='rejected' if rejected else 'outside-core-passes',
                positive=positive, test='pass' if positive else 'assertion-rejection',
                expected=definition, tests=test['tests'], failures=test['failures']))
        write(self.path/'sensitivity.json', sensitivity)

    def finish(self, status, error=None, publish=True):
        self.path.mkdir(parents=True, exist_ok=True)
        self.result.update(status=status, error=error)
        write(self.path / 'outcome.json', self.result)
        if publish:
            write(HERE / 'data/latest.json', dict(run_id=self.id, status=status))
        seal(self.path)


def proof_ok(record, text):
    """Qualify the entire declared proof boundary, including scalar-only accessors."""
    if record['exit_code'] or re.search(r'warning:|verify:|not implemented|not supported|^\s*UNKNOWN\s*$|(?:status|result|answer)\s*(?:is|:|=)\s*unknown\b', text, re.I | re.M):
        return False
    methods = json.loads((HERE/'task-policy.json').read_text())['proof_methods']
    for method in methods:
        if not any('Completed proof of vek.StateKernel.'+method in line and 'no warnings' in line for line in text.splitlines()):
            return False
    return bool(re.search(r'Valid:\s+'+str(len(methods))+r'\b', text)) and all(
        re.search(key+r':\s+0\b', text) for key in ('Invalid', 'Infeasible', 'Timeout', 'Error', 'Skipped'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['format', 'proof', 'qualify', 'check-candidate'])
    parser.add_argument('candidate', nargs='?')
    args = parser.parse_args()
    action = args.action
    if action == 'check-candidate':
        if not args.candidate:
            raise ValueError('candidate directory required')
        candidate = Path(args.candidate)
        policy = json.loads((HERE/'task-policy.json').read_text())
        check_edits(inputs(HERE), inputs(candidate), policy['editable_candidates'])
        check_surface((HERE/'src/StateKernel.java').read_text(), (candidate/'src/StateKernel.java').read_text())
        print('Candidate edit/semantic boundary PASS; proof and behavior still required')
        return
    run = Run()
    try:
        run.begin()
        run.freeze()
        format_sources(run, working=action == 'format')
        run.identity = inputs(run.snapshot)
        write(run.path/'input-manifest.json', run.identity)
        if action == 'format':
            run.finish('FORMATTED')
            return
        run.toolchain()
        for name, feasible in [('esc', False), ('feasible', True)]:
            record, text = run.proof(name, feasible=feasible)
            if not proof_ok(record, text):
                raise RuntimeError('Unresolved proof diagnostics: ' + name)
        if action == 'qualify':
            test, text = run.tests('baseline-test')
            if test['exit_code'] or test['tests'] < 11 or test['failures'] or test['errors'] or test['skipped']:
                raise RuntimeError('Baseline behavioral checks failed or empty')
            run.controls()
            run.compatibility()
            run.finish('PASS', publish=False)
            from verify import verify_run
            verify_run(run.path, current=HERE, tool_roots=run.tool_roots, require_integrity=False)
            sealed = run.work/'sealed'/run.id
            shutil.copytree(run.path, sealed)
            record, _ = run.command('evidence-controls', [sys.executable, run.snapshot/'evidence_controls.py', sealed])
            if record['exit_code']:
                raise RuntimeError('Evidence integrity controls failed')
            run.finish('PASS', publish=False)
            verify_run(run.path, current=HERE, tool_roots=run.tool_roots)
            write(HERE/'data/latest.json', dict(run_id=run.id, status='PASS'))
        else:
            run.finish('PROOF_ONLY')
    except BaseException as exc:
        run.finish('FAILED', type(exc).__name__ + ': ' + str(exc))
        raise


if __name__ == '__main__':
    main()
