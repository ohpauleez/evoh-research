"""Exercise the production pending-request watchdog against native API + inert CLI transport."""
import json
import threading
import time
import uuid

from common import DATA, PRIVATE, SOLVERS, evidence, load, write
from runtime import Service
from episodes import run_cli, session_create, unwrap


def controls():
    id_ = uuid.uuid4().hex[:8]
    root = PRIVATE/('controller-control-'+id_);root.mkdir(mode=0o700)
    work = root/'work';work.mkdir()
    out = DATA/'controller-controls'/id_;out.mkdir(parents=True)
    service = Service(work, root/'runtime', SOLVERS[0], out/'server')
    config = load(service.config)
    config['agents']['ask-probe'] = {'model':SOLVERS[0], 'mode':'primary', 'permissions':[
        {'action':'*','resource':'*','effect':'deny'},
        {'action':'qualification_probe','resource':'canary','effect':'ask'}]}
    service.config.write_text(json.dumps(config,indent=2)+'\n')
    response = {}
    try:
        service.initialize();sid = session_create(service)['id']
        def request():
            try: response['value'] = service.api('/api/session/'+sid+'/permission',method='post',
                data={'action':'qualification_probe','resources':['canary'],'agent':'ask-probe'},timeout=25)
            except Exception as error:response['error'] = str(error)
        thread=threading.Thread(target=request,daemon=True);thread.start()
        class InertTransport:
            folder=work
            url=service.url
            def prefix(self):return ['/usr/bin/python3','-c','import time; time.sleep(30)','--']
            def api(self,*args,**kwargs):return service.api(*args,**kwargs)
            def client_env(self):return service.client_env()
        result=run_cli(InertTransport(),None,sid,out/'controller',20,SOLVERS[0])
        evidence.require(result['stop_reason']=='interaction_blocked' and result['seconds']<20,
                         'pending request was not handled before wall exhaustion')
        pending=unwrap(service.api('/api/session/'+sid+'/permission'))
        for item in pending:
            service.api('/api/session/'+sid+'/permission/'+item['id']+'/reply',method='post',data={'decision':'reject'})
        thread.join(timeout=5)
        stats=unwrap(service.api('/api/experimental/session/stats?tools=summary'))
        evidence.require(stats['steps']==0 and stats['prompts']==0,'control accidentally generated a model prompt')
        summary={'status':'pass','controller':result,'native_permission_response':response,'stats':stats,
            'scope':'production watchdog with native queue and inert transport; not native CLI approval-default certification',
            'paid_model_prompts':0}
        write(out/'result.json',summary);write(DATA/'controller-controls.json',summary)
        print('PENDING_CONTROLLER_CONTROL_PASS',flush=True)
    finally:service.close()


if __name__=='__main__':controls()
