"""Read-only discovery. No provider prompts, solver sessions or configuration writes."""
import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DATA = HERE / 'data'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')


def command(argv):
    result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=45)
    return {'argv': argv, 'exit_code': result.returncode,
            'stdout': result.stdout, 'stderr': result.stderr}


def redact(value, key=''):
    # Discovery output is kept private until this recursive filter has run.
    if any(s in key.lower() for s in ('apikey', 'api_key', 'authorization', 'password', 'secret', 'credential', 'header')):
        return '<redacted>'
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    return value


def main():
    DATA.mkdir(exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    paths = ['project.md', 'concept.md', '.opencode/steering/lfm.md',
             'docs/lit-survey-and-experimental-review.md', 'work/support/README.md',
             'work/support/provenance.py', 'references/papers/dr-tulu2-2026-12-01/README.md',
             'plan_review.md']
    groups = {
        'work/research-hypothesis-map': ['README.md', 'hypothesis-map.md', 'evolutionary-harness-review.md', 'sources.md'],
        'work/initial-domain-selection': ['README.md', 'selection.md', 'task-streams.md', 'evaluation-boundaries.md',
            'data/task-manifest.json', 'data/optimization-manifest.json', 'data/revision2/historical-hard-pool.json',
            'data/revision2/isolation-audit.json', 'data/revision2/validation.json'],
        'work/verified-event-kernel-feasibility': ['case.md'],
        'work/verified-event-kernel-stateful-calibration': ['README.md', 'semantics.md', 'task-design.md',
            'task-policy.json', 'report.md', 'cleanup-independent-review.md']}
    for base, names in groups.items():
        paths.extend(f'{base}/{name}' for name in names)
    entries = [{'path': p, 'sha256': sha(ROOT/p), 'locator': 'current dated handoff; historical passages retain their dates',
                'mutable_during_closeout': p == 'project.md'} for p in paths]
    commands = [command(a) for a in [
        ['git', 'rev-parse', 'HEAD'], ['git', 'status', '--short'], ['git', 'submodule', 'status'],
        ['opencode', '--version'], ['opencode', '--help'], ['opencode', 'run', '--help'],
        ['opencode', 'api', '--help'], ['opencode', 'debug', 'config', '--help'],
        ['opencode', 'service', 'status']]]
    write(DATA/'discovery-commands.json', {'observed_at': now, 'commands': commands,
        'prior_failure': {'operation': 'search uv tool interpreters for jsonschema',
            'error': "FileNotFoundError: [Errno 2] No such file or directory: '/home/paul/.local/share/uv/tools/asta-autodiscovery/bin/python'",
            'resolution': 'skip broken symlink; both live tool interpreters lacked jsonschema'},
        'interruption': 'User reported server restart during discovery; recipes rebound to subsequently observed server.'})
    config = {}
    for label, argv in [('sources', ['opencode', 'debug', 'config']),
                         ('effective', ['opencode', 'api', 'get', '/api/config']),
                         ('server', ['opencode', 'api', 'get', '/api/info']),
                         ('openapi', ['opencode', 'api', 'get', '/openapi.json'])]:
        result = command(argv)
        if result['exit_code'] == 0:
            try:
                config[label] = {'status': 'observed', 'argv': argv, 'value': redact(json.loads(result['stdout']))}
            except json.JSONDecodeError:
                config[label] = {'status': 'unavailable', 'argv': argv, 'reason': 'non-JSON response'}
        else:
            config[label] = {'status': 'unavailable', 'argv': argv, 'exit_code': result['exit_code'],
                             'diagnostic': redact(result['stderr'])}
    write(DATA/'configuration-observation.json', config)
    files = []
    for base in [ROOT/'.opencode/agents', ROOT/'.opencode/commands', ROOT/'.opencode/skills',
                 ROOT/'.opencode/steering', Path.home()/'.config/opencode/agents',
                 Path.home()/'.config/opencode/skills', Path.home()/'.config/opencode/commands']:
        if base.exists():
            for path in sorted(base.rglob('*')):
                if path.is_file() and path.suffix in ('.md', '.json', '.jsonc'):
                    files.append({'path': str(path), 'sha256': sha(path)})
    plugin = ROOT/'.opencode/opt/asta-plugins/integrations/opencode/package.json'
    write(DATA/'artifact-inventory.json', {'files': files,
        'asta_plugin': {'path': str(plugin.relative_to(ROOT)), 'sha256': sha(plugin),
                        'version': json.loads(plugin.read_text())['version']}})
    archive = ROOT/'references/papers/opencode-baseline-design'
    docs = []
    for topic in ['config', 'api', 'cli']:
        url = f'https://opencode.ai/v2/docs/{topic}'
        try:
            with urllib.request.urlopen(url, timeout=45) as response:
                body = response.read()
                archive.mkdir(parents=True, exist_ok=True)
                path = archive/f'{topic}.html'
                path.write_bytes(body)
                docs.append({'url': url, 'resolved_url': response.url, 'path': str(path.relative_to(ROOT)),
                             'sha256': sha(path), 'accessed_at': now})
        except Exception as error:
            docs.append({'url': url, 'error': repr(error), 'accessed_at': now})
    write(DATA/'input-register.json', {'schema_version': 1, 'observed_at': now,
        'head': commands[0]['stdout'].strip(), 'inputs': entries, 'documentation': docs,
        'scope': 'source inspection/design evidence, not reproduced literature or runtime qualification'})


if __name__ == '__main__':
    main()
