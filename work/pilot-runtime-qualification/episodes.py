"""Bounded CLI episodes, source checkpoints and private post-episode evidence."""
import copy
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import uuid
from urllib.parse import urlencode

from common import DATA, HERE, PRIVATE, ROOT, evidence, load, redact, tree, write, assert_current_allowance
from runtime import Service
from tasks import TASKS, assemble, definition, export_candidate, grade, public_inputs
from pilot_policy import CONTINUATION_PROMPT
import sys
sys.path.insert(0,str(ROOT/'work/support'))
from episode_controller import episode_guard, run_cli as shared_run_cli

LOADED_ADAPTERS = {name:(HERE/name).read_bytes() for name in ['episodes.py','runtime.py','tasks.py','common.py']}


def unwrap(value):
    return value.get('data', value) if isinstance(value, dict) else value


def run_cli(service, prompt_file, session_id, output, timeout, model, message=None):
    """Shared direct-file capture; task policy and prompts retain their previous call signature."""
    text=message or ('Complete the attached task using only the supplied workspace and tools.' if prompt_file else CONTINUATION_PROMPT)
    return shared_run_cli(service,prompt_file,session_id,Path(output),timeout,model,text,writer=write,root=ROOT)


def session_create(service):
    base, variant = service.model.split('#')
    provider, id_ = base.split('/', 1)
    result = unwrap(service.api('/api/session', method='post', data={
        'title': 'Qualification task', 'agent': 'build',
        'model': {'providerID': provider, 'id': id_, 'variant': variant}, 'location': {'directory': '/work'}}))
    evidence.require(isinstance(result, dict) and result.get('id', '').startswith('ses'), 'session creation response unsupported')
    return result


def capture_session(service, session_id, folder):
    outputs = {}
    for label, path in [('session', '/api/session/'+session_id),
        ('export', '/api/experimental/session/'+session_id+'/export?sanitize=true'),
        ('context', '/api/session/'+session_id+'/context'),
        ('stats', '/api/experimental/session/stats?tools=summary'),
        ('instructions', '/api/experimental/session/'+session_id+'/instructions/entries')]:
        try:
            value = service.api(path, timeout=30)
            write(folder/(label+'.json'), value)
            outputs[label] = {'status': 'captured', 'sha256': evidence.sha(folder/(label+'.json'))}
        except Exception as error:
            outputs[label] = {'status': 'unavailable', 'error': str(error)}
    # Durable log is SSE, read boundedly with follow=false and preserve its native framing.
    try:
        value = service.api('/api/experimental/session/'+session_id+'/log?follow=false', timeout=30)
        (folder/'events.jsonl').write_text(value if isinstance(value, str) else json.dumps(value))
        outputs['events'] = {'status': 'captured', 'sha256': evidence.sha(folder/'events.jsonl')}
    except Exception as error:
        outputs['events'] = {'status': 'unavailable', 'error': str(error)}
    return outputs


def sanitize_episode(folder, secrets):
    transformations = []
    for path in Path(folder).rglob('*'):
        if not path.is_file() or path.suffix not in ['.txt', '.json', '.jsonl', '.md']:
            continue
        original = path.read_text(errors='replace')
        sanitized = original
        for secret in secrets:
            sanitized = sanitized.replace(secret, '<redacted-credential>')
        sanitized = re.sub(r'(?:Bearer|Basic)\s+[A-Za-z0-9._~+/-]+=*', '<redacted-authorization>', sanitized)
        sanitized = re.sub(r'\bgh[opusr]_[A-Za-z0-9_]+', '<redacted-github-token>', sanitized)
        if original != sanitized:
            transformations.append({'path': str(path.relative_to(folder)), 'original_sha256': evidence.sha(path),
                                    'reason': 'credential/authorization redaction'})
            path.write_text(sanitized)
    write(Path(folder)/'redactions.json', {'transformations': transformations})


@episode_guard(lambda:[DATA/'runs'],writer=write)
def solve(model, task_id):
    assert_current_allowance('solver')
    evidence.require(model in load(DATA/'models.json')['solvers'], 'unapproved solver configuration')
    evidence.require(all(c['accepted'] for c in load(DATA/'evaluator-controls.json')['controls'])
                     and len(load(DATA/'evaluator-controls.json')['controls']) == 9, 'mechanical controls incomplete')
    rubric_hash = evidence.sha(HERE/'tasks/judge-rubric.json')
    short = 'luna' if 'luna' in model else 'sol'
    episode_id = task_id+'-'+short+'-'+uuid.uuid4().hex[:8]
    folder = DATA/'runs'/episode_id; folder.mkdir(parents=True)
    write(folder/'outcome.json', {'episode_id': episode_id, 'status': 'running', 'model': model, 'task_id': task_id})
    private = PRIVATE/episode_id; private.mkdir(mode=0o700)
    work = private/'work'; inputs = private/'inputs'
    service = None
    try:
        manifest = assemble(task_id, work, faulty=True)
        public_inputs(task_id, inputs)
        import hashlib
        history=DATA/'adapter-source-history';history.mkdir(exist_ok=True)
        adapter_hashes={}
        for name,raw in LOADED_ADAPTERS.items():
            digest=hashlib.sha256(raw).hexdigest();adapter_hashes[name]=digest
            archived=history/(digest+'-'+name)
            if not archived.exists():archived.write_bytes(raw)
            evidence.require(evidence.sha(archived)==digest,'loaded adapter version changed')
        write(folder/'inputs.json', {**manifest, 'task_brief_sha256': evidence.sha(inputs/'task.md'),
            'judge_rubric_sha256_before_solver': rubric_hash,
            'adapter_inputs': adapter_hashes,
            'shared_provenance_sha256': evidence.sha(ROOT/'work/support/provenance.py')})
        service = Service(work, private/'runtime', model, folder/'logs', inputs=inputs)
        runtime = service.initialize(); write(folder/'runtime.json', runtime)
        session = session_create(service); session_id = session['id']; write(folder/'session-start.json', session)
        baseline_stats = service.api('/api/experimental/session/stats?tools=summary')
        write(folder/'stats-before.json', baseline_stats)
        run = run_cli(service, '/inputs/task.md', session_id, folder/'cli', 2700, model)
        candidate = export_candidate(work, folder/'candidate', manifest['files'], task_id)
        write(folder/'candidate.json', candidate)
        captured = capture_session(service, session_id, folder)
        # Optional fixed-review behavior check, never altering the original judged N endpoint.
        continuation = None
        if task_id == 'G01' and run['exit_code'] == 0 and run['seconds'] < 2400:
            continuation = run_cli(service, None, session_id, folder/'continuation-control',
                min(300, 2700-run['seconds']), model)
            write(folder/'continuation-control/capture.json', capture_session(service, session_id, folder/'continuation-control'))
        service.close()
        secrets = set(service.secrets)
        sanitize_episode(folder, secrets)
        service = None
        graded = grade(task_id, folder/'candidate', folder/'grading')
        verdict = graded['verdict'] if candidate['valid_edits'] else 'invalid_edit'
        result = {'episode_id': episode_id, 'task_id': task_id, 'model': model, 'status': 'finished',
            'package_version':manifest['package_version'],
            'verdict': verdict, 'candidate': candidate, 'run': run, 'capture': captured,
            'session_id': session_id, 'model_selection': session.get('model'),
            'continuation_control': continuation, 'network_mode': 'detective-only',
            'judge_rubric_sha256': rubric_hash, 'scope': 'one smoke endpoint, not model-performance or learning estimate'}
        write(folder/'outcome.json', result)
        evidence.seal(folder)
        print('SOLVER_EPISODE',episode_id,verdict,run['seconds'],flush=True)
        return result
    except BaseException as error:
        write(folder/'outcome.json', {'episode_id': episode_id, 'status': 'failed', 'task_id': task_id,
            'model': model, 'error_type': type(error).__name__, 'error': str(error), 'scope': 'unqualified failed attempt'})
        if service:
            service.close();sanitize_episode(folder,service.secrets);service=None
        evidence.seal(folder)
        raise
    finally:
        if service: service.close()
