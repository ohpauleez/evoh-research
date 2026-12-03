"""Zero-provider controls of shared observation and actual frontier episode entry points."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from unittest.mock import patch

from audit import f,HERE,DATA,PRIVATE
from episode_controller import ControllerStop,OwnedProcesses,run_cli,terminate,episode_guard,group_members
from session_text import project_cli
from snapshots import SnapshotStore,inventory


def cli_script(linger=False,tool=False):
    events=[{'type':'step_start','timestamp':round(time.time()*1000)},
            {'type':'text','part':{'text':'retained assistant text'}}]
    if tool:events.insert(1,{'type':'tool_use','part':{'tool':'read','state':{'input':{'path':'x'},'output':'tool text','status':'completed'}}})
    return 'import json,time; '+ '; '.join('print('+repr(json.dumps(e))+',flush=True)' for e in events)+('; time.sleep(60)' if linger else '')


class Fake:
    url='http://127.0.0.1:1'
    secrets=set()
    def __init__(self,folder,*args,**kwargs):
        self.folder=Path(folder);self.inputs=kwargs.get('inputs');self.process=None
        self.mode='normal';self.phase='none';self.stop=None
    def prefix(self):return [sys.executable,'-u','-c',cli_script(self.mode!='normal',True),'--']
    def client_env(self):return {'PATH':'/usr/bin:/bin'}
    def initialize(self):
        self.process=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],start_new_session=True)
        if self.phase=='setup':self.trigger()
        return {'synthetic':True,'provider_calls':0}
    def trigger(self):
        if self.stop:signal.raise_signal(self.stop)
        raise RuntimeError('injected '+self.phase+' failure')
    def close(self):terminate(self.process)
    def api(self,path,**kwargs):
        if self.phase=='monitor':self.trigger()
        if self.mode=='api-failure':raise RuntimeError('injected API failure')
        if path.endswith('/permission'):return [{}] if self.mode=='permission' else []
        if path.endswith('/form'):return [{}] if self.mode=='form' else []
        return {'id':'ses_test','outcome':'succeeded','time':{'idle':round(time.time()*1000)}} if self.mode=='linger' else {'id':'ses_test','time':{}}


def main():
    PRIVATE.mkdir(exist_ok=True,parents=True)
    root=DATA/'controller-controls'/uuid.uuid4().hex[:8];root.mkdir(parents=True)
    results=[]
    for mode,expected in [('normal','submitted'),('linger','native_completed_cli_linger'),('wall','wall_cap'),
                          ('permission','interaction_blocked'),('form','interaction_blocked'),('api-failure','wall_cap')]:
        work=Path(tempfile.mkdtemp(prefix='controller-',dir=PRIVATE));(work/'x').write_text('snapshot')
        service=Fake(work);service.mode=mode
        with OwnedProcesses(10) as owner:
            value=run_cli(service,None,'ses_test',root/mode,.6,'github-copilot/gpt-6.1-sol#high','test',interval=.05,idle_grace=.05)
        assert value['stop_reason']==expected,(mode,value)
        assert not owner.receipt['errors'] and not owner.receipt['live_owned_processes']
        assert (root/mode/'session-text.json').exists()
        if mode=='api-failure':assert value['capture_errors']
        results.append({'id':mode,'pass':True,'result':str((root/mode/'result.json').relative_to(f.ROOT))})
    # Exercise the actual decorated solve function in all stages with inert transport and service.
    for phase in ['setup','monitor','capture','grading']:
        for stop in [signal.SIGTERM,signal.SIGINT,signal.SIGALRM,None]:
            if phase=='monitor' and stop is None:continue  # API failures are bounded/logged in the case above.
            case=root/(phase+'-'+(signal.Signals(stop).name if stop else 'exception'))
            case.mkdir();private=Path(tempfile.mkdtemp(prefix='entry-',dir=PRIVATE))
            for name in ['manifest.json','toolchain.json','protocol.json']:f.write(case/name,{})
            f.write(case/'controls.json',{'qualified_tasks':['CON1']})
            service_holder=[]
            def factory(*args,**kwargs):
                obj=Fake(*args,**kwargs);obj.phase=phase;obj.stop=stop
                obj.mode='linger' if phase=='monitor' else 'normal';service_holder.append(obj);return obj
            def capture(*args,**kwargs):
                if phase=='capture':service_holder[0].trigger()
                return {'synthetic':True}
            def grade(*args,**kwargs):
                if phase=='grading':
                    subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],start_new_session=True)
                    service_holder[0].trigger()
                return {'verdict':'complete'}
            def fast_cli(service,prompt,sid,output,timeout,model,message=None):
                return run_cli(service,prompt,sid,output,.8,model,message or 'test',interval=.05,idle_grace=.05)
            with patch.multiple(f,DATA=case,PRIVATE=private,allowance=lambda kind:None,freeze_inputs=lambda:{},
                Service=factory,session_create=lambda s:{'id':'ses_test','model':{'providerID':'github-copilot','id':'gpt-6.1-sol','variant':'high'}},
                capture_session=capture,grade=grade,run_cli=fast_cli):
                try:f.solve('CON1','github-copilot/gpt-6.1-sol#high',1)
                except (ControllerStop,RuntimeError):pass
                else:raise AssertionError('injected interruption not propagated')
            outcome_path=next((case/'runs').glob('*/outcome.json'));out=f.load(outcome_path)
            cleanup=f.load(outcome_path.parent/'controller-cleanup.json')
            f.evidence.verify_seal(outcome_path.parent)
            assert out['status']=='failed' and not cleanup['live_owned_processes'] and not cleanup['errors']
            results.append({'id':case.name,'pass':True,'outcome':str(outcome_path.relative_to(f.ROOT))})
    # Real retained text is accepted; sanitized projected exports are rejected.
    case=root/'pre-inner-try-copy-failure';case.mkdir()
    for name in ['manifest.json','toolchain.json','protocol.json']:f.write(case/name,{})
    f.write(case/'controls.json',{'qualified_tasks':['CON1']})
    def broken_copy(*args,**kwargs):raise RuntimeError('injected pre-inner-try setup failure')
    with patch.multiple(f,DATA=case,PRIVATE=Path(tempfile.mkdtemp(dir=PRIVATE)),allowance=lambda kind:None,freeze_inputs=lambda:{}),patch.object(f.shutil,'copytree',broken_copy):
        try:f.solve('CON1','github-copilot/gpt-6.1-sol#high',1)
        except RuntimeError:pass
        else:raise AssertionError('pre-inner-try setup failure disappeared')
    outpath=next((case/'runs').glob('*/outcome.json'))
    assert f.load(outpath)['status']=='failed';f.evidence.verify_seal(outpath.parent)
    results.append({'id':'pre-inner-try-copy-failure','pass':True,'outcome':str(outpath.relative_to(f.ROOT))})
    import episodes,judges,scoring,rerun_openjml
    assert all(hasattr(fn,'__wrapped__') for fn in [f.solve,episodes.solve,judges.judge,scoring.judge,rerun_openjml.run])
    assert f.run_cli is episodes.run_cli and episodes.shared_run_cli is run_cli
    results.append({'id':'all-solver-judge-rerun-entrypoints-share-lifecycle','pass':True})
    publication=root/'terminal-publication-signal';publication.mkdir()
    previous=signal.getsignal(signal.SIGTERM)
    def publication_writer(path,value):
        if Path(path).name=='outcome.json' and value.get('status')=='failed':signal.raise_signal(signal.SIGTERM)
        f.write(path,value)
    @episode_guard(lambda:[publication],writer=publication_writer)
    def fail_before_publication():
        f.write(publication/'one/outcome.json',{'status':'running'})
        raise RuntimeError('injected failure before terminal publication')
    try:fail_before_publication()
    except RuntimeError:pass
    assert f.load(publication/'one/outcome.json')['status']=='failed' and signal.getsignal(signal.SIGTERM)==previous
    f.evidence.verify_seal(publication/'one')
    results.append({'id':'terminal-publication-signal','pass':True})
    # Group leaders may exit before a TERM-resistant group member; ownership must outlive reaping.
    for exited in [False,True]:
        code=('import os,signal,time,ctypes; p=os.fork(); '
              '\nif p==0:\n ctypes.CDLL(None).prctl(15,b"term) child\\xff",0,0,0); signal.signal(signal.SIGTERM,signal.SIG_IGN); print(os.getpid(),flush=True); time.sleep(60)'
              '\nelse:\n '+('os._exit(0)' if exited else 'time.sleep(60)'))
        with OwnedProcesses(15) as owner:
            process=subprocess.Popen([sys.executable,'-u','-c',code],stdout=subprocess.PIPE,text=True,start_new_session=True)
            child=int(process.stdout.readline());group=process.pid
            if exited:process.wait(timeout=3)
        assert not group_members(group) and not owner.receipt['errors']
        assert all(not g['live_members_after'] for g in owner.receipt['owned_groups'])
        f.write(root/('group-exited' if exited else 'group-live')/'receipt.json',owner.receipt)
        results.append({'id':'resistant-group-exited-leader' if exited else 'resistant-group-live-leader','pass':True})
    # Exercise score/terminal publication through the actual decorated pilot judge.
    import verify as pilot_verify
    dimensions=f.load(f.ROOT/'work/pilot-runtime-qualification/tasks/judge-rubric.json')['dimensions']
    for mode in ['score-signal','cleanup-after-score']:
        case=root/mode;case.mkdir();packet=case/'packet.md';packet.write_text('inert packet')
        meta={'packet_id':'packet-control','packet_sha256':f.evidence.sha(packet),'rubric_sha256':'test-only'}
        score={'packet_id':meta['packet_id'],'scores':{n:1 for n in dimensions},'total':len(dimensions),
            'evidence':{n:'inert fixture' for n in dimensions},'uncertainty':'synthetic','summary':'synthetic'}
        class JudgeService(Fake):
            def prefix(self):
                events=[{'type':'step_start'},{'type':'text','part':{'text':json.dumps(score)}}]
                code='import json; '+ '; '.join('print('+repr(json.dumps(e))+',flush=True)' for e in events)
                return [sys.executable,'-u','-c',code,'--']
        original_writer=judges.write;original_exit=OwnedProcesses.__exit__
        def score_writer(path,value):
            original_writer(path,value)
            if Path(path).name=='score.json':signal.raise_signal(signal.SIGTERM)
        def failed_cleanup(owner,*args):
            original_exit(owner,*args);owner.receipt['errors'].append('injected cleanup failure after scoring')
            raise RuntimeError('injected cleanup failure after scoring')
        changes={'DATA':case,'PRIVATE':Path(tempfile.mkdtemp(dir=PRIVATE)),
            'assert_current_allowance':lambda kind:None,'make_packet':lambda episode:(meta,packet),
            'Service':JudgeService,'session_create':lambda s:{'id':'ses_test','model':{'providerID':'github-copilot','id':'kimi-k3','variant':'max'}},
            'capture_session':lambda *args:{'synthetic':True}}
        if mode=='score-signal':changes['write']=score_writer
        with patch.multiple(judges,**changes):
            with patch.object(OwnedProcesses,'__exit__',failed_cleanup if mode=='cleanup-after-score' else original_exit):
                try:judges.judge('synthetic','github-copilot/kimi-k3#max')
                except (ControllerStop,RuntimeError):pass
                else:raise AssertionError('judge publication fault did not propagate')
        outcome_path=next((case/'judging/results').glob('*/*/outcome.json'))
        value=pilot_verify.verify_judge(outcome_path.parent,meta)
        assert value['status']=='failed' and value['qualified_score'] is False and value['partial_score_sha256']
        assert 'score_path' not in value
        if mode=='cleanup-after-score':assert value['controller_previous_status']=='scored'
        f.write(case/'judging/assignment-map.json',{'packets':[meta]})
        with patch.object(judges,'DATA',case):
            recovered=judges.recover_scores()
        assert not recovered  # A partial valid answer is never a qualified recovered score.
        results.append({'id':mode,'pass':True,'outcome':str(outcome_path.relative_to(f.ROOT)),
                        'expected_cleanup_error':mode=='cleanup-after-score'})
    baseline=f.DATA/'baseline-reruns/JML1-sol-baseline-4b571af4'
    projection=project_cli(baseline/'cli/stdout.jsonl')
    assert projection['messages'] and 'providerState' not in json.dumps(projection)
    try:project_cli(baseline/'export.json')
    except (ValueError,json.JSONDecodeError):pass
    else:raise AssertionError('sanitized export accepted as transcript')
    marker=root/'marker-only.jsonl'
    marker.write_text(json.dumps({'type':'text','part':{'text':'[redacted:text:msg_test]'}})+'\n')
    try:project_cli(marker)
    except ValueError:pass
    else:raise AssertionError('marker-only assistant text accepted')
    f.write(root/'retained-text.json',projection)
    results.append({'id':'retained-cli-vs-sanitized-export','pass':True})
    f.evidence.seal(root)
    f.write(DATA/'controller-controls.json',{'pass':True,'controls':results,'paid_model_calls':0,
        'controller_sha256':f.evidence.sha(f.ROOT/'work/support/episode_controller.py'),
        'root':str(root.relative_to(f.ROOT))})
    print('SHARED_CONTROLLER_CONTROLS_PASS',len(results),'zero-provider cases',flush=True)


if __name__=='__main__':main()
