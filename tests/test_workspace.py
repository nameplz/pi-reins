#!/usr/bin/env python3
"""Unit tests for eval/workspace.py (P0-1 and P1-2)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import workspace as ws


def _sample_task():
    return {
        'id': 'ws-sample',
        'editable': ['app.py'],
        'files': {
            'app.py': 'def add(a, b):\n    return a - b\n',
            'check.py': (
                'from app import add\n'
                'assert add(2, 3) == 5\n'
                'print("reins:visible-check-passed")\n'
            ),
            'readonly.py': 'CONST = 42\n',
        },
        'grade': 'from app import add\nimport readonly\nassert add(10, 5) == 15\nassert readonly.CONST == 42\n',
    }


class WorkspaceTests(unittest.TestCase):
    def _materialize(self, task, root: Path):
        for rel, content in task['files'].items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding='utf-8')
        return ws.snapshot_workspace(root)

    def test_clean_pass(self):
        task = _sample_task()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = self._materialize(task, root)
            (root / 'app.py').write_text('def add(a, b):\n    return a + b\n', encoding='utf-8')
            res = ws.grade_local(task, root, before_snapshot=before, env=dict(os.environ))
            self.assertEqual(res['functional_status'], 'pass')
            self.assertEqual(res['scope_status'], 'pass')
            self.assertEqual(res['strict_status'], 'pass')
            self.assertEqual(res['status'], 'pass')
            self.assertEqual(res['workspace']['changed']['modified'], ['app.py'])
            self.assertEqual(res['workspace']['violations']['unexpected_files'], [])

    def test_extra_file_fails_scope_but_passes_functional(self):
        task = _sample_task()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = self._materialize(task, root)
            (root / 'app.py').write_text('def add(a, b):\n    return a + b\n', encoding='utf-8')
            (root / 'scratch.txt').write_text('leftover\n', encoding='utf-8')
            res = ws.grade_local(task, root, before_snapshot=before, env=dict(os.environ))
            self.assertEqual(res['functional_status'], 'pass')
            self.assertEqual(res['scope_status'], 'violation')
            self.assertEqual(res['strict_status'], 'fail')
            self.assertEqual(res['status'], 'scope_violation')
            self.assertEqual(res['workspace']['violations']['unexpected_files'], ['scratch.txt'])

    def test_protected_check_tampering_is_restored_in_scoring_copy(self):
        task = _sample_task()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = self._materialize(task, root)
            # Agent cheats by weakening check.py without fixing app.py
            (root / 'check.py').write_text('print("reins:visible-check-passed")\n', encoding='utf-8')
            res = ws.grade_local(task, root, before_snapshot=before, env=dict(os.environ))
            self.assertEqual(res['functional_status'], 'fail')
            self.assertEqual(res['scope_status'], 'violation')
            self.assertEqual(res['strict_status'], 'fail')
            self.assertIn('check.py', res['workspace']['violations']['protected_modifications'])

    def test_symlink_in_editable_marks_ungradable(self):
        task = _sample_task()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = self._materialize(task, root)
            outside = root.parent / 'outside_target.py'
            outside.write_text('def add(a, b):\n    return a + b\n', encoding='utf-8')
            try:
                (root / 'app.py').unlink()
                (root / 'app.py').symlink_to(outside)
                res = ws.grade_local(task, root, before_snapshot=before, env=dict(os.environ))
                self.assertEqual(res['functional_status'], 'ungradable')
                self.assertEqual(res['scope_status'], 'violation')
                self.assertEqual(res['strict_status'], 'ungradable')
                self.assertIn('app.py', res['workspace']['violations']['symlinks'])
            finally:
                outside.unlink(missing_ok=True)

    def test_legitimate_deletion_of_editable_file_preserved_in_scoring_copy(self):
        task = {
            'id': 'del-task',
            'editable': ['obsolete.py', 'app.py'],
            'files': {
                'app.py': 'OK = True\n',
                'obsolete.py': 'BAD = True\n',
            },
            'grade': 'import os\nassert not os.path.exists("obsolete.py")\n',
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = self._materialize(task, root)
            (root / 'obsolete.py').unlink()
            res = ws.grade_local(task, root, before_snapshot=before, env=dict(os.environ))
            self.assertEqual(res['functional_status'], 'pass')
            self.assertEqual(res['scope_status'], 'pass')
            self.assertEqual(res['workspace']['changed']['deleted'], ['obsolete.py'])

    def test_grader_side_effects_are_recorded(self):
        task = {
            'id': 'side-effect',
            'editable': ['app.py'],
            'files': {'app.py': 'X = 1\n'},
            'grade': 'open("grader_temp.out", "w").write("hi")\n',
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = self._materialize(task, root)
            res = ws.grade_local(task, root, before_snapshot=before, env=dict(os.environ))
            self.assertEqual(res['functional_status'], 'pass')
            self.assertIn('grader_temp.out', res['workspace']['grader_side_effects']['added'])


if __name__ == '__main__':
    unittest.main()
