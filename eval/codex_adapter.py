"""Codex CLI 0.174.0 adapter, JSONL telemetry parser, and active/backoff timing helpers."""
import json
import re

CODEX_VERSION = '0.174.0'
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')
VISIBLE_PASS = 'reins:visible-check-passed'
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
READ_CMD_RE = re.compile(r'^\s*(?:cat|head|tail|sed\s+-n|nl)\s+(.+?)\s*$')
RETRY_AFTER_RE = re.compile(r'(?:try again in|retry after|wait)\s+(\d+)\s*(s|sec|seconds|m|min|minutes)?', re.I)


def build_codex_argv(codex_bin, model_id, thinking, prompt, *, ephemeral=True, thread_id=None):
    """Build clean non-interactive Codex CLI invocation for single-turn or multi-turn resume."""
    effort = 'low' if thinking in ('off', 'minimal') else ('high' if thinking in ('xhigh', 'max') else thinking)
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
    """Split observed stream duration into active_seconds and backoff_seconds using line arrival timestamps."""
    if not line_timestamps or len(line_timestamps) != len(records):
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
    if not raw.endswith(b'\n'):
        raise ValueError('truncated Codex JSONL')
    for line in raw.split(b'\n')[:-1]:
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError('invalid Codex event')
        yield record


def summarize_codex(raw, *, line_timestamps=None, visible_pass=VISIBLE_PASS):
    """Parse `codex exec --json` output into the normalized Pi Reins metrics schema."""
    records = list(parse_codex_events(raw))
    thread_id = None
    assistant_messages = 0
    tool_calls = 0
    tool_errors = 0
    shell_nonzero_exits = 0
    non_shell_tool_errors = 0
    edit_errors = 0
    retries = 0
    visible_exact = 0
    visible_exact_ok = 0
    marked_checks = 0
    read_cmds = []
    turn_completed = 0
    turn_failed = False
    error_messages = []
    # Codex CLI 0.174.0 emits session-cumulative total_token_usage in turn.completed.usage
    # across resumed turns of the same thread_id. Keep only the latest turn.completed usage
    # per thread_id to avoid double-counting on multi-turn `codex exec resume` runs.
    thread_usage = {}
    current_thread = None

    for rec in records:
        ev = rec['type']
        if ev == 'thread.started' and isinstance(rec.get('thread_id'), str):
            thread_id = rec['thread_id']
            current_thread = thread_id
        elif ev == 'error':
            msg = str(rec.get('message') or '')
            if msg:
                error_messages.append(msg)
                if 'reconnecting' in msg.lower():
                    retries += 1
        elif ev == 'turn.failed':
            turn_failed = True
            msg = str((rec.get('error') or {}).get('message') or rec.get('message') or '')
            if msg:
                error_messages.append(msg)
        elif ev == 'turn.completed':
            turn_completed += 1
            thread_usage[current_thread or f'__anon_{turn_completed}'] = rec.get('usage') or {}
        elif ev == 'item.completed':
            item = rec.get('item') or {}
            itype = item.get('type')
            if itype == 'agent_message':
                assistant_messages += 1
            elif itype == 'command_execution':
                tool_calls += 1
                cmd = str(item.get('command') or '').strip()
                exit_code = item.get('exit_code')
                is_err = (item.get('status') == 'failed') or (type(exit_code) is int and exit_code != 0)
                if is_err:
                    tool_errors += 1
                    shell_nonzero_exits += 1
                    if 'apply_patch' in cmd:
                        edit_errors += 1
                if cmd == 'python3 check.py':
                    visible_exact += 1
                    if not is_err:
                        visible_exact_ok += 1
                out_text = str(item.get('aggregated_output') or '')
                if not is_err and visible_pass in out_text.splitlines():
                    marked_checks += 1
                if READ_CMD_RE.match(cmd):
                    read_cmds.append(cmd)
            elif itype == 'file_change':
                tool_calls += 1
                if item.get('status') == 'failed':
                    tool_errors += 1
                    non_shell_tool_errors += 1
                    edit_errors += 1
            elif itype == 'mcp_tool_call':
                tool_calls += 1
                if item.get('status') == 'failed' or item.get('error'):
                    tool_errors += 1
                    non_shell_tool_errors += 1
            elif itype == 'error':
                msg = str(item.get('message') or '')
                if msg:
                    error_messages.append(msg)

    combined_errors = '\n'.join(error_messages)
    provider_signal = classify_provider_signal(combined_errors)
    rate_limited = provider_signal == 'quota_or_rate_limit'
    retry_after = parse_retry_after_seconds(combined_errors) if rate_limited else None

    usage_rows = list(thread_usage.values())
    measured = bool(usage_rows) and all(
        type(u.get('input_tokens')) is int and u['input_tokens'] >= 0
        and type(u.get('output_tokens')) is int and u['output_tokens'] >= 0
        and (u['input_tokens'] + u['output_tokens']) > 0
        for u in usage_rows
    )
    if measured:
        total_in_raw = sum(u['input_tokens'] for u in usage_rows)
        cached_vals = [u.get('cached_input_tokens', 0) for u in usage_rows]
        write_vals = [u.get('cache_write_input_tokens', 0) for u in usage_rows]
        if all(type(v) is int and v >= 0 for v in cached_vals):
            cache_read = sum(cached_vals)
            uncached_in = max(0, total_in_raw - cache_read)
        else:
            cache_read = None
            uncached_in = None
        cache_write = sum(write_vals) if all(type(v) is int and v >= 0 for v in write_vals) else None
        out_toks = sum(u['output_tokens'] for u in usage_rows)
        tokens = {
            'input': uncached_in,
            'output': out_toks,
            'cacheRead': cache_read,
            'cacheWrite': cache_write,
            'totalTokens': total_in_raw + out_toks,
        }
    else:
        tokens = {k: None for k in TOKEN_FIELDS}

    cache_hit_ratio = None
    if type(tokens['input']) is int and type(tokens['cacheRead']) is int and (tokens['input'] + tokens['cacheRead']) > 0:
        cache_hit_ratio = round(tokens['cacheRead'] / (tokens['input'] + tokens['cacheRead']), 4)

    active_seconds, backoff_seconds = timing_breakdown(records, line_timestamps, backend='codex')
    return {
        'thread_id': thread_id,
        'repeated_identical_read_requests': len(read_cmds) - len(set(read_cmds)),
        'visible_check_pass_markers': marked_checks,
        'visible_check_calls_exact': visible_exact,
        'visible_check_non_error_exact': visible_exact_ok,
        'complete': bool(thread_id) and turn_completed > 0 and not turn_failed and not rate_limited,
        'provider_signal': provider_signal,
        'rate_limited': rate_limited,
        'retry_after_seconds': retry_after,
        'assistant_messages': assistant_messages,
        'tool_calls': tool_calls,
        'tool_errors': tool_errors,
        'shell_nonzero_exits': shell_nonzero_exits,
        'non_shell_tool_errors': non_shell_tool_errors,
        'edit_errors': edit_errors,
        'tool_error_rate': round(tool_errors / tool_calls, 4) if tool_calls else 0.0,
        'retries': retries,
        'compactions': 0,
        'assistant_reported_tokens': tokens,
        'cache_hit_ratio': cache_hit_ratio,
        'active_seconds': active_seconds,
        'backoff_seconds': backoff_seconds,
    }
