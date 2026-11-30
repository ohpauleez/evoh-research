#!/usr/bin/env python3
"""Bounded modern-JDK framework and direct-replay trials; triggering tests stay unchanged."""
import csv
import hashlib
import json
import subprocess
import time
import os
import urllib.request
import xml.etree.ElementTree as ET
import sys
from pathlib import Path
from revision2_support import CACHE, DATA, ROOT, TOOLS, export, run as command_run, write_json

STARTED = None


def run(*args, **kwargs):
    """Clamp every subprocess to the shared two-hour trial deadline."""
    remaining = max(1, int(7200 - (time.monotonic() - STARTED)))
    kwargs['timeout'] = min(kwargs.get('timeout', 900), remaining)
    return command_run(*args, **kwargs)

POM = '''<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><groupId>evoh.replay</groupId><artifactId>replay</artifactId><version>1</version>
<properties><maven.compiler.release>8</maven.compiler.release></properties>
<dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><sourceDirectory>SOURCE</sourceDirectory><testSourceDirectory>TEST</testSourceDirectory><plugins>
<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.16.0</version></plugin>
<plugin><artifactId>maven-resources-plugin</artifactId><version>3.5.0</version></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.6.1</version><configuration><argLine>--add-opens java.base/java.lang=ALL-UNNAMED --add-opens java.base/java.util=ALL-UNNAMED --add-opens java.base/java.text=ALL-UNNAMED</argLine></configuration></plugin>
</plugins></build></project>'''


def main():
    global STARTED
    started = time.monotonic()
    STARTED = started
    if sys.argv[1:] == ['--repair-framework']:
        repair_framework()
        return
    framework = export('defects4j', 'defects4j-framework', '8c16da8230843cdc918eaf4ddb449637f02b83c6')
    results = {'jdk': 21, 'total_budget_seconds': 7200, 'framework': [], 'replay': []}
    # Bounded standard setup, then build/runtime-version policy changes only.
    results['setup'] = run('d4j-initialization', ['bash', 'init.sh'], framework, timeout=600)
    cpanm = TOOLS / 'revision2/cpanm'
    try:
        with urllib.request.urlopen('https://cpanmin.us', timeout=30) as response:
            cpanm.write_bytes(response.read())
        results['cpanm_sha256'] = hashlib.sha256(cpanm.read_bytes()).hexdigest()
        results['perl_setup'] = run('d4j-perl-setup', ['perl', str(cpanm), '--quiet', '--notest',
            '--mirror', 'https://cpan.metacpan.org', '--mirror-only', '--local-lib-contained', str(TOOLS / 'revision2/perl'),
            'DBI', 'DBD::CSV', 'JSON::Parse', 'String::Interpolate'], framework, timeout=600,
            extra_env={'PERL_CPANM_HOME': str(TOOLS / 'revision2/cpanm-home')})
        os.environ['PERL5LIB'] = str(TOOLS / 'revision2/perl/lib/perl5')
    except Exception as error:
        results['perl_setup_error'] = str(error)
    constants = framework / 'framework/core/Constants.pm'
    before = constants.read_text()
    assert 'if ($1 != 11)' in before
    constants.write_text(before.replace('if ($1 != 11)', 'if ($1 != 21 && $1 != 25)'))
    results['framework_build_policy'] = 'Version guard allows only JDK 21/25; source/target raised to 8 in disposable builds; test meaning unchanged.'
    for project in ('Gson', 'JacksonCore'):
        row = run('d4j-framework-' + project, ['perl', str(framework / 'framework/bin/defects4j'),
                    'checkout', '-p', project, '-v', '1b', '-w', str(TOOLS / 'revision2' / ('d4j-' + project))],
                  framework, timeout=300, offline=True,
                  extra_env={'D4J_TMP_DIR': str(TOOLS / 'revision2/d4j-tmp')})
        results['framework'].append(row)
        if row['exit_code'] == 0:
            bug = next(csv.DictReader((framework / f'framework/projects/{project}/active-bugs.csv').open()))
            trigger_file = framework / f'framework/projects/{project}/trigger_tests/1'
            selector = next(line[4:].strip() for line in trigger_file.read_text().splitlines() if line.startswith('--- '))
            observations = []
            for state in ('b', 'f'):
                dest = TOOLS / 'revision2' / ('d4j-' + project + '-' + state)
                checkout = run('d4j-framework-' + project + '-' + state + '-checkout',
                    ['perl', str(framework / 'framework/bin/defects4j'), 'checkout', '-p', project, '-v', '1' + state,
                     '-w', str(dest)], framework, timeout=300, offline=True)
                if checkout['exit_code'] != 0:
                    break
                for file in dest.rglob('*build.xml'):
                    text = file.read_text()
                    text = text.replace('source="1.6"', 'source="8"').replace('target="1.6"', 'target="8"')
                    text = text.replace('source="1.7"', 'source="8"').replace('target="1.7"', 'target="8"')
                    file.write_text(text)
                compiled = run('d4j-framework-' + project + '-' + state + '-compile',
                    ['perl', str(framework / 'framework/bin/defects4j'), 'compile', '-w', str(dest)], framework,
                    timeout=600, offline=True)
                tested = run('d4j-framework-' + project + '-' + state + '-test',
                    ['perl', str(framework / 'framework/bin/defects4j'), 'test', '-w', str(dest), '-t', selector],
                    framework, timeout=600, offline=True)
                report = dest / 'failing_tests'
                observations.append({'state': state, 'compile': compiled, 'test': tested,
                                     'failing_tests': report.read_text() if report.exists() else None})
            results.setdefault('framework_observations', []).append({'project': project, 'states': observations})
    # Up to five candidates per project; stop after first accepted candidate in each project.
    for project, repo in [('Gson', 'gson'), ('JacksonCore', 'jackson-core')]:
        rows = list(csv.DictReader((framework / f'framework/projects/{project}/active-bugs.csv').open()))[:5]
        for bug in rows:
            if time.monotonic() - started > 6500:
                results['shortfall'] = 'Total modern-JDK trial budget exhausted'
                break
            trigger_file = framework / f'framework/projects/{project}/trigger_tests/{bug["bug.id"]}'
            selectors = [line[4:].strip().replace('::', '#') for line in trigger_file.read_text().splitlines() if line.startswith('--- ')]
            trial = {'project': project, 'bug': bug, 'selectors': selectors, 'states': []}
            # Copy the exact fixed-version triggering class into both states; no assertion edits.
            fixed = export(repo, f'replay-{project}-{bug["bug.id"]}-fixed', bug['revision.id.fixed'])
            test_files = []
            for selector in selectors:
                relative = selector.split('#')[0].replace('.', '/') + '.java'
                matches = list(fixed.rglob(relative))
                if not matches:
                    trial['shortfall'] = 'Triggering class unavailable in fixed upstream revision'
                    break
                test_files.append(matches[0])
            if trial.get('shortfall'):
                results['replay'].append(trial)
                continue
            for state, commit in [('buggy', bug['revision.id.buggy']), ('fixed', bug['revision.id.fixed'])]:
                folder = fixed if state == 'fixed' else export(repo, f'replay-{project}-{bug["bug.id"]}-buggy', commit)
                module = folder / 'gson' if (folder / 'gson/src').exists() else folder
                source = 'src/main/java' if (module / 'src/main/java').exists() else 'src'
                test = 'src/test/java' if (module / 'src/test/java').exists() else 'test'
                for test_file in test_files:
                    target = folder / test_file.relative_to(fixed)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(test_file.read_bytes())
                # Build-settings-only modernization, persisted exactly for replay provenance.
                old_pom = module / 'pom.xml'
                metadata = ET.fromstring(old_pom.read_text())
                ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
                version = metadata.findtext('m:version', namespaces=ns) or 'unknown'
                group = metadata.findtext('m:groupId', namespaces=ns) or 'com.fasterxml.jackson.core'
                artifact = metadata.findtext('m:artifactId', namespaces=ns) or 'jackson-core'
                generated = []
                for template in module.rglob('PackageVersion.java.in'):
                    package = '.'.join(template.parent.relative_to(module / source).parts)
                    rendered = template.read_text().replace('@package@', package).replace('@projectversion@', version)
                    rendered = rendered.replace('@projectgroupid@', group).replace('@projectartifactid@', artifact)
                    generated_file = template.with_suffix('')
                    generated_file.write_text(rendered)
                    generated.append({'path': str(generated_file.relative_to(module)),
                                      'sha256': hashlib.sha256(rendered.encode()).hexdigest()})
                old_pom.write_text(POM.replace('SOURCE', source).replace('TEST', test))
                trial.setdefault('generated_build_sources', {})[state] = generated
                trial.setdefault('build_settings', {})[state] = hashlib.sha256((module / 'pom.xml').read_bytes()).hexdigest()
                trial['test_hashes'] = {str(p.relative_to(fixed)): hashlib.sha256(p.read_bytes()).hexdigest() for p in test_files}
                cmd = ['mvn', '-B', '-ntp', '-o', '-Dmaven.repo.local=' + str(CACHE), 'test', '-Dtest=' + ','.join(selectors)]
                trial['states'].append(run(f'd4j-replay-{project}-{bug["bug.id"]}-{state}', cmd, module, offline=True))
            expected_type = trigger_file.read_text().splitlines()[1].split(':', 1)[0]
            trial['expected_failure_type'] = expected_type
            before_text = (ROOT / trial['states'][0]['log']).read_text()
            trial['accepted'] = (len(trial['states']) == 2 and trial['states'][0]['stage'] == 'test-failure'
                                 and expected_type in before_text and trial['states'][1]['exit_code'] == 0)
            results['replay'].append(trial)
            write_json(DATA / 'defects4j-trial.json', results)
            if trial['accepted']:
                break
    results['elapsed_seconds'] = round(time.monotonic() - started, 3)
    accepted = [r for r in results['replay'] if r.get('accepted')]
    results['decision'] = 'accept-replay' if accepted else 'skip-both-routes'
    results['framework_decision'] = 'shortfall: required framework prerequisites unavailable' if all(r['exit_code'] != 0 for r in results['framework']) else 'requires-further-validation'
    write_json(DATA / 'defects4j-trial.json', results)
    print(results['decision'], 'accepted', len(accepted), 'historical bugs', flush=True)


def repair_framework():
    """Use the initialized framework; repair omitted generated Ant build settings only."""
    framework = TOOLS / 'revision2/defects4j-framework'
    os.environ['PERL5LIB'] = str(TOOLS / 'revision2/perl/lib/perl5')
    results = json.loads((DATA / 'defects4j-trial.json').read_text())
    observations = []
    for project in ('Gson', 'JacksonCore'):
        states = []
        selector = next(line[4:].strip() for line in (framework / f'framework/projects/{project}/trigger_tests/1').read_text().splitlines() if line.startswith('--- '))
        for state in ('b', 'f'):
            folder = TOOLS / 'revision2' / ('d4j-' + project + '-' + state)
            changed = []
            for file in folder.rglob('*build.xml'):
                original = file.read_text()
                revised = original.replace('source="1.6"', 'source="8"').replace('target="1.6"', 'target="8"')
                revised = revised.replace('source="1.7"', 'source="8"').replace('target="1.7"', 'target="8"')
                if revised != original:
                    file.write_text(revised)
                    changed.append(str(file.relative_to(folder)))
            compiled = run(f'd4j-framework-corrected-{project}-{state}-compile',
                ['perl', str(framework / 'framework/bin/defects4j'), 'compile', '-w', str(folder)], framework, timeout=600, offline=True)
            tested = run(f'd4j-framework-corrected-{project}-{state}-test',
                ['perl', str(framework / 'framework/bin/defects4j'), 'test', '-w', str(folder), '-t', selector], framework, timeout=600, offline=True)
            failing = folder / 'failing_tests'
            states.append({'state': state, 'changed_build_settings': changed, 'compile': compiled, 'test': tested,
                           'failing_tests': failing.read_text() if failing.exists() else None})
        accepted = states[0]['compile']['exit_code'] == 0 and bool(states[0]['failing_tests']) and states[1]['compile']['exit_code'] == 0 and states[1]['test']['exit_code'] == 0 and states[1]['failing_tests'] == ''
        observations.append({'project': project, 'states': states, 'accepted': accepted})
    results['corrected_framework_observations'] = observations
    results['framework_decision'] = 'accept-framework' if any(row['accepted'] for row in observations) else 'shortfall-framework'
    write_json(DATA / 'defects4j-trial.json', results)


if __name__ == '__main__':
    main()
