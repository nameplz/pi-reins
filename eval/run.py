#!/usr/bin/env python3
"""Run a bounded, paired Pi experiment in an operator-provided isolated environment."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / 'eval/tasks.json'
SUITES = {'smoke': TASKS, 'maintenance': ROOT / 'eval/maintenance.json'}
TEMPLATE = ROOT / 'prompts/reins-verify.md'
VERSION = '1.9.1'
CLEAN_FLAGS = ['--offline', '-na', '-nc', '-ne', '-ns', '-np', '--no-mcp', '--no-themes', '--no-session']
TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')
MAX_STREAM = 16 * 1024 * 1024
VISIBLE_PASS = 'reins:visible-check-passed'


def clean_env(home):
    return {'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath),
            'PYTHONDONTWRITEBYTECODE': '1', 'GIT_CONFIG_NOSYSTEM': '1'}


def command(argv, cwd, env, seconds, *, stdin=None):
    """Capture only bounded stdout; kill the process group on timeout/overflow/interrupt."""
    start = time.monotonic()
    with subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True,
                          stdin=stdin if stdin is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        output = bytearray()
        try:
            with selectors.DefaultSelector() as selection:
                selection.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    left = seconds - (time.monotonic() - start)
                    if left <= 0 or not selection.select(left):
                        return 'timeout', None, b''
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_STREAM:
                        return 'output_limit', None, b''
            left = max(0, seconds - (time.monotonic() - start))
            try:
                return 'exited', proc.wait(timeout=left), bytes(output)
            except subprocess.TimeoutExpired:
                return 'timeout', None, b''
        finally:
            # This is cleanup, not containment: a child could create another process group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def events(raw):
    if not raw.endswith(b'\n'):
        raise ValueError('truncated JSONL')
    for line in raw.split(b'\n')[:-1]:
        record = json.loads(line)
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError('invalid event')
        yield record


def summarize(raw):
    records = list(events(raw))
    messages = [e['message'] for e in records
                if e['type'] == 'message_end' and isinstance(e.get('message'), dict)
                and e['message'].get('role') == 'assistant']
    settled = next((e for e in reversed(records) if e['type'] == 'agent_settled'), {})
    last = messages[-1] if messages else {}
    failure = str(last.get('errorMessage') or '').lower()
    provider_signal = next((kind for kind, hints in (
        ('quota_or_rate_limit', ('429', 'rate_limit', 'rate limit', 'quota')),
        ('authorization', ('401', '403', 'unauthorized', 'forbidden', 'permission')),
        ('model_unavailable', ('404', 'model_not_found', 'model not found')),
        ('connection', ('econn', 'fetch failed', 'network', 'socket', 'connection')),
        ('invalid_request', ('400', 'invalid_request')),
    ) if any(hint in failure for hint in hints)), None)
    usage = [m.get('usage') or {} for m in messages]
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
    return {
        'visible_check_pass_markers': marked_checks,
        'visible_check_calls_exact': len(visible_calls),
        'visible_check_non_error_exact': sum(e.get('isError') is False for e in observed_checks),
        'complete': (bool(records) and records[0]['type'] == 'session' and bool(messages)
                     and settled.get('aborted') is False and messages[-1].get('stopReason') == 'stop'),
        'provider_signal': provider_signal,
        'assistant_messages': len(messages),
        'tool_calls': sum(e['type'] == 'tool_execution_start' for e in records),
        'tool_errors': sum(e['type'] == 'tool_execution_end' and e.get('isError') is True for e in records),
        'retries': sum(e['type'] == 'auto_retry_start' for e in records),
        'compactions': sum(e['type'] == 'compaction_start' for e in records),
        'assistant_reported_tokens': tokens,
    }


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


def run_one(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env):
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        work = Path(folder)
        snapshot = prepare(work, task)
        prompt = task['prompt'] + ' The provided visible check is `python3 check.py`.'
        flags = []
        if arm == 'template':
            flags = ['--prompt-template', str(TEMPLATE)]
            prompt = '/reins-verify "' + prompt.replace('"', '\\"') + '"'
        argv = [pi, '--agent-dir', str(agent), *CLEAN_FLAGS, *flags, '--mode', 'json',
                '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking, '--', prompt]
        start = time.monotonic()
        outcome, code, stream = command(argv, work, env, seconds)
        elapsed = round(time.monotonic() - start, 3)
        metrics = None
        if outcome == 'exited':
            try:
                metrics = summarize(stream)
            except (ValueError, AttributeError, TypeError):
                outcome = 'invalid_jsonl'
            else:
                outcome = grade(work, task, snapshot, env) if code == 0 and metrics['complete'] else 'pi_failed'
        return {'task': task['id'], 'arm': arm, 'repetition': repetition,
                'status': outcome, 'pi_seconds': elapsed, 'pi_exit_code': code, 'metrics': metrics}


def plan(tasks, repeats):
    for repetition in range(1, repeats + 1):
        for index, task in enumerate(tasks):
            arms = ('stock', 'template') if (index + repetition) % 2 else ('template', 'stock')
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
    parser.add_argument('--agent-dir', required=True, type=Path)
    parser.add_argument('--model', required=True, help='exact openai/<id> or openai-codex/<id>')
    parser.add_argument('--thinking', choices=['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'], required=True)
    parser.add_argument('--suite', choices=SUITES, default='smoke')
    parser.add_argument('--split', choices=['dev', 'holdout'], default='dev')
    parser.add_argument('--repeats', type=int, choices=range(1, 6), default=2)
    parser.add_argument('--seconds', type=int, default=120)
    parser.add_argument('--output', type=Path, required=True, help='new JSONL results file')
    parser.add_argument('--https-proxy', help='optional isolation-provided HTTP CONNECT proxy URL, without credentials')
    parser.add_argument('--confirm-isolated-and-authorized', action='store_true')
    args = parser.parse_args()
    if not args.confirm_isolated_and_authorized:
        parser.error('run only in an isolated environment with explicit permission to use the subscription')
    provider, _, model_id = args.model.partition('/')
    if provider not in ('openai', 'openai-codex') or not model_id or any(
            c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_' for c in model_id):
        parser.error('supply an explicit provider/model ID without globs or thinking suffix')
    if not 10 <= args.seconds <= 300:
        parser.error('--seconds must be between 10 and 300')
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
    fixture_bytes = SUITES[args.suite].read_bytes()
    tasks = [t for t in json.loads(fixture_bytes) if t['split'] == args.split]
    if not tasks or len({t['id'] for t in tasks}) != len(tasks):
        parser.error('fixture split must have tasks with distinct IDs')
    for task in tasks:
        fixture(task)  # Fail before authorization checks or model usage on malformed local fixtures.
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
        with args.output.open('x', encoding='utf-8') as report:
            def emit(row):
                print(json.dumps(row), file=report, flush=True)
            emit({'type': 'experiment', 'pi': VERSION, 'model': args.model, 'thinking': args.thinking,
                  'suite': args.suite, 'split': args.split, 'repeats': args.repeats,
                  'seconds_per_run': args.seconds, 'metrics_schema': 2,
                  'task_ids': [t['id'] for t in tasks], 'planned_runs': len(tasks) * args.repeats * 2,
                  'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  'fixtures_sha256': hashlib.sha256(fixture_bytes).hexdigest(),
                  'template_sha256': hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()})
            for task, arm, repetition in plan(tasks, args.repeats):
                row = run_one(pi, agent, args.model, args.thinking, args.seconds, task, arm, repetition, scratch, env)
                emit(row)
                print(f'{task["id"]} rep={repetition} {arm}: {row["status"]}', flush=True)
                if row['status'] not in ('pass', 'grade_failed', 'scope_violation'):
                    return 2  # Don't spend further requests after a runtime/provider failure.
    return 0


if __name__ == '__main__':
    sys.exit(main())
