#!/usr/bin/env python3
"""CommandResult partial-capture, AttemptLedger, unified tool/check telemetry, and token invariants (v3)."""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import subprocess
import time
from typing import Any

MAX_STREAM_DEFAULT = 16 * 1024 * 1024
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')
VISIBLE_PASS = 'reins:visible-check-passed'
PHASE1_PASS = 'reins:phase1-check-passed'

SHELL_WRAPPER_BINS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}
SHELL_METACHAR_TOKENS = {'&&', '||', ';', '|', '>', '>>', '<', '2>', '2>&1', '&'}
ENV_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=.*$')
READ_CMD_RE = re.compile(r'^\s*(?:cat|head|tail|sed\s+-n|nl)\s+(.+?)\s*$')


@dataclass
class CommandResult:
    """Bounded subprocess capture preserving all complete LF-terminated lines on timeout or output_limit."""
    outcome: str  # 'exited' | 'timeout' | 'output_limit'
    exit_code: int | None
    raw_lines: list[bytes] = field(default_factory=list)
    line_timestamps: list[float] = field(default_factory=list)
    truncated_tail_bytes: int = 0
    captured_bytes: int = 0
    output_limited: bool = False
    started_at: float = 0.0
    ended_at: float = 0.0

    @property
    def raw_bytes(self) -> bytes:
        if not self.raw_lines:
            return b''
        return b'\n'.join(self.raw_lines) + b'\n'

    @property
    def wall_seconds(self) -> float:
        return round(max(0.0, self.ended_at - self.started_at), 3)

    def as_legacy_timed_tuple(self) -> tuple[str, int | None, bytes, list[float]]:
        return self.outcome, self.exit_code, self.raw_bytes, list(self.line_timestamps)

    def capture_summary(self) -> dict[str, Any]:
        return {
            'outcome': self.outcome,
            'exit_code': self.exit_code,
            'complete_lines': len(self.raw_lines),
            'captured_bytes': self.captured_bytes,
            'truncated_tail_bytes': self.truncated_tail_bytes,
            'output_limited': self.output_limited,
            'wall_seconds': self.wall_seconds,
        }


def run_command_capture(
    argv: list[str],
    cwd: Path | str,
    env: dict[str, str],
    seconds: float,
    *,
    stdin: Any = None,
    merge_stderr: bool = False,
    max_stream: int = MAX_STREAM_DEFAULT,
) -> CommandResult:
    """Run subprocess with bounded output and timeout, preserving all complete LF lines on timeout/overflow."""
    started_at = time.monotonic()
    raw_lines: list[bytes] = []
    line_timestamps: list[float] = []
    pending = bytearray()
    captured_bytes = 0
    output_limited = False
    outcome = 'exited'
    exit_code: int | None = None

    with subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdin=stdin if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
    ) as proc:
        try:
            assert proc.stdout is not None
            with selectors.DefaultSelector() as selection:
                selection.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    left = seconds - (time.monotonic() - started_at)
                    if left <= 0:
                        outcome = 'timeout'
                        break
                    ready = selection.select(left)
                    if not ready:
                        outcome = 'timeout'
                        break
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    now = time.monotonic()
                    remaining_budget = max_stream - captured_bytes
                    if len(chunk) > remaining_budget:
                        if remaining_budget > 0:
                            pending.extend(chunk[:remaining_budget])
                            captured_bytes += remaining_budget
                            while True:
                                nl = pending.find(b'\n')
                                if nl == -1:
                                    break
                                raw_lines.append(bytes(pending[:nl]))
                                line_timestamps.append(now)
                                del pending[:nl + 1]
                        output_limited = True
                        outcome = 'output_limit'
                        break
                    captured_bytes += len(chunk)
                    pending.extend(chunk)
                    while True:
                        nl = pending.find(b'\n')
                        if nl == -1:
                            break
                        raw_lines.append(bytes(pending[:nl]))
                        line_timestamps.append(now)
                        del pending[:nl + 1]

            if outcome == 'exited':
                left = max(0.0, seconds - (time.monotonic() - started_at))
                try:
                    exit_code = proc.wait(timeout=left)
                except subprocess.TimeoutExpired:
                    outcome = 'timeout'
                    exit_code = None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    ended_at = time.monotonic()
    return CommandResult(
        outcome=outcome,
        exit_code=exit_code,
        raw_lines=raw_lines,
        line_timestamps=line_timestamps,
        truncated_tail_bytes=len(pending),
        captured_bytes=captured_bytes,
        output_limited=output_limited,
        started_at=started_at,
        ended_at=ended_at,
    )


class AttemptLedger:
    """Append-only JSONL ledger recording every attempt (including rate_limited, timeout, pack errors)."""

    def __init__(self, path: Path | None, *, plan_hash: str | None = None):
        self.path = Path(path) if path is not None else None
        self.plan_hash = plan_hash
        self._records: list[dict[str, Any]] = []
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        *,
        slot_index: int | None,
        task: str,
        arm: str,
        repetition: int,
        attempt: int,
        status: str,
        wall_seconds: float | None = None,
        retry_wait_seconds: float = 0.0,
        provider_signal: str | None = None,
        retry_after_seconds: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            'type': 'attempt',
            'plan_hash': self.plan_hash,
            'slot_index': slot_index,
            'task': task,
            'arm': arm,
            'repetition': repetition,
            'attempt': attempt,
            'status': status,
            'wall_seconds': wall_seconds,
            'retry_wait_seconds': round(retry_wait_seconds, 3),
            'provider_signal': provider_signal,
            'retry_after_seconds': retry_after_seconds,
            'recorded_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        if extra:
            entry.update(extra)
        self._records.append(entry)
        if self.path is not None:
            with self.path.open('a', encoding='utf-8') as handle:
                handle.write(json.dumps(entry, allow_nan=False) + '\n')
        return entry

    @property
    def records(self) -> list[dict[str, Any]]:
        return list(self._records)


def summarize_attempts(slot_attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """Build per-row attempt summary fields from a slot's attempt records."""
    if not slot_attempts:
        return {
            'attempt_count': 1,
            'selected_attempt': 1,
            'prior_attempt_statuses': [],
            'total_attempt_wall_seconds': 0.0,
            'total_retry_wait_seconds': 0.0,
        }
    total_wall = sum(float(a.get('wall_seconds') or 0.0) for a in slot_attempts)
    total_wait = sum(float(a.get('retry_wait_seconds') or 0.0) for a in slot_attempts)
    return {
        'attempt_count': len(slot_attempts),
        'selected_attempt': slot_attempts[-1].get('attempt', len(slot_attempts)),
        'prior_attempt_statuses': [a.get('status') for a in slot_attempts[:-1]],
        'total_attempt_wall_seconds': round(total_wall, 3),
        'total_retry_wait_seconds': round(total_wait, 3),
    }


def is_nonneg_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _contains_shell_chaining(command: str) -> bool:
    """Detect shell operators (||, &&, ;, |, redirections, command substitutions) outside quotes."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return True
    for tok in tokens:
        if tok in SHELL_METACHAR_TOKENS:
            return True
        if any(op in tok for op in ('&&', '||', ';', '|', '`', '$(')):
            return True
    return False


def _unwrap_shell_command(command: str) -> tuple[list[str] | None, bool]:
    """Parse command with shlex, unwrapping single-level `bash -lc '...'` / `sh -c '...'` safely."""
    cmd = str(command or '').strip()
    if not cmd:
        return None, False
    if _contains_shell_chaining(cmd):
        return None, True
    try:
        tokens = shlex.split(cmd, posix=True)
    except ValueError:
        return None, True
    if not tokens:
        return None, False

    # Unwrap at most 2 levels of shell -c / -lc wrappers
    for _ in range(2):
        if not tokens:
            return None, False
        head = Path(tokens[0]).name
        if head in SHELL_WRAPPER_BINS and len(tokens) >= 3:
            flag = tokens[1]
            if flag in ('-c', '-lc', '-cl') and len(tokens) == 3:
                inner = tokens[2].strip()
                if _contains_shell_chaining(inner):
                    return None, True
                try:
                    tokens = shlex.split(inner, posix=True)
                except ValueError:
                    return None, True
                continue
        break

    # Strip leading `env` and simple VAR=val assignments
    idx = 0
    if idx < len(tokens) and Path(tokens[idx]).name == 'env':
        idx += 1
    while idx < len(tokens) and ENV_ASSIGN_RE.match(tokens[idx]):
        idx += 1
    tokens = tokens[idx:]
    return tokens, False


def classify_check_command(command: str) -> str:
    """Classify a shell command as 'visible', 'phase_one', 'ambiguous', or 'other'.

    Recognizes direct `python3 check.py`, `python3 -B check.py`, `./check.py`,
    and clean `bash -lc 'python3 check.py'` wrappers. Rejects `echo ...`, `cat check.py`,
    and chained/fallback commands like `python3 check.py || true` (returns 'ambiguous' if check.py mentioned).
    """
    raw = str(command or '').strip()
    mentions_visible = 'check.py' in raw and 'phase1_check.py' not in raw
    mentions_phase1 = 'phase1_check.py' in raw

    tokens, ambiguous_shell = _unwrap_shell_command(raw)
    if ambiguous_shell or not tokens:
        if mentions_phase1:
            return 'ambiguous_phase_one'
        if mentions_visible:
            return 'ambiguous_visible'
        return 'other'

    exe = Path(tokens[0]).name
    # Direct executable script: ./check.py or ./phase1_check.py
    if len(tokens) == 1:
        if tokens[0] in ('./check.py', 'check.py'):
            return 'visible'
        if tokens[0] in ('./phase1_check.py', 'phase1_check.py'):
            return 'phase_one'
        return 'other'

    # Python interpreter invocation: python / python3 / python3.x [-B] [-u] check.py
    if exe == 'python' or exe.startswith('python3'):
        pos = 1
        while pos < len(tokens) and tokens[pos].startswith('-'):
            flag = tokens[pos]
            if flag in ('-B', '-u', '-s', '-S', '-E', '-I', '-O'):
                pos += 1
                continue
            # `-c` or `-m` is NOT direct check.py execution
            return 'other'
        if pos == len(tokens) - 1:
            script = tokens[pos]
            if script in ('check.py', './check.py'):
                return 'visible'
            if script in ('phase1_check.py', './phase1_check.py'):
                return 'phase_one'
        return 'other'

    return 'other'


def _empty_check_bucket() -> dict[str, int]:
    return {
        'invocations': 0,
        'completed': 0,
        'succeeded': 0,
        'failed': 0,
        'marker_observed': 0,
        'verified_passes': 0,
        'ambiguous': 0,
    }


def _extract_pi_result_text(event: dict[str, Any]) -> str:
    content = (event.get('result') or {}).get('content', [])
    if not isinstance(content, list):
        return ''
    parts = [str(block.get('text', '')) for block in content if isinstance(block, dict) and block.get('type') == 'text']
    return '\n'.join(parts)


def summarize_tools_pi(records: list[dict[str, Any]], *, visible_pass: str = VISIBLE_PASS) -> dict[str, Any]:
    """Normalize Pi tool events into unified v3 tool taxonomy and self_check metrics."""
    started_by_id: dict[str, dict[str, Any]] = {}
    tool_started = 0
    tool_completed = 0
    tool_errors = 0
    shell_nonzero_exits = 0
    shell_execution_errors = 0
    non_shell_tool_errors = 0
    edit_errors = 0
    unknown_tool_results = 0
    reads: list[str] = []

    visible_bucket = _empty_check_bucket()
    phase1_bucket = _empty_check_bucket()
    visible_exact = 0
    visible_exact_ok = 0
    marked_checks = 0

    for rec in records:
        ev = rec.get('type')
        if ev == 'tool_execution_start':
            tool_started += 1
            call_id = rec.get('toolCallId')
            tool_name = rec.get('toolName') or ''
            args = rec.get('args') if isinstance(rec.get('args'), dict) else {}
            cmd = str(args.get('command') or '').strip() if tool_name == 'bash' else ''
            check_kind = classify_check_command(cmd) if tool_name == 'bash' else 'other'

            if tool_name == 'read':
                reads.append(json.dumps(args, sort_keys=True))
            if tool_name == 'bash':
                if check_kind == 'visible':
                    visible_bucket['invocations'] += 1
                    visible_exact += 1
                elif check_kind == 'phase_one':
                    phase1_bucket['invocations'] += 1
                elif check_kind == 'ambiguous_visible':
                    visible_bucket['ambiguous'] += 1
                elif check_kind == 'ambiguous_phase_one':
                    phase1_bucket['ambiguous'] += 1

            if isinstance(call_id, str) and call_id:
                started_by_id[call_id] = {
                    'tool_name': tool_name,
                    'command': cmd,
                    'check_kind': check_kind,
                    'completed': False,
                }
        elif ev == 'tool_execution_end':
            tool_completed += 1
            call_id = rec.get('toolCallId')
            meta = started_by_id.get(call_id) if isinstance(call_id, str) else None
            if meta is None:
                unknown_tool_results += 1
                tool_name = rec.get('toolName') or ''
                check_kind = 'other'
            else:
                meta['completed'] = True
                tool_name = meta['tool_name'] or (rec.get('toolName') or '')
                check_kind = meta['check_kind']

            is_err = rec.get('isError')
            details = rec.get('result') if isinstance(rec.get('result'), dict) else {}
            exit_code = details.get('exitCode') if isinstance(details, dict) else None
            out_text = _extract_pi_result_text(rec)

            if is_err is True:
                tool_errors += 1
                if tool_name == 'bash':
                    if type(exit_code) is int and exit_code != 0:
                        shell_nonzero_exits += 1
                    elif exit_code is None:
                        # Pi bash tool_execution_end typically omits exitCode and sets isError=True on nonzero exit
                        shell_nonzero_exits += 1
                    else:
                        shell_execution_errors += 1
                else:
                    non_shell_tool_errors += 1
                    if tool_name in ('edit', 'write'):
                        edit_errors += 1
            elif is_err is not False:
                unknown_tool_results += 1

            if tool_name == 'bash' and is_err is False and visible_pass in out_text.splitlines():
                marked_checks += 1

            if check_kind == 'visible':
                visible_bucket['completed'] += 1
                has_marker = visible_pass in out_text.splitlines()
                if has_marker:
                    visible_bucket['marker_observed'] += 1
                if is_err is False:
                    visible_bucket['succeeded'] += 1
                    visible_exact_ok += 1
                    if has_marker:
                        visible_bucket['verified_passes'] += 1
                elif is_err is True:
                    visible_bucket['failed'] += 1
            elif check_kind == 'phase_one':
                phase1_bucket['completed'] += 1
                has_marker = PHASE1_PASS in out_text.splitlines() or visible_pass in out_text.splitlines()
                if has_marker:
                    phase1_bucket['marker_observed'] += 1
                if is_err is False:
                    phase1_bucket['succeeded'] += 1
                    if has_marker:
                        phase1_bucket['verified_passes'] += 1
                elif is_err is True:
                    phase1_bucket['failed'] += 1

    tool_incomplete = sum(1 for m in started_by_id.values() if not m['completed'])
    tool_calls = tool_started
    return {
        'tool_started': tool_started,
        'tool_completed': tool_completed,
        'tool_incomplete': tool_incomplete,
        'tool_calls': tool_calls,
        'tool_errors': tool_errors,
        'shell_nonzero_exits': shell_nonzero_exits,
        'shell_execution_errors': shell_execution_errors,
        'non_shell_tool_errors': non_shell_tool_errors,
        'edit_errors': edit_errors,
        'unknown_tool_results': unknown_tool_results,
        'tool_error_rate': round(tool_errors / tool_calls, 4) if tool_calls else 0.0,
        'repeated_identical_read_requests': len(reads) - len(set(reads)),
        'visible_check_pass_markers': marked_checks,
        'visible_check_calls_exact': visible_exact,
        'visible_check_non_error_exact': visible_exact_ok,
        'self_check': {
            'visible': visible_bucket,
            'phase_one': phase1_bucket,
        },
    }


def summarize_tools_codex(records: list[dict[str, Any]], *, visible_pass: str = VISIBLE_PASS) -> dict[str, Any]:
    """Normalize Codex CLI JSONL item events into unified v3 tool taxonomy and self_check metrics."""
    started_by_id: dict[str, dict[str, Any]] = {}
    tool_started = 0
    tool_completed = 0
    tool_errors = 0
    shell_nonzero_exits = 0
    shell_execution_errors = 0
    non_shell_tool_errors = 0
    edit_errors = 0
    unknown_tool_results = 0
    read_cmds: list[str] = []

    visible_bucket = _empty_check_bucket()
    phase1_bucket = _empty_check_bucket()
    visible_exact = 0
    visible_exact_ok = 0
    marked_checks = 0

    tool_item_types = {'command_execution', 'file_change', 'mcp_tool_call'}

    for rec in records:
        ev = rec.get('type')
        item = rec.get('item') if isinstance(rec.get('item'), dict) else {}
        itype = item.get('type')
        item_id = item.get('id')

        if ev == 'item.started' and itype in tool_item_types:
            tool_started += 1
            cmd = str(item.get('command') or '').strip() if itype == 'command_execution' else ''
            check_kind = classify_check_command(cmd) if itype == 'command_execution' else 'other'
            if isinstance(item_id, str) and item_id:
                started_by_id[item_id] = {
                    'item_type': itype,
                    'command': cmd,
                    'check_kind': check_kind,
                    'completed': False,
                }
        elif ev == 'item.completed' and itype in tool_item_types:
            tool_completed += 1
            meta = started_by_id.get(item_id) if isinstance(item_id, str) else None
            if meta is not None:
                meta['completed'] = True

            if itype == 'command_execution':
                cmd = str(item.get('command') or (meta['command'] if meta else '') or '').strip()
                check_kind = classify_check_command(cmd)
                exit_code = item.get('exit_code')
                status = item.get('status')
                out_text = str(item.get('aggregated_output') or '')

                # Determine exit/error classification strictly
                has_int_exit = type(exit_code) is int
                is_nonzero = has_int_exit and exit_code != 0
                is_exec_error = (status == 'failed' and not is_nonzero) or (status == 'cancelled')
                is_err = is_nonzero or is_exec_error

                if is_nonzero:
                    tool_errors += 1
                    shell_nonzero_exits += 1
                    if 'apply_patch' in cmd:
                        edit_errors += 1
                elif is_exec_error:
                    tool_errors += 1
                    shell_execution_errors += 1
                    if 'apply_patch' in cmd:
                        edit_errors += 1
                elif not has_int_exit and status != 'completed':
                    unknown_tool_results += 1

                if check_kind == 'visible':
                    visible_bucket['invocations'] += 1
                    visible_bucket['completed'] += 1
                    visible_exact += 1
                    has_marker = visible_pass in out_text.splitlines()
                    if has_marker:
                        visible_bucket['marker_observed'] += 1
                    if not is_err and has_int_exit and exit_code == 0:
                        visible_bucket['succeeded'] += 1
                        visible_exact_ok += 1
                        if has_marker:
                            visible_bucket['verified_passes'] += 1
                    elif is_err:
                        visible_bucket['failed'] += 1
                elif check_kind == 'phase_one':
                    phase1_bucket['invocations'] += 1
                    phase1_bucket['completed'] += 1
                    has_marker = PHASE1_PASS in out_text.splitlines() or visible_pass in out_text.splitlines()
                    if has_marker:
                        phase1_bucket['marker_observed'] += 1
                    if not is_err and has_int_exit and exit_code == 0:
                        phase1_bucket['succeeded'] += 1
                        if has_marker:
                            phase1_bucket['verified_passes'] += 1
                    elif is_err:
                        phase1_bucket['failed'] += 1
                elif check_kind == 'ambiguous_visible':
                    visible_bucket['ambiguous'] += 1
                elif check_kind == 'ambiguous_phase_one':
                    phase1_bucket['ambiguous'] += 1

                if not is_err and (not has_int_exit or exit_code == 0) and visible_pass in out_text.splitlines():
                    marked_checks += 1
                if READ_CMD_RE.match(cmd):
                    read_cmds.append(cmd)

            elif itype == 'file_change':
                if item.get('status') == 'failed':
                    tool_errors += 1
                    non_shell_tool_errors += 1
                    edit_errors += 1
            elif itype == 'mcp_tool_call':
                if item.get('status') == 'failed' or item.get('error'):
                    tool_errors += 1
                    non_shell_tool_errors += 1

    # Count started-but-never-completed check invocations as well
    tool_incomplete = 0
    for meta in started_by_id.values():
        if not meta['completed']:
            tool_incomplete += 1
            if meta['check_kind'] == 'visible':
                visible_bucket['invocations'] += 1
                visible_exact += 1
            elif meta['check_kind'] == 'phase_one':
                phase1_bucket['invocations'] += 1
            elif meta['check_kind'] == 'ambiguous_visible':
                visible_bucket['ambiguous'] += 1
            elif meta['check_kind'] == 'ambiguous_phase_one':
                phase1_bucket['ambiguous'] += 1

    tool_calls = max(tool_started, tool_completed)
    return {
        'tool_started': tool_started,
        'tool_completed': tool_completed,
        'tool_incomplete': tool_incomplete,
        'tool_calls': tool_calls,
        'tool_errors': tool_errors,
        'shell_nonzero_exits': shell_nonzero_exits,
        'shell_execution_errors': shell_execution_errors,
        'non_shell_tool_errors': non_shell_tool_errors,
        'edit_errors': edit_errors,
        'unknown_tool_results': unknown_tool_results,
        'tool_error_rate': round(tool_errors / tool_calls, 4) if tool_calls else 0.0,
        'repeated_identical_read_requests': len(read_cmds) - len(set(read_cmds)),
        'visible_check_pass_markers': marked_checks,
        'visible_check_calls_exact': visible_exact,
        'visible_check_non_error_exact': visible_exact_ok,
        'self_check': {
            'visible': visible_bucket,
            'phase_one': phase1_bucket,
        },
    }


def compute_cache_hit_ratio(tokens: dict[str, Any]) -> float | None:
    inp = tokens.get('input')
    cr = tokens.get('cacheRead')
    if is_nonneg_int(inp) and is_nonneg_int(cr) and (inp + cr) > 0:
        return round(cr / (inp + cr), 4)
    return None


def merge_token_dicts(dicts: list[dict[str, Any] | None]) -> dict[str, int | None]:
    """Sum token dicts field-by-field; if any required non-None dict has None for a field, result is None."""
    valid = [d for d in dicts if isinstance(d, dict)]
    if not valid:
        return {k: None for k in TOKEN_FIELDS}
    merged: dict[str, int | None] = {}
    for k in TOKEN_FIELDS:
        vals = [d.get(k) for d in valid]
        if all(is_nonneg_int(v) for v in vals):
            merged[k] = sum(vals)
        else:
            merged[k] = None
    return merged


def build_timing_dict(
    *,
    setup_seconds: float | None = None,
    agent_wall_seconds: float | None = None,
    active_seconds: float | None = None,
    observed_backoff_seconds: float | None = None,
    compaction_seconds: float | None = None,
    checkpoint_grade_seconds: float | None = None,
    pack_seconds: float | None = None,
    grade_seconds: float | None = None,
    retry_wait_seconds: float | None = None,
    end_to_end_seconds: float | None = None,
) -> dict[str, float | None]:
    unattributed: float | None = None
    if (
        isinstance(agent_wall_seconds, (int, float))
        and isinstance(active_seconds, (int, float))
        and isinstance(observed_backoff_seconds, (int, float))
    ):
        unattributed = round(max(0.0, agent_wall_seconds - (active_seconds + observed_backoff_seconds)), 3)

    def _r(val: float | None) -> float | None:
        return round(float(val), 3) if isinstance(val, (int, float)) else None

    return {
        'setup_seconds': _r(setup_seconds),
        'agent_wall_seconds': _r(agent_wall_seconds),
        'active_seconds': _r(active_seconds),
        'observed_backoff_seconds': _r(observed_backoff_seconds),
        'unattributed_seconds': unattributed,
        'compaction_seconds': _r(compaction_seconds),
        'checkpoint_grade_seconds': _r(checkpoint_grade_seconds),
        'pack_seconds': _r(pack_seconds),
        'grade_seconds': _r(grade_seconds),
        'retry_wait_seconds': _r(retry_wait_seconds),
        'end_to_end_seconds': _r(end_to_end_seconds),
    }
