#!/usr/bin/env python3
"""Summarize durable raw outputs without relabeling unsupported/failed checks."""
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = HERE/'data'


def main():
    """Keep the most recent full check and optional probes distinct from prior attempts."""
    checks = json.loads((DATA/'check-results.json').read_text())
    probes = json.loads((DATA/'probes-results.json').read_text())
    for record in checks + probes:
        text = (ROOT/record['log']).read_text()
        record['peak_process_rss_kib'] = int(re.search(r'Maximum resident set size \(kbytes\): (\d+)', text)[1])
        record['diagnostics'] = [line for line in text.splitlines()
                                 if re.search(r'verify:|error:|warning:|not supported|not implemented', line, re.I)]
    data = dict(
        status='narrow-core-feasible', fully_verified_scheduler=False,
        proof_scope=['ArrayCore constructor', 'ArrayCore.first', 'ArrayCore.remove'],
        mandatory_proof='ESC and feasibility pass; three methods, including private constructor',
        behavioral_scope='5 JUnit examples plus 200 seeded jqwik histories of 200 operations (40000 operations)',
        record_sealed_probe='Static identity using record construction/accessor and sealed outcome passes; no comprehensive generated-record-method proof',
        rac='tool-failure: OpenJML 21.0.29 NullPointerException in loopHelperModifies during RAC compilation; no RAC success claimed',
        code_math='safe', spec_math='bigint', escapes=[],
        commands=checks, optional_probes=probes,
        resource_scope='Serial commands; 900s/4GiB Maven, 300s/2GiB narrow commands; solver timeout 60s per method. Heap cap is not a process-tree RSS/solver memory cap. RSS is maximum-process value from time -v.',
        deviations=[
            'Toolchain and meaningful proof succeeded without fallback installation.',
            'RAC was attempted as optional evidence but failed internally; ESC, feasibility and independent tests remain distinct successful evidence.',
            'Full API, cancellation, lifecycle, time and retry controller are tested-only; narrow proof scope is not a full VEK-T01 implementation proof.',
            'No final assessment inputs, solver experiments, cloud capacity or model training.'
        ])
    (DATA/'feasibility.json').write_text(json.dumps(data, indent=2)+'\n')


if __name__ == '__main__':
    main()
