"""Explicit historical-v1 -> active-v3 schema evolution; old records are never rewritten."""
import copy
import hashlib
import json
from pathlib import Path
import zipfile
from pilot_policy import PROTOCOL, SCHEMA_VERSION, CONTINUATION_PROMPT

HERE = Path(__file__).resolve().parent


def build_schemas(write):
    with zipfile.ZipFile(HERE/'history/baseline-v1.zip') as archive:
        definitions = {name: json.loads(archive.read('baseline-v1/schemas/'+name+'.schema.json'))
                       for name in ['notebook', 'cost-ledger', 'run-manifest']}
        examples = {Path(name).name: json.loads(archive.read(name)) for name in archive.namelist()
                    if name.startswith('baseline-v1/examples/') and name.endswith('.json')}
    text = {'type': 'string', 'minLength': 1}
    nullable_text = {'type': ['string', 'null']}
    ref = {'type': 'object', 'properties': {'id': text, 'sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}},
           'required': ['id', 'sha256'], 'additionalProperties': False}
    additions = {
        'evidence_class': {'enum': ['synthetic', 'smoke', 'pilot-development', 'pilot-confirmation', 'ecological']},
        'network_mode': {'enum': ['not-applicable', 'detective-only', 'shell-net-off', 'egress-allowlist', 'daily-unrestricted']},
        'limit_mode': {'enum': ['wall-only', 'steps-and-wall', 'daily-unrestricted', 'not-applicable']},
        'protocol_freeze_id': nullable_text,
        'stop_reason': {'enum': ['submitted', 'step_cap', 'wall_cap', 'interaction_blocked', 'setup_failure', 'provider_failure', 'interrupted', 'running']}}
    for name, definition in definitions.items():
        definition['properties']['schema_version'] = {'const': SCHEMA_VERSION}
        definition['description'] = 'pilot-v2 schema v3; earlier design/records remain historical'
        if name in ['notebook', 'run-manifest']:
            definition['properties']['outcome']['enum'].append('interaction_blocked')
        if name == 'run-manifest':
            for rule in definition['allOf']:
                outcome_rule = rule.get('then', {}).get('properties', {}).get('outcome', {})
                if 'enum' in outcome_rule:
                    outcome_rule['enum'].append('interaction_blocked')
        if name != 'cost-ledger':
            definition['properties'].update(copy.deepcopy(additions))
            definition['required'] += list(additions)
    notebook = definitions['notebook']
    props = notebook['properties']
    # Notebooks are assessed endpoints, unlike the run manifest's potentially running lifecycle.
    props['stop_reason']['enum'].remove('running')
    props['phase']['enum'] += ['smoke', 'ecological']
    props['memory_status'] = {'enum': ['absent', 'injected', 'no-match', 'setup-failed']}
    props['checkpoint_artifacts'] = {'type': 'array', 'items': ref}
    props['holdout_confirmation_id'] = nullable_text
    props['final_batch_started_at'] = nullable_text
    props['evaluator_sha256'] = ref['properties']['sha256']
    props['runtime_receipt'] = {'anyOf': [ref, {'type': 'null'}]}
    props['graded_candidate'] = {'anyOf': [ref, {'type': 'null'}]}
    continuation = {'type': 'object', 'properties': {
        'prompt_count': {'type': 'integer', 'minimum': 0, 'maximum': 1},
        'prompt_sha256': {'enum': [None, hashlib.sha256(CONTINUATION_PROMPT.encode()).hexdigest()]},
        'remaining_budget_at_first_submission': {'type': 'boolean'}, 'unrecoverable_failure': {'type': 'boolean'},
        'first_submission_occurred': {'type': 'boolean'},
        'first_candidate': {'anyOf': [ref, {'type': 'null'}]}, 'final_candidate': {'anyOf': [ref, {'type': 'null'}]}},
        'required': ['prompt_count', 'prompt_sha256', 'remaining_budget_at_first_submission', 'unrecoverable_failure',
                     'first_submission_occurred', 'first_candidate', 'final_candidate'],
        'additionalProperties': False,
        'allOf': [
            {'if': {'properties': {'prompt_count': {'const': 1}}}, 'then': {'properties': {
                'prompt_sha256': {'const': hashlib.sha256(CONTINUATION_PROMPT.encode()).hexdigest()},
                'first_candidate': ref, 'final_candidate': ref,
                'first_submission_occurred': {'const': True},
                'remaining_budget_at_first_submission': {'const': True}, 'unrecoverable_failure': {'const': False}}}},
            {'if': {'properties': {'prompt_count': {'const': 0}}}, 'then': {
                'properties': {'prompt_sha256': {'type': 'null'}},
                'anyOf': [{'properties': {'remaining_budget_at_first_submission': {'const': False}}},
                          {'properties': {'unrecoverable_failure': {'const': True}}}]}},
            {'if': {'properties': {'first_submission_occurred': {'const': True}}},
             'then': {'properties': {'first_candidate': ref}}},
            {'if': {'properties': {'first_submission_occurred': {'const': False}}},
             'then': {'properties': {'first_candidate': {'type': 'null'}}}}]}
    props['continuation'] = {'anyOf': [continuation, {'type': 'null'}]}
    notebook['required'] += ['memory_status', 'checkpoint_artifacts', 'holdout_confirmation_id', 'final_batch_started_at',
                             'continuation', 'evaluator_sha256', 'runtime_receipt', 'graded_candidate']
    del props['retrieval']['items']['properties']['score']['maximum']  # BM25 scores are not probabilities
    measurements = props['measurements']
    measurements['properties']['steps'] = copy.deepcopy(measurements['properties']['turns'])
    measurements['properties']['steps']['properties']['unit'] = {'const': 'steps'}
    measurements['required'].append('steps')
    measurements['properties']['primary_steps'] = copy.deepcopy(measurements['properties']['steps'])
    measurements['required'].append('primary_steps')
    event_metrics = definitions['cost-ledger']['properties']['physical_events']['items']['properties']['measurements']
    event_metrics['properties']['steps'] = copy.deepcopy(measurements['properties']['steps'])
    event_metrics['required'].append('steps')
    event_metrics['properties']['primary_steps'] = copy.deepcopy(measurements['properties']['primary_steps'])
    event_metrics['required'].append('primary_steps')
    for metric_map in [measurements, event_metrics]:
        for key in ['requests', 'steps', 'primary_steps', 'turns', 'input_tokens', 'output_tokens', 'cached_tokens', 'reasoning_tokens']:
            metric_map['properties'][key]['properties']['value']['type'] = ['integer', 'null']
    notebook['allOf'] = [rule for rule in notebook['allOf'] if not (
        'execution_stage' in rule['if']['properties'] and 'arm' in rule['if']['properties'])]
    for rule in notebook['allOf']:
        stage = rule.get('if', {}).get('properties', {}).get('execution_stage', {})
        if stage.get('const') == 'setup':
            rule['then']['properties']['outcome']['enum'].append('interaction_blocked')
    notebook['allOf'] += [
        {'if': {'properties': {'memory_status': {'const': 'injected'}}}, 'then': {'properties': {
            'arm': {'enum': ['R', 'D', 'P']}, 'bank_id': text, 'source_episodes': {'type': 'array', 'minItems': 1},
            'injection': {'type': 'object'}, 'execution_stage': {'enum': ['injected', 'submitted']}}}},
        {'if': {'properties': {'memory_status': {'const': 'no-match'}}}, 'then': {'properties': {
            'arm': {'enum': ['R', 'D']}, 'bank_id': text, 'source_episodes': {'maxItems': 0}, 'injection': {'type': 'null'},
            'retrieval': {'items': {'properties': {'score': {'maximum': 0}}}}}}},
        {'if': {'properties': {'arm': {'enum': ['R', 'D']}, 'execution_stage': {'enum': ['injected', 'submitted']}}},
         'then': {'properties': {'memory_status': {'enum': ['injected', 'no-match']}}}},
        {'if': {'properties': {'phase': {'const': 'final'}}}, 'then': {'properties': {
            'holdout_confirmation_id': text, 'final_batch_started_at': text,
            'evidence_class': {'enum': ['synthetic', 'pilot-confirmation']}}}},
        {'if': {'properties': {'phase': {'const': 'smoke'}}}, 'then': {'properties': {
            'arm': {'const': 'N'}, 'evidence_class': {'enum': ['synthetic', 'smoke']}}}},
        {'if': {'properties': {'phase': {'const': 'ecological'}}}, 'then': {'properties': {
            'arm': {'const': 'P'}, 'evidence_class': {'enum': ['synthetic', 'ecological']}}}}]
    notebook['allOf'].append({'if': {'properties': {'limit_mode': {'const': 'steps-and-wall'}}},
        'then': {'properties': {'measurements': {'properties': {'primary_steps': {
            'properties': {'value': {'type': 'integer'}}}}}}}})
    notebook['allOf'].append({'if': {'properties': {'synthetic': {'const': False},
        'phase': {'enum': ['probe', 'final']}, 'outcome': {'const': 'complete'}}},
        'then': {'properties': {'protocol_freeze_id': text,
            'limit_mode': {'enum': ['wall-only', 'steps-and-wall']},
            'runtime_receipt': ref,
            'network_mode': {'enum': ['detective-only', 'shell-net-off', 'egress-allowlist']},
            'evidence_class': {'enum': ['pilot-development', 'pilot-confirmation']}}}})
    notebook['allOf'] += [
        {'if': {'properties': {'synthetic': {'const': False}}},
         'then': {'properties': {'evidence_class': {'not': {'const': 'synthetic'}}}}},
        {'if': {'properties': {'synthetic': {'const': False}, 'phase': {'const': 'probe'}}},
         'then': {'properties': {'evidence_class': {'const': 'pilot-development'}}}},
        {'if': {'properties': {'synthetic': {'const': False}, 'phase': {'const': 'smoke'},
                              'execution_stage': {'enum': ['injected', 'submitted']}}},
         'then': {'properties': {'limit_mode': {'enum': ['wall-only', 'steps-and-wall']},
             'network_mode': {'enum': ['detective-only', 'shell-net-off', 'egress-allowlist']}, 'runtime_receipt': ref}}},
        {'if': {'properties': {'synthetic': {'const': False}, 'phase': {'const': 'ecological'}, 'outcome': {'const': 'complete'}}},
         'then': {'properties': {'limit_mode': {'enum': ['daily-unrestricted', 'wall-only', 'steps-and-wall']},
             'network_mode': {'enum': ['daily-unrestricted', 'detective-only', 'shell-net-off', 'egress-allowlist']}}}},
        {'if': {'properties': {'arm': {'const': 'S'}, 'execution_stage': {'enum': ['injected', 'submitted']}}},
         'then': {'properties': {'continuation': continuation}}},
        {'if': {'properties': {'arm': {'enum': ['N', 'R', 'D']}}}, 'then': {'properties': {'continuation': {'type': 'null'}}}}]
    notebook['allOf'] += [
        {'if': {'properties': {'outcome': {'const': 'complete'}}}, 'then': {'properties': {
            'stop_reason': {'enum': ['submitted', 'step_cap', 'wall_cap']}, 'graded_candidate': ref}}},
        {'if': {'properties': {'execution_stage': {'const': 'submitted'}}},
         'then': {'properties': {'graded_candidate': ref}}},
        {'if': {'properties': {'outcome': {'const': 'interaction_blocked'}}},
         'then': {'properties': {'stop_reason': {'const': 'interaction_blocked'}}}},
        {'if': {'properties': {'stop_reason': {'const': 'interaction_blocked'}}},
         'then': {'properties': {'outcome': {'const': 'interaction_blocked'}}}},
        {'if': {'properties': {'arm': {'const': 'S'}}, 'anyOf': [
            {'properties': {'execution_stage': {'const': 'submitted'}}},
            {'properties': {'outcome': {'const': 'complete'}}}]},
         'then': {'properties': {'continuation': {'type': 'object', 'properties': {'final_candidate': ref}},
                                 'graded_candidate': ref}}}]
    definitions['run-manifest']['allOf'] += [
        {'if': {'properties': {'status': {'const': 'running'}}},
         'then': {'properties': {'stop_reason': {'const': 'running'}}}},
        {'if': {'properties': {'status': {'const': 'passed'}}},
         'then': {'properties': {'stop_reason': {'enum': ['submitted', 'step_cap', 'wall_cap']}}}},
        {'if': {'properties': {'status': {'const': 'interrupted'}}},
         'then': {'properties': {'stop_reason': {'const': 'interrupted'}}}},
        {'if': {'properties': {'status': {'const': 'failed'}}},
         'then': {'properties': {'stop_reason': {'enum': ['submitted', 'step_cap', 'wall_cap', 'interaction_blocked', 'setup_failure', 'provider_failure']}}}}]
    for name, definition in definitions.items():
        write(f'schemas/{name}.schema.json', definition)
    fake_ref = examples['run-manifest.json']['input_closure'][0]
    for filename, value in examples.items():
        value.update(schema_version=2, protocol_id='pilot-v1')
        if filename.startswith(('notebook', 'run-manifest')):
            value.update(evidence_class='synthetic', network_mode='not-applicable', limit_mode='not-applicable',
                         protocol_freeze_id=None, stop_reason='setup_failure')
            if filename.startswith('run-manifest'):
                value['stop_reason'] = {'passed': 'submitted', 'running': 'running', 'interrupted': 'interrupted'}.get(value['status'], 'setup_failure')
            else:
                value.update(memory_status='injected' if value['injection'] else
                    ('setup-failed' if value['arm'] in ['R', 'D'] else 'absent'),
                    checkpoint_artifacts=[], holdout_confirmation_id=None, final_batch_started_at=None,
                    continuation=None, runtime_receipt=None, evaluator_sha256=fake_ref['sha256'],
                    graded_candidate=fake_ref if value['execution_stage'] == 'submitted' or value['outcome'] == 'complete' else None)
                value['measurements']['steps'] = {'value': None, 'unit': 'steps', 'reason': 'synthetic unknown'}
                value['measurements']['primary_steps'] = {'value': None, 'unit': 'steps', 'reason': 'synthetic unknown'}
                if value['outcome'] == 'complete':
                    value['stop_reason'] = 'submitted'
        if filename == 'cost-ledger.json':
            value['workload_mix'] = '2/5 same-repository near transfer; 3/5 cross-repository transfer'
            for event in value['physical_events']:
                event['measurements']['steps'] = {'value': None, 'unit': 'steps', 'reason': 'synthetic unknown'}
                event['measurements']['primary_steps'] = {'value': None, 'unit': 'steps', 'reason': 'synthetic unknown'}
        write('examples/'+filename, value)
    no_match = copy.deepcopy(examples['notebook-D-complete.json'])
    no_match.update(schema_version=2, protocol_id='pilot-v1', evidence_class='synthetic', network_mode='not-applicable',
        limit_mode='not-applicable', protocol_freeze_id='synthetic-freeze', stop_reason='submitted',
        memory_status='no-match', checkpoint_artifacts=[], holdout_confirmation_id=None,
        injection=None, source_episodes=[], final_batch_started_at=None)
    no_match['measurements']['steps'] = {'value': None, 'unit': 'steps', 'reason': 'synthetic unknown'}
    write('examples/notebook-D-no-match.json', no_match)
    final = copy.deepcopy(no_match)
    final.update(phase='final', evidence_class='pilot-confirmation', holdout_confirmation_id='synthetic-holdout-renewed',
                 task_id='FINAL-near-grammar-v1', evaluator_id='synthetic-final',
                 final_batch_started_at='2026-12-01T02:00:00Z')
    write('examples/notebook-final-confirmation.json', final)
    for phase, arm, evidence in [('smoke', 'N', 'smoke'), ('ecological', 'P', 'ecological')]:
        value = copy.deepcopy(no_match)
        value.update(phase=phase, arm=arm, memory_status='absent', bank_id=None, representation='none',
                     evidence_class=evidence, protocol_freeze_id=None,
                      task_id='G01' if phase == 'smoke' else 'DAILY01')
        value.update(network_mode='detective-only' if phase == 'smoke' else 'daily-unrestricted',
                     limit_mode='wall-only' if phase == 'smoke' else 'daily-unrestricted', runtime_receipt=fake_ref)
        write('examples/notebook-'+phase+'.json', value)
    holdout = {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'type': 'object',
        'properties': {'schema_version': {'const': SCHEMA_VERSION}, 'synthetic': {'type': 'boolean'}, 'protocol_id': text,
            'confirmation_id': text, 'operator': text, 'confirmed_at': text,
            'initial_confirmation_id': nullable_text,
            'stage': {'enum': ['before-future-calibration', 'before-final-batch']},
            'sealed_manifest': ref, 'public_contracts': {'type': 'array', 'minItems': 1, 'items': ref},
            'not_run_by_solver': {'const': True}, 'not_used_for_selection': {'const': True},
            'excluded_from_construction': {'const': True}, 'path_visibility_receipt': ref},
        'additionalProperties': False}
    holdout['required'] = list(holdout['properties'])
    holdout['allOf'] = [
        {'if': {'properties': {'stage': {'const': 'before-future-calibration'}}},
         'then': {'properties': {'initial_confirmation_id': {'type': 'null'}}}},
        {'if': {'properties': {'stage': {'const': 'before-final-batch'}}},
         'then': {'properties': {'initial_confirmation_id': text}}}]
    write('schemas/holdout-confirmation.schema.json', holdout)
    fake_ref = examples['run-manifest.json']['input_closure'][0]
    grader_control = {'type': 'object', 'properties': {
        'candidate_sha256': ref['properties']['sha256'], 'status': {'enum': ['pass', 'semantic_rejection']}, 'evidence': ref},
        'required': ['candidate_sha256', 'status', 'evidence'], 'additionalProperties': False}
    controls = {'type': 'object', 'properties': {}, 'required': ['correct', 'preserving', 'intended_fault'], 'additionalProperties': False}
    for role, status in [('correct', 'pass'), ('preserving', 'pass'), ('intended_fault', 'semantic_rejection')]:
        controls['properties'][role] = copy.deepcopy(grader_control)
        controls['properties'][role]['properties']['status'] = {'const': status}
    manifest_schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'type': 'object',
        'properties': {'schema_version': {'const': SCHEMA_VERSION}, 'synthetic': {'type': 'boolean'}, 'protocol_id': text,
            'manifest_id': text, 'public_contracts': {'type': 'array', 'minItems': 1, 'items': ref},
            'instances': {'type': 'array', 'minItems': 1, 'items': {'type': 'object',
                'properties': {'task_id': text, 'instance_sha256': ref['properties']['sha256'],
                    'start_sha256': ref['properties']['sha256'], 'public_contract': ref,
                    'grader': ref, 'grader_controls': controls, 'retrieval_mapping_receipt': ref},
                'required': ['task_id', 'instance_sha256', 'start_sha256', 'public_contract', 'grader', 'grader_controls',
                             'retrieval_mapping_receipt'], 'additionalProperties': False}}},
        'required': ['schema_version', 'synthetic', 'protocol_id', 'manifest_id', 'public_contracts', 'instances'],
        'additionalProperties': False}
    write('schemas/sealed-holdout-manifest.schema.json', manifest_schema)
    contract_ref = dict(fake_ref, id='synthetic:grammar-contract')
    manifest = {'schema_version': SCHEMA_VERSION, 'synthetic': True, 'protocol_id': PROTOCOL,
        'manifest_id': 'synthetic-final-manifest', 'public_contracts': [contract_ref],
        'instances': [{'task_id': final['task_id'], 'instance_sha256': fake_ref['sha256'],
                       'start_sha256': final['start_sha256'], 'public_contract': contract_ref,
                       'grader': dict(fake_ref, id=final['evaluator_id']),
                       'grader_controls': {role: {'candidate_sha256': hashlib.sha256(('synthetic-'+role).encode()).hexdigest(), 'status': status, 'evidence': fake_ref}
                           for role, status in [('correct', 'pass'), ('preserving', 'pass'), ('intended_fault', 'semantic_rejection')]},
                       'retrieval_mapping_receipt': dict(fake_ref, id='synthetic-private-final-mapping')}]}
    write('examples/sealed-holdout-manifest.json', manifest)
    manifest_ref = {'id': manifest['manifest_id'],
        'sha256': hashlib.sha256((json.dumps(manifest, indent=2)+'\n').encode()).hexdigest()}
    initial_holdout = {'schema_version': 2, 'synthetic': True, 'protocol_id': 'pilot-v1',
        'confirmation_id': 'synthetic-holdout', 'operator': 'synthetic-operator', 'confirmed_at': '2026-12-01T00:00:00Z',
        'initial_confirmation_id': None,
        'stage': 'before-future-calibration', 'sealed_manifest': manifest_ref, 'public_contracts': [contract_ref],
        'not_run_by_solver': True, 'not_used_for_selection': True, 'excluded_from_construction': True,
        'path_visibility_receipt': fake_ref}
    write('examples/holdout-confirmation.json', initial_holdout)
    renewed = copy.deepcopy(initial_holdout)
    renewed.update(confirmation_id='synthetic-holdout-renewed', stage='before-final-batch',
                   confirmed_at='2026-12-01T01:00:00Z', initial_confirmation_id=initial_holdout['confirmation_id'])
    write('examples/holdout-confirmation-renewed.json', renewed)
    actual_wall = copy.deepcopy(examples['notebook-D-complete.json'])
    actual_wall.update(schema_version=2, protocol_id='pilot-v1', synthetic=False, evidence_class='pilot-development',
        network_mode='detective-only', limit_mode='wall-only', protocol_freeze_id='synthetic-freeze',
        stop_reason='submitted', memory_status='injected', checkpoint_artifacts=[], holdout_confirmation_id=None,
        final_batch_started_at=None, runtime_receipt=fake_ref)
    # This fixture is illustrative even though its synthetic flag is false: it tests the real-record branch.
    actual_wall['observations'] = 'Synthetic schema fixture exercising non-synthetic conditional validation, not a run.'
    actual_wall['measurements']['steps'] = {'value': None, 'unit': 'steps', 'reason': 'fixture unknown'}
    write('examples/conditional-branch-fixtures.json', {'synthetic': True,
        'scope': 'schema branch test container, not experimental data; nested record deliberately sets synthetic=false',
        'record': actual_wall})
    steps_case = copy.deepcopy(actual_wall)
    steps_case['limit_mode'] = 'steps-and-wall'
    steps_case['measurements']['primary_steps'] = {'value': 12, 'unit': 'steps', 'reason': None}
    write('examples/conditional-steps-fixture.json', {'synthetic': True, 'record': steps_case})
    s_case = copy.deepcopy(no_match)
    s_case.update(arm='S', representation='none', memory_status='absent', bank_id=None, source_episodes=[],
        retrieval=[], injection=None, continuation={
            'prompt_count': 1, 'prompt_sha256': hashlib.sha256(CONTINUATION_PROMPT.encode()).hexdigest(),
            'remaining_budget_at_first_submission': True, 'unrecoverable_failure': False, 'first_submission_occurred': True,
            'first_candidate': dict(fake_ref, id='synthetic-first-candidate'), 'final_candidate': fake_ref})
    write('examples/notebook-S-continuation.json', s_case)
    exhausted = copy.deepcopy(s_case)
    exhausted['stop_reason'] = 'wall_cap'
    exhausted['continuation'].update(prompt_count=0, prompt_sha256=None, remaining_budget_at_first_submission=False)
    write('examples/notebook-S-budget-exhausted.json', exhausted)
    before_first = copy.deepcopy(exhausted)
    before_first['continuation'].update(first_submission_occurred=False, first_candidate=None)
    write('examples/notebook-S-cap-before-first-submission.json', before_first)
    no_candidate = copy.deepcopy(examples['notebook.json'])
    no_candidate.update(arm='S', outcome='infrastructure_failure', stop_reason='setup_failure', continuation=None,
                        execution_stage='setup', graded_candidate=None)
    write('examples/notebook-S-before-candidate-failure.json', no_candidate)
    interaction = copy.deepcopy(examples['notebook.json'])
    interaction.update(outcome='interaction_blocked', stop_reason='interaction_blocked', execution_stage='setup',
                       limit_mode='wall-only', network_mode='detective-only', runtime_receipt=fake_ref)
    write('examples/notebook-setup-interaction-blocked.json', interaction)
    step_complete = copy.deepcopy(examples['notebook-R-complete.json'])
    step_complete.update(stop_reason='step_cap', limit_mode='steps-and-wall')
    step_complete['measurements']['primary_steps'] = {'value': 20, 'unit': 'steps', 'reason': None}
    write('examples/notebook-complete-at-step-cap.json', step_complete)
