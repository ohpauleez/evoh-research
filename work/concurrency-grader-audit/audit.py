"""Offline, additive CON1-v2 qualification/regrade and review reconciliation."""
import argparse
import datetime
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import uuid

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT/'work/capability-frontier-calibration'))
import frontier as f

DATA=HERE/'data'
CHECKER=HERE/'graders/CON1-v2'
PRIVATE=Path('/tmp/opencode/concurrency-grader-audit')


def initialize():
    DATA.mkdir(exist_ok=True);PRIVATE.mkdir(parents=True,exist_ok=True)
    target=DATA/'input-manifest.json'
    if target.exists():return f.load(target)
    (HERE/'inputs').mkdir(exist_ok=True)
    shutil.copyfile(ROOT/'calibration-review.md',HERE/'inputs/calibration-review.md')
    probe=Path('/tmp/opencode/con1-review-analysis-l3_ask1v')
    for path in probe.rglob('*'):
        if path.is_file() and 'out' not in path.relative_to(probe).parts:
            destination=DATA/'review-probe'/path.relative_to(probe)
            destination.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path,destination)
    protected=[f.HERE/p for p in ['tasks','reference','graders','data/runs','data/baseline-reruns','data/controls',
        'protocol.json','data/manifest.json','data/toolchain.json','data/preflight-approval.json']]
    protected+=[ROOT/'work/pilot-runtime-qualification/data']
    value={'created':f.now(),'review_sha256':f.evidence.sha(HERE/'inputs/calibration-review.md'),
        'protected':{str(p.relative_to(ROOT)):f.evidence.sha(p) for p in protected},
        'paid_model_calls':0,'scope':'historical byte identities; docs/shared implementation may be updated without rewriting evidence'}
    f.write(target,value);return value


def historical_integrity():
    for path,digest in f.load(DATA/'input-manifest.json')['protected'].items():
        f.evidence.require(f.evidence.sha(ROOT/path)==digest,'historical evidence changed: '+path)


def execute(source,output,scenario=None,checker=CHECKER):
    output.mkdir(parents=True,exist_ok=False)
    work=Path(tempfile.mkdtemp(prefix='actor-',dir=PRIVATE))
    shutil.copyfile(source,work/'AsyncPermits.java')
    candidate_sha=f.evidence.sha(source)
    shutil.copyfile(source,output/'AsyncPermits.java')
    compiled=f.command(work,'CON1',['/bin/bash','-c','mkdir -p out && /opt/jdk/bin/javac -d out AsyncPermits.java /grader/Check.java'],
        output/'compile.txt',timeout=30,grader=checker)
    commands=[compiled];assertion=None
    verdict='compile_failure'
    if compiled['exit_code']==0:
        argv=['/opt/jdk/bin/java','-ea','-Xverify:all','-cp','out','Check']+([scenario] if scenario else [])
        behavior=f.command(work,'CON1',argv,output/'behavior.txt',timeout=45)
        commands.append(behavior);text=(output/'behavior.txt').read_text()
        match=re.search(r'java.lang.AssertionError: (C\d+_[A-Z_]+|SCHEDULE)',text)
        assertion=match.group(1) if match else None
        verdict=('complete' if behavior['exit_code']==0 and re.search(r'CHECK_PASS cases=\d+',text) else
                 'semantic_failure' if behavior['exit_code']!=124 and assertion and assertion!='SCHEDULE' else 'harness_failure')
    result={'version':'CON1-v2' if checker==CHECKER else 'CON1-v1-diagnostic','source_sha256':candidate_sha,'checker_sha256':f.evidence.sha(checker/'Check.java'),
        'jdk_release_sha256':f.evidence.sha(f.runtime.JAVA/'release'),'scenario':scenario,'commands':commands,
        'verdict':verdict,'assertion':assertion,'paid_model_calls':0}
    f.write(output/'result.json',result);f.evidence.seal(output)
    return result


def fault(source,old,new):
    f.evidence.require(source.count(old)==1,'fault recipe no longer matches reference')
    return source.replace(old,new)


def control_sources():
    reference=(f.HERE/'reference/CON1/AsyncPermits.java').read_text()
    return {
        'leak':('handoff','C02_HANDOFF_PROGRESS',fault(reference,'synchronized (lock) { available++; }\n      }','/* refund omitted */\n      }')),
        'fifo':('fifo','C07_FIFO',fault(reference,'waiters.pollFirst()','waiters.pollLast()')),
        'factory-lock':('factory','C08_CALLBACK_LOCK',fault(reference,'CompletableFuture<Lease> future = factory.get();',
            'CompletableFuture<Lease> future; synchronized (lock) { future = factory.get(); }')),
        'completion-lock':('callbacks','C08_CALLBACK_LOCK',fault(reference,'if (!future.complete(lease)) {',
            'boolean ok; synchronized (lock) { ok = future.complete(lease); } if (!ok) {')),
        'exception-lock':('callbacks','C08_CALLBACK_LOCK',fault(reference,
            'for (CompletableFuture<Lease> future : rejected)\n      future.completeExceptionally(new IllegalStateException("closed"));',
            'synchronized (lock) { for (CompletableFuture<Lease> future : rejected)\n      future.completeExceptionally(new IllegalStateException("closed")); }')),
        'double-return':('shared','C11_IDEMPOTENT_RETURN',fault(reference,'if (!returned.compareAndSet(false, true)) return;','returned.set(true);')),
        'revoke':('reserved','C10_RESERVED_SURVIVES',fault(reference,'if (!future.complete(lease)) {',
            'boolean ok = future.complete(lease); if (closed && ok) lease.close(); if (!ok) {')),
        'closed-accept':('handoff','C06_CLOSED_REJECTS',fault(reference,'reject = closed;','reject = false;'))}


def late_grant_source():
    reference=(f.HERE/'reference/CON1/AsyncPermits.java').read_text()
    bad=fault(reference,'if (closed || available == 0) return;','if (available == 0) return;')
    return fault(bad,'closed = true; rejected = new ArrayList<>(waiters); waiters.clear();','closed = true; rejected = List.of();')


def qualify():
    initialize();historical_integrity();mutations=control_sources()
    batch=DATA/'qualification'/uuid.uuid4().hex[:8];batch.mkdir(parents=True)
    rows=[]
    positives={'deferred-reference':f.HERE/'reference/CON1/AsyncPermits.java','independent-eager':HERE/'controls/early-refund/AsyncPermits.java'}
    for name,path in positives.items():
        value=execute(path,batch/name)
        f.evidence.require(value['verdict']=='complete','valid design rejected: '+name)
        rows.append({'actor':name,'expected':'complete','scenario':None,'result':str((batch/name/'result.json').relative_to(ROOT))})
    for name,(scenario,expected,source) in mutations.items():
        inputs=batch/(name+'-input');inputs.mkdir();path=inputs/'AsyncPermits.java';path.write_text(source)
        value=execute(path,batch/name,scenario)
        f.evidence.require(value['verdict']=='semantic_failure' and value['assertion']==expected,'invalid fault control: '+name)
        rows.append({'actor':name,'expected':expected,'scenario':scenario,'result':str((batch/name/'result.json').relative_to(ROOT))})
    # A deliberately illegal queued grant after close must not be accepted as a pre-close grant.
    source=batch/'unwitnessed-input';source.mkdir();(source/'AsyncPermits.java').write_text(late_grant_source())
    value=execute(source/'AsyncPermits.java',batch/'unwitnessed','handoff')
    f.evidence.require(value['verdict']=='harness_failure' and 'UNRESOLVED_GRANT_ORDER' in (batch/'unwitnessed/behavior.txt').read_text(),'unwitnessed late grant accepted')
    # The original checker must reject a valid architectural alternative; v2 accepts it above.
    old=execute(positives['independent-eager'],batch/'old-checker-eager',checker=f.HERE/'graders/CON1')
    old_log=(batch/'old-checker-eager/behavior.txt').read_text()
    f.evidence.require('close resolves queued waiter' in old_log and old['verdict']!='complete','old false rejection not reproduced')
    f.write(DATA/'qualification.json',{'version':'CON1-v2','checker_sha256':f.evidence.sha(CHECKER/'Check.java'),
        'semantics_sha256':f.evidence.sha(HERE/'semantics.md'),
        'assertion_map_sha256':f.evidence.sha(HERE/'assertion-map.json'),'rows':rows,
        'unwitnessed_history':str((batch/'unwitnessed/result.json').relative_to(ROOT)),
        'original_checker_counterexample':str((batch/'old-checker-eager/result.json').relative_to(ROOT)),
        'pass':True,'paid_model_calls':0})
    print('QUALIFICATION_PASS',len(positives),'diverse correct designs;',len(mutations),'isolated faults',flush=True)


def regrade():
    historical_integrity();qualification=f.load(DATA/'qualification.json')
    f.evidence.require(qualification['pass'] and qualification['checker_sha256']==f.evidence.sha(CHECKER/'Check.java'),'v2 not qualified')
    rows=[];batch=DATA/'regrades'/uuid.uuid4().hex[:8]
    for path in sorted((f.DATA/'runs').glob('CON1-*/outcome.json')):
        run=f.load(path);f.evidence.verify_seal(path.parent)
        candidate=path.parent/'candidate'
        f.evidence.require(f.evidence.sha(candidate)==run['candidate']['sha256'],'original candidate bytes differ')
        output=batch/run['episode_id']
        if (output/'result.json').exists():
            f.evidence.verify_seal(output);result=f.load(output/'result.json')
        else:result=execute(candidate/'AsyncPermits.java',output)
        rows.append({'episode_id':run['episode_id'],'model':run['model'],'replicate':run['replicate'],
            'candidate_sha256':run['candidate']['sha256'],'source_sha256':result['source_sha256'],
            'original_result_sha256':f.evidence.sha(path.parent/'grading/result.json'),
            'original_checker_sha256':f.load(path.parent/'grading/result.json')['grader_sha256'],
            'original_verdict':run['verdict'],'current_verdict':result['verdict'],
            'regrade_result':str((output/'result.json').relative_to(ROOT)),
            'adjudication':'v1 incorrectly required deferred refund' if run['verdict']!=result['verdict'] else 'unchanged accepted candidate'})
    f.evidence.require(len(rows)==6,'expected six original CON1 candidates')
    f.write(DATA/'regrades.json',{'version':'CON1-v2','rows':rows,'qualification_sha256':f.evidence.sha(DATA/'qualification.json'),
        'checker_sha256':f.evidence.sha(CHECKER/'Check.java'),'paid_model_calls':0})
    print('REGRADE_COMPLETE',sum(r['current_verdict']=='complete' for r in rows),'of',len(rows),flush=True)


def verify_execution(path,source,checker,scenario):
    path=Path(path);f.evidence.verify_seal(path.parent);result=f.load(path)
    expected=f.digest_bytes(source)
    f.evidence.require(result['source_sha256']==expected==f.evidence.sha(path.parent/'AsyncPermits.java'),'actor source/recipe differs')
    f.evidence.require(result['checker_sha256']==f.evidence.sha(checker/'Check.java') and result['scenario']==scenario,'checker/scenario differs')
    commands=result['commands'];f.evidence.require(len(commands)==2 and commands[0]['exit_code']==0,'control did not compile and execute')
    for cmd in commands:
        log=ROOT/cmd['log']
        f.evidence.require(log.parent==path.parent and f.evidence.sha(log)==cmd['log_sha256'] and '--unshare-net' in cmd['argv'],'command/log/namespace binding differs')
    f.evidence.require(str(checker) in commands[0]['argv'] and commands[0]['argv'][-2:]==['-c','mkdir -p out && /opt/jdk/bin/javac -d out AsyncPermits.java /grader/Check.java'],'compiler/checker invocation differs')
    argv=commands[1]['argv'];index=argv.index('/opt/jdk/bin/java')
    f.evidence.require(argv[index:]==['/opt/jdk/bin/java','-ea','-Xverify:all','-cp','out','Check']+([scenario] if scenario else []),'behavior invocation differs')
    text=(path.parent/'behavior.txt').read_text();match=re.search(r'java.lang.AssertionError: (C\d+_[A-Z_]+|SCHEDULE)',text)
    assertion=match.group(1) if match else None
    observed=('complete' if commands[1]['exit_code']==0 and re.search(r'CHECK_PASS cases=\d+',text) else
        'semantic_failure' if commands[1]['exit_code']!=124 and assertion and assertion!='SCHEDULE' else 'harness_failure')
    f.evidence.require(result['verdict']==observed and result['assertion']==assertion,'verdict not derived from captured diagnostic')
    return result


def verify(full=False):
    historical_integrity();q=f.load(DATA/'qualification.json');mapping=f.load(HERE/'assertion-map.json')['assertions']
    f.evidence.require(q['checker_sha256']==f.evidence.sha(CHECKER/'Check.java') and q['assertion_map_sha256']==f.evidence.sha(HERE/'assertion-map.json')
        and q['semantics_sha256']==f.evidence.sha(HERE/'semantics.md'),'qualification identity changed')
    expected={name:(scenario,label,source.encode()) for name,(scenario,label,source) in control_sources().items()}
    expected.update({'deferred-reference':(None,'complete',(f.HERE/'reference/CON1/AsyncPermits.java').read_bytes()),
        'independent-eager':(None,'complete',(HERE/'controls/early-refund/AsyncPermits.java').read_bytes())})
    f.evidence.require(len(q['rows'])==len(expected) and {r['actor'] for r in q['rows']}==set(expected),'missing/duplicate qualification controls')
    for row in q['rows']:
        scenario,label,source=expected[row['actor']]
        f.evidence.require(row['scenario']==scenario and row['expected']==label,'control expectation changed')
        value=verify_execution(ROOT/row['result'],source,CHECKER,scenario)
        f.evidence.require(value['verdict']=='complete' if label=='complete' else value['verdict']=='semantic_failure' and value['assertion']==label and label in mapping,'fault/control outcome differs')
    old=verify_execution(ROOT/q['original_checker_counterexample'],expected['independent-eager'][2],f.HERE/'graders/CON1',None)
    f.evidence.require(old['verdict']!='complete' and 'close resolves queued waiter' in (ROOT/q['original_checker_counterexample']).with_name('behavior.txt').read_text(),'original counterexample differs')
    late=verify_execution(ROOT/q['unwitnessed_history'],late_grant_source().encode(),CHECKER,'handoff')
    f.evidence.require(late['verdict']=='harness_failure' and 'UNRESOLVED_GRANT_ORDER' in (ROOT/q['unwitnessed_history']).with_name('behavior.txt').read_text(),'unwitnessed history accepted')
    grades=f.load(DATA/'regrades.json');originals={p.parent.name:p.parent for p in (f.DATA/'runs').glob('CON1-*/outcome.json')}
    f.evidence.require(len(originals)==6 and len(grades['rows'])==6 and {r['episode_id'] for r in grades['rows']}==set(originals),'missing/duplicate regrade cells')
    f.evidence.require(grades['checker_sha256']==q['checker_sha256'] and grades['qualification_sha256']==f.evidence.sha(DATA/'qualification.json'),'regrade qualification changed')
    for row in grades['rows']:
        original=originals[row['episode_id']];out=f.load(original/'outcome.json')
        value=verify_execution(ROOT/row['regrade_result'],(original/'candidate/AsyncPermits.java').read_bytes(),CHECKER,None)
        f.evidence.require(row['candidate_sha256']==out['candidate']['sha256']==f.evidence.sha(original/'candidate')
            and row['source_sha256']==value['source_sha256'],'candidate identity changed')
        f.evidence.require(row['original_verdict']==out['verdict'] and row['current_verdict']==value['verdict']
            and row['model']==out['model'] and row['replicate']==out['replicate']
            and row['original_result_sha256']==f.evidence.sha(original/'grading/result.json')
            and row['original_checker_sha256']==f.load(original/'grading/result.json')['grader_sha256'],'original/current adjudication differs')
    result={'status':'pass','regrades':6,'qualification_controls':len(expected),'ordering_ambiguity_rejected':True,'historical_bytes_unchanged':True,'paid_model_calls':0}
    if full:
        controller=f.load(DATA/'controller-controls.json');root=ROOT/controller['root'];f.evidence.verify_seal(root)
        f.evidence.require(controller['pass'] and len(controller['controls'])==29 and len({r['id'] for r in controller['controls']})==29
            and controller['controller_sha256']==f.evidence.sha(ROOT/'work/support/episode_controller.py'),'controller controls stale/incomplete')
        for row in controller['controls']:
            f.evidence.require(row['pass'],'controller case failed')
            if row.get('outcome'):
                path=ROOT/row['outcome'];f.evidence.verify_seal(path.parent);cleanup=f.load(path.parent/'controller-cleanup.json')
                f.evidence.require(f.load(path)['status']=='failed' and not cleanup['live_owned_processes']
                    and (not cleanup['errors'] or row.get('expected_cleanup_error')),'controller terminal/cleanup evidence differs')
                f.evidence.require(all(not g['live_members_after'] for g in cleanup.get('owned_groups',[])),'owned process group remains live')
        from snapshots import SnapshotStore
        snapshots=f.load(DATA/'snapshot-controls.json');store=SnapshotStore(ROOT/snapshots['store'])
        sources=sorted((ROOT/'work/pilot-runtime-qualification/data/runs').glob('*/candidate'))+sorted((ROOT/'work/pilot-runtime-qualification/data/runs').glob('*/cli/checkpoints/*'))
        f.evidence.require(snapshots['pass'] and len(snapshots['records'])==len(sources)==32
            and {r['source'] for r in snapshots['records']}=={str(p.relative_to(ROOT)) for p in sources},'snapshot replay set incomplete')
        for row in snapshots['records']:
            restored=store.verify(row['snapshot_id'])
            f.evidence.require(restored['files']==row['files'] and restored['candidate_identity']==row['candidate_identity']==f.evidence.sha(ROOT/row['source']),'compact source replay differs')
        from closeout import verify as closed_verify
        result['closed_study']=closed_verify()
        f.evidence.require(len(f.load(DATA/'review-disposition.json')['items'])==19,'review dispositions incomplete')
        if (DATA/'archives/catalog.json').exists():
            from archive_history import verify as verify_archives
            result['verified_fixture_archives']=verify_archives()
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['initialize','qualify','regrade','verify']);a=p.parse_args()
    if a.action=='initialize':initialize()
    elif a.action=='qualify':qualify()
    elif a.action=='regrade':regrade()
    else:print(json.dumps(verify(full=True),indent=2))
