"""Validate pilot design/fixtures and saved receipts, never qualify runtime or experimental effects."""
import argparse
import copy
import datetime
import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import re
import sys
import zipfile
from unittest.mock import patch
from types import SimpleNamespace

from pilot_rules import mechanical_checks, require
from pilot_policy import PROTOCOL, SCHEMA_VERSION, CONTINUATION_PROMPT, RECIPIENT
from memory_contract import rank_records, STOP_WORDS, TEXT_BUDGETS

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXCLUDED = {'README.md', 'independent-review.md', 'pilot-independent-review.md', 'revision-b-independent-review.md', 'data/design-validation.json'}


def load(name):
    return json.loads((HERE/name).read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_hashes():
    return {str(p.relative_to(HERE)): sha(p) for p in sorted(HERE.rglob('*'))
            if p.is_file() and str(p.relative_to(HERE)) not in EXCLUDED and '__pycache__' not in p.parts}


def check_receipt(recorded, actual):
    require(set(recorded) == set(actual), 'receipt inventory drift')
    for name in actual:
        require(recorded[name] == actual[name], 'receipt hash drift: '+name)


def unique(values, label):
    require(len(values) == len(set(values)), 'duplicate '+label)


def check_note(note, run_manifest=None):
    require(note['stop_reason'] != 'running', 'assessed notebook cannot be running')
    if note['outcome'] == 'complete':
        require(note['stop_reason'] in ['submitted', 'step_cap', 'wall_cap'], 'complete notebook has failure stop state')
    if note['outcome'] == 'interaction_blocked' or note['stop_reason'] == 'interaction_blocked':
        require(note['outcome'] == note['stop_reason'] == 'interaction_blocked', 'interaction outcome/stop mismatch')
    if note['execution_stage'] == 'submitted' or note['outcome'] == 'complete':
        require(note['graded_candidate'] is not None, 'submitted/complete notebook lacks graded candidate')
    if run_manifest is not None:
        require(run_manifest['status'] != 'running' and note['outcome'] == run_manifest['outcome'],
                'notebook/run terminal outcome mismatch')
        require(note['episode_id'] == run_manifest['episode_id']
                and note['graded_candidate'] == run_manifest['candidate'], 'notebook/run candidate mismatch')
    if note['frozen']:
        require(not note['state_writes'] and not note['update_artifacts'], 'frozen-probe-write')
    if note['phase'] in ['probe', 'final']:
        require(note['frozen'] and not note['adaptation_feedback'], 'final-feedback-adaptation')
    require('final-grader' not in note['adaptation_feedback'], 'final-feedback-adaptation')
    if note['memory_status'] == 'no-match':
        require(all(r['score'] == 0 for r in note['retrieval']), 'no-match has positive retrieval score')
    if not note['synthetic'] and note['phase'] in ['probe', 'final'] and note['outcome'] == 'complete':
        require(note['protocol_freeze_id'] and note['limit_mode'] in ['wall-only', 'steps-and-wall']
                and note['network_mode'] in ['detective-only', 'shell-net-off', 'egress-allowlist'],
                'completed comparative record lacks applicable frozen limit/network identity')
    if note['arm'] == 'S' and note['execution_stage'] == 'submitted':
        receipt = note['continuation']
        require(receipt is not None, 'S continuation receipt missing')
        if receipt['remaining_budget_at_first_submission'] and not receipt['unrecoverable_failure']:
            require(receipt['prompt_count'] == 1 and receipt['prompt_sha256'] == hashlib.sha256(CONTINUATION_PROMPT.encode()).hexdigest(),
                    'S stopped after first submission without fixed continuation')
    if note['arm'] == 'S' and note['continuation'] is not None:
        receipt = note['continuation']
        if receipt['first_submission_occurred']:
            require(receipt['first_candidate'] is not None, 'first S submission receipt missing')
        else:
            require(receipt['first_candidate'] is None, 'S claims first candidate before first submission')
        if note['execution_stage'] == 'submitted' or note['outcome'] == 'complete':
            require(receipt['final_candidate'] is not None
                    and receipt['final_candidate'] == note['graded_candidate'], 'S final/graded candidate missing or mismatched')


def check_ledger(ledger):
    ids = [e['id'] for e in ledger['physical_events']]
    unique(ids, 'physical cost ID')
    totals = {}
    for allocation in ledger['allocations']:
        require(allocation['event_id'] in ids, 'unknown cost allocation')
        key = (allocation['account'], allocation['event_id'])
        totals[key] = totals.get(key, 0)+allocation['weight']
    require(all(abs(t-1) < 1e-9 for t in totals.values()), 'double-acquisition-charge')
    require(set(ids) == {event for _, event in totals}, 'unallocated physical cost')
    if ledger['account_kind'] == 'physical-study':
        require({account for account, _ in totals} == {'study'}, 'physical/counterfactual account mixing')


def check_final_confirmation(note, confirmation, initial, manifest_bytes):
    manifest = json.loads(manifest_bytes)
    require(note['phase'] == 'final' and note['holdout_confirmation_id'] == confirmation['confirmation_id'],
            'final confirmation identity mismatch')
    require(confirmation['stage'] == 'before-final-batch', 'final confirmation not renewed')
    require(initial['stage'] == 'before-future-calibration' and initial['initial_confirmation_id'] is None,
            'initial designation invalid')
    require(confirmation['initial_confirmation_id'] == initial['confirmation_id'], 'renewal lineage mismatch')
    require(len({note['protocol_id'], confirmation['protocol_id'], initial['protocol_id'], manifest['protocol_id']}) == 1,
            'holdout protocol mismatch')
    manifest_ref = {'id': manifest['manifest_id'], 'sha256': hashlib.sha256(manifest_bytes).hexdigest()}
    require(initial['sealed_manifest'] == confirmation['sealed_manifest'] == manifest_ref, 'designated holdout manifest mismatch')
    contracts = lambda records: sorted((r['id'], r['sha256']) for r in records)
    require(contracts(initial['public_contracts']) == contracts(confirmation['public_contracts'])
            == contracts(manifest['public_contracts']), 'holdout public contract mismatch')
    unique([i['task_id'] for i in manifest['instances']], 'sealed final task')
    matches = [i for i in manifest['instances'] if i['task_id'] == note['task_id']]
    require(len(matches) == 1 and matches[0]['start_sha256'] == note['start_sha256'], 'final task/start not in designated set')
    require(contracts([matches[0]['public_contract']])[0] in contracts(manifest['public_contracts']),
            'final task public contract unbound')
    instance = matches[0]
    require(instance['grader'] == {'id': note['evaluator_id'], 'sha256': note['evaluator_sha256']}, 'final grader identity mismatch')
    unique([c['candidate_sha256'] for c in instance['grader_controls'].values()], 'private grader control candidate')
    for role, status in [('correct', 'pass'), ('preserving', 'pass'), ('intended_fault', 'semantic_rejection')]:
        control = instance['grader_controls'][role]
        require(control['status'] == status and control['evidence']['id'] and len(control['evidence']['sha256']) == 64,
                'private final grader control missing or wrong outcome')
    require(instance['retrieval_mapping_receipt']['id'] and len(instance['retrieval_mapping_receipt']['sha256']) == 64,
            'final frozen retrieval mapping receipt missing')
    def timestamp(value):
        parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
        require(parsed.tzinfo is not None, 'holdout time lacks timezone')
        return parsed
    require(timestamp(initial['confirmed_at']) <= timestamp(confirmation['confirmed_at'])
            <= timestamp(note['final_batch_started_at']), 'holdout confirmation chronology invalid')
    require(confirmation['not_run_by_solver'] and confirmation['not_used_for_selection']
            and confirmation['excluded_from_construction'] and initial['not_run_by_solver']
            and initial['not_used_for_selection'] and initial['excluded_from_construction'], 'holdout consulted')


def check_schedule(schedule, roster, arms_doc):
    tasks = {t['id']: t for t in roster['tasks']}
    future = {t['id'] for t in tasks.values() if t['role'] in ['near-transfer', 'cross-repo-transfer'] and t.get('presentation') == 'easy'}
    source = {t['id'] for t in tasks.values() if t['role'] == 'source' and t.get('presentation') == 'easy'}
    require(set(roster['future_roles']) == future and set(roster['source_roles']) == source, 'role/roster mismatch')
    unique(roster['future_roles'], 'future role')
    unique(roster['source_roles'], 'source role')
    require(schedule['minimum_delay_episodes'] == 0, 'pilot has unnecessary filler delay')
    require(schedule['selected_stratum'] is None, 'design invented calibrated stratum')
    require(len(schedule['blocks']) == schedule['replications']['fixed'] == arms_doc['bank']['bank_count'], 'bank count differs')
    require(not schedule['replications']['automatic_extension'], 'automatic replicate expansion')
    for block in schedule['blocks']:
        require(set(block['future']) == future and len(block['future']) == len(future), 'excluded-task-scored')
        require(not {i.removesuffix('-hard') for i in block['future']} & set(roster['excluded']), 'excluded-task-scored')
        require(set(block['source']) == source and len(block['source']) == len(source), 'source bank mismatch')
        require(not block['intervening'], 'pilot scheduled fillers')
        require(block['freeze_after_source'] and not block['probe_writes'], 'probe not frozen')
        require(not block['feedback_to_adaptation'], 'final-feedback-adaptation')
        require(not block['code_start_depends_on_prior_success'], 'success-dependent starting code')
        require(set(block['arm_order']) == {a['id'] for a in arms_doc['arms']} and len(block['arm_order']) == len(arms_doc['arms']), 'arm rotation differs')
        for id_ in block['source']+block['future']:
            require(id_ in tasks and id_+'-hard' in tasks, 'unknown task/hard counterpart')
    require(arms_doc['bank']['source_count'] == len(source), 'bank source count differs')
    require(arms_doc['bank']['horizon'] == len(future), 'horizon differs')
    expected_calibration = schedule['calibration']['replicates_per_task']*(len(source)+len(future))
    require(schedule['calibration']['maximum_episodes'] == expected_calibration, 'calibration envelope differs')
    for id_ in schedule['smoke']['tasks']:
        require(id_ in tasks and tasks[id_]['role'] in ['source', 'recovery'], 'smoke touched future/final task')
    return {'calibration_episodes': expected_calibration,
        'comparison_N_allowance_units': len(future)*sum(a['allowance_multiplier'] for a in arms_doc['arms'])*len(schedule['blocks']),
        'construction_jobs': len(source)*len(schedule['blocks']), 'request_totals': None,
        'reason': 'comparative step/wall limits remain unassigned until all 27 calibration projections'}


def negative(id_, function, results):
    try:
        function()
    except (ValueError, KeyError, AssertionError) as error:
        results.append({'id': id_, 'rejected': True, 'diagnostic': str(error)})
    else:
        raise ValueError('negative accepted: '+id_)


def validate(check_only=False):
    if check_only:
        check_receipt(load('data/design-validation.json')['hashes'], current_hashes())
    for path in HERE.rglob('*.json'):
        json.loads(path.read_text())
    # Historical integrity is against archived bytes, never today's intentionally revised files.
    historical_members = 0
    for history in load('history/catalog.json')['archives']:
        require(sha(HERE/history['path']) == history['sha256'], 'historical archive drift')
        root = history.get('root', 'baseline-v1')
        with zipfile.ZipFile(HERE/history['path']) as archive:
            expected = {root+'/'+name for name in history['files']}
            require(set(archive.namelist()) == expected, 'historical member inventory differs')
            for name, digest in history['files'].items():
                require(hashlib.sha256(archive.read(root+'/'+name)).hexdigest() == digest, 'historical byte drift')
        historical_members += len(history['files'])
    amendments = {a['path']: a for a in load('data/input-amendments.json')['amendments']}
    observed_source_variants = {}
    for entry in load('data/input-register.json')['inputs']:
        require((ROOT/entry['path']).is_file(), 'missing source input')
        if not entry['mutable_during_closeout']:
            expected = entry['sha256']
            if entry['path'] in amendments:
                amendment = amendments[entry['path']]
                require(amendment['previous_sha256'] == expected and amendment['assessment'], 'unbound source amendment')
                observed = sha(ROOT/entry['path'])
                require(observed in [expected, amendment['current_sha256']], 'unreviewed source amendment')
                observed_source_variants[entry['path']] = observed
            else:
                require(sha(ROOT/entry['path']) == expected, 'source input drift: '+entry['path'])
    for entry in load('data/pilot-input-register.json')['inputs']:
        require(sha(ROOT/entry['path']) == entry['sha256'], 'pilot review/source drift')
    for entry in load('data/review-b-input-register.json')['inputs']:
        require(sha(ROOT/entry['path']) == entry['sha256'], 'review B source drift')
    coverage = load('data/requirements.json')
    expected_ids = {f'{letter}{i}' for letter, count in [('H', 9), ('A', 7), ('E', 8)] for i in range(1, count+1)}
    require(set(coverage['coverage']) == expected_ids, 'H/A/E coverage differs')
    unique([c['reason'] for c in coverage['coverage'].values()], 'generic hypothesis reason')
    unique([r['id'] for r in coverage['requirements']], 'requirement ID')
    for value in list(coverage['coverage'].values())+coverage['requirements']:
        require((ROOT/value['deliverable']).is_file(), 'missing deliverable')
    gates_doc = load('data/readiness-gates.json')
    gates = {g['id']: g for g in gates_doc['gates']}
    unique([g['id'] for g in gates_doc['gates']], 'gate ID')
    require({'F1a', 'F1b', 'SMOKE', 'TRACE', 'HOLDOUT', 'FINAL', 'F2', 'LIMITS', 'FINAL-EVALUATOR', 'PROTOTYPE'} <= set(gates), 'missing pilot gate')
    def ancestors(id_, path=frozenset()):
        require(id_ not in path and id_ in gates, 'unknown/cyclic gate')
        result = set(gates[id_]['depends_on'])
        for dep in gates[id_]['depends_on']:
            result.update(ancestors(dep, path | {id_}))
        return result
    for id_, gate in gates.items():
        ancestors(id_)
        require(gate['closure_artifact'].startswith('work/'), 'unrooted future closure path')
        require(all(gate[k] for k in ['blocks', 'owner', 'closure_evidence']), 'incomplete gate')
    require('TRACE' not in ancestors('SMOKE'), 'smoke blocked on measurement it establishes')
    require('HOLDOUT' in ancestors('DIFFICULTY'), 'future calibration lacks holdout designation')
    require('LIMITS' in ancestors('BANK') and 'DIFFICULTY' in ancestors('LIMITS'), 'comparative cap precedes calibration')
    require('FINAL-EVALUATOR' in ancestors('FINAL'), 'final grader not qualified')
    roster, schedule, arm_doc = load('data/task-roster.json'), load('data/schedule-template.json'), load('data/arm-contracts.json')
    unique([t['id'] for t in roster['tasks']], 'task ID')
    canonical = json.loads((ROOT/'work/initial-domain-selection/data/task-manifest.json').read_text())
    canonical = {t['id']: t for t in canonical['tasks']+canonical['hard_variants']}
    for task in roster['tasks']:
        require(task['gate'] in gates and not task['runnable'], 'task gate/readiness invalid')
        if 'manifest' in task:
            source = canonical[task['id']]
            require(sha(ROOT/task['manifest']) == task['manifest_sha256'], 'manifest drift')
            require(task['commit'] == source['commit'] and task['allowed_edits'] == source['allowed_edits'], 'pin/edit drift')
            require(task['visible_checks'] == source['visible_checks'], 'command drift')
            if task['overlay']:
                require(sha(ROOT/task['overlay']) == task['overlay_sha256'], 'overlay drift')
            if task['recipe']:
                require((ROOT/task['recipe']['manifest']).is_file(), 'recipe missing')
    units = check_schedule(schedule, roster, arm_doc)
    arms = {a['id']: a for a in arm_doc['arms']}
    require(set(arms) == {'N', 'R', 'D', 'S'}, 'pilot arm set differs')
    for arm in arms.values():
        require(arm['fresh_session'] and arm['fresh_workspace'] and arm['fresh_state'], 'incomplete reset')
        require(not arm['probe_writes'] and not arm['private_feedback_during_probes'] and not arm['writes'], 'arm update/feedback leak')
        require(not arm['parameter_updates'] and not arm['native_state'] and not arm['learned_values'], 'unselected mechanism')
        require(arm['request_cap'] is None and arm['step_cap'] is None and arm['wall_minutes'] is None, 'design invented calibrated cap')
        require(arm['attempts'] == 1, 'weak repeated-sampling selector restored')
    require(arms['S']['allowance_multiplier'] == 2*arms['N']['allowance_multiplier'], 'S scaling differs')
    require(arms['S']['continuation_count'] == 1 and arms['S']['continuation_prompt'] == CONTINUATION_PROMPT, 'S is only a longer allowance')
    config = load('data/sandbox-acquisition-config.json')
    require(config['model'] == RECIPIENT and all(a['model'] == RECIPIENT for a in config['agents'].values()), 'helper/default model unpinned')
    permissions = config['agents']['build']['permissions']
    require(not any(p['effect'] == 'ask' for p in permissions), 'interactive permission in noninteractive template')
    for action in ['question', 'subagent']:
        require([p for p in permissions if p['action'] in ['*', action]][-1]['effect'] == 'deny', 'question/subagent policy missing')
    require(arms['R']['allowance_multiplier'] == arms['D']['allowance_multiplier'] == arms['N']['allowance_multiplier'], 'N/R/D inference allowance differs')
    require(arm_doc['bank']['same_source_selection_R_D'], 'R/D access confounded')
    require(not arm_doc['ecological_track']['pool_with_task_results'], 'ecological pooling')
    selectors = load('data/selector-cases.json')
    require(selectors['synthetic'] is True, 'allowance illustration misrepresented as empirical cap')
    for case in selectors['cases']:
        require(case['S_units']*arms['N']['allowance_multiplier'] == case['N_units']*arms['S']['allowance_multiplier']
                and case['attempts'] == arms['S']['attempts'], 'S illustration contradicts allowance factor')
    policy = load('data/memory-policy.json')
    require(policy['same_R_D_input'] and policy['retrieval_fields'] == ['brief'], 'memory access/retrieval leak')
    require(policy['stop_words'] == sorted(STOP_WORDS) and policy['text_budgets_encoded_json_string'] == TEXT_BUDGETS,
            'memory policy differs from executable core')
    mapping = load('data/retrieval-mapping.json')
    for stratum, rows in mapping['strata'].items():
        suffix = '-hard' if stratum == 'hard' else ''
        records = [{'record_id': id_, 'brief': canonical[id_+suffix]['brief']} for id_ in roster['source_roles']]
        for row in rows:
            computed = rank_records(canonical[row['task_id']]['brief'], records)
            require(row['selected_record_id'] == computed['selected_record_id'], 'frozen retrieval selection differs')
            require(len(row['candidates']) == len(computed['candidates']) and all(
                a['record_id'] == b['record_id'] and abs(a['score']-b['score']) < 1e-12
                for a, b in zip(row['candidates'], computed['candidates'])), 'frozen retrieval scores differ')
            require(row['run_oracle_diagnostic'] == (row['oracle'] is not None and row['oracle'] != row['selected_record_id']),
                    'redundant oracle diagnostic scheduled')
    observation = load('data/pilot-runtime-observation-attempt3.json')
    located = [r for r in observation['routes'] if isinstance(r.get('value'), dict) and 'location' in r['value']]
    require(located and all(r['value']['location']['directory'] == observation['location'] for r in located),
            'registry location receipt misbound')
    boundary = load('data/boundary-contract.json')
    require(boundary['detective_only_claims_offline_enforcement'] is False, 'detective-only mislabelled')
    require('tmpfs /tmp' in boundary['temporary_filesystem'], 'host scratch visibility unspecified')
    for path in (HERE/'data').glob('pilot-runtime-observation*.json'):
        for record in json.loads(path.read_text())['routes']:
            route = record.get('route') or record.get('argv', ['', '', '', ''])[3].split('?')[0]
            if route == '/api/experimental/session/stats' and 'value' in record:
                require(record['value'].get('omitted') == 'unrelated host aggregate telemetry', 'unrelated host telemetry retained')
    note, ledger = load('examples/notebook.json'), load('examples/cost-ledger.json')
    check_note(note)
    check_ledger(ledger)
    final_note = load('examples/notebook-final-confirmation.json')
    initial_holdout = load('examples/holdout-confirmation.json')
    renewed_holdout = load('examples/holdout-confirmation-renewed.json')
    manifest_bytes = (HERE/'examples/sealed-holdout-manifest.json').read_bytes()
    check_final_confirmation(final_note, renewed_holdout, initial_holdout, manifest_bytes)
    negatives = []
    bad_schedule = copy.deepcopy(schedule)
    bad_schedule['blocks'][0]['future'][0] = roster['excluded'][0]
    negative('excluded-task-scored', lambda: check_schedule(bad_schedule, roster, arm_doc), negatives)
    bad_filler = copy.deepcopy(schedule)
    bad_filler['blocks'][0]['intervening'] = ['FILLER1-v1']
    negative('fixed-bank-filler', lambda: check_schedule(bad_filler, roster, arm_doc), negatives)
    bad_note = copy.deepcopy(note)
    bad_note['state_writes'] = ['memory']
    negative('frozen-probe-write', lambda: check_note(bad_note), negatives)
    bad_final = copy.deepcopy(note)
    bad_final.update(phase='final', adaptation_feedback=['final-grader'])
    negative('final-feedback-adaptation', lambda: check_note(bad_final), negatives)
    bad_cost = copy.deepcopy(ledger)
    bad_cost['allocations'] *= 2
    negative('double-acquisition-charge', lambda: check_ledger(bad_cost), negatives)
    snapshot = current_hashes()
    tampered = dict(snapshot, **{'comparisons.md': '0'*64})
    negative('receipt-drift', lambda: check_receipt(snapshot, tampered), negatives)
    stale_confirmation = load('examples/holdout-confirmation.json')
    stale_confirmation['confirmation_id'] = final_note['holdout_confirmation_id']
    negative('final-confirmation-not-renewed', lambda: check_final_confirmation(final_note, stale_confirmation, initial_holdout, manifest_bytes), negatives)
    for label, change in [
        ('holdout-protocol-mismatch', {'protocol_id': 'different-protocol'}),
        ('holdout-manifest-mismatch', {'sealed_manifest': {'id': 'unrelated-finals', 'sha256': '0'*64}}),
        ('holdout-renewal-lineage-mismatch', {'initial_confirmation_id': 'unrelated-initial'}),
        ('holdout-contract-mismatch', {'public_contracts': [{'id': 'different-contract', 'sha256': '0'*64}]}),
        ('holdout-renewal-before-designation', {'confirmed_at': '2026-11-30T00:00:00Z'}),
        ('holdout-renewal-after-batch', {'confirmed_at': '2026-12-01T03:00:00Z'})]:
        wrong = dict(renewed_holdout, **change)
        negative(label, lambda: check_final_confirmation(final_note, wrong, initial_holdout, manifest_bytes), negatives)
    wrong_task = dict(final_note, task_id='unknown-final')
    negative('final-task-not-designated', lambda: check_final_confirmation(wrong_task, renewed_holdout, initial_holdout, manifest_bytes), negatives)
    wrong_start = dict(final_note, start_sha256='0'*64)
    negative('final-start-not-designated', lambda: check_final_confirmation(wrong_start, renewed_holdout, initial_holdout, manifest_bytes), negatives)
    # Bind deliberately bad private-control metadata to fresh matching manifest hashes, so rejection
    # exercises the control rule rather than merely failing the outer seal first.
    bad_manifest = json.loads(manifest_bytes)
    bad_manifest['instances'][0]['grader_controls']['intended_fault']['status'] = 'pass'
    bad_bytes = (json.dumps(bad_manifest, indent=2)+'\n').encode()
    bad_ref = {'id': bad_manifest['manifest_id'], 'sha256': hashlib.sha256(bad_bytes).hexdigest()}
    bad_initial = dict(initial_holdout, sealed_manifest=bad_ref)
    bad_renewal = dict(renewed_holdout, sealed_manifest=bad_ref)
    negative('final-fault-control-not-rejected', lambda: check_final_confirmation(final_note, bad_renewal, bad_initial, bad_bytes), negatives)
    capture_spec = importlib.util.spec_from_file_location('runtime_capture_checks', HERE/'capture-runtime-state.py')
    capture_module = importlib.util.module_from_spec(capture_spec)
    capture_spec.loader.exec_module(capture_module)
    with patch.object(capture_module.subprocess, 'run', side_effect=AssertionError('unexpected host request')):
        omitted = capture_module.capture(HERE, only='/api/experimental/session/stats')
        require(omitted['stats_scope'] == 'omitted-host' and all('value' not in r for r in omitted['routes']),
                'host stats were collected')
    state = {'server_url': 'http://127.0.0.1:9999', 'session_id': 'synthetic', 'baseline_sessions': 0,
             'database_identity': 'synthetic-db', 'server_pid': 1, 'verified_private': True}
    with patch.object(capture_module.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='{"pid":2}', stderr='')):
        negative('private-stats-server-mismatch', lambda: capture_module.capture(HERE, session='synthetic',
            only='/api/experimental/session/stats', server=state['server_url'], state_receipt=state), negatives)
    mechanics = mechanical_checks()
    schema_result = {'status': 'unavailable', 'reason': 'jsonschema absent in this interpreter; structural checks only'}
    try:
        import jsonschema
    except ImportError:
        pass
    else:
        schema_result = {'status': 'passed', 'validator': 'jsonschema', 'version': importlib.metadata.version('jsonschema'),
                         'module_sha256': sha(Path(jsonschema.__file__)), 'python': sys.version, 'cases': []}
        validators = {}
        for path in sorted((HERE/'schemas').glob('*.schema.json')):
            name = path.name.removesuffix('.schema.json')
            definition = json.loads(path.read_text())
            jsonschema.Draft202012Validator.check_schema(definition)
            validator = jsonschema.Draft202012Validator(definition)
            validators[name] = validator
            examples = [HERE/'examples'/f'{name}.json']+sorted((HERE/'examples').glob(name+'-*.json'))
            for example in examples:
                value = json.loads(example.read_text())
                validator.validate(value)
                if name == 'notebook' and value['phase'] == 'smoke':
                    task = next(t for t in roster['tasks'] if t['id'] == value['task_id'])
                    require(task['role'] in ['source', 'recovery'], 'smoke example touched future role')
            malformed = json.loads(examples[0].read_text())
            malformed['schema_version'] = str(SCHEMA_VERSION)
            require(not validator.is_valid(malformed), 'malformed schema version accepted')
            schema_result['cases'].append({'schema': name, 'meta_schema': 'passed',
                'positive_examples': [str(p.relative_to(HERE)) for p in examples],
                'negative_version': 'rejected', 'schema_sha256': sha(path)})
        probes = [('frozen-probe-write', 'notebook', bad_note), ('final-feedback-adaptation', 'notebook', bad_final)]
        missing = copy.deepcopy(note)
        missing['measurements'] = {}
        probes.append(('missing-notebook-measurements', 'notebook', missing))
        missing_cost = copy.deepcopy(ledger)
        missing_cost['physical_events'][0]['measurements'] = {}
        probes.append(('missing-ledger-measurements', 'cost-ledger', missing_cost))
        lineage = load('examples/notebook-D-complete.json')
        lineage.update(bank_id=None, source_episodes=[], injection=None)
        probes.append(('missing-D-lineage', 'notebook', lineage))
        for status in ['failed', 'interrupted', 'passed']:
            run = load('examples/run-manifest.json')
            run.update(status=status, outcome='complete')
            probes.append((status+'-contradiction', 'run-manifest', run))
        holdout = load('examples/holdout-confirmation.json')
        holdout['not_used_for_selection'] = False
        probes.append(('consulted-holdout', 'holdout-confirmation', holdout))
        final_without_receipt = load('examples/notebook-final-confirmation.json')
        final_without_receipt['holdout_confirmation_id'] = None
        probes.append(('final-without-holdout-confirmation', 'notebook', final_without_receipt))
        unknown = copy.deepcopy(note)
        unknown['measurements']['requests'] = {'value': None, 'unit': 'requests', 'reason': None}
        probes.append(('unknown-without-reason', 'notebook', unknown))
        exact_unknown = copy.deepcopy(note)
        exact_unknown['limit_mode'] = 'steps-and-wall'
        probes.append(('step-mode-missing-primary-step-count', 'notebook', exact_unknown))
        passed_running = load('examples/run-manifest-passed.json')
        passed_running['stop_reason'] = 'running'
        probes.append(('passed-with-running-stop-reason', 'run-manifest', passed_running))
        failed_running = load('examples/run-manifest.json')
        failed_running['stop_reason'] = 'running'
        probes.append(('failed-with-running-stop-reason', 'run-manifest', failed_running))
        no_match_positive = load('examples/notebook-D-no-match.json')
        no_match_positive['retrieval'] = [{'record_id': 'positive-match', 'score': 1.0}]
        probes.append(('no-match-with-positive-score', 'notebook', no_match_positive))
        real_wall = load('examples/conditional-branch-fixtures.json')['record']
        validators['notebook'].validate(real_wall)
        check_note(real_wall)
        schema_result['conditional_positive_cases'] = ['non-synthetic-branch wall-only completed probe with unknown requests; fixture container is synthetic']
        missing_limits = dict(real_wall, limit_mode='not-applicable', network_mode='not-applicable', protocol_freeze_id=None)
        probes.append(('completed-real-probe-missing-limits', 'notebook', missing_limits))
        negative('semantic-no-match-with-positive-score', lambda: check_note(no_match_positive), negatives)
        negative('semantic-completed-probe-missing-limits', lambda: check_note(missing_limits), negatives)
        real_steps = load('examples/conditional-steps-fixture.json')['record']
        validators['notebook'].validate(real_steps)
        s_case = load('examples/notebook-S-continuation.json')
        check_note(s_case)
        exhausted = load('examples/notebook-S-budget-exhausted.json')
        check_note(exhausted)
        check_note(load('examples/notebook-S-cap-before-first-submission.json'))
        check_note(load('examples/notebook-S-before-candidate-failure.json'))
        check_note(load('examples/notebook-setup-interaction-blocked.json'))
        check_note(load('examples/notebook-complete-at-step-cap.json'))
        joined_run = load('examples/run-manifest-passed.json')
        joined_run.update(episode_id=exhausted['episode_id'], candidate=exhausted['graded_candidate'])
        check_note(exhausted, joined_run)
        wrong_run = dict(joined_run, candidate={'id': 'wrong-graded-candidate', 'sha256': '0'*64})
        negative('notebook-run-candidate-mismatch', lambda: check_note(exhausted, wrong_run), negatives)
        running_run = dict(joined_run, status='running', outcome=None)
        negative('terminal-notebook-running-run', lambda: check_note(exhausted, running_run), negatives)
        complete_running = dict(real_wall, stop_reason='running')
        probes.append(('complete-notebook-running', 'notebook', complete_running))
        negative('semantic-complete-notebook-running', lambda: check_note(complete_running), negatives)
        exhausted_missing = copy.deepcopy(exhausted)
        exhausted_missing['continuation'].update(first_candidate=None, final_candidate=None)
        probes.append(('completed-S-cap-skip-missing-candidates', 'notebook', exhausted_missing))
        negative('semantic-S-cap-skip-missing-candidates', lambda: check_note(exhausted_missing), negatives)
        wrong_final = copy.deepcopy(exhausted)
        wrong_final['continuation']['final_candidate'] = {'id': 'wrong-final', 'sha256': '0'*64}
        negative('S-final-not-graded-candidate', lambda: check_note(wrong_final), negatives)
        missing_review = copy.deepcopy(s_case)
        missing_review['continuation'].update(prompt_count=0, prompt_sha256=None)
        probes.append(('S-allowance-only-with-budget', 'notebook', missing_review))
        negative('semantic-S-allowance-only', lambda: check_note(missing_review), negatives)
        for id_, name, value in probes:
            require(not validators[name].is_valid(value), 'schema control accepted: '+id_)
            negatives.append({'id': id_, 'rejected': True, 'diagnostic': f'v{SCHEMA_VERSION} schema contract'})
    links = 0
    for path in HERE.glob('*.md'):
        text = re.sub(r'```.*?```', '', path.read_text(), flags=re.S)
        for url in re.findall(r'(?<!!)\[[^\]]*\]\(([^)]+)\)', text):
            if '://' not in url and not url.startswith('#'):
                require((path.parent/url.split('#')[0]).exists(), 'broken Markdown link '+url)
                links += 1
    result = {'schema_version': SCHEMA_VERSION, 'protocol_id': PROTOCOL,
        'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'command': sys.argv,
        'structural_validation': 'passed', 'schema_validation': schema_result, 'negative_controls': negatives,
        'mechanical_checks': {k: v for k, v in mechanics.items() if k != 'sample_attachment'},
        'derived_allowances': units, 'archive_members_verified': historical_members,
        'local_links_checked': links, 'task_count': len(roster['tasks']),
        'receipt_freshness': 'verified' if check_only else 'newly generated; verify read-only',
        'receipt_exclusions': sorted(EXCLUDED)+['**/__pycache__/**'],
        'scope': 'design/synthetic mechanics only; no paid smoke/runtime qualification or treatment results'}
    result['observed_source_variants'] = observed_source_variants
    result['runtime_policy_checks'] = ['documented helper/default pins', 'noninteractive no-ask/subagent/question policy',
        'host stats omitted without any request', 'private stats PID mismatch rejected', 'fresh tmpfs/canary contract',
        'frozen retrieval table recomputed from actual development briefs']
    if not check_only:
        gates['F2']['status'] = 'closed-for-design' if schema_result['status'] == 'passed' else 'open'
        (HERE/'data/readiness-gates.json').write_text(json.dumps(gates_doc, indent=2)+'\n')
        (HERE/'data/rejection-fixtures.json').write_text(json.dumps({'synthetic': True, 'cases': negatives,
            'mechanics': mechanics['cases']}, indent=2)+'\n')
    result['hashes'] = current_hashes()
    if not check_only:
        (HERE/'data/design-validation.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'hashes'}, indent=2))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-only', action='store_true', help='verify saved receipt first, revalidate without writes')
    validate(parser.parse_args().check_only)
