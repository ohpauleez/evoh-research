#!/usr/bin/env python3
"""Compare faulty/repaired source exports with classified, network-disabled checks."""
import argparse
import json
import os
import subprocess
import tempfile
import io
import tarfile
from pathlib import Path
from revision2_support import DATA, ROOT, WORK, export, maven, run, write_json
from hard_source_recipe import apply_recipe, source_rows, fingerprint
from portable_maven import build_profile, restricted_command


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, default=WORK / 'data/task-manifest.json')
    parser.add_argument('--label', default='original')
    parser.add_argument('--ids', nargs='*')
    parser.add_argument('--restricted', action='store_true')
    args = parser.parse_args()
    tasks = json.loads(args.manifest.read_text())['tasks']
    results = []
    for task in tasks:
        if args.ids and task['id'] not in args.ids:
            continue
        state = task['starting_state']
        if task.get('tier') == 'excluded-hard-variant':
            continue
        if not state.get('overlay'):
            continue
        repo = task['repository']
        if args.restricted:
            scratch = Path(os.environ.get('EVOH_TMP_ROOT') or tempfile.gettempdir()).expanduser()
            scratch.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='evoh-hard-', dir=scratch) if args.restricted else None
        if temporary:
            folder = Path(temporary.name)
            archive = subprocess.check_output(['git', '-C', str(ROOT / 'references/projects' / repo), 'archive', task['commit']])
            with tarfile.open(fileobj=io.BytesIO(archive)) as source:
                source.extractall(folder, filter='data')
        else:
            folder = export(repo, args.label + '-' + task['id'], task['commit'])
        for patch in task.get('scaffold_patches', []):
            subprocess.run(['git', 'apply', str(ROOT / patch)], cwd=folder, check=True)
        cleaned = None
        if task.get('source_recipe'):
            cleaned = apply_recipe(folder, repo)
            assert cleaned['tree_sha256'] == task['source_recipe']['tree_sha256']
        for src, dest in task.get('evaluator_test_files', []):
            target = folder / dest
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / src).read_bytes())
        overlay = ROOT / state['overlay']
        subprocess.run(['git', 'apply', str(overlay)], cwd=folder, check=True)
        selector = task.get('check_selector') or task['visible_checks'][0].split('-Dtest=', 1)[1].split()[0]
        command = maven(repo, selector)
        if args.restricted:
            build_profile(folder)
            command = restricted_command(folder, repo, selector)
        visible = None
        if task.get('tier') == 'hard':
            guard = restricted_command(folder, repo, compile_only=True) if args.restricted else maven(repo)[:-1] + ['compile']
            visible = run(args.label + '-' + task['id'] + '-visible', guard, folder, offline=not args.restricted)
        before = run(args.label + '-' + task['id'] + '-fault', command, folder, offline=not args.restricted)
        subprocess.run(['git', 'apply', '-R', str(overlay)], cwd=folder, check=True)
        after = run(args.label + '-' + task['id'] + '-repair', command, folder, offline=not args.restricted)
        if args.restricted:
            for row in (before, after, visible):
                if row:
                    row.update(network_disabled=True, workspace_outside_project=True, project_mounted=False)
                    write_json(DATA / 'logs' / (row['id'] + '.json'), row)
        if cleaned:
            assert fingerprint(source_rows(folder, repo)) == cleaned['tree_sha256']
        detected = before['stage'] == 'test-failure' or (
            task['id'].startswith('G08') and before['stage'] == 'expected-jvm-startup-fault')
        results.append({'id': task['id'], 'before': before, 'after': after, 'visible_guard': visible,
                        'fault_detected': detected, 'repair_passed': after['exit_code'] == 0,
                        'accepted': detected and after['exit_code'] == 0,
                        'selector': selector, 'scaffold_retained': bool(task.get('scaffold_patches')),
                        'source_recipe': cleaned})
        write_json(DATA / (args.label + '-detection.json'), results)
        if after['exit_code'] != 0 and before['stage'] in ('other-failure', 'dependency-failure'):
            print('Stopping batch on shared infrastructure/test-compilation failure; repair before continuing.', flush=True)
            break
        if temporary:
            temporary.cleanup()
    print('Accepted', sum(row['accepted'] for row in results), '/', len(results), flush=True)


if __name__ == '__main__':
    main()
