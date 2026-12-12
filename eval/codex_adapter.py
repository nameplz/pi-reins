"""Codex CLI 0.174.0 adapter, JSONL telemetry parser, and active/backoff timing helpers (v3)."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import telemetry

CODEX_VERSION = '0.174.0'
CODEX_VERSION_FULL = 'codex-cli 0.174.0'
ALLOWED_CODEX_EFFORTS = ('low', 'medium', 'high')
TOKEN_FIELDS = telemetry.TOKEN_FIELDS
VISIBLE_PASS = telemetry.VISIBLE_PASS
CODEX_CLEAN_FLAGS = (
    '--ignore-user-config',
    '--ignore-rules',
    '--skip-git-repo-check',
    '--dangerously-bypass-approvals-and-sandbox',
    '--json',
    '-c',
    'analytics.enabled=false',
)
RATE_LIMIT_HINTS = (
    '429',
    'rate_limit',
    'rate limit',
    'usage_limit',
    'usage limit',
    'too many requests',
    'quota',
)
READ_CMD_RE = telemetry.READ_CMD_RE
RETRY_AFTER_RE = re.compile(r'(?:try again in|retry after|wait)\s+(\d+)\s*(s|sec|seconds|m|min|minutes)?', re.I)


def validate_codex_effort(thinking: str) -> str:
    """Validate head-to-head effort level strictly without silent remapping."""
    if thinking not in ALLOWED_CODEX_EFFORTS:
        raise ValueError(
            f'unsupported Codex effort {thinking!r}; head-to-head runs require one of {ALLOWED_CODEX_EFFORTS}'
        )
    return thinking


def build_codex_argv(codex_bin, model_id, thinking, prompt, *, ephemeral=True, thread_id=None):
    """Build clean non-interactive Codex CLI invocation for single-turn or multi-turn resume."""
    effort = validate_codex_effort(thinking)
    if thread_id is None:
        flags = [*CODEX_CLEAN_FLAGS]
        if ephemeral:
            flags.append('--ephemeral')
        return [
            codex_bin, 'exec', *flags,
            '-m', model_id,
            '-c', f'model_reasoning_effort={effort}',
            '--', prompt,
        ]
    return [
        codex_bin, 'exec', 'resume', *CODEX_CLEAN_FLAGS,
        '-m', model_id,
        '-c', f'model_reasoning_effort={effort}',
        thread_id, prompt,
    ]


def classify_provider_signal(text):
    lower = str(text or '').lower()
    for kind, hints in (
        ('quota_or_rate_limit', RATE_LIMIT_HINTS),
        ('authorization', ('401', '403', 'unauthorized', 'forbidden', 'permission')),
        ('model_unavailable', ('404', 'model_not_found', 'model not found')),
        ('connection', ('econn', 'fetch failed', 'network', 'socket', 'connection', 'websocket')),
        ('invalid_request', ('400', 'invalid_request')),
    ):
        if any(hint in lower for hint in hints):
            return kind
    return None


def parse_retry_after_seconds(text):
    match = RETRY_AFTER_RE.search(str(text or ''))
    if not match:
        return None
    amount = int(match.group(1))
    unit = (match.group(2) or 's').lower()
    return amount * 60 if unit.startswith('m') else amount


def timing_breakdown(records, line_timestamps, *, backend='pi'):
    """Split observed stream duration into active_seconds and backoff_seconds using line arrival timestamps.

    Returns (None, None) when fewer than 2 events are observed (single event has no interval).
    """
    if not line_timestamps or len(line_timestamps) != len(records) or len(records) < 2:
        return None, None
    active = 0.0
    backoff = 0.0
    in_backoff = False
    for idx in range(len(records)):
        rec = records[idx]
        if idx > 0:
            delta = max(0.0, line_timestamps[idx] - line_timestamps[idx - 1])
            if in_backoff:
                backoff += delta
            else:
                active += delta
        ev_type = rec.get('type', '')
        if backend == 'pi':
            if ev_type == 'auto_retry_start':
                in_backoff = True
            elif ev_type in ('auto_retry_end', 'turn_start', 'message_start', 'tool_execution_start', 'agent_settled'):
                in_backoff = False
        else:
            msg = str(rec.get('message') or (rec.get('error') or {}).get('message') or '').lower()
            if ev_type == 'error' and ('reconnecting' in msg or any(h in msg for h in RATE_LIMIT_HINTS)):
                in_backoff = True
            elif ev_type in ('turn.started', 'item.started', 'item.completed', 'turn.completed'):
                in_backoff = False
    return round(active, 3), round(backoff, 3)


def parse_codex_events(raw):
    if not raw:
        return
    if not raw.endswith(b'\n'):
        raise ValueError('truncated Codex JSONL')
    for line in raw.split(b'\n')[:-1]:
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError('invalid Codex event')
        yield record


def _normalize_codex_thread_usage(
    thread_snapshots: dict[str, list[dict[str, Any]]],
    *,
    turn_completed: int,
    complete: bool,
) -> tuple[dict[str, int | None], dict[str, int | None], str, str, int]:
    """Validate and normalize per-thread cumulative usage snapshots strictly.

    Validates all fields before skipping 0/0, checks monotonic non-decreasing per field
    (input, output, cached_input, cache_write_input), and never coerces missing fields to 0.
    """
    empty_tokens: dict[str, int | None] = {k: None for k in TOKEN_FIELDS}
    if not thread_snapshots:
        return dict(empty_tokens), dict(empty_tokens), 'missing', 'unavailable', turn_completed

    final_snapshots: list[dict[str, Any]] = []
    unmetered_turns = 0
    invalid = False

    for snaps in thread_snapshots.values():
        prev_in: int | None = None
        prev_out: int | None = None
        prev_cached: int | None = None
        prev_cwrite: int | None = None
        valid_thread_snaps: list[dict[str, Any]] = []
        for u in snaps:
            if not isinstance(u, dict) or not u:
                unmetered_turns += 1
                continue
            inp = u.get('input_tokens')
            out = u.get('output_tokens')
            cached = u.get('cached_input_tokens')
            cwrite = u.get('cache_write_input_tokens')

            # Validate ALL types strictly BEFORE checking 0/0!
            if not telemetry.is_nonneg_int(inp) or not telemetry.is_nonneg_int(out):
                invalid = True
                break
            if cached is not None and (not telemetry.is_nonneg_int(cached) or cached > inp):
                invalid = True
                break
            if cwrite is not None and not telemetry.is_nonneg_int(cwrite):
                invalid = True
                break
            if (inp + out) == 0:
                unmetered_turns += 1
                continue

            # Monotonic non-decreasing checks across EVERY cumulative field on the same thread
            if prev_in is not None and inp < prev_in:
                invalid = True
                break
            if prev_out is not None and out < prev_out:
                invalid = True
                break
            if prev_cached is not None and cached is not None and cached < prev_cached:
                invalid = True
                break
            if prev_cwrite is not None and cwrite is not None and cwrite < prev_cwrite:
                invalid = True
                break

            prev_in, prev_out = inp, out
            if cached is not None:
                prev_cached = cached
            if cwrite is not None:
                prev_cwrite = cwrite
            valid_thread_snaps.append(u)
        if invalid:
            break
        if valid_thread_snaps:
            final_snapshots.append(valid_thread_snaps[-1])

    if invalid:
        return dict(empty_tokens), dict(empty_tokens), 'invalid', 'unavailable', unmetered_turns

    if not final_snapshots:
        return dict(empty_tokens), dict(empty_tokens), 'missing', 'unavailable', unmetered_turns

    total_in_raw = sum(u['input_tokens'] for u in final_snapshots)
    out_toks = sum(u['output_tokens'] for u in final_snapshots)

    has_all_cached = all('cached_input_tokens' in u and u['cached_input_tokens'] is not None for u in final_snapshots)
    if has_all_cached:
        cache_read: int | None = sum(u['cached_input_tokens'] for u in final_snapshots)
        uncached_in: int | None = total_in_raw - cache_read
    else:
        cache_read = None
        uncached_in = None

    has_any_cwrite = any('cache_write_input_tokens' in u and u['cache_write_input_tokens'] is not None for u in final_snapshots)
    has_all_cwrite = all('cache_write_input_tokens' in u and u['cache_write_input_tokens'] is not None for u in final_snapshots)
    if has_all_cwrite:
        cache_write: int | None = sum(u['cache_write_input_tokens'] for u in final_snapshots)
        cache_write_reporting = 'reported'
    else:
        cache_write = None
        cache_write_reporting = 'partial' if has_any_cwrite else 'unavailable'

    observed: dict[str, int | None] = {
        'input': uncached_in,
        'output': out_toks,
        'cacheRead': cache_read,
        'cacheWrite': cache_write,
        'totalTokens': total_in_raw + out_toks,
    }

    if not complete or unmetered_turns > 0 or not has_all_cached:
        usage_status = 'partial'
    else:
        usage_status = 'complete'

    return dict(observed), dict(observed), usage_status, cache_write_reporting, unmetered_turns


def summarize_codex(raw, *, line_timestamps=None, visible_pass=VISIBLE_PASS, allow_partial=False):
    """Parse `codex exec --json` output into the normalized v3 Pi Reins metrics schema."""
    if allow_partial and raw and not raw.endswith(b'\n'):
        last_nl = raw.rfind(b'\n')
        raw = raw[:last_nl + 1] if last_nl >= 0 else b''
    records = list(parse_codex_events(raw))
    thread_ids: list[str] = []
    thread_id = None
    assistant_messages = 0
    retries = 0
    turn_completed = 0
    turn_failed = False
    error_messages: list[tuple[int, str]] = []
    last_completed_idx = -1
    thread_snapshots: dict[str, list[dict[str, Any]]] = {}
    current_thread = None

    for idx, rec in enumerate(records):
        ev = rec['type']
        if ev == 'thread.started' and isinstance(rec.get('thread_id'), str):
            tid = rec['thread_id']
            if tid not in thread_ids:
                thread_ids.append(tid)
            thread_id = tid
            current_thread = tid
        elif ev == 'error':
            msg = str(rec.get('message') or '')
            if msg:
                error_messages.append((idx, msg))
                if 'reconnecting' in msg.lower():
                    retries += 1
        elif ev == 'turn.failed':
            turn_failed = True
            msg = str((rec.get('error') or {}).get('message') or rec.get('message') or '')
            if msg:
                error_messages.append((idx, msg))
        elif ev == 'turn.completed':
            turn_completed += 1
            last_completed_idx = idx
            key = current_thread or f'__anon_{turn_completed}'
            thread_snapshots.setdefault(key, []).append(rec.get('usage') or {})
        elif ev == 'item.completed':
            item = rec.get('item') or {}
            itype = item.get('type')
            if itype == 'agent_message':
                assistant_messages += 1
            elif itype == 'error':
                msg = str(item.get('message') or '')
                if msg:
                    error_messages.append((idx, msg))

    unrecovered_errors = [msg for idx, msg in error_messages if idx > last_completed_idx]
    recovered_errors = [msg for idx, msg in error_messages if idx <= last_completed_idx]
    unrecovered_text = '\n'.join(unrecovered_errors)
    all_error_text = '\n'.join(msg for _, msg in error_messages)

    terminal_signal = classify_provider_signal(unrecovered_text)
    any_signal = classify_provider_signal(all_error_text)
    recovered_provider_signal = classify_provider_signal('\n'.join(recovered_errors)) if recovered_errors else None

    recovered_cleanly = bool(thread_id) and turn_completed > 0 and not turn_failed and not unrecovered_errors
    if recovered_cleanly:
        provider_signal = None
        rate_limited = False
        retry_after = None
    else:
        provider_signal = terminal_signal or any_signal
        rate_limited = provider_signal == 'quota_or_rate_limit'
        retry_after = parse_retry_after_seconds(unrecovered_text or all_error_text) if rate_limited else None

    multiple_threads = len(thread_ids) > 1
    complete = bool(thread_id) and not multiple_threads and turn_completed > 0 and not turn_failed and not rate_limited

    reported_tokens, observed_tokens, usage_status, cache_write_reporting, unmetered_turns = (
        _normalize_codex_thread_usage(
            thread_snapshots,
            turn_completed=turn_completed,
            complete=complete,
        )
    )
    cache_hit_ratio = telemetry.compute_cache_hit_ratio(reported_tokens)
    tool_summary = telemetry.summarize_tools_codex(records, visible_pass=visible_pass)
    active_seconds, backoff_seconds = timing_breakdown(records, line_timestamps, backend='codex')

    return {
        'thread_id': thread_id,
        'unique_thread_ids': len(thread_ids),
        'complete': complete,
        'provider_signal': provider_signal,
        'recovered_provider_signal': recovered_provider_signal,
        'rate_limited': rate_limited,
        'retry_after_seconds': retry_after,
        'assistant_messages': assistant_messages,
        'retries': retries,
        'compactions': None,
        'assistant_reported_tokens': reported_tokens,
        'observed_tokens': observed_tokens,
        'usage_status': usage_status,
        'cache_write_reporting': cache_write_reporting,
        'unmetered_turns': unmetered_turns,
        'usage_components': {
            'assistant': observed_tokens,
            'compaction': None,
            'reviewer': None,
        },
        'cache_hit_ratio': cache_hit_ratio,
        'active_seconds': active_seconds,
        'backoff_seconds': backoff_seconds,
        **tool_summary,
    }
