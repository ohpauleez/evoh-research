"""Current-tree path normalization preserves observations, format and source."""
import ast
import io
import json
from pathlib import Path
import sys
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from normalize_recorded_paths import normalize_bytes
from publication_privacy import PublicationError


class RecordedPathTests(unittest.TestCase):
    def test_json_format_and_nonpath_measurements_are_preserved(self):
        raw = b'{\n  "path": "/home/example/scratch/evoh/work/a",\n  "cost": 0.2500, "status": true\n}\n'
        clean = normalize_bytes(raw, "observation.json")
        self.assertIn(b'"cost": 0.2500, "status": true', clean)
        self.assertEqual(json.loads(clean)["path"], "${REPO_ROOT}/work/a")
        self.assertEqual(normalize_bytes(clean, "observation.json"), clean)

    def test_unavailable_jsonl_receipts_and_nul_logs_are_preserved(self):
        raw = b'[not captured]\n{"path":"/home/example/tool"}\n'
        clean = normalize_bytes(raw, "events.jsonl")
        self.assertTrue(clean.startswith(b'[not captured]\n'))
        log = b'output\x00/home/example/tool\n'
        clean = normalize_bytes(log, "compile.txt")
        self.assertIn(b'\x00', clean)
        self.assertNotIn(b'/home/example', clean)

    def test_recorded_python_remains_parseable_and_programmatic(self):
        raw = b'from pathlib import Path\nTOOL = Path("/home/example/bin/tool")\ntext = f"root /home/example/app {1}"\n'
        clean = normalize_bytes(raw, "runtime.py")
        ast.parse(clean)
        self.assertIn(b'Path.home()', clean)
        self.assertNotIn(b'/home/example', clean)
        self.assertEqual(normalize_bytes(clean, "runtime.py"), clean)

    def test_unrelated_bytecode_is_not_pruned(self):
        source = io.BytesIO()
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('run/inputs/qualify.py', 'pass\n')
            archive.writestr('run/inputs/__pycache__/qualify.cpython-312.pyc', b'\xffsynthetic')
        clean = normalize_bytes(source.getvalue(), "snapshot.zip")
        with zipfile.ZipFile(io.BytesIO(clean)) as archive:
            self.assertIn('run/inputs/__pycache__/qualify.cpython-312.pyc', archive.namelist())
        source = io.BytesIO()
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('run/__pycache__/orphan.cpython-312.pyc', b'\xff/home/example/run')
        with self.assertRaises(PublicationError):
            normalize_bytes(source.getvalue(), "snapshot.zip")

    def test_duplicate_and_colliding_embedded_keys_fail_closed(self):
        raw = b'{"path":"/home/example/p","path":"safe"}'
        with self.assertRaises(PublicationError):
            normalize_bytes(raw, 'observation.json')
        raw = json.dumps({'body': json.dumps({'/home/one/p': 1, '/home/two/p': 2})}).encode()
        with self.assertRaises(PublicationError):
            normalize_bytes(raw, 'observation.json')

    def test_recorded_temp_and_formatted_paths_are_executable(self):
        raw = b'from pathlib import Path\nROOT = Path("/tmp/old-run/cache")\ns = f"/home/example/app/{42}"\n'
        clean = normalize_bytes(raw, 'snapshot.py')
        self.assertNotIn(b'${TMP_ROOT}', clean)
        self.assertNotIn(b'${HOME}', clean)
        self.assertIn(b'gettempdir()', clean)
        scope = {}
        exec(compile(clean, 'synthetic snapshot', 'exec'), scope)
        self.assertTrue(scope['ROOT'].is_absolute())
        self.assertEqual(scope['s'], str(Path.home() / 'app/42'))


if __name__ == '__main__':
    unittest.main()
