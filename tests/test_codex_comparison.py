import errno
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
import codex_adapter
import external_trial
import report as report_mod
import run
import swebench_contracts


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
            'input': 400, 'output': 200, 'cacheRead': 600, 'cacheWrite': None, 'totalTokens': 1200,
        })
        self.assertEqual(metrics['cache_write_reporting'], 'unavailable')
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
        summary = report_mod.report([header, *rows], allow_legacy=True)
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
        rl_summary = report_mod.report([header, *rl_rows], allow_legacy=True)
        self.assertEqual(rl_summary['decision'], 'incomplete_or_interrupted')
        self.assertEqual(rl_summary['arms']['codex']['rate_limited_runs'], 1)
        self.assertEqual(rl_summary['arms']['codex']['scored_runs'], 1)
        self.assertEqual(rl_summary['arms']['codex']['median_seconds'], 30.0)
        self.assertEqual(rl_summary['arms']['codex']['median_active_seconds'], 28.0)
        self.assertEqual(rl_summary['arms']['codex']['pass_rate'], 1.0)

    def test_codex_multiturn_resume_does_not_double_count_cumulative_usage(self):
        # Simulates 3 resumed turns on the same thread_id where Codex CLI emits cumulative
        # total_token_usage at each turn.completed (1000 -> 3000 -> 6000 input_tokens).
        raw = jsonl(
            {'type': 'thread.started', 'thread_id': 'th-multi'},
            {'type': 'turn.started'},
            {'type': 'item.completed', 'item': {'id': 'm1', 'type': 'agent_message', 'text': 'p1'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 1000, 'cached_input_tokens': 500, 'cache_write_input_tokens': 0, 'output_tokens': 100}},
            {'type': 'thread.started', 'thread_id': 'th-multi'},
            {'type': 'turn.started'},
            {'type': 'item.completed', 'item': {'id': 'm2', 'type': 'agent_message', 'text': 'p2'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 3000, 'cached_input_tokens': 2000, 'cache_write_input_tokens': 0, 'output_tokens': 300}},
            {'type': 'thread.started', 'thread_id': 'th-multi'},
            {'type': 'turn.started'},
            {'type': 'item.completed', 'item': {'id': 'm3', 'type': 'agent_message', 'text': 'p3'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 6000, 'cached_input_tokens': 4500, 'cache_write_input_tokens': 0, 'output_tokens': 600}},
        )
        metrics = codex_adapter.summarize_codex(raw)
        # Must use latest cumulative snapshot (6000 in, 4500 cached, 600 out => 6600 total), NOT 10000+1000=11000
        self.assertEqual(metrics['assistant_reported_tokens'], {
            'input': 1500, 'output': 600, 'cacheRead': 4500, 'cacheWrite': 0, 'totalTokens': 6600,
        })
        self.assertEqual(metrics['cache_hit_ratio'], 0.75)

    def test_tool_error_taxonomy_separates_shell_nonzero_from_non_shell_errors(self):
        codex_raw = jsonl(
            {'type': 'thread.started', 'thread_id': 'th-tax'},
            {'type': 'turn.started'},
            {'type': 'item.completed', 'item': {'id': 'c1', 'type': 'command_execution', 'command': 'rg nope', 'exit_code': 1, 'aggregated_output': ''}},
            {'type': 'item.completed', 'item': {'id': 'f1', 'type': 'file_change', 'status': 'failed'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 0, 'output_tokens': 10}},
        )
        cm = codex_adapter.summarize_codex(codex_raw)
        self.assertEqual((cm['tool_errors'], cm['shell_nonzero_exits'], cm['non_shell_tool_errors'], cm['edit_errors']), (2, 1, 1, 1))

        pi_raw = jsonl(
            {'type': 'session', 'id': 's-tax'},
            {'type': 'tool_execution_start', 'toolCallId': '1', 'toolName': 'bash', 'args': {'command': 'rg nope'}},
            {'type': 'tool_execution_end', 'toolCallId': '1', 'toolName': 'bash', 'isError': True, 'result': {'exitCode': 1}},
            {'type': 'tool_execution_start', 'toolCallId': '2', 'toolName': 'edit', 'args': {}},
            {'type': 'tool_execution_end', 'toolCallId': '2', 'toolName': 'edit', 'isError': True, 'result': {}},
            {'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop',
                                                'usage': {'input': 50, 'output': 10, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 60}}},
            {'type': 'agent_settled', 'aborted': False},
        )
        pm = run.summarize(pi_raw)
        self.assertEqual((pm['tool_errors'], pm['shell_nonzero_exits'], pm['non_shell_tool_errors'], pm['edit_errors']), (2, 1, 1, 1))

        # Without exitCode or exit-code hint, Pi bash isError classifies as shell_execution_errors (not shell_nonzero_exits)
        pi_exec_err = jsonl(
            {'type': 'session', 'id': 's-tax2'},
            {'type': 'tool_execution_start', 'toolCallId': '1', 'toolName': 'bash', 'args': {'command': 'rg nope'}},
            {'type': 'tool_execution_end', 'toolCallId': '1', 'toolName': 'bash', 'isError': True, 'result': {}},
            {'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop',
                                                'usage': {'input': 50, 'output': 10, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 60}}},
            {'type': 'agent_settled', 'aborted': False},
        )
        pm2 = run.summarize(pi_exec_err)
        self.assertEqual((pm2['tool_errors'], pm2['shell_nonzero_exits'], pm2['shell_execution_errors']), (1, 0, 1))

    def test_pack_diagnostics_on_enospc_and_max_members(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / 'work'
            work.mkdir()
            (work / 'a.txt').write_text('hello', encoding='utf-8')
            out_tar = root / 'sub.tar'

            # 1. ENOSPC during write records errno=ENOSPC, stage='write', and unlinks partial tar
            def boom_addfile(*_args, **_kwargs):
                raise OSError(errno.ENOSPC, 'No space left on device')

            with patch('tarfile.TarFile.addfile', side_effect=boom_addfile):
                with self.assertRaises(external_trial.PackError) as ctx:
                    external_trial.pack(work, out_tar)
            diag = ctx.exception.diagnostics
            self.assertEqual(diag['pack_stage'], 'write')
            self.assertEqual(diag['exception_type'], 'OSError')
            self.assertEqual(diag['errno'], errno.ENOSPC)
            self.assertEqual(diag['workspace_file_count'], 1)
            self.assertIsNotNone(diag['dest_free_bytes'])
            self.assertFalse(out_tar.exists())

            # 2. MAX_MEMBERS exceeded records stage='scan'
            with patch.object(external_trial, 'MAX_MEMBERS', 0):
                with self.assertRaises(external_trial.PackError) as ctx2:
                    external_trial.pack(work, out_tar)
            self.assertEqual(ctx2.exception.diagnostics['pack_stage'], 'scan')
            self.assertEqual(ctx2.exception.diagnostics['exception_type'], 'ValueError')

    def test_resumable_plan_preserves_valid_slots_and_requeues_corrupt_or_failed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subs = root / 'subs'
            subs.mkdir()
            good_tar = subs / 't1-1-stock.tar'
            good_tar.write_bytes(b'valid-tar-payload')
            good_sha = external_trial.sha256(good_tar)
            bad_tar = subs / 't1-1-codex.tar'
            bad_tar.write_bytes(b'corrupted-bytes')

            header = {
                'type': 'experiment', 'pi': '1.9.1', 'codex': 'codex-cli 0.174.0',
                'model': 'openai/gpt-6.2-sol', 'thinking': 'medium', 'suite': 'swebench',
                'split': 'dev', 'repeats': 1, 'seconds_per_run': 300, 'arms': ['stock', 'codex'],
                'task_ids': ['t1', 't2'], 'fixtures_sha256': 'abc123', 'force_compact': None,
            }
            header['plan_hash'] = run.compute_plan_hash(header)
            interrupted = root / 'interrupted.jsonl'
            interrupted.write_text('\n'.join(json.dumps(r) for r in [
                header,
                {'task': 't1', 'arm': 'stock', 'repetition': 1, 'status': 'submitted',
                 'submission': 't1-1-stock.tar', 'submission_sha256': good_sha},
                {'task': 't1', 'arm': 'codex', 'repetition': 1, 'status': 'submitted',
                 'submission': 't1-1-codex.tar', 'submission_sha256': '0' * 64},
                {'task': 't2', 'arm': 'codex', 'repetition': 1, 'status': 'pack_enospc'},
            ]) + '\n', encoding='utf-8')

            tasks = [{'id': 't1'}, {'id': 't2'}]
            scheduled = list(run.plan(tasks, 1, candidate='codex'))
            # Default aborts on corrupt tar before calling any model (#13)
            with self.assertRaises(ValueError):
                run.load_resumable_state(interrupted, header, scheduled, submission_dir=subs)
            self.assertTrue(bad_tar.exists())
            self.assertTrue(good_tar.exists())

            # With quarantine_corrupt=True: quarantines bad tar and requeues it cleanly
            preserved, remaining = run.load_resumable_state(
                interrupted, header, scheduled, submission_dir=subs, quarantine_corrupt=True,
            )
            self.assertEqual([(r['task'], r['arm'], r['repetition']) for r in preserved], [('t1', 'stock', 1)])
            self.assertEqual([(t['id'], arm, rep) for t, arm, rep in remaining], [
                ('t1', 'codex', 1), ('t2', 'codex', 1), ('t2', 'stock', 1),
            ])
            self.assertFalse(bad_tar.exists())
            self.assertTrue(good_tar.exists())

            # Mismatched plan_hash must be rejected
            wrong_header = {**header, 'thinking': 'high'}
            with self.assertRaises(ValueError):
                run.load_resumable_state(interrupted, wrong_header, scheduled, submission_dir=subs)

    def test_swebench_public_contracts_cover_all_five_dev_tasks(self):
        dev_ids = ('pytest-dev__pytest-10356', 'pylint-dev__pylint-8898',
                   'pydata__xarray-6992', 'pydata__xarray-6938', 'pydata__xarray-7229')
        for ident in dev_ids:
            patch_text, targets = swebench_contracts.contract_patch(ident)
            self.assertIsNotNone(patch_text, ident)
            self.assertEqual(len(targets), 1, ident)
            self.assertIn(f'diff --git a/{targets[0]} b/{targets[0]}', patch_text)
