"""Preserve the accepted pre-pilot design bytes before revising the active contract."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import os

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('provenance', HERE.parent/'support/provenance.py')
provenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provenance)


def main():
    destination = HERE/'history/baseline-v1.zip'
    if destination.exists():
        raise SystemExit('Historical snapshot already exists; refusing to overwrite it.')
    receipt = json.loads((HERE/'data/design-validation.json').read_text())
    paths = sorted(set(receipt['hashes']) | {'README.md', 'independent-review.md', 'data/design-validation.json'})
    for name, digest in receipt['hashes'].items():
        provenance.require(provenance.sha(HERE/name) == digest, 'pre-archive drift: '+name)
    destination.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='baseline-archive-', dir=os.environ.get('EVOH_TMP_ROOT') or None) as temp:
        root = Path(temp)/'baseline-v1'
        for name in paths:
            target = root/name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE/name, target)
        digest = provenance.archive_run(root, destination)
    provenance.write(HERE/'history/catalog.json', {'schema_version': 1, 'archives': [{
        'protocol_id': 'baseline-v1', 'path': 'history/baseline-v1.zip', 'sha256': digest,
        'files': {name: provenance.sha(HERE/name) for name in paths},
        'scope': 'byte-preserving historical design; known B1-B9 findings remain, not a ready experiment'}]})


if __name__ == '__main__':
    main()
