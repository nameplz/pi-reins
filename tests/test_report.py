import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
from report import report as _report


def report(records, **kwargs):
    kwargs.setdefault('allow_legacy', True)
    kwargs.setdefault('allow_legacy_promotion', True)
    return _report(records, **kwargs)


def example(markers=True):
    yield {'type': 'experiment', 'model': 'openai/example', 'split': 'dev', 'suite': 'maintenance',
           'repeats': 2, 'planned_runs': 4, 'task_ids': ['rates-export']}
    for repetition in (1, 2):
        for arm in ('stock', 'template'):
            metrics = {'assistant_reported_tokens': {'totalTokens': 100}, 'tool_calls': 4, 'tool_errors': 0}
            if markers:
                metrics['visible_check_pass_markers'] = int(arm == 'template')
            yield {'arm': arm, 'task': 'rates-export', 'repetition': repetition, 'pi_seconds': 10,
                   'status': 'pass', 'metrics': metrics}


class ReportTests(unittest.TestCase):
    def test_gate_counts_only_paired_wins_and_is_not_a_default_change(self):
        output = report(list(example()))
        self.assertEqual(output['complete_pairs'], 2)
        self.assertEqual(output['paired_verification_wins'], 2)
        self.assertEqual(output['decision'], 'pilot_gate_passed_not_a_default_change')
        self.assertEqual(output['arms']['stock']['assistant_reported_tokens']['totalTokens'], 200)
        self.assertIsNone(output['arms']['stock']['assistant_reported_tokens']['cacheRead'])
        json.dumps(output, allow_nan=False)

    def test_stock_observation_does_not_fabricate_a_comparison(self):
        header, *runs = example()
        header.update(arms=['stock'], planned_runs=2, suite='project', source_commit='pinned-fixture')
        stock = [r for r in runs if r['arm'] == 'stock']
        output = report([header, *stock])
        self.assertEqual(output['decision'], 'baseline_observed_no_candidate_comparison')
        self.assertEqual(output['per_task']['rates-export']['runs'], 2)
        self.assertNotIn('paired_verification_wins', output)
        self.assertEqual(report([header, stock[0]])['decision'], 'incomplete_or_interrupted')
        with self.assertRaises(ValueError):
            report([header, *runs])

    def test_incomplete_and_aborted_trials_cannot_pass(self):
        rows = list(example())
        result = report(rows[:-1])
        self.assertEqual(result['decision'], 'incomplete_or_interrupted')
        self.assertEqual(result['observed_runs'], 3)
        rows[-1]['status'] = 'timeout'
        rows[-1]['metrics'] = None
        self.assertEqual(report(rows)['decision'], 'incomplete_or_interrupted')

    def test_legacy_metrics_are_not_treated_as_negative_evidence(self):
        rows = list(example(markers=False))
        rows[0].pop('task_ids')
        self.assertEqual(report(rows)['decision'], 'verification_instrumentation_missing')
        self.assertIsNone(report(rows)['paired_verification_wins'])

    def test_functional_regression_and_substantial_overhead_block_gate(self):
        rows = list(example())
        rows[-1]['status'] = 'grade_failed'
        self.assertEqual(report(rows)['paired_functional_regressions'], 1)
        self.assertEqual(report(rows)['decision'], 'do_not_advance')
        rows[-1]['status'] = 'pass'
        for row in rows[1:]:
            if row['arm'] == 'template':
                row['metrics']['assistant_reported_tokens']['totalTokens'] = 122
        self.assertEqual(report(rows)['decision'], 'inspect_usage_before_advancing')

    def test_compaction_baseline_requires_repeated_exposed_functional_failures(self):
        header, *runs = example()
        header.update(arms=['stock'], planned_runs=3, repeats=3, suite='compaction')
        stock = [dict(r, status='grade_failed') for r in runs if r['arm'] == 'stock']
        stock.append(dict(stock[0], repetition=3, status='pass'))
        for row in stock:
            row['metrics']['diagnostic_absent_after_compact'] = True
        self.assertEqual(report([header, *stock])['decision'], 'compaction_failure_reproduced')
        stock[1]['metrics']['diagnostic_absent_after_compact'] = False
        self.assertEqual(report([header, *stock])['decision'], 'baseline_observed_no_candidate_comparison')
        self.assertEqual(report([header, *stock[:2]])['decision'], 'incomplete_or_interrupted')

    def test_compaction_comparison_requires_exposed_functional_wins(self):
        rows = list(example())
        rows[0].update(suite='compaction', arms=['stock', 'compaction_hint'])
        for row in rows[1:]:
            row['metrics']['diagnostic_absent_after_compact'] = True
            if row['arm'] == 'template':
                row['arm'] = 'compaction_hint'
            else:
                row['status'] = 'grade_failed'
        self.assertEqual(report(rows)['paired_exposed_functional_wins'], 2)
        self.assertEqual(report(rows)['decision'], 'pilot_gate_passed_not_a_default_change')
        rows[-1]['metrics']['diagnostic_absent_after_compact'] = False
        self.assertEqual(report(rows)['decision'], 'do_not_advance')

    def test_rejects_duplicates_and_invalid_duration(self):
        rows = list(example())
        with self.assertRaises(ValueError):
            report(rows + rows[-1:])
        rows[-1]['pi_seconds'] = float('nan')
        with self.assertRaises(ValueError):
            report(rows)
