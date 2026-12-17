"""Preserve pilot-v1 history, explicitly redacting unrelated host aggregate statistics."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import os

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('provenance', HERE.parent/'support/provenance.py')
provenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provenance)


def redact_host_stats(value):
    value = copy.deepcopy(value)
    changed = False
    for route in value.get('routes', []):
        path = route.get('route') or route.get('argv', ['', '', '', ''])[3].split('?')[0]
        if path == '/api/experimental/session/stats' and 'value' in route:
            data = route['value'].get('data', route['value'])
            route['value'] = {'omitted': 'unrelated host aggregate telemetry',
                              'field_types': {k: type(v).__name__ for k, v in data.items()}}
            route['measurement_eligible'] = False
            changed = True
    return value, changed


def main():
    destination = HERE/'history/pilot-v1-redacted.zip'
    if destination.exists():
        raise SystemExit('Historical snapshot exists; refusing overwrite.')
    receipt = json.loads((HERE/'data/design-validation.json').read_text())
    paths = sorted(set(receipt['hashes']) | {'README.md', 'independent-review.md',
        'pilot-independent-review.md', 'data/design-validation.json'})
    for name, digest in receipt['hashes'].items():
        provenance.require(provenance.sha(HERE/name) == digest, 'pre-archive drift: '+name)
    transformed, files = {}, {}
    with tempfile.TemporaryDirectory(prefix='pilot-history-', dir=os.environ.get('EVOH_TMP_ROOT') or None) as temp:
        root = Path(temp)/'pilot-v1'
        for name in paths:
            raw = (HERE/name).read_bytes()
            payload = raw
            if name.startswith('data/pilot-runtime-observation') and name.endswith('.json'):
                value, changed = redact_host_stats(json.loads(raw))
                if changed:
                    payload = (json.dumps(value, indent=2)+'\n').encode()
                    transformed[name] = {'original_sha256': provenance.sha(HERE/name),
                        'reason': 'remove unrelated host telemetry; preserve response shape and binding diagnostics'}
            target = root/name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            files[name] = provenance.sha(target)
        digest = provenance.archive_run(root, destination)
        # Intentionally version the active discovery records too, before they can be committed.
        for name in transformed:
            (HERE/name).write_bytes((root/name).read_bytes())
    catalog = json.loads((HERE/'history/catalog.json').read_text())
    catalog['archives'].append({'protocol_id': 'pilot-v1', 'root': 'pilot-v1',
        'path': 'history/pilot-v1-redacted.zip', 'sha256': digest, 'files': files,
        'transformations': transformed,
        'scope': 'historical design with explicit telemetry redaction; archived old receipt identifies pre-redaction bytes, catalog identifies retained bytes'})
    provenance.write(HERE/'history/catalog.json', catalog)


if __name__ == '__main__':
    main()
