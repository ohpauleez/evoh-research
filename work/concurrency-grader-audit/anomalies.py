"""Deterministic grader-review triggers. None changes a mechanical outcome automatically."""
from collections import Counter


def detect(rows,ordered_models=(),disagreements=()):
    result=[]
    failures=Counter((r['task'],r['assertion']) for r in rows if r.get('assertion'))
    for (task,assertion),count in sorted(failures.items()):
        if count>=2:result.append({'kind':'clustered-assertion','task':task,'assertion':assertion,'count':count,'action':'adjudicate contract mapping'})
    if len(ordered_models)==2:
        weaker,stronger=ordered_models
        for task in sorted({r['task'] for r in rows}):
            a=[r for r in rows if r['task']==task and r['model']==weaker]
            b=[r for r in rows if r['task']==task and r['model']==stronger]
            if a and b and sum(r['verdict']=='complete' for r in b)/len(b)<sum(r['verdict']=='complete' for r in a)/len(a):
                result.append({'kind':'configured-rate-reversal','task':task,'action':'review oracle and uncertainty; no presumed model ordering theorem'})
    for record in disagreements:
        result.append({'kind':'judge-mechanical-disagreement','evidence':record,'action':'inspect cited observations, not score majority'})
    return result
