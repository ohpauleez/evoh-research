#!/usr/bin/env python3
"""Check S66 archive identities and authored-document traceability without network access."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    manifest = json.loads((HERE/'manifest.json').read_text())
    paths = [record['path'] for record in manifest['records']]
    assert len(set(paths)) == len(paths) == 12
    copied = 0
    for record in manifest['records']:
        assert not record.get('error') and record.get('exit_code', 0) == 0, record
        assert sha(HERE/record['path']) == record['sha256'], record['path']
        if record['kind'] == 'pinned repository snapshot':
            suffix = record['requested_url'].split('/'+manifest['repository_commit']+'/', 1)[1]
            assert (ROOT/'references/projects/dr-tulu2'/suffix).read_bytes() == (HERE/record['path']).read_bytes(), suffix
            copied += 1
    head = subprocess.check_output(['git', '-C', str(ROOT/'references/projects/dr-tulu2'), 'rev-parse', 'HEAD'], text=True).strip()
    assert head == manifest['repository_commit']
    pin = subprocess.check_output(['git', 'ls-files', '--stage', 'references/projects/dr-tulu2'], cwd=ROOT, text=True)
    assert pin.split()[0:2] == ['160000', head]
    card = next(r for r in manifest['records'] if r['path'] == 'model-card.md')
    assert card['revision'] == json.loads((HERE/'model-metadata.json').read_text())['sha']
    assert (HERE/'technical-report.pdf').read_bytes().startswith(b'%PDF-')
    documents = [ROOT/name for name in (
        'concept.md', 'project.md', 'references/papers/README.md', 'references/projects/README.md',
        'work/research-hypothesis-map/README.md', 'work/research-hypothesis-map/sources.md',
        'work/research-hypothesis-map/hypothesis-map.md', 'docs/lit-survey-and-experimental-review.md',
        'work/experimental-baseline-design/README.md')]+[HERE/'README.md']
    definitions = re.findall(r'^## (S\d{2})\s+—', (ROOT/'work/research-hypothesis-map/sources.md').read_text(), re.M)
    assert len(definitions) == len(set(definitions)) == 66
    assert set(definitions) == {'S%02d' % i for i in range(1, 67)}
    links = 0
    for page in documents:
        text = re.sub(r'```.*?```', '', page.read_text(), flags=re.S)
        assert set(re.findall(r'\bS\d{2}\b', text)) <= set(definitions), page
        for target in re.findall(r'\]\(([^ )]+)', text):
            if ':' not in target and not target.startswith('#'):
                assert (page.parent/target.split('#')[0]).exists(), (page, target)
                links += 1
    assert (ROOT/'concept.md').read_text().count('https://allenai.org/blog/dr-tulu2') == 1
    result = dict(status='PASS', source_hashes=len(paths), repository_snapshots_compared=copied,
                  repository_commit=head, model_card_revision=card['revision'], source_ids=66,
                  authored_documents=len(documents), local_links=links,
                  scope='Archive/source/pin and document consistency; no training, inference, benchmark reproduction or independent literature review')
    (HERE/'validation.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
