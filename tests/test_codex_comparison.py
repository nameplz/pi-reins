import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
import codex_adapter
import report as report_mod
import run


def jsonl(*records):
    return b''.join(json.dumps(r).encode('utf-8') + b'\n' for r in records)


class CodexComparisonTests(unittest.TestCase):
    def test_build_codex_argv_single_turn_and_resume(self):
        single = codex_adapter.build_codex_argv('codex', 'gpt-6.2-sol', 'medium', 'Fix bug', ephemeral=True)
        self.assertEqual(single[:2], ['codex', 'exec'])
        for flag in ('--ignore-user-config', '--ignore-rules', '--ephemeral',
                     '--skip-git-repo-check', '--dangerously-bypass-approvals-and-sandbox', '--json'):
            self.assertIn(flag, single)
        self.assertIn('gpt-6.2-sol', single)
        self.assertIn('model_reasoning_effort=medium', single)
        self.assertEqual(single[-2:], ['--', 'Fix bug'])

        resumed = codex_adapter.build_codex_argv('codex', 'gpt-6.2-sol', 'medium', 'Phase 2',
                                                 ephemeral=False, thread_id='01a2676c-test')
        self.assertEqual(resumed[:3], ['codex', 'exec', 'resume'])
        self.assertNotIn('--ephemeral', resumed)
        self.assertEqual(resumed[-2:], ['01a2676c-test', 'Phase 2'])

    def test_summarize_codex_tokens_tools_and_active_backoff_split(self):
        raw = jsonl(
            {'type': 'thread.started', 'thread_id': 'th-1'},
            {'type': 'turn.started'},
            {'type': 'error', 'message': 'Reconnecting... 1/5 (temporary 503)'},
            {'type': 'item.started', 'item': {'id': 'i1', 'type': 'command_execution'}},
            {'type': 'item.completed', 'item': {'id': 'i1', 'type': 'command_execution', 'command': 'cat a.py', 'exit_code': 0, 'aggregated_output': 'x\n'}},
            {'type': 'item.completed', 'item': {'id': 'i2', 'type': 'command_execution', 'command': 'cat a.py', 'exit_code': 0, 'aggregated_output': 'x\n'}},
            {'type': 'item.completed', 'item': {'id': 'i3', 'type': 'file_change', 'status': 'failed'}},
            {'type': 'item.completed', 'item': {'id': 'i4', 'type': 'command_execution', 'command': 'python3 check.py', 'exit_code': 0,
                                                'aggregated_output': 'ok\nreins:visible-check-passed\n'}},
            {'type': 'item.completed', 'item': {'id': 'i5', 'type': 'agent_message', 'text': 'done'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 1000, 'cached_input_tokens': 600, 'output_tokens': 200}},
        )
        # Timestamps: 0->1 (active 1s), 1->2 (active 1s), 2->7 (backoff 5s during Reconnecting),
        # 7->8->9->10->11->12->13 (active 6s) => active=8.0, backoff=5.0
        timestamps = [0.0, 1.0, 2.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0]
        metrics = codex_adapter.summarize_codex(raw, line_timestamps=timestamps)
        self.assertTrue(metrics['complete'])
        self.assertFalse(metrics['rate_limited'])
        self.assertEqual(metrics['thread_id'], 'th-1')
        self.assertEqual(metrics['retries'], 1)
        self.assertEqual(metrics['tool_calls'], 4)
        self.assertEqual(metrics['tool_errors'], 1)
        self.assertEqual(metrics['edit_errors'], 1)
        self.assertEqual(metrics['tool_error_rate'], 0.25)
        self.assertEqual(metrics['repeated_identical_read_requests'], 1)
        self.assertEqual(metrics['visible_check_pass_markers'], 1)
        self.assertEqual(metrics['visible_check_calls_exact'], 1)
        self.assertEqual(metrics['assistant_reported_tokens'], {
            'input': 400, 'output': 200, 'cacheRead': 600, 'cacheWrite': 0, 'totalTokens': 1200,
        })
        self.assertEqual(metrics['cache_hit_ratio'], 0.6)
        self.assertEqual(metrics['active_seconds'], 8.0)
        self.assertEqual(metrics['backoff_seconds'], 5.0)

    def test_rate_limit_detection_for_codex_and_pi(self):
        codex_raw = jsonl(
            {'type': 'thread.started', 'thread_id': 'th-rl'},
            {'type': 'turn.started'},
            {'type': 'error', 'message': 'HTTP 429 Too Many Requests: usage limit reached, try again in 45s'},
            {'type': 'turn.failed', 'error': {'message': '429 rate_limit exceeded'}},
        )
        c_metrics = codex_adapter.summarize_codex(codex_raw)
        self.assertFalse(c_metrics['complete'])
        self.assertTrue(c_metrics['rate_limited'])
        self.assertEqual(c_metrics['provider_signal'], 'quota_or_rate_limit')
        self.assertEqual(c_metrics['retry_after_seconds'], 45)

        pi_raw = jsonl(
            {'type': 'session', 'id': 's1'},
            {'type': 'auto_retry_start'},
            {'type': 'auto_retry_end'},
            {'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'error',
                                                'errorMessage': '429 rate limit exceeded, retry after 2 minutes'}},
            {'type': 'agent_settled', 'aborted': False},
        )
        p_metrics = run.summarize(pi_raw, line_timestamps=[0.0, 1.0, 6.0, 7.0, 8.0])
        self.assertTrue(p_metrics['rate_limited'])
        self.assertEqual(p_metrics['retry_after_seconds'], 120)
        self.assertEqual(p_metrics['active_seconds'], 3.0)
        self.assertEqual(p_metrics['backoff_seconds'], 5.0)

    def test_paired_ordering_and_report_head_to_head_with_rate_limit_exclusion(self):
        tasks = [{'id': 't1'}, {'id': 't2'}]
        schedule = [(t['id'], arm, rep) for t, arm, rep in run.plan(tasks, 2, candidate='codex')]
        self.assertEqual(schedule, [
            ('t1', 'stock', 1), ('t1', 'codex', 1),
            ('t2', 'codex', 1), ('t2', 'stock', 1),
            ('t1', 'codex', 2), ('t1', 'stock', 2),
            ('t2', 'stock', 2), ('t2', 'codex', 2),
        ])

        header = {'type': 'experiment', 'model': 'openai/gpt-6.2-sol', 'codex': 'codex-cli 0.174.0',
                  'suite': 'swebench', 'split': 'dev', 'repeats': 1, 'planned_runs': 4,
                  'arms': ['stock', 'codex'], 'task_ids': ['t1', 't2']}
        rows = [
            {'task': 't1', 'arm': 'stock', 'repetition': 1, 'status': 'pass', 'pi_seconds': 20.0,
             'active_seconds': 18.0, 'backoff_seconds': 2.0,
             'metrics': {'tool_calls': 4, 'tool_errors': 0, 'edit_errors': 0,
                         'visible_check_pass_markers': 1, 'repeated_identical_read_requests': 0,
                         'assistant_reported_tokens': {'input': 500, 'output': 100, 'cacheRead': 500, 'cacheWrite': 0, 'totalTokens': 1100}}},
            {'task': 't1', 'arm': 'codex', 'repetition': 1, 'status': 'grade_failed', 'failure_category': 'partial_fix',
             'pi_seconds': 25.0, 'active_seconds': 24.0, 'backoff_seconds': 1.0,
             'metrics': {'tool_calls': 5, 'tool_errors': 1, 'edit_errors': 1,
                         'visible_check_pass_markers': 1, 'repeated_identical_read_requests': 0,
                         'assistant_reported_tokens': {'input': 600, 'output': 200, 'cacheRead': 400, 'cacheWrite': 0, 'totalTokens': 1200}}},
            {'task': 't2', 'arm': 'codex', 'repetition': 1, 'status': 'pass', 'pi_seconds': 30.0,
             'active_seconds': 28.0, 'backoff_seconds': 2.0,
             'metrics': {'tool_calls': 5, 'tool_errors': 0, 'edit_errors': 0,
                         'visible_check_pass_markers': 1, 'repeated_identical_read_requests': 0,
                         'assistant_reported_tokens': {'input': 400, 'output': 100, 'cacheRead': 600, 'cacheWrite': 0, 'totalTokens': 1100}}},
            {'task': 't2', 'arm': 'stock', 'repetition': 1, 'status': 'pass', 'pi_seconds': 40.0,
             'active_seconds': 36.0, 'backoff_seconds': 4.0,
             'metrics': {'tool_calls': 6, 'tool_errors': 1, 'edit_errors': 0,
                         'visible_check_pass_markers': 1, 'repeated_identical_read_requests': 1,
                         'assistant_reported_tokens': {'input': 500, 'output': 100, 'cacheRead': 500, 'cacheWrite': 0, 'totalTokens': 1100}}},
        ]
        summary = report_mod.report([header, *rows])
        self.assertEqual(summary['decision'], 'head_to_head_comparison_complete')
        self.assertEqual(summary['paired_stock_wins'], 1)
        self.assertEqual(summary['paired_codex_wins'], 0)
        self.assertEqual(summary['paired_ties'], 1)
        self.assertEqual(summary['arms']['stock']['median_active_seconds'], 27.0)
        self.assertEqual(summary['arms']['stock']['median_backoff_seconds'], 3.0)
        self.assertEqual(summary['arms']['stock']['cache_hit_ratio'], 0.5)
        self.assertEqual(summary['arms']['codex']['edit_errors'], 1)
        self.assertEqual(summary['arms']['codex']['tool_error_rate'], 0.1)

        # Rate-limited row is excluded from scored metrics & timing averages
        rl_rows = list(rows)
        rl_rows[1] = {**rows[1], 'status': 'rate_limited', 'failure_category': 'rate_limited', 'pi_seconds': 300.0,
                      'active_seconds': 2.0, 'backoff_seconds': 298.0}
        rl_summary = report_mod.report([header, *rl_rows])
        self.assertEqual(rl_summary['decision'], 'incomplete_or_interrupted')
        self.assertEqual(rl_summary['arms']['codex']['rate_limited_runs'], 1)
        self.assertEqual(rl_summary['arms']['codex']['scored_runs'], 1)
        self.assertEqual(rl_summary['arms']['codex']['median_seconds'], 30.0)
        self.assertEqual(rl_summary['arms']['codex']['median_active_seconds'], 28.0)
        self.assertEqual(rl_summary['arms']['codex']['pass_rate'], 1.0)
