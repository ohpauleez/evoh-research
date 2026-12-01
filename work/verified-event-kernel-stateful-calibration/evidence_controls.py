#!/usr/bin/env python3
"""Exercise evidence rejection using copied/tampered runs, without changing accepted artifacts."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import qualify
import verify
from provenance import archive_run, unpack_run, input_files

RUN = Path(sys.argv.pop(1)).resolve()


class EvidenceControls(unittest.TestCase):
    def test_existing_run_is_verified_without_writes(self):
        before = {str(p): verify.sha(p) for p in RUN.rglob('*') if p.is_file()}
        verify.verify_run(RUN, require_integrity=False)
        after = {str(p): verify.sha(p) for p in RUN.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_changed_inputs_and_logs_are_rejected(self):
        for name in ('inputs/src/StateKernel.java', 'inputs/test/Reference.java',
                     'inputs/test/HistoryTest.java', 'inputs/pom.xml', 'inputs/qualify.py',
                     'mutants/owner/src/StateKernel.java', 'esc.txt'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                target = Path(temporary)/RUN.name
                shutil.copytree(RUN, target)
                file = target/name
                file.write_text(file.read_text()+'\nchanged\n')
                with self.assertRaises(ValueError):
                    verify.verify_run(target, require_integrity=False)

    def test_failed_latest_cannot_select_prior_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'data').mkdir()
            (root/'data/latest.json').write_text(json.dumps(dict(run_id=RUN.name, status='FAILED')))
            with patch.object(verify, 'HERE', root), patch.object(sys, 'argv', ['verify.py']):
                with self.assertRaisesRegex(ValueError, 'latest attempt did not pass'):
                    verify.main()

    def test_early_failure_replaces_previous_latest_and_archives_outcome(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'data').mkdir()
            (root/'data/latest.json').write_text(json.dumps(dict(run_id='prior-success', status='PASS')))
            with patch.object(qualify, 'HERE', root), patch.object(qualify, 'TOOLS', root/'tools'), \
                 patch.object(qualify.Run, 'proof', side_effect=RuntimeError('injected early failure')), \
                 patch.object(qualify.Run, 'toolchain'), \
                 patch.object(qualify, 'format_sources'), \
                 patch.object(sys, 'argv', ['qualify.py', 'proof']):
                with self.assertRaisesRegex(RuntimeError, 'injected early failure'):
                    qualify.main()
            latest = json.loads((root/'data/latest.json').read_text())
            self.assertEqual('FAILED', latest['status'])
            self.assertNotEqual('prior-success', latest['run_id'])
            run = root/'data/runs'/latest['run_id']
            self.assertEqual('FAILED', json.loads((run/'outcome.json').read_text())['status'])
            self.assertTrue((run/'evidence-manifest.json').is_file())

    def test_format_and_initialization_failure_invalidate_previous_success(self):
        original_freeze = qualify.Run.freeze
        for stage in ('formatter', 'initialization'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root/'data').mkdir()
                (root/'data/latest.json').write_text(json.dumps(dict(run_id='prior-success', status='PASS')))
                def initialize(attempt):
                    if stage == 'initialization':
                        raise OSError('injected initialization failure')
                    return original_freeze(attempt)
                with patch.object(qualify, 'HERE', root), patch.object(qualify, 'TOOLS', root/'tools'), \
                     patch.object(qualify, 'format_sources', side_effect=RuntimeError('injected formatter failure') if stage == 'formatter' else None), \
                     patch.object(qualify.Run, 'freeze', autospec=True, side_effect=initialize), \
                     patch.object(sys, 'argv', ['qualify.py', 'qualify']):
                    with self.assertRaises((RuntimeError, OSError)):
                        qualify.main()
                latest = json.loads((root/'data/latest.json').read_text())
                self.assertEqual('FAILED', latest['status'])
                self.assertNotEqual('prior-success', latest['run_id'])
                run = root/'data/runs'/latest['run_id']
                self.assertEqual('FAILED', json.loads((run/'outcome.json').read_text())['status'])
                self.assertTrue((run/'evidence-manifest.json').exists())
                with patch.object(verify, 'HERE', root), patch.object(sys, 'argv', ['verify.py']):
                    with self.assertRaisesRegex(ValueError, 'latest attempt did not pass'):
                        verify.main()

    def test_real_formatter_launch_failure_keeps_attempt_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'data').mkdir()
            with patch.object(qualify, 'HERE', root), patch.object(qualify, 'TOOLS', root/'tools'), \
                 patch.object(qualify.subprocess, 'run', side_effect=OSError('injected formatter launch failure')), \
                 patch.object(sys, 'argv', ['qualify.py', 'qualify']):
                with self.assertRaisesRegex(OSError, 'formatter launch failure'):
                    qualify.main()
            latest = json.loads((root/'data/latest.json').read_text())
            run = root/'data/runs'/latest['run_id']
            receipt = json.loads((run/'formatter.json').read_text())
            self.assertIn('formatter launch failure', receipt['error'])
            self.assertTrue((run/'formatter.txt').exists())
            self.assertEqual('FAILED', latest['status'])

    def test_relocated_archive_needs_no_original_tool_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)/'different-host'/RUN.name
            shutil.copytree(RUN, target)
            original = verify.sha
            def local_hash(path):
                Path(path).resolve().relative_to(target.resolve())
                return original(path)
            with patch.object(verify, 'sha', side_effect=local_hash), \
                 patch.object(verify.shutil, 'which', side_effect=AssertionError('unexpected host tool lookup')):
                result = verify.verify_run(target, require_integrity=False)
            self.assertFalse(result['tools_checked'])

    def test_frozen_collaborator_and_specification_edits_are_rejected(self):
        baseline = json.loads((RUN/'input-manifest.json').read_text())
        for name in ('src/Scheduler.java', 'test/Reference.java', 'src/Shadow.jml'):
            candidate = dict(baseline, **{name:'changed'})
            with self.assertRaisesRegex(ValueError, 'frozen collaborator'):
                qualify.check_edits(baseline, candidate, ['src/StateKernel.java'])
        candidate = dict(baseline, **{'src/StateKernel.java':'candidate'})
        self.assertEqual({'src/StateKernel.java'}, qualify.check_edits(baseline, candidate, ['src/StateKernel.java']))

    def test_proof_rejection_requires_expected_method_and_obligation(self):
        definition = dict(method='cancel', obligations=['Postcondition'])
        summary = '\nTimeout: 0\nError: 0\nInfeasible: 0\nSkipped: 0\n'
        proper = 'verify: assertion (Postcondition) in method cancel'+summary
        self.assertFalse(qualify.expected_rejection(dict(exit_code=6), 'verify: assertion (LoopInvariant) in method minimum'+summary, definition))
        self.assertFalse(qualify.expected_rejection(dict(exit_code=124), proper, definition))
        self.assertFalse(qualify.expected_rejection(dict(exit_code=6), proper+'\nTimeout: 1', definition))
        self.assertTrue(qualify.expected_rejection(dict(exit_code=6), proper, definition))

    def test_domain_contract_weakening_is_rejected(self):
        source = (RUN/'inputs/src/StateKernel.java').read_text()
        with self.assertRaisesRegex(ValueError, 'frozen semantic'):
            qualify.check_surface(source, source.replace('now >= 0', 'true'))
        with self.assertRaisesRegex(ValueError, 'frozen semantic'):
            qualify.check_surface(source, source.replace('private final', 'final', 1))
        for candidate in (source.replace('public int scheduleAt', '/*@ requires false; @*/ public int scheduleAt'),
                          source.replace('public int scheduleAt', '/*@ requires time != 123456789; @*/ public int scheduleAt'),
                          source.replace('/*@ nullable @*/', ''),
                          source.replace('public int scheduleAt', '//@ requires false;\n public int scheduleAt'),
                          source.replace('public int scheduleAt', '@org.jmlspecs.annotation.NonNull public int scheduleAt')):
            with self.subTest(candidate=candidate[:50]), self.assertRaises(ValueError):
                qualify.check_surface(source, candidate)

    def test_byte_preserving_archive_round_trip(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary)/'run.zip'
            archive_run(RUN, archive)
            copied = unpack_run(archive, Path(temporary)/'extracted')
            verify.verify_run(copied, require_integrity=False)

    def test_relative_and_absolute_candidate_roots_have_same_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'src').mkdir()
            (root/'src/Core.java').write_text('class Core {}')
            absolute = input_files(root)
            with contextlib.chdir(root):
                self.assertEqual(absolute, input_files(Path('.')))

    def test_legacy_formatter_receipt_location(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'inputs/data').mkdir(parents=True)
            receipt = dict(exit_code=0, preserved=True, before={}, after={})
            (root/'inputs/data/format.json').write_text(json.dumps(receipt))
            self.assertEqual(receipt, verify.formatter_receipt(root))


if __name__ == '__main__':
    unittest.main()
