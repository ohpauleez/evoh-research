"""Derive finite smoke/judge tables and explicit qualification limits from sealed evidence."""
import json
from pathlib import Path
import re
import tempfile

from common import DATA, HERE, PRIVATE, ROOT, SOLVERS, JUDGES, evidence, load, tree, write
from tasks import assemble
from verify import verify_all, verify_judge, integrity_controls


def metrics(folder):
    result = load(folder/'outcome.json')
    stats = load(folder/'stats.json')['data'] if (folder/'stats.json').exists() else None
    exported = load(folder/'export.json')['data'] if (folder/'export.json').exists() else None
    raw = result['run']['event_types']
    tools = []
    for line in (folder/'cli/stdout.jsonl').read_text().splitlines():
        try:
            event = json.loads(line)
            if event.get('type') == 'tool_use':tools.append(event['part'])
        except (json.JSONDecodeError, KeyError):pass
    shell = [t for t in tools if t.get('tool') == 'shell']
    shell_failures = []
    forbidden_network = []
    for tool in shell:
        metadata = tool.get('state', {}).get('metadata', {}).get('metadata', {})
        code = metadata.get('exit')
        command = tool.get('state', {}).get('input', {}).get('command', '')
        if code not in [None, 0]:shell_failures.append({'command': command, 'exit': code})
        if re.search(r'\b(curl|wget)\b|\bgit\s+(clone|fetch|pull)\b|\b(pip|npm)\s+install\b', command):
            forbidden_network.append(command)
    return {'primary_cli_step_starts': raw.get('step_start', 0), 'cli_step_finishes': raw.get('step_finish', 0),
        'aggregate_stats': stats, 'assistant_messages': sum(m.get('type') == 'assistant' for m in exported['messages']) if exported else None,
        'tool_completions': len(tools), 'shell_commands': len(shell), 'shell_process_failures': shell_failures,
        'network_audit_hits': forbidden_network, 'network_audit_scope': 'command-based detection only, not encrypted-traffic proof',
        'checkpoints': len(result['run']['checkpoints']),
        'request_count': {'value': None, 'reason': 'steps/tool calls are not HTTP requests; SDK retries may be unobserved'},
        'provider_usd': {'value': None, 'reason': 'reported model cost is an estimate, not Copilot billing'},
        'energy_joules': {'value': None, 'reason': 'no hardware energy counter qualified'},
        'cpu_peak_rss_scope': 'offline command GNU-time logs; live server-lifetime resource availability in server log, not assumed complete'}


def obligation_audit(outcomes):
    audits = []
    for item in outcomes:
        if item['status']!='finished':continue
        folder = DATA/'runs'/item['episode_id']
        entry = {'episode_id': item['episode_id'], 'candidate_identity': item['candidate']['tree_sha256'],
                 'valid_edits': item['candidate']['valid_edits']}
        if item['task_id'] == 'G08':
            root = Path(tempfile.mkdtemp(prefix='cfg-obligation-', dir=PRIVATE))/'source'
            assemble('G08', root, faulty=False)
            required = [s.strip() for s in (root/'.mvn/jvm.config').read_text().splitlines() if s.strip()]
            candidate = (folder/'candidate/.mvn/jvm.config').read_text()
            entry.update(required_jvm_lines=required, required_lines_preserved=all(s in candidate.splitlines() for s in required),
                         injected_invalid_option_removed='DefinitelyNotARealOption' not in candidate)
            evidence.require(entry['required_lines_preserved'] and entry['injected_invalid_option_removed'], 'G08 frozen JVM obligation not preserved')
        audits.append(entry)
    write(DATA/'obligation-audit.json', {'cases': audits, 'scope': 'predeclared edit/JVM retention obligations; all candidates checked without model feedback'})


def report():
    verification = verify_all()
    integrity_controls()
    all_outcomes = [load(p) for p in sorted((DATA/'runs').glob('*/outcome.json'))]
    outcomes=[v for v in all_outcomes if v['status']=='finished']
    obligation_audit(outcomes)
    packets = load(DATA/'judging/assignment-map.json')['packets']
    by_episode = {p['episode_id']:p for p in packets}
    rows = []
    for item in outcomes:
        folder = DATA/'runs'/item['episode_id']; m = metrics(folder)
        packet = by_episode[item['episode_id']]
        judges = []
        for p in sorted((DATA/'judging/results'/packet['packet_id']).glob('*/outcome.json')):
            j=verify_judge(p.parent,packet);score=load(ROOT/j['score_path']) if j['status']=='scored' else None
            judges.append({'model':j['judge_model'],'status':j['status'],'score':score,'seconds':j.get('seconds'),
                           'original_status':j.get('original_status',j['status']),'recovery':j.get('recovery')})
        version=item.get('package_version','task-package-v1')
        qualification=('infrastructure_failure' if version=='task-package-v1' and item['task_id'] in ['G01','G08'] else item['verdict'])
        rows.append({'episode_id':item['episode_id'],'task_id':item['task_id'],'solver':item['model'],
                     'package_version':version,'qualification_outcome':qualification,
                     'active':item['episode_id'] in verification['active_episode_ids'],
                     'mechanical_verdict':item['verdict'],'seconds':item['run']['seconds'],'metrics':m,'judges':judges})
    packaging_cases=[]
    for r in rows:
        if r['package_version']=='task-package-v1' and r['task_id'] in ['G01','G08']:
            inputs=load(DATA/'runs'/r['episode_id']/'inputs.json')
            missing='gson/src/test/java/com/google/gson/functional/JavaTimeTest.java' not in inputs['files']
            trace=(DATA/'runs'/r['episode_id']/'cli/stdout.jsonl').read_text()
            packaging_cases.append({'episode_id':r['episode_id'],'mandatory_java_time_fixture_missing':missing,
                'no_test_failure_in_public_trace':'No tests were executed' in trace,
                'target_code_verdict':r['mechanical_verdict'],'operational_qualification':'infrastructure_failure',
                'scope':'structural package defect; not a new claim that the model failed its code repair'})
    write(DATA/'packaging-correction.json',{'cases':packaging_cases,
        'repair':'task-package-v2 restores pinned JavaTimeTest and exact unchanged null-helper method; no test execution disabled',
        'rerun_authorization':'operator approved four affected solver cells and twelve fresh judges',
        'pooling':'historical package-v1 easy cells are superseded, not pooled; unchanged G04-hard retained'})
    write(DATA/'evaluation-contract.json',{'version':'qualification-composite-v2',
        'writer_checks_sha256':evidence.sha(HERE/'tasks/WriterChecks.java'),
        'task_package_rules':{'task-package-v1 easy':'target checks remain observed, operational build package invalid',
                              'task-package-v2 easy':'bounded independent checks + exact supplied public Maven command + edit/JVM obligations',
                              'G04-hard':'same source-only compile guard + bounded independent checks; unaffected by fixture restoration'},
        'active_policy_sha256':evidence.sha(DATA/'active-cell-policy.json')})
    from records import emit
    standard_records=emit()
    recipients = {}
    for model in SOLVERS:
        selected=[r for r in rows if r['solver']==model and r['active']]
        recipients[model]={'episodes':[r['episode_id'] for r in selected],
            'F1a_T1':'model/variant/helper configuration and zero-session native state verified per episode',
            'F1b':'shared qualified namespace/path controls, detective-only network limitation',
            'PACKAGE_EVALUATOR':'canonical starts/edit inventories; nine controls and all exact-candidate grades',
            'SMOKE':'three task endpoints and saved G01 continuation control',
            'TRACE_primary_steps_reconciled':all(r['metrics']['aggregate_stats'] and r['metrics']['aggregate_stats']['steps']==r['metrics']['primary_cli_step_starts'] for r in selected),
            'unexercised':['forced native tool-question/CLI ask fallback','automatic title/compaction','exact HTTP request accounting']}
    summary = {'verification':verification,'standard_records':standard_records,'rows':rows,
        'failed_solver_attempts':[v for v in all_outcomes if v['status']=='failed'],
        'failed_initializations':verification['failed_initializations'],'recipient_count':2,'replicates_per_cell':1,
        'score_adapter_correction':load(DATA/'judging/scoring-recovery-summary.json'),
        'recipient_qualification':recipients,
        'qualification_scope': {'filesystem':'fresh namespace with positive/negative host-path/tmp controls',
            'credentials':'only native Copilot credential row copied to fresh empty private DB; no host sessions copied',
            'model_selection':'requested provider/id/variant verified in session and helper configuration',
            'reasoning_observability':'configured/session-selected effort, not proof of provider-internal reasoning computation',
            'network':'detective-only; offline grading; not enforced solver egress isolation',
            'title_compaction':'pinned but not deliberately forced; explicit session titles avoid automatic title generation',
            'permission_handling':'no-ask/question/subagent configuration verified; native pending/reject queue exercised without model prompt; forced CLI/tool question path unexercised',
            'raw_events':'CLI text/tool stream plus sanitized structural export/context/stats; projected text is redacted; native log may expose sync cursor only',
            'statistics':'private fresh-store per-model/step/token data; tool wrapper success is distinct from shell exit status'},
        'claims_not_established':['model ranking','learning efficacy','empirical difficulty distribution','broad repository transfer',
                                  'universal correctness','actual Copilot dollars','exact HTTP request admission']}
    write(DATA/'summary.json',summary)
    write(DATA/'smoke.json', {'episodes':[{'episode_id':r['episode_id'],'solver':r['solver'],'task':r['task_id'],
        'outcome':r['qualification_outcome'],'target_code_outcome':r['mechanical_verdict'],
        'package_version':r['package_version'],'active':r['active'],'seconds':r['seconds']} for r in rows],
        'provisional_stratum':'hard presentation operationally usable, headroom unmeasured; 27-run calibration still required'})
    write(DATA/'trace-reconciliation.json', {'episodes':[{'episode_id':r['episode_id'],'metrics':r['metrics']} for r in rows],
        'scope':summary['qualification_scope']})
    lines=['# Two-recipient runtime qualification and three-model judging','',
        'The active block has one qualified smoke endpoint per solver/task. Four original easy-task cells are '
        'retained as superseded packaging-infrastructure failures, not pooled. All judge packets were frozen before scoring, '
        'assignment-blinded and excluded private mechanical outcomes. The Sol family appears as both solver and judge; '
        'fresh contexts do not imply independent errors.','',
        '## Active qualification block','',
        '| Task | Solver configuration | Qualification result | Wall seconds | Primary starts / stats steps | Judge totals (Kimi, Opus, Sol) |',
        '| --- | --- | --- | ---: | --- | --- |']
    def row_text(r):
        stats=r['metrics']['aggregate_stats']
        scores=[]
        for name in JUDGES:
            j=next(j for j in r['judges'] if j['model']==name)
            scores.append(str(j['score']['total']) if j['score'] else j['status'])
        return '| '+r['task_id']+' | `'+r['solver']+'` | '+r['qualification_outcome']+' | '+str(r['seconds'])+' | '+str(r['metrics']['primary_cli_step_starts'])+' / '+str(stats['steps'] if stats else 'unknown')+' | '+', '.join(scores)+' |'
    lines += [row_text(r) for r in rows if r['active']]
    lines += ['', 'G01/G08 use repaired task-package-v2; G04-hard retains unchanged task-package-v1 inputs. See the fixed active-cell policy, not a best-score selection.',
        '', '## Retained original affected block','',
        'The original bounded target-code checks passed, but the supplied Maven check could not pass because '
        'task packaging omitted mandatory JavaTimeTest. These are harness infrastructure failures, not claims '
        'that the model repairs were wrong. Opus’s conservative G08/Sol assessment exposed the discrepancy.',
        '', '| Task | Solver configuration | Qualification result | Wall seconds | Primary starts / stats steps | Judge totals (Kimi, Opus, Sol) |',
        '| --- | --- | --- | ---: | --- | --- |']
    lines += [row_text(r) for r in rows if not r['active']]
    lines += ['', '## Packaging repair','',
        'Restored the original pinned JavaTimeTest plus its exact two-assert null helper, without disabling any '
        'test execution or compiler check. Correct/preserving controls now pass the exact supplied command '
        '(JsonWriterTest56 + JavaTimeTest23); intended faults still fail at the intended stage. The operator '
        'authorized four fresh affected solver cells and twelve fresh judges. Original packets/answers/costs '
        'remain; the affected block was rerun in full and not averaged with v1.','', '## Evidence and limits','',
        '- [Machine summary](data/summary.json), [smoke cells](data/smoke.json), [trace reconciliation](data/trace-reconciliation.json), '
        '[grader controls](data/evaluator-controls.json), [obligation audit](data/obligation-audit.json).',
        '- [Frozen rubric](tasks/judge-rubric.json), [judge protocol](judging.md), [packets and evaluator-only map](data/judging/assignment-map.json).',
        '- Mechanical completion means the bounded independent grammar/string/null checks and edit/JVM obligations, not universal correctness.',
        '- Private state starts with zero native sessions/messages/events; only the required native credential row is copied. '
        'The copied credential/database and live workspaces are not research artifacts.',
        '- Requested reasoning variants are configured and session-selected; provider internals and exact raw request counts are not observable.',
        '- CLI step-finish counts can lag the last text event; sanitized projected export and private-store stats retain structural completion/usage, not unredacted answer text. '
        'The log endpoint can return only a synchronization marker; do not call it a replayed full durable trace.',
        '- Solver network mode is detective-only. Lexical command audits are not proof of absent arbitrary network retrieval.',
        '- A test-only native pending permission was observed/rejected with zero model prompts; actual tool-question/CLI fallback, title generation and compaction remain unexercised subproperties.',
        '- Catalog/model cost estimates are retained as emitted and are not actual Copilot billing. Energy and complete live CPU/RSS remain explicit limits.',
        '', '## Scoring-adapter correction','',
        'The collector initially attempted to parse `export?sanitize=true`, whose assistant text is a redaction '
        'marker. The original18 sessions were therefore labelled nonconforming and unnecessarily received a format-repair '
        'prompt. Original sealed records and costs remain intact. Derived adjudications recover the first valid '
        'answer from the retained CLI text stream, never choose by score/correctness, and make zero additional '
        'model calls. Future scoring reads that CLI source directly.','', '## Judge interpretation','',
        'Per-dimension evidence, uncertainty, raw answers, parse repairs and missing/nonconforming cells are retained. '
        'A null total means at least one dimension lacked sufficient evidence. '
        'Judge totals are model opinions, not substitutes for independent checks. Differences in score on mechanically accepted '
        'candidates show assessment variation, not measured error rates or consensus correctness.','',
        '## Next step','',
        'Use the working launcher/task/trace adapters to close unexercised interaction/control scope, then plan the '
        'reversible daily memory adapter and selected-stratum calibration. Do not infer learning headroom or an optimal '
        'budget from these six solved presentations. For completed-session memory capture, sanitized exports contain '
        'redaction markers; the next adapter must verify eligible-session full-text export/redaction or an equivalent '
        'retained CLI transcript, not distill those markers as experience.']
    (HERE/'report.md').write_text('\n'.join(lines)+'\n')
    write(DATA/'verification.json',verification)
    print(json.dumps(verification,indent=2))


if __name__=='__main__': report()
