"""Read-only qualification evidence verification and meaningful corruption controls."""
import copy
import hashlib
import json
from pathlib import Path
import re
from fnmatch import fnmatchcase
from functools import lru_cache
import difflib

from common import DATA, HERE, JUDGES, ROOT, SOLVERS, evidence, load, tree, write
from judges import parse_score, cli_assessment
from tasks import TASKS, definition, assemble, allowed


@lru_cache(maxsize=None)
def canonical_start(task, version):
    import tempfile
    from common import PRIVATE
    with tempfile.TemporaryDirectory(prefix='verify-start-',dir=PRIVATE) as temp:
        return assemble(task,Path(temp)/'source',package_version=version)['files']


def terminal_failure(folder, result):
    evidence.require(result['status']=='failed' and result.get('error_type') and result.get('error'),
                     'incomplete terminal failure diagnostics')
    partial=folder/'score.json'
    return dict(result,verdict='infrastructure_failure',qualified=False,qualified_score=False,
        partial_score_sha256=evidence.sha(partial) if partial.exists() else None,
        score_disposition='unqualified partial publication' if partial.exists() else 'absent')


def verify_episode(folder):
    evidence.verify_seal(folder)
    outcome = load(folder/'outcome.json')
    evidence.require(outcome['model'] in SOLVERS and outcome['task_id'] in TASKS, 'unexpected solver/task')
    if outcome['status']=='failed':return terminal_failure(folder,outcome)
    evidence.require(outcome['status'] == 'finished', 'running attempt cannot qualify as a finished endpoint')
    inputs=load(folder/'inputs.json');task=definition(outcome['task_id'])
    version=outcome.get('package_version','task-package-v1')
    evidence.require(inputs['task_id']==outcome['task_id'] and inputs.get('package_version','task-package-v1')==version,
                     'input task/package differs from outcome')
    evidence.require(inputs['manifest_sha256']==evidence.sha(ROOT/'work/initial-domain-selection/data/task-manifest.json')
                     and inputs['allowed_edits']==task['allowed_edits'] and inputs['pin']==task['commit'],
                     'canonical task/allowed-edits binding differs')
    evidence.require(inputs['files']==canonical_start(outcome['task_id'],version),'task starting inventory differs from canonical assembly')
    candidate = load(folder/'candidate.json')
    evidence.require(tree(folder/'candidate') == candidate['files'], 'candidate bytes differ from inventory')
    evidence.require(evidence.sha(folder/'candidate') == candidate['tree_sha256'], 'candidate closure changed')
    changed=sorted(n for n in set(inputs['files'])|set(candidate['files']) if inputs['files'].get(n)!=candidate['files'].get(n))
    forbidden=[n for n in changed if not allowed(n,task)]
    evidence.require(candidate['changed']==changed and candidate['forbidden']==forbidden
                     and candidate['valid_edits']==(not forbidden),'candidate edit classification differs')
    evidence.require(outcome['candidate']==candidate,'duplicated outcome candidate identity differs')
    grade = load(folder/'grading/result.json')
    evidence.require(grade['candidate_identity'] == candidate['tree_sha256'], 'grader used another candidate')
    evidence.require(grade['candidate_inputs']==candidate['files'] and grade['task_id']==outcome['task_id']
                     and grade['grader_sha256']==evidence.sha(HERE/'tasks/WriterChecks.java')
                     and grade.get('package_version','task-package-v1')==version,'grader task/package/input/source binding differs')
    evidence.require(inputs['judge_rubric_sha256_before_solver']==outcome['judge_rubric_sha256']
                     ==evidence.sha(HERE/'tasks/judge-rubric.json'),'pre-prompt rubric binding differs')
    expected = grade['verdict'] if candidate['valid_edits'] else 'invalid_edit'
    evidence.require(outcome['verdict'] == expected, 'completion summary differs from grader/edit policy')
    if outcome.get('package_version')=='task-package-v2' and outcome['task_id'] in ['G01','G08'] and outcome['verdict']=='complete':
        evidence.require(grade.get('visible_check',{}).get('exit_code')==0,'repaired-package supplied check did not pass')
        visible=(folder/'grading/visible-check.txt').read_text()
        evidence.require('BUILD SUCCESS' in visible and 'JavaTimeTest' in visible and 'JsonWriterTest' in visible,
                         'mandatory public test executions missing from repaired package')
    selected = outcome['model_selection']
    expected_id, expected_variant = outcome['model'].split('#')
    evidence.require(selected == {'providerID': 'github-copilot', 'id': expected_id.split('/', 1)[1], 'variant': expected_variant},
                     'runtime session model/variant differs')
    runtime = load(folder/'runtime.json')
    counts = runtime['initial_session_counts']
    evidence.require({'session_v2', 'session_message', 'event'} <= set(counts) and all(v == 0 for v in counts.values()), 'native initial state not verified empty')
    agents = {a['id']: a for a in runtime['agents']['data']}
    for name in ['build', 'title', 'summary', 'compaction']:
        evidence.require(agents[name]['model'] == selected, 'helper model/variant pin differs')
    def effect(action, resource):
        matching = [p for p in agents['build']['permissions'] if fnmatchcase(action,p['action']) and fnmatchcase(resource,p['resource'])]
        return matching[-1]['effect'] if matching else 'ask'
    evidence.require(effect('question','*') == effect('subagent','general') == effect('webfetch','https://upstream.invalid') == 'deny', 'resolved forbidden-tool policy differs')
    for path in [folder/'cli/invocation.json', folder/'session-start.json']:
        evidence.require(path.exists(), 'missing invocation/session evidence')
    for checkpoint in outcome['run']['checkpoints']:
        if checkpoint.get('format')=='canonical-delta-v1':
            from snapshots import SnapshotStore
            restored=SnapshotStore(ROOT/checkpoint['store']).verify(checkpoint['snapshot_id'])
            evidence.require(restored['files']==checkpoint['files'] and restored['candidate_identity']==checkpoint['candidate_identity'],
                             'compact checkpoint bytes differ')
            continue
        path=ROOT/checkpoint['path']
        evidence.require(tree(path)==checkpoint['files'] and evidence.sha(path)==checkpoint['candidate_identity'],
                         'checkpoint bytes differ from recorded stable snapshot')
    for name,digest in load(folder/'inputs.json').get('adapter_inputs',{}).items():
        version = DATA/'adapter-source-history'/(digest+'-'+name)
        evidence.require(version.is_file() and evidence.sha(version)==digest,'recorded adapter version bytes unavailable')
    return outcome


def verify_judge(folder, packet):
    evidence.verify_seal(folder)
    result = load(folder/'outcome.json')
    evidence.require(result['judge_model'] in JUDGES and result['packet_id'] == packet['packet_id'], 'judge assignment differs')
    if result['status']=='failed':return terminal_failure(folder,result)
    evidence.require(result['status'] in ['scored','nonconforming'],'judge attempt is not terminal')
    evidence.require(result['packet_sha256'] == packet['packet_sha256'], 'judge read another packet')
    evidence.require(result['rubric_sha256'] == evidence.sha(HERE/'tasks/judge-rubric.json'), 'judge rubric drift')
    model, variant = result['judge_model'].split('#')
    evidence.require(result['model_selection'] == {'providerID': 'github-copilot', 'id': model.split('/', 1)[1], 'variant': variant},
                     'judge model/variant differs')
    runtime = load(folder/'runtime.json')
    build = next(a for a in runtime['agents']['data'] if a['id'] == 'build')
    for action in ['read','edit','shell','question','subagent','webfetch','websearch']:
        matching=[p for p in build['permissions'] if fnmatchcase(action,p['action']) and fnmatchcase('*',p['resource'])]
        evidence.require(matching and matching[-1]['effect']=='deny','judge tool policy not denied')
    if result['status'] == 'scored':
        score = load(folder/'score.json')
        source,parsed=first_valid_answer(folder,packet['packet_id'])
        evidence.require(parsed==score,'native score not derived from first valid retained answer')
        result['score_path'] = str((folder/'score.json').relative_to(ROOT))
    recovered = DATA/'judging/scoring-recovery'/packet['packet_id']/folder.name
    if recovered.exists():
        evidence.verify_seal(recovered)
        adjudication = load(recovered/'adjudication.json')
        evidence.require(adjudication['judge_model'] == result['judge_model']
                         and adjudication['packet_sha256'] == packet['packet_sha256']
                         and adjudication['additional_model_calls'] == 0, 'score recovery changed assignment/packet')
        if adjudication['status'] == 'scored':
            source = ROOT/adjudication['source']
            evidence.require(source in [folder/'cli/stdout.jsonl', folder/'format-repair/stdout.jsonl'], 'unapproved recovery source')
            evidence.require(evidence.sha(source) == adjudication['source_sha256'], 'recovery response changed')
            parsed = parse_score(cli_assessment(source), packet['packet_id'])
            evidence.require(parsed == load(recovered/'score.json'), 'recovered score not derived from original answer')
            if source == folder/'format-repair/stdout.jsonl':
                try: parse_score(cli_assessment(folder/'cli/stdout.jsonl'), packet['packet_id'])
                except Exception: pass
                else: raise ValueError('repair selected despite valid first answer')
            result.update(original_status=result['status'], status='scored',
                          score_path=str((recovered/'score.json').relative_to(ROOT)), recovery=adjudication)
    return result


def first_valid_answer(folder,packet_id):
    for source in [folder/'cli/stdout.jsonl',folder/'format-repair/stdout.jsonl']:
        if source.exists():
            try:return source,parse_score(cli_assessment(source),packet_id)
            except (ValueError,KeyError,TypeError):pass
    raise ValueError('no valid retained judge answer')


def verify_packet(packet, body):
    raw = body if isinstance(body, bytes) else body.encode()
    evidence.require(hashlib.sha256(raw).hexdigest() == packet['packet_sha256'], 'immutable packet changed')
    text = raw.decode('utf-8')
    evidence.require(packet['solver_model'] not in text and packet['episode_id'] not in text, 'solver assignment leaked into packet')
    folder=DATA/'runs'/packet['episode_id'];outcome=verify_episode(folder)
    evidence.require(outcome['status']=='finished' and packet['solver_model']==outcome['model']
                     and packet['candidate_identity']==outcome['candidate']['tree_sha256'],'packet endpoint/candidate binding differs')
    evidence.require(packet['rubric_sha256']==outcome['judge_rubric_sha256']==evidence.sha(HERE/'tasks/judge-rubric.json'),
                     'packet rubric binding differs')
    public=load(DATA/'judging/packets'/packet['packet_id']/'public-manifest.json')
    evidence.require(public=={k:v for k,v in packet.items() if k not in ['episode_id','solver_model']},'public packet manifest differs')
    evidence.require(len(raw)==packet['bytes'] and 'Packet ID: '+packet['packet_id'] in text
                     and definition(outcome['task_id'])['brief'] in text,'packet identity/task brief differs')
    changed=outcome['candidate']['changed']
    names=re.findall(r'^## Complete submitted file (.+)$',text,re.M)
    evidence.require(names==changed,'packet submitted-file set differs from endpoint')
    if changed:
        import tempfile
        from common import PRIVATE
        with tempfile.TemporaryDirectory(prefix='packet-verify-',dir=PRIVATE) as temp:
            baseline=Path(temp)/'source'
            assemble(outcome['task_id'],baseline,package_version=outcome.get('package_version','task-package-v1'))
            for name in changed:
                before=(baseline/name).read_text() if (baseline/name).exists() else ''
                after=(folder/'candidate'/name).read_text() if (folder/'candidate'/name).exists() else ''
                diff=''.join(difflib.unified_diff(before.splitlines(keepends=True),after.splitlines(keepends=True),
                                                fromfile='before/'+name,tofile='candidate/'+name))
                evidence.require('## Complete submitted file '+name+'\n```\n'+after+'\n```' in text
                                 and '## Diff '+name+'\n```diff\n'+diff+'\n```' in text,'packet candidate text/diff differs')


def verify_all(require_complete=True):
    outcomes = []
    for folder in sorted((DATA/'runs').iterdir()):
        if folder.is_dir(): outcomes.append(verify_episode(folder))
    package_policy=load(DATA/'active-cell-policy.json')['required_package_by_task']
    cells = [(x['task_id'], x['model'], x.get('package_version','task-package-v1')) for x in outcomes if x['status']=='finished']
    evidence.require(len(cells) == len(set(cells)), 'duplicate smoke cell silently counted')
    expected = {(task, model) for task in TASKS for model in SOLVERS}
    active=[x for x in outcomes if x.get('package_version','task-package-v1')==package_policy[x['task_id']]]
    if require_complete:
        evidence.require({(x['task_id'],x['model']) for x in active} == expected, 'active six-cell solver matrix incomplete')
    packets = load(DATA/'judging/assignment-map.json')['packets']
    evidence.require(len({p['episode_id'] for p in packets}) == len(packets), 'duplicate packet assignment')
    judged = []
    for packet in packets:
        path = DATA/'judging/packets'/packet['packet_id']/'packet.md'
        evidence.require(packet['episode_id'] in {x['episode_id'] for x in outcomes}, 'packet references unknown endpoint')
        text = path.read_bytes()
        verify_packet(packet, text)
        results = []
        root = DATA/'judging/results'/packet['packet_id']
        for folder in sorted(root.iterdir()) if root.exists() else []:
            if folder.is_dir():results.append(verify_judge(folder, packet))
        evidence.require(len({r['judge_model'] for r in results}) == len(results), 'duplicate judge cell')
        if require_complete:
            evidence.require({r['judge_model'] for r in results} == set(JUDGES), 'three-judge cell incomplete')
        judged += results
    if require_complete:
        evidence.require({p['episode_id'] for p in packets} == {x['episode_id'] for x in outcomes if x['status']=='finished'}, 'missing judged endpoint')
    failures=[]
    by_packet={p['packet_id']:p for p in packets}
    for path in sorted((DATA/'judging/failed-initializations').glob('*/*/*/outcome.json')):
        result=verify_judge(path.parent,by_packet[load(path)['packet_id']])
        adjudication=load(path.parent/'adjudication.json')
        evidence.require(not (path.parent/'cli/invocation.json').exists() and adjudication['paid_model_prompts']==0,
                         'zero-prompt initialization failure contains invocation')
        failures.append({'path':str(path.relative_to(ROOT)),**result})
    checkpoint_count=0
    if (DATA/'checkpoint-grading.json').exists():
        runs={x['episode_id']:x for x in outcomes}
        for item in load(DATA/'checkpoint-grading.json')['checkpoints']:
            run=runs[item['episode_id']]
            checkpoint=next(c for c in run['run']['checkpoints'] if c['sequence']==item['sequence'])
            grade=load(ROOT/item['result'])
            evidence.require(item['identity']==checkpoint['candidate_identity']==grade['candidate_identity']
                             and grade['candidate_inputs']==checkpoint['files'] and grade['task_id']==run['task_id']
                             and grade['verdict']==item['verdict']
                             and grade['grader_sha256']==evidence.sha(HERE/'tasks/WriterChecks.java'),
                             'checkpoint grading identity differs')
            checkpoint_count+=1
        evidence.require(checkpoint_count==sum(len(v['run']['checkpoints']) for v in outcomes if v['status']=='finished'),
                         'checkpoint grading inventory incomplete')
    active_ids={x['episode_id'] for x in active}
    active_packet_ids={p['packet_id'] for p in packets if p['episode_id'] in active_ids}
    return {'solver_endpoints': len(outcomes), 'active_solver_endpoints':len(active),
            'active_episode_ids':sorted(active_ids),'judge_assessments': len(judged),
            'active_judge_assessments':sum(j['packet_id'] in active_packet_ids for j in judged),
            'failed_initializations':failures,'failed_solver_attempts':sum(x['status']=='failed' for x in outcomes),
            'graded_checkpoints':checkpoint_count,
            'mechanically_complete': sum(x.get('verdict') == 'complete' for x in outcomes),
            'active_mechanically_complete':sum(x.get('verdict')=='complete' for x in active),
            'scored_judges': sum(x['status'] == 'scored' for x in judged), 'scope': 'read-only byte/identity/schema checks, not independent efficacy replication'}


def integrity_controls():
    import tempfile
    import shutil
    from common import PRIVATE
    outcomes = []
    def reject(id_, function):
        try:function()
        except (ValueError, KeyError, json.JSONDecodeError):outcomes.append({'id': id_, 'rejected': True})
        else:raise ValueError('integrity control accepted: '+id_)
    # Shared seal checker rejects changed log bytes and file inventories, without touching published runs.
    with tempfile.TemporaryDirectory(prefix='evidence-control-', dir=PRIVATE) as temp:
        path = Path(temp);(path/'log.txt').write_text('original');evidence.seal(path)
        evidence.verify_seal(path)
        (path/'log.txt').write_text('changed')
        reject('changed-log-seal', lambda: evidence.verify_seal(path))
    episode = next((DATA/'runs').iterdir())
    original = load(episode/'candidate.json')
    altered = copy.deepcopy(original);altered['files']['forged.java'] = '0'*64
    reject('candidate-inventory-change', lambda: evidence.require(tree(episode/'candidate') == altered['files'], 'candidate mismatch'))
    with tempfile.TemporaryDirectory(prefix='stale-run-control-', dir=PRIVATE) as temp:
        clone = Path(temp)/'run';shutil.copytree(episode, clone)
        verify_episode(clone)
        state = load(clone/'outcome.json');state['status'] = 'running';write(clone/'outcome.json', state)
        evidence.seal(clone)  # isolate terminality from a simpler seal mismatch
        reject('stale-running-not-success', lambda: verify_episode(clone))
        state=load(episode/'outcome.json');write(clone/'outcome.json',state)
        frozen=load(clone/'inputs.json');frozen['files']['pom.xml']='0'*64;write(clone/'inputs.json',frozen)
        evidence.seal(clone)
        reject('forged-start-inventory',lambda:verify_episode(clone))
        write(clone/'inputs.json',load(episode/'inputs.json'))
        target=clone/'candidate/pom.xml';target.write_bytes(target.read_bytes()+b'\n<!-- unauthorized build edit -->\n')
        modified=load(clone/'candidate.json');modified['files']=tree(clone/'candidate');modified['tree_sha256']=evidence.sha(clone/'candidate')
        write(clone/'candidate.json',modified)
        state['candidate']=modified;write(clone/'outcome.json',state)
        grade=load(clone/'grading/result.json');grade['candidate_identity']=modified['tree_sha256'];grade['candidate_inputs']=modified['files']
        write(clone/'grading/result.json',grade);evidence.seal(clone)
        reject('forbidden-build-edit-through-episode-verifier',lambda:verify_episode(clone))
    with tempfile.TemporaryDirectory(prefix='failed-run-control-',dir=PRIVATE) as temp:
        failed=Path(temp)
        write(failed/'outcome.json',{'status':'failed','model':SOLVERS[0],'task_id':'G01',
            'episode_id':'synthetic-failure','error_type':'RuntimeError','error':'injected setup failure'})
        evidence.seal(failed)
        evidence.require(verify_episode(failed)['verdict']=='infrastructure_failure','failed setup not reportable')
        outcomes.append({'id':'terminal-failed-setup-accepted-as-failure','accepted_failure':True})
    from tasks import allowed
    reject('forbidden-build-edit', lambda: evidence.require(allowed('pom.xml', definition('G01')), 'forbidden edit'))
    reject('malformed-judge-json', lambda: parse_score('{"total":20}', 'synthetic'))
    from common import check_allowance
    budget=load(DATA/'budget-attestation.json')
    check_allowance(budget,'solver',0,budget['date'])
    reject('expired-operator-allowance', lambda: check_allowance(budget,'solver',0,'2099-01-01'))
    reject('consumed-solver-batch', lambda: check_allowance(budget,'solver',budget.get('solver_episode_limit',6),budget['date']))
    reject('consumed-judge-batch', lambda: check_allowance(budget,'judge',budget.get('judge_assessment_limit',18),budget['date']))
    packet = load(DATA/'judging/assignment-map.json')['packets'][0]
    body = (DATA/'judging/packets'/packet['packet_id']/'packet.md').read_text()+'\nSolver: '+packet['solver_model']
    forged = dict(packet, packet_sha256=hashlib.sha256(body.encode()).hexdigest())
    reject('blinded-assignment-leak', lambda: verify_packet(forged, body))
    raw=(DATA/'judging/packets'/packet['packet_id']/'packet.md').read_bytes()
    reject('wrong-packet-candidate',lambda:verify_packet(dict(packet,candidate_identity='0'*64),raw))
    other=next(p for p in (DATA/'runs').iterdir() if load(p/'outcome.json')['task_id']!=load(DATA/'runs'/packet['episode_id']/'outcome.json')['task_id'])
    reject('wrong-packet-endpoint',lambda:verify_packet(dict(packet,episode_id=other.name),raw))
    native=next(p.parent for p in (DATA/'judging/results').glob('*/*/outcome.json') if load(p)['status']=='scored')
    native_packet=next(p for p in load(DATA/'judging/assignment-map.json')['packets'] if p['packet_id']==native.parent.name)
    with tempfile.TemporaryDirectory(prefix='native-score-control-',dir=PRIVATE) as temp:
        clone=Path(temp)/native.name
        shutil.copytree(native,clone)
        score=load(clone/'score.json');dimension=next(iter(score['scores']))
        score['scores'][dimension]=(score['scores'][dimension]+1)%5;score['total']=sum(score['scores'].values())
        write(clone/'score.json',score);evidence.seal(clone)
        reject('forged-schema-valid-native-score',lambda:verify_judge(clone,native_packet))
    write(DATA/'integrity-controls.json', {'controls': outcomes, 'scope': 'synthetic/read-only counterexamples; no paid reruns'})
    return outcomes


if __name__ == '__main__':
    print(json.dumps(verify_all(), indent=2))
