#!/usr/bin/env python3
"""Summarize local Pi Reins metrics without opening sessions or contacting a provider."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median

ARMS = ('stock', 'template')
STATUSES = ('pass', 'grade_failed', 'scope_violation')
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')


def counter(value):
    return type(value) is int and value >= 0


def total(values):
    return sum(values) if values and all(counter(v) for v in values) else None


def arm_metrics(rows):
    metrics = [row['metrics'] or {} for row in rows]
    statuses = Counter(row['status'] for row in rows)
    tokens = [m.get('assistant_reported_tokens') or {} for m in metrics]
    markers = [m.get('visible_check_pass_markers') for m in metrics]
    return {
        'runs': len(rows), 'statuses': dict(statuses),
        'median_seconds': median(row['pi_seconds'] for row in rows) if rows else None,
        'visible_check_runs': sum(m > 0 for m in markers) if markers and all(counter(m) for m in markers) else None,
        'tool_calls': total([m.get('tool_calls') for m in metrics]),
        'tool_errors': total([m.get('tool_errors') for m in metrics]),
        'assistant_reported_tokens': {key: total([u.get(key) for u in tokens]) for key in TOKEN_FIELDS},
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
    pairs = {(task, n): {} for task in task_ids for n in range(1, repetitions + 1)}
    for row in runs:
        arm, key = row['arm'], (row['task'], row['repetition'])
        if arm not in ARMS or key not in pairs or arm in pairs[key]:
            raise ValueError('invalid or duplicate task/repetition/arm')
        seconds = row['pi_seconds']
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError('invalid duration')
        pairs[key][arm] = row
    arms = {arm: arm_metrics([r for r in runs if r['arm'] == arm]) for arm in ARMS}
    complete = [pair for pair in pairs.values() if len(pair) == 2]
    all_scored = (len(pairs) * 2 == planned == len(runs) and len(complete) == len(pairs)
                  and all(r['status'] in STATUSES for r in runs))
    regressions = sum(p['stock']['status'] == 'pass' and p['template']['status'] != 'pass' for p in complete)
    scope_violations = sum(r['status'] == 'scope_violation' and r['arm'] == 'template' for r in runs)
    have_markers = all(summary['visible_check_runs'] is not None for summary in arms.values())
    wins = losses = None
    if have_markers:
        comparable = [p for p in complete if all(r['status'] == 'pass' for r in p.values())]
        signs = [(p['template']['metrics']['visible_check_pass_markers'] > 0)
                 - (p['stock']['metrics']['visible_check_pass_markers'] > 0) for p in comparable]
        wins, losses = signs.count(1), signs.count(-1)
    time_a, time_b = (arms[a]['median_seconds'] for a in ARMS)
    tokens_a, tokens_b = (arms[a]['assistant_reported_tokens']['totalTokens'] for a in ARMS)
    if not all_scored:
        decision = 'incomplete_or_interrupted'
    elif not have_markers:
        decision = 'verification_instrumentation_missing'
    elif regressions or scope_violations or wins < 2 or losses:
        decision = 'do_not_advance'
    elif None in (tokens_a, tokens_b) or time_b > 1.2 * time_a or tokens_b > 1.2 * tokens_a:
        decision = 'inspect_usage_before_advancing'
    else:
        decision = 'pilot_gate_passed_not_a_default_change'
    return {
        'suite': header.get('suite', 'smoke'), 'split': header['split'], 'model': header['model'],
        'planned_runs': planned, 'observed_runs': len(runs), 'complete_pairs': len(complete), 'arms': arms,
        'paired_functional_regressions': regressions, 'candidate_scope_violations': scope_violations,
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
