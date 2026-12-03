"""Identical blinded packets and independent tool-free requested-model assessments."""
import copy
import difflib
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
import uuid

from common import DATA, HERE, JUDGES, PRIVATE, ROOT, evidence, load, redact, tree, write, assert_current_allowance
from runtime import Service
from tasks import assemble, definition
from episodes import capture_session, run_cli, sanitize_episode, session_create, unwrap
from episode_controller import episode_guard


def texts(value):
    result = []
    if isinstance(value, dict):
        for key, entry in value.items():
            if key in ['reasoning', 'model', 'providerID', 'variant', 'sessionID', 'agent']:
                continue
            if key in ['text', 'command', 'output', 'error'] and isinstance(entry, str):
                result.append(entry)
            elif isinstance(entry, (dict, list)):
                result.extend(texts(entry))
    elif isinstance(value, list):
        for entry in value:
            result.extend(texts(entry))
    return result


def assistant_text(export):
    value = unwrap(export)
    parts = []
    for message in value.get('messages', []):
        if message.get('type') == 'assistant':
            parts += [part['text'] for part in message.get('content', []) if part.get('type') == 'text']
    return '\n'.join(parts)


def cli_assessment(path):
    parts = []
    for line in Path(path).read_text().splitlines():
        try: value = json.loads(line)
        except json.JSONDecodeError: continue
        if isinstance(value, dict) and value.get('type') == 'text':
            part = value.get('part', {})
            if isinstance(part.get('text'), str): parts.append(part['text'])
    return '\n'.join(parts)


def make_packet(episode_id):
    mapping_path = DATA/'judging/assignment-map.json'
    mapping = load(mapping_path) if mapping_path.exists() else {'packets': []}
    existing = next((p for p in mapping['packets'] if p['episode_id'] == episode_id), None)
    if existing:
        path = DATA/'judging/packets'/existing['packet_id']/'packet.md'
        evidence.require(evidence.sha(path) == existing['packet_sha256'], 'frozen judge packet changed')
        return existing, path
    run_folder = DATA/'runs'/episode_id
    outcome, inputs = load(run_folder/'outcome.json'), load(run_folder/'inputs.json')
    evidence.require(outcome['status'] == 'finished', 'cannot construct full candidate packet for unfinished run')
    packet_id = 'packet-'+uuid.uuid4().hex[:12]
    baseline = Path(tempfile.mkdtemp(prefix='packet-baseline-', dir=PRIVATE))/'source'
    assembled = assemble(outcome['task_id'], baseline, faulty=True,package_version=inputs.get('package_version','task-package-v1'))
    evidence.require(assembled['files'] == inputs['files'], 'task start drift while constructing packet')
    candidate = run_folder/'candidate'
    candidate_info = load(run_folder/'candidate.json')
    # Exact changed text sources/config plus diffs, no private outcome or repaired reference.
    sections = []
    for name in candidate_info['changed']:
        before = (baseline/name).read_text(errors='strict') if (baseline/name).exists() else ''
        after = (candidate/name).read_text(errors='strict') if (candidate/name).exists() else ''
        diff = ''.join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                           fromfile='before/'+name, tofile='candidate/'+name))
        sections += ['## Diff '+name+'\n```diff\n'+diff+'\n```',
                     '## Complete submitted file '+name+'\n```\n'+after+'\n```']
    if not sections:
        sections = ['## Candidate changes\nNo file changes were submitted.']
    public = []
    for line in (run_folder/'cli/stdout.jsonl').read_text().splitlines():
        try:
            item = json.loads(line)
            if isinstance(item, dict) and 'reasoning' not in str(item.get('type', '')):
                public.extend(texts(item))
        except json.JSONDecodeError:
            pass
    trace = '\n'.join(public)
    for name in ['gpt-6-luna', 'gpt-6.1-sol', 'claude-opus-5.5', 'kimi-k3', 'github-copilot']:
        trace = re.sub(re.escape(name), '<identity-redacted>', trace, flags=re.I)
    trace = re.sub(r'ses_[A-Za-z0-9_-]+', '<session-redacted>', trace)
    if len(trace) > 16000:
        trace = trace[:4000]+'\n[Middle of public trace omitted by frozen packet policy]\n'+trace[-12000:]
    rubric = load(HERE/'tasks/judge-rubric.json')
    task = definition(outcome['task_id'])
    body = '# Independent candidate assessment\n\nPacket ID: '+packet_id+'\n\n# Public task\n'+task['brief']
    body += '\n\nAllowed edits: '+', '.join(task['allowed_edits'])
    body += '\n\n# Submitted candidate\n'+'\n\n'.join(sections)
    body += '\n\n# Observed public work\n'+trace
    body += '\n\nObserved task wall seconds: '+str(outcome['run']['seconds'])
    body += '\n\n# Rubric\n'+json.dumps(rubric, indent=2)
    body += '\n\n# Required JSON schema\n'+(HERE/'judge-schema.json').read_text()
    body += '\n\nReturn only JSON. Cite packet source/trace evidence for each dimension. '
    body += 'Use null for insufficient evidence; do not invent checks. Private mechanical results are intentionally withheld.\n'
    evidence.require(len(body.encode()) <= rubric['packet_policy']['maximum_packet_bytes'], 'packet exceeds frozen policy; candidate not truncated')
    folder = DATA/'judging/packets'/packet_id; folder.mkdir(parents=True)
    packet = folder/'packet.md'; packet.write_text(body)
    meta = {'packet_id': packet_id, 'episode_id': episode_id, 'solver_model': outcome['model'],
        'candidate_identity': outcome['candidate']['tree_sha256'], 'packet_sha256': evidence.sha(packet),
        'rubric_sha256': evidence.sha(HERE/'tasks/judge-rubric.json'), 'bytes': len(body.encode()),
        'private_grader_result_in_packet': False, 'model_assignment_in_packet': False}
    mapping['packets'].append(meta); write(mapping_path, mapping)
    write(folder/'public-manifest.json', {k: v for k, v in meta.items() if k not in ['episode_id', 'solver_model']})
    return meta, packet


def parse_score(text, packet_id):
    value = text.strip()
    if value.startswith('```'):
        value = re.sub(r'^```(?:json)?\s*|\s*```$', '', value, flags=re.S)
    try:
        result = json.loads(value)
    except json.JSONDecodeError:
        start, end = value.find('{'), value.rfind('}')
        result = json.loads(value[start:end+1])
    dimensions = load(HERE/'tasks/judge-rubric.json')['dimensions']
    evidence.require(set(result) == {'packet_id', 'scores', 'total', 'evidence', 'uncertainty', 'summary'}, 'judge top-level fields differ')
    evidence.require(result['packet_id'] == packet_id, 'judge packet identity differs')
    evidence.require(set(result['scores']) == set(dimensions) == set(result['evidence']), 'judge dimensions differ')
    for name in dimensions:
        score = result['scores'][name]
        evidence.require(score is None or type(score) is int and 0 <= score <= 4, 'judge dimension out of range')
        evidence.require(isinstance(result['evidence'][name], str) and result['evidence'][name].strip(), 'judge lacks cited explanation')
    expected = None if any(v is None for v in result['scores'].values()) else sum(result['scores'].values())
    evidence.require(result['total'] == expected and (result['total'] is None or type(result['total']) is int), 'judge total inconsistent')
    evidence.require(all(isinstance(result[k], str) and result[k].strip() for k in ['summary', 'uncertainty']), 'judge uncertainty/summary absent')
    return result


@episode_guard(lambda:[DATA/'judging/results'],timeout=420,writer=write)
def judge(episode_id, model):
    assert_current_allowance('judge')
    evidence.require(model in JUDGES, 'unapproved judge configuration')
    meta, packet = make_packet(episode_id)
    judge_id = model.split('/', 1)[1].replace('#', '-')
    folder = DATA/'judging/results'/meta['packet_id']/judge_id
    folder.mkdir(parents=True, exist_ok=False)
    write(folder/'outcome.json', {'status': 'running', 'packet_id': meta['packet_id'], 'judge_model': model})
    private = PRIVATE/('judge-'+uuid.uuid4().hex[:12]); private.mkdir(mode=0o700)
    work = private/'work';work.mkdir()
    inputs = private/'inputs';inputs.mkdir();(inputs/'packet.md').write_bytes(packet.read_bytes())
    service = None
    started = time.monotonic()
    try:
        service = Service(work, private/'runtime', model, folder/'logs', inputs=inputs, judge=True)
        runtime = service.initialize();write(folder/'runtime.json', runtime)
        session = session_create(service);sid = session['id'];write(folder/'session-start.json', session)
        run = run_cli(service, '/inputs/packet.md', sid, folder/'cli', max(1, 300-(time.monotonic()-started)), model,
            message='Assess the attached blinded candidate packet. Do not use tools. Return only the required rubric JSON.')
        capture = capture_session(service, sid, folder)
        # sanitize=true projected exports intentionally redact assistant text. The CLI text stream
        # is the answer source; keep export for structural/model/usage evidence only.
        text = cli_assessment(folder/'cli/stdout.jsonl');(folder/'assessment-raw.txt').write_text(text)
        failure = None
        try: score = parse_score(text, meta['packet_id'])
        except Exception as error:
            failure = str(error);score = None
        if score is None and time.monotonic()-started < 270:
            repair = run_cli(service, None, sid, folder/'format-repair', 300-(time.monotonic()-started), model,
                message='Return the same assessment as valid JSON only, matching the required schema and exact packet ID. '
                        'Fix formatting/field/total issues only; do not use tools or add new evidence.')
            capture_session(service, sid, folder/'format-repair')
            text = cli_assessment(folder/'format-repair/stdout.jsonl')
            try: score = parse_score(text, meta['packet_id'])
            except Exception as error: failure += '; repair: '+str(error)
        service.close();sanitize_episode(folder, service.secrets);service = None
        if score is not None: write(folder/'score.json', score)
        outcome = {'status': 'scored' if score is not None else 'nonconforming', 'judge_model': model,
            'packet_id': meta['packet_id'], 'packet_sha256': meta['packet_sha256'],
            'rubric_sha256': meta['rubric_sha256'], 'seconds': round(time.monotonic()-started, 3),
            'initial_parse_failure': failure, 'run': run, 'capture': capture, 'tools_permitted': False,
            'model_selection': session.get('model')}
        write(folder/'outcome.json', outcome);evidence.seal(folder)
        print('JUDGE_ASSESSMENT',meta['packet_id'],judge_id,outcome['status'],flush=True)
        return outcome
    except BaseException as error:
        write(folder/'outcome.json', {'status': 'failed', 'packet_id': meta['packet_id'], 'judge_model': model,
                                     'error_type': type(error).__name__, 'error': str(error)})
        if service:
            service.close();sanitize_episode(folder,service.secrets);service=None
        evidence.seal(folder)
        raise
    finally:
        if service:service.close()


def recover_scores():
    """Derived correction only: original sealed sessions/parse failures are immutable."""
    records = []
    for packet in load(DATA/'judging/assignment-map.json')['packets']:
        root = DATA/'judging/results'/packet['packet_id']
        for folder in sorted(root.iterdir()):
            if not folder.is_dir(): continue
            original = load(folder/'outcome.json')
            evidence.verify_seal(folder)
            if original['status'] != 'nonconforming':
                continue  # Failed/interrupted publication cannot be promoted by format recovery.
            destination = DATA/'judging/scoring-recovery'/packet['packet_id']/folder.name
            if destination.exists():
                evidence.verify_seal(destination)
                records.append(load(destination/'adjudication.json'));continue
            failures, selected, score = [], None, None
            for source in [folder/'cli/stdout.jsonl', folder/'format-repair/stdout.jsonl']:
                if not source.exists(): continue
                answer = cli_assessment(source)
                try:
                    score = parse_score(answer, packet['packet_id'])
                    selected = source
                    break  # first valid initial response; never choose by score or correctness
                except Exception as error: failures.append({'source':str(source.relative_to(ROOT)),'error':str(error)})
            destination.mkdir(parents=True)
            record = {'packet_id':packet['packet_id'],'judge_model':original['judge_model'],
                'original_status':original['status'],'status':'scored' if score is not None else 'nonconforming',
                'cause':'collection parsed redacted projected export instead of retained CLI text',
                'packet_sha256':packet['packet_sha256'],'rubric_sha256':packet['rubric_sha256'],
                'source':str(selected.relative_to(ROOT)) if selected else None,
                'source_sha256':evidence.sha(selected) if selected else None,
                'parse_failures':failures,'additional_model_calls':0,
                'unnecessary_format_repair':selected == folder/'cli/stdout.jsonl' and (folder/'format-repair/stdout.jsonl').exists()}
            if score is not None:
                write(destination/'score.json',score)
                (destination/'assessment.txt').write_text(cli_assessment(selected))
            write(destination/'adjudication.json',record);evidence.seal(destination);records.append(record)
    write(DATA/'judging/scoring-recovery-summary.json', {'assessments':records,
        'scored':sum(r['status']=='scored' for r in records),'additional_model_calls':0,
        'unnecessary_repairs':sum(r['unnecessary_format_repair'] for r in records)})
    print('SCORING_RECOVERED',sum(r['status']=='scored' for r in records),'of',len(records),'without new model calls',flush=True)
    return records
