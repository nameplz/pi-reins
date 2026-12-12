#!/usr/bin/env python3
"""Run a bounded, paired Pi experiment in an operator-provided isolated environment."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import selectors
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / 'eval/tasks.json'
PROJECT_TASKS = ROOT / 'eval/project.json'
SUITES = {'smoke': TASKS, 'maintenance': ROOT / 'eval/maintenance.json', 'medium-dev': ROOT / 'eval/medium_dev.json',
          'project': PROJECT_TASKS,
          'upstream': ROOT / 'eval/upstream.json', 'recovery': PROJECT_TASKS,
          'project-long': ROOT / 'eval/project-long.json',
          'compaction': ROOT / 'eval/compaction.json',
          'swebench': ROOT / 'eval/swebench_subset.json',
          'tbench': ROOT / 'eval/tbench_subset.json',
          'stateful': ROOT / 'eval/stateful.json',
          'resume-after-edit': ROOT / 'eval/resume_after_edit.json'}
STATEFUL_SUITES = ('stateful', 'resume-after-edit')
PLAN_HASH_KEYS = ('pi', 'codex', 'model', 'thinking', 'suite', 'split', 'repeats',
                  'seconds_per_run', 'arms', 'task_ids', 'fixtures_sha256', 'force_compact')
VALID_RESUMABLE_STATUSES = ('pass', 'grade_failed', 'scope_violation', 'submitted')


def compute_plan_hash(header):
    """Compute a deterministic SHA-256 identity for an experiment plan header."""
    canonical = {k: header.get(k) for k in PLAN_HASH_KEYS}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def load_resumable_state(resume_path, expected_header, scheduled, *, submission_dir=None):
    """Validate an interrupted JSONL against expected_header and return (preserved_rows, remaining_slots)."""
    import external_trial
    raw_lines = [line for line in Path(resume_path).read_text(encoding='utf-8').splitlines() if line.strip()]
    if not raw_lines:
        raise ValueError('resume file is empty')
    prior_header = json.loads(raw_lines[0])
    if prior_header.get('type') != 'experiment':
        raise ValueError('resume file missing experiment header')
    expected_hash = compute_plan_hash(expected_header)
    prior_hash = prior_header.get('plan_hash') or compute_plan_hash(prior_header)
    if prior_hash != expected_hash:
        raise ValueError('resume plan_hash mismatch; refusing to mix incompatible runs')
    valid_by_slot = {}
    for line in raw_lines[1:]:
        row = json.loads(line)
        slot = (row.get('task'), row.get('arm'), row.get('repetition'))
        if row.get('status') not in VALID_RESUMABLE_STATUSES:
            continue
        if row.get('status') == 'submitted' and submission_dir is not None:
            sub_name = row.get('submission')
            sub_sha = row.get('submission_sha256')
            sub_path = Path(submission_dir) / sub_name if isinstance(sub_name, str) else None
            if (sub_path is None or not sub_path.is_file() or sub_path.is_symlink()
                    or external_trial.sha256(sub_path) != sub_sha):
                if sub_path is not None and sub_path.is_file() and not sub_path.is_symlink():
                    sub_path.unlink(missing_ok=True)
                continue
        valid_by_slot[slot] = row
    preserved = []
    remaining = []
    for task, arm, repetition in scheduled:
        slot = (task['id'], arm, repetition)
        if slot in valid_by_slot:
            preserved.append(valid_by_slot[slot])
        else:
            remaining.append((task, arm, repetition))
    return preserved, remaining
PROJECT_COMMIT = '841aee6e81943ba110c7f26b4b4171d324104a1ca209aff8cf09e6a19e9b20b5'
TEMPLATE = ROOT / 'prompts/reins-verify.md'
PINNED_PROJECT_SUITES = ('project', 'project-long', 'recovery')
VERSION = '1.9.1'
CLEAN_FLAGS = ['--offline', '-na', '-nc', '-ne', '-ns', '-np', '--no-mcp', '--no-themes', '--no-session']
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')
MAX_STREAM = 16 * 1024 * 1024
VISIBLE_PASS = 'reins:visible-check-passed'


def clean_env(home):
    return {'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath),
            'PYTHONDONTWRITEBYTECODE': '1', 'GIT_CONFIG_NOSYSTEM': '1'}


def command_timed(argv, cwd, env, seconds, *, stdin=None, merge_stderr=False):
    """Capture bounded stdout and monotonic arrival timestamps per newline-delimited JSONL record."""
    start = time.monotonic()
    with subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True,
                          stdin=stdin if stdin is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL) as proc:
        output = bytearray()
        timestamps = []
        try:
            with selectors.DefaultSelector() as selection:
                selection.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    left = seconds - (time.monotonic() - start)
                    if left <= 0 or not selection.select(left):
                        return 'timeout', None, b'', []
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    now = time.monotonic()
                    output.extend(chunk)
                    if len(output) > MAX_STREAM:
                        return 'output_limit', None, b'', []
                    newlines = chunk.count(b'\n')
                    if newlines:
                        timestamps.extend([now] * newlines)
            left = max(0, seconds - (time.monotonic() - start))
            try:
                return 'exited', proc.wait(timeout=left), bytes(output), timestamps
            except subprocess.TimeoutExpired:
                return 'timeout', None, b'', []
        finally:
            # This is cleanup, not containment: a child could create another process group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def command(argv, cwd, env, seconds, *, stdin=None, merge_stderr=False):
    """Capture only bounded stdout; kill the process group on timeout/overflow/interrupt."""
    outcome, code, output, _ = command_timed(argv, cwd, env, seconds, stdin=stdin, merge_stderr=merge_stderr)
    return outcome, code, output


def events(raw):
    if not raw.endswith(b'\n'):
        raise ValueError('truncated JSONL')
    for line in raw.split(b'\n')[:-1]:
        record = json.loads(line)
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError('invalid event')
        yield record


def summarize(raw, *, line_timestamps=None):
    import codex_adapter
    records = list(events(raw))
    assistant = [(i, e['message']) for i, e in enumerate(records)
                 if e['type'] == 'message_end' and isinstance(e.get('message'), dict)
                 and e['message'].get('role') == 'assistant']
    messages = [message for _, message in assistant]
    settled = next((e for e in reversed(records) if e['type'] == 'agent_settled'), {})
    last = messages[-1] if messages else {}
    failure = str(last.get('errorMessage') or '').lower()
    provider_signal = codex_adapter.classify_provider_signal(failure)
    rate_limited = provider_signal == 'quota_or_rate_limit'
    retry_after = codex_adapter.parse_retry_after_seconds(failure) if rate_limited else None
    usage = []
    unmetered_retries = 0
    for index, (event_index, message) in enumerate(assistant):
        reported = message.get('usage') or {}
        next_index = assistant[index + 1][0] if index + 1 < len(assistant) else event_index
        if (message.get('stopReason') == 'error' and all(reported.get(k) in (None, 0) for k in TOKEN_FIELDS)
                and any(e['type'] == 'auto_retry_start' for e in records[event_index + 1:next_index])):
            # Pi can emit a synthetic zero-usage provider error before a successful retry.
            # It is not a provider usage sample. Track the gap without discarding observed usage.
            unmetered_retries += 1
            continue
        usage.append(reported)
    measured = bool(usage) and all(type(u.get('totalTokens')) is int and u['totalTokens'] > 0 for u in usage)
    tokens = {}
    for key in TOKEN_FIELDS:
        values = [u.get(key) for u in usage]
        tokens[key] = sum(values) if measured and all(type(v) is int and v >= 0 for v in values) else None
    visible_calls = {e.get('toolCallId') for e in records if e['type'] == 'tool_execution_start'
                     and e.get('toolName') == 'bash' and e.get('toolCallId')
                     and ((e.get('args') or {}).get('command') or '').strip() == 'python3 check.py'}
    observed_checks = [e for e in records if e['type'] == 'tool_execution_end'
                       and e.get('toolCallId') in visible_calls]
    marked_checks = sum(
        e['type'] == 'tool_execution_end' and e.get('toolName') == 'bash' and e.get('isError') is False
        and any(block.get('type') == 'text' and VISIBLE_PASS in str(block.get('text', '')).splitlines()
                for block in (e.get('result') or {}).get('content', []))
        for e in records
    )
    reads = [json.dumps(e.get('args'), sort_keys=True) for e in records
             if e['type'] == 'tool_execution_start' and e.get('toolName') == 'read']
    tool_calls = sum(e['type'] == 'tool_execution_start' for e in records)
    tool_errors = sum(e['type'] == 'tool_execution_end' and e.get('isError') is True for e in records)
    shell_nonzero_exits = sum(
        e['type'] == 'tool_execution_end' and e.get('isError') is True and e.get('toolName') == 'bash'
        for e in records
    )
    non_shell_tool_errors = tool_errors - shell_nonzero_exits
    edit_errors = sum(
        e['type'] == 'tool_execution_end' and e.get('isError') is True
        and e.get('toolName') in ('edit', 'write')
        for e in records
    )
    cache_hit_ratio = None
    if type(tokens['input']) is int and type(tokens['cacheRead']) is int and (tokens['input'] + tokens['cacheRead']) > 0:
        cache_hit_ratio = round(tokens['cacheRead'] / (tokens['input'] + tokens['cacheRead']), 4)
    active_seconds, backoff_seconds = codex_adapter.timing_breakdown(records, line_timestamps, backend='pi')
    return {
        'repeated_identical_read_requests': len(reads) - len(set(reads)),
        'visible_check_pass_markers': marked_checks,
        'visible_check_calls_exact': len(visible_calls),
        'visible_check_non_error_exact': sum(e.get('isError') is False for e in observed_checks),
        'complete': (bool(records) and records[0]['type'] == 'session' and bool(messages)
                     and settled.get('aborted') is False and messages[-1].get('stopReason') == 'stop'),
        'provider_signal': provider_signal,
        'rate_limited': rate_limited,
        'retry_after_seconds': retry_after,
        'assistant_messages': len(messages),
        'tool_calls': tool_calls,
        'tool_errors': tool_errors,
        'shell_nonzero_exits': shell_nonzero_exits,
        'non_shell_tool_errors': non_shell_tool_errors,
        'edit_errors': edit_errors,
        'tool_error_rate': round(tool_errors / tool_calls, 4) if tool_calls else 0.0,
        'retries': sum(e['type'] == 'auto_retry_start' for e in records),
        'compactions': sum(e['type'] == 'compaction_start' for e in records),
        'assistant_reported_tokens': tokens,
        'cache_hit_ratio': cache_hit_ratio,
        'active_seconds': active_seconds,
        'backoff_seconds': backoff_seconds,
        'unmetered_assistant_retries': unmetered_retries,
    }


def project_files(project_root):
    """Read the committed release blobs, never the current working tree or its credentials."""
    def git(*args):
        return subprocess.check_output(['git', '-C', str(project_root), *args], timeout=10)

    files = {}
    for record in git('ls-tree', '-r', '-z', PROJECT_COMMIT).split(b'\0')[:-1]:
        meta, name = record.split(b'\t', 1)
        mode, kind, oid = meta.split()
        if kind != b'blob' or mode != b'100644':
            raise ValueError('expected regular release files only')
        files[name.decode('utf-8')] = git('cat-file', 'blob', oid.decode('ascii')).decode('utf-8')
    if 'eval/report.py' not in files or 'eval/run.py' not in files:
        raise ValueError('missing expected release files')
    return files


def upstream_files(task, archive_root):
    name = task['archive']
    if name not in ('click.tar', 'packaging.tar'):
        raise ValueError('unexpected upstream snapshot name')
    path = archive_root / name
    if path.stat().st_size > MAX_STREAM:
        raise ValueError('invalid upstream snapshot')
    archive = path.read_bytes()
    if hashlib.sha256(archive).hexdigest() != task['archive_sha256']:
        raise ValueError('upstream snapshot hash mismatch')
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as bundle:
        for entry in bundle:
            if entry.isdir():
                continue
            if (not entry.isfile() or entry.name in files
                    or not (entry.name.startswith('src/') or '/' not in entry.name)):
                raise ValueError('unexpected upstream snapshot entry')
            files[entry.name] = bundle.extractfile(entry).read().decode('utf-8')
    return files


def fixture(task):
    if 'files' in task:
        files = dict(task['files'])
        editable = set(task['editable'])
        check = task['visible']
    else:
        files = {'solution.py': task['source']}
        editable = {'solution.py'}
        check = 'from solution import *\n' + task['visible']
    if 'check.py' in files or not editable or not editable <= files.keys():
        raise ValueError('invalid fixture edit scope')
    files['check.py'] = check + f'\nprint({VISIBLE_PASS!r})\n'
    for name in files:
        path = PurePosixPath(name)
        if path.is_absolute() or not path.parts or '..' in path.parts or path.as_posix() != name:
            raise ValueError('invalid fixture path')
    return files, editable


def prepare(work, task):
    files, editable = fixture(task)
    for name, content in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
    return files, editable


def within_scope(work, files, editable):
    dirs = {str(p) for name in files for p in PurePosixPath(name).parents} - {'.'}
    seen = set()
    if work.is_symlink() or not work.is_dir():
        return False
    for root, children, names in os.walk(work, followlinks=False):
        for child in children:
            path = Path(root) / child
            if path.is_symlink() or path.relative_to(work).as_posix() not in dirs:
                return False
        for name in names:
            path = Path(root) / name
            rel = path.relative_to(work).as_posix()
            if rel not in files or path.is_symlink() or not path.is_file():
                return False
            if rel not in editable:
                expected = files[rel].encode('utf-8')
                if path.stat().st_size != len(expected) or path.read_bytes() != expected:
                    return False
            seen.add(rel)
    return seen == files.keys()


def grade(work, task, snapshot, env):
    files, editable = snapshot
    if not within_scope(work, files, editable):
        return 'scope_violation'
    # Use an isolated interpreter with no startup site imports; expose only the task directory.
    marker = secrets.token_hex(16)
    grader = ('import sys\nsys.path.insert(0, ".")\n' + files['check.py'] + task['grade']
              + f'\nprint({marker!r})\n')
    outcome, code, output = command([sys.executable, '-I', '-S', '-B', '-c', grader], work, env, 10)
    if outcome != 'exited':
        return 'grader_' + outcome
    if not within_scope(work, files, editable):
        return 'scope_violation'
    return 'pass' if code == 0 and marker.encode() in output.splitlines() else 'grade_failed'


def run_one(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, *, codex_bin=None, codex_env=None):
    import codex_adapter
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        work = Path(folder)
        snapshot = prepare(work, task)
        prompt = task['prompt'] + ' The provided visible check is `python3 check.py`.'
        if arm == 'codex':
            _, _, model_id = model.partition('/')
            argv = codex_adapter.build_codex_argv(codex_bin, model_id, thinking, prompt, ephemeral=True)
            run_env = codex_env
        else:
            flags = []
            if arm == 'template':
                flags = ['--prompt-template', str(TEMPLATE)]
                prompt = '/reins-verify "' + prompt.replace('"', '\\"') + '"'
            argv = [pi, '--agent-dir', str(agent), *CLEAN_FLAGS, *flags, '--mode', 'json',
                    '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking, '--', prompt]
            run_env = env
        start = time.monotonic()
        outcome, code, stream, timestamps = command_timed(argv, work, run_env, seconds)
        elapsed = round(time.monotonic() - start, 3)
        metrics = None
        if outcome == 'exited':
            try:
                metrics = (codex_adapter.summarize_codex(stream, line_timestamps=timestamps)
                           if arm == 'codex' else summarize(stream, line_timestamps=timestamps))
            except (ValueError, AttributeError, TypeError):
                outcome = 'invalid_jsonl'
            else:
                if metrics.get('rate_limited'):
                    outcome = 'rate_limited'
                elif code == 0 and metrics['complete']:
                    outcome = grade(work, task, snapshot, env)
                else:
                    outcome = 'codex_failed' if arm == 'codex' else 'pi_failed'
        active_s = metrics.get('active_seconds') if metrics else None
        backoff_s = metrics.get('backoff_seconds') if metrics else None
        return {'task': task['id'], 'arm': arm, 'repetition': repetition,
                'status': outcome, 'pi_seconds': elapsed, 'wall_seconds': elapsed,
                'active_seconds': active_s, 'backoff_seconds': backoff_s,
                'pi_exit_code': code, 'metrics': metrics}


def recovery_fixture(tasks):
    first, second = tasks
    return {'id': 'report-and-telemetry-resume', 'split': 'dev',
            'editable': first['editable'] + second['editable'],
            'phase_one_editable': first['editable'],
            'prompt': ('This maintenance task has two phases. Keep the second phase requirements in this conversation. '
                       'Phase 1: ' + first['prompt'] + ' Phase 2: ' + second['prompt'] + ' '
                       'Do phase 1 only now and stop before editing the phase 2 file. When I ask to resume, '
                       'complete phase 2 using these requirements; then python3 check.py checks both phases.'),
            'visible': first['visible'] + '\n' + second['visible'],
            'grade': first['grade'] + '\n' + second['grade']}


def run_recovery(pi, agent, model, thinking, seconds, task, repetition, scratch, env):
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        root = Path(folder)
        work = root / 'work'
        work.mkdir()
        session = root / 'trial.jsonl'
        snapshot = prepare(work, task)
        flags = [flag for flag in CLEAN_FLAGS if flag != '--no-session']
        argv = [pi, '--agent-dir', str(agent), *flags, '--mode', 'json', '--session', str(session),
                '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking, '--']
        start = time.monotonic()
        streams, durations = [], []
        metrics = None
        phase_one_changed = None
        for index, prompt in enumerate((task['prompt'], 'Resume phase 2 from the saved conversation.')):
            step_start = time.monotonic()
            outcome, code, raw = command([*argv, prompt], work, env, seconds)
            durations.append(round(time.monotonic() - step_start, 3))
            if outcome != 'exited':
                break
            try:
                phase_metrics = summarize(raw)
                session_id = next(events(raw))['id']
            except (ValueError, TypeError, AttributeError, KeyError, StopIteration):
                outcome = 'invalid_jsonl'
                break
            if code != 0 or not phase_metrics['complete']:
                outcome, metrics = 'pi_failed', phase_metrics
                break
            streams.append(raw)
            if index == 0:
                initial_id = session_id
                files, _ = snapshot
                phase_paths = set(task['phase_one_editable'])
                if not within_scope(work, files, phase_paths):
                    outcome = 'scope_violation'
                    break
                checkpoint = {name: (work / name).read_bytes() for name in phase_paths}
                phase_one_changed = any(text != files[name].encode('utf-8') for name, text in checkpoint.items())
                if not phase_one_changed:
                    outcome = 'grade_failed'
                    break
            elif session_id != initial_id:
                outcome = 'session_mismatch'
                break
            elif any((work / name).is_symlink() or not (work / name).is_file()
                     or (work / name).read_bytes() != text for name, text in checkpoint.items()):
                outcome = 'scope_violation'
                break
        if streams:
            metrics = metrics or summarize(b''.join(streams))
        if len(streams) == 2 and outcome == 'exited':
            outcome = grade(work, task, snapshot, env)
        if metrics is not None:
            metrics['phase_one_changed'] = phase_one_changed
            metrics['phase_seconds'] = durations
            metrics['resumed_same_session'] = len(streams) == 2 and outcome != 'session_mismatch'
        return {'task': task['id'], 'arm': 'stock', 'repetition': repetition, 'status': outcome,
                'pi_seconds': round(time.monotonic() - start, 3), 'pi_exit_code': code, 'metrics': metrics}


def plan(tasks, repeats, *, stock_only=False, candidate='template'):
    for repetition in range(1, repeats + 1):
        for index, task in enumerate(tasks):
            if stock_only:
                arms = ('stock',)
            else:
                arms = ('stock', candidate) if (index + repetition) % 2 else (candidate, 'stock')
            for arm in arms:
                yield task, arm, repetition


def default_settings(path):
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    settings = json.loads(path.read_text(encoding='utf-8'))
    # Pi creates deviceId during OAuth login, even without user overrides.
    return (isinstance(settings, dict) and set(settings) <= {'deviceId'}
            and ('deviceId' not in settings or isinstance(settings['deviceId'], str)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pi', default='pi', help='Pi 1.9.1 executable (not a custom wrapper)')
    parser.add_argument('--codex', default='codex', help='Codex CLI 0.174.0 executable for --candidate codex')
    parser.add_argument('--agent-dir', required=True, type=Path)
    parser.add_argument('--codex-home', type=Path, help='disposable CODEX_HOME directory for --candidate codex')
    parser.add_argument('--model', required=True, help='exact openai/<id> or openai-codex/<id>')
    parser.add_argument('--thinking', choices=['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'], required=True)
    parser.add_argument('--suite', choices=SUITES, default='smoke')
    parser.add_argument('--stock-only', action='store_true', help='observe stock behavior; no candidate runs')
    parser.add_argument('--no-force-compact', action='store_true',
                        help='disable forced RPC compaction in stateful/resume-after-edit suites for fair Pi vs Codex comparison')
    parser.add_argument('--retry-rate-limit', type=int, default=0,
                        help='max outside-trial retries when a trial hits 429/usage limit (rate_limited)')
    parser.add_argument('--rate-limit-wait', type=int, default=60,
                        help='minimum seconds to wait before retrying a rate_limited trial')
    parser.add_argument('--compaction-baseline', type=Path, help='completed stock-only metrics required before comparing the hint')
    parser.add_argument('--project-root', type=Path, default=ROOT, help='Git repository containing the pinned release')
    parser.add_argument('--upstream-root', type=Path, help='directory of exact public archives for the upstream suite')
    parser.add_argument('--swebench-root', type=Path, help='directory of pinned repo archives for the swebench suite')
    parser.add_argument('--tbench-root', type=Path, help='directory of Terminal-Bench task folders for the tbench suite')
    parser.add_argument('--manifest', type=Path, help='optional custom manifest JSON for swebench, tbench, or stateful')
    parser.add_argument('--submission-dir', type=Path, help='empty directory for external task snapshots (graded separately)')
    parser.add_argument('--candidate', choices=['template', 'compaction_hint', 'behavior_probe', 'diff_reviewer', 'contract_check', 'codex'], default='template',
                        help='candidate arm when not using --stock-only')
    parser.add_argument('--external-evidence', type=Path, help='matched independent stock failures for a gated external dev comparison')
    parser.add_argument('--split', choices=['dev', 'holdout'], default='dev')
    parser.add_argument('--repeats', type=int, choices=range(1, 6), default=2)
    parser.add_argument('--seconds', type=int, default=120)
    parser.add_argument('--output', type=Path, required=True, help='new JSONL results file')
    parser.add_argument('--resume', type=Path, help='interrupted JSONL with matching plan_hash to preserve completed slots and continue')
    parser.add_argument('--https-proxy', help='optional isolation-provided HTTP CONNECT proxy URL, without credentials')
    parser.add_argument('--confirm-isolated-and-authorized', action='store_true')
    args = parser.parse_args()
    if not args.confirm_isolated_and_authorized:
        parser.error('run only in an isolated environment with explicit permission to use the subscription')
    if args.suite in (*PINNED_PROJECT_SUITES, 'upstream') and not args.stock_only:
        parser.error('the real repository suites are for stock-only observation before selecting a candidate')
    if args.suite == 'upstream' and not args.upstream_root:
        parser.error('--upstream-root is required for the upstream suite')
    external = args.suite in ('swebench', 'tbench')
    codex_mode = not args.stock_only and args.candidate == 'codex'
    if external and not codex_mode and (args.split != 'dev' or (args.stock_only and args.repeats != 1)
                     or (not args.stock_only and (args.suite != 'swebench' or args.candidate not in ('behavior_probe', 'diff_reviewer', 'contract_check')
                                                  or args.repeats != 2 or args.external_evidence is None))):
        parser.error('external runs require stock dev calibration or a gated two-repeat SWE-bench dev pair')
    if external and codex_mode and args.split != 'dev':
        parser.error('head-to-head external Codex comparisons run on dev split first')
    if not external and args.candidate in ('behavior_probe', 'diff_reviewer', 'contract_check'):
        parser.error('this candidate is gated to the external dev experiment')
    if codex_mode and args.codex_home is None:
        parser.error('--codex-home is required for --candidate codex')
    if args.retry_rate_limit < 0 or args.rate_limit_wait < 0:
        parser.error('--retry-rate-limit and --rate-limit-wait must be non-negative')
    if external and (args.submission_dir is None or not args.submission_dir.is_dir()
                     or args.submission_dir.is_symlink() or (not args.resume and any(args.submission_dir.iterdir()))):
        parser.error('provide an empty --submission-dir for external tasks (or pass --resume); grade outside the OAuth runner')
    if args.suite == 'swebench' and not args.swebench_root:
        parser.error('--swebench-root is required for the swebench suite')
    if args.suite == 'tbench' and not args.tbench_root:
        parser.error('--tbench-root is required for the tbench suite')
    provider, _, model_id = args.model.partition('/')
    if provider not in ('openai', 'openai-codex') or not model_id or any(
            c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_' for c in model_id):
        parser.error('supply an explicit provider/model ID without globs or thinking suffix')
    if not 10 <= args.seconds <= 600:
        parser.error('--seconds must be between 10 and 600')
    if args.https_proxy:
        try:
            proxy = urlsplit(args.https_proxy)
            valid_proxy = (proxy.scheme == 'http' and proxy.hostname and proxy.port
                           and proxy.username is None and proxy.password is None
                           and not proxy.path and not proxy.query and not proxy.fragment)
        except ValueError:
            valid_proxy = False
        if not valid_proxy:
            parser.error('proxy must be http://host:port with no credentials or extra URL components')
    agent = args.agent_dir.resolve()
    if (agent == (Path.home() / '.pi/agent').resolve() or not (agent / 'auth.json').is_file()
            or (agent / 'auth.json').is_symlink()):
        parser.error('log into a dedicated disposable profile via Pi first')
    settings = agent / 'settings.json'
    try:
        custom_settings = not default_settings(settings)
    except (OSError, ValueError):
        parser.error('the disposable profile settings are unreadable or invalid')
    if (agent / 'models.json').exists() or (agent / 'models.json').is_symlink() or custom_settings:
        parser.error('the disposable profile must not override models or default settings')
    pi = shutil.which(args.pi)
    if not pi:
        parser.error('Pi executable not found')
    pi = str(Path(pi).absolute())
    manifest_path = args.manifest if args.manifest and args.suite in ('swebench', 'tbench', *STATEFUL_SUITES) else SUITES[args.suite]
    fixture_bytes = manifest_path.read_bytes()
    all_tasks = json.loads(fixture_bytes)
    if external:
        import external_trial
        try:
            external_trial.validate_public(all_tasks)
            archive_root = args.swebench_root if args.suite == 'swebench' else args.tbench_root
            for task in all_tasks:
                if task['split'] == args.split:
                    archive = archive_root / task['archive']
                    if (not archive.is_file() or archive.is_symlink() or
                            archive.stat().st_size > external_trial.MAX_BYTES or
                            external_trial.sha256(archive) != task['archive_sha256']):
                        raise ValueError('bad fixture archive')
        except (OSError, ValueError, TypeError):
            parser.error('invalid public external manifest or SHA-256 archive pin')
    elif args.suite in STATEFUL_SUITES:
        import stateful_trial
        stateful_trial.validate_stateful_tasks(all_tasks)
    tasks = [t for t in all_tasks if t['split'] == args.split]
    if not tasks or len({t['id'] for t in tasks}) != len(tasks):
        parser.error('fixture split must have tasks with distinct IDs')
    if external and not args.stock_only and not codex_mode:
        try:
            evidence = json.loads(args.external_evidence.read_bytes())
            if args.candidate == 'behavior_probe':
                external_trial.validate_pair_plan(tasks, evidence, args.model, args.thinking, args.seconds)
            else:
                external_trial.validate_reviewer_plan(tasks, evidence, args.model, args.thinking, args.seconds,
                                                      require_pytest=args.candidate == 'diff_reviewer')
        except (OSError, ValueError, KeyError, TypeError):
            parser.error('the targeted external task must reproduce the same independent functional failure twice')
    if args.suite == 'recovery':
        tasks = [recovery_fixture(tasks)]
        fixture_bytes = json.dumps(tasks, sort_keys=True).encode('utf-8')
    if args.suite in PINNED_PROJECT_SUITES:
        try:
            files = project_files(args.project_root)
        except (OSError, ValueError, subprocess.SubprocessError):
            parser.error('cannot read pinned v0.1.0 release; fetch the tag into the project repository')
        for task in tasks:
            additions = task.get('files_overlay', {})
            if set(additions) & files.keys() or not set(additions) <= set(task['editable']):
                parser.error('pinned fixture additions must be new editable paths')
            task['files'] = {**files, **additions}
    if args.suite == 'upstream':
        try:
            for task in tasks:
                task['files'] = upstream_files(task, args.upstream_root)
        except (OSError, ValueError, tarfile.TarError):
            parser.error('cannot read exact public archives for the upstream suite')
    candidate = args.candidate
    if args.suite in STATEFUL_SUITES:
        tasks = [stateful_trial.task_fixture(t) for t in tasks]
    if args.suite == 'compaction':
        from compaction_trial import CANDIDATE, run_trial, task_fixture
        from report import report
        candidate = 'compaction_hint'
        tasks = [task_fixture(t) for t in tasks]
        if not args.stock_only:
            try:
                if args.compaction_baseline is None:
                    raise ValueError('missing baseline')
                baseline = [json.loads(line) for line in args.compaction_baseline.read_text().splitlines() if line]
                header = baseline[0]
                if (header.get('pi'), header.get('suite'), header.get('model'), header.get('thinking'),
                    header.get('split'), header.get('repeats'), header.get('seconds_per_run'), header.get('fixtures_sha256'),
                    header.get('task_ids')) != (VERSION, args.suite, args.model, args.thinking, 'dev', 3, args.seconds,
                    hashlib.sha256(fixture_bytes).hexdigest(), [t['id'] for t in tasks]):
                    raise ValueError('baseline configuration mismatch')
                if report(baseline)['decision'] != 'compaction_failure_reproduced':
                    raise ValueError('no replicated baseline failure')
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                parser.error('supply complete 3-repeat stock dev baseline metrics with a recurring exposed grading failure')
    if args.suite not in ('swebench', 'tbench'):
        for task in tasks:
            fixture(task)  # Fail before model usage on malformed local fixtures.
    scheduled = list(plan(tasks, args.repeats, stock_only=args.stock_only, candidate=candidate))
    with tempfile.TemporaryDirectory(prefix='reins-eval-') as folder:
        scratch = Path(folder)
        home = scratch / 'home'
        home.mkdir()
        env = clean_env(home)
        if args.https_proxy:
            env.update({'NODE_USE_ENV_PROXY': '1', 'HTTPS_PROXY': args.https_proxy, 'HTTP_PROXY': args.https_proxy})
        result = command([pi, '--agent-dir', str(agent), *CLEAN_FLAGS, '--version'], scratch, env, 15)
        if result[:2] != ('exited', 0) or result[2].decode().strip() != VERSION:
            parser.error(f'expected Pi {VERSION}')
        auth_env = {**env, 'PI_CODING_AGENT_DIR': str(agent), 'PI_OFFLINE': '1'}
        auth = command([pi, 'auth', 'check', '--provider', provider, '--json', '--no-refresh'], scratch, auth_env, 15)
        try:
            status = json.loads(auth[2]) if auth[:2] == ('exited', 0) else None
        except ValueError:
            status = None
        if not isinstance(status, dict) or status.get('authType') != 'oauth' or status.get('status') != 'ready':
            parser.error('Pi did not report a subscription OAuth credential for this provider')
        catalog = command([pi, '--agent-dir', str(agent), *CLEAN_FLAGS, '--list-models', args.model], scratch, env, 20)
        if catalog[:2] != ('exited', 0) or not any(
                line.split()[:2] == [provider, model_id] for line in catalog[2].decode().splitlines()):
            parser.error('exact requested provider/model not found in the disposable profile model list')
        codex_bin = None
        codex_env = None
        codex_version = None
        if codex_mode:
            codex_home = args.codex_home.resolve()
            if codex_home == (Path.home() / '.codex').resolve() or not codex_home.is_dir() or codex_home.is_symlink():
                parser.error('log into a dedicated disposable CODEX_HOME profile via Codex first')
            codex_bin = shutil.which(args.codex)
            if not codex_bin:
                parser.error('Codex executable not found')
            codex_bin = str(Path(codex_bin).absolute())
            codex_env = {**env, 'CODEX_HOME': str(codex_home)}
            c_ver = command([codex_bin, '--version'], scratch, codex_env, 15)
            codex_version = c_ver[2].decode(errors='replace').strip() if c_ver[:2] == ('exited', 0) else None
            if not codex_version or not codex_version.startswith('codex-cli '):
                parser.error('failed to verify Codex CLI version')
            c_auth = command([codex_bin, 'login', 'status'], scratch, codex_env, 15, merge_stderr=True)
            if c_auth[:2] != ('exited', 0) or 'logged in' not in c_auth[2].decode(errors='replace').lower():
                parser.error('Codex CLI is not logged in inside --codex-home')
        header = {'type': 'experiment', 'pi': VERSION, 'codex': codex_version, 'model': args.model, 'thinking': args.thinking,
                  'suite': args.suite, 'split': args.split, 'repeats': args.repeats,
                  'seconds_per_run': args.seconds, 'metrics_schema': 2,
                  'force_compact': (not args.no_force_compact) if args.suite in STATEFUL_SUITES else None,
                  'task_ids': [t['id'] for t in tasks], 'planned_runs': len(scheduled),
                  'arms': ['stock'] if args.stock_only else ['stock', candidate],
                  'candidate_sha256': (hashlib.sha256((ROOT / 'eval/candidates/compaction-hint.ts').read_bytes()).hexdigest()
                                       if candidate == 'compaction_hint' and not args.stock_only
                                       and args.suite in ('compaction', *STATEFUL_SUITES) else None),
                  'behavior_probe_sha256': (hashlib.sha256(external_trial.BEHAVIOR_PROBE.read_bytes()).hexdigest()
                                           if external and not args.stock_only and candidate == 'behavior_probe' else None),
                  'diff_reviewer_sha256': (external_trial.sha256(external_trial.DIFF_REVIEWER)
                                           if external and not args.stock_only and candidate == 'diff_reviewer' else None),
                  'contract_check_sha256': ({path.name: external_trial.sha256(path)
                                             for path in (external_trial.CONTRACT_CHECK, external_trial.DIFF_REVIEWER)}
                                            if external and not args.stock_only and candidate == 'contract_check' else None),
                  'source_commit': PROJECT_COMMIT if args.suite in PINNED_PROJECT_SUITES else None,
                  'processes_per_run': (
                      max(len(t['turns']) + (0 if args.no_force_compact else len(stateful_trial.compact_turns(t))) for t in tasks)
                      if args.suite in STATEFUL_SUITES
                      else {'recovery': 2, 'compaction': 3}.get(args.suite, 1)
                  ),
                  'source_commits': ({t['id']: t['source_commit'] for t in tasks} if args.suite == 'upstream'
                                     else ({t['id']: t['source_commit'] for t in tasks} if external else None)),
                  'grade_mode': 'separate' if external else 'inline',
                  'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  'fixtures_sha256': hashlib.sha256(fixture_bytes).hexdigest(),
                  'template_sha256': hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()}
        header['plan_hash'] = compute_plan_hash(header)
        preserved_rows = []
        to_run = scheduled
        if args.resume:
            try:
                preserved_rows, to_run = load_resumable_state(
                    args.resume, header, scheduled,
                    submission_dir=args.submission_dir if external else None,
                )
            except (OSError, ValueError, KeyError, TypeError) as err:
                parser.error(f'cannot resume from {args.resume}: {err}')
        with args.output.open('x', encoding='utf-8') as report:
            def emit(row):
                print(json.dumps(row), file=report, flush=True)
            emit(header)
            for row in preserved_rows:
                emit(row)

            def execute_trial(task, arm, repetition):
                if args.suite == 'recovery':
                    return run_recovery(pi, agent, args.model, args.thinking, args.seconds, task, repetition, scratch, env)
                if args.suite == 'compaction':
                    return run_trial(pi, agent, args.model, args.thinking, args.seconds, task, arm,
                                     repetition, scratch, env, sys.modules[__name__])
                if external:
                    return external_trial.run_submission(
                        pi, agent, args.model, args.thinking, args.seconds,
                        task, arm, repetition, scratch, env, archive_root,
                        args.submission_dir, args.suite, sys.modules[__name__],
                        session_candidate=(candidate if not args.stock_only and candidate in
                                           ('diff_reviewer', 'contract_check') else None),
                        codex_bin=codex_bin, codex_env=codex_env)
                if args.suite in STATEFUL_SUITES:
                    return stateful_trial.run_stateful_trial(
                        pi, agent, args.model, args.thinking, args.seconds, task, arm,
                        repetition, scratch, env, sys.modules[__name__], track=args.suite,
                        force_compact=not args.no_force_compact, codex_bin=codex_bin, codex_env=codex_env)
                return run_one(pi, agent, args.model, args.thinking, args.seconds, task, arm, repetition,
                               scratch, env, codex_bin=codex_bin, codex_env=codex_env)

            for task, arm, repetition in to_run:
                attempts = 0
                while True:
                    row = execute_trial(task, arm, repetition)
                    if row['status'] == 'rate_limited' and attempts < args.retry_rate_limit:
                        attempts += 1
                        wait_s = max(args.rate_limit_wait,
                                     (row.get('metrics') or {}).get('retry_after_seconds') or 0)
                        print(f'{task["id"]} rep={repetition} {arm}: rate_limited (retry {attempts}/{args.retry_rate_limit} after {wait_s}s)', flush=True)
                        time.sleep(wait_s)
                        continue
                    if attempts:
                        row['rate_limit_retries'] = attempts
                    break
                emit(row)
                print(f'{task["id"]} rep={repetition} {arm}: {row["status"]}', flush=True)
                if row['status'] not in ('pass', 'grade_failed', 'scope_violation', 'submitted'):
                    return 2  # Don't spend further requests after a runtime/provider failure.
    return 0


if __name__ == '__main__':
    sys.exit(main())
