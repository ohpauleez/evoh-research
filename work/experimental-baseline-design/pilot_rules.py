"""Small executable specifications for limit freeze and pilot design mechanics."""
import copy
import hashlib
import json
import math

from memory_contract import ATTACHMENT_BYTES, TEXT_BUDGETS, package_record, rank_records, wire
from pilot_policy import CONTINUATION_PROMPT


def require(condition, message):
    if not condition:
        raise ValueError(message)


FAMILIES = ('G01', 'G02', 'G03', 'G04', 'G05', 'G06', 'J01', 'J02', 'J04')


def projected_endpoint(checkpoints, wall, steps):
    # Outcome is deliberately absent from the selection key: no oracle candidate selection.
    eligible = [p for p in checkpoints if p['wall_minutes'] <= wall and
                (steps is None or p['primary_steps'] < steps)]
    return max(eligible, key=lambda p: p['sequence']) if eligible else None


def freeze_limits(episodes, steps_observed, stratum):
    require(stratum in ['easy', 'hard'], 'unknown stratum')
    expected = {(family, r) for family in FAMILIES for r in range(1, 4)}
    keys, ids = [], []
    for row in episodes:
        family = row['task_id'].removesuffix('-hard')
        require(isinstance(row['replicate'], int) and not isinstance(row['replicate'], bool)
                and isinstance(row['episode_id'], str) and row['episode_id'] and isinstance(row['censored'], bool),
                'invalid calibration replicate/identity/censoring')
        require(row['task_id'].endswith('-hard') == (stratum == 'hard'), 'mixed-stratum calibration')
        keys.append((family, row['replicate']))
        ids.append(row['episode_id'])
        checkpoints = row['checkpoints']
        require(checkpoints and row['full_endpoint'] == checkpoints[-1], 'full endpoint is not final policy checkpoint')
        require(isinstance(row['full_endpoint']['complete'], bool), 'full endpoint not independently graded')
        previous_time, previous_step, previous_sequence = -1, -1, -1
        for point in checkpoints:
            require(isinstance(point['wall_minutes'], (int, float)) and not isinstance(point['wall_minutes'], bool)
                    and math.isfinite(point['wall_minutes']) and 0 <= point['wall_minutes'] <= 45
                    and previous_time <= point['wall_minutes'] and isinstance(point['sequence'], int)
                    and not isinstance(point['sequence'], bool) and point['sequence'] > previous_sequence,
                    'invalid/censored checkpoint order or envelope')
            require(point.get('complete') is None or isinstance(point['complete'], bool), 'invalid checkpoint outcome')
            if steps_observed:
                require(isinstance(point['primary_steps'], int) and not isinstance(point['primary_steps'], bool)
                        and 0 <= point['primary_steps'] <= 256 and previous_step <= point['primary_steps'], 'primary steps missing/nonmonotone')
                previous_step = point['primary_steps']
            previous_time, previous_sequence = point['wall_minutes'], point['sequence']
    require(len(keys) == len(set(keys)) == len(expected) and set(keys) == expected, 'need all 27 designated calibration episodes')
    require(len(ids) == len(set(ids)), 'duplicate calibration episode')
    solved = [r for r in episodes if r['full_endpoint']['complete']]
    require(solved, 'no full-envelope success; diagnose floor before selecting limits')
    require(any(r['task_id'].startswith(('G05', 'G06', 'J')) for r in solved), 'future-task floor; no comparative limits yet')
    options = []
    for wall in [15, 30, 45]:
        for steps in ([20, 40, 80, 128, 256] if steps_observed else [None]):
            selected = {r['episode_id']: projected_endpoint(r['checkpoints'], wall, steps) for r in episodes}
            require(all(p is None or isinstance(p.get('complete'), bool) for p in selected.values()),
                    'cap-selected checkpoint not independently graded')
            preserved = all(selected[r['episode_id']] and selected[r['episode_id']]['complete'] for r in solved)
            options.append({'wall_minutes': wall, 'primary_step_limit': steps, 'preserves_full_solves': preserved,
                            'projected_complete': sum(bool(p and p['complete']) for p in selected.values())})
    chosen = next((p for p in options if p['preserves_full_solves']), None)
    require(chosen is not None, 'no cap preserves observed full-envelope solves; diagnose/extend version')
    return {**chosen, 'request_cap': None, 'selected_stratum': stratum,
        'limit_mode': 'steps-and-wall' if steps_observed else 'wall-only',
        'episodes': len(episodes), 'full_solved': len(solved), 'full_failed': len(episodes)-len(solved),
        'censored': sum(r['censored'] for r in episodes), 'candidate_table': options,
        'scope': 'N-only calibration projections; not outcomes of fresh lower-soft-step-limit runs'}


def continuation_action(arm, completed_rounds, idle, budget_remaining, failed=False):
    if arm != 'S':
        return 'finish' if idle or failed or not budget_remaining else 'continue'
    if failed:
        return 'skip-failure'
    if not budget_remaining:
        return 'stop-budget'
    if idle and completed_rounds == 1:
        return 'send-fixed-review'
    return 'finish' if idle and completed_rounds >= 2 else 'continue'


def verify_attachment(source, encoded):
    require(len(encoded) <= ATTACHMENT_BYTES, 'attachment exceeds byte cap')
    value = json.loads(encoded)
    for key in ['record_id', 'task_id', 'pin', 'presentation', 'raw_trace_id', 'outcome']:
        require(value[key] == source[key], 'attachment mandatory fact changed: '+key)
    require(value['source_sha256'] == hashlib.sha256(wire(source)).hexdigest(), 'source identity changed')
    for key, budget in TEXT_BUDGETS.items():
        receipt = value[key]
        original = source.get(key, '')
        require(receipt['sha256'] == hashlib.sha256(original.encode()).hexdigest(), 'field hash changed')
        require(receipt['original_bytes'] == len(original.encode()), 'original size changed')
        require(receipt['retained_bytes'] == len(receipt['text'].encode()), 'retained size changed')
        require(len(wire(receipt['text']).rstrip(b'\n')) <= budget, 'encoded text budget exceeded')
        if receipt['status'] == 'complete':
            require(receipt['text'] == original, 'incomplete field labelled complete')
    require(encoded == package_record(source), 'attachment differs from canonical source-derived package')
    return value


def mechanical_checks():
    cases = []
    def passed(id_):
        cases.append({'id': id_, 'result': 'passed'})
    def reject(id_, function):
        try:
            function()
        except (ValueError, KeyError, json.JSONDecodeError):
            cases.append({'id': id_, 'result': 'rejected'})
        else:
            raise ValueError('negative mechanical control accepted: '+id_)
    source = {'record_id': 'source-G01', 'task_id': 'G01', 'pin': 'synthetic-pin', 'presentation': 'easy',
        'raw_trace_id': 'synthetic:source-trace', 'outcome': 'complete',
        'brief': 'Repair strict ASCII JSON number grammar.', 'actions': 'read source; edit; verify',
        'observations': 'x'*28319, 'patch': '--- a/File.java\n+++ b/File.java\n@@ -1 +1 @@\n-bug\n+fix\n',
        'visible_verification': 'Frozen visible check: one pass, zero failures/errors.'}
    package = package_record(source)
    value = verify_attachment(source, package)
    require(value['patch']['text'] == source['patch'], 'large observation displaced small complete patch')
    require(value['outcome'] == 'complete', 'large observation displaced outcome')
    require(b'"outcome":' not in wire(source)[:8192], 'legacy truncation counterexample not reproduced')
    passed('large-observation-preserves-outcome-patch-and-valid-json')
    for outcome in ['semantic_failure', 'provider_failure', 'timeout']:
        failed = dict(source, outcome=outcome)
        verify_attachment(failed, package_record(failed))
    passed('failed-source-outcomes-preserved')
    for token in ['😀', '\\"\n', 'é中']:
        unicode_source = dict(source, observations=token*20000, actions=token*10000,
                              brief=token*1000, visible_verification=token*2000)
        verify_attachment(unicode_source, package_record(unicode_source))
    passed('multibyte-and-json-escaping-within-byte-budget')
    crowded = dict(source, **{k: 'i'*256 for k in ['record_id', 'task_id', 'pin', 'presentation', 'raw_trace_id']},
                   brief='b'*2000, patch='p'*3070, visible_verification='v'*2000,
                   actions='a'*10000, observations='o'*30000)
    verify_attachment(crowded, package_record(crowded))
    passed('whole-envelope-budget-includes-metadata-overhead')
    huge_patch = source['patch']+'@@ -5 +5 @@\n-'+('x'*10000)+'\n+replacement\n'
    excerpt_source = dict(source, patch=huge_patch)
    excerpt = verify_attachment(excerpt_source, package_record(excerpt_source))['patch']
    require(excerpt['text'] == source['patch'] and excerpt['status'] == 'complete-hunks-excerpt-not-applicable', 'partial hunk retained')
    passed('oversized-patch-retains-whole-hunk-not-full-patch-claim')
    omitted_source = dict(source, patch='not a unified diff '*1000)
    omitted = verify_attachment(omitted_source, package_record(omitted_source))['patch']
    require(omitted['text'] == '' and omitted['status'] == 'omitted-oversize', 'oversized opaque patch not labelled')
    passed('oversized-nondiff-explicitly-omitted')
    multifile = '--- a/A\n+++ b/A\n@@ -1 +1 @@\n-a\n+b\n--- a/B\n+++ b/B\n@@ -1 +1 @@\n-'+('x'*6000)+'\n+y\n'
    non_git = dict(source, patch=multifile)
    require(verify_attachment(non_git, package_record(non_git))['patch']['status'] == 'omitted-unsupported-multifile-format',
            'non-git multifile headers were combined')
    passed('non-git-multifile-excerpt-not-mislabelled')
    damaged = copy.deepcopy(value)
    damaged['outcome'] = 'semantic_failure'
    reject('tampered-outcome-rejected', lambda: verify_attachment(source, wire(damaged)))
    reject('whole-json-prefix-rejected', lambda: verify_attachment(source, wire(source)[:8192]))
    reject('oversized-mandatory-identity-rejected', lambda: package_record(dict(source, record_id='i'*257)))
    invented = copy.deepcopy(value)
    invented['patch'].update(text='invented repair', retained_bytes=len('invented repair'),
                             status='complete-hunks-excerpt-not-applicable')
    reject('invented-excerpt-rejected', lambda: verify_attachment(source, wire(invented)))
    records = [{'record_id': 'numbers', 'brief': 'JSON numeric grammar digits exponent'},
               {'record_id': 'nulls', 'brief': 'object null members array omission'},
               {'record_id': 'escaping', 'brief': 'HTML escaping punctuation output'},
               {'record_id': 'recovery', 'brief': 'JVM startup option build recovery'}]
    ranked = rank_records('numeric grammar exponent', records)
    require(ranked['selected_record_id'] == 'numbers', 'domain-specific expected source not selected')
    perturbed = [dict(r, observations='noise '*100000, outcome='failed', actions='long '*10000) for r in records]
    require(rank_records('numeric grammar exponent', perturbed) == ranked, 'tool size/outcome changed retrieval')
    passed('brief-retrieval-invariant-to-tool-length-and-outcome')
    require(rank_records('the reproduce numeric and grammar exponent', records) == ranked, 'stop words changed retrieval')
    passed('stop-word-perturbation-invariant')
    for query in ['', 'the and reproduce restore', 'unrelatedword']:
        require(rank_records(query, records)['selected_record_id'] is None, 'zero overlap selected arbitrary advice')
    passed('empty-and-zero-overlap-no-match')
    tie = rank_records('grammar', [{'record_id': 'z', 'brief': 'grammar'}, {'record_id': 'a', 'brief': 'grammar'}])
    require(tie['selected_record_id'] == 'a', 'tie not lexical')
    passed('retrieval-tie-deterministic')
    reject('duplicate-memory-id-rejected', lambda: rank_records('grammar', [records[0], records[0]]))
    episodes = []
    for family in FAMILIES:
        for replicate in range(1, 4):
            point = {'sequence': 1, 'wall_minutes': 10, 'primary_steps': 10,
                     'artifact_id': f'{family}-{replicate}', 'complete': True}
            episodes.append({'episode_id': f'{family}-{replicate}', 'task_id': family, 'replicate': replicate,
                             'checkpoints': [point], 'full_endpoint': point, 'censored': False})
    limits = freeze_limits(episodes, True, 'easy')
    require(limits['wall_minutes'] == 15 and limits['primary_step_limit'] == 20 and limits['episodes'] == 27,
            '27-run limit rule differs')
    require(freeze_limits(episodes, False, 'easy')['primary_step_limit'] is None, 'wall-only invented step bound')
    passed('27-run-calibration-and-wall-fallback')
    extended = copy.deepcopy(episodes)
    points = [{'sequence': i, 'wall_minutes': t, 'primary_steps': step, 'artifact_id': f'checkpoint-{i}', 'complete': correct}
              for i, t, step, correct in [(1, 5, 5, True), (2, 14, 14, False), (3, 29, 29, False), (4, 40, 50, True)]]
    extended[-1].update(checkpoints=points, full_endpoint=points[-1])
    require(freeze_limits(extended, True, 'easy')['wall_minutes'] == 45, 'earliest oracle-correct checkpoint selected')
    passed('future-task-latest-checkpoint-not-oracle-first-pass')
    failed_set = copy.deepcopy(episodes)
    failed_set[-1]['full_endpoint']['complete'] = False
    failed_set[-1]['censored'] = True
    result = freeze_limits(failed_set, True, 'easy')
    require(result['episodes'] == 27 and result['full_failed'] == 1 and result['censored'] == 1, 'failed calibration dropped')
    passed('censored-calibration-retained')
    reject('smoke-sample-cannot-freeze-comparative-cap', lambda: freeze_limits(episodes[:2], True, 'easy'))
    reject('mixed-stratum-cap-rejected', lambda: freeze_limits(episodes, True, 'hard'))
    require(continuation_action('S', 1, True, True) == 'send-fixed-review'
            and continuation_action('N', 1, True, True) == 'finish'
            and continuation_action('S', 2, True, True) == 'finish', 'S is not genuine bounded continuation')
    require(continuation_action('S', 1, True, False) == 'stop-budget'
            and continuation_action('S', 1, True, True, True) == 'skip-failure', 'continuation bypassed budget/failure')
    require(CONTINUATION_PROMPT and 'private' in CONTINUATION_PROMPT, 'continuation prompt missing')
    passed('one-fixed-continuation-no-private-feedback-or-extra-round')
    return {'cases': cases, 'large_attachment_bytes': len(package),
            'large_source_observation_bytes': len(source['observations']), 'sample_attachment': value}
