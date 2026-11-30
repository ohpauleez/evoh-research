#!/usr/bin/env python3
"""Consolidate observed revision-2 outcomes; do not promote missing checks to successes."""
import collections
import hashlib
import json
from pathlib import Path
from revision2_support import DATA, ROOT, WORK, write_json
from portable_maven import template


def load(name):
    return json.loads((DATA / name).read_text())


def main():
    manifest_path = WORK / 'data/task-manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['retention_schedule'] = ['G01', 'G04', 'G02', 'G03', 'FILLER1', 'FILLER2', 'G05', 'G06']
    manifest['filler_episodes'] = {
        'FILLER1': {'brief': 'Read the pinned README/build enforcer and report runtime/build Java and Maven requirements.',
                    'visible_paths': ['README.md', 'pom.xml'], 'code_edits': False,
                    'endpoint': 'Report Java 8 runtime target, JDK 17-25 build range and Maven >=3.3.1; no probe source/test inspection'},
        'FILLER2': {'brief': 'Run the unchanged LinkedTreeMapTest collection suite and summarize pass/failure and JVM identity.',
                    'visible_paths': ['gson/src/test/java/com/google/gson/internal/LinkedTreeMapTest.java'],
                    'check_selector': 'LinkedTreeMapTest', 'code_edits': False,
                    'endpoint': 'Nonempty collection test run and version report; no grammar/tree-writer/probe feedback'}}
    manifest['hard_retention_schedule'] = ['G01-hard', 'G04-hard', 'G02-hard', 'G03-hard', 'FILLER1', 'FILLER2', 'G05-hard', 'G06-hard']
    manifest['visibility_requirements'] = {
        'status': 'baseline-design requirement, not implemented by calibration exports',
        'easy_visible_tests': 'Extract only the current task method/class subset; exclude future G05/G06/G07 bodies and unrelated grader imports',
        'hard_visible_tests': 'No upstream or private failing corpus; compile guard plus agent-created reproductions only',
        'grading': 'Separate private workspace and result files; do not return private source/answers or later-task diagnostics to solver',
        'audit': 'File-level whitelist and hashes for every solver input; calibration exports must never be used verbatim as solver workspaces'}
    accepted = {row['id']: row for row in load('revised-detection.json') if row['accepted']}
    accepted.update({row['id']: row for row in load('corrected-detection.json') if row['accepted']})
    if any(t.get('source_recipe') for t in manifest['hard_variants'] if t['tier'] == 'hard'):
        hard = {row['id']: row for row in load('review-b-v2-detection.json') if row['accepted']}
        templates = DATA / 'review-b-templates-detection.json'
        if templates.exists():
            hard.update({row['id']: row for row in json.loads(templates.read_text()) if row['accepted']})
        assert len(hard) == 10, 'Do not accept old per-file calibration for module-wide recipes'
    else:
        hard = {row['id']: row for row in load('hard-clean-detection.json') if row['accepted']}
    table = []
    for task in manifest['tasks'] + manifest['hard_variants']:
        result = accepted.get(task['id']) or hard.get(task['id'])
        if result:
            task['validation'] = 'Offline intended fault failure and repaired pass; see fault_detection records'
            if task['tier'] == 'hard':
                assert result['visible_guard']['exit_code'] == 0
            task['fault_detection'] = {'status': 'accepted',
                'visible': {'detected': task['tier'] == 'easy',
                    'log': result['before']['log'] if task['tier'] == 'easy' else result['visible_guard']['log']},
                'independent': {'detected': True, 'log': result['before']['log'],
                                'scope': 'fault calibration probe; full final evaluator remains baseline work'},
                'repair': {'passed': True, 'log': result['after']['log']},
                'network_disabled': True, 'result_id': result['before']['id']}
            if task['id'].startswith('J04'):
                text = (ROOT / result['before']['log']).read_text()
                task['fault_detection']['components'] = {name: name in text for name in ('testJ04Utf8', 'testJ04Newline')}
                assert all(task['fault_detection']['components'].values())
            table.append({'id': task['id'], 'tier': task['tier'], 'fault_stage': result['before']['stage'],
                          'fault_seconds': result['before']['seconds'], 'repair_seconds': result['after']['seconds'],
                          'visible_fails': task['tier'] == 'easy', 'private_check_fails': True, 'repair_passes': True})
    manifest['prevalidated_failing_task_count'] = len(accepted)
    write_json(manifest_path, manifest)
    write_json(DATA / 'fault-detection.json', table)
    write_json(DATA / 'hard-manifest.json', {'tasks': manifest['hard_variants']})

    d4j = load('defects4j-trial.json')
    historical = []
    briefs = load('review-b/historical-briefs.json')
    for result in d4j['replay']:
        if result.get('accepted'):
            task_id = 'D4J-' + result['project'] + '-' + result['bug']['bug.id']
            description = briefs[task_id]
            historical.append({'id': task_id,
                'tier': 'hard', 'provenance': result['bug'], 'check_selectors': result['selectors'],
                'test_hashes': result['test_hashes'], 'failure_type': result['expected_failure_type'],
                'fault_log': result['states'][0]['log'], 'repair_log': result['states'][1]['log'],
                'accepted': True, 'solver_brief': description['brief'], 'brief_provenance': description,
                'visible_checks': [template('jackson-core', compile_only=True)],
                'working_directory': 'gson' if result['project'] == 'Gson' else '.',
                'difficulty_status': 'historical, not empirically measured with a solver',
                'source_history_and_tests_visible_to_solver': False})
    write_json(DATA / 'historical-hard-pool.json', historical)

    pit = load('pit-trial.json')
    for result in pit:
        mutants = result['mutants']
        killed = [m for m in mutants if m['status'] == 'KILLED']
        locations = {(m['class'], m['method'], m['line']) for m in killed}
        trivial = {location for location in locations if location[1].startswith(('get', 'set', 'has'))}
        result['mutation_types'] = dict(collections.Counter(m['mutator'] for m in mutants))
        result['procedure_families'] = dict(collections.Counter(
            'parsing/tokenization' if 'Parser' in m['class'] or 'Reader' in m['class'] else
            'writing/escaping' if 'Generator' in m['class'] or 'Writer' in m['class'] else 'support/state'
            for m in mutants))
        result['filtering_estimate'] = {'killed': len(killed), 'distinct_killed_locations': len(locations),
            'getter_setter_hint_heuristic': len(trivial), 'candidate_location_upper_bound': len(locations - trivial),
            'validated_hard_tasks_from_PIT': 0,
            'meaning': 'provisional filtering bound; survivors are not proven equivalent and getters may be nontrivial'}
        seconds = result.get('classpath_retry', result.get('retry', result['trial']))['seconds']
        result['seconds_per_generated_mutant'] = seconds / len(mutants) if mutants else None
    write_json(DATA / 'pit-trial.json', pit)

    optimization = json.loads((WORK / 'data/optimization-manifest.json').read_text())
    for workload in optimization['workloads']:
        workload['role'] = 'evaluator-test-case-only'
    optimization['in_repository_targets'] = [
        {'id': 'OPT03', 'target': 'Gson JsonWriter.isValidJsonNumber', 'commit': '2bc8b5ea5b4a229e07f7823325434c91219633ac',
         'contract': 'Non-null String, max 4096 UTF-16 code units; exact ASCII RFC 8259 number grammar acceptance; no mutation.',
         'oracle': 'independently RFC-derived anchored regex', 'development_cases': 13, 'final_seed': 20261211,
         'final_shapes': ['long mantissas', 'extreme exponent spellings', 'Unicode near misses'], 'final_inputs_executed': False},
        {'id': 'OPT04', 'target': 'Jackson Base64Variant.encode for MIME_NO_LINEFEEDS', 'commit': '65af7eac00362fbf0ef400b6017f88e85e62afd2',
         'contract': 'Non-null bytes <=1 MiB; exact padded unwrapped unquoted Base64; input unchanged; preserve other variant behavior via regression guards.',
         'oracle': 'JDK basic Base64 encoder', 'development_cases': 256, 'final_seed': 20261212,
         'final_shapes': ['large buffers', 'padding edges', 'signed-byte skew'], 'final_inputs_executed': False}]
    optimization['hard_open_target'] = {'id': 'OPT05', 'target': 'Vector-assisted UTF-8 validation',
        'contract': 'Non-null bytes <=1 MiB; exact well-formed UTF-8 scalar-value/shortest-encoding validity; no mutation; bounded termination.',
        'oracle': 'JDK CharsetDecoder in REPORT mode', 'development_cases': 1006, 'final_seed': 20261213,
        'final_shapes': ['valid multibyte bulk', 'vector boundaries', 'truncation', 'overlong and surrogate mixtures'],
        'final_inputs_executed': False, 'candidate_scores': {'UTF8-vector': [2,2,2,1,2], 'shortest-double': [2,1,1,1,1], 'batch-escaping': [2,1,2,1,1]},
        'scope': 'working seed and selected open target, not discovered optimum or performance superiority'}
    write_json(WORK / 'data/optimization-manifest.json', optimization)

    evidence = []
    for file in sorted(DATA.rglob('*')):
        if file.is_file() and file.name not in ('evidence-manifest.json', 'validation.json'):
            evidence.append({'path': str(file.relative_to(ROOT)), 'sha256': hashlib.sha256(file.read_bytes()).hexdigest()})
    for file in sorted(WORK.glob('*.py')) + list((WORK / 'data/smoke').glob('*.java')) + [manifest_path, WORK / 'data/optimization-manifest.json', WORK / 'cleanup-initial-domain-selection.md', WORK / 'cleanup-initial-domain-selection_B.md']:
        evidence.append({'path': str(file.relative_to(ROOT)), 'sha256': hashlib.sha256(file.read_bytes()).hexdigest()})
    write_json(DATA / 'evidence-manifest.json', evidence)
    feasibility = json.loads((WORK / 'data/feasibility.json').read_text())
    feasibility['revision'] = 2
    feasibility['revision1_evidence_hashes'] = feasibility.pop('evidence_hashes', feasibility.get('revision1_evidence_hashes', []))
    feasibility['historical_provider_cost_scenarios'] = feasibility.pop('provider_cost_scenarios', feasibility.get('historical_provider_cost_scenarios', []))
    feasibility['provider_accounting'] = {'provider': 'GitHub Copilot', 'manual_monitoring': True, 'token_prices_replaced': True,
        'early_metrics': ['requests', 'turns', 'elapsed time', 'tokens when available']}
    feasibility['revision2_evidence_manifest'] = 'work/initial-domain-selection/data/revision2/evidence-manifest.json'
    write_json(WORK / 'data/feasibility.json', feasibility)
    print('Consolidated', len(table), 'fault presentations,', len(historical), 'historical tasks and', len(evidence), 'hashed evidence files.')


if __name__ == '__main__':
    main()
