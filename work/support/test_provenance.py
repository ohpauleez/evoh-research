"""Logical tool-location regressions; no evidence or archived measurements are rewritten."""
from pathlib import Path
import tempfile
import unittest

from provenance import input_paths, tool_location


class ToolLocations(unittest.TestCase):
    def test_new_evaluator_closures_include_shared_java_discovery(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root/'support').mkdir()
            for filename in ('provenance.py', 'java_tools.py'):
                (root/'support'/filename).write_text('# fixture shared source\n')
            closure = input_paths(root)
            self.assertEqual(closure['support/java_tools.py'], root/'support/java_tools.py')

    def test_known_root_keeps_relative_artifact_location(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self.assertEqual(tool_location(root/'jdk/bin/java', {'java': root/'jdk'}),
                             {'root': 'java', 'path': 'bin/java'})

    def test_unknown_root_preserves_rejection_without_disclosing_host_path(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            location = tool_location(root/'private-account/tool/bin/java', {'java': root/'jdk'})
            self.assertEqual(location, {'root': 'external', 'path': '<unmapped-tool>'})
            self.assertFalse(Path(location['path']).is_absolute())
            self.assertNotIn('private-account', str(location))

    def test_symlink_is_resolved_and_sibling_prefix_is_not_a_logical_root(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root/'jdk').mkdir()
            (root/'alias').symlink_to(root/'jdk', target_is_directory=True)
            self.assertEqual(tool_location(root/'alias/bin/java', {'java': root/'jdk'}),
                             {'root': 'java', 'path': 'bin/java'})
            self.assertEqual(tool_location(root/'jdk-other/bin/java', {'java': root/'jdk'})['root'], 'external')


if __name__ == '__main__':
    unittest.main()
