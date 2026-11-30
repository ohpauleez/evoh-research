"""Read-only counterexamples must fail the full validator, even on unscored entries."""
import copy
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('validator', Path(__file__).with_name('validate-artifacts.py'))
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


class CommandValidation(unittest.TestCase):
    def test_candidate_and_excluded_commands_are_rejected(self):
        task_path = validator.DATA / 'task-manifest.json'
        hard_path = validator.DATA / 'revision2/hard-manifest.json'
        original = Path.read_text
        baseline = json.loads(task_path.read_text())
        for task_id, group in [('J03', 'tasks'), ('G08-hard', 'hard_variants')]:
            with self.subTest(task=task_id):
                changed = copy.deepcopy(baseline)
                task = next(t for t in changed[group] if t['id'] == task_id)
                task['visible_checks'] = ['mvn -o -Dmaven.repo.local=' + str(validator.ROOT / '.opencode/tooling/domain-selection/m2') + ' test']
                def read(path, *args, **kwargs):
                    if path == task_path:
                        return json.dumps(changed)
                    if path == hard_path:
                        return json.dumps({'tasks': changed['hard_variants']})
                    return original(path, *args, **kwargs)
                with patch.object(Path, 'read_text', read), patch.object(Path, 'write_text', side_effect=AssertionError('unexpected write')):
                    with self.assertRaisesRegex(AssertionError, 'Unsafe solver command on ' + task_id):
                        validator.validate_revision2()

    def test_standalone_hard_manifest_cannot_diverge(self):
        hard_path = validator.DATA / 'revision2/hard-manifest.json'
        original = Path.read_text
        changed = json.loads(hard_path.read_text())
        changed['tasks'][0]['visible_checks'] = ['mvn -Dmaven.repo.local=/unsafe compile']
        def read(path, *args, **kwargs):
            return json.dumps(changed) if path == hard_path else original(path, *args, **kwargs)
        with patch.object(Path, 'read_text', read), patch.object(Path, 'write_text', side_effect=AssertionError('unexpected write')):
            with self.assertRaisesRegex(AssertionError, 'Standalone hard manifest differs'):
                validator.validate_revision2()


if __name__ == '__main__':
    unittest.main()
