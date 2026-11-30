"""Portable solver templates and fixed, restricted recalibration commands."""
import shlex
import xml.etree.ElementTree as ET
from revision2_support import JAVA, TOOLS

ET.register_namespace('', 'http://maven.apache.org/POM/4.0.0')


def template(repo, selector=None, compile_only=False):
    args = ['-B', '-ntp', '-o']
    if repo == 'gson':
        args += ['-pl', 'gson', '-am']
    args += ['compile' if compile_only else 'test']
    if selector:
        args += ['-Dtest=' + selector, '-Dsurefire.failIfNoSpecifiedTests=false']
    return '"${MAVEN_HOME:?clean Maven installation required}/bin/mvn" ' + \
        '"-Dmaven.repo.local=${MAVEN_REPO:?sanitized cache required}" ' + shlex.join(args)


def build_profile(folder):
    """Use the audited publishing/test-obfuscation adaptation; compiler checks stay active."""
    ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
    for file in folder.rglob('pom.xml'):
        tree = ET.parse(file)
        parents = {child: parent for parent in tree.getroot().iter() for child in parent}
        changed = False
        for plugin in tree.getroot().findall('.//m:plugin', ns):
            if plugin.findtext('m:artifactId', namespaces=ns) in ('central-publishing-maven-plugin', 'proguard-maven-plugin'):
                parents[plugin].remove(plugin)
                changed = True
        if changed:
            tree.write(file, encoding='utf-8', xml_declaration=True)


def restricted_command(folder, repo, selector=None, compile_only=False):
    home = TOOLS / 'revision2/maven-home-answer-free'
    distributions = list(home.glob('wrapper/dists/apache-maven-3.9.11/*/bin/mvn'))
    if len(distributions) != 1:
        raise RuntimeError('Expected one audited Maven 3.9.11 installation')
    install = distributions[0].parent.parent
    cmd = ['bwrap', '--unshare-net']
    for path in ('/usr/bin', '/usr/share/maven', '/usr/share/java', '/usr/lib/jvm',
                 '/usr/lib/x86_64-linux-gnu', '/lib/x86_64-linux-gnu', '/bin', '/etc'):
        cmd += ['--ro-bind', path, path]
    cmd += ['--ro-bind-try', '/lib64', '/lib64', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp',
        '--dir', '/tmp/home', '--bind', str(folder), '/work',
        '--ro-bind', str(TOOLS / 'revision2/m2-answer-free'), '/cache', '--ro-bind', str(install), '/maven',
        '--setenv', 'HOME', '/tmp/home', '--setenv', 'MAVEN_USER_HOME', '/tmp/home/.m2',
        '--setenv', 'MAVEN_HOME', '/maven', '--setenv', 'MAVEN_REPO', '/cache',
        '--setenv', 'JAVA_HOME', str(JAVA), '--setenv', 'PATH', '/maven/bin:' + str(JAVA / 'bin') + ':/usr/bin:/bin',
        '--chdir', '/work', '/maven/bin/mvn', '-B', '-ntp', '-o', '-Dmaven.repo.local=/cache']
    if repo == 'gson':
        cmd += ['-pl', 'gson', '-am']
    cmd += ['compile' if compile_only else 'test']
    if selector:
        cmd += ['-Dtest=' + selector, '-Dsurefire.failIfNoSpecifiedTests=false']
    return cmd
