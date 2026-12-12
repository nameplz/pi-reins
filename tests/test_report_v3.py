#!/usr/bin/env python3
"""Unit and golden tests for eval/report.py v3 and eval/pricing.json (P2-3)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import report as rep


def _make_row(task, arm, rep_num, status, *, inp=10000, cr=50000, out=2000, active=10.0, wall=12.0,
              public_status=None, upstream_status=None):
    row = {
        'task': task, 'arm': arm, 'repetition': rep_num, 'status': status,
        'pi_seconds': wall, 'wall_seconds': wall, 'active_seconds': active, 'backoff_seconds': 0.0,
        'metrics': {
            'assistant_reported_tokens': {
                'input': inp, 'cacheRead': cr, 'cacheWrite': None, 'output': out,
                'totalTokens': (inp + cr + out) if None not in (inp, cr, out) else None,
            },
            'tool_calls': 5, 'tool_errors': 0, 'shell_nonzero_exits': 0,
            'non_shell_tool_errors': 0, 'edit_errors': 0,
            'active_seconds': active, 'backoff_seconds': 0.0,
        },
    }
    if public_status is not None:
        row['public_contract_status'] = public_status
    if upstream_status is not None:
        row['upstream_status'] = upstream_status
    return row


class ReportV3Tests(unittest.TestCase):
    def test_nearest_rank_p90_and_distribution_stats(self):
        stats = rep.distribution_stats([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0, None])
        self.assertEqual(stats['n'], 10)
        self.assertEqual(stats['missing'], 1)
        self.assertEqual(stats['sum'], 550.0)
        self.assertEqual(stats['median'], 55.0)
        self.assertEqual(stats['p90'], 90.0)
        self.assertEqual(stats['min'], 10.0)
        self.assertEqual(stats['max'], 100.0)

    def test_decimal_cost_coverage_and_four_axis_paired(self):
        header = {
            'type': 'experiment', 'suite': 'swebench', 'split': 'dev',
            'model': 'openai-codex/gpt-6.2-sol', 'repeats': 1, 'planned_runs': 4,
            'task_ids': ['t1', 't2'], 'arms': ['stock', 'codex'],
        }
        # t1: both pass public, only stock passes upstream; t2: stock pass, codex timeout
        rows = [
            header,
            _make_row('t1', 'stock', 1, 'pass', inp=100_000, cr=500_000, out=10_000, active=20.0,
                      public_status='pass', upstream_status='pass'),
            _make_row('t1', 'codex', 1, 'grade_failed', inp=200_000, cr=500_000, out=20_000, active=30.0,
                      public_status='pass', upstream_status='grade_failed'),
            _make_row('t2', 'stock', 1, 'pass', inp=50_000, cr=0, out=5_000, active=15.0,
                      public_status='pass', upstream_status='pass'),
            _make_row('t2', 'codex', 1, 'timeout', inp=None, cr=None, out=1_000, active=300.0, wall=300.0),
        ]
        summary = rep.report(rows)
        # Stock exact cost: (150k*2 + 500k*0.10 + 15k*10)/1M = (0.30 + 0.05 + 0.15) = 0.50 USD
        self.assertAlmostEqual(summary['arms']['stock']['api_equivalent_cost_usd'], 0.50, places=6)
        self.assertEqual(summary['arms']['stock']['pricing_coverage']['priced_rows'], 2)
        # Codex has 1 missing-input timeout row -> exact cost is None, lower bound > 0
        self.assertIsNone(summary['arms']['codex']['api_equivalent_cost_usd'])
        self.assertIsNotNone(summary['arms']['codex']['observed_api_cost_lower_bound_usd'])
        # Coverage separates planned vs complete pairs
        self.assertEqual(summary['coverage']['planned_pairs'], 2)
        self.assertEqual(summary['coverage']['both_rows_present'], 2)
        self.assertEqual(summary['coverage']['functional_complete_pairs'], 1)
        self.assertEqual(len(summary['coverage']['excluded_pairs']), 1)
        # Paired 4-axis
        self.assertEqual(summary['paired']['functional']['both_pass'], 1)
        self.assertEqual(summary['paired']['upstream']['stock_wins'], 1)
        # Markdown renders cleanly
        md = rep.format_markdown(summary)
        self.assertIn('# Benchmark Report: swebench', md)
        self.assertIn('| stock |', md)

    def test_golden_v2_swebench_nine_complete_pairs_if_present(self):
        v2_file = ROOT / '.reins/v2/pi-vs-codex-v2/swebench-graded.jsonl'
        if not v2_file.is_file():
            self.skipTest('local .reins/v2/pi-vs-codex-v2/swebench-graded.jsonl not present')
        records = [json.loads(line) for line in v2_file.read_text(encoding='utf-8').splitlines() if line.strip()]
        summary = rep.report(records)
        self.assertEqual(summary['comparable_pairs'], 9)
        self.assertEqual(summary['paired']['functional']['comparable_pairs'], 9)
        self.assertEqual(summary['paired']['upstream']['comparable_pairs'], 9)
        # 7/9 vs 7/9 public contract, 2/9 vs 2/9 upstream
        func_p = summary['paired']['functional']
        up_p = summary['paired']['upstream']
        self.assertEqual(func_p['both_pass'] + func_p['stock_wins'], 7)
        self.assertEqual(func_p['both_pass'] + func_p['candidate_wins'], 7)
        self.assertEqual(up_p['both_pass'] + up_p['stock_wins'], 2)
        self.assertEqual(up_p['both_pass'] + up_p['candidate_wins'], 2)
        # Exact Decimal API-equivalent costs on the 9 comparable pairs
        self.assertAlmostEqual(summary['comparable_pair_costs_usd']['stock'], 1.0662412, places=6)
        self.assertAlmostEqual(summary['comparable_pair_costs_usd']['codex'], 1.4782908, places=6)


if __name__ == '__main__':
    unittest.main()
