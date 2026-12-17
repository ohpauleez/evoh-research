"""Offline discovery matrix for the independent A, B and research helper copies."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
HELPERS = [ROOT/'prototypes/evoh-a/core/java_tools.py', ROOT/'prototypes/evoh-b/core/java_tools.py',
           ROOT/'work/support/java_tools.py']


def load(path):
    spec = importlib.util.spec_from_file_location('tested_java_tools', path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, 'dont_write_bytecode', True):
        spec.loader.exec_module(module)
    return module


def fake_jdk(root, name, major):
    home = root/'installations'/name
    (home/'bin').mkdir(parents=True)
    (home/'release').write_text(f'JAVA_VERSION="{major}.0.1"\n')
    for tool in ('java', 'javac', 'jfr'):
        path = home/'bin'/tool
        version = f'openjdk version "{major}.0.1"' if tool == 'java' else f'{tool} {major}.0.1'
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
        path.chmod(0o755)
    return home


class JavaDiscovery(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root/'path bin'
        self.bin.mkdir()
        self.env = mock.patch.dict(os.environ, {'HOME': str(self.root/'home'), 'PATH': str(self.bin)}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_missing_java_is_import_safe_and_fails_only_when_required(self):
        for path in HELPERS:
            with self.subTest(helper=path):
                module = load(path)
                with mock.patch.object(module.subprocess, 'run', side_effect=AssertionError('unexpected tool execution')):
                    self.assertEqual(module.jdk_home(21), self.root/'home/.local/share/evoh/jdks/21')
                    self.assertEqual(module.jdk_home(25, env_vars=('JAVA25_HOME',)), self.root/'home/.local/share/evoh/jdks/25')
                with self.assertRaisesRegex(RuntimeError, 'JDK 21 not found'):
                    module.jdk_home(21, required=True)
                with self.assertRaisesRegex(FileNotFoundError, 'jfr not found'):
                    module.java_tool('jfr')

    def test_path_symlinks_and_adjacent_major_selection(self):
        java21 = fake_jdk(self.root, 'vendor twenty one', 21)
        java25 = fake_jdk(self.root, 'vendor twenty five', 25)
        (self.bin/'javac').symlink_to(java25/'bin/javac')
        (self.bin/'jfr').symlink_to(java25/'bin/jfr')
        for path in HELPERS:
            with self.subTest(helper=path):
                module = load(path)
                self.assertEqual(module.jdk_home(21, required=True), java21)
                self.assertEqual(module.jdk_home(25, required=True), java25)
                self.assertEqual(module.java_tool('jfr'), java25/'bin/jfr')

    def test_explicit_overrides_win_and_invalid_ones_never_fall_back(self):
        java21 = fake_jdk(self.root, 'jdk21', 21)
        java25 = fake_jdk(self.root, 'jdk25', 25)
        (self.bin/'javac').symlink_to(java21/'bin/javac')
        with mock.patch.dict(os.environ, {'EVOH_JAVA21_HOME': str(java21), 'JAVA_HOME': str(java25), 'JAVA25_HOME': str(java25)}):
            for path in HELPERS:
                with self.subTest(helper=path):
                    module = load(path)
                    self.assertEqual(module.jdk_home(21, required=True), java21)
                    self.assertEqual(module.jdk_home(25, env_vars=('JAVA25_HOME',), required=True), java25)
                    self.assertEqual(module.java_tool('jfr'), java21/'bin/jfr')
                    with self.assertRaisesRegex(RuntimeError, 'required JDK 21, found 25'):
                        module.jdk_home(21, home=java25, required=True)
        missing = self.root/'configured but missing'
        with mock.patch.dict(os.environ, {'JAVA_HOME': str(missing)}):
            for path in HELPERS:
                with self.subTest(helper=path):
                    module = load(path)
                    self.assertEqual(module.jdk_home(21), missing)
                    with self.assertRaisesRegex(RuntimeError, 'JDK missing'):
                        module.jdk_home(21, required=True)
                    with self.assertRaises(FileNotFoundError):
                        module.java_tool('jfr')

    def test_wrong_path_major_is_not_mislabeled_as_twenty_one(self):
        java25 = fake_jdk(self.root, 'only jdk25', 25)
        (self.bin/'javac').symlink_to(java25/'bin/javac')
        for path in HELPERS:
            with self.subTest(helper=path):
                module = load(path)
                self.assertEqual(module.jdk_home(21), self.root/'home/.local/share/evoh/jdks/21')
                with self.assertRaisesRegex(RuntimeError, 'JDK 21 not found'):
                    module.jdk_home(21, required=True)

    def test_documented_home_relative_location_can_hold_an_installed_jdk(self):
        java21 = fake_jdk(self.root, 'staged installation', 21)
        configured = self.root/'home/.local/share/evoh/jdks/21'
        configured.parent.mkdir(parents=True)
        java21.rename(configured)
        for path in HELPERS:
            with self.subTest(helper=path):
                module = load(path)
                self.assertEqual(module.jdk_home(21, required=True), configured)
                self.assertEqual(module.java_tool('jfr'), configured/'bin/jfr')

    def test_no_release_metadata_is_probed_only_at_use(self):
        java21 = fake_jdk(self.root, 'metadata absent', 21)
        (java21/'release').unlink()
        (self.bin/'javac').symlink_to(java21/'bin/javac')
        for path in HELPERS:
            with self.subTest(helper=path):
                module = load(path)
                with mock.patch.object(module.subprocess, 'run', side_effect=AssertionError('import-time probe')):
                    module.jdk_home(21)
                self.assertEqual(module.jdk_home(21, required=True), java21)

    def test_unrelated_prototype_imports_do_not_require_java(self):
        for package in ('evoh-a', 'evoh-b'):
            with self.subTest(package=package):
                code = 'import core.cli; import core.tasks; from core.java_tools import jdk_home; assert not (jdk_home(21)/"bin/javac").exists()'
                if package == 'evoh-b':
                    code += '; import core.task_spec'
                env = dict(os.environ, EVOH_ISOLATED_CONFIG='1', PYTHONDONTWRITEBYTECODE='1')
                result = subprocess.run([sys.executable, '-c', code], cwd=ROOT/'prototypes'/package, env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_work_adapters_import_without_java_and_honor_scratch_override(self):
        modules = [('work/pilot-runtime-qualification/common.py', 'evoh-runtime-qualification'),
                   ('work/verified-event-kernel-feasibility/run-checks.py', ''),
                   ('work/verified-event-kernel-stateful-calibration/qualify.py', ''),
                   ('work/capability-frontier-calibration/frontier.py', 'evoh-capability-frontier'),
                   ('work/concurrency-grader-audit/audit.py', 'concurrency-grader-audit')]
        for relative, private_name in modules:
            with self.subTest(module=relative):
                path = ROOT/relative
                code = ('import importlib.util,sys,pathlib; p=pathlib.Path(sys.argv[1]); sys.path.insert(0,str(p.parent)); '
                        's=importlib.util.spec_from_file_location("adapter",p); m=importlib.util.module_from_spec(s); '
                        's.loader.exec_module(m); assert not hasattr(m,"JAVA") or not (m.JAVA/"bin/javac").exists(); '
                        'assert not hasattr(m,"PRIVATE") or m.PRIVATE==pathlib.Path(sys.argv[2])/sys.argv[3]')
                scratch = self.root/'configured scratch'
                result = subprocess.run([sys.executable, '-c', code, str(path), str(scratch), private_name],
                                        env=dict(os.environ, EVOH_TMP_ROOT=str(scratch), PYTHONDONTWRITEBYTECODE='1'),
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_one_off_learning_replay_uses_configurable_scratch_without_provider_work(self):
        path = ROOT/'work/evoh-p-track/p4b_pilot/learning_check.py'
        scratch = self.root/'learning scratch'
        code = ('import importlib.util,sys,pathlib; p=pathlib.Path(sys.argv[1]); '
                's=importlib.util.spec_from_file_location("learning",p); m=importlib.util.module_from_spec(s); '
                's.loader.exec_module(m); result=m.replay({},m.AdmissionPolicy()); assert result["decisions"]==[]; '
                'scratch=pathlib.Path(sys.argv[2]); assert scratch.is_dir() and not list(scratch.iterdir())')
        result = subprocess.run([sys.executable, '-c', code, str(path), str(scratch)],
                                env=dict(os.environ, EVOH_TMP_ROOT=str(scratch), PYTHONDONTWRITEBYTECODE='1'),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_feasibility_compatibility_commands_use_the_selected_java25(self):
        java25 = fake_jdk(self.root, 'selected java25', 25)
        with mock.patch.dict(os.environ, {'JAVA25_HOME': str(java25)}):
            adapter = load(ROOT/'work/verified-event-kernel-feasibility/run-checks.py')
        commands = adapter.compatibility_commands(self.root/'classes', [self.root/'Source.java'])
        self.assertEqual([row[1][0] for row in commands], [java25/'bin/javac', java25/'bin/java'])
        with mock.patch.object(adapter, 'JAVA25', fake_jdk(self.root, 'wrong major', 21)), \
                self.assertRaisesRegex(RuntimeError, 'required JDK 25, found 21'):
            adapter.compatibility_commands(self.root/'classes', [])

    def test_stateful_compatibility_uses_the_same_selected_java25(self):
        java21 = fake_jdk(self.root, 'stateful java21', 21)
        java25 = fake_jdk(self.root, 'stateful java25', 25)
        source = ROOT/'work/verified-event-kernel-stateful-calibration/qualify.py'
        with mock.patch.dict(os.environ, {'JAVA_HOME': str(java21), 'JAVA25_HOME': str(java25)}), \
                mock.patch.object(sys, 'path', [str(source.parent), *sys.path]):
            adapter = load(source)
        run = adapter.Run.__new__(adapter.Run)
        run.work, run.snapshot = self.root/'working', self.root/'snapshot'
        run.work.mkdir()
        calls = []
        run.command = lambda name, argv: (calls.append(argv) or {'exit_code': 0}, '')
        run.compatibility()
        self.assertEqual([argv[0] for argv in calls], [java25/'bin/javac', java25/'bin/java'])
        calls.clear()
        with mock.patch.object(adapter, 'JAVA25', java21), self.assertRaisesRegex(RuntimeError, 'required JDK 25, found 21'):
            run.compatibility()
        self.assertFalse(calls)


if __name__ == '__main__':
    unittest.main()
