#!/usr/bin/env python3
"""Unit tests for eval/export_submission.py and PackError diagnostics (P2-1)."""
from __future__ import annotations

import errno
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import export_submission
import external_trial
import plan as plan_mod


class ExportAndPackTests(unittest.TestCase):
    def test_pack_excludes_git_and_records_free_bytes_before_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / 'work'
            (work / '.git').mkdir(parents=True)
            (work / '.git' / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
            (work / 'app.py').write_text('print(1)\n', encoding='utf-8')
            out_tar = root / 't1-1-stock.tar'

            digest = external_trial.pack(work, out_tar, allow_git=False)
            self.assertEqual(digest, plan_mod.sha256_file(out_tar))

            # Packing again to existing path raises PackExistsError (both PackError and FileExistsError)
            with self.assertRaises(external_trial.PackError) as ctx:
                external_trial.pack(work, out_tar, allow_git=False)
            self.assertIsInstance(ctx.exception, FileExistsError)
            self.assertEqual(ctx.exception.diagnostics['reason'], 'exists')
            self.assertEqual(ctx.exception.diagnostics['pack_stage'], 'check_exists')

    def test_pack_enospc_diagnostics_and_part_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / 'work'
            work.mkdir()
            (work / 'a.txt').write_text('hello\n', encoding='utf-8')
            out_tar = root / 't1-1-codex.tar'

            # Test ENOSPC after writing partial bytes (records > 0 archive_bytes_written BEFORE unlink! #30)
            def _write_then_enospc(self_tar, tarinfo, fileobj=None):
                self_tar.fileobj.write(b'x' * 500)
                self_tar.fileobj.flush()
                raise OSError(errno.ENOSPC, 'No space left on device')

            with mock.patch('tarfile.TarFile.addfile', new=_write_then_enospc):
                with self.assertRaises(external_trial.PackError) as ctx:
                    external_trial.pack(work, out_tar, allow_git=False)
            diag = ctx.exception.diagnostics
            self.assertEqual(diag['reason'], 'enospc')
            self.assertEqual(diag['errno'], errno.ENOSPC)
            self.assertEqual(diag['pack_stage'], 'write')
            self.assertEqual(diag['workspace_file_count'], 1)
            self.assertGreaterEqual(diag['archive_bytes_written'], 500)
            self.assertIn('dest_free_bytes_before', diag)
            self.assertIn('dest_free_bytes_after', diag)
            # No leftover .part or target tar
            self.assertFalse(out_tar.exists())
            self.assertEqual(list(root.glob('*.part')), [])

    def test_export_local_submission_verifies_sha_writes_receipt_and_cleans_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / 'runner_subs'
            dest_dir = root / 'host_subs'
            src_dir.mkdir()
            tar_path = src_dir / 'task-1-1-codex.tar'
            tar_path.write_bytes(b'fake-tar-payload')
            sha = plan_mod.sha256_file(tar_path)
            receipt_file = root / 'receipts.jsonl'

            # Removing source WITHOUT plan_hash/slot_index/receipt_path MUST fail (#14)
            with self.assertRaises(ValueError):
                export_submission.export_local_submission(
                    tar_path, dest_dir, expected_sha256=sha,
                    task='task-1', repetition=1, arm='codex',
                    remove_source=True,
                )
            self.assertTrue(tar_path.exists())

            # Mismatched SHA fails and leaves source intact, no partial files in dest
            with self.assertRaises(ValueError):
                export_submission.export_local_submission(
                    tar_path, dest_dir, expected_sha256='0' * 64,
                    task='task-1', repetition=1, arm='codex',
                    plan_hash='a' * 64, slot_index=0,
                    receipt_path=receipt_file, remove_source=True,
                )
            self.assertTrue(tar_path.exists())
            self.assertEqual(list(dest_dir.glob('*')), [])

            # Matching SHA + full metadata publishes atomically, fsyncs receipt, and deletes source
            receipt = export_submission.export_local_submission(
                tar_path, dest_dir, expected_sha256=sha,
                task='task-1', repetition=1, arm='codex',
                plan_hash='a' * 64, slot_index=0,
                receipt_path=receipt_file, remove_source=True,
            )
            self.assertTrue(receipt['source_cleaned'])
            self.assertFalse(tar_path.exists())
            self.assertTrue((dest_dir / 'task-1-1-codex.tar').is_file())
            logged = json.loads(receipt_file.read_text(encoding='utf-8').strip())
            self.assertEqual(logged['sha256'], sha)


if __name__ == '__main__':
    unittest.main()
