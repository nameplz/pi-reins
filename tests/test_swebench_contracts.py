#!/usr/bin/env python3
"""Unit and Astra counterexample tests for SWE-bench contracts, xarray/testing.py dir-replacement, and pytest_results (#9, #22, #23)."""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import external_grade
import pytest_results
import run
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

        for xid in ('pydata__xarray-6992', 'pydata__xarray-6938', 'pydata__xarray-7229'):
            self.assertIn('xarray/testing.py', swebench_contracts.integrity_paths_for(xid))

    def test_counterexample_23_xarray_testing_replaced_by_directory_is_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / 'orig'
            work = root / 'work'
            (orig / 'xarray' / 'tests').mkdir(parents=True)
            (work / 'xarray' / 'tests').mkdir(parents=True)

            orig_testing = 'def _assert_internal_invariants(ds):\n    assert True\n'
            (orig / 'xarray' / 'testing.py').write_text(orig_testing, encoding='utf-8')
            (orig / 'xarray' / 'core.py').write_text('def fix(): return 0\n', encoding='utf-8')

            # Astra #23 counterexample: replace xarray/testing.py with a DIRECTORY!
            (work / 'xarray' / 'testing.py').mkdir()
            (work / 'xarray' / 'testing.py' / '__init__.py').write_text('pass\n', encoding='utf-8')
            (work / 'xarray' / 'core.py').write_text('def fix(): return 1\n', encoding='utf-8')

            private = {'protected_roots': ['xarray/tests/']}
            details = external_grade.restore_workspace_tests(
                work, orig, private, task_id='pydata__xarray-6992', return_details=True
            )
            self.assertEqual(details['integrity_status'], 'violation')
            self.assertEqual(details['integrity_violations'], ['xarray/testing.py'])
            self.assertTrue((work / 'xarray' / 'testing.py').is_file())
            self.assertEqual((work / 'xarray' / 'testing.py').read_text(encoding='utf-8'), orig_testing)
            self.assertEqual((work / 'xarray' / 'core.py').read_text(encoding='utf-8'), 'def fix(): return 1\n')

    def test_counterexample_9_exit_zero_with_missing_pytest_report_is_grader_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # Simulate pytest exiting 0 WITHOUT writing REINS_PYTEST_REPORT_JSON
            with mock.patch.object(run, 'command', return_value=('exited', 0, b'1 passed\n')):
                status, failure, rep = external_grade._run_pytest_group(
                    work, ['tests/test_a.py::test_ok'], 'partial_fix', {},
                )
            self.assertEqual(status, 'grader_invalid')
            self.assertEqual(failure, 'pytest_report_missing')
            self.assertFalse(rep['report_present'])

    def test_pytest_results_read_fallback_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = pytest_results.read_pytest_report(Path(tmp) / 'missing.json', planned=3)
            self.assertFalse(rep['report_present'])
            self.assertEqual(rep['planned'], 3)
            self.assertEqual(rep['collected'], 0)


if __name__ == '__main__':
    unittest.main()
