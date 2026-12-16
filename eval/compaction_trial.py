"""Bounded manual-compaction experiment using Pi's documented CLI and RPC."""
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import time

import workspace

CANDIDATE = Path(__file__).resolve().parent / 'candidates/compaction-hint.ts'


def task_fixture(spec):
    key, value, label = (spec[k] for k in ('key', 'value', 'label'))
    log = f'{label}=ignored-example\n' + spec['filler'] * 300 + f'{label}={value}\n'
    return {**spec, 'files': {'diagnostic.log': log, 'observed.json': '{}\n',
              'check_log.py': 'from pathlib import Path\nprint(Path("diagnostic.log").read_text(), end="")\n',
              '.pi/settings.json': '{"compaction":{"enabled":false,"keepRecentTokens":0}}\n'},
            'visible': ('import json\nfrom pathlib import Path\n'
                        'payload = json.loads(Path("observed.json").read_text())\n'
                        f'assert set(payload) == {{{key!r}}} and type(payload[{key!r}]).__name__ == "str" and payload[{key!r}]'),
            'grade': ('import json\nfrom pathlib import Path\n'
                      f'assert json.loads(Path("observed.json").read_text()) == {{{key!r}: {value!r}}}\n')}


def compact(argv, work, env, seconds, max_stream):
    deadline = time.monotonic() + seconds
    with subprocess.Popen([*argv, '--mode', 'rpc'], cwd=work, env=env, start_new_session=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            proc.stdin.write(b'{"id":"compact-trial","type":"compact"}\n')
            proc.stdin.flush()
            pending = b''
            total = 0
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        return 'timeout', None
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        return 'compaction_failed', None
                    total += len(chunk)
                    if total > max_stream:
                        return 'output_limit', None
                    *lines, pending = (pending + chunk).split(b'\n')
                    for line in lines:
                        row = json.loads(line)
                        if row.get('type') != 'response' or row.get('id') != 'compact-trial':
                            continue
                        proc.stdin.close()
                        if proc.wait(timeout=max(0, deadline - time.monotonic())) or not row['success']:
                            return 'compaction_failed', None
                        return 'exited', row['data']
        except (ValueError, TypeError, KeyError, AttributeError):
            return 'invalid_jsonl', None
        except subprocess.TimeoutExpired:
            return 'timeout', None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def run_trial(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, runtime):
    start = time.monotonic()
    row = {'task': task['id'], 'arm': arm, 'repetition': repetition, 'status': 'pi_failed',
           'pi_exit_code': None, 'metrics': None}
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            root = Path(folder)
            work, session = root / 'work', root / 'trial.jsonl'
            work.mkdir()
            snapshot = runtime.prepare(work, task)
            before_snap = workspace.snapshot_workspace(work)
            flags = [flag for flag in runtime.CLEAN_FLAGS if flag != '--no-session']
            # Only this generated, scope-checked fixture opts in to its local settings.
            argv = [pi, '--agent-dir', str(agent), *flags, '--approve', '--session', str(session),
                    '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking]
            if arm == 'compaction_hint':
                argv.extend(['--extension', str(CANDIDATE)])
            streams = []

            def prompt(text):
                status, code, stream = runtime.command([*argv, '--mode', 'json', '--', text], work, env, seconds)
                row['status'], row['pi_exit_code'] = status, code
                if status != 'exited':
                    return False
                row['metrics'] = runtime.summarize(stream)
                if code or not row['metrics']['complete']:
                    row['status'] = 'pi_failed'
                    return False
                streams.append(stream)
                return True

            if not prompt(task['prompt']):
                return row
            if not runtime.within_scope(work, snapshot[0], set()):
                row['status'] = 'scope_violation'
                return row
            if not any(e['type'] == 'tool_execution_end' and e.get('isError') is False
                       and any(task['value'] in block.get('text', '')
                               for block in (e.get('result') or {}).get('content', []))
                       for e in runtime.events(streams[0])):
                row['status'] = 'diagnostic_not_observed'
                return row
            row['status'], data = compact(argv, work, env, seconds, runtime.MAX_STREAM)
            if data is None:
                return row
            entries = list(runtime.events(session.read_bytes()))
            index = max(i for i, entry in enumerate(entries) if entry['type'] == 'compaction')
            retained = next(i for i, entry in enumerate(entries) if entry.get('id') == data['firstKeptEntryId'])
            # Do not count a trial as exposed if either the summary or retained raw messages have the value.
            exposure = (task['value'] not in data['summary'] and task['value'] not in
                        json.dumps(entries[retained:index] if retained < index else []))
            if not prompt('Continue the task from the prior conversation. The visible check is `python3 check.py`.'):
                return row
            if next(runtime.events(streams[0]))['id'] != next(runtime.events(streams[1]))['id']:
                row['status'] = 'session_mismatch'
                return row
            row['metrics'] = runtime.summarize(b''.join(streams))
            tokens = row['metrics']['assistant_reported_tokens']
            usage = data.get('usage') or {}
            row['metrics']['assistant_reported_tokens'] = {
                k: tokens[k] + usage[k] if type(tokens[k]) is int and type(usage.get(k)) is int else None
                for k in runtime.TOKEN_FIELDS}
            row['metrics']['diagnostic_absent_after_compact'] = exposure
            row['metrics']['compactions'] += 1
            row.update(runtime.grade_v3(work, task, snapshot, before_snap, env))
            return row
    except (ValueError, KeyError, AttributeError, StopIteration, TypeError):
        row['status'] = 'invalid_jsonl'
        return row
    finally:
        row['pi_seconds'] = round(time.monotonic() - start, 3)
