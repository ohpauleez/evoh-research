"""Derive review dispositions, anomaly adjudication, resource records and final audit report."""
import json
from pathlib import Path
import re

import audit
from audit import f,HERE,ROOT,DATA
from anomalies import detect
from closeout import report as close_report


def main():
    close_report();checked=audit.verify()
    contract=(f.HERE/'tasks/CON1/task.md').read_text()
    for key,quote in f.load(HERE/'assertion-map.json')['assertions'].items():
        assert quote.rstrip('.') in contract,('assertion not traceable to contract',key)
    original=[]
    for p in (f.DATA/'runs').glob('*/outcome.json'):
        row=f.load(p)
        if row['status']!='finished':continue
        log=p.parent/'grading/behavior.txt'
        match=re.search(r'java.lang.AssertionError: ([^\n]+)',log.read_text()) if log.exists() else None
        original.append({'episode_id':row['episode_id'],'task':row['task'],'model':row['model'],
                         'verdict':row['verdict'],'assertion':match.group(1) if match else None})
    pilot=ROOT/'work/pilot-runtime-qualification/data'
    packet=next(p for p in f.load(pilot/'judging/assignment-map.json')['packets'] if p['episode_id']=='G08-sol-de91ad07')
    score=pilot/'judging/scoring-recovery'/packet['packet_id']/'claude-opus-5.5-xhigh/score.json'
    value=f.load(score)
    assert value['total']==15 and 'No tests were executed' in json.dumps(value)
    disagreements=[{'episode_id':'G08-sol-de91ad07','judge':'claude-opus-5.5#xhigh','score':15,
        'observation':'public Maven check failed while private target-code checks passed',
        'source':str(score.relative_to(ROOT)),'sha256':f.evidence.sha(score),'status':'historically resolved by package-v2 reruns'}]
    signals=detect(original,f.SOLVERS,disagreements)
    assert any(s['kind']=='clustered-assertion' and s['count']==5 for s in signals)
    assert any(s['kind']=='configured-rate-reversal' and s['task']=='CON1' for s in signals)
    assert not detect([{'task':'x','model':m,'verdict':'complete'} for m in f.SOLVERS],f.SOLVERS)
    f.write(DATA/'anomaly-review.json',{'signals':signals,'policy':'review required; no automatic grade reversal',
        'current_CON1_adjudication':'resolved by unchanged-contract CON1-v2 regrade','paid_experimental_calls':0})
    dispositions=[]
    for line in (HERE/'review-assessment.md').read_text().splitlines():
        if re.match(r'^\| R\d+ \|',line):
            parts=[p.strip() for p in line.strip('|').split('|')]
            dispositions.append({'id':parts[0],'review_finding':parts[1],'assessment_and_action':parts[2]})
    assert len(dispositions)==19
    f.write(DATA/'review-disposition.json',{'source_sha256':f.evidence.sha(HERE/'inputs/calibration-review.md'),
        'assessment_sha256':f.evidence.sha(HERE/'review-assessment.md'),'items':dispositions,
        'numeric_and_historical_qualifications':'See R04 historical-vs-final JVM control, R11 clock distinction, R12 catalog ratios, R14 descriptive H5 scope and R15 current storage size.'})
    costs=[]
    for path in sorted((DATA/'qualification').glob('*/*/result.json'))+sorted((DATA/'regrades').glob('*/*/result.json')):
        result=f.load(path)
        for i,command in enumerate(result['commands']):
            costs.append({'id':str(path.relative_to(ROOT))+':'+str(i),'phase':'offline-qualification-or-regrade',**command})
    f.write(DATA/'cost-ledger.json',{'events':costs,'experimental_solver_judge_distillation_calls':0,
        'actual_provider_usd':None,'aws_usd':0,'authoring_review_usage':'not fully metered, not zero',
        'scope':'all retained Java command attempts, including superseded qualifier/regrade versions; controller/storage controls retained separately'})
    controller=f.load(DATA/'controller-controls.json');snapshots=f.load(DATA/'snapshot-controls.json')
    verification={**checked,'controller_controls':len(controller['controls']),'controller_source_matches':
        controller['controller_sha256']==f.evidence.sha(ROOT/'work/support/episode_controller.py'),
        'snapshot_roundtrips':snapshots['snapshots'],'review_items':len(dispositions)}
    assert controller['pass'] and snapshots['pass'] and verification['controller_source_matches']
    f.write(DATA/'verification.json',verification)
    lines=['# Concurrency grader audit','',
        '**CON1-v2 accepts all six retained candidates: Luna 3/3 and Sol 3/3.** Five original failures '
        'were caused by an assertion that required deferred refund timing absent from the task contract.',
        '', '## Direct evidence','',
        '- The frozen contract is unchanged. The original checker, verdicts and sealed runs remain byte-identical.',
        '- Two structurally different correct designs pass. Eight isolated faults fail their mapped contract assertions.',
        '- A successful next lease is accepted only with observed pre-close delivery; an unwitnessed late grant is unresolved, never silently accepted or counted as model failure.',
        '- Exact control/candidate membership, source recipes, scenario/command/log identities and old/current verdict provenance are checked read-only.',
        '', '## Shared runtime and evidence','',
        f"- {len(controller['controls'])} zero-provider controls exercise normal/linger/wall/pending interaction/API behavior, signals and setup/capture/grading failures through the shared controller.",
        '- Pilot/frontier solver and judge adapters and the baseline rerun now share lifecycle and direct-file capture. Terminal publication follows cleanup with signals protected until sealing.',
        '- Full retained CLI text is projected with provenance; sanitized-export markers are rejected as a transcript source. Real daily-session eligibility/integration remains a next-milestone gate.',
        f"- {snapshots['snapshots']} actual retained Gson trees round-trip exactly. {snapshots['full_tree_file_copies']} full-tree file copies ({snapshots['full_tree_bytes']} bytes) are represented by {snapshots['compact_store_files']} objects ({snapshots['compact_store_bytes']} bytes). Historical trees were not deleted.",
        '', '## Finished calibration and next direction','',
        'The closed study reports no accepted solve-rate frontier. It retains 15 physical attempts, '
        '13 graded matrix candidates, one annotated interruption, four unstarted cells, zero judge '
        'assessments and the separate accepted Sol/JML1 baseline. Luna succeeded at least once on '
        'every task, so the remaining cells could not restore the frozen Luna 0/3 criterion.',
        '', 'JML1 effort is descriptive: CLI ratio 10.10, total elapsed ratio 6.74, step ratio 5 and '
        'Sol-to-Luna catalog estimate ratio 2.66, one successful run each. No controlled learning '
        'benefit or actual Copilot-dollar ratio is established. The initial quality band is preserved '
        'historically; future thresholds need measured baselines.',
        '', '[Review assessment](review-assessment.md), [grader semantics](semantics.md), '
        '[qualification](data/qualification.json), [regrades](data/regrades.json), [verification](data/verification.json), '
        '[closed calibration](../capability-frontier-calibration/report.md), [daily-memory handoff](daily-memory-handoff.md).',
        '', 'No experimental solver, judge or distillation calls were made in this audit. Agent authoring/review resource use is not fully metered.']
    if (DATA/'archives/catalog.json').exists():
        archives=f.load(DATA/'archives/catalog.json')['archives']
        lines+=['','## Development fixture compaction','',
            f"{len(archives)} superseded synthetic fixture roots ({sum(len(a['files']) for a in archives)} expanded file copies) are retained as verified byte-preserving archives. "
            'Each archive passed an extraction round trip before expanded copies were removed. Active fixtures remain directly readable. '
            'See [artifact access](artifact-access.md); original study evidence is unchanged.']
    (HERE/'report.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(verification,indent=2))


if __name__=='__main__':main()
