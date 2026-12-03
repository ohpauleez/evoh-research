"""Permanent counterexamples for audit verification completeness and semantic provenance."""
import copy
from pathlib import Path
import shutil
import tempfile
from unittest.mock import patch

import audit
from audit import f,DATA,CHECKER,PRIVATE


def main():
    audit.verify();original=f.load;checks=[]
    def reject(name,changes):
        def altered(path):
            value=original(path);function=changes.get(Path(path))
            return function(copy.deepcopy(value)) if function else value
        with patch.object(f,'load',altered):
            try:audit.verify()
            except (ValueError,KeyError,TypeError):checks.append({'id':name,'rejected':True})
            else:raise AssertionError('counterexample accepted: '+name)
    q=DATA/'qualification.json';r=DATA/'regrades.json'
    reject('zero-controls',{q:lambda v:{**v,'rows':[]}})
    reject('zero-regrades',{r:lambda v:{**v,'rows':[]}})
    reject('one-regrade-duplicated-six-times',{r:lambda v:{**v,'rows':[v['rows'][0]]*6}})
    reject('one-control-duplicated-ten-times',{q:lambda v:{**v,'rows':[v['rows'][0]]*10}})
    reject('wrong-qualified-checker',{q:lambda v:{**v,'checker_sha256':'0'*64}})
    reject('missing-old-checker-counterexample',{q:lambda v:{k:x for k,x in v.items() if k!='original_checker_counterexample'}})
    row=original(q)['rows'][0];path=f.ROOT/row['result']
    reject('forged-control-source',{path:lambda v:{**v,'source_sha256':'0'*64}})
    reject('forged-control-scenario',{path:lambda v:{**v,'scenario':'unexecuted'}})
    reject('unsupported-verdict-change',{r:lambda v:{**v,'rows':[{**v['rows'][0],'current_verdict':'semantic_failure'}]+v['rows'][1:]}})
    with tempfile.TemporaryDirectory(prefix='resealed-source-',dir=PRIVATE) as temp:
        clone=Path(temp)/'clone';shutil.copytree(path.parent,clone)
        (clone/'AsyncPermits.java').write_text('class AsyncPermits {}\n');f.evidence.seal(clone)
        try:audit.verify_execution(clone/'result.json',(f.HERE/'reference/CON1/AsyncPermits.java').read_bytes(),CHECKER,None)
        except ValueError:checks.append({'id':'resealed-altered-actor-source','rejected':True})
        else:raise AssertionError('altered source accepted')
    import batch as batch_module
    with tempfile.TemporaryDirectory(prefix='closed-batch-',dir=PRIVATE) as temp:
        root=Path(temp);f.write(root/'closure.json',{'status':'finished'})
        with patch.object(batch_module,'DATA',root):
            try:batch_module.batch('judges')
            except ValueError as error:assert 'closed' in str(error)
            else:raise AssertionError('closed batch resumed')
        assert not (root/'judging').exists();checks.append({'id':'closed-batch-blocked-before-packet-generation','rejected':True})
    f.write(DATA/'integrity-controls.json',{'controls':checks,'paid_experimental_calls':0,
        'scope':'in-memory metadata probes intentionally test semantics behind seals; physical resealed-source probe tests independent source identity'})
    print('AUDIT_INTEGRITY_CONTROLS_PASS',len(checks),flush=True)


if __name__=='__main__':main()
