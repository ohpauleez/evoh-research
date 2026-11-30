#!/usr/bin/env python3
"""PIT setup is online; bounded mutation runs are network-disabled and use pristine exports."""
import collections
import json
import shutil
import xml.etree.ElementTree as ET
import time
import sys
import re
ET.register_namespace('', 'http://maven.apache.org/POM/4.0.0')
from revision2_support import CACHE, DATA, ROOT, export, run, write_json

VERSION = '1.30.2'
PLUGIN = f'''<plugin><groupId>org.pitest</groupId><artifactId>pitest-maven</artifactId><version>{VERSION}</version>
<dependencies><dependency><groupId>org.pitest</groupId><artifactId>pitest-junit5-plugin</artifactId><version>1.2.3</version></dependency></dependencies>
<configuration><threads>1</threads><outputFormats><param>XML</param></outputFormats><timestampedReports>false</timestampedReports>
<features><param>+CLASSLIMIT(limit[40])</param></features></configuration></plugin>'''


def main():
    if sys.argv[1:] == ['--repair-gson-classpath']:
        repair_gson(classpath=True)
        return
    if sys.argv[1:] == ['--repair-gson']:
        repair_gson()
        return
    results = []
    for repo, classes, tests in [('gson', 'com.google.gson.stream.*', 'com.google.gson.stream.*'),
                                  ('jackson-core', 'tools.jackson.core.json.*', 'tools.jackson.core.unittest.*')]:
        started = time.monotonic()
        folder = export(repo, 'pit-' + repo)
        module = folder / 'gson' if repo == 'gson' else folder
        pom = module / 'pom.xml'
        text = pom.read_text()
        assert '<plugins>' in text
        plugin = re.sub(r'<dependencies>.*?</dependencies>', '', PLUGIN, flags=re.S) if repo == 'gson' else PLUGIN
        pom.write_text(text.replace('<plugins>', '<plugins>' + plugin, 1))
        base = ['mvn' if repo == 'gson' else './mvnw', '-B', '-ntp', '-Dmaven.repo.local=' + str(CACHE)]
        setup = run('pit-' + repo + '-setup', base + ['org.apache.maven.plugins:maven-dependency-plugin:3.9.0:go-offline'], module, timeout=900)
        cmd = base + ['-o', 'test-compile', f'org.pitest:pitest-maven:{VERSION}:mutationCoverage',
                      '-DtargetClasses=' + classes, '-DtargetTests=' + tests]
        remaining = max(1, int(1800 - (time.monotonic() - started)))
        trial = run('pit-' + repo + '-mutations', cmd, module, timeout=remaining, offline=True)
        row = {'repository': repo, 'version': VERSION, 'setup': setup, 'trial': trial,
               'scope': {'targetClasses': classes, 'targetTests': tests, 'per_class_limit': 40},
               'decision': 'skip', 'mutants': []}
        files = list((module / 'target/pit-reports').rglob('mutations.xml'))
        if files:
            source = files[0]
            archive = DATA / 'pit' / (repo + '-mutations.xml')
            archive.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, archive)
            for mutation in ET.parse(source).getroot().findall('mutation'):
                row['mutants'].append({'status': mutation.get('status'), 'class': mutation.findtext('mutatedClass'),
                    'method': mutation.findtext('mutatedMethod'), 'line': mutation.findtext('lineNumber'),
                    'mutator': mutation.findtext('mutator'), 'killing_test': mutation.findtext('killingTest'),
                    'description': mutation.findtext('description')})
            row['counts'] = dict(collections.Counter(m['status'] for m in row['mutants']))
            row['mutation_types'] = dict(collections.Counter(m['mutator'] for m in row['mutants']))
            row['decision'] = 'accept-bounded-pool' if trial['exit_code'] == 0 else 'shortfall-partial-output'
            row['seconds_per_generated_mutant'] = trial['seconds'] / max(1, len(row['mutants']))
        row['filtering'] = 'Killed mutants are candidates, not validated hard tasks. Manually exclude trivial hints/equivalent or overlapping faults; survivors are not automatically equivalent.'
        row['total_elapsed_seconds'] = round(time.monotonic() - started, 3)
        results.append(row)
        write_json(DATA / 'pit-trial.json', results)
    print([(r['repository'], r['decision'], len(r['mutants'])) for r in results], flush=True)


def repair_gson(classpath=False):
    """Use the JUnit4 plugin for Gson's JUnit3/4 tests; preserve the failed auto-plugin trial."""
    from revision2_support import TOOLS
    module = TOOLS / 'revision2/pit-gson/gson'
    if classpath:
        pom = module / 'pom.xml'
        tree = ET.parse(pom)
        ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
        for plugin in tree.getroot().findall('.//m:plugin', ns):
            if plugin.findtext('m:artifactId', namespaces=ns) == 'pitest-maven':
                dependency = plugin.find('m:dependencies', ns)
                if dependency is not None:
                    plugin.remove(dependency)
        tree.write(pom, encoding='utf-8', xml_declaration=True)
    command = ['mvn', '-B', '-ntp', '-o', '-Dmaven.repo.local=' + str(CACHE),
        f'org.pitest:pitest-maven:{VERSION}:mutationCoverage', '-DtargetClasses=com.google.gson.stream.*',
        '-DtargetTests=com.google.gson.stream.*', '-Dverbose=true']
    if not classpath:
        command.append('-DtestPlugin=junit')
    row = run('pit-gson-classpath-fixed' if classpath else 'pit-gson-junit4-retry', command, module, timeout=900, offline=True)
    results = json.loads((DATA / 'pit-trial.json').read_text())
    record = results[0]
    record['classpath_retry' if classpath else 'retry'] = row
    files = list((module / 'target/pit-reports').rglob('mutations.xml'))
    if row['exit_code'] == 0 and files:
        source = files[0]
        shutil.copyfile(source, DATA / 'pit/gson-mutations.xml')
        record['mutants'] = [{'status': m.get('status'), 'class': m.findtext('mutatedClass'),
            'method': m.findtext('mutatedMethod'), 'line': m.findtext('lineNumber'),
            'mutator': m.findtext('mutator'), 'killing_test': m.findtext('killingTest'),
            'description': m.findtext('description')} for m in ET.parse(source).getroot().findall('mutation')]
        record['counts'] = dict(collections.Counter(m['status'] for m in record['mutants']))
        record['decision'] = 'accept-bounded-pool'
    write_json(DATA / 'pit-trial.json', results)


if __name__ == '__main__':
    main()
