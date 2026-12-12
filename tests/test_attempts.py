#!/usr/bin/env python3
"""Unit tests for CommandResult partial capture and AttemptLedger (P0-3)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import telemetry


class AttemptsAndCaptureTests(unittest.TestCase):
    def test_timeout_preserves_complete_lines_and_truncated_tail(self):
        script = (
            'import sys, time\n'
            'sys.stdout.write("{\\"type\\":\\"session\\"}\\n")\n'
            'sys.stdout.write("{\\"type\\":\\"turn_start\\"}\\n")\n'
            'sys.stdout.write("{\\"partial\\":")\n'
            'sys.stdout.flush()\n'
            'time.sleep(5)\n'
        )
        res = telemetry.run_command_capture([sys.executable, '-u', '-c', script], ROOT, {}, 0.4)
        self.assertEqual(res.outcome, 'timeout')
        self.assertIsNone(res.exit_code)
        self.assertEqual(len(res.raw_lines), 2)
        self.assertEqual(len(res.line_timestamps), 2)
        self.assertEqual(res.raw_lines[0], b'{"type":"session"}')
        self.assertEqual(res.raw_lines[1], b'{"type":"turn_start"}')
        self.assertEqual(res.truncated_tail_bytes, len(b'{"partial":'))
        self.assertFalse(res.output_limited)
        self.assertGreater(res.wall_seconds, 0.2)

    def test_output_limit_preserves_complete_lines_before_cap(self):
        script = (
            'import sys\n'
            'for i in range(100):\n'
            '    sys.stdout.write(f"line-{i:04d}\\n")\n'
            'sys.stdout.flush()\n'
        )
        res = telemetry.run_command_capture(
            [sys.executable, '-u', '-c', script], ROOT, {}, 5.0, max_stream=64
        )
        self.assertEqual(res.outcome, 'output_limit')
        self.assertTrue(res.output_limited)
        self.assertGreaterEqual(len(res.raw_lines), 5)
        self.assertEqual(len(res.raw_lines), len(res.line_timestamps))
        self.assertLessEqual(res.captured_bytes, 64)

    def test_attempt_ledger_writes_jsonl_and_summarizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / 'attempts.jsonl'
            ledger = telemetry.AttemptLedger(ledger_path, plan_hash='a' * 64)
            a1 = ledger.record(
                slot_index=0, task='t1', arm='codex', repetition=1, attempt=1,
                status='rate_limited', wall_seconds=4.2, retry_wait_seconds=60.0,
                provider_signal='quota_or_rate_limit', retry_after_seconds=60,
            )
            a2 = ledger.record(
                slot_index=0, task='t1', arm='codex', repetition=1, attempt=2,
                status='pass', wall_seconds=12.5, retry_wait_seconds=0.0,
            )
            lines = [json.loads(line) for line in ledger_path.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0]['status'], 'rate_limited')
            self.assertEqual(lines[1]['status'], 'pass')

            summary = telemetry.summarize_attempts([a1, a2])
            self.assertEqual(summary['attempt_count'], 2)
            self.assertEqual(summary['selected_attempt'], 2)
            self.assertEqual(summary['prior_attempt_statuses'], ['rate_limited'])
            self.assertEqual(summary['total_attempt_wall_seconds'], 16.7)
            self.assertEqual(summary['total_retry_wait_seconds'], 60.0)


if __name__ == '__main__':
    unittest.main()
