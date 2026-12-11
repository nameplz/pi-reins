#!/usr/bin/env python3
"""Summarize local Pi Reins metrics without opening sessions or contacting a provider."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median

ARMS = ('stock', 'template')
V2_SUITES = ('swebench', 'tbench', 'stateful', 'resume-after-edit')
FUNCTIONAL_FAILURES = {'localization_miss', 'regression_introduced', 'partial_fix',
                       'constraint_forgotten', 'test_failed'}
STATUSES = ('pass', 'grade_failed', 'scope_violation')
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')


def counter(value):
    return type(value) is int and value >= 0


def total(values):
    return sum(values) if values and all(counter(v) for v in values) else None


def arm_metrics(rows):
    metrics = [row['metrics'] or {} for row in rows]
    statuses = Counter(row['status'] for row in rows)
    failure_categories = Counter(row['failure_category'] for row in rows if row.get('failure_category'))
    tokens = [m.get('assistant_reported_tokens') or {} for m in metrics]
    markers = [m.get('visible_check_pass_markers') for m in metrics]
    reported_tokens = {key: total([u.get(key) for u in tokens]) for key in TOKEN_FIELDS}
    passes = statuses.get('pass', 0)
    total_tokens = reported_tokens['totalTokens']
    return {
        'runs': len(rows), 'statuses': dict(statuses),
        'pass_rate': round(passes / len(rows), 4) if rows else None,
        'failure_categories': dict(failure_categories),
        'median_seconds': median(row['pi_seconds'] for row in rows) if rows else None,
        'visible_check_runs': sum(m > 0 for m in markers) if markers and all(counter(m) for m in markers) else None,
        'tool_calls': total([m.get('tool_calls') for m in metrics]),
        'tool_errors': total([m.get('tool_errors') for m in metrics]),
        'repeated_identical_read_requests': total([m.get('repeated_identical_read_requests') for m in metrics]),
        'assistant_reported_tokens': reported_tokens,
        'tokens_per_solved': round(total_tokens / passes, 1) if passes > 0 and total_tokens is not None else None,
    }


def report(records):
    if not records or records[0].get('type') != 'experiment':
        raise ValueError('expected one experiment header followed by run metrics')
    header = records[0]
    runs = records[1:]
    repetitions, planned = header['repeats'], header['planned_runs']
    if not counter(repetitions) or not 1 <= repetitions <= 5 or not counter(planned) or planned == 0:
        raise ValueError('invalid run plan')
    task_ids = header.get('task_ids')
    if task_ids is None:  # Legacy headers did not record the full plan.
        task_ids = sorted({r['task'] for r in runs})
    if not isinstance(task_ids, list) or len(set(task_ids)) != len(task_ids):
        raise ValueError('invalid task ID list')
    enabled_arms = tuple(header.get('arms', ARMS))
    if enabled_arms not in (ARMS, ('stock',), ('stock', 'compaction_hint'), ('stock', 'behavior_probe'),
                            ('stock', 'diff_reviewer'), ('stock', 'contract_check')):
        raise ValueError('unsupported experiment arms')
    pairs = {(task, n): {} for task in task_ids for n in range(1, repetitions + 1)}
    for row in runs:
        arm, key = row['arm'], (row['task'], row['repetition'])
        if arm not in enabled_arms or key not in pairs or arm in pairs[key]:
            raise ValueError('invalid or duplicate task/repetition/arm')
        seconds = row['pi_seconds']
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError('invalid duration')
        pairs[key][arm] = row
    arms = {arm: arm_metrics([r for r in runs if r['arm'] == arm]) for arm in enabled_arms}
    if enabled_arms == ('stock',):
        fully_scored = (len(pairs) == planned == len(runs) and all(r['status'] in STATUSES for r in runs))
        decision = 'baseline_observed_no_candidate_comparison' if fully_scored else 'incomplete_or_interrupted'
        exposed_failures = None
        if header.get('suite') == 'compaction' and fully_scored:
            exposed_failures = {task: sum(r['task'] == task and r['status'] == 'grade_failed'
                                     and (r['metrics'] or {}).get('diagnostic_absent_after_compact') is True
                                     for r in runs) for task in task_ids}
            if repetitions == 3 and max(exposed_failures.values(), default=0) >= 2:
                decision = 'compaction_failure_reproduced'
        per_task = {task: arm_metrics([r for r in runs if r['task'] == task]) for task in task_ids}
        result = {'suite': header.get('suite', 'smoke'), 'source_commit': header.get('source_commit'),
                  'source_commits': header.get('source_commits'),
                  'mode': 'stock_only', 'model': header['model'], 'planned_runs': planned, 'observed_runs': len(runs),
                  'arms': arms, 'per_task': per_task,
                  'exposed_grading_failures': exposed_failures, 'decision': decision}
        if header.get('suite') in V2_SUITES:
            result['calibration_candidates'] = [task for task in task_ids if fully_scored and any(
                row['task'] == task and row['status'] == 'grade_failed'
                and row.get('failure_category') in FUNCTIONAL_FAILURES for row in runs)]
        return result
    complete = [pair for pair in pairs.values() if len(pair) == 2]
    all_scored = (len(pairs) * 2 == planned == len(runs) and len(complete) == len(pairs)
                  and all(r['status'] in STATUSES for r in runs))
    candidate = enabled_arms[1]
    regressions = sum(p['stock']['status'] == 'pass' and p[candidate]['status'] != 'pass' for p in complete)
    scope_violations = sum(r['status'] == 'scope_violation' and r['arm'] == candidate for r in runs)
    have_markers = all(summary['visible_check_runs'] is not None for summary in arms.values())
    wins = losses = None
    if have_markers:
        comparable = [p for p in complete if all(r['status'] == 'pass' for r in p.values())]
        signs = [(p[candidate]['metrics']['visible_check_pass_markers'] > 0)
                 - (p['stock']['metrics']['visible_check_pass_markers'] > 0) for p in comparable]
        wins, losses = signs.count(1), signs.count(-1)
    time_a, time_b = (arms[a]['median_seconds'] for a in enabled_arms)
    tokens_a, tokens_b = (arms[a]['assistant_reported_tokens']['totalTokens'] for a in enabled_arms)
    suite_name = header.get('suite', 'smoke')
    functional_wins = None
    if suite_name == 'compaction' and candidate == 'compaction_hint':
        functional_wins = sum(p['stock']['status'] == 'grade_failed' and p[candidate]['status'] == 'pass'
                              and all((row['metrics'] or {}).get('diagnostic_absent_after_compact') is True
                                      for row in p.values()) for p in complete)
    elif suite_name in V2_SUITES:
        functional_wins = sum(p['stock']['status'] == 'grade_failed'
                              and p['stock'].get('failure_category') in FUNCTIONAL_FAILURES
                              and p[candidate]['status'] == 'pass' for p in complete)
    if not all_scored:
        decision = 'incomplete_or_interrupted'
    elif regressions or scope_violations or (functional_wins is not None and functional_wins < 2):
        decision = 'do_not_advance'
    elif suite_name not in V2_SUITES and not have_markers:
        decision = 'verification_instrumentation_missing'
    elif suite_name not in V2_SUITES and (losses or (functional_wins is None and wins < 2)):
        decision = 'do_not_advance'
    elif None in (tokens_a, tokens_b) or time_b > 1.2 * time_a or tokens_b > 1.2 * tokens_a:
        decision = 'inspect_usage_before_advancing'
    else:
        decision = 'pilot_gate_passed_not_a_default_change'
    return {
        'suite': suite_name, 'split': header['split'], 'model': header['model'],
        'planned_runs': planned, 'observed_runs': len(runs), 'complete_pairs': len(complete), 'arms': arms,
        'paired_functional_regressions': regressions, 'paired_exposed_functional_wins': functional_wins,
        'candidate_scope_violations': scope_violations,
        'paired_verification_wins': wins, 'paired_verification_losses': losses, 'decision': decision,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metrics', type=Path)
    args = parser.parse_args()
    try:
        rows = [json.loads(line) for line in args.metrics.read_text(encoding='utf-8').split('\n') if line.strip()]
        print(json.dumps(report(rows), indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        parser.error(f'invalid local metrics file ({type(error).__name__})')


if __name__ == '__main__':
    main()
