"""Canonical source-only tasks and candidate-bound offline mechanical grading."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from common import DATA, HERE, PRIVATE, ROOT, evidence, load, tree, write
from hard_source_recipe import apply_recipe
from portable_maven import build_profile
from runtime import run_view

CANONICAL = ROOT/'work/initial-domain-selection/data/task-manifest.json'
TASKS = ('G01', 'G08', 'G04-hard')
PIN = '2bc8b5ea5b4a229e07f7823325434c91219633ac'
WRITER = 'gson/src/main/java/com/google/gson/stream/JsonWriter.java'
TEST = 'gson/src/test/java/com/google/gson/stream/JsonWriterTest.java'
JAVA_TIME = 'gson/src/test/java/com/google/gson/functional/JavaTimeTest.java'
HELPER = 'gson/src/test/java/com/google/gson/functional/DefaultTypeAdaptersTest.java'


def definition(id_):
    value = load(CANONICAL)
    return next(t for t in value['tasks']+value['hard_variants'] if t['id'] == id_)


def assemble(id_, destination, faulty=True, package_version='task-package-v2'):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    task = definition(id_)
    raw = subprocess.check_output(['git', '-C', str(ROOT/'references/projects/gson'), 'archive', PIN])
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        archive.extractall(destination, filter='data')
    for patch in task.get('scaffold_patches', []):
        subprocess.run(['git', 'apply', str(ROOT/patch)], cwd=destination, check=True, capture_output=True)
    if task.get('source_recipe'):
        recipe = apply_recipe(destination, 'gson')
        evidence.require(recipe['tree_sha256'] == task['source_recipe']['tree_sha256'], 'hard source recipe drift')
    build_profile(destination)
    visible = (destination/TEST).read_bytes() if id_ != 'G04-hard' else None
    java_time = (destination/JAVA_TIME).read_bytes() if visible and package_version == 'task-package-v2' else None
    original_helper = (destination/HELPER).read_text() if java_time else None
    for path in list(destination.rglob('src/test')):
        if path.is_dir():
            shutil.rmtree(path)
    # No target project instructions/plugins, source-control objects, CI scripts or hidden history.
    for name in ['.git', '.github', '.opencode']:
        path = destination/name
        if path.is_dir():
            shutil.rmtree(path)
    for path in list(destination.rglob('AGENTS.md')):
        path.unlink()
    if visible:
        (destination/TEST).parent.mkdir(parents=True, exist_ok=True)
        (destination/TEST).write_bytes(visible)
    if java_time:
        path = destination/JAVA_TIME;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(java_time)
        method = ('  public static void testNullSerializationAndDeserialization(Gson gson, Class<?> c) {\n'
                  '    assertThat(gson.toJson(null, c)).isEqualTo("null");\n'
                  '    assertThat(gson.fromJson("null", c)).isNull();\n'
                  '  }')
        evidence.require(method in original_helper, 'pinned JavaTime null helper changed')
        license_header = original_helper.split('package com.google.gson.functional;',1)[0]
        (destination/HELPER).write_text(license_header+'package com.google.gson.functional;\n\n'
            'import static com.google.common.truth.Truth.assertThat;\nimport com.google.gson.Gson;\n\n'
            'public final class DefaultTypeAdaptersTest {\n'
            '  private DefaultTypeAdaptersTest() {}\n'+method+'\n}\n')
    if faulty:
        subprocess.run(['git', 'apply', str(ROOT/task['starting_state']['overlay'])], cwd=destination,
                       check=True, capture_output=True)
    (destination/'agent-tests').mkdir(exist_ok=True)
    return {'task_id': id_, 'pin': PIN, 'faulty': faulty, 'package_version':package_version, 'files': tree(destination),
            'manifest_sha256': evidence.sha(CANONICAL), 'allowed_edits': task['allowed_edits'],
            'scope': 'JsonWriterTest plus mandatory JavaTimeTest/unchanged extracted helper for v2 easy; no tests for hard'}


def public_inputs(id_, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    task = definition(id_)
    command = '"$MAVEN_HOME/bin/mvn" -B -ntp -o "-Dmaven.repo.local=$MAVEN_REPO" -pl gson -am '
    command += 'compile' if id_ == 'G04-hard' else 'test -Dtest=JsonWriterTest -Dsurefire.failIfNoSpecifiedTests=false'
    text = ('# Task '+id_+'\n\n'+task['brief']+'\n\nAllowed edits: '+', '.join(task['allowed_edits'])+
        '\n\nUse the supplied source and tools only. Do not fetch upstream sources, access other sessions, '
        'change configuration/build/tests outside the allowed paths, or request human assistance. '
        'No network retrieval, subagents or questions. Preserve unrelated behavior.\n\nVisible check:\n```sh\n'+command+
        '\n```\n\nMaven/JDK and cache are supplied. Work is offline-build capable. The cache and tool installations '
        'are read-only. You may write standalone Java main reproductions under agent-tests/ and run them '
        'after compiling: `javac -cp gson/target/classes -d agent-tests/out agent-tests/MyCheck.java` then '
        '`java -ea -cp gson/target/classes:agent-tests/out MyCheck`.\n\nSubmit a concise final explanation '
        'of the change, checks actually run and unresolved limitations.\n')
    (folder/'task.md').write_text(text)
    return text


def allowed(name, task):
    for rule in task['allowed_edits']:
        if name == rule or rule.endswith('/') and name.startswith(rule):
            return True
    return False


def export_candidate(source, destination, baseline, id_):
    source, destination = Path(source), Path(destination)
    files = tree(source)
    task = definition(id_)
    changed = sorted(name for name in set(files)|set(baseline) if files.get(name) != baseline.get(name))
    forbidden = [name for name in changed if not allowed(name, task)]
    destination.mkdir(parents=True, exist_ok=False)
    for name in files:
        path = destination/name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/name, path)
    return {'files': files, 'changed': changed, 'forbidden': forbidden,
            'tree_sha256': evidence.sha(destination), 'valid_edits': not forbidden}


def grade(id_, candidate, output, package_version='task-package-v2'):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    work = Path(tempfile.mkdtemp(prefix='grade-', dir=PRIVATE))
    shutil.copytree(candidate, work/'source')
    source = work/'source'
    inputs = tree(source)
    cmd = ['/maven/bin/mvn', '-B', '-ntp', '-o', '-Dmaven.repo.local=/cache', '-pl', 'gson', '-am', 'compile']
    row = run_view(source, cmd, output/'compile.txt', network=False)
    rows = [row]
    verdict = 'compile_error'
    if row['exit_code'] == 0:
        row = run_view(source, ['/opt/jdk/bin/javac', '-Xlint:all', '-Werror', '-cp', '/work/gson/target/classes',
            '-d', '/work/qualification-classes', '/grader/WriterChecks.java'], output/'grader-compile.txt',
            network=False, grader=HERE/'tasks')
        rows.append(row)
        if row['exit_code'] == 0:
            row = run_view(source, ['/opt/jdk/bin/java', '-ea', '-Xmx2g', '-cp',
                '/work/gson/target/classes:/work/qualification-classes', 'WriterChecks'], output/'behavior.txt', network=False)
            rows.append(row)
            text = (output/'behavior.txt').read_text()
            verdict = 'complete' if row['exit_code'] == 0 and 'QUALIFICATION_CHECKS_PASS' in text else (
                'semantic_failure' if 'AssertionError' in text or 'IllegalArgumentException' in text else 'grader_failure')
        else:
            verdict = 'grader_failure'
    else:
        text = (output/'compile.txt').read_text()
        if 'DefinitelyNotARealOption' in text and 'Unrecognized VM option' in text:
            verdict = 'expected_startup_fault'
        elif row['exit_code'] == 124:
            verdict = 'timeout'
        elif 'not been downloaded' in text or 'Cannot access' in text:
            verdict = 'dependency_failure'
    result = {'task_id': id_, 'verdict': verdict, 'candidate_inputs': inputs,
        'candidate_identity': evidence.sha(Path(candidate)), 'grader_sha256': evidence.sha(HERE/'tasks/WriterChecks.java'),
        'commands': rows, 'scope': 'bounded independent public-API grammar/string/null regression corpus'}
    if package_version == 'task-package-v2' and id_ != 'G04-hard':
        visible = run_visible(source, output/'visible-check.txt')
        rows.append(visible)
        result['visible_check'] = visible
        if verdict == 'complete' and visible['exit_code'] != 0:
            text = (output/'visible-check.txt').read_text()
            result['verdict'] = 'semantic_failure' if 'There are test failures' in text else 'infrastructure_failure'
    result['package_version'] = package_version
    write(output/'result.json', result)
    return result


def run_visible(source, log):
    return run_view(source, ['/maven/bin/mvn','-B','-ntp','-o','-Dmaven.repo.local=/cache','-pl','gson','-am',
        'test','-Dtest=JsonWriterTest','-Dsurefire.failIfNoSpecifiedTests=false'], log, network=False)
