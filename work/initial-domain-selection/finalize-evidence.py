#!/usr/bin/env python3
"""Archive command logs as trackable text and consolidate observed feasibility evidence."""
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'work/initial-domain-selection'
DATA = WORK / 'data'


def main():
    # *.log is globally ignored; trackable text archives preserve the recorded bytes.
    for path in (DATA / 'logs').glob('*.log'):
        shutil.copyfile(path, path.with_suffix('.txt'))
    runs = []
    for name in ('build-results.json', 'smoke-results.json', 'task-smoke-results.json'):
        runs.extend(json.loads((DATA / name).read_text()))
    for row in runs:
        row['archived_log'] = str(Path(row['log']).with_suffix('.txt'))
    availability = {'openjml': None, 'jbmc': None, 'jfr': '/usr/bin/jfr', 'jcmd': '/usr/bin/jcmd',
                    'scope': 'PATH availability observed before applicability assessment; no verifier installed or proof run'}
    costs = []
    for row in json.loads((DATA / 'aws-prices.json').read_text()):
        price = float(row['record']['price'])
        costs.append({'region': row['region_code'], 'instance': row['record']['Instance Type'],
                      'usd_per_hour': price, 'overhead_reserve_usd': 3,
                      'max_single_instance_hours_per_day': min(24, 27 / price),
                      'model_24h_total_usd': round(24 * price + 3, 4)})
    evidence = []
    for directory in (DATA / 'logs', DATA / 'smoke', DATA / 'fixtures'):
        for path in sorted(directory.iterdir()):
            if path.is_file() and path.suffix != '.log':
                evidence.append({'path': str(path.relative_to(ROOT)),
                                 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    result = {'schema_version': 1, 'runs': runs, 'verification_availability': availability,
              'aws_cost_scenarios': costs, 'provider_cost_scenarios': [
                  {'model_rate_reference': 'D10 Sonnet 4.6', 'calls': 200, 'input_tokens_per_call': 20000,
                   'output_tokens_per_call': 2000, 'retry_token_multiplier': 1.2, 'reserve_usd': 10, 'daily_usd': 31.6},
                  {'model_rate_reference': 'D10 Sonnet 4.6', 'calls': 400, 'input_tokens_per_call': 40000,
                   'output_tokens_per_call': 4000, 'retry_token_multiplier': 1.2, 'reserve_usd': 10, 'daily_usd': 96.4},
                  {'model_rate_reference': 'D10 Opus 4.6', 'calls': 100, 'input_tokens_per_call': 50000,
                   'output_tokens_per_call': 5000, 'retry_token_multiplier': 1.2, 'reserve_usd': 10, 'daily_usd': 55}],
              'evidence_hashes': evidence,
              'limits': {'build_timeout_s': 900, 'build_heap_gib': 4, 'smoke_timeout_s': 300,
                         'smoke_heap_gib': 2, 'build_concurrency': 1},
              'excluded_claims': ['full regression suite', 'GPU feasibility', 'deductive proof',
                                  'agent learning', 'optimization speedup', 'production hotspot attribution']}
    (DATA / 'feasibility.json').write_text(json.dumps(result, indent=2) + '\n')
    print('Archived', len(evidence), 'evidence files and', len(runs), 'command records.')


if __name__ == '__main__':
    main()
