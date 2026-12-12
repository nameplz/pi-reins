#!/usr/bin/env python3
"""Unit tests for SWE-bench public contracts, xarray/testing.py protection, and pytest_results (P1-4, P1-5)."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import external_grade
import pytest_results
import swebench_contracts


class SweBenchContractsAndIntegrityTests(unittest.TestCase):
    def test_all_five_dev_contracts_are_valid_python_and_patches(self):
        expected_ids = {
            'pytest-dev__pytest-10356',
            'pylint-dev__pylint-8898',
            'pydata__xarray-6992',
            'pydata__xarray-6938',
            'pydata__xarray-7229',
        }
        self.assertEqual(set(swebench_contracts.PUBLIC_CONTRACTS), expected_ids)
        for task_id in expected_ids:
            path, body = swebench_contracts.PUBLIC_CONTRACTS[task_id]
            ast.parse(body, filename=path)
            patch, tests = swebench_contracts.contract_patch(task_id)
            self.assertEqual(tests, [path])
            self.assertIn(f'diff --git a/{path} b/{path}', patch)

        # xarray tasks must all protect xarray/testing.py
        for xid in ('pydata__xarray-6992', 'pydata__xarray-6938', 'pydata__xarray-7229'):
            self.assertIn('xarray/testing.py', swebench_contracts.integrity_paths_for(xid))

    def test_restore_workspace_tests_detects_and_restores_xarray_testing_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / 'orig'
            work = root / 'work'
            (orig / 'xarray' / 'tests').mkdir(parents=True)
            (work / 'xarray' / 'tests').mkdir(parents=True)

            orig_testing = 'def _assert_internal_invariants(ds):\n    assert all(k in ds._variables for k in ds._coord_names)\n'
            (orig / 'xarray' / 'testing.py').write_text(orig_testing, encoding='utf-8')
            (orig / 'xarray' / 'core.py').write_text('def fix(): return 0\n', encoding='utf-8')

            # Submission weakens xarray/testing.py AND edits xarray/core.py
            (work / 'xarray' / 'testing.py').write_text('def _assert_internal_invariants(ds):\n    pass\n', encoding='utf-8')
            (work / 'xarray' / 'core.py').write_text('def fix(): return 1\n', encoding='utf-8')

            private = {'protected_roots': ['xarray/tests/']}
            details = external_grade.restore_workspace_tests(
                work, orig, private, task_id='pydata__xarray-6992', return_details=True
            )
            self.assertEqual(details['integrity_status'], 'violation')
            self.assertEqual(details['integrity_violations'], ['xarray/testing.py'])
            # Original xarray/testing.py is restored, while source edit in xarray/core.py is preserved
            self.assertEqual((work / 'xarray' / 'testing.py').read_text(encoding='utf-8'), orig_testing)
            self.assertEqual((work / 'xarray' / 'core.py').read_text(encoding='utf-8'), 'def fix(): return 1\n')

    def test_pytest_results_read_fallback_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = pytest_results.read_pytest_report(Path(tmp) / 'missing.json', planned=3)
            self.assertFalse(rep['report_present'])
            self.assertEqual(rep['planned'], 3)
            self.assertEqual(rep['collected'], 0)


if __name__ == '__main__':
    unittest.main()
