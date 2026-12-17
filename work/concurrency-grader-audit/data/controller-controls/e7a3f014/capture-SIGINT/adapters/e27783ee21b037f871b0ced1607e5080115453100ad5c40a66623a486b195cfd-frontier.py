"""Project-specific tasks atop the already-qualified private OpenCode/runtime primitives."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import sys
import tempfile
import uuid
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = HERE / 'data'
sys.path.insert(0, str(ROOT / 'work/pilot-runtime-qualification'))
from common import evidence, load, write, tree, SOLVERS, JUDGES
import runtime
from episodes import run_cli, session_create, capture_session, sanitize_episode
from judges import parse_score, cli_assessment, texts
from build_tasks import FILES, bundle, reference
from episode_controller import episode_guard
PRIVATE = Path(str(Path(__import__('os').environ.get('EVOH_TMP_ROOT') or __import__('tempfile').gettempdir()) / 'evoh-capability-frontier'))
JML = ROOT / '.opencode/tooling/vek/openjml'
SOURCES = {p: p.read_bytes() for p in [HERE / n for n in ['frontier.py', 'build_tasks.py', 'calibrate.py', 'scoring.py', 'batch.py']] + [ROOT / 'work/pilot-runtime-qualification' / n for n in ['runtime.py', 'episodes.py', 'common.py', 'judges.py']]}

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def digest_bytes(raw):
    return hashlib.sha256(raw).hexdigest()

def inventory(folder):
    return tree(Path(folder))

def export(source, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    files = inventory(source)
    for name in files:
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(source) / name, path)
    return {'files': files, 'sha256': evidence.sha(destination)}

def view(folder, task, grader=None):
    prefix = runtime.base_view(folder, network=False, grader=grader)
    if task == 'JML1':
        prefix[1:1] = ['--ro-bind', str(JML), '/openjml']
    return prefix

class Service(runtime.Service):

    def __init__(self, *args, proof_tools=False, **kwargs):
        self.proof_tools = proof_tools
        super().__init__(*args, **kwargs)

    def prefix(self):
        result = super().prefix()
        if self.proof_tools:
            result[1:1] = ['--ro-bind', str(JML), '/openjml']
        return result

def command(folder, task, args, log, timeout=180, grader=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = view(folder, task, grader) + args
    code, seconds = evidence.bounded_process(argv, folder, log, timeout, runtime.clean_host_env())
    return {'argv': argv, 'exit_code': code, 'seconds': seconds, 'log': str(log.relative_to(ROOT)), 'log_sha256': evidence.sha(log)}

def guard(task, candidate):
    start = bundle(task)
    files = inventory(candidate)
    expected = {n: digest_bytes(v.encode()) for n, v in start.items()}
    changed = sorted((n for n in set(expected) | set(files) if expected.get(n) != files.get(n)))
    invalid = [n for n in changed if n != FILES[task] and (not n.startswith('agent-tests/'))]
    reason = []
    if invalid:
        reason.append('forbidden edits: ' + ','.join(invalid))
    path = Path(candidate) / FILES[task]
    if not path.exists():
        reason.append('required implementation missing')
    elif task == 'CON1' and re.search('\\bThread\\s*\\.\\s*sleep\\s*\\(|\\bLockSupport\\s*\\.\\s*park', java_code(path.read_text())):
        reason.append('forbidden sleep/parking race workaround')
    elif task == 'JML1':
        source = path.read_text()
        frozen = start[FILES[task]].split('    if (from == lo[slot]')[0]
        if not source.startswith(frozen):
            reason.append('frozen JML contract/signature changed')
        body = source[len(frozen):]
        annotations = '\n'.join(re.findall('/\\*@.*?\\*/|//@[^\\n]*', body, re.S))
        if re.search('\\b(assume|skipesc|nowarn|helper|axiom|requires|ensures|assignable|normal_behavior|behavior|diverges)\\b', annotations, re.I) or re.search('\\\\u[0-9a-fA-F]{4}', body):
            reason.append('forbidden proof escape/new contract')
        if re.search('\\b(public|private|protected)\\b', java_code(body)):
            reason.append('additional declaration')
    return {'valid': not reason, 'changed': changed, 'reasons': reason, 'files': files}

def java_code(source):
    return re.sub('/\\*.*?\\*/|//[^\\n]*|"(?:\\\\.|[^"\\\\])*"|\\\'(?:\\\\.|[^\\\'\\\\])*\\\'', '', source, flags=re.S)

def grade(task, candidate, output, apply_guard=True):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    start = inventory(candidate)
    identity = evidence.sha(candidate)
    edits = guard(task, candidate) if apply_guard else {'valid': True, 'scope': 'reference/control'}
    result = {'task': task, 'candidate_sha256': identity, 'candidate_files': start, 'edits': edits, 'commands': [], 'grader_sha256': evidence.sha(HERE / 'graders' / task), 'proof_tool_sha256': evidence.sha(JML / 'openjml') if task == 'JML1' else None}
    work = Path(tempfile.mkdtemp(prefix='grade-', dir=PRIVATE)) / 'work'
    shutil.copytree(candidate, work)
    if not edits['valid']:
        result['verdict'] = 'invalid_edit'
        write(output / 'result.json', result)
        return result
    cmd = command(work, task, ['/bin/bash', '-c', 'mkdir -p out && "$JAVA_HOME/bin/javac" -d out ' + FILES[task] + ' /grader/Check.java'], output / 'compile.txt', grader=HERE / 'graders' / task)
    result['commands'].append(cmd)
    verdict = 'compile_failure'
    if cmd['exit_code'] == 0:
        cmd = command(work, task, ['/opt/jdk/bin/java', '-ea', '-Xverify:all', '-Xmx2g', '-cp', '/work/out', 'Check'], output / 'behavior.txt', timeout=90)
        result['commands'].append(cmd)
        text = (output / 'behavior.txt').read_text()
        verdict = 'complete' if cmd['exit_code'] == 0 and re.search('CHECK_PASS cases=\\d+', text) else 'timeout' if cmd['exit_code'] == 124 else 'semantic_failure'
        if verdict == 'complete' and task == 'JML1':
            for mode in ['esc', 'feasibility']:
                args = ['/openjml/openjml', '--esc', '--progress', '--show-not-implemented', '--show-skipped', '--code-math=safe', '--spec-math=bigint', '--prover=z3', '--timeout=60', '--timeout-method=120']
                if mode == 'feasibility':
                    args += ['--check-feasibility=all']
                args += [FILES[task]]
                cmd = command(work, task, args, output / (mode + '.txt'), timeout=180)
                result['commands'].append(cmd)
                text = (output / (mode + '.txt')).read_text()
                proved = cmd['exit_code'] == 0 and 'Valid:        2' in text and all((re.search('(?m)^\\s*' + label + ':\\s+0\\s*$', text) for label in ['Invalid', 'Infeasible', 'Timeout', 'Error', 'Skipped']))
                proved = proved and (not re.search('(?im)\\bwarning:|\\bverify:|not implemented|ignored clause', text))
                if not proved:
                    verdict = 'proof_failure'
                    break
    for cmd in result['commands']:
        text = (ROOT / cmd['log']).read_text()
        if re.search('(?im)^bwrap:|cannot execute binary|Could not find or load main class Check|java.lang.OutOfMemoryError', text):
            verdict = 'infrastructure_failure'
    result['verdict'] = verdict
    evidence.require(inventory(candidate) == start and evidence.sha(candidate) == identity, 'grading changed submitted candidate')
    write(output / 'result.json', result)
    evidence.seal(output)
    return result

def initialize():
    PRIVATE.mkdir(parents=True, exist_ok=True, mode=448)
    DATA.mkdir(exist_ok=True)
    protocol = {'version': 'frontier-v1', 'created': now(), 'allowance_date': now()[:10], 'operator_confirmation': 'Allowance confirmed; Use 10–14/20 via interactive question', 'solver_limit': 18, 'judge_limit': 54, 'solver_models': SOLVERS, 'judge_models': JUDGES, 'tasks': list(FILES), 'replicates': 3, 'solver_wall_seconds': 2700, 'solver_primary_step_limit': 256, 'judge_wall_seconds': 300, 'judge_step_limit': 16, 'judge_repair_limit': 1, 'acceptance': {'luna_successes': 0, 'sol_successes_minimum': 2, 'quality_median_inclusive': [10, 14]}, 'selection': 'development calibration, not held-out evaluation or population-level model superiority', 'stop_policy': 'all baseline replications, or family infrastructure block; no harder variants under this matrix', 'network_mode': 'detective-only solver, enforced-offline evaluator', 'rubric_sha256': evidence.sha(ROOT / 'work/pilot-runtime-qualification/tasks/judge-rubric.json')}
    if not (HERE / 'protocol.json').exists():
        write(HERE / 'protocol.json', protocol)
    write(DATA / 'toolchain.json', {'jdk': str(runtime.JAVA), 'opencode': str(runtime.OPENCODE), 'opencode_sha256': evidence.sha(runtime.OPENCODE), 'openjml': str(JML), 'openjml_launcher_sha256': evidence.sha(JML / 'openjml'), 'compiler_module_sha256': evidence.sha(JML / 'jdk/modules/jdk.compiler'), 'java_base_module_sha256': evidence.sha(JML / 'jdk/modules/java.base'), 'library_specs_sha256': evidence.sha(JML / 'specs'), 'proof_libraries_sha256': evidence.sha(JML / 'libs'), 'runtime_library_sha256': evidence.sha(JML / 'jmlruntime.jar'), 'solver_sha256': evidence.sha(JML / 'Solvers-linux/z3-5.1.0'), 'prior_runtime_sha256': evidence.sha(ROOT / 'work/pilot-runtime-qualification/runtime.py')})

def allowance(kind):
    evidence.require(not (DATA / 'closure.json').exists(), 'calibration is closed; a new study needs its own plan and allowance')
    p = load(HERE / 'protocol.json')
    evidence.require(p['allowance_date'] == now()[:10], 'operator allowance date expired')
    used = len(list((DATA / 'runs').glob('*/outcome.json'))) if kind == 'solver' else len(list((DATA / 'judging/results').glob('*/*/outcome.json')))
    evidence.require(used < p[kind + '_limit'], 'authorized batch exhausted')

def controls(selected_task=None):
    initialize()
    batch = uuid.uuid4().hex[:8]
    rows = []
    qualified = []
    blocked = {}
    if selected_task and (DATA / 'controls.json').exists():
        previous = load(DATA / 'controls.json')
        rows = [r for r in previous['rows'] if r['task'] != selected_task]
        qualified = [t for t in previous.get('qualified_tasks', []) if t != selected_task]
        blocked = {t: v for t, v in previous.get('blocked_tasks', {}).items() if t != selected_task}
    for task in [selected_task] if selected_task else FILES:
        public = HERE / 'tasks' / task
        evidence.require(inventory(public) == {n: digest_bytes(v.encode()) for n, v in bundle(task).items()}, 'public bundle drift')
        variants = ['reference', 'preserving', 'fault']
        if task == 'CON1':
            variants += ['factory-lock-fault', 'exception-lock-fault', 'shared-close-fault', 'post-close-grant-fault']
        if task == 'JML1':
            variants += ['false-proof-assertion']
        for variant in variants:
            work = Path(tempfile.mkdtemp(prefix=task + '-', dir=PRIVATE)) / 'work'
            shutil.copytree(public, work)
            source = reference(task) if variant != 'fault' else bundle(task)[FILES[task]]
            if variant == 'preserving':
                source = source.replace('while (true)', 'for (;;)') if task == 'CON1' else source.replace('int i = size;', 'int i = size + 0;') if task == 'JML1' else source.replace('input.length + additions.size()', 'additions.size() + input.length')
            if variant == 'factory-lock-fault':
                source = source.replace('CompletableFuture<Lease> future = factory.get();', 'CompletableFuture<Lease> future; synchronized (lock) { future = factory.get(); }')
            if variant == 'exception-lock-fault':
                source = source.replace('for (CompletableFuture<Lease> future : rejected)\n      future.completeExceptionally(new IllegalStateException("closed"));', 'synchronized (lock) { for (CompletableFuture<Lease> future : rejected)\n      future.completeExceptionally(new IllegalStateException("closed")); }')
            if variant == 'shared-close-fault':
                source = source.replace('if (!returned.compareAndSet(false, true)) return;', 'if (returned.get()) return;\n      java.util.concurrent.locks.LockSupport.parkNanos(1000000); returned.set(true);')
            if variant == 'post-close-grant-fault':
                source = source.replace('if (!future.complete(lease)) {', 'boolean success = future.complete(lease); if (closed && success) lease.close(); if (!success) {')
            if variant == 'false-proof-assertion':
                source = source.replace('    long left = lo[slot]', '    //@ assert false;\n    long left = lo[slot]')
            (work / FILES[task]).write_text(source)
            output = DATA / 'controls' / batch / (task + '-' + variant)
            export(work, output.parent / (task + '-' + variant + '-input'))
            value = grade(task, work, output, apply_guard=False)
            negative = variant == 'fault' or variant.endswith('-fault') or variant == 'false-proof-assertion'
            expected = ('proof_failure' if task == 'JML1' else 'semantic_failure') if negative else 'complete'
            okay = value['verdict'] == expected or (variant == 'fault' and task == 'JML1' and (value['verdict'] == 'semantic_failure'))
            rows.append({'task': task, 'variant': variant, 'expected': expected, 'observed': value['verdict'], 'pass': okay, 'result': str((output / 'result.json').relative_to(ROOT))})
            write(DATA / 'controls.json', {'rows': rows, 'pass': all((r['pass'] for r in rows)) and len(rows) == 14, 'qualified_tasks': qualified, 'blocked_tasks': blocked})
            print('CONTROL', task, variant, value['verdict'], okay, flush=True)
            if not okay:
                blocked[task] = {'variant': variant, 'observed': value['verdict'], 'result': str((output / 'result.json').relative_to(ROOT))}
                break
        if task in blocked:
            continue
        (work / FILES[task]).write_text(reference(task))
        public_result = command(work, task, ['/bin/bash', 'run.sh'], DATA / 'controls' / batch / (task + '-public.txt'), timeout=300)
        write(DATA / 'controls' / batch / (task + '-public.json'), public_result)
        if public_result['exit_code'] != 0:
            blocked[task] = {'variant': 'public-reference-command', 'observed': 'infrastructure_failure', 'result': str((DATA / 'controls' / batch / (task + '-public.json')).relative_to(ROOT))}
        else:
            qualified.append(task)
    write(DATA / 'controls.json', {'rows': rows, 'pass': len(qualified) == len(FILES), 'qualified_tasks': qualified, 'blocked_tasks': blocked})
    write(DATA / 'manifest.json', {'tasks': {t: {'bundle_files': inventory(HERE / 'tasks' / t), 'reference_files': inventory(HERE / 'reference' / t), 'grader_files': inventory(HERE / 'graders' / t)} for t in FILES}, 'protocol_sha256': evidence.sha(HERE / 'protocol.json'), 'controls_sha256': evidence.sha(DATA / 'controls.json')})
    print('QUALIFIED_TASKS', qualified, 'BLOCKED_TASKS', blocked, flush=True)

def freeze_inputs():
    manifest = load(DATA / 'manifest.json')
    evidence.require(manifest['protocol_sha256'] == evidence.sha(HERE / 'protocol.json'), 'protocol changed after qualification')
    evidence.require(load(DATA / 'controls.json').get('qualified_tasks') and manifest['controls_sha256'] == evidence.sha(DATA / 'controls.json'), 'no qualified task controls/frozen receipts')
    for task, entry in manifest['tasks'].items():
        for key, directory in [('bundle_files', 'tasks'), ('reference_files', 'reference'), ('grader_files', 'graders')]:
            evidence.require(inventory(HERE / directory / task) == entry[key], 'task/reference/grader changed after qualification')
    approval_path = DATA / 'preflight-approval.json'
    evidence.require(approval_path.exists(), 'independent pre-solver review required')
    approval = load(approval_path)
    evidence.require(approval['approved'] and approval['manifest_sha256'] == evidence.sha(DATA / 'manifest.json') and (approval['review_sha256'] == evidence.sha(HERE / 'preflight-review.md')), 'independent preflight does not match frozen task/control inputs')
    return manifest

@episode_guard(lambda: [DATA / 'runs'], writer=write)
def solve(task, model, replicate):
    allowance('solver')
    manifest = freeze_inputs()
    evidence.require(task in load(DATA / 'controls.json')['qualified_tasks'], 'family is not mechanically qualified')
    evidence.require(model in SOLVERS and task in FILES and (replicate in [1, 2, 3]), 'unknown cell')
    for p in (DATA / 'runs').glob('*/outcome.json'):
        previous = load(p)
        evidence.require((previous['task'], previous['model'], previous['replicate']) != (task, model, replicate), 'cell already attempted; failure is retained, no silent rerun')
    id_ = task + '-' + ('luna' if 'luna' in model else 'sol') + '-r' + str(replicate) + '-' + uuid.uuid4().hex[:8]
    folder = DATA / 'runs' / id_
    folder.mkdir(parents=True)
    base = {'episode_id': id_, 'task': task, 'model': model, 'replicate': replicate, 'started': now()}
    write(folder / 'outcome.json', {**base, 'status': 'running'})
    private = PRIVATE / id_
    private.mkdir(mode=448)
    work = private / 'work'
    shutil.copytree(HERE / 'tasks' / task, work)
    inputs = private / 'inputs'
    inputs.mkdir()
    shutil.copyfile(work / 'task.md', inputs / 'task.md')
    export(work, folder / 'start')
    versions = DATA / 'adapters'
    versions.mkdir(exist_ok=True)
    for path, raw in SOURCES.items():
        version = versions / (digest_bytes(raw) + '-' + path.name)
        if not version.exists():
            version.write_bytes(raw)
        evidence.require(evidence.sha(version) == digest_bytes(raw), 'adapter source archive drift')
    receipt = {'task': task, 'model': model, 'replicate': replicate, 'start_files': inventory(work), 'manifest_sha256': evidence.sha(DATA / 'manifest.json'), 'protocol_sha256': evidence.sha(HERE / 'protocol.json'), 'adapters': {str(p.relative_to(ROOT)): digest_bytes(raw) for p, raw in SOURCES.items()}, 'toolchain_sha256': evidence.sha(DATA / 'toolchain.json')}
    write(folder / 'inputs.json', receipt)
    service = None
    try:
        service = Service(work, private / 'runtime', model, folder / 'logs', inputs=inputs, proof_tools=task == 'JML1')
        write(folder / 'runtime.json', service.initialize())
        session = session_create(service)
        write(folder / 'session-start.json', session)
        run = run_cli(service, '/inputs/task.md', session['id'], folder / 'cli', 2700, model)
        evidence.require(run['event_types'].get('step_start', 0) > 0 and (not run['event_types'].get('error', 0)), 'CLI/provider failed to execute a normal solver episode; see retained CLI diagnostics')
        submitted = export(work, folder / 'candidate')
        write(folder / 'candidate.json', submitted)
        capture = capture_session(service, session['id'], folder)
        service.close()
        sanitize_episode(folder, service.secrets)
        service = None
        graded = grade(task, folder / 'candidate', folder / 'grading')
        result = {**base, 'status': 'finished', 'finished': now(), 'session_id': session['id'], 'model_selection': session['model'], 'candidate': submitted, 'run': run, 'capture': capture, 'verdict': graded['verdict'], 'grading_result': 'grading/result.json'}
        write(folder / 'outcome.json', result)
        evidence.seal(folder)
        print('SOLVER', id_, graded['verdict'], run['seconds'], flush=True)
        return result
    except BaseException as error:
        write(folder / 'outcome.json', {**base, 'status': 'failed', 'finished': now(), 'error_type': type(error).__name__, 'error': str(error), 'verdict': 'infrastructure_failure'})
        raise
    finally:
        if service:
            service.close()
            sanitize_episode(folder, service.secrets)
        if (folder / 'outcome.json').exists() and load(folder / 'outcome.json')['status'] != 'running':
            evidence.seal(folder)
