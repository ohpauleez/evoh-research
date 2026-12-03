"""Read-only evidence checks and deterministic frontier selection; no inferred model inability."""
import copy
import difflib
import json
from pathlib import Path
import re
import shutil
import statistics
import tempfile

from frontier import (HERE,ROOT,DATA,PRIVATE,FILES,SOLVERS,JUDGES,evidence,load,write,inventory,
    guard,freeze_inputs,digest_bytes)
from scoring import first_answer,RUBRIC,SCHEMA


def verify_controls():
    receipt=load(DATA/'controls.json');seen=set()
    for row in receipt['rows']:
        path=ROOT/row['result'];grade=load(path);evidence.verify_seal(path.parent)
        evidence.require((row['task'],row['variant']) not in seen,'duplicate task control')
        seen.add((row['task'],row['variant']))
        evidence.require(row['pass'] and row['observed']==grade['verdict'],'control verdict mismatch')
        evidence.require(grade['grader_sha256']==evidence.sha(HERE/'graders'/row['task']),'control used another grader')
        source=path.parent.parent/(path.parent.name+'-input')
        evidence.require(inventory(source)==grade['candidate_files'] and evidence.sha(source)==grade['candidate_sha256'],
                         'control source inventory differs')
        if row['variant']=='reference':
            evidence.require((source/FILES[row['task']]).read_bytes()==(HERE/'reference'/row['task']/FILES[row['task']]).read_bytes(),
                             'qualified reference source changed')
        for command in grade['commands']:
            evidence.require(evidence.sha(ROOT/command['log'])==command['log_sha256'],'control command log changed')
        negative=row['variant']=='fault' or row['variant'].endswith('-fault') or row['variant']=='false-proof-assertion'
        if negative:evidence.require(grade['verdict'] in ['semantic_failure','proof_failure'],'fault did not fail semantically')
        else:evidence.require(grade['verdict']=='complete' and all(c['exit_code']==0 for c in grade['commands']),'positive control not complete')
    expected={('JVM1',v) for v in ['reference','preserving','fault']}|{
        ('CON1',v) for v in ['reference','preserving','fault','factory-lock-fault','exception-lock-fault','shared-close-fault','post-close-grant-fault']}|{
        ('JML1',v) for v in ['reference','preserving','fault','false-proof-assertion']}
    evidence.require(seen==expected and receipt['pass'] and set(receipt['qualified_tasks'])==set(FILES),'task control matrix incomplete')
    for task in FILES:
        row=next(r for r in receipt['rows'] if r['task']==task and r['variant']=='reference')
        batch=(ROOT/row['result']).parent.parent
        public=load(batch/(task+'-public.json'))
        evidence.require(public['exit_code']==0 and evidence.sha(ROOT/public['log'])==public['log_sha256']
                         and 'PUBLIC_SMOKE_PASS' in (ROOT/public['log']).read_text(),'reference public command did not pass')
    return {'controls':len(seen),'qualified_tasks':receipt['qualified_tasks'],'status':'pass'}


def failure(outcome,folder=None):
    evidence.require(outcome['status']=='failed' and outcome.get('error_type') and outcome.get('error'),'missing terminal failure')
    partial=Path(folder)/'score.json' if folder else None
    return {**outcome,'qualified_score':False,'partial_score_sha256':evidence.sha(partial) if partial and partial.exists() else None}


def verify_run(folder):
    folder=Path(folder)
    annotation=DATA/'adjudications'/(folder.name+'.json')
    if annotation.exists():
        value=load(annotation);raw=load(folder/'outcome.json')
        evidence.require(value['episode_id']==folder.name and raw['status']=='running'
            and value['effective_status']=='interrupted' and value['raw_tree_sha256']==evidence.sha(folder),
            'terminal interruption annotation does not match preserved raw evidence')
        return {**raw,'status':'interrupted','recorded_status':'running','verdict':'not_evaluated',
                'terminal_annotation':str(annotation.relative_to(ROOT))}
    evidence.verify_seal(folder);out=load(folder/'outcome.json')
    evidence.require(out['task'] in FILES and out['model'] in SOLVERS and out['replicate'] in [1,2,3],'unknown solver cell')
    if out['status']=='failed':return failure(out,folder)
    evidence.require(out['status']=='finished','solver is not terminal')
    manifest=load(DATA/'manifest.json');inputs=load(folder/'inputs.json')
    evidence.require(inputs['manifest_sha256']==evidence.sha(DATA/'manifest.json')
        and inputs['protocol_sha256']==evidence.sha(HERE/'protocol.json')
        and inputs['toolchain_sha256']==evidence.sha(DATA/'toolchain.json'),'solver input constellation differs')
    evidence.require(inputs['start_files']==inventory(folder/'start')==manifest['tasks'][out['task']]['bundle_files'],'canonical task start differs')
    evidence.require((inputs['task'],inputs['model'],inputs['replicate'])==(out['task'],out['model'],out['replicate']),'input cell differs')
    candidate=load(folder/'candidate.json')
    evidence.require(candidate==out['candidate'] and candidate['files']==inventory(folder/'candidate')
        and candidate['sha256']==evidence.sha(folder/'candidate'),'candidate input identity differs')
    grade=load(folder/'grading/result.json');evidence.verify_seal(folder/'grading')
    evidence.require(grade['task']==out['task'] and grade['candidate_sha256']==candidate['sha256']
        and grade['candidate_files']==candidate['files'] and grade['verdict']==out['verdict'],'grade uses another task/candidate/outcome')
    evidence.require(grade['edits']==guard(out['task'],folder/'candidate'),'edit/contract classification differs')
    evidence.require(grade['grader_sha256']==evidence.sha(HERE/'graders'/out['task']),'grader changed')
    for cmd in grade['commands']:
        evidence.require(evidence.sha(ROOT/cmd['log'])==cmd['log_sha256'],'grade log changed')
    expected={'providerID':'github-copilot','id':out['model'].split('/',1)[1].split('#')[0],'variant':out['model'].split('#')[1]}
    evidence.require(out['model_selection']==load(folder/'session-start.json')['model']==expected,'solver model/variant differs')
    runtime=load(folder/'runtime.json')
    evidence.require(all(v==0 for v in runtime['initial_session_counts'].values())
        and {'session_v2','session_message','event'}<=set(runtime['initial_session_counts']),'private state not verified empty')
    agents={a['id']:a for a in runtime['agents']['data']}
    evidence.require(all(agents[n]['model']==expected for n in ['build','title','summary','compaction']),'solver/helper model differs')
    for name,digest in inputs['adapters'].items():
        path=DATA/'adapters'/(digest+'-'+Path(name).name)
        evidence.require(path.exists() and evidence.sha(path)==digest,'loaded adapter source bytes unavailable')
    for checkpoint in out['run']['checkpoints']:
        if checkpoint.get('format')=='canonical-delta-v1':
            from snapshots import SnapshotStore
            value=SnapshotStore(ROOT/checkpoint['store']).verify(checkpoint['snapshot_id'])
            evidence.require(value['files']==checkpoint['files'] and value['candidate_identity']==checkpoint['candidate_identity'],
                             'compact checkpoint changed')
        else:evidence.require(inventory(ROOT/checkpoint['path'])==checkpoint['files'],'historical checkpoint changed')
    return out


def verify_packet(entry):
    folder=DATA/'judging/packets'/entry['packet_id'];raw=(folder/'packet.md').read_bytes();text=raw.decode()
    evidence.require(digest_bytes(raw)==entry['packet_sha256'] and len(raw)==entry['bytes'],'packet bytes differ')
    run=DATA/'runs'/entry['episode_id'];out=verify_run(run)
    evidence.require(out['status']=='finished' and out['model']==entry['solver_model'] and out['task']==entry['task']
        and out['replicate']==entry['replicate'] and out['candidate']['sha256']==entry['candidate_sha256'],'packet cell/candidate differs')
    evidence.require(entry['rubric_sha256']==evidence.sha(RUBRIC)==load(HERE/'protocol.json')['rubric_sha256']
        and entry['schema_sha256']==evidence.sha(SCHEMA),'rubric/schema changed')
    public={k:v for k,v in entry.items() if k not in ['episode_id','solver_model','replicate','task']}
    evidence.require(public==load(folder/'public-manifest.json'),'public packet metadata differs')
    evidence.require(entry['solver_model'] not in text and entry['episode_id'] not in text,'assignment leaked')
    evidence.require((run/'start/task.md').read_text() in text and RUBRIC.read_text() in text and SCHEMA.read_text() in text,'task/rubric/schema not in packet')
    before=inventory(run/'start');after=inventory(run/'candidate')
    changed=sorted(n for n in set(before)|set(after) if before.get(n)!=after.get(n))
    evidence.require(changed==entry['changed_files']==re.findall(r'^## Complete submitted file (.+)$',text,re.M),'packet submitted-file set differs')
    for name in changed:
        a=(run/'start'/name).read_text() if (run/'start'/name).exists() else ''
        b=(run/'candidate'/name).read_text() if (run/'candidate'/name).exists() else ''
        diff=''.join(difflib.unified_diff(a.splitlines(keepends=True),b.splitlines(keepends=True),fromfile='before/'+name,tofile='candidate/'+name))
        evidence.require('## Complete submitted file '+name+'\n```\n'+b+'\n```' in text
            and '## Diff '+name+'\n```diff\n'+diff+'\n```' in text,'packet source/diff differs')
    return entry


def verify_judge(folder,entry):
    evidence.verify_seal(folder);out=load(folder/'outcome.json')
    evidence.require(out['judge_model'] in JUDGES and out['packet_id']==entry['packet_id']
        and out['packet_sha256']==entry['packet_sha256'] and out['rubric_sha256']==entry['rubric_sha256'],'judge packet/configuration differs')
    if out['status']=='failed':return failure(out,folder)
    evidence.require(out['status'] in ['scored','nonconforming'],'judge not terminal')
    expected={'providerID':'github-copilot','id':out['judge_model'].split('/',1)[1].split('#')[0],'variant':out['judge_model'].split('#')[1]}
    evidence.require(out['model_selection']==load(folder/'session-start.json')['model']==expected,'judge model differs')
    runtime=load(folder/'runtime.json');agents={a['id']:a for a in runtime['agents']['data']}
    evidence.require(all(agents[n]['model']==expected for n in ['build','title','summary','compaction']),'judge helper differs')
    evidence.require(agents['build']['permissions']==[{'action':'*','resource':'*','effect':'deny'}],'judge not tool-free')
    source,score=first_answer(folder,entry['packet_id'])
    if out['status']=='scored':
        evidence.require(score is not None and score==load(folder/'score.json'),'score not first valid original answer')
        evidence.require(str(source.relative_to(ROOT))==out['answer_source'] and evidence.sha(source)==out['answer_sha256'],'score source bytes differ')
    else:evidence.require(score is None,'nonconforming status hides valid answer')
    return out


def verify(complete=True):
    if (DATA/'closure.json').exists():
        from closeout import verify as verify_closed
        return verify_closed()
    freeze_inputs();verify_controls();runs=[];judges=[]
    for p in sorted((DATA/'runs').glob('*/outcome.json')):runs.append(verify_run(p.parent))
    cells=[(r['task'],r['model'],r['replicate']) for r in runs]
    evidence.require(len(set(cells))==len(cells),'duplicate selected solver cell')
    protocol=load(HERE/'protocol.json')
    expected={(task,model,rep) for task in load(DATA/'controls.json')['qualified_tasks'] for model in SOLVERS for rep in [1,2,3]}
    if complete:evidence.require(set(cells)==expected,'solver matrix incomplete')
    packets=load(DATA/'judging/assignment-map.json')['packets'] if (DATA/'judging/assignment-map.json').exists() else []
    evidence.require(len({p['episode_id'] for p in packets})==len(packets),'duplicate packet per endpoint')
    for entry in packets:
        verify_packet(entry);results=[]
        root=DATA/'judging/results'/entry['packet_id']
        for p in sorted(root.glob('*/outcome.json')):results.append(verify_judge(p.parent,entry))
        evidence.require(len({j['judge_model'] for j in results})==len(results),'duplicate judge model')
        if complete:evidence.require({j['judge_model'] for j in results}==set(JUDGES),'judge matrix incomplete')
        judges+=results
    if complete:evidence.require({p['episode_id'] for p in packets}=={r['episode_id'] for r in runs if r['status']=='finished'},'missing endpoint packet')
    evidence.require(len(runs)<=protocol['solver_limit'] and len(judges)<=protocol['judge_limit'],'batch allowance exceeded')
    return {'solver_attempts':len(runs),'judgments':len(judges),'scored':sum(j['status']=='scored' for j in judges),
        'completed_candidates':sum(r.get('verdict')=='complete' for r in runs),'status':'pass','complete_matrix_required':complete}


def task_decision(trials):
    luna=[r for r in trials if r['model']==SOLVERS[0]]
    sol=[r for r in trials if r['model']==SOLVERS[1]]
    successful=[r for r in sol if r.get('verdict')=='complete']
    totals=[j['score']['total'] for r in successful for j in r['judges'] if j['score'] and j['score']['total'] is not None]
    median=statistics.median(totals) if totals else None
    judgments_complete=all(len(r['judges'])==3 and all(j['status']=='scored' and j['score'] and j['score']['total'] is not None for j in r['judges']) for r in successful)
    luna_success=sum(r.get('verdict')=='complete' for r in luna)
    valid_trials=all(r['status']=='finished' and r.get('verdict')!='infrastructure_failure' for r in trials)
    accepted=len(luna)==len(sol)==3 and valid_trials and luna_success==0 and len(successful)>=2 and judgments_complete and median is not None and 10<=median<=14
    return {'luna_trials':len(luna),'luna_successes':luna_success,'sol_trials':len(sol),'sol_successes':len(successful),
        'successful_sol_judge_totals':totals,'successful_sol_score_median':median,
        'all_trials_valid':valid_trials,'accepted':accepted,'status':'ACCEPTED' if accepted else 'NOT ACCEPTED'}


def report(complete=True):
    if (DATA/'closure.json').exists():
        from closeout import report as report_closed
        return report_closed()
    verified=verify(complete);runs=[load(p) for p in sorted((DATA/'runs').glob('*/outcome.json'))]
    mapping=load(DATA/'judging/assignment-map.json')['packets'];packets={p['episode_id']:p for p in mapping}
    rows=[];costs=[]
    for run in runs:
        scores=[]
        if run['episode_id'] in packets:
            entry=packets[run['episode_id']]
            for model in JUDGES:
                path=DATA/'judging/results'/entry['packet_id']/model.split('/',1)[1].replace('#','-')
                if (path/'outcome.json').exists():
                    result=load(path/'outcome.json');score=load(path/'score.json') if result['status']=='scored' else None
                    scores.append({'judge':model,'status':result['status'],'score':score,'result':str((path/'outcome.json').relative_to(ROOT))})
        rows.append({**run,'judges':scores})
    selected=[];task_results={}
    for task in FILES:
        trials=[r for r in rows if r['task']==task]
        result=task_decision(trials)
        if task in load(DATA/'controls.json')['blocked_tasks']:
            result.update(status='BLOCKED BEFORE CALIBRATION',blocker=load(DATA/'controls.json')['blocked_tasks'][task])
        task_results[task]=result
        if result['accepted']:selected.append(task)
    for p in sorted((DATA/'runs').glob('*/outcome.json'))+sorted((DATA/'judging/results').glob('*/*/outcome.json')):
        folder=p.parent;out=load(p)
        for phase in ['cli','format-repair']:
            if not (folder/phase/'result.json').exists():continue
            cli=load(folder/phase/'result.json');stats_path=(folder/'stats.json') if phase=='cli' else folder/phase/'stats.json'
            costs.append({'id':str((folder/phase).relative_to(ROOT)),'phase':phase,'outcome':str(p.relative_to(ROOT)),
                'cli_seconds':cli['seconds'],'primary_steps':cli['event_types'].get('step_start',0),
                'stats':load(stats_path) if stats_path.exists() else None,
                'scope':'native stats cumulative within session; repair totals not additively independent',
                'provider_usd':None,'energy_joules':None,'http_requests':None})
    grade_paths=list((DATA/'controls').rglob('result.json'))+list((DATA/'runs').glob('*/grading/result.json'))
    for p in grade_paths:
        grade=load(p)
        for i,cmd in enumerate(grade['commands']):costs.append({'id':str(p.relative_to(ROOT))+':'+str(i),'phase':'offline-evaluation',**cmd})
    summary={'protocol':load(HERE/'protocol.json'),'verification':verified,'task_results':task_results,'accepted_tasks':selected,'runs':rows,
        'empirical_goal_met':bool(selected),'scope':'development-selected task instances; neither general inability nor model superiority is established',
        'cost_scope':'all retained CLI rounds/known evaluator commands; unknown authoring/setup/provider dollars/retries/energy not zero'}
    write(DATA/'summary.json',summary);write(DATA/'cost-ledger.json',{'events':costs,'aws_usd':0,'actual_provider_usd':None,
        'unknown':['research authoring/review cost','complete setup/capture CPU','provider retries and HTTP count','energy','Copilot billing conversion']})
    write(DATA/'verification.json',verified)
    lines=['# Capability-frontier calibration','',
        'Target: Luna/medium0/3 versus Sol/high≥2/3 mechanical success, with median successful-Sol judge total10–14/20.',
        'Three fixed tasks; three fresh runs per model. The same frozen five-dimension rubric is used by Kimi K3/max, Opus5.5/xhigh and Sol/high.',
        '', '| Task | Luna successes | Sol successes | Successful-Sol judge median | Decision |',
        '| --- | ---: | ---: | ---: | --- |']
    for task,r in task_results.items():lines.append(f"| {task} | {r['luna_successes']}/{r['luna_trials']} | {r['sol_successes']}/{r['sol_trials']} | {r['successful_sol_score_median']} | {r['status']} |")
    lines+=['','## Result','',('Accepted tasks: '+', '.join(selected) if selected else
        '**No task met the requested separation and score band.** The implemented task set does not establish the desired capability frontier. Harder variants need a new frozen revision; do not lower grades, hide runs or change success criteria.'),
        '', 'Mechanical completion is independent of judge opinion. Failure to prove mandatory JML obligations is failure, not satisfactory success. '
        'Concurrency checks cover controlled schedules and finite stress, not every Java Memory Model execution. '
        'JVM checks cover generated fixtures and structural boundaries, not all valid class files.',
        '', 'Solver networking remains detective-only; evaluator networking is disabled. Sol is both a solver family and one judge, '
        'so fresh contexts do not imply independent errors. These development instances are not held-out tasks.',
        '', 'See [summary](data/summary.json), [cost ledger](data/cost-ledger.json), [protocol](protocol.json), '
        '[controls](data/controls.json) and [verification](data/verification.json).']
    (HERE/'report.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps({'verification':verified,'task_results':task_results,'accepted_tasks':selected},indent=2),flush=True)
    return summary


def integrity_controls():
    checks=[]
    def reject(name,fn):
        try:fn()
        except (ValueError,KeyError,TypeError):checks.append({'id':name,'rejected':True})
        else:raise ValueError('counterexample accepted: '+name)
    run=next(p.parent for p in (DATA/'runs').glob('*/outcome.json') if load(p)['status']=='finished')
    with tempfile.TemporaryDirectory(prefix='integrity-',dir=PRIVATE) as temp:
        clone=Path(temp)/'clone';shutil.copytree(run,clone)
        verify_run(clone)
        (clone/'cli/stdout.jsonl').write_text('altered')
        reject('changed-native-log',lambda:verify_run(clone))
        shutil.rmtree(clone);shutil.copytree(run,clone)
        inputs=load(clone/'inputs.json');inputs['start_files']['run.sh']='0'*64
        write(clone/'inputs.json',inputs);evidence.seal(clone)
        reject('forged-canonical-start',lambda:verify_run(clone))
        shutil.rmtree(clone);shutil.copytree(run,clone)
        target=clone/'candidate/run.sh';target.write_text(target.read_text()+'\nexit 0\n')
        candidate={'files':inventory(clone/'candidate'),'sha256':evidence.sha(clone/'candidate')}
        write(clone/'candidate.json',candidate)
        out=load(clone/'outcome.json');out['candidate']=candidate;write(clone/'outcome.json',out)
        grade=load(clone/'grading/result.json');grade['candidate_files']=candidate['files'];grade['candidate_sha256']=candidate['sha256']
        write(clone/'grading/result.json',grade);evidence.seal(clone/'grading');evidence.seal(clone)
        reject('forbidden-public-build-edit',lambda:verify_run(clone))
    # Guard the contract directly against a weaker but satisfiable replacement.
    from frontier import bundle
    with tempfile.TemporaryDirectory(prefix='contract-control-',dir=PRIVATE) as temp:
        source=Path(temp)
        for name,value in bundle('JML1').items():(source/name).write_text(value)
        implementation=source/'Reservation.java'
        implementation.write_text(implementation.read_text().replace('requires 0 <= size','requires size == 1 && 0 <= size'))
        reject('strengthened-public-JML-precondition',lambda:evidence.require(guard('JML1',source)['valid'],'frozen contract'))
    entry=load(DATA/'judging/assignment-map.json')['packets'][0]
    reject('wrong-packet-candidate',lambda:verify_packet(dict(entry,candidate_sha256='0'*64)))
    other=next(p.parent.name for p in (DATA/'runs').glob('*/outcome.json') if p.parent.name!=entry['episode_id'])
    reject('wrong-packet-endpoint',lambda:verify_packet(dict(entry,episode_id=other)))
    scored=next(p.parent for p in (DATA/'judging/results').glob('*/*/outcome.json') if load(p)['status']=='scored')
    entry=next(e for e in load(DATA/'judging/assignment-map.json')['packets'] if e['packet_id']==scored.parent.name)
    with tempfile.TemporaryDirectory(prefix='score-control-',dir=PRIVATE) as temp:
        clone=Path(temp)/scored.name;shutil.copytree(scored,clone)
        score=load(clone/'score.json');name=next(k for k,v in score['scores'].items() if v is not None)
        score['scores'][name]=(score['scores'][name]+1)%5
        score['total']=None if any(v is None for v in score['scores'].values()) else sum(score['scores'].values())
        write(clone/'score.json',score);evidence.seal(clone)
        reject('invented-schema-valid-judge-score',lambda:verify_judge(clone,entry))
    write(DATA/'integrity-controls.json',{'checks':checks,'paid_model_calls':0})
    return checks


def decision_controls():
    base=[]
    for model in SOLVERS:
        for rep in [1,2,3]:
            base.append({'model':model,'replicate':rep,'status':'finished',
                'verdict':'complete' if model==SOLVERS[1] and rep<=2 else 'semantic_failure',
                'judges':[{'judge':j,'status':'scored','score':{'total':12}} for j in JUDGES]})
    rows=[]
    def check(name,trials,expected):
        result=task_decision(trials)
        evidence.require(result['accepted']==expected,'selection rule counterexample: '+name)
        rows.append({'id':name,'expected_accepted':expected,'observed_accepted':result['accepted']})
    check('0-of-3-vs-2-of-3-satisfactory',base,True)
    for total,expected in [(9,False),(10,True),(14,True),(15,False)]:
        case=copy.deepcopy(base)
        for r in case:
            for j in r['judges']:j['score']['total']=total
        check('quality-band-'+str(total),case,expected)
    case=copy.deepcopy(base);case[0]['verdict']='complete';check('one-luna-success-disqualifies',case,False)
    case=copy.deepcopy(base);case[3]['verdict']='semantic_failure';check('one-sol-success-insufficient',case,False)
    case=copy.deepcopy(base);case[0].update(status='failed',verdict='infrastructure_failure');check('infrastructure-is-not-model-failure',case,False)
    case=copy.deepcopy(base);case[3]['judges'].pop();check('missing-judge-not-satisfactory',case,False)
    case=copy.deepcopy(base);case[3]['judges'][0]['score']['total']=None;check('insufficient-evidence-total-not-satisfactory',case,False)
    check('incomplete-replication-not-confirmed',base[:-1],False)
    write(DATA/'decision-controls.json',{'checks':rows,'paid_model_calls':0})
    return rows
