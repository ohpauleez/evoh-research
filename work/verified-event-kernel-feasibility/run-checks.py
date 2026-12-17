#!/usr/bin/env python3
"""Bounded reproducible VEK checks; no dependency on system OpenJML configuration."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOOLS = ROOT / '.opencode/tooling/vek'
DATA = HERE / 'data'
sys.path.insert(0, str(ROOT/'work/support'))
from java_tools import jdk_home, validate_jdk

JAVA = jdk_home(21)
JAVA25 = jdk_home(25, env_vars=('JAVA25_HOME',))
JML = Path(os.environ.get('OPENJML_HOME', str(TOOLS / 'openjml')))
URL = 'https://github.com/OpenJML/OpenJML/releases/download/21.0.29/openjml-ubuntu-24.04-21.0.29.zip'
SHA = '4fd633e1f555399e47bad8bbbe5ee1f4ae682dab74511ae9e4d7f0a10eeb914b'


def digest(path):
    """Hash a regular file."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(name, argv, timeout=300, heap='2g', cwd=HERE):
    """Archive actual argv, diagnostics and timing, including failures."""
    validate_jdk(JAVA, 21)
    (DATA / 'logs').mkdir(parents=True, exist_ok=True)
    base = name
    attempt = 1
    while (DATA/'logs'/(name+'.json')).exists():
        attempt += 1
        name = base+'-attempt'+str(attempt)
    env = dict(os.environ, JAVA_HOME=str(JAVA), JAVA_TOOL_OPTIONS='-Xmx' + heap)
    start = time.monotonic()
    command = [str(x) for x in argv]
    log = DATA / 'logs' / (name + '.txt')
    actual = ['/usr/bin/time', '-v', *command]
    try:
        with log.open('w') as stream:
            proc = subprocess.Popen(actual, cwd=cwd, env=env, stdout=stream,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                code = 124
    except OSError as exc:
        log.write_text(str(exc))
        code = 127
    record = dict(id=base, attempt=attempt, argv=command, actual_argv=actual, cwd=str(cwd),
                  java_home=str(JAVA), heap=heap, timeout_seconds=timeout,
                  exit_code=code, seconds=round(time.monotonic()-start, 3),
                  log=str(log.relative_to(ROOT)), log_sha256=digest(log),
                  sources={str(p.relative_to(HERE)): digest(p) for p in
                           sorted((DATA / 'src').glob('*.java'))})
    (DATA / 'logs' / (name + '.json')).write_text(json.dumps(record, indent=2)+'\n')
    print(name, code, record['seconds'], flush=True)
    return record


def setup():
    """Fetch and checksum the public release before extraction."""
    validate_jdk(JAVA, 21)
    TOOLS.mkdir(parents=True, exist_ok=True)
    archive = TOOLS / 'openjml.zip'
    if not archive.exists():
        urllib.request.urlretrieve(URL, archive)
    if digest(archive) != SHA:
        raise RuntimeError('OpenJML archive checksum mismatch')
    if not (JML / 'openjml').exists():
        JML.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as source:
            for entry in source.infolist():
                source.extract(entry, JML)
                mode = entry.external_attr >> 16
                if mode:
                    (JML / entry.filename).chmod(mode)
    solvers = sorted(JML.glob('Solvers*/z3-*'))
    solvers = [p for p in solvers if p.is_file() and os.access(p, os.X_OK)]
    solver = Path(os.environ['OPENJML_Z3']) if 'OPENJML_Z3' in os.environ else solvers[-1]
    records = [run('java-version', [JAVA/'bin/java', '-version']),
               run('javac-version', [JAVA/'bin/javac', '-version']),
               run('openjml-version', [JML/'openjml', '--version']),
               run('solver-version', [solver, '-version']),
               run('embedded-java-version', [JML/'jdk/bin/java', '-version'])]
    info = dict(url=URL, archive_sha256=digest(archive), openjml_home=str(JML),
                java_home=str(JAVA), solver=str(solver), solver_sha256=digest(solver),
                code_math='safe', spec_math='bigint', records=records,
                environment={key: os.uname()[i] for key, i in [('os', 0), ('release', 2), ('arch', 4)]},
                compiler_sha256=digest(JAVA/'bin/javac'),
                verifier_launcher_sha256=digest(JML/'openjml'),
                bundled_specs_sha256={str(p.relative_to(JML)): digest(p)
                                      for p in sorted((JML/'specs').rglob('*')) if p.is_file()},
                trusted_external_callees=[],
                proof_boundary='ArrayCore constructor, first and remove only; scheduler API is tested-only')
    (DATA/'toolchain.json').write_text(json.dumps(info, indent=2)+'\n')
    if any(r['exit_code'] for r in records):
        raise RuntimeError('Tool version probe failed; inspect archived logs')


def proof(name, source=None, extra=()):
    """Run the fixed arithmetic/solver proof command."""
    info = json.loads((DATA/'toolchain.json').read_text())
    return run(name, [JML/'openjml', '--esc', '--progress', '--code-math=safe',
                     '--spec-math=bigint', '--prover=z3', '--exec='+info['solver'],
                     '--timeout=60', *extra, source or DATA/'src/ArrayCore.java'])


def compatibility_commands(out, sources):
    """Use the selected major-25 installation for both compatibility executables."""
    java25 = validate_jdk(JAVA25, 25)
    return [('javac25', [java25/'bin/javac', '-Xlint:all', '-Werror', '-d', out, *sources]),
            ('java25', [java25/'bin/java', '-ea', '-cp', out, 'vek.Smoke'])]


def main():
    """Dispatch one phase; never equate a failed check with proof success."""
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['setup', 'format', 'probes', 'check', 'esc', 'feasible', 'test', 'controls', 'compatibility'])
    action = parser.parse_args().action
    validate_jdk(JAVA, 21)
    if action == 'setup':
        setup()
        return
    records = []
    if action == 'probes':
        records.append(proof('language-probe', DATA/'probes/LanguageProbe.java'))
        out = TOOLS/'rac-classes'
        out.mkdir(parents=True, exist_ok=True)
        records.append(run('rac-compile', [JML/'openjml', '--rac', '--show-not-executable',
            '--show-not-implemented', '-d', out, DATA/'src/ArrayCore.java', DATA/'controls/BehaviorControl.java']))
        if records[-1]['exit_code'] == 0:
            for kind in ('ordering', 'preservation'):
                records.append(run('rac-'+kind, [JML/'openjml-java', '-ea', '-cp', str(out)+':'+str(JML/'jmlruntime.jar'), 'vek.BehaviorControl', kind]))
    if action == 'format':
        jar = TOOLS/'google-java-format-1.25.2.jar'
        if not jar.exists():
            urllib.request.urlretrieve('https://repo.maven.apache.org/maven2/com/google/googlejavaformat/google-java-format/1.25.2/google-java-format-1.25.2-all-deps.jar', jar)
        sources = list((DATA/'src').glob('*.java')) + list((DATA/'test').glob('*.java')) + list((DATA/'controls').glob('*.java'))
        def annotations():
            return {str(p.relative_to(HERE)): [re.sub(r'\s+', '', a) for a in re.findall(r'/\*@.*?@\*/', p.read_text(), re.S)] for p in sources}
        before = annotations()
        records.append(run('format', [JAVA/'bin/java', '-jar', jar, '--replace', *sources]))
        after = annotations()
        (DATA/'format.json').write_text(json.dumps(dict(tool_sha256=digest(jar), annotations_before=before, annotations_after=after, preserved=before==after), indent=2)+'\n')
        if before != after:
            raise RuntimeError('Formatter changed active JML')
    if action in ('check', 'esc'):
        records.append(proof('esc'))
    if action in ('check', 'feasible'):
        records.append(proof('feasible', extra=['--check-feasibility=all']))
    if action in ('check', 'test'):
        records.append(run('maven-test', ['mvn', '-B', '-ntp', '-Dmaven.repo.local='+str(TOOLS/'m2'), 'test'], 900, '4g'))
    if action in ('check', 'compatibility'):
        out = TOOLS/'jdk25-classes'
        out.mkdir(parents=True, exist_ok=True)
        sources = list((DATA/'src').glob('*.java'))
        for name, command in compatibility_commands(out, sources):
            records.append(run(name, command))
    if action in ('check', 'controls'):
        records += controls()
    (DATA/(action+'-results.json')).write_text(json.dumps(records, indent=2)+'\n')
    if any(r['exit_code'] for r in records if not r.get('expected_failure')):
        raise SystemExit(1)


def controls():
    """Keep code-mutant contracts unchanged, and require semantic diagnostic evidence."""
    records = []
    original = (DATA/'src/ArrayCore.java').read_text()
    mutants = {
        'ordering': ("due[i] < due[best]", "due[i] > due[best]"),
        'preservation': ('pending[slot] = false;', 'pending[slot] = false;\n        if (pending.length > 1) pending[(slot + 1) % pending.length] = false;'),
    }
    for label, (old, new) in mutants.items():
        directory = TOOLS/'controls'/label
        directory.mkdir(parents=True, exist_ok=True)
        source = directory/'ArrayCore.java'
        source.write_text(original.replace(old, new))
        (DATA/'controls').mkdir(exist_ok=True)
        (DATA/'controls'/(label+'.json')).write_text(json.dumps(dict(old=old, new=new,
            baseline_sha256=digest(DATA/'src/ArrayCore.java'), mutant_sha256=digest(source)), indent=2)+'\n')
        record = proof('control-'+label, source)
        text = (ROOT/record['log']).read_text()
        record['expected_failure'] = record['exit_code'] == 6 and 'verify:' in text
        records.append(record)
        if not record['expected_failure']:
            raise RuntimeError('No semantic proof rejection for '+label)
        out = directory/'classes'
        out.mkdir(exist_ok=True)
        records.append(run('control-'+label+'-compile', [JAVA/'bin/javac', '-d', out, source, DATA/'controls/BehaviorControl.java']))
        result = run('control-'+label+'-behavior', [JAVA/'bin/java', '-cp', out, 'vek.BehaviorControl', label])
        result['expected_failure'] = result['exit_code'] == 1 and 'AssertionError: '+label in (ROOT/result['log']).read_text()
        records.append(result)
        if not result['expected_failure']:
            raise RuntimeError('No behavioral rejection for '+label)
    source = DATA/'controls/Inconsistent.java'
    result = proof('control-inconsistent', source, ['--check-feasibility=all'])
    text = (ROOT/result['log']).read_text()
    result['expected_failure'] = bool(re.search(r'infeasible|Infeasible', text)) and result['exit_code'] == 6
    records.append(result)
    if not result['expected_failure']:
        raise RuntimeError('Feasibility control was not rejected')
    return records


if __name__ == '__main__':
    main()
