"""One explicitly authorized fresh Sol/JML1 baseline; preserve the interrupted matrix cell."""
import argparse
import collections
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

import frontier as f

OLD_ID = 'JML1-sol-r1-48167d45'
MODEL = 'github-copilot/gpt-6.1-sol#high'
BASELINES = f.DATA/'baseline-reruns'


class ControllerStop(BaseException):
    """Must cross inherited API-monitor Exception handlers and reach terminal publication."""


def terminate(process):
    if process is None or process.poll() is not None:
        return
    try:
        if os.getpgid(process.pid) == process.pid:
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.getpgid(process.pid) == process.pid:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait(timeout=5)
    except ProcessLookupError:
        pass


def cli_run(service, session_id, output, timeout=2700, interval=5, idle_grace=5):
    """Direct file capture avoids pipe-reader joins; native completion bounds CLI linger."""
    output.mkdir(parents=True, exist_ok=False)
    argv=service.prefix()+['/opt/opencode','run','--server',service.url,'--session',session_id,
        '--model',MODEL,'--agent','build','--format','json','--file','/inputs/task.md',
        'Complete the attached task using only the supplied workspace and tools.']
    f.write(output/'invocation.json',{'argv':argv,'timeout_seconds':timeout,
        'credential_transport':'OPENCODE_PASSWORD environment, never archived',
        'capture':'native stdout/stderr directly to files, no pipe-reader thread'})
    start=time.monotonic();epoch=time.time();counts=collections.Counter();checkpoint_rows=[]
    pending='';first_step=None;native=None;idle_since=None;reason='submitted';process=None
    next_check=start+interval;position=0;last_files=None;errors=[]
    try:
        with (output/'stdout.jsonl').open('w') as stdout, (output/'stderr.txt').open('w') as stderr:
            process=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,
                env=service.client_env(),start_new_session=True)
            while True:
                with (output/'stdout.jsonl').open() as stream:
                    stream.seek(position);chunk=stream.read();position=stream.tell()
                pending+=chunk
                lines=pending.split('\n');pending=lines.pop()
                completed_tool=False
                for line in lines:
                    try:event=json.loads(line)
                    except json.JSONDecodeError:continue
                    if not isinstance(event,dict):continue
                    kind=event.get('type','unknown');counts[kind]+=1
                    if kind=='step_start' and first_step is None:first_step=event.get('timestamp')
                    if kind=='tool_use':completed_tool=True
                if completed_tool:
                    before=f.inventory(service.folder)
                    if before!=last_files:
                        path=output/'checkpoints'/f'{len(checkpoint_rows):04}'
                        snapshot=f.export(service.folder,path)
                        after=f.inventory(service.folder)
                        if before==after==snapshot['files']:
                            checkpoint_rows.append({'sequence':len(checkpoint_rows),'files':before,
                                'path':str(path.relative_to(f.ROOT)),'candidate_identity':snapshot['sha256'],
                                'seconds':round(time.monotonic()-start,3),'trigger':'completed native tool event'})
                            last_files=before
                        else:
                            errors.append('unstable source snapshot omitted: '+str(path.relative_to(f.ROOT)))
                if process.poll() is not None:
                    break
                elapsed=time.monotonic()-start
                if elapsed>=timeout:
                    reason='wall_cap'
                    try:service.api('/api/session/'+session_id+'/interrupt',method='post',timeout=5)
                    except Exception as error:errors.append('interrupt: '+str(error))
                    terminate(process);break
                if time.monotonic()>=next_check:
                    for suffix in ['/permission','/form']:
                        try:
                            value=service.api('/api/session/'+session_id+suffix,timeout=5)
                            value=value.get('data',value) if isinstance(value,dict) else value
                            if isinstance(value,list) and value:
                                f.write(output/'interaction-block.json',{'route':suffix,'pending':value})
                                reason='interaction_blocked';break
                        except Exception as error:errors.append('interaction monitor: '+str(error))
                    if reason=='interaction_blocked':
                        terminate(process);break
                    try:
                        value=service.api('/api/session/'+session_id,timeout=5)
                        native=value.get('data',value) if isinstance(value,dict) else value
                        f.write(output/'native-state-last.json',native)
                        idle=native.get('time',{}).get('idle',0) if isinstance(native,dict) else 0
                        if counts['step_start'] and counts['text'] and native.get('outcome')=='succeeded' and idle>=epoch*1000:
                            if idle_since is None:idle_since=time.monotonic()
                        else:idle_since=None
                    except Exception as error:errors.append('native completion monitor: '+str(error))
                    next_check=time.monotonic()+interval
                    f.write(output/'heartbeat.json',{'elapsed_seconds':round(elapsed,3),'pid':process.pid,
                        'event_types':dict(counts),'native_idle_observed':idle_since is not None})
                if idle_since is not None and time.monotonic()-idle_since>=idle_grace:
                    reason='native_completed_cli_linger';terminate(process);break
                time.sleep(0.1)
        # Count any final complete lines written between the last read and process exit.
        all_events=collections.Counter()
        for line in (output/'stdout.jsonl').read_text().splitlines():
            try:event=json.loads(line)
            except json.JSONDecodeError:continue
            if isinstance(event,dict):all_events[event.get('type','unknown')]+=1
        result={'exit_code':process.returncode,'seconds':round(time.monotonic()-start,3),
            'stop_reason':reason,'event_types':dict(all_events),'checkpoints':checkpoint_rows,
            'capture_errors':errors,'stdout':str((output/'stdout.jsonl').relative_to(f.ROOT)),
            'native_completion':native,'started_epoch_ms':round(epoch*1000),
            'native_completion_seconds':round(native['time']['idle']/1000-epoch,3)
                if isinstance(native,dict) and native.get('outcome')=='succeeded' and native.get('time',{}).get('idle') else None}
        f.write(output/'result.json',result)
        return result
    finally:
        terminate(process)


def prior_receipt():
    folder=f.DATA/'runs'/OLD_ID;value=f.load(folder/'outcome.json')
    f.evidence.require(value['status']=='running' and value['task']=='JML1' and value['model']==MODEL,
                       'old cell no longer matches the explicitly authorized interrupted attempt')
    processes=subprocess.run(['ps','-eo','pid,comm,args'],capture_output=True,text=True,check=True)
    active=[]
    for line in processes.stdout.splitlines()[1:]:
        parts=line.strip().split(None,2)
        if len(parts)==3 and parts[1] in ['bwrap','time','opencode','opencode.exe'] and OLD_ID in parts[2]:
            active.append(int(parts[0]))
    f.evidence.require(not active,'old sandbox still has active processes; do not overlap baseline attempts')
    receipt={'episode_id':OLD_ID,'recorded_status':value['status'],'outcome_sha256':f.evidence.sha(folder/'outcome.json'),
        'published_files':f.inventory(folder),'published_tree_sha256':f.evidence.sha(folder),
        'adjudication':'interrupted/incomplete controller record, not a recorded task/proof failure',
        'original_files_modified':False,'discovered_at':f.now()}
    db=f.PRIVATE/OLD_ID/'runtime/state/data/opencode/opencode.db'
    if db.exists():
        sid=f.load(folder/'session-start.json')['id']
        connection=sqlite3.connect('file:'+str(db)+'?mode=ro',uri=True)
        try:
            row=connection.execute('select time_idle,idle_outcome,model from session_v2 where id=?',(sid,)).fetchone()
            if row:receipt['native_session']={'session_id':sid,'time_idle':row[0],'outcome':row[1],'model':json.loads(row[2])}
        finally:connection.close()
    return receipt


def run():
    f.allowance('solver');f.freeze_inputs()
    attempts=list(BASELINES.glob('*/outcome.json'))
    f.evidence.require(not attempts,'this single-rerun authorization already has an attempt')
    total=len(list((f.DATA/'runs').glob('*/outcome.json')))+len(attempts)
    f.evidence.require(total<f.load(f.HERE/'protocol.json')['solver_limit'],'original cumulative solver allowance exhausted')
    original=prior_receipt()
    episode='JML1-sol-baseline-'+uuid.uuid4().hex[:8]
    folder=BASELINES/episode;folder.mkdir(parents=True)
    private=f.PRIVATE/episode;private.mkdir(mode=0o700)
    base={'episode_id':episode,'task':'JML1','model':MODEL,'replicate':1,'started':f.now(),
        'role':'fresh single-cell baseline rerun','retry_of':OLD_ID,'original_matrix_cell_replaced':False,
        'authorization':'User: Rerun the Sol OpenJML work such that a clean baseline can be recorded.',
        'cumulative_solver_attempt_number':total+1}
    f.write(folder/'outcome.json',{**base,'status':'running','phase':'setup'})
    f.write(folder/'prior-attempt.json',original)
    service=None;registered=[];popen=subprocess.Popen;success=False
    handlers={sig:signal.getsignal(sig) for sig in [signal.SIGTERM,signal.SIGINT,signal.SIGALRM]}
    class TrackedPopen(popen):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs);registered.append(self)
    def interrupted(sig,frame):raise ControllerStop('baseline controller received '+signal.Signals(sig).name)
    try:
        for sig in handlers:signal.signal(sig,interrupted)
        signal.alarm(3300)
        subprocess.Popen=TrackedPopen
        work=private/'work';f.shutil.copytree(f.HERE/'tasks/JML1',work)
        f.evidence.require(f.inventory(work)==f.load(f.DATA/'runs'/OLD_ID/'inputs.json')['start_files'],
                           'fresh baseline task bytes differ from interrupted start')
        inputs=private/'inputs';inputs.mkdir();f.shutil.copyfile(work/'task.md',inputs/'task.md')
        f.export(work,folder/'start')
        versions=f.DATA/'adapters';versions.mkdir(exist_ok=True)
        sources={**f.SOURCES,Path(__file__).resolve():Path(__file__).read_bytes()}
        for path,raw in sources.items():
            version=versions/(f.digest_bytes(raw)+'-'+path.name)
            if not version.exists():version.write_bytes(raw)
            f.evidence.require(f.evidence.sha(version)==f.digest_bytes(raw),'adapter source archive drift')
        f.write(folder/'inputs.json',{'task':'JML1','model':MODEL,'replicate':1,'start_files':f.inventory(work),
            'manifest_sha256':f.evidence.sha(f.DATA/'manifest.json'),'protocol_sha256':f.evidence.sha(f.HERE/'protocol.json'),
            'adapters':{str(p.relative_to(f.ROOT)):f.digest_bytes(raw) for p,raw in sources.items()},
            'toolchain_sha256':f.evidence.sha(f.DATA/'toolchain.json')})
        service=f.Service(work,private/'runtime',MODEL,folder/'logs',inputs=inputs,proof_tools=True)
        f.write(folder/'runtime.json',service.initialize())
        session=f.session_create(service);f.write(folder/'session-start.json',session)
        f.write(folder/'outcome.json',{**base,'status':'running','phase':'solver','session_id':session['id']})
        cli=cli_run(service,session['id'],folder/'cli')
        f.evidence.require(cli['event_types'].get('step_start',0)>0 and not cli['event_types'].get('error',0),
                           'CLI/provider did not produce a normal solver attempt')
        before=f.inventory(work);candidate=f.export(work,folder/'candidate')
        f.evidence.require(before==f.inventory(work)==candidate['files'],'unstable submitted source snapshot')
        f.write(folder/'candidate.json',candidate)
        capture=f.capture_session(service,session['id'],folder)
        service.close();f.sanitize_episode(folder,service.secrets);service=None
        f.write(folder/'outcome.json',{**base,'status':'running','phase':'offline-grading','session_id':session['id']})
        graded=f.grade('JML1',folder/'candidate',folder/'grading');f.evidence.seal(folder/'grading')
        value={**base,'status':'finished','finished':f.now(),'session_id':session['id'],
            'model_selection':session['model'],'candidate':candidate,'run':cli,'capture':capture,
            'verdict':graded['verdict'],'grading_result':'grading/result.json'}
        f.write(folder/'outcome.json',value);success=True
    except BaseException as error:
        f.write(folder/'outcome.json',{**base,'status':'failed','finished':f.now(),'verdict':'infrastructure_failure',
            'error_type':type(error).__name__,'error':str(error)})
        raise
    finally:
        signal.alarm(0)
        for sig in handlers:signal.signal(sig,signal.SIG_IGN)
        subprocess.Popen=popen
        cleanup_errors=[]
        if service:
            try:service.close();f.sanitize_episode(folder,service.secrets)
            except Exception as error:cleanup_errors.append(str(error))
        for process in reversed(registered):
            try:terminate(process)
            except Exception as error:cleanup_errors.append(str(error))
        f.write(folder/'cleanup.json',{'owned_processes':len(registered),'errors':cleanup_errors,
            'live_owned_processes':[p.pid for p in registered if p.poll() is None]})
        f.evidence.seal(folder)
        for sig,handler in handlers.items():signal.signal(sig,handler)
    if success:
        verify(folder)
        summary(folder)
        print('BASELINE_RECORDED',episode,f.load(folder/'outcome.json')['verdict'],flush=True)
    return folder


def verify(folder):
    from assessment import verify_run
    out=verify_run(folder)
    f.evidence.require(out['role']=='fresh single-cell baseline rerun' and out['retry_of']==OLD_ID,'baseline attempt lineage differs')
    old=f.load(folder/'prior-attempt.json')
    f.evidence.require(f.evidence.sha(f.DATA/'runs'/OLD_ID)==old['published_tree_sha256'],'interrupted evidence was modified')
    clean=f.load(folder/'cleanup.json')
    f.evidence.require(not clean['errors'] and not clean['live_owned_processes'],'baseline left owned processes or cleanup failures')
    run=out['run']
    if run['stop_reason']=='native_completed_cli_linger':
        native=run['native_completion']
        f.evidence.require(native['outcome']=='succeeded' and native['time']['idle']>=run['started_epoch_ms'],
                           'CLI linger was accepted without fresh native success')
    return out


def summary(folder):
    out=verify(folder);grade=f.load(folder/'grading/result.json')
    stats=f.load(folder/'stats.json').get('data',{}) if (folder/'stats.json').exists() else None
    result={'episode_id':out['episode_id'],'task':'JML1','model':MODEL,'status':out['status'],'verdict':out['verdict'],
        'retry_of':OLD_ID,'candidate_sha256':out['candidate']['sha256'],'task_cli_seconds':out['run']['seconds'],
        'stop_reason':out['run']['stop_reason'],'native_completion_seconds':out['run']['native_completion_seconds'],
        'cli_event_counts':out['run']['event_types'],'native_private_stats':stats,
        'grade_commands':grade['commands'],'provider_usd':None,'energy_joules':None,'http_requests':None,
        'scope':'one fresh Sol/high baseline under the frozen task/envelope; original matrix cell and incomplete attempt retained',
        'verified':True,'judgments':0}
    f.write(BASELINES/'latest.json',result)
    lines=['# Fresh Sol/OpenJML baseline','',
        '- Episode: `'+out['episode_id']+'`','- Model: `'+MODEL+'`','- Mechanical result: **'+out['verdict']+'**',
        '- CLI wall seconds: '+str(out['run']['seconds']),'- Stop reason: `'+out['run']['stop_reason']+'`',
        '- Original interrupted attempt: `'+OLD_ID+'`, retained byte-for-byte; not a recorded proof failure.',
        '- Fresh session/database/workspace, identical task bytes, fixed contracts, same45-minute/256-step guard.',
        '- Native CLI output is written directly to disk. A successful native idle state bounds CLI transport linger; '
        'SIGTERM/SIGINT and an outer watchdog record failure and clean up owned processes.',
        '', '## Independent mechanical evaluation','']
    for cmd in grade['commands']:
        lines.append('- ['+Path(cmd['log']).name+']('+str((f.ROOT/cmd['log']).relative_to(f.HERE))+'): exit '+str(cmd['exit_code'])+', '+str(cmd['seconds'])+' seconds.')
    lines+=['','[Machine baseline record](data/baseline-reruns/latest.json). Full candidate, native trace, model/variant pins, '
        'private stats, proof logs and seals are retained with the episode. Actual Copilot billing, provider HTTP retries '
        'and energy are unmeasured. This is a single mechanical baseline; no judge scores are attached.']
    (f.HERE/'sol-openjml-baseline.md').write_text('\n'.join(lines)+'\n')
    return result


def controls():
    """Exercise the real capture loop against an inert lingering CLI; no provider/model calls."""
    f.PRIVATE.mkdir(exist_ok=True,parents=True)
    folder=f.DATA/'rerun-controller-controls'/uuid.uuid4().hex[:8];folder.mkdir(parents=True)
    work=Path(tempfile.mkdtemp(prefix='linger-control-',dir=f.PRIVATE))
    class Fake:
        url='http://127.0.0.1:1'
        folder=work
        def prefix(self):
            script='import json,time; print(json.dumps({"type":"step_start","timestamp":int(time.time()*1000)}),flush=True); print(json.dumps({"type":"text","part":{"text":"done"}}),flush=True); time.sleep(60)'
            return [sys.executable,'-u','-c',script,'--']
        def client_env(self):return os.environ.copy()
        def api(self,path,**kwargs):
            if path.endswith('/permission') or path.endswith('/form'):return []
            return {'id':'ses_test','outcome':'succeeded','time':{'idle':round(time.time()*1000)}}
    result=cli_run(Fake(),'ses_test',folder/'cli',timeout=10,interval=.1,idle_grace=.1)
    f.evidence.require(result['stop_reason']=='native_completed_cli_linger' and result['seconds']<10
        and result['event_types'].get('text')==1,'lingering CLI controller control failed')
    f.write(folder/'result.json',{'pass':True,'paid_model_calls':0,'result':result})
    global BASELINES
    baselines=BASELINES;service_class=f.Service;create=f.session_create
    signal_results=[]
    try:
        for stop_signal in [signal.SIGTERM,signal.SIGINT,signal.SIGALRM]:
            BASELINES=folder/signal.Signals(stop_signal).name/'attempts'
            class InterruptedService(Fake):
                secrets=set()
                def __init__(self,*args,**kwargs):
                    self.folder=Path(args[0]);self.sent=False
                def initialize(self):return {'synthetic_controller_control':True,'provider_calls':0}
                def close(self):pass
                def api(self,path,**kwargs):
                    if not self.sent:
                        self.sent=True;signal.raise_signal(stop_signal)
                    return super().api(path,**kwargs)
            f.Service=InterruptedService
            f.session_create=lambda service:{'id':'ses_test','model':{'providerID':'github-copilot','id':'gpt-6.1-sol','variant':'high'}}
            try:run()
            except ControllerStop:pass
            else:raise ValueError('controller stop was swallowed')
            outcome_path=next(BASELINES.glob('*/outcome.json'))
            outcome=f.load(outcome_path);cleanup=f.load(outcome_path.parent/'cleanup.json')
            f.evidence.verify_seal(outcome_path.parent)
            f.evidence.require(outcome['status']=='failed' and outcome['error_type']=='ControllerStop'
                and not cleanup['live_owned_processes'] and not cleanup['errors'],
                'signal did not publish terminal failure and clean up owned processes')
            signal_results.append({'signal':signal.Signals(stop_signal).name,'terminal_status':outcome['status'],
                'live_owned_processes':cleanup['live_owned_processes'],'paid_model_calls':0})
    finally:
        BASELINES=baselines;f.Service=service_class;f.session_create=create
    f.write(folder/'signal-controls.json',{'pass':True,'controls':signal_results,'paid_model_calls':0})
    print('BASELINE_CONTROLLER_CONTROL_PASS',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=['run','verify','controls'])
    parser.add_argument('--episode');args=parser.parse_args()
    if args.action=='controls':controls()
    elif args.action=='run':run()
    else:
        target=BASELINES/args.episode if args.episode else BASELINES/f.load(BASELINES/'latest.json')['episode_id']
        print(json.dumps(verify(target),indent=2))
