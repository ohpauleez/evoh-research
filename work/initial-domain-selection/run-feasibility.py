#!/usr/bin/env python3
"""Bounded serial build/smoke runner with durable command evidence."""
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / 'work/initial-domain-selection/data'
TOOLING = ROOT / '.opencode/tooling/domain-selection'


def run(name, command, cwd, timeout=900, overrides=None):
    log = DATA / 'logs' / f'{name}.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, MAVEN_OPTS='-Xmx4g', JAVA_TOOL_OPTIONS='-Xmx4g',
               MAVEN_USER_HOME=str(TOOLING / 'maven-home'))
    env.update(overrides or {})
    row = {'id': name, 'command': command, 'cwd': str(Path(cwd).relative_to(ROOT)),
           'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
           'timeout_seconds': timeout, 'environment_overrides': {
               key: env[key] for key in ('MAVEN_OPTS', 'JAVA_TOOL_OPTIONS', 'MAVEN_USER_HOME')},
           'log': str(log.relative_to(ROOT))}
    start = time.monotonic()
    with log.open('w') as output:
        try:
            proc = subprocess.Popen(['/usr/bin/time', '-v', *command], cwd=cwd, env=env,
                                    stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                row['exit_code'] = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                row.update(exit_code=124, error=f'Timeout after {timeout} seconds')
        except OSError as error:
            row.update(exit_code=None, error=str(error))
            output.write(str(error))
    row['elapsed_seconds'] = round(time.monotonic() - start, 3)
    import re
    match = re.search(r'Maximum resident set size \(kbytes\): (\d+)', log.read_text())
    row['peak_rss_kib'] = int(match[1]) if match else None
    (DATA / 'logs' / f'{name}.json').write_text(json.dumps(row, indent=2) + '\n')
    print(json.dumps(row), flush=True)
    print(log.read_text()[-5000:], flush=True)
    return row


def builds():
    rows = []
    cache = '-Dmaven.repo.local=' + str(TOOLING / 'm2')
    specs = [('gson', '2bc8b5ea5b4a229e07f7823325434c91219633ac',
              ['mvn', '-B', '-ntp', cache, '-pl', 'gson', '-am', 'clean', 'test',
               '-Dtest=JsonWriterTest', '-Dsurefire.failIfNoSpecifiedTests=false']),
             ('jackson-core', '65af7eac00362fbf0ef400b6017f88e85e62afd2',
              ['./mvnw', '-B', '-ntp', cache, 'clean', 'test', '-Dtest=Base64VariantTest'])]
    for slug, commit, command in specs:
        worktree = TOOLING / slug
        if not worktree.exists():
            worktree.parent.mkdir(parents=True, exist_ok=True)
            rows.append(run(slug + '-worktree', ['git', 'worktree', 'add', '--detach',
                       str(worktree), commit], ROOT / 'references/projects' / slug, 60))
        rows.append(run(slug + '-baseline', command, worktree))
    (DATA / 'build-results.json').write_text(json.dumps(rows, indent=2) + '\n')


def smoke():
    output = TOOLING / 'smoke-classes'
    output.mkdir(parents=True, exist_ok=True)
    sources = [str(DATA / 'smoke' / name) for name in ('PilotKernels.java', 'PilotSmoke.java')]
    rows = [run('kernels-compile', ['javac', '-Xlint:all', '-Werror', '-d', str(output), *sources],
                ROOT, 300, {'JAVA_TOOL_OPTIONS': '-Xmx2g'})]
    if rows[0]['exit_code'] == 0:
        rows.append(run('kernels-check', ['java', '-ea', '-Xmx2g', '-cp', str(output),
                    'evoh.pilot.PilotSmoke'], ROOT, 300, {'JAVA_TOOL_OPTIONS': '-Xmx2g'}))
        recording = TOOLING / 'pilot-driver.jfr'
        rows.append(run('kernels-driver', ['java', '-ea', '-Xmx2g',
                    '-XX:StartFlightRecording=filename=' + str(recording) + ',settings=profile,dumponexit=true',
                    '-cp', str(output), 'evoh.pilot.PilotSmoke', 'driver'], ROOT, 300,
                    {'JAVA_TOOL_OPTIONS': '-Xmx2g'}))
        if recording.exists():
            rows.append(run('jfr-summary', ['jfr', 'summary', str(recording)], ROOT, 60))
            import hashlib
            (DATA / 'jfr-recording.json').write_text(json.dumps({
                'path': str(recording.relative_to(ROOT)), 'bytes': recording.stat().st_size,
                'sha256': hashlib.sha256(recording.read_bytes()).hexdigest(),
                'scope': 'availability/driver observation, not an identified optimization hotspot'
            }, indent=2) + '\n')
    (DATA / 'smoke-results.json').write_text(json.dumps(rows, indent=2) + '\n')


def task_smoke():
    worktree = TOOLING / 'gson'
    fixture = str(DATA / 'fixtures/G01.patch')
    rows = [run('G01-apply', ['git', 'apply', fixture], worktree, 60)]
    if rows[0]['exit_code'] != 0:
        raise SystemExit('fixture application failed')
    try:
        rows.append(run('G01-visible-check', ['mvn', '-B', '-ntp',
                    '-Dmaven.repo.local=' + str(TOOLING / 'm2'), '-pl', 'gson', '-am', 'test',
                    '-Dtest=JsonWriterTest', '-Dsurefire.failIfNoSpecifiedTests=false'], worktree))
    finally:
        rows.append(run('G01-restore', ['git', 'apply', '-R', fixture], worktree, 60))
    (DATA / 'task-smoke-results.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    if sys.argv[1:] == ['builds']:
        builds()
    elif sys.argv[1:] == ['smoke']:
        smoke()
    elif sys.argv[1:] == ['task-smoke']:
        task_smoke()
    else:
        raise SystemExit('usage: run-feasibility.py builds|smoke|task-smoke')
