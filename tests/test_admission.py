#!/usr/bin/env python3
"""Unit tests for eval/admission.py and run.py --admission pre-OAuth gate (P2-5)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import admission


class AdmissionGateTests(unittest.TestCase):
    def test_offline_admission_gates_pass_without_holdout_or_live_calls(self):
        receipt = admission.run_admission(skip_unit_tests=True)
        self.assertTrue(receipt['admitted'], json.dumps(receipt, indent=2))
        self.assertFalse(receipt['holdout_touched'])
        self.assertEqual(receipt['live_model_calls'], 0)
        for gate_name in ('docker_hygiene', 'dev_fixtures_schema', 'contracts_and_integrity', 'pricing_and_plan'):
            self.assertTrue(receipt['gates'][gate_name]['passed'], f'gate {gate_name} failed')

    def test_run_py_rejects_unadmitted_or_stale_receipt_before_oauth(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_receipt = root / 'bad_admission.json'
            bad_receipt.write_text(json.dumps({'admitted': False}), encoding='utf-8')
            proc = subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--model', 'openai-codex/gpt-6.2-sol',
                '--thinking', 'medium',
                '--suite', 'smoke',
                '--plan-only',
                '--plan-out', str(root / 'plan.json'),
                '--admission', str(bad_receipt),
            ], capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('invalid --admission receipt', proc.stderr)

            # Valid receipt passes pre-check cleanly in --plan-only mode
            good_receipt = root / 'good_admission.json'
            receipt = admission.run_admission(skip_unit_tests=True)
            good_receipt.write_text(json.dumps(receipt), encoding='utf-8')
            proc2 = subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--model', 'openai-codex/gpt-6.2-sol',
                '--thinking', 'medium',
                '--suite', 'smoke',
                '--plan-only',
                '--plan-out', str(root / 'plan.json'),
                '--admission', str(good_receipt),
            ], capture_output=True, text=True, check=False)
            self.assertEqual(proc2.returncode, 0, proc2.stderr)


if __name__ == '__main__':
    unittest.main()
