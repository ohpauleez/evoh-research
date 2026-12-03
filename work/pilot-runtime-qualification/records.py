"""Map real native evidence to pilot-v2 notebook/cost schemas; unavailable measurements stay explicit."""
import copy
import datetime
import hashlib
import json
from pathlib import Path
import re

from common import DATA, HERE, ROOT, evidence, load, write

BASE = ROOT/'work/experimental-baseline-design'


def reference(path):
    path = Path(path)
    return {'id':str(path.relative_to(ROOT)), 'sha256':evidence.sha(path)}


def measurements(stats=None, cli=None, model_work=True):
    template = copy.deepcopy(load(BASE/'examples/notebook-smoke.json')['measurements'])
    for metric in template.values():
        metric.update(value=None, reason='not measured for this phase')
    def set_(name, value, reason=None):template[name].update(value=value, reason=reason)
    set_('aws_usd',0,'no AWS resource used')
    set_('requests',None,'HTTP inference requests/retries not directly counted; steps are distinct')
    set_('provider_usd',None,'model estimates are not actual Copilot billing')
    set_('gpu_seconds',None,'no local GPU work; provider GPU time unavailable')
    set_('energy_joules',None,'no qualified energy counter')
    if stats:
        set_('steps',stats['steps']);set_('turns',stats['prompts'])
        for field in ['input','output','reasoning']:set_(field+'_tokens',stats['tokens'][field])
        set_('cached_tokens',stats['tokens']['cache']['read'])
    if cli:
        set_('elapsed_seconds',cli['seconds'])
        set_('primary_steps',cli['event_types'].get('step_start',0))
    if not model_work:
        for field in ['requests','steps','primary_steps','turns','input_tokens','output_tokens','cached_tokens','reasoning_tokens','provider_usd']:
            set_(field,0,'phase invokes no model')
    return template


def emit():
    destination=DATA/'records';destination.mkdir(exist_ok=True)
    notebook_template=load(BASE/'examples/notebook-smoke.json')
    from tasks import TASKS, definition, public_inputs
    tasks_snapshot=[]
    for id_ in TASKS:
        public=DATA/'public-inputs'/id_
        public_inputs(id_,public)
        tasks_snapshot.append({'task':definition(id_),'public_task_sha256':evidence.sha(public/'task.md'),
                               'scope':'derived snapshot of canonical definition actually used; never solver-visible private metadata'})
    write(HERE/'tasks/manifest.json',{'tasks':tasks_snapshot,'canonical_sha256':evidence.sha(ROOT/'work/initial-domain-selection/data/task-manifest.json')})
    events=[]
    paths=sorted((p for p in (DATA/'runs').glob('*/outcome.json') if load(p)['status']=='finished'),
                 key=lambda p:load(p.parent/'session-start.json')['time']['created'])
    order_by_id={p.parent.name:i+1 for i,p in enumerate(paths)}
    def event(id_, phase, episode, source, values, failed=False):
        events.append({'id':id_,'phase':phase,'episode_id':episode,'measurements':values,'failed':failed,'raw_artifact':reference(source)})
        return id_
    for p in sorted((DATA/'runs').glob('*/outcome.json')):
        folder=p.parent;outcome=load(p);episode=outcome['episode_id']
        if outcome['status']=='failed':
            event(episode+':failed-attempt','failed_solver_attempt',episode,p,measurements(model_work=True),True)
            continue
        stats=load(folder/'stats.json')['data']
        inputs=load(folder/'inputs.json')
        version=outcome.get('package_version',inputs.get('package_version','task-package-v1'))
        qualification=('infrastructure_failure' if version=='task-package-v1' and outcome['task_id'] in ['G01','G08'] else outcome['verdict'])
        evidence.require(evidence.sha(DATA/'public-inputs'/outcome['task_id']/'task.md')==inputs['task_brief_sha256'],
                         'reconstructed public input differs from actual pre-prompt hash')
        start_identity=hashlib.sha256(json.dumps(list(inputs['files'].items())).encode()).hexdigest()
        measured=measurements(stats,outcome['run'])
        cost_ids=[event(episode+':N-cli','task_inference',episode,folder/'cli/result.json',measured,
                        failed=outcome['verdict']!='complete')]
        # Record grading commands distinctly; no hidden double charge to the inference event.
        grade=load(folder/'grading/result.json')
        for i,command in enumerate(grade['commands']):
            values=measurements(model_work=False)
            values['elapsed_seconds'].update(value=command['seconds'],reason=None)
            text=Path(command['log']).read_text()
            user=re.search(r'User time \(seconds\): ([\d.]+)',text)
            system=re.search(r'System time \(seconds\): ([\d.]+)',text)
            rss=re.search(r'Maximum resident set size \(kbytes\): (\d+)',text)
            if user and system:values['cpu_seconds'].update(value=float(user.group(1))+float(system.group(1)),reason=None)
            if rss:values['peak_rss_bytes'].update(value=int(rss.group(1))*1024,reason=None)
            cost_ids.append(event(episode+':grade-'+str(i),'evaluation',episode,Path(command['log']),values,command['exit_code']!=0))
        overhead=measurements(model_work=False)
        overhead['elapsed_seconds'].update(value=None,reason='solver setup/export/teardown duration was not separately timed')
        cost_ids.append(event(episode+':setup-overhead','setup_capture',episode,folder/'runtime.json',overhead))
        storage=measurements(model_work=False)
        storage['storage_bytes'].update(value=sum(f.stat().st_size for f in folder.rglob('*') if f.is_file()),reason=None)
        cost_ids.append(event(episode+':evidence-storage','storage',episode,p,storage))
        note=copy.deepcopy(notebook_template)
        note.update(schema_version=3,synthetic=False,protocol_id='runtime-qualification-'+version,episode_id=episode,
            question='Can this requested stock-OpenCode configuration execute and independently complete this smoke task?',
            hypotheses=['H1','H5','H9'],configuration_id=load(folder/'runtime.json')['configuration_sha256'],
            recipient=outcome['model'],task_id=outcome['task_id'],start_sha256=start_identity,
            repository='gson',difficulty='unmeasured',replicate=1,order=order_by_id[episode],arm='N',phase='smoke',bank_id=None,
            source_episodes=[],representation='none',execution_stage='submitted',retrieval=[],injection=None,
            frozen=True,state_writes=[],reset=['session','workspace','database','local-records','harness-artifacts'],
            feedback_sources=['public_brief','visible_checks','agent_tests'],adaptation_feedback=[],update_artifacts=[],
            evaluator_id='qualification-composite-v2',evaluator_sha256=evidence.sha(DATA/'evaluation-contract.json'),evaluator_exposures=1,
            selection_decision='original N submission/cap endpoint; later continuation excluded',
            raw_artifacts=[reference(folder/name) for name in ['inputs.json','runtime.json','cli/stdout.jsonl','stats.json','grading/result.json']]
                          +[reference(DATA/'obligation-audit.json'),reference(DATA/'packaging-correction.json'),reference(DATA/'evaluation-contract.json')],
            cost_ids=cost_ids,outcome=qualification,observations='Enabling runtime evidence only; elapsed measures CLI task phase, not full setup/evaluation. Presentation tier is not measured difficulty. Evaluator exposures=1 is per endpoint; the reused suite is development evidence. Package version='+version,
            assessment=('Target code checks passed, but the original package omitted mandatory JavaTimeTest and is operationally unqualified; retained as historical infrastructure failure.'
                        if qualification=='infrastructure_failure' else 'Independent bounded corpus, applicable public command and edit/JVM obligations pass; no universal correctness or model-ranking claim.'),
            next_decision='Qualify remaining adapter scope and plan real daily-memory loop/calibration.',human_interventions=[],
            measurements=measured,evidence_class='smoke',network_mode='detective-only',limit_mode='steps-and-wall',
            protocol_freeze_id=None,stop_reason=outcome['run']['stop_reason'],memory_status='absent',
            checkpoint_artifacts=[{'id':c['path'],'sha256':c['candidate_identity']} for c in outcome['run']['checkpoints']],
            holdout_confirmation_id=None,final_batch_started_at=None,continuation=None,
            graded_candidate={'id':episode+':candidate','sha256':outcome['candidate']['tree_sha256']},runtime_receipt=reference(folder/'runtime.json'))
        write(destination/(episode+'-notebook.json'),note)
        if outcome['continuation_control']:
            post=load(folder/'continuation-control/stats.json')['data']
            delta=copy.deepcopy(post)
            delta['steps']-=stats['steps'];delta['prompts']-=stats['prompts']
            for f in ['input','output','reasoning']:delta['tokens'][f]-=stats['tokens'][f]
            for f in ['read','write']:delta['tokens']['cache'][f]-=stats['tokens']['cache'][f]
            event(episode+':continuation-control','qualification_continuation',episode,
                  folder/'continuation-control/result.json',measurements(delta,outcome['continuation_control']))
    # Every initial and unnecessary repair round is actual resource use and remains charged.
    for p in sorted((DATA/'judging/results').glob('*/*/outcome.json')):
        folder=p.parent;outcome=load(p);id_=outcome['packet_id']+':'+folder.name
        if outcome['status']=='failed':
            event(id_+':failed-attempt','failed_judge_attempt',id_,p,measurements(model_work=True),True)
            continue
        initial=load(folder/'stats.json')['data'];cli=load(folder/'cli/result.json')
        event(id_+':initial','judge_inference',id_,folder/'cli/result.json',measurements(initial,cli))
        if (folder/'format-repair/result.json').exists():
            repair=load(folder/'format-repair/result.json');post=load(folder/'format-repair/stats.json')['data']
            delta=copy.deepcopy(post);delta['steps']-=initial['steps'];delta['prompts']-=initial['prompts']
            for f in ['input','output','reasoning']:delta['tokens'][f]-=initial['tokens'][f]
            for f in ['read','write']:delta['tokens']['cache'][f]-=initial['tokens']['cache'][f]
            event(id_+':unnecessary-repair','judge_adapter_error_repair',id_,folder/'format-repair/result.json',measurements(delta,repair))
    for p in sorted((DATA/'judging/failed-initializations').glob('*/*/*/outcome.json')):
        event('initialization:'+str(p.relative_to(DATA)),'failed_initialization',load(p)['packet_id'],p,
              measurements(model_work=False),True)
    # Include every historical grader attempt, including the initial infrastructure failure.
    grade_records=list((DATA/'evaluator-controls').rglob('result.json'))+list((DATA/'checkpoint-grading').rglob('result.json'))
    for p in sorted(grade_records):
        grade=load(p)
        for i,command in enumerate(grade['commands']):
            values=measurements(model_work=False);values['elapsed_seconds'].update(value=command['seconds'],reason=None)
            event('control:'+str(p.relative_to(DATA))+':'+str(i),'evaluator_qualification',str(p.parent.relative_to(DATA)),
                  Path(command['log']),values,command['exit_code']!=0)
    unknown=measurements(model_work=False)
    unknown['elapsed_seconds'].update(value=None,reason='preflight/auth/registry/debug and publication overhead not completely timed; do not fabricate total')
    event('qualification:other-overhead','qualification_overhead','qualification',DATA/'environment.json',unknown)
    write(DATA/'accounting-scope.json', {'instrumented':'CLI solver/judge rounds, continuation/repair, grading and stored evidence',
        'not_instrumented':'research-authoring dialogue, planning/fresh-context review tokens and hidden SDK retries',
        'policy':'unknown is not zero; manual provider attestation covers team usage; no actual billing total inferred'})
    authoring=measurements(model_work=True)
    authoring['elapsed_seconds'].update(value=None,reason='authoring/planning/review activity is outside the experiment timer')
    event('qualification:unmeasured-authoring-review','research_overhead','qualification',DATA/'accounting-scope.json',authoring)
    ledger={'schema_version':3,'synthetic':False,'protocol_id':'runtime-qualification-versioned','ledger_id':'qualification-physical-v1',
        'account_kind':'physical-study','horizon':len(paths),'workload_mix':'versioned original/repaired-package solver blocks; all judge/continuation/repair costs retained, no pooling or amortization claim',
        'physical_events':events,'allocations':[{'account':'study','event_id':e['id'],'weight':1} for e in events],
        'provider_usd':{'value':None,'unit':'USD','reason':'Copilot billing conversion unavailable; estimates are not billing'},
        'aws_usd':{'value':0,'unit':'USD','reason':'no AWS used'},'budget_attestation':str((DATA/'budget-attestation.json').relative_to(ROOT))}
    write(destination/'cost-ledger.json',ledger)
    invocations = sum(len(list(DATA.glob(pattern))) for pattern in [
        'runs/*/cli/invocation.json','runs/*/continuation-control/invocation.json',
        'judging/results/*/*/cli/invocation.json','judging/results/*/*/format-repair/invocation.json'])
    return {'notebooks':len(paths),'physical_events':len(events),'known_cli_prompt_invocations':invocations,
            'scope':'observed phase metrics plus explicit unknown setup/CPU/energy/provider-dollar fields, not fabricated complete totals'}


def validate_records(publish=False):
    import importlib.util
    import jsonschema
    spec=importlib.util.spec_from_file_location('baseline_semantic_record_checks',BASE/'validate-artifacts.py')
    parent=importlib.util.module_from_spec(spec);spec.loader.exec_module(parent)
    schema_ids={}
    counts={'notebooks':0,'cost_ledgers':0,'judge_scores':0}
    for path in sorted((DATA/'records').glob('*-notebook.json')):
        schema=load(BASE/'schemas/notebook.schema.json')
        jsonschema.Draft202012Validator.check_schema(schema)
        value=load(path);jsonschema.Draft202012Validator(schema).validate(value);parent.check_note(value)
        for ref in value['raw_artifacts']+[value['runtime_receipt']]:
            evidence.require(evidence.sha(ROOT/ref['id'])==ref['sha256'],'standard notebook artifact reference changed')
        counts['notebooks']+=1
    ledger=load(DATA/'records/cost-ledger.json');schema=load(BASE/'schemas/cost-ledger.schema.json')
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(ledger);parent.check_ledger(ledger)
    for event in ledger['physical_events']:
        ref=event['raw_artifact'];evidence.require(evidence.sha(ROOT/ref['id'])==ref['sha256'],'ledger artifact reference changed')
    counts['cost_ledgers']=1
    score_schema=load(HERE/'judge-schema.json');jsonschema.Draft202012Validator.check_schema(score_schema)
    from verify import verify_judge
    for packet in load(DATA/'judging/assignment-map.json')['packets']:
        for folder in (DATA/'judging/results'/packet['packet_id']).iterdir():
            if not folder.is_dir():continue
            judged=verify_judge(folder,packet)
            if judged['status']=='scored':
                jsonschema.Draft202012Validator(score_schema).validate(load(ROOT/judged['score_path']));counts['judge_scores']+=1
    expected_notebooks=sum(load(p)['status']=='finished' for p in (DATA/'runs').glob('*/outcome.json'))
    expected_judges=0
    for packet in load(DATA/'judging/assignment-map.json')['packets']:
        for folder in (DATA/'judging/results'/packet['packet_id']).iterdir():
            if folder.is_dir():expected_judges+=verify_judge(folder,packet)['status']=='scored'
    evidence.require(counts=={'notebooks':expected_notebooks,'cost_ledgers':1,'judge_scores':expected_judges},'standard records incomplete')
    result={'status':'pass','counts':counts,'validator':'jsonschema','schema_sha256':{
        'notebook':evidence.sha(BASE/'schemas/notebook.schema.json'),
        'cost_ledger':evidence.sha(BASE/'schemas/cost-ledger.schema.json'),
        'judge':evidence.sha(HERE/'judge-schema.json')},
        'scope':'schema/semantic/reference validation; not evidence of universal task correctness or complete billing'}
    if publish:write(DATA/'records-validation.json',result)
    return result


if __name__=='__main__':print(emit())
