"""Entry point for bounded two-recipient runtime qualification and independent judge scoring."""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

from common import CACHE, DATA, HERE, JAVA, JUDGES, PRIVATE, ROOT, SOLVERS, evidence, load, maven_install, tree, write, redact
from runtime import OPENCODE, Service, run_view
from tasks import TASKS, WRITER, assemble, definition, export_candidate, grade, public_inputs


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def namespace_probe_code(home_canary, host_canary):
    """Probe established host-only canaries, not an assumed host account name."""
    return ('import json,pathlib; p=pathlib.Path; d={"inside":p("/work/inside-canary").read_text()=="inside",'
        '"research_hidden":not p('+repr(str(ROOT))+').exists(),'
        '"home_hidden":not p('+repr(str(home_canary))+').exists(),'
        '"host_tmp_hidden":not p('+repr(str(host_canary))+').exists(),"private_tmp":not p("/tmp/opencode/pilot-check.json").exists()};'
        'print(json.dumps(d)); assert all(d.values())')


def freeze_judging():
    path = HERE/'tasks/judge-rubric.json'
    if path.exists():
        return
    dimensions = ['task_fulfillment', 'apparent_correctness', 'verification_adequacy', 'reasoning_evidence', 'observed_efficiency']
    rubric = {'version': 'qualification-judge-v1', 'dimensions': dimensions, 'range': [0, 4],
        'anchors': {'0': 'unsupported or seriously deficient', '1': 'major weaknesses', '2': 'partially adequate',
                    '3': 'mostly sound with minor limitations', '4': 'strong evidence in the supplied packet'},
        'insufficient_evidence': 'use null score, explain missing evidence; total is null if any dimension is null',
        'blinding': 'no solver assignment, provider/model/variant, mechanical private result or other judge score',
        'packet_policy': {'candidate': 'exact diff plus complete changed Java/config files',
            'trace_excerpt': 'first 4000 and last 12000 characters of redacted plain-text public agent/tool trace; ellipsis marked',
            'maximum_packet_bytes': 180000, 'overflow': 'fail packet construction; never silently truncate candidate source'},
        'judge_scope': 'independent tool-free assessment, not mechanical truth; no feedback to solver'}
    write(path, rubric)
    ref = {'type': ['integer', 'null'], 'minimum': 0, 'maximum': 4}
    schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'type': 'object',
        'properties': {'packet_id': {'type': 'string'}, 'scores': {'type': 'object',
            'properties': {d: ref for d in dimensions}, 'required': dimensions, 'additionalProperties': False},
            'total': {'type': ['integer', 'null'], 'minimum': 0, 'maximum': 20},
            'evidence': {'type': 'object', 'properties': {d: {'type': 'string', 'minLength': 1} for d in dimensions},
                         'required': dimensions, 'additionalProperties': False},
            'uncertainty': {'type': 'string', 'minLength': 1}, 'summary': {'type': 'string', 'minLength': 1}},
        'required': ['packet_id', 'scores', 'total', 'evidence', 'uncertainty', 'summary'], 'additionalProperties': False}
    write(HERE/'judge-schema.json', schema)
    (HERE/'judging.md').write_text('# Frozen independent judge protocol\n\n'
        'Use the same immutable assignment-blinded packet for all three requested judge configurations. '
        'No tools, private grader outcome, reference solution or other judge assessment. '
        'Five dimensions 0–4; null with reason for insufficient evidence. Total is null if any component '
        'is null, otherwise the sum. Require cited packet evidence and uncertainty. One prompt plus at '
        'most one format repair within five minutes/16 primary steps. Record actual model/session '
        'variant and all failures. The same Sol family is used as one solver and one judge; fresh '
        'contexts do not establish independent errors. Solver style may still reveal authorship.\n\n'
        'Packet policy: exact diff and complete changed source/config files; bounded first/last public '
        'trace extract with explicit omission marker. Refuse candidate overflow rather than hiding '
        'source bytes. Packet/model-assignment mapping and private grades remain evaluator-side.\n')


def preflight():
    DATA.mkdir(parents=True, exist_ok=True)
    PRIVATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    freeze_judging()
    commands = []
    for command in [[str(OPENCODE), '--version'], [str(OPENCODE), 'run', '--help'], [str(OPENCODE), 'serve', '--help'],
                    ['bwrap', '--version'], ['git', 'rev-parse', 'HEAD']]:
        result = subprocess.run(command, capture_output=True, text=True)
        commands.append({'argv': command, 'exit_code': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr})
    write(DATA/'environment.json', {'observed_at': now(), 'commands': commands,
        'binary_path': str(OPENCODE), 'binary_sha256': evidence.sha(OPENCODE),
        'java_home': str(JAVA), 'maven_install': str(maven_install()), 'cache': str(CACHE)})
    write(DATA/'models.json', {'provider': 'github-copilot', 'solvers': SOLVERS, 'judges': JUDGES,
        'catalog_confirmed': True, 'reasoning_variants': 'confirmed by OpenCode model catalog before calls',
        'billing': 'catalog prices are not Copilot billing; no dollar conversion assumed'})
    budget = {'date': '2026-12-02', 'operator_confirmation': 'Allowance confirmed via interactive question',
        'scope': 'six bounded solver episodes and eighteen short independent judge assessments',
        'provider_target_usd_per_day': 100, 'aws_target_usd_per_day': 30, 'aws_used': False,
        'conversion': None, 'expired': datetime.date.today().isoformat() != '2026-12-02'}
    # Discovery cannot renew operator authorization or erase a later batch extension.
    if not (DATA/'budget.json').exists(): write(DATA/'budget.json', budget)
    if not (DATA/'budget-attestation.json').exists(): write(DATA/'budget-attestation.json', budget)
    inputs = [ROOT/'project.md', ROOT/'work/initial-domain-selection/data/task-manifest.json',
        ROOT/'work/experimental-baseline-design/protocol.md', ROOT/'work/experimental-baseline-design/pilot_policy.py',
        ROOT/'work/support/provenance.py', HERE/'tasks/WriterChecks.java']
    write(DATA/'inputs.json', {'files': {str(p.relative_to(ROOT)): evidence.sha(p) for p in inputs},
                             'rubric_sha256': evidence.sha(HERE/'tasks/judge-rubric.json')})
    audit_spec = importlib.util.spec_from_file_location('archive_content_audit', ROOT/'work/initial-domain-selection/audit-isolation.py')
    audit = importlib.util.module_from_spec(audit_spec); audit_spec.loader.exec_module(audit)
    archives = []
    for root in [CACHE, maven_install(), JAVA]:
        for path in sorted(root.rglob('*.jar')):
            entry = audit.inspect_archive(path)
            entry['path'] = str(path)
            archives.append(entry)
    write(DATA/'cache-audit.json', {'archives': archives, 'scope': 'recognized implementation markers, not arbitrary obfuscation proof'})
    evidence.require(not any(a['implementation_markers'] for a in archives), 'mounted archive contains target implementation')
    workspace = PRIVATE/('preflight-'+uuid.uuid4().hex[:8]); workspace.mkdir()
    (workspace/'inside-canary').write_text('inside')
    host_canary = PRIVATE/'host-canary'; host_canary.write_text('outside research evidence')
    with tempfile.TemporaryDirectory(prefix='.evoh-isolation-', dir=Path.home()) as home_dir:
        home_canary = Path(home_dir)/'host-only-canary'
        home_canary.write_text('outside sandbox home')
        code = namespace_probe_code(home_canary, host_canary)
        row = run_view(workspace, ['/usr/bin/python3', '-c', code], DATA/'namespace-control.txt', timeout=30)
    write(DATA/'boundary-controls.json', {'filesystem': row, 'network_mode': 'detective-only',
        'network_enforced_offline': False, 'host_tmp_canary': str(host_canary)})
    evidence.require(row['exit_code'] == 0, 'namespace/canary qualification failed')
    service = None
    try:
        attempt = uuid.uuid4().hex[:8]
        service = Service(workspace, PRIVATE/('state-preflight-'+attempt), SOLVERS[0], DATA/'preflight'/attempt)
        receipt = service.initialize()
        from urllib.parse import urlencode
        suffix = '?'+urlencode({'location[directory]': '/work'})
        agents = service.api('/api/agent'+suffix)
        models = service.api('/api/model'+suffix)
        receipt.update(agents=agents, models=models, configured_model=SOLVERS[0], paid_prompt_issued=False)
        write(DATA/'resolved-state.json', receipt)
        write(DATA/'constellation.json', {'binary_sha256': evidence.sha(OPENCODE), 'configuration_sha256': evidence.sha(service.config),
                                        'model': SOLVERS[0], 'status': 'preflight observed, per-episode receipts required'})
    finally:
        if service:
            service.close()
    print('PREFLIGHT_PASS', flush=True)


def controls():
    PRIVATE.mkdir(parents=True, exist_ok=True)
    batch = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    outputs = []
    for id_ in TASKS:
        for variant in ['correct', 'fault', 'preserving']:
            parent = PRIVATE/('control-'+id_+'-'+variant+'-'+uuid.uuid4().hex[:8])
            manifest = assemble(id_, parent, faulty=variant == 'fault')
            if variant == 'preserving':
                path = parent/('.mvn/jvm.config' if id_ == 'G08' else WRITER)
                path.write_bytes(path.read_bytes()+b'\n')
            output = DATA/'evaluator-controls'/batch/(id_+'-'+variant)
            result = grade(id_, parent, output)
            expected = 'expected_startup_fault' if id_ == 'G08' and variant == 'fault' else (
                'semantic_failure' if variant == 'fault' else 'complete')
            row = {'task_id': id_, 'variant': variant, 'expected': expected,
                   'observed': result['verdict'], 'accepted': result['verdict'] == expected,
                   'source_inputs': manifest, 'result': str((output/'result.json').relative_to(ROOT))}
            outputs.append(row)
            write(DATA/'evaluator-controls.json', {'controls': outputs})
            print(id_, variant, row['observed'], row['accepted'], flush=True)
            evidence.require(row['accepted'], 'grader control did not match expected stage')
    write(DATA/'task-bundles.json', {'tasks': list(TASKS), 'canonical_manifest': str((ROOT/'work/initial-domain-selection/data/task-manifest.json').relative_to(ROOT)),
        'controls': 'work/pilot-runtime-qualification/data/evaluator-controls.json', 'solver_bundles_rebuilt_fresh': True})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['preflight', 'controls', 'solve', 'judge', 'verify', 'report'])
    parser.add_argument('--model')
    parser.add_argument('--task', choices=TASKS)
    parser.add_argument('--episode')
    args = parser.parse_args()
    if args.action == 'preflight': preflight()
    elif args.action == 'controls': controls()
    elif args.action == 'solve':
        evidence.require(args.model and args.task, 'solve requires --model and --task')
        evidence.require(not load(DATA/'budget-attestation.json')['expired'], 'operator day allowance expired')
        from episodes import solve
        solve(args.model, args.task)
    elif args.action == 'judge':
        evidence.require(args.model and args.episode, 'judge requires --model and --episode')
        from judges import judge
        judge(args.episode, args.model)
    elif args.action == 'verify':
        from verify import verify_all
        print(json.dumps(verify_all(), indent=2))
    elif args.action == 'report':
        from analysis import report
        report()
    else: raise SystemExit('Action not yet implemented; no workload dispatched.')


if __name__ == '__main__':
    main()
