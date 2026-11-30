#!/usr/bin/env python3
"""Archive bounded public evidence and local environment; never execute fetched code."""
import concurrent.futures
import datetime
import hashlib
import gzip
import json
import os
import platform
import subprocess
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / 'references/papers/initial-domain-selection'
DATA = ROOT / 'work/initial-domain-selection/data'
REPOS = [('D01', 'apache/commons-lang'), ('D02', 'apache/commons-collections'),
         ('D03', 'google/gson'), ('D04', 'FasterXML/jackson-core'),
         ('D05', 'rjust/defects4j'), ('D06', 'bigcode-project/bigcodebench')]


def fetch(source, name, url):
    path = ARCHIVE / f'{source}-{name}'
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'evoh-domain-selection', 'Accept': '*/*'})
        with urllib.request.urlopen(request, timeout=40) as response:
            body = response.read()
            final_url = response.url
            encoding = response.headers.get('Content-Encoding')
        if encoding == 'gzip' or body.startswith(b'\x1f\x8b'):
            body = gzip.decompress(body)
        path.write_bytes(body)
        return {'source': source, 'url': url, 'resolved_url': final_url,
                'path': str(path.relative_to(ROOT)), 'accessed_at': stamp,
                'sha256': hashlib.sha256(body).hexdigest(), 'bytes': len(body)}
    except Exception as error:
        return {'source': source, 'url': url, 'accessed_at': stamp, 'error': str(error)}


def main():
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    (DATA / 'logs').mkdir(parents=True, exist_ok=True)
    env = {'platform': platform.platform(), 'cpu_count': os.cpu_count(),
           'assumed_gpu_vram_gib': [16, 24], 'assumed_ram_gib': [32, 64], 'commands': []}
    commands = [['git', 'status', '--short'], ['git', 'submodule', 'status'], ['java', '-version'],
                ['javac', '-version'], ['mvn', '-version'], ['gradle', '--version'],
                ['python3', '--version'], ['lscpu'], ['free', '-b'], ['nvidia-smi']]
    for i, command in enumerate(commands):
        row = {'command': command}
        try:
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=20)
            row.update(exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr)
        except Exception as error:
            row.update(exit_code=None, error=str(error))
        log = DATA / f'logs/environment-{i:02d}.json'
        log.write_text(json.dumps(row, indent=2) + '\n')
        row['log'] = str(log.relative_to(ROOT))
        env['commands'].append(row)
    (DATA / 'environment.json').write_text(json.dumps(env, indent=2) + '\n')
    records = []
    metadata = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        jobs = []
        for source, repo in REPOS:
            base = f'https://api.github.com/repos/{repo}'
            for name, url in [('repo.json', base), ('head.json', base + '/commits?per_page=1'),
                              ('open.json', base + '/issues?state=open&per_page=30'),
                              ('closed.json', base + '/issues?state=closed&per_page=30')]:
                jobs.append(pool.submit(fetch, source, name, url))
        records.extend(job.result() for job in jobs)
        jobs = []
        for source, repo in REPOS:
            head_path = ARCHIVE / f'{source}-head.json'
            if not head_path.exists():
                continue
            head = json.loads(head_path.read_text())[0]
            commit = head['sha']
            metadata.append({'source': source, 'repo': repo, 'commit': commit,
                             'date': head['commit']['committer']['date'], 'message': head['commit']['message']})
            for name in ['README.md', 'pom.xml', 'LICENSE', 'LICENSE.txt', 'CONTRIBUTING.md', 'AGENTS.md']:
                jobs.append(pool.submit(fetch, source, name, f'https://raw.githubusercontent.com/{repo}/{commit}/{name}'))
        records.extend(job.result() for job in jobs)
    manifest = ARCHIVE / 'manifest.json'
    previous = json.loads(manifest.read_text()) if manifest.exists() else []
    by_url = {row['url']: row for row in previous}
    by_url.update({row['url']: row for row in records})
    manifest.write_text(json.dumps(list(by_url.values()), indent=2) + '\n')
    (DATA / 'repository-heads.json').write_text(json.dumps(metadata, indent=2) + '\n')
    print(json.dumps(metadata, indent=2))
    for row in records:
        if 'error' in row:
            print('FETCH GAP:', row['url'], row['error'])


if __name__ == '__main__':
    main()
