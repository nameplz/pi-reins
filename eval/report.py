#!/usr/bin/env python3
"""Summarize local Pi Reins metrics without opening sessions or contacting a provider (v3)."""
from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
import json
import math
from pathlib import Path
from statistics import median
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan as plan_mod

ARMS = ('stock', 'template')
V2_SUITES = ('swebench', 'tbench', 'stateful', 'resume-after-edit', 'medium-dev')
FUNCTIONAL_FAILURES = {'localization_miss', 'regression_introduced', 'partial_fix',
                       'constraint_forgotten', 'test_failed'}
STATUSES = ('pass', 'grade_failed', 'scope_violation')
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')
DEFAULT_PRICING_PATH = Path(__file__).resolve().parent / 'pricing.json'
ONE_MILLION = Decimal('1000000')


def counter(value):
    return type(value) is int and value >= 0


def total(values):
    return sum(values) if values and all(counter(v) for v in values) else None


def _finite_nonneg(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def nearest_rank_percentile(values: list[float], pct: float) -> float | None:
    clean = sorted(float(v) for v in values if _finite_nonneg(v))
    if not clean:
        return None
    rank = max(1, math.ceil((pct / 100.0) * len(clean)))
    return round(clean[rank - 1], 3)


def distribution_stats(values: list[Any]) -> dict[str, Any]:
    clean = [float(v) for v in values if _finite_nonneg(v)]
    missing = len(values) - len(clean)
    if not clean:
        return {
            'n': 0, 'missing': missing, 'sum': None,
            'median': None, 'p90': None, 'min': None, 'max': None,
        }
    return {
        'n': len(clean),
        'missing': missing,
        'sum': round(sum(clean), 3),
        'median': round(median(clean), 3),
        'p90': nearest_rank_percentile(clean, 90.0),
        'min': round(min(clean), 3),
        'max': round(max(clean), 3),
    }


def load_pricing(path: Path | None = None) -> dict[str, Any]:
    target = path or DEFAULT_PRICING_PATH
    if not target.is_file():
        return {'models': {}, 'pricing_sha256': None}
    raw = target.read_bytes()
    data = json.loads(raw.decode('utf-8'))
    data['pricing_sha256'] = plan_mod.sha256_bytes(raw)
    return data


def lookup_model_pricing(pricing_table: dict[str, Any] | None, model: str | None) -> dict[str, Decimal] | None:
    if not pricing_table or not model:
        return None
    models = pricing_table.get('models') or {}
    entry = models.get(model)
    if entry is None and '/' in model:
        entry = models.get(model.split('/', 1)[1])
    if not isinstance(entry, dict):
        return None
    try:
        return {
            'input': Decimal(str(entry['input'])),
            'cache_read': Decimal(str(entry['cache_read'])),
            'cache_write': Decimal(str(entry.get('cache_write', '0.00'))),
            'output': Decimal(str(entry['output'])),
        }
    except Exception:
        return None


def _row_usage_is_complete(row: dict[str, Any], *, is_v3: bool = False) -> bool:
    if row.get('status') in ('timeout', 'rate_limited', 'output_limit', 'invalid_jsonl', 'interrupted', 'terminated'):
        return False
    metrics = row.get('metrics') or {}
    u_status = row.get('usage_status') if 'usage_status' in row else metrics.get('usage_status')
    if is_v3:
        if u_status != 'complete':
            return False
    elif u_status is not None and u_status != 'complete':
        return False
    tokens = metrics.get('assistant_reported_tokens') or {}
    inp, cr, out, cw, tot = (tokens.get(k) for k in ('input', 'cacheRead', 'output', 'cacheWrite', 'totalTokens'))
    if not (counter(inp) and counter(cr) and counter(out)):
        return False
    if counter(tot) and tot != (inp + cr + out + (cw if counter(cw) else 0)):
        return False
    return True


def row_cost_usd(row: dict[str, Any], rates: dict[str, Decimal] | None, *, is_v3: bool = False) -> tuple[Decimal | None, Decimal | None]:
    """Return (exact_cost_usd, lower_bound_cost_usd) using Decimal math (#25)."""
    if rates is None:
        return None, None
    metrics = row.get('metrics') or {}
    tokens = metrics.get('assistant_reported_tokens') or {}
    inp = tokens.get('input')
    cr = tokens.get('cacheRead')
    out = tokens.get('output')
    cw = tokens.get('cacheWrite')

    u_complete = _row_usage_is_complete(row, is_v3=is_v3)
    paid_cwrite_ok = (rates['cache_write'] == Decimal('0')) or counter(cw)

    if u_complete and paid_cwrite_ok:
        cost = (
            Decimal(inp) * rates['input']
            + Decimal(cr) * rates['cache_read']
            + Decimal(out) * rates['output']
        )
        if counter(cw):
            cost += Decimal(cw) * rates['cache_write']
        exact = cost / ONE_MILLION
        return exact, exact

    # Lower bound from observed_tokens if partially available
    obs = metrics.get('observed_tokens') or tokens
    lb = Decimal('0')
    any_obs = False
    if counter(obs.get('input')):
        lb += Decimal(obs['input']) * rates['input']
        any_obs = True
    if counter(obs.get('cacheRead')):
        lb += Decimal(obs['cacheRead']) * rates['cache_read']
        any_obs = True
    if counter(obs.get('output')):
        lb += Decimal(obs['output']) * rates['output']
        any_obs = True
    if counter(obs.get('cacheWrite')):
        lb += Decimal(obs['cacheWrite']) * rates['cache_write']
        any_obs = True
    return None, (lb / ONE_MILLION if any_obs else None)


def _row_functional_pass(row: dict[str, Any], *, suite: str | None = None, is_v3: bool = False) -> bool | None:
    """Determine functional pass strictly without cross-axis fallback (#10)."""
    if 'functional_status' in row:
        fs = row['functional_status']
        if fs in ('pass', 'fail'):
            return fs == 'pass'
        return None  # not_run / ungradable / grader_error -> excluded!
    if 'public_contract_status' in row or (is_v3 and suite == 'swebench'):
        pcs = row.get('public_contract_status')
        if pcs in STATUSES:
            return pcs == 'pass'
        return None  # grader_invalid / not_applicable / missing -> NEVER fall back to upstream_status!
    if row.get('status') in STATUSES:
        return row['status'] == 'pass'
    return None


def _row_upstream_pass(row: dict[str, Any]) -> bool | None:
    if 'upstream_status' in row:
        us = row['upstream_status']
        if us in STATUSES:
            return us == 'pass'
        return None
    if row.get('status') in STATUSES:
        return row['status'] == 'pass'
    return None


def _row_strict_pass(row: dict[str, Any]) -> bool | None:
    if row.get('integrity_status') == 'violation':
        return False
    if 'strict_status' in row:
        ss = row['strict_status']
        if ss in ('pass', 'fail'):
            return ss == 'pass'
        return None
    if row.get('status') in STATUSES:
        return row['status'] == 'pass'
    return None


def _row_scope_pass(row: dict[str, Any]) -> bool | None:
    if 'scope_status' in row:
        sc = row['scope_status']
        if sc in ('pass', 'violation'):
            return sc == 'pass'
        return None
    if row.get('status') in STATUSES:
        return row['status'] != 'scope_violation'
    return None


def _paired_axis_summary(pairs_dict: dict[tuple[str, int], dict[str, Any]], candidate: str, getter) -> dict[str, Any]:
    stock_wins = candidate_wins = both_pass = both_fail = comparable = 0
    pair_ids = []
    for (tid, rep_num), pair in pairs_dict.items():
        if len(pair) < 2:
            continue
        s_val = getter(pair['stock'])
        c_val = getter(pair[candidate])
        if s_val is None or c_val is None:
            continue
        comparable += 1
        pair_ids.append(f'{tid}#rep{rep_num}')
        if s_val and c_val:
            both_pass += 1
        elif not s_val and not c_val:
            both_fail += 1
        elif s_val and not c_val:
            stock_wins += 1
        else:
            candidate_wins += 1
    return {
        'comparable_pairs': comparable,
        'comparable_pair_ids': pair_ids,
        'stock_wins': stock_wins,
        'candidate_wins': candidate_wins,
        'both_pass': both_pass,
        'both_fail': both_fail,
    }


def _row_verified_self_check(row: dict[str, Any], *, is_v3: bool = False) -> int | None:
    m = row.get('metrics') or {}
    sc = m.get('self_check')
    if isinstance(sc, dict) and isinstance(sc.get('visible'), dict):
        vp = sc['visible'].get('verified_passes')
        if counter(vp):
            return vp
    if is_v3:
        return None  # v3 promotion/verification must NEVER silently fall back to raw marker counts (#18)
    mk = m.get('visible_check_pass_markers')
    return mk if counter(mk) else None


def arm_metrics(rows, *, rates: dict[str, Decimal] | None = None, suite: str | None = None, is_v3: bool = False):
    statuses = Counter(row['status'] for row in rows)
    rate_limited_runs = statuses.get('rate_limited', 0)
    timeout_runs = statuses.get('timeout', 0)
    scored_rows = [row for row in rows if row['status'] != 'rate_limited']
    metrics = [row['metrics'] or {} for row in scored_rows]
    failure_categories = Counter(row['failure_category'] for row in scored_rows if row.get('failure_category'))
    tokens = [m.get('assistant_reported_tokens') or {} for m in metrics]
    markers = [m.get('visible_check_pass_markers') for m in metrics]
    verified_checks = [_row_verified_self_check(r, is_v3=is_v3) for r in scored_rows]
    reported_tokens = {key: total([u.get(key) for u in tokens]) for key in TOKEN_FIELDS}
    passes = statuses.get('pass', 0)
    total_tokens = reported_tokens['totalTokens']
    tool_calls = total([m.get('tool_calls') for m in metrics])
    tool_errors = total([m.get('tool_errors') for m in metrics])
    shell_nonzero_exits = total([m.get('shell_nonzero_exits') for m in metrics])
    shell_execution_errors = total([m.get('shell_execution_errors') for m in metrics])
    non_shell_tool_errors = total([m.get('non_shell_tool_errors') for m in metrics])
    edit_errors = total([m.get('edit_errors') for m in metrics])

    wall_vals = [row.get('wall_seconds', row.get('pi_seconds')) for row in scored_rows]
    active_vals = [row.get('active_seconds', (row.get('metrics') or {}).get('active_seconds')) for row in scored_rows]
    backoff_vals = [row.get('backoff_seconds', (row.get('metrics') or {}).get('backoff_seconds')) for row in scored_rows]
    token_totals = [u.get('totalTokens') for u in tokens]

    in_toks, cache_toks = reported_tokens['input'], reported_tokens['cacheRead']
    cache_hit_ratio = (round(cache_toks / (in_toks + cache_toks), 4)
                       if type(in_toks) is int and type(cache_toks) is int and (in_toks + cache_toks) > 0 else None)

    func_vals = [_row_functional_pass(r, suite=suite, is_v3=is_v3) for r in scored_rows if _row_functional_pass(r, suite=suite, is_v3=is_v3) is not None]
    up_vals = [_row_upstream_pass(r) for r in scored_rows if _row_upstream_pass(r) is not None]
    strict_vals = [_row_strict_pass(r) for r in scored_rows if _row_strict_pass(r) is not None]
    scope_vals = [_row_scope_pass(r) for r in scored_rows if _row_scope_pass(r) is not None]

    func_passes = sum(1 for v in func_vals if v)
    up_passes = sum(1 for v in up_vals if v)
    strict_passes = sum(1 for v in strict_vals if v)
    scope_passes = sum(1 for v in scope_vals if v)
    integrity_violations = sum(1 for r in scored_rows if r.get('integrity_status') == 'violation')

    # Budgeted success rate = functional_passes / (functional_scored + model_timeouts) (#25)
    budgeted_denom = len(func_vals) + timeout_runs
    budgeted_success_rate = round(func_passes / budgeted_denom, 4) if budgeted_denom > 0 else None

    exact_costs = []
    lb_costs = []
    for r in scored_rows:
        ex, lb = row_cost_usd(r, rates, is_v3=is_v3)
        if ex is not None:
            exact_costs.append(ex)
        if lb is not None:
            lb_costs.append(lb)

    all_priced = bool(scored_rows) and len(exact_costs) == len(scored_rows)
    total_cost_dec = sum(exact_costs, Decimal('0')) if all_priced else None
    lb_cost_dec = sum(lb_costs, Decimal('0')) if lb_costs else None

    def _fmt_usd(val: Decimal | None) -> float | None:
        return round(float(val), 7) if val is not None else None

    def _cost_per_solve(cost: Decimal | None, solves: int) -> float | None:
        if cost is None or solves <= 0:
            return None
        return round(float(cost / Decimal(solves)), 7)

    non_shell_err_rate = (
        round(non_shell_tool_errors / tool_calls, 4)
        if counter(non_shell_tool_errors) and counter(tool_calls) and tool_calls > 0
        else (0.0 if tool_calls == 0 else None)
    )
    self_check_verified_rate = (
        round(sum(1 for v in verified_checks if v > 0) / len(verified_checks), 4)
        if verified_checks and all(counter(v) for v in verified_checks) else None
    )

    return {
        'runs': len(rows), 'scored_runs': len(scored_rows), 'rate_limited_runs': rate_limited_runs,
        'timeout_runs': timeout_runs, 'integrity_violations': integrity_violations,
        'statuses': dict(statuses),
        'pass_rate': round(passes / len(scored_rows), 4) if scored_rows else None,
        'functional_pass_rate': round(func_passes / len(func_vals), 4) if func_vals else None,
        'upstream_pass_rate': round(up_passes / len(up_vals), 4) if up_vals else None,
        'scope_pass_rate': round(scope_passes / len(scope_vals), 4) if scope_vals else None,
        'strict_pass_rate': round(strict_passes / len(strict_vals), 4) if strict_vals else None,
        'budgeted_success_rate': budgeted_success_rate,
        'failure_categories': dict(failure_categories),
        'median_seconds': median(row['pi_seconds'] for row in scored_rows) if scored_rows else None,
        'median_active_seconds': (median(active_vals) if active_vals and all(_finite_nonneg(v) for v in active_vals) else None),
        'median_backoff_seconds': (median(backoff_vals) if backoff_vals and all(_finite_nonneg(v) for v in backoff_vals) else None),
        'wall_seconds_stats': distribution_stats(wall_vals),
        'active_seconds_stats': distribution_stats(active_vals),
        'backoff_seconds_stats': distribution_stats(backoff_vals),
        'total_tokens_stats': distribution_stats(token_totals),
        'visible_check_runs': sum(m > 0 for m in markers) if markers and all(counter(m) for m in markers) else None,
        'self_check_verified_rate': self_check_verified_rate,
        'tool_calls': tool_calls,
        'tool_errors': tool_errors,
        'shell_nonzero_exits': shell_nonzero_exits,
        'shell_execution_errors': shell_execution_errors,
        'non_shell_tool_errors': non_shell_tool_errors,
        'non_shell_tool_error_rate': non_shell_err_rate,
        'edit_errors': edit_errors,
        'tool_error_rate': (round(tool_errors / tool_calls, 4) if type(tool_calls) is int and type(tool_errors) is int
                            and tool_calls > 0 else (0.0 if tool_calls == 0 else None)),
        'repeated_identical_read_requests': total([m.get('repeated_identical_read_requests') for m in metrics]),
        'assistant_reported_tokens': reported_tokens,
        'cache_hit_ratio': cache_hit_ratio,
        'tokens_per_solved': round(total_tokens / passes, 1) if passes > 0 and total_tokens is not None else None,
        'api_equivalent_cost_usd': _fmt_usd(total_cost_dec),
        'observed_api_cost_lower_bound_usd': _fmt_usd(lb_cost_dec),
        'cost_per_functional_solve_usd': _cost_per_solve(total_cost_dec, func_passes),
        'cost_per_upstream_solve_usd': _cost_per_solve(total_cost_dec, up_passes),
        'cost_per_strict_solve_usd': _cost_per_solve(total_cost_dec, strict_passes),
        'pricing_coverage': {
            'priced_rows': len(exact_costs),
            'total_scored_rows': len(scored_rows),
            'model_pricing_found': rates is not None,
        },
    }


def _complete_pair_cost(pairs_list: list[dict[str, Any]], arm: str, rates: dict[str, Decimal] | None) -> float | None:
    if rates is None or not pairs_list:
        return None
    costs = []
    for pair in pairs_list:
        ex, _ = row_cost_usd(pair[arm], rates)
        if ex is None:
            return None
        costs.append(ex)
    return round(float(sum(costs, Decimal('0'))), 7)


def report(
    records,
    *,
    pricing: dict[str, Any] | None = None,
    attempts: list[dict[str, Any]] | None = None,
    allow_legacy: bool = False,
    allow_legacy_promotion: bool = False,
):
    if not records or records[0].get('type') != 'experiment':
        raise ValueError('expected one experiment header followed by run metrics')
    header = records[0]
    runs = records[1:]

    is_v3 = header.get('plan_schema') == plan_mod.PLAN_SCHEMA
    if is_v3:
        plan_mod.validate_plan(header)
    elif not allow_legacy:
        raise ValueError('legacy non-v3 header rejected; pass --legacy for read-only v2 analysis')

    repetitions, planned = header['repeats'], header['planned_runs']
    if not counter(repetitions) or not 1 <= repetitions <= 5 or not counter(planned) or planned == 0:
        raise ValueError('invalid run plan')
    task_ids = header.get('task_ids')
    if task_ids is None:
        task_ids = sorted({r['task'] for r in runs})
    if not isinstance(task_ids, list) or len(set(task_ids)) != len(task_ids):
        raise ValueError('invalid task ID list')
    enabled_arms = tuple(header.get('arms', ARMS))
    if enabled_arms not in (ARMS, ('stock',), ('stock', 'compaction_hint'), ('stock', 'behavior_probe'),
                            ('stock', 'diff_reviewer'), ('stock', 'contract_check'), ('stock', 'codex')):
        raise ValueError('unsupported experiment arms')
    shard_slots = set(header['executed_slots']) if (is_v3 and header.get('executed_slots') is not None) else None
    pairs = {(task, n): {} for task in task_ids for n in range(1, repetitions + 1)}
    for row in runs:
        if is_v3:
            plan_mod.validate_slot(row, header, executed_slots=shard_slots, require_slot_index=True)
        arm, key = row['arm'], (row['task'], row['repetition'])
        if arm not in enabled_arms or key not in pairs or arm in pairs[key]:
            raise ValueError('invalid or duplicate task/repetition/arm')
        seconds = row['pi_seconds']
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError('invalid duration')
        pairs[key][arm] = row

    pricing_table = pricing if pricing is not None else load_pricing()
    rates = lookup_model_pricing(pricing_table, header.get('model'))
    suite_name = header.get('suite', 'smoke')

    arms = {arm: arm_metrics([r for r in runs if r['arm'] == arm], rates=rates, suite=suite_name, is_v3=is_v3) for arm in enabled_arms}
    attempt_summary = None
    ledger_complete = not is_v3
    if attempts is not None:
        attempts_by_slot: dict[int, list[dict[str, Any]]] = {}
        if is_v3:
            seen_att = set()
            for a in attempts:
                if a.get('plan_hash') != header['plan_hash']:
                    raise ValueError('attempt ledger plan_hash does not match experiment header')
                s_idx, _ = plan_mod.validate_slot(a, header, executed_slots=shard_slots, require_slot_index=True)
                att_num = a.get('attempt')
                if type(att_num) is not int or att_num < 1 or (s_idx, att_num) in seen_att:
                    raise ValueError(f'invalid or duplicate attempt ({s_idx}, {att_num!r}) in attempts ledger')
                seen_att.add((s_idx, att_num))
                attempts_by_slot.setdefault(s_idx, []).append(a)
            for s_idx, recs in attempts_by_slot.items():
                ordered = sorted(r['attempt'] for r in recs)
                if ordered != list(range(1, len(ordered) + 1)):
                    raise ValueError(f'non-contiguous attempt numbers for slot {s_idx}: {ordered!r}')
            ledger_complete = bool(runs) and bool(attempts)
            if ledger_complete:
                for row in runs:
                    s_idx = row['slot_index']
                    slot_recs = sorted(attempts_by_slot.get(s_idx, []), key=lambda r: r['attempt'])
                    if not slot_recs:
                        ledger_complete = False
                        break
                    att_count = row.get('attempt_count')
                    if att_count is not None and att_count != len(slot_recs):
                        raise ValueError(
                            f'attempt_count mismatch for slot {s_idx}: row={att_count}, ledger={len(slot_recs)}'
                        )
        attempt_summary = {
            'total_attempts': len(attempts),
            'statuses': dict(Counter(a.get('status') for a in attempts)),
            'total_retry_wait_seconds': round(sum(float(a.get('retry_wait_seconds') or 0.0) for a in attempts), 3),
            'ledger_complete': ledger_complete,
        }

    pricing_meta = {
        'version': pricing_table.get('version'),
        'updated_at': pricing_table.get('updated_at'),
        'source_url': pricing_table.get('source_url'),
        'pricing_sha256': pricing_table.get('pricing_sha256'),
    }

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
        per_task = {task: arm_metrics([r for r in runs if r['task'] == task], rates=rates, suite=suite_name) for task in task_ids}
        result = {'suite': suite_name, 'source_commit': header.get('source_commit'),
                  'source_commits': header.get('source_commits'),
                  'mode': 'stock_only', 'model': header['model'], 'planned_runs': planned, 'observed_runs': len(runs),
                  'legacy_mode': not is_v3, 'pricing': pricing_meta,
                  'arms': arms, 'per_task': per_task,
                  'exposed_grading_failures': exposed_failures, 'decision': decision}
        if attempt_summary is not None:
            result['attempts'] = attempt_summary
        if header.get('suite') in V2_SUITES:
            result['calibration_candidates'] = [task for task in task_ids if fully_scored and any(
                row['task'] == task and row['status'] == 'grade_failed'
                and row.get('failure_category') in FUNCTIONAL_FAILURES for row in runs)]
        return result

    complete = [pair for pair in pairs.values() if len(pair) == 2]
    all_scored = (len(pairs) * 2 == planned == len(runs) and len(complete) == len(pairs)
                  and all(r['status'] in STATUSES for r in runs))
    candidate = enabled_arms[1]

    func_complete = [p for p in complete if _row_functional_pass(p['stock'], suite=suite_name, is_v3=is_v3) is not None and _row_functional_pass(p[candidate], suite=suite_name, is_v3=is_v3) is not None]
    up_complete = [p for p in complete if _row_upstream_pass(p['stock']) is not None and _row_upstream_pass(p[candidate]) is not None]
    usage_complete = [p for p in complete if _row_usage_is_complete(p['stock'], is_v3=is_v3) and _row_usage_is_complete(p[candidate], is_v3=is_v3)]
    priced_complete = [
        p for p in complete
        if row_cost_usd(p['stock'], rates, is_v3=is_v3)[0] is not None and row_cost_usd(p[candidate], rates, is_v3=is_v3)[0] is not None
    ]
    timing_complete = [
        p for p in complete
        if _finite_nonneg(p['stock'].get('active_seconds', (p['stock'].get('metrics') or {}).get('active_seconds')))
        and _finite_nonneg(p[candidate].get('active_seconds', (p[candidate].get('metrics') or {}).get('active_seconds')))
    ]
    priced_pair_ids = [
        f'{tid}#rep{rep_num}' for (tid, rep_num), p in pairs.items()
        if len(p) == 2 and row_cost_usd(p['stock'], rates, is_v3=is_v3)[0] is not None
        and row_cost_usd(p[candidate], rates, is_v3=is_v3)[0] is not None
    ]
    timing_pair_ids = [
        f'{tid}#rep{rep_num}' for (tid, rep_num), p in pairs.items()
        if len(p) == 2
        and _finite_nonneg(p['stock'].get('active_seconds', (p['stock'].get('metrics') or {}).get('active_seconds')))
        and _finite_nonneg(p[candidate].get('active_seconds', (p[candidate].get('metrics') or {}).get('active_seconds')))
    ]
    both_solved_pair_ids = [
        f'{tid}#rep{rep_num}' for (tid, rep_num), p in pairs.items()
        if len(p) == 2
        and _row_functional_pass(p['stock'], suite=suite_name, is_v3=is_v3) is True
        and _row_functional_pass(p[candidate], suite=suite_name, is_v3=is_v3) is True
    ]
    excluded_pairs = []
    for (tid, rep_num), pair in pairs.items():
        if len(pair) < 2:
            excluded_pairs.append({'task': tid, 'repetition': rep_num, 'reason': 'missing_arm'})
        elif pair['stock']['status'] not in STATUSES or pair[candidate]['status'] not in STATUSES:
            excluded_pairs.append({
                'task': tid, 'repetition': rep_num,
                'reason': f"{pair['stock']['status']}_vs_{pair[candidate]['status']}",
            })
        elif _row_functional_pass(pair['stock'], suite=suite_name, is_v3=is_v3) is None or _row_functional_pass(pair[candidate], suite=suite_name, is_v3=is_v3) is None:
            excluded_pairs.append({
                'task': tid, 'repetition': rep_num,
                'reason': 'functional_axis_ungraded_or_invalid',
            })

    coverage = {
        'planned_pairs': len(pairs),
        'both_rows_present': len(complete),
        'functional_complete_pairs': len(func_complete),
        'upstream_complete_pairs': len(up_complete),
        'usage_complete_pairs': len(usage_complete),
        'priced_complete_pairs': len(priced_complete),
        'priced_complete_pair_ids': priced_pair_ids,
        'timing_complete_pairs': len(timing_complete),
        'timing_complete_pair_ids': timing_pair_ids,
        'excluded_pairs': excluded_pairs,
    }
    paired_axes = {
        'functional': _paired_axis_summary(pairs, candidate, lambda r: _row_functional_pass(r, suite=suite_name, is_v3=is_v3)),
        'upstream': _paired_axis_summary(pairs, candidate, _row_upstream_pass),
        'strict': _paired_axis_summary(pairs, candidate, _row_strict_pass),
        'scope': _paired_axis_summary(pairs, candidate, _row_scope_pass),
    }
    integrity_violation_count = sum(1 for r in runs if r.get('integrity_status') == 'violation')

    if enabled_arms == ('stock', 'codex'):
        comparable = [
            p for p in complete
            if p['stock']['status'] in STATUSES and p['codex']['status'] in STATUSES
            and _row_functional_pass(p['stock'], suite=suite_name, is_v3=is_v3) is not None
            and _row_functional_pass(p['codex'], suite=suite_name, is_v3=is_v3) is not None
        ]
        stock_wins = sum(
            _row_functional_pass(p['stock'], suite=suite_name, is_v3=is_v3) is True
            and _row_functional_pass(p['codex'], suite=suite_name, is_v3=is_v3) is False
            for p in comparable
        )
        codex_wins = sum(
            _row_functional_pass(p['codex'], suite=suite_name, is_v3=is_v3) is True
            and _row_functional_pass(p['stock'], suite=suite_name, is_v3=is_v3) is False
            for p in comparable
        )
        ties = len(comparable) - stock_wins - codex_wins
        per_task = {
            task: {arm: arm_metrics([r for r in runs if r['task'] == task and r['arm'] == arm], rates=rates, suite=suite_name, is_v3=is_v3) for arm in enabled_arms}
            for task in task_ids
        }
        fully_complete = all_scored and len(func_complete) == len(pairs) and ledger_complete
        decision = 'head_to_head_comparison_complete' if fully_complete else 'incomplete_or_interrupted'
        if fully_complete and integrity_violation_count > 0:
            decision = 'head_to_head_complete_with_integrity_violations'
        res = {
            'suite': suite_name, 'split': header['split'], 'model': header['model'],
            'codex': header.get('codex'), 'force_compact': header.get('force_compact'),
            'legacy_mode': not is_v3, 'pricing': pricing_meta,
            'planned_runs': planned, 'observed_runs': len(runs), 'complete_pairs': len(complete),
            'comparable_pairs': len(comparable), 'coverage': coverage, 'paired': paired_axes,
            'both_solved_pairs': len(both_solved_pair_ids),
            'both_solved_pair_ids': both_solved_pair_ids,
            'integrity_violations': integrity_violation_count,
            'comparable_pair_costs_usd': {
                'stock': _complete_pair_cost(comparable, 'stock', rates),
                'codex': _complete_pair_cost(comparable, 'codex', rates),
            },
            'arms': arms, 'per_task': per_task,
            'paired_stock_wins': stock_wins, 'paired_codex_wins': codex_wins, 'paired_ties': ties,
            'decision': decision,
        }
        if attempt_summary is not None:
            res['attempts'] = attempt_summary
        return res

    regressions = sum(p['stock']['status'] == 'pass' and p[candidate]['status'] != 'pass' for p in complete)
    scope_violations = sum(r['status'] == 'scope_violation' and r['arm'] == candidate for r in runs)
    have_markers = all(summary['visible_check_runs'] is not None for summary in arms.values())
    wins = losses = None
    if have_markers:
        comparable = [p for p in complete if all(r['status'] == 'pass' for r in p.values())]
        signs = [
            ((_row_verified_self_check(p[candidate]) or 0) > 0)
            - ((_row_verified_self_check(p['stock']) or 0) > 0)
            for p in comparable
        ]
        wins, losses = signs.count(1), signs.count(-1)
    time_a, time_b = (arms[a]['median_seconds'] for a in enabled_arms)
    tokens_a, tokens_b = (arms[a]['assistant_reported_tokens']['totalTokens'] for a in enabled_arms)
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
    elif regressions or scope_violations or integrity_violation_count or (functional_wins is not None and functional_wins < 2):
        decision = 'do_not_advance'
    elif suite_name not in V2_SUITES and not have_markers:
        decision = 'verification_instrumentation_missing'
    elif suite_name not in V2_SUITES and (losses or (functional_wins is None and wins < 2)):
        decision = 'do_not_advance'
    elif None in (tokens_a, tokens_b) or time_b > 1.2 * time_a or tokens_b > 1.2 * tokens_a:
        decision = 'inspect_usage_before_advancing'
    elif (not is_v3) and (not allow_legacy_promotion):
        decision = 'legacy_read_only_no_promotion'
    else:
        decision = 'pilot_gate_passed_not_a_default_change'
    res = {
        'suite': suite_name, 'split': header['split'], 'model': header['model'],
        'legacy_mode': not is_v3, 'pricing': pricing_meta,
        'planned_runs': planned, 'observed_runs': len(runs), 'complete_pairs': len(complete),
        'coverage': coverage, 'paired': paired_axes, 'arms': arms,
        'integrity_violations': integrity_violation_count,
        'paired_functional_regressions': regressions, 'paired_exposed_functional_wins': functional_wins,
        'candidate_scope_violations': scope_violations,
        'paired_verification_wins': wins, 'paired_verification_losses': losses, 'decision': decision,
    }
    if attempt_summary is not None:
        res['attempts'] = attempt_summary
    return res


def format_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Benchmark Report: {summary.get('suite')} ({summary.get('model')})",
        '',
        f"- Decision: `{summary.get('decision')}`",
        f"- Planned runs: {summary.get('planned_runs')}, Observed runs: {summary.get('observed_runs')}",
        '',
        '| Arm | Scored | Pass Rate | Functional | Upstream | Active Med / P90 (s) | API Cost (USD) |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: |',
    ]
    for arm_name, data in (summary.get('arms') or {}).items():
        act = data.get('active_seconds_stats') or {}
        lines.append(
            f"| {arm_name} | {data.get('scored_runs')} | {data.get('pass_rate')} "
            f"| {data.get('functional_pass_rate')} | {data.get('upstream_pass_rate')} "
            f"| {act.get('median')} / {act.get('p90')} | {data.get('api_equivalent_cost_usd')} |"
        )
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metrics', type=Path)
    parser.add_argument('--attempts', type=Path, default=None, help='optional attempts.jsonl ledger')
    parser.add_argument('--pricing', type=Path, default=None, help='optional pricing.json override')
    parser.add_argument('--legacy', action='store_true', help='allow read-only analysis of legacy v2 JSONL headers')
    parser.add_argument('--format', choices=('json', 'markdown'), default='json')
    parser.add_argument('--output', type=Path, default=None, help='optional output file path')
    args = parser.parse_args()
    try:
        rows = [json.loads(line) for line in args.metrics.read_text(encoding='utf-8').split('\n') if line.strip()]
        attempts_rows = (
            [json.loads(line) for line in args.attempts.read_text(encoding='utf-8').split('\n') if line.strip()]
            if args.attempts is not None else None
        )
        pricing_table = load_pricing(args.pricing)
        summary = report(
            rows, pricing=pricing_table, attempts=attempts_rows,
            allow_legacy=args.legacy, allow_legacy_promotion=False,
        )
        rendered = format_markdown(summary) if args.format == 'markdown' else json.dumps(summary, indent=2) + '\n'
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding='utf-8')
        else:
            print(rendered, end='')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        parser.error(f'invalid local metrics file ({type(error).__name__}: {error})')


if __name__ == '__main__':
    main()
