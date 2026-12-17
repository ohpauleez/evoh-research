"""Qualification constants and the existing shared evidence substrate."""
import importlib.util
import json
import re
from pathlib import Path
import sys
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = HERE / 'data'
PRIVATE = Path(str(Path(__import__('os').environ.get('EVOH_TMP_ROOT') or __import__('tempfile').gettempdir()) / 'evoh-runtime-qualification'))
JAVA = Path('/usr/lib/jvm/java-21-openjdk-amd64')
CACHE = ROOT / '.opencode/tooling/domain-selection/revision2/m2-answer-free'
MAVEN_PARENT = ROOT / '.opencode/tooling/domain-selection/revision2/maven-home-answer-free'
SOLVERS = ['github-copilot/gpt-6-luna#medium', 'github-copilot/gpt-6.1-sol#high']
JUDGES = ['github-copilot/kimi-k3#max', 'github-copilot/claude-opus-5.5#xhigh', 'github-copilot/gpt-6.1-sol#high']
spec = importlib.util.spec_from_file_location('shared_provenance', ROOT / 'work/support/provenance.py')
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)
sys.path.insert(0, str(ROOT / 'work/initial-domain-selection'))
sys.path.insert(0, str(ROOT / 'work/experimental-baseline-design'))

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
        value = re.sub('(server password )\\S+', '\\1<redacted>', value)
        value = re.sub('Bearer\\s+[A-Za-z0-9._~+/-]+=*', 'Bearer <redacted>', value)
        value = re.sub('\\bgh[opusr]_[A-Za-z0-9_]+', '<redacted-github-token>', value)
    return value

def load(path):
    return json.loads(Path(path).read_text())

def maven_install():
    candidates = list(MAVEN_PARENT.glob('wrapper/dists/apache-maven-3.9.11/*/bin/mvn'))
    evidence.require(len(candidates) == 1, 'expected one audited Maven installation')
    return candidates[0].parent.parent

def tree(folder):
    folder = Path(folder)
    result = {}
    for path in sorted(folder.rglob('*')):
        evidence.require(not path.is_symlink(), 'symlink in candidate/source inventory: ' + str(path))
        if path.is_file() and (not any((p in ['target', '__pycache__', '.git', 'out'] for p in path.relative_to(folder).parts))):
            result[path.relative_to(folder).as_posix()] = evidence.sha(path)
    return result
