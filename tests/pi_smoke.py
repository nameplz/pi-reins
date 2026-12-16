"""Real Pi CLI smoke checks. No subscription, real provider or model-generated code."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))
from run import VISIBLE_PASS, clean_env, events, run_one, summarize  # noqa: E402


@contextmanager
def model_stub(route=None):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body))
            delta = {'role': 'assistant', 'content': 'Offline smoke.'}
            finish = 'stop'
            tool_turns = sum(m['role'] == 'tool' for m in body['messages'])
            if body.get('tools'):
                script = [('bash', {'command': 'python3 -B ./check.py'})]
                if any(m['role'] == 'user' and 'loopback grading fixture' in str(m['content']) for m in body['messages']):
                    script = [
                        ('write', {'path': 'calc/core.py', 'content': 'def double(n):\n    return 2 * n\n'}),
                        ('write', {'path': 'calc/render.py', 'content': 'from calc.core import double\ndef render(n):\n    return str(double(n))\n'}),
                        *script,
                    ]
                user_requests = [str(m['content']) for m in body['messages'] if m['role'] == 'user']
                if user_requests and 'Start the interruption fixture.' in user_requests[-1]:
                    script = [('bash', {'command': "printf checkpoint > checkpoint.txt; printf 'reins-tool-in-flight\\n'; "
                                              'sleep 20; touch late.txt', 'timeout': 25})]
                elif user_requests and 'Resume the interruption fixture.' in user_requests[-1]:
                    script = []
                if tool_turns < len(script):
                    tool, args = script[tool_turns]
                    delta = {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': f'call_{tool_turns}',
                        'type': 'function', 'function': {'name': tool, 'arguments': json.dumps(args)}}]}
                    finish = 'tool_calls'
            if route is not None:
                delta, finish = route(body, len(requests))
            if isinstance(finish, int):
                payload = json.dumps({'error': {'message': 'temporary overloaded', 'type': 'server_error'}}).encode()
                self.send_response(finish)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            chunk = {'id': 'stub', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'stub',
                     'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
                     'usage': {'prompt_tokens': 40, 'completion_tokens': 3, 'total_tokens': 43}}
            payload = f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/v1', requests
        finally:
            server.shutdown()
            thread.join()


def cancel_during_tool(argv, work, env):
    with subprocess.Popen(argv, cwd=work, env=env, start_new_session=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        lines = Queue()

        def consume():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        reader = threading.Thread(target=consume, daemon=True)
        reader.start()

        def send(record):
            proc.stdin.write(json.dumps(record).encode() + b'\n')
            proc.stdin.flush()

        def receive():
            line = lines.get(timeout=max(0, deadline - time.monotonic()))
            assert line is not None, 'Pi exited before acknowledging interruption'
            return json.loads(line)

        deadline = time.monotonic() + 15
        try:
            send({'id': 'interrupt-prompt', 'type': 'prompt', 'message': 'Start the interruption fixture.'})
            while True:
                record = receive()
                if (record['type'] == 'tool_execution_update'
                        and 'reins-tool-in-flight' in str(record.get('partialResult'))):
                    assert (work / 'checkpoint.txt').read_text() == 'checkpoint'
                    break
                assert record['type'] != 'agent_settled', 'tool settled before cancellation'
            send({'id': 'interrupt-abort', 'type': 'abort'})
            ack = settled = False
            while not (ack and settled):
                record = receive()
                if record.get('id') == 'interrupt-abort' and record['type'] == 'response':
                    ack = record['success'] is True
                if record['type'] == 'agent_settled':
                    settled = record.get('aborted') is True
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
            assert not (work / 'late.txt').exists()
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            reader.join(timeout=5)


def main():
    pi = shutil.which(os.environ.get('PI_BIN', 'pi'))
    if not pi:
        raise SystemExit('Pi not found; install Pi 1.9.1 or set PI_BIN')
    with tempfile.TemporaryDirectory(prefix='reins-smoke-') as folder:
        root = Path(folder)
        home, work, agent, repo = (root / n for n in ('home', 'work', 'agent', 'repo'))
        for path in (home, work, agent, repo):
            path.mkdir()
        settings = agent / 'settings.json'
        env = {'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath), 'GIT_CONFIG_NOSYSTEM': '1',
               'GIT_TERMINAL_PROMPT': '0', 'npm_config_offline': 'true', 'npm_config_ignore_scripts': 'true'}

        def run(*args, cwd=work, more=None, stdin=None, expected=0):
            result = subprocess.run(args, cwd=cwd, env={**env, **(more or {})}, input=stdin,
                                    capture_output=True, timeout=30, check=False)
            if result.returncode != expected:
                raise AssertionError(f'{args}: exit {result.returncode}; {result.stderr.decode(errors="replace")}')
            return result.stdout

        def cli(*args, **kwargs):
            return run(pi, '--agent-dir', str(agent), *args, **kwargs)

        flags = ['--offline', '-na', '-nc', '-ne', '-ns', '--no-mcp', '--no-themes', '--no-session', '--no-tools']

        def commands():
            data = cli(*flags, '--mode', 'rpc', stdin=b'{"type":"get_commands"}\n')
            response = next(e for e in events(data) if e.get('command') == 'get_commands')
            assert response['success'], response
            return {c['name']: c for c in response['data']['commands']}

        assert cli('--offline', '-ne', '--version').strip() == b'1.9.1', 'expected Pi 1.9.1'
        assert 'reins-verify' not in commands()
        assert b'not_ready' in run(pi, 'auth', 'check', '--provider', 'openai', '--no-refresh',
                                   more={'PI_CODING_AGENT_DIR': str(agent), 'PI_OFFLINE': '1'}, expected=1)
        cli('install', str(ROOT))
        assert cli('list').strip()
        command_info = commands()['reins-verify']
        assert command_info['source'] == 'prompt'
        original = settings.read_text()
        filtered = json.loads(original)
        source = filtered['packages'][0]
        filtered['packages'][0] = {'source': source, 'prompts': []}
        settings.write_text(json.dumps(filtered))
        assert 'reins-verify' not in commands()
        settings.write_text(original)

        with model_stub() as (url, requests):
            models = agent / 'models.json'
            models.write_text(json.dumps({'providers': {'smoke': {'baseUrl': url, 'apiKey': 'offline-stub',
                'api': 'openai-completions', 'models': [{'id': 'stub', 'name': 'Stub'}]}}}))
            listed = cli(*flags, '--list-models', 'smoke/stub').decode()
            assert any(line.split()[:2] == ['smoke', 'stub'] for line in listed.splitlines())
            common = [*flags, '--model', 'smoke/stub', '--mode', 'json']
            task = 'Fix café\u2028and report.'
            system_messages = []
            for extra, prompt, expanded in [
                (['-np'], task, False),
                ([], task, False),
                ([], '/reins-verify "' + task + '"', True),
                (['-np', '--prompt-template', str(ROOT / 'prompts/reins-verify.md')], '/reins-verify "' + task + '"', True),
                ([], '/reins-verify', True),
            ]:
                data = cli(*common, *extra, '--', prompt)
                metrics = summarize(data)
                assert metrics['complete'], 'Pi run did not settle normally'
                assert metrics['assistant_reported_tokens']['totalTokens'] == 43
                path, body = requests[-1]
                assert path == '/v1/chat/completions' and body['model'] == 'stub'
                system_messages.append([m for m in body['messages'] if m['role'] in ('system', 'developer')])
                user = [m for m in body['messages'] if m['role'] == 'user'][-1]['content']
                if isinstance(user, list):
                    user = ''.join(block['text'] for block in user)
                if expanded:
                    assert user.startswith('Task: ') and 'Do not claim verification without a result.' in user
                    assert (task if prompt != '/reins-verify' else 'No task was supplied') in user
                else:
                    assert user == task
            assert len(requests) == 5
            assert all(system == system_messages[0] for system in system_messages)
            (work / 'check.py').write_text(f'print({VISIBLE_PASS!r})\n')
            with_bash = [flag for flag in common if flag != '--no-tools']
            tool_metrics = summarize(cli(*with_bash, '--tools', 'bash', '--', 'Run the stub check.'))
            assert tool_metrics['complete'] and tool_metrics['tool_calls'] == 1, tool_metrics
            assert tool_metrics['visible_check_calls_exact'] == 1, tool_metrics
            assert tool_metrics['visible_check_pass_markers'] == 1, tool_metrics
            assert len(requests) == 7

            # First and second turns use different Pi processes and a real persisted session.
            session = root / 'restart.jsonl'
            resume_flags = [flag for flag in common if flag != '--no-session']
            first = cli(*resume_flags, '--session', str(session), '--', 'Keep the checkpoint: yellow ledger.')
            second = cli(*resume_flags, '--session', str(session), '--', 'Continue from the checkpoint.')
            assert session.is_file() and summarize(first)['complete'] and summarize(second)['complete']
            headers = (next(events(first)), next(events(second)))
            assert headers[0]['id'] == headers[1]['id']
            resumed = requests[-1][1]['messages']
            assert 'Keep the checkpoint: yellow ledger.' in json.dumps(resumed)
            assert any(m['role'] == 'assistant' and 'Offline smoke.' in json.dumps(m) for m in resumed)
            assert 'Continue from the checkpoint.' in json.dumps(resumed)
            assert len(requests) == 9

            task = {'id': 'scripted-loopback', 'prompt': 'Fix the loopback grading fixture.',
                    'editable': ['calc/core.py', 'calc/render.py'],
                    'files': {'calc/__init__.py': '', 'calc/core.py': 'def double(n):\n    return n\n',
                              'calc/render.py': 'def render(n):\n    return n\n'},
                    'visible': 'from calc.render import render\nassert render(2) == "4"',
                    'grade': 'from calc.render import render\nassert render(0) == "0" and render(-2) == "-4"'}
            row = run_one(pi, agent, 'smoke/stub', 'off', 20, task, 'template', 1, root, clean_env(home))
            assert row['status'] == 'pass' and row['metrics']['visible_check_pass_markers'] == 1, row
            assert len(requests) == 13

            interrupted = root / 'interrupted.jsonl'
            rpc_flags = [f for f in flags if f not in ('--no-session', '--no-tools')]
            cancel_during_tool([pi, '--agent-dir', str(agent), *rpc_flags, '--model', 'smoke/stub',
                                '--mode', 'rpc', '--session', str(interrupted), '--tools', 'bash'], work, env)
            data = cli(*resume_flags, '--session', str(interrupted), '--', 'Resume the interruption fixture.')
            assert summarize(data)['complete']
            assert next(events(data))['id'] == next(events(interrupted.read_bytes()))['id']
            assert any(m['role'] == 'user' and 'Start the interruption fixture.' in str(m['content'])
                       for m in requests[-1][1]['messages'])
            assert (work / 'checkpoint.txt').read_text() == 'checkpoint' and not (work / 'late.txt').exists()
            print('PASS RPC abort during active Bash, checkpoint retained, cancelled tail absent, session resumed')
            models.unlink()
        cli('remove', str(ROOT))
        assert 'reins-verify' not in commands()
        run(pi, 'auth', 'logout', 'openai', more={'PI_CODING_AGENT_DIR': str(agent), 'PI_OFFLINE': '1'})
        assert not (agent / 'auth.json').exists() or json.loads((agent / 'auth.json').read_text()) == {}
        print('PASS local install, discovery, disable, template expansion via loopback, remove; clean auth state')

        # Exercise Pi's real Git workflow without fetching or pushing a public repository.
        def git(*args):
            return run('git', '-c', 'user.name=Pi Reins Test', '-c', 'user.email=test@example.invalid',
                       *args, cwd=repo)

        shutil.copy(ROOT / 'package.json', repo)
        shutil.copytree(ROOT / 'prompts', repo / 'prompts')
        git('init', '-q', '-b', 'main')
        git('add', 'package.json', 'prompts')
        git('commit', '-qm', 'initial')
        git('tag', 'v1')
        source = 'git:https://example.invalid/reins/package.git'
        rewrite = {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': f'url.{repo.as_uri()}.insteadOf',
                   'GIT_CONFIG_VALUE_0': 'https://example.invalid/reins/package.git'}
        cli('install', source, more=rewrite)
        assert commands()['reins-verify']['description'].startswith('Work on a task')
        template = repo / 'prompts/reins-verify.md'
        template.write_text(template.read_text().replace('Work on a task', 'Complete a task'))
        git('add', 'prompts')
        git('commit', '-qm', 'change template metadata')
        git('tag', 'v2')
        cli('update', source, more=rewrite)
        assert commands()['reins-verify']['description'].startswith('Complete a task')
        cli('remove', source, more=rewrite)
        assert 'reins-verify' not in commands()
        for ref, description, opposite in [('v2', 'Complete a task', 'Work on a task'),
                                           ('v1', 'Work on a task', 'Complete a task')]:
            pinned = f'{source}@{ref}'
            cli('install', pinned, more=rewrite)
            assert commands()['reins-verify']['description'].startswith(description)
            cli('update', pinned, more=rewrite)
            discovered = commands()['reins-verify']['description']
            assert discovered.startswith(description) and not discovered.startswith(opposite)
            cli('remove', pinned, more=rewrite)
            assert 'reins-verify' not in commands()
        print('PASS Git install, unpinned update, pinned reconciliation, rollback, and remove via local URL rewrite')


if __name__ == '__main__':
    main()
