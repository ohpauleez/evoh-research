#!/usr/bin/env python3
"""Archive primary DR Tulu 2 documents; never download weights or execute upstream code."""
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request

HERE = Path(__file__).resolve().parent
COMMIT = 'b2ab734c3dc6c3a3925002249b392cd0c769aedc'
RAW = 'https://raw.githubusercontent.com/allenai/dr-tulu2/' + COMMIT + '/'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    records = []

    def fetch(name, url, kind, revision=None):
        record = dict(path=name, requested_url=url, kind=kind, revision=revision,
                      accessed_at=datetime.now(timezone.utc).isoformat())
        records.append(record)
        try:
            request = urllib.request.Request(url, headers={'User-Agent':'evoh-research-source-archive', 'Accept-Encoding':'identity'})
            with urllib.request.urlopen(request, timeout=120) as response:
                content = response.read()
                if response.headers.get('Content-Encoding') == 'gzip':
                    content = gzip.decompress(content)
                (HERE/name).write_bytes(content)
                record.update(status=response.status, resolved_url=response.url,
                              content_type=response.headers.get('Content-Type'),
                              etag=response.headers.get('ETag'), last_modified=response.headers.get('Last-Modified'),
                              bytes=len(content), sha256=sha(HERE/name))
            return content
        except Exception as exc:
            record.update(error=type(exc).__name__+': '+str(exc))
            return None

    fetch('announcement.html', 'https://allenai.org/blog/dr-tulu2', 'official announcement')
    pdf = fetch('technical-report.pdf', 'https://allenai.org/papers/dr-tulu2', 'official technical report')
    for path in ('README.md', 'LICENSE', 'drtulu2-training/README.md',
                 'drtulu2-training/configs/general-web.toml', 'drtulu2-training/configs/finance.toml',
                 'drtulu2-training/configs/science.toml', 'drtulu2-training/configs/testing/two-gpu.toml'):
        fetch('repo-'+path.replace('/', '_'), RAW+path, 'pinned repository snapshot', COMMIT)
    metadata = fetch('model-metadata.json', 'https://huggingface.co/api/models/allenai/DR-Tulu2-4B', 'model metadata; no weights')
    if metadata:
        revision = json.loads(metadata)['sha']
        fetch('model-card.md', 'https://huggingface.co/allenai/DR-Tulu2-4B/raw/'+revision+'/README.md', 'pinned model card', revision)
    if pdf and pdf.startswith(b'%PDF-'):
        result = subprocess.run(['pdftotext', '-layout', str(HERE/'technical-report.pdf'), str(HERE/'technical-report.txt')], capture_output=True, text=True)
        record = dict(path='technical-report.txt', kind='derived PDF text', source='technical-report.pdf',
                      command=['pdftotext', '-layout', 'technical-report.pdf', 'technical-report.txt'],
                      exit_code=result.returncode, diagnostics=result.stderr)
        records.append(record)
        if result.returncode == 0:
            record['sha256'] = sha(HERE/'technical-report.txt')
    manifest = dict(source_id='S66', repository_commit=COMMIT, records=records,
                    pdftotext_version=subprocess.run(['pdftotext', '-v'], capture_output=True, text=True).stderr.splitlines()[0])
    (HERE/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    failures = [r for r in records if r.get('error') or r.get('exit_code', 0) != 0]
    print(json.dumps(dict(records=len(records), failures=failures), indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
