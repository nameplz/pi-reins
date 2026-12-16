#!/usr/bin/env python3
"""Unit and Astra counterexample tests for eval/admission.py and run.py --admission gate (#1, #2, #3)."""
from __future__ import annotations

import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import admission
import plan as plan_mod
import run


def _make_counting_stub(path: Path, counter_file: Path) -> Path:
    path.write_text(
        f'#!{sys.executable}\n'
        f'import pathlib\n'
        f'p = pathlib.Path({str(counter_file)!r})\n'
        f'p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\n',
        encoding='utf-8',
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class AdmissionGateTests(unittest.TestCase):
    def test_external_dev_plans_require_verified_references(self):
        for suite in ('tbench', 'swebench'):
            with self.subTest(suite=suite), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest = root / 'dev.json'
                tasks = [{'id': 'external-dev-task', 'split': 'dev', 'prompt': 'Fix the task'}]
                manifest.write_text(json.dumps(tasks), encoding='utf-8')
                plan = plan_mod.build_plan(
                    pi_version=run.VERSION, codex_version=None, model='openai-codex/gpt-6.2-sol',
                    thinking='medium', suite=suite, split='dev', repeats=1, seconds_per_invocation=30,
                    trial_seconds=None, retry_rate_limit=0, rate_limit_wait=60, arms=['stock'],
                    force_compact=None, tasks=tasks, fixtures_sha256=plan_mod.sha256_file(manifest),
                    template_sha256='a' * 64, candidate_sha256=None, scope_policy_sha256='b' * 64,
                    eval_dir=ROOT / 'eval', stock_only=True,
                )
                plan_path, receipt_path = root / 'plan.json', root / 'admission.json'
                plan_mod.write_plan(plan, plan_path)
                with patch.object(admission, '_gate_dev_unit_tests', return_value=(True, {'returncode': 0})):
                    code = admission.main(['--plan', str(plan_path), '--dev-manifest', str(manifest),
                                           '--output', str(receipt_path)])
                receipt = json.loads(receipt_path.read_text())
                self.assertEqual(code, 1, receipt)
                self.assertFalse(receipt['admitted'])
                self.assertFalse(receipt['holdout_touched'])
                gate = receipt['gates']['dev_fixtures_and_mutants']
                self.assertFalse(gate['passed'])
                self.assertIn(f'{suite}: admission has no reference verification for this suite',
                              gate['details']['errors'])

    def test_a_reference_failure_blocks_admission_without_reading_mixed_manifests(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'medium-dev.json'
            fixtures = json.loads(run.SUITES['medium-dev'].read_text())
            fixtures[0]['grade'] += '\nraise AssertionError("intentional reference regression")'
            path.write_text(json.dumps(fixtures), encoding='utf-8')
            manifests = {**admission.LOCAL_DEV_MANIFESTS, 'medium-dev': path}
            read_json = admission._AuditObserver.read_json
            mixed = {run.SUITES[suite].resolve() for suite in admission.MIXED_MANIFEST_SUITES}

            def checked_read(observer, manifest):
                self.assertNotIn(manifest.resolve(), mixed)
                return read_json(observer, manifest)

            with (patch.object(admission, 'LOCAL_DEV_MANIFESTS', manifests),
                  patch.object(admission._AuditObserver, 'read_json', checked_read),
                  patch.object(admission, '_gate_dev_unit_tests', return_value=(True, {'returncode': 0}))):
                result = admission.run_admission()

            gate = result['gates']['dev_fixtures_and_mutants']
            self.assertFalse(result['admitted'])
            self.assertFalse(result['holdout_touched'])
            self.assertFalse(gate['passed'])
            self.assertTrue(any('reference did not pass external_local' in error
                                for error in gate['details']['errors']), gate)

    def test_counterexample_1_skipped_gate_cannot_be_admitted(self):
        receipt = admission.run_admission(skip_unit_tests=True)
        self.assertFalse(receipt['admitted'])
        self.assertFalse(receipt['holdout_touched'])
        self.assertEqual(receipt['live_model_calls'], 0)
        self.assertTrue(receipt['gates']['dev_unit_tests']['details']['skipped'])
        self.assertIn('upstream', receipt['gates']['dev_fixtures_and_mutants']['details']['unverified_suites'])
        # All non-skipped gates still pass cleanly on Dev-only inputs
        for g in ('dev_isolation', 'docker_image_isolation', 'dev_fixtures_and_mutants',
                  'contracts_and_pytest_collection', 'fault_injection_and_plan'):
            self.assertTrue(receipt['gates'][g]['passed'], f'gate {g} failed: {receipt["gates"][g]}')

    def test_counterexample_1_and_3_live_run_blocks_missing_or_fake_admission_with_zero_provider_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / 'agent'
            agent_dir.mkdir()
            (agent_dir / 'auth.json').write_text('{"oauth": true}\n', encoding='utf-8')
            counter = root / 'calls.txt'
            fake_pi = _make_counting_stub(root / 'fake-pi', counter)

            base_cmd = [
                sys.executable, str(ROOT / 'eval/run.py'),
                '--pi', str(fake_pi),
                '--agent-dir', str(agent_dir),
                '--model', 'openai-codex/gpt-6.2-sol',
                '--thinking', 'medium',
                '--suite', 'smoke',
                '--stock-only',
                '--repeats', '1',
                '--seconds', '30',
                '--output', str(root / 'out1.jsonl'),
                '--confirm-isolated-and-authorized',
            ]

            # 1. Omitting --admission MUST fail with 0 provider calls
            p1 = subprocess.run(base_cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(p1.returncode, 0)
            self.assertIn('--admission', p1.stderr)
            self.assertFalse(counter.exists())

            # 2. Stub {"admitted": true} MUST fail with 0 provider calls!
            stub_receipt = root / 'stub.json'
            stub_receipt.write_text(json.dumps({'admitted': True}), encoding='utf-8')
            p2 = subprocess.run([*base_cmd, '--admission', str(stub_receipt)], capture_output=True, text=True, check=False)
            self.assertNotEqual(p2.returncode, 0)
            self.assertIn('invalid --admission receipt', p2.stderr)
            self.assertFalse(counter.exists())

            # 3. Receipt with skipped gate MUST fail with 0 provider calls!
            skipped_receipt = root / 'skipped.json'
            skipped_receipt.write_text(json.dumps(admission.run_admission(skip_unit_tests=True)), encoding='utf-8')
            p3 = subprocess.run([*base_cmd, '--admission', str(skipped_receipt)], capture_output=True, text=True, check=False)
            self.assertNotEqual(p3.returncode, 0)
            self.assertIn('invalid --admission receipt', p3.stderr)
            self.assertFalse(counter.exists())


if __name__ == '__main__':
    unittest.main()
