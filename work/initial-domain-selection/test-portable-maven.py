"""Verify real shell expansion and fail-closed variable bindings without invoking Maven."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from portable_maven import template


class PortableCommands(unittest.TestCase):
    def test_paths_and_selectors_expand_as_single_arguments(self):
        scratch = Path(os.environ.get('EVOH_TMP_ROOT') or tempfile.gettempdir()).expanduser()
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='maven command ', dir=scratch) as name:
            folder = Path(name)
            binary = folder / 'clean installation/bin/mvn'
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$ARGS_FILE"\n')
            binary.chmod(0o755)
            output = folder / 'arguments.txt'
            env = dict(os.environ, MAVEN_HOME=str(binary.parent.parent), MAVEN_REPO=str(folder / 'cache with spaces'), ARGS_FILE=str(output))
            result = subprocess.run(['/bin/sh', '-c', template('gson', 'Revision2ProbeTest#testValue')], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = output.read_text().splitlines()
            self.assertIn('-Dmaven.repo.local=' + env['MAVEN_REPO'], args)
            self.assertIn('-Dtest=Revision2ProbeTest#testValue', args)
            self.assertFalse(any('${' in arg for arg in args))

    def test_required_binding_is_not_silently_defaulted(self):
        env = dict(os.environ)
        env.pop('MAVEN_HOME', None)
        env.pop('MAVEN_REPO', None)
        result = subprocess.run(['/bin/sh', '-c', template('gson', compile_only=True)], env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('required', result.stderr)


if __name__ == '__main__':
    unittest.main()
