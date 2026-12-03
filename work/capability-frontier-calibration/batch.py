"""Deterministic task-major order; no repeated/failed cell is silently replaced."""
import argparse
import subprocess
import sys

from frontier import HERE,DATA,FILES,SOLVERS,JUDGES,evidence,load


def batch(mode='all'):
    evidence.require(not (DATA/'closure.json').exists(),'calibration is closed; do not generate packets or resume this batch')
    review=HERE/'preflight-review.md'
    evidence.require(review.exists(),'independent pre-solver review required')
    evidence.require((DATA/'preflight-approval.json').exists() and load(DATA/'preflight-approval.json')['approved'],
                     'independent pre-solver findings not closed')
    if mode in ['solvers','all']:
        for task_index,task in enumerate(FILES):
            if task not in load(DATA/'controls.json')['qualified_tasks']:continue
            for replicate in [1,2,3]:
                models=SOLVERS if (task_index+replicate)%2 else list(reversed(SOLVERS))
                for model in models:
                    existing=[load(p) for p in (DATA/'runs').glob('*/outcome.json')]
                    if any((v['task'],v['model'],v['replicate'])==(task,model,replicate) for v in existing):continue
                    subprocess.run([sys.executable,str(HERE/'calibrate.py'),'solve','--task',task,'--model',model,
                                    '--replicate',str(replicate)],check=True)
    if mode in ['judges','all']:
        from scoring import packet
        paths=sorted((DATA/'runs').glob('*/outcome.json'))
        for p in paths:
            if load(p)['status']=='finished':packet(p.parent.name)
        mapping={p['episode_id']:p for p in load(DATA/'judging/assignment-map.json')['packets']}
        for index,path in enumerate(paths):
            if load(path)['status']!='finished':continue
            for model in JUDGES[index%3:]+JUDGES[:index%3]:
                folder=DATA/'judging/results'/mapping[path.parent.name]['packet_id']/model.split('/',1)[1].replace('#','-')
                if (folder/'outcome.json').exists():continue
                subprocess.run([sys.executable,str(HERE/'calibrate.py'),'judge','--episode',path.parent.name,'--model',model],check=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--mode',choices=['all','solvers','judges'],default='all')
    batch(p.parse_args().mode)
