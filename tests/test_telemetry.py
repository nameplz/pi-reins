#!/usr/bin/env python3
"""Unit and Astra counterexample regression tests for telemetry, codex_adapter, and stateful partial capture (#12, #15-#18)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import codex_adapter
import run
import stateful_trial
import telemetry


def _jsonl(records):
    return ('\n'.join(json.dumps(r) for r in records) + '\n').encode('utf-8')


class TelemetryAndCodexTests(unittest.TestCase):
    def test_counterexample_18_strict_check_launcher_and_flags(self):
        self.assertEqual(telemetry.classify_check_command('python3 check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('python3 -B check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('./check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('/bin/bash -lc "python3 check.py"'), 'visible')
        self.assertEqual(telemetry.classify_check_command('PYTHONDONTWRITEBYTECODE=1 python3 -B ./check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('python3 phase1_check.py'), 'phase_one')

        # Astra #18 counterexamples: fake launcher, untrusted /tmp/python3, and -O (disables assert!) MUST NOT be visible
        self.assertNotEqual(telemetry.classify_check_command('python3fake check.py'), 'visible')
        self.assertNotEqual(telemetry.classify_check_command('/tmp/python3 check.py'), 'visible')
        self.assertNotEqual(telemetry.classify_check_command('python3 -O check.py'), 'visible')

        # Spoofs and chained fallbacks must NOT be classified as clean visible
        self.assertEqual(telemetry.classify_check_command('echo reins:visible-check-passed'), 'other')
        self.assertEqual(telemetry.classify_check_command('cat check.py'), 'other')
        self.assertEqual(telemetry.classify_check_command('python3 check.py || true'), 'ambiguous_visible')

    def test_counterexample_18_verified_passes_requires_started_exit_zero_and_marker(self):
        records = [
            {'type': 'thread.started', 'thread_id': 'th_1'},
            # Unpaired item.completed WITHOUT item.started -> must NOT count as verified_passes!
            {'type': 'item.completed', 'item': {
                'id': 'i_unstarted', 'type': 'command_execution',
                'command': 'python3 check.py',
                'exit_code': 0, 'status': 'completed',
                'aggregated_output': 'reins:visible-check-passed\n',
            }},
            # Properly paired item.started + item.completed with exit 0 + marker -> counts as verified_passes!
            {'type': 'item.started', 'item': {
                'id': 'i_ok', 'type': 'command_execution',
                'command': '/bin/bash -lc "python3 -B check.py"',
            }},
            {'type': 'item.completed', 'item': {
                'id': 'i_ok', 'type': 'command_execution',
                'command': '/bin/bash -lc "python3 -B check.py"',
                'exit_code': 0, 'status': 'completed',
                'aggregated_output': 'reins:visible-check-passed\n',
            }},
            {'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 40, 'output_tokens': 20}},
        ]
        summary = codex_adapter.summarize_codex(_jsonl(records))
        vis = summary['self_check']['visible']
        self.assertEqual(vis['verified_passes'], 1)
        self.assertGreaterEqual(summary['unknown_tool_results'], 1)
        self.assertIsNone(summary['compactions'])

    def test_counterexample_16_token_invariants_monotonic_cached_and_zero_validation(self):
        # Missing cached_input_tokens -> cacheRead=None, input=None, cacheWrite=None, usage_status='partial'
        raw_missing_cache = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 500, 'output_tokens': 50}},
        ])
        s1 = codex_adapter.summarize_codex(raw_missing_cache)
        self.assertIsNone(s1['assistant_reported_tokens']['cacheRead'])
        self.assertIsNone(s1['assistant_reported_tokens']['input'])
        self.assertIsNone(s1['assistant_reported_tokens']['cacheWrite'])
        self.assertEqual(s1['usage_status'], 'partial')

        # Astra #16 counterexample: cached_input_tokens decreasing 8 -> 2 on same thread -> invalid!
        raw_dec_cached = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 8, 'output_tokens': 10}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 120, 'cached_input_tokens': 2, 'output_tokens': 20}},
        ])
        s2 = codex_adapter.summarize_codex(raw_dec_cached)
        self.assertEqual(s2['usage_status'], 'invalid')

        # Astra #16 counterexample: 0/0 with invalid boolean cached_input_tokens -> invalid (validated BEFORE skipping 0/0!)
        raw_zero_bad = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 0, 'cached_input_tokens': True, 'output_tokens': 0}},
        ])
        s3 = codex_adapter.summarize_codex(raw_zero_bad)
        self.assertEqual(s3['usage_status'], 'invalid')

    def test_counterexample_17_single_event_timing_is_none_and_multiple_threads_fail(self):
        # Single event has no interval -> active_seconds must be None, NOT 0.0
        one = _jsonl([{'type': 'thread.started', 'thread_id': 'th_1'}])
        s1 = codex_adapter.summarize_codex(one, line_timestamps=[5.0])
        self.assertIsNone(s1['active_seconds'])
        self.assertIsNone(s1['backoff_seconds'])

        # Multiple distinct thread_ids in one invocation -> complete=False
        multi = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'thread.started', 'thread_id': 'th_2'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 50, 'cached_input_tokens': 0, 'output_tokens': 10}},
        ])
        s2 = codex_adapter.summarize_codex(multi)
        self.assertFalse(s2['complete'])
        self.assertEqual(s2['unique_thread_ids'], 2)

    def test_counterexample_15_non_newline_stdout_and_truncated_tail_detection(self):
        res = telemetry.run_command_capture([sys.executable, '-c', 'import sys; sys.stdout.write("1.9.1")'], ROOT, {}, 5)
        self.assertEqual(res.outcome, 'exited')
        self.assertEqual(res.full_stdout, b'1.9.1')
        self.assertTrue(res.has_truncated_tail)

    def test_counterexample_12_multiturn_turn2_timeout_preserves_turn1_metrics_and_workspace(self):
        task = {
            'id': 'mt-timeout',
            'split': 'dev',
            'editable': ['app.py'],
            'files': {'app.py': 'X = 1\n', '.pi/settings.json': '{}\n'},
            'turns': ['Turn 1 inspect', 'Turn 2 edit'],
            'compact_after_turn': 0,
            'visible': 'assert True',
            'functional_grade': 'assert True',
            'constraint_grade': 'assert True',
            'grade': 'assert True',
        }
        t1_stream = _jsonl([
            {'type': 'session', 'id': 's1'},
            {'type': 'message_end', 'message': {
                'role': 'assistant', 'stopReason': 'stop',
                'usage': {'input': 6, 'output': 4, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 10},
            }},
            {'type': 'agent_settled', 'aborted': False},
        ])
        cap1 = telemetry.CommandResult(
            outcome='exited', exit_code=0,
            raw_lines=t1_stream.splitlines(), line_timestamps=[1.0, 2.0, 3.0],
            started_at=1.0, ended_at=3.0,
        )
        cap2 = telemetry.CommandResult(
            outcome='timeout', exit_code=None,
            raw_lines=[b'{"type":"session","id":"s1"}'], line_timestamps=[4.0],
            started_at=4.0, ended_at=9.0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(run, 'command_capture', side_effect=[cap1, cap2]):
                row = stateful_trial.run_stateful_trial(
                    'pi', Path(tmp), 'openai-codex/gpt-6.2-sol', 'medium', 10,
                    task, 'stock', 1, Path(tmp), {}, run, force_compact=False,
                )
        self.assertEqual(row['status'], 'timeout')
        self.assertIsNotNone(row['metrics'])
        # Must be usage_status='partial' with observed_tokens=10 and assistant_reported_tokens=None (#12)
        self.assertEqual(row['usage_status'], 'partial')
        self.assertEqual(row['metrics']['usage_status'], 'partial')
        self.assertIsNone(row['metrics']['assistant_reported_tokens']['totalTokens'])
        self.assertEqual(row['metrics']['observed_tokens']['totalTokens'], 10)
        self.assertEqual(row['active_seconds'], 2.0)
        self.assertEqual(row['metrics']['turns_completed'], 1)
        self.assertIn('workspace', row)
        self.assertTrue(row['workspace']['diagnostics_complete'])

    def test_transient_429_then_completed_is_not_rate_limited(self):
        records = [
            {'type': 'thread.started', 'thread_id': 'th_ok'},
            {'type': 'error', 'message': 'HTTP 429 rate limit exceeded, reconnecting...'},
            {'type': 'turn.started'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 200, 'cached_input_tokens': 50, 'output_tokens': 30}},
        ]
        summary = codex_adapter.summarize_codex(_jsonl(records), line_timestamps=[1.0, 2.0, 7.0, 10.0])
        self.assertFalse(summary['rate_limited'])
        self.assertTrue(summary['complete'])
        self.assertEqual(summary['backoff_seconds'], 5.0)
        self.assertEqual(summary['active_seconds'], 4.0)

    def test_codex_effort_validation_rejects_silent_remapping(self):
        self.assertEqual(codex_adapter.validate_codex_effort('medium'), 'medium')
        with self.assertRaises(ValueError):
            codex_adapter.build_codex_argv('codex', 'gpt-6.2-sol', 'xhigh', 'hi')


if __name__ == '__main__':
    unittest.main()
