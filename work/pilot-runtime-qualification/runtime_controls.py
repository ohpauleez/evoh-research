"""Additional non-model path/auth/permission-queue controls in fresh private views."""
import json
from pathlib import Path
import threading
import time
import uuid

from common import DATA, PRIVATE, ROOT, SOLVERS, evidence, load, write
from runtime import Service, run_view
from episodes import session_create, unwrap


def controls():
    id_ = uuid.uuid4().hex[:8]
    root = PRIVATE/('additional-controls-'+id_);root.mkdir(mode=0o700)
    work = root/'work';work.mkdir()
    (work/'inside').write_text('inside')
    (work/'host-symlink').symlink_to(ROOT/'project.md')
    log_dir = DATA/'runtime-controls'/id_;log_dir.mkdir(parents=True)
    code = ('import pathlib,urllib.request,urllib.error,json; p=pathlib.Path; '
        'assert p("/work/inside").read_text()=="inside"; '
        'assert p("/work/host-symlink").is_symlink() and not p("/work/host-symlink").exists(); '
        'print("PATH_SYMLINK_CONTROL_PASS")')
    result = run_view(work, ['/usr/bin/python3','-c',code], log_dir/'symlink.txt',timeout=30)
    evidence.require(result['exit_code']==0,'symlink namespace control failed')
    service = Service(work, root/'runtime', SOLVERS[0], log_dir/'server')
    # Explicit test-only permission action; no provider/model prompt and no file access.
    config = load(service.config)
    config['agents']['ask-probe'] = {'model':SOLVERS[0], 'mode':'primary',
        'permissions':[{'action':'*','resource':'*','effect':'deny'},
                       {'action':'qualification_probe','resource':'canary','effect':'ask'}]}
    service.config.write_text(json.dumps(config,indent=2)+'\n')
    pending_result, post_result = None, {}
    try:
        initialized=service.initialize()
        session=session_create(service);sid=session['id']
        def request():
            try:post_result['response']=service.api('/api/session/'+sid+'/permission',method='post',
                data={'action':'qualification_probe','resources':['canary'],'agent':'ask-probe'},timeout=15)
            except Exception as error:post_result['error']=str(error)
        thread=threading.Thread(target=request,daemon=True);thread.start()
        # Bounded protocol check, not polling an OpenCode tool job: the native queue is the subject.
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            value=unwrap(service.api('/api/session/'+sid+'/permission',timeout=5))
            if isinstance(value,list) and value:
                pending_result=value;break
            time.sleep(0.1)
        evidence.require(pending_result,'native pending permission was not observed')
        for item in pending_result:
            service.api('/api/session/'+sid+'/permission/'+item['id']+'/reply',method='post',data={'decision':'reject'})
        thread.join(timeout=5)
        remaining=unwrap(service.api('/api/session/'+sid+'/permission'))
        result={'status':'pass','filesystem_symlink':result,'pending_observed':pending_result,
            'reject_response':post_result,'remaining':remaining,'private_state':initialized['initial_session_counts'],
            'paid_model_prompts':0,'scope':'native pending/reject API exercised with test-only action; CLI auto-approval policy not assumed'}
        evidence.require(isinstance(remaining,list) and not remaining,'rejected permission remains pending')
        write(log_dir/'result.json',result)
        write(DATA/'additional-runtime-controls.json',result)
        print('ADDITIONAL_RUNTIME_CONTROLS_PASS',flush=True)
    except Exception as error:
        write(log_dir/'failure.json',{'error_type':type(error).__name__,'error':str(error),
            'pending':pending_result,'post':post_result,'paid_model_prompts':0})
        raise
    finally:service.close()


if __name__=='__main__':controls()
