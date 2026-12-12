#!/usr/bin/env python3
"""Unit tests for eval/telemetry.py and eval/codex_adapter.py (P0-4, P0-5, P0-6)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import codex_adapter
import telemetry


def _jsonl(records):
    return ('\n'.join(json.dumps(r) for r in records) + '\n').encode('utf-8')


class TelemetryAndCodexTests(unittest.TestCase):
    def test_classify_check_command_accepts_clean_and_rejects_spoofs(self):
        self.assertEqual(telemetry.classify_check_command('python3 check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('python3 -B check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('./check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('/bin/bash -lc "python3 check.py"'), 'visible')
        self.assertEqual(telemetry.classify_check_command('PYTHONDONTWRITEBYTECODE=1 python3 -B ./check.py'), 'visible')
        self.assertEqual(telemetry.classify_check_command('python3 phase1_check.py'), 'phase_one')
        self.assertEqual(telemetry.classify_check_command('bash -lc "python3 -B phase1_check.py"'), 'phase_one')

        # Spoofs and chained fallbacks must NOT be classified as clean visible/phase_one
        self.assertEqual(telemetry.classify_check_command('echo reins:visible-check-passed'), 'other')
        self.assertEqual(telemetry.classify_check_command('cat check.py'), 'other')
        self.assertEqual(telemetry.classify_check_command('python3 -c "print(\'reins:visible-check-passed\')"'), 'other')
        self.assertEqual(telemetry.classify_check_command('python3 check.py || true'), 'ambiguous_visible')
        self.assertEqual(telemetry.classify_check_command('python3 check.py && echo done'), 'ambiguous_visible')
        self.assertEqual(telemetry.classify_check_command('bash -lc "python3 phase1_check.py || true"'), 'ambiguous_phase_one')

    def test_self_check_verified_passes_requires_exit_zero_and_marker(self):
        records = [
            {'type': 'thread.started', 'thread_id': 'th_1'},
            # Spoofed echo: must NOT count as verified_passes
            {'type': 'item.completed', 'item': {
                'id': 'i1', 'type': 'command_execution',
                'command': 'echo reins:visible-check-passed',
                'exit_code': 0, 'status': 'completed',
                'aggregated_output': 'reins:visible-check-passed\n',
            }},
            # check.py exited 1 even with marker: must NOT count as verified_passes
            {'type': 'item.completed', 'item': {
                'id': 'i2', 'type': 'command_execution',
                'command': '/bin/bash -lc "python3 check.py"',
                'exit_code': 1, 'status': 'failed',
                'aggregated_output': 'reins:visible-check-passed\n',
            }},
            # check.py exited 0 without marker: must NOT count as verified_passes
            {'type': 'item.completed', 'item': {
                'id': 'i3', 'type': 'command_execution',
                'command': 'python3 -B check.py',
                'exit_code': 0, 'status': 'completed',
                'aggregated_output': 'ok\n',
            }},
            # Real clean pass with exit 0 + marker
            {'type': 'item.completed', 'item': {
                'id': 'i4', 'type': 'command_execution',
                'command': '/bin/bash -lc "python3 -B check.py"',
                'exit_code': 0, 'status': 'completed',
                'aggregated_output': 'reins:visible-check-passed\n',
            }},
            {'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 40, 'output_tokens': 20}},
        ]
        summary = codex_adapter.summarize_codex(_jsonl(records))
        vis = summary['self_check']['visible']
        self.assertEqual(vis['invocations'], 3)
        self.assertEqual(vis['completed'], 3)
        self.assertEqual(vis['succeeded'], 2)
        self.assertEqual(vis['failed'], 1)
        self.assertEqual(vis['verified_passes'], 1)
        self.assertIsNone(summary['compactions'])

    def test_token_invariants_never_coerce_missing_and_reject_invalid(self):
        # Missing cached_input_tokens -> cacheRead=None, input=None, cacheWrite=None, usage_status='partial'
        raw_missing_cache = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 500, 'output_tokens': 50}},
        ])
        s1 = codex_adapter.summarize_codex(raw_missing_cache)
        self.assertIsNone(s1['assistant_reported_tokens']['cacheRead'])
        self.assertIsNone(s1['assistant_reported_tokens']['input'])
        self.assertIsNone(s1['assistant_reported_tokens']['cacheWrite'])
        self.assertEqual(s1['assistant_reported_tokens']['totalTokens'], 550)
        self.assertEqual(s1['cache_write_reporting'], 'unavailable')
        self.assertEqual(s1['usage_status'], 'partial')

        # cached_input_tokens > input_tokens -> invalid
        raw_over_cached = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 200, 'output_tokens': 10}},
        ])
        s2 = codex_adapter.summarize_codex(raw_over_cached)
        self.assertEqual(s2['usage_status'], 'invalid')
        self.assertIsNone(s2['assistant_reported_tokens']['totalTokens'])

        # Decreasing cumulative usage on same thread -> invalid
        raw_decreasing = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 500, 'cached_input_tokens': 100, 'output_tokens': 50}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 300, 'cached_input_tokens': 100, 'output_tokens': 40}},
        ])
        s3 = codex_adapter.summarize_codex(raw_decreasing)
        self.assertEqual(s3['usage_status'], 'invalid')

        # Boolean token value -> invalid
        raw_bool = _jsonl([
            {'type': 'thread.started', 'thread_id': 'th_1'},
            {'type': 'turn.completed', 'usage': {'input_tokens': True, 'cached_input_tokens': 0, 'output_tokens': 10}},
        ])
        s4 = codex_adapter.summarize_codex(raw_bool)
        self.assertEqual(s4['usage_status'], 'invalid')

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
        self.assertIsNone(summary['provider_signal'])
        self.assertEqual(summary['recovered_provider_signal'], 'quota_or_rate_limit')
        self.assertEqual(summary['retries'], 1)
        self.assertEqual(summary['backoff_seconds'], 5.0)
        self.assertEqual(summary['active_seconds'], 4.0)

    def test_codex_effort_validation_rejects_silent_remapping(self):
        self.assertEqual(codex_adapter.validate_codex_effort('medium'), 'medium')
        with self.assertRaises(ValueError):
            codex_adapter.build_codex_argv('codex', 'gpt-6.2-sol', 'xhigh', 'hi')
        with self.assertRaises(ValueError):
            codex_adapter.build_codex_argv('codex', 'gpt-6.2-sol', 'minimal', 'hi')


if __name__ == '__main__':
    unittest.main()
