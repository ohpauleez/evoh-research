#!/usr/bin/env python3
"""Package superseded runs without deleting originals or rewriting their evidence bytes."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'support'))
from provenance import archive_run, unpack_run, sha, write, require
import tempfile
import os


def main():
    latest = json.loads((HERE/'data/latest.json').read_text())
    require(latest['status'] == 'PASS', 'archive only after a successful current qualification')
    destination = HERE/'data/archives'
    destination.mkdir(exist_ok=True)
    catalog = []
    for run in sorted((HERE/'data/runs').iterdir()):
        if not run.is_dir() or run.name == latest['run_id']:
            continue
        archive = destination/(run.name+'.zip')
        if not archive.exists():
            archive_run(run, archive)
        with tempfile.TemporaryDirectory(prefix='vek-archive-', dir=os.environ.get('EVOH_TMP_ROOT') or None) as directory:
            unpacked = unpack_run(archive, directory)
            original = {str(p.relative_to(run)): sha(p) for p in run.rglob('*') if p.is_file()}
            copied = {str(p.relative_to(unpacked)): sha(p) for p in unpacked.rglob('*') if p.is_file()}
            require(original == copied, 'archive does not match retained raw run')
        outcome = json.loads((run/'outcome.json').read_text())
        catalog.append(dict(run_id=run.name, archive=str(archive.relative_to(HERE)), sha256=sha(archive),
                            original_status=outcome['status'], files=len(original),
                            note='Historical observation; PASS does not imply current-source equivalence'))
    write(destination/'catalog.json', catalog)
    (HERE/'.gitignore').write_text('/__pycache__/\n# Raw history remains local; immutable archives are versioned.\n/data/runs/*/\n!/data/runs/'+latest['run_id']+'/\n')
    print(json.dumps(dict(archives=len(catalog), current_run=latest['run_id'])))


if __name__ == '__main__':
    main()
