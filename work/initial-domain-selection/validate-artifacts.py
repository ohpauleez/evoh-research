#!/usr/bin/env python3
"""Validate pilot identities, traceability and declared split boundaries, not research effects."""
import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'work/initial-domain-selection'
DATA = WORK / 'data'
ARCHIVE = ROOT / 'references/papers/initial-domain-selection'


def main():
    if json.loads((DATA / 'task-manifest.json').read_text()).get('revision', 1) >= 2:
        validate_revision2()
        return
    json_paths = list(DATA.rglob('*.json')) + [ARCHIVE / 'manifest.json']
    for path in json_paths:
        json.loads(path.read_text())
    for path in WORK.glob('*.py'):
        ast.parse(path.read_text(), filename=str(path))
    candidates = json.loads((DATA / 'repository-candidates.json').read_text())['candidates']
    roles = [role for candidate in candidates for role in candidate['roles']]
    for role in ('daily-anchor', 'controlled-source', 'controlled-transfer'):
        assert roles.count(role) == 1, role
    selected = [candidate for candidate in candidates if any(role.startswith('controlled-') for role in candidate['roles'])]
    assert len({candidate['repository'] for candidate in selected}) == 2
    for candidate in selected:
        actual = subprocess.check_output(['git', '-C', 'references/projects/' + candidate['repository'],
                                          'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        assert actual == candidate['commit'], (actual, candidate['commit'])
    tasks = json.loads((DATA / 'task-manifest.json').read_text())
    ids = [task['id'] for task in tasks['tasks']]
    assert len(ids) == len(set(ids)) == 12
    expected_splits = {'development': 4, 'retention': 2, 'changed-fact': 1, 'recovery': 1, 'transfer': 4}
    for split, count in expected_splits.items():
        assert sum(task['split'] == split for task in tasks['tasks']) == count, split
    required = ['id', 'repository', 'commit', 'module', 'brief', 'provenance_type', 'procedures',
                'starting_state', 'allowed_edits', 'reset_command', 'visible_checks', 'independent_check',
                'split', 'estimate', 'validation', 'answer_material_exposure']
    for task in tasks['tasks']:
        assert all(task.get(field) for field in required), task['id']
        assert task['starting_state']['base_commit'] == task['commit']
        assert not task['starting_state']['depends_on_previous_agent_success']
        if task['starting_state']['overlay']:
            path = ROOT / task['starting_state']['overlay']
            assert hashlib.sha256(path.read_bytes()).hexdigest() == task['starting_state']['overlay_sha256']
    assert len(tasks['daily_backlog']) >= 3
    assert tasks['prevalidated_failing_task_count'] == 1
    workloads = json.loads((DATA / 'optimization-manifest.json').read_text())['workloads']
    assert len(workloads) == len({workload['id'] for workload in workloads}) == 2
    assert len({workload['final_seed'] for workload in workloads}) == 2
    for workload in workloads:
        assert workload['final_seed'] != workload['development_seed']
        assert not workload['final_inputs_executed']
        assert workload['contract'] and workload['oracle'] and workload['negative_control']
    matrix = (WORK / 'evaluation-boundaries.md').read_text()
    for prefix, count in [('H', 9), ('A', 6), ('E', 8)]:
        for number in range(1, count + 1):
            assert re.search(r'^\| ' + prefix + str(number) + r' \|', matrix, re.M)
    records = json.loads((ARCHIVE / 'manifest.json').read_text())
    urls = [row['url'] for row in records]
    assert len(urls) == len(set(urls))
    sources = {row['source'] for row in records}
    assert sources == {f'D{i:02d}' for i in range(1, 12)}, sources
    good = [row for row in records if 'path' in row]
    for row in good:
        assert hashlib.sha256((ROOT / row['path']).read_bytes()).hexdigest() == row['sha256'], row['path']
    feasibility = json.loads((DATA / 'feasibility.json').read_text())
    for row in feasibility['runs']:
        assert (ROOT / row['archived_log']).is_file(), row['id']
        assert row['exit_code'] == (1 if row['id'] == 'G01-visible-check' else 0), row['id']
    for row in feasibility['evidence_hashes']:
        assert hashlib.sha256((ROOT / row['path']).read_bytes()).hexdigest() == row['sha256'], row['path']
    for path in list(WORK.glob('*.md')) + [ARCHIVE / 'README.md']:
        text = re.sub(r'```.*?```', '', path.read_text(), flags=re.S)
        for target in re.findall(r'\]\(([^)]+)\)', text):
            if '://' not in target and not target.startswith('#'):
                assert (path.parent / target.split('#', 1)[0]).exists(), (path, target)
    result = {'status': 'PASS', 'json_files': len(json_paths), 'tasks': len(ids), 'workloads': len(workloads),
              'archive_hashes_checked': len(good), 'http_gaps_retained': len(records) - len(good),
              'command_records_checked': len(feasibility['runs']), 'evidence_hashes_checked': len(feasibility['evidence_hashes']),
              'scope': 'artifact consistency, hashes and declared boundaries; not task validity, independence enforcement or hypothesis efficacy'}
    (DATA / 'validation.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))


def validate_revision2():
    """Validate concrete rejection/repair evidence and scope, not hypothesis efficacy."""
    r2 = DATA / 'revision2'
    paths = list(DATA.rglob('*.json'))
    for path in paths:
        json.loads(path.read_text())
    for path in WORK.glob('*.py'):
        ast.parse(path.read_text(), filename=str(path))
    manifest = json.loads((DATA / 'task-manifest.json').read_text())
    tasks = manifest['tasks']
    assert len(tasks) == len({t['id'] for t in tasks}) == 12
    assert len(manifest['hard_variants']) == 11
    standalone_hard = json.loads((r2 / 'hard-manifest.json').read_text())['tasks']
    assert standalone_hard == manifest['hard_variants'], 'Standalone hard manifest differs from canonical variants'
    recipes = {}
    for task in tasks + manifest['hard_variants']:
        assert len(task['allowed_edits']) == len(set(task['allowed_edits'])), task['id']
        for command in task.get('visible_checks', []):
            assert str(ROOT) not in command and '${MAVEN_HOME' in command and '${MAVEN_REPO' in command, 'Unsafe solver command on ' + task['id']
            assert "'${MAVEN" not in command and "local=$MAVEN_REPO'" not in command
        overlay = task['starting_state'].get('overlay')
        if not overlay or task['tier'] == 'excluded-hard-variant':
            assert task['tier'] in ('hard-candidate', 'excluded-hard-variant')
            continue
        assert hashlib.sha256((ROOT / overlay).read_bytes()).hexdigest() == task['starting_state']['overlay_sha256']
        check = task['fault_detection']
        assert check['status'] == 'accepted', task['id']
        before = json.loads((ROOT / check['independent']['log']).with_suffix('.json').read_text())
        after = json.loads((ROOT / check['repair']['log']).with_suffix('.json').read_text())
        assert before['network_disabled'] and after['network_disabled']
        assert before['stage'] == ('expected-jvm-startup-fault' if task['id'] == 'G08' else 'test-failure')
        assert after['exit_code'] == 0 and any(re.search(r'Tests run: [1-9]', s) for s in after['test_summaries'])
        assert before['command'] == after['command']
        visible = json.loads((ROOT / check['visible']['log']).with_suffix('.json').read_text())
        assert check['visible']['detected'] == (task['tier'] == 'easy')
        assert visible['exit_code'] == (0 if task['tier'] == 'hard' else 1)
        if task['id'].startswith('J04'):
            assert all(check['components'].values())
        if task['tier'] == 'hard':
            assert task['hint_audit']['comments_removed']
            assert task['solver_excluded_paths'] and 'agent-tests/' in task['allowed_edits']
            recipe = task['source_recipe']
            reference = json.loads((ROOT / recipe['manifest']).read_text())
            assert reference['tree_sha256'] == recipe['tree_sha256']
            assert reference['files'] and len(reference['files']) > 50
            assert task['repository'] not in recipes or recipes[task['repository']] == recipe
            recipes[task['repository']] = recipe
            result_file = r2 / 'review-b-v2-detection.json'
            results = {r['id']: r for r in json.loads(result_file.read_text())}
            templates = r2 / 'review-b-templates-detection.json'
            if templates.exists():
                results.update({r['id']: r for r in json.loads(templates.read_text()) if r['accepted']})
            result = results[task['id']]
            assert result['source_recipe']['tree_sha256'] == reference['tree_sha256']
            assert result['source_recipe']['files'] == reference['files']
            assert result['before']['workspace_outside_project'] and result['after']['workspace_outside_project']
            assert '/usr' not in result['before']['actual_command']
            assert not any(p.endswith('-hints.patch') for p in task.get('scaffold_patches', []))
        for command in task.get('visible_checks', []):
            assert str(ROOT) not in command and '${MAVEN_HOME' in command and '${MAVEN_REPO' in command
            assert "'${MAVEN" not in command and "local=$MAVEN_REPO'" not in command
    for task in tasks:
        if task['split'] == 'retention':
            assert task['provenance'] == 'project-authored'
            protocol = task['retention_protocol']
            assert protocol['adaptation_during_probe'] == 'frozen'
            positions = [manifest['retention_schedule'].index(i) for i in protocol['learned_in']]
            delay = manifest['retention_schedule'].index(task['id']) - max(positions) - 1
            assert delay >= protocol['intervening_tasks_min'] >= 2
        if task['split'] == 'changed-fact':
            assert task['outdated_fact']['origin'] and task['outdated_fact']['endpoint']
    assert all(d['usage'] == 'daily-only' for d in manifest['daily_backlog'])
    migration = json.loads((r2 / 'migration-trial.json').read_text())
    assert migration['old_fact_origin'] and migration['endpoint']
    assert all(row['exit_code'] == 0 and row['network_disabled'] for row in migration['runs'])
    controls = json.loads((r2 / 'kernel-controls.json').read_text())
    assert len(controls) == len({c['negative_control'] for c in controls}) == 6
    assert all(c['rejected_by'] for c in controls)
    trials = json.loads((r2 / 'optimization-trial.json').read_text())
    assert all(row['exit_code'] == 0 and row['network_disabled'] for row in trials)
    positive = (ROOT / next(row['log'] for row in trials if row['id'] == 'kernel-r2-check')).read_text()
    assert '"negative_controls_rejected":6' in positive and '"status":"PASS"' in positive
    optimization = json.loads((DATA / 'optimization-manifest.json').read_text())
    assert all(w['role'] == 'evaluator-test-case-only' for w in optimization['workloads'])
    targets = optimization['in_repository_targets'] + [optimization['hard_open_target']]
    assert len(targets) == 3 and all(t['contract'] and t['oracle'] and not t['final_inputs_executed'] for t in targets)
    pit = json.loads((r2 / 'pit-trial.json').read_text())
    assert len(pit) == 2
    for row in pit:
        assert row['decision'] in ('accept-bounded-pool', 'skip', 'shortfall-partial-output')
        assert row['trial']['network_disabled']
        if row['decision'] == 'accept-bounded-pool':
            assert row['mutants'] and any(m['killing_test'] for m in row['mutants'] if m['status'] == 'KILLED')
            assert row['filtering_estimate']['validated_hard_tasks_from_PIT'] == 0
    historical = json.loads((r2 / 'historical-hard-pool.json').read_text())
    assert len(historical) == 2 and all(t['accepted'] and t['test_hashes'] for t in historical)
    assert len({t['solver_brief'] for t in historical}) == 2
    for task in historical:
        brief = task['solver_brief']
        assert 'reported serialization/parser symptom' not in brief and len(brief) > 100
        assert not re.search(r'[0-9a-f]{40}|Test#|testSingle|testAllowNaN', brief)
        origin = task['brief_provenance']
        assert hashlib.sha256((ROOT / origin['snapshot']).read_bytes()).hexdigest() == origin['sha256']
        for command in task['visible_checks']:
            assert str(ROOT) not in command and '${MAVEN_HOME' in command and '${MAVEN_REPO' in command
    d4j = json.loads((r2 / 'defects4j-trial.json').read_text())
    assert all(row['accepted'] for row in d4j['corrected_framework_observations'])
    isolation = json.loads((r2 / 'isolation-audit.json').read_text())
    assert not isolation['sanitized_cache_contains_target_implementation_artifacts']
    import importlib.util
    spec = importlib.util.spec_from_file_location('cache_audit', WORK / 'audit-isolation.py')
    module = importlib.util.module_from_spec(spec)
    import sys
    sys.path.insert(0, str(WORK))
    spec.loader.exec_module(module)
    cache = Path(isolation['sanitized_cache_path'])
    actual = {str(path.relative_to(cache)): module.inspect_archive(path) for path in cache.rglob('*.jar')}
    assert len(actual) == len(isolation['archive_inventory'])
    for row in isolation['archive_inventory']:
        assert actual[row['path']]['sha256'] == row['sha256']
        assert not actual[row['path']]['implementation_markers'], row['path']
    assert isolation['runtime_archive_inventory']
    for row in isolation['runtime_archive_inventory']:
        inspected = module.inspect_archive(Path(row['path']))
        assert inspected['sha256'] == row['sha256'] and not inspected['implementation_markers'], row['path']
    assert len(isolation['runs']) == 2
    assert all(row['exit_code'] == 0 and row['network_disabled'] and row['workspace_outside_project']
               and not row['project_mounted'] for row in isolation['runs'])
    for row in isolation['runs']:
        command = row['actual_command']
        mounts = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg in ('--ro-bind', '--ro-bind-try')]
        assert '/usr' not in mounts and '/' not in mounts and '/lib' not in mounts
        assert isolation['runtime_home'] in mounts
    matrix = (WORK / 'evaluation-boundaries.md').read_text()
    assert 'Direct** requires' in matrix
    for prefix, count in [('H', 9), ('A', 6), ('E', 8)]:
        for i in range(1, count + 1):
            assert re.search(r'^\| ' + prefix + str(i) + r' \| Enabling \|', matrix, re.M)
    sources = json.loads((ARCHIVE / 'manifest.json').read_text())
    for row in sources:
        if 'path' in row:
            assert hashlib.sha256((ROOT / row['path']).read_bytes()).hexdigest() == row['sha256']
    evidence = json.loads((r2 / 'evidence-manifest.json').read_text())
    for row in evidence:
        assert hashlib.sha256((ROOT / row['path']).read_bytes()).hexdigest() == row['sha256'], row['path']
    for path in list(WORK.glob('*.md')):
        text = re.sub(r'```.*?```', '', path.read_text(), flags=re.S)
        for target in re.findall(r'\]\(([^)]+)\)', text):
            if '://' not in target and not target.startswith('#'):
                assert (path.parent / target.split('#', 1)[0]).exists(), (path, target)
    assert (WORK / 'cleanup-initial-domain-selection.md').exists() and (WORK / 'cleanup-initial-domain-selection_B.md').exists()
    assert not (ROOT / 'cleanup-initial-domain-selection.md').exists() and not (ROOT / 'cleanup-initial-domain-selection_B.md').exists()
    result = {'status': 'PASS', 'revision': 2, 'json_files': len(paths), 'base_overlays': 11,
              'hard_presentations': 10, 'historical_tasks': 2, 'broken_kernels_rejected': 6,
              'evidence_hashes': len(evidence), 'scope': 'task/evaluator calibration and declared boundaries, not solver learning or empirical difficulty'}
    write = json.dumps(result, indent=2) + '\n'
    (r2 / 'validation.json').write_text(write)
    (DATA / 'validation.json').write_text(write)
    print(write)


if __name__ == '__main__':
    main()
