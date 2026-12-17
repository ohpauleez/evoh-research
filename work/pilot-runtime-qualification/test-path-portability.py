"""Offline path-discovery and namespace controls; never starts an OpenCode service."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import runtime
from qualify import namespace_probe_code


class PortableRuntimePaths(unittest.TestCase):
    def minimal_view(self, root, workspace, java=None):
        if java is None:
            java = root/'jdk'
            (java/'bin').mkdir(parents=True)
            (java/'release').write_text('JAVA_VERSION="21.0.1"\n')
            for name in ('java', 'javac'):
                tool = java/'bin'/name
                tool.write_text('#!/bin/sh\nexit 0\n')
                tool.chmod(0o755)
        for directory in (java, root/'maven', root/'cache'):
            if not directory.is_dir():
                directory.mkdir()
        with mock.patch.multiple(runtime, JAVA=java, CACHE=root/'cache', OPENCODE=Path('/usr/bin/true')), \
                mock.patch.object(runtime, 'maven_install', return_value=root/'maven'):
            return runtime.base_view(workspace, network=False)

    def test_explicit_binary_overrides_path_lookup(self):
        with tempfile.TemporaryDirectory() as name:
            binary = Path(name)/'installation with spaces/opencode'
            with mock.patch.dict(os.environ, {'OPENCODE_BIN': str(binary)}), \
                    mock.patch.object(runtime.shutil, 'which', return_value='/usr/bin/other-opencode'):
                self.assertEqual(runtime.opencode_binary(), binary.resolve())

    def test_binary_uses_path_then_current_home(self):
        with tempfile.TemporaryDirectory() as name, \
                mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(runtime.Path, 'home', return_value=Path(name)):
            with mock.patch.object(runtime.shutil, 'which', return_value=str(Path(name)/'bin/opencode')):
                self.assertEqual(runtime.opencode_binary(), Path(name)/'bin/opencode')
            with mock.patch.object(runtime.shutil, 'which', return_value=None):
                self.assertEqual(runtime.opencode_binary(), Path(name)/'.npm-packages/bin/opencode')

    def test_binary_mount_does_not_mount_its_parent_or_home(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            binary = root/'host-home/tools/opencode'
            with mock.patch.object(runtime, 'OPENCODE', binary), \
                    mock.patch.object(runtime, 'validate_jdk'), \
                    mock.patch.object(runtime, 'maven_install', return_value=root/'maven'):
                view = runtime.base_view(root/'workspace')
            mounts = [view[i+1:i+3] for i, arg in enumerate(view) if arg in ('--bind', '--ro-bind')]
            self.assertIn([str(binary), '/opt/opencode'], mounts)
            self.assertIn([str(root/'workspace'), '/work'], mounts)
            self.assertNotIn([str(binary.parent), str(binary.parent)], mounts)
            self.assertNotIn([str(root/'host-home'), str(root/'host-home')], mounts)
            self.assertIn('/home/solver', view)

    def test_runtime_requires_the_selected_jdk_only_when_building_a_view(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            with mock.patch.object(runtime, 'JAVA', root/'missing'), self.assertRaisesRegex(RuntimeError, 'JDK missing'):
                runtime.base_view(root/'workspace')
            java = root/'wrong-major'
            (java/'bin').mkdir(parents=True)
            (java/'release').write_text('JAVA_VERSION="25.0.1"\n')
            for tool in ('java', 'javac'):
                path = java/'bin'/tool
                path.write_text('#!/bin/sh\nexit 0\n')
                path.chmod(0o755)
            with mock.patch.object(runtime, 'JAVA', java), self.assertRaisesRegex(RuntimeError, 'required JDK 21, found 25'):
                runtime.base_view(root/'workspace')

    def test_system_python_probe_ignores_the_callers_python_environment(self):
        metadata = {'stdlib': '/usr/lib/python3.99', 'platstdlib': '/usr/lib/python3.99',
                    'multiarch': 'aarch64-linux-gnu', 'libdir': '/usr/lib/aarch64-linux-gnu'}
        with mock.patch.object(runtime.subprocess, 'run', return_value=mock.Mock(stdout=json.dumps(metadata))) as run:
            self.assertEqual(runtime.system_python_config.__wrapped__(), metadata)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:4], ['/usr/bin/python3', '-I', '-S', '-c'])
        self.assertEqual(run.call_args.kwargs['env'], runtime.clean_host_env())
        self.assertTrue(run.call_args.kwargs['check'])

    def test_python_mounts_follow_version_and_architecture_without_broadening(self):
        metadata = {'stdlib': '/usr/lib/python3.99', 'platstdlib': '/usr/lib/python3.99',
                    'multiarch': 'aarch64-linux-gnu', 'libdir': '/usr/lib/aarch64-linux-gnu'}
        paths = runtime.python_runtime_paths(metadata)
        self.assertIn(Path('/usr/lib/python3.99'), paths)
        self.assertIn(Path('/usr/lib/aarch64-linux-gnu'), paths)
        self.assertIn(Path('/lib/aarch64-linux-gnu'), paths)
        self.assertEqual(paths.count(Path('/usr/lib/python3.99')), 1)
        for broad in ('/', '/usr', '/usr/lib', '/lib', '/etc', '/home'):
            self.assertNotIn(Path(broad), paths)
        metadata.update(multiarch=None, libdir='/usr/lib64', stdlib='/usr/lib64/python3.99', platstdlib='/usr/lib64/python3.99')
        self.assertIn(Path('/usr/lib64'), runtime.python_runtime_paths(metadata))
        for changes in ({'stdlib': '/usr/lib'}, {'stdlib': '/home/synthetic/python3.99'}, {'multiarch': '../outside'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                runtime.python_runtime_paths(dict(metadata, **changes))

    def test_selected_jdk_mounts_only_its_linked_configuration_files(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            java, etc = root/'vendor-jdk', root/'etc'
            (java/'conf').mkdir(parents=True)
            (java/'lib/security').mkdir(parents=True)
            (etc/'vendor-jdk').mkdir(parents=True)
            actual = etc/'vendor-jdk/java.security'
            actual.write_text('fixture security properties')
            alias = etc/'vendor-jdk/current.security'
            alias.symlink_to(actual)
            (java/'conf/java.security').symlink_to(alias)
            (java/'lib/security/java.security').symlink_to(alias)
            (java/'conf/internal.properties').write_text('inside selected JDK')
            (java/'conf/internal-link').symlink_to(java/'conf/internal.properties')
            unrelated = etc/'other-jdk.properties'
            unrelated.write_text('not selected')
            self.assertEqual(runtime.java_config_mounts(java, config_root=etc), [(str(actual), str(alias))])
            (java/'conf/external-directory').symlink_to(etc/'vendor-jdk', target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'refusing a broad mount'):
                runtime.java_config_mounts(java, config_root=etc)

    @unittest.skipUnless(shutil.which('bwrap'), 'bwrap not installed')
    def test_actual_minimal_view_runs_system_python_and_keeps_host_canaries_hidden(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            workspace = root/'workspace'
            workspace.mkdir()
            canary = root/'host-only'
            canary.write_text('not mounted')
            prefix = self.minimal_view(root, workspace)
            mounts = [prefix[i+1:i+3] for i, arg in enumerate(prefix) if arg in ('--bind', '--ro-bind')]
            for broad in ('/', '/usr', '/usr/lib', '/lib', '/etc', '/home', str(Path.home())):
                self.assertFalse(any(source == broad for source, _ in mounts), broad)
            code = ('import ctypes,json,pathlib,sqlite3,ssl,sysconfig; '
                    'print(json.dumps({"stdlib":sysconfig.get_path("stdlib"),'
                    '"host_hidden":not pathlib.Path('+repr(str(canary))+').exists()}))')
            result = subprocess.run(prefix+['/usr/bin/python3', '-I', '-S', '-c', code], env=runtime.clean_host_env(),
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            observed = json.loads(result.stdout)
            self.assertTrue(observed['host_hidden'])
            self.assertEqual(observed['stdlib'], runtime.system_python_config()['stdlib'])

    @unittest.skipUnless(shutil.which('bwrap') and (runtime.JAVA/'bin/java').is_file(), 'bwrap or selected JDK missing')
    def test_selected_java_configuration_works_in_minimal_view(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            workspace = root/'workspace'
            workspace.mkdir()
            (workspace/'Probe.java').write_text(
                'import javax.net.ssl.SSLContext; import java.security.Security; '
                'class Probe { public static void main(String[] args) throws Exception { '
                'SSLContext.getDefault(); if(Security.getProviders().length == 0) throw new Error(); '
                'System.out.println("JAVA_CONFIG_OK"); }}')
            java = runtime.JAVA
            prefix = self.minimal_view(root, workspace, java=java)
            result = subprocess.run(prefix+['/opt/jdk/bin/java', '/work/Probe.java'], env=runtime.clean_host_env(),
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('JAVA_CONFIG_OK', result.stdout)
            for source, destination in runtime.java_config_mounts(java):
                self.assertTrue(Path(source).is_file())
                self.assertNotEqual(destination, '/etc')

    @unittest.skipUnless(shutil.which('bwrap'), 'bwrap not installed')
    def test_namespace_canary_passes_isolated_and_fails_if_exposed(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            workspace = root/'workspace'
            workspace.mkdir()
            (workspace/'inside-canary').write_text('inside')
            home_canary, tmp_canary = root/'host-home-canary', root/'host-tmp-canary'
            home_canary.write_text('host home')
            tmp_canary.write_text('host temporary files')
            code = namespace_probe_code(home_canary, tmp_canary)
            prefix = self.minimal_view(root, workspace)
            command = ['/usr/bin/python3', '-c', code]
            isolated = subprocess.run(prefix+command, capture_output=True, text=True, timeout=30)
            self.assertEqual(isolated.returncode, 0, isolated.stderr)
            self.assertTrue(all(json.loads(isolated.stdout).values()))
            for canary, field in ((home_canary, 'home_hidden'), (tmp_canary, 'host_tmp_hidden')):
                with self.subTest(field=field):
                    exposed = subprocess.run(prefix+['--ro-bind', str(canary), str(canary)]+command,
                                             capture_output=True, text=True, timeout=30)
                    self.assertNotEqual(exposed.returncode, 0)
                    self.assertFalse(json.loads(exposed.stdout)[field])


if __name__ == '__main__':
    unittest.main()
