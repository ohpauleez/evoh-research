#!/usr/bin/env python3
"""Extract the three pilot instance prices from AWS's public page data."""
import importlib.util
import json
import urllib.parse
from pathlib import Path

spec = importlib.util.spec_from_file_location('collect', Path(__file__).with_name('collect-evidence.py'))
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)
records = []
prices = []
for code, name in [('us-east-1', 'US East (N. Virginia)'), ('us-west-2', 'US West (Oregon)')]:
    url = ('https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/'
           'ec2-ondemand-without-sec-sel/' + urllib.parse.quote(name, safe='') + '/Linux/index.json')
    row = collector.fetch('D09', code + '-linux.json', url)
    records.append(row)
    if 'error' in row:
        print(row)
        continue
    data = json.loads((collector.ROOT / row['path']).read_text())
    for region, units in data['regions'].items():
        for value in units.values():
            if value.get('Instance Type') in ['g6.xlarge', 'g5.xlarge', 'c6g.2xlarge']:
                prices.append({'region_code': code, 'region_name': region, 'record': value,
                               'source_url': url, 'accessed_at': row['accessed_at']})
manifest = collector.ARCHIVE / 'manifest.json'
by_url = {row['url']: row for row in json.loads(manifest.read_text())}
by_url.update({row['url']: row for row in records})
manifest.write_text(json.dumps(list(by_url.values()), indent=2) + '\n')
(collector.DATA / 'aws-prices.json').write_text(json.dumps(prices, indent=2) + '\n')
print(json.dumps(prices, indent=2))
