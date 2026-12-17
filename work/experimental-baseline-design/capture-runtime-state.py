"""Capture documented read-only registries; never prompt a model or export authoring sessions."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlencode
from pilot_policy import PROTOCOL, SCHEMA_VERSION

HERE = Path(__file__).resolve().parent
SENSITIVE = ('apikey', 'api_key', 'authorization', 'password', 'secret', 'credential', 'headers')


def scrub(value, key=''):
    normalized = key.lower().replace('-', '_')
    if any(part in normalized for part in SENSITIVE) or normalized == 'body':
        return '<not archived>'
    if normalized in ('system', 'content', 'instructions') and isinstance(value, str):
        return {'sha256': hashlib.sha256(value.encode()).hexdigest(), 'bytes': len(value.encode()),
                'note': 'content identity only; not a claim of complete assembled request coverage'}
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    return value


def capture(directory, session=None, only=None, server=None, state_receipt=None):
    api = json.loads((HERE/'data/configuration-observation.json').read_text())['openapi']['value']
    routes = ['/api/info', '/api/location', '/api/config', '/api/agent', '/api/agent/build', '/api/model/default',
              '/api/skill', '/api/plugin', '/api/mcp', '/api/reference', '/api/debug/location',
              '/api/config/shell', '/api/experimental/session/stats']
    if session:
        routes.append(f'/api/experimental/session/{session}/instructions/entries')
    if only and only not in routes:
        raise ValueError('unknown capture route: '+only)
    results = []
    if state_receipt is not None:
        if not (server and session and state_receipt.get('server_url') == server
                and state_receipt.get('session_id') == session and state_receipt.get('baseline_sessions') == 0
                and state_receipt.get('database_identity') and state_receipt.get('server_pid')
                and state_receipt.get('verified_private') is True):
            raise ValueError('stats require matching launcher receipt for private server/fresh database/session')
        info_command = ['opencode', 'api', '--server', server, 'get', '/api/info']
        info_result = subprocess.run(info_command, cwd=directory, text=True, capture_output=True, timeout=40)
        info = json.loads(info_result.stdout) if info_result.returncode == 0 else {}
        if info.get('pid') != state_receipt['server_pid']:
            raise ValueError('private server PID differs from launcher receipt; do not collect stats')
        results.append({'route': '/api/info', 'argv': info_command, 'exit_code': 0, 'status': 'observed', 'value': scrub(info)})
    for route in routes:
        if only and route != only:
            continue
        if route == '/api/info' and state_receipt is not None:
            continue
        template = '/api/agent/{agentID}' if route == '/api/agent/build' else (
            '/api/experimental/session/{sessionID}/instructions/entries' if '/instructions/entries' in route else route)
        operation = api['paths'][template]['get']
        if route.endswith('/stats') and state_receipt is None:
            results.append({'route': route, 'status': 'omitted', 'reason': 'unrelated host statistics are not collected'})
            continue
        query = {}
        if any(p['name'] == 'location' for p in operation.get('parameters', [])):
            query['location[directory]'] = str(directory)
        if route.endswith('/stats'):
            query['tools'] = 'summary'  # Entire verified fresh store; no time-filter assumption.
        command = ['opencode', 'api']+(['--server', server] if server else [])+['get', route+('?' + urlencode(query) if query else '')]
        result = subprocess.run(command, cwd=directory, text=True, capture_output=True, timeout=40)
        entry = {'route': route, 'argv': command, 'exit_code': result.returncode}
        if result.returncode:
            entry.update(status='unavailable', diagnostic='CLI request failed',
                         diagnostic_sha256=hashlib.sha256(result.stderr.encode()).hexdigest())
            try:
                error = json.loads(result.stdout.splitlines()[0])
                entry['error_tag'] = error.get('_tag')
            except (json.JSONDecodeError, IndexError, AttributeError):
                pass
        else:
            try:
                value = scrub(json.loads(result.stdout))
                entry.update(status='observed', value=value)
                if isinstance(value, dict) and 'location' in value:
                    entry['location_matches_request'] = value['location'].get('directory') == str(directory)
            except json.JSONDecodeError:
                entry.update(status='unavailable', diagnostic='response was not JSON')
        results.append(entry)
    return {'schema_version': SCHEMA_VERSION, 'protocol_id': PROTOCOL,
        'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'location': str(directory), 'session_id': session, 'sandboxed': False,
        'scope': 'read-only registries; supplied launcher receipt is not independent proof of isolation or accounting completeness',
        'server': server, 'stats_scope': 'launcher-attested fresh episode store; reconcile helper coverage' if state_receipt else 'omitted-host',
        'instruction_entries': 'not queried: no fresh solver session' if not session else 'API-managed entries only',
        'routes': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--session', help='fresh solver session only; never supply an authoring session')
    parser.add_argument('--output', type=Path, required=True, help='new receipt path; existing evidence is never overwritten')
    parser.add_argument('--only', help='capture one listed route without repeating unrelated discovery')
    parser.add_argument('--server', help='explicit private episode server, using normal OpenCode API authentication')
    parser.add_argument('--state-receipt', type=Path, help='launcher-produced fresh database/private service receipt')
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir():
        raise SystemExit('output must be a new path in an existing evidence directory')
    state_receipt = json.loads(args.state_receipt.read_text()) if args.state_receipt else None
    if args.directory:
        observation = capture(args.directory.resolve(), args.session, args.only, args.server, state_receipt)
    else:
        scratch = Path(os.environ.get('EVOH_TMP_ROOT') or tempfile.gettempdir()).expanduser()
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='pilot-registry-', dir=scratch) as directory:
            observation = capture(Path(directory), args.session, args.only, args.server, state_receipt)
    args.output.write_text(json.dumps(observation, indent=2)+'\n')
