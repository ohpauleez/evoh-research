"""Closed-study reconciliation with additive adjudication and versioned offline regrades."""
import datetime
import json
from pathlib import Path
import sys

import frontier as f

AUDIT=f.ROOT/'work/concurrency-grader-audit'
sys.path.insert(0,str(AUDIT))


def rows():
    from assessment import verify_run
    corrections={r['episode_id']:r for r in f.load(AUDIT/'data/regrades.json')['rows']}
    result=[]
    for path in sorted((f.DATA/'runs').glob('*/outcome.json'))+sorted((f.DATA/'baseline-reruns').glob('*/outcome.json')):
        value=verify_run(path.parent);raw=f.load(path)
        stats=f.load(path.parent/'stats.json')['data'] if (path.parent/'stats.json').exists() else None
        correction=corrections.get(value['episode_id'])
        total=(datetime.datetime.fromisoformat(value['finished'])-datetime.datetime.fromisoformat(value['started'])).total_seconds() if value.get('finished') else None
        result.append({'episode_id':value['episode_id'],'task':value['task'],'model':value['model'],
            'role':'separate-baseline' if 'baseline-' in value['episode_id'] else 'matrix',
            'recorded_status':raw['status'],'effective_status':value['status'],
            'original_verdict':raw.get('verdict'),'current_verdict':correction['current_verdict'] if correction else value.get('verdict'),
            'regrade_result':correction['regrade_result'] if correction else None,
            'outcome_sha256':f.evidence.sha(path),'tree_sha256':f.evidence.sha(path.parent),
            'cli_seconds':value.get('run',{}).get('seconds'),'total_seconds':total,
            'steps':stats['steps'] if stats else None,'tokens':stats['tokens'] if stats else None,
            'catalog_cost_estimate':stats['cost'] if stats else None,'actual_provider_usd':None,
            'evidence':str(path.relative_to(f.ROOT))})
    return result


def derive():
    observed=rows();matrix=[r for r in observed if r['role']=='matrix']
    cells={(r['task'],r['model'],f.load(f.ROOT/r['evidence'])['replicate']) for r in matrix}
    missing=[{'task':task,'model':model,'replicate':rep} for task in f.FILES for model in f.SOLVERS for rep in [1,2,3] if (task,model,rep) not in cells]
    counts={}
    for task in f.FILES:
        counts[task]={}
        for model in f.SOLVERS:
            selected=[r for r in matrix if r['task']==task and r['model']==model]
            counts[task][model]={'attempted':len(selected),'evaluated':sum(r['effective_status']=='finished' for r in selected),
                'original_successes':sum(r['original_verdict']=='complete' for r in selected),
                'current_successes':sum(r['current_verdict']=='complete' for r in selected)}
    luna=next(r for r in observed if r['task']=='JML1' and r['model']==f.SOLVERS[0])
    sol=next(r for r in observed if r['role']=='separate-baseline')
    effort={'luna_episode':luna['episode_id'],'sol_episode':sol['episode_id'],'runs_per_model':1,
        'luna_cli_seconds':luna['cli_seconds'],'sol_cli_seconds':sol['cli_seconds'],
        'cli_ratio_luna_to_sol':luna['cli_seconds']/sol['cli_seconds'],
        'luna_total_seconds':luna['total_seconds'],'sol_total_seconds':sol['total_seconds'],
        'total_ratio_luna_to_sol':luna['total_seconds']/sol['total_seconds'],
        'step_ratio_luna_to_sol':luna['steps']/sol['steps'],
        'catalog_ratio_sol_to_luna':sol['catalog_cost_estimate']/luna['catalog_cost_estimate'],
        'scope':'one successful run each; separate rerun is not substituted into the matrix; descriptive only'}
    return {'version':'closed-study-CON1-v2','status':'finished','physical_solver_attempts':len(observed),
        'matrix_attempts':len(matrix),'matrix_terminal_evaluated':sum(r['effective_status']=='finished' for r in matrix),
        'matrix_interrupted':sum(r['effective_status']=='interrupted' for r in matrix),'unstarted_cells':missing,
        'judge_assessments':len(list((f.DATA/'judging/results').glob('*/*/outcome.json'))),'counts':counts,
        'rows':observed,'jml_effort':effort,'accepted_tasks':[],
        'selection_outcome':'not accepted: no solve-rate separation meeting the frozen Luna 0/3 target',
        'historical_quality_band':[10,14],'quality_band_assessment':'not measured; operator identifies historical band as an initial guess, retired as future hard gate',
        'next_direction':'daily capture/distill/store/retrieve memory tool',
        'learning_claim':'no controlled memory/learning-treatment effect established; calibration supplies descriptive H5 inputs'}


def annotate():
    original=f.DATA/'runs/JML1-sol-r1-48167d45'
    prior=f.load(f.DATA/'baseline-reruns/JML1-sol-baseline-4b571af4/prior-attempt.json')
    value={'episode_id':original.name,'recorded_status':'running','effective_status':'interrupted',
        'adjudicated_at':f.now(),'reason':'controller recording did not finalize; original receipt remains unchanged',
        'raw_tree_sha256':f.evidence.sha(original),'raw_outcome_sha256':f.evidence.sha(original/'outcome.json'),
        'native_observation':prior.get('native_session'),'independent_grade':'not recorded',
        'rerun':'JML1-sol-baseline-4b571af4','model_failure':False,'original_bytes_modified':False}
    f.evidence.require(value['raw_tree_sha256']==prior['published_tree_sha256'],'original interrupted bytes changed')
    path=f.DATA/'adjudications'/(original.name+'.json')
    if path.exists():f.evidence.require(f.load(path)['raw_tree_sha256']==value['raw_tree_sha256'],'annotation mismatch')
    else:f.write(path,value)
    f.write(f.DATA/'closure.json',{'status':'finished','operator_decision_date':'2026-12-03',
        'source_review_sha256':f.evidence.sha(AUDIT/'inputs/calibration-review.md'),
        'scope':'bounded calibration closed with negative selection outcome; incomplete planned matrix remains explicit',
        'regrades_sha256':f.evidence.sha(AUDIT/'data/regrades.json'),'resume_paid_batch':False})


def verify():
    import audit
    audit.verify()
    closed=f.load(f.DATA/'closure.json')
    f.evidence.require(closed['status']=='finished' and not closed['resume_paid_batch']
        and closed['regrades_sha256']==f.evidence.sha(AUDIT/'data/regrades.json'),'closed-study binding changed')
    derived=derive()
    f.evidence.require(derived['physical_solver_attempts']==15 and derived['matrix_terminal_evaluated']==13
        and derived['matrix_interrupted']==1 and len(derived['unstarted_cells'])==4 and derived['judge_assessments']==0,'closed-study counts differ')
    f.evidence.require(all(any(c['current_successes']>0 for model,c in models.items() if model==f.SOLVERS[0]) for models in derived['counts'].values()),'negative selection argument differs')
    if (f.DATA/'summary.json').exists():f.evidence.require(f.load(f.DATA/'summary.json')==derived,'summary not derived from current preserved evidence')
    return {'status':'pass','closed_study':True,'full_matrix_executed':False,'physical_solver_attempts':15,
        'matrix_evaluated':13,'matrix_interrupted':1,'unstarted_cells':4,'judge_assessments':0,'con1_grader_version':'CON1-v2'}


def report():
    annotate();value=derive();f.write(f.DATA/'summary.json',value)
    ledger=[]
    for row in value['rows']:
        folder=(f.ROOT/row['evidence']).parent
        ledger.append({'episode_id':row['episode_id'],'phase':'solver','cli_seconds':row['cli_seconds'],
            'total_seconds':row['total_seconds'],'steps':row['steps'],'tokens':row['tokens'],
            'catalog_cost_estimate':row['catalog_cost_estimate'],'actual_provider_usd':None,
            'scope':'missing interrupted usage is unknown, not zero','evidence':row['evidence']})
        if (folder/'grading/result.json').exists():
            for command in f.load(folder/'grading/result.json')['commands']:
                ledger.append({'episode_id':row['episode_id'],'phase':'original-offline-grading',**command})
    for row in f.load(AUDIT/'data/regrades.json')['rows']:
        for command in f.load(f.ROOT/row['regrade_result'])['commands']:
            ledger.append({'episode_id':row['episode_id'],'phase':'CON1-v2-offline-regrade',**command})
    f.write(f.DATA/'cost-ledger.json',{'version':'closed-study','events':ledger,'actual_provider_usd':None,
        'aws_usd':0,'unknown':['interrupted attempt complete usage','actual Copilot billing','HTTP retries','energy','authoring/review and some setup CPU'],
        'catalog_estimates_are_billing':False})
    verification=verify();f.write(f.DATA/'verification.json',verification)
    lines=['# Finished capability-frontier calibration','',
        '**Selection result: not accepted — no task met the frozen solve-rate separation target.** '
        'The operator closed this study on 2026-12-03. Completion of this work item does not imply execution of every planned cell.',
        '', '| Task | Luna original → current | Sol original → current | Interpretation |',
        '| --- | --- | --- | --- |',
        '| JVM1 | 2/3 → 2/3 | 3/3 → 3/3 | Luna r3 mishandles a double-slot constant. |',
        '| CON1 | 1/3 → 3/3 | 0/3 → 3/3 | Original checker rejected five contract-permitted eager refunds. |',
        '| JML1 | 1/1 | Original r1 interrupted; separate baseline passes | Four planned cells never started. |',
        '', '## Grader adjudication','',
        'CON1-v2 keeps the original task contract and accepts both legal refund timings. It passes the deferred '
        'reference and an independent eager-refund implementation, while eight isolated faults fail their mapped '
        'contract assertions. All six exact saved candidates pass the versioned offline regrade. This is bounded '
        'concurrency-test evidence, not universal proof. Original verdicts, checker bytes and sealed runs remain intact.',
        '', '## Counts and interruption','',
        'There were 14 matrix attempts: 13 independently graded terminal candidates and one incomplete controller '
        'record. A separately accepted Sol/OpenJML rerun makes 15 physical solver attempts. Four JML1 cells were '
        'unstarted and no judge assessments ran. The raw running receipt is retained; a hash-linked terminal '
        'annotation makes its effective state interrupted. Native success is not a missing independent grade.',
        '', '## Descriptive effort and cost','']
    e=value['jml_effort']
    lines+=['One successful JML1 run per model: Luna used %.3f CLI seconds and 40 steps; Sol used %.3f CLI seconds '
        'and 8 steps. The CLI ratio is %.2f×; the end-to-end ratio is %.2f× (%.3f versus %.3f seconds). '
        'Sol’s catalog cost estimate is %.2f× Luna’s, despite less elapsed work. These are small-sample '
        'observations with different caching, not general model effects or actual Copilot billing.' %
        (e['luna_cli_seconds'],e['sol_cli_seconds'],e['cli_ratio_luna_to_sol'],e['total_ratio_luna_to_sol'],e['luna_total_seconds'],e['sol_total_seconds'],e['catalog_ratio_sol_to_luna']),
        '', '## Lessons and next direction','',
        '- The frozen 10–14/20 band was an initial guess. It remains in the historical protocol; future usefulness thresholds require measured baselines.',
        '- Pilot judge totals saturated at 18–20, but Opus identified the missing JavaTimeTest package support. Judge/mechanical disagreements are useful audit signals.',
        '- Qualification must use genuinely diverse valid designs and map failure assertions to the task contract before citing model failure rates.',
        '- Retained CLI text is a qualified capture source; sanitized export markers are not experience.',
        '- No controlled memory/learning-treatment benefit has been established. The next direction is the working daily memory tool, with effort/cost strata as research inputs.',
        '', '[Machine summary](data/summary.json), [cost records](data/cost-ledger.json), [closed-study verification](data/verification.json), '
        '[Sol baseline](sol-openjml-baseline.md), [grader audit](../concurrency-grader-audit/README.md).']
    (f.HERE/'report.md').write_text('\n'.join(lines)+'\n')
    return verification


if __name__=='__main__':print(json.dumps(report(),indent=2))
