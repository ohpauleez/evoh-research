"""Single-cell baseline adapter using the shared episode lifecycle and CLI controller."""
import argparse
import json
from pathlib import Path
import sqlite3
import uuid

import frontier as f
from episode_controller import ControllerStop, episode_guard, run_cli as shared_run_cli, terminate

OLD_ID='JML1-sol-r1-48167d45'
MODEL='github-copilot/gpt-6.1-sol#high'
BASELINES=f.DATA/'baseline-reruns'


def cli_run(service,session_id,output,timeout=2700,interval=5,idle_grace=5):
    return shared_run_cli(service,'/inputs/task.md',session_id,Path(output),timeout,MODEL,
        'Complete the attached task using only the supplied workspace and tools.',
        writer=f.write,interval=interval,idle_grace=idle_grace,root=f.ROOT)


def prior_receipt():
    folder=f.DATA/'runs'/OLD_ID;value=f.load(folder/'outcome.json')
    f.evidence.require(value['status']=='running' and value['task']=='JML1' and value['model']==MODEL,'original interrupted cell changed')
    receipt={'episode_id':OLD_ID,'recorded_status':value['status'],'outcome_sha256':f.evidence.sha(folder/'outcome.json'),
        'published_files':f.inventory(folder),'published_tree_sha256':f.evidence.sha(folder),
        'adjudication':'interrupted/incomplete controller record, not a recorded task/proof failure',
        'original_files_modified':False,'discovered_at':f.now()}
    db=f.PRIVATE/OLD_ID/'runtime/state/data/opencode/opencode.db'
    if db.exists():
        sid=f.load(folder/'session-start.json')['id'];connection=sqlite3.connect('file:'+str(db)+'?mode=ro',uri=True)
        try:
            row=connection.execute('select time_idle,idle_outcome,model from session_v2 where id=?',(sid,)).fetchone()
            if row:receipt['native_session']={'session_id':sid,'time_idle':row[0],'outcome':row[1],'model':json.loads(row[2])}
        finally:connection.close()
    return receipt


@episode_guard(lambda:[BASELINES],writer=f.write)
def run():
    f.allowance('solver');f.freeze_inputs()
    f.evidence.require(not list(BASELINES.glob('*/outcome.json')),'single-rerun authorization already consumed')
    total=len(list((f.DATA/'runs').glob('*/outcome.json')))
    f.evidence.require(total<f.load(f.HERE/'protocol.json')['solver_limit'],'cumulative allowance exhausted')
    original=prior_receipt();episode='JML1-sol-baseline-'+uuid.uuid4().hex[:8]
    folder=BASELINES/episode;folder.mkdir(parents=True)
    base={'episode_id':episode,'task':'JML1','model':MODEL,'replicate':1,'started':f.now(),
        'role':'fresh single-cell baseline rerun','retry_of':OLD_ID,'original_matrix_cell_replaced':False,
        'cumulative_solver_attempt_number':total+1}
    f.write(folder/'outcome.json',{**base,'status':'running','phase':'setup'})
    f.write(folder/'prior-attempt.json',original);service=None
    try:
        private=f.PRIVATE/episode;private.mkdir(mode=0o700)
        work=private/'work';f.shutil.copytree(f.HERE/'tasks/JML1',work)
        f.evidence.require(f.inventory(work)==f.load(f.DATA/'runs'/OLD_ID/'inputs.json')['start_files'],'task start differs')
        inputs=private/'inputs';inputs.mkdir();f.shutil.copyfile(work/'task.md',inputs/'task.md');f.export(work,folder/'start')
        versions=f.DATA/'adapters';versions.mkdir(exist_ok=True)
        sources={**f.SOURCES,Path(__file__).resolve():Path(__file__).read_bytes()}
        for path,raw in sources.items():
            version=versions/(f.digest_bytes(raw)+'-'+path.name)
            if not version.exists():version.write_bytes(raw)
        f.write(folder/'inputs.json',{'task':'JML1','model':MODEL,'replicate':1,'start_files':f.inventory(work),
            'manifest_sha256':f.evidence.sha(f.DATA/'manifest.json'),'protocol_sha256':f.evidence.sha(f.HERE/'protocol.json'),
            'adapters':{str(p.relative_to(f.ROOT)):f.digest_bytes(raw) for p,raw in sources.items()},
            'toolchain_sha256':f.evidence.sha(f.DATA/'toolchain.json')})
        service=f.Service(work,private/'runtime',MODEL,folder/'logs',inputs=inputs,proof_tools=True)
        f.write(folder/'runtime.json',service.initialize());session=f.session_create(service)
        f.write(folder/'session-start.json',session);cli=cli_run(service,session['id'],folder/'cli')
        f.evidence.require(cli['event_types'].get('step_start') and not cli['event_types'].get('error'),'provider/CLI failure')
        candidate=f.export(work,folder/'candidate');f.write(folder/'candidate.json',candidate)
        capture=f.capture_session(service,session['id'],folder)
        service.close();f.sanitize_episode(folder,service.secrets);service=None
        graded=f.grade('JML1',folder/'candidate',folder/'grading');f.evidence.seal(folder/'grading')
        value={**base,'status':'finished','finished':f.now(),'session_id':session['id'],'model_selection':session['model'],
            'candidate':candidate,'run':cli,'capture':capture,'verdict':graded['verdict'],'grading_result':'grading/result.json'}
        f.write(folder/'outcome.json',value);return value
    except BaseException as error:
        f.write(folder/'outcome.json',{**base,'status':'failed','finished':f.now(),'verdict':'infrastructure_failure',
            'error_type':type(error).__name__,'error':str(error)})
        raise
    finally:
        if service:service.close();f.sanitize_episode(folder,service.secrets)


def verify(folder):
    from assessment import verify_run
    out=verify_run(folder)
    f.evidence.require(out['role']=='fresh single-cell baseline rerun' and out['retry_of']==OLD_ID,'baseline lineage differs')
    old=f.load(folder/'prior-attempt.json')
    f.evidence.require(f.evidence.sha(f.DATA/'runs'/OLD_ID)==old['published_tree_sha256'],'original evidence changed')
    path=folder/('controller-cleanup.json' if (folder/'controller-cleanup.json').exists() else 'cleanup.json')
    cleanup=f.load(path)
    f.evidence.require(not cleanup['errors'] and not cleanup['live_owned_processes'],'unclean episode processes')
    if out['run']['stop_reason']=='native_completed_cli_linger':
        native=out['run']['native_completion']
        f.evidence.require(native['outcome']=='succeeded' and native['time']['idle']>=out['run']['started_epoch_ms'],'unconfirmed linger')
    return out


def controls():
    """The common controller's zero-call suite covers this thin adapter too."""
    import subprocess,sys
    subprocess.run([sys.executable,str(f.ROOT/'work/concurrency-grader-audit/controller_checks.py')],check=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=['run','verify','controls'])
    parser.add_argument('--episode');args=parser.parse_args()
    if args.action=='run':print(json.dumps(run(),indent=2))
    elif args.action=='controls':controls()
    else:
        target=BASELINES/(args.episode or f.load(BASELINES/'latest.json')['episode_id'])
        print(json.dumps(verify(target),indent=2))
