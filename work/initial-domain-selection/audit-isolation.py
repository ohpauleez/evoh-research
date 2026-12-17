#!/usr/bin/env python3
"""Inventory answer-bearing cache artifacts and trial minimal offline mounts outside the project."""
import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import json
import sys
import zipfile
import xml.etree.ElementTree as ET
ET.register_namespace('', 'http://maven.apache.org/POM/4.0.0')
from pathlib import Path
from revision2_support import CACHE, DATA, JAVA, PINS, ROOT, TOOLS, run, write_json


def answer_file(path):
    relative = path.relative_to(CACHE).as_posix()
    target_group = relative.startswith(('com/google/code/gson/', 'tools/jackson/', 'com/fasterxml/jackson/'))
    return target_group and (path.suffix in ('.jar', '.java', '.class') or 'sources' in path.name)


def inspect_archive(path):
    """Identify upstream implementation markers even when Maven coordinates/packages are shaded."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    markers = [name for name in names if name.endswith((
        '/jackson/core/Base64Variant.class', '/jackson/core/io/CharTypes.class',
        '/jackson/core/json/UTF8StreamJsonParser.class', '/jackson/core/json/UTF8JsonGenerator.class',
        '/gson/Gson.class', '/gson/stream/JsonReader.class', '/gson/stream/JsonWriter.class',
        'META-INF/maven/com.fasterxml.jackson.core/jackson-core/pom.properties',
        'META-INF/maven/com.google.code.gson/gson/pom.properties'))]
    return {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'implementation_markers': markers,
            'other_gson_named_entries': sum('/gson/' in name for name in names),
            'classification': 'upstream-implementation' if markers else 'no-recognized-upstream-implementation-markers'}


def main():
    removed = [str(p.relative_to(CACHE)) for p in CACHE.rglob('*') if p.is_file() and answer_file(p)]
    sanitized = TOOLS / 'revision2/m2-answer-free'
    repair = bool(sys.argv[1:])
    content_audit = '--strip-shaded' in sys.argv[1:]
    runtime_audit = '--strip-runtime' in sys.argv[1:]
    content_audit = content_audit or runtime_audit
    proguard = '--repair-proguard' in sys.argv[1:] or content_audit
    if not repair:
        sanitized.mkdir(parents=True, exist_ok=False)
        for source in CACHE.rglob('*'):
            if source.is_file() and not answer_file(source):
                dest = sanitized / source.relative_to(CACHE)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
    shaded_removed = []
    if content_audit:
        for archive in sorted(sanitized.rglob('*.jar')):
            inventory = inspect_archive(archive)
            if inventory['implementation_markers']:
                shaded_removed.append({'path': str(archive.relative_to(sanitized)), **inventory})
                archive.unlink()  # generated cache only; evaluator/shared tooling cache is preserved
    inventory = [{'path': str(archive.relative_to(sanitized)), **inspect_archive(archive)}
                 for archive in sorted(sanitized.rglob('*.jar'))]
    present = any(row['implementation_markers'] for row in inventory)
    runtime_home = TOOLS / 'maven-home'
    runtime_removed = []
    if runtime_audit:
        runtime_home = TOOLS / 'revision2/maven-home-answer-free'
        if not runtime_home.exists():
            shutil.copytree(TOOLS / 'maven-home', runtime_home)
        for jar in sorted(runtime_home.rglob('*.jar')):
            entry = inspect_archive(jar)
            if entry['implementation_markers']:
                runtime_removed.append({'path': str(jar.relative_to(runtime_home)), **entry})
                jar.unlink()  # shadow runtime only; installed Maven and evaluator tooling remain intact
    runtime_roots = [runtime_home, Path('/usr/bin'), Path('/usr/share/maven'), Path('/usr/share/java'),
                     Path('/usr/lib/jvm'), Path('/usr/lib/x86_64-linux-gnu'), Path('/lib64'), Path('/etc')]
    runtime_inventory = [{'path': str(jar), **inspect_archive(jar)}
        for root in runtime_roots
        for jar in sorted(root.rglob('*.jar'))]
    metadata_edits = []
    if repair:
        for pom in sanitized.rglob('*.pom'):
            if b'central-publishing-maven-plugin' in pom.read_bytes() or b'<ns0:project' in pom.read_bytes():
                if remove_publishing(pom):
                    metadata_edits.append(str(pom.relative_to(sanitized)))
    rows = []
    scratch = Path(os.environ.get('EVOH_TMP_ROOT') or tempfile.gettempdir()).expanduser()
    scratch.mkdir(parents=True, exist_ok=True)
    for repo in (('gson',) if proguard and not content_audit else ('gson', 'jackson-core')):
        with tempfile.TemporaryDirectory(prefix='evoh-offline-', dir=scratch) as directory:
            folder = Path(directory)
            data = subprocess.check_output(['git', '-C', str(ROOT / 'references/projects' / repo), 'archive', PINS[repo]])
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                archive.extractall(folder, filter='data')
            if repair:
                for pom in folder.rglob('pom.xml'):
                    remove_publishing(pom, proguard=proguard)
            command = ['bwrap', '--unshare-net',
                '--ro-bind', '/usr/bin', '/usr/bin',
                '--ro-bind', '/usr/share/maven', '/usr/share/maven',
                '--ro-bind', '/usr/share/java', '/usr/share/java',
                '--ro-bind', '/usr/lib/jvm', '/usr/lib/jvm',
                '--ro-bind', '/usr/lib/x86_64-linux-gnu', '/usr/lib/x86_64-linux-gnu',
                '--ro-bind', '/lib/x86_64-linux-gnu', '/lib/x86_64-linux-gnu',
                '--ro-bind-try', '/lib64', '/lib64', '--ro-bind', '/bin', '/bin', '--ro-bind', '/etc', '/etc',
                '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--dir', '/tmp/home',
                '--bind', str(folder), '/work', '--ro-bind', str(sanitized), '/cache',
                '--ro-bind', str(runtime_home), '/maven-home',
                '--setenv', 'HOME', '/tmp/home', '--setenv', 'MAVEN_USER_HOME', '/maven-home',
                '--setenv', 'JAVA_HOME', str(JAVA), '--setenv', 'PATH', str(JAVA / 'bin') + ':/usr/bin:/bin',
                '--chdir', '/work', 'mvn' if repo == 'gson' else './mvnw', '-B', '-ntp', '-o', '-Dmaven.repo.local=/cache']
            if repo == 'gson':
                command.extend(['-pl', 'gson', '-am', 'test', '-Dtest=JsonWriterTest', '-Dsurefire.failIfNoSpecifiedTests=false'])
            else:
                command.extend(['test', '-Dtest=Base64VariantTest'])
            prefix = 'isolation-minimal-runtime-' if runtime_audit else ('isolation-content-audited-' if content_audit else ('isolation-proguard-disabled-' if proguard else ('isolation-final-' if repair else 'isolation-')))
            row = run(prefix + repo, command, folder, timeout=900)
            row.update(network_disabled=True, workspace_outside_project=True, project_mounted=False,
                       cache_mounted='sanitized read-only', source_archive_sha256=hashlib.sha256(data).hexdigest())
            rows.append(row)
    result = {'removed_artifacts': removed, 'runs': rows,
        'build_cache_answer_free': False, 'sanitized_cache_contains_target_implementation_artifacts': present,
        'archive_inventory': inventory, 'shaded_removed': shaded_removed,
        'runtime_archive_inventory': runtime_inventory, 'runtime_removed': runtime_removed,
        'runtime_home': str(runtime_home),
        'solver_environment_contract': {
            'MAVEN_REPO': 'Sanitized implementation-free cache mounted outside the research repository (for example /cache)',
            'MAVEN_HOME': 'Clean Maven installation root containing bin/mvn, not the wrapper-cache home (for example /maven)',
            'MAVEN_USER_HOME': 'Ephemeral user/cache home distinct from the cleaned installation',
            'validation': 'Bind only audited artifacts; portable variables do not make an unsanitized directory safe'},
        'runtime_mount_whitelist': [str(root) for root in runtime_roots],
        'sanitized_cache_path': str(sanitized),
        'inventory_scope': 'All cache jars inspected for canonical/relocated upstream classes and embedded upstream Maven metadata; arbitrary obfuscation is not certified absent',
        'sanitized_cache_policy': 'Exclude all Gson/Jackson jars/classes/java/source archives; allow build metadata POMs',
        'answer_locations': ['references/papers/initial-domain-selection/', 'references/projects/gson/',
            'references/projects/jackson-core/', 'work/initial-domain-selection/data/fixtures/',
            'work/initial-domain-selection/data/revision2/fixtures/', 'work/initial-domain-selection/data/revision2/evaluator/',
            '.opencode/tooling/domain-selection/m2/ (including evaluator-only shaded PIT aggregator)',
            '.opencode/tooling/domain-selection/maven-home/ (original wrapper runtime includes Gson)',
            '.opencode/tooling/domain-selection/revision2/*.tar', '.opencode/tooling/domain-selection/revision2/migration/gson-2.10.1.jar'],
        'scope': 'Bounded offline build/visibility feasibility. Full controlled-solver implementation and final-test isolation remain baseline-design work.'}
    if repair:
        previous = json.loads((DATA / 'isolation-audit.json').read_text())
        result['shaded_removed'] = previous.get('shaded_removed', []) + result['shaded_removed']
        result['runtime_removed'] = previous.get('runtime_removed', []) + result['runtime_removed']
        if proguard and not content_audit:
            result['runs'].extend(row for row in previous['runs'] if row['id'].endswith('jackson-core') and row['exit_code'] == 0)
        result['initial_runs'] = previous.get('initial_runs', []) + previous['runs']
        result['build_metadata_edits'] = metadata_edits
        result['research_build_profile'] = ('Publishing extension disabled; Gson ProGuard test-obfuscation omitted for JsonWriter/JavaTime probes only; main/test Java sources unchanged; full ProGuard-dependent suites need a separate private tool-cache stage'
            if proguard else 'Publishing-only extension removed from disposable POMs/cache metadata; main and test Java sources unchanged')
    write_json(DATA / 'isolation-audit.json', result)


def remove_publishing(path, proguard=False):
    """Remove the publishing-only extension without restoring answer-bearing implementation jars."""
    before = path.read_bytes()
    tree = ET.fromstring(before)
    ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
    parents = {child: parent for parent in tree.iter() for child in parent}
    removed = False
    for plugin in tree.findall('.//m:plugin', ns):
        artifact = plugin.findtext('m:artifactId', namespaces=ns)
        if artifact == 'central-publishing-maven-plugin' or (proguard and artifact == 'proguard-maven-plugin'):
            parents[plugin].remove(plugin)
            removed = True
    if removed or b'<ns0:project' in before:
        ET.ElementTree(tree).write(path, encoding='utf-8', xml_declaration=True)
        return True
    return False


if __name__ == '__main__':
    main()
