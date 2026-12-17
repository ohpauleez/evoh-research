"""Bounded commands and source-only exports for revision-2 experiments."""
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'work/initial-domain-selection'
DATA = WORK / 'data/revision2'
TOOLS = ROOT / '.opencode/tooling/domain-selection'
CACHE = TOOLS / 'm2'
sys.path.insert(0, str(ROOT/'work/support'))
from java_tools import jdk_home

JAVA = jdk_home(21)
PINS = {'gson': '2bc8b5ea5b4a229e07f7823325434c91219633ac',
        'jackson-core': '65af7eac00362fbf0ef400b6017f88e85e62afd2'}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')


def run(name, command, cwd=ROOT, timeout=900, offline=False, extra_env=None):
    log = DATA / 'logs' / (name + '.txt')
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, JAVA_HOME=str(JAVA), MAVEN_OPTS='-Xmx4g', JAVA_TOOL_OPTIONS='-Xmx4g',
               MAVEN_USER_HOME=str(TOOLS / 'maven-home'),
               PATH=str(JAVA / 'bin') + ':' + os.environ['PATH'])
    env.update(extra_env or {})
    actual = ['bwrap', '--unshare-net', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc',
              '--tmpfs', '/tmp', '--bind', str(cwd), str(cwd), '--bind', str(TOOLS), str(TOOLS),
              '--chdir', str(cwd), *command] if offline else command
    start = time.monotonic()
    row = {'id': name, 'command': command, 'actual_command': actual, 'cwd': str(cwd),
           'jdk': str(JAVA), 'network_disabled': offline, 'timeout_seconds': timeout,
           'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
           'log': str(log.relative_to(ROOT))}
    with log.open('w') as output:
        p = subprocess.Popen(['/usr/bin/time', '-v', *actual], cwd=cwd, env=env,
                             stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            row['exit_code'] = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            row['exit_code'] = 124
    row['seconds'] = round(time.monotonic() - start, 3)
    text = log.read_text()
    row['test_summaries'] = re.findall(r'Tests run: .*', text)
    row['failing_tests'] = sorted(set(re.findall(r'\[ERROR\]\s+([^\s]+(?:Test|test)[^\s]*)', text)))
    if row['exit_code'] == 0:
        row['stage'] = 'passed'
    elif 'DefinitelyNotARealOption' in text and 'Unrecognized VM option' in text:
        row['stage'] = 'expected-jvm-startup-fault'
    elif 'Tests run:' in text and ('There are test failures' in text or '<<< FAILURE!' in text):
        row['stage'] = 'test-failure'
    elif 'offline' in text.lower() and ('not been downloaded' in text or 'Cannot access' in text):
        row['stage'] = 'dependency-failure'
    else:
        row['stage'] = 'other-failure'
    write_json(DATA / 'logs' / (name + '.json'), row)
    print(name, row['exit_code'], row['stage'], row['seconds'], flush=True)
    if row['stage'] in ('dependency-failure', 'other-failure'):
        print(text[-3000:], flush=True)
    return row


def export(repo, name, commit=None):
    dest = TOOLS / 'revision2' / name
    if dest.exists():
        raise RuntimeError('Refusing to reuse nonempty source export: ' + str(dest))
    dest.mkdir(parents=True)
    archive = dest.parent / (name + '.tar')
    with archive.open('wb') as output:
        subprocess.run(['git', '-C', str(ROOT / 'references/projects' / repo), 'archive',
                        commit or PINS[repo]], stdout=output, check=True)
    with tarfile.open(archive) as source:
        source.extractall(dest, filter='data')
    return dest


def maven(repo, selector=None, offline=True, clean=False):
    command = ['mvn' if repo == 'gson' else './mvnw', '-B', '-ntp']
    if offline:
        command.append('-o')
    command.append('-Dmaven.repo.local=' + str(CACHE))
    if repo == 'gson':
        command.extend(['-pl', 'gson', '-am'])
    if clean:
        command.append('clean')
    command.append('test')
    if selector:
        command.extend(['-Dtest=' + selector, '-Dsurefire.failIfNoSpecifiedTests=false'])
    return command
