"""Qualification constants and the existing shared evidence substrate."""
import importlib.util
import datetime
import json
import os
import re
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = HERE/'data'
sys.path.insert(0, str(ROOT/'work/support'))
from java_tools import jdk_home

PRIVATE = Path(os.environ.get('EVOH_TMP_ROOT') or tempfile.gettempdir()).expanduser().resolve()/'evoh-runtime-qualification'
# Import-safe even without Java; actual work requires the discovered/configured JDK to exist.
JAVA = jdk_home(21)
CACHE = ROOT/'.opencode/tooling/domain-selection/revision2/m2-answer-free'
MAVEN_PARENT = ROOT/'.opencode/tooling/domain-selection/revision2/maven-home-answer-free'
SOLVERS = ['github-copilot/gpt-6-luna#medium', 'github-copilot/gpt-6.1-sol#high']
JUDGES = ['github-copilot/kimi-k3#max', 'github-copilot/claude-opus-5.5#xhigh', 'github-copilot/gpt-6.1-sol#high']
spec = importlib.util.spec_from_file_location('shared_provenance', ROOT/'work/support/provenance.py')
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)
sys.path.insert(0, str(ROOT/'work/initial-domain-selection'))
sys.path.insert(0, str(ROOT/'work/experimental-baseline-design'))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    evidence.write(path, redact(value))


def redact(value, key=''):
    if key.lower().replace('-', '_') in ['apikey', 'api_key', 'access', 'refresh', 'authorization', 'password', 'headers', 'client_secret']:
        return '<redacted>'
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    if isinstance(value, str):
        value = re.sub(r'(server password )\S+', r'\1<redacted>', value)
        value = re.sub(r'Bearer\s+[A-Za-z0-9._~+/-]+=*', 'Bearer <redacted>', value)
        value = re.sub(r'\bgh[opusr]_[A-Za-z0-9_]+', '<redacted-github-token>', value)
    return value


def load(path):
    return json.loads(Path(path).read_text())


def maven_install():
    candidates = list(MAVEN_PARENT.glob('wrapper/dists/apache-maven-3.9.11/*/bin/mvn'))
    evidence.require(len(candidates) == 1, 'expected one audited Maven installation')
    return candidates[0].parent.parent


def check_allowance(budget, kind, used, today):
    evidence.require(budget.get('operator_confirmation') and budget['date'] == today, 'dated operator allowance is not current')
    limit = budget.get('solver_episode_limit', 6) if kind == 'solver' else budget.get('judge_assessment_limit', 18)
    evidence.require(type(limit) is int and 0 <= used < limit, 'confirmed batch allowance already consumed')


def assert_current_allowance(kind):
    pattern = 'runs/*/outcome.json' if kind == 'solver' else 'judging/results/*/*/outcome.json'
    used = len(list(DATA.glob(pattern)))
    check_allowance(load(DATA/'budget-attestation.json'), kind, used,
                    datetime.datetime.now(datetime.timezone.utc).date().isoformat())


def tree(folder):
    folder = Path(folder)
    result = {}
    for path in sorted(folder.rglob('*')):
        evidence.require(not path.is_symlink(), 'symlink in candidate/source inventory: '+str(path))
        if path.is_file() and not any(p in ['target', '__pycache__', '.git', 'out'] for p in path.relative_to(folder).parts):
            result[path.relative_to(folder).as_posix()] = evidence.sha(path)
    return result
