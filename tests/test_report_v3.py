#!/usr/bin/env python3
"""Unit and synthetic golden tests for eval/report.py v3 and eval/pricing.json (#10, #25, #26, #28)."""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import plan as plan_mod
import report as rep


def _make_row(task, arm, rep_num, status, *, inp=10000, cr=50000, out=2000, active=10.0, wall=12.0,
              public_status=None, upstream_status=None, functional_status=None,
              usage_status='complete', integrity_status=None, slot_index=None):
    row = {
        'task': task, 'arm': arm, 'repetition': rep_num, 'status': status,
        'pi_seconds': wall, 'wall_seconds': wall, 'active_seconds': active, 'backoff_seconds': 0.0,
        'usage_status': usage_status,
        'metrics': {
            'usage_status': usage_status,
            'assistant_reported_tokens': {
                'input': inp, 'cacheRead': cr, 'cacheWrite': None, 'output': out,
                'totalTokens': (inp + cr + out) if None not in (inp, cr, out) else None,
            },
            'observed_tokens': {
                'input': inp, 'cacheRead': cr, 'cacheWrite': None, 'output': out,
                'totalTokens': (inp + cr + out) if None not in (inp, cr, out) else None,
            },
            'tool_calls': 5, 'tool_errors': 0, 'shell_nonzero_exits': 0,
            'non_shell_tool_errors': 0, 'edit_errors': 0,
            'active_seconds': active, 'backoff_seconds': 0.0,
        },
    }
    if slot_index is not None:
        row['slot_index'] = slot_index
    if public_status is not None:
        row['public_contract_status'] = public_status
    if upstream_status is not None:
        row['upstream_status'] = upstream_status
    if functional_status is not None:
        row['functional_status'] = functional_status
    if integrity_status is not None:
        row['integrity_status'] = integrity_status
    return row


class ReportV3Tests(unittest.TestCase):
    def test_nearest_rank_p90_and_distribution_stats(self):
        stats = rep.distribution_stats([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0, None])
        self.assertEqual(stats['n'], 10)
        self.assertEqual(stats['missing'], 1)
        self.assertEqual(stats['sum'], 550.0)
        self.assertEqual(stats['median'], 55.0)
        self.assertEqual(stats['p90'], 90.0)

    def test_counterexample_10_public_grader_invalid_never_falls_back_to_upstream_and_integrity_blocks_strict(self):
        header = {
            'type': 'experiment', 'suite': 'swebench', 'split': 'dev',
            'model': 'openai-codex/gpt-6.2-sol', 'repeats': 1, 'planned_runs': 2,
            'task_ids': ['t1'], 'arms': ['stock', 'codex'],
        }
        # Astra #10 counterexample: public_contract_status='grader_invalid' + upstream_status='pass' must NOT count as functional pass!
        r_stock = _make_row('t1', 'stock', 1, 'pass', public_status='grader_invalid', upstream_status='pass', integrity_status='violation')
        r_codex = _make_row('t1', 'codex', 1, 'pass', public_status='pass', upstream_status='pass', integrity_status='pass')
        summary = rep.report([header, r_stock, r_codex], allow_legacy=True)
        self.assertIsNone(summary['arms']['stock']['functional_pass_rate'])
        self.assertEqual(summary['arms']['stock']['strict_pass_rate'], 0.0)
        self.assertEqual(summary['paired']['functional']['comparable_pairs'], 0)
        # With public_contract_status='grader_invalid', comparison is NOT complete (#10)!
        self.assertEqual(summary['decision'], 'incomplete_or_interrupted')
        self.assertEqual(len(summary['coverage']['excluded_pairs']), 1)

        # Local not_run + scope_violation must NOT count as functional fail!
        local_hdr = dict(header, suite='medium-dev')
        r_not_run = _make_row('t1', 'stock', 1, 'scope_violation', functional_status='not_run')
        r_ok = _make_row('t1', 'codex', 1, 'pass', functional_status='pass')
        s_local = rep.report([local_hdr, r_not_run, r_ok], allow_legacy=True)
        self.assertIsNone(s_local['arms']['stock']['functional_pass_rate'])

    def test_counterexample_25_partial_usage_is_lower_bound_only_and_budgeted_rate_uses_functional(self):
        header = {
            'type': 'experiment', 'suite': 'medium-dev', 'split': 'dev',
            'model': 'openai-codex/gpt-6.2-sol', 'repeats': 1, 'planned_runs': 2,
            'task_ids': ['t1'], 'arms': ['stock', 'codex'],
        }
        # Astra #25 counterexample: partial usage (10 in, 2 cacheRead, 1 out) must NOT produce exact cost!
        r_partial = _make_row('t1', 'stock', 1, 'scope_violation', inp=10, cr=2, out=1,
                              functional_status='pass', usage_status='partial')
        r_complete = _make_row('t1', 'codex', 1, 'pass', inp=100_000, cr=500_000, out=10_000,
                               functional_status='pass', usage_status='complete')
        summary = rep.report([header, r_partial, r_complete], allow_legacy=True)
        self.assertIsNone(summary['arms']['stock']['api_equivalent_cost_usd'])
        self.assertAlmostEqual(summary['arms']['stock']['observed_api_cost_lower_bound_usd'], 0.0000302, places=7)
        # Functional pass + scope_violation must yield budgeted_success_rate == 1.0!
        self.assertEqual(summary['arms']['stock']['budgeted_success_rate'], 1.0)

        # Paid cache_write pricing with missing cacheWrite must return exact cost=None
        paid_rates = {'input': Decimal('2.00'), 'cache_read': Decimal('0.10'), 'cache_write': Decimal('2.50'), 'output': Decimal('10.00')}
        exact, lb = rep.row_cost_usd(r_complete, paid_rates)
        self.assertIsNone(exact)
        self.assertIsNotNone(lb)

    def test_counterexample_26_legacy_rejection_when_allow_legacy_false(self):
        legacy_header = {
            'type': 'experiment', 'suite': 'smoke', 'split': 'dev',
            'model': 'openai-codex/gpt-6.2-sol', 'repeats': 1, 'planned_runs': 2,
            'task_ids': ['t1'], 'arms': ['stock', 'codex'],
        }
        rows = [
            legacy_header,
            _make_row('t1', 'stock', 1, 'pass'),
            _make_row('t1', 'codex', 1, 'pass'),
        ]
        # Default allow_legacy=False must reject non-v3 header (#26)
        with self.assertRaises(ValueError):
            rep.report(rows)
        with self.assertRaises(ValueError):
            rep.report(rows, allow_legacy=False)
        res = rep.report(rows, allow_legacy=True)
        self.assertTrue(res['legacy_mode'])

    def test_counterexample_28_synthetic_nine_pair_swebench_golden(self):
        """Self-contained synthetic 9-pair golden test (never skips even without .reins/)."""
        task_ids = [f'swe-{i}' for i in range(1, 6)]
        header = {
            'type': 'experiment', 'suite': 'swebench', 'split': 'dev',
            'model': 'openai-codex/gpt-6.2-sol', 'repeats': 2, 'planned_runs': 20,
            'task_ids': task_ids, 'arms': ['stock', 'codex'],
        }
        # 9 complete pairs + 1 incomplete pair (codex timeout on swe-5 rep 2)
        # On 9 complete pairs: 7/9 vs 7/9 public pass, 2/9 vs 2/9 upstream pass
        rows = [header]
        pair_specs = [
            ('swe-1', 1, 'pass', 'pass', 'pass', 'pass'),
            ('swe-1', 2, 'pass', 'pass', 'pass', 'pass'),
            ('swe-2', 1, 'pass', 'pass', 'grade_failed', 'grade_failed'),
            ('swe-2', 2, 'pass', 'pass', 'grade_failed', 'grade_failed'),
            ('swe-3', 1, 'pass', 'pass', 'grade_failed', 'grade_failed'),
            ('swe-3', 2, 'pass', 'pass', 'grade_failed', 'grade_failed'),
            ('swe-4', 1, 'pass', 'pass', 'grade_failed', 'grade_failed'),
            ('swe-4', 2, 'grade_failed', 'grade_failed', 'grade_failed', 'grade_failed'),
            ('swe-5', 1, 'grade_failed', 'grade_failed', 'grade_failed', 'grade_failed'),
        ]
        # Each stock row: 50k in ($0.10) + 100k cr ($0.01) + 1k out ($0.01) = $0.12 -> 9 rows = $1.08
        # Each codex row: 60k in ($0.12) + 200k cr ($0.02) + 2k out ($0.02) = $0.16 -> 9 rows = $1.44
        for tid, rnum, sp, cp, su, cu in pair_specs:
            rows.append(_make_row(tid, 'stock', rnum, su, inp=50_000, cr=100_000, out=1_000,
                                  public_status=sp, upstream_status=su))
            rows.append(_make_row(tid, 'codex', rnum, cu, inp=60_000, cr=200_000, out=2_000,
                                  public_status=cp, upstream_status=cu))
        # 10th pair incomplete (codex timed out)
        rows.append(_make_row('swe-5', 'stock', 2, 'grade_failed', inp=50_000, cr=100_000, out=1_000,
                              public_status='grade_failed', upstream_status='grade_failed'))
        rows.append(_make_row('swe-5', 'codex', 2, 'timeout', inp=None, cr=None, out=None,
                              usage_status='missing'))

        summary = rep.report(rows, allow_legacy=True)
        self.assertEqual(summary['comparable_pairs'], 9)
        self.assertEqual(summary['coverage']['planned_pairs'], 10)
        self.assertEqual(summary['coverage']['functional_complete_pairs'], 9)
        self.assertEqual(summary['coverage']['priced_complete_pairs'], 9)
        self.assertEqual(summary['paired']['functional']['both_pass'], 7)
        self.assertEqual(summary['paired']['upstream']['both_pass'], 2)
        self.assertAlmostEqual(summary['comparable_pair_costs_usd']['stock'], 1.08, places=6)
        self.assertAlmostEqual(summary['comparable_pair_costs_usd']['codex'], 1.44, places=6)


if __name__ == '__main__':
    unittest.main()
