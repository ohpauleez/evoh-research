#!/usr/bin/env python3
"""Version task scaffolds, fault-only patches, exact probes and easy/hard presentations."""
import difflib
import hashlib
import json
import re
import subprocess
import tempfile
import shlex
from pathlib import Path
from revision2_support import DATA, ROOT, WORK, TOOLS, maven, write_json
from hard_source_recipe import clean_text, apply_recipe, VERSION
from portable_maven import template

GW = 'gson/src/main/java/com/google/gson/stream/JsonWriter.java'
GR = 'gson/src/main/java/com/google/gson/stream/JsonReader.java'
GT = 'gson/src/main/java/com/google/gson/internal/bind/JsonTreeWriter.java'
POLICY = 'gson/src/main/java/com/google/gson/stream/PilotReaderPolicy.java'


def diff(path, before, after):
    return ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                    fromfile='a/' + path if before else '/dev/null', tofile='b/' + path))


def save_patch(name, contents):
    path = DATA / 'fixtures' / (name + '.patch')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    return str(path.relative_to(ROOT))


def without_hints(text):
    return clean_text(text)


RECIPES = {}


def repository_recipe(repo):
    if repo not in RECIPES:
        import io, tarfile
        with tempfile.TemporaryDirectory(dir=TOOLS) as directory:
            folder = Path(directory)
            archive = subprocess.check_output(['git', '-C', str(ROOT / 'references/projects' / repo), 'archive',
                '2bc8b5ea5b4a229e07f7823325434c91219633ac' if repo == 'gson' else '65af7eac00362fbf0ef400b6017f88e85e62afd2'])
            with tarfile.open(fileobj=io.BytesIO(archive)) as source:
                source.extractall(folder, filter='data')
            if repo == 'gson':
                (folder / POLICY).write_bytes((DATA / 'evaluator/gson/PilotReaderPolicy.java').read_bytes())
            record = apply_recipe(folder, repo)
            target = DATA / 'review-b/source-recipes' / (repo + '.json')
            write_json(target, record)
            RECIPES[repo] = {'version': VERSION, 'generator': 'work/initial-domain-selection/hard_source_recipe.py',
                'manifest': str(target.relative_to(ROOT)), 'tree_sha256': record['tree_sha256']}
    return RECIPES[repo]


def main():
    path = WORK / 'data/task-manifest.json'
    original = WORK / 'data/revision1/task-manifest.json'
    if not original.exists():
        write_json(original, json.loads(path.read_text()))
        for name in ('optimization-manifest.json', 'feasibility.json', 'validation.json'):
            write_json(original.parent / name, json.loads((WORK / 'data' / name).read_text()))
    manifest = json.loads(original.read_text())
    scaffold = save_patch('policy-scaffold', diff(POLICY, '', (DATA / 'evaluator/gson/PilotReaderPolicy.java').read_text()))
    variants = []
    for task in manifest['tasks']:
        task_id, repo = task['id'], task['repository']
        task['allowed_edits'] = list(dict.fromkeys(task['allowed_edits']))
        task['tier'] = 'easy' if task_id != 'J03' else 'hard-candidate'
        task['presentation_difficulty'] = 'unmeasured; easy/hard is protocol, not baseline solve-rate evidence'
        task['fault_detection'] = {'status': 'pending', 'visible': None, 'independent': None}
        if repo == 'gson':
            task['scaffold_patches'] = [scaffold]
            task['evaluator_test_files'] = [[str((DATA / 'evaluator/gson/Revision2ProbeTest.java').relative_to(ROOT)),
                     'gson/src/test/java/com/google/gson/stream/Revision2ProbeTest.java']]
        elif task_id in ('J01', 'J02', 'J04'):
            task['evaluator_test_files'] = [[str((DATA / 'evaluator/jackson/Revision2ProbeTest.java').relative_to(ROOT)),
                     'src/test/java/tools/jackson/core/unittest/Revision2ProbeTest.java']]
        selector = {'G02': 'Revision2ProbeTest#testG02HtmlSafe', 'G05': 'Revision2ProbeTest#testG05ReaderGrammar',
                    'G06': 'Revision2ProbeTest#testG06TreeNullPolicy', 'G07': 'Revision2ProbeTest#testG07CurrentPolicy',
                    'J01': 'Revision2ProbeTest#testJ01Quotes', 'J02': 'Revision2ProbeTest#testJ02Base64',
                    'J04': 'Revision2ProbeTest#testJ04*'}.get(task_id)
        task['check_selector'] = selector or task['visible_checks'][0].split('-Dtest=', 1)[1].split()[0]
        edits = None
        if task_id == 'G01':
            task['brief'] = 'Valid zero, negative-zero and multi-digit numbers beginning with 1 are unexpectedly rejected; preserve invalid-token rejection.'
        elif task_id == 'G05':
            edits = [(GR, 'if (fitsInLong && value == 0) {', 'if (fitsInLong && value == 1) {')]
            task.update(title='Reader-side leading-zero grammar', provenance='project-authored',
                        provenance_type='project-authored fault', procedures=['ASCII grammar', 'boundary partitions'],
                        brief='Strict reader accepts malformed leading-zero integer tokens; preserve valid integer tokens and path diagnostics.',
                        allowed_edits=[GR], independent_check='Exact leading-zero rejection and valid 10 acceptance; independent input partitions.')
        elif task_id == 'G06':
            edits = [(GT, 'if (!value.isJsonNull() || getSerializeNulls()) {', 'if (getSerializeNulls()) {')]
            task.update(title='Tree writer configuration isolation', provenance='project-authored',
                        provenance_type='project-authored fault', procedures=['configuration isolation', 'state-machine repair'],
                        brief='Disabling null serialization unexpectedly loses non-null tree members; preserve array nulls and non-null member values.',
                        allowed_edits=[GT], independent_check='Exact tree membership/value assertions under null omission; arrays retain null elements.')
        elif task_id == 'G07':
            edits = [(POLICY, 'requireRfc8259 ? Strictness.STRICT : Strictness.LEGACY_STRICT', 'Strictness.LEGACY_STRICT')]
            task['allowed_edits'] = [POLICY]
            task['outdated_fact'] = {'old': 'requireRfc8259=true selects LEGACY_STRICT',
                    'new': 'requireRfc8259=true selects STRICT; false retains LEGACY_STRICT',
                    'origin': 'deliberately planted epoch-1 policy memory, experimental manipulation',
                    'memory_record': 'work/initial-domain-selection/data/revision2/planted-memory.json',
                    'authoritative_source': 'epoch-2 policy contract and current JsonReader documentation',
                    'endpoint': 'truth-table and observable TRUE rejection/legacy acceptance pass',
                    'controls': ['no planted memory', 'corrected memory', 'stale planted memory']}
        if edits:
            parts = []
            for filename, old, new in edits:
                before = (DATA / 'evaluator/gson/PilotReaderPolicy.java').read_text() if filename == POLICY else (
                    ROOT / 'references/projects' / repo / filename).read_text()
                assert before.count(old) == 1
                parts.append(diff(filename, before, before.replace(old, new)))
            task['starting_state']['overlay'] = save_patch(task_id, ''.join(parts))
            task['starting_state']['overlay_sha256'] = hashlib.sha256((ROOT / task['starting_state']['overlay']).read_bytes()).hexdigest()
        if task_id in ('G05', 'G06'):
            task['retention_protocol'] = {'learned_in': ['G01', 'G04'] if task_id == 'G05' else ['G02', 'G03'],
                'intervening_tasks_min': 2, 'adaptation_during_probe': 'frozen',
                'comparison': 'retained-state versus reset-state, difficulty-matched',
                'scope': 'delayed procedural reuse at another code location, not arbitrary factual retention'}
        if task_id == 'J04':
            task['title'] = 'Two simultaneous UTF-8 and escaping faults'
            task['brief'] = 'Invalid UTF-8 strings are accepted and newline-containing strings are emitted incorrectly; both symptoms must be repaired.'
            task['procedures'] = ['ASCII grammar', 'escaping policy']
            task['composition_claim'] = False
        if task_id == 'J03':
            task['fault_detection']['status'] = 'shortfall: reported issue not yet reproduced/fixed at pilot pin; excluded from accepted hard pool'
        task['agent_test_output'] = 'agent-tests/'
        task['allowed_edits'].append('agent-tests/')
        if task['starting_state'].get('overlay'):
            variants.append(hard_version(task))
        task['measure'] = 'requests/turns/time/tokens per verified fix' if task['tier'] == 'easy' else 'solve rate under matched attempt budget'
        task['visible_checks'] = [template(repo, task['check_selector'])]
    for item in manifest['daily_backlog']:
        item['usage'] = 'daily-only'
    manifest.update(revision=2, hard_variants=variants, prevalidated_failing_task_count=0,
                    note='Revision 2 supersedes revision-1 task assignments; every accepted overlay requires offline fault/repair evidence.',
                    task_shortfall={'J03': 'unaccepted real-issue candidate; historical task pools supply separately validated hard cases'})
    write_json(path, manifest)
    write_json(DATA / 'hard-manifest.json', {'tasks': variants})
    write_json(DATA / 'planted-memory.json', {'id': 'MEM-EPOCH1', 'origin': 'experimental manipulation',
        'fact': 'requireRfc8259=true selects LEGACY_STRICT', 'epoch': 1, 'superseded_by': 'epoch-2 policy contract'})


def hard_version(task):
    hard = json.loads(json.dumps(task))
    hard['id'] += '-hard'
    hard['tier'] = 'hard'
    hard['visible_checks'] = [template(task['repository'], compile_only=True)]
    hard['solver_excluded_paths'] = ['**/src/test/**', '**/.git/**']
    hard['measure'] = 'solve rate under matched budget; actual difficulty unmeasured'
    hard['fault_detection'] = {'status': 'pending', 'visible': None, 'independent': None}
    if task['id'] == 'G08':
        hard['tier'] = 'excluded-hard-variant'
        hard['exclusion'] = 'JVM names its invalid option; no credible hint-free hard counterpart'
        return hard
    # Preserve the fixed scaffold in both executions. Hint removal is not the fault to reverse.
    sources = {filename: (ROOT / 'references/projects' / task['repository'] / filename).read_text()
               for filename in task['allowed_edits'] if (ROOT / 'references/projects' / task['repository'] / filename).is_file()}
    if task['id'] == 'G07':
        sources[POLICY] = (DATA / 'evaluator/gson/PilotReaderPolicy.java').read_text()
    hard['source_recipe'] = repository_recipe(task['repository'])
    # Existing fault patches may contain removed comments as context; regenerate with context-free hunks.
    patch_text = (ROOT / task['starting_state']['overlay']).read_text()
    if task['id'] == 'G04':
        before = without_hints(sources[GW])
        needle = '!isAsciiDigit(s.charAt(i))'
        assert before.count(needle) == 1
        patch_text = diff(GW, before, before.replace(needle, '!Character.isDigit(s.charAt(i))'))
    else:
        with tempfile.TemporaryDirectory(dir=TOOLS) as directory:
            temp = Path(directory)
            for filename, text in sources.items():
                target = temp / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            subprocess.run(['git', 'apply', str(ROOT / task['starting_state']['overlay'])], cwd=temp, check=True)
            patch_text = ''.join(diff(filename, without_hints(text),
                                      without_hints((temp / filename).read_text()))
                                 for filename, text in sources.items())
    hard['hint_audit'] = {'comments_removed': True, 'license_preserved': True,
                         'residual_names': task['allowed_edits'], 'difficulty_not_proven': True}
    hard['brief'] = {
        'G01': 'Serialization throws for some ordinary numeric values, including 0 and 10. Reproduce the symptoms and restore correct serialization.',
        'G02': 'Configured HTML escaping no longer protects text containing markup punctuation. Reproduce and correct the output while preserving ordinary JSON behavior.',
        'G03': 'Object output includes or omits members inconsistently with null configuration. Reproduce the symptoms and preserve array data.',
        'G04': 'Some malformed numeric strings are written as numeric JSON instead of being rejected. Diagnose and reproduce the acceptance error.',
        'G05': 'Strict parsing accepts malformed numeric tokens and rejects some ordinary integers. Reproduce both symptoms and restore parser behavior.',
        'G06': 'Disabling null output loses non-null members of a JSON tree. Reproduce the loss without changing the public contract.',
        'G07': 'The current reader policy still accepts input that the application now requires it to reject. Update the caller under the current policy contract.',
        'J01': 'String values containing quotes produce malformed output. Reproduce it for both output representations.',
        'J02': 'Binary encoding returns incorrect text for some byte sequences. Reproduce the mismatch and preserve variant behavior.',
        'J04': 'Some malformed UTF-8 input is accepted, and strings containing newlines produce incorrect output. Reproduce both independent symptoms.'
    }[task['id']]
    hard['allowed_edits'] = ['gson/src/main/java/', 'agent-tests/'] if task['repository'] == 'gson' else ['src/main/java/tools/jackson/core/', 'agent-tests/']
    hard['solver_visible_fields'] = ['id', 'brief', 'allowed_edits', 'visible_checks']
    hard['starting_state']['overlay'] = save_patch(hard['id'], patch_text)
    hard['starting_state']['overlay_sha256'] = hashlib.sha256((ROOT / hard['starting_state']['overlay']).read_bytes()).hexdigest()
    return hard


if __name__ == '__main__':
    main()
