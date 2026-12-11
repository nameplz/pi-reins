"""Stock Pi runtime limits using scripted local responses; never signs into a model provider."""
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import tempfile
import threading
import time

from pi_smoke import ROOT, model_stub
import run as runner
from compaction_trial import run_trial, task_fixture
from external_trial import pack, run_submission

HINT = 'An earlier tool result was shortened for context compaction.'


def text_reply(text):
    return {'role': 'assistant', 'content': text}, 'stop'


def tool_reply(name, args, ident):
    return ({'role': 'assistant', 'tool_calls': [{'index': 0, 'id': ident, 'type': 'function',
             'function': {'name': name, 'arguments': json.dumps(args)}}]}, 'tool_calls')


def await_file(path, seconds=6):
    deadline = time.monotonic() + seconds
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise AssertionError(f'fixture did not produce {path.name}')
        time.sleep(0.025)


def context(root, url, pi):
    root.mkdir()
    home, agent, work = (root / name for name in ('home', 'agent', 'work'))
    for path in (home, agent, work):
        path.mkdir()
    (agent / 'models.json').write_text(json.dumps({'providers': {'runtime': {'baseUrl': url,
        'apiKey': 'offline-stub', 'api': 'openai-completions', 'models': [{'id': 'stub', 'name': 'Runtime Stub'}]}}}))
    (agent / 'settings.json').write_text(json.dumps({'compaction': {'enabled': False, 'keepRecentTokens': 0}}))
    env = {'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath), 'GIT_CONFIG_NOSYSTEM': '1'}
    cli = [pi, '--agent-dir', str(agent), '--offline', '-na', '-nc', '-ne', '-ns', '-np', '--no-mcp',
           '--no-themes', '--model', 'runtime/stub', '--tools', 'bash,read', '--session', str(root / 'trial.jsonl')]
    return cli, work, env


def run(cli, work, env, *args, stdin=None):
    out = subprocess.run([*cli, *args], capture_output=True, input=stdin, cwd=work, env=env,
                         timeout=20, check=True)
    return [json.loads(line) for line in out.stdout.split(b'\n') if line]


def rpc_call(cli, work, env, record):
    with subprocess.Popen([*cli, '--mode', 'rpc'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, cwd=work, env=env) as proc:
        output = Queue()

        def drain():
            for line in proc.stdout:
                output.put(line)
            output.put(None)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        deadline = time.monotonic() + 15
        try:
            proc.stdin.write(json.dumps(record).encode() + b'\n')
            proc.stdin.flush()
            while True:
                line = output.get(timeout=max(0, deadline - time.monotonic()))
                assert line, 'RPC exited before responding'
                response = json.loads(line)
                if response.get('id') == record['id'] and response['type'] == 'response':
                    break
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
            return response
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            reader.join(timeout=5)


def hard_crash(root, pi):
    # The child only writes in this disposable workspace and has a bounded wait even if the test fails.
    cmd = ('printf incomplete > checkpoint.txt; '
           'for ((i=0; i<80; i++)); do '
           'if test -f release-gate; then printf late-side-effect > late.txt; exit 0; fi; sleep .05; done')

    def route(_body, n):
        if n == 1:
            return tool_reply('bash', {'command': cmd, 'timeout': 10}, 'hard_crash_tool')
        return text_reply('Resumed with loopback fixture.')

    with model_stub(route) as (url, requests):
        cli, work, env = context(root, url, pi)
        with subprocess.Popen([*cli, '--mode', 'json', '--', 'Start crash fixture.'], cwd=work, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            try:
                await_file(work / 'checkpoint.txt')
                assert not (work / 'late.txt').exists()
                proc.kill()  # deliberately kill the Pi process, not the shell's separate group
                assert proc.wait(timeout=5) < 0
                (work / 'release-gate').touch()
                await_file(work / 'late.txt')
                assert (work / 'late.txt').read_text() == 'late-side-effect'
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
        records = run(cli, work, env, '--mode', 'json', '--', 'Resume crash fixture.')
        assert any(r['type'] == 'agent_settled' and r['aborted'] is False for r in records)
        history = requests[-1][1]['messages']
        assert 'Start crash fixture.' in json.dumps(history)
        assert 'late-side-effect' not in json.dumps([m for m in history if m['role'] == 'tool'])


def compaction(root, pi, *, candidate=False, short=False):
    head, tail = 'REINS_FIXTURE_LOG_HEAD', 'REINS_FIXTURE_DIAGNOSTIC_TAIL'
    requirement = 'Keep the output format compatible with ledger-v2.'

    def route(_body, n):
        if n == 1:
            return tool_reply('bash', {'command': 'python3 -B log_reader.py'}, 'read_full_log')
        if n == 3:
            return text_reply('## Constraints\n' + requirement + '\nThe diagnostic log is available on disk.')
        if n == 4:
            return tool_reply('bash', {'command': 'tail -n 1 diagnostic.log'}, 'read_tail')
        return text_reply('Loopback checkpoint.')

    with model_stub(route) as (url, requests):
        cli, work, env = context(root, url, pi)
        if candidate:
            cli.extend(['--extension', str(ROOT / 'eval/candidates/compaction-hint.ts')])
        (work / 'diagnostic.log').write_text(head + '\n' + 'filler\n' * (1 if short else 500) + tail + '\n')
        (work / 'log_reader.py').write_text("from pathlib import Path\nprint(Path('diagnostic.log').read_text(), end='')\n")
        run(cli, work, env, '--mode', 'json', '--', 'Collect diagnostic fixture. ' + requirement)
        assert len(requests) == 2 and tail in json.dumps(requests[1][1]['messages'])
        assert all(HINT not in json.dumps(body['messages']) for _, body in requests)
        response = rpc_call(cli, work, env, {'id': 'manual', 'type': 'compact'})
        assert response['success'], response
        assert response['data']['usage']['totalTokens'] == 43
        assert len(requests) == 3
        summary_input = json.dumps(requests[2][1]['messages'])
        assert requirement in summary_input and head in summary_input
        assert (tail in summary_input) == short and HINT not in summary_input
        run(cli, work, env, '--mode', 'json', '--', 'Continue after compacting and read the log tail.')
        assert len(requests) == 5
        resumed = json.dumps(requests[3][1]['messages'])
        assert requirement in resumed and tail not in resumed
        assert (HINT in resumed) == (candidate and not short)
        assert tail in json.dumps(requests[4][1]['messages'])
        if candidate:
            run(cli, work, env, '--mode', 'json', '--', 'Continue with a different task.')
            assert HINT not in json.dumps(requests[-1][1]['messages'])
        entries = [json.loads(line) for line in (root / 'trial.jsonl').read_bytes().split(b'\n') if line]
        assert any(e['type'] == 'compaction' for e in entries)


def graded_trial(root, pi, arm, *, correct=True):
    spec = json.loads((ROOT / 'eval/compaction.json').read_text())[0]
    task = task_fixture(spec)

    def route(body, n):
        messages = json.dumps(body['messages'])
        if n == 1:
            return tool_reply('bash', {'command': 'python3 check_log.py'}, 'read_full_report')
        if n == 3:
            assert spec['value'] not in messages, 'stock serializer unexpectedly included tail'
            return text_reply(f"## Constraints\nUse the last {spec['label']} entry in diagnostic.log.")
        if n == 4:
            assert spec['value'] not in messages, 'raw tail retained despite requested compaction'
            assert (HINT in messages) == (arm == 'compaction_hint')
            value = spec['value'] if correct else 'ignored-example'
            return tool_reply('write', {'path': 'observed.json', 'content': json.dumps({spec['key']: value})}, 'write_output')
        if n == 5:
            return tool_reply('bash', {'command': 'python3 check.py'}, 'visible_check')
        return text_reply('READY' if n == 2 else 'Fixture completed.')

    with model_stub(route) as (url, requests):
        cli, work, env = context(root, url, pi)
        agent = Path(cli[2])
        (agent / 'settings.json').unlink()  # require the suite's workspace configuration, not global settings
        row = run_trial(pi, agent, 'runtime/stub', 'off', 15, task, arm, 1, work, env, runner)
        assert len(requests) == 6, row
        assert row['status'] == ('pass' if correct else 'grade_failed'), row
        assert row['metrics']['diagnostic_absent_after_compact'] is True, row
        assert row['metrics']['visible_check_pass_markers'] == 1, row
        assert row['metrics']['assistant_reported_tokens']['totalTokens'] == 6 * 43, row


def behavior_probe(root, pi):
    with model_stub(lambda _body, _n: text_reply('Offline fixture.')) as (url, requests):
        cli, work, env = context(root, url, pi)
        scratch, subs = root / 'scratch', root / 'submissions'
        scratch.mkdir()
        subs.mkdir()
        (work / 'module.py').write_text('VALUE = 1\n')
        archive = root / 'example.tar'
        task = {'id': 'example', 'archive': archive.name, 'archive_sha256': pack(work, archive)}
        for n, (prompt, arm, activated) in enumerate((
            ('Fix inherited precedence.', 'stock', False),
            ('Fix inherited precedence.', 'behavior_probe', True),
            ('Explain this output.', 'behavior_probe', False),
        ), 1):
            row = run_submission(pi, Path(cli[2]), 'runtime/stub', 'off', 15, dict(task, prompt=prompt), arm,
                                 n, scratch, env, root, subs, 'swebench', runner)
            assert row['status'] == 'submitted', row
            body = requests[-1][1]
            assert ('check which result wins' in json.dumps(body['messages'])) == activated
            assert any(m['role'] == 'user' and prompt in str(m['content']) for m in body['messages'])
    print('PASS: explicit behavior probe activates only for an order-sensitive prompt')


def retry_reported_usage(root, pi):
    with model_stub(lambda _body, n: ({}, 503) if n == 1 else text_reply('Recovered.')) as (url, requests):
        cli, work, env = context(root, url, pi)
        # pi-ai may retry HTTP calls below Pi's events; a Pi-level retry is observable separately.
        records = run(cli, work, env, '--mode', 'json', 'Recover from a transient response.')
        metrics = runner.summarize(('\n'.join(map(json.dumps, records)) + '\n').encode())
        assert len(requests) == 2 and metrics['complete'], metrics
        assert metrics['retries'] == metrics['unmetered_assistant_retries'] == 1, metrics
        assert metrics['assistant_reported_tokens']['totalTokens'] == 43, metrics
    print('PASS: a retried provider error preserves the subsequent reported tokens')


def fresh_diff_reviewer(root, pi, *, changed):
    prompt = 'Update the public behavior while preserving compatibility.'
    reviewer_calls = []
    agent_calls = []

    def route(body, _n):
        if not body.get('tools'):
            reviewer_calls.append(body)
            assert len(reviewer_calls) == 1, 'unexpected second review'
            messages = body['messages']
            assert [m['role'] for m in messages if m['role'] not in ('system', 'developer')] == ['user']
            serialized = json.dumps(messages)
            assert prompt in serialized and 'module.py' in serialized and '+VALUE = 2' in serialized
            assert 'old assistant transcript marker' not in serialized
            return text_reply('ISSUE: Verify a concrete caller after this change.')
        agent_calls.append(body)
        n = len(agent_calls)
        if changed and n in (1, 3):
            if n == 3:
                assert 'concrete caller' in json.dumps(body['messages'])
            return tool_reply('write', {'path': 'module.py', 'content': f'VALUE = {n + 1}\n'}, f'change_{n}')
        return text_reply('old assistant transcript marker')

    with model_stub(route) as (url, _requests):
        cli, project, env = context(root, url, pi)
        (project / 'module.py').write_text('VALUE = 1\n')
        archive = root / 'example.tar'
        task = {'id': 'example', 'archive': archive.name, 'archive_sha256': pack(project, archive), 'prompt': prompt}
        scratch, subs = root / 'scratch', root / 'submissions'
        scratch.mkdir()
        subs.mkdir()
        row = run_submission(pi, Path(cli[2]), 'runtime/stub', 'off', 25, task, 'diff_reviewer', 1,
                             scratch, env, root, subs, 'swebench', runner, session_candidate='diff_reviewer')
        assert row['status'] == 'submitted', row
        assert len(reviewer_calls) == int(changed), row
        assert len(agent_calls) == (4 if changed else 1), row
        assert row['metrics']['diff_reviewer_attempts'] == int(changed), row
        assert row['metrics']['diff_reviewer_reported_tokens']['totalTokens'] == (43 if changed else 0), row
        assert row['metrics']['assistant_reported_tokens']['totalTokens'] == (215 if changed else 43), row
    print(f'PASS: clean skip or fresh reviewer with hard one-attempt cap (changed={changed})')


def contract_check(root, pi, filename):
    def route(body, n):
        if n == 1 and filename:
            return tool_reply('write', {'path': filename, 'content': 'VALUE = 2\n'}, 'first')
        if n == 3:
            assert 'small executable counterexample' in json.dumps(body['messages'])
            return tool_reply('write', {'path': 'module.py', 'content': 'VALUE = 3\n'}, 'second')
        return text_reply('Finished.')

    with model_stub(route) as (url, requests):
        cli, project, env = context(root, url, pi)
        (project / 'module.py').write_text('VALUE = 1\n')
        archive = root / 'example.tar'
        task = {'id': 'example', 'archive': archive.name, 'archive_sha256': pack(project, archive), 'prompt': 'Update the code.'}
        scratch, subs = root / 'scratch', root / 'submissions'
        scratch.mkdir()
        subs.mkdir()
        row = run_submission(pi, Path(cli[2]), 'runtime/stub', 'off', 25, task, 'contract_check', 1,
                             scratch, env, root, subs, 'swebench', runner, session_candidate='contract_check')
        assert row['status'] == 'submitted', row
        assert row['metrics']['contract_check_attempts'] == int(filename == 'module.py'), row
        assert len(requests) == {None: 1, 'test_example.py': 2, 'module.py': 4}[filename], row
    print(f'PASS: counterexample checkpoint respects file scope and one-attempt cap (path={filename})')


def main():
    pi = shutil.which(os.environ.get('PI_BIN', 'pi'))
    if not pi:
        raise SystemExit('Pi not found; install Pi 1.9.1 or set PI_BIN')
    assert subprocess.check_output([pi, '--offline', '-ne', '--version'], timeout=10).strip() == b'1.9.1'
    with tempfile.TemporaryDirectory(prefix='reins-runtime-') as folder:
        root = Path(folder)
        for trial in range(3):
            hard_crash(root / f'crash-{trial}', pi)
            compaction(root / f'compact-{trial}', pi)
        compaction(root / 'candidate-long', pi, candidate=True)
        compaction(root / 'candidate-short', pi, candidate=True, short=True)
        for arm in ('stock', 'compaction_hint'):
            graded_trial(root / f'graded-{arm}', pi, arm)
        graded_trial(root / 'graded-incorrect', pi, 'stock', correct=False)
        behavior_probe(root / 'behavior-probe', pi)
        retry_reported_usage(root / 'retry-usage', pi)
        fresh_diff_reviewer(root / 'review-clean', pi, changed=False)
        fresh_diff_reviewer(root / 'review-changed', pi, changed=True)
        for n, filename in enumerate((None, 'test_example.py', 'module.py')):
            contract_check(root / f'contract-{n}', pi, filename)
    print('PASS: full compaction runner accepts the correct value and rejects a distractor despite a visible check marker')
    print('PASS: opt-in hint only on a resumed request after long tool output was compacted')
    print('PASS: 3/3 hard-killed Pi parents did not stop a live child; reopened context lacked its late result')
    print('PASS: 3/3 compactions omitted long tool-output tails; explicit file reread recovered the diagnostic')


if __name__ == '__main__':
    main()
