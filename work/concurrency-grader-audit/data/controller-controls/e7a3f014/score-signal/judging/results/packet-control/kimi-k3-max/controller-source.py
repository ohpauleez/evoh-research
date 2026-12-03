"""Shared, bounded CLI observation and episode process ownership for unattended runs."""
import collections
import functools
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import provenance
from snapshots import SnapshotStore
from session_text import project_cli

ROOT=Path(__file__).resolve().parents[2]


class ControllerStop(BaseException):
    """Cross broad API Exception handlers to publish terminal interruption and cleanup."""


def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);provenance.write(path,value)


def terminate(process):
    if process is None:return
    if getattr(process,'controller_group_retired',False):
        if process.poll() is None:process.wait(timeout=5)
        return
    group=getattr(process,'controller_owned_pgid',None)
    if group:
        before=group_members(group)
        if before:
            try:os.killpg(group,signal.SIGTERM)
            except ProcessLookupError:pass
            deadline=time.monotonic()+5
            while group_members(group) and time.monotonic()<deadline:time.sleep(.02)
            if group_members(group):
                try:os.killpg(group,signal.SIGKILL)
                except ProcessLookupError:pass
                deadline=time.monotonic()+2
                while group_members(group) and time.monotonic()<deadline:time.sleep(.02)
        if process.poll() is None:process.wait(timeout=5)
        process.controller_group_cleanup={'pgid':group,'members_before':before,'live_members_after':group_members(group)}
        if process.controller_group_cleanup['live_members_after']:raise RuntimeError('owned process group remains live')
        process.controller_group_retired=True
        return
    if process.poll() is not None:return
    try:
        # Without explicit group ownership, signal only this child, never the caller's group.
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    except ProcessLookupError:pass


def group_members(group):
    """Live Linux group members; zombies are not running workloads and may be reaped by init."""
    result=[]
    for path in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields=path.read_text(errors='replace').rsplit(') ',1)[1].split()
            if int(fields[2])==group and fields[0] not in ['Z','X']:result.append(int(path.parent.name))
        except (FileNotFoundError,ProcessLookupError,PermissionError,IndexError):pass
    return result


class OwnedProcesses:
    """Own only Popen children created in this sequential scope; restore signal/process globals."""
    def __init__(self,timeout=3300,defer_restore=False):
        self.timeout=timeout;self.processes=[];self.receipt=None;self.defer_restore=defer_restore

    def __enter__(self):
        self.popen=subprocess.Popen
        self.handlers={s:signal.getsignal(s) for s in [signal.SIGTERM,signal.SIGINT,signal.SIGALRM]}
        self.previous_alarm=signal.getitimer(signal.ITIMER_REAL)
        owner=self
        class Tracked(self.popen):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs)
                if kwargs.get('start_new_session'):self.controller_owned_pgid=self.pid
                owner.processes.append(self)
        def stop(sig,frame):raise ControllerStop('episode controller received '+signal.Signals(sig).name)
        for sig in self.handlers:signal.signal(sig,stop)
        signal.setitimer(signal.ITIMER_REAL,self.timeout)
        subprocess.Popen=Tracked
        return self

    def __exit__(self,kind,error,tb):
        signal.setitimer(signal.ITIMER_REAL,0)
        for sig in self.handlers:signal.signal(sig,signal.SIG_IGN)
        subprocess.Popen=self.popen
        errors=[]
        for process in reversed(self.processes):
            try:terminate(process)
            except Exception as failure:errors.append(str(failure))
        self.receipt={'owned_processes':len(self.processes),'errors':errors,
            'live_owned_processes':[p.pid for p in self.processes if p.poll() is None],
            'owned_groups':[getattr(p,'controller_group_cleanup',{'pgid':p.controller_owned_pgid,'live_members_after':group_members(p.controller_owned_pgid)})
                for p in self.processes if getattr(p,'controller_owned_pgid',None)],
            'controller_source_sha256':provenance.sha(__file__),
            'dependencies':{name:provenance.sha(Path(__file__).with_name(name)) for name in ['snapshots.py','session_text.py']}}
        if not self.defer_restore:self.restore()
        if not error and (errors or self.receipt['live_owned_processes']):raise RuntimeError('episode cleanup failed')
        return False

    def restore(self):
        for sig,handler in self.handlers.items():signal.signal(sig,handler)
        if self.previous_alarm[0]:signal.setitimer(signal.ITIMER_REAL,*self.previous_alarm)


def episode_guard(roots,timeout=3300,writer=write):
    """Wrap whole setup/solve/capture/grade path, including exceptions before its inner try block."""
    def decorate(function):
        @functools.wraps(function)
        def guarded(*args,**kwargs):
            directories=[Path(p) for p in roots()]
            before={p for d in directories for p in d.rglob('outcome.json')}
            owner=OwnedProcesses(timeout,defer_restore=True);failure=None;result=None
            try:
                with owner:result=function(*args,**kwargs)
            except BaseException as error:
                failure=error
            finally:
                try:
                    created={p for d in directories for p in d.rglob('outcome.json')}-before
                    for path in created:
                        value=json.loads(path.read_text())
                        if failure and value.get('status')!='failed':
                            writer(path,{**value,'status':'failed','verdict':'infrastructure_failure',
                                'error_type':type(failure).__name__,'error':str(failure),
                                'controller_previous_status':value.get('status')})
                        writer(path.parent/'controller-cleanup.json',owner.receipt or {'errors':['controller setup failed'],'live_owned_processes':[]})
                        (path.parent/'controller-source.py').write_bytes(Path(__file__).read_bytes())
                        for name in ['snapshots.py','session_text.py']:
                            (path.parent/('controller-'+name)).write_bytes(Path(__file__).with_name(name).read_bytes())
                        provenance.seal(path.parent)
                finally:
                    if hasattr(owner,'handlers'):owner.restore()
            if failure:raise failure
            return result
        return guarded
    return decorate


def store_for(output):
    for parent in Path(output).parents:
        if parent.name=='data':return parent/'snapshot-store'
    return Path(output).parent/'snapshot-store'


def run_cli(service,prompt_file,session_id,output,timeout,model,message,writer=write,
            interval=5,idle_grace=5,root=ROOT):
    """Direct-file capture, native-success linger, bounded interaction handling and CAS checkpoints."""
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    command=service.prefix()+['/opt/opencode','run','--server',service.url,'--session',session_id,
        '--model',model,'--agent','build','--format','json']
    if prompt_file:command+=['--file',prompt_file,message]
    else:command+=[message]
    writer(output/'invocation.json',{'argv':command,'timeout_seconds':timeout,
        'credential_transport':'OPENCODE_PASSWORD environment, never archived','capture':'direct-file native CLI'})
    start=time.monotonic();epoch=time.time();counts=collections.Counter();snapshots=[]
    pending='';position=0;native=None;idle_since=None;reason='submitted';process=None
    next_check=start+interval;errors=[];last=None;store=SnapshotStore(store_for(output))
    base=store.capture(service.folder)['snapshot_id']
    prompts=[]
    if prompt_file and getattr(service,'inputs',None):
        actual=Path(service.inputs)/Path(prompt_file).name
        if actual.exists():prompts=[{'path':prompt_file,'sha256':provenance.sha(actual),'text':actual.read_text()}]
    try:
        with (output/'stdout.jsonl').open('w') as stdout,(output/'stderr.txt').open('w') as stderr:
            process=subprocess.Popen(command,env=service.client_env(),stdin=subprocess.DEVNULL,
                stdout=stdout,stderr=stderr,start_new_session=True)
            process.controller_owned_pgid=process.pid
            while True:
                with (output/'stdout.jsonl').open() as stream:
                    stream.seek(position);pending+=stream.read();position=stream.tell()
                lines=pending.split('\n');pending=lines.pop();completed=False
                for line in lines:
                    try:event=json.loads(line)
                    except json.JSONDecodeError:continue
                    if not isinstance(event,dict):continue
                    kind=event.get('type','unknown');counts[kind]+=1
                    completed |= kind=='tool_use'
                if completed:
                    try:
                        snapshot=store.capture(service.folder,base)
                        if snapshot['files']!=last:
                            record={'sequence':len(snapshots),'format':'canonical-delta-v1',**snapshot,
                                'store':str(store.path.relative_to(root)),'seconds':round(time.monotonic()-start,3),
                                'trigger':'completed native tool event'}
                            descriptor=output/'checkpoints'/f'{len(snapshots):04}.json'
                            writer(descriptor,record);record['path']=str(descriptor.relative_to(root))
                            snapshots.append(record);last=snapshot['files']
                    except Exception as error:errors.append('snapshot: '+str(error))
                if process.poll() is not None:break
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
                                writer(output/'interaction-block.json',{'route':suffix,'pending':value})
                                reason='interaction_blocked';break
                        except Exception as error:errors.append('interaction monitor: '+str(error))
                    if reason=='interaction_blocked':terminate(process);break
                    try:
                        value=service.api('/api/session/'+session_id,timeout=5)
                        native=value.get('data',value) if isinstance(value,dict) else value
                        writer(output/'native-state-last.json',native)
                        idle=native.get('time',{}).get('idle',0) if isinstance(native,dict) else 0
                        fresh=isinstance(native,dict) and native.get('outcome')=='succeeded' and idle>=epoch*1000
                        if counts['step_start'] and counts['text'] and fresh:
                            if idle_since is None:idle_since=time.monotonic()
                        else:idle_since=None
                    except Exception as error:errors.append('native completion monitor: '+str(error))
                    writer(output/'heartbeat.json',{'elapsed_seconds':round(elapsed,3),'pid':process.pid,
                        'event_types':dict(counts),'native_idle_observed':idle_since is not None})
                    next_check=time.monotonic()+interval
                if idle_since is not None and time.monotonic()-idle_since>=idle_grace:
                    reason='native_completed_cli_linger';terminate(process);break
                time.sleep(.05)
        counts=collections.Counter()
        for line in (output/'stdout.jsonl').read_text().splitlines():
            try:event=json.loads(line)
            except json.JSONDecodeError:continue
            if isinstance(event,dict):counts[event.get('type','unknown')]+=1
        result={'exit_code':process.returncode,'seconds':round(time.monotonic()-start,3),'stop_reason':reason,
            'event_types':dict(counts),'checkpoints':snapshots,'capture_errors':errors,
            'stdout':str((output/'stdout.jsonl').relative_to(root)),'native_completion':native,
            'started_epoch_ms':round(epoch*1000),'native_completion_seconds':None,
            'start_snapshot_id':base,'snapshot_store':str(store.path.relative_to(root)),
            'controller_source_sha256':provenance.sha(__file__)}
        if isinstance(native,dict) and native.get('outcome')=='succeeded' and native.get('time',{}).get('idle',0)>=epoch*1000:
            result['native_completion_seconds']=round(native['time']['idle']/1000-epoch,3)
        try:writer(output/'session-text.json',project_cli(output/'stdout.jsonl',prompts))
        except (ValueError,UnicodeError) as error:result['text_capture_error']=str(error)
        writer(output/'result.json',result)
        return result
    finally:terminate(process)
